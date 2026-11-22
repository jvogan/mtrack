#!/usr/bin/env node
// Check that fitted line segments follow the signed principal-axis trace on the projection
// chart. Determine the expected sign from the trace samples in each interval, since its
// net orientation can differ from a labelled phase's orientation.
//
//     node viewer/check_projection.mjs [--require-real-artifacts]

import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildModel } from './src/model.js';
import { segmentSlopeForDisplay } from './src/kymo.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

const problems = [];
const notes = [];
function fail(msg) { problems.push(msg); }

/** Segments flatter than this over their whole span are "genuinely flat" and
 *  exempt from the sign comparison. In µm, against fixture excursions of ~10
 *  µm and demo excursions of several µm — small enough that no real segment is
 *  waved through, large enough that float noise is not a failure. */
const FLAT_UM = 1e-4;

/** Minimum segments a data source must contribute, so that "nothing to check"
 *  cannot read as a pass. */
const MIN_SEGMENTS = 3;

/* ── the fixture ───────────────────────────────────────────────────── */

// 1 px = 1 µm and 1 frame = 1 s, so the numbers below are readable by hand.
const PX_UM = 1.0;
const DT_S = 1.0;

/**
 * Grow, shrink, regrow along +x, with a deliberate trap: the track ends 0.4 px
 * *behind* where it started. Net start→end displacement therefore points
 * backwards while every growth segment points forwards, which is precisely the
 * configuration the old orientation rule got wrong — and the 0.4 px margin
 * against a 10 px excursion is what makes "decided by noise" literal.
 *
 * A slight y drift keeps the principal axis from being exactly the x axis, so
 * the eigenvector path is genuinely exercised.
 */
function oscillator() {
  const pts = [];
  const push = (frame, x, y) => pts.push({
    frame, x_px: 20 + x, y_px: 20 + y, det_id: pts.length, gap: false,
  });
  // growth: 0 → 10 over frames 0..10
  for (let f = 0; f <= 10; f++) push(f, f, f * 0.05);
  // shrink: 10 → 1.2 over frames 11..20
  for (let f = 11; f <= 20; f++) push(f, 10 - (f - 10) * 0.88, f * 0.05);
  // pause: hold at 1.2 over frames 21..25
  for (let f = 21; f <= 25; f++) push(f, 1.2, f * 0.05);
  // growth: 1.2 → 7.6 over frames 26..33
  for (let f = 26; f <= 33; f++) push(f, 1.2 + (f - 25) * 0.8, f * 0.05);
  // shrink: 7.6 → -0.4 over frames 34..43, ending behind the start
  for (let f = 34; f <= 43; f++) push(f, 7.6 - (f - 33) * 0.8, f * 0.05);
  return pts;
}

const SEGMENTS = [
  { kind: 'growth', start_frame: 0, end_frame: 10, speed_um_min: 60.0 },
  { kind: 'shrink', start_frame: 11, end_frame: 20, speed_um_min: 52.8 },
  { kind: 'pause', start_frame: 21, end_frame: 25, speed_um_min: 0.0 },
  { kind: 'growth', start_frame: 26, end_frame: 33, speed_um_min: 48.0 },
  { kind: 'shrink', start_frame: 34, end_frame: 43, speed_um_min: 48.0 },
];
for (const segment of SEGMENTS) {
  segment.length_um = null;
  segment.duration_s = null;
  segment.r2 = null;
}

function fixture(points, segments) {
  return {
    schema: 'mtrack.viewer.v1',
    result: {
      schema: 'mtrack.result.v1',
      mtrack_version: '0.1.1',
      generated_at: '2026-07-27T12:00:00Z',
      source: {
        pixel_size_um: PX_UM,
        frame_interval_s: DT_S,
        calibration_source: 'user',
        width_px: 64,
        height_px: 64,
        n_frames: 48,
        channel: 0,
      },
      params: { dynamics: { comet_mode: false } },
      tracks: [{
        id: 0,
        start_frame: points[0].frame,
        end_frame: points[points.length - 1].frame,
        n_points: points.length,
        n_gaps: 0,
        points,
        segments,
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
  };
}

/* ── the criterion ─────────────────────────────────────────────────── */

/** The projected trace over one segment's frame span: its endpoint change and
 *  its least-squares slope. Null when the span holds fewer than two points. */
function traceOverSegment(track, seg, dt) {
  const xs = [];
  const ys = [];
  for (let i = 0; i < track.n; i++) {
    const f = track.frames[i];
    if (f < seg.startFrame || f > seg.endFrame) continue;
    xs.push(f * dt);
    ys.push(track.proj[i]);
  }
  if (xs.length < 2) return null;
  const delta = ys[ys.length - 1] - ys[0];
  const n = xs.length;
  let mx = 0;
  let my = 0;
  for (let i = 0; i < n; i++) { mx += xs[i]; my += ys[i]; }
  mx /= n; my /= n;
  let sxy = 0;
  let sxx = 0;
  for (let i = 0; i < n; i++) {
    const d = xs[i] - mx;
    sxy += d * (ys[i] - my);
    sxx += d * d;
  }
  return { delta, slope: sxx > 1e-9 ? sxy / sxx : NaN };
}

/**
 * Case 1, over every track of one model. Compares what `kymo.js` would draw
 * against what the trace it is drawn on actually does — both the endpoint
 * change over the span and the least-squares slope through it, because a line
 * may match the endpoints while running against the body of the points.
 */
function checkSigns(label, model) {
  const dt = model.calib.timeStep;
  let compared = 0;
  const bad = [];
  for (const track of model.tracks) {
    for (const seg of track.segments) {
      // Exactly the gate `kymo.js` applies before drawing anything.
      if (!model.calib.physical) continue;
      const drawn = segmentSlopeForDisplay(seg, model.calib);
      if (!Number.isFinite(drawn)) continue;
      const trace = traceOverSegment(track, seg, dt);
      if (!trace) continue;
      compared++;

      if (seg.kind === 'pause' && !seg.backward) {
        if (drawn !== 0) {
          bad.push(`track ${track.id} pause ${seg.startFrame}-${seg.endFrame}: `
            + `drawn slope ${drawn} is not flat`);
        }
        continue;
      }
      if (Math.abs(trace.delta) > FLAT_UM && Math.sign(drawn) !== Math.sign(trace.delta)) {
        bad.push(`track ${track.id} ${seg.kind} ${seg.startFrame}-${seg.endFrame}: `
          + `drawn ${(drawn * 60).toFixed(2)} µm/min but the trace moves `
          + `${trace.delta.toFixed(2)} µm over the span`);
        continue;
      }
      if (Number.isFinite(trace.slope) && Math.abs(trace.slope * 60) > FLAT_UM
          && Math.sign(drawn) !== Math.sign(trace.slope)) {
        bad.push(`track ${track.id} ${seg.kind} ${seg.startFrame}-${seg.endFrame}: `
          + `drawn ${(drawn * 60).toFixed(2)} µm/min against a fitted trace slope of `
          + `${(trace.slope * 60).toFixed(2)} µm/min`);
      }
    }
  }
  if (compared < MIN_SEGMENTS) {
    fail(`${label}: only ${compared} segment(s) were compared — the criterion was not `
      + `exercised, which is a coverage gap, not a pass`);
    return compared;
  }
  if (bad.length) {
    fail(`${label}: ${bad.length} of ${compared} drawn segment(s) point against their own `
      + `trace:${bad.slice(0, 8).map((b) => `\n      ${b}`).join('')}`
      + (bad.length > 8 ? `\n      ...and ${bad.length - 8} more` : ''));
  } else {
    notes.push(`${label}: ${compared} drawn segments, all agreeing with their trace`);
  }
  return compared;
}

/* ── case 1 + 2: the fixture ───────────────────────────────────────── */
{
  const model = buildModel(fixture(oscillator(), SEGMENTS));
  if (!model.calib.physical) {
    fail('fixture: calibration did not read as physical, so no lines would be drawn');
  }
  checkSigns('fixture (grow/shrink/pause/grow/shrink, ends 0.4 px behind its start)', model);

  // Case 2: the orientation must not turn on a sub-pixel accident.
  const base = model.tracks[0];
  const baseSign = Math.sign(base.proj[10]);
  if (!(baseSign > 0)) {
    fail('fixture: the first growth phase does not read positive on the projection axis, '
      + 'so the chart is upside-down before any nudge');
  }
  for (const nudge of [-0.5, -0.2, 0.2, 0.5]) {
    const pts = oscillator();
    pts[pts.length - 1].x_px += nudge;
    const m = buildModel(fixture(pts, SEGMENTS));
    const sign = Math.sign(m.tracks[0].proj[10]);
    if (sign !== baseSign) {
      fail(`fixture: moving the final point by ${nudge} px inverted the projection axis — `
        + 'the orientation is being decided by noise');
    }
    checkSigns(`fixture nudged ${nudge > 0 ? '+' : ''}${nudge} px`, m);
  }
  notes.push('a ±0.5 px move of the final point leaves the axis orientation unchanged');
}

/* ── case 1 again: a built artifact, when there is one ─────────────── */

/** The bundle JSON, from an emitted viewer page or from a bare bundle file. */
function readBundle(path) {
  const text = readFileSync(path, 'utf8');
  if (path.endsWith('.json')) return text;
  const m = text.match(/<script[^>]*id="mtrack-bundle"[^>]*>([\s\S]*?)<\/script>/);
  if (!m) throw new Error(`no inlined #mtrack-bundle in ${path}`);
  return m[1];
}

const USAGE = 'usage: node viewer/check_projection.mjs [--require-real-artifacts] '
  + '[viewer.html | bundle.json]';

/** Flags and the optional path. An unrecognised `--flag` is a usage error, not
 *  a path and not a shrug: a mistyped `--require-real-artifacts` that parsed as
 *  "off" would disarm the very check this option exists to arm. */
function parseArgs(argv) {
  let requireReal = false;
  const positional = [];
  for (const a of argv) {
    if (a === '--require-real-artifacts') { requireReal = true; continue; }
    if (a.startsWith('--')) {
      process.stderr.write(`unknown option: ${a}\n${USAGE}\n`);
      process.exit(2);
    }
    positional.push(a);
  }
  if (positional.length > 1) {
    process.stderr.write(`expected at most one artifact path, got ${positional.length}\n`
      + `${USAGE}\n`);
    process.exit(2);
  }
  return { requireReal, arg: positional[0] };
}

const { requireReal, arg } = parseArgs(process.argv.slice(2));
const artifact = arg ? resolve(process.cwd(), arg) : resolve(REPO, 'out/e2e/e2e_viewer.html');
const where = arg || 'out/e2e/e2e_viewer.html';
if (existsSync(artifact)) {
  const raw = JSON.parse(readBundle(artifact));
  const model = buildModel(raw);
  if (model.calib.physical) {
    checkSigns(`${where}, ${model.tracks.length} tracks`, model);
  } else if (requireReal) {
    fail(`--require-real-artifacts was passed and ${where} is present, but it is not `
      + `physically calibrated, so no slope lines are drawn from it and it contributed zero `
      + `comparisons. The artifact was meant to be a second data source and is not one.`);
  } else {
    notes.push(`${where}: not physically calibrated, so no slope lines are drawn there`);
  }
} else if (arg) {
  fail(`no such artifact: ${artifact}`);
} else if (requireReal) {
  fail('--require-real-artifacts was passed but there is no built artifact at '
    + 'out/e2e/e2e_viewer.html. Run scripts/e2e_smoke.py first, in this same job — the '
    + 'fixture cases alone exit 0, so without this the run would report coverage over a '
    + 'real multi-track document that it does not have.');
} else {
  notes.push('no built artifact at out/e2e/e2e_viewer.html — fixture cases only');
}

const label = 'projection slope signs';
if (problems.length) {
  process.stderr.write(`${label}: FAIL (${problems.length})\n`);
  for (const p of problems) process.stderr.write(`  - ${p}\n`);
  process.exit(1);
}
process.stdout.write(`${label}: ok — every drawn segment line points the way its own projected `
  + `trace goes, pause draws flat, and a sub-pixel nudge cannot invert the axis\n`);
for (const n of notes) process.stdout.write(`  ${n}\n`);

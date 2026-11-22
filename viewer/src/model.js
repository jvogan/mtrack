// Parse and validate an `mtrack.viewer.v1` bundle into a typed, bounds-checked
// model. Everything downstream assumes the model is sane; nothing downstream
// re-reads the raw JSON. Treat the input as hostile: it arrives inlined into a
// document we do not control.

import { ViewerError, arr, num, str, uint, clamp, isNum, median, assertSafeJson } from './util.js';
import { trackColor } from './colors.js';
import { parseEvents, parseKymographLines } from './events.js';

export const SCHEMA = 'mtrack.viewer.v1';
const RESULT_SCHEMA = 'mtrack.result.v1';
const MAX_SHEET_SIDE = 4096;
export const VIEWER_LIMITS = Object.freeze({
  frames: 1_000_000,
  tracks: 100_000,
  points: 3_000_000,
  detections: 3_000_000,
  sheets: 4096,
  sourceSidePx: 1_000_000,
  sheetDataChars: 32 * 1024 * 1024,
  totalSheetDataChars: 96 * 1024 * 1024,
  // Encoded image bytes are a poor predictor of the memory occupied after a
  // highly compressible sheet is decoded. Bound the aggregate expanded
  // pixels too: at four bytes per pixel this is about 512 MiB of RGBA data.
  decodedMoviePixels: 128 * 1024 * 1024,
});

function requireObject(v, what) {
  if (v === null || typeof v !== 'object' || Array.isArray(v)) {
    throw new ViewerError(what + ' is missing or is not a JSON object.');
  }
  return v;
}

function modelWholeNumber(v, what, fallback, minimum = 0) {
  if (v === undefined && fallback !== undefined) return fallback;
  if (typeof v !== 'number' || !Number.isSafeInteger(v) || v < minimum) {
    throw new ViewerError(
      what + ' must be a whole number' + (minimum > 0 ? ' of at least ' + minimum : ' of at least ' + minimum) + '.'
    );
  }
  return v;
}

function finiteNumber(v, what, fallback) {
  if (v === undefined && fallback !== undefined) return fallback;
  if (typeof v !== 'number' || !Number.isFinite(v)) {
    throw new ViewerError(what + ' must be a finite number.');
  }
  return v;
}

function nullableFiniteNumber(v, what, allowLegacyOmission = false) {
  if (v === null || (allowLegacyOmission && v === undefined)) return NaN;
  if (typeof v !== 'number' || !Number.isFinite(v)) {
    throw new ViewerError(what + ' must be a finite number or null.');
  }
  return v;
}

function utcTimestamp(v, what) {
  if (typeof v !== 'string' || v.length === 0 || v.length > 64) {
    throw new ViewerError(what + ' must be a timezone-aware UTC ISO timestamp.');
  }
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|\+00(?::?00)?)$/.exec(v);
  if (!match) {
    throw new ViewerError(what + ' must be a timezone-aware UTC ISO timestamp.');
  }
  const [, year, month, day, hour, minute, second] = match.map(Number);
  const parsed = new Date(0);
  parsed.setUTCFullYear(year, month - 1, day);
  parsed.setUTCHours(hour, minute, second, 0);
  if (
    parsed.getUTCFullYear() !== year ||
    parsed.getUTCMonth() !== month - 1 ||
    parsed.getUTCDate() !== day ||
    parsed.getUTCHours() !== hour ||
    parsed.getUTCMinutes() !== minute ||
    parsed.getUTCSeconds() !== second
  ) {
    throw new ViewerError(what + ' must be a timezone-aware UTC ISO timestamp.');
  }
  return v;
}

function checkSchema(schema) {
  if (typeof schema !== 'string' || schema.length === 0) {
    throw new ViewerError(
      'This bundle has no "schema" field, so it cannot be identified.',
      'Expected schema "' + SCHEMA + '".'
    );
  }
  if (schema === SCHEMA) return;
  const m = /^mtrack\.viewer\.v(\d+)$/.exec(schema);
  if (m) {
    throw new ViewerError(
      'Unsupported bundle version "' + schema + '".',
      'This viewer implements ' + SCHEMA + ' only. Regenerate the bundle with a ' +
      'matching version of mtrack, or open it with a newer viewer.'
    );
  }
  throw new ViewerError(
    'Not an mtrack viewer bundle (schema "' + schema + '").',
    'Expected schema "' + SCHEMA + '".'
  );
}

function checkResultSchema(schema) {
  if (typeof schema !== 'string' || schema.length === 0) {
    throw new ViewerError(
      'The bundled result has no "schema" field, so it cannot be identified.',
      'Expected schema "' + RESULT_SCHEMA + '".'
    );
  }
  if (schema === RESULT_SCHEMA) return;
  const m = /^mtrack\.result\.v(\d+)$/.exec(schema);
  if (m) {
    throw new ViewerError(
      'Unsupported result version "' + schema + '".',
      'This viewer implements ' + RESULT_SCHEMA + ' only. Regenerate the bundle with a ' +
      'matching version of mtrack, or open it with a newer viewer.'
    );
  }
  throw new ViewerError(
    'The bundle does not contain an mtrack result (schema "' + schema + '").',
    'Expected schema "' + RESULT_SCHEMA + '".'
  );
}

/* ── movie ─────────────────────────────────────────────────────────── */

function parseMovie(raw) {
  if (raw === null || raw === undefined) return null;
  const m = requireObject(raw, 'bundle.movie');

  const encoding = str(m.encoding, '');
  if (encoding !== 'jpeg' && encoding !== 'png' && encoding !== 'webp') {
    throw new ViewerError('The movie encoding must be "jpeg", "png", or "webp".');
  }
  const nFrames = modelWholeNumber(m.n_frames, 'movie.n_frames', undefined, 1);
  const tileW = modelWholeNumber(m.tile_w_px, 'movie.tile_w_px', undefined, 1);
  const tileH = modelWholeNumber(m.tile_h_px, 'movie.tile_h_px', undefined, 1);
  const cols = modelWholeNumber(m.cols, 'movie.cols', undefined, 1);
  const rows = modelWholeNumber(m.rows, 'movie.rows', undefined, 1);
  const perSheet = modelWholeNumber(m.frames_per_sheet, 'movie.frames_per_sheet', undefined, 1);
  if (!Array.isArray(m.sheets)) {
    throw new ViewerError('movie.sheets must be an array.');
  }
  const sheets = m.sheets;

  if (nFrames <= 0 || tileW <= 0 || tileH <= 0 || cols <= 0 || rows <= 0 || perSheet <= 0) {
    throw new ViewerError(
      'The movie block is malformed: frame count and tile geometry must all be positive.',
      'n_frames=' + nFrames + ' tile=' + tileW + '×' + tileH + ' grid=' + cols + '×' + rows
    );
  }
  if (perSheet > cols * rows) {
    throw new ViewerError(
      'The movie block claims more frames per sheet than the tile grid can hold.',
      'frames_per_sheet=' + perSheet + ' but cols×rows=' + cols * rows
    );
  }
  if (nFrames > VIEWER_LIMITS.frames) {
    throw new ViewerError(
      'The movie declares ' + nFrames + ' frames, over the viewer limit of ' +
      VIEWER_LIMITS.frames + '.'
    );
  }
  if (cols * tileW > MAX_SHEET_SIDE || rows * tileH > MAX_SHEET_SIDE) {
    throw new ViewerError(
      'Sprite sheets exceed the ' + MAX_SHEET_SIDE + ' px canvas limit and cannot be decoded safely.',
      'sheet would be ' + cols * tileW + '×' + rows * tileH + ' px'
    );
  }
  const needed = Math.ceil(nFrames / perSheet);
  if (needed > VIEWER_LIMITS.sheets) {
    throw new ViewerError(
      'The movie needs ' + needed + ' sprite sheets, over the viewer limit of ' +
      VIEWER_LIMITS.sheets + '.'
    );
  }
  if (sheets.length !== needed) {
    throw new ViewerError(
      'The movie has the wrong number of sprite sheets: ' + nFrames + ' frames need ' +
      needed + ' sheet(s) but ' + sheets.length + ' were supplied.'
    );
  }
  let decodedMoviePixels = 0;
  for (let i = 0; i < needed; i++) {
    const remaining = Math.min(perSheet, nFrames - i * perSheet);
    const usedRows = Math.ceil(remaining / cols);
    decodedMoviePixels += (cols * tileW) * (usedRows * tileH);
    if (decodedMoviePixels > VIEWER_LIMITS.decodedMoviePixels) {
      throw new ViewerError(
        'The expanded sprite sheets exceed the decoded-pixel limit.',
        'movie would decode to ' + decodedMoviePixels + ' pixels; limit is ' +
        VIEWER_LIMITS.decodedMoviePixels
      );
    }
  }
  let sheetChars = 0;
  for (let i = 0; i < needed; i++) {
    const prefix = 'data:image/' + encoding + ';base64,';
    if (typeof sheets[i] !== 'string' || !sheets[i].startsWith(prefix)) {
      throw new ViewerError('Sprite sheet ' + i + ' must be a ' + prefix + ' data URL.');
    }
    const payload = sheets[i].slice(prefix.length);
    if (!payload || payload.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(payload)) {
      throw new ViewerError('Sprite sheet ' + i + ' has malformed base64 image data.');
    }
    if (sheets[i].length > VIEWER_LIMITS.sheetDataChars) {
      throw new ViewerError(
        'Sprite sheet ' + i + ' is larger than the ' +
        VIEWER_LIMITS.sheetDataChars + '-character encoded limit.'
      );
    }
    sheetChars += sheets[i].length;
  }
  if (sheetChars > VIEWER_LIMITS.totalSheetDataChars) {
    throw new ViewerError(
      'The encoded sprite sheets exceed the viewer input limit.'
    );
  }

  const contrast = (m.contrast && typeof m.contrast === 'object') ? m.contrast : {};
  const displayScale = finiteNumber(m.display_scale, 'movie.display_scale');
  if (!(displayScale > 0)) throw new ViewerError('movie.display_scale must be greater than zero.');

  // Per-axis geometry.
  //
  // `display_scale` is one scalar for two independently rounded tile
  // dimensions, so it is exact only on the longer axis. 1000×4096 packed into
  // 128 px gives tile_w = 128 (0.03125 tile px per source px) and
  // tile_h = round(31.25) = 31 (0.031). Drawing and inverting both axes with
  // 0.03125 puts source row 999 at tile row 31.22 — past the bottom of a 31 px
  // tile — and the inverse loses the last eight source rows, so a click on a
  // comet down there is recorded eight pixels away from it. On a square movie
  // the two scales are equal, which is why nothing noticed.
  //
  // `source_h_px`/`source_w_px` are the dimensions that were actually
  // resampled, so `tile_?_px / source_?_px` is exact and cannot drift from the
  // packed pixels. Both or neither: accepting one would leave the other axis on
  // the scalar, which is the defect itself.
  const hasSourceH = m.source_h_px !== undefined;
  const hasSourceW = m.source_w_px !== undefined;
  if (hasSourceH !== hasSourceW) {
    throw new ViewerError(
      'The movie declares only one source dimension.',
      'source_h_px and source_w_px must both be present or both absent; ' +
      'one axis alone cannot describe the mapping.'
    );
  }
  let sourceH = null;
  let sourceW = null;
  if (hasSourceH) {
    sourceH = modelWholeNumber(m.source_h_px, 'movie.source_h_px', undefined, 1);
    sourceW = modelWholeNumber(m.source_w_px, 'movie.source_w_px', undefined, 1);
    if (sourceH > VIEWER_LIMITS.sourceSidePx || sourceW > VIEWER_LIMITS.sourceSidePx) {
      throw new ViewerError(
        'The movie source geometry exceeds the ' + VIEWER_LIMITS.sourceSidePx +
        ' px per-side viewer limit.',
        'source is ' + sourceW + '×' + sourceH + ' px'
      );
    }
    if (tileH > sourceH || tileW > sourceW) {
      throw new ViewerError(
        'The movie tiles are larger than the source they were resampled from.',
        'tile ' + tileW + '×' + tileH + ' px from source ' + sourceW + '×' + sourceH + ' px'
      );
    }
  }
  return {
    encoding,
    nFrames,
    tileW,
    tileH,
    cols,
    rows,
    perSheet,
    sheets,
    decodedMoviePixels,
    displayScale,
    // Null when the bundle predates the per-axis fields. The scales then fall
    // back to the nominal scalar, which is what such a bundle was drawn with.
    sourceH,
    sourceW,
    scaleX: sourceW === null ? displayScale : tileW / sourceW,
    scaleY: sourceH === null ? displayScale : tileH / sourceH,
    bytes: modelWholeNumber(m.bytes, 'movie.bytes', 0),
    contrast: {
      mode: str(contrast.mode, 'percentile'),
      lo: num(contrast.lo, NaN),
      hi: num(contrast.hi, NaN),
      invert: contrast.invert === true,
    },
  };
}

/** Where frame `i` lives in the sheet set. Exactly the contract's mapping. */
export function frameTile(movie, i) {
  const idx = clamp(Math.floor(i), 0, movie.nFrames - 1);
  const sheet = Math.floor(idx / movie.perSheet);
  const within = idx % movie.perSheet;
  const col = within % movie.cols;
  const row = Math.floor(within / movie.cols);
  return { sheet, col, row, sx: col * movie.tileW, sy: row * movie.tileH };
}

/* ── tracks ────────────────────────────────────────────────────────── */

const STAT_KEYS = [
  'duration_s', 'displacement_um', 'path_length_um', 'straightness',
  'mean_speed_um_min', 'speed_sd_um_min', 'direction_rad', 'msd_alpha',
];

function parseSegments(raw, startFrame, endFrame, timelineFrames) {
  const out = [];
  if (raw !== undefined && raw !== null && !Array.isArray(raw)) {
    throw new ViewerError('Track segments must be an array.');
  }
  const rows = arr(raw);
  for (let index = 0; index < rows.length; index++) {
    const s = rows[index];
    if (!s || typeof s !== 'object' || Array.isArray(s)) {
      throw new ViewerError('Track segment ' + index + ' is not an object.');
    }
    const kind = str(s.kind, '');
    if (kind !== 'growth' && kind !== 'pause' && kind !== 'shrink') {
      throw new ViewerError('Track segment ' + index + ' has unknown kind "' + kind + '".');
    }
    const a = modelWholeNumber(s.start_frame, 'segment.start_frame');
    const b = modelWholeNumber(s.end_frame, 'segment.end_frame');
    if (b < a) {
      throw new ViewerError('Track segment end_frame must not precede start_frame.');
    }
    if (a < startFrame || b > endFrame) {
      throw new ViewerError('Track segment frames must lie within their track.');
    }
    if (timelineFrames !== null && b >= timelineFrames) {
      throw new ViewerError('Track segment frame ' + b + ' is outside the declared timeline.');
    }
    if (s.backward !== undefined && typeof s.backward !== 'boolean') {
      throw new ViewerError('Track segment backward must be true or false.');
    }
    // Python says whether the segment enters the growth rate; the
    // viewer reads that flag and never re-derives the rule.
    if (s.counts_for_growth_rate !== undefined && typeof s.counts_for_growth_rate !== 'boolean') {
      throw new ViewerError('Track segment counts_for_growth_rate must be true or false.');
    }
    out.push({
      kind,
      // The position in the document's own list, which is the contract's
      // `segment_index`; the sort below may reorder an unsorted document.
      segmentIndex: index,
      startFrame: a,
      endFrame: b,
      speedUmMin: nullableFiniteNumber(s.speed_um_min, 'segment.speed_um_min'),
      lengthUm: nullableFiniteNumber(s.length_um, 'segment.length_um'),
      durationS: nullableFiniteNumber(s.duration_s, 'segment.duration_s'),
      r2: nullableFiniteNumber(s.r2, 'segment.r2'),
      backward: s.backward === true,
      countsForRate: typeof s.counts_for_growth_rate === 'boolean' ? s.counts_for_growth_rate : null,
    });
  }
  out.sort((p, q) => p.startFrame - q.startFrame);
  return out;
}

/**
 * Fill in per-track statistics the result document did not carry.
 *
 * A `mtrack.result.v1` written straight from a points table — or by anything
 * that skipped the statistics pass — has no `track_stats`, and rendering an
 * em-dash for every geometric column when the points are right there is the
 * wrong answer.
 *
 * **Speed is derived from net displacement over duration, never from summed
 * path length.** Every step of a path sum adds localisation noise that never
 * cancels: measured on identical tracks against ground truth (15.60 µm/min),
 * a linear fit gave 15.05 and net displacement 15.17, while summed path length
 * gave 29.24 — a 1.94x inflation. `qc.path_length_inflation` reports that ratio
 * for exactly this reason. Do not "simplify" this to path_length / duration.
 *
 * Returns the set of keys that were derived, so the UI can say so.
 */
function deriveMissingStats(stats, frames, ys, xs, calib) {
  const n = frames.length;
  const derived = [];
  const pxUm = calib.pixelSizeUm;
  const frameSpan = frames[n - 1] - frames[0];

  if (calib.hasTemporal && !isNum(stats.duration_s)) {
    stats.duration_s = (frames[n - 1] - frames[0]) * calib.frameIntervalS;
    derived.push('duration_s');
  }
  stats.display_duration = calib.hasTemporal && isNum(stats.duration_s)
    ? stats.duration_s
    : frameSpan * calib.timeStep;
  if (n < 2) {
    stats.display_displacement = 0;
    stats.display_path_length = 0;
    stats.display_mean_speed = NaN;
    stats.display_direction_deg = NaN;
    return derived;
  }

  const netPx = Math.hypot(ys[n - 1] - ys[0], xs[n - 1] - xs[0]);
  let pathPx = 0;
  for (let i = 1; i < n; i++) {
    pathPx += Math.hypot(ys[i] - ys[i - 1], xs[i] - xs[i - 1]);
  }
  const netDistance = netPx * calib.distanceScale;
  const pathDistance = pathPx * calib.distanceScale;

  if (calib.hasSpatial && !isNum(stats.displacement_um)) {
    stats.displacement_um = netDistance;
    derived.push('displacement_um');
  }
  if (calib.hasSpatial && !isNum(stats.path_length_um)) {
    stats.path_length_um = pathDistance;
    derived.push('path_length_um');
  }
  if (!isNum(stats.straightness) && pathPx > 0) {
    stats.straightness = netPx / pathPx;
    derived.push('straightness');
  }
  if (calib.physical && !isNum(stats.mean_speed_um_min) && stats.duration_s > 0) {
    stats.mean_speed_um_min = (netDistance / stats.duration_s) * 60;
    derived.push('mean_speed_um_min');
  }
  if (!isNum(stats.direction_rad)) {
    stats.direction_rad = Math.atan2(ys[n - 1] - ys[0], xs[n - 1] - xs[0]);
    derived.push('direction_rad');
  }
  stats.display_displacement = calib.hasSpatial && isNum(stats.displacement_um)
    ? stats.displacement_um
    : netDistance;
  stats.display_path_length = calib.hasSpatial && isNum(stats.path_length_um)
    ? stats.path_length_um
    : pathDistance;
  stats.display_mean_speed = calib.physical && isNum(stats.mean_speed_um_min)
    ? stats.mean_speed_um_min
    : stats.display_duration > 0
      ? (netDistance / stats.display_duration) * calib.speedTimeMultiplier
      : NaN;
  // The table's direction: degrees on the picture, anticlockwise from the
  // right (the image's y axis points down, so the sign flips).
  stats.display_direction_deg = isNum(stats.direction_rad)
    ? (((-stats.direction_rad * 180) / Math.PI) % 360 + 360) % 360
    : NaN;
  // speed_sd_um_min and msd_alpha are deliberately NOT derived. The per-step
  // speed spread is the noise-dominated quantity we just avoided, and pairing
  // it with a net-displacement mean would be the same incoherence as
  // "median ± sd". An em-dash is the honest answer.
  return derived;
}

/** Instantaneous speed in ``calib.speedUnit`` at each point. */
function instantaneousSpeed(frames, ys, xs, calib) {
  const n = frames.length;
  const out = new Float32Array(n);
  if (n < 2 || !(calib.distanceScale > 0) || !(calib.timeStep > 0)) return out;
  for (let i = 0; i < n; i++) {
    const a = Math.max(0, i - 1);
    const b = Math.min(n - 1, i + 1);
    const df = frames[b] - frames[a];
    if (df <= 0) { out[i] = 0; continue; }
    const dy = ys[b] - ys[a];
    const dx = xs[b] - xs[a];
    const distance = Math.sqrt(dy * dy + dx * dx) * calib.distanceScale;
    out[i] = (distance / (df * calib.timeStep)) * calib.speedTimeMultiplier;
  }
  return out;
}

/** Which way along the axis each segment kind is expected to move. */
const KIND_DIRECTION = { growth: 1, shrink: -1, pause: 0 };

/** Signed distance along the track's principal axis, in µm, relative to the
 *  first point. This — not cumulative path length — is what a kymograph shows:
 *  growth moves up, shrinkage moves back down.
 *
 *  `segments` orients the axis; see the orientation note below. Passing none
 *  falls back to net start→end displacement. */
function projectedDistance(frames, ys, xs, pxUm, segments) {
  const n = frames.length;
  const proj = new Float32Array(n);
  if (n === 0) return proj;
  let my = 0;
  let mx = 0;
  for (let i = 0; i < n; i++) { my += ys[i]; mx += xs[i]; }
  my /= n; mx /= n;

  let syy = 0;
  let sxx = 0;
  let sxy = 0;
  for (let i = 0; i < n; i++) {
    const dy = ys[i] - my;
    const dx = xs[i] - mx;
    syy += dy * dy; sxx += dx * dx; sxy += dx * dy;
  }
  // Principal eigenvector of [[sxx, sxy], [sxy, syy]].
  const tr = sxx + syy;
  const det = sxx * syy - sxy * sxy;
  const disc = Math.max(0, tr * tr / 4 - det);
  const lam = tr / 2 + Math.sqrt(disc);
  let ux = sxy;
  let uy = lam - sxx;
  let mag = Math.hypot(ux, uy);
  if (!(mag > 1e-9)) {
    ux = 1; uy = 0; mag = 1;
  }
  ux /= mag; uy /= mag;

  const x0 = xs[0];
  const y0 = ys[0];
  const raw = (i) => (xs[i] - x0) * ux + (ys[i] - y0) * uy;

  // Orientation, so that growth reads positive.
  //
  // Net start→end displacement is the obvious statistic and the wrong one. On
  // a track that grows, shrinks and regrows, the two ends nearly coincide, so
  // the difference is a cancellation whose sign is decided by noise — and a
  // backwards axis draws every growth segment descending while its `+` rate
  // label still says it grew. Measured on the 46-track demo: 19 of 149
  // non-pause segments across 5 tracks, Track 0 among them. The same rule also
  // makes the net-rate readout structurally unable to go negative, because it
  // defines the sign it then reports — all 46 tracks read net-positive.
  //
  // The segment kinds state which way forward is, without inference, and they
  // *reinforce* on exactly the oscillating tracks where net displacement
  // cancels: growth advances and shrinkage retreats, so both terms push the
  // same way. Pause contributes nothing.
  let score = 0;
  for (const s of segments || []) {
    const dir = KIND_DIRECTION[s.kind];
    if (!dir) continue;
    let first = null;
    let last = null;
    for (let i = 0; i < n; i++) {
      if (frames[i] < s.startFrame || frames[i] > s.endFrame) continue;
      if (first === null) first = raw(i);
      last = raw(i);
    }
    if (first !== null) score += dir * (last - first);
  }
  // No segments, or every one of them a pause: nothing states a direction, so
  // fall back to net displacement. It is arbitrary here too, but it is the
  // long-standing arbitrary choice and no worse than any other.
  if (!(Math.abs(score) > 0)) score = raw(n - 1);
  const flip = score < 0 ? -1 : 1;

  for (let i = 0; i < n; i++) {
    proj[i] = raw(i) * flip * pxUm;
  }
  return proj;
}

function parseTrack(raw, index, calib, limits, budget, timelineFrames, sourceBounds) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new ViewerError('Track ' + index + ' is not an object.');
  }
  const t = raw;
  const id = modelWholeNumber(t.id, 'track id');
  const startFrame = modelWholeNumber(t.start_frame, 'track start_frame');
  const endFrame = modelWholeNumber(t.end_frame, 'track end_frame');
  const declaredPoints = modelWholeNumber(t.n_points, 'track n_points');
  const declaredGaps = modelWholeNumber(t.n_gaps, 'track n_gaps');
  if (!Array.isArray(t.points) || t.points.length === 0) {
    throw new ViewerError('Track ' + id +
      ' points must be a non-empty array.');
  }
  const pts = t.points;
  budget.points += pts.length;
  if (budget.points > VIEWER_LIMITS.points) {
    throw new ViewerError(
      'The bundle contains more than ' + VIEWER_LIMITS.points + ' track points.'
    );
  }
  const frames = [];
  const ys = [];
  const xs = [];
  const gaps = [];
  const detIds = [];
  for (let pointIndex = 0; pointIndex < pts.length; pointIndex++) {
    const p = pts[pointIndex];
    if (!p || typeof p !== 'object' || Array.isArray(p)) {
      throw new ViewerError('Track point ' + pointIndex + ' is not an object.');
    }
    const f = modelWholeNumber(p.frame, 'track point frame');
    const y = finiteNumber(p.y_px, 'track point y_px');
    const x = finiteNumber(p.x_px, 'track point x_px');
    if (f >= VIEWER_LIMITS.frames) {
      throw new ViewerError('Track point frame ' + String(p.frame) + ' is outside the supported timeline.');
    }
    if (timelineFrames !== null && f >= timelineFrames) {
      throw new ViewerError(
        'Track point frame ' + f + ' is outside the declared ' + timelineFrames + '-frame timeline.'
      );
    }
    if (sourceBounds.height !== null && (y < 0 || y >= sourceBounds.height)) {
      throw new ViewerError('Track point y_px is outside the declared source image.');
    }
    if (sourceBounds.width !== null && (x < 0 || x >= sourceBounds.width)) {
      throw new ViewerError('Track point x_px is outside the declared source image.');
    }
    if (typeof p.gap !== 'boolean') {
      throw new ViewerError('Track point gap must be true or false.');
    }
    const detId = modelWholeNumber(p.det_id, 'track point det_id', undefined, -1);
    if (p.gap && detId !== -1) {
      throw new ViewerError('Track gap points must use det_id -1.');
    }
    frames.push(f);
    ys.push(y);
    xs.push(x);
    gaps.push(p.gap === true ? 1 : 0);
    detIds.push(detId);
  }
  const n = frames.length;
  const fArr = new Int32Array(n);
  // Float64, not Float32, because these two arrays are the authoritative
  // coordinates — see the note on `makeTrack`'s allocation.
  const yArr = new Float64Array(n);
  const xArr = new Float64Array(n);
  const gArr = new Uint8Array(n);
  // Detection identifiers are JSON safe integers, not signed 32-bit values.
  // Float64 represents every accepted integer exactly and preserves the join
  // between track points and optional photometry records.
  const dArr = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    fArr[i] = frames[i];
    yArr[i] = ys[i];
    xArr[i] = xs[i];
    gArr[i] = gaps[i];
    dArr[i] = detIds[i];
    if (i > 0 && fArr[i] === fArr[i - 1]) {
      throw new ViewerError(
        'Track ' + id +
        ' contains more than one point in frame ' + fArr[i] + '.'
      );
    }
    if (i > 0 && fArr[i] < fArr[i - 1]) {
      throw new ViewerError(
        'Track ' + id +
        ' point frames must be strictly increasing; frame ' + fArr[i] +
        ' follows frame ' + fArr[i - 1] + '.'
      );
    }
  }

  if (
    t.status !== undefined &&
    t.status !== 'unreviewed' &&
    t.status !== 'verified' &&
    t.status !== 'rejected'
  ) {
    throw new ViewerError('Track ' + id + ' has unknown status "' + String(t.status) + '".');
  }
  const status = t.status === undefined ? 'unreviewed' : t.status;
  if (endFrame < startFrame) {
    throw new ViewerError('Track ' + id + ' end_frame must not precede start_frame.');
  }
  if (timelineFrames !== null && (startFrame >= timelineFrames || endFrame >= timelineFrames)) {
    throw new ViewerError('Track ' + id + ' bounds are outside the declared timeline.');
  }
  if (startFrame !== fArr[0] || endFrame !== fArr[n - 1]) {
    throw new ViewerError(
      'Track ' + id + ' start_frame/end_frame must match its first and last point frames.'
    );
  }

  const gapCount = gaps.reduce((sum, value) => sum + value, 0);
  if (declaredPoints !== n - gapCount || declaredGaps !== gapCount) {
    throw new ViewerError('Track ' + id + ' n_points/n_gaps do not count its point records.');
  }

  const stats = {};
  for (const k of STAT_KEYS) {
    // Legacy point-table results omitted the whole statistics block; preserving
    // that readable omission is distinct from accepting a present malformed
    // value, which must fail instead of being re-derived.
    stats[k] = nullableFiniteNumber(t[k], 'track ' + id + ' ' + k, true);
  }
  if (!calib.hasTemporal) stats.duration_s = NaN;
  if (!calib.hasSpatial) {
    stats.displacement_um = NaN;
    stats.path_length_um = NaN;
  }
  if (!calib.physical) {
    stats.mean_speed_um_min = NaN;
    stats.speed_sd_um_min = NaN;
  }
  stats.n_points = declaredPoints;
  stats.n_gaps = declaredGaps;
  stats.start_frame = startFrame;
  stats.end_frame = endFrame;
  stats.track_id = id;
  stats.derived = deriveMissingStats(stats, fArr, yArr, xArr, calib);

  // Parsed before the projection because the projection is oriented by them.
  // Segmentation uses speed thresholds, so its labels are invalid unless both
  // calibration axes are known. Parse legacy documents strictly, but do not
  // expose the labels or let them orient the displayed projection when
  // calibration is incomplete.
  const parsedSegments = parseSegments(t.segments, startFrame, endFrame, timelineFrames);
  const segments = calib.physical ? parsedSegments : [];

  const speed = instantaneousSpeed(fArr, yArr, xArr, calib);
  const proj = projectedDistance(fArr, yArr, xArr, calib.distanceScale, segments);

  let maxSpeed = 0;
  for (let i = 0; i < n; i++) if (speed[i] > maxSpeed) maxSpeed = speed[i];

  for (let i = 0; i < n; i++) {
    if (yArr[i] < limits.minY) limits.minY = yArr[i];
    if (yArr[i] > limits.maxY) limits.maxY = yArr[i];
    if (xArr[i] < limits.minX) limits.minX = xArr[i];
    if (xArr[i] > limits.maxX) limits.maxX = xArr[i];
  }

  return {
    id,
    index,
    n,
    frames: fArr,
    ys: yArr,
    xs: xArr,
    gaps: gArr,
    detIds: dArr,
    startFrame,
    endFrame,
    stats,
    segments,
    speed,
    proj,
    maxSpeed,
    color: trackColor(id),
    status,
  };
}

/* ── curation support ──────────────────────────────────────────────── */

/**
 * The statistics the *document* supplied for a track, with the ones the viewer
 * filled in stripped back out.
 *
 * `parseTrack` derives what the document omitted, so by the time a `stats`
 * block reaches anyone it no longer distinguishes the two — `stats.derived` is
 * the only surviving record of which were which. Curation needs the
 * distinction back. It may hand a rebuilt untouched track the numbers the
 * document measured, but handing back a number the viewer *derived* would
 * clear the mark that says so, and assert the analysis measured something it
 * never reported.
 */
export function documentStats(stats) {
  const derived = new Set(Array.isArray(stats.derived) ? stats.derived : []);
  const out = {};
  for (const k of STAT_KEYS) if (!derived.has(k)) out[k] = stats[k];
  return out;
}

/** The QC status carried beside a raw path speed in flat audit exports. */
export function pathSpeedQcStatus(model, track) {
  if (track.status === 'rejected') return 'rejected';
  const report = model.pathSpeedReport;
  if (!report) return 'not_assessed';
  // A geometry edit invalidates the source receipt for this row. An omitted
  // source stat is different: its missing physical measurement is unavailable,
  // even if the viewer can derive an endpoint display estimate from pixels.
  if (track.edited) return 'not_assessed';
  if (track.stats.derived.includes('mean_speed_um_min')) return 'unavailable';
  if (!isNum(track.stats.mean_speed_um_min)) return 'unavailable';
  return report.excludedIds.has(track.id) ? 'excluded' : 'eligible';
}

/**
 * Build a track object from plain, already frame-sorted arrays.
 *
 * This is the constructor curation edits go through. Whether it may keep the
 * statistics the source document carried is the caller's decision, passed as
 * `docStats`, and the two cases are not symmetric:
 *
 *  - **Omit `docStats` for a track an edit touched.** Once a human has moved,
 *    added or deleted a point, every number the tracker computed for that
 *    track is stale, and carrying it forward would report a speed for a
 *    trajectory that no longer exists. Everything derivable is derived here
 *    and `stats.derived` names what was, so the UI can say so.
 *  - **Pass `docStats` for a track no edit touched.** Deriving its geometry
 *    anew is not free: the derivations here are endpoint approximations, and
 *    `mean_speed_um_min` from net displacement over duration is a *different
 *    estimator* from the one the statistics pass ran — measured on this repo's
 *    own synthetic movie it disagrees by up to 48%, and `speed_sd_um_min` and
 *    `msd_alpha` are deliberately not derivable at all, so they would blank
 *    out. Rebuilding an untouched track must not change a number, so it goes
 *    through the same `num(doc[k], NaN)` path as document load and ends up
 *    with the same `stats.derived` — usually empty.
 *
 * `segments` are supplied only for an untouched track. A geometry edit makes
 * every old phase boundary and fitted rate stale, so curation passes an empty
 * list until Python recomputes dynamics from the curated trajectory. Status-
 * only review still passes the document segments byte-for-byte.
 */
export function makeTrack(id, index, frames, ys, xs, gaps, detIds, calib, segments, docStats) {
  const n = frames.length;
  if (n === 0) return null;
  const fArr = frames instanceof Int32Array ? frames : Int32Array.from(frames);
  // Float64, not Float32. `ys`/`xs` are the only surviving record of where a
  // point is, and they are read by two different masters: `overlay.js` draws
  // from them, where single precision would be invisible and cheaper, and
  // `curate.js` writes them into the curation log and `mtrack.groundtruth.v1`,
  // where it is neither. Single precision cost the fourth decimal — 4095.1234
  // exported as 4095.1233 — so a curation log that recorded a hand-placed point
  // and the ground truth exported from the same session disagreed about where
  // it was. One array serves both, so it is held at the precision the stricter
  // consumer needs: 8 bytes a coordinate, 48 MB of ys+xs at the 3,000,000-point
  // ceiling rather than 24, and under 1 MB extra on a result of realistic size.
  // `speed` and `proj` below stay Float32Array — they are derived display
  // quantities that reach a colour ramp and a chart, and no export.
  const yArr = ys instanceof Float64Array ? ys : Float64Array.from(ys);
  const xArr = xs instanceof Float64Array ? xs : Float64Array.from(xs);
  const gArr = gaps instanceof Uint8Array ? gaps : Uint8Array.from(gaps || new Array(n).fill(0));
  const dArr = detIds instanceof Float64Array
    ? detIds
    : Float64Array.from(detIds || new Array(n).fill(-1));

  const startFrame = fArr[0];
  const endFrame = fArr[n - 1];
  let nGaps = 0;
  for (let i = 0; i < n; i++) if (gArr[i]) nGaps++;

  const stats = {};
  // `num(..., NaN)` and not a bare read: `docStats` may be a statistics block
  // from a hostile document, and a string "fast" must land as NaN — i.e. as
  // something to derive — rather than propagate into the arithmetic below.
  for (const k of STAT_KEYS) stats[k] = docStats ? num(docStats[k], NaN) : NaN;
  if (!calib.hasTemporal) stats.duration_s = NaN;
  if (!calib.hasSpatial) {
    stats.displacement_um = NaN;
    stats.path_length_um = NaN;
  }
  if (!calib.physical) {
    stats.mean_speed_um_min = NaN;
    stats.speed_sd_um_min = NaN;
  }
  stats.n_points = n - nGaps;
  stats.n_gaps = nGaps;
  stats.start_frame = startFrame;
  stats.end_frame = endFrame;
  stats.track_id = id;
  stats.derived = deriveMissingStats(stats, fArr, yArr, xArr, calib);

  // Selected before the projection because the projection is oriented by them.
  // Curation supplies no segments after a geometry edit: an old phase boundary
  // over new points is not a measurement and must not reach this constructor.
  const keptSegments = [];
  for (const s of segments || []) {
    if (s.endFrame < startFrame || s.startFrame > endFrame) continue;
    keptSegments.push(s);
  }

  const speed = instantaneousSpeed(fArr, yArr, xArr, calib);
  const proj = projectedDistance(fArr, yArr, xArr, calib.distanceScale, keptSegments);
  let maxSpeed = 0;
  for (let i = 0; i < n; i++) if (speed[i] > maxSpeed) maxSpeed = speed[i];

  return {
    id,
    index,
    n,
    frames: fArr,
    ys: yArr,
    xs: xArr,
    gaps: gArr,
    detIds: dArr,
    startFrame,
    endFrame,
    stats,
    segments: keptSegments,
    speed,
    proj,
    maxSpeed,
    color: trackColor(id),
  };
}

/**
 * Rebuild every index that depends on the track list: `trackById`, the
 * per-frame (trackIndex, pointIndex) pairs the overlay draws from, and the
 * colour scales. Call after any structural edit.
 *
 * `nFrames` is deliberately NOT recomputed. The timeline belongs to the movie,
 * not to the tracks: shortening it because the last track was rejected would
 * make frames of real imagery unreachable.
 */
export function rebuildIndex(model) {
  const tracks = model.tracks;
  tracks.sort((a, b) => a.id - b.id);
  tracks.forEach((t, i) => { t.index = i; });
  model.trackById = new Map(tracks.map((t) => [t.id, t]));

  const nFrames = model.nFrames;
  const counts = new Int32Array(nFrames);
  for (const t of tracks) {
    for (let i = 0; i < t.n; i++) {
      const f = t.frames[i];
      if (f >= 0 && f < nFrames) counts[f]++;
    }
  }
  const perFrame = new Array(nFrames);
  const cursor = new Int32Array(nFrames);
  for (let f = 0; f < nFrames; f++) perFrame[f] = new Int32Array(counts[f] * 2);
  for (const t of tracks) {
    for (let i = 0; i < t.n; i++) {
      const f = t.frames[i];
      if (f < 0 || f >= nFrames) continue;
      const c = cursor[f]++;
      perFrame[f][c * 2] = t.index;
      perFrame[f][c * 2 + 1] = i;
    }
  }
  model.perFrame = perFrame;

  // The speed ramp is clipped at the 98th percentile, exactly as at build time,
  // so the legend keeps meaning the same thing after an edit.
  let speedMax = 0;
  let durationMax = 0;
  const allSpeeds = [];
  for (const t of tracks) {
    if (t.maxSpeed > speedMax) speedMax = t.maxSpeed;
    const d = t.stats.display_duration;
    if (isNum(d) && d > durationMax) durationMax = d;
    for (let i = 0; i < t.n; i++) allSpeeds.push(t.speed[i]);
  }
  allSpeeds.sort((a, b) => a - b);
  const speedHi = allSpeeds.length
    ? allSpeeds[Math.min(allSpeeds.length - 1, Math.floor(allSpeeds.length * 0.98))]
    : 0;
  model.scales.speedMax = speedHi > 0 ? speedHi : speedMax || 1;
  model.scales.durationMax = durationMax || 1;
  return model;
}

/**
 * Which frame the viewer should *open* on — a property of the initial view,
 * never of the movie or the result. Frame 0 stays exactly where it was.
 *
 * Frame 0 of a real acquisition is usually empty of tracks: linking needs a few
 * frames of evidence before it will commit to one, so the earliest `start_frame`
 * in a result is rarely 0. A viewer that always opens at 0 therefore opens on
 * sensor noise and shows nothing of what it was run to show.
 *
 * The rule: **the earliest frame carrying at least half of the most tracks this
 * movie ever shows at once.** Half is a low bar reached early, on purpose — the
 * job is to land on evidence, not to hunt for the prettiest frame, and skipping
 * further than necessary costs the viewer more of the movie than it buys.
 *
 * It degenerates the right way on movies unlike the demo. Tracks that run from
 * frame 0 make frame 0 at or above half the peak, so the viewer opens at 0 and
 * nothing changes. A single track peaks at one, so it opens where that track
 * starts. A result with no tracks has no peak to halve and opens at 0, which is
 * the only honest answer when there is nothing to open on.
 *
 * Counted from `perFrame`, so this is the number of comets actually drawn at
 * that frame rather than a separate notion of liveness that could disagree with
 * what is on screen.
 */
export function openingFrame(model) {
  const perFrame = model.perFrame;
  const nFrames = model.nFrames;
  if (!perFrame || nFrames < 1) return { frame: 0, count: 0, peak: 0 };
  let peak = 0;
  for (let f = 0; f < nFrames; f++) {
    const c = perFrame[f].length >> 1;
    if (c > peak) peak = c;
  }
  if (peak < 1) return { frame: 0, count: 0, peak: 0 };
  const target = Math.ceil(peak / 2);
  for (let f = 0; f < nFrames; f++) {
    const c = perFrame[f].length >> 1;
    if (c >= target) return { frame: f, count: c, peak };
  }
  return { frame: 0, count: perFrame[0].length >> 1, peak };
}

/** Index of the point at exactly `frame`, or -1. Frames are sorted. */
export function pointAtFrame(track, frame) {
  let lo = 0;
  let hi = track.n - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const f = track.frames[mid];
    if (f === frame) return mid;
    if (f < frame) lo = mid + 1; else hi = mid - 1;
  }
  return -1;
}

/** Index of the last point at or before `frame`, or -1. */
export function pointBefore(track, frame) {
  let lo = 0;
  let hi = track.n - 1;
  let best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (track.frames[mid] <= frame) { best = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return best;
}

/* ── detections ────────────────────────────────────────────────────── */

/**
 * The detections block, or null when the result did not carry one.
 *
 * `"detections": []` and `"detections": null` are two different table states,
 * but the authoritative count is `summary.n_detections`. A present table is
 * countable and is cross-checked against it; an omitted table may still carry a
 * historical numeric count, or null when the document cannot reconstruct one.
 * The Python side keeps table presence apart with `Result.detections_present`.
 *
 * So: null only for an absent block. A present block returns its structure
 * whatever its length, and callers asking "is there anything to draw" ask
 * `count`; callers reporting the scientific count use `model.detectionCount`.
 */
function parseDetections(raw, nFrames, sourceBounds) {
  if (raw === null || raw === undefined) return null;
  if (!Array.isArray(raw)) {
    // Not an array and not absent. Reading this as "the detector found
    // nothing" would invent a detector run out of malformed input, which is
    // the same fabrication in the opposite direction.
    throw new ViewerError('result.detections must be an array or null.');
  }
  const rows = raw;
  if (rows.length > VIEWER_LIMITS.detections) {
    throw new ViewerError(
      'The bundle contains more than ' + VIEWER_LIMITS.detections + ' detections.'
    );
  }
  const byFrame = new Map();
  const ids = new Set();
  let kept = 0;
  for (let index = 0; index < rows.length; index++) {
    const d = rows[index];
    if (!d || typeof d !== 'object' || Array.isArray(d)) {
      throw new ViewerError('Detection ' + index + ' is not an object.');
    }
    const fi = modelWholeNumber(d.frame, 'detection frame');
    const y = finiteNumber(d.y_px, 'detection y_px');
    const x = finiteNumber(d.x_px, 'detection x_px');
    const detId = modelWholeNumber(d.id, 'detection id');
    if (fi >= nFrames) {
      throw new ViewerError(
        'Detection frame ' + fi + ' is outside the declared ' + nFrames + '-frame timeline.'
      );
    }
    if (sourceBounds.height !== null && (y < 0 || y >= sourceBounds.height)) {
      throw new ViewerError('Detection y_px is outside the declared source image.');
    }
    if (sourceBounds.width !== null && (x < 0 || x >= sourceBounds.width)) {
      throw new ViewerError('Detection x_px is outside the declared source image.');
    }
    if (ids.has(detId)) throw new ViewerError('The bundle contains duplicate detection id ' + detId + '.');
    ids.add(detId);
    // These five fields are required by mtrack.result.v1 even though only the
    // first two are surfaced in curated point exports. Accepting an omitted or
    // string-valued photometry field here would let the standalone viewer open
    // a document the Python and connector validators reject, then silently
    // turn the corruption into an empty CSV cell.
    const intensity = nullableFiniteNumber(d.intensity, 'detection intensity');
    const snr = nullableFiniteNumber(d.snr, 'detection snr');
    nullableFiniteNumber(d.sigma_px, 'detection sigma_px');
    nullableFiniteNumber(d.angle_rad, 'detection angle_rad');
    nullableFiniteNumber(d.elongation, 'detection elongation');
    let list = byFrame.get(fi);
    if (!list) { list = []; byFrame.set(fi, list); }
    list.push({
      y,
      x,
      snr,
      intensity,
      // Carried so a curated points export can join photometry back onto the
      // points it belongs to, and only onto those.
      detId,
    });
    kept++;
  }
  return { byFrame, count: kept };
}

/** `params.viewer.simulation` (mtrack synth --html): the preset and the true
 *  growth rate the simulator used, or null for a real movie. */
function parseSimulation(result) {
  const viewer = result && result.params && typeof result.params === 'object' ? result.params.viewer : null;
  const raw = viewer && typeof viewer === 'object' ? viewer.simulation : null;
  if (!raw || typeof raw !== 'object') return null;
  return {
    preset: typeof raw.preset === 'string' ? raw.preset.slice(0, 40) : '',
    trueGrowth: isNum(raw.true_growth_rate_um_min) ? raw.true_growth_rate_um_min : null,
  };
}

/* ── direction context ─────────────────────────────────────────────── */

/**
 * The cell body, when the result carries one: `cell_body` (or
 * `biology.cell_body`) in the shape `mtrack biology` writes, with `found`
 * true and a finite `centre_yx` in source pixels. Anything else is null, and
 * the Direction colouring falls back to the growth angle.
 */
export function parseCellBody(result) {
  const viewerBlock = result && typeof result === 'object' && result.params && typeof result.params === 'object'
    && result.params.viewer && typeof result.params.viewer === 'object'
    ? result.params.viewer.cell_body : null;
  const raw = result && typeof result === 'object'
    ? (result.cell_body || (result.biology && result.biology.cell_body) || viewerBlock || null)
    : null;
  if (!raw || typeof raw !== 'object' || raw.found !== true) return null;
  const c = raw.centre_yx;
  if (!Array.isArray(c) || c.length !== 2 || !c.every((v) => typeof v === 'number' && Number.isFinite(v))) return null;
  return { y: c[0], x: c[1], segments: parseDirectionSegments(raw.segments) };
}

/**
 * The biology table's own away/toward rows (`segments.away`, `segments.toward`,
 * each `[track_id, start_frame, end_frame]`, from mtrack.biology.viewer_cell_body),
 * as track id -> rows. Null when absent: the colours then use each track's ends.
 * One rule: the share of green rows is the table's away share.
 */
function parseDirectionSegments(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const byTrack = new Map();
  let n = 0;
  for (const kind of ['away', 'toward']) {
    for (const row of arr(raw[kind])) {
      if (!Array.isArray(row) || row.length !== 3 || !row.every((v) => Number.isSafeInteger(v))) continue;
      let list = byTrack.get(row[0]);
      if (!list) { list = []; byTrack.set(row[0], list); }
      list.push({ start: row[1], end: row[2], kind });
      n++;
    }
  }
  return n ? byTrack : null;
}

/** Growth-rate blocking codes that mean the links join the wrong comets: a
 *  linking distance that reaches neighbours, or tracks that zigzag. */
const UNRELIABLE_LINK_CODES = new Set(['linking_too_permissive', 'tracks_not_directed']);

/** Whether the growth rate is withheld for a linking reason, read from
 *  `qc.trust` and never recomputed. A gate that truncates growth counts only
 *  in its crowded form, whose reason says a longer one joins neighbours. */
export function linksUnreliableFrom(trust) {
  if (!trust || trust.state !== 'present' || !trust.growth) return false;
  if (trust.growth.status !== 'withheld') return false;
  return trust.growth.blocking.some((r) => UNRELIABLE_LINK_CODES.has(r.code)
    || (r.code === 'linking_gate_truncates_growth' && /neighbou?r/i.test(r.reason)));
}

/* ── flags & summary ───────────────────────────────────────────────── */

/**
 * A `*_track_ids` list from the QC block, as an id lookup.
 *
 * Hostile-input rules apply: anything that is not a finite number is dropped
 * rather than becoming a `NaN` member that can never match a track.
 */
function parseTrackIdSet(raw) {
  const out = new Set();
  for (const v of arr(raw)) {
    const n = num(v, NaN);
    if (Number.isSafeInteger(n) && n >= 0) out.add(n);
  }
  return out;
}

function pathSpeedReportNumber(value, path) {
  if (value === null) return null;
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ViewerError(path + ' must be a finite number or null.');
  }
  return value;
}

function sameMetric(left, right) {
  return left === right || (
    typeof left === 'number' && typeof right === 'number' &&
    Math.abs(left - right) <= 1e-6 + Math.max(Math.abs(left), Math.abs(right)) * 1e-12
  );
}

/**
 * Read QC's non-destructive path-speed reporting receipt.
 *
 * `summary` and every track statistic remain the raw analysis record. This
 * receipt is the only place a display learns which raw speeds QC excluded from
 * its qualified median. It is deliberately strict when present: silently
 * accepting a mismatched denominator would make a precise-looking median refer
 * to an unknown population.
 */
function parsePathSpeedReport(raw, unreliableRaw, qcMedian, tracks, summary, params) {
  if (raw === undefined) return null;
  const report = requireObject(raw, 'result.qc.path_speed_report');
  const keys = [
    'raw_median_um_min', 'reportable_median_um_min',
    'n_tracks_considered', 'n_tracks_eligible', 'n_tracks_excluded',
    'n_tracks_unavailable', 'exclusion_reason', 'population_scope',
  ];
  if (Object.keys(report).length !== keys.length ||
      keys.some((key) => !Object.prototype.hasOwnProperty.call(report, key))) {
    throw new ViewerError('result.qc.path_speed_report must contain exactly its eight receipt fields.');
  }
  if (report.exclusion_reason !== 'path_speed_unreliable') {
    throw new ViewerError('result.qc.path_speed_report.exclusion_reason must be "path_speed_unreliable".');
  }
  if (report.population_scope !== 'all_tracks' && report.population_scope !== 'non_rejected') {
    throw new ViewerError('result.qc.path_speed_report.population_scope must be "all_tracks" or "non_rejected".');
  }
  const curation = params && typeof params.curation === 'object' && !Array.isArray(params.curation)
    ? params.curation
    : null;
  if (curation?.qc_scope === 'non_rejected' && report.population_scope !== 'non_rejected') {
    throw new ViewerError('result.qc.path_speed_report.population_scope must be "non_rejected" when params.curation.qc_scope is "non_rejected".');
  }
  const rawMedian = pathSpeedReportNumber(
    report.raw_median_um_min, 'result.qc.path_speed_report.raw_median_um_min',
  );
  const reportableMedian = pathSpeedReportNumber(
    report.reportable_median_um_min,
    'result.qc.path_speed_report.reportable_median_um_min',
  );
  const considered = modelWholeNumber(
    report.n_tracks_considered, 'result.qc.path_speed_report.n_tracks_considered',
  );
  const eligible = modelWholeNumber(
    report.n_tracks_eligible, 'result.qc.path_speed_report.n_tracks_eligible',
  );
  const excluded = modelWholeNumber(
    report.n_tracks_excluded, 'result.qc.path_speed_report.n_tracks_excluded',
  );
  const unavailable = modelWholeNumber(
    report.n_tracks_unavailable, 'result.qc.path_speed_report.n_tracks_unavailable',
  );
  if (considered !== eligible + excluded) {
    throw new ViewerError('result.qc.path_speed_report considered tracks must equal eligible plus excluded tracks.');
  }

  const unreliable = new Set();
  for (const value of arr(unreliableRaw)) {
    const id = num(value, NaN);
    if (!Number.isSafeInteger(id) || id < 0 || unreliable.has(id)) {
      throw new ViewerError('result.qc.path_speed_unreliable_track_ids must be unique safe track ids when path_speed_report is present.');
    }
    unreliable.add(id);
  }
  const population = report.population_scope === 'non_rejected'
    ? tracks.filter((track) => track.status !== 'rejected')
    : tracks;
  const measured = population.filter((track) =>
    !track.stats.derived.includes('mean_speed_um_min') && isNum(track.stats.mean_speed_um_min),
  );
  // `population_scope` makes curation explicit. Do not silently apply a
  // current viewer filter to an all-tracks receipt, or the denominator drifts.
  const populationIds = new Set(population.map((track) => track.id));
  for (const id of unreliable) {
    if (!populationIds.has(id)) {
      throw new ViewerError('result.qc.path_speed_unreliable_track_ids contains a track outside the report population.');
    }
  }
  // The historical diagnostic list may also identify a source track whose
  // raw physical speed is unavailable. It remains auditable, but it cannot
  // increment the receipt's exclusion count or change a nonexistent median.
  const measuredIds = new Set(measured.map((track) => track.id));
  const excludedIds = new Set([...unreliable].filter((id) => measuredIds.has(id)));
  if (considered !== measured.length || unavailable !== population.length - measured.length ||
      excluded !== excludedIds.size || eligible !== measured.length - excludedIds.size) {
    throw new ViewerError('result.qc.path_speed_report counts do not match the raw per-track path speeds.');
  }
  const measuredMedian = median(measured.map((track) => track.stats.mean_speed_um_min));
  const eligibleMedian = median(measured
    .filter((track) => !excludedIds.has(track.id))
    .map((track) => track.stats.mean_speed_um_min));
  if ((rawMedian === null) !== !isNum(measuredMedian) ||
      (rawMedian !== null && !sameMetric(rawMedian, measuredMedian))) {
    throw new ViewerError('result.qc.path_speed_report.raw_median_um_min disagrees with the raw per-track speeds.');
  }
  if ((reportableMedian === null) !== !isNum(eligibleMedian) ||
      (reportableMedian !== null && !sameMetric(reportableMedian, eligibleMedian))) {
    throw new ViewerError('result.qc.path_speed_report.reportable_median_um_min disagrees with the eligible raw speeds.');
  }
  for (const key of ['median_path_speed_um_min', 'median_speed_um_min']) {
    const summaryMedian = summary[key];
    if (summaryMedian === undefined || summaryMedian === null) continue;
    if (typeof summaryMedian !== 'number' || !Number.isFinite(summaryMedian) ||
        rawMedian === null || !sameMetric(rawMedian, summaryMedian)) {
      throw new ViewerError('result.qc.path_speed_report.raw_median_um_min disagrees with result.summary.' + key);
    }
  }
  const qcAlias = pathSpeedReportNumber(qcMedian, 'result.qc.median_speed_um_min');
  // This is an alias, not a separately rounded recomputation: writers copy the
  // reportable field into it. Keep it byte-for-value exact across readers.
  if (qcAlias !== reportableMedian) {
    throw new ViewerError('result.qc.median_speed_um_min must equal the reportable path-speed median.');
  }
  return {
    rawMedian,
    reportableMedian,
    considered,
    eligible,
    excluded,
    unavailable,
    unreliable,
    excludedIds,
    populationScope: report.population_scope,
  };
}

const FLAG_RANK = { error: 0, warn: 1, info: 2 };

/**
 * Normalise, de-duplicate and severity-sort the QC flags.
 *
 * De-duplication is by `code`, keeping the most severe and — within a severity —
 * the longest message, which is reliably the more specific wording. Two
 * producers emitting the same code with different text has happened, and a user
 * counting findings must not see one issue twice.
 */
function parseFlags(raw) {
  if (!Array.isArray(raw)) {
    throw new ViewerError('result.qc.flags must be an array.');
  }
  const byCode = new Map();
  let duplicates = 0;
  for (let index = 0; index < raw.length; index++) {
    const f = raw[index];
    if (!f || typeof f !== 'object' || Array.isArray(f)) {
      throw new ViewerError('result.qc.flags[' + index + '] must be an object.');
    }
    const level = f.level;
    if (level !== 'warn' && level !== 'error' && level !== 'info') {
      throw new ViewerError(
        'result.qc.flags[' + index + '].level must be "info", "warn", or "error".'
      );
    }
    if (typeof f.code !== 'string' || !f.code) {
      throw new ViewerError('result.qc.flags[' + index + '].code must be a non-empty string.');
    }
    if (typeof f.message !== 'string' || !f.message) {
      throw new ViewerError('result.qc.flags[' + index + '].message must be a non-empty string.');
    }
    const flag = {
      level,
      code: f.code,
      message: f.message,
    };
    const prev = byCode.get(flag.code);
    if (!prev) {
      byCode.set(flag.code, flag);
      continue;
    }
    duplicates++;
    const moreSevere = FLAG_RANK[flag.level] < FLAG_RANK[prev.level];
    const sameSeverityButFuller =
      FLAG_RANK[flag.level] === FLAG_RANK[prev.level] &&
      flag.message.length > prev.message.length;
    if (moreSevere || sameSeverityButFuller) byCode.set(flag.code, flag);
  }
  const out = Array.from(byCode.values());
  out.sort((a, b) => FLAG_RANK[a.level] - FLAG_RANK[b.level]);
  out.duplicatesRemoved = duplicates;
  return out;
}

const TRUST_STATUSES = new Set(['usable', 'usable_with_caveats', 'withheld', 'not_measured']);

/**
 * `qc.trust`, read and never recomputed (docs/CONTRACT.md, "Trust per
 * quantity"). Python decides, for the growth rate and for the event rates,
 * whether the number can be used; this page prints what it decided.
 *
 * Returns `{ state: 'absent' }` for a file written before the block existed,
 * `{ state: 'unreadable', problem }` for a block of the wrong shape, and
 * otherwise `{ state: 'present', growth, events, routine }`. A broken block is
 * not a reason to refuse the whole page, but it is never read as "usable".
 */
function parseTrust(raw) {
  if (raw === undefined || raw === null) return { state: 'absent' };
  const bad = (problem) => ({ state: 'unreadable', problem });
  if (typeof raw !== 'object' || Array.isArray(raw)) return bad('qc.trust is not an object');
  const reasons = (list, where) => {
    if (list === undefined) return [];
    if (!Array.isArray(list)) throw new Error(where + ' is not a list');
    return list.map((item, index) => {
      if (!item || typeof item !== 'object' || typeof item.reason !== 'string') {
        throw new Error(where + '[' + index + '] has no reason');
      }
      return {
        code: typeof item.code === 'string' ? item.code : '',
        source: typeof item.source === 'string' ? item.source : '',
        reason: item.reason,
      };
    });
  };
  const quantity = (key) => {
    const entry = raw[key];
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      throw new Error('qc.trust.' + key + ' is missing');
    }
    if (!TRUST_STATUSES.has(entry.status)) {
      throw new Error('qc.trust.' + key + '.status is not one of the four statuses');
    }
    if (typeof entry.line !== 'string' || !entry.line.trim()) {
      throw new Error('qc.trust.' + key + '.line is missing');
    }
    const blocking = reasons(entry.blocking, 'qc.trust.' + key + '.blocking');
    if ((entry.status === 'withheld') !== (blocking.length > 0)) {
      throw new Error('qc.trust.' + key + ' is withheld exactly when it has a blocking reason');
    }
    return {
      status: entry.status,
      blocking,
      caveats: reasons(entry.caveats, 'qc.trust.' + key + '.caveats'),
      line: entry.line.trim(),
    };
  };
  try {
    // Required, as `mtrack.trust.is_trust_block` requires it: the gallery and
    // the region page apply the same rule, so all three pages agree on a file.
    const routine = raw.routine_notes;
    if (!Array.isArray(routine) || routine.some((code) => typeof code !== 'string')) {
      throw new Error('qc.trust.routine_notes is not a list of flag codes');
    }
    return {
      state: 'present',
      growth: quantity('growth_rate'),
      events: quantity('event_rates'),
      routine: routine.slice(),
    };
  } catch (err) {
    return bad(err.message);
  }
}

/**
 * The words of `params.viewer.trust` over `qc.trust`, for a result stored
 * under older trust rules. `qc.trust` is identity-covered and a curation log
 * binds to that identity, so Python leaves it as stored and puts the block the
 * current rules give in the transport metadata. The page takes the newer block
 * only when it decides the same status for both quantities, so the refresh can
 * change wording and never what is usable.
 */
function refreshedTrust(stored, transport) {
  if (stored.state !== 'present' || transport === undefined || transport === null) return stored;
  const fresh = parseTrust(transport);
  if (fresh.state !== 'present') return stored;
  if (fresh.growth.status !== stored.growth.status || fresh.events.status !== stored.events.status) {
    return stored;
  }
  return fresh;
}

/**
 * Which calibration axes a blocking reason of `qc.trust` names. A reason with
 * source `calibration` names the pixel size or the frame interval by its code;
 * one whose code names neither makes both axes suspect.
 */
function calibrationSuspects(trust) {
  const out = { spatial: false, temporal: false };
  if (!trust || trust.state !== 'present') return out;
  for (const entry of [trust.growth, trust.events]) {
    for (const r of entry.blocking) {
      if (r.source !== 'calibration') continue;
      const pixel = /pixel/.test(r.code);
      const interval = /interval/.test(r.code);
      if (pixel || !interval) out.spatial = true;
      if (interval || !pixel) out.temporal = true;
    }
  }
  return out;
}

/** Required top-level summary fields, including the null/zero count boundary. */
function parseSummary(raw, detections, storedTrackCount) {
  const summary = requireObject(raw, 'result.summary');
  const required = [
    'n_detections', 'n_tracks', 'n_tracks_analysed', 'min_track_length_frames',
  ];
  for (const key of required) {
    if (!Object.prototype.hasOwnProperty.call(summary, key)) {
      throw new ViewerError('result.summary.' + key + ' is required.');
    }
  }

  let nDetections = null;
  if (summary.n_detections !== null) {
    nDetections = modelWholeNumber(summary.n_detections, 'summary.n_detections');
  }
  const nTracks = modelWholeNumber(summary.n_tracks, 'summary.n_tracks');
  const nAnalysed = modelWholeNumber(
    summary.n_tracks_analysed, 'summary.n_tracks_analysed'
  );
  if (nAnalysed > nTracks) {
    throw new ViewerError('summary.n_tracks_analysed must not exceed summary.n_tracks.');
  }
  if (nAnalysed > storedTrackCount) {
    throw new ViewerError('summary.n_tracks_analysed must not exceed the stored tracks length.');
  }
  if (summary.min_track_length_frames !== null) {
    modelWholeNumber(
      summary.min_track_length_frames, 'summary.min_track_length_frames', undefined, 1
    );
  }
  if (detections !== null) {
    if (nDetections === null) {
      throw new ViewerError(
        'summary.n_detections cannot be null while result.detections is present.'
      );
    }
    if (nDetections !== detections.count) {
      throw new ViewerError(
        'summary.n_detections must equal result.detections.length when the table is present.'
      );
    }
  }
  return { value: summary, nDetections };
}

/** A marker-mode carrier is tri-state: true, false, or an explicit null. */
function markerModeCarrier(record, field, out) {
  if (!record || typeof record !== 'object' || Array.isArray(record)) return;
  if (!Object.prototype.hasOwnProperty.call(record, 'comet_mode')) return;
  const value = record.comet_mode;
  if (value !== true && value !== false && value !== null) {
    throw new ViewerError(field + '.comet_mode must be true, false, or null.');
  }
  out.push({ field: field + '.comet_mode', value });
}

/**
 * Resolve the scientific marker modality without ever treating missing as false.
 *
 * Current documents carry it in summary/params/QC. Stable modality flags remain
 * a compatibility signal for older v1 documents, but contradicting carriers are
 * rejected instead of letting whichever surface happened to look first win.
 */
function resolveCometMode(summary, params, qc, flags, rawTracks) {
  const carriers = [];
  if (
    summary.dynamics !== undefined && summary.dynamics !== null &&
    (typeof summary.dynamics !== 'object' || Array.isArray(summary.dynamics))
  ) {
    throw new ViewerError('summary.dynamics must be an object or null.');
  }
  if (
    params.dynamics !== undefined && params.dynamics !== null &&
    (typeof params.dynamics !== 'object' || Array.isArray(params.dynamics))
  ) {
    throw new ViewerError('params.dynamics must be an object or null.');
  }
  markerModeCarrier(summary.dynamics, 'summary.dynamics', carriers);
  markerModeCarrier(params.dynamics, 'params.dynamics', carriers);
  markerModeCarrier(qc, 'qc', carriers);

  let mode;
  if (carriers.length) {
    mode = carriers[0].value;
    for (const carrier of carriers.slice(1)) {
      if (carrier.value !== mode) {
        throw new ViewerError(
          'Marker-mode carriers contradict one another (' + carriers[0].field + ' and ' +
          carrier.field + ').'
        );
      }
    }
  }

  const hasCometFlag = flags.some((flag) => flag.code === 'segments_from_comets');
  const hasTipFlag = flags.some((flag) => flag.code === 'labelled_tip_mode_asserted');
  const hasUnknownFlag = flags.some((flag) => flag.code === 'marker_mode_unrecorded');
  if (hasCometFlag && hasTipFlag) {
    throw new ViewerError('The result carries both comet-mode and labelled-tip-mode flags.');
  }
  if (hasCometFlag) {
    if (carriers.length && mode !== true) {
      throw new ViewerError('The segments_from_comets flag contradicts the recorded marker mode.');
    }
    mode = true;
  }
  if (hasTipFlag) {
    if (carriers.length && mode !== false) {
      throw new ViewerError('The labelled_tip_mode_asserted flag contradicts the recorded marker mode.');
    }
    mode = false;
  }
  if (hasUnknownFlag && carriers.length && mode !== null) {
    throw new ViewerError('The marker_mode_unrecorded flag contradicts the recorded marker mode.');
  }

  const hasSegments = rawTracks.some(
    (track) => track && Array.isArray(track.segments) && track.segments.length > 0
  );
  if (mode === undefined) mode = hasSegments ? null : false;
  if (mode === null && !hasSegments) {
    throw new ViewerError('A null marker mode is only valid when dynamics produced segments.');
  }
  return {
    cometMode: mode,
    source: carriers.length ? carriers.map((carrier) => carrier.field).join(', ') :
      hasCometFlag ? 'segments_from_comets flag' :
        hasTipFlag ? 'labelled_tip_mode_asserted flag' : 'not recorded',
    unrecorded: mode === null,
  };
}

const INCOMPLETE_CALIBRATION_INVALID_FLAG_CODES = new Set([
  'segments_from_comets',
  'labelled_tip_mode_asserted',
  'dynamics_below_phase_resolution',
  'catastrophe_near_sampling_ceiling',
  'border_censoring_informative',
  'catastrophe_bracket_inverted',
]);

const DYNAMICS_SUMMARY_FIELDS = new Set([
  'growth_rate_um_min',
  'shrink_rate_um_min',
  'catastrophe_freq_per_min',
  'catastrophe_freq_per_um',
  'rescue_freq_per_min',
  'transition_counts',
  'percent_time',
  'dynamicity_um_min',
]);

function flagMessageAxes(message) {
  const lower = message.toLowerCase();
  return {
    spatial: /(?:µm|μm|\bum\b|\bmicromet(?:er|re)s?\b)/.test(lower),
    temporal: /(?:\/min\b|\bper\s+min(?:ute)?s?\b|\bmin(?:ute)?s?\b|\bseconds?\b|\bs\/frame\b)/.test(lower),
  };
}

function calibrationSafeFlag(flag, calib) {
  const axes = flagMessageAxes(flag.message);
  if (flag.code === 'implausible_speed') {
    axes.spatial = true;
    axes.temporal = true;
  }
  if ((axes.spatial && !calib.hasSpatial) || (axes.temporal && !calib.hasTemporal)) {
    return {
      ...flag,
      message: 'Original QC detail withheld because it referenced a physical quantity whose ' +
        'required calibration was not established. Supply the missing calibration and re-run ' +
        'QC before interpreting this flag.',
    };
  }
  return flag;
}

function flagsForCalibration(parsed, calib) {
  if (calib.physical) return parsed;
  const out = parsed
    .filter((flag) => !INCOMPLETE_CALIBRATION_INVALID_FLAG_CODES.has(flag.code))
    .map((flag) => calibrationSafeFlag(flag, calib));
  out.duplicatesRemoved = parsed.duplicatesRemoved;
  return out;
}

function summaryForCalibration(raw, physical) {
  if (physical) return raw;
  const out = { ...raw };
  for (const field of DYNAMICS_SUMMARY_FIELDS) delete out[field];
  if (Object.prototype.hasOwnProperty.call(out, 'dynamics')) {
    out.dynamics = {
      status: 'skipped',
      reason: 'incomplete calibration',
    };
  }
  return out;
}

/** Withhold quantities whose observability requires a known non-comet marker. */
function summaryForMarkerMode(raw, cometMode) {
  if (cometMode === false) return raw;
  const out = { ...raw };
  out.shrink_rate_um_min = null;
  out.rescue_freq_per_min = null;
  out.dynamicity_um_min = null;
  if (out.percent_time && typeof out.percent_time === 'object' && !Array.isArray(out.percent_time)) {
    out.percent_time = { ...out.percent_time, shrink: null };
  }
  // A transition matrix names biological shrink/pause states. With comet or
  // unknown modality, the same rows are only operational motion classes and
  // must not survive under the biological field name.
  out.transition_counts = null;
  return out;
}

/* ── entry point ───────────────────────────────────────────────────── */

function plainRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

/** Source frame indices in analysis order, before any viewer subsampling. */
function parseSourceFrameIndices(load, nFrames) {
  const total = load.source_n_frames;
  let indices = Array.isArray(load.source_frame_indices) ? load.source_frame_indices : null;
  if (!indices && Array.isArray(load.frame_range)) {
    const [start, , step] = load.frame_range;
    let first = start ?? 0;
    const by = step ?? 1;
    if (!Number.isSafeInteger(first) || !Number.isSafeInteger(by) || by < 1) return null;
    if (first < 0) {
      if (!Number.isSafeInteger(total) || total < nFrames) return null;
      first = Math.max(0, total + first);
    }
    indices = Array.from({ length: nFrames }, (_, i) => first + i * by);
  }
  if (!indices || indices.length !== nFrames) return null;
  const limit = Number.isSafeInteger(total) && total >= nFrames ? total : Infinity;
  return indices.every((v, i) => Number.isSafeInteger(v) && v >= 0 && v < limit &&
    (i === 0 || v > indices[i - 1])) ? indices : null;
}

/** The window named in the header, with step 0 for an uneven selection. */
function parseSourceWindow(indices, total) {
  if (!indices?.length || !Number.isInteger(total) || total < indices.length) return null;
  const nFrames = indices.length;
  const first = indices[0];
  const last = indices[nFrames - 1];
  if (first === 0 && last === total - 1 && nFrames === total) return null;
  const step = nFrames > 1 ? indices[1] - indices[0] : 1;
  const even = step >= 1 && indices.every((v, i) => v === first + i * step);
  return { first, last, step: even ? step : 0, total };
}

/** Displayed timeline frame to zero-based source movie frame. */
export function sourceFrameAt(model, frame) {
  const analysed = frame * (model.calib?.frameStride ?? 1);
  return model.sourceFrameIndices?.[analysed] ?? analysed;
}

/** Find the exact displayed frame, or -1 for a source frame absent here. */
export function timelineFrameAtSource(model, frame) {
  const analysed = model.sourceFrameIndices ? model.sourceFrameIndices.indexOf(frame) : frame;
  const displayed = analysed / (model.calib?.frameStride ?? 1);
  return Number.isInteger(displayed) && displayed >= 0 && displayed < model.nFrames ? displayed : -1;
}

/**
 * Pending assistant decisions a curated result carries in
 * `params.curation.authorship`, or null when it carries none.
 *
 * Read the way `_seed_authorship` in curation.py reads them: a list that is
 * not a list, and an entry that is not a whole number, are skipped. The block
 * is covered by the result identity, so it cannot change without changing the
 * id the next log binds to.
 */
function parseCurationAuthorship(params) {
  const curation = plainRecord(params.curation);
  const authorship = curation ? plainRecord(curation.authorship) : null;
  if (!authorship) return null;
  const ids = (key) => {
    const values = authorship[key];
    if (!Array.isArray(values)) return [];
    const out = [];
    for (const value of values) {
      if (typeof value === 'number' && Number.isSafeInteger(value) && !out.includes(value)) {
        out.push(value);
      }
    }
    return out;
  };
  return {
    proposed: ids('assistant_proposed_track_ids'),
    rejected: ids('assistant_rejected_unconfirmed_track_ids'),
    changed: ids('assistant_changed_unreviewed_track_ids'),
  };
}

/**
 * Ids in `params.curation.created_track_ids`: tracks an earlier curation pass
 * created with `new_track`, read the way `_seed_created` in curation.py reads
 * them. An empty array when the result carries none.
 */
function parseCurationCreated(params) {
  const curation = plainRecord(params.curation);
  const values = curation ? curation.created_track_ids : null;
  if (!Array.isArray(values)) return [];
  const out = [];
  for (const value of values) {
    if (typeof value === 'number' && Number.isSafeInteger(value) && !out.includes(value)) {
      out.push(value);
    }
  }
  return out;
}

const MAX_REGION_POLYGONS = 64;
const MAX_REGION_VERTICES = 1024;

/**
 * The analysis region a result was restricted to (`params.roi`, with the
 * field fraction from `summary.analysis_region`), or null for a whole-field
 * run. Polygons are `[y, x]` vertices in source pixels, the same frame the
 * tracks use. An outline that does not parse is reported, not drawn: the
 * header still says the analysis is restricted. Vertices are rounded to
 * `ROI_VERTEX_DECIMALS`, as Python's `AnalysisRegion.from_record` rounds them,
 * so a hand-edited vertex with more digits gives the same outline on both
 * sides.
 */
const ROI_VERTEX_DECIMALS = 6;

/** `v` rounded to `digits` decimals as Python's `round(v, digits)` rounds it:
 *  to the nearest, and to an even last digit when the double lies exactly
 *  half way. `toFixed` alone rounds that tie away from zero. */
function roundHalfEven(v, digits) {
  const away = Number(v.toFixed(digits));
  // toFixed(100) prints the exact decimal value of any double big enough to
  // be a tie; a tie has a 5 at digit `digits + 1` and only zeros after it.
  const exact = Math.abs(v).toFixed(100);
  const cut = exact.indexOf('.') + 1 + digits;
  if (!/^50*$/.test(exact.slice(cut))) return away;
  const lastDigit = Number(exact[cut - 1]);
  if (lastDigit % 2 === 1) return away;
  const towardZero = Number(exact.slice(0, cut));
  return v < 0 ? -towardZero : towardZero;
}

function parseAnalysisRegion(params, summary) {
  const roi = plainRecord(params.roi);
  const record = plainRecord(summary && summary.analysis_region);
  // Curation tests placed points against `params.roi` whenever it is present,
  // as Python's `_need_inside_region` does; a present record that is not an
  // object still restricts the result and still refuses placement.
  const roiRecorded = params.roi !== undefined && params.roi !== null;
  if (!roiRecorded && !record) return null;
  let polygons = null;
  let problem = '';
  const raw = roi ? roi.polygons_yx : undefined;
  if (!Array.isArray(raw) || !raw.length || raw.length > MAX_REGION_POLYGONS) {
    problem = 'params.roi.polygons_yx is missing or has the wrong shape';
  } else {
    polygons = [];
    for (const polygon of raw) {
      if (!Array.isArray(polygon) || polygon.length < 3 || polygon.length > MAX_REGION_VERTICES ||
          !polygon.every((v) => Array.isArray(v) && v.length === 2 && isNum(v[0]) && isNum(v[1]))) {
        polygons = null;
        problem = 'params.roi.polygons_yx holds a polygon that is not a list of [y, x] vertices';
        break;
      }
      polygons.push(polygon.map((v) => [
        roundHalfEven(v[0], ROI_VERTEX_DECIMALS) + 0, roundHalfEven(v[1], ROI_VERTEX_DECIMALS) + 0,
      ]));
    }
  }
  const number = (value, lo, hi) => (isNum(value) && value >= lo && value <= hi ? value : null);
  return {
    polygons,
    problem,
    roiRecorded,
    fractionOfField: record ? number(record.fraction_of_field, 0, 1) : null,
    areaUm2: record ? number(record.area_um2, 0, Infinity) : null,
    areaPx2: record ? number(record.area_px2, 0, Infinity) : null,
  };
}

/**
 * Who found the points: `{source: 'external', name, version}` when another
 * tool supplied the detections (`params.detect.source === "external"`), else
 * null. The header names that tool, because nothing else on the page says the
 * built-in detector did not run.
 */
function parseDetector(params) {
  const detect = plainRecord(params.detect);
  if (!detect || detect.source !== 'external') return null;
  const detector = plainRecord(detect.detector);
  const text = (value, limit) => (typeof value === 'string' && value.trim() !== ''
    ? value.slice(0, limit) : null);
  // Tracks imported whole (`params.link.source === "external"`) are tracks, not detections.
  const link = plainRecord(params.link);
  const tracks = !!link && link.source === 'external';
  const tracker = tracks ? plainRecord(link.tracker) : null;
  return {
    source: 'external',
    what: tracks ? 'Tracks' : 'Detections',
    name: (tracker && text(tracker.name, 64)) || (detector && text(detector.name, 64))
      || text(detect.method, 64) || 'unnamed tool',
    version: detector ? text(detector.version, 64) : null,
  };
}

export function buildModel(raw, options) {
  assertSafeJson(raw, 'Viewer bundle', { allowMovieSheets: true });
  // Enable curated exports only when the caller explicitly confirms result identity with
  // `true`. A missing status or an `'unavailable'` digest outcome leaves identity
  // unverified.
  const identityVerified = !options || options.identityVerified === undefined
    ? true
    : options.identityVerified === true;
  const root = requireObject(raw, 'The bundle');
  checkSchema(root.schema);

  const result = requireObject(root.result, 'bundle.result');
  checkResultSchema(result.schema);
  const mtrackVersion = (() => {
    const version = result.mtrack_version;
    if (typeof version !== 'string' || version.length === 0) {
      throw new ViewerError('result.mtrack_version must be a non-empty string.');
    }
    return version;
  })();
  const generatedAt = utcTimestamp(result.generated_at, 'result.generated_at');
  const resultId = (() => {
    const id = result.result_id;
    if (id === undefined) return '';
    if (typeof id !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(id)) {
      throw new ViewerError(
        'result.result_id must be "sha256:" followed by 64 lowercase hexadecimal characters.'
      );
    }
    return id;
  })();
  const source = requireObject(result.source, 'result.source');
  const params = requireObject(result.params, 'result.params');
  const viewerParams = params.viewer === undefined
    ? {}
    : requireObject(params.viewer, 'result.params.viewer');
  const qc = requireObject(result.qc, 'result.qc');

  const zReductionRecorded = Object.prototype.hasOwnProperty.call(source, 'z_reduction');
  const rawZReduction = source.z_reduction;
  let zReduction = null;
  if (rawZReduction !== undefined && rawZReduction !== null) {
    const namedReduction =
      rawZReduction === 'max' ||
      rawZReduction === 'mean' ||
      rawZReduction === 'middle';
    const indexedReduction =
      Number.isSafeInteger(rawZReduction) && rawZReduction >= 0;
    if (!namedReduction && !indexedReduction) {
      throw new ViewerError(
        'source.z_reduction must be "max", "mean", "middle", a nonnegative integer, or null.'
      );
    }
    zReduction = rawZReduction;
  }
  const axesOverrideRecorded = Object.prototype.hasOwnProperty.call(source, 'axes_override');
  const sourceChannel = modelWholeNumber(
    source.channel,
    'source.channel',
    undefined,
    0
  );
  const rawAxesOverride = source.axes_override;
  const parseSourceAxes = (value, field) => {
    if (value === undefined || value === null) return null;
    const repeatedAxes =
      typeof value === 'string' &&
      [...new Set(value)].some(
        axis => axis !== 'Q' && value.indexOf(axis) !== value.lastIndexOf(axis)
      );
    if (
      typeof value !== 'string' ||
      value.length > 64 ||
      !/^[A-Z]+$/.test(value) ||
      (value.match(/Y/g) || []).length !== 1 ||
      (value.match(/X/g) || []).length !== 1 ||
      repeatedAxes
    ) {
      throw new ViewerError(
        field + ' must contain at most 64 uppercase ASCII axis letters with exactly one Y and one X; only Q may repeat.'
      );
    }
    return value;
  };
  let axesOverride = null;
  if (rawAxesOverride !== undefined && rawAxesOverride !== null) {
    axesOverride = parseSourceAxes(rawAxesOverride, 'source.axes_override');
    if (sourceChannel !== 0 && !axesOverride.includes('C')) {
      throw new ViewerError(
        'source.channel must be 0 when source.axes_override has no C axis.'
      );
    }
    if (
      zReduction !== null &&
      zReduction !== 'max' &&
      !axesOverride.includes('Z')
    ) {
      throw new ViewerError(
        'source.z_reduction must be null or "max" when source.axes_override has no Z axis.'
      );
    }
  }
  const rawSourceAxes = parseSourceAxes(source.raw_axes, 'source.raw_axes');
  const effectiveAxes = parseSourceAxes(
    source.effective_axes,
    'source.effective_axes'
  );
  const axisInterpretationSource = source.axis_interpretation_source == null
    ? null
    : str(source.axis_interpretation_source, '');
  if (
    axisInterpretationSource !== null &&
    axisInterpretationSource !== 'metadata' &&
    axisInterpretationSource !== 'user' &&
    axisInterpretationSource !== 'inferred'
  ) {
    throw new ViewerError(
      'source.axis_interpretation_source must be "metadata", "user", "inferred", or null.'
    );
  }
  if (axisInterpretationSource !== null && effectiveAxes === null) {
    throw new ViewerError(
      'source.axis_interpretation_source requires source.effective_axes.'
    );
  }
  if (axesOverride !== null) {
    if (effectiveAxes !== null && effectiveAxes !== axesOverride) {
      throw new ViewerError(
        'source.effective_axes must equal source.axes_override when an override was used.'
      );
    }
    if (axisInterpretationSource !== null && axisInterpretationSource !== 'user') {
      throw new ViewerError(
        'source.axis_interpretation_source must be "user" when an axes override was used.'
      );
    }
  }

  const frameStride = modelWholeNumber(viewerParams.frame_stride, 'params.viewer.frame_stride', 1, 1);
  const calibrationSource = str(source.calibration_source, '');
  if (
    calibrationSource !== 'metadata' &&
    calibrationSource !== 'user' &&
    calibrationSource !== 'assumed'
  ) {
    throw new ViewerError(
      'source.calibration_source must be "metadata", "user", or "assumed".'
    );
  }
  const rawPixelSizeUm = finiteNumber(source.pixel_size_um, 'source.pixel_size_um');
  const rawSourceIntervalS = finiteNumber(source.frame_interval_s, 'source.frame_interval_s');
  if (!(rawPixelSizeUm > 0) || !(rawSourceIntervalS > 0)) {
    throw new ViewerError('Source calibration values must both be greater than zero.');
  }

  const hasNoCalibrationFlag = arr(qc.flags).some(
    (flag) => flag && typeof flag === 'object' && flag.code === 'no_calibration'
  );
  const sourceAxisStatus = (key) => {
    const status = source[key];
    if (status === undefined || status === null) return null;
    if (status !== 'assumed' && status !== 'metadata' && status !== 'user') {
      throw new ViewerError(
        'source.' + key + ' must be "metadata", "user", "assumed", or null.'
      );
    }
    return status;
  };
  const qcAxisStatus = (key) => {
    const status = qc[key];
    if (status === undefined || status === null) return null;
    if (
      status !== 'assumed' && status !== 'unknown' && status !== 'provided' &&
      status !== 'metadata' && status !== 'user'
    ) {
      throw new ViewerError(
        'qc.' + key + ' has unknown calibration provenance "' + String(status) + '".'
      );
    }
    return status;
  };
  const sourcePixelStatus = sourceAxisStatus('pixel_size_calibration_source');
  const sourceTimeStatus = sourceAxisStatus('frame_interval_calibration_source');
  if (sourcePixelStatus !== null && sourceTimeStatus !== null) {
    const expectedAggregate =
      sourcePixelStatus === 'assumed' || sourceTimeStatus === 'assumed'
        ? 'assumed'
        : sourcePixelStatus === 'user' || sourceTimeStatus === 'user'
          ? 'user'
          : 'metadata';
    if (calibrationSource !== expectedAggregate) {
      throw new ViewerError(
        'source.calibration_source contradicts the per-axis calibration provenance.'
      );
    }
    if (hasNoCalibrationFlag && expectedAggregate !== 'assumed') {
      throw new ViewerError(
        'The no_calibration flag contradicts the identity-covered per-axis provenance.'
      );
    }
  }
  const knownAxisStatus = (status) =>
    status === 'provided' || status === 'metadata' || status === 'user';
  const axisKnown = (sourceStatus, qcKey) => {
    const qcStatus = qcAxisStatus(qcKey);
    if (sourceStatus !== null) {
      if (
        qcStatus !== null &&
        knownAxisStatus(sourceStatus) !== knownAxisStatus(qcStatus)
      ) {
        throw new ViewerError(
          'qc.' + qcKey + ' contradicts the identity-covered source calibration provenance.'
        );
      }
      return knownAxisStatus(sourceStatus);
    }
    if (qcStatus !== null) return knownAxisStatus(qcStatus);
    return calibrationSource !== 'assumed' && !hasNoCalibrationFlag;
  };
  // ``assumed`` values are explicit placeholders, not measurements. Treat both
  // physical axes as unavailable unless identity-covered source provenance (or
  // a legacy QC block) establishes them. This preserves the asymmetric CIL
  // case: unknown pixel size with a supplied frame interval is px/min, not
  // either fake µm/min or an unnecessarily vague px/frame.
  // A calibration that Python's trust check names as a blocking reason (a
  // pixel size of 107 µm/px, say) gives speeds about 1000 times off. The page
  // treats that axis as unknown, so it shows speeds in px/frame as it does for
  // a missing axis, and keeps the recorded value for the calibration line.
  const trust = refreshedTrust(parseTrust(qc.trust), viewerParams.trust);
  const suspect = calibrationSuspects(trust);
  const hasSpatial = axisKnown(sourcePixelStatus, 'pixel_size_calibration') && !suspect.spatial;
  const hasTemporal = axisKnown(sourceTimeStatus, 'frame_interval_calibration') && !suspect.temporal;
  const distanceScale = hasSpatial ? rawPixelSizeUm : 1;
  const timeStep = (hasTemporal ? rawSourceIntervalS : 1) * frameStride;
  const calib = {
    pixelSizeUm: hasSpatial ? rawPixelSizeUm : null,
    // The displayed timeline advances by `frame_stride` source frames per step.
    frameIntervalS: timeStep,
    sourceIntervalS: hasTemporal ? rawSourceIntervalS : null,
    frameStride,
    source: calibrationSource,
    // Where each axis came from, for the result block's calibration line:
    // 'metadata', 'user', 'provided', 'assumed', 'unknown', or the aggregate
    // when the result records no per-axis provenance.
    pixelSource: sourcePixelStatus ?? qcAxisStatus('pixel_size_calibration') ?? calibrationSource,
    timeSource: sourceTimeStatus ?? qcAxisStatus('frame_interval_calibration') ?? calibrationSource,
    hasSpatial,
    hasTemporal,
    //: Axes whose recorded value a blocking calibration reason names; the
    //: recorded value, for the calibration line only.
    suspectPixelSizeUm: suspect.spatial ? rawPixelSizeUm : null,
    suspectIntervalS: suspect.temporal ? rawSourceIntervalS : null,
    physical: hasSpatial && hasTemporal,
    distanceScale,
    timeStep,
    speedTimeMultiplier: hasTemporal ? 60 : 1,
    distanceUnit: hasSpatial ? 'µm' : 'px',
    timeUnit: hasTemporal ? 's' : 'frames',
    speedUnit: (hasSpatial ? 'µm' : 'px') + '/' + (hasTemporal ? 'min' : 'frame'),
  };

  const movie = parseMovie(root.movie);
  let sourceFrames = null;
  if (source.n_frames !== undefined) {
    sourceFrames = modelWholeNumber(source.n_frames, 'source.n_frames', undefined, 1);
    if (sourceFrames > VIEWER_LIMITS.frames) {
      throw new ViewerError(
        'The source declares ' + sourceFrames + ' frames, over the viewer limit of ' +
        VIEWER_LIMITS.frames + '.'
      );
    }
  }
  if (movie && sourceFrames !== null && sourceFrames !== movie.nFrames) {
    throw new ViewerError(
      'movie.n_frames must match result.source.n_frames (' +
      movie.nFrames + ' != ' + sourceFrames + ').'
    );
  }
  const declaredTimeline = movie ? movie.nFrames : sourceFrames;

  const adaptation = qc.viewer_adaptation;
  if (frameStride > 1 || adaptation !== undefined) {
    if (!adaptation || typeof adaptation !== 'object' || Array.isArray(adaptation)) {
      throw new ViewerError(
        'A strided viewer requires identity-covered qc.viewer_adaptation metadata.'
      );
    }
    const adaptedStride = modelWholeNumber(
      adaptation.frame_stride, 'qc.viewer_adaptation.frame_stride', undefined, 2
    );
    const sourceCount = modelWholeNumber(
      adaptation.n_source_frames,
      'qc.viewer_adaptation.n_source_frames',
      undefined,
      1
    );
    const encodedCount = modelWholeNumber(
      adaptation.n_encoded_frames,
      'qc.viewer_adaptation.n_encoded_frames',
      undefined,
      1
    );
    const sourceResultId = adaptation.source_result_id;
    if (
      typeof sourceResultId !== 'string' ||
      !/^sha256:[0-9a-f]{64}$/.test(sourceResultId)
    ) {
      throw new ViewerError(
        'qc.viewer_adaptation.source_result_id is not a canonical result identity.'
      );
    }
    if (
      adaptedStride !== frameStride ||
      viewerParams.source_result_id !== sourceResultId ||
      viewerParams.n_source_frames !== sourceCount ||
      viewerParams.n_encoded_frames !== encodedCount ||
      viewerParams.frames_remapped !== true
    ) {
      throw new ViewerError(
        'params.viewer does not match the identity-covered qc.viewer_adaptation timeline.'
      );
    }
    if (
      sourceFrames !== encodedCount ||
      Math.ceil(sourceCount / adaptedStride) !== encodedCount
    ) {
      throw new ViewerError(
        'The viewer adaptation frame counts do not describe this result timeline.'
      );
    }
    const hasAdaptationFlag = arr(qc.flags).some(
      (flag) => flag && typeof flag === 'object' &&
        flag.code === 'viewer_frames_subsampled'
    );
    if (!hasAdaptationFlag) {
      throw new ViewerError(
        'The strided viewer is missing its viewer_frames_subsampled disclosure flag.'
      );
    }
  }

  let declaredWidth = null;
  let declaredHeight = null;
  if (source.width_px !== undefined) {
    declaredWidth = modelWholeNumber(source.width_px, 'source.width_px', undefined, 1);
  }
  if (source.height_px !== undefined) {
    declaredHeight = modelWholeNumber(source.height_px, 'source.height_px', undefined, 1);
  }
  const sourceBounds = { width: declaredWidth, height: declaredHeight };

  // The movie's source geometry is what every drawn mark and every recorded
  // click is scaled by, so it has to be the same field of view the result
  // describes. A movie block paired with a different result is otherwise
  // invisible: the sheets decode, the tracks draw, and every coordinate is
  // quietly off by the ratio between the two geometries. Fail closed.
  if (movie && movie.sourceH !== null) {
    if (declaredHeight !== null && declaredHeight !== movie.sourceH) {
      throw new ViewerError(
        'movie.source_h_px must match result.source.height_px (' +
        movie.sourceH + ' != ' + declaredHeight + ').'
      );
    }
    if (declaredWidth !== null && declaredWidth !== movie.sourceW) {
      throw new ViewerError(
        'movie.source_w_px must match result.source.width_px (' +
        movie.sourceW + ' != ' + declaredWidth + ').'
      );
    }
  }

  const limits = { minY: Infinity, maxY: -Infinity, minX: Infinity, maxX: -Infinity };
  const tracks = [];
  if (!Array.isArray(result.tracks)) {
    throw new ViewerError('result.tracks must be an array.');
  }
  const rawTracks = result.tracks;
  if (rawTracks.length > VIEWER_LIMITS.tracks) {
    throw new ViewerError(
      'The bundle contains ' + rawTracks.length + ' tracks, over the viewer limit of ' +
      VIEWER_LIMITS.tracks + '.'
    );
  }
  const budget = { points: 0 };
  const trackIds = new Set();
  for (let i = 0; i < rawTracks.length; i++) {
    const tr = parseTrack(
      rawTracks[i], i, calib, limits, budget, declaredTimeline, sourceBounds
    );
    if (tr) {
      if (trackIds.has(tr.id)) {
        throw new ViewerError('The bundle contains duplicate track id ' + tr.id + '.');
      }
      trackIds.add(tr.id);
      tracks.push(tr);
    }
  }
  tracks.sort((a, b) => a.id - b.id);
  tracks.forEach((t, i) => { t.index = i; });

  // A declared source/movie timeline is authoritative. Track data may not
  // silently stretch it and make the viewer clamp one image over fake frames.
  let nFrames = declaredTimeline || 0;
  if (!nFrames) {
    for (const t of tracks) {
      nFrames = Math.max(nFrames, t.endFrame + 1, t.frames[t.n - 1] + 1);
    }
  }
  if (!nFrames) nFrames = 1;
  if (nFrames > VIEWER_LIMITS.frames) {
    throw new ViewerError(
      'The timeline declares ' + nFrames + ' frames, over the viewer limit of ' +
      VIEWER_LIMITS.frames + '.'
    );
  }

  // Source field of view, in source pixels.
  let width = declaredWidth || 0;
  let height = declaredHeight || 0;
  if (width > VIEWER_LIMITS.sourceSidePx || height > VIEWER_LIMITS.sourceSidePx) {
    throw new ViewerError(
      'The source field of view exceeds the ' + VIEWER_LIMITS.sourceSidePx +
      ' px per-side viewer limit.'
    );
  }
  if (movie) {
    // Prefer the movie's recorded source geometry. The display-to-source scale
    // can round a 1,000 px axis to 992 px (31 pixels at scale 0.03125).
    width = width || movie.sourceW || Math.round(movie.tileW / movie.displayScale);
    height = height || movie.sourceH || Math.round(movie.tileH / movie.displayScale);
  }
  if (!width || !height) {
    const inferredWidth = Number.isFinite(limits.maxX) && Number.isFinite(limits.minX)
      ? Math.max(1, Math.ceil(limits.maxX - Math.min(0, limits.minX) + 8))
      : 1;
    const inferredHeight = Number.isFinite(limits.maxY) && Number.isFinite(limits.minY)
      ? Math.max(1, Math.ceil(limits.maxY - Math.min(0, limits.minY) + 8))
      : 1;
    width = width || inferredWidth;
    height = height || inferredHeight;
  }
  if (width > VIEWER_LIMITS.sourceSidePx || height > VIEWER_LIMITS.sourceSidePx) {
    throw new ViewerError('Track coordinates imply a field of view beyond the viewer limit.');
  }

  // Tracks alive at each displayed frame: flat (trackIndex, pointIndex) pairs.
  const counts = new Int32Array(nFrames);
  for (const t of tracks) {
    for (let i = 0; i < t.n; i++) {
      const f = t.frames[i];
      if (f >= 0 && f < nFrames) counts[f]++;
    }
  }
  const perFrame = new Array(nFrames);
  const cursor = new Int32Array(nFrames);
  for (let f = 0; f < nFrames; f++) perFrame[f] = new Int32Array(counts[f] * 2);
  for (const t of tracks) {
    for (let i = 0; i < t.n; i++) {
      const f = t.frames[i];
      if (f < 0 || f >= nFrames) continue;
      const c = cursor[f]++;
      perFrame[f][c * 2] = t.index;
      perFrame[f][c * 2 + 1] = i;
    }
  }

  let speedMax = 0;
  let durationMax = 0;
  let derivedTracks = 0;
  for (const t of tracks) {
    if (t.maxSpeed > speedMax) speedMax = t.maxSpeed;
    const d = t.stats.display_duration;
    if (isNum(d) && d > durationMax) durationMax = d;
    if (t.stats.derived.length) derivedTracks++;
  }
  // Clip the speed ramp at the 98th percentile so one bad link does not flatten
  // the whole colour scale.
  const allSpeeds = [];
  for (const t of tracks) for (let i = 0; i < t.n; i++) allSpeeds.push(t.speed[i]);
  allSpeeds.sort((a, b) => a - b);
  const speedHi = allSpeeds.length
    ? allSpeeds[Math.min(allSpeeds.length - 1, Math.floor(allSpeeds.length * 0.98))]
    : 0;

  const detections = parseDetections(result.detections, nFrames, sourceBounds);
  const parsedSummary = parseSummary(result.summary, detections, result.tracks.length);
  const parsedFlags = parseFlags(qc.flags);
  const pathSpeedUnreliable = parseTrackIdSet(qc.path_speed_unreliable_track_ids);
  // Its medians are in µm/min from the calibration a blocking reason rejects;
  // the page then shows per-track speeds in pixels or frames instead.
  const pathSpeedReport = isNum(calib.suspectPixelSizeUm) || isNum(calib.suspectIntervalS)
    ? null
    : parsePathSpeedReport(
    qc.path_speed_report,
    qc.path_speed_unreliable_track_ids,
    qc.median_speed_um_min,
    tracks,
    parsedSummary.value,
    params,
  );
  const markerMode = resolveCometMode(
    parsedSummary.value, params, qc, parsedFlags, rawTracks
  );
  const summary = summaryForCalibration(
    summaryForMarkerMode(parsedSummary.value, markerMode.cometMode),
    calib.physical
  );
  const load = plainRecord(params.load) ?? {};
  const analysedFrames = adaptation?.n_source_frames ?? nFrames;
  const sourceFrameIndices = parseSourceFrameIndices(load, analysedFrames);
  const minimumMovieFrames = sourceFrameIndices?.length ? sourceFrameIndices.at(-1) + 1 : analysedFrames;
  const sourceMovieFrames = Number.isSafeInteger(load.source_n_frames) && load.source_n_frames >= minimumMovieFrames
    ? load.source_n_frames : minimumMovieFrames;
  const frameTimes = load.source_frame_times_s;
  const sourceFrameTimesS = Array.isArray(frameTimes) && frameTimes.length === sourceMovieFrames &&
    frameTimes.every((time) => time === null || Number.isFinite(time)) ? frameTimes : null;
  // Loading a strided selection scales the analysis interval by its step.
  // Undo it as the Python source-frame exporters do. For a single frame the
  // step can only be recovered from the saved range.
  const step = sourceFrameIndices?.length > 1 ? sourceFrameIndices[1] - sourceFrameIndices[0]
    : load.frame_range?.[2];
  const sourceMovieIntervalS = hasTemporal ? rawSourceIntervalS / (Number.isSafeInteger(step) && step > 0 ? step : 1) : null;
  const drift = params.preprocess?.drift;
  const shifts = drift?.cumulative_shift_yx_px;
  const driftShifts = drift?.applied === true && Array.isArray(shifts) && shifts.length === analysedFrames &&
    shifts.every((p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite)) ? shifts : null;
  return {
    schema: root.schema,
    result,
    source,
    sourceInterpretation: {
      zReduction,
      zReductionRecorded,
      axesOverride,
      axesOverrideRecorded,
      rawAxes: rawSourceAxes,
      effectiveAxes,
      axisInterpretationSource,
    },
    params,
    viewerParams,
    calib,
    movie,
    tracks,
    trackById: new Map(tracks.map((t) => [t.id, t])),
    //: Ids of the tracks the result was computed without. While curation
    //: rejects exactly these and edits no geometry, the summary still holds.
    documentRejected: new Set(tracks.filter((t) => t.status === 'rejected').map((t) => t.id)),
    perFrame,
    nFrames,
    //: The source frames shown, when the run read a window; see
    //: `parseSourceWindow`.
    sourceWindow: frameStride === 1 ? parseSourceWindow(sourceFrameIndices, load.source_n_frames) : null,
    sourceFrameIndices,
    sourceMovieFrames,
    sourceFrameTimesS,
    sourceMovieIntervalS,
    driftShifts,
    width,
    height,
    detections,
    detectionCount: parsedSummary.nDetections,
    summary,
    qc,
    flags: flagsForCalibration(parsedFlags, calib),
    //: `qc.trust` as written by Python; see `parseTrust`.
    trust,
    //: The cell body in source pixels, or null; see `parseCellBody`.
    cellBody: parseCellBody(result),
    //: Where the counted events happened, or null; see events.js.
    events: parseEvents(result),
    //: Paths of kymographs made from this movie, or null; see events.js.
    kymographLines: parseKymographLines(result),
    //: A simulated movie's preset and true growth rate, or null.
    simulation: parseSimulation(result),
    //: True when the growth rate is withheld because links join neighbours.
    linksUnreliable: linksUnreliableFrom(trust),
    //: `qc.verdict`, the paragraph meant to be read aloud, or ''.
    verdict: typeof qc.verdict === 'string' ? qc.verdict.trim() : '',
    cometMode: markerMode.cometMode,
    markerModeSource: markerMode.source,
    markerModeUnrecorded: markerMode.unrecorded,
    //: Tracks omitted from the QC-qualified path-speed population. Their raw
    //: measurements stay in the document for audit and reassessment; the
    //: receipt, not the viewer, decides this set. Legacy bundles have no
    //: receipt and retain their previous display behavior.
    pathSpeedUnreliable,
    pathSpeedReport,
    //: how many tracks had geometry computed here rather than read from the
    //: result document — surfaced so a reader knows which numbers are derived.
    derivedTracks,
    scales: {
      speedMax: speedHi > 0 ? speedHi : speedMax || 1,
      durationMax: durationMax || 1,
    },
    mtrackVersion,
    generatedAt,
    resultId,
    identityVerified,
    exportsAvailable: identityVerified && frameStride === 1,
    //: Pending assistant decisions a reopened curated result carries; see
    //: `parseCurationAuthorship`. Seeds the curation replay.
    curationAuthorship: parseCurationAuthorship(params),
    //: Ids of tracks an earlier curation pass created; see
    //: `parseCurationCreated`. Seeds the curation replay.
    curationCreated: parseCurationCreated(params),
    //: The region of interest the analysis was restricted to, or null.
    analysisRegion: parseAnalysisRegion(params, plainRecord(result.summary)),
    //: The tool that supplied the detections, or null for mtrack's own.
    detector: parseDetector(params),
  };
}

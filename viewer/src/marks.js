// Marks: a point, a line or an area a person drew on the movie, tied to a
// frame (or to every frame), with an optional note and the tracks it touches.
//
// Marks never enter the result document: that would change its result_id.
// They live in this page's memory, in the sidecar document `mtrack.marks.v1`
// (Python's `mtrack.marks` is the authority) and in the text "Copy for chat"
// puts on the clipboard. The ImageJ macro follows Fiji's ROI conventions.
//
// Coordinates are source pixels with the origin at the centre of the top-left
// pixel, row first (`points_yx`), as everywhere in mtrack. Frames count from 0
// in the source movie; `null` is every frame.
//
// Nothing here touches the DOM, so `viewer/marks-check.mjs` imports this file
// in Node and checks the text and the macro against fixed cases.

import { clamp } from './util.js';

export const MARKS_SCHEMA = 'mtrack.marks.v1';

/** At most this many marks in one document, and these sizes per mark. */
export const MARKS_LIMITS = Object.freeze({ marks: 500, points: 2000, note: 2000, tracks: 5000 });

// As Python's mtrack.marks takes them: an id is one word with no "·"; a
// result id is a SHA-256 identity, with or without "sha256:", or its first 12
// hex digits; a movie name is a file name with no path and no " · ". An id
// here also holds no control character: JavaScript's \s leaves out U+0085
// and most of U+0000 to U+001F.
const MARK_ID_RE = /^[^\s\u00b7\u0000-\u001f\u007f\u0085]{1,64}$/;
const RESULT_ID_RE = /^(?:(?:sha256:)?[0-9a-f]{64}|[0-9a-f]{12})$/;
const MOVIE_CHECKSUM_RE = /^[0-9a-f]{64}$/;
const MARK_KEYS = new Set(['id', 'kind', 'shape', 'frame', 'points_yx', 'track_ids', 'note', 'time_s', 'length_um', 'z_index']);
const SEP = ' \u00b7 ';

/* ── numbers ──────────────────────────────────────────────────── */

/**
 * `v` to one decimal place: `toFixed`, which rounds the exact binary value and
 * takes an exact tie away from zero (1.25 is "1.3"). Python's `mtrack.marks`
 * writes the same with Decimal and ROUND_HALF_UP, not with `format`, whose
 * ties go to even.
 */
export function oneDecimal(v) {
  if (!Number.isFinite(v)) throw new Error('not a finite number: ' + v);
  if (Math.abs(v) >= 1e21) return BigInt(v).toString() + '.0';
  const printed = v.toFixed(1);
  return printed === '-0.0' ? '0.0' : printed;
}

/** A macro number: at most three decimals, no trailing zeros ("40.5", "233"). */
export function macroNumber(v) {
  if (!Number.isFinite(v)) throw new Error('not a finite number: ' + v);
  const s = (Math.round(v * 1000) / 1000).toFixed(3).replace(/\.?0+$/, '');
  return s === '-0' ? '0' : s;
}

/* ── geometry ─────────────────────────────────────────────────── */

/** Path length in source px, segment by segment. */
export function lineLengthPx(points) {
  let n = 0;
  for (let i = 1; i < points.length; i++) {
    const dy = points[i][0] - points[i - 1][0];
    const dx = points[i][1] - points[i - 1][1];
    n += Math.sqrt(dy * dy + dx * dx);
  }
  return n;
}

/** The four corners of an axis-aligned rectangle, in the document's order:
 *  top-left, top-right, bottom-right, bottom-left, as [y, x]. */
export function rectangleCorners(y0, x0, y1, x1) {
  const ya = Math.min(y0, y1);
  const yb = Math.max(y0, y1);
  const xa = Math.min(x0, x1);
  const xb = Math.max(x0, x1);
  return [[ya, xa], [ya, xb], [yb, xb], [yb, xa]];
}

function rectangleAxis(low, high) {
  return low < high || (low === high && Number.isInteger(low));
}

/** {y0, x0, y1, x1} around a list of [y, x]. */
export function boundsOf(points) {
  let y0 = Infinity; let x0 = Infinity; let y1 = -Infinity; let x1 = -Infinity;
  for (const [y, x] of points) {
    if (y < y0) y0 = y;
    if (y > y1) y1 = y;
    if (x < x0) x0 = x;
    if (x > x1) x1 = x;
  }
  return { y0, x0, y1, x1 };
}

const NO_DRIFT_SHIFT = [0, 0];

/** Displacement of source pixels relative to the corrected image in this tile. */
export function driftShiftAt(model, frame) {
  return model.driftShifts?.[frame * (model.calib?.frameStride ?? 1)] ?? NO_DRIFT_SHIFT;
}

/** Snap a position on the corrected display to a source pixel centre. */
export function snapMarkPoint(model, frame, [y, x]) {
  const [dy, dx] = driftShiftAt(model, frame);
  return [
    clamp(Math.round(y + dy), 0, model.height - 1),
    clamp(Math.round(x + dx), 0, model.width - 1),
  ];
}

/** The pixel a position falls in, as mtrack.events._sample takes it. */
function pixelIndex(v, n) {
  const i = Math.floor(v + 0.5);
  return n > 0 ? Math.min(Math.max(i, 0), n - 1) : i;
}

function orientedMarkPolygon(poly) {
  let twice = 0;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    twice += poly[j][1] * poly[i][0] - poly[i][1] * poly[j][0];
  }
  return twice < 0 ? poly.slice().reverse() : poly;
}

/** Pixel-centre crossings with the edge tie rule of events.polygon_mask. */
function markPolygonContains(poly, yi, xi) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [ya, xa] = poly[j];
    const [yb, xb] = poly[i];
    const endsBelow = yb >= yi;
    if ((ya >= yi) === endsBelow) continue;
    // Compare without dividing. At equality only one edge direction counts.
    const edge = (yb - yi) * (xa - xb);
    const point = (xb - xi) * (ya - yb);
    if ((edge >= point) === endsBelow) inside = !inside;
  }
  return inside;
}

export function polygonContainsPixel(poly, yi, xi) {
  return markPolygonContains(orientedMarkPolygon(poly), yi, xi);
}

/** Count the source pixel centres included by the area. */
export function areaPixelCount(mark, height, width) {
  const b = boundsOf(mark.points_yx);
  const y0 = Math.max(0, Math.ceil(b.y0));
  const x0 = Math.max(0, Math.ceil(b.x0));
  const y1 = Math.min(height - 1, Math.floor(b.y1));
  const x1 = Math.min(width - 1, Math.floor(b.x1));
  if (y1 < y0 || x1 < x0) return 0;
  if (mark.shape === 'rectangle') return (y1 - y0 + 1) * (x1 - x0 + 1);
  const polygon = orientedMarkPolygon(mark.points_yx);
  let count = 0;
  for (let y = y0; y <= y1; y++) {
    for (let x = x0; x <= x1; x++) {
      if (markPolygonContains(polygon, y, x)) count++;
    }
  }
  return count;
}

/** Sample the mask at the nearest pixel centre, as mtrack.events._sample does. */
function areaMarkMembership(mark, h, w) {
  if (mark.shape === 'rectangle') {
    const b = boundsOf(mark.points_yx);
    return (y, x) => {
      const yi = pixelIndex(y, h);
      const xi = pixelIndex(x, w);
      return yi >= b.y0 && yi <= b.y1 && xi >= b.x0 && xi <= b.x1;
    };
  }
  const polygon = orientedMarkPolygon(mark.points_yx);
  return (y, x) => markPolygonContains(polygon, pixelIndex(y, h), pixelIndex(x, w));
}

export function areaMarkContains(mark, y, x, h, w) {
  return areaMarkMembership(mark, h, w)(y, x);
}

/** Tracks with an observed point within three source pixels, nearest first. */
export function tracksNearMarkPoint(model, [y, x], frame) {
  const pairs = model.perFrame[frame];
  if (!pairs) return [];
  const [dy, dx] = driftShiftAt(model, frame);
  const hits = [];
  for (let k = 0; k < pairs.length; k += 2) {
    const t = model.tracks[pairs[k]];
    const i = pairs[k + 1];
    if (t.gaps[i]) continue;
    const distance2 = (t.ys[i] + dy - y) ** 2 + (t.xs[i] + dx - x) ** 2;
    if (distance2 <= 9) hits.push({ id: t.id, distance2 });
  }
  hits.sort((a, b) => a.distance2 - b.distance2 || a.id - b.id);
  return hits.map((hit) => hit.id);
}

/**
 * The tracks an area mark holds: on its frame, every track with a point there
 * inside it; on every frame, every track with any point inside it. Sorted.
 * `model` needs `tracks` (xs, ys, frames, n, id), `perFrame`, `height`,
 * `width`; `frame` is the timeline frame the mark is drawn on.
 */
export function tracksInArea(model, mark, frame) {
  const ids = new Set();
  const contains = areaMarkMembership(mark, model.height, model.width);
  const observedInside = (t, i) => {
    if (t.gaps?.[i]) return false;
    const [dy, dx] = driftShiftAt(model, t.frames[i]);
    return contains(t.ys[i] + dy, t.xs[i] + dx);
  };
  if (frame === null) {
    for (const t of model.tracks) {
      for (let i = 0; i < t.n; i++) {
        if (observedInside(t, i)) { ids.add(t.id); break; }
      }
    }
  } else {
    const pairs = frame >= 0 && frame < model.perFrame.length ? model.perFrame[frame] : null;
    if (pairs) {
      for (let k = 0; k < pairs.length; k += 2) {
        const t = model.tracks[pairs[k]];
        const i = pairs[k + 1];
        if (!t || t.frames[i] !== frame) continue;
        if (observedInside(t, i)) ids.add(t.id);
      }
    }
  }
  return [...ids].sort((a, b) => a - b);
}

/** The same fixed-area growth population as mtrack.regions.assign_regions. */
export function areaGrowthRate(model, mark) {
  const contains = areaMarkMembership(mark, model.height, model.width);
  const rates = [];
  for (const t of model.tracks) {
    if (t.status === 'rejected') continue;
    let inside = false;
    for (let i = 0; i < t.n; i++) {
      if (t.gaps[i]) continue;
      inside = contains(t.ys[i], t.xs[i]);
      if (!inside) break;
    }
    if (!inside) continue;
    for (const s of t.segments) {
      if (s.kind === 'growth' && !s.backward && s.countsForRate !== false && Number.isFinite(s.speedUmMin)) {
        rates.push(s.speedUmMin);
      }
    }
  }
  if (!rates.length) return null;
  rates.sort((a, b) => a - b);
  const mid = (rates.length - 1) / 2;
  return { median: (rates[Math.floor(mid)] + rates[Math.ceil(mid)]) / 2, n: rates.length };
}

/* ── the copied text ────────────────────────────── */

/** The result id as the text names it: its first 12 characters after a
 *  leading "sha256:" (mtrack's ids are "sha256:<hex>"), so "1df18e35171f". */
export function resultShort(id) {
  return String(id || '').replace(/^sha256:/, '').slice(0, 12);
}

// Marks files use the bare checksum. Older results can carry a prefix or
// have no source checksum at all.
export function sourceMovieChecksum(source) {
  const checksum = typeof source?.sha256 === 'string' ? source.sha256.replace(/^sha256:/, '') : '';
  return MOVIE_CHECKSUM_RE.test(checksum) ? checksum : null;
}

/*
 * The copied text is read by an AI agent, so nothing a file name or a note
 * holds may start a line of its own or forge a part of a block. Every
 * control and line-break character becomes a space,
 * runs of spaces become one, the ends are trimmed; in a movie name a " · "
 * (the text's separator) becomes " - ".
 */
const CONTROL = /[\u0000-\u001f\u007f\u0085\u2028\u2029]/u;
const CONTROLS = new RegExp(CONTROL.source, 'gu');
const FORMAT = /[\p{Cf}\u0890\u0891\u{13439}-\u{1343f}]/u;
const FORMATS = new RegExp(FORMAT.source, 'gu');
const SURROGATE = /\p{Cs}/u;
const trimSpace = s => s.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '');

/** `s` on one line: control and line-break characters a space, runs of
 *  spaces one space, the ends trimmed. */
export function oneLineText(s) {
  return trimSpace(String(s ?? '').replace(FORMATS, '')
    .replace(CONTROLS, ' ').replace(/\u00a0/gu, ' ').replace(/ +/gu, ' '));
}

/** A note on one line (`oneLineText`). */
export function noteOneLine(note) {
  return oneLineText(note);
}

/** A movie name as the text may carry it: on one line, and every "·" with a
 *  space on each side a "-", so the name cannot add a part to the header. */
export function safeMovieName(name) {
  return oneLineText(name).replace(/^[\p{White_Space}.·]+|[\p{White_Space}.·]+$/gu, '')
    .replace(/(?<= )·(?= )/gu, '-');
}

/** The base name of a path, so a movie is named the same from any folder,
 *  made safe for the text (`safeMovieName`). */
export function movieBaseName(name) {
  const s = String(name || '');
  const cut = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
  return safeMovieName(cut >= 0 ? s.slice(cut + 1) : s);
}

function xy(p) {
  return 'x ' + oneDecimal(p[1]) + ', y ' + oneDecimal(p[0]);
}

/** Line 2's shape part. */
export function shapeText(mark) {
  const pts = mark.points_yx;
  if (mark.kind === 'point') return 'point ' + xy(pts[0]) + ' px';
  if (mark.kind === 'line') {
    // A \u00b5m length under 0.05 would print "0.0", which Python's reader refuses
    // (a length is positive); like Python's writer, the text shows 0.1.
    const printed = pts.map(p => p.map(value => Number(oneDecimal(value))));
    let px = 0;
    for (let i = 1; i < printed.length; i++) {
      const [y, x] = printed[i];
      const [previousY, previousX] = printed[i - 1];
      const dy = Math.abs(y - previousY);
      const dx = Math.abs(x - previousX);
      const high = Math.max(dy, dx);
      if (high) {
        const ratio = Math.min(dy, dx) / high;
        px += high * Math.sqrt(1 + ratio * ratio);
      }
    }
    const len = oneDecimal(px) + ' px' +
      (Number.isFinite(mark.length_um) ? ', ' + oneDecimal(Math.max(mark.length_um, 0.1)) + ' \u00b5m' : '');
    return 'line ' + pts.map(xy).join(' to ') + ' px (' + len + ')';
  }
  if (mark.shape === 'rectangle') {
    const b = boundsOf(pts);
    const [x0, x1, y0, y1] = [b.x0, b.x1, b.y0, b.y1].map(oneDecimal);
    if ((b.x0 !== b.x1 && x0 === x1) || (b.y0 !== b.y1 && y0 === y1)) {
      fail('mark ' + mark.id, 'rectangle is too small at one decimal place');
    }
    return 'rectangle x ' + x0 + ' to ' + x1 + ', y ' + y0 + ' to ' + y1 + ' px';
  }
  return 'polygon ' + pts.map(xy).join('; ') + ' px';
}

/** Line 2's frame part. */
export function frameText(mark) {
  const when = mark.frame === null ? 'all frames'
    : 'frame ' + mark.frame + ' (Fiji ' + (mark.frame + 1) + ')' +
      (Number.isFinite(mark.time_s) ? ', ' + oneDecimal(mark.time_s) + ' s' : '');
  return mark.z_index === undefined ? when : when + ', Fiji Z plane ' + (mark.z_index + 1);
}

function tracksText(ids) {
  if (!ids || !ids.length) return null;
  return (ids.length === 1 ? 'track ' : 'tracks ') + ids.join(', ');
}

/** One mark's block: two lines, and a third with the note. The movie name
 *  and the note are made one-line here, whatever the caller passed. */
export function markBlock(mark, movieName, resultId) {
  const name = safeMovieName(movieName);
  if (!name || /[/\\]/u.test(name) || SURROGATE.test(name)) fail('movie.name', 'must be a file name');
  if (!TEXT_ID.test(mark.id) || CONTROL.test(mark.id) || FORMAT.test(mark.id) || SURROGATE.test(mark.id)) {
    fail('mark.id', 'must be one word');
  }
  if (resultId && !RESULT_ID_RE.test(resultId)) fail('result_id', 'must be a result identity');
  const head = 'mtrack mark ' + mark.id + SEP + name +
    (resultId ? SEP + 'result ' + resultShort(resultId) : '');
  const where = [frameText(mark), shapeText(mark), tracksText(mark.track_ids)].filter(Boolean).join(SEP);
  const note = noteOneLine(mark.note);
  if (SURROGATE.test(note)) fail('mark.note', 'must be valid text');
  return head + '\n' + where + (note ? '\nnote: ' + note : '');
}

/** The text "Copy for chat" puts on the clipboard: one block per mark, a
 *  blank line between blocks, no line end after the last. */
export function marksText(doc, ids) {
  const want = ids ? new Set(ids) : null;
  const name = doc.movie ? doc.movie.name : '';
  return doc.marks.filter((m) => !want || want.has(m.id))
    .map((m) => markBlock(m, name, doc.result_id || null)).join('\n\n');
}

/* ── ImageJ ─────────────────────────────────────── */

/*
 * The macro holds fixed text, generated mark names and numbers, nothing else:
 * no file name, no note, no mark id a paste brought in, not even in a
 * comment. A person runs it in Fiji and an agent
 * may read it, so no string from outside the page can reach either.
 */

/** The name a mark's ROI takes: its id when the page made it ("m12"),
 *  otherwise "mark N", N its place in the list from 1. */
export function macroRoiName(id, index) {
  return /^m[0-9]{1,6}$/.test(id) ? id : 'mark ' + (index + 1);
}

function macroArray(values) {
  return 'newArray(' + values.map(macroNumber).join(', ') + ')';
}

/** The ImageJ call in Fiji coordinates, x first. Rectangle bounds cover
 *  whole pixels. Polygon vertices shift from pixel centres to corners. */
export function macroSelection(mark) {
  const pts = mark.points_yx;
  if (mark.kind === 'point') return 'makePoint(' + macroNumber(pts[0][1]) + ', ' + macroNumber(pts[0][0]) + ');';
  if (mark.kind === 'line') {
    if (pts.length === 2) {
      return 'makeLine(' + [pts[0][1], pts[0][0], pts[1][1], pts[1][0]].map(macroNumber).join(', ') + ');';
    }
    return 'makeSelection("polyline", ' + macroArray(pts.map((p) => p[1])) + ', ' + macroArray(pts.map((p) => p[0])) + ');';
  }
  if (mark.shape === 'rectangle') {
    const b = boundsOf(pts);
    const x = Math.ceil(b.x0);
    const y = Math.ceil(b.y0);
    return 'makeRectangle(' + [x, y, Math.floor(b.x1) - x + 1, Math.floor(b.y1) - y + 1].map(macroNumber).join(', ') + ');';
  }
  return 'makeSelection("polygon", ' + macroArray(pts.map((p) => p[1] + 0.5)) + ', ' +
    macroArray(pts.map((p) => p[0] + 0.5)) + ');';
}

/**
 * A macro that adds the marks to Fiji's ROI Manager on the open movie. Paste
 * it into Plugins > New > Macro and press Run. A mark on one frame goes to
 * Fiji's frame (ours plus one) first, through `Stack.setFrame` on a
 * hyperstack and `setSlice` on a plain stack; a mark on every frame gets no
 * frame position. Each ROI is named by `macroRoiName`. With `size` (the
 * movie's width and height in pixels) the macro stops on an image of another
 * size; it stops too when the image has fewer frames than the marks reach.
 * Only numbers and fixed text reach the macro.
 */
export function marksMacro(doc, ids, size) {
  const want = ids ? new Set(ids) : null;
  const marks = doc.marks.filter((m) => !want || want.has(m.id));
  const rid = resultShort(doc.result_id);
  const frameOf = (m) => (Number.isSafeInteger(m.frame) && m.frame >= 0 ? m.frame : null);
  const defaultPlane = Number.isSafeInteger(size?.trackedPlane) && size.trackedPlane >= 0 ? size.trackedPlane : undefined;
  const planeOf = (m) => Number.isSafeInteger(m.z_index) && m.z_index >= 0 ? m.z_index : defaultPlane;
  const lastPlane = Math.max(-1, ...marks.map((m) => planeOf(m) ?? -1));
  const channel = Number.isSafeInteger(size?.channel) && size.channel >= 0 ? size.channel + 1 : 1;
  const last = Math.max(-1, ...marks.map((m) => frameOf(m) ?? -1));
  const out = [
    '// mtrack marks' + (/^[0-9a-f]{12}$/.test(rid) ? SEP + 'result ' + rid : ''),
    '// In Fiji: Plugins > New > Macro, paste, Run. Pixels from the corner, frames from 1.',
    'if (nImages == 0) exit("Open the movie in Fiji first.");',
  ];
  const W = size && Number.isSafeInteger(size.width) && size.width > 0 ? size.width : null;
  const H = size && Number.isSafeInteger(size.height) && size.height > 0 ? size.height : null;
  if (W !== null && H !== null) {
    out.push('if (getWidth() != ' + W + ' || getHeight() != ' + H + ') exit("This image is not the movie the marks were drawn on: that movie is ' +
      W + ' x ' + H + ' pixels.");');
  }
  if (lastPlane >= 0) {
    out.push('Stack.getDimensions(w, h, c, z, frames);', 'hyper = Stack.isHyperstack;',
      'if (z < ' + (lastPlane + 1) + ' || c < ' + channel + ') exit("Open the full Z stack for these marks.");',
      'if (frames < ' + (last + 1) + ') exit("This stack has too few time points for these marks.");');
  } else if (last >= 0) {
    out.push('hyper = Stack.isHyperstack;', 'frames = nSlices;', 'if (hyper) Stack.getDimensions(w, h, c, z, frames);',
      'if (frames < ' + (last + 1) + ') exit("This image has too few frames for these marks: they reach Fiji frame ' + (last + 1) + '.");');
  }
  out.push('n0 = roiManager("count");');
  const every = [];
  marks.forEach((m, i) => {
    const name = macroRoiName(m.id, i);
    const kind = m.kind === 'area' ? (m.shape === 'rectangle' ? 'rectangle' : 'polygon') : m.kind === 'line' ? 'line' : 'point';
    const frame = frameOf(m);
    const plane = planeOf(m);
    out.push('// ' + name + SEP + (frame === null ? 'all frames' : 'frame ' + frame + ' (Fiji ' + (frame + 1) + ')') + SEP + kind);
    if (plane !== undefined) {
      out.push('Stack.setPosition(' + channel + ', ' + (plane + 1) + ', ' + ((frame ?? 0) + 1) + ');');
    } else if (frame !== null) out.push('if (hyper) Stack.setFrame(' + (frame + 1) + '); else setSlice(' + (frame + 1) + ');');
    if (kind === 'polygon') out.push('// Fiji may count polygon edge pixels differently. mtrack\'s ImageJ export gives the exact area.');
    out.push(macroSelection(m));
    out.push('Roi.setName("' + name + '");');
    if (frame === null && plane === undefined) { out.push('Roi.setPosition(0);'); every.push(i); }
    out.push('roiManager("Add");');
    if (frame === null && plane !== undefined) {
      out.push('if (hyper) {', '    roiManager("select", n0 + ' + i + ');',
        '    Roi.setPosition(' + channel + ', ' + (plane + 1) + ', 0);', '    roiManager("Update");', '}');
    }
  });
  out.push('roiManager("Show All");');
  // Fiji's ROI Manager ties each new ROI to the frame on screen, so
  // an all-frames mark is untied after
  // every ROI is in: a Fiji without RoiManager.setPosition stops here with
  // all the marks already added.
  if (every.length) {
    out.push('// All-frames marks: untie them from the frame on screen.');
    for (const i of every) out.push('roiManager("select", n0 + ' + i + ');', 'RoiManager.setPosition(0);');
    out.push('roiManager("Deselect");');
  }
  out.push('run("Select None");');
  return out.join('\n') + '\n';
}

/* ── the document ─────────────────────────────────────────────── */

function fail(where, what) {
  throw new Error((where ? where + ': ' : '') + what);
}

function finite(v, where) {
  if (typeof v !== 'number' || !Number.isFinite(v)) fail(where, 'must be a finite number');
  return v;
}

/**
 * Check a parsed `mtrack.marks.v1` document and return a clean copy, or throw
 * an Error that says what is wrong and where. `bounds` (optional) holds the
 * movie: `{ height, width, frames }`; points outside it, or frames past its
 * end, are refused.
 */
export function validateMarks(doc, bounds) {
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) fail('', 'a marks document is a JSON object');
  if (doc.schema !== MARKS_SCHEMA) fail('schema', 'must be "' + MARKS_SCHEMA + '"');
  const movie = doc.movie;
  if (!movie || typeof movie !== 'object' || Array.isArray(movie)) fail('movie', 'must be an object with a name');
  // A name or a note that brought control or line-break characters is made
  // one-line (`safeMovieName`, `noteOneLine`), not refused: a page may only
  // ever copy it that way. A path is still refused, as Python refuses it.
  const name = typeof movie.name === 'string' ? safeMovieName(movie.name) : '';
  if (!name || /[/\\]/.test(name) || name === '.' || name === '..') {
    fail('movie.name', 'must be a file name without a path');
  }
  if (movie.sha256 !== undefined && movie.sha256 !== null &&
      (typeof movie.sha256 !== 'string' || !MOVIE_CHECKSUM_RE.test(movie.sha256))) {
    fail('movie.sha256', 'must be 64 lower-case hex characters');
  }
  if (doc.result_id !== undefined && doc.result_id !== null &&
      (typeof doc.result_id !== 'string' || !RESULT_ID_RE.test(doc.result_id))) {
    fail('result_id', 'must be a SHA-256 result identity or its first 12 hex digits');
  }
  if (!Array.isArray(doc.marks)) fail('marks', 'must be a list');
  if (doc.marks.length > MARKS_LIMITS.marks) fail('marks', 'more than ' + MARKS_LIMITS.marks + ' marks');
  const out = { schema: MARKS_SCHEMA, movie: { name } };
  if (movie.sha256) out.movie.sha256 = movie.sha256;
  if (doc.result_id) out.result_id = doc.result_id;
  out.marks = [];
  const seen = new Set();
  doc.marks.forEach((m, i) => {
    const at = 'marks[' + i + ']';
    if (!m || typeof m !== 'object' || Array.isArray(m)) fail(at, 'must be an object');
    for (const k of Object.keys(m)) if (!MARK_KEYS.has(k)) fail(at, 'unknown field "' + k + '"');
    if (typeof m.id !== 'string' || !MARK_ID_RE.test(m.id) || FORMAT.test(m.id) || SURROGATE.test(m.id)) {
      fail(at + '.id', 'must be one word such as "m1"');
    }
    if (seen.has(m.id)) fail(at + '.id', '"' + m.id + '" is used twice');
    seen.add(m.id);
    if (!['point', 'line', 'area'].includes(m.kind)) fail(at + '.kind', 'must be point, line or area');
    const mark = { id: m.id, kind: m.kind };
    if (m.kind === 'area') {
      if (m.shape !== 'rectangle' && m.shape !== 'polygon') fail(at + '.shape', 'must be rectangle or polygon');
      mark.shape = m.shape;
    } else if (m.shape !== undefined) {
      fail(at + '.shape', 'only an area has a shape');
    }
    if (m.frame === null || m.frame === undefined) {
      mark.frame = null;
    } else {
      if (!Number.isSafeInteger(m.frame) || m.frame < 0) fail(at + '.frame', 'must be a frame number from 0, or null');
      if (bounds && Number.isFinite(bounds.frames) && m.frame >= bounds.frames) {
        fail(at + '.frame', 'frame ' + m.frame + ' is past the movie\'s last frame, ' + (bounds.frames - 1));
      }
      mark.frame = m.frame;
    }
    if (m.time_s !== undefined && m.time_s !== null) {
      if (mark.frame === null) fail(at + '.time_s', 'a mark on every frame has no time');
      mark.time_s = finite(m.time_s, at + '.time_s');
    }
    if (m.z_index !== undefined) {
      if (!Number.isSafeInteger(m.z_index) || m.z_index < 0) fail(at + '.z_index', 'must be a nonnegative whole number');
      mark.z_index = m.z_index;
    }
    if (!Array.isArray(m.points_yx)) fail(at + '.points_yx', 'must be a list of [y, x]');
    if (m.points_yx.length > MARKS_LIMITS.points) fail(at + '.points_yx', 'too many points');
    const pts = m.points_yx.map((p, j) => {
      const pw = at + '.points_yx[' + j + ']';
      if (!Array.isArray(p) || p.length !== 2) fail(pw, 'must be [y, x]');
      const y = finite(p[0], pw);
      const x = finite(p[1], pw);
      if (bounds && (y < -0.5 || x < -0.5 || y > bounds.height - 0.5 || x > bounds.width - 0.5)) {
        fail(pw, 'is outside the ' + bounds.width + ' x ' + bounds.height + ' px image');
      }
      return [y, x];
    });
    const need = m.kind === 'point' ? [1, 1] : m.kind === 'line' ? [2, Infinity]
      : m.shape === 'rectangle' ? [4, 4] : [3, Infinity];
    if (pts.length < need[0] || pts.length > need[1]) {
      fail(at + '.points_yx', 'a ' + (m.shape || m.kind) + ' needs ' +
        (need[0] === need[1] ? need[0] : need[0] + ' or more') + ' points');
    }
    if (m.shape === 'rectangle') {
      const b = boundsOf(pts);
      const corners = rectangleCorners(b.y0, b.x0, b.y1, b.x1);
      const ordered = corners.some((_, start) => [1, -1].some((step) =>
        pts.every(([y, x], i) => {
          const [cy, cx] = corners[(start + step * i + 4) % 4];
          return y === cy && x === cx;
        })));
      if (!ordered || !rectangleAxis(b.x0, b.x1) || !rectangleAxis(b.y0, b.y1)) {
        fail(at + '.points_yx', 'must trace the four corners of an axis-aligned rectangle');
      }
    }
    mark.points_yx = pts;
    if (m.length_um !== undefined && m.length_um !== null) {
      if (m.kind !== 'line') fail(at + '.length_um', 'only a line has a length');
      mark.length_um = finite(m.length_um, at + '.length_um');
      if (mark.length_um <= 0) fail(at + '.length_um', 'must be positive');
    }
    if (m.track_ids !== undefined) {
      if (!Array.isArray(m.track_ids)) throw new Error(at + '.track_ids must be an array');
      if (m.track_ids.length > MARKS_LIMITS.tracks ||
          !m.track_ids.every((t) => Number.isSafeInteger(t) && t >= 0)) {
        fail(at + '.track_ids', 'must be a list of track ids');
      }
      if (new Set(m.track_ids).size !== m.track_ids.length) fail(at + '.track_ids', 'names a track twice');
      if (m.track_ids.length) mark.track_ids = m.track_ids.slice();
    }
    if (m.note !== undefined && m.note !== null) {
      if (typeof m.note !== 'string') fail(at + '.note', 'must be text');
      const note = noteOneLine(m.note);
      if (note.length > MARKS_LIMITS.note) fail(at + '.note', 'longer than ' + MARKS_LIMITS.note + ' characters');
      if (note) mark.note = note;
    }
    markBlock(mark, name, out.result_id);
    out.marks.push(mark);
  });
  return out;
}

/*
 * `time_s` and `length_um`: the time of a mark's frame and a line's length
 * in µm. Both are optional fields of the document (Python's `mtrack.marks`
 * keeps them), and the copied text prints them. The page makes
 * them from its calibration (`withLabels`); text read back keeps the ones it
 * printed, to one decimal. `bareMarks` takes them off, for comparing shapes.
 */

/** A copy of `doc` without the time and µm fields. */
export function bareMarks(doc) {
  const out = { ...doc, movie: { ...doc.movie } };
  out.marks = doc.marks.map((m) => {
    const { time_s: t, length_um: u, ...rest } = m;
    return rest;
  });
  return out;
}

/** A copy of `doc` with the fields from a calibration: `frame_interval_s`
 *  gives each frame's time, `pixel_size_um` each line's length. Either may
 *  be missing; then that field is left off, as is the length of a line of no
 *  length (Python refuses 0). `frame_interval_s` is the result's own frame
 *  interval, so frame 12 at 1 s is 12.0 s. Keys in the document's order. */
export function withLabels(doc, calibration) {
  const dt = calibration && Number.isFinite(calibration.frame_interval_s) ? calibration.frame_interval_s : null;
  const um = calibration && Number.isFinite(calibration.pixel_size_um) && calibration.pixel_size_um > 0 ? calibration.pixel_size_um : null;
  const out = bareMarks(doc);
  out.marks = out.marks.map((m) => {
    const n = { id: m.id, kind: m.kind };
    if (m.kind === 'area') n.shape = m.shape;
    n.frame = m.frame;
    if (m.frame !== null && dt !== null) n.time_s = m.frame * dt;
    n.points_yx = m.points_yx;
    const px = m.kind === 'line' ? lineLengthPx(m.points_yx) : 0;
    if (um !== null && px > 0) n.length_um = px * um;
    if (m.track_ids) n.track_ids = m.track_ids;
    if (m.note !== undefined) n.note = m.note;
    return n;
  });
  return out;
}

/** The document as text: `JSON.stringify` with one-space indent and a line
 *  end. It keeps `time_s` and `length_um` where the marks have them. */
export function marksJson(doc) {
  return JSON.stringify(doc, null, 1) + '\n';
}

/* ── reading the copied text back ─────────────────────────────── */

const DEC = '-?(?:0|[1-9][0-9]*)\\.[0-9]';
const INT = '(?:0|[1-9][0-9]{0,15})';
const VERTEX = 'x ' + DEC + ', y ' + DEC;
const TEXT_ID = /^[^\p{White_Space}·]+$/u;
const START = /^mtrack mark(?![A-Za-z0-9_])/u;
const FENCE = /^```[A-Za-z0-9_-]*$/u;
const FRAME = new RegExp('^frame (' + INT + ') \\(Fiji (' + INT + ')\\)(?:, (' + DEC + ') s)?$', 'u');
const XY = new RegExp('^x (' + DEC + '), y (' + DEC + ')$', 'u');
const LINE = new RegExp('^line (' + VERTEX + '(?: to ' + VERTEX + ')+) px \\((' + DEC + ') px(?:, (' + DEC + ') µm)?\\)$', 'u');
const RECT = new RegExp('^rectangle x (' + DEC + ') to (' + DEC + '), y (' + DEC + ') to (' + DEC + ') px$', 'u');
const TRACKS = new RegExp('^(track|tracks) (' + INT + '(?:, ' + INT + ')*)$', 'u');

function pasteLines(text) {
  if (typeof text !== 'string') fail('', 'marks paste must be text');
  if (SURROGATE.test(text)) fail('', 'marks paste contains invalid Unicode');
  let lines = text.replace(/\r\n/gu, '\n').replace(/\u00a0/gu, ' ').replace(/^\n+|\n+$/gu, '').split('\n');
  let quoted = false;
  let fenced = false;
  for (let wrapper = 0; wrapper < 2; wrapper++) {
    if (!quoted && lines[0].startsWith('> ')) {
      if (!lines.every(line => !line || line.startsWith('> ') || line === '>')) {
        fail('', 'a quote prefix must cover the whole paste');
      }
      lines = lines.map(line => line.slice(2));
      quoted = true;
    } else if (!fenced) {
      const inner = fencedAfterSentences(lines);
      if (!inner) {
        if (FENCE.test(lines[0])) fail('', 'a code fence must surround the whole paste');
        break;
      }
      lines = inner;
      fenced = true;
    } else {
      break;
    }
  }
  return lines;
}

function looksLikeMarkOrWrapper(line) {
  const stripped = line.replace(FORMATS, '').replace(CONTROLS, ' ').replace(/^\p{White_Space}+/u, '');
  return stripped.startsWith('>') || stripped.startsWith('```') || START.test(stripped);
}

// Plain sentences can surround the fenced request. Nothing outside it may
// start like a mark, quote or fence.
function fencedAfterSentences(lines) {
  const opening = lines.findIndex(line => FENCE.test(line));
  if (opening < 0) return null;
  const closing = lines.indexOf('```', opening + 1);
  if (closing < opening + 2) return null;
  if (lines.slice(0, opening).some(looksLikeMarkOrWrapper) || lines.slice(closing + 1).some(looksLikeMarkOrWrapper)) return null;
  return lines.slice(opening + 1, closing);
}

function vertexList(text, separator, minimum, at) {
  const points = text.split(separator).map(vertex => {
    const m = XY.exec(vertex);
    if (!m) fail(at, "each vertex must be written 'x X, y Y' with one decimal place");
    return [finite(Number(m[2]), at), finite(Number(m[1]), at)];
  });
  if (points.length < minimum) fail(at, 'this shape needs at least ' + minimum + ' vertices');
  return points;
}

function readDetail(text, mark, at) {
  if (CONTROL.test(text) || FORMAT.test(text)) fail(at, 'control or format character in frame and shape');
  const parts = text.split(SEP);
  if (parts.length < 2 || parts.length > 3) fail(at, 'expected frame, shape and optional track IDs');
  const plane = /, Fiji Z plane (0|[1-9]\d*)$/u.exec(parts[0]);
  const when = plane ? parts[0].slice(0, plane.index) : parts[0];
  if (plane) {
    mark.z_index = Number(BigInt(plane[1]) - 1n);
    if (!Number.isSafeInteger(mark.z_index) || mark.z_index < 0) fail(at, 'invalid Fiji Z plane');
  }
  if (when === 'all frames') {
    mark.frame = null;
  } else {
    const f = FRAME.exec(when);
    if (!f) fail(at, "expected 'all frames' or 'frame F (Fiji F+1)' with optional seconds");
    mark.frame = Number(f[1]);
    if (!Number.isSafeInteger(mark.frame) || BigInt(f[2]) !== BigInt(f[1]) + 1n) {
      fail(at, 'the Fiji frame must be the source frame plus one');
    }
    if (f[3] !== undefined) mark.time_s = finite(Number(f[3]), at);
  }
  const shape = parts[1];
  let m;
  if (shape.startsWith('point ') && shape.endsWith(' px')) {
    mark.kind = 'point';
    mark.points_yx = vertexList(shape.slice(6, -3), '\n', 1, at);
  } else if (shape.startsWith('polygon ') && shape.endsWith(' px')) {
    mark.kind = 'area';
    mark.shape = 'polygon';
    mark.points_yx = vertexList(shape.slice(8, -3), '; ', 3, at);
  } else if ((m = RECT.exec(shape))) {
    const [x0, x1, y0, y1] = m.slice(1).map(value => finite(Number(value), at));
    if (!rectangleAxis(x0, x1) || !rectangleAxis(y0, y1)) fail(at, 'rectangle bounds must increase or name a single pixel centre');
    mark.kind = 'area';
    mark.shape = 'rectangle';
    mark.points_yx = rectangleCorners(y0, x0, y1, x1);
  } else if ((m = LINE.exec(shape))) {
    if (finite(Number(m[2]), at) < 0) fail(at, 'line length in px must be nonnegative');
    mark.kind = 'line';
    mark.points_yx = vertexList(m[1], ' to ', 2, at);
    if (m[3] !== undefined) {
      mark.length_um = finite(Number(m[3]), at);
      if (mark.length_um <= 0) fail(at, 'length_um must be positive');
    }
  } else {
    fail(at, 'expected point, line, rectangle, or polygon geometry with one decimal place');
  }
  if (parts[2] !== undefined) {
    const tracks = TRACKS.exec(parts[2]);
    if (!tracks) fail(at, "expected 'track ID' or 'tracks ID, ID, ...'");
    const ids = tracks[2].split(', ').map(Number);
    if ((tracks[1] === 'track') !== (ids.length === 1)) fail(at, "use 'track' for one ID and 'tracks' for several");
    if (!ids.every(Number.isSafeInteger)) fail(at, 'track IDs must be nonnegative safe integers');
    if (new Set(ids).size !== ids.length) fail(at, 'repeated track ID');
    mark.track_ids = ids;
  }
}

function readTextBlocks(lines) {
  const doc = { schema: MARKS_SCHEMA, marks: [] };
  const ids = new Set();
  for (const [i, line] of lines.entries()) {
    const at = 'marks paste line ' + (i + 1);
    if (!START.test(line)) {
      if (looksLikeMarkOrWrapper(line)) {
        fail(at, 'unexpected text before a mark or outside its code fence');
      }
      continue;
    }
    if (CONTROL.test(line) || FORMAT.test(line) || SURROGATE.test(line)) fail(at, 'invalid character in header');
    const header = line.split(SEP);
    const id = header[0].slice('mtrack mark '.length);
    if (!header[0].startsWith('mtrack mark ') || !TEXT_ID.test(id) || header.length < 2 || header.length > 3) {
      fail(at, "expected 'mtrack mark ID · MOVIE' and optional 12-digit result prefix");
    }
    const movie = header[1];
    if (!trimSpace(movie) || /[/\\]/u.test(movie) || movie === '.' || movie === '..') {
      fail(at, 'movie.name must be a file name without a path');
    }
    const prefix = header[2];
    if (prefix !== undefined && !/^result [0-9a-f]{12}$/u.test(prefix)) fail(at, 'result must have a 12-digit hex prefix');
    const rid = prefix?.slice('result '.length);
    if (doc.movie && (doc.movie.name !== movie || doc.result_id !== rid)) fail(at, 'all marks must name the same movie and result');
    doc.movie ??= { name: movie };
    if (rid !== undefined) doc.result_id = rid;
    if (ids.has(id)) fail(at, 'repeated mark ID ' + id);
    ids.add(id);
    const mark = { id };
    if (!lines[i + 1]) fail(at, 'missing frame and shape line');
    readDetail(lines[i + 1], mark, 'marks paste line ' + (i + 2));
    const note = lines[i + 2] ?? '';
    const cleanedNote = note.replace(FORMATS, '');
    if (cleanedNote.startsWith('note:')) {
      const noteAt = 'marks paste line ' + (i + 3);
      if (CONTROL.test(note) || SURROGATE.test(note)) fail(noteAt, 'invalid character in note');
      if (!cleanedNote.startsWith('note: ')) fail(noteAt, "expected 'note: TEXT'");
      mark.note = cleanedNote.slice(6);
    }
    doc.marks.push(mark);
  }
  if (!doc.marks.length) fail('', "marks paste contains no 'mtrack mark' blocks");
  return doc;
}

/** Read copied marks using the same grammar as Python's mtrack.marks. */
export function parseMarksText(text) {
  try {
    return readTextBlocks(pasteLines(text));
  } catch (error) {
    throw new Error(error.message + '. Copy the mark again from the viewer and paste it unchanged.');
  }
}

/** Read either a JSON sidecar or the text copied for chat. */
export function readMarksPaste(text, bounds) {
  const json = typeof text === 'string' && text.trimStart().startsWith('{');
  if (json) {
    let doc;
    try {
      doc = JSON.parse(text.trim());
    } catch (err) {
      fail('', 'not valid JSON (' + String(err.message).slice(0, 80) + ')');
    }
    return validateMarks(doc, bounds);
  }
  return validateMarks(parseMarksText(text), bounds);
}

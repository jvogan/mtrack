// Where the result's counted events happened, and the same counts inside an
// area a person draws on the movie.
//
// Python writes everything here (`params.viewer.events`, from
// mtrack.events.events_record via mtrack.viewer._event_marks): for comets every
// ending the disappearance rate counts, and the position of every growth
// interval at risk; for labelled tips every catastrophe and rescue. The page
// derives no event and no exposure of its own. Inside an area it counts by the
// rule of `mtrack regions`: each interval where the comet was at its start,
// each ending where it was last seen, so areas add up to the whole field. It
// prints an area's rate only when `mtrack regions` would print that region's.

import { fmt, fmtInt, isNum } from './util.js';
import { polygonContainsPixel } from './marks.js';

const MAX_ROWS = 200000;

/** Fewest endings `mtrack regions` reports a region's rate on
 *  (mtrack.events.MIN_ENDINGS), used when the bundle carries no `min_endings`. */
export const MIN_ENDINGS = 24;

/** `params.viewer.events`, or null. */
export function parseEvents(result) {
  const viewer = result && result.params && typeof result.params === 'object' ? result.params.viewer : null;
  const raw = viewer && typeof viewer === 'object' ? viewer.events : null;
  if (!raw || typeof raw !== 'object' || !Array.isArray(raw.columns) || !Array.isArray(raw.rows)) return null;
  const col = (name) => raw.columns.indexOf(name);
  const [ci, cf, cy, cx, ck, ce] = ['track_id', 'frame', 'y_px', 'x_px', 'kind', 'at_field_edge'].map(col);
  if ([ci, cf, cy, cx, ck].some((i) => i < 0)) return null;
  const rows = [];
  for (const r of raw.rows.slice(0, MAX_ROWS)) {
    if (!Array.isArray(r)) continue;
    const id = r[ci];
    const frame = r[cf];
    const y = r[cy];
    const x = r[cx];
    if (!Number.isSafeInteger(id) || !Number.isSafeInteger(frame) || !isNum(y) || !isNum(x)) continue;
    rows.push({ id, frame, y, x, kind: String(r[ck]), edge: ce >= 0 && r[ce] === true });
  }
  if (raw.marker === 'comet') {
    const flat = Array.isArray(raw.at_risk_yx) && raw.at_risk_yx.length % 2 === 0 ? raw.at_risk_yx : null;
    const atRisk = flat && flat.every(isNum) ? Float32Array.from(flat) : null;
    return {
      kind: 'comet',
      disappearances: rows.filter((e) => e.kind === 'ending'),
      rate: isNum(raw.rate_per_min) ? raw.rate_per_min : null,
      atRisk,
      dt: isNum(raw.frame_interval_s) && raw.frame_interval_s > 0 ? raw.frame_interval_s : null,
      minEndings: Number.isSafeInteger(raw.min_endings) && raw.min_endings > 0 ? raw.min_endings : MIN_ENDINGS,
    };
  }
  if (raw.marker === 'labelled_tip') {
    return {
      kind: 'labelled_tip',
      catastrophes: rows.filter((e) => e.kind === 'catastrophe'),
      rescues: rows.filter((e) => e.kind === 'rescue'),
    };
  }
  return null;
}

/** `params.viewer.kymograph_lines`: the paths of kymographs made from this
 *  movie (mtrack.viewer.kymograph_lines), or null. */
export function parseKymographLines(result) {
  const viewer = result && result.params && typeof result.params === 'object' ? result.params.viewer : null;
  const raw = viewer && typeof viewer === 'object' ? viewer.kymograph_lines : null;
  if (!Array.isArray(raw)) return null;
  const out = [];
  for (const line of raw.slice(0, 64)) {
    if (!line || typeof line !== 'object' || !Array.isArray(line.vertices_yx)) continue;
    const pts = line.vertices_yx.filter((v) => Array.isArray(v) && v.length === 2 && isNum(v[0]) && isNum(v[1]));
    if (pts.length < 2) continue;
    out.push({
      label: typeof line.label === 'string' ? line.label.slice(0, 80) : String(out.length + 1),
      letter: typeof line.letter === 'string' && line.letter ? line.letter.slice(0, 3) : null,
      pts,
    });
  }
  return out.length ? out : null;
}

/** The pixel a position falls in, as mtrack.events._sample takes it:
 *  floor(v + 0.5), held inside the image when its size `n` is known. */
function pixelOf(v, n) {
  const i = Math.floor(v + 0.5);
  return n > 0 ? Math.min(Math.max(i, 0), n - 1) : i;
}

/** Whether `mtrack regions --region "y0,x0;y0,x1;y1,x1;y1,x0"` counts a
 *  position in the axis-aligned area `a` (source px): the pixel the position
 *  falls in must have its centre inside the area. A centre exactly on the
 *  area's top edge is out, and on its bottom, left or right edge in, as
 *  matplotlib's contains_points decides for that polygon
 *  (mtrack.events.polygon_mask). `h` and `w` are the image's size. */
export function areaContains(a, y, x, h, w) {
  const yi = pixelOf(y, h);
  const xi = pixelOf(x, w);
  // A polygon drawn with the Area tool (tools.js): its pixel centres inside.
  if (a.polygon) return polygonContainsPixel(a.polygon, yi, xi);
  return yi > a.y0 && yi <= a.y1 && xi >= a.x0 && xi <= a.x1;
}

const ORDINAL_WORDS = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth',
  'seventh', 'eighth', 'ninth', 'tenth', 'eleventh', 'twelfth'];

/**
 * The comet disappearance rate's unit, in the words `mtrack track` prints:
 * "per min of growth after a comet's fifth detection". The count is the track
 * minimum of this result (`summary.min_track_length_frames`), spelled out to
 * twelve and in digits above, as `mtrack.dynamics.detection_ordinal` does.
 */
export function endingRateUnit(model) {
  const n = model && model.summary ? model.summary.min_track_length_frames : null;
  if (!Number.isInteger(n) || n < 1) return 'per min of growth after the track minimum';
  let nth = ORDINAL_WORDS[n - 1];
  if (!nth) {
    const tens = n % 100;
    const last = tens >= 10 && tens <= 20 ? 0 : n % 10;
    nth = n + (last === 1 ? 'st' : last === 2 ? 'nd' : last === 3 ? 'rd' : 'th');
  }
  return "per min of growth after a comet's " + nth + ' detection';
}

/** -ln(1 - endings / intervals) / dt, per minute (mtrack.events.hazard_rate). */
export function hazardPerMin(endings, intervals, dtSeconds) {
  if (!(intervals > 0) || !(dtSeconds > 0)) return null;
  const hz = endings / intervals;
  if (hz >= 1) return null;
  return (-Math.log1p(-hz) / dtSeconds) * 60;
}

/**
 * Comet endings and intervals at risk inside `area`, by the regions rule.
 * `rate` is null when `mtrack regions` would withhold it: the whole field's
 * rate is withheld, the area holds fewer than `events.minEndings` endings
 * (then `tooFew` is true), or every interval at risk ended. It is also null when the bundle carries no
 * interval positions, or when a track has been edited (the shipped risk set
 * describes the tracks as saved).
 */
export function cometAreaCounts(model, events, area) {
  let endings = 0;
  for (const e of events.disappearances) if (areaContains(area, e.y, e.x, model.height, model.width)) endings++;
  const min = events.minEndings || MIN_ENDINGS;
  const tooFew = events.rate !== null && endings < min;
  if (tooFew || !events.atRisk || !events.dt || model.tracks.some((t) => t.edited)) {
    return { endings, intervals: null, rate: null, tooFew };
  }
  let n = 0;
  const p = events.atRisk;
  for (let i = 0; i < p.length; i += 2) if (areaContains(area, p[i], p[i + 1], model.height, model.width)) n++;
  const intervals = n + endings;
  return { endings, intervals, rate: hazardPerMin(endings, intervals, events.dt), tooFew };
}

/** The area's part of the comet key: "area 240 · 6.4/min", or
 *  "area 23 endings: too few for a rate", or "area 23" with no rate at all. */
export function cometAreaText(counts) {
  const n = 'area ' + fmtInt(counts.endings);
  if (counts.tooFew) return n + (counts.endings === 1 ? ' ending' : ' endings') + ': too few for a rate';
  return n + (counts.rate !== null ? ' · ' + fmt(counts.rate, 1) + '/min' : '');
}

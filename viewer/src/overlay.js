// Track overlay rendering + hit testing. Draws into a canvas layered over the
// movie, in CSS-pixel space, so marker and line sizes stay constant under zoom
// while positions follow the image exactly.

import { clamp, dprOf } from './util.js';
import { theme } from './chart.js';
import { viridis, inferno, segmentColor, withAlpha, NO_SEGMENT_COLOR, DETECTION_COLOR, DIRECTION_COLORS, UNRELIABLE_LINK_COLOR, angleColor } from './colors.js';
import { pointAtFrame, pointBefore, sourceFrameAt } from './model.js';
import { boundsOf, driftShiftAt, rectangleCorners } from './marks.js';
import { STATUS_REJECTED, STATUS_VERIFIED, regionContains } from './curate.js';

/** The colours the overlay draws curation and QC marks in.
 *
 *  The stage is a black matte in every theme, so these do not follow the page
 *  theme: they are the dark-theme status tokens (`--mt-ok`, `--mt-bad`,
 *  `--mt-warn` under `:root[data-theme="dark"]`), which are the ones measured
 *  against a near-black ground. Read from the page they would turn dark green
 *  and dark red on black in the light theme. Selection is white, the one
 *  neutral that stands out from every track colour on black. */
let cachedVerdicts = null;

export function verdictColors() {
  if (cachedVerdicts) return cachedVerdicts;
  cachedVerdicts = {
    verified: '#6bd29a',
    rejected: '#ff9a90',
    sel: '#ffffff',
    // Not a curation verdict: the analysis' own caveat colour, used for tracks
    // whose path-derived speed the QC pass declined to state. Deliberately not
    // the rejection colour — nobody has judged these tracks wrong, and they are
    // not candidates for deletion.
    caveat: '#f0c36a',
  };
  return cachedVerdicts;
}

export function resetCurationTheme() {
  cachedVerdicts = null;
}

export const COLOR_MODES = [
  { id: 'track', label: 'Track' },
  { id: 'direction', label: 'Direction' },
  { id: 'speed', label: 'Speed' },
];

/**
 * The colouring a page opens with: the most informative one this result can
 * draw. Direction (away from or toward the cell body) when the result has a
 * cell body and links the analysis trusts; else Speed, when speeds are in
 * µm/min on trusted links; else Track. Untrusted links make both Direction
 * and Speed a property of wrong joins, so they fall back to identity. Without
 * a cell body Speed shows more than Track duration: on the demo neurons and a
 * HeLa plane most tracks are short, so duration paints nearly every mark the
 * ramp's dark end.
 */
export function defaultColorMode(model) {
  if (model.linksUnreliable) return 'track';
  if (model.cellBody) return 'direction';
  if (model.calib && model.calib.physical && model.tracks.some((t) => t.n >= 2)) return 'speed';
  return 'track';
}

/* The mode a person picked, kept while the page stays open: a new result
 * swapped into the same page opens in it rather than in its own default. */
let chosenColorMode = null;
export function rememberColorMode(mode) {
  chosenColorMode = COLOR_MODES.some((m) => m.id === mode) ? mode : null;
}
/* A colouring this result can draw: Direction needs a cell body and links
 * the analysis trusts (else its marks are grey), Speed a µm calibration. */
function colorModeFits(model, mode) {
  if (mode === 'direction') return !!model.cellBody && !model.linksUnreliable;
  if (mode === 'speed') return !!(model.calib && model.calib.physical);
  return COLOR_MODES.some((m) => m.id === mode);
}
export function openingColorMode(model) {
  return chosenColorMode && colorModeFits(model, chosenColorMode) ? chosenColorMode : defaultColorMode(model);
}

/**
 * The colour key's heading: the colouring, and, when the page chose it, why
 * (at most 6 words). The key always shows it, so no colouring is unexplained.
 * Speed needs no reason: its ramp says what it shows.
 */
export function colorKeyHeading(model, mode) {
  const chosenByPage = mode === defaultColorMode(model);
  if (mode === 'direction') {
    if (model.linksUnreliable) return 'Direction: links unreliable';
    return model.cellBody ? 'Direction from cell body' : 'Direction: no cell body';
  }
  if (mode === 'speed') return 'Speed';
  if (mode === 'duration') return 'Track duration · ' + model.calib.timeUnit;
  if (mode === 'segment') return 'Segment kind';
  if (chosenByPage && model.linksUnreliable) return 'Track: links unreliable';
  if (chosenByPage && !(model.calib && model.calib.physical)) return 'Track: no µm calibration';
  return 'Track';
}

export const TAIL_OPTIONS = [
  { id: '0', label: 'Off', frames: 0 },
  { id: '5', label: '5 frames', frames: 5 },
  { id: '10', label: '10 frames', frames: 10 },
  { id: '25', label: '25 frames', frames: 25 },
  { id: '50', label: '50 frames', frames: 50 },
  { id: 'full', label: 'Full track', frames: Infinity },
];

const SPEED_BUCKETS = 14;
const MAX_LABELS = 240;
const DIM_ALPHA = 0.18;

function quantise(t, buckets) {
  return clamp(Math.round(t * (buckets - 1)) / (buckets - 1), 0, 1);
}

/** Which segment (if any) covers `frame` for this track. */
function segmentAt(track, frame) {
  for (let i = 0; i < track.segments.length; i++) {
    const s = track.segments[i];
    if (frame >= s.startFrame && frame <= s.endFrame) return s;
  }
  return null;
}

/**
 * Which way a track grows: 'away' from or 'toward' the cell body, or its
 * growth angle in radians (image axes, y down) when the result has no cell
 * body. The heading is the result's `direction_rad` (net displacement, the
 * orientation the pipeline wrote); an edited track uses its current ends.
 */
export function trackDirection(model, track) {
  const n = track.n;
  if (!n || n < 2) return null;
  const x0 = track.xs[0], y0 = track.ys[0], x1 = track.xs[n - 1], y1 = track.ys[n - 1];
  if (model.cellBody) {
    const b = model.cellBody;
    const d0 = Math.hypot(x0 - b.x, y0 - b.y);
    const d1 = Math.hypot(x1 - b.x, y1 - b.y);
    return d1 >= d0 ? 'away' : 'toward';
  }
  const stored = track.stats ? track.stats.direction_rad : NaN;
  if (!track.edited && Number.isFinite(stored)) return stored;
  return Math.atan2(y1 - y0, x1 - x0);
}

/**
 * 'away' or 'toward' at `frame` from the biology table's rows, or null where
 * the table classified no growth (across a process, in the body, or an edited
 * track). Only when the cell body carries those rows.
 */
export function directionAtFrame(model, track, frame) {
  const rows = model.cellBody && model.cellBody.segments;
  if (!rows || track.edited) return null;
  const list = rows.get(track.id);
  if (!list) return null;
  for (const r of list) if (frame >= r.start && frame <= r.end) return r.kind;
  return null;
}

/** Away and toward rows on this page's unedited tracks: the green and red drawn. */
export function directionCounts(model) {
  const rows = model.cellBody && model.cellBody.segments;
  const out = { away: 0, toward: 0 };
  if (!rows) return out;
  for (const t of model.tracks) {
    if (t.edited) continue;
    for (const r of rows.get(t.id) || []) out[r.kind]++;
  }
  return out;
}

function sameRow(model, track, f1, f0) {
  const list = model.cellBody.segments.get(track.id) || [];
  return list.some((r) => f0 >= r.start && f0 <= r.end && f1 >= r.start && f1 <= r.end);
}

/** Whether Direction colours each step from the table's rows. */
export function directionPerPoint(model) {
  return !!(model.cellBody && model.cellBody.segments && !model.linksUnreliable);
}

function directionColor(model, track, safe, pointIndex) {
  if (model.linksUnreliable) return UNRELIABLE_LINK_COLOR;
  if (directionPerPoint(model)) {
    // A link (pointIndex - 1 -> pointIndex) takes a row's colour only when both
    // ends lie in that row, so a gap before a segment stays grey.
    const i = Math.min(Math.max(pointIndex | 0, 0), track.n - 1);
    const kind = directionAtFrame(model, track, track.frames[i]);
    const prev = i > 0 ? directionAtFrame(model, track, track.frames[i - 1]) : kind;
    return kind && prev === kind && sameRow(model, track, track.frames[i], i > 0 ? track.frames[i - 1] : track.frames[i])
      ? DIRECTION_COLORS[safe ? 'safe' : 'standard'][kind] : NO_SEGMENT_COLOR;
  }
  const dir = trackDirection(model, track);
  if (dir === null) return NO_SEGMENT_COLOR;
  if (dir === 'away' || dir === 'toward') return DIRECTION_COLORS[safe ? 'safe' : 'standard'][dir];
  return angleColor(dir);
}

/** A track's dot in the table: its net direction under Direction, its row's
 *  path speed on the movie's ramp under Speed, else its own colour. */
export function dotColor(model, track, mode, safe) {
  if (mode === 'speed') {
    const v = track.stats.display_mean_speed;
    return Number.isFinite(v) ? viridis(quantise(v / model.scales.speedMax, SPEED_BUCKETS)) : NO_SEGMENT_COLOR;
  }
  if (mode !== 'direction') return track.color;
  if (model.linksUnreliable) return UNRELIABLE_LINK_COLOR;
  const dir = trackDirection(model, track);
  if (dir === null) return NO_SEGMENT_COLOR;
  if (dir === 'away' || dir === 'toward') return DIRECTION_COLORS[safe ? 'safe' : 'standard'][dir];
  return angleColor(dir);
}

function colorFor(model, track, pointIndex, mode, safe) {
  if (mode === 'direction') return directionColor(model, track, safe, pointIndex);
  if (mode === 'speed') {
    return viridis(quantise(track.speed[pointIndex] / model.scales.speedMax, SPEED_BUCKETS));
  }
  if (mode === 'duration') {
    const d = track.stats.display_duration;
    return inferno(quantise((Number.isFinite(d) ? d : 0) / model.scales.durationMax, SPEED_BUCKETS));
  }
  if (mode === 'segment') {
    const s = segmentAt(track, track.frames[pointIndex]);
    return s ? segmentColor(s.backward ? 'shrink' : s.kind) : NO_SEGMENT_COLOR;
  }
  return track.color;
}

function addToBucket(buckets, color) {
  let p = buckets.get(color);
  if (!p) { p = new Path2D(); buckets.set(color, p); }
  return p;
}

export function createOverlay(canvas, model, view) {
  const ctx = canvas.getContext('2d');
  const spans = new Map(); // trackIndex → [i0, i1] actually drawn, for hit testing

  const state = {
    frame: 0,
    colorMode: 'track',
    tail: 'full',
    showTails: true,
    showMarkers: true,
    showIds: false,
    showGhost: false,
    showDetections: false,
    // Detections on no kept track (seen for fewer frames than the linker
    // keeps): a faint ring each. Off by default, one click away in Layers.
    showShortLived: false,
    // The broken halo and dotted tail on a track whose path zigzags. Off by
    // default, one click away in Layers.
    showCaveats: false,
    // Direction colours: blue and orange instead of green and red.
    colourBlind: false,
    selectedId: null,
    // A set of track ids, or null for all. When set, only those tracks (and the
    // selected one) are drawn or clickable — the "Only marked" view.
    visibleIds: null,
    // Marked tracks get a thin neutral ring at the current frame, so a
    // Shift-click on the movie shows it took. A mark type, not a hue: colour
    // stays with the data.
    markedIds: null,
    hoverId: null,
    // Curation. `curating` turns on the point handles and the verdict styling;
    // `mergeFromId` is the first half of a pending merge; `dragPoint` is the
    // live position of a point being dragged, which is not committed to the
    // track until the pointer is released.
    curating: false,
    mergeFromId: null,
    // The track a second j would join (a pending join's suggestion).
    suggestId: null,
    dragPoint: null,
    // Keyboard point placement: where Enter would put the point, in source px.
    crosshair: null,
    // The analysis region's outline, when the result was restricted to one.
    showRegion: false,
    // The events layer: where counted events happened, bright on their frame
    // and faint afterwards, so a play-through builds a map of them. Off by
    // default, one click away in Layers.
    showEvents: false,
    // An area drawn on the movie, in source px {y0, x0, y1, x1}, or null;
    // `areaDraft` is the one being dragged out.
    area: null,
    areaDraft: null,
    // The paths of kymographs made from this movie: an optional layer.
    showKymoLines: false,
  };

  function tailFrames() {
    const opt = TAIL_OPTIONS.find((o) => o.id === state.tail);
    return opt ? opt.frames : Infinity;
  }

  function draw() {
    const dpr = dprOf();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, canvas.width / dpr, canvas.height / dpr);
    spans.clear();

    const frame = state.frame;
    const tail = tailFrames();
    const selected = state.selectedId !== null ? model.trackById.get(state.selectedId) : null;
    const dim = selected ? DIM_ALPHA : 1;
    const lineW = clamp(1.1 * Math.sqrt(Math.max(view.scale, 0.25)), 0.9, 3);

    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';

    if (state.showRegion) drawRegion();
    if (state.showKymoLines && model.kymographLines) drawKymoLines();
    if (state.showGhost) drawGhost(dim);
    if (state.showDetections) drawDetections(frame, dim);
    shortLivedCount = state.showShortLived ? drawShortLived(frame) : countShortLived(frame);
    if (state.showTails && tail > 0) drawTails(frame, tail, dim, lineW, selected);
    if (state.showMarkers) drawMarkers(frame, dim, selected);
    if (state.showEvents && model.events && !state.curating) drawEvents(frame);
    // An area mark draws itself on the marks layer; this outline is the
    // legacy key button's own area while one is being dragged out.
    if (state.areaDraft || (state.area && !state.area.mark)) drawArea(state.areaDraft || state.area);
    if (state.markedIds && state.markedIds.size) drawMarkRings(frame);
    const suggested = state.suggestId !== null ? model.trackById.get(state.suggestId) : null;
    if (suggested && suggested !== selected) drawSuggested(suggested, lineW);
    if (selected) drawSelected(selected, frame, lineW);
    if (state.curating) drawCuration(frame, selected, lineW);
    if (state.showIds) drawIds(frame, selected);
    if (state.colorMode === 'direction' && model.cellBody && !model.linksUnreliable) drawCellBody();

    drawScaleBar();
  }

  /** A small plus on the cell body, the point Direction measures from. */
  function drawCellBody() {
    const x = view.sx(model.cellBody.x);
    const y = view.sy(model.cellBody.y);
    const r = 5;
    ctx.save();
    ctx.lineCap = 'butt';
    for (const [w, c] of [[3.2, 'rgba(0,0,0,0.75)'], [1.4, 'rgba(255,255,255,0.95)']]) {
      ctx.strokeStyle = c;
      ctx.lineWidth = w;
      ctx.beginPath();
      ctx.moveTo(x - r, y); ctx.lineTo(x + r, y);
      ctx.moveTo(x, y - r); ctx.lineTo(x, y + r);
      ctx.stroke();
    }
    ctx.restore();
  }

  /**
   * The region of interest the analysis was restricted to: a dashed light
   * line over a dark rim, so it reads on bright comets and on dark background
   * alike. Neutral on purpose: it is a boundary of the analysis, not a
   * category or a judgement, and every hue on this canvas already means one.
   * Drawn first, under the tracks it bounds.
   */
  function drawRegion() {
    const region = model.analysisRegion;
    if (!region || !region.polygons) return;
    ctx.save();
    ctx.beginPath();
    for (const polygon of region.polygons) {
      for (let i = 0; i < polygon.length; i++) {
        const x = view.sx(polygon[i][1]);
        const y = view.sy(polygon[i][0]);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.closePath();
    }
    ctx.lineJoin = 'miter';
    ctx.setLineDash([]);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(0, 0, 0, 0.55)';
    ctx.stroke();
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = 'rgba(236, 239, 243, 0.92)';
    ctx.stroke();
    ctx.restore();
  }

  function isRejected(t) {
    return t.status === STATUS_REJECTED;
  }

  /** Filtered out of the "Only marked" view. The selected track is never hidden. */
  function hidden(t) {
    return state.visibleIds !== null && !state.visibleIds.has(t.id) && t.id !== state.selectedId;
  }

  /**
   * Read `qc.path_speed_unreliable_track_ids` to mark raw speeds excluded from the
   * qualified median. Keep the raw measurement visible. On the EB1 reference movie this
   * separates 37 of 128 tracks with static-blob localisation jitter.
   */
  function isSpeedUnreliable(t) {
    // An edited trajectory has no current QC assessment. Do not carry a
    // source receipt's exclusion ring over hand-moved geometry.
    if (t.edited) return false;
    if (model.pathSpeedReport) return model.pathSpeedReport.excludedIds.has(t.id);
    return model.pathSpeedUnreliable.has(t.id);
  }

  function drawMarkRings(frame) {
    const pairs = frame >= 0 && frame < model.perFrame.length ? model.perFrame[frame] : null;
    if (!pairs) return;
    const r = clamp(3.4 * Math.sqrt(Math.max(view.scale, 0.3)), 2.6, 9) + 4;
    const p = new Path2D();
    for (let k = 0; k < pairs.length; k += 2) {
      const t = model.tracks[pairs[k]];
      if (!t || !state.markedIds.has(t.id) || hidden(t)) continue;
      const x = view.sx(t.xs[pairs[k + 1]]);
      const y = view.sy(t.ys[pairs[k + 1]]);
      p.moveTo(x + r, y);
      p.arc(x, y, r, 0, Math.PI * 2);
    }
    // Dark under-stroke first, for the same reason markers carry a rim: the ring
    // must survive a saturated comet head.
    ctx.lineWidth = 2.6;
    ctx.strokeStyle = 'rgba(4,6,9,0.8)';
    ctx.stroke(p);
    ctx.lineWidth = 1.2;
    ctx.strokeStyle = '#e7eaef';
    ctx.stroke(p);
  }

  /* Each track's last step as a unit vector (source px), for the bar that
   * caps a comet disappearance across the way the comet was going. */
  const lastStep = new Map();
  function headingAtEnd(id) {
    if (lastStep.has(id)) return lastStep.get(id);
    const t = model.trackById.get(id);
    let v = null;
    if (t && t.n >= 2) {
      const dx = t.xs[t.n - 1] - t.xs[t.n - 2];
      const dy = t.ys[t.n - 1] - t.ys[t.n - 2];
      const d = Math.hypot(dx, dy);
      if (d > 1e-6) v = [dx / d, dy / d];
    }
    lastStep.set(id, v);
    return v;
  }

  /**
   * The events layer. A comet disappearance is a short bar across the comet's
   * last heading, just ahead of where it was last seen: the stop sign of a
   * pathway diagram, a shape no other mark here uses. White over a dark rim,
   * so it holds on a bright comet and on black. On the event's own frame it is
   * full strength; afterwards it stays at a third, so playing the movie builds
   * the map of where comets stopped being tracked. Labelled tips: a catastrophe
   * is a down-pointing triangle in the shrinkage colour, a rescue an
   * up-pointing one in the growth colour: shape and colour both differ.
   */
  function drawEvents(frame) {
    const ev = model.events;
    const r = clamp(3.4 * Math.sqrt(Math.max(view.scale, 0.3)), 2.6, 9);
    const inView = (x, y) => !(x < -12 || y < -12 || x > view.cssW + 12 || y > view.cssH + 12);
    const strokeTwice = (path, colour, alpha, width) => {
      ctx.lineWidth = width + 2.2;
      ctx.strokeStyle = 'rgba(4,6,9,' + (0.8 * alpha) + ')';
      ctx.stroke(path);
      ctx.lineWidth = width;
      ctx.strokeStyle = withAlpha(colour, alpha);
      ctx.stroke(path);
    };
    ctx.save();
    ctx.setLineDash([]);
    ctx.lineCap = 'round';
    if (ev.kind === 'comet') {
      const half = r + 1.5;
      const now = new Path2D();
      const past = new Path2D();
      for (const e of ev.disappearances) {
        if (e.frame > frame) continue;
        const x = view.sx(e.x);
        const y = view.sy(e.y);
        if (!inView(x, y)) continue;
        const v = headingAtEnd(e.id) || [1, 0];
        // Ahead of the comet's last position by its marker's radius, so the
        // bar sits in front of the comet rather than across it.
        const cx = x + v[0] * (r + 2);
        const cy = y + v[1] * (r + 2);
        const p = e.frame === frame ? now : past;
        p.moveTo(cx - v[1] * half, cy + v[0] * half);
        p.lineTo(cx + v[1] * half, cy - v[0] * half);
      }
      strokeTwice(past, '#ffffff', 0.38, 1.6);
      strokeTwice(now, '#ffffff', 1, 2.2);
    } else {
      const tri = (list, down, colour) => {
        const now = new Path2D();
        const past = new Path2D();
        const s = r + 1.5;
        for (const e of list) {
          if (e.frame > frame) continue;
          const x = view.sx(e.x);
          const y = view.sy(e.y);
          if (!inView(x, y)) continue;
          const p = e.frame === frame ? now : past;
          const d = down ? 1 : -1;
          p.moveTo(x - s, y - d * s * 0.6);
          p.lineTo(x + s, y - d * s * 0.6);
          p.lineTo(x, y + d * s);
          p.closePath();
        }
        ctx.lineJoin = 'round';
        strokeTwice(past, colour, 0.4, 1.5);
        strokeTwice(now, colour, 1, 2);
      };
      tri(ev.catastrophes, true, segmentColor('shrink'));
      tri(ev.rescues, false, segmentColor('growth'));
    }
    ctx.restore();
  }

  /**
   * Kymograph lines, as the kymograph page and the reply's picture draw them:
   * white dashes over a dark rim, the line's letter at its start and an
   * arrowhead at its end (left to right on its kymograph).
   * Under the tracks, like the analysis region.
   */
  function drawKymoLines() {
    ctx.save();
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.font = theme().mark;
    model.kymographLines.forEach((line, index) => {
      const pts = line.pts.map((p) => [view.sx(p[1]), view.sy(p[0])]);
      for (const [style, width, dash] of [['rgba(0,0,0,0.7)', 3.5, []], ['rgba(255,255,255,0.85)', 1.5, [6, 4]]]) {
        ctx.setLineDash(dash);
        ctx.beginPath();
        pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
        ctx.strokeStyle = style;
        ctx.lineWidth = width;
        ctx.stroke();
      }
      ctx.setLineDash([]);
      // Arrowhead along the last stretch, tip on the line's end.
      const tip = pts[pts.length - 1];
      let k = pts.length - 2;
      while (k > 0 && Math.hypot(tip[0] - pts[k][0], tip[1] - pts[k][1]) < 12) k--;
      const from = pts[Math.max(0, k)];
      const run = Math.hypot(tip[0] - from[0], tip[1] - from[1]);
      if (run > 0) {
        const ux = (tip[0] - from[0]) / run;
        const uy = (tip[1] - from[1]) / run;
        for (const [style, grow] of [['rgba(0,0,0,0.75)', 2], ['#ffffff', 0]]) {
          const sz = 11 + grow;
          ctx.beginPath();
          ctx.moveTo(tip[0] + ux * grow, tip[1] + uy * grow);
          ctx.lineTo(tip[0] - ux * sz - uy * sz * 0.5, tip[1] - uy * sz + ux * sz * 0.5);
          ctx.lineTo(tip[0] - ux * sz + uy * sz * 0.5, tip[1] - uy * sz - ux * sz * 0.5);
          ctx.closePath();
          ctx.fillStyle = style;
          ctx.fill();
        }
      }
      // The letter on a dark plate at the line's start, 13 px like every stage
      // label; letters by line order when the record names none.
      const text = line.letter || String.fromCharCode(65 + (index % 26));
      const w = ctx.measureText(text).width + 8;
      const x = clamp(pts[0][0] - w / 2, 0, view.cssW - w);
      const y = clamp(pts[0][1] - 10, 0, view.cssH - 20);
      ctx.fillStyle = 'rgba(0,0,0,0.65)';
      ctx.fillRect(x, y, w, 20);
      ctx.fillStyle = '#ffffff';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'center';
      ctx.fillText(text, x + w / 2, y + 10.5);
    });
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';
    ctx.restore();
  }

  /** The area a person drew: a white dotted outline over a dark rim, finer
   *  than the analysis region's dashes so the two never read as one. */
  function drawArea(a) {
    const x0 = view.sx(Math.min(a.x0, a.x1));
    const y0 = view.sy(Math.min(a.y0, a.y1));
    const x1 = view.sx(Math.max(a.x0, a.x1));
    const y1 = view.sy(Math.max(a.y0, a.y1));
    ctx.save();
    ctx.lineJoin = 'miter';
    ctx.setLineDash([]);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(0,0,0,0.6)';
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    ctx.setLineDash([2, 3]);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = '#ffffff';
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    ctx.restore();
  }

  function drawGhost(dim) {
    const p = new Path2D();
    for (const t of model.tracks) {
      if (hidden(t)) continue;
      p.moveTo(view.sx(t.xs[0]), view.sy(t.ys[0]));
      for (let i = 1; i < t.n; i++) p.lineTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
      if (!spans.has(t.index)) spans.set(t.index, [0, t.n - 1]);
    }
    ctx.strokeStyle = 'rgba(150,162,178,' + (0.2 * dim + 0.05) + ')';
    ctx.lineWidth = 0.8;
    ctx.stroke(p);
  }

  /**
   * Detections in this frame that no kept track passes through. A detection
   * is on a track when a point of a track alive in this frame carries its
   * detection id, or, for a point with no id, sits within half a pixel of it.
   * Rejected tracks still count as kept: rejection is a verdict, not a miss.
   */
  let shortLivedCount = 0;
  function shortLivedAt(frame) {
    if (!model.detections) return [];
    const list = model.detections.byFrame.get(frame);
    if (!list || !list.length) return [];
    const pairs = frame >= 0 && frame < model.perFrame.length ? model.perFrame[frame] : null;
    const ids = new Set();
    const loose = [];
    if (pairs) {
      for (let k = 0; k < pairs.length; k += 2) {
        const t = model.tracks[pairs[k]];
        if (!t) continue;
        const pi = pairs[k + 1];
        if (t.frames[pi] !== frame) continue;
        // An interpolated gap point stands for no detection, so it claims none.
        if (t.gaps && t.gaps[pi]) continue;
        const id = t.detIds ? t.detIds[pi] : -1;
        if (id >= 0) ids.add(id);
        else loose.push(t.xs[pi], t.ys[pi]);
      }
    }
    const out = [];
    // A run restricted to a region tracked nothing outside it, so a spot out
    // there was not "seen too briefly": it gets no ring.
    const region = model.analysisRegion && model.analysisRegion.polygons ? model.analysisRegion.polygons : null;
    for (const d of list) {
      if (ids.has(d.detId)) continue;
      if (region && !regionContains(region, d.y, d.x)) continue;
      let near = false;
      for (let i = 0; i < loose.length; i += 2) {
        if (Math.abs(loose[i] - d.x) <= 0.5 && Math.abs(loose[i + 1] - d.y) <= 0.5) { near = true; break; }
      }
      if (!near) out.push(d);
    }
    return out;
  }

  /** Rings inside the view: the count the legend shows is the rings drawn. */
  function onView(d) {
    const x = view.sx(d.x);
    const y = view.sy(d.y);
    return !(x < -20 || y < -20 || x > view.cssW + 20 || y > view.cssH + 20);
  }
  function countShortLived(frame) {
    return shortLivedAt(frame).filter(onView).length;
  }

  /** A faint open ring where a marker would be: the comet is real, it was
   *  seen, and it was not followed long enough to measure. Neutral, thin and
   *  translucent, under every track mark, so it never reads as a track. */
  function drawShortLived(frame) {
    const list = shortLivedAt(frame).filter(onView);
    if (!list.length) return 0;
    const r = clamp(3.4 * Math.sqrt(Math.max(view.scale, 0.3)), 2.6, 9) + 1.5;
    const p = new Path2D();
    for (const d of list) {
      const x = view.sx(d.x);
      const y = view.sy(d.y);
      p.moveTo(x + r, y);
      p.arc(x, y, r, 0, Math.PI * 2);
    }
    ctx.save();
    ctx.setLineDash([]);
    ctx.lineWidth = 2.4;
    ctx.strokeStyle = 'rgba(4,6,9,0.45)';
    ctx.stroke(p);
    ctx.lineWidth = 1.1;
    ctx.strokeStyle = 'rgba(236,239,243,0.62)';
    ctx.stroke(p);
    ctx.restore();
    return list.length;
  }

  function drawDetections(frame, dim) {
    if (!model.detections) return;
    const list = model.detections.byFrame.get(frame);
    if (!list || !list.length) return;
    // An open square around each spot: a shape no other mark uses (tracks
    // are dots, the QC caveat and the marks are rings), in a colour no track
    // uses, 2 px wide on a 4 px dark halo, so it shows on a bright comet head
    // and on dark background alike. Half a side of 4 to 10 px puts the edge
    // outside a comet head at fit zoom. A selected track dims the tracks,
    // not the detections the user is counting, below 60%.
    const half = clamp(4.5 * Math.sqrt(Math.max(view.scale, 0.3)), 4, 10);
    const p = new Path2D();
    for (const d of list) {
      const x = view.sx(d.x);
      const y = view.sy(d.y);
      if (x < -20 || y < -20 || x > view.cssW + 20 || y > view.cssH + 20) continue;
      p.rect(x - half, y - half, half * 2, half * 2);
    }
    ctx.save();
    ctx.globalAlpha = Math.max(dim, 0.6);
    ctx.lineJoin = 'miter';
    ctx.strokeStyle = 'rgba(0, 0, 0, 0.85)';
    ctx.lineWidth = 4;
    ctx.stroke(p);
    ctx.strokeStyle = DETECTION_COLOR;
    ctx.lineWidth = 2;
    ctx.stroke(p);
    ctx.restore();
  }

  function tailSpan(t, frame, tail) {
    if (t.frames[0] > frame || hidden(t)) return null;
    // "Full track" is the history of tracks still alive.
    if (tail === Infinity && t.endFrame < frame) return null;
    const end = pointBefore(t, frame);
    const minFrame = frame - tail;
    if (end < 0 || t.frames[end] < minFrame) return null;
    let start = end;
    while (start > 0 && t.frames[start - 1] >= minFrame) start--;
    return [start, end];
  }

  function drawTails(frame, tail, dim, lineW, selected) {
    const buckets = new Map();
    // Rejected tracks are drawn faint and dashed rather than removed. A
    // rejection is a reversible, auditable judgement, so the evidence for it
    // has to stay visible — a curator must be able to see what they threw out
    // and take it back.
    const struck = new Map();
    // Tails of tracks the analysis will not state a speed for. Drawn dotted, at
    // reduced but still legible weight: the points are real measurements and
    // must stay visible and clickable — what is withheld is the rate, not the
    // positions — but a run of dots does not read as a swept trajectory the way
    // a solid stroke does.
    const unstated = new Map();
    const perPoint = state.colorMode === 'speed' || state.colorMode === 'segment'
      || (state.colorMode === 'direction' && directionPerPoint(model));

    for (const t of model.tracks) {
      const span = tailSpan(t, frame, tail);
      if (!span) continue;
      const [start, end] = span;
      spans.set(t.index, span);
      if (selected && t.id === selected.id) continue; // drawn separately, on top
      // Rejection wins over the QC caveat: a curator's verdict is the more
      // actionable statement, and a track cannot be both struck out and merely
      // annotated without one of the two marks becoming unreadable.
      const target = isRejected(t) ? struck
        : state.showCaveats && isSpeedUnreliable(t) ? unstated
          : buckets;

      if (perPoint && target === buckets) {
        for (let i = start; i < end; i++) {
          const p = addToBucket(buckets, colorFor(model, t, i + 1, state.colorMode, state.colourBlind));
          p.moveTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
          p.lineTo(view.sx(t.xs[i + 1]), view.sy(t.ys[i + 1]));
        }
      } else {
        const p = addToBucket(target, colorFor(model, t, end, state.colorMode, state.colourBlind));
        p.moveTo(view.sx(t.xs[start]), view.sy(t.ys[start]));
        for (let i = start + 1; i <= end; i++) p.lineTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
      }
    }

    ctx.lineWidth = lineW;
    // Links the analysis does not trust: thin and dashed, so a zigzag between
    // neighbouring comets does not read as a measured trajectory.
    const unreliable = !!model.linksUnreliable;
    if (unreliable) {
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.lineWidth = Math.max(0.7, lineW * 0.6);
    }
    for (const [color, path] of buckets) {
      ctx.strokeStyle = dim < 1 ? withAlpha(color, dim) : color;
      ctx.stroke(path);
    }
    if (unreliable) ctx.restore();
    if (unstated.size) {
      // A dot pattern, not the [2,3] dash a rejection uses: the two states are
      // side by side in a curated frame and have to be told apart at a glance.
      ctx.save();
      ctx.setLineDash([1, 2.6]);
      ctx.lineWidth = Math.max(0.9, lineW * 0.85);
      for (const [color, path] of unstated) {
        // 0.65, not the rejection layer's 0.22: measured on this movie, a dotted
        // stroke fainter than this disappears entirely where it crosses a bright
        // punctum, which understates data that was really collected. The dash
        // pattern, not the alpha, is what has to carry the distinction.
        ctx.strokeStyle = withAlpha(color, 0.65 * dim);
        ctx.stroke(path);
      }
      ctx.restore();
    }
    if (struck.size) {
      ctx.save();
      ctx.setLineDash([2, 3]);
      ctx.lineWidth = Math.max(0.8, lineW * 0.7);
      for (const [color, path] of struck) {
        ctx.strokeStyle = withAlpha(color, 0.22 * dim);
        ctx.stroke(path);
      }
      ctx.restore();
    }
  }

  function drawMarkers(frame, dim, selected) {
    // Wide enough that the comet shows inside the ring.
    const r = clamp(3.4 * Math.sqrt(Math.max(view.scale, 0.3)), 2.6, 9) + 2;
    const pairs = frame >= 0 && frame < model.perFrame.length ? model.perFrame[frame] : null;
    if (!pairs) return;
    const solid = new Map();
    const hollow = new Map();
    const rejectedMarks = [];
    const verifiedMarks = [];
    const caveatMarks = [];
    for (let k = 0; k < pairs.length; k += 2) {
      const t = model.tracks[pairs[k]];
      const pi = pairs[k + 1];
      if (!t || (selected && t.id === selected.id) || hidden(t)) continue;
      const x = view.sx(t.xs[pi]);
      const y = view.sy(t.ys[pi]);
      if (x < -12 || y < -12 || x > view.cssW + 12 || y > view.cssH + 12) continue;
      if (isRejected(t)) { rejectedMarks.push(x, y); continue; }
      if (t.status === STATUS_VERIFIED) verifiedMarks.push(x, y);
      if (state.showCaveats && isSpeedUnreliable(t)) caveatMarks.push(x, y);
      const color = colorFor(model, t, pi, state.colorMode, state.colourBlind);
      const p = addToBucket(t.gaps[pi] ? hollow : solid, color);
      p.moveTo(x + r, y);
      p.arc(x, y, r, 0, Math.PI * 2);
    }
    // A thin dark rim: without it a bright marker on a saturated comet head
    // loses its edge and the centroid becomes hard to judge.
    //
    // Every rim, then every fill — two passes over the buckets, not a
    // fill-then-stroke pair per bucket. Paired, a later colour bucket's rim was
    // painted across an earlier bucket's fill wherever two markers overlap:
    // measured at up to 167/255 in a channel over 28 px, and present in 3 of
    // 119 frames of the *sparse* synthetic demo, which is the easy case. A
    // marker's colour is its track's identity, so a neighbour darkening it is a
    // misattribution, not an aesthetic slip — and identity is already carrying
    // only ~10 distinguishable values (see `DISTINGUISHABLE_TRACK_COLORS`), so
    // there is nothing spare to give away.
    //
    // Rims first means each is a ring *outside* its own fill rather than a
    // stroke straddling the edge, so the width doubles to keep the visible
    // ring at 1 px. The fill now keeps its exact colour to the boundary
    // instead of being darkened by its own rim — which is the more correct
    // appearance for a mark whose colour is the datum, and the reason this is
    // not compensated back to the old look.
    //
    // Rings, not dots: a filled dot covered the comet pixels it marks, so the
    // comet itself stays visible inside its ring. A measured position is a
    // solid ring; a gap-filled one is a broken ring.
    ctx.lineWidth = 3.4;
    ctx.strokeStyle = 'rgba(4,6,9,' + (0.5 * Math.min(1, dim * 2)) + ')';
    for (const [, path] of solid) ctx.stroke(path);
    ctx.lineWidth = 1.6;
    for (const [color, path] of solid) {
      ctx.strokeStyle = dim < 1 ? withAlpha(color, dim * 1.6) : withAlpha(color, 0.95);
      ctx.stroke(path);
    }
    ctx.save();
    ctx.setLineDash([2, 2]);
    ctx.lineWidth = 1.1;
    for (const [color, path] of hollow) {
      ctx.strokeStyle = dim < 1 ? withAlpha(color, dim * 1.6) : color;
      ctx.stroke(path);
    }
    ctx.restore();

    if (caveatMarks.length) {
      // A broken halo *outside* the marker, for the same reason the verified
      // ring is a ring: the position is measured and stays exactly as drawn.
      // What the analysis withheld is the speed, and a ring — a shape with no
      // direction in it, drawn in gaps — is the shape of "no rate stated".
      // Additive, so the solid/hollow channel keeps meaning gap-filled.
      const v = verdictColors();
      const halo = new Path2D();
      const hr = r + 3.6;
      for (let i = 0; i < caveatMarks.length; i += 2) {
        halo.moveTo(caveatMarks[i] + hr, caveatMarks[i + 1]);
        halo.arc(caveatMarks[i], caveatMarks[i + 1], hr, 0, Math.PI * 2);
      }
      ctx.save();
      ctx.setLineDash([2.2, 2.2]);
      ctx.lineWidth = 1.7;
      ctx.strokeStyle = withAlpha(v.caveat, 0.95 * Math.min(1, dim * 2));
      ctx.stroke(halo);
      ctx.restore();
    }

    if (rejectedMarks.length || verifiedMarks.length) {
      const v = verdictColors();
      if (verifiedMarks.length) {
        // An outer ring, not a fill: verified is a statement about the track,
        // and overpainting the marker would hide the position it affirms.
        const ring = new Path2D();
        for (let i = 0; i < verifiedMarks.length; i += 2) {
          ring.moveTo(verifiedMarks[i] + r + 2.5, verifiedMarks[i + 1]);
          ring.arc(verifiedMarks[i], verifiedMarks[i + 1], r + 2.5, 0, Math.PI * 2);
        }
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = withAlpha(v.verified, 0.95 * Math.min(1, dim * 2));
        ctx.stroke(ring);
      }
      if (rejectedMarks.length) {
        const slash = new Path2D();
        const s = r * 0.85;
        for (let i = 0; i < rejectedMarks.length; i += 2) {
          const x = rejectedMarks[i];
          const y = rejectedMarks[i + 1];
          slash.moveTo(x - s, y - s);
          slash.lineTo(x + s, y + s);
          slash.moveTo(x + s, y - s);
          slash.lineTo(x - s, y + s);
        }
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = withAlpha(v.rejected, 0.55 * Math.min(1, dim * 2));
        ctx.stroke(slash);
      }
    }
  }

  /**
   * Curation cues: the editable point handles on the selected track, the live
   * position of a point being dragged, and the pending merge partner.
   *
   * Drawn above everything else because they are the only elements on screen a
   * click will change.
   */
  function drawCuration(frame, selected, lineW) {
    const v = verdictColors();

    if (state.mergeFromId !== null && state.mergeFromId !== undefined) {
      const from = model.trackById.get(state.mergeFromId);
      if (from) {
        const p = new Path2D();
        p.moveTo(view.sx(from.xs[0]), view.sy(from.ys[0]));
        for (let i = 1; i < from.n; i++) p.lineTo(view.sx(from.xs[i]), view.sy(from.ys[i]));
        ctx.save();
        ctx.setLineDash([5, 3]);
        ctx.lineWidth = lineW + 2.2;
        ctx.strokeStyle = withAlpha(v.verified, 0.75);
        ctx.stroke(p);
        ctx.restore();
      }
    }

    if (selected) {
      // Every point of the selected track gets a handle, so it is obvious what
      // can be grabbed and what the track is actually made of.
      const handles = new Path2D();
      for (let i = 0; i < selected.n; i++) {
        const x = view.sx(selected.xs[i]);
        const y = view.sy(selected.ys[i]);
        if (x < -8 || y < -8 || x > view.cssW + 8 || y > view.cssH + 8) continue;
        handles.moveTo(x - 2, y - 2);
        handles.rect(x - 2, y - 2, 4, 4);
      }
      ctx.lineWidth = 1;
      ctx.strokeStyle = withAlpha(v.sel, 0.75);
      ctx.stroke(handles);
    }

    const ch = state.crosshair;
    if (ch && Number.isFinite(ch.x) && Number.isFinite(ch.y)) {
      // A gap at the centre, so the crosshair never covers the comet it aims at.
      const x = view.sx(ch.x);
      const y = view.sy(ch.y);
      const path = new Path2D();
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        path.moveTo(x + dx * 4, y + dy * 4);
        path.lineTo(x + dx * 13, y + dy * 13);
      }
      // A cursor mark, not data: white over a dark rim, as on the kymograph
      // page. Green here read as the verified verdict or the growth phase.
      ctx.save();
      ctx.lineWidth = 4;
      ctx.strokeStyle = 'rgba(0,0,0,0.75)';
      ctx.stroke(path);
      ctx.lineWidth = 1.75;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke(path);
      ctx.restore();
    }

    const dp = state.dragPoint;
    if (dp) {
      const x = view.sx(dp.x);
      const y = view.sy(dp.y);
      ctx.save();
      ctx.setLineDash([3, 2]);
      ctx.strokeStyle = v.sel;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(x, y, 7, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      const origin = model.trackById.get(dp.trackId);
      if (origin) {
        const oi = pointAtFrame(origin, dp.frame);
        if (oi >= 0) {
          ctx.strokeStyle = withAlpha(v.sel, 0.5);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(view.sx(origin.xs[oi]), view.sy(origin.ys[oi]));
          ctx.lineTo(x, y);
          ctx.stroke();
        }
      }
    }
  }

  /**
   * The nearest editable point to a CSS-space position, at the current frame.
   *
   * Restricted to the selected track by design. A drag that could grab any
   * track's point would make a mis-click silently edit a track the curator was
   * not looking at, and that edit would land in the provenance log looking
   * entirely deliberate.
   */
  function hitTestPoint(cssX, cssY, tolCss) {
    const id = state.selectedId;
    if (id === null || id === undefined) return null;
    const t = model.trackById.get(id);
    if (!t) return null;
    const tol = tolCss === undefined ? 9 : tolCss;
    let best = null;
    let bestD2 = tol * tol;
    for (let i = 0; i < t.n; i++) {
      const x = view.sx(t.xs[i]);
      const y = view.sy(t.ys[i]);
      const d2 = (x - cssX) * (x - cssX) + (y - cssY) * (y - cssY);
      if (d2 < bestD2) {
        bestD2 = d2;
        best = { trackId: t.id, frame: t.frames[i], y: t.ys[i], x: t.xs[i] };
      }
    }
    return best;
  }

  /** A pending join's suggested track: its whole path on a light halo, in
   *  its own colour, so the track a second j joins is on the image. */
  function drawSuggested(t, lineW) {
    if (!t.n) return;
    const p = new Path2D();
    p.moveTo(view.sx(t.xs[0]), view.sy(t.ys[0]));
    for (let i = 1; i < t.n; i++) p.lineTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
    ctx.strokeStyle = 'rgba(255,255,255,0.45)';
    ctx.lineWidth = lineW + 5;
    ctx.stroke(p);
    ctx.strokeStyle = colorFor(model, t, t.n - 1, state.colorMode, state.colourBlind);
    ctx.lineWidth = lineW + 0.6;
    ctx.stroke(p);
  }

  function drawSelected(t, frame, lineW) {
    const span = spans.get(t.index);
    const i0 = span ? span[0] : 0;
    const i1 = span ? span[1] : t.n - 1;

    // Full path, faint, so the whole trajectory is visible while selected.
    const full = new Path2D();
    full.moveTo(view.sx(t.xs[0]), view.sy(t.ys[0]));
    for (let i = 1; i < t.n; i++) full.lineTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
    ctx.strokeStyle = 'rgba(255,255,255,0.35)';
    ctx.lineWidth = Math.max(1, lineW * 0.8);
    ctx.stroke(full);

    if (i1 > i0) {
      const p = new Path2D();
      p.moveTo(view.sx(t.xs[i0]), view.sy(t.ys[i0]));
      for (let i = i0 + 1; i <= i1; i++) p.lineTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
      const pickedWidth = lineW * 1.5;
      ctx.strokeStyle = 'rgba(255,255,255,0.55)';
      ctx.lineWidth = pickedWidth + 2.5;
      ctx.stroke(p);
      ctx.lineWidth = pickedWidth;
      if (state.colorMode === 'speed' || state.colorMode === 'segment'
        || (state.colorMode === 'direction' && directionPerPoint(model))) {
        for (let i = i0; i < i1; i++) {
          ctx.strokeStyle = colorFor(model, t, i + 1, state.colorMode, state.colourBlind);
          ctx.beginPath();
          ctx.moveTo(view.sx(t.xs[i]), view.sy(t.ys[i]));
          ctx.lineTo(view.sx(t.xs[i + 1]), view.sy(t.ys[i + 1]));
          ctx.stroke();
        }
      } else {
        // The colour the mode gives it, so selecting a track never recolours it.
        ctx.strokeStyle = colorFor(model, t, i1, state.colorMode, state.colourBlind);
        ctx.stroke(p);
      }
    }

    // Start marker, then the crosshair at the current frame.
    ctx.fillStyle = 'rgba(255,255,255,0.85)';
    ctx.beginPath();
    ctx.arc(view.sx(t.xs[0]), view.sy(t.ys[0]), 2.4, 0, Math.PI * 2);
    ctx.fill();

    const pi = pointAtFrame(t, frame);
    if (pi >= 0) {
      const x = view.sx(t.xs[pi]);
      const y = view.sy(t.ys[pi]);
      const r = clamp(4.6 * Math.sqrt(Math.max(view.scale, 0.3)), 4, 13);
      ctx.strokeStyle = verdictColors().sel;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.moveTo(x - r - 5, y);
      ctx.lineTo(x - r - 1.5, y);
      ctx.moveTo(x + r + 1.5, y);
      ctx.lineTo(x + r + 5, y);
      ctx.moveTo(x, y - r - 5);
      ctx.lineTo(x, y - r - 1.5);
      ctx.moveTo(x, y + r + 1.5);
      ctx.lineTo(x, y + r + 5);
      ctx.stroke();

      // Same reason as the verdict below: selecting a track must not be what
      // makes its caveat disappear. Outside the crosshair's tick marks, which
      // reach to r + 5.
      if (isSpeedUnreliable(t)) {
        const v = verdictColors();
        ctx.save();
        ctx.setLineDash([2.2, 2.2]);
        ctx.lineWidth = 1.7;
        ctx.strokeStyle = v.caveat;
        ctx.beginPath();
        ctx.arc(x, y, r + 7.5, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }

      // The selected track is drawn by this function rather than by
      // drawMarkers, so without this its verdict would be the one thing you
      // could not see on the track you are actually working on.
      if (t.status === STATUS_VERIFIED || t.status === STATUS_REJECTED) {
        const v = verdictColors();
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        if (t.status === STATUS_VERIFIED) {
          ctx.strokeStyle = v.verified;
          ctx.arc(x, y, r + 3.5, 0, Math.PI * 2);
        } else {
          ctx.strokeStyle = v.rejected;
          const s = r * 0.7;
          ctx.moveTo(x - s, y - s); ctx.lineTo(x + s, y + s);
          ctx.moveTo(x + s, y - s); ctx.lineTo(x - s, y + s);
        }
        ctx.stroke();
      }
    }
  }

  function drawIds(frame, selected) {
    const pairs = frame >= 0 && frame < model.perFrame.length ? model.perFrame[frame] : null;
    if (!pairs) return;
    ctx.font = theme().mark;
    ctx.textBaseline = 'middle';
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(0,0,0,0.8)';
    let drawn = 0;
    for (let k = 0; k < pairs.length && drawn < MAX_LABELS; k += 2) {
      const t = model.tracks[pairs[k]];
      const pi = pairs[k + 1];
      if (!t || hidden(t)) continue;
      const x = view.sx(t.xs[pi]) + 8;
      const y = view.sy(t.ys[pi]) - 8;
      if (x < 0 || y < 0 || x > view.cssW || y > view.cssH) continue;
      const label = String(t.id);
      ctx.strokeText(label, x, y);
      ctx.fillStyle = selected && t.id === selected.id ? '#ffffff' : '#d7dbe1';
      ctx.fillText(label, x, y);
      drawn++;
    }
  }

  function drawScaleBar() {
    const pxUm = model.calib.pixelSizeUm;
    // Sized against the visible image, not the stage: a bar asked to be a fifth
    // of a stage that is mostly empty is a fifth of nothing the reader is
    // looking at.
    const rect = view.imgRect;
    if (!rect.visible) return;
    const targetPx = Math.min(120, Math.max(48, rect.w * 0.2));
    const physical = model.calib.hasSpatial && pxUm > 0;
    // The bar is horizontal, so it is scaled by x and only by x. The two axes
    // differ whenever the encoder rounded the tile dimensions apart, and a bar
    // drawn at the y scale would be a wrong length against the image it sits on
    // — the one mark on the stage a reader measures other things against.
    const pxPerSource = view.pxPerSourceX;
    const targetValue = physical
      ? (targetPx / pxPerSource) * pxUm
      : targetPx / pxPerSource;
    const nice = physical
      ? [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100]
      : [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
    let value = nice[nice.length - 1];
    for (const c of nice) { if (c >= targetValue) { value = c; break; } }
    const lenPx = physical
      ? (value / pxUm) * pxPerSource
      : value * pxPerSource;
    if (!Number.isFinite(lenPx) || lenPx < 8 || lenPx > rect.w - 24) return;

    // The bottom-right of the drawn image, so the bar always sits against the
    // thing it measures.
    const x1 = rect.x1 - 14;
    const x0 = x1 - lenPx;
    const y = rect.y1 - 14;
    ctx.strokeStyle = 'rgba(6,8,11,0.75)';
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.moveTo(x0, y); ctx.lineTo(x1, y);
    ctx.stroke();
    ctx.strokeStyle = 'rgba(232,238,245,0.9)';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(x0, y); ctx.lineTo(x1, y);
    ctx.moveTo(x0, y - 3); ctx.lineTo(x0, y + 3);
    ctx.moveTo(x1, y - 3); ctx.lineTo(x1, y + 3);
    ctx.stroke();

    // White 13 px text on a 60 % black plate, the readout treatment the stage
    // uses everywhere, so the label holds over a bright comet.
    const label = (value < 1 ? value.toFixed(1) : String(value)) +
      (physical ? ' µm' : ' px');
    ctx.font = theme().mark;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'right';
    const tw = ctx.measureText(label).width;
    const plateH = 20;
    const plateY = y - 8 - plateH;
    ctx.fillStyle = 'rgba(0,0,0,0.6)';
    if (typeof ctx.roundRect === 'function') {
      ctx.beginPath();
      ctx.roundRect(x1 - tw - 12, plateY, tw + 12, plateH, 5);
      ctx.fill();
    } else {
      ctx.fillRect(x1 - tw - 12, plateY, tw + 12, plateH);
    }
    ctx.fillStyle = '#ffffff';
    ctx.fillText(label, x1 - 6, plateY + plateH / 2 + 0.5);
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';
  }

  /** Nearest drawn path within `tolCss`. Marks can query a frame without seeking. */
  function hitTest(cssX, cssY, tolCss, frame) {
    const tol = tolCss === undefined ? 7 : tolCss;
    const tail = frame !== undefined && state.showTails ? tailFrames() : 0;
    let best = null;
    let bestD2 = tol * tol;
    for (const t of model.tracks) {
      let span;
      if (frame === undefined) {
        span = spans.get(t.index);
        // With Tails off a comet's ring is still drawn, so it still picks.
        if (!span && !state.showTails && state.showMarkers && !hidden(t)) {
          const pi = pointAtFrame(t, state.frame);
          if (pi >= 0) span = [pi, pi];
        }
      } else {
        span = tail > 0 ? tailSpan(t, frame, tail) : null;
        if (!span && state.showGhost && !hidden(t)) span = [0, t.n - 1];
      }
      if (!span) continue;
      const [i0, i1] = span;
      for (let i = i0; i <= i1; i++) {
        const x1 = view.sx(t.xs[i]);
        const y1 = view.sy(t.ys[i]);
        let d2 = (x1 - cssX) * (x1 - cssX) + (y1 - cssY) * (y1 - cssY);
        if (d2 < bestD2) { bestD2 = d2; best = t; }
        if (i < i1) {
          const x2 = view.sx(t.xs[i + 1]);
          const y2 = view.sy(t.ys[i + 1]);
          d2 = segDist2(cssX, cssY, x1, y1, x2, y2);
          if (d2 < bestD2) { bestD2 = d2; best = t; }
        }
      }
    }
    return best;
  }

  return { state, draw, hitTest, hitTestPoint, ctx, shortLivedCount: () => shortLivedCount, shortLivedAt };
}

function segDist2(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len2 = dx * dx + dy * dy;
  if (len2 < 1e-9) return (px - x1) * (px - x1) + (py - y1) * (py - y1);
  let t = ((px - x1) * dx + (py - y1) * dy) / len2;
  t = clamp(t, 0, 1);
  const qx = x1 + t * dx;
  const qy = y1 + t * dy;
  return (px - qx) * (px - qx) + (py - qy) * (py - qy);
}

/* ── marks: what a person drew (marks.js) ─────────────────────────── */

const MARK_RIM = 'rgba(0, 0, 0, 0.72)';
const MARK_INK = '#ffffff';
const MARK_FILL = 'rgba(255, 255, 255, 0.16)';

/**
 * The marks layer: committed marks on their frame, and the shape being drawn,
 * on a transparent canvas of their own above the tracks. While a pointer is
 * down only this canvas redraws (stage.js), so drawing never re-blits the
 * movie, rescans the tracks or reads a pixel back.
 *
 * Marks are neutral, not data: a white line over a dark rim, which reads on a
 * bright comet and on dark background alike. The picked mark is drawn heavier
 * and an area's inside is lightly filled, with square handles on its corners;
 * nothing is shown by a coloured edge. The shape being drawn is dashed.
 *
 * `state.frame` is the timeline frame shown; a mark's `frame` counts
 * frames in the source movie.
 */
export function createMarksLayer(canvas, model, view) {
  const ctx = canvas.getContext('2d');
  const state = {
    frame: 0,
    marks: [],
    pickedId: null,
    // {id, points_yx} in source pixels while a mark or corner is dragged.
    moving: null,
    // The shape being drawn: {kind: 'point'|'line'|'rect'|'poly', pts, hover}.
    draft: null,
  };
  const labelBoxes = new Map();
  let draws = 0;

  const visible = (m) => m.frame === null || m.frame === sourceFrameAt(model, state.frame);
  const maxPolygonHandles = 24;
  const hasVertexHandles = (mark) => mark && mark.kind !== 'point' &&
    (mark.shape !== 'polygon' || mark.points_yx.length <= maxPolygonHandles);
  const css = (p) => [view.sx(p[1]), view.sy(p[0])];
  function pointsOf(m) {
    let pts = state.moving?.id === m.id ? state.moving.points_yx : m.points_yx;
    if (m.shape === 'rectangle') {
      const { y0, x0, y1, x1 } = boundsOf(pts);
      const dy = y0 === y1 ? 0.5 : 0;
      const dx = x0 === x1 ? 0.5 : 0;
      if (dy || dx) pts = rectangleCorners(y0 - dy, x0 - dx, y1 + dy, x1 + dx);
    }
    const [dy, dx] = driftShiftAt(model, state.frame);
    return dy || dx ? pts.map(([y, x]) => [y - dy, x - dx]) : pts;
  }

  function trace(pts, close) {
    ctx.beginPath();
    pts.forEach((p, i) => {
      const [x, y] = css(p);
      if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    });
    if (close) ctx.closePath();
  }

  function stroke(heavy, dashed) {
    ctx.setLineDash([]);
    ctx.lineWidth = heavy ? 5.5 : 3.5;
    ctx.strokeStyle = MARK_RIM;
    ctx.stroke();
    ctx.setLineDash(dashed ? [6, 4] : []);
    ctx.lineWidth = heavy ? 2.8 : 1.6;
    ctx.strokeStyle = MARK_INK;
    ctx.stroke();
    ctx.setLineDash([]);
  }

  function ring(p, heavy, dashed) {
    const [x, y] = css(p);
    ctx.beginPath();
    ctx.arc(x, y, heavy ? 8 : 7, 0, Math.PI * 2);
    if (heavy) { ctx.fillStyle = MARK_FILL; ctx.fill(); }
    stroke(heavy, dashed);
    // The pixel itself: a dot at its centre.
    ctx.beginPath();
    ctx.arc(x, y, 1.6, 0, Math.PI * 2);
    ctx.fillStyle = MARK_INK;
    ctx.fill();
  }

  function handles(pts, first) {
    for (let i = 0; i < pts.length; i++) {
      const [x, y] = css(pts[i]);
      const r = i === 0 && first ? 5 : 3.5;
      ctx.fillStyle = MARK_RIM;
      ctx.fillRect(x - r - 1.5, y - r - 1.5, 2 * r + 3, 2 * r + 3);
      ctx.fillStyle = MARK_INK;
      ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
    }
  }

  function shape(kind, pts, heavy, dashed) {
    if (kind === 'point') { ring(pts[0], heavy, dashed); return; }
    trace(pts, kind === 'area');
    if (kind === 'area' && heavy) { ctx.fillStyle = MARK_FILL; ctx.fill(); }
    stroke(heavy, dashed);
  }

  /** The id on a dark plate: beside a point's ring, at a line's first end,
   *  above an area's top corner; kept on the stage. */
  function label(m, pts) {
    let anchor = pts[0];
    if (m.kind === 'area') for (const p of pts) if (p[0] < anchor[0] || (p[0] === anchor[0] && p[1] < anchor[1])) anchor = p;
    const [ax, ay] = css(anchor);
    const text = m.id;
    const w = ctx.measureText(text).width + 10;
    const h = 20;
    let x = m.kind === 'point' ? ax + 10 : ax - w / 2;
    let y = m.kind === 'point' ? ay - h - 6 : ay - h - 8;
    if (y < 2) y = ay + (m.kind === 'point' ? 10 : 8);
    x = clamp(x, 2, Math.max(2, view.cssW - w - 2));
    ctx.fillStyle = 'rgba(0, 0, 0, 0.66)';
    ctx.fillRect(x, y, w, h);
    ctx.fillStyle = MARK_INK;
    ctx.fillText(text, x + 5, y + h / 2 + 0.5);
    labelBoxes.set(m.id, { x, y, w, h });
  }

  function draftPoints(d) {
    if (d.kind === 'rect') {
      const [a, b] = d.pts;
      const y0 = Math.min(a[0], b[0]); const y1 = Math.max(a[0], b[0]);
      const x0 = Math.min(a[1], b[1]); const x1 = Math.max(a[1], b[1]);
      return [[y0, x0], [y0, x1], [y1, x1], [y1, x0]];
    }
    return d.hover && (d.kind === 'line' || d.kind === 'poly') ? d.pts.concat([d.hover]) : d.pts;
  }

  function drawDraft() {
    const d = state.draft;
    if (!d || !d.pts.length) return;
    const pts = draftPoints(d);
    if (d.kind === 'point') { ring(pts[0], false, true); return; }
    if (pts.length >= 2) {
      trace(pts, d.kind === 'rect' || (d.kind === 'poly' && pts.length >= 3));
      stroke(false, true);
    }
    const closing = d.kind === 'poly' && d.pts.length >= 3;
    const corners = d.kind === 'rect' ? pts : d.pts;
    handles(closing && corners.length > maxPolygonHandles ? corners.slice(0, 1) : corners, closing);
  }

  function draw() {
    draws++;
    const dpr = dprOf();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, canvas.width / dpr, canvas.height / dpr);
    labelBoxes.clear();
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    const shown = state.marks.filter(visible);
    for (const m of shown) shape(m.kind, pointsOf(m), m.id === state.pickedId, false);
    const picked = shown.find((m) => m.id === state.pickedId);
    if (hasVertexHandles(picked)) handles(pointsOf(picked), false);
    ctx.font = theme().mark;
    ctx.textBaseline = 'middle';
    for (const m of shown) label(m, pointsOf(m));
    ctx.textBaseline = 'alphabetic';
    drawDraft();
  }

  function pointUnder(m, cx, cy) {
    const [x, y] = css(pointsOf(m)[0]);
    return (x - cx) ** 2 + (y - cy) ** 2 <= 100;
  }

  /** A picked point can be dragged by its dot even over a track. */
  function hitPickedPoint(cx, cy) {
    const m = state.marks.find((m) => m.id === state.pickedId);
    return m?.kind === 'point' && visible(m) && pointUnder(m, cx, cy) ? { id: m.id, vertex: -1 } : null;
  }

  /** The mark under a css point: `{id, vertex}`, where `vertex` is the index
   *  of the picked mark's corner under it, or -1 for the mark as a whole. The
   *  picked mark's corners come first, then the topmost mark's label, line
   *  or edge (within 6 px), then a point. The inside of an area is not the
   *  mark's, and a point gives way where `trackUnder(cx, cy)` says a track
   *  lies under it: a click there picks the track. */
  function hit(cx, cy, trackUnder) {
    const shown = state.marks.filter(visible);
    const picked = shown.find((m) => m.id === state.pickedId);
    if (hasVertexHandles(picked)) {
      const pts = pointsOf(picked).map(css);
      for (let j = 0; j < pts.length; j++) {
        if ((pts[j][0] - cx) ** 2 + (pts[j][1] - cy) ** 2 <= 49) return { id: picked.id, vertex: j };
      }
    }
    // The picked mark first, so a mark picked in the list can be dragged
    // where another lies on top of it.
    const order = shown.slice();
    if (picked) { order.splice(order.indexOf(picked), 1); order.push(picked); }
    for (let i = order.length - 1; i >= 0; i--) {
      const m = order[i];
      const box = labelBoxes.get(m.id);
      if (box && cx >= box.x && cx <= box.x + box.w && cy >= box.y && cy <= box.y + box.h) return { id: m.id, vertex: -1 };
      if (m.kind === 'point') continue;
      const pts = pointsOf(m).map(css);
      const n = m.kind === 'area' ? pts.length : pts.length - 1;
      for (let k = 0; k < n; k++) {
        const a = pts[k];
        const b = pts[(k + 1) % pts.length];
        if (segDist2(cx, cy, a[0], a[1], b[0], b[1]) <= 36) return { id: m.id, vertex: -1 };
      }
    }
    if (trackUnder && trackUnder(cx, cy)) return null;
    for (let i = order.length - 1; i >= 0; i--) {
      const m = order[i];
      if (m.kind === 'point' && pointUnder(m, cx, cy)) return { id: m.id, vertex: -1 };
    }
    return null;
  }

  /** A mark's box on the stage in css px, or null when it is not shown. */
  function screenBox(id) {
    const m = state.marks.find((k) => k.id === id);
    if (!m || !visible(m)) return null;
    let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
    for (const p of pointsOf(m)) {
      const [x, y] = css(p);
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
    const pad = m.kind === 'point' ? 9 : 4;
    return { x0: x0 - pad, y0: y0 - pad, x1: x1 + pad, y1: y1 + pad };
  }

  return { state, draw, hit, hitPickedPoint, screenBox, visible, get draws() { return draws; } };
}

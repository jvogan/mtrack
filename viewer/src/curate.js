// Manual track curation: the editing operations, the provenance log, and the
// client-side exports.
//
// The one rule this module exists to enforce
// ------------------------------------------
// **An edit is a logged operation, never a silent mutation.** The tracks the
// viewer draws are always the pristine result with an ordered list of
// operations replayed over it — there is no other path by which a coordinate
// can change. That is what makes a curated dataset usable as ground truth: a
// reviewer can read the log and see that a human moved a point 0.3 px rather
// than 8 px, and can reproduce the curated tracks from the original result
// byte for byte.
//
// Undo is therefore not a separate mechanism. It pops the last operation and
// replays what remains from the pristine base, which is literally the same
// code path as loading a saved log. That is why undo restores state exactly:
// there is no incremental inverse to get wrong.

import { ViewerError, assertSafeJson, clamp, isNum } from './util.js';
import { documentStats, makeTrack, pathSpeedQcStatus, rebuildIndex } from './model.js';

export const CURATION_SCHEMA = 'mtrack.curation.v1';
export const GROUNDTRUTH_SCHEMA = 'mtrack.groundtruth.v1';

export const STATUS_UNREVIEWED = 'unreviewed';
export const STATUS_VERIFIED = 'verified';
export const STATUS_REJECTED = 'rejected';

/** An operation without an author is attributed to the log's curator. */
export const AUTHOR_HUMAN = 'human';
export const AUTHOR_ASSISTANT = 'assistant';

/** The rule an `authorship` block states. Word for word the same as
 *  `ASSISTANT_REVIEW_RULE` in `python/src/mtrack/curation.py`. */
export const ASSISTANT_REVIEW_RULE =
  'assistant-authored operations are replayed but never count as human ' +
  'review: an assistant verify_track leaves the track unreviewed as a ' +
  'proposal; an assistant reject_track removes the track from the ' +
  'measurements and stays unconfirmed until a person rejects or restores it; ' +
  'a track whose points or identity an assistant changed is unreviewed until ' +
  'a person verifies it';

const AUTHOR_KEYS = new Set(['kind', 'name']);
const MAX_AUTHOR_NAME_CHARS = 200;
const SELECTION_KEYS = new Set(['batch', 'criterion', 'parameters', 'observed']);
const MAX_SELECTION_TEXT_CHARS = 200;
const MAX_SELECTION_LIST_ITEMS = 10000;

/** How many operations deep undo reaches. The *log* is never truncated — this
 *  bounds only how far back the keyboard can walk, so a long session cannot
 *  make each undo an unbounded replay. */
export const MAX_UNDO_DEPTH = 200;

/** Search radius, in source pixels, for the local intensity maximum a newly
 *  added point snaps to. Three pixels is about one PSF sigma at typical TIRF
 *  sampling: far enough to catch a click that missed the comet head, short
 *  enough that it cannot jump to a neighbouring comet. */
export const SNAP_RADIUS_PX = 3;

/** Widest turn a merge may make before it is flagged as implausible, in
 *  radians. Same 30 degrees the linker's gap-closing gate uses (see
 *  `link.py: GAP_MAX_ANGLE_RAD`), and for the same reason: a microtubule is
 *  stiff over the second or two a join spans, so a large apparent turn nearly
 *  always means two different comets are being stitched together. */
export const MERGE_MAX_ANGLE_RAD = Math.PI / 6;

/** Above this implied speed a join is flagged. `link.py`'s
 *  MAX_PLAUSIBLE_SPEED_UM_MIN, which is roughly three times the fastest
 *  credible mammalian plus-end growth rate. */
export const MERGE_MAX_SPEED_UM_MIN = 60.0;

/** A join spanning more missing frames than this is flagged. */
export const MERGE_WARN_GAP_FRAMES = 5;

/** Below this per-frame displacement (px) a heading is localisation noise
 *  rather than motion, so the angular check is not applied. Mirrors
 *  `link.py: _MIN_DIRECTED_SPEED_PX`. */
const MIN_DIRECTED_STEP_PX = 0.5;

export const CURATION_OPS = [
  'reject_track', 'restore_track', 'verify_track', 'unverify_track',
  'split_track', 'merge_tracks', 'delete_point', 'add_point', 'move_point',
  'new_track',
];

// `new_track` names the track it creates in `new_track_id` and carries no
// `track_id`; every other operation names the track it acts on in `track_id`.
const REQUIRED_FIELDS = {
  split_track: ['at_frame', 'new_track_id'],
  merge_tracks: ['from_track_id'],
  delete_point: ['frame'],
  add_point: ['frame', 'y_px', 'x_px'],
  move_point: ['frame', 'y_px', 'x_px'],
  new_track: ['new_track_id', 'frame', 'y_px', 'x_px'],
};

const INTEGER_FIELDS = {
  split_track: ['at_frame', 'new_track_id'],
  merge_tracks: ['from_track_id'],
  delete_point: ['frame'],
  add_point: ['frame'],
  move_point: ['frame'],
  new_track: ['new_track_id', 'frame'],
};

const COORDINATE_FIELDS = {
  add_point: ['y_px', 'x_px'],
  move_point: ['y_px', 'x_px', 'from_y_px', 'from_x_px'],
  new_track: ['y_px', 'x_px'],
};

const POINT_SOURCES = new Set([
  'detected',
  'linker_interpolation',
  'manual_raw',
  'manual_snapped_to_source_pixels',
  'manual_snapped_to_display_pixels',
]);

/** Operations that change geometry rather than only the review verdict. */
const GEOMETRY_OPS = new Set([
  'split_track', 'merge_tracks', 'delete_point', 'add_point', 'move_point', 'new_track',
]);

/** Operations that place a point from display pixels. A log holding one
 *  cannot export source-resolution ground truth. Mirrors `_PLACING_OPS`. */
const PLACING_OPS = new Set(['add_point', 'move_point', 'new_track']);

/** Operations that mint a track id in `new_track_id`. */
const MINTING_OPS = new Set(['split_track', 'new_track']);

/** The track an operation acts on: the one it creates, for `new_track`. */
export function operationTrackId(op) {
  return op && op.op === 'new_track' ? op.new_track_id : op && op.track_id;
}

/** UTC ISO-8601 to the second. Matches what `mtrack.io` stamps results with;
 *  sub-second precision would imply a resolution the click timing does not
 *  have. */
function utcNow() {
  return new Date().toISOString().replace(/\.\d+Z$/, 'Z');
}

function round4(v) {
  return isNum(v) ? Number(v.toFixed(4)) : null;
}

/** The per-axis calibration sources a result's source records, copied for a
 *  ground-truth source block; keys the result leaves out stay out. */
function axisSources(src) {
  const out = {};
  for (const key of ['pixel_size_calibration_source', 'frame_interval_calibration_source']) {
    if (typeof src[key] === 'string') out[key] = src[key];
  }
  return out;
}

/** How close to a region edge a point may be and still count as on it;
 *  `_ROI_ON_BOUNDARY_PX` in types.py. */
export const ROI_ON_BOUNDARY_PX = 1e-9;

/**
 * Whether source-pixel `(y, x)` lies in the union of `polygons` (`[y, x]`
 * vertices), boundary included. Mirrors `AnalysisRegion.contains` in
 * types.py term for term: the even-odd crossing test, or a distance to some
 * edge of at most `ROI_ON_BOUNDARY_PX`. A point on an edge two shapes share
 * is inside both, so the seam between touching shapes is inside the region.
 */
export function regionContains(polygons, y, x) {
  for (const poly of polygons) {
    const n = poly.length;
    let inside = false;
    let best = Infinity;
    for (let k = 0; k < n; k++) {
      const [y1, x1] = poly[k];
      const [y2, x2] = poly[(k + 1) % n];
      if ((y1 > y) !== (y2 > y)) {
        const xCross = x1 + (y - y1) * (x2 - x1) / (y2 - y1);
        if (x < xCross) inside = !inside;
      }
      const dy = y2 - y1;
      const dx = x2 - x1;
      const t = Math.min(1, Math.max(0, ((y - y1) * dy + (x - x1) * dx) / (dy * dy + dx * dx)));
      best = Math.min(best, Math.hypot(y - (y1 + t * dy), x - (x1 + t * dx)));
    }
    if (inside || best <= ROI_ON_BOUNDARY_PX) return true;
  }
  return false;
}

function wholeNumber(value) {
  return typeof value === 'number' && Number.isSafeInteger(value);
}

/** Copy a validated JSON record without invoking Object.assign's `__proto__`
 * setter semantics. Null-prototype output remains ordinary JSON on export. */
function cloneCurationRecord(record) {
  const clone = Object.create(null);
  for (const key of Object.keys(record)) clone[key] = record[key];
  return clone;
}

function hasOwn(record, key) {
  return Object.prototype.hasOwnProperty.call(record, key);
}

function plainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Characters as Python counts them (code points), so a name at the limit is
 *  accepted or refused by both readers alike. */
function codePointLength(text) {
  let n = 0;
  for (const _ of text) n++; // eslint-disable-line no-unused-vars
  return n;
}

/** `assistant` only when the operation says so; otherwise `human`. Mirrors
 *  `_op_author_kind` in curation.py. */
export function operationAuthorKind(op) {
  const author = op && op.author;
  return plainObject(author) && author.kind === AUTHOR_ASSISTANT
    ? AUTHOR_ASSISTANT
    : AUTHOR_HUMAN;
}

/** Why `author` is not a valid operation author, or ''. Mirrors
 *  `_author_problem`: unknown keys are refused, because a reader that skipped
 *  one could attribute an edit to the wrong party. */
function authorProblem(author) {
  if (!plainObject(author)) {
    return "author must be an object with 'kind' and 'name'";
  }
  const extra = Object.keys(author).filter((key) => !AUTHOR_KEYS.has(key)).sort();
  if (extra.length) {
    return 'author has unknown key(s) ' + extra.join(', ') +
      "; an author has exactly 'kind' and 'name'";
  }
  if (author.kind !== AUTHOR_HUMAN && author.kind !== AUTHOR_ASSISTANT) {
    return 'author.kind is ' + JSON.stringify(author.kind === undefined ? null : author.kind) +
      "; expected 'human' or 'assistant'";
  }
  const name = author.name;
  if (typeof name !== 'string' || name.trim() === '') {
    return 'author.name must be a non-empty string';
  }
  const n = codePointLength(name);
  if (n > MAX_AUTHOR_NAME_CHARS) {
    return 'author.name has ' + n + ' characters; the limit is ' + MAX_AUTHOR_NAME_CHARS;
  }
  return '';
}

/** A JSON scalar, or a bounded flat list of them, with finite numbers only. */
function selectionValueOk(value, nested) {
  if (value === null || typeof value === 'boolean') return true;
  if (typeof value === 'string') return codePointLength(value) <= MAX_SELECTION_TEXT_CHARS;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return false;
    return !Number.isInteger(value) || Math.abs(value) <= Number.MAX_SAFE_INTEGER;
  }
  if (Array.isArray(value) && !nested) {
    return value.length <= MAX_SELECTION_LIST_ITEMS &&
      value.every((item) => !Array.isArray(item) && selectionValueOk(item, true));
  }
  return false;
}

/** Why `selection` is not a valid selection record, or ''. Mirrors
 *  `_selection_problem`. Replay never reads it; its shape is checked so the
 *  description stays a small, flat, finite object a person can read. */
function selectionProblem(selection) {
  if (!plainObject(selection)) {
    return "selection must be an object with 'batch', 'criterion' and 'parameters'";
  }
  const extra = Object.keys(selection).filter((key) => !SELECTION_KEYS.has(key)).sort();
  if (extra.length) {
    return 'selection has unknown key(s) ' + extra.join(', ') +
      "; expected 'batch', 'criterion', 'parameters' and optionally 'observed'";
  }
  if (!wholeNumber(selection.batch) || selection.batch < 1) {
    return 'selection.batch must be a whole number >= 1';
  }
  const criterion = selection.criterion;
  if (typeof criterion !== 'string' || criterion.trim() === '' ||
      codePointLength(criterion) > MAX_SELECTION_TEXT_CHARS) {
    return 'selection.criterion must be a non-empty string';
  }
  for (const key of ['parameters', 'observed']) {
    if (!hasOwn(selection, key)) {
      if (key === 'parameters') return "selection has no 'parameters' object";
      continue;
    }
    const block = selection[key];
    if (!plainObject(block)) return 'selection.' + key + ' must be an object';
    for (const name of Object.keys(block)) {
      if (!selectionValueOk(block[name], false)) {
        return 'selection.' + key + '[' + JSON.stringify(name) + '] must be a string, ' +
          'finite number, boolean, null, or a flat list of those';
      }
    }
  }
  return '';
}

/**
 * The browser-side equivalent of ``mtrack.curation.validate_curation`` for one
 * operation.  Replay must never coerce a string, boolean, fraction, NaN or
 * missing coordinate into a different scientific edit.
 */
export function operationProblem(op, index, bounds) {
  const prefix = 'operation ' + index;
  if (!op || typeof op !== 'object' || Array.isArray(op)) {
    return prefix + ' is not a JSON object';
  }
  if (CURATION_OPS.indexOf(op.op) < 0) {
    return prefix + ' has an unknown op "' + String(op.op) + '"';
  }
  if (op.op === 'new_track') {
    if (hasOwn(op, 'track_id')) {
      return prefix + ' (new_track) has a track_id; a new_track names the track it ' +
        'creates in new_track_id';
    }
  } else if (!wholeNumber(op.track_id)) {
    return prefix + ' (' + op.op + ') has track_id=' + String(op.track_id) +
      ', which is not a whole number';
  }
  for (const key of REQUIRED_FIELDS[op.op] || []) {
    if (op[key] === undefined || op[key] === null) {
      return prefix + ' (' + op.op + ') is missing required field "' + key + '"';
    }
  }
  for (const key of INTEGER_FIELDS[op.op] || []) {
    if (!wholeNumber(op[key])) {
      return prefix + ' (' + op.op + ') has ' + key + '=' + String(op[key]) +
        ', which is not a whole number';
    }
  }
  for (const key of COORDINATE_FIELDS[op.op] || []) {
    if (op[key] !== undefined && !isNum(op[key])) {
      return prefix + ' (' + op.op + ') has ' + key + '=' + String(op[key]) +
        ', which is not a finite pixel coordinate';
    }
  }
  if (op.point_source !== undefined && !POINT_SOURCES.has(op.point_source)) {
    return prefix + ' (' + op.op + ') has unknown point_source="' +
      String(op.point_source) + '"';
  }
  // Type validation alone is not enough for geometry-changing operations. The
  // stage includes letterboxed space around a fitted movie, and converting a
  // click there back to source coordinates legitimately produces a finite
  // negative or over-width value. Such a point is still outside the image and
  // must never become curated ground truth. `bounds` is optional so this helper
  // remains useful for schema-only callers; replay always supplies the model.
  if (bounds && PLACING_OPS.has(op.op)) {
    const frame = op.frame;
    if (wholeNumber(bounds.nFrames) && (frame < 0 || frame >= bounds.nFrames)) {
      return prefix + ' (' + op.op + ') has frame=' + frame +
        ', which is outside the movie';
    }
    for (const [key, limit] of [
      ['y_px', bounds.height],
      ['x_px', bounds.width],
      ['from_y_px', bounds.height],
      ['from_x_px', bounds.width],
    ]) {
      if (op[key] === undefined || !wholeNumber(limit)) continue;
      if (op[key] < 0 || op[key] > limit - 1) {
        return prefix + ' (' + op.op + ') has ' + key + '=' + op[key] +
          ', which is outside the movie';
      }
    }
  }
  // Replay reads the author to decide whether a verdict counts as a person's
  // review, so an author it cannot read is refused rather than guessed.
  if (hasOwn(op, 'author')) {
    const problem = authorProblem(op.author);
    if (problem) return prefix + ' (' + op.op + '): ' + problem;
  }
  if (hasOwn(op, 'selection')) {
    const problem = selectionProblem(op.selection);
    if (problem) return prefix + ' (' + op.op + '): ' + problem;
  }
  if (typeof op.at !== 'string' || op.at.trim() === '') {
    return prefix + ' (' + op.op + ') has no timestamp, so the log is not an audit trail';
  }
  return '';
}

/* ── working records ───────────────────────────────────────────────── */

/** A track mid-edit: plain arrays, so splicing a point is one call. */
function toWork(track) {
  return {
    id: track.id,
    frames: Array.from(track.frames),
    ys: Array.from(track.ys),
    xs: Array.from(track.xs),
    gaps: Array.from(track.gaps),
    detIds: Array.from(track.detIds),
    segments: track.segments,
  };
}

function cloneWork(w) {
  return {
    id: w.id,
    frames: w.frames.slice(),
    ys: w.ys.slice(),
    xs: w.xs.slice(),
    gaps: w.gaps.slice(),
    detIds: w.detIds.slice(),
    segments: w.segments,
  };
}

/** Insertion index that keeps `frames` sorted. */
function insertionIndex(frames, frame) {
  let lo = 0;
  let hi = frames.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid] < frame) lo = mid + 1; else hi = mid;
  }
  return lo;
}

function indexOfFrame(w, frame) {
  const i = insertionIndex(w.frames, frame);
  return i < w.frames.length && w.frames[i] === frame ? i : -1;
}

/** Mean per-frame velocity over the last `k` steps of a work record. */
function headingAtEnd(w, k) {
  const n = w.frames.length;
  if (n < 2) return null;
  const i0 = Math.max(0, n - 1 - (k || 3));
  const df = w.frames[n - 1] - w.frames[i0];
  if (df <= 0) return null;
  return { vy: (w.ys[n - 1] - w.ys[i0]) / df, vx: (w.xs[n - 1] - w.xs[i0]) / df };
}

/** Mean per-frame velocity over the first `k` steps of a work record. */
function headingAtStart(w, k) {
  const n = w.frames.length;
  if (n < 2) return null;
  const i1 = Math.min(n - 1, (k || 3));
  const df = w.frames[i1] - w.frames[0];
  if (df <= 0) return null;
  return { vy: (w.ys[i1] - w.ys[0]) / df, vx: (w.xs[i1] - w.xs[0]) / df };
}

function angleBetween(a, b) {
  const ma = Math.hypot(a.vy, a.vx);
  const mb = Math.hypot(b.vy, b.vx);
  if (!(ma > 0) || !(mb > 0)) return 0;
  return Math.acos(clamp((a.vy * b.vy + a.vx * b.vx) / (ma * mb), -1, 1));
}

/* ── replay ────────────────────────────────────────────────────────── */

/**
 * Apply one operation to a working state. Total and order-dependent: an
 * operation naming a track that no longer exists is skipped and recorded in
 * `problems` rather than throwing, so a hand-edited log still loads and says
 * what is wrong with it. `mtrack.curation.apply_curation` implements exactly
 * this, and `test_curation.py` pins the two against each other.
 */
function applyOp(state, op) {
  const { tracks, status, problems, verdictAuthor, proposed, changed, created } = state;
  const kind = op && op.op;
  const id = Math.round(Number(operationTrackId(op)));
  const by = operationAuthorKind(op);

  function need(trackId) {
    const w = tracks.get(trackId);
    if (!w) problems.push(kind + ': track ' + trackId + ' does not exist at this point in the log');
    return w || null;
  }

  // A geometry edit invalidates verification. Rejection still applies.
  function invalidateVerification(trackId) {
    if (status.get(trackId) === STATUS_VERIFIED) {
      status.set(trackId, STATUS_UNREVIEWED);
      verdictAuthor.delete(trackId);
    }
  }

  // A proposal described the trajectory before this edit. An assistant's edit
  // leaves the track awaiting a person, whoever made the edit before.
  function geometryChanged(trackId) {
    proposed.delete(trackId);
    if (by === AUTHOR_ASSISTANT) changed.add(trackId);
  }

  switch (kind) {
    case 'reject_track': {
      if (!need(id)) return;
      status.set(id, STATUS_REJECTED);
      verdictAuthor.set(id, by);
      proposed.delete(id);
      // A person who rejects a track has reviewed it.
      if (by === AUTHOR_HUMAN) changed.delete(id);
      return;
    }
    case 'restore_track':
    case 'unverify_track': {
      if (!need(id)) return;
      status.set(id, STATUS_UNREVIEWED);
      verdictAuthor.delete(id);
      proposed.delete(id);
      return;
    }
    case 'verify_track': {
      if (!need(id)) return;
      if (by === AUTHOR_ASSISTANT) {
        // An assistant's verification is a proposal for a person to confirm.
        // It never produces "verified", and it does not downgrade a
        // verification a person already gave.
        if (status.get(id) !== STATUS_VERIFIED) {
          status.set(id, STATUS_UNREVIEWED);
          verdictAuthor.delete(id);
          proposed.add(id);
        }
        return;
      }
      status.set(id, STATUS_VERIFIED);
      verdictAuthor.set(id, AUTHOR_HUMAN);
      proposed.delete(id);
      changed.delete(id);
      return;
    }
    case 'split_track': {
      const w = need(id);
      if (!w) return;
      const at = Math.round(Number(op.at_frame));
      const newId = Math.round(Number(op.new_track_id));
      const cut = insertionIndex(w.frames, at);
      if (cut <= 0 || cut >= w.frames.length) {
        problems.push('split_track: frame ' + at + ' leaves track ' + id + ' with an empty half');
        return;
      }
      if (tracks.has(newId)) {
        problems.push('split_track: new track id ' + newId + ' is already taken');
        return;
      }
      const tail = {
        id: newId,
        frames: w.frames.splice(cut),
        ys: w.ys.splice(cut),
        xs: w.xs.splice(cut),
        gaps: w.gaps.splice(cut),
        detIds: w.detIds.splice(cut),
        segments: w.segments,
      };
      tracks.set(newId, tail);
      if (created.has(id)) created.add(newId);
      // Neither half is the trajectory anybody affirmed, so a prior "verified"
      // does not carry over to either. A rejected parent yields rejected halves.
      const parent = status.get(id) || STATUS_UNREVIEWED;
      const inherited = parent === STATUS_REJECTED ? STATUS_REJECTED : STATUS_UNREVIEWED;
      status.set(id, inherited);
      status.set(newId, inherited);
      if (inherited === STATUS_REJECTED && verdictAuthor.has(id)) {
        verdictAuthor.set(newId, verdictAuthor.get(id));
      } else if (inherited !== STATUS_REJECTED) {
        verdictAuthor.delete(id);
      }
      proposed.delete(id);
      if (by === AUTHOR_ASSISTANT || changed.has(id)) {
        changed.add(id);
        changed.add(newId);
      }
      return;
    }
    case 'merge_tracks': {
      const fromId = Math.round(Number(op.from_track_id));
      const into = need(id);
      const from = tracks.get(fromId);
      if (!into) return;
      if (!from) {
        problems.push('merge_tracks: track ' + fromId + ' does not exist at this point in the log');
        return;
      }
      if (fromId === id) {
        problems.push('merge_tracks: cannot merge track ' + id + ' into itself');
        return;
      }
      const overlap = framesOverlap(into.frames, from.frames);
      if (overlap !== null) {
        problems.push('merge_tracks: tracks ' + id + ' and ' + fromId +
          ' both have a point at frame ' + overlap + '; a track cannot be in two places at once');
        return;
      }
      // Capture both verdicts before consuming `fromId`. Python replay uses
      // the same truth table: verification cannot survive a geometry change,
      // while rejection of either input survives because both inputs' points
      // remain in the union. Reading status only after `delete(fromId)` made a
      // rejected source silently become unreviewed in the browser and caused
      // strict authoritative replay to reject the exported log.
      const intoStatus = status.get(id) || STATUS_UNREVIEWED;
      const fromStatus = status.get(fromId) || STATUS_UNREVIEWED;
      // Who rejected each rejected input; undefined for a rejection the base
      // result carried without an author. Python counts those entries too.
      const rejectedBy = [];
      if (intoStatus === STATUS_REJECTED) rejectedBy.push(verdictAuthor.get(id));
      if (fromStatus === STATUS_REJECTED) rejectedBy.push(verdictAuthor.get(fromId));
      const inheritedChange = changed.has(id) || changed.has(fromId);
      const merged = mergeArrays(into, from);
      into.frames = merged.frames;
      into.ys = merged.ys;
      into.xs = merged.xs;
      into.gaps = merged.gaps;
      into.detIds = merged.detIds;
      tracks.delete(fromId);
      status.delete(fromId);
      // The union has a tracker proposal behind it unless both inputs were
      // created in curation.
      if (!created.has(fromId)) created.delete(id);
      created.delete(fromId);
      const joined = intoStatus === STATUS_REJECTED || fromStatus === STATUS_REJECTED
        ? STATUS_REJECTED
        : STATUS_UNREVIEWED;
      status.set(id, joined);
      verdictAuthor.delete(fromId);
      if (joined !== STATUS_REJECTED) {
        verdictAuthor.delete(id);
      } else if (rejectedBy.includes(AUTHOR_ASSISTANT) ||
          // An assistant merge of a rejected and an unrejected track rejects
          // points no person rejected.
          (by === AUTHOR_ASSISTANT && rejectedBy.length < 2)) {
        verdictAuthor.set(id, AUTHOR_ASSISTANT);
      } else if (rejectedBy.includes(AUTHOR_HUMAN)) {
        verdictAuthor.set(id, AUTHOR_HUMAN);
      } else {
        verdictAuthor.delete(id);
      }
      proposed.delete(id);
      proposed.delete(fromId);
      changed.delete(fromId);
      if (by === AUTHOR_ASSISTANT || inheritedChange) changed.add(id);
      return;
    }
    case 'delete_point': {
      const w = need(id);
      if (!w) return;
      const i = indexOfFrame(w, Math.round(Number(op.frame)));
      if (i < 0) {
        problems.push('delete_point: track ' + id + ' has no point at frame ' + op.frame);
        return;
      }
      w.frames.splice(i, 1);
      w.ys.splice(i, 1);
      w.xs.splice(i, 1);
      w.gaps.splice(i, 1);
      w.detIds.splice(i, 1);
      if (w.frames.length === 0) {
        tracks.delete(id);
        status.delete(id);
        verdictAuthor.delete(id);
        proposed.delete(id);
        changed.delete(id);
        created.delete(id);
        return;
      }
      invalidateVerification(id);
      geometryChanged(id);
      return;
    }
    case 'add_point': {
      const w = need(id);
      if (!w) return;
      const frame = Math.round(Number(op.frame));
      if (indexOfFrame(w, frame) >= 0) {
        problems.push('add_point: track ' + id + ' already has a point at frame ' + frame);
        return;
      }
      const at = insertionIndex(w.frames, frame);
      w.frames.splice(at, 0, frame);
      w.ys.splice(at, 0, Number(op.y_px));
      w.xs.splice(at, 0, Number(op.x_px));
      // A hand-placed point is not a detection, so it carries no det_id and
      // therefore no photometry. Marking it a gap point would be worse: gap
      // means "the linker interpolated this", which is a different claim.
      w.gaps.splice(at, 0, 0);
      w.detIds.splice(at, 0, -1);
      invalidateVerification(id);
      geometryChanged(id);
      return;
    }
    case 'move_point': {
      const w = need(id);
      if (!w) return;
      const i = indexOfFrame(w, Math.round(Number(op.frame)));
      if (i < 0) {
        problems.push('move_point: track ' + id + ' has no point at frame ' + op.frame);
        return;
      }
      w.ys[i] = Number(op.y_px);
      w.xs[i] = Number(op.x_px);
      // Once a human moves a linker interpolation, the coordinate is a manual
      // observation. Keeping gap=true would claim the linker invented the new
      // position; keeping a detection id would claim photometry at a point the
      // detector never emitted. v1 represents a manual point as gap=false and
      // det_id=-1 (the operation log preserves that it was moved by hand).
      w.gaps[i] = 0;
      w.detIds[i] = -1;
      invalidateVerification(id);
      geometryChanged(id);
      return;
    }
    case 'new_track': {
      if (tracks.has(id)) {
        problems.push('new_track: track id ' + id + ' is already taken');
        return;
      }
      // One point, placed the way add_point places one: no detection behind
      // it, so no det_id and no photometry, and not a linker gap.
      tracks.set(id, {
        id,
        frames: [Math.round(Number(op.frame))],
        ys: [Number(op.y_px)],
        xs: [Number(op.x_px)],
        gaps: [0],
        detIds: [-1],
        segments: [],
      });
      created.add(id);
      // Nobody has judged the new track. Made by an assistant, it waits for a
      // person like any other track an assistant changed.
      status.delete(id);
      verdictAuthor.delete(id);
      proposed.delete(id);
      changed.delete(id);
      if (by === AUTHOR_ASSISTANT) changed.add(id);
      return;
    }
    default:
      problems.push('unknown operation "' + String(kind) + '" was skipped');
  }
}

/** First frame present in both, or null. */
function framesOverlap(a, b) {
  const set = new Set(a);
  for (const f of b) if (set.has(f)) return f;
  return null;
}

function mergeArrays(a, b) {
  const n = a.frames.length + b.frames.length;
  const frames = new Array(n);
  const ys = new Array(n);
  const xs = new Array(n);
  const gaps = new Array(n);
  const detIds = new Array(n);
  let i = 0;
  let j = 0;
  for (let k = 0; k < n; k++) {
    const takeA = j >= b.frames.length || (i < a.frames.length && a.frames[i] <= b.frames[j]);
    const src = takeA ? a : b;
    const idx = takeA ? i++ : j++;
    frames[k] = src.frames[idx];
    ys[k] = src.ys[idx];
    xs[k] = src.xs[idx];
    gaps[k] = src.gaps[idx];
    detIds[k] = src.detIds[idx];
  }
  return { frames, ys, xs, gaps, detIds };
}

function sortedIds(ids) {
  return Array.from(ids).sort((a, b) => a - b);
}

/** Track ids holding an assistant decision that awaits a person, in Python's
 *  key names and order. Mirrors `CurationState.review_sets`. */
function reviewSets(state) {
  const live = state.tracks;
  const proposed = sortedIds([...state.proposed].filter((t) => live.has(t)));
  const rejected = sortedIds([...live.keys()].filter((t) =>
    state.status.get(t) === STATUS_REJECTED &&
    state.verdictAuthor.get(t) === AUTHOR_ASSISTANT));
  const changed = sortedIds([...state.changed].filter((t) => live.has(t)));
  return {
    assistant_proposed_track_ids: proposed,
    assistant_rejected_unconfirmed_track_ids: rejected,
    assistant_changed_unreviewed_track_ids: changed,
    needs_human_review_track_ids: sortedIds(new Set([...proposed, ...rejected, ...changed])),
  };
}

/** The same four lists, read back from the `review` mark each curated track
 *  carries. Used by the exports, which see tracks rather than replay state. */
export function trackReviewSets(tracks) {
  const proposed = [];
  const rejected = [];
  const changed = [];
  for (const t of tracks) {
    const r = t.review;
    if (!r) continue;
    if (r.proposed) proposed.push(t.id);
    if (r.rejected) rejected.push(t.id);
    if (r.changed) changed.push(t.id);
  }
  return {
    assistant_proposed_track_ids: sortedIds(proposed),
    assistant_rejected_unconfirmed_track_ids: sortedIds(rejected),
    assistant_changed_unreviewed_track_ids: sortedIds(changed),
    needs_human_review_track_ids: sortedIds(new Set([...proposed, ...rejected, ...changed])),
  };
}

function compareText(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

/** Operation counts per author, with an operation that names none counted
 *  under the log's curator as a person. Mirrors `_authors` in curation.py. */
export function curationAuthors(curationDoc) {
  const ops = curationDoc && Array.isArray(curationDoc.operations) ? curationDoc.operations : [];
  const curator = curationDoc ? curationDoc.curator : null;
  const tally = new Map();
  for (const op of ops) {
    const author = op && op.author;
    const key = plainObject(author)
      ? [String(author.kind), String(author.name)]
      : [AUTHOR_HUMAN, typeof curator === 'string' ? curator : null];
    const token = JSON.stringify(key);
    tally.set(token, (tally.get(token) || 0) + 1);
  }
  return [...tally]
    .map(([token, n]) => {
      const [kind, name] = JSON.parse(token);
      return { kind, name, n_operations: n };
    })
    .sort((a, b) => compareText(a.kind, b.kind) || compareText(a.name || '', b.name || ''));
}

/**
 * `params.curation.authorship` as Python's `apply_curation` writes it, or null.
 *
 * Present whenever an assistant wrote an operation or a reopened base still
 * carries an unconfirmed assistant decision. A log written by people alone
 * keeps the provenance shape it always had.
 */
export function authorshipBlock(curationDoc, tracks) {
  const ops = curationDoc && Array.isArray(curationDoc.operations) ? curationDoc.operations : [];
  let nAssistant = 0;
  for (const op of ops) if (operationAuthorKind(op) === AUTHOR_ASSISTANT) nAssistant++;
  const review = trackReviewSets(tracks);
  if (nAssistant === 0 && review.needs_human_review_track_ids.length === 0) return null;
  return {
    rule: ASSISTANT_REVIEW_RULE,
    n_operations_human: ops.length - nAssistant,
    n_operations_assistant: nAssistant,
    authors: curationAuthors(curationDoc),
    assistant_proposed_track_ids: review.assistant_proposed_track_ids,
    assistant_rejected_unconfirmed_track_ids: review.assistant_rejected_unconfirmed_track_ids,
    assistant_changed_unreviewed_track_ids: review.assistant_changed_unreviewed_track_ids,
    needs_human_review_track_ids: review.needs_human_review_track_ids,
  };
}

/* ── the store ─────────────────────────────────────────────────────── */

/**
 * @param {object} model the parsed bundle model; its `tracks` array is
 *   replaced in place on every edit so the overlay and table stay live.
 * @param {object} opts
 *   - `onChange(detail)` after any state change
 *   - `readPatch(frame, ySrc, xSrc, radiusSrc)` intensity grid for snapping,
 *     or null when there is no imagery. Shaped
 *     `{values, w, h, stepX, stepY, originX, originY}`, in source pixels —
 *     rectangular, because the movie's two axes are scaled independently
 *   - `now()` timestamp source, injected so tests are not clock-dependent
 */
export function createCuration(model, opts) {
  const options = opts || {};
  const now = options.now || utcNow;
  const onChange = options.onChange || function () {};
  const blockedReason = model.identityVerified === false
    ? 'This result identity could not be verified. Viewing remains available, but curation ' +
      'is disabled so this page cannot emit a log that claims to belong to unverified content.'
    : model.calib && model.calib.frameStride > 1
      ? 'This viewer uses a ' + model.calib.frameStride + '× display-frame stride. ' +
        'Several source frames map to one displayed frame, so an edit could not name ' +
        'the source point it changed. Rebuild the viewer without temporal subsampling to curate.'
      : '';

  function requireSafeTimeline() {
    if (blockedReason) throw new Error(blockedReason);
  }

  const base = model.tracks.map(toWork);
  const baseIds = new Set(base.map((b) => b.id));
  const segmentsById = new Map(model.tracks.map((t) => [t.id, t.segments]));
  // The statistics the document supplied, captured before the first edit
  // because `commit` replaces `model.tracks` wholesale. A track no operation
  // touched is handed these back rather than having its geometry re-derived —
  // see `makeTrack`. `documentStats` and not `t.stats`: a value the viewer
  // derived at load must stay derived, not be laundered into a measurement.
  const statsById = new Map(model.tracks.map((t) => [t.id, documentStats(t.stats)]));
  const baseStatuses = new Map(model.tracks.map((t) => [
    t.id,
    t.status === STATUS_VERIFIED || t.status === STATUS_REJECTED
      ? t.status
      : STATUS_UNREVIEWED,
  ]));
  let nextId = base.reduce((m, b) => Math.max(m, b.id), -1) + 1;
  // Pending assistant decisions a curated result carried when it was reopened
  // as this base. Without them an assistant rejection would come back as a
  // rejection with no author, indistinguishable from a person's.
  const seed = model.curationAuthorship || null;
  // Tracks an earlier pass created; mirrors `_seed_created` in curation.py.
  const seedCreated = Array.isArray(model.curationCreated) ? model.curationCreated : [];

  let ops = [];
  let redo = [];
  let nUndone = 0;
  let active = false;
  let lastProblems = [];
  let lastReview = null;

  function pointProblem(y, x) {
    if (!isNum(y) || !isNum(x)) return 'point coordinates must be finite numbers';
    if (y < 0 || y > model.height - 1 || x < 0 || x > model.width - 1) {
      return 'point coordinates are outside the movie (' + model.height + '×' + model.width + ' px)';
    }
    return '';
  }

  /**
   * Why a point written at `(y, x)` may not be placed in a region-restricted
   * result, or ''. The caller passes the coordinates as the log will record
   * them (after `round4`). Python's `_need_inside_region` tests the logged
   * value after rounding it to 4 decimals again, which leaves it unchanged,
   * and both sides read region vertices rounded to 6 decimals, half to even.
   * So for a point this viewer logs, both decide the same, with one
   * exception: a hand-edited region whose shapes overlap, where Python
   * refuses every placement and this test does not. Separately, two clients
   * given the same unrounded coordinate at an exact tie log different values
   * (`round4` rounds half up, Python half to even); each still tests the
   * value it logs. Replay does not call it: a log that already holds such a
   * point loads as before, as it does in Python.
   */
  function regionProblem(y, x) {
    const region = model.analysisRegion;
    if (!region || !region.roiRecorded) return '';
    if (!region.polygons) {
      return 'this result was restricted to an analysis region whose outline cannot be read (' +
        region.problem + '), so no point can be checked against it';
    }
    if (regionContains(region.polygons, y, x)) return '';
    return 'the point at y ' + y + ', x ' + x + ' px is outside the analysis region, and this ' +
      'result describes only that region. Place it inside the outline (the outline itself counts ' +
      'as inside)';
  }

  /** Mirrors `_seed_authorship` in curation.py. */
  function seedAuthorship(state) {
    if (!seed) return;
    const live = (ids) => ids.filter((t) => state.tracks.has(t));
    for (const t of live(seed.rejected)) {
      if (state.status.get(t) === STATUS_REJECTED) state.verdictAuthor.set(t, AUTHOR_ASSISTANT);
    }
    for (const t of live(seed.proposed)) {
      if ((state.status.get(t) || STATUS_UNREVIEWED) === STATUS_UNREVIEWED) state.proposed.add(t);
    }
    for (const t of live(seed.changed)) {
      if (state.status.get(t) !== STATUS_VERIFIED) state.changed.add(t);
    }
  }

  function replay(list) {
    const tracks = new Map();
    for (const b of base) tracks.set(b.id, cloneWork(b));
    const state = {
      tracks,
      status: new Map(baseStatuses),
      problems: [],
      // Author kind of the operation that set each track's current verdict.
      verdictAuthor: new Map(),
      // Assistant verifications no person has since verified, rejected or
      // declined, and tracks an assistant changed that no person has since
      // verified or rejected.
      proposed: new Set(),
      changed: new Set(),
      // Tracks a new_track created, with no tracker proposal behind them.
      created: new Set(seedCreated.filter((t) => tracks.has(t))),
    };
    seedAuthorship(state);
    for (const op of list) applyOp(state, op);
    return state;
  }

  /** Put the replay's pending assistant decisions on the tracks it built, as
   *  `track.review`: null, or which decisions await a person. */
  function markReview(state, tracks) {
    lastReview = reviewSets(state);
    const proposed = new Set(lastReview.assistant_proposed_track_ids);
    const rejected = new Set(lastReview.assistant_rejected_unconfirmed_track_ids);
    const changed = new Set(lastReview.assistant_changed_unreviewed_track_ids);
    for (const t of tracks) {
      const p = proposed.has(t.id);
      const r = rejected.has(t.id);
      const c = changed.has(t.id);
      t.review = p || r || c ? { proposed: p, rejected: r, changed: c } : null;
    }
  }
  // The base itself may carry pending decisions and tracks an earlier pass
  // created; the table must show them before the first edit.
  {
    const initial = replay([]);
    markReview(initial, model.tracks);
    for (const t of model.tracks) t.created = initial.created.has(t.id);
  }

  /** Rebuild `model.tracks` from the replayed working state.
   *
   *  Every track is rebuilt on every commit, including tracks the log never
   *  touched — replaying from the pristine base is the whole design and there
   *  is no incremental path to keep correct. So the one question each track
   *  must answer is whether an operation actually changed its geometry, and
   *  `edited` is that answer: a track a human split, merged, or moved a point
   *  in, or one a split brought into existence, versus a track that came out
   *  of the replay byte-identical to the document's.
   *
   *  It decides three things that must not be allowed to disagree. An edited
   *  track's document statistics are stale, so they are dropped and recomputed
   *  from the surviving points, and the table marks those numbers as derived.
   *  Its phase segmentation is also stale, but cannot be faithfully recreated
   *  in the browser, so it is withheld until Python recomputes it.
   *  An untouched track's are still exactly right, so they are handed back
   *  unchanged — which is what makes verifying a track leave every number in
   *  its row alone, and leaves the derived mark meaning what it says. */
  function commit() {
    const state = replay(ops);
    lastProblems = state.problems;
    const touched = touchedIds();
    const next = [];
    for (const w of state.tracks.values()) {
      const edited = !baseIds.has(w.id) || touched.has(w.id);
      const t = makeTrack(
        w.id, 0, w.frames, w.ys, w.xs, w.gaps, w.detIds,
        model.calib, edited ? [] : (segmentsById.get(w.id) || []),
        edited ? null : statsById.get(w.id)
      );
      if (!t) continue;
      t.status = state.status.get(w.id) || STATUS_UNREVIEWED;
      t.edited = edited;
      // Created in curation: no detection lies behind any of its points.
      t.created = state.created.has(w.id);
      next.push(t);
    }
    markReview(state, next);
    model.tracks = next;
    // The result-level summary belongs to the pristine Python analysis. The
    // browser can rebuild display geometry, but it cannot faithfully rerun QC
    // and changepoint dynamics. Expose that state so the Summary panel never
    // presents the old aggregate as though it described pending edits.
    model.curationPending = ops.length > 0;
    rebuildIndex(model);
    onChange({ ops: ops.length, problems: lastProblems });
  }

  function touchedIds() {
    const out = new Set();
    for (const op of ops) {
      if (!GEOMETRY_OPS.has(op.op)) continue;
      if (op.track_id !== undefined) out.add(op.track_id);
      if (op.new_track_id !== undefined) out.add(op.new_track_id);
      if (op.from_track_id !== undefined) out.add(op.from_track_id);
    }
    return out;
  }

  /** Append an operation and re-derive everything from it. Clears redo, the
   *  way every editor does: a new edit after an undo forks the history, and
   *  keeping the abandoned branch reachable would let a curator resurrect an
   *  operation they cannot see. */
  function push(op) {
    requireSafeTimeline();
    op.at = now();
    ops.push(op);
    redo.length = 0;
    commit();
    return op;
  }

  function statusOf(id) {
    const t = model.trackById.get(id);
    return t ? t.status : null;
  }

  /* ── operations ──────────────────────────────────────────────── */

  function setStatus(id, next) {
    const t = model.trackById.get(id);
    if (!t) return null;
    // Setting the status a track already shows is still an edit when it
    // settles an assistant's decision: a person rejecting an assistant's
    // rejection confirms it, and a person unverifying a proposal declines it.
    const r = t.review;
    const settles = !!r && (
      (next === STATUS_REJECTED && r.rejected) ||
      (next === STATUS_UNREVIEWED && r.proposed)
    );
    if (t.status === next && !settles) return null;
    const opName =
      next === STATUS_REJECTED ? 'reject_track'
        : next === STATUS_VERIFIED ? 'verify_track'
          : t.status === STATUS_REJECTED ? 'restore_track' : 'unverify_track';
    return push({ op: opName, track_id: id });
  }

  function toggleReject(id) {
    const s = statusOf(id);
    if (s === null) return null;
    return setStatus(id, s === STATUS_REJECTED ? STATUS_UNREVIEWED : STATUS_REJECTED);
  }

  function toggleVerify(id) {
    const s = statusOf(id);
    if (s === null) return null;
    return setStatus(id, s === STATUS_VERIFIED ? STATUS_UNREVIEWED : STATUS_VERIFIED);
  }

  /**
   * A person accepts what the assistant decided about this track.
   *
   * An unconfirmed assistant rejection becomes the person's own rejection. A
   * proposal, or a track whose points the assistant changed, becomes the
   * person's verification; a changed track that was already rejected stays
   * rejected, now by the person. Each is one ordinary operation without an
   * `author`, so it belongs to the curator.
   */
  function confirm(id) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected', op: null, decision: '' };
    const r = t.review;
    if (r && r.rejected) {
      return { ok: true, reason: '', op: setStatus(id, STATUS_REJECTED), decision: 'rejection' };
    }
    if (r && (r.proposed || r.changed)) {
      const keepRejected = t.status === STATUS_REJECTED;
      const op = push({ op: keepRejected ? 'reject_track' : 'verify_track', track_id: id });
      return { ok: true, reason: '', op, decision: r.proposed ? 'proposal' : 'change' };
    }
    return {
      ok: false,
      reason: 'no assistant decision on track ' + id + ' is waiting for you',
      op: null,
      decision: '',
    };
  }

  /**
   * A person turns down what the assistant decided about this track: a
   * rejection is restored, a proposal is withdrawn. An edit to the points
   * cannot be declined with one operation, so that case says what to do.
   */
  function decline(id) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected', op: null, decision: '' };
    const r = t.review;
    if (r && r.rejected) {
      return { ok: true, reason: '', op: setStatus(id, STATUS_UNREVIEWED), decision: 'rejection' };
    }
    if (r && r.proposed) {
      return { ok: true, reason: '', op: setStatus(id, STATUS_UNREVIEWED), decision: 'proposal' };
    }
    if (r && r.changed) {
      return {
        ok: false,
        reason: 'the assistant changed the points of track ' + id + ', and one operation ' +
          'cannot take that back. Correct the points and press Verify, or reject the track',
        op: null,
        decision: 'change',
      };
    }
    return {
      ok: false,
      reason: 'no assistant decision on track ' + id + ' is waiting for you',
      op: null,
      decision: '',
    };
  }

  /** Can this track be split at `frame`? Splitting puts every point at or
   *  after `frame` into a new track, so both halves must be non-empty. */
  function canSplit(id, frame) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected' };
    if (t.n < 2) return { ok: false, reason: 'a single-point track has nothing to split' };
    if (frame <= t.frames[0]) {
      return { ok: false, reason: 'frame ' + frame + ' is at or before the track start (' + t.frames[0] + ')' };
    }
    if (frame > t.frames[t.n - 1]) {
      return { ok: false, reason: 'frame ' + frame + ' is after the track end (' + t.frames[t.n - 1] + ')' };
    }
    return { ok: true, reason: '' };
  }

  function splitTrack(id, frame) {
    const check = canSplit(id, frame);
    if (!check.ok) return { ok: false, reason: check.reason, op: null };
    const newId = nextId++;
    const op = push({ op: 'split_track', track_id: id, at_frame: frame, new_track_id: newId });
    return { ok: true, reason: '', op, newTrackId: newId };
  }

  /**
   * Whether two tracks may be joined, and whether the join is plausible.
   *
   * Temporal compatibility is a hard gate: a track with two points at the same
   * frame is not a trajectory, it is a contradiction. Everything else is a
   * warning, because a curator looking at the movie knows things the geometry
   * does not — but the warnings are the same three physical gates the linker
   * applies to a closed gap (`link.py: _close_gaps`), so a merge the linker
   * would have refused is never made silently.
   */
  function checkMerge(idA, idB) {
    const a = model.trackById.get(idA);
    const b = model.trackById.get(idB);
    if (!a || !b) return { ok: false, reason: 'one of the tracks no longer exists', warnings: [] };
    if (idA === idB) return { ok: false, reason: 'a track cannot be merged with itself', warnings: [] };

    const first = a.frames[0] <= b.frames[0] ? a : b;
    const second = first === a ? b : a;
    if (first.frames[first.n - 1] >= second.frames[0]) {
      return {
        ok: false,
        reason: 'tracks ' + a.id + ' and ' + b.id + ' overlap in time (frames ' +
          second.frames[0] + '–' + Math.min(first.frames[first.n - 1], second.frames[second.n - 1]) +
          '); a comet cannot be in two places at once',
        warnings: [],
      };
    }

    const warnings = [];
    const dFrames = second.frames[0] - first.frames[first.n - 1];
    const missing = dFrames - 1;
    if (missing > MERGE_WARN_GAP_FRAMES) {
      warnings.push(missing + ' frames are missing across the join (over ' +
        MERGE_WARN_GAP_FRAMES + ')' +
        (model.calib.hasTemporal
          ? '; the comet was unobserved for ' +
            (missing * model.calib.frameIntervalS).toFixed(1) + ' s'
          : '; elapsed time is unknown because the frame interval is uncalibrated'));
    }

    const wFirst = toWork(first);
    const wSecond = toWork(second);
    const dy = second.ys[0] - first.ys[first.n - 1];
    const dx = second.xs[0] - first.xs[first.n - 1];
    const jumpPx = Math.hypot(dy, dx);
    const speedUmMin = model.calib.physical
      ? (jumpPx * model.calib.pixelSizeUm) /
        (dFrames * model.calib.frameIntervalS) * 60
      : NaN;
    if (isNum(speedUmMin) && speedUmMin > MERGE_MAX_SPEED_UM_MIN) {
      warnings.push('the join implies ' + speedUmMin.toFixed(1) + ' µm/min over ' +
        jumpPx.toFixed(1) + ' px, above the ' + MERGE_MAX_SPEED_UM_MIN +
        ' µm/min plausibility ceiling');
    }

    const h1 = headingAtEnd(wFirst, 3);
    const h2 = headingAtStart(wSecond, 3);
    if (h1 && h2 &&
        Math.hypot(h1.vy, h1.vx) > MIN_DIRECTED_STEP_PX &&
        Math.hypot(h2.vy, h2.vx) > MIN_DIRECTED_STEP_PX) {
      const turn = angleBetween(h1, h2);
      if (turn > MERGE_MAX_ANGLE_RAD) {
        warnings.push('the two tracks head ' + (turn * 180 / Math.PI).toFixed(0) +
          '° apart' + (turn > Math.PI / 2 ? ' — that is a direction reversal' : '') +
          '; a microtubule does not turn that far across a join');
      }
    }
    if (h1 && jumpPx > MIN_DIRECTED_STEP_PX && Math.hypot(h1.vy, h1.vx) > MIN_DIRECTED_STEP_PX) {
      const stepTurn = angleBetween(h1, { vy: dy / dFrames, vx: dx / dFrames });
      if (stepTurn > MERGE_MAX_ANGLE_RAD) {
        warnings.push('the join displacement is ' + (stepTurn * 180 / Math.PI).toFixed(0) +
          '° off track ' + first.id + "'s heading");
      }
    }

    return { ok: true, reason: '', warnings, intoId: first.id, fromId: second.id, jumpPx, speedUmMin };
  }

  function mergeTracks(idA, idB) {
    const check = checkMerge(idA, idB);
    if (!check.ok) return { ok: false, reason: check.reason, warnings: [], op: null };
    const op = push({ op: 'merge_tracks', track_id: check.intoId, from_track_id: check.fromId });
    return { ok: true, reason: '', warnings: check.warnings, op, intoId: check.intoId };
  }

  function deletePoint(id, frame) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected', op: null };
    let i = -1;
    for (let k = 0; k < t.n; k++) if (t.frames[k] === frame) { i = k; break; }
    if (i < 0) return { ok: false, reason: 'track ' + id + ' has no point at frame ' + frame, op: null };
    const op = push({
      op: 'delete_point',
      track_id: id,
      frame,
      y_px: round4(t.ys[i]),
      x_px: round4(t.xs[i]),
    });
    return { ok: true, reason: '', op, emptied: t.n === 1 };
  }

  /**
   * Snap a hand-placed point to the nearest local intensity maximum, and say
   * whether it snapped.
   *
   * The distinction is recorded because both coordinates come from the
   * contrast-mapped display sprite, not from source acquisition intensities.
   * A snapped point is a display-image estimate; a raw point is the cursor
   * position. Neither is exported as source-resolution ground truth.
   */
  function snap(frame, ySrc, xSrc) {
    const patch = options.readPatch
      ? options.readPatch(frame, ySrc, xSrc, SNAP_RADIUS_PX)
      : null;
    if (!patch || !patch.values || !patch.w || !patch.h) {
      return { y: ySrc, x: xSrc, snapped: false, distance: 0, reason: 'no imagery to snap to' };
    }
    // The patch is rectangular and its two steps differ whenever the movie's
    // tile dimensions were rounded apart, so nothing here may assume a square.
    const { values, w, h, originY, originX, stepX, stepY } = patch;
    let bestI = -1;
    let bestV = -Infinity;
    for (let r = 0; r < h; r++) {
      for (let c = 0; c < w; c++) {
        const v = values[r * w + c];
        if (v > bestV) { bestV = v; bestI = r * w + c; }
      }
    }
    if (bestI < 0) {
      return { y: ySrc, x: xSrc, snapped: false, distance: 0, reason: 'no imagery to snap to' };
    }
    const br = Math.floor(bestI / w);
    const bc = bestI % w;

    // Intensity-weighted centroid of the 3x3 neighbourhood, so the snap lands
    // sub-pixel rather than on the integer grid. Background is subtracted as
    // the patch minimum first: without it the centroid of a bright spot on a
    // bright background is pulled toward the patch centre.
    let floor = Infinity;
    for (let i = 0; i < values.length; i++) if (values[i] < floor) floor = values[i];
    let sw = 0;
    let sy = 0;
    let sx = 0;
    for (let r = Math.max(0, br - 1); r <= Math.min(h - 1, br + 1); r++) {
      for (let c = Math.max(0, bc - 1); c <= Math.min(w - 1, bc + 1); c++) {
        const wt = Math.max(0, values[r * w + c] - floor);
        sw += wt;
        sy += wt * r;
        sx += wt * c;
      }
    }
    const cr = sw > 0 ? sy / sw : br;
    const cc = sw > 0 ? sx / sw : bc;
    const y = originY + cr * stepY;
    const x = originX + cc * stepX;
    const distance = Math.hypot(y - ySrc, x - xSrc);

    // A flat patch has no maximum to speak of; snapping to the argmax of noise
    // would invent a localisation. Require the peak to stand above the patch
    // floor by more than the patch's own spread.
    let mean = 0;
    for (let i = 0; i < values.length; i++) mean += values[i];
    mean /= values.length;
    let sd = 0;
    for (let i = 0; i < values.length; i++) sd += (values[i] - mean) * (values[i] - mean);
    sd = Math.sqrt(sd / Math.max(1, values.length));
    if (!(bestV - mean > sd) || sd <= 0) {
      return { y: ySrc, x: xSrc, snapped: false, distance: 0, reason: 'no local maximum stands out here' };
    }
    if (distance > SNAP_RADIUS_PX) {
      return { y: ySrc, x: xSrc, snapped: false, distance: 0, reason: 'nearest maximum is out of range' };
    }
    return { y, x, snapped: true, distance, reason: '' };
  }

  function addPoint(id, frame, ySrc, xSrc) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected', op: null };
    for (let k = 0; k < t.n; k++) {
      if (t.frames[k] === frame) {
        return {
          ok: false,
          reason: 'track ' + id + ' already has a point at frame ' + frame +
            ' — drag it instead of adding a second one',
          op: null,
        };
      }
    }
    if (frame < 0 || frame >= model.nFrames) {
      return { ok: false, reason: 'frame ' + frame + ' is outside the movie', op: null };
    }
    const outside = pointProblem(ySrc, xSrc);
    if (outside) return { ok: false, reason: outside, op: null };
    const s = snap(frame, ySrc, xSrc);
    const snappedOutside = pointProblem(s.y, s.x) || regionProblem(round4(s.y), round4(s.x));
    if (snappedOutside) return { ok: false, reason: snappedOutside, op: null };
    const op = push({
      op: 'add_point',
      track_id: id,
      frame,
      y_px: round4(s.y),
      x_px: round4(s.x),
      raw_y_px: round4(ySrc),
      raw_x_px: round4(xSrc),
      snapped: s.snapped,
      snap_distance_px: round4(s.distance),
      // The current viewer reads contrast-mapped sprite pixels. Even a PNG at
      // 1:1 scale is not the source acquisition-intensity plane, so this is
      // deliberately display-derived and cannot be exported as
      // source-resolution localisation ground truth.
      point_source: s.snapped
        ? 'manual_snapped_to_display_pixels'
        : 'manual_raw',
    });
    return { ok: true, reason: s.reason, op, snapped: s.snapped, distance: s.distance };
  }

  /**
   * Create a track for a comet the tracker missed, with one point at `frame`.
   *
   * The point goes through the same bounds checks and the same snap as
   * `addPoint`, and the new id follows the split rule: one above every id the
   * result or this session has used.
   */
  function newTrack(frame, ySrc, xSrc) {
    if (!wholeNumber(frame) || frame < 0 || frame >= model.nFrames) {
      return { ok: false, reason: 'frame ' + frame + ' is outside the movie', op: null };
    }
    const outside = pointProblem(ySrc, xSrc);
    if (outside) return { ok: false, reason: outside, op: null };
    const s = snap(frame, ySrc, xSrc);
    const snappedOutside = pointProblem(s.y, s.x) || regionProblem(round4(s.y), round4(s.x));
    if (snappedOutside) return { ok: false, reason: snappedOutside, op: null };
    const newId = nextId++;
    const op = push({
      op: 'new_track',
      new_track_id: newId,
      frame,
      y_px: round4(s.y),
      x_px: round4(s.x),
      raw_y_px: round4(ySrc),
      raw_x_px: round4(xSrc),
      snapped: s.snapped,
      snap_distance_px: round4(s.distance),
      // Display-derived, as for addPoint: never source-resolution ground truth.
      point_source: s.snapped
        ? 'manual_snapped_to_display_pixels'
        : 'manual_raw',
    });
    return {
      ok: true, reason: s.reason, op, newTrackId: newId, snapped: s.snapped, distance: s.distance,
    };
  }

  function movePoint(id, frame, ySrc, xSrc) {
    const t = model.trackById.get(id);
    if (!t) return { ok: false, reason: 'no track selected', op: null };
    let i = -1;
    for (let k = 0; k < t.n; k++) if (t.frames[k] === frame) { i = k; break; }
    if (i < 0) return { ok: false, reason: 'track ' + id + ' has no point at frame ' + frame, op: null };
    const outside = pointProblem(ySrc, xSrc);
    if (outside) return { ok: false, reason: outside, op: null };
    const fromY = t.ys[i];
    const fromX = t.xs[i];
    if (Math.hypot(ySrc - fromY, xSrc - fromX) < 1e-4) {
      return { ok: false, reason: 'the point did not move', op: null };
    }
    const outsideRegion = regionProblem(round4(ySrc), round4(xSrc));
    if (outsideRegion) return { ok: false, reason: outsideRegion, op: null };
    const op = push({
      op: 'move_point',
      track_id: id,
      frame,
      from_y_px: round4(fromY),
      from_x_px: round4(fromX),
      y_px: round4(ySrc),
      x_px: round4(xSrc),
      moved_px: round4(Math.hypot(ySrc - fromY, xSrc - fromX)),
      point_source: 'manual_raw',
    });
    return { ok: true, reason: '', op };
  }

  /* ── undo / redo ─────────────────────────────────────────────── */

  function canUndo() {
    return ops.length > 0 && redo.length < MAX_UNDO_DEPTH;
  }

  function undo() {
    if (!canUndo()) return null;
    const op = ops.pop();
    redo.push(op);
    nUndone++;
    // The id allocator must rewind too, or redoing a split or a new track
    // would mint a second id and the log would name a track that never appears.
    if (MINTING_OPS.has(op.op) && op.new_track_id === nextId - 1) nextId--;
    commit();
    return op;
  }

  function redoOp() {
    if (!redo.length) return null;
    const op = redo.pop();
    ops.push(op);
    if (MINTING_OPS.has(op.op) && op.new_track_id >= nextId) nextId = op.new_track_id + 1;
    commit();
    return op;
  }

  /* ── documents ───────────────────────────────────────────────── */

  function statusMap() {
    const out = {};
    for (const t of model.tracks) {
      if (t.status && t.status !== STATUS_UNREVIEWED) out[String(t.id)] = t.status;
    }
    return out;
  }

  function summary() {
    let verified = 0;
    let rejected = 0;
    let untouched = 0;
    for (const t of model.tracks) {
      if (t.status === STATUS_VERIFIED) verified++;
      else if (t.status === STATUS_REJECTED) rejected++;
      else untouched++;
    }
    const counts = { added: 0, moved: 0, deleted: 0, splits: 0, merges: 0, snapped: 0, created: 0 };
    for (const op of ops) {
      if (op.op === 'add_point') { counts.added++; if (op.snapped) counts.snapped++; }
      else if (op.op === 'move_point') counts.moved++;
      else if (op.op === 'delete_point') counts.deleted++;
      else if (op.op === 'split_track') counts.splits++;
      else if (op.op === 'merge_tracks') counts.merges++;
      // Its one point is counted here, not in n_points_added, as in Python.
      else if (op.op === 'new_track') counts.created++;
    }
    const displayDerivedGeometry = ops.some((op) =>
      PLACING_OPS.has(op.op) &&
      op.point_source !== 'manual_snapped_to_source_pixels'
    );
    let nAssistant = 0;
    for (const op of ops) if (operationAuthorKind(op) === AUTHOR_ASSISTANT) nAssistant++;
    const review = lastReview;
    return {
      n_operations: ops.length,
      n_operations_undone: nUndone,
      n_tracks_before: base.length,
      n_tracks_after: model.tracks.length,
      n_verified: verified,
      n_rejected: rejected,
      n_unreviewed: untouched,
      n_points_added: counts.added,
      n_points_added_snapped: counts.snapped,
      n_points_added_raw: counts.added - counts.snapped,
      n_points_moved: counts.moved,
      n_points_deleted: counts.deleted,
      n_splits: counts.splits,
      n_merges: counts.merges,
      n_tracks_created: counts.created,
      source_resolution_groundtruth_eligible: !displayDerivedGeometry,
      // The authorship counts Python's add_operations writes, numbers only.
      n_operations_human: ops.length - nAssistant,
      n_operations_assistant: nAssistant,
      n_assistant_proposed: review.assistant_proposed_track_ids.length,
      n_rejected_by_assistant_unconfirmed: review.assistant_rejected_unconfirmed_track_ids.length,
      n_assistant_changed_unreviewed: review.assistant_changed_unreviewed_track_ids.length,
      n_needs_human_review: review.needs_human_review_track_ids.length,
    };
  }

  /** The assistant names the log's operations carry, in first-seen order. */
  function assistantNames() {
    const names = [];
    for (const op of ops) {
      if (operationAuthorKind(op) !== AUTHOR_ASSISTANT) continue;
      if (!names.includes(op.author.name)) names.push(op.author.name);
    }
    return names;
  }

  /** The `mtrack.curation.v1` document. */
  function doc(curator) {
    requireSafeTimeline();
    const src = model.source || {};
    return {
      schema: CURATION_SCHEMA,
      mtrack_version: model.mtrackVersion || null,
      created_at: now(),
      curator: curator === undefined || curator === null || curator === '' ? null : String(curator),
      source_result: {
        filename: src.filename === undefined ? null : src.filename,
        sha256: src.sha256 === undefined ? null : src.sha256,
        result_id: model.resultId || null,
        generated_at: model.generatedAt || null,
        n_tracks: base.length,
      },
      operations: ops.map((op) => cloneCurationRecord(op)),
      track_status: statusMap(),
      summary: summary(),
    };
  }

  return {
    get available() { return blockedReason === ''; },
    get blockedReason() { return blockedReason; },
    get active() { return active; },
    set active(v) {
      active = blockedReason ? false : !!v;
      onChange({ ops: ops.length, problems: lastProblems });
    },
    get operations() { return ops; },
    get problems() { return lastProblems; },
    get undoDepth() { return ops.length; },
    get redoDepth() { return redo.length; },
    /** Copies of the four authorship lists, in Python's key names. */
    get review() {
      const out = {};
      for (const key of Object.keys(lastReview)) out[key] = lastReview[key].slice();
      return out;
    },
    /** Track ids whose assistant decisions await a person, in id order. */
    needsReview() { return lastReview.needs_human_review_track_ids.slice(); },
    assistantNames,
    statusOf,
    setStatus,
    toggleReject,
    toggleVerify,
    confirm,
    decline,
    canSplit,
    splitTrack,
    checkMerge,
    mergeTracks,
    deletePoint,
    addPoint,
    newTrack,
    movePoint,
    snap,
    canUndo,
    undo,
    redo: redoOp,
    summary,
    doc,

    /** Replace the whole log. Replays from the pristine base, so it is the
     *  same code path as every other edit. */
    setOperations(list) {
      requireSafeTimeline();
      assertSafeJson(list, 'Curation operations');
      if (!Array.isArray(list)) {
        throw new ViewerError('Curation operations must be an array.');
      }
      for (let index = 0; index < list.length; index++) {
        const problem = operationProblem(list[index], index, model);
        if (problem) throw new ViewerError(problem);
      }
      ops = list.map((op) => cloneCurationRecord(op));
      redo = [];
      nUndone = 0;
      nextId = base.reduce((m, b) => Math.max(m, b.id), -1) + 1;
      for (const op of ops) {
        if (MINTING_OPS.has(op.op) && op.new_track_id >= nextId) nextId = op.new_track_id + 1;
      }
      commit();
    },

    /**
     * Resume from a downloaded `mtrack.curation.v1` document.
     *
     * Curating a whole field is not a one-sitting job, so a session that
     * cannot be resumed is a session that will be abandoned half-done. The
     * log is the session, so loading it is all that resuming requires.
     *
     * Refuses anything it cannot replay faithfully, and *warns* — loudly, but
     * without refusing — when the log was written against a different result
     * document. A curator may legitimately be replaying decisions onto a
     * re-run of the same movie; they may equally have grabbed the wrong file,
     * in which case the track ids mean nothing and the replay is garbage. The
     * viewer cannot tell which, so it says what it sees and lets the human
     * decide.
     */
    loadDoc(doc) {
      try {
        assertSafeJson(doc, 'Curation log');
      } catch (error) {
        return {
          ok: false,
          reason: error && error.message ? error.message : String(error),
          warnings: [],
        };
      }
      if (blockedReason) {
        return {
          ok: false,
          reason: blockedReason,
          warnings: [],
          source_result: doc && typeof doc === 'object' ? doc.source_result || null : null,
        };
      }
      if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
        return { ok: false, reason: 'that file is not a JSON object', warnings: [] };
      }
      if (doc.schema !== CURATION_SCHEMA) {
        return {
          ok: false,
          warnings: [],
          reason: 'expected schema ' + CURATION_SCHEMA + ', got "' + String(doc.schema) + '"',
        };
      }
      if (!Array.isArray(doc.operations)) {
        return { ok: false, reason: 'the document has no operations array', warnings: [] };
      }
      for (let i = 0; i < doc.operations.length; i++) {
        const op = doc.operations[i];
        const problem = operationProblem(op, i, model);
        if (problem) return { ok: false, reason: problem, warnings: [] };
      }

      const warnings = [];
      const src = doc.source_result;
      const mine = model.source || {};
      if (!src || typeof src !== 'object' || Array.isArray(src)) {
        return {
          ok: false,
          reason: 'the document has no source_result object, so its track ids have no proven source',
          warnings: [],
          source_result: src || null,
        };
      }
      const mismatches = [];
      if (model.resultId) {
        if (!src.result_id) {
          mismatches.push('it has no result identity');
        } else if (src.result_id !== model.resultId) {
          mismatches.push('it was written against a different result');
        }
      } else if (src.result_id) {
        mismatches.push('this viewer result has no identity to compare with the log');
      }
      if (src.generated_at && model.generatedAt && src.generated_at !== model.generatedAt) {
        warnings.push('it was written against a result generated at ' + src.generated_at +
          ', but this one was generated at ' + model.generatedAt);
      }
      if (src.sha256 !== undefined && src.sha256 !== null &&
          (!mine.sha256 || src.sha256 !== mine.sha256)) {
        mismatches.push('it names a different source movie');
      }
      if (src.n_tracks !== undefined && src.n_tracks !== null &&
          (!wholeNumber(src.n_tracks) || src.n_tracks !== base.length)) {
        mismatches.push('it was written against ' + src.n_tracks + ' tracks, and this result has ' +
          base.length);
      }
      if (mismatches.length) {
        return {
          ok: false,
          reason: mismatches.join('; ') +
            '. Replay is refused because numeric track ids can name unrelated tracks.',
          warnings,
          // Return the exact declaration for an audit UI or caller. Most
          // importantly, do not call setOperations and do not re-export it
          // under the current result identity.
          source_result: cloneCurationRecord(src),
        };
      }

      this.setOperations(doc.operations);
      nUndone = Number((doc.summary || {}).n_operations_undone) || 0;
      let nAssistant = 0;
      for (const op of ops) if (operationAuthorKind(op) === AUTHOR_ASSISTANT) nAssistant++;
      return {
        ok: true,
        reason: '',
        warnings,
        problems: lastProblems.slice(),
        curator: typeof doc.curator === 'string' ? doc.curator : '',
        n: ops.length,
        nAssistant,
        assistantNames: assistantNames(),
        nNeedsReview: lastReview.needs_human_review_track_ids.length,
      };
    },
  };
}

/* ── exports ───────────────────────────────────────────────────────── */

export function csvCell(v, digits) {
  if (!isNum(v)) return '';
  return String(Number(v.toFixed(digits === undefined ? 6 : digits)));
}

/** Which tracks a scoped export holds, and the label its rows carry.
 *
 *  Without `options` the export is the legacy whole-result file and has no
 *  `export_scope` column. With `{ tracks, scope }` it holds exactly `tracks`
 *  and every row ends in `scope`, so a subset read on its own still says it
 *  is one. */
function exportSelection(model, options) {
  const scope = options && typeof options.scope === 'string' ? options.scope : null;
  const tracks = options && Array.isArray(options.tracks) ? options.tracks : model.tracks;
  return { scope, sorted: tracks.slice().sort((a, b) => a.id - b.id) };
}

/** The curated `*_tracks.csv` header, in file order: the track statistics,
 *  then `status`, `path_speed_qc_status`, `track_review_status` and
 *  `growth_rate_status`; a scoped export appends
 *  `export_scope`. `python/tests/test_csv_headers_agree_across_components.py`
 *  compares this list with Python's and the connector's. */
export const CURATION_TRACKS_CSV_COLUMNS = [
  'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
  'displacement_um', 'path_length_um', 'straightness', 'mean_path_speed_um_min',
  'path_speed_sd_um_min', 'direction_rad', 'msd_alpha', 'status', 'path_speed_qc_status',
  'track_review_status', 'growth_rate_status',
];

/** The track statistic behind each tracks-CSV column whose name differs from
 *  it. The CSV says "path speed"; the result document and `t.stats` keep the
 *  older names (docs/CONTRACT.md, `*_tracks.csv`). */
export const TRACKS_CSV_STAT_KEY = {
  mean_path_speed_um_min: 'mean_speed_um_min',
  path_speed_sd_um_min: 'speed_sd_um_min',
};

/** The curated `*_points.csv` header, in file order; a scoped export appends
 *  `export_scope`. Compared by the same test. */
export const CURATION_POINTS_CSV_COLUMNS = [
  'track_id', 'frame', 't_s', 'y_px', 'x_px', 'y_um', 'x_um', 'gap',
  'intensity', 'snr', 'status',
];

/** Curated `*_tracks.csv`: the contract's columns, plus `status`. The last
 *  two are Python's: the review status again, and the growth-rate status
 *  from `qc.trust` (`unreadable`, or blank in a file without one). */
export function curationTracksCsv(model, options) {
  if (
    model.identityVerified === false ||
    (model.calib && model.calib.frameStride > 1)
  ) {
    throw new Error('Curated exports require a verified, unstrided source timeline.');
  }
  const cols = CURATION_TRACKS_CSV_COLUMNS.slice(0, CURATION_TRACKS_CSV_COLUMNS.indexOf('status'));
  const { scope, sorted } = exportSelection(model, options);
  const header = CURATION_TRACKS_CSV_COLUMNS.slice();
  if (scope) header.push('export_scope');
  const lines = [header.join(',')];
  const trust = model.trust || { state: 'absent' };
  const growthStatus = trust.state === 'unreadable' ? 'unreadable'
    : trust.state === 'present' ? trust.growth.status : '';
  for (const t of sorted) {
    const row = cols.map((c) => csvCell(t.stats[TRACKS_CSV_STAT_KEY[c] || c]));
    row.push(t.status || STATUS_UNREVIEWED);
    row.push(pathSpeedQcStatus(model, t));
    row.push(t.status || STATUS_UNREVIEWED, growthStatus);
    if (scope) row.push(scope);
    lines.push(row.join(','));
  }
  return lines.join('\n') + '\n';
}

/** Curated `*_points.csv`: the contract's columns, plus `status`.
 *
 *  `intensity` and `snr` are joined from the detection table by `det_id` and
 *  are therefore blank for gap points and for hand-added points — neither has
 *  a detection behind it, and carrying a neighbour's photometry into a row a
 *  human placed would be a fabricated measurement. The optional detections
 *  table is excluded from result_id, so these two columns are auxiliary,
 *  unbound photometry; a verified track status affirms its identity-covered
 *  trajectory, not these values. */
export function curationPointsCsv(model, options) {
  if (
    model.identityVerified === false ||
    (model.calib && model.calib.frameStride > 1)
  ) {
    throw new Error('Curated exports require a verified, unstrided source timeline.');
  }
  const { scope, sorted } = exportSelection(model, options);
  const header = CURATION_POINTS_CSV_COLUMNS.slice();
  if (scope) header.push('export_scope');
  const lines = [header.join(',')];
  const byDet = new Map();
  if (model.detections) {
    for (const list of model.detections.byFrame.values()) {
      for (const d of list) if (d.detId !== undefined && d.detId >= 0) byDet.set(d.detId, d);
    }
  }
  const pxUm = model.calib.pixelSizeUm;
  const dt = model.calib.frameIntervalS;
  for (const t of sorted) {
    const status = t.status || STATUS_UNREVIEWED;
    for (let i = 0; i < t.n; i++) {
      const det = t.gaps[i] ? null : byDet.get(t.detIds[i]);
      const row = [
        String(t.id),
        String(t.frames[i]),
        model.calib.hasTemporal ? csvCell(t.frames[i] * dt) : '',
        csvCell(t.ys[i], 4),
        csvCell(t.xs[i], 4),
        model.calib.hasSpatial ? csvCell(t.ys[i] * pxUm) : '',
        model.calib.hasSpatial ? csvCell(t.xs[i] * pxUm) : '',
        t.gaps[i] ? 'True' : 'False',
        det ? csvCell(det.intensity) : '',
        det ? csvCell(det.snr) : '',
        status,
      ];
      if (scope) row.push(scope);
      lines.push(row.join(','));
    }
  }
  return lines.join('\n') + '\n';
}

/**
 * How much of the movie actually got a verdict.
 *
 * This is the difference between a ground truth and a spot check, and without
 * it the number a benchmark prints is uninterpretable in a specific and
 * dangerous way. Recall over a partial curation is fine: every truth point is
 * a real one. **Precision is not.** A prediction that matches nothing might be
 * a false positive, or might be a perfectly good comet nobody got round to
 * reviewing, and the score cannot tell the difference — so a partially curated
 * movie reports a precision that looks like a tracker failure and is actually
 * a curation gap.
 *
 * The fix is not a warning in a document nobody reads. `fully_reviewed_frames`
 * lists the frame ranges in which *every* surviving track carries a verdict,
 * which is exactly the region over which precision is an error rate. A
 * consumer can restrict scoring to it, or refuse to quote precision without
 * it, and neither depends on a human having remembered to write a note.
 */
function coverageBlock(model, authorship) {
  const nFrames = Math.max(0, model.nFrames);
  const unjudged = new Int32Array(nFrames);
  let verified = 0;
  let rejected = 0;
  let unreviewed = 0;
  // With an authorship block the counts describe what a person judged: an
  // assistant rejection no person confirmed counts as unreviewed here, although
  // the measurements leave that track out. Proposals are already unreviewed.
  const assistantRejected = new Set(
    authorship ? authorship.assistant_rejected_unconfirmed_track_ids : []
  );
  const humanStatus = (t) => (assistantRejected.has(t.id)
    ? STATUS_UNREVIEWED
    : t.status || STATUS_UNREVIEWED);
  for (const t of model.tracks) {
    const status = humanStatus(t);
    if (status === STATUS_VERIFIED) { verified++; continue; }
    if (status === STATUS_REJECTED) { rejected++; continue; }
    unreviewed++;
    for (let i = 0; i < t.n; i++) {
      const f = t.frames[i];
      if (f >= 0 && f < nFrames) unjudged[f]++;
    }
  }

  // A frame with no unreviewed track on it is fully reviewed — including a
  // frame with no tracks at all, which is vacuously true and correct: there
  // are no unjudged predictions there either.
  const ranges = [];
  let start = -1;
  for (let f = 0; f < nFrames; f++) {
    if (unjudged[f] === 0) {
      if (start < 0) start = f;
    } else if (start >= 0) {
      ranges.push([start, f - 1]);
      start = -1;
    }
  }
  if (start >= 0) ranges.push([start, nFrames - 1]);

  const complete = unreviewed === 0;
  const reviewedFrames = ranges.reduce((n, r) => n + (r[1] - r[0] + 1), 0);
  const block = {
    complete,
    n_tracks_curated: model.tracks.length,
    n_verified: verified,
    n_rejected: rejected,
    n_unreviewed: unreviewed,
    movie_frame_range: nFrames ? [0, nFrames - 1] : null,
    fully_reviewed_frames: ranges,
    fully_reviewed_frame_count: reviewedFrames,
    // Must stay word-for-word in step with the same note in
    // python/src/mtrack/curation.py — the two are compared by a test, because
    // this text shipped a falsehood in both copies for as long as it existed.
    // Precision and recall are not symmetric: a curator can add a missed comet
    // with new_track, but a verdict on every proposal does not show that every
    // visible comet was traced, so recall against curated truth is not an
    // unbiased error rate.
    note: complete
      ? 'Every track in this result carries a verdict, so PRECISION is an error ' +
        'rate over the whole movie. RECALL is not: curation starts from what ' +
        'the tracker proposed, and a comet the detector never found is in this ' +
        'reference only if a curator traced it as a new track. A verdict on ' +
        'every proposal does not show that every visible comet was traced, so ' +
        'recall here measures correctable error, not missed detections — see ' +
        'docs/CURATION.md §7. Synthetic validation remains the only unbiased recall.'
      : unreviewed + ' of ' + model.tracks.length + ' track(s) were never reviewed, ' +
        'so PRECISION is only meaningful inside fully_reviewed_frames (' +
        reviewedFrames + ' of ' + nFrames + ' frames) — elsewhere an unmatched ' +
        'prediction may simply be a comet nobody looked at. RECALL is not an ' +
        'unbiased error rate anywhere in this reference, reviewed or not, ' +
        'because a comet the detector never proposed is in it only if a ' +
        'curator traced it. See docs/CURATION.md §7.',
  };
  if (authorship) {
    // Same wording as `coverage()` in curation.py; a viewer test compares the
    // two blocks for the same log.
    const live = new Map(model.tracks.map((t) => [t.id, t]));
    const nRejected = [...assistantRejected].filter((id) => live.has(id)).length;
    const nProposed = authorship.assistant_proposed_track_ids
      .filter((id) => live.has(id)).length;
    const nChanged = authorship.assistant_changed_unreviewed_track_ids
      .filter((id) => live.has(id) && humanStatus(live.get(id)) === STATUS_UNREVIEWED).length;
    block.verdict_population = 'human_verdicts';
    block.n_rejected_by_assistant_unconfirmed = nRejected;
    block.n_assistant_proposed = nProposed;
    block.n_assistant_changed_unreviewed = nChanged;
    const pending = new Set([
      ...[...assistantRejected].filter((id) => live.has(id)),
      ...authorship.assistant_proposed_track_ids.filter((id) => live.has(id)),
      ...authorship.assistant_changed_unreviewed_track_ids
        .filter((id) => live.has(id) && humanStatus(live.get(id)) === STATUS_UNREVIEWED),
    ]);
    block.note += pending.size
      ? ' Counts are human verdicts: ' + nRejected + ' assistant rejection(s) and ' +
        nProposed + ' assistant verification proposal(s) without a person\'s ' +
        'confirmation count as unreviewed, as do ' + nChanged + ' track(s) an ' +
        'assistant changed and no person has verified since.'
      : ' Counts are human verdicts; no assistant decision on these tracks ' +
        'awaits a person.';
  }
  return block;
}

/**
 * `mtrack.groundtruth.v1` from the verified tracks only.
 *
 * Verified is the whole point: "not yet reviewed" is not evidence of anything,
 * and a ground-truth set that quietly includes unreviewed tracks would score a
 * tracker against its own untouched output. Only what a human affirmed goes in.
 *
 * Positions are written as the curated observable comet position, which is the
 * `as_recorded` convention `mtrack.validate.score` scores against by default.
 * The `peak_*`/`centroid_*`/`tip_*` columns the simulator emits are deliberately
 * absent: a human clicking a comet head has not measured a plus end, and
 * copying the same number into `tip_*` would manufacture a claim about a
 * quantity no diffraction-limited measurement can reach. Detection-table
 * intensity and SNR are absent too: that optional table is not covered by
 * result_id, so verified ground truth must not represent its photometry as
 * curator-affirmed.
 */
export function groundTruthDoc(model, curationDoc) {
  if (
    model.identityVerified === false ||
    (model.calib && model.calib.frameStride > 1)
  ) {
    throw new Error('Ground-truth export requires a verified, unstrided source timeline.');
  }
  const operations = curationDoc && Array.isArray(curationDoc.operations)
    ? curationDoc.operations
    : [];
  if (model.tracks.some((track) => track.edited) && operations.length === 0) {
    throw new Error(
      'Ground-truth export requires the curation log that explains edited geometry.'
    );
  }
  const displayDerived = operations.some((op) =>
    op && PLACING_OPS.has(op.op) &&
    op.point_source !== 'manual_snapped_to_source_pixels'
  );
  if (displayDerived) {
    throw new Error(
      'Source-resolution ground-truth export is unavailable because a point was ' +
      'added or moved, or a track was created, from display pixels. Save the ' +
      'curation log for audit, or relocalise from lossless full-resolution ' +
      'source-intensity patches.'
    );
  }
  const src = model.source || {};
  // Verified means verified by a person: replay never sets it from an
  // assistant's verify_track, and an assistant's edit returns a track to
  // unreviewed until a person verifies it again. So proposals and tracks an
  // assistant changed stay out below, and this block lists them.
  const authorship = authorshipBlock(curationDoc, model.tracks);
  const tracks = [];
  const sorted = model.tracks.slice().sort((a, b) => a.id - b.id);
  for (const t of sorted) {
    if (t.status !== STATUS_VERIFIED) continue;
    const points = [];
    for (let i = 0; i < t.n; i++) {
      const pt = { frame: t.frames[i], y_px: round4(t.ys[i]), x_px: round4(t.xs[i]) };
      // Written only when true. A verified track may contain points the linker
      // interpolated rather than detected; the human affirmed the trajectory,
      // not the measurement, and a reader scoring localisation against this
      // file deserves to know which is which.
      if (t.gaps[i]) pt.gap = true;
      points.push(pt);
    }
    const segments = t.segments.map((s) => ({
      kind: s.kind,
      start_frame: s.startFrame,
      end_frame: s.endFrame,
      speed_um_min: model.calib.physical && isNum(s.speedUmMin)
        ? Number(s.speedUmMin.toFixed(6))
        : null,
    }));
    tracks.push({ id: t.id, points, segments });
  }
  return {
    schema: GROUNDTRUTH_SCHEMA,
    source: {
      filename: src.filename === undefined ? null : src.filename,
      // Shared curation/ground-truth artifacts use filename + source digest;
      // never copy a legacy workstation path into a new portable document.
      path: null,
      sha256: src.sha256 === undefined ? null : src.sha256,
      n_frames: model.nFrames,
      height_px: model.height,
      width_px: model.width,
      dtype: src.dtype || 'float32',
      channel: src.channel === undefined ? 0 : src.channel,
      z_reduction: model.sourceInterpretation
        ? model.sourceInterpretation.zReduction
        : null,
      axes_override: model.sourceInterpretation
        ? model.sourceInterpretation.axesOverride
        : null,
      raw_axes: model.sourceInterpretation
        ? model.sourceInterpretation.rawAxes
        : null,
      effective_axes: model.sourceInterpretation
        ? model.sourceInterpretation.effectiveAxes
        : null,
      axis_interpretation_source: model.sourceInterpretation
        ? model.sourceInterpretation.axisInterpretationSource
        : null,
      // The result's own numbers, as `to_groundtruth` in curation.py writes
      // them: `docs/CONTRACT.md` §4 gives this block the shape of
      // result.source, and both readers refuse a null. An assumed axis stays
      // marked by `calibration_source` and, when the result records them, by
      // the per-axis sources below.
      pixel_size_um: src.pixel_size_um,
      frame_interval_s: src.frame_interval_s,
      calibration_source: model.calib.physical ? model.calib.source : 'assumed',
      ...axisSources(src),
    },
    // Not simulated: there is no seed behind a human's judgement. Null says so
    // rather than implying a reproducible generator.
    seed: null,
    gt_position: 'as_recorded',
    coverage: coverageBlock(model, authorship),
    // Store attribution under provenance.curation, the shape Python reads
    // from both its own output and viewer exports.
    provenance: {
      kind: 'manual_curation',
      curation: curationDoc ? Object.assign({
        schema: curationDoc.schema || CURATION_SCHEMA,
        curator: curationDoc.curator,
        created_at: curationDoc.created_at,
        n_operations: curationDoc.operations.length,
        source_result: curationDoc.source_result,
      // Python's shape, present only when an assistant took part, so
      // scripts/benchmark_curated.py can refuse decisions no person confirmed.
      }, authorship ? { authorship } : {}) : null,
    },
    tracks,
  };
}

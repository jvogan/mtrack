import { assertSafeJsonValue } from './document.js';
import { parseJsonText } from './json-text.js';
import { MTRACK_LIMITS } from './limits.js';

const CURATION_SCHEMA = 'mtrack.curation.v1';
const GROUNDTRUTH_SCHEMA = 'mtrack.groundtruth.v1';
const CURATION_OPS = new Set([
  'reject_track',
  'restore_track',
  'verify_track',
  'unverify_track',
  'split_track',
  'merge_tracks',
  'delete_point',
  'add_point',
  'move_point',
  'new_track',
]);
const TRACK_STATUSES = new Set(['unreviewed', 'verified', 'rejected']);
const POINT_SOURCES = new Set([
  'detected',
  'linker_interpolation',
  'manual_raw',
  'manual_snapped_to_source_pixels',
  'manual_snapped_to_display_pixels',
]);
const SEGMENT_KINDS = new Set(['growth', 'pause', 'shrink']);
const GROUNDTRUTH_POSITIONS = new Set(['peak', 'centroid', 'tip', 'as_recorded']);
const CALIBRATION_SOURCES = new Set(['metadata', 'user', 'assumed']);
const Z_REDUCTIONS = new Set(['max', 'mean', 'middle']);

function object(value: unknown, path: string): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${path} must be a JSON object.`);
  }
  return value as Record<string, unknown>;
}

function array(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) throw new Error(`${path} must be an array.`);
  return value;
}

function string(value: unknown, path: string, nullable = false): string | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'string' || value.length === 0) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a non-empty string.`);
  }
  return value;
}

function boolean(value: unknown, path: string): boolean {
  if (typeof value !== 'boolean') throw new Error(`${path} must be a boolean.`);
  return value;
}

function finite(value: unknown, path: string, nullable = false, positive = false): number | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a finite number.`);
  }
  if (positive && value <= 0) throw new Error(`${path} must be greater than zero.`);
  return value;
}

function integer(value: unknown, path: string, nullable = false, minimum?: number): number | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'number' || !Number.isSafeInteger(value)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a safe whole number.`);
  }
  if (minimum !== undefined && value < minimum) throw new Error(`${path} must be at least ${minimum}.`);
  return value;
}

function optionalString(record: Record<string, unknown>, key: string, path: string, nullable = false): void {
  if (record[key] !== undefined) string(record[key], `${path}.${key}`, nullable);
}

function optionalFinite(record: Record<string, unknown>, key: string, path: string, nullable = false): void {
  if (record[key] !== undefined) finite(record[key], `${path}.${key}`, nullable);
}

function optionalInteger(record: Record<string, unknown>, key: string, path: string, nullable = false): void {
  if (record[key] !== undefined) integer(record[key], `${path}.${key}`, nullable);
}

function optionalZReduction(record: Record<string, unknown>, key: string, path: string): void {
  const value = record[key];
  if (value === undefined || value === null) return;
  if (typeof value === 'number') {
    integer(value, `${path}.${key}`, false, 0);
    return;
  }
  if (typeof value !== 'string' || !Z_REDUCTIONS.has(value)) {
    throw new Error(
      `${path}.${key} must be null, "max", "mean", "middle", or a nonnegative whole number.`,
    );
  }
}

function optionalAxesOverride(record: Record<string, unknown>, key: string, path: string): void {
  const value = record[key];
  if (value === undefined || value === null) return;
  const yCount = typeof value === 'string'
    ? [...value].filter(axis => axis === 'Y').length
    : 0;
  const xCount = typeof value === 'string'
    ? [...value].filter(axis => axis === 'X').length
    : 0;
  const repeated = typeof value === 'string' && [...new Set(value)].some(
    axis => axis !== 'Q' && value.indexOf(axis) !== value.lastIndexOf(axis),
  );
  if (
    typeof value !== 'string' ||
    value.length > 64 ||
    !/^[A-Z]+$/u.test(value) ||
    yCount !== 1 ||
    xCount !== 1 ||
    repeated
  ) {
    throw new Error(
      `${path}.${key} must be null or at most 64 uppercase ASCII axis letters containing exactly one Y and one X; only Q may repeat.`,
    );
  }
}

function validateSha(value: unknown, path: string, nullable = true): void {
  const digest = string(value, path, nullable);
  if (digest !== null && !/^[0-9a-f]{64}$/u.test(digest)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}64 lowercase hexadecimal characters.`);
  }
}

function validateResultId(value: unknown, path: string, nullable = true): void {
  const resultId = string(value, path, nullable);
  if (resultId !== null && !/^sha256:[0-9a-f]{64}$/u.test(resultId)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}"sha256:" followed by 64 lowercase hexadecimal characters.`);
  }
}

function parseDocument(text: string, kind: string): Record<string, unknown> {
  // Strict: a repeated key would be written to disk and read differently by
  // the person and the software later, so it is refused at save time.
  const parsed = parseJsonText(text, { label: kind }, { maxBytes: MTRACK_LIMITS.maxSaveBytes });
  assertSafeJsonValue(parsed, kind);
  return object(parsed, kind);
}

const AUTHOR_KINDS = new Set(['human', 'assistant']);
const SELECTION_KEYS = new Set(['batch', 'criterion', 'parameters', 'observed']);
const MAX_SELECTION_TEXT_CHARS = 200;
const MAX_SELECTION_LIST_ITEMS = 10_000;

/** A JSON scalar, as `mtrack.curation._selection_value_ok` accepts one. */
/** Characters as Python's len() and the viewer count them: code points, not UTF-16 units. */
function characters(text: string): number {
  return [...text].length;
}

function selectionScalarOk(value: unknown): boolean {
  if (value === null || typeof value === 'boolean') return true;
  if (typeof value === 'string') return characters(value) <= MAX_SELECTION_TEXT_CHARS;
  if (typeof value === 'number') {
    return Number.isFinite(value) && (!Number.isInteger(value) || Number.isSafeInteger(value));
  }
  return false;
}

function selectionValueOk(value: unknown): boolean {
  if (Array.isArray(value)) {
    return value.length <= MAX_SELECTION_LIST_ITEMS && value.every(item => selectionScalarOk(item));
  }
  return selectionScalarOk(value);
}

/**
 * The optional `author` of one operation (docs/CURATION.md §4): exactly
 * `{kind, name}`, kind human or assistant, a non-empty name of at most 200
 * characters. Python refuses anything else on replay, so a save that accepted
 * it would write a log that cannot be applied.
 */
function validateOperationAuthor(value: unknown, path: string): void {
  const author = object(value, path);
  const keys = Object.keys(author).sort();
  if (keys.length !== 2 || keys[0] !== 'kind' || keys[1] !== 'name') {
    throw new Error(`${path} must hold exactly kind and name; it holds ${keys.length === 0 ? 'no keys' : keys.join(', ')}.`);
  }
  if (typeof author['kind'] !== 'string' || !AUTHOR_KINDS.has(author['kind'])) {
    throw new Error(`${path}.kind must be "human" or "assistant".`);
  }
  const name = string(author['name'], `${path}.name`) as string;
  if (name.trim().length === 0 || characters(name) > 200) {
    throw new Error(`${path}.name must be a non-empty string of at most 200 characters.`);
  }
}

/**
 * The optional `selection` record of an operation an assistant generated from
 * a stated criterion. Replay does not read it, but it is the audit trail, so
 * it must be the flat shape Python writes and checks.
 */
function validateOperationSelection(value: unknown, path: string): void {
  const selection = object(value, path);
  const unknown = Object.keys(selection).filter(key => !SELECTION_KEYS.has(key));
  if (unknown.length > 0) {
    throw new Error(`${path} has unknown key(s) ${unknown.join(', ')}; expected batch, criterion, parameters and optionally observed.`);
  }
  const batch = selection['batch'];
  if (typeof batch !== 'number' || !Number.isSafeInteger(batch) || batch < 1) {
    throw new Error(`${path}.batch must be a whole number >= 1.`);
  }
  const criterion = selection['criterion'];
  if (typeof criterion !== 'string' || criterion.trim().length === 0 || characters(criterion) > MAX_SELECTION_TEXT_CHARS) {
    throw new Error(`${path}.criterion must be a non-empty string of at most ${MAX_SELECTION_TEXT_CHARS} characters.`);
  }
  if (selection['parameters'] === undefined) throw new Error(`${path}.parameters is required.`);
  for (const key of ['parameters', 'observed'] as const) {
    if (selection[key] === undefined) continue;
    const block = object(selection[key], `${path}.${key}`);
    for (const [name, entry] of Object.entries(block)) {
      if (!selectionValueOk(entry)) {
        throw new Error(
          `${path}.${key}[${JSON.stringify(name)}] must be null, a boolean, a finite number, a string of at most ${MAX_SELECTION_TEXT_CHARS} characters, or a flat array of at most ${MAX_SELECTION_LIST_ITEMS} of those.`,
        );
      }
    }
  }
}

function validateCurationOperation(value: unknown, index: number): void {
  const path = `curation.operations[${index}]`;
  const operation = object(value, path);
  const kind = string(operation['op'], `${path}.op`) as string;
  if (!CURATION_OPS.has(kind)) {
    throw new Error(`${path}.op is unknown; expected one of ${[...CURATION_OPS].join(', ')}.`);
  }
  // new_track names the track it creates in new_track_id; every other
  // operation names the track it acts on in track_id (docs/CURATION.md §4).
  if (kind === 'new_track') {
    if (operation['track_id'] !== undefined) {
      throw new Error(`${path} is a new_track and must not carry track_id; it names its track in new_track_id.`);
    }
  } else {
    integer(operation['track_id'], `${path}.track_id`);
  }
  string(operation['at'], `${path}.at`);

  const requiredIntegers: Record<string, readonly string[]> = {
    split_track: ['at_frame', 'new_track_id'],
    merge_tracks: ['from_track_id'],
    delete_point: ['frame'],
    add_point: ['frame'],
    move_point: ['frame'],
    new_track: ['new_track_id', 'frame'],
  };
  const requiredCoordinates: Record<string, readonly string[]> = {
    add_point: ['y_px', 'x_px'],
    move_point: ['y_px', 'x_px'],
    new_track: ['y_px', 'x_px'],
  };
  for (const key of requiredIntegers[kind] ?? []) integer(operation[key], `${path}.${key}`);
  for (const key of requiredCoordinates[kind] ?? []) finite(operation[key], `${path}.${key}`);

  for (const key of ['y_px', 'x_px', 'from_y_px', 'from_x_px', 'raw_y_px', 'raw_x_px', 'snap_distance_px', 'moved_px']) {
    optionalFinite(operation, key, path);
  }
  if (operation['snapped'] !== undefined) boolean(operation['snapped'], `${path}.snapped`);
  if (operation['point_source'] !== undefined) {
    const pointSource = string(operation['point_source'], `${path}.point_source`) as string;
    if (!POINT_SOURCES.has(pointSource)) {
      throw new Error(
        `${path}.point_source is unknown; expected one of ${[...POINT_SOURCES].join(', ')}.`,
      );
    }
  }
  // Both keys are optional; any other unknown key still passes, as before.
  if (operation['author'] !== undefined) validateOperationAuthor(operation['author'], `${path}.author`);
  if (operation['selection'] !== undefined) {
    validateOperationSelection(operation['selection'], `${path}.selection`);
  }
}

export function validateCurationJson(text: string): Record<string, unknown> {
  const document = parseDocument(text, 'curation');
  if (document['schema'] !== CURATION_SCHEMA) {
    throw new Error(
      `curation must declare schema ${JSON.stringify(CURATION_SCHEMA)} exactly; received ${JSON.stringify(document['schema'])}. Refusing to guess at an unknown version.`,
    );
  }
  string(document['mtrack_version'], 'curation.mtrack_version', true);
  string(document['created_at'], 'curation.created_at');
  string(document['curator'], 'curation.curator', true);
  const source = object(document['source_result'], 'curation.source_result');
  string(source['filename'], 'curation.source_result.filename', true);
  validateSha(source['sha256'], 'curation.source_result.sha256');
  validateResultId(source['result_id'], 'curation.source_result.result_id');
  string(source['generated_at'], 'curation.source_result.generated_at', true);
  integer(source['n_tracks'], 'curation.source_result.n_tracks', false, 0);

  array(document['operations'], 'curation.operations')
    .forEach((operation, index) => validateCurationOperation(operation, index));
  const statuses = object(document['track_status'], 'curation.track_status');
  for (const [trackId, status] of Object.entries(statuses)) {
    const numericTrackId = /^-?\d+$/u.test(trackId) ? Number(trackId) : Number.NaN;
    if (!Number.isSafeInteger(numericTrackId)) {
      throw new Error(`curation.track_status key ${JSON.stringify(trackId)} does not name a safe whole-number track id.`);
    }
    if (typeof status !== 'string' || !TRACK_STATUSES.has(status)) {
      throw new Error(`curation.track_status[${JSON.stringify(trackId)}] is not a known track status.`);
    }
  }
  const summary = object(document['summary'], 'curation.summary');
  for (const [key, value] of Object.entries(summary)) {
    // The viewer has always written source_resolution_groundtruth_eligible as
    // a boolean (docs/CURATION.md §4); refusing it refused every viewer save.
    if (value !== null && typeof value !== 'boolean' && (typeof value !== 'number' || !Number.isFinite(value))) {
      throw new Error(`curation.summary.${key} must be null, a boolean or a finite number.`);
    }
  }
  return document;
}

type GroundTruthBounds = {
  nFrames: number;
  heightPx: number;
  widthPx: number;
};

function validateGroundTruthSource(value: unknown): GroundTruthBounds {
  const path = 'groundtruth.source';
  const source = object(value, path);
  string(source['filename'], `${path}.filename`, true);
  string(source['path'], `${path}.path`, true);
  validateSha(source['sha256'], `${path}.sha256`);
  const nFrames = integer(source['n_frames'], `${path}.n_frames`, false, 1) as number;
  const heightPx = integer(source['height_px'], `${path}.height_px`, false, 1) as number;
  const widthPx = integer(source['width_px'], `${path}.width_px`, false, 1) as number;
  string(source['dtype'], `${path}.dtype`);
  const channel = integer(
    source['channel'],
    `${path}.channel`,
    false,
    0,
  ) as number;
  optionalZReduction(source, 'z_reduction', path);
  optionalAxesOverride(source, 'axes_override', path);
  const zReduction = source['z_reduction'];
  const axesOverride = source['axes_override'];
  if (typeof axesOverride === 'string') {
    if (channel !== 0 && !axesOverride.includes('C')) {
      throw new Error(`${path}.channel must be 0 when axes_override has no C axis.`);
    }
    if (
      zReduction !== undefined &&
      zReduction !== null &&
      zReduction !== 'max' &&
      !axesOverride.includes('Z')
    ) {
      throw new Error(
        `${path}.z_reduction must be null or "max" when axes_override has no Z axis.`,
      );
    }
  }
  const pixelSize = finite(source['pixel_size_um'], `${path}.pixel_size_um`, false, true);
  const frameInterval = finite(source['frame_interval_s'], `${path}.frame_interval_s`, false, true);
  const aggregate = string(source['calibration_source'], `${path}.calibration_source`) as string;
  if (!CALIBRATION_SOURCES.has(aggregate)) {
    throw new Error(`${path}.calibration_source must be "metadata", "user", or "assumed".`);
  }
  const axisSource = (
    key: 'pixel_size_calibration_source' | 'frame_interval_calibration_source',
  ): string | null => {
    const value = source[key];
    if (value === undefined || value === null) return null;
    const status = string(value, `${path}.${key}`) as string;
    if (!CALIBRATION_SOURCES.has(status)) {
      throw new Error(`${path}.${key} must be "metadata", "user", "assumed", or null.`);
    }
    return status;
  };
  const pixelSource = axisSource('pixel_size_calibration_source');
  const timeSource = axisSource('frame_interval_calibration_source');
  if (pixelSource !== null && timeSource !== null) {
    const expected = pixelSource === 'assumed' || timeSource === 'assumed'
      ? 'assumed'
      : pixelSource === 'user' || timeSource === 'user'
        ? 'user'
        : 'metadata';
    if (aggregate !== expected) {
      throw new Error(
        `${path}.calibration_source contradicts the per-axis calibration sources; expected "${expected}".`,
      );
    }
  } else if (aggregate === 'metadata') {
    const explicit = pixelSource ?? timeSource;
    if (explicit !== null && explicit !== 'metadata') {
      throw new Error(`${path}.calibration_source contradicts the recorded per-axis calibration source.`);
    }
  } else if (
    aggregate === 'user'
    && (pixelSource === 'assumed' || timeSource === 'assumed')
  ) {
    throw new Error(`${path}.calibration_source contradicts an assumed per-axis calibration source.`);
  }
  if (pixelSource !== null && pixelSource !== 'assumed' && pixelSize === null) {
    throw new Error(`${path}.pixel_size_um cannot be null when its calibration source is ${pixelSource}.`);
  }
  if (timeSource !== null && timeSource !== 'assumed' && frameInterval === null) {
    throw new Error(`${path}.frame_interval_s cannot be null when its calibration source is ${timeSource}.`);
  }
  return { nFrames, heightPx, widthPx };
}

function validateGroundTruthSegment(
  value: unknown,
  path: string,
  bounds: GroundTruthBounds,
): void {
  const segment = object(value, path);
  const kind = string(segment['kind'], `${path}.kind`) as string;
  if (!SEGMENT_KINDS.has(kind)) throw new Error(`${path}.kind is not growth, pause, or shrink.`);
  const start = integer(segment['start_frame'], `${path}.start_frame`, false, 0) as number;
  const end = integer(segment['end_frame'], `${path}.end_frame`, false, 0) as number;
  if (end < start || end >= bounds.nFrames) {
    throw new Error(`${path} frame bounds must satisfy 0 <= start_frame <= end_frame < source.n_frames.`);
  }
  finite(segment['speed_um_min'], `${path}.speed_um_min`, true);
  for (const key of ['duration_s', 'length_um', 'r2', 'start_length_um', 'end_length_um']) {
    optionalFinite(segment, key, path, true);
  }
  for (const key of ['episode_index', 'comet_track_id']) optionalInteger(segment, key, path);
  optionalString(segment, 'end_cause', path);
}

function validateGroundTruthTrack(
  value: unknown,
  index: number,
  bounds: GroundTruthBounds,
  prefix = 'groundtruth.tracks',
): number {
  const path = `${prefix}[${index}]`;
  const track = object(value, path);
  const id = integer(track['id'], `${path}.id`, false, 0) as number;
  if (track['mt_id'] !== undefined) integer(track['mt_id'], `${path}.mt_id`, false, 0);
  let previousFrame = -1;
  array(track['points'], `${path}.points`).forEach((pointValue, pointIndex) => {
    const pointPath = `${path}.points[${pointIndex}]`;
    const point = object(pointValue, pointPath);
    const frame = integer(point['frame'], `${pointPath}.frame`, false, 0) as number;
    if (frame >= bounds.nFrames) {
      throw new Error(`${pointPath}.frame must be below source.n_frames (${bounds.nFrames}).`);
    }
    if (frame <= previousFrame) {
      throw new Error(`${path}.points must be ordered by strictly increasing frame.`);
    }
    previousFrame = frame;
    const y = finite(point['y_px'], `${pointPath}.y_px`) as number;
    const x = finite(point['x_px'], `${pointPath}.x_px`) as number;
    if (y < 0 || y >= bounds.heightPx) {
      throw new Error(`${pointPath}.y_px must be within the source image.`);
    }
    if (x < 0 || x >= bounds.widthPx) {
      throw new Error(`${pointPath}.x_px must be within the source image.`);
    }
    if (point['gap'] !== undefined) boolean(point['gap'], `${pointPath}.gap`);
    for (const key of [
      'peak_y_px',
      'peak_x_px',
      'centroid_y_px',
      'centroid_x_px',
      'tip_y_px',
      'tip_x_px',
      'length_um',
      'speed_um_min',
    ]) {
      optionalFinite(point, key, pointPath);
    }
  });
  array(track['segments'], `${path}.segments`)
    .forEach((segment, segmentIndex) => validateGroundTruthSegment(
      segment,
      `${path}.segments[${segmentIndex}]`,
      bounds,
    ));
  return id;
}

function validateCoverage(value: unknown, bounds: GroundTruthBounds): void {
  if (value === null) return;
  const coverage = object(value, 'groundtruth.coverage');
  boolean(coverage['complete'], 'groundtruth.coverage.complete');
  for (const key of ['n_tracks_curated', 'n_verified', 'n_rejected', 'n_unreviewed']) {
    if (coverage[key] !== undefined) integer(coverage[key], `groundtruth.coverage.${key}`, false, 0);
  }
  const movieRange = coverage['movie_frame_range'];
  if (movieRange !== undefined && movieRange !== null) {
    const pair = array(movieRange, 'groundtruth.coverage.movie_frame_range');
    if (pair.length !== 2) {
      throw new Error('groundtruth.coverage.movie_frame_range must contain two frame indices.');
    }
    const start = integer(pair[0], 'groundtruth.coverage.movie_frame_range[0]', false, 0);
    const end = integer(pair[1], 'groundtruth.coverage.movie_frame_range[1]', false, 0);
    if (start !== 0 || end !== bounds.nFrames - 1) {
      throw new Error('groundtruth.coverage.movie_frame_range must cover the source movie exactly.');
    }
  }

  const ranges = array(
    coverage['fully_reviewed_frames'],
    'groundtruth.coverage.fully_reviewed_frames',
  );
  let previousEnd = -1;
  let coveredFrames = 0;
  ranges.forEach((range, index) => {
    const pair = array(range, `groundtruth.coverage.fully_reviewed_frames[${index}]`);
    if (pair.length !== 2) {
      throw new Error(`groundtruth.coverage.fully_reviewed_frames[${index}] must contain two frame indices.`);
    }
    const start = integer(
      pair[0],
      `groundtruth.coverage.fully_reviewed_frames[${index}][0]`,
      false,
      0,
    ) as number;
    const end = integer(
      pair[1],
      `groundtruth.coverage.fully_reviewed_frames[${index}][1]`,
      false,
      0,
    ) as number;
    if (end < start || end >= bounds.nFrames) {
      throw new Error(`groundtruth.coverage.fully_reviewed_frames[${index}] is outside the source movie.`);
    }
    if (start <= previousEnd) {
      throw new Error('groundtruth.coverage.fully_reviewed_frames must be ordered and disjoint.');
    }
    previousEnd = end;
    coveredFrames += end - start + 1;
  });
  const declaredCount = integer(
    coverage['fully_reviewed_frame_count'],
    'groundtruth.coverage.fully_reviewed_frame_count',
    false,
    0,
  );
  if (declaredCount !== coveredFrames) {
    throw new Error(
      'groundtruth.coverage.fully_reviewed_frame_count must equal the number of frames in fully_reviewed_frames.',
    );
  }
}

export function validateGroundTruthJson(text: string): Record<string, unknown> {
  const document = parseDocument(text, 'groundtruth');
  if (document['schema'] !== GROUNDTRUTH_SCHEMA) {
    throw new Error(
      `groundtruth must declare schema ${JSON.stringify(GROUNDTRUTH_SCHEMA)} exactly; received ${JSON.stringify(document['schema'])}. Refusing to guess at an unknown version.`,
    );
  }
  const bounds = validateGroundTruthSource(document['source']);
  integer(document['seed'], 'groundtruth.seed', true);
  if (document['gt_position'] !== undefined) {
    const position = string(document['gt_position'], 'groundtruth.gt_position') as string;
    if (!GROUNDTRUTH_POSITIONS.has(position)) {
      throw new Error('groundtruth.gt_position must be "peak", "centroid", "tip", or "as_recorded".');
    }
  }
  const trackIds = array(document['tracks'], 'groundtruth.tracks')
    .map((track, index) => validateGroundTruthTrack(track, index, bounds));
  if (new Set(trackIds).size !== trackIds.length) {
    throw new Error('groundtruth.tracks contains duplicate ids.');
  }
  if (document['microtubules'] !== undefined) {
    const microtubuleIds = array(document['microtubules'], 'groundtruth.microtubules').map((value, index) => {
      const path = `groundtruth.microtubules[${index}]`;
      const microtubule = object(value, path);
      const id = integer(microtubule['id'], `${path}.id`, false, 0) as number;
      array(microtubule['segments'], `${path}.segments`)
        .forEach((segment, segmentIndex) => validateGroundTruthSegment(
          segment,
          `${path}.segments[${segmentIndex}]`,
          bounds,
        ));
      return id;
    });
    if (new Set(microtubuleIds).size !== microtubuleIds.length) {
      throw new Error('groundtruth.microtubules contains duplicate ids.');
    }
  }
  if (document['params'] !== undefined) object(document['params'], 'groundtruth.params');
  if (document['provenance'] !== undefined && document['provenance'] !== null) {
    object(document['provenance'], 'groundtruth.provenance');
  }
  if (document['coverage'] !== undefined) validateCoverage(document['coverage'], bounds);
  return document;
}

/**
 * Reading `mtrack.result.v1` / `mtrack.viewer.v1` off disk, safely, and
 * projecting them down to something small enough to hand a language model.
 *
 * Two rules govern this file:
 *
 * 1. Nothing is read until its size is known and accepted. The path is stat-ed
 *    first, so a 4 GB file produces an actionable error instead of an OOM.
 * 2. The projection is allowlist-only. Scalars are copied, objects one level
 *    deep are flattened, and everything else — arrays of points, base64 sprite
 *    sheets, unknown nested structures — is dropped. A schema change upstream
 *    can therefore never widen what reaches a model's context.
 */

import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, readdirSync, realpathSync, statSync } from 'node:fs';
import { basename, dirname, isAbsolute } from 'node:path';

import {
  MTRACK_BUNDLE_SCHEMA,
  MTRACK_RESULT_SCHEMA,
  EXTERNAL_DETECTOR_NAME_PATTERN,
  mtrackAnalysisInputsSchema,
  mtrackDocumentSchema,
  mtrackExecutionReceiptSchema,
  mtrackMeasurementContractSchema,
  mtrackPathSpeedReportSchema,
  mtrackTrustSchema,
  type MtrackDocumentSummary,
  type MtrackFlag,
  type MtrackTrust,
  type MtrackTrustStatus,
} from './contracts.js';
import { flagOpening, flagOpeningsSentence } from './flag-opening.js';
import { decodeJsonBytes, describeSchemaValue, parseJsonText, type JsonTextOrigin } from './json-text.js';
import { MTRACK_LIMITS, describeBytes, describeOverLimit } from './limits.js';
import { isUtcIso8601Timestamp } from './timestamp.js';

const UNSAFE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export type ParsedMtrackDocument = {
  /** The parsed JSON, unmodified. */
  readonly raw: Record<string, unknown>;
  /** `mtrack.result.v1` or `mtrack.viewer.v1`, as declared by the file. */
  readonly schema: typeof MTRACK_RESULT_SCHEMA | typeof MTRACK_BUNDLE_SCHEMA;
  /** The `mtrack.result.v1` object — the file itself, or `bundle.result`. */
  readonly result: Record<string, unknown>;
  /** The `movie` object of a viewer bundle, when present. */
  readonly movie: Record<string, unknown> | null;
  /** Content identity recomputed with the Python writer's canonicalisation. */
  readonly computedResultId: string;
  /**
   * The literal each number was written with, keyed by parent object and key.
   *
   * JSON.parse collapses `1.0` to the same double as `1`, and re-serializing
   * with `JSON.stringify` then emits `1`. That is a different scientific
   * content identity, because the identity is defined over Python's `repr`
   * spelling of each number. Anything that re-emits a document has to consult
   * this or it silently rewrites the content it claims to be forwarding.
   */
  readonly numberSources: NumberSources;
  readonly path: string;
  readonly bytes: number;
  readonly sha256: string;
};

export type NumberSources = WeakMap<object, Map<string, string>>;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function unicodeEscape(character: string): string {
  return character.split('').map(unit => `\\u${unit.charCodeAt(0).toString(16).padStart(4, '0')}`).join('');
}

/** Keep a path, filename or comment on the same reply line even in plain text. */
export function escapeReplyControls(text: string): string {
  return text.replace(/[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/gu, character => (
    character.charCodeAt(0) < 0x20 ? JSON.stringify(character).slice(1, -1) : unicodeEscape(character)
  ));
}

/** Quote a value for an assistant to recover from a single line of text. */
export function inlineReplyValue(value: unknown): string {
  return escapeReplyControls(JSON.stringify(value));
}

export function replyPath(path: string): string {
  return /["\\\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/u.test(path) ? inlineReplyValue(path) : path;
}

/**
 * Resolve a caller-supplied path to a readable regular file.
 *
 * Absolute paths only: this process is sandboxed and its working directory is
 * not something the caller can reason about, so a relative path would be a
 * guess dressed up as an argument.
 */
export function resolveExistingFile(rawPath: string, label: string): { path: string; bytes: number } {
  const trimmed = rawPath.trim();
  if (!trimmed) throw new Error(`${label} must not be empty.`);
  if (trimmed.length > MTRACK_LIMITS.maxPathChars) {
    throw new Error(`${label} is longer than ${MTRACK_LIMITS.maxPathChars} characters.`);
  }
  if (trimmed.includes('\0')) throw new Error(`${label} must not contain a NUL byte.`);
  if (!isAbsolute(trimmed)) {
    throw new Error(
      `${label} must be an absolute path (the connector runs sandboxed and has no meaningful working directory). Received ${inlineReplyValue(trimmed)}.`,
    );
  }

  let stat;
  try {
    stat = lstatSync(trimmed);
  } catch {
    // A folder the connector can list holds no such file: no grant would help.
    let folderListed = false;
    try { readdirSync(dirname(trimmed)); folderListed = true; } catch { /* Not visible: the grants below may help. */ }
    if (folderListed) throw new Error(`No file ${replyPath(basename(trimmed))} in ${replyPath(dirname(trimmed))}.`);
    throw new Error(
      `${label} does not exist or is not readable: ${replyPath(trimmed)}. If the file exists, its folder needs two grants: add it to [sandbox] user_read_paths in ~/.claude-science/config.toml, and request a host-folder mount for the same folder in Claude Science with request_host_access (mode "rw"). Then fully quit and reopen Claude Science.`,
    );
  }

  let path = trimmed;
  if (stat.isSymbolicLink()) {
    try {
      path = realpathSync(trimmed);
      stat = statSync(path);
    } catch {
      throw new Error(`${label} is a symbolic link whose target is not readable: ${replyPath(trimmed)}.`);
    }
  }
  if (!stat.isFile()) throw new Error(`${label} must be a regular file, not a directory or device: ${replyPath(path)}.`);
  return { path, bytes: stat.size };
}

/**
 * Walk parsed JSON to enforce structural bounds and reject prototype-polluting
 * keys and non-finite numbers before any of it is touched again.
 */
export function assertSafeJsonValue(
  value: unknown,
  path: string,
  budget: { nodes: number } = { nodes: 0 },
  depth = 0,
): void {
  budget.nodes += 1;
  if (budget.nodes > MTRACK_LIMITS.maxJsonNodes) {
    throw new Error(
      `Document contains more than ${MTRACK_LIMITS.maxJsonNodes.toLocaleString()} JSON values. Write the result without the optional "detections" array (omit_detections: true), subsample frames when writing the viewer bundle, or raise MTRACK_MAX_JSON_VALUES in the connector's environment.`,
    );
  }
  if (depth > MTRACK_LIMITS.maxJsonDepth) {
    throw new Error(`${path} exceeds ${MTRACK_LIMITS.maxJsonDepth} levels of JSON nesting.`);
  }
  if (value === null || typeof value === 'boolean') return;
  if (typeof value === 'string') {
    // Python's UTF-8 writer cannot encode an unpaired UTF-16 surrogate. Reject
    // it here instead of computing an identity over Node's replacement byte.
    if (/[\uD800-\uDFFF]/u.test(value)) {
      for (let index = 0; index < value.length; index += 1) {
        const code = value.charCodeAt(index);
        if (code < 0xd800 || code > 0xdfff) continue;
        if (code <= 0xdbff) {
          const next = value.charCodeAt(index + 1);
          if (next >= 0xdc00 && next <= 0xdfff) {
            index += 1;
            continue;
          }
        }
        throw new Error(`${path} contains an unpaired Unicode surrogate.`);
      }
    }
    return;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) {
      throw new Error(`${path} is NaN or Infinity, which is not valid JSON. Write null instead.`);
    }
    return;
  }
  if (Array.isArray(value)) {
    for (let index = 0; index < value.length; index += 1) {
      assertSafeJsonValue(value[index], `${path}[${index}]`, budget, depth + 1);
    }
    return;
  }
  if (!isPlainObject(value)) throw new Error(`${path} must be a plain JSON value.`);
  for (const [key, entry] of Object.entries(value)) {
    if (UNSAFE_KEYS.has(key)) throw new Error(`${path}.${key} is not an allowed object key.`);
    assertSafeJsonValue(entry, `${path}.${key}`, budget, depth + 1);
  }
}

function requiredObject(value: unknown, path: string): Record<string, unknown> {
  if (!isPlainObject(value)) throw new Error(`${path} must be a JSON object.`);
  return value;
}

function requiredArray(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) throw new Error(`${path} must be an array.`);
  return value;
}

function requiredString(value: unknown, path: string, { nullable = false } = {}): string | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'string' || value.length === 0) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a non-empty string.`);
  }
  return value;
}

function requiredBoolean(value: unknown, path: string): boolean {
  if (typeof value !== 'boolean') throw new Error(`${path} must be a boolean.`);
  return value;
}

function requiredFinite(
  value: unknown,
  path: string,
  { nullable = false, positive = false, minimum }: { nullable?: boolean; positive?: boolean; minimum?: number } = {},
): number | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a finite number.`);
  }
  if (positive && value <= 0) throw new Error(`${path} must be greater than zero.`);
  if (minimum !== undefined && value < minimum) throw new Error(`${path} must be at least ${minimum}.`);
  return value;
}

function requiredInteger(
  value: unknown,
  path: string,
  { nullable = false, minimum }: { nullable?: boolean; minimum?: number } = {},
): number | null {
  if (nullable && value === null) return null;
  if (typeof value !== 'number' || !Number.isSafeInteger(value)) {
    throw new Error(`${path} must be ${nullable ? 'null or ' : ''}a safe whole number.`);
  }
  if (minimum !== undefined && value < minimum) throw new Error(`${path} must be at least ${minimum}.`);
  return value;
}

const CALIBRATION_SOURCES = ['metadata', 'user', 'assumed'] as const;
type CalibrationSource = typeof CALIBRATION_SOURCES[number];
const AXIS_INTERPRETATION_SOURCES = ['metadata', 'user', 'inferred'] as const;
type AxisInterpretationSource = typeof AXIS_INTERPRETATION_SOURCES[number];

function optionalCalibrationSource(value: unknown, path: string): CalibrationSource | null {
  if (value === undefined || value === null) return null;
  const status = requiredString(value, path);
  if (!CALIBRATION_SOURCES.includes(status as CalibrationSource)) {
    throw new Error(`${path} must be "metadata", "user", "assumed", or null.`);
  }
  return status as CalibrationSource;
}

function optionalAxisInterpretationSource(
  value: unknown,
  path: string,
): AxisInterpretationSource | null {
  if (value === undefined || value === null) return null;
  const status = requiredString(value, path);
  if (!AXIS_INTERPRETATION_SOURCES.includes(status as AxisInterpretationSource)) {
    throw new Error(`${path} must be "metadata", "user", "inferred", or null.`);
  }
  return status as AxisInterpretationSource;
}

type ZReduction = 'max' | 'mean' | 'middle' | number;

function optionalZReduction(value: unknown, path: string): ZReduction | null {
  if (value === undefined || value === null) return null;
  if (typeof value === 'number') {
    return requiredInteger(value, path, { minimum: 0 }) as number;
  }
  if (value === 'max' || value === 'mean' || value === 'middle') return value;
  throw new Error(
    `${path} must be null, "max", "mean", "middle", or a nonnegative whole number.`,
  );
}

function optionalAxesOverride(value: unknown, path: string): string | null {
  if (value === undefined || value === null) return null;
  const axes = requiredString(value, path) as string;
  const yCount = [...axes].filter(axis => axis === 'Y').length;
  const xCount = [...axes].filter(axis => axis === 'X').length;
  const repeated = [...new Set(axes)].some(
    axis => axis !== 'Q' && axes.indexOf(axis) !== axes.lastIndexOf(axis),
  );
  if (
    axes.length > 64 ||
    !/^[A-Z]+$/u.test(axes) ||
    yCount !== 1 ||
    xCount !== 1 ||
    repeated
  ) {
    throw new Error(
      `${path} must be null or at most 64 uppercase ASCII axis letters containing exactly one Y and one X; only Q may repeat.`,
    );
  }
  return axes;
}

function expectedAggregateCalibrationSource(
  pixel: CalibrationSource,
  time: CalibrationSource,
): CalibrationSource {
  if (pixel === 'assumed' || time === 'assumed') return 'assumed';
  if (pixel === 'user' || time === 'user') return 'user';
  return 'metadata';
}

function validateSource(value: unknown, path: string): Record<string, unknown> {
  const source = requiredObject(value, path);
  requiredString(source['filename'], `${path}.filename`, { nullable: true });
  requiredString(source['path'], `${path}.path`, { nullable: true });
  const sha = requiredString(source['sha256'], `${path}.sha256`, { nullable: true });
  if (sha !== null && !/^[0-9a-f]{64}$/u.test(sha)) {
    throw new Error(`${path}.sha256 must be null or 64 lowercase hexadecimal characters.`);
  }
  requiredInteger(source['n_frames'], `${path}.n_frames`, { minimum: 1 });
  requiredInteger(source['height_px'], `${path}.height_px`, { minimum: 1 });
  requiredInteger(source['width_px'], `${path}.width_px`, { minimum: 1 });
  requiredString(source['dtype'], `${path}.dtype`);
  const channel = requiredInteger(
    source['channel'],
    `${path}.channel`,
    { minimum: 0 },
  ) as number;
  const zReduction = optionalZReduction(
    source['z_reduction'],
    `${path}.z_reduction`,
  );
  const axesOverride = optionalAxesOverride(
    source['axes_override'],
    `${path}.axes_override`,
  );
  optionalAxesOverride(source['raw_axes'], `${path}.raw_axes`);
  const effectiveAxes = optionalAxesOverride(
    source['effective_axes'],
    `${path}.effective_axes`,
  );
  const axisInterpretationSource = optionalAxisInterpretationSource(
    source['axis_interpretation_source'],
    `${path}.axis_interpretation_source`,
  );
  if (axisInterpretationSource !== null && effectiveAxes === null) {
    throw new Error(`${path}.axis_interpretation_source requires effective_axes.`);
  }
  if (axesOverride !== null) {
    if (effectiveAxes !== null && effectiveAxes !== axesOverride) {
      throw new Error(`${path}.effective_axes must equal axes_override when an override was used.`);
    }
    if (axisInterpretationSource !== null && axisInterpretationSource !== 'user') {
      throw new Error(`${path}.axis_interpretation_source must be "user" when axes_override was used.`);
    }
  }
  if (axesOverride !== null) {
    if (channel !== 0 && !axesOverride.includes('C')) {
      throw new Error(`${path}.channel must be 0 when axes_override has no C axis.`);
    }
    if (
      zReduction !== null &&
      zReduction !== 'max' &&
      !axesOverride.includes('Z')
    ) {
      throw new Error(
        `${path}.z_reduction must be null or "max" when axes_override has no Z axis.`,
      );
    }
  }
  requiredFinite(source['pixel_size_um'], `${path}.pixel_size_um`, { positive: true });
  requiredFinite(source['frame_interval_s'], `${path}.frame_interval_s`, { positive: true });
  const calibrationSource = requiredString(source['calibration_source'], `${path}.calibration_source`);
  if (!CALIBRATION_SOURCES.includes(calibrationSource as CalibrationSource)) {
    throw new Error(`${path}.calibration_source must be "metadata", "user", or "assumed".`);
  }
  const pixelSource = optionalCalibrationSource(
    source['pixel_size_calibration_source'],
    `${path}.pixel_size_calibration_source`,
  );
  const timeSource = optionalCalibrationSource(
    source['frame_interval_calibration_source'],
    `${path}.frame_interval_calibration_source`,
  );
  if (pixelSource !== null && timeSource !== null) {
    const expected = expectedAggregateCalibrationSource(pixelSource, timeSource);
    if (calibrationSource !== expected) {
      throw new Error(
        `${path}.calibration_source contradicts the per-axis calibration sources; expected "${expected}".`,
      );
    }
  } else if (calibrationSource === 'metadata') {
    const explicit = pixelSource ?? timeSource;
    if (explicit !== null && explicit !== 'metadata') {
      throw new Error(`${path}.calibration_source contradicts the recorded per-axis calibration source.`);
    }
  } else if (
    calibrationSource === 'user'
    && (pixelSource === 'assumed' || timeSource === 'assumed')
  ) {
    throw new Error(`${path}.calibration_source contradicts an assumed per-axis calibration source.`);
  }
  return source;
}

type SourceBounds = {
  readonly nFrames: number;
  readonly heightPx: number;
  readonly widthPx: number;
};

type ViewerAdaptation = {
  readonly frameStride: number;
  readonly sourceResultId: string;
  readonly sourceFrames: number;
  readonly encodedFrames: number;
};

function validateViewerAdaptation(value: unknown, path: string): ViewerAdaptation {
  const adaptation = requiredObject(value, path);
  const allowed = new Set([
    'frame_stride',
    'source_result_id',
    'n_source_frames',
    'n_encoded_frames',
  ]);
  const unexpected = Object.keys(adaptation).filter(key => !allowed.has(key));
  if (unexpected.length > 0) {
    throw new Error(`${path} contains unsupported field ${JSON.stringify(unexpected[0])}.`);
  }
  const frameStride = requiredInteger(
    adaptation['frame_stride'],
    `${path}.frame_stride`,
    { minimum: 2 },
  ) as number;
  const sourceResultId = requiredString(
    adaptation['source_result_id'],
    `${path}.source_result_id`,
  ) as string;
  if (!/^sha256:[0-9a-f]{64}$/u.test(sourceResultId)) {
    throw new Error(`${path}.source_result_id must be "sha256:" followed by 64 lowercase hexadecimal characters.`);
  }
  const sourceFrames = requiredInteger(
    adaptation['n_source_frames'],
    `${path}.n_source_frames`,
    { minimum: 1 },
  ) as number;
  const encodedFrames = requiredInteger(
    adaptation['n_encoded_frames'],
    `${path}.n_encoded_frames`,
    { minimum: 1 },
  ) as number;
  if (Math.ceil(sourceFrames / frameStride) !== encodedFrames) {
    throw new Error(`${path}.n_source_frames/frame_stride does not produce n_encoded_frames.`);
  }
  return { frameStride, sourceResultId, sourceFrames, encodedFrames };
}

/**
 * How far a comet tip may be displaced from the centroid it was derived from.
 *
 * A centroid is a measured position and cannot be off the image. A tip is not:
 * it is the centroid displaced along the comet axis to the half-maximum
 * crossing, so a comet growing towards an edge routinely places its tip just
 * outside the frame. Bounding tips as tightly as centroids rejected whole
 * documents over three detections a couple of pixels past x = 0 — a real
 * measurement, correctly reported.
 *
 * The quantity the producer actually bounds is the *displacement*, not the
 * distance from the frame edge. The detector samples its intensity profile out
 * to `max(6 * sigma_px * elongation, 20)` px either side of the centroid and
 * puts the tip at a crossing found inside that window
 * (`python/src/mtrack/detect.py:604-662`), so `hypot(tip - centroid)` cannot
 * exceed the reach: about 26 px for the default steerable parameters, and 64 px
 * covers over twice that. What it will not admit is a tip column written in
 * different units or a different frame of reference from the centroids, which
 * is what an unbounded tip coordinate lets through unnoticed.
 *
 * Measuring from the frame edge instead let exactly that through. On the 64 px
 * fixture a centroid at x = 10 with its tip at x = -64 sits 64 px outside the
 * picture and so passed the frame test, while being 74 px from the detection it
 * claims to belong to — past this bound, and past any reach the detector has.
 *
 * The realised reach is derivable from `sigma_px` and `elongation` on the record
 * itself, and would be a tighter bound, but it is not enforceable here: both
 * fields are nullable in this schema, and a tip legitimately extrapolated by a
 * different producer setting is not a document to reject. This is the cap the
 * connector states, so this is the cap it enforces.
 */
const MAX_TIP_DISPLACEMENT_PX = 64;

/**
 * How far outside the frame an extrapolated comet tip may fall.
 *
 * A separate allowance from the displacement cap above, and the one that fires
 * first, so a tip far off the picture is diagnosed as being off the picture.
 * Stated plainly: with both constants at 64 px and centroids already required
 * to be inside the image, this bound is subsumed by the displacement bound —
 * every tip within 64 px of an in-frame centroid is within 64 px of the frame.
 * It is kept because it does not depend on the displacement constant staying
 * where it is, and because the legitimate off-frame case is a claim about the
 * frame that deserves its own explicit allowance rather than an implication.
 *
 * Clamped to the image dimension so a small frame does not get a margin larger
 * than the picture.
 */
const MAX_TIP_FRAME_OVERSHOOT_PX = 64;

function validatePixelCoordinate(
  value: unknown,
  path: string,
  upperBound: number,
  { nullable = false, marginPx = 0 }: { nullable?: boolean; marginPx?: number } = {},
): number | null {
  const coordinate = requiredFinite(value, path, { nullable });
  if (coordinate === null) return null;
  const margin = Math.min(marginPx, upperBound);
  if (coordinate < -margin || coordinate >= upperBound + margin) {
    if (margin === 0) {
      throw new Error(`${path} must be within the source image (0 <= value < ${upperBound}).`);
    }
    throw new Error(
      `${path} is ${coordinate}, more than ${margin} px outside the source image (0 <= value < ${upperBound}). `
      + 'An extrapolated comet tip may sit just off the frame — a comet growing towards an edge does that, and those values are kept — '
      + `but the detector displaces a tip from its centroid by at most its profile sampling reach, roughly 26 px at default parameters. `
      + 'A tip this far out means the tip columns were written in different units or a different frame of reference from the centroids, '
      + 'which is a property of this document and not a transient failure: re-running the same analysis will produce it again. '
      + 'Re-track the movie with the current mtrack writer, or drop the tip columns.',
    );
  }
  return coordinate;
}

/**
 * Reject a tip that is nowhere near the detection it is attached to.
 *
 * An absent axis contributes nothing rather than being treated as zero: a record
 * carrying only `tip_x_px` says nothing about how far the tip moved in y, and
 * the resulting per-axis distance is a lower bound on the true displacement.
 * Bounding a lower bound is the permissive direction, which is the right one for
 * a check whose job is to catch a column in the wrong units, not to second-guess
 * a producer that reports one axis.
 */
function validateTipDisplacement(
  path: string,
  centroid: { y: number; x: number },
  tipY: number | null,
  tipX: number | null,
): void {
  if (tipY === null && tipX === null) return;
  const dy = tipY === null ? 0 : tipY - centroid.y;
  const dx = tipX === null ? 0 : tipX - centroid.x;
  const displacement = Math.hypot(dy, dx);
  if (displacement <= MAX_TIP_DISPLACEMENT_PX) return;
  throw new Error(
    `${path} places its tip ${displacement.toFixed(2)} px from its own centroid `
    + `(y ${centroid.y}, x ${centroid.x}), more than the ${MAX_TIP_DISPLACEMENT_PX} px a tip may be displaced. `
    + 'An extrapolated comet tip may sit just off the frame — a comet growing towards an edge does that, and those values are kept — '
    + 'but the detector displaces a tip from its centroid by at most its profile sampling reach, roughly 26 px at default parameters. '
    + 'A tip this far from its detection means the tip columns were written in different units or a different frame of reference from the centroids, '
    + 'which is a property of this document and not a transient failure: re-running the same analysis will produce it again. '
    + 'Re-track the movie with the current mtrack writer, or drop the tip columns.',
  );
}

function validateOptionalCometMeasurements(
  record: Record<string, unknown>,
  path: string,
  source: SourceBounds,
  centroid: { y: number; x: number },
): void {
  let tipY: number | null = null;
  let tipX: number | null = null;
  if (record['tip_y_px'] !== undefined) {
    tipY = validatePixelCoordinate(record['tip_y_px'], `${path}.tip_y_px`, source.heightPx, {
      nullable: true,
      marginPx: MAX_TIP_FRAME_OVERSHOOT_PX,
    });
  }
  if (record['tip_x_px'] !== undefined) {
    tipX = validatePixelCoordinate(record['tip_x_px'], `${path}.tip_x_px`, source.widthPx, {
      nullable: true,
      marginPx: MAX_TIP_FRAME_OVERSHOOT_PX,
    });
  }
  validateTipDisplacement(path, centroid, tipY, tipX);
  if (record['comet_length_px'] !== undefined) {
    requiredFinite(record['comet_length_px'], `${path}.comet_length_px`, { nullable: true, minimum: 0 });
  }
  for (const key of [
    'comet_halfmax_extent_px',
    'comet_front_halfwidth_px',
    'comet_rear_halfwidth_px',
  ] as const) {
    if (record[key] !== undefined) {
      requiredFinite(record[key], `${path}.${key}`, { nullable: true, minimum: 0 });
    }
  }
  if (record['tip_direction_asymmetry'] !== undefined) {
    const asymmetry = requiredFinite(record['tip_direction_asymmetry'], `${path}.tip_direction_asymmetry`, {
      nullable: true,
      minimum: 0,
    });
    if (asymmetry !== null && asymmetry > 1) {
      throw new Error(`${path}.tip_direction_asymmetry must be at most 1.`);
    }
  }
  if (
    typeof record['comet_length_px'] === 'number'
    && typeof record['comet_halfmax_extent_px'] === 'number'
    && Math.abs(record['comet_length_px'] - record['comet_halfmax_extent_px']) > 1e-9
  ) {
    throw new Error(
      `${path}.comet_length_px must equal comet_halfmax_extent_px when both aliases are present.`,
    );
  }
}

/**
 * A supplied detector's own score for a spot, kept on detections and points
 * when the result carries one: absent, null, or a finite number.
 */
function validateOptionalScore(record: Record<string, unknown>, path: string): void {
  if (record['score'] !== undefined) requiredFinite(record['score'], `${path}.score`, { nullable: true });
}

function validateDetection(value: unknown, path: string, source: SourceBounds): number {
  const detection = requiredObject(value, path);
  const frame = requiredInteger(detection['frame'], `${path}.frame`, { minimum: 0 }) as number;
  if (frame >= source.nFrames) throw new Error(`${path}.frame must be below source.n_frames (${source.nFrames}).`);
  const id = requiredInteger(detection['id'], `${path}.id`, { minimum: 0 }) as number;
  const centroid = {
    y: validatePixelCoordinate(detection['y_px'], `${path}.y_px`, source.heightPx) as number,
    x: validatePixelCoordinate(detection['x_px'], `${path}.x_px`, source.widthPx) as number,
  };
  for (const key of ['intensity', 'snr', 'sigma_px', 'angle_rad', 'elongation'] as const) {
    requiredFinite(detection[key], `${path}.${key}`, { nullable: true });
  }
  validateOptionalScore(detection, path);
  validateOptionalCometMeasurements(detection, path, source, centroid);
  return id;
}

function validatePoint(value: unknown, path: string, source: SourceBounds): {
  frame: number;
  gap: boolean;
  detectionId: number;
} {
  const point = requiredObject(value, path);
  const frame = requiredInteger(point['frame'], `${path}.frame`, { minimum: 0 }) as number;
  if (frame >= source.nFrames) throw new Error(`${path}.frame must be below source.n_frames (${source.nFrames}).`);
  const centroid = {
    y: validatePixelCoordinate(point['y_px'], `${path}.y_px`, source.heightPx) as number,
    x: validatePixelCoordinate(point['x_px'], `${path}.x_px`, source.widthPx) as number,
  };
  const detectionId = requiredInteger(point['det_id'], `${path}.det_id`, { minimum: -1 }) as number;
  const gap = requiredBoolean(point['gap'], `${path}.gap`);
  if (gap && detectionId !== -1) {
    throw new Error(`${path}.det_id must be -1 for a gap point.`);
  }
  validateOptionalScore(point, path);
  validateOptionalCometMeasurements(point, path, source, centroid);
  if (gap) {
    // Python's COMET_MEASUREMENT_COLUMNS: a gap point has no detection, so none of these.
    for (const key of [
      'tip_y_px',
      'tip_x_px',
      'comet_length_px',
      'comet_halfmax_extent_px',
      'comet_front_halfwidth_px',
      'comet_rear_halfwidth_px',
      'tip_direction_asymmetry',
      'score',
    ] as const) {
      if (point[key] !== undefined && point[key] !== null) {
        throw new Error(
          `${path}.${key} must be null for a gap point because no detection exists in that frame.`,
        );
      }
    }
  }
  return { frame, gap, detectionId };
}

function validateSegment(
  value: unknown,
  path: string,
  source: SourceBounds,
  trackStart: number,
  trackEnd: number,
): void {
  const segment = requiredObject(value, path);
  const kind = requiredString(segment['kind'], `${path}.kind`);
  if (!['growth', 'pause', 'shrink'].includes(kind as string)) {
    throw new Error(`${path}.kind must be "growth", "pause", or "shrink".`);
  }
  const start = requiredInteger(segment['start_frame'], `${path}.start_frame`, { minimum: 0 }) as number;
  const end = requiredInteger(segment['end_frame'], `${path}.end_frame`, { minimum: 0 }) as number;
  if (end < start) throw new Error(`${path}.end_frame must not precede start_frame.`);
  if (end >= source.nFrames) throw new Error(`${path}.end_frame must be below source.n_frames (${source.nFrames}).`);
  if (start < trackStart || end > trackEnd) {
    throw new Error(`${path} must lie within its track's start_frame/end_frame bounds.`);
  }
  for (const key of ['speed_um_min', 'length_um', 'duration_s', 'r2'] as const) {
    requiredFinite(segment[key], `${path}.${key}`, { nullable: true });
  }
  if (segment['backward'] !== undefined) requiredBoolean(segment['backward'], `${path}.backward`);
}

function validateTrack(
  value: unknown,
  path: string,
  source: SourceBounds,
  detectionIds: ReadonlySet<number> | null,
): number {
  const track = requiredObject(value, path);
  const id = requiredInteger(track['id'], `${path}.id`, { minimum: 0 }) as number;
  const start = requiredInteger(track['start_frame'], `${path}.start_frame`, { minimum: 0 }) as number;
  const end = requiredInteger(track['end_frame'], `${path}.end_frame`, { minimum: 0 }) as number;
  if (end < start) throw new Error(`${path}.end_frame must not precede start_frame.`);
  if (end >= source.nFrames) throw new Error(`${path}.end_frame must be below source.n_frames (${source.nFrames}).`);
  const nPoints = requiredInteger(track['n_points'], `${path}.n_points`, { minimum: 0 }) as number;
  const nGaps = requiredInteger(track['n_gaps'], `${path}.n_gaps`, { minimum: 0 }) as number;
  const points = requiredArray(track['points'], `${path}.points`);
  if (points.length === 0) throw new Error(`${path}.points must contain at least one point.`);
  const validatedPoints = points.map((point, index) => validatePoint(point, `${path}.points[${index}]`, source));
  const gapCount = validatedPoints.filter(point => point.gap).length;
  if (nGaps !== gapCount || nPoints !== points.length - gapCount) {
    throw new Error(
      `${path}.n_points/n_gaps must count the ${points.length} point records (${points.length - gapCount} detections and ${gapCount} gaps).`,
    );
  }
  const frames = validatedPoints.map(point => point.frame);
  if (start !== Math.min(...frames) || end !== Math.max(...frames)) {
    throw new Error(`${path}.start_frame/end_frame must equal the first and last point frames.`);
  }
  if (new Set(frames).size !== frames.length) {
    throw new Error(`${path}.points contains more than one point in the same frame.`);
  }
  for (let index = 1; index < frames.length; index += 1) {
    if ((frames[index] as number) <= (frames[index - 1] as number)) {
      throw new Error(`${path}.points must be ordered by increasing frame.`);
    }
  }
  if (detectionIds !== null) {
    for (const point of validatedPoints) {
      if (!point.gap && point.detectionId >= 0 && !detectionIds.has(point.detectionId)) {
        throw new Error(`${path}.points references detection id ${point.detectionId}, which is absent from detections.`);
      }
    }
  }
  for (const key of [
    'duration_s',
    'displacement_um',
    'path_length_um',
    'straightness',
    'mean_speed_um_min',
    'speed_sd_um_min',
    'direction_rad',
    'msd_alpha',
  ] as const) {
    requiredFinite(track[key], `${path}.${key}`, { nullable: true });
  }
  if (track['status'] !== undefined) {
    const status = requiredString(track['status'], `${path}.status`);
    if (!['unreviewed', 'verified', 'rejected'].includes(status as string)) {
      throw new Error(`${path}.status is not a known curation status.`);
    }
  }
  if (track['segments'] !== undefined) {
    requiredArray(track['segments'], `${path}.segments`)
      .forEach((segment, index) => validateSegment(segment, `${path}.segments[${index}]`, source, start, end));
  }
  return id;
}

function reconcileCalibrationProvenance(
  source: Record<string, unknown>,
  qc: Record<string, unknown>,
  path: string,
): void {
  const aggregate = source['calibration_source'] as CalibrationSource;
  const pixelSource = optionalCalibrationSource(
    source['pixel_size_calibration_source'],
    `${path}.source.pixel_size_calibration_source`,
  );
  const timeSource = optionalCalibrationSource(
    source['frame_interval_calibration_source'],
    `${path}.source.frame_interval_calibration_source`,
  );
  const qcStatus = (key: 'pixel_size_calibration' | 'frame_interval_calibration') =>
    qc[key] === undefined ? null : String(qc[key]);
  const reconcileAxis = (
    sourceStatus: CalibrationSource | null,
    qcKey: 'pixel_size_calibration' | 'frame_interval_calibration',
  ) => {
    const status = qcStatus(qcKey);
    if (status === null) return;
    if (sourceStatus !== null) {
      const compatible = status === sourceStatus
        || (status === 'provided' && sourceStatus !== 'assumed');
      if (!compatible) {
        throw new Error(
          `${path}.qc.${qcKey} contradicts ${path}.source per-axis calibration provenance.`,
        );
      }
      return;
    }
    if (aggregate === 'metadata' && status !== 'metadata' && status !== 'provided') {
      throw new Error(`${path}.qc.${qcKey} contradicts aggregate metadata calibration.`);
    }
    if (
      aggregate === 'user'
      && status !== 'metadata'
      && status !== 'user'
      && status !== 'provided'
    ) {
      throw new Error(`${path}.qc.${qcKey} contradicts aggregate user calibration.`);
    }
  };
  reconcileAxis(pixelSource, 'pixel_size_calibration');
  reconcileAxis(timeSource, 'frame_interval_calibration');

  if (
    pixelSource !== null &&
    timeSource !== null &&
    pixelSource !== 'assumed' &&
    timeSource !== 'assumed'
  ) {
    const flags = qc['flags'] as unknown[];
    const hasNoCalibration = flags.some(flag =>
      isPlainObject(flag) && flag['code'] === 'no_calibration'
    );
    if (hasNoCalibration) {
      throw new Error(
        `${path}.qc.flags contains no_calibration but both identity-covered calibration axes are known.`,
      );
    }
  }
}

function samePathSpeedMetric(left: number | null, right: number | null): boolean {
  if (left === right) return true;
  if (left === null || right === null) return false;
  return Math.abs(left - right) <= 1e-6 + Math.max(Math.abs(left), Math.abs(right)) * 1e-12;
}

function medianPathSpeed(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = values.slice().sort((left, right) => left - right);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] as number
    : ((sorted[middle - 1] as number) + (sorted[middle] as number)) / 2;
}

/**
 * The result's raw path-speed numbers are only physical measurements when both
 * source calibration axes establish a scale. Keep this exactly aligned with
 * the Python receipt check: placeholders may remain in a retained raw table,
 * but they cannot enter a µm/min reporting denominator.
 */
function hasPhysicalPathSpeedCalibration(source: Record<string, unknown>): boolean {
  const aggregate = source['calibration_source'];
  const trustedAxis = (key: 'pixel_size_calibration_source' | 'frame_interval_calibration_source') => {
    const status = source[key];
    return status === 'metadata' || status === 'user' || (
      (status === undefined || status === null) &&
      (aggregate === 'metadata' || aggregate === 'user')
    );
  };
  return trustedAxis('pixel_size_calibration_source') && trustedAxis('frame_interval_calibration_source');
}

/** Validate QC's non-destructive path-speed reporting receipt against raw tracks. */
function validatePathSpeedReport(
  qc: Record<string, unknown>,
  tracks: unknown[],
  summary: Record<string, unknown>,
  source: Record<string, unknown>,
  params: Record<string, unknown>,
  path: string,
): void {
  const raw = qc['path_speed_report'];
  if (raw === undefined) return;
  const report = requiredObject(raw, `${path}.qc.path_speed_report`);
  const keys = [
    'raw_median_um_min', 'reportable_median_um_min',
    'n_tracks_considered', 'n_tracks_eligible', 'n_tracks_excluded',
    'n_tracks_unavailable', 'exclusion_reason', 'population_scope',
  ];
  if (Object.keys(report).length !== keys.length ||
      keys.some(key => !Object.prototype.hasOwnProperty.call(report, key))) {
    throw new Error(`${path}.qc.path_speed_report must contain exactly its eight receipt fields.`);
  }
  const rawMedian = requiredFinite(
    report['raw_median_um_min'], `${path}.qc.path_speed_report.raw_median_um_min`,
    { nullable: true },
  );
  const reportableMedian = requiredFinite(
    report['reportable_median_um_min'],
    `${path}.qc.path_speed_report.reportable_median_um_min`,
    { nullable: true },
  );
  const considered = requiredInteger(
    report['n_tracks_considered'], `${path}.qc.path_speed_report.n_tracks_considered`,
    { minimum: 0 },
  ) as number;
  const eligible = requiredInteger(
    report['n_tracks_eligible'], `${path}.qc.path_speed_report.n_tracks_eligible`,
    { minimum: 0 },
  ) as number;
  const excluded = requiredInteger(
    report['n_tracks_excluded'], `${path}.qc.path_speed_report.n_tracks_excluded`,
    { minimum: 0 },
  ) as number;
  const unavailable = requiredInteger(
    report['n_tracks_unavailable'], `${path}.qc.path_speed_report.n_tracks_unavailable`,
    { minimum: 0 },
  ) as number;
  if (report['exclusion_reason'] !== 'path_speed_unreliable') {
    throw new Error(`${path}.qc.path_speed_report.exclusion_reason must be "path_speed_unreliable".`);
  }
  const scope = report['population_scope'];
  if (scope !== 'all_tracks' && scope !== 'non_rejected') {
    throw new Error(`${path}.qc.path_speed_report.population_scope must be "all_tracks" or "non_rejected".`);
  }
  const curation = isPlainObject(params['curation']) ? params['curation'] : null;
  if (curation?.['qc_scope'] === 'non_rejected' && scope !== 'non_rejected') {
    throw new Error(`${path}.qc.path_speed_report.population_scope must be "non_rejected" when ${path}.params.curation.qc_scope is "non_rejected".`);
  }
  if (considered !== eligible + excluded) {
    throw new Error(`${path}.qc.path_speed_report considered tracks must equal eligible plus excluded tracks.`);
  }
  const unreliable = requiredArray(
    qc['path_speed_unreliable_track_ids'], `${path}.qc.path_speed_unreliable_track_ids`,
  );
  const unreliableIds = new Set<number>();
  for (let index = 0; index < unreliable.length; index += 1) {
    const id = requiredInteger(
      unreliable[index], `${path}.qc.path_speed_unreliable_track_ids[${index}]`, { minimum: 0 },
    ) as number;
    if (unreliableIds.has(id)) {
      throw new Error(`${path}.qc.path_speed_unreliable_track_ids must not contain duplicate ids.`);
    }
    unreliableIds.add(id);
  }
  const population = (tracks as Record<string, unknown>[]).filter(
    track => scope === 'all_tracks' || track['status'] !== 'rejected',
  );
  const physical = hasPhysicalPathSpeedCalibration(source);
  const measured = population.filter(track =>
    physical && typeof track['mean_speed_um_min'] === 'number' && Number.isFinite(track['mean_speed_um_min']),
  );
  const populationIds = new Set(population.map(track => track['id'] as number));
  for (const id of unreliableIds) {
    if (!populationIds.has(id)) {
      throw new Error(`${path}.qc.path_speed_unreliable_track_ids contains an id outside its scoped track population.`);
    }
  }
  const measuredIds = new Set(measured.map(track => track['id'] as number));
  const excludedIds = new Set([...unreliableIds].filter(id => measuredIds.has(id)));
  if (considered !== measured.length || unavailable !== population.length - measured.length ||
      excluded !== excludedIds.size || eligible !== measured.length - excludedIds.size) {
    throw new Error(`${path}.qc.path_speed_report counts do not match its represented raw track population.`);
  }
  const rawValues = measured.map(track => track['mean_speed_um_min'] as number);
  const eligibleValues = measured
    .filter(track => !excludedIds.has(track['id'] as number))
    .map(track => track['mean_speed_um_min'] as number);
  if (!samePathSpeedMetric(rawMedian, medianPathSpeed(rawValues))) {
    throw new Error(`${path}.qc.path_speed_report.raw_median_um_min disagrees with raw track speeds.`);
  }
  if (!samePathSpeedMetric(reportableMedian, medianPathSpeed(eligibleValues))) {
    throw new Error(`${path}.qc.path_speed_report.reportable_median_um_min disagrees with eligible raw track speeds.`);
  }
  for (const key of ['median_path_speed_um_min', 'median_speed_um_min']) {
    const summaryMedian = summary[key];
    if (summaryMedian === undefined || summaryMedian === null) continue;
    const parsedSummaryMedian = requiredFinite(summaryMedian, `${path}.summary.${key}`);
    if (!samePathSpeedMetric(rawMedian, parsedSummaryMedian)) {
      throw new Error(`${path}.qc.path_speed_report.raw_median_um_min disagrees with ${path}.summary.${key}.`);
    }
  }
  const qcMedian = requiredFinite(qc['median_speed_um_min'], `${path}.qc.median_speed_um_min`, {
    nullable: true,
  });
  // Unlike medians recomputed from separately six-decimal-rounded values,
  // this is a direct alias written from the reportable receipt field.
  if (reportableMedian !== qcMedian) {
    throw new Error(`${path}.qc.median_speed_um_min must equal the reportable path-speed median.`);
  }
}

function validateResult(value: unknown, path: string): Record<string, unknown> {
  const result = requiredObject(value, path);
  if (result['schema'] !== MTRACK_RESULT_SCHEMA) {
    throw new Error(`${path}.schema must equal "${MTRACK_RESULT_SCHEMA}".`);
  }
  requiredString(result['mtrack_version'], `${path}.mtrack_version`);
  const generatedAt = requiredString(result['generated_at'], `${path}.generated_at`) as string;
  if (!isUtcIso8601Timestamp(generatedAt)) {
    throw new Error(`${path}.generated_at must be a valid timezone-aware UTC ISO-8601 timestamp.`);
  }
  if (result['result_id'] !== undefined) {
    const declared = requiredString(result['result_id'], `${path}.result_id`);
    if (!/^sha256:[0-9a-f]{64}$/u.test(declared as string)) {
      throw new Error(`${path}.result_id must be "sha256:" followed by 64 lowercase hexadecimal characters.`);
    }
  }
  const sourceRecord = validateSource(result['source'], `${path}.source`);
  const source: SourceBounds = {
    nFrames: sourceRecord['n_frames'] as number,
    heightPx: sourceRecord['height_px'] as number,
    widthPx: sourceRecord['width_px'] as number,
  };
  const params = requiredObject(result['params'], `${path}.params`);
  const detections = result['detections'];
  let detectionIds: Set<number> | null = null;
  if (detections !== null) {
    const detectionArray = requiredArray(detections, `${path}.detections`);
    detectionIds = new Set(
      detectionArray.map((detection, index) => validateDetection(detection, `${path}.detections[${index}]`, source)),
    );
    if (detectionIds.size !== detectionArray.length) throw new Error(`${path}.detections contains duplicate ids.`);
  }
  const tracks = requiredArray(result['tracks'], `${path}.tracks`);
  const trackIds = new Set(
    tracks.map((track, index) => validateTrack(track, `${path}.tracks[${index}]`, source, detectionIds)),
  );
  if (trackIds.size !== tracks.length) throw new Error(`${path}.tracks contains duplicate ids.`);
  const summary = requiredObject(result['summary'], `${path}.summary`);
  // Nullable, because `null` is a value the producer writes on purpose.
  //
  // `mtrack.curation` recomputes this count after track curation, and when the
  // imported result omitted its optional detections table there is no honest
  // count to recompute (`curation.py:1032-1040`): a historical number cannot be
  // reconstructed, and the whole point is that unknown must not silently become
  // zero. Requiring an integer here rejected the entire document, so a curated
  // result Python deliberately writes could not be opened by `mt_summarize`,
  // `mt_view`, or anything else in this connector.
  //
  // `min_track_length_frames` two lines down was already nullable, which is
  // what makes this an omission rather than a decision.
  const summaryDetections = requiredInteger(
    summary['n_detections'],
    `${path}.summary.n_detections`,
    { nullable: true, minimum: 0 },
  ) as number | null;
  const summaryTracks = requiredInteger(summary['n_tracks'], `${path}.summary.n_tracks`, { minimum: 0 }) as number;
  const analysedTracks = requiredInteger(
    summary['n_tracks_analysed'],
    `${path}.summary.n_tracks_analysed`,
    { minimum: 0 },
  ) as number;
  requiredInteger(
    summary['min_track_length_frames'],
    `${path}.summary.min_track_length_frames`,
    { nullable: true, minimum: 1 },
  );
  if (analysedTracks > summaryTracks) throw new Error(`${path}.summary.n_tracks_analysed cannot exceed n_tracks.`);
  if (analysedTracks > tracks.length) throw new Error(`${path}.summary.n_tracks_analysed cannot exceed the stored tracks length.`);
  // An unknown count beside a present table is still checked — the count is only
  // unreconstructible when the table is absent, so a null here with detections
  // in hand is a contradiction rather than an admission of ignorance.
  if (detections !== null && summaryDetections === null) {
    throw new Error(
      `${path}.summary.n_detections is null while ${path}.detections holds `
      + `${(detections as unknown[]).length} entries. A null count means the number could not be `
      + 'reconstructed, which cannot be true of a table that is right here to count.',
    );
  }
  if (detections !== null && summaryDetections !== (detections as unknown[]).length) {
    throw new Error(`${path}.summary.n_detections must equal detections.length when detections are present.`);
  }
  const qc = requiredObject(result['qc'], `${path}.qc`);
  requiredArray(qc['flags'], `${path}.qc.flags`).forEach((flag, index) => {
    const record = requiredObject(flag, `${path}.qc.flags[${index}]`);
    const level = requiredString(record['level'], `${path}.qc.flags[${index}].level`);
    if (!['info', 'warn', 'error'].includes(level as string)) {
      throw new Error(`${path}.qc.flags[${index}].level must be "info", "warn", or "error".`);
    }
    requiredString(record['code'], `${path}.qc.flags[${index}].code`);
    requiredString(record['message'], `${path}.qc.flags[${index}].message`);
  });
  for (const key of ['pixel_size_calibration', 'frame_interval_calibration'] as const) {
    if (qc[key] === undefined) continue;
    const status = requiredString(qc[key], `${path}.qc.${key}`);
    if (!['metadata', 'user', 'provided', 'assumed', 'unknown'].includes(status as string)) {
      throw new Error(
        `${path}.qc.${key} must be "metadata", "user", "provided", "assumed", or "unknown" when present.`,
      );
    }
  }
  validatePathSpeedReport(qc, tracks, summary, sourceRecord, params, path);
  reconcileCalibrationProvenance(sourceRecord, qc, path);
  if (qc['viewer_adaptation'] !== undefined) {
    validateViewerAdaptation(qc['viewer_adaptation'], `${path}.qc.viewer_adaptation`);
  }
  return result;
}

type EncodedImageDimensions = {
  readonly width: number;
  readonly height: number;
};

function pngDimensions(bytes: Buffer): EncodedImageDimensions | null {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  if (bytes.length < 33 || !bytes.subarray(0, signature.length).equals(signature)) return null;
  if (bytes.readUInt32BE(8) !== 13 || bytes.toString('ascii', 12, 16) !== 'IHDR') return null;
  const width = bytes.readUInt32BE(16);
  const height = bytes.readUInt32BE(20);
  if (width === 0 || height === 0) return null;

  // Walk every chunk rather than accepting an arbitrary byte string with a PNG
  // signature and forged IHDR dimensions. CRCs are the decoder's concern, but
  // lengths, the terminal IEND, and trailing bytes are part of the container.
  let offset = 8;
  let sawIend = false;
  let sawImageData = false;
  while (offset + 12 <= bytes.length) {
    const length = bytes.readUInt32BE(offset);
    const chunkEnd = offset + 12 + length;
    if (!Number.isSafeInteger(chunkEnd) || chunkEnd > bytes.length) return null;
    const type = bytes.toString('ascii', offset + 4, offset + 8);
    if (type === 'IDAT' && length > 0) sawImageData = true;
    if (type === 'IEND') {
      if (length !== 0 || chunkEnd !== bytes.length) return null;
      sawIend = true;
      break;
    }
    offset = chunkEnd;
  }
  return sawIend && sawImageData ? { width, height } : null;
}

function jpegDimensions(bytes: Buffer): EncodedImageDimensions | null {
  if (
    bytes.length < 12
    || bytes[0] !== 0xff
    || bytes[1] !== 0xd8
    || bytes[bytes.length - 2] !== 0xff
    || bytes[bytes.length - 1] !== 0xd9
  ) return null;

  let offset = 2;
  let dimensions: EncodedImageDimensions | null = null;
  while (offset + 1 < bytes.length) {
    while (offset < bytes.length && bytes[offset] !== 0xff) offset += 1;
    while (offset < bytes.length && bytes[offset] === 0xff) offset += 1;
    if (offset >= bytes.length) return null;
    const marker = bytes.readUInt8(offset);
    offset += 1;
    if (marker === 0xd9) break;
    if (marker === 0x00 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
    if (offset + 2 > bytes.length) return null;
    const length = bytes.readUInt16BE(offset);
    if (length < 2 || offset + length > bytes.length) return null;
    // A SOF header without a scan is not a decodable JPEG. Once SOS is
    // reached, the entropy stream may contain escaped marker bytes, so the
    // terminal EOI check above is the remaining container-level proof.
    if (marker === 0xda) return dimensions;
    const isStartOfFrame = (
      marker >= 0xc0
      && marker <= 0xcf
      && ![0xc4, 0xc8, 0xcc].includes(marker)
    );
    if (isStartOfFrame) {
      if (length < 8) return null;
      const height = bytes.readUInt16BE(offset + 3);
      const width = bytes.readUInt16BE(offset + 5);
      if (width === 0 || height === 0) return null;
      const found = { width, height };
      if (
        dimensions !== null
        && (dimensions.width !== found.width || dimensions.height !== found.height)
      ) return null;
      dimensions = found;
    }
    offset += length;
  }
  return null;
}

function readUInt24LE(bytes: Buffer, offset: number): number {
  return bytes.readUInt8(offset) + (bytes.readUInt8(offset + 1) << 8) + (bytes.readUInt8(offset + 2) << 16);
}

function webpDimensions(bytes: Buffer): EncodedImageDimensions | null {
  if (
    bytes.length < 20
    || bytes.toString('ascii', 0, 4) !== 'RIFF'
    || bytes.toString('ascii', 8, 12) !== 'WEBP'
    || bytes.readUInt32LE(4) + 8 !== bytes.length
  ) return null;
  let offset = 12;
  let canvas: EncodedImageDimensions | null = null;
  let image: EncodedImageDimensions | null = null;
  while (offset + 8 <= bytes.length) {
    const chunk = bytes.toString('ascii', offset, offset + 4);
    const length = bytes.readUInt32LE(offset + 4);
    const payload = offset + 8;
    const payloadEnd = payload + length;
    const paddedEnd = payloadEnd + (length & 1);
    if (!Number.isSafeInteger(paddedEnd) || paddedEnd > bytes.length) return null;
    if (chunk === 'VP8X') {
      if (offset !== 12 || length !== 10 || canvas !== null) return null;
      canvas = {
        width: readUInt24LE(bytes, payload + 4) + 1,
        height: readUInt24LE(bytes, payload + 7) + 1,
      };
    } else if (chunk === 'VP8L') {
      if (image !== null || length < 5 || bytes.readUInt8(payload) !== 0x2f) return null;
      const packed = bytes.readUInt32LE(payload + 1);
      image = {
        width: (packed & 0x3fff) + 1,
        height: ((packed >>> 14) & 0x3fff) + 1,
      };
    } else if (chunk === 'VP8 ') {
      if (
        image !== null
        || length < 10
        || bytes.readUInt8(payload + 3) !== 0x9d
        || bytes.readUInt8(payload + 4) !== 0x01
        || bytes.readUInt8(payload + 5) !== 0x2a
      ) return null;
      image = {
        width: bytes.readUInt16LE(payload + 6) & 0x3fff,
        height: bytes.readUInt16LE(payload + 8) & 0x3fff,
      };
      if (image.width === 0 || image.height === 0) return null;
    } else if (chunk === 'ANIM' || chunk === 'ANMF') {
      // Sprite sheets are still images; accepting animation would make tile
      // identity time-dependent after validation.
      return null;
    }
    offset = paddedEnd;
  }
  if (offset !== bytes.length || image === null) return null;
  if (
    canvas !== null
    && (canvas.width !== image.width || canvas.height !== image.height)
  ) return null;
  return canvas ?? image;
}

function encodedImageDimensions(bytes: Buffer, encoding: string): EncodedImageDimensions | null {
  if (encoding === 'png') return pngDimensions(bytes);
  if (encoding === 'jpeg') return jpegDimensions(bytes);
  if (encoding === 'webp') return webpDimensions(bytes);
  return null;
}

function validateMovie(value: unknown, path: string, result: Record<string, unknown>): Record<string, unknown> {
  const movie = requiredObject(value, path);
  const encoding = requiredString(movie['encoding'], `${path}.encoding`);
  if (!['jpeg', 'png', 'webp'].includes(encoding as string)) {
    throw new Error(`${path}.encoding must be "jpeg", "png", or "webp".`);
  }
  const nFrames = requiredInteger(movie['n_frames'], `${path}.n_frames`, { minimum: 1 }) as number;
  const tileWidth = requiredInteger(movie['tile_w_px'], `${path}.tile_w_px`, { minimum: 1 }) as number;
  const tileHeight = requiredInteger(movie['tile_h_px'], `${path}.tile_h_px`, { minimum: 1 }) as number;
  requiredFinite(movie['display_scale'], `${path}.display_scale`, { positive: true });
  const cols = requiredInteger(movie['cols'], `${path}.cols`, { minimum: 1 }) as number;
  const rows = requiredInteger(movie['rows'], `${path}.rows`, { minimum: 1 }) as number;
  const framesPerSheet = requiredInteger(movie['frames_per_sheet'], `${path}.frames_per_sheet`, { minimum: 1 }) as number;
  if (framesPerSheet > cols * rows) throw new Error(`${path}.frames_per_sheet exceeds its tile grid capacity.`);
  if (tileWidth * cols > 4096 || tileHeight * rows > 4096) {
    throw new Error(`${path} has a sprite sheet dimension over the 4096 px contract limit.`);
  }
  const sheets = requiredArray(movie['sheets'], `${path}.sheets`);
  if (sheets.length !== Math.ceil(nFrames / framesPerSheet)) {
    throw new Error(`${path}.sheets has ${sheets.length} entries; expected ${Math.ceil(nFrames / framesPerSheet)}.`);
  }
  const imagePrefix = `data:image/${encoding};base64,`;
  let decodedBytes = 0;
  sheets.forEach((sheet, index) => {
    if (typeof sheet !== 'string' || !sheet.startsWith(imagePrefix)) {
      throw new Error(`${path}.sheets[${index}] must be a ${imagePrefix} data URL.`);
    }
    const payload = sheet.slice(imagePrefix.length);
    if (payload.length === 0 || !/^[A-Za-z0-9+/]*={0,2}$/u.test(payload) || payload.length % 4 !== 0) {
      throw new Error(`${path}.sheets[${index}] has malformed base64 image data.`);
    }
    const bytes = Buffer.from(payload, 'base64');
    if (bytes.toString('base64') !== payload) {
      throw new Error(`${path}.sheets[${index}] must use canonical base64 image data.`);
    }
    const dimensions = encodedImageDimensions(bytes, encoding as string);
    if (dimensions === null) {
      throw new Error(`${path}.sheets[${index}] is not a structurally valid ${encoding} image.`);
    }
    const remainingFrames = Math.min(framesPerSheet, nFrames - index * framesPerSheet);
    const expectedWidth = cols * tileWidth;
    const expectedHeight = Math.ceil(remainingFrames / cols) * tileHeight;
    if (dimensions.width !== expectedWidth || dimensions.height !== expectedHeight) {
      throw new Error(
        `${path}.sheets[${index}] header declares ${dimensions.width}x${dimensions.height} px; `
        + `the tile grid requires ${expectedWidth}x${expectedHeight} px.`,
      );
    }
    decodedBytes += bytes.length;
  });
  const contrast = requiredObject(movie['contrast'], `${path}.contrast`);
  const mode = requiredString(contrast['mode'], `${path}.contrast.mode`);
  if (!['percentile', 'minmax', 'manual'].includes(mode as string)) {
    throw new Error(`${path}.contrast.mode must be "percentile", "minmax", or "manual".`);
  }
  requiredFinite(contrast['lo'], `${path}.contrast.lo`);
  requiredFinite(contrast['hi'], `${path}.contrast.hi`);
  requiredBoolean(contrast['invert'], `${path}.contrast.invert`);
  const declaredBytes = requiredInteger(movie['bytes'], `${path}.bytes`, { minimum: 0 }) as number;
  if (declaredBytes !== decodedBytes) {
    throw new Error(`${path}.bytes is ${declaredBytes}; decoded sheet bytes total ${decodedBytes}.`);
  }
  const source = requiredObject(result['source'], `${path.replace(/\.movie$/u, '.result.source')}`);
  if (source['n_frames'] !== nFrames) {
    throw new Error(`${path}.n_frames must match result.source.n_frames.`);
  }

  // The source geometry the tiles were resampled from, when the writer records
  // it. Two integers rather than a second scale factor: the per-axis mapping is
  // `tile_?_px / source_?_px` and so cannot drift from the packed pixels, while
  // `display_scale` is one nominal number that cannot describe both axes of a
  // non-square frame.
  //
  // Both or neither, because half a mapping is not a mapping: a reader handed
  // only `source_h_px` has no way to scale x, and no way to know it is missing
  // one. A bundle carrying neither is read at `display_scale` on both axes,
  // which is what it was written to mean, and both checked-in fixtures are that
  // shape.
  //
  // This is validated here, at the connector, and not only in the viewer,
  // because the connector is what forwards the bundle. Without it the connector
  // hands on a document the viewer will refuse, and reports a successful
  // delivery for it — the same shape as the identity mismatch that made
  // exported artifacts dead pages, caught one layer earlier.
  const declaredHeight = movie['source_h_px'];
  const declaredWidth = movie['source_w_px'];
  if ((declaredHeight === undefined) !== (declaredWidth === undefined)) {
    throw new Error(
      `${path} declares ${declaredHeight === undefined ? 'source_w_px' : 'source_h_px'} without the other. `
      + 'Half a per-axis mapping is not one: a reader given a single axis cannot scale the other, and cannot tell it was never given it. '
      + 'A writer emitting one must emit both; a bundle carrying neither is read at display_scale on both axes.',
    );
  }
  if (declaredHeight !== undefined) {
    const sourceHeight = requiredInteger(declaredHeight, `${path}.source_h_px`, { minimum: 1 }) as number;
    const sourceWidth = requiredInteger(declaredWidth, `${path}.source_w_px`, { minimum: 1 }) as number;
    if (tileHeight > sourceHeight || tileWidth > sourceWidth) {
      throw new Error(
        `${path} packs ${tileHeight}x${tileWidth} px tiles from a source it declares to be ${sourceHeight}x${sourceWidth} px. `
        + 'Tiles are downsampled from the source, never upsampled, so this geometry cannot have produced these pixels.',
      );
    }
    if (source['height_px'] !== sourceHeight || source['width_px'] !== sourceWidth) {
      throw new Error(
        `${path} declares a ${sourceHeight}x${sourceWidth} px source, but the result it travels with was measured on `
        + `${String(source['height_px'])}x${String(source['width_px'])} px. `
        + 'Overlay marks are placed in result coordinates and the imagery is scaled by this geometry, so a disagreement puts every mark in the wrong place — '
        + 'silently, because each half is well formed on its own.',
      );
    }
  }
  const params = requiredObject(result['params'], `${path.replace(/\.movie$/u, '.result.params')}`);
  let viewer: Record<string, unknown> | null = null;
  let stride = 1;
  if (params['viewer'] !== undefined) {
    viewer = requiredObject(params['viewer'], `${path.replace(/\.movie$/u, '.result.params.viewer')}`);
    const viewerPath = path.replace(/\.movie$/u, '.result.params.viewer');
    stride = requiredInteger(viewer['frame_stride'], `${viewerPath}.frame_stride`, { minimum: 1 }) as number;
    if (viewer['source_result_id'] !== undefined) {
      const sourceResultId = requiredString(viewer['source_result_id'], `${viewerPath}.source_result_id`);
      if (!/^sha256:[0-9a-f]{64}$/u.test(sourceResultId as string)) {
        throw new Error(`${viewerPath}.source_result_id must be "sha256:" followed by 64 lowercase hexadecimal characters.`);
      }
    }
    if (viewer['n_source_frames'] !== undefined) {
      requiredInteger(viewer['n_source_frames'], `${viewerPath}.n_source_frames`, { minimum: 1 });
    }
    if (viewer['n_encoded_frames'] !== undefined) {
      const encoded = requiredInteger(
        viewer['n_encoded_frames'],
        `${viewerPath}.n_encoded_frames`,
        { minimum: 1 },
      );
      if (encoded !== nFrames) throw new Error(`${viewerPath}.n_encoded_frames must match movie.n_frames.`);
    }
    if (stride > 1) {
      requiredString(viewer['source_result_id'], `${viewerPath}.source_result_id`);
      const sourceFrames = requiredInteger(
        viewer['n_source_frames'],
        `${viewerPath}.n_source_frames`,
        { minimum: 1 },
      ) as number;
      const encodedFrames = requiredInteger(
        viewer['n_encoded_frames'],
        `${viewerPath}.n_encoded_frames`,
        { minimum: 1 },
      ) as number;
      if (Math.ceil(sourceFrames / stride) !== encodedFrames) {
        throw new Error(`${viewerPath}.n_source_frames/frame_stride does not produce n_encoded_frames.`);
      }
      if (viewer['frames_remapped'] !== true) {
        throw new Error(`${viewerPath}.frames_remapped must be true for a strided viewer.`);
      }
    } else if (viewer['source_result_id'] !== undefined) {
      throw new Error(`${viewerPath}.source_result_id is only valid for a strided viewer.`);
    } else if (viewer['frames_remapped'] === true) {
      throw new Error(`${viewerPath}.frames_remapped cannot be true when frame_stride is 1.`);
    }
  }
  const qc = requiredObject(result['qc'], `${path.replace(/\.movie$/u, '.result.qc')}`);
  const adaptation = qc['viewer_adaptation'] === undefined
    ? null
    : validateViewerAdaptation(
      qc['viewer_adaptation'],
      `${path.replace(/\.movie$/u, '.result.qc.viewer_adaptation')}`,
    );
  const flags = requiredArray(qc['flags'], `${path.replace(/\.movie$/u, '.result.qc.flags')}`);
  const subsampledFlags = flags.filter(flag => (
    isPlainObject(flag) && flag['code'] === 'viewer_frames_subsampled'
  )).length;
  if (stride > 1 || adaptation !== null || subsampledFlags > 0) {
    const viewerPath = path.replace(/\.movie$/u, '.result.params.viewer');
    if (viewer === null || adaptation === null) {
      throw new Error(
        `${path} strided displays require matching params.viewer and identity-covered result.qc.viewer_adaptation metadata.`,
      );
    }
    if (
      stride !== adaptation.frameStride
      || viewer['source_result_id'] !== adaptation.sourceResultId
      || viewer['n_source_frames'] !== adaptation.sourceFrames
      || viewer['n_encoded_frames'] !== adaptation.encodedFrames
      || adaptation.encodedFrames !== nFrames
    ) {
      throw new Error(
        `${viewerPath} does not match the identity-covered result.qc.viewer_adaptation timeline.`,
      );
    }
    if (subsampledFlags !== 1) {
      throw new Error(
        `${path.replace(/\.movie$/u, '.result.qc.flags')} must contain exactly one viewer_frames_subsampled disclosure for a strided display.`,
      );
    }
  }
  return movie;
}

function compareCodePoints(left: string, right: string): number {
  const a = Array.from(left, character => character.codePointAt(0) as number);
  const b = Array.from(right, character => character.codePointAt(0) as number);
  for (let index = 0; index < Math.min(a.length, b.length); index += 1) {
    if (a[index] !== b[index]) return (a[index] as number) - (b[index] as number);
  }
  return a.length - b.length;
}

function pythonFloat(value: number): string {
  if (Object.is(value, -0)) return '-0.0';
  const sign = value < 0 ? '-' : '';
  const exponential = Math.abs(value).toExponential();
  const [coefficient = '0', exponentText = '0'] = exponential.split('e');
  const exponent = Number(exponentText);
  const digits = coefficient.replace('.', '');
  if (exponent < -4 || exponent >= 16) {
    const exponentSign = exponent >= 0 ? '+' : '-';
    return `${sign}${coefficient}e${exponentSign}${Math.abs(exponent).toString().padStart(2, '0')}`;
  }
  if (exponent < 0) return `${sign}0.${'0'.repeat(-exponent - 1)}${digits}`;
  const integerDigits = exponent + 1;
  if (digits.length <= integerDigits) {
    return `${sign}${digits}${'0'.repeat(integerDigits - digits.length)}.0`;
  }
  return `${sign}${digits.slice(0, integerDigits)}.${digits.slice(integerDigits)}`;
}

function canonicalJson(value: unknown, numberSources: NumberSources, parent?: object, key?: string): string {
  if (value === null) return 'null';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') {
    const source = parent === undefined || key === undefined ? undefined : numberSources.get(parent)?.get(key);
    if (source !== undefined && !/[.eE]/u.test(source)) {
      const integer = BigInt(source);
      return integer === 0n ? '0' : integer.toString();
    }
    return pythonFloat(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((entry, index) => canonicalJson(entry, numberSources, value, String(index))).join(',')}]`;
  }
  const record = value as Record<string, unknown>;
  const entries = Object.keys(record)
    .sort(compareCodePoints)
    .map(entryKey => `${JSON.stringify(entryKey)}:${canonicalJson(record[entryKey], numberSources, record, entryKey)}`);
  return `{${entries.join(',')}}`;
}

function canonicalObjectExcluding(
  record: Record<string, unknown>,
  numberSources: NumberSources,
  excludedKeys: ReadonlySet<string>,
): string {
  const entries = Object.keys(record)
    .filter(key => !excludedKeys.has(key))
    .sort(compareCodePoints)
    .map(key => `${JSON.stringify(key)}:${canonicalJson(record[key], numberSources, record, key)}`);
  return `{${entries.join(',')}}`;
}

/**
 * Serialize back to JSON without rewriting any number.
 *
 * `JSON.stringify` is not a safe inverse of `JSON.parse` here. Parsing collapses
 * `1.0` and `1` to the same double and stringifying then emits `1`, so a
 * round-trip silently rewrites the document's scientific content identity —
 * which is defined over Python's `repr` spelling of every number. Re-emitting
 * the literal the file was written with keeps the identity byte-for-byte, and
 * costs nothing: the token is already in hand from the parse.
 *
 * Unlike `canonicalJson` this preserves key order and does not exclude anything.
 * That is the difference between a payload and a hash input — the payload has to
 * remain the document, and the reader recomputes its own hash from it.
 *
 * A number with no recorded token was built by this process rather than read
 * from a file, so there is nothing to preserve and `JSON.stringify` is right for
 * it. `assertViewerBundleIdentitySurvives` is what proves that never lost an
 * identity, rather than trusting this to have covered every case.
 */
export function jsonPreservingNumberTokens(
  value: unknown,
  numberSources: NumberSources,
  parent?: object,
  key?: string,
): string {
  if (value === null) return 'null';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') {
    const source = parent === undefined || key === undefined
      ? undefined
      : numberSources.get(parent)?.get(key);
    return source ?? JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value
      .map((entry, index) => jsonPreservingNumberTokens(entry, numberSources, value, String(index)))
      .join(',')}]`;
  }
  if (typeof value !== 'object') return JSON.stringify(value) ?? 'null';
  const record = value as Record<string, unknown>;
  const entries: string[] = [];
  for (const entryKey of Object.keys(record)) {
    const entry = record[entryKey];
    // Matches JSON.stringify: an undefined property is omitted, not emitted.
    if (entry === undefined) continue;
    entries.push(`${JSON.stringify(entryKey)}:${jsonPreservingNumberTokens(entry, numberSources, record, entryKey)}`);
  }
  return `{${entries.join(',')}}`;
}

/**
 * Where a viewer bundle carries the number tokens it must be serialized with.
 *
 * Attached to the bundle object rather than held in a module-scoped map, and
 * `Symbol.for` rather than a fresh symbol, so the tokens survive being read back
 * by a *different instance* of this module. That is not hypothetical: the
 * regression harness bundles several entry points separately and each gets its
 * own copy of this file, so a module-scoped map would come up empty across that
 * seam and the bundle would serialize the old lossy way — in a test, and only in
 * a test. Travelling with the object removes the question.
 *
 * Non-enumerable, so `Object.keys`, `JSON.stringify`, the serializer below and
 * `assertSafeJsonValue` never see it and the bundle stays exactly the document
 * on the wire. Deliberately not copied by a spread either: a spread produces a
 * new object whose direct numeric children have lost their tokens, and it should
 * not inherit a claim to have kept them.
 */
const NUMBER_SOURCES = Symbol.for('mtrack.viewerBundle.numberSources');

/** Attach `sources` to `bundle`, for later serialization. */
function rememberBundleSources(bundle: object, sources: NumberSources): void {
  Object.defineProperty(bundle, NUMBER_SOURCES, {
    value: sources,
    enumerable: false,
    writable: false,
    configurable: true,
  });
}

/** The tokens attached to `bundle`, or an empty map when it carries none. */
function bundleSources(bundle: unknown): NumberSources {
  if (typeof bundle === 'object' && bundle !== null) {
    const attached = (bundle as Record<symbol, unknown>)[NUMBER_SOURCES];
    if (attached instanceof WeakMap) return attached as NumberSources;
  }
  return new WeakMap<object, Map<string, string>>();
}

/**
 * Serialize a viewer bundle for transport, preserving its content identity.
 *
 * Both delivery routes go through here — the self-contained HTML artifact and
 * the chunked MCP App feed — because the viewer verifies `result_id` against
 * the text it receives on both, and each was independently calling
 * `JSON.stringify`. Two copies of one rule is how they came to disagree with the
 * Python writer at the same time and in the same way.
 *
 * The check at the end is the point. A serializer that quietly drops a token
 * produces a page whose only visible content is "The result_id does not match
 * the scientific content", while the tool that produced it reports success with
 * a real byte count and digest. Recomputing the identity from the emitted text —
 * the same text, parsed the same way the viewer parses it — converts that into
 * an error at the point of export.
 */
export function serializeViewerBundle(bundle: unknown): string {
  const sources = bundleSources(bundle);
  const serialized = jsonPreservingNumberTokens(bundle, sources);
  if (isPlainObject(bundle)) assertViewerBundleIdentitySurvives(bundle, sources);
  return serialized;
}

/**
 * Prove the emitted `result` still hashes to the identity it declares.
 *
 * Only `result` is re-parsed, not the whole bundle: the bundle's serialization
 * contains this exact text as a substring — number tokens are looked up by
 * parent object and key, never by ancestry — and a bundle carrying sprite sheets
 * is tens of megabytes of base64 that no identity is computed over.
 */
function assertViewerBundleIdentitySurvives(
  bundle: Record<string, unknown>,
  sources: NumberSources,
): void {
  const result = bundle['result'];
  if (!isPlainObject(result)) return;
  const declared = result['result_id'];
  if (typeof declared !== 'string') return;
  const emitted = jsonPreservingNumberTokens(result, sources);
  const reread = parseJsonWithNumberSources(emitted, { preflight: false });
  if (!isPlainObject(reread.parsed)) {
    throw new Error('The viewer bundle serialized to something that is not a JSON object.');
  }
  const recomputed = computeResultIdentity(reread.parsed, reread.numberSources);
  if (recomputed !== declared) {
    throw new Error(
      `Serializing the viewer bundle changed its scientific content identity: it declares ${declared} but the emitted JSON computes to ${recomputed}. `
      + 'The viewer recomputes this identity from the text it is handed and refuses to render when it disagrees, so returning this page would have produced a blank viewer reporting a modified bundle. '
      + 'This is a connector defect, not a problem with the document — report it rather than re-running the analysis.',
    );
  }
}

function computeResultIdentity(result: Record<string, unknown>, numberSources: NumberSources): string {
  const canonical = `{${Object.keys(result)
    .filter(key => !['generated_at', 'result_id', 'detections'].includes(key))
    .sort(compareCodePoints)
    .map(key => {
      const value = key === 'params' && isPlainObject(result[key])
        ? canonicalObjectExcluding(result[key], numberSources, new Set(['viewer', 'execution']))
        : canonicalJson(result[key], numberSources, result, key);
      return `${JSON.stringify(key)}:${value}`;
    })
    .join(',')}}`;
  return `sha256:${createHash('sha256').update(canonical, 'utf8').digest('hex')}`;
}

function parseJsonWithNumberSources(
  text: string,
  { preflight = true, origin = { label: 'JSON text' } }: { preflight?: boolean; origin?: JsonTextOrigin } = {},
): { parsed: unknown; numberSources: NumberSources } {
  // `preflight: false` only for this process's own re-serialization of a
  // document whose size, nesting and keys were already checked on the way in.
  // Otherwise parseJsonText bounds nesting before the source-aware reviver
  // recurses, and refuses repeated keys.
  const mutableSources = new WeakMap<object, Map<string, string>>();
  const parsed = parseJsonText(text, origin, {
    preflight,
    reviver: function captureNumberSource(key, value, context) {
      if (typeof value === 'number' && context?.source !== undefined && this !== null && typeof this === 'object') {
        const parent = this as object;
        const sources = mutableSources.get(parent) ?? new Map<string, string>();
        sources.set(key, context.source);
        mutableSources.set(parent, sources);
      }
      return value;
    },
  });
  return { parsed, numberSources: mutableSources };
}

/**
 * Read, size-check, hash, parse, and structurally validate an mtrack document.
 *
 * `expected` pins which schema the file must declare. Most readers accept either
 * — `mt_view` will display a result or a bundle — but a writer that has just
 * produced two files at two paths knows exactly which belongs where, and saying
 * so is the one check that catches every way two paths can turn out to be one
 * file. Aliasing has more mechanisms than anyone can enumerate (a symlink, a
 * dangling symlink, a hard link, a case-insensitive volume, NFC against NFD on
 * APFS), and all of them end the same way: one file holding one schema where two
 * were expected. Pinning the schema detects the collapse without needing to know
 * which mechanism caused it.
 */
export function readMtrackDocument(
  rawPath: string,
  label = 'path',
  expected?: typeof MTRACK_RESULT_SCHEMA | typeof MTRACK_BUNDLE_SCHEMA,
): ParsedMtrackDocument {
  const { path, bytes } = resolveExistingFile(rawPath, label);
  if (bytes === 0) throw new Error(`${label} is an empty file: ${path}.`);
  if (bytes > MTRACK_LIMITS.maxInputBytes) {
    const over = describeOverLimit(bytes, MTRACK_LIMITS.maxInputBytes);
    throw new Error(
      `${label} is ${over.size}, over the ${over.limit} limit: ${path}. Check that it names the intended file; if it does, run mt_track again with omit_detections: true or a smaller max_frames, or raise MTRACK_MAX_INPUT_BYTES (at most 512 MiB) in the connector's environment.`,
    );
  }
  return interpretMtrackJson(readFileSync(path), path, label, expected);
}

/**
 * Parse an mtrack document handed over inline rather than by path.
 *
 * This is the route a Claude Science *artifact* takes: an artifact is stored by
 * the app and may have no path the sandboxed connector process can read, so the
 * host passes its text through the viewer binding's `contentParam`.
 */
export function parseMtrackContent(content: string, displayName: string, label = 'content'): ParsedMtrackDocument {
  const buffer = Buffer.from(content, 'utf8');
  if (buffer.byteLength === 0) throw new Error(`${label} is empty.`);
  if (buffer.byteLength > MTRACK_LIMITS.maxContentBytes) {
    throw new Error(
      `${label} is ${describeBytes(buffer.byteLength)}, over the ${describeBytes(MTRACK_LIMITS.maxContentBytes)} limit for inline content. Pass a path instead, or raise MTRACK_MAX_CONTENT_BYTES.`,
    );
  }
  return interpretMtrackJson(buffer, displayName, label);
}

function interpretMtrackJson(
  buffer: Buffer,
  path: string,
  label: string,
  expected?: typeof MTRACK_RESULT_SCHEMA | typeof MTRACK_BUNDLE_SCHEMA,
): ParsedMtrackDocument {
  const bytes = buffer.byteLength;
  const sha256 = createHash('sha256').update(buffer).digest('hex');
  // Both helpers word their own refusals without quoting the file: a tool
  // pointed at an unrelated file must not return its first bytes.
  const origin = { label, file: path };
  const { parsed, numberSources } = parseJsonWithNumberSources(decodeJsonBytes(buffer, origin), { origin });
  if (!isPlainObject(parsed)) {
    throw new Error(`${label} must contain a JSON object at its top level: ${path}.`);
  }

  const declared = parsed['schema'];
  if (typeof declared !== 'string') {
    throw new Error(
      `${label} has no "schema" string. Expected "${MTRACK_RESULT_SCHEMA}" or "${MTRACK_BUNDLE_SCHEMA}" (${path}).`,
    );
  }
  if (declared !== MTRACK_RESULT_SCHEMA && declared !== MTRACK_BUNDLE_SCHEMA) {
    const family = declared.replace(/\.v\d+$/u, '');
    const hint = family === 'mtrack.result' || family === 'mtrack.viewer'
      ? `This connector implements ${MTRACK_RESULT_SCHEMA} and ${MTRACK_BUNDLE_SCHEMA} only; upgrade the connector to read ${declared}.`
      : `Expected "${MTRACK_RESULT_SCHEMA}" or "${MTRACK_BUNDLE_SCHEMA}".`;
    throw new Error(`${label} declares schema ${describeSchemaValue(declared)}. ${hint} (${path})`);
  }
  if (expected !== undefined && declared !== expected) {
    // Both schemas are individually valid, so this is not a corrupt file — it is
    // the right kind of document in the wrong place. When a caller writing two
    // outputs hits this, the overwhelmingly likely cause is that its two paths
    // named one file and the later write replaced the earlier one.
    throw new Error(
      `${label} should declare "${expected}" but declares "${declared}" (${path}). Nothing is wrong with the file itself; it is the wrong document for this path. If two output paths were given, check whether they are the same file — a symbolic or hard link, a case-insensitive volume, or two Unicode spellings of one name all make two paths one file, and then the second write replaces the first.`,
    );
  }

  assertSafeJsonValue(parsed, 'document');

  if (declared === MTRACK_RESULT_SCHEMA) {
    const result = validateResult(parsed, 'document');
    const computedResultId = computeResultIdentity(result, numberSources);
    const declaredResultId = result['result_id'];
    if (declaredResultId !== undefined && declaredResultId !== computedResultId) {
      throw new Error(
        `${label} declares result_id ${JSON.stringify(declaredResultId)}, but its scientific content computes to ${computedResultId}. The file may have been modified after it was written (${path}).`,
      );
    }
    return {
      raw: parsed,
      schema: declared,
      result,
      movie: null,
      computedResultId,
      numberSources,
      path,
      bytes,
      sha256,
    };
  }

  const result = validateResult(parsed['result'], 'document.result');
  const movie = validateMovie(parsed['movie'], 'document.movie', result);
  const computedResultId = computeResultIdentity(result, numberSources);
  const declaredResultId = result['result_id'];
  if (declaredResultId === undefined) {
    throw new Error(
      `${label} bundle has no result.result_id. Movie-bearing viewer bundles require a declared content identity so transport metadata cannot be stripped and reinterpreted as an unstrided timeline. Rebuild the bundle with the current mtrack writer (${path}).`,
    );
  }
  if (declaredResultId !== computedResultId) {
    throw new Error(
      `${label} bundle declares result_id ${JSON.stringify(declaredResultId)}, but its scientific content computes to ${computedResultId}. The bundle may combine stale or modified data (${path}).`,
    );
  }
  return {
    raw: parsed,
    schema: declared,
    result,
    movie,
    computedResultId,
    numberSources,
    path,
    bytes,
    sha256,
  };
}

function optionalString(value: unknown, maximum: number): string | null {
  if (typeof value !== 'string') return null;
  const cleaned = value.replace(/[\u0000-\u001f\u007f-\u009f]/gu, ' ').replace(/\s+/gu, ' ').trim();
  if (!cleaned) return null;
  return cleaned.length > maximum ? `${cleaned.slice(0, maximum - 1)}…` : cleaned;
}

function optionalNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function optionalInteger(value: unknown): number | null {
  const numeric = optionalNumber(value);
  if (numeric === null) return null;
  const rounded = Math.round(numeric);
  return rounded >= 0 ? rounded : null;
}

/** Flatten `result.summary` to a scalar map, one level of nesting deep. */
function projectSummary(summary: unknown): { values: Record<string, number>; truncated: boolean } {
  const values: Record<string, number> = {};
  if (!isPlainObject(summary)) return { values, truncated: false };
  let truncated = false;
  for (const [key, entry] of Object.entries(summary)) {
    if (key.length > 128) {
      truncated = true;
      continue;
    }
    if (typeof entry === 'number' && Number.isFinite(entry)) {
      if (Object.keys(values).length >= MTRACK_LIMITS.maxSummaryEntries) {
        truncated = true;
        break;
      }
      values[key] = entry;
      continue;
    }
    if (!isPlainObject(entry)) {
      if (entry !== null && entry !== undefined) truncated = true;
      continue;
    }
    for (const [childKey, childEntry] of Object.entries(entry)) {
      if (typeof childEntry !== 'number' || !Number.isFinite(childEntry)) continue;
      const flatKey = `${key}.${childKey}`;
      if (flatKey.length > 128) continue;
      if (Object.keys(values).length >= MTRACK_LIMITS.maxSummaryEntries) {
        truncated = true;
        break;
      }
      values[flatKey] = childEntry;
    }
  }
  return { values, truncated };
}

type CalibrationAxes = {
  readonly spatial: boolean;
  readonly temporal: boolean;
};

/**
 * Recover only calibration provenance the v1 document can actually prove.
 *
 * New writers put exact, identity-covered provenance on each source axis.
 * Legacy writers may have only aggregate source and/or QC status. Exact source
 * keys win after validation has reconciled every duplicate; aggregate
 * ``assumed`` with no axis evidence remains conservatively unknown.
 */
function calibratedAxes(
  source: Record<string, unknown>,
  qc: Record<string, unknown>,
  flags: readonly MtrackFlag[],
): CalibrationAxes {
  const aggregateSource = source['calibration_source'] as CalibrationSource;
  const flagged = flags.some(flag => flag.code === 'no_calibration');
  const pixelSource = optionalCalibrationSource(
    source['pixel_size_calibration_source'],
    'result.source.pixel_size_calibration_source',
  );
  const timeSource = optionalCalibrationSource(
    source['frame_interval_calibration_source'],
    'result.source.frame_interval_calibration_source',
  );
  const known = (status: unknown) =>
    status === 'metadata' || status === 'user' || status === 'provided';
  const axis = (
    sourceStatus: CalibrationSource | null,
    qcKey: 'pixel_size_calibration' | 'frame_interval_calibration',
  ) => {
    if (sourceStatus !== null) return sourceStatus !== 'assumed';
    if (
      (aggregateSource === 'metadata' || aggregateSource === 'user')
      && !flagged
    ) {
      return true;
    }
    if (aggregateSource === 'assumed') return known(qc[qcKey]);
    return false;
  };
  return {
    spatial: axis(pixelSource, 'pixel_size_calibration'),
    temporal: axis(timeSource, 'frame_interval_calibration'),
  };
}

/**
 * Infer which calibration axes a scalar summary key consumes from its unit
 * suffixes. The Python result contract uses `_um`, `_s`, and `_min`
 * consistently, including inside flattened `dynamics.*` keys. A quantity that
 * consumes both axes (for example `_um_min`) is withheld unless both are
 * calibrated. Dimensionless counts, frame counts, percentages, and fit scores
 * remain visible.
 */
function summaryMetricIsCalibrated(key: string, axes: CalibrationAxes): boolean {
  const normalized = key.toLowerCase();
  // Exponents remain measurements of the same axis: `_um2` is an area and
  // still requires spatial calibration. Lag-labelled quantities such as
  // `msd_at_1s_um2` additionally consume the temporal axis even though the
  // seconds token is embedded in the label rather than used as a suffix.
  const needsSpatial = /_um(?:\d+)?(?:[._]|$)/u.test(normalized);
  const needsTemporal = /_(?:s|min)(?:\d+)?(?:[._]|$)/u.test(normalized)
    || /_at_\d+(?:\.\d+)?s(?:[._]|$)/u.test(normalized);
  return (!needsSpatial || axes.spatial) && (!needsTemporal || axes.temporal);
}

/**
 * A flag message is evidence a reader quotes, so a cut one must say where the
 * rest is. Real Python messages reach about 1,000 characters and the bound is
 * 2,000, so this is a backstop; when it fires, the reader is pointed at the
 * exact JSON field instead of being left with an ellipsis.
 */
function flagMessage(value: unknown, index: number): string | null {
  const cleaned = optionalString(value, Number.MAX_SAFE_INTEGER);
  if (cleaned === null || cleaned.length <= MTRACK_LIMITS.maxFlagMessageChars) return cleaned;
  const pointer = ` … [message cut at ${MTRACK_LIMITS.maxFlagMessageChars} characters; the full text is qc.flags[${index}].message in the result document]`;
  return `${cleaned.slice(0, MTRACK_LIMITS.maxFlagMessageChars - pointer.length)}${pointer}`;
}

/**
 * Whether a reply shows each flag's opening sentence instead of its full
 * message. A full message can state the number a flag judged
 * (`implausible_speed` states the growth-rate median it found), so when either
 * rate is withheld or not measured no full message is printed. A result with
 * no `qc.trust` keeps the full messages.
 */
export { flagOpening, flagOpeningsSentence };

export function flagsShortenedBy(trust: MtrackTrust | null): boolean {
  return trust !== null
    && (!trustAllowsValue(trust.growth_rate.status) || !trustAllowsValue(trust.event_rates.status));
}

function projectFlags(qc: unknown, shorten = false): { flags: MtrackFlag[]; truncated: boolean } {
  const source = isPlainObject(qc) ? qc['flags'] : undefined;
  if (!Array.isArray(source)) return { flags: [], truncated: false };
  const flags: MtrackFlag[] = [];
  for (const [index, entry] of source.entries()) {
    if (flags.length >= MTRACK_LIMITS.maxFlags) return { flags, truncated: true };
    if (!isPlainObject(entry)) continue;
    const level = entry['level'];
    const code = optionalString(entry['code'], 128);
    const raw = entry['message'];
    const message = flagMessage(shorten && typeof raw === 'string' ? flagOpening(raw) : raw, index);
    if (!code || !message) continue;
    flags.push({
      level: level === 'error' || level === 'warn' ? level : 'info',
      code,
      message,
    });
  }
  return { flags, truncated: false };
}

/**
 * Use the growth-rate status when `qc.trust` is present. For results without it, use flag
 * levels so an error flag cannot accompany a pass.
 */
export function qcVerdict(
  flags: readonly MtrackFlag[],
  trust: MtrackTrust | null = null,
): 'pass' | 'warn' | 'fail' {
  if (trust !== null) {
    const status = trust.growth_rate.status;
    if (status === 'usable') return 'pass';
    if (status === 'usable_with_caveats') return 'warn';
    return 'fail';
  }
  if (flags.some(flag => flag.level === 'error')) return 'fail';
  if (flags.some(flag => flag.level === 'warn')) return 'warn';
  return 'pass';
}

/** Whether a quantity with this trust status may be printed at all. */
export function trustAllowsValue(status: MtrackTrustStatus): boolean {
  return status === 'usable' || status === 'usable_with_caveats';
}

/**
 * Controls a printed trust line or reason may not carry: C0 (newlines
 * included), DEL, C1, the bidirectional controls, and the Unicode line and
 * paragraph separators. Each becomes a space, so a line stays one line.
 */
const TRUST_TEXT_CONTROLS = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]/gu;

export function printableTrustText(value: string): string {
  return value.replace(TRUST_TEXT_CONTROLS, ' ').trim();
}

/**
 * A stored next step as a reply gives it. Results tracked before trust rules
 * revision 16 store, for a usable quantity, how to word the number ("quote the
 * median with its expected error and track count."), which names no action on
 * the data; the line before it already holds the median, its error and counts,
 * so that step is left out. Their withheld steps end "before quoting ...", which
 * is cut. Python reassesses such results itself.
 */
export function storedNextStep(value: string): string | null {
  const step = printableTrustText(value).replace(/ before quoting (?:this quantity|event rates)(?=\.?$)/u, '');
  return step === '' || /^quote\b/iu.test(step) ? null : step;
}

/** The words `mtrack.trust` writes after a quantity's name for each status. */
const TRUST_LINE_WORDS: Record<MtrackTrustStatus, string> = {
  usable: 'usable',
  usable_with_caveats: 'usable with caveats',
  withheld: 'withheld',
  not_measured: 'not measured',
};

/** The names `mtrack.trust` opens each quantity's line with; the first is the connector's own. */
const TRUST_LINE_NAMES = {
  growth_rate: ['Growth rate'],
  event_rates: ['Event rates', 'Comet-disappearance rates', 'Catastrophe and rescue rates', 'Catastrophe frequency from comet endings', 'Comet disappearance rate'],
  shrinkage_rate: ['Shrinkage rate'],
} as const;

/**
 * A trust line as printed. Python opens every line with the quantity's name
 * and its status words (`Growth rate withheld: …`). A line that does not open
 * that way contradicts its own status, or was written by hand, so the
 * connector prints its own short line (`Growth rate: withheld.`) instead.
 */
export function checkedTrustLine(
  quantity: keyof typeof TRUST_LINE_NAMES,
  status: MtrackTrustStatus,
  line: string,
): string {
  const printable = printableTrustText(line);
  const words = TRUST_LINE_WORDS[status];
  const names: readonly string[] = TRUST_LINE_NAMES[quantity];
  if (names.some(name => printable.startsWith(`${name} ${words}:`))) return printable;
  return `${names[0]}: ${words}.`;
}

/**
 * Read `qc.trust` as Python wrote it. Absent (or null) means the result
 * predates it. A block that is present but not in the documented shape is
 * refused rather than guessed at: it decides which numbers this reply may
 * print, and a misread block could print a withheld rate. Text fields longer
 * than the schema's bound are cut, never refused; nothing is quoted from the
 * file in the refusal. Controls in a line or reason become spaces, and a line
 * that does not open with its quantity's name and status words is replaced
 * by the connector's own (`checkedTrustLine`).
 */
export function projectTrust(qc: unknown): MtrackTrust | null {
  if (!isPlainObject(qc)) return null;
  const raw = qc['trust'];
  if (raw === undefined || raw === null) return null;
  const clip = (value: unknown, maximum: number): unknown => (
    typeof value === 'string' && value.length > maximum ? `${value.slice(0, maximum - 1)}…` : value
  );
  const reasons = (value: unknown): unknown => (
    Array.isArray(value)
      ? value.slice(0, 32).map(reason => (
          isPlainObject(reason)
            ? { code: reason['code'], source: reason['source'], reason: clip(reason['reason'], 2000) }
            : reason
        ))
      : value
  );
  const quantity = (value: unknown): unknown => (
    isPlainObject(value)
      ? {
          status: value['status'],
          blocking: reasons(value['blocking']),
          caveats: reasons(value['caveats']),
          line: clip(value['line'], 2000),
          ...(value['next_step'] === undefined || value['next_step'] === '' ? {} : { next_step: clip(value['next_step'], 2000) }),
        }
      : value
  );
  const candidate = isPlainObject(raw)
    ? {
        growth_rate: quantity(raw['growth_rate']),
        event_rates: quantity(raw['event_rates']),
        // Labelled tips only (Python writes it when the marker is not comets).
        ...(raw['shrinkage_rate'] === undefined || raw['shrinkage_rate'] === null ? {} : { shrinkage_rate: quantity(raw['shrinkage_rate']) }),
        routine_notes: Array.isArray(raw['routine_notes'])
          ? raw['routine_notes'].slice(0, 64)
          : raw['routine_notes'],
      }
    : raw;
  const parsed = mtrackTrustSchema.safeParse(candidate);
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    const where = issue === undefined || issue.path.length === 0
      ? ''
      : ` at ${issue.path.map(part => String(part)).join('.')}`;
    throw new Error(
      `result.qc.trust is not in the shape docs/CONTRACT.md documents${where}. `
      + 'The connector reads it to decide which numbers it may report, so it refuses the file rather than guess. '
      + 'Track the movie again with this mtrack to write a fresh result.',
    );
  }
  const printed = (name: keyof typeof TRUST_LINE_NAMES, value: NonNullable<MtrackTrust['shrinkage_rate']>) => {
    const reasons = (list: typeof value.blocking) => list.map(entry => ({
      ...entry,
      reason: printableTrustText(entry.reason) || 'No printable reason was recorded.',
    }));
    return {
      status: value.status,
      blocking: reasons(value.blocking),
      caveats: reasons(value.caveats),
      line: checkedTrustLine(name, value.status, value.line),
      ...(value.next_step === undefined || storedNextStep(value.next_step) === null ? {} : { next_step: storedNextStep(value.next_step)! }),
    };
  };
  return {
    growth_rate: printed('growth_rate', parsed.data.growth_rate),
    event_rates: printed('event_rates', parsed.data.event_rates),
    ...(parsed.data.shrinkage_rate === undefined ? {} : { shrinkage_rate: printed('shrinkage_rate', parsed.data.shrinkage_rate) }),
    routine_notes: parsed.data.routine_notes.map(printableTrustText).filter(note => note !== ''),
  };
}

/**
 * Summary keys each trust quantity governs. A rate whose status is not usable
 * is dropped from structured content as well as from text: an assistant reads
 * both. The result file keeps the value (docs/CONTRACT.md: withholding governs
 * what a surface prints, not what is stored).
 *
 * - `growth_rate` covers the growth and shrink rates and dynamicity, which is
 *   built from the same fitted phases.
 * - The path speeds rest on the same tracks. The command line prints them only
 *   when no rate was fitted, and never beside a withheld rate, so they are
 *   dropped when the growth rate is withheld.
 * - `event_rates` covers catastrophe and rescue estimates, including the comet
 *   disappearance estimates stored under `catastrophe_freq_*`, and the time
 *   in each state (`percent_time`), which is built from the same phase calls.
 */
const GROWTH_TRUST_KEYS = new Set(['growth_rate_um_min', 'shrink_rate_um_min', 'dynamicity_um_min']);
const PATH_SPEED_KEYS = new Set(['median_path_speed_um_min', 'median_speed_um_min', 'mean_speed_um_min']);
const EVENT_TRUST_KEYS = new Set([
  'catastrophe_freq_per_min',
  'catastrophe_freq_per_um',
  'rescue_freq_per_min',
  'rescue_freq_per_um',
  'percent_time',
]);

export function summaryMetricIsTrusted(key: string, trust: MtrackTrust | null): boolean {
  if (trust === null) return true;
  const head = key.split('.')[0] ?? key;
  if (head === 'shrink_rate_um_min' && trust.shrinkage_rate !== undefined) return trustAllowsValue(trust.shrinkage_rate.status);
  if (GROWTH_TRUST_KEYS.has(head)) return trustAllowsValue(trust.growth_rate.status);
  if (PATH_SPEED_KEYS.has(head)) return trust.growth_rate.status !== 'withheld';
  if (EVENT_TRUST_KEYS.has(head)) return trustAllowsValue(trust.event_rates.status);
  return true;
}

/** Source-file frame numbers, never relabel the local track frame index as a source frame. */
function sourceFrameWindow(params: Record<string, unknown>): {
  firstFrame?: number; lastFrame?: number; sourceNFrames?: number;
} {
  const load = isPlainObject(params['load']) ? params['load'] : {};
  const indices = load['source_frame_indices'];
  const total = optionalInteger(load['source_n_frames']);
  if (!Array.isArray(indices) || indices.length === 0 || total === null) return {};
  if (!indices.every((frame, index) => Number.isSafeInteger(frame) && frame >= 0 && frame < total
      && (index === 0 || frame === indices[index - 1] + 1))) return {};
  return { firstFrame: Number(indices[0]), lastFrame: Number(indices.at(-1)), sourceNFrames: total };
}

function countSegments(tracks: unknown): number | null {
  if (!Array.isArray(tracks)) return null;
  let total = 0;
  let sawSegments = false;
  for (const track of tracks) {
    if (!isPlainObject(track)) continue;
    const segments = track['segments'];
    if (!Array.isArray(segments)) continue;
    sawSegments = true;
    if (track['status'] === 'rejected') continue;
    total += segments.length;
  }
  return sawSegments ? total : null;
}

function driftPair(qc: unknown): [number, number] | null {
  const drift = isPlainObject(qc) ? qc['drift_px_per_frame'] : undefined;
  if (!Array.isArray(drift) || drift.length !== 2) return null;
  const dy = optionalNumber(drift[0]);
  const dx = optionalNumber(drift[1]);
  return dy === null || dx === null ? null : [dy, dx];
}

/**
 * The speed band `implausible_speed` was checked against: `qc.assay`, its
 * `qc.assay_label` and its `qc.plausible_growth_um_min` range. All three are
 * left out when the result records no assay, as results written before QC
 * recorded one do not. The range is null when Python wrote null, which it does
 * when the run lacks either calibration axis and so measured no speed in µm/min.
 */
function projectAssay(qc: unknown): {
  assay?: string;
  assayLabel?: string;
  plausibleGrowthUmMin?: [number, number] | null;
} {
  const assay = isPlainObject(qc) ? optionalString(qc['assay'], 64) : null;
  if (!isPlainObject(qc) || assay === null) return {};
  const label = optionalString(qc['assay_label'], 200);
  const range = qc['plausible_growth_um_min'];
  const low = Array.isArray(range) && range.length === 2 ? optionalNumber(range[0]) : null;
  const high = Array.isArray(range) && range.length === 2 ? optionalNumber(range[1]) : null;
  return {
    assay,
    ...(label === null ? {} : { assayLabel: label }),
    plausibleGrowthUmMin: low === null || high === null ? null : [low, high],
  };
}

function projectExecutionReceipt(params: unknown): unknown | undefined {
  const source = isPlainObject(params) && isPlainObject(params['execution'])
    ? params['execution']
    : null;
  if (source === null) return undefined;
  const rawDependencies = isPlainObject(source['dependencies'])
    ? source['dependencies']
    : {};
  const dependency = (name: string): string | null => (
    rawDependencies[name] === null ? null : optionalString(rawDependencies[name], 64)
  );
  return mtrackExecutionReceiptSchema.parse({
    semantic_version: optionalString(source['semantic_version'], 64),
    source_revision: source['source_revision'] === null
      ? null
      : optionalString(source['source_revision'], 40),
    source_dirty: source['source_dirty'] === null ? null : source['source_dirty'],
    source_tree_sha256: optionalString(source['source_tree_sha256'], 64),
    python_version: optionalString(source['python_version'], 64),
    platform: optionalString(source['platform'], 512),
    implementation: optionalString(source['implementation'], 64),
    dependencies: {
      numpy: dependency('numpy'),
      scipy: dependency('scipy'),
      pandas: dependency('pandas'),
      'scikit-image': dependency('scikit-image'),
      tifffile: dependency('tifffile'),
      imageio: dependency('imageio'),
      pillow: dependency('pillow'),
    },
    parameter_profile_sha256: optionalString(
      source['parameter_profile_sha256'], 64,
    ),
  });
}

function projectMeasurementContract(params: unknown): unknown | undefined {
  const source = isPlainObject(params) && isPlainObject(params['measurement_contract'])
    ? params['measurement_contract']
    : null;
  if (source === null) return undefined;
  const direction = source['growth_direction_yx'];
  return mtrackMeasurementContractSchema.parse({
    markerMode: source['marker_mode'],
    detectorMethod: source['detector_method'],
    coordinateSource: source['coordinate_source'],
    coordinateSourceUsed: source['coordinate_source_used'] ?? null,
    projection: source['projection'],
    orientationSource: source['orientation_source'],
    growthDirectionYX: direction === null ? null : direction,
    dynamicsStatus: source['dynamics_status'],
  });
}

/**
 * External detections and a region of interest, each of which changes what
 * every count in the result describes. Read from `params.detect`, `params.roi`
 * and `summary.analysis_region` (CONTRACT.md §1, "Supplied analysis inputs").
 * Absent when the run used neither. A malformed carrier degrades a field to
 * null rather than refusing the document, because the scope sentence must
 * still be stated. An external source without a usable detector name is left
 * out rather than given an invented one; its detection_quality_unassessed QC
 * flag still carries the warning.
 */
function projectAnalysisInputs(
  params: Record<string, unknown>,
  summary: Record<string, unknown>,
  spatialCalibrated: boolean,
): unknown | undefined {
  const detect = isPlainObject(params['detect']) ? params['detect'] : null;
  let detections: Record<string, unknown> | null = null;
  if (detect !== null && detect['source'] === 'external') {
    const detector = isPlainObject(detect['detector']) ? detect['detector'] : {};
    const name = typeof detector['name'] === 'string' ? detector['name'] : detect['method'];
    if (typeof name === 'string' && EXTERNAL_DETECTOR_NAME_PATTERN.test(name)) {
      const file = isPlainObject(detect['detections_file']) ? detect['detections_file'] : null;
      const digest = file !== null && typeof file['sha256'] === 'string'
        && /^[a-f0-9]{64}$/u.test(file['sha256'])
        ? file['sha256']
        : null;
      detections = {
        source: 'external',
        detectorName: name,
        detectorVersion: optionalString(detector['version'], 200),
        detectorCheckpoint: optionalString(detector['checkpoint'], 200),
        detectionsFilename: file === null ? null : optionalString(file['filename'], 1024),
        detectionsFileSha256: digest,
        nRowsSupplied: optionalInteger(detect['n_rows_supplied']),
      };
    }
  }
  const roi = isPlainObject(params['roi']) ? params['roi'] : null;
  const area = isPlainObject(summary['analysis_region']) ? summary['analysis_region'] : null;
  let region: Record<string, unknown> | null = null;
  if (roi !== null || (area !== null && area['kind'] === 'roi')) {
    const shapes = Array.isArray(roi?.['shapes'])
      ? (roi['shapes'] as unknown[])
          .filter((shape): shape is 'rectangle' | 'polygon' => shape === 'rectangle' || shape === 'polygon')
          .slice(0, 64)
      : [];
    const nonnegative = (value: unknown): number | null => {
      const numeric = optionalNumber(value);
      return numeric === null || numeric < 0 ? null : numeric;
    };
    region = {
      kind: 'roi',
      nPolygons: optionalInteger(area?.['n_polygons'])
        ?? (Array.isArray(roi?.['polygons_yx']) ? (roi['polygons_yx'] as unknown[]).length : null),
      shapes,
      areaPx2: nonnegative(area?.['area_px2']),
      areaUm2: spatialCalibrated ? nonnegative(area?.['area_um2']) : null,
      fieldAreaPx2: nonnegative(area?.['field_area_px2']),
      fractionOfField: nonnegative(area?.['fraction_of_field']),
      nDetectionsBeforeRoi: optionalInteger(roi?.['n_detections_before_roi']),
      nDetectionsOutsideRoi: optionalInteger(roi?.['n_detections_outside_roi']),
    };
  }
  if (detections === null && region === null) return undefined;
  return mtrackAnalysisInputsSchema.parse({ detections, region });
}

function projectPathSpeedReport(qc: Record<string, unknown>): unknown | undefined {
  const raw = qc['path_speed_report'];
  if (!isPlainObject(raw)) return undefined;
  return mtrackPathSpeedReportSchema.parse({
    rawMedianUmMin: raw['raw_median_um_min'],
    reportableMedianUmMin: raw['reportable_median_um_min'],
    nTracksConsidered: raw['n_tracks_considered'],
    nTracksEligible: raw['n_tracks_eligible'],
    nTracksExcluded: raw['n_tracks_excluded'],
    nTracksUnavailable: raw['n_tracks_unavailable'],
    exclusionReason: raw['exclusion_reason'],
    populationScope: raw['population_scope'],
  });
}

/** Project a parsed document down to the bounded `structuredContent` shape. */
export function projectDocument(document: ParsedMtrackDocument): MtrackDocumentSummary {
  const { result } = document;
  const source = isPlainObject(result['source']) ? result['source'] : {};
  const qc = isPlainObject(result['qc']) ? result['qc'] : {};
  const summaryObject = isPlainObject(result['summary']) ? result['summary'] : {};
  const trust = projectTrust(qc);
  const flagsShortened = flagsShortenedBy(trust);
  const { flags, truncated: flagsTruncated } = projectFlags(qc, flagsShortened);
  const axes = calibratedAxes(source, qc, flags);
  const projectedSummary = projectSummary(summaryObject);
  const summary = Object.fromEntries(
    Object.entries(projectedSummary.values)
      .filter(([key]) => summaryMetricIsCalibrated(key, axes))
      .filter(([key]) => summaryMetricIsTrusted(key, trust)),
  );
  // The path-speed receipt carries speeds from the same tracks; see PATH_SPEED_KEYS.
  const pathSpeedReport = trust !== null && trust.growth_rate.status === 'withheld'
    ? undefined
    : projectPathSpeedReport(qc);
  const tracks = result['tracks'];
  const detections = result['detections'];
  const params = isPlainObject(result['params']) ? result['params'] : {};
  const analysisInputs = projectAnalysisInputs(params, summaryObject, axes.spatial);

  return mtrackDocumentSchema.parse({
    schema: document.schema,
    mtrackVersion: optionalString(result['mtrack_version'], 64),
    generatedAt: optionalString(result['generated_at'], 64),
    resultId: document.computedResultId,
    path: document.path,
    bytes: document.bytes,
    sha256: document.sha256,
    source: {
      filename: optionalString(source['filename'], 1024),
      path: optionalString(source['path'], 4096),
      nFrames: optionalInteger(source['n_frames']),
      ...sourceFrameWindow(params),
      heightPx: optionalInteger(source['height_px']),
      widthPx: optionalInteger(source['width_px']),
      channel: optionalNumber(source['channel']) === null ? null : Math.round(Number(source['channel'])),
      zReduction: optionalZReduction(
        source['z_reduction'],
        'result.source.z_reduction',
      ),
      axesOverride: optionalAxesOverride(
        source['axes_override'],
        'result.source.axes_override',
      ),
      rawAxes: optionalAxesOverride(
        source['raw_axes'],
        'result.source.raw_axes',
      ),
      effectiveAxes: optionalAxesOverride(
        source['effective_axes'],
        'result.source.effective_axes',
      ),
      axisInterpretationSource: optionalAxisInterpretationSource(
        source['axis_interpretation_source'],
        'result.source.axis_interpretation_source',
      ),
      pixelSizeUm: axes.spatial ? optionalNumber(source['pixel_size_um']) : null,
      frameIntervalS: axes.temporal ? optionalNumber(source['frame_interval_s']) : null,
      calibrationSource: optionalString(source['calibration_source'], 64),
      pixelSizeCalibrationSource: optionalCalibrationSource(
        source['pixel_size_calibration_source'],
        'result.source.pixel_size_calibration_source',
      ),
      frameIntervalCalibrationSource: optionalCalibrationSource(
        source['frame_interval_calibration_source'],
        'result.source.frame_interval_calibration_source',
      ),
    },
    counts: {
      nDetections: optionalInteger(summaryObject['n_detections'])
        ?? (Array.isArray(detections) ? detections.length : null),
      nTracks: optionalInteger(summaryObject['n_tracks'])
        ?? (Array.isArray(tracks) ? tracks.length : null),
      nTracksAnalysed: optionalInteger(summaryObject['n_tracks_analysed']),
      nSegments: countSegments(tracks),
    },
    summary,
    summaryTruncated: projectedSummary.truncated,
    qc: {
      verdict: qcVerdict(flags, trust),
      trust,
      flags,
      flagsTruncated,
      ...(flagsShortened && flags.length > 0 ? { flagsNote: flagOpeningsSentence('the result file') } : {}),
      meanSnr: optionalNumber(qc['mean_snr']),
      linkingDistancePx: optionalNumber(qc['linking_distance_px']),
      linkingDistanceUm: axes.spatial ? optionalNumber(qc['linking_distance_um']) : null,
      // What that distance gates. Absent in documents written before the Python
      // QC layer recorded it, which is why every one of these degrades to null
      // rather than to a default: the connector must not name a gate type the
      // file never claimed.
      linkingMethod: optionalString(qc['linking_method'], 64),
      linkingGateType: optionalString(qc['linking_gate_type'], 64),
      effectiveLinkingDistancePx: optionalNumber(qc['effective_linking_distance_px']),
      effectiveLinkingGate: optionalString(qc['effective_linking_gate'], 512),
      fractionTracksLt5Frames: optionalNumber(qc['fraction_tracks_lt_5_frames']),
      driftPxPerFrame: driftPair(qc),
      ...projectAssay(qc),
      ...(pathSpeedReport === undefined ? {} : { pathSpeedReport }),
    },
    ...(projectExecutionReceipt(params) === undefined
      ? {}
      : { execution: projectExecutionReceipt(params) }),
    ...(projectMeasurementContract(params) === undefined
      ? {}
      : { measurementContract: projectMeasurementContract(params) }),
    ...(analysisInputs === undefined ? {} : { analysisInputs }),
  });
}

/**
 * The `mtrack.viewer.v1` object the MCP App receives.
 *
 * A result file has no imagery, so `movie` is `null` and the viewer renders
 * tracks, plots, and tables over an empty image layer. That is a deliberate
 * relaxation of `docs/CONTRACT.md` §2, which requires `movie`; it is documented
 * in `connector/README.md` and in the viewer's mount contract.
 */
export function toViewerBundle(document: ParsedMtrackDocument): Record<string, unknown> {
  const sources = document.numberSources;
  // Both spreads below build a NEW object, and number tokens are keyed by
  // object identity, so the copy inherits none of them. Nested values keep
  // their identity and are unaffected; it is the DIRECT numeric children of
  // these two objects that would silently lose their spelling. Left unhandled
  // that produces the worst possible failure — a bundle that renders correctly
  // whenever every top-level number happens to be nested one level deeper, and
  // dies when one is not.
  const result = { ...document.result, result_id: document.computedResultId };
  const resultSources = sources.get(document.result);
  if (resultSources) sources.set(result, resultSources);

  if (document.schema === MTRACK_BUNDLE_SCHEMA) {
    const bundle = { ...document.raw, result };
    const rawSources = sources.get(document.raw);
    if (rawSources) sources.set(bundle, rawSources);
    rememberBundleSources(bundle, sources);
    return bundle;
  }
  const bundle = { schema: MTRACK_BUNDLE_SCHEMA, result, movie: null };
  rememberBundleSources(bundle, sources);
  return bundle;
}

/**
 * Which movie a document says it came from, and when.
 *
 * Read off the raw parsed document rather than the projection, so that proving
 * provenance never becomes a reason to widen what `projectDocument` lets through
 * to a model's context. `sha256` is the movie's content digest, which the
 * pipeline computed while it had the file open — comparing it costs nothing here,
 * where re-hashing a 2 GB stack would cost minutes.
 */
export function documentProvenance(document: ParsedMtrackDocument): {
  moviePath: string | null;
  movieSha256: string | null;
} {
  const source = isPlainObject(document.result['source']) ? document.result['source'] : {};
  const sha = source['sha256'];
  return {
    moviePath: optionalString(source['path'], 4096),
    movieSha256: typeof sha === 'string' && /^[0-9a-f]{64}$/u.test(sha) ? sha : null,
  };
}

/** Frame count declared by a bundle's `movie`, when it has one. */
export function movieFrameCount(document: ParsedMtrackDocument): number | null {
  return document.movie ? optionalInteger(document.movie['n_frames']) : null;
}

export type ResultViewerPairing =
  | { readonly kind: 'same-result' }
  | { readonly kind: 'validated-strided-display'; readonly frameStride: number }
  | { readonly kind: 'mismatch' };

/**
 * Prove that a viewer bundle belongs beside an archival result.
 *
 * Most bundles carry the same scientific identity. A temporally strided bundle
 * is deliberately a different display result because its source frame count,
 * point frames, segments and QC were adapted. That derivative is accepted only
 * when its transport metadata names the exact validated source identity and its
 * source/encoded frame accounting closes.
 */
export function resultViewerPairing(
  resultDocument: ParsedMtrackDocument,
  bundleDocument: ParsedMtrackDocument,
): ResultViewerPairing {
  if (resultDocument.computedResultId === bundleDocument.computedResultId) {
    return { kind: 'same-result' };
  }
  if (bundleDocument.schema !== MTRACK_BUNDLE_SCHEMA || bundleDocument.movie === null) {
    return { kind: 'mismatch' };
  }
  const params = isPlainObject(bundleDocument.result['params']) ? bundleDocument.result['params'] : null;
  const viewer = params && isPlainObject(params['viewer']) ? params['viewer'] : null;
  if (!viewer) return { kind: 'mismatch' };
  const frameStride = viewer['frame_stride'];
  const sourceResultId = viewer['source_result_id'];
  const sourceFrames = viewer['n_source_frames'];
  const encodedFrames = viewer['n_encoded_frames'];
  const resultSource = isPlainObject(resultDocument.result['source']) ? resultDocument.result['source'] : null;
  const bundleSource = isPlainObject(bundleDocument.result['source']) ? bundleDocument.result['source'] : null;
  if (
    typeof frameStride !== 'number'
    || !Number.isSafeInteger(frameStride)
    || frameStride <= 1
    || sourceResultId !== resultDocument.computedResultId
    || sourceFrames !== resultSource?.['n_frames']
    || encodedFrames !== bundleSource?.['n_frames']
    || encodedFrames !== bundleDocument.movie['n_frames']
    || Math.ceil(Number(sourceFrames) / frameStride) !== encodedFrames
  ) {
    return { kind: 'mismatch' };
  }
  return { kind: 'validated-strided-display', frameStride };
}

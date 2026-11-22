/**
 * Strict reader for `mtrack.kymograph.v1`.
 *
 * Kymograph records contain base64 float32 matrices and a projection PNG. They
 * are never projected wholesale into a tool result, but the connector still
 * verifies every byte before returning the HTML that displays it. In
 * particular, shape and byte counts are checked before decoding, then the
 * decoded bytes are checked against their declared SHA-256 digests.
 */

import { createHash } from 'node:crypto';
import { lstatSync, readFileSync } from 'node:fs';

import { z } from 'zod';

import { mtrackExecutionReceiptSchema } from './contracts.js';
import { parseJsonText } from './json-text.js';
import { MTRACK_LIMITS, describeBytes } from './limits.js';
import { isUtcIso8601Timestamp } from './timestamp.js';

export const MTRACK_KYMOGRAPH_RECORD_SCHEMA = 'mtrack.kymograph.v1' as const;

const digestSchema = z.string().regex(/^sha256:[a-f0-9]{64}$/u);
const MAX_INSET_MOVIE_BYTES = 2 * 1024 * 1024;
const INSET_MOVIE_LONG_SIDE_PX = 192;
const calibrationSourceSchema = z.enum(['metadata', 'user', 'assumed']);
const finiteNumber = z.number().finite();
const positiveFinite = finiteNumber.positive();
const nonnegativeFinite = finiteNumber.nonnegative();
const zReductionSchema = z.union([
  z.null(),
  z.enum(['max', 'mean', 'middle']),
  z.number().int().nonnegative(),
]);
const axesOverrideSchema = z.union([
  z.null(),
  z.string()
    .min(1)
    .max(64)
    .regex(/^[A-Z]+$/u)
    .refine(
      value => [...value].filter(axis => axis === 'Y').length === 1
        && [...value].filter(axis => axis === 'X').length === 1,
      { message: 'must contain exactly one Y and one X axis' },
    )
    .refine(
      value => [...new Set(value)].every(
        axis => axis === 'Q' || value.indexOf(axis) === value.lastIndexOf(axis),
      ),
      { message: 'only the unknown-axis label Q may repeat' },
    ),
]);
const coordinateSchema = z.tuple([finiteNumber, finiteNumber]);
const flagSchema = z.object({
  level: z.enum(['info', 'warn', 'error']),
  code: z.string().min(1).max(128),
  message: z.string().min(1).max(2000),
}).strict();

const axisSchema = z.object({
  unit: z.enum(['µm', 'px', 's', 'frame']),
  physical: z.boolean(),
  values: z.array(nonnegativeFinite).max(MTRACK_LIMITS.maxKymographCellsPerRoi),
}).strict();

const samplingSchema = z.object({
  frame_indices: z.array(z.number().int().nonnegative())
    .min(1)
    .max(MTRACK_LIMITS.maxKymographCellsPerRoi),
  interpolation: z.enum(['nearest', 'linear', 'cubic']),
  reduce: z.enum(['mean', 'max', 'sum']),
  shape: z.tuple([z.number().int().positive(), z.number().int().min(2)]),
  dtype: z.literal('float32-le'),
  byte_count: z.number().int().positive().max(MTRACK_LIMITS.maxKymographDecodedBytes),
  data_base64: z.string().min(4).max(MTRACK_LIMITS.maxInputBytes),
  intensity_sha256: digestSchema,
  display: z.object({
    lo: finiteNumber,
    hi: finiteNumber,
    invert: z.boolean(),
  }).strict(),
}).strict();

const pixelEdge = z.number().int().nonnegative();
const insetMovieSchema = z.object({
  bounds_yx: z.tuple([pixelEdge, pixelEdge, pixelEdge, pixelEdge]),
  width_px: z.number().int().positive().max(INSET_MOVIE_LONG_SIDE_PX),
  height_px: z.number().int().positive().max(INSET_MOVIE_LONG_SIDE_PX),
  row_stride: z.number().int().positive(),
  data_base64: z.string().min(4).max(Math.ceil(MAX_INSET_MOVIE_BYTES / 3) * 4),
  sha256: digestSchema,
}).strict();

const roiSchema = z.object({
  id: z.number().int().nonnegative(),
  label: z.string().min(1).max(256),
  mark_name: z.string().min(1).max(64).refine(name => !/[\s·\p{Cc}\p{Cf}\p{Cs}]/u.test(name)).optional(),
  source: z.enum(['manual', 'track_axis', 'auto_ridge']),
  review_status: z.enum(['proposed', 'accepted', 'rejected']),
  source_track_id: z.number().int().nonnegative().nullable(),
  vertices_yx: z.array(coordinateSchema)
    .min(2)
    .max(MTRACK_LIMITS.maxKymographVerticesPerRoi),
  coords_yx: z.array(coordinateSchema)
    .min(2)
    .max(MTRACK_LIMITS.maxKymographCellsPerRoi),
  width_px: positiveFinite,
  step_px: positiveFinite,
  length_px: positiveFinite,
  growth_direction: z.enum(['start_to_end', 'end_to_start', 'unknown']),
  direction_source: z.enum(['track_motion', 'reviewer', 'unknown']),
  sampling: samplingSchema,
  inset_movie: insetMovieSchema.optional(),
  axes: z.object({
    distance: axisSchema,
    time: axisSchema,
  }).strict(),
}).strict();

const nullableFinite = finiteNumber.nullable();
const rateSchema = z.object({
  value: finiteNumber,
  unit: z.enum(['µm/min', 'µm/frame', 'px/min', 'px/frame']),
}).strict();
const measurementEndpointSchema = z.object({
  row: nonnegativeFinite,
  column: nonnegativeFinite,
  frame: nonnegativeFinite,
  distance_px: nonnegativeFinite,
  distance_um: nullableFinite,
  time_s: nullableFinite,
}).strict();
const measurementSchema = z.object({
  id: z.string().min(1).max(256),
  roi_id: z.number().int().nonnegative(),
  source: z.literal('python'),
  classification: z.enum(['unclassified', 'growth', 'pause', 'shrink']),
  classification_note: z.string().max(2000),
  start: measurementEndpointSchema,
  end: measurementEndpointSchema,
  elapsed_frames: positiveFinite,
  duration_s: nullableFinite,
  distance_px: finiteNumber,
  distance_um: nullableFinite,
  slope_px_per_frame: finiteNumber,
  speed_um_min: nullableFinite,
  rate: rateSchema,
  growth_axis_slope_px_per_frame: nullableFinite,
  growth_axis_speed_um_min: nullableFinite,
  growth_axis_rate: rateSchema.nullable(),
}).strict();

// Automatic streak measurements (optional; Python `auto_measure`). Python
// validates the arithmetic; this reader bounds the shape and hashes it.
const autoRateUnitSchema = z.enum(['µm/min', 'µm/frame', 'px/min', 'px/frame']);
const autoSegmentSchema = z.object({
  id: z.string().min(1).max(256),
  roi_id: z.number().int().nonnegative(),
  status: z.enum(['auto', 'accepted', 'rejected']),
  classification: z.enum(['growth', 'unclassified']),
  start: measurementEndpointSchema,
  end: measurementEndpointSchema,
  n_points: z.number().int().nonnegative(),
  elapsed_frames: positiveFinite,
  distance_px: finiteNumber,
  slope_px_per_frame: finiteNumber,
  slope_se_px_per_frame: nonnegativeFinite,
  speed_um_min: nullableFinite,
  speed_se_um_min: nullableFinite,
  rate: z.object({
    value: nonnegativeFinite,
    se: nonnegativeFinite,
    unit: autoRateUnitSchema,
  }).strict(),
  quality: z.object({
    score: nonnegativeFinite,
    rows: z.number().int().nonnegative(),
    displacement_px: nonnegativeFinite,
    rms_px: nonnegativeFinite,
    snr: finiteNumber,
    slope_t: nonnegativeFinite,
    passes: z.boolean(),
    reason: z.string().max(500).nullable(),
  }).strict(),
}).strict();
const autoCrossCheckSchema = z.object({
  track_id: z.number().int().nonnegative(),
  segment_ids: z.array(z.string().min(1).max(256)).max(400),
  kymograph_rate: nullableFinite,
  tracker_rate: nullableFinite,
  difference: nullableFinite,
  unit: autoRateUnitSchema,
  reason: z.string().max(500).nullable(),
}).strict();
// Streaks found on a line but not measured, grouped by reason (Python
// kymograph.LEFT_OUT_GROUPS). Optional: records before them lack the counts.
const leftOutSchema = z.array(z.object({
  code: z.string().min(1).max(32),
  reason: z.string().min(1).max(500),
  n: z.number().int().nonnegative(),
}).strict()).max(16);
// Where each line runs (Python kymo_lines.placements).
const autoLineSchema = z.object({
  roi_id: z.number().int().nonnegative(),
  letter: z.string().min(1).max(64),
  method: z.enum(['comet_traffic', 'image_ridge', 'track', 'given']),
  start_yx: coordinateSchema,
  end_yx: coordinateSchema,
  length_px: nonnegativeFinite,
  length_um: nonnegativeFinite.nullable(),
  heading: z.string().min(1).max(64),
  start_at_cell_body: z.boolean(),
  outward: z.boolean(),
  start_from_cell_body_um: nonnegativeFinite.nullable(),
  end_from_cell_body_um: nonnegativeFinite.nullable(),
  tracks_along: z.number().int().nonnegative().nullable(),
  tracks_start_to_end: z.number().int().nonnegative().nullable(),
  tracks_end_to_start: z.number().int().nonnegative().nullable(),
  where: z.string().min(1).max(500),
}).strict();
const autoCellBodySchema = z.object({
  centre_yx: coordinateSchema,
  radius_px: nonnegativeFinite,
  radius_um: nonnegativeFinite.nullable(),
  source: z.string().min(1).max(200),
}).strict();
const autoTrackChoiceSchema = z.object({
  track_id: z.number().int().nonnegative(),
  rule: z.string().min(1).max(1000),
  alternatives: z.array(z.object({
    track_id: z.number().int().nonnegative(),
    length_um: nonnegativeFinite.nullable(),
    duration_s: nonnegativeFinite.nullable(),
    n_points: z.number().int().nonnegative(),
    straightness: nonnegativeFinite,
  }).strict()).max(8),
}).strict();
const autoMeasurementsSchema = z.object({
  method: z.string().min(1).max(128),
  // Settings for display and provenance. Python records numbers, short
  // strings, flags (consensus_recall), the seeded piece ids
  // (seeded_segment_ids) and one detail line per seeded ROI (seed_details).
  params: z.record(z.string().max(64), z.union([
    finiteNumber,
    z.string().max(128),
    z.boolean(),
    z.array(z.string().min(1).max(256)).max(400 * MTRACK_LIMITS.maxKymographRois),
    z.record(z.string().max(16), z.string().max(4000)),
  ])),
  segments: z.array(autoSegmentSchema).max(400 * MTRACK_LIMITS.maxKymographRois),
  rois: z.array(z.object({
    roi_id: z.number().int().nonnegative(),
    status: z.enum(['measured', 'no_streak']),
    reason: z.string().max(500).nullable(),
    n_segments: z.number().int().nonnegative(),
    median_rate: nullableFinite,
    // Under 5 streaks: "Too few for a rate: ...", the stored median is not a rate.
    note: z.string().max(200).optional(),
    cross_check: autoCrossCheckSchema.nullable(),
    n_found: z.number().int().nonnegative().optional(),
    n_measured: z.number().int().nonnegative().optional(),
    n_left_out: z.number().int().nonnegative().optional(),
    left_out: leftOutSchema.optional(),
    n_start_to_end: z.number().int().nonnegative().optional(),
    n_end_to_start: z.number().int().nonnegative().optional(),
  }).strict()).max(MTRACK_LIMITS.maxKymographRois),
  pooled: z.object({
    n_segments: z.number().int().nonnegative(),
    n_rois: z.number().int().nonnegative(),
    median: nullableFinite,
    q1: nullableFinite,
    q3: nullableFinite,
    mean: nullableFinite,
    sd: nullableFinite,
    unit: autoRateUnitSchema,
    classification: z.enum(['growth', 'unclassified']),
    n_found: z.number().int().nonnegative().optional(),
    n_measured: z.number().int().nonnegative().optional(),
    n_left_out: z.number().int().nonnegative().optional(),
    left_out: leftOutSchema.optional(),
    // Under 5 streaks: "Too few for a rate: ...", the stored median is not a rate.
    note: z.string().max(200).optional(),
    cross_check: z.object({
      n_pairs: z.number().int().nonnegative(),
      median_kymograph: nullableFinite,
      median_tracker: nullableFinite,
      median_difference: nullableFinite,
    }).strict(),
  }).strict(),
  lines: z.array(autoLineSchema).max(MTRACK_LIMITS.maxKymographRois).optional(),
  cell_body: autoCellBodySchema.nullable().optional(),
  track_choice: autoTrackChoiceSchema.optional(),
}).strict();
export type KymographAutoMeasurements = z.infer<typeof autoMeasurementsSchema>;

const roiSelectionSchema = z.discriminatedUnion('mode', [
  z.object({
    mode: z.literal('line'),
  }).strict(),
  z.object({
    mode: z.literal('track'),
    source_result_id: digestSchema,
    source_result_path: z.string().max(MTRACK_LIMITS.maxPathChars).nullable(),
    track_ids: z.array(z.number().int().nonnegative()).min(1).max(8),
    geometry: z.enum(['principal_axis', 'smoothed_track_path', 'track_shape']),
    coordinate_fields: z.tuple([z.literal('y_px'), z.literal('x_px')]),
    include_gap_points: z.boolean(),
    extend_px: nonnegativeFinite.nullable(),
    extend_fraction: nonnegativeFinite,
    sample_all_frames: z.boolean(),
  }).strict(),
  z.object({
    mode: z.literal('auto'),
    n_lines_requested: z.number().int().min(1).max(MTRACK_LIMITS.maxKymographRois),
    extend_px: nonnegativeFinite,
    straight: z.boolean(),
    min_separation_px: nonnegativeFinite,
    ridge: z.object({
      method: z.enum(['sato', 'frangi', 'meijering']),
      sigmas_px: z.array(positiveFinite).min(1).max(64),
      black_ridges: z.literal(false),
      threshold_value: finiteNumber,
      threshold_spec: z.union([
        z.null(),
        z.string().max(64),
        finiteNumber,
      ]),
      noise_floor_sd: nonnegativeFinite,
      min_length_px: positiveFinite,
      min_size_px: z.number().int().positive(),
      simplify_eps_px: nonnegativeFinite,
    }).strict(),
  }).strict(),
]);

const recordSchema = z.object({
  schema: z.literal(MTRACK_KYMOGRAPH_RECORD_SCHEMA),
  mtrack_version: z.string().min(1).max(64),
  generated_at: z.string().min(1).max(64).refine(
    isUtcIso8601Timestamp,
    'must be a valid timezone-aware UTC ISO-8601 timestamp',
  ),
  kymograph_id: digestSchema,
  source: z.object({
    filename: z.string().max(1024).nullable(),
    path: z.string().max(MTRACK_LIMITS.maxPathChars).nullable(),
    sha256: digestSchema.nullable(),
    n_frames: z.number().int().positive(),
    source_n_frames: z.number().int().positive(),
    source_frame_indices: z.array(z.number().int().nonnegative())
      .min(1)
      .max(MTRACK_LIMITS.maxKymographCellsPerRoi),
    height_px: z.number().int().positive(),
    width_px: z.number().int().positive(),
    pixel_resample: z.object({
      source_shape_yx: z.tuple([pixelEdge.positive(), pixelEdge.positive()]),
      axis: z.enum(['X', 'Y']),
      factor: finiteNumber.gt(1),
      method: z.enum(['linear interpolation along X', 'linear interpolation along Y']),
    }).strict().optional(),
    dtype: z.string().min(1).max(64),
    channel: z.number().int().nonnegative(),
    // The image read from a microscope file that holds several; absent for a file of one image.
    series: z.object({
      index: z.number().int().nonnegative(),
      name: z.string().max(1024).nullable(),
      count: z.number().int().positive(),
    }).strict().optional(),
    z_reduction: zReductionSchema,
    axes_override: axesOverrideSchema,
    raw_axes: axesOverrideSchema,
    effective_axes: axesOverrideSchema,
    axis_interpretation_source: z.union([
      z.null(),
      z.enum(['metadata', 'user', 'inferred']),
    ]),
    pixel_size_um: positiveFinite.nullable(),
    frame_interval_s: positiveFinite.nullable(),
    calibration_source: calibrationSourceSchema,
    pixel_size_calibration_source: calibrationSourceSchema,
    frame_interval_calibration_source: calibrationSourceSchema,
    // A projection's volume scan time; absent when unknown or not a projection.
    volume_scan_s: nonnegativeFinite.optional(),
  }).strict(),
  observation: z.object({
    marker_mode: z.enum(['lattice', 'labelled_tip', 'comet', 'unknown']),
    end: z.enum(['plus', 'minus', 'unknown']),
  }).strict(),
  params: z.object({
    roi_mode: z.enum(['line', 'track', 'auto']),
    projection: z.enum(['max', 'mean', 'std', 'sum']),
    width_px: positiveFinite,
    step_px: positiveFinite,
    interpolation: z.enum(['nearest', 'linear', 'cubic']),
    reduce: z.enum(['mean', 'max', 'sum']),
    image_stage: z.literal('loaded'),
    channel: z.number().int().nonnegative(),
    roi_selection: roiSelectionSchema,
    execution: mtrackExecutionReceiptSchema.optional(),
  }).strict(),
  projection: z.object({
    method: z.enum(['max', 'mean', 'std', 'sum']),
    image_stage: z.literal('loaded'),
    width_px: z.number().int().positive(),
    height_px: z.number().int().positive(),
    encoding: z.literal('png'),
    data_url: z.string().min(32).max(MTRACK_LIMITS.maxInputBytes),
    sha256: digestSchema,
    contrast: z.object({
      lo: finiteNumber,
      hi: finiteNumber,
      invert: z.boolean(),
    }).strict(),
  }).strict(),
  rois: z.array(roiSchema).min(1).max(MTRACK_LIMITS.maxKymographRois),
  // Fresh sampling creates an image-only record; authoritative Python review
  // application adds bounded endpoint measurements to this same schema.
  measurements: z.array(measurementSchema).max(100_000),
  // Automatic streak measurements; absent from records written before them.
  auto_measurements: autoMeasurementsSchema.optional(),
  summary: z.object({
    status: z.enum(['image_only', 'measured']),
    n_rois: z.number().int().positive().max(MTRACK_LIMITS.maxKymographRois),
    n_measurements: z.number().int().nonnegative().max(100_000),
  }).strict(),
  qc: z.object({
    physical_rate_calibrated: z.boolean(),
    review_complete: z.boolean(),
    flags: z.array(flagSchema).max(64),
  }).strict(),
}).strict();

export type KymographRecord = z.infer<typeof recordSchema>;

export type ParsedKymographRecord = {
  readonly path: string;
  readonly bytes: number;
  readonly sha256: string;
  readonly record: KymographRecord;
};

const NON_BASE64 = /[^A-Za-z0-9+/=]/u;
const PNG_SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

function fail(message: string): never {
  throw new Error(`Invalid ${MTRACK_KYMOGRAPH_RECORD_SCHEMA}: ${message}`);
}

function digest(bytes: Uint8Array): string {
  return `sha256:${createHash('sha256').update(bytes).digest('hex')}`;
}

function normalizeIdentityValue(value: unknown): unknown {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') {
    return value;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) fail('the kymograph identity contains a non-finite number.');
    if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
      fail('the kymograph identity contains an integer outside the exact IEEE-754 range.');
    }
    const bytes = Buffer.allocUnsafe(8);
    bytes.writeDoubleBE(value, 0);
    return `f64:${bytes.toString('hex')}`;
  }
  if (Array.isArray(value)) return value.map(normalizeIdentityValue);
  if (typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([left], [right]) => left < right ? -1 : (left > right ? 1 : 0))
        .map(([key, entry]) => [key, normalizeIdentityValue(entry)]),
    );
  }
  fail(`the kymograph identity contains unsupported ${typeof value}.`);
}

/** Reproduce the canonical scientific identity defined by the Python writer. */
export function computeKymographId(record: KymographRecord): string {
  const { execution: _execution, ...scientificParams } = record.params;
  const identity = {
    schema: record.schema,
    mtrack_version: record.mtrack_version,
    source: record.source,
    observation: record.observation,
    params: scientificParams,
    projection: {
      method: record.projection.method,
      image_stage: record.projection.image_stage,
      width_px: record.projection.width_px,
      height_px: record.projection.height_px,
      encoding: record.projection.encoding,
      sha256: record.projection.sha256,
    },
    rois: record.rois.map(roi => ({
      id: roi.id,
      ...(roi.mark_name === undefined ? {} : { mark_name: roi.mark_name }),
      source: roi.source,
      review_status: roi.review_status,
      source_track_id: roi.source_track_id,
      vertices_yx: roi.vertices_yx,
      coords_yx: roi.coords_yx,
      width_px: roi.width_px,
      step_px: roi.step_px,
      length_px: roi.length_px,
      growth_direction: roi.growth_direction,
      direction_source: roi.direction_source,
      sampling: {
        frame_indices: roi.sampling.frame_indices,
        interpolation: roi.sampling.interpolation,
        reduce: roi.sampling.reduce,
        shape: roi.sampling.shape,
        dtype: roi.sampling.dtype,
        byte_count: roi.sampling.byte_count,
        intensity_sha256: roi.sampling.intensity_sha256,
      },
      ...(roi.inset_movie === undefined ? {} : {
        inset_movie: {
          bounds_yx: roi.inset_movie.bounds_yx,
          width_px: roi.inset_movie.width_px,
          height_px: roi.inset_movie.height_px,
          row_stride: roi.inset_movie.row_stride,
          sha256: roi.inset_movie.sha256,
        },
      }),
    })),
    measurements: record.measurements,
    // Python hashes auto_measurements only when the record carries it, so
    // older records keep their identity.
    ...(record.auto_measurements !== undefined
      ? { auto_measurements: record.auto_measurements }
      : {}),
  };
  const canonical = JSON.stringify(normalizeIdentityValue(identity));
  return digest(Buffer.from(canonical, 'utf8'));
}

function decodeCanonicalBase64(
  encoded: string,
  label: string,
  maximumBytes: number,
): Buffer {
  if (NON_BASE64.test(encoded) || encoded.length % 4 !== 0) {
    fail(`${label} is not canonical RFC 4648 base64.`);
  }
  const padding = encoded.endsWith('==') ? 2 : (encoded.endsWith('=') ? 1 : 0);
  const declaredLength = (encoded.length / 4) * 3 - padding;
  if (declaredLength > maximumBytes) {
    fail(`${label} decodes to ${describeBytes(declaredLength)}, over the ${describeBytes(maximumBytes)} limit.`);
  }
  const decoded = Buffer.from(encoded, 'base64');
  if (decoded.byteLength !== declaredLength || decoded.toString('base64') !== encoded) {
    fail(`${label} is not a canonical base64 encoding.`);
  }
  return decoded;
}

function assertStrictlyIncreasing(values: readonly number[], label: string): void {
  for (let index = 1; index < values.length; index += 1) {
    if (values[index]! <= values[index - 1]!) {
      fail(`${label} must be strictly increasing; entries ${index - 1} and ${index} are not.`);
    }
  }
}

function nearlyEqual(actual: number, expected: number): boolean {
  return Math.abs(actual - expected) <= 1e-8 * Math.max(1, Math.abs(expected));
}

function expectedAggregateCalibrationSource(
  pixelSource: 'metadata' | 'user' | 'assumed',
  timeSource: 'metadata' | 'user' | 'assumed',
): 'metadata' | 'user' | 'assumed' {
  if (pixelSource === 'assumed' || timeSource === 'assumed') return 'assumed';
  if (pixelSource === 'user' || timeSource === 'user') return 'user';
  return 'metadata';
}

function expectedQc(record: KymographRecord): KymographRecord['qc'] {
  const spatial = record.source.pixel_size_calibration_source !== 'assumed';
  const temporal = record.source.frame_interval_calibration_source !== 'assumed';
  const flags: KymographRecord['qc']['flags'] = [];
  // Python flags a stack whose z planes were merged into one image. The record
  // keeps the axes and the reduction but not the number of planes, and one
  // plane gives no flag, so the flag is accepted exactly where it can be true:
  // a Z axis reduced by max or mean.
  const zAxis = [record.source.raw_axes, record.source.effective_axes].some(axes => axes?.toUpperCase().includes('Z'));
  const projected = record.source.z_reduction === 'max' || record.source.z_reduction === 'mean';
  if (zAxis && projected && record.qc.flags[0]?.code === 'planes_merged') {
    flags.push({ level: 'warn', code: 'planes_merged', message: 'Planes were merged: streaks are in-plane speeds.' });
  }
  const selection = record.params.roi_selection;
  if (selection.mode === 'track' && selection.geometry === 'track_shape') {
    const drawn = new Set(record.rois.map(roi => roi.source_track_id));
    for (const id of selection.track_ids.filter(value => !drawn.has(value))) {
      flags.push({ level: 'warn', code: 'track_path_refused',
        message: `Track ${id} has no kymograph: its points do not follow one smooth path. Draw a line along its microtubule by hand instead.` });
    }
  }
  // Every ROI is sampled on the same frames, so one sampled row means no time axis.
  if (Math.min(...record.rois.map(roi => roi.sampling.shape[0])) < 2) {
    flags.push({
      level: 'warn',
      code: 'single_frame_no_time_axis',
      message: (
        'Only one frame was sampled, so this record has no time axis: the sampled '
        + 'image is one intensity row, not a kymograph, and no slope, duration or '
        + 'rate can be measured from it. Sample at least two frames.'
      ),
    });
  }
  const missing: string[] = [];
  if (!spatial) missing.push('pixel size');
  if (!temporal) missing.push('frame interval');
  if (missing.length) {
    flags.push({
      level: 'warn',
      code: 'no_calibration',
      message: (
        `Physical values that require ${missing.join(' and ')} are not given. `
        + 'Pixel and frame measurements remain available.'
      ),
    });
  }
  if (record.rois.some(roi => roi.review_status === 'proposed')) {
    flags.push({
      level: 'warn',
      code: 'roi_requires_review',
      message: (
        'At least one ROI is a proposal. Review its path and direction '
        + 'against the projection before measuring a slope.'
      ),
    });
  }
  if (record.rois.some(roi => roi.growth_direction === 'unknown')) {
    flags.push({
      level: 'warn',
      code: 'unknown_growth_direction',
      message: (
        'At least one ROI has unknown growth direction. Its signed '
        + 'slope is along the drawn ROI only.'
      ),
    });
  }
  if (record.observation.marker_mode === 'unknown') {
    flags.push({
      level: 'warn',
      code: 'unknown_marker_mode',
      message: (
        'Marker mode is unknown. Measurements remain unclassified '
        + 'until the marker is identified.'
      ),
    });
  }
  if (record.observation.marker_mode === 'comet') {
    flags.push({
      level: 'warn',
      code: 'comet_marks_growth_only',
      message: (
        'An EB comet marks growth. Its disappearance can reflect pause, '
        + 'shrinkage, missed detection, focal-plane motion, bleaching, or '
        + 'leaving the ROI; comet pixels do not distinguish these causes.'
      ),
    });
  }
  return {
    physical_rate_calibrated: spatial && temporal,
    review_complete: record.rois.every(roi => roi.review_status !== 'proposed'),
    flags,
  };
}

function validateProjection(record: KymographRecord): void {
  const projection = record.projection;
  if (projection.method !== record.params.projection) {
    fail('projection.method must equal params.projection.');
  }
  if (projection.width_px !== record.source.width_px || projection.height_px !== record.source.height_px) {
    fail('projection dimensions must equal the source movie dimensions.');
  }
  if (projection.contrast.hi <= projection.contrast.lo) {
    fail('projection.contrast.hi must be greater than contrast.lo.');
  }
  const prefix = 'data:image/png;base64,';
  if (!projection.data_url.startsWith(prefix)) {
    fail('projection.data_url must use the exact data:image/png;base64, prefix.');
  }
  const png = decodeCanonicalBase64(
    projection.data_url.slice(prefix.length),
    'projection.data_url',
    MTRACK_LIMITS.maxKymographProjectionBytes,
  );
  if (png.byteLength < 24 || !png.subarray(0, PNG_SIGNATURE.byteLength).equals(PNG_SIGNATURE)) {
    fail('projection.data_url does not decode to a PNG.');
  }
  if (png.subarray(12, 16).toString('ascii') !== 'IHDR') {
    fail('projection PNG has no IHDR header in its required position.');
  }
  if (png.readUInt32BE(16) !== projection.width_px || png.readUInt32BE(20) !== projection.height_px) {
    fail('projection PNG dimensions disagree with projection.width_px/height_px.');
  }
  if (digest(png) !== projection.sha256) {
    fail('projection.sha256 does not match the decoded PNG bytes.');
  }
}

function validateAxis(
  axis: { unit: 'µm' | 'px' | 's' | 'frame'; physical: boolean; values: number[] },
  label: string,
  length: number,
  physical: boolean,
  physicalUnit: 'µm' | 's',
  fallbackUnit: 'px' | 'frame',
): void {
  if (axis.values.length !== length) {
    fail(`${label}.values has ${axis.values.length} entries; expected ${length}.`);
  }
  assertStrictlyIncreasing(axis.values, `${label}.values`);
  if (axis.physical !== physical || axis.unit !== (physical ? physicalUnit : fallbackUnit)) {
    fail(
      `${label} must use ${physical ? `${physicalUnit} with physical=true` : `${fallbackUnit} with physical=false`} `
      + 'for the declared per-axis calibration provenance.',
    );
  }
}

function validateInsetMovie(
  roi: z.infer<typeof roiSchema>,
  source: KymographRecord['source'],
  remainingBytes: number,
  label: string,
): number {
  const movie = roi.inset_movie;
  if (movie === undefined) return 0;
  const [top, left, bottom, right] = movie.bounds_yx;
  const cropHeight = bottom - top;
  const cropWidth = right - left;
  if (cropHeight <= 0 || cropWidth <= 0 || bottom > source.height_px || right > source.width_px
      || roi.vertices_yx.some(([y, x]) => y + 0.5 < top || y + 0.5 >= bottom || x + 0.5 < left || x + 0.5 >= right)) {
    fail(`${label}.inset_movie.bounds_yx must contain the line inside the source image.`);
  }
  const longSide = Math.max(cropHeight, cropWidth);
  const limit = Math.min(longSide, INSET_MOVIE_LONG_SIDE_PX);
  const displaySize = (size: number) => Math.max(1, Math.round(size * limit / longSide));
  if (movie.height_px !== displaySize(cropHeight) || movie.width_px !== displaySize(cropWidth)) {
    fail(`${label}.inset_movie dimensions disagree with its crop.`);
  }
  const last = roi.sampling.shape[0] - 1;
  if (movie.row_stride > Math.max(1, last)) fail(`${label}.inset_movie.row_stride exceeds the sampled rows.`);
  const count = (Math.ceil(last / movie.row_stride) + 1) * movie.width_px * movie.height_px;
  if (count > remainingBytes) fail(`${label}.inset_movie exceeds the record's decoded byte limit.`);
  const pixels = decodeCanonicalBase64(movie.data_base64, `${label}.inset_movie.data_base64`, count);
  if (pixels.byteLength !== count) fail(`${label}.inset_movie.data_base64 length disagrees with its dimensions and stride.`);
  if (digest(pixels) !== movie.sha256) fail(`${label}.inset_movie.sha256 does not match the decoded frames.`);
  return count;
}

function validateRois(record: KymographRecord): void {
  const ids = new Set<number>();
  let totalCells = 0;
  let totalDecodedBytes = 0;
  let remainingInsetBytes = MAX_INSET_MOVIE_BYTES;
  const spatialPhysical = record.source.pixel_size_calibration_source !== 'assumed';
  const temporalPhysical = record.source.frame_interval_calibration_source !== 'assumed';
  const selection = record.params.roi_selection;
  if (selection.mode === 'auto' && record.rois.length > selection.n_lines_requested) {
    fail('auto roi_selection produced more ROIs than n_lines_requested.');
  }
  if (selection.mode === 'track') {
    if (new Set(selection.track_ids).size !== selection.track_ids.length) {
      fail('params.roi_selection.track_ids must not contain duplicates.');
    }
    const written = record.rois.map(roi => roi.source_track_id)
      .filter((value): value is number => value !== null)
      .sort((left, right) => left - right);
    const selected = [...selection.track_ids].sort((left, right) => left - right);
    const refusable = selection.geometry === 'track_shape' && written.length > 0;
    if ((written.length !== selected.length && !refusable)
        || written.some(value => !selected.includes(value))) {
      fail('track roi_selection.track_ids must equal the source_track_id values in rois.');
    }
  }

  for (const [index, roi] of record.rois.entries()) {
    const label = `rois[${index}]`;
    if (roi.mark_name !== undefined) {
      if (roi.source !== 'manual') fail(`${label}.mark_name requires a manual line.`);
      const lines = record.auto_measurements?.lines;
      if (lines !== undefined && lines[index]?.letter !== roi.mark_name) {
        fail(`${label}.mark_name disagrees with auto_measurements.lines.`);
      }
    }
    const expectedSource = {
      line: 'manual',
      track: 'track_axis',
      auto: 'auto_ridge',
    }[record.params.roi_mode];
    if (roi.source !== expectedSource) {
      fail(`${label}.source must be ${JSON.stringify(expectedSource)} for params.roi_mode=${JSON.stringify(record.params.roi_mode)}.`);
    }
    if (ids.has(roi.id)) fail(`${label}.id duplicates ROI id ${roi.id}.`);
    ids.add(roi.id);
    if (roi.source === 'track_axis' && roi.source_track_id === null) {
      fail(`${label}.source_track_id is required when source is "track_axis".`);
    }
    if (roi.source !== 'track_axis' && roi.source_track_id !== null) {
      fail(`${label}.source_track_id must be null unless source is "track_axis".`);
    }
    // Automatic ROIs start as proposals, then the reviewed document carries
    // accepted/rejected decisions in this same record shape.
    if ((roi.direction_source === 'unknown') !== (roi.growth_direction === 'unknown')) {
      fail(`${label}.growth_direction and direction_source must either both be known or both be "unknown".`);
    }
    if (roi.direction_source === 'track_motion' && roi.source !== 'track_axis') {
      fail(`${label}.direction_source can be "track_motion" only for a track-axis ROI.`);
    }
    if (roi.sampling.interpolation !== record.params.interpolation
        || roi.sampling.reduce !== record.params.reduce) {
      fail(`${label}.sampling interpolation/reduce must equal the record parameters.`);
    }
    if (roi.width_px !== record.params.width_px || roi.step_px !== record.params.step_px) {
      fail(`${label}.width_px/step_px must equal the record parameters.`);
    }

    const [frames, distance] = roi.sampling.shape;
    const cells = frames * distance;
    if (!Number.isSafeInteger(cells) || cells > MTRACK_LIMITS.maxKymographCellsPerRoi) {
      fail(`${label}.sampling.shape contains ${cells} cells, over the per-ROI limit.`);
    }
    totalCells += cells;
    if (totalCells > MTRACK_LIMITS.maxKymographCellsTotal) {
      fail(`all ROI matrices contain ${totalCells} cells, over the total limit.`);
    }
    const expectedBytes = cells * 4;
    if (!Number.isSafeInteger(expectedBytes)
        || expectedBytes !== roi.sampling.byte_count) {
      fail(`${label}.sampling.byte_count must equal shape[0] * shape[1] * 4.`);
    }
    totalDecodedBytes += expectedBytes;
    if (totalDecodedBytes > MTRACK_LIMITS.maxKymographDecodedBytes) {
      fail(`all ROI matrices decode to ${describeBytes(totalDecodedBytes)}, over the connector limit.`);
    }
    if (roi.sampling.frame_indices.length !== frames) {
      fail(`${label}.sampling.frame_indices length must equal shape[0].`);
    }
    if (roi.coords_yx.length !== distance) {
      fail(`${label}.coords_yx length must equal shape[1].`);
    }
    const expectedLengthPx = (distance - 1) * roi.step_px;
    if (!nearlyEqual(roi.length_px, expectedLengthPx)) {
      fail(`${label}.length_px must equal (shape[1] - 1) * step_px.`);
    }
    assertStrictlyIncreasing(roi.sampling.frame_indices, `${label}.sampling.frame_indices`);
    if (roi.sampling.frame_indices.at(-1)! >= record.source.n_frames) {
      fail(`${label}.sampling.frame_indices contains a frame outside the source movie.`);
    }
    for (const [coordinateIndex, [y, x]] of [...roi.vertices_yx, ...roi.coords_yx].entries()) {
      if (y < 0 || y > record.source.height_px - 1 || x < 0 || x > record.source.width_px - 1) {
        fail(`${label} coordinate ${coordinateIndex} lies outside the source image.`);
      }
    }
    if (roi.sampling.display.hi <= roi.sampling.display.lo) {
      fail(`${label}.sampling.display.hi must be greater than display.lo.`);
    }
    remainingInsetBytes -= validateInsetMovie(roi, record.source, remainingInsetBytes, label);

    const intensity = decodeCanonicalBase64(
      roi.sampling.data_base64,
      `${label}.sampling.data_base64`,
      MTRACK_LIMITS.maxKymographDecodedBytes,
    );
    if (intensity.byteLength !== roi.sampling.byte_count) {
      fail(`${label}.sampling.data_base64 decoded length disagrees with byte_count.`);
    }
    if (digest(intensity) !== roi.sampling.intensity_sha256) {
      fail(`${label}.sampling.intensity_sha256 does not match the decoded float32 bytes.`);
    }
    for (let offset = 0; offset < intensity.byteLength; offset += 4) {
      if (!Number.isFinite(intensity.readFloatLE(offset))) {
        fail(`${label}.sampling.data_base64 contains NaN or infinity.`);
      }
    }

    validateAxis(
      roi.axes.distance,
      `${label}.axes.distance`,
      distance,
      spatialPhysical,
      'µm',
      'px',
    );
    validateAxis(
      roi.axes.time,
      `${label}.axes.time`,
      frames,
      temporalPhysical,
      's',
      'frame',
    );
    const distanceScale = spatialPhysical ? record.source.pixel_size_um! : 1;
    for (let axisIndex = 0; axisIndex < distance; axisIndex += 1) {
      const expected = axisIndex * roi.step_px * distanceScale;
      if (!nearlyEqual(roi.axes.distance.values[axisIndex]!, expected)) {
        fail(`${label}.axes.distance.values[${axisIndex}] disagrees with step_px and calibration.`);
      }
    }
    const timeScale = temporalPhysical ? record.source.frame_interval_s! : 1;
    for (let axisIndex = 0; axisIndex < frames; axisIndex += 1) {
      const expected = roi.sampling.frame_indices[axisIndex]! * timeScale;
      if (!nearlyEqual(roi.axes.time.values[axisIndex]!, expected)) {
        fail(`${label}.axes.time.values[${axisIndex}] disagrees with frame_indices and calibration.`);
      }
    }
  }
}

function validateSemantics(record: KymographRecord): void {
  const source = record.source;
  const resample = source.pixel_resample;
  if (resample !== undefined) {
    const [height, width] = resample.source_shape_yx;
    const alongY = resample.axis === 'Y';
    const original = alongY ? height : width;
    const loaded = alongY ? source.height_px : source.width_px;
    const fixed = alongY ? width === source.width_px : height === source.height_px;
    if (resample.method !== `linear interpolation along ${resample.axis}` || !fixed
        || Math.floor((original - 1) * resample.factor + 1e-9) + 1 !== loaded) {
      fail('source.pixel_resample disagrees with the loaded image size or interpolation.');
    }
  }
  if (source.axis_interpretation_source !== null && source.effective_axes === null) {
    fail('source.axis_interpretation_source requires source.effective_axes.');
  }
  if (source.axes_override !== null) {
    if (
      source.effective_axes !== null
      && source.effective_axes !== source.axes_override
    ) {
      fail('source.effective_axes must equal source.axes_override when an override was used.');
    }
    if (
      source.axis_interpretation_source !== null
      && source.axis_interpretation_source !== 'user'
    ) {
      fail('source.axis_interpretation_source must be user when an axes override was used.');
    }
    if (source.channel !== 0 && !source.axes_override.includes('C')) {
      fail('source.channel must be 0 when source.axes_override has no C axis.');
    }
    if (
      source.z_reduction !== null &&
      source.z_reduction !== 'max' &&
      !source.axes_override.includes('Z')
    ) {
      fail(
        'source.z_reduction must be null or "max" when '
        + 'source.axes_override has no Z axis.',
      );
    }
  }
  if (source.source_n_frames < source.n_frames) {
    fail('source.source_n_frames cannot be smaller than source.n_frames.');
  }
  if (source.source_frame_indices.length !== source.n_frames) {
    fail('source.source_frame_indices must map every loaded frame.');
  }
  assertStrictlyIncreasing(
    source.source_frame_indices,
    'source.source_frame_indices',
  );
  if (source.source_frame_indices.at(-1)! >= source.source_n_frames) {
    fail('source.source_frame_indices contains a frame outside the original source movie.');
  }
  const expectedSource = expectedAggregateCalibrationSource(
    source.pixel_size_calibration_source,
    source.frame_interval_calibration_source,
  );
  if (source.calibration_source !== expectedSource) {
    fail(
      `source.calibration_source is ${JSON.stringify(source.calibration_source)}; `
      + `per-axis provenance requires ${JSON.stringify(expectedSource)}.`,
    );
  }
  const physical = source.pixel_size_calibration_source !== 'assumed'
    && source.frame_interval_calibration_source !== 'assumed';
  if ((source.pixel_size_um !== null) !== (source.pixel_size_calibration_source !== 'assumed')) {
    fail(
      'source.pixel_size_um must be null exactly when '
      + 'pixel_size_calibration_source is "assumed".',
    );
  }
  if ((source.frame_interval_s !== null) !== (source.frame_interval_calibration_source !== 'assumed')) {
    fail(
      'source.frame_interval_s must be null exactly when '
      + 'frame_interval_calibration_source is "assumed".',
    );
  }
  if (record.qc.physical_rate_calibrated !== physical) {
    fail('qc.physical_rate_calibrated disagrees with the two per-axis calibration sources.');
  }
  const reviewComplete = record.rois.every(roi => roi.review_status !== 'proposed');
  if (record.qc.review_complete !== reviewComplete) {
    fail('qc.review_complete must be true exactly when no ROI remains proposed.');
  }
  const expected = expectedQc(record);
  const flagsMatch = record.qc.flags.length === expected.flags.length
    && record.qc.flags.every((flag, index) => {
      const wanted = expected.flags[index]!;
      const legacyCalibration = wanted.code === 'no_calibration'
        && flag.message === wanted.message.replace(' are not given.', ' are null.');
      return flag.level === wanted.level
        && flag.code === wanted.code
        && (flag.message === wanted.message || legacyCalibration);
    });
  if (!flagsMatch) {
    fail(
      'qc.flags must exactly match the warnings derived from calibration, '
      + 'ROI review state, growth direction, and marker mode.',
    );
  }
  record.qc.flags = expected.flags;
  if (record.params.channel !== source.channel) {
    fail('params.channel must equal source.channel.');
  }
  if (record.params.roi_selection.mode !== record.params.roi_mode) {
    fail('params.roi_selection.mode must equal params.roi_mode.');
  }
  if (record.summary.n_rois !== record.rois.length) {
    fail('summary.n_rois must equal rois.length.');
  }
  if (record.summary.n_measurements !== record.measurements.length) {
    fail('summary.n_measurements must equal measurements.length.');
  }
  if (record.summary.status !== (record.measurements.length ? 'measured' : 'image_only')) {
    fail('summary.status must be measured exactly when measurements are present.');
  }
  const measurementIds = new Set<string>();
  const roisById = new Map(record.rois.map(roi => [roi.id, roi]));
  for (const [index, measurement] of record.measurements.entries()) {
    const label = `measurements[${index}]`;
    if (measurementIds.has(measurement.id)) fail(`${label}.id is duplicated.`);
    measurementIds.add(measurement.id);
    const roi = roisById.get(measurement.roi_id);
    if (roi === undefined || roi.review_status !== 'accepted') {
      fail(`${label} must reference an accepted ROI.`);
    }
    if (measurement.end.frame <= measurement.start.frame) {
      fail(`${label}.end.frame must be later than start.frame.`);
    }
    if (!nearlyEqual(
      measurement.elapsed_frames,
      measurement.end.frame - measurement.start.frame,
    )) {
      fail(`${label}.elapsed_frames disagrees with its endpoints.`);
    }
    if (measurement.classification === 'pause' && !measurement.classification_note.trim()) {
      fail(`${label}.classification_note is required for pause.`);
    }
    if (roi.growth_direction === 'unknown' && measurement.classification !== 'unclassified') {
      fail(`${label} must remain unclassified while growth direction is unknown.`);
    }
    if (record.observation.marker_mode === 'unknown'
        && measurement.classification !== 'unclassified') {
      fail(`${label} must remain unclassified while marker mode is unknown.`);
    }
    if (record.observation.marker_mode === 'comet'
        && (measurement.classification === 'pause' || measurement.classification === 'shrink')) {
      fail(`${label} assigns a pause/shrink class to comet fluorescence.`);
    }
  }
  validateProjection(record);
  validateRois(record);
  const computedIdentity = computeKymographId(record);
  if (record.kymograph_id !== computedIdentity) {
    fail(
      `kymograph_id does not match the canonical scientific content `
      + `(declared ${record.kymograph_id}, computed ${computedIdentity}).`,
    );
  }
}

export function readKymographRecord(path: string): ParsedKymographRecord {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink()) fail('the written record is a symbolic link.');
  if (!stat.isFile()) fail('the written record is not a regular file.');
  if (stat.size <= 0) fail('the written record is empty.');
  if (stat.size > MTRACK_LIMITS.maxInputBytes) {
    fail(
      `the written record is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`,
    );
  }
  const bytes = readFileSync(path);
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    fail('the written record is not valid UTF-8.');
  }
  let parsed: unknown;
  try {
    // Strict: no repeated keys, and a refusal that does not quote the file.
    parsed = parseJsonText(text, { label: 'the record', file: path });
  } catch (error) {
    fail(error instanceof Error ? error.message : 'the record is not valid JSON.');
  }
  const result = recordSchema.safeParse(parsed);
  if (!result.success) {
    const issue = result.error.issues[0];
    const location = issue?.path.length ? issue.path.join('.') : '<root>';
    fail(`${location}: ${issue?.message ?? 'schema validation failed'}.`);
  }
  validateSemantics(result.data);
  return {
    path,
    bytes: bytes.byteLength,
    sha256: createHash('sha256').update(bytes).digest('hex'),
    record: result.data,
  };
}

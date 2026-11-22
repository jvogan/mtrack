/**
 * Strict reader for `mtrack.synth.v1`, the receipt `mtrack synth` writes.
 *
 * The document is small — no per-point arrays, no imagery — so unlike the
 * result and kymograph readers this one keeps the whole thing. What it does not
 * do is guess: every field is declared, unknown keys are refused, and the
 * numeric fields are nullable exactly where the Python layer nulls them, which
 * is wherever a run's own QC withheld the underlying rate. A reader that
 * defaulted a missing rate to zero would turn a refusal into a measurement.
 *
 * Files are matched by their stable `key`, never by the human `role` sentence
 * beside it. The sentence exists to be improved.
 */

import { createHash } from 'node:crypto';
import { lstatSync, readFileSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve, sep } from 'node:path';

import { z } from 'zod';

import { MTRACK_ROUNDTRIP_SCHEMA } from './contracts.js';
import { parseJsonText } from './json-text.js';
import { MTRACK_LIMITS, describeBytes } from './limits.js';
import { isUtcIso8601Timestamp } from './timestamp.js';

const finite = z.number().finite();
const nullableFinite = finite.nullable();
const nonnegativeFinite = finite.nonnegative();
const nullableNonnegativeFinite = nonnegativeFinite.nullable();
const nullablePositiveFinite = finite.positive().nullable();
const nullableUnitInterval = finite.min(0).max(1).nullable();

const rateSchema = z.object({
  mean: nullableNonnegativeFinite,
  sd: nullableNonnegativeFinite,
  median: nullableNonnegativeFinite,
  n: z.number().int().nonnegative(),
  sem: nullableNonnegativeFinite,
  source: z.string().max(200).nullable(),
}).strict();

const fileSchema = z.object({
  key: z.string().min(1).max(64),
  role: z.string().min(1).max(400),
  path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  bytes: z.number().int().nonnegative(),
  sha256: z.string().regex(/^[a-f0-9]{64}$/u),
  schema: z.string().min(1).max(64).optional(),
}).strict();

const flagSchema = z.object({
  level: z.enum(['info', 'warn', 'error']),
  code: z.string().min(1).max(128),
  message: z.string().min(1).max(2000),
}).strict();

const calibrationStateSchema = z.object({
  state: z.enum(['no_calibration', 'correct_calibration', 'wrong_pixel_size']),
  note: z.string().max(400),
  pixel_size_um: nullablePositiveFinite,
  frame_interval_s: nullablePositiveFinite,
  pixel_size_calibration: z.string().max(64).nullable().optional(),
  frame_interval_calibration: z.string().max(64).nullable().optional(),
  median_speed_um_min: nullableNonnegativeFinite,
  withheld_because: z.array(z.string().max(600)).max(8),
  qc_flag_codes: z.array(z.string().max(128)).max(MTRACK_LIMITS.maxFlags),
}).strict();

const documentSchema = z.object({
  schema: z.literal(MTRACK_ROUNDTRIP_SCHEMA),
  mtrack_version: z.string().min(1).max(64),
  generated_at: z.string().max(64).refine(
    isUtcIso8601Timestamp,
    'must be a valid timezone-aware UTC ISO-8601 timestamp',
  ),
  preset: z.string().min(1).max(64),
  seed: z.number().int(),
  seed_source: z.string().min(1).max(120),
  overrides: z.object({
    snr: nullablePositiveFinite,
    n_microtubules: z.number().int().positive().nullable(),
    pixel_size_um: nullablePositiveFinite,
    frame_interval_s: nullablePositiveFinite,
  }).strict(),
  movie: z.object({
    n_frames: z.number().int().positive(),
    height_px: z.number().int().positive(),
    width_px: z.number().int().positive(),
    pixel_size_um: finite.positive(),
    frame_interval_s: finite.positive(),
    requested_snr: finite.positive(),
    realised_peak_snr: z.object({
      mean: nullableFinite,
      median: nullableFinite,
      n: z.number().int().nonnegative(),
    }).strict(),
  }).strict(),
  truth: z.object({
    growth_rate_um_min: rateSchema,
    n_comet_tracks: z.number().int().nonnegative(),
    n_microtubules: z.number().int().nonnegative(),
    catastrophe_freq_per_min: nullableNonnegativeFinite,
    growth_time_min: nullableNonnegativeFinite,
  }).strict(),
  files: z.array(fileSchema).max(16),
  tracked: z.boolean(),
  recovered: z.object({
    /** The result's deterministic scientific identity, excluding generated_at. */
    result_id: z.string().regex(/^sha256:[a-f0-9]{64}$/u).nullable(),
    n_detections: z.number().int().nonnegative(),
    n_tracks: z.number().int().nonnegative(),
    n_tracks_analysed: z.number().int().nonnegative(),
    median_speed_um_min: nullableNonnegativeFinite,
  }).strict().optional(),
  agreement: z.object({
    growth_rate_um_min: z.object({
      truth: rateSchema,
      recovered: rateSchema,
      difference_um_min: nullableFinite,
      relative_error: nullableFinite,
      difference_exceeds_standard_error: z.boolean().nullable(),
      ks_statistic: nullableUnitInterval,
      ks_pvalue: nullableUnitInterval,
    }).strict(),
    catastrophe_per_min: z.object({
      true_spontaneous: nullableNonnegativeFinite,
      true_growth_terminations: nullableNonnegativeFinite,
      recovered_comet_disappearances: nullableNonnegativeFinite,
      recovered_over_true_catastrophe: nullableNonnegativeFinite,
      termination_over_catastrophe_ratio_true: nullableNonnegativeFinite,
    }).strict(),
    detection: z.object({
      recall: nullableUnitInterval,
      precision: nullableUnitInterval,
      f1: nullableUnitInterval,
      localisation_rmse_px: nullableNonnegativeFinite,
      match_radius_px: nullableNonnegativeFinite,
    }).strict(),
    tracking: z.object({
      track_purity: nullableUnitInterval,
      target_effectiveness: nullableUnitInterval,
      // MOTA is unbounded below by definition, but cannot exceed one.
      mota: finite.max(1).nullable(),
      idf1: nullableUnitInterval,
    }).strict(),
    withheld_because: z.array(z.string().max(600)).max(8),
  }).strict().optional(),
  qc_flags: z.array(flagSchema).max(MTRACK_LIMITS.maxFlags).optional(),
  calibration_experiment: z.object({
    states: z.array(calibrationStateSchema).length(3),
    wrong_over_correct: nullableNonnegativeFinite,
    flags_identical_to_correct: z.boolean(),
  }).strict().optional(),
}).strict();

export type RoundtripDocument = z.infer<typeof documentSchema>;

export type ParsedRoundtripDocument = {
  readonly path: string;
  readonly bytes: number;
  readonly sha256: string;
  readonly document: RoundtripDocument;
};

function fail(reason: string): never {
  throw new Error(
    `The run wrote a synth receipt this connector will not accept: ${reason}`,
  );
}

/** The path of one written file, by its stable key, or undefined. */
/**
 * The path of one file the receipt lists. `mtrack synth` writes each path
 * relative to the receipt's own folder (so a receipt carries no user name);
 * receipts written earlier hold absolute paths. Given the receipt's folder, a
 * relative path is resolved against it, so a reply always hands the caller an
 * absolute path.
 */
export function fileByKey(
  document: RoundtripDocument,
  key: string,
  folder?: string,
): string | undefined {
  const path = document.files.find(entry => entry.key === key)?.path;
  if (path === undefined || folder === undefined || isAbsolute(path)) return path;
  return resolve(folder, path);
}

/** Whether a relative receipt path stays inside the receipt's folder. */
function staysInFolder(folder: string, path: string): boolean {
  if (isAbsolute(path)) return true;
  const within = relative(folder, resolve(folder, path));
  return within !== '' && within !== '..' && !within.startsWith(`..${sep}`) && !isAbsolute(within);
}

export function readRoundtripDocument(path: string): ParsedRoundtripDocument {
  let stat;
  try {
    stat = lstatSync(path);
  } catch {
    fail(`there is no file at ${path}.`);
  }
  if (stat.isSymbolicLink()) fail('the receipt is a symbolic link.');
  if (!stat.isFile()) fail('the receipt is not a regular file.');
  if (stat.size <= 0) fail('the receipt is empty.');
  if (stat.size > MTRACK_LIMITS.maxInputBytes) {
    fail(
      `the receipt is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`,
    );
  }
  const bytes = readFileSync(path);
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    fail('the receipt is not valid UTF-8.');
  }
  let parsed: unknown;
  try {
    // Strict: no repeated keys, and a refusal that does not quote the file.
    parsed = parseJsonText(text, { label: 'the receipt', file: path });
  } catch (error) {
    fail(error instanceof Error ? error.message : 'the receipt is not valid JSON.');
  }
  const result = documentSchema.safeParse(parsed);
  if (!result.success) {
    const issue = result.error.issues[0];
    const location = issue?.path.length ? issue.path.join('.') : '<root>';
    fail(`${location}: ${issue?.message ?? 'schema validation failed'}.`);
  }
  // A tracked run must carry both halves of the comparison. Accepting one
  // without the other would let a caller read `truth` beside an absent
  // `recovered` and take the truth for the measurement.
  if (result.data.tracked && (!result.data.recovered || !result.data.agreement)) {
    fail('it claims a tracked run but carries no recovered or agreement block.');
  }
  if (!result.data.tracked && (result.data.recovered || result.data.agreement)) {
    fail('it claims an untracked run but carries a recovered or agreement block.');
  }
  if (
    result.data.recovered
    && result.data.recovered.n_tracks_analysed > result.data.recovered.n_tracks
  ) {
    fail('recovered.n_tracks_analysed cannot exceed recovered.n_tracks.');
  }
  if (result.data.calibration_experiment) {
    const states = result.data.calibration_experiment.states.map(entry => entry.state);
    if (new Set(states).size !== 3) {
      fail('calibration_experiment.states must contain each calibration state exactly once.');
    }
  }
  for (const [index, entry] of result.data.files.entries()) {
    if (!staysInFolder(dirname(path), entry.path)) {
      fail(`files[${index}].path leaves the receipt's folder; a receipt names only files beside it.`);
    }
  }
  const fileKeys = result.data.files.map(entry => entry.key);
  if (new Set(fileKeys).size !== fileKeys.length) {
    fail('files contains duplicate stable keys.');
  }
  for (const key of ['movie', 'groundtruth', ...(result.data.tracked ? ['result'] : [])]) {
    if (!fileKeys.includes(key)) fail(`files is missing the required ${key} entry.`);
  }
  return {
    path,
    bytes: bytes.byteLength,
    sha256: createHash('sha256').update(bytes).digest('hex'),
    document: result.data,
  };
}

/**
 * Reading an `mtrack.regions.v1` record back after Python wrote it.
 *
 * The connector never computes membership; `python -m mtrack.regions` does.
 * This module checks that the file on disk is the record the call asked for
 * and projects the few fields a reply needs. Point and track tables are
 * counted, never forwarded.
 */

import { createHash } from 'node:crypto';
import { lstatSync, readFileSync } from 'node:fs';

import { z } from 'zod';

import { MTRACK_REGIONS_RECORD_SCHEMA } from './contracts.js';
import { decodeJsonBytes, parseJsonText } from './json-text.js';
import { MTRACK_LIMITS, describeBytes } from './limits.js';

const prefixedDigest = z.string().regex(/^sha256:[a-f0-9]{64}$/u);
const count = z.number().int().nonnegative();
const nullableNumber = z.number().finite().nullable();

const regionSchema = z.object({
  region_id: z.number().int().positive(),
  name: z.string().max(10_000),
  n_observed_points: count,
  measurement_track_ids: z.array(z.number().int()),
  n_mixed_or_crossing_tracks: count,
  median_path_speed_um_min: nullableNumber,
  growth_rate_um_min: z.object({
    median: nullableNumber,
    n: count,
  }).passthrough(),
}).passthrough();

export const regionsRecordSchema = z.object({
  schema: z.literal(MTRACK_REGIONS_RECORD_SCHEMA),
  report_id: prefixedDigest,
  source_result_id: prefixedDigest,
  labels: z.object({
    axes: z.enum(['YX', 'TYX']),
    shape: z.array(z.number().int().positive()).min(2).max(3),
    sha256: prefixedDigest,
    region_ids: z.array(z.number().int().positive()),
    temporal_identity_confirmed: z.boolean(),
    n_ambiguous_pixels: count,
    overlap_policy: z.string().min(1).max(64),
  }).passthrough(),
  provenance: z.object({
    model: z.string().min(1),
    review_status: z.enum(['unreviewed', 'reviewed', 'corrected', 'manual']),
    checkpoint: z.string().nullable().optional(),
    input_channel: z.string().nullable().optional(),
    tracking_input: z.object({
      schema: z.enum(['mtrack.result.v1', 'mtrack.viewer.v1']),
      sha256: prefixedDigest,
    }).passthrough(),
    label_file: z.object({
      sha256: prefixedDigest,
    }).passthrough(),
  }).passthrough(),
  points: z.array(z.unknown()),
  tracks: z.array(z.unknown()),
  regions: z.array(regionSchema),
  summary: z.object({
    n_points: count,
    n_gap_points: count,
    n_tracks: count,
    n_regions: count,
    n_observed_points: count,
    n_assigned_points: count,
    n_outside_points: count,
    n_ambiguous_points: count,
    n_boundary_points: count,
    track_status_counts: z.object({
      stable: count,
      crossing: count,
      mixed: count,
      unassigned: count,
      no_observations: count,
    }).passthrough(),
  }).passthrough(),
  source_flags: z.array(z.object({ code: z.string().min(1).max(128) }).passthrough()),
  limitations: z.array(z.string()),
}).passthrough();

export type RegionsRecord = z.infer<typeof regionsRecordSchema>;

export type ParsedRegionsRecord = {
  readonly record: RegionsRecord;
  readonly bytes: number;
  /** Hex SHA-256 of the file bytes. */
  readonly sha256: string;
};

/** Read and validate one regions record, bounded by the connector input limit. */
export function readRegionsRecord(path: string): ParsedRegionsRecord {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || !stat.isFile()) {
    throw new Error('The regions command did not write a regular JSON record.');
  }
  if (stat.size <= 0) throw new Error('The regions command wrote an empty record.');
  if (stat.size > MTRACK_LIMITS.maxInputBytes) {
    throw new Error(
      `The regions record is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit. It is preserved on disk; `
      + 'read it in a visible Python cell with json.load.',
    );
  }
  const bytes = readFileSync(path);
  // Strict: no repeated keys, and refusals that do not quote the file.
  const origin = { label: 'The regions record', file: path };
  const parsed = parseJsonText(decodeJsonBytes(bytes, origin), origin);
  const checked = regionsRecordSchema.safeParse(parsed);
  if (!checked.success) {
    const issue = checked.error.issues[0];
    throw new Error(
      `The regions record does not match mtrack.regions.v1 at `
      + `${issue?.path.join('.') || '(root)'}: ${issue?.message ?? 'invalid'}.`,
    );
  }
  const record = checked.data;
  if (record.regions.length !== record.labels.region_ids.length
      || record.summary.n_regions !== record.regions.length) {
    throw new Error('The regions record lists a different number of regions than its label IDs.');
  }
  if (record.summary.n_tracks !== record.tracks.length) {
    throw new Error('The regions record summary disagrees with its own track table.');
  }
  return {
    record,
    bytes: bytes.byteLength,
    sha256: createHash('sha256').update(bytes).digest('hex'),
  };
}

/**
 * Read-only access to the dataset registry shipped with the plugin.
 *
 * This module reads one fixed metadata file. It never imports the Python
 * dataset layer, resolves local movie paths, downloads bytes, or inspects an
 * acquisition. Scientific guidance is limited to fields already written in
 * the registry.
 */

import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

import { z } from 'zod';

import { decodeJsonBytes, parseJsonText } from './json-text.js';

import {
  MTRACK_DATASET_CATALOG_SCHEMA,
  datasetRegistryStatusSchema,
  licenceTierSchema,
  mtrackDatasetCatalogResultSchema,
  type MtrackDatasetCatalogEntry,
  type MtrackDatasetCatalogResult,
} from './contracts.js';

const MAX_REGISTRY_BYTES = 1024 * 1024;

export const datasetCatalogInputSchema = z.object({
  query: z.string().trim().min(1).max(200).optional()
    .describe('Case-insensitive text match over dataset id, name, label, modality, tags, and DOI.'),
  tags: z.array(z.string().trim().min(1).max(128)).max(8).default([])
    .describe('Require every listed registry tag. Tag matching is case-insensitive and exact.'),
  tier: licenceTierSchema.optional()
    .describe('Return only this exact registry licence tier.'),
  status: datasetRegistryStatusSchema.optional()
    .describe('Return only this exact registry status.'),
  offset: z.number().int().min(0).max(10_000).default(0)
    .describe('Zero-based offset within the stable filtered registry order.'),
  limit: z.number().int().min(1).max(20).default(8)
    .describe('Maximum entries to return. Use nextOffset to continue; hard limit 20.'),
}).strict();

export type DatasetCatalogInput = z.infer<typeof datasetCatalogInputSchema>;

const rawCalibrationSchema = z.object({
  pixel_size_um: z.number().positive().finite().nullable(),
  frame_interval_s: z.number().positive().finite().nullable(),
  source: z.string().max(128).nullable(),
  note: z.string().max(12_000).nullable().optional(),
}).passthrough();

const rawReferenceCountsSchema = z.object({
  tracks: z.number().int().nonnegative().optional(),
  detections: z.number().int().nonnegative().optional(),
}).passthrough();

const rawDatasetSchema = z.object({
  id: z.string().min(1).max(128),
  name: z.string().min(1).max(1024),
  label: z.string().max(256).nullable().optional(),
  status: datasetRegistryStatusSchema,
  tags: z.array(z.string().min(1).max(128)).max(32),
  modality: z.string().max(256).nullable().optional(),
  licence: z.string().max(512).nullable().optional(),
  licence_source: z.string().max(4000).nullable().optional(),
  licence_tier: licenceTierSchema,
  doi: z.string().max(256).nullable().optional(),
  url: z.string().max(4096).nullable().optional(),
  sha256: z.string().regex(/^[a-f0-9]{64}$/u).nullable().optional(),
  filename: z.string().max(1024).nullable().optional(),
  bytes: z.number().int().nonnegative().nullable().optional(),
  n_frames: z.number().int().positive().nullable().optional(),
  shape_yx: z.tuple([
    z.number().int().positive(),
    z.number().int().positive(),
  ]).nullable().optional(),
  dtype: z.string().max(128).nullable().optional(),
  verified_on: z.string().max(64).nullable().optional(),
  calibration: rawCalibrationSchema,
  ground_truth: z.string().max(128).nullable().optional(),
  ground_truth_note: z.string().max(4000).nullable().optional(),
  ground_truth_counts: rawReferenceCountsSchema.nullable().optional(),
  ground_truth_coords: z.string().max(128).nullable().optional(),
  movie: z.object({
    kind: z.string().max(128).nullable().optional(),
  }).passthrough().nullable().optional(),
  benchmark: z.boolean().optional(),
  exercises: z.array(z.string().min(1).max(1000)).max(16).optional(),
  provenance: z.string().max(4000).nullable().optional(),
  notes: z.string().max(4000).nullable().optional(),
}).passthrough();

const rawRegistrySchema = z.object({
  schema: z.literal('mtrack.datasets.v1'),
  updated_on: z.string().max(64),
  datasets: z.array(rawDatasetSchema).max(1000),
}).passthrough();

type RawDataset = z.infer<typeof rawDatasetSchema>;

function readRegistry(root: string): z.infer<typeof rawRegistrySchema> {
  const path = join(root, 'data', 'registry.json');
  let size: number;
  try {
    const stat = statSync(path);
    if (!stat.isFile()) {
      throw new Error('the path is not a regular file');
    }
    size = stat.size;
  } catch (error) {
    throw new Error(
      `Could not read the packaged dataset registry at ${path}: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
  if (size > MAX_REGISTRY_BYTES) {
    throw new Error(
      `The packaged dataset registry is ${size} bytes, over the ${MAX_REGISTRY_BYTES}-byte metadata limit.`,
    );
  }

  const origin = { label: 'The packaged dataset registry', file: path };
  const value = parseJsonText(decodeJsonBytes(readFileSync(path), origin), origin, { maxBytes: MAX_REGISTRY_BYTES });
  const parsed = rawRegistrySchema.safeParse(value);
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    throw new Error(
      `The packaged dataset registry does not match mtrack.datasets.v1${
        issue === undefined ? '.' : ` at ${issue.path.join('.') || '<root>'}: ${issue.message}`
      }`,
    );
  }
  return parsed.data;
}

function calibrationCompleteness(
  calibration: RawDataset['calibration'],
): MtrackDatasetCatalogEntry['calibration']['completeness'] {
  const spatial = calibration.pixel_size_um !== null;
  const temporal = calibration.frame_interval_s !== null;
  if (spatial && temporal) return 'both';
  if (spatial) return 'spatial-only';
  if (temporal) return 'temporal-only';
  return 'none';
}

function fetchPolicy(
  entry: RawDataset,
): MtrackDatasetCatalogEntry['access']['fetchPolicy'] {
  if (entry.status === 'dead') return 'unavailable';
  if (entry.url === null || entry.url === undefined) return 'no-recorded-url';
  return entry.licence_tier === 'permissive' || entry.licence_tier === 'policy'
    ? 'fetchable-by-default'
    : 'requires-explicit-opt-in';
}

function projectEntry(entry: RawDataset): MtrackDatasetCatalogEntry {
  const referenceCounts = entry.ground_truth_counts;
  const hasReference = entry.ground_truth !== null
    && entry.ground_truth !== undefined;
  return {
    id: entry.id,
    name: entry.name,
    assay: {
      label: entry.label ?? null,
      modality: entry.modality ?? null,
      tags: entry.tags,
    },
    source: {
      doi: entry.doi ?? null,
      url: entry.url ?? null,
      sha256: entry.sha256 ?? null,
      verifiedOn: entry.verified_on ?? null,
      provenance: entry.provenance ?? null,
    },
    acquisition: {
      nFrames: entry.n_frames ?? null,
      shapeYx: entry.shape_yx ?? null,
      dtype: entry.dtype ?? null,
    },
    licence: {
      name: entry.licence ?? null,
      tier: entry.licence_tier,
      source: entry.licence_source ?? null,
    },
    calibration: {
      completeness: calibrationCompleteness(entry.calibration),
      pixelSizeUm: entry.calibration.pixel_size_um,
      frameIntervalS: entry.calibration.frame_interval_s,
      source: entry.calibration.source,
    },
    reference: {
      status: hasReference ? 'present' : 'absent',
      kind: entry.ground_truth ?? null,
      declaredTrueGroundTruth: entry.tags.includes('true-ground-truth'),
      coordinates: entry.ground_truth_coords ?? null,
      counts: referenceCounts === null || referenceCounts === undefined
        ? null
        : {
            tracks: referenceCounts.tracks ?? null,
            detections: referenceCounts.detections ?? null,
          },
      note: entry.ground_truth_note ?? null,
      benchmark: entry.benchmark ?? false,
    },
    access: {
      registryStatus: entry.status,
      movieKind: entry.movie?.kind ?? null,
      filename: entry.filename ?? null,
      bytes: entry.bytes ?? null,
      urlAvailable: entry.url !== null && entry.url !== undefined,
      fetchPolicy: fetchPolicy(entry),
      mayRedistribute: entry.licence_tier === 'permissive',
    },
    workflow: {
      supportedUse: entry.exercises ?? [],
      limit: entry.notes ?? null,
      derivedFrom: 'registry.exercises and registry.notes',
    },
  };
}

function queryText(entry: RawDataset): string {
  return [
    entry.id,
    entry.name,
    entry.label,
    entry.modality,
    entry.doi,
    ...entry.tags,
  ].filter((value): value is string => typeof value === 'string')
    .join('\n')
    .toLocaleLowerCase('en-US');
}

export function loadDatasetCatalog(
  root: string,
  input: DatasetCatalogInput,
): MtrackDatasetCatalogResult {
  const registry = readRegistry(root);
  const query = input.query?.trim() || null;
  const normalisedQuery = query?.toLocaleLowerCase('en-US') ?? null;
  const tags = [...new Set(input.tags.map(tag => tag.trim().toLocaleLowerCase('en-US')))];

  const matched = registry.datasets.filter(entry => {
    if (input.tier !== undefined && entry.licence_tier !== input.tier) return false;
    if (input.status !== undefined && entry.status !== input.status) return false;
    const entryTags = new Set(entry.tags.map(tag => tag.toLocaleLowerCase('en-US')));
    if (!tags.every(tag => entryTags.has(tag))) return false;
    return normalisedQuery === null || queryText(entry).includes(normalisedQuery);
  });
  const selected = matched.slice(input.offset, input.offset + input.limit);
  const nextOffset = input.offset + selected.length < matched.length
    ? input.offset + selected.length
    : null;

  return mtrackDatasetCatalogResultSchema.parse({
    schema: MTRACK_DATASET_CATALOG_SCHEMA,
    registrySchema: registry.schema,
    updatedOn: registry.updated_on,
    filters: {
      query,
      tags,
      tier: input.tier ?? null,
      status: input.status ?? null,
      offset: input.offset,
      limit: input.limit,
    },
    totalDatasets: registry.datasets.length,
    matchedDatasets: matched.length,
    returnedDatasets: selected.length,
    nextOffset,
    datasets: selected.map(projectEntry),
  });
}

function compact(value: string, maximum = 320): string {
  const line = value.replace(/\s+/gu, ' ').trim();
  return line.length <= maximum ? line : `${line.slice(0, maximum - 1)}…`;
}

export function datasetCatalogText(catalog: MtrackDatasetCatalogResult): string {
  if (catalog.datasets.length === 0) {
    return catalog.matchedDatasets === 0
      ? `No dataset of ${catalog.totalDatasets} matched these filters.`
      : `${catalog.matchedDatasets} of ${catalog.totalDatasets} datasets match; offset ${catalog.filters.offset} is past the last one. Call again with a smaller offset.`;
  }
  if (catalog.datasets.length === 1 && catalog.matchedDatasets === 1) {
    return datasetDetailText(catalog.datasets[0]!, catalog.totalDatasets);
  }
  const first = catalog.filters.offset + 1;
  const last = catalog.filters.offset + catalog.returnedDatasets;
  const lines = [
    `${catalog.matchedDatasets} of ${catalog.totalDatasets} datasets match; showing ${first}–${last}. For one dataset's uses, limits, DOI and licence terms, call again with query set to its id.`,
    ...catalog.datasets.map(entry => {
      const frames = entry.acquisition.nFrames === null
        ? ''
        : `; ${entry.acquisition.nFrames} frame${entry.acquisition.nFrames === 1 ? '' : 's'}`;
      return `- ${entry.id}: ${shortName(entry.name)}${frames}; ${calibrationWords(entry)}${referenceWords(entry)}; ${licenceWords(entry)}.`;
    }),
  ];
  if (catalog.nextOffset !== null) lines.push(`More: call again with offset=${catalog.nextOffset}.`);
  return lines.join('\n');
}

/** The name up to its first comma: "EB1-GFP comets, test split, …" lists as "EB1-GFP comets". */
function shortName(name: string): string {
  const head = name.split(',')[0]!.trim();
  return head.length > 0 ? head : name;
}

/** A calibration value rounded to what a reader needs: 0.267 µm/px, 10 s/frame. */
function rounded(value: number): string {
  return String(Number(value.toPrecision(3)));
}

function calibrationWords(entry: MtrackDatasetCatalogEntry): string {
  const { pixelSizeUm, frameIntervalS } = entry.calibration;
  if (pixelSizeUm === null && frameIntervalS === null) return 'uncalibrated';
  const pixel = pixelSizeUm === null ? 'pixel size unknown' : `${rounded(pixelSizeUm)} µm/px`;
  const interval = frameIntervalS === null ? 'frame interval unknown' : `${rounded(frameIntervalS)} s/frame`;
  return `${pixel}, ${interval}`;
}

function referenceWords(entry: MtrackDatasetCatalogEntry): string {
  if (entry.reference.status === 'absent') return '';
  return entry.reference.declaredTrueGroundTruth ? '; true tracks known' : '; reference tracks';
}

/** A citation the licence terms ask for, read from the recorded licence source ("cite Chenouard et al. 2014"). */
function requiredCitation(entry: MtrackDatasetCatalogEntry): string | null {
  const match = /\bcite ([A-Z][^.;,]*? et al\.? \d{4})/u.exec(entry.licence.source ?? '');
  return match === null ? null : match[1]!;
}

function licenceWords(entry: MtrackDatasetCatalogEntry): string {
  const citation = requiredCitation(entry);
  const credit = citation === null ? '' : `; cite ${citation}`;
  if (entry.access.registryStatus === 'dead') return `source offline${credit}`;
  switch (entry.licence.tier) {
    case 'permissive':
    case 'policy':
      return `${entry.licence.name ?? entry.licence.tier}${credit}`;
    case 'noncommercial':
      return `noncommercial research use only, never redistribute${credit}`;
    default:
      return `licence unknown${credit}`;
  }
}

const FETCH_WORDS: Record<MtrackDatasetCatalogEntry['access']['fetchPolicy'], string> = {
  'fetchable-by-default': 'no licence opt-in needed to fetch',
  'requires-explicit-opt-in': 'fetch needs an explicit licence opt-in',
  'no-recorded-url': 'no download address recorded',
  unavailable: 'source offline',
};

function sentence(value: string, maximum = 900): string {
  const line = compact(value, maximum);
  return /[.!?…]$/u.test(line) ? line : `${line}.`;
}

function datasetDetailText(entry: MtrackDatasetCatalogEntry, total: number): string {
  const frames = entry.acquisition.nFrames === null
    ? 'frame count not recorded'
    : `${entry.acquisition.nFrames} frame${entry.acquisition.nFrames === 1 ? '' : 's'}`;
  const dimensions = entry.acquisition.shapeYx === null
    ? 'shape not recorded'
    : `${entry.acquisition.shapeYx[0]}×${entry.acquisition.shapeYx[1]} px`;
  const reference = entry.reference.status === 'absent'
    ? 'none'
    : `${entry.reference.kind ?? 'unspecified'}${entry.reference.declaredTrueGroundTruth ? ' (true tracks known)' : ''}`;
  const citation = requiredCitation(entry);
  return [
    `1 of ${total} datasets matches: ${entry.id} — ${entry.name}`,
    `Shows: ${entry.assay.modality ?? 'modality not recorded'}; ${frames}; ${dimensions}; ${calibrationWords(entry)}; reference ${reference}; tags ${entry.assay.tags.join(', ') || 'none'}.`,
    `Licence: ${entry.licence.name ?? 'not recorded'} (${entry.licence.tier}; ${FETCH_WORDS[entry.access.fetchPolicy]}${entry.access.mayRedistribute ? '' : '; never redistribute'})${entry.source.doi === null ? '' : `; DOI ${entry.source.doi}`}${citation === null ? '' : `; cite ${citation}`}.`,
    ...(entry.licence.source === null ? [] : [`Licence terms: ${sentence(entry.licence.source)}`]),
    `Uses: ${entry.workflow.supportedUse.length === 0 ? 'none recorded.' : sentence(entry.workflow.supportedUse.join('; '))}`,
    `Limits: ${entry.workflow.limit === null ? 'none recorded.' : sentence(entry.workflow.limit)}`,
  ].join('\n');
}

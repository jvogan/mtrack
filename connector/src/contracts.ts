/**
 * The connector's own wire contracts.
 *
 * `mtrack.result.v1` and `mtrack.viewer.v1` are defined in `docs/CONTRACT.md`
 * and owned by the Python core. The `mtrack.mcp.*.v1` documents below are
 * owned by this package: they are the bounded projections that cross the MCP
 * boundary into a model's context or into the MCP App. They deliberately carry
 * no per-point arrays and no imagery — a viewer bundle reaches the app through
 * `mt_viewer_chunk`, never through a tool result.
 */

import { z } from 'zod';

import { MTRACK_LIMITS } from './limits.js';
import { seriesSelection } from './microscope.js';

export const MTRACK_VIEWER_RESOURCE_URI = 'ui://mtrack/viewer.html' as const;

export const MTRACK_RESULT_SCHEMA = 'mtrack.result.v1' as const;
export const MTRACK_BUNDLE_SCHEMA = 'mtrack.viewer.v1' as const;
/** The receipt `mtrack synth` writes; owned by the Python core, like the two above. */
export const MTRACK_ROUNDTRIP_SCHEMA = 'mtrack.synth.v1' as const;

export const MTRACK_VIEW_SCHEMA = 'mtrack.mcp.view.v1' as const;
export const MTRACK_ARTIFACT_SCHEMA = 'mtrack.mcp.artifact.v1' as const;
export const MTRACK_SUMMARY_SCHEMA = 'mtrack.mcp.summary.v1' as const;
export const MTRACK_CHUNK_SCHEMA = 'mtrack.mcp.chunk.v1' as const;
export const MTRACK_TRACK_SCHEMA = 'mtrack.mcp.track.v1' as const;
export const MTRACK_KYMOGRAPH_SCHEMA = 'mtrack.mcp.kymograph.v1' as const;
export const MTRACK_REGIONS_SCHEMA = 'mtrack.mcp.regions.v1' as const;
export const MTRACK_APPLY_KYMOGRAPH_REVIEW_SCHEMA =
  'mtrack.mcp.apply-kymograph-review.v1' as const;
export const MTRACK_DEMO_SCHEMA = 'mtrack.mcp.demo.v1' as const;
export const MTRACK_DEMO_MENU_SCHEMA = 'mtrack.mcp.demo-menu.v1' as const;
export const MTRACK_DATASET_CATALOG_SCHEMA =
  'mtrack.mcp.dataset-catalog.v1' as const;
export const MTRACK_SAVE_SCHEMA = 'mtrack.mcp.save.v1' as const;
export const MTRACK_APPLY_CURATION_SCHEMA = 'mtrack.mcp.apply-curation.v1' as const;
export const MTRACK_OPEN_SCHEMA = 'mtrack.mcp.open.v1' as const;
export const MTRACK_SYNTH_SCHEMA = 'mtrack.mcp.synth.v1' as const;
export const MTRACK_CURATION_ADD_OPS_SCHEMA = 'mtrack.mcp.curation-add-ops.v1' as const;
export const MTRACK_CURATION_REVIEW_SCHEMA = 'mtrack.mcp.curation-review.v1' as const;
export const MTRACK_CURATION_SELECT_SCHEMA = 'mtrack.mcp.curation-select.v1' as const;
export const MTRACK_CURATION_SELECT_REPORT_SCHEMA = 'mtrack.curation.select.v1' as const;
export const MTRACK_REVIEW_GALLERY_SCHEMA = 'mtrack.mcp.review-gallery.v1' as const;
export const MTRACK_REVIEW_SHEET_SCHEMA = 'mtrack.mcp.review-sheet.v1' as const;
/** Written by `python -m mtrack.curation`; owned by the Python core. */
export const MTRACK_CURATION_ADD_OPS_REPORT_SCHEMA = 'mtrack.curation.add_ops.v1' as const;
export const MTRACK_CURATION_REVIEW_REPORT_SCHEMA = 'mtrack.curation.review.v1' as const;
/** Embedded by `mtrack.gallery`; the review sheet is written by the page. */
export const MTRACK_GALLERY_SCHEMA = 'mtrack.gallery.v1' as const;
export const MTRACK_GALLERY_TRIAGE_SCHEMA = 'mtrack.gallery.triage.v1' as const;

const sha256Hex = z.string().regex(/^[a-f0-9]{64}$/u);
const axesOverrideSchema = z.string()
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
  );

/**
 * The licence tiers `mtrack.datasets.LICENCE_TIERS` defines, declared once so a
 * new tier on the Python side cannot be accepted by one schema here and
 * rejected by another. `policy` is the one that surprises: it fetches without
 * an opt-in like `permissive`, and like `noncommercial` it may never be
 * redistributed.
 */
export const LICENCE_TIERS = [
  'permissive', 'policy', 'noncommercial', 'unknown',
] as const;
export const licenceTierSchema = z.enum(LICENCE_TIERS);
export type MtrackLicenceTier = z.infer<typeof licenceTierSchema>;

export const DATASET_REGISTRY_STATUSES = [
  'verified', 'unverified', 'dead',
] as const;
export const datasetRegistryStatusSchema = z.enum(DATASET_REGISTRY_STATUSES);
export type MtrackDatasetRegistryStatus = z.infer<
  typeof datasetRegistryStatusSchema
>;

/**
 * A QC finding from `result.qc.flags`: the full message (truncated only), or
 * its opening sentence when the reply withholds a rate (see `qc.flagsNote`).
 */
export const mtrackFlagSchema = z.object({
  level: z.enum(['info', 'warn', 'error']),
  code: z.string().min(1).max(128),
  message: z.string().min(1).max(2000),
}).strict();

/**
 * The connector's short QC label. It is not the result file's `qc.verdict`,
 * which is a paragraph of prose.
 *
 * For a result that carries `qc.trust` it follows the growth-rate status,
 * because that is the number a person quotes: `pass` when the growth rate is
 * usable, `warn` when it is usable with caveats, `fail` when it is withheld or
 * not measured. For a result written before `qc.trust` existed it is derived
 * from the flag levels, as before: `pass` when no flag is worse than `info`,
 * `warn` when any `warn` is present, `fail` when any `error` is present. Either
 * way it is derived here, so it cannot disagree with what is shown next to it.
 */
export const qcVerdictSchema = z.enum(['pass', 'warn', 'fail']);

/**
 * `qc.trust`, as Python's `mtrack.trust` writes it (docs/CONTRACT.md, "Trust
 * per quantity"). The connector reads it and decides nothing for itself: a rate
 * reaches text or structured content only when its status is `usable` or
 * `usable_with_caveats`. Field names are the result file's own, so the block
 * reads the same in the file, the command line and this reply.
 */
export const TRUST_STATUSES = ['usable', 'usable_with_caveats', 'withheld', 'not_measured'] as const;
export const trustStatusSchema = z.enum(TRUST_STATUSES);
export type MtrackTrustStatus = z.infer<typeof trustStatusSchema>;

export const TRUST_REASON_SOURCES = ['flag', 'calibration', 'linking_gate', 'measurement'] as const;

export const mtrackTrustReasonSchema = z.object({
  code: z.string().min(1).max(128),
  source: z.enum(TRUST_REASON_SOURCES),
  reason: z.string().min(1).max(2000),
}).strict();

export const mtrackQuantityTrustSchema = z.object({
  status: trustStatusSchema,
  blocking: z.array(mtrackTrustReasonSchema).max(32),
  caveats: z.array(mtrackTrustReasonSchema).max(32),
  line: z.string().min(1).max(2000),
  next_step: z.string().min(1).max(2000).optional(),
}).strict().superRefine((quantity, context) => {
  // The contract's own invariant: blocking is non-empty exactly when withheld.
  if ((quantity.status === 'withheld') !== (quantity.blocking.length > 0)) {
    context.addIssue({
      code: 'custom',
      path: ['blocking'],
      message: 'must be non-empty exactly when status is withheld',
    });
  }
});

export const mtrackTrustSchema = z.object({
  growth_rate: mtrackQuantityTrustSchema,
  event_rates: mtrackQuantityTrustSchema,
  /** Labelled tips only; its status follows the growth rate's. */
  shrinkage_rate: mtrackQuantityTrustSchema.optional(),
  routine_notes: z.array(z.string().min(1).max(128)).max(64),
}).strict();
export type MtrackTrust = z.infer<typeof mtrackTrustSchema>;

export const mtrackSourceSchema = z.object({
  filename: z.string().max(1024).nullable(),
  path: z.string().max(4096).nullable(),
  nFrames: z.number().int().nonnegative().nullable(),
  firstFrame: z.number().int().nonnegative().nullable().optional(),
  lastFrame: z.number().int().nonnegative().nullable().optional(),
  sourceNFrames: z.number().int().nonnegative().nullable().optional(),
  heightPx: z.number().int().nonnegative().nullable(),
  widthPx: z.number().int().nonnegative().nullable(),
  channel: z.number().int().nullable(),
  zReduction: z.union([
    z.enum(['max', 'mean', 'middle']),
    z.number().int().nonnegative(),
  ]).nullable(),
  axesOverride: axesOverrideSchema.nullable(),
  rawAxes: axesOverrideSchema.nullable(),
  effectiveAxes: axesOverrideSchema.nullable(),
  axisInterpretationSource: z.enum(['metadata', 'user', 'inferred']).nullable(),
  pixelSizeUm: z.number().finite().nullable(),
  frameIntervalS: z.number().finite().nullable(),
  calibrationSource: z.enum(['metadata', 'user', 'assumed']).nullable(),
  pixelSizeCalibrationSource: z.enum(['metadata', 'user', 'assumed']).nullable(),
  frameIntervalCalibrationSource: z.enum(['metadata', 'user', 'assumed']).nullable(),
}).strict().superRefine((source, context) => {
  if (source.axisInterpretationSource !== null && source.effectiveAxes === null) {
    context.addIssue({
      code: 'custom',
      path: ['axisInterpretationSource'],
      message: 'requires effectiveAxes',
    });
  }
  if (source.axesOverride !== null) {
    if (source.effectiveAxes !== null && source.effectiveAxes !== source.axesOverride) {
      context.addIssue({
        code: 'custom',
        path: ['effectiveAxes'],
        message: 'must equal axesOverride when an override was used',
      });
    }
    if (
      source.axisInterpretationSource !== null
      && source.axisInterpretationSource !== 'user'
    ) {
      context.addIssue({
        code: 'custom',
        path: ['axisInterpretationSource'],
        message: 'must be user when axesOverride was used',
      });
    }
  }
  if (source.axesOverride === null) return;
  if (
    source.channel !== null &&
    source.channel !== 0 &&
    !source.axesOverride.includes('C')
  ) {
    context.addIssue({
      code: 'custom',
      path: ['channel'],
      message: 'must be 0 when axesOverride has no C axis',
    });
  }
  if (
    source.zReduction !== null &&
    source.zReduction !== 'max' &&
    !source.axesOverride.includes('Z')
  ) {
    context.addIssue({
      code: 'custom',
      path: ['zReduction'],
      message: 'must be null or max when axesOverride has no Z axis',
    });
  }
});

export const mtrackSuggestResultSchema = z.object({
  schema: z.literal('mtrack.mcp.suggest.v1'),
  suggestion: z.object({
    sigma_px: z.number().finite().positive(),
    threshold_snr: z.number().finite().positive(),
    plausible_range: z.tuple([z.number().finite(), z.number().finite()]),
    threshold_floor: z.number().finite().nonnegative(),
    noise_response_measurable: z.boolean(),
    knee_found: z.boolean(),
    note: z.string(),
  }).passthrough(),
  sourceFrameIndices: z.array(z.number().int().nonnegative()).max(100_000),
  sourceNFrames: z.number().int().nonnegative(),
  series: seriesSelection.optional(),
}).strict();

export const mtrackCheckResultSchema = z.object({
  sweeps: z.array(z.enum(['linking', 'threshold'])).max(2).optional(),
  // What each sweep was run on, so a file that holds both sweeps can be matched to a result one sweep at a time.
  identities: z.object({ linking: z.object({}).passthrough().optional(), threshold: z.object({}).passthrough().optional() }).strict().optional(),
  threshold_sweep: z.object({
    linking_distance_px: z.number().finite().nullable(),
    reference_threshold_snr: z.number().finite().nullable(),
    threshold_floor: z.number().finite().nullable(),
    range: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
    not_run_reason: z.string().max(4000).nullable(),
  }).passthrough().nullable().optional(),
  threshold_runs: z.array(z.object({
    factor: z.number().finite().positive(),
    threshold_snr: z.number().finite().positive(),
    threshold_source: z.enum(['used', 'suggest_range_low', 'suggest_range_high', 'fallback_low', 'fallback_high']).optional(),
    below_noise_floor: z.boolean().optional(),
    linking_distance_px: z.number().finite().nullable(),
    growth_rate: z.object({
      status: z.enum(['usable', 'usable_with_caveats', 'withheld', 'not_measured']),
      median_um_min: z.number().finite().nullable(),
      iqr_um_min: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
      n_segments: z.number().int().nonnegative().nullable(),
      line: z.string(),
    }).passthrough(),
  }).passthrough()).max(5).optional(),
  threshold_spread: z.object({
    n_runs_with_rate: z.number().int().nonnegative(),
    median_low_um_min: z.number().finite().nullable(),
    median_high_um_min: z.number().finite().nullable(),
    percent_of_reference: z.number().finite().nullable(),
  }).passthrough().optional(),
  threshold_conclusion: z.string().max(4000).optional(),
  schema: z.literal('mtrack.check.v1'),
  runs: z.array(z.object({
    factor: z.number().finite().positive(),
    linking_distance_px: z.number().finite().nullable(),
    growth_rate: z.object({
      status: z.enum(['usable', 'usable_with_caveats', 'withheld', 'not_measured']),
      median_um_min: z.number().finite().nullable(),
      iqr_um_min: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
      n_segments: z.number().int().nonnegative().nullable(),
      line: z.string(),
    }).passthrough(),
  }).passthrough()).max(5),
  spread: z.object({
    n_runs_with_rate: z.number().int().nonnegative(),
    median_low_um_min: z.number().finite().nullable(),
    median_high_um_min: z.number().finite().nullable(),
    percent_of_reference: z.number().finite().nullable(),
  }).passthrough(),
  conclusion: z.string(),
}).passthrough();

export const mtrackMethodsResultSchema = z.object({
  schema: z.literal('mtrack.mcp.methods.v1'),
  paragraph: z.string().min(1).max(24_000),
  trust: mtrackTrustSchema.nullable(),
  // Which sweeps of the check Methods quoted, and which it left out because they were run on another movie or settings.
  check_sweeps: z.array(z.enum(['linking', 'threshold'])).max(2).optional(),
  check_left_out: z.array(z.enum(['linking', 'threshold'])).max(2).optional(),
}).strict();

export const mtrackCountsSchema = z.object({
  nDetections: z.number().int().nonnegative().nullable(),
  nTracks: z.number().int().nonnegative().nullable(),
  nTracksAnalysed: z.number().int().nonnegative().nullable(),
  nSegments: z.number().int().nonnegative().nullable(),
}).strict();

/**
 * The QC block, including what the linking distance actually gates.
 *
 * `linkingDistancePx` alone is not interpretable. Under `lap_motion` — the
 * default linker — candidates are gated by displacement and by the *residual*
 * between a predicted position and the observed one, so the nominal value is not
 * a raw-displacement ceiling alone; under `lap_brownian` or `trackpy` it is. The
 * Python QC layer records that distinction in `linking_gate_type`, and dropping it here is what let a reader
 * compare 20 px raw steps against a 9 px "linking distance" and conclude the
 * linker was broken. All four carrier fields are nullable because documents
 * written before the QC layer recorded them are still on disk and must still
 * parse; absent means unknown, never "displacement".
 */
export const mtrackPathSpeedReportSchema = z.object({
  rawMedianUmMin: z.number().finite().nullable(),
  reportableMedianUmMin: z.number().finite().nullable(),
  nTracksConsidered: z.number().int().nonnegative(),
  nTracksEligible: z.number().int().nonnegative(),
  nTracksExcluded: z.number().int().nonnegative(),
  nTracksUnavailable: z.number().int().nonnegative(),
  exclusionReason: z.literal('path_speed_unreliable'),
  populationScope: z.enum(['all_tracks', 'non_rejected']),
}).strict();

export const mtrackQcSchema = z.object({
  verdict: qcVerdictSchema,
  /**
   * `qc.trust` from the result. Null (or absent) for a result written before
   * mtrack recorded it; such a result is reported as before, with a sentence
   * saying so.
   */
  trust: mtrackTrustSchema.nullable().optional(),
  flags: z.array(mtrackFlagSchema).max(64),
  flagsTruncated: z.boolean(),
  /**
   * Present when either rate is withheld or not measured. Each flag message is
   * then its opening sentence only, as the command line prints it, because a
   * full message can state the withheld number; this sentence says so once.
   */
  flagsNote: z.string().min(1).max(400).optional(),
  meanSnr: z.number().finite().nullable(),
  linkingDistancePx: z.number().finite().nullable(),
  linkingDistanceUm: z.number().finite().nullable(),
  linkingMethod: z.string().max(64).nullable(),
  linkingGateType: z.string().max(64).nullable(),
  effectiveLinkingDistancePx: z.number().finite().nullable(),
  effectiveLinkingGate: z.string().max(512).nullable(),
  fractionTracksLt5Frames: z.number().finite().nullable(),
  driftPxPerFrame: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
  /**
   * `qc.assay`, `qc.assay_label` and `qc.plausible_growth_um_min`: the band
   * `implausible_speed` used. Absent when the result records no assay; the
   * range is null when the run measured no speed in µm/min.
   */
  assay: z.string().min(1).max(64).optional(),
  assayLabel: z.string().min(1).max(200).optional(),
  plausibleGrowthUmMin: z.tuple([z.number().finite(), z.number().finite()]).nullable().optional(),
  pathSpeedReport: mtrackPathSpeedReportSchema.optional(),
}).strict();

/**
 * Scalar summary statistics, flattened. `growth_rate_um_min.mean` in the result
 * becomes `growth_rate_um_min.mean` here; anything non-numeric is dropped rather
 * than passed through, so the map can never smuggle an array of points.
 */
export const mtrackSummarySchema = z.record(z.string().max(128), z.number().finite());

/**
 * The bounded, allowlisted part of `params.detect_suggestion`.
 *
 * This is provenance rather than another result statistic. In particular,
 * `kneeFound: false` plus a `static_background*` source means the detector did
 * not find a threshold that cleanly separates signal from background. Nullable
 * values keep that limitation visible even if an older or hand-written result
 * omitted one of the supporting numbers; the connector must not invent it.
 */
export const mtrackThresholdProvenanceSchema = z.object({
  /** The automatic sweep's suggestion (`params.detect_suggestion.threshold_snr`), not necessarily the value used. */
  thresholdSnr: z.number().finite().positive().nullable(),
  /** The threshold detection used (`params.detect.threshold_snr`). */
  appliedThresholdSnr: z.number().finite().positive().nullable(),
  /**
   * Who chose it (`params.detect.threshold_snr_source`): "user", "suggested" or
   * "detector_default". Null for results written before Python recorded it.
   */
  appliedThresholdSource: z.enum(['user', 'suggested', 'detector_default']).nullable(),
  source: z.string().min(1).max(64).nullable(),
  knee: z.number().finite().positive().nullable(),
  floor: z.number().finite().positive().nullable(),
  kneeFound: z.boolean(),
  plausibleRange: z.tuple([
    z.number().finite().positive(),
    z.number().finite().positive(),
  ]).nullable(),
  note: z.string().min(1).max(2000).nullable(),
  overrideParameter: z.literal('threshold_snr'),
}).strict();

/** Reproducibility receipt written into every new scientific document. */
export const mtrackExecutionReceiptSchema = z.object({
  semantic_version: z.string().min(1).max(64),
  source_revision: z.string().regex(/^[0-9a-f]{40}$/u).nullable(),
  source_dirty: z.boolean().nullable(),
  source_tree_sha256: sha256Hex,
  python_version: z.string().min(1).max(64),
  platform: z.string().min(1).max(512),
  implementation: z.string().min(1).max(64),
  dependencies: z.object({
    numpy: z.string().max(64).nullable(),
    scipy: z.string().max(64).nullable(),
    pandas: z.string().max(64).nullable(),
    'scikit-image': z.string().max(64).nullable(),
    tifffile: z.string().max(64).nullable(),
    imageio: z.string().max(64).nullable(),
    pillow: z.string().max(64).nullable(),
  }).strict(),
  parameter_profile_sha256: sha256Hex,
}).strict();

/** The resolved scientific meaning of a one-call tracking run. */
export const mtrackMeasurementContractSchema = z.object({
  markerMode: z.enum(['comet', 'labelled_tip']),
  // mtrack's own detectors, or a lowercase identifier naming an external point
  // detector whose detections mtrack linked (the Spotiflow example records
  // "spotiflow"). Refusing the name refused the whole document, so every
  // reader tool rejected a result the docs present as a working path.
  detectorMethod: z.union([
    z.enum(['dog', 'log', 'steerable']),
    z.string().regex(/^[a-z][a-z0-9_.-]{0,63}$/u),
  ]),
  coordinateSource: z.enum(['centroid', 'tip', 'auto']),
  coordinateSourceUsed: z.enum(['centroid', 'tip']).nullable(),
  projection: z.enum(['pca', 'net']),
  orientationSource: z.enum(['net_displacement', 'first_phase', 'explicit_vector', 'unresolved']),
  growthDirectionYX: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
  dynamicsStatus: z.enum(['pending', 'measured', 'completed_no_segments', 'withheld', 'disabled']),
}).strict();

/** A lowercase external point-detector name; never one of mtrack's own. */
export const EXTERNAL_DETECTOR_NAME_PATTERN = /^[a-z][a-z0-9_.-]{0,63}$/u;
export const BUILTIN_DETECTORS = ['dog', 'log', 'steerable'] as const;

/**
 * What a run analysed when it did not analyse the whole field with mtrack's
 * own detector. Present only when a supplied input changed that: detections
 * from another tool (`params.detect.source == "external"`) or a region of
 * interest (`params.roi` and `summary.analysis_region`). Every connector text
 * surface states both before any count, because each changes what every
 * count describes.
 */
export const mtrackAnalysisInputsSchema = z.object({
  detections: z.object({
    source: z.literal('external'),
    detectorName: z.string().regex(EXTERNAL_DETECTOR_NAME_PATTERN),
    detectorVersion: z.string().max(200).nullable(),
    detectorCheckpoint: z.string().max(200).nullable(),
    detectionsFilename: z.string().max(1024).nullable(),
    detectionsFileSha256: sha256Hex.nullable(),
    nRowsSupplied: z.number().int().nonnegative().nullable(),
  }).strict().nullable(),
  region: z.object({
    kind: z.literal('roi'),
    nPolygons: z.number().int().nonnegative().nullable(),
    shapes: z.array(z.enum(['rectangle', 'polygon'])).max(64),
    areaPx2: z.number().finite().nonnegative().nullable(),
    /** Null when the spatial axis is not calibrated. */
    areaUm2: z.number().finite().nonnegative().nullable(),
    fieldAreaPx2: z.number().finite().nonnegative().nullable(),
    fractionOfField: z.number().finite().nonnegative().nullable(),
    nDetectionsBeforeRoi: z.number().int().nonnegative().nullable(),
    nDetectionsOutsideRoi: z.number().int().nonnegative().nullable(),
  }).strict().nullable(),
}).strict();

export const mtrackDocumentSchema = z.object({
  schema: z.enum([MTRACK_RESULT_SCHEMA, MTRACK_BUNDLE_SCHEMA]),
  mtrackVersion: z.string().max(64).nullable(),
  generatedAt: z.string().max(64).nullable(),
  resultId: z.string().regex(/^sha256:[0-9a-f]{64}$/).nullable(),
  path: z.string().max(4096),
  bytes: z.number().int().nonnegative(),
  sha256: sha256Hex,
  source: mtrackSourceSchema,
  counts: mtrackCountsSchema,
  summary: mtrackSummarySchema,
  summaryTruncated: z.boolean(),
  qc: mtrackQcSchema,
  thresholdProvenance: mtrackThresholdProvenanceSchema.optional(),
  execution: mtrackExecutionReceiptSchema.optional(),
  measurementContract: mtrackMeasurementContractSchema.optional(),
  analysisInputs: mtrackAnalysisInputsSchema.optional(),
}).strict();

/** Everything the MCP App needs in order to pull the bundle over `mt_viewer_chunk`. */
export const mtrackBundleHandleSchema = z.object({
  id: sha256Hex,
  bytes: z.number().int().positive(),
  sha256: sha256Hex,
  chunkBytes: z.number().int().positive(),
  nChunks: z.number().int().positive(),
  hasMovie: z.boolean(),
  movieFrames: z.number().int().nonnegative().nullable(),
}).strict();

export const mtrackViewResultSchema = z.object({
  schema: z.literal(MTRACK_VIEW_SCHEMA),
  /**
   * `live-app-request`: the connector parsed the document and asked the host
   * for the App; it is not a claim that a frame became visible. `file`: the
   * client did not declare MCP Apps support, so the page went to `outputPath`
   * as mt_export_viewer writes it, with no bundle handle.
   */
  delivery: z.enum(['live-app-request', 'file']),
  visibleMountConfirmed: z.literal(false),
  runtimeBuildId: sha256Hex,
  document: mtrackDocumentSchema,
  bundle: mtrackBundleHandleSchema.optional(),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
  bytes: z.number().int().positive().optional(),
  moviePath: z.string().max(4096).optional(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

export const mtrackSummaryResultSchema = z.object({
  schema: z.literal(MTRACK_SUMMARY_SCHEMA),
  document: mtrackDocumentSchema,
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

/**
 * The reply from replaying a curation log onto a result.
 *
 * `document` is the curated result, so the caller reads the corrected summary
 * and QC verdict from the same shape `mt_summarize` returns. `status` is
 * separate from the presence of `document` because a replay can fail after the
 * child process has started, and a failed replay must never be reported with a
 * summary from the file that happened to be at the output path already.
 */
export const mtrackApplyCurationResultSchema = z.object({
  schema: z.literal(MTRACK_APPLY_CURATION_SCHEMA),
  status: z.enum(['applied', 'failed']),
  interpreter: z.string().min(1),
  outputPath: z.string().min(1).nullable(),
  viewerBundlePath: z.string().min(1).optional(),
  /** Operation counts read from the curation log, before it was replayed. */
  operations: z.object({
    total: z.number().int().nonnegative(),
    pointsAdded: z.number().int().nonnegative(),
    pointsMoved: z.number().int().nonnegative(),
    pointsDeleted: z.number().int().nonnegative(),
    splits: z.number().int().nonnegative(),
    merges: z.number().int().nonnegative(),
    /** `new_track` operations: tracks a curator created for a missed comet. */
    tracksCreated: z.number().int().nonnegative(),
    verified: z.number().int().nonnegative(),
    rejected: z.number().int().nonnegative(),
    /** Operations whose `author.kind` is "assistant"; the rest are a person's. */
    byAssistant: z.number().int().nonnegative(),
  }).strict().nullable(),
  /**
   * Tracks holding an assistant decision no person has confirmed, read from
   * the curated result's `params.curation.authorship`. Null when the replay
   * failed or the result records no authorship (no assistant was involved).
   */
  tracksAwaitingPerson: z.number().int().nonnegative().nullable().optional(),
  droppedRejected: z.boolean(),
  document: mtrackDocumentSchema.nullable(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

/**
 * The self-contained HTML delivery. Distinct from `mtrack.mcp.view.v1` in the
 * one way that matters: `delivery` says the viewer is embedded in the reply as
 * an HTML resource, so it does not depend on the host mounting an MCP App.
 * `visibleMountConfirmed` is still `false` — a returned resource is not a
 * rendered frame, and only the caller can confirm the latter.
 */
export const mtrackArtifactResultSchema = z.object({
  schema: z.literal(MTRACK_ARTIFACT_SCHEMA),
  delivery: z.literal('embedded-html-resource'),
  visibleMountConfirmed: z.literal(false),
  runtimeBuildId: sha256Hex,
  filename: z.string().min(1).max(160),
  bytes: z.number().int().positive(),
  htmlSha256: sha256Hex,
  hasMovie: z.boolean(),
  movieFrames: z.number().int().nonnegative().nullable(),
  document: mtrackDocumentSchema,
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

/**
 * What mt_export_viewer returns: the page goes to a file and the reply names
 * it, so the page and scientific document stay out of the reply.
 */
export const mtrackArtifactDeliveryResultSchema = z.object({
  schema: z.literal(MTRACK_ARTIFACT_SCHEMA),
  delivery: z.literal('file'),
  bytes: z.number().int().positive(),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
}).strict();

export const mtrackChunkResultSchema = z.object({
  schema: z.literal(MTRACK_CHUNK_SCHEMA),
  bundleId: sha256Hex,
  index: z.number().int().nonnegative(),
  nChunks: z.number().int().positive(),
  totalBytes: z.number().int().positive(),
  sourceBytes: z.number().int().positive(),
  encoding: z.literal('base64'),
  data: z.string(),
}).strict();

/**
 * `viewerStatus` is a second, independent verdict, and it exists because the two
 * can honestly disagree. The pipeline writes the result before the bundle, so a
 * bundle that fails to encode, never lands, or will not parse leaves a perfectly
 * good result behind it. Folding both into `status` would force a choice between
 * throwing that result away and claiming a viewer that is not there.
 *
 *   `not_requested` — no `viewer_bundle_path` was given; nothing was kept
 *   `ready`         — written, read and registered; `bundle` is present
 *   `missing`       — the run exited 0 and no bundle is on disk
 *   `stale`         — a bundle is on disk that this run did not write, or that
 *                     describes a different movie than the result does
 *   `malformed`     — this run wrote a bundle, and it will not load
 *   `unavailable`   — the bundle is fine and this connector could not deliver it
 *   `unknown`       — a bundle was asked for and the run failed before the
 *                     question could be settled
 *
 * The distinctions are not cosmetic: each of these has a different recovery, and
 * a caller told `missing` when the truth was `unavailable` would re-run an
 * hour-long job that was never the problem.
 *
 * It is absent when no bundle was asked for, and also — worth stating rather than
 * leaving to be discovered — on every failure that happens before or instead of a
 * spawn: a refused path, an unreadable movie, a vendor format, a rejected spawn.
 * Those return an unstructured error with no `structuredContent` at all, so there
 * is no field to carry a state, and `unknown` is therefore not a complete account
 * of "a bundle was requested and its fate is unsettled". A caller must treat a
 * missing result as telling it nothing about the bundle rather than as `ready`.
 */
/** The longest single argv entry a track receipt may record (see `argv` below). */
export const MTRACK_ARGV_ENTRY_MAX_CHARS = 32_768;

export const mtrackTrackResultSchema = z.object({
  schema: z.literal(MTRACK_TRACK_SCHEMA),
  status: z.enum(['ok', 'failed']),
  interpreter: z.string().max(4096),
  moviePath: z.string().max(4096),
  outputPath: z.string().max(4096),
  // 4096, not 1024: argv carries the paths, and the input schema accepts paths up
  // to 4096. A tighter cap here would reject a legitimate run after it had
  // already written its files.
  // 160 entries of up to 32 KiB: up to 64 `--roi=` shapes (2,048 vertices in
  // all) ride beside the fixed flags. One legal 512-vertex polygon whose
  // coordinates print in the longest String(number) form inside the ±1e6
  // bound, 25 characters ("-0.0000012345678901234567"), makes a
  // 26,629-character `--roi=` entry (512 × 51 + 511 separators + 6).
  argv: z.array(z.string().max(MTRACK_ARGV_ENTRY_MAX_CHARS)).max(160),
  exitCode: z.number().int().nullable(),
  signal: z.string().max(32).nullable(),
  timedOut: z.boolean(),
  durationMs: z.number().int().nonnegative(),
  stderrTail: z.string().max(4000),
  document: mtrackDocumentSchema.optional(),
  viewerStatus: z
    .enum(['not_requested', 'ready', 'missing', 'stale', 'malformed', 'unavailable', 'unknown'])
    .optional(),
  viewerBundlePath: z.string().max(4096).optional(),
  bundle: mtrackBundleHandleSchema.optional(),
  runtimeBuildId: sha256Hex.optional(),
  measurementContract: mtrackMeasurementContractSchema.optional(),
  /** Same meaning as in `mtrack.mcp.view.v1`: the app was asked, not observed. */
  visibleMountConfirmed: z.literal(false).optional(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

/**
 * A growth-rate figure with the spread it was measured over.
 *
 * `sem` is not decoration. One simulated movie holds on the order of a hundred
 * growth episodes drawn from a distribution several µm/min wide, so its mean is
 * pinned to roughly ±3% and no better. A caller that quotes the difference
 * between truth and recovery without this number will present a lucky seed as
 * an accuracy. Every field is nullable because the Python layer nulls the rates
 * — keeping the counts — whenever the run's own QC withholds them.
 */
const synthRateSchema = z.object({
  mean: z.number().finite().nullable(),
  sd: z.number().finite().nonnegative().nullable(),
  median: z.number().finite().nullable(),
  n: z.number().int().nonnegative(),
  sem: z.number().finite().nonnegative().nullable(),
  source: z.string().max(200).nullable(),
}).strict();

/**
 * One of the three calibration states, when `strip_calibration` ran.
 *
 * `medianSpeedUmMin` is null for the uncalibrated state because the pipeline
 * refuses to compute it, and that refusal is the finding rather than a gap.
 * `qcFlagCodes` is carried per state so a caller can see for itself that the
 * correct and the wrong-pixel-size runs raise the same flags — which is the
 * whole lesson, and not a claim this connector should be making on its own.
 */
const synthCalibrationStateSchema = z.object({
  state: z.enum(['no_calibration', 'correct_calibration', 'wrong_pixel_size']),
  note: z.string().max(400),
  pixelSizeUm: z.number().finite().positive().nullable(),
  frameIntervalS: z.number().finite().positive().nullable(),
  medianSpeedUmMin: z.number().finite().nullable(),
  withheldBecause: z.array(z.string().max(600)).max(8),
  qcFlagCodes: z.array(z.string().max(64)).max(MTRACK_LIMITS.maxFlags),
}).strict();

/**
 * Bounded receipt for `mt_synth`.
 *
 * Two blocks that a reader must not separate: `truth` and `recovered` are the
 * same quantity measured two ways on one movie, and `agreement` is the only
 * place their difference appears with the uncertainty attached. `withheldBecause`
 * outranks all of them — when it is non-empty the run produced no defensible
 * rate, every rate field is null, and a caller must report the refusal rather
 * than reach past it for a number.
 */
export const mtrackSynthResultSchema = z.object({
  schema: z.literal(MTRACK_SYNTH_SCHEMA),
  status: z.enum(['ok', 'failed']),
  interpreter: z.string().max(4096),
  outputDir: z.string().max(4096),
  argv: z.array(z.string().max(4096)).max(64),
  exitCode: z.number().int().nullable(),
  signal: z.string().max(32).nullable(),
  timedOut: z.boolean(),
  durationMs: z.number().int().nonnegative(),
  stderrTail: z.string().max(4000),
  preset: z.string().max(64).optional(),
  seed: z.number().int().optional(),
  /** Which seed this was: the preset's own, or one the caller chose. */
  seedSource: z.string().max(120).optional(),
  moviePath: z.string().max(4096).optional(),
  groundTruthPath: z.string().max(4096).optional(),
  resultPath: z.string().max(4096).optional(),
  viewerBundlePath: z.string().max(4096).optional(),
  uncalibratedMoviePath: z.string().max(4096).optional(),
  receiptPath: z.string().max(4096).optional(),
  truth: z.object({
    growthRateUmMin: synthRateSchema,
    nCometTracks: z.number().int().nonnegative(),
    nMicrotubules: z.number().int().nonnegative(),
    catastropheFreqPerMin: z.number().finite().nullable(),
  }).strict().optional(),
  recovered: z.object({
    growthRateUmMin: synthRateSchema,
    /**
     * The result's scientific identity, which excludes `generated_at`. Two runs
     * of the same preset, seed and overrides write different result *bytes* and
     * share this value, so it is what settles "did that reproduce?".
     */
    resultId: z.string().regex(/^sha256:[0-9a-f]{64}$/u).nullable(),
    nDetections: z.number().int().nonnegative(),
    nTracks: z.number().int().nonnegative(),
    nTracksAnalysed: z.number().int().nonnegative(),
    medianSpeedUmMin: z.number().finite().nullable(),
    cometDisappearanceFreqPerMin: z.number().finite().nullable(),
  }).strict().optional(),
  agreement: z.object({
    growthRateDifferenceUmMin: z.number().finite().nullable(),
    growthRateRelativeError: z.number().finite().nullable(),
    differenceExceedsStandardError: z.boolean().nullable(),
    ksStatistic: z.number().finite().nullable(),
    recall: z.number().finite().nullable(),
    precision: z.number().finite().nullable(),
    f1: z.number().finite().nullable(),
    localisationRmsePx: z.number().finite().nullable(),
    trackPurity: z.number().finite().nullable(),
    targetEffectiveness: z.number().finite().nullable(),
    withheldBecause: z.array(z.string().max(600)).max(8),
  }).strict().optional(),
  calibrationStates: z.array(synthCalibrationStateSchema).max(3).optional(),
  qcFlags: z.array(mtrackFlagSchema).max(MTRACK_LIMITS.maxFlags).optional(),
  /**
   * `qc.trust` of the tracked result (`resultPath`): whether its growth rate and
   * event rates can be used. Null when that result predates `qc.trust`.
   */
  trust: mtrackTrustSchema.nullable().optional(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

/**
 * Bounded receipt for `mt_kymograph`.
 *
 * The float32 matrices and projection PNG remain in the on-disk record and the
 * page. They are intentionally absent from this shape so a model sees only
 * provenance, calibration state and artifact identity. The page is a file
 * beside the record (delivery "file", at artifact.path): attached, it made a
 * 1 MB reply on the control neuron.
 */
export const mtrackKymographResultSchema = z.object({
  schema: z.literal(MTRACK_KYMOGRAPH_SCHEMA),
  status: z.literal('ok'),
  delivery: z.literal('file'),
  visibleMountConfirmed: z.literal(false),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  recordPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  recordBytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
  recordSha256: sha256Hex,
  kymographId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  nRois: z.number().int().positive().max(MTRACK_LIMITS.maxKymographRois),
  markerMode: z.enum(['lattice', 'labelled_tip', 'comet', 'unknown']),
  source: z.object({
    filename: z.string().max(1024).nullable(),
    path: z.string().max(MTRACK_LIMITS.maxPathChars).nullable(),
    sha256: sha256Hex.nullable(),
    nFrames: z.number().int().positive(),
    heightPx: z.number().int().positive(),
    widthPx: z.number().int().positive(),
    channel: z.number().int().nonnegative(),
    zReduction: z.union([
      z.enum(['max', 'mean', 'middle']),
      z.number().int().nonnegative(),
    ]).nullable(),
    axesOverride: axesOverrideSchema.nullable(),
    rawAxes: axesOverrideSchema.nullable(),
    effectiveAxes: axesOverrideSchema.nullable(),
    axisInterpretationSource: z.enum(['metadata', 'user', 'inferred']).nullable(),
  }).strict(),
  calibration: z.object({
    pixelSizeUm: z.number().positive().finite().nullable(),
    frameIntervalS: z.number().positive().finite().nullable(),
    calibrationSource: z.enum(['metadata', 'user', 'assumed']),
    pixelSizeCalibrationSource: z.enum(['metadata', 'user', 'assumed']),
    frameIntervalCalibrationSource: z.enum(['metadata', 'user', 'assumed']),
    physicalRateCalibrated: z.boolean(),
  }).strict(),
  artifact: z.object({
    filename: z.string().min(1).max(160),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxArtifactBytes),
    sha256: sha256Hex,
    path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  }).strict(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict().superRefine((result, context) => {
  const source = result.source;
  if (source.path === null && source.sha256 === null) {
    context.addIssue({
      code: 'custom',
      path: ['source', 'sha256'],
      message: 'is required when the portable record redacts source.path',
    });
  }
  if (source.axisInterpretationSource !== null && source.effectiveAxes === null) {
    context.addIssue({
      code: 'custom',
      path: ['source', 'axisInterpretationSource'],
      message: 'requires effectiveAxes',
    });
  }
  if (source.axesOverride !== null) {
    if (
      source.effectiveAxes !== null
      && source.effectiveAxes !== source.axesOverride
    ) {
      context.addIssue({
        code: 'custom',
        path: ['source', 'effectiveAxes'],
        message: 'must equal axesOverride when an override was used',
      });
    }
    if (
      source.axisInterpretationSource !== null
      && source.axisInterpretationSource !== 'user'
    ) {
      context.addIssue({
        code: 'custom',
        path: ['source', 'axisInterpretationSource'],
        message: 'must be user when axesOverride was used',
      });
    }
  }
  if (source.axesOverride === null) return;
  if (source.channel !== 0 && !source.axesOverride.includes('C')) {
    context.addIssue({
      code: 'custom',
      path: ['source', 'channel'],
      message: 'must be 0 when axesOverride has no C axis',
    });
  }
  if (
    source.zReduction !== null &&
    source.zReduction !== 'max' &&
    !source.axesOverride.includes('Z')
  ) {
    context.addIssue({
      code: 'custom',
      path: ['source', 'zReduction'],
      message: 'must be null or max when axesOverride has no Z axis',
    });
  }
});

/** Bounded receipt for Python-authoritative kymograph review application. */
export const mtrackApplyKymographReviewResultSchema = z.object({
  schema: z.literal(MTRACK_APPLY_KYMOGRAPH_REVIEW_SCHEMA),
  status: z.literal('ok'),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  sourceRecordPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  sourceKymographId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  reviewPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  outputBytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
  outputSha256: sha256Hex,
  kymographId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  nRois: z.number().int().positive().max(MTRACK_LIMITS.maxKymographRois),
  nMeasurements: z.number().int().nonnegative().max(100_000),
  reviewComplete: z.boolean(),
  markerMode: z.enum(['lattice', 'labelled_tip', 'comet', 'unknown']),
  classifications: z.object({
    unclassified: z.number().int().nonnegative(),
    growth: z.number().int().nonnegative(),
    pause: z.number().int().nonnegative(),
    shrink: z.number().int().nonnegative(),
  }).strict(),
  csv: z.object({
    path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
    sha256: sha256Hex,
  }).strict().optional(),
  /** Every automatic streak segment, written beside `csv`. */
  autoSegmentsCsv: z.object({
    path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
    sha256: sha256Hex,
  }).strict().optional(),
  html: z.object({
    path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
    sha256: sha256Hex,
  }).strict().optional(),
  durationMs: z.number().int().nonnegative(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict().superRefine((receipt, context) => {
  const classified = Object.values(receipt.classifications)
    .reduce((total, count) => total + count, 0);
  if (classified !== receipt.nMeasurements) {
    context.addIssue({
      code: 'custom',
      path: ['classifications'],
      message: 'classification counts must sum to nMeasurements',
    });
  }
});

/**
 * The four limits `mt_regions` states in every successful reply. Kept here so
 * the server, the doctor, and the regression tests read one list, and kept in
 * the same words as `mtrack.regions.CLI_LIMITS` in Python.
 */
export const MTRACK_REGIONS_LIMITS = [
  'Masks are spatial context only: membership samples the tracker\'s own detector coordinates, and mask centroids never replace comet coordinates.',
  'Regions from one field of view are descriptive groups, not biological replicates; aggregate per cell and per replicate before any test.',
  'TYX labels count as tracked cells only when a video segmenter or cell tracker preserved identities and the caller confirmed it.',
  'Overlapping masks leave the shared pixels ambiguous; points there are assigned to no region.',
] as const;

export const MTRACK_REGIONS_RECORD_SCHEMA = 'mtrack.regions.v1' as const;

const nullableFinite = z.number().finite().nullable();

/**
 * Bounded receipt for `mt_regions`: label-image membership over an existing
 * tracking result. Point and track tables stay in the record on disk; this
 * carries counts, per-region headline numbers, and identities only.
 */
export const mtrackRegionsResultSchema = z.object({
  schema: z.literal(MTRACK_REGIONS_SCHEMA),
  status: z.literal('ok'),
  delivery: z.enum(['embedded-html-resource', 'record-only']),
  visibleMountConfirmed: z.literal(false),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  resultPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  labelsPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  moviePath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  outputBytes: z.number().int().positive().max(MTRACK_LIMITS.maxInputBytes),
  outputSha256: sha256Hex,
  reportId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  sourceResultId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  segmentationModelRun: z.literal(false),
  labels: z.object({
    axes: z.enum(['YX', 'TYX']),
    shape: z.array(z.number().int().positive()).min(2).max(3),
    nRegions: z.number().int().nonnegative(),
    nAmbiguousPixels: z.number().int().nonnegative(),
    overlapPolicy: z.string().min(1).max(64),
    temporalIdentityConfirmed: z.boolean(),
  }).strict(),
  provenance: z.object({
    model: z.string().min(1).max(200),
    checkpoint: z.string().max(200).nullable(),
    inputChannel: z.string().max(200).nullable(),
    reviewStatus: z.enum(['unreviewed', 'reviewed', 'corrected', 'manual']),
  }).strict(),
  summary: z.object({
    nTracks: z.number().int().nonnegative(),
    nObservedPoints: z.number().int().nonnegative(),
    nAssignedPoints: z.number().int().nonnegative(),
    nOutsidePoints: z.number().int().nonnegative(),
    nAmbiguousPoints: z.number().int().nonnegative(),
    nBoundaryPoints: z.number().int().nonnegative(),
    nGapPoints: z.number().int().nonnegative(),
    trackStatusCounts: z.object({
      stable: z.number().int().nonnegative(),
      crossing: z.number().int().nonnegative(),
      mixed: z.number().int().nonnegative(),
      unassigned: z.number().int().nonnegative(),
      noObservations: z.number().int().nonnegative(),
    }).strict(),
  }).strict(),
  regions: z.array(z.object({
    regionId: z.number().int().positive(),
    name: z.string().max(200),
    nObservedPoints: z.number().int().nonnegative(),
    nMeasurementTracks: z.number().int().nonnegative(),
    nMixedOrCrossingTracks: z.number().int().nonnegative(),
    growthRateMedianUmMin: nullableFinite,
    growthRateN: z.number().int().nonnegative(),
    medianPathSpeedUmMin: nullableFinite,
  }).strict()).max(64),
  regionsTruncated: z.boolean(),
  /**
   * `qc.trust` of the source result. Per-region rates follow it: a region's
   * growth-rate median is null unless the source growth rate is usable (with or
   * without caveats), and its path-speed median is null when the source growth
   * rate is withheld. Null when the source result predates `qc.trust`.
   */
  sourceTrust: mtrackTrustSchema.nullable().optional(),
  sourceFlagCodes: z.array(z.string().min(1).max(128)).max(MTRACK_LIMITS.maxFlags),
  limits: z.array(z.string().min(1).max(400)).length(MTRACK_REGIONS_LIMITS.length),
  artifact: z.object({
    filename: z.string().min(1).max(160),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxArtifactBytes),
    sha256: sha256Hex,
  }).strict().optional(),
  durationMs: z.number().int().nonnegative(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict().superRefine((receipt, context) => {
  if ((receipt.delivery === 'embedded-html-resource') !== (receipt.artifact !== undefined)) {
    context.addIssue({
      code: 'custom',
      path: ['artifact'],
      message: 'an artifact is present exactly when delivery is embedded-html-resource',
    });
  }
  if ((receipt.delivery === 'embedded-html-resource') !== (receipt.moviePath !== null)) {
    context.addIssue({
      code: 'custom',
      path: ['moviePath'],
      message: 'the HTML workbench needs the source movie, and a movie is only read for it',
    });
  }
});

export type MtrackRegionsResult = z.infer<typeof mtrackRegionsResultSchema>;

/**
 * A bounded projection of one entry in the packaged dataset registry.
 *
 * `workflow.supportedUse` and `workflow.limit` are copied from the registry's
 * `exercises` and `notes` fields. The connector does not infer assay
 * suitability from a filename, marker, or modality label.
 */
export const mtrackDatasetCatalogEntrySchema = z.object({
  id: z.string().min(1).max(128),
  name: z.string().min(1).max(1024),
  assay: z.object({
    label: z.string().max(256).nullable(),
    modality: z.string().max(256).nullable(),
    tags: z.array(z.string().min(1).max(128)).max(32),
  }).strict(),
  source: z.object({
    doi: z.string().max(256).nullable(),
    url: z.string().max(MTRACK_LIMITS.maxPathChars).nullable(),
    sha256: sha256Hex.nullable(),
    verifiedOn: z.string().max(64).nullable(),
    provenance: z.string().max(4000).nullable(),
  }).strict(),
  acquisition: z.object({
    nFrames: z.number().int().positive().nullable(),
    shapeYx: z.tuple([
      z.number().int().positive(),
      z.number().int().positive(),
    ]).nullable(),
    dtype: z.string().max(128).nullable(),
  }).strict(),
  licence: z.object({
    name: z.string().max(512).nullable(),
    tier: licenceTierSchema,
    source: z.string().max(4000).nullable(),
  }).strict(),
  calibration: z.object({
    completeness: z.enum(['both', 'spatial-only', 'temporal-only', 'none']),
    pixelSizeUm: z.number().positive().finite().nullable(),
    frameIntervalS: z.number().positive().finite().nullable(),
    source: z.string().max(128).nullable(),
  }).strict(),
  reference: z.object({
    status: z.enum(['present', 'absent']),
    kind: z.string().max(128).nullable(),
    declaredTrueGroundTruth: z.boolean(),
    coordinates: z.string().max(128).nullable(),
    counts: z.object({
      tracks: z.number().int().nonnegative().nullable(),
      detections: z.number().int().nonnegative().nullable(),
    }).strict().nullable(),
    note: z.string().max(4000).nullable(),
    benchmark: z.boolean(),
  }).strict(),
  access: z.object({
    registryStatus: datasetRegistryStatusSchema,
    movieKind: z.string().max(128).nullable(),
    filename: z.string().max(1024).nullable(),
    bytes: z.number().int().nonnegative().nullable(),
    urlAvailable: z.boolean(),
    fetchPolicy: z.enum([
      'fetchable-by-default',
      'requires-explicit-opt-in',
      'no-recorded-url',
      'unavailable',
    ]),
    mayRedistribute: z.boolean(),
  }).strict(),
  workflow: z.object({
    supportedUse: z.array(z.string().min(1).max(1000)).max(16),
    limit: z.string().max(4000).nullable(),
    derivedFrom: z.literal('registry.exercises and registry.notes'),
  }).strict(),
}).strict();

export const mtrackDatasetCatalogResultSchema = z.object({
  schema: z.literal(MTRACK_DATASET_CATALOG_SCHEMA),
  registrySchema: z.literal('mtrack.datasets.v1'),
  updatedOn: z.string().max(64),
  filters: z.object({
    query: z.string().min(1).max(200).nullable(),
    tags: z.array(z.string().min(1).max(128)).max(8),
    tier: licenceTierSchema.nullable(),
    status: datasetRegistryStatusSchema.nullable(),
    offset: z.number().int().nonnegative().max(10_000),
    limit: z.number().int().min(1).max(20),
  }).strict(),
  totalDatasets: z.number().int().nonnegative().max(1000),
  matchedDatasets: z.number().int().nonnegative().max(1000),
  returnedDatasets: z.number().int().nonnegative().max(20),
  nextOffset: z.number().int().positive().max(10_000).nullable(),
  datasets: z.array(mtrackDatasetCatalogEntrySchema).max(20),
}).strict().superRefine((result, context) => {
  if (result.returnedDatasets !== result.datasets.length) {
    context.addIssue({
      code: 'custom',
      path: ['returnedDatasets'],
      message: 'must equal datasets.length',
    });
  }
  if (result.matchedDatasets > result.totalDatasets) {
    context.addIssue({
      code: 'custom',
      path: ['matchedDatasets'],
      message: 'cannot exceed totalDatasets',
    });
  }
  const expectedNext = result.filters.offset + result.returnedDatasets
    < result.matchedDatasets
    ? result.filters.offset + result.returnedDatasets
    : null;
  if (result.nextOffset !== expectedNext) {
    context.addIssue({
      code: 'custom',
      path: ['nextOffset'],
      message: 'must identify the next stable registry slice, or null',
    });
  }
});

export const mtrackDemoCapabilitySchema = z.object({
  level: z.enum(['qualitative-only', 'pixel-units-only', 'calibrated-exploratory']),
  primarySummary: z.string().min(1).max(2000),
  canSupport: z.array(z.string().min(1).max(1000)).min(1).max(12),
  cannotSupport: z.array(z.string().min(1).max(1000)).min(1).max(12),
  quantitativeGrowthRatesTrustworthy: z.boolean(),
}).strict();

export const mtrackDemoMenuResultSchema = z.object({
  schema: z.literal(MTRACK_DEMO_MENU_SCHEMA),
  /**
   * What to offer a new user first: the simulated movie with a known answer.
   * Every registered real movie withholds its growth rate on the demo run.
   */
  startWith: z.object({
    tool: z.literal('mt_synth'),
    arguments: z.object({}).strict(),
    reason: z.string().min(1).max(600),
  }).strict(),
  defaultDatasetId: z.string().min(1).max(128),
  datasets: z.array(z.object({
    id: z.string().min(1).max(128),
    name: z.string().min(1).max(1024),
    licenceTier: licenceTierSchema,
    frameIntervalS: z.number().positive().finite(),
    pixelSizeUm: z.number().positive().finite().nullable(),
    capability: mtrackDemoCapabilitySchema,
    arguments: z.object({
      dataset_id: z.string().min(1).max(128),
      allow_noncommercial: z.boolean(),
    }).strict(),
  }).strict()).length(4),
}).strict();

/**
 * The deterministic real-data demo. `cache` describes what was found at the
 * start of this call, not merely the happy state at the end: an invalid entry
 * stays `invalid` even when the tool replaces it successfully, so corruption is
 * never rewritten as an ordinary cache hit.
 *
 * `status` and `bundle` are deliberately independent. Only `ready` carries a
 * bundle handle; `offline` is an actionable, non-broken state, while `failed`
 * means resolution or tracking actually ran and did not produce a verified
 * result/bundle pair.
 */
export const mtrackDemoResultSchema = z.object({
  schema: z.literal(MTRACK_DEMO_SCHEMA),
  status: z.enum(['ready', 'offline', 'failed']),
  delivery: z.literal('live-app-request').optional(),
  visibleMountConfirmed: z.literal(false),
  dataset: z.object({
    id: z.string().min(1).max(128),
    name: z.string().min(1).max(1024),
    doi: z.string().max(256).nullable(),
    licence: z.string().max(256).nullable(),
    licenceTier: licenceTierSchema,
    attribution: z.string().max(2000).optional(),
  }).strict(),
  maxFrames: z.number().int().min(1).max(600),
  cache: z.object({
    movie: z.enum(['verified-hit', 'downloaded', 'miss-offline', 'invalid']),
    result: z.enum(['verified-hit', 'computed', 'not-attempted', 'invalid']),
  }).strict(),
  cacheDirectory: z.string().max(4096),
  moviePath: z.string().max(4096).optional(),
  outputPath: z.string().max(4096),
  viewerBundlePath: z.string().max(4096),
  durationMs: z.number().int().nonnegative(),
  trackingDurationMs: z.number().int().nonnegative().optional(),
  fetchCommand: z.string().max(8192).optional(),
  calibration: z.object({
    // Null means genuinely unknown. The analysis core may use its explicit
    // 0.1 placeholder internally, but the demo contract never promotes that
    // placeholder into calibration metadata.
    pixelSizeUm: z.number().positive().finite().nullable(),
    frameIntervalS: z.number().positive().finite(),
    source: z.string().min(1).max(64),
  }).strict().optional(),
  capability: mtrackDemoCapabilitySchema,
  reportedSpeed: z.object({
    metric: z.literal('median tracked path speed'),
    value: z.number().nonnegative().finite().nullable(),
    unit: z.enum(['um/min', 'px/min']),
    note: z.string().min(1).max(1000),
  }).strict().optional(),
  document: mtrackDocumentSchema.optional(),
  bundle: mtrackBundleHandleSchema.optional(),
  runtimeBuildId: sha256Hex.optional(),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

export const mtrackSaveKindSchema = z.enum([
  'marks',
  'curation',
  'groundtruth',
  'tracks_table_csv',
  'tracks_csv',
  'points_csv',
  'segments_csv',
  'summary_csv',
]);

/**
 * Which tracks a scoped viewer table holds. Additive to `mtrack.save.v1`: a
 * request without a scope is the original whole-result save. With one, the
 * scope is part of the server-derived file name and every CSV row must carry
 * it in `export_scope`, so a subset can never replace the all-tracks table.
 */
export const mtrackSaveScopeSchema = z.enum(['all', 'non_rejected', 'marked']);

/**
 * Confirmation from the connector after a viewer export reached disk.
 *
 * `path` is the server-derived destination, never an echo of page input: the
 * corresponding tool contract has no path-like argument. `replaced` makes the
 * overwrite policy observable instead of leaving a caller to infer it.
 */
export const mtrackSaveResultSchema = z.object({
  schema: z.literal(MTRACK_SAVE_SCHEMA),
  bundleId: sha256Hex,
  kind: mtrackSaveKindSchema,
  scope: mtrackSaveScopeSchema.optional(),
  path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  bytes: z.number().int().positive().max(MTRACK_LIMITS.maxSaveBytes),
  replaced: z.boolean(),
}).strict();

export const mtrackOpenResultSchema = z.object({
  schema: z.literal(MTRACK_OPEN_SCHEMA),
  delivery: z.literal('live-app-request'),
  visibleMountConfirmed: z.literal(false),
  runtimeBuildId: sha256Hex,
  /**
   * `tracking` — an mtrack document was supplied and is loaded.
   * `movie` — a movie artifact was supplied; it must be tracked before it can
   *   be displayed, because this connector never decodes pixels.
   */
  kind: z.enum(['tracking', 'movie']),
  name: z.string().max(1024).optional(),
  path: z.string().max(4096).optional(),
  document: mtrackDocumentSchema.optional(),
  bundle: mtrackBundleHandleSchema.optional(),
  nextStep: z.string().max(2000),
  notes: z.array(z.string().max(MTRACK_LIMITS.maxNoteChars)).max(MTRACK_LIMITS.maxNotes),
}).strict();

const trackIdList = z.array(z.number().int().nonnegative()).max(100);

/** The four id lists `python -m mtrack.curation` reports (CONTRACT.md §4.1). */
const curationReviewListsSchema = z.object({
  nTracks: z.number().int().nonnegative(),
  assistantProposedTrackIds: trackIdList,
  assistantRejectedUnconfirmedTrackIds: trackIdList,
  assistantChangedUnreviewedTrackIds: trackIdList,
  needsHumanReviewTrackIds: trackIdList,
}).strict();

/**
 * Receipt for `mt_curation_add_ops`: the parsed `mtrack.curation.add_ops.v1`
 * report. Every list is cut at 100 entries by Python; `truncated` says so.
 */
export const mtrackCurationAddOpsResultSchema = z.object({
  schema: z.literal(MTRACK_CURATION_ADD_OPS_SCHEMA),
  status: z.enum(['written', 'refused']),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  resultPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  curationPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  author: z.object({
    kind: z.literal('assistant'),
    // 200 characters (code points), as Python and the add-ops input count them.
    name: z.string().min(1).max(400).refine(value => [...value].length <= 200),
  }).strict(),
  /** Present on a refusal: Python's message and the 0-based operation index. */
  error: z.string().max(4000).optional(),
  operationIndex: z.number().int().nonnegative().nullable().optional(),
  resultId: z.string().max(80).nullable().optional(),
  // 200 characters (code points), as for author.name.
  curator: z.string().max(400).refine(value => [...value].length <= 200).nullable().optional(),
  nOperationsBefore: z.number().int().nonnegative().optional(),
  nOperationsAdded: z.number().int().nonnegative().optional(),
  nOperationsAfter: z.number().int().nonnegative().optional(),
  operationsAdded: z.array(z.record(z.string().max(64), z.unknown())).max(100).optional(),
  nTracksAffected: z.number().int().nonnegative().optional(),
  tracksAffected: trackIdList.optional(),
  warnings: z.array(z.string().max(2000)).max(100).optional(),
  nSkipped: z.number().int().nonnegative().optional(),
  skipped: z.array(z.string().max(2000)).max(100).optional(),
  trackStatusCounts: z.object({
    verified: z.number().int().nonnegative().nullable(),
    rejected: z.number().int().nonnegative().nullable(),
    unreviewed: z.number().int().nonnegative().nullable(),
  }).strict().optional(),
  needsHumanReview: curationReviewListsSchema.optional(),
  truncated: z.boolean().optional(),
  outputSha256: sha256Hex.optional(),
  durationMs: z.number().int().nonnegative(),
}).strict();

/** Receipt for `mt_curation_review`: the parsed `mtrack.curation.review.v1`. */
export const mtrackCurationReviewResultSchema = z.object({
  schema: z.literal(MTRACK_CURATION_REVIEW_SCHEMA),
  status: z.enum(['ok', 'refused']),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  resultPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  curationPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  error: z.string().max(4000).optional(),
  resultId: z.string().max(80).nullable().optional(),
  // 200 characters (code points), as for author.name.
  curator: z.string().max(400).refine(value => [...value].length <= 200).nullable().optional(),
  nOperations: z.number().int().nonnegative().optional(),
  nOperationsHuman: z.number().int().nonnegative().optional(),
  nOperationsAssistant: z.number().int().nonnegative().optional(),
  needsHumanReview: curationReviewListsSchema.optional(),
  truncated: z.boolean().optional(),
}).strict();

/** The JSON values a selection's parameters and observed values may hold. */
const selectionValueSchema = z.union([
  z.null(), z.boolean(), z.number().finite(), z.string().max(200),
  z.array(z.union([z.null(), z.boolean(), z.number().finite(), z.string().max(200)])).max(10_000),
]);

/** Receipt for `mt_curation_select`: the parsed `mtrack.curation.select.v1`. */
export const mtrackCurationSelectResultSchema = z.object({
  schema: z.literal(MTRACK_CURATION_SELECT_SCHEMA),
  status: z.enum(['ok', 'refused']),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  resultPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  curationPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).nullable(),
  criterion: z.string().min(1).max(200),
  error: z.string().max(4000).optional(),
  resultId: z.string().max(80).nullable().optional(),
  parameters: z.record(z.string().max(200), selectionValueSchema).optional(),
  nTracksConsidered: z.number().int().nonnegative().optional(),
  nMatched: z.number().int().nonnegative().optional(),
  matched: z.array(z.object({
    trackId: z.number().int().nonnegative(),
    observed: z.record(z.string().max(200), selectionValueSchema),
  }).strict()).max(100).optional(),
  nNotEvaluated: z.number().int().nonnegative().optional(),
  notEvaluated: z.array(z.object({
    trackId: z.number().int().nonnegative(),
    reason: z.string().max(400),
  }).strict()).max(100).optional(),
  /** Pass back unchanged as `{"op": ..., "select": ...}` to mt_curation_add_ops. */
  select: z.object({
    criterion: z.string().min(1).max(200),
    parameters: z.record(z.string().max(200), selectionValueSchema),
    expect_track_ids: z.array(z.number().int().nonnegative()).max(10_000),
  }).strict().optional(),
  truncated: z.boolean().optional(),
}).strict();

/** The three limits every `mt_review_gallery` reply states. */
export const MTRACK_GALLERY_LIMITS = [
  'Tiles are downsampled previews (capped side length, capped frame count, JPEG), each contrast-scaled over its own movie; brightness is not comparable between tiles and no tile replaces the full tracking viewer.',
  'Each z plane is tracked on its own: tracks are two-dimensional and nothing is linked across planes, so one comet seen in two planes appears in both.',
  'Review marks (keep, needs fix, exclude) and notes are a person\'s judgements made on previews. They are notes, not measurements, and change no result.',
] as const;

/** Receipt for `mt_review_gallery`. The page is the file at outputPath; the reply names it, not attaches it. */
export const mtrackReviewGalleryResultSchema = z.object({
  schema: z.literal(MTRACK_REVIEW_GALLERY_SCHEMA),
  status: z.literal('ok'),
  delivery: z.literal('file'),
  visibleMountConfirmed: z.literal(false),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  outputPath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  galleryId: z.string().regex(/^sha256:[a-f0-9]{64}$/u),
  nItems: z.number().int().positive(),
  nTracked: z.number().int().nonnegative(),
  series: z.array(seriesSelection.nullable()).optional(),
  artifact: z.object({
    filename: z.string().min(1).max(160),
    bytes: z.number().int().positive().max(MTRACK_LIMITS.maxArtifactBytes),
    sha256: sha256Hex,
  }).strict(),
  limits: z.array(z.string().min(1).max(400)).length(MTRACK_GALLERY_LIMITS.length),
  durationMs: z.number().int().nonnegative(),
}).strict();

export const MTRACK_TABLE_SCHEMA = 'mtrack.table.v1' as const;
export const MTRACK_STATS_TABLE_SCHEMA = 'mtrack.mcp.stats-table.v1' as const;

/** Statuses whose numbers `mtrack table` prints (docs/CONTRACT.md §10). */
const TABLE_PRINTABLE = new Set(['usable', 'usable_with_caveats']);
const tableNumber = z.number().finite().nullable();
const tableText = z.string().max(4096).nullable();
const TABLE_GROWTH_FIELDS = [
  'n_segments', 'n_growth_tracks', 'growth_median_um_min', 'growth_q1_um_min', 'growth_q3_um_min',
  'growth_mean_um_min', 'growth_sd_um_min', 'growth_min_um_min', 'growth_max_um_min',
  'dynamicity_um_min',
] as const;
const TABLE_EVENT_FIELDS = [
  'comet_disappearance_per_min', 'comet_backgap_reappearance_per_min',
  'comet_disappearance_per_um', 'comet_backgap_reappearance_per_um',
  'comet_disappearance_excluding_border_per_min',
  'catastrophe_per_min', 'catastrophe_per_um', 'rescue_per_min',
  'percent_time_growth_pct', 'percent_time_pause_pct', 'percent_time_shrink_pct',
  ...(['growth', 'pause', 'shrink'] as const).flatMap(start =>
    (['growth', 'pause', 'shrink'] as const).map(end => `transitions_${start}_to_${end}` as const)),
] as const;

/**
 * One movie row of `mtrack.table.v1`. Strict, and refined so a number whose
 * status is not printable cannot pass through: the connector reports only what
 * the table holds, and the table must hold nothing withheld.
 */
export const mtrackTableMovieSchema = z.object({
  label: z.string().min(1).max(400),
  source_file: tableText,
  marker_mode: z.string().min(1).max(64),
  pixel_size_um: tableNumber,
  frame_interval_s: tableNumber,
  n_tracks: z.number().int().nonnegative().nullable(),
  growth_rate_status: z.string().min(1).max(64),
  growth_rate_reason: z.string().max(128).nullable(),
  event_rates_status: z.string().min(1).max(64),
  event_rates_reason: z.string().max(128).nullable().optional(),
  ...Object.fromEntries(TABLE_GROWTH_FIELDS.map(key => [key, tableNumber.optional()])) as
    Record<(typeof TABLE_GROWTH_FIELDS)[number], z.ZodOptional<typeof tableNumber>>,
  ...Object.fromEntries(TABLE_EVENT_FIELDS.map(key => [key, tableNumber.optional()])) as
    Record<(typeof TABLE_EVENT_FIELDS)[number], z.ZodOptional<typeof tableNumber>>,
  caveats: z.string().max(4096),
  flags: z.string().max(4096),
  group: z.string().min(1).max(400).optional(),
  detector_method: tableText.optional(),
  threshold_snr: tableNumber.optional(),
  threshold_snr_source: z.enum(['measured', 'user', 'default']).nullable().optional(),
  linking_distance_px: tableNumber.optional(),
  min_track_length_frames: z.number().int().nonnegative().nullable().optional(),
  n_frames: z.number().int().nonnegative().nullable().optional(),
  frames_analysed: z.string().optional(),
  z_reduction: z.union([z.number().int().nonnegative(), z.enum(['max', 'mean', 'middle'])]).nullable().optional(),
  channel: z.number().int().nonnegative().nullable().optional(),
  fraction_of_field: z.number().min(0).max(1).nullable().optional(),
  curation_n_operations: z.number().int().nonnegative().optional(),
  n_tracks_unreviewed: z.number().int().nonnegative().optional(),
  n_tracks_verified: z.number().int().nonnegative().optional(),
  n_tracks_rejected: z.number().int().nonnegative().optional(),
  linking_distance_source: z.enum(['measured', 'user', 'default']).nullable().optional(),
  max_speed_um_min: tableNumber.optional(),
}).strict().superRefine((movie, context) => {
  const row = movie as Record<string, unknown>;
  const check = (status: string, fields: readonly string[]) => {
    if (TABLE_PRINTABLE.has(status)) return;
    for (const key of fields) {
      if (row[key] !== undefined && row[key] !== null) {
        context.addIssue({ code: 'custom', path: [key], message: `${key} carries a number although its status is ${status}` });
      }
    }
  };
  check(movie.growth_rate_status, TABLE_GROWTH_FIELDS);
  check(movie.event_rates_status, TABLE_EVENT_FIELDS);
});

export const mtrackTableGroupSchema = z.object({
  group: z.string().min(1).max(400),
  movie_labels: z.array(z.string().min(1).max(400)).max(50),
  medians_um_min: z.array(z.number().finite()).max(50),
  n: z.number().int().nonnegative(),
  n_movies: z.number().int().nonnegative().optional(),
  mean_um_min: tableNumber,
  sd_um_min: tableNumber,
  sem_um_min: tableNumber,
  ci95_um_min: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
}).strict();

/**
 * One group set against the reference group (docs/SCIENCE.md §5.4): the
 * difference of mean movie medians, its 95% CI at the honest unit (movies, or
 * experiments when they are known), settings that differ, and its words.
 */
const tablePair = z.tuple([z.number().finite(), z.number().finite()]);
const tableCountPair = z.tuple([z.number().int().nonnegative(), z.number().int().nonnegative()]);
const tableSettingValues = z.array(z.union([z.string().max(400), z.number().finite(), z.null()])).max(50);
export const mtrackTableComparisonSchema = z.object({
  reference: z.string().min(1).max(400),
  group: z.string().min(1).max(400),
  design: z.enum(['no_data', 'unknown', 'one_replicate', 'confounded', 'too_few_replicates', 'paired', 'independent']),
  replicate_source: z.enum(['given', 'file_name_date']).nullable(),
  n_movies: tableCountPair,
  n_replicates: tableCountPair.nullable(),
  unit: z.enum(['movies', 'experiments']),
  means_um_min: tablePair.nullable(),
  difference_um_min: tableNumber,
  difference_pct: tableNumber,
  ci95_um_min: tablePair.nullable(),
  df: tableNumber,
  p_value: z.number().min(0).max(1).nullable(),
  experiment_means_um_min: z.tuple([
    z.record(z.string().max(400), z.number().finite()),
    z.record(z.string().max(400), z.number().finite()),
  ]).optional(),
  experiments_left_out: z.array(z.string().max(400)).max(50).optional(),
  acquisition: z.object({
    between: z.array(z.object({
      setting: z.string().max(64), reference: tableSettingValues, group: tableSettingValues, clause: z.string().max(4000),
    }).strict()).max(12),
    within: z.array(z.object({
      setting: z.string().max(64), group: z.string().max(400), values: tableSettingValues, clause: z.string().max(4000),
    }).strict()).max(24),
    unmeasured: z.array(z.string().max(64)).max(12),
    step_bias: z.object({
      step_px: tablePair,
      step_range_px: tablePair,
      measured_range: z.boolean(),
      expected_pct: tableNumber,
      bound_pct: tableNumber,
      expected_um_min: tableNumber,
      bound_um_min: tableNumber,
      within_group_spread_pct: tableNumber,
    }).strict().nullable(),
  }).strict(),
  verdict: z.enum(['no_interval', 'includes_zero', 'within_artefact', 'settings_differ', 'excludes_zero']),
  headline: z.string().max(4000),
  support: z.string().max(4000),
  cautions: z.array(z.string().max(4000)).max(40),
  text: z.string().max(20_000),
}).strict();

/** Each movie's experiment, given or read from a date in every file name. */
export const mtrackTableReplicatesSchema = z.object({
  source: z.enum(['given', 'file_name_date']).nullable(),
  by_movie: z.record(z.string().max(400), z.string().max(400)),
}).strict();

/** Biology by group (`mtrack table --movie`): rows, per-movie values, and the printed table. */
export const mtrackTableBiologySchema = z.object({
  rows: z.array(z.record(z.string().max(64), z.unknown())).max(20),
  movies: z.record(z.string().max(400), z.record(z.string().max(64), z.number().finite().nullable())),
  not_measurable: z.record(z.string().max(400), z.record(z.string().max(64), z.string().max(4000))),
  movie_paths_given: z.boolean(),
  table_text: z.string().max(200_000),
}).strict();

/** The `mtrack.table.v1` document `mtrack table --json` writes. */
export const mtrackTableDocumentSchema = z.object({
  schema: z.literal(MTRACK_TABLE_SCHEMA),
  movies: z.array(mtrackTableMovieSchema).min(1).max(50),
  growth_rate_columns: z.record(z.string().max(400), z.array(z.number().finite()).max(1_000_000)),
  label_changes: z.array(z.object({
    input_index: z.number().int().nonnegative(),
    original: z.string().max(400),
    label: z.string().max(400),
  }).strict()).max(50),
  groups: z.array(mtrackTableGroupSchema).max(50).optional(),
  replicates: mtrackTableReplicatesSchema.optional(),
  comparisons: z.array(mtrackTableComparisonSchema).max(49).optional(),
  biology: mtrackTableBiologySchema.optional(),
}).strict().superRefine((document, context) => {
  const printable = new Set(document.movies
    .filter(movie => TABLE_PRINTABLE.has(movie.growth_rate_status))
    .map(movie => movie.label));
  for (const label of Object.keys(document.growth_rate_columns)) {
    if (!printable.has(label)) {
      context.addIssue({ code: 'custom', path: ['growth_rate_columns', label], message: `growth_rate_columns holds ${label}, whose growth rate is not printable` });
    }
  }
  for (const [index, group] of (document.groups ?? []).entries()) {
    if (group.movie_labels.some(label => !printable.has(label)) || group.medians_um_min.length !== group.n) {
      context.addIssue({ code: 'custom', path: ['groups', index], message: `group ${group.group} counts a movie whose growth rate is not printable` });
    }
  }
});

/** Receipt for `mt_stats_table`: the table document's rows and the files written. */
export const mtrackStatsTableResultSchema = z.object({
  schema: z.literal(MTRACK_STATS_TABLE_SCHEMA),
  status: z.literal('ok'),
  interpreter: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  files: z.object({
    stats_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
    growth_rates_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    group_medians_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    group_stats_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    table_json: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
    plot: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    plot_twin: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    plot_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    biology_csv: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
  }).strict(),
  biology: mtrackTableBiologySchema.optional(),
  movies: z.array(mtrackTableMovieSchema).min(1).max(50),
  groups: z.array(mtrackTableGroupSchema).max(50).optional(),
  replicates: mtrackTableReplicatesSchema.optional(),
  comparisons: z.array(mtrackTableComparisonSchema).max(49).optional(),
  label_changes: z.array(z.object({
    input_index: z.number().int().nonnegative(),
    original: z.string().max(400),
    label: z.string().max(400),
  }).strict()).max(50),
  durationMs: z.number().int().nonnegative(),
}).strict();

const reviewMarkSchema = z.enum(['keep', 'needs_fix', 'exclude']);

/** Receipt for `mt_read_review_sheet`: bounded rows of a triage export. */
export const mtrackReviewSheetResultSchema = z.object({
  schema: z.literal(MTRACK_REVIEW_SHEET_SCHEMA),
  path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  bytes: z.number().int().positive(),
  sha256: sha256Hex,
  galleryId: z.string().max(80).nullable(),
  galleryTitle: z.string().max(200).nullable(),
  exportedAt: z.string().max(64).nullable(),
  counts: z.object({
    keep: z.number().int().nonnegative(),
    needsFix: z.number().int().nonnegative(),
    exclude: z.number().int().nonnegative(),
    unmarked: z.number().int().nonnegative(),
  }).strict(),
  nItems: z.number().int().nonnegative(),
  items: z.array(z.object({
    itemId: z.string().max(64),
    label: z.string().max(200),
    group: z.string().max(200).nullable(),
    plane: z.string().max(120).nullable(),
    filename: z.string().max(1024).nullable(),
    sourceSha256: z.string().max(80).nullable(),
    framesSha256: z.string().max(80).nullable(),
    resultId: z.string().max(80).nullable(),
    /**
     * The analysis result a strided display bundle was built from. Set when the
     * tile's bundle is a viewer adaptation whose own `resultId` is a display id;
     * the curation tools take the analysis result, not the display bundle.
     */
    analysisResultId: z.string().max(80).nullable(),
    tracked: z.boolean(),
    qcVerdict: z.enum(['pass', 'warn', 'fail']).nullable(),
    qcFlagCodes: z.array(z.string().max(128)).max(64),
    reviewerMark: reviewMarkSchema.nullable(),
    reviewerNote: z.string().max(2000).nullable(),
    /** mtrack's mark from the trust status, shown on the tile; a person's mark wins. */
    proposedMark: reviewMarkSchema.nullable().optional(),
  }).strict()).max(200),
  itemsTruncated: z.boolean(),
}).strict();

export type MtrackCurationAddOpsResult = z.infer<typeof mtrackCurationAddOpsResultSchema>;
export type MtrackCurationReviewResult = z.infer<typeof mtrackCurationReviewResultSchema>;
export type MtrackCurationSelectResult = z.infer<typeof mtrackCurationSelectResultSchema>;
export type MtrackReviewGalleryResult = z.infer<typeof mtrackReviewGalleryResultSchema>;
export type MtrackReviewSheetResult = z.infer<typeof mtrackReviewSheetResultSchema>;
export type MtrackTableDocument = z.infer<typeof mtrackTableDocumentSchema>;
export type MtrackStatsTableResult = z.infer<typeof mtrackStatsTableResultSchema>;
export type MtrackAnalysisInputs = z.infer<typeof mtrackAnalysisInputsSchema>;
export type MtrackFlag = z.infer<typeof mtrackFlagSchema>;
export type MtrackDocumentSummary = z.infer<typeof mtrackDocumentSchema>;
export type MtrackBundleHandle = z.infer<typeof mtrackBundleHandleSchema>;
export type MtrackViewResult = z.infer<typeof mtrackViewResultSchema>;
export type MtrackArtifactResult = z.infer<typeof mtrackArtifactResultSchema>;
export type MtrackSummaryResult = z.infer<typeof mtrackSummaryResultSchema>;
export type MtrackApplyCurationResult = z.infer<typeof mtrackApplyCurationResultSchema>;
export type MtrackChunkResult = z.infer<typeof mtrackChunkResultSchema>;
export type MtrackTrackResult = z.infer<typeof mtrackTrackResultSchema>;
export type MtrackKymographResult = z.infer<typeof mtrackKymographResultSchema>;
export type MtrackApplyKymographReviewResult =
  z.infer<typeof mtrackApplyKymographReviewResultSchema>;
export type MtrackDatasetCatalogEntry =
  z.infer<typeof mtrackDatasetCatalogEntrySchema>;
export type MtrackDatasetCatalogResult =
  z.infer<typeof mtrackDatasetCatalogResultSchema>;
export type MtrackDemoCapability = z.infer<typeof mtrackDemoCapabilitySchema>;
export type MtrackDemoMenuResult = z.infer<typeof mtrackDemoMenuResultSchema>;
export type MtrackDemoResult = z.infer<typeof mtrackDemoResultSchema>;
export type MtrackSaveKind = z.infer<typeof mtrackSaveKindSchema>;
export type MtrackSaveScope = z.infer<typeof mtrackSaveScopeSchema>;
export type MtrackSaveResult = z.infer<typeof mtrackSaveResultSchema>;
export type MtrackOpenResult = z.infer<typeof mtrackOpenResultSchema>;

/**
 * Receipt for `mt_track_many`. `status` says whether every movie is finished:
 * `running` means the job continues in this connector and the same call sent
 * again waits for it; `stopped` means it cannot go on without a change (too
 * many frames, or a job error) and says why in `table.error` or `error`.
 */
export const MTRACK_TRACK_MANY_SCHEMA = 'mtrack.mcp.track-many.v1' as const;
const trackManyPath = z.string().min(1).max(MTRACK_LIMITS.maxPathChars);
export const mtrackTrackManyMovieSchema = z.object({
  name: z.string().min(1).max(400),
  path: trackManyPath,
  group: z.string().min(1).max(400),
  state: z.enum(['pending', 'suggested', 'tracked', 'failed']),
  reason: z.string().max(2000).optional(),
  suggestion: z.object({
    thresholdSnr: z.number().finite(),
    plausibleRange: z.tuple([z.number().finite(), z.number().finite()]),
    reliable: z.boolean(),
  }).strict().optional(),
  nFrames: z.number().int().nonnegative().optional(),
  series: seriesSelection.optional(),
  thresholdSnr: z.number().finite().optional(),
  resultPath: trackManyPath.optional(),
  growth: z.object({
    status: z.string().min(1).max(64),
    medianUmMin: z.number().finite().nullable(),
    nSegments: z.number().int().nonnegative().nullable(),
    line: z.string().max(2000),
  }).strict().optional(),
}).passthrough();
export const mtrackTrackManyResultSchema = z.object({
  schema: z.literal(MTRACK_TRACK_MANY_SCHEMA),
  status: z.enum(['running', 'complete', 'stopped']),
  outputDir: trackManyPath,
  manifestPath: trackManyPath,
  threshold: z.object({
    value: z.number().finite().nullable(),
    source: z.enum(['given', 'common', 'per_movie']).nullable(),
    range: z.tuple([z.number().finite(), z.number().finite()]).nullable(),
  }).strict(),
  movies: z.array(mtrackTrackManyMovieSchema).min(1).max(50),
  table: z.object({
    files: z.record(z.string().max(64), trackManyPath).optional(),
    groups: z.array(z.object({
      group: z.string().min(1).max(400),
      n: z.number().int().nonnegative(),
      meanUmMin: z.number().finite().nullable(),
      semUmMin: z.number().finite().nullable(),
    }).strict()).max(50).optional(),
    comparisons: z.array(z.string().max(20_000)).max(49).optional(),
    biology: z.array(z.string().max(4000)).max(40).optional(),
    error: z.string().max(4000).optional(),
  }).strict().optional(),
  error: z.string().max(4000).optional(),
  elapsedMs: z.number().int().nonnegative(),
}).strict();
export type MtrackTrackManyResult = z.infer<typeof mtrackTrackManyResultSchema>;

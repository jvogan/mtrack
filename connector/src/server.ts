/**
 * The mtrack MCP server for Claude Science.
 *
 * Thirty-two tools and one app resource. The tool surface is deliberately small and
 * every tool takes explicit values — there is no filesystem browser, no shell,
 * no `eval`, and no generic "run this" escape hatch. Nothing here scans the
 * user's disk: a path arrives as an argument or the tool fails.
 *
 * `mt_view`     — show a tracking result in the in-app viewer (the primary verb)
 * `mt_export_viewer` — the same viewer as one self-contained HTML artifact
 * `mt_summarize`— the same numbers as text, with no imagery and no UI
 * `mt_suggest` — suggest a detector threshold and scale for the selected movie
 * `mt_check` — check growth-rate sensitivity at three linking distances
 * `mt_methods` — describe only the methods recorded in a result
 * `mt_dataset_catalog` — query the packaged dataset registry without fetching
 * `mt_demo_menu`— list the selected real-data demos and their stated limits
 * `mt_demo`     — fetch, track and show the registered real-data demo
 * `mt_synth`    — generate a known-truth movie and score the tracker against it
 * `mt_track`    — run the Python pipeline on an explicitly named movie;
 *                 given `viewer_bundle_path` it also keeps the frames and
 *                 requests the viewer, so a movie becomes visible tracks in one
 *                 call rather than a tool call plus a hand-written python cell
 * `mt_kymograph` — sample one or more line ROIs and return a self-contained
 *                  offline review artifact
 * `mt_apply_kymograph_review` — apply browser review edits in authoritative Python
 * `mt_regions`  — group an existing result's tracks by an externally produced
 *                 label image; runs no segmentation model
 * `mt_review_gallery` — tile many tracked movies on one offline review page
 * `mt_read_review_sheet` — read the keep / needs fix / exclude sheet a person
 *                 exported from that page
 * `mt_marks` — read a drawing pasted from the viewer and prepare the next calls
 * `mt_look` — crop the movie around a spot or follow a track
 * `mt_stats_table` — one statistics table for many tracked movies, with CSVs
 * `mt_track_many` — suggest, track and table 2 to 24 movies in one call that
 *                 resumes where the host's 60 s limit cut it off
 * `mt_import_tracks` — measure another tool's tracks and compare with mtrack's
 * `mt_export` — write a result's tracks for napari, TrackMate, GEFF or CTC
 * `mt_columns` — the field dictionary for custom analysis (also a resource)
 * `mt_compare` — two results of one movie side by side (`mtrack compare`)
 * `mt_track_planes` — survey a z-stack's planes and track the best in 2-D (planes.ts)
 * `mt_curation_add_ops` — append assistant-authored curation operations to a
 *                 new log; a person confirms them in the viewer
 * `mt_curation_review` — list tracks whose assistant decisions await a person
 * `mt_curation_select` — preview which tracks a stated criterion matches
 * `mt_apply_curation` — replay a validated curation log onto its source result
 * `mt_save_curation` — save one validated viewer export beside its source run
 * `mt_open_movie` — the viewer binding: what a clicked artifact lands on
 * `mt_viewer_chunk` — app-only bulk transport for the viewer bundle
 *
 * There are deliberately two display paths, because they fail independently. A
 * host is not obliged to mount an MCP App, and current Claude Science
 * local-connector builds may not; a `text/html` artifact, by contrast, is
 * ordinary stored content that renders. `mt_view` is the better experience where
 * it mounts, `mt_export_viewer` is the one that does not depend on mounting, and
 * neither claims to have produced a visible frame — only the caller can confirm
 * that, which is what `visibleMountConfirmed: false` says.
 */

import { AsyncLocalStorage } from 'node:async_hooks';
import { createHash, randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import {
  isAbsolute,
  basename,
  delimiter,
  dirname,
  extname,
  join,
  normalize,
  relative,
  resolve,
  sep,
} from 'node:path';
import {
  closeSync,
  constants,
  chmodSync,
  existsSync,
  fstatSync,
  lstatSync,
  mkdtempSync,
  mkdirSync,
  openSync,
  readFileSync,
  readSync,
  realpathSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { CallJobs, callKey, jobController, orStillRunning, releaseJob, stillRunningLine, waitForJob } from './batch.js';

import {
  EXTENSION_ID as MCP_APPS_EXTENSION,
  registerAppResource,
  registerAppTool,
  RESOURCE_MIME_TYPE,
} from '@modelcontextprotocol/ext-apps/server';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import type { CallToolResult, ToolAnnotations, ServerNotification, ServerRequest } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import type { RequestHandlerExtra } from '@modelcontextprotocol/sdk/shared/protocol.js';

import {
  assertKymographArtifactCarriesRecord,
  renderViewerArtifact,
  safeArtifactFilename,
} from './artifact.js';
import { BundleRegistry } from './bundles.js';
import { SERVER_INSTRUCTIONS, checkReplies } from './tool-list.js';
import {
  ANSWER_REASON, MAX_BATCH_FRAMES, MAX_BATCH_MOVIES, BATCH_MANIFEST_NAME, BATCH_MANIFEST_SCHEMA,
  batchCallWaitMs, batchKey, batchMovieStamp, batchWaitMs, batchWorkers, chooseThreshold, eachSideBySide, managedBatchName, movieGroups, movieLine, movieNames, namePattern, sameBatchMovie,
  progressLine, pythonSourceDigest, readManifest, reuseLine, sameSource, thresholdLine, writeManifest,
  batchThresholdCaveat, comparisonCaveats, movieStatusLine, noRateLines, progressWithStatus, reuseCaveat,
  type BatchManifest, type BatchMovie, type BatchSource,
} from './batch.js';
import {
  MTRACK_BUNDLE_SCHEMA,
  MTRACK_CHUNK_SCHEMA,
  MTRACK_DEMO_MENU_SCHEMA,
  MTRACK_DEMO_SCHEMA,
  MTRACK_OPEN_SCHEMA,
  MTRACK_RESULT_SCHEMA,
  MTRACK_APPLY_CURATION_SCHEMA,
  MTRACK_SAVE_SCHEMA,
  MTRACK_SUMMARY_SCHEMA,
  MTRACK_TRACK_SCHEMA,
  MTRACK_KYMOGRAPH_SCHEMA,
  MTRACK_REGIONS_LIMITS,
  MTRACK_REGIONS_SCHEMA,
  MTRACK_APPLY_KYMOGRAPH_REVIEW_SCHEMA,
  MTRACK_VIEW_SCHEMA,
  MTRACK_VIEWER_RESOURCE_URI,
  BUILTIN_DETECTORS,
  EXTERNAL_DETECTOR_NAME_PATTERN,
  MTRACK_CURATION_ADD_OPS_REPORT_SCHEMA,
  MTRACK_CURATION_ADD_OPS_SCHEMA,
  MTRACK_CURATION_REVIEW_REPORT_SCHEMA,
  MTRACK_CURATION_REVIEW_SCHEMA,
  MTRACK_CURATION_SELECT_REPORT_SCHEMA,
  MTRACK_CURATION_SELECT_SCHEMA,
  mtrackCurationSelectResultSchema,
  MTRACK_GALLERY_LIMITS,
  MTRACK_GALLERY_TRIAGE_SCHEMA,
  MTRACK_REVIEW_GALLERY_SCHEMA,
  MTRACK_STATS_TABLE_SCHEMA,
  MTRACK_TABLE_SCHEMA,
  MTRACK_REVIEW_SHEET_SCHEMA,
  mtrackCurationAddOpsResultSchema,
  mtrackCurationReviewResultSchema,
  mtrackReviewGalleryResultSchema,
  mtrackStatsTableResultSchema,
  MTRACK_TRACK_MANY_SCHEMA,
  mtrackTrackManyResultSchema,
  mtrackTableDocumentSchema,
  mtrackReviewSheetResultSchema,
  licenceTierSchema,
  mtrackArtifactDeliveryResultSchema,
  mtrackChunkResultSchema,
  mtrackDatasetCatalogResultSchema,
  mtrackDemoMenuResultSchema,
  mtrackDemoResultSchema,
  mtrackDocumentSchema,
  mtrackOpenResultSchema,
  mtrackSaveKindSchema,
  mtrackSaveScopeSchema,
  mtrackSaveResultSchema,
  mtrackApplyCurationResultSchema,
  type MtrackApplyCurationResult,
  mtrackSummaryResultSchema,
  mtrackSynthResultSchema,
  MTRACK_SYNTH_SCHEMA,
  mtrackTrackResultSchema,
  mtrackSuggestResultSchema,
  mtrackCheckResultSchema,
  mtrackMethodsResultSchema,
  mtrackKymographResultSchema,
  mtrackApplyKymographReviewResultSchema,
  mtrackViewResultSchema,
  type MtrackBundleHandle,
  type MtrackDemoCapability,
  type MtrackDocumentSummary,
  type MtrackLicenceTier,
  type MtrackSaveKind,
  type MtrackSaveScope,
  type MtrackTrust,
} from './contracts.js';
import {
  documentProvenance,
  escapeReplyControls,
  inlineReplyValue,
  replyPath,
  movieFrameCount,
  parseMtrackContent,
  projectDocument as baseProjectDocument,
  projectTrust,
  printableTrustText,
  checkedTrustLine,
  flagOpening,
  flagOpeningsSentence,
  flagsShortenedBy,
  readMtrackDocument,
  trustAllowsValue,
  resolveExistingFile,
  resultViewerPairing,
  toViewerBundle,
  type ParsedMtrackDocument,
} from './document.js';
import { callDeadline, limitPassedBeforeRun } from './call-deadline.js';
import { movieCompanionStamp, movieSha256, sha256OfFile } from './file-hash.js';
import { decodeJsonBytes, describeSchemaValue, parseJsonText } from './json-text.js';
import { MTRACK_LIMITS, describeBytes, describeOverLimit } from './limits.js';
import { attachedPicture } from './picture.js';
import { clipboardMovieName, importedMarks, lookReport, markMovieBounds, markRoutes, marksDocument, marksReply, marksReplyText } from './marks.js';
import {
  readKymographRecord,
  type KymographAutoMeasurements,
} from './kymograph-document.js';
import {
  fileByKey,
  readRoundtripDocument,
  type RoundtripDocument,
} from './roundtrip-document.js';
import {
  buildApplyCurationArgv,
  buildAppToolArgv,
  buildApplyKymographReviewArgv,
  buildCurationAddOpsArgv,
  buildCurationReviewArgv,
  buildCurationSelectArgv,
  buildGalleryArgv,
  buildKymographArgv,
  buildPythonCodeArgv,
  buildPythonModuleArgv,
  buildSynthArgv,
  buildTableArgv,
  buildTrackArgv,
  childEnvironment,
  pythonSourceRoots,
  resolveInterpreterForRequest,
  runPython,
  TRACK_ASSAYS,
} from './python.js';
import { viewerBundleMaxBytes } from './python.js';
import { readRegionsRecord } from './regions-document.js';
import * as kymographReply from './kymographReply.js';
import {
  buildRegionsEventsArgv, disappearanceLines, disappearanceReceiptOf, regionsShortReply,
  readRegionsEvents, regionsEventsResultSchema, regionsPartsInput,
} from './regionsReply.js';
import { validateCurationJson, validateGroundTruthJson } from './save-validation.js';
import { PythonAnswer, type Series, describedSeriesInput, pythonAnswer, seriesInput, seriesSelection, seriesSelectionLine, throwIfAnswer } from './microscope.js';
import {
  type AnalysisRootChoice,
  type ManagedDemoFolder,
  type RunKind,
  type WriteProbe,
  approvedRoot,
  chooseAnalysisRoot,
  createRunDirectory,
  demoCacheConfigured,
  managedDemoFolder,
  refusesWrites,
  resolveDemoCacheRoot,
  resultsFolderLine,
  withResultsLine,
} from './runtime-paths.js';
import {
  datasetCatalogInputSchema,
  datasetCatalogText,
  loadDatasetCatalog,
} from './dataset-catalog.js';
import {
  analysisScopeLines,
  biologyGivesEventRate,
  caveatLines as baseCaveatLines,
  DYNAMICS_STALE_FLAG,
  dynamicsWithheldByCuration,
  PREDATES_TRUST_SENTENCE,
  ratesWithheldByCuration,
  ratesWithheldLine,
  resultReply,
  summaryText as baseSummaryText,
  trustLines,
  boundedLines,
  diagnosticTail,
} from './text.js';
import { biologyRowLines, biologyRowsBeside, frameWindowLine, NO_VIEWER_LINE, readBiologyRows, trackReplyText } from './trackReply.js';
import { describeMovieFile, registerTrackPlanes } from './planes.js';
import { batchComparisonLines, biologyBlock, biologyReply, comparisonText, toolArguments, growthAnswerLine, growthCounts, growthLine, quotable, shortNumber, shortNumbers, trustRevision, wordCount } from './replyText.js';

export type MtrackServerOptions = {
  readonly version: string;
  /** Repository root; the parent of `python/` and of the built connector. */
  readonly root: string;
  /** Reads the built MCP App HTML. Called on demand and cached by the caller. */
  readonly readViewerHtml: () => Promise<string>;
  /**
   * Reads the standalone artifact template. Separate from the App page because
   * the two delivery paths fail independently: a host may decline to mount the
   * App while still rendering a `text/html` artifact perfectly well.
   */
  readonly readArtifactTemplate: () => Promise<string>;
  readonly trace?: (event: MtrackTraceEvent) => void;
  /**
   * For tests that start the server in code: the folders that stand in for the
   * app's sandbox and the system temporary folder when the repository refuses
   * writes. The stdio entry point never sets it, and no environment variable
   * reaches it.
   */
  readonly writeProbe?: Pick<WriteProbe, 'sandboxFolder' | 'temporaryFolder'>;
};

/**
 * Diagnostics are metadata only. No path, filename, or document content ever
 * enters a trace event — `npm run doctor` asserts this against real stderr.
 */
export type MtrackTraceEvent = {
  readonly event: 'tool.start' | 'tool.finish' | 'resource.read';
  readonly tool?: string;
  readonly status?: 'ok' | 'error';
  readonly durationMs?: number;
  readonly bytes?: number;
  readonly errorName?: string;
};

function createTemporaryDirectory(prefix: string, temporaryRoot = resolve(tmpdir())): string {
  try {
    // Claude Science may provide a private TMPDIR before creating the directory
    // itself. Creating that declared root is safe and lets mkdtemp retain its
    // atomic, unpredictable-name guarantee.
    mkdirSync(temporaryRoot, { recursive: true, mode: 0o700 });
    const directory = mkdtempSync(join(temporaryRoot, prefix));
    chmodSync(directory, 0o700);
    return directory;
  } catch (error) {
    throw new Error(
      `Could not create a private temporary directory under ${temporaryRoot}: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
}

/**
 * Kept in step with `_TIFF_SUFFIXES` and `_VIDEO_SUFFIXES` in
 * `python/src/mtrack/io.py`. `.stk` matters more than its obscurity suggests —
 * it is MetaMorph, a TIFF underneath, and a good deal of published EB3 data is
 * distributed that way, so leaving it out silently declined real movies the
 * analysis core reads perfectly well.
 */
const MOVIE_EXTENSIONS = [
  '.tif', '.tiff', '.stk', '.npy',
  '.avi', '.mp4', '.mov', '.mkv', '.m4v', '.wmv',
  // Microscope files, read through the optional readers of mtrack[microscope] (.lsm needs none).
  '.nd2', '.czi', '.lif', '.lsm', '.oib', '.oif',
] as const;

/**
 * The complete destination vocabulary for viewer saves.
 *
 * A page supplies only a kind and, for a table, one of three scopes. It never
 * supplies a filename, extension, directory or path; adding another
 * destination therefore requires a reviewed server change rather than
 * accepting browser-controlled syntax.
 *
 * Unscoped requests are the original whole-result saves and keep their
 * original names. A scoped table is named `<stem>.<table>.<scope>.csv`, so
 * `run.viewer.tracks.marked.csv` can never replace `run.viewer.tracks.all.csv`
 * or the legacy `run.viewer.tracks.csv`.
 */
type UnscopedSaveKind = 'marks' | 'curation' | 'groundtruth' | 'tracks_table_csv' | 'tracks_csv' | 'points_csv';
type ScopedSaveKind = 'tracks_csv' | 'points_csv' | 'segments_csv' | 'summary_csv';

const SAVE_SUFFIX = {
  marks: '.marks.json',
  curation: '.curation.json',
  groundtruth: '.groundtruth.json',
  tracks_table_csv: '.tracks.csv',
  tracks_csv: '.curated_tracks.csv',
  points_csv: '.curated_points.csv',
} as const satisfies Record<UnscopedSaveKind, string>;

const SCOPED_SAVE_TABLE = {
  tracks_csv: 'tracks',
  points_csv: 'points',
  segments_csv: 'segments',
  summary_csv: 'summary',
} as const satisfies Record<ScopedSaveKind, string>;

function isUnscopedSaveKind(kind: MtrackSaveKind): kind is UnscopedSaveKind {
  return Object.hasOwn(SAVE_SUFFIX, kind);
}

function isScopedSaveKind(kind: MtrackSaveKind): kind is ScopedSaveKind {
  return Object.hasOwn(SCOPED_SAVE_TABLE, kind);
}

/** The server-owned leaf name for one save request, or a refusal. */
function saveLeafName(stem: string, kind: MtrackSaveKind, scope: MtrackSaveScope | undefined): string {
  if (scope === undefined) {
    if (!isUnscopedSaveKind(kind)) {
      throw new Error(`${kind} saves need a scope (all, non_rejected, or marked); the scope is part of the file name.`);
    }
    return `${stem}${SAVE_SUFFIX[kind]}`;
  }
  if (!isScopedSaveKind(kind)) {
    throw new Error(`${kind} saves take no scope; only tracks_csv, points_csv, segments_csv, and summary_csv hold a chosen set of tracks.`);
  }
  return `${stem}.${SCOPED_SAVE_TABLE[kind]}.${scope}.csv`;
}

const CURATED_TRACKS_HEADER = [
  'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
  'displacement_um', 'path_length_um', 'straightness', 'mean_path_speed_um_min',
  'path_speed_sd_um_min', 'direction_rad', 'msd_alpha', 'status', 'path_speed_qc_status',
  'track_review_status', 'growth_rate_status',
].join(',');

const TRACKS_TABLE_HEADER = [
  'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
  'displacement_um', 'path_length_um', 'straightness', 'mean_path_speed_um_min',
  'path_speed_sd_um_min', 'direction_rad', 'msd_alpha', 'path_speed_qc_status',
  'track_review_status', 'growth_rate_status',
].join(',');

/**
 * Recognized tracks CSV column aliases, mapped to the canonical names. Saved tables may
 * use either spelling.
 */
const TRACKS_CSV_PREVIOUS_NAMES: ReadonlyMap<string, string> = new Map([
  ['mean_speed_um_min', 'mean_path_speed_um_min'],
  ['speed_sd_um_min', 'path_speed_sd_um_min'],
]);

/** Normalize accepted column aliases in a tracks CSV header. */
function currentTracksHeader(header: string): string {
  return header.split(',').map(name => TRACKS_CSV_PREVIOUS_NAMES.get(name) ?? name).join(',');
}

const CURATED_POINTS_HEADER = [
  'track_id', 'frame', 't_s', 'y_px', 'x_px', 'y_um', 'x_um', 'gap',
  'intensity', 'snr', 'status',
].join(',');

/** The viewer's segments save (exports.js): the pipeline columns, then status and export_scope. */
const SEGMENTS_HEADER = [
  'track_id', 'segment_index', 'kind', 'start_frame', 'end_frame', 'duration_s',
  'length_um', 'speed_um_min', 'r2', 'backward', 'track_review_status', 'growth_rate_status',
  'counts_for_growth_rate',
  'status', 'export_scope',
].join(',');
/** `PREFIX_segments.csv` as `mtrack track --csv` writes it (mtrack.io SEGMENTS_CSV_COLUMNS). */
const PIPELINE_SEGMENTS_COLUMNS = SEGMENTS_HEADER.split(',').slice(0, -2);

const SUMMARY_HEADER = ['quantity', 'value', 'unit', 'n_tracks', 'source', 'export_scope'].join(',');

/**
 * Recognized tracks CSV headers for overwrite checks. Each identifies a file mtrack can
 * replace as its own output.
 */
const PREVIOUS_TRACKS_TABLE_HEADERS: readonly string[] = [
  TRACKS_TABLE_HEADER.split(',').slice(0, -2).join(','),
  // Written by 0.1.0 (released 2026-08-11) and every build until 2026-09-13,
  // when path_speed_qc_status was appended.
  [
    'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
    'displacement_um', 'path_length_um', 'straightness', 'mean_speed_um_min',
    'speed_sd_um_min', 'direction_rad', 'msd_alpha',
  ].join(','),
  // Written by 0.1.1 builds from 2026-09-13 until 2026-11-14, when the two
  // speed columns were renamed mean_path_speed_um_min and path_speed_sd_um_min.
  [
    'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
    'displacement_um', 'path_length_um', 'straightness', 'mean_speed_um_min',
    'speed_sd_um_min', 'direction_rad', 'msd_alpha', 'path_speed_qc_status',
  ].join(','),
];

const POINTS_HEADER = CURATED_POINTS_HEADER.split(',').slice(0, -1).join(',');
// Pipeline header without the two status columns.
const LEGACY_PIPELINE_SEGMENTS_HEADER = PIPELINE_SEGMENTS_COLUMNS.slice(0, -3).join(',');
// The header of a segments file written before counts_for_growth_rate existed.
const PRE_FLAG_PIPELINE_SEGMENTS_HEADER = PIPELINE_SEGMENTS_COLUMNS.slice(0, -1).join(',');
// The header before each phase's middle and distance from the cell body were appended
// (mtrack.io SEGMENTS_CSV_POSITION_COLUMNS); the viewer's save does not carry them.
const PRE_DISTANCE_PIPELINE_SEGMENTS_HEADER = PIPELINE_SEGMENTS_COLUMNS.join(',');
const PIPELINE_SEGMENTS_HEADER = [
  ...PIPELINE_SEGMENTS_COLUMNS, 'mid_y_um', 'mid_x_um', 'distance_from_body_um',
].join(',');
const PIPELINE_TRACKS_HEADER = TRACKS_TABLE_HEADER;

/** Accept viewer files without the eligibility columns. */
function rateCsvHeader(actual: string, expected: string): string {
  const current = currentTracksHeader(actual);
  const withoutStatuses = (header: string) => header.split(',').filter(name => name !== 'track_review_status' && name !== 'growth_rate_status').join(',');
  const legacy = withoutStatuses(expected);
  const alternatives = [expected, legacy];
  // A viewer built before counts_for_growth_rate saves segments without it.
  if (expected.includes('counts_for_growth_rate')) {
    const noFlag = (header: string) => header.split(',').filter(name => name !== 'counts_for_growth_rate').join(',');
    alternatives.push(noFlag(expected), noFlag(legacy));
  }
  if (expected.includes('export_scope') && expected.includes('track_review_status')) {
    alternatives.push(`${legacy},track_review_status,growth_rate_status`);
    alternatives.push(`${legacy.replace(',export_scope', '')},track_review_status,growth_rate_status,export_scope`);
  }
  return alternatives.includes(current) ? current : expected;
}

function validateRateStatus(name: string, value: string, where: string): boolean {
  if (name === 'track_review_status') {
    if (!CURATION_STATUSES.has(value)) throw new Error(`${where} has an invalid track_review_status.`);
    return true;
  }
  if (name === 'growth_rate_status') {
    if (!SUMMARY_TRUST_STATUSES.has(value)) throw new Error(`${where} has an invalid growth_rate_status.`);
    return true;
  }
  return false;
}
const KYMOGRAPH_MEASUREMENTS_HEADER = [
  'kymograph_id', 'source_sha256', 'measurement_id', 'roi_id', 'classification',
  'classification_note', 'start_row', 'start_column', 'start_frame',
  'start_source_frame', 'start_distance_px', 'end_row', 'end_column', 'end_frame',
  'end_source_frame', 'end_distance_px', 'elapsed_frames', 'duration_s',
  'distance_px', 'distance_um', 'slope_px_per_frame', 'speed_um_min', 'rate_value',
  'rate_unit', 'growth_axis_rate_value', 'growth_axis_rate_unit',
].join(',');
// `mtrack.kymograph.write_auto_segments_csv` uses the record's rate unit in both rate
// columns. The overwrite check accepts the header for each unit.
const KYMOGRAPH_AUTO_SEGMENTS_LEAD = [
  'kymograph_id', 'source_sha256', 'segment_id', 'roi_id', 'track_id',
  'seeded', 'status', 'classification', 'passes', 'reason',
  'start_row', 'start_column', 'start_frame', 'start_time_s',
  'start_distance_px', 'start_distance_um',
  'end_row', 'end_column', 'end_frame', 'end_time_s',
  'end_distance_px', 'end_distance_um',
  'elapsed_frames', 'distance_px', 'slope_px_per_frame', 'slope_se_px_per_frame',
];
const KYMOGRAPH_AUTO_SEGMENTS_TAIL = [
  'quality_score', 'rows', 'displacement_px', 'rms_px', 'snr', 'slope_t',
];
const KYMOGRAPH_AUTO_SEGMENTS_RATE_UNITS = ['um_per_min', 'um_per_frame', 'px_per_min', 'px_per_frame'];
const KYMOGRAPH_AUTO_SEGMENTS_HEADERS = KYMOGRAPH_AUTO_SEGMENTS_RATE_UNITS.map(unit => [
  ...KYMOGRAPH_AUTO_SEGMENTS_LEAD, `rate_${unit}`, `rate_se_${unit}`, ...KYMOGRAPH_AUTO_SEGMENTS_TAIL,
].join(','));

/** `rates.csv` -> `rates.auto_segments.csv`, as mtrack.cli._auto_segments_csv_path names it. */
function autoSegmentsCsvPath(csvPath: string): string {
  const name = basename(csvPath);
  const stem = name.slice(-4).toLowerCase() === '.csv' ? name.slice(0, -4) : name;
  return join(dirname(csvPath), `${stem}.auto_segments.csv`);
}

function saveCsvHeader(kind: MtrackSaveKind, scope?: MtrackSaveScope): string {
  if (kind === 'tracks_table_csv') return TRACKS_TABLE_HEADER;
  if (kind === 'tracks_csv') return CURATED_TRACKS_HEADER + (scope === undefined ? '' : ',export_scope');
  if (kind === 'points_csv') return CURATED_POINTS_HEADER + (scope === undefined ? '' : ',export_scope');
  if (kind === 'segments_csv') return SEGMENTS_HEADER;
  if (kind === 'summary_csv') return SUMMARY_HEADER;
  throw new Error(`${kind} is not a CSV save kind. Choose a table export.`);
}

/** Viewer CSV header with the accepted path-speed aliases. */
function previousSaveCsvHeaders(kind: MtrackSaveKind, scope?: MtrackSaveScope): string[] {
  const header = saveCsvHeader(kind, scope);
  const legacy = header.split(',').filter(name => name !== 'track_review_status' && name !== 'growth_rate_status').join(',');
  const oldName = new Map([...TRACKS_CSV_PREVIOUS_NAMES].map(([old, current]) => [current, old]));
  const previousNames = (value: string) => value.split(',').map(name => oldName.get(name) ?? name).join(',');
  const alternate = header.includes('export_scope') && header.includes('track_review_status')
    ? [`${legacy},track_review_status,growth_rate_status`, `${legacy.replace(',export_scope', '')},track_review_status,growth_rate_status,export_scope`] : [];
  return [...new Set([legacy, previousNames(header), previousNames(legacy), ...alternate, ...alternate.map(previousNames),
    ...(kind === 'tracks_table_csv' ? [PIPELINE_TRACKS_HEADER] : []),
  ])];
}

type OutputArtifact = { readonly description: string } & (
  | { readonly schema: string }
  | { readonly header: string; readonly previousHeaders?: readonly string[] }
  | { readonly headerPrefix: string }
  | { readonly format: 'html' | 'tiff' | 'column-csv' | 'png' | 'label-tiff' | 'columns-text' }
);

/** One cell of a Prism/Excel column table: a plain decimal number or nothing. */
const COLUMN_CSV_CELL = /^(?:-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)?$/u;

const OUTPUT_PREFIX_BYTES = 64 * 1024;

/** Read a top-level schema string without parsing the rest of a large file. */
function prefixSchema(prefix: string): string | undefined {
  if (!prefix.trimStart().startsWith('{')) return undefined;
  let depth = 0;
  let key: string | undefined;
  let expectingKey = false;
  let expectingValue = false;
  for (let i = 0; i < prefix.length; i += 1) {
    const c = prefix[i];
    if (c === '"') {
      const start = i;
      for (i += 1; i < prefix.length; i += 1) {
        if (prefix[i] === '\\') i += 1;
        else if (prefix[i] === '"') break;
      }
      let value: unknown;
      try { value = JSON.parse(prefix.slice(start, i + 1)); } catch { return undefined; }
      if (depth === 1) {
        if (expectingKey) {
          key = typeof value === 'string' ? value : undefined;
          expectingKey = false;
        } else if (expectingValue && key === 'schema') {
          return typeof value === 'string' ? value : undefined;
        }
        expectingValue = false;
      }
    } else if (c === '{' || c === '[') {
      depth += 1;
      if (depth === 1) expectingKey = true;
    } else if (c === '}' || c === ']') {
      depth -= 1;
    } else if (depth === 1 && c === ',') {
      key = undefined;
      expectingKey = true;
      expectingValue = false;
    } else if (depth === 1 && c === ':') {
      expectingValue = true;
    } else if (depth === 1 && c !== undefined && !/\s/u.test(c)) {
      expectingValue = false;
    }
  }
  return undefined;
}

/**
 * The table header of an mtrack CSV. Python's CSVs open with
 * mtrack.io.CSV_CALIBRATION_LINES comment lines naming the calibration; the
 * header follows them. Older files and the viewer's saves start with it.
 */
const CSV_CALIBRATION_LINES = 3;
function csvTableHeaderLine(prefix: string): string {
  const lines = prefix.split(/\r?\n/u, CSV_CALIBRATION_LINES + 1);
  return (lines[0] ?? '').startsWith('# mtrack calibration:')
    ? lines[CSV_CALIBRATION_LINES] ?? ''
    : lines[0] ?? '';
}

/** Content identity, never a filename, authorises replacement. */
function isOutputArtifact(path: string, artifact: OutputArtifact): boolean {
  const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const entry = fstatSync(fd);
    if (!entry.isFile() || entry.nlink > 1) return false;
    const buffer = Buffer.alloc(OUTPUT_PREFIX_BYTES);
    let length = 0;
    while (length < buffer.length) {
      const count = readSync(fd, buffer, length, buffer.length - length, null);
      if (count === 0) break;
      length += count;
    }
    const prefix = buffer.subarray(0, length).toString('utf8');
    if ('schema' in artifact) return prefixSchema(prefix) === artifact.schema;
    if ('header' in artifact) {
      const first = csvTableHeaderLine(prefix);
      return first === artifact.header || (artifact.previousHeaders ?? []).includes(first ?? '');
    }
    if ('headerPrefix' in artifact) {
      const first = csvTableHeaderLine(prefix);
      return first === artifact.headerPrefix || first.startsWith(`${artifact.headerPrefix},`);
    }
    if (artifact.format === 'column-csv') {
      // A header of names, then rows of numbers: what `mtrack table` writes for
      // its growth-rate and group-median columns. The header holds the person's
      // labels, so only the shape below it identifies the file.
      return prefix.includes('\n')
        && prefix.split(/\r?\n/u).slice(1).every(line => line.split(',').every(cell => COLUMN_CSV_CELL.test(cell)));
    }
    if (artifact.format === 'html') {
      return /^\s*<!doctype html>/iu.test(prefix)
        && /<meta\s+name=["']mtrack-(?:title|artifact-build|kymograph-build|gallery-id|region-viewer-template-sha256)["']\s+content=["'][^"']+["']/u.test(prefix);
    }
    const magic = buffer.subarray(0, 4).toString('hex');
    // The pictures and label images the regions, kymograph and compare
    // commands write beside their records, and compare's column guide.
    if (artifact.format === 'png') return magic === '89504e47';
    if (artifact.format === 'label-tiff') return ['49492a00', '4d4d002a', '49492b00', '4d4d002b'].includes(magic);
    if (artifact.format === 'columns-text') return prefix.startsWith('Columns of ');
    const imagejMarker = Buffer.from('mtrack.synth synthetic EB-comet movie', 'utf16le');
    const bytes = buffer.subarray(0, length);
    return ['49492a00', '4d4d002a', '49492b00', '4d4d002b'].includes(magic)
      && (prefix.includes('mtrack.synth') || bytes.includes(imagejMarker) || bytes.includes(imagejMarker.swap16()));
  } finally {
    closeSync(fd);
  }
}

const SUMMARY_UNITS = new Set([
  'um', 'um/min', 's', '1/min', '1/um', '%', 'ratio', 'text', 'tracks', 'points', 'segments',
]);

/** The summary rows whose value is words, not a number (docs/CONTRACT.md, the
 *  summary table): the two `qc.trust` statuses and their lines. */
// `unreadable` is what the page writes for a qc.trust block it cannot read.
const SUMMARY_TRUST_STATUSES = new Set(['usable', 'usable_with_caveats', 'withheld', 'not_measured', 'unreadable']);
const SUMMARY_TEXT_QUANTITY = /^(growth_rate|event_rates)_trust_(status|line)$/u;
const SUMMARY_TEXT_MAX_CHARS = 2000;

/**
 * One CSV row split into cells. A cell may be double-quoted, with each inner
 * quote doubled; only the summary table's text values are written that way.
 */
function splitCsvRow(line: string, where: string): string[] {
  const cells: string[] = [];
  let cell = '';
  let quoted = false;
  let wasQuoted = false;
  for (let i = 0; i < line.length; i += 1) {
    const c = line[i] as string;
    if (quoted) {
      if (c === '"' && line[i + 1] === '"') { cell += '"'; i += 1; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === ',') {
      cells.push(cell);
      cell = '';
      wasQuoted = false;
    } else if (c === '"' && cell === '' && !wasQuoted) {
      quoted = true;
      wasQuoted = true;
    } else if (wasQuoted) {
      throw new Error(`${where} has text after a closing quote.`);
    } else {
      cell += c;
    }
  }
  if (quoted) throw new Error(`${where} has an unclosed quote.`);
  cells.push(cell);
  return cells;
}

const CURATION_STATUSES = new Set(['unreviewed', 'verified', 'rejected']);
const PATH_SPEED_QC_STATUSES = new Set([
  'eligible', 'excluded', 'unavailable', 'not_assessed', 'rejected',
]);

/** The refusal for a save over the limit, from the input schema or the byte check. */
function saveTooLargeMessage(bytes: number): string {
  return `The save text is ${describeBytes(bytes)} (${bytes.toLocaleString('en-US')} bytes of UTF-8), over the `
    + `${describeBytes(MTRACK_LIMITS.maxSaveBytes)} save limit, so nothing was written. For a table, save a narrower `
    + 'scope (non_rejected or marked instead of all). A curation or groundtruth export is saved whole; to save a '
    + 'larger one, start the connector with MTRACK_MAX_SAVE_BYTES set higher (at most 64 MiB).';
}

function savePayloadBytes(text: string): number {
  const bytes = Buffer.byteLength(text, 'utf8');
  if (bytes > MTRACK_LIMITS.maxSaveBytes) throw new Error(saveTooLargeMessage(bytes));
  return bytes;
}

/**
 * Column positions in a saved table, found by header name. The first column
 * of `expected` that the header lacks is named in the refusal; a header that
 * has every column but differs in order or holds extra columns is refused
 * whole. Nothing below reads a column by its position.
 */
function csvColumnsByName(kind: string, header: string, expected: string): Map<string, number> {
  // A tracks table may carry the speed columns under their pre-rename names.
  const names = (kind === 'points_csv' ? header : currentTracksHeader(header)).split(',');
  const missing = expected.split(',').find(name => !names.includes(name));
  if (missing !== undefined) {
    throw new Error(`${kind} has an unexpected header: the ${missing} column is missing. Expected exactly ${expected}.`);
  }
  if (names.join(',') !== expected) {
    throw new Error(`${kind} has an unexpected header. Expected exactly ${expected}.`);
  }
  return new Map(names.map((name, index) => [name, index]));
}

/**
 * Validate the fixed, unquoted CSV dialect emitted by viewer/src/curate.js.
 *
 * Checking only that a value is "text" would still make the save tool a blob
 * writer. The exact header, row width, numeric cells, gap values and verdicts
 * are stable parts of the tabular contract and are cheap to verify here.
 */
function validateCuratedCsv(kind: 'tracks_csv' | 'points_csv', text: string): void {
  if (text.includes('\0')) throw new Error(`${kind} contains a NUL byte and is not a valid curated CSV.`);
  const lines = text.split('\n');
  if (lines.at(-1) === '') lines.pop();
  if (lines.length === 0) throw new Error(`${kind} is empty.`);
  const normalised = lines.map(line => line.endsWith('\r') ? line.slice(0, -1) : line);
  const expectedHeader = kind === 'tracks_csv' ? rateCsvHeader(normalised[0] ?? '', CURATED_TRACKS_HEADER) : CURATED_POINTS_HEADER;
  const columns = csvColumnsByName(kind, normalised[0] as string, expectedHeader);
  const statusAt = columns.get('status') as number;
  const qcAt = kind === 'tracks_csv' ? columns.get('path_speed_qc_status') as number : -1;
  const gapAt = kind === 'points_csv' ? columns.get('gap') as number : -1;
  const wholeAt = kind === 'points_csv'
    ? new Set([columns.get('track_id') as number, columns.get('frame') as number])
    : new Set<number>();

  const width = columns.size;
  for (let index = 1; index < normalised.length; index += 1) {
    const row = normalised[index] as string;
    const cells = row.split(',');
    if (cells.length !== width) {
      throw new Error(`${kind} row ${index + 1} has ${cells.length} columns; expected ${width}.`);
    }
    const status = cells[statusAt];
    if (status === undefined || !CURATION_STATUSES.has(status)) {
      throw new Error(`${kind} row ${index + 1} has unknown status ${JSON.stringify(status)}.`);
    }
    if (qcAt >= 0 && !PATH_SPEED_QC_STATUSES.has(cells[qcAt] as string)) {
      throw new Error(`${kind} row ${index + 1} has unknown path-speed QC status ${JSON.stringify(cells[qcAt])}.`);
    }
    for (let column = 0; column < width; column += 1) {
      if (column === statusAt || column === qcAt || validateRateStatus(expectedHeader.split(',')[column]!, cells[column]!, `${kind} row ${index + 1}`)) continue;
      const cell = cells[column] as string;
      if (column === gapAt) {
        if (cell !== 'True' && cell !== 'False') {
          throw new Error(`${kind} row ${index + 1} has invalid gap value ${JSON.stringify(cell)}.`);
        }
        continue;
      }
      if (cell !== '' && !Number.isFinite(Number(cell))) {
        throw new Error(`${kind} row ${index + 1}, column ${column + 1} is not numeric.`);
      }
      if (wholeAt.has(column) && !/^-?\d+$/u.test(cell)) {
        throw new Error(`${kind} row ${index + 1}, column ${column + 1} must be a whole number.`);
      }
    }
  }
}

function validateTracksTableCsv(text: string): void {
  const kind = 'tracks_table_csv';
  if (text.includes('\0')) {
    throw new Error(`${kind} contains a NUL byte and is not a valid CSV.`);
  }
  const lines = text.split('\n');
  if (lines.at(-1) === '') lines.pop();
  const normalised = lines.map(line => line.endsWith('\r') ? line.slice(0, -1) : line);
  const expectedHeader = rateCsvHeader(normalised[0] ?? '', PIPELINE_TRACKS_HEADER);
  const columns = csvColumnsByName(kind, normalised[0] ?? '', expectedHeader);
  const qcAt = columns.get('path_speed_qc_status') as number;
  const width = columns.size;
  for (let index = 1; index < normalised.length; index += 1) {
    const cells = (normalised[index] as string).split(',');
    if (cells.length !== width) {
      throw new Error(`${kind} row ${index + 1} has ${cells.length} columns; expected ${width}.`);
    }
    if (!PATH_SPEED_QC_STATUSES.has(cells[qcAt] as string)) {
      throw new Error(`${kind} row ${index + 1} has unknown path-speed QC status ${JSON.stringify(cells[qcAt])}.`);
    }
    for (let column = 0; column < width; column += 1) {
      if (column === qcAt || validateRateStatus(expectedHeader.split(',')[column]!, cells[column]!, `${kind} row ${index + 1}`)) continue;
      const cell = cells[column] as string;
      if (cell !== '' && !Number.isFinite(Number(cell))) {
        throw new Error(`${kind} row ${index + 1}, column ${column + 1} is not numeric.`);
      }
    }
  }
}

/**
 * Validate a scoped viewer table: the exact header (the legacy columns plus
 * `export_scope` for tracks and points), typed cells, and an `export_scope`
 * on every row equal to the requested scope. The last check binds the file's
 * contents to the scope in its name.
 */
function validateScopedCsv(kind: ScopedSaveKind, scope: MtrackSaveScope, text: string): void {
  if (text.includes('\0')) throw new Error(`${kind} contains a NUL byte and is not a valid CSV.`);
  const lines = text.split('\n');
  if (lines.at(-1) === '') lines.pop();
  if (lines.length === 0) throw new Error(`${kind} is empty.`);
  const normalised = lines.map(line => line.endsWith('\r') ? line.slice(0, -1) : line);
  const latestHeader = {
    tracks_csv: saveCsvHeader('tracks_csv', scope),
    points_csv: `${CURATED_POINTS_HEADER},export_scope`,
    segments_csv: SEGMENTS_HEADER,
    summary_csv: SUMMARY_HEADER,
  }[kind];
  const expectedHeader = rateCsvHeader(normalised[0] ?? '', latestHeader);
  const header = kind === 'tracks_csv' ? currentTracksHeader(normalised[0] as string) : normalised[0];
  if (header !== expectedHeader) {
    throw new Error(`${kind} (scope ${scope}) has an unexpected header. Expected exactly ${expectedHeader}.`);
  }
  const columns = expectedHeader.split(',');
  const width = columns.length;
  const wholeNumber = (cell: string): boolean => /^-?\d+$/u.test(cell);
  const numberOrBlank = (cell: string): boolean => cell === '' || Number.isFinite(Number(cell));
  for (let index = 1; index < normalised.length; index += 1) {
    const where = `${kind} row ${index + 1}`;
    const cells = kind === 'summary_csv'
      ? splitCsvRow(normalised[index] as string, where)
      : (normalised[index] as string).split(',');
    if (cells.length !== width) {
      throw new Error(`${where} has ${cells.length} columns; expected ${width}.`);
    }
    // A summary row's value is a number unless its unit is `text`, which only
    // the trust rows use: a status from the closed set, or the status line.
    const textRow = kind === 'summary_csv' && cells[columns.indexOf('unit')] === 'text';
    if (textRow) {
      const quantity = cells[columns.indexOf('quantity')] as string;
      const value = cells[columns.indexOf('value')] as string;
      const match = SUMMARY_TEXT_QUANTITY.exec(quantity);
      if (match === null) {
        throw new Error(`${where} has unit text, which only growth_rate_trust_status, growth_rate_trust_line, event_rates_trust_status and event_rates_trust_line take; its quantity is ${JSON.stringify(quantity)}.`);
      }
      if (match[2] === 'status' ? !SUMMARY_TRUST_STATUSES.has(value)
        : value.trim() === '' || value.length > SUMMARY_TEXT_MAX_CHARS || /[\u0000-\u001f\u007f]/u.test(value)) {
        throw new Error(`${where} (${quantity}) has invalid value ${JSON.stringify(value.slice(0, 120))}.`);
      }
    }
    if (cells[columns.indexOf('export_scope')] !== scope) {
      throw new Error(`${where} has export_scope ${JSON.stringify(cells.at(-1))}, but the request named scope ${scope}.`);
    }
    for (let column = 0; column < width; column += 1) {
      const name = columns[column] as string;
      const cell = cells[column] as string;
      let ok: boolean;
      if (name === 'export_scope') ok = cell === scope;
      else if (validateRateStatus(name, cell, where)) ok = true;
      else if (name === 'status') ok = CURATION_STATUSES.has(cell);
      else if (name === 'path_speed_qc_status') ok = PATH_SPEED_QC_STATUSES.has(cell);
      else if (name === 'gap' || name === 'backward') ok = cell === 'True' || cell === 'False';
      // Blank when the result predates the flag (viewer exports.js).
      else if (name === 'counts_for_growth_rate') ok = cell === 'True' || cell === 'False' || cell === '';
      else if (name === 'kind') ok = cell === 'growth' || cell === 'pause' || cell === 'shrink';
      else if (name === 'quantity') ok = /^[a-z][a-z0-9_]{0,95}$/u.test(cell);
      else if (name === 'unit') ok = SUMMARY_UNITS.has(cell);
      else if (name === 'source') ok = cell === 'viewer' || cell === 'python_run';
      else if (name === 'n_tracks') ok = cell === '' || /^\d+$/u.test(cell);
      else if (name === 'value' && textRow) ok = true;
      else if (
        name === 'track_id' || name === 'frame' || name === 'segment_index'
        || (kind !== 'tracks_csv' && (name === 'start_frame' || name === 'end_frame'))
      ) ok = wholeNumber(cell);
      else ok = numberOrBlank(cell);
      if (!ok) {
        throw new Error(`${where}, column ${column + 1} (${name}) has invalid value ${JSON.stringify(cell)}.`);
      }
    }
  }
}

function validateSavePayload(kind: MtrackSaveKind, text: string, scope?: MtrackSaveScope): number {
  const bytes = savePayloadBytes(text);
  // Two invisible differences from what the viewer writes, each named here
  // because the later checks would report a header, token or column count
  // that looks correct on screen.
  if (text.startsWith('\uFEFF')) {
    throw new Error(`The ${kind} text begins with a byte-order mark (U+FEFF), which the viewer never writes. Remove that first character and save again.`);
  }
  if (kind !== 'curation' && kind !== 'groundtruth' && kind !== 'marks') {
    const blankLines = /(?:\r?\n)+$/u.exec(text)?.[0].split('\n').length ?? 1;
    if (blankLines > 2) {
      throw new Error(`The ${kind} text ends with ${blankLines - 2} blank line${blankLines - 2 === 1 ? '' : 's'} after the last row. Remove ${blankLines - 2 === 1 ? 'it' : 'them'} and save again.`);
    }
  }
  if (scope !== undefined) {
    if (!isScopedSaveKind(kind)) {
      throw new Error(`${kind} saves take no scope.`);
    }
    validateScopedCsv(kind, scope, text);
    return bytes;
  }
  if (kind === 'segments_csv' || kind === 'summary_csv') {
    throw new Error(`${kind} saves need a scope (all, non_rejected, or marked).`);
  }
  if (kind === 'tracks_table_csv') {
    validateTracksTableCsv(text);
    return bytes;
  }
  if (kind === 'tracks_csv' || kind === 'points_csv') {
    validateCuratedCsv(kind, text);
    return bytes;
  }

  if (kind === 'curation') validateCurationJson(text);
  else if (kind === 'groundtruth') validateGroundTruthJson(text);
  // Marks use the Python reader and the retained movie context before writing.
  return bytes;
}

/**
 * mt_demo's default argument. It is not what a new user is offered first: the
 * menu leads with mt_synth (DEMO_START_WITH), because every registered real
 * movie withholds its growth rate on the demo run.
 */
const DEFAULT_DEMO_DATASET = 'zenodo-4501412-eb3-timelapse';

/**
 * The first thing the demo menu offers. Measured at the default seed on
 * 2026-11-14: realistic_tirf recovers a median of 14.23
 * against a true 14.98 µm/min, usable with caveats.
 */
const DEMO_START_WITH = {
  tool: 'mt_synth',
  arguments: {},
  reason: 'mt_synth simulates an EB-comet movie whose answer is known, tracks it with the shipped pipeline and scores the result in a few seconds, with no download. At the default seed its growth rate is usable with caveats, about 5% below the known answer.',
} as const;
const DEMO_ANALYSIS_REVISION = 'v2-calibration-honesty';
/**
 * The detector every registered demo runs. It is NOT mt_track's default (DoG):
 * the demo capability statements and QC findings were measured with steerable,
 * so the demo keeps it until those claims are re-measured. Changing this value
 * is a quantity-affecting change: bump DEMO_ANALYSIS_REVISION with it and
 * re-measure every stated demo claim. A cached pair that records a different
 * detector is already rejected below.
 */
const DEMO_DETECTOR = 'steerable' as const satisfies 'dog' | 'log' | 'steerable';
/** The caveat in the reply, and its full account in the notes. */
const DEMO_DETECTOR_SENTENCE = 'Spots from a different detector than mt_track\'s default.';
const DEMO_DETECTOR_NOTE = 'The demo runs found comets with a different spot detector than a tracking run uses by default, so a demo number and a tracking-run number on the same movie come from different detectors.';

type DemoProfile = {
  readonly id:
    | 'zenodo-4501412-eb3-timelapse'
    | 'cil-40366-eb1'
    | 'ssbd-11740-venus-eb1'
    | 'zenodo-6850280-llcpk1-apoptotic';
  readonly name: string;
  readonly licenceTier: MtrackLicenceTier;
  readonly frameIntervalS: number;
  readonly pixelSizeUm: number | null;
  readonly calibrationSource: string;
  readonly capability: MtrackDemoCapability;
};

const DEMO_PROFILES = [
  {
    id: 'zenodo-4501412-eb3-timelapse',
    name: 'EB3-GFP timelapse with nocodazole addition',
    licenceTier: 'permissive',
    frameIntervalS: 10.000061988830566,
    pixelSizeUm: 0.26666673777779676,
    calibrationSource: 'metadata',
    capability: {
      level: 'qualitative-only',
      primarySummary: 'An example of a movie that cannot give a growth rate. At about 10 s per frame a comet growing at 20 µm/min moves about 12.5 px between frames, farther than the linking distance mtrack measures from the detections, so the demo run withholds the rate (the fastest comets are cut off), and the spots are too crowded for a longer distance. Use it to inspect detections, track overlays, and the response after nocodazole addition.',
      canSupport: [
        'Qualitative inspection of real EB3-GFP imagery and tracker overlays.',
        'A calibrated spatial scale and a reproducible viewer demonstration.',
      ],
      cannotSupport: [
        'A growth rate: the demo run withholds it at 10 s/frame.',
        'Shrinkage, rescue, or true catastrophe frequency from an EB-comet marker.',
      ],
      quantitativeGrowthRatesTrustworthy: false,
    },
  },
  {
    id: 'cil-40366-eb1',
    name: 'GFP-EB1 comets in LLC-PK1 pig kidney epithelial cells',
    licenceTier: 'permissive',
    frameIntervalS: 2,
    pixelSizeUm: null,
    calibrationSource: 'spatial-unknown; temporal-verified',
    capability: {
      level: 'pixel-units-only',
      primarySummary: 'An example of a movie that cannot give a growth rate in µm/min: its pixel size is genuinely unknown, so mtrack withholds every micrometre speed, and on the demo\'s 60 frames the detected spots are also too crowded to link reliably. The 2 s/frame interval is real. Heavy out-of-focus background makes this a threshold-sensitive detection stress test, so automatic detections must be checked against the overlay rather than treated as complete.',
      canSupport: [
        'Temporal tracking, and speeds in px/min or px/frame from a run whose trust line does not withhold the growth rate.',
        'Qualitative evaluation of detection under widefield background.',
      ],
      cannotSupport: [
        'Any micrometre-based distance or speed finding until pixel size is supplied from a real source.',
        'Shrinkage, rescue, or true catastrophe frequency from an EB-comet marker.',
      ],
      quantitativeGrowthRatesTrustworthy: false,
    },
  },
  {
    id: 'ssbd-11740-venus-eb1',
    name: 'Venus-EB1 and mCherry-ZO-1 in Eph4 mouse epithelial cells',
    licenceTier: 'noncommercial',
    frameIntervalS: 3,
    pixelSizeUm: 0.04,
    calibrationSource: 'verified mixed metadata/deposit-prose',
    capability: {
      level: 'calibrated-exploratory',
      primarySummary: 'An example of a movie that cannot give a growth rate at the demo\'s settings: at 3 s/frame and 0.04 µm/px a comet growing at 20 µm/min moves 25 px between frames, farther than the linking distance mtrack measures from the detections, so the demo run withholds the rate. Venus-EB1 is in channel 1 of a TCYX stack. The source terms require noncommercial opt-in and prohibit redistribution through this project.',
      canSupport: [
        'Exploratory calibrated EB1 tracking after overlay and parameter-sensitivity review.',
        'A two-channel loader demonstration that verifies the comets are read from channel 1.',
      ],
      cannotSupport: [
        'A growth rate from the demo settings, which withhold it.',
        'A real-data accuracy claim; the movie has no independent human ground truth.',
        'Commercial use, committing the movie bytes, or redistributing them.',
        'Shrinkage, rescue, or true catastrophe frequency from an EB-comet marker.',
      ],
      quantitativeGrowthRatesTrustworthy: false,
    },
  },
  {
    id: 'zenodo-6850280-llcpk1-apoptotic',
    name: 'LLC-PK1 cell expressing mEmerald-EB3, apoptotic',
    licenceTier: 'permissive',
    frameIntervalS: 2,
    pixelSizeUm: 0.043,
    calibrationSource: 'deposit-prose via registry',
    capability: {
      level: 'calibrated-exploratory',
      primarySummary: 'An example of a movie that cannot give a growth rate at the demo\'s settings: at 2 s/frame and 0.043 µm/px a comet growing at 20 µm/min moves 15.5 px between frames, farther than the linking distance mtrack measures from the detections, so the demo run withholds the rate. On the verified first 60 frames the demo analysis also raises many_short_tracks (a routine note) and low_snr and noise_dominated_tracking (caveats on the rate). Use it for overlay review, parameter-sensitivity checks, and manual curation; it supports no accuracy claim and no biological conclusion about apoptosis.',
      canSupport: [
        'Calibrated EB3 overlay review, parameter-sensitivity work, and manual curation on real microscopy.',
        'A loader demonstration for a TIFF whose 167 time points are labelled as Z slices and whose calibration exists only in deposit prose.',
      ],
      cannotSupport: [
        'A real-data accuracy claim; the movie has no independent human ground truth.',
        'A biological comparison or conclusion about apoptosis from this single apoptotic-cell movie.',
        'A growth rate from the demo parameters, which withhold it.',
        'Shrinkage, rescue, or true catastrophe frequency from an EB-comet marker.',
      ],
      quantitativeGrowthRatesTrustworthy: false,
    },
  },
] as const satisfies readonly DemoProfile[];

const DEMO_DATASET_IDS = [
  'zenodo-4501412-eb3-timelapse',
  'cil-40366-eb1',
  'ssbd-11740-venus-eb1',
  'zenodo-6850280-llcpk1-apoptotic',
] as const;

const DEMO_PROFILE_BY_ID = new Map<string, DemoProfile>(
  DEMO_PROFILES.map(profile => [profile.id, profile]),
);

/**
 * One scannable line per demo in mt_demo_menu's text: what the movie shows,
 * its licence as the registry names it, and why its demo run gives no rate.
 * The structured capability keeps the full statements; the regression suite
 * checks each licence here against data/registry.json.
 */
const DEMO_MENU_LINES: Readonly<Record<DemoProfile['id'], { shows: string; licence: string; note?: string }>> = {
  'zenodo-4501412-eb3-timelapse': { shows: 'EB3-GFP, nocodazole added', licence: 'CC-BY-4.0' },
  'cil-40366-eb1': { shows: 'GFP-EB1 in LLC-PK1 cells', licence: 'Public Domain' },
  'ssbd-11740-venus-eb1': {
    shows: 'Venus-EB1 in Eph4 cells, channel 1',
    licence: 'CC BY-NC 4.0: noncommercial use only, never redistribute; pass allow_noncommercial=true',
  },
  'zenodo-6850280-llcpk1-apoptotic': {
    shows: 'mEmerald-EB3 in one apoptotic LLC-PK1 cell',
    licence: 'CC-BY-4.0',
    note: 'supports no accuracy or apoptosis claim',
  },
};

/** A calibration value rounded to what the menu needs: 0.267 µm/px, 10 s/frame. */
function menuNumber(value: number): string {
  return String(Number(value.toPrecision(3)));
}

function demoMenuText(): string {
  return [
    'Start here: call mt_synth with no arguments. It simulates a comet movie with a known answer and scores tracking on it in seconds.',
    '',
    // Each row below gives its own calibration (cil-40366-eb1: pixel size unknown).
    'Real movies for mt_demo(dataset_id=…) show real imagery; every demo withholds its growth rate: comets move too far between frames. Demos use a different spot detector from tracking\'s default.',
    ...DEMO_PROFILES.map(profile => {
      const line = DEMO_MENU_LINES[profile.id];
      const pixel = profile.pixelSizeUm === null ? 'pixel size unknown' : `${menuNumber(profile.pixelSizeUm)} µm/px`;
      return `- ${profile.id}${profile.id === DEFAULT_DEMO_DATASET ? ' (default)' : ''}: ${line.shows}; ${pixel}, ${menuNumber(profile.frameIntervalS)} s/frame; ${line.licence}${line.note === undefined ? '' : `; ${line.note}`}.`;
    }),
    'Limits for one movie: mt_dataset_catalog(query=<id>).',
  ].join('\n');
}

const demoDatasetSchema = z.object({
  id: z.string().min(1).max(128),
  name: z.string().min(1).max(1024),
  doi: z.string().max(256).nullable(),
  licence: z.string().max(256).nullable(),
  licenceTier: licenceTierSchema,
  attribution: z.string().max(2000).nullable(),
  sha256: z.string().regex(/^[a-f0-9]{64}$/u).nullable(),
}).strict();

const demoLoadedMovieSchema = z.object({
  moviePath: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  dataRoot: z.string().min(1).max(MTRACK_LIMITS.maxPathChars),
  movieFrames: z.number().int().positive(),
  calibration: z.object({
    pixelSizeUm: z.number().positive().finite(),
    frameIntervalS: z.number().positive().finite(),
    source: z.string().min(1).max(64),
  }).strict(),
}).strict();

const demoInspectSchema = z.discriminatedUnion('kind', [
  z.object({
    kind: z.literal('ready'),
    dataset: demoDatasetSchema,
    movieCache: z.enum(['verified-hit', 'invalid']),
    movie: demoLoadedMovieSchema,
  }).strict(),
  z.object({
    kind: z.literal('needs-fetch'),
    dataset: demoDatasetSchema,
    movieCache: z.enum(['miss', 'invalid']),
    invalidFile: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional(),
    invalidReason: z.string().min(1).max(12_000).optional(),
  }).strict(),
  z.object({
    kind: z.literal('error'),
    errorType: z.enum(['not-found', 'licence', 'dataset', 'verification']),
    message: z.string().min(1).max(12_000),
  }).strict(),
]);

const demoFetchSchema = z.discriminatedUnion('kind', [
  z.object({
    kind: z.literal('ready'),
    movie: demoLoadedMovieSchema,
  }).strict(),
  z.object({
    kind: z.literal('unavailable'),
    message: z.string().min(1).max(12_000),
  }).strict(),
  z.object({
    kind: z.literal('invalid'),
    message: z.string().min(1).max(12_000),
    // The failed check, from VerificationError.reason when Python records it.
    reason: z.string().max(64).nullable().optional(),
  }).strict(),
  z.object({
    kind: z.literal('error'),
    message: z.string().min(1).max(12_000),
  }).strict(),
]);

const demoTrackingSchema = z.object({
  movieFrames: z.number().int().positive(),
  calibration: z.object({
    pixelSizeUm: z.number().positive().finite(),
    frameIntervalS: z.number().positive().finite(),
    source: z.string().min(1).max(64),
  }).strict(),
}).strict();

/**
 * Say why calling `mt_demo` again cannot change this, when it cannot.
 *
 * `mt_demo`'s answer to an unusable cache is to discard it and track the movie
 * again. That is right when the cache is stale, half-written, or left over from
 * an older analysis revision. It is useless when the *document* is what fails
 * validation, because the writer that just produced it will produce it again:
 * the caller pays a 20-second analysis to arrive at a byte-identical error, and
 * nothing in the reply told it not to. So `mt_demo` was re-run on every attempt.
 *
 * A failure a retry cannot clear has to say so in the same note that names it,
 * or the model reaches for the obvious remedy. This returns that note, or null
 * when tracking again is a reasonable thing to do.
 *
 * The cause is restated here in short form rather than left to the note above.
 * Notes are capped at `maxNoteChars` and a validation message runs well past
 * that, so the full complaint arrives truncated; a caller told only "do not
 * retry" without a reason in the same breath has been given an instruction and
 * no argument.
 */
export function demoRetryIsFutile(
  failure: { readonly complaint?: string; readonly documentFailure?: boolean },
): string | null {
  if (failure.documentFailure !== true) return null;
  const complaint = (failure.complaint ?? '').trim();
  const firstSentence = /^[\s\S]*?[.!?](?=\s|$)/u.exec(complaint)?.[0] ?? complaint;
  const cause = (firstSentence || 'The document failed validation.').slice(0, 240).trim();
  return (
    `Do not call mt_demo again for this dataset: ${cause.endsWith('.') ? cause : `${cause}.`} `
    + 'That is a property of the document this analysis writes, not of the cache or the network — '
    + 'this call tracked the movie from scratch and re-running the same analysis will produce it again. '
    + 'Reinstall or upgrade the mtrack Python package this connector runs, or report the message above.'
  );
}

/**
 * Static Python only: callers supply values after `-c`, never code. All
 * registry lookup, licence gating, local resolution, byte/hash/magic
 * verification, fetching and calibration are delegated to mtrack.datasets.
 */
const DEMO_INSPECT_PYTHON = String.raw`
import json
import sys
from pathlib import Path
import mtrack
from mtrack import datasets

dataset_id, demo_root, max_frames_text, allow_noncommercial_text = sys.argv[1:5]
max_frames = int(max_frames_text)
allow_noncommercial = allow_noncommercial_text == "true"
demo_root_path = Path(demo_root)

def emit(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
    raise SystemExit(0)

def dataset_value(entry):
    attribution = entry.get("attribution") or entry.get("provenance")
    return {
        "id": entry["id"],
        "name": entry["name"],
        "doi": entry.get("doi"),
        "licence": entry.get("licence"),
        "licenceTier": entry["licence_tier"],
        "attribution": attribution,
        "sha256": entry.get("sha256"),
    }

def preserve_embedded_calibration(entry, movie):
    calibration = entry.get("calibration") or {}
    if (
        isinstance(calibration, dict)
        and calibration.get("source") == "metadata"
        and calibration.get("pixel_size_um") is not None
        and calibration.get("frame_interval_s") is not None
    ):
        spec = entry.get("movie") or {}
        reread = mtrack.io.load_movie(
            movie.meta.path,
            frame_range=range(max_frames),
            channel=int(spec.get("channel") or 0),
            **({"axes": spec["axes"]} if spec.get("axes") else {}),
        )
        if (
            reread.calib.source != "metadata"
            or float(reread.calib.pixel_size_um) != float(calibration["pixel_size_um"])
            or float(reread.calib.frame_interval_s) != float(calibration["frame_interval_s"])
        ):
            raise datasets.VerificationError(
                f"{entry['id']!r}: the registry says calibration is embedded, "
                "but a no-override load did not reproduce it exactly."
            )
        return reread
    return movie

def load_from(entry, root):
    artefact = datasets.local_path(dataset_id, root)
    if not artefact.exists():
        return None
    datasets.verify_file(artefact, entry)
    movie = datasets.load(
        dataset_id,
        root,
        fetch_if_missing=False,
        allow_noncommercial=allow_noncommercial,
        frame_range=range(max_frames),
        quiet=True,
    )
    movie = preserve_embedded_calibration(entry, movie)
    movie_path = movie.meta.path
    if not movie_path:
        raise datasets.DatasetError(
            f"{dataset_id!r} loaded without a source path, so mt_demo cannot "
            "verify its cached result against the movie."
        )
    return {
        "moviePath": str(Path(movie_path).resolve()),
        "dataRoot": str(Path(root).resolve()),
        "movieFrames": int(movie.n_frames),
        "calibration": {
            "pixelSizeUm": float(movie.calib.pixel_size_um),
            "frameIntervalS": float(movie.calib.frame_interval_s),
            "source": str(movie.calib.source),
        },
    }

try:
    entry = datasets.get_dataset(dataset_id)
except datasets.DatasetNotFound:
    ids = ", ".join(sorted(item["id"] for item in datasets.list_datasets()))
    emit({
        "kind": "error",
        "errorType": "not-found",
        "message": f"Unknown dataset {dataset_id!r}. Available dataset ids: {ids}",
    })
except datasets.DatasetError as exc:
    emit({"kind": "error", "errorType": "dataset", "message": str(exc)})

if not datasets.may_fetch_by_default(entry):
    try:
        # Use the dataset module's single licence policy before looking at even
        # locally cached bytes. Calling fetch here would conflate accepting the
        # opt-in with network availability and could spend the whole demo
        # timeout before the ordinary offline path has a chance to report.
        datasets._check_licence(entry, allow_noncommercial)
    except datasets.LicenceError as exc:
        licence = entry.get("licence") or "no licence identifier at the source"
        emit({
            "kind": "error",
            "errorType": "licence",
            "message": (
                f"mt_demo refuses {dataset_id!r} without the explicit local-use opt-in: "
                f"licence {licence}, tier {entry['licence_tier']!r}. "
                "Pass allow_noncommercial=true to mt_demo. The movie bytes must "
                "remain gitignored and must never be committed or redistributed. "
                f"Dataset-layer refusal: {exc}"
            ),
        })

# A cached file whose bytes verify can still be unreadable: the loader then
# raises its answer type, which is a bad cache like a failed verification.
BAD_CACHE = (datasets.DatasetError, mtrack.io.MovieAnswer)

demo_invalid = False
invalid_detail = {}
try:
    loaded = load_from(entry, demo_root_path)
except BAD_CACHE as exc:
    # VerificationError is a DatasetError. Name the file mt_demo refused, so
    # the reply can say which file is bad and why.
    demo_invalid = True
    loaded = None
    try:
        invalid_file = str(datasets.local_path(dataset_id, demo_root_path).resolve())
    except Exception:
        invalid_file = str(demo_root_path.resolve())
    invalid_detail = {
        "invalidFile": invalid_file,
        "invalidReason": str(exc) or type(exc).__name__,
    }
if loaded is not None:
    emit({
        "kind": "ready",
        "dataset": dataset_value(entry),
        "movieCache": "verified-hit",
        "movie": loaded,
    })

if not demo_invalid:
    canonical_root = datasets.data_dir()
    try:
        loaded = load_from(entry, canonical_root)
    except BAD_CACHE:
        loaded = None
    if loaded is not None:
        emit({
            "kind": "ready",
            "dataset": dataset_value(entry),
            "movieCache": "verified-hit",
            "movie": loaded,
        })

emit({
    "kind": "needs-fetch",
    "dataset": dataset_value(entry),
    "movieCache": "invalid" if demo_invalid else "miss",
    **invalid_detail,
})
`;

const DEMO_FETCH_PYTHON = String.raw`
import json
import sys
from pathlib import Path
import mtrack
from mtrack import datasets

dataset_id, demo_root, max_frames_text, allow_noncommercial_text = sys.argv[1:5]
max_frames = int(max_frames_text)
allow_noncommercial = allow_noncommercial_text == "true"
demo_root_path = Path(demo_root)

def emit(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
    raise SystemExit(0)

def preserve_embedded_calibration(entry, movie):
    calibration = entry.get("calibration") or {}
    if (
        isinstance(calibration, dict)
        and calibration.get("source") == "metadata"
        and calibration.get("pixel_size_um") is not None
        and calibration.get("frame_interval_s") is not None
    ):
        spec = entry.get("movie") or {}
        reread = mtrack.io.load_movie(
            movie.meta.path,
            frame_range=range(max_frames),
            channel=int(spec.get("channel") or 0),
            **({"axes": spec["axes"]} if spec.get("axes") else {}),
        )
        if (
            reread.calib.source != "metadata"
            or float(reread.calib.pixel_size_um) != float(calibration["pixel_size_um"])
            or float(reread.calib.frame_interval_s) != float(calibration["frame_interval_s"])
        ):
            raise datasets.VerificationError(
                f"{entry['id']!r}: embedded calibration did not reproduce the registry."
            )
        return reread
    return movie

cached_before = False
try:
    entry = datasets.get_dataset(dataset_id)
    cached_before = datasets.local_path(dataset_id, demo_root_path).exists()
    artefact = datasets.fetch(
        dataset_id,
        demo_root_path,
        allow_noncommercial=allow_noncommercial,
        quiet=True,
    )
    datasets.verify_file(artefact, entry)
    movie = datasets.load(
        dataset_id,
        demo_root_path,
        fetch_if_missing=False,
        allow_noncommercial=allow_noncommercial,
        frame_range=range(max_frames),
        quiet=True,
    )
    movie = preserve_embedded_calibration(entry, movie)
    if not movie.meta.path:
        raise datasets.DatasetError(
            f"{dataset_id!r} loaded without a source path, so it cannot be tracked safely."
        )
    emit({
        "kind": "ready",
        "movie": {
            "moviePath": str(Path(movie.meta.path).resolve()),
            "dataRoot": str(demo_root_path.resolve()),
            "movieFrames": int(movie.n_frames),
            "calibration": {
                "pixelSizeUm": float(movie.calib.pixel_size_um),
                "frameIntervalS": float(movie.calib.frame_interval_s),
                "source": str(movie.calib.source),
            },
        },
    })
except datasets.VerificationError as exc:
    reason = getattr(exc, "reason", None)
    emit({
        "kind": "invalid",
        "message": str(exc),
        "reason": reason if isinstance(reason, str) else None,
    })
except datasets.DatasetError as exc:
    emit({"kind": "unavailable", "message": str(exc)})
except mtrack.io.MovieAnswer as exc:
    # A file already in the cache whose bytes verify and that cannot be read:
    # the fetch left it as it is, as it leaves a file that fails verification.
    if cached_before:
        emit({"kind": "invalid", "message": str(exc), "reason": "existing"})
    emit({"kind": "error", "message": f"{type(exc).__name__}: {exc}"})
except Exception as exc:
    emit({"kind": "error", "message": f"{type(exc).__name__}: {exc}"})
`;

const DEMO_TRACK_PYTHON = String.raw`
import json
import sys
import mtrack
from mtrack import datasets

dataset_id, data_root, max_frames_text, output_path, bundle_path, allow_noncommercial_text = sys.argv[1:7]
max_frames = int(max_frames_text)
allow_noncommercial = allow_noncommercial_text == "true"
entry = datasets.get_dataset(dataset_id)
datasets.fetch(
    dataset_id,
    data_root,
    allow_noncommercial=allow_noncommercial,
    quiet=True,
)
movie = datasets.load(
    dataset_id,
    data_root,
    fetch_if_missing=False,
    allow_noncommercial=allow_noncommercial,
    frame_range=range(max_frames),
    quiet=True,
)
calibration = entry.get("calibration") or {}
if (
    isinstance(calibration, dict)
    and calibration.get("source") == "metadata"
    and calibration.get("pixel_size_um") is not None
    and calibration.get("frame_interval_s") is not None
):
    spec = entry.get("movie") or {}
    movie = mtrack.io.load_movie(
        movie.meta.path,
        frame_range=range(max_frames),
        channel=int(spec.get("channel") or 0),
        **({"axes": spec["axes"]} if spec.get("axes") else {}),
    )
    if (
        movie.calib.source != "metadata"
        or float(movie.calib.pixel_size_um) != float(calibration["pixel_size_um"])
        or float(movie.calib.frame_interval_s) != float(calibration["frame_interval_s"])
    ):
        raise datasets.VerificationError(
            f"{entry['id']!r}: embedded calibration did not reproduce the registry."
        )
result = mtrack.track(movie, method="${DEMO_DETECTOR}", keep_movie=True)
attribution = entry.get("attribution") or entry.get("provenance")
result.params["demo"] = {
    "dataset_id": entry["id"],
    "name": entry["name"],
    "doi": entry.get("doi"),
    "licence": entry.get("licence"),
    "licence_tier": entry["licence_tier"],
    "attribution": attribution,
    "max_frames": max_frames,
    "analysis_revision": "${DEMO_ANALYSIS_REVISION}",
}
mtrack.io.write_result(result, output_path)
mtrack.viewer.write_bundle(result, bundle_path)
print(json.dumps({
    "movieFrames": int(movie.n_frames),
    "calibration": {
        "pixelSizeUm": float(movie.calib.pixel_size_um),
        "frameIntervalS": float(movie.calib.frame_interval_s),
        "source": str(movie.calib.source),
    },
}, ensure_ascii=True, separators=(",", ":")))
`;

/** The software that writes each microscope format, as a label-image refusal names it. */
const MICROSCOPE_SOFTWARE: Readonly<Record<string, string>> = Object.freeze({
  '.nd2': 'Nikon NIS-Elements',
  '.czi': 'Zeiss ZEN',
  '.lif': 'Leica LAS X',
  '.oib': 'Olympus FluoView',
  '.oif': 'Olympus FluoView',
  '.lsm': 'Zeiss LSM',
});

/**
 * The CSV paths the pipeline will derive from a prefix.
 *
 * Derived the way `io.py` derives them — `Path(prefix).with_name(name + suffix)`
 * — and not by concatenating onto the string as given, because those two disagree
 * in cases a user reaches by accident. `"/out/run/"` and `"/out/run/."` both name
 * `/out/run` to `Path`, so the pipeline writes the *sibling* `/out/run_tracks.csv`
 * while concatenation would have checked `/out/run/_tracks.csv` — a different file,
 * leaving the real destination unguarded.
 *
 * `_segments.csv` is included because dynamics runs by default and writes it
 * whenever segmentation produced anything, which is the ordinary case. Leaving it
 * out left a third unguarded destination.
 */
function csvDestinations(prefix: string): { path: string; label: string }[] {
  const cleaned = normalize(prefix);
  const stem = basename(cleaned);
  if (stem === '' || stem === '/') {
    throw new Error(
      `csv_prefix must end in a filename stem, not a bare directory: received ${JSON.stringify(prefix)}. The pipeline appends _tracks.csv to the last path component, and there is nothing here to append to.`,
    );
  }
  const parent = dirname(cleaned);
  return [
    { path: join(parent, `${stem}_tracks.csv`), label: "csv_prefix's tracks table" },
    { path: join(parent, `${stem}_points.csv`), label: "csv_prefix's points table" },
    { path: join(parent, `${stem}_segments.csv`), label: "csv_prefix's segments table" },
  ];
}

const readOnly = (title: string): ToolAnnotations => ({
  title,
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
});

const csp = {
  connectDomains: [] as string[],
  resourceDomains: [] as string[],
  frameDomains: [] as string[],
  baseUriDomains: [] as string[],
};

/**
 * The viewer binding. `opensExtensions` / `opensMimeTypes` tell the host which
 * artifacts this app can open; `contentParam` and `nameParam` name the arguments
 * the host fills in when the user opens one.
 *
 * The `operon.dev/viewer` key is the host-specific location current Claude
 * Science builds read, mirrored from a connector known to work. It is duplicated
 * under `ui.viewer` so a future host that standardises the location finds it too.
 */
const viewerBinding = {
  opensMimeTypes: [
    'application/json',
    'text/json',
    'image/tiff',
    'video/mp4',
    'video/x-msvideo',
    'video/quicktime',
    'application/octet-stream',
  ],
  opensExtensions: ['.json', ...MOVIE_EXTENSIONS],
  contentParam: 'content',
  nameParam: 'filename',
  promptHint:
    'Open microtubule tracking results (mtrack.result.v1 or mtrack.viewer.v1 JSON) in the mtrack viewer. For a movie file, pass its path. The reply gives the tracking step, and the viewer stays empty until a result document is loaded.',
};

function appMeta(visibility: Array<'model' | 'app'>): Record<string, unknown> {
  return {
    ui: { resourceUri: MTRACK_VIEWER_RESOURCE_URI, visibility },
    'ui/resourceUri': MTRACK_VIEWER_RESOURCE_URI,
  };
}

function viewerLink(): CallToolResult['content'][number] {
  return {
    type: 'resource_link',
    uri: MTRACK_VIEWER_RESOURCE_URI,
    name: 'mtrack tracking viewer',
    description: 'Open the interactive microtubule tracking viewer.',
    mimeType: RESOURCE_MIME_TYPE,
  };
}

/** The replies that are Python's answer, so a batch can say so without reading the answer's words. */
const answerReplies = new WeakSet<CallToolResult>();

function failure(error: unknown): CallToolResult {
  if (error instanceof PythonAnswer) {
    const reply: CallToolResult = { isError: true, content: [{ type: 'text', text: error.message }] };
    answerReplies.add(reply);
    return reply;
  }
  // A refusal relayed from Python names command-line flags; say them as the tool's arguments.
  const message = error instanceof Error && error.message.trim()
    ? toolArguments(error.message)
    : 'The mtrack connector could not complete the request.';
  return { isError: true, content: [{ type: 'text', text: boundedLines(message.split('\n'), 4000, 'Further error details omitted.') }] };
}

function parsePythonJson<T>(
  stdout: string,
  schema: z.ZodType<T>,
  label: string,
): T {
  const line = stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1);
  if (!line) throw new Error(`${label} returned no structured reply.`);
  let parsed: unknown;
  try {
    parsed = JSON.parse(line);
  } catch {
    throw new Error(`${label} returned malformed JSON.`);
  }
  return schema.parse(parsed);
}

function shellWord(value: string): string {
  return `'${value.replace(/'/gu, `'\"'\"'`)}'`;
}

function demoCacheSlug(datasetId: string): string {
  const readable = datasetId.replace(/[^a-zA-Z0-9._-]+/gu, '-').replace(/^-+|-+$/gu, '').slice(0, 80) || 'dataset';
  const digest = createHash('sha256').update(datasetId, 'utf8').digest('hex').slice(0, 12);
  return `${readable}-${digest}`;
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function positiveFinite(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;
}

/**
 * Preserve only the threshold-selection evidence that a reader needs.
 *
 * `document.ts` deliberately drops all of `params`; widening that general
 * projection would expose arbitrary nested analysis configuration. This narrow
 * seam keeps the allowlist small while ensuring the no-plateau finding survives
 * every server path that calls `projectDocument`.
 */
function projectDocument(document: ParsedMtrackDocument): MtrackDocumentSummary {
  const projected = baseProjectDocument(document);
  const params = objectValue(document.result['params']);
  const suggestion = objectValue(params?.['detect_suggestion']);
  const kneeFound = suggestion?.['knee_found'];
  if (typeof kneeFound !== 'boolean') return projected;

  const rawRange = suggestion?.['plausible_range'];
  const lower = Array.isArray(rawRange) && rawRange.length === 2
    ? positiveFinite(rawRange[0])
    : null;
  const upper = Array.isArray(rawRange) && rawRange.length === 2
    ? positiveFinite(rawRange[1])
    : null;
  const plausibleRange: [number, number] | null = (
    lower !== null && upper !== null && lower <= upper
  ) ? [lower, upper] : null;
  const rawSource = suggestion?.['threshold_source'];
  const source = typeof rawSource === 'string' && rawSource.length > 0
    ? rawSource.slice(0, 64)
    : null;
  const rawNote = suggestion?.['note'];
  const thresholdNote = typeof rawNote === 'string' && rawNote.length > 0
    ? rawNote.slice(0, 2000)
    : null;
  const detect = objectValue(params?.['detect']);
  const rawAppliedSource = detect?.['threshold_snr_source'];
  const appliedSource = rawAppliedSource === 'user' || rawAppliedSource === 'suggested' || rawAppliedSource === 'detector_default'
    ? rawAppliedSource
    : null;

  return mtrackDocumentSchema.parse({
    ...projected,
    thresholdProvenance: {
      thresholdSnr: positiveFinite(suggestion?.['threshold_snr']),
      appliedThresholdSnr: positiveFinite(detect?.['threshold_snr']),
      appliedThresholdSource: appliedSource,
      source,
      knee: positiveFinite(suggestion?.['threshold_knee']),
      floor: positiveFinite(suggestion?.['threshold_floor']),
      kneeFound,
      plausibleRange,
      note: thresholdNote,
      overrideParameter: 'threshold_snr',
    },
  });
}

function thresholdNumber(value: number): string {
  return String(Math.round(value * 1000) / 1000);
}

/**
 * A no-knee result must never read like a clean threshold measurement.
 *
 * `kneeFound: false` alone is insufficient: `use_knee=False` intentionally
 * skips the sweep and also records false. The static-background source (or the
 * core's explicit phrase for an older source label) identifies the measured
 * no-plateau path.
 */
function thresholdCaveat(document: MtrackDocumentSummary): string | null {
  const provenance = document.thresholdProvenance;
  if (provenance === undefined || provenance.kneeFound) return null;
  const noPlateau = provenance.source?.startsWith('static_background') === true
    || provenance.note?.includes('NEVER FLATTENS') === true;
  if (!noPlateau) return null;

  const suggested = provenance.thresholdSnr === null ? null : thresholdNumber(provenance.thresholdSnr);
  const applied = provenance.appliedThresholdSnr === null ? null : thresholdNumber(provenance.appliedThresholdSnr);
  const noPlateauSentence = 'Auto-selection found no plateau: the detection-count curve NEVER FLATTENS, so structured background cannot be cleanly separated from signal.';
  const rangeOf = (subject: string): string => (provenance.plausibleRange === null
    ? `${subject} plausible range was not preserved in this result.`
    : `${subject} plausible range is ${thresholdNumber(provenance.plausibleRange[0])}–${thresholdNumber(provenance.plausibleRange[1])}.`);
  const range = rangeOf('Its');
  if (provenance.appliedThresholdSource === 'user' || provenance.appliedThresholdSource === 'detector_default') {
    // The sweep's suggestion was not used, so it is not "the selected threshold".
    const used = provenance.appliedThresholdSource === 'user'
      ? `This run used threshold_snr=${applied ?? 'unrecorded'}, which the person set.`
      : `This run used the detector's default threshold_snr=${applied ?? 'unrecorded'}, not the sweep's suggestion.`;
    return `THRESHOLD CAVEAT: ${used} ${noPlateauSentence} `
      + `The sweep would have suggested threshold_snr=${suggested ?? 'an unrecorded value'}. ${range} `
      + 'Check the detections against the overlay before quoting any count, rate or frequency.';
  }
  if (provenance.appliedThresholdSource === null && applied !== null && suggested !== null && applied !== suggested) {
    // The result does not say who chose the value, but it was not the sweep's
    // suggestion, so the suggestion is not "the selected threshold".
    return `THRESHOLD CAVEAT: This run used threshold_snr=${applied}, not the sweep's suggestion of ${suggested}; `
      + `the result does not record who chose it. ${noPlateauSentence} ${rangeOf("The sweep's")} `
      + 'Check the detections against the overlay before quoting any count, rate or frequency.';
  }
  const selected = suggested === null ? 'The selected threshold' : `The selected threshold_snr=${suggested}`;
  const used = applied === null ? '' : ` This run used threshold_snr=${applied}.`;
  return `THRESHOLD CAVEAT: ${noPlateauSentence} ${selected} is a starting point, not a clean measurement. ${range}${used} Inspect the overlay, then re-run mt_track with threshold_snr=<value> to override it.`;
}

function caveatLines(document: MtrackDocumentSummary): string[] {
  const threshold = thresholdCaveat(document);
  // Every caveat becomes a structured note, which the output contract caps at
  // maxNoteChars; an over-long line would fail the whole reply.
  return [
    ...(dynamicsWithheldByCuration(document) ? [ratesWithheldLine(document)] : []),
    ...analysisScopeLines(document),
    ...(threshold === null ? [] : [threshold]),
    ...baseCaveatLines(document),
  ].slice(0, MTRACK_LIMITS.maxCaveatLines).map(note);
}

/**
 * One clause for a run whose marker mtrack judged from the image, with a
 * trailing newline; empty when the call named the marker. The guess and its
 * statistic come from `params.marker_inference` (mtrack.marker_guess).
 */
function markerGuessLine(params: unknown): string {
  const record = (params as Record<string, unknown> | undefined)?.['marker_inference'];
  if (record === null || typeof record !== 'object') return '';
  const inference = record as Record<string, unknown>;
  const persistence = typeof inference['persistence'] === 'number' ? (inference['persistence'] as number).toFixed(2) : null;
  if (inference['guess'] === 'comet') {
    return `Treated as EB comets: spots move between frames${persistence === null ? '' : ` (persistence ${persistence})`}. A tubulin movie needs a different method.\n`;
  }
  const basis = typeof inference['basis'] === 'string' ? inference['basis'] : 'the image does not say';
  return `Treated as EB comets by default (${basis}); the rate holds only if the label is EB comets.\n`;
}

/**
 * The px/frame track speed an uncalibrated run records
 * (`summary.track_speed_px_per_frame`), with the axes it read as time, and a
 * trailing newline; empty when the run has calibration.
 */
function uncalibratedSpeedLine(result: { summary?: unknown; params?: unknown }): string {
  const speed = (result.summary as Record<string, unknown> | undefined)?.['track_speed_px_per_frame'] as Record<string, unknown> | undefined;
  const axes = (result.params as Record<string, unknown> | undefined)?.['axes_inference'] as Record<string, unknown> | undefined;
  const lines: string[] = [];
  if (speed && typeof speed['median'] === 'number' && Number.isFinite(speed['median'])) {
    lines.push(`Track speed ${(speed['median'] as number).toFixed(2)} px/frame (median net speed, ${typeof speed['n_tracks'] === 'number' ? speed['n_tracks'] : 'unknown'} tracks); µm/min needs the missing calibration. It is a net track speed, not the segment growth rate.`);
  }
  if (axes?.['axis'] === 'T' && typeof axes['basis'] === 'string') {
    lines.push(`Planes read as time: ${axes['basis']}. If they are z slices, these are not speeds over time.`);
  }
  return lines.map(line => `${line}\n`).join('');
}

function summaryText(
  document: MtrackDocumentSummary,
  options: { includeCaveats: boolean; includeTrust?: boolean; short?: boolean; biology?: readonly string[] | undefined },
): string {
  // The trust lines open the text; these caveats follow them, before any count.
  const { biology, ...rest } = options;
  // The table's "Comet disappearance" row and the event-rate trust line give
  // one number under two names; with a value in the row, the row stays.
  const eventRateShownAbove = biologyGivesEventRate(biology);
  const leading = [
    // The biological measurements table (mtrack.biology), when the run wrote one.
    ...(biology === undefined || biology.length === 0 ? [] : [biology.join('\n')]),
    ...(dynamicsWithheldByCuration(document) ? [ratesWithheldLine(document)] : []),
    ...[thresholdCaveat(document)].filter((line): line is string => line !== null),
  ];
  return baseSummaryText(document, { ...rest, leading, eventRateShownAbove });
}

const ORDINALS = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth'];

/** "Channel 1, the second of 2 (channels count from 0).": the index as given, and which channel a person would call it. */
function channelLine(channel: number, nChannels: number): string {
  return `Channel ${channel}, the ${ORDINALS[channel] ?? `${channel + 1}th`} of ${nChannels} (channels count from 0).`;
}

/**
 * The biology rows an mt_track run wrote beside a result, for mt_summarize.
 * The growth and disappearance rows are already in its reply, so they are
 * not said twice.
 */
function otherBiologyRows(rows: readonly string[] | undefined): string[] {
  const measurements = (rows ?? []).filter(row => !/^(Growth rate|Comet disappearance rate): /u.test(row));
  return measurements.length === 0 ? [] : ['', ...measurements.map(row => `- ${row}`)];
}

/**
 * A reply about one result: `head` (what the call did), the result's block,
 * `tail` (what else the caller needs), one Next line, then the files.
 */
function replyWithFiles(
  reply: { readonly lines: readonly string[]; readonly next: string | null },
  head: readonly string[],
  files: readonly (string | null | undefined)[],
  options: { readonly tail?: readonly string[]; readonly next?: string | null } = {},
): string {
  const next = options.next === undefined ? reply.next : options.next;
  const paths = files.filter((path): path is string => typeof path === 'string' && path !== '');
  return [
    ...head, ...reply.lines, ...(options.tail ?? []),
    ...(next ? [`Next: ${next}`] : []),
    ...(paths.length === 0 ? [] : ['', 'Files', ...paths]),
  ].join('\n');
}

/**
 * The table of biological measurements that `mtrack track --biology-json` wrote,
 * as printable lines, or undefined. Only files this run created are read.
 */
function biologyTableLines(path: string | undefined): string[] | undefined {
  if (path === undefined || !existsSync(path)) return undefined;
  try {
    if (statSync(path).size > 8_000_000) return undefined;
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as { schema?: unknown; table_text?: unknown };
    if (parsed.schema !== 'mtrack.biology.v1' || typeof parsed.table_text !== 'string') return undefined;
    return parsed.table_text.split('\n').slice(0, 24)
      .map(line => line.replace(/[\u0000-\u001f\u007f]/gu, ' ').slice(0, 400));
  } catch {
    return undefined;
  }
}

/** A nanosecond-resolution identity/freshness stamp for a regular file. */
type FileStamp = {
  dev: bigint;
  ino: bigint;
  size: bigint;
  mtimeNs: bigint;
  ctimeNs: bigint;
  /** An .oif movie's plane files (movieCompanionStamp); empty for any other file. */
  companions: string;
};

function fileStamp(path: string): FileStamp | null {
  try {
    // Do not follow a leaf symlink. BigIntStats is required because the ordinary
    // millisecond fields lose the precision needed to see a same-size rewrite.
    const stat = lstatSync(path, { bigint: true });
    if (!stat.isFile()) return null;
    return {
      dev: stat.dev,
      ino: stat.ino,
      size: stat.size,
      mtimeNs: stat.mtimeNs,
      ctimeNs: stat.ctimeNs,
      companions: movieCompanionStamp(path),
    };
  } catch {
    return null;
  }
}

function sameFileStamp(left: FileStamp, right: FileStamp): boolean {
  return left.dev === right.dev
    && left.ino === right.ino
    && left.size === right.size
    && left.mtimeNs === right.mtimeNs
    && left.ctimeNs === right.ctimeNs
    && left.companions === right.companions;
}

function fileChangedSince(before: FileStamp | null, path: string): boolean {
  const after = fileStamp(path);
  return before === null || after === null || !sameFileStamp(before, after);
}

type WriteVerdict = 'written' | 'absent' | 'unchanged';

function verifyWrite(before: FileStamp | null, path: string): WriteVerdict {
  const after = fileStamp(path);
  if (after === null) return 'absent';
  if (before === null) return 'written';
  return sameFileStamp(before, after) ? 'unchanged' : 'written';
}

/**
 * Do two paths name one file? Device and inode answer definitively, where string
 * comparison cannot: a symbolic link, a hard link, a case-insensitive volume and
 * two Unicode spellings of one name all present as two different strings.
 * Requires both to exist, which is why callers create them first.
 */
function sameFile(a: string, b: string): boolean {
  if (a === b) return true;
  try {
    const left = statSync(a);
    const right = statSync(b);
    return left.dev === right.dev && left.ino === right.ino;
  } catch {
    return false;
  }
}

/**
 * A reply note is capped at 600 characters and a path can be 4096 characters. Elide the
 * path while keeping its filename intact. `note()` bounds the final text.
 */
function shortPath(path: string, budget = 150): string {
  if (path.length <= budget) return path;
  const name = basename(path);
  if (name.length >= budget - 4) return `…${name.slice(-(budget - 1))}`;
  const room = budget - name.length - 2;
  return `${dirname(path).slice(0, room)}…/${name}`;
}

/** At most `maximum` code points; a cut ends in "…", so the reader sees it. */
function clipCodePoints(text: string, maximum: number): string {
  const points = [...text];
  return points.length <= maximum ? text : `${points.slice(0, maximum - 1).join('')}…`;
}

function note(text: string): string {
  return text.length <= MTRACK_LIMITS.maxNoteChars ? text : `${text.slice(0, MTRACK_LIMITS.maxNoteChars - 1)}…`;
}

/**
 * Does a document describe the movie that was asked for?
 *
 * Only a provable mismatch complains. The pipeline records the path it was
 * handed, and a different spelling reaching the same file is ordinary rather than
 * suspicious, so device and inode decide. When the recorded path cannot be
 * examined at all this returns nothing: unable to verify is not the same as
 * verified wrong, and reporting it as a mismatch would refuse good runs.
 */
function provenanceComplaint(
  recorded: string | null,
  moviePath: string,
  recordedSha256: string | null = null,
): string | null {
  // Textual equality first, so a movie that vanished mid-run cannot make its own
  // result look foreign.
  if (recorded === moviePath) return null;
  if (recorded === null) {
    // New writers deliberately redact workstation paths from shared artifacts.
    // A content digest is the portable source identity. During a fresh run the
    // file stamp above also proves the requested movie did not change while
    // Python computed this digest. A record with neither path nor digest names
    // no source and remains fail-closed.
    if (recordedSha256 !== null) return null;
    return 'The result records neither a source movie path nor a source SHA-256, so nothing ties these numbers to a movie.';
  }
  if (sameFile(recorded, moviePath)) return null;
  return `The result says it was produced from ${shortPath(recorded, 100)}, but this call asked for ${shortPath(moviePath, 100)}, and they are not the same file. These numbers measure that file, not the requested movie. Something else wrote to this output path, or two runs are writing to the same one.`;
}

/**
 * Is this document substantial enough to report?
 *
 * Pinning the schema string proves a file is the right *kind* of document, not
 * that it holds anything. `{"schema": "mtrack.result.v1"}` satisfies the pin, and
 * the projection then fills every count and source field with null and derives a
 * `pass` QC verdict from an empty flag list — a confident-looking summary of
 * nothing. `result_to_dict` always writes these three keys, so requiring them
 * cannot refuse a real result, including one that found nothing.
 */
function substanceComplaint(document: ParsedMtrackDocument): string | null {
  const { result } = document;
  for (const key of ['source', 'summary'] as const) {
    const value = result[key];
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
      return `The document at ${shortPath(document.path, 90)} declares the right schema but has no "${key}" object, so there is nothing in it to report. A result the pipeline wrote always has one; treat this as a failed run, not an empty one.`;
    }
  }
  return null;
}

/**
 * What a failed run left behind.
 *
 * The pipeline writes the result, then the CSVs, then the viewer bundle, so a
 * failure late in that sequence leaves a complete result on disk. Reporting only
 * the exit status would throw away work the user already waited for and send them
 * to re-run a movie that had finished tracking — on a long stack that is an hour.
 *
 * Both failure branches need this, and a timeout needs it most: encoding a
 * multi-megabyte bundle is exactly the slow tail a wall-clock limit lands in.
 */
/** A failed run's own message: the last exception line of a Python traceback, else its last line. */
function errorLine(stderr: string): string {
  const lines = stderr.split('\n').map(line => line.replace(/[\u0000-\u001f\u007f]/gu, ' ').trim()).filter(Boolean);
  const raised = lines.filter(line => /^[A-Za-z_][\w.]*(?:Error|Exception): /u.test(line)).at(-1);
  const text = toolArguments((raised ?? lines.at(-1) ?? 'it printed no message').slice(0, 400));
  return /[.!?]$/u.test(text) ? text : `${text}.`;
}

/**
 * A refusal the command line made on purpose: exit 2 with "error: <sentence>"
 * on stderr. Python words every axis, plane and channel refusal for any
 * caller, so that sentence alone is the reply. Null for any other failure.
 */
function pythonRefusal(outcome: { exitCode: number | null; stderr: string }): string | null {
  if (outcome.exitCode !== 2) return null;
  const sentence = outcome.stderr.split('\n').map(line => line.trim()).filter(line => line.startsWith('error: ')).at(-1);
  return sentence === undefined ? null : toolArguments(sentence.slice('error: '.length));
}

/**
 * mt_track's reply when its run timed out or failed, in the success reply's
 * order: the trust lines of any result it saved, what happened, what to do,
 * and the saved file. The stderr tail stays in structuredContent.
 */
function failedTrackText(salvage: { document?: MtrackDocumentSummary; note: string } | null, outputPath: string, lines: readonly string[]): string {
  return boundedLines([
    ...(salvage?.document ? trustLines(salvage.document) : []),
    ...lines,
    ...(salvage?.document ? ['', 'Files', outputPath] : []),
  ], 4000, 'Further lines omitted; the saved result holds the analysis.');
}

function salvageFailedRun(
  outputBefore: FileStamp | null,
  outputPath: string,
  moviePath: string,
): { document?: MtrackDocumentSummary; note: string } | null {
  if (verifyWrite(outputBefore, outputPath) !== 'written') return null;
  let parsed;
  try {
    parsed = readMtrackDocument(outputPath, 'output_path', MTRACK_RESULT_SCHEMA);
  } catch {
    return {
      note: note(
        `A file exists at ${shortPath(outputPath)} but it is not a readable mtrack result, which is consistent with the run dying partway through writing it. Nothing from it is being reported.`,
      ),
    };
  }
  const origin = documentProvenance(parsed);
  const complaint = substanceComplaint(parsed)
    ?? provenanceComplaint(origin.moviePath, moviePath, origin.movieSha256);
  if (complaint !== null) return { note: note(complaint) };
  return {
    document: projectDocument(parsed),
    note: note(
      `The run failed, but it had already written a valid result to ${shortPath(outputPath)}, and its summary is included above. Tracking itself finished; what failed came after it. Do not re-run before reading the stderr tail.`,
    ),
  };
}

/** A movie file is validated for existence, never decoded. */
function describeMovie(rawPath: string): { path: string; bytes: number; extension: string } {
  const { path, bytes } = resolveExistingFile(rawPath, 'movie_path');
  return { path, bytes, extension: extname(path).toLowerCase() };
}

/**
 * The checks every Python-written HTML page passes before it is returned as an
 * offline artifact: a CSP meta element carrying the named directives, no
 * external resource URL, and no base element. `default-src 'none'` already
 * covers object and frame sources, so a page may omit those two explicitly.
 */
function assertOfflineHtml(html: string, what: string, directives: readonly string[]): void {
  for (const directive of directives) {
    if (!html.includes(directive)) {
      throw new Error(`The ${what} HTML CSP is missing ${directive}; it is not safe to return as an offline artifact.`);
    }
  }
  if (!html.includes('http-equiv="Content-Security-Policy"')
      && !html.includes("http-equiv='Content-Security-Policy'")) {
    throw new Error(`The ${what} HTML has no Content-Security-Policy meta element.`);
  }
  if (/<(?:script|img|iframe|source|video|audio)\b[^>]*\bsrc\s*=\s*["']https?:/iu.test(html)
      || /<link\b[^>]*\bhref\s*=\s*["']https?:/iu.test(html)
      || /url\(\s*["']?https?:/iu.test(html)
      || /@import\s+(?:url\()?["']?https?:/iu.test(html)) {
    throw new Error(`The ${what} HTML contains an external resource URL.`);
  }
  if (/<base\b/iu.test(html)) {
    throw new Error(`The ${what} HTML contains a base element.`);
  }
}

/**
 * Read the cell-context workbench `python -m mtrack.regions` wrote, and prove
 * it carries the record this run wrote: both the report identity and the
 * tracking result identity must appear in the embedded data.
 */
function readRegionsHtml(path: string, reportId: string, sourceResultId: string): string {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || !stat.isFile()) {
    throw new Error('The regions command did not write a regular HTML workbench.');
  }
  if (stat.size <= 0) throw new Error('The regions command wrote an empty HTML workbench.');
  if (stat.size > MTRACK_LIMITS.maxArtifactBytes) {
    throw new Error(
      `The cell-context HTML is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxArtifactBytes)} artifact limit.`,
    );
  }
  let html: string;
  try {
    html = new TextDecoder('utf-8', { fatal: true }).decode(readFileSync(path));
  } catch {
    throw new Error('The regions command wrote HTML that is not valid UTF-8.');
  }
  assertOfflineHtml(html, 'cell-context', [
    "default-src 'none'",
    "connect-src 'none'",
    "font-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ]);
  for (const [field, value] of [['report_id', reportId], ['source_result_id', sourceResultId]] as const) {
    if (!html.includes(`"${field}":"${value}"`)) {
      throw new Error(`The cell-context HTML does not embed the ${field} ${value} that this run wrote.`);
    }
  }
  return html;
}

/**
 * Reply lines for mtrack's automatic kymograph streak measurements: the
 * number first, then that nobody has reviewed it and how to. Returns null for
 * a record written before automatic measurement existed.
 */
export function kymographAutoLines(
  auto: KymographAutoMeasurements | undefined,
  nKymographs: number,
): { lead: string; review: string; noStreak: string | null } | null {
  if (auto === undefined) return null;
  const pooled = auto.pooled;
  // Per minute to one decimal, per frame to three significant figures (mtrack.cli._rate_text).
  const one = (value: number | null): string => kymographReply.rateText(value, pooled.unit);
  // A difference keeps its sign unless it prints as zero (mtrack.cli._signed_rate).
  const signed = (value: number): string => {
    const text = one(Math.abs(value));
    return text === '0.0' || text === '0' ? text : `${value > 0 ? '+' : '-'}${text}`;
  };
  const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;
  const kymos = plural(nKymographs, 'kymograph');
  let lead: string;
  if (pooled.n_segments === 0) {
    const reasons = auto.rois.map(row => row.reason).filter((r): r is string => typeof r === 'string' && r !== '');
    lead = `${kymos}, no streak found${reasons.length > 0 ? `: ${reasons[0]}` : ''}.`;
  } else {
    // The same two sentences as mtrack.cli._kymograph_auto_lead. The pooled
    // median covers every streak and the cross-check only the tracked comets,
    // so the comparison reads both of its sides from the same pairs.
    // Below five streaks no median (kymographReply.MIN_STREAKS_FOR_RATE): the
    // speeds, slowest first, as Python counts them, then that they are too few.
    const counted = new Set(auto.rois.filter(row => row.n_segments > 0).map(row => row.roi_id));
    const rates = (auto.segments ?? [])
      .filter(seg => seg.quality.passes && seg.status !== 'rejected' && counted.has(seg.roi_id))
      .map(seg => seg.rate.value).sort((left, right) => left - right).map(value => one(value));
    const speeds = rates.length !== pooled.n_segments ? null
      : rates.length > 3 ? (rates[0] === rates.at(-1) ? rates[0]! : `${rates[0]}–${rates.at(-1)}`)
      : rates.length === 1 ? rates[0]! : `${rates.slice(0, -1).join(', ')} and ${rates.at(-1)}`;
    lead = pooled.n_segments < kymographReply.MIN_STREAKS_FOR_RATE
      ? `${kymos}, ${plural(pooled.n_segments, 'streak')} measured${speeds === null ? '' : `, ${speeds} ${pooled.unit}`}.`
        + ' Too few for a rate.'
      : `${kymos}, ${plural(pooled.n_segments, 'streak')} measured, median ${one(pooled.median)} ${pooled.unit}`
        + ` (IQR ${one(pooled.q1)}–${one(pooled.q3)}).`;
    const cross = pooled.cross_check;
    const trackPaths = auto.rois.filter(row => row.cross_check !== null).length;
    const kymoSide = one(cross.median_kymograph);
    const trackSide = one(cross.median_tracker);
    const difference = signed(cross.median_difference ?? 0);
    // Fewer than three pairs print no difference (mtrack.cli and the page agree).
    if (cross.n_pairs >= 3) {
      lead += ` On the ${cross.n_pairs} comets measured both ways, kymograph and tracking`
        + ` differ by a median of ${difference} ${pooled.unit} (medians ${kymoSide} against ${trackSide}).`;
    } else if (trackPaths > 0) {
      lead += ' Too few comets measured both ways to compare.';
    }
  }
  const review = 'mtrack measured these automatically; nobody has reviewed them yet. '
    + 'In the attached page, accept, reject or redraw any streak, export the review, '
    + 'and apply it with mt_apply_kymograph_review.';
  const empty = auto.rois.filter(row => row.status === 'no_streak');
  const noStreak = empty.length === 0 || pooled.n_segments === 0
    ? null
    : `No streak on ${plural(empty.length, 'path')}: `
      + empty.slice(0, 3).map(row => `ROI ${row.roi_id} (${row.reason ?? 'no streak found'})`).join('; ')
      + (empty.length > 3 ? `; ${empty.length - 3} more` : '') + '.';
  return { lead, review, noStreak };
}

function readKymographHtml(
  path: string,
  kymographId: string,
): { html: string; bytes: number; sha256: string } {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || !stat.isFile()) {
    throw new Error('The kymograph command did not write a regular HTML artifact.');
  }
  if (stat.size <= 0) throw new Error('The kymograph command wrote an empty HTML artifact.');
  if (stat.size > MTRACK_LIMITS.maxArtifactBytes) {
    throw new Error(
      `The kymograph HTML is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxArtifactBytes)} artifact limit. `
      + 'Use fewer/shorter ROIs or fewer frames.',
    );
  }
  const bytes = readFileSync(path);
  let html: string;
  try {
    html = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    throw new Error('The kymograph command wrote HTML that is not valid UTF-8.');
  }
  assertOfflineHtml(html, 'kymograph', [
    "default-src 'none'",
    "connect-src 'none'",
    "font-src 'none'",
    "object-src 'none'",
    "frame-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ]);
  assertKymographArtifactCarriesRecord(html, kymographId);
  return {
    html,
    bytes: bytes.byteLength,
    sha256: createHash('sha256').update(bytes).digest('hex'),
  };
}

/**
 * Refuse a caller-chosen input over the connector's per-input limit before any
 * read or spawn. Python's own JSON ceiling is 256 MiB; the connector documents
 * and applies `MTRACK_MAX_INPUT_BYTES` (64 MiB by default) to every input.
 */
function assertWithinInputLimit(file: { path: string; bytes: number }, label: string): void {
  if (file.bytes > MTRACK_LIMITS.maxInputBytes) {
    const over = describeOverLimit(file.bytes, MTRACK_LIMITS.maxInputBytes);
    throw new Error(
      `${label} is ${over.size}, over the ${over.limit} input limit: `
      + `${file.path}. Check that it names the intended file; if it does, raise MTRACK_MAX_INPUT_BYTES in the `
      + 'connector\'s environment (at most 512 MiB).',
    );
  }
}

/**
 * Size and SHA-256 of a file Python just wrote, hashed without holding the
 * event loop (`sha256OfFile` in `file-hash.ts`).
 */
async function fileReceipt(
  path: string,
  label: string,
  limits: { signal?: AbortSignal; deadline?: number },
): Promise<{ path: string; bytes: number; sha256: string }> {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || !stat.isFile()) {
    throw new Error(`${label} is not a regular file.`);
  }
  if (stat.size <= 0) throw new Error(`${label} is empty.`);
  if (stat.size > MTRACK_LIMITS.maxInputBytes) {
    throw new Error(
      `${label} is ${describeBytes(stat.size)}, over the `
      + `${describeBytes(MTRACK_LIMITS.maxInputBytes)} receipt limit.`,
    );
  }
  const { sha256, bytes } = await sha256OfFile(path, { label, ...limits, maxBytes: MTRACK_LIMITS.maxInputBytes });
  return { path, bytes, sha256 };
}

function pythonCellFor(moviePath: string, outputPath: string, series?: Series): string {
  return [
    'import mtrack',
    `res = mtrack.track(${JSON.stringify(moviePath)},`,
    // Python reads a number as the index and text as the name, as the tool input does.
    ...(series === undefined ? [] : [`                   series=${JSON.stringify(series)},`]),
    '                   # omit these two if the movie metadata carries them; a guess',
    '                   # rescales every micron silently, an absence is flagged',
    '                   pixel_size_um=None, frame_interval_s=None,',
    '                   # set axes when stack metadata is wrong; z selects its Z reduction',
    '                   z="max", axes=None,',
    '                   method="dog",         # default; "steerable" when tip position matters',
    '                   keep_movie=True)      # keeps the frames for the viewer bundle',
    `mtrack.io.write_result(res, ${JSON.stringify(outputPath)})`,
    `mtrack.viewer.write_bundle(res, ${JSON.stringify(suggestedBundlePath(outputPath))})`,
  ].join('\n');
}

function suggestedOutputPath(moviePath: string): string {
  const withoutExtension = moviePath.replace(/\.[^./]+$/u, '');
  return `${withoutExtension || moviePath}.mtrack.json`;
}

function suggestedBundlePath(outputPath: string): string {
  return outputPath.replace(/\.json$/u, '.viewer.json');
}

/**
 * Reserve each canonical output destination from its write guard until the reply is
 * built. A concurrent call that names a reserved destination is refused immediately. All
 * servers in the process share these reservations.
 */
type CallDestinations = { readonly tool: string; readonly held: Set<string> };

const HELD_DESTINATIONS = new Map<string, CallDestinations>();

/** Case-insensitive volumes are the default on macOS and Windows; holding too much only refuses a parallel call. */
function destinationKey(canonical: string): string {
  const normalised = canonical.normalize('NFC');
  return process.platform === 'darwin' || process.platform === 'win32'
    ? normalised.toLowerCase()
    : normalised;
}

function holdDestination(
  call: CallDestinations | undefined,
  canonical: string,
  label: string,
): void {
  if (call === undefined) return;
  const key = destinationKey(canonical);
  if (call.held.has(key)) return;
  const holder = HELD_DESTINATIONS.get(key);
  if (holder !== undefined) {
    throw new Error(
      `${label} (${canonical}) is busy: another ${holder.tool} call is writing right now; wait for its reply or choose another path.`,
    );
  }
  HELD_DESTINATIONS.set(key, call);
  call.held.add(key);
}

function releaseDestinations(call: CallDestinations): void {
  for (const key of call.held) {
    if (HELD_DESTINATIONS.get(key) === call) HELD_DESTINATIONS.delete(key);
  }
  call.held.clear();
}

/** A write the app's sandbox or a read-only disk refused, as Node and Python word it. */
const READ_ONLY_REFUSAL = /\bEPERM\b|\bEROFS\b|Operation not permitted|Read-only file system/iu;

/**
 * Every tool registered from here on adds `take()`'s line, when there is one,
 * to its reply's text: above the list of files when the words fit, else below it.
 * A refused output_path also gets the way out: leave it out and use `managed()`.
 */
function announceResults(server: McpServer, take: () => string | undefined, managed: () => string): void {
  const register = server.registerTool.bind(server) as (name: string, config: Record<string, unknown>, callback: (...args: unknown[]) => unknown) => unknown;
  const replacement = (name: string, config: Record<string, unknown>, callback: (...args: unknown[]) => unknown): unknown =>
    register(name, config, async (...args: unknown[]): Promise<CallToolResult> => {
      const result = await callback(...args) as CallToolResult;
      // Python's answer stays as Python wrote it; the line waits for the next reply.
      if (answerReplies.has(result)) return result;
      const output = (args[0] as { output_path?: unknown } | undefined)?.output_path;
      const first = result.content?.find(part => part.type === 'text');
      if (result.isError === true && typeof output === 'string' && first?.type === 'text'
        && READ_ONLY_REFUSAL.test(first.text) && first.text.includes(dirname(output.trim()))) {
        const way = `This folder is read-only to the app; leave output_path out and mtrack saves to ${managed()}.`;
        return { ...result, content: (result.content ?? []).map(part => (part === first ? { ...first, text: `${first.text}\n${way}` } : part)) };
      }
      const line = take();
      if (line === undefined) return result;
      const content = result.content ?? [];
      const at = content.findIndex(part => part.type === 'text');
      if (at < 0) return { ...result, content: [...content, { type: 'text', text: line }] };
      return { ...result, content: content.map((part, index) => (index === at && part.type === 'text' ? { ...part, text: withResultsLine(part.text, line) } : part)) };
    });
  server.registerTool = replacement as unknown as McpServer['registerTool'];
}

/** Marks a call one tool makes to another inside its own job (mt_track_many); longCall runs it directly. */
const INTERNAL_CALL = Symbol('mtrack.internal-call');

export function createMtrackServer(options: MtrackServerOptions): McpServer {
  const server = new McpServer({ name: 'mtrack-claude-science', version: options.version }, { instructions: SERVER_INSTRUCTIONS });
  checkReplies(server);
  // The first reply after managed results leave an unwritable repository says where they are, once.
  let resultsFallback: AnalysisRootChoice | undefined;
  let resultsLineSaid = false;
  announceResults(server, () => {
    const line = resultsFallback === undefined ? undefined : resultsFolderLine(resultsFallback);
    resultsFallback = undefined;
    return line;
  }, () => {
    const path = chooseAnalysisRoot(options.root, process.env, options.writeProbe).path;
    try { return realpathSync(path); } catch { return path; }
  });
  const bundles = new BundleRegistry();
  // Owner configuration is captured once; tool arguments cannot extend it.
  const configuredRoots = process.env['MTRACK_OUTPUT_ROOTS'];
  const outputRoots = configuredRoots === undefined ? undefined : configuredRoots.split(delimiter).map(value => {
    const path = value.trim();
    if (!path || !isAbsolute(path) || path.includes('\0')) {
      throw new Error('MTRACK_OUTPUT_ROOTS must contain absolute folders separated by the platform path separator. Set existing output folders before starting the connector.');
    }
    try {
      const canonical = realpathSync(path);
      if (!statSync(canonical).isDirectory()) throw new Error('not a folder');
      return canonical;
    } catch {
      throw new Error(`MTRACK_OUTPUT_ROOTS folder cannot be resolved: ${path}. Create the folder and start the connector again.`);
    }
  });

  function insideOutputRoots(path: string): boolean {
    return outputRoots === undefined || outputRoots.some(root => {
      const child = relative(root, path);
      return child === '' || (!isAbsolute(child) && child !== '..' && !child.startsWith(`..${sep}`));
    });
  }

  function assertOutputRoot(path: string, label: string): void {
    if (insideOutputRoots(path)) return;
    throw new Error(`${label} is outside the folders this connector may write to (${outputRoots!.join(', ')}): ${path}. `
      + (/^[a-z_]+$/u.test(label) ? `Choose a path inside one of them, or omit ${label} to use a managed folder.` : 'Choose a path inside one of them.'));
  }

  function createOutputTemporaryDirectory(prefix: string): string {
    return createTemporaryDirectory(prefix, outputRoots?.[0]);
  }

  function checkOutputDirectory(path: string, label: string): void {
    if (outputRoots === undefined) return;
    let ancestor = path;
    const missing: string[] = [];
    while (!existsSync(ancestor)) {
      const parent = dirname(ancestor);
      if (parent === ancestor) throw new Error(`${label} cannot be resolved. Choose an existing output folder.`);
      missing.unshift(basename(ancestor));
      ancestor = parent;
    }
    assertOutputRoot(join(realpathSync(ancestor), ...missing), label);
  }

  /** The managed results folder; the first time it is the fallback, the next reply says where (announceResults). */
  function analysisRoot(): AnalysisRootChoice {
    const choice = chooseAnalysisRoot(options.root, process.env, options.writeProbe);
    if (choice.refused !== undefined && !resultsLineSaid) {
      resultsFallback = choice;
      resultsLineSaid = true;
    }
    checkOutputDirectory(choice.path, 'managed output folder');
    return choice;
  }

  function createOutputRunDirectory(kind: RunKind): string {
    return createRunDirectory(analysisRoot(), kind);
  }

  let cachedHtml: string | null = null;
  let cachedBuildId: string | null = null;

  const emit = (event: MtrackTraceEvent): void => {
    try {
      options.trace?.(event);
    } catch {
      // Diagnostics must never affect the protocol.
    }
  };

  // Which destinations the running call holds; see HELD_DESTINATIONS.
  const callDestinations = new AsyncLocalStorage<CallDestinations>();
  const timed = (tool: string, run: () => Promise<CallToolResult>): Promise<CallToolResult> => {
    const startedAt = Date.now();
    emit({ event: 'tool.start', tool });
    const call: CallDestinations = { tool, held: new Set<string>() };
    return callDestinations.run(call, run).finally(() => releaseDestinations(call)).then(
      value => {
        emit({
          event: 'tool.finish',
          tool,
          status: value.isError === true ? 'error' : 'ok',
          durationMs: Date.now() - startedAt,
        });
        return value;
      },
      (error: unknown) => {
        emit({
          event: 'tool.finish',
          tool,
          status: 'error',
          durationMs: Date.now() - startedAt,
          errorName: error instanceof Error ? error.name : 'Error',
        });
        throw error;
      },
    );
  };

  const timedWithProgress = async (tool: string, extra: RequestHandlerExtra<ServerRequest, ServerNotification>, run: () => Promise<CallToolResult>): Promise<CallToolResult> => {
    const token = extra._meta?.progressToken;
    let progress = 0;
    const send = () => {
      if (token === undefined || extra.signal.aborted) return;
      void extra.sendNotification({ method: 'notifications/progress', params: {
        progressToken: token, progress: progress++, message: `${tool}: working; elapsed ${Math.round((Date.now() - started) / 1000)} s`,
      } }).catch(() => { /* A disconnected observer must not interrupt analysis. */ });
    };
    const started = Date.now();
    send();
    const timer = setInterval(send, 10_000);
    try { return await timed(tool, run); }
    finally { clearInterval(timer); }
  };

  // ------------------------------------------------ calls past the host limit

  /**
   * Claude Science stops every tool call at 60 s and progress does not extend
   * it (batch.ts), so a long tool runs as a job the same call can collect. A
   * call that finishes inside batchWaitMs() replies exactly as before. One that
   * does not replies with one line, and the same call sent again attaches to
   * the job. Jobs are keyed by tool and arguments, so one output is never
   * computed twice at once, and a job whose input file changed is stopped
   * rather than answered from. mt_track_many's own calls already run inside
   * its job and bypass this.
   *
   * To put another handler behind it, rename its `extra` and wrap the body:
   *   async (args, hostExtra) => longCall('mt_x', args, hostExtra, [args.movie_path],
   *     extra => timedWithProgress('mt_x', extra, async () => { ...unchanged... })),
   * The body then sees the job's extra: the job's own signal, and progress that
   * goes to whichever call is waiting.
   */
  type ToolExtra = RequestHandlerExtra<ServerRequest, ServerNotification>;
  const callJobs = new CallJobs<CallToolResult, ToolExtra>();
  /** Absolute paths a reply names (results, bundles, tables): a reply kept for later is checked against them. */
  const replyFiles = (value: unknown, found: string[] = [], depth = 0): string[] => {
    if (found.length >= 256 || depth > 8) return found;
    if (typeof value === 'string') {
      if (isAbsolute(value) && value.length <= MTRACK_LIMITS.maxPathChars) found.push(value);
    } else if (Array.isArray(value)) {
      for (const entry of value) replyFiles(entry, found, depth + 1);
    } else if (value !== null && typeof value === 'object') {
      for (const entry of Object.values(value)) replyFiles(entry, found, depth + 1);
    }
    return found;
  };
  const longCall = async (
    tool: string,
    args: Record<string, unknown>,
    hostExtra: ToolExtra,
    inputs: readonly (string | undefined)[],
    run: (extra: ToolExtra) => Promise<CallToolResult>,
    /** This call's own wait, when the tool sets one (mt_track_planes); else batchWaitMs(). */
    waitFor?: number,
  ): Promise<CallToolResult> => {
    if ((hostExtra as { [INTERNAL_CALL]?: true })[INTERNAL_CALL] === true) return run(hostExtra);
    let waitMs: number;
    try { waitMs = waitFor ?? batchWaitMs(); } catch (error) { return failure(error); }
    const paths = inputs.filter((path): path is string => path !== undefined).map(path => path.trim());
    const outcome = await callJobs.run({
      key: callKey(tool, args, paths),
      label: paths.length === 0 ? tool
        : `${tool} on ${basename(paths[0]!)}${paths.length > 1 ? ` and ${paths.length - 1} more file${paths.length === 2 ? '' : 's'}` : ''}`,
      inputs: paths,
      outputs: reply => replyFiles(reply.structuredContent),
      final: reply => reply.isError === true,
      waitMs,
      signal: hostExtra.signal,
      waiter: hostExtra,
      start: (signal, currentWaiter) => run({
        ...hostExtra,
        signal,
        // A placeholder token, so the body reports progress; each report is
        // re-addressed to the waiting call's own token, or dropped.
        _meta: { progressToken: 'job' },
        sendNotification: async notification => {
          const waiter = currentWaiter();
          if (waiter === undefined || waiter.signal.aborted) return;
          if (notification.method !== 'notifications/progress') return waiter.sendNotification(notification);
          const token = waiter._meta?.progressToken;
          if (token === undefined) return;
          return waiter.sendNotification({ ...notification, params: { ...notification.params, progressToken: token } });
        },
        sendRequest: (async (...request: Parameters<ToolExtra['sendRequest']>) => {
          const waiter = currentWaiter();
          if (waiter === undefined) throw new Error(`No call is waiting on ${tool}; it cannot ask the host anything.`);
          return waiter.sendRequest(...request);
        }) as ToolExtra['sendRequest'],
      }),
    });
    if (outcome.done) return outcome.value;
    const label = escapeReplyControls(outcome.label);
    const restartedBecause = outcome.restartedBecause === null ? null : escapeReplyControls(outcome.restartedBecause);
    // Not an error: each long tool's output schema takes this shape (orStillRunning); the line says what to do next.
    return {
      structuredContent: {
        stillRunning: {
          label,
          seconds: Math.max(1, Math.round(outcome.elapsedMs / 1000)),
          restartedBecause,
          stopping: outcome.stopping,
        },
      },
      content: [{ type: 'text', text: stillRunningLine({ ...outcome, label, restartedBecause }) }],
    };
  };

  // The field dictionary for custom analysis, as a resource and as a tool:
  // an assistant that is given tools only cannot read a resource.
  const READING_RESULT_FILES = 'Reading the result files\n'
    + 'result.json is the scientific record: source (calibration), params (settings), qc.trust (each quantity’s status and next_step), summary (aggregates), tracks (points and fitted segments). PREFIX_columns.txt gives every column\'s unit and meaning. Each PREFIX CSV opens with three # lines: read it with skiprows=3 (pandas) or skip=3 (R).\n'
    + 'The viewer file (viewer.json, or a name ending .viewer.json) adds the movie frames for mt_export_viewer. PREFIX_tracks.csv, one track per row: displacement_um and path_length_um µm. straightness: displacement over path length, 0 to 1. direction_rad: net direction in radians, 0 right, pi/2 down. mean_path_speed_um_min and path_speed_sd_um_min are path speed and its SD, not growth rate.\n'
    + 'PREFIX_segments.csv has fitted growth, pause, shrink and backward intervals (backward: a comet moving back, often two comets joined, not shrinkage); speed_um_min in µm/min; counts_for_growth_rate is True for rows the growth rate counts. distance_from_body_um: µm from the cell body to the segment\'s middle (mid_y_um, mid_x_um). Both CSVs keep raw audit rows: exclude track_review_status=rejected, and growth_rate_status=withheld or not_measured from growth rates. Missing review status means unreviewed.\n'
    + 'PREFIX_points.csv columns, in order: track_id, frame (0-based), t_s, y_px and x_px (y the row), y_um and x_um, gap, intensity (counts above background), snr, then score from supplied spots. gap=True marks an interpolated point, not an observation. A censored segment ends at an observation boundary, not a catastrophe. Blank physical values mean unavailable, never zero. Aggregate per movie and biological replicate, not per segment.\n'
    + 'planes.csv (mt_track_planes): rank is the order to read, 1 the plane the answer names; survey_rank is the quick survey’s order.';
  server.registerResource('reading-result-files', 'mtrack://reading-result-files', {
    title: 'Reading the result files', mimeType: 'text/plain',
    description: 'Data dictionary for custom analysis: columns, units, exclusions, gaps and censoring (docs/CONTRACT.md).',
  }, async () => ({ contents: [{ uri: 'mtrack://reading-result-files', mimeType: 'text/plain', text: READING_RESULT_FILES }] }));
  server.registerTool('mt_columns', {
    title: 'What the result files hold',
    description: 'Use when you need what a field or column of the result files and CSV exports means, to compute something the tools do not: returns the data dictionary (units, exclusions, gaps, censoring) in one call. Read-only.',
    inputSchema: z.object({}).strict(),
    outputSchema: z.object({ schema: z.literal('mtrack.mcp.columns.v1'), uri: z.literal('mtrack://reading-result-files') }).strict(),
    annotations: readOnly('What the result files hold'),
    _meta: appMeta(['model']),
  }, async () => timed('mt_columns', async () => ({
    structuredContent: { schema: 'mtrack.mcp.columns.v1', uri: 'mtrack://reading-result-files' },
    content: [{ type: 'text', text: READING_RESULT_FILES }],
  })));

  const viewerHtml = async (): Promise<{ html: string; buildId: string }> => {
    if (cachedHtml !== null && cachedBuildId !== null) return { html: cachedHtml, buildId: cachedBuildId };
    const html = await options.readViewerHtml();
    cachedHtml = html;
    cachedBuildId = createHash('sha256').update(html, 'utf8').digest('hex');
    return { html, buildId: cachedBuildId };
  };

  const handleFor = (document: ParsedMtrackDocument): MtrackBundleHandle => {
    const retained = bundles.store(toViewerBundle(document), document.path);
    return {
      id: retained.id,
      bytes: retained.bytes.byteLength,
      sha256: retained.sha256,
      chunkBytes: retained.chunkBytes,
      nChunks: retained.nChunks,
      hasMovie: document.movie !== null,
      movieFrames: movieFrameCount(document),
    };
  };

  const noImageryViewerNote = 'This document carries no imagery, so the viewer shows tracks, plots, and tables over an empty image layer. To add frames, reload the original movie with the same channel, Z/axes, and preprocessing used for this result, then call mtrack.viewer.write_bundle(res, path, movie=movie). Calling write_bundle without movie imagery would create another empty-layer bundle.';

  const viewerDeliveryNotes = (handle: MtrackBundleHandle): string[] => {
    const notes = [
      'This requested the viewer app; it does not confirm a visible frame. If no viewer panel appeared, or the host said a viewer was unavailable and showed text instead, call mt_export_viewer with the same path — it returns the same viewer as one self-contained HTML artifact and does not need the app to mount.',
      `The viewer bundle stays in the connector (${describeBytes(handle.bytes)}, ${handle.nChunks} chunk${handle.nChunks === 1 ? '' : 's'}); the app fetches it with mt_viewer_chunk. It is deliberately not part of this result.`,
    ];
    if (!handle.hasMovie) {
      notes.push(noImageryViewerNote);
    }
    return notes;
  };

  const deliveryNotes = (document: MtrackDocumentSummary, handle: MtrackBundleHandle): string[] => {
    return [...viewerDeliveryNotes(handle), ...caveatLines(document)]
      .slice(0, MTRACK_LIMITS.maxNotes);
  };

  // ---------------------------------------------------------------- mt_view

  /** Whether the client said at initialize that it shows MCP Apps pages. */
  const clientShowsApps = (): boolean => {
    const ui = server.server.getClientCapabilities()?.extensions?.[MCP_APPS_EXTENSION] as { mimeTypes?: unknown } | undefined;
    return Array.isArray(ui?.mimeTypes) && ui.mimeTypes.includes(RESOURCE_MIME_TYPE);
  };


  const viewInput = z.object({
    result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the result file or viewer file a tracking run wrote.'),
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to the source movie, recorded for provenance only.'),
  }).strict();

  registerAppTool(
    server,
    'mt_view',
    {
      title: 'Show microtubule tracking in the viewer',
      description:
        `Use only when the person asks for the docked panel by name; for "open the viewer" or "show me the tracks", call mt_export_viewer. Opens the tracking viewer on a result or, better, its viewer file; it cannot confirm a panel appeared, and a host without panels gets the page file. For a result with no file path, use mt_open_movie.`,
      inputSchema: viewInput,
      outputSchema: mtrackViewResultSchema,
      annotations: readOnly('View microtubule tracking'),
      _meta: {
        ...appMeta(['model', 'app']),
        'operon.dev/viewer': viewerBinding,
        'ui/viewer': viewerBinding,
      },
    },
    async (args): Promise<CallToolResult> => timed('mt_view', async () => {
      try {
        // A client that did not say at initialize that it shows MCP Apps never
        // mounts the panel (Claude Science), so the page is written as
        // mt_export_viewer writes it and the reply names its file.
        if (!clientShowsApps()) {
          const document = readMtrackDocument(args.result_path, 'result_path');
          const page = await writeViewerPage(document, {});
          const structuredContent = mtrackViewResultSchema.parse({
            schema: MTRACK_VIEW_SCHEMA,
            delivery: 'file',
            visibleMountConfirmed: false,
            runtimeBuildId: page.buildId,
            document: projectDocument(document),
            outputPath: page.path,
            bytes: page.bytes,
            notes: [],
          });
          return { structuredContent, content: [{ type: 'text', text: page.text }] };
        }
        const { buildId } = await viewerHtml();
        const document = readMtrackDocument(args.result_path, 'result_path');
        const projected = projectDocument(document);
        const handle = handleFor(document);
        const notes = deliveryNotes(projected, handle);
        const textNotes = viewerDeliveryNotes(handle).filter(note => !note.includes('mt_viewer_chunk'));

        let moviePath: string | undefined;
        if (args.movie_path !== undefined) {
          const movie = describeMovie(args.movie_path);
          moviePath = movie.path;
          notes.unshift(
            `movie_path recorded for provenance (${describeBytes(movie.bytes)}). The connector does not decode movies; imagery reaches the viewer only through a mtrack.viewer.v1 bundle written by mtrack.viewer.write_bundle.`,
          );
          textNotes.unshift(notes[0]!);
        }

        const structuredContent = mtrackViewResultSchema.parse({
          schema: MTRACK_VIEW_SCHEMA,
          delivery: 'live-app-request',
          visibleMountConfirmed: false,
          runtimeBuildId: buildId,
          document: projected,
          bundle: handle,
          ...(moviePath ? { moviePath } : {}),
          notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
        });

        return {
          structuredContent,
          content: [
            {
              type: 'text',
              // The delivery notes stay in structuredContent.notes; the text says what the person sees.
              text: replyWithFiles(
                resultReply(projected, { growthCounts: growthCounts(document.result), trustRevision: trustRevision(document.result), growthOnly: true }),
                // Line 1 names the movie the person tracked; the bundle file is listed under Files.
                [`Requested the viewer for ${projected.source.filename ?? basename(projected.path)} (${handle.hasMovie ? `${handle.movieFrames ?? 'all'} movie frames` : 'no movie frames'}).`],
                [document.path],
                {
                  tail: handle.hasMovie ? [] : ['The file holds no movie frames, so the viewer shows the tracks over a blank image; track the movie again with viewer_bundle_path to include them.'],
                  next: 'If no viewer panel appeared, call mt_export_viewer with the same path: it returns the same viewer as one HTML page.',
                },
              ),
            },
            viewerLink(),
          ],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ------------------------------------------------------- mt_export_viewer

  function pairedViewerFile(document: ParsedMtrackDocument): ParsedMtrackDocument | undefined {
    const path = document.path;
    if (path === undefined) return;
    const isResult = document.schema === MTRACK_RESULT_SCHEMA;
    const originalId = objectValue(objectValue(document.result.qc)?.viewer_adaptation)?.source_result_id;
    const remembered = marksResults.get(typeof originalId === 'string' ? originalId : document.computedResultId)?.path;
    const candidates = isResult
      ? [path.replace(/\.result\.json$/u, '.viewer.json'), suggestedBundlePath(path), join(dirname(path), 'viewer.json')]
      : [remembered, path.replace(/\.viewer\.json$/u, '.result.json'), path.replace(/\.viewer\.json$/u, '.json'), join(dirname(path), 'result.json')];
    const schema = isResult ? MTRACK_BUNDLE_SCHEMA : MTRACK_RESULT_SCHEMA;
    for (const candidate of new Set(candidates)) {
      if (candidate === path) continue;
      const checked = automaticMovie(path, candidate);
      if (!checked) continue;
      try {
        const paired = readMtrackDocument(checked, isResult ? 'viewer file' : 'result file', schema);
        if (isResult && paired.movie === null) continue;
        const result = isResult ? document : paired;
        const viewer = isResult ? paired : document;
        if (resultViewerPairing(result, viewer).kind !== 'mismatch') return paired;
      } catch { /* A neighbouring file is only a candidate. */ }
    }
  }

  const viewerMarksReader = [
    'import json, sys',
    'from mtrack.viewer import load_viewer_marks',
    'try:',
    '    print(json.dumps(load_viewer_marks(sys.argv[1], *json.load(sys.stdin)), ensure_ascii=True, allow_nan=False))',
    'except (ValueError, OSError) as exc:',
    '    print(f"error: {exc}", file=sys.stderr)',
    '    sys.exit(2)',
  ].join('\n');

  /**
   * One sentence for a bundle Python re-encoded to fit the reply limit
   * (params.viewer.fitted_to_bytes), saying what the page shows; null otherwise.
   */
  const viewerFitSentence = (document: ParsedMtrackDocument): string | null => {
    const record = (value: unknown): Record<string, unknown> | null => (
      typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null
    );
    const viewer = record(record(document.result['params'])?.['viewer']);
    const movie = document.movie;
    if (viewer === null || movie === null || typeof viewer['fitted_to_bytes'] !== 'number') return null;
    const size = `${String(movie['tile_w_px'])}×${String(movie['tile_h_px'])} px (the movie is ${String(movie['source_w_px'])}×${String(movie['source_h_px'])})`;
    const stride = viewer['frame_stride'];
    if (typeof stride === 'number' && stride > 1) {
      const nth = stride === 2 ? '2nd' : stride === 3 ? '3rd' : `${String(stride)}th`;
      return `To fit the reply limit, the page shows every ${nth} frame (${String(viewer['n_encoded_frames'])} of ${String(viewer['n_source_frames'])}) at ${size}; the tracks and the table come from every frame at full size.`;
    }
    const steps = Array.isArray(viewer['degradation']) ? viewer['degradation'] : [];
    const lowered = typeof viewer['quality'] === 'number' && steps.some(step => typeof step === 'string' && step.startsWith('quality='));
    const quality = lowered ? `, JPEG quality ${String(viewer['quality'])}` : '';
    return `To fit the reply limit, the page shows the movie at ${size}${quality}; the tracks and the table come from the full-size movie.`;
  };

  /**
   * What to send again when a movie-bearing page written before bundles were
   * fitted is over the limit. A bundle Python already fitted, or tried to,
   * carries fitted_to_bytes and keeps the default advice.
   */
  const viewerTooLargeAdvice = (document: ParsedMtrackDocument): string | undefined => {
    const movie = document.movie;
    if (movie === null || viewerFitSentence(document) !== null) return undefined;
    const sheets = Array.isArray(movie['sheets']) ? movie['sheets'] : [];
    const sheetChars = sheets.reduce((total: number, sheet) => total + (typeof sheet === 'string' ? sheet.length : 0), 0);
    if (Buffer.byteLength(JSON.stringify(document.raw), 'utf8') - sheetChars > viewerBundleMaxBytes()) {
      return 'The tracking data alone is over the limit, so no smaller movie fits: run mt_track again with omit_detections: true; the measured numbers do not change.';
    }
    return 'Send the call that wrote this bundle (mt_track, or mt_apply_curation with viewer_bundle_path) again, with overwrite: true if you named the output paths: '
      + 'it now shrinks the page\'s movie to fit when it can, and the measured numbers do not change.';
  };

  /**
   * The viewer page written to a file, and the reply that names it. Only the
   * fit sentence changes what anyone does next, so only it is said, in the
   * reply. The page shows the caveats itself (its QC flags, and "No movie
   * imagery" over a blank stage); the reply states the frame count; the
   * marks and request paths are page data outside the tracking result.
   */
  const writeViewerPage = async (
    document: ParsedMtrackDocument,
    page: { outputPath?: string | undefined; title?: string | undefined; filename?: string | undefined;
      marks?: z.infer<typeof marksDocument> | undefined; resultPath?: string | undefined },
  ): Promise<{ path: string; bytes: number; schema: string; buildId: string; text: string }> => {
    const template = await options.readArtifactTemplate();
    const projected = projectDocument(document);
    const hasMovie = document.movie !== null;
    const frames = movieFrameCount(document);
    const fitSentence = viewerFitSentence(document);
    const tooLargeAdvice = viewerTooLargeAdvice(document);
    const bundle = toViewerBundle(document);
    const resultPath = page.resultPath ?? (document.schema === MTRACK_RESULT_SCHEMA
      ? document.path : pairedViewerFile(document)?.path);
    const { moviePath, movieSha256 } = documentProvenance(document);
    if (resultPath !== undefined) {
      marksResults.set(document.computedResultId, { path: resultPath, movieHash: movieSha256 });
    }
    const remembered = movieSha256 === null ? undefined : sourceMoviePaths.get(movieSha256);
    // A source path explicitly tracked in this connector can travel in the
    // local page's copy request. File-declared paths stay within lookup scope.
    const sourcePath = remembered && resultPath !== undefined
      ? remembered : automaticMovie(resultPath ?? document.path, moviePath)
        ?? siblingMovie(resultPath ?? document.path, projected.source.filename);
    bundle.mark_context = { result_path: resultPath, movie_path: sourcePath || undefined,
      viewer_path: hasMovie ? document.path : undefined };
    if (page.marks !== undefined) bundle.marks = page.marks;
    const artifact = renderViewerArtifact({
      template,
      bundle,
      document: projected,
      hasMovie,
      movieFrames: frames,
      ...(page.title ? { title: page.title } : {}),
      ...(page.filename ? { filename: page.filename } : {}),
      ...(tooLargeAdvice !== undefined ? { tooLargeAdvice } : {}),
    });
    // The page goes to a file and the reply names it: attached, the control
    // neuron's page made a 12.6 MB reply.
    const pagePath = page.outputPath ?? assertWritableHtmlPath(
      join(createOutputRunDirectory('viewer'), artifact.summary.filename), 'the viewer page', false,
    );
    replaceSaveAtomically(pagePath, artifact.html);
    const text = replyWithFiles(
      resultReply(projected, { growthCounts: growthCounts(document.result), trustRevision: trustRevision(document.result), growthOnly: true }),
      [`Viewer page saved: ${basename(pagePath)} (${describeBytes(artifact.summary.bytes)}, ${hasMovie ? `${frames ?? 'all'} movie frames inside`
        : 'no movie frames'}).`],
      [pagePath],
      {
        tail: [
          ...(fitSentence === null ? [] : [fitSentence]),
          ...(hasMovie ? [] : ['Tracks appear over a blank image. A viewer file can include the movie.']),
        ],
        next: null,
      },
    );
    return { path: pagePath, bytes: artifact.summary.bytes, schema: artifact.summary.schema, buildId: artifact.summary.runtimeBuildId, text };
  };

  server.registerTool(
    'mt_export_viewer',
    {
      title: 'Export the tracking viewer as one self-contained HTML file',
      description:
        'Use for "show me the tracks" or "open the viewer": save an offline page. Use the viewer file for movie frames. With marks_path, the page opens with those marks.',
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute viewer or result file path.'),
        marks_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute marks file path from mt_marks.'),
        title: z.string().min(1).max(200).optional()
          .describe('Page title.'),
        html_output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute unused .html path. Omit for a managed folder.'),
        output_filename: z.string().min(1).max(160).optional()
          .describe('Filename in the managed folder.'),
      }).strict(),
      outputSchema: mtrackArtifactDeliveryResultSchema,
      annotations: { ...readOnly('Export the tracking viewer as HTML'), readOnlyHint: false, idempotentHint: false },
    },
    async (args, extra): Promise<CallToolResult> => timed('mt_export_viewer', async () => {
      try {
        const input = readMtrackDocument(args.result_path, 'result_path');
        const marksFile = args.marks_path === undefined ? undefined : resolveExistingFile(args.marks_path, 'marks_path').path;
        const paired = marksFile === undefined ? undefined : pairedViewerFile(input);
        const result = input.schema === MTRACK_RESULT_SCHEMA ? input : paired;
        const document = input.schema === MTRACK_RESULT_SCHEMA && paired?.movie ? paired : input;
        const outputPath = args.html_output_path === undefined ? undefined : assertWritableHtmlPath(args.html_output_path, 'html_output_path', false, 'Use a new html_output_path; existing pages are preserved.');
        if (outputPath !== undefined) assertDistinctDestinations([{ path: outputPath, label: 'html_output_path' }], [
          { path: input.path!, label: 'result_path' },
          ...(paired?.path === undefined ? [] : [{ path: paired.path, label: 'paired viewer or result' }]),
          ...(marksFile === undefined ? [] : [{ path: marksFile, label: 'marks_path' }]),
        ]);
        let marks: z.infer<typeof marksDocument> | undefined;
        if (marksFile !== undefined) {
          const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
          const resultIds = [...new Set([document.computedResultId, result?.computedResultId ?? document.computedResultId])];
          const load = objectValue(objectValue(document.result.params)?.load);
          const adaptation = objectValue(objectValue(document.result.qc)?.viewer_adaptation);
          const outcome = await runPython(interpreter.path, buildPythonCodeArgv(viewerMarksReader, [marksFile]), {
            cwd: options.root, env: childEnvironment(options.root), signal: extra.signal,
            timeoutMs: MTRACK_LIMITS.maxTrackTimeoutMs,
            stdin: JSON.stringify([document.result.source, resultIds, {
              source_n_frames: load?.source_n_frames, source_frame_indices: load?.source_frame_indices,
              frame_range: load?.frame_range,
            }, adaptation?.n_source_frames]),
          });
          if (outcome.exitCode !== 0) throw new Error(markRefusal(outcome) ?? 'mtrack could not read the marks file.');
          if (outcome.stdoutBytes > MTRACK_LIMITS.maxChildStreamBytes) throw new Error('The marks file is too large for the viewer.');
          marks = parsePythonJson(outcome.stdout, marksDocument, 'The marks parser');
        }
        const page = await writeViewerPage(document, { outputPath, title: args.title, filename: args.output_filename,
          marks, resultPath: result?.path });
        const structuredContent = mtrackArtifactDeliveryResultSchema.parse({ schema: page.schema, delivery: 'file', outputPath: page.path, bytes: page.bytes });
        return { structuredContent, content: [{ type: 'text', text: page.text }] };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ----------------------------------------------------------- mt_summarize

  server.registerTool(
    'mt_summarize',
    {
      title: 'Summarize a tracking result as text',
      description:
        `Use for "what are the numbers": a tracking result's numbers and trust status as text, with no imagery. A rate holds when its line says usable, or usable with caveats under its caveat. Each cell is one measurement. Tracks within a cell are not independent. Column meanings: mt_columns. Read-only.`,
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the result file or viewer file a tracking run wrote.'),
      }).strict(),
      outputSchema: mtrackSummaryResultSchema,
      annotations: readOnly('Summarize microtubule tracking'),
    },
    async (args): Promise<CallToolResult> => timed('mt_summarize', async () => {
      try {
        const document = readMtrackDocument(args.result_path, 'result_path');
        const projected = projectDocument(document);
        const structuredContent = mtrackSummaryResultSchema.parse({
          schema: MTRACK_SUMMARY_SCHEMA,
          document: projected,
          notes: caveatLines(projected).slice(0, 16),
        });
        const reply = resultReply(projected, { growthCounts: growthCounts(document.result), trustRevision: trustRevision(document.result) });
        const measurements = otherBiologyRows(biologyRowsBeside(document.path, projected.source));
        return {
          structuredContent,
          content: [{
            type: 'text',
            text: replyWithFiles(reply, [], [document.path], {
              next: null,
              tail: [...(reply.next === null ? [] : [`Next: ${reply.next}`]), ...measurements],
            }),
          }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ------------------------------------------------------ mt_dataset_catalog

  server.registerTool(
    'mt_dataset_catalog',
    {
      title: 'Search the packaged microtubule dataset registry',
      description:
        `Use for "is there public data I can test on": searches the datasets packaged with mtrack by text, tag, licence or status, one line each. Set query to a dataset id for its uses, limits, DOI and licence terms. It downloads nothing. For runnable demos, use mt_demo_menu.`,
      inputSchema: datasetCatalogInputSchema,
      outputSchema: mtrackDatasetCatalogResultSchema,
      annotations: readOnly('Search the mtrack dataset registry'),
      _meta: appMeta(['model']),
    },
    async (args): Promise<CallToolResult> => timed('mt_dataset_catalog', async () => {
      try {
        const structuredContent = loadDatasetCatalog(options.root, args);
        return {
          structuredContent,
          content: [{ type: 'text', text: datasetCatalogText(structuredContent) }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ----------------------------------------------------------- mt_demo_menu

  const demoMenuInput = z.object({}).strict();

  server.registerTool(
    'mt_demo_menu',
    {
      title: 'List the selected real-data microtubule demos',
      description:
        `Use when a new person asks "what can I try": lists mt_synth first (a simulated movie with a known answer, scored in seconds, no download), then four real movies for mt_demo with each one's calibration, licence and the reason its growth rate is withheld. Read-only; fetches nothing.`,
      inputSchema: demoMenuInput,
      outputSchema: mtrackDemoMenuResultSchema,
      annotations: {
        title: 'List the mtrack demo menu',
        readOnlyHint: true,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (): Promise<CallToolResult> => timed('mt_demo_menu', async () => {
      const structuredContent = mtrackDemoMenuResultSchema.parse({
        schema: MTRACK_DEMO_MENU_SCHEMA,
        startWith: DEMO_START_WITH,
        defaultDatasetId: DEFAULT_DEMO_DATASET,
        datasets: DEMO_PROFILES.map(profile => ({
          id: profile.id,
          name: profile.name,
          licenceTier: profile.licenceTier,
          frameIntervalS: profile.frameIntervalS,
          pixelSizeUm: profile.pixelSizeUm,
          capability: profile.capability,
          arguments: {
            dataset_id: profile.id,
            allow_noncommercial: profile.licenceTier === 'noncommercial',
          },
        })),
      });
      return {
        structuredContent,
        content: [{ type: 'text', text: demoMenuText() }],
      };
    }),
  );

  // ---------------------------------------------------------------- mt_demo

  const demoInput = z.object({
    dataset_id: z.enum(DEMO_DATASET_IDS).default(DEFAULT_DEMO_DATASET)
      .describe('Which demo movie; mt_demo_menu lists what each can and cannot support. For a first run with a known answer, use mt_synth instead.'),
    max_frames: z.number().int().min(1).max(600).default(60)
      .describe('Track at most the first N frames. Defaults to 60; result caches are separate for each value.'),
    timeout_ms: z.number().int().min(10_000).max(3_600_000).optional()
      .describe('Time limit in milliseconds for download and tracking together.'),
    allow_noncommercial: z.boolean().default(false)
      .describe('Allow the non-commercial SSBD demo movie, for local use only; it must not be redistributed. Default false.'),
  }).strict();

  type DemoDataset = z.infer<typeof demoDatasetSchema>;
  type DemoMovie = z.infer<typeof demoLoadedMovieSchema>;

  type VerifiedDemoPair = {
    readonly resultDocument: ParsedMtrackDocument;
    readonly bundleDocument: ParsedMtrackDocument;
    readonly projected: MtrackDocumentSummary;
  };

  /**
   * What a result/bundle pair on disk turned out to be.
   *
   * `documentFailure` separates "this cache is stale, half-written, or attached
   * to different bytes" — which tracking again fixes — from "this document does
   * not validate", which tracking again reproduces. `demoRetryIsFutile` reads
   * that field, and nothing else can tell the two apart from the text.
   */
  type DemoCacheOutcome = {
    pair?: VerifiedDemoPair;
    complaint?: string;
    documentFailure?: boolean;
    state: 'verified-hit' | 'computed' | 'invalid';
  };

  function demoCacheComplaint(
    resultPath: string,
    bundlePath: string,
    movie: DemoMovie,
    dataset: DemoDataset,
    maxFrames: number,
  ): DemoCacheOutcome {
    const resultPresent = existsSync(resultPath);
    const bundlePresent = existsSync(bundlePath);
    if (!resultPresent && !bundlePresent) return { state: 'computed' };
    if (!resultPresent || !bundlePresent) {
      return {
        state: 'invalid',
        complaint: resultPresent
          ? 'The cached result has no matching viewer bundle.'
          : 'The cached viewer bundle has no matching scientific result.',
      };
    }

    // Only the reading and projection of the two documents count as a document
    // failure. Everything after them compares a *valid* document against the
    // verified movie, the registry and the requested parameters, and those
    // disagreements are exactly the ones a fresh run resolves.
    let resultDocument: ParsedMtrackDocument;
    let bundleDocument: ParsedMtrackDocument;
    let projected: MtrackDocumentSummary;
    try {
      resultDocument = readMtrackDocument(resultPath, 'cached demo result', MTRACK_RESULT_SCHEMA);
      bundleDocument = readMtrackDocument(bundlePath, 'cached demo viewer bundle', MTRACK_BUNDLE_SCHEMA);
      projected = projectDocument(resultDocument);
    } catch (error) {
      return {
        state: 'invalid',
        documentFailure: true,
        complaint: error instanceof Error ? error.message : 'The cached demo pair could not be validated.',
      };
    }

    try {
      const resultSubstance = substanceComplaint(resultDocument);
      const bundleSubstance = substanceComplaint(bundleDocument);
      if (resultSubstance !== null || bundleSubstance !== null) {
        return { state: 'invalid', complaint: resultSubstance ?? bundleSubstance ?? 'The cache is empty.' };
      }

      const resultOrigin = documentProvenance(resultDocument);
      const bundleOrigin = documentProvenance(bundleDocument);
      const pathComplaint = provenanceComplaint(
        resultOrigin.moviePath,
        movie.moviePath,
        resultOrigin.movieSha256,
      ) ?? provenanceComplaint(
        bundleOrigin.moviePath,
        movie.moviePath,
        bundleOrigin.movieSha256,
      );
      if (pathComplaint !== null) return { state: 'invalid', complaint: pathComplaint };
      if (
        dataset.sha256 !== null
        && (
          (resultOrigin.movieSha256 !== null && resultOrigin.movieSha256 !== dataset.sha256)
          || (bundleOrigin.movieSha256 !== null && bundleOrigin.movieSha256 !== dataset.sha256)
        )
      ) {
        return {
          state: 'invalid',
          complaint: 'The cached result records a different movie SHA-256 than the verified registry entry.',
        };
      }
      if (
        resultOrigin.movieSha256 !== null
        && bundleOrigin.movieSha256 !== null
        && resultOrigin.movieSha256 !== bundleOrigin.movieSha256
      ) {
        return { state: 'invalid', complaint: 'The cached result and viewer bundle name different movie bytes.' };
      }

      const verifyDemoParams = (document: ParsedMtrackDocument, label: string): string | null => {
        const params = objectValue(document.result['params']);
        const demo = objectValue(params?.['demo']);
        if (demo === null) return `${label} has no params.demo provenance block.`;
        if (demo['dataset_id'] !== dataset.id) return `${label} belongs to dataset ${String(demo['dataset_id'])}, not ${dataset.id}.`;
        if (demo['name'] !== dataset.name) return `${label} records a stale dataset name.`;
        if (demo['doi'] !== dataset.doi) return `${label} records a stale DOI.`;
        if (demo['licence'] !== dataset.licence) return `${label} records a stale licence.`;
        if (demo['licence_tier'] !== dataset.licenceTier) return `${label} records a stale licence tier.`;
        if (demo['max_frames'] !== maxFrames) return `${label} was computed with max_frames=${String(demo['max_frames'])}.`;
        if (demo['analysis_revision'] !== DEMO_ANALYSIS_REVISION) return `${label} was computed by an older demo analysis revision.`;
        const contract = objectValue(params?.['measurement_contract']);
        if (contract !== null && contract['detector_method'] !== DEMO_DETECTOR) {
          return `${label} was computed with the ${String(contract['detector_method'])} detector, not the demo's ${DEMO_DETECTOR}.`;
        }
        return null;
      };
      const paramsComplaint = verifyDemoParams(resultDocument, 'The cached result')
        ?? verifyDemoParams(bundleDocument, 'The cached viewer bundle');
      if (paramsComplaint !== null) return { state: 'invalid', complaint: paramsComplaint };

      if (resultViewerPairing(resultDocument, bundleDocument).kind === 'mismatch') {
        return {
          state: 'invalid',
          complaint: 'The cached result and viewer bundle contain different scientific result identities.',
        };
      }
      if (projected.source.nFrames !== movie.movieFrames) {
        return {
          state: 'invalid',
          complaint: `The cached result contains ${projected.source.nFrames} frames, but the verified dataset selection contains ${movie.movieFrames}.`,
        };
      }
      if (movieFrameCount(bundleDocument) !== movie.movieFrames || bundleDocument.movie === null) {
        return {
          state: 'invalid',
          complaint: 'The cached viewer bundle does not contain exactly the verified movie frames.',
        };
      }
      // The result contract rounds physical calibration to six decimals, while
      // the viewer bundle preserves the loader's full float. Compare at that
      // declared precision rather than requiring an impossible bitwise match.
      const recordedSource = objectValue(resultDocument.result['source']);
      const calibrationMatches = (recorded: number | null, expected: number): boolean => (
        recorded !== null && Math.abs(recorded - expected) <= 0.5e-6
      );
      if (
        !calibrationMatches(
          recordedSource === null ? null : positiveFinite(recordedSource['pixel_size_um']),
          movie.calibration.pixelSizeUm,
        )
        || !calibrationMatches(
          recordedSource === null ? null : positiveFinite(recordedSource['frame_interval_s']),
          movie.calibration.frameIntervalS,
        )
        || recordedSource?.['calibration_source'] !== movie.calibration.source
      ) {
        return {
          state: 'invalid',
          complaint: 'The cached result calibration does not match mtrack.datasets.load for these verified movie bytes.',
        };
      }
      return {
        state: 'verified-hit',
        pair: { resultDocument, bundleDocument, projected },
      };
    } catch (error) {
      return {
        state: 'invalid',
        complaint: error instanceof Error ? error.message : 'The cached demo pair could not be verified.',
      };
    }
  }

  /**
   * The command a person runs outside the app to fetch a demo movie. It writes
   * into `dataCache`, the folder `mt_demo` reads first: a bare fetch writes to
   * mtrack's default data folder, which `mt_demo` skips while its own cache
   * holds a file that fails verification. A fetch leaves such a file as it is,
   * so `replace` adds `--force`, which swaps it for a verified download.
   * Without `dataCache` the command writes to mtrack's default data folder.
   */
  function demoFetchCommand(
    interpreter: string,
    datasetId: string,
    allowNoncommercial: boolean,
    dataCache: string | undefined,
    replace: boolean,
  ): string {
    const sourceRoots = pythonSourceRoots(process.env, options.root).roots;
    const words = [
      'cd',
      shellWord(options.root),
      '&&',
      ...(dataCache === undefined ? [] : [`MTRACK_DATA_DIR=${shellWord(dataCache)}`]),
      shellWord(interpreter),
      ...buildPythonModuleArgv('mtrack.datasets', ['fetch', datasetId], sourceRoots)
        .map(shellWord),
    ];
    if (allowNoncommercial) words.push('--allow-noncommercial');
    if (replace) words.push('--force');
    return words.join(' ');
  }

  function publicDemoCalibration(profile: DemoProfile, movie: DemoMovie): {
    pixelSizeUm: number | null;
    frameIntervalS: number;
    source: string;
  } {
    return {
      pixelSizeUm: profile.pixelSizeUm,
      frameIntervalS: movie.calibration.frameIntervalS,
      source: profile.calibrationSource,
    };
  }

  function assertDemoCalibration(profile: DemoProfile, movie: DemoMovie): void {
    if (Math.abs(movie.calibration.frameIntervalS - profile.frameIntervalS) > 1e-12) {
      throw new Error(
        `The curated ${profile.id} profile records ${profile.frameIntervalS} s/frame, but the dataset layer loaded ${movie.calibration.frameIntervalS}. Refusing to present stale capability labels.`,
      );
    }
    if (
      profile.pixelSizeUm !== null
      && Math.abs(movie.calibration.pixelSizeUm - profile.pixelSizeUm) > 1e-12
    ) {
      throw new Error(
        `The curated ${profile.id} profile records ${profile.pixelSizeUm} um/px, but the dataset layer loaded ${movie.calibration.pixelSizeUm}. Refusing to present stale capability labels.`,
      );
    }
  }

  function honestDemoDocument(
    profile: DemoProfile,
    document: MtrackDocumentSummary,
  ): MtrackDocumentSummary {
    if (profile.pixelSizeUm !== null) return document;
    const summary = Object.fromEntries(
      Object.entries(document.summary).filter(([key]) => !key.includes('_um') && !key.includes('per_um')),
    );
    return {
      ...document,
      source: {
        ...document.source,
        pixelSizeUm: null,
        frameIntervalS: profile.frameIntervalS,
        calibrationSource: 'assumed',
        pixelSizeCalibrationSource: 'assumed',
        frameIntervalCalibrationSource: 'user',
      },
      summary,
      qc: { ...document.qc, linkingDistanceUm: null },
    };
  }

  function demoReportedSpeed(
    profile: DemoProfile,
    movie: DemoMovie,
    sourceDocument: ParsedMtrackDocument,
  ): {
    metric: 'median tracked path speed';
    value: number | null;
    unit: 'um/min' | 'px/min';
    note: string;
  } {
    // The path speed rests on the same tracks as the growth rate, so it is not
    // reported beside a withheld one; the command line does the same.
    const trust = projectTrust(sourceDocument.result['qc']);
    if (trust !== null && trust.growth_rate.status === 'withheld') {
      return {
        metric: 'median tracked path speed',
        value: null,
        unit: profile.pixelSizeUm === null ? 'px/min' : 'um/min',
        note: 'Not reported: this run withholds its growth rate (qc.trust.growth_rate says why), and the path speed rests on the same tracks.',
      };
    }
    const sourceSummary = objectValue(sourceDocument.result['summary']);
    const sourceQc = objectValue(sourceDocument.result['qc']);
    const pathSpeedReport = objectValue(sourceQc?.['path_speed_report']);
    const candidate = pathSpeedReport
      ? pathSpeedReport['reportable_median_um_min']
      : sourceSummary?.['median_path_speed_um_min'] ?? sourceSummary?.['median_speed_um_min'];
    const raw = typeof candidate === 'number' && Number.isFinite(candidate)
      ? candidate
      : undefined;
    const qualifiedNote = pathSpeedReport
      ? 'This is QC-qualified using ' + String(pathSpeedReport['n_tracks_eligible']) +
        ' of ' + String(pathSpeedReport['n_tracks_considered']) + ' tracks; raw values remain auditable.'
      : '';
    if (profile.pixelSizeUm === null) {
      return {
        metric: 'median tracked path speed',
        value: raw === undefined ? null : raw / movie.calibration.pixelSizeUm,
        unit: 'px/min',
        note: raw === undefined
          ? 'No analysed track was long enough to yield a median speed; any later speed finding must remain in pixel units because pixel size is unknown.'
          : 'Converted back to px/min from the analysis core’s explicit spatial placeholder. The verified 2 s/frame interval is real; no micrometre conversion is claimed. ' + qualifiedNote,
      };
    }
    return {
      metric: 'median tracked path speed',
      value: raw ?? null,
      unit: 'um/min',
      note: profile.capability.quantitativeGrowthRatesTrustworthy
        ? 'Reported with verified spatial and temporal calibration; still exploratory because this movie has no ground truth. ' + qualifiedNote
        : 'Calibration supports the unit conversion. The capability statement records the sampling and validation limits; this movie has no independent human ground truth. ' + qualifiedNote,
    };
  }

  function capabilityText(profile: DemoProfile): string {
    return [
      `PRIMARY INTERPRETATION: ${profile.capability.primarySummary}`,
      `Can support: ${profile.capability.canSupport.join(' ')}`,
      `Cannot support: ${profile.capability.cannotSupport.join(' ')}`,
    ].join('\n');
  }

  function demoStatusText(
    profile: DemoProfile,
    notes: readonly string[],
    fetchCommand?: string,
  ): string {
    return [
      capabilityText(profile),
      '',
      ...notes,
      ...(fetchCommand ? ['', 'Exact command:', fetchCommand] : []),
    ].join('\n');
  }

  /**
   * The paths a caller has to have to do anything else with this demo, stated in
   * the text and not only in `structuredContent`.
   *
   * `host.mcp` — the way a python cell in the app calls this connector — returns
   * the joined text content of a tool result and discards `structuredContent`
   * entirely. A handle that lives only in the structured result is therefore
   * invisible to that caller: after a successful mt_demo it had no path to hand
   * mt_view, and guessing one is exactly the schema rejection it earned. So the
   * two paths and the next call are part of the primary text, as they already
   * are for mt_track and mt_open_movie.
   */
  function demoOutputLines(outputs: { outputPath: string; viewerBundlePath: string }): string[] {
    return [
      '', 'Files', outputs.outputPath, outputs.viewerBundlePath,
    ];
  }

  function demoReadyText(
    profile: DemoProfile,
    movie: DemoMovie,
    _movieCache: 'verified-hit' | 'downloaded' | 'invalid',
    _resultCache: 'verified-hit' | 'computed' | 'invalid',
    document: MtrackDocumentSummary,
    reportedSpeed: ReturnType<typeof demoReportedSpeed>,
    outputs: { outputPath: string; viewerBundlePath: string },
  ): string {
    // The rates lead, as in every reply about a result, then the dataset's name.
    // The dataset's own account of the demo is structuredContent.capability; the
    // detector's full sentence and the cache states are in the notes.
    const reply = resultReply(document);
    const speedFirst = reply.lines[0]?.startsWith('Track speed') === true;
    const growthWithheld = document.qc.trust?.growth_rate.status === 'withheld';
    const pixelLines = profile.pixelSizeUm !== null ? [] : [
      ...(growthWithheld || speedFirst || reportedSpeed.value === null ? [] : [
        `Median track speed: ${reportedSpeed.value.toFixed(1)} px/min (${(reportedSpeed.value * movie.calibration.frameIntervalS / 60).toFixed(1)} px/frame); it is not a growth rate.`,
      ]),
      'No pixel size recorded, so this demo cannot give a growth rate in µm/min.',
    ];
    const lines = [
      ...reply.lines,
      `Demo: ${profile.name}.`,
      ...pixelLines,
      DEMO_DETECTOR_SENTENCE,
      'Next: Open the viewer file below with mt_export_viewer.',
      ...demoOutputLines(outputs),
    ];
    return lines.join('\n');
  }

  function demoNotes(
    profile: DemoProfile,
    dataset: DemoDataset,
    movie: DemoMovie | undefined,
    movieCache: 'verified-hit' | 'downloaded' | 'miss-offline' | 'invalid',
    resultCache: 'verified-hit' | 'computed' | 'not-attempted' | 'invalid',
    extra: readonly string[] = [],
  ): string[] {
    const notes = [
      note(
        `${dataset.name}. Licence ${dataset.licence ?? 'not stated'} (${dataset.licenceTier})${
          dataset.doi ? `, DOI ${dataset.doi}` : ''
        }.`,
      ),
      ...(dataset.attribution ? [note(`Attribution: ${dataset.attribution}`)] : []),
      note(`Cache observed at call start: movie ${movieCache}; result ${resultCache}.`),
      ...(movie
        ? [note(
            `Calibration: ${profile.pixelSizeUm === null ? 'pixel size unknown' : `${profile.pixelSizeUm} um/px`}, ${movie.calibration.frameIntervalS} s/frame; source ${profile.calibrationSource}.`,
          )]
        : []),
      ...(profile.pixelSizeUm === null
        ? ['Pixel size is unknown. Physical-distance and micrometre-speed findings are withheld; only pixel-based speeds are defensible.']
        : []),
      ...extra.map(note),
    ];
    return notes.slice(0, MTRACK_LIMITS.maxNotes);
  }

  server.registerTool(
    'mt_demo',
    {
      title: 'Run a registered real-data microtubule demo',
      description:
        `Use for "run a real demo movie": downloads if needed, checks and tracks one of the four movies mt_demo_menu lists. Every demo withholds its growth rate (comets move too far between frames, or the pixel size is unknown): use them for overlay review and checks. Demos use another spot detector than mt_track.`,
      inputSchema: demoInput,
      outputSchema: mtrackDemoResultSchema,
      annotations: {
        title: 'Run the mtrack real-data demo',
        readOnlyHint: false,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: true,
      },
      // The App consumes the returned bundle through mt_viewer_chunk. It never
      // starts downloads or analyses itself, so this tool remains model-only.
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_demo', extra, async () => {
      const startedAt = Date.now();
      try {
        const profile = DEMO_PROFILE_BY_ID.get(args.dataset_id);
        if (profile === undefined) {
          throw new Error(`Unknown demo ${JSON.stringify(args.dataset_id)}. Call mt_demo_menu to list the four supported dataset ids.`);
        }
        const allowNoncommercialText = args.allow_noncommercial ? 'true' : 'false';
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_ms ?? MTRACK_LIMITS.maxTrackTimeoutMs,
        );
        const deadline = startedAt + timeoutMs;
        const remaining = (): number => Math.max(1, deadline - Date.now());

        // A failed inspection is undefined when `missOnFailure`; a timeout is always the timeout.
        const inspectDemo = async (folder: string, missOnFailure = false) => {
          const outcome = await runPython(
            interpreter.path,
            buildPythonCodeArgv(DEMO_INSPECT_PYTHON, [
              args.dataset_id, folder, String(args.max_frames), allowNoncommercialText,
            ]),
            {
              cwd: options.root,
              env: childEnvironment(options.root),
              timeoutMs: remaining(),
              signal: extra.signal,
            },
          );
          if (outcome.timedOut) {
            throw new Error(`Dataset verification exceeded the ${timeoutMs} ms mt_demo wall-clock limit.`);
          }
          if (outcome.exitCode !== 0) {
            if (missOnFailure) return undefined;
            throw new Error(
              `The dataset layer exited with code ${outcome.exitCode}: ${diagnosticTail(outcome.stderr, 1200)}`,
            );
          }
          return parsePythonJson(outcome.stdout, demoInspectSchema, 'The dataset layer');
        };

        const cacheRootRequested = resolveDemoCacheRoot(options.root);
        const slug = demoCacheSlug(profile.id);
        let cacheDirectory: string;
        let dataCache: string;
        let inspection: z.infer<typeof demoInspectSchema>;
        // In the managed folder, the folders checked are checked again before and after each step that uses them.
        let managed: ManagedDemoFolder | undefined;
        const holdFolders = (): void => managed?.unchanged();
        // A dataset that needs the opt-in is refused before any write test or folder: the
        // inspection refuses it from the registry alone, before it reads the folder named.
        if (!args.allow_noncommercial && profile.licenceTier !== 'permissive') {
          const refusal = await inspectDemo(join(cacheRootRequested, 'data'), true);
          if (refusal?.kind === 'error' && refusal.errorType === 'licence') throw new Error(refusal.message);
        }
        if (demoCacheConfigured() || !(
          refusesWrites(join(cacheRootRequested, 'data')) || refusesWrites(join(cacheRootRequested, 'results', slug))
        )) {
          const dataCacheRequested = join(cacheRootRequested, 'data');
          checkOutputDirectory(dataCacheRequested, 'demo cache');
          mkdirSync(dataCacheRequested, { recursive: true });
          cacheDirectory = realpathSync(cacheRootRequested);
          dataCache = realpathSync(dataCacheRequested);
          inspection = (await inspectDemo(dataCache))!;
        } else {
          // The repository's out/mt-demo refuses writes, as every folder the app
          // shares does. A demo found complete there is used as it is, with no
          // write; a movie verified there is read in place. A fetch and a new
          // result go to `demo` in the managed results folder. The first
          // inspection only reads, so a licence refusal comes before anything is made.
          const earlierData = join(cacheRootRequested, 'data');
          // An earlier demo is read only inside the checkout: a link that leads elsewhere is refused.
          const checkout = realpathSync(options.root);
          for (const folder of [cacheRootRequested, earlierData]) {
            const real = existsSync(folder) ? realpathSync(folder) : undefined;
            if (real !== undefined && !real.startsWith(`${checkout}${sep}`)) {
              throw new Error(`${folder} leads outside the checkout, to ${real}. Remove the link, or set MTRACK_DEMO_CACHE to the folder you mean.`);
            }
          }
          const earlierFolder = existsSync(earlierData) ? realpathSync(earlierData) : earlierData;
          const earlier = await inspectDemo(earlierFolder, true);
          if (earlier?.kind === 'error') throw new Error(earlier.message);
          const earlierComplete = earlier?.kind === 'ready' && existsSync(cacheRootRequested) && (() => {
            const folder = join(realpathSync(cacheRootRequested), 'results', slug);
            const stem = `${DEMO_ANALYSIS_REVISION}-frames-${args.max_frames}`;
            return demoCacheComplaint(
              join(folder, `${stem}.mtrack.json`), join(folder, `${stem}.viewer.json`),
              earlier.movie, earlier.dataset, args.max_frames,
            ).state === 'verified-hit';
          })();
          if (earlierComplete) {
            cacheDirectory = realpathSync(cacheRootRequested);
            dataCache = earlierFolder;
            inspection = earlier;
          } else {
            managed = managedDemoFolder(analysisRoot(), slug);
            cacheDirectory = managed.folder;
            dataCache = earlier?.kind === 'ready' ? earlierFolder : join(cacheDirectory, 'data');
            inspection = earlier?.kind === 'ready' ? earlier : (await inspectDemo(dataCache))!;
            holdFolders();
          }
        }
        const inspected = inspection;
        if (inspected.kind === 'error') throw new Error(inspected.message);

        const dataset = inspected.dataset;
        if (
          dataset.id !== profile.id
          || dataset.name !== profile.name
          || dataset.licenceTier !== profile.licenceTier
        ) {
          throw new Error(`The curated profile for ${profile.id} no longer matches the dataset registry. Refusing stale menu or licence labels.`);
        }
        holdFolders();
        const resultDirectoryRequested = join(cacheDirectory, 'results', demoCacheSlug(dataset.id));
        checkOutputDirectory(resultDirectoryRequested, 'demo result folder');
        // Not even a mkdir of an existing folder in a demo that is read where it is.
        if (!existsSync(resultDirectoryRequested)) mkdirSync(resultDirectoryRequested, { recursive: true });
        const resultDirectory = realpathSync(resultDirectoryRequested);
        const stem = `${DEMO_ANALYSIS_REVISION}-frames-${args.max_frames}`;
        const outputPath = assertWritableJsonPath(
          join(resultDirectory, `${stem}.mtrack.json`),
          'mt_demo output_path',
          true,
          MTRACK_RESULT_SCHEMA,
        );
        const bundlePath = assertWritableJsonPath(
          join(resultDirectory, `${stem}.viewer.json`),
          'mt_demo viewer_bundle_path',
          true,
          'mtrack.viewer.v1',
        );
        const cachedMovieInvalid = inspected.kind === 'needs-fetch' && inspected.movieCache === 'invalid';
        // A movie fetched in a terminal for the managed folder goes to mtrack's own data folder,
        // which a restart does not empty and mt_demo reads. A file that failed verification is
        // replaced where it is.
        const fetchCommand = demoFetchCommand(
          interpreter.path, dataset.id, args.allow_noncommercial,
          managed !== undefined && !cachedMovieInvalid ? process.env['MTRACK_DATA_DIR']?.trim() || undefined : dataCache,
          cachedMovieInvalid,
        );
        // A cached movie that failed verification, named, so the person can
        // find it. Nothing proves mtrack wrote it, so neither mt_demo nor a
        // plain fetch replaces it; the fetch command carries --force for that.
        const invalidCacheNotes = cachedMovieInvalid
          ? [
              `The cached movie ${inspected.invalidFile ?? `in ${dataCache}`} failed verification, so mt_demo will not track it, `
              + 'and it leaves the file as it is. Move the file away and call mt_demo again, or run the fetch command, '
              + `which passes --force to replace it with a verified download. Verification said: ${inspected.invalidReason ?? 'no reason given'}`,
            ]
          : [];

        let movie: DemoMovie;
        let movieCache: 'verified-hit' | 'downloaded' | 'invalid';
        if (inspected.kind === 'ready') {
          movie = inspected.movie;
          movieCache = inspected.movieCache;
        } else {
          holdFolders();
          const fetchOutcome = await runPython(
            interpreter.path,
            buildPythonCodeArgv(DEMO_FETCH_PYTHON, [
              dataset.id, dataCache, String(args.max_frames), allowNoncommercialText,
            ]),
            {
              cwd: options.root,
              env: childEnvironment(options.root),
              timeoutMs: remaining(),
              signal: extra.signal,
            },
          );
          holdFolders();
          if (fetchOutcome.timedOut) {
            const offlineMovie = inspected.movieCache === 'invalid' ? 'invalid' as const : 'miss-offline' as const;
            const notes = demoNotes(profile, dataset, undefined, offlineMovie, 'not-attempted', [
              ...invalidCacheNotes,
              `The fetch did not finish within ${timeoutMs} ms. This is an offline/unavailable-data state, not evidence that tracking is broken.`,
              `Fetch it outside the app, then call mt_demo again: ${fetchCommand}`,
            ]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'offline',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: offlineMovie, result: 'not-attempted' },
              cacheDirectory,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              fetchCommand,
              capability: profile.capability,
              notes,
            });
            return {
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes, fetchCommand) }],
            };
          }
          if (fetchOutcome.exitCode !== 0) {
            throw new Error(`The dataset fetch process exited with code ${fetchOutcome.exitCode}: ${diagnosticTail(fetchOutcome.stderr, 1200)}`);
          }
          const fetched = parsePythonJson(fetchOutcome.stdout, demoFetchSchema, 'The dataset fetch');
          if (fetched.kind === 'unavailable') {
            const offlineMovie = inspected.movieCache === 'invalid' ? 'invalid' as const : 'miss-offline' as const;
            const notes = demoNotes(profile, dataset, undefined, offlineMovie, 'not-attempted', [
              ...invalidCacheNotes,
              `The verified dataset is not locally available and the fetch could not complete: ${fetched.message}`,
              `Fetch it outside the app, then call mt_demo again: ${fetchCommand}`,
            ]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'offline',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: offlineMovie, result: 'not-attempted' },
              cacheDirectory,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              fetchCommand,
              capability: profile.capability,
              notes,
            });
            return {
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes, fetchCommand) }],
            };
          }
          if (fetched.kind !== 'ready') {
            // The cache as found at call start. A fresh download that fails
            // verification is deleted by Python and leaves the cache as it was.
            const movieState = inspected.movieCache === 'invalid' ? 'invalid' as const : 'miss-offline' as const;
            // Only a short transfer is cured by downloading again; a size or
            // checksum mismatch downloads the same wrong bytes.
            const retryHelps = fetched.kind === 'invalid'
              && (fetched.reason === 'transfer' || fetched.reason === 'short');
            // The fetch refused to replace a file already in the cache: nothing
            // was downloaded, and the --force command is the way forward.
            const keptExisting = fetched.kind === 'invalid' && fetched.reason === 'existing';
            const offerCommand = retryHelps || keptExisting;
            const notes = demoNotes(profile, dataset, undefined, movieState, 'not-attempted', [
              ...invalidCacheNotes,
              keptExisting
                ? `Nothing was downloaded or tracked: the fetch left the file already in the cache as it is. Python said: ${fetched.message}`
                : fetched.kind === 'invalid'
                  ? `The download failed verification, so nothing was tracked. Python said: ${fetched.message}`
                  : `The dataset fetch did not produce verified movie bytes: ${fetched.message}`,
              ...(retryHelps
                ? [`Call mt_demo again to download it again, or fetch it outside the app and then call mt_demo again: ${fetchCommand}`]
                : []),
            ]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'failed',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: movieState, result: 'not-attempted' },
              cacheDirectory,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              ...(offerCommand ? { fetchCommand } : {}),
              capability: profile.capability,
              notes,
            });
            return {
              isError: true,
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes, offerCommand ? fetchCommand : undefined) }],
            };
          }
          movie = fetched.movie;
          movieCache = inspected.movieCache === 'invalid' ? 'invalid' : 'downloaded';
        }
        assertDemoCalibration(profile, movie);

        // These are connector-managed JSON writes, so both paths go through the
        // established destination guard. The movie comparison is intentionally
        // by inode: a hard link or symlink spelling must not let the demo destroy
        // the recording, the bug this connector has had to fix repeatedly.
        if (sameFile(outputPath, movie.moviePath)) {
          throw new Error('mt_demo output_path is the verified movie itself; writing it would destroy the recording.');
        }
        if (sameFile(bundlePath, movie.moviePath)) {
          throw new Error('mt_demo viewer_bundle_path is the verified movie itself; writing it would destroy the recording.');
        }
        if (sameFile(outputPath, bundlePath)) {
          throw new Error('mt_demo output_path and viewer_bundle_path are the same file; the second write would destroy the first.');
        }

        const cached = demoCacheComplaint(outputPath, bundlePath, movie, dataset, args.max_frames);
        let pair = cached.pair;
        let resultCache = cached.state;
        let trackingDurationMs: number | undefined;
        const cacheNotes = cached.complaint
          ? [`The existing demo cache was marked invalid and recomputed instead of trusted: ${cached.complaint}`]
          : [];

        if (pair === undefined) {
          if (remaining() <= 1) {
            const notes = demoNotes(profile, dataset, movie, movieCache, resultCache, [
              ...cacheNotes,
              `The ${timeoutMs} ms wall-clock limit expired before tracking began.`,
            ]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'failed',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: movieCache, result: resultCache },
              cacheDirectory,
              moviePath: movie.moviePath,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              calibration: publicDemoCalibration(profile, movie),
              capability: profile.capability,
              notes,
            });
            return {
              isError: true,
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes) }],
            };
          }

          holdFolders();
          const resultBefore = fileStamp(outputPath);
          const bundleBefore = fileStamp(bundlePath);
          const trackingOutcome = await runPython(
            interpreter.path,
            buildPythonCodeArgv(DEMO_TRACK_PYTHON, [
              dataset.id, movie.dataRoot, String(args.max_frames), outputPath, bundlePath,
              allowNoncommercialText,
            ]),
            {
              cwd: options.root,
              env: childEnvironment(options.root),
              timeoutMs: remaining(),
              signal: extra.signal,
            },
          );
          holdFolders();
          trackingDurationMs = trackingOutcome.durationMs;
          // Python's answer about the movie is the reply as Python wrote it.
          throwIfAnswer(trackingOutcome);
          if (trackingOutcome.timedOut || trackingOutcome.exitCode !== 0) {
            const reason = trackingOutcome.timedOut
              ? `Tracking exceeded the ${timeoutMs} ms mt_demo wall-clock limit.`
              : `Tracking exited with code ${trackingOutcome.exitCode}: ${diagnosticTail(trackingOutcome.stderr, 1200)}`;
            const notes = demoNotes(profile, dataset, movie, movieCache, resultCache, [...cacheNotes, reason]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'failed',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: movieCache, result: resultCache },
              cacheDirectory,
              moviePath: movie.moviePath,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              trackingDurationMs,
              calibration: publicDemoCalibration(profile, movie),
              capability: profile.capability,
              notes,
            });
            return {
              isError: true,
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes) }],
            };
          }
          const tracked = parsePythonJson(trackingOutcome.stdout, demoTrackingSchema, 'The demo tracking run');
          if (
            tracked.movieFrames !== movie.movieFrames
            || tracked.calibration.pixelSizeUm !== movie.calibration.pixelSizeUm
            || tracked.calibration.frameIntervalS !== movie.calibration.frameIntervalS
            || tracked.calibration.source !== movie.calibration.source
          ) {
            throw new Error('The tracking run did not use the same calibrated movie selection the dataset layer verified.');
          }
          if (verifyWrite(resultBefore, outputPath) !== 'written' || verifyWrite(bundleBefore, bundlePath) !== 'written') {
            throw new Error('The demo tracking process exited 0 without writing both the result and viewer bundle.');
          }
          const verified = demoCacheComplaint(outputPath, bundlePath, movie, dataset, args.max_frames);
          if (verified.pair === undefined) {
            const futile = demoRetryIsFutile(verified);
            const notes = demoNotes(profile, dataset, movie, movieCache, resultCache, [
              ...cacheNotes,
              `Tracking exited 0, but its cache could not be verified: ${verified.complaint ?? 'unknown verification failure'}`,
              ...(futile === null ? [] : [futile, `The document that failed is at ${outputPath}; it is left in place so it can be read.`]),
            ]);
            const structuredContent = mtrackDemoResultSchema.parse({
              schema: MTRACK_DEMO_SCHEMA,
              status: 'failed',
              visibleMountConfirmed: false,
              dataset: {
                id: dataset.id,
                name: dataset.name,
                doi: dataset.doi,
                licence: dataset.licence,
                licenceTier: dataset.licenceTier,
                ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
              },
              maxFrames: args.max_frames,
              cache: { movie: movieCache, result: resultCache },
              cacheDirectory,
              moviePath: movie.moviePath,
              outputPath,
              viewerBundlePath: bundlePath,
              durationMs: Date.now() - startedAt,
              trackingDurationMs,
              calibration: publicDemoCalibration(profile, movie),
              capability: profile.capability,
              notes,
            });
            return {
              isError: true,
              structuredContent,
              content: [{ type: 'text', text: demoStatusText(profile, notes) }],
            };
          }
          pair = verified.pair;
        }

        const { buildId } = await viewerHtml();
        const handle = handleFor(pair.bundleDocument);
        const document = honestDemoDocument(profile, pair.projected);
        const reportedSpeed = demoReportedSpeed(profile, movie, pair.resultDocument);
        const notes = demoNotes(profile, dataset, movie, movieCache, resultCache, [
          ...cacheNotes,
          resultCache === 'verified-hit'
            ? 'The cached scientific result and viewer bundle were parsed, provenance-checked and matched to the verified movie before use.'
            : `Tracked ${movie.movieFrames} frame${movie.movieFrames === 1 ? '' : 's'} and cached a verified result plus viewer bundle.`,
          'The viewer app was requested. This does not confirm that the host mounted it or that a frame became visible.',
          DEMO_DETECTOR_NOTE,
          ...caveatLines(document),
        ]);
        const structuredContent = mtrackDemoResultSchema.parse({
          schema: MTRACK_DEMO_SCHEMA,
          status: 'ready',
          delivery: 'live-app-request',
          visibleMountConfirmed: false,
          dataset: {
            id: dataset.id,
            name: dataset.name,
            doi: dataset.doi,
            licence: dataset.licence,
            licenceTier: dataset.licenceTier,
            ...(dataset.attribution ? { attribution: dataset.attribution } : {}),
          },
          maxFrames: args.max_frames,
          cache: { movie: movieCache, result: resultCache },
          cacheDirectory,
          moviePath: movie.moviePath,
          outputPath,
          viewerBundlePath: bundlePath,
          durationMs: Date.now() - startedAt,
          ...(trackingDurationMs === undefined ? {} : { trackingDurationMs }),
          calibration: publicDemoCalibration(profile, movie),
          capability: profile.capability,
          reportedSpeed,
          document,
          bundle: handle,
          runtimeBuildId: buildId,
          notes,
        });
        return {
          structuredContent,
          content: [
            {
              type: 'text',
              text: demoReadyText(profile, movie, movieCache, resultCache, document, reportedSpeed, {
                outputPath,
                viewerBundlePath: bundlePath,
              }),
            },
            viewerLink(),
          ],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  const sourceMoviePaths = new Map<string, string>();
  const marksResults = new Map<string, { path: string; movieHash: string | null }>();

  // --------------------------------------------------------------- mt_track

  const zReductionInput = z.union([
    z.enum(['max', 'mean', 'middle']),
    z.number().int().min(0).max(1_000_000),
  ], { error: 'z must be max, mean, middle or a nonnegative integer plane index; use one mt_track call per plane.' });
  const stackAxesInput = z.string()
    .min(1)
    .max(64)
    .regex(/^[A-Za-z]+$/u)
    .refine(
      value => [...value.toUpperCase()].filter(axis => axis === 'Y').length === 1
        && [...value.toUpperCase()].filter(axis => axis === 'X').length === 1,
      { message: 'axes must contain exactly one Y and one X' },
    )
    .refine(
      value => {
        const canonical = value.toUpperCase();
        return [...new Set(canonical)].every(
          axis => axis === 'Q'
            || canonical.indexOf(axis) === canonical.lastIndexOf(axis),
        );
      },
      { message: 'only the unknown-axis label Q may repeat' },
    );

  /** One ROI coordinate in source pixels; the bound keeps every --roi value short. */
  const roiCoordinate = z.number().finite().min(-1_000_000).max(1_000_000);
  /** Vertices across all ROI shapes, so the recorded argv stays bounded. */
  const MAX_ROI_VERTICES = 2048;

  const imagejRoiInput = z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional();
  const imagejRoiPath = (raw: string | undefined): string | undefined => {
    if (raw === undefined) return undefined;
    const { path } = resolveExistingFile(raw, 'roi_file');
    if (!['.roi', '.zip'].includes(extname(path).toLowerCase())) {
      throw new Error('roi_file must be an ImageJ .roi or RoiSet.zip.');
    }
    return path;
  };
  const imagejRoiLine = (stdout: string): string => {
    const line = stdout.split('\n').find(value => value.startsWith('Read ImageJ ')
      && !value.startsWith('Read ImageJ Results. '));
    if (line === undefined) throw new Error('The run did not report reading roi_file.');
    return printableTrustText(line).slice(0, 220);
  };

  const trackInput = z.object({
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the movie (.tif/.ome.tif/.stk/.npy/.nd2/.czi/.lif/.lsm/.oib/.oif/.avi/.mp4/.mov/.mkv/.m4v/.wmv).'),
    output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Where to write the result file (.json). Omit to let the tool choose a private folder and also write the viewer file.'),
    viewer_bundle_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Where to write the viewer file (.json), which carries the frames. Needed to show tracks over the movie when you also give output_path.'),
    pixel_size_um: z.number().positive().max(100).optional()
      .describe('Micrometres per pixel; needed unless the movie\'s metadata records it.'),
    frame_interval_s: z.number().positive().max(86_400).optional()
      .describe('Seconds between frames. Omit when the file records it.'),
    channel: z.number().int().min(0).max(64).optional().describe('Channel to track, counted from 0. Default 0.'),
    series: describedSeriesInput,
    z: zReductionInput.optional()
      .describe('One z plane to track, counted from 0, or max (default: all planes merged, brightest pixel) or mean. mt_open_movie says how many planes.'),
    axes: stackAxesInput.optional()
      .describe('Axis letters when the file mislabels them, for example TZYX or TYXC (a colour image).'),
    marker_mode: z.enum(['comet', 'labelled_tip']).optional()
      .describe('comet (default): EB growth only. labelled_tip: reverse motion counts as shrinkage. Set link_method lap_brownian and orientation_source first_phase.'),
    method: z.enum(['dog', 'log', 'steerable']).optional()
      .describe('dog (default, best validated), steerable (more precise tip; required for coordinate_source tip) or log (cross-check).'),
    coordinate_source: z.enum(['centroid', 'tip', 'auto']).optional()
      .describe('Which point is fitted: centroid (default), tip (needs method steerable), or auto (tip when available).'),
    projection: z.enum(['pca', 'net']).optional()
      .describe('How a straight track is projected: pca (default) or net (first-to-last direction).'),
    orientation_source: z.enum(['net_displacement', 'first_phase', 'explicit_vector', 'unresolved']).optional()
      .describe('Which direction counts as growth. Comets default to net_displacement (first to last point); for labelled tips, first_phase when tracks start growing, or give growth_direction_yx.'),
    growth_direction_yx: z.tuple([z.number().finite(), z.number().finite()]).optional()
      .describe('Reviewed minus-to-plus direction [dy, dx]; implies orientation_source explicit_vector.'),
    pause_speed_um_min: z.number().finite().nonnegative().max(10_000).optional()
      .describe('Fixed lower floor for a resolved phase speed in um/min; default 0.5.'),
    n_sigma_pause: z.number().finite().nonnegative().max(100).optional()
      .describe('Slope-significance multiplier used in addition to pause_speed_um_min; default 2.'),
    min_displacement_um: z.number().finite().nonnegative().max(10_000).optional()
      .describe('Minimum fitted phase displacement in um; default 0.5.'),
    min_segment_frames: z.number().int().min(2).max(100_000).optional()
      .describe('Minimum actual measured observations in a phase; default 3.'),
    max_internal_gap_frames: z.number().int().min(0).max(100_000).optional()
      .describe('Largest missing-frame run accepted by dynamics; defaults to max_gap_frames.'),
    penalty_scale: z.number().finite().positive().max(1_000_000).optional()
      .describe('Changepoint penalty multiplier; default 2. Keep frozen across compared conditions.'),
    link_method: z.enum(['lap_motion', 'lap_brownian', 'trackpy']).optional()
      .describe('lap_motion (default) assumes directed motion and splits reversals. lap_brownian keeps reversals for labelled tips.'),
    background: z.enum(['gaussian', 'tophat', 'rolling_ball', 'temporal_median', 'none']).optional()
      .describe('Background subtraction method. Default gaussian.'),
    sigma_px: z.number().positive().max(50).optional()
      .describe('Spot width in pixels. Omit: the detector measures it. Set it only when the overlay shows dim comets missed or one comet marked twice.'),
    threshold_snr: z.number().positive().max(1000).optional()
      .describe('Detection threshold in noise sigmas; measured from the movie when omitted. Raise it when noise is marked as comets; lower it when comets are missed.'),
    max_distance_px: z.number().positive().max(4096).optional()
      .describe('Linking distance in pixels; measured from the movie when omitted. When the rate is withheld for linking, its trust line names the distance to try.'),
    max_speed_um_min: z.number().positive().max(10_000).optional()
      .describe('Linking limit as a speed in µm/min, used instead of max_distance_px. EB comets in mammalian cells grow at about 12 to 25 µm/min.'),
    max_gap_frames: z.number().int().min(0).max(100).optional()
      .describe('Missing frames a track may bridge. Default 2.'),
    min_track_length_frames: z.number().int().min(1).max(100_000).optional()
      .describe('Minimum track length in frames. Default 5. Keep fixed across compared conditions.'),
    assay: z.enum(TRACK_ASSAYS).optional()
      .describe('What was imaged, only when the person named it; plausible speed band: in_cell_comet 8–30 µm/min, in_vitro_tubulin 0.5–6, s_pombe 1–6, s_cerevisiae 0.1–3, plant_cortical 1.5–6, unknown 0.2–40.'),
    correct_drift: z.boolean().optional()
      .describe('Remove stage drift (default false). Use if uncorrected drift is reported. Incompatible with roi.'),
    omit_detections: z.boolean().optional()
      .describe('Skip the per-detection table to save space on long movies.'),
    first_frame: z.number().int().min(0).max(100_000_000).optional()
      .describe('First source frame (0-based, inclusive). Default 0.'),
    last_frame: z.number().int().min(0).max(100_000_000).optional()
      .describe('Last source frame (0-based, inclusive).'),
    max_frames: z.number().int().positive().max(100_000).optional()
      .describe('Frame cap from first_frame. Try a short window first on unfamiliar movies.'),
    csv_prefix: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Writes _tracks.csv, _points.csv, _segments.csv and _columns.txt beside the result. Absolute prefixes must use an allowed folder.'),
    detections_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute external spots CSV path. Use frame, y_px, x_px (0-based; x, y, t also accepted) or Fiji Results. Requires detector_name.'),
    fiji_results_units: z.enum(['px', 'um']).optional()
      .describe('Required for Fiji Results X and Y: px for uncalibrated pixels, um for micrometres.'),
    detector_name: z.string().regex(EXTERNAL_DETECTOR_NAME_PATTERN, 'detector_name takes lowercase letters, digits, ".", "_" or "-", with no spaces, such as "spotiflow".')
      .refine(value => !(BUILTIN_DETECTORS as readonly string[]).includes(value), {
        message: 'detector_name names the external tool; dog, log and steerable are mtrack\'s own detectors (use method for those)',
      })
      .optional()
      .describe('External detector name, lowercase without spaces, e.g. spotiflow. dog, log and steerable are reserved.'),
    detector_version: z.string().trim().min(1).max(200)
      .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'detector_version must be one line of printable text' })
      .optional()
      .describe('Version of the tool behind detections_path, recorded verbatim.'),
    detector_checkpoint: z.string().trim().min(1).max(200)
      .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'detector_checkpoint must be one line of printable text' })
      .optional()
      .describe('Model checkpoint, revision or weights hash behind detections_path, recorded verbatim.'),
    merge_spots_px: z.number().positive().max(20).optional()
      .describe('Merge detections_path spots closer than this many pixels in one frame, keeping the highest score, else the brightest. Merging can join two real comets.'),
    roi: z.array(z.union([
      z.tuple([roiCoordinate, roiCoordinate, roiCoordinate, roiCoordinate])
        .describe('Rectangle [y0, x0, y1, x1] in source pixels, y0 < y1 and x0 < x1.'),
      z.array(z.tuple([roiCoordinate, roiCoordinate])).min(3).max(512)
        .describe('Polygon of 3 to 512 [y, x] vertices in source pixels, simple (not self-crossing).'),
    ])).min(1).max(64).optional()
      .describe('Regions to analyse: each a rectangle [y0, x0, y1, x1] or a polygon [[y, x], ...] in source pixels; no overlaps. Refused together with correct_drift.'),
    roi_file: imagejRoiInput.describe('Absolute Fiji area .roi or RoiSet.zip path. Replaces roi.'),
    overwrite: z.boolean().optional().describe('Allow replacing an existing output file. Defaults to false.'),
    timeout_s: z.number().int().min(10).max(3600).optional()
      .describe('Time limit in seconds.'),
  }).strict().superRefine((value, context) => {
    if (value.last_frame !== undefined && value.last_frame < (value.first_frame ?? 0)) {
      context.addIssue({ code: 'custom', path: ['last_frame'], message: 'last_frame must be at least first_frame.' });
    }
    const vertices = (value.roi ?? []).reduce(
      (total, shape) => total + (shape.length === 4 && typeof shape[0] === 'number' ? 4 : shape.length),
      0,
    );
    if (vertices > MAX_ROI_VERTICES) {
      context.addIssue({
        code: 'custom', path: ['roi'],
        message: `roi has ${vertices} vertices in all; at most ${MAX_ROI_VERTICES} are accepted. Simplify the polygons (for example with skimage.measure.approximate_polygon) first.`,
      });
    }
    if (value.detections_path !== undefined) {
      if (value.detector_name === undefined) {
        context.addIssue({
          code: 'custom', path: ['detector_name'],
          message: 'detections_path needs detector_name naming the tool that produced it, for example "spotiflow"',
        });
      }
      // The CLI exits 2 on these too; refusing here saves the wait for a spawn.
      for (const key of ['method', 'sigma_px', 'threshold_snr', 'correct_drift'] as const) {
        if (value[key] !== undefined && !(key === 'correct_drift' && value[key] === false)) {
          context.addIssue({
            code: 'custom', path: [key],
            message: `${key} configures mtrack's own detector or frames, which do not apply when detections_path is supplied; drop ${key}, or drop detections_path to detect with mtrack`,
          });
        }
      }
    } else {
      for (const key of ['detector_name', 'detector_version', 'detector_checkpoint', 'fiji_results_units'] as const) {
        if (value[key] !== undefined) {
          context.addIssue({
            code: 'custom', path: [key],
            message: `${key} describes supplied detections; pass detections_path as well`,
          });
        }
      }
      if (value.merge_spots_px !== undefined) {
        context.addIssue({
          code: 'custom', path: ['merge_spots_px'],
          message: 'merge_spots_px merges supplied spots; pass detections_path as well, or drop merge_spots_px',
        });
      }
    }
    // The CLI exits 2 on this pair; refusing here saves the wait for a spawn.
    if (value.roi_file !== undefined && value.roi !== undefined) {
      context.addIssue({ code: 'custom', path: ['roi_file'], message: 'roi_file replaces roi. Pass one.' });
    }
    if ((value.roi !== undefined || value.roi_file !== undefined) && value.correct_drift === true) {
      context.addIssue({
        code: 'custom', path: ['correct_drift'],
        message: 'roi is in source pixels, but correct_drift shifts every frame onto the first analysed frame, so the region would select detections by their shifted positions. Drop roi, or leave correct_drift off.',
      });
    }
    const direction = value.growth_direction_yx;
    if (direction !== undefined && Math.hypot(direction[0], direction[1]) <= 1e-12) {
      context.addIssue({
        code: 'custom', path: ['growth_direction_yx'],
        message: 'growth_direction_yx must be nonzero',
      });
    }
    if (value.orientation_source === 'explicit_vector' && direction === undefined) {
      context.addIssue({
        code: 'custom', path: ['growth_direction_yx'],
        message: 'orientation_source=explicit_vector requires growth_direction_yx',
      });
    }
    if (
      direction !== undefined
      && value.orientation_source !== undefined
      && value.orientation_source !== 'explicit_vector'
    ) {
      context.addIssue({
        code: 'custom', path: ['orientation_source'],
        message: 'growth_direction_yx requires orientation_source=explicit_vector or an omitted orientation_source',
      });
    }
  });

  /**
   * Shared hardening for the JSON and CSV destinations this server writes.
   *
   * Keeping the extension as a required, closed argument lets the curation
   * saver reuse every existing path check without weakening the `.json` rule
   * for `mt_track` or duplicating a security-sensitive symlink check that could
   * drift later.
   */
  function assertWritablePath(
    rawPath: string,
    label: string,
    overwrite: boolean,
    requiredExtension: '.json' | '.csv' | '.html' | '.tif' | '.png' | '.svg' | '.txt',
    artifact: OutputArtifact,
    preserveExistingAdvice?: string,
  ): string {
    const trimmed = rawPath.trim();
    if (!isAbsolute(trimmed)) throw new Error(`${label} must be an absolute path; received ${JSON.stringify(trimmed)}.`);
    if (trimmed.includes('\0')) throw new Error(`${label} must not contain a NUL byte.`);
    const parent = dirname(trimmed);
    let canonicalParent: string;
    try {
      canonicalParent = realpathSync(parent);
    } catch {
      throw new Error(`${label}'s parent directory does not exist or cannot be resolved: ${parent}. Create a readable output folder first.`);
    }
    if (!statSync(canonicalParent).isDirectory()) {
      throw new Error(`${label}'s parent is not a directory: ${canonicalParent}. Choose an output folder.`);
    }
    const canonical = join(canonicalParent, basename(trimmed));
    assertOutputRoot(canonical, label);
    // Held until this call's reply is built, so a parallel call to the same
    // file is refused here instead of writing over this one.
    holdDestination(callDestinations.getStore(), canonical, label);
    if (canonical.length > MTRACK_LIMITS.maxPathChars) {
      throw new Error(`${label} resolves to a path over the ${MTRACK_LIMITS.maxPathChars}-character path limit. Choose a shorter output path.`);
    }
    if (!canonical.toLowerCase().endsWith(requiredExtension)) {
      if (requiredExtension === '.json') {
        throw new Error(`${label} must end in .json so the result is recognisable as a mtrack document; received ${JSON.stringify(basename(canonical))}.`);
      }
      if (requiredExtension === '.csv') {
        throw new Error(`${label} must end in .csv so the curated table is recognisable; received ${JSON.stringify(basename(canonical))}.`);
      }
      if (requiredExtension === '.html') {
        throw new Error(`${label} must end in .html so the review artifact is recognisable; received ${JSON.stringify(basename(canonical))}.`);
      }
      if (requiredExtension === '.tif' && 'format' in artifact && artifact.format === 'tiff') {
        throw new Error(`${label} must end in .tif so the simulated movie is recognisable; received ${JSON.stringify(basename(canonical))}.`);
      }
      throw new Error(`${label} must end in ${requiredExtension}; received ${JSON.stringify(basename(canonical))}.`);
    }

    // `lstatSync`, not `existsSync`. `existsSync` follows symlinks, so it answers
    // "is there a readable target" rather than "is there an entry here", and it
    // returns false for a symlink whose target does not exist yet. Every check
    // below was therefore skipped for a dangling link — and writing through one
    // creates its target. Measured: with `viewer_bundle_path` a dangling link
    // aimed at `output_path`, writing the bundle overwrote the result.
    let leaf: ReturnType<typeof lstatSync> | null = null;
    try {
      leaf = lstatSync(canonical);
    } catch {
      // Nothing at this path at all, which is the ordinary case for a first run.
    }
    // A destination that is a symlink is refused outright rather than resolved.
    // Following one is not a convenience, it is a way to write somewhere the
    // caller did not name: a link at `output_path` pointing at the movie made the
    // pipeline truncate the microscopy data while every other check still passed,
    // because the result then honestly recorded the movie it had just destroyed.
    // Refusing costs one `rm`; the data it protects is irreplaceable.
    if (leaf?.isSymbolicLink()) {
      throw new Error(
        `${label} is a symbolic link: ${canonical}. Writing through it would put the file wherever the link points, which may not be where you meant — if it points at the movie, the movie is destroyed. Name the destination directly instead.`,
      );
    }
    if (leaf !== null) {
      if (!leaf.isFile()) throw new Error(`${label} exists and is not a regular file: ${canonical}.`);
      if (leaf.nlink > 1) {
        throw new Error(
          `${label} is hard-linked to another filename: ${canonical}. Replacing it could destroy an input or unrelated file through that other name, so the destination is refused. Remove the link or choose a new path.`,
        );
      }
      if (preserveExistingAdvice !== undefined) throw new Error(`${label} already exists: ${canonical}. ${preserveExistingAdvice}`);
      // An empty file holds nothing to lose, and a run that was killed can
      // leave one behind under the name the next run asks for.
      let recognised = leaf.size === 0;
      if (!recognised) {
        try { recognised = isOutputArtifact(canonical, artifact); } catch { /* Refuse unreadable destinations. */ }
      }
      if (!recognised) {
        throw new Error(
          `${label} already exists and is not ${artifact.description}: ${canonical}. It is left as it is: a run replaces only an earlier mtrack output of the same kind, or an empty file. Choose another name, or move that file away first.`,
        );
      }
      if (!overwrite) {
        throw new Error(`${label} already exists: ${canonical}. Pass overwrite: true to replace it, or choose a different path.`);
      }
    }
    return canonical;
  }

  function assertWritableJsonPath(rawPath: string, label: string, overwrite: boolean, schema: string): string {
    return assertWritablePath(rawPath, label, overwrite, '.json', { schema, description: `an ${schema} document` });
  }

  function assertWritableCsvPath(
    rawPath: string, label: string, overwrite: boolean, header: string, previousHeaders: readonly string[] = [],
  ): string {
    return assertWritablePath(rawPath, label, overwrite, '.csv', {
      header, previousHeaders, description: 'an mtrack CSV with this table\'s header',
    });
  }

  function assertWritableHtmlPath(rawPath: string, label: string, overwrite: boolean, preserveExistingAdvice?: string): string {
    return assertWritablePath(rawPath, label, overwrite, '.html', { format: 'html', description: 'an mtrack page' }, preserveExistingAdvice);
  }

  function assertWritableTiffPath(rawPath: string, label: string, overwrite: boolean): string {
    return assertWritablePath(rawPath, label, overwrite, '.tif', { format: 'tiff', description: 'an mtrack synthetic movie' });
  }

  function canonicalCsvPrefix(raw: string | undefined, overwrite: boolean): string | undefined {
    if (raw === undefined) return undefined;
    const headers = [PIPELINE_TRACKS_HEADER, POINTS_HEADER, PIPELINE_SEGMENTS_HEADER];
    // A run on another detector's spots appends that detector's score to the
    // points table, so the tool's own points file has either header.
    const previous = [[...PREVIOUS_TRACKS_TABLE_HEADERS, TRACKS_TABLE_HEADER], [`${POINTS_HEADER},score`], [LEGACY_PIPELINE_SEGMENTS_HEADER, PRE_FLAG_PIPELINE_SEGMENTS_HEADER, PRE_DISTANCE_PIPELINE_SEGMENTS_HEADER]];
    // A missing folder is created, as mt_synth creates its output_dir; it must
    // lie inside the configured output folders like any other destination.
    const folder = dirname(normalize(raw.trim()));
    if (isAbsolute(folder) && !existsSync(folder)) {
      checkOutputDirectory(folder, 'csv_prefix');
      try { mkdirSync(folder, { recursive: true, mode: 0o700 }); } catch {
        throw new Error(`csv_prefix's folder cannot be created: ${folder}. Its parent folder must be writable.`);
      }
    }
    const paths = csvDestinations(raw.trim()).map((entry, index) =>
      assertWritableCsvPath(entry.path, entry.label, overwrite, headers[index]!, previous[index]!),
    );
    return paths[0]!.slice(0, -'_tracks.csv'.length);
  }

  /**
   * Refuse before the run if the two destinations are one file.
   *
   * Canonicalising and comparing strings cannot settle this. It missed a hard
   * link, and it missed NFC against NFD on APFS; the case-insensitive comparison
   * that caught the macOS case also wrongly refused two legitimately distinct
   * names on a case-sensitive volume. Creating the missing destinations
   * exclusively and comparing device and inode settles it for every mechanism at
   * once, including any nobody thought of.
   *
   * Empty placeholders are safe here because the pipeline opens both outputs with
   * plain truncating writes and has no overwrite guard of its own, so it neither
   * notices nor minds. Anything this created is removed again before returning —
   * a run that is about to be refused must not leave files behind.
   */
  function assertDistinctDestinations(
    destinations: readonly { path: string; label: string }[],
    protectedInputs: string | readonly { path: string; label: string }[],
  ): void {
    const protectedFiles = typeof protectedInputs === 'string'
      ? [{ path: protectedInputs, label: 'the movie' }]
      : protectedInputs;
    // Every destination, not just the two JSON arguments. The CSV names are
    // derived by the pipeline and written with the same truncating open, so a
    // link at `PREFIX_tracks.csv` aimed at the result destroys the result — and
    // aimed at the movie, destroys the movie.
    for (const { path, label } of destinations) {
      let entry;
      try {
        entry = lstatSync(path);
      } catch {
        continue;
      }
      if (entry.isSymbolicLink()) {
        throw new Error(
          `${label} is a symbolic link: ${path}. It would be written through to wherever the link points, so it is refused rather than followed. Name the destination directly.`,
        );
      }
      if (entry.isFile() && entry.nlink > 1) {
        throw new Error(
          `${label} is hard-linked to another filename: ${path}. Writing it could destroy an input or another output through that other name, so it is refused. Choose a destination with its own inode.`,
        );
      }
    }

    // Identified by inode, not by name. Removing "the file at this path" during
    // cleanup would delete whatever occupies the name by then, which after an
    // unlink-and-replace by another process is somebody else's file.
    const created: { path: string; dev: number; ino: number }[] = [];
    try {
      for (const { path, label } of destinations) {
        let handle;
        try {
          handle = openSync(path, 'wx');
        } catch (error) {
          const code = (error as NodeJS.ErrnoException).code;
          // EEXIST is the interesting answer, not a problem: something is there,
          // so there is an inode to compare. ENOENT means the parent is absent,
          // and nothing can be aliased inside a directory that does not exist —
          // the pipeline creates CSV parents itself, so this is ordinary.
          if (code === 'EEXIST' || code === 'ENOENT') continue;
          // Anything else and the probe did not run. Proceeding would let
          // `sameFile` return false because it could not look, turning "unable to
          // check" into "checked and distinct" — which is how a movie gets
          // truncated by a destination nobody could verify.
          throw new Error(
            `${label} could not be checked before the run: ${code ?? 'unknown error'} at ${path}. The run is refused rather than started, because this check is what stops an output from being written over the movie.`,
          );
        }
        try {
          const stamp = fstatSync(handle);
          created.push({ path, dev: stamp.dev, ino: stamp.ino });
        } finally {
          // In `finally` so a failure to stat still records nothing and still
          // closes; an unrecorded placeholder would be left behind for good.
          closeSync(handle);
        }
      }
      for (const { path, label } of destinations) {
        for (const protectedFile of protectedFiles) {
          if (sameFile(path, protectedFile.path)) {
            throw new Error(
              `${label} is ${protectedFile.label} itself (${basename(protectedFile.path)}), and it is about to be opened for writing, which would destroy an input. Nothing about the run can undo that, so it is refused. Choose an output path that is not an input.`,
            );
          }
        }
      }
      for (let i = 0; i < destinations.length; i += 1) {
        for (let j = i + 1; j < destinations.length; j += 1) {
          const left = destinations[i]!;
          const right = destinations[j]!;
          if (sameFile(left.path, right.path)) {
            throw new Error(
              `${left.label} and ${right.label} are the same file, so the second write would destroy the first. Both are wanted and they hold different things. ${basename(left.path)} and ${basename(right.path)} name one file here — a hard link, a case-insensitive volume, or two Unicode spellings of one name all do that. Give them different names.`,
            );
          }
        }
      }
    } finally {
      for (const { path, dev, ino } of created) {
        try {
          const now = lstatSync(path);
          // Only if this is still the same inode. If it is not, another process
          // replaced the entry and removing it would delete their file, not the
          // placeholder — which is the opposite of cleaning up.
          if (now.dev === dev && now.ino === ino) rmSync(path);
        } catch {
          // Already gone, or unreadable. Throwing here would replace a real
          // diagnosis with a cleanup error.
        }
      }
    }
  }

  /**
   * Did the run analyse the inputs this call supplied? The detections file is
   * bound by SHA-256, as mt_regions binds its label image, and the number of
   * region shapes must match. A result that analysed the whole field when a
   * region was asked for (or the reverse) would report every count for the
   * wrong area without any visible sign.
   */
  function analysisInputsComplaint(
    projected: MtrackDocumentSummary,
    detectionsSha256: string | null,
    nRoiShapes: number | null,
  ): string | null {
    const inputs = projected.analysisInputs;
    if (detectionsSha256 === null && inputs?.detections) {
      return 'The result records supplied detections, but this call supplied none.';
    }
    if (detectionsSha256 !== null && inputs?.detections?.detectionsFileSha256 !== detectionsSha256) {
      return 'The result does not name the detections_path file this call passed (SHA-256 mismatch).';
    }
    const recordedShapes = inputs?.region?.nPolygons ?? 0;
    if (nRoiShapes === null && recordedShapes === 0) {
      return 'The result records no region from roi_file.';
    }
    if (nRoiShapes === 0 && inputs?.region) {
      return 'The result records a region of interest, but this call supplied none.';
    }
    if (nRoiShapes !== null && nRoiShapes > 0 && recordedShapes !== nRoiShapes) {
      return `The result records ${recordedShapes} region shape(s), but this call supplied ${nRoiShapes}.`;
    }
    return null;
  }

  const mtTrackTool = server.registerTool(
    'mt_track',
    {
      title: 'Run the mtrack pipeline on a movie',
      description:
        `Use for "track this movie" or "what is the growth rate": tracks one movie and reports its growth rate with its trust status and the reason. Omit output_path for a managed run that also writes the viewer file; first_frame and last_frame choose a window. A run past 45 s replies "Still running": send the same call again.`,
      inputSchema: trackInput,
      outputSchema: orStillRunning(mtrackTrackResultSchema),
      annotations: {
        title: 'Run the mtrack pipeline',
        readOnlyHint: false,
        // True because `overwrite: true` truncates whatever is at the path. The
        // hint is static while the behaviour is per-call, so the honest static
        // answer is the destructive one; claiming otherwise would advertise a
        // guarantee this tool does not make.
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      // Model-only on purpose. The viewer has no business starting a run that
      // writes two files and takes minutes; `['app']` would make it callable
      // from the page, and the page never needs that.
      _meta: appMeta(['model']),
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_track', args, hostExtra, [args.movie_path, args.detections_path, args.roi_file], extra => timedWithProgress('mt_track', extra, async () => {
      let outputPathForFailure: string | undefined;
      let outputBeforeForFailure: FileStamp | null | undefined;
      try {
        // One deadline for the whole call: hashing detections_path, the run
        // and its checks all draw on it (call-deadline.ts).
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const deadline = callDeadline(timeoutMs);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const movie = describeMovie(args.movie_path);
        const roiPath = imagejRoiPath(args.roi_file);
        const roiBefore = roiPath === undefined ? null : fileStamp(roiPath);
        const requestedAxes = args.axes?.toUpperCase();
        const resolvedMarkerMode = args.marker_mode ?? 'comet';
        // Detections from another tool replace mtrack's detector entirely, so
        // the recorded detector is that tool's name and no --method is sent.
        let detections: { path: string; sha256: string; stamp: FileStamp | null } | undefined;
        if (args.detections_path !== undefined) {
          const file = resolveExistingFile(args.detections_path, 'detections_path');
          if (extname(file.path).toLowerCase() !== '.csv') {
            if (args.fiji_results_units !== undefined || extname(file.path).toLowerCase() === '.tsv') {
              throw new Error(`For ImageJ Results ${JSON.stringify(basename(file.path))}, re-save the table from Fiji as comma-separated CSV with a decimal point (.).`);
            }
            throw new Error(
              `detections_path must be a .csv table with frame, y_px and x_px columns; received ${JSON.stringify(basename(file.path))}. Save the other tool's detections with pandas.DataFrame.to_csv in a visible Python cell first.`,
            );
          }
          if (sameFile(file.path, movie.path)) {
            throw new Error('detections_path names the movie itself; pass the CSV of detections made from that movie.');
          }
          if (file.bytes > MTRACK_LIMITS.maxDetectionsBytes) {
            const over = describeOverLimit(file.bytes, MTRACK_LIMITS.maxDetectionsBytes);
            throw new Error(
              `detections_path is ${over.size}, over the ${over.limit} limit mtrack reads for a detections table: `
              + `${file.path}. mtrack links at most 5,000,000 detections, `
              + 'and a table of that many rows is smaller than this limit. Check that the path names the detections table, '
              + 'and save only the columns mtrack reads (frame, y_px, x_px, and optionally det_id and the detection measurement columns).',
            );
          }
          // Stamped before the hash, so the check after the run also catches a
          // change made while the file was being hashed.
          const stamp = fileStamp(file.path);
          const { sha256 } = await sha256OfFile(file.path, {
            label: 'detections_path',
            signal: extra.signal,
            deadline: deadline.at,
            maxBytes: MTRACK_LIMITS.maxDetectionsBytes,
          });
          detections = { path: file.path, sha256, stamp };
        }
        // One default for every marker mode. Steerable stays an explicit choice
        // for tip position and orientation; see the `method` description.
        const resolvedMethod = detections !== undefined ? args.detector_name! : args.method ?? 'dog';
        const resolvedCoordinateSource = args.coordinate_source ?? 'centroid';
        const resolvedProjection = args.projection ?? 'pca';
        const resolvedOrientationSource = args.orientation_source
          ?? (args.growth_direction_yx !== undefined
            ? 'explicit_vector'
            : resolvedMarkerMode === 'comet' ? 'net_displacement' : 'unresolved');
        const overwrite = args.overwrite === true;
        const managedDirectory = args.output_path === undefined
          ? createOutputRunDirectory('track')
          : undefined;
        const outputPath = assertWritableJsonPath(
          args.output_path ?? join(managedDirectory!, 'result.json'),
          'output_path',
          managedDirectory === undefined && overwrite,
          MTRACK_RESULT_SCHEMA,
        );
        outputPathForFailure = outputPath;
        const requestedBundlePath = args.viewer_bundle_path
          ?? (managedDirectory === undefined ? undefined : join(managedDirectory, 'viewer.json'));
        const bundlePath = requestedBundlePath === undefined
          ? undefined
          : assertWritableJsonPath(
              requestedBundlePath,
              'viewer_bundle_path',
              args.viewer_bundle_path !== undefined && overwrite,
              'mtrack.viewer.v1',
            );
        // A bare name writes the tables beside the result, in the run's own folder.
        const rawPrefix = args.csv_prefix?.trim();
        const prefixArgument = rawPrefix !== undefined && !rawPrefix.includes('/') && !isAbsolute(rawPrefix)
          ? join(dirname(outputPath), rawPrefix)
          : rawPrefix;
        if (prefixArgument !== undefined && !isAbsolute(prefixArgument)) {
          throw new Error(`csv_prefix must be a name such as cell1, or an absolute path prefix; received ${JSON.stringify(args.csv_prefix)}.`);
        }
        // Check each CSV destination derived from the prefix, including the segments table
        // when both calibration axes are available. Apply the same overwrite setting as
        // for the JSON outputs.
        const csvPrefix = canonicalCsvPrefix(prefixArgument, overwrite);
        // The column guide io.py writes beside the tables passes the same checks.
        const columnsPath = csvPrefix === undefined ? undefined : assertWritablePath(
          `${csvPrefix}_columns.txt`, "csv_prefix's column guide", overwrite, '.txt',
          { format: 'columns-text', description: 'an mtrack column guide' },
        );
        const destinations = [
          { path: outputPath, label: 'output_path' },
          ...(columnsPath === undefined ? [] : [{ path: columnsPath, label: "csv_prefix's column guide" }]),
          ...(bundlePath === undefined ? [] : [{ path: bundlePath, label: 'viewer_bundle_path' }]),
          ...(csvPrefix === undefined ? [] : csvDestinations(csvPrefix)),
        ];
        assertDistinctDestinations(destinations, [
          { path: movie.path, label: 'the movie' },
          ...(detections === undefined ? [] : [{ path: detections.path, label: 'detections_path' }]),
          ...(roiPath === undefined ? [] : [{ path: roiPath, label: 'roi_file' }]),
        ]);

        // Biological measurements (mtrack.biology) go beside a result in the
        // connector's own fresh run folder, and lead the reply below.
        const biologyPath = managedDirectory === undefined ? undefined : join(managedDirectory, 'biology.json');
        const argv = buildTrackArgv({
          moviePath: movie.path,
          outputPath,
          ...(biologyPath === undefined ? {} : { biologyJsonPath: biologyPath }),
          ...(bundlePath === undefined ? {} : { viewerBundlePath: bundlePath }),
          ...(csvPrefix === undefined ? {} : { csvPrefix }),
          ...(args.pixel_size_um === undefined ? {} : { pixelSizeUm: args.pixel_size_um }),
          ...(args.frame_interval_s === undefined ? {} : { frameIntervalS: args.frame_interval_s }),
          ...(args.channel === undefined ? {} : { channel: args.channel }),
          ...(args.series === undefined ? {} : { series: args.series }),
          ...(args.z === undefined ? {} : { z: args.z }),
          ...(requestedAxes === undefined ? {} : { axes: requestedAxes }),
          // Omitted, mtrack judges comets against filaments from the image
          // (mtrack.marker_guess) and stops to ask when it sees filaments.
          ...(args.marker_mode === undefined ? {} : { markerMode: args.marker_mode }),
          ...(detections === undefined
            ? { method: resolvedMethod }
            : {
                detectionsPath: detections.path,
                detectorName: resolvedMethod,
                ...(args.fiji_results_units === undefined ? {} : { fijiResultsUnits: args.fiji_results_units }),
                ...(args.detector_version === undefined ? {} : { detectorVersion: args.detector_version }),
                ...(args.detector_checkpoint === undefined ? {} : { detectorCheckpoint: args.detector_checkpoint }),
                ...(args.merge_spots_px === undefined ? {} : { mergeSpotsPx: args.merge_spots_px }),
              }),
          ...(args.roi === undefined ? {} : { roi: args.roi }),
          ...(roiPath === undefined ? {} : { roiFile: roiPath }),
          coordinateSource: resolvedCoordinateSource,
          dynamicsProjection: resolvedProjection,
          orientationSource: resolvedOrientationSource,
          ...(args.growth_direction_yx === undefined
            ? {}
            : { growthDirectionYX: args.growth_direction_yx }),
          ...(args.pause_speed_um_min === undefined
            ? {}
            : { pauseSpeedUmMin: args.pause_speed_um_min }),
          ...(args.n_sigma_pause === undefined ? {} : { nSigmaPause: args.n_sigma_pause }),
          ...(args.min_displacement_um === undefined
            ? {}
            : { minDisplacementUm: args.min_displacement_um }),
          ...(args.min_segment_frames === undefined
            ? {}
            : { minSegmentFrames: args.min_segment_frames }),
          ...(args.max_internal_gap_frames === undefined
            ? {}
            : { maxInternalGapFrames: args.max_internal_gap_frames }),
          ...(args.penalty_scale === undefined ? {} : { penaltyScale: args.penalty_scale }),
          ...(args.link_method === undefined ? {} : { linkMethod: args.link_method }),
          ...(args.background === undefined ? {} : { background: args.background }),
          ...(args.sigma_px === undefined ? {} : { sigmaPx: args.sigma_px }),
          ...(args.threshold_snr === undefined ? {} : { thresholdSnr: args.threshold_snr }),
          ...(args.max_distance_px === undefined ? {} : { maxDistancePx: args.max_distance_px }),
          ...(args.max_speed_um_min === undefined ? {} : { maxSpeedUmMin: args.max_speed_um_min }),
          ...(args.max_gap_frames === undefined ? {} : { maxGapFrames: args.max_gap_frames }),
          ...(args.min_track_length_frames === undefined
            ? {}
            : { minTrackLengthFrames: args.min_track_length_frames }),
          ...(args.assay === undefined ? {} : { assay: args.assay }),
          ...(args.correct_drift === undefined ? {} : { correctDrift: args.correct_drift }),
          ...(args.omit_detections === undefined ? {} : { omitDetections: args.omit_detections }),
          ...(args.max_frames === undefined ? {} : { maxFrames: args.max_frames }),
          ...(args.first_frame === undefined ? {} : { firstFrame: args.first_frame }),
          ...(args.last_frame === undefined ? {} : { lastFrame: args.last_frame }),
        });

        // Stamped before the spawn so a leftover file cannot be mistaken for
        // this run's work. Only meaningful when `overwrite` allowed something to
        // already be there, which is exactly when it matters.
        const outputBefore = fileStamp(outputPath);
        outputBeforeForFailure = outputBefore;
        const bundleBefore = bundlePath === undefined ? null : fileStamp(bundlePath);
        // Stamped so the reply names only the CSV files this run wrote: the
        // segments table is skipped without both calibration axes or a phase.
        const csvBefore = csvPrefix === undefined
          ? []
          : [...csvDestinations(csvPrefix).map(({ path }) => path), ...(columnsPath === undefined ? [] : [columnsPath])]
            .map(path => ({ path, before: fileStamp(path) }));
        // The movie is stamped for the opposite reason: analysis reads it and must
        // give it back unchanged. The up-front checks refuse the ways a
        // destination can turn out to be the movie, and this is the check that
        // does not depend on having anticipated the mechanism.
        const movieBefore = fileStamp(movie.path);

        /** Did the recording survive? Asked on every exit from the spawn. */
        const movieSurvived = (): string | null => {
          if (movieBefore === null) return null;
          const after = fileStamp(movie.path);
          if (after !== null && sameFileStamp(movieBefore, after)) {
            return null;
          }
          return note(
            `The movie at ${shortPath(movie.path)} changed during the run — it was ${describeBytes(Number(movieBefore.size))} before and ${after === null ? 'is now gone' : `is now ${describeBytes(Number(after.size))}`}. Analysis only reads it, so something wrote to it: check whether an output path or csv_prefix resolves to the movie. This run's numbers are unreliable.`,
          );
        };

        const runMs = deadline.remainingMs();
        if (runMs <= 0) throw limitPassedBeforeRun(deadline, 'mt_track');
        let outcome;
        try {
          outcome = await runPython(interpreter.path, argv, {
            cwd: options.root,
            env: childEnvironment(options.root),
            timeoutMs: runMs,
            signal: extra.signal,
          });
        } catch (error) {
          // A spawn that rejects rather than returning still ran, and may still
          // have written. Reporting only the spawn error would let the movie's
          // destruction leave through the unstructured failure path unmentioned.
          const alarm = movieSurvived();
          if (alarm !== null) throw new Error(alarm);
          throw error;
        }

        const stderrTail = diagnosticTail(outcome.stderr, 3500);
        const base = {
          schema: MTRACK_TRACK_SCHEMA,
          interpreter: interpreter.path,
          moviePath: movie.path,
          outputPath,
          ...(bundlePath === undefined ? {} : { viewerBundlePath: bundlePath }),
          argv,
          exitCode: outcome.exitCode,
          signal: outcome.signal,
          timedOut: outcome.timedOut,
          durationMs: outcome.durationMs,
          stderrTail,
        };

        // Checked before the run's own outcome, because it outranks it. A result
        // is recomputable and a recording is not, so if the movie did not survive
        // the analysis that is the finding, whatever else happened.
        const alarm = movieSurvived();
        if (alarm !== null) {
          const structuredContent = mtrackTrackResultSchema.parse({
            ...base,
            status: 'failed',
            notes: [alarm],
          });
          return { isError: true, structuredContent, content: [{ type: 'text', text: alarm }] };
        }
        if (detections !== undefined && fileChangedSince(detections.stamp, detections.path)) {
          const changed = note(
            `detections_path ${shortPath(detections.path)} changed while it was being linked, so the result cannot be bound to one table. Re-run once the file is stable.`,
          );
          const structuredContent = mtrackTrackResultSchema.parse({ ...base, status: 'failed', notes: [changed] });
          return { isError: true, structuredContent, content: [{ type: 'text', text: changed }] };
        }
        if (roiPath !== undefined && fileChangedSince(roiBefore, roiPath)) {
          throw new Error('roi_file changed during tracking. Rerun with a stable ROI file.');
        }

        if (outcome.timedOut) {
          // A timeout is the likeliest way to strand a finished result: the bundle
          // encode is the slow tail of the run, so the wall clock tends to expire
          // after tracking is already done and written.
          const salvage = salvageFailedRun(outputBefore, outputPath, movie.path);
          const notes = [
            note(
              `The call reached its ${Math.round(timeoutMs / 1000)} s limit, so the run was terminated after ${Math.round(outcome.durationMs / 1000)} s; timeout_s covers hashing the inputs and the run together. Re-run with max_frames set to a few dozen frames to size the problem, then raise timeout_s (connector maximum ${Math.round(MTRACK_LIMITS.maxTrackTimeoutMs / 1000)} s, set by MTRACK_TRACK_TIMEOUT_MS).`,
            ),
            ...(salvage ? [salvage.note] : []),
          ];
          if (bundlePath !== undefined) {
            notes.push(note(
              verifyWrite(bundleBefore, bundlePath) === 'written'
                ? `A viewer bundle was also written to ${shortPath(bundlePath)} before the timeout, but it has not been checked or loaded, so no viewer is confirmed ready. Call mt_view on it to find out.`
                : `No viewer bundle was written, so there is nothing to show over the movie. Encoding the bundle is the slowest part of the run and the likeliest thing the timeout interrupted.`,
            ));
          }
          const structuredContent = mtrackTrackResultSchema.parse({
            ...base,
            status: 'failed',
            ...(salvage?.document ? { document: salvage.document } : {}),
            ...(bundlePath === undefined ? {} : { viewerStatus: 'unknown' as const }),
            notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
          });
          const bundleWritten = bundlePath !== undefined && verifyWrite(bundleBefore, bundlePath) === 'written';
          return {
            isError: true,
            structuredContent,
            content: [{
              type: 'text',
              text: failedTrackText(salvage, outputPath, [
                `Tracking stopped at its ${Math.round(timeoutMs / 1000)} s limit after ${Math.round(outcome.durationMs / 1000)} s${salvage?.document ? ', after saving the result above; treat its numbers as unchecked' : ' and saved no readable result'}.`,
                ...(salvage !== null && salvage.document === undefined ? [salvage.note] : []),
                `Track a short window first (max_frames 50) to see how long this movie takes, then raise timeout_s (up to ${Math.round(MTRACK_LIMITS.maxTrackTimeoutMs / 1000)} s).`,
                ...(bundleWritten ? ['A viewer file was written but not checked; call mt_view on it before saying a viewer is ready.'] : []),
              ]),
            }],
          };
        }

        if (outcome.exitCode !== 0) {
          const salvage = salvageFailedRun(outputBefore, outputPath, movie.path);
          const notes = [
            note(
              outcome.stderr.includes('No module named mtrack')
                ? `The interpreter at ${interpreter.path} cannot import mtrack. Either pip-install the package into that environment or point MTRACK_PYTHONPATH at the repository's python/src directory.`
                : 'Python stopped with an error; stderrTail holds its own message. "unrecognized arguments" there means this connector is older or newer than mtrack.',
            ),
            ...(salvage ? [salvage.note] : []),
          ];

          const structuredContent = mtrackTrackResultSchema.parse({
            ...base,
            status: 'failed',
            ...(salvage?.document ? { document: salvage.document } : {}),
            ...(bundlePath === undefined ? {} : { viewerStatus: 'unknown' as const }),
            notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
          });
          const missingModule = outcome.stderr.includes('No module named mtrack');
          // Python's answer (the images a file holds, a reader to install) is the reply as Python wrote it.
          const answer = pythonAnswer(outcome);
          const refusal = answer ?? (salvage === null ? pythonRefusal(outcome) : null);
          const reply: CallToolResult = {
            isError: true,
            structuredContent,
            content: [{
              type: 'text',
              text: refusal ?? failedTrackText(salvage, outputPath, [
                `Tracking failed (${outcome.signal ? `signal ${outcome.signal}` : `exit ${outcome.exitCode}`}): ${missingModule
                  ? `the Python at ${interpreter.path} cannot import mtrack; install it there, or set MTRACK_PYTHONPATH to the repository's python/src folder.`
                  : errorLine(outcome.stderr)}`,
                ...(salvage?.document ? ['It had already saved the result above; treat its numbers as unchecked until the error is understood.'] : salvage ? [salvage.note] : []),
              ]),
            }],
          };
          if (answer !== null) answerReplies.add(reply);
          return reply;
        }

        const outputVerdict = verifyWrite(outputBefore, outputPath);
        if (outputVerdict !== 'written') {
          const explanation = note(outputVerdict === 'absent'
            ? `The pipeline exited 0 but wrote no file at ${shortPath(outputPath)}. Treat this as a failure, not a successful run with a missing result.`
            : `The pipeline exited 0 but ${shortPath(outputPath)} has the same size and timestamp it had before the run, so this run did not write it. The file belongs to an earlier run.`);
          const structuredContent = mtrackTrackResultSchema.parse({
            ...base,
            status: 'failed',
            notes: [explanation],
          });
          return {
            isError: true,
            structuredContent,
            content: [{ type: 'text', text: explanation }],
          };
        }

        // Pinned to the result schema. A bundle sitting here instead means the two
        // destinations turned out to be one file and the later write replaced the
        // earlier one — and because a bundle embeds a result, an unpinned read
        // would project it into a summary that looks entirely correct.
        const document = readMtrackDocument(outputPath, 'output_path', MTRACK_RESULT_SCHEMA);
        const projected = projectDocument(document);
        const expectedZ = args.z ?? 'max';
        // With no axes named, mtrack may read a plain 3-D TIFF as time and
        // record that choice (params.axes_inference, mtrack.axis_guess).
        const inferredAxes = (document.result.params as Record<string, unknown> | undefined)?.['axes_inference'] as Record<string, unknown> | undefined;
        const expectedAxes = requestedAxes
          ?? (inferredAxes?.['axis'] === 'T' && inferredAxes['applied_axes'] === 'TYX' ? 'TYX' : null);
        const measurementContract = projected.measurementContract;
        const loadRecord = (document.result.params as Record<string, unknown> | undefined)?.['load'] as Record<string, unknown> | undefined;
        const recordedIndices = loadRecord?.['source_frame_indices'];
        const requestedFirst = args.first_frame ?? 0;
        const requestedStop = Math.min(
          args.last_frame === undefined ? Number.MAX_SAFE_INTEGER : args.last_frame + 1,
          args.max_frames === undefined ? Number.MAX_SAFE_INTEGER : requestedFirst + args.max_frames,
          Number(loadRecord?.['source_n_frames'] ?? Number.MAX_SAFE_INTEGER),
        );
        const windowComplaint = (args.first_frame !== undefined || args.last_frame !== undefined)
          && (!Array.isArray(recordedIndices) || recordedIndices.length !== requestedStop - requestedFirst
            || !recordedIndices.every((frame, index) => frame === requestedFirst + index))
          ? 'The result source frame window disagrees with first_frame/last_frame requested by this call.' : null;
        const interpretationComplaint = windowComplaint ?? (
          projected.source.zReduction !== expectedZ
            ? 'The result Z reduction disagrees with the z value requested by this call.'
            : projected.source.axesOverride !== expectedAxes
              ? 'The result axes override disagrees with the axes value requested by this call.'
              : measurementContract !== undefined && measurementContract.markerMode !== resolvedMarkerMode
                ? 'The result tracking modality disagrees with marker_mode resolved by this call.'
              : measurementContract !== undefined && measurementContract.detectorMethod !== resolvedMethod
                ? 'The result detector disagrees with the detector resolved by this call.'
              : measurementContract !== undefined && measurementContract.coordinateSource !== resolvedCoordinateSource
                ? 'The result dynamics coordinate disagrees with coordinate_source requested by this call.'
              : measurementContract !== undefined && measurementContract.projection !== resolvedProjection
                ? 'The result dynamics projection disagrees with projection requested by this call.'
              : measurementContract !== undefined && measurementContract.orientationSource !== resolvedOrientationSource
                ? 'The result orientation authority disagrees with orientation_source resolved by this call.'
              : args.assay !== undefined && projected.qc.assay !== args.assay
                ? `The result records qc.assay ${JSON.stringify(projected.qc.assay ?? null)}, but this call requested assay "${args.assay}".`
              : analysisInputsComplaint(projected, detections?.sha256 ?? null,
                  roiPath === undefined ? args.roi?.length ?? 0 : null)
        );
        const origin = documentProvenance(document);
        if (origin.movieSha256) sourceMoviePaths.set(origin.movieSha256, movie.path);
        const complaint = substanceComplaint(document)
          ?? provenanceComplaint(origin.moviePath, movie.path, origin.movieSha256)
          ?? interpretationComplaint;
        if (complaint !== null) {
          const preserved = note(
            `A fresh result was written at ${shortPath(outputPath)}, but the connector rejected `
            + `it during post-write validation: ${complaint}`,
          );
          const structuredContent = mtrackTrackResultSchema.parse({
            ...base,
            status: 'failed',
            notes: [preserved],
          });
          return {
            isError: true,
            structuredContent,
            content: [{
              type: 'text',
              text: boundedLines([
                `A fresh result was written at ${outputPath}, but the connector rejected it `
                + `during post-write validation. The file was preserved; inspect it before `
                + `deciding whether to re-run. Reason: ${complaint}`
              ], 4000, 'Further validation details omitted; inspect the preserved result.'),
            }],
          };
        }
        marksResults.set(document.computedResultId, { path: outputPath, movieHash: origin.movieSha256 });
        const notes = [note(`Wrote ${shortPath(outputPath)} (${describeBytes(document.bytes)}).`)];

        // Whether the bundle arrived decides what the viewer can show, and it is
        // a separate question from whether tracking worked. The result is written
        // first, so none of the failures below is allowed to discard it — and
        // none of them is allowed to read as a viewer that is ready.
        let viewer: { handle: MtrackBundleHandle; buildId: string } | undefined;
        let viewerStatus: 'not_requested' | 'ready' | 'missing' | 'stale' | 'malformed' | 'unavailable';
        if (bundlePath === undefined) {
          viewerStatus = 'not_requested';
          notes.push(note(
            `No viewer_bundle_path was given, so no imagery was kept: mt_view on ${basename(outputPath)} will draw tracks over an empty layer. Re-run with viewer_bundle_path set to show them over the movie.`,
          ));
        } else if (verifyWrite(bundleBefore, bundlePath) !== 'written') {
          // Distinguish a missing bundle from a bundle the connector cannot open. Each
          // needs a different recovery.
          const present = existsSync(bundlePath);
          viewerStatus = present ? 'stale' : 'missing';
          notes.push(note(
            present
              ? `A file exists at ${shortPath(bundlePath)} but this run did not write it — it is unchanged from before the run, so it belongs to an earlier one. It is deliberately not being shown: a viewer of stale tracks over this movie is worse than no viewer. Tracking itself succeeded and the result above is real.`
              : `The run asked for a viewer bundle at ${shortPath(bundlePath)} and exited 0, but no such file exists. Tracking itself succeeded — the result above is real — but there is nothing to show over the movie.`,
          ));
        } else {
          // Report bundle-size limits separately from delivery failures. A smaller run can
          // resolve the former. A missing app build requires building the app.
          let bundleDocument: ParsedMtrackDocument | undefined;
          let readFailure: string | undefined;
          try {
            bundleDocument = readMtrackDocument(bundlePath, 'viewer_bundle_path', MTRACK_BUNDLE_SCHEMA);
          } catch (error) {
            readFailure = error instanceof Error ? error.message : 'unknown error';
          }
          if (bundleDocument === undefined) {
            viewerStatus = 'malformed';
            notes.push(note(
              `Tracking succeeded and ${shortPath(outputPath, 90)} is valid, but the viewer bundle at ${shortPath(bundlePath, 90)} could not be read, so no viewer was requested: ${readFailure}`,
            ));
            // The recovery depends on why it would not read, and "re-run smaller"
            // is only right for one of the reasons. Offering it for a wrong-schema
            // or truncated file sends the user to repeat an hour of work that was
            // never too big.
            notes.push(note(
              /\b(over the|limit|more than|nesting)\b/u.test(readFailure ?? '')
                ? 'The bundle is outside the connector\'s size limits. Re-run with max_frames set lower, or with omit_detections true. The numbers above stand either way.'
                : 'This does not look like a size problem, so re-running smaller may not help. Read the reason above: a bundle that will not parse points at a failure while it was being written, and one holding the wrong kind of document points at two outputs sharing a path. The numbers above stand either way, and mt_export_viewer on the result will still show the tracks without the movie behind them.',
            ));
          } else {
            // The two files are written separately, so before they are shown as a
            // pair they have to agree about what they describe. The movie digest
            // settles "same movie" and is already in both, so nothing is re-hashed.
            //
            // Same movie is not the same as same run: two analyses of one movie
            // with different parameters can share both the digest and a track
            // count. The result identity hashes every scientific field except
            // generated_at and the optional detections table, exactly as Python
            // does, so a pair must agree on that identity before it is shown.
            const resultOrigin = documentProvenance(document);
            const bundleOrigin = documentProvenance(bundleDocument);
            const differentMovie = resultOrigin.movieSha256 !== null && bundleOrigin.movieSha256 !== null
              && resultOrigin.movieSha256 !== bundleOrigin.movieSha256;
            const pairing = resultViewerPairing(document, bundleDocument);
            const differentAnalysis = pairing.kind === 'mismatch';
            if (differentMovie || differentAnalysis) {
              viewerStatus = 'stale';
              notes.push(note(
                differentMovie
                  ? `The bundle at ${shortPath(bundlePath, 90)} describes a different movie than the result does, so it is not being shown — an overlay of one movie's tracks on another's frames would be wrong in a way nobody could see. Check whether two runs are writing to these paths.`
                  : `The bundle at ${shortPath(bundlePath, 90)} has a different scientific result identity, so it is not from the same analysis and is not being shown. Showing one run's overlay beside another run's numbers would look entirely normal. Check whether two runs are writing to these paths.`,
              ));
            } else {
              try {
                const { buildId } = await viewerHtml();
                viewer = { handle: handleFor(bundleDocument), buildId };
                viewerStatus = 'ready';
                notes.push(note(
                  `Wrote ${shortPath(bundlePath, 90)} (${describeBytes(bundleDocument.bytes)}) and requested the viewer for it — the tracks play over the frames the analysis saw, which are the preprocessed ones when background subtraction or drift correction ran. Next, call mt_export_viewer with the bundle path and open the page it returns; that page does not need the app to mount. This reply cannot confirm a visible panel.`,
                ));
                if (pairing.kind === 'validated-strided-display') {
                  notes.push(note(
                    `The viewer bundle is a validated display derivative that keeps every ${pairing.frameStride}th source frame. Its adapted result_id differs intentionally, and params.viewer.source_result_id proves which full-resolution result it came from; curation remains disabled on the remapped timeline.`,
                  ));
                }
                if (!viewer.handle.hasMovie) {
                  notes.push(
                    'The bundle carries no frames, which means the run did not keep the movie. The overlay will be over an empty layer.',
                  );
                }
              } catch (error) {
                viewerStatus = 'unavailable';
                notes.push(note(
                  `Tracking succeeded and the bundle at ${shortPath(bundlePath, 90)} is valid, but this connector could not deliver it to the app: ${error instanceof Error ? error.message : 'unknown error'}`,
                ));
                notes.push(note(
                  `Nothing is wrong with the run or its output, so do not re-run it. Call mt_export_viewer on the bundle, which writes a self-contained HTML artifact and does not need the app to mount. If this persists, the connector's app build is missing — run "npm run build" in connector/ and reconnect it.`,
                ));
              }
            }
          }
        }
        // Some Claude Science call paths expose only text content. Keep the
        // operational viewer outcome there as well as in structuredContent;
        // otherwise a stale/missing/not-requested viewer is easy to mistake for
        // a successfully opened panel when the scientific summary itself is OK.
        // The first note only repeats the output path already in `finished`, and
        // the caveats are already rendered by summaryText below.

        notes.push(...caveatLines(projected));
        // The biology rows the reply leaves out (lifetime, length, density, new
        // comets, direction, speed by region), with their spreads and counts.
        const biology = readBiologyRows(biologyPath);
        const rowNotes: string[] = [];
        for (const row of biologyRowLines(biology?.table)) {
          const last = rowNotes.length - 1;
          if (last >= 0 && rowNotes[last]!.length + row.length + 1 <= MTRACK_LIMITS.maxNoteChars) rowNotes[last] += ` ${row}`;
          else rowNotes.push(`Every measurement: ${row}`.slice(0, MTRACK_LIMITS.maxNoteChars));
        }
        notes.splice(Math.max(0, MTRACK_LIMITS.maxNotes - rowNotes.length), 0, ...rowNotes);

        const structuredContent = mtrackTrackResultSchema.parse({
          ...base,
          status: 'ok',
          document: projected,
          measurementContract: projected.measurementContract,
          viewerStatus,
          ...(viewer
            ? { bundle: viewer.handle, runtimeBuildId: viewer.buildId, visibleMountConfirmed: false as const }
            : {}),
          notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
        });
        const csvWritten = csvBefore
          .filter(({ path, before }) => verifyWrite(before, path) === 'written')
          .map(({ path }) => path);
        // A ready viewer travels with the reply, so only a missing one needs a line.
        const viewerAndFiles = `${viewerStatus === 'stale' ? 'The viewer file belongs to another run, so it is not shown.' : viewerStatus === 'unavailable' ? 'The viewer could not be shown; the result file is complete.' : bundlePath === undefined ? NO_VIEWER_LINE : ''}\n\nFiles\n${[...new Set([outputPath, ...(bundlePath === undefined ? [] : [bundlePath]), ...csvWritten])].join('\n')}`;
        // The command line's short answer leads; the long summary is the fallback
        // for a run that printed none.
        // The reply's scope lines are short; the long region and detector sentences stay in notes and the result file.
        // Python's line 2 names the detector ("Spots from NAME, not mtrack's detector.").
        const scopeShort: string[] = [];
        if (roiPath !== undefined) imagejRoiLine(outcome.stdout);
        const fijiConversion = outcome.stdout.split('\n').find(line => line.startsWith('Read ImageJ Results. '));
        if (fijiConversion !== undefined) scopeShort.push(fijiConversion);
        const load = objectValue(objectValue(document.result.params)?.load);
        const opened = seriesSelectionLine(load?.series);
        const shortReply = trackReplyText(outcome.stdout, biology, viewerAndFiles, [
          opened,
          ...scopeShort,
          frameWindowLine(load),
        ].filter(line => line !== ''), viewerStatus === 'ready' && bundlePath !== undefined ? basename(bundlePath) : undefined);
        return {
          structuredContent,
          content: [
            {
              type: 'text',
              text: shortReply ?? `${summaryText(projected, { includeCaveats: true, short: true, biology: biologyTableLines(biologyPath) })}\n${opened ? opened + '\n' : ''}${markerGuessLine(document.result.params)}${uncalibratedSpeedLine(document.result)}${viewerAndFiles}`,
            },
            ...(viewer ? [viewerLink()] : []),
          ],
        };
      } catch (error) {
        if (
          outputPathForFailure !== undefined
          && outputBeforeForFailure !== undefined
          && verifyWrite(outputBeforeForFailure, outputPathForFailure) === 'written'
        ) {
          const reason = error instanceof Error && error.message.trim()
            ? error.message
            : 'the reply could not be validated';
          return failure(new Error(
            `A fresh result file was written at ${outputPathForFailure}, but the connector could `
            + `not validate or deliver a successful reply. The file was preserved; inspect it `
            + `before deciding whether to re-run. Reply failure: ${reason}`,
          ));
        }
        return failure(error);
      }
    })),
  );

  // --------------------------------------------------------------- mt_synth

  /**
   * Budget for the printed round-trip report, matching `text.ts`. The default
   * run prints about 5 kB and `strip_calibration` adds roughly 1.5 kB more, so
   * this is a ceiling rather than a routine cut.
   */
  const SYNTH_REPORT_MAX_CHARS = 9000;

  const synthInput = z.object({
    preset: z.enum(['realistic_tirf', 'easy', 'crowded', 'low_snr', 'drifting', 'bleaching'])
      .optional()
      .describe('Scenario. realistic_tirf (default): the working reference, rate usable with caveats about 5% below truth. "easy": sparse and bright. "crowded" and "low_snr" withhold the rate.'),
    output_dir: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute folder for the movie, its truth, the result and the viewer file. Omit for a private managed folder.'),
    seed: z.number().int().min(0).max(2_147_483_647).optional()
      .describe('Simulator seed; omit for the preset\'s own. A new seed is a different movie with a different truth, not a repeat measurement.'),
    snr: z.number().positive().max(1000).optional()
      .describe('Target peak signal-to-noise of the comets; the preset\'s value when omitted. The reply reports the SNR measured from the movie.'),
    n_microtubules: z.number().int().min(1).max(1000).optional()
      .describe('How many microtubules. Past about 60 in a 256 x 256 field, comets crowd closer than the linking distance (the crowded preset).'),
    pixel_size_um: z.number().positive().max(100).optional()
      .describe('Micrometres per pixel, written into the movie file so tracking reads it as metadata.'),
    frame_interval_s: z.number().positive().max(86_400).optional()
      .describe('Seconds between simulated frames, also written into the TIFF.'),
    track: z.boolean().optional()
      .describe('Track the movie and score it against its truth (default true). Set false only to get a movie and its truth for another tool.'),
    viewer_bundle: z.boolean().optional()
      .describe('Also write the viewer file with the frames, for mt_export_viewer (default true). It is the largest file written.'),
    strip_calibration: z.boolean().optional()
      .describe('Also track the movie uncalibrated, calibrated and with a doubled pixel size, to show why calibration matters. Costs three further tracking runs (four total).'),
    overwrite: z.boolean().optional()
      .describe('Allow replacing files already in output_dir. Defaults to false.'),
    timeout_s: z.number().int().min(10).max(3600).optional()
      .describe('Time limit in seconds.'),
  }).strict().superRefine((value, ctx) => {
    if (value.track === false && value.strip_calibration === true) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['strip_calibration'],
        message: 'strip_calibration runs three tracking comparisons and cannot be combined with track: false',
      });
    }
  });

  /**
   * Numbers a caller must not read past.
   *
   * Every rate the Python layer emits is already null when that run's QC
   * withheld it, so this only forwards. The one judgement here is that
   * `withheldBecause` travels beside the numbers rather than in a note: a note
   * is prose a model may summarise away, and this is the field that decides
   * whether any rate in the reply may be quoted at all.
   */
  function projectSynth(document: RoundtripDocument, folder: string) {
    const agreement = document.agreement;
    const truth = document.truth;
    const recovered = document.recovered;
    return {
      preset: document.preset,
      seed: document.seed,
      seedSource: document.seed_source,
      // synth.json names its files relative to its own folder; resolve them
      // there so the reply hands back absolute paths.
      moviePath: fileByKey(document, 'movie', folder),
      groundTruthPath: fileByKey(document, 'groundtruth', folder),
      resultPath: fileByKey(document, 'result', folder),
      viewerBundlePath: fileByKey(document, 'result_viewer', folder),
      uncalibratedMoviePath: fileByKey(document, 'movie_uncalibrated', folder),
      truth: {
        growthRateUmMin: {
          mean: truth.growth_rate_um_min.mean,
          sd: truth.growth_rate_um_min.sd,
          median: truth.growth_rate_um_min.median,
          n: truth.growth_rate_um_min.n,
          sem: truth.growth_rate_um_min.sem,
          source: truth.growth_rate_um_min.source ?? null,
        },
        nCometTracks: truth.n_comet_tracks,
        nMicrotubules: truth.n_microtubules,
        catastropheFreqPerMin: truth.catastrophe_freq_per_min,
      },
      ...(recovered && agreement
        ? {
            recovered: {
              growthRateUmMin: {
                mean: agreement.growth_rate_um_min.recovered.mean,
                sd: agreement.growth_rate_um_min.recovered.sd,
                median: agreement.growth_rate_um_min.recovered.median,
                n: agreement.growth_rate_um_min.recovered.n,
                sem: agreement.growth_rate_um_min.recovered.sem,
                source: agreement.growth_rate_um_min.recovered.source ?? null,
              },
              resultId: recovered.result_id,
              nDetections: recovered.n_detections,
              nTracks: recovered.n_tracks,
              nTracksAnalysed: recovered.n_tracks_analysed,
              medianSpeedUmMin: recovered.median_speed_um_min,
              cometDisappearanceFreqPerMin:
                agreement.catastrophe_per_min.recovered_comet_disappearances,
            },
            agreement: {
              growthRateDifferenceUmMin: agreement.growth_rate_um_min.difference_um_min,
              growthRateRelativeError: agreement.growth_rate_um_min.relative_error,
              differenceExceedsStandardError:
                agreement.growth_rate_um_min.difference_exceeds_standard_error,
              ksStatistic: agreement.growth_rate_um_min.ks_statistic,
              recall: agreement.detection.recall,
              precision: agreement.detection.precision,
              f1: agreement.detection.f1,
              localisationRmsePx: agreement.detection.localisation_rmse_px,
              trackPurity: agreement.tracking.track_purity,
              targetEffectiveness: agreement.tracking.target_effectiveness,
              withheldBecause: agreement.withheld_because,
            },
          }
        : {}),
      ...(document.calibration_experiment
        ? {
            calibrationStates: document.calibration_experiment.states.map(state => ({
              state: state.state,
              note: state.note,
              pixelSizeUm: state.pixel_size_um,
              frameIntervalS: state.frame_interval_s,
              medianSpeedUmMin: state.median_speed_um_min,
              withheldBecause: state.withheld_because,
              qcFlagCodes: state.qc_flag_codes,
            })),
          }
        : {}),
      ...(document.qc_flags ? { qcFlags: document.qc_flags } : {}),
    };
  }

  server.registerTool(
    'mt_synth',
    {
      title: 'Generate a movie with known truth, track it, and check the answer',
      description:
        `Use for "test it on a movie with a known answer": simulates a comet movie with known growth rates, tracks it and compares the measured rate with the truth, with no download. strip_calibration shows why calibration matters. A withheld rate is itself the result on that movie. One seed is one movie.`,
      inputSchema: synthInput,
      outputSchema: orStillRunning(mtrackSynthResultSchema),
      annotations: {
        title: 'Run the mtrack ground-truth round trip',
        readOnlyHint: false,
        // Same reasoning as mt_track: `overwrite: true` truncates whatever is at
        // the paths, and a static hint has to state the destructive case.
        destructiveHint: true,
        // A given preset, seed and set of overrides always produce the same
        // movie and the same numbers — but the run writes files, so a repeat
        // call without `overwrite` is refused rather than silently repeated.
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_synth', args, hostExtra, [], extra => timedWithProgress('mt_synth', extra, async () => {
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const overwrite = args.overwrite === true;
        let outputDir: string;
        if (args.output_dir === undefined) {
          outputDir = createOutputRunDirectory('synth');
        } else {
          const trimmed = args.output_dir.trim();
          if (!isAbsolute(trimmed)) {
            throw new Error(`output_dir must be an absolute path; received ${JSON.stringify(trimmed)}.`);
          }
          if (trimmed.includes('\0')) throw new Error('output_dir must not contain a NUL byte.');
          checkOutputDirectory(trimmed, 'output_dir');
          try {
            if (!existsSync(trimmed)) mkdirSync(trimmed, { recursive: true });
            outputDir = realpathSync(trimmed);
          } catch {
            throw new Error(`output_dir cannot be resolved or created: ${trimmed}. Choose a writable output folder.`);
          }
          if (!statSync(outputDir).isDirectory()) {
            throw new Error(`output_dir exists and is not a directory: ${outputDir}.`);
          }
        }

        // The Python round trip writes fixed names. Guard every possible leaf,
        // including the TIFF and the optional calibration comparison results;
        // otherwise a hard link at one of those names lets overwrite truncate
        // an unrelated file before the receipt can say what happened.
        const plannedOutputs: { path: string; label: string; extension: '.json' | '.tif'; schema?: string }[] = [
          { path: join(outputDir, 'movie.tif'), label: 'synth movie', extension: '.tif' },
          { path: join(outputDir, 'groundtruth.json'), label: 'synth ground truth', schema: 'mtrack.groundtruth.v1', extension: '.json' },
          { path: join(outputDir, 'synth.json'), label: 'synth receipt', schema: 'mtrack.synth.v1', extension: '.json' },
          ...(args.track === false
            ? []
            : [
                { path: join(outputDir, 'result.json'), label: 'synth result', schema: MTRACK_RESULT_SCHEMA, extension: '.json' as const },
                ...(args.viewer_bundle === false
                  ? []
                  : [{ path: join(outputDir, 'result.viewer.json'), label: 'synth viewer bundle', schema: 'mtrack.viewer.v1', extension: '.json' as const }]),
              ]),
          ...(args.strip_calibration === true
            ? [
                { path: join(outputDir, 'movie_uncalibrated.tif'), label: 'uncalibrated synth movie', extension: '.tif' as const },
                { path: join(outputDir, 'result_no_calibration.json'), label: 'uncalibrated synth result', schema: MTRACK_RESULT_SCHEMA, extension: '.json' as const },
                { path: join(outputDir, 'result_correct_calibration.json'), label: 'correct-calibration synth result', schema: MTRACK_RESULT_SCHEMA, extension: '.json' as const },
                { path: join(outputDir, 'result_wrong_pixel_size.json'), label: 'wrong-pixel-size synth result', schema: MTRACK_RESULT_SCHEMA, extension: '.json' as const },
              ]
            : []),
        ];
        const allowReplace = overwrite || args.output_dir === undefined;
        const guardedOutputs = plannedOutputs.map(entry => ({
          path: entry.extension === '.tif'
            ? assertWritableTiffPath(entry.path, entry.label, allowReplace)
            : assertWritableJsonPath(entry.path, entry.label, allowReplace, entry.schema!),
          label: entry.label,
        }));
        assertDistinctDestinations(guardedOutputs, []);

        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const argv = buildSynthArgv({
          outputDir,
          ...(args.preset === undefined ? {} : { preset: args.preset }),
          ...(args.seed === undefined ? {} : { seed: args.seed }),
          ...(args.snr === undefined ? {} : { snr: args.snr }),
          ...(args.n_microtubules === undefined ? {} : { nMicrotubules: args.n_microtubules }),
          ...(args.pixel_size_um === undefined ? {} : { pixelSizeUm: args.pixel_size_um }),
          ...(args.frame_interval_s === undefined ? {} : { frameIntervalS: args.frame_interval_s }),
          ...(args.track === undefined ? {} : { track: args.track }),
          ...(args.viewer_bundle === undefined ? {} : { viewerBundle: args.viewer_bundle }),
          ...(args.strip_calibration === undefined
            ? {}
            : { stripCalibration: args.strip_calibration }),
          // A managed directory is fresh, so nothing there can be clobbered and
          // the guard is only in the way. A caller-named one keeps its guard.
          ...(overwrite || args.output_dir === undefined ? { overwrite: true } : {}),
        });

        const receiptPath = join(outputDir, 'synth.json');
        const receiptBefore = fileStamp(receiptPath);
        const outcome = await runPython(interpreter.path, argv, {
          cwd: options.root,
          env: childEnvironment(options.root),
          timeoutMs,
          signal: extra.signal,
        });
        const stderrTail = diagnosticTail(outcome.stderr, 3500);
        const base = {
          schema: MTRACK_SYNTH_SCHEMA,
          interpreter: interpreter.path,
          outputDir,
          argv,
          exitCode: outcome.exitCode,
          signal: outcome.signal,
          timedOut: outcome.timedOut,
          durationMs: outcome.durationMs,
          stderrTail,
        };

        if (outcome.timedOut || outcome.exitCode !== 0) {
          const explanation = note(
            outcome.timedOut
              ? `The run exceeded ${Math.round(timeoutMs / 1000)} s and was terminated. The default preset simulates and tracks in a few seconds on an idle machine; strip_calibration costs four tracking runs instead of one. Raise timeout_s (connector maximum ${Math.round(MTRACK_LIMITS.maxTrackTimeoutMs / 1000)} s) or drop strip_calibration.`
              : outcome.stderr.includes('No module named mtrack')
                ? `The interpreter at ${interpreter.path} cannot import mtrack. Either pip-install the package into that environment or point MTRACK_PYTHONPATH at the repository's python/src directory.`
                : 'The run exited non-zero. The stderr tail above is the interpreter\'s own message; "unrecognized arguments" means the connector and the mtrack CLI disagree on a flag name and the connector needs updating.',
          );
          const structuredContent = mtrackSynthResultSchema.parse({
            ...base,
            status: 'failed',
            notes: [explanation],
          });
          const answer = pythonAnswer(outcome);
          const reply: CallToolResult = {
            isError: true,
            structuredContent,
            content: [{
              type: 'text',
              text: answer ?? pythonRefusal(outcome) ?? boundedLines([`mtrack synth ${outcome.timedOut ? `timed out after ${Math.round(outcome.durationMs / 1000)} s` : `exited with code ${outcome.exitCode}`}.`, ...stderrTail.split('\n')], 4000, 'Further diagnostics omitted.'),
            }],
          };
          if (answer !== null) answerReplies.add(reply);
          return reply;
        }

        if (verifyWrite(receiptBefore, receiptPath) !== 'written') {
          const explanation = note(
            existsSync(receiptPath)
              ? `A synth receipt exists at ${shortPath(receiptPath)} but this run did not write it, so it belongs to an earlier one. Nothing from it is being reported.`
              : `The run exited 0 and wrote no receipt at ${shortPath(receiptPath)}. Treat this as a failure, not a successful run with a missing file.`,
          );
          const structuredContent = mtrackSynthResultSchema.parse({
            ...base,
            status: 'failed',
            notes: [explanation],
          });
          return { isError: true, structuredContent, content: [{ type: 'text', text: explanation }] };
        }

        const receipt = readRoundtripDocument(receiptPath);
        const projected = projectSynth(receipt.document, dirname(receipt.path));
        // The receipt carries the round trip; the trust lines come from the
        // tracked result itself, the one block every surface reads.
        let trust: MtrackTrust | null = null;
        let trustUnread: string | null = null;
        let calibrationLine: string | null = null;
        if (projected.resultPath !== undefined) {
          try {
            const tracked = readMtrackDocument(projected.resultPath, 'synth result', MTRACK_RESULT_SCHEMA);
            trust = projectTrust(tracked.result['qc']);
            const source = projectDocument(tracked).source;
            calibrationLine = `Calibration: ${source.pixelSizeUm ?? 'unknown'} µm/px (${source.pixelSizeCalibrationSource ?? source.calibrationSource ?? 'unrecorded'}), ${source.frameIntervalS ?? 'unknown'} s/frame (${source.frameIntervalCalibrationSource ?? source.calibrationSource ?? 'unrecorded'}).`;
          } catch (error) {
            trustUnread = error instanceof Error ? error.message : 'the result could not be read';
          }
        }
        const notes = [
          note(
            `Wrote ${receipt.document.files.length} files under ${shortPath(outputDir)}, including the movie itself — the same .tif can be handed to mt_track or mt_kymograph, and it carries its calibration in the TIFF exactly as a microscope file would.`,
          ),
          note(
            `This is one simulated movie at seed ${receipt.document.seed} (${receipt.document.seed_source}). Its truth is a property of that seed: another seed is another movie, not a second measurement of this one.`,
          ),
        ];
        if (projected.agreement?.withheldBecause.length) {
          notes.push(note(
            `No rate is reported from this run: ${projected.agreement.withheldBecause.join(' ')} Every rate field is null and that refusal is the result — do not reach past it for a number.`,
          ));
        } else if (projected.agreement && projected.truth.growthRateUmMin.sem !== null) {
          notes.push(note(
            `The standard error on the truth mean is ${projected.truth.growthRateUmMin.sem.toFixed(2)} µm/min over ${projected.truth.growthRateUmMin.n} growth episodes. A truth-versus-recovered difference smaller than that is what one field of view cannot resolve, not evidence of accuracy.`,
          ));
        }
        if (projected.calibrationStates) {
          const wrong = receipt.document.calibration_experiment?.wrong_over_correct;
          notes.push(note(
            `The calibration experiment tracked one movie three times. ${
              wrong
                ? `A pixel size twice the true one returned ${wrong.toFixed(2)}x the correct rate`
                : 'The wrong-pixel-size state is in calibrationStates'
            }, and ${
              receipt.document.calibration_experiment?.flags_identical_to_correct
                ? 'raised exactly the same QC flags as the correct run — nothing fired, and nothing could, because no measurement inside an image carries a length scale.'
                : 'raised a different flag set from the correct run; read the codes, because those flags are about linking rather than about calibration and a smaller error would pass silently.'
            }`,
          ));
        }

        if (trustUnread !== null) {
          notes.push(note(`The trust lines could not be read from the tracked result, so no rate in this reply has a trust status: ${trustUnread}`));
        }
        // A full flag message can state a withheld number, so with a withheld
        // or unmeasured rate each flag is its opening sentence, as the
        // command line prints it (Python's report already is).
        const shortenFlags = trustUnread !== null || flagsShortenedBy(trust);
        const shownFlags = shortenFlags
          ? projected.qcFlags?.map(flag => ({ ...flag, message: flagOpening(flag.message) }))
          : projected.qcFlags;
        const flagsSentence = shortenFlags && shownFlags?.length
          ? flagOpeningsSentence(projected.resultPath ?? receipt.path)
          : null;
        if (flagsSentence !== null) notes.push(note(flagsSentence));
        const structuredContent = mtrackSynthResultSchema.parse({
          ...base,
          status: 'ok',
          receiptPath: receipt.path,
          ...projected,
          ...(shownFlags === undefined ? {} : { qcFlags: shownFlags }),
          ...(projected.resultPath === undefined || trustUnread !== null ? {} : { trust }),
          notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
        });
        // Line 1 is what the caller made the movie for: the measured rate beside the simulated truth.
        const truth = projected.truth.growthRateUmMin;
        const truthText = truth.median === null ? 'the simulated truth is unavailable'
          : `the simulated truth is ${shortNumber(truth.median)} µm/min (${truth.n ?? '?'} growth episodes)`;
        const trustHead = projected.resultPath === undefined
          ? [`Growth rate not measured: simulation only; ${truthText}.`]
          : trustUnread !== null
            ? [`Growth rate withheld: the saved result could not be validated; ${truthText}.`]
            : trust === null
              ? [PREDATES_TRUST_SENTENCE, `${truthText[0]!.toUpperCase()}${truthText.slice(1)}.`]
              // The event rate and its caveats stay in the result file the reply lists (and in mt_summarize).
              // The measured rate, then the truth (the seed is in structuredContent); a rate
              // sentence over 20 words breaks at its first clause.
              : [`${sentencesOfTwenty(growthLine(trust.growth_rate))} ${truthText[0]!.toUpperCase()}${truthText.slice(1)}.`];
        const agreement = projected.agreement;
        const share = (value: number | null | undefined) => (typeof value === 'number' ? `${Math.round(100 * value)}%` : 'unrecorded');
        const lines = [...trustHead,
          ...(agreement === undefined || agreement.recall === null || agreement.recall === undefined ? []
            // Track points are scored here; mt_compare with the truth file scores every detected spot.
            : [`Tracked spots: ${share(agreement.recall)} of simulated comets found, ${share(agreement.precision)} real; tracks ${share(agreement.trackPurity)} pure.`]),
          ...(calibrationLine === null || /\(metadata\).*\(metadata\)/u.test(calibrationLine) ? [] : [calibrationLine]),
          ...(projected.calibrationStates ? ['Calibration comparison: three further runs (four total), using absent, correct and doubled pixel size.'] : []),
          ...(trustUnread === null ? [] : (shownFlags ?? []).map(flag => flagOpening(flag.message))),
          projected.resultPath === undefined
            // A movie made for another tool: how to score that tool on it.
            ? `Next, to test another detector: track its spots on ${join(outputDir, 'movie.tif')} with mt_track (detections_path), and the movie alone; then run mt_compare on both with ${join(outputDir, 'groundtruth.json')}.`
            : 'Next: simulate another seed; one movie is one field of view.',
          '', 'Files', ...new Set([...receipt.document.files.map(file => resolve(outputDir, file.path)), receipt.path]),
        ];
        return { structuredContent, content: [{ type: 'text', text: boundedLines(lines, SYNTH_REPORT_MAX_CHARS) }] };

      } catch (error) {
        return failure(error);
      }
    })),
  );

  /** A line over 20 words as two sentences, broken at its first "; ". */
  function sentencesOfTwenty(line: string): string {
    const cut = line.indexOf('; ');
    if (line.split(/\s+/u).length <= 20 || cut < 0) return line;
    const rest = line.slice(cut + 2);
    return `${line.slice(0, cut)}. ${rest.charAt(0).toUpperCase()}${rest.slice(1)}`;
  }

  // ---------------------------------------------------------- mt_kymograph

  const kymographInput = z.object({
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute source movie path. Same formats as mt_track.'),
    output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Kymograph .json output path. Omit for a private folder.'),
    mode: z.enum(['line', 'track', 'auto'])
      .describe('Sample given lines, follow a comet, or propose lines on bright ridges or busy comet routes.'),
    lines_yx: z.array(
      z.array(z.tuple([
        z.number().finite().nonnegative().max(1_000_000),
        z.number().finite().nonnegative().max(1_000_000),
      ])).min(2).max(MTRACK_LIMITS.maxKymographVerticesPerRoi),
    ).min(1).max(MTRACK_LIMITS.maxKymographRois).optional()
      .describe('1–8 lines in [y, x] from top left on the square-pixel grid after resampling. First point is left on the plot.'),
    mark_name: z.string().min(1).max(64)
      .refine(name => !/[\s·\p{Cc}\p{Cf}\p{Cs}]/u.test(name), 'Use a single mark name.')
      .optional().describe('Mark name for a person’s accepted line.'),
    roi_file: imagejRoiInput.describe('Absolute Fiji line .roi or RoiSet.zip path. Replaces lines_yx in line mode.'),
    result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe("This movie’s mt_track result. Required in track mode. With it, auto follows comets and line mode counts comets along each line."),
    calibration_result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Result supplying the calibration values, as returned by mt_marks.'),
    track_ids: z.array(z.number().int().nonnegative()).min(1).max(8).optional()
      .describe('Track mode: 1–8 IDs. By default, picks one long, straight, moving track and lists three others in the summary.'),
    n_lines: z.number().int().min(1).max(MTRACK_LIMITS.maxKymographRois).optional()
      .describe('Auto mode line count, busiest first. Default 5.'),
    marker_mode: z.enum(['lattice', 'labelled_tip', 'comet', 'unknown']).optional()
      .describe('Fluorescent marker. Defaults to the tracked marker with result_path. Comets show growth only. Disappearance cannot establish shrinkage.'),
    end: z.enum(['plus', 'minus', 'unknown']).optional()
      .describe('Known microtubule end marked by fluorescence.'),
    growth_direction: z.enum(['start_to_end', 'end_to_start', 'unknown']).optional()
      .describe('Biological growth direction along the ROI. Line order gives no direction by itself.'),
    pixel_size_um: z.number().positive().finite().max(100).optional()
      .describe('µm per pixel. Omit if unknown. Rates require both calibrations from metadata or the user.'),
    frame_interval_s: z.number().positive().finite().max(86_400).optional()
      .describe('Frame interval in seconds. Omit if unknown.'),
    channel: z.number().int().min(0).max(64).optional().describe('Zero-based sampling channel. Default 0.'),
    series: seriesInput,
    z: zReductionInput.optional()
      .describe('Zero-based plane, max (default) or mean. Track mode: z and axes must match the result.'),
    axes: stackAxesInput.optional()
      .describe('Axis override for mislabelled files, e.g. TZYX or TYXC (colour).'),
    width_px: z.number().positive().finite().max(4096).optional()
      .describe('Strip width in pixels. Defaults to the Fiji line stroke, otherwise 3.'),
    step_px: z.number().positive().finite().max(4096).optional()
      .describe('Sample spacing along the ROI in pixels.'),
    interpolation: z.enum(['nearest', 'linear', 'cubic']).optional()
      .describe('Spatial sampling interpolation.'),
    reduce: z.enum(['mean', 'max', 'sum']).optional()
      .describe('Reduction across the sampling strip.'),
    projection: z.enum(['max', 'mean', 'std', 'sum']).optional()
      .describe('Time projection behind ROI overlays.'),
    curved: z.boolean().optional()
      .describe('Track mode: follow a smoothed track. Default is the straight principal axis.'),
    follow_process: z.boolean().optional()
      .describe('Line mode: follow the process between points. Two endpoints suffice.'),
    auto_straight: z.boolean().optional()
      .describe('Auto mode: use straight chords. Default follows curved ridges.'),
    max_frames: z.number().int().positive().max(100_000).optional()
      .describe('First N frames only. Start small on unfamiliar movies.'),
    overwrite: z.boolean().optional()
      .describe('Replace output_path if present. Default false.'),
    timeout_s: z.number().int().min(10).max(3600).optional()
      .describe('Time limit in seconds.'),
  }).strict().superRefine((value, context) => {
    const issue = (path: string, message: string): void => {
      context.addIssue({ code: 'custom', path: [path], message });
    };
    if (value.calibration_result_path !== undefined
        && (value.mode !== 'line' || (value.pixel_size_um === undefined && value.frame_interval_s === undefined))) {
      issue('calibration_result_path', 'In line mode, supply the calibration values taken from this result.');
    }
    if (value.roi_file !== undefined && (value.mode !== 'line' || value.lines_yx !== undefined)) {
      issue('roi_file', 'roi_file requires line mode and replaces lines_yx.');
    }
    if (value.mark_name !== undefined && (value.mode !== 'line' || value.lines_yx?.length !== 1)) {
      issue('mark_name', 'mark_name requires a single line in lines_yx.');
    }
    if (value.mode === 'line') {
      if (value.lines_yx === undefined && value.roi_file === undefined) {
        issue('lines_yx', 'Line mode needs lines_yx or roi_file.');
      }
      if (value.track_ids !== undefined) issue('track_ids', 'track_ids is valid only in track mode.');
      if (value.n_lines !== undefined) issue('n_lines', 'n_lines is valid only in auto mode.');
      if (value.curved !== undefined) issue('curved', 'curved is valid only in track mode.');
      if (value.auto_straight !== undefined) issue('auto_straight', 'auto_straight is valid only in auto mode.');
    } else if (value.mode === 'track') {
      if (value.follow_process !== undefined) issue('follow_process', 'follow_process is valid only in line mode.');
      if (value.result_path === undefined) issue('result_path', 'result_path is required in track mode.');
      if (value.lines_yx !== undefined) issue('lines_yx', 'lines_yx is valid only in line mode.');
      if (value.n_lines !== undefined) issue('n_lines', 'n_lines is valid only in auto mode.');
      if (value.auto_straight !== undefined) issue('auto_straight', 'auto_straight is valid only in auto mode.');
    } else {
      if (value.lines_yx !== undefined) issue('lines_yx', 'lines_yx is valid only in line mode.');
      if (value.track_ids !== undefined) issue('track_ids', 'track_ids is valid only in track mode.');
      if (value.curved !== undefined) issue('curved', 'curved is valid only in track mode.');
      if (value.follow_process !== undefined) issue('follow_process', 'follow_process is valid only in line mode.');
      if (value.growth_direction !== undefined) {
        issue(
          'growth_direction',
          'growth_direction is not accepted in auto mode; review each proposed ROI direction in the artifact.',
        );
      }
    }
    if (value.track_ids !== undefined && new Set(value.track_ids).size !== value.track_ids.length) {
      issue('track_ids', 'track_ids must not contain duplicates.');
    }
  });

  server.registerTool(
    'mt_kymograph',
    {
      title: 'Sample movie intensity along line ROIs',
      description:
        'Use for a kymograph along a given line, a comet track, or proposed lines. Returns streak measurements, pictures, and the review page path.',
      inputSchema: kymographInput,
      outputSchema: orStillRunning(mtrackKymographResultSchema),
      annotations: {
        title: 'Build a kymograph artifact',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    // Behind the job helper: the same call twice is one job, as for mt_track.
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_kymograph', args, hostExtra, [args.movie_path, args.result_path, args.calibration_result_path, args.roi_file], extra => timedWithProgress('mt_kymograph', extra, async () => {
      let outputPathForFailure: string | undefined;
      let outputBeforeForFailure: FileStamp | null | undefined;
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const movie = describeMovie(args.movie_path);
        const roiPath = imagejRoiPath(args.roi_file);
        const requestedAxes = args.axes?.toUpperCase();
        const overwrite = args.overwrite === true;
        const managedDirectory = args.output_path === undefined
          ? createOutputRunDirectory('kymograph')
          : undefined;
        const outputPath = assertWritableJsonPath(
          args.output_path ?? join(managedDirectory!, 'kymograph.json'),
          'output_path',
          managedDirectory === undefined && overwrite,
          'mtrack.kymograph.v1',
        );
        outputPathForFailure = outputPath;

        let resultPath: string | undefined;
        let resultIdentity: string | undefined;
        let resultDocument: ParsedMtrackDocument | undefined;
        if (args.result_path !== undefined) {
          const resolvedResult = resolveExistingFile(args.result_path, 'result_path');
          resultPath = resolvedResult.path;
          resultDocument = readMtrackDocument(resultPath, 'result_path', MTRACK_RESULT_SCHEMA);
          resultIdentity = resultDocument.computedResultId;
          const origin = documentProvenance(resultDocument);
          const complaint = provenanceComplaint(
            origin.moviePath,
            movie.path,
            origin.movieSha256,
          );
          if (complaint !== null) {
            throw new Error(
              `Track-mode result/movie provenance check failed: ${complaint}`,
            );
          }
          const source = objectValue(resultDocument.result['source']);
          if (source === null
              || !Object.hasOwn(source, 'z_reduction')
              || !Object.hasOwn(source, 'axes_override')) {
            throw new Error(
              'Track mode requires result.source.z_reduction and '
              + 'result.source.axes_override. This result predates that source '
              + 'provenance; rerun tracking before deriving a kymograph from it.',
            );
          }
          const expectedZ = args.z ?? 'max';
          if (source['z_reduction'] !== expectedZ) {
            throw new Error(
              'Track mode requires z to match result.source.z_reduction. '
              + `Requested ${JSON.stringify(expectedZ)}; the result records `
              + `${JSON.stringify(source['z_reduction'])}.`,
            );
          }
          const expectedAxes = requestedAxes ?? null;
          if (source['axes_override'] !== expectedAxes) {
            throw new Error(
              'Track mode requires axes to match result.source.axes_override. '
              + `Requested ${JSON.stringify(expectedAxes)}; the result records `
              + `${JSON.stringify(source['axes_override'])}.`,
            );
          }
        }
        const calibrationResult = args.calibration_result_path === undefined
          ? undefined : resolveExistingFile(args.calibration_result_path, 'calibration_result_path').path;
        const calibrationBefore = calibrationResult === undefined ? null : fileStamp(calibrationResult);
        const calibrationSource = calibrationResult === undefined ? null : objectValue(
          ((calibrationResult === resultPath ? resultDocument : undefined)
            ?? readMtrackDocument(calibrationResult, 'calibration_result_path', MTRACK_RESULT_SCHEMA)).result.source,
        );
        const protectedInputs = [
          { path: movie.path, label: 'the movie' },
          ...(resultPath === undefined ? [] : [{ path: resultPath, label: 'result_path' }]),
          ...(calibrationResult === undefined ? [] : [{ path: calibrationResult, label: 'calibration_result_path' }]),
          ...(roiPath === undefined ? [] : [{ path: roiPath, label: 'roi_file' }]),
        ];
        assertDistinctDestinations(
          [{ path: outputPath, label: 'output_path' }],
          protectedInputs,
        );
        if (resultPath !== undefined && sameFile(resultPath, movie.path)) {
          throw new Error('result_path and movie_path are the same file; track mode needs one JSON result and one movie.');
        }

        // The picture of every line sits beside the record: NAME.lines.png.
        const overviewPath = assertWritablePath(
          outputPath.replace(/\.json$/iu, '') + '.lines.png', 'the lines picture',
          managedDirectory === undefined && overwrite, '.png', { format: 'png', description: 'a picture' },
        );
        assertDistinctDestinations([{ path: overviewPath, label: 'the lines picture' }], protectedInputs);
        // The kymograph itself, every measured streak drawn on it: NAME.png.
        const picturePath = assertWritablePath(
          outputPath.replace(/\.json$/iu, '') + '.png', 'the kymograph picture',
          managedDirectory === undefined && overwrite, '.png', { format: 'png', description: 'a picture' },
        );
        assertDistinctDestinations([{ path: picturePath, label: 'the kymograph picture' }], protectedInputs);
        // The page sits beside the record too, NAME.html, and the reply names it:
        // attached, it made a 1 MB reply on the control neuron.
        const htmlOutputPath = assertWritableHtmlPath(
          outputPath.replace(/\.json$/iu, '') + '.html', 'the kymograph page', managedDirectory === undefined && overwrite,
        );
        assertDistinctDestinations([{ path: htmlOutputPath, label: 'the kymograph page' }], protectedInputs);
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const argv = buildKymographArgv({
          moviePath: movie.path,
          outputPath,
          htmlOutputPath,
          mode: args.mode,
          ...(args.lines_yx === undefined ? {} : { linesYx: args.lines_yx }),
          ...(roiPath === undefined ? {} : { roiFile: roiPath }),
          ...(args.mode === 'line' ? { lineReviewStatus: args.mark_name === undefined ? 'proposed' : 'accepted' } : {}),
          ...(resultPath === undefined ? {} : { resultPath }),
          ...(calibrationResult === undefined ? {} : { calibrationResultPath: calibrationResult }),
          ...(args.track_ids === undefined ? {} : { trackIds: args.track_ids }),
          ...(args.n_lines === undefined ? {} : { nLines: args.n_lines }),
          ...(args.marker_mode === undefined ? {} : { markerMode: args.marker_mode }),
          ...(args.end === undefined ? {} : { end: args.end }),
          ...(args.growth_direction === undefined ? {} : { growthDirection: args.growth_direction }),
          ...(args.pixel_size_um === undefined ? {} : { pixelSizeUm: args.pixel_size_um }),
          ...(args.frame_interval_s === undefined ? {} : { frameIntervalS: args.frame_interval_s }),
          ...(args.channel === undefined ? {} : { channel: args.channel }),
          ...(args.series === undefined ? {} : { series: args.series }),
          ...(args.z === undefined ? {} : { z: args.z }),
          ...(requestedAxes === undefined ? {} : { axes: requestedAxes }),
          ...(args.width_px === undefined ? {} : { widthPx: args.width_px }),
          ...(args.step_px === undefined ? {} : { stepPx: args.step_px }),
          ...(args.interpolation === undefined ? {} : { interpolation: args.interpolation }),
          ...(args.reduce === undefined ? {} : { reduce: args.reduce }),
          ...(args.projection === undefined ? {} : { projection: args.projection }),
          ...(args.curved === undefined ? {} : { curved: args.curved }),
          ...(args.auto_straight === undefined ? {} : { autoStraight: args.auto_straight }),
          ...(args.max_frames === undefined ? {} : { maxFrames: args.max_frames }),
          overviewOutputPath: overviewPath,
          pictureOutputPath: picturePath,
          ...(args.follow_process === true ? { followProcess: true } : {}),
          overwrite,
        });

        const outputBefore = fileStamp(outputPath);
        outputBeforeForFailure = outputBefore;
        const movieBefore = fileStamp(movie.path);
        const resultBefore = resultPath === undefined ? null : fileStamp(resultPath);
        const roiBefore = roiPath === undefined ? null : fileStamp(roiPath);
        const outcome = await runPython(interpreter.path, argv, {
          cwd: options.root,
          env: {
            ...childEnvironment(options.root),
            ...(args.mark_name === undefined ? {} : { MTRACK_KYMOGRAPH_MARK_NAME: args.mark_name }),
          },
          timeoutMs,
          signal: extra.signal,
        });
        const inputChanged = (before: FileStamp | null, path: string): boolean => (
          fileChangedSince(before, path)
        );
        if (inputChanged(movieBefore, movie.path)) {
          throw new Error('The source movie changed during kymograph sampling. Do not use this output.');
        }
        if (resultPath !== undefined && inputChanged(resultBefore, resultPath)) {
          throw new Error('The tracking result changed during kymograph sampling. Do not use this output.');
        }
        if (calibrationResult !== undefined && inputChanged(calibrationBefore, calibrationResult)) {
          throw new Error('The calibration result changed during kymograph sampling. Do not use this output.');
        }
        if (roiPath !== undefined && inputChanged(roiBefore, roiPath)) {
          throw new Error('roi_file changed during kymograph sampling. Rerun with a stable ROI file.');
        }
        if (outcome.timedOut) {
          throw new Error(
            `mtrack kymograph exceeded ${Math.round(timeoutMs / 1000)} s and was terminated. `
            + `Use max_frames or fewer ROIs first.\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          // Exit 2 is a refusal Python worded for the person: that sentence alone.
          const refusal = pythonRefusal(outcome);
          if (refusal !== null) throw new Error(refusal);
          throw new Error(
            `mtrack kymograph exited with code ${outcome.exitCode}`
            + `${outcome.signal ? ` (signal ${outcome.signal})` : ''}.\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        if (verifyWrite(outputBefore, outputPath) !== 'written') {
          throw new Error(
            `mtrack kymograph exited 0 but did not write a fresh record at ${shortPath(outputPath)}.`,
          );
        }

        const parsed = readKymographRecord(outputPath);
        const record = parsed.record;
        const roiRead = roiPath === undefined ? [] : [imagejRoiLine(outcome.stdout)];
        const roiWidth = outcome.stdout.split('\n').find(line => line.startsWith('Sampled 3 px wide.'));
        if (
          (record.source.path !== null && !sameFile(record.source.path, movie.path))
          || (record.source.path === null && record.source.sha256 === null)
        ) {
          throw new Error('The kymograph record does not identify the movie supplied to this call.');
        }
        const expectedZ = args.z ?? 'max';
        const expectedAxes = requestedAxes ?? null;
        if (record.source.z_reduction !== expectedZ) {
          throw new Error('The kymograph record Z reduction disagrees with the requested z value.');
        }
        if (record.source.axes_override !== expectedAxes) {
          throw new Error('The kymograph record axes override disagrees with the requested axes value.');
        }
        if (record.params.roi_mode !== args.mode) {
          throw new Error('The kymograph record ROI mode disagrees with the requested mode.');
        }
        if (record.rois[0]?.mark_name !== args.mark_name) {
          throw new Error('The kymograph record does not preserve the requested mark_name.');
        }
        if (args.mark_name !== undefined && record.rois[0]?.review_status !== 'accepted') {
          throw new Error('The kymograph did not keep the marked line as accepted.');
        }
        if (args.mode === 'line' && roiPath === undefined) {
          const requestedLines = args.lines_yx ?? [];
          if (record.rois.length !== requestedLines.length) {
            throw new Error('Line mode did not write exactly one ROI for each requested polyline.');
          }
          // A line that follows the process keeps its two ends; its middle bends.
          for (const [index, requested] of (args.follow_process === true ? [] : requestedLines.entries())) {
            const written = record.rois[index]?.vertices_yx;
            if (written === undefined
                || written.length !== requested.length
                || requested.some(([y, x], vertexIndex) => (
                  written[vertexIndex]?.[0] !== y || written[vertexIndex]?.[1] !== x
                ))) {
              throw new Error(`Line-mode ROI ${index + 1} does not preserve its requested vertices.`);
            }
          }
        }
        if (args.mode === 'track') {
          const selection = record.params.roi_selection;
          if (selection.mode !== 'track') {
            throw new Error('The kymograph record has no track-mode ROI selection provenance.');
          }
          if (selection.source_result_id !== resultIdentity) {
            throw new Error('The kymograph record source_result_id disagrees with result_path.');
          }
          // The record keeps only the result's file name, so a shared kymograph
          // carries no folder names; source_result_id above binds the content.
          // A record from an mtrack that still wrote the whole path names the
          // same file, so compare file names on both sides.
          if (selection.source_result_path === null
              || resultPath === undefined
              || basename(selection.source_result_path) !== basename(resultPath)) {
            throw new Error('The kymograph record source_result_path does not name the file at result_path.');
          }
          const expectedGeometry = args.curved === true ? 'smoothed_track_path' : 'track_shape';
          if (selection.geometry !== expectedGeometry) {
            throw new Error('The kymograph record geometry disagrees with the requested curved option.');
          }
          const requested = [...(args.track_ids ?? [])].sort((left, right) => left - right);
          const written = [...selection.track_ids].sort((left, right) => left - right);
          if (args.track_ids === undefined) {
            // mtrack picked the track: the record names one, and says it picked it.
            if (written.length !== 1 || record.auto_measurements?.track_choice?.track_id !== written[0]) {
              throw new Error('The kymograph record does not name the track mtrack picked.');
            }
          } else if (requested.length !== written.length
              || requested.some((value, index) => value !== written[index])) {
            throw new Error('The kymograph record does not contain exactly the requested track_ids.');
          }
        }
        if (args.mode === 'auto' && args.n_lines !== undefined) {
          const selection = record.params.roi_selection;
          if (selection.mode !== 'auto' || selection.n_lines_requested !== args.n_lines) {
            throw new Error('The kymograph record n_lines_requested disagrees with n_lines.');
          }
        }
        if (args.mode === 'auto') {
          const selection = record.params.roi_selection;
          if (selection.mode !== 'auto'
              || selection.straight !== (args.auto_straight === true)) {
            throw new Error('The kymograph record geometry disagrees with the requested auto_straight option.');
          }
        }
        if (args.marker_mode !== undefined && record.observation.marker_mode !== args.marker_mode) {
          throw new Error('The kymograph record marker mode disagrees with the requested marker_mode.');
        }
        if (args.end !== undefined && record.observation.end !== args.end) {
          throw new Error('The kymograph record end disagrees with the requested end.');
        }
        if (args.growth_direction !== undefined
            && record.rois.some(roi => roi.growth_direction !== args.growth_direction)) {
          throw new Error('A kymograph ROI growth direction disagrees with the requested growth_direction.');
        }
        if (args.channel !== undefined && record.source.channel !== args.channel) {
          throw new Error('The kymograph record channel disagrees with the requested channel.');
        }
        if (args.pixel_size_um !== undefined && (
          record.source.pixel_size_um !== args.pixel_size_um
          || record.source.pixel_size_calibration_source !== (calibrationSource === null ? 'user'
            : calibrationSource.pixel_size_calibration_source ?? calibrationSource.calibration_source)
        )) {
          throw new Error('The kymograph record did not preserve the supplied pixel_size_um and provenance.');
        }
        if (args.frame_interval_s !== undefined && (
          record.source.frame_interval_s !== args.frame_interval_s
          || record.source.frame_interval_calibration_source !== (calibrationSource === null ? 'user'
            : calibrationSource.frame_interval_calibration_source ?? calibrationSource.calibration_source)
        )) {
          throw new Error('The kymograph record did not preserve the supplied frame_interval_s and provenance.');
        }
        if (args.max_frames !== undefined && record.rois.some(roi => (
          roi.sampling.frame_indices.length > args.max_frames!
          || roi.sampling.frame_indices.at(-1)! >= args.max_frames!
        ))) {
          throw new Error(
            'The kymograph record sampled a loaded-view frame outside the first max_frames entries.',
          );
        }
        if (args.width_px !== undefined && record.params.width_px !== args.width_px) {
          throw new Error('The kymograph record width disagrees with the requested width_px.');
        }
        if (args.step_px !== undefined && record.params.step_px !== args.step_px) {
          throw new Error('The kymograph record step disagrees with the requested step_px.');
        }
        if (args.interpolation !== undefined && record.params.interpolation !== args.interpolation) {
          throw new Error('The kymograph record interpolation disagrees with the requested interpolation.');
        }
        if (args.reduce !== undefined && record.params.reduce !== args.reduce) {
          throw new Error('The kymograph record reducer disagrees with the requested reduce.');
        }
        if (args.projection !== undefined && record.params.projection !== args.projection) {
          throw new Error('The kymograph record projection disagrees with the requested projection.');
        }
        let artifact: ReturnType<typeof readKymographHtml>;
        try {
          artifact = readKymographHtml(htmlOutputPath, record.kymograph_id);
        } catch (error) {
          const reason = error instanceof Error && error.message.trim()
            ? error.message
            : 'The generated HTML artifact could not be read.';
          const sizeFailure = /\bartifact limit\b/iu.test(reason);
          // A page that failed its checks does not stay beside the record.
          rmSync(htmlOutputPath, { force: true });
          throw new Error(
            `The kymograph record was written, validated, and preserved at ${outputPath} `
            + `(${describeBytes(parsed.bytes)}, ${record.kymograph_id}). `
            + `The HTML artifact could not be returned: ${reason} `
            + (
              sizeFailure
                ? 'The preserved record remains usable. To avoid resampling, load it in a visible '
                  + 'Python cell with mtrack.read_kymograph_document(record_path), then write HTML '
                  + 'directly with mtrack.write_kymograph_html(record, artifact_path). To retry '
                  + 'the page, use fewer or shorter ROIs or lower max_frames, or restart '
                  + 'the connector with MTRACK_MAX_ARTIFACT_BYTES increased (maximum 64 MiB).'
                : 'The preserved record remains usable through '
                  + 'mtrack.read_kymograph_document(record_path). Fix the HTML validation error '
                  + 'above before retrying; do not delete or overwrite the record.'
            ),
          );
        }
        // The reply names the page file; its size and digest are the file's own.
        const rawName = basename(outputPath).replace(/\.json$/iu, '');
        const safeName = rawName.replace(/[^a-zA-Z0-9._-]+/gu, '-').replace(/^-+|-+$/gu, '')
          .slice(0, 140) || 'mtrack-kymograph';
        const filename = `${safeName}.html`;
        const markerModeNote = {
          lattice: 'The marker mode is lattice. Review visible growth, pause, shrinkage, or unclassified segments and their rates; transition events and frequencies require a later reviewed analysis.',
          labelled_tip: 'The marker mode is labelled tip. Review movement of the labelled end; phase labels depend on what that marker does during pause and shrinkage.',
          comet: 'The marker mode is comet. Review visible growth segments only; disappearance does not identify catastrophe, and a backward streak does not identify shrinkage.',
          unknown: 'The marker mode is unknown. Measurements must remain unclassified until the marker is identified.',
        }[record.observation.marker_mode];
        const calibrationCaveat = record.source.pixel_size_um === null
          ? record.source.frame_interval_s === null
            ? 'Neither axis is calibrated. Streak speeds use px/frame.'
            : 'Pixel size is uncalibrated. Streak speeds use px/min.'
          : record.source.frame_interval_s === null
            ? 'Frame interval is uncalibrated. Streak speeds use µm/frame.'
            : null;
        const autoLines = kymographAutoLines(record.auto_measurements, record.rois.length);
        const notes = [
          note(
            autoLines !== null
              ? `${kymographReply.kymographLead(record, args.mode)} ${autoLines.review}`
              : args.mode === 'auto'
              ? `The record contains ${record.rois.length} automatic ROI proposal${record.rois.length === 1 ? '' : 's'}. Review each on the page before measuring it.`
              : `${record.rois.length} sampled-intensity kymograph${record.rois.length === 1 ? '' : 's'} are ready for review.`,
          ),
          note(markerModeNote),
          note(
            calibrationCaveat ?? 'Both axes are calibrated. Streak speeds use µm/min.',
          ),
          note(`Wrote ${shortPath(outputPath)} (${describeBytes(parsed.bytes)}) and the page ${shortPath(htmlOutputPath)}, which is self-contained and makes no network requests.`),
          note('Use a visible Python cell instead when the ROI or sampling parameters are still under discussion.'),
        ];
        const structuredContent = mtrackKymographResultSchema.parse({
          schema: MTRACK_KYMOGRAPH_SCHEMA,
          status: 'ok',
          delivery: 'file',
          visibleMountConfirmed: false,
          interpreter: interpreter.path,
          recordPath: outputPath,
          recordBytes: parsed.bytes,
          recordSha256: parsed.sha256,
          kymographId: record.kymograph_id,
          nRois: record.rois.length,
          markerMode: record.observation.marker_mode,
          source: {
            filename: record.source.filename,
            path: record.source.path,
            sha256: record.source.sha256?.replace(/^sha256:/u, '') ?? null,
            nFrames: record.source.n_frames,
            heightPx: record.source.height_px,
            widthPx: record.source.width_px,
            channel: record.source.channel,
            zReduction: record.source.z_reduction,
            axesOverride: record.source.axes_override,
            rawAxes: record.source.raw_axes,
            effectiveAxes: record.source.effective_axes,
            axisInterpretationSource: record.source.axis_interpretation_source,
          },
          calibration: {
            pixelSizeUm: record.source.pixel_size_um,
            frameIntervalS: record.source.frame_interval_s,
            calibrationSource: record.source.calibration_source,
            pixelSizeCalibrationSource: record.source.pixel_size_calibration_source,
            frameIntervalCalibrationSource: record.source.frame_interval_calibration_source,
            physicalRateCalibrated: record.qc.physical_rate_calibrated,
          },
          artifact: {
            filename,
            bytes: artifact.bytes,
            sha256: artifact.sha256,
            path: htmlOutputPath,
          },
          notes,
        });
        // The picture of every line, then the kymograph itself: attached by the one
        // picture rule, and kept beside the record.
        const overview = attachedPicture(overviewPath);
        const overviewWritten = existsSync(overviewPath);
        const kymographPicture = attachedPicture(picturePath);
        const kymographWritten = existsSync(picturePath);
        // The marker sentence for markers other than comets (a comet streak is
        // growth, which the lead says); the calibration sentence only when a
        // unit is assumed. The flags left out restate the review step, the
        // marker sentence and, for comets, the direction sentence.
        const flagLines = record.qc.flags.filter(flag => !['roi_requires_review', 'comet_marks_growth_only', 'unknown_marker_mode'].includes(flag.code)
          && !(flag.code === 'unknown_growth_direction' && ['comet', 'unknown'].includes(record.observation.marker_mode)))
          .map(flag => flagOpening(flag.message));
        const unknownMarker = 'Marker not given: streaks unclassified; for EB comets pass marker_mode "comet".';
        const opened = seriesSelectionLine(record.source.series);
        const seriesLines = opened ? [opened] : [];
        const kymographWords = kymographReply.kymographReplyText(record, args.mode, {
          opening: roiWidth === undefined ? undefined : toolArguments(roiWidth),
          full: [
            ...seriesLines,
            ...roiRead,
            ...(record.observation.marker_mode === 'comet' ? [] : record.observation.marker_mode === 'unknown' ? [unknownMarker] : [markerModeNote]),
            ...(calibrationCaveat === null ? [] : [calibrationCaveat]),
            ...flagLines,
          ],
          short: [
            ...seriesLines,
            ...roiRead,
            // The marker decides which phases may be read, so it stays in the reply, in a few words.
            ...(record.observation.marker_mode === 'unknown' ? [unknownMarker]
              : record.observation.marker_mode === 'lattice' ? ['Lattice marker: growth, pause, shrinkage; no frequencies.']
              : record.observation.marker_mode === 'labelled_tip' ? ['Labelled-tip marker: phases depend on the marker.']
              : []),
            ...(calibrationCaveat === null ? [] : [calibrationCaveat]),
            // The uncalibrated line above says what the calibration flag says; the file keeps the flag.
            // The direction flag in six words; its full sentence is in the summary file.
            ...flagLines.filter(line => record.qc.physical_rate_calibrated || !/^Physical values that require /u.test(line))
              .map(line => (/^At least one ROI has unknown growth direction\./u.test(line) ? 'Unknown growth direction on a line.' : line)),
          ],
        }, { kymograph: kymographPicture !== null, overviewFile: overview === null && overviewWritten ? basename(overviewPath) : null });
        // Every sentence left out of the reply is in the summary file beside the record.
        const summaryPath = outputPath.replace(/\.json$/iu, '') + '.summary.txt';
        let summaryWritten = false;
        if (!existsSync(summaryPath) || managedDirectory !== undefined || overwrite) {
          try { writeFileSync(summaryPath, `${kymographWords.summary.join('\n')}\n`); summaryWritten = true; } catch { summaryWritten = false; }
        }
        return {
          structuredContent,
          content: [
            {
              type: 'text',
              text: [
                // Without its summary file (one was already there) the short reply stands, next step included,
                // unless it counted caveats for that file: then every sentence, with the short reply's next step.
                ...(summaryWritten || !kymographWords.reply.some(line => / in the summary file\.$/u.test(line))
                  ? kymographWords.reply
                  : kymographWords.summary.map(line => (line === kymographReply.KYMOGRAPH_NEXT ? kymographWords.reply.at(-1)! : line))),
                '', 'Files', ...(summaryWritten ? [summaryPath] : []), outputPath, ...(overviewWritten ? [overviewPath] : []),
                ...(kymographWritten ? [picturePath] : []), htmlOutputPath,
              ].join('\n'),
            },
            // The pictures travel when the picture rule allows; the page does not (it is named under Files).
            ...(overview === null ? [] : [overview]),
            ...(kymographPicture === null ? [] : [kymographPicture]),
          ],
        };
      } catch (error) {
        if (
          outputPathForFailure !== undefined
          && outputBeforeForFailure !== undefined
          && verifyWrite(outputBeforeForFailure, outputPathForFailure) === 'written'
        ) {
          const reason = error instanceof Error && error.message.trim()
            ? error.message
            : 'the reply could not be validated';
          return failure(new Error(
            `A fresh kymograph record file was written at ${outputPathForFailure}, but the `
            + `connector could not validate or deliver a successful reply. The file was `
            + `preserved; inspect it before deciding whether to resample. Reply failure: ${reason}`,
          ));
        }
        return failure(error);
      }
    })),
  );

  // --------------------------------------------- mt_apply_kymograph_review

  /** The schema `kymograph-viewer/src/app.js` writes on Export review JSON. */
  const MTRACK_KYMOGRAPH_REVIEW_SCHEMA = 'mtrack.kymograph.review.v1';

  const applyKymographReviewInput = z.object({
    record_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the kymograph record the reviewed page came from.'),
    review_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the review file the person exported from the kymograph page; its source checks must match.'),
    output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute .json path for the reviewed kymograph record.'),
    csv_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Optional absolute .csv path for authoritative endpoint and rate rows. Every automatic streak segment is written beside it as NAME.auto_segments.csv.'),
    html_output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Optional absolute .html path for a self-contained reviewed artifact.'),
    overwrite: z.boolean().optional()
      .describe('Allow replacing output files. Defaults to false. Inputs can never be replaced.'),
    timeout_s: z.number().int().min(10).max(3600).optional()
      .describe('Time limit in seconds.'),
  }).strict();

  server.registerTool(
    'mt_apply_kymograph_review',
    {
      title: 'Apply reviewed kymograph endpoints',
      description:
        `Use when the person has corrected a kymograph on its page and exported the review: checks that it matches its kymograph record, recomputes every segment rate, and writes a reviewed record, optionally with a measurements CSV and a reviewed page. These recomputed rates replace the kymograph's earlier ones. It never replaces an input.`,
      inputSchema: applyKymographReviewInput,
      outputSchema: mtrackApplyKymographReviewResultSchema,
      annotations: {
        title: 'Apply a kymograph review',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_apply_kymograph_review', extra, async () => {
      try {
        // One deadline for the whole call: the run and the CSV receipt draw on
        // it (call-deadline.ts).
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const deadline = callDeadline(timeoutMs);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const sourceFile = resolveExistingFile(args.record_path, 'record_path');
        const reviewFile = resolveExistingFile(args.review_path, 'review_path');
        if (sameFile(sourceFile.path, reviewFile.path)) {
          throw new Error('record_path and review_path are the same file; one must be the sampled record and the other its exported review.');
        }
        const sourceParsed = readKymographRecord(sourceFile.path);
        const overwrite = args.overwrite === true;
        const outputPath = assertWritableJsonPath(args.output_path, 'output_path', overwrite, 'mtrack.kymograph.v1');
        const csvPath = args.csv_path === undefined
          ? undefined
          : assertWritableCsvPath(args.csv_path, 'csv_path', overwrite, KYMOGRAPH_MEASUREMENTS_HEADER);
        // Python writes every automatic segment beside the measurements CSV.
        const autoCsvPath = csvPath === undefined
          ? undefined
          : assertWritableCsvPath(
            autoSegmentsCsvPath(csvPath), 'the automatic-segments CSV beside csv_path', overwrite,
            KYMOGRAPH_AUTO_SEGMENTS_HEADERS[0]!, KYMOGRAPH_AUTO_SEGMENTS_HEADERS.slice(1),
          );
        const htmlOutputPath = args.html_output_path === undefined
          ? undefined
          : assertWritableHtmlPath(args.html_output_path, 'html_output_path', overwrite);
        const destinations = [
          { path: outputPath, label: 'output_path' },
          ...(csvPath === undefined ? [] : [{ path: csvPath, label: 'csv_path' }]),
          ...(autoCsvPath === undefined
            ? []
            : [{ path: autoCsvPath, label: 'the automatic-segments CSV beside csv_path' }]),
          ...(htmlOutputPath === undefined
            ? []
            : [{ path: htmlOutputPath, label: 'html_output_path' }]),
        ];
        assertDistinctDestinations(destinations, [
          { path: sourceFile.path, label: 'record_path' },
          { path: reviewFile.path, label: 'review_path' },
        ]);

        // The review is a small viewer export. Bound it like every other input
        // and read it strictly, so an oversized, foreign or repeated-key file is
        // refused here rather than parsed by Python at up to 256 MiB.
        assertWithinInputLimit(reviewFile, 'review_path');
        const reviewOrigin = { label: 'review_path', file: reviewFile.path };
        const review = objectValue(parseJsonText(decodeJsonBytes(readFileSync(reviewFile.path), reviewOrigin), reviewOrigin));
        if (review?.['schema'] !== MTRACK_KYMOGRAPH_REVIEW_SCHEMA) {
          throw new Error(
            `review_path is not an ${MTRACK_KYMOGRAPH_REVIEW_SCHEMA} export: its schema field is `
            + `${describeSchemaValue(review === null ? null : review['schema'])} (${reviewFile.path}). `
            + 'Use Export review JSON on the kymograph page, and pass the record it reviews as record_path.',
          );
        }

        const outputBefore = fileStamp(outputPath);
        const csvBefore = csvPath === undefined ? null : fileStamp(csvPath);
        const autoCsvBefore = autoCsvPath === undefined ? null : fileStamp(autoCsvPath);
        const htmlBefore = htmlOutputPath === undefined ? null : fileStamp(htmlOutputPath);
        const sourceBefore = fileStamp(sourceFile.path);
        const reviewBefore = fileStamp(reviewFile.path);
        const startedAt = Date.now();
        const runMs = deadline.remainingMs();
        if (runMs <= 0) throw limitPassedBeforeRun(deadline, 'mt_apply_kymograph_review');
        const outcome = await runPython(
          interpreter.path,
          buildApplyKymographReviewArgv({
            recordPath: sourceFile.path,
            reviewPath: reviewFile.path,
            outputPath,
            ...(csvPath === undefined ? {} : { csvPath }),
            ...(htmlOutputPath === undefined ? {} : { htmlOutputPath }),
            overwrite,
          }),
          {
            cwd: options.root,
            env: childEnvironment(options.root),
            timeoutMs: runMs,
            signal: extra.signal,
          },
        );
        const inputChanged = (before: FileStamp | null, path: string): boolean => (
          fileChangedSince(before, path)
        );
        if (inputChanged(sourceBefore, sourceFile.path)
            || inputChanged(reviewBefore, reviewFile.path)) {
          throw new Error('A kymograph review input changed while Python was applying it. Do not use these outputs.');
        }
        if (outcome.timedOut) {
          throw new Error(
            `mtrack kymograph-apply-review exceeded ${Math.round(timeoutMs / 1000)} s and was terminated.\n`
            + diagnosticTail(outcome.stderr, 3000),
          );
        }
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          throw new Error(
            `mtrack kymograph-apply-review exited with code ${outcome.exitCode}`
            + `${outcome.signal ? ` (signal ${outcome.signal})` : ''}.\n`
            + diagnosticTail(outcome.stderr, 3000),
          );
        }
        const expectedWrites: {
          before: FileStamp | null;
          path: string;
          label: string;
        }[] = [
          { before: outputBefore, path: outputPath, label: 'reviewed record' },
          ...(csvPath === undefined
            ? []
            : [{ before: csvBefore, path: csvPath, label: 'measurements CSV' }]),
          ...(autoCsvPath === undefined
            ? []
            : [{ before: autoCsvBefore, path: autoCsvPath, label: 'automatic-segments CSV' }]),
          ...(htmlOutputPath === undefined
            ? []
            : [{ before: htmlBefore, path: htmlOutputPath, label: 'reviewed HTML' }]),
        ];
        for (const expected of expectedWrites) {
          if (verifyWrite(expected.before, expected.path) !== 'written') {
            throw new Error(
              `Python exited 0 but did not write a fresh ${expected.label} at `
              + `${shortPath(expected.path)}.`,
            );
          }
        }

        const parsed = readKymographRecord(outputPath);
        const record = parsed.record;
        if (record.kymograph_id === sourceParsed.record.kymograph_id) {
          throw new Error('The reviewed record kept the source kymograph_id; review decisions were not incorporated.');
        }
        if (record.source.sha256 !== sourceParsed.record.source.sha256
            || record.projection.sha256 !== sourceParsed.record.projection.sha256
            || record.rois.length !== sourceParsed.record.rois.length
            || record.rois.some((roi, index) => (
              roi.id !== sourceParsed.record.rois[index]?.id
              || roi.sampling.intensity_sha256
                !== sourceParsed.record.rois[index]?.sampling.intensity_sha256
            ))) {
          throw new Error('The reviewed record changed source imagery or sampled intensities. Do not use it.');
        }
        const classifications = {
          unclassified: 0,
          growth: 0,
          pause: 0,
          shrink: 0,
        };
        for (const measurement of record.measurements) {
          classifications[measurement.classification] += 1;
        }
        const csv = csvPath === undefined
          ? undefined
          : await fileReceipt(csvPath, 'measurements CSV', { signal: extra.signal, deadline: deadline.receiptDeadline() });
        const autoCsv = autoCsvPath === undefined
          ? undefined
          : await fileReceipt(autoCsvPath, 'automatic-segments CSV', { signal: extra.signal, deadline: deadline.receiptDeadline() });
        let html: { path: string; bytes: number; sha256: string } | undefined;
        if (htmlOutputPath !== undefined) {
          const artifact = readKymographHtml(htmlOutputPath, record.kymograph_id);
          html = {
            path: htmlOutputPath,
            bytes: artifact.bytes,
            sha256: artifact.sha256,
          };
        }
        const notes = [
          note(`Python recomputed ${record.measurements.length} measurement${record.measurements.length === 1 ? '' : 's'} from the reviewed endpoints and wrote ${shortPath(outputPath)}.`),
          note(
            record.qc.physical_rate_calibrated
              ? 'Both calibration axes have metadata/user provenance; physical rates are in µm/min.'
              : 'At least one calibration axis is assumed; the reviewed record uses the best honest partial units and does not invent physical calibration.',
          ),
          ...(record.observation.marker_mode === 'comet'
            ? [note('Comet fluorescence supports reviewed growth only; disappearance remains ambiguous and is not converted into shrinkage or catastrophe.')]
            : []),
        ];
        const structuredContent = mtrackApplyKymographReviewResultSchema.parse({
          schema: MTRACK_APPLY_KYMOGRAPH_REVIEW_SCHEMA,
          status: 'ok',
          interpreter: interpreter.path,
          sourceRecordPath: sourceFile.path,
          sourceKymographId: sourceParsed.record.kymograph_id,
          reviewPath: reviewFile.path,
          outputPath,
          outputBytes: parsed.bytes,
          outputSha256: parsed.sha256,
          kymographId: record.kymograph_id,
          nRois: record.rois.length,
          nMeasurements: record.measurements.length,
          reviewComplete: record.qc.review_complete,
          markerMode: record.observation.marker_mode,
          classifications,
          ...(csv === undefined ? {} : { csv }),
          ...(autoCsv === undefined ? {} : { autoSegmentsCsv: autoCsv }),
          ...(html === undefined ? {} : { html }),
          durationMs: Date.now() - startedAt,
          notes,
        });
        // A complete and an incomplete review must not read alike: state the
        // review state, rejected ROIs, QC flag codes and each rate with its unit.
        const roiCount = (status: string): number => record.rois.filter(roi => roi.review_status === status).length;
        const stillProposed = roiCount('proposed');
        const rateRows = record.measurements.slice(0, 20).map(measurement => (
          `${measurement.id} ${shortNumber(measurement.rate.value)} ${measurement.rate.unit} (${measurement.classification})`
        ));
        const reviewLines = [
          `Review complete: ${record.qc.review_complete ? 'yes' : `no — ${stillProposed} ROI${stillProposed === 1 ? '' : 's'} still proposed`}; `
          + `${roiCount('accepted')} accepted, ${roiCount('rejected')} rejected.`,
          `Rates: ${rateRows.length === 0 ? 'none' : rateRows.join('; ')}`
          + `${record.measurements.length > rateRows.length ? `; … ${record.measurements.length - rateRows.length} more in the reviewed record` : ''}.`,
        ];
        return {
          structuredContent,
          content: [{
            type: 'text',
            text: [
              ...(() => {
                // Automatic streaks lead: review changes their status, not
                // whether a number exists.
                const autoLines = kymographAutoLines(record.auto_measurements, record.rois.length);
                if (autoLines === null || record.auto_measurements === undefined) return [];
                const segments = record.auto_measurements.segments.filter(seg => seg.quality.passes);
                const count = (status: string): number => segments.filter(seg => seg.status === status).length;
                return [
                  autoLines.lead,
                  `Automatic streaks: ${count('accepted')} accepted, ${count('rejected')} rejected, `
                  + `${count('auto')} not yet reviewed.`,
                ];
              })(),
              `${reviewLines[1]} — ${record.qc.review_complete ? 'review complete' : 'review incomplete'}.`,
              reviewLines[0]!,
              // Flag codes stay in the record; a calibrated record needs no unit sentence.
              ...record.qc.flags.map(flag => flagOpening(flag.message)),
              ...notes.slice(record.qc.physical_rate_calibrated ? 2 : 1),
              '', 'Files', outputPath, ...(csv === undefined ? [] : [csv.path]),
              ...(autoCsv === undefined ? [] : [autoCsv.path]), ...(html === undefined ? [] : [html.path]),
            ].join('\n'),
          }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // -------------------------------------------------------------- mt_regions

  const LABEL_EXTENSIONS = new Set(['.tif', '.tiff', '.npy']);
  const provenanceText = (label: string) => z.string().trim().min(1).max(200)
    .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: `${label} must be one line of printable text` });

  const regionsInput = z.object({
    result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute result or viewer path. If the viewer skipped frames, pass the result.'),
    ...regionsPartsInput,
    labels_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute external label image (.tif, .tiff, .npy) in movie pixels. 0 outside, one positive integer per region.'),
    roi_file: imagejRoiInput.describe('Absolute Fiji area .roi or RoiSet.zip path. Replaces labels_path, parts and polygons.'),
    output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute regions .json output. Omit for a private folder.'),
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to the tracked movie. Adds a page with movie, masks, tracks and region measurements.'),
    model: provenanceText('model').optional()
      .describe('With labels_path: model or method, e.g. "Cellpose-SAM", "micro-SAM vit_b_lm", "SAM 2.1 hiera-tiny" or "manual annotation". Recorded verbatim.'),
    checkpoint: provenanceText('checkpoint').optional()
      .describe('Model checkpoint, revision or package version.'),
    input_channel: provenanceText('input_channel').optional()
      .describe('Segmentation image or channel, e.g. "mCherry-ZO-1 junctions, channel 0".'),
    review_status: z.enum(['unreviewed', 'reviewed', 'corrected', 'manual']).optional()
      .describe('For labels_path or roi_file: unreviewed, reviewed (accepted), corrected (edited) or manual (hand-drawn).'),
    note: z.string().trim().min(1).max(1000)
      .refine(value => !/[\u0000-\u0008\u000b-\u001f\u007f]/u.test(value), { message: 'note must be printable text' })
      .optional()
      .describe('Provenance: prompts, resize or registration transforms, and source frame.'),
    temporal_identity_confirmed: z.boolean().optional()
      .describe('True for TYX labels only if a cell tracker preserved the same cell ID across frames.'),
    title: provenanceText('title').optional()
      .describe('Regions page title. Defaults to the movie filename.'),
    theme: z.enum(['dark', 'light', 'auto']).optional()
      .describe('Light (default), dark or auto (reader’s colour setting). Imagery always on black.'),
    overwrite: z.boolean().optional()
      .describe('Replace output_path. Default false. Inputs are protected.'),
    timeout_s: z.number().int().min(10).max(3600).optional()
      .describe('Time limit in seconds.'),
  }).strict();

  /**
   * The terminal command that writes the workbench to a file of the caller's
   * choosing, for when it is too large to travel in a reply. It repeats this
   * call's arguments; `--overwrite` only rewrites the deterministic record with
   * the same bytes.
   */
  function regionsCommand(interpreter: string, argv: readonly string[], htmlPath: string): string {
    const sourceRoots = pythonSourceRoots(process.env, options.root).roots;
    const tail = argv.slice(argv.indexOf('mtrack.regions') + 1)
      .map(value => (value === htmlPath ? '/absolute/path/cell-context.html' : value));
    if (!tail.includes('--overwrite')) tail.push('--overwrite');
    return [
      `PYTHONPATH=${shellWord(sourceRoots.join(delimiter))}`,
      shellWord(interpreter),
      '-m', 'mtrack.regions',
      ...tail.map(shellWord),
    ].join(' ');
  }

  server.registerTool(
    'mt_regions',
    {
      title: 'Group tracks by cell or compartment masks',
      description:
        `Use when a person asks where comets disappear, or how one part of a cell compares with the rest. Without re-tracking, compares named parts, polygons or a label image with the rest: disappearance rate, growth rate, a picture of every ending. No region: by distance from the cell body (needs movie_path), or quarters. It runs no segmentation model.`,
      inputSchema: regionsInput,
      outputSchema: orStillRunning(regionsEventsResultSchema),
      annotations: {
        title: 'Group tracks by external masks',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_regions', args, hostExtra, [args.result_path, args.labels_path, args.movie_path, args.roi_file], extra => timedWithProgress('mt_regions', extra, async () => {
      let outputPathForFailure: string | undefined;
      let outputBeforeForFailure: FileStamp | null | undefined;
      try {
        // One deadline for the whole call: the run and the labels receipt
        // draw on it (call-deadline.ts).
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const deadline = callDeadline(timeoutMs);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const resultFile = resolveExistingFile(args.result_path, 'result_path');
        const document = readMtrackDocument(resultFile.path, 'result_path');
        const substance = substanceComplaint(document);
        if (substance !== null) throw new Error(substance);
        if (args.roi_file !== undefined && (args.labels_path !== undefined
            || args.parts !== undefined || args.polygons !== undefined)) {
          throw new Error('roi_file replaces labels_path, parts and polygons. Pass one.');
        }
        const roiPath = imagejRoiPath(args.roi_file);

        // A label image made elsewhere, or parts and polygons (or nothing: the
        // automatic division), from which Python writes the label image itself.
        let labelsFile: { readonly path: string } | undefined;
        if (args.labels_path !== undefined) {
          if (args.parts !== undefined || args.polygons !== undefined) {
            throw new Error('Give either labels_path or parts/polygons, not both.');
          }
          if (args.model === undefined || args.review_status === undefined) {
            throw new Error('labels_path needs model (what made the label image) and review_status (whether a person checked it).');
          }
          labelsFile = resolveExistingFile(args.labels_path, 'labels_path');
          const labelsName = basename(labelsFile.path);
          const labelsExtension = extname(labelsFile.path).toLowerCase();
          const labelVendor = MICROSCOPE_SOFTWARE[labelsExtension];
          if (labelVendor !== undefined) {
            throw new Error(
              `${labelsName} is a ${labelVendor} file. A label image must be a plain integer array: `
              + 'export it as .tif (tifffile.imwrite(path, labels)) or .npy (numpy.save) first.',
            );
          }
          if (!LABEL_EXTENSIONS.has(labelsExtension)) {
            throw new Error(
              `labels_path must be a .tif, .tiff or .npy integer label image; received ${JSON.stringify(labelsName)}. `
              + 'Save the label array with tifffile.imwrite(path, labels) in a visible Python cell first.',
            );
          }
          if (sameFile(labelsFile.path, resultFile.path)) {
            throw new Error('labels_path and result_path are the same file; pass the label image and the tracking result separately.');
          }
        }

        let moviePath: string | undefined;
        if (args.movie_path !== undefined) {
          const movie = describeMovie(args.movie_path);
          if ((labelsFile !== undefined && sameFile(movie.path, labelsFile.path)) || sameFile(movie.path, resultFile.path)) {
            throw new Error('movie_path names the same file as labels_path or result_path; pass the source movie the result was tracked from.');
          }
          moviePath = movie.path;
        }

        const overwrite = args.overwrite === true;
        const managedDirectory = args.output_path === undefined
          ? createOutputRunDirectory('regions')
          : undefined;
        const outputPath = assertWritableJsonPath(
          args.output_path ?? join(managedDirectory!, 'regions.json'),
          'output_path',
          managedDirectory === undefined && overwrite,
          'mtrack.regions.v1',
        );
        outputPathForFailure = outputPath;
        const protectedInputs = [
          { path: resultFile.path, label: 'result_path' },
          ...(labelsFile === undefined ? [] : [{ path: labelsFile.path, label: 'labels_path' }]),
          ...(moviePath === undefined ? [] : [{ path: moviePath, label: 'movie_path' }]),
          ...(roiPath === undefined ? [] : [{ path: roiPath, label: 'roi_file' }]),
        ];
        // What Python writes beside the record (regions.py): the picture, the
        // endings table and, for parts and polygons, the label image. Each
        // passes the record's checks before Python runs.
        const stem = outputPath.slice(0, -'.json'.length);
        const companionOverwrite = managedDirectory === undefined && overwrite;
        const companions = [
          { path: assertWritablePath(`${stem}.png`, 'the regions picture', companionOverwrite, '.png', { format: 'png', description: 'a picture' }), label: 'the regions picture' },
          { path: assertWritablePath(`${stem}-endings.csv`, 'the endings table', companionOverwrite, '.csv', { headerPrefix: 'track_id,frame,time_s', description: 'an mtrack endings table' }), label: 'the endings table' },
          ...(labelsFile !== undefined ? [] : [{
            path: assertWritablePath(`${stem}-labels.tif`, 'the label image', companionOverwrite, '.tif', { format: 'label-tiff', description: 'a label image' }),
            label: 'the label image',
          }]),
        ];
        // With a movie, the page goes beside the record and the reply names it:
        // attached, the demo neuron's page made a 9 MB reply.
        const htmlOutputPath = moviePath === undefined
          ? undefined
          : assertWritableHtmlPath(`${stem}.html`, 'the regions page', companionOverwrite);
        assertDistinctDestinations([
          { path: outputPath, label: 'output_path' }, ...companions,
          ...(htmlOutputPath === undefined ? [] : [{ path: htmlOutputPath, label: 'the regions page' }]),
        ], protectedInputs);
        const argv = buildRegionsEventsArgv({
          resultPath: resultFile.path,
          ...(labelsFile === undefined ? {} : { labelsPath: labelsFile.path }),
          ...(roiPath === undefined ? {} : { roiFile: roiPath }),
          ...(args.parts === undefined ? {} : { parts: args.parts }),
          ...(args.polygons === undefined ? {} : { polygons: args.polygons }),
          outputPath,
          ...(moviePath === undefined ? {} : { moviePath }),
          ...(htmlOutputPath === undefined ? {} : { htmlOutputPath }),
          ...(args.model === undefined ? {} : { model: args.model }),
          ...(args.checkpoint === undefined ? {} : { checkpoint: args.checkpoint }),
          ...(args.input_channel === undefined ? {} : { inputChannel: args.input_channel }),
          ...(args.review_status === undefined ? {} : { reviewStatus: args.review_status }),
          ...(args.note === undefined ? {} : { note: args.note }),
          ...(args.title === undefined ? {} : { title: args.title }),
          ...(args.theme === undefined ? {} : { theme: args.theme }),
          temporalIdentityConfirmed: args.temporal_identity_confirmed === true,
          overwrite: managedDirectory === undefined && overwrite,
        });

        const outputBefore = fileStamp(outputPath);
        outputBeforeForFailure = outputBefore;
        const inputStamps = protectedInputs.map(input => ({ ...input, before: fileStamp(input.path) }));
        const startedAt = Date.now();
        const runMs = deadline.remainingMs();
        if (runMs <= 0) throw limitPassedBeforeRun(deadline, 'mt_regions');
        const outcome = await runPython(interpreter.path, argv, {
          cwd: options.root,
          env: childEnvironment(options.root),
          timeoutMs: runMs,
          signal: extra.signal,
        });
        for (const input of inputStamps) {
          if (fileChangedSince(input.before, input.path)) {
            throw new Error(`${input.label} changed while regions were being assigned. Do not use this output.`);
          }
        }
        if (outcome.timedOut) {
          throw new Error(
            `mtrack regions reached the call's ${Math.round(timeoutMs / 1000)} s limit and was terminated.\n`
            + diagnosticTail(outcome.stderr, 3000),
          );
        }
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          // Exit 2 is a refusal Python worded for the person: that sentence alone.
          const refusal = pythonRefusal(outcome);
          if (refusal !== null) throw new Error(refusal);
          throw new Error(
            `mtrack regions exited with code ${outcome.exitCode}`
            + `${outcome.signal ? ` (signal ${outcome.signal})` : ''}.\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        if (verifyWrite(outputBefore, outputPath) !== 'written') {
          throw new Error(
            `mtrack regions exited 0 but did not write a fresh record at ${shortPath(outputPath)}.`,
          );
        }

        const parsed = readRegionsRecord(outputPath);
        const record = parsed.record;
        const roiRead = roiPath === undefined ? [] : [imagejRoiLine(outcome.stdout)];
        // The file digest is the binding: it names the exact bytes this call
        // passed. The result identity is recomputed by Python after it re-reads
        // the result, so a file from an older writer or edited by hand can come
        // back with a different identity; that is reported, not hidden.
        if (record.provenance.tracking_input.sha256 !== `sha256:${document.sha256}`) {
          throw new Error('The regions record does not name the result_path file this call passed (SHA-256 mismatch).');
        }
        // A label stack can be gigabytes: hashed without holding the event loop,
        // and stopped by cancellation or the call's time limit. The record is
        // already written, so this receipt gets the grace period past the limit.
        // Parts and polygons: Python wrote the label image beside the record, and
        // the record binds to it the same way.
        const events = readRegionsEvents(record as unknown as Record<string, unknown>, outputPath);
        const labelsUsed = labelsFile?.path ?? events.files.labels;
        if (labelsUsed === null) {
          throw new Error('The regions record does not name the label image Python wrote for the named parts.');
        }
        const labelsName = basename(labelsUsed);
        const labelsDigest = await sha256OfFile(labelsUsed, {
          label: 'labels_path',
          signal: extra.signal,
          deadline: deadline.receiptDeadline(),
        });
        if (record.provenance.label_file.sha256 !== `sha256:${labelsDigest.sha256}`) {
          throw new Error('The regions record does not name the label image this call used (SHA-256 mismatch).');
        }
        const identityChanged = record.source_result_id !== document.computedResultId;
        if (record.labels.temporal_identity_confirmed !== (args.temporal_identity_confirmed === true)) {
          throw new Error('The regions record disagrees with temporal_identity_confirmed as requested.');
        }
        if (labelsFile !== undefined
            && (record.provenance.model !== args.model || record.provenance.review_status !== args.review_status)) {
          throw new Error('The regions record did not preserve the requested model and review status.');
        }

        // The page file's own size and digest: it is checked as an attached page was, then named.
        let delivered: { readonly bytes: number; readonly sha256: string } | undefined;
        if (htmlOutputPath !== undefined) {
          try {
            readRegionsHtml(htmlOutputPath, record.report_id, record.source_result_id);
            const pageBytes = readFileSync(htmlOutputPath);
            delivered = { bytes: pageBytes.byteLength, sha256: createHash('sha256').update(pageBytes).digest('hex') };
          } catch (error) {
            const reason = error instanceof Error && error.message.trim()
              ? error.message
              : 'The generated HTML workbench could not be read.';
            const sizeFailure = /\bartifact limit\b/iu.test(reason);
            throw new Error(
              `The regions record was written, validated, and preserved at ${outputPath} `
              + `(${describeBytes(parsed.bytes)}, ${record.report_id}). `
              + `The HTML workbench could not be returned: ${reason} `
              + (
                sizeFailure
                  ? 'The record remains usable. To write the workbench to a file instead, replace the '
                    + 'placeholder HTML path and run this in a terminal: '
                    + regionsCommand(interpreter.path, argv, htmlOutputPath)
                  : 'Fix the HTML validation error above before retrying; do not delete or overwrite the record.'
              ),
            );
          }
        }

        const labelIds = record.labels.region_ids;
        const counts = record.summary.track_status_counts;
        // A region's rates are the source result's rates over fewer tracks, so
        // the source result's trust governs them: nothing withheld for the
        // field is reported for a part of it.
        const sourceTrust = projectTrust(document.result['qc']);
        const regionGrowthAllowed = sourceTrust === null || trustAllowsValue(sourceTrust.growth_rate.status);
        const regionPathSpeedAllowed = sourceTrust === null || sourceTrust.growth_rate.status !== 'withheld';
        const projectedRegions = record.regions.slice(0, 64).map(region => ({
          regionId: region.region_id,
          name: region.name.slice(0, 200),
          nObservedPoints: region.n_observed_points,
          nMeasurementTracks: region.measurement_track_ids.length,
          nMixedOrCrossingTracks: region.n_mixed_or_crossing_tracks,
          growthRateMedianUmMin: regionGrowthAllowed ? region.growth_rate_um_min.median : null,
          growthRateN: region.growth_rate_um_min.n,
          medianPathSpeedUmMin: regionPathSpeedAllowed ? region.median_path_speed_um_min : null,
        }));
        const sourceFlagCodes = [...new Set(record.source_flags.map(flag => flag.code))]
          .slice(0, MTRACK_LIMITS.maxFlags);
        const filename = htmlOutputPath === undefined ? 'regions.html' : basename(htmlOutputPath);
        const modelName = (args.model ?? record.provenance.model).slice(0, 200);
        const provenance = {
          model: modelName,
          checkpoint: args.checkpoint ?? null,
          inputChannel: args.input_channel ?? null,
          reviewStatus: args.review_status ?? record.provenance.review_status,
        };
        const unreviewedMasksNote = args.review_status === 'unreviewed'
          ? note('Per-region numbers depend on model masks still awaiting review over the movie.')
          : null;
        const notes = [
          ...roiRead.map(note),
          note(labelsFile === undefined && roiPath === undefined
            ? `Wrote ${shortPath(outputPath)} (${describeBytes(parsed.bytes)}). The regions are parts of the image mtrack drew; no segmentation model ran.`
            : `Wrote ${shortPath(outputPath)} (${describeBytes(parsed.bytes)}). mt_regions ran no segmentation model; the labels came from ${modelName.slice(0, 120)} outside mtrack.`),
          ...(unreviewedMasksNote === null ? [] : [unreviewedMasksNote]),
          ...(record.labels.axes === 'YX'
            ? [note('YX labels are a fixed spatial partition applied to every frame; they do not follow cell movement or shape change.')]
            : []),
          ...(record.labels.n_ambiguous_pixels > 0
            ? [note(`${record.labels.n_ambiguous_pixels} label pixels are ambiguous (overlapping masks); ${record.summary.n_ambiguous_points} observed points fell on them and belong to no region.`)]
            : []),
          ...(moviePath === undefined
            ? [note('No movie was supplied, so no offline page was built. Supply the source movie to get that page.')]
            : []),
          ...(identityChanged
            ? [note(`The result file declares identity ${document.computedResultId}, but mtrack re-read it as ${record.source_result_id}. That happens when an older mtrack wrote the file or it was edited by hand; the record is bound to the exact file by its SHA-256. Re-track with this mtrack before comparing region reports across runs.`)]
            : []),
        ];
        const structuredContent = regionsEventsResultSchema.parse({
          schema: MTRACK_REGIONS_SCHEMA,
          status: 'ok',
          delivery: delivered === undefined ? 'record-only' : 'html-file',
          htmlPath: delivered === undefined ? null : htmlOutputPath ?? null,
          visibleMountConfirmed: false,
          interpreter: interpreter.path,
          resultPath: resultFile.path,
          labelsPath: labelsUsed,
          disappearance: disappearanceReceiptOf(events.disappearance),
          picturePath: events.files.picture,
          endingsCsvPath: events.files.endingsCsv,
          moviePath: moviePath ?? null,
          outputPath,
          outputBytes: parsed.bytes,
          outputSha256: parsed.sha256,
          reportId: record.report_id,
          sourceResultId: record.source_result_id,
          segmentationModelRun: false,
          labels: {
            axes: record.labels.axes,
            shape: record.labels.shape,
            nRegions: labelIds.length,
            nAmbiguousPixels: record.labels.n_ambiguous_pixels,
            overlapPolicy: record.labels.overlap_policy,
            temporalIdentityConfirmed: record.labels.temporal_identity_confirmed,
          },
          provenance,
          summary: {
            nTracks: record.summary.n_tracks,
            nObservedPoints: record.summary.n_observed_points,
            nAssignedPoints: record.summary.n_assigned_points,
            nOutsidePoints: record.summary.n_outside_points,
            nAmbiguousPoints: record.summary.n_ambiguous_points,
            nBoundaryPoints: record.summary.n_boundary_points,
            nGapPoints: record.summary.n_gap_points,
            trackStatusCounts: {
              stable: counts.stable,
              crossing: counts.crossing,
              mixed: counts.mixed,
              unassigned: counts.unassigned,
              noObservations: counts.no_observations,
            },
          },
          regions: projectedRegions,
          regionsTruncated: record.regions.length > projectedRegions.length,
          sourceTrust,
          sourceFlagCodes,
          limits: [...MTRACK_REGIONS_LIMITS],
          ...(delivered === undefined
            ? {}
            : { artifact: { filename, bytes: delivered.bytes, sha256: delivered.sha256 } }),
          durationMs: Date.now() - startedAt,
          notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
        });

        const ratesWithheld = sourceFlagCodes.includes(DYNAMICS_STALE_FLAG);
        const growthStatus = ratesWithheld
          ? ratesWithheldByCuration(record.source_flags.find(flag => flag.code === DYNAMICS_STALE_FLAG)?.['message'])
              .replace(/^RATES WITHHELD: /u, 'Growth rate by region withheld: ').replace(/\s*\(QC flag [a-z_]+\)/u, '')
          : sourceTrust !== null && !regionGrowthAllowed
            ? `Growth rate by region: ${statusWords(sourceTrust.growth_rate.status)}, as for the whole field.`
            : null;
        const growthRows = growthStatus === null ? record.regions.map(region => {
          const name = region.name.slice(0, 200).replace(/\s+/gu, ' ').trim();
          const { median, n } = region.growth_rate_um_min;
          return median === null ? `${name} not measured`
            : `${name} ${shortNumber(median)} µm/min (${n} segment${n === 1 ? '' : 's'}, descriptive, with no regional error estimate)`;
        }) : [];
        const growthLead = growthStatus ?? (growthRows.length === 0 ? 'Growth rate by region: no regions measured.'
          : `Growth rate by region: ${growthRows.slice(0, 4).join('; ')}.`);
        const growthList = growthRows.length === 0 ? [`- ${growthLead}`]
          : growthRows.map(row => `- Growth rate in ${row}`);
        const outsideTracks = record.summary.n_tracks - counts.stable;
        const plainNotes = notes.slice(1 + roiRead.length).map(text => (
          text.startsWith('YX labels are a fixed spatial partition')
            ? 'The regions are one fixed map for every frame; they do not follow the cell if it moves or changes shape.'
            : text
        ));
        const [, notReplicates, tyxIdentity] = MTRACK_REGIONS_LIMITS;
        // Where comets disappear leads (regionsReply.ts); a record from an older
        // Python has none and the growth rate leads as before.
        const eventLines = disappearanceLines(events.disappearance);
        const picture = attachedPicture(events.files.picture);
        const actionNotes = [
          ...roiRead,
          ...plainNotes.filter(text => text === unreviewedMasksNote || /ambiguous|re-read it as/u.test(text)),
        ];
        const replyNotes = actionNotes.map(text => text.startsWith('The result file declares identity ')
          ? 'The saved result identity changed. Track the movie again before comparing regions.' : text);
        // Lead with the reason when a whole-field estimate is withheld. If the result has
        // no whole-field estimate, give the growth reply first and explain the missing
        // estimate afterward.
        const disappearanceWithheld = events.disappearance?.whole_field?.status === 'withheld';
        const answered = eventLines !== null && events.disappearance?.first_line != null && !disappearanceWithheld;
        // The answered reply: the answer, its interval and status, the caveats
        // that change its use, one next step. Every sentence it leaves out is in
        // the summary file beside the record.
        const regionsSummary = answered ? [
          ...(eventLines?.lines ?? []),
          ...(labelsFile === undefined ? [] : [`Regions: ${labelIds.length} from ${labelsName} (${modelName}); mtrack ran no segmentation.`]),
          ...actionNotes,
          'Regions of one cell are not replicates.',
          ...(record.labels.axes === 'TYX' ? [tyxIdentity] : []),
          ...(delivered === undefined ? [] : [`Next: show the picture of every ending; save ${filename} as an artifact.`]),
          ...(eventLines === null || eventLines.rows.length === 0 ? [] : ['', ...eventLines.rows]),
        ] : [];
        // A withheld or missing disappearance answer keeps the growth reply; its
        // sentences that do not change whether a number may be used go to the
        // same summary file.
        const tracksInside = `${counts.stable} of ${record.summary.n_tracks} tracks stay inside one region${outsideTracks === 1 ? '; the other one crosses a boundary or leaves the regions and counts in none' : outsideTracks > 1 ? `; the other ${outsideTracks} cross a boundary or leave the regions and count in none` : ''}.`;
        const regionsSource = `Regions: ${labelIds.length} from ${labelsName} (${modelName}); mtrack ran no segmentation.`;
        const growthRest = answered ? [] : [
          tracksInside,
          regionsSource,
          ...plainNotes.filter(text => !actionNotes.includes(text)),
          notReplicates.startsWith('Regions from one field of view')
            ? 'Regions of one cell are not replicates: compare them across cells before testing a difference.'
            : notReplicates,
        ];
        // The file also keeps the full sentence of each line the reply shortens below.
        const legacyUsability = 'This result predates rate usability checks. Its rates carry no status.';
        const growthSummary = answered ? [] : [
          ...(sourceTrust === null ? [legacyUsability] : []),
          ...(disappearanceWithheld ? [] : eventLines?.lines ?? []),
          ...actionNotes,
          ...growthRest,
        ];
        const regionsSummaryPath = outputPath.replace(/\.json$/iu, '') + '.summary.txt';
        let regionsSummaryWritten = false;
        if (!existsSync(regionsSummaryPath) || managedDirectory !== undefined || overwrite) {
          const summaryLines = [...(answered ? regionsSummary : growthSummary), '', ...growthList];
          try { writeFileSync(regionsSummaryPath, `${summaryLines.join('\n')}\n`); regionsSummaryWritten = true; } catch { regionsSummaryWritten = false; }
        }
        // The files the reply lists, the page among them: nothing travels attached but the picture.
        const listedFiles = [...new Set([
          ...(regionsSummaryWritten ? [regionsSummaryPath] : []),
          ...(labelsFile === undefined && events.files.labels !== null ? [events.files.labels] : []),
          outputPath,
          ...(events.files.picture === null ? [] : [events.files.picture]),
          ...(events.files.endingsCsv === null ? [] : [events.files.endingsCsv]),
          ...(htmlOutputPath === undefined ? [] : [htmlOutputPath]),
        ])];
        // The reply's text; its next step names the picture's file.
        const replyLines = answered
          ? regionsShortReply({
            lines: eventLines?.lines ?? [], rows: eventLines?.rows ?? [], actionNotes: replyNotes,
            tyx: record.labels.axes === 'TYX' ? tyxIdentity : null, picture: delivered !== undefined,
            pictureFile: events.files.picture === null ? null : basename(events.files.picture),
          }) : [
          ...(disappearanceWithheld ? eventLines?.lines ?? [] : []),
          sourceTrust === null
            ? legacyUsability
            : growthLine(sourceTrust.growth_rate, { label: 'Whole field', revision: trustRevision(document.result) }),
          // With the summary file written, the reason in brackets and the identity note's explanation are said there.
          ...(disappearanceWithheld ? [] : (eventLines?.lines ?? []).map(line => (regionsSummaryWritten ? line.replace(/ \([^)]*\)/u, '') : line))),
          ...replyNotes,
          ...(regionsSummaryWritten ? ['Regions of one cell are not replicates.'] : growthRest),
          ...(record.labels.axes === 'TYX' ? [tyxIdentity] : []),
          ...(delivered === undefined ? [] : [`Next: save ${filename} as an artifact and open it.`]),
        ];
        const inlineGrowth = !answered && (growthStatus !== null || (growthRows.length <= 4
          && [growthLead, ...replyLines].join(' ').split(/\s+/u).filter(Boolean).length <= 60));
        if (inlineGrowth) replyLines.splice(disappearanceWithheld ? eventLines?.lines.length ?? 0 : 0, 0, growthLead);
        const nextAt = replyLines.findIndex(line => line.startsWith('Next: '));
        const next = nextAt === -1 ? [] : replyLines.splice(nextAt, 1);
        const text = [
          boundedLines(replyLines, 12_000, 'Further diagnostics are in the listed record.'),
          ...(inlineGrowth ? [] : ['', ...growthList]),
          ...next,
          '', 'Files', ...listedFiles,
        ].join('\n');
        // The page goes by file name; the picture travels by the one picture rule (attachedPicture).
        return {
          structuredContent,
          content: [
            { type: 'text', text },
            ...(picture === null ? [] : [picture]),
          ],
        };
      } catch (error) {
        if (
          outputPathForFailure !== undefined
          && outputBeforeForFailure !== undefined
          && verifyWrite(outputBeforeForFailure, outputPathForFailure) === 'written'
        ) {
          const reason = error instanceof Error && error.message.trim()
            ? error.message
            : 'the reply could not be validated';
          return failure(new Error(
            reason.startsWith('The regions record was written')
              ? reason
              : `A fresh regions record was written at ${outputPathForFailure}, but the connector `
                + 'could not validate or deliver a successful reply. The file was preserved; inspect '
                + `it before deciding whether to re-run. Reply failure: ${reason}`,
          ));
        }
        return failure(error);
      }
    })),
  );

  // ---------------------------------------------------------- mt_open_movie

  const openInput = z.object({
    content: z.string().min(1).max(MTRACK_LIMITS.maxContentBytes).optional()
      .describe('Exact text of a result file or viewer file. Use it when a stored page has no readable path.'),
    filename: z.string().min(1).max(1024).optional()
      .describe('Name of the opened artifact, used as a provenance label and a format hint.'),
    path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a movie, result file or viewer file.'),
    series: seriesInput,
  }).strict().superRefine((value, context) => {
    const supplied = Number(value.content !== undefined) + Number(value.path !== undefined);
    if (supplied !== 1) {
      context.addIssue({
        code: 'custom',
        path: ['content'],
        message: 'Provide exactly one of content or path.',
      });
    }
  });

  registerAppTool(
    server,
    'mt_open_movie',
    {
      title: 'Open a movie or tracking artifact in the viewer',
      description:
        'Use when a person opens a movie or a stored result in the viewer. A result or viewer file, as text or a path, opens as in mt_view; if no panel appears, use mt_export_viewer. A movie is checked, not decoded, and the reply gives the tracking step. Read-only.',
      inputSchema: openInput,
      outputSchema: mtrackOpenResultSchema,
      annotations: readOnly('Open a movie or tracking result'),
      _meta: {
        ...appMeta(['model', 'app']),
        'operon.dev/viewer': viewerBinding,
        'ui/viewer': viewerBinding,
      },
    },
    async (args, extra): Promise<CallToolResult> => timed('mt_open_movie', async () => {
      try {
        const { buildId } = await viewerHtml();
        if (args.content === undefined && args.path === undefined) {
          throw new Error('Provide the artifact text as content, or an absolute path. The connector does not search for files.');
        }
        const label = args.filename ? basename(args.filename.replace(/\0/gu, '')).slice(0, 1024) : undefined;

        // A movie extension on a path means "verify and explain", never "decode".
        if (args.content === undefined && args.path !== undefined) {
          const extension = extname(args.path).toLowerCase();
          if ((MOVIE_EXTENSIONS as readonly string[]).includes(extension)) {
            const movie = describeMovie(args.path);
            const output = suggestedOutputPath(movie.path);
            // Python reads one time point and says frames, planes, channels and calibration, or the file's own refusal.
            const read = await describeMovieFile(options.root, movie.path, extra.signal, undefined, args.series)
              .catch((error: unknown) => (error instanceof PythonAnswer ? error : null));
            // Python's answer about a microscope file (its images, or the reader to install) is the reply.
            const answer = read instanceof PythonAnswer ? read.message : undefined;
            const described = read instanceof PythonAnswer ? null : read;
            const nZ = typeof described?.report['n_z_planes'] === 'number' ? described.report['n_z_planes'] : 0;
            // A chosen image is named in the call, so mt_track opens the image described here.
            const chosenImage = args.series === undefined ? '' : `series ${JSON.stringify(args.series)}`;
            const call = `This is a movie, not a tracking result, and the connector never decodes pixels. Track it first. One call does the whole job — mt_track with movie_path ${movie.path}, ${chosenImage === '' ? '' : `${chosenImage}, `}output_path ${output}, and viewer_bundle_path ${suggestedBundlePath(output)}, which keeps the frames and requests the viewer so the tracks play over the movie.`;
            const calibration = ' Leave pixel_size_um and frame_interval_s out unless the user stated them: they are read from the movie metadata, and a guess rescales every micron without saying so.';
            const cell = ` To let the user see and edit the parameters instead, run it in a visible python cell in the mt-track environment:\n\n${pythonCellFor(movie.path, output, args.series)}\n\nthen call mt_view on the bundle.`;
            // The instruction names the movie, output and bundle paths twice each
            // and carries a Python cell, so a long path can exceed the 2,000
            // characters the structured field holds. A cut cell does not run, so
            // the calibration sentence is dropped first (the cell's comments say
            // it), then the whole cell; only a call longer than the field is cut.
            // The text reply is the short call.
            const cutPointer = ' … [cut at 2,000 characters]';
            const fits = (step: string): boolean => step.length <= 2000;
            const nextStep = answer !== undefined ? answer : [`${call}${calibration}${cell}`, `${call}${cell}`, `${call}${calibration}`, call].find(fits) ?? call;
            const structuredNextStep = fits(nextStep) ? nextStep : `${nextStep.slice(0, 2000 - cutPointer.length)}${cutPointer}`;
            const structuredContent = mtrackOpenResultSchema.parse({
              schema: MTRACK_OPEN_SCHEMA,
              delivery: 'live-app-request',
              visibleMountConfirmed: false,
              runtimeBuildId: buildId,
              kind: 'movie',
              ...(label ? { name: label } : {}),
              path: movie.path,
              nextStep: structuredNextStep,
              // Python's answer (which image, which reader) stands alone: no tracking step and no viewer.
              notes: answer !== undefined ? [] : [
                described?.lines[0] ? `Read one time point: ${described.lines[0]}` : `Verified ${describeBytes(movie.bytes)} at the given path; nothing was read beyond its size.`,
                'The viewer opens with an empty state until a tracking document is loaded.',
              ],
            });
            // structuredContent.nextStep keeps the instruction, with its Python cell when the cell fits whole; the text is the call to make.
            // mt_track writes the result and its viewer bundle to a new folder of its own, so no path beside the movie is named.
            const text = answer !== undefined ? answer : described?.lines.length ? [
              ...described.lines,
              `Next: call mt_track on this movie_path${chosenImage === '' ? '' : ` with ${chosenImage}`}${nZ ? ', or mt_track_planes to compare planes' : ''}.`,
            ].join('\n') : [
              'This is a movie, not a tracking result: track it before it can open here.',
              // Python could not read the file here, so the reply claims nothing about its metadata.
              `Next: call mt_track with movie_path ${movie.path}${chosenImage === '' ? '' : ` and ${chosenImage}`}, then mt_export_viewer on the viewer file it writes. Set pixel_size_um and frame_interval_s only if the person stated them; the tracking reply says whether the movie records them.`,
            ].join('\n');
            const reply: CallToolResult = {
              structuredContent,
              content: answer !== undefined ? [{ type: 'text', text }] : [{ type: 'text', text }, viewerLink()],
            };
            if (answer !== undefined) answerReplies.add(reply);
            return reply;
          }
        }

        if (args.series !== undefined) {
          throw new Error('series selects an image of a movie file; open a result or viewer file without it.');
        }
        const document: ParsedMtrackDocument = args.content !== undefined
          ? parseMtrackContent(args.content, label ?? 'opened artifact', 'content')
          : readMtrackDocument(args.path as string, 'path');
        const projected = projectDocument(document);
        const handle = handleFor(document);
        const textNotes = viewerDeliveryNotes(handle).filter(note => !note.includes('mt_viewer_chunk'));
        const structuredContent = mtrackOpenResultSchema.parse({
          schema: MTRACK_OPEN_SCHEMA,
          delivery: 'live-app-request',
          visibleMountConfirmed: false,
          runtimeBuildId: buildId,
          kind: 'tracking',
          ...(label ? { name: label } : {}),
          ...(args.content === undefined ? { path: document.path } : {}),
          document: projected,
          bundle: handle,
          nextStep: 'Loaded. Use mt_summarize for the numbers without imagery, or mt_view to reload it from a path later.',
          notes: deliveryNotes(projected, handle),
        });
        return {
          structuredContent,
          content: [
            {
              type: 'text',
              // The receipt, then the growth line as mt_view gives it; mt_summarize gives the rest.
              text: replyWithFiles(
                resultReply(projected, { growthCounts: growthCounts(document.result), trustRevision: trustRevision(document.result), growthOnly: true }),
                [`Opened ${label ?? projected.source.filename ?? basename(projected.path)} in the mtrack viewer.`],
                args.content !== undefined ? [] : [document.path],
                { tail: textNotes },
              ),
            },
            viewerLink(),
          ],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ----------------------------------------------------- mt_apply_curation

  type CurationCounts = NonNullable<MtrackApplyCurationResult['operations']>;

  /**
   * Count what a curation log contains, without replaying it.
   *
   * Read here rather than parsed out of the child's stdout so the reply can
   * still say what the user recorded when the replay fails, and so a file that
   * is not a curation document is refused with a sentence naming the field
   * rather than as a Python traceback. Python remains the authority on whether
   * the log is *valid*; this only counts.
   */
  function readCurationCounts(path: string): CurationCounts {
    // Strict: no repeated keys, and refusals that do not quote the file.
    const origin = { label: 'curation_path', file: path };
    const parsed = parseJsonText(decodeJsonBytes(readFileSync(path), origin), origin);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error(`curation_path does not hold a JSON object: ${path}.`);
    }
    const document = parsed as Record<string, unknown>;
    if (document['schema'] !== 'mtrack.curation.v1') {
      throw new Error(
        `curation_path is not an mtrack.curation.v1 document: its schema field is ${describeSchemaValue(document['schema'])} (${path}). Export the curation log from the viewer rather than the ground-truth or CSV export.`,
      );
    }
    const operations = Array.isArray(document['operations']) ? document['operations'] : [];
    const tally = (name: string): number => operations.filter(
      entry => entry !== null && typeof entry === 'object'
        && (entry as Record<string, unknown>)['op'] === name,
    ).length;
    return {
      total: operations.length,
      pointsAdded: tally('add_point'),
      pointsMoved: tally('move_point'),
      pointsDeleted: tally('delete_point'),
      splits: tally('split_track'),
      merges: tally('merge_tracks'),
      tracksCreated: tally('new_track'),
      // These count TRACKS, and the operation list counts operations. Verifying
      // a track, editing it, then verifying it again is three operations on one
      // track, and the subtraction reported "2 tracks verified". `track_status`
      // is the viewer's final verdict per track id, so it answers the question
      // being asked. Older logs without it fall back to the tally, which is
      // right whenever no track was acted on twice.
      verified: countStatus(document, 'verified')
        ?? Math.max(0, tally('verify_track') - tally('unverify_track')),
      rejected: countStatus(document, 'rejected')
        ?? Math.max(0, tally('reject_track') - tally('restore_track')),
      // An operation without an author belongs to the document curator, a
      // person (CURATION.md §4), so only an explicit assistant kind counts.
      byAssistant: operations.filter(entry => {
        if (entry === null || typeof entry !== 'object') return false;
        const author = (entry as Record<string, unknown>)['author'];
        return author !== null && typeof author === 'object'
          && (author as Record<string, unknown>)['kind'] === 'assistant';
      }).length,
    };
  }

  /**
   * Tracks whose assistant decisions no person has confirmed, from the curated
   * result's `params.curation.authorship` (written only when an assistant was
   * involved). Null when the record is absent or unreadable.
   */
  function tracksAwaitingPerson(document: ParsedMtrackDocument): number | null {
    const params = objectValue(document.result['params']);
    const curation = objectValue(params?.['curation']);
    const authorship = objectValue(curation?.['authorship']);
    const ids = authorship?.['needs_human_review_track_ids'];
    return Array.isArray(ids) ? ids.length : null;
  }

  /** The growth-rate caveats curation adds; mt_apply_curation's replay line says them. */
  const CURATION_CAVEAT_CODES = new Set(['human_curated', 'assistant_edits_unreviewed']);

  /** "N of M operations were written by an assistant; K tracks await a person." */
  function authorshipSentence(counts: CurationCounts, awaiting: number | null): string | null {
    if (counts.byAssistant === 0 && (awaiting === null || awaiting === 0)) return null;
    const waiting = awaiting === null
      ? 'the curated result does not record which tracks await a person'
      : `${awaiting} track${awaiting === 1 ? '' : 's'} await${awaiting === 1 ? 's' : ''} a person`;
    return `${counts.byAssistant} of ${counts.total} operation${counts.total === 1 ? ' was' : 's were'} written by an assistant; ${waiting}. An assistant's verify_track is a proposal and its reject_track is unconfirmed until a person verifies, rejects or restores the track in the viewer.`;
  }

  /** How many distinct tracks ended in `status`, or null if unrecorded. */
  function countStatus(document: Record<string, unknown>, status: string): number | null {
    const map = document['track_status'];
    if (map === null || typeof map !== 'object' || Array.isArray(map)) return null;
    return Object.values(map as Record<string, unknown>).filter(v => v === status).length;
  }

  /** One sentence naming what the user actually did, for the text reply. */
  function describeCurationCounts(counts: CurationCounts): string {
    if (counts.total === 0) {
      return 'The curation log is empty, so the curated result is the original result with a curation record attached.';
    }
    const parts: string[] = [];
    const push = (n: number, singular: string, plural: string): void => {
      if (n > 0) parts.push(`${n} ${n === 1 ? singular : plural}`);
    };
    push(counts.rejected, 'track rejected', 'tracks rejected');
    push(counts.verified, 'track verified', 'tracks verified');
    push(counts.splits, 'track split', 'tracks split');
    push(counts.merges, 'track merge', 'track merges');
    push(counts.tracksCreated, 'track created for a missed comet', 'tracks created for missed comets');
    push(counts.pointsAdded, 'point added', 'points added');
    push(counts.pointsMoved, 'point moved', 'points moved');
    push(counts.pointsDeleted, 'point deleted', 'points deleted');
    const detail = parts.length > 0 ? `: ${parts.join(', ')}` : '';
    return `Replayed ${counts.total} curation operation${counts.total === 1 ? '' : 's'}${detail}.`;
  }

  /** The same in fewer words, for the reply: "Replayed 9 edits: 1 merge, 8 points deleted." */
  function shortCurationCounts(counts: CurationCounts): string {
    if (counts.total === 0) return 'The curation log is empty: the numbers are the original result\'s.';
    const parts: string[] = [];
    const push = (n: number, singular: string, plural: string): void => {
      if (n > 0) parts.push(`${n} ${n === 1 ? singular : plural}`);
    };
    push(counts.rejected, 'track rejected', 'tracks rejected');
    push(counts.verified, 'verified', 'verified');
    push(counts.splits, 'split', 'splits');
    push(counts.merges, 'merge', 'merges');
    push(counts.tracksCreated, 'track added', 'tracks added');
    push(counts.pointsAdded, 'point added', 'points added');
    push(counts.pointsMoved, 'point moved', 'points moved');
    push(counts.pointsDeleted, 'point deleted', 'points deleted');
    return `Replayed ${counts.total} edit${counts.total === 1 ? '' : 's'}${parts.length > 0 ? `: ${parts.join(', ')}` : ''}.`;
  }

  server.registerTool(
    'mt_apply_curation',
    {
      title: 'Recompute a result from a curation log',
      description:
        `Use after the person has reviewed tracks: applies a checked corrections log to its result and writes the corrected result. Pass viewer_bundle_path to rebuild the viewer file for mt_export_viewer.`,
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the result file the corrections were made on. The log records its source; a different result is refused.'),
        curation_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the corrections file exported from the viewer.'),
        output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path for the corrected result. Must end .json.'),
        viewer_bundle_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Also write a corrected viewer file with the frames here (.json). Refused if the source movie is unreadable or changed.'),
        movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path to the movie the result was tracked from, for viewer_bundle_path; results do not record where their movie is.'),
        drop_rejected: z.boolean().optional()
          .describe('Remove rejected tracks from the written file instead of marking them rejected (default false). The reported numbers exclude them either way.'),
        csv_prefix: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path prefix for CSV exports of the corrected result: PREFIX_tracks.csv, PREFIX_points.csv and PREFIX_segments.csv.'),
        omit_detections: z.boolean().optional()
          .describe('Leave the per-detection table out of the written file.'),
        overwrite: z.boolean().optional()
          .describe('Replace output_path if it already exists. Default false.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict(),
      outputSchema: orStillRunning(mtrackApplyCurationResultSchema),
      annotations: {
        title: 'Apply a curation log to a tracking result',
        readOnlyHint: false,
        // `overwrite: true` truncates whatever is at the path, and the hint is
        // static while the behaviour is per-call, so the honest static answer
        // is the destructive one.
        destructiveHint: true,
        idempotentHint: true,
        openWorldHint: false,
      },
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_apply_curation', args, hostExtra, [args.result_path, args.curation_path], extra => timedWithProgress('mt_apply_curation', extra, async () => {
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const resultFile = resolveExistingFile(args.result_path, 'result_path');
        const curationFile = resolveExistingFile(args.curation_path, 'curation_path');
        const resultPath = resultFile.path;
        const curationPath = curationFile.path;
        const resultBefore = fileStamp(resultPath);
        const curationBefore = fileStamp(curationPath);
        if (resultBefore === null || curationBefore === null) {
          throw new Error('result_path and curation_path must remain regular files while the replay is prepared.');
        }
        if (curationFile.bytes > MTRACK_LIMITS.maxInputBytes) {
          throw new Error(
            `curation_path is ${describeBytes(curationFile.bytes)}, over the ${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`,
          );
        }
        const overwrite = args.overwrite === true;
        const outputPath = assertWritableJsonPath(args.output_path, 'output_path', overwrite, 'mtrack.result.v1');
        if (args.csv_prefix !== undefined && !isAbsolute(args.csv_prefix.trim())) {
          throw new Error(`csv_prefix must be an absolute path prefix; received ${JSON.stringify(args.csv_prefix)}.`);
        }
        const csvPrefix = canonicalCsvPrefix(args.csv_prefix, overwrite);
        const bundlePath = args.viewer_bundle_path === undefined ? undefined
          : assertWritableJsonPath(args.viewer_bundle_path, 'viewer_bundle_path', overwrite, 'mtrack.viewer.v1');
        const destinations = [
          { path: outputPath, label: 'output_path' },
          ...(bundlePath === undefined ? [] : [{ path: bundlePath, label: 'viewer_bundle_path' }]),
          ...(csvPrefix === undefined ? [] : csvDestinations(csvPrefix)),
        ];
        const sourceDocument = readMtrackDocument(
          resultPath, 'result_path', MTRACK_RESULT_SCHEMA,
        );
        const protectedInputs: { path: string; label: string }[] = [
          { path: resultPath, label: 'result_path' },
          { path: curationPath, label: 'curation_path' },
        ];
        const sourceRecord = sourceDocument.result.source as Record<string, unknown>;
        const recordedPath = sourceRecord['path'];
        const movieHash = sourceRecord['sha256'];
        const remembered = typeof movieHash === 'string' ? sourceMoviePaths.get(movieHash) : undefined;
        const sibling = typeof sourceRecord['filename'] === 'string'
          && basename(sourceRecord['filename']) === sourceRecord['filename']
          ? join(dirname(resultPath), sourceRecord['filename']) : undefined;
        // The result keeps its movie's checksum and file name, not its path; a
        // connector remembers the paths it tracked only until it restarts.
        const movieName = typeof sourceRecord['filename'] === 'string' ? sourceRecord['filename'] : 'the movie that was tracked';
        let moviePath = args.movie_path !== undefined ? resolveExistingFile(args.movie_path, 'movie_path').path
          : typeof recordedPath === 'string' ? recordedPath : remembered ?? sibling;
        if (args.movie_path !== undefined && typeof movieHash === 'string') {
          const sha256 = await movieSha256(moviePath!, { label: 'movie_path', signal: extra.signal, maxBytes: MTRACK_LIMITS.maxInputBytes });
          if (sha256 !== movieHash) throw new Error(`movie_path is not the movie this result was tracked from (its checksum differs). Pass the original ${movieName}.`);
        }
        if (bundlePath !== undefined && (typeof moviePath !== 'string' || !isAbsolute(moviePath) || !existsSync(moviePath))) {
          throw new Error(typeof moviePath === 'string' && isAbsolute(moviePath)
            ? `The movie this result was tracked from is no longer at ${moviePath}. Pass movie_path, the original ${movieName}, together with viewer_bundle_path.`
            : `The result does not record where its movie is. Pass movie_path, the original ${movieName}, together with viewer_bundle_path.`);
        }
        if (bundlePath !== undefined && typeof moviePath === 'string') moviePath = resolveExistingFile(moviePath, 'recorded source movie').path;
        const movieBefore = bundlePath === undefined || typeof moviePath !== 'string' ? null : fileStamp(moviePath);
        if (typeof moviePath === 'string' && isAbsolute(moviePath) && existsSync(moviePath)) {
          protectedInputs.push({
            path: realpathSync(moviePath),
            label: 'the source movie',
          });
        }
        assertDistinctDestinations(destinations, protectedInputs);

        // Read the log before spawning, so the reply can state what was in it
        // even when the replay fails, and so a malformed file is refused here
        // rather than as a Python traceback.
        const operations = readCurationCounts(curationPath);

        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const argv = buildApplyCurationArgv({
          resultPath,
          curationPath,
          outputPath,
          ...(bundlePath === undefined ? {} : { viewerBundlePath: bundlePath }),
          ...(typeof moviePath === 'string' ? { moviePath } : {}),
          ...(args.drop_rejected === undefined ? {} : { dropRejected: args.drop_rejected }),
          ...(csvPrefix === undefined ? {} : { csvPrefix }),
          ...(args.omit_detections === undefined ? {} : { omitDetections: args.omit_detections }),
        });

        if (fileChangedSince(resultBefore, resultPath)
            || fileChangedSince(curationBefore, curationPath)) {
          throw new Error('A curation input changed while the replay was being prepared. Re-read both files and try again; do not use outputs from this attempt.');
        }

        const bundleBefore = bundlePath === undefined ? null : fileStamp(bundlePath);
        const csvStamps = csvPrefix === undefined ? []
          : csvDestinations(csvPrefix).map(entry => ({ ...entry, before: fileStamp(entry.path) }));
        const outputBefore = fileStamp(outputPath);
        const outcome = await runPython(interpreter.path, argv, {
          cwd: options.root,
          env: childEnvironment(options.root),
          timeoutMs,
          signal: extra.signal,
        });

        if (fileChangedSince(resultBefore, resultPath)
            || fileChangedSince(curationBefore, curationPath)) {
          throw new Error('A curation input changed while Python was applying it. Do not use these outputs.');
        }

        if (movieBefore !== null && typeof moviePath === 'string' && fileChangedSince(movieBefore, moviePath)) {
          throw new Error('The source movie changed during curation; do not use this result or viewer bundle.');
        }

        const base = {
          schema: MTRACK_APPLY_CURATION_SCHEMA,
          interpreter: interpreter.path,
          operations,
          droppedRejected: args.drop_rejected === true,
        };

        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          const stderrTail = diagnosticTail(outcome.stderr, 3500);
          // The replay refuses a log whose declared verdicts disagree with the
          // operations that produce them. That is the most likely failure and
          // it is not a bug, so it gets its own sentence rather than arriving
          // as a bare traceback.
          const sourceMismatch = stderrTail.includes('source_result does not match')
            || stderrTail.includes('cannot be safely matched');
          const statusMismatch = stderrTail.includes('track_status does not match');
          const assistantVerification = statusMismatch
            && stderrTail.includes('verified only by an assistant-authored');
          const explanation = sourceMismatch
            ? 'The curation log was not written against this tracking result. Reopen the matching run and export its curation log; numeric track ids are not transferable between runs.'
            : assistantVerification
            ? 'The log was re-saved by a viewer page that predates operation authors and does not read them, so it recorded an assistant\'s verify_track as a person\'s verification. An assistant\'s verification is only a proposal. Reopen the result in a current viewer (Open log… in Curate mode): A person must verify the tracks named below there, or the assistant can append the operations again with mt_curation_add_ops on the log from before that save. Do not edit the status map by hand.'
            : statusMismatch
            ? 'The curation log was edited outside the viewer: its declared verdicts disagree with its operations. The operations are the record; re-export the log rather than editing its status map.'
            : `mtrack apply-curation exited with code ${outcome.exitCode}.`;
          const structuredContent = mtrackApplyCurationResultSchema.parse({
            ...base,
            status: 'failed',
            outputPath: null,
            document: null,
            notes: [note(explanation)],
          });
          return {
            isError: true,
            structuredContent,
            content: [{ type: 'text', text: boundedLines([explanation, ...stderrTail.split('\n')], 4000, 'Further diagnostics omitted.') }],
          };
        }

        if (verifyWrite(outputBefore, outputPath) !== 'written') {
          const explanation = note(
            `apply-curation exited 0 but did not write ${shortPath(outputPath)}. Treat this as a failure, not a successful replay with a missing file.`,
          );
          const structuredContent = mtrackApplyCurationResultSchema.parse({
            ...base,
            status: 'failed',
            outputPath: null,
            document: null,
            notes: [explanation],
          });
          return { isError: true, structuredContent, content: [{ type: 'text', text: explanation }] };
        }

        const document = readMtrackDocument(outputPath, 'output_path', MTRACK_RESULT_SCHEMA);
        if (bundlePath !== undefined) {
          if (verifyWrite(bundleBefore, bundlePath) !== 'written') throw new Error('Curation wrote the result but did not write a fresh viewer bundle.');
          const bundle = readMtrackDocument(bundlePath, 'viewer_bundle_path', 'mtrack.viewer.v1');
          if (bundle.computedResultId !== document.computedResultId) throw new Error('The curated viewer bundle does not match the curated result.');
        }
        const projected = projectDocument(document);
        const awaiting = tracksAwaitingPerson(document);
        const authorship = authorshipSentence(operations, awaiting);
        const notes = [
          note(`Wrote ${shortPath(outputPath)} (${describeBytes(document.bytes)}).`),
          // The scientific summary and QC use the non_rejected scope whatever
          // drop_rejected is (CONTRACT.md §1); the flag only decides whether
          // the rejected tracks stay in the audit tables of the file.
          note(args.drop_rejected === true
            ? 'Rejected tracks were removed from the file. The summary statistics and QC exclude rejected tracks either way.'
            : 'Rejected tracks stay in the track, point and segment tables with status "rejected", so the rejection remains visible and reversible. The summary statistics and QC exclude them: they use the non_rejected scope whatever drop_rejected is.'),
          ...(authorship === null ? [] : [note(authorship)]),
        ];
        const structuredContent = mtrackApplyCurationResultSchema.parse({
          ...base,
          status: 'applied',
          outputPath,
          ...(bundlePath === undefined ? {} : { viewerBundlePath: bundlePath }),
          tracksAwaitingPerson: awaiting,
          document: projected,
          notes: notes.slice(0, MTRACK_LIMITS.maxNotes),
        });
        const writtenFiles = [outputPath, bundlePath, ...csvStamps.filter(entry => verifyWrite(entry.before, entry.path) === 'written').map(entry => entry.path)];
        // What curation did, once: the growth and event lines leave the curation caveats to this line.
        const counts = growthCounts(document.result);
        const revision = trustRevision(document.result);
        const opened = resultReply(projected, { growthCounts: counts, trustRevision: revision, curationSaidElsewhere: true });
        const assistantInvolved = operations.byAssistant > 0 || (awaiting !== null && awaiting > 0);
        // An assistant's decisions no person has confirmed: the numbers are assistant-curated until one does.
        const unconfirmed = awaiting === null ? operations.byAssistant > 0 : awaiting > 0;
        // The long form, every sentence: kept in the summary file beside the curated result.
        const full = replyWithFiles(opened, [], [], {
          tail: [
            `${describeCurationCounts(operations)}${!assistantInvolved ? '' : ` ${operations.byAssistant} of ${operations.total} by an assistant; ${awaiting === null ? 'the result does not record which tracks await a person' : `${awaiting} track${awaiting === 1 ? ' awaits' : 's await'} a person`}.${awaiting === null ? ' These numbers are assistant-curated until a person confirms or undoes the decisions in the viewer.' : ''}`}`,
            ...(operations.rejected === 0 ? [] : [args.drop_rejected === true
              ? 'Rejected tracks were removed from the file; the statistics leave them out either way.'
              : 'Rejected tracks stay in the tables, marked "rejected"; the statistics leave them out.']),
          ],
          ...(awaiting !== null && awaiting > 0 ? { next: 'These numbers include assistant decisions no person has confirmed; the person confirms or undoes them in the viewer.' } : {}),
        }).split('\n');
        // The reply, at most 60 words above the files: the rates, what was replayed, whether a person
        // must still confirm, one next step. Line 1 leaves its curation clause to the replay line, and
        // the comet rate's checks (edge endings, ceiling) stay in the summary, as mt_track leaves them.
        const firstCaveat = projected.qc.trust?.growth_rate.caveats?.[0] as { code?: unknown } | undefined;
        const lines = opened.lines
          .map((line, index) => (index === 0 && typeof firstCaveat?.code === 'string' && CURATION_CAVEAT_CODES.has(firstCaveat.code)
            && line === growthAnswerLine(projected, counts, revision).line ? growthAnswerLine(projected, counts, revision, '').line : line))
          .filter(line => !/\bnot a catastrophe frequency\.$/u.test(line));
        // Unconfirmed decisions matter only for a rate the reply gives; with both rates withheld there is none.
        const trust = projected.qc.trust;
        const anyQuotable = trust === null || trust === undefined || quotable(trust.growth_rate.status) || quotable(trust.event_rates.status);
        // The step is a person's confirmation in the viewer. With both rates withheld,
        // the rate's own step leads; the count awaiting a person stays in the summary file. The
        // detail comes from mt_summarize: the app's Python may not read the summary file's folder.
        const step = unconfirmed && anyQuotable ? 'the person confirms the edits in the viewer.' : opened.next;
        const detail = `detail: mt_summarize on ${basename(outputPath)}.`;
        const shortWith = (next: string | null): string[] => replyWithFiles({ lines, next: opened.next }, [], [], {
          tail: [
            shortCurationCounts(operations),
          ],
          next,
        }).split('\n');
        // The detail pointer goes only where it keeps the reply within 60 words.
        const pointed = shortWith(step ? `${step.replace(/\.$/u, '')}; ${detail}` : detail);
        const short = pointed.join(' ').split(/\s+/u).filter(Boolean).length <= 60 ? pointed : shortWith(step);
        // Beside the curated result; never over an input, and over an older one only with overwrite.
        const summaryPath = `${outputPath.replace(/\.json$/iu, '')}.summary.txt`;
        let summaryWritten = false;
        if (![resultPath, curationPath, bundlePath, moviePath].includes(summaryPath) && (overwrite || !existsSync(summaryPath))) {
          try { writeFileSync(summaryPath, `${full.join('\n')}\n`); summaryWritten = true; } catch { summaryWritten = false; }
        }
        return {
          structuredContent,
          content: [{
            type: 'text',
            // Without its summary file the reply keeps every sentence.
            text: [...(summaryWritten ? short : full), '', 'Files', ...(summaryWritten ? [summaryPath] : []),
              ...writtenFiles.filter((path): path is string => typeof path === 'string' && path !== '')].join('\n'),
          }],
        };
      } catch (error) {
        return failure(error);
      }
    })),
  );

  // ------------------------------------------------ suggest / check / methods

  async function runAppTool(
    action: 'suggest' | 'check' | 'methods', request: Record<string, unknown>,
    timeoutS: number | undefined, signal: AbortSignal,
  ): Promise<Record<string, unknown>> {
    const interpreter = await resolveInterpreterForRequest(process.env, options.root, signal);
    const temporary = writePrivateJson('mtrack-analysis-', 'request.json', request);
    try {
      const outcome = await runPython(interpreter.path, buildAppToolArgv(action, temporary.path), {
        cwd: options.root, env: childEnvironment(options.root), signal,
        timeoutMs: timeoutS === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs
          : Math.min(MTRACK_LIMITS.maxTrackTimeoutMs, timeoutS * 1000),
      });
      if (outcome.exitCode !== 0) {
        throwIfAnswer(outcome);
        throw new Error(`mtrack ${action} failed: ${diagnosticTail(outcome.stderr, 1800)}`);
      }
      const report = lastJsonObject(outcome.stdout);
      if (report === null) throw new Error(`mtrack ${action} returned no report.`);
      return report;
    } finally {
      rmSync(temporary.directory, { recursive: true, force: true });
    }
  }

  // mt_track's assay input names every band; the tools that pass it on point there.
  const sharedAssayInput = z.enum(TRACK_ASSAYS).optional()
    .describe('What was imaged, one of mt_track\'s assay values; pass it only when the person has said.');

  const movieSelectionInput = z.object({
    movie_path: trackInput.shape.movie_path,
    axes: trackInput.shape.axes, z: trackInput.shape.z, channel: trackInput.shape.channel,
    series: seriesInput,
    first_frame: trackInput.shape.first_frame, last_frame: trackInput.shape.last_frame,
    max_frames: trackInput.shape.max_frames,
    pixel_size_um: trackInput.shape.pixel_size_um, frame_interval_s: trackInput.shape.frame_interval_s,
    background: trackInput.shape.background, method: trackInput.shape.method,
    timeout_s: trackInput.shape.timeout_s,
  }).strict();
  const selectionOrder = (value: { first_frame?: number | undefined; last_frame?: number | undefined }, ctx: z.RefinementCtx): void => {
    if (value.last_frame !== undefined && value.last_frame < (value.first_frame ?? 0)) {
      ctx.addIssue({ code: 'custom', path: ['last_frame'], message: 'last_frame must be at least first_frame.' });
    }
  };
  const readOnlyAnalysis = { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false };

  const mtSuggestTool = server.registerTool('mt_suggest', {
    title: 'Suggest a detection threshold and spot size',
    description: `Use for "what threshold should I use" or before tracking an unfamiliar movie: measures a starting detection threshold and spot size on the chosen frames. Look at its detection overlay before accepting the suggestion.`,
    inputSchema: movieSelectionInput.superRefine(selectionOrder),
    outputSchema: orStillRunning(mtrackSuggestResultSchema), annotations: readOnlyAnalysis,
  }, async (args, hostExtra) => longCall('mt_suggest', args, hostExtra, [args.movie_path], extra => timedWithProgress('mt_suggest', extra, async () => {
    try {
      const movie = describeMovie(args.movie_path);
      const before = fileStamp(movie.path);
      // The planes and channels the suggestion was measured on, read beside it (one time point).
      const [suggestRun, describeRun] = await Promise.allSettled([
        runAppTool('suggest', { ...args, movie_path: movie.path }, args.timeout_s, extra.signal),
        // Read with the call's axes, so the lines name the planes and channels the suggestion used.
        describeMovieFile(options.root, movie.path, extra.signal, args.axes, args.series),
      ]);
      // Python's answer from either run is the reply; otherwise the suggestion's own failure is.
      for (const settled of [suggestRun, describeRun]) {
        if (settled.status === 'rejected' && settled.reason instanceof PythonAnswer) throw settled.reason;
      }
      if (suggestRun.status === 'rejected') throw suggestRun.reason;
      const suggested = suggestRun.value;
      const described = describeRun.status === 'fulfilled' ? describeRun.value : null;
      const report = mtrackSuggestResultSchema.parse(suggested);
      if (before === null || fileChangedSince(before, movie.path)) throw new Error('The source movie changed during the suggestion; retry on a completed movie.');
      const suggestion = report.suggestion;
      const reliable = suggestion.noise_response_measurable && suggestion.knee_found;
      const count = (key: string): number => { const value = described?.report[key]; return typeof value === 'number' && value > 1 ? value : 0; };
      const nZ = count('n_z_planes');
      const nChannels = count('n_channels');
      const opened = seriesSelectionLine(report.series ?? described?.report.series);
      const selection = [
        ...(opened ? [opened] : []),
        ...(nZ === 0 ? [] : [typeof args.z === 'number'
          ? `Z: measured on plane ${args.z} of ${nZ} (planes count from 0).`
          : `Z: measured on the ${nZ} planes merged into one image; for one plane, pass z=0 to ${nZ - 1}.`]),
        ...(nChannels === 0 ? [] : [channelLine(args.channel ?? 0, nChannels)]),
      ];
      return { structuredContent: report, content: [{ type: 'text', text:
        `Detection threshold: ${suggestion.threshold_snr} (plausible ${suggestion.plausible_range.join('-')}; noise floor ${suggestion.threshold_floor}); comet size sigma ${shortNumber(suggestion.sigma_px)} px; `
        + (reliable ? 'a starting point.\n' : 'an uncertain starting point: the movie shows no clear knee or noise level.\n')
        + selection.map(line => `${line}\n`).join('')
        + `Next: call mt_track with threshold_snr ${suggestion.threshold_snr} and the same movie selection, then look at the detection overlay.` }] };
    } catch (error) { return failure(error); }
  })));

  // Check files use the same bounded readers and output guards as other analysis tools.
  function checkBesideResult(resultPath: string): string {
    if (!/\.json$/iu.test(resultPath)) throw new Error('The result path must end in .json to name its check file.');
    return resultPath.replace(/\.json$/iu, '.check.json');
  }

  function readCheckFile(rawPath: string): z.infer<typeof mtrackCheckResultSchema> {
    const file = resolveExistingFile(rawPath, 'check_path');
    assertWithinInputLimit(file, 'check_path');
    const origin = { label: 'check_path', file: file.path };
    const parsed = parseJsonText(decodeJsonBytes(readFileSync(file.path), origin), origin);
    const checked = mtrackCheckResultSchema.safeParse(parsed);
    if (!checked.success) throw new Error(`This file is not a valid mtrack.check.v1 report: ${printableTrustText(file.path)}.`);
    return checked.data;
  }

  function printableThresholdCheck(report: z.infer<typeof mtrackCheckResultSchema>): Pick<z.infer<typeof mtrackCheckResultSchema>, 'threshold_runs' | 'threshold_sweep' | 'threshold_conclusion'> {
    return {
      ...(report.threshold_runs === undefined ? {} : { threshold_runs: report.threshold_runs.map(run => ({
        ...run, growth_rate: {
          ...run.growth_rate, line: checkedTrustLine('growth_rate', run.growth_rate.status, run.growth_rate.line),
        },
      })) }),
      ...(report.threshold_sweep === undefined ? {} : { threshold_sweep: report.threshold_sweep === null ? null : {
        ...report.threshold_sweep, not_run_reason: report.threshold_sweep.not_run_reason === null ? null
          : printableTrustText(report.threshold_sweep.not_run_reason),
      } }),
      ...(report.threshold_conclusion === undefined ? {} : { threshold_conclusion: printableTrustText(report.threshold_conclusion) }),
    };
  }

  const CHECK_SWEEP_KEYS = {
    linking: ['runs', 'spread', 'conclusion', 'factors', 'simulated_comparison'],
    threshold: ['threshold_sweep', 'threshold_runs', 'threshold_spread', 'threshold_conclusion'],
  } as const;
  const CHECK_IDENTITY_KEYS = ['source_sha256', 'selection', 'analysis_options', 'source_tree_sha256', 'movie', 'detection', 'detector_settings', 'reference'] as const;

  /** The check file after one call: this call's sweep, plus the other sweep as an earlier call left it, each with the identity it was run on. */
  function mergeCheckReports(
    existing: z.infer<typeof mtrackCheckResultSchema> | undefined, incoming: z.infer<typeof mtrackCheckResultSchema>,
  ): z.infer<typeof mtrackCheckResultSchema> {
    const merged: Record<string, unknown> = { ...incoming };
    const ran = new Set<'linking' | 'threshold'>(incoming.sweeps ?? ['linking']);
    const identities: Record<string, unknown> = { ...incoming.identities };
    if (existing !== undefined) {
      const earlier = existing.sweeps ?? ['linking'];
      for (const name of ['linking', 'threshold'] as const) {
        if (ran.has(name) || !earlier.includes(name)) continue;
        for (const key of CHECK_SWEEP_KEYS[name]) {
          if (key in existing) merged[key] = (existing as Record<string, unknown>)[key]; else delete merged[key];
        }
        identities[name] = existing.identities?.[name]
          ?? Object.fromEntries(CHECK_IDENTITY_KEYS.filter(key => key in existing).map(key => [key, (existing as Record<string, unknown>)[key]]));
        ran.add(name);
      }
    }
    merged['sweeps'] = (['linking', 'threshold'] as const).filter(name => ran.has(name));
    if (Object.keys(identities).length > 0) {
      merged['identities'] = Object.fromEntries((['linking', 'threshold'] as const).filter(name => name in identities).map(name => [name, identities[name]]));
    }
    return merged as z.infer<typeof mtrackCheckResultSchema>;
  }

  const checkInput = movieSelectionInput.extend({
      vary: z.enum(['linking', 'threshold']).optional()
        .describe('Which sweep: linking (default) or threshold. A threshold sweep detects again at each threshold and takes longer; send it as its own call.'),
      result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
        .describe('Absolute path of the tracking result; the check is saved beside it for mt_methods.'),
      threshold_snr: trackInput.shape.threshold_snr, sigma_px: trackInput.shape.sigma_px,
      max_distance_px: trackInput.shape.max_distance_px, max_speed_um_min: trackInput.shape.max_speed_um_min,
      max_gap_frames: trackInput.shape.max_gap_frames, min_track_length_frames: trackInput.shape.min_track_length_frames,
      link_method: trackInput.shape.link_method, assay: sharedAssayInput,
      correct_drift: trackInput.shape.correct_drift, marker_mode: trackInput.shape.marker_mode,
      coordinate_source: trackInput.shape.coordinate_source, projection: trackInput.shape.projection,
      orientation_source: trackInput.shape.orientation_source, growth_direction_yx: trackInput.shape.growth_direction_yx,
      pause_speed_um_min: trackInput.shape.pause_speed_um_min, n_sigma_pause: trackInput.shape.n_sigma_pause,
      min_displacement_um: trackInput.shape.min_displacement_um, min_segment_frames: trackInput.shape.min_segment_frames,
      max_internal_gap_frames: trackInput.shape.max_internal_gap_frames, penalty_scale: trackInput.shape.penalty_scale,
    }).superRefine(selectionOrder);

  server.registerTool('mt_check', {
    title: 'Check sensitivity to linking distance or detection threshold',
    description: `Use for "can I trust this rate": tracks the movie at 0.75, 1 and 1.5 times the linking distance (adding 0.9 and 1.1 when only 1x gives a rate) and reports how far the growth rate moves. vary "threshold" varies detection instead; send it as its own call. With result_path it saves the check beside the result for mt_methods.`,
    inputSchema: checkInput,
    outputSchema: orStillRunning(mtrackCheckResultSchema), annotations: { ...readOnlyAnalysis, readOnlyHint: false },
  }, async (args, hostExtra) => longCall('mt_check', args, hostExtra, [args.movie_path, args.result_path],
    extra => timedWithProgress('mt_check', extra, () => mtCheck(args, extra))));

  /** One mt_check call: a sweep, the file it adds to, and the reply. */
  async function mtCheck(args: z.infer<typeof checkInput>, extra: RequestHandlerExtra<ServerRequest, ServerNotification>): Promise<CallToolResult> {
    try {
      const movie = describeMovie(args.movie_path);
      const before = fileStamp(movie.path);
      const result = args.result_path === undefined ? undefined : readMtrackDocument(args.result_path, 'result_path', MTRACK_RESULT_SCHEMA);
      const rawCheckPath = result === undefined ? join(createOutputRunDirectory('track'), 'check.json') : checkBesideResult(result.path!);
      const checkPath = assertWritableJsonPath(rawCheckPath, 'check output', true, 'mtrack.check.v1');
      // Empty or malformed files are also refused: only a check report is derived output.
      const existing = existsSync(checkPath) ? readCheckFile(checkPath) : undefined;
      const checkBefore = fileStamp(checkPath);
      assertDistinctDestinations([{ path: checkPath, label: 'check output' }], [
        { path: movie.path, label: 'movie' }, ...(result === undefined ? [] : [{ path: result.path!, label: 'result' }]),
      ]);
      const { result_path: _resultPath, vary, ...request } = args;
      // With the result, Python checks the image the result measured and refuses another one before anything is saved.
      const returned = mtrackCheckResultSchema.parse(await runAppTool('check', {
        ...request, only: vary ?? 'linking', movie_path: movie.path, ...(result === undefined ? {} : { result_path: result.path }),
      }, args.timeout_s, extra.signal));
      if (before === null || fileChangedSince(before, movie.path)) throw new Error('The source movie changed during the linking check, so its rates are unreliable.');
      if (checkBefore === null ? lstatSync(checkPath, { throwIfNoEntry: false }) !== undefined : fileChangedSince(checkBefore, checkPath)) {
        throw new Error('The check file changed while tracking. Run mt_check again.');
      }
      // Persist the Python report before display-only trust projection; the file keeps the sweep an earlier call added.
      replaceSaveAtomically(checkPath, `${JSON.stringify(mergeCheckReports(existing, returned))}\n`);
      // Python writes these from its own runs, but the conclusion is printed and
      // each run's trust line reaches the assistant, so they get the siblings'
      // one-line and status-prefix treatment too.
      const report = {
        ...returned,
        runs: returned.runs.map(run => ({ ...run, growth_rate: {
          ...run.growth_rate, line: checkedTrustLine('growth_rate', run.growth_rate.status, run.growth_rate.line),
        } })),
        conclusion: printableTrustText(returned.conclusion),
        ...printableThresholdCheck(returned),
        check_path: printableTrustText(checkPath),
      };
      const linkingRan = (returned.sweeps ?? ['linking']).includes('linking');
      // One run per line at mt_track's precision; a withheld run gives its reason's first clause,
      // since its own re-run advice is what the sweep already did. Segment and track counts stay in the check file.
      const firstClause = (line: string): string => line.replace(/^Growth rate [a-z ]+?: /u, '').split(/: |; /u)[0]!.replace(/\.$/u, '');
      const runText = (growth: typeof report.runs[number]['growth_rate']): string => (
        growth.median_um_min === null || !quotable(growth.status)
          ? `${statusWords(growth.status)}, ${shortNumbers(firstClause(growth.line))}`
          : `${shortNumber(growth.median_um_min)} µm/min, ${statusWords(growth.status)}`
      );
      const rangeLine = (
        what: string, spread: { percent_of_reference: number | null; median_low_um_min?: number | null; median_high_um_min?: number | null },
        settings: readonly { label: string; rated: boolean }[],
        unratedSaidElsewhere = false,
      ): string => {
        const rated = settings.filter(setting => setting.rated).map(setting => setting.label);
        const unrated = settings.filter(setting => !setting.rated).map(setting => setting.label);
        const withheld = unrated.length && !unratedSaidElsewhere ? `; no rate at ${unrated.join(', ')}` : '';
        if (spread.percent_of_reference === null || rated.length < 2) {
          return `Growth rate across ${what}: ${rated.length} of ${settings.length} runs gave a rate, too few for a spread${withheld}.`;
        }
        const range = `${shortNumber(spread.median_low_um_min ?? 0)} to ${shortNumber(spread.median_high_um_min ?? 0)} µm/min`;
        // Some settings gave no rate and the next line names them: the count leads, so a small
        // spread over the few that did is not read as the whole sweep's.
        if (unrated.length && unratedSaidElsewhere) {
          return `${rated.length} of ${settings.length} ${what} gave a rate: ${range} over ${rated[0]} to ${rated.at(-1)}, ${spread.percent_of_reference.toFixed(1)}% apart.`;
        }
        return `Growth rate across ${what} ${rated[0]} to ${rated.at(-1)}: ${range}, ${spread.percent_of_reference.toFixed(1)}% apart${withheld}.`;
      };
      const opened = seriesSelectionLine(objectValue(returned['movie'])?.series);
      const lines: string[] = opened ? [opened] : [];
      if (linkingRan) {
        const runs = [...report.runs].sort((a, b) => (a.linking_distance_px ?? 0) - (b.linking_distance_px ?? 0));
        const px = (value: number | null) => (value === null ? 'unrecorded distance' : `${value.toFixed(1)} px`);
        const rated = (run: typeof runs[number]) => run.growth_rate.median_um_min !== null && quotable(run.growth_rate.status);
        lines.push(rangeLine('linking distances', report.spread, runs.map(run => ({ label: px(run.linking_distance_px), rated: rated(run) })), true));
        // Each run without a rate, grouped by its reason's first clause in a few words; every run's
        // rate, counts and full reason stay in the check file the reply lists.
        const shortReason = (growth: typeof runs[number]['growth_rate']): string => {
          const clause = shortNumbers(firstClause(growth.line));
          if (/^steps between frames reach the\b/iu.test(clause)) return 'too short for the comets\' steps';
          if (/^(?:spots are too close together|crowded spots make speeds and rates unreliable)\b/iu.test(clause)) return 'spots too close together';
          return `${statusWords(growth.status)}, ${clause}`;
        };
        const reasons = new Map<string, string[]>();
        for (const run of runs.filter(run => !rated(run))) {
          const reason = shortReason(run.growth_rate);
          reasons.set(reason, [...(reasons.get(reason) ?? []), px(run.linking_distance_px)]);
        }
        if (reasons.size > 0) {
          lines.push(`No rate at ${[...reasons].map(([reason, labels]) => `${labels.join(' and ')} (${reason})`).join(', ')}.`);
        }
        // The sentence on added runs repeats the lines above.
        const conclusion = shortNumbers(report.conclusion).split(/(?<=\.) /u).filter(sentence => !/ were added because /u.test(sentence));
        if (conclusion.length) lines.push(conclusion.join(' '));
      }
      const thresholdRuns = report.threshold_runs ?? [];
      if (thresholdRuns.length > 0) {
        if (report.threshold_spread !== undefined) {
          lines.push(rangeLine('detection thresholds', report.threshold_spread, [...thresholdRuns]
            .sort((a, b) => a.threshold_snr - b.threshold_snr)
            .map(run => ({ label: `${run.threshold_snr}`, rated: run.growth_rate.median_um_min !== null && quotable(run.growth_rate.status) }))));
        }
        for (const run of thresholdRuns) {
          const source = run.threshold_source;
          const origin = source === 'used' ? 'as tracked' : source?.startsWith('suggest_range') ? 'plausible range'
            : source?.startsWith('fallback') ? `${run.factor.toFixed(2).replace(/0+$/u, '').replace(/\.$/u, '')}x the threshold used` : '';
          const tags = [origin, ...(run.below_noise_floor ? ['may mark noise as comets'] : [])].filter(Boolean);
          lines.push(printableTrustText(`Threshold ${run.threshold_snr}${tags.length ? ` (${tags.join(', ')})` : ''}: ${runText(run.growth_rate)}.`));
        }
      }
      if (report.threshold_sweep?.not_run_reason) lines.push(report.threshold_sweep.not_run_reason);
      // The first line already gives the thresholds' range and the run as tracked its threshold.
      else if (report.threshold_conclusion) {
        lines.push(shortNumbers(report.threshold_conclusion).replace(/ \([\d.]+ threshold\)/u, '').replace(/ over thresholds [\d.]+ to [\d.]+(?=\.)/u, ''));
      }
      lines.push('', 'Files', report.check_path);
      return { structuredContent: report, content: [{ type: 'text', text: lines.join('\n') }] };
    } catch (error) { return failure(error); }
  }

  server.registerTool('mt_methods', {
    title: 'Write the recorded analysis methods',
    description: `Use for "write the methods": returns a methods paragraph built only from the settings and provenance a result records. Pass its corrections log to describe the reviewed tracks.`,
    inputSchema: z.object({
      result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
        .describe('Absolute path to the result file to describe.'),
      curation_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
        .describe('Absolute path to the corrections log applied to it, to describe the reviewed tracks.'),
      // Listed as a plain object: its full schema (4 KB of the tool list) is
      // checked in the handler, with the SDK's own wording for a bad argument.
      linking_check: z.looseObject({}).optional()
        .describe('Leave out; give check_path instead. A check for another source or settings is refused.'),
      check_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
        .describe('Absolute path of a check file from mt_check. Omit to use the one beside the result when no corrections are applied.'),
      timeout_s: trackInput.shape.timeout_s,
    }).strict(),
    outputSchema: mtrackMethodsResultSchema, annotations: readOnlyAnalysis,
  }, async (args, extra) => timedWithProgress('mt_methods', extra, async () => {
    try {
      if (args.check_path !== undefined && args.linking_check !== undefined) throw new Error('Give either check_path or linking_check, not both.');
      const result = readMtrackDocument(args.result_path, 'result_path', MTRACK_RESULT_SCHEMA);
      const curationPath = args.curation_path === undefined ? undefined : resolveExistingFile(args.curation_path, 'curation_path').path;
      if (curationPath !== undefined) readCurationCounts(curationPath);
      const sibling = /\.json$/iu.test(result.path!) ? checkBesideResult(result.path!) : undefined;
      const foundCheck = args.check_path === undefined && args.linking_check === undefined && sibling !== undefined && existsSync(sibling);
      const checkPath = args.check_path !== undefined ? resolveExistingFile(args.check_path, 'check_path').path
        : foundCheck ? sibling : undefined;
      const { check_path: _checkPath, ...request } = args;
      let given: z.infer<typeof mtrackCheckResultSchema> | undefined;
      if (args.linking_check !== undefined) {
        const parsed = mtrackCheckResultSchema.safeParse(args.linking_check);
        if (!parsed.success) {
          throw new Error(`Input validation error: Invalid arguments for tool mt_methods: ${parsed.error.issues
            .map(issue => `linking_check.${issue.path.join('.')}: ${issue.message}`).join('; ')}`);
        }
        given = parsed.data;
      }
      const check = checkPath === undefined ? given : readCheckFile(checkPath);
      let returned: z.infer<typeof mtrackMethodsResultSchema>;
      try {
        returned = mtrackMethodsResultSchema.parse(await runAppTool('methods', { ...request, result_path: result.path,
          ...(check === undefined ? {} : { linking_check: check }),
          ...(curationPath === undefined ? {} : { curation_path: curationPath }) }, args.timeout_s, extra.signal));
      } catch (error) {
        // Python's answer is the reply as it stands: nothing is added to it.
        if (error instanceof PythonAnswer) throw error;
        const message = error instanceof Error ? error.message : String(error);
        const identity = /ValueError: (This check[^\r\n]*)/u.exec(message)?.[1];
        if (checkPath !== undefined) throw new Error(`${printableTrustText(identity ?? message)} Check file: ${printableTrustText(checkPath)}`);
        if (identity !== undefined) throw new Error(printableTrustText(identity));
        throw error;
      }

      // The trust block is the result file's (or the replayed curation's) and
      // the paragraph quotes recorded settings, so both get the projection the
      // sibling tools apply: controls become spaces, and a line whose opening
      // contradicts its status is replaced by the connector's own. The text and
      // structuredContent share it, because an assistant reads both.
      const trust = projectTrust({ trust: returned.trust });
      const paragraph = printableTrustText(returned.paragraph) || 'No printable methods paragraph was returned.';
      const report = mtrackMethodsResultSchema.parse({ ...returned, paragraph, trust });
      // Keep trust lines in `structuredContent`. In the text, remove source-tree hashes in
      // both supported formats and omit the software sentence if the paragraph already
      // names the version.
      let shown = paragraph.replace(/ \(source tree [0-9a-f]{6,}\)|,? source tree [0-9a-f]{6,}/gu, '');
      const software = /\s*Software: (mtrack [^\s,]+?)\.?$/u.exec(shown);
      if (software !== null && shown.slice(0, software.index).includes(software[1]!)) shown = shown.slice(0, software.index);
      const lines = [shown];
      if (trust === null) lines.push('', ...trustLines(projectDocument(result)));
      for (const name of checkPath === undefined ? [] : report.check_left_out ?? []) {
        lines.push(`Left out: the ${name} sweep in the check file ran on a different movie or settings. Run mt_check again with vary ${JSON.stringify(name)}.`);
      }
      return { structuredContent: report, content: [{ type: 'text', text: [...lines, '', 'Files', ...new Set([result.path, ...(curationPath ? [curationPath] : []), ...(checkPath === undefined ? [] : [printableTrustText(checkPath)])])].join('\n') }] };
    } catch (error) { return failure(error); }
  }));

  // --------------------------------------------------- mt_curation_add_ops

  /** One line of printable text, for names recorded verbatim in a log. */
  // Lengths count characters (code points), as Python's len() does; the
  // UTF-16 bound of twice that keeps the published schema's maxLength honest.
  const oneLine = (label: string, maximum: number) => z.string().trim().min(1).max(maximum * 2)
    .refine(value => [...value].length <= maximum, { message: `${label} must be at most ${maximum} characters` })
    .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: `${label} must be one line of printable text` });

  /** Write a private 0600 JSON file inside a fresh 0700 temporary directory. */
  function writePrivateJson(prefix: string, name: string, value: unknown): { directory: string; path: string } {
    const directory = createOutputTemporaryDirectory(prefix);
    const path = join(directory, name);
    writeFileSync(path, `${JSON.stringify(value)}\n`, { encoding: 'utf8', flag: 'wx', mode: 0o600 });
    return { directory, path };
  }

  /** The last stdout line as a JSON object, or null when there is none. */
  function lastJsonObject(stdout: string): Record<string, unknown> | null {
    const line = stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1);
    if (!line) return null;
    try {
      const parsed: unknown = JSON.parse(line);
      return objectValue(parsed);
    } catch {
      return null;
    }
  }

  const idList = (value: unknown): number[] => (
    Array.isArray(value)
      ? value.filter((entry): entry is number => Number.isInteger(entry) && entry >= 0).slice(0, 100)
      : []
  );

  /** Python's four review lists, renamed for the receipt. */
  function reviewLists(source: Record<string, unknown> | null, total: unknown) {
    const needs = idList(source?.['needs_human_review_track_ids']);
    return {
      nTracks: typeof total === 'number' && Number.isInteger(total) && total >= 0 ? total : needs.length,
      assistantProposedTrackIds: idList(source?.['assistant_proposed_track_ids']),
      assistantRejectedUnconfirmedTrackIds: idList(source?.['assistant_rejected_unconfirmed_track_ids']),
      assistantChangedUnreviewedTrackIds: idList(source?.['assistant_changed_unreviewed_track_ids']),
      needsHumanReviewTrackIds: needs,
    };
  }

  function idText(ids: readonly number[], total: number): string {
    if (ids.length === 0) return 'none';
    return `${ids.join(', ')}${total > ids.length ? ` (and ${total - ids.length} more)` : ''}`;
  }

  /**
   * One of the three assistant sub-lists. Python cuts every id list at 100
   * entries and sets one `truncated` flag for the whole report, with no count
   * per sub-list, so a full-length sub-list may be cut. The reply marks such a
   * list instead of presenting it as complete.
   */
  function subListText(source: Record<string, unknown> | null, key: string, truncated: boolean): { text: string; cut: boolean } {
    const raw = source?.[key];
    const ids = idList(raw);
    const cut = (Array.isArray(raw) && raw.length > ids.length) || (truncated && ids.length >= 100);
    return {
      text: cut ? `${idText(ids, ids.length)} (first ${ids.length} shown; Python did not report how many more)` : idText(ids, ids.length),
      cut,
    };
  }

  function truncationNote(anyListCut: boolean): string {
    return anyListCut
      ? 'Python cut one or more id lists at 100 entries. The track totals in this reply are complete; a list marked "first 100 shown" is not, and its full length was not reported.'
      : 'Python cut one or more id lists at 100 entries; every list above that was cut states how many more it holds.';
  }

  const MAX_OPERATIONS_JSON_BYTES = 1024 * 1024;

  const curationOperationSchema = z.object({
    op: z.string().min(1).max(64),
  }).passthrough();

  server.registerTool(
    'mt_curation_add_ops',
    {
      title: 'Append assistant curation operations to a log',
      description:
        `Use when the person asks to reject, verify, split or merge tracks, or move or add points: records the edits as the assistant's in a corrections log, pending a person's confirmation. If an edit would override a person's decision, nothing is written: only the person can make that change, in the viewer. Then run mt_apply_curation.`,
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the result file the corrections log belongs to.'),
        curation_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path to an existing corrections log to extend. Omit to start a new log for result_path.'),
        output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path for the new log. Must end in .json and differ from every input.'),
        operations: z.array(curationOperationSchema).min(1).max(500)
          .describe('1 to 500 operations: {"op":"reject_track","track_id":3}; restore_track and verify_track alike; {"op":"merge_tracks","track_id":9,"from_track_id":4}; {"op":"split_track","track_id":4,"at_frame":9}; {"op":"move_point","track_id":2,"frame":3,"y_px":61.9,"x_px":24.2}, add_point alike; {"op":"delete_point","track_id":2,"frame":5}; {"op":"new_track","frame":7,"y_px":33,"x_px":51.5}. Or by criterion: {"op":"reject_track","select":{"criterion":"frame_span_below","parameters":{"frames":5},"expect_track_ids":[8,12]}}.'),
        author_name: oneLine('author_name', 200)
          .describe('Name of the assistant writing these operations, for example "Claude". Recorded with author kind "assistant" on each operation.'),
        curator: oneLine('curator', 200).optional()
          .describe('The person responsible for the review, for a new log only; refused together with curation_path.'),
        regions_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path to the regions record from mt_regions, read by a region_membership selection.'),
        overwrite: z.boolean().optional()
          .describe('Replace output_path if it exists. Default false. An input is never replaced.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict().superRefine((value, context) => {
        if (value.curator !== undefined && value.curation_path !== undefined) {
          context.addIssue({
            code: 'custom', path: ['curator'],
            message: 'curator is set only when a new log is started; omit it when extending curation_path',
          });
        }
      }),
      outputSchema: mtrackCurationAddOpsResultSchema,
      annotations: {
        title: 'Append assistant curation operations',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_curation_add_ops', extra, async () => {
      let temporaryDirectory: string | undefined;
      try {
        // One deadline for the whole call: the run and the output receipt draw
        // on it (call-deadline.ts).
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const deadline = callDeadline(timeoutMs);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const resultFile = resolveExistingFile(args.result_path, 'result_path');
        readMtrackDocument(resultFile.path, 'result_path', MTRACK_RESULT_SCHEMA);
        const curationFile = args.curation_path === undefined
          ? undefined
          : resolveExistingFile(args.curation_path, 'curation_path');
        const regionsFile = args.regions_path === undefined
          ? undefined
          : resolveExistingFile(args.regions_path, 'regions_path');
        for (const file of [curationFile, regionsFile]) {
          if (file !== undefined && file.bytes > MTRACK_LIMITS.maxInputBytes) {
            throw new Error(`${basename(file.path)} is ${describeBytes(file.bytes)}, over the ${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`);
          }
        }
        const overwrite = args.overwrite === true;
        const outputPath = assertWritableJsonPath(args.output_path, 'output_path', overwrite, 'mtrack.curation.v1');
        const protectedInputs = [
          { path: resultFile.path, label: 'result_path' },
          ...(curationFile === undefined ? [] : [{ path: curationFile.path, label: 'curation_path' }]),
          ...(regionsFile === undefined ? [] : [{ path: regionsFile.path, label: 'regions_path' }]),
        ];
        assertDistinctDestinations([{ path: outputPath, label: 'output_path' }], protectedInputs);

        const operationsText = JSON.stringify(args.operations);
        if (Buffer.byteLength(operationsText, 'utf8') > MAX_OPERATIONS_JSON_BYTES) {
          throw new Error(`operations serialise to more than ${describeBytes(MAX_OPERATIONS_JSON_BYTES)}; split them across calls.`);
        }
        const ops = writePrivateJson('mtrack-curation-ops-', 'operations.json', args.operations);
        temporaryDirectory = ops.directory;
        const argv = buildCurationAddOpsArgv({
          resultPath: resultFile.path,
          ...(curationFile === undefined ? {} : { curationPath: curationFile.path }),
          opsPath: ops.path,
          outputPath,
          authorName: args.author_name,
          ...(args.curator === undefined ? {} : { curator: args.curator }),
          ...(regionsFile === undefined ? {} : { regionsPath: regionsFile.path }),
          overwrite,
        });
        const inputStamps = protectedInputs.map(input => ({ ...input, before: fileStamp(input.path) }));
        const outputBefore = fileStamp(outputPath);
        const startedAt = Date.now();
        const runMs = deadline.remainingMs();
        if (runMs <= 0) throw limitPassedBeforeRun(deadline, 'mt_curation_add_ops');
        const outcome = await runPython(interpreter.path, argv, {
          cwd: options.root,
          env: childEnvironment(options.root),
          timeoutMs: runMs,
          signal: extra.signal,
        });
        for (const input of inputStamps) {
          if (fileChangedSince(input.before, input.path)) {
            throw new Error(`${input.label} changed while the operations were being checked. Do not use the output; re-run once the file is stable.`);
          }
        }
        if (outcome.timedOut) {
          throw new Error(`mtrack.curation add-ops exceeded ${Math.round(timeoutMs / 1000)} s and was terminated.`);
        }
        throwIfAnswer(outcome);
        const report = lastJsonObject(outcome.stdout);
        const base = {
          schema: MTRACK_CURATION_ADD_OPS_SCHEMA,
          interpreter: interpreter.path,
          resultPath: resultFile.path,
          curationPath: curationFile?.path ?? null,
          outputPath,
          author: { kind: 'assistant' as const, name: args.author_name },
        };
        if (outcome.exitCode !== 0) {
          if (report?.['schema'] !== MTRACK_CURATION_ADD_OPS_REPORT_SCHEMA || report['status'] !== 'refused') {
            throw new Error(
              `mtrack.curation add-ops exited with code ${outcome.exitCode}${outcome.signal ? ` (signal ${outcome.signal})` : ''}.\n${diagnosticTail(outcome.stderr, 3000)}`,
            );
          }
          if (verifyWrite(outputBefore, outputPath) === 'written') {
            throw new Error(`mtrack.curation add-ops refused the operations but ${outputPath} changed. Inspect it before using it.`);
          }
          const error = String(report['error'] ?? 'refused').slice(0, 4000);
          const index = Number.isInteger(report['operation_index']) ? report['operation_index'] as number : null;
          const structuredContent = mtrackCurationAddOpsResultSchema.parse({
            ...base,
            status: 'refused',
            error,
            operationIndex: index,
            durationMs: Date.now() - startedAt,
          });
          const where = index === null ? 'Python refused the request' : `Python refused operation ${index} (0-based)`;
          return {
            isError: true,
            structuredContent,
            content: [{
              type: 'text',
              text: boundedLines([`${where}, so no operation was appended and nothing was written: ${error}`], 4500, 'The complete refusal is in structuredContent.error.'),
            }],
          };
        }
        if (report?.['schema'] !== MTRACK_CURATION_ADD_OPS_REPORT_SCHEMA || report['status'] !== 'written') {
          throw new Error('mtrack.curation add-ops exited 0 without its mtrack.curation.add_ops.v1 report.');
        }
        if (verifyWrite(outputBefore, outputPath) !== 'written') {
          throw new Error(`mtrack.curation add-ops reported success but did not write ${outputPath}.`);
        }
        const counts = objectValue(report['track_status_counts']);
        const needs = objectValue(report['needs_human_review']);
        const strings = (value: unknown): string[] => (
          Array.isArray(value)
            ? value.filter((entry): entry is string => typeof entry === 'string').slice(0, 100).map(entry => entry.slice(0, 2000))
            : []
        );
        const count = (value: unknown): number | null => (
          typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null
        );
        const warnings = strings(report['warnings']);
        const skipped = strings(report['skipped']);
        const review = reviewLists(needs, needs?.['n_tracks']);
        const structuredContent = mtrackCurationAddOpsResultSchema.parse({
          ...base,
          status: 'written',
          resultId: typeof report['result_id'] === 'string' ? report['result_id'].slice(0, 80) : null,
          curator: typeof report['curator'] === 'string' ? clipCodePoints(report['curator'], 200) : null,
          nOperationsBefore: count(report['n_operations_before']) ?? 0,
          nOperationsAdded: count(report['n_operations_added']) ?? 0,
          nOperationsAfter: count(report['n_operations_after']) ?? 0,
          operationsAdded: Array.isArray(report['operations_added'])
            ? report['operations_added'].filter(entry => objectValue(entry) !== null).slice(0, 100)
            : [],
          nTracksAffected: count(report['n_tracks_affected']) ?? 0,
          tracksAffected: idList(report['tracks_affected']),
          warnings,
          nSkipped: count(report['n_skipped']) ?? skipped.length,
          skipped,
          trackStatusCounts: {
            verified: count(counts?.['verified']),
            rejected: count(counts?.['rejected']),
            unreviewed: count(counts?.['unreviewed']),
          },
          needsHumanReview: review,
          truncated: report['truncated'] === true,
          outputSha256: (await sha256OfFile(outputPath, {
            label: 'the new curation log',
            signal: extra.signal,
            deadline: deadline.receiptDeadline(),
          })).sha256,
          durationMs: Date.now() - startedAt,
        });
        const added = structuredContent.nOperationsAdded ?? 0;
        const createdIds = (structuredContent.operationsAdded ?? [])
          .filter(op => op['op'] === 'new_track' && Number.isInteger(op['new_track_id']))
          .map(op => op['new_track_id'] as number);
        const one = createdIds.length === 1;
        const listsCut = structuredContent.truncated === true;
        const proposed = subListText(needs, 'assistant_proposed_track_ids', listsCut);
        const rejectedUnconfirmed = subListText(needs, 'assistant_rejected_unconfirmed_track_ids', listsCut);
        const changedUnreviewed = subListText(needs, 'assistant_changed_unreviewed_track_ids', listsCut);
        const nAffected = structuredContent.nTracksAffected ?? 0;
        const before = structuredContent.nOperationsBefore ?? 0;
        // One line per list, named for what happened to its tracks, so an id never reads as a count.
        const waiting = ([
          [proposed, 'Verification proposed by an assistant'],
          [rejectedUnconfirmed, 'Rejected by an assistant and left out of the numbers when applied'],
          [changedUnreviewed, 'Changed by an assistant'],
        ] as const).filter(([list]) => list.text !== 'none').map(([list, label]) => `${label}, awaiting a person in the viewer: ${list.text}.`);
        const lines = [
          `Added ${added} assistant operation${added === 1 ? '' : 's'} (author ${args.author_name}) to the log, affecting track${nAffected === 1 ? '' : 's'} ${idText(structuredContent.tracksAffected ?? [], nAffected)}`
          + `${before === 0 ? '' : `; the ${before} earlier operation${before === 1 ? ' is' : 's are'} kept unchanged`}.`,
          ...(createdIds.length === 0 ? [] : [
            `Created track${one ? '' : 's'} ${createdIds.join(', ')} for ${one ? 'a missed comet' : 'missed comets'}; `
            + `${one ? 'it stays' : 'they stay'} unreviewed until a person verifies or rejects ${one ? 'it' : 'them'} in the viewer.`,
          ]),
          `Track status after the whole log: ${structuredContent.trackStatusCounts?.verified ?? '?'} verified by a person, `
          + `${structuredContent.trackStatusCounts?.rejected ?? '?'} rejected, ${structuredContent.trackStatusCounts?.unreviewed ?? '?'} unreviewed.`,
          ...(warnings.length === 0 ? [] : [
            'Warnings from Python (merges are reported, not refused; check each one in the viewer):',
            ...warnings.slice(0, 20).map(warning => `- ${warning}`),
            ...(warnings.length > 20 ? [`- … ${warnings.length - 20} more in the warnings field.`] : []),
          ]),
          ...(skipped.length === 0 ? [] : [
            `Skipped ${structuredContent.nSkipped} selected track${structuredContent.nSkipped === 1 ? '' : 's'} the operation would not change: ${skipped.slice(0, 5).join('; ')}${skipped.length > 5 ? '; …' : ''}`,
          ]),
          ...(review.nTracks === 0 ? [] : waiting.length > 0 ? waiting : [
            `Awaiting a person in the viewer: ${idText(review.needsHumanReviewTrackIds, review.nTracks)}.`,
          ]),
          ...(structuredContent.truncated ? [truncationNote(proposed.cut || rejectedUnconfirmed.cut || changedUnreviewed.cut)] : []),
          `Next: Call mt_apply_curation with result_path ${resultFile.path} and curation_path ${outputPath} to recompute the numbers.`,
        ];
        return {
          structuredContent,
          content: [{ type: 'text', text: boundedLines(lines, 8000, 'Further operations omitted; the complete receipt is in structured content.') }],
        };
      } catch (error) {
        return failure(error);
      } finally {
        if (temporaryDirectory !== undefined) rmSync(temporaryDirectory, { recursive: true, force: true });
      }
    }),
  );

  // --------------------------------------------------- mt_curation_review

  server.registerTool(
    'mt_curation_review',
    {
      title: 'List tracks whose assistant decisions await a person',
      description:
        `Use before quoting corrected numbers, or for "which tracks should I check": replays a corrections log and reports who made each edit, person or assistant, and which assistant decisions no person has confirmed. Read-only.`,
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the result file the corrections log belongs to.'),
        curation_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the corrections log.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict(),
      outputSchema: mtrackCurationReviewResultSchema,
      annotations: readOnly('List tracks awaiting human review'),
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_curation_review', extra, async () => {
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const resultFile = resolveExistingFile(args.result_path, 'result_path');
        // Bounded and validated here, as mt_curation_add_ops does, rather than
        // handed to Python's 256 MiB loader unchecked.
        readMtrackDocument(resultFile.path, 'result_path', MTRACK_RESULT_SCHEMA);
        const curationFile = resolveExistingFile(args.curation_path, 'curation_path');
        if (curationFile.bytes > MTRACK_LIMITS.maxInputBytes) {
          throw new Error(`curation_path is ${describeBytes(curationFile.bytes)}, over the ${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`);
        }
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const outcome = await runPython(
          interpreter.path,
          buildCurationReviewArgv({ resultPath: resultFile.path, curationPath: curationFile.path }),
          { cwd: options.root, env: childEnvironment(options.root), timeoutMs, signal: extra.signal },
        );
        if (outcome.timedOut) {
          throw new Error(`mtrack.curation review exceeded ${Math.round(timeoutMs / 1000)} s and was terminated.`);
        }
        throwIfAnswer(outcome);
        const report = lastJsonObject(outcome.stdout);
        if (report?.['schema'] !== MTRACK_CURATION_REVIEW_REPORT_SCHEMA) {
          throw new Error(
            `mtrack.curation review exited with code ${outcome.exitCode} without its report.\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        const base = {
          schema: MTRACK_CURATION_REVIEW_SCHEMA,
          interpreter: interpreter.path,
          resultPath: resultFile.path,
          curationPath: curationFile.path,
        };
        if (outcome.exitCode !== 0 || report['status'] !== 'ok') {
          const error = String(report['error'] ?? `exit code ${outcome.exitCode}`).slice(0, 4000);
          const structuredContent = mtrackCurationReviewResultSchema.parse({ ...base, status: 'refused', error });
          return {
            isError: true,
            structuredContent,
            content: [{ type: 'text', text: `Python could not replay the log against this result: ${error}` }],
          };
        }
        const count = (value: unknown): number => (
          typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : 0
        );
        const review = reviewLists(report, report['n_tracks']);
        const structuredContent = mtrackCurationReviewResultSchema.parse({
          ...base,
          status: 'ok',
          resultId: typeof report['result_id'] === 'string' ? report['result_id'].slice(0, 80) : null,
          curator: typeof report['curator'] === 'string' ? clipCodePoints(report['curator'], 200) : null,
          nOperations: count(report['n_operations']),
          nOperationsHuman: count(report['n_operations_human']),
          nOperationsAssistant: count(report['n_operations_assistant']),
          needsHumanReview: review,
          truncated: report['truncated'] === true,
        });
        const listsCut = structuredContent.truncated === true;
        const proposed = subListText(report, 'assistant_proposed_track_ids', listsCut);
        const rejectedUnconfirmed = subListText(report, 'assistant_rejected_unconfirmed_track_ids', listsCut);
        const changedUnreviewed = subListText(report, 'assistant_changed_unreviewed_track_ids', listsCut);
        // One line per list that holds a track, named for what happened to it.
        const waiting = ([
          [proposed, 'Verification proposed by an assistant'],
          [rejectedUnconfirmed, 'Rejected by an assistant, already left out of the measurements'],
          [changedUnreviewed, 'Changed by an assistant'],
        ] as const).filter(([list]) => list.text !== 'none').map(([list, label]) => `${label}: ${list.text}.`);
        const all = idText(review.needsHumanReviewTrackIds, review.nTracks);
        // One list holding every waiting track merges into line 1.
        const oneList = waiting.length === 1 && waiting[0]!.endsWith(`: ${all}.`);
        const text = [
          review.nTracks === 0
            ? 'No track awaits a person: every assistant decision in this log has been confirmed or undone.'
            : `${review.nTracks} track${review.nTracks === 1 ? '' : 's'} await${review.nTracks === 1 ? 's' : ''} a person: ${all}`
              + `${oneList ? `, ${waiting[0]!.slice(0, waiting[0]!.length - all.length - 3).replace(/^\p{Lu}/u, first => first.toLowerCase())}` : ''}.`,
          ...(oneList ? [] : waiting),
          `The log holds ${structuredContent.nOperations} operation${structuredContent.nOperations === 1 ? '' : 's'}: `
          + `${structuredContent.nOperationsHuman} by a person and ${structuredContent.nOperationsAssistant} by an assistant${structuredContent.curator === null ? '' : ` (curator ${structuredContent.curator})`}.`,
          ...(structuredContent.truncated ? [truncationNote(proposed.cut || rejectedUnconfirmed.cut || changedUnreviewed.cut)] : []),
          ...(review.nTracks > 0 ? ['Next: Have a person confirm or undo each of these in the viewer; until then, numbers from this log include unconfirmed assistant decisions.'] : []),
        ];
        return { structuredContent, content: [{ type: 'text', text: text.join('\n') }] };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // --------------------------------------------------- mt_curation_select

  // 200 characters (code points), as Python counts them.
  const selectionText = z.string().max(400)
    .refine(value => [...value].length <= 200, { message: 'a parameter string must be at most 200 characters' });
  const selectionParameterValue = z.union([
    z.null(), z.boolean(), z.number().finite(), selectionText,
    z.array(z.union([z.null(), z.boolean(), z.number().finite(), selectionText])).max(10_000),
  ]);

  server.registerTool(
    'mt_curation_select',
    {
      title: 'Preview which tracks a curation criterion matches',
      description:
        `Use for "which tracks would that remove": previews the tracks a criterion matches, before any edit: frame_span_below {"frames": N}, n_points_below {"points": N}, qc_track_list {"check": "path_speed_unreliable_track_ids" or "high_path_inflation_track_ids"}, or region_membership {"membership": "inside", "outside" or "crossing_or_mixed"} with regions_path. Once the person agrees, pass the returned select to mt_curation_add_ops, which skips person-judged tracks and refuses it after the log changes. Read-only.`,
      inputSchema: z.object({
        result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the result file the corrections log belongs to.'),
        curation_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path to the corrections log to apply first. Omit to evaluate the tracks as tracked.'),
        criterion: z.enum(['frame_span_below', 'n_points_below', 'qc_track_list', 'region_membership'])
          .describe('The stated criterion.'),
        parameters: z.record(z.string().min(1).max(64), selectionParameterValue).optional()
          .describe('The criterion\'s parameters, for example {"frames": 5}; a missing or unknown one is named in the refusal.'),
        regions_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path to the regions record from mt_regions, read by region_membership.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict(),
      outputSchema: mtrackCurationSelectResultSchema,
      annotations: readOnly('Preview a curation selection'),
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_curation_select', extra, async () => {
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const resultFile = resolveExistingFile(args.result_path, 'result_path');
        // Bounded and validated here, as mt_curation_add_ops does, rather than
        // handed to Python's 256 MiB loader unchecked.
        readMtrackDocument(resultFile.path, 'result_path', MTRACK_RESULT_SCHEMA);
        const curationFile = args.curation_path === undefined
          ? undefined
          : resolveExistingFile(args.curation_path, 'curation_path');
        const regionsFile = args.regions_path === undefined
          ? undefined
          : resolveExistingFile(args.regions_path, 'regions_path');
        for (const file of [curationFile, regionsFile]) {
          if (file !== undefined && file.bytes > MTRACK_LIMITS.maxInputBytes) {
            throw new Error(`${basename(file.path)} is ${describeBytes(file.bytes)}, over the ${describeBytes(MTRACK_LIMITS.maxInputBytes)} input limit.`);
          }
        }
        const parametersJson = JSON.stringify(args.parameters ?? {});
        if (parametersJson.length > 256 * 1024) {
          throw new Error('parameters serialise to more than 256 KiB; a criterion takes at most a few values.');
        }
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const outcome = await runPython(
          interpreter.path,
          buildCurationSelectArgv({
            resultPath: resultFile.path,
            ...(curationFile === undefined ? {} : { curationPath: curationFile.path }),
            criterion: args.criterion,
            parametersJson,
            ...(regionsFile === undefined ? {} : { regionsPath: regionsFile.path }),
          }),
          { cwd: options.root, env: childEnvironment(options.root), timeoutMs, signal: extra.signal },
        );
        if (outcome.timedOut) {
          throw new Error(`mtrack.curation select exceeded ${Math.round(timeoutMs / 1000)} s and was terminated.`);
        }
        throwIfAnswer(outcome);
        const report = lastJsonObject(outcome.stdout);
        if (report?.['schema'] !== MTRACK_CURATION_SELECT_REPORT_SCHEMA) {
          throw new Error(
            `mtrack.curation select exited with code ${outcome.exitCode} without its report.\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        const base = {
          schema: MTRACK_CURATION_SELECT_SCHEMA,
          interpreter: interpreter.path,
          resultPath: resultFile.path,
          curationPath: curationFile?.path ?? null,
          criterion: args.criterion,
        };
        if (outcome.exitCode !== 0 || report['status'] !== 'ok') {
          const error = String(report['error'] ?? `exit code ${outcome.exitCode}`).slice(0, 4000);
          const structuredContent = mtrackCurationSelectResultSchema.parse({ ...base, status: 'refused', error });
          return {
            isError: true,
            structuredContent,
            content: [{ type: 'text', text: `Python refused the selection; nothing matched and nothing was written: ${error}` }],
          };
        }
        const select = objectValue(report['select']);
        const expected = Array.isArray(select?.['expect_track_ids']) ? select['expect_track_ids'] as unknown[] : null;
        if (expected === null) throw new Error('mtrack.curation select returned no select object.');
        if (expected.length > 10_000) {
          throw new Error(`The criterion matches ${expected.length} tracks, more than the 10,000 one selection may carry. Narrow the criterion.`);
        }
        const rows = (value: unknown): Record<string, unknown>[] => (
          Array.isArray(value) ? value.map(entry => objectValue(entry)).filter((entry): entry is Record<string, unknown> => entry !== null).slice(0, 100) : []
        );
        const structuredContent = mtrackCurationSelectResultSchema.parse({
          ...base,
          status: 'ok',
          resultId: typeof report['result_id'] === 'string' ? report['result_id'].slice(0, 80) : null,
          parameters: report['parameters'],
          nTracksConsidered: report['n_tracks_considered'],
          nMatched: report['n_matched'],
          matched: rows(report['matched']).map(row => ({ trackId: row['track_id'], observed: row['observed'] ?? {} })),
          nNotEvaluated: report['n_not_evaluated'],
          notEvaluated: rows(report['not_evaluated']).map(row => ({ trackId: row['track_id'], reason: String(row['reason'] ?? '').slice(0, 400) })),
          select,
          truncated: report['truncated'] === true,
        });
        const matched = structuredContent.matched ?? [];
        const notEvaluated = structuredContent.notEvaluated ?? [];
        const nMatched = structuredContent.nMatched ?? 0;
        const parameters = (structuredContent.parameters ?? {}) as Record<string, unknown>;
        // The criterion in a biologist's words; the codes stay in the select object.
        const criterionWords = ((): string => {
          switch (args.criterion) {
            case 'frame_span_below': return `Tracks that span fewer than ${String(parameters['frames'])} frames`;
            case 'n_points_below': return `Tracks with fewer than ${String(parameters['points'])} points`;
            case 'qc_track_list': return parameters['check'] === 'path_speed_unreliable_track_ids'
              ? 'Tracks that zigzag too much for a reliable path speed'
              : parameters['check'] === 'high_path_inflation_track_ids'
                ? 'Tracks whose path is much longer than the distance they cover'
                : `Tracks on the quality-check list ${String(parameters['check'])}`;
            case 'region_membership': return parameters['membership'] === 'inside'
              ? 'Tracks inside the regions'
              : parameters['membership'] === 'outside' ? 'Tracks outside the regions' : 'Tracks that cross a region boundary';
            default: return `Tracks matching ${String(args.criterion)}`;
          }
        })();
        // Ten ids at most in words: every matched id is in the select object below and in
        // structuredContent.matched, so the reply stays within 60 words above the object.
        const shown = Math.min(10, matched.length);
        const nNotEvaluated = structuredContent.nNotEvaluated ?? 0;
        const lines = [
          `${criterionWords}: ${nMatched} of the ${structuredContent.nTracksConsidered ?? '?'} analysed tracks${curationFile === undefined ? '' : ', as the log leaves them'}. Nothing was changed.`,
          ...(matched.length === 0 ? [] : [
            `Track ids: ${matched.slice(0, shown).map(entry => entry.trackId).join(', ')}${nMatched > shown ? `, and ${nMatched - shown} more` : ''}.`,
          ]),
          ...(nNotEvaluated === 0 ? [] : [
            `Not judged: ${notEvaluated.slice(0, 10).map(entry => entry.trackId).join(', ')}${nNotEvaluated > Math.min(10, notEvaluated.length) ? `, and ${nNotEvaluated - Math.min(10, notEvaluated.length)} more` : ''}, because ${(notEvaluated[0]?.reason ?? 'no reason was given').replace(/\.$/u, '')}.`,
          ]),
          // What mt_curation_add_ops does with a judged track or a changed log is in this tool's
          // description, and mt_curation_add_ops says it in its own reply when it happens.
          'Next: show the person these tracks; if they agree, pass this object unchanged to mt_curation_add_ops as {"op": "reject_track", "select": <it>}:',
          JSON.stringify(select),
        ];
        const reply = lines.join('\n');
        return {
          structuredContent,
          content: [{ type: 'text', text: boundedLines(reply.split('\n'), 12_000, 'Further selections omitted; the complete select object is structuredContent.select.') }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ---------------------------------------------------- mt_review_gallery

  const galleryLoadOptions = {
    channel: z.number().int().min(0).max(64).optional()
      .describe('Channel index to load (movie and z_planes items).'),
    series: seriesInput,
    axes: stackAxesInput.optional()
      .describe('Axis override for the movie, for example TZYX or TCYX.'),
    pixel_size_um: z.number().positive().max(100).optional()
      .describe('Micrometres per pixel, when the file metadata lacks it.'),
    frame_interval_s: z.number().positive().max(86_400).optional()
      .describe('Seconds between frames, when the file metadata lacks it.'),
    frame_range: z.tuple([z.number().int().nonnegative(), z.number().int().positive()]).optional()
      .describe('[start, stop) frames to show.'),
  };

  /**
   * The review page's tile order when it is not the order of `items`: in its
   * default Input order the page puts each group's tiles together, the groups
   * in the order their first tile came (_gallery.html, viewOrder). Null when
   * the page keeps the items' order, or when a z_planes or channels item gives
   * groups and an order that Python decides.
   */
  function galleryGroupOrderLine(
    items: readonly { group?: string | undefined; z_planes?: string | undefined; channels?: string | undefined }[],
    maxWords: number,
  ): string | null {
    if (items.some(item => item.z_planes !== undefined || item.channels !== undefined)) return null;
    // Python joins a group's words with single spaces (gallery._clean_text).
    const keys = items.map(item => item.group?.split(/\s+/u).filter(Boolean).join(' ') || null);
    if (keys.every(key => key === null)) return null;
    const counts = new Map<string | null, number>();
    for (const key of keys) counts.set(key, (counts.get(key) ?? 0) + 1);
    const order = [...counts.keys()];
    const shown = order.flatMap(key => keys.filter(other => other === key));
    if (shown.every((key, index) => key === keys[index])) return null;
    const names = order.map(key => `${key ?? 'no group'} ${counts.get(key)}`);
    // At most four groups and 16 words of names, within the space left in the reply.
    for (let count = Math.min(4, names.length); count > 0; count -= 1) {
      const listed = names.slice(0, count);
      if (wordCount(listed.join(' ')) > 16) continue;
      const rest = names.length - count;
      const line = `The page shows each group's tiles together: ${listed.join(', then ')}${rest ? `, and ${rest} more group${rest === 1 ? '' : 's'}` : ''}.`;
      if (wordCount(line) <= maxWords) return line;
    }
    return `The page shows each group's tiles together, ${names.length} groups in the order of their first tiles.`;
  }

  const galleryItemSchema = z.object({
    bundle: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a viewer file with frames (from mt_track).'),
    result: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a result file; needs movie, the movie that was tracked.'),
    movie: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a movie. Alone it makes an untracked tile; with result it supplies the frames.'),
    z_planes: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a z stack; one untracked tile per plane (planes picks some).'),
    channels: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to a multichannel movie; one untracked tile per channel (planes picks some).'),
    planes: z.array(z.number().int().nonnegative()).min(1).max(64).optional()
      .describe('Plane or channel indices for a z_planes or channels item.'),
    z: zReductionInput.optional()
      .describe('Z reduction for a movie or channels item: max, mean, middle, or a slice index.'),
    label: oneLine('label', 200).optional().describe('Tile label, for example "cell 3".'),
    group: oneLine('group', 200).optional().describe('Group name tiles are sorted under, for example "control".'),
    viewer_html: z.string().min(1).max(1024)
      .regex(/^(?![A-Za-z][A-Za-z0-9+.-]*:)(?![/\\\s])[^\\?#\u0000-\u001f\u007f]+\.html?$/u, {
        message: 'viewer_html must be a relative .html link with no scheme, query or fragment',
      })
      .optional()
      .describe('Relative link, from the gallery page\'s folder, to this movie\'s full viewer HTML (bundle and result items only).'),
    ...galleryLoadOptions,
  }).strict().superRefine((item, context) => {
    const kinds = (['bundle', 'result', 'z_planes', 'channels'] as const).filter(key => item[key] !== undefined);
    if (kinds.length > 1 || (kinds.length === 0 && item.movie === undefined)) {
      context.addIssue({
        code: 'custom', path: ['bundle'],
        message: 'each item needs exactly one of bundle, result (with movie), movie, z_planes or channels',
      });
    }
    if (item.result !== undefined && item.movie === undefined) {
      context.addIssue({ code: 'custom', path: ['movie'], message: 'a result item needs movie, the movie that was tracked' });
    }
    const loads = Object.keys(galleryLoadOptions).filter(key => (item as Record<string, unknown>)[key] !== undefined);
    if ((item.bundle !== undefined || item.result !== undefined) && (loads.length > 0 || item.z !== undefined)) {
      context.addIssue({ code: 'custom', path: ['bundle'], message: 'load options apply to movie, z_planes or channels items' });
    }
    if (item.planes !== undefined && item.z_planes === undefined && item.channels === undefined) {
      context.addIssue({ code: 'custom', path: ['planes'], message: 'planes applies to z_planes or channels items' });
    }
    if (item.z !== undefined && item.z_planes !== undefined) {
      context.addIssue({ code: 'custom', path: ['z'], message: 'a z_planes item loads each plane itself; drop z' });
    }
    if (item.viewer_html !== undefined && item.bundle === undefined && item.result === undefined) {
      context.addIssue({ code: 'custom', path: ['viewer_html'], message: 'viewer_html applies to one tracked movie (bundle or result items)' });
    }
  });

  function readGalleryHtml(path: string, galleryId: string): string {
    const stat = lstatSync(path);
    if (stat.isSymbolicLink() || !stat.isFile()) throw new Error('The gallery command did not write a regular HTML file.');
    if (stat.size > MTRACK_LIMITS.maxArtifactBytes) {
      throw new Error(
        `The review page is ${describeBytes(stat.size)}, over the ${describeBytes(MTRACK_LIMITS.maxArtifactBytes)} artifact limit. Lower max_tile_px, max_frames or quality, or split the items across pages.`,
      );
    }
    let html: string;
    try {
      html = new TextDecoder('utf-8', { fatal: true }).decode(readFileSync(path));
    } catch {
      throw new Error('The gallery command wrote HTML that is not valid UTF-8.');
    }
    assertOfflineHtml(html, 'review gallery', [
      "default-src 'none'", "connect-src 'none'", "font-src 'none'", "base-uri 'none'", "form-action 'none'",
    ]);
    if (!html.includes(`<meta name="mtrack-gallery-id" content="${galleryId}">`)) {
      throw new Error(`The review page does not carry the gallery id ${galleryId} the command reported.`);
    }
    return html;
  }

  server.registerTool(
    'mt_review_gallery',
    {
      title: 'Tile many tracked movies on one review page',
      description:
        `Use for "which movies tracked well" after tracking more than about three: builds one offline page tiling the movies with shared playback, each one's trust status, and keep / needs fix / exclude marks the person exports as a sheet. It never tracks: run mt_track first. Read the sheet with mt_read_review_sheet. Writes a file.`,
      inputSchema: z.object({
        items: z.array(galleryItemSchema).min(1).max(200)
          .describe('1 to 200 items. Each names exactly one of bundle, result (with movie), movie, z_planes or channels, plus optional label, group and viewer_html.'),
        output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute .html path for the page. Omit it for a private managed run directory.'),
        title: oneLine('title', 200).optional().describe('Page title. Defaults to "Review gallery".'),
        theme: z.enum(['dark', 'light', 'auto']).optional()
          .describe('Page theme: light (default), dark, or auto to follow the reader\'s colour-scheme setting. The imagery stays on black in every theme.'),
        max_tile_px: z.number().int().min(32).max(1024).optional()
          .describe('Longest side of each preview in pixels. Default 144.'),
        max_frames: z.number().int().min(1).max(2000).optional()
          .describe('Frames per preview; a longer movie shows every n-th frame. Default 60.'),
        quality: z.number().int().min(30).max(95).optional()
          .describe('JPEG quality of the previews. Default 60.'),
        max_bytes_mb: z.number().positive().max(Math.floor(MTRACK_LIMITS.maxArtifactBytes / 1e6)).optional()
          .describe('Ceiling for the whole page in MB. Default 12; a page over it is not written and the error names the largest items.'),
        overwrite: z.boolean().optional()
          .describe('Replace output_path if it exists. Default false. An input is never replaced.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict(),
      outputSchema: orStillRunning(mtrackReviewGalleryResultSchema),
      annotations: {
        title: 'Build a tiled review page',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_review_gallery', args, hostExtra, args.items.flatMap(item => [item.bundle, item.result, item.movie, item.z_planes, item.channels]), extra => timedWithProgress('mt_review_gallery', extra, async () => {
      let temporaryDirectory: string | undefined;
      try {
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const protectedInputs: { path: string; label: string }[] = [];
        const specItems = args.items.map((item, index) => {
          const entry: Record<string, unknown> = {};
          for (const key of ['bundle', 'result', 'movie', 'z_planes', 'channels'] as const) {
            const raw = item[key];
            if (raw === undefined) continue;
            const label = `items[${index}].${key}`;
            const file = resolveExistingFile(raw, label);
            const extension = extname(file.path).toLowerCase();
            if (key === 'bundle' || key === 'result') {
              if (extension !== '.json') throw new Error(`${label} must be a .json mtrack document; received ${JSON.stringify(basename(file.path))}.`);
              // Size only. Parsing up to 200 documents of up to 64 MiB here would
              // hold the event loop for minutes; Python validates each one in the
              // cancellable, time-limited child.
              assertWithinInputLimit(file, label);
            }
            protectedInputs.push({ path: file.path, label });
            entry[key] = file.path;
          }
          for (const key of ['planes', 'z', 'label', 'group', 'viewer_html', 'channel', 'series', 'axes', 'pixel_size_um', 'frame_interval_s', 'frame_range'] as const) {
            const value = item[key];
            if (value !== undefined) entry[key] = key === 'axes' ? String(value).toUpperCase() : value;
          }
          return entry;
        });
        const overwrite = args.overwrite === true;
        const managedDirectory = args.output_path === undefined
          ? createOutputRunDirectory('gallery')
          : undefined;
        const outputPath = assertWritableHtmlPath(
          args.output_path ?? join(managedDirectory!, 'review-gallery.html'),
          'output_path',
          managedDirectory === undefined && overwrite,
        );
        assertDistinctDestinations([{ path: outputPath, label: 'output_path' }], protectedInputs);
        const spec = {
          items: specItems,
          ...(args.title === undefined ? {} : { title: args.title }),
          ...(args.theme === undefined ? {} : { theme: args.theme }),
          ...(args.max_tile_px === undefined ? {} : { max_tile_px: args.max_tile_px }),
          ...(args.max_frames === undefined ? {} : { max_frames: args.max_frames }),
          ...(args.quality === undefined ? {} : { quality: args.quality }),
          ...(args.max_bytes_mb === undefined ? {} : { max_bytes_mb: args.max_bytes_mb }),
        };
        const specFile = writePrivateJson('mtrack-gallery-spec-', 'gallery-spec.json', spec);
        temporaryDirectory = specFile.directory;
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const inputStamps = protectedInputs.map(input => ({ ...input, before: fileStamp(input.path) }));
        const outputBefore = fileStamp(outputPath);
        const startedAt = Date.now();
        const outcome = await runPython(
          interpreter.path,
          buildGalleryArgv({ outputPath, specPath: specFile.path }),
          { cwd: options.root, env: childEnvironment(options.root), timeoutMs, signal: extra.signal },
        );
        for (const input of inputStamps) {
          if (fileChangedSince(input.before, input.path)) {
            throw new Error(`${input.label} changed while the review page was being built. Do not use the page; rebuild it once the file is stable.`);
          }
        }
        if (outcome.timedOut) {
          throw new Error(`mtrack.gallery exceeded ${Math.round(timeoutMs / 1000)} s and was terminated. Lower max_frames or max_tile_px, or split the items.`);
        }
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          throw new Error(
            `mtrack.gallery refused the request (exit ${outcome.exitCode}${outcome.signal ? `, signal ${outcome.signal}` : ''}); nothing was returned:\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        if (verifyWrite(outputBefore, outputPath) !== 'written') {
          throw new Error(`mtrack.gallery exited 0 but did not write ${outputPath}.`);
        }
        const report = lastJsonObject(outcome.stdout);
        const galleryId = typeof report?.['gallery_id'] === 'string' ? report['gallery_id'] : '';
        const nItems = report?.['n_items'];
        const nTracked = report?.['n_tracked'];
        if (!/^sha256:[a-f0-9]{64}$/u.test(galleryId) || typeof nItems !== 'number' || typeof nTracked !== 'number') {
          throw new Error('mtrack.gallery exited 0 without its JSON summary (gallery_id, n_items, n_tracked).');
        }
        // Checked (offline, this gallery's id), then named, not attached: inline, the demo's two-tile
        // page made a 690 KB reply. The digest is the file's own bytes.
        readGalleryHtml(outputPath, galleryId);
        const pageBytes = readFileSync(outputPath);
        const filename = safeArtifactFilename(basename(outputPath), 'review-gallery');
        const series = z.array(seriesSelection.nullable()).optional().parse(report?.['series']);
        const seriesLines = (series ?? []).flatMap((record, index) => {
          const opened = seriesSelectionLine(record);
          return opened ? [`Tile ${index + 1}: ${opened}`] : [];
        });
        const structuredContent = mtrackReviewGalleryResultSchema.parse({
          schema: MTRACK_REVIEW_GALLERY_SCHEMA,
          status: 'ok',
          delivery: 'file',
          visibleMountConfirmed: false,
          interpreter: interpreter.path,
          outputPath,
          galleryId,
          nItems,
          nTracked,
          ...(series === undefined ? {} : { series }),
          artifact: { filename, bytes: pageBytes.byteLength, sha256: createHash('sha256').update(pageBytes).digest('hex') },
          limits: [...MTRACK_GALLERY_LIMITS],
          durationMs: Date.now() - startedAt,
        });
        const untracked = nItems - nTracked;
        const lead = `Review page: ${nItems} tile${nItems === 1 ? '' : 's'}, ${nTracked} tracked${untracked > 0 ? `, ${untracked} not tracked yet (track ${untracked === 1 ? 'it' : 'them'} with mt_track and rebuild the page)` : ''}.`;
        const next = `Next: save ${filename} as an artifact; read the marks the person exports with mt_read_review_sheet.`;
        const seriesNote = 'Tile selections are in the series field.';
        const seriesDetails = seriesLines.slice(0, 2);
        if (seriesLines.length > 2) seriesDetails.push('More tile selections are in the series field.');
        const replyWordLimit = 60;
        const reserved = [lead, next, seriesLines.length ? seriesNote : ''].join(' ');
        const groupOrder = galleryGroupOrderLine(args.items, replyWordLimit - wordCount(reserved));
        const seriesReply = groupOrder && wordCount([lead, groupOrder, ...seriesDetails, next].join(' ')) > replyWordLimit
          ? [seriesNote] : seriesDetails;
        // structuredContent.limits keeps the full limits, and the page states the preview and marks
        // limits itself; the reply keeps the one that changes a count: a comet in two planes.
        const text = [
          lead,
          ...(groupOrder ? [groupOrder] : []),
          ...seriesReply,
          ...(args.items.some(item => item.z_planes !== undefined) ? ['One comet in two planes counts twice.'] : []),
          next,
          '', 'Files', outputPath,
        ];
        return { structuredContent, content: [{ type: 'text', text: text.join('\n') }] };
      } catch (error) {
        return failure(error);
      } finally {
        if (temporaryDirectory !== undefined) rmSync(temporaryDirectory, { recursive: true, force: true });
      }
    })),
  );

  // -------------------------------------------------- mt_stats_table

  /** Leading columns of `PREFIX_stats.csv` (docs/CONTRACT.md §10). */
  const TABLE_STATS_HEADER_PREFIX = 'label,source_file,marker_mode,pixel_size_um,frame_interval_s,n_tracks,growth_rate_status,growth_rate_reason';
  const TABLE_GROUP_STATS_HEADER = 'group,n,n_movies,mean_um_min,sd_um_min,ci95_low_um_min,ci95_high_um_min';
  const TABLE_GROUP_STATS_PREVIOUS_HEADERS = ['group,n,n_movies,mean_um_min,sd_um_min,sem_um_min,ci95_low_um_min,ci95_high_um_min', 'group,n,mean_um_min,sd_um_min,sem_um_min,ci95_low_um_min,ci95_high_um_min'];
  /** Movies printed in full before a long table is cut. */
  /** Longest table text sent whole; a longer one keeps its first movies. */
  const TABLE_REPLY_CHARS = 12_000;
  const tableName = (label: string) => z.string().min(1).max(200)
    .refine(value => value.trim().length > 0, { message: `${label} must not be blank` })
    .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: `${label} must be one line of printable text` });

  /** The top-level `schema` of a JSON file, read from its first 64 KiB. */
  function documentSchemaOf(path: string): string | undefined {
    const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const buffer = Buffer.alloc(OUTPUT_PREFIX_BYTES);
      const length = readSync(fd, buffer, 0, buffer.length, 0);
      return prefixSchema(buffer.subarray(0, length).toString('utf8'));
    } finally {
      closeSync(fd);
    }
  }

  const mtStatsTableTool = server.registerTool(
    'mt_stats_table',
    {
      title: 'One statistics table for many tracked movies',
      description:
        `Use for "compare these runs" when the movies are already tracked: one table with a line per movie (growth median, IQR, segments, tracks, trust status) and a group table when groups are given; plot_path adds a figure. Each group is set against the first: the difference with a 95% CI over movies, or over experiments when known. Writes files.`,
      inputSchema: z.object({
        result_paths: z.array(z.string().min(1).max(MTRACK_LIMITS.maxPathChars)).min(1).max(50)
          .describe('1 to 50 absolute paths to result files from mt_track, in table order.'),
        labels: z.array(tableName('labels')).min(1).max(50).optional()
          .describe('One label per result, in the same order. Defaults to each movie\'s file name.'),
        groups: z.array(tableName('groups')).min(1).max(50).optional()
          .describe('One group name per result, in the same order. Adds the group table and two group CSVs.'),
        replicates: z.array(tableName('replicates')).min(1).max(50).optional()
          .describe('The experiment or imaging date of each result, in the same order (for example "2022-04-12"). Default: a date found in each file name.'),
        output_prefix: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path prefix for the table files (CSV). Omit for a private managed folder.'),
        plot_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
          .describe('Absolute path for the comparison figure (.png or .svg): one point per movie, group means, and the difference with its 95% CI. Must be new.'),
        movie_paths: z.array(z.string().min(1).max(MTRACK_LIMITS.maxPathChars)).min(1).max(50).optional()
          .describe('The movie of each result, in the same order. Adds biology by group (speed, lifetime, length, comet density, direction) and figure panels.'),
        overwrite: z.boolean().optional()
          .describe('Replace earlier table files at output_prefix. Default false. An input is never replaced.'),
        timeout_s: z.number().int().min(10).max(3600).optional()
          .describe('Time limit in seconds.'),
      }).strict(),
      outputSchema: orStillRunning(mtrackStatsTableResultSchema),
      annotations: {
        title: 'Build a statistics table for many movies',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: false,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, hostExtra): Promise<CallToolResult> => longCall('mt_stats_table', args, hostExtra, args.result_paths, extra => timedWithProgress('mt_stats_table', extra, async () => {
      try {
        const count = args.result_paths.length;
        for (const [key, names] of [['labels', args.labels], ['groups', args.groups], ['replicates', args.replicates]] as const) {
          if (names !== undefined && names.length !== count) {
            throw new Error(`${key} has ${names.length} name${names.length === 1 ? '' : 's'} for ${count} result${count === 1 ? '' : 's'}. Give one per result, in the same order.`);
          }
        }
        const protectedInputs = args.result_paths.map((raw, index) => {
          const label = `result_paths[${index}]`;
          const file = resolveExistingFile(raw, label);
          assertWithinInputLimit(file, label);
          let schema: string | undefined;
          try { schema = documentSchemaOf(file.path); } catch { schema = undefined; }
          if (schema !== MTRACK_RESULT_SCHEMA) {
            throw new Error(`${label} is not a tracking result (${schema === undefined ? 'no mtrack schema' : `schema ${describeSchemaValue(schema)}`}): ${file.path}. Pass the result.json mt_track wrote, not a viewer bundle or another file.`);
          }
          return { path: file.path, label };
        });
        // Biology by group: each result's movie, read only.
        if (args.movie_paths !== undefined && args.movie_paths.length !== count) {
          throw new Error(`movie_paths has ${args.movie_paths.length} path${args.movie_paths.length === 1 ? '' : 's'} for ${count} result${count === 1 ? '' : 's'}. Give one per result, in the same order.`);
        }
        const moviePaths = args.movie_paths?.map((raw, index) => resolveExistingFile(raw, `movie_paths[${index}]`).path);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const overwrite = args.overwrite === true;
        const managedDirectory = args.output_prefix === undefined ? createOutputRunDirectory('table') : undefined;
        const rawPrefix = (args.output_prefix ?? join(managedDirectory!, 'movies')).trim();
        if (/[\\/]$/u.test(rawPrefix) || (existsSync(rawPrefix) && statSync(rawPrefix).isDirectory())) {
          throw new Error(`output_prefix names a folder: ${rawPrefix}. Add a file-name stem, for example ${join(rawPrefix, 'movies')}.`);
        }
        const grouped = args.groups !== undefined;
        const recognisers: [string, string, '.csv' | '.json', OutputArtifact][] = [
          ['_stats.csv', 'stats_csv', '.csv', { headerPrefix: TABLE_STATS_HEADER_PREFIX, description: 'an mtrack table CSV' }],
          ['_growth_rates.csv', 'growth_rates_csv', '.csv', { format: 'column-csv', description: 'an mtrack column CSV' }],
          ...(grouped ? [
            ['_group_medians.csv', 'group_medians_csv', '.csv', { format: 'column-csv', description: 'an mtrack column CSV' }],
            ['_group_stats.csv', 'group_stats_csv', '.csv', { header: TABLE_GROUP_STATS_HEADER, previousHeaders: TABLE_GROUP_STATS_PREVIOUS_HEADERS, description: 'an mtrack group statistics CSV' }],
          ] as [string, string, '.csv', OutputArtifact][] : []),
          ['_table.json', 'table_json', '.json', { schema: MTRACK_TABLE_SCHEMA, description: `an ${MTRACK_TABLE_SCHEMA} document` }],
          ...(moviePaths === undefined ? [] : [
            ['_biology.csv', 'biology_csv', '.csv', { headerPrefix: 'measurement,unit,', description: 'an mtrack biology CSV' }],
          ] as [string, string, '.csv', OutputArtifact][]),
        ];
        const destinations = recognisers.map(([suffix, key, extension, artifact]) => {
          const label = basename(`${rawPrefix}${suffix}`);
          const path = assertWritablePath(`${rawPrefix}${suffix}`, label, managedDirectory === undefined && overwrite, extension, artifact);
          return { path, label, key };
        });
        if (args.plot_path !== undefined) {
          const extension = extname(args.plot_path).toLowerCase();
          if (extension !== '.png' && extension !== '.svg') throw new Error('plot_path must end in .png or .svg.');
          const path = assertWritablePath(args.plot_path, 'plot_path', false, extension, { format: 'html', description: 'a conditions figure' }, 'Use a new plot_path; existing figures are preserved.');
          destinations.push({ path, label: 'plot_path', key: 'plot' });
          // The figure's other image format and its plotted values sit beside it.
          const stem = path.slice(0, -extension.length);
          const twin = extension === '.png' ? '.svg' : '.png';
          destinations.push({ path: assertWritablePath(`${stem}${twin}`, 'plot_path', false, twin as '.png' | '.svg', { format: 'html', description: 'a conditions figure' }, 'Use a new plot_path; existing figures are preserved.'), label: 'plot_path', key: 'plot_twin' });
          destinations.push({ path: assertWritablePath(`${stem}.csv`, 'plot_path', false, '.csv', { headerPrefix: 'group,movie,', description: 'plotted values' }, 'Use a new plot_path; existing figures are preserved.'), label: 'plot_path', key: 'plot_csv' });
        }
        const destination = (key: string) => destinations.find(entry => entry.key === key)!.path;
        assertDistinctDestinations(destinations, protectedInputs);
        const outputPrefix = destination('table_json').slice(0, -'_table.json'.length);
        const timeoutMs = Math.min(
          MTRACK_LIMITS.maxTrackTimeoutMs,
          args.timeout_s === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs : args.timeout_s * 1000,
        );
        const inputStamps = protectedInputs.map(input => ({ ...input, before: fileStamp(input.path) }));
        const outputsBefore = destinations.map(entry => ({ ...entry, before: fileStamp(entry.path) }));
        const startedAt = Date.now();
        const outcome = await runPython(
          interpreter.path,
          buildTableArgv({
            resultPaths: protectedInputs.map(input => input.path),
            outputPrefix,
            jsonPath: destination('table_json'),
            ...(args.plot_path === undefined ? {} : { plotPath: destination('plot') }),
            ...(args.labels === undefined ? {} : { labels: args.labels }),
            ...(args.groups === undefined ? {} : { groups: args.groups }),
            ...(args.replicates === undefined ? {} : { replicates: args.replicates }),
            ...(moviePaths === undefined ? {} : { moviePaths }),
          }),
          { cwd: options.root, env: childEnvironment(options.root), timeoutMs, signal: extra.signal },
        );
        for (const input of inputStamps) {
          if (fileChangedSince(input.before, input.path)) {
            throw new Error(`${input.label} changed while the table was being built. Do not use the table; build it again once the file is stable.`);
          }
        }
        if (outcome.timedOut) {
          throw new Error(`mtrack table exceeded ${Math.round(timeoutMs / 1000)} s and was terminated. Split the results into smaller tables.`);
        }
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          throw new Error(
            `mtrack table refused the request (exit ${outcome.exitCode}${outcome.signal ? `, signal ${outcome.signal}` : ''}):\n${diagnosticTail(outcome.stderr, 3000)}`,
          );
        }
        // PREFIX_growth_rates.csv is not written when no movie has a usable
        // growth rate; Python says so in its output. Every other file must be new.
        const files: Record<string, string> = {};
        for (const output of outputsBefore) {
          if (verifyWrite(output.before, output.path) === 'written') files[output.key] = output.path;
          else if (output.key !== 'growth_rates_csv') throw new Error(`mtrack table exited 0 but did not write ${output.path}.`);
        }
        const origin = { label: 'the table document', file: files['table_json']! };
        const document = mtrackTableDocumentSchema.parse(
          parseJsonText(decodeJsonBytes(readFileSync(files['table_json']!), origin), origin),
        );
        if (document.movies.length !== count || (document.groups !== undefined) !== grouped) {
          throw new Error(`mtrack table wrote ${document.movies.length} movie rows for ${count} results. Do not use the table; report this.`);
        }
        const structuredContent = mtrackStatsTableResultSchema.parse({
          schema: MTRACK_STATS_TABLE_SCHEMA,
          status: 'ok',
          interpreter: interpreter.path,
          files,
          movies: document.movies,
          ...(document.groups === undefined ? {} : { groups: document.groups }),
          ...(document.replicates === undefined ? {} : { replicates: document.replicates }),
          ...(document.comparisons === undefined ? {} : { comparisons: document.comparisons }),
          ...(document.biology === undefined ? {} : { biology: document.biology }),
          label_changes: document.label_changes,
          durationMs: Date.now() - startedAt,
        });
        // Each movie's growth line in mt_track's words, from its result's trust line (the table has no expected error)
        // and the trust rules revision that line was written under.
        const movieTrust = (index: number): { trust: MtrackTrust; revision: number | null } | null => {
          if (index >= 24) return null;
          try {
            const result = readMtrackDocument(protectedInputs[index]!.path, protectedInputs[index]!.label, MTRACK_RESULT_SCHEMA).result;
            const trust = projectTrust(result['qc']);
            return trust === null ? null : { trust, revision: trustRevision(result) };
          } catch {
            return null;
          }
        };
        const movieLines = document.movies.map((movie, index) => {
          const saved = movieTrust(index);
          if (saved !== null && saved.trust.growth_rate.status === movie.growth_rate_status) {
            const { trust, revision } = saved;
            return growthLine(trust.growth_rate, { label: quotable(trust.growth_rate.status) ? movie.label : `${movie.label}: growth rate`, revision });
          }
          const value = movie.growth_median_um_min;
          const tracks = (movie as Record<string, unknown>)['n_growth_tracks'];
          return value == null
            ? `${movie.label}: growth rate ${statusWords(movie.growth_rate_status)}.`
            : `${movie.label}: ${shortNumber(value)} µm/min, ${statusWords(movie.growth_rate_status)} (${movie.n_segments} segments${typeof tracks === 'number' ? `, ${tracks} tracks` : ''}).`;
        });
        // Each comparison leads with its difference and interval, then what it supports.
        const comparisonLines = (document.comparisons ?? []).map(row => comparisonText(row));
        const lines = comparisonLines.length > 0 ? [...comparisonLines, ...movieLines] : movieLines;
        // Biology by group: compared rows in full, the others named once.
        if (document.biology !== undefined) {
          const biology = biologyReply(document.biology.table_text.split('\n'), document.groups?.length);
          // The value rows are a list ("- Comet density: 33.5 per 100 µm²."); the lines after them qualify a row.
          const block = biologyBlock(biology);
          const head = biology.shown > 0 ? 1 : 0;
          if (block.length > 0) {
            lines.push('', ...block.slice(0, head), ...block.slice(head, head + biology.shown).map(row => `- ${row}`), ...block.slice(head + biology.shown));
          }
          if (biology.notCompared.length > 0) {
            lines.push(`Not compared between groups: ${biology.notCompared.join(', ')}; values in the biology table.`);
          }
        }
        if (outputsBefore.some(output => output.before !== null)) lines.push('Replaced the earlier table files.');
        lines.push('Next: look at the tracks; compare movies or replicates, not tracks.');
        lines.push('', 'Files', ...Object.values(files));
        const text = boundedLines(lines, TABLE_REPLY_CHARS, 'Further movie rows or caveats omitted; all are in structuredContent.movies.');
        return { structuredContent, content: [{ type: 'text', text }] };
      } catch (error) {
        return failure(error);
      }
    })),
  );

  // -------------------------------------------------- mt_track_many

  /**
   * Batches running in this process, by canonical output folder. A batch
   * outlives the call that started it (batch.ts says why); a later call with
   * the same movies and settings attaches to it instead of starting another.
   */
  type BatchJob = {
    key: string; manifest: BatchManifest; done: Promise<void>; running: boolean; error?: string;
    /** When this process started the job; movies tracked before it were reused. */
    startedAt: number;
    /** Started by a call with fresh true, so the same call sent again collects it rather than starting over. */
    fresh: boolean;
  };
  const batchJobs = new Map<string, BatchJob>();
  /** This connector bundle's digest, read once: the code that is running. */
  const connectorDigest = (() => {
    try { return createHash('sha256').update(readFileSync(fileURLToPath(import.meta.url))).digest('hex'); } catch { return 'unknown'; }
  })();
  /** The code a batch step runs with now: the Python package the connector imports, and this bundle. */
  const currentSource = (): BatchSource => {
    const root = pythonSourceRoots(process.env, options.root).roots.find(directory => existsSync(join(directory, 'mtrack', '__init__.py')));
    return { python: root === undefined ? null : pythonSourceDigest(join(root, 'mtrack')), connector: connectorDigest };
  };
  const BATCH_TRACK_OPTIONS = [
    'marker_mode', 'assay', 'channel', 'series', 'z', 'axes', 'first_frame', 'last_frame', 'max_frames',
    'pixel_size_um', 'frame_interval_s',
  ] as const;
  const BATCH_SUGGEST_OPTIONS = ['axes', 'z', 'channel', 'series', 'first_frame', 'last_frame', 'max_frames', 'pixel_size_um', 'frame_interval_s'] as const;
  const TRACKABLE_EXTENSIONS = new Set<string>(MOVIE_EXTENSIONS);
  const batchPattern = z.string().min(1).max(200)
    .refine(value => !/[\\/\u0000-\u001f\u007f]/u.test(value), { message: 'a pattern is a file name with * or ?, not a path' });

  const trackManyInput = z.object({
    movies: z.array(trackInput.shape.movie_path).min(2).max(MAX_BATCH_MOVIES).optional()
      .describe(`2 to ${MAX_BATCH_MOVIES} absolute movie paths, in table order. Give movies or folder, not both.`),
    folder: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute folder: tracks every movie file in it (not subfolders), in file-name order.'),
    pattern: batchPattern.optional()
      .describe('With folder: only file names matching this pattern, for example "*.ome.tif" or "DMSO_*". * and ? only.'),
    groups: z.union([
      z.array(tableName('groups')).min(2).max(MAX_BATCH_MOVIES),
      z.record(tableName('groups'), batchPattern),
    ]).optional()
      .describe('Condition of each movie: a list in movie order, or a map of group to file-name pattern, {"DMSO": "DMSO_*", "taxol": "Tax_*"}. Default: folder name.'),
    experiments: z.union([
      z.array(tableName('experiments')).min(2).max(MAX_BATCH_MOVIES),
      z.record(tableName('experiments'), batchPattern),
    ]).optional()
      .describe('Independent culture or animal of each movie: a list in movie order, or a map of experiment to file-name pattern. Default: dates in file names.'),
    output_dir: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute folder for results, table and plot. Omit for a managed folder, so the same call finds its earlier work.'),
    marker_mode: trackInput.shape.marker_mode,
    assay: sharedAssayInput,
    channel: trackInput.shape.channel,
    series: seriesInput,
    z: trackInput.shape.z,
    axes: trackInput.shape.axes,
    first_frame: trackInput.shape.first_frame,
    last_frame: trackInput.shape.last_frame,
    max_frames: trackInput.shape.max_frames,
    pixel_size_um: z.number().positive().max(100).optional()
      .describe('Microns per pixel for every movie. Omit it when the files record it.'),
    frame_interval_s: z.number().positive().max(86_400).optional()
      .describe('Seconds between frames for every movie. Omit it when the files record it.'),
    threshold_snr: z.number().positive().max(1000).optional()
      .describe('One detection threshold for every movie. Omit it: the tool suggests a threshold on each movie and uses one value inside every movie\'s plausible range.'),
    fresh: z.boolean().optional()
      .describe('Track every movie again, even those this batch already tracked. Default false: finished tracking is reused and the reply says when it was done.'),
  }).strict().superRefine((value, context) => {
    if ((value.movies === undefined) === (value.folder === undefined)) {
      context.addIssue({ code: 'custom', path: ['movies'], message: 'give movies (a list of paths) or folder, not both and not neither' });
    }
    if (value.pattern !== undefined && value.folder === undefined) {
      context.addIssue({ code: 'custom', path: ['pattern'], message: 'pattern selects files in folder; pass folder too' });
    }
    if (value.last_frame !== undefined && value.last_frame < (value.first_frame ?? 0)) {
      context.addIssue({ code: 'custom', path: ['last_frame'], message: 'last_frame must be at least first_frame.' });
    }
  });
  type TrackManyArgs = z.infer<typeof trackManyInput>;

  /** The extra an internal call gets: the job's own signal and no progress token. */
  const internalExtra = (signal: AbortSignal) => ({
    [INTERNAL_CALL]: true,
    signal,
    requestId: 0,
    sendNotification: async () => { /* No observer for an internal call. */ },
    sendRequest: async () => { throw new Error('An internal mt_track_many call cannot send requests.'); },
  }) as unknown as RequestHandlerExtra<ServerRequest, ServerNotification>;

  /**
   * Run a registered tool's own handler on arguments its own schema accepted.
   * This is what makes each movie's result the same as a single call's: the
   * batch never re-implements suggest, track or table.
   */
  async function callRegistered(tool: { handler: unknown; inputSchema?: unknown }, args: Record<string, unknown>, signal: AbortSignal): Promise<CallToolResult> {
    const parsed = (tool.inputSchema as z.ZodType).parse(args);
    return (tool.handler as (input: unknown, extra: RequestHandlerExtra<ServerRequest, ServerNotification>) => Promise<CallToolResult>)(parsed, internalExtra(signal));
  }

  const replyReason = (reply: CallToolResult): string => {
    const first = reply.content?.find(part => part.type === 'text');
    const text = first?.type === 'text' ? first.text : 'no reason given';
    // Python's answer (which image, which reader) is for one movie at a time: mt_track on that movie gives it whole.
    if (answerReplies.has(reply)) return ANSWER_REASON;
    const lines = text.split('\n').map(line => line.trim()).filter(Boolean);
    // A Python traceback's useful line is its last: the exception and its message.
    const raised = lines.some(line => line.includes('Traceback (most recent call last)'))
      ? lines.filter(line => /^[A-Za-z_][\w.]*(?:Error|Exception): /u.test(line)).at(-1)
      : undefined;
    return (raised ?? lines.slice(0, 2).join(' ')).slice(0, 600);
  };

  /** The movies a call names, canonical and checked, before anything runs. */
  function batchMovies(args: TrackManyArgs): string[] {
    let paths: string[];
    if (args.folder !== undefined) {
      const raw = args.folder.trim();
      if (!isAbsolute(raw)) throw new Error(`folder must be an absolute path; received ${JSON.stringify(raw)}.`);
      let folder: string;
      try {
        folder = realpathSync(raw);
      } catch {
        throw new Error(`folder does not exist or is not readable: ${raw}.`);
      }
      if (!statSync(folder).isDirectory()) throw new Error(`folder is not a folder: ${folder}. Pass movies for single files.`);
      const test = args.pattern === undefined ? null : namePattern(args.pattern);
      paths = readdirSync(folder, { withFileTypes: true })
        .filter(entry => (entry.isFile() || entry.isSymbolicLink()) && !entry.name.startsWith('.'))
        .filter(entry => TRACKABLE_EXTENSIONS.has(extname(entry.name).toLowerCase()))
        .filter(entry => test === null || test.test(entry.name))
        .map(entry => join(folder, entry.name))
        .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
      if (paths.length < 2) {
        throw new Error(`folder holds ${paths.length} movie file${paths.length === 1 ? '' : 's'}${args.pattern === undefined ? '' : ` matching ${args.pattern}`}: ${folder}. mt_track_many needs 2 or more; use mt_track for one.`);
      }
      if (paths.length > MAX_BATCH_MOVIES) {
        throw new Error(`folder holds ${paths.length} movie files; one call tracks at most ${MAX_BATCH_MOVIES}. Pass pattern, or list movies, to split them.`);
      }
    } else {
      paths = args.movies!;
    }
    const canonical = paths.map((raw, index) => {
      const label = args.movies === undefined ? basename(raw) : `movies[${index}]`;
      const file = resolveExistingFile(raw, label);
      return realpathSync(file.path);
    });
    const seen = new Map<string, number>();
    for (const [index, path] of canonical.entries()) {
      const earlier = seen.get(path);
      if (earlier !== undefined) throw new Error(`movies[${earlier}] and movies[${index}] are the same file: ${path}. List each movie once.`);
      seen.set(path, index);
    }
    return canonical;
  }

  /**
   * The output folder: the one named, or a managed one named from the batch
   * key, the running code and the movies' stamps (managedBatchName).
   */
  function batchOutputDirectory(raw: string | undefined, key: string, paths: readonly string[]): string {
    if (raw === undefined) {
      const root = approvedRoot(analysisRoot());
      const directory = join(root, managedBatchName(key, currentSource(), paths.map(batchMovieStamp)));
      try { mkdirSync(directory, { mode: 0o700 }); } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error; }
      const entry = lstatSync(directory);
      if (entry.isSymbolicLink() || !entry.isDirectory()) throw new Error(`The managed batch folder is not a plain folder: ${directory}. Move it away, or pass output_dir.`);
      const canonical = realpathSync(directory);
      assertOutputRoot(canonical, 'managed batch folder');
      return canonical;
    }
    const trimmed = raw.trim();
    if (!isAbsolute(trimmed)) throw new Error(`output_dir must be an absolute path; received ${JSON.stringify(trimmed)}.`);
    if (trimmed.includes('\0')) throw new Error('output_dir must not contain a NUL byte.');
    checkOutputDirectory(trimmed, 'output_dir');
    let entry: ReturnType<typeof lstatSync> | null = null;
    try { entry = lstatSync(trimmed); } catch { /* Created below. */ }
    if (entry?.isSymbolicLink()) throw new Error(`output_dir is a symbolic link: ${trimmed}. Name the folder itself.`);
    if (entry !== null && !entry.isDirectory()) throw new Error(`output_dir exists and is not a folder: ${trimmed}.`);
    if (entry === null) {
      try {
        mkdirSync(trimmed, { mode: 0o700 });
      } catch {
        throw new Error(`output_dir cannot be created: ${trimmed}. Its parent folder must exist and be writable.`);
      }
    }
    const canonical = realpathSync(trimmed);
    assertOutputRoot(canonical, 'output_dir');
    return canonical;
  }

  /**
   * Suggest, choose one threshold, track, then table; the manifest is saved
   * after every step. Movies are independent, so up to batchWorkers() of them
   * are suggested, then tracked, side by side; each gives the result it gives alone.
   */
  async function runBatch(directory: string, manifest: BatchManifest, args: TrackManyArgs, signal: AbortSignal): Promise<void> {
    const save = () => writeManifest(directory, manifest);
    const workers = batchWorkers();
    const shared = Object.fromEntries(BATCH_SUGGEST_OPTIONS.filter(key => args[key] !== undefined).map(key => [key, args[key]]));
    await eachSideBySide(manifest.movies.filter(movie => movie.state === 'pending'), workers, async movie => {
      const reply = await callRegistered(mtSuggestTool, { movie_path: movie.path, ...shared }, signal);
      // Stopped with the connector: leave the movie as it was, so the next process resumes it.
      if (signal.aborted) return;
      const report = reply.structuredContent as z.infer<typeof mtrackSuggestResultSchema> | undefined;
      if (reply.isError === true || report?.suggestion === undefined) {
        movie.state = 'failed';
        movie.reason = replyReason(reply);
      } else {
        movie.state = 'suggested';
        movie.suggestion = {
          thresholdSnr: report.suggestion.threshold_snr,
          plausibleRange: report.suggestion.plausible_range,
          reliable: report.suggestion.knee_found && report.suggestion.noise_response_measurable,
        };
        movie.nFrames = report.sourceFrameIndices?.length ?? 0;
        if (report.series !== undefined) movie.series = report.series;
      }
      save();
    }, signal);
    if (signal.aborted) return;
    const frames = manifest.movies.reduce((total, movie) => total + (movie.state === 'failed' ? 0 : movie.nFrames ?? 0), 0);
    if (frames > MAX_BATCH_FRAMES) {
      manifest.table = { error: `${frames} frames in all; one call tracks at most ${MAX_BATCH_FRAMES}. Track fewer movies per call, or set max_frames.` };
      save();
      return;
    }
    if (manifest.threshold.source === null) {
      const suggestions = manifest.movies.filter(movie => movie.suggestion !== undefined).map(movie => movie.suggestion!);
      const chosen = chooseThreshold(suggestions);
      manifest.threshold = args.threshold_snr === undefined ? chosen : { value: args.threshold_snr, source: 'given', range: chosen.range };
      save();
    }
    const trackOptions = Object.fromEntries(BATCH_TRACK_OPTIONS.filter(key => args[key] !== undefined).map(key => [key, args[key]]));
    await eachSideBySide(manifest.movies.filter(movie => movie.state === 'suggested'), workers, async movie => {
      const threshold = manifest.threshold.value ?? movie.suggestion!.thresholdSnr;
      const resultPath = join(directory, `${movie.name}.result.json`);
      const replace = movie.attempted === true;
      movie.attempted = true;
      movie.thresholdSnr = threshold;
      save();
      const reply = await callRegistered(mtTrackTool, {
        movie_path: movie.path, output_path: resultPath, ...trackOptions, threshold_snr: threshold,
        ...(replace ? { overwrite: true } : {}),
      }, signal);
      if (signal.aborted) return;
      const content = reply.structuredContent as { status?: string; document?: { qc: { trust?: { growth_rate: { status: string; line: string } } | null }; summary: Record<string, number> } } | undefined;
      if (reply.isError === true || content?.status !== 'ok' || content.document === undefined) {
        movie.state = 'failed';
        movie.reason = replyReason(reply);
      } else {
        const trust = content.document.qc.trust?.growth_rate;
        const printable = trust !== undefined && (trust.status === 'usable' || trust.status === 'usable_with_caveats');
        const median = content.document.summary['growth_rate_um_min.median'];
        const n = content.document.summary['growth_rate_um_min.n'];
        movie.state = 'tracked';
        movie.resultPath = resultPath;
        movie.trackedAt = new Date().toISOString();
        movie.source = currentSource();
        movie.growth = {
          status: trust?.status ?? 'not_measured',
          medianUmMin: printable && median !== undefined ? median : null,
          nSegments: printable && n !== undefined ? Math.round(n) : null,
          line: (trust?.line ?? 'This result records no trust status.').slice(0, 2000),
        };
      }
      save();
    }, signal);
    if (signal.aborted) return;
    const tracked = manifest.movies.filter(movie => movie.state === 'tracked');
    // A written table is final. A refused one is tried again on the next
    // call, since its cause (a file in the way) may have been moved.
    if (manifest.table?.files !== undefined) return;
    if (tracked.length === 0) {
      manifest.table = { error: 'No movie was tracked, so no table was written.' };
      save();
      return;
    }
    // New names rather than overwrite: files already in output_dir, or left
    // by a killed attempt, are never replaced.
    const taken = (stem: string) => ['_stats.csv', '_growth_rates.csv', '_group_medians.csv', '_group_stats.csv', '_table.json', '_summary.txt']
      .some(suffix => existsSync(join(directory, `${stem}${suffix}`)));
    let stem = 'movies';
    for (let index = 2; taken(stem) && index <= 50; index += 1) stem = `movies-${index}`;
    let plot = join(directory, 'conditions.png');
    for (let index = 2; existsSync(plot) && index <= 50; index += 1) plot = join(directory, `conditions-${index}.png`);
    // The figure also writes .svg and .csv beside the .png; none may exist.
    const figureTaken = (png: string) => ['.png', '.svg', '.csv'].some(suffix => existsSync(png.slice(0, -4) + suffix));
    for (let index = 2; figureTaken(plot) && index <= 50; index += 1) plot = join(directory, `conditions-${index}.png`);
    const reply = await callRegistered(mtStatsTableTool, {
      result_paths: tracked.map(movie => movie.resultPath!),
      labels: tracked.map(movie => movie.name),
      groups: tracked.map(movie => movie.group),
      ...(tracked.every(movie => movie.experiment !== undefined) ? { replicates: tracked.map(movie => movie.experiment!) } : {}),
      output_prefix: join(directory, stem),
      plot_path: plot,
      movie_paths: tracked.map(movie => movie.path),
    }, signal);
    if (signal.aborted) return;
    const table = reply.structuredContent as { files?: Record<string, string>; groups?: { group: string; n: number; mean_um_min: number | null; sem_um_min: number | null }[]; comparisons?: { text: string }[]; biology?: { table_text: string } } | undefined;
    manifest.table = reply.isError === true || table?.files === undefined
      ? { error: replyReason(reply) }
      : {
          files: table.files,
          groups: (table.groups ?? []).map(group => ({ group: group.group, n: group.n, meanUmMin: group.mean_um_min, semUmMin: group.sem_um_min })),
          ...(table.comparisons === undefined ? {} : { comparisons: table.comparisons.map(row => row.text) }),
          ...(table.biology === undefined ? {} : { biology: table.biology.table_text.split('\n').slice(0, 40).map(line => line.slice(0, 4000)) }),
          source: currentSource(),
        };
    save();
  }

  /** The comparison rows of the table file `mtrack table` wrote, or [] when it cannot be read. */
  function tableComparisonRows(path: string | undefined): Parameters<typeof comparisonText>[0][] {
    if (path === undefined || !existsSync(path)) return [];
    try {
      if (statSync(path).size > 8_000_000) return [];
      const rows = (JSON.parse(readFileSync(path, 'utf8')) as { comparisons?: unknown }).comparisons;
      return Array.isArray(rows) ? rows.filter((row): row is Parameters<typeof comparisonText>[0] =>
        typeof row === 'object' && row !== null && typeof (row as { text?: unknown }).text === 'string'
        && typeof (row as { reference?: unknown }).reference === 'string') : [];
    } catch {
      return [];
    }
  }

  function trackManyReply(directory: string, job: BatchJob, startedAt: number): CallToolResult {
    const manifest = job.manifest;
    const finished = manifest.movies.every(movie => movie.state === 'tracked' || movie.state === 'failed');
    const status = job.running ? 'running' : finished && manifest.table?.files !== undefined ? 'complete' : 'stopped';
    // Line 1 is the comparison the caller asked for, once every movie is in the table.
    // The manifest keeps Python's sentences; the numbers come from the table file's rows.
    const rows = tableComparisonRows(manifest.table?.files?.['table_json']);
    const comparisons = (manifest.table?.comparisons ?? []).map(text => comparisonText(rows.find(row => row.text === text) ?? { reference: '', text }));
    // `lines` is every sentence, kept in the summary file; `reply` is the answer, its caveats and one next step.
    const splitComparison = (comparison: string) => batchComparisonLines(comparison.replace(/ over (\d+) movies? per group\. (?=\1 movies? per group)/u, '. ').replace(/\. (?=\d+ movies? per group)/u, '.\n'));
    const lines = comparisons.length > 0
      // Python names the movies per group twice; the second sentence keeps it.
      ? [...splitComparison(comparisons[0]!), ...comparisons.slice(1), progressLine(manifest, job.running)]
      : [progressLine(manifest, job.running)];
    const reused = reuseLine(manifest, job.startedAt, currentSource(), movie => {
      try { return movie.resultPath === undefined ? null : statSync(movie.resultPath).mtime; } catch { return null; }
    }, status === 'complete');
    if (reused !== null) lines.push(reused);
    if (job.error !== undefined) lines.push(`The batch stopped: ${job.error} Send the same call again to resume.`);
    const threshold = thresholdLine(manifest);
    if (threshold !== null) lines.push(threshold);
    if (manifest.threshold.source === 'given' && manifest.threshold.value !== null) {
      const outside = manifest.movies.filter(movie => movie.suggestion !== undefined
        && (manifest.threshold.value! < movie.suggestion.plausibleRange[0] || manifest.threshold.value! > movie.suggestion.plausibleRange[1]));
      if (outside.length > 0) lines.push(`Outside the plausible range of: ${outside.map(movie => `${movie.name} (${movie.suggestion!.plausibleRange.join('–')})`).join('; ')}.`);
    }
    lines.push(...manifest.movies.map(movieLine));
    const groups = manifest.table?.groups ?? [];
    if (groups.length > 0) {
      // The comparison lines carry the interval and its unit (docs/SCIENCE.md §5.4); no SEM is quoted.
      // Without a comparison the group means are the answer, so they get a line each.
      if (comparisons.length === 0) {
        lines.push('', 'Groups (mean of movie medians):');
        for (const group of groups) {
          lines.push(group.meanUmMin === null
            ? `${group.group}: no movie with a usable growth rate`
            : `${group.group}: ${shortNumber(group.meanUmMin)} µm/min, ${group.n} movie${group.n === 1 ? '' : 's'}`);
        }
      }
      // Biology by group (mtrack table --movie): compared rows in full, the others named once.
      if (manifest.table?.biology !== undefined) {
        const biology = biologyReply(manifest.table.biology, groups.length);
        if (biology.lines.length > 0 || biology.notCompared.length > 0) lines.push('');
        lines.push(...biology.lines);
        if (biology.notCompared.length > 0) {
          // What else moves these values, less any that is itself in the list (comet density does not change with comet density).
          const movers = ['comet density', 'detection noise', 'cell shape'].filter(mover => !biology.notCompared.includes(mover));
          const moved = movers.length > 1 ? `${movers.slice(0, -1).join(', ')} or ${movers.at(-1)}` : movers.join('');
          lines.push(`Not compared between groups: ${biology.notCompared.join(', ')}. Each also changes with ${moved}. Values: ${basename(manifest.table?.files?.['biology_csv'] ?? 'the biology table')}.`);
        }
      }
      if (new Set(manifest.movies.map(movie => movie.group)).size === 1) lines.push('All movies are in one group; pass groups to compare conditions.');
    }
    if (manifest.table?.error !== undefined) lines.push('', `No table: ${manifest.table.error}`);
    const reply: string[] = [];
    if (comparisons.length > 0) {
      const [first, ...extra] = comparisons.map(splitComparison);
      reply.push(...first!.slice(0, 2), ...extra.map(parts => parts[0]!));
      reply.push(...new Set([first!.slice(2), ...extra.map(parts => parts.slice(1))].flatMap(comparisonCaveats)));
    }
    reply.push(...progressWithStatus(progressLine(manifest, job.running), job.running ? null : movieStatusLine(manifest.movies)));
    reply.push(...noRateLines(manifest.movies));
    const seriesLines = new Set(manifest.movies.filter(movie => movie.state === 'tracked')
      .map(movie => seriesSelectionLine(movie.series)).filter(Boolean));
    if (seriesLines.size === 1) reply.push(`Multi-image files: ${[...seriesLines][0]}`);
    if (seriesLines.size > 1) reply.push('The series numbers for each movie are in the batch summary.');
    // Reuse by this same code changes nothing; reuse by other code does.
    const reuseShort = reuseCaveat(reused);
    if (reuseShort !== null) reply.push(reuseShort);
    if (job.error !== undefined) reply.push(`The batch stopped: ${job.error} Send the same call again to resume.`);
    const thresholdShort = batchThresholdCaveat(manifest);
    if (thresholdShort !== null) reply.push(thresholdShort);
    const groupsStart = lines.indexOf('Groups (mean of movie medians):');
    if (groupsStart >= 0) reply.push('', ...lines.slice(groupsStart, groupsStart + 1 + groups.length));
    reply.push(...lines.filter(line => line.startsWith('All movies are in one group') || line.startsWith('No table: ')));
    if (status === 'complete') reply.push('Next: mt_review_gallery checks each movie.');
    const files = manifest.table?.files;
    if (files !== undefined) {
      // Every sentence left out of the reply is in this file, beside the table.
      const summaryPath = files['table_json']?.endsWith('_table.json') ? `${files['table_json'].slice(0, -'_table.json'.length)}_summary.txt` : join(directory, 'summary.txt');
      let summary: string | null = summaryPath;
      // The comparison figure has no caption; its one sentence is here.
      if (files['plot'] !== undefined) lines.push('', `${basename(files['plot'])}: each point is one movie; lines are group means.`);
      try { writeFileSync(summaryPath, `${lines.join('\n')}\n`); } catch { summary = null; }
      reply.push('', 'Files', ...[summary, files['plot'], files['plot_twin'], files['plot_csv'], files['stats_csv'], files['biology_csv'], files['table_json']].filter((path): path is string => path !== undefined && path !== null));
    }
    if (files === undefined) reply.push(`Results folder: ${directory}`);
    const structuredContent = mtrackTrackManyResultSchema.parse({
      schema: MTRACK_TRACK_MANY_SCHEMA,
      status,
      outputDir: directory,
      manifestPath: join(directory, BATCH_MANIFEST_NAME),
      threshold: manifest.threshold,
      movies: manifest.movies.map(({ attempted: _attempted, size: _size, mtimeMs: _mtime, companions: _companions, trackedAt: _at, source: _source, ...movie }) => movie),
      ...(manifest.table === undefined ? {} : { table: (({ source: _source, ...table }) => table)(manifest.table) }),
      ...(job.error === undefined ? {} : { error: job.error.slice(0, 4000) }),
      elapsedMs: Date.now() - startedAt,
    });
    return {
      structuredContent,
      content: [{ type: 'text', text: boundedLines(reply, TABLE_REPLY_CHARS, 'Further lines omitted; every movie is in structuredContent.movies.') }],
    };
  }

  server.registerTool(
    'mt_track_many',
    {
      title: 'Track and compare many movies in one call',
      description:
        `Use for "compare these movies" or "track this folder": tracks 2 to ${MAX_BATCH_MOVIES} movies with one shared threshold, then writes the comparison table and plot. A call waits about 55 s; if movies remain, send the same call again. Tracking already done is reused and the reply says when; fresh true tracks again. Writes files.`,
      inputSchema: trackManyInput,
      outputSchema: mtrackTrackManyResultSchema,
      annotations: {
        title: 'Track and compare many movies',
        readOnlyHint: false,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      },
      _meta: appMeta(['model']),
    },
    async (args, extra): Promise<CallToolResult> => timedWithProgress('mt_track_many', extra, async () => {
      const startedAt = Date.now();
      try {
        const waitMs = batchCallWaitMs(startedAt);
        const paths = batchMovies(args);
        const names = movieNames(paths);
        const groups = movieGroups(paths, args.groups);
        const experiments = args.experiments === undefined ? undefined : movieGroups(paths, args.experiments, 'experiments');
        const options = Object.fromEntries([...BATCH_TRACK_OPTIONS, 'threshold_snr' as const]
          .filter(key => args[key] !== undefined).map(key => [key, args[key]]));
        const key = batchKey(paths.map((path, index) => ({ path, group: groups[index]!, experiment: experiments?.[index] })), options);
        const directory = batchOutputDirectory(args.output_dir, key, paths);
        const fresh = args.fresh === true;
        let job = batchJobs.get(directory);
        if (job !== undefined && job.key !== key) {
          if (job.running) throw new Error(`output_dir is in use by another mt_track_many batch still running: ${directory}. Wait for it, or choose another output_dir.`);
          batchJobs.delete(directory);
          job = undefined;
        }
        // A finished job whose record was moved away is not reused: its files may be gone too.
        if (job !== undefined && !job.running && !existsSync(join(directory, BATCH_MANIFEST_NAME))) {
          batchJobs.delete(directory);
          job = undefined;
        }
        // fresh true starts over once; the same call sent again collects that run.
        if (fresh && job !== undefined && !job.fresh) {
          if (job.running) throw new Error(`This batch is still running: ${directory}. Send the call without fresh true to collect it, then send fresh true to track again.`);
          batchJobs.delete(directory);
          job = undefined;
        }
        // Every call, not only the first: a movie replaced since its result was
        // written would otherwise come back as a finished comparison.
        if (job !== undefined) {
          for (const movie of job.manifest.movies) {
            if (!sameBatchMovie(movie)) {
              throw new Error(`${basename(movie.path)} changed after this batch started, so its finished movies no longer share one setting. Send the same call with fresh true to track every movie again, or choose another output_dir.`);
            }
          }
        }
        const unfinished = (manifest: BatchManifest) => manifest.table?.files === undefined;
        if (job === undefined || (!job.running && (job.error !== undefined || unfinished(job.manifest)))) {
          const stored = job?.manifest ?? readManifest(directory);
          if (stored !== null && stored.key !== key) {
            throw new Error(`output_dir already holds a batch of other movies or settings (${BATCH_MANIFEST_NAME}): ${directory}. Choose another output_dir.`);
          }
          // The record on disk is trusted only where it agrees with this call:
          // same movies, names and groups, and results named inside this folder.
          if (stored !== null && (stored.movies.length !== paths.length || stored.movies.some((movie, index) =>
            movie.path !== paths[index] || movie.name !== names[index] || movie.group !== groups[index]
            || movie.experiment !== experiments?.[index]
            || (movie.resultPath !== undefined && movie.resultPath !== join(directory, `${movie.name}.result.json`))))) {
            throw new Error(`${BATCH_MANIFEST_NAME} in output_dir does not match this call's movies, names or groups: ${directory}. Choose another output_dir.`);
          }
          const manifest: BatchManifest = stored ?? {
            schema: BATCH_MANIFEST_SCHEMA,
            key,
            options,
            threshold: { value: null, source: null, range: null },
            movies: paths.map((path, index): BatchMovie => {
              const stamp = batchMovieStamp(path);
              return {
                path, name: names[index]!, group: groups[index]!,
                ...(experiments === undefined ? {} : { experiment: experiments[index]! }),
                ...stamp, state: 'pending',
              };
            }),
          };
          if (fresh && stored !== null) {
            // Every movie is suggested and tracked again; a result file it
            // left is replaced (attempted), and the table is drawn anew.
            for (const movie of manifest.movies) {
              const stamp = batchMovieStamp(movie.path);
              movie.size = stamp.size;
              movie.mtimeMs = stamp.mtimeMs;
              if (stamp.companions === undefined) delete movie.companions;
              else movie.companions = stamp.companions;
              movie.state = 'pending';
              for (const field of ['reason', 'suggestion', 'nFrames', 'series', 'thresholdSnr', 'growth', 'trackedAt', 'source'] as const) delete movie[field];
              if (movie.resultPath !== undefined) movie.attempted = true;
            }
            manifest.threshold = { value: null, source: null, range: null };
            delete manifest.table;
          }
          for (const movie of manifest.movies) {
            if (!sameBatchMovie(movie)) {
              throw new Error(`${basename(movie.path)} changed after this batch started, so its finished movies no longer share one setting. Send the same call with fresh true to track every movie again, or choose another output_dir.`);
            }
          }
          // Draw the table again when the saved table's source identity differs from the
          // running code.
          if (manifest.table?.files !== undefined && !sameSource(manifest.table.source, currentSource())) delete manifest.table;
          if (stored === null || fresh) writeManifest(directory, manifest);
          const created: BatchJob = { key, manifest, running: true, done: Promise.resolve(), startedAt: Date.now(), fresh };
          // The job's signal is its own: the host ending this call must not
          // stop the movies the next call will collect.
          const controller = jobController();
          created.done = runBatch(directory, manifest, args, controller.signal)
            .catch((error: unknown) => { created.error = error instanceof Error ? error.message : String(error); })
            .finally(() => { created.running = false; releaseJob(controller); });
          batchJobs.set(directory, created);
          job = created;
        }
        const current = job;
        if (current.running) await waitForJob(current.done, waitMs - (Date.now() - startedAt), extra.signal);
        return trackManyReply(directory, current, startedAt);
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // -------------------------------------------------- mt_read_review_sheet

  const MAX_REVIEW_SHEET_BYTES = 4 * 1024 * 1024;

  server.registerTool(
    'mt_read_review_sheet',
    {
      title: 'Read a person\'s exported review sheet',
      description:
        `Use when the person has marked movies on the review page and exported the sheet: reads each movie's keep / needs fix / exclude mark and note. Act on the marks: track again or correct needs-fix movies and leave excluded ones out of comparisons, matching rows by file name. Marks are judgements made on previews, not measurements. Read-only.`,
      inputSchema: z.object({
        path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
          .describe('Absolute path to the exported review sheet; use the .json export, not the CSV.'),
      }).strict(),
      outputSchema: mtrackReviewSheetResultSchema,
      annotations: readOnly('Read an exported review sheet'),
      _meta: appMeta(['model']),
    },
    async (args): Promise<CallToolResult> => timed('mt_read_review_sheet', async () => {
      try {
        const file = resolveExistingFile(args.path, 'path');
        if (extname(file.path).toLowerCase() !== '.json') {
          throw new Error(
            `path must be the JSON review sheet (Export marks on the gallery page); received ${JSON.stringify(basename(file.path))}.`,
          );
        }
        if (file.bytes > MAX_REVIEW_SHEET_BYTES) {
          throw new Error(`The review sheet is ${describeBytes(file.bytes)}, over the ${describeBytes(MAX_REVIEW_SHEET_BYTES)} limit for a sheet of at most 200 movies.`);
        }
        const bytes = readFileSync(file.path);
        // Strict: no repeated keys, and refusals that do not quote the file.
        const origin = { label: 'The review sheet', file: file.path };
        const sheet = objectValue(parseJsonText(decodeJsonBytes(bytes, origin), origin, { maxBytes: MAX_REVIEW_SHEET_BYTES }));
        if (sheet?.['schema'] !== MTRACK_GALLERY_TRIAGE_SCHEMA) {
          throw new Error(`The file does not declare the ${MTRACK_GALLERY_TRIAGE_SCHEMA} review-sheet schema (${file.path}). Use Export marks on the review gallery page.`);
        }
        const rawItems = Array.isArray(sheet['items']) ? sheet['items'] : null;
        if (rawItems === null) throw new Error('The review sheet has no items array.');
        const text = (value: unknown, maximum: number): string | null => (
          typeof value === 'string' && value.length > 0 ? value.replace(/[\u0000-\u001f\u007f]+/gu, ' ').slice(0, maximum) : null
        );
        const marks = new Set(['keep', 'needs_fix', 'exclude']);
        const verdicts = new Set(['pass', 'warn', 'fail']);
        const items = rawItems.slice(0, 200).map((raw, index) => {
          const row = objectValue(raw) ?? {};
          const mark = row['reviewer_mark'];
          if (mark !== null && mark !== undefined && !(typeof mark === 'string' && marks.has(mark))) {
            throw new Error(`items[${index}].reviewer_mark is invalid; expected keep, needs_fix, exclude or null.`);
          }
          const verdict = row['qc_verdict'];
          return {
            itemId: text(row['item_id'], 64) ?? `item-${index + 1}`,
            label: text(row['label'], 200) ?? `Movie ${index + 1}`,
            group: text(row['group'], 200),
            plane: text(row['plane'], 120),
            filename: text(row['filename'], 1024),
            sourceSha256: text(row['source_sha256'], 80),
            framesSha256: text(row['frames_sha256'], 80),
            resultId: text(row['result_id'], 80),
            analysisResultId: text(row['analysis_result_id'], 80),
            tracked: row['tracked'] === true,
            qcVerdict: typeof verdict === 'string' && verdicts.has(verdict) ? verdict : null,
            qcFlagCodes: Array.isArray(row['qc_flag_codes'])
              ? row['qc_flag_codes'].map(code => text(code, 128)).filter((code): code is string => code !== null).slice(0, 64)
              : [],
            reviewerMark: typeof mark === 'string' ? mark : null,
            reviewerNote: text(row['reviewer_note'], 2000),
            proposedMark: typeof row['proposed_mark'] === 'string' && marks.has(row['proposed_mark']) ? row['proposed_mark'] as 'keep' | 'needs_fix' | 'exclude' : null,
          };
        });
        const counts = { keep: 0, needsFix: 0, exclude: 0, unmarked: 0 };
        for (const item of items) {
          if (item.reviewerMark === 'keep') counts.keep += 1;
          else if (item.reviewerMark === 'needs_fix') counts.needsFix += 1;
          else if (item.reviewerMark === 'exclude') counts.exclude += 1;
          else counts.unmarked += 1;
        }
        const structuredContent = mtrackReviewSheetResultSchema.parse({
          schema: MTRACK_REVIEW_SHEET_SCHEMA,
          path: file.path,
          bytes: bytes.byteLength,
          sha256: createHash('sha256').update(bytes).digest('hex'),
          galleryId: text(sheet['gallery_id'], 80),
          galleryTitle: text(sheet['gallery_title'], 200),
          exportedAt: text(sheet['exported_at'], 64),
          counts,
          nItems: rawItems.length,
          items,
          itemsTruncated: rawItems.length > items.length,
        });
        // A strided display bundle carries its own display result id; the
        // analysis result it came from is the one the curation tools take.
        // Ids and checksums stay in structuredContent: the text names the file.
        const resultText = (item: typeof items[number]): string => {
          if (!item.tracked) return ', not tracked';
          if (item.analysisResultId === null || item.analysisResultId === item.resultId) return '';
          return ', shown from a reduced viewer file: curate the result it was made from';
        };
        const rows = items.map(item => (
          `- ${item.itemId} "${item.label}"${item.group ? ` [${item.group}]` : ''}${item.plane ? ` (${item.plane})` : ''}: `
          + `${item.reviewerMark ?? (item.proposedMark ? `${item.proposedMark} (proposed by mtrack from the trust status, not reviewed)` : 'unmarked')}${item.reviewerNote ? ` — note: "${item.reviewerNote}"` : ''}; `
          + `${item.filename ?? 'file not recorded'}${resultText(item)}`
          // The verdict in words; its flag codes stay in structuredContent.items.
          + `${item.qcVerdict ? `, ${({ pass: 'checks passed', warn: 'checks raised warnings', fail: 'checks failed' } as Record<string, string>)[item.qcVerdict] ?? `checks ${item.qcVerdict}`}` : ''}.`
        ));
        const lines = [
          `Review sheet for "${structuredContent.galleryTitle ?? 'untitled gallery'}" (${structuredContent.galleryId ?? 'gallery id not recorded'}), exported ${structuredContent.exportedAt ?? 'at an unrecorded time'}: `
          + `${counts.keep} keep, ${counts.needsFix} needs fix, ${counts.exclude} exclude, ${counts.unmarked} unmarked`
          + `${items.some(item => item.reviewerMark === null && item.proposedMark) ? `; mtrack proposed a mark for ${items.filter(item => item.reviewerMark === null && item.proposedMark).length} unmarked rows from their trust status` : ''}.`,
          'These marks are a person\'s judgements made on downsampled previews. They are notes, not measurements, and change no result. Match each row to its movie by file name, not by label.',
          ...rows,
          ...(structuredContent.itemsTruncated ? [`… ${rawItems.length - items.length} more rows in ${file.path}.`] : []),
        ];
        const reply = lines.join('\n');
        return {
          structuredContent,
          content: [{ type: 'text', text: boundedLines(reply.split('\n'), 12_000, 'Further review rows omitted; every row is in structuredContent.items.') }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // ------------------------------------------------------ mt_save_curation

  const saveInput = z.object({
    bundle_id: z.string().regex(/^[a-f0-9]{64}$/u)
      .describe('Bundle id returned by mt_view, mt_track, mt_demo, or mt_open_movie. The connector derives the destination from this handle.'),
    kind: mtrackSaveKindSchema
      .describe('Closed export kind. This selects one server-owned suffix; it is never interpreted as a path.'),
    scope: mtrackSaveScopeSchema.optional()
      .describe('Which tracks the table holds: all, non_rejected or marked. Required for segments_csv and summary_csv; refused for kinds other than the four CSV tables.'),
    text: z.string().min(1)
      .max(MTRACK_LIMITS.maxSaveBytes, {
        error: issue => saveTooLargeMessage(typeof issue.input === 'string' ? Buffer.byteLength(issue.input, 'utf8') : MTRACK_LIMITS.maxSaveBytes + 1),
      })
      .describe('Exact text the viewer exported. It is checked before anything is written.'),
  }).strict();

  function viewerMarksMovieName(filename: string | null | undefined): string {
    return clipboardMovieName(basename((filename ?? '').replaceAll('\\', '/'))) || 'tracking result';
  }

  async function checkViewerMarksSave(text: string, bundleBytes: Buffer, signal: AbortSignal): Promise<void> {
    // The retained bytes identify the exact movie the person is viewing, even
    // if the original viewer file has since been moved or replaced.
    const result = JSON.parse(bundleBytes.toString('utf8')).result;
    const doc = marksDocument.parse(parseJsonText(text, { label: 'Marks file' }, { maxBytes: MTRACK_LIMITS.maxSaveBytes }));
    const name = viewerMarksMovieName(result.source.filename);
    const checksum = result.source.sha256?.replace(/^sha256:/u, '');
    if (doc.movie.name !== name || doc.movie.sha256 !== (checksum || undefined)) {
      throw new Error('These marks belong to a different movie.');
    }
    if (doc.result_id !== result.result_id) throw new Error('These marks belong to a different tracking result.');
    const interpreter = await resolveInterpreterForRequest(process.env, options.root, signal);
    const dir = createTemporaryDirectory('mtrack-save-marks-');
    try {
      const file = join(dir, 'marks.json');
      writeFileSync(file, text, { mode: 0o600, flag: 'wx' });
      const outcome = await runPython(interpreter.path, buildPythonCodeArgv(viewerMarksReader, [file]), {
        cwd: options.root, env: childEnvironment(options.root), signal,
        timeoutMs: MTRACK_LIMITS.maxTrackTimeoutMs,
        stdin: JSON.stringify([{ ...result.source, filename: name }, result.result_id ? [result.result_id] : [],
          result.params?.load ?? {}, result.qc?.viewer_adaptation?.n_source_frames ?? null]),
      });
      if (outcome.exitCode !== 0) throw new Error(markRefusal(outcome) ?? 'mtrack could not validate the marks file.');
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }

  function replaceSaveAtomically(path: string, text: string): void {
    // A same-directory temporary file keeps rename atomic and avoids following
    // a symlink that appears at the leaf between validation and replacement:
    // rename replaces that directory entry rather than opening its target.
    const temporaryDirectory = mkdtempSync(join(dirname(path), '.mtrack-save-'));
    const temporaryPath = join(temporaryDirectory, basename(path));
    try {
      writeFileSync(temporaryPath, text, { encoding: 'utf8', flag: 'wx', mode: 0o600 });
      renameSync(temporaryPath, path);
    } finally {
      rmSync(temporaryDirectory, { recursive: true, force: true });
    }
  }

  registerAppTool(
    server,
    'mt_save_curation',
    {
      title: 'Save validated microtubule curation output',
      description:
        `Used by the docked viewer panel when a person presses Save for a table, the curation log or ground truth in the File menu, or Save marks… in the Marks tab; do not call it yourself. Saves the checked file beside the tracking file the viewer shows, under a fixed name, replacing an earlier save of that kind.`,
      inputSchema: saveInput,
      outputSchema: mtrackSaveResultSchema,
      annotations: {
        title: 'Save validated microtubule curation output',
        readOnlyHint: false,
        destructiveHint: true,
        idempotentHint: true,
        openWorldHint: false,
      },
      // Both the embedded page and the model can call this. App-only visibility
      // would hide the confirmation and actual path from the conversation.
      _meta: { ui: { visibility: ['model', 'app'] } },
    },
    async (args, extra): Promise<CallToolResult> => timed('mt_save_curation', async () => {
      try {
        // The retained handle is the sole authority for a destination. Resolve
        // it before any filesystem operation; every registry failure is a
        // refusal with recovery instructions, never a fallback directory.
        const target = bundles.saveTarget(args.bundle_id);
        const leaf = saveLeafName(target.stem, args.kind, args.scope);
        const bytes = validateSavePayload(args.kind, args.text, args.scope);
        const derived = join(target.dir, leaf);
        if (args.kind === 'marks') {
          // Reserve the destination before Python yields, so a later save
          // cannot finish first and be overwritten by this one.
          assertWritableJsonPath(derived, 'marks destination', true, 'mtrack.marks.v1');
          await checkViewerMarksSave(args.text, target.bundleBytes, extra.signal);
          // Another tool call could have made the handle ambiguous during validation.
          const current = bundles.saveTarget(args.bundle_id);
          if (current.sourcePath !== target.sourcePath) throw new Error('The viewer source changed while saving. Open it and save again.');
        }
        const path = args.kind === 'curation' || args.kind === 'groundtruth' || args.kind === 'marks'
          ? assertWritableJsonPath(derived, `${args.kind} destination`, true, `mtrack.${args.kind}.v1`)
          : assertWritableCsvPath(
            derived, `${args.kind} destination`, true, saveCsvHeader(args.kind, args.scope),
            previousSaveCsvHeaders(args.kind, args.scope),
          );

        let replaced = false;
        try {
          replaced = lstatSync(path).isFile();
        } catch {
          // First save: no directory entry exists at the derived leaf.
        }
        replaceSaveAtomically(path, args.text);

        const structuredContent = mtrackSaveResultSchema.parse({
          schema: MTRACK_SAVE_SCHEMA,
          bundleId: args.bundle_id,
          kind: args.kind,
          ...(args.scope === undefined ? {} : { scope: args.scope }),
          path,
          bytes,
          replaced,
        });
        return {
          structuredContent,
          content: [{
            type: 'text',
            text: `Saved ${args.kind}${args.scope === undefined ? '' : `, scope ${args.scope}`}, ${bytes} bytes${replaced ? ', replacing the earlier file' : ''}.\n\nFiles\n${path}`,
          }],
        };
      } catch (error) {
        return failure(error);
      }
    }),
  );

  // -------------------------------------------------------- mt_viewer_chunk

  registerAppTool(
    server,
    'mt_viewer_chunk',
    {
      title: 'Fetch one chunk of a viewer bundle',
      description:
        `Used by the viewer panel only: returns one piece of a viewer file's image data. Do not call it; use mt_summarize for numbers.`,
      inputSchema: z.object({
        bundle_id: z.string().regex(/^[a-f0-9]{64}$/u).describe('The bundle id returned by mt_view or mt_open_movie.'),
        index: z.number().int().min(0).max(100_000).describe('Zero-based chunk index, below the bundle\'s nChunks.'),
      }).strict(),
      outputSchema: mtrackChunkResultSchema,
      annotations: readOnly('Fetch a viewer bundle chunk'),
      _meta: appMeta(['app']),
    },
    async (args): Promise<CallToolResult> => {
      try {
        const { bundle, chunk } = bundles.chunk(args.bundle_id, args.index);
        const structuredContent = mtrackChunkResultSchema.parse({
          schema: MTRACK_CHUNK_SCHEMA,
          bundleId: bundle.id,
          index: chunk.index,
          nChunks: chunk.nChunks,
          totalBytes: bundle.bytes.byteLength,
          sourceBytes: chunk.sourceBytes,
          encoding: 'base64',
          data: chunk.data,
        });
        return {
          structuredContent,
          content: [{
            type: 'text',
            // The payload lives in structuredContent; this stays small on purpose.
            text: `Viewer bundle chunk ${chunk.index + 1} of ${chunk.nChunks} (${chunk.sourceBytes} source bytes).`,
          }],
        };
      } catch (error) {
        return failure(error);
      }
    },
  );

  // --------------------------------------------------------------- resource

  registerAppResource(
    server,
    'mtrack tracking viewer',
    MTRACK_VIEWER_RESOURCE_URI,
    {
      description: 'Interactive microtubule tracking viewer: frame player, track overlays, dynamics plots, and QC tables.',
      mimeType: RESOURCE_MIME_TYPE,
      _meta: {
        // Empty allowlists. The viewer is fully self-contained and must never
        // need the network; if it ever does, that is a bug in the viewer.
        csp,
        prefersBorder: false,
        ui: { prefersBorder: false, csp },
      },
    },
    async () => {
      const { html } = await viewerHtml();
      emit({ event: 'resource.read', bytes: Buffer.byteLength(html, 'utf8') });
      return {
        contents: [{
          uri: MTRACK_VIEWER_RESOURCE_URI,
          mimeType: RESOURCE_MIME_TYPE,
          text: html,
          _meta: { csp, prefersBorder: false, ui: { prefersBorder: false, csp } },
        }],
      };
    },
  );

  // ------------------------------------------- tracks from and to other tools

  /** mtrack.app_tools import_tracks or export: one private request file, one report. */
  async function runInteropAction(
    action: 'import_tracks' | 'export', request: Record<string, unknown>,
    timeoutS: number | undefined, signal: AbortSignal,
  ): Promise<Record<string, unknown>> {
    const interpreter = await resolveInterpreterForRequest(process.env, options.root, signal);
    const temporary = writePrivateJson('mtrack-interop-', 'request.json', request);
    try {
      const outcome = await runPython(interpreter.path, buildPythonModuleArgv('mtrack.app_tools', [action, '--request', temporary.path]), {
        cwd: options.root, env: childEnvironment(options.root), signal,
        timeoutMs: timeoutS === undefined ? MTRACK_LIMITS.maxTrackTimeoutMs
          : Math.min(MTRACK_LIMITS.maxTrackTimeoutMs, timeoutS * 1000),
      });
      if (outcome.exitCode !== 0) {
        throwIfAnswer(outcome);
        // The last line of a Python refusal is the sentence a person can act on.
        const tail = diagnosticTail(outcome.stderr, 1800).trim().split('\n').filter(Boolean).at(-1) ?? '';
        throw new Error(tail.replace(/^(?:[A-Za-z_.]+(?:Error|Exception)|SystemExit): /u, '') || `mtrack ${action} failed.`);
      }
      const report = lastJsonObject(outcome.stdout);
      if (report === null) throw new Error(`mtrack ${action} returned no report.`);
      return report;
    } finally {
      rmSync(temporary.directory, { recursive: true, force: true });
    }
  }

  const fmt = (value: number | null | undefined, digits = 2): string => value === null || value === undefined ? 'unrecorded' : value.toFixed(digits);
  const count = (value: unknown): string => typeof value === 'number' ? value.toLocaleString('en-US') : 'unrecorded';
  const pct = (part: unknown, whole: unknown): string =>
    typeof part === 'number' && typeof whole === 'number' && whole > 0 ? `${Math.round((100 * part) / whole)}%` : 'unrecorded';
  const statusWords = (status: unknown): string => typeof status === 'string' ? status.replaceAll('_', ' ') : 'unrecorded';

  const importInput = z.object({
    movie_path: trackInput.shape.movie_path,
    tracks_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the tracks: TrackMate XML or CSV, a GEFF folder, or a CSV of track_id (track), frame (t), y_px (y), x_px (x), 0-based.'),
    tracker_name: z.string().trim().min(1).max(80)
      .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'tracker_name must be one line of printable text' })
      .describe('The tool that linked the tracks, for example TrackMate or Trackastra; recorded and named in the reply.'),
    tracker_version: z.string().trim().min(1).max(200)
      .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'tracker_version must be one line of printable text' })
      .optional().describe('Version of that tool, recorded verbatim.'),
    tracks_format: z.enum(['auto', 'csv', 'trackmate-xml', 'geff']).optional()
      .describe('Format of tracks_path; auto (default) reads the extension. csv also reads TrackMate\'s spot table, as mt_export trackmate-csv writes it.'),
    mtrack_result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('mtrack\'s own result for the same movie and frames, to compare growth rates and tracks.'),
    compare: z.boolean().optional()
      .describe('True runs mtrack on the same movie and frames and compares; about as long again as the import. Ignored with mtrack_result_path.'),
    pixel_size_um: trackInput.shape.pixel_size_um, frame_interval_s: trackInput.shape.frame_interval_s,
    channel: trackInput.shape.channel, series: seriesInput, z: trackInput.shape.z, axes: trackInput.shape.axes,
    first_frame: trackInput.shape.first_frame, last_frame: trackInput.shape.last_frame,
    timeout_s: trackInput.shape.timeout_s,
  }).strict().superRefine(selectionOrder);

  const importReport = z.object({
    schema: z.literal('mtrack.mcp.import-tracks.v1'),
    result_path: z.string(), viewer_bundle_path: z.string(), html_path: z.string(),
  }).passthrough();

  server.registerTool('mt_import_tracks', {
    title: 'Measure another tool\'s tracks with mtrack',
    description: `Use when the person already tracked the movie with another tool (TrackMate XML, GEFF or a track CSV): measures those tracks by mtrack's rules (growth rate, trust status, how many comets they cover) and returns a review page. compare true, or mtrack_result_path, sets mtrack's own rate beside them. A long import replies "Still running": send the same call again.`,
    inputSchema: importInput,
    outputSchema: orStillRunning(importReport),
    annotations: { title: 'Import tracks', readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
    _meta: appMeta(['model']),
  }, async (args, hostExtra) => longCall('mt_import_tracks', args, hostExtra, [args.movie_path, args.tracks_path, args.mtrack_result_path],
    extra => timedWithProgress('mt_import_tracks', extra, async () => {
      try {
        const movie = describeMovie(args.movie_path);
        if (!isAbsolute(args.tracks_path.trim()) || !existsSync(args.tracks_path.trim())) {
          throw new Error(`tracks_path must be an existing absolute path; received ${JSON.stringify(args.tracks_path)}.`);
        }
        const tracksPath = realpathSync(args.tracks_path.trim());
        if (sameFile(tracksPath, movie.path)) throw new Error('tracks_path names the movie itself; pass the tracks file made from that movie.');
        const own = args.mtrack_result_path === undefined ? undefined
          : readMtrackDocument(args.mtrack_result_path, 'mtrack_result_path', MTRACK_RESULT_SCHEMA);
        const directory = createOutputRunDirectory('track');
        const before = fileStamp(movie.path);
        const { movie_path: _m, tracks_path: _t, mtrack_result_path: _r, timeout_s: timeoutS, compare, ...rest } = args;
        // The result records a lowercase identifier (TrackMate -> trackmate); the reply keeps the given name.
        const recorded = rest.tracker_name.toLowerCase().replace(/[^a-z0-9_.-]+/gu, '-').replace(/^[^a-z]+/u, '').slice(0, 64);
        if (!recorded) throw new Error('tracker_name must contain a letter, for example TrackMate.');
        const report = await runInteropAction('import_tracks', {
          ...rest, tracker_name: recorded, movie_path: movie.path, tracks_path: tracksPath,
          ...(own === undefined ? {} : { mtrack_result_path: own.path }),
          compare: own === undefined && compare === true,
          result_path: join(directory, 'result.json'), viewer_bundle_path: join(directory, 'viewer.json'),
          html_path: join(directory, 'review.html'), own_result_path: join(directory, 'mtrack-result.json'),
        }, timeoutS, extra.signal) as Record<string, any>;
        if (before === null || fileChangedSince(before, movie.path)) throw new Error('The movie changed during the import, so the imported numbers are unreliable.');
        const words = importReplyText(report, args.tracker_name);
        // Every sentence of the long form is in summary.txt in the import's own run folder, listed first.
        const summaryPath = join(directory, 'summary.txt');
        let summaryWritten = false;
        try { writeFileSync(summaryPath, `${words.summary.join('\n')}\n`, { flag: 'wx' }); summaryWritten = true; } catch { summaryWritten = false; }
        const text = [
          // Without its summary file the reply keeps every sentence.
          ...(summaryWritten ? words.reply : words.summary),
          '', 'Files', ...(summaryWritten ? [summaryPath] : []), report.html_path, report.viewer_bundle_path, report.result_path,
        ].join('\n');
        return { structuredContent: report, content: [{ type: 'text', text }] };
      } catch (error) { return failure(error); }
    })));

  /**
   * Answer first, at most 60 words above the files: the rate and its status, mtrack's own beside it,
   * the comet check, one next step (`reply`). `summary` keeps every sentence in full: the caveat,
   * the track match, coverage, crowding and what the page shows.
   */
  function importReplyText(report: Record<string, any>, tracker: string): { reply: string[]; summary: string[] } {
    const name = printableTrustText(tracker);
    const growth = report.growth_rate ?? {};
    const usable = growth.status === 'usable' || growth.status === 'usable_with_caveats';
    const reply: string[] = [];
    const summary: string[] = [];
    // The caveats an import always carries, in what they mean for the number.
    const codes: unknown[] = Array.isArray(growth.caveats) ? growth.caveats : [];
    const detections = codes.includes('detection_quality_unassessed');
    const links = codes.includes('linking_external');
    const caveat = detections && links ? 'the imported tracks carry no detection or linking record for mtrack to check'
      : links ? 'the imported tracks carry no linking record for mtrack to check'
      : detections ? 'the imported points carry no detection record for mtrack to check' : undefined;
    // The same caveat in at most 8 words, as its own sentence after the rate.
    const shortCaveat = growth.status !== 'usable_with_caveats' ? undefined
      : detections && links ? 'Detection and linking unchecked by mtrack'
      : links ? 'Linking unchecked by mtrack' : detections ? 'Detection unchecked by mtrack' : undefined;
    // The growth population is the segments and the tracks they come from, as the trust line counts them
    // (growth_rate.n_tracks counts every imported track).
    const label = `Growth rate from the ${name} tracks`;
    const importEntry = {
      line: printableTrustText(String(growth.line ?? '')),
      status: String(growth.status ?? ''),
      caveats: codes.filter((code): code is string => typeof code === 'string').map(code => ({ code, reason: '' })),
    };
    const rateLine = (clause: string | undefined) => (usable
      ? growthLine(importEntry, { label, ...(clause === undefined ? {} : { caveat: clause }) })
      : growthLine(importEntry, { label })
        // The links are the other tool's, so the narrower distance is set there.
        .replace(/re-run with linking distance /u, `re-track in ${name} with linking distance `));
    // Two sentences: the rate, then the caveat and what it costs ("expected error unknown").
    const unknown = '; expected error unknown.';
    const bare = shortCaveat === undefined ? rateLine(undefined) : rateLine('');
    reply.push(shortCaveat === undefined ? bare
      : bare.endsWith(unknown) ? `${bare.slice(0, -unknown.length)}. ${shortCaveat}: expected error unknown.`
      : `${bare} ${shortCaveat}.`);
    summary.push(rateLine(caveat));
    const opened = seriesSelectionLine(report.series);
    if (opened) {
      reply.push(opened);
      summary.push(opened);
    }
    const comparison = report.comparison;
    if (comparison) {
      const mine = comparison.mtrack ?? {};
      const mineText = mine.median_um_min === null || mine.median_um_min === undefined
        // The reason's first clause; a decimal point ("0.63 µm") does not end it.
        ? `${statusWords(mine.status)}${mine.reason ? ` (${printableTrustText(String(mine.reason)).replace(/(?:\.\s|\.$|[;:]\s).*$/u, '').toLowerCase()})` : ''}`
        : `${shortNumber(mine.median_um_min)} µm/min, ${statusWords(mine.status)}`;
      const diff = comparison.difference;
      const signed = (value: number, digits: number) => `${value >= 0 ? '+' : ''}${value.toFixed(digits)}`;
      const own = `mtrack's own run: ${mineText}${diff ? `; difference ${signed(diff.um_min, 1)} µm/min (${signed(diff.percent, 1)}%)` : ''}.`;
      reply.push(own);
      summary.push(own);
      const shorter = typeof report.n_tracks_supplied === 'number' && typeof comparison.n_imported_tracks === 'number'
        ? report.n_tracks_supplied - comparison.n_imported_tracks : 0;
      summary.push(`Track match: ${comparison.n_imported_tracks_matched} of ${comparison.n_imported_tracks} imported tracks pair with one of mtrack's ${comparison.n_mtrack_tracks} (${comparison.match_rule})${shorter > 0 ? `; ${shorter} shorter than ${report.min_track_length_frames} frames were left out` : ''}.`);
    }
    const comets = report.movie_comets;
    if (comets) {
      const strays = typeof comets.n_points_on_no_comet === 'number' && comets.n_points_on_no_comet > 0;
      const stray = strays
        ? `${comets.n_points_on_no_comet} of ${comets.n_points_checked} tracked points away from the edge lie on no comet`
        : 'every tracked point away from the edge lies on a comet';
      // Points on no comet say the tracks may not fit this movie, so they stay in the reply.
      reply.push(`Coverage${typeof comets.match_radius_px === 'number' ? ` within ${fmt(comets.match_radius_px, 0)} px` : ''}: ${pct(comets.n_comets_covered, comets.n_comets)} of mtrack's comets${strays ? `; ${comets.n_points_on_no_comet} of ${comets.n_points_checked} points miss them` : ''}.`);
      summary.push(`Coverage: the tracks hold ${pct(comets.n_comets_covered, comets.n_comets)} of the comets mtrack finds (${comets.n_comets_covered} of ${comets.n_comets}); ${stray} (within ${fmt(comets.match_radius_px, 0)} px).`);
      // Above the limit Python withholds the rate, and line 1 says why.
      if (typeof comets.fraction_comets_with_neighbour_inside_gate === 'number') {
        summary.push(`Crowding: ${Math.round(100 * comets.fraction_comets_with_neighbour_inside_gate)}% of comets have a neighbour within ${fmt(comets.linking_distance_px, 1)} px (the tracks' longest step); mtrack withholds the rate above 29%.`);
      }
    }
    // The page shows the imported tracks over the movie, not mtrack's beside them.
    const ownPath = report.mtrack_result_path ?? 'mtrack\'s result';
    reply.push(comparison
      ? `Next: run mt_compare on ${ownPath} and ${report.result_path}.`
      : 'Next: call again with compare true to set mtrack\'s rate beside these.');
    summary.push(comparison
      ? `The page shows these tracks only; mt_compare on ${ownPath} and ${report.result_path} sets them beside mtrack's.`
      : 'Next: call again with compare true to set mtrack\'s own rate beside these tracks.');
    return { reply, summary };
  }

  const exportInput = z.object({
    result_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to a finished result.'),
    to: z.enum(['tracks-csv', 'napari', 'trackmate-csv', 'geff', 'ctc', 'imagej'])
      .describe('imagej writes a Fiji folder with overlay TIFF, ROIs and TrackMate XML.'),
    output_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute unused output path. Omit for a new folder.'),
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute source movie path for Fiji TIFF or napari.'),
    no_movie: z.boolean().optional().describe('ImageJ only. Skip movie TIFF.'),
    marks_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('ImageJ only. Absolute viewer marks file path.'),
    kymograph_paths: z.array(z.string().min(1).max(MTRACK_LIMITS.maxPathChars)).optional()
      .describe('ImageJ only. Absolute kymograph record paths for this movie.'),
  }).strict().superRefine((value, context) => {
    for (const key of ['no_movie', 'marks_path', 'kymograph_paths'] as const) {
      if (value.to !== 'imagej' && value[key] !== undefined) {
        context.addIssue({ code: 'custom', path: [key], message: `${key} requires to: "imagej".` });
      }
    }
  });

  /**
   * Whether the file at `path` is the movie whose checksum a result records:
   * the path that was hashed and matched (links resolved, the name trimmed),
   * `differs` when the file's checksum is another, or why it could not be
   * verified. A movie is hashed whole, under the call's deadline: tracking
   * accepts movies above the document-size cap.
   */
  type RecordedMovieCheck = { path: string } | { differs: true } | { unverified: string };
  const checkRecordedMovie = async (
    path: string, sha256: string | null, signal: AbortSignal, deadline: number,
  ): Promise<RecordedMovieCheck> => {
    if (sha256 === null) return { unverified: 'the result records no checksum' };
    let file: { path: string };
    try {
      file = resolveExistingFile(path, 'movie_path');
    } catch {
      return { unverified: 'it could not be read' };
    }
    try {
      return await movieSha256(file.path, { label: 'movie_path', signal, deadline }) === sha256 ? { path: file.path } : { differs: true };
    } catch {
      return { unverified: Date.now() > deadline ? 'the time limit passed while it was hashed' : 'it could not be read' };
    }
  };

  const EXPORT_OPEN: Record<string, string> = {
    'tracks-csv': 'Columns track_id, frame, y_px, x_px in source frames; mt_import_tracks reads it back.',
    // Replaced by napariLine, which names the movie too.
    napari: '',
    'trackmate-csv': 'For TrackMate in Fiji, call mt_export with to "imagej", then open its XML with Plugins > Tracking > Load a TrackMate file.',
    imagej: 'In Fiji, run open_in_fiji.ijm. To edit tracks, use Plugins > Tracking > Load a TrackMate file and select the XML.',
    geff: 'Open with the napari-geff plugin or motile-tracker, or read it with the geff Python package.',
    ctc: 'A Cell Tracking Challenge folder: one mask per frame and res_track.txt; labels.csv maps each label to its track.',
  };

  /**
   * One line of Python that runs as pasted: it opens napari, shows the movie
   * when a reader for its format comes with mtrack's environment, and adds
   * the tracks. JSON.stringify quotes each path as a valid Python string.
   */
  const sourceFileName = (document: Readonly<Record<string, unknown>>): string | null => {
    const source = document['source'];
    const name = source !== null && typeof source === 'object' ? (source as Record<string, unknown>)['filename'] : undefined;
    return typeof name === 'string' && name.length > 0 && name.length <= 255 ? printableTrustText(basename(name)) : null;
  };
  // The movie's axes as mtrack read them (TYX, TZYX, TCYX ...); null when the result does not say.
  const sourceAxes = (document: Readonly<Record<string, unknown>>): string | null => {
    const source = document['source'];
    const axes = source !== null && typeof source === 'object' ? (source as Record<string, unknown>)['effective_axes'] : undefined;
    return typeof axes === 'string' && /^[A-Za-z]{2,6}$/u.test(axes) ? axes.toUpperCase() : null;
  };
  // How mtrack opened the movie, from the result's params.load. `series` is the image of a file that holds several
  // (always recorded for a microscope file); a file of one image has none.
  const recordedLoad = (document: Readonly<Record<string, unknown>>) => {
    const params = document['params'];
    const load = params !== null && typeof params === 'object' ? (params as Record<string, unknown>)['load'] : undefined;
    const record = load !== null && typeof load === 'object' ? load as Record<string, unknown> : {};
    const series = record['series'] !== null && typeof record['series'] === 'object' ? (record['series'] as Record<string, unknown>)['index'] : undefined;
    const z = record['z_reduction'];
    const axes = record['axes_override'];
    return {
      series: Number.isInteger(series) && (series as number) >= 0 ? series as number : undefined,
      channel: Number.isInteger(record['channel']) && (record['channel'] as number) >= 0 ? record['channel'] as number : 0,
      z: z === 'max' || z === 'mean' || z === 'middle' || (Number.isInteger(z) && (z as number) >= 0) ? z as string | number : undefined,
      axes: typeof axes === 'string' && /^[A-Za-z]{2,6}$/u.test(axes) ? axes.toUpperCase() : undefined,
    };
  };
  // A result keeps the movie's file name but not its path, so the line names the file to open beside the tracks.
  // The tracks are in time, y, x pixels of the image mtrack read. Only a plain time, y, x file opens raw on those
  // pixels; any other movie is left out of the line, so the tracks never sit on the wrong pixels. A file that holds
  // several images is opened as mtrack opened it, with load_movie and the recorded image, channel and z, which gives
  // those time, y, x pixels whatever the file's axes; no other reader would pick the same image.
  const napariLine = (tracksPath: string, moviePath: string | null, movieName: string | null, axes: string | null,
    load: ReturnType<typeof recordedLoad>, unmatched?: string): string => {
    const plain = axes === 'TYX';
    const extension = moviePath === null ? '' : extname(moviePath.replace(/\.ome(?=\.tiff?$)/iu, '')).toLowerCase();
    const loadArguments = load.series === undefined ? '' : [
      JSON.stringify(moviePath), `series=${load.series}`, `channel=${load.channel}`,
      ...(load.z === undefined ? [] : [`z=${JSON.stringify(load.z)}`]),
      ...(load.axes === undefined ? [] : [`axes=${JSON.stringify(load.axes)}`]),
    ].join(', ');
    const reader = moviePath === null ? null
      : load.series !== undefined ? `mtrack.io.load_movie(${loadArguments}).frames`
        : !plain ? null
          : ['.tif', '.tiff', '.stk'].includes(extension) ? `tifffile.imread(${JSON.stringify(moviePath)})`
            : extension === '.npy' ? `numpy.load(${JSON.stringify(moviePath)})` : null;
    const code = [
      `import napari, numpy${reader?.startsWith('tifffile') ? ', tifffile' : reader?.startsWith('mtrack') ? ', mtrack.io' : ''}`,
      'viewer = napari.Viewer()',
      ...(reader === null ? [] : [`viewer.add_image(${reader}, name="movie")`]),
      `viewer.add_tracks(numpy.loadtxt(${JSON.stringify(tracksPath)}, delimiter=",", skiprows=1), name="tracks")`,
      'napari.run()',
    ].join('; ');
    const name = moviePath === null ? movieName : basename(moviePath);
    if (load.series !== undefined) {
      const image = `image ${load.series}${name ? ` of ${name}` : ''}`;
      return reader === null
        ? `In Python with napari installed, paste: ${code}${name ? `\n${unmatched ?? `Movie not found: ${name} is not beside the result or at a path this connector tracked from. Pass movie_path to open ${image} with the tracks.`}` : ''}`
        : `In Python with napari and mtrack installed, paste this; it opens ${image}, the image mtrack tracked: ${code}`;
    }
    const note = reader !== null || !name ? ''
      : plain ? `\nOpen ${name} in the same viewer; the tracks are in its pixels.`
        : axes === null ? `\nMovie left out: open ${name} as mtrack read it in the same viewer.`
          : `\nMovie left out: its raw ${axes} stack would put the tracks on the wrong pixels.`;
    return `In Python with napari installed, paste: ${code}${note}${unmatched === undefined ? '' : `\n${unmatched}`}`;
  };

  server.registerTool('mt_export', {
    title: 'Export tracks for another tool',
    description: `Use to export observed tracks to Fiji or TrackMate ("imagej"), napari, GEFF, Cell Tracking Challenge or CSV.`,
    inputSchema: exportInput,
    outputSchema: orStillRunning(z.object({ schema: z.literal('mtrack.mcp.export.v1'), path: z.string() }).passthrough()),
    annotations: { title: 'Export tracks', readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
    _meta: appMeta(['model']),
  }, async (args, hostExtra) => longCall('mt_export', args, hostExtra,
    [args.result_path, args.movie_path, args.marks_path, ...(args.kymograph_paths ?? [])],
    extra => timedWithProgress('mt_export', extra, async () => {
      // The export's one limit: Python's run and the movie's checksum draw on it together.
      const deadline = Date.now() + MTRACK_LIMITS.maxTrackTimeoutMs;
      try {
        const result = readMtrackDocument(args.result_path, 'result_path', MTRACK_RESULT_SCHEMA);
        const directory = args.to === 'ctc' || args.to === 'imagej';
        const suffix = directory ? '' : args.to === 'geff' ? '.geff' : '.csv';
        let outputPath: string;
        if (args.output_path === undefined) {
          outputPath = join(createOutputRunDirectory('track'), directory ? args.to : `tracks-${args.to}${suffix}`);
        } else {
          outputPath = args.output_path.trim();
          if (!isAbsolute(outputPath)) throw new Error(`output_path must be absolute; received ${JSON.stringify(args.output_path)}.`);
          if (lstatSync(outputPath, { throwIfNoEntry: false }) !== undefined) {
            throw new Error(`output_path already exists: ${outputPath}. Choose a new name; exports never replace a file.`);
          }
          checkOutputDirectory(outputPath, 'output_path');
          if (!directory && extname(outputPath).toLowerCase() !== suffix) {
            throw new Error(`output_path for ${args.to} must end in ${suffix}.`);
          }
        }
        const request: Record<string, unknown> = { result_path: result.path, to: args.to, output_path: outputPath };
        if (args.to === 'imagej') {
          const origin = documentProvenance(result);
          const cachedPath = origin.movieSha256 === null ? undefined : sourceMoviePaths.get(origin.movieSha256);
          const known = [origin.moviePath, cachedPath].find(
            (path): path is string => typeof path === 'string' && existsSync(path),
          );
          const moviePath = args.movie_path === undefined
            ? args.no_movie ? undefined : known
            : describeMovie(args.movie_path).path;
          if (moviePath !== undefined) request.movie_path = moviePath;
          request.no_movie = args.no_movie ?? false;
          if (args.marks_path !== undefined) request.marks_path = resolveExistingFile(args.marks_path, 'marks_path').path;
          request.kymograph_paths = (args.kymograph_paths ?? []).map(
            path => resolveExistingFile(path, 'kymograph_paths').path,
          );
        }
        const report = await runInteropAction('export', request, undefined, extra.signal) as Record<string, any>;
        let open = EXPORT_OPEN[args.to]!.replace('PATH', JSON.stringify(report.path));
        if (args.to === 'napari') {
          // Only a path whose checksum matches the result's is written into the code. Python's
          // report names a movie it found and checked; the connector checks every other path.
          const { moviePath: recordedPath, movieSha256 } = documentProvenance(result);
          const name = sourceFileName(result.result) ?? 'the movie that was tracked';
          let moviePath: string | null = null;
          let unmatched: string | undefined;
          if (args.movie_path !== undefined) {
            const checked = await checkRecordedMovie(args.movie_path, movieSha256, extra.signal, deadline);
            if ('path' in checked) moviePath = checked.path;
            else if ('differs' in checked) unmatched = `movie_path was left out: its checksum differs from that of ${name}, the movie this result was tracked from.`;
            else unmatched = `movie_path was left out: it could not be verified as ${name}, the movie this result was tracked from (${checked.unverified}).`;
          } else {
            moviePath = typeof report.movie_path === 'string' ? report.movie_path : null;
            for (const candidate of [recordedPath, movieSha256 === null ? undefined : sourceMoviePaths.get(movieSha256)]) {
              if (moviePath !== null) break;
              if (typeof candidate !== 'string') continue;
              const checked = await checkRecordedMovie(candidate, movieSha256, extra.signal, deadline);
              if ('path' in checked) moviePath = checked.path;
            }
          }
          open = napariLine(report.path as string, moviePath, sourceFileName(result.result), sourceAxes(result.result), recordedLoad(result.result), unmatched);
        }
        const selection = report.selection ?? {};
        const chosen = [
          ...(selection.channel ? [`channel ${selection.channel}`] : []),
          ...(selection.z !== null && selection.z !== undefined && selection.z !== 'max' ? [`z ${selection.z}`] : []),
          ...(selection.axes ? [`axes ${selection.axes}`] : []),
        ];
        const rotate = args.to === 'imagej' ? (report.files as string[]).find(path => basename(path) === 'Rotate the stack in 3D.ijm') : undefined;
        const text = [
          `Wrote ${count(report.n_tracks)} tracks (${count(report.n_points)} observed points) as ${args.to}${report.n_files > 1 ? `, ${count(report.n_files)} files in one folder` : ''}.`,
          open,
          ...(rotate === undefined ? [] : ['The folder includes the full Z stack and a 3D rotation macro.']),
          ...(chosen.length && args.to !== 'imagej' ? [`Positions are in the image as mtrack read it (${chosen.join(', ')}); apply the same to the raw movie first.`] : []),
          '', 'Files', ...(args.to === 'imagej' ? [join(report.path, 'open_in_fiji.ijm')] : []),
          ...(rotate === undefined ? [] : [rotate]), report.path,
        ].join('\n');
        return { structuredContent: report, content: [{ type: 'text', text }] };
      } catch (error) { return failure(error); }
    })));

  // mt_track_planes: every z plane of a stack in one call (planes.ts).
  registerTrackPlanes(server, {
    root: options.root, longCall, timedWithProgress, failure,
    runDirectory: () => createOutputRunDirectory('track'), moviePath: raw => describeMovie(raw).path,
  });
  // ------------------------------------------------------------ mt_compare

  /**
   * Two results of one movie side by side, through `python -m mtrack compare`
   * (the command's contract): the lines it prints lead the reply, the
   * picture follows as an image the assistant can look at, and
   * structuredContent is compare.json as the command wrote it.
   */
  const compareInput = z.object({
    result_a: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the reference result file, usually mtrack\'s own run on the movie.'),
    result_b: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
      .describe('Absolute path to the other result file of the same movie: another detector\'s spots tracked by mt_track, or imported tracks.'),
    truth_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to the groundtruth.json mt_synth wrote beside the movie; adds precision, recall, F1 and growth-rate error per side.'),
    match_px: z.number().positive().max(20).optional()
      .describe('Two spots in one frame match when at most this many pixels apart. Default 3.'),
    movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute path to the movie, for the picture\'s background. Always pass it: results record the movie\'s name, not its folder.'),
    output_dir: z.string().min(1).max(MTRACK_LIMITS.maxPathChars).optional()
      .describe('Absolute folder for the picture and tables. Omit for a private managed folder.'),
    label_a: z.string().trim().min(1).max(40).refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'label_a must be one line of printable text' }).optional()
      .describe('Name shown for the reference side. Default: the recorded detector or tracker. Two runs of mtrack\'s own detectors both read mtrack: name each.'),
    label_b: z.string().trim().min(1).max(40).refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'label_b must be one line of printable text' }).optional()
      .describe('Name shown for the other side. Default: the detector or tracker the result records.'),
  }).strict();

  /** What `mtrack compare` writes in its folder (compare.py), the record first. */
  const COMPARE_LEAVES: readonly (readonly [string, '.json' | '.png' | '.csv' | '.txt', OutputArtifact])[] = [
    ['compare.json', '.json', { schema: 'mtrack.compare.v1', description: 'an earlier comparison' }],
    ['compare.png', '.png', { format: 'png', description: 'a picture' }],
    ['compare_frames.csv', '.csv', { headerPrefix: 'frame,a_spots,b_spots', description: 'an earlier comparison\'s table' }],
    ['compare_tracks.csv', '.csv', { headerPrefix: 'side,name,track_id', description: 'an earlier comparison\'s table' }],
    ['compare_columns.txt', '.txt', { format: 'columns-text', description: 'an earlier comparison\'s column guide' }],
  ];

  const compareReport = z.object({
    schema: z.literal('mtrack.compare.v1'),
    answer: z.string(),
    lines: z.array(z.string()),
    files: z.object({ json: z.string(), picture: z.string() }).passthrough(),
  }).passthrough();

  server.registerTool('mt_compare', {
    title: 'Compare two results of one movie',
    description: 'Use when the person asks whether another detector or another tool\'s tracks agree with mtrack\'s, or which detector is better. Compares two results of one movie: spots both found or only one found, tracks on the same comet, both growth rates; with mt_synth\'s truth file, each side\'s precision, recall and F1. Returns a picture.',
    inputSchema: compareInput,
    outputSchema: orStillRunning(compareReport),
    annotations: { title: 'Compare two results', readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    _meta: appMeta(['model']),
  }, async (args, hostExtra) => longCall('mt_compare', args, hostExtra, [args.result_a, args.result_b, args.truth_path, args.movie_path],
    extra => timedWithProgress('mt_compare', extra, async () => {
      try {
        const resultA = resolveExistingFile(args.result_a, 'result_a').path;
        const resultB = resolveExistingFile(args.result_b, 'result_b').path;
        const truth = args.truth_path === undefined ? undefined : resolveExistingFile(args.truth_path, 'truth_path').path;
        const movie = args.movie_path === undefined ? undefined : resolveExistingFile(args.movie_path, 'movie_path').path;
        let directory: string;
        if (args.output_dir === undefined) {
          directory = createOutputRunDirectory('compare');
        } else {
          directory = args.output_dir.trim();
          if (!isAbsolute(directory)) throw new Error(`output_dir must be an absolute path; received ${JSON.stringify(args.output_dir)}.`);
          checkOutputDirectory(directory, 'output_dir');
          try { mkdirSync(directory, { recursive: true, mode: 0o700 }); } catch {
            throw new Error(`output_dir cannot be created: ${directory}.`);
          }
        }
        // Each file the command writes passes the checks a result file passes, and
        // stays held until this reply is built: a second comparison into the same
        // folder is refused instead of swapping numbers with this one. An earlier
        // comparison's own files are replaced; any other file is left alone.
        const leaves = COMPARE_LEAVES.map(([name, extension, artifact]) => assertWritablePath(
          join(directory, name), `${name} in output_dir`, true, extension, artifact,
        ));
        const jsonPath = leaves[0]!;
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const outcome = await runPython(interpreter.path, buildPythonModuleArgv('mtrack', [
          'compare', resultA, resultB,
          ...(truth === undefined ? [] : [`--truth=${truth}`]),
          ...(args.match_px === undefined ? [] : [`--match-px=${args.match_px}`]),
          ...(movie === undefined ? [] : [`--movie=${movie}`]),
          `--out-dir=${directory}`,
          ...(args.label_a === undefined ? [] : [`--label-a=${args.label_a}`]),
          ...(args.label_b === undefined ? [] : [`--label-b=${args.label_b}`]),
        ]), { cwd: options.root, env: childEnvironment(options.root), signal: extra.signal, timeoutMs: MTRACK_LIMITS.maxTrackTimeoutMs });
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          // Exit 2 is a refusal: one line on stderr, "error: ..."; exit 1 is a bug.
          const refusal = outcome.exitCode !== 2 ? undefined
            : outcome.stderr.split('\n').map(line => line.trim()).filter(line => line.startsWith('error: ')).at(-1);
          if (refusal !== undefined) throw new Error(refusal.slice('error: '.length));
          throw new Error(`mtrack compare failed, which is a bug to report: ${errorLine(outcome.stderr)}`);
        }
        const report = compareReport.parse(JSON.parse(readFileSync(jsonPath, 'utf8')));
        const picture = report.files.picture;
        // The command's own file line ("Files: ..." since 09:50, "Wrote ..." before) gives way to the Files list.
        // The spot counts restate line 1's shares; they stay in compare.json ("lines" and the counts).
        const lines = report.lines.filter(line => !/^(?:Wrote|Files:|Spots within [\d.]+ px:) /u.test(line)).map(toolArguments);
        const content: CallToolResult['content'] = [{ type: 'text', text: boundedLines([...lines, '', 'Files', picture, jsonPath], 6000, 'Further lines omitted; every line is in compare.json.') }];
        // The picture is for the assistant to look at; over the picture rule's size it stays a path, named in the text.
        const attached = attachedPicture(picture);
        if (attached !== null) content.push(attached);
        return { structuredContent: report, content };
      } catch (error) { return failure(error); }
    })));

  // ------------------------------------------------------------ mt_marks

  const marksPathInput = z.string().min(1).max(MTRACK_LIMITS.maxPathChars);
  const markResultId = z.string().regex(/^sha256:[0-9a-f]{64}$/u);
  // Resolve links before checking an automatically discovered path. Null
  // means it left the document's folder and the configured roots.
  function automaticMovie(file: string | undefined, candidate: unknown): string | null | undefined {
    if (typeof candidate !== 'string' || !isAbsolute(candidate)) return;
    try {
      const path = realpathSync(candidate);
      const roots = file === undefined ? outputRoots ?? [] : [realpathSync(dirname(file)), ...(outputRoots ?? [])];
      const allowed = roots.some(root => {
        const child = relative(root, path);
        return child !== '' && child !== '..' && !child.startsWith(`..${sep}`) && !isAbsolute(child);
      });
      if (!allowed) return null;
      if (statSync(path).isFile()) return path;
    } catch { /* No usable file. The caller can supply the movie path. */ }
  }

  function siblingMovie(file: string | undefined, name: unknown): string | null | undefined {
    if (file === undefined || typeof name !== 'string' || basename(name) !== name || name.includes('\\')) return;
    return automaticMovie(file, join(dirname(file), name));
  }

  // These commands have a single refusal message. A line break printed inside
  // it belongs to data (for example a filename), not to the reply structure.
  function markRefusal(outcome: { exitCode: number | null; stderr: string }): string | null {
    if (outcome.exitCode !== 2) return null;
    const start = /^error: /mu.exec(outcome.stderr);
    return start === null ? null : outcome.stderr.slice(start.index + start[0].length).replace(/\r?\n$/u, '');
  }

  function markFailure(error: unknown): CallToolResult {
    if (!(error instanceof Error)) return failure(error);
    const message = escapeReplyControls(error.message);
    return failure(error instanceof PythonAnswer ? new PythonAnswer(message) : new Error(message));
  }

  // A one-frame read gives the source dimensions and count for a mark with no
  // result (or a result that predates source frame counts).
  const markMovieProbe = [
    'import json, sys',
    'from mtrack.io import load_movie',
    'movie = load_movie(sys.argv[1], **json.loads(sys.argv[2]), frame_range=(0, 1), compute_hash=False)',
    'height, width = movie.shape_yx',
    'probe = dict(height=height, width=width, frames=movie.meta._source_n_frames)',
    'probe["stack_channels"] = getattr(movie.meta, "_source_n_channels", 1)',
    'probe["stack_planes"] = getattr(movie.meta, "_source_n_z_planes", 1)',
    'resample = getattr(movie.meta, "_pixel_resample", None)',
    'if resample:',
    '    probe["source_shape_yx"] = resample["source_shape_yx"]',
    'elif movie.calib.pixel_size_source in ("user", "metadata"):',
    '    probe["pixel_size_um"] = movie.calib.pixel_size_um',
    'if movie.calib.frame_interval_source in ("user", "metadata"):',
    '    probe["frame_interval_s"] = movie.calib.frame_interval_s',
    'probe["has_frame_times"] = hasattr(movie.meta, "_source_frame_times_s")',
    'print(json.dumps(probe))',
  ].join('\n');
  const markSourceShape = z.tuple([markMovieBounds.shape.height, markMovieBounds.shape.width]);
  const markMovieProbeResult = markMovieBounds.extend({
    source_shape_yx: markSourceShape.optional(),
    pixel_size_um: z.number().positive().optional(),
    frame_interval_s: z.number().positive().optional(),
    stack_channels: z.number().int().positive(),
    stack_planes: z.number().int().positive(),
    has_frame_times: z.boolean(),
  });
  const markFrameTimes = z.array(z.number().nullable());

  // Return the kind of overflow before the child stream truncates the document.
  // The normal reply has the same fields as mtrack.marks --roi-file.
  const markFijiImport = [
    'import json, sys',
    'from mtrack.io import load_movie',
    'from mtrack.marks import FijiOutlineTooDetailed, import_rois',
    'inputs, source_path, selection = json.load(sys.stdin)',
    // Keep the potentially long source clock in the process that uses it.
    'if source_path is not None and not inputs["rectangular_pixels"] and inputs.get("frame_times_s") is None:',
    '    try:',
    '        movie = load_movie(source_path, **selection, frame_range=(0, 1), compute_hash=False)',
    '    except (ValueError, OSError):',
    '        pass', // A saved result can still supply an interval if its source cannot be reopened.
    '    else:',
    '        inputs["rectangular_pixels"] = bool(getattr(movie.meta, "_pixel_resample", None))',
    '        inputs["frame_times_s"] = getattr(movie.meta, "_source_frame_times_s", None)',
    'try:',
    '    reply = import_rois(sys.argv[1], **inputs)',
    '    payload = json.dumps(reply, ensure_ascii=True, allow_nan=False, separators=(",", ":"))',
    '    if len(payload) + 1 > int(sys.argv[2]):',
    '        marks = reply["document"]["marks"]',
    '        overflow = "many"',
    '        if len(marks) == 1:',
    '            overflow = "area" if marks[0]["kind"] == "area" else "single"',
    '        payload = json.dumps({"oversized": overflow})',
    '    print(payload)',
    'except FijiOutlineTooDetailed:',
    '    print(json.dumps({"oversized": "area"}))',
    'except (ValueError, OSError) as exc:',
    '    print(f"error: {exc}", file=sys.stderr)',
    '    sys.exit(2)',
  ].join('\n');
  const markFijiImportResult = importedMarks.extend({
    skipped_overlays: z.number().int().nonnegative(),
    line_widths_px: z.record(z.string(), z.number().finite().positive()),
  });
  const markFijiReply = markFijiImportResult.or(z.object({ oversized: z.enum(['area', 'single', 'many']) }).strict());
  const fijiNamesByMovie = new Map<string, Set<string>>();

  // The orientation and centre test are the ones used by events.polygon_mask.
  // Test the clipped bounding box in tiles so even a large image needs little
  // memory, and stop as soon as one image pixel belongs to the area.
  const markAreaProbe = [
    'import json, math, sys',
    'import numpy as np',
    'from matplotlib.path import Path',
    'height, width, outlines = json.load(sys.stdin)',
    'def has_pixel(outline):',
    '    xy = np.asarray(outline, dtype=float)[:, ::-1]',
    '    x, y = xy.T',
    '    left, right = max(0, math.ceil(x.min())), min(width - 1, math.floor(x.max()))',
    '    top, bottom = max(0, math.ceil(y.min())), min(height - 1, math.floor(y.max()))',
    '    if right < left or bottom < top: return False',
    '    reversed_order = np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y) < 0',
    '    path = Path(xy[::-1] if reversed_order else xy)',
    '    for row in range(top, bottom + 1, 128):',
    '        for col in range(left, right + 1, 128):',
    '            yy, xx = np.mgrid[row:min(row + 128, bottom + 1), col:min(col + 128, right + 1)]',
    '            if path.contains_points(np.column_stack([xx.ravel(), yy.ravel()])).any(): return True',
    '    return False',
    'print(json.dumps([has_pixel(outline) for outline in outlines]))',
  ].join('\n');

  server.registerTool('mt_marks', {
    title: 'Read viewer marks',
    description: 'Use for viewer marks or Fiji selections. Returns inspection calls.',
    inputSchema: z.object({
      text: z.string().max(MTRACK_LIMITS.maxChildStreamBytes).optional(),
      path: marksPathInput.optional().describe('Absolute marks file path.'),
      roi_file: imagejRoiInput.describe('Absolute Fiji .roi or RoiSet.zip. Give result_path or movie_path.'),
      result_path: marksPathInput.optional(),
      movie_path: marksPathInput.optional(),
    }).strict().refine(args => [args.text, args.path, args.roi_file].filter(value => value !== undefined).length === 1, {
      message: 'Give exactly one of text, path or roi_file.',
    }).refine(args => args.roi_file === undefined || args.result_path !== undefined || args.movie_path !== undefined, {
      message: 'With roi_file, give result_path or movie_path.',
    }),
    outputSchema: orStillRunning(marksReply),
    annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false },
    _meta: appMeta(['model']),
  }, async (args, hostExtra): Promise<CallToolResult> => longCall('mt_marks', args, hostExtra,
    [args.path, args.roi_file, args.result_path, args.movie_path], extra => timedWithProgress('mt_marks', extra, async () => {
      try {
        // Node's UTF-8 encoder would otherwise replace an unpaired surrogate
        // before Python got a chance to refuse the same paste as the page.
        if (args.text !== undefined && /\p{Cs}/u.test(args.text)) {
          throw new Error('Marks paste contains invalid Unicode. Copy the mark again from the viewer and paste it unchanged.');
        }
        const timeoutMs = MTRACK_LIMITS.maxTrackTimeoutMs;
        const deadline = callDeadline(timeoutMs);
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const file = args.path === undefined ? undefined : resolveExistingFile(args.path, 'The marks file path').path;
        const roiFile = args.roi_file === undefined ? undefined : resolveExistingFile(args.roi_file, 'The Fiji selection path').path;
        const runMarks = async <T,>(argv: string[], schema: z.ZodType<T>, stdin: string | undefined): Promise<T> => {
          const outcome = await runPython(interpreter.path, argv, {
            cwd: options.root, env: childEnvironment(options.root),
            timeoutMs: Math.max(1, deadline.remainingMs()), signal: extra.signal,
            ...(stdin === undefined ? {} : { stdin }),
          });
          if (outcome.exitCode !== 0) {
            throw new Error(markRefusal(outcome) ?? 'mtrack could not read the marks.');
          }
          if (outcome.stdoutBytes > MTRACK_LIMITS.maxChildStreamBytes) {
            throw new Error('The marks are too large for one reply. Send fewer marks at a time.');
          }
          return parsePythonJson(outcome.stdout, schema, 'The marks parser');
        };
        let document: z.infer<typeof marksDocument> = roiFile === undefined
          ? await runMarks(buildPythonModuleArgv('mtrack.marks', file === undefined ? ['--text'] : [`--path=${file}`]), marksDocument, args.text)
          : { schema: 'mtrack.marks.v1', movie: { name: basename(args.movie_path?.trim() ?? '') }, marks: [] };
        const matchesName = (name: string): boolean => name === document.movie.name
          || (args.text !== undefined && clipboardMovieName(name) === document.movie.name);
        const digest = document.result_id?.replace(/^sha256:/u, '');
        const remembered = digest === undefined ? [] : [...marksResults].filter(
          ([id]) => id.slice('sha256:'.length).startsWith(digest),
        );
        const originalResult = remembered.length === 1 ? remembered[0]?.[1] : undefined;
        const suppliedResult = args.result_path ?? (originalResult !== undefined && existsSync(originalResult.path) ? originalResult.path : undefined);
        let resultPath: string | undefined;
        let resultId: string | undefined;
        let otherRun = false;
        let sameMovieVerified = false;
        let kymographCanUseResult = false;
        let moviePath: string | undefined;
        let selection: ReturnType<typeof recordedLoad> | undefined;
        let markerMode: z.infer<typeof trackInput.shape.marker_mode>;
        let bounds: Partial<z.infer<typeof markMovieBounds>> = {};
        const calibration: { pixel_size_um?: number; frame_interval_s?: number } = {};
        let rectangularPixels = false;
        let driftCorrected = false;
        let stackChannels: number | undefined;
        let stackPlanes: number | undefined;
        let sourceZIndex: number | undefined;
        let frameTimes: z.infer<typeof markFrameTimes> | undefined;
        let roiMovieCalibration: Pick<z.infer<typeof markMovieProbeResult>, 'pixel_size_um' | 'frame_interval_s'> = {};
        let expectedHash = document.movie.sha256 ?? null;
        let resultMovieHash: string | null = null;
        let resultMovieName: string | undefined;
        let exactCaptionSourceName: string | undefined;
        let recordedMovie: string | null = null;
        let movieNameBesideResult = document.movie.name;
        const differentMovie = 'The marks and tracking result identify different movies. Give the result for the original movie or copy the marks from the viewer for this movie.';
        if (suppliedResult !== undefined) {
          const result = resolveExistingFile(suppliedResult, 'The tracking result path');
          const parsed = readMtrackDocument(result.path, 'The tracking result', MTRACK_RESULT_SCHEMA);
          const origin = documentProvenance(parsed);
          const source = objectValue(parsed.result.source);
          const filename = source?.filename;
          resultMovieHash = origin.movieSha256;
          if (typeof filename === 'string') resultMovieName = filename;
          if (roiFile !== undefined && typeof filename === 'string' && filename) document.movie.name = filename;
          const filenameMatches = typeof filename === 'string' && matchesName(filename);
          resultId = parsed.computedResultId;
          const exactCaption = digest?.length === 64 && resultId === `sha256:${digest}`
            && viewerMarksMovieName(resultMovieName) === document.movie.name;
          const unnamedChecksum = resultMovieName === undefined && expectedHash !== null && expectedHash === origin.movieSha256;
          if (roiFile === undefined && ((expectedHash !== null && origin.movieSha256 !== null && expectedHash !== origin.movieSha256)
              || !(filenameMatches || exactCaption || unnamedChecksum))) {
            throw new Error(differentMovie);
          }
          resultPath = result.path;
          otherRun = digest !== undefined && !resultId.slice('sha256:'.length).startsWith(digest);
          if (otherRun) {
            const originalHash = originalResult?.movieHash ?? document.movie.sha256;
            if (originalHash !== undefined && origin.movieSha256 !== null) {
              if (originalHash !== origin.movieSha256) {
                throw new Error(`The marks were drawn on ${replyPath(document.movie.name)} from the earlier tracking run, a different movie from the one in the supplied result. Give the tracking result for the original movie.`);
              }
              sameMovieVerified = true;
            }
            // The document records the mark's origin. The routes use the current result.
            document = { ...document, marks: document.marks.map(({ track_ids: _tracks, ...mark }) => mark) };
          }
          recordedMovie = typeof source?.path === 'string' ? source.path : null;
          if (typeof filename === 'string' && (filenameMatches || exactCaption) && basename(filename) === filename) {
            movieNameBesideResult = filename;
            if (exactCaption && filename !== document.movie.name) exactCaptionSourceName = filename;
          }
          expectedHash ??= origin.movieSha256;
          selection = recordedLoad(parsed.result);
          const params = objectValue(parsed.result.params);
          const load = objectValue(params?.load);
          rectangularPixels = Boolean(load?.pixel_resample);
          driftCorrected = objectValue(objectValue(params?.preprocess)?.drift)?.applied === true;
          markerMode = trackInput.shape.marker_mode.safeParse(objectValue(params?.measurement_contract)?.marker_mode).data;
          sourceZIndex = z.number().int().nonnegative().safeParse(load?.source_z_index).data;
          if (roiFile !== undefined || document.marks.some(mark => mark.z_index !== undefined)) {
            frameTimes = markFrameTimes.safeParse(load?.source_frame_times_s).data;
            const axes = typeof source?.effective_axes === 'string' ? source.effective_axes : undefined;
            stackChannels = markMovieProbeResult.shape.stack_channels.safeParse(load?.source_n_channels).data
              ?? (axes !== undefined && !axes.includes('C') ? 1 : undefined);
            stackPlanes = markMovieProbeResult.shape.stack_planes.safeParse(load?.source_n_z_planes).data
              ?? (axes !== undefined && !axes.includes('Z') ? 1 : undefined);
          }
          const unsliced = load?.frame_range == null && load?.source_frame_indices == null;
          const frames = markMovieBounds.shape.frames.safeParse(load?.source_n_frames
            ?? (roiFile !== undefined && unsliced ? source?.n_frames : undefined));
          if (frames.success) bounds.frames = frames.data;
          if (source !== null) {
            const { channel, z_reduction: z, axes_override: axes } = source;
            if (typeof channel === 'number') selection.channel = channel;
            if (typeof z === 'string' || typeof z === 'number') selection.z = z;
            if (typeof axes === 'string') selection.axes = axes;
            // Line mode may sample without a result if an older result lacks
            // the provenance required to attach its tracks to the kymograph.
            kymographCanUseResult = (origin.movieSha256 !== null || origin.moviePath !== null)
              && z === (selection.z ?? 'max') && axes === (selection.axes ?? null);
            const height = markMovieBounds.shape.height.safeParse(source.height_px);
            const width = markMovieBounds.shape.width.safeParse(source.width_px);
            if (height.success) bounds.height = height.data;
            if (width.success) bounds.width = width.data;
            const pixelSource = source.pixel_size_calibration_source ?? source.calibration_source;
            const intervalSource = source.frame_interval_calibration_source ?? source.calibration_source;
            if ((pixelSource === 'metadata' || pixelSource === 'user') && typeof source.pixel_size_um === 'number') {
              calibration.pixel_size_um = source.pixel_size_um;
            }
            if ((intervalSource === 'metadata' || intervalSource === 'user') && typeof source.frame_interval_s === 'number') {
              const range = load?.frame_range;
              const indices = load?.source_frame_indices;
              const step = Array.isArray(range) && range.length > 2 ? range[2]
                : Array.isArray(indices) && indices.length > 1 ? Number(indices[1]) - Number(indices[0]) : undefined;
              calibration.frame_interval_s = source.frame_interval_s / (typeof step === 'number' && step > 1 ? step : 1);
            }
          }
        }
        const recordedCandidate = automaticMovie(resultPath, recordedMovie);
        // A movie tracked in this connector can lie in any folder; the loop
        // below checks its checksum. A path the file declares stays confined.
        const candidates = args.movie_path === undefined ? [
          recordedCandidate,
          expectedHash === null ? undefined : sourceMoviePaths.get(expectedHash),
          siblingMovie(resultPath, movieNameBesideResult), siblingMovie(file, document.movie.name),
        ] : [args.movie_path.trim()];
        for (const candidate of new Set(candidates)) {
          if (candidate == null || !isAbsolute(candidate)) continue;
          if (expectedHash !== null) {
            const checked = await checkRecordedMovie(candidate, expectedHash, extra.signal, deadline.at);
            if ('path' in checked) { moviePath = checked.path; break; }
          } else if (existsSync(candidate) && (exactCaptionSourceName === undefined
            ? matchesName(basename(candidate)) : basename(candidate) === exactCaptionSourceName)) {
            moviePath = resolveExistingFile(candidate, 'The source movie path').path;
            break;
          }
        }
        if (args.movie_path !== undefined && moviePath === undefined) {
          throw new Error('The source movie could not be matched to the marks. Give the original movie as an absolute path.');
        }
        if (moviePath !== undefined && resultMovieHash !== null) {
          sourceMoviePaths.set(resultMovieHash, moviePath);
        }
        if (roiFile !== undefined && !document.movie.name && moviePath !== undefined) {
          document.movie.name = basename(moviePath);
        }
        let needsSelection = false;
        let probeSourceClock = true;
        const checkSize = resultPath !== undefined && expectedHash === null;
        if (moviePath !== undefined && (checkSize || (!markMovieBounds.safeParse(bounds).success
            && (roiFile !== undefined || document.marks.some(mark => mark.kind !== 'area' || mark.frame !== null)))
            || (roiFile !== undefined && (stackChannels === undefined || stackPlanes === undefined)))) {
          const probe = await runPython(interpreter.path,
            buildPythonCodeArgv(markMovieProbe, [moviePath, JSON.stringify(selection ?? {})]), {
              cwd: options.root, env: childEnvironment(options.root),
              timeoutMs: Math.max(1, deadline.remainingMs()), signal: extra.signal,
            });
          if (probe.exitCode === 0) {
            const { source_shape_yx, pixel_size_um, frame_interval_s, stack_channels, stack_planes, has_frame_times, ...probedBounds } =
              parsePythonJson(probe.stdout, markMovieProbeResult, 'The source image');
            if (Object.entries(bounds).some(([key, value]) => probedBounds[key as keyof typeof probedBounds] !== value)) {
              throw new Error(differentMovie);
            }
            bounds = probedBounds;
            rectangularPixels ||= source_shape_yx !== undefined;
            stackChannels ??= stack_channels;
            stackPlanes ??= stack_planes;
            probeSourceClock = has_frame_times;
            if (resultPath === undefined) roiMovieCalibration = { pixel_size_um, frame_interval_s };
          } else if (resultPath === undefined && roiFile === undefined) {
            // A bare array can need the axes from a tracking result before
            // any tool can offer an inspection of its source pixels.
            needsSelection = true;
          } else {
            const reason = markRefusal(probe) ?? `Could not check the source image. ${errorLine(probe.stderr)}`;
            throw new Error(resultPath === undefined ? `${reason} Give the tracking result that records the movie's axes and stack selection.` : reason);
          }
        }
        let fiji: (z.infer<typeof markFijiImportResult> & { placement: string }) | undefined;
        if (roiFile !== undefined) {
          const sourceBounds = markMovieBounds.safeParse(bounds);
          if (!sourceBounds.success || !document.movie.name) {
            throw new Error('The result lacks the source movie name, size or frame count. Give the original movie path.');
          }
          const { height, width, frames } = sourceBounds.data;
          const z = sourceZIndex ?? selection?.z;
          const nameKey = clipboardMovieName(document.movie.name);
          const used = fijiNamesByMovie.get(nameKey) ?? new Set<string>();
          fijiNamesByMovie.set(nameKey, used);
          const importArguments = {
            height, width, frames,
            pixel_size_um: calibration.pixel_size_um ?? roiMovieCalibration.pixel_size_um,
            frame_interval_s: calibration.frame_interval_s ?? roiMovieCalibration.frame_interval_s,
            frame_times_s: frameTimes?.length === frames ? frameTimes : undefined,
            z, rectangular_pixels: rectangularPixels,
            channel: selection?.channel ?? 0, stack_channels: stackChannels, stack_planes: stackPlanes,
            movie: { name: document.movie.name },
          };
          const argv = buildPythonCodeArgv(markFijiImport, [roiFile, String(MTRACK_LIMITS.maxChildStreamBytes)]);
          let imported: z.infer<typeof markFijiReply>;
          let usedCount: number;
          do {
            usedCount = used.size;
            imported = await runMarks(argv, markFijiReply, JSON.stringify([
              { ...importArguments, used_mark_ids: [...used] },
              probeSourceClock ? moviePath ?? null : null, { ...selection, z },
            ]));
            // Another import of the same movie can take names while Python runs.
          } while (!('oversized' in imported) && used.size !== usedCount);
          if ('oversized' in imported) {
            if (imported.oversized === 'area') {
              const reason = 'This one outline is too detailed for one reply.';
              if (driftCorrected) {
                throw new Error(`${reason} Track the movie again without drift correction, then use mt_regions with the Fiji selection file and the new result.`);
              }
              if (resultPath === undefined) {
                throw new Error(`${reason} Track the movie first, then use mt_regions with the Fiji selection file and the tracking result.`);
              }
              throw new Error(`${reason} Use mt_regions with the Fiji selection file. mt_regions ${inlineReplyValue({ result_path: resultPath, roi_file: roiFile })}`);
            }
            throw new Error(imported.oversized === 'single'
              ? 'This one mark is too detailed for one reply. Redraw it with fewer points.'
              : 'The marks are too large for one reply. Send fewer marks at a time.');
          }
          for (const mark of imported.document.marks) used.add(mark.id);
          const given = resultPath === undefined ? 'movie' : 'result';
          const placement = imported.document.marks.length === 0 ? 'I used' : 'I placed these on';
          fiji = {
            ...imported,
            placement: `Fiji selections do not record their movie. ${placement} ${replyPath(document.movie.name)} (${width} x ${height}, ${frames} frames) because that ${given} was given.`,
          };
          document = fiji.document;
        }
        const trackedPlane = sourceZIndex ?? (typeof selection?.z === 'number' ? selection.z
          : selection?.z === 'middle' && stackPlanes !== undefined ? Math.floor(stackPlanes / 2) : undefined);
        if (document.marks.some(mark => mark.z_index !== undefined && mark.z_index !== trackedPlane && mark.track_ids !== undefined)) {
          document = { ...document, marks: document.marks.map(mark => {
            if (mark.z_index === undefined || mark.z_index === trackedPlane) return mark;
            const { track_ids: _tracks, ...position } = mark;
            return position;
          }) };
        }
        const routes = markRoutes(document, {
          resultPath, resultId, moviePath, bounds, needsSelection, rectangularPixels, driftCorrected,
          fijiLineWidths: fiji?.line_widths_px,
          trackedPlane,
          projectionTracked: (stackPlanes ?? 1) > 1 && (selection?.z === 'max' || selection?.z === 'mean'),
          kymographResult: kymographCanUseResult
            && (recordedMovie === null || moviePath === undefined || recordedMovie === moviePath
              || (typeof recordedCandidate === 'string' && sameFile(recordedCandidate, moviePath))) ? resultPath : undefined,
          kymographSelection: {
            ...selection, ...calibration, marker_mode: markerMode,
            ...(Object.keys(calibration).length === 0 ? {} : { calibration_result_path: resultPath }),
          },
          acceptsKymograph: input => kymographInput.safeParse(input).success,
          acceptsRegions: input => regionsInput.safeParse(input).success,
        });
        const areas = routes.flatMap((route, index) => {
          if (route.next_call?.tool !== 'mt_regions') return [];
          const polygon = regionsPartsInput.polygons.parse(route.next_call.arguments.polygons)?.[0];
          return polygon === undefined ? [] : [{ index, outline: polygon.vertices_yx }];
        });
        if (areas.length > 0 && bounds.height !== undefined && bounds.width !== undefined) {
          const checked = await runPython(interpreter.path, buildPythonCodeArgv(markAreaProbe, []), {
            cwd: options.root, env: childEnvironment(options.root),
            timeoutMs: Math.max(1, deadline.remainingMs()), signal: extra.signal,
            stdin: JSON.stringify([bounds.height, bounds.width, areas.map(area => area.outline)]),
          });
          if (checked.exitCode !== 0) throw new Error('Could not check which pixels these outlines cover.');
          const havePixels = parsePythonJson(checked.stdout, z.array(z.boolean()).length(areas.length), 'Area inspection');
          for (const [index, area] of areas.entries()) {
            if (havePixels[index]) continue;
            const route = routes[area.index]!;
            routes[area.index] = { id: route.id, next_call: null,
              redraw: 'This area covers no pixel of the image. Redraw it to cover at least one pixel centre.' };
          }
        }
        const structuredContent = { document, routes };
        let marksPath = resultPath === undefined ? file : undefined;
        if (marksPath === undefined) {
          const besideResult = resultPath === undefined ? undefined : dirname(resultPath);
          const directory = besideResult !== undefined && insideOutputRoots(besideResult) && !refusesWrites(besideResult)
            ? besideResult : createOutputRunDirectory('marks');
          marksPath = assertWritableJsonPath(join(directory, `marks-${randomUUID()}.json`), 'marks file', false, 'mtrack.marks.v1');
          // Pasted viewer marks keep their original caption and prefix in the
          // reply. Bind their saved copy to the result offered for export.
          // A Fiji selection has no movie checksum. The result ID records
          // where the caller placed it, so a marked page can verify the run.
          const name = resultMovieName !== undefined && resultMovieName.trim() && !/[/\\\p{Cc}\u2028\u2029]| · /u.test(resultMovieName)
            ? resultMovieName : document.movie.name;
          const movie = resultMovieHash === null || fiji !== undefined ? { name } : { name, sha256: resultMovieHash };
          const saved = resultId === undefined ? document : { ...document, movie, result_id: resultId };
          writeFileSync(marksPath, `${JSON.stringify(saved)}\n`, { encoding: 'utf8', flag: 'wx', mode: 0o600 });
        }
        const text = marksReplyText(structuredContent, marksPath, resultPath, otherRun ? { sameMovieVerified } : undefined,
          moviePath === undefined && candidates.includes(null), fiji);
        return { structuredContent, content: [{ type: 'text', text }] };
      } catch (error) { return markFailure(error); }
    })));

  // ------------------------------------------------------------- mt_look

  server.registerTool('mt_look', {
    title: 'Inspect a spot or track',
    description: 'Use to inspect a spot or follow a track. Returns crops and track measurements beside movie medians.',
    inputSchema: z.object({
      result_path: marksPathInput,
      result_id: markResultId.optional().describe('Result identity from mt_marks.'),
      movie_path: marksPathInput.optional().describe('Original movie path if needed.'),
      frame: z.number().int().nonnegative().optional().describe('Source frame from 0.'),
      x: z.number().finite().optional().describe('Source pixel column for a spot.'),
      y: z.number().finite().optional().describe('Source pixel row for a spot.'),
      track_id: z.number().int().nonnegative().optional().describe('Track number. Includes the requested frame.'),
      output_path: marksPathInput.optional().describe('New PNG path.'),
    }).strict(),
    outputSchema: orStillRunning(lookReport),
    annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false },
    _meta: appMeta(['model']),
  }, async (args, hostExtra): Promise<CallToolResult> => longCall('mt_look', args, hostExtra,
    [args.result_path, args.movie_path], extra => timedWithProgress('mt_look', extra, async () => {
      try {
        if (args.track_id === undefined && (args.frame === undefined || args.x === undefined || args.y === undefined)) {
          throw new Error('Give a track number or a source frame with x and y.');
        }
        const result = resolveExistingFile(args.result_path, 'The tracking result path');
        const changed = 'The tracking result changed. Please paste the mark again.';
        const before = fileStamp(result.path);
        let moviePath = args.movie_path;
        if (moviePath === undefined || args.result_id !== undefined) {
          let parsed;
          try {
            parsed = readMtrackDocument(result.path, 'The tracking result', MTRACK_RESULT_SCHEMA);
          } catch (error) {
            if (args.result_id !== undefined) throw new Error(changed, { cause: error });
            throw error;
          }
          if (args.result_id !== undefined && parsed.computedResultId !== args.result_id) throw new Error(changed);
          if (moviePath === undefined) {
            const { movieSha256: hash } = documentProvenance(parsed);
            const source = objectValue(parsed.result.source);
            // A movie tracked in this connector can lie outside the result's
            // folder, as on the viewer page; it counts when its checksum still
            // matches. A path the file declares stays within lookup scope.
            const remembered = hash === null ? undefined : sourceMoviePaths.get(hash);
            const checked = remembered === undefined ? undefined
              : await checkRecordedMovie(remembered, hash, extra.signal, callDeadline(MTRACK_LIMITS.maxTrackTimeoutMs).at);
            moviePath = [
              checked !== undefined && 'path' in checked ? checked.path : undefined,
              automaticMovie(result.path, source?.path), siblingMovie(result.path, source?.filename),
            ].find((path): path is string => typeof path === 'string');
            if (moviePath === undefined) throw new Error('Give the original movie path.');
          }
        }
        const movie = resolveExistingFile(moviePath, 'The source movie path');
        const output = assertWritablePath(
          args.output_path ?? join(createOutputRunDirectory('look'), args.track_id === undefined ? 'spot.png' : 'track.png'),
          'The picture path', false, '.png', { format: 'png', description: 'a picture' },
        );
        const interpreter = await resolveInterpreterForRequest(process.env, options.root, extra.signal);
        const movieBefore = fileStamp(movie.path);
        const outcome = await runPython(interpreter.path, buildPythonModuleArgv('mtrack', [
          'look', result.path, `--movie=${movie.path}`, `--output=${output}`, '--json',
          ...(args.frame === undefined ? [] : [`--frame=${args.frame}`]),
          ...(args.track_id === undefined ? [`--x=${args.x}`, `--y=${args.y}`] : [`--track-id=${args.track_id}`]),
          ...(args.result_id === undefined ? [] : [`--result-id=${args.result_id}`]),
        ]), {
          cwd: options.root, env: childEnvironment(options.root),
          timeoutMs: MTRACK_LIMITS.maxTrackTimeoutMs, signal: extra.signal,
        });
        if (outcome.exitCode !== 0) {
          throwIfAnswer(outcome);
          throw new Error(markRefusal(outcome) ?? 'mtrack could not inspect the spot.');
        }
        const resultChanged = fileChangedSince(before, result.path);
        if (resultChanged && args.result_id !== undefined) throw new Error(changed);
        if (resultChanged || fileChangedSince(movieBefore, movie.path)) {
          throw new Error('The movie or tracking result changed during spot inspection. The PNG is invalid.');
        }
        const report = parsePythonJson(outcome.stdout, lookReport, 'Spot inspection');
        if (report.picture_path !== output || !isOutputArtifact(output, { format: 'png', description: 'a picture' })) {
          throw new Error('Spot inspection did not write the requested PNG.');
        }
        const picture = attachedPicture(output);
        return {
          structuredContent: report,
          content: [
            { type: 'text', text: `${report.summary}\n\nFiles\n${replyPath(output)}` },
            ...(picture === null ? [] : [picture]),
          ],
        };
      } catch (error) { return markFailure(error); }
    })));

  return server;
}

export {
  MTRACK_VIEWER_RESOURCE_URI,
  MTRACK_BUNDLE_SCHEMA,
  MTRACK_DEMO_SCHEMA,
  MTRACK_KYMOGRAPH_SCHEMA,
  MTRACK_RESULT_SCHEMA,
  MTRACK_SAVE_SCHEMA,
  MTRACK_SUMMARY_SCHEMA,
};

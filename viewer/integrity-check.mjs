#!/usr/bin/env node
// Integrity regressions for the viewer's trust boundaries.
//
// These checks deliberately exercise the source modules rather than a generated
// artifact: malformed curation logs, strided timelines, missing calibration and
// hostile image declarations must be refused before they can mutate a model or
// allocate browser image memory.

import { readFileSync } from 'node:fs';

import { buildModel, pathSpeedQcStatus, VIEWER_LIMITS } from './src/model.js';
import {
  computeResultIdentity,
  parseBundleJson,
  verifyResultIdentity,
  verifyStandaloneBundle,
} from './src/identity.js';
import {
  createCuration,
  curationPointsCsv,
  curationTracksCsv,
  groundTruthDoc,
  operationProblem,
} from './src/curate.js';
import { decodeSheets } from './src/sheets.js';
import { segmentSlopeForDisplay } from './src/kymo.js';
import { percentTimeParts } from './src/plots.js';
import { tracksCsv } from './src/table.js';
import { SAFE_JSON_LIMITS } from './src/util.js';

const failures = [];
let checks = 0;

function check(condition, message) {
  checks++;
  if (!condition) failures.push(message);
}

function throws(fn, pattern, message) {
  checks++;
  try {
    fn();
    failures.push(message + ' (did not throw)');
  } catch (error) {
    if (pattern && !pattern.test(String(error && error.message ? error.message : error))) {
      failures.push(message + ' (wrong error: ' + String(error && error.message ? error.message : error) + ')');
    }
  }
}

async function rejects(fn, pattern, message) {
  checks++;
  try {
    await fn();
    failures.push(message + ' (did not reject)');
  } catch (error) {
    if (pattern && !pattern.test(String(error && error.message ? error.message : error))) {
      failures.push(message + ' (wrong error: ' + String(error && error.message ? error.message : error) + ')');
    }
  }
}

function fixture({ stride = 1, calibrationSource = 'user' } = {}) {
  const viewerParams = { frame_stride: stride };
  const qc = { flags: [] };
  if (stride > 1) {
    const sourceResultId = 'sha256:' + '3'.repeat(64);
    Object.assign(viewerParams, {
      source_result_id: sourceResultId,
      n_source_frames: 13,
      n_encoded_frames: 5,
      frames_remapped: true,
    });
    qc.viewer_adaptation = {
      frame_stride: stride,
      source_result_id: sourceResultId,
      n_source_frames: 13,
      n_encoded_frames: 5,
    };
    qc.flags = [{
      level: 'info',
      code: 'viewer_frames_subsampled',
      message: 'Frames were subsampled for this display.',
    }];
  }
  return {
    schema: 'mtrack.viewer.v1',
    result: {
      schema: 'mtrack.result.v1',
      mtrack_version: '0.1.1',
      result_id: 'sha256:' + '1'.repeat(64),
      generated_at: '2026-07-27T12:00:00Z',
      source: {
        filename: 'integrity.tif',
        sha256: '2'.repeat(64),
        n_frames: 5,
        height_px: 32,
        width_px: 32,
        channel: 0,
        z_reduction: 'max',
        axes_override: 'TZYX',
        pixel_size_um: 0.1,
        frame_interval_s: 2,
        calibration_source: calibrationSource,
      },
      params: { viewer: viewerParams, dynamics: { comet_mode: false } },
      tracks: [{
        id: 0,
        start_frame: 0,
        end_frame: 2,
        n_points: 3,
        n_gaps: 0,
        duration_s: 4,
        displacement_um: 0.2,
        path_length_um: 0.2,
        straightness: 1,
        mean_speed_um_min: 3,
        speed_sd_um_min: 0,
        direction_rad: 0,
        msd_alpha: 1,
        points: [
          { frame: 0, y_px: 4, x_px: 5, det_id: 0, gap: false },
          { frame: 1, y_px: 4, x_px: 6, det_id: 1, gap: false },
          { frame: 2, y_px: 4, x_px: 7, det_id: 2, gap: false },
        ],
        segments: [{
          kind: 'growth',
          start_frame: 0,
          end_frame: 2,
          speed_um_min: 3,
          length_um: 0.2,
          duration_s: 4,
          r2: 1,
        }],
      }],
      summary: {
        n_detections: 0,
        n_tracks: 1,
        n_tracks_analysed: 1,
        min_track_length_frames: 1,
      },
      qc,
      detections: [],
    },
    movie: null,
  };
}

const now = () => '2026-07-27T12:01:00Z';

// Both schema layers and the required result containers are trust boundaries.
// A viewer bundle is not permission to reinterpret an unknown result version,
// and malformed tracks must never disappear into a plausible empty run.
{
  const missingSchema = fixture();
  delete missingSchema.result.schema;
  throws(() => buildModel(missingSchema), /result.*no "schema"/i,
    'a nested result without a schema was accepted');

  const missingVersion = fixture();
  delete missingVersion.result.mtrack_version;
  throws(() => buildModel(missingVersion), /mtrack_version.*non-empty string/i,
    'a result without producer-version provenance was accepted');

  const futureSchema = fixture();
  futureSchema.result.schema = 'mtrack.result.v2';
  throws(() => buildModel(futureSchema), /unsupported result version/i,
    'an unknown result major version was accepted');

  for (const [field, value] of [
    ['source', []],
    ['params', null],
    ['summary', []],
    ['qc', null],
  ]) {
    const malformed = fixture();
    malformed.result[field] = value;
    throws(() => buildModel(malformed), new RegExp('result\\.' + field, 'i'),
      'malformed result.' + field + ' was treated as an empty object');
  }

  const malformedTracks = fixture();
  malformedTracks.result.tracks = {};
  throws(() => buildModel(malformedTracks), /result\.tracks must be an array/i,
    'a non-array track collection was treated as an empty run');

  const malformedTrack = fixture();
  malformedTrack.result.tracks[0] = null;
  throws(() => buildModel(malformedTrack), /track 0 is not an object/i,
    'a malformed track entry silently disappeared');

  const emptyTrack = fixture();
  emptyTrack.result.tracks[0].points = [];
  throws(() => buildModel(emptyTrack), /points must be a non-empty array/i,
    'an empty track silently disappeared');

  for (const field of ['id', 'start_frame', 'end_frame', 'n_points', 'n_gaps']) {
    const missing = fixture();
    delete missing.result.tracks[0][field];
    throws(() => buildModel(missing), /whole number/i,
      'a track missing required ' + field + ' was defaulted');
  }

  for (const field of ['det_id', 'gap']) {
    const missing = fixture();
    delete missing.result.tracks[0].points[0][field];
    throws(() => buildModel(missing), new RegExp(field, 'i'),
      'a point missing required ' + field + ' was defaulted');
  }

  const gapWithDetection = fixture();
  gapWithDetection.result.tracks[0].points[1].gap = true;
  throws(() => buildModel(gapWithDetection), /gap points must use det_id -1/i,
    'an interpolated gap retained a real detection id');

  const manualPoint = fixture();
  manualPoint.result.tracks[0].points[1].det_id = -1;
  check(buildModel(manualPoint).tracks[0].detIds[1] === -1,
    'a valid manual observation with gap=false and det_id=-1 was refused');

  const badStatus = fixture();
  badStatus.result.tracks[0].status = 'approved';
  throws(() => buildModel(badStatus), /unknown status/i,
    'an unknown track status was silently changed to unreviewed');

  const unordered = fixture();
  [unordered.result.tracks[0].points[1], unordered.result.tracks[0].points[2]] =
    [unordered.result.tracks[0].points[2], unordered.result.tracks[0].points[1]];
  throws(() => buildModel(unordered), /strictly increasing/i,
    'out-of-order result points were silently reordered');

  const badSegments = fixture();
  badSegments.result.tracks[0].segments = {};
  throws(() => buildModel(badSegments), /segments must be an array/i,
    'a non-array segment table silently disappeared');

  const badBackward = fixture();
  badBackward.result.tracks[0].segments[0].backward = 1;
  throws(() => buildModel(badBackward), /backward must be true or false/i,
    'a non-boolean backward segment diagnostic was accepted');

  for (const value of [
    'not-a-timestamp',
    '2026-07-27',
    '2026-07-27T12:00:00',
    '2026-07-27T13:00:00+01:00',
    '2026-02-30T12:00:00Z',
  ]) {
    const malformed = fixture();
    malformed.result.generated_at = value;
    throws(() => buildModel(malformed), /UTC ISO timestamp/i,
      'malformed result.generated_at was accepted: ' + value);
  }
  const missingTime = fixture();
  delete missingTime.result.generated_at;
  throws(() => buildModel(missingTime), /UTC ISO timestamp/i,
    'a result without generated_at provenance was accepted');
  const equivalentUtc = fixture();
  equivalentUtc.result.generated_at = '2026-07-27T12:00:00+00:00';
  check(buildModel(equivalentUtc).generatedAt === equivalentUtc.result.generated_at,
    'an explicit UTC offset timestamp was refused');

  for (const field of [
    'n_detections', 'n_tracks', 'n_tracks_analysed', 'min_track_length_frames',
  ]) {
    const missing = fixture();
    delete missing.result.summary[field];
    throws(() => buildModel(missing), new RegExp('summary\\.' + field + '.*required', 'i'),
      'a required summary field was silently defaulted: ' + field);
  }
  const mismatchedDetectionCount = fixture();
  mismatchedDetectionCount.result.summary.n_detections = 4;
  throws(() => buildModel(mismatchedDetectionCount), /must equal result\.detections\.length/i,
    'a detection-table/count contradiction was accepted');
  const nullPresentCount = fixture();
  nullPresentCount.result.summary.n_detections = null;
  throws(() => buildModel(nullPresentCount), /cannot be null.*detections is present/i,
    'an explicit unknown count was accepted beside a countable table');
  const unknownCount = fixture();
  unknownCount.result.detections = null;
  unknownCount.result.summary.n_detections = null;
  check(buildModel(unknownCount).detectionCount === null,
    'an honestly unknown omitted-table detection count became zero');
  const analysedOverflow = fixture();
  analysedOverflow.result.summary.n_tracks_analysed = 2;
  throws(() => buildModel(analysedOverflow), /analysed.*must not exceed/i,
    'summary.n_tracks_analysed exceeded n_tracks');
  const retainedOverflow = fixture();
  retainedOverflow.result.summary.n_tracks = 10;
  retainedOverflow.result.summary.n_tracks_analysed = 8;
  throws(() => buildModel(retainedOverflow), /analysed.*stored tracks/i,
    'a pre-filter count concealed an analysed count larger than the retained table');
  const knownEmpty = fixture();
  knownEmpty.result.summary.n_tracks = 10;
  knownEmpty.result.summary.n_tracks_analysed = 0;
  check(buildModel(knownEmpty).tracks.length === 1,
    'a known zero analysed count must allow retained unanalysed tracks');

  for (const [value, label] of [
    [{}, 'object instead of array'],
    [null, 'null instead of array'],
    [[null], 'non-object entry'],
    [[{ level: 'fatal', code: 'danger', message: 'Do not trust.' }], 'unknown severity'],
    [[{ level: 'warn', code: '', message: 'Do not trust.' }], 'empty code'],
    [[{ level: 'warn', code: 'danger', message: '' }], 'empty message'],
  ]) {
    const malformedFlags = fixture();
    malformedFlags.result.qc.flags = value;
    throws(() => buildModel(malformedFlags), /qc\.flags/i,
      'malformed QC flags were hidden or demoted: ' + label);
  }

  const receipted = fixture();
  receipted.result.summary.median_path_speed_um_min = 3;
  receipted.result.summary.median_speed_um_min = 3;
  receipted.result.qc.path_speed_unreliable_track_ids = [];
  receipted.result.qc.median_speed_um_min = 3;
  receipted.result.qc.path_speed_report = {
    raw_median_um_min: 3,
    reportable_median_um_min: 3,
    n_tracks_considered: 1,
    n_tracks_eligible: 1,
    n_tracks_excluded: 0,
    n_tracks_unavailable: 0,
    exclusion_reason: 'path_speed_unreliable',
    population_scope: 'all_tracks',
  };
  const receiptedModel = buildModel(receipted);
  check(receiptedModel.pathSpeedReport?.reportableMedian === 3 &&
    receiptedModel.pathSpeedReport?.eligible === 1 &&
    receipted.result.tracks[0].mean_speed_um_min === 3 &&
    receipted.result.summary.median_path_speed_um_min === 3,
  'a QC path-speed receipt changed raw track or summary measurements');

  const curationScopeMismatch = structuredClone(receipted);
  curationScopeMismatch.result.params.curation = { qc_scope: 'non_rejected' };
  throws(() => buildModel(curationScopeMismatch), /population_scope.*non_rejected.*qc_scope/i,
    'a curated non-rejected QC scope was paired with an all-tracks receipt');

  const summaryAliasMismatch = structuredClone(receipted);
  summaryAliasMismatch.result.summary.median_speed_um_min = 2;
  throws(() => buildModel(summaryAliasMismatch), /raw_median_um_min.*median_speed_um_min/i,
    'a receipt was allowed to agree with only one non-null raw summary alias');

  const qcAliasMismatch = structuredClone(receipted);
  qcAliasMismatch.result.qc.median_speed_um_min = 3.0000005;
  throws(() => buildModel(qcAliasMismatch), /qc\.median_speed_um_min.*reportable/i,
    'a separately rounded QC alias was accepted instead of requiring the reportable value exactly');

  const excluded = fixture();
  excluded.result.summary.median_path_speed_um_min = 3;
  excluded.result.qc.path_speed_unreliable_track_ids = [0];
  excluded.result.qc.median_speed_um_min = null;
  excluded.result.qc.path_speed_report = {
    raw_median_um_min: 3,
    reportable_median_um_min: null,
    n_tracks_considered: 1,
    n_tracks_eligible: 0,
    n_tracks_excluded: 1,
    n_tracks_unavailable: 0,
    exclusion_reason: 'path_speed_unreliable',
    population_scope: 'all_tracks',
  };
  const excludedModel = buildModel(excluded);
  check(excludedModel.pathSpeedUnreliable.has(0) &&
    excludedModel.tracks[0].stats.mean_speed_um_min === 3 &&
    excludedModel.pathSpeedReport?.reportableMedian === null,
  'a QC-excluded raw path speed was hidden instead of retained for audit');

  const unavailableButFlagged = fixture();
  unavailableButFlagged.result.tracks[0].mean_speed_um_min = null;
  unavailableButFlagged.result.qc.path_speed_unreliable_track_ids = [0];
  unavailableButFlagged.result.qc.median_speed_um_min = null;
  unavailableButFlagged.result.qc.path_speed_report = {
    raw_median_um_min: null,
    reportable_median_um_min: null,
    n_tracks_considered: 0,
    n_tracks_eligible: 0,
    n_tracks_excluded: 0,
    n_tracks_unavailable: 1,
    exclusion_reason: 'path_speed_unreliable',
    population_scope: 'all_tracks',
  };
  const unavailableModel = buildModel(unavailableButFlagged);
  check(unavailableModel.pathSpeedReport?.excluded === 0 &&
    unavailableModel.pathSpeedReport?.unreliable.has(0) &&
    pathSpeedQcStatus(unavailableModel, unavailableModel.tracks[0]) === 'unavailable',
  'an unavailable but historically flagged track was counted as a QC exclusion');

  const implausible = fixture();
  implausible.result.tracks[0].mean_speed_um_min = 99;
  implausible.result.summary.median_path_speed_um_min = 99;
  implausible.result.qc.flags = [{
    level: 'warn', code: 'implausible_speed', message: 'Inspection required.',
  }];
  implausible.result.qc.path_speed_unreliable_track_ids = [];
  implausible.result.qc.median_speed_um_min = 99;
  implausible.result.qc.path_speed_report = {
    raw_median_um_min: 99,
    reportable_median_um_min: 99,
    n_tracks_considered: 1,
    n_tracks_eligible: 1,
    n_tracks_excluded: 0,
    n_tracks_unavailable: 0,
    exclusion_reason: 'path_speed_unreliable',
    population_scope: 'all_tracks',
  };
  const implausibleModel = buildModel(implausible);
  check(implausibleModel.flags.some((flag) => flag.code === 'implausible_speed') &&
    implausibleModel.pathSpeedUnreliable.size === 0 &&
    implausibleModel.tracks[0].stats.mean_speed_um_min === 99 &&
    implausibleModel.pathSpeedReport?.reportableMedian === 99,
  'an implausible biological speed was treated as a per-track QC exclusion');

  const malformedReport = fixture();
  malformedReport.result.qc.path_speed_report = { n_tracks_considered: 1 };
  throws(() => buildModel(malformedReport), /path_speed_report.*eight receipt fields/i,
    'an incomplete path-speed receipt was treated as a legacy record');
}

// Marker modality is a scientific tri-state, not a flag-presence shortcut.
{
  const unrecorded = fixture();
  delete unrecorded.result.params.dynamics.comet_mode;
  Object.assign(unrecorded.result.summary, {
    shrink_rate_um_min: { median: 20, n: 1 },
    rescue_freq_per_min: 2,
    dynamicity_um_min: 5,
    percent_time: { growth: 50, pause: 10, shrink: 40 },
    transition_counts: { growth: { shrink: 1 } },
  });
  const unknownModel = buildModel(unrecorded);
  check(unknownModel.cometMode === null && unknownModel.markerModeUnrecorded,
    'missing marker provenance was silently interpreted as labelled-tip mode');
  check(
    unknownModel.summary.shrink_rate_um_min === null &&
      unknownModel.summary.rescue_freq_per_min === null &&
      unknownModel.summary.dynamicity_um_min === null &&
      unknownModel.summary.percent_time.shrink === null &&
      unknownModel.summary.transition_counts === null,
    'unknown marker mode retained biologically unobservable dynamics',
  );

  const cometWithoutFlag = fixture();
  cometWithoutFlag.result.params.dynamics.comet_mode = true;
  cometWithoutFlag.result.qc.comet_mode = true;
  cometWithoutFlag.result.summary.dynamics = { comet_mode: true, n_segments: 1 };
  check(buildModel(cometWithoutFlag).cometMode === true,
    'an explicit comet-mode carrier was ignored without a redundant flag');

  const contradictory = fixture();
  contradictory.result.qc.comet_mode = true;
  throws(() => buildModel(contradictory), /marker-mode carriers contradict/i,
    'contradictory marker-mode carriers were accepted');

  const legacyComet = fixture();
  delete legacyComet.result.params.dynamics.comet_mode;
  legacyComet.result.qc.flags.push({
    level: 'info', code: 'segments_from_comets', message: 'Measured from EB-comet tracks.',
  });
  check(buildModel(legacyComet).cometMode === true,
    'the stable comet flag did not preserve legacy v1 modality semantics');
}

// Optional percent-time states may be null, but other present types are not
// numbers and must invalidate the plot rather than becoming a scientific zero.
{
  check(percentTimeParts({ growth: 60, pause: null, shrink: 40 }).total === 100,
    'a valid percent-time block was refused');
  for (const value of ['40', true, {}, [], Number.NaN, -1, 101]) {
    check(percentTimeParts({ growth: 60, pause: value, shrink: 40 }) === null,
      'malformed present percent-time value was coerced or clipped: ' + String(value));
  }
  check(percentTimeParts({ growth: 80, pause: 30, shrink: null }) === null,
    'a percent-time total far above 100 was rendered');
}

// A stage is larger than the fitted movie whenever the image aspect ratio and
// the panel differ. Public curation methods and a resumed log must therefore
// reject coordinates in that black margin instead of turning them into
// off-image ground truth.
{
  const model = buildModel(fixture(), { identityVerified: true });
  const curation = createCuration(model, { now });
  const outsideAdd = curation.addPoint(0, 3, -100, model.width + 500);
  check(!outsideAdd.ok && /outside the movie/i.test(outsideAdd.reason),
    'addPoint accepted an off-image coordinate from the stage margin');
  check(curation.operations.length === 0,
    'a refused off-image addPoint still entered the curation log');
  const outsideMove = curation.movePoint(0, 1, model.height + 1, 6);
  check(!outsideMove.ok && /outside the movie/i.test(outsideMove.reason),
    'movePoint accepted an off-image coordinate from a drag');
  check(curation.operations.length === 0,
    'a refused off-image movePoint still entered the curation log');

  const resumed = curation.loadDoc({
    schema: 'mtrack.curation.v1',
    source_result: {
      result_id: model.resultId,
      sha256: model.source.sha256,
      n_tracks: 1,
    },
    operations: [{
      op: 'add_point', track_id: 0, frame: 3,
      y_px: -1, x_px: 5, at: now(),
    }],
  });
  check(!resumed.ok && /outside the movie/i.test(resumed.reason),
    'a resumed curation log replayed an off-image coordinate');
  check(curation.operations.length === 0,
    'a refused off-image curation log mutated the live session');
}

// Stack interpretation is identity-covered provenance. The viewer validates
// and exposes it, and a ground-truth export preserves the same pixel selection.
{
  const raw = fixture();
  const model = buildModel(raw);
  check(
    model.sourceInterpretation.zReduction === 'max' &&
      model.sourceInterpretation.axesOverride === 'TZYX',
    'stack interpretation was not retained in the viewer model',
  );
  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const gt = groundTruthDoc(model, curation.doc('integrity'));
  check(
    gt.source.z_reduction === 'max' && gt.source.axes_override === 'TZYX',
    'ground-truth export dropped stack interpretation provenance',
  );

  const invalidZ = fixture();
  invalidZ.result.source.z_reduction = true;
  throws(
    () => buildModel(invalidZ),
    /z_reduction/i,
    'the viewer accepted an invalid Z reduction',
  );
  const invalidAxes = fixture();
  invalidAxes.result.source.axes_override = 'tzyx';
  throws(
    () => buildModel(invalidAxes),
    /axes_override/i,
    'the viewer accepted a noncanonical axes override',
  );
  const longAxes = fixture();
  longAxes.result.source.axes_override = 'Y' + 'Q'.repeat(63) + 'X';
  throws(
    () => buildModel(longAxes),
    /at most 64/i,
    'the viewer accepted an axes override over 64 characters',
  );
  const missingSpatialAxis = fixture();
  missingSpatialAxis.result.source.axes_override = 'TZY';
  throws(
    () => buildModel(missingSpatialAxis),
    /exactly one Y and one X/i,
    'the viewer accepted an axes override without X',
  );
  const duplicateSemanticAxis = fixture();
  duplicateSemanticAxis.result.source.axes_override = 'ZZYX';
  throws(
    () => buildModel(duplicateSemanticAxis),
    /only Q may repeat/i,
    'the viewer accepted a repeated semantic axis label',
  );
  const channelWithoutAxis = fixture();
  channelWithoutAxis.result.source.channel = 1;
  channelWithoutAxis.result.source.axes_override = 'TYX';
  throws(
    () => buildModel(channelWithoutAxis),
    /channel.*no C axis/i,
    'the viewer accepted a nonzero channel without a C axis',
  );
  const reductionWithoutAxis = fixture();
  reductionWithoutAxis.result.source.z_reduction = 'mean';
  reductionWithoutAxis.result.source.axes_override = 'TYX';
  throws(
    () => buildModel(reductionWithoutAxis),
    /z_reduction.*no Z axis/i,
    'the viewer accepted a nondefault Z policy without a Z axis',
  );

  const legacy = fixture();
  delete legacy.result.source.z_reduction;
  delete legacy.result.source.axes_override;
  const legacyModel = buildModel(legacy);
  check(
    !legacyModel.sourceInterpretation.zReductionRecorded &&
      !legacyModel.sourceInterpretation.axesOverrideRecorded,
    'legacy stack provenance was presented as recorded',
  );
}

function tinyMovie(nFrames = 5) {
  return {
    encoding: 'png',
    n_frames: nFrames,
    tile_w_px: 1,
    tile_h_px: 1,
    display_scale: 1,
    cols: 1,
    rows: 1,
    frames_per_sheet: 1,
    sheets: new Array(nFrames).fill('data:image/png;base64,AAAA'),
    contrast: { mode: 'minmax', lo: 0, hi: 1, invert: false },
    bytes: nFrames * 3,
  };
}

// Browser coverage must be reproducible from this repository. A historical
// machine-absolute fallback made local tests green while a clean CI checkout
// had no browser at all.
{
  const browserLoader = readFileSync(
    new URL('./lib/browser.mjs', import.meta.url),
    'utf8',
  );
  check(
    browserLoader.includes("../../connector/package.json"),
    'the browser loader does not resolve the connector dependency portably',
  );
  check(
    !/\/(?:Users|home)\/[^'"\n]+\/node_modules\/playwright/.test(browserLoader),
    'the browser loader contains a machine-specific Playwright fallback',
  );
}

// Every replayed value that can identify or geometrically change a point has
// the same strict type rules as Python's validator.
{
  const valid = {
    op: 'move_point', track_id: 0, frame: 1,
    y_px: 4.25, x_px: 6.5, from_y_px: 4, from_x_px: 6, at: now(),
  };
  check(operationProblem(valid, 0) === '', 'a valid move operation was refused');
  const malformed = [
    [[], 'array operation'],
    [{ ...valid, op: 'teleport_point' }, 'unknown operation'],
    [{ ...valid, track_id: '0' }, 'string track id'],
    [{ ...valid, track_id: true }, 'boolean track id'],
    [{ ...valid, frame: 1.5 }, 'fractional frame'],
    [{ ...valid, y_px: '4.25' }, 'string coordinate'],
    [{ ...valid, x_px: Number.NaN }, 'NaN coordinate'],
    [{ ...valid, from_y_px: false }, 'boolean provenance coordinate'],
    [{ ...valid, at: '' }, 'empty timestamp'],
    [{ op: 'add_point', track_id: 0, frame: 1, x_px: 2, at: now() }, 'missing coordinate'],
  ];
  for (const [op, label] of malformed) {
    check(operationProblem(op, 3) !== '', label + ' was accepted');
  }
  check(
    operationProblem({ ...valid, track_id: Number.MAX_SAFE_INTEGER }, 0) === '',
    'the largest JavaScript-safe curation id was refused',
  );
  check(
    operationProblem({ ...valid, track_id: Number.MAX_SAFE_INTEGER + 1 }, 0) !== '',
    'an unsafe curation id that can collide in JavaScript was accepted',
  );
}

// Validate the graph as bounded plain JSON before identity traversal, model construction,
// cloning or replay. Treat the `__proto__` key in parsed data as an own property.
{
  for (const key of ['__proto__', 'constructor', 'prototype']) {
    const unsafeBundle = fixture();
    Object.defineProperty(unsafeBundle.result.params, key, {
      value: { polluted: true },
      enumerable: true,
      configurable: true,
      writable: true,
    });
    throws(
      () => buildModel(unsafeBundle),
      /unsafe object key/i,
      'bundle key ' + key + ' reached model construction',
    );
  }

  const parsedUnsafe = JSON.stringify(fixture()).replace(
    '"params":{',
    '"params":{"__proto__":{"polluted":true},',
  );
  throws(
    () => parseBundleJson(parsedUnsafe),
    /unsafe object key "__proto__"/i,
    'standalone JSON identity parsing accepted __proto__',
  );
  throws(
    () => parseBundleJson(
      '['.repeat(SAFE_JSON_LIMITS.depth + 1) + '0' +
      ']'.repeat(SAFE_JSON_LIMITS.depth + 1)
    ),
    /nesting before JSON parsing/i,
    'an over-depth raw bundle reached the JSON reviver',
  );
  const quotedBrackets = fixture();
  quotedBrackets.result.source.filename = 'literal ' +
    '[{'.repeat(SAFE_JSON_LIMITS.depth + 1);
  check(
    parseBundleJson(JSON.stringify(quotedBrackets)).bundle.result.source.filename ===
      quotedBrackets.result.source.filename,
    'the raw depth preflight counted brackets inside a quoted string',
  );

  const badUnicode = fixture();
  badUnicode.result.source.filename = '\ud800';
  throws(
    () => buildModel(badUnicode),
    /unpaired Unicode surrogate/i,
    'a lone surrogate reached the model or DOM',
  );

  const nonfinite = fixture();
  nonfinite.result.summary.hostile = Number.POSITIVE_INFINITY;
  throws(
    () => buildModel(nonfinite),
    /NaN or Infinity/i,
    'a non-finite programmatic value reached the model',
  );

  const tooDeep = fixture();
  let nested = tooDeep.result.params;
  for (let depth = 0; depth <= SAFE_JSON_LIMITS.depth; depth++) {
    nested.deep = {};
    nested = nested.deep;
  }
  throws(
    () => buildModel(tooDeep),
    /levels of JSON nesting/i,
    'an over-depth bundle reached recursive identity/model code',
  );

  const tooMany = fixture();
  tooMany.result.params.entries = [];
  tooMany.result.params.entries.length = SAFE_JSON_LIMITS.values + 1;
  throws(
    () => buildModel(tooMany),
    /array over the JSON entry limit/i,
    'an over-entry bundle reached model allocation',
  );

  const longString = fixture();
  longString.result.qc.flags = [{
    level: 'warn',
    code: 'oversized',
    message: 'x'.repeat(SAFE_JSON_LIMITS.stringChars + 1),
  }];
  throws(
    () => buildModel(longString),
    /string longer than/i,
    'an oversized ordinary string reached the model or DOM',
  );

  const tooMuchText = fixture();
  const repeated = 'x'.repeat(SAFE_JSON_LIMITS.stringChars);
  tooMuchText.result.params.text = new Array(
    Math.floor(SAFE_JSON_LIMITS.totalStringChars / repeated.length) + 1
  ).fill(repeated);
  throws(
    () => buildModel(tooMuchText),
    /total string-size budget/i,
    'a many-string bundle exceeded no aggregate text budget',
  );

  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  curation.toggleReject(0);
  const before = JSON.stringify(curation.operations);
  const malicious = curation.doc('integrity');
  Object.defineProperty(malicious.operations[0], '__proto__', {
    value: { op: 'verify_track', track_id: 999 },
    enumerable: true,
    configurable: true,
    writable: true,
  });
  const refused = curation.loadDoc(malicious);
  check(refused.ok === false && /unsafe object key/i.test(refused.reason),
    'a prototype-sensitive curation log was accepted');
  check(JSON.stringify(curation.operations) === before,
    'a refused prototype-sensitive log mutated the live session');

  const unsafeId = curation.doc('integrity');
  unsafeId.operations[0].track_id = Number.MAX_SAFE_INTEGER + 1;
  const unsafeIdResult = curation.loadDoc(unsafeId);
  check(unsafeIdResult.ok === false && /whole number/i.test(unsafeIdResult.reason),
    'an unsafe curation integer reached replay');
  check(JSON.stringify(curation.operations) === before,
    'a refused unsafe integer mutated the live session');
}

// Contracted numeric fields accept a finite JSON number or null. A present
// malformed value is corruption, not an omission the viewer may re-derive.
{
  for (const [path, mutate, pattern] of [
    ['track mean_speed_um_min', (raw) => { raw.result.tracks[0].mean_speed_um_min = '999'; }, /mean_speed_um_min.*finite number or null/i],
    ['segment speed_um_min', (raw) => { raw.result.tracks[0].segments[0].speed_um_min = '999'; }, /segment\.speed_um_min.*finite number or null/i],
    ['segment r2', (raw) => { delete raw.result.tracks[0].segments[0].r2; }, /segment\.r2.*finite number or null/i],
  ]) {
    const typed = fixture();
    mutate(typed);
    throws(() => buildModel(typed), pattern, 'malformed ' + path + ' was treated as missing');
  }

  const omitted = fixture();
  omitted.result.tracks[0].mean_speed_um_min = null;
  omitted.result.tracks[0].segments[0].speed_um_min = null;
  const model = buildModel(omitted);
  check(model.tracks[0].stats.display_mean_speed === 3,
    'a nullable omitted track statistic was not derived');
  check(Number.isNaN(model.tracks[0].segments[0].speedUmMin),
    'a nullable omitted segment statistic did not stay unavailable');
}

// Comet-mode backward intervals remain distinguishable from biological
// shrinkage. The `pause` enum is retained for v1 compatibility, but the
// diagnostic controls the signed fitted line.
{
  const raw = fixture();
  Object.assign(raw.result.tracks[0].segments[0], {
    kind: 'pause',
    backward: true,
    speed_um_min: -3,
  });
  const segment = buildModel(raw).tracks[0].segments[0];
  check(segment.backward === true,
    'the backward comet diagnostic was discarded during parsing');
  check(segmentSlopeForDisplay(segment, buildModel(raw).calib) === -0.05,
    'a backward comet segment was drawn flat or forward');

  segment.backward = false;
  check(segmentSlopeForDisplay(segment, buildModel(raw).calib) === 0,
    'an ordinary pause segment was not drawn flat');
}

// A malformed or mismatched loaded log is non-mutating, and a mismatch returns
// the declaration from the refused file rather than silently signing it as the
// result currently on screen.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  curation.toggleReject(0);
  const before = JSON.stringify(curation.operations);
  const malformed = curation.doc('integrity');
  malformed.operations = [{
    op: 'move_point', track_id: 0, frame: 1,
    y_px: 'not-a-coordinate', x_px: 8, at: now(),
  }];
  const malformedResult = curation.loadDoc(malformed);
  check(malformedResult.ok === false, 'a malformed loaded log was accepted');
  check(JSON.stringify(curation.operations) === before, 'a malformed log mutated the live session');

  const mismatch = curation.doc('integrity');
  mismatch.source_result = {
    ...mismatch.source_result,
    result_id: 'sha256:' + 'f'.repeat(64),
    legacy_marker: { imported_from: 'wrong-run.json' },
  };
  const declared = JSON.stringify(mismatch.source_result);
  const mismatchResult = curation.loadDoc(mismatch);
  check(mismatchResult.ok === false, 'a log for another result was replayed');
  check(
    JSON.stringify(mismatchResult.source_result) === declared,
    'the refused log lost or rewrote its source_result provenance',
  );
  check(JSON.stringify(curation.operations) === before, 'a mismatched log mutated the live session');
  check(
    curation.doc('integrity').source_result.result_id === model.resultId,
    'a refused mismatch changed the current session identity',
  );
}

// Frame remapping is many-to-one. Until source frame identity travels with
// every point, the strided bundle is strictly view-only.
{
  const model = buildModel(fixture({ stride: 3 }));
  const curation = createCuration(model, { now });
  check(curation.available === false, 'curation was enabled on a strided timeline');
  curation.active = true;
  check(curation.active === false, 'a strided curation session became active');
  throws(() => curation.toggleVerify(0), /stride|subsampling/i, 'a strided verdict was recorded');
  throws(() => curation.doc('integrity'), /stride|subsampling/i, 'a strided curation log was exported');
  throws(() => curationTracksCsv(model), /unstrided/i, 'strided curated tracks were exported');
  throws(() => curationPointsCsv(model), /unstrided/i, 'strided curated points were exported');
  throws(() => groundTruthDoc(model, null), /unstrided/i, 'strided ground truth was exported');
  throws(() => tracksCsv(model), /unstrided/i, 'a strided table export was emitted');
}

// A legacy/missing identity can still be viewed, but it cannot author any file
// that would look as though it came from trusted result content.
{
  const model = buildModel(fixture(), { identityVerified: false });
  const curation = createCuration(model, { now });
  check(curation.available === false, 'curation was enabled for an unverified result identity');
  check(model.exportsAvailable === false, 'exports were enabled for an unverified result identity');
  throws(() => tracksCsv(model), /verified/i, 'an unverified table export was emitted');
  throws(() => curationTracksCsv(model), /verified/i, 'unverified curated tracks were exported');
  throws(() => curationPointsCsv(model), /verified/i, 'unverified curated points were exported');
  throws(() => groundTruthDoc(model, null), /verified/i, 'unverified ground truth was exported');
}

// result_id deliberately excludes detections. A changed detection may appear
// only as auxiliary CSV photometry: it cannot change the identity-covered
// trajectory and is never represented in a curation log or verified ground
// truth.
{
  const baseline = fixture();
  baseline.result.detections = [{
    id: 0, frame: 0, y_px: 4, x_px: 5, intensity: 10, snr: 5,
    sigma_px: 1, angle_rad: null, elongation: null,
  }];
  baseline.result.summary.n_detections = 1;
  const raw = JSON.parse(JSON.stringify(baseline));
  raw.result.detections[0] = {
    id: 0, frame: 0, y_px: 30, x_px: 31, intensity: 999, snr: 99,
    sigma_px: 1, angle_rad: null, elongation: null,
  };
  const beforeParsed = parseBundleJson(JSON.stringify(baseline));
  const afterParsed = parseBundleJson(JSON.stringify(raw));
  check(
    await computeResultIdentity(
      beforeParsed.bundle.result, beforeParsed.numberSources
    ) === await computeResultIdentity(
      afterParsed.bundle.result, afterParsed.numberSources
    ),
    'detections unexpectedly entered the declared v1 result identity',
  );
  const model = buildModel(raw);
  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const doc = curation.doc('integrity');
  const gt = groundTruthDoc(model, doc);
  const authoritative = JSON.stringify({ doc, gt });
  check(
    gt.tracks[0].points[0].y_px === 4 &&
      gt.tracks[0].points[0].x_px === 5,
    'detection-only coordinate tampering changed verified ground-truth coordinates',
  );
  check(
    !authoritative.includes('"intensity"') && !authoritative.includes('"snr"'),
    'unbound detection photometry was represented as verified curation or ground truth',
  );
  const csv = curationPointsCsv(model);
  check(
    csv.includes(',999,99,verified'),
    'auxiliary detection photometry was not confined to the disclosed points CSV surface',
  );

  // JSON-safe identifiers are wider than signed 32-bit. The track-point array
  // must preserve the exact key or the optional photometry join silently
  // disappears for otherwise valid producer output.
  const wideId = 2 ** 40 + 123;
  const wide = fixture();
  wide.result.tracks[0].points[0].det_id = wideId;
  wide.result.detections = [{
    id: wideId, frame: 0, y_px: 4, x_px: 5, intensity: 321, snr: 12,
    sigma_px: 1, angle_rad: null, elongation: null,
  }];
  wide.result.summary.n_detections = 1;
  const wideModel = buildModel(wide);
  check(
    wideModel.tracks[0].detIds[0] === wideId,
    'a JSON-safe detection id was truncated to signed 32-bit',
  );
  check(
    curationPointsCsv(wideModel).includes(',321,12,unreviewed'),
    'wide detection id lost its optional photometry join',
  );

  for (const field of ['intensity', 'snr', 'sigma_px', 'angle_rad', 'elongation']) {
    const missing = JSON.parse(JSON.stringify(baseline));
    delete missing.result.detections[0][field];
    throws(() => buildModel(missing), new RegExp('detection ' + field, 'i'),
      'a detection missing required ' + field + ' was accepted');
    const typed = JSON.parse(JSON.stringify(baseline));
    typed.result.detections[0][field] = '1';
    throws(() => buildModel(typed), new RegExp('detection ' + field, 'i'),
      'a string-valued detection ' + field + ' was accepted');
  }
  const nullablePhotometry = JSON.parse(JSON.stringify(baseline));
  for (const field of ['intensity', 'snr', 'sigma_px', 'angle_rad', 'elongation']) {
    nullablePhotometry.result.detections[0][field] = null;
  }
  check(Number.isNaN(buildModel(nullablePhotometry).detections.byFrame.get(0)[0].snr),
    'contract-valid null detection photometry was refused or became a number');
}

// Assumed calibration values are placeholders. They remain pixel/frame values
// on screen and never leak into the named physical CSV columns. Ground truth
// carries them only as the result's own source numbers marked assumed, the
// shape `to_groundtruth` in curation.py writes; a null there makes Python and
// the connector refuse the file.
{
  const raw = fixture({ calibrationSource: 'assumed' });
  Object.assign(raw.result.summary, {
    growth_rate_um_min: { median: 3 },
    catastrophe_freq_per_min: 0.2,
    transition_counts: { growth_to_pause: 1 },
    percent_time: { growth: 100 },
    dynamics: { status: 'ok', time_growth_min: 2, comet_mode: true },
  });
  raw.result.params.dynamics.comet_mode = true;
  raw.result.qc.flags = [
    { level: 'warn', code: 'no_calibration', message: 'Calibration is missing.' },
    { level: 'info', code: 'segments_from_comets', message: 'Comet dynamics.' },
    { level: 'warn', code: 'catastrophe_near_sampling_ceiling', message: 'Near ceiling.' },
    { level: 'warn', code: 'implausible_speed', message: 'Median speed 99 µm/min is implausible.' },
  ];
  raw.result.qc.path_speed_unreliable_track_ids = [0.6];
  const model = buildModel(raw);
  check(!model.calib.hasSpatial && !model.calib.hasTemporal, 'assumed calibration was treated as measured');
  check(
    model.calib.distanceUnit === 'px' && model.calib.timeUnit === 'frames' &&
      model.calib.speedUnit === 'px/frame',
    'unknown calibration did not stay in pixel/frame units',
  );
  const stats = model.tracks[0].stats;
  check(
    !Number.isFinite(stats.duration_s) &&
      !Number.isFinite(stats.displacement_um) &&
      !Number.isFinite(stats.mean_speed_um_min),
    'supplied placeholder calibration survived as physical track statistics',
  );
  check(
    stats.display_displacement === 2 && stats.display_duration === 2 &&
      stats.display_mean_speed === 1,
    'pixel/frame display statistics were not derived from the track geometry',
  );
  check(model.tracks[0].segments.length === 0,
    'incomplete calibration exposed speed-classified segment labels');
  check(
    !('growth_rate_um_min' in model.summary) &&
      !('catastrophe_freq_per_min' in model.summary) &&
      !('transition_counts' in model.summary) &&
      !('percent_time' in model.summary) &&
      model.summary.dynamics.status === 'skipped',
    'incomplete calibration exposed dynamics-derived summary values',
  );
  check(
    model.flags.length === 2 &&
      model.flags.some((flag) => flag.code === 'no_calibration') &&
      model.flags.some((flag) =>
        flag.code === 'implausible_speed' &&
        /detail withheld/i.test(flag.message) &&
        !flag.message.includes('99')),
    'incomplete calibration retained segmentation flags or physical QC prose',
  );
  check(!model.pathSpeedUnreliable.has(1) && !model.pathSpeedUnreliable.has(0),
    'a fractional QC track id was rounded onto a real track');

  // Invalid legacy labels must not even choose the sign of the displayed
  // principal-axis coordinate. With no physical calibration, changing growth
  // to shrink is scientifically meaningless and must leave the trace intact.
  const opposite = JSON.parse(JSON.stringify(raw));
  opposite.result.tracks[0].segments[0].kind = 'shrink';
  const oppositeModel = buildModel(opposite);
  check(
    JSON.stringify(Array.from(model.tracks[0].proj)) ===
      JSON.stringify(Array.from(oppositeModel.tracks[0].proj)),
    'withheld segment labels still oriented the displayed projection',
  );

  const pointRow = curationPointsCsv(model).trim().split('\n')[1].split(',');
  check(pointRow[2] === '' && pointRow[5] === '' && pointRow[6] === '',
    'unknown calibration emitted t_s/y_um/x_um values in the curated points CSV');

  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const doc = curation.doc('integrity');
  const gt = groundTruthDoc(model, doc);
  check(
    gt.source.calibration_source === 'assumed' &&
      gt.source.pixel_size_um === raw.result.source.pixel_size_um &&
      gt.source.frame_interval_s === raw.result.source.frame_interval_s,
    'unknown calibration must reach ground truth as the result\'s own source numbers marked ' +
      'assumed, never as physical calibration: ' + JSON.stringify(gt.source),
  );
  check(gt.tracks[0].segments.length === 0,
    'unknown calibration emitted ground-truth segment labels');
}

// Per-axis provenance preserves the physical axis that is genuinely known and
// never lets an invalid aggregate label or contradictory QC flag bless units.
{
  const spatialUnknown = fixture({ calibrationSource: 'assumed' });
  spatialUnknown.result.source.pixel_size_calibration_source = 'assumed';
  spatialUnknown.result.source.frame_interval_calibration_source = 'user';
  spatialUnknown.result.qc.flags = [{
    level: 'warn',
    code: 'no_calibration',
    message: 'Pixel size is unknown.',
  }];
  const pxPerMin = buildModel(spatialUnknown);
  check(
    !pxPerMin.calib.hasSpatial && pxPerMin.calib.hasTemporal &&
      pxPerMin.calib.speedUnit === 'px/min',
    'identity-covered assumed space + user time did not render as px/min',
  );
  check(
    Number.isNaN(segmentSlopeForDisplay(pxPerMin.tracks[0].segments[0], pxPerMin.calib)),
    'the kymograph exposed a physical segment slope on an uncalibrated spatial axis',
  );

  const temporalUnknown = fixture({ calibrationSource: 'assumed' });
  temporalUnknown.result.source.pixel_size_calibration_source = 'metadata';
  temporalUnknown.result.source.frame_interval_calibration_source = 'assumed';
  const umPerFrame = buildModel(temporalUnknown);
  check(
    umPerFrame.calib.hasSpatial && !umPerFrame.calib.hasTemporal &&
      umPerFrame.calib.speedUnit === 'µm/frame',
    'identity-covered metadata space + assumed time did not render as µm/frame',
  );
  check(
    Number.isNaN(segmentSlopeForDisplay(umPerFrame.tracks[0].segments[0], umPerFrame.calib)),
    'the kymograph exposed a physical segment slope on an uncalibrated temporal axis',
  );

  const invalid = fixture({ calibrationSource: 'hacked' });
  throws(() => buildModel(invalid), /calibration_source/i,
    'an invalid calibration provenance label blessed physical units');

  const invalidAxis = fixture({ calibrationSource: 'assumed' });
  invalidAxis.result.source.pixel_size_calibration_source = 'inferred';
  throws(() => buildModel(invalidAxis), /pixel_size_calibration_source/i,
    'an invalid per-axis provenance label blessed physical units');

  const aggregateMismatch = fixture({ calibrationSource: 'user' });
  aggregateMismatch.result.source.pixel_size_calibration_source = 'assumed';
  aggregateMismatch.result.source.frame_interval_calibration_source = 'user';
  throws(() => buildModel(aggregateMismatch), /contradicts.*per-axis/i,
    'aggregate provenance contradicted its identity-covered axes');

  const qcMismatch = fixture({ calibrationSource: 'assumed' });
  qcMismatch.result.source.pixel_size_calibration_source = 'assumed';
  qcMismatch.result.source.frame_interval_calibration_source = 'user';
  qcMismatch.result.qc.pixel_size_calibration = 'user';
  throws(() => buildModel(qcMismatch), /qc.*contradicts/i,
    'legacy QC provenance overrode an identity-covered assumed axis');

  const contradiction = fixture({ calibrationSource: 'user' });
  contradiction.result.qc.flags = [{
    level: 'warn',
    code: 'no_calibration',
    message: 'Calibration is missing.',
  }];
  const conservative = buildModel(contradiction);
  check(
    !conservative.calib.hasSpatial && !conservative.calib.hasTemporal,
    'a no_calibration flag contradicting source=user still rendered physical units',
  );
}

// A standalone viewer recomputes the declared identity from the exact JSON
// number tokens before curation becomes available.
{
  const unsignedText = JSON.stringify(fixture());
  const unsigned = parseBundleJson(unsignedText);
  const computed = await computeResultIdentity(
    unsigned.bundle.result, unsigned.numberSources
  );
  check(typeof computed === 'string' && computed.startsWith('sha256:'),
    'the browser identity implementation did not compute a SHA-256 id');
  unsigned.bundle.result.result_id = computed;
  const valid = parseBundleJson(JSON.stringify(unsigned.bundle));
  const verified = await verifyResultIdentity(valid.bundle.result, valid.numberSources);
  check(verified.verified === true, 'a valid standalone result identity did not verify');

  const receiptedObject = JSON.parse(JSON.stringify(unsigned.bundle));
  receiptedObject.result.params.execution = {
    semantic_version: '0.1.1',
    source_revision: 'a'.repeat(40),
    source_dirty: false,
    source_tree_sha256: 'b'.repeat(64),
    python_version: '3.10.0',
    platform: 'test-platform',
    implementation: 'cpython',
    dependencies: {},
    parameter_profile_sha256: 'c'.repeat(64),
  };
  const receipted = parseBundleJson(JSON.stringify(receiptedObject));
  const receiptVerified = await verifyResultIdentity(
    receipted.bundle.result, receipted.numberSources
  );
  check(
    receiptVerified.verified === true,
    'runtime execution receipt unexpectedly changed the scientific result identity',
  );

  // Fixed Python mtrack.io identity vector. This covers Unicode key/value
  // encoding, Python's int/float distinction, negative zero, fixed/exponent
  // notation boundaries, and exclusion of params.viewer.
  const pythonVectorText = '{"result":{"schema":"mtrack.result.v1","unicode":"µm 🔬 𝛼","values":[-0.0,0.0,1.0,1e-7,0.0001,1000000000000000.0,1e16,1.2345678901234567,-2.2250738585072014e-308],"params":{"viewer":{"movie_embedded":true},"analysis":"✓"},"result_id":"sha256:82d83e2860d88508ac4c0a272caa51652cdc1f94332dbe3d271bc8ed5d7e8fa9"}}';
  const pythonVector = parseBundleJson(pythonVectorText);
  const pythonVerified = await verifyResultIdentity(
    pythonVector.bundle.result, pythonVector.numberSources
  );
  check(
    pythonVerified.verified === true,
    'the browser result identity diverged from the Python canonical JSON vector',
  );

  const tamperedObject = JSON.parse(JSON.stringify(unsigned.bundle));
  tamperedObject.result.tracks[0].points[0].x_px += 1;
  const tampered = parseBundleJson(JSON.stringify(tamperedObject));
  await rejects(
    () => verifyResultIdentity(tampered.bundle.result, tampered.numberSources),
    /does not match|modified/i,
    'coordinate tampering retained a trusted standalone result identity',
  );

  const strippedObject = fixture({ stride: 3 });
  strippedObject.movie = tinyMovie();
  delete strippedObject.result.result_id;
  delete strippedObject.result.params.viewer;
  delete strippedObject.result.qc.viewer_adaptation;
  strippedObject.result.qc.flags = [];
  const stripped = parseBundleJson(JSON.stringify(strippedObject));
  await rejects(
    () => verifyStandaloneBundle(stripped.bundle, stripped.numberSources),
    /requires result\.result_id|legacy bundle/i,
    'a movie-bearing bundle with identity and stride metadata stripped still mounted',
  );
}

// Reject hostile scalar declarations before the per-frame indexes or browser
// decoder can allocate according to them.
{
  const hugeTimeline = fixture();
  hugeTimeline.result.tracks = [];
  hugeTimeline.result.source.n_frames = VIEWER_LIMITS.frames + 1;
  throws(() => buildModel(hugeTimeline), /timeline.*limit|over the viewer limit/i,
    'an over-limit timeline reached allocation');

  const hugeFov = fixture();
  hugeFov.result.source.width_px = VIEWER_LIMITS.sourceSidePx + 1;
  throws(() => buildModel(hugeFov), /field of view.*limit|per-side viewer limit/i,
    'an over-limit field of view was accepted');

  const duplicate = fixture();
  duplicate.result.tracks.push(JSON.parse(JSON.stringify(duplicate.result.tracks[0])));
  throws(() => buildModel(duplicate), /duplicate track id/i, 'duplicate track ids were accepted');

  const missingMirror = fixture({ stride: 3 });
  delete missingMirror.result.qc.viewer_adaptation;
  throws(() => buildModel(missingMirror), /viewer_adaptation/i,
    'a strided timeline without its identity-covered mirror was accepted');

  const resetStride = fixture({ stride: 3 });
  resetStride.result.params.viewer.frame_stride = 1;
  throws(() => buildModel(resetStride), /does not match.*viewer_adaptation/i,
    'transport metadata reset a covered strided timeline to stride 1');

  const missingDisclosure = fixture({ stride: 3 });
  missingDisclosure.result.qc.flags = [];
  throws(() => buildModel(missingDisclosure), /viewer_frames_subsampled/i,
    'a strided timeline without its disclosure flag was accepted');

  const movieTimeline = fixture();
  movieTimeline.movie = tinyMovie();
  movieTimeline.result.tracks[0].end_frame = 999;
  throws(() => buildModel(movieTimeline), /bounds.*timeline|outside.*timeline/i,
    'a track end beyond the movie timeline extended the viewer');

  const pointTimeline = fixture();
  pointTimeline.movie = tinyMovie();
  pointTimeline.result.tracks[0].points[2].frame = 999;
  pointTimeline.result.tracks[0].end_frame = 999;
  throws(() => buildModel(pointTimeline), /point frame.*timeline/i,
    'a track point beyond the movie timeline extended the viewer');

  const segmentTimeline = fixture();
  segmentTimeline.result.tracks[0].segments[0].end_frame = 999;
  throws(() => buildModel(segmentTimeline), /segment.*track|segment frame.*timeline/i,
    'a segment beyond the declared timeline was accepted');

  const detectionTimeline = fixture();
  detectionTimeline.result.detections = [{
    frame: 999, id: 0, y_px: 1, x_px: 1,
  }];
  throws(() => buildModel(detectionTimeline), /detection frame.*timeline/i,
    'a detection beyond the declared timeline was silently dropped');

  const duplicatePoint = fixture();
  duplicatePoint.result.tracks[0].points[2].frame = 1;
  duplicatePoint.result.tracks[0].end_frame = 1;
  throws(() => buildModel(duplicatePoint), /more than one point/i,
    'duplicate point frames were accepted');

  const reversedSegment = fixture();
  reversedSegment.result.tracks[0].segments[0].start_frame = 2;
  reversedSegment.result.tracks[0].segments[0].end_frame = 0;
  throws(() => buildModel(reversedSegment), /must not precede/i,
    'a reversed segment was silently reordered');

  const fractionalDetection = fixture();
  fractionalDetection.result.detections = [{
    frame: 1, id: 1.5, y_px: 1, x_px: 1,
  }];
  throws(() => buildModel(fractionalDetection), /detection id.*whole/i,
    'a fractional detection id was rounded');

  const invalidSheet = fixture();
  invalidSheet.movie = tinyMovie();
  invalidSheet.movie.sheets[1] = null;
  throws(() => buildModel(invalidSheet), /sprite sheet 1/i,
    'an invalid sheet entry was filtered and shifted');

  const extraSheet = fixture();
  extraSheet.movie = tinyMovie();
  extraSheet.movie.sheets.push('data:image/png;base64,AAAA');
  throws(() => buildModel(extraSheet), /wrong number of sprite sheets/i,
    'extra sprite sheets were accepted');

  const expandedMovie = fixture();
  expandedMovie.movie = {
    ...tinyMovie(9),
    tile_w_px: 4096,
    tile_h_px: 4096,
  };
  throws(
    () => buildModel(expandedMovie),
    /expanded sprite sheets.*decoded-pixel limit/i,
    'many compact sheets could exceed the aggregate decoded-pixel budget',
  );

  const sparseLastSheet = fixture();
  sparseLastSheet.movie = {
    ...tinyMovie(5),
    tile_w_px: 64,
    tile_h_px: 64,
    cols: 64,
    rows: 64,
    frames_per_sheet: 4096,
    sheets: ['data:image/png;base64,AAAA'],
  };
  check(
    buildModel(sparseLastSheet).movie.decodedMoviePixels === 64 * 64 * 64,
    'decoded-pixel accounting charged unused rows on the final sprite sheet',
  );

  const previousDecoder = globalThis.createImageBitmap;
  let decoderCalls = 0;
  globalThis.createImageBitmap = async () => {
    decoderCalls++;
    return { width: 1, height: 1, close() {} };
  };
  try {
    // A syntactically recognisable PNG header declaring 999×999 pixels, while
    // the movie contract says the sheet must be exactly 1×1.
    const header = new Uint8Array(24);
    header.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    new DataView(header.buffer).setUint32(16, 999);
    new DataView(header.buffer).setUint32(20, 999);
    const data = 'data:image/png;base64,' + Buffer.from(header).toString('base64');
    await rejects(
      () => decodeSheets({
        encoding: 'png', nFrames: 1, tileW: 1, tileH: 1,
        cols: 1, rows: 1, perSheet: 1, sheets: [data],
      }),
      /expected exactly 1×1/i,
      'a contradictory image header reached the browser decoder',
    );
    check(decoderCalls === 0, 'createImageBitmap ran before encoded dimensions were bounded');

    // Once decoding has started, ownership still stays with decodeSheets until
    // the complete array is returned. A failure on sheet 1 must therefore close
    // sheet 0 rather than leak it into a promise rejection nobody can release.
    const onePixelHeader = new Uint8Array(24);
    onePixelHeader.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    new DataView(onePixelHeader.buffer).setUint32(16, 1);
    new DataView(onePixelHeader.buffer).setUint32(20, 1);
    const onePixelData = 'data:image/png;base64,' + Buffer.from(onePixelHeader).toString('base64');
    let closed = 0;
    decoderCalls = 0;
    globalThis.createImageBitmap = async () => {
      decoderCalls++;
      if (decoderCalls === 2) throw new Error('second decoder failed');
      return { width: 1, height: 1, close() { closed++; } };
    };
    await rejects(
      () => decodeSheets({
        encoding: 'png', nFrames: 2, tileW: 1, tileH: 1,
        cols: 1, rows: 1, perSheet: 1, sheets: [onePixelData, onePixelData],
      }),
      /sheet 1.*could not be decoded/i,
      'a later sheet decoder failure was accepted',
    );
    check(decoderCalls === 2, 'the later-sheet cleanup fixture never reached its second decoder');
    check(closed === 1, 'a decoded ImageBitmap survived a later sheet failure');

    // Host replacement can destroy a stage while an earlier sheet is awaiting
    // decode. The decoder must observe that cancellation before opening every
    // remaining sheet, and must close anything it already owns.
    let live = true;
    closed = 0;
    decoderCalls = 0;
    globalThis.createImageBitmap = async () => {
      decoderCalls++;
      return { width: 1, height: 1, close() { closed++; } };
    };
    await rejects(
      () => decodeSheets({
        encoding: 'png', nFrames: 3, tileW: 1, tileH: 1,
        cols: 1, rows: 1, perSheet: 1,
        sheets: [onePixelData, onePixelData, onePixelData],
      }, () => { live = false; }, () => live),
      /cancelled/i,
      'a stale multi-sheet decode continued after its stage was destroyed',
    );
    check(decoderCalls === 1,
      'a cancelled movie decode opened ' + decoderCalls + ' sheets instead of stopping after one');
    check(closed === 1, 'a cancelled movie decode did not close its already-decoded sheet');
  } finally {
    if (previousDecoder === undefined) delete globalThis.createImageBitmap;
    else globalThis.createImageBitmap = previousDecoder;
  }
}

if (failures.length) {
  process.stderr.write('FAIL viewer integrity — ' + failures.length + ' of ' + checks + ' checks failed\n');
  for (const failure of failures) process.stderr.write('  ' + failure + '\n');
  process.exit(1);
}
process.stdout.write('PASS viewer integrity — ' + checks +
  ' checks: curation identity/types/stride, honest units, and pre-allocation bounds\n');

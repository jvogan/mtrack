/**
 * Render a summary using the tracking result's QC and trust.
 *
 * The recorded trust lines lead. Print rates with usable or caveated trust status. If the
 * result has no trust block, say so. QC flags include their opening sentence and code.
 * Structured content carries full messages when both rates are usable, since a full
 * message can contain a withheld number.
 *
 * Check the detection and track counts before describing a population. For zero
 * detections, quote the QC flag for the case-specific action. It can distinguish a
 * supplied threshold, the auto-selected threshold, and a result without a suggestion.
 *
 * Name the two comet-disappearance estimates separately. Unexplained terminations and
 * backward-gap-linked reappearances count different populations and can produce inverted
 * estimates. State when speeds are uncalibrated.
 */

import type { MtrackDocumentSummary, MtrackTrustStatus } from './contracts.js';
import { flagOpening, flagOpeningsSentence } from './flag-opening.js';
import { MTRACK_LIMITS } from './limits.js';
import { CAVEAT_SHORT_NAMES, growthAnswerLine, lineCaveatClause, MAX_SEPARATE_CAVEATS, oneDecimal, reasonWithoutCount, splitTrustLine, type GrowthCounts } from './replyText.js';

/**
 * The sentence an older result gets where a newer one has its trust lines. It
 * says what is missing and what still holds, in one sentence.
 */
export const PREDATES_TRUST_SENTENCE = 'This result was written before mtrack recorded whether each number can be used (qc.trust), so it is reported as before: read the QC flags below before quoting any number.';

const TRUST_STATUS_WORDS: Record<MtrackTrustStatus, string> = {
  usable: 'usable',
  usable_with_caveats: 'usable with caveats',
  withheld: 'withheld',
  not_measured: 'not measured',
};

function valueAllowed(status: MtrackTrustStatus): boolean {
  return status === 'usable' || status === 'usable_with_caveats';
}

/** Express stored CLI remedies through the app's controls and tools. */
export function appNextStep(value: string): string {
  return value.replaceAll('--html PAGE.html', 'the offline viewer')
    .replaceAll('mtrack check on the movie with', 'compare linking distances with mt_check using')
    .replaceAll('run mtrack suggest', 'use mt_suggest')
    .replaceAll('with mtrack table', 'with mt_stats_table')
    .replaceAll('--growth-direction-yx DY,DX', 'a reviewed growth direction [dy, dx]')
    .replaceAll('--orientation-source first_phase', 'orientation_source set to first_phase')
    .replaceAll('--correct-drift', 'drift correction enabled')
    .replaceAll('--pixel-size-um', 'pixel size (µm/px)')
    .replaceAll('--frame-interval-s', 'frame interval (s/frame)')
    .replaceAll('--max-distance-px', 'linking distance (px)')
    .replaceAll('--max-speed-um-min', 'maximum speed (µm/min)')
    .replaceAll('--assay', 'assay');
}

/**
 * The two trust lines (`qc.trust.growth_rate.line`, `qc.trust.event_rates.line`)
 * as Python wrote them, with controls replaced and a line that contradicts its
 * status replaced by the connector's own (`projectTrust`), or the one sentence
 * an older result gets. Every reply that reports a tracking result leads with
 * these, after at most a one-line receipt.
 */
/**
 * True when the biology table (`mtrack.biology.format_table`) prints a value
 * in its "Comet disappearance" row; a withheld or unmeasurable row reads a
 * word there. python/tests/test_biology.py holds the row to this pattern.
 */
export function biologyGivesEventRate(lines: readonly string[] | undefined): boolean {
  return lines?.some(line => /^Comet disappearance\s+\d/u.test(line)) === true;
}

export function trustLines(document: MtrackDocumentSummary, options: { omitEventLine?: boolean } = {}): string[] {
  const trust = document.qc.trust;
  if (trust === undefined || trust === null) return [PREDATES_TRUST_SENTENCE];
  const events = trust.event_rates;
  const eventNext = events.next_step ? [appNextStep(events.next_step)] : [];
  // omitEventLine: the reply prints this number in another row (the biology
  // table's "Comet disappearance"), so the line that repeats it under another
  // name is left out; with no line naming the first reason, every reason is listed.
  const eventLines = options.omitEventLine === true
    ? [...reasonListLines({ ...events, line: events.line.slice(0, events.line.indexOf(':') + 1) }), ...eventNext]
    : [events.line, ...eventNext, ...reasonListLines(events)];
  return [trust.growth_rate.line, ...(trust.growth_rate.next_step ? [appNextStep(trust.growth_rate.next_step)] : []), ...reasonListLines(trust.growth_rate), ...eventLines];
}

/** At most this many reasons per list, each cut to this many words and characters. */
const MAX_LISTED_REASONS = 12;
const MAX_REASON_WORDS = 20;
const MAX_REASON_CHARS = 140;

/** A stored reason as one short clause: its cause, before "; ", no full stop. */
export function reasonClause(reason: string): string {
  const cause = reason.replace(/\s+/gu, ' ').trim().replace(/\.+$/u, '').split('; ')[0] ?? '';
  const words = cause.split(' ');
  const short = words.length > MAX_REASON_WORDS ? `${words.slice(0, MAX_REASON_WORDS).join(' ')}…` : cause;
  const text = short.length > MAX_REASON_CHARS ? `${short.slice(0, MAX_REASON_CHARS - 1)}…` : short;
  return /^\p{Lu}\P{Lu}/u.test(text) ? text[0]!.toLowerCase() + text.slice(1) : text;
}

/**
 * Python's trust line names the first reason and counts the rest
 * ("(+1 more)"), so a reader reports a caveat the summary never spelled out.
 * When a line does not name every blocking reason or caveat its quantity
 * carries, this lists them all, one clause each, in one bounded line.
 */
function reasonListLines(entry: {
  status: MtrackTrustStatus;
  line: string;
  blocking: readonly { reason: string }[];
  caveats: readonly { reason: string }[];
}): string[] {
  // "Growth rate usable with caveats: …" gives "Growth rate"; the connector's
  // replacement line "Growth rate: withheld." gives the same.
  const head = entry.line.indexOf(` ${TRUST_STATUS_WORDS[entry.status]}:`);
  const name = head > 0 ? entry.line.slice(0, head) : entry.line.split(':')[0] ?? entry.line;
  const line = entry.line.toLowerCase();
  const listed = (label: string, reasons: readonly { reason: string }[]): string[] => {
    const clauses = reasons.map(reason => reasonClause(reason.reason)).filter(clause => clause !== '');
    if (clauses.every(clause => line.includes(clause.replace(/…$/u, '').toLowerCase()))) return [];
    const shown = clauses.slice(0, MAX_LISTED_REASONS);
    const rest = clauses.length - shown.length;
    return [`${name} ${label} (${clauses.length}): ${shown.join('; ')}${rest > 0 ? `; ${rest} more in the saved result` : ''}.`];
  };
  return [...listed('withheld because', entry.blocking), ...listed('caveats', entry.caveats)];
}

/**
 * About 4,000 tokens. Real QC flag messages run to about 1,000 characters
 * each and a difficult movie raises five or six of them, so the earlier 6,000
 * cut the verbatim flag list and every caveat after it. The flag codes also
 * appear on one line near the top, so they survive even when this cut fires.
 */
const MAX_TEXT_CHARS = 16000;

function round(value: number, digits = 3): string {
  if (!Number.isFinite(value)) return 'n/a';
  if (Number.isInteger(value)) return String(value);
  const factor = 10 ** digits;
  return String(Math.round(value * factor) / factor);
}

function stat(
  summary: Record<string, number>,
  prefix: string,
  unit: string,
): string | null {
  const mean = summary[`${prefix}.mean`];
  const sd = summary[`${prefix}.sd`];
  const median = summary[`${prefix}.median`];
  const n = summary[`${prefix}.n`];
  if (mean === undefined && median === undefined) return null;
  const parts: string[] = [];
  if (mean !== undefined) {
    parts.push(sd === undefined ? `mean ${round(mean)}` : `mean ${round(mean)} ± ${round(sd)} (sample SD)`);
  }
  if (median !== undefined) parts.push(`median ${round(median)}`);
  const count = n === undefined ? '' : ` (n=${round(n)} segments)`;
  return `${parts.join(', ')} ${unit}${count}`;
}

/** Budget complete facts; never slice through a line or a review row. */
export function boundedLines(lines: readonly string[], maximum = 16000, omitted = 'Further details omitted; the complete data is in structured content.'): string {
  if (lines.join('\n').length <= maximum) return lines.join('\n');
  const kept: string[] = [];
  let used = 0;
  let skipped = 0;
  for (const line of lines) {
    if (used + line.length + 1 + omitted.length + 40 <= maximum) {
      kept.push(line); used += line.length + 1;
    } else skipped += 1;
  }
  return [...kept, `… ${skipped} complete lines omitted. ${omitted}`].join('\n');
}

/** Keep the last complete diagnostic lines within the transport budget. */
export function diagnosticTail(value: string, maximum = 3500): string {
  const lines = value.trimEnd().split(/\r?\n/u);
  if (lines.join('\n').length <= maximum) return lines.join('\n');
  const marker = '… earlier or oversized diagnostic lines omitted.';
  const kept: string[] = [];
  let used = marker.length + 1;
  for (const line of lines.reverse()) {
    if (used + line.length + 1 <= maximum) { kept.unshift(line); used += line.length + 1; }
  }
  return [marker, ...kept].join('\n');
}

function clampLines(lines: readonly string[], _documentPath: string | null): string {
  // Interior blank lines are meaningful — they separate the numbers from the
  // caveats — so only leading and trailing blanks are dropped.
  const trimmed = [...lines];
  while (trimmed.length > 0 && trimmed[0] === '') trimmed.shift();
  while (trimmed.length > 0 && trimmed[trimmed.length - 1] === '') trimmed.pop();
  return boundedLines(trimmed, MAX_TEXT_CHARS, 'Further QC messages and figures are in the result document.');
}

/**
 * The caveats that must travel with the numbers.
 *
 * `segments_from_comets` is emitted by the Python QC layer whenever
 * segmentation came from EB/+TIP comets. When it is present, the shrinkage and
 * rescue statistics do not mean what their names suggest, so we say so next to
 * them rather than trusting the reader to have read the flag list.
 */
/**
 * Is a metric present under any of the shapes the Python layer emits for it?
 *
 * `projectSummary` flattens one level, so a bracketed frequency arrives as
 * `catastrophe_freq_per_min.upper` and `.lower` rather than under its bare name.
 * Looking only for the bare name silently loses the number *and* the caveat
 * attached to it, which is the worse half.
 */
function hasMetric(summary: Record<string, number>, key: string): boolean {
  return summary[key] !== undefined
    || summary[`${key}.point`] !== undefined
    || summary[`${key}.upper`] !== undefined
    || summary[`${key}.lower`] !== undefined;
}

/**
 * Render a frequency as whatever it honestly is: a point estimate, two named
 * operational comet estimates, or one legacy estimate. Comet data yields no
 * point — `point` is null there — and the two values are not guaranteed bounds.
 */
function frequency(summary: Record<string, number>, key: string, unit: string, omitUpper = false): string | null {
  const point = summary[`${key}.point`];
  if (point !== undefined) return `${round(point)} ${unit}`;
  // omitUpper: another row of the reply gives the unexplained-termination rate.
  const upper = omitUpper ? undefined : summary[`${key}.unexplained_termination_rate`]
    ?? summary[`${key}.upper`];
  const lower = summary[`${key}.backgap_linked_reappearance_rate`]
    ?? summary[`${key}.lower`];
  if (upper !== undefined && lower !== undefined) {
    return `unexplained-termination estimate ${round(upper)} ${unit}; `
      + `backgap-linked-reappearance estimate ${round(lower)} ${unit} `
      + '(separate operational estimates, not a numeric interval)';
  }
  if (upper !== undefined) return `unexplained-termination estimate ${round(upper)} ${unit}`;
  if (lower !== undefined) return `backgap-linked-reappearance estimate ${round(lower)} ${unit}`;
  const scalar = summary[key];
  return scalar === undefined ? null : `${round(scalar)} ${unit}`;
}

/**
 * Name the linking gate for what it actually gates.
 *
 * Under `lap_motion`, the default linker, candidates are constrained by both
 * displacement and the *residual* between a predicted position and the observed
 * one. Printing the nominal number as though it were only a raw-displacement
 * ceiling already cost one reader an investigation into a linker that was
 * working correctly, so the composite case says both parts in the same clause as
 * the number.
 *
 * `linkingGateType` is absent from documents written before the Python QC layer
 * recorded it. Those keep the original wording rather than gaining either claim:
 * the file does not say which gate it used, and neither may we.
 */
function linkingGateClause(
  qc: MtrackDocumentSummary['qc'],
  spatialCalibrated: boolean,
  linkedAnything: boolean,
): string | null {
  if (qc.linkingDistancePx === null) return null;
  const value = `${round(qc.linkingDistancePx)} px${
    !spatialCalibrated || qc.linkingDistanceUm === null
      ? ''
      : ` (${round(qc.linkingDistanceUm)} µm)`
  }`;
  // A gate the linker never applied is not a diagnostic. With no detections the
  // auto-derived value comes out 0 px, and naming it a "motion prediction-residual
  // gate" invites a reader to reason about a linker that never ran.
  if (!linkedAnything) return `linking gate ${value}, never exercised — nothing was detected to link`;
  if (qc.linkingGateType === 'displacement_and_prediction_residual') {
    return `motion displacement-and-prediction-residual gate ${value}, not a raw-displacement ceiling alone`;
  }
  // Compatibility with documents written before the Python QC layer renamed
  // the gate to record that displacement participates too.
  if (qc.linkingGateType === 'prediction_residual') {
    return `motion prediction-residual gate ${value}, not a raw-displacement ceiling`;
  }
  if (qc.linkingGateType === 'displacement') return `linking distance ${value}`;
  // Neither claim is available. Documents written before the QC layer recorded
  // the gate type are mostly lap_motion runs, where "linking distance" would be
  // the wrong reading of the number — but the file does not say so, and the one
  // that started this whole confusion (9.024 px, raw steps to 20.6 px) records
  // no method either. So state the number and say what is missing.
  return `linking distance ${value}, gate type not recorded`;
}

function calibrationAxes(document: MtrackDocumentSummary): {
  readonly spatial: boolean;
  readonly temporal: boolean;
  readonly incomplete: boolean;
} {
  const { source, qc } = document;
  const flagged = qc.flags.some(flag => flag.code === 'no_calibration');
  const aggregateIncomplete = source.calibrationSource === 'assumed' || flagged;

  // `projectDocument` nulls every untrusted axis. If an unsanitised aggregate
  // result reaches this renderer with both fallback numbers still present,
  // quote neither rather than guessing which one was supplied.
  if (
    aggregateIncomplete
    && source.pixelSizeUm !== null
    && source.frameIntervalS !== null
  ) {
    return { spatial: false, temporal: false, incomplete: true };
  }
  return {
    spatial: source.pixelSizeUm !== null,
    temporal: source.frameIntervalS !== null,
    incomplete: aggregateIncomplete
      || source.pixelSizeUm === null
      || source.frameIntervalS === null,
  };
}

export function caveatLines(document: MtrackDocumentSummary): string[] {
  const notes: string[] = [];
  const { summary, qc, counts } = document;
  const axes = calibrationAxes(document);
  // With a trust block, advice on how to quote an event rate is given only
  // when that rate may be quoted at all.
  const eventsQuotable = qc.trust === undefined || qc.trust === null
    || valueAllowed(qc.trust.event_rates.status);
  const hasCatastrophe = hasMetric(summary, 'catastrophe_freq_per_min')
    || hasMetric(summary, 'catastrophe_freq_per_um');
  const cometsOnly = qc.flags.some(flag => flag.code === 'segments_from_comets');
  // Dynamics ran but no carrier recorded which marker was imaged. This is NOT
  // the same as `segments_from_comets` being absent: a labelled-tip run and a
  // run whose mode was lost both arrive with that flag missing, and only one of
  // them may be told to quote a catastrophe frequency.
  const markerModeUnrecorded = qc.flags.some(
    flag => flag.code === 'marker_mode_unrecorded',
  );
  // Two counts decide whether anything below is about a real population. Both
  // are compared to zero explicitly rather than tested for falsiness: `null`
  // means the document did not record the count, which is not the same claim as
  // zero and must not be reported as one.
  const noDetections = counts.nDetections === 0;
  const nothingAnalysed = noDetections || counts.nTracksAnalysed === 0;
  // Whether there is a flag to defer to at all. A document can carry zero
  // detections without the flag — a hand-assembled result, or one whose QC ran
  // before the flag existed — and a caveat that points at a flag which is not
  // there is a dead end dressed as a remedy.
  const hasNoDetectionsFlag = qc.flags.some(flag => flag.code === 'no_detections');

  if (noDetections) {
    notes.push(
      'NOTHING WAS MEASURED: the detector produced zero detections, so no track, rate, frequency or duration in this result was measured. The nulls are missing data, not measurements that came out zero, and none of them may be quoted, compared or pooled. '
      + (hasNoDetectionsFlag
        ? 'Read the no_detections QC flag for what to change: whether the detection threshold is the thing to move depends on how this run chose it, and that flag is what records which case this is. '
        : 'This result carries no no_detections QC flag, so nothing in it records what to change; re-run with QC on before acting on any remedy. ')
      + 'The detection overlay in the viewer is how to see what the detector saw. More cells and more fields of view cannot help.',
    );
  } else if (counts.nTracksAnalysed === 0) {
    notes.push(
      `NOTHING WAS MEASURED: the detector fired ${counts.nDetections === null ? 'some' : counts.nDetections} times but no track survived to be analysed, so every rate, frequency and duration here is missing data rather than a measurement. Read the QC flags for which stage emptied — linking or the track-length filter — and fix that before re-running. Pooling more fields of view would only add more of the same.`,
    );
  }

  if (axes.incomplete) {
    if (!axes.spatial && !axes.temporal) {
      notes.push(
        'CALIBRATION WITHHELD: the result does not establish either calibration axis. Pixel size, frame interval, and every distance-, duration-, speed-, per-length-, and per-time quantity are omitted from this summary. Supply both values from acquisition metadata and re-run before quoting physical units.',
      );
    } else if (!axes.spatial) {
      notes.push(
        'SPATIAL CALIBRATION WITHHELD: pixel size was not established. Micrometre distances, all physical speeds, and per-length frequencies are omitted; temporal-only durations and per-time frequencies remain in calibrated units.',
      );
    } else {
      notes.push(
        'TEMPORAL CALIBRATION WITHHELD: frame interval was not established. Durations, all physical speeds, and per-time frequencies are omitted; spatial-only distances and per-length frequencies remain in calibrated units.',
      );
    }
  }
  if (cometsOnly && nothingAnalysed) {
    // The modality still constrains what a re-run could ever measure, which is
    // worth stating. What is not true here is the instruction to report a rate:
    // there is no rate. Telling a reader how to describe a number that does not
    // exist is how an empty result comes to read like a measured one.
    notes.push(
      'MODALITY: plus-end comets mark growth only, and this run measured no segments, so there is no rate to describe. A re-run can give a comet disappearance rate, not catastrophe frequency.',
    );
  } else if (cometsOnly && !eventsQuotable) {
    notes.push(
      'MODALITY: plus-end comets mark growth only; they give a comet disappearance rate, not catastrophe frequency.',
    );
  } else if (cometsOnly) {
    notes.push(
      'CAVEAT: plus-end comets mark growth only; shrinkage and rescue are not observed. Comet disappearance rate: comets that stop being tracked, per minute of growth after a comet\'s track-minimum detection. It rises with catastrophe frequency and also counts comets that leave the focal plane or dim.',
    );
  } else if (markerModeUnrecorded) {
    // Falling through to the catastrophe caveat below would say "quote it with
    // the total growth time" about a frequency that may not be observable at
    // all. `segments_from_comets` is absent here not because the marker was a
    // labelled tip but because nothing recorded which it was, and those two
    // reach this branch identically.
    notes.push(
      'MODALITY UNKNOWN: this result does not record which marker was imaged, so whether shrinkage, rescue, dynamicity and percent-time-shrink are observable at all cannot be determined from it. Any value present for those four may be missing data rather than a measurement, and none of them may be quoted, compared or pooled until the mode is established — read the marker_mode_unrecorded QC flag for how. Growth rate, track statistics and the counts do not depend on the marker and are unaffected.',
    );
  } else if (hasCatastrophe && eventsQuotable) {
    notes.push(
      'CAVEAT: quote catastrophe frequency with the total growth time, the event count and the frame interval; undersampled movies under-count events.',
    );
  }
  // "Underpowered for a comparison" describes a small population, and at zero
  // there is no population — the leading caveat already says so, and repeating
  // it here in weaker words would soften it.
  if (
    document.counts.nTracksAnalysed !== null
    && document.counts.nTracksAnalysed > 0
    && document.counts.nTracksAnalysed < 20
  ) {
    notes.push(
      `CAVEAT: only ${document.counts.nTracksAnalysed} analysed tracks (past the length filter), too few for a per-condition comparison.`,
    );
  }
  return notes.slice(0, MTRACK_LIMITS.maxCaveatLines);
}

function percent(fraction: number): string {
  return `${round(fraction * 100, 1)}%`;
}

/** The QC flag Python raises when curation changed track geometry (docs/CURATION.md §5). */
export const DYNAMICS_STALE_FLAG = 'dynamics_stale_after_curation';

/** Read the stale-dynamics flag when curation cannot remeasure edited tracks. */
export function dynamicsWithheldByCuration(document: MtrackDocumentSummary): boolean {
  return document.qc.flags.some(flag => flag.code === DYNAMICS_STALE_FLAG);
}

/**
 * One sentence: the rates are withheld, with the reason the flag gives (its
 * opening sentence), or none when the flag carries no message.
 */
export function ratesWithheldByCuration(message: unknown): string {
  const opening = typeof message === 'string' ? flagOpening(message).replace(/\.$/u, '').slice(0, 400) : '';
  return opening
    ? `RATES WITHHELD: ${opening} (QC flag ${DYNAMICS_STALE_FLAG}).`
    : `RATES WITHHELD: curation changed track geometry and the result does not say why the rates were not recomputed (QC flag ${DYNAMICS_STALE_FLAG}).`;
}

/** The withheld-rates sentence for a projected result, from its own flag. */
export function ratesWithheldLine(document: MtrackDocumentSummary): string {
  return ratesWithheldByCuration(document.qc.flags.find(flag => flag.code === DYNAMICS_STALE_FLAG)?.message);
}

/**
 * The scope sentences that must precede every count: what part of the field
 * was analysed and which tool made the detections. Both change what every
 * number in the result describes, so they lead the text the way the threshold
 * caveat does, and they repeat what the `roi_restricted` and
 * `detection_quality_unassessed` flags say in case a reader stops early.
 */
export function analysisScopeLines(document: MtrackDocumentSummary): string[] {
  const inputs = document.analysisInputs;
  if (inputs === undefined) return [];
  const lines: string[] = [];
  const region = inputs.region;
  if (region !== null) {
    const size = [
      region.nPolygons === null ? null : `${region.nPolygons} shape${region.nPolygons === 1 ? '' : 's'}`,
      region.areaPx2 === null ? null : `${round(region.areaPx2, 1)} px²`,
      region.areaUm2 === null ? null : `${round(region.areaUm2, 2)} µm²`,
    ].filter((part): part is string => Boolean(part)).join(', ');
    const dropped = region.nDetectionsOutsideRoi === null
      ? ''
      : ` ${region.nDetectionsOutsideRoi}${region.nDetectionsBeforeRoi === null ? '' : ` of ${region.nDetectionsBeforeRoi}`} detections lay outside it and were dropped before linking.`;
    lines.push(
      `ANALYSIS REGION: every count and statistic below describes a region of interest${
        region.fractionOfField === null ? '' : ` covering ${percent(region.fractionOfField)} of the field`
      }${size ? ` (${size})` : ''}, not the whole field.${dropped} Divide by the region's area, never the field's, for any per-area quantity; tracks leaving the region are censored, not counted as endings.`,
    );
  }
  const detections = inputs.detections;
  if (detections !== null) {
    // Each free-text part is clipped so the whole sentence fits the 600
    // characters a structured note may carry: 333 fixed characters, a detector
    // name of at most 64 (EXTERNAL_DETECTOR_NAME_PATTERN), a space and three
    // clipped parts of at most 60 each give at most 578. The budget counts
    // UTF-16 units, as the note's schema does; a cut that would fall inside a
    // surrogate pair moves before it.
    const clip = (text: string): string => {
      if (text.length <= 60) return text;
      const last = text.charCodeAt(58);
      const end = last >= 0xd800 && last <= 0xdbff ? 58 : 59;
      return `${text.slice(0, end)}…`;
    };
    const tool = [
      detections.detectorName,
      detections.detectorVersion === null ? null : clip(detections.detectorVersion),
    ].filter((part): part is string => Boolean(part)).join(' ');
    const checkpoint = detections.detectorCheckpoint === null
      ? 'checkpoint not recorded'
      : `checkpoint ${clip(detections.detectorCheckpoint)}`;
    const file = detections.detectionsFilename === null
      ? 'an in-memory table'
      : `${clip(detections.detectionsFilename)}${detections.detectionsFileSha256 === null ? '' : ` (SHA-256 ${detections.detectionsFileSha256.slice(0, 12)}…)`}`;
    lines.push(
      `EXTERNAL DETECTOR: the detections were supplied by ${tool} (${checkpoint}) from ${file}; mtrack's own detector did not run. Nothing here vouches for detection recall or precision, so validate that detector on ground truth or an overlay count before quoting any count, rate or frequency (QC flag detection_quality_unassessed).`,
    );
  }
  return lines;
}

const THRESHOLD_CHOSEN_BY = {
  user: 'set by the person',
  suggested: "the sweep's suggestion",
  detector_default: 'the detector default',
} as const;

/** The detection threshold the run used and who chose it; null when the result records none. */
function appliedThresholdLine(document: MtrackDocumentSummary): string | null {
  const provenance = document.thresholdProvenance;
  if (provenance === undefined || provenance.appliedThresholdSnr === null) return null;
  const chosenBy = provenance.appliedThresholdSource === null
    ? 'who chose it is not recorded'
    : THRESHOLD_CHOSEN_BY[provenance.appliedThresholdSource];
  return `Detection threshold: threshold_snr=${round(provenance.appliedThresholdSnr)} (${chosenBy}).`;
}

/**
 * The speed band `implausible_speed` used, when the run named an assay. Built
 * from the result's own `qc.assay_label` and `qc.plausible_growth_um_min`, so
 * the connector keeps no copy of Python's band table. The default `unknown`
 * band gets no line, and neither does a result that records no assay.
 */
function speedBandLine(document: MtrackDocumentSummary): string | null {
  const { assay, assayLabel, plausibleGrowthUmMin } = document.qc;
  if (assay === undefined || assay === 'unknown') return null;
  const named = assayLabel === undefined ? `assay ${assay}` : `${assayLabel} (assay ${assay})`;
  if (plausibleGrowthUmMin === undefined || plausibleGrowthUmMin === null) {
    return `Speed band: ${named} is recorded, but this run measured no speed in µm/min, so nothing was checked against a band.`;
  }
  const [low, high] = plausibleGrowthUmMin;
  return `Speed band: ${round(low)}–${round(high)} µm/min for ${named}; a median speed outside it raises implausible_speed.`;
}

/**
 * The full bounded text block for `mt_summarize`, and the body of `mt_view`'s text.
 *
 * It opens with the trust lines (or, for an older result, the sentence saying it
 * has none), then `leading`: caveats the caller must place before any count. A
 * growth or event rate is printed only when `qc.trust` says it is usable or
 * usable with caveats; otherwise its line says withheld or not measured, and the
 * trust line above says why. The connector decides nothing about trust itself.
 */
export function summaryText(
  document: MtrackDocumentSummary,
  options: {
    includeCaveats: boolean;
    leading?: readonly string[];
    /** False only for a caller that has already printed `trustLines` above this text. */
    includeTrust?: boolean;
    /** Short analysis receipt; the full fields remain in structured content. */
    short?: boolean;
    /**
     * A leading row already gives the comet-ending rate under its own name
     * (the biology table's "Comet disappearance"); the event-rate trust line
     * and the Transitions line's per-minute unexplained-termination estimate,
     * which repeat it, are left out.
     */
    eventRateShownAbove?: boolean;
  },
): string {
  const { source, counts, summary, qc } = document;
  const trust = qc.trust ?? null;
  const axes = calibrationAxes(document);
  const cometsOnly = qc.flags.some(flag => flag.code === 'segments_from_comets');
  const shownTrust = trustLines(document, { omitEventLine: options.eventRateShownAbove === true });
  const lines: string[] = options.includeTrust === false ? [] : [...shownTrust, ''];
  for (const line of options.leading ?? []) lines.push(line, '');
  const scope = analysisScopeLines(document);
  lines.push(...scope);
  if (scope.length > 0) lines.push('');

  const geometry = source.widthPx !== null && source.heightPx !== null
    ? `${source.widthPx}×${source.heightPx} px`
    : null;
  const exactCalibration = (
    source.pixelSizeCalibrationSource !== null
    || source.frameIntervalCalibrationSource !== null
  )
    ? `calibration: pixel ${source.pixelSizeCalibrationSource ?? 'legacy unknown'}, time ${source.frameIntervalCalibrationSource ?? 'legacy unknown'}`
    : source.calibrationSource === null
      ? null
      : `calibration: ${source.calibrationSource}`;
  const identity = [
    source.filename ?? source.path ?? 'source not recorded',
    geometry,
    source.firstFrame != null && source.lastFrame != null && source.sourceNFrames != null
      ? `frames ${source.firstFrame}-${source.lastFrame} of ${source.sourceNFrames}`
      : source.nFrames === null ? null : `${source.nFrames} frames`,
    !axes.spatial || source.pixelSizeUm === null ? null : `${round(source.pixelSizeUm)} µm/px`,
    !axes.temporal || source.frameIntervalS === null ? null : `${round(source.frameIntervalS)} s/frame`,
    exactCalibration,
  ].filter((part): part is string => Boolean(part)).join(', ');
  lines.push(`${document.schema} — ${identity}`);
  if (document.mtrackVersion) {
    lines.push(`mtrack ${document.mtrackVersion}${document.generatedAt ? `, generated ${document.generatedAt}` : ''}`);
  }
  if (document.execution) {
    const revision = document.execution.source_revision === null
      ? `source tree ${document.execution.source_tree_sha256.slice(0, 12)}`
      : `revision ${document.execution.source_revision.slice(0, 12)}${document.execution.source_dirty ? ' (dirty)' : ''}`;
    lines.push(
      `Execution: ${revision}; Python ${document.execution.python_version}; `
      + `parameter profile ${document.execution.parameter_profile_sha256.slice(0, 12)}.`,
    );
  }
  if (document.measurementContract) {
    const contract = document.measurementContract;
    lines.push(
      `Measurement contract: ${contract.markerMode}, ${contract.detectorMethod} detector, `
      + `${contract.coordinateSourceUsed ?? contract.coordinateSource} coordinate, `
      + `${contract.projection} projection, orientation ${contract.orientationSource}, `
      + `dynamics ${dynamicsWithheldByCuration(document) ? 'withheld after a geometry edit in curation' : contract.dynamicsStatus}.`,
    );
  }

  const countParts = [
    counts.nTracks === null ? null : `${counts.nTracks} linked tracks`,
    counts.nTracksAnalysed === null ? null : `${counts.nTracksAnalysed} analysed`,
    counts.nDetections === null ? null : `${counts.nDetections} detections`,
    counts.nSegments === null ? null : `${counts.nSegments} segments`,
  ].filter((part): part is string => Boolean(part));
  if (countParts.length > 0) lines.push(`Counts: ${countParts.join(', ')}.`);
  const threshold = appliedThresholdLine(document);
  if (threshold !== null) lines.push(threshold);

  const kinematics: string[] = [];
  const pathSpeedReport = qc.pathSpeedReport;
  const rawPathMedian = summary['median_path_speed_um_min']
    ?? summary['median_speed_um_min'];
  if (axes.spatial && axes.temporal && pathSpeedReport) {
    const reportable = pathSpeedReport.reportableMedianUmMin;
    const rawAudit = pathSpeedReport.rawMedianUmMin === null
      ? 'raw median unavailable'
      : `raw median ${round(pathSpeedReport.rawMedianUmMin)} µm/min`;
    kinematics.push(
      reportable === null
        ? `QC-qualified track path speed unavailable (${pathSpeedReport.nTracksEligible} of ${pathSpeedReport.nTracksConsidered} tracks eligible; ${rawAudit})`
        : `QC-qualified track path speed median ${round(reportable)} µm/min `
          + `(${pathSpeedReport.nTracksEligible} of ${pathSpeedReport.nTracksConsidered} tracks eligible; ${rawAudit}; localisation-noise sensitive; not growth rate)`,
    );
  } else if (axes.spatial && axes.temporal && rawPathMedian !== undefined) {
    kinematics.push(
      `raw track path speed median ${round(rawPathMedian)} µm/min `
      + '(no QC eligibility receipt; localisation-noise sensitive; not growth rate)',
    );
  }
  const meanDuration = summary['mean_track_duration_s'];
  if (axes.temporal && meanDuration !== undefined) {
    kinematics.push(`mean track duration ${round(meanDuration)} s`);
  }
  if (kinematics.length > 0) lines.push(`Kinematics: ${kinematics.join(', ')}.`);

  const growthAllowed = trust === null || valueAllowed(trust.growth_rate.status);
  const eventsAllowed = trust === null || valueAllowed(trust.event_rates.status);
  const growth = axes.spatial && axes.temporal && growthAllowed
    ? stat(summary, 'growth_rate_um_min', 'µm/min')
    : null;
  // Labelled tips carry the shrinkage rate's own status; it follows the growth rate's.
  const shrinkTrust = trust?.shrinkage_rate;
  const shrink = axes.spatial && axes.temporal && growthAllowed && (shrinkTrust === undefined || valueAllowed(shrinkTrust.status))
    ? stat(summary, 'shrink_rate_um_min', 'µm/min')
    : null;
  if (growth) lines.push(`Growth rate: ${growth}.`);
  else if (trust !== null && !growthAllowed) {
    lines.push(`Growth rate: ${TRUST_STATUS_WORDS[trust.growth_rate.status]} (the growth-rate trust line above says why).`);
  }
  if (shrink) lines.push(`Shrink rate: ${shrink}${shrinkTrust === undefined ? '' : `, ${TRUST_STATUS_WORDS[shrinkTrust.status]}`}.`);

  const transitions: string[] = [];
  const catastropheMin = axes.temporal && eventsAllowed
    ? frequency(summary, 'catastrophe_freq_per_min', '/min', options.eventRateShownAbove === true)
    : null;
  const catastropheUm = axes.spatial && eventsAllowed
    ? frequency(summary, 'catastrophe_freq_per_um', '/µm')
    : null;
  const rescueMin = axes.temporal && eventsAllowed
    ? frequency(summary, 'rescue_freq_per_min', '/min')
    : null;
  // Comets give a comet disappearance rate, not a catastrophe frequency; the
  // back-gap estimate keeps its own label.
  const ending = (value: string): string => {
    if (!cometsOnly) return `catastrophe ${value}`;
    if (value.startsWith('backgap-linked-reappearance estimate')) return value;
    return `comet disappearance rate ${value.replace(/^unexplained-termination estimate /u, '')}`;
  };
  if (catastropheMin !== null) transitions.push(ending(catastropheMin));
  if (catastropheUm !== null) transitions.push(ending(catastropheUm));
  if (rescueMin !== null) transitions.push(`rescue ${rescueMin}`);
  if (transitions.length > 0) lines.push(`Transitions: ${transitions.join(', ')}.`);
  else if (trust !== null && !eventsAllowed) {
    lines.push(`Transitions: ${TRUST_STATUS_WORDS[trust.event_rates.status]} (the event-rate trust line above says why).`);
  }

  // Time in state follows the event-rate status and dynamicity the
  // growth-rate status (docs/CONTRACT.md, "Trust per quantity").
  // `summaryMetricIsTrusted` has already dropped both from `summary` when
  // their status forbids printing; the checks here say the same thing.
  const percentGrowth = summary['percent_time.growth'];
  const percentPause = summary['percent_time.pause'];
  const percentShrink = summary['percent_time.shrink'];
  if (eventsAllowed
    && (percentGrowth !== undefined || percentPause !== undefined || percentShrink !== undefined)) {
    lines.push(
      `Time in state: ${[
        percentGrowth === undefined ? null : `${round(percentGrowth)}% growth`,
        percentPause === undefined
          ? null
          : cometsOnly
            ? `${round(percentPause)}% slow-or-ambiguous comet state`
            : `${round(percentPause)}% pause`,
        percentShrink === undefined ? null : `${round(percentShrink)}% shrink`,
      ].filter((part): part is string => Boolean(part)).join(', ')}.`,
    );
  }
  const dynamicity = summary['dynamicity_um_min'];
  if (axes.spatial && axes.temporal && growthAllowed && dynamicity !== undefined) {
    lines.push(`Dynamicity: ${round(dynamicity)} µm/min.`);
  }

  const qcParts = [
    qc.meanSnr === null ? null : `mean SNR ${round(qc.meanSnr)}`,
    linkingGateClause(qc, axes.spatial, counts.nDetections !== 0),
    qc.fractionTracksLt5Frames === null
      ? null
      : `${round(qc.fractionTracksLt5Frames * 100, 1)}% of tracks <5 frames`,
    qc.driftPxPerFrame === null
      ? null
      : `drift ${round(qc.driftPxPerFrame[0])}, ${round(qc.driftPxPerFrame[1])} px/frame (dy, dx)`,
  ].filter((part): part is string => Boolean(part));
  const speedBand = speedBandLine(document);
  if (speedBand !== null) lines.push(speedBand);
  // The label follows the growth-rate status when the result has one, and the
  // flag levels for an older result; it is not the file's qc.verdict prose.
  const label = trust === null
    ? `${qc.verdict.toUpperCase()} (from the flag levels)`
    : `${qc.verdict.toUpperCase()} (growth rate ${TRUST_STATUS_WORDS[trust.growth_rate.status]})`;
  lines.push(`QC verdict: ${label}${qcParts.length > 0 ? ` — ${qcParts.join('; ')}` : ''}.`);
  if (qc.flags.length === 0) {
    lines.push('QC flags: none.');
  } else {
    // Codes first, on one line, so a reader that only skims (or a transport
    // that cuts the tail) still has every stable code to quote.

    if (trust !== null && trust.routine_notes.length > 0) {
      // Named so they are not mistaken for problems to tune away.

    }
    lines.push('QC flags (opening sentence of each):');
    for (const flag of qc.flags) lines.push(`  ${flagOpening(flag.message)} [${flag.code}]`);
    if (qc.flagsTruncated) {
      lines.push(`  … further flags omitted; the full list is qc.flags in ${document.path ?? 'the result document'}.`);
    }
    lines.push(flagOpeningsSentence('the result document'));
  }
  if (document.summaryTruncated) {
    lines.push('Note: the summary block had more entries than the connector forwards; read the result document for the rest.');
  }

  if (options.includeCaveats) {
    lines.push('');
    for (const note of caveatLines(document)) lines.push(note);
  }
  if (options.short === true) {
    const required = new Set([...shownTrust, ...(options.leading ?? []), ...scope, ...(options.includeCaveats ? caveatLines(document) : [])]);
    return clampLines(lines.filter(line => required.has(line)
      || /^(?:mtrack\.(?:result|viewer)\.v1|Measurement contract:|Counts:|Detection threshold:|Growth rate:|Shrink rate:|Transitions:|Speed band:|QC verdict:|QC flag codes:|QC flags|  .+\[[a-z0-9_]+\]$)/u.test(line)), document.path ?? null);
  }
  return clampLines(lines, document.path ?? null);
}

/**
 * A caveat's first clause, ended with a full stop: "Linking distance 0.81 µm unchecked." from
 * "Linking distance 0.81 µm unchecked: other distances tried gave no rate." A clause under three words
 * (a label) keeps the sentence whole.
 */
export function caveatClause(sentence: string): string {
  const cut = /^(.+?)(?:; |: )/u.exec(sentence)?.[1];
  const clause = cut !== undefined && cut.split(/\s+/u).length >= 3 ? cut : sentence;
  return /[.!?]$/u.test(clause) ? clause : `${clause}.`;
}

/** The quality-check codes a reply's own lines already explain, by the line that does. */
const COMET_CODE = 'segments_from_comets';
const BORDER_CODE = 'border_censoring_informative';
const CEILING_CODE = 'catastrophe_near_sampling_ceiling';
const CURATION_CODES = ['human_curated', 'assistant_edits_unreviewed'];

/** The reply block about one result, and its one next step. */
/**
 * The comet disappearance rate's exposure and ending count as Python's trust
 * line words them ("per minute of growth after a comet's fifth detection
 * (1,062 endings)"); a line written before the risk set says only "growth".
 */
export function cometRateUnit(line: string | undefined): { exposure: string; endings: string | null } {
  const match = /per minute of (growth after a comet's [a-z-]+ detection)(?: \((\d[\d,]* endings?)\))?/u.exec(line ?? '');
  return { exposure: match?.[1] ?? 'growth', endings: match?.[2] ?? null };
}

export type ResultReply = { readonly lines: string[]; readonly next: string | null };

/**
 * The text every reply about a saved result opens with: the growth rate as
 * mt_track's line 1 words it, the event rate, then each caveat once as a plain
 * sentence and the movie the numbers came from. Flag codes, the measurement
 * settings, counts other than the growth population, and the QC verdict stay
 * in structuredContent and the result file. `summaryText` keeps the long form
 * for the tools that still use it.
 */
export function resultReply(
  document: MtrackDocumentSummary,
  options: {
    /** Segments and tracks behind the growth rate, from the saved result (`growthCounts`). */
    readonly growthCounts?: GrowthCounts;
    /** The trust rules revision the saved result records (`trustRevision`). */
    readonly trustRevision?: number | null;
    /** The caller says what curation did in its own line. */
    readonly curationSaidElsewhere?: boolean;
    /** A viewer reply: the growth rate only; the event rate, its caveats and the movie are mt_summarize's. */
    readonly growthOnly?: boolean;
  } = {},
): ResultReply {
  const { summary, qc, counts } = document;
  const trust = qc.trust ?? null;
  const axes = calibrationAxes(document);
  const cometsOnly = qc.flags.some(flag => flag.code === COMET_CODE);
  const growth = growthAnswerLine(document, options.growthCounts, options.trustRevision);
  const lines = [growth.line];

  // What part of the field and whose detections: these change every number, so they follow line 1.
  const region = document.analysisInputs?.region ?? null;
  if (region !== null) {
    const shapes = region.nPolygons === null ? 'a region' : `${region.nPolygons} region shape${region.nPolygons === 1 ? '' : 's'}`;
    // Line 1 may already say "region of interest only"; the shapes and share stay in the result file.
    if (!/region of interest/u.test(growth.line)) {
      lines.push(`Region only: ${shapes}${region.fractionOfField === null ? '' : `, ${percent(region.fractionOfField)} of the field`}.`);
    }
  }
  const detections = document.analysisInputs?.detections ?? null;
  if (detections !== null) {
    lines.push(`Spots from ${detections.detectorName}, not mtrack's detector.`);
  }

  // The event rate, once, with its sensitivity to tracks that end at the image edge.
  const growthReason = trust === null ? '' : reasonWithoutCount(splitTrustLine(trust.growth_rate)?.reason ?? '');
  const shownCodes = new Set<string>();
  // Each caveat said, with its short name and the index of its line (0: line 1's clause).
  const said: Array<{ name: string; line: number }> = [];
  let eventsShown = false;
  if (options.growthOnly === true) {
    // The viewer shows the movie; mt_summarize gives the rest.
  } else if (dynamicsWithheldByCuration(document)) {
    const message = qc.flags.find(flag => flag.code === DYNAMICS_STALE_FLAG)?.message;
    lines.push(`Event rates withheld: ${typeof message === 'string' ? flagOpening(message).replace(/\.$/u, '').replace(/^\p{Lu}(?!\p{Lu})/u, first => first.toLowerCase()) : 'curation changed track geometry'}.`);
  } else {
    // A result written before trust was recorded prints its rate, as it always has, and says so.
    const events = trust?.event_rates ?? { status: 'usable' as const, line: '' };
    const name = cometsOnly || document.measurementContract?.markerMode === 'comet' ? 'Comet disappearance rate' : 'Event rates';
    if (valueAllowed(events.status) && axes.temporal) {
      const status = trust === null ? 'usability not recorded' : TRUST_STATUS_WORDS[events.status];
      if (cometsOnly) {
        const rate = summary['catastrophe_freq_per_min.unexplained_termination_rate'] ?? summary['catastrophe_freq_per_min.upper'];
        if (rate !== undefined) {
          const edge = summary['catastrophe_freq_per_min.excluding_border_terminations'];
          const ceiling = summary['dynamics.f_cat_max_observable_per_min'];
          // The unit is mt_track's, from the trust line Python wrote: "growth after a comet's fifth detection (1,062 endings)".
          const unit = cometRateUnit(events.line);
          // Two sentences of at most 20 words: the rate as mt_track prints it, then its two checks.
          lines.push(`Comet disappearance rate: ${oneDecimal(rate)} per min of ${unit.exposure}${unit.endings === null ? '' : ` (${unit.endings})`}; ${status}.`);
          // Then its caveats, each in a few words: only those the saved trust block stores (an older result
          // shows the edge rate as it always has). The full reasons stay in the result file's trust block.
          const stored = new Set((trust?.event_rates.caveats ?? []).map(caveat => caveat.code));
          const checks = [
            edge === undefined || (trust !== null && !stored.has(BORDER_CODE)) ? null : `${oneDecimal(edge)} without edge endings`,
            ceiling === undefined || rate <= 0 || !stored.has(CEILING_CODE) ? null
              : `measurable up to ${Number.isInteger(ceiling) ? ceiling : oneDecimal(ceiling)} per min`,
            'not a catastrophe frequency',
          ].filter((part): part is string => part !== null);
          lines.push(`${checks.join('; ').replace(/^\p{Ll}/u, first => first.toUpperCase())}.`);
          const at = lines.length - 1;
          if (checks.includes(`${oneDecimal(edge ?? 0)} without edge endings`)) said.push({ name: `${oneDecimal(edge!)} without edge endings`, line: at });
          if (checks.some(check => check.startsWith('measurable up to '))) said.push({ name: `ceiling ${Number.isInteger(ceiling) ? ceiling : oneDecimal(ceiling!)}/min`, line: at });
          said.push({ name: CAVEAT_SHORT_NAMES[COMET_CODE]!, line: at });
          shownCodes.add(BORDER_CODE);
          shownCodes.add(CEILING_CODE);
          shownCodes.add(COMET_CODE);
          eventsShown = true;
        }
      } else {
        const catastrophe = summary['catastrophe_freq_per_min.point'] ?? summary['catastrophe_freq_per_min'];
        const rescue = summary['rescue_freq_per_min.point'] ?? summary['rescue_freq_per_min'];
        if (catastrophe !== undefined) lines.push(`Catastrophe frequency: ${oneDecimal(catastrophe)} per min of growth, ${status}.`);
        if (rescue !== undefined) lines.push(`Rescue frequency: ${oneDecimal(rescue)} per min of shrinkage, ${status}.`);
        eventsShown = catastrophe !== undefined || rescue !== undefined;
      }
    } else if (!valueAllowed(events.status)) {
      const reason = reasonWithoutCount(splitTrustLine(events)?.reason ?? '');
      lines.push(growth.trackSpeedFirst
        ? `Withheld: growth rate, ${name.toLowerCase()}.`
        : reason !== '' && reason === growthReason
        ? `${name} ${TRUST_STATUS_WORDS[events.status]} for the same reason.`
        : `${name} ${TRUST_STATUS_WORDS[events.status]}${reason ? `: ${reason}` : ''}.`);
    }
  }
  const shrink = summary['shrink_rate_um_min.median'];
  const growthShown = growth.line.startsWith('Growth rate: ');
  // Labelled tips carry the shrinkage rate's own status; it follows the growth rate's.
  const shrinkTrust = trust?.shrinkage_rate;
  if (growthShown && axes.spatial && axes.temporal && shrink !== undefined
    && (shrinkTrust === undefined || valueAllowed(shrinkTrust.status))) {
    const n = summary['shrink_rate_um_min.n'];
    const status = shrinkTrust === undefined ? '' : `, ${TRUST_STATUS_WORDS[shrinkTrust.status]}`;
    lines.push(`Shrink rate: ${oneDecimal(shrink)} µm/min${n === undefined ? '' : ` (${n} segments)`}${status}.`);
  }

  // Each caveat once, for a number this reply shows, as its first clause; the rest stays in the result file.
  if (options.curationSaidElsewhere === true) CURATION_CODES.forEach(code => shownCodes.add(code));
  if (trust !== null) {
    const onLine = lineCaveatClause(trust.growth_rate).toLowerCase();
    const entries = [
      ...(growthShown ? trust.growth_rate.caveats : []),
      ...(eventsShown ? trust.event_rates.caveats : []),
    ];
    for (const caveat of entries) {
      const code = (caveat as { code?: unknown }).code;
      const key = typeof code === 'string' ? code : caveat.reason;
      if (shownCodes.has(key)) continue;
      shownCodes.add(key);
      // Each caveat in at most 8 words; Python's 9-word linking sentence is said in 5.
      const sentence = caveat.reason.replace(/\s+/gu, ' ').trim()
        .replace(/^The rate was not confirmed at other linking distances\.$/u, 'Unconfirmed at other linking distances.');
      const clause = caveatClause(sentence);
      const name = CAVEAT_SHORT_NAMES[key] ?? clause.replace(/\.$/u, '');
      // A caveat line 1 already gives as the growth rate's reason is not said again.
      if ((onLine !== '' && sentence.toLowerCase().includes(onLine))
        || growth.line.toLowerCase().includes(clause.replace(/\.$/u, '').toLowerCase())) {
        said.push({ name, line: 0 });
        continue;
      }
      lines.push(clause);
      said.push({ name, line: lines.length - 1 });
    }
  }
  // More than three caveats: one line of short names, in the order said, in place of their own lines and
  // line 1's clause. None is dropped or merged; the result file's trust block keeps each full sentence.
  if (trust !== null && said.length > MAX_SEPARATE_CAVEATS) {
    const own = new Set(said.map(entry => entry.line).filter(line => line > 0));
    const named = `Caveats: ${[...said.filter(entry => entry.line === 0), ...said.filter(entry => entry.line > 0)].map(entry => entry.name).join('; ')}.`;
    const kept: string[] = [];
    lines.forEach((line, index) => {
      if (index === 0) kept.push(said.some(entry => entry.line === 0) ? growthAnswerLine(document, options.growthCounts, options.trustRevision, '').line : line);
      else if (!own.has(index)) kept.push(line);
      else if (index === Math.min(...own)) kept.push(named);
    });
    if (own.size === 0) kept.push(named);
    lines.splice(0, lines.length, ...kept);
  }

  // A population too small or empty to describe.
  if (counts.nDetections === 0) {
    lines.push('The detector found no spots; nothing was measured.');
  } else if (counts.nTracksAnalysed === 0) {
    lines.push('Nothing measured: no track was long enough.');
  } else if (counts.nTracksAnalysed !== null && counts.nTracksAnalysed < 20
    && !qc.flags.some(flag => flag.code === 'few_tracks')) {
    // few_tracks puts the same point in the trust lines, in Python's words.
    lines.push(`Only ${counts.nTracksAnalysed} tracks: too few to compare conditions.`);
  }
  if (qc.flags.some(flag => flag.code === 'marker_mode_unrecorded')) {
    lines.push('Marker unrecorded: shrinkage and rescue may be missing.');
  }
  const provenance = document.thresholdProvenance;
  if (provenance !== undefined && (provenance.source?.startsWith('static_background') === true || provenance.note?.includes('NEVER FLATTENS') === true)) {
    lines.push('The detection count never levels off with threshold.');
  }

  // The assay's speed band and the movie's frames and calibration stay in the result file (qc, source).

  // One next step: the growth rate's, unless line 1 already says what to give.
  const step = trust?.growth_rate.next_step;
  // Line 1 already says "expected error unknown"; the step does not repeat it.
  const next = step && !growth.trackSpeedFirst
    ? appNextStep(step).replace(/; (?:its|the median's) expected error is unknown\.?$/u, '').replace(/\.?$/u, '.') : null;
  // A step line 1 already gives ("...; pool more cells or fields of view first.") is not said twice.
  if (next === null || growth.line.toLowerCase().includes(next.replace(/\.$/u, '').toLowerCase())) return { lines, next: null };
  return { lines, next: `${next[0]!.toUpperCase()}${next.slice(1)}` };
}

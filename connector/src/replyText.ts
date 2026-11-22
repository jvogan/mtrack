/**
 * Reply helpers for every tool but mt_track: the growth line in mt_track's
 * words, numbers at the precision mt_track prints, and plain caveats.
 *
 * mt_track's first line comes from Python (`mtrack.cli._short_reply`), which a
 * reply about a saved result never runs. `growthLine` builds the same line
 * from the stored trust block: "Growth rate: 19.8 µm/min ±4%, usable (1224
 * segments, 1147 tracks)." Change the two together. structuredContent keeps
 * every value these helpers shorten.
 */
import type { MtrackDocumentSummary, MtrackTrustStatus } from './contracts.js';
import { numbersAtOneDecimal, ROW_NAMES } from './trackReply.js';

const STATUS_WORDS: Readonly<Record<MtrackTrustStatus, string>> = {
  usable: 'usable',
  usable_with_caveats: 'usable with caveats',
  withheld: 'withheld',
  not_measured: 'not measured',
};

/** "usable with caveats" for usable_with_caveats; unknown codes lose their underscores. */
export function statusWords(status: string | null | undefined): string {
  if (typeof status !== 'string' || status === '') return 'status unknown';
  return STATUS_WORDS[status as MtrackTrustStatus] ?? status.replaceAll('_', ' ');
}

/** True for the two statuses whose value may be quoted. */
export function quotable(status: string | null | undefined): boolean {
  return status === 'usable' || status === 'usable_with_caveats';
}

type TrustEntry = {
  status: string;
  line: string;
  caveats?: ReadonlyArray<{ code: string; reason: string }>;
};

/** Inputs the simulation does not cover, so no expected error is stated (`mtrack.trust.UNCALIBRATED_GROWTH_CAVEATS`). */
const UNCALIBRATED_GROWTH_CAVEATS: ReadonlySet<string> = new Set([
  'labelled_tip_unvalidated',
  'drift_not_estimable',
  'z_projection_2d',
  'detection_quality_unassessed',
  'human_curated',
  'assistant_edits_unreviewed',
  'roi_restricted',
]);

/** Python's `_lower_first`: the first letter lowered unless the second is a capital too (an acronym). */
function lowerFirst(text: string): string {
  const isUpper = (char: string | undefined) => char !== undefined && char !== char.toLowerCase() && char === char.toUpperCase();
  return text.length > 1 && isUpper(text[0]) && !isUpper(text[1]) ? text[0]!.toLowerCase() + text.slice(1) : text;
}

/**
 * `(value phrase, reason)` of a stored trust line, as `_split_trust_line`
 * splits it: "Name status: value; reason." or "Name status: reason.". The
 * value phrase is null for a withheld or unmeasured quantity; null when the
 * line has another shape.
 */
export function splitTrustLine(entry: TrustEntry): { phrase: string | null; reason: string } | null {
  const words = statusWords(entry.status);
  const at = entry.line.indexOf(` ${words}: `);
  if (at <= 0) return null;
  let rest = entry.line.slice(at + words.length + 3).trim();
  if (rest.endsWith('.')) rest = rest.slice(0, -1);
  if (rest === '') return null;
  if (quotable(entry.status)) {
    const split = rest.indexOf('; ');
    if (split < 0) return entry.status === 'usable' ? { phrase: rest, reason: '' } : null;
    return { phrase: rest.slice(0, split), reason: rest.slice(split + 2) };
  }
  return { phrase: null, reason: rest };
}

/** A trust reason without its "(+1 more reason)" count, which points at text the reply does not print. */
export function reasonWithoutCount(reason: string): string {
  return reason.replace(/\s*\(\+\d+ more (?:reasons?|caveats?)\)$/u, '').replace(/\.$/u, '');
}

/**
 * The expected error line 1 states, as `mtrack.trust.stated_error_percent`
 * decides it: none when a growth caveat names an input the simulation does not
 * cover (a region of interest, a z-projection, a curated result), otherwise
 * the figure the trust line states.
 */
export function statedErrorPercent(entry: TrustEntry): string | undefined {
  if ((entry.caveats ?? []).some(caveat => UNCALIBRATED_GROWTH_CAVEATS.has(caveat.code))) return undefined;
  return /expected error about ±(\d+(?:\.\d+)?)%/u.exec(entry.line)?.[1];
}

/**
 * The caveat clause mt_track puts on line 1 of a usable-with-caveats quantity,
 * as `mtrack.cli._line_caveat` picks it: the first caveat's reason up to its
 * first "; " (the caveat without its advice), when the trust line prints that
 * reason; otherwise the trust line's last clause. '' over 20 words.
 */
export function lineCaveatClause(entry: TrustEntry): string {
  if (entry.status !== 'usable_with_caveats') return '';
  const reason = splitTrustLine(entry)?.reason ?? '';
  if (reason === '') return '';
  const first = entry.caveats?.[0]?.reason;
  const printed = first === undefined ? '' : lowerFirst(first.trim().replace(/\.+$/u, ''));
  const clause = printed !== '' && reason.includes(printed)
    ? printed.split('; ')[0] ?? ''
    : reason.split(' (+')[0]!.split('; ').pop() ?? '';
  return wordCount(clause) <= 20 ? clause : '';
}

/**
 * `value` at `digits` decimals as Python's format prints it: an exact tie goes
 * to the even digit (19.25 -> "19.2"), where toFixed takes the larger one.
 */
export function fixedHalfEven(value: number, digits: number): string {
  const rounded = value.toFixed(digits);
  if (!Number.isFinite(value)) return rounded;
  // The double's exact decimal expansion shows whether it lies on a tie.
  const exact = value.toFixed(Math.min(100, digits + 60));
  const cut = exact.indexOf('.') + digits + (digits > 0 ? 1 : 0);
  if (!/^50*$/u.test(exact.slice(cut + (digits > 0 ? 0 : 1)))) return rounded;
  const truncated = exact.slice(0, cut);
  const last = Number(truncated.replace(/\D/gu, '').slice(-1));
  return last % 2 === 0 ? truncated : rounded;
}

/** One decimal, as mt_track prints a rate. */
export function oneDecimal(value: number): string {
  return fixedHalfEven(value, 1);
}

/** One decimal at 1 and above, two below 1: 19.78 -> 19.8, 0.071 -> 0.07, 7 -> 7. */
export function shortNumber(value: number): string {
  if (!Number.isFinite(value)) return String(value);
  if (Number.isInteger(value)) return String(value);
  return fixedHalfEven(value, Math.abs(value) >= 1 ? 1 : 2);
}

/** Every number in a text with two or more decimals at one decimal (two below 1): "8.00 s" -> "8.0 s"; p values keep theirs. */
export function shortNumbers(text: string): string {
  return text.replace(/(\bp [=<]? ?)?([+-]?)\b(\d+\.\d{2,})\b/gu, (match, p: string | undefined, sign: string, number: string) => (
    p ? match : `${sign}${Math.abs(Number(number)) >= 1 ? Number(number).toFixed(1) : Number(number).toFixed(2)}`
  ));
}

/** Whitespace-separated words, the count the word budgets use. */
export function wordCount(text: string): number {
  return (text.match(/\S+/gu) ?? []).length;
}

/** "(1224 segments, 1147 tracks)", "(1224 segments)", or ''. */
export function countsPhrase(segments: number | string | null | undefined, tracks: number | string | null | undefined, total?: number | string | null): string {
  const has = (value: unknown) => value !== null && value !== undefined && value !== '';
  // mt_track's words: "(1224 segments in 1147 of 1373 tracks)" when the analysed total is known.
  if (has(segments) && has(tracks)) return has(total) ? `(${segments} segments in ${tracks} of ${total} tracks)` : `(${segments} segments, ${tracks} tracks)`;
  if (has(segments)) return `(${segments} segments)`;
  return '';
}

/** Segments and tracks behind the growth rate, from the saved result (the projected summary drops them when the rate is withheld). */
export type GrowthCounts = { segments: number; tracks: number; total?: number } | null;

export function growthCounts(result: unknown): GrowthCounts {
  const summary = (result as { summary?: unknown } | null)?.summary as Record<string, unknown> | undefined;
  const record = summary?.['growth_rate_um_min'] as Record<string, unknown> | undefined;
  const segments = record?.['n'];
  const tracks = record?.['n_tracks_contributing'];
  // The analysed tracks, as mt_track's line 1 gives them, when more than contribute.
  const total = summary?.['n_tracks_analysed'];
  if (!Number.isInteger(segments) || !Number.isInteger(tracks)) return null;
  return Number.isInteger(total) && (total as number) > (tracks as number)
    ? { segments: segments as number, tracks: tracks as number, total: total as number }
    : { segments: segments as number, tracks: tracks as number };
}

/**
 * mt_track's line 1, "Growth rate: 19.8 µm/min ±4%, usable (1224 segments,
 * 1147 tracks).", from a stored growth trust entry, the way `_short_reply`
 * builds it: the expected error unless a caveat names an input the simulation
 * does not cover, and for usable_with_caveats the caveat clause of
 * `lineCaveatClause` unless `caveat` gives a plainer one. A withheld or
 * unmeasured rate keeps its reason and shows no value. `label` replaces
 * "Growth rate"; `median` replaces the median the line states, and null
 * prints no value. `revision` is the trust rules revision a saved entry was
 * written under (null when the result records none); leave it out for an
 * entry the current rules just wrote.
 */
export function growthLine(
  entry: TrustEntry,
  options: { label?: string; caveat?: string; median?: number | null; segments?: number | string | null; tracks?: number | string | null; total?: number | string | null; revision?: number | null } = {},
): string {
  const label = options.label ?? 'Growth rate';
  const parts = splitTrustLine(entry);
  // The track count can be a simple count or a count of contributing tracks out of the
  // total.
  const stated = /\b(\d+) segments in (\d+)(?: of (\d+))? tracks\b/u.exec(parts?.phrase ?? '');
  const counts = countsPhrase(options.segments ?? stated?.[1], options.tracks ?? stated?.[2], options.total ?? (options.tracks === undefined ? stated?.[3] : undefined));
  // A median read from the line prints at one decimal too: an older line's "14.87" reads "14.9".
  const statedMedian = /\bmedian (\d+(?:\.\d+)?) µm\/min/u.exec(parts?.phrase ?? '')?.[1];
  const median = options.median === null ? undefined
    : options.median !== undefined ? oneDecimal(options.median)
    : statedMedian === undefined ? undefined : oneDecimal(Number(statedMedian));
  if (quotable(entry.status) && median !== undefined) {
    const error = statedErrorPercent(entry);
    let first = `${label}: ${median} µm/min${error === undefined ? '' : ` ±${error}%`}, ${statusWords(entry.status)}`;
    if (counts) first += ` ${counts}`;
    const clause = entry.status === 'usable_with_caveats' ? options.caveat ?? lineCaveatClause(entry) : '';
    if (clause !== '') first += `; ${clause.replace(/\.$/u, '')}`;
    // Say the error is unknown, unless the caveat on the line says so. Rules
    // before revision 8 stated no error on any line, so an older entry's
    // silence says nothing about it (Python reassesses such a result).
    const uncovered = (entry.caveats ?? []).some(caveat => UNCALIBRATED_GROWTH_CAVEATS.has(caveat.code));
    const statesErrors = options.revision === undefined || (options.revision !== null && options.revision >= 8);
    if (error === undefined && !first.includes('error') && (uncovered || statesErrors)) first += '; expected error unknown';
    return `${first}.`;
  }
  const reason = parts !== null && parts.phrase === null ? parts.reason : '';
  return `${label} ${statusWords(entry.status)}${counts ? ` ${counts}` : ''}${reason ? `: ${reason}` : ''}.`;
}

/** The trust rules revision a saved result records (`qc.trust_rules_revision`), or null. */
export function trustRevision(result: unknown): number | null {
  const qc = (result as { qc?: unknown } | null)?.qc as Record<string, unknown> | undefined;
  const revision = qc?.['trust_rules_revision'];
  return Number.isInteger(revision) ? revision as number : null;
}

/** True when the result establishes both calibration axes. */
export function calibrated(document: MtrackDocumentSummary): boolean {
  const { source, qc } = document;
  return source.pixelSizeUm !== null && source.frameIntervalS !== null
    && source.calibrationSource !== 'assumed' && !qc.flags.some(flag => flag.code === 'no_calibration');
}

/**
 * Line 1 of a reply about a saved result: `growthLine` with the median and
 * counts the result records; the px/frame track speed and what to give when
 * calibration is missing. `counts` defaults to the projected summary's;
 * `revision` is the result's `trustRevision`; `caveat` replaces the caveat
 * clause of a usable-with-caveats rate ('' prints none).
 */
export function growthAnswerLine(document: MtrackDocumentSummary, counts?: GrowthCounts, revision?: number | null, caveat?: string): { line: string; trackSpeedFirst: boolean } {
  const summary = document.summary;
  const growth = document.qc.trust?.growth_rate;
  const median = summary['growth_rate_um_min.median'];
  const own: GrowthCounts = Number.isInteger(summary['growth_rate_um_min.n']) && Number.isInteger(summary['growth_rate_um_min.n_tracks_contributing'])
    ? { segments: summary['growth_rate_um_min.n']!, tracks: summary['growth_rate_um_min.n_tracks_contributing']! }
    : null;
  const analysed = document.counts.nTracksAnalysed;
  const recorded = counts ?? (own !== null && analysed !== null && analysed > own.tracks ? { ...own, total: analysed } : own);
  const count = recorded === null ? '' : ` ${countsPhrase(recorded.segments, recorded.tracks, recorded.total)}`;
  if (growth === undefined || growth === null) {
    // A result written before mtrack recorded trust.
    return {
      line: median === undefined
        ? 'Growth rate: not in this result, which predates the usability checks.'
        : `Growth rate: ${oneDecimal(median)} µm/min${count}; this result predates the usability checks, so read its quality flags before quoting it.`,
      trackSpeedFirst: false,
    };
  }
  const usable = quotable(growth.status);
  if (usable && median !== undefined && Number.isFinite(median) && calibrated(document)) {
    return {
      line: growthLine(growth, { median, segments: recorded?.segments ?? null, tracks: recorded?.tracks ?? null, total: recorded?.total ?? null, ...(revision === undefined ? {} : { revision }), ...(caveat === undefined ? {} : { caveat }) }),
      trackSpeedFirst: false,
    };
  }
  const speed = summary['track_speed_px_per_frame.median'];
  if (!calibrated(document) && speed !== undefined && Number.isFinite(speed)) {
    const missing = [
      ...(document.source.pixelSizeUm === null || document.source.pixelSizeCalibrationSource === 'assumed' ? [['pixel size', 'the pixel size in µm']] : []),
      ...(document.source.frameIntervalS === null || document.source.frameIntervalCalibrationSource === 'assumed' ? [['frame interval', 'the frame interval in s']] : []),
    ];
    const tracks = summary['track_speed_px_per_frame.n_tracks'];
    return {
      line: `Track speed: ${oneDecimal(speed)} px/frame (${tracks ?? 0} tracks); `
        + `${missing.map(([name]) => name).join(' and ') || 'calibration'} unknown: give ${missing.map(([, words]) => words).join(' and ') || 'the pixel size in µm and the frame interval in s'} for µm/min.`,
      trackSpeedFirst: true,
    };
  }
  return {
    line: growthLine(growth, { median: null, segments: recorded?.segments ?? null, tracks: recorded?.tracks ?? null, total: recorded?.total ?? null }),
    trackSpeedFirst: false,
  };
}

/** A flag message's first sentence, without a trailing "[flag_code]". */
export function plainFlag(message: string): string {
  return message.replace(/\s*\[[a-z][a-z0-9_]*\]\s*$/u, '').trim();
}

/** Replace internal field names and paths with reader-facing text. */
export function plainWords(text: string): string {
  return text
    .replace(/\s*\[[a-z][a-z0-9_]*\]/gu, '')
    .replace(/\bback-gap reappearances?\b/gu, 'reappearances after a gap')
    .replace(/\bbackgap-linked-reappearance\b/gu, 'reappearance after a gap');
}

/** What `comparisonText` reads from one comparison row of `mtrack table`. */
type ComparisonRow = {
  readonly reference: string;
  readonly means_um_min?: readonly [number, number] | null;
  readonly difference_um_min?: number | null;
  readonly difference_pct?: number | null;
  readonly ci95_um_min?: readonly [number, number] | null;
  readonly headline?: string;
  readonly text: string;
};

/**
 * A comparison as Python words it, with its means, difference and interval at
 * one decimal. The numbers come from the row's fields, never from the words,
 * so a group label, a date or a pixel size in the text keeps every digit.
 * The name and the reference are split at the one " against <reference> "
 * that the reference mean and " µm/min: " follow, so a label that holds
 * " against <reference> " keeps its whole name. Python's text comes back
 * unchanged when a number is missing, that split is not found exactly once,
 * its number is not the reference mean at two decimals, or the headline has
 * another shape.
 */
export function comparisonText(row: ComparisonRow): string {
  const { reference, means_um_min: means, difference_um_min: difference, difference_pct: pct, ci95_um_min: ci, headline, text } = row;
  if (!means || typeof difference !== 'number' || !headline || !text.startsWith(headline)) return text;
  // "<name> <mean> against <reference> <mean> µm/min: <d> µm/min[ (<p>%)][, 95% CI <lo> to <hi> µm/min]<rest>"
  const escaped = reference.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
  const separators = [...headline.matchAll(new RegExp(` against ${escaped} (-?\\d+(?:\\.\\d+)?) µm/min: `, 'gu'))];
  if (separators.length !== 1) return text;
  const separator = separators[0]!;
  const separatorAt = separator.index ?? -1;
  if (separatorAt < 0 || separator[1] !== fixedHalfEven(means[0], 2)) return text;
  const name = /^(.+) -?\d+(?:\.\d+)?$/u.exec(headline.slice(0, separatorAt))?.[1];
  const differenceEnd = headline.indexOf(' µm/min', separatorAt + separator[0].length);
  if (name === undefined || differenceEnd < 0) return text;
  const signed = (value: number) => `${value > 0 ? '+' : ''}${oneDecimal(value)}`;
  let out = `${name} ${oneDecimal(means[1])} against ${reference} ${oneDecimal(means[0])} µm/min: ${signed(difference)} µm/min`;
  let at = differenceEnd + ' µm/min'.length;
  const pctEnd = headline.startsWith(' (', at) ? headline.indexOf('%)', at) : -1;
  if (typeof pct === 'number' && pctEnd > 0) {
    out += ` (${signed(pct)}%)`;
    at = pctEnd + 2;
  }
  if (ci && headline.startsWith(', 95% CI ', at)) {
    const ciEnd = headline.indexOf(' µm/min', at);
    if (ciEnd < 0) return text;
    out += `, 95% CI ${signed(ci[0])} to ${signed(ci[1])} µm/min`;
    at = ciEnd + ' µm/min'.length;
  }
  return out + headline.slice(at) + text.slice(headline.length);
}

/**
 * mt_track_many's comparison as two short lines: the difference, then the
 * two means it is taken between. Python's sentences after the first follow
 * unchanged. Text in another shape keeps the one-line form.
 *   "Growth rate, Taxol against DMSO: -3.5 µm/min (-16.9%), 95% CI -6.3 to -0.7 µm/min."
 *   "Means of movie medians: Taxol 17.2, DMSO 20.7 µm/min."
 */
export function batchComparisonLines(comparison: string): string[] {
  const [head = '', ...rest] = comparison.split('\n');
  const match = /^(.+?) (-?\d+(?:\.\d+)?) against (.+?) (-?\d+(?:\.\d+)?) µm\/min: ([+-]?\d.*)\.$/u.exec(head);
  if (match === null) return [`Growth rate (mean of movie medians), ${comparison}`];
  const [, name, mean, reference, referenceMean, difference] = match;
  return [
    `Growth rate, ${name} against ${reference}: ${difference}.`,
    `Means of movie medians: ${name} ${mean}, ${reference} ${referenceMean} µm/min.`,
    ...rest,
  ];
}

/** An older table's unit for the comet disappearance rate, in words. */
function replyWords(line: string): string {
  return line.replaceAll('per min growth', 'per min of growth');
}

/**
 * The biology table Python prints for mtrack table ("Measurement  DMSO  Taxol  Taxol - DMSO" and one row per
 * quantity), as reply lines: one line per row that is shown, at mt_track's precision. With two or more groups a
 * row whose every comparison reads "not compared" is named in `notCompared` instead of shown. Growth speed is
 * left out: the movie lines and the comparison carry it.
 */
export function biologyReply(table: readonly string[], groupCount?: number): { lines: string[]; notCompared: string[]; shown: number } {
  const header = table.findIndex(line => /^Measurement\s{2,}/u.test(line));
  if (header < 0) return { lines: table.filter(line => line.trim() !== ''), notCompared: [], shown: 0 };
  const split = (line: string) => line.trim().split(/\s{2,}/u);
  const head = split(table[header]!);
  const nGroups = Math.max(1, Math.min(groupCount ?? head.length - 1, head.length - 1));
  const groups = head.slice(1, 1 + nGroups);
  const rows: string[][] = [];
  let index = header + 1;
  for (; index < table.length; index += 1) {
    const cells = split(table[index]!);
    if (cells.length < 2 || /^Not compared\b/u.test(cells[0]!)) break;
    rows.push(cells);
  }
  const compared = nGroups > 1;
  const lines: string[] = [];
  const notCompared: string[] = [];
  const shownLabels: string[] = [];
  for (const [label, ...cells] of rows) {
    if (label === undefined || label === 'Growth speed') continue;
    const values = cells.slice(0, nGroups);
    const comparison = cells.slice(nGroups);
    if (compared && comparison.length > 0 && comparison.every(cell => /^not compared\b/u.test(cell))) {
      // "Growth direction R" keeps its capital R.
      const name = ROW_NAMES[label] ?? label;
      notCompared.push(`${name[0]!.toLowerCase()}${name.slice(1)}`);
      continue;
    }
    // Each value cell is shortened alone, so a group label keeps every digit ("nocodazole 0.05 µM").
    const shown = values.map((value, at) => `${compared ? `${groups[at] ?? `group ${at + 1}`} ` : ''}${replyWords(shortNumbers(value))}`).join(', ');
    // A difference and its interval at one decimal: "+0.0 points, 95% CI -10.0 to +10.1".
    // The row's name and unit are mt_track's: "Comet disappearance rate", "per min of growth after a comet's fifth detection".
    lines.push(`${ROW_NAMES[label] ?? label}: ${shown}${comparison.length ? `; difference ${replyWords(numbersAtOneDecimal(comparison.join('; ')))}` : ''}.`);
    shownLabels.push(label);
  }
  // A status line ("Comet density usable with caveats: ...") qualifies its row, so it follows only a shown row;
  // any other line after the table (a withheld or unmeasured row named with its reason) is kept.
  for (const line of table.slice(index)) {
    if (line.trim() === '' || /^Not compared: /u.test(line)) continue;
    const owner = rows.find(([label]) => label !== undefined && line.startsWith(`${label} `))?.[0];
    if (owner === undefined || shownLabels.includes(owner)) {
      const name = owner === undefined ? undefined : ROW_NAMES[owner];
      // Python's sentence keeps its digits: it can name a group, a date or a pixel size.
      lines.push(replyWords(name === undefined ? line.trim() : name + line.trim().slice(owner!.length)));
    }
  }
  return { lines, notCompared, shown: shownLabels.length };
}

/**
 * The biology block of mt_stats_table's reply: a heading, then the rows. When
 * every row counts the same movies ("8.0 s (1)."), the heading says the count
 * once and the rows drop it.
 */
export function biologyBlock(biology: { lines: readonly string[]; shown: number }): string[] {
  const rows = biology.lines.slice(0, biology.shown);
  const counts = new Set(rows.map(line => / \((\d+)\)\.$/u.exec(line)?.[1] ?? null));
  const shared = rows.length > 0 && counts.size === 1 && !counts.has(null) ? [...counts][0]! : null;
  const heading = shared === null ? 'Mean of movie values (movies in brackets):' : shared === '1' ? 'Values for this movie:' : `Mean of movie values (${shared} movies):`;
  const body = shared === null ? [...biology.lines] : [...rows.map(line => line.replace(/ \(\d+\)\.$/u, '.')), ...biology.lines.slice(biology.shown)];
  return [...(biology.shown > 0 ? [heading] : []), ...body];
}

/**
 * Command-line flags whose tool argument is not the flag's own name with
 * underscores. Every other flag maps by that rule: --pixel-size-um is
 * pixel_size_um.
 */
const FLAG_ARGUMENTS: Readonly<Record<string, string>> = {
  csv: 'csv_prefix',
  detections: 'detections_path',
  'dynamics-projection': 'projection',
  frames: 'first_frame and last_frame',
  'no-detections': 'omit_detections',
  output: 'output_path',
  'viewer-bundle': 'viewer_bundle_path',
  truth: 'truth_path',
  movie: 'movie_path',
  'out-dir': 'output_dir',
};

/**
 * A word after a flag that is its value: a number, axis letters, a quoted
 * string, a path, a snake_case name, or one of the one-word choices the
 * tools take (z max, method steerable, projection pca, ...).
 */
const FLAG_VALUE = /^(?:-?\d+(?:\.\d+)?(?:,-?\d+(?:\.\d+)?)*|[A-Z]{2,8}|"[^"]*"|'[^']*'|\/\S+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+|max|mean|middle|dog|log|steerable|comet|centroid|tip|auto|pca|net|trackpy|gaussian|tophat|none|unknown|lattice|plus|minus|best|all|line|track)$/u;

/**
 * A refusal in the tool's own terms: each command-line flag Python names
 * ("pass --axes TYXC") becomes the argument an assistant sets
 * ("pass axes="TYXC""). Numbers stay bare; other values are quoted.
 */
export function toolArguments(text: string): string {
  return text.replace(/(?<![\w-])--([a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?:([ =])(\S+))?/gu, (_match, flag: string, gap?: string, word?: string) => {
    const name = FLAG_ARGUMENTS[flag] ?? flag.replaceAll('-', '_');
    if (word === undefined) return name;
    const trail = /[.,;:)]+$/u.exec(word)?.[0] ?? '';
    const value = word.slice(0, word.length - trail.length);
    if (!FLAG_VALUE.test(value)) return `${name}${gap}${word}`;
    const shown = /^-?\d/u.test(value) || /^["']/u.test(value) ? value : JSON.stringify(value);
    return `${name}=${shown}${trail}`;
  });
}

/**
 * A reply with more than this many caveats names them on one "Caveats:" line,
 * each by its short name below; the result file the reply lists keeps each
 * caveat's full sentence in its trust block. Three or fewer keep their own lines.
 */
export const MAX_SEPARATE_CAVEATS = 3;

/**
 * The short name of each caveat code mtrack.trust writes, at most 4 words.
 * The comet edge and ceiling caveats print their numbers instead when the
 * result has them ("7.1 without edge endings", "ceiling 15/min").
 */
export const CAVEAT_SHORT_NAMES: Readonly<Record<string, string>> = {
  assistant_edits_unreviewed: 'assistant edits unreviewed',
  border_censoring_informative: 'edge endings change rate',
  catastrophe_bracket_inverted: 'event bracket inverted',
  catastrophe_near_sampling_ceiling: 'near sampling ceiling',
  catastrophe_sampling_collapse: 'events undersampled',
  detection_count_threshold_dependent: 'spot count threshold-dependent',
  detection_quality_unassessed: 'detection quality unassessed',
  drift_not_estimable: 'drift unchecked',
  drift_uncorrected: 'drift uncorrected',
  few_tracks: 'few tracks',
  frame_interval_out_of_range: 'frame interval unusual',
  frame_interval_unknown: 'frame interval unknown',
  growth_rate_error_uncalibrated: 'error not simulated',
  growth_rate_linking_unmeasured: 'linking distance untested',
  growth_rate_setting_sensitive: 'settings change rate',
  human_curated: 'tracks edited',
  implausible_speed: 'implausible speeds',
  labelled_tip_mode_asserted: 'tip marker unverified',
  labelled_tip_unvalidated: 'tip marker unvalidated',
  linking_external: 'links from elsewhere',
  linking_gate_truncates_growth: 'linking distance cuts growth',
  linking_gate_unverified: 'linking distance unverified',
  low_snr: 'low signal to noise',
  many_interpolated_points: 'many gap-filled points',
  motion_explained_by_drift: 'motion may be drift',
  noise_dominated_tracking: 'noise-dominated tracks',
  pixel_size_out_of_range: 'pixel size unusual',
  pixel_size_unknown: 'pixel size unknown',
  qc_not_run: 'checks not run',
  roi_few_endings: 'few endings in region',
  roi_restricted: 'region of interest only',
  segments_from_comets: 'not catastrophe frequency',
  tracks_not_directed: 'tracks not directed',
  z_plane_2d: 'one z plane',
  z_plane_endings: 'plane exits end tracks',
  z_projection_2d: 'z projection',
  z_scan_time: 'z scan time uncertain',
};

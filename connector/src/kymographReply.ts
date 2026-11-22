/**
 * The mt_kymograph reply: what was measured, where every line runs, and how
 * to move a line. Every number is read from the record Python wrote
 * (auto_measurements.rois, .pooled, .lines, .track_choice); nothing is
 * recomputed here.
 */
import type { KymographRecord } from './kymograph-document.js';

type Auto = NonNullable<KymographRecord['auto_measurements']>;
type Line = NonNullable<Auto['lines']>[number];
type LeftOut = NonNullable<Auto['pooled']['left_out']>;

const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;
/** Three significant figures, as the page's fmtSig spells them: 0.0678, 1.23. */
function sig3(value: number): string {
  if (value === 0) return '0';
  const magnitude = Math.abs(value);
  if (magnitude < 1e-3 || magnitude >= 1e6) return value.toExponential(2);
  return value.toFixed(Math.min(Math.max(0, 2 - Math.floor(Math.log10(magnitude))), 6));
}

/** A speed as the page prints it: per minute to one decimal (8.3), per frame to three significant figures (0.0678). */
export const rateText = (value: number | null | undefined, unit: string): string => (
  value === null || value === undefined ? '—' : /\/min$/u.test(unit) ? value.toFixed(1) : sig3(value)
);
const whole = (value: number): string => String(Math.round(value));

/** "over 400" when Python kept only the strongest streaks of a line (kymo_auto CAP_REASON), else the count found. */
function foundWords(found: number, reason: string | null | undefined): string {
  const cap = /^over (\d+) streaks traced\b/u.exec(reason ?? '')?.[1];
  return cap === undefined ? plural(found, 'streak') : `over ${cap} streaks`;
}

/** "16 too faint, 4 speed too uncertain" */
export function leftOutWords(rows: LeftOut | undefined): string {
  return (rows ?? []).map(row => `${row.n} ${row.reason}`).join(', ');
}

/** "30 µm up from the cell body" and the like, from the line's own fields. */
function course(line: Line): string {
  const length = line.length_um !== null ? `${whole(line.length_um)} µm` : `${whole(line.length_px)} px`;
  if (line.start_from_cell_body_um === null) return `${length} ${line.heading}`;
  if (!line.outward) return `${length} ${line.heading}, toward the cell body`;
  if (line.start_at_cell_body) return `from the cell body, ${length} ${line.heading}`;
  return `${length} ${line.heading}, starting ${whole(line.start_from_cell_body_um)} µm from the cell body`;
}

/** One row per line: letter, ends, course, comets along it, streaks. */
export function kymographLineRows(record: KymographRecord): string[] {
  const auto = record.auto_measurements;
  if (auto?.lines === undefined) return [];
  const rows = new Map(auto.rois.map(row => [row.roi_id, row]));
  return auto.lines.map(line => {
    const parts = [
      // A person reads x then y; lines_yx takes [y, x] (KYMOGRAPH_NEXT says so).
      `${line.letter}  x ${whole(line.start_yx[1])}, y ${whole(line.start_yx[0])} → `
        + `x ${whole(line.end_yx[1])}, y ${whole(line.end_yx[0])}`,
      course(line),
    ];
    if (line.tracks_along !== null) {
      const forward = line.tracks_start_to_end ?? 0;
      parts.push(line.outward
        ? `${plural(line.tracks_along, 'tracked comet')} along it, ${forward} away from the cell body`
        : `${plural(line.tracks_along, 'tracked comet')} along it, ${forward} start to end`);
    }
    // A drawn line that stops at the picture's edge says so here; automatic
    // lines say it in the "Longest first" lines below the rows.
    if (line.method !== 'comet_traffic' && line.method !== 'image_ridge' && endKind(record, line) === 'edge') {
      parts.push(END_WORDS.edge[0]);
    }
    const row = rows.get(line.roi_id);
    // With one line the first line of the reply already gives its count,
    // unless Python kept only that line's strongest streaks.
    const capped = /^over \d+ streaks traced\b/u.test(row?.reason ?? '');
    if ((auto.lines!.length > 1 || capped) && row?.n_found !== undefined && row.n_measured !== undefined) {
      parts.push(`${row.n_measured} of ${foundWords(row.n_found, row.reason)} measured`);
    }
    return parts.join(' · ');
  });
}

/** A far end this close to the picture's edge (3 µm, or 20 px uncalibrated) reaches it: the process may go on beyond. */
const EDGE_UM = 3;
const EDGE_PX = 20;

/** How a line's far end lies: at the picture edge, where its comets stop, where the ridge fades; null without the picture's size. */
function endKind(record: KymographRecord, line: Line): 'edge' | 'comets' | 'ridge' | null {
  // Optional here: a record read without its picture has no size.
  const size: { width_px: number; height_px: number } | undefined = record.projection;
  if (size === undefined) return null;
  const [y, x] = line.end_yx;
  const gap = Math.min(y, x, size.height_px - 1 - y, size.width_px - 1 - x);
  const umPerPx = line.length_um !== null && line.length_px > 0 ? line.length_um / line.length_px : null;
  if (umPerPx !== null ? gap * umPerPx <= EDGE_UM : gap <= EDGE_PX) return 'edge';
  return line.method === 'comet_traffic' ? 'comets' : line.method === 'image_ridge' ? 'ridge' : null;
}

const END_WORDS = {
  edge: ['reaches the picture edge', 'reach the picture edge'],
  comets: ['ends where its comets stop', 'end where their comets stop'],
  ridge: ['ends where its bright ridge fades', 'end where their bright ridges fade'],
} as const;

/** "D, B and A": letters as a person lists them. */
const listed = (letters: string[]): string => (letters.length === 1
  ? letters[0]!
  : `${letters.slice(0, -1).join(', ')} and ${letters.at(-1)!}`);

/**
 * The automatic lines, longest first, and how each ends, for "the longest
 * process": "Longest first: D 37, B 32, A 30 µm." then "D and B reach the
 * picture edge." Null unless mtrack placed the lines.
 */
export function kymographLengths(record: KymographRecord): string[] | null {
  const lines = (record.auto_measurements?.lines ?? [])
    .filter(line => line.method === 'comet_traffic' || line.method === 'image_ridge');
  if (lines.length === 0) return null;
  const um = lines.every(line => line.length_um !== null);
  const size = (line: Line): number => (um ? line.length_um! : line.length_px);
  const sorted = [...lines].sort((a, b) => size(b) - size(a));
  const out = [`Longest first: ${sorted.map(line => `${line.letter} ${whole(size(line))}`).join(', ')} ${um ? 'µm' : 'px'}.`];
  for (const kind of ['edge', 'comets', 'ridge'] as const) {
    const letters = sorted.filter(line => endKind(record, line) === kind).map(line => line.letter);
    if (letters.length > 0) out.push(`${listed(letters)} ${END_WORDS[kind][letters.length === 1 ? 0 : 1]}.`);
  }
  return out;
}

/** The answer line: streaks measured, the median, and how many were seen but not measured (the reasons: kymographNotMeasured). */
export function kymographLead(record: KymographRecord, mode: 'line' | 'track' | 'auto'): string {
  const auto = record.auto_measurements;
  const n = record.rois.length;
  const lines = auto?.lines ?? [];
  let subject: string;
  if (mode === 'track') {
    const ids = record.rois.map(roi => roi.source_track_id).filter((id): id is number => id !== null);
    subject = ids.length === 1 ? `Track ${ids[0]}` : `Tracks ${ids.join(', ')}`;
    // mtrack picked the track: say so in the same line.
    if (auto?.track_choice !== undefined) subject += ', the longest straight moving track';
  } else if (mode === 'auto') {
    const traffic = lines.some(line => line.method === 'comet_traffic');
    subject = n === 1
      ? `Line A, along the ${traffic ? 'busiest comet route' : 'brightest ridge'}`
      : `${n} lines, along the ${traffic ? 'busiest comet routes' : 'brightest ridges'}`;
  } else {
    const name = record.rois[0]?.mark_name;
    const shortName = name !== undefined && /^[A-Za-z][A-Za-z0-9_-]{0,15}$/u.test(name) ? name : 'A';
    subject = n === 1 ? `Line ${shortName}` : `Lines A–${String.fromCharCode(64 + n)}`;
  }
  if (auto === undefined) return `${subject}: not measured yet; mark streaks on the page listed under Files.`;
  const pooled = auto.pooled;
  const measured = pooled.n_measured ?? pooled.n_segments;
  const leftOut = pooled.n_left_out ?? 0;
  const rest = leftOut > 0 ? `; ${leftOut} more found, not measured` : '';
  if (measured === 0) {
    return leftOut > 0 ? `${subject}: no streak measured; ${leftOut} found, not measured.` : `${subject}: no streak found.`;
  }
  if (measured < MIN_STREAKS_FOR_RATE) {
    // No median: the speeds themselves, then that they are too few.
    const rates = measuredRates(record);
    const few = (speeds: string | null): string => `${subject}: ${plural(measured, 'streak')} measured`
      + `${speeds === null ? '' : `, ${speeds} ${pooled.unit}`}. Too few for a rate${rest}.`;
    const listed = few(rates === null ? null : rateList(rates, pooled.unit));
    // The answer line stays within 22 words; a long subject gets the range.
    return rates === null || words(listed) <= 22 ? listed : few(rateRange(rates, pooled.unit));
  }
  return `${subject}: ${plural(measured, 'streak')} measured, median ${rateText(pooled.median, pooled.unit)} ${pooled.unit}`
    + ` (IQR ${rateText(pooled.q1, pooled.unit)}–${rateText(pooled.q3, pooled.unit)})${rest}.`;
}

/**
 * Fewer measured streaks than this give no median. Comets in one cell
 * differ (SD 5.7 at 19.8 µm/min on the control neuron), so a median of
 * 5 or more is within 25% of the truth about 9 times in 10 (docs/VALIDATION.md).
 */
export const MIN_STREAKS_FOR_RATE = 5;

const words = (text: string): number => text.split(/\s+/u).filter(Boolean).length;

/** The measured streaks' speeds, slowest first, as Python counts them for the pooled median; null if the record's segments disagree with its count. */
function measuredRates(record: KymographRecord): number[] | null {
  const auto = record.auto_measurements;
  if (auto?.segments === undefined) return null;
  const rejected = new Set(record.rois.filter(roi => roi.review_status === 'rejected').map(roi => roi.id));
  const rates = auto.segments
    .filter(seg => seg.quality.passes && seg.status !== 'rejected' && !rejected.has(seg.roi_id))
    .map(seg => seg.rate.value)
    .sort((left, right) => left - right);
  return rates.length === (auto.pooled.n_measured ?? auto.pooled.n_segments) ? rates : null;
}

/** "19.7", "11.0 and 12.2", "11.0, 12.2 and 14.5"; four or more as their range. */
function rateList(rates: readonly number[], unit: string): string {
  if (rates.length > 3) return rateRange(rates, unit);
  const text = rates.map(rate => rateText(rate, unit));
  return text.length === 1 ? text[0]! : `${text.slice(0, -1).join(', ')} and ${text.at(-1)}`;
}

/** "11.0–19.7", or one speed when they all print the same. */
function rateRange(rates: readonly number[], unit: string): string {
  const low = rateText(rates[0], unit);
  const high = rateText(rates.at(-1), unit);
  return low === high ? low : `${low}–${high}`;
}

/** "Not measured: 7 speed too uncertain, 3 too faint.", the reasons behind the answer line's count, or null. */
export function kymographNotMeasured(record: KymographRecord): string | null {
  const pooled = record.auto_measurements?.pooled;
  const why = leftOutWords(pooled?.left_out);
  return (pooled?.n_left_out ?? 0) > 0 && why !== '' ? `Not measured: ${why}.` : null;
}

/** "Not measured: 9 too faint, 6 speed uncertain, 4 other.": the reasons behind the lead's count, commonest first, in one short line; null when none. */
export function kymographNotMeasuredShort(record: KymographRecord): string | null {
  const pooled = record.auto_measurements?.pooled;
  const rows = [...(pooled?.left_out ?? [])].sort((left, right) => right.n - left.n);
  if ((pooled?.n_left_out ?? 0) === 0 || rows.length === 0) return null;
  const top = rows.slice(0, rows.length === 3 ? 3 : 2);
  const other = rows.slice(top.length).reduce((sum, row) => sum + row.n, 0);
  return `Not measured: ${leftOutWords(top)}${other > 0 ? `, ${other} other` : ''}.`;
}

/** "30 µm up the process", "32 µm out to the right": a line's length and heading, as a biologist says it. */
function outAlong(line: Line): string {
  const length = line.length_um !== null ? `${whole(line.length_um)} µm` : `${whole(line.length_px)} px`;
  const process = line.method === 'comet_traffic' || line.method === 'image_ridge';
  if (line.heading === 'up' || line.heading === 'down') return `${length} ${line.heading}${process ? ' the process' : ''}`;
  return `${length} out ${line.heading}`;
}

/**
 * Where the lines run, without pixel ends (those stay in the summary file):
 * "It runs from the cell body, 30 µm up the process." For several lines, one
 * sentence with their span; the picture shows each.
 */
export function kymographWhere(record: KymographRecord): string | null {
  const lines = record.auto_measurements?.lines ?? [];
  if (lines.length === 0) return null;
  if (lines.length === 1) {
    const line = lines[0]!;
    if (line.start_from_cell_body_um !== null && line.outward && line.start_at_cell_body) {
      return `It runs from the cell body, ${outAlong(line)}.`;
    }
    return `It runs ${course(line)}.`;
  }
  const lengths = lines.map(line => line.length_um ?? line.length_px);
  const unit = lines.every(line => line.length_um !== null) ? 'µm' : 'px';
  const lo = whole(Math.min(...lengths));
  const hi = whole(Math.max(...lengths));
  const span = lo === hi ? `${lo} ${unit}` : `${lo}–${hi} ${unit}`;
  const fromBody = lines.every(line => line.start_from_cell_body_um !== null && line.outward && line.start_at_cell_body);
  // "Along a process" only for lines mtrack placed on comet traffic or a
  // ridge; a drawn line may cross empty background.
  const placed = lines.every(line => line.method === 'comet_traffic' || line.method === 'image_ridge');
  return fromBody
    ? `Each runs from the cell body, ${span} out${placed ? ' along a process' : ''}.`
    : `They run ${span}; the picture shows where.`;
}

/** The tracked comet against the tracker, when a track line was measured both ways. */
export function kymographCrossCheck(record: KymographRecord): string | null {
  const auto = record.auto_measurements;
  if (auto === undefined) return null;
  const cross = auto.pooled.cross_check;
  const unit = auto.pooled.unit;
  if (cross.n_pairs >= 3) {
    return `On the ${cross.n_pairs} tracked comets, kymograph and tracker medians are `
      + `${rateText(cross.median_kymograph, unit)} and ${rateText(cross.median_tracker, unit)} ${unit}.`;
  }
  const pairs = auto.rois.map(row => row.cross_check)
    .filter(check => check !== null && check.kymograph_rate !== null && check.tracker_rate !== null);
  if (pairs.length === 1) {
    const check = pairs[0]!;
    return `Tracked comet: ${rateText(check.kymograph_rate, unit)} here, ${rateText(check.tracker_rate, unit)} ${unit} by tracking.`;
  }
  return null;
}

/** Which way left to right runs, in the picture's terms. */
export function kymographDirection(record: KymographRecord): string {
  const lines = record.auto_measurements?.lines ?? [];
  const body = lines.length > 0 && lines.every(line => line.start_from_cell_body_um !== null);
  if (!body) return 'Left to right: start to end, letter to arrow in the picture.';
  const inward = lines.filter(line => !line.outward).map(line => line.letter);
  const outward = lines.filter(line => line.outward).map(line => line.letter);
  if (inward.length === 0) return 'Left to right: away from the cell body.';
  if (outward.length === 0) return 'Left to right: toward the cell body.';
  // The shorter list of letters is named, so eight lines stay one short sentence.
  return inward.length <= outward.length
    ? `Left to right: away from the cell body, except on ${inward.join(', ')}.`
    : `Left to right: toward the cell body, except on ${outward.join(', ')}.`;
}

/** The next-best tracks, as one list row, when mtrack picked the track. */
export function kymographOtherTracks(record: KymographRecord): string | null {
  const choice = record.auto_measurements?.track_choice;
  if (choice === undefined || choice.alternatives.length === 0) return null;
  return 'Other long tracks: ' + choice.alternatives.map(alt => {
    const bits = [alt.length_um !== null ? `${whole(alt.length_um)} µm` : null,
      alt.duration_s !== null ? `${whole(alt.duration_s)} s` : null].filter(Boolean);
    return `${alt.track_id} (${bits.join(', ')})`;
  }).join(' · ');
}

/**
 * A kymograph sampled on a merged z-stack: Python's sentence, word for word.
 * A record with the planes_merged flag says it in the flag lines
 * ("Planes were merged: streaks are in-plane speeds."), so this is null then.
 */
export function kymographDepth(record: KymographRecord): string | null {
  if (record.qc.flags.some(flag => flag.code === 'planes_merged')) return null;
  const axes = record.source.raw_axes ?? record.source.effective_axes ?? '';
  const merged = axes.toUpperCase().includes('Z')
    && (record.source.z_reduction === 'max' || record.source.z_reduction === 'mean');
  return merged
    ? 'The planes were merged into one image, so speeds omit motion along z and comets at different depths overlap.'
    : null;
}

/** The reply's budget above its list of files (connector/scripts/lib/reply-budget.mjs). */
const REPLY_WORDS = 60;

export const KYMOGRAPH_LINES_HEADING = 'Lines (ends in pixels, origin top left; the first end is the kymograph\'s left edge)';

export const KYMOGRAPH_NEXT = 'To move a line: Move line on the page gives its arguments; or mode "line", new ends as [y, x] in lines_yx, follow_process true.';

/** The depth caveat in the reply; kymographDepth's full sentence goes to the summary file. */
export const KYMOGRAPH_DEPTH_SHORT = 'Planes merged: speeds omit motion along z.';

/** More streaks found but not measured than measured. */
function mostUnmeasured(record: KymographRecord): boolean {
  const pooled = record.auto_measurements?.pooled;
  if (pooled === undefined) return false;
  return (pooled.n_left_out ?? 0) > (pooled.n_measured ?? pooled.n_segments);
}

/**
 * The reply's one next step. The pictures are attached, but in the app the
 * assistant showed one only when the reply said to (the regions reply does).
 * With the kymograph picture too, the person sees the streaks without the page.
 * A picture too large to attach goes by its file name, which the step names.
 */
export function kymographShowPicture(record: KymographRecord, pictureFile: string | null = null, kymographPicture = false): string {
  const lines = `line${record.rois.length === 1 ? '' : 's'}`;
  // Most streaks found but not measured (19 of 24 on one automatic line):
  // the line may run beside them, so the step is to move it on the page.
  if (mostUnmeasured(record)) return `Next: open the page; drag the ${lines} onto the streaks.`;
  // Without the kymograph picture, the kymograph is on the page.
  const page = kymographPicture ? '' : '; the kymograph is on the page';
  if (pictureFile !== null) return `Next: show ${pictureFile}, the picture of the ${lines}${kymographPicture ? ', and the kymograph picture' : page}.`;
  return kymographPicture ? `Next: show the ${lines} and kymograph pictures.` : `Next: show the picture of the ${lines}${page}.`;
}

/**
 * One mt_kymograph call's words. `reply` is the answer, the caveats that
 * change whether it may be quoted and one next step; `summary`
 * holds every sentence, for the summary file the reply lists. `caveats` are
 * the caller's sentences (marker, calibration, flags), said in both.
 */
export function kymographReplyText(
  record: KymographRecord,
  mode: 'line' | 'track' | 'auto',
  caveats: { opening?: string | undefined; full: readonly string[]; short: readonly string[] },
  pictures: { kymograph: boolean; overviewFile?: string | null } = { kymograph: false },
): { reply: string[]; summary: string[] } {
  const lead = kymographLead(record, mode);
  const direction = kymographDirection(record);
  const crossCheck = kymographCrossCheck(record);
  const depth = kymographDepth(record);
  const rows = kymographLineRows(record);
  const notMeasured = kymographNotMeasured(record);
  const otherTracks = kymographOtherTracks(record);
  const lengths = kymographLengths(record);
  const opening = caveats.opening === undefined ? [] : [caveats.opening];
  const summary = [
    lead, ...opening, ...(crossCheck === null ? [] : [crossCheck]), direction, ...(depth === null ? [] : [depth]), ...caveats.full,
    KYMOGRAPH_NEXT,
    ...(rows.length === 0 ? [] : ['', KYMOGRAPH_LINES_HEADING, ...rows]),
    ...(lengths ?? []),
    ...(notMeasured === null ? [] : [notMeasured]),
    ...(otherTracks === null ? [] : [otherTracks]),
  ];
  // The answer, where the line runs, which way the kymograph reads, why
  // streaks were left out, and one next step. Pixel ends and how to move a
  // line are in the summary file the reply lists.
  // Over 60 words (a merged z-stack, an assumed unit, a marker caveat), the
  // reasons go first, then where the line runs; both stay in the summary file.
  // Still over, the direction goes, then the last caveats, named by count;
  // every one stays in the summary file.
  let where = kymographWhere(record);
  let notMeasuredShort = kymographNotMeasuredShort(record);
  let directionShort: string | null = direction;
  let shortCaveats = [...(depth === null ? [] : [KYMOGRAPH_DEPTH_SHORT]), ...caveats.short];
  let more = 0;
  const build = (): string[] => [
    lead, ...opening, ...(where === null ? [] : [where]), ...(directionShort === null ? [] : [directionShort]),
    ...shortCaveats, ...(more === 0 ? [] : [`${more} more ${more === 1 ? 'caveat' : 'caveats'} in the summary file.`]),
    ...(notMeasuredShort === null ? [] : [notMeasuredShort]),
    kymographShowPicture(record, pictures.overviewFile ?? null, pictures.kymograph),
  ];
  const tooLong = (lines: string[]): boolean => lines.join(' ').split(/\s+/u).filter(Boolean).length > REPLY_WORDS;
  let reply = build();
  if (tooLong(reply)) { notMeasuredShort = null; reply = build(); }
  if (tooLong(reply)) { where = null; reply = build(); }
  if (tooLong(reply)) { directionShort = null; reply = build(); }
  while (tooLong(reply) && shortCaveats.length > 0) {
    shortCaveats = shortCaveats.slice(0, -1);
    more += 1;
    reply = build();
  }
  return { reply, summary };
}

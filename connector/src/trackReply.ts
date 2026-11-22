/**
 * The text an mt_track call returns: the command line's short answer in words
 * that fit an app with no flags. The biology table's other rows, with their
 * spreads and counts, go to structuredContent and to mt_summarize.
 */
import { existsSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';

/** Command-line flags named in the short reply, as the app's user would say them. */
const FLAG_WORDS: ReadonlyArray<readonly [RegExp, string | ((match: string, name: string, value?: string) => string)]> = [
  // --verbose has no counterpart in the app; structuredContent holds what it prints.
  [/\s*Flags: --verbose\./gu, ''],
  // The plane line in fewer words; the full caveat stays in the result's trust block (z_plane_2d).
  [/^Z: plane (\d+) of (\d+) \(planes count from 0\); a comet leaving this plane ends its track there\.$/gu, 'Z: plane $1 of $2, counted from 0; leaving it ends a track.'],
  [/the flags \(--verbose\) name/gu, 'the quality checks name'],
  [/\s*\(--verbose\b[^)]*\)/gu, ''],
  [/\bpass --axes [A-Z]+ if\b/gu, 'say if'],
  [/--pixel-size-um\b/gu, 'the pixel size in µm'],
  [/--frame-interval-s\b/gu, 'the frame interval in s'],
  [/--max-distance-px\b/gu, 'the linking distance'],
  [/--threshold-snr\b/gu, 'the detection threshold'],
  [/--max-speed-um-min\b/gu, 'the highest expected speed'],
  [/--orientation-source first_phase\b/gu, 'to orient each track by its first growth phase'],
  [/--growth-direction-yx [A-Z,]+/gu, 'the growth direction'],
  [/--marker-mode labelled_tip\b/gu, 'that the marker labels microtubule tips'],
  [/--assay in_vitro_tubulin\b/gu, 'that this is an in vitro tubulin assay'],
  [/--assay\b/gu, 'the assay'],
  [/--correct-drift\b/gu, 'drift correction'],
  // Any other flag, and a snake_case value after it, in words.
  [/--([a-z][a-z-]*)(?: ([a-z]+(?:_[a-z]+)+)\b)?/gu,
    (_match: string, name: string, value?: string) => [name, value].filter(Boolean).join(' ').replace(/[-_]/gu, ' ')],
];

/**
 * The command line's pointer to every measurement's spread, at the end of its Next line:
 * "--verbose prints every measurement with its spread." or, with the run's own words,
 * "for each measurement's spread, run mtrack track <movie> ... --verbose".
 */
const SPREAD_POINTER = /(?:^|; )(?:--verbose prints every measurement[^.]*\.|[Ff]or each measurement's spread, run mtrack track .*)$/u;

/** The line that says what stays in pixels and frames, and the unknowns line 1 names for it. */
const CALIBRATION_ONLY: ReadonlyMap<string, readonly string[]> = new Map([
  ['Pixels and frames only; µm and seconds need calibration.', ['pixel size', 'frame interval']],
  ['Distances in pixels only; µm needs calibration.', ['pixel size']],
  ['Times in frames only; seconds need calibration.', ['frame interval']],
]);

/** The biology table's row names that the short reply calls otherwise. */
const AWAY_LABEL = 'Share of growth segments in processes heading away from the cell body';
const AWAY_CLAUSE = 'of growth segments in processes head away from the cell body';
export const ROW_NAMES: Readonly<Record<string, string>> = {
  'Growth speed': 'Growth rate',
  'Comet disappearance': 'Comet disappearance rate',
  'Growing away from cell body': AWAY_LABEL, // saved biology tables
};

type Spread = { value: string; spread: string; n: string };

/** Value, spread and count per quantity, by the short reply's names, from `table_text`. */
function tableSpreads(table: readonly string[] | undefined): Map<string, Spread> {
  const rows = new Map<string, Spread>();
  if (table === undefined) return rows;
  const header = table.findIndex(line => /^Measurement\s+Value\s+Spread/u.test(line));
  if (header < 0) return rows;
  const head = table[header] ?? '';
  const valueAt = head.indexOf('Value');
  const spreadAt = head.indexOf('Spread');
  const nAt = head.search(/\bn\s*$/u);
  if (valueAt < 0 || spreadAt < 0 || nAt < 0) return rows;
  // Python pads every column to its widest cell and joins them with two spaces,
  // so a row has two spaces before the value column; the notes after it do not.
  for (const line of table.slice(header + 1)) {
    if (line.length > valueAt - 2 && line.slice(valueAt - 2, valueAt) !== '  ') break;
    const name = line.slice(0, valueAt).trim();
    if (name === '') break;
    rows.set(ROW_NAMES[name] ?? name, {
      value: line.slice(valueAt, spreadAt).trim(),
      spread: line.slice(spreadAt, nAt).trim(),
      n: line.slice(nAt).trim(),
    });
  }
  return rows;
}

/** Every number with two or more decimals at one decimal; a p value ("p 0.03", "p = 0.03", "p < 0.05") keeps its digits. */
export function numbersAtOneDecimal(text: string): string {
  return text.replace(/(\bp [=<]? ?)?\b(\d+\.\d{2,})\b/gu, (match, p: string | undefined, number: string) => (p ? match : Number(number).toFixed(1)));
}

/** A table cell at one decimal; "R = 0.071" keeps two and a p value keeps its digits. */
function cellAtOneDecimal(cell: string): string {
  const r = /^R = (\d+\.\d+)$/u.exec(cell);
  return r === null ? numbersAtOneDecimal(cell) : `R ${Number(r[1]).toFixed(2)}`;
}

/**
 * Every row of the run's biology table as "Name: value (spread; n).", one line
 * each, in the short reply's names: what mt_summarize shows and what
 * structuredContent keeps of the rows the mt_track reply leaves out.
 */
export function biologyRowLines(table: readonly string[] | undefined): string[] {
  return [...tableSpreads(table)].map(([name, row]) => {
    const value = cellAtOneDecimal(row.value);
    const away = name === AWAY_LABEL && /^\d+(?:\.\d+)?%$/u.test(value);
    const count = away ? row.n.replace(/ segments in processes$/u, ' segments') : row.n;
    const detail = [row.spread === 'body vs processes' ? '' : row.spread, count].filter(part => part !== '').map(cellAtOneDecimal);
    const opening = away ? `${value} ${AWAY_CLAUSE}` : `${name}: ${value}`;
    return `${opening}${detail.length === 0 ? '' : ` (${detail.join('; ')})`}.`;
  });
}

/** The biology rows by the short reply's names, beside each row's key. */
const ROW_LABELS: Readonly<Record<string, string>> = {
  growth_lifetime: 'Tracked growth lifetime',
  growth_length: 'Tracked growth length',
  comet_density: 'Comet density',
  appearance_rate: 'New comets',
  comet_disappearance: 'Comet disappearance rate',
  growth_away_from_body: AWAY_LABEL,
  orientation: 'Growth direction',
  speed_by_region: 'Speed in cell body vs processes',
};

/** What the reply takes from the run's mtrack.biology.v1 file. */
export type BiologyRows = {
  readonly table?: readonly string[];
  /** Short-reply names of the rows the file marks withheld. */
  readonly withheld: readonly string[];
  /** Why a row could not be measured, by its short-reply name in lower case. */
  readonly notMeasured?: Readonly<Record<string, string>>;
};

/** The biology file this run wrote, or undefined. Only a file the run created is passed. */
export function readBiologyRows(path: string | undefined): BiologyRows | undefined {
  if (path === undefined || !existsSync(path)) return undefined;
  try {
    if (statSync(path).size > 8_000_000) return undefined;
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as { schema?: unknown; table_text?: unknown; measurements?: unknown };
    if (parsed.schema !== 'mtrack.biology.v1') return undefined;
    const measurements = (parsed.measurements !== null && typeof parsed.measurements === 'object'
      ? parsed.measurements : {}) as Record<string, Record<string, unknown> | null>;
    const withheld = Object.entries(ROW_LABELS)
      .filter(([key]) => {
        const row = measurements[key];
        return row !== null && typeof row === 'object'
          && ((row['withheld'] !== undefined && row['withheld'] !== null && row['withheld'] !== false)
            || row['status'] === 'withheld' || row['trust'] === 'withheld');
      })
      .map(([, label]) => label);
    const notMeasured = Object.fromEntries(Object.entries(ROW_LABELS)
      .map(([key, label]) => [label.toLowerCase(), measurements[key]?.['not_measurable']] as const)
      .filter((entry): entry is readonly [string, string] => typeof entry[1] === 'string' && entry[1].trim() !== '')
      .map(([label, why]) => [label, why.replace(/[\u0000-\u001f\u007f]/gu, ' ').trim().slice(0, 200)]));
    return {
      notMeasured,
      ...(typeof parsed.table_text === 'string'
        ? { table: parsed.table_text.split('\n').slice(0, 24).map(line => line.replace(/[\u0000-\u001f\u007f]/gu, ' ').slice(0, 400)) }
        : {}),
      withheld,
    };
  } catch {
    return undefined;
  }
}

/**
 * The biology table an mt_track run wrote beside its result (biology.json in
 * the same folder), as row lines, or undefined. The file must name the same
 * movie and frame count and be written within ten minutes of the result.
 */
export function biologyRowsBeside(
  resultPath: string,
  source: { readonly filename: string | null; readonly nFrames: number | null },
): string[] | undefined {
  const path = join(dirname(resultPath), 'biology.json');
  try {
    if (!existsSync(path) || statSync(path).size > 8_000_000) return undefined;
    if (Math.abs(statSync(path).mtimeMs - statSync(resultPath).mtimeMs) > 600_000) return undefined;
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as { schema?: unknown; source?: { filename?: unknown; n_frames?: unknown }; table_text?: unknown };
    if (parsed.schema !== 'mtrack.biology.v1' || typeof parsed.table_text !== 'string') return undefined;
    if (parsed.source?.filename !== source.filename || parsed.source?.n_frames !== source.nFrames) return undefined;
    const rows = biologyRowLines(parsed.table_text.split('\n').slice(0, 24).map(line => line.replace(/[\u0000-\u001f\u007f]/gu, ' ').slice(0, 400)));
    return rows.length === 0 ? undefined : rows;
  } catch {
    return undefined;
  }
}

/** Lines without a value for any row the biology file withholds; those names join "Withheld:". */
function dropWithheld(lines: string[], withheld: readonly string[]): string[] {
  const matches = (line: string, label: string) => line.startsWith(`${label}: `)
    || (label === AWAY_LABEL && /^\d+(?:\.\d+)?% /u.test(line) && line.includes(AWAY_CLAUSE));
  const dropped = withheld.filter(label => lines.some(line => matches(line, label)));
  if (dropped.length === 0) return lines;
  const kept = lines.filter(line => !dropped.some(label => matches(line, label)));
  const index = kept.findIndex(line => line.startsWith('Withheld: '));
  const names = dropped.map(label => label.toLowerCase());
  if (index >= 0) {
    kept[index] = `${kept[index]!.replace(/\.$/u, '')}, ${names.join(', ')}.`;
    return kept;
  }
  const at = kept.findIndex(line => /^(Not measured|Marker|Axes|Next): /u.test(line));
  kept.splice(at < 0 ? kept.length : at, 0, `Withheld: ${names.join(', ')}.`);
  return kept;
}

/**
 * The reply text, or null when the run printed no short answer (then the
 * caller keeps its own summary). `tail` is the viewer line and the files.
 */
/** The line a reply carries when the caller asked for no viewer file. */
export const NO_VIEWER_LINE = 'No viewer file: pass viewer_bundle_path to see the tracks.';

/** Python's line 2 on another detector's spots. */
const SUPPLIED_SPOTS = /^Spots from (.+), not mtrack's detector\.$/u;

/**
 * On another detector's spots, line 1 already says the spot choices are unchecked
 * and the Next line shows the tracks: the detector keeps its name, the marker its
 * kind, the disappearance rate its status. How the marker was judged and the
 * advice to review the overlay stay in the result file.
 */
function suppliedSpotsLine(text: string): string {
  return text.replace(SUPPLIED_SPOTS, 'Spots from $1.')
    .replace(/^Marker: EB comets, judged from the image\.$/u, 'Marker: EB comets.')
    .replace(/^(Comet disappearance rate: .+\))\. Usable with caveats: review the overlay\.$/u, '$1; usable with caveats.');
}

export function trackReplyText(
  stdout: string,
  biology: BiologyRows | undefined,
  tail: string,
  /** Lines that change what every number describes (region, detector, frame window); they follow line 1. */
  scope: readonly string[] = [],
  /** The viewer file's name when the viewer is ready: the Next line names it first. */
  viewerFile?: string,
): string | null {
  // One next step: the step the run printed, or else the tracks on the movie, or else
  // every number (mt_summarize gives the rows only when this run wrote its biology table).
  const summarizes = biology?.table !== undefined && tableSpreads(biology.table).size > 0;
  const pointers = [
    ...(viewerFile === undefined ? [] : [`mt_export_viewer on ${viewerFile} (below) shows the tracks`]),
    ...(summarizes ? ['mt_summarize has every number'] : []),
  ].slice(0, 1);
  const printed = stdout.split('\n')
    .map(line => line.replace(/[\u0000-\u001f\u007f]/gu, ' ').trimEnd())
    .filter(line => line !== '' && !/^(wrote|replaced) /u.test(line)
      && !/^\(--verbose\b/u.test(line) && !/^Flags\b[^:]*: --verbose\.$/u.test(line));
  if (printed.length === 0 || printed.length > 40) return null;
  // A row the biology file withholds never shows a value, whatever was printed.
  const lines = dropWithheld(printed, biology?.withheld ?? []);
  const supplied = lines.some(line => SUPPLIED_SPOTS.test(line));
  const body = lines.flatMap(line => {
    let text = supplied ? suppliedSpotsLine(line) : line;
    // The uncalibrated run's command, with a blank per missing value: in the app the values are tool inputs.
    if (/^Next: For µm\/min, replace [A-Z_]+(?: and [A-Z_]+)? with your microscope's values? and run mtrack track /u.test(text)) {
      const names = /; ([a-z ]+) unknown\.$/u.exec(lines[0] ?? '')?.[1];
      return names === undefined ? [] : [`Next: Give the ${names} for µm/min.`];
    }
    // Line 1 already says the calibration is unknown and how to give it, so the
    // line that says the run stays in pixels and frames would say it twice.
    const uncalibrated = CALIBRATION_ONLY.get(text);
    if (uncalibrated !== undefined && /\bunknown\b/u.test(lines[0] ?? '') && uncalibrated.every(name => (lines[0] ?? '').includes(name))) return [];
    if (text.startsWith('Next: ') && SPREAD_POINTER.test(text.slice('Next: '.length))) {
      // The command line's pointer to every spread (the run again with --verbose) becomes the app's:
      // the step stays, or else one tool.
      let step = text.slice('Next: '.length).replace(SPREAD_POINTER, '');
      // A step line 1 already gives ("image faster (shorter frame interval)") is not said twice.
      const head = /^(.+?)(?:: |; |\.$|$)/u.exec(step)?.[1];
      if (head !== undefined && (lines[0] ?? '').toLowerCase().includes(head.toLowerCase())) step = '';
      const parts = step === '' ? pointers : [step.replace(/\.$/u, '')];
      if (parts.length === 0) return [];
      text = `Next: ${parts.join('; ')}.`;
    }
    // "Not measured: a, b." gives each quantity's reason when the file has one,
    // one line per reason, since a reason may hold commas and semicolons.
    if (text.startsWith('Not measured: ') && biology?.notMeasured !== undefined) {
      const why = biology.notMeasured;
      const byReason = new Map<string, string[]>();
      for (const name of text.slice('Not measured: '.length).replace(/\.$/u, '').split(', ')) {
        const reason = why[name] ?? '';
        byReason.set(reason, [...(byReason.get(reason) ?? []), name]);
      }
      text = [...byReason].map(([reason, names]) => `Not measured: ${names.join(', ')}${reason === '' ? '' : `, because ${reason.replace(/\.$/u, '')}`}.`).join('\n');
    }
    for (const [pattern, words] of FLAG_WORDS) {
      text = typeof words === 'string' ? text.replace(pattern, words) : text.replace(pattern, words);
    }
    // Line 1 that already says comets may leave the plane needs only the plane's number;
    // the full caveat stays in the result file's quality checks (z_plane_2d).
    if (/\bleave this plane\b/u.test(lines[0] ?? '')) text = text.replace(/^(Z: plane \d+ of \d+, counted from 0); leaving it ends a track\.$/u, '$1.');
    return [text];
  });
  // Flag codes and file checksums stay in structuredContent.
  const lead = scope.map(line => line.replace(/\s*\(QC flag [a-z_]+\)/gu, '').replace(/\s*\(SHA-256 [0-9a-f]+…?\)/gu, '').replace(/[\u0000-\u001f\u007f]/gu, ' '));
  // The region sentence after line 1 already gives the shapes and the share of
  // the field, so the command line's own "Region: ..." line would say it twice.
  // Line 1 that already says "region of interest only" needs no region line either;
  // the shapes and the share of the field stay in the result file.
  const regionSaid = lead.some(line => line.startsWith('ANALYSIS REGION:')) || /\bregion of interest\b/u.test(body[0] ?? '');
  const rest = body.slice(1).filter(line => !lead.includes(line) && !(regionSaid && line.startsWith('Region: ')));
  return `${[body[0], ...lead, ...rest].join('\n')}${tail === '' || tail.startsWith('\n') ? '' : '\n'}${tail}`;
}

/** "Analysed frames 4-15 of 32." when the run kept part of the movie, else ''. */
export function frameWindowLine(load: unknown): string {
  const record = (load !== null && typeof load === 'object' ? load : {}) as Record<string, unknown>;
  const frames = record['source_frame_indices'];
  const total = record['source_n_frames'];
  if (!Array.isArray(frames) || frames.length === 0 || typeof total !== 'number' || frames.length >= total) return '';
  return `Analysed frames ${String(frames[0])}-${String(frames[frames.length - 1])} of ${total}.`;
}

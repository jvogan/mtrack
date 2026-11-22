/**
 * mt_track_many: one call suggests a threshold for, tracks and tables 2 to N
 * movies. This module holds the parts that need no server: the manifest that
 * lets the same call resume, the common-threshold rule, movie names and
 * groups, and the reply text.
 *
 * Why a manifest and a background job. Claude Science calls every MCP tool
 * with a fixed 60 s limit that progress notifications do not extend
 * (`_callToolOnce`, `timeout: 60000`; the widget path uses the SDK's 60 s
 * default). One neuron movie takes about 12 s to suggest and 22 s to track, so
 * six cannot finish inside one call. The batch therefore runs as a job inside
 * the connector process, each call waits for it for a bounded time, and the
 * reply says what is done and what is left. The same call sent again attaches
 * to the job, or, if the process restarted, resumes from the manifest and
 * skips every movie it records as finished.
 */
import { createHash, randomBytes } from 'node:crypto';
import { closeSync, fsyncSync, openSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, writeSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import { basename, dirname, extname, join } from 'node:path';
import { z } from 'zod';

import { movieCompanionStamp } from './file-hash.js';
import { seriesSelection, seriesSelectionLine } from './microscope.js';
import { growthLine } from './replyText.js';

export const BATCH_MANIFEST_SCHEMA = 'mtrack.batch.v1';
export const BATCH_MANIFEST_NAME = 'batch.json';
/** Movies one call accepts. mt_stats_table takes 50; tracking time is the binding cost. */
export const MAX_BATCH_MOVIES = 24;
/** Analysed frames across all movies of one call, after any frame window. */
export const MAX_BATCH_FRAMES = 6000;
/** Below the host's 60 s call limit, with room to build the reply. */
export const DEFAULT_BATCH_WAIT_MS = 45_000;

/**
 * How long one call waits for the job, from MTRACK_BATCH_WAIT_MS. Read per
 * call, so a bad value is a tool error rather than a connector that will not
 * start. Digits only, 1,000 to 3,600,000 ms, the same rule as the other limits.
 */
export function batchWaitMs(environment: NodeJS.ProcessEnv = process.env): number {
  const raw = environment['MTRACK_BATCH_WAIT_MS']?.trim();
  if (raw === undefined || raw === '') return DEFAULT_BATCH_WAIT_MS;
  const value = /^[1-9][0-9]*$/u.test(raw) ? Number(raw) : Number.NaN;
  if (!(value >= 1000 && value <= 3_600_000)) {
    throw new Error(`MTRACK_BATCH_WAIT_MS must be a whole number of milliseconds from 1000 to 3600000; it is ${JSON.stringify(raw.slice(0, 40))}. Correct it or unset it.`);
  }
  return value;
}

/**
 * The app ends a tool call at 60 s. A folder call answers within 55 s of
 * arriving, the result if the batch ends by then, so the person approves as
 * few calls as the batch's length allows.
 */
export const BATCH_CALL_MS = 55_000;

/**
 * How long this call waits for the batch: MTRACK_BATCH_WAIT_MS when it is
 * set, else what is left of BATCH_CALL_MS since the call arrived.
 */
export function batchCallWaitMs(arrivedAt: number, environment: NodeJS.ProcessEnv = process.env, now = Date.now()): number {
  const raw = environment['MTRACK_BATCH_WAIT_MS']?.trim();
  if (raw !== undefined && raw !== '') return batchWaitMs(environment);
  return Math.max(1000, BATCH_CALL_MS - (now - arrivedAt));
}

/** Movies suggested or tracked at once, at most. Each mtrack run uses two threads. */
export const MAX_BATCH_WORKERS = 4;

/**
 * How many movies run side by side: MTRACK_BATCH_WORKERS when it is set
 * (1 to 4), else half the cores, at most 4, and one on three cores or fewer.
 */
export function batchWorkers(environment: NodeJS.ProcessEnv = process.env, cores: number = availableParallelism()): number {
  const raw = environment['MTRACK_BATCH_WORKERS']?.trim();
  if (raw === undefined || raw === '') return Math.max(1, Math.min(MAX_BATCH_WORKERS, Math.floor(cores / 2)));
  const value = /^[1-9][0-9]*$/u.test(raw) ? Number(raw) : Number.NaN;
  if (!(value >= 1 && value <= MAX_BATCH_WORKERS)) {
    throw new Error(`MTRACK_BATCH_WORKERS must be a whole number from 1 to ${MAX_BATCH_WORKERS}; it is ${JSON.stringify(raw.slice(0, 40))}. Correct it or unset it.`);
  }
  return value;
}

/**
 * `task(item)` for every item, at most `workers` at once, started in item
 * order. Once a task throws or `signal` aborts, no new item starts; the
 * running ones finish, then the first error is thrown.
 */
export async function eachSideBySide<T>(items: readonly T[], workers: number, task: (item: T) => Promise<void>, signal?: AbortSignal): Promise<void> {
  let next = 0;
  const errors: unknown[] = [];
  const lane = async (): Promise<void> => {
    while (errors.length === 0 && signal?.aborted !== true && next < items.length) {
      const item = items[next]!;
      next += 1;
      try { await task(item); } catch (error) { errors.push(error); }
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(workers, items.length)) }, lane));
  if (errors.length > 0) throw errors[0];
}

export type BatchMovieState = 'pending' | 'suggested' | 'tracked' | 'failed';

export interface BatchSuggestion {
  thresholdSnr: number;
  plausibleRange: [number, number];
  reliable: boolean;
}

export interface BatchGrowth {
  status: string;
  medianUmMin: number | null;
  nSegments: number | null;
  line: string;
}

/**
 * Which code produced a step: the Python package's source digest (the
 * `params.execution.source_tree_sha256` every result records, null when it
 * cannot be read) and the SHA-256 of the connector bundle that ran it.
 */
export interface BatchSource {
  python: string | null;
  connector: string;
}

export interface BatchMovie {
  path: string;
  name: string;
  group: string;
  /** The independent culture or animal the movie came from, when the call names one. */
  experiment?: string;
  /** Size and modification time when the batch first saw the file. */
  size: number;
  mtimeMs: number;
  /** An .oif movie's plane files when the batch first saw it (movieCompanionStamp); absent for any other movie. */
  companions?: string;
  state: BatchMovieState;
  reason?: string;
  suggestion?: BatchSuggestion;
  nFrames?: number;
  series?: z.infer<typeof seriesSelection>;
  thresholdSnr?: number;
  resultPath?: string;
  /** Set before mt_track starts, so a resumed call may replace the file a killed run left. */
  attempted?: boolean;
  growth?: BatchGrowth;
  /** Tracking time (ISO 8601 UTC) and source identity, when recorded. */
  trackedAt?: string;
  source?: BatchSource;
}

export type ThresholdSource = 'given' | 'common' | 'per_movie';

export interface BatchTable {
  files?: Record<string, string>;
  groups?: { group: string; n: number; meanUmMin: number | null; semUmMin: number | null }[];
  /** Each group against the first, as mt_stats_table words it (docs/SCIENCE.md §5.4). */
  comparisons?: string[];
  /** Biology by group, as `mtrack table --movie` prints it. */
  biology?: string[];
  error?: string;
  /** The code that drew the table and figure; a batch found finished is redrawn when it differs from the running code. */
  source?: BatchSource;
}

export interface BatchManifest {
  schema: typeof BATCH_MANIFEST_SCHEMA;
  key: string;
  options: Record<string, unknown>;
  threshold: { value: number | null; source: ThresholdSource | null; range: [number, number] | null };
  movies: BatchMovie[];
  table?: BatchTable;
}

/** Stable JSON: object keys sorted, so one request always gives one key. */
export function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    return `{${Object.keys(value as Record<string, unknown>).sort()
      .filter(key => (value as Record<string, unknown>)[key] !== undefined)
      .map(key => `${JSON.stringify(key)}:${canonicalJson((value as Record<string, unknown>)[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

/** The identity of a batch: its movies in order, their groups and experiments, and every shared option. */
export function batchKey(movies: readonly { path: string; group: string; experiment?: string | undefined }[], options: Record<string, unknown>): string {
  return createHash('sha256')
    .update(canonicalJson({
      movies: movies.map(movie => movie.experiment === undefined ? [movie.path, movie.group] : [movie.path, movie.group, movie.experiment]),
      options,
    }))
    .digest('hex');
}

/**
 * The managed folder of a batch: its key, the code that runs it, and each
 * movie's size, modification time and, for an .oif, its plane files. A stored
 * batch made by other code, or from a movie changed since, has another name:
 * it never answers the call and is never written over, and the call tracks
 * afresh beside it.
 */
export function managedBatchName(
  key: string,
  source: BatchSource,
  movies: readonly { size: number; mtimeMs: number; companions?: string | undefined }[],
): string {
  const digest = createHash('sha256')
    .update(canonicalJson({
      key,
      source,
      movies: movies.map(movie => movie.companions === undefined ? [movie.size, movie.mtimeMs] : [movie.size, movie.mtimeMs, movie.companions]),
    }))
    .digest('hex');
  return `batch-${digest.slice(0, 16)}`;
}

/**
 * `*` and `?` over a file name, case-insensitively; nothing else is special.
 * Matched by the two-pointer wildcard walk, not a regular expression: a
 * pattern such as "*a*a*a…b" makes a backtracking regex take seconds.
 */
export function namePattern(pattern: string): { test(name: string): boolean } {
  const glob = pattern.toLowerCase().replace(/\*+/gu, '*');
  return {
    test(raw: string): boolean {
      const name = raw.toLowerCase();
      let p = 0;
      let n = 0;
      let star = -1;
      let resume = 0;
      while (n < name.length) {
        if (p < glob.length && (glob[p] === '?' || glob[p] === name[n])) { p += 1; n += 1; }
        else if (p < glob.length && glob[p] === '*') { star = p; resume = n; p += 1; }
        else if (star >= 0) { p = star + 1; resume += 1; n = resume; }
        else return false;
      }
      while (p < glob.length && glob[p] === '*') p += 1;
      return p === glob.length;
    },
  };
}

/** A movie's file name without its extension, keeping `.ome` out of the name. */
export function movieStem(path: string): string {
  const name = basename(path);
  const lower = name.toLowerCase();
  for (const suffix of ['.ome.tiff', '.ome.tif']) {
    if (lower.endsWith(suffix)) return name.slice(0, -suffix.length);
  }
  return name.slice(0, name.length - extname(name).length);
}

/** File-system-safe, unique names per movie: the stem, then parent folder and stem. */
export function movieNames(paths: readonly string[]): string[] {
  const safe = (text: string) => text.replace(/[^A-Za-z0-9._-]+/gu, '_').replace(/^[._]+/u, '').slice(0, 120) || 'movie';
  const stems = paths.map(path => safe(movieStem(path)));
  const names = stems.map((stem, index) =>
    stems.filter(other => other === stem).length > 1 ? safe(`${basename(dirname(paths[index]!))}__${stem}`) : stem);
  const seen = new Set<string>();
  for (const [index, name] of names.entries()) {
    if (seen.has(name)) {
      throw new Error(`Two movies would share the name ${name} (${paths[index]}). Rename one, or track them in separate calls.`);
    }
    seen.add(name);
  }
  return names;
}

/**
 * Experiment names as one culture each: spaces trimmed and collapsed, case
 * ignored, spelled as first given. Counted apart, "culture A" and
 * "culture A " would bring back a p-value. mtrack table does the same.
 */
export function experimentNames(names: readonly string[]): string[] {
  const first = new Map<string, string>();
  return names.map(name => {
    const text = name.trim().split(/\s+/u).join(' ');
    const key = text.toLowerCase();
    if (!first.has(key)) first.set(key, text);
    return first.get(key)!;
  });
}

/**
 * One group per movie. A list is read in movie order; a map assigns each
 * group the movies whose file name matches its pattern, and every movie must
 * match exactly one. With neither, a movie's group is its folder's name.
 */
export function movieGroups(paths: readonly string[], groups: readonly string[] | Record<string, string> | undefined,
  field: 'groups' | 'experiments' = 'groups'): string[] {
  if (groups === undefined) return paths.map(path => basename(dirname(path)) || 'movies');
  const one = field === 'groups' ? 'group' : 'experiment';
  if (Array.isArray(groups)) {
    if (groups.length !== paths.length) {
      throw new Error(`${field} has ${groups.length} name${groups.length === 1 ? '' : 's'} for ${paths.length} movies. Give one per movie, in the same order, or a map of ${one} name to file-name pattern.`);
    }
    return field === 'experiments' ? experimentNames(groups) : [...groups];
  }
  const entries = Object.entries(groups);
  const named = field === 'experiments' ? experimentNames(entries.map(([group]) => group)) : entries.map(([group]) => group);
  const patterns = entries.map(([, pattern], index) => ({ group: named[index]!, pattern, test: namePattern(pattern) }));
  return paths.map(path => {
    const name = basename(path);
    const matched = [...new Set(patterns.filter(entry => entry.test.test(name)).map(entry => entry.group))];
    if (matched.length === 1) return matched[0]!;
    throw new Error(matched.length === 0
      ? `${name} matches no ${one} pattern (${patterns.map(entry => `${entry.group}: ${entry.pattern}`).join('; ')}). Add a pattern for it, or leave it out of movies.`
      : `${name} matches more than one ${one} (${matched.join(', ')}). Make the patterns exclusive.`);
  });
}

/**
 * The rule the skill gives for a comparison: one threshold_snr inside every
 * movie's plausible range. It takes the median of the movies' own suggestions
 * and moves it into the shared range. When the ranges do not overlap there is
 * no such value, and each movie keeps its own suggestion.
 */
export function chooseThreshold(suggestions: readonly BatchSuggestion[]): { value: number | null; source: 'common' | 'per_movie'; range: [number, number] | null } {
  if (suggestions.length === 0) return { value: null, source: 'per_movie', range: null };
  const low = Math.max(...suggestions.map(entry => entry.plausibleRange[0]));
  const high = Math.min(...suggestions.map(entry => entry.plausibleRange[1]));
  if (!(low <= high)) return { value: null, source: 'per_movie', range: null };
  const sorted = suggestions.map(entry => entry.thresholdSnr).sort((a, b) => a - b);
  const middle = sorted.length % 2 === 1
    ? sorted[(sorted.length - 1) / 2]!
    : (sorted[sorted.length / 2 - 1]! + sorted[sorted.length / 2]!) / 2;
  const rounded = Math.round(Math.min(high, Math.max(low, middle)) * 10) / 10;
  return { value: Math.min(high, Math.max(low, rounded)), source: 'common', range: [low, high] };
}

/** Written whole to a temporary name and renamed, so a reader never sees half a manifest. */
export function writeManifest(directory: string, manifest: BatchManifest): void {
  const path = join(directory, BATCH_MANIFEST_NAME);
  // Exclusive and unpredictable: an entry already at the name, a symlink
  // included, is refused rather than written through.
  const temporary = `${path}.${randomBytes(8).toString('hex')}.tmp`;
  const handle = openSync(temporary, 'wx', 0o600);
  try {
    writeSync(handle, `${JSON.stringify(manifest, null, 1)}\n`);
    fsyncSync(handle);
  } finally {
    closeSync(handle);
  }
  try {
    renameSync(temporary, path);
  } catch (error) {
    rmSync(temporary, { force: true });
    throw error;
  }
}

/** A movie's stamp as a batch records it: size, modification time and, for an .oif, its plane files. */
export function batchMovieStamp(path: string): { size: number; mtimeMs: number; companions?: string } {
  const stat = statSync(path);
  return extname(path).toLowerCase() === '.oif'
    ? { size: stat.size, mtimeMs: stat.mtimeMs, companions: movieCompanionStamp(path) }
    : { size: stat.size, mtimeMs: stat.mtimeMs };
}

/**
 * Whether a movie on disk is the one the batch recorded. A record without a
 * companion stamp counts as unchanged for a movie that has none, and as
 * changed for an .oif, whose plane files it never saw.
 */
export function sameBatchMovie(movie: Pick<BatchMovie, 'path' | 'size' | 'mtimeMs' | 'companions'>): boolean {
  const stamp = batchMovieStamp(movie.path);
  return stamp.size === movie.size && stamp.mtimeMs === movie.mtimeMs && stamp.companions === movie.companions;
}

/** The manifest in `directory`, null when there is none; a foreign or broken file is refused. */
export function readManifest(directory: string): BatchManifest | null {
  const path = join(directory, BATCH_MANIFEST_NAME);
  let text: string;
  try {
    text = readFileSync(path, 'utf8');
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw error;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`${path} is not a readable batch record. Move it away or choose another output_dir.`);
  }
  const manifest = parsed as Partial<BatchManifest> | null;
  if (manifest === null || typeof manifest !== 'object' || manifest.schema !== BATCH_MANIFEST_SCHEMA
      || typeof manifest.key !== 'string' || !Array.isArray(manifest.movies)) {
    throw new Error(`${path} is not an mt_track_many record. Move it away or choose another output_dir.`);
  }
  return manifest as BatchManifest;
}

/** One line per movie, in mt_track's words: "NAME: 19.8 µm/min ±4%, usable (1224 segments, 1147 tracks)." */
export function movieLine(movie: BatchMovie): string {
  if (movie.state === 'failed') return `${movie.name}: failed — ${movie.reason ?? 'no reason recorded'}`;
  if (movie.state !== 'tracked' || movie.growth === undefined) {
    return `${movie.name}: ${movie.state === 'suggested' ? 'waiting to track' : 'waiting'}`;
  }
  const growth = movie.growth;
  const rate = growth.medianUmMin === null
    ? growthLine({ line: growth.line, status: growth.status }, { label: `${movie.name}: growth rate`, segments: growth.nSegments })
    // A movie line keeps the caveat's subject and drops its advice; the
    // linking caveat says what it means: "unconfirmed at other linking distances".
    : growthLine({ line: growth.line, status: growth.status }, { label: movie.name, segments: growth.nSegments })
      .replace(/(; [^;:]+): [^;]+\.$/u, '$1.')
      .replace(/; linking distance [\d.]+ µm unchecked\.$/u, '; unconfirmed at other linking distances.');
  const opened = seriesSelectionLine(movie.series);
  return opened ? `${rate} ${opened}` : rate;
}

/**
 * The short form of a comparison's support and caution sentences: only what
 * changes whether the difference may be quoted, at most 8 words each. The
 * full sentences go to the batch's summary file.
 */
export function comparisonCaveats(sentences: readonly string[]): string[] {
  const text = sentences.join(' ');
  const out: string[] = [];
  const what = /\bimaging dates?\b/u.test(text) ? 'imaging date' : 'experiment';
  if (/day and condition cannot be separated/u.test(text)) out.push('Day and condition confounded: not a replicated result.');
  else if (/too few for an interval over/u.test(text)) out.push(`Too few ${what}s: not a replicated result.`);
  else if (/experiments not recorded/u.test(text)) out.push('Experiments not recorded: not yet a replicated result.');
  else if (/ from one (?:imaging date|experiment) /u.test(text)) out.push(`One ${what}: not yet a replicated result.`);
  if (/Both groups need a movie with a usable growth rate/u.test(text)) out.push('Both groups need a movie with a usable rate.');
  if (/The interval includes no difference\./u.test(text)) out.push('The interval includes no difference.');
  if (/within the expected acquisition artefact/u.test(text)) out.push('Within the acquisition artefact: not shown as biology.');
  if (/acquired or analysed differently/u.test(text)) out.push('Groups acquired differently: may not be biology.');
  // Says where the experiments came from when the person named them (mt_track_many experiments).
  if (/Experiments as given, one per movie\./u.test(text)) out.push('Experiments as given, one per movie.');
  return out;
}

/**
 * The movies whose rate may be quoted, for the progress line: "4 usable, 2
 * with caveats". Failed and withheld movies keep their own lines
 * (movieLine), since each says why.
 */
export function movieStatusLine(movies: readonly BatchMovie[]): string | null {
  const tracked = movies.filter(movie => movie.state === 'tracked' && movie.growth?.medianUmMin != null);
  if (tracked.length === 0) return null;
  const usable = tracked.filter(movie => movie.growth!.status === 'usable').length;
  const caveats = tracked.length - usable;
  return [usable > 0 ? `${usable} usable` : null, caveats > 0 ? `${caveats} with caveats` : null].filter(Boolean).join(', ');
}

/**
 * A movie's reason when Python answered with a question for the person (which
 * image of the file, which reader to install): mt_track on that movie alone
 * gives the answer whole.
 */
export const ANSWER_REASON = 'mt_track on this movie alone says what it needs';

/**
 * The reply's lines for movies with no rate to quote, at most three: a failed
 * movie by the kind of its error ("c: failed (ValueError)."), a withheld one
 * with its reason (movieLine). The full lines are in the summary file.
 */
export function noRateLines(movies: readonly BatchMovie[]): string[] {
  const missing = moviesWithoutRate(movies);
  const line = (movie: BatchMovie): string => {
    if (movie.state !== 'failed') return movieLine(movie);
    const reason = movie.reason ?? 'no reason recorded';
    const kind = /^([A-Za-z]+(?:Error|Exception))\b/u.exec(reason)?.[1];
    const brief = reason === ANSWER_REASON ? reason
      : kind ?? reason.split(/\s+/u).slice(0, 6).join(' ').replace(/[.;:,]+$/u, '');
    return `${movie.name}: failed (${brief}).`;
  };
  const shown = missing.slice(0, 3).map(line);
  return missing.length > 3 ? [...shown, `${missing.length - 3} more movies without a rate: see the summary file.`] : shown;
}

/** The progress line with the movies' status joined on: "6 of 6 movies tracked: 4 usable, 2 with caveats." */
export function progressWithStatus(progress: string, status: string | null): string[] {
  if (status === null) return [progress];
  return /^\d+ of \d+ movies tracked(?:, \d+ failed)?\.$/u.test(progress)
    ? [progress.replace(/\.$/u, `: ${status}.`)]
    : [progress, `Rates: ${status}.`];
}

/** reuseLine's warning in the reply: tracking by other code changes what the numbers mean; the date stays in the summary file. */
export function reuseCaveat(reused: string | null): string | null {
  return reused !== null && reused.includes('earlier version') ? 'Tracked by an earlier version; fresh true tracks again.' : null;
}

/** Movies with no growth rate to quote: failed, withheld or not measured. */
export function moviesWithoutRate(movies: readonly BatchMovie[]): BatchMovie[] {
  return movies.filter(movie => movie.state === 'failed' || (movie.state === 'tracked' && movie.growth?.medianUmMin == null));
}

/** The threshold in a few words when it changes what the numbers mean, else null. */
export function batchThresholdCaveat(manifest: BatchManifest): string | null {
  const { value, source } = manifest.threshold;
  if (source === 'per_movie') return 'No shared threshold: detection differs between movies.';
  if (source === 'given' && value !== null) {
    const outside = manifest.movies.filter(movie => movie.suggestion !== undefined
      && (value < movie.suggestion.plausibleRange[0] || value > movie.suggestion.plausibleRange[1]));
    if (outside.length > 0) return `Threshold ${value} outside ${outside.length === 1 ? '1 movie\'s' : `${outside.length} movies'`} plausible range.`;
  }
  return null;
}

export function thresholdLine(manifest: BatchManifest): string | null {
  const { value, source, range } = manifest.threshold;
  if (source === 'given' && value !== null) return `Threshold ${value} on every movie (given).`;
  if (source === 'common' && value !== null && range !== null) {
    return `Threshold ${value} on every movie, inside every movie's plausible range (${range[0]}–${range[1]}).`;
  }
  if (source === 'per_movie') {
    const own = manifest.movies.filter(movie => movie.suggestion !== undefined)
      .map(movie => `${movie.name} ${movie.suggestion!.plausibleRange.join('–')}`);
    return `No single threshold fits every movie, so each used its own suggestion; detection differs between movies. Plausible ranges: ${own.join('; ')}.`;
  }
  return null;
}

/**
 * The reply's lead. A reply from a running batch always starts "Still
 * running:", then names the step under way and the movie it is on, so an
 * assistant's loop has one sentence to look for and a person sees progress.
 */
export function progressLine(manifest: BatchManifest, running: boolean): string {
  const count = (state: BatchMovieState) => manifest.movies.filter(movie => movie.state === state).length;
  const total = manifest.movies.length;
  const tracked = count('tracked');
  const failed = count('failed');
  const left = total - tracked - failed;
  const done = `${tracked} of ${total} movies tracked${failed ? `, ${failed} failed` : ''}`;
  if (running) {
    // runBatch suggests every movie first, then tracks them, in list order.
    const suggesting = manifest.movies.findIndex(movie => movie.state === 'pending');
    const tracking = manifest.movies.findIndex(movie => movie.state === 'suggested');
    const step = suggesting >= 0 ? `measuring the detection threshold of movie ${suggesting + 1} of ${total} (${manifest.movies[suggesting]!.name})`
      : tracking >= 0 ? `tracking movie ${tracking + 1} of ${total} (${manifest.movies[tracking]!.name})`
        : 'drawing the table and plot';
    return `Still running: ${step}; ${done}. Send the same call again to wait for the rest.`;
  }
  return left > 0 ? `${done}, ${left} left. Send the same call again to continue.` : `${done}.`;
}

// ------------------------------------------------------- reused tracking

export function sameSource(left: BatchSource | undefined, right: BatchSource): boolean {
  return left !== undefined && left.python === right.python && left.connector === right.connector;
}

/** `PurePath.suffix`: the last dot-part of a name, '' for a dot file or a trailing dot. */
function pythonSuffix(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot > 0 && dot < name.length - 1 ? name.slice(dot) : '';
}

/**
 * The digest `mtrack._provenance.source_tree_sha256` gives the package in
 * `packageDirectory`: every .py and .json file outside __pycache__, in
 * pathlib's order (component by component), each as a 4-byte big-endian
 * length, its relative path and its bytes. Null when the folder cannot be read.
 */
export function pythonSourceDigest(packageDirectory: string): string | null {
  const files: string[][] = [];
  const walk = (parts: string[]): void => {
    for (const entry of readdirSync(join(packageDirectory, ...parts), { withFileTypes: true })) {
      const next = [...parts, entry.name];
      if (entry.isDirectory()) { walk(next); continue; }
      if (next.includes('__pycache__') || !['.py', '.json'].includes(pythonSuffix(entry.name))) continue;
      if (statSync(join(packageDirectory, ...next)).isFile()) files.push(next);
    }
  };
  try {
    walk([]);
    files.sort((left, right) => {
      for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
        if (left[index] !== right[index]) return left[index]! < right[index]! ? -1 : 1;
      }
      return left.length - right.length;
    });
    const digest = createHash('sha256');
    for (const parts of files) {
      const relative = Buffer.from(parts.join('/'), 'utf8');
      const length = Buffer.alloc(4);
      length.writeUInt32BE(relative.length);
      digest.update(length).update(relative).update(readFileSync(join(packageDirectory, ...parts)));
    }
    return digest.digest('hex');
  } catch {
    return null;
  }
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const dayText = (date: Date): string => `${date.getDate()} ${MONTHS[date.getMonth()]} ${date.getFullYear()}`;

/**
 * One sentence when a call answers from movies tracked before its job began:
 * when they were tracked, and whether the running code is the code that
 * tracked them. `trackedOn` gives the date of a movie whose batch predates
 * trackedAt (the result file's modification time). Tracking by this same code
 * is named only in a finished reply, so a batch resumed by a new process does
 * not repeat it on every poll; tracking by other code is named every time.
 * Null when there is nothing to say.
 */
export function reuseLine(manifest: BatchManifest, since: number, current: BatchSource, trackedOn: (movie: BatchMovie) => Date | null, finished: boolean): string | null {
  const reused = manifest.movies.filter(movie => movie.state === 'tracked'
    && (movie.trackedAt === undefined || !(Date.parse(movie.trackedAt) >= since)));
  if (reused.length === 0) return null;
  const dates = reused.map(movie => (movie.trackedAt === undefined ? trackedOn(movie) : new Date(movie.trackedAt)))
    .filter((date): date is Date => date !== null && Number.isFinite(date.getTime()))
    .sort((left, right) => left.getTime() - right.getTime());
  const days = [...new Set(dates.map(dayText))];
  const when = days.length === 0 ? 'earlier' : days.length === 1 ? `on ${days[0]}` : `between ${days[0]} and ${days.at(-1)}`;
  const tracked = manifest.movies.filter(movie => movie.state === 'tracked').length;
  const who = reused.length === tracked ? (tracked === 1 ? 'The movie was' : `All ${tracked} movies were`) : `${reused.length} of ${tracked} movies were`;
  if (reused.every(movie => sameSource(movie.source, current))) return finished ? `${who} tracked ${when} by this same version and reused.` : null;
  return `${who} tracked ${when} by an earlier version; track again with fresh true.`;
}

// ------------------------------------------------------------- long calls
//
// The same host limit binds any single tool that can run past 45 s on a
// large movie (mt_track first). Those tools run as a job keyed by the tool
// and its arguments: a call that finishes inside the wait replies as it
// always did, a call that does not replies with one line, and the same call
// sent again attaches to the job instead of starting the work again.

/**
 * Wait for a job until it settles, `ms` passes, or the caller's request is
 * cancelled, whichever is first. mt_track_many and every long call wait
 * through this one helper.
 */
export async function waitForJob(done: Promise<unknown>, ms: number, signal: AbortSignal): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let onAbort: (() => void) | undefined;
  try {
    await Promise.race([
      done.then(() => undefined, () => undefined),
      new Promise<void>(resolve => { timer = setTimeout(resolve, Math.max(0, ms)); }),
      new Promise<void>(resolve => {
        if (signal.aborted) { resolve(); return; }
        onAbort = () => resolve();
        signal.addEventListener('abort', onAbort, { once: true });
      }),
    ]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    if (onAbort !== undefined) signal.removeEventListener('abort', onAbort);
  }
}

/** Every running job's own controller, so stopAllJobs can end their Python processes. */
const LIVE_JOBS = new Set<AbortController>();
let shuttingDown = false;

/** A controller for work that outlives its call. Release it when the work settles. */
export function jobController(): AbortController {
  if (shuttingDown) throw new Error('The connector is shutting down; send the call again once it restarts.');
  const controller = new AbortController();
  LIVE_JOBS.add(controller);
  return controller;
}

export function releaseJob(controller: AbortController): void {
  LIVE_JOBS.delete(controller);
}

/**
 * Abort every running job and refuse new ones. The connector calls this when
 * the host closes it: nothing can collect a job's reply after that, and its
 * Python process runs in its own process group, so it would otherwise keep
 * running unseen.
 */
export function stopAllJobs(): number {
  shuttingDown = true;
  for (const controller of LIVE_JOBS) controller.abort();
  return LIVE_JOBS.size;
}

/** Resolves once every job has settled (its Python process ended), or after `ms`. */
export async function jobsSettled(ms: number): Promise<void> {
  const until = Date.now() + ms;
  while (LIVE_JOBS.size > 0 && Date.now() < until) {
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

/** Identity and freshness of a file: same file, same size, same content time. */
type FileStamp = { dev: bigint; ino: bigint; size: bigint; mtimeNs: bigint; companions: string } | null;

function stampOf(path: string): FileStamp {
  try {
    const stat = statSync(path, { bigint: true });
    return stat.isFile() ? { dev: stat.dev, ino: stat.ino, size: stat.size, mtimeNs: stat.mtimeNs, companions: movieCompanionStamp(path) } : null;
  } catch {
    return null;
  }
}

function sameStamp(left: FileStamp, right: FileStamp): boolean {
  if (left === null || right === null) return left === right;
  return left.dev === right.dev && left.ino === right.ino && left.size === right.size && left.mtimeNs === right.mtimeNs
    && left.companions === right.companions;
}

/**
 * The key of one call: the tool and its arguments, key order ignored, with
 * each input path replaced by its real path so two spellings of one file
 * share a job.
 */
export function callKey(tool: string, args: unknown, inputs: readonly string[] = []): string {
  const real = new Map(inputs.map(path => {
    try { return [path, realpathSync(path)] as const; } catch { return [path, path] as const; }
  }));
  const swap = (value: unknown): unknown => {
    if (typeof value === 'string') return real.get(value.trim()) ?? value;
    if (Array.isArray(value)) return value.map(swap);
    if (value !== null && typeof value === 'object') {
      return Object.fromEntries(Object.entries(value as Record<string, unknown>).map(([key, entry]) => [key, swap(entry)]));
    }
    return value;
  };
  return createHash('sha256').update(canonicalJson({ tool, args: swap(args) })).digest('hex');
}

export type CallOutcome<T> =
  | { done: true; value: T }
  | { done: false; label: string; elapsedMs: number; restartedBecause: string | null; stopping: boolean };

interface CallJob<T, W> {
  readonly label: string;
  readonly startedAt: number;
  readonly inputs: readonly { path: string; stamp: FileStamp }[];
  /** Files the reply names, stamped when the job finished. */
  outputs: { path: string; stamp: FileStamp }[];
  controller: AbortController;
  /** Calls waiting on the job now; the newest receives its progress. */
  readonly waiters: W[];
  done: Promise<void>;
  settled: boolean;
  finishedAt: number;
  /** Why the job was stopped; a stopped job is never answered from. */
  stopped: string | null;
  outcome?: { value: T } | { error: unknown };
}

const CANCELLED = 'its call was cancelled';
/** Restarts one call may make before it replies, so a file that keeps changing cannot spin it. */
const MAX_ROUNDS = 4;

/** The first input that changed since the job started, or output since it finished. */
function changedFile(job: { inputs: readonly { path: string; stamp: FileStamp }[]; outputs: readonly { path: string; stamp: FileStamp }[] }): string | null {
  const changed = [...job.inputs, ...job.outputs].find(file => !sameStamp(file.stamp, stampOf(file.path)));
  return changed === undefined ? null : `${basename(changed.path)} changed`;
}

/**
 * Jobs for long single calls, one per key. A job is answered once: the call
 * that sees it finish collects it, and the next identical call starts afresh.
 * A finished job nobody collected is kept for `keepFinishedMs`, then dropped;
 * before it is collected, its input files and the files its reply names must
 * be unchanged, or the work starts over.
 */
export class CallJobs<T, W> {
  private readonly jobs = new Map<string, CallJob<T, W>>();

  constructor(private readonly keepFinishedMs = 10 * 60_000) {}

  async run(request: {
    key: string;
    /** What is running, for the reply: "mt_track on cell1.tif". */
    label: string;
    /** Files the answer depends on; a job whose file changed is stopped, not answered from. */
    inputs: readonly string[];
    /** Files a finished reply names; if one changes before it is collected, the work starts over. */
    outputs?: (value: T) => readonly string[];
    /**
     * A finished reply that stands even though an input changed: a refusal the
     * tool wrote because it saw the change itself. Started over, the call
     * would answer from the second run instead, for example "output_path
     * already exists" in place of "a curation input changed while Python was
     * applying it".
     */
    final?: (value: T) => boolean;
    waitMs: number;
    /** The caller's cancellation. When every waiting call is cancelled, the job stops. */
    signal: AbortSignal;
    waiter: W;
    start: (signal: AbortSignal, currentWaiter: () => W | undefined) => Promise<T>;
  }): Promise<CallOutcome<T>> {
    const calledAt = Date.now();
    const remaining = () => request.waitMs - (Date.now() - calledAt);
    for (const [key, job] of this.jobs) {
      if (job.settled && calledAt - job.finishedAt > this.keepFinishedMs) this.jobs.delete(key);
    }
    let restartedBecause: string | null = null;
    const running = (job: CallJob<T, W>, stopping: boolean): CallOutcome<T> => ({
      done: false, label: job.label, elapsedMs: Date.now() - job.startedAt,
      restartedBecause: stopping ? job.stopped : restartedBecause, stopping,
    });
    // A loop, because the job found may have been stopped (an input changed,
    // or every caller cancelled), and a stopped job is waited out and
    // replaced; another call may already have started the replacement.
    for (let round = 0; ; round += 1) {
      const found = this.jobs.get(request.key);
      if (found !== undefined && found.stopped === null) {
        const changed = changedFile(found);
        if (changed !== null) {
          found.stopped = changed;
          found.controller.abort();
        }
      }
      if (found !== undefined && found.stopped !== null) {
        if (found.stopped !== CANCELLED) restartedBecause = found.stopped;
        // Started again only once the stopped job has let go of its output files.
        await waitForJob(found.done, remaining(), request.signal);
        if (!found.settled || round >= MAX_ROUNDS) return running(found, true);
        if (this.jobs.get(request.key) === found) this.jobs.delete(request.key);
        continue;
      }
      // A new job counts its first caller as waiting before it starts, so the
      // progress it reports at once reaches that caller.
      const current = found ?? this.start(request);
      if (found !== undefined) current.waiters.push(request.waiter);
      const leave = () => {
        const index = current.waiters.indexOf(request.waiter);
        if (index >= 0) current.waiters.splice(index, 1);
      };
      // Leaves at once, so two calls cancelled together still see that no
      // caller is left; a call whose wait merely ran out leaves the job running.
      const onCancel = () => {
        leave();
        if (current.waiters.length === 0 && !current.settled && current.stopped === null) {
          current.stopped = CANCELLED;
          current.controller.abort();
        }
      };
      request.signal.addEventListener('abort', onCancel, { once: true });
      if (request.signal.aborted) onCancel();
      try {
        await waitForJob(current.done, remaining(), request.signal);
      } finally {
        request.signal.removeEventListener('abort', onCancel);
        leave();
      }
      if (!current.settled || current.outcome === undefined || request.signal.aborted) return running(current, false);
      if (current.stopped === null) {
        const changed = changedFile(current);
        if (changed !== null && 'value' in current.outcome && request.final?.(current.outcome.value) === true) {
          if (this.jobs.get(request.key) === current) this.jobs.delete(request.key);
          return { done: true, value: current.outcome.value };
        }
        current.stopped = changed;
      }
      if (current.stopped !== null) {
        if (round >= MAX_ROUNDS) return running(current, false);
        continue;
      }
      if (this.jobs.get(request.key) === current) this.jobs.delete(request.key);
      if ('error' in current.outcome) throw current.outcome.error;
      return { done: true, value: current.outcome.value };
    }
  }

  private start(request: Parameters<CallJobs<T, W>['run']>[0]): CallJob<T, W> {
    const job: CallJob<T, W> = {
      label: request.label,
      startedAt: Date.now(),
      inputs: request.inputs.map(path => ({ path, stamp: stampOf(path) })),
      outputs: [],
      controller: new AbortController(),
      waiters: [request.waiter],
      done: Promise.resolve(),
      settled: false,
      finishedAt: 0,
      stopped: null,
    };
    let running: Promise<T>;
    try {
      job.controller = jobController();
      running = request.start(job.controller.signal, () => job.waiters.at(-1));
    } catch (error) {
      running = Promise.reject(error);
    }
    job.done = running.then(
      value => {
        job.outcome = { value };
        try {
          job.outputs = [...new Set(request.outputs?.(value) ?? [])]
            .map(path => ({ path, stamp: stampOf(path) }))
            .filter(file => file.stamp !== null);
        } catch { /* A reply whose files cannot be listed is collected as it is. */ }
      },
      (error: unknown) => { job.outcome = { error }; },
    ).finally(() => {
      job.settled = true;
      job.finishedAt = Date.now();
      releaseJob(job.controller);
    });
    this.jobs.set(request.key, job);
    return job;
  }
}

/** What a long call sends while its job runs; the same call sent again collects the result. */
export const stillRunningSchema = z.object({
  label: z.string().max(4000),
  seconds: z.number().int().nonnegative(),
  restartedBecause: z.string().max(4000).nullable(),
  stopping: z.boolean(),
}).strict();

/**
 * A long tool's output schema that also takes the still-running reply, so that
 * reply needs no error mark (an assistant reads the mark as a failure). The SDK
 * takes only an object schema and needs structured content on every reply that
 * is not an error, so this is one object: each field of `schema` optional, plus
 * `stillRunning`. A refinement checks a finished reply against `schema` exactly.
 */
export function orStillRunning(schema: z.ZodObject): z.ZodObject {
  const shape: Record<string, z.ZodType> = { stillRunning: stillRunningSchema.optional() };
  for (const [key, value] of Object.entries(schema.shape)) shape[key] = (value as z.ZodType).optional();
  return z.looseObject(shape).superRefine((value, context) => {
    const record = value as Record<string, unknown>;
    if (record['stillRunning'] !== undefined) {
      if (Object.keys(record).some(key => key !== 'stillRunning' && record[key] !== undefined)) {
        context.addIssue({ code: 'custom', message: 'A still-running reply carries nothing else.' });
      }
      return;
    }
    const parsed = schema.safeParse(value);
    if (!parsed.success) for (const issue of parsed.error.issues) context.addIssue({ code: 'custom', path: issue.path, message: issue.message });
  });
}

/** The whole reply of a call that did not finish inside the wait: one line. */
export function stillRunningLine(outcome: { label: string; elapsedMs: number; restartedBecause: string | null; stopping: boolean }): string {
  const seconds = Math.max(1, Math.round(outcome.elapsedMs / 1000));
  if (outcome.stopping) {
    return `Stopping the earlier ${outcome.label}: ${outcome.restartedBecause ?? 'it was stopped'}. Send the same call again to start it over.`;
  }
  const restarted = outcome.restartedBecause === null ? '' : `, started over because ${outcome.restartedBecause}`;
  return `Still running: ${outcome.label}, ${seconds} s so far${restarted}. Send the same call again to get the result.`;
}

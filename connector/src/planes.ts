/**
 * mt_track_planes: one call surveys every z plane of a stack, ranks the
 * planes, tracks the best ones (or the planes named, or all) and returns a
 * table and a gallery page with the tracked planes side by side. The work is
 * `python -m mtrack planes` (python/src/mtrack/planes.py). It runs behind the
 * server's job helper (longCall): a reply that is not finished says how many
 * planes are done, read from the run's planes.json, and the same call collects.
 */
import { createHash } from 'node:crypto';
import { existsSync, lstatSync, readFileSync, realpathSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import type { RequestHandlerExtra } from '@modelcontextprotocol/sdk/shared/protocol.js';
import type { CallToolResult, ServerNotification, ServerRequest } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import { batchWaitMs, callKey, orStillRunning, pythonSourceDigest } from './batch.js';
import { movieCompanionStamp } from './file-hash.js';
import { MTRACK_LIMITS } from './limits.js';
import { buildPythonCodeArgv, buildPythonModuleArgv, childEnvironment, resolveInterpreterForRequest, runPython } from './python.js';
import { diagnosticTail } from './text.js';
import { type Series, seriesArgument, seriesInput, seriesSelectionLine, throwIfAnswer } from './microscope.js';

export const TRACK_PLANES_TOOL = 'mt_track_planes';

export const TRACK_PLANES_DESCRIPTION
  = 'Use when the person has a z-stack and asks to track every plane, compare planes or find the best one. '
  + 'Ranks every plane by comets found, tracks the best three (or named planes, or all) in 2-D, '
  + 'and returns a table and a side-by-side page with a 3D view. '
  + '"Still running" is not the result: send the same call again.';

type ToolExtra = RequestHandlerExtra<ServerRequest, ServerNotification>;

/** What the tool needs from the server that registers it. */
export interface TrackPlanesDeps {
  readonly root: string;
  readonly longCall: (
    tool: string, args: Record<string, unknown>, hostExtra: ToolExtra,
    inputs: readonly (string | undefined)[], run: (extra: ToolExtra) => Promise<CallToolResult>,
    waitMs?: number,
  ) => Promise<CallToolResult>;
  readonly timedWithProgress: (tool: string, extra: ToolExtra, run: () => Promise<CallToolResult>) => Promise<CallToolResult>;
  /** A new managed folder for this run's files. */
  readonly runDirectory: () => string;
  /** The checked absolute path of the movie argument. */
  readonly moviePath: (raw: string) => string;
  readonly failure: (error: unknown) => CallToolResult;
}

/**
 * The app ends a tool call at 60 s. A planes call answers within 55 s of
 * arriving, the result if the job ends by then, so the person approves as
 * few calls as the job's length allows.
 */
export const PLANES_CALL_MS = 55_000;

/**
 * How long this call waits for the job: MTRACK_BATCH_WAIT_MS when it is set,
 * else what is left of PLANES_CALL_MS since the call arrived.
 */
export function planesWaitMs(arrivedAt: number, environment: NodeJS.ProcessEnv = process.env, now = Date.now()): number {
  const raw = environment['MTRACK_BATCH_WAIT_MS']?.trim();
  if (raw !== undefined && raw !== '') return batchWaitMs(environment);
  return Math.max(1000, PLANES_CALL_MS - (now - arrivedAt));
}

/** This bundle's digest, read once: the connector code that is running. */
const connectorDigest = (() => {
  try { return createHash('sha256').update(readFileSync(fileURLToPath(import.meta.url))).digest('hex'); } catch { return 'unknown'; }
})();

/** Prints the folder of the mtrack package this Python imports, without running the package. */
const FIND_MTRACK = 'import importlib.util, os; s = importlib.util.find_spec("mtrack"); '
  + 'print(os.path.realpath(os.path.dirname(s.origin)) if s is not None and s.origin else "")';

/**
 * The folder of the mtrack package a run imports, asked once per call of the
 * Python, environment and argument style the run uses: a configured source, a
 * site package or an editable install alike. Undefined when Python cannot say.
 */
async function importedPackage(root: string, signal: AbortSignal): Promise<string | undefined> {
  try {
    const interpreter = await resolveInterpreterForRequest(process.env, root, signal);
    const outcome = await runPython(interpreter.path, buildPythonCodeArgv(FIND_MTRACK), {
      cwd: root, env: childEnvironment(root), timeoutMs: 60_000, signal,
    });
    if (outcome.timedOut || outcome.exitCode !== 0) return undefined;
    const folder = outcome.stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1);
    return folder !== undefined && existsSync(join(folder, '__init__.py')) ? folder : undefined;
  } catch {
    return undefined;
  }
}

/**
 * The code a run uses: the digest of the mtrack package it imports and this
 * bundle's digest. Undefined when either cannot be read; a result is then
 * neither kept nor reused.
 */
function codeVersion(packageFolder: string | undefined): string | undefined {
  if (packageFolder === undefined || connectorDigest === 'unknown') return undefined;
  const digest = pythonSourceDigest(packageFolder);
  return digest === null ? undefined : `${digest} ${connectorDigest}`;
}

export const trackPlanesInput = z.object({
  movie_path: z.string().min(1).max(MTRACK_LIMITS.maxPathChars)
    .describe('Absolute path of the z-stack movie.'),
  planes: z.union([z.enum(['best', 'all']), z.array(z.number().int().min(0).max(9999)).min(1).max(200)]).optional()
    .describe('best (default), all (slow), or plane numbers such as [0, 10, 25], counted from 0.'),
  best: z.number().int().min(1).max(20).optional()
    .describe('How many top-ranked planes to track when planes is best. Default 3.'),
  merged: z.boolean().optional()
    .describe('Also track all planes merged into one image (brightest pixel). Default false.'),
  axes: z.string().regex(/^[A-Za-z]{2,8}$/u).optional()
    .describe('Axis letters when the file mislabels them, for example TZYX.'),
  channel: z.number().int().min(0).max(255).optional()
    .describe('Channel to track, counted from 0. Default 0.'),
  series: seriesInput,
  pixel_size_um: z.number().positive().max(100).optional()
    .describe('Micrometres per pixel, only when the person stated it.'),
  frame_interval_s: z.number().positive().max(86_400).optional()
    .describe('Seconds between frames, only when the person stated it.'),
  timeout_s: z.number().int().min(10).max(3600).optional()
    .describe('Time limit in seconds for the whole job; the default grows with the planes tracked.'),
}).strict();

type TrackPlanesArgs = z.infer<typeof trackPlanesInput>;

const planeRow = z.object({
  plane: z.union([z.number().int(), z.literal('merged')]),
  rank: z.number().int().nullable(),
  survey_rank: z.number().int().nullable().optional(),
  comets_per_frame: z.number().nullable(),
  signal: z.number().nullable(),
  tracked: z.boolean(),
  status: z.string().optional(),
  growth_rate_um_min: z.number().nullable().optional(),
  n_segments: z.number().int().nullable().optional(),
  n_tracks: z.number().int().optional(),
  result: z.string().optional(),
  viewer_bundle: z.string().optional(),
}).passthrough();

export const trackPlanesResultSchema = z.object({
  schema: z.literal('mtrack.planes.v1'),
  file: z.string(),
  movie: z.string(),
  n_z_planes: z.number().int(),
  n_frames: z.number().int(),
  survey_frames: z.array(z.number().int()),
  ranked: z.array(z.number().int()),
  best_plane: z.number().int().nullable(),
  best_sentence: z.string(),
  planes: z.array(planeRow),
  table_csv: z.string(),
  columns_txt: z.string().optional(),
  gallery_html: z.string().nullable(),
  seconds: z.object({ survey: z.number(), total: z.number() }),
  reply: z.array(z.string()),
}).passthrough();

/** Where each running call writes its progress, by the job key longCall uses. */
const progressFiles = new Map<string, string>();

function keyOf(args: TrackPlanesArgs): string {
  return callKey(TRACK_PLANES_TOOL, args, [args.movie_path.trim()]);
}

/** A file's size and modification time: mt_track_many's test of "the same movie". */
type Stamp = { path: string; size: number; mtimeMs: number; companions: string };

function stampOf(path: string): Stamp | null {
  try {
    const stat = statSync(path);
    return stat.isFile() ? { path, size: stat.size, mtimeMs: stat.mtimeMs, companions: movieCompanionStamp(path) } : null;
  } catch {
    return null;
  }
}

const sameStamp = (stamp: Stamp): boolean => {
  const now = stampOf(stamp.path);
  return now !== null && now.size === stamp.size && now.mtimeMs === stamp.mtimeMs && now.companions === stamp.companions;
};

/**
 * Finished results by call key. The job helper answers a job once and drops
 * it, so without this the same call sent after the result (an assistant's
 * polling code that missed the answer) tracked every plane again. A result is
 * kept while the movie, every file the reply names and the code that made it
 * are unchanged.
 */
interface FinishedPlanes {
  readonly reply: CallToolResult;
  readonly report: z.infer<typeof trackPlanesResultSchema>;
  readonly madeAt: Date;
  readonly files: readonly Stamp[];
  /** The code that made it: codeVersion() when the run started. */
  readonly code: string;
  /** False until a call has returned this result as its own. */
  collected: boolean;
}

const finishedPlanes = new Map<string, FinishedPlanes>();
const MAX_FINISHED = 32;

/** Calls whose kept result was made by other code: their next run says it tracked again. */
const staleCode = new Set<string>();
const MAX_STALE = 32;

function keptResult(key: string, code: string | undefined): FinishedPlanes | undefined {
  const kept = finishedPlanes.get(key);
  // Code that cannot be identified is never taken for the code that made it.
  if (kept !== undefined && (code === undefined || !kept.files.every(sameStamp))) {
    finishedPlanes.delete(key);
    return undefined;
  }
  if (kept !== undefined && kept.code !== code) {
    finishedPlanes.delete(key);
    staleCode.add(key);
    while (staleCode.size > MAX_STALE) staleCode.delete(staleCode.values().next().value!);
    return undefined;
  }
  return kept;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "Earlier result: tracked at 13:41 on 17 Nov 2026 and reused." */
export function reusedLine(madeAt: Date): string {
  const clock = `${String(madeAt.getHours()).padStart(2, '0')}:${String(madeAt.getMinutes()).padStart(2, '0')}`;
  return `Earlier result: tracked at ${clock} on ${madeAt.getDate()} ${MONTHS[madeAt.getMonth()]} ${madeAt.getFullYear()} and reused.`;
}

/** The line a new run gives when the kept result was made by other code. */
export const TRACKED_AGAIN_LINE = 'Tracked again: the mtrack code changed after the earlier result.';

/** "12 of 51 planes surveyed" from the run's planes.json, or ''. */
export function progressLine(manifestPath: string | undefined): string {
  if (manifestPath === undefined || !existsSync(manifestPath)) return '';
  try {
    if (statSync(manifestPath).size > 4_000_000) return '';
    const state = JSON.parse(readFileSync(manifestPath, 'utf8')) as Record<string, unknown>;
    const nZ = state['n_z_planes'];
    if (typeof nZ !== 'number') return '';
    if (state['stage'] === 'survey') return `${Number(state['surveyed'] ?? 0)} of ${nZ} planes surveyed`;
    if (state['stage'] === 'track') return `${nZ} planes surveyed, ${Number(state['tracked'] ?? 0)} of ${Number(state['to_track'] ?? 0)} tracked`;
    if (state['stage'] === 'gallery') return `${nZ} planes surveyed, ${Number(state['tracked'] ?? 0)} tracked, building the page`;
  } catch {
    // A manifest mid-write: say nothing rather than guess.
  }
  return '';
}

export function buildTrackPlanesArgv(args: TrackPlanesArgs, moviePath: string, outDir: string): string[] {
  const planes = args.planes === undefined ? 'best' : Array.isArray(args.planes) ? args.planes.join(',') : args.planes;
  const argv = ['planes', '--json', '--out', outDir, `--planes=${planes}`];
  if (args.best !== undefined) argv.push('--best', String(args.best));
  if (args.merged === true) argv.push('--merged');
  if (args.axes !== undefined) argv.push('--axes', args.axes.toUpperCase());
  if (args.channel !== undefined) argv.push('--channel', String(args.channel));
  if (args.series !== undefined) argv.push(`--series=${seriesArgument(args.series)}`);
  if (args.pixel_size_um !== undefined) argv.push('--pixel-size-um', String(args.pixel_size_um));
  if (args.frame_interval_s !== undefined) argv.push('--frame-interval-s', String(args.frame_interval_s));
  argv.push('--', moviePath);
  return buildPythonModuleArgv('mtrack', argv);
}

const replyWords = (lines: readonly string[]): number => lines.join(' ').split(/\s+/u).filter(Boolean).length;

/**
 * The reply text: the answer, `reused` when the run is an earlier one, as
 * many table rows as fit in 60 words, the page's 3D view, one next step,
 * then the files. Every line it leaves out (the survey and spread
 * sentences, the other rows) is in planes-summary.txt, written beside
 * planes.csv and listed first.
 */
export function trackPlanesText(report: z.infer<typeof trackPlanesResultSchema>, reused?: string): string {
  const next = report.gallery_html === null ? []
    : ['Next: save planes-gallery.html as an artifact; open one plane in full with mt_view on its viewer file.'];
  const summary = [...report.reply, ...(reused === undefined ? [] : [reused]), ...next];
  const summaryPath = join(dirname(report.table_csv), 'planes-summary.txt');
  let written = false;
  try { writeFileSync(summaryPath, `${summary.join('\n')}\n`); written = true; } catch { written = false; }
  const files = [
    ...(written ? [summaryPath] : []),
    ...(report.gallery_html === null ? [] : [report.gallery_html]),
    report.table_csv,
    ...(report.columns_txt === undefined ? [] : [report.columns_txt]),
    ...report.planes.flatMap(row => (row.tracked ? [row.result, row.viewer_bundle] : []))
      .filter((path): path is string => typeof path === 'string'),
  ];
  // Without its summary file the reply keeps every line.
  if (!written) return [...summary, '', 'Files', ...files].join('\n');
  const [answer = '', ...rest] = report.reply;
  const surveyed = rest.findIndex(line => line.startsWith('Surveyed '));
  const [header, ...after] = surveyed < 0 ? [] : rest.slice(surveyed + 1);
  // Numbered plane rows only: Python's own "41 more tracked planes" line counts what its table left out, not this reply.
  const rows = after.filter(line => /^\d/u.test(line));
  // The merged projection is not a plane: its row follows the planes when it fits, else the last line names it.
  const merged = after.find(line => /^merged\b/u.test(line));
  // The planes left out are counted against planes.csv, which has a row for every plane in the report.
  const numbered = report.planes.filter(row => typeof row.plane === 'number').length;
  const leftOut = (shown: readonly string[], withMerged: boolean): string[] => {
    const left = Math.max(numbered, rows.length) - shown.length;
    const named = [...(left > 0 ? [`${left} more ${left === 1 ? 'plane' : 'planes'}`] : []),
      ...(merged === undefined || withMerged ? [] : ['the merged projection'])].join(' and ');
    return named === '' ? [] : [`${named.charAt(0).toUpperCase()}${named.slice(1)}: planes.csv.`];
  };
  const lines = (shown: readonly string[], withMerged: boolean) =>
    [header ?? '', ...shown, ...(withMerged && merged !== undefined ? [merged] : []), ...leftOut(shown, withMerged)];
  const opened = seriesSelectionLine(report.series);
  const head = [answer, ...(opened ? [opened] : []), ...(reused === undefined ? [] : [reused])];
  const shortNext = report.gallery_html === null ? [] : ['Next: save planes-gallery.html as an artifact.'];
  // Python's line saying the page has a 3D view of the stack (planes.VIEW_3D_LINE) stays above the next step.
  const view3d = report.reply.filter(line => line.startsWith('The page\'s 3D button '));
  const fits = (table: readonly string[]) => replyWords([...head, ...table, ...view3d, ...shortNext]) <= 60;
  let shown: string[] = [];
  while (shown.length < rows.length && fits(lines(rows.slice(0, shown.length + 1), false))) shown = rows.slice(0, shown.length + 1);
  const withMerged = merged !== undefined && fits(lines(shown, true));
  const table = header === undefined ? []
    : shown.length === 0 ? ['Each plane\'s row: planes.csv.']
      : lines(shown, withMerged);
  return [...head, ...table, ...view3d, ...shortNext, '', 'Files', ...files].join('\n');
}

/**
 * What a movie file holds, from one time point: the reply lines and the
 * fields (axes, frames, z planes, channels, size, calibration found or
 * missing, rough tracking time). For mt_open_movie on a movie and mt_suggest.
 * `axes` is the call's override of the file's axis letters, read the same way.
 */
export async function describeMovieFile(
  root: string, moviePath: string, signal: AbortSignal, axes?: string, series?: Series,
): Promise<{ lines: string[]; report: Record<string, unknown> }> {
  const interpreter = await resolveInterpreterForRequest(process.env, root, signal);
  const argv = ['planes', '--describe', '--json', ...(axes === undefined ? [] : ['--axes', axes.toUpperCase()]),
    ...(series === undefined ? [] : [`--series=${seriesArgument(series)}`])];
  const outcome = await runPython(interpreter.path, buildPythonModuleArgv('mtrack', [...argv, '--', moviePath]), {
    cwd: root, env: childEnvironment(root), timeoutMs: Math.min(MTRACK_LIMITS.maxTrackTimeoutMs, 60_000), signal,
  });
  // Python's answer about the file (the images it holds, a reader to install) is passed on whole.
  throwIfAnswer(outcome);
  // Exit 2 prints the file's refusal as a report; any other failure has none to read.
  if (outcome.exitCode !== 0 && outcome.exitCode !== 2) {
    throw new Error(`mtrack planes --describe stopped (exit ${String(outcome.exitCode)}).`);
  }
  const line = outcome.stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1) ?? '';
  const report = JSON.parse(line) as Record<string, unknown>;
  const lines = Array.isArray(report['lines']) ? report['lines'].filter((entry): entry is string => typeof entry === 'string') : [];
  return { lines, report };
}

/** The stack's plane count from one time point, or null when the file does not say. */
async function planeCount(root: string, moviePath: string, args: TrackPlanesArgs, signal: AbortSignal): Promise<number | null> {
  const argv = ['planes', '--describe', '--json'];
  if (args.axes !== undefined) argv.push('--axes', args.axes.toUpperCase());
  if (args.channel !== undefined) argv.push('--channel', String(args.channel));
  if (args.series !== undefined) argv.push(`--series=${seriesArgument(args.series)}`);
  const interpreter = await resolveInterpreterForRequest(process.env, root, signal);
  const outcome = await runPython(interpreter.path, buildPythonModuleArgv('mtrack', [...argv, '--', moviePath]), {
    cwd: root, env: childEnvironment(root), timeoutMs: Math.min(MTRACK_LIMITS.maxTrackTimeoutMs, 60_000), signal,
  });
  // Python's answer (which image, a reader to install) is the reply; the survey does not run.
  throwIfAnswer(outcome);
  if (outcome.exitCode !== 0) return null;
  try {
    const report = JSON.parse(outcome.stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1) ?? '') as Record<string, unknown>;
    const nZ = report['n_z_planes'];
    return typeof nZ === 'number' && Number.isInteger(nZ) && nZ > 0 ? nZ : null;
  } catch {
    return null;
  }
}

/**
 * Every file the report names lies in this run's own folder and is a plain
 * file, the checks mt_track's outputs pass; a report naming anything else is
 * refused rather than handed on.
 */
function assertInsideRunFolder(outDir: string, paths: readonly (string | null | undefined)[]): void {
  const folder = realpathSync(outDir);
  for (const path of paths) {
    if (typeof path !== 'string') continue;
    let plain = false;
    try {
      const entry = lstatSync(path);
      const parent = realpathSync(dirname(path));
      plain = entry.isFile() && entry.nlink === 1 && (parent === folder || parent.startsWith(folder + sep));
    } catch { /* A missing file is not in the folder. */ }
    if (!plain) throw new Error(`mtrack planes named a file outside its own folder, so nothing is returned: ${path}.`);
  }
}

export function registerTrackPlanes(server: McpServer, deps: TrackPlanesDeps): void {
  const body = (args: TrackPlanesArgs, extra: ToolExtra, packageFolder: string | undefined): Promise<CallToolResult> => deps.timedWithProgress(TRACK_PLANES_TOOL, extra, async () => {
    const key = keyOf(args);
    try {
      const moviePath = deps.moviePath(args.movie_path);
      if (Array.isArray(args.planes)) {
        // A plane out of range is refused before the survey, which takes minutes.
        const nZ = await planeCount(deps.root, moviePath, args, extra.signal);
        const outside = nZ === null ? undefined : args.planes.find(plane => plane >= nZ);
        if (outside !== undefined) throw new Error(`No plane ${outside}: this stack has ${nZ} planes, numbered 0 to ${nZ! - 1}.`);
      }
      const movieBefore = stampOf(moviePath);
      // The code at the start of the run: an edit during it leaves the result unkept.
      const codeBefore = codeVersion(packageFolder);
      const outDir = deps.runDirectory();
      progressFiles.set(key, join(outDir, 'planes.json'));
      const interpreter = await resolveInterpreterForRequest(process.env, deps.root, extra.signal);
      // The limit is per tracking run, and this job is several: one per three planes, and ten for all.
      const runs = args.planes === 'all' ? 10 : Math.max(1, Math.ceil((Array.isArray(args.planes) ? args.planes.length : args.best ?? 3) / 3));
      const timeoutMs = args.timeout_s === undefined ? runs * MTRACK_LIMITS.maxTrackTimeoutMs
        : Math.min(runs * MTRACK_LIMITS.maxTrackTimeoutMs, args.timeout_s * 1000);
      const outcome = await runPython(interpreter.path, buildTrackPlanesArgv(args, moviePath, outDir), {
        cwd: deps.root, env: childEnvironment(deps.root), timeoutMs, signal: extra.signal,
      });
      if (outcome.timedOut) {
        const done = progressLine(join(outDir, 'planes.json'));
        throw new Error(`Stopped after ${Math.round(timeoutMs / 1000)} s${done === '' ? '' : ` with ${done}`}. Name fewer planes with planes or best.`);
      }
      if (outcome.exitCode !== 0) {
        throwIfAnswer(outcome);
        throw new Error(diagnosticTail(outcome.stderr, 1800).replace(/^error: /gmu, '').trim() || `mtrack planes stopped (exit ${String(outcome.exitCode)}).`);
      }
      const line = outcome.stdout.split('\n').map(entry => entry.trim()).filter(Boolean).at(-1) ?? '';
      const report = trackPlanesResultSchema.parse(JSON.parse(line));
      assertInsideRunFolder(outDir, [report.table_csv, report.columns_txt, report.gallery_html,
        ...report.planes.flatMap(row => [row.result, row.viewer_bundle])]);
      // The page stays a file the reply names. Inline it was 9 MB for all 51
      // planes of the demo stack (116 KB for its template alone), more than the
      // app's assistant could parse; the reply keeps the answer, table and paths.
      const content: CallToolResult['content'] = [{
        type: 'text', text: trackPlanesText(report, staleCode.has(key) ? TRACKED_AGAIN_LINE : undefined),
      }];
      staleCode.delete(key);
      const reply: CallToolResult = { structuredContent: report, content };
      // Kept for the same call sent again, unless the movie changed during the run.
      const files = [moviePath, report.table_csv, report.gallery_html,
        ...report.planes.flatMap(row => [row.result, row.viewer_bundle])]
        .filter((path): path is string => typeof path === 'string').map(stampOf);
      if (movieBefore !== null && sameStamp(movieBefore) && files.every(stamp => stamp !== null)
          && codeBefore !== undefined && codeVersion(packageFolder) === codeBefore) {
        finishedPlanes.delete(key);
        finishedPlanes.set(key, { reply, report, madeAt: new Date(), files: files as Stamp[], code: codeBefore, collected: false });
        while (finishedPlanes.size > MAX_FINISHED) finishedPlanes.delete(finishedPlanes.keys().next().value!);
      }
      return reply;
    } catch (error) {
      return deps.failure(error);
    } finally {
      progressFiles.delete(key);
    }
  });

  server.registerTool(TRACK_PLANES_TOOL, {
    title: 'Track the planes of a z-stack',
    description: TRACK_PLANES_DESCRIPTION,
    inputSchema: trackPlanesInput,
    outputSchema: orStillRunning(trackPlanesResultSchema),
    annotations: { title: 'Track the planes of a z-stack', readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  }, async (args, hostExtra): Promise<CallToolResult> => {
    const arrivedAt = Date.now();
    const key = keyOf(args);
    // A finished result is returned at once. The first call to return it
    // gives it as its own; a later one says it is the earlier result.
    const packageFolder = await importedPackage(deps.root, hostExtra.signal);
    const kept = keptResult(key, codeVersion(packageFolder));
    if (kept !== undefined) {
      if (!kept.collected) {
        kept.collected = true;
        return kept.reply;
      }
      const [, ...rest] = kept.reply.content;
      return { ...kept.reply, content: [{ type: 'text', text: trackPlanesText(kept.report, reusedLine(kept.madeAt)) }, ...rest] };
    }
    let waitMs: number;
    try { waitMs = planesWaitMs(arrivedAt); } catch (error) { return deps.failure(error); }
    const reply = await deps.longCall(TRACK_PLANES_TOOL, args, hostExtra, [args.movie_path], extra => body(args, extra, packageFolder), waitMs);
    const made = finishedPlanes.get(key);
    if (made !== undefined && made.reply === reply) made.collected = true;
    const first = reply.content[0];
    if ((reply.structuredContent as { stillRunning?: unknown } | undefined)?.stillRunning !== undefined && first?.type === 'text') {
      // One line code cannot misread: progress, then what to do. The finished
      // reply never begins with these words.
      const seconds = /, (\d+ s so far)/u.exec(first.text)?.[1] ?? 'tracking';
      const restarted = /, started over because [^.]*/u.exec(first.text)?.[0] ?? '';
      const done = progressLine(progressFiles.get(key)) || seconds;
      const text = `Still running: ${done}${restarted}. Call ${TRACK_PLANES_TOOL} again with the same arguments; it returns the result when done.`;
      return { ...reply, content: [{ type: 'text', text }, ...reply.content.slice(1)] };
    }
    return reply;
  });
}

/**
 * Running the Python analysis core from the connector.
 *
 * The only supported invocation is an argument-array spawn of a pinned,
 * pre-verified interpreter path. There is no shell, no `shell: true`, no
 * caller-supplied argument passthrough, and no inherited environment: every
 * flag `mt_track` can emit is enumerated by `buildTrackArgv`, and adding one is
 * a code change that a reviewer sees. A caller controls values, never argument
 * names, and never the executable.
 *
 * The connector is not the preferred place to run the science. The documented
 * flow is a visible `python` cell in Claude Science, where the user can read and
 * edit the parameters; `mt_track` exists for the case where the model is driving
 * an already-decided pipeline.
 */

import { spawn, spawnSync } from 'node:child_process';
import {
  closeSync,
  constants,
  fchmodSync,
  fstatSync,
  lstatSync,
  mkdirSync,
  openSync,
  realpathSync,
  statSync,
} from 'node:fs';
import { homedir, tmpdir, totalmem } from 'node:os';
import { delimiter, isAbsolute, join, resolve } from 'node:path';

import { MTRACK_LIMITS } from './limits.js';
import {
  PYTHON_CODE_BOOTSTRAP,
  PYTHON_MODULE_BOOTSTRAP,
  checkedPythonRoots,
  isolatedPythonCodeArgv,
  isolatedPythonModuleArgv,
} from '../scripts/lib/python-safe-path.mjs';
import { ANSWER_EXIT_STATUS, type Series, seriesArgument } from './microscope.js';

/**
 * The conda environment Claude Science provides under the user's home directory.
 * Kept in sync with `connector/scripts/lib/python-env.mjs`, which the doctor
 * uses; the doctor prints the path it resolved so a divergence is visible
 * immediately.
 */
export const DEFAULT_MTRACK_PYTHON = join(
  homedir(),
  '.claude-science',
  'conda',
  'envs',
  'mt-track',
  'bin',
  'python',
);

export type ResolvedInterpreter = {
  /** The path as configured, which is what gets spawned. */
  readonly path: string;
  /** The path after symlink resolution — conda's `python` is a symlink. */
  readonly realPath: string;
  readonly fromEnv: boolean;
};

const AUTO_PROBE_SENTINEL = 'MTRACK_RUNTIME_READY';
const AUTO_PROBE_TIMEOUT_MS = 5_000;
const AUTO_DISCOVERY_DEADLINE_MS = 20_000;
const AUTO_PROBE_MAX_BYTES = 16 * 1024;
const MTRACK_BOOTSTRAP_ROOTS = 'MTRACK_BOOTSTRAP_ROOTS';
const AUTO_PROBE_CODE = `
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    raise RuntimeError("Python 3.10 or newer is required")

import numpy
import scipy
import pandas
import skimage
import tifffile
import imageio
import PIL
import matplotlib
import mtrack

module_file = getattr(mtrack, "__file__", None)
if not module_file:
    raise RuntimeError("mtrack resolved to an implicit namespace package")
module_path = Path(module_file).resolve()
source_roots = [Path(value).resolve() for value in sys.argv[1:]]
if source_roots and not any(root == module_path or root in module_path.parents for root in source_roots):
    raise RuntimeError("mtrack did not import from the configured staged/source tree")
print("${AUTO_PROBE_SENTINEL}")
`;

type ExecutableCheck =
  | { readonly ok: true; readonly path: string; readonly realPath: string }
  | { readonly ok: false; readonly path: string; readonly realPath: string; readonly reason: string };

const autoInterpreterCache = new Map<string, ResolvedInterpreter>();
const autoInterpreterQueues = new Map<string, Promise<void>>();
const FORWARDED_DATA_PATHS = [
  'MTRACK_DATA_HOME',
  'MTRACK_DATA_DIR',
  'MTRACK_DEMO_CACHE',
] as const;

/**
 * Limits Python reads: the `mtrack.io` decode budget, the `mtrack.datasets`
 * download ceiling, and the two JSON limits every Python reader of results,
 * bundles, curation logs and region records applies (bytes, and a count of
 * JSON values). The connector reads the two JSON limits itself as well
 * (`limits.ts`), so one variable governs one limit on both sides. They come
 * from the connector's own launch environment, which the owner sets and a tool
 * call cannot change; Python validates them.
 */
const FORWARDED_LIMITS = [
  'MTRACK_MAX_DECODE_BYTES',
  'MTRACK_MAX_DOWNLOAD_BYTES',
  'MTRACK_MAX_INPUT_BYTES',
  'MTRACK_MAX_JSON_VALUES',
] as const;

function forwardedLimits(environment: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const forwarded: NodeJS.ProcessEnv = {};
  for (const key of FORWARDED_LIMITS) {
    const value = environment[key]?.trim();
    if (!value) continue;
    // Bounded so the variable cannot carry an arbitrary payload; Python
    // refuses anything that is not a positive whole number.
    forwarded[key] = value.slice(0, 64);
  }
  return forwarded;
}

function allowlistedDataPaths(environment: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const forwarded: NodeJS.ProcessEnv = {};
  for (const key of FORWARDED_DATA_PATHS) {
    const value = environment[key]?.trim();
    if (!value) continue;
    if (!isAbsolute(value) || value.includes('\0') || value.length > MTRACK_LIMITS.maxPathChars) {
      throw new Error(`${key} must be an absolute, bounded path; received ${JSON.stringify(value)}.`);
    }
    forwarded[key] = resolve(value);
  }
  return forwarded;
}

function isolatedHome(environment: NodeJS.ProcessEnv): string {
  const paths = allowlistedDataPaths(environment);
  const dataHome = paths['MTRACK_DATA_HOME'];
  const temporaryRoot = resolve(tmpdir());
  const home = dataHome
    ? join(dataHome, 'python-home')
    : join(
        temporaryRoot,
        `mtrack-python-home-${typeof process.getuid === 'function' ? process.getuid() : 'user'}-${process.pid}`,
      );
  try {
    mkdirSync(home, { recursive: true, mode: 0o700 });
  } catch (error) {
    throw new Error(
      `The isolated Python HOME is not writable at ${home}: ${
        error instanceof Error ? error.message : String(error)
      }. Set MTRACK_DATA_HOME to an absolute writable directory.`,
    );
  }
  let descriptor: number | undefined;
  try {
    // `mkdir(..., recursive)` accepts an existing symlink to a directory. Do
    // not let a pre-created `python-home` redirect libraries back into an
    // unrelated HOME. Bind the permission change to the opened directory
    // inode as well, so a leaf swap cannot turn chmod into a symlink follow.
    const before = lstatSync(home);
    if (before.isSymbolicLink() || !before.isDirectory()) throw new Error('not a regular directory leaf');
    descriptor = openSync(
      home,
      constants.O_RDONLY | (constants.O_DIRECTORY ?? 0) | (constants.O_NOFOLLOW ?? 0),
    );
    const stat = fstatSync(descriptor);
    if (!stat.isDirectory() || stat.dev !== before.dev || stat.ino !== before.ino) {
      throw new Error('directory leaf changed while it was being secured');
    }
    fchmodSync(descriptor, 0o700);
    const after = lstatSync(home);
    if (
      after.isSymbolicLink()
      || !after.isDirectory()
      || after.dev !== stat.dev
      || after.ino !== stat.ino
    ) {
      throw new Error('directory leaf changed while it was being secured');
    }
  } catch (error) {
    throw new Error(
      `The isolated Python HOME must be a private directory, not a symbolic link or other file: ${home}. ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
  return home;
}

function checkExecutable(path: string): ExecutableCheck {
  const base = { path, realPath: path };
  if (!isAbsolute(path)) {
    return { ...base, ok: false, reason: 'not an absolute path' };
  }
  let stat;
  try {
    stat = lstatSync(path);
  } catch {
    return { ...base, ok: false, reason: 'no such file' };
  }
  let realPath = path;
  if (stat.isSymbolicLink()) {
    try {
      realPath = realpathSync(path);
      stat = statSync(realPath);
    } catch {
      return { ...base, ok: false, reason: 'symlink target is missing' };
    }
  }
  if (!stat.isFile()) return { ...base, realPath, ok: false, reason: 'not a regular file' };
  if (!(stat.mode & 0o111)) return { ...base, realPath, ok: false, reason: 'not executable' };
  return { path, realPath, ok: true };
}

/**
 * Keep invocation identity separate from executable identity. Python uses the
 * path it was invoked through to find a nearby pyvenv.cfg, so resolving a
 * symlink here would make a virtualenv indistinguishable from its base Python
 * and could skip the virtualenv's site-packages probe.
 */
function invocationPathKey(path: string): string {
  return resolve(path);
}

/**
 * Candidate order is stable and intentionally shell-free. An activated Python
 * environment wins, then a source checkout's repository-owned .venv, then the
 * Claude Science project environment, then stable platform prefixes and
 * absolute entries from PATH.
 */
function autoCandidates(environment: NodeJS.ProcessEnv, repositoryRoot: string): string[] {
  const candidates: string[] = [];
  const addEnvironmentPython = (name: string): void => {
    const prefix = environment[name]?.trim();
    if (prefix && isAbsolute(prefix)) candidates.push(join(prefix, 'bin', 'python'));
  };
  addEnvironmentPython('VIRTUAL_ENV');
  addEnvironmentPython('CONDA_PREFIX');
  candidates.push(
    join(repositoryRoot, '.venv', 'bin', 'python'),
    DEFAULT_MTRACK_PYTHON,
    '/opt/homebrew/bin/python3',
    '/usr/local/bin/python3',
    '/usr/bin/python3',
    '/opt/homebrew/bin/python',
    '/usr/local/bin/python',
    '/usr/bin/python',
  );
  for (const directory of (environment['PATH'] ?? '').split(delimiter)) {
    if (!directory || !isAbsolute(directory)) continue;
    candidates.push(join(directory, 'python3'), join(directory, 'python'));
  }
  return [...new Set(candidates)];
}

export function pythonSourceRoots(
  environment: NodeJS.ProcessEnv,
  repositoryRoot: string,
): { readonly pythonPath: string; readonly roots: string[] } {
  const pythonPath = environment['MTRACK_PYTHONPATH']?.trim()
    || join(repositoryRoot, 'python', 'src');
  const roots = pythonPath
    .split(delimiter)
    .filter(Boolean)
    .map(entry => isAbsolute(entry) ? resolve(entry) : resolve(repositoryRoot, entry));
  return { pythonPath: roots.join(delimiter), roots };
}

export function buildPythonCodeArgv(
  code: string,
  args: readonly string[] = [],
  sourceRoots: readonly string[] = [],
): string[] {
  return isolatedPythonCodeArgv(
    sourceRoots,
    code,
    args,
    MTRACK_LIMITS.maxPathChars,
  );
}

export function buildPythonModuleArgv(
  module: string,
  args: readonly string[] = [],
  sourceRoots: readonly string[] = [],
): string[] {
  return isolatedPythonModuleArgv(
    sourceRoots,
    module,
    args,
    MTRACK_LIMITS.maxPathChars,
  );
}

function autoInterpreterContext(
  environment: NodeJS.ProcessEnv,
  root?: string,
): { readonly repositoryRoot: string; readonly cacheKey: string } {
  const repositoryRoot = resolve(root?.trim() || environment['MTRACK_ROOT']?.trim() || process.cwd());
  return {
    repositoryRoot,
    cacheKey: JSON.stringify([
      repositoryRoot,
      environment['MTRACK_PYTHONPATH'] ?? '',
      environment['VIRTUAL_ENV'] ?? '',
      environment['CONDA_PREFIX'] ?? '',
      environment['PATH'] ?? '',
      environment['MTRACK_DATA_HOME'] ?? '',
      environment['MTRACK_DATA_DIR'] ?? '',
      environment['MTRACK_DEMO_CACHE'] ?? '',
    ]),
  };
}

function probeAutoCandidate(
  interpreter: ExecutableCheck & { readonly ok: true },
  environment: NodeJS.ProcessEnv,
  repositoryRoot: string,
  timeoutMs: number,
): boolean {
  const source = pythonSourceRoots(environment, repositoryRoot);
  const completed = spawnSync(
    interpreter.path,
    buildPythonCodeArgv(AUTO_PROBE_CODE, source.roots, source.roots),
    {
      cwd: repositoryRoot,
      env: {
        ...childEnvironment(repositoryRoot, environment),
        PYTHONPATH: source.pythonPath,
      },
      encoding: 'utf8',
      input: '',
      maxBuffer: AUTO_PROBE_MAX_BYTES,
      timeout: timeoutMs,
      killSignal: 'SIGKILL',
      windowsHide: true,
      shell: false,
    },
  );
  return completed.status === 0
    && completed.signal === null
    && completed.stdout.trim().split(/\r?\n/u).at(-1) === AUTO_PROBE_SENTINEL;
}

/**
 * Verify the interpreter before spawning it, and fail with instructions rather
 * than an ENOENT from deep inside `child_process`.
 */
export function resolveInterpreter(
  environment: NodeJS.ProcessEnv = process.env,
  root?: string,
): ResolvedInterpreter {
  const requested = environment['MTRACK_PYTHON']?.trim();
  const configured = requested && requested.toLowerCase() !== 'auto' ? requested : undefined;
  if (configured !== undefined) {
    if (!isAbsolute(configured)) {
      throw new Error(
        `The Python interpreter from MTRACK_PYTHON must be an absolute path; received ${JSON.stringify(configured)}.`,
      );
    }
    const checked = checkExecutable(configured);
    if (!checked.ok) {
      throw new Error(`The Python interpreter at ${configured} is ${checked.reason}.`);
    }
    // An explicit path is authoritative. Dependency problems are reported for
    // that path by the actual tool/doctor; they never trigger an implicit
    // fallback to a different interpreter.
    return { path: checked.path, realPath: checked.realPath, fromEnv: true };
  }

  const { repositoryRoot, cacheKey } = autoInterpreterContext(environment, root);
  const cached = autoInterpreterCache.get(cacheKey);
  if (cached !== undefined) return cached;

  const deadline = Date.now() + AUTO_DISCOVERY_DEADLINE_MS;
  const seenInvocationPaths = new Set<string>();
  let checkedCount = 0;
  for (const path of autoCandidates(environment, repositoryRoot)) {
    const invocationPath = invocationPathKey(path);
    const checked = checkExecutable(path);
    if (!checked.ok || seenInvocationPaths.has(invocationPath)) continue;
    seenInvocationPaths.add(invocationPath);
    checkedCount += 1;
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    if (probeAutoCandidate(
      checked,
      environment,
      repositoryRoot,
      Math.min(AUTO_PROBE_TIMEOUT_MS, remaining),
    )) {
      const resolved = { path: checked.path, realPath: checked.realPath, fromEnv: false };
      autoInterpreterCache.set(cacheKey, resolved);
      return resolved;
    }
  }
  throw new Error(
    'Automatic Python discovery found no Python 3.10+ interpreter that can import '
    + 'numpy, scipy, pandas, scikit-image, tifffile, imageio, pillow, matplotlib, and the configured '
    + `mtrack source (${checkedCount} executable candidate${checkedCount === 1 ? '' : 's'} checked). `
    + 'If Python is usable but the source checkout moved, set MTRACK_ROOT to the checkout root '
    + 'or MTRACK_PYTHONPATH to its python/src directory. Otherwise set MTRACK_PYTHON to an '
    + 'absolute interpreter path with those dependencies.',
  );
}

function cancelledDiscovery(): Error {
  const error = new Error('The request was cancelled during automatic Python discovery.');
  error.name = 'AbortError';
  return error;
}

async function waitForDiscoveryTurn(turn: Promise<void>, signal?: AbortSignal): Promise<void> {
  if (signal === undefined) {
    await turn;
    return;
  }
  if (signal.aborted) throw cancelledDiscovery();
  await new Promise<void>((resolvePromise, rejectPromise) => {
    let settled = false;
    const cleanup = (): void => signal.removeEventListener('abort', abort);
    const abort = (): void => {
      if (settled) return;
      settled = true;
      cleanup();
      rejectPromise(cancelledDiscovery());
    };
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) {
      abort();
      return;
    }
    void turn.then(() => {
      if (settled) return;
      settled = true;
      cleanup();
      resolvePromise();
    });
  });
}

async function acquireDiscoveryTurn(cacheKey: string, signal?: AbortSignal): Promise<() => void> {
  const previous = autoInterpreterQueues.get(cacheKey) ?? Promise.resolve();
  let resolveOwnTurn: (() => void) | undefined;
  const ownTurn = new Promise<void>(resolvePromise => {
    resolveOwnTurn = resolvePromise;
  });
  const tail = previous.then(() => ownTurn);
  autoInterpreterQueues.set(cacheKey, tail);
  const release = (): void => {
    resolveOwnTurn?.();
    resolveOwnTurn = undefined;
    void tail.then(() => {
      if (autoInterpreterQueues.get(cacheKey) === tail) autoInterpreterQueues.delete(cacheKey);
    });
  };
  try {
    await waitForDiscoveryTurn(previous, signal);
    return release;
  } catch (error) {
    // A cancelled waiter must not leave its reserved turn blocking later calls.
    release();
    throw error;
  }
}

/**
 * Request-scoped auto discovery.
 *
 * The synchronous resolver remains available to installer and diagnostic code,
 * but an MCP handler must never run its spawnSync probes on the server event
 * loop: one slow candidate would stop cancellation framing and every unrelated
 * request. This variant uses the same bounded process primitive as analyses, so
 * AbortSignal reaches the probe's process group and the connector stays live.
 */
export async function resolveInterpreterForRequest(
  environment: NodeJS.ProcessEnv = process.env,
  root?: string,
  signal?: AbortSignal,
): Promise<ResolvedInterpreter> {
  if (signal?.aborted) throw cancelledDiscovery();
  const requested = environment['MTRACK_PYTHON']?.trim();
  if (requested && requested.toLowerCase() !== 'auto') {
    return resolveInterpreter(environment, root);
  }

  const { repositoryRoot, cacheKey } = autoInterpreterContext(environment, root);
  const cached = autoInterpreterCache.get(cacheKey);
  if (cached !== undefined) return cached;

  // A burst of first-use tool calls must not fan out one dependency-heavy
  // interpreter probe per request. Queue by discovery context, then recheck the
  // cache: the first successful request supplies every waiter. Waiting itself
  // stays cancellable, and each active probe remains owned by its own request.
  const releaseDiscoveryTurn = await acquireDiscoveryTurn(cacheKey, signal);
  try {
    if (signal?.aborted) throw cancelledDiscovery();
    const resolvedWhileWaiting = autoInterpreterCache.get(cacheKey);
    if (resolvedWhileWaiting !== undefined) return resolvedWhileWaiting;

    const deadline = Date.now() + AUTO_DISCOVERY_DEADLINE_MS;
    const seenInvocationPaths = new Set<string>();
    let checkedCount = 0;
    for (const path of autoCandidates(environment, repositoryRoot)) {
      if (signal?.aborted) throw cancelledDiscovery();
      const invocationPath = invocationPathKey(path);
      const checked = checkExecutable(path);
      if (!checked.ok || seenInvocationPaths.has(invocationPath)) continue;
      seenInvocationPaths.add(invocationPath);
      checkedCount += 1;
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;
      const source = pythonSourceRoots(environment, repositoryRoot);
      // Build the policy-controlled environment outside the spawn-error catch.
      // Invalid managed paths are configuration errors, not a reason to silently
      // skip this interpreter and eventually report a misleading dependency miss.
      const probeEnvironment = {
        ...childEnvironment(repositoryRoot, environment),
        PYTHONPATH: source.pythonPath,
      };
      let outcome: SpawnOutcome;
      try {
        outcome = await runPython(
          checked.path,
          buildPythonCodeArgv(AUTO_PROBE_CODE, source.roots, source.roots),
          {
            cwd: repositoryRoot,
            env: probeEnvironment,
            timeoutMs: Math.min(AUTO_PROBE_TIMEOUT_MS, remaining),
            ...(signal === undefined ? {} : { signal }),
          },
        );
      } catch (error) {
        if (signal?.aborted || (error instanceof Error && error.name === 'AbortError')) {
          throw cancelledDiscovery();
        }
        continue;
      }
      // Abort can race a successful probe's final output. Do not cache or return
      // an interpreter for a request the host has already cancelled.
      if (signal?.aborted) throw cancelledDiscovery();
      if (
        !outcome.timedOut
        && outcome.exitCode === 0
        && outcome.signal === null
        && outcome.stdoutBytes <= AUTO_PROBE_MAX_BYTES
        && outcome.stderrBytes <= AUTO_PROBE_MAX_BYTES
        && outcome.stdout.trim().split(/\r?\n/u).at(-1) === AUTO_PROBE_SENTINEL
      ) {
        const resolved = { path: checked.path, realPath: checked.realPath, fromEnv: false };
        autoInterpreterCache.set(cacheKey, resolved);
        return resolved;
      }
    }
    throw new Error(
      'Automatic Python discovery found no Python 3.10+ interpreter that can import '
      + 'numpy, scipy, pandas, scikit-image, tifffile, imageio, pillow, matplotlib, and the configured '
      + `mtrack source (${checkedCount} executable candidate${checkedCount === 1 ? '' : 's'} checked). `
      + 'If Python is usable but the source checkout moved, set MTRACK_ROOT to the checkout root '
      + 'or MTRACK_PYTHONPATH to its python/src directory. Otherwise set MTRACK_PYTHON to an '
      + 'absolute interpreter path with those dependencies.',
    );
  } finally {
    releaseDiscoveryTurn();
  }
}

/**
 * A deliberately small environment. Credential environment variables are not
 * inherited, HOME points at isolated writable runtime storage rather than the
 * user's real home, and only the three documented mtrack data paths cross the
 * boundary.
 */
/**
 * Page bytes outside the bundle when the template's size is not known: the
 * built artifact template (about 607 KiB) plus the title. regression-tests
 * holds the template under it.
 */
export const VIEWER_PAGE_RESERVE_BYTES = 768 * 1024;

/** The title, written twice and HTML-escaped, beside the measured template. */
const VIEWER_TITLE_ALLOWANCE_BYTES = 8 * 1024;

let viewerPageTemplateBytes: number | null = null;

/** The stdio server reports its template's size, so the bundle limit is exact to the title. */
export function setViewerPageTemplateBytes(bytes: number | null): void {
  viewerPageTemplateBytes = bytes !== null && Number.isSafeInteger(bytes) && bytes > 0 ? bytes : null;
}

/**
 * The largest bundle whose `mt_export_viewer` page fits one reply. Python
 * counts the bundle as the page carries it (script-tag escapes included) and
 * re-encodes only a bundle over this, so a page that fit before is unchanged.
 */
export function viewerBundleMaxBytes(): number {
  const reserve = viewerPageTemplateBytes === null
    ? VIEWER_PAGE_RESERVE_BYTES
    : viewerPageTemplateBytes + VIEWER_TITLE_ALLOWANCE_BYTES;
  return MTRACK_LIMITS.maxArtifactBytes - reserve;
}

export function childEnvironment(root: string, environment: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  const source = pythonSourceRoots(environment, root);
  const dataPaths = allowlistedDataPaths(environment);
  return {
    HOME: isolatedHome(environment),
    PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
    TMPDIR: resolve(tmpdir()),
    LANG: 'C.UTF-8',
    ...dataPaths,
    ...forwardedLimits(environment),
    // The largest viewer bundle whose offline page fits one mt_export_viewer
    // reply. Python re-encodes the movie only for a bundle over it; see
    // VIEWER_PAGE_RESERVE_BYTES.
    MTRACK_VIEWER_MAX_BYTES: String(viewerBundleMaxBytes()),
    // Lets `import mtrack` work from a source checkout before the package is
    // pip-installed into the environment.
    PYTHONPATH: source.pythonPath,
    // runPython moves these normalized roots onto argv before spawn. Python's
    // isolated mode ignores PYTHONPATH, so the child imports only from roots
    // the connector selected explicitly rather than from cwd.
    [MTRACK_BOOTSTRAP_ROOTS]: JSON.stringify(source.roots),
    PYTHONNOUSERSITE: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    PYTHONUNBUFFERED: '1',
    // Any figure the pipeline draws must not try to open a window.
    MPLBACKEND: 'Agg',
  };
}

/**
 * The values `mtrack track --assay` accepts: the keys of `PLAUSIBLE_SPEED_UM_MIN`
 * in `python/src/mtrack/qc.py`, `unknown` first as the CLI lists them. An
 * omitted assay means `unknown`. `python/tests/test_connector_assays_match_qc.py`
 * fails when this list, or a band in `mt_track`'s `assay` description, differs
 * from that table.
 */
export const TRACK_ASSAYS = [
  'unknown',
  'in_cell_comet',
  'in_vitro_tubulin',
  'plant_cortical',
  's_cerevisiae',
  's_pombe',
] as const;

export type TrackInvocation = {
  readonly moviePath: string;
  readonly outputPath: string;
  /** Where to write the biological measurements (`mtrack.biology.v1`). */
  readonly biologyJsonPath?: string;
  /**
   * Where to write the `mtrack.viewer.v1` bundle. Its presence is what makes the
   * run keep the processed frames — `mtrack track` sets `keep_movie` from this
   * flag alone — so it is the difference between a viewer that shows tracks over
   * the movie and one that shows them over an empty layer.
   */
  readonly viewerBundlePath?: string;
  readonly csvPrefix?: string;
  readonly pixelSizeUm?: number;
  readonly frameIntervalS?: number;
  readonly channel?: number;
  /** Which image of a microscope file that holds several: an index from 0, or its name. */
  readonly series?: Series;
  readonly z?: 'max' | 'mean' | 'middle' | number;
  readonly axes?: string;
  /** Biology of the tracked point feature; maps to Python's comet_mode. */
  readonly markerMode?: 'comet' | 'labelled_tip';
  readonly method?: string;
  readonly coordinateSource?: 'centroid' | 'tip' | 'auto';
  readonly dynamicsProjection?: 'pca' | 'net';
  readonly orientationSource?: 'net_displacement' | 'first_phase' | 'explicit_vector' | 'unresolved';
  readonly growthDirectionYX?: readonly [number, number];
  readonly pauseSpeedUmMin?: number;
  readonly nSigmaPause?: number;
  readonly minDisplacementUm?: number;
  readonly minSegmentFrames?: number;
  readonly maxInternalGapFrames?: number;
  readonly penaltyScale?: number;
  readonly linkMethod?: string;
  readonly background?: string;
  /**
   * Spot width for the detector. Left out, `mtrack track` measures it from the
   * movie. It is exposed because the measured value is the parameter with the
   * largest effect on detection accuracy, and on one published test split
   * changing it moved the score more than every other parameter combined.
   */
  readonly sigmaPx?: number;
  readonly thresholdSnr?: number;
  readonly maxDistancePx?: number;
  readonly maxSpeedUmMin?: number;
  readonly maxGapFrames?: number;
  readonly minTrackLengthFrames?: number;
  /** Which plausible-speed band `implausible_speed` uses; omitted means `unknown`. */
  readonly assay?: (typeof TRACK_ASSAYS)[number];
  readonly correctDrift?: boolean;
  readonly omitDetections?: boolean;
  readonly maxFrames?: number;
  readonly firstFrame?: number;
  readonly lastFrame?: number;
  /**
   * Detections made by another tool. When present `method` must be absent:
   * mtrack's detector does not run, and the CLI refuses `--method` with it.
   */
  readonly detectionsPath?: string;
  readonly fijiResultsUnits?: 'px' | 'um';
  readonly detectorName?: string;
  readonly detectorVersion?: string;
  readonly detectorCheckpoint?: string;
  /** Merge supplied spots closer than this many pixels in one frame (0 < N <= 20). */
  readonly mergeSpotsPx?: number;
  /**
   * Regions of interest in source pixels: four numbers `[y0, x0, y1, x1]` for
   * a rectangle, or three or more `[y, x]` vertices for a polygon.
   */
  readonly roi?: readonly (readonly number[] | readonly (readonly [number, number])[])[];
  readonly roiFile?: string;
};

/** One `--roi` value: `y0,x0;y1,x1` for a rectangle, `y,x;y,x;y,x;...` for a polygon. */
export function roiArgument(shape: readonly number[] | readonly (readonly [number, number])[]): string {
  if (shape.length === 4 && shape.every(value => typeof value === 'number')) {
    const [y0, x0, y1, x1] = shape as readonly number[];
    return `${String(y0)},${String(x0)};${String(y1)},${String(x1)}`;
  }
  return (shape as readonly (readonly [number, number])[])
    .map(([y, x]) => `${String(y)},${String(x)}`)
    .join(';');
}

/**
 * The complete, closed set of arguments `mt_track` can produce.
 *
 * Argument *names* are literals here; a caller supplies values only. Each one
 * maps to a flag of `python -m mtrack track`, and every optional flag
 * corresponds to something a QC flag actually tells you to change — there is no
 * invented vocabulary, because a parameter the CLI does not have would fail at
 * call time with the CLI's own error rather than at review time.
 *
 * `npm run doctor` reads `python -m mtrack track --help` and names any flag in
 * this list the CLI does not accept, so drift is caught before a user hits it.
 */
export function buildTrackArgv(invocation: TrackInvocation): string[] {
  const argv = buildPythonModuleArgv('mtrack', ['track', '--output', invocation.outputPath]);
  if (invocation.viewerBundlePath !== undefined) argv.push('--viewer-bundle', invocation.viewerBundlePath);
  if (invocation.csvPrefix !== undefined) argv.push('--csv', invocation.csvPrefix);
  if (invocation.biologyJsonPath !== undefined) argv.push('--biology-json', invocation.biologyJsonPath);
  if (invocation.pixelSizeUm !== undefined) argv.push('--pixel-size-um', String(invocation.pixelSizeUm));
  if (invocation.frameIntervalS !== undefined) argv.push('--frame-interval-s', String(invocation.frameIntervalS));
  if (invocation.channel !== undefined) argv.push('--channel', String(invocation.channel));
  // `=` keeps a name that starts with a dash a value.
  if (invocation.series !== undefined) argv.push(`--series=${seriesArgument(invocation.series)}`);
  if (invocation.z !== undefined) argv.push('--z', String(invocation.z));
  if (invocation.axes !== undefined) argv.push('--axes', invocation.axes);
  if (invocation.markerMode !== undefined) argv.push('--marker-mode', invocation.markerMode);
  if (invocation.method !== undefined) argv.push('--method', invocation.method);
  if (invocation.coordinateSource !== undefined) argv.push('--coordinate-source', invocation.coordinateSource);
  if (invocation.dynamicsProjection !== undefined) argv.push('--dynamics-projection', invocation.dynamicsProjection);
  if (invocation.orientationSource !== undefined) argv.push('--orientation-source', invocation.orientationSource);
  if (invocation.growthDirectionYX !== undefined) {
    argv.push('--growth-direction-yx', invocation.growthDirectionYX.join(','));
  }
  if (invocation.pauseSpeedUmMin !== undefined) argv.push('--pause-speed-um-min', String(invocation.pauseSpeedUmMin));
  if (invocation.nSigmaPause !== undefined) argv.push('--n-sigma-pause', String(invocation.nSigmaPause));
  if (invocation.minDisplacementUm !== undefined) argv.push('--min-displacement-um', String(invocation.minDisplacementUm));
  if (invocation.minSegmentFrames !== undefined) argv.push('--min-segment-frames', String(invocation.minSegmentFrames));
  if (invocation.maxInternalGapFrames !== undefined) argv.push('--max-internal-gap-frames', String(invocation.maxInternalGapFrames));
  if (invocation.penaltyScale !== undefined) argv.push('--penalty-scale', String(invocation.penaltyScale));
  if (invocation.linkMethod !== undefined) argv.push('--link-method', invocation.linkMethod);
  if (invocation.background !== undefined) argv.push('--background', invocation.background);
  if (invocation.sigmaPx !== undefined) argv.push('--sigma-px', String(invocation.sigmaPx));
  if (invocation.thresholdSnr !== undefined) argv.push('--threshold-snr', String(invocation.thresholdSnr));
  if (invocation.maxDistancePx !== undefined) argv.push('--max-distance-px', String(invocation.maxDistancePx));
  if (invocation.maxSpeedUmMin !== undefined) argv.push('--max-speed-um-min', String(invocation.maxSpeedUmMin));
  if (invocation.maxGapFrames !== undefined) argv.push('--max-gap-frames', String(invocation.maxGapFrames));
  if (invocation.minTrackLengthFrames !== undefined) {
    argv.push('--min-track-length-frames', String(invocation.minTrackLengthFrames));
  }
  if (invocation.assay !== undefined) argv.push('--assay', invocation.assay);
  if (invocation.correctDrift === true) argv.push('--correct-drift');
  if (invocation.omitDetections === true) argv.push('--no-detections');
  if (invocation.maxFrames !== undefined || invocation.firstFrame !== undefined || invocation.lastFrame !== undefined) {
    const first = invocation.firstFrame ?? 0;
    const stop = Math.min(
      invocation.lastFrame === undefined ? Number.MAX_SAFE_INTEGER : invocation.lastFrame + 1,
      invocation.maxFrames === undefined ? Number.MAX_SAFE_INTEGER : first + invocation.maxFrames,
    );
    if (stop <= first) throw new Error('last_frame must be at least first_frame.');
    argv.push('--frames', `${first}:${stop}`);
  }
  // Supplied detections and regions. The file path is absolute; the free-text
  // provenance values and the ROI (whose first number may be negative) use the
  // single-token name=value form, so a leading minus stays part of the value.
  if (invocation.detectionsPath !== undefined) argv.push('--detections', invocation.detectionsPath);
  if (invocation.fijiResultsUnits !== undefined) argv.push('--fiji-results-units', invocation.fijiResultsUnits);
  if (invocation.detectorName !== undefined) argv.push(`--detector-name=${invocation.detectorName}`);
  if (invocation.detectorVersion !== undefined) argv.push(`--detector-version=${invocation.detectorVersion}`);
  if (invocation.detectorCheckpoint !== undefined) {
    argv.push(`--detector-checkpoint=${invocation.detectorCheckpoint}`);
  }
  if (invocation.mergeSpotsPx !== undefined) {
    if (invocation.detectionsPath === undefined) throw new Error('merge_spots_px merges supplied spots; pass detections_path as well.');
    argv.push(`--merge-spots-px=${invocation.mergeSpotsPx}`);
  }
  for (const shape of invocation.roi ?? []) argv.push(`--roi=${roiArgument(shape)}`);
  if (invocation.roiFile !== undefined) argv.push(`--roi-file=${invocation.roiFile}`);
  // `--` ends option parsing, so the movie path can never be read as a flag.
  // The path is already required to be absolute, which makes this belt and
  // braces rather than the only guard.
  argv.push('--', invocation.moviePath);
  return argv;
}

export type SynthInvocation = {
  /** Directory for the movie, ground truth, result, viewer bundle and receipt. */
  readonly outputDir: string;
  readonly preset?: string;
  readonly seed?: number;
  /**
   * The four simulator fields this surface exposes. Everything else in
   * `SimParams` — 49 more fields — stays in the Python API on purpose: a tool
   * that exposed all of them would be a simulator front end, and this one is
   * meant to answer "does the tracker get the right answer" in one call.
   */
  readonly snr?: number;
  readonly nMicrotubules?: number;
  readonly pixelSizeUm?: number;
  readonly frameIntervalS?: number;
  readonly track?: boolean;
  readonly viewerBundle?: boolean;
  readonly stripCalibration?: boolean;
  readonly overwrite?: boolean;
};

/**
 * The complete, closed argument surface for `mt_synth`.
 *
 * Note the inversions: the Python CLI's flags are `--no-track` and
 * `--no-viewer-bundle`, because tracking and the bundle are on by default and a
 * caller only ever asks to switch them off. The MCP input is spelled the
 * positive way round, so `track: false` becomes `--no-track` here rather than
 * being passed through.
 */
export function buildSynthArgv(invocation: SynthInvocation): string[] {
  const argv = buildPythonModuleArgv('mtrack', ['synth', '--output-dir', invocation.outputDir]);
  if (invocation.preset !== undefined) argv.push('--preset', invocation.preset);
  if (invocation.seed !== undefined) argv.push('--seed', String(invocation.seed));
  if (invocation.snr !== undefined) argv.push('--snr', String(invocation.snr));
  if (invocation.nMicrotubules !== undefined) {
    argv.push('--n-microtubules', String(invocation.nMicrotubules));
  }
  if (invocation.pixelSizeUm !== undefined) argv.push('--pixel-size-um', String(invocation.pixelSizeUm));
  if (invocation.frameIntervalS !== undefined) {
    argv.push('--frame-interval-s', String(invocation.frameIntervalS));
  }
  if (invocation.track === false) argv.push('--no-track');
  if (invocation.viewerBundle === false) argv.push('--no-viewer-bundle');
  if (invocation.stripCalibration === true) argv.push('--strip-calibration');
  if (invocation.overwrite === true) argv.push('--overwrite');
  return argv;
}

export type KymographInvocation = {
  readonly moviePath: string;
  readonly outputPath: string;
  readonly htmlOutputPath: string;
  readonly mode: 'line' | 'track' | 'auto';
  readonly linesYx?: readonly (readonly (readonly [number, number])[])[];
  readonly roiFile?: string;
  readonly lineReviewStatus?: 'accepted' | 'proposed';
  readonly resultPath?: string;
  readonly calibrationResultPath?: string;
  readonly trackIds?: readonly number[];
  readonly nLines?: number;
  readonly markerMode?: 'lattice' | 'labelled_tip' | 'comet' | 'unknown';
  readonly end?: 'plus' | 'minus' | 'unknown';
  readonly growthDirection?: 'start_to_end' | 'end_to_start' | 'unknown';
  readonly pixelSizeUm?: number;
  readonly frameIntervalS?: number;
  readonly channel?: number;
  /** Which image of a microscope file that holds several: an index from 0, or its name. */
  readonly series?: Series;
  readonly z?: 'max' | 'mean' | 'middle' | number;
  readonly axes?: string;
  readonly widthPx?: number;
  readonly stepPx?: number;
  readonly interpolation?: 'nearest' | 'linear' | 'cubic';
  readonly reduce?: 'mean' | 'max' | 'sum';
  readonly projection?: 'max' | 'mean' | 'std' | 'sum';
  readonly curved?: boolean;
  readonly autoStraight?: boolean;
  readonly maxFrames?: number;
  readonly overwrite?: boolean;
  /** Where to draw the movie with every line, its letter and direction (PNG). */
  readonly overviewOutputPath?: string;
  /** Where to draw each line's kymograph with its measured streaks (PNG). */
  readonly pictureOutputPath?: string;
  /** Line mode: bend each line along the process between its points. */
  readonly followProcess?: boolean;
};

/**
 * The complete, closed argument surface for `mt_kymograph`.
 *
 * ROI coordinates are numeric tuples rendered by this function, track ids are
 * emitted one flag at a time, and `--` terminates option parsing before the
 * movie path. A caller can therefore choose values but cannot introduce a flag
 * or shell syntax.
 */
export function buildKymographArgv(invocation: KymographInvocation): string[] {
  const argv = buildPythonModuleArgv('mtrack', [
    'kymograph',
    '--output', invocation.outputPath,
    '--html-output', invocation.htmlOutputPath,
    '--mode', invocation.mode,
  ]);
  if (invocation.overviewOutputPath !== undefined) {
    argv.push('--overview-output', invocation.overviewOutputPath);
  }
  if (invocation.pictureOutputPath !== undefined) {
    argv.push('--picture-output', invocation.pictureOutputPath);
  }
  if (invocation.followProcess === true) argv.push('--follow-process');
  for (const lineYx of invocation.linesYx ?? []) {
    argv.push(
      '--line-yx',
      lineYx.map(([y, x]) => `${String(y)},${String(x)}`).join(';'),
    );
  }
  if (invocation.roiFile !== undefined) argv.push(`--roi-file=${invocation.roiFile}`);
  if (invocation.lineReviewStatus !== undefined) {
    argv.push('--line-review-status', invocation.lineReviewStatus);
  }
  if (invocation.resultPath !== undefined) argv.push('--result', invocation.resultPath);
  if (invocation.calibrationResultPath !== undefined) argv.push(`--calibration-result=${invocation.calibrationResultPath}`);
  for (const trackId of invocation.trackIds ?? []) argv.push('--track-id', String(trackId));
  if (invocation.nLines !== undefined) argv.push('--n-lines', String(invocation.nLines));
  if (invocation.markerMode !== undefined) argv.push('--marker-mode', invocation.markerMode);
  if (invocation.end !== undefined) argv.push('--observed-end', invocation.end);
  if (invocation.growthDirection !== undefined) {
    argv.push('--growth-direction', invocation.growthDirection);
  }
  if (invocation.pixelSizeUm !== undefined) argv.push('--pixel-size-um', String(invocation.pixelSizeUm));
  if (invocation.frameIntervalS !== undefined) {
    argv.push('--frame-interval-s', String(invocation.frameIntervalS));
  }
  if (invocation.channel !== undefined) argv.push('--channel', String(invocation.channel));
  // `=` keeps a name that starts with a dash a value.
  if (invocation.series !== undefined) argv.push(`--series=${seriesArgument(invocation.series)}`);
  if (invocation.z !== undefined) argv.push('--z', String(invocation.z));
  if (invocation.axes !== undefined) argv.push('--axes', invocation.axes);
  if (invocation.widthPx !== undefined) argv.push('--width-px', String(invocation.widthPx));
  if (invocation.stepPx !== undefined) argv.push('--step-px', String(invocation.stepPx));
  if (invocation.interpolation !== undefined) argv.push('--interpolation', invocation.interpolation);
  if (invocation.reduce !== undefined) argv.push('--reduce', invocation.reduce);
  if (invocation.projection !== undefined) argv.push('--projection', invocation.projection);
  if (invocation.curved === true) argv.push('--curved');
  if (invocation.autoStraight === true) argv.push('--straight');
  if (invocation.maxFrames !== undefined) argv.push('--max-frames', String(invocation.maxFrames));
  if (invocation.overwrite === true) argv.push('--overwrite');
  argv.push('--', invocation.moviePath);
  return argv;
}

export type ApplyKymographReviewInvocation = {
  readonly recordPath: string;
  readonly reviewPath: string;
  readonly outputPath: string;
  readonly csvPath?: string;
  readonly htmlOutputPath?: string;
  readonly overwrite?: boolean;
};

/**
 * Closed argument surface for authoritative kymograph review application.
 *
 * Both inputs follow `--`, so a path beginning with punctuation cannot become
 * an option. Destination flag names are literals controlled only here.
 */
export function buildApplyKymographReviewArgv(
  invocation: ApplyKymographReviewInvocation,
): string[] {
  const argv = buildPythonModuleArgv('mtrack', [
    'kymograph-apply-review',
    '--output', invocation.outputPath,
  ]);
  if (invocation.csvPath !== undefined) argv.push('--csv', invocation.csvPath);
  if (invocation.htmlOutputPath !== undefined) {
    argv.push('--html-output', invocation.htmlOutputPath);
  }
  if (invocation.overwrite === true) argv.push('--overwrite');
  argv.push('--', invocation.recordPath, invocation.reviewPath);
  return argv;
}

export type RegionsInvocation = {
  /** `mtrack.result.v1` or `mtrack.viewer.v1` from the tracking run. */
  readonly resultPath: string;
  /** Integer label image (.tif/.tiff/.npy) produced outside mtrack. */
  readonly labelsPath: string;
  /** Where the `mtrack.regions.v1` record is written. */
  readonly outputPath: string;
  /** Source movie; present exactly when an HTML workbench is requested. */
  readonly moviePath?: string;
  readonly htmlOutputPath?: string;
  readonly model: string;
  readonly checkpoint?: string;
  readonly inputChannel?: string;
  readonly reviewStatus: 'unreviewed' | 'reviewed' | 'corrected' | 'manual';
  readonly note?: string;
  readonly temporalIdentityConfirmed?: boolean;
  readonly title?: string;
  /** Page theme of the HTML workbench (light when omitted); the imagery stays on black in every theme. */
  readonly theme?: 'dark' | 'light' | 'auto';
  readonly overwrite?: boolean;
};

/**
 * The complete, closed argument surface for `mt_regions`.
 *
 * Free-text values (model, checkpoint, channel, note, title) use the
 * `--flag=value` form, so a value that begins with `-` stays a value and can
 * never be parsed as another option. Paths are already required to be
 * absolute. No flag here runs or downloads a segmentation model; the module
 * only reads a label image that another tool produced.
 */
export function buildRegionsArgv(invocation: RegionsInvocation): string[] {
  const argv = buildPythonModuleArgv('mtrack.regions', [
    '--result', invocation.resultPath,
    '--labels', invocation.labelsPath,
    '--output', invocation.outputPath,
    `--model=${invocation.model}`,
    `--review-status=${invocation.reviewStatus}`,
  ]);
  if (invocation.moviePath !== undefined) argv.push('--movie', invocation.moviePath);
  if (invocation.htmlOutputPath !== undefined) argv.push('--html-output', invocation.htmlOutputPath);
  if (invocation.checkpoint !== undefined) argv.push(`--checkpoint=${invocation.checkpoint}`);
  if (invocation.inputChannel !== undefined) argv.push(`--input-channel=${invocation.inputChannel}`);
  if (invocation.note !== undefined) argv.push(`--note=${invocation.note}`);
  if (invocation.title !== undefined) argv.push(`--title=${invocation.title}`);
  if (invocation.theme !== undefined) argv.push(`--theme=${invocation.theme}`);
  if (invocation.temporalIdentityConfirmed === true) argv.push('--temporal-identity-confirmed');
  if (invocation.overwrite === true) argv.push('--overwrite');
  return argv;
}

export type ApplyCurationInvocation = {
  /** The `mtrack.result.v1` the corrections were recorded against. */
  readonly resultPath: string;
  /** The `mtrack.curation.v1` log the viewer exported. */
  readonly curationPath: string;
  /** Where the corrected result is written. */
  readonly outputPath: string;
  readonly viewerBundlePath?: string;
  /** Resolved original movie, checked against the result's source identity. */
  readonly moviePath?: string;
  /**
   * Remove rejected tracks rather than keeping them with `status: "rejected"`.
   * Off by default, matching `apply_curation`: a rejected track that stays in
   * the file can still be seen and undone, and a deleted one cannot.
   */
  readonly dropRejected?: boolean;
  readonly csvPrefix?: string;
  readonly omitDetections?: boolean;
};

/** Private, validated request file; no caller-supplied Python or shell text. */
export function buildAppToolArgv(action: 'suggest' | 'check' | 'methods', requestPath: string): string[] {
  return buildPythonModuleArgv('mtrack.app_tools', [action, '--request', requestPath]);
}

export function buildApplyCurationArgv(invocation: ApplyCurationInvocation): string[] {
  if (invocation.viewerBundlePath !== undefined) return buildApplyCurationViewerArgv(invocation);
  const argv = buildPythonModuleArgv('mtrack', ['apply-curation', '--output', invocation.outputPath]);
  if (invocation.csvPrefix !== undefined) argv.push('--csv', invocation.csvPrefix);
  if (invocation.dropRejected === true) argv.push('--drop-rejected');
  if (invocation.omitDetections === true) argv.push('--no-detections');
  // `--permissive` is deliberately not exposed. It disables the check that the
  // log's declared verdicts match the operations that produce them, which is
  // the one guard against a curation file edited outside the viewer. A user who
  // needs it is debugging a broken file and belongs on the command line.
  //
  // `--` ends option parsing, so neither path can be read as a flag.
  argv.push('--', invocation.resultPath, invocation.curationPath);
  return argv;
}

/** A viewer needs source frames; the core apply-curation CLI intentionally does not load them. */
export function buildApplyCurationViewerArgv(invocation: ApplyCurationInvocation): string[] {
  if (invocation.viewerBundlePath === undefined || invocation.moviePath === undefined) {
    throw new Error('A curated viewer requires viewer_bundle_path and a readable recorded source movie.');
  }
  const argv = buildPythonModuleArgv('mtrack.app_tools', [
    'apply', '--result', invocation.resultPath, '--curation', invocation.curationPath,
    '--output', invocation.outputPath, '--viewer-bundle', invocation.viewerBundlePath,
    '--movie', invocation.moviePath,
  ]);
  if (invocation.csvPrefix !== undefined) argv.push('--csv', invocation.csvPrefix);
  if (invocation.dropRejected === true) argv.push('--drop-rejected');
  if (invocation.omitDetections === true) argv.push('--no-detections');
  return argv;
}

export type CurationAddOpsInvocation = {
  readonly resultPath: string;
  /** Existing log to extend; absent starts a new log. */
  readonly curationPath?: string;
  /** Private temporary JSON file holding the operations array. */
  readonly opsPath: string;
  readonly outputPath: string;
  readonly authorName: string;
  readonly curator?: string;
  readonly regionsPath?: string;
  readonly overwrite?: boolean;
};

/**
 * Closed argument surface for `mt_curation_add_ops`.
 *
 * `--author-kind` is the literal `assistant`: the assistant makes every call to
 * this tool, and a person's own edits arrive through the viewer. No input can
 * claim a human author. Free text uses `--flag=value`.
 */
export function buildCurationAddOpsArgv(invocation: CurationAddOpsInvocation): string[] {
  const argv = buildPythonModuleArgv('mtrack.curation', [
    'add-ops',
    '--result', invocation.resultPath,
    '--ops', invocation.opsPath,
    '--output', invocation.outputPath,
    '--author-kind', 'assistant',
    `--author-name=${invocation.authorName}`,
  ]);
  if (invocation.curationPath !== undefined) argv.push('--log', invocation.curationPath);
  if (invocation.curator !== undefined) argv.push(`--curator=${invocation.curator}`);
  if (invocation.regionsPath !== undefined) argv.push('--regions', invocation.regionsPath);
  if (invocation.overwrite === true) argv.push('--overwrite');
  return argv;
}

/** Closed, read-only argument surface for `mt_curation_review`. */
export function buildCurationReviewArgv(invocation: {
  readonly resultPath: string;
  readonly curationPath: string;
}): string[] {
  return buildPythonModuleArgv('mtrack.curation', [
    'review',
    '--result', invocation.resultPath,
    '--log', invocation.curationPath,
  ]);
}

/**
 * Closed, read-only argument surface for `mt_curation_select`. The criterion
 * name and the parameters (serialised JSON) are each bound to their flag in
 * one name=value token, so neither can become another flag.
 */
export function buildCurationSelectArgv(invocation: {
  readonly resultPath: string;
  readonly curationPath?: string;
  readonly criterion: string;
  readonly parametersJson: string;
  readonly regionsPath?: string;
}): string[] {
  const argv = buildPythonModuleArgv('mtrack.curation', [
    'select',
    '--result', invocation.resultPath,
    `--criterion=${invocation.criterion}`,
    `--parameters=${invocation.parametersJson}`,
  ]);
  if (invocation.curationPath !== undefined) argv.push('--log', invocation.curationPath);
  if (invocation.regionsPath !== undefined) argv.push('--regions', invocation.regionsPath);
  return argv;
}

/**
 * Closed argument surface for `mt_review_gallery`. Every item and page option
 * travels in the private spec file; the command never tracks.
 */
export function buildGalleryArgv(invocation: {
  readonly outputPath: string;
  readonly specPath: string;
}): string[] {
  return buildPythonModuleArgv('mtrack.gallery', [
    '--spec', invocation.specPath,
    '--json',
    '--',
    invocation.outputPath,
  ]);
}

/**
 * Closed argument surface for `mt_stats_table`: `python -m mtrack table`.
 * Each label and group is joined to its option with `=`, so a name that starts
 * with a dash stays a value; the result paths follow the end-of-options marker.
 */
export function buildTableArgv(invocation: {
  readonly resultPaths: readonly string[];
  readonly outputPrefix: string;
  readonly jsonPath: string;
  readonly plotPath?: string;
  readonly labels?: readonly string[];
  readonly groups?: readonly string[];
  readonly replicates?: readonly string[];
  /** Each result's movie, for the biology table by group. */
  readonly moviePaths?: readonly string[];
}): string[] {
  return buildPythonModuleArgv('mtrack', [
    'table',
    ...(invocation.moviePaths ?? []).map(movie => `--movie=${movie}`),
    `--output=${invocation.outputPrefix}`,
    `--json=${invocation.jsonPath}`,
    ...(invocation.plotPath === undefined ? [] : [`--plot=${invocation.plotPath}`]),
    ...(invocation.labels ?? []).map(label => `--label=${label}`),
    ...(invocation.groups ?? []).map(group => `--group=${group}`),
    ...(invocation.replicates ?? []).map(replicate => `--replicate=${replicate}`),
    '--',
    ...invocation.resultPaths,
  ]);
}

/**
 * Python children this connector process is running now.
 *
 * Python's decode budget defaults to the machine's physical memory, per
 * process, so three parallel runs could each claim all of it. A child started
 * while others run therefore gets a share: the budget divided by the number of
 * children running once it starts. A child that runs alone gets exactly what
 * it got before, with nothing added to its environment, so an ordinary single
 * call is neither slower nor more restricted. No call waits for another.
 *
 * This is not a reservation. A child keeps the share it got when it started,
 * so a run that started alone keeps the whole budget when others join, and the
 * shares of the children running at once can add up to more than the budget:
 * 1 + 1/2 of it for two runs started one after the other, 1 + 1/2 + 1/3 for
 * three. Every Python child counts, including probes and readers that decode
 * no movie, so a run started beside a short gallery or probe call also gets a
 * reduced share.
 */
let runningPythonChildren = 0;

/** How many Python children this process is running; for tests and diagnostics. */
export function pythonChildrenRunning(): number {
  return runningPythonChildren;
}

export type DecodeBudgetShare = {
  /** Other Python children already running when this one started. */
  readonly others: number;
  /** The budget this child was given, in bytes. */
  readonly bytes: number;
};

/**
 * The environment for a child started while `others` children already run.
 *
 * The base is the owner's `MTRACK_MAX_DECODE_BYTES` when it is a positive whole
 * number, otherwise `physicalBytes` (Python's own default, the machine's
 * physical memory). An owner value Python would refuse is left as it is, so
 * Python's own refusal names it.
 */
export function shareDecodeBudget(
  env: NodeJS.ProcessEnv,
  others: number,
  physicalBytes: number = totalmem(),
): { env: NodeJS.ProcessEnv; share: DecodeBudgetShare | null } {
  if (others <= 0) return { env, share: null };
  const configured = env['MTRACK_MAX_DECODE_BYTES'];
  let base: number;
  if (configured === undefined) {
    base = physicalBytes;
  } else if (/^[1-9][0-9]{0,18}$/u.test(configured) && Number.isSafeInteger(Number(configured))) {
    base = Number(configured);
  } else {
    return { env, share: null };
  }
  if (!Number.isSafeInteger(base) || base <= 0) return { env, share: null };
  const bytes = Math.max(1, Math.floor(base / (others + 1)));
  return {
    env: { ...env, MTRACK_MAX_DECODE_BYTES: String(bytes) },
    share: { others, bytes },
  };
}

/** The sentence a decode-budget refusal gains when the budget was shared. */
export function sharedBudgetSentence(share: DecodeBudgetShare): string {
  const runs = share.others === 1 ? '1 other mtrack run was' : `${share.others} other mtrack runs were`;
  return `(The connector gave this run 1/${share.others + 1} of the decode budget, ${share.bytes} bytes, `
    + `because ${runs} in progress when it started. Run it again when ${share.others === 1 ? 'that run has' : 'those runs have'} finished; `
    + 'a run started alone gets the whole budget.)';
}

export type SpawnOutcome = {
  readonly exitCode: number | null;
  readonly signal: string | null;
  readonly timedOut: boolean;
  readonly durationMs: number;
  /** Tail of each stream, bounded by `maxChildStreamBytes`. */
  readonly stdout: string;
  readonly stderr: string;
  readonly stdoutBytes: number;
  readonly stderrBytes: number;
};

/** Keep only the last `limit` bytes of a stream — a Python traceback ends there. */
function tailCollector(limit: number) {
  let chunks: Buffer[] = [];
  let held = 0;
  let total = 0;
  return {
    push(chunk: Buffer): void {
      total += chunk.byteLength;
      chunks.push(chunk);
      held += chunk.byteLength;
      while (held > limit && chunks.length > 1) {
        const first = chunks[0];
        if (!first) break;
        chunks.shift();
        held -= first.byteLength;
      }
      if (held > limit && chunks.length === 1) {
        const only = chunks[0];
        if (only) {
          const trimmed = only.subarray(only.byteLength - limit);
          chunks = [trimmed];
          held = trimmed.byteLength;
        }
      }
    },
    result(): { text: string; bytes: number } {
      return { text: Buffer.concat(chunks).toString('utf8'), bytes: total };
    },
  };
}

export function runPython(
  interpreter: string,
  argv: readonly string[],
  options: {
    cwd: string;
    env: NodeJS.ProcessEnv;
    timeoutMs: number;
    /** The MCP request's cancellation signal, when this spawn serves a tool call. */
    signal?: AbortSignal;
    /** Data the child reads from standard input instead of its argument list. */
    stdin?: string;
  },
): Promise<SpawnOutcome> {
  return new Promise((resolvePromise, rejectPromise) => {
    if (options.signal?.aborted) {
      const error = new Error('The request was cancelled before its Python process started.');
      error.name = 'AbortError';
      rejectPromise(error);
      return;
    }

    let effectiveArgv = [...argv];
    if (
      (effectiveArgv[4] === PYTHON_CODE_BOOTSTRAP || effectiveArgv[4] === PYTHON_MODULE_BOOTSTRAP)
      && effectiveArgv[5] === '0'
    ) {
      let sourceRoots: unknown;
      try {
        sourceRoots = JSON.parse(options.env[MTRACK_BOOTSTRAP_ROOTS] ?? '[]');
      } catch {
        rejectPromise(new Error('The connector produced an invalid explicit Python source-root list.'));
        return;
      }
      if (!Array.isArray(sourceRoots) || !sourceRoots.every(root => typeof root === 'string')) {
        rejectPromise(new Error('The connector produced an invalid explicit Python source-root list.'));
        return;
      }
      const roots = checkedPythonRoots(sourceRoots, MTRACK_LIMITS.maxPathChars);
      effectiveArgv = [
        ...effectiveArgv.slice(0, 5),
        String(roots.length),
        ...roots,
        ...effectiveArgv.slice(6),
      ];
    }

    const startedAt = Date.now();
    // A fresh process group lets a timeout/cancellation terminate helpers that
    // Python (or a wrapper executable) starts. Killing only `child` is not a
    // wall-clock bound: a descendant that inherits stdout/stderr keeps Node's
    // pipes open, so the `close` event waits for that descendant indefinitely.
    // Windows has no equivalent negative-pid group signal, so it retains the
    // direct-child fallback plus the bounded pipe settlement below.
    const ownsProcessGroup = process.platform !== 'win32';
    const budget = shareDecodeBudget(options.env, runningPythonChildren);
    const child = spawn(interpreter, effectiveArgv, {
      cwd: options.cwd,
      env: budget.env,
      stdio: [options.stdin === undefined ? 'ignore' : 'pipe', 'pipe', 'pipe'],
      // No shell and no window. The argument array above is the whole command
      // line; nothing is re-parsed by anything.
      shell: false,
      detached: ownsProcessGroup,
      windowsHide: true,
    });
    if (options.stdin !== undefined && child.stdin !== null) {
      // An early exit closes the pipe. The child's exit status explains the failure.
      child.stdin.on('error', () => {});
      child.stdin.end(options.stdin, 'utf8');
    }

    runningPythonChildren += 1;
    let counted = true;
    const uncount = (): void => {
      if (!counted) return;
      counted = false;
      runningPythonChildren -= 1;
    };

    const stdout = tailCollector(MTRACK_LIMITS.maxChildStreamBytes);
    const stderr = tailCollector(MTRACK_LIMITS.maxChildStreamBytes);
    child.stdout?.on('data', (chunk: Buffer) => stdout.push(Buffer.from(chunk)));
    child.stderr?.on('data', (chunk: Buffer) => stderr.push(Buffer.from(chunk)));

    let timedOut = false;
    let aborted = false;
    let settled = false;
    let terminationStarted = false;
    let hardKill: NodeJS.Timeout | undefined;
    let forcedSettlement: NodeJS.Timeout | undefined;
    let softKill: NodeJS.Timeout | undefined;

    const killTree = (signal: NodeJS.Signals): void => {
      // The group id is exactly the child pid because this process created the
      // group with `detached`. Never negate a pid for a non-detached child: it
      // could address the connector's own group or another unrelated group.
      if (ownsProcessGroup && child.pid !== undefined) {
        try {
          process.kill(-child.pid, signal);
          return;
        } catch {
          // If the group is unavailable, signal the direct child.
        }
      }
      try {
        child.kill(signal);
      } catch {
        // A process that already exited needs no further termination.
      }
    };

    const beginTermination = (): void => {
      if (terminationStarted) return;
      terminationStarted = true;
      killTree('SIGTERM');
      hardKill = setTimeout(() => {
        killTree('SIGKILL');
        // A descendant can deliberately create a new session and escape the
        // process group while retaining these descriptors. Stop waiting on
        // untrusted inherited pipes after the hard-kill boundary.
        child.stdout?.destroy();
        child.stderr?.destroy();
        forcedSettlement = setTimeout(() => {
          finish(child.exitCode, child.signalCode ?? 'SIGKILL');
        }, 250);
      }, 5_000);
    };

    const abortRequest = (): void => {
      aborted = true;
      beginTermination();
    };

    const cleanup = () => {
      if (softKill) clearTimeout(softKill);
      if (hardKill) clearTimeout(hardKill);
      if (forcedSettlement) clearTimeout(forcedSettlement);
      options.signal?.removeEventListener('abort', abortRequest);
    };

    const finish = (code: number | null, signal: NodeJS.Signals | null): void => {
      if (settled) return;
      settled = true;
      cleanup();
      uncount();
      if (aborted) {
        const error = new Error('The request was cancelled; its Python process was terminated.');
        error.name = 'AbortError';
        rejectPromise(error);
        return;
      }
      const out = stdout.result();
      const err = stderr.result();
      // A refusal that names the decode budget would otherwise advise raising
      // MTRACK_MAX_DECODE_BYTES, which is not the remedy when the budget was
      // divided among parallel runs. An answer (ANSWER_EXIT_STATUS) is Python's
      // whole reply and gains nothing.
      const stderrText = budget.share !== null && code !== ANSWER_EXIT_STATUS && /decode budget is/u.test(err.text)
        ? `${err.text.replace(/\s+$/u, '')}\n${sharedBudgetSentence(budget.share)}\n`
        : err.text;
      resolvePromise({
        exitCode: code,
        signal,
        timedOut,
        durationMs: Date.now() - startedAt,
        stdout: out.text,
        stderr: stderrText,
        stdoutBytes: out.bytes,
        stderrBytes: err.bytes,
      });
    };

    const settleWithoutInheritedPipes = (
      code: number | null,
      signal: NodeJS.Signals | null,
    ): void => {
      if (forcedSettlement || settled) return;
      forcedSettlement = setTimeout(() => {
        // If `close` still has not arrived, only inherited descriptors are
        // outstanding. The direct child has exited (or reached the hard-kill
        // boundary), so no further output from it can be authoritative. On a
        // timeout/cancellation, kill the still-owned group before dropping the
        // pipes so the computation cannot continue. After an ordinary exit,
        // only drop the descriptors: delaying a group signal until after the
        // leader exited could target an unrelated group if its pid were reused.
        if (terminationStarted) killTree('SIGKILL');
        child.stdout?.destroy();
        child.stderr?.destroy();
        finish(code, signal);
      }, 250);
    };

    softKill = setTimeout(() => {
      timedOut = true;
      beginTermination();
    }, options.timeoutMs);

    child.once('error', error => {
      if (settled) return;
      settled = true;
      cleanup();
      uncount();
      rejectPromise(
        new Error(
          `Could not start ${interpreter}: ${error instanceof Error ? error.message.slice(0, 300) : 'spawn failed'}.`,
        ),
      );
    });

    child.once('exit', (code, signal) => {
      // `close` normally follows immediately after `exit`. A successful child
      // can nevertheless background a descendant that inherits stdout/stderr;
      // without this bounded fallback, that descendant controls the tool's wall
      // clock even though the program we launched has already exited zero.
      settleWithoutInheritedPipes(code, signal ?? null);
    });

    child.once('close', (code, signal) => {
      finish(code, signal ?? null);
    });

    options.signal?.addEventListener('abort', abortRequest, { once: true });
    // Abort can race the listener registration; checking again closes the gap.
    if (options.signal?.aborted) abortRequest();
  });
}

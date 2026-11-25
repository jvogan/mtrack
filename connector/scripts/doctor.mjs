#!/usr/bin/env node
/**
 * Preflight the mtrack connector without changing anything.
 *
 * The doctor starts the built server over stdio, speaks real MCP to it, and
 * checks the things that actually break: a stale build, a tool surface that has
 * drifted from what was reviewed, a viewer resource that will not load, an
 * interpreter that cannot import the package, a missing sandbox grant.
 *
 * Severities are distinct on purpose. FAIL means the connector is broken. WARN
 * means the connector works but something downstream is not ready yet — the
 * viewer bundle, or the Python package. SKIP means an external demo was
 * positively identified as unavailable offline, leaving named coverage gaps.
 * `--strict` promotes every WARN to FAIL.
 *
 * It never prints file contents, and it asserts that the connector's own trace
 * output leaks no path or filename.
 */

import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  copyFileSync,
  existsSync,
  linkSync,
  lstatSync,
  readdirSync,
  statSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  utimesSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

import {
  DEFAULT_CONFIG_TOML_PATH,
  DEFAULT_LOCAL_MCP_PATH,
  MTRACK_CONNECTOR_NAME,
  connectorPaths,
  describeServerMismatch,
  desiredServerEntry,
  readLocalMcpConfig,
  sandboxGrantPresent,
  serverMatches,
} from './lib/claude-science-config.mjs';
import { argvFlags, unlistedFlags } from './lib/argv-flags.mjs';
import { MTRACK_PYTHON_ENV, resolveInterpreter } from './lib/python-env.mjs';
import { ABOVE_FILES_LIMIT, wordsAboveFiles } from './lib/reply-budget.mjs';
import { isolatedPythonCodeArgv } from './lib/python-safe-path.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const paths = connectorPaths(repositoryRoot);

const VIEWER_URI = 'ui://mtrack/viewer.html';
const APP_MIME_TYPE = 'text/html;profile=mcp-app';
const EXPECTED_TOOLS = [
  'mt_apply_curation',
  'mt_apply_kymograph_review',
  'mt_check',
  'mt_columns',
  'mt_compare',
  'mt_curation_add_ops',
  'mt_curation_review',
  'mt_curation_select',
  'mt_dataset_catalog',
  'mt_demo',
  'mt_demo_menu',
  'mt_export',
  'mt_export_viewer',
  'mt_import_tracks',
  'mt_kymograph',
  'mt_look',
  'mt_marks',
  'mt_methods',
  'mt_open_movie',
  'mt_read_review_sheet',
  'mt_regions',
  'mt_review_gallery',
  'mt_save_curation',
  'mt_stats_table',
  'mt_suggest',
  'mt_summarize',
  'mt_synth',
  'mt_track',
  'mt_track_many',
  'mt_track_planes',
  'mt_view',
  'mt_viewer_chunk',
];
const RESULT_FIXTURE = join(connectorRoot, 'fixtures', 'minimal-result.v1.json');
const BUNDLE_FIXTURE = join(connectorRoot, 'fixtures', 'minimal-bundle.v1.json');
const DEMO_DATASET = 'zenodo-4501412-eb3-timelapse';
const DEMO_UNKNOWN_PIXEL_DATASET = 'cil-40366-eb1';
const DEMO_NONCOMMERCIAL_DATASET = 'ssbd-11740-venus-eb1';
const DEMO_CALIBRATED_STRESS_DATASET = 'zenodo-6850280-llcpk1-apoptotic';
const DEMO_DATASETS = [
  DEMO_DATASET,
  DEMO_UNKNOWN_PIXEL_DATASET,
  DEMO_NONCOMMERCIAL_DATASET,
  DEMO_CALIBRATED_STRESS_DATASET,
];
const DEMO_DOCTOR_FRAMES = 3;
/** Strings that must never appear in the connector's stderr. */
const PRIVACY_SENTINELS = [
  'minimal-result.v1.json', 'minimal-bundle.v1.json', 'eb3_tirf_demo',
  // The movie→viewer check writes these. A writing tool has more chances to
  // name a path in a diagnostic than a reading one, so they are worth asserting.
  'doctor-movie.npy', 'doctor-tracked', 'doctor-kymograph',
  'eb3_timelapse.tif', 'cil_40366_eb1.tif',
  'ssbd_11740_eb1.tif', 'v1-steerable-frames-3',
];
/** Small enough that the bundle fixture spans several chunks. */
const CHUNK_BYTES_UNDER_TEST = 2048;
/** Frames in the movie the movie→viewer check simulates. Small and exact. */
const DOCTOR_MOVIE_FRAMES = 12;
/**
 * Deadline for the one `mt_track` call. Generous against a cold interpreter and
 * a loaded machine; the movie is 12 frames of 128x128, which tracks in about two
 * seconds here.
 */
const TRACK_TIMEOUT_MS = 180_000;
/** The smallest `timeout_s` mt_track's input schema accepts, so the cheapest real timeout. */
const MINIMUM_TRACK_TIMEOUT_S = 10;

function usage() {
  return `Preflight the local mtrack connector.

Does not change connector registration, Claude Science configuration, repository
data, or network caches. Protocol checks use temporary files that are removed.
External demo fetch/cache checks run only with --live-demos.

Usage:
  node connector/scripts/doctor.mjs [options]

Options:
  --skip-config      Do not require the Claude Science registration or sandbox grant.
  --strict           Treat every WARN as a failure; cannot combine with --allow-offline.
  --allow-offline    Accept named offline demo coverage gaps and exit 0.
  --live-demos       Explicitly exercise permissive real-demo fetch/cache paths.
  --config <path>    Alternate local-mcp.json path.
  --toml <path>      Alternate config.toml path.
  --timeout-ms <n>   Per-request timeout, 1000-60000 (default 15000).
  --batch-wait-ms <n>
                     Testing only: the doctor's connector answers "Still running"
                     after n ms (1000-3600000) instead of 45 s, to imitate a slow
                     machine. MTRACK_BATCH_WAIT_MS in your shell is ignored.
  --help
`;
}

export function parseArgs(argv) {
  const options = {
    mcpPath: DEFAULT_LOCAL_MCP_PATH,
    tomlPath: DEFAULT_CONFIG_TOML_PATH,
    skipConfig: false,
    strict: false,
    allowOffline: false,
    liveDemos: false,
    timeoutMs: 15_000,
    batchWaitMs: null,
    help: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--help' || arg === '-h') { options.help = true; continue; }
    if (arg === '--skip-config') { options.skipConfig = true; continue; }
    if (arg === '--strict') { options.strict = true; continue; }
    if (arg === '--allow-offline') { options.allowOffline = true; continue; }
    if (arg === '--live-demos') { options.liveDemos = true; continue; }
    if (arg === '--config' || arg === '--toml' || arg === '--timeout-ms' || arg === '--batch-wait-ms') {
      const value = argv[index + 1];
      if (!value || value.startsWith('--')) throw new Error(`${arg} requires a value`);
      index += 1;
      if (arg === '--config') options.mcpPath = resolve(value);
      else if (arg === '--toml') options.tomlPath = resolve(value);
      else if (arg === '--batch-wait-ms') {
        if (!/^[1-9][0-9]*$/u.test(value) || Number(value) < 1000 || Number(value) > 3_600_000) {
          throw new Error('--batch-wait-ms must be an integer from 1000 to 3600000');
        }
        options.batchWaitMs = Number(value);
      } else {
        const timeoutMs = Number(value);
        if (!Number.isInteger(timeoutMs) || timeoutMs < 1000 || timeoutMs > 60_000) {
          throw new Error('--timeout-ms must be an integer from 1000 to 60000');
        }
        options.timeoutMs = timeoutMs;
      }
      continue;
    }
    throw new Error(`Unknown option: ${arg}`);
  }
  // Strict means no gaps. Offline skips already exit 3 by default, so accepting
  // them while asking for strict coverage is contradictory rather than a matter
  // of flag precedence.
  if (options.strict && options.allowOffline) {
    throw new Error('--strict and --allow-offline cannot be used together');
  }
  return options;
}

// ----------------------------------------------------------------- reporting

class Report {
  constructor() {
    this.rows = [];
  }

  add(status, check, detail) {
    this.rows.push({ status, check, detail: detail ?? '' });
    return status;
  }

  pass(check, detail) { return this.add('PASS', check, detail); }

  warn(check, detail) { return this.add('WARN', check, detail); }

  fail(check, detail) { return this.add('FAIL', check, detail); }

  skip(check, detail) { return this.add('SKIP', check, detail); }

  /** Run a check that throws on failure. */
  check(name, run) {
    try {
      return this.pass(name, run());
    } catch (error) {
      return this.fail(name, error instanceof Error ? error.message : String(error));
    }
  }

  print({ strict, allowOffline }) {
    const width = Math.max(...this.rows.map(row => row.check.length), 10);
    process.stdout.write(`\n  ${'STATUS'.padEnd(6)}  ${'CHECK'.padEnd(width)}  DETAIL\n`);
    process.stdout.write(`  ${'-'.repeat(6)}  ${'-'.repeat(width)}  ${'-'.repeat(40)}\n`);
    for (const row of this.rows) {
      const marker = row.status === 'PASS'
        ? '✓ PASS'
        : row.status === 'WARN'
          ? '! WARN'
          : row.status === 'SKIP'
            ? '○ SKIP'
            : '✗ FAIL';
      process.stdout.write(`  ${marker.padEnd(6)}  ${row.check.padEnd(width)}  ${row.detail}\n`);
    }
    const failures = this.rows.filter(row => row.status === 'FAIL').length;
    const warnings = this.rows.filter(row => row.status === 'WARN').length;
    const passes = this.rows.filter(row => row.status === 'PASS').length;
    const skipped = this.rows.filter(row => row.status === 'SKIP');
    process.stdout.write(
      `\n  ${passes} passed / ${warnings} warned / ${failures} failed / ${skipped.length} skipped (offline)\n`,
    );
    if (skipped.length > 0) {
      process.stdout.write('\n  Offline coverage gap:\n');
      for (const row of skipped) {
        process.stdout.write(`    - ${row.check}: ${row.detail}\n`);
      }
    }
    if (failures > 0 || (strict && warnings > 0)) {
      process.stdout.write(
        `  Result: connector doctor FAILED${strict && failures === 0 ? ' (--strict: warnings count as failures)' : ''}\n`,
      );
      return 1;
    }
    if (skipped.length > 0 && !allowOffline) {
      process.stdout.write(
        '  Result: connector doctor INCOMPLETE (offline coverage gap)\n'
        + '  Pass --allow-offline to accept that gap and exit 0.\n',
      );
      return 3;
    }
    process.stdout.write(skipped.length > 0
      ? '  Result: connector doctor PASSED (--allow-offline accepted the named coverage gap)\n'
      : '  Result: connector doctor PASSED\n');
    return 0;
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
  return true;
}

/**
 * The only state that permits an offline skip. Require the complete identity of
 * the server's intentional cache-miss reply; an error, stale schema, wrong
 * dataset, invalid cached movie, or incomplete response must still fail.
 */
function isOfflineDemoMiss(result, datasetId) {
  const structured = result?.structuredContent;
  return result?.isError !== true
    && structured?.schema === 'mtrack.mcp.demo.v1'
    && structured?.status === 'offline'
    && structured?.dataset?.id === datasetId
    && structured?.cache?.movie === 'miss-offline'
    && structured?.cache?.result === 'not-attempted'
    && typeof structured?.fetchCommand === 'string'
    && structured.fetchCommand.length > 0;
}

function checkReadyDemo(report, name, result, datasetId, gap, run) {
  if (isOfflineDemoMiss(result, datasetId)) return report.skip(name, gap);
  return report.check(name, run);
}

/** How `round` in src/text.ts renders a statistic, so expected strings can be built. */
function round3(value) {
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 1000) / 1000);
}

// ------------------------------------------------------------- stdio client

const RESEND_PAUSE_MS = 250;

// The structured marker alone: a finished reply's text can begin "Still running"
// (a movie label), and re-sending a finished write would start a new job.
function isStillRunning(result) {
  return !result?.isError && result?.structuredContent?.stillRunning !== undefined;
}

function stillRunningFailure(params, elapsedMs, sends, result) {
  const last = result ? ` Last reply: "${textOf(result).slice(0, 200)}"` : '';
  return `${params?.name ?? 'the call'} was still running after ${Math.round(elapsedMs / 1000)} s and ${sends} calls.${last} `
    + 'The machine is too busy for the doctor: close other work and run the doctor again.';
}

class StdioMcpClient {
  constructor(child, timeoutMs) {
    this.child = child;
    this.timeoutMs = timeoutMs;
    this.nextId = 1;
    this.pending = new Map();
    // Kept so an exit between two sends fails the next send with the status.
    this.exitStatus = null;
    this.lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
    this.lines.on('line', line => this.handleLine(line));
    child.once('error', error => this.failAll(`connector failed to start (${error.code ?? 'unknown'})`));
    child.once('exit', (code, signal) => {
      this.exitStatus = String(signal ?? code ?? 'unknown');
      if (this.pending.size > 0) this.failAll(`connector exited before replying (${this.exitStatus})`);
    });
  }

  handleLine(line) {
    if (!line.trim()) return;
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      this.failAll('connector wrote non-JSON data to protocol stdout');
      return;
    }
    if (message.id === undefined) return;
    const pending = this.pending.get(message.id);
    if (!pending) return;
    this.pending.delete(message.id);
    clearTimeout(pending.timer);
    if (message.error) pending.reject(new Error(`MCP ${pending.method} failed: code ${message.error.code ?? '?'}`));
    else pending.resolve(message.result);
  }

  failAll(message) {
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error(message));
    }
    this.pending.clear();
  }

  /**
   * `timeoutMs` is overridable per request because one tool is not like the
   * others: `mt_track` runs a real pipeline, and holding it to the same deadline
   * as a `tools/list` would make the honest answer "too slow" instead of "wrong".
   */
  async request(method, params = {}, timeoutMs = this.timeoutMs) {
    // A long call not done inside the connector's wait answers "Still running"
    // and asks for the same call again; a host re-sends it, so the doctor does
    // too, within one deadline on a monotonic clock checked before every send.
    const started = performance.now();
    const deadline = started + timeoutMs;
    let sends = 0;
    let last = null;
    for (;;) {
      const remaining = deadline - performance.now();
      if (remaining <= 0) throw new Error(stillRunningFailure(params, performance.now() - started, sends, last));
      let result;
      try {
        result = await this.send(method, params, Math.ceil(remaining));
      } catch (error) {
        if (last === null || !/timed out/u.test(String(error?.message))) throw error;
        throw new Error(stillRunningFailure(params, performance.now() - started, sends + 1, last));
      }
      sends += 1;
      if (method !== 'tools/call' || !isStillRunning(result)) return result;
      last = result;
      await new Promise(resolvePromise => setTimeout(resolvePromise, RESEND_PAUSE_MS));
    }
  }

  send(method, params, timeoutMs) {
    if (this.exitStatus !== null) {
      return Promise.reject(new Error(`connector exited before replying (${this.exitStatus})`));
    }
    const id = this.nextId;
    this.nextId += 1;
    return new Promise((resolvePromise, rejectPromise) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        rejectPromise(new Error(`MCP ${method} timed out after ${timeoutMs} ms`));
      }, timeoutMs);
      this.pending.set(id, { resolve: resolvePromise, reject: rejectPromise, timer, method });
      this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`);
    });
  }

  notify(method, params = {}) {
    this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method, params })}\n`);
  }

  async close() {
    this.lines.close();
    this.child.stdin.end();
    if (this.child.exitCode !== null || this.child.signalCode !== null) return;
    await new Promise(resolvePromise => {
      const timer = setTimeout(() => {
        this.child.kill('SIGTERM');
        resolvePromise();
      }, 500);
      this.child.once('exit', () => {
        clearTimeout(timer);
        resolvePromise();
      });
    });
  }
}

function captureStream(stream, maximumBytes = 512 * 1024) {
  const chunks = [];
  let bytes = 0;
  let truncated = false;
  stream.on('data', chunk => {
    const buffer = Buffer.from(chunk);
    if (bytes >= maximumBytes) { truncated = true; return; }
    const retained = buffer.subarray(0, maximumBytes - bytes);
    chunks.push(retained);
    bytes += retained.length;
    if (retained.length !== buffer.length) truncated = true;
  });
  return () => ({ text: Buffer.concat(chunks).toString('utf8'), bytes, truncated });
}

let doctorHome;
/** Set from --batch-wait-ms by runDoctor; null keeps the connector's own wait. */
let batchWaitOverride = null;

function isolatedDoctorHome() {
  if (doctorHome === undefined) {
    doctorHome = mkdtempSync(join(tmpdir(), 'mtrack-doctor-home-'));
  }
  return doctorHome;
}

function connectorEnvironment(interpreterPath, demoCache) {
  const home = isolatedDoctorHome();
  const dataHome = join(home, 'data');
  mkdirSync(dataHome, { recursive: true, mode: 0o700 });
  const environment = {
    HOME: home,
    PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
    TMPDIR: tmpdir(),
    LANG: 'C.UTF-8',
    MTRACK_NODE_BIN: process.execPath,
    MTRACK_ROOT: repositoryRoot,
    MTRACK_DATA_HOME: dataHome,
    MTRACK_DATA_DIR: join(dataHome, 'datasets'),
    MTRACK_DEMO_CACHE: demoCache || join(dataHome, 'demo'),
    MTRACK_MCP_TRACE: '1',
    // Force the bundle fixture across several chunks. Multi-chunk reassembly is
    // the path a real movie takes and the one that can go wrong — a single chunk
    // is the same code with one iteration, so testing the harder case is the
    // better use of the run.
    MTRACK_CHUNK_BYTES: String(CHUNK_BYTES_UNDER_TEST),
    // Exactly 512 possible chunks: the embedded bridge's hard ceiling.
    MTRACK_MAX_INPUT_BYTES: String(CHUNK_BYTES_UNDER_TEST * 512),
  };
  if (interpreterPath) environment.MTRACK_PYTHON = interpreterPath;
  // The connector answers a long call "Still running" after this wait (45 s
  // unset). Only --batch-wait-ms sets it, so a short value can stand in for a
  // slow machine; the shell's MTRACK_BATCH_WAIT_MS never reaches a normal run.
  if (batchWaitOverride !== null) environment.MTRACK_BATCH_WAIT_MS = String(batchWaitOverride);
  return environment;
}

function textOf(result) {
  const item = result?.content?.find(entry => entry?.type === 'text');
  return typeof item?.text === 'string' ? item.text : '';
}

function toolResourceUri(tool) {
  return tool?._meta?.ui?.resourceUri ?? tool?._meta?.['ui/resourceUri'];
}

/**
 * The movie extensions `src/server.ts` declares, read out of the source.
 *
 * Same reason the CLI-flag check reads `buildTrackArgv` rather than keeping a list
 * beside it: a hand-kept list guards only the formats someone remembered to add in
 * both places, and the drift that happens is a format added in one.
 */
function declaredMovieExtensions() {
  const source = readFileSync(join(connectorRoot, 'src', 'server.ts'), 'utf8');
  const from = source.indexOf('const MOVIE_EXTENSIONS = [');
  if (from < 0) throw new Error('MOVIE_EXTENSIONS is no longer declared in src/server.ts');
  const to = source.indexOf('] as const;', from);
  if (to < 0) throw new Error('MOVIE_EXTENSIONS is no longer a closed array literal in src/server.ts');
  return [...new Set(source.slice(from, to).match(/'\.[a-z0-9]+'/gu)?.map(match => match.slice(1, -1)) ?? [])];
}

const MICROSCOPE_EXTENSIONS = ['.nd2', '.czi', '.lif', '.lsm', '.oib', '.oif'];

// ------------------------------------------------------------- static checks

function checkFiles(report) {
  const [major, minor] = process.versions.node.split('.').map(Number);
  if (major > 22 || (major === 22 && minor >= 12)) report.pass('node version', `v${process.versions.node}`);
  else report.fail('node version', `v${process.versions.node} is older than the required v22.12`);

  report.check('launcher executable', () => {
    const stat = lstatSync(paths.launcher);
    assert(stat.isFile(), `${paths.launcher} is not a regular file`);
    assert(Boolean(stat.mode & 0o111), `${paths.launcher} is not executable (chmod +x it)`);
    return paths.launcher;
  });

  report.check('server bundle built', () => {
    assert(existsSync(paths.server), `${paths.server} is missing — run "npm run build" in connector/`);
    const stat = lstatSync(paths.server);
    assert(stat.isFile() && !stat.isSymbolicLink(), `${paths.server} is not a regular file`);
    return `${stat.size} bytes`;
  });

  let appHtml = null;
  report.check('app page built', () => {
    assert(existsSync(paths.app), `${paths.app} is missing — run "npm run build" in connector/`);
    appHtml = readFileSync(paths.app, 'utf8');
    assert(appHtml.includes('data-mtrack-bridge'), 'the app page does not contain the MCP bridge');
    assert(appHtml.includes('id="mtrack-root"'), 'the app page has no #mtrack-root mount element');
    return `${Buffer.byteLength(appHtml, 'utf8')} bytes, sha256 ${createHash('sha256').update(appHtml, 'utf8').digest('hex').slice(0, 12)}…`;
  });

  if (appHtml !== null) {
    if (appHtml.includes('data-mtrack-viewer="present"') && appHtml.includes('data-mtrack-viewer-bundle')) {
      report.pass('viewer bundle inlined', 'the viewer bundle is embedded and exposes window.mtrackViewer');
    } else if (appHtml.includes('data-mtrack-viewer="incompatible"')) {
      report.warn(
        'viewer bundle inlined',
        'a viewer bundle exists but does not define window.mtrackViewer, so it was not embedded. The app page explains the seam; the standalone HTML artifact is unaffected.',
      );
    } else {
      report.warn(
        'viewer bundle inlined',
        'not present — the app page shows its "viewer bundle not built" state. Build the viewer, then re-run "npm run build" in connector/.',
      );
    }
    const external = /(?:src|href)\s*=\s*["'](?!#)(?:[a-z]+:)?\/\//iu.exec(appHtml);
    if (external) report.fail('app page is self-contained', `references an external host: ${external[0]}`);
    else report.pass('app page is self-contained', 'no external src/href — survives the empty CSP allowlist');
  }

  // The artifact template is the delivery path that does not depend on the host
  // mounting an MCP App, so its absence is reported separately from the App page.
  if (existsSync(paths.artifactTemplate)) {
    const template = readFileSync(paths.artifactTemplate, 'utf8');
    const hasSlot = /<script type="application\/json" id="mtrack-bundle"><\/script>/u.test(template);
    const hasBuild = /<meta name="mtrack-artifact-build" content="[a-f0-9]{64}">/u.test(template);
    if (hasSlot && hasBuild) {
      report.pass(
        'artifact template built',
        `${Buffer.byteLength(template, 'utf8')} bytes, empty #mtrack-bundle slot, build identity present`,
      );
    } else {
      report.fail(
        'artifact template built',
        `${paths.artifactTemplate} is malformed (${hasSlot ? '' : 'no data slot; '}${hasBuild ? '' : 'no build identity'}). Re-run npm run build.`,
      );
    }
  } else {
    report.warn(
      'artifact template built',
      'not present — mt_export_viewer will fail. It is built from viewer/dist, so build the viewer then re-run npm run build.',
    );
  }

  // Everything after this point speaks MCP to `dist`, not to `src`. If `dist` is
  // older than the sources it was built from, every result below describes code
  // that is not the code in this repository — and it describes it confidently, in
  // either direction. That happened twice while this connector was being built:
  // once a source fix was read as still broken, once a deliberately broken build
  // was left behind and four checks failed against correct source. Both cost real
  // time and one nearly produced a wrong conclusion about a fix, so the freshness
  // question is asked before the answers are trusted rather than after.
  report.check('the built connector is the connector in this repository', () => {
    const builtAt = existsSync(paths.server) ? statSync(paths.server).mtimeMs : null;
    assert(builtAt !== null, `${paths.server} does not exist — run "npm run build" in connector/`);
    let newest = { path: null, mtimeMs: 0 };
    const walk = (directory) => {
      if (!existsSync(directory)) return;
      for (const entry of readdirSync(directory, { withFileTypes: true })) {
        const full = join(directory, entry.name);
        if (entry.isDirectory()) {
          walk(full);
          continue;
        }
        if (!/\.(?:ts|mjs|js|json)$/u.test(entry.name)) continue;
        const { mtimeMs } = statSync(full);
        if (mtimeMs > newest.mtimeMs) newest = { path: full, mtimeMs };
      }
    };
    walk(join(connectorRoot, 'src'));
    walk(join(connectorRoot, 'app'));
    assert(newest.path !== null, 'no connector sources found to compare against');
    assert(builtAt >= newest.mtimeMs,
      `${basename(newest.path)} is newer than the build. Everything below would be testing stale code — run "npm run build" in connector/ first.`);
    const ageS = Math.round((builtAt - newest.mtimeMs) / 1000);
    return `built after its newest source (${basename(newest.path)}, ${ageS} s earlier)`;
  });

  report.check('fixtures present', () => {
    assert(existsSync(RESULT_FIXTURE), `${RESULT_FIXTURE} is missing`);
    assert(existsSync(BUNDLE_FIXTURE), `${BUNDLE_FIXTURE} is missing`);
    return 'minimal-result.v1.json, minimal-bundle.v1.json';
  });
}

/**
 * Run a snippet in the analysis interpreter, with the same flags the server uses
 * so the doctor validates the import the server will actually perform. The
 * isolated bootstrap keeps the working directory off `sys.path` on Python
 * 3.10 as well as newer interpreters.
 */
function probePython(interpreterPath, code, timeoutMs = 60_000) {
  return new Promise(resolvePromise => {
    const home = join(isolatedDoctorHome(), 'python-probe-home');
    mkdirSync(home, { recursive: true, mode: 0o700 });
    const sourceRoot = join(repositoryRoot, 'python', 'src');
    const child = spawn(interpreterPath, isolatedPythonCodeArgv([sourceRoot], code), {
      cwd: repositoryRoot,
      env: {
        HOME: home,
        PATH: '/usr/bin:/bin',
        TMPDIR: tmpdir(),
        LANG: 'C.UTF-8',
        PYTHONNOUSERSITE: '1',
        PYTHONDONTWRITEBYTECODE: '1',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    // `mtrack track --help` is about 9.7 kB and names `--output` after byte
    // 8,700, so an 8 KiB cap made the flag check report it missing.
    const stdout = captureStream(child.stdout, 65536);
    const stderr = captureStream(child.stderr, 8192);
    const timer = setTimeout(() => child.kill('SIGKILL'), timeoutMs);
    child.once('error', error => {
      clearTimeout(timer);
      resolvePromise({ code: null, stdout: '', stderr: String(error) });
    });
    child.once('close', code => {
      clearTimeout(timer);
      resolvePromise({ code, stdout: stdout().text.trim(), stderr: stderr().text.trim() });
    });
  });
}

/**
 * Returns the interpreter when `python -m mtrack track` is usable, so the
 * protocol session knows whether the movie→viewer check can run at all. A
 * missing Python is already reported here; the later check must skip quietly
 * rather than fail a second time for the same reason.
 */
async function checkPython(report) {
  const interpreter = resolveInterpreter(process.env, repositoryRoot);
  if (!interpreter.ok) {
    report.fail(
      `${MTRACK_PYTHON_ENV} resolves`,
      `${interpreter.path} — ${interpreter.reason}. Point ${MTRACK_PYTHON_ENV} at a conda env's bin/python and re-run install-local.`,
    );
    return null;
  }
  report.pass(
    `${MTRACK_PYTHON_ENV} resolves`,
    `${interpreter.path} (${interpreter.fromEnv ? `from ${MTRACK_PYTHON_ENV}` : 'resolved default'})`,
  );

  const pythonPath = join(repositoryRoot, 'python', 'src');
  const probe = (code) => probePython(interpreter.path, code);

  // `__file__` is None for an implicit namespace package, which is what a
  // directory with no `__init__.py` produces. That imports without error and
  // then fails on first use, so the doctor treats it as not-importable.
  const imported = await probe([
    'import mtrack',
    'assert getattr(mtrack, "__file__", None), "mtrack resolved to an implicit namespace package (no __init__.py)"',
    'print(getattr(mtrack, "__version__", "version unknown"))',
  ].join('\n'));

  if (imported.code === 0) {
    report.pass('python -c "import mtrack"', `mtrack ${imported.stdout || 'imported'} via explicit source root ${pythonPath}`);
  } else {
    const reason = imported.stderr.split('\n').filter(Boolean).at(-1) ?? `exit ${imported.code}`;
    report.warn(
      'python -c "import mtrack"',
      `failed: ${reason.slice(0, 200)} — mt_view, mt_summarize and mt_open_movie are unaffected; mt_track needs this.`,
    );
    return null;
  }

  // mt_track invokes `python -m mtrack track`, so the CLI has to exist and has to
  // accept the flags in `buildTrackArgv`. A drift here shows up as an
  // "unrecognized arguments" error at call time, which this catches earlier.
  const cli = await probe([
    'import importlib.util, sys',
    'spec = importlib.util.find_spec("mtrack.__main__")',
    'sys.exit(0 if spec else 3)',
  ].join('\n'));
  if (cli.code !== 0) {
    report.warn(
      'python -m mtrack CLI present',
      'mtrack has no __main__ module yet, so mt_track cannot run. mt_view and mt_summarize are unaffected.',
    );
    return null;
  }
  const help = await probe([
    'import io, contextlib, runpy, sys',
    'sys.argv = ["mtrack", "track", "--help"]',
    'buffer = io.StringIO()',
    'try:',
    '    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):',
    '        runpy.run_module("mtrack", run_name="__main__")',
    'except SystemExit:',
    '    pass',
    'print(buffer.getvalue())',
  ].join('\n'));
  // Read the flags out of `buildTrackArgv` itself instead of keeping a second
  // list beside it. A hand-maintained list only catches a flag that someone
  // remembered to add in both places; the failure that actually happens is a typo
  // in python.ts, and a list that does not come from python.ts cannot see it.
  let expectedFlags = [];
  let flagSourceError = null;
  try {
    expectedFlags = argvFlags(readFileSync(join(connectorRoot, 'src', 'python.ts'), 'utf8'), 'buildTrackArgv');
  } catch (error) {
    flagSourceError = error instanceof Error ? error.message : String(error);
  }
  const missing = unlistedFlags(expectedFlags, help.stdout);
  if (flagSourceError) {
    report.warn('mt_track CLI flags agree', `could not read the flags mt_track emits: ${flagSourceError}`);
  } else if (help.code === 0 && missing.length === 0) {
    report.pass('mt_track CLI flags agree', `python -m mtrack track accepts all ${expectedFlags.length} flags mt_track emits`);
  } else {
    report.warn(
      'mt_track CLI flags agree',
      missing.length > 0
        ? `python -m mtrack track --help does not mention ${missing.join(', ')}; mt_track would fail with "unrecognized arguments"`
        : `could not read the CLI help (exit ${help.code})`,
    );
  }

  const kymographHelp = await probe([
    'import io, contextlib, runpy, sys',
    'sys.argv = ["mtrack", "kymograph", "--help"]',
    'buffer = io.StringIO()',
    'try:',
    '    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):',
    '        runpy.run_module("mtrack", run_name="__main__")',
    'except SystemExit:',
    '    pass',
    'print(buffer.getvalue())',
  ].join('\n'));
  let expectedKymographFlags = [];
  let kymographFlagSourceError = null;
  try {
    expectedKymographFlags = argvFlags(readFileSync(join(connectorRoot, 'src', 'python.ts'), 'utf8'), 'buildKymographArgv');
  } catch (error) {
    kymographFlagSourceError = error instanceof Error ? error.message : String(error);
  }
  const missingKymographFlags = unlistedFlags(expectedKymographFlags, kymographHelp.stdout);
  if (kymographFlagSourceError) {
    report.warn(
      'mt_kymograph CLI flags agree',
      `could not read the flags mt_kymograph emits: ${kymographFlagSourceError}`,
    );
  } else if (kymographHelp.code === 0 && missingKymographFlags.length === 0) {
    report.pass(
      'mt_kymograph CLI flags agree',
      `python -m mtrack kymograph accepts all ${expectedKymographFlags.length} flags mt_kymograph emits`,
    );
  } else {
    report.warn(
      'mt_kymograph CLI flags agree',
      missingKymographFlags.length > 0
        ? `python -m mtrack kymograph --help does not mention ${missingKymographFlags.join(', ')}`
        : `could not read the CLI help (exit ${kymographHelp.code})`,
    );
  }

  // And the same question for `mt_synth`, which is the tool a new user reaches
  // first. A flag drift here breaks the one call that is meant to work on a
  // fresh clone with no data at all, so it is worth its own check.
  const synthHelp = await probe([
    'import io, contextlib, runpy, sys',
    'sys.argv = ["mtrack", "synth", "--help"]',
    'buffer = io.StringIO()',
    'try:',
    '    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):',
    '        runpy.run_module("mtrack", run_name="__main__")',
    'except SystemExit:',
    '    pass',
    'print(buffer.getvalue())',
  ].join('\n'));
  let expectedSynthFlags = [];
  let synthFlagSourceError = null;
  try {
    const source = readFileSync(join(connectorRoot, 'src', 'python.ts'), 'utf8');
    const from = source.indexOf('export function buildSynthArgv');
    if (from < 0) throw new Error('buildSynthArgv is no longer declared in src/python.ts');
    const rest = source.slice(from);
    const to = rest.indexOf('\nexport ', 1);
    const body = to === -1 ? rest : rest.slice(0, to);
    expectedSynthFlags = [
      ...new Set(body.match(/'--[a-z0-9-]+'/gu)?.map(match => match.slice(1, -1)) ?? []),
    ];
    // Ten, not twelve: this surface deliberately exposes four simulator fields
    // and nothing else. A floor above what the function can legitimately emit
    // would fail on a correct connector.
    if (expectedSynthFlags.length < 10) {
      throw new Error(`only ${expectedSynthFlags.length} flags could be read out of buildSynthArgv`);
    }
  } catch (error) {
    synthFlagSourceError = error instanceof Error ? error.message : String(error);
  }
  const missingSynthFlags = expectedSynthFlags.filter(flag => !synthHelp.stdout.includes(flag));
  if (synthFlagSourceError) {
    report.warn(
      'mt_synth CLI flags agree',
      `could not read the flags mt_synth emits: ${synthFlagSourceError}`,
    );
  } else if (synthHelp.code === 0 && missingSynthFlags.length === 0) {
    report.pass(
      'mt_synth CLI flags agree',
      `python -m mtrack synth accepts all ${expectedSynthFlags.length} flags mt_synth emits`,
    );
  } else {
    report.warn(
      'mt_synth CLI flags agree',
      missingSynthFlags.length > 0
        ? `python -m mtrack synth --help does not mention ${missingSynthFlags.join(', ')}`
        : `could not read the CLI help (exit ${synthHelp.code})`,
    );
  }

  // And for `mt_regions`, which runs a module of its own rather than a
  // `python -m mtrack` subcommand. Its free-text values use `--flag=value`, so
  // the flag names are read from both quoting styles in `buildRegionsArgv`.
  const regionsHelp = await probe([
    'import io, contextlib, runpy, sys',
    'sys.argv = ["mtrack.regions", "--help"]',
    'buffer = io.StringIO()',
    'try:',
    '    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):',
    '        runpy.run_module("mtrack.regions", run_name="__main__")',
    'except SystemExit:',
    '    pass',
    'print(buffer.getvalue())',
  ].join('\n'));
  let expectedRegionsFlags = [];
  let regionsFlagSourceError = null;
  try {
    const source = readFileSync(join(connectorRoot, 'src', 'python.ts'), 'utf8');
    const from = source.indexOf('export function buildRegionsArgv');
    if (from < 0) throw new Error('buildRegionsArgv is no longer declared in src/python.ts');
    const rest = source.slice(from);
    const to = rest.indexOf('\nexport ', 1);
    const body = to === -1 ? rest : rest.slice(0, to);
    expectedRegionsFlags = [
      ...new Set([...body.matchAll(/[`']--([a-z0-9-]+)[=']/gu)].map(match => `--${match[1]}`)),
    ];
    if (expectedRegionsFlags.length < 12) {
      throw new Error(`only ${expectedRegionsFlags.length} flags could be read out of buildRegionsArgv`);
    }
  } catch (error) {
    regionsFlagSourceError = error instanceof Error ? error.message : String(error);
  }
  const missingRegionsFlags = expectedRegionsFlags.filter(flag => !regionsHelp.stdout.includes(flag));
  if (regionsFlagSourceError) {
    report.warn('mt_regions CLI flags agree', `could not read the flags mt_regions emits: ${regionsFlagSourceError}`);
  } else if (regionsHelp.code === 0 && missingRegionsFlags.length === 0) {
    report.pass(
      'mt_regions CLI flags agree',
      `python -m mtrack.regions accepts all ${expectedRegionsFlags.length} flags mt_regions emits`,
    );
  } else {
    report.warn(
      'mt_regions CLI flags agree',
      missingRegionsFlags.length > 0
        ? `python -m mtrack.regions --help does not mention ${missingRegionsFlags.join(', ')}`
        : `could not read the CLI help (exit ${regionsHelp.code})`,
    );
  }

  // The curation and gallery modules, which the three newer tools run. Each
  // builder is read for both quoting styles, as for mt_regions.
  for (const [check, module, subcommand, builder, minimum] of [
    ['mt_curation_add_ops CLI flags agree', 'mtrack.curation', 'add-ops', 'buildCurationAddOpsArgv', 6],
    ['mt_curation_review CLI flags agree', 'mtrack.curation', 'review', 'buildCurationReviewArgv', 2],
    ['curated viewer CLI flags agree', 'mtrack.app_tools', 'apply', 'buildApplyCurationViewerArgv', 5],
    ['analysis workflow CLI flags agree', 'mtrack.app_tools', null, 'buildAppToolArgv', 1],
    ['mt_curation_select CLI flags agree', 'mtrack.curation', 'select', 'buildCurationSelectArgv', 5],
    ['mt_review_gallery CLI flags agree', 'mtrack.gallery', null, 'buildGalleryArgv', 2],
    ['mt_stats_table CLI flags agree', 'mtrack', 'table', 'buildTableArgv', 4],
  ]) {
    const moduleHelp = await probe([
      'import io, contextlib, runpy, sys',
      `sys.argv = ${JSON.stringify([module, ...(subcommand === null ? [] : [subcommand]), '--help'])}`,
      'buffer = io.StringIO()',
      'try:',
      '    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):',
      `        runpy.run_module(${JSON.stringify(module)}, run_name="__main__")`,
      'except SystemExit:',
      '    pass',
      'print(buffer.getvalue())',
    ].join('\n'));
    let flags = [];
    let flagError = null;
    try {
      const source = readFileSync(join(connectorRoot, 'src', 'python.ts'), 'utf8');
      const from = source.indexOf(`export function ${builder}`);
      if (from < 0) throw new Error(`${builder} is no longer declared in src/python.ts`);
      const rest = source.slice(from);
      const to = rest.indexOf('\nexport ', 1);
      const body = to === -1 ? rest : rest.slice(0, to);
      flags = [...new Set([...body.matchAll(/[`']--([a-z0-9-]+)[=']/gu)].map(match => `--${match[1]}`))];
      if (flags.length < minimum) throw new Error(`only ${flags.length} flags could be read out of ${builder}`);
    } catch (error) {
      flagError = error instanceof Error ? error.message : String(error);
    }
    const missingFlags = flags.filter(flag => !moduleHelp.stdout.includes(flag));
    if (flagError) {
      report.warn(check, `could not read the flags: ${flagError}`);
    } else if (moduleHelp.code === 0 && missingFlags.length === 0) {
      report.pass(check, `python -m ${module}${subcommand === null ? '' : ` ${subcommand}`} accepts all ${flags.length} flags the tool emits`);
    } else {
      report.warn(
        check,
        missingFlags.length > 0
          ? `python -m ${module} --help does not mention ${missingFlags.join(', ')}`
          : `could not read the CLI help (exit ${moduleHelp.code})`,
      );
    }
  }

  // Compare the connector extensions with the loader's supported suffixes.
  const loaderSets = await probe([
    'import json',
    'from mtrack import io',
    'readable = sorted(io._READABLE_SUFFIXES)',
    'refused = sorted(getattr(io, "_VENDOR_SUFFIXES", None) or ())',
    'print(json.dumps({"readable": readable, "refused": refused}))',
  ].join('\n'));
  if (help.code === 0) {
    report.check('the connector advertises the formats the loader reads', () => {
      const source = readFileSync(join(connectorRoot, 'src', 'server.ts'), 'utf8');
      const block = /const MOVIE_EXTENSIONS = \[(?<body>[\s\S]*?)\] as const;/u.exec(source);
      assert(block?.groups?.body !== undefined, 'MOVIE_EXTENSIONS is no longer declared in src/server.ts');
      const declared = new Set(block.groups.body.match(/'\.[a-z0-9]+'/gu)?.map(m => m.slice(1, -1)) ?? []);
      assert(declared.size >= 16, `only ${declared.size} extensions could be read out of MOVIE_EXTENSIONS`);
      // Scoped to the positional argument's own help, not the whole page: the
      // page also contains schema names like `mtrack.result.v1` and module paths,
      // and scraping those made this check fail for `.v1` and `.synth`. argparse
      // wraps the text across lines, so the whitespace is collapsed first.
      const flat = help.stdout.replace(/\s+/gu, ' ');
      const formatHelp = /movie file:(?<list>.*?)Same as --movie/iu.exec(flat)?.groups?.list;
      assert(formatHelp !== undefined,
        'could not find the movie-format list in python -m mtrack track --help, so the two lists cannot be compared');
      const advertised = new Set(formatHelp.match(/\.[a-z0-9]{2,5}\b/gu) ?? []);
      // `.ome.tif` is read by its trailing `.tif`, and a host matches the trailing
      // suffix, so the connector is right not to list the compound spellings.
      const compound = new Set(['.ome']);
      const unread = [...declared].filter(ext => !advertised.has(ext) && !compound.has(ext));
      assert(unread.length === 0,
        `MOVIE_EXTENSIONS advertises ${unread.join(', ')}, which the CLI help does not list — either the loader cannot read it or the help is stale`);
      const undeclared = [...advertised].filter(ext => !declared.has(ext) && !compound.has(ext));
      assert(undeclared.length === 0,
        `the CLI help lists ${undeclared.join(', ')}, which MOVIE_EXTENSIONS does not, so a clicked file of that type finds no app`);
      return `${declared.size} extensions, agreeing in both directions with python -m mtrack track --help`;
    });
  }
  // The connector sends every microscope file to Python, so the loader must read
  // each one: a suffix it refuses would cost a spawn that could only fail. Both
  // sets come from mtrack.io; a set that cannot be read fails the check.
  report.check('the loader reads every microscope format the connector sends it', () => {
    assert(loaderSets.code === 0, `could not read the loader's suffix sets from mtrack.io (exit ${loaderSets.code}): ${String(loaderSets.stderr ?? '').trim().split('\n').at(-1) ?? ''}`);
    let sets;
    try {
      sets = JSON.parse(loaderSets.stdout.trim().split('\n').at(-1) ?? '');
    } catch {
      throw new Error(`the loader's suffix sets are not JSON: ${loaderSets.stdout.slice(0, 200)}`);
    }
    const isSuffixList = value => Array.isArray(value) && value.every(entry => typeof entry === 'string' && /^(?:\.[a-z0-9]{2,5})+$/u.test(entry));
    assert(isSuffixList(sets?.readable) && sets.readable.length > 0, 'mtrack.io._READABLE_SUFFIXES is not a list of suffixes');
    assert(isSuffixList(sets?.refused), 'mtrack.io._VENDOR_SUFFIXES is not a list of suffixes');
    const readable = new Set(sets.readable);
    const refused = MICROSCOPE_EXTENSIONS.filter(extension => !readable.has(extension) || sets.refused.includes(extension));
    assert(refused.length === 0, `the loader does not read ${refused.join(', ')}, which the connector sends to Python`);
    return `the loader reads all ${MICROSCOPE_EXTENSIONS.length}: ${MICROSCOPE_EXTENSIONS.join(', ')}`;
  });
  return interpreter;
}

function checkRegistration(report, options) {
  const interpreter = resolveInterpreter(process.env, repositoryRoot);
  const desired = desiredServerEntry(repositoryRoot, {
    ...(interpreter.ok ? { pythonBinary: interpreter.path } : {}),
  });
  let document;
  try {
    document = readLocalMcpConfig(options.mcpPath);
  } catch (error) {
    report.fail('connector registered', error instanceof Error ? error.message : String(error));
    return;
  }
  const entry = document.config.servers.find(server => server?.name === MTRACK_CONNECTOR_NAME);
  if (serverMatches(entry, desired)) {
    report.pass('connector registered', `${MTRACK_CONNECTOR_NAME} in ${options.mcpPath}`);
  } else {
    report.fail(
      'connector registered',
      `${describeServerMismatch(entry, desired).join(', ')} — run "node connector/scripts/install-local.mjs"`,
    );
  }
  const others = document.config.servers.filter(server => server?.name !== MTRACK_CONNECTOR_NAME).map(server => server?.name);
  report.pass('other connectors intact', others.length === 0 ? 'none registered' : others.join(', '));

  // Only the config.toml half is observable from a terminal. The host-folder
  // mount, requested in the app with request_host_access, is what the connector *spawn*
  // needs, and nothing here can see it — so this check is named for the half it
  // actually reads, and neither outcome is evidence about the other grant.
  const grant = sandboxGrantPresent(repositoryRoot, options.tomlPath);
  if (grant.ok) {
    report.pass(
      'config.toml sandbox grant',
      `${paths.root} is in [sandbox] user_read_paths — the separate host-folder mount is not checkable here`,
    );
  } else {
    report.fail(
      'config.toml sandbox grant',
      `${grant.reason} — run install-local to add it. A host-folder mount is also required and does not replace it: in Claude Science, ask the assistant to call request_host_access on ${paths.root} with mode "rw", then approve the permission prompt. Then fully relaunch Claude Science`,
    );
  }
}

// ------------------------------------------------------- movie → viewer check

/**
 * The headline claim of this connector is that a movie becomes visible tracks
 * without leaving the app. Nothing else in the doctor tests it: every other check
 * starts from a fixture that already contains tracks, so the step that turns
 * pixels into a viewer bundle — the one the user actually waits on — was until
 * now unmeasured.
 *
 * The movie is simulated rather than shipped. A checked-in movie would be either
 * too small to be a real exercise or too large to keep in git, and the licences
 * on real microtubule data forbid redistribution; `mtrack.synth` gives us twelve
 * frames with a known answer in about two seconds. It is written as `.npy` so the
 * check needs numpy and nothing else.
 */
async function checkMovieToViewer(report, client, interpreter) {
  if (!interpreter) {
    report.warn('movie to viewer in one call', 'skipped: the analysis interpreter is not usable (reported above)');
    return;
  }

  const prepared = await probePython(interpreter.path, [
    'import json, os, tempfile',
    'import numpy as np',
    'import mtrack',
    'directory = tempfile.mkdtemp(prefix="mtrack-doctor-")',
    `movie, _truth = mtrack.synth.simulate(n_frames=${DOCTOR_MOVIE_FRAMES}, height_px=128, width_px=128,`,
    '                                      n_microtubules=6, seed=7,',
    '                                      pixel_size_um=0.107, frame_interval_s=2.0)',
    'frames = np.asarray(getattr(movie, "frames", movie), dtype=np.float32)',
    'path = os.path.join(directory, "doctor-movie.npy")',
    'np.save(path, frames)',
    'print(json.dumps({"directory": directory, "movie": path, "frames": int(frames.shape[0])}))',
  ].join('\n'));

  let scratch = null;
  try {
    const line = prepared.stdout.split('\n').filter(Boolean).at(-1);
    scratch = line ? JSON.parse(line) : null;
  } catch {
    scratch = null;
  }
  if (prepared.code !== 0 || !scratch?.movie || scratch.frames !== DOCTOR_MOVIE_FRAMES) {
    report.warn(
      'movie to viewer in one call',
      `could not simulate a movie to track: ${(prepared.stderr.split('\n').filter(Boolean).at(-1) ?? `exit ${prepared.code}`).slice(0, 200)}`,
    );
    return;
  }

  const resultPath = join(scratch.directory, 'doctor-tracked.json');
  const bundlePath = join(scratch.directory, 'doctor-tracked.viewer.json');
  try {
    const tracked = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: resultPath,
        viewer_bundle_path: bundlePath,
        axes: 'TYX',
        pixel_size_um: 0.107,
        frame_interval_s: 2.0,
      },
    }, TRACK_TIMEOUT_MS);

    const trackedDocument = JSON.parse(readFileSync(resultPath, 'utf8'));
    let handle = null;
    report.check('movie to viewer in one call', () => {
      assert(!tracked?.isError, `mt_track returned an error: ${textOf(tracked).slice(0, 400)}`);
      const structured = tracked?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.track.v1', `unexpected schema ${structured?.schema}`);
      assert(structured?.status === 'ok', `status ${structured?.status}: ${structured?.stderrTail?.slice(-300)}`);
      // The flag is what makes the run keep its frames, so its presence in the
      // argv is the part of this that can silently regress.
      assert(structured?.argv?.includes('--viewer-bundle'), 'the spawn did not pass --viewer-bundle');
      assert(existsSync(bundlePath), 'no viewer bundle exists on disk');
      // Compared after resolution, not textually: the connector canonicalises
      // output paths so it can tell two names for one file apart, and on macOS a
      // temporary directory reports as /private/var rather than /var.
      assert(
        typeof structured?.viewerBundlePath === 'string'
          && existsSync(structured.viewerBundlePath)
          && realpathSync(structured.viewerBundlePath) === realpathSync(bundlePath),
        `the result names ${structured?.viewerBundlePath}, which is not the bundle it wrote`,
      );
      assert(structured?.viewerStatus === 'ready', `viewerStatus is ${structured?.viewerStatus}, expected ready`);
      assert(structured?.document?.source?.nFrames === DOCTOR_MOVIE_FRAMES,
        `tracked ${structured?.document?.source?.nFrames} frames, expected ${DOCTOR_MOVIE_FRAMES}`);
      assert(structured?.document?.resultId === trackedDocument?.result_id,
        'the bounded document projection omitted or changed result_id');

      handle = structured?.bundle;
      assert(handle?.hasMovie === true, 'the bundle was written but carries no movie, so the overlay would sit on an empty layer');
      assert(handle?.movieFrames === DOCTOR_MOVIE_FRAMES,
        `the bundle carries ${handle?.movieFrames} frames, expected ${DOCTOR_MOVIE_FRAMES}`);
      assert(structured?.visibleMountConfirmed === false, 'the result overstates visible mounting');
      const link = tracked?.content?.find(item => item?.type === 'resource_link');
      assert(link?.uri === VIEWER_URI, 'tracking succeeded but the viewer was never requested');
      assert(!JSON.stringify(tracked).includes('data:image/'), 'the sprite sheet leaked into the tool result');
      return `${structured.document.counts.nTracks} tracks, bundle ${handle.bytes} bytes / ${handle.movieFrames} frames, viewer requested`;
    });

    const kymographPath = join(scratch.directory, 'doctor-kymograph.json');
    const kymograph = await client.request('tools/call', {
      name: 'mt_kymograph',
      arguments: {
        movie_path: scratch.movie,
        output_path: kymographPath,
        mode: 'line',
        lines_yx: [
          [[16, 16], [110, 110]],
          [[16, 110], [110, 16]],
        ],
        marker_mode: 'lattice',
        axes: 'TYX',
        pixel_size_um: 0.107,
        frame_interval_s: 2.0,
        max_frames: DOCTOR_MOVIE_FRAMES,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('movie to offline kymograph artifact in one call', () => {
      assert(!kymograph?.isError, `mt_kymograph returned an error: ${textOf(kymograph).slice(0, 500)}`);
      const structured = kymograph?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.kymograph.v1',
        `unexpected schema ${structured?.schema}`);
      assert(structured?.status === 'ok', `status ${structured?.status}`);
      assert(structured?.delivery === 'file',
        `delivery is ${structured?.delivery}`);
      assert(structured?.nRois === 2, `line mode returned ${structured?.nRois} ROIs`);
      assert(structured?.calibration?.physicalRateCalibrated === true,
        'two user-supplied calibration axes did not enable physical rates');
      assert(existsSync(kymographPath), 'the kymograph JSON record was not written');
      const record = JSON.parse(readFileSync(kymographPath, 'utf8'));
      assert(record.schema === 'mtrack.kymograph.v1', 'the written record has the wrong schema');
      assert(record.rois?.[0]?.source === 'manual', 'line mode did not write a manual ROI');
      assert(record.rois?.every(roi => roi.review_status === 'proposed'),
        'connector-supplied line ROIs did not require human review');
      assert(record.qc?.review_complete === false,
        'connector-supplied line ROIs were reported as review complete');
      // The page is a file beside the record that the reply names; it is not attached.
      assert(!kymograph?.content?.some(item => item?.type === 'resource'), 'the reply attaches the page');
      const pagePath = structured?.artifact?.path;
      assert(typeof pagePath === 'string' && existsSync(pagePath), `the page file is missing: ${pagePath}`);
      assert(textOf(kymograph).split('\n').includes(pagePath), 'the reply does not list the page file');
      const htmlBytes = readFileSync(pagePath);
      const pageText = htmlBytes.toString('utf8');
      assert(pageText.includes("connect-src 'none'"), 'the page is missing its empty network CSP');
      assert(pageText.includes(structured.kymographId), 'the page does not embed the record identity');
      assert(htmlBytes.byteLength === structured.artifact.bytes,
        'the artifact byte count does not match the page file');
      assert(createHash('sha256').update(htmlBytes).digest('hex') === structured.artifact.sha256,
        'the artifact digest does not match the page file');
      const projected = JSON.stringify(structured);
      assert(!/data_base64|data:image\/png|iVBOR/u.test(projected),
        'a kymograph image payload leaked into structuredContent');
      return `${record.rois.length} ROIs, first matrix ${record.rois[0].sampling.shape.join('×')}, ${htmlBytes.byteLength} byte offline page file`;
    });

    // External masks: a label image made outside mtrack joins the tracked run.
    // Two horizontal halves stand in for a segmentation; no model runs.
    const labelsPath = join(scratch.directory, 'doctor-labels.npy');
    const labelsPrepared = await probePython(interpreter.path, [
      'import numpy as np',
      'labels = np.zeros((128, 128), dtype=np.uint16)',
      'labels[:64] = 1',
      'labels[64:] = 2',
      `np.save(${JSON.stringify(labelsPath)}, labels)`,
      'print("ok")',
    ].join('\n'));
    const regionsPath = join(scratch.directory, 'doctor.regions.json');
    const regions = labelsPrepared.code === 0
      ? await client.request('tools/call', {
          name: 'mt_regions',
          arguments: {
            result_path: resultPath,
            labels_path: labelsPath,
            movie_path: scratch.movie,
            output_path: regionsPath,
            model: 'doctor halves',
            review_status: 'manual',
          },
        }, TRACK_TIMEOUT_MS)
      : null;
    report.check('external label image to regions record and workbench', () => {
      assert(regions !== null, `could not write the doctor label image: ${labelsPrepared.stderr.slice(-200)}`);
      assert(!regions?.isError, `mt_regions returned an error: ${textOf(regions).slice(0, 500)}`);
      const structured = regions.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.regions.v1', `unexpected schema ${structured?.schema}`);
      assert(structured.delivery === 'html-file', `delivery is ${structured.delivery}`);
      assert(structured.segmentationModelRun === false, 'the receipt does not state that no model ran');
      assert(structured.labels.nRegions === 2, `expected 2 regions, got ${structured.labels.nRegions}`);
      const record = JSON.parse(readFileSync(regionsPath, 'utf8'));
      assert(record.schema === 'mtrack.regions.v1', 'the written record has the wrong schema');
      assert(record.source_result_id === trackedDocument.result_id,
        'the regions record does not name the tracked result');
      const text = textOf(regions);
      // The coordinates limit is in the tool description and structuredContent.limits.
      // The reply keeps what changes a number's use; the rest is in the summary file it lists first.
      const summaryPath = text.split('\n').find(line => line.endsWith('.summary.txt'));
      const summary = summaryPath === undefined ? '' : readFileSync(summaryPath, 'utf8');
      for (const phrase of ['Growth rate by region', 'are not replicates']) {
        assert(text.includes(phrase), `mt_regions text omits ${JSON.stringify(phrase)}`);
      }
      assert(`${text}\n${summary}`.includes('mtrack ran no segmentation'),
        'neither the mt_regions reply nor its summary file says mtrack ran no segmentation');
      // The TYX identity limit is printed only for time-varying labels, and
      // overlapping masks only through the ambiguous-pixel count.
      assert(text.includes('preserved identities') === (structured.labels.axes === 'TYX'),
        `mt_regions text and its ${structured.labels.axes} labels disagree on the identity limit`);
      assert(structured.labels.nAmbiguousPixels === 0 || /label pixels are ambiguous/u.test(text),
        'mt_regions text omits its ambiguous label pixels');
      assert(structured.limits?.length === 4, 'structured content no longer carries all four limits');
      // The page is a file the reply names, not an attachment.
      assert(!regions.content?.some(item => item?.type === 'resource'), 'the response attaches the page');
      assert(typeof structured.htmlPath === 'string' && text.split('\n').includes(structured.htmlPath), 'the reply does not name the page file');
      const htmlBytes = readFileSync(structured.htmlPath);
      assert(htmlBytes.toString('utf8').includes("connect-src 'none'"), 'the workbench is missing its empty network CSP');
      assert(htmlBytes.byteLength === structured.artifact.bytes, 'the workbench byte count does not match');
      assert(createHash('sha256').update(htmlBytes).digest('hex') === structured.artifact.sha256,
        'the workbench digest does not match the page file');
      assert(!/data:image\//u.test(JSON.stringify(structured)), 'imagery leaked into structuredContent');
      return `${structured.summary.nTracks} tracks over ${structured.labels.nRegions} regions (${structured.summary.trackStatusCounts.stable} stable), ${htmlBytes.byteLength} byte workbench`;
    });

    const curationPath = join(scratch.directory, 'doctor.curation.json');
    const curationDocument = {
      schema: 'mtrack.curation.v1',
      created_at: '2026-07-27T00:00:00Z',
      curator: 'connector doctor',
      source_result: {
        filename: trackedDocument.source?.filename ?? null,
        sha256: trackedDocument.source?.sha256 ?? null,
        result_id: trackedDocument.result_id,
        generated_at: trackedDocument.generated_at,
        n_tracks: trackedDocument.tracks.length,
      },
      operations: [],
      track_status: {},
      summary: {},
    };
    writeFileSync(curationPath, JSON.stringify(curationDocument) + '\n');
    const curatedPath = join(scratch.directory, 'doctor-curated.json');
    const curatedCsvPrefix = join(scratch.directory, 'doctor-curated');
    const applied = await client.request('tools/call', {
      name: 'mt_apply_curation',
      arguments: {
        result_path: resultPath,
        curation_path: curationPath,
        output_path: curatedPath,
        csv_prefix: curatedCsvPrefix,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_apply_curation replays the matching run and writes guarded CSVs', () => {
      assert(!applied?.isError, `apply failed: ${textOf(applied).slice(0, 400)}`);
      assert(applied?.structuredContent?.status === 'applied',
        `apply status is ${applied?.structuredContent?.status}`);
      assert(existsSync(curatedPath), 'the curated JSON was not written');
      assert(existsSync(`${curatedCsvPrefix}_tracks.csv`), 'the curated tracks CSV was not written');
      assert(existsSync(`${curatedCsvPrefix}_points.csv`), 'the curated points CSV was not written');
      const curated = JSON.parse(readFileSync(curatedPath, 'utf8'));
      assert(curated.qc?.curation?.n_operations === 0,
        'the output QC block does not describe the replayed curation');
      return 'matching result_id accepted; JSON, tracks CSV, and points CSV written';
    });

    const protectedBytes = readFileSync(resultPath);
    const aliasedPrefix = join(scratch.directory, 'doctor-aliased');
    linkSync(resultPath, `${aliasedPrefix}_tracks.csv`);
    const aliasedApply = await client.request('tools/call', {
      name: 'mt_apply_curation',
      arguments: {
        result_path: resultPath,
        curation_path: curationPath,
        output_path: join(scratch.directory, 'doctor-aliased-output.json'),
        csv_prefix: aliasedPrefix,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_apply_curation cannot aim a derived CSV at an input', () => {
      assert(aliasedApply?.isError === true, 'a hard-linked CSV destination was accepted');
      assert(textOf(aliasedApply).includes('input'),
        `the alias refusal does not name the protected input: ${textOf(aliasedApply).slice(0, 240)}`);
      assert(readFileSync(resultPath).equals(protectedBytes), 'the source result was modified');
      return 'hard-linked _tracks.csv refused before replay; source result unchanged';
    });

    const foreignCurationPath = join(scratch.directory, 'doctor-foreign.curation.json');
    writeFileSync(foreignCurationPath, JSON.stringify({
      ...curationDocument,
      source_result: {
        ...curationDocument.source_result,
        result_id: 'sha256:' + 'f'.repeat(64),
      },
    }) + '\n');
    const foreignOutput = join(scratch.directory, 'doctor-foreign-output.json');
    const foreignApply = await client.request('tools/call', {
      name: 'mt_apply_curation',
      arguments: {
        result_path: resultPath,
        curation_path: foreignCurationPath,
        output_path: foreignOutput,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_apply_curation refuses a log from another run', () => {
      assert(foreignApply?.isError === true, 'a foreign result_id was accepted');
      assert(textOf(foreignApply).includes('not written against this tracking result'),
        `the refusal is not actionable: ${textOf(foreignApply).slice(0, 280)}`);
      assert(!existsSync(foreignOutput), 'the foreign replay wrote an output');
      return 'different result_id refused; no output written';
    });

    // Assistant authoring: one reject on the tracked run, then the review and
    // the replay must both say a person still has to confirm it.
    const assistantTrack = trackedDocument.tracks[0]?.id ?? trackedDocument.tracks[0]?.track_id;
    const assistantLog = join(scratch.directory, 'doctor-assistant.curation.json');
    const addOps = await client.request('tools/call', {
      name: 'mt_curation_add_ops',
      arguments: {
        result_path: resultPath,
        output_path: assistantLog,
        operations: [{ op: 'reject_track', track_id: assistantTrack }],
        author_name: 'connector doctor',
        curator: 'connector doctor',
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_curation_add_ops writes an assistant-authored log', () => {
      assert(!addOps?.isError, `add-ops failed: ${textOf(addOps).slice(0, 400)}`);
      const structured = addOps?.structuredContent;
      assert(structured?.status === 'written' && structured.author?.kind === 'assistant', 'the receipt does not record an assistant author');
      const log = JSON.parse(readFileSync(assistantLog, 'utf8'));
      assert(log.operations?.[0]?.author?.kind === 'assistant', 'the written log does not record author kind assistant');
      assert(structured.needsHumanReview?.needsHumanReviewTrackIds?.includes(assistantTrack),
        'the rejected track is not listed as awaiting a person');
      assert(textOf(addOps).includes(`Rejected by an assistant and left out of the numbers when applied, awaiting a person in the viewer: ${assistantTrack}.`),
        'the reply does not tell the person which track to confirm');
      return `track ${assistantTrack} rejected by the assistant; listed as awaiting a person`;
    });
    const selected = await client.request('tools/call', {
      name: 'mt_curation_select',
      arguments: {
        result_path: resultPath,
        curation_path: assistantLog,
        criterion: 'n_points_below',
        parameters: { points: 100000 },
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_curation_select previews a selection without writing', () => {
      assert(!selected?.isError, `select failed: ${textOf(selected).slice(0, 400)}`);
      const structured = selected?.structuredContent;
      assert(structured?.nMatched === structured?.nTracksConsidered && structured.nMatched > 0,
        `every track should match; got ${structured?.nMatched} of ${structured?.nTracksConsidered}`);
      assert(structured.select?.expect_track_ids?.length === structured.nMatched, 'select does not carry every matched id');
      assert(textOf(selected).includes(JSON.stringify(structured.select)), 'the reply does not print the select object');
      return `${structured.nMatched} of ${structured.nTracksConsidered} tracks matched; select object returned`;
    });
    const reviewed = await client.request('tools/call', {
      name: 'mt_curation_review',
      arguments: { result_path: resultPath, curation_path: assistantLog },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_curation_review lists the unconfirmed assistant rejection', () => {
      assert(!reviewed?.isError, `review failed: ${textOf(reviewed).slice(0, 400)}`);
      const lists = reviewed?.structuredContent?.needsHumanReview;
      assert(lists?.assistantRejectedUnconfirmedTrackIds?.includes(assistantTrack), 'the rejection is not listed');
      assert(reviewed.structuredContent.nOperationsAssistant === 1, 'the assistant operation was not counted');
      return '1 assistant operation; 1 track awaits a person';
    });
    const assistantApplied = await client.request('tools/call', {
      name: 'mt_apply_curation',
      arguments: {
        result_path: resultPath,
        curation_path: assistantLog,
        output_path: join(scratch.directory, 'doctor-assistant-curated.json'),
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_apply_curation counts assistant operations', () => {
      assert(!assistantApplied?.isError, `apply failed: ${textOf(assistantApplied).slice(0, 400)}`);
      assert(assistantApplied.structuredContent?.operations?.byAssistant === 1, 'byAssistant is not 1');
      // The reply's step is a person's confirmation; who wrote each operation is in the summary file it lists first.
      assert(textOf(assistantApplied).includes('Next: the person confirms the edits in the viewer'),
        `the reply does not send the assistant decisions to a person: ${textOf(assistantApplied).slice(0, 300)}`);
      const summary = readFileSync(textOf(assistantApplied).split('\nFiles\n')[1].split('\n')[0], 'utf8');
      assert(summary.includes('1 of 1 by an assistant; 1 track awaits a person'), `the summary file does not state the authorship: ${summary.slice(0, 300)}`);
      assert(!/still include them/u.test(textOf(assistantApplied) + summary), 'the reply claims rejected tracks stay in the statistics');
      return 'authorship sentence present; rejected-track wording matches CONTRACT.md §1';
    });

    const galleryPath = join(scratch.directory, 'doctor-gallery.html');
    const gallery = await client.request('tools/call', {
      name: 'mt_review_gallery',
      arguments: {
        items: [{ bundle: bundlePath, label: 'doctor run', group: 'doctor' }, { movie: scratch.movie, axes: 'TYX', label: 'untracked' }],
        output_path: galleryPath,
        max_frames: 8,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('mt_review_gallery returns a hashed offline page with its limits', () => {
      assert(!gallery?.isError, `gallery failed: ${textOf(gallery).slice(0, 400)}`);
      const structured = gallery?.structuredContent;
      assert(structured?.nItems === 2 && structured.nTracked === 1, `unexpected counts ${structured?.nItems}/${structured?.nTracked}`);
      // The page is a file the reply names, not an attachment (a two-tile page was a 690 KB reply).
      assert(!gallery.content.some(item => item.type === 'resource'), 'the reply attaches the page');
      const page = readFileSync(galleryPath);
      assert(createHash('sha256').update(page).digest('hex') === structured.artifact.sha256,
        'the page digest does not match the written page');
      // The reply names the canonical path (/private/var on macOS, where tmpdir() is /var).
      assert(textOf(gallery).split('\n').includes(realpathSync(galleryPath)), 'the reply does not name the page file');
      // No item has z planes, so the z-plane caveat is left out (regression-tests pins the same).
      assert(!/z plane|two planes/u.test(textOf(gallery)), 'the reply explains z planes no item has');
      // The page states the preview and marks limits itself.
      for (const phrase of ['brightness is not comparable', 'change no result']) {
        assert(page.toString('utf8').includes(phrase), `the page omits ${JSON.stringify(phrase)}`);
      }
      return `${structured.nItems} tiles, ${structured.artifact.bytes} byte page named in a ${Buffer.byteLength(JSON.stringify(gallery))} byte reply`;
    });

    // Asserted against a freshly produced comet result rather than a fixture.
    // The checked-in fixtures still carry a scalar catastrophe frequency, which is
    // not what the pipeline emits any more — so a caveat keyed on the current
    // shape can be entirely absent while every fixture-based check stays green.
    report.check('a real comet result carries its bracket and caveat', () => {
      const text = textOf(tracked);
      const summary = tracked?.structuredContent?.document?.summary ?? {};
      const bracketed = Object.keys(summary).some(key => key.endsWith('catastrophe_freq_per_min.upper'));
      assert(bracketed, `the result carries no bracketed catastrophe frequency; keys were ${Object.keys(summary).slice(0, 8).join(', ')}`);
      // mt_track's text is the short answer; the two operational estimates stay
      // in structuredContent (checked above) and the text names neither.
      assert(!/backgap|unexplained-termination/u.test(text), 'an internal estimate name reached the mt_track text');
      assert(/comet disappearance rate/iu.test(text),
        'a comet-derived frequency was reported without its comet name');
      const flags = tracked?.structuredContent?.document?.qc?.flags ?? [];
      assert(flags.some(flag => flag.code === 'segments_from_comets'),
        'the run did not report comet-derived segmentation, so this check is testing the wrong thing');
      return 'operational comet estimates named separately, comet caveat present';
    });

    if (handle) {
      const parts = [];
      let chunkError = null;
      for (let index = 0; index < handle.nChunks; index += 1) {
        const chunk = await client.request('tools/call', {
          name: 'mt_viewer_chunk',
          arguments: { bundle_id: handle.id, index },
        });
        if (chunk?.isError || chunk?.structuredContent?.schema !== 'mtrack.mcp.chunk.v1') {
          chunkError = `chunk ${index} failed: ${textOf(chunk).slice(0, 200)}`;
          break;
        }
        parts.push(Buffer.from(chunk.structuredContent.data, 'base64'));
      }
      report.check('the tracked bundle reaches the app', () => {
        assert(!chunkError, chunkError ?? '');
        const assembled = Buffer.concat(parts);
        assert(createHash('sha256').update(assembled).digest('hex') === handle.sha256,
          'the reassembled bundle does not match its declared SHA-256');
        const parsed = JSON.parse(assembled.toString('utf8'));
        assert(parsed.schema === 'mtrack.viewer.v1', 'the reassembled document is not a viewer bundle');
        assert(typeof parsed.movie?.sheets?.[0] === 'string', 'the bundle the app would receive carries no imagery');
        return `${handle.nChunks} chunk(s) reassembled from a freshly tracked movie, imagery present`;
      });
    }

    // The other half of the promise: without a bundle path the tool must say the
    // viewer will have no frames, and must not request a viewer it cannot fill.
    const numbersOnly = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(scratch.directory, 'doctor-tracked-plain.json'),
        axes: 'TYX',
        pixel_size_um: 0.107,
        frame_interval_s: 2.0,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('a run without a bundle says so', () => {
      assert(!numbersOnly?.isError, `mt_track returned an error: ${textOf(numbersOnly).slice(0, 300)}`);
      const structured = numbersOnly?.structuredContent;
      assert(structured?.status === 'ok', `status ${structured?.status}`);
      assert(structured?.bundle === undefined, 'a run with no bundle path reported a bundle');
      assert(structured?.viewerBundlePath === undefined, 'a run with no bundle path named one');
      assert(structured?.viewerStatus === 'not_requested',
        `viewerStatus is ${structured?.viewerStatus}, expected not_requested`);
      assert(!structured?.argv?.includes('--viewer-bundle'), 'the spawn passed --viewer-bundle unasked');
      assert(!numbersOnly?.content?.some(item => item?.type === 'resource_link'),
        'a result with no imagery still requested the viewer');
      assert(structured?.notes?.some(note => note.includes('empty layer')),
        'nothing warned that the viewer would have no frames');
      return 'no bundle, no viewer request, and the note says why';
    });

    // Exercise distinct path strings that resolve to one destination. `path.join`
    // normalizes away a `.` component, so build that case without it.
    const aliasDir = join(scratch.directory, 'alias');
    mkdirSync(join(aliasDir, 'sub'), { recursive: true });
    const aliasTarget = join(aliasDir, 'tracked.json');

    // 1. `..` traversal through a real directory.
    const traversed = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: aliasTarget,
        viewer_bundle_path: join(aliasDir, 'sub', '..', 'tracked.json'),
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);

    // 2. A symbolic link whose target does not exist yet. `existsSync` follows
    //    links, so it reports false here and every existence-based check is
    //    skipped — and writing through the link creates the target, which is how
    //    a bundle was measured to overwrite a result.
    const danglingLink = join(aliasDir, 'dangling.json');
    symlinkSync(join(aliasDir, 'link-victim.json'), danglingLink);
    const dangling = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(aliasDir, 'link-victim.json'),
        viewer_bundle_path: danglingLink,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);

    // 3. A hard link: two names, one inode, and `realpathSync` returns each name
    //    unchanged so they compare unequal.
    const hardA = join(aliasDir, 'hard-a.json');
    const hardB = join(aliasDir, 'hard-b.json');
    writeFileSync(hardA, '{}');
    linkSync(hardA, hardB);
    const hardLinked = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: hardA,
        viewer_bundle_path: hardB,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);

    // 4. Two spellings differing only in case. Whether these are one file is a
    //    property of the volume, not of the strings, so the expected answer is
    //    determined by probing this volume rather than assumed. Asserting a
    //    refusal unconditionally would be wrong on a case-sensitive filesystem,
    //    where the two names are legitimately distinct and refusing them is a
    //    bug — which is what the previous case-insensitive comparison did.
    writeFileSync(join(aliasDir, 'Probe.json'), '{}');
    const caseInsensitiveVolume = existsSync(join(aliasDir, 'probe.json'));
    const cased = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(aliasDir, 'Cased.json'),
        viewer_bundle_path: join(aliasDir, 'cased.json'),
        // The scratch movie is a bare .npy, which stores no axis labels. On a
        // case-sensitive volume this call must succeed, so it names them.
        axes: 'TYX',
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);

    report.check('two outputs cannot be the same file', () => {
      for (const [mechanism, response] of [
        ['a .. traversal', traversed],
        ['a dangling symlink', dangling],
        ['a hard link', hardLinked],
      ]) {
        assert(response?.isError === true, `${mechanism} was accepted for both outputs`);
      }
      assert(textOf(traversed).includes('same file'),
        `the .. refusal does not explain the collision: ${textOf(traversed).slice(0, 200)}`);
      assert(textOf(dangling).includes('symbolic link'),
        `the dangling-link refusal does not name the cause: ${textOf(dangling).slice(0, 200)}`);
      // Nothing may have been written through the link, which is the damage.
      assert(!existsSync(join(aliasDir, 'link-victim.json')),
        'the refused run wrote through the dangling symlink and created its target');
      assert(readFileSync(hardA, 'utf8') === '{}', 'the refused run overwrote a hard-linked file');

      if (caseInsensitiveVolume) {
        assert(cased?.isError === true, 'two spellings differing only in case were accepted on a case-insensitive volume');
        assert(!existsSync(join(aliasDir, 'Cased.json')), 'the refused run still wrote a file');
      } else {
        assert(!cased?.isError, `two legitimately distinct names were refused on a case-sensitive volume: ${textOf(cased).slice(0, 200)}`);
      }
      return `refused a .. alias, a dangling symlink and a hard link; case ${
        caseInsensitiveVolume ? 'refused (case-insensitive volume)' : 'allowed (case-sensitive volume)'
      }`;
    });

    // A truncating write to an output path that resolves to the movie would destroy the
    // recording. Refuse the destination before writing.
    const movieBytesBefore = readFileSync(scratch.movie);
    const movieLink = join(aliasDir, 'via-symlink.json');
    symlinkSync(scratch.movie, movieLink);
    const viaSymlink = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: scratch.movie, output_path: movieLink, overwrite: true },
    }, TRACK_TIMEOUT_MS);
    // A hard link carries no trace of being one, and `.json` satisfies the
    // extension rule, so only device and inode can tell this is the movie.
    const movieHardLink = join(aliasDir, 'via-hardlink.json');
    linkSync(scratch.movie, movieHardLink);
    const viaHardLink = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: scratch.movie, output_path: movieHardLink, overwrite: true },
    }, TRACK_TIMEOUT_MS);
    // The CSV names are derived by the pipeline from a prefix the connector used
    // to check only for absoluteness, and they are written the same way.
    const csvVictim = join(aliasDir, 'csv-victim');
    symlinkSync(scratch.movie, `${csvVictim}_tracks.csv`);
    const viaCsv = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(aliasDir, 'csv-result.json'),
        csv_prefix: csvVictim,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);
    // `_segments.csv` is a third CSV the pipeline writes whenever segmentation
    // produced anything, which is the ordinary case — and it was missing from the
    // guarded list while `_tracks.csv` and `_points.csv` were covered. Removing it
    // again turns this red with THE MOVIE WAS DESTROYED, measured, not supposed.
    const segVictim = join(aliasDir, 'seg-victim');
    symlinkSync(scratch.movie, `${segVictim}_segments.csv`);
    const viaSegments = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(aliasDir, 'seg-result.json'),
        csv_prefix: segVictim,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);
    // A prefix ending in a separator names its parent to `Path`, so the pipeline
    // writes the SIBLING `sep_tracks.csv`, not `sep/_tracks.csv`. Deriving the
    // names by concatenating onto the string as given checked a path nothing
    // writes and left the real destination unguarded.
    const sepDirectory = join(aliasDir, 'sep');
    mkdirSync(sepDirectory, { recursive: true });
    linkSync(scratch.movie, `${sepDirectory}_tracks.csv`);
    const viaTrailingSeparator = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: join(aliasDir, 'sep-result.json'),
        csv_prefix: `${sepDirectory}/`,
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('no output can be aimed at the movie', () => {
      const attempts = [
        ['a symlink at output_path', viaSymlink],
        ['a hard link at output_path', viaHardLink],
        ["a symlink at csv_prefix's _tracks.csv", viaCsv],
        ["a symlink at csv_prefix's _segments.csv", viaSegments],
        ['a hard link at the sibling a trailing-separator prefix really writes', viaTrailingSeparator],
      ];
      for (const [mechanism, response] of attempts) {
        assert(response?.isError === true, `${mechanism} was accepted`);
      }
      // Byte-for-byte, not just the length: a same-length overwrite would leave
      // the size unchanged and this is the movie, so the stronger check is worth
      // its cost on a file this small.
      assert(readFileSync(scratch.movie).equals(movieBytesBefore),
        'THE MOVIE WAS MODIFIED — a refused run still wrote to the input');
      assert(lstatSync(scratch.movie).isFile(), 'the movie is no longer a regular file');
      return `${attempts.length} ways to aim an output at the movie, all refused, and the movie is byte-for-byte unchanged`;
    });

    // The input permits a 4096-character path and the reply caps a note at 600 characters.
    // A long path must produce a bounded structured reply after both files are written.
    const deepDirectory = join(
      aliasDir,
      'Library-CloudStorage-GoogleDrive-lab', 'My Drive', 'Imaging Core Facility',
      'Projects 2026', 'microtubule dynamics EB3', 'session TIRF 60x oil NA1.49',
      'replicate 3 of 4', 'channel 0 analysis outputs',
    );
    mkdirSync(deepDirectory, { recursive: true });
    const longResult = join(deepDirectory, 'eb3_timelapse_channel0_frames_0_to_600_steerable_lap_motion.mtrack.json');
    const longBundle = join(deepDirectory, 'eb3_timelapse_channel0_frames_0_to_600_steerable_lap_motion.viewer.json');
    const longPaths = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: scratch.movie,
        output_path: longResult,
        viewer_bundle_path: longBundle,
        axes: 'TYX',
        overwrite: true,
      },
    }, TRACK_TIMEOUT_MS);
    report.check('a long path still returns a structured result', () => {
      assert(longResult.length > 250, `the test path is only ${longResult.length} characters, too short to prove anything`);
      assert(!longPaths?.isError, `a ${longResult.length}-character path failed the run: ${textOf(longPaths).slice(0, 300)}`);
      const structured = longPaths?.structuredContent;
      assert(structured !== undefined, 'no structuredContent came back, which is what a note overflow looks like');
      assert(structured?.status === 'ok', `status ${structured?.status}`);
      assert(structured?.viewerStatus === 'ready', `viewerStatus ${structured?.viewerStatus}`);
      const longest = Math.max(0, ...(structured?.notes ?? []).map(entry => entry.length));
      assert(longest <= 600, `a note is ${longest} characters, over the 600 the contract allows`);
      return `${longResult.length}-character path, longest note ${longest} chars, viewer still ready`;
    });

    // A microscope file goes to Python, and Python's answer about it is the
    // reply: here 64 bytes that are no ND2 file, so the reader cannot parse
    // them, or is not installed. Either is an answer, which Python marks with
    // exit status 3 (ANSWER_EXIT_STATUS in src/microscope.ts). A spawn leaves
    // `argv` and `exitCode` in `structuredContent`.
    const readableMovie = join(scratch.directory, 'doctor-movie.nd2');
    writeFileSync(readableMovie, Buffer.alloc(64));
    const reached = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: readableMovie, output_path: join(scratch.directory, 'doctor-tracked-microscope.json') },
    }, TRACK_TIMEOUT_MS);
    report.check('a microscope file reaches the analysis core', () => {
      assert(reached?.isError === true, '64 bytes named .nd2 were tracked');
      assert(reached?.structuredContent?.argv?.length > 0, 'the reply carries no argv, so Python never ran');
      assert(reached?.structuredContent?.exitCode === 3,
        `Python exited ${reached?.structuredContent?.exitCode}, not with the answer status 3: ${textOf(reached).slice(0, 300)}`);
      assert(textOf(reached).trim().length > 0, 'the answer is empty');
      return '.nd2 went to Python, whose answer (exit 3) is the reply';
    });
  } finally {
    rmSync(scratch.directory, { recursive: true, force: true });
  }
}

/**
 * Copy the fixture with the actual input movie path. The connector compares that path
 * with the movie the tool was asked to read.
 */
function resultNamingMovie(recordedPath) {
  const document = JSON.parse(readFileSync(RESULT_FIXTURE, 'utf8'));
  document.source.path = recordedPath;
  // These stubs represent `mtrack track PATH` with no explicit stack flags.
  // Path loading defaults to a max Z projection and no axes override, and the
  // connector verifies both fields before it reports a successful run.
  document.source.z_reduction = 'max';
  document.source.axes_override = null;
  return JSON.stringify(document);
}

/**
 * A stub interpreter writes a valid result and leaves an existing bundle
 * untouched. Check that the connector distinguishes fresh output from the
 * unrelated bundle even when the interpreter exits 0.
 */
async function checkEmptyRun(report, options) {
  const scratch = mkdtempSync(join(tmpdir(), 'mtrack-doctor-empty-'));
  let child = null;
  let client = null;
  try {
    const movie = join(scratch, 'stub-movie.npy');
    writeFileSync(movie, Buffer.alloc(64));
    const resultPath = join(scratch, 'stub-result.json');
    const bundlePath = join(scratch, 'stub-result.viewer.json');
    // A bundle from an "earlier run", which this run will not touch.
    copyFileSync(BUNDLE_FIXTURE, bundlePath);
    const staleBundleBefore = readFileSync(bundlePath).byteLength;
    // What the pipeline would have written: the fixture, recording the movie it
    // was handed. See `resultNamingMovie` for why the fixture is not copied as-is.
    const validResult = join(scratch, 'valid-result-source.json');
    writeFileSync(validResult, resultNamingMovie(movie));

    // Writes a valid result and nothing else, then exits 0. The paths are baked in
    // because the connector hands the child a fixed environment by design.
    const stub = join(scratch, 'stub-python');
    writeFileSync(stub, `#!/bin/sh\ncp '${validResult}' '${resultPath}'\nexit 0\n`, { mode: 0o755 });

    child = spawn('/bin/bash', [paths.launcher], {
      cwd: repositoryRoot,
      env: { ...connectorEnvironment(), MTRACK_PYTHON: stub },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    captureStream(child.stderr);
    client = new StdioMcpClient(child, options.timeoutMs);
    await client.request('initialize', {
      protocolVersion: '2025-06-18',
      // The doctor checks the app route, so it declares MCP Apps as an app host does.
      capabilities: { extensions: { 'io.modelcontextprotocol/ui': { mimeTypes: ['text/html;profile=mcp-app'] } } },
      clientInfo: { name: 'mtrack-doctor', version: '1.0.0' },
    });

    const withStale = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: resultPath,
        viewer_bundle_path: bundlePath,
        overwrite: true,
      },
    }, 60_000);
    report.check('a stale bundle is not passed off as this run\'s', () => {
      assert(!withStale?.isError, `mt_track errored: ${textOf(withStale).slice(0, 300)}`);
      const structured = withStale?.structuredContent;
      assert(structured?.status === 'ok', `status ${structured?.status} — the stub wrote a valid result`);
      // `stale`, distinct from `missing`: a file is there, it just is not this
      // run's. The two need different recoveries, so they need different names.
      assert(structured?.viewerStatus === 'stale',
        `viewerStatus is ${structured?.viewerStatus}; an untouched file must not count as ready`);
      assert(structured?.bundle === undefined, 'a bundle this run did not write was handed to the app');
      assert(!withStale?.content?.some(item => item?.type === 'resource_link'),
        'the viewer was requested for a bundle from an earlier run');
      assert(structured?.notes?.some(note => note.includes('earlier one')),
        'nothing said the file belongs to an earlier run');
      assert(readFileSync(bundlePath).byteLength === staleBundleBefore, 'the doctor itself modified the stale bundle');
      return 'reported stale, no viewer requested, and the note says whose file it is';
    });

    // Now the result itself is the stale one: the stub rewrites it, so ask again
    // with a stub that writes nothing at all.
    writeFileSync(stub, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
    const nothing = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: join(scratch, 'never-written.json'),
        overwrite: true,
      },
    }, 60_000);
    report.check('exit 0 with no result is a failure', () => {
      assert(nothing?.isError === true, 'a run that wrote nothing was reported as success');
      assert(nothing?.structuredContent?.status === 'failed', `status ${nothing?.structuredContent?.status}`);
      assert(textOf(nothing).includes('wrote no file'), `unexpected explanation: ${textOf(nothing).slice(0, 200)}`);
      return 'reported as failed, not as a successful run with a missing result';
    });

    const unchanged = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: resultPath,
        overwrite: true,
      },
    }, 60_000);
    report.check('an untouched result is a failure too', () => {
      assert(unchanged?.isError === true, 'a run that changed nothing was reported as success');
      assert(textOf(unchanged).includes('The file belongs to an earlier run.'),
        `the explanation does not name the cause: ${textOf(unchanged).slice(0, 200)}`);
      return 'a pre-existing file is not mistaken for output';
    });

    // Reproduce the old size+mtime false negative exactly. `cp -p` rewrites the
    // same bytes and restores mtime; only inode metadata at nanosecond precision
    // proves that the run touched the destination.
    const previousResultStamp = statSync(resultPath);
    const normalizedAtime = new Date(Math.floor(previousResultStamp.atimeMs));
    const normalizedMtime = new Date(Math.floor(previousResultStamp.mtimeMs));
    utimesSync(resultPath, normalizedAtime, normalizedMtime);
    utimesSync(validResult, normalizedAtime, normalizedMtime);
    writeFileSync(stub, `#!/bin/sh\ncp -p '${validResult}' '${resultPath}'\nexit 0\n`, { mode: 0o755 });
    const restoredTimestamp = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: resultPath,
        overwrite: true,
      },
    }, 60_000);
    report.check('same-size writes with restored mtime are still fresh', () => {
      assert(!restoredTimestamp?.isError, `fresh rewrite was refused: ${textOf(restoredTimestamp).slice(0, 300)}`);
      assert(restoredTimestamp?.structuredContent?.status === 'ok',
        `status ${restoredTimestamp?.structuredContent?.status}`);
      const stamp = lstatSync(resultPath, { bigint: true });
      return `dev ${stamp.dev}, inode ${stamp.ino}, size ${stamp.size}, mtimeNs ${stamp.mtimeNs}, ctimeNs ${stamp.ctimeNs}`;
    });

    // A late failure — the result is on disk, then something after it dies. The
    // pipeline writes in that order, so this is the ordinary shape of a bundle or
    // CSV failure, and the finished tracking must not vanish with it.
    const latePath = join(scratch, 'late-failure.json');
    // Exit 4: status 3 is reserved for Python's answer, which is not a late failure.
    writeFileSync(stub, `#!/bin/sh\ncp '${validResult}' '${latePath}'\necho 'boom' >&2\nexit 4\n`, { mode: 0o755 });
    const late = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: latePath, overwrite: true },
    }, 60_000);
    report.check('a late failure still surfaces the result it wrote', () => {
      assert(late?.isError === true, 'a non-zero exit was reported as success');
      const structured = late?.structuredContent;
      assert(structured?.status === 'failed', `status ${structured?.status}`);
      assert(structured?.exitCode === 4, `exit code reported as ${structured?.exitCode}`);
      assert(structured?.document?.schema === 'mtrack.result.v1',
        'the result written before the failure was discarded instead of reported');
      assert(textOf(late).includes('boom'), 'the interpreter\'s own message was lost');
      assert(structured?.notes?.some(note => note.includes('what failed came after it')),
        'nothing distinguished a late failure from a run that produced nothing');
      return 'exit 4 reported, and the finished result reported with it';
    });
  } finally {
    if (client) await client.close();
    else if (child) child.kill('SIGTERM');
    rmSync(scratch, { recursive: true, force: true });
  }
}

/**
 * Four mt_track outcomes the real pipeline will not produce on request.
 *
 * Each is a branch the server has and nothing reached: a refusal that must happen
 * before the spawn, a bundle this run wrote that will not load, a wall clock that
 * expires after the result is already on disk, and a result naming a movie other
 * than the one asked for. The last three all decide the same thing — whether work
 * the user has already waited for survives being reported — and they fail
 * silently, because a finished result thrown away with the failure that came after
 * it looks exactly like a run that produced nothing.
 *
 * A stub interpreter is the only way to ask for those combinations, and it is also
 * what turns the vendor-format refusal from a claim into an observation: a stub
 * that records having run makes "refused before spawning" something the doctor can
 * see rather than infer from the shape of the reply.
 */
async function checkStubbedOutcomes(report, options) {
  const scratch = mkdtempSync(join(tmpdir(), 'mtrack-doctor-stub-'));
  let child = null;
  let client = null;
  try {
    const movie = join(scratch, 'stub-movie.npy');
    writeFileSync(movie, Buffer.alloc(64));
    // The result a finished run would have left, recording this movie. Checks 2 and
    // 3 are about what survives a later failure, not about provenance, so their
    // input must not be the thing under test in check 4.
    const validResult = join(scratch, 'valid-result-source.json');
    writeFileSync(validResult, resultNamingMovie(movie));
    const stub = join(scratch, 'stub-python');
    // Rewritten before each call below. The paths are baked into each version
    // because the connector hands the child a fixed environment by design.
    writeFileSync(stub, '#!/bin/sh\nexit 0\n', { mode: 0o755 });

    child = spawn('/bin/bash', [paths.launcher], {
      cwd: repositoryRoot,
      env: { ...connectorEnvironment(), MTRACK_PYTHON: stub },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    captureStream(child.stderr);
    client = new StdioMcpClient(child, options.timeoutMs);
    await client.request('initialize', {
      protocolVersion: '2025-06-18',
      // The doctor checks the app route, so it declares MCP Apps as an app host does.
      capabilities: { extensions: { 'io.modelcontextprotocol/ui': { mimeTypes: ['text/html;profile=mcp-app'] } } },
      clientInfo: { name: 'mtrack-doctor', version: '1.0.0' },
    });

    // 1. A microscope file reaches the interpreter as a .npy does. The stub
    //    leaves a mark when it runs; the mark is removed between the two calls,
    //    so each call is judged by its own mark.
    const spawnMarker = join(scratch, 'the-interpreter-ran');
    writeFileSync(stub, `#!/bin/sh\necho ran > '${spawnMarker}'\nexit 0\n`, { mode: 0o755 });
    const microscopeMovie = join(scratch, 'stub-movie.nd2');
    writeFileSync(microscopeMovie, Buffer.alloc(64));
    const microscopeRun = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: microscopeMovie, output_path: join(scratch, 'microscope-result.json'), overwrite: true },
    }, 60_000);
    const microscopeMarked = existsSync(spawnMarker);
    if (microscopeMarked) unlinkSync(spawnMarker);
    const allowedFormat = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: join(scratch, 'allowed-result.json'), overwrite: true },
    }, 60_000);
    report.check('a microscope file reaches the interpreter, as a .npy does', () => {
      assert(microscopeMarked, 'the interpreter did not run for a .nd2 file, which the analysis core reads');
      assert(microscopeRun?.structuredContent?.argv?.length > 0, 'the .nd2 run reported no argv');
      // The control: the same stub, with the mark removed, marks a .npy.
      assert(existsSync(spawnMarker), 'the interpreter did not run for a .npy, so the .nd2 mark proves nothing');
      assert(allowedFormat?.structuredContent?.argv?.length > 0, 'a run that did spawn reported no argv');
      return 'the stub marked a .nd2 call and, with the mark removed, a .npy call';
    });

    // 2. A bundle this run wrote that will not load. The pipeline writes the
    //    result first, so this costs the imagery and nothing else — and the
    //    property worth asserting is not the diagnosis but that the numbers
    //    survive it. Discarding them would send the user back to re-run a movie
    //    that had finished tracking.
    const malformedResult = join(scratch, 'malformed-bundle-result.json');
    const malformedBundle = join(scratch, 'malformed-bundle.viewer.json');
    // Truncated rather than random bytes: that is the shape a bundle write which
    // died partway through leaves behind, and it fails on the document rather than
    // on a size or existence check that would never reach the read.
    const truncatedBundle = readFileSync(BUNDLE_FIXTURE).subarray(0, 4096);
    const garbage = join(scratch, 'truncated-bundle-source.json');
    writeFileSync(garbage, truncatedBundle);
    let truncationIsUnreadable = false;
    try {
      JSON.parse(truncatedBundle.toString('utf8'));
    } catch {
      truncationIsUnreadable = true;
    }
    writeFileSync(
      stub,
      `#!/bin/sh\ncp '${validResult}' '${malformedResult}'\ncp '${garbage}' '${malformedBundle}'\nexit 0\n`,
      { mode: 0o755 },
    );
    const malformed = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: malformedResult,
        viewer_bundle_path: malformedBundle,
        overwrite: true,
      },
    }, 60_000);
    report.check('a bundle that will not load keeps the result', () => {
      assert(truncationIsUnreadable, 'the doctor\'s own truncated bundle is still valid JSON, so this check tested nothing');
      assert(!malformed?.isError, `mt_track errored: ${textOf(malformed).slice(0, 300)}`);
      const structured = malformed?.structuredContent;
      assert(structured?.status === 'ok', `status ${structured?.status} — tracking itself succeeded and its result is on disk`);
      assert(structured?.document?.schema === 'mtrack.result.v1',
        'the finished result was discarded along with the bundle');
      assert(structured?.document?.counts?.nTracks === 3,
        `the result reports ${structured?.document?.counts?.nTracks} tracks, expected the 3 the stub wrote`);
      assert(structured?.viewerStatus === 'malformed',
        `viewerStatus is ${structured?.viewerStatus}; a bundle this run wrote and cannot read is malformed, not missing or stale`);
      assert(structured?.bundle === undefined, 'a bundle that will not load was handed to the app anyway');
      assert(!malformed?.content?.some(item => item?.type === 'resource_link'),
        'the viewer was requested for a bundle that cannot be read');
      assert(structured?.notes?.some(note => note.includes('could not be read')), 'nothing said the bundle is unreadable');
      // The recovery has to match the reason. This bundle is truncated, not
      // oversized, so the negative is the load-bearing half: "re-run with fewer
      // frames" would send the user to repeat work that was never too big, and it
      // reads as a diagnosis rather than a guess.
      assert(structured?.notes?.some(note => note.includes('mt_export_viewer')),
        'nothing said how to see the tracks now that the bundle is unusable');
      assert(!structured?.notes?.some(note => note.includes('max_frames')),
        'a truncated bundle was diagnosed as a size problem, which sends the user to re-run smaller for nothing');
      assert(textOf(malformed).includes('QC verdict'), 'the numbers never reached the text summary');
      return 'viewerStatus malformed, no viewer requested, and the finished result reported regardless';
    });

    // 3. What a long movie actually does: tracking finishes, the bundle encode is
    //    still running, the wall clock expires. `exec` so the kill lands on the
    //    sleep itself instead of leaving it orphaned behind a dead shell.
    const timedOutResult = join(scratch, 'timed-out-result.json');
    const timedOutBundle = join(scratch, 'timed-out.viewer.json');
    writeFileSync(stub, `#!/bin/sh\ncp '${validResult}' '${timedOutResult}'\nexec sleep 30\n`, { mode: 0o755 });
    const timedOut = await client.request('tools/call', {
      name: 'mt_track',
      arguments: {
        movie_path: movie,
        output_path: timedOutResult,
        viewer_bundle_path: timedOutBundle,
        timeout_s: MINIMUM_TRACK_TIMEOUT_S,
        overwrite: true,
      },
    }, 60_000);
    report.check('a timeout after the result was written keeps it', () => {
      assert(timedOut?.isError === true, 'a run killed by the wall clock was reported as a success');
      const structured = timedOut?.structuredContent;
      assert(structured?.status === 'failed', `status ${structured?.status}`);
      assert(structured?.timedOut === true, 'the failure was not attributed to the timeout');
      // The whole point: the expensive finished work is still reported.
      assert(structured?.document?.schema === 'mtrack.result.v1',
        'the result written before the timeout was discarded, sending the user back to re-run a movie that had finished');
      assert(structured?.document?.counts?.nTracks === 3,
        `the salvaged result reports ${structured?.document?.counts?.nTracks} tracks, expected the 3 the stub wrote`);
      assert(structured?.viewerStatus === 'unknown',
        `viewerStatus is ${structured?.viewerStatus}; a run killed before the bundle question was settled cannot answer it`);
      assert(structured?.bundle === undefined, 'a viewer was claimed for a run that was killed');
      assert(!timedOut?.content?.some(item => item?.type === 'resource_link'),
        'the viewer was requested for a run that never finished writing its bundle');
      assert(structured?.notes?.some(note => note.includes('timeout_s')), 'no note names the timeout or how to raise it');
      assert(structured?.notes?.some(note => note.includes('No viewer bundle was written')),
        'nothing said the imagery is the part that did not survive');
      assert(structured?.notes?.some(note => note.includes('Tracking itself finished')),
        'nothing said the tracking survived the timeout');
      assert(structured?.durationMs >= MINIMUM_TRACK_TIMEOUT_S * 1000,
        `the run ended after ${structured?.durationMs} ms, so the ${MINIMUM_TRACK_TIMEOUT_S} s deadline is not what stopped it`);
      // The salvaged result's trust lines lead the reply.
      assert(/^(?:Growth rate|This result was written before mtrack recorded)/u.test(textOf(timedOut)) && /after saving the result above/u.test(textOf(timedOut)), `the salvaged summary never reached the text: ${textOf(timedOut).slice(0, 300)}`);
      return `killed at the ${MINIMUM_TRACK_TIMEOUT_S} s deadline after ${structured.durationMs} ms, result salvaged, no viewer claimed`;
    });

    // 4. A result that names a movie other than the one asked for. Its numbers may
    //    be perfectly good measurements of that other movie, which is exactly why
    //    reporting them here would be a wrong answer wearing the shape of a right
    //    one — so they are not reported at all.
    const otherMovie = join(scratch, 'other-movie.npy');
    writeFileSync(otherMovie, Buffer.alloc(128));
    const wrongSource = join(scratch, 'wrong-source-source.json');
    writeFileSync(wrongSource, resultNamingMovie(otherMovie));
    const wrongResult = join(scratch, 'wrong-movie-result.json');
    writeFileSync(stub, `#!/bin/sh\ncp '${wrongSource}' '${wrongResult}'\nexit 0\n`, { mode: 0o755 });
    const wrongMovie = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: wrongResult, overwrite: true },
    }, 60_000);
    report.check('a result naming a different movie is refused', () => {
      assert(wrongMovie?.isError === true, 'a result describing a different movie was reported as this movie\'s');
      const structured = wrongMovie?.structuredContent;
      assert(structured?.status === 'failed', `status ${structured?.status}`);
      assert(structured?.document === undefined,
        `the other movie's numbers were projected anyway (${structured?.document?.counts?.nTracks} tracks)`);
      assert(!textOf(wrongMovie).includes('QC verdict'), 'the refusal still printed a summary of the other movie\'s numbers');
      // Both filenames, rather than a phrase from the sentence: what the reader
      // needs is which two files disagree, and `shortPath` elides the directory
      // before it touches the filename, so this holds however deep the paths are.
      for (const named of [basename(otherMovie), basename(movie)]) {
        assert(textOf(wrongMovie).includes(named),
          `the refusal does not name ${named}, so it does not say which two files disagree: ${textOf(wrongMovie).slice(0, 200)}`);
      }
      assert(textOf(wrongMovie).includes('These numbers measure that file, not the requested movie'),
        'the refusal does not say which movie the numbers measure');
      return 'reported as failed, with no summary, both filenames named, and which movie the numbers measure';
    });

    // A result that records neither portable content identity nor a legacy path.
    // New writers intentionally redact local paths, so a null path alone is
    // normal; null path plus null SHA-256 cannot identify the source at all.
    const namelessSource = join(scratch, 'nameless-source-source.json');
    const namelessDocument = JSON.parse(resultNamingMovie(null));
    namelessDocument.source.sha256 = null;
    writeFileSync(namelessSource, JSON.stringify(namelessDocument));
    const namelessResult = join(scratch, 'nameless-result.json');
    writeFileSync(stub, `#!/bin/sh\ncp '${namelessSource}' '${namelessResult}'\nexit 0\n`, { mode: 0o755 });
    const nameless = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: namelessResult, overwrite: true },
    }, 60_000);
    report.check('a result recording no movie is refused', () => {
      const source = JSON.parse(readFileSync(namelessSource, 'utf8')).source;
      assert(source.path === null && source.sha256 === null,
        'the doctor left source identity after all, so this check is testing the wrong document');
      assert(nameless?.isError === true, 'a result that records no source movie was accepted as this run\'s');
      assert(nameless?.structuredContent?.status === 'failed', `status ${nameless?.structuredContent?.status}`);
      assert(nameless?.structuredContent?.document === undefined,
        'the numbers were reported for a document that cannot say which movie produced them');
      assert(!textOf(nameless).includes('QC verdict'), 'the refusal still printed a summary');
      assert(textOf(nameless).includes('neither a source movie path nor a source SHA-256'),
        `the refusal does not say what is missing: ${textOf(nameless).slice(0, 200)}`);
      return 'reported as failed, with no summary and the missing source named';
    });

    // The converse, which matters more than the case above: the pipeline records
    // the path it was handed, and a second spelling of one file is ordinary rather
    // than suspicious. A comparison that refuses those runs is worse than the hole
    // it closes, so both spellings the filesystem offers are asserted to pass.
    const linkedMovie = join(scratch, 'linked-movie.npy');
    symlinkSync(movie, linkedMovie);
    const linkedSource = join(scratch, 'linked-source-source.json');
    writeFileSync(linkedSource, resultNamingMovie(linkedMovie));
    const linkedResult = join(scratch, 'linked-source-result.json');
    writeFileSync(stub, `#!/bin/sh\ncp '${linkedSource}' '${linkedResult}'\nexit 0\n`, { mode: 0o755 });
    const viaLink = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: linkedResult, overwrite: true },
    }, 60_000);
    // Built by concatenation, not `join`, which normalises `sub/..` straight back
    // out and would leave this re-testing literal equality.
    mkdirSync(join(scratch, 'sub'), { recursive: true });
    const traversedMovie = `${scratch}/sub/../${basename(movie)}`;
    const traversedSource = join(scratch, 'traversed-source-source.json');
    writeFileSync(traversedSource, resultNamingMovie(traversedMovie));
    const traversedResult = join(scratch, 'traversed-source-result.json');
    writeFileSync(stub, `#!/bin/sh\ncp '${traversedSource}' '${traversedResult}'\nexit 0\n`, { mode: 0o755 });
    const viaTraversal = await client.request('tools/call', {
      name: 'mt_track',
      arguments: { movie_path: movie, output_path: traversedResult, overwrite: true },
    }, 60_000);
    report.check('the same movie under another name is still accepted', () => {
      assert(traversedMovie.includes('/sub/../'), 'the traversal was normalised away before the run, so nothing was resolved');
      for (const [spelling, response] of [['a symbolic link', viaLink], ['a .. traversal', viaTraversal]]) {
        assert(!response?.isError, `${spelling} naming the requested movie was refused: ${textOf(response).slice(0, 300)}`);
        assert(response?.structuredContent?.status === 'ok',
          `${spelling}: status ${response?.structuredContent?.status}`);
        assert(response?.structuredContent?.document?.counts?.nTracks === 3,
          `${spelling}: the result was not reported (${response?.structuredContent?.document?.counts?.nTracks} tracks)`);
      }
      return 'a symlink spelling and a .. traversal of the requested movie are both accepted';
    });
  } finally {
    if (client) await client.close();
    else if (child) child.kill('SIGTERM');
    rmSync(scratch, { recursive: true, force: true });
  }
}

// ------------------------------------------------------------ protocol check

async function checkProtocol(report, options, interpreter) {
  const saveScratch = mkdtempSync(join(tmpdir(), 'mtrack-save-doctor-'));
  const child = spawn('/bin/bash', [paths.launcher], {
    cwd: repositoryRoot,
    env: connectorEnvironment(interpreter?.path, join(saveScratch, 'demo-cache')),
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  const stderrSnapshot = captureStream(child.stderr);
  const client = new StdioMcpClient(child, options.timeoutMs);

  try {
    const initialized = await client.request('initialize', {
      protocolVersion: '2025-06-18',
      // The doctor checks the app route, so it declares MCP Apps as an app host does.
      capabilities: { extensions: { 'io.modelcontextprotocol/ui': { mimeTypes: ['text/html;profile=mcp-app'] } } },
      clientInfo: { name: 'mtrack-doctor', version: '1.0.0' },
    });
    report.check('initialize', () => {
      assert(
        initialized?.serverInfo?.name === 'mtrack-claude-science',
        `server identity is ${JSON.stringify(initialized?.serverInfo?.name)}, expected mtrack-claude-science`,
      );
      return `protocol ${initialized.protocolVersion}, server ${initialized.serverInfo.name} ${initialized.serverInfo.version}`;
    });
    client.notify('notifications/initialized');

    const listed = await client.request('tools/list');
    const tools = Array.isArray(listed?.tools) ? listed.tools : [];
    const names = tools.map(tool => tool.name).sort();
    report.check('tools/list', () => {
      assert(
        JSON.stringify(names) === JSON.stringify(EXPECTED_TOOLS),
        `tool surface drifted: got [${names.join(', ')}], expected [${EXPECTED_TOOLS.join(', ')}]`,
      );
      return names.join(', ');
    });

    for (const name of ['mt_suggest', 'mt_check', 'mt_methods']) {
      report.check(`${name} tool contract`, () => {
        const tool = tools.find(entry => entry.name === name);
        assert(tool, `${name} is missing`);
        // mt_check writes result.check.json beside a result (result_path), so
        // it is local but not read-only.
        assert(tool.annotations?.openWorldHint === false, `${name} must be local`);
        assert(tool.annotations?.readOnlyHint === (name !== 'mt_check'),
          name === 'mt_check' ? 'mt_check writes its check file but claims read-only' : `${name} must be read-only`);
        const properties = tool.inputSchema?.properties ?? {};
        assert(name === 'mt_methods' ? 'result_path' in properties : 'movie_path' in properties);
        assert(tool.description.length < 350, `${name} description must stay short`);
        assert(tool.outputSchema, `${name} must declare its report schema`);
        return name === 'mt_check' ? 'bounded input and output schemas; local; writes its check file' : 'bounded input and output schemas; local and read-only';
      });
    }

    const viewTool = tools.find(tool => tool.name === 'mt_view');
    report.check('mt_view app metadata', () => {
      assert(toolResourceUri(viewTool) === VIEWER_URI, 'mt_view does not point at the viewer resource');
      assert(viewTool?.annotations?.readOnlyHint === true, 'mt_view is not annotated read-only');
      return `${VIEWER_URI}, readOnlyHint true`;
    });

    report.check('viewer binding', () => {
      const binding = viewTool?._meta?.['operon.dev/viewer'];
      assert(binding?.contentParam === 'content', 'viewer binding has no contentParam');
      assert(binding?.nameParam === 'filename', 'viewer binding has no nameParam');
      assert(typeof binding?.promptHint === 'string' && binding.promptHint.length > 0, 'viewer binding has no promptHint');
      // Read out of `MOVIE_EXTENSIONS` rather than listed here. A hand-kept list
      // guards only the formats someone remembered to add in both places, and this
      // one guarded six of sixteen — silently exempting .stk, .mov, .mkv, .m4v,
      // .wmv and every vendor format while claiming the list was checked. There is
      // no separate OME entry to guard because `extname` of an .ome.tif is .tif.
      const declared = declaredMovieExtensions();
      assert(declared.length >= 16, `only ${declared.length} extensions could be read out of MOVIE_EXTENSIONS`);
      for (const extension of ['.json', ...declared]) {
        assert(binding?.opensExtensions?.includes(extension), `viewer binding is missing ${extension}`);
      }
      // And nothing beyond them: an extension advertised here that the connector
      // does not handle makes the host offer this app for a file it cannot open.
      for (const extension of binding.opensExtensions) {
        assert(extension === '.json' || declared.includes(extension),
          `the binding advertises ${extension}, which is not in MOVIE_EXTENSIONS`);
      }
      for (const mime of ['image/tiff', 'video/mp4', 'application/json']) {
        assert(binding?.opensMimeTypes?.includes(mime), `viewer binding is missing ${mime}`);
      }
      const openBinding = tools.find(tool => tool.name === 'mt_open_movie')?._meta?.['operon.dev/viewer'];
      assert(openBinding?.contentParam === 'content', 'mt_open_movie carries no viewer binding');
      return `${binding.opensExtensions.length} extensions, ${binding.opensMimeTypes.length} MIME types`;
    });

    report.check('mt_track declares its writes', () => {
      const trackTool = tools.find(tool => tool.name === 'mt_track');
      assert(trackTool?.annotations?.readOnlyHint === false, 'mt_track must not be annotated read-only — it writes files');
      assert(trackTool?.annotations?.idempotentHint === false, 'mt_track must not claim idempotence');
      // It accepts `overwrite`, so it can truncate an existing file. A static
      // hint saying otherwise is a promise the tool does not keep.
      assert(trackTool?.annotations?.destructiveHint === true, 'mt_track takes overwrite, so it must not be annotated non-destructive');
      assert(trackTool?.inputSchema?.properties?.viewer_bundle_path, 'mt_track no longer offers the one-call viewer path');
      assert(trackTool?.inputSchema?.properties?.marker_mode, 'mt_track does not expose tracking marker modality');
      assert(
        !(trackTool?.inputSchema?.required ?? []).includes('output_path'),
        'mt_track output_path must be optional for managed runs',
      );
      // The detector default is a project decision (DoG for every marker mode).
      // The description is what an assistant reads to choose, so it must name
      // the default and the reason to override it.
      const methodDescription = trackTool?.inputSchema?.properties?.method?.description ?? '';
      assert(
        /\bdog \(default, best validated\)/u.test(methodDescription)
          && /\blog \(cross-check\)/u.test(methodDescription),
        'mt_track method description no longer states the DoG default and when to choose another detector',
      );
      assert(
        /\bsteerable \(more precise tip; required for coordinate_source tip\)/u.test(methodDescription),
        'mt_track method description no longer says when to pass steerable',
      );
      return 'writes declared; explicit marker modality; DoG detector default stated; optional managed output; viewer bundle offered';
    });

    report.check('mt_kymograph tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_kymograph');
      assert(tool, 'mt_kymograph is missing from tools/list');
      assert(tool.inputSchema?.additionalProperties === false, 'kymograph input is not strict');
      const properties = Object.keys(tool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify([
          'auto_straight',
          'axes',
          'calibration_result_path',
          'channel',
          'curved',
          'end',
          'follow_process',
          'frame_interval_s',
          'growth_direction',
          'interpolation',
          'lines_yx',
          'mark_name',
          'marker_mode',
          'max_frames',
          'mode',
          'movie_path',
          'n_lines',
          'output_path',
          'overwrite',
          'pixel_size_um',
          'projection',
          'reduce',
          'result_path',
          'roi_file',
          'series',
          'step_px',
          'timeout_s',
          'track_ids',
          'width_px',
          'z',
        ]),
        `mt_kymograph argument set changed: ${properties.join(', ')}`,
      );
      assert(tool.inputSchema?.properties?.mark_name?.type === 'string'
        && !tool.inputSchema?.required?.includes('mark_name'), 'kymograph mark_name must be an optional string');
      assert(
        JSON.stringify(tool.inputSchema?.properties?.mode?.enum) === JSON.stringify(['line', 'track', 'auto']),
        'mt_kymograph mode is not a closed line/track/auto enum',
      );
      assert(
        tool.inputSchema?.properties?.track_ids?.minItems === 1
          && tool.inputSchema?.properties?.track_ids?.maxItems === 8,
        'mt_kymograph track_ids must be bounded to 1..8',
      );
      assert(tool.annotations?.readOnlyHint === false, 'mt_kymograph writes a record but claims read-only');
      assert(tool.annotations?.destructiveHint === true, 'mt_kymograph accepts overwrite but is not destructive');
      assert(tool.annotations?.idempotentHint === false, 'mt_kymograph changes generated_at and must not claim idempotence');
      assert(tool.annotations?.openWorldHint === false, 'mt_kymograph incorrectly claims network access');
      assert(
        !(tool.inputSchema?.required ?? []).includes('output_path'),
        'mt_kymograph output_path must be optional for managed runs',
      );
      const description = (tool.description ?? '').toLowerCase();
      // The description names the three line sources and the streak measurements.
      for (const statement of [
        'streak measurements',
        'given line',
        'comet track',
        'proposed lines',
      ]) {
        assert(description.includes(statement), `mt_kymograph description omits ${JSON.stringify(statement)}`);
      }
      return 'strict closed input; line/track/auto; writes + overwrite declared; non-idempotent; no automatic phase claim';
    });

    report.check('mt_regions tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_regions');
      assert(tool, 'mt_regions is missing from tools/list');
      assert(tool.inputSchema?.additionalProperties === false, 'regions input is not strict');
      const properties = Object.keys(tool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify([
          'checkpoint',
          'input_channel',
          'labels_path',
          'model',
          'movie_path',
          'note',
          'output_path',
          'overwrite',
          'parts',
          'polygons',
          'result_path',
          'review_status',
          'roi_file',
          'temporal_identity_confirmed',
          'theme',
          'timeout_s',
          'title',
        ]),
        `mt_regions argument set changed: ${properties.join(', ')}`,
      );
      assert(
        JSON.stringify(tool.inputSchema?.properties?.review_status?.enum)
          === JSON.stringify(['unreviewed', 'reviewed', 'corrected', 'manual']),
        'mt_regions review_status is not the closed four-value enum',
      );
      assert(tool.annotations?.readOnlyHint === false, 'mt_regions writes a record but claims read-only');
      assert(tool.annotations?.destructiveHint === true, 'mt_regions accepts overwrite but is not destructive');
      assert(tool.annotations?.openWorldHint === false, 'mt_regions incorrectly claims network access');
      const description = tool.description ?? '';
      // Every reply includes the replicate and coordinate limits. The description has a
      // 60-word limit.
      for (const statement of [
        'runs no segmentation model',
        'where comets disappear',
        'label image',
        'without re-tracking',
      ]) {
        assert(description.toLowerCase().includes(statement.toLowerCase()), `mt_regions description omits ${JSON.stringify(statement)}`);
      }
      return 'strict closed input; review status enum; writes + overwrite declared; no model run; limits stated';
    });

    report.check('mt_track supplied-input contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_track');
      const properties = tool?.inputSchema?.properties ?? {};
      for (const name of ['detections_path', 'detector_name', 'detector_version', 'detector_checkpoint', 'merge_spots_px', 'roi']) {
        assert(properties[name], `mt_track does not offer ${name}`);
      }
      assert(/\bdog, log and steerable are reserved\b/u.test(properties.detector_name?.description ?? ''),
        'detector_name no longer says it cannot name a built-in detector');
      assert(/can join two real comets/u.test(properties.merge_spots_px?.description ?? ''),
        'merge_spots_px no longer says merging can join two real comets');
      return 'detections_path, detector_name/version/checkpoint and roi offered';
    });

    report.check('mt_curation_add_ops tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_curation_add_ops');
      assert(tool, 'mt_curation_add_ops is missing from tools/list');
      assert(tool.inputSchema?.additionalProperties === false, 'add-ops input is not strict');
      const properties = Object.keys(tool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify([
          'author_name', 'curation_path', 'curator', 'operations', 'output_path',
          'overwrite', 'regions_path', 'result_path', 'timeout_s',
        ]),
        `mt_curation_add_ops argument set changed: ${properties.join(', ')}`,
      );
      // No input may claim a human author: the assistant makes every call.
      assert(!properties.some(name => /kind/u.test(name)), 'mt_curation_add_ops lets the caller choose an author kind');
      assert(tool.annotations?.readOnlyHint === false && tool.annotations?.destructiveHint === true,
        'mt_curation_add_ops writes a log and accepts overwrite but is not annotated so');
      assert(tool.inputSchema?.properties?.operations?.maxItems === 500, 'operations is not capped at 500');
      return 'strict input; no author-kind argument; writes declared; 500-operation cap';
    });

    report.check('mt_curation_review tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_curation_review');
      assert(tool, 'mt_curation_review is missing from tools/list');
      assert(tool.annotations?.readOnlyHint === true, 'mt_curation_review must be read-only');
      return 'read-only';
    });

    report.check('mt_curation_select tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_curation_select');
      assert(tool, 'mt_curation_select is missing from tools/list');
      assert(tool.annotations?.readOnlyHint === true, 'mt_curation_select must be read-only');
      assert(!('output_path' in (tool.inputSchema?.properties ?? {})), 'mt_curation_select takes an output path');
      assert(
        JSON.stringify(tool.inputSchema?.properties?.criterion?.enum)
          === JSON.stringify(['frame_span_below', 'n_points_below', 'qc_track_list', 'region_membership']),
        'mt_curation_select criterion is not the closed four-value enum',
      );
      return 'read-only; no output path; four criteria';
    });

    report.check('mt_review_gallery tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_review_gallery');
      assert(tool, 'mt_review_gallery is missing from tools/list');
      assert(tool.inputSchema?.properties?.items?.maxItems === 200, 'items is not capped at 200');
      assert(tool.annotations?.readOnlyHint === false, 'mt_review_gallery writes a page but claims read-only');
      assert(/never tracks/u.test(tool.description ?? ''), 'the description no longer says the tool never tracks');
      return 'writes declared; 200-item cap; never tracks';
    });

    report.check('mt_stats_table tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_stats_table');
      assert(tool, 'mt_stats_table is missing from tools/list');
      assert(tool.inputSchema?.properties?.result_paths?.maxItems === 50, 'result_paths is not capped at 50');
      assert(tool.annotations?.readOnlyHint === false, 'mt_stats_table writes files but claims read-only');
      // No SEM; the 95% CI is over movies, or over experiments, never segments.
      assert(/95% CI over movies, or over experiments/u.test(tool.description ?? ''), 'the description no longer says the 95% CI is over movies or experiments');
      return 'writes declared; 50-result cap; CI over movies or experiments';
    });

    report.check('mt_read_review_sheet tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_read_review_sheet');
      assert(tool, 'mt_read_review_sheet is missing from tools/list');
      assert(tool.annotations?.readOnlyHint === true, 'mt_read_review_sheet must be read-only');
      assert(/not measurements/u.test(tool.description ?? ''), 'the description no longer says marks are not measurements');
      return 'read-only; marks described as notes';
    });

    report.check('mt_apply_kymograph_review tool contract', () => {
      const tool = tools.find(entry => entry.name === 'mt_apply_kymograph_review');
      assert(tool, 'mt_apply_kymograph_review is missing from tools/list');
      assert(tool.inputSchema?.additionalProperties === false, 'review application input is not strict');
      const properties = Object.keys(tool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify([
          'csv_path',
          'html_output_path',
          'output_path',
          'overwrite',
          'record_path',
          'review_path',
          'timeout_s',
        ]),
        `mt_apply_kymograph_review argument set changed: ${properties.join(', ')}`,
      );
      assert(tool.annotations?.readOnlyHint === false, 'review application claims read-only');
      assert(tool.annotations?.destructiveHint === true, 'review application accepts overwrite but is non-destructive');
      assert(tool.annotations?.idempotentHint === false, 'review application changes generated_at but claims idempotence');
      assert(tool.annotations?.openWorldHint === false, 'review application incorrectly claims network access');
      return 'strict absolute-path workflow; guarded writes; bounded typed receipt; no network';
    });

    report.check('mt_save_curation tool contract', () => {
      const saveTool = tools.find(tool => tool.name === 'mt_save_curation');
      assert(saveTool, 'mt_save_curation is missing from tools/list');
      assert(saveTool.inputSchema?.additionalProperties === false, 'save input is not strict');
      const properties = Object.keys(saveTool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify(['bundle_id', 'kind', 'scope', 'text']),
        `save accepts unexpected arguments: ${properties.join(', ')}`,
      );
      const required = [...(saveTool.inputSchema?.required ?? [])].sort();
      assert(
        JSON.stringify(required) === JSON.stringify(['bundle_id', 'kind', 'text']),
        `save requires ${JSON.stringify(required)}; scope must stay optional so old pages keep working`,
      );
      const kinds = saveTool.inputSchema?.properties?.kind?.enum;
      assert(
        JSON.stringify(kinds) === JSON.stringify([
          'marks', 'curation', 'groundtruth', 'tracks_table_csv', 'tracks_csv', 'points_csv',
          'segments_csv', 'summary_csv',
        ]),
        `save kinds are not the closed allow-list: ${JSON.stringify(kinds)}`,
      );
      const scopes = saveTool.inputSchema?.properties?.scope?.enum;
      assert(
        JSON.stringify(scopes) === JSON.stringify(['all', 'non_rejected', 'marked']),
        `save scopes are not the closed allow-list: ${JSON.stringify(scopes)}`,
      );
      assert(
        saveTool.inputSchema?.properties?.text?.maxLength === 16 * 1024 * 1024,
        `save text cap is ${saveTool.inputSchema?.properties?.text?.maxLength}, expected 16777216`,
      );
      assert(saveTool.annotations?.readOnlyHint === false, 'save is annotated read-only even though it writes');
      assert(saveTool.annotations?.destructiveHint === true, 'save does not disclose that a later save replaces the file');
      assert(saveTool.annotations?.idempotentHint === true, 'save does not advertise repeatable same-input replacement');
      assert(saveTool.annotations?.openWorldHint === false, 'save incorrectly claims network access');
      const visibility = saveTool?._meta?.ui?.visibility;
      assert(
        Array.isArray(visibility)
          && visibility.length === 2
          && visibility.includes('model')
          && visibility.includes('app'),
        `mt_save_curation visibility is ${JSON.stringify(visibility)}, expected model and app`,
      );
      return 'strict {bundle_id, kind, scope?, text}; seven kinds; three scopes; 16 MiB cap; model + app visible; destructive replacement declared';
    });

    report.check('mt_demo tool contract', () => {
      const demoTool = tools.find(tool => tool.name === 'mt_demo');
      assert(demoTool, 'mt_demo is missing from tools/list');
      assert(demoTool.annotations?.readOnlyHint === false, 'mt_demo is annotated read-only even though it fills a cache');
      assert(demoTool.annotations?.destructiveHint === false, 'mt_demo claims it can destructively overwrite user data');
      assert(demoTool.annotations?.idempotentHint === true, 'mt_demo does not advertise its verified cache as idempotent');
      assert(demoTool.annotations?.openWorldHint === true, 'mt_demo does not disclose that a cache miss may fetch a dataset');
      assert(demoTool.inputSchema?.additionalProperties === false, 'mt_demo input is not strict');
      assert(demoTool.inputSchema?.properties?.dataset_id?.default === DEMO_DATASET,
        `dataset_id default is ${JSON.stringify(demoTool.inputSchema?.properties?.dataset_id?.default)}`);
      assert(
        JSON.stringify(demoTool.inputSchema?.properties?.dataset_id?.enum) === JSON.stringify(DEMO_DATASETS),
        `dataset_id enum is ${JSON.stringify(demoTool.inputSchema?.properties?.dataset_id?.enum)}`,
      );
      assert(demoTool.inputSchema?.properties?.allow_noncommercial?.default === false,
        `allow_noncommercial default is ${JSON.stringify(demoTool.inputSchema?.properties?.allow_noncommercial?.default)}`);
      assert(demoTool.inputSchema?.properties?.max_frames?.default === 60,
        `max_frames default is ${JSON.stringify(demoTool.inputSchema?.properties?.max_frames?.default)}`);
      assert(demoTool.inputSchema?.properties?.max_frames?.minimum === 1
        && demoTool.inputSchema?.properties?.max_frames?.maximum === 600,
      'max_frames is not bounded to 1..600');
      assert(demoTool.inputSchema?.properties?.timeout_ms?.minimum === 10_000
        && demoTool.inputSchema?.properties?.timeout_ms?.maximum === 3_600_000,
      'timeout_ms does not have the mt_track wall-clock bounds');
      const visibility = demoTool?._meta?.ui?.visibility;
      assert(Array.isArray(visibility) && visibility.length === 1 && visibility[0] === 'model',
        `mt_demo visibility is ${JSON.stringify(visibility)}, expected ["model"]`);
      return `${DEMO_DATASETS.length} selected ids, ${DEMO_DATASET} default, opt-in defaults false, strict input`;
    });

    report.check('mt_dataset_catalog tool contract', () => {
      const catalogTool = tools.find(tool => tool.name === 'mt_dataset_catalog');
      assert(catalogTool, 'mt_dataset_catalog is missing from tools/list');
      assert(catalogTool.inputSchema?.additionalProperties === false,
        'mt_dataset_catalog input is not strict');
      const properties = Object.keys(catalogTool.inputSchema?.properties ?? {}).sort();
      assert(
        JSON.stringify(properties) === JSON.stringify([
          'limit', 'offset', 'query', 'status', 'tags', 'tier',
        ]),
        `mt_dataset_catalog accepts unexpected arguments: ${properties.join(', ')}`,
      );
      assert(catalogTool.inputSchema?.properties?.limit?.default === 8,
        `catalog limit default is ${catalogTool.inputSchema?.properties?.limit?.default}`);
      assert(catalogTool.inputSchema?.properties?.limit?.minimum === 1
        && catalogTool.inputSchema?.properties?.limit?.maximum === 20,
      'catalog limit is not bounded to 1..20');
      assert(catalogTool.inputSchema?.properties?.offset?.default === 0
        && catalogTool.inputSchema?.properties?.offset?.minimum === 0,
      'catalog offset is not nonnegative with a zero default');
      assert(catalogTool.inputSchema?.properties?.tags?.maxItems === 8,
        'catalog tag filter is not bounded to eight tags');
      assert(catalogTool.annotations?.readOnlyHint === true,
        'mt_dataset_catalog is not annotated read-only');
      assert(catalogTool.annotations?.openWorldHint === false,
        'mt_dataset_catalog claims it needs network access');
      const visibility = catalogTool?._meta?.ui?.visibility;
      assert(Array.isArray(visibility) && visibility.length === 1 && visibility[0] === 'model',
        `mt_dataset_catalog visibility is ${JSON.stringify(visibility)}, expected ["model"]`);
      return 'strict six-field input; limit 1..20; read-only; model-only; no network';
    });

    report.check('mt_demo_menu tool contract', () => {
      const menuTool = tools.find(tool => tool.name === 'mt_demo_menu');
      assert(menuTool, 'mt_demo_menu is missing from tools/list');
      assert(menuTool.inputSchema?.additionalProperties === false, 'mt_demo_menu input is not strict');
      assert(Object.keys(menuTool.inputSchema?.properties ?? {}).length === 0, 'mt_demo_menu unexpectedly accepts arguments');
      assert(menuTool.annotations?.readOnlyHint === true, 'mt_demo_menu is not read-only');
      assert(menuTool.annotations?.openWorldHint === false, 'mt_demo_menu claims it needs network access');
      const visibility = menuTool?._meta?.ui?.visibility;
      assert(Array.isArray(visibility) && visibility.length === 1 && visibility[0] === 'model',
        `mt_demo_menu visibility is ${JSON.stringify(visibility)}, expected ["model"]`);
      return 'strict empty input, read-only, model-only, no network';
    });

    report.check('mt_viewer_chunk is app-only', () => {
      const chunkTool = tools.find(tool => tool.name === 'mt_viewer_chunk');
      const visibility = chunkTool?._meta?.ui?.visibility;
      assert(Array.isArray(visibility) && visibility.length === 1 && visibility[0] === 'app',
        `mt_viewer_chunk visibility is ${JSON.stringify(visibility)}, expected ["app"]`);
      return 'visibility ["app"]';
    });

    const resource = await client.request('resources/read', { uri: VIEWER_URI });
    report.check('resources/read ui://', () => {
      const contents = resource?.contents?.[0];
      assert(contents?.mimeType === APP_MIME_TYPE, `resource MIME type is ${contents?.mimeType}, expected ${APP_MIME_TYPE}`);
      assert(typeof contents?.text === 'string' && contents.text.includes('id="mtrack-root"'), 'resource text is not the app page');
      const csp = contents?._meta?.csp ?? contents?._meta?.ui?.csp;
      assert(csp && Array.isArray(csp.connectDomains) && csp.connectDomains.length === 0, 'the resource CSP does not declare an empty connect allowlist');
      assert(csp.resourceDomains.length === 0 && csp.frameDomains.length === 0 && csp.baseUriDomains.length === 0,
        'the resource CSP allows an external domain');
      return `${Buffer.byteLength(contents.text, 'utf8')} bytes, empty CSP allowlists`;
    });

    // A source-path-backed viewer handle is the sole authority for all saves.
    // Give this fixture unique bundle bytes so earlier fixture views cannot
    // accidentally create the ambiguity this first group is not testing.
    const saveSourceDirectory = join(saveScratch, 'source');
    mkdirSync(saveSourceDirectory, { recursive: true });
    const saveSourcePath = join(saveSourceDirectory, 'doctor-run.viewer.json');
    const saveSourceDocument = JSON.parse(readFileSync(BUNDLE_FIXTURE, 'utf8'));
    saveSourceDocument.result.params.viewer = {
      movie_embedded: true,
      frame_stride: 1,
      frames_remapped: false,
      n_source_frames: saveSourceDocument.result.source.n_frames,
      n_encoded_frames: saveSourceDocument.result.source.n_frames,
      doctor_save_case: 'derived-destination',
    };
    writeFileSync(saveSourcePath, JSON.stringify(saveSourceDocument));
    const saveViewed = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: saveSourcePath },
    });
    const saveHandle = saveViewed?.structuredContent?.bundle;
    const saveBundleId = saveHandle?.id ?? '0'.repeat(64);
    const saveCanonicalDirectory = realpathSync(saveSourceDirectory);
    const savePaths = {
      curation: join(saveCanonicalDirectory, 'doctor-run.viewer.curation.json'),
      groundtruth: join(saveCanonicalDirectory, 'doctor-run.viewer.groundtruth.json'),
      tracks_table_csv: join(saveCanonicalDirectory, 'doctor-run.viewer.tracks.csv'),
      tracks_csv: join(saveCanonicalDirectory, 'doctor-run.viewer.curated_tracks.csv'),
      points_csv: join(saveCanonicalDirectory, 'doctor-run.viewer.curated_points.csv'),
    };

    const wrongCuration = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: saveBundleId,
        kind: 'curation',
        text: '{"schema":"mtrack.curation.v2","operations":[]}\n',
      },
    });
    const wrongGroundtruth = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: saveBundleId,
        kind: 'groundtruth',
        text: '{"schema":"mtrack.groundtruth.v2","tracks":[]}\n',
      },
    });
    report.check('mt_save_curation refuses wrong schemas without writing', () => {
      assert(saveHandle, `the source view produced no bundle handle: ${textOf(saveViewed).slice(0, 240)}`);
      assert(wrongCuration?.isError === true, 'a curation document with the wrong schema was accepted');
      assert(wrongGroundtruth?.isError === true, 'a ground-truth document with the wrong schema was accepted');
      assert(textOf(wrongCuration).includes('mtrack.curation.v1'), 'the curation refusal does not name the exact supported schema');
      assert(textOf(wrongGroundtruth).includes('mtrack.groundtruth.v1'), 'the ground-truth refusal does not name the exact supported schema');
      assert(!existsSync(savePaths.curation), 'the wrong-schema curation payload reached disk');
      assert(!existsSync(savePaths.groundtruth), 'the wrong-schema ground-truth payload reached disk');
      return 'v2 curation and ground truth refused; both derived leaves remain absent';
    });

    const captureSaveCall = async (arguments_) => {
      try {
        return {
          result: await client.request('tools/call', { name: 'mt_save_curation', arguments: arguments_ }),
          protocolError: null,
        };
      } catch (error) {
        return { result: null, protocolError: error };
      }
    };
    const outsidePath = join(saveScratch, 'page-chosen-output.json');
    const pathAttempts = [];
    for (const [key, value] of [
      ['path', outsidePath],
      ['output_path', outsidePath],
      ['filename', '../page-chosen.json'],
      ['directory', dirname(outsidePath)],
      ['extension', '.outside'],
    ]) {
      pathAttempts.push([key, await captureSaveCall({
        bundle_id: saveBundleId,
        kind: 'curation',
        text: '{"schema":"mtrack.curation.v1","operations":[]}\n',
        [key]: value,
      })]);
    }
    const traversalKind = await captureSaveCall({
      bundle_id: saveBundleId,
      kind: '../../etc/passwd',
      text: '{"schema":"mtrack.curation.v1","operations":[]}\n',
    });
    report.check('mt_save_curation destination cannot be influenced by the page', () => {
      for (const [key, attempt] of pathAttempts) {
        assert(
          attempt.protocolError !== null || attempt.result?.isError === true,
          `a page-controlled ${key} argument was accepted`,
        );
      }
      assert(
        traversalKind.protocolError !== null || traversalKind.result?.isError === true,
        'the ../../etc/passwd kind was accepted',
      );
      assert(!existsSync(outsidePath), 'a page-chosen output path was written');
      assert(!existsSync(savePaths.curation), 'a rejected destination-injection attempt wrote the derived leaf');
      return 'path/output_path/filename/directory/extension and ../../etc/passwd refused; no file written';
    });

    const malformedCsv = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: saveBundleId,
        kind: 'tracks_csv',
        text: 'not,the,curated,tracks,contract\narbitrary,blob\n',
      },
    });
    report.check('mt_save_curation refuses a malformed curated CSV without writing', () => {
      assert(malformedCsv?.isError === true, 'an arbitrary text blob was accepted as curated tracks CSV');
      assert(textOf(malformedCsv).includes('unexpected header'), 'the refusal does not identify the CSV contract');
      assert(!existsSync(savePaths.tracks_csv), 'the malformed curated CSV reached disk');
      return 'wrong header refused; derived CSV leaf remains absent';
    });

    const symlinkGuard = join(saveScratch, 'symlink-guard.csv');
    const symlinkGuardBytes = Buffer.from('do not replace through a link\n', 'utf8');
    writeFileSync(symlinkGuard, symlinkGuardBytes);
    symlinkSync(symlinkGuard, savePaths.tracks_csv);
    let linkedCsvSave;
    try {
      linkedCsvSave = await client.request('tools/call', {
        name: 'mt_save_curation',
        arguments: {
          bundle_id: saveBundleId,
          kind: 'tracks_csv',
          text: 'track_id,start_frame,end_frame,n_points,n_gaps,duration_s,displacement_um,path_length_um,straightness,mean_path_speed_um_min,path_speed_sd_um_min,direction_rad,msd_alpha,status,path_speed_qc_status\n',
        },
      });
    } finally {
      rmSync(savePaths.tracks_csv, { force: true });
    }
    const danglingTarget = join(saveScratch, 'dangling-target.csv');
    symlinkSync(danglingTarget, savePaths.points_csv);
    let danglingCsvSave;
    try {
      danglingCsvSave = await client.request('tools/call', {
        name: 'mt_save_curation',
        arguments: {
          bundle_id: saveBundleId,
          kind: 'points_csv',
          text: 'track_id,frame,t_s,y_px,x_px,y_um,x_um,gap,intensity,snr,status\n',
        },
      });
    } finally {
      rmSync(savePaths.points_csv, { force: true });
    }
    report.check('mt_save_curation CSV destinations refuse symlink leaves', () => {
      assert(linkedCsvSave?.isError === true, 'a curated CSV was written through a symlink');
      assert(danglingCsvSave?.isError === true, 'a curated CSV was written through a dangling symlink');
      assert(textOf(linkedCsvSave).includes('symbolic link'), 'the linked-leaf refusal does not identify the symlink');
      assert(textOf(danglingCsvSave).includes('symbolic link'), 'the dangling-leaf refusal does not identify the symlink');
      assert(readFileSync(symlinkGuard).equals(symlinkGuardBytes), 'the symlink target was modified');
      assert(!existsSync(danglingTarget), 'writing through the dangling link created its target');
      return 'ordinary and dangling CSV symlinks refused; both targets untouched';
    });

    const payloads = {
      curation: JSON.stringify({
        schema: 'mtrack.curation.v1',
        mtrack_version: '0.1.0',
        created_at: '2026-07-25T00:00:00Z',
        curator: 'doctor',
        source_result: {
          filename: 'doctor.tif',
          sha256: null,
          result_id: null,
          generated_at: null,
          n_tracks: 0,
        },
        operations: [],
        track_status: {},
        // The viewer writes this boolean on every save; it must be accepted.
        summary: { n_operations: 0, source_resolution_groundtruth_eligible: true },
      }, null, 2) + '\n',
      groundtruth: JSON.stringify({
        schema: 'mtrack.groundtruth.v1',
        source: {
          filename: 'doctor.tif',
          path: null,
          sha256: null,
          n_frames: 1,
          height_px: 8,
          width_px: 8,
          dtype: 'float32',
          channel: 0,
          pixel_size_um: 0.1,
          frame_interval_s: 1,
          calibration_source: 'user',
        },
        seed: null,
        gt_position: 'as_recorded',
        coverage: null,
        provenance: { kind: 'manual_curation', curation: null },
        tracks: [],
      }, null, 2) + '\n',
      tracks_table_csv: [
        'track_id,start_frame,end_frame,n_points,n_gaps,duration_s,displacement_um,path_length_um,straightness,mean_path_speed_um_min,path_speed_sd_um_min,direction_rad,msd_alpha,path_speed_qc_status,track_review_status,growth_rate_status',
        '1,0,2,3,0,2,0.5,0.6,0.8,15,1,0.2,1.1,eligible,unreviewed,usable',
        '',
      ].join('\n'),
      tracks_csv: [
        'track_id,start_frame,end_frame,n_points,n_gaps,duration_s,displacement_um,path_length_um,straightness,mean_path_speed_um_min,path_speed_sd_um_min,direction_rad,msd_alpha,status,path_speed_qc_status,track_review_status,growth_rate_status',
        '1,0,2,3,0,2,0.5,0.6,0.8,15,1,0.2,1.1,verified,eligible,verified,usable',
        '',
      ].join('\n'),
      points_csv: [
        'track_id,frame,t_s,y_px,x_px,y_um,x_um,gap,intensity,snr,status',
        '1,0,0,1.25,2.5,0.125,0.25,False,20,5,verified',
        '',
      ].join('\n'),
    };
    const savedExports = {};
    for (const kind of ['curation', 'groundtruth', 'tracks_table_csv', 'tracks_csv', 'points_csv']) {
      savedExports[kind] = await client.request('tools/call', {
        name: 'mt_save_curation',
        arguments: { bundle_id: saveBundleId, kind, text: payloads[kind] },
      });
    }
    report.check('mt_save_curation writes five derived exports beside the source', () => {
      assert(!saveViewed?.isError, `the source view failed: ${textOf(saveViewed).slice(0, 300)}`);
      for (const kind of ['curation', 'groundtruth', 'tracks_table_csv', 'tracks_csv', 'points_csv']) {
        const response = savedExports[kind];
        assert(!response?.isError, `${kind} save failed: ${textOf(response).slice(0, 300)}`);
        const structured = response?.structuredContent;
        assert(structured?.schema === 'mtrack.mcp.save.v1', `${kind} returned schema ${structured?.schema}`);
        assert(structured?.kind === kind, `${kind} returned kind ${structured?.kind}`);
        assert(structured?.bundleId === saveBundleId, `${kind} returned a different bundle id`);
        assert(structured?.path === savePaths[kind], `${kind} wrote ${structured?.path}, expected ${savePaths[kind]}`);
        const expectedBytes = Buffer.byteLength(payloads[kind], 'utf8');
        assert(structured?.bytes === expectedBytes, `${kind} reported ${structured?.bytes} bytes, expected ${expectedBytes}`);
        assert(structured?.replaced === false, `${kind} claimed the first save replaced a file`);
        assert(
          readFileSync(savePaths[kind]).equals(Buffer.from(payloads[kind], 'utf8')),
          `${kind} bytes on disk differ from the supplied text`,
        );
        assert(textOf(response).includes(savePaths[kind]), `${kind} text did not tell the model where it was saved`);
      }
      return 'five fixed suffixes, exact UTF-8 bytes, structured paths/counts, first-save replaced=false';
    });

    const scopedHeader = 'track_id,start_frame,end_frame,n_points,n_gaps,duration_s,displacement_um,path_length_um,straightness,mean_path_speed_um_min,path_speed_sd_um_min,direction_rad,msd_alpha,status,path_speed_qc_status,track_review_status,growth_rate_status,export_scope';
    const scopedTracks = scope => `${scopedHeader}\n1,0,2,3,0,2,0.5,0.6,0.8,15,1,0.2,1.1,verified,eligible,verified,usable,${scope}\n`;
    const scopedPaths = {
      all: join(saveCanonicalDirectory, 'doctor-run.viewer.tracks.all.csv'),
      marked: join(saveCanonicalDirectory, 'doctor-run.viewer.tracks.marked.csv'),
    };
    const scopedAll = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: { bundle_id: saveBundleId, kind: 'tracks_csv', scope: 'all', text: scopedTracks('all') },
    });
    const scopedMarked = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: { bundle_id: saveBundleId, kind: 'tracks_csv', scope: 'marked', text: scopedTracks('marked') },
    });
    const mislabelled = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: { bundle_id: saveBundleId, kind: 'tracks_csv', scope: 'all', text: scopedTracks('marked') },
    });
    report.check('mt_save_curation keeps a scoped subset away from the all-tracks table', () => {
      assert(!scopedAll?.isError, `scoped all save failed: ${textOf(scopedAll).slice(0, 300)}`);
      assert(!scopedMarked?.isError, `scoped marked save failed: ${textOf(scopedMarked).slice(0, 300)}`);
      assert(scopedAll?.structuredContent?.path === scopedPaths.all, `all-tracks save wrote ${scopedAll?.structuredContent?.path}`);
      assert(scopedMarked?.structuredContent?.path === scopedPaths.marked, `marked save wrote ${scopedMarked?.structuredContent?.path}`);
      assert(scopedMarked?.structuredContent?.scope === 'marked', 'the save result does not echo its scope');
      assert(mislabelled?.isError === true, 'rows marked "marked" were accepted under scope all');
      assert(
        readFileSync(scopedPaths.all).equals(Buffer.from(scopedTracks('all'), 'utf8')),
        'a subset save changed the all-tracks file',
      );
      assert(
        readFileSync(savePaths.tracks_csv).equals(Buffer.from(payloads.tracks_csv, 'utf8')),
        'a scoped save changed the legacy curated tracks file',
      );
      return 'tracks.all.csv and tracks.marked.csv are separate leaves; mislabelled rows refused; legacy file untouched';
    });

    const replacementCuration = JSON.stringify({
      schema: 'mtrack.curation.v1',
      mtrack_version: '0.1.0',
      created_at: '2026-07-25T00:00:01Z',
      curator: 'doctor-second-save',
      source_result: {
        filename: 'doctor.tif',
        sha256: null,
        result_id: null,
        generated_at: null,
        n_tracks: 0,
      },
      operations: [],
      track_status: {},
      summary: {},
    }) + '\n';
    const replacedCuration = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: { bundle_id: saveBundleId, kind: 'curation', text: replacementCuration },
    });
    report.check('mt_save_curation second save atomically replaces the file', () => {
      assert(!replacedCuration?.isError, `second save failed: ${textOf(replacedCuration).slice(0, 300)}`);
      assert(replacedCuration?.structuredContent?.path === savePaths.curation, 'second save changed its derived path');
      assert(replacedCuration?.structuredContent?.replaced === true, 'second save did not report replacement');
      assert(
        readFileSync(savePaths.curation).equals(Buffer.from(replacementCuration, 'utf8')),
        'second save did not replace the first bytes',
      );
      return 'policy is replace: same derived leaf, replaced=true, second bytes present';
    });

    const staleSave = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: 'e'.repeat(64),
        kind: 'curation',
        text: payloads.curation,
      },
    });
    report.check('mt_save_curation refuses an unknown or expired bundle id', () => {
      assert(staleSave?.isError === true, 'an unknown bundle id was accepted for saving');
      const text = textOf(staleSave);
      assert(text.includes('expired') || text.includes('evicted'), `the refusal does not explain the stale handle: ${text.slice(0, 240)}`);
      assert(text.includes('mt_view again'), `the refusal has no recovery instruction: ${text.slice(0, 240)}`);
      return 'refused with expired/evicted explanation and mt_view recovery';
    });

    const inlineDocument = JSON.parse(readFileSync(BUNDLE_FIXTURE, 'utf8'));
    inlineDocument.result.params.viewer = {
      movie_embedded: true,
      frame_stride: 1,
      frames_remapped: false,
      n_source_frames: inlineDocument.result.source.n_frames,
      n_encoded_frames: inlineDocument.result.source.n_frames,
      doctor_save_case: 'inline-content',
    };
    const inlineViewed = await client.request('tools/call', {
      name: 'mt_open_movie',
      arguments: {
        filename: 'inline-doctor.viewer.json',
        content: JSON.stringify(inlineDocument),
      },
    });
    const inlineSave = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: inlineViewed?.structuredContent?.bundle?.id ?? '0'.repeat(64),
        kind: 'curation',
        text: payloads.curation,
      },
    });
    report.check('mt_save_curation refuses an inline-content bundle', () => {
      assert(!inlineViewed?.isError, `inline document did not open: ${textOf(inlineViewed).slice(0, 240)}`);
      assert(inlineSave?.isError === true, 'an inline-content bundle was given a destination');
      const text = textOf(inlineSave);
      assert(text.includes('inline content'), `the refusal does not identify inline content: ${text.slice(0, 240)}`);
      assert(text.includes('mt_view with a result path'), `the refusal has no path-backed recovery: ${text.slice(0, 240)}`);
      return 'refused because no source file exists; path-backed mt_view recovery given';
    });

    const ambiguousDocument = JSON.parse(readFileSync(BUNDLE_FIXTURE, 'utf8'));
    ambiguousDocument.result.params.viewer = {
      movie_embedded: true,
      frame_stride: 1,
      frames_remapped: false,
      n_source_frames: ambiguousDocument.result.source.n_frames,
      n_encoded_frames: ambiguousDocument.result.source.n_frames,
      doctor_save_case: 'ambiguous-identical-bytes',
    };
    const ambiguousDirectoryA = join(saveScratch, 'ambiguous-a');
    const ambiguousDirectoryB = join(saveScratch, 'ambiguous-b');
    mkdirSync(ambiguousDirectoryA, { recursive: true });
    mkdirSync(ambiguousDirectoryB, { recursive: true });
    const ambiguousPathA = join(ambiguousDirectoryA, 'same.viewer.json');
    const ambiguousPathB = join(ambiguousDirectoryB, 'same.viewer.json');
    const ambiguousText = JSON.stringify(ambiguousDocument);
    writeFileSync(ambiguousPathA, ambiguousText);
    writeFileSync(ambiguousPathB, ambiguousText);
    const ambiguousViewA = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: ambiguousPathA },
    });
    const ambiguousViewB = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: ambiguousPathB },
    });
    const ambiguousHandleA = ambiguousViewA?.structuredContent?.bundle;
    const ambiguousHandleB = ambiguousViewB?.structuredContent?.bundle;
    const ambiguousSave = await client.request('tools/call', {
      name: 'mt_save_curation',
      arguments: {
        bundle_id: ambiguousHandleA?.id ?? '0'.repeat(64),
        kind: 'curation',
        text: payloads.curation,
      },
    });
    report.check('mt_save_curation refuses byte-identical bundles from different files', () => {
      assert(!ambiguousViewA?.isError && !ambiguousViewB?.isError, 'one of the two identical source files did not open');
      assert(ambiguousHandleA?.id === ambiguousHandleB?.id, 'byte-identical bundles did not share a content handle');
      assert(ambiguousSave?.isError === true, 'the ambiguous handle picked a destination');
      const text = textOf(ambiguousSave);
      assert(text.includes('ambiguous'), `the refusal does not identify ambiguity: ${text.slice(0, 240)}`);
      assert(text.includes('more than one file'), `the refusal does not name the cause: ${text.slice(0, 240)}`);
      assert(!existsSync(join(ambiguousDirectoryA, 'same.viewer.curation.json')), 'ambiguity wrote beside the first source');
      assert(!existsSync(join(ambiguousDirectoryB, 'same.viewer.curation.json')), 'ambiguity wrote beside the second source');
      return 'same handle from two source directories refused; neither candidate leaf written';
    });

    const datasetCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: {
        tags: ['microtubule', 'eb-comet'],
        tier: 'permissive',
        status: 'verified',
        limit: 3,
      },
    });
    report.check('mt_dataset_catalog filters and paginates registry metadata', () => {
      assert(!datasetCatalog?.isError,
        `mt_dataset_catalog returned an error: ${textOf(datasetCatalog).slice(0, 400)}`);
      const structured = datasetCatalog?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.dataset-catalog.v1',
        `catalog schema is ${structured?.schema}`);
      assert(structured?.registrySchema === 'mtrack.datasets.v1',
        `registry schema is ${structured?.registrySchema}`);
      assert(structured?.totalDatasets === 18,
        `catalog contains ${structured?.totalDatasets} entries, expected 18`);
      assert(structured?.returnedDatasets === 3 && structured?.datasets?.length === 3,
        `catalog returned ${structured?.returnedDatasets} entries`);
      assert(structured?.matchedDatasets > structured?.returnedDatasets,
        'the test filters no longer exercise pagination');
      assert(structured?.nextOffset === 3,
        `catalog nextOffset is ${structured?.nextOffset}, expected 3`);
      for (const entry of structured.datasets) {
        assert(entry.assay.tags.includes('microtubule') && entry.assay.tags.includes('eb-comet'),
          `${entry.id} does not satisfy the all-tag filter`);
        assert(entry.licence.tier === 'permissive' && entry.access.registryStatus === 'verified',
          `${entry.id} does not satisfy the tier/status filter`);
        assert(entry.workflow.derivedFrom === 'registry.exercises and registry.notes',
          `${entry.id} hides where workflow guidance came from`);
        assert(textOf(datasetCatalog).includes(entry.id),
          `catalog primary text omits ${entry.id}`);
      }
      return `${structured.matchedDatasets} matches; first 3 returned; nextOffset 3; exact metadata filters preserved`;
    });

    const fullDatasetCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: { limit: 20 },
    });
    report.check('mt_dataset_catalog projects every packaged registry entry', () => {
      assert(!fullDatasetCatalog?.isError,
        `full catalog lookup failed: ${textOf(fullDatasetCatalog).slice(0, 400)}`);
      const structured = fullDatasetCatalog?.structuredContent;
      assert(structured?.matchedDatasets === 18
        && structured.returnedDatasets === 18
        && structured.datasets?.length === 18,
      `full catalog returned ${structured?.returnedDatasets} of ${structured?.matchedDatasets}`);
      assert(structured?.nextOffset === null,
        `full catalog advertises an unexpected nextOffset ${structured?.nextOffset}`);
      const ids = structured.datasets.map(entry => entry.id);
      assert(new Set(ids).size === ids.length, 'full catalog contains duplicate dataset ids');
      assert(structured.datasets.every(entry => entry.workflow.derivedFrom
        === 'registry.exercises and registry.notes'),
      'a catalog entry contains inferred workflow guidance');
      return 'all 18 entries projected through the bounded output schema; unique ids; no next page';
    });

    const referenceCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: { query: 'zenodo-14043236-eb1-test', limit: 1 },
    });
    report.check('mt_dataset_catalog distinguishes tool output from declared ground truth', () => {
      assert(!referenceCatalog?.isError,
        `reference catalog lookup failed: ${textOf(referenceCatalog).slice(0, 300)}`);
      const entry = referenceCatalog?.structuredContent?.datasets?.[0];
      assert(entry?.id === 'zenodo-14043236-eb1-test',
        `reference lookup returned ${entry?.id}`);
      assert(entry?.reference?.status === 'present'
        && entry.reference.kind === 'trackmate-xml'
        && entry.reference.declaredTrueGroundTruth === false,
      'TrackMate output was promoted to declared true ground truth');
      assert(entry?.calibration?.completeness === 'none',
        'the EB1 reference acquired invented calibration');
      assert(entry?.source?.sha256 === '1392e1bba3d81638fa98b70aaf7e067c682f98c6f795e9b86cf5a2ba9677c970',
        'the EB1 archive digest was not preserved');
      assert(entry?.acquisition?.nFrames === 34
        && JSON.stringify(entry.acquisition.shapeYx) === JSON.stringify([352, 288])
        && entry.acquisition.dtype === 'uint8',
      'the EB1 acquisition dimensions or dtype were not preserved');
      assert(entry?.access?.fetchPolicy === 'requires-explicit-opt-in',
        'the noncommercial EB1 reference must require an explicit licence opt-in');
      return 'TrackMate reference present; not declared truth; digest and acquisition metadata preserved; no calibration; explicit licence opt-in required';
    });

    const apoptoticCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: { query: DEMO_CALIBRATED_STRESS_DATASET, limit: 1 },
    });
    report.check('mt_dataset_catalog preserves the calibrated apoptotic demo source identity', () => {
      assert(!apoptoticCatalog?.isError,
        `apoptotic catalog lookup failed: ${textOf(apoptoticCatalog).slice(0, 300)}`);
      const entry = apoptoticCatalog?.structuredContent?.datasets?.[0];
      assert(entry?.id === DEMO_CALIBRATED_STRESS_DATASET,
        `apoptotic lookup returned ${entry?.id}`);
      assert(entry?.source?.sha256
        === '256419a8a2336a8210c96eb269f35072ee350a2066a0812ab350a91e3b1f1722',
      'the apoptotic TIFF digest was not preserved');
      assert(entry?.source?.verifiedOn === '2026-07-31',
        `the apoptotic source verification date is ${entry?.source?.verifiedOn}`);
      assert(entry?.acquisition?.nFrames === 167
        && JSON.stringify(entry.acquisition.shapeYx) === JSON.stringify([650, 650])
        && entry.acquisition.dtype === 'uint8',
      'the apoptotic acquisition dimensions, frame count, or dtype were not preserved');
      assert(entry?.calibration?.completeness === 'both'
        && entry.calibration.pixelSizeUm === 0.043
        && entry.calibration.frameIntervalS === 2
        && entry.calibration.source === 'deposit-prose',
      'the apoptotic calibration was changed or lost');
      assert(entry?.access?.fetchPolicy === 'fetchable-by-default'
        && entry.access.mayRedistribute === true,
      'the CC-BY apoptotic demo has the wrong access policy');
      return '167x650x650 uint8; source digest pinned; registry calibration 0.043 um/px and 2 s/frame recorded; permissive access';
    });

    const truthCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: { query: 'zenodo-14043236-isbi-mt-snr7-low', limit: 1 },
    });
    report.check('mt_dataset_catalog preserves declared truth and access limits', () => {
      assert(!truthCatalog?.isError,
        `truth catalog lookup failed: ${textOf(truthCatalog).slice(0, 300)}`);
      const entry = truthCatalog?.structuredContent?.datasets?.[0];
      assert(entry?.reference?.kind === 'isbi-xml'
        && entry.reference.declaredTrueGroundTruth === true,
      'the ISBI registry truth tag was lost');
      assert(entry?.licence?.tier === 'noncommercial'
        && entry.access.fetchPolicy === 'requires-explicit-opt-in'
        && entry.access.mayRedistribute === false,
      'the ISBI access restrictions were weakened');
      return 'ISBI truth declaration preserved; noncommercial opt-in and no redistribution preserved';
    });

    const deadCatalog = await client.request('tools/call', {
      name: 'mt_dataset_catalog',
      arguments: { status: 'dead', limit: 1 },
    });
    report.check('mt_dataset_catalog does not advertise dead sources as fetchable', () => {
      assert(!deadCatalog?.isError,
        `dead-source catalog lookup failed: ${textOf(deadCatalog).slice(0, 300)}`);
      const entry = deadCatalog?.structuredContent?.datasets?.[0];
      assert(entry?.access?.registryStatus === 'dead'
        && entry.access.fetchPolicy === 'unavailable',
      'the dead registry source was presented as fetchable');
      return 'dead registry source reported unavailable';
    });

    const demoMenu = await client.request('tools/call', {
      name: 'mt_demo_menu',
      arguments: {},
    });
    report.check('mt_demo menu states all four dataset limits', () => {
      assert(!demoMenu?.isError, `mt_demo_menu returned an error: ${textOf(demoMenu).slice(0, 400)}`);
      const structured = demoMenu?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.demo-menu.v1', `menu schema is ${structured?.schema}`);
      assert(structured?.defaultDatasetId === DEMO_DATASET,
        `menu default is ${structured?.defaultDatasetId}, expected ${DEMO_DATASET}`);
      const ids = structured?.datasets?.map(entry => entry.id);
      assert(JSON.stringify(ids) === JSON.stringify(DEMO_DATASETS),
        `menu ids are ${JSON.stringify(ids)}, expected ${JSON.stringify(DEMO_DATASETS)}`);
      const eb3 = structured.datasets[0];
      const cil = structured.datasets[1];
      const ssbd = structured.datasets[2];
      const apoptotic = structured.datasets[3];
      assert(eb3.capability.quantitativeGrowthRatesTrustworthy === false,
        'the coarse EB3 menu entry calls growth rates trustworthy');
      assert(cil.pixelSizeUm === null && cil.capability.level === 'pixel-units-only',
        'the CIL menu entry fabricates a pixel size or omits its pixel-unit limit');
      assert(ssbd.licenceTier === 'noncommercial' && ssbd.arguments.allow_noncommercial === true,
        'the SSBD menu entry omits its single non-commercial opt-in');
      assert(ssbd.capability.quantitativeGrowthRatesTrustworthy === false,
        'the SSBD entry promotes an exploratory result to a trustworthy growth-rate result');
      assert(apoptotic.id === DEMO_CALIBRATED_STRESS_DATASET
        && apoptotic.licenceTier === 'permissive'
        && apoptotic.arguments.allow_noncommercial === false,
      'the calibrated apoptotic demo has the wrong id or licence arguments');
      assert(apoptotic.pixelSizeUm === 0.043
        && apoptotic.frameIntervalS === 2
        && apoptotic.capability.level === 'calibrated-exploratory'
        && apoptotic.capability.quantitativeGrowthRatesTrustworthy === false,
      'the calibrated apoptotic demo has stale calibration or capability labels');
      for (const code of ['many_short_tracks', 'low_snr', 'noise_dominated_tracking']) {
        assert(apoptotic.capability.primarySummary.includes(code),
          `the apoptotic capability text omits observed QC failure ${code}`);
      }
      assert(apoptotic.capability.canSupport.some(value => value.includes('manual curation')),
        'the apoptotic capability omits its manual-curation use');
      assert(apoptotic.capability.cannotSupport.some(value => value.includes('accuracy claim'))
        && apoptotic.capability.cannotSupport.some(value => value.includes('apoptosis')),
      'the apoptotic capability omits its accuracy or biological-conclusion limit');
      const text = textOf(demoMenu);
      for (const id of DEMO_DATASETS) assert(text.includes(id), `primary menu text omits ${id}`);
      assert(structured.startWith?.tool === 'mt_synth' && text.startsWith('Start here: call mt_synth'),
        'the menu does not offer the simulated movie with a known answer first');
      for (const entry of structured.datasets) {
        assert(entry.capability.primarySummary.includes('cannot give a growth rate'),
          `${entry.id} is not presented as a movie whose demo run gives no growth rate`);
      }
      return 'mt_synth offered first; EB3 qualitative-only; CIL pixel-units-only; SSBD exploratory noncommercial opt-in; apoptotic EB3 calibrated, its three observed flags named; each real movie says why it gives no rate; default unchanged';
    });

    if (options.liveDemos) {
    const firstDemo = await client.request('tools/call', {
      name: 'mt_demo',
      arguments: { max_frames: DEMO_DOCTOR_FRAMES, timeout_ms: TRACK_TIMEOUT_MS },
    }, TRACK_TIMEOUT_MS + 15_000);
    const firstDemoHandle = firstDemo?.structuredContent?.bundle;
    const demoParts = [];
    let demoChunkError = null;
    if (firstDemoHandle) {
      for (let index = 0; index < firstDemoHandle.nChunks; index += 1) {
        const chunk = await client.request('tools/call', {
          name: 'mt_viewer_chunk',
          arguments: { bundle_id: firstDemoHandle.id, index },
        });
        if (chunk?.isError || chunk?.structuredContent?.schema !== 'mtrack.mcp.chunk.v1') {
          demoChunkError = `chunk ${index} failed: ${textOf(chunk).slice(0, 200)}`;
          break;
        }
        demoParts.push(Buffer.from(chunk.structuredContent.data, 'base64'));
      }
    }

    checkReadyDemo(
      report,
      'mt_demo returns a usable viewer bundle',
      firstDemo,
      DEMO_DATASET,
      'verified delivery and bundle integrity, dataset/calibration/result provenance, tracked frames, imagery, saved output, and viewer request were not verified',
      () => {
      assert(!firstDemo?.isError, `mt_demo returned an error: ${textOf(firstDemo).slice(0, 400)}`);
      const structured = firstDemo?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.demo.v1', `unexpected schema ${structured?.schema}`);
      assert(structured?.status === 'ready', `status ${structured?.status}: ${textOf(firstDemo).slice(0, 300)}`);
      assert(structured?.delivery === 'live-app-request', 'the result does not state the app-request delivery boundary');
      assert(structured?.visibleMountConfirmed === false, 'the demo overstates visible mounting');
      assert(structured?.dataset?.id === DEMO_DATASET, `the demo used ${structured?.dataset?.id}`);
      assert(structured?.dataset?.doi === '10.5281/zenodo.4501412', 'the demo dropped the DOI');
      assert(structured?.dataset?.licence === 'CC-BY-4.0', 'the demo dropped the licence');
      assert(structured?.dataset?.licenceTier === 'permissive', 'the default demo is not reported as permissive');
      assert(typeof structured?.dataset?.attribution === 'string' && structured.dataset.attribution.includes('Zenodo 4501412'),
        'the demo dropped the registry attribution/provenance');
      assert(structured?.calibration?.source === 'metadata',
        `calibration source is ${structured?.calibration?.source}, expected metadata`);
      assert(Math.abs(structured.calibration.pixelSizeUm - 0.26666673777779676) < 1e-12,
        `pixel size is ${structured.calibration.pixelSizeUm}`);
      assert(Math.abs(structured.calibration.frameIntervalS - 10.000061988830566) < 1e-12,
        `frame interval is ${structured.calibration.frameIntervalS}`);
      assert(structured?.capability?.quantitativeGrowthRatesTrustworthy === false,
        'the coarse default incorrectly labels its growth rates trustworthy');
      assert(['verified-hit', 'downloaded', 'invalid'].includes(structured?.cache?.movie),
        `movie cache state is ${structured?.cache?.movie}`);
      assert(['verified-hit', 'computed', 'invalid'].includes(structured?.cache?.result),
        `result cache state is ${structured?.cache?.result}`);
      assert(structured?.document?.source?.nFrames === DEMO_DOCTOR_FRAMES,
        `tracked ${structured?.document?.source?.nFrames} frames, expected ${DEMO_DOCTOR_FRAMES}`);
      assert(firstDemoHandle?.hasMovie === true, 'the demo bundle has no movie');
      assert(firstDemoHandle?.movieFrames === DEMO_DOCTOR_FRAMES,
        `the bundle carries ${firstDemoHandle?.movieFrames} frames`);
      assert(!demoChunkError, demoChunkError ?? '');
      const assembled = Buffer.concat(demoParts);
      assert(assembled.byteLength === firstDemoHandle.bytes,
        `reassembled ${assembled.byteLength} bytes, expected ${firstDemoHandle.bytes}`);
      assert(createHash('sha256').update(assembled).digest('hex') === firstDemoHandle.sha256,
        'the demo bundle does not match its handle SHA-256');
      const parsed = JSON.parse(assembled.toString('utf8'));
      assert(parsed.schema === 'mtrack.viewer.v1', 'the demo handle does not transport a viewer bundle');
      assert(typeof parsed.movie?.sheets?.[0] === 'string', 'the transported demo bundle has no imagery');
      const saved = JSON.parse(readFileSync(structured.outputPath, 'utf8'));
      assert(saved.params?.demo?.dataset_id === DEMO_DATASET, 'the cached scientific result dropped dataset provenance');
      assert(saved.params?.demo?.licence === 'CC-BY-4.0', 'the cached scientific result dropped the dataset licence');
      assert(saved.params?.demo?.max_frames === DEMO_DOCTOR_FRAMES, 'the cached scientific result dropped max_frames');
      const link = firstDemo?.content?.find(item => item?.type === 'resource_link');
      assert(link?.uri === VIEWER_URI, 'the demo produced a bundle but did not request the viewer');
      return `${structured.cache.movie}/${structured.cache.result}, ${firstDemoHandle.movieFrames} frames, ${firstDemoHandle.nChunks} chunks reassembled, ${structured.durationMs} ms`;
      },
    );

    report.check('mt_demo coarse-sampling caveat is primary text', () => {
      const text = textOf(firstDemo);
      const offline = isOfflineDemoMiss(firstDemo, DEMO_DATASET);
      // A ready demo opens with its growth-rate status; an offline miss with its capability.
      assert(offline ? text.startsWith('PRIMARY INTERPRETATION:') : /^Growth rate (withheld|not measured)/u.test(text),
        'the response does not lead with its growth-rate status or scientific capability');
      // A ready demo's line 1 withholds the rate; the dataset's own account of why is its capability.
      const account = offline ? text : firstDemo?.structuredContent?.capability?.primarySummary ?? '';
      assert(account.includes('At about 10 s per frame a comet growing at 20 µm/min moves about 12.5 px between frames'),
        `the coarse-sampling caveat is missing: ${account.slice(0, 320)}`);
      assert(offline ? text.includes('cannot give a growth rate') : /^Growth rate withheld/u.test(text),
        `the primary text does not withhold the rate claim: ${text.slice(0, 320)}`);
      // At most 60 words above the files (lib/reply-budget.mjs).
      const aboveFiles = wordsAboveFiles(text);
      assert(offline || aboveFiles <= ABOVE_FILES_LIMIT, `mt_demo says ${aboveFiles} words above its files`);
      const operationalMarker = offline
        ? 'Cache observed at call start:'
        : 'Next: Open the viewer file below with mt_export_viewer.';
      assert(text.includes(operationalMarker),
        `the response has no operational status after its capability text: ${text.slice(0, 320)}`);
      assert(text.indexOf('not trustworthy') < text.indexOf(operationalMarker),
        'the coarse-sampling caveat appears only after the operational summary');
      return offline ? '10 s/frame and untrustworthy quantitative rate stated before the operational result'
        : 'line 1 withholds the rate; the capability gives 12.5 px between 10 s frames';
    });

    // Claude Science's Python `host.mcp` call returns the joined text content. Read the
    // path from the demo text and pass it to `mt_view` to verify that the two tools
    // compose.
    const demoAdvertisedPath = textOf(firstDemo).split('\nFiles\n')[1]?.split('\n').find(path => path.endsWith('viewer.json'));
    const demoChained = demoAdvertisedPath === undefined
      ? null
      : await client.request('tools/call', {
        name: 'mt_view',
        arguments: { result_path: demoAdvertisedPath },
      });
    checkReadyDemo(
      report,
      'mt_demo hands back a usable path in its text, not only in structuredContent',
      firstDemo,
      DEMO_DATASET,
      'text-only chaining from host.mcp was not verified',
      () => {
      const text = textOf(firstDemo);
      const structured = firstDemo?.structuredContent;
      assert(typeof structured?.outputPath === 'string' && text.includes(structured.outputPath),
        'the demo text does not name the result document path, so a host.mcp caller cannot reach it');
      assert(typeof structured?.viewerBundlePath === 'string' && text.includes(structured.viewerBundlePath),
        'the demo text does not name the viewer bundle path, so a host.mcp caller cannot reach it');
      assert(demoAdvertisedPath !== undefined,
        'the demo text does not list its viewer bundle under Files, so the tool does not chain');
      assert(demoAdvertisedPath === structured.viewerBundlePath,
        `the demo advertises ${demoAdvertisedPath}, which is not the viewer bundle this run produced`);
      assert(!demoChained?.isError,
        `mt_view refused the path the demo advertised: ${textOf(demoChained).slice(0, 300)}`);
      assert(demoChained?.structuredContent?.schema === 'mtrack.mcp.view.v1',
        `chaining into mt_view returned schema ${demoChained?.structuredContent?.schema}`);
      assert(demoChained?.structuredContent?.bundle?.hasMovie === true,
        'the advertised path loaded, but without the frames the demo said it carries');
      return 'both paths in the primary text; the advertised bundle path was taken from the text and accepted by mt_view';
      },
    );

    const secondDemo = await client.request('tools/call', {
      name: 'mt_demo',
      arguments: { max_frames: DEMO_DOCTOR_FRAMES, timeout_ms: TRACK_TIMEOUT_MS },
    }, TRACK_TIMEOUT_MS + 15_000);
    checkReadyDemo(
      report,
      'mt_demo second call uses the verified result cache',
      secondDemo,
      DEMO_DATASET,
      'verified result-cache reuse, absence of repeated tracking, bundle identity, and the provenance-check note were not verified',
      () => {
      assert(!secondDemo?.isError, `second mt_demo returned an error: ${textOf(secondDemo).slice(0, 300)}`);
      const structured = secondDemo?.structuredContent;
      assert(structured?.status === 'ready', `second status is ${structured?.status}`);
      assert(structured?.cache?.result === 'verified-hit',
        `second result cache state is ${structured?.cache?.result}, expected verified-hit`);
      assert(structured?.trackingDurationMs === undefined,
        `the cached call reports a ${structured?.trackingDurationMs} ms tracking run that should not have happened`);
      assert(structured?.bundle?.id === firstDemoHandle?.id,
        'the cached call registered different viewer bytes for the same result');
      assert(structured?.notes?.some(entry => entry.includes('provenance-checked')),
        'the cached call does not say what was verified');
      return `verified-hit, ${structured.durationMs} ms, same bundle ${structured.bundle.id.slice(0, 12)}…`;
      },
    );

    const refusedDemo = await client.request('tools/call', {
      name: 'mt_demo',
      arguments: {
        dataset_id: DEMO_NONCOMMERCIAL_DATASET,
        max_frames: 1,
        timeout_ms: 10_000,
      },
    });
    report.check('mt_demo noncommercial demo refuses without opt-in and names the flag', () => {
      assert(refusedDemo?.isError === true, 'the non-commercial demo was accepted without opt-in');
      const refusedText = textOf(refusedDemo);
      assert(refusedText.includes('CC BY-NC'),
        `the refusal does not name the conservative licence: ${refusedText.slice(0, 320)}`);
      assert(refusedText.includes('allow_noncommercial=true'),
        `the refusal does not name the exact mt_demo flag: ${refusedText.slice(0, 320)}`);
      assert(refusedText.includes('Dataset-layer refusal:'),
        `the refusal does not prove it came from the dataset gate: ${refusedText.slice(0, 320)}`);
      return 'dataset-layer refusal names allow_noncommercial=true and the commit/redistribution rule';
    });

    report.pass(
      'doctor never opts into noncommercial data',
      'allow_noncommercial=true is not present in any doctor call path; only the refusal is tested',
    );

    const unknownPixelDemo = await client.request('tools/call', {
      name: 'mt_demo',
      arguments: {
        dataset_id: DEMO_UNKNOWN_PIXEL_DATASET,
        max_frames: DEMO_DOCTOR_FRAMES,
        timeout_ms: TRACK_TIMEOUT_MS,
      },
    }, TRACK_TIMEOUT_MS + 15_000);
    checkReadyDemo(
      report,
      'mt_demo unknown-pixel demo withholds um/min findings',
      unknownPixelDemo,
      DEMO_UNKNOWN_PIXEL_DATASET,
      'null spatial calibration, px/min reporting, physical-summary withholding, and primary-text unit honesty were not verified',
      () => {
      assert(!unknownPixelDemo?.isError,
        `unknown-pixel demo failed: ${textOf(unknownPixelDemo).slice(0, 400)}`);
      const structured = unknownPixelDemo?.structuredContent;
      assert(structured?.status === 'ready', `unknown-pixel demo status is ${structured?.status}`);
      assert(structured?.calibration?.pixelSizeUm === null,
        `public pixel size is ${structured?.calibration?.pixelSizeUm}, expected null`);
      assert(structured?.document?.source?.pixelSizeUm === null,
        `projected source pixel size is ${structured?.document?.source?.pixelSizeUm}, expected null`);
      assert(structured?.reportedSpeed?.unit === 'px/min',
        `reported speed unit is ${structured?.reportedSpeed?.unit}, expected px/min`);
      const physicalSummaryKeys = Object.keys(structured?.document?.summary ?? {})
        .filter(key => key.includes('_um') || key.includes('per_um'));
      assert(physicalSummaryKeys.length === 0,
        `projected summary still exposes physical findings: ${physicalSummaryKeys.join(', ')}`);
      const text = textOf(unknownPixelDemo);
      // The rates lead, then the dataset's own account of the demo.
      assert(/^(Growth rate|Track speed)/u.test(text), 'unknown-pixel response does not lead with its growth-rate status');
      assert(text.includes('cannot give a growth rate in µm/min'),
        `primary text omits the pixel-unit rule: ${text.slice(0, 360)}`);
      assert(!/(?:median tracked path speed|growth rate):[^.\n]*(?:um|µm)\/min/iu.test(text),
        `primary text reports a micrometre speed as a finding: ${text.slice(0, 500)}`);
      assert(text.includes('px/min') || structured.reportedSpeed.value === null,
        'the response neither reports px/min nor explains that no speed was measurable');
      if (structured.reportedSpeed.value !== null) {
        assert(/it is not a growth rate/iu.test(text),
          'the uncalibrated path-speed headline does not say it is not growth');
      }
      // Flag codes stay in structuredContent; the words say what the missing pixel size means.
      for (const flag of structured?.document?.qc?.flags ?? []) {
        assert(!text.includes(flag.code), `the uncalibrated mt_demo text names QC code ${flag.code}`);
      }
      assert(text.includes('No pixel size recorded, so this demo cannot give a growth rate in µm/min.'),
        'the uncalibrated mt_demo text omits the units caveat');
      return `${DEMO_UNKNOWN_PIXEL_DATASET}: null pixel size, px/min result surface, physical summary keys withheld`;
      },
    );

    checkReadyDemo(
      report,
      'a no-plateau threshold cannot look like a clean measurement',
      unknownPixelDemo,
      DEMO_UNKNOWN_PIXEL_DATASET,
      'threshold provenance, no-knee fallback, plausible range and override caveat ordering, and preserved viewer delivery were not verified',
      () => {
      assert(!unknownPixelDemo?.isError,
        `no-plateau demo failed: ${textOf(unknownPixelDemo).slice(0, 400)}`);
      const structured = unknownPixelDemo?.structuredContent;
      const provenance = structured?.document?.thresholdProvenance;
      assert(provenance !== undefined,
        'the verified no-plateau cache lost threshold provenance and can be presented as a clean measurement');
      assert(provenance?.kneeFound === false,
        `the verified cache no longer exercises the no-knee path (kneeFound=${provenance?.kneeFound})`);
      assert(provenance?.source?.startsWith('static_background'),
        `the verified cache reports threshold source ${provenance?.source}, not the no-plateau fallback`);
      assert(typeof provenance?.thresholdSnr === 'number',
        'the no-plateau projection dropped the selected threshold');
      assert(Array.isArray(provenance?.plausibleRange) && provenance.plausibleRange.length === 2,
        'the no-plateau projection dropped its plausible range');
      assert(provenance?.overrideParameter === 'threshold_snr',
        `the projection names ${provenance?.overrideParameter}, not threshold_snr, as the override`);

      const selected = round3(provenance.thresholdSnr);
      const range = `${round3(provenance.plausibleRange[0])}–${round3(provenance.plausibleRange[1])}`;
      const text = textOf(unknownPixelDemo);
      const caveat = `The selected threshold_snr=${selected} is a starting point, not a clean measurement. Its plausible range is ${range}.`;
      assert(text.includes('THRESHOLD CAVEAT: Auto-selection found no plateau'),
        'the primary text presents a no-plateau threshold without the threshold caveat');
      assert(text.includes('NEVER FLATTENS'),
        'the primary text does not say that the detection-count curve never flattens');
      assert(text.includes(caveat),
        `the primary text does not label threshold ${selected} as a starting point with plausible range ${range}`);
      assert(text.includes('mt_track with threshold_snr=<value>'),
        'the primary text does not name the exact threshold_snr override');
      assert(text.indexOf('THRESHOLD CAVEAT:') < text.indexOf('Counts:'),
        'the threshold caveat appears only after the measurements');
      assert(structured?.bundle !== undefined,
        'surfacing the no-plateau caveat discarded the viewer bundle');
      const link = unknownPixelDemo?.content?.find(item => item?.type === 'resource_link');
      assert(link?.uri === VIEWER_URI,
        'surfacing the no-plateau caveat stopped the current viewer from being requested');
      return `${selected} starting point, plausible range ${range}, threshold_snr override named before counts; viewer preserved`;
      },
    );

    } else {
      report.pass(
        'live demo mutations',
        'not requested — default doctor made no demo fetch, cache, or non-commercial opt-in call (use --live-demos explicitly)',
      );
    }

    const viewed = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: RESULT_FIXTURE },
    });
    report.check('mt_view on the result fixture', () => {
      assert(!viewed?.isError, `mt_view returned an error: ${textOf(viewed).slice(0, 300)}`);
      const structured = viewed?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.view.v1', `result schema is ${structured?.schema}`);
      assert(structured?.delivery === 'live-app-request', 'the result does not state its delivery boundary');
      assert(structured?.visibleMountConfirmed === false, 'the result overstates visible mounting');
      assert(/^[a-f0-9]{64}$/u.test(structured?.runtimeBuildId ?? ''), 'the result carries no runtime build id');
      assert(structured?.document?.schema === 'mtrack.result.v1', 'the projected document lost its schema');
      assert(structured?.document?.counts?.nTracks === 3, `expected 3 tracks, got ${structured?.document?.counts?.nTracks}`);
      assert(structured?.document?.counts?.nSegments === 3, `expected 3 segments, got ${structured?.document?.counts?.nSegments}`);
      assert(structured?.document?.qc?.verdict === 'warn', `expected QC verdict warn, got ${structured?.document?.qc?.verdict}`);
      assert(structured?.document?.qc?.flags?.length === 2, `expected 2 QC flags, got ${structured?.document?.qc?.flags?.length}`);
      assert(structured?.document?.summary?.['growth_rate_um_min.mean'] === 15.035, 'the nested summary statistic was not flattened');
      assert(structured?.bundle?.hasMovie === false, 'a result document must not claim to carry imagery');
      assert(JSON.stringify(viewed).length < 200_000, 'the tool result is unexpectedly large for a bounded projection');
      const link = viewed?.content?.find(item => item?.type === 'resource_link' && item.uri === VIEWER_URI);
      assert(link?.mimeType === APP_MIME_TYPE, 'mt_view returned no viewer resource link');
      const text = textOf(viewed);
      // The fixture predates qc.trust, so the label comes from the flag levels
      // and the text says, once, that the file has no trust status.
      assert(structured?.document?.qc?.trust === null, 'a result without qc.trust was given a trust block');
      assert(/this result predates the usability checks, so read its quality flags before quoting it/u.test(text),
        'the text does not say the result predates the trust status');
      // Flag codes and the verdict stay in structuredContent.
      assert(!text.includes('many_short_tracks') && !text.includes('QC verdict'), 'the text names a flag code or the verdict');
      // The viewer reply gives the growth line only; a comet rate and its caveat are mt_summarize's.
      assert(!/Comet disappearance rate: \d/u.test(text), 'mt_view printed a comet rate');
      return `verdict warn in structuredContent (the fixture predates qc.trust), 2 flags, bundle ${structured.bundle.bytes} bytes in ${structured.bundle.nChunks} chunk(s)`;
    });

    const bundleViewed = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: BUNDLE_FIXTURE },
    });
    let handle = null;
    report.check('mt_view on the bundle fixture', () => {
      assert(!bundleViewed?.isError, `mt_view returned an error: ${textOf(bundleViewed).slice(0, 300)}`);
      handle = bundleViewed?.structuredContent?.bundle;
      assert(bundleViewed?.structuredContent?.document?.schema === 'mtrack.viewer.v1', 'the bundle schema was not preserved');
      assert(handle?.hasMovie === true, 'the bundle fixture carries a movie but hasMovie is false');
      assert(handle?.movieFrames === 8, `expected 8 movie frames, got ${handle?.movieFrames}`);
      assert(handle?.nChunks > 1, `expected the fixture to span several chunks at ${CHUNK_BYTES_UNDER_TEST} bytes, got ${handle?.nChunks}`);
      assert(!JSON.stringify(bundleViewed).includes('data:image/png;base64'), 'the sprite sheet leaked into the tool result');
      return `hasMovie true, ${handle.movieFrames} frames, ${handle.bytes} bytes, ${handle.nChunks} chunk(s)`;
    });

    if (handle) {
      const parts = [];
      let chunkError = null;
      for (let index = 0; index < handle.nChunks; index += 1) {
        const chunk = await client.request('tools/call', {
          name: 'mt_viewer_chunk',
          arguments: { bundle_id: handle.id, index },
        });
        if (chunk?.isError || chunk?.structuredContent?.schema !== 'mtrack.mcp.chunk.v1') {
          chunkError = `chunk ${index} failed: ${textOf(chunk).slice(0, 200)}`;
          break;
        }
        parts.push(Buffer.from(chunk.structuredContent.data, 'base64'));
      }
      report.check('mt_viewer_chunk round trip', () => {
        assert(!chunkError, chunkError ?? '');
        const assembled = Buffer.concat(parts);
        assert(assembled.byteLength === handle.bytes, `reassembled ${assembled.byteLength} bytes, expected ${handle.bytes}`);
        const digest = createHash('sha256').update(assembled).digest('hex');
        assert(digest === handle.sha256, 'the reassembled bundle does not match its declared SHA-256');
        const parsed = JSON.parse(assembled.toString('utf8'));
        assert(parsed.schema === 'mtrack.viewer.v1', 'the reassembled bundle is not a viewer document');
        assert(typeof parsed.movie?.sheets?.[0] === 'string', 'the reassembled bundle carries no sprite sheet');
        return `${handle.nChunks} chunk(s), ${assembled.byteLength} bytes, SHA-256 verified`;
      });

      const stale = await client.request('tools/call', {
        name: 'mt_viewer_chunk',
        arguments: { bundle_id: 'f'.repeat(64), index: 0 },
      });
      report.check('mt_viewer_chunk rejects a stale handle', () => {
        assert(stale?.isError === true, 'an unknown bundle id did not produce an error');
        assert(textOf(stale).includes('mt_view again'), 'the stale-handle error does not say how to recover');
        return 'actionable error returned';
      });
    }

    // The delivery path that does not require an MCP App to mount. Checked with
    // the bundle fixture so the exported page carries real imagery.
    const exported = await client.request('tools/call', {
      name: 'mt_export_viewer',
      arguments: { result_path: BUNDLE_FIXTURE, title: 'doctor export', output_filename: 'mtrack doctor/export.html' },
    });
    report.check('mt_export_viewer', () => {
      assert(!exported?.isError, `mt_export_viewer returned an error: ${textOf(exported).slice(0, 300)}`);
      const structured = exported?.structuredContent;
      assert(structured?.schema === 'mtrack.mcp.artifact.v1', `unexpected schema ${structured?.schema}`);
      assert(structured?.delivery === 'file', 'the page was not written to a file');
      assert(!exported?.content?.some(item => item?.type === 'resource'), 'the page came back inside the reply');
      assert(textOf(exported).includes(structured.outputPath), 'the reply does not name the page file');
      // The suggestion contains a space and a path separator; both must be neutralised.
      assert(basename(structured.outputPath) === 'mtrack-doctor-export.html', `filename was not sanitised: ${structured.outputPath}`);
      assert(/\d+ movie frames inside/u.test(textOf(exported)), 'the exported bundle fixture should carry imagery');
      const html = readFileSync(structured.outputPath, 'utf8');
      assert(Buffer.byteLength(html, 'utf8') === structured.bytes, `declared ${structured.bytes} bytes but wrote ${Buffer.byteLength(html, 'utf8')}`);

      // The page must be self-contained and must actually carry the data.
      const external = /(?:src|href)\s*=\s*["'](?!#|data:)(?:[a-z]+:)?\/\//iu.exec(html);
      assert(!external, `the exported page references an external host: ${external?.[0]}`);
      assert(html.includes('id="mtrack-root"'), 'the exported page has no viewer mount point');
      const slot = /<script type="application\/json" id="mtrack-bundle">([\s\S]*?)<\/script>/u.exec(html);
      assert(slot?.[1] && slot[1].length > 1000, 'the exported page has an empty data slot');
      const inlined = JSON.parse(slot[1]);
      assert(inlined.schema === 'mtrack.viewer.v1', 'the inlined document is not a viewer bundle');
      assert(typeof inlined.movie?.sheets?.[0] === 'string', 'the inlined bundle carries no sprite sheet');
      assert(!slot[1].includes('</script'), 'the inlined JSON was not escaped for a script element');
      assert(html.includes('doctor export'), 'the requested title did not reach the page');
      return `${basename(structured.outputPath)}, ${structured.bytes} bytes, self-contained, bundle inlined and re-parsed`;
    });

    const summarized = await client.request('tools/call', {
      name: 'mt_summarize',
      arguments: { result_path: RESULT_FIXTURE },
    });
    report.check('mt_summarize', () => {
      assert(!summarized?.isError, `mt_summarize returned an error: ${textOf(summarized).slice(0, 300)}`);
      assert(summarized?.structuredContent?.schema === 'mtrack.mcp.summary.v1', 'unexpected summary schema');
      assert(!summarized?.content?.some(item => item?.type === 'resource_link'), 'mt_summarize must not open any UI');
      const text = textOf(summarized);
      // Flag codes stay in structuredContent; the words carry what each means for a number.
      for (const flag of summarized.structuredContent.document.qc.flags) assert(!text.includes(flag.code), `${flag.code} is in the text`);
      // The same two claims the freshly-tracked check makes, made here for the
      // price of reading a file. Until the fixture matched real comet output, only
      // the expensive path could prove them — which is how a dropped bracket and a
      // caveat that never fired both stayed green. The expected string is built
      // from the fixture's own numbers rather than pasted in, so regenerating the
      // fixture cannot quietly turn this into a check of nothing.
      const bracket = JSON.parse(readFileSync(RESULT_FIXTURE, 'utf8')).summary?.catastrophe_freq_per_min ?? {};
      assert(bracket.point === null && typeof bracket.lower === 'number' && typeof bracket.upper === 'number',
        'the fixture no longer carries a point-less catastrophe bracket, so this check is testing the wrong shape');
      // A fixture without a risk set has no detection to name: "per min of growth".
      const rendered = `Comet disappearance rate: ${bracket.upper.toFixed(1)} per min of growth`;
      assert(text.includes(rendered), `the comet disappearance rate is not stated once with its unit: expected ${rendered}`);
      assert(!/back-?gap/iu.test(text), 'the back-gap estimate reached the text');
      assert(/not a catastrophe frequency/iu.test(text),
        'a comet-derived frequency was summarised without saying what it actually measures');
      assert(text.length < 2000, `the summary text is ${text.length} chars, which is not bounded`);
      return `${text.length} chars, no resource link, comet disappearance rate stated once with its caveat`;
    });

    // The linking gate must be named for what it gates. Under `lap_motion` — the
    // default linker — candidates are gated by displacement and by prediction
    // residual, so a reader who treats the nominal value as a raw-displacement
    // ceiling alone concludes the linker is broken when it is working.
    // That investigation already happened once. Three documents, all derived from
    // the fixture so the expected strings cannot drift away from its numbers: the
    // composite gate, its legacy residual-only spelling, a genuine displacement
    // ceiling, and a document written before the Python QC layer recorded the
    // distinction at all.
    const gateScratch = join(saveScratch, 'linking-gate');
    mkdirSync(gateScratch, { recursive: true });
    const gateDocument = (overrides) => {
      const document = JSON.parse(readFileSync(RESULT_FIXTURE, 'utf8'));
      document.qc = { ...document.qc };
      for (const key of ['linking_method', 'linking_gate_type', 'effective_linking_distance_px', 'effective_linking_gate']) {
        delete document.qc[key];
      }
      Object.assign(document.qc, overrides);
      return document;
    };
    const gateNominal = JSON.parse(readFileSync(RESULT_FIXTURE, 'utf8')).qc ?? {};
    const gateValue = `${round3(gateNominal.linking_distance_px)} px (${round3(gateNominal.linking_distance_um)} µm)`;
    const gateCases = {
      composite: gateDocument({
        linking_method: 'lap_motion',
        linking_gate_type: 'displacement_and_prediction_residual',
        effective_linking_distance_px: null,
        effective_linking_gate: 'state-dependent raw-displacement limit: predicted motion plus up to 7.0 px prediction residual; the angular cost can tighten that residual allowance',
      }),
      legacyResidual: gateDocument({
        linking_method: 'lap_motion',
        linking_gate_type: 'prediction_residual',
        effective_linking_distance_px: null,
        effective_linking_gate: 'legacy prediction-residual gate spelling',
      }),
      displacement: gateDocument({
        linking_method: 'lap_brownian',
        linking_gate_type: 'displacement',
        effective_linking_distance_px: gateNominal.linking_distance_px,
        effective_linking_gate: 'fixed 7.0 px raw-displacement limit',
      }),
      legacy: gateDocument({}),
    };
    const gateSummaries = {};
    for (const [name, document] of Object.entries(gateCases)) {
      const path = join(gateScratch, `${name}.json`);
      writeFileSync(path, JSON.stringify(document));
      gateSummaries[name] = await client.request('tools/call', {
        name: 'mt_summarize',
        arguments: { result_path: path },
      });
    }
    report.check('the linking gate is named for what it gates', () => {
      assert(typeof gateNominal.linking_distance_px === 'number' && typeof gateNominal.linking_distance_um === 'number',
        'the fixture no longer carries a nominal linking distance in both units, so this check is testing the wrong shape');
      for (const [name, result] of Object.entries(gateSummaries)) {
        assert(!result?.isError, `mt_summarize failed on the ${name} document: ${textOf(result).slice(0, 300)}`);
      }

      // The reply's words leave the linking gate to structuredContent: a reader
      // cannot misread a gate the text does not name.
      for (const [name, result] of Object.entries(gateSummaries)) {
        // The words only: the scratch folder's own name, under Files, says "linking-gate".
        const words = textOf(result).split('\nFiles\n')[0];
        assert(!/\bgate\b|QC verdict|linking distance/u.test(words), `the ${name} summary text names the linking gate: ${words.slice(0, 600)}`);
      }
      const qcOf = result => result?.structuredContent?.document?.qc;
      assert(qcOf(gateSummaries.composite)?.linkingGateType === 'displacement_and_prediction_residual',
        'the projected document dropped linking_gate_type, so the renderer is guessing');
      assert(qcOf(gateSummaries.composite)?.linkingMethod === 'lap_motion',
        'the projected document dropped linking_method');
      assert(qcOf(gateSummaries.composite)?.effectiveLinkingDistancePx === null,
        'lap_motion has no fixed raw-displacement ceiling, but one was reported');
      assert(qcOf(gateSummaries.legacyResidual)?.linkingGateType === 'prediction_residual',
        'the legacy prediction_residual spelling stopped projecting');
      assert(qcOf(gateSummaries.displacement)?.effectiveLinkingDistancePx === gateNominal.linking_distance_px,
        'the effective displacement ceiling did not survive the projection');
      assert(qcOf(gateSummaries.legacy)?.linkingGateType === null,
        'an absent linking_gate_type was projected as something other than null');
      return `gate types projected (composite, legacy residual, displacement, absent); the text names none; nominal ${gateValue}`;
    });

    const movieOpen = await client.request('tools/call', {
      name: 'mt_open_movie',
      arguments: { path: join(connectorRoot, 'fixtures', 'minimal-result.v1.json') },
    });
    report.check('mt_open_movie on a tracking document', () => {
      assert(!movieOpen?.isError, `mt_open_movie returned an error: ${textOf(movieOpen).slice(0, 300)}`);
      assert(movieOpen?.structuredContent?.kind === 'tracking', `expected kind tracking, got ${movieOpen?.structuredContent?.kind}`);
      return 'loaded as a tracking document';
    });

    const missing = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: '/nonexistent/definitely-not-here.json' },
    });
    report.check('errors are actionable', () => {
      assert(missing?.isError === true, 'a missing file did not produce an error');
      const text = textOf(missing);
      assert(text.includes('user_read_paths'), 'the missing-file error does not mention the sandbox grant');
      assert(text.includes('request_host_access'), 'the missing-file error does not mention the host-folder grant');
      assert(!text.includes('Customize → Permissions'), 'the missing-file error names the old Permissions route');
      return 'missing file explains both grants';
    });

    const relative = await client.request('tools/call', {
      name: 'mt_view',
      arguments: { result_path: 'fixtures/minimal-result.v1.json' },
    });
    report.check('relative paths refused', () => {
      assert(relative?.isError === true, 'a relative path was accepted');
      assert(textOf(relative).includes('absolute path'), 'the relative-path error does not say what is required');
      return 'relative path rejected with an explanation';
    });

    await checkMovieToViewer(report, client, interpreter);

    await new Promise(resolvePromise => setTimeout(resolvePromise, 50));
    const stderr = stderrSnapshot();
    report.check('trace output leaks nothing', () => {
      for (const sentinel of PRIVACY_SENTINELS) {
        assert(!stderr.text.includes(sentinel), `connector stderr contained ${sentinel}`);
      }
      assert(!stderr.truncated, 'connector stderr exceeded the doctor\'s bounded capture');
      assert(stderr.text.includes('[mtrack]'), 'tracing was requested but produced nothing');
      return `${stderr.bytes} bytes inspected, no path or filename present`;
    });
  } finally {
    try {
      await client.close();
    } finally {
      rmSync(saveScratch, { recursive: true, force: true });
    }
  }
}

export async function runDoctor(options) {
  try {
    if (options.help) {
      process.stdout.write(usage());
      return 0;
    }
    batchWaitOverride = options.batchWaitMs ?? null;
    const report = new Report();
    process.stdout.write(`mtrack connector doctor\n  checkout: ${repositoryRoot}\n`);
    checkFiles(report);
    const interpreter = await checkPython(report);
    if (options.skipConfig) {
      report.pass('Claude Science registration', 'intentionally not inspected (--skip-config)');
    } else {
      checkRegistration(report, options);
    }
    try {
      await checkProtocol(report, options, interpreter);
    } catch (error) {
      report.fail('protocol session', error instanceof Error ? error.message : String(error));
    }
    try {
      await checkEmptyRun(report, options);
    } catch (error) {
      report.fail('empty-run session', error instanceof Error ? error.message : String(error));
    }
    try {
      await checkStubbedOutcomes(report, options);
    } catch (error) {
      report.fail('stubbed-outcome session', error instanceof Error ? error.message : String(error));
    }
    return report.print(options);
  } finally {
    if (doctorHome !== undefined) {
      rmSync(doctorHome, { recursive: true, force: true });
      doctorHome = undefined;
    }
  }
}

const isMain = process.argv[1]
  && existsSync(process.argv[1])
  && resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (isMain) {
  try {
    process.exitCode = await runDoctor(parseArgs(process.argv.slice(2)));
  } catch (error) {
    process.stderr.write(`✗ doctor could not run: ${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

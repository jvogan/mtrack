#!/usr/bin/env node
// Drives the built MCP App the way Claude Science does: a fake host that answers
// the `ui/initialize` handshake, pushes tool results in, and serves
// `mt_viewer_chunk` back out.
//
// Everything else in this repository tests one side of that seam. The doctor
// speaks MCP to the server and proves it returns a bundle handle; `viewer/
// seam.mjs` proves the viewer renders a bundle handed straight to it. Neither
// executes `connector/app/bridge.ts`, which is the code that has to carry a
// result from the first to the second — and a bridge that drops a result is
// indistinguishable, on screen, from a viewer that failed to paint. That gap hid
// real defects: the bridge first omitted bundled `mt_track` results, then
// omitted bundled `mt_demo` results for the same reason. Both tools could write
// and return a real viewer bundle while the app threw the result away in
// silence.
//
// Usage: node connector/app-smoke.mjs [bundle.json] [--allow-skip]
//
// The default bundle is the small checked-in fixture. Passing a real bundle — one
// `mt_track` just wrote from a real movie — runs the same checks against the sizes
// and frame counts a user actually produces, which the fixture cannot represent.
//
// Exit status: 0 all checks passed, 1 a check failed, 2 the inputs are not there
// to run against, 3 no browser to run in (which `--allow-skip` downgrades to 0).

import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadPlaywright, noBrowser } from '../viewer/lib/browser.mjs';
import { viewerOverridePair } from './scripts/lib/viewer-build-environment.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

const APP_HTML = resolve(HERE, 'dist', 'mtrack-mcp-app.html');
const HOST_URL = 'https://mtrack.invalid/host.html';
const APP_URL = 'https://mtrack.invalid/app.html';

const flags = process.argv.slice(2).filter((argument) => argument.startsWith('-'));
const positional = process.argv.slice(2).filter((argument) => !argument.startsWith('-'));
const unknownFlags = flags.filter((flag) => flag !== '--allow-skip');
if (unknownFlags.length > 0) {
  process.stderr.write(`app bridge smoke: unknown option ${unknownFlags[0]}\n  usage: node connector/app-smoke.mjs [bundle.json] [--allow-skip]\n`);
  process.exit(2);
}
const allowSkip = flags.includes('--allow-skip');
const BUNDLE = positional[0] ? resolve(positional[0]) : resolve(HERE, 'fixtures', 'minimal-bundle.v1.json');

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'app bridge smoke',
    reason: playwright.reason,
    allowSkip,
    gap: 'nothing else in this repository executes connector/app/bridge.ts, so this skip is a gap, not a pass.',
  });
}
process.stdout.write(`app bridge smoke: browser from ${playwright.from}\n`);

for (const required of [APP_HTML, BUNDLE]) {
  if (!existsSync(required)) {
    process.stderr.write(`app bridge smoke: missing ${required}\n  run "npm run build" in connector/ first\n`);
    process.exit(2);
  }
}

const appHtml = readFileSync(APP_HTML, 'utf8');
const bundleBytes = readFileSync(BUNDLE);
const bundleParsed = JSON.parse(bundleBytes.toString('utf8'));
const bundleFrames = bundleParsed.movie?.n_frames ?? null;

/**
 * The movie filename this bundle describes, so the rendered header can be checked
 * against the bundle it came from rather than merely for being non-empty. Returns
 * null when the bundle does not record one, in which case there is nothing to
 * compare and the check says so instead of inventing a requirement.
 */
function bundleSourceName() {
  const name = bundleParsed.result?.source?.filename;
  return typeof name === 'string' && name.length > 0 ? name : null;
}
const markedBytes = Buffer.from(JSON.stringify({
  ...bundleParsed,
  marks: {
    schema: 'mtrack.marks.v1',
    movie: { name: bundleSourceName() || 'tracking result' },
    marks: [{ id: 'm2', kind: 'point', frame: 0, points_yx: [[0, 0]] }],
  },
}));
// Always several chunks, so the real reassembly loop runs, but never more than the
// bridge's own MAX_CHUNKS ceiling of 512 — a 13 MiB bundle at a fixed 2 KiB would
// be rejected for chunk count and prove nothing about reassembly.
const CHUNK_BYTES = Math.max(2048, Math.ceil(bundleBytes.byteLength / 48));
const handle = {
  id: 'a'.repeat(64),
  bytes: bundleBytes.byteLength,
  sha256: createHash('sha256').update(bundleBytes).digest('hex'),
  chunkBytes: CHUNK_BYTES,
  nChunks: Math.ceil(bundleBytes.byteLength / CHUNK_BYTES),
  hasMovie: bundleFrames !== null,
  movieFrames: bundleFrames,
};
if (bundleFrames === null) {
  process.stderr.write(`app bridge smoke: ${BUNDLE} carries no movie, so there is nothing to prove\n`);
  process.exit(2);
}
const chunks = [];
for (let offset = 0; offset < bundleBytes.byteLength; offset += CHUNK_BYTES) {
  const slice = bundleBytes.subarray(offset, offset + CHUNK_BYTES);
  chunks.push({ sourceBytes: slice.byteLength, data: slice.toString('base64') });
}
const markedHandle = {
  ...handle, id: 'b'.repeat(64), bytes: markedBytes.length,
  sha256: createHash('sha256').update(markedBytes).digest('hex'),
  nChunks: Math.ceil(markedBytes.length / CHUNK_BYTES),
};

/**
 * The fake host. It implements only what the bridge uses: the handshake, the
 * tool-result notification, and proxying `mt_viewer_chunk`.
 *
 * It also checks what it is being asked for. A host that hands back chunk N for
 * any arguments at all will happily serve a bridge that requests the wrong
 * bundle handle, or an index past the end — both of which the real server
 * refuses, so both would pass here and fail in front of a user. Anything
 * unexpected gets a JSON-RPC error and is recorded, and the run fails on the
 * record rather than on whatever the bridge does next.
 */
const hostPage = `<!doctype html>
<meta charset="utf-8">
<title>fake Claude Science host</title>
<body>
<iframe id="app" src="${APP_URL}" style="width:1100px;height:760px;border:0"></iframe>
<script>
window.__handle = ${JSON.stringify(handle)};
window.__initialized = false;
window.__chunkCalls = 0;
window.__unknownCalls = [];
window.__saveCalls = [];
window.__saveShouldFail = false;
window.__badRequests = [];
const frame = document.getElementById('app');
const send = (message) => frame.contentWindow.postMessage(message, '*');
window.addEventListener('message', (event) => {
  const message = event.data;
  if (!message || message.jsonrpc !== '2.0') return;
  if (message.method === 'ui/initialize') {
    send({ jsonrpc: '2.0', id: message.id, result: {
      protocolVersion: message.params.protocolVersion,
      hostInfo: { name: 'mtrack-app-smoke', version: '1.0.0' },
      hostCapabilities: { serverTools: { listChanged: false } },
      hostContext: {},
    }});
    return;
  }
  if (message.method === 'ui/notifications/initialized') { window.__initialized = true; return; }
  if (message.method === 'tools/call') {
    const name = message.params && message.params.name;
    if (name === 'mt_viewer_chunk') {
      const args = (message.params && message.params.arguments) || {};
      const refuse = (reason) => {
        window.__badRequests.push(reason + ': ' + JSON.stringify(args));
        send({ jsonrpc: '2.0', id: message.id, error: { code: -32602, message: reason } });
      };
      if (args.bundle_id !== window.__handle.id) {
        return refuse('mt_viewer_chunk asked for a bundle_id this host never issued');
      }
      const index = args.index;
      if (!Number.isInteger(index) || index < 0 || index >= window.__handle.nChunks) {
        return refuse('mt_viewer_chunk asked for an index outside 0..' + (window.__handle.nChunks - 1));
      }
      window.__chunkCalls += 1;
      // Fetched from node rather than embedded in this page. A real bundle is
      // tens of megabytes, and inlining it here made the host document so large
      // that the app could not even complete its handshake — which would have
      // looked like a bridge failure.
      window.__chunkFromNode(index, args.bundle_id).then(function (chunk) {
        send({ jsonrpc: '2.0', id: message.id, result: {
          content: [{ type: 'text', text: 'chunk ' + index }],
          structuredContent: {
            schema: 'mtrack.mcp.chunk.v1',
            bundleId: window.__handle.id,
            index,
            nChunks: window.__handle.nChunks,
            totalBytes: window.__handle.bytes,
            sourceBytes: chunk.sourceBytes,
            encoding: 'base64',
            data: chunk.data,
          },
        }});
      });
      return;
    }
    if (name === 'mt_save_curation') {
      // A save event from the viewer reaches this host handler and waits for confirmation.
      var saveArgs = (message.params && message.params.arguments) || {};
      window.__saveCalls.push(saveArgs);
      if (window.__saveShouldFail) {
        send({ jsonrpc: '2.0', id: message.id, result: {
          isError: true,
          content: [{ type: 'text', text: 'the destination directory is read-only' }],
        }});
        return;
      }
      send({ jsonrpc: '2.0', id: message.id, result: {
        content: [{ type: 'text', text: 'saved' }],
        structuredContent: {
          schema: 'mtrack.mcp.save.v1',
          bundleId: saveArgs.bundle_id,
          kind: saveArgs.kind,
          path: saveArgs.kind === 'tracks_csv' ? '/fake/host/run_tracks.csv'
            : saveArgs.kind === 'marks' ? '/fake/host/run.marks.json' : '/fake/host/run_curation.json',
          bytes: (saveArgs.text || '').length,
          replaced: false,
        },
      }});
      return;
    }
    window.__unknownCalls.push(name);
    send({ jsonrpc: '2.0', id: message.id, error: { code: -32601, message: 'the fake host proxies mt_viewer_chunk only' } });
    return;
  }
  // Requests the bridge may legitimately make and this host need not implement.
  if (message.id !== undefined) {
    send({ jsonrpc: '2.0', id: message.id, result: {} });
  }
});
window.__sendToolResult = (result) => {
  send({ jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: result });
};
window.__sendResourceTeardown = () => {
  send({ jsonrpc: '2.0', id: 'teardown-' + Date.now(), method: 'ui/resource-teardown', params: {} });
};
</script>
</body>`;

const failures = [];
const results = [];
function check(name, ok, detail) {
  results.push({ name, ok, detail });
  if (!ok) failures.push(`${name}: ${detail}`);
}

function report() {
  for (const result of results) {
    process.stdout.write(`  ${result.ok ? 'ok  ' : 'FAIL'} ${result.name} — ${result.detail}\n`);
  }
  if (failures.length > 0) {
    process.stdout.write(`\nFAIL app bridge smoke — ${failures.length} of ${results.length} checks failed\n`);
    process.exit(1);
  }
  process.stdout.write(`\nPASS app bridge smoke — ${results.length} checks, a movie's tracks reach the viewer through the real bridge\n`);
}

/**
 * Prove the page under test is the page these sources build.
 *
 * Everything below loads `dist/mtrack-mcp-app.html`, so a regression in
 * `app/bridge.ts` that nobody rebuilt leaves every check describing the previous
 * build — which has already happened once in this repository, with three doctor
 * checks reporting behaviour that had been edited away. Comparing modification
 * times would need this file to keep its own copy of the build's input list, and
 * those times lie after a checkout, so instead the build is re-run into a
 * temporary directory and compared byte for byte. `dist/` is never written: a
 * stale page is reported, not repaired.
 */
async function appIsCurrent() {
  const distSha = createHash('sha256').update(readFileSync(APP_HTML)).digest('hex');
  let scratch = null;
  try {
    const { buildApp } = await import('./scripts/build-app.mjs');
    scratch = mkdtempSync(join(tmpdir(), 'mtrack-app-smoke-'));
    const fresh = buildApp({ out: join(scratch, 'mtrack-mcp-app.html') });
    if (fresh.sha256 === distSha) {
      return { ok: true, detail: `dist/mtrack-mcp-app.html is byte-identical to a fresh build of app/ (sha256 ${distSha.slice(0, 12)}…)` };
    }
    return {
      ok: false,
      detail: `dist/mtrack-mcp-app.html (sha256 ${distSha.slice(0, 12)}…) is not what app/ builds today (${fresh.sha256.slice(0, 12)}…) — run "npm run build:app" in connector/, then re-run this smoke`,
    };
  } catch (error) {
    return {
      ok: false,
      detail: `could not rebuild app/ to compare it against dist/: ${error instanceof Error ? error.message : error} — run "npm install" and "npm run build:app" in connector/`,
    };
  } finally {
    if (scratch) rmSync(scratch, { recursive: true, force: true });
  }
}

/**
 * Compare the embedded viewer with the current viewer sources. `viewer/build.mjs --hash`
 * hashes bundled JS and CSS in memory using the same order as the on-disk comparison.
 */
function viewerIsCurrent() {
  let overrides;
  try {
    overrides = viewerOverridePair();
  } catch (error) {
    return { ok: false, detail: error instanceof Error ? error.message : String(error) };
  }
  if (overrides) {
    return {
      ok: true,
      detail: 'not applicable — the paired MTRACK_VIEWER_BUNDLE/MTRACK_VIEWER_CSS inputs point at a viewer outside viewer/dist, and the check below compares what they embedded byte for byte',
    };
  }
  const built = ['mtrack-viewer.js', 'mtrack-viewer.css'].map((name) => resolve(REPO, 'viewer', 'dist', name));
  const missing = built.filter((path) => !existsSync(path));
  if (missing.length > 0) {
    return { ok: false, detail: `the viewer is not built (${missing.map((path) => basename(path)).join(', ')} missing) — run "node viewer/build.mjs", then "npm run build:app" in connector/` };
  }
  const onDisk = createHash('sha256')
    .update(readFileSync(built[0], 'utf8'))
    .update(readFileSync(built[1], 'utf8'))
    .digest('hex')
    .slice(0, 16);
  let printed;
  try {
    printed = execFileSync(process.execPath, [resolve(REPO, 'viewer', 'build.mjs'), '--hash'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (error) {
    const said = String(error?.stderr || error?.message || error).trim().split('\n')[0];
    return { ok: false, detail: `viewer/src/ does not build: ${said}` };
  }
  // A build that stopped printing its hash must not read as agreement.
  const hash = /^\s*hash\s+([0-9a-f]{8,})\s*$/mu.exec(printed);
  if (!hash) {
    return { ok: false, detail: `viewer/build.mjs --hash printed no hash to compare against, so this check cannot mean anything: ${printed.trim().split('\n').join(' / ').slice(0, 160)}` };
  }
  if (hash[1] !== onDisk) {
    return {
      ok: false,
      detail: `viewer/dist (hash ${onDisk}) is not what viewer/src builds today (${hash[1]}) — run "node viewer/build.mjs", then "npm run build:app" in connector/`,
    };
  }
  return { ok: true, detail: `viewer/dist is what viewer/src builds (hash ${onDisk}), so the page embeds today's viewer` };
}

// A stale page would make every check below describe a build nobody is running,
// so these two end the run rather than colouring the rest green: `report` prints
// what it has and exits non-zero. The viewer is checked first because it is the
// deeper input — an app page can match `app/` exactly and still embed last week's
// viewer.
const viewerFreshness = viewerIsCurrent();
check('the viewer it embeds is the one viewer/src builds', viewerFreshness.ok, viewerFreshness.detail);
const freshness = await appIsCurrent();
check('the page under test is the page app/ builds', freshness.ok, freshness.detail);
if (!viewerFreshness.ok || !freshness.ok) report();

process.stdout.write(
  `app bridge smoke: ${basename(BUNDLE)} (${handle.bytes} bytes, ${handle.nChunks} chunks, ${handle.movieFrames} frames)\n`,
);

const { chromium } = playwright.module;
// Chromium cannot register its secondary-process Mach rendezvous service in
// the Claude Science sandbox. The same single-process workaround is used by
// viewer/save-seam.mjs so this real-browser gate can run here.
const browser = await chromium.launch({ args: ['--single-process'] });
const page = await browser.newPage({ viewport: { width: 1200, height: 820 } });
// Install before either the fake host or app frame evaluates a script. Zod's
// default object-parser optimisation probes the Function constructor even under
// a strict CSP; the app build sets its global jitless switch early enough that
// this counter must remain zero.
await page.addInitScript(() => {
  const OriginalFunction = globalThis.Function;
  let functionConstructorCalls = 0;
  const GuardedFunction = new Proxy(OriginalFunction, {
    apply(target, thisArg, args) {
      functionConstructorCalls++;
      return Reflect.apply(target, thisArg, args);
    },
    construct(target, args, newTarget) {
      functionConstructorCalls++;
      return Reflect.construct(target, args, newTarget);
    },
  });
  Object.defineProperty(globalThis, 'Function', {
    value: GuardedFunction, configurable: true, writable: true,
  });
  Object.defineProperty(globalThis, '__mtrackFunctionConstructorCalls', {
    get: () => functionConstructorCalls, configurable: true,
  });
  globalThis.__mtrackCspViolations = [];
  globalThis.addEventListener('securitypolicyviolation', event => {
    globalThis.__mtrackCspViolations.push({
      directive: event.effectiveDirective,
      blocked: event.blockedURI,
    });
  });
});

const pageErrors = [];
page.on('pageerror', (error) => pageErrors.push(String(error)));
page.on('console', (message) => {
  if (message.type() === 'error') pageErrors.push(`console: ${message.text()}`);
});
// The app must be self-contained; anything it fetches is a bug, so nothing is
// routed except the two documents this test serves.
const external = [];
await page.route('**/*', async (route) => {
  const url = route.request().url();
  if (url === HOST_URL) return route.fulfill({ contentType: 'text/html; charset=utf-8', body: hostPage });
  if (url === APP_URL) return route.fulfill({ contentType: 'text/html; charset=utf-8', body: appHtml });
  external.push(url);
  return route.abort();
});

/**
 * Capture every visible part of the viewer state, including the status, banner and bundle
 * identity. A result the bridge ignores must leave this state unchanged.
 */
async function viewerState() {
  const frame = page.frames().find((candidate) => candidate.url() === APP_URL);
  if (!frame) return { present: false };
  return frame.evaluate(() => {
    const flatten = (text) => (text ?? '').replace(/\s+/gu, ' ').trim().slice(0, 200);
    const status = document.getElementById('mtrack-status');
    const heading = document.querySelector('#mtrack-root .hdr h1');
    const chips = Array.from(document.querySelectorAll('#mtrack-root .chip'), (chip) => flatten(chip.textContent));
    return {
      present: true,
      state: document.documentElement.dataset.mtrackState ?? null,
      message: flatten(document.documentElement.dataset.mtrackMessage),
      status: flatten(status?.textContent),
      statusHidden: status?.hasAttribute('hidden') ?? null,
      hostStatus: flatten(document.querySelector('#mtrack-root .host-status')?.textContent),
      canvases: document.querySelectorAll('#mtrack-root canvas').length,
      rows: document.querySelectorAll('#mtrack-root .tr').length,
      identity: heading ? `${flatten(heading.textContent)} [${chips.join(' ')}]` : null,
      idle: Boolean(document.querySelector('#mtrack-root .idle')),
      hasRuntime: typeof window.mtrackViewer === 'object',
    };
  });
}

/** The frame's state plus the host's, since a stray tool call is a disturbance too. */
async function snapshot() {
  const view = await viewerState();
  return { ...view, chunkCalls: await page.evaluate(() => window.__chunkCalls) };
}

/**
 * Wait for the frame to stop changing, then snapshot it.
 *
 * The viewer finishes asynchronously: the canvas appears first and the movie
 * decodes behind it, adding a diagnostics chip when it lands. A baseline taken
 * the moment a canvas exists therefore drifts on its own, and the negative checks
 * below would blame the bridge for the viewer's own work. Two identical
 * consecutive reads settle it; on the deadline the last read is returned anyway,
 * so a view that never stops moving shows up as a failure to explain rather than
 * as a silent wait.
 */
async function settledSnapshot(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let previous = await snapshot();
  for (;;) {
    await page.waitForTimeout(250);
    const current = await snapshot();
    if (disturbance(previous, current).length === 0 || Date.now() > deadline) return current;
    previous = current;
  }
}

/** Every field a user would see change, and the tool traffic behind it. */
const OBSERVABLE = [
  'present', 'state', 'message', 'status', 'statusHidden', 'hostStatus',
  'canvases', 'rows', 'identity', 'idle', 'hasRuntime', 'chunkCalls',
];
function disturbance(before, after) {
  return OBSERVABLE
    .filter((key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]))
    .map((key) => `${key} ${JSON.stringify(before[key])} → ${JSON.stringify(after[key])}`);
}

const trackResult = (bundle) => ({
  content: [{ type: 'text', text: 'mtrack finished' }],
  structuredContent: {
    schema: 'mtrack.mcp.track.v1',
    status: 'ok',
    interpreter: '/fake/python',
    moviePath: '/fake/movie.tif',
    outputPath: '/fake/movie.mtrack.json',
    argv: ['-m', 'mtrack', 'track'],
    exitCode: 0,
    signal: null,
    timedOut: false,
    durationMs: 1234,
    stderrTail: '',
    ...(bundle ? { bundle, visibleMountConfirmed: false } : {}),
    notes: ['fake result'],
  },
});

const demoResult = (bundle) => ({
  content: [{ type: 'text', text: 'mtrack demo ready' }],
  structuredContent: {
    schema: 'mtrack.mcp.demo.v1',
    status: 'ready',
    delivery: 'live-app-request',
    visibleMountConfirmed: false,
    dataset: {
      id: 'fake-permissive-demo',
      name: 'Fake permissive demo',
      doi: null,
      licence: 'CC0-1.0',
      licenceTier: 'permissive',
    },
    maxFrames: Math.max(1, Math.min(600, bundle.movieFrames ?? 1)),
    cache: { movie: 'verified-hit', result: 'verified-hit' },
    cacheDirectory: '/fake/mt-demo',
    moviePath: '/fake/mt-demo/movie.tif',
    outputPath: '/fake/mt-demo/result.mtrack.json',
    viewerBundlePath: '/fake/mt-demo/result.viewer.json',
    durationMs: 12,
    bundle,
    notes: ['fake demo result'],
  },
});

const movieOpenResult = {
  content: [{ type: 'text', text: 'movie opened; tracking is the next step' }],
  structuredContent: {
    schema: 'mtrack.mcp.open.v1',
    kind: 'movie',
    nextStep: 'Track this movie before opening a tracking result.',
    notes: ['fake movie-only open'],
  },
};

// A real bundle takes real time to move across postMessage and decode, so the
// deadline scales with it. A fixed one would report "broken" where the truth is
// "large".
const READY_TIMEOUT_MS = Math.max(20_000, Math.round((bundleBytes.byteLength / 1_048_576) * 12_000));

try {
  await page.exposeFunction('__chunkFromNode', (index, id) => {
    if (id !== markedHandle.id) return chunks[index];
    const start = index * CHUNK_BYTES;
    const slice = markedBytes.subarray(start, start + CHUNK_BYTES);
    return { sourceBytes: slice.length, data: slice.toString('base64') };
  });
  await page.goto(HOST_URL, { waitUntil: 'load' });
  await page.waitForFunction(() => window.__initialized === true, null, { timeout: 30_000 });
  check('handshake', true, 'the app completed ui/initialize against a fake host');

  // `mt_demo` is meant to finish with a visible tracked movie in one call. Send
  // it before anything else can paint a stale canvas, then require the viewer's
  // own DOM, ready state, source identity, track rows, and complete chunk
  // transport. A source-code schema check would stay green if applyToolResult
  // still returned before runtime.update().
  await page.evaluate((result) => window.__sendToolResult(result), demoResult(handle));
  let demoReady = null;
  try {
    await page.waitForFunction(
      () => {
        const frame = document.getElementById('app');
        const doc = frame?.contentDocument;
        return Boolean(doc && doc.querySelectorAll('#mtrack-root canvas').length > 0);
      },
      null,
      { timeout: READY_TIMEOUT_MS },
    );
    demoReady = await settledSnapshot(READY_TIMEOUT_MS);
  } catch (error) {
    demoReady = await snapshot();
    check('a demo result renders in the viewer', false,
      `no canvas appeared; state was ${JSON.stringify(demoReady.state)}, status ${JSON.stringify(demoReady.status)}, chunk calls ${demoReady.chunkCalls}`);
  }
  if (demoReady?.canvases > 0) {
    const expectedName = bundleSourceName();
    const namesTheMovie = expectedName === null || demoReady.identity?.includes(expectedName);
    check('a demo result renders in the viewer',
      demoReady.state === 'ready'
        && Boolean(demoReady.identity)
        && demoReady.rows > 0
        && namesTheMovie
        && demoReady.chunkCalls === handle.nChunks,
      demoReady.state === 'ready'
        && demoReady.identity
        && demoReady.rows > 0
        && namesTheMovie
        && demoReady.chunkCalls === handle.nChunks
        ? `${demoReady.canvases} canvases, ${demoReady.rows} track rows, header ${demoReady.identity}, ${demoReady.chunkCalls} chunks painted from mtrack.mcp.demo.v1`
        : `canvas present but state is ${JSON.stringify(demoReady.state)}, rows ${demoReady.rows}, header ${JSON.stringify(demoReady.identity)}, chunk calls ${demoReady.chunkCalls} (expected ${handle.nChunks})${
          namesTheMovie ? '' : `, header does not name ${expectedName}`}`);
  }

  // A track result carrying a bundle is the one-call path: this is what the user
  // sees after handing over a movie.
  const trackChunkCallsBefore = demoReady.chunkCalls;
  await page.evaluate((result) => window.__sendToolResult(result), trackResult(handle));
  let ready = null;
  try {
    await page.waitForFunction(
      (expectedChunkCalls) => {
        const frame = document.getElementById('app');
        const doc = frame?.contentDocument;
        return Boolean(
          doc
          && doc.querySelectorAll('#mtrack-root canvas').length > 0
          && doc.documentElement.dataset.mtrackState === 'ready'
          && window.__chunkCalls === expectedChunkCalls,
        );
      },
      trackChunkCallsBefore + handle.nChunks,
      { timeout: READY_TIMEOUT_MS },
    );
    ready = await settledSnapshot(READY_TIMEOUT_MS);
  } catch (error) {
    ready = await snapshot();
    check('a track result reaches the viewer', false,
      `no canvas appeared; state was ${JSON.stringify(ready.state)}, status ${JSON.stringify(ready.status)}`);
  }
  if (ready?.canvases > 0) {
    // `state` and `identity` are asserted, not just recorded: a canvas that
    // appeared while the bridge still reports `loading` or `error`, or a header
    // that never rendered from the bundle, is not a delivered result.
    //
    // `rows` is asserted for the same reason, and it was not: it was reported in
    // the message while nothing required it to be non-zero, so a bridge that
    // delivered the movie and lost the entire track table stayed green. And the
    // header must name the movie this bundle actually carries rather than merely
    // being non-empty, since a stale header from a previous mount is non-empty too.
    const expectedName = bundleSourceName();
    const namesTheMovie = expectedName === null || ready.identity?.includes(expectedName);
    check('a track result reaches the viewer',
      ready.state === 'ready' && Boolean(ready.identity) && ready.rows > 0 && namesTheMovie,
      ready.state === 'ready' && ready.identity && ready.rows > 0 && namesTheMovie
        ? `${ready.canvases} canvases, ${ready.rows} track rows, header ${ready.identity} painted from mtrack.mcp.track.v1`
        : `canvas present but state is ${JSON.stringify(ready.state)}, rows ${ready.rows}, header ${JSON.stringify(ready.identity)}${
          namesTheMovie ? '' : ` (which does not name ${expectedName})`}`);
  }
  check('the bridge pulled the bundle over mt_viewer_chunk',
    ready.chunkCalls === trackChunkCallsBefore + handle.nChunks,
    `${ready.chunkCalls - trackChunkCallsBefore} chunk calls for the track result, expected ${handle.nChunks}`);

  // A digest is the last asynchronous boundary in a bundle load. Hold the
  // first one there, let a newer result finish, then fail the old digest. The
  // older catch must be sequence-bound just like the happy path: otherwise its
  // delayed failure overwrites a newer ready viewer with a stale error banner.
  const raceFrame = page.frames().find((candidate) => candidate.url() === APP_URL);
  if (!raceFrame) throw new Error('the app frame disappeared before the overlapping-load check');
  await raceFrame.evaluate(() => {
    const subtle = globalThis.crypto?.subtle;
    if (!subtle) throw new Error('Web Crypto is unavailable in the app smoke frame');
    const originalDigest = subtle.digest.bind(subtle);
    let intercepted = false;
    Object.defineProperty(subtle, 'digest', {
      configurable: true,
      value: (...args) => {
        if (intercepted) return originalDigest(...args);
        intercepted = true;
        globalThis.__mtrackDigestHeld = true;
        return new Promise((_resolve, reject) => {
          globalThis.__mtrackRejectHeldDigest = () => reject(new Error('delayed stale digest failure'));
        });
      },
    });
  });
  const raceCallsBefore = ready.chunkCalls;
  await page.evaluate((result) => window.__sendToolResult(result), trackResult(handle));
  await page.waitForFunction(
    () => document.getElementById('app')?.contentWindow?.__mtrackDigestHeld === true,
    null,
    { timeout: READY_TIMEOUT_MS },
  );
  await page.evaluate((result) => window.__sendToolResult(result), trackResult(handle));
  await page.waitForFunction(
    (expectedChunkCalls) => {
      const doc = document.getElementById('app')?.contentDocument;
      return Boolean(
        doc
        && doc.documentElement.dataset.mtrackState === 'ready'
        && window.__chunkCalls === expectedChunkCalls,
      );
    },
    raceCallsBefore + 2 * handle.nChunks,
    { timeout: READY_TIMEOUT_MS },
  );
  const newerReady = await settledSnapshot(READY_TIMEOUT_MS);
  await raceFrame.evaluate(() => globalThis.__mtrackRejectHeldDigest());
  await page.waitForTimeout(300);
  const afterStaleDigestFailure = await snapshot();
  const staleDigestChanges = disturbance(newerReady, afterStaleDigestFailure);
  check('a superseded digest failure cannot overwrite a newer ready result',
    staleDigestChanges.length === 0,
    staleDigestChanges.length === 0
      ? 'the newer viewer stayed ready after the older digest rejected'
      : staleDigestChanges.join('; '));
  ready = afterStaleDigestFailure;

  // A numbers-only run must not disturb a viewer the user is reading.
  await page.evaluate((result) => window.__sendToolResult(result), trackResult(null));
  await page.waitForTimeout(400);
  const afterBundleless = await snapshot();
  const bundlelessChanges = disturbance(ready, afterBundleless);
  check('a bundle-less track result leaves the viewer alone',
    bundlelessChanges.length === 0,
    bundlelessChanges.length === 0
      ? `nothing observable moved: state ${afterBundleless.state}, status ${JSON.stringify(afterBundleless.status)}, ${afterBundleless.canvases} canvases, ${afterBundleless.rows} rows, ${afterBundleless.chunkCalls} chunk calls`
      : bundlelessChanges.join('; '));

  // An unrelated schema must be ignored rather than rendered or errored.
  await page.evaluate(() => window.__sendToolResult({
    content: [{ type: 'text', text: 'numbers' }],
    structuredContent: { schema: 'mtrack.mcp.summary.v1', notes: [] },
  }));
  await page.waitForTimeout(300);
  const afterUnrelated = await snapshot();
  const unrelatedChanges = disturbance(afterBundleless, afterUnrelated);
  check('an unrelated result is ignored',
    unrelatedChanges.length === 0,
    unrelatedChanges.length === 0
      ? `nothing observable moved: state ${afterUnrelated.state}, status ${JSON.stringify(afterUnrelated.status)}, ${afterUnrelated.canvases} canvases, ${afterUnrelated.rows} rows`
      : unrelatedChanges.join('; '));

  // Whatever the frame ended up showing, the bridge must have asked this host
  // only for chunks of the bundle it was actually handed.
  const badRequests = await page.evaluate(() => window.__badRequests);
  const unknownCalls = await page.evaluate(() => window.__unknownCalls);
  check('the bridge asked the host only for what it was given',
    badRequests.length === 0 && unknownCalls.length === 0,
    badRequests.length === 0 && unknownCalls.length === 0
      ? `${afterUnrelated.chunkCalls} well-formed mt_viewer_chunk calls and no other tool`
      : [...badRequests, ...unknownCalls.map((name) => `called an unproxied tool: ${name}`)].slice(0, 3).join(' | '));

  // The save seam, end to end: the page dispatches `mtrack:save`, the bridge
  // claims it, and `mt_save_curation` is called with the id of the bundle on
  // screen. Dispatched from the page rather than called directly, because the
  // defect this covers was a listener that did not exist, which every unit-level
  // test of either side would have passed.
  const appFrame = page.frames().find((candidate) => candidate.url() === APP_URL);
  if (!appFrame) throw new Error('the app frame disappeared before the save seam check');

  // With the drawer closed, the panel must fill the host without scrolling.
  // The tool strip moves beside the image below 560 px, and the image must
  // still occupy most of the frame in that short layout.
  const hostSizes = [
    { w: 1100, h: 760, minImage: 0.60 },
    { w: 796, h: 860, minImage: 0.60 },
    { w: 660, h: 725, minImage: 0.65 },
    { w: 523, h: 860, minImage: 0.60 },
    { w: 604, h: 429, minImage: 0.60 },
  ];
  for (const size of hostSizes) {
    await page.evaluate(({ w, h }) => {
      const frame = document.getElementById('app');
      frame.style.width = `${w}px`;
      frame.style.height = `${h}px`;
    }, size);
    await page.waitForTimeout(400);
    const fit = await appFrame.evaluate(() => {
      const root = document.documentElement;
      const strip = document.querySelector('#mtrack-root .toolstrip')?.getBoundingClientRect();
      const canvas = document.querySelector('#mtrack-root canvas.image')?.getBoundingClientRect();
      return {
        inner: [innerWidth, innerHeight],
        scroll: [root.scrollWidth, root.scrollHeight],
        drawerOpen: Boolean(document.querySelector('#mtrack-app.drawer-open')),
        strip: strip ? [Math.round(strip.left), Math.round(strip.top), Math.round(strip.right), Math.round(strip.bottom)] : null,
        image: canvas ? [Math.round(canvas.width), Math.round(canvas.height)] : null,
        // From the image up to <html>: what each box's height is, so a collapsed
        // height chain shows in the failure rather than only the zero at the end.
        chain: (() => {
          const out = [];
          for (let node = document.querySelector('#mtrack-root canvas.image'); node; node = node.parentElement) {
            const style = getComputedStyle(node);
            out.push(`${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}${node.className && typeof node.className === 'string' ? '.' + node.className.split(' ')[0] : ''} ${Math.round(node.getBoundingClientRect().height)}px ${style.display} h=${style.height}`);
          }
          return out;
        })(),
        imageBox: canvas ? [Math.round(canvas.left), Math.round(canvas.top), Math.round(canvas.right), Math.round(canvas.bottom)] : null,
      };
    });
    const [iw, ih] = fit.inner;
    const stripOnScreen = Boolean(fit.strip) && fit.strip[0] >= 0 && fit.strip[1] >= 0 && fit.strip[2] <= iw + 1 && fit.strip[3] <= ih + 1;
    const noScroll = fit.scroll[0] <= iw + 1 && fit.scroll[1] <= ih + 1;
    const imageShare = fit.image ? fit.image[1] / ih : 0;
    const imageOnScreen = Boolean(fit.imageBox) && fit.image[0] > 0 && fit.image[1] > 0
      && fit.imageBox[0] >= 0 && fit.imageBox[1] >= 0 && fit.imageBox[2] <= iw + 1 && fit.imageBox[3] <= ih + 1;
    const short = size.h < 560;
    const stripInPlace = stripOnScreen && imageOnScreen && (short
      ? fit.strip[2] <= fit.imageBox[0] + 1 && fit.strip[3] > fit.imageBox[1]
      : fit.strip[3] <= fit.imageBox[1] + 1);
    const fits = iw === size.w && ih === size.h && noScroll && stripInPlace
      && fit.drawerOpen === false && imageShare >= size.minImage;
    check(`the panel fits the host at ${size.w} x ${size.h}`, fits,
      fits
        ? `no scroll, ${short ? 'tool rail beside the image' : 'tool strip above the image'}, image ${fit.image.join(' x ')} (${Math.round(imageShare * 100)}% of the height)`
        : JSON.stringify({ ...fit, imageShare, minImage: size.minImage }));
  }
  await page.evaluate(() => {
    const frame = document.getElementById('app');
    frame.style.width = '1100px';
    frame.style.height = '760px';
  });
  await page.waitForTimeout(300);

  const saved = await appFrame.evaluate(async () => {
    const detail = {
      kind: 'curation', name: 'run_curation.json', mime: 'application/json',
      schema: 'mtrack.save.v1', text: '{"schema":"mtrack.curation.v1"}',
      claimed: false, answer: null,
    };
    detail.claim = () => { detail.claimed = true; };
    detail.respond = (r) => { detail.answer = r; };
    window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    for (let i = 0; i < 100 && detail.answer === null; i += 1) {
      await new Promise(r => setTimeout(r, 20));
    }
    return { claimed: detail.claimed, answer: detail.answer };
  });
  const saveCalls = await page.evaluate(() => window.__saveCalls);
  const handleId = await page.evaluate(() => window.__handle.id);
  const routed = saved.claimed === true
    && saveCalls.length === 1
    && saveCalls[0].kind === 'curation'
    && saveCalls[0].bundle_id === handleId
    && saved.answer?.ok === true
    && saved.answer?.path === '/fake/host/run_curation.json';
  check('a viewer save reaches mt_save_curation', routed,
    routed
      ? `claimed the event, called mt_save_curation with the on-screen bundle id, and reported ${saved.answer.path}`
      : `claimed=${saved.claimed}, calls=${JSON.stringify(saveCalls)}, answer=${JSON.stringify(saved.answer)}`);

  // A host that refuses must be reported as a refusal. Announcing a save that
  // did not happen is the failure this seam already had once, in the other
  // direction, when a sandboxed download claimed success it could not observe.
  await page.evaluate(() => { window.__saveShouldFail = true; window.__saveCalls.length = 0; });
  const refused = await appFrame.evaluate(async () => {
    const detail = {
      kind: 'curation', name: 'run_curation.json', mime: 'application/json',
      schema: 'mtrack.save.v1', text: '{"schema":"mtrack.curation.v1"}', answer: null,
    };
    detail.claim = () => {};
    detail.respond = (r) => { detail.answer = r; };
    window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    for (let i = 0; i < 100 && detail.answer === null; i += 1) {
      await new Promise(r => setTimeout(r, 20));
    }
    return detail.answer;
  });
  const honest = refused?.ok === false && typeof refused?.error === 'string' && refused.error.length > 0;
  check('a refused save is reported as refused', honest,
    honest ? `reported not saved: ${refused.error}` : JSON.stringify(refused));

  // Use the visible controls in the hosted panel. Refuse both clipboard APIs
  // locally so the test can inspect the offered text without a system write.
  await page.locator('#app').evaluate((frame) => {
    frame.style.width = '660px';
    frame.style.height = '725px';
  });
  const actionTimeout = { timeout: 10_000 };
  await appFrame.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', { value: null, configurable: true });
    document.execCommand = () => false;
  });
  await appFrame.getByRole('button', { name: 'Point', exact: true }).click(actionTimeout);
  await appFrame.locator('#mtrack-root .stage').click(actionTimeout);
  await appFrame.getByRole('toolbar', { name: 'Tools' })
    .getByRole('button', { name: /^Copy for chat/ }).click(actionTimeout);
  const copyDialog = appFrame.getByRole('dialog', { name: 'Text to copy' });
  const copyText = await copyDialog.getByRole('textbox').inputValue(actionTimeout);
  check('Copy for chat offers the drawn point when the clipboard is blocked',
    /^mtrack mark \S+ · /u.test(copyText) && /\nframe \d+ .* · point .* px/u.test(copyText),
    JSON.stringify(copyText));
  await copyDialog.getByRole('button', { name: 'Close' }).click(actionTimeout);
  await appFrame.getByRole('button', { name: 'Pick', exact: true }).click(actionTimeout);
  await appFrame.evaluate(() => { delete navigator.clipboard; delete document.execCommand; });

  const tableSaveCount = await page.evaluate(() => {
    window.__saveShouldFail = false;
    return window.__saveCalls.length;
  });
  const fileButton = appFrame.getByRole('button', { name: 'File', exact: true });
  await fileButton.click(actionTimeout);
  await appFrame.getByRole('button', { name: /^Save track table/ }).click(actionTimeout);
  await appFrame.getByText(/Saved to \/fake\/host\/run_tracks\.csv\./u).waitFor(actionTimeout);
  const tableCalls = await page.evaluate((count) => window.__saveCalls.slice(count), tableSaveCount);
  const [tableCall] = tableCalls;
  const tableSaved = tableCalls.length === 1 && tableCall.bundle_id === handleId
    && tableCall.kind === 'tracks_csv' && tableCall.scope === 'all'
    && /^track_id,start_frame,end_frame,/mu.test(tableCall.text);
  check('File saves the track table through the host', tableSaved,
    `new save calls=${tableCalls.length}, kind=${tableCall?.kind}, scope=${tableCall?.scope}, bundle=${tableCall?.bundle_id}`);
  if (await fileButton.getAttribute('aria-expanded') === 'true') await fileButton.click(actionTimeout);

  // A dirty viewer may refuse an in-place context switch. The bridge must not
  // clear the old save destination in that case: the old result remains on
  // screen and is still the only safe target for a save.
  //
  // Editing is live whenever a track is selected. Open the Tracks tab,
  // select a row, then press x to reject the track.
  const dirtyState = await appFrame.evaluate(async () => {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const app = document.querySelector('#mtrack-app');
    const tab = document.querySelector('#tab-tracks');
    if (!(app instanceof HTMLElement) || !(tab instanceof HTMLElement)) {
      return { dirty: false, reason: 'the drawer\'s Tracks tab was not rendered' };
    }
    // A tab clicked while the drawer is open at it closes the drawer: click only a closed one.
    if (!app.classList.contains('drawer-open')) tab.click();
    let row = null;
    for (let i = 0; i < 100 && !(row instanceof HTMLElement); i += 1) {
      row = document.querySelector('#mtrack-root .tr[data-id]');
      if (!(row instanceof HTMLElement)) await wait(30);
    }
    if (!(row instanceof HTMLElement)) return { dirty: false, reason: 'the Tracks tab shows no track row' };
    row.click();
    await wait(50);
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'x', bubbles: true }));
    return window.mtrackViewer?.curationState?.() ?? { dirty: false, reason: 'curationState is missing' };
  });
  check('the app smoke can create a dirty curation session', dirtyState.dirty === true,
    dirtyState.dirty === true
      ? `one curation operation is pending on result ${dirtyState.resultId}`
      : JSON.stringify(dirtyState));

  const saveCountBeforeBlockedOpen = (await page.evaluate(() => window.__saveCalls)).length;
  await page.evaluate(() => { window.__saveShouldFail = false; });
  await page.evaluate((result) => window.__sendToolResult(result), movieOpenResult);
  await page.waitForTimeout(400);
  const afterBlockedMovieOpen = await snapshot();
  const blockedMovieOpen = afterBlockedMovieOpen.state === 'ready'
    && afterBlockedMovieOpen.idle === false
    && afterBlockedMovieOpen.canvases > 0
    && afterBlockedMovieOpen.identity === ready.identity;
  check('a dirty movie-only open keeps the visible result', blockedMovieOpen,
    blockedMovieOpen
      ? 'the bridge kept the existing result when the viewer refused to discard unsaved curation'
      : JSON.stringify(afterBlockedMovieOpen));

  const saveAfterBlockedOpen = await appFrame.evaluate(async () => {
    const detail = {
      kind: 'curation', text: '{"schema":"mtrack.curation.v1"}',
      claimed: false, answer: null,
    };
    detail.claim = () => { detail.claimed = true; };
    detail.respond = (r) => { detail.answer = r; };
    window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    for (let i = 0; i < 100 && detail.answer === null; i += 1) {
      await new Promise(r => setTimeout(r, 20));
    }
    return { claimed: detail.claimed, answer: detail.answer };
  });
  const blockedSaveCalls = await page.evaluate(() => window.__saveCalls);
  const blockedSave = saveAfterBlockedOpen.claimed === true
    && blockedSaveCalls.length === saveCountBeforeBlockedOpen + 1
    && blockedSaveCalls.at(-1)?.bundle_id === handleId
    && saveAfterBlockedOpen.answer?.ok === true;
  check('a refused replacement keeps the old save destination', blockedSave,
    blockedSave
      ? `the pending save still targeted ${handleId}`
      : `claimed=${saveAfterBlockedOpen.claimed}, calls=${JSON.stringify(blockedSaveCalls)}, answer=${JSON.stringify(saveAfterBlockedOpen.answer)}`);

  // Saving the curation log leaves the point drawn above as unsaved work.
  await appFrame.evaluate(() => window.mtrackViewer?.markCurationSaved?.());
  await page.evaluate((result) => window.__sendToolResult(result), movieOpenResult);
  await page.waitForTimeout(400);
  const afterMarksBlockedOpen = await snapshot();
  const marksOnly = await appFrame.evaluate(() => ({
    dirtyCuration: window.mtrackViewer.curationState().dirty,
    marks: JSON.parse(window.mtrackViewer.serializeMarks()).marks.length,
  }));
  check('an unsaved mark alone keeps the visible result during a movie-only open',
    marksOnly.dirtyCuration === false && marksOnly.marks === 1 &&
    afterMarksBlockedOpen.state === 'ready' && afterMarksBlockedOpen.identity === ready.identity &&
    afterMarksBlockedOpen.message.includes('unsaved edits') && afterMarksBlockedOpen.hostStatus.includes('Save your marks'),
    JSON.stringify({ marksOnly, afterMarksBlockedOpen }));
  await page.evaluate((result) => {
    window.__handle = result.structuredContent.bundle;
    window.__sendToolResult(result);
  }, trackResult(markedHandle));
  await appFrame.getByText('The new review was not opened. See the viewer status.', { exact: true }).waitFor(actionTimeout);
  const activeMarks = await appFrame.evaluate(() => JSON.parse(window.mtrackViewer.serializeMarks()).marks);
  check('unsaved marks block a different marks file for the same result',
    activeMarks.length === 1 && activeMarks[0].id === 'm1', JSON.stringify(activeMarks.map(mark => mark.id)));
  await appFrame.locator('#tab-marks').click(actionTimeout);
  await appFrame.getByRole('button', { name: 'Save marks…', exact: true }).click(actionTimeout);
  await appFrame.getByText('Saved to /fake/host/run.marks.json.', { exact: true }).waitFor(actionTimeout);
  const markSave = await page.evaluate(() => window.__saveCalls.at(-1));
  check('the Marks tab saves the current sidecar through the host',
    markSave.kind === 'marks' && markSave.bundle_id === handleId
      && JSON.parse(markSave.text).marks[0]?.id === 'm1'
      && await appFrame.getByText('Marks backed up', { exact: true }).isVisible(),
    `kind=${markSave.kind}, bundle=${markSave.bundle_id}`);

  // Opening a movie is an explicit context switch. It has no result bundle yet,
  // so the old result must disappear rather than remain behind a status line
  // that now describes another movie.
  const saveCountBeforeOpen = (await page.evaluate(() => window.__saveCalls)).length;
  await page.evaluate((result) => window.__sendToolResult(result), movieOpenResult);
  try {
    await page.waitForFunction(
      () => {
        const doc = document.getElementById('app')?.contentDocument;
        return Boolean(
          doc
          && doc.documentElement.dataset.mtrackState === 'empty'
          && doc.querySelector('#mtrack-root .idle')
          && doc.querySelectorAll('#mtrack-root canvas').length === 0,
        );
      },
      null,
      { timeout: 10_000 },
    );
  } catch {
    // The snapshot below carries the exact state into the failure message.
  }
  const afterMovieOpen = await snapshot();
  const cleared = afterMovieOpen.state === 'empty'
    && afterMovieOpen.idle === true
    && afterMovieOpen.canvases === 0
    && afterMovieOpen.rows === 0
    && afterMovieOpen.identity === null;
  check('a movie-only open clears the previous tracking result', cleared,
    cleared
      ? 'the old canvases, table and result identity were replaced by the idle tracking prompt'
      : JSON.stringify(afterMovieOpen));

  const saveAfterOpen = await appFrame.evaluate(async () => {
    const detail = {
      kind: 'curation', text: '{"schema":"mtrack.curation.v1"}',
      claimed: false, answer: null,
      claim() { this.claimed = true; },
      respond(r) { this.answer = r; },
    };
    window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    await new Promise(r => setTimeout(r, 100));
    return { claimed: detail.claimed, answer: detail.answer };
  });
  const saveCountAfterOpen = (await page.evaluate(() => window.__saveCalls)).length;
  check('a movie-only open clears the old save destination',
    saveAfterOpen.claimed === false && saveAfterOpen.answer === null &&
      saveCountAfterOpen === saveCountBeforeOpen,
    `claimed=${saveAfterOpen.claimed}, answer=${JSON.stringify(saveAfterOpen.answer)}, save calls ${saveCountBeforeOpen} → ${saveCountAfterOpen}`);

  await page.locator('#app').evaluate((frame) => {
    frame.style.width = '660px';
    frame.style.height = '725px';
  });
  const longNotice = 'Track this movie first.\n' + 'Here is the tracking command and its file path.\n'.repeat(20);
  await page.evaluate((result) => window.__sendToolResult(result), {
    ...movieOpenResult,
    structuredContent: { ...movieOpenResult.structuredContent, nextStep: longNotice },
  });
  await appFrame.waitForFunction((text) => document.documentElement.dataset.mtrackMessage === text, longNotice, { timeout: 10_000 });
  const noticeFit = await appFrame.evaluate(() => {
    const doc = document.documentElement;
    const notice = document.getElementById('mtrack-status');
    const noticeBox = notice.getBoundingClientRect();
    const idle = document.querySelector('#mtrack-root .idle')?.getBoundingClientRect();
    return {
      fits: innerWidth === 660 && innerHeight === 725 && doc.scrollWidth === 660 && doc.scrollHeight === 725,
      bounded: noticeBox.top === 0 && noticeBox.height <= innerHeight / 4 && notice.scrollHeight > notice.clientHeight,
      idleVisible: Boolean(idle && idle.top >= noticeBox.bottom && idle.bottom <= innerHeight),
      duplicate: Boolean(document.querySelector('#mtrack-root .host-status')),
    };
  });
  check('a long shell notice fits above the idle prompt',
    noticeFit.fits && noticeFit.bounded && noticeFit.idleVisible && !noticeFit.duplicate,
    JSON.stringify(noticeFit));

  // Host teardown is a real lifecycle boundary, not just an iframe removal:
  // the App SDK calls bridge.onteardown and waits for it before unmounting.
  // Afterward a stale save event must not reach mt_save_curation, and the
  // viewer must release its mounted instance so a reconnect can start cleanly.
  const saveCountBeforeTeardown = (await page.evaluate(() => window.__saveCalls)).length;
  await page.evaluate(() => window.__sendResourceTeardown());
  await page.waitForTimeout(100);
  const afterTeardown = await snapshot();
  const saveAfterTeardown = await appFrame.evaluate(async () => {
    const detail = {
      kind: 'curation', text: '{"schema":"mtrack.curation.v1"}',
      claimed: false, answer: null,
    };
    detail.claim = () => { detail.claimed = true; };
    detail.respond = (r) => { detail.answer = r; };
    window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    await new Promise(r => setTimeout(r, 100));
    return { claimed: detail.claimed, answer: detail.answer };
  });
  const saveCountAfterTeardown = await page.evaluate(() => window.__saveCalls.length);
  const tornDown = afterTeardown.canvases === 0 && afterTeardown.rows === 0
    && saveAfterTeardown.claimed === false && saveAfterTeardown.answer === null
    && saveCountAfterTeardown === saveCountBeforeTeardown;
  check('host teardown releases the viewer and save listener', tornDown,
    tornDown
      ? 'the viewer was destroyed and a post-teardown save was not claimed'
      : JSON.stringify({ afterTeardown, saveAfterTeardown, saveCountBeforeTeardown, saveCountAfterTeardown }));

  const policy = await appFrame.evaluate(() => ({
    functionConstructorCalls: globalThis.__mtrackFunctionConstructorCalls,
    jitless: globalThis.__zod_globalConfig?.jitless,
    violations: globalThis.__mtrackCspViolations,
  }));
  check('the app executes without Function-constructor JIT',
    policy?.jitless === true && policy?.functionConstructorCalls === 0,
    `jitless=${String(policy?.jitless)}, Function constructor calls=${String(policy?.functionConstructorCalls)}`);
  check('the app triggers no CSP violations',
    Array.isArray(policy?.violations) && policy.violations.length === 0,
    JSON.stringify(policy?.violations ?? null));

  check('no external requests', external.length === 0,
    external.length === 0 ? 'the app fetched nothing' : external.slice(0, 3).join(', '));
  check('no page errors', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | ') || 'none');
} finally {
  await browser.close();
}

report();

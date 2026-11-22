#!/usr/bin/env node
// Whether a bundle nobody could check gets treated as a bundle somebody checked.
//
// `connector/app/bridge.ts` verifies the reassembled viewer bundle against the
// sha256 the server computed, and that verification is deliberately tri-state:
// `verifyDigest` returns `'verified'` when it checked, throws when the bytes
// disagree, and returns `'unavailable'` when `crypto.subtle` is not there to
// check with. The third case is not hypothetical — `crypto.subtle` is absent in
// any page that is not a secure context, which is a thing an embedding host can
// hand you.
//
// The bridge discarded that return value and mounted with a hardcoded
// `{ identityVerified: true }`. So "we could not check this" and "we checked
// this" reached the viewer as the same word, and the viewer opened curation,
// ground-truth export and CSV export on a bundle nothing had validated — while
// the viewer's own policy, which it applies correctly to its own standalone
// path, says exactly that result must be view-only.
//
// Why this file rather than three more assertions in `connector/app-smoke.mjs`:
// that smoke test drives one page over `https://mtrack.invalid/`, where
// `crypto.subtle` is present and the defect is invisible. The condition has to
// be *created* — a page loaded over an insecure origin — and creating it means
// a second host origin and a second navigation per scenario. That is this file's
// whole job, so it owns the setup rather than bending the other one around it.
//
// Usage: node connector/scripts/identity-seam.mjs [bundle.json] [--allow-skip]
//
// Exit status: 0 all checks passed, 1 a check failed, 2 the inputs are not there
// to run against, 3 no browser to run in (which `--allow-skip` downgrades to 0).

import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadPlaywright, noBrowser } from '../../viewer/lib/browser.mjs';
import { buildApp } from './build-app.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const CONNECTOR = resolve(HERE, '..');

// Two origins, and the difference between them is the whole point. Chromium
// grants `crypto.subtle` on the first and withholds it on the second, which is
// the production condition this file exists to reproduce.
const SECURE = 'https://mtrack.invalid/';
const INSECURE = 'http://mtrack-insecure.invalid/';

const flags = process.argv.slice(2).filter(argument => argument.startsWith('-'));
const positional = process.argv.slice(2).filter(argument => !argument.startsWith('-'));
const unknownFlags = flags.filter(flag => flag !== '--allow-skip');
if (unknownFlags.length > 0) {
  process.stderr.write(`identity seam: unknown option ${unknownFlags[0]}\n  usage: node connector/scripts/identity-seam.mjs [bundle.json] [--allow-skip]\n`);
  process.exit(2);
}
const allowSkip = flags.includes('--allow-skip');
const BUNDLE = positional[0]
  ? resolve(positional[0])
  : resolve(CONNECTOR, 'fixtures', 'minimal-bundle.v1.json');

if (!existsSync(BUNDLE)) {
  process.stderr.write(`identity seam: missing ${BUNDLE}\n`);
  process.exit(2);
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'identity seam',
    reason: playwright.reason,
    allowSkip,
    gap: 'nothing else executes the bridge with crypto.subtle absent, so this skip leaves the "unavailable is not verified" rule entirely unguarded.',
  });
}
process.stdout.write(`identity seam: browser from ${playwright.from}\n`);

/**
 * Build the page under test into a scratch directory rather than reading
 * `connector/dist/`.
 *
 * Two reasons, and the second is the one that bites. First, this must never
 * write `dist/` as a side effect of running a check. Second, a checked-in
 * `dist/` is exactly as old as the last person who remembered to rebuild it, and
 * a gate that reports on last week's bridge while the tree holds a broken one is
 * worse than no gate. Building here makes "the page under test carries the
 * bridge in this working tree" true by construction instead of by assertion.
 *
 * The viewer bundle it inlines comes from `viewer/dist/`, which this file does
 * not build and must not: `viewer/build.mjs` writes a generated Python asset
 * module that other work shares. So the viewer half is checked for the property
 * this file depends on rather than assumed — see `viewerUnderstandsIdentity`.
 */
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-identity-seam-'));
let appHtml;
let built;
try {
  built = buildApp({ out: join(scratch, 'mtrack-mcp-app.html') });
  appHtml = readFileSync(built.out, 'utf8');
} catch (error) {
  rmSync(scratch, { recursive: true, force: true });
  process.stderr.write(`identity seam: could not build the app page from connector/app/: ${error instanceof Error ? error.message : error}\n  run "npm install" in connector/, and "node viewer/build.mjs" if the viewer bundle is missing\n`);
  process.exit(2);
}
if (built.diagnosticPlaceholder) {
  rmSync(scratch, { recursive: true, force: true });
  process.stderr.write(`identity seam: the app built as the diagnostic placeholder (${built.diagnosticReason ?? 'no viewer bundle'}), which renders no viewer at all\n  run "node viewer/build.mjs" first\n`);
  process.exit(2);
}

const bundleBytes = readFileSync(BUNDLE);
const trueDigest = createHash('sha256').update(bundleBytes).digest('hex');
// Several chunks, so the real reassembly loop runs, but well inside the bridge's
// MAX_CHUNKS ceiling of 512.
const CHUNK_BYTES = Math.max(2048, Math.ceil(bundleBytes.byteLength / 8));
const chunks = [];
for (let offset = 0; offset < bundleBytes.byteLength; offset += CHUNK_BYTES) {
  const slice = bundleBytes.subarray(offset, offset + CHUNK_BYTES);
  chunks.push({ sourceBytes: slice.byteLength, data: slice.toString('base64') });
}
const bundleParsed = JSON.parse(bundleBytes.toString('utf8'));

function handleFor(sha256) {
  return {
    id: 'a'.repeat(64),
    bytes: bundleBytes.byteLength,
    sha256,
    chunkBytes: CHUNK_BYTES,
    nChunks: chunks.length,
    hasMovie: bundleParsed.movie != null,
    movieFrames: bundleParsed.movie?.n_frames ?? null,
  };
}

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
    process.stdout.write(`\nFAIL identity seam — ${failures.length} of ${results.length} checks failed\n`);
    process.exit(1);
  }
  process.stdout.write(`\nPASS identity seam — ${results.length} checks: an unverifiable bundle reaches the viewer as unverified, and only a real digest check opens the exports\n`);
}

/**
 * The viewer bundle this page inlines has to have the concept before any
 * assertion about it can mean anything.
 *
 * This is the vacuous-pass guard. Every scenario below reads the viewer's DOM
 * for an "unverified · view only" chip and for disabled export buttons. A viewer
 * built before those existed would render neither, and the negative scenarios
 * would then be checking that an absent feature is absent — green, and worth
 * nothing. Naming the strings here means a viewer that lost the gate fails this
 * check instead of quietly hollowing out the four below it.
 */
function viewerUnderstandsIdentity() {
  const wanted = ['identityVerified', 'exportsAvailable', 'unverified · view only'];
  const missing = wanted.filter(needle => !appHtml.includes(needle));
  return {
    ok: missing.length === 0,
    detail: missing.length === 0
      ? `the inlined viewer carries the identity gate (${wanted.map(w => JSON.stringify(w)).join(', ')})`
      : `the inlined viewer does not mention ${missing.map(w => JSON.stringify(w)).join(', ')} — every view-only assertion below would pass vacuously against it; rebuild the viewer`,
  };
}

/**
 * The fake host: the handshake, and `mt_viewer_chunk`. Nothing else, because
 * nothing else is on the path being tested.
 */
function hostPage(origin, handle, chunkMutation = null) {
  return `<!doctype html>
<meta charset="utf-8">
<title>fake Claude Science host</title>
<body>
<iframe id="app" src="${origin}app.html" style="width:1100px;height:760px;border:0"></iframe>
<script>
window.__handle = ${JSON.stringify(handle)};
window.__chunkMutation = ${JSON.stringify(chunkMutation)};
window.__initialized = false;
window.__chunkCalls = 0;
window.__badRequests = [];
const frame = document.getElementById('app');
const send = (message) => frame.contentWindow.postMessage(message, '*');
window.addEventListener('message', (event) => {
  const message = event.data;
  if (!message || message.jsonrpc !== '2.0') return;
  if (message.method === 'ui/initialize') {
    send({ jsonrpc: '2.0', id: message.id, result: {
      protocolVersion: message.params.protocolVersion,
      hostInfo: { name: 'mtrack-identity-seam', version: '1.0.0' },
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
      if (args.bundle_id !== window.__handle.id
          || !Number.isInteger(args.index)
          || args.index < 0 || args.index >= window.__handle.nChunks) {
        window.__badRequests.push(JSON.stringify(args));
        send({ jsonrpc: '2.0', id: message.id, error: { code: -32602, message: 'unexpected mt_viewer_chunk arguments' } });
        return;
      }
      window.__chunkCalls += 1;
      window.__chunkFromNode(args.index).then(function (chunk) {
        const payload = {
          schema: 'mtrack.mcp.chunk.v1',
          bundleId: window.__handle.id,
          index: args.index,
          nChunks: window.__handle.nChunks,
          totalBytes: window.__handle.bytes,
          sourceBytes: chunk.sourceBytes,
          encoding: 'base64',
          data: chunk.data,
        };
        if (window.__chunkMutation === 'wrong-index' && args.index === 0) {
          payload.index = 1;
        }
        send({ jsonrpc: '2.0', id: message.id, result: {
          content: [{ type: 'text', text: 'chunk ' + args.index }],
          structuredContent: payload,
        }});
      });
      return;
    }
    send({ jsonrpc: '2.0', id: message.id, error: { code: -32601, message: 'this host proxies mt_viewer_chunk only' } });
    return;
  }
  if (message.id !== undefined) send({ jsonrpc: '2.0', id: message.id, result: {} });
});
window.__sendToolResult = (result) => {
  send({ jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: result });
};
</script>
</body>`;
}

/**
 * Record what the bridge actually hands the viewer.
 *
 * The DOM assertions below are what a user would notice, and they are the ones
 * that matter — but on their own they can only say "the viewer ended up
 * view-only", not "the bridge told it the truth". A viewer that failed closed
 * for an unrelated reason would look identical. So this intercepts the seam
 * itself: `window.mtrackViewer` is a plain global the viewer bundle assigns, so
 * a property setter catches the assignment and hands back a proxy that records
 * every `mount`/`update` argument list before forwarding it untouched.
 *
 * Recorded as scalars rather than as a serialised object on purpose:
 * `JSON.stringify` erases the difference between `{ identityVerified: undefined }`
 * and `{}`, and that difference is a distinct row of the truth table the viewer
 * applies.
 */
function runtimeSpy() {
  const calls = [];
  globalThis.__mtrackRuntimeCalls = calls;
  const describe = (name, args) => {
    const bundle = name === 'mount' ? args[1] : args[0];
    const options = name === 'mount' ? args[3] : args[2];
    const field = options && typeof options === 'object'
      ? Object.prototype.hasOwnProperty.call(options, 'identityVerified')
      : false;
    const value = field ? options.identityVerified : undefined;
    calls.push({
      call: name,
      hasBundle: bundle !== null && bundle !== undefined,
      optionsType: options === null ? 'null' : typeof options,
      hasField: field,
      valueType: value === null ? 'null' : typeof value,
      value: String(value),
    });
  };
  const instrument = (runtime) => {
    if (!runtime || typeof runtime !== 'object') return runtime;
    return new Proxy(runtime, {
      get(target, property, receiver) {
        const inner = Reflect.get(target, property, receiver);
        if ((property === 'mount' || property === 'update') && typeof inner === 'function') {
          return function (...args) {
            describe(property, args);
            return inner.apply(this === receiver ? target : this, args);
          };
        }
        return inner;
      },
    });
  };
  let held;
  Object.defineProperty(globalThis, 'mtrackViewer', {
    configurable: true,
    get: () => held,
    set: (value) => { held = instrument(value); },
  });
}

const trackResult = handle => ({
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
    bundle: handle,
    visibleMountConfirmed: false,
    notes: ['identity seam fixture'],
  },
});

/**
 * The other half of the contract this fix depends on.
 *
 * The bridge's fix is only correct because a boolean `false` at
 * `window.mtrackViewer.mount()` means view-only and a boolean `true` means
 * verified. That policy is not the bridge's to define — `viewer/src/app.js`
 * forwards the option and `viewer/src/model.js` decides — and the two ends have
 * been out of step before: `app.js` coerced with `!!`, which turned the honest
 * string `'unavailable'` into `true` in one direction *and* "options present,
 * field absent" into `false` in the other.
 *
 * The full table is already pinned at `buildModel` by
 * `viewer/precision-check.mjs`. What was pinned nowhere is the same table
 * through the runtime's public entry point, which is the only thing the bridge
 * can actually call. So it is pinned here, in the file that depends on it.
 *
 * Read this table before changing it. Absent means verified — a caller holding
 * the bundle and expressing no opinion is the trusted local case, and every
 * offline gate relies on it. That is *not* a licence for a caller that tried to
 * verify and failed to say nothing: the bridge must pass an explicit `false`,
 * which is what the scenarios above require of it.
 *
 * The option objects are built inside the page rather than passed in, because
 * `{ identityVerified: undefined }` and `{}` do not reliably survive the trip
 * across the driver, and they are two separate rows of this table.
 */
const MOUNT_TABLE = [
  { tag: 'none', label: 'no options at all', verified: true },
  { tag: 'empty', label: 'an empty options object', verified: true },
  { tag: 'absent-field', label: 'a present options object with an absent field', verified: true },
  { tag: 'true', label: 'the boolean true', verified: true },
  { tag: 'false', label: 'the boolean false', verified: false },
  { tag: 'verified-string', label: "the string 'verified'", verified: false },
  { tag: 'unavailable-string', label: "the string 'unavailable'", verified: false },
  { tag: 'empty-string', label: 'the empty string', verified: false },
  { tag: 'null', label: 'null', verified: false },
  { tag: 'zero', label: '0', verified: false },
  { tag: 'one', label: '1', verified: false },
  { tag: 'object', label: 'a truthy object', verified: false },
];

async function runMountTable() {
  const browser = await chromium.launch({ args: ['--single-process'] });
  const page = await browser.newPage({ viewport: { width: 1200, height: 820 } });
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(String(error)));
  await page.route('**/*', async route => {
    const url = route.request().url();
    if (url === `${SECURE}host.html`) {
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: hostPage(SECURE, handleFor(trueDigest)) });
    }
    if (url === `${SECURE}app.html`) {
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: appHtml });
    }
    return route.abort();
  });
  await page.exposeFunction('__chunkFromNode', index => chunks[index]);
  try {
    await page.goto(`${SECURE}host.html`, { waitUntil: 'load' });
    const frame = page.frames().find(candidate => candidate.url() === `${SECURE}app.html`);
    if (!frame) throw new Error('the app frame never appeared');
    await frame.waitForFunction(() => typeof window.mtrackViewer?.mount === 'function', null, { timeout: 30_000 });
    return await frame.evaluate(({ bundle, table }) => {
      const build = tag => ({
        none: undefined,
        empty: {},
        'absent-field': { identityVerified: undefined },
        true: { identityVerified: true },
        false: { identityVerified: false },
        'verified-string': { identityVerified: 'verified' },
        'unavailable-string': { identityVerified: 'unavailable' },
        'empty-string': { identityVerified: '' },
        null: { identityVerified: null },
        zero: { identityVerified: 0 },
        one: { identityVerified: 1 },
        object: { identityVerified: { ok: true } },
      })[tag];
      const flatten = text => (text ?? '').replace(/\s+/gu, ' ').trim();
      const out = [];
      for (const row of table) {
        const root = document.getElementById('mtrack-root');
        window.mtrackViewer.mount(root, bundle, 'identity truth table', build(row.tag));
        const chips = Array.from(document.querySelectorAll('#mtrack-root .chip'), chip => flatten(chip.textContent));
        const buttons = Array.from(
          // The Export tab's track-table and frame rows: the header has one Export
          // control that opens that tab and saves nothing itself.
          document.querySelectorAll('#mtrack-root [data-export="tracks"] button.btn, #mtrack-root [data-export="png"] button.btn'),
          button => ({ text: flatten(button.closest('[data-export]')?.querySelector('.xfmt')?.textContent), disabled: button.disabled }),
        );
        out.push({
          tag: row.tag,
          rows: document.querySelectorAll('#mtrack-root .tr').length,
          unverifiedChip: chips.some(chip => /unverified/iu.test(chip)),
          buttons,
        });
      }
      return out;
    }, { bundle: bundleParsed, table: MOUNT_TABLE });
  } finally {
    await browser.close();
    if (pageErrors.length > 0) {
      check('the mount truth table ran without page errors', false, pageErrors.slice(0, 2).join(' | '));
    }
  }
}

/**
 * Load the app under one set of conditions and report everything observable.
 *
 * `removeSubtle` is the second way to reach the same state as an insecure
 * origin. Both are run: the origin is the faithful reproduction of how this
 * happens in the wild, and the deletion is the one that keeps reproducing it if
 * Chromium ever changes which origins get the API.
 */
async function run({ label, origin, removeSubtle, sha256, chunkMutation = null }) {
  const handle = handleFor(sha256);
  // A browser per scenario, not a page per scenario. `--single-process` puts the
  // renderer in the browser process, and closing its last page takes the whole
  // thing down with it, so the second scenario would open a page on a corpse.
  const browser = await chromium.launch({ args: ['--single-process'] });
  const page = await browser.newPage({ viewport: { width: 1200, height: 820 } });
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(String(error)));
  page.on('console', message => {
    if (message.type() === 'error') pageErrors.push(`console: ${message.text()}`);
  });
  await page.addInitScript(runtimeSpy);
  if (removeSubtle) {
    await page.addInitScript(() => {
      // The shape an insecure context has: `crypto` itself is there, only
      // `subtle` is missing. Deleting the whole object would test a different
      // and easier failure.
      try {
        Object.defineProperty(globalThis.crypto, 'subtle', {
          configurable: true, get: () => undefined,
        });
      } catch {
        // Nothing to do; the precondition check below is what reports it.
      }
    });
  }
  const external = [];
  await page.route('**/*', async route => {
    const url = route.request().url();
    if (url === `${origin}host.html`) {
      return route.fulfill({
        contentType: 'text/html; charset=utf-8',
        body: hostPage(origin, handle, chunkMutation),
      });
    }
    if (url === `${origin}app.html`) {
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: appHtml });
    }
    external.push(url);
    return route.abort();
  });
  await page.exposeFunction('__chunkFromNode', index => chunks[index]);

  try {
    await page.goto(`${origin}host.html`, { waitUntil: 'load' });
    await page.waitForFunction(() => window.__initialized === true, null, { timeout: 30_000 });
    await page.evaluate(result => window.__sendToolResult(result), trackResult(handle));
    // Settle on a terminal state rather than on a fixed sleep: `ready` for the
    // two that mount, `error` for the digest mismatch.
    try {
      await page.waitForFunction(
        () => {
          const document_ = document.getElementById('app')?.contentDocument;
          const state = document_?.documentElement?.dataset?.mtrackState;
          return state === 'ready' || state === 'error';
        },
        null,
        { timeout: 30_000 },
      );
    } catch {
      // The observation below carries whatever state it did reach into the
      // failure message, which says more than a timeout would.
    }
    await page.waitForTimeout(400);

    const frame = page.frames().find(candidate => candidate.url() === `${origin}app.html`);
    if (!frame) throw new Error('the app frame never appeared');
    const observed = await frame.evaluate(() => {
      const flatten = text => (text ?? '').replace(/\s+/gu, ' ').trim();
      const chips = Array.from(document.querySelectorAll('#mtrack-root .chip'), chip => flatten(chip.textContent));
      const exportButtons = Array.from(
        // The Export tab's track-table and frame rows: the header has one Export
        // control that opens that tab and saves nothing itself.
        document.querySelectorAll('#mtrack-root [data-export="tracks"] button.btn, #mtrack-root [data-export="png"] button.btn'),
        button => ({ text: flatten(button.closest('[data-export]')?.querySelector('.xfmt')?.textContent), disabled: button.disabled }),
      );
      return {
        secureContext: window.isSecureContext,
        subtle: typeof globalThis.crypto?.subtle,
        state: document.documentElement.dataset.mtrackState ?? null,
        message: flatten(document.documentElement.dataset.mtrackMessage).slice(0, 200),
        canvases: document.querySelectorAll('#mtrack-root canvas').length,
        rows: document.querySelectorAll('#mtrack-root .tr').length,
        chips,
        unverifiedChip: chips.some(chip => /unverified/iu.test(chip)),
        exportButtons,
        calls: globalThis.__mtrackRuntimeCalls ?? null,
      };
    });
    return { label, ...observed, pageErrors, external, chunkCalls: await page.evaluate(() => window.__chunkCalls) };
  } finally {
    await browser.close();
  }
}

/** The bundle-carrying seam call, which is the one whose options decide this. */
function bundleCall(observed) {
  return (observed.calls ?? []).filter(call => call.hasBundle).at(-1) ?? null;
}

const freshness = viewerUnderstandsIdentity();
check('the viewer it embeds has an identity gate to exercise', freshness.ok, freshness.detail);
if (!freshness.ok) report();

process.stdout.write(
  `identity seam: ${basename(BUNDLE)} (${bundleBytes.byteLength} bytes, ${chunks.length} chunks), app page built from connector/app/ (sha256 ${built.sha256.slice(0, 12)}…)\n`,
);

const { chromium } = playwright.module;
// Chromium cannot register its secondary-process Mach rendezvous service in the
// Claude Science sandbox; viewer/save-seam.mjs and connector/app-smoke.mjs use
// the same workaround so real-browser gates can run here.
const browser = await chromium.launch({ args: ['--single-process'] });
try {
  /* ── the control ─────────────────────────────────────────────────────
   *
   * A secure context and bytes that match their hash. This is the only
   * combination that may open an export, and it has to be shown working, or
   * "everything is view-only" would pass every negative check below. */
  const verified = await run({ label: 'secure context', origin: SECURE, removeSubtle: false, sha256: trueDigest });
  check('the control really did have crypto.subtle',
    verified.secureContext === true && verified.subtle === 'object',
    `isSecureContext=${verified.secureContext}, typeof crypto.subtle=${verified.subtle}`);

  const verifiedCall = bundleCall(verified);
  check('a verified bundle is passed to the viewer as identityVerified: true',
    verifiedCall?.hasField === true && verifiedCall.valueType === 'boolean' && verifiedCall.value === 'true',
    verifiedCall
      ? `the bridge called ${verifiedCall.call}() with identityVerified=${verifiedCall.value} (${verifiedCall.valueType})`
      : `the bridge never handed the viewer a bundle; calls were ${JSON.stringify(verified.calls)}`);

  const verifiedExports = verified.exportButtons.filter(button => !button.disabled);
  check('a verified bundle renders with its exports open',
    verified.state === 'ready' && verified.rows > 0 && verified.unverifiedChip === false
      && verified.exportButtons.length > 0 && verifiedExports.length === verified.exportButtons.length,
    `state=${verified.state}, rows=${verified.rows}, unverified chip=${verified.unverifiedChip}, buttons=${JSON.stringify(verified.exportButtons)}`);

  /*
   * In an insecure context `crypto.subtle` is unavailable. The bridge must treat the
   * bundle identity as unverified even when the supplied digest is correct.
   */
  for (const scenario of [
    { label: 'insecure origin', origin: INSECURE, removeSubtle: false },
    { label: 'crypto.subtle removed', origin: SECURE, removeSubtle: true },
  ]) {
    const it = await run({ ...scenario, sha256: trueDigest });
    const where = `[${it.label}]`;

    // Without this the three checks under it could all pass on a page that had
    // `crypto.subtle` the whole time and simply verified normally.
    check(`${where} the condition was actually reproduced`,
      it.subtle === 'undefined',
      `isSecureContext=${it.secureContext}, typeof crypto.subtle=${it.subtle}`
        + (it.subtle === 'undefined' ? '' : ' — this scenario no longer creates the state it exists to test, so nothing below it means anything'));

    const call = bundleCall(it);
    check(`${where} the bridge tells the viewer the identity was not verified`,
      call?.hasField === true && call.valueType === 'boolean' && call.value === 'false',
      call
        ? `the bridge called ${call.call}() with identityVerified=${call.value} (${call.valueType})`
          + (call.value === 'false' ? '' : ' — an unchecked bundle was announced as checked')
        : `the bridge never handed the viewer a bundle; calls were ${JSON.stringify(it.calls)}`);

    // An unverifiable bundle is view-only, not invisible. Losing the data
    // entirely would be a different bug wearing this fix as a disguise.
    const disabled = it.exportButtons.filter(button => button.disabled);
    check(`${where} the result is still readable, and read-only`,
      it.state === 'ready' && it.rows > 0 && it.unverifiedChip === true
        && it.exportButtons.length > 0 && disabled.length === it.exportButtons.length,
      `state=${it.state}, rows=${it.rows}, unverified chip=${it.unverifiedChip}, buttons=${JSON.stringify(it.exportButtons)}`);

    check(`${where} the bundle still transferred and the page stayed quiet`,
      it.chunkCalls === chunks.length && it.pageErrors.length === 0 && it.external.length === 0,
      `${it.chunkCalls} of ${chunks.length} chunks, errors: ${it.pageErrors.slice(0, 2).join(' | ') || 'none'}, external: ${it.external.slice(0, 2).join(', ') || 'none'}`);
  }

  /* The no-Web-Crypto fallback is still bound to the transport envelope. It
   * may display the requested bytes read-only; it must never treat a different
   * index as those bytes merely because no digest implementation is available. */
  const badEnvelope = await run({
    label: 'wrong chunk index without crypto.subtle',
    origin: SECURE,
    removeSubtle: true,
    sha256: trueDigest,
    chunkMutation: 'wrong-index',
  });
  check('[wrong chunk index without crypto.subtle] the fallback condition was reproduced',
    badEnvelope.subtle === 'undefined',
    `typeof crypto.subtle=${badEnvelope.subtle}`);
  check('[wrong chunk index without crypto.subtle] the response is refused before fallback display',
    badEnvelope.state === 'error' && badEnvelope.canvases === 0 && badEnvelope.rows === 0
      && bundleCall(badEnvelope) === null && /chunk index 1.*chunk 0 was requested/iu.test(badEnvelope.message),
    `state=${badEnvelope.state}, canvases=${badEnvelope.canvases}, rows=${badEnvelope.rows}, `
      + `seam call=${JSON.stringify(bundleCall(badEnvelope))}, message=${JSON.stringify(badEnvelope.message)}`);

  /* ── the line that must not move ─────────────────────────────────────
   *
   * A hash that disagrees is not the same thing as a hash nobody could compute.
   * Bytes that fail their check are wrong data, and wrong data is worse than no
   * data, so that case is fatal and stays fatal. It is put here because it is
   * exactly what a careless version of this fix breaks: wrapping the verify call
   * in a catch that falls back to `'unavailable'` would turn every corrupted
   * bundle into a quietly view-only one, and every check above would still
   * pass. */
  const mismatch = await run({
    label: 'digest mismatch', origin: SECURE, removeSubtle: false, sha256: 'b'.repeat(64),
  });
  check('a bundle whose bytes disagree with its hash is refused outright',
    mismatch.state === 'error' && mismatch.canvases === 0 && mismatch.rows === 0
      && bundleCall(mismatch) === null && /integrity/iu.test(mismatch.message),
    `state=${mismatch.state}, canvases=${mismatch.canvases}, rows=${mismatch.rows}, seam calls with a bundle=${JSON.stringify(bundleCall(mismatch))}, message=${JSON.stringify(mismatch.message)}`);

  /* ── the contract the fix above rests on ────────────────────────────── */
  const table = await runMountTable();
  check('the mount truth table ran every row',
    table.length === MOUNT_TABLE.length && table.every(row => row.rows > 0),
    `${table.length} of ${MOUNT_TABLE.length} rows, track rows per mount: ${table.map(row => row.rows).join(',')}`
      + (table.every(row => row.rows > 0) ? '' : ' — a mount that rendered nothing cannot report on the exports it did not draw'));
  for (const expected of MOUNT_TABLE) {
    const got = table.find(row => row.tag === expected.tag);
    const enabled = (got?.buttons ?? []).filter(button => !button.disabled).length;
    const total = got?.buttons?.length ?? 0;
    const isVerified = total > 0 && enabled === total && got.unverifiedChip === false;
    const isViewOnly = total > 0 && enabled === 0 && got.unverifiedChip === true;
    check(`mount() given ${expected.label} is ${expected.verified ? 'verified' : 'view-only'}`,
      expected.verified ? isVerified : isViewOnly,
      got
        ? `${enabled} of ${total} export buttons enabled, unverified chip=${got.unverifiedChip}`
          + (isVerified || isViewOnly ? '' : ' — neither cleanly verified nor cleanly view-only')
        : 'the row did not run');
  }
} finally {
  await browser.close();
  rmSync(scratch, { recursive: true, force: true });
}

report();

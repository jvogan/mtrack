#!/usr/bin/env node
// Exercises the viewer's `mtrack:save` host seam in a real built viewer.
//
// The host contract has an important synchronous edge: an ordinary browser has
// no listener, so a save must fall through to download immediately; a host that
// calls claim() during dispatch may answer asynchronously. This gate covers
// both sides, host success and failure, a silent claimed request, the two JSON
// payload schemas, the title row's File menu route, the scope the File menu
// attaches to its tables, and the kind attached to every reachable save control.
//
// A tab opens the closed drawer. The title row's File menu (the curation log, ground truth and the tables'
// scope sit under its "More"), editing is always live (no Curate mode), Verify
// is the v key, and replies to an action are the status line's, for 6 s.
//
// Playwright is resolved beside the caller first, then from MTRACK_PLAYWRIGHT,
// then from the connector's declared development dependency. A missing browser
// exits 3 unless --allow-skip explicitly accepts the coverage gap.
//
// Usage:
//   node viewer/save-seam.mjs [--allow-skip] <viewer.html>
//   node viewer/save-seam.mjs --falsify <check> <viewer.html>
//
// Falsification targets:
//   no-host, host-success, host-failure, host-timeout, payload-schemas, kind-routing

import { existsSync } from 'node:fs';
import { basename, dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FAST_FALLBACK_LIMIT_MS = 1000;
const SHORT_HOST_TIMEOUT_MS = 250;
const HOST_SAVE_KINDS = new Set([
  'curation',
  'groundtruth',
  'tracks_table_csv',
  'tracks_csv',
  'points_csv',
  'segments_csv',
  'summary_csv',
]);
// Table kinds carry the File menu's scope; the other kinds never do.
const SCOPED_KINDS = new Set(['tracks_csv', 'points_csv', 'segments_csv', 'summary_csv']);
const SAVE_SCOPES = new Set(['all', 'non_rejected', 'marked']);
const SAVE_CONTROL_SELECTOR = 'button[aria-label^="save " i]';

const FILE_BUTTON = '.hdr button.file-btn';
const FILE_MENU = '#mtrack-app .popover.file-pop';
// A file's Save is the first button of its row in the File menu, found by the
// row's own data attribute; Copy is the second.
const saveIn = (id) => FILE_MENU + ' .xrow[data-export="' + id + '"] > button:first-of-type';

// Every file is a row of the File menu; the curation log and ground truth sit
// under its "More".
const ARTIFACTS = {
  curation: {
    selector: saveIn('curation'),
    kind: 'curation',
    fileMenu: true,
    more: true,
  },
  groundtruth: {
    selector: saveIn('groundtruth'),
    kind: 'groundtruth',
    fileMenu: true,
    more: true,
  },
  tracks: {
    selector: saveIn('tracks'),
    kind: 'tracks_csv',
    scope: 'all',
    fileMenu: true,
  },
  points: {
    selector: saveIn('points'),
    kind: 'points_csv',
    scope: 'all',
    fileMenu: true,
  },
  summary: {
    selector: saveIn('summary'),
    kind: 'summary_csv',
    scope: 'all',
    fileMenu: true,
  },
};

// The track table reached the way a reader reaches it without editing
// anything: the title row's File opens the menu, and the row saves.
const HEADER_CSV = {
  selector: saveIn('tracks'),
  kind: 'tracks_csv',
  scope: 'all',
  fileMenu: true,
};

const falsificationTargets = new Set([
  'no-host',
  'host-success',
  'host-failure',
  'host-timeout',
  'payload-schemas',
  'kind-routing',
]);

const argv = process.argv.slice(2);
let falsify = null;
let allowSkip = false;
const files = [];
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--falsify') {
    falsify = argv[++i] || '';
    continue;
  }
  if (argv[i] === '--allow-skip') {
    allowSkip = true;
    continue;
  }
  files.push(argv[i]);
}

if (files.length !== 1 || (falsify !== null && !falsificationTargets.has(falsify))) {
  process.stderr.write('usage: node viewer/save-seam.mjs [--allow-skip] [--falsify <check>] <viewer.html>\n');
  process.exit(2);
}

const file = resolve(files[0]);
if (!existsSync(file)) {
  process.stdout.write('FAIL ' + basename(file) + ': file does not exist\n');
  process.exit(1);
}
const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'viewer save seam',
    reason: playwright.reason,
    allowSkip,
    gap: 'the host save contract was not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write(`viewer save seam: browser from ${playwright.from}\n`);
const { chromium } = playwright.module;
const url = pathToFileURL(file).href;

// The managed macOS workspace denies Chromium's Mach rendezvous registration
// for child processes. Single-process mode keeps this gate runnable there while
// still exercising Chromium's real DOM, event, download and accessibility
// behavior. Each scenario gets a fresh page, which isolates its host listeners
// and deliberately abandoned timeout promises.
const browser = await chromium.launch({ args: ['--single-process'] });
const context = await browser.newContext({
  acceptDownloads: true,
  viewport: { width: 1440, height: 900 },
});

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function withViewer(options, drive) {
  const page = await context.newPage();

  if (options.shortHostTimeout) {
    // Exercise the real timeout branch without making this gate take 20 s.
    // Only the host-save delay is shortened; the built constant and its
    // user-facing "20 s" explanation remain untouched.
    await page.addInitScript((shortDelay) => {
      const nativeSetTimeout = window.setTimeout.bind(window);
      window.setTimeout = (fn, delay, ...args) => nativeSetTimeout(
        fn,
        delay === 20000 ? shortDelay : delay,
        ...args
      );
    }, SHORT_HOST_TIMEOUT_MS);
  }

  const pageErrors = [];
  const consoleErrors = [];
  const external = [];
  page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('request', (request) => {
    if (!/^(file|data|blob):/.test(request.url())) external.push(request.url());
  });

  let value;
  let thrown = null;
  try {
    await page.goto(url, { waitUntil: 'load' });
    await page.waitForSelector('div.tr', { state: 'attached', timeout: 5000 });
    await openTracks(page);
    value = await drive(page);
  } catch (err) {
    thrown = err;
  }

  const runtimeProblems = [];
  if (pageErrors.length) runtimeProblems.push('page errors: ' + pageErrors.join(' | '));
  if (consoleErrors.length) runtimeProblems.push('console errors: ' + consoleErrors.join(' | '));
  if (external.length) runtimeProblems.push('non-local requests: ' + external.join(', '));
  await page.close();

  if (thrown) throw thrown;
  if (runtimeProblems.length) throw new Error(runtimeProblems.join('; '));
  return value;
}

/** The drawer at its Tracks tab: closed by default, opened by
 *  its tab. */
async function openTracks(page) {
  const open = await page.evaluate(() =>
    !!document.querySelector('#mtrack-app.drawer-open')
      && document.querySelector('#tab-tracks')?.getAttribute('aria-selected') === 'true');
  if (!open) await page.locator('#tab-tracks').click();
  await page.waitForSelector('div.tr', { state: 'visible', timeout: 5000 });
}

/** The title row's File menu, and its "More" when a file sits under it. */
async function openFileMenu(page, more = false) {
  const menu = page.locator(FILE_MENU);
  if (!(await menu.isVisible())) {
    const button = page.locator(FILE_BUTTON);
    assert(await button.count(), 'the title row has no File button');
    await button.click();
    await menu.waitFor({ state: 'visible', timeout: 2000 });
  }
  if (more) {
    const details = page.locator(FILE_MENU + ' details.file-more');
    if (!(await details.evaluate((node) => node.open))) await details.locator('summary').click();
  }
}

async function closeFileMenu(page) {
  if (await page.locator(FILE_MENU).isVisible()) await page.locator(FILE_BUTTON).click();
  await page.locator(FILE_MENU).waitFor({ state: 'hidden', timeout: 2000 });
}

/** Select the first unreviewed row and press v to verify it. The first row
 *  may already be verified, in which case v would undo verification. */
async function verifyUnreviewed(page) {
  await closeFileMenu(page);
  await openTracks(page);
  await page.locator('div.tr[data-status="unreviewed"]').first().click();
  await page.keyboard.press('v');
}

async function prepareCuration(page) {
  await verifyUnreviewed(page);
  await page.waitForFunction(
    ([curationSelector, groundtruthSelector]) => {
      const curation = document.querySelector(curationSelector);
      const groundtruth = document.querySelector(groundtruthSelector);
      return !!curation && !!groundtruth && !curation.disabled && !groundtruth.disabled;
    },
    [ARTIFACTS.curation.selector, ARTIFACTS.groundtruth.selector],
    { timeout: 3000 }
  );
  // The first Save of the curation log asks for the curator's name in the
  // File menu and saves nothing; a person types it and saves again. Name the
  // curator here, before any host listens, so each curation save below is one
  // click and one event.
  await openFileMenu(page, true);
  await page.locator(ARTIFACTS.curation.selector).click();
  const name = page.locator(FILE_MENU + ' .file-curator input');
  await name.waitFor({ state: 'visible', timeout: 2000 });
  await name.fill('save-seam gate');
  await closeFileMenu(page);
}

async function installHost(page, mode, response = {}) {
  await page.evaluate(({ mode, response }) => {
    window.__mtrackSaveEvents = [];
    window.__mtrackSaveResponders = [];
    window.__mtrackLateRespond = null;
    window.addEventListener('mtrack:save', (event) => {
      const d = event.detail || {};
      window.__mtrackSaveEvents.push({
        schema: d.schema,
        kind: d.kind,
        scope: d.scope,
        name: d.name,
        mime: d.mime,
        text: d.text,
      });
      if (typeof d.claim === 'function') d.claim();
      if (typeof d.respond !== 'function') return;
      window.__mtrackSaveResponders.push(d.respond);
      window.__mtrackLateRespond = d.respond;
      if (mode === 'success') {
        setTimeout(() => d.respond({ ok: true, path: response.path }), 0);
      } else if (mode === 'failure') {
        setTimeout(() => d.respond({ ok: false, error: response.error }), 0);
      }
    });
  }, { mode, response });
}

async function eventCount(page) {
  return page.evaluate(() => (window.__mtrackSaveEvents || []).length);
}

async function clickAndCapture(page, artifact) {
  if (artifact.fileMenu) await openFileMenu(page, artifact.more);
  const before = await eventCount(page);
  const button = page.locator(artifact.selector);
  assert(await button.count(), 'save button not found: ' + artifact.selector);
  await button.click();
  await page.waitForFunction(
    (count) => (window.__mtrackSaveEvents || []).length > count,
    before,
    { timeout: 2000 }
  );
  await page.waitForTimeout(30);
  return page.evaluate((index) => window.__mtrackSaveEvents[index], before);
}

async function readFeedback(page) {
  return page.evaluate(() => {
    // The status line receives every export report, whichever control
    // started it. A reply clears after 6 s, so it is read straight after.
    const say = document.querySelector('.curate-say');
    const handoff = document.querySelector('.handoff');
    const textarea = document.querySelector('.handoff-text');
    return {
      announcement: say ? say.querySelector('.say-text')?.textContent || '' : '',
      announcementClass: say ? say.className : '',
      handoffShown: !!handoff && !handoff.hidden,
      handoffTitle: handoff?.querySelector('.handoff-title')?.textContent || '',
      handoffText: textarea ? textarea.value : '',
      copyLabel: handoff?.querySelector('button[aria-label="Copy the text above to the clipboard"] .txt')
        ?.textContent || '',
    };
  });
}

const checks = [
  {
    id: 'no-host',
    name: 'no host — immediate ordinary download',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      if (falsify === 'no-host') await installHost(page, 'silent');

      await openFileMenu(page);
      const downloadPending = page.waitForEvent('download', { timeout: 1500 });
      const started = performance.now();
      await page.locator(ARTIFACTS.tracks.selector).click();
      const download = await downloadPending;
      const elapsedMs = Math.round(performance.now() - started);

      assert(download, 'ordinary download/handoff path produced no download');
      assert(
        elapsedMs < FAST_FALLBACK_LIMIT_MS,
        'no-host delivery took ' + elapsedMs + ' ms; expected < ' + FAST_FALLBACK_LIMIT_MS + ' ms'
      );
      return 'download=' + download.suggestedFilename() + ', elapsed=' + elapsedMs + ' ms';
    }),
  },
  {
    id: 'host-success',
    name: 'host claims and succeeds',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      const path = '/somewhere/x.curation.json';
      await installHost(
        page,
        falsify === 'host-success' ? 'failure' : 'success',
        falsify === 'host-success' ? { error: 'deliberate refusal' } : { path }
      );
      await clickAndCapture(page, ARTIFACTS.curation);
      const feedback = await readFeedback(page);

      assert(feedback.announcement.includes(path), 'success announcement did not name ' + path);
      assert(!/\b(?:warn|err)\b/.test(feedback.announcementClass), 'success announcement was warning-toned');
      assert(!feedback.handoffShown, 'success unexpectedly opened the copy-out textarea');
      return 'path=' + path + ', class=' + feedback.announcementClass;
    }),
  },
  {
    id: 'host-stale-curation',
    name: 'older host save cannot clear newer curation',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      await installHost(page, 'silent');
      const received = await clickAndCapture(page, ARTIFACTS.curation);
      await verifyUnreviewed(page);
      const before = await page.evaluate(() => window.mtrackViewer.curationState());
      await page.evaluate(() => window.__mtrackLateRespond({
        ok: true,
        path: '/saved/older.curation.json',
      }));
      await page.waitForFunction(
        () => (document.querySelector('.curate-say .say-text')?.textContent || '')
          .includes('Newer edits remain unsaved'),
      );
      const after = await page.evaluate(() => window.mtrackViewer.curationState());
      const exported = JSON.parse(received.text);
      const feedback = await readFeedback(page);
      assert(exported.operations.length === 1,
        'delayed fixture did not export the one-operation snapshot');
      assert(before.dirty && before.nOperations === 2,
        'second curation edit did not become dirty while save was pending');
      assert(after.dirty && after.nOperations === 2,
        'older host-save success cleared or replaced newer curation state');
      assert(/\bwarn\b/.test(feedback.announcementClass),
        'saved older snapshot with newer unsaved edits was not warning-toned');
      assert(feedback.announcement.includes('Curation log: 1 operation'),
        'save announcement described current state instead of exported snapshot');
      return 'saved 1-op snapshot; retained dirty 2-op state';
    }),
  },
  {
    id: 'host-failure',
    name: 'host claims and fails',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      const reason = 'directory is read-only';
      await installHost(
        page,
        falsify === 'host-failure' ? 'success' : 'failure',
        falsify === 'host-failure' ? { path: '/wrongly/saved.csv' } : { error: reason }
      );
      const received = await clickAndCapture(page, ARTIFACTS.tracks);
      const feedback = await readFeedback(page);

      assert(/\bwarn\b/.test(feedback.announcementClass), 'host failure was not warning-toned');
      assert(feedback.announcement.includes(reason), 'host failure omitted its reason: ' + reason);
      assert(feedback.handoffShown, 'host failure did not open the copy-out textarea');
      assert(feedback.handoffText === received.text, 'copy-out textarea did not preserve the exact payload');
      assert(
        await page.locator('.handoff-text').evaluate((node) => document.activeElement === node),
        'host failure did not move focus to its copy-out text',
      );
      await page.getByRole('button', { name: 'Hide the export text' }).click();
      assert(
        await page.locator(ARTIFACTS.tracks.selector).evaluate(
          (node) => document.activeElement === node,
        ),
        'closing host-failure copy-out did not return focus to its save control',
      );
      return 'reason preserved, copy-out=' + feedback.handoffText.length +
        ' chars, focus returned';
    }),
  },
  {
    id: 'host-overlap',
    name: 'latest overlapping export owns feedback and copy-out',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      await installHost(page, 'silent');
      const olderTracks = await clickAndCapture(page, ARTIFACTS.tracks);
      const newerPoints = await clickAndCapture(page, ARTIFACTS.points);
      await page.evaluate(() => window.__mtrackSaveResponders[1]({
        ok: false,
        error: 'newer points denied',
      }));
      await page.waitForFunction(() =>
        (document.querySelector('.handoff-title')?.textContent || '').includes('_points_all.csv'));
      const afterNew = await readFeedback(page);
      await page.evaluate(() => window.__mtrackSaveResponders[0]({
        ok: false,
        error: 'older tracks denied',
      }));
      await page.waitForTimeout(80);
      const afterOld = await readFeedback(page);
      assert(afterOld.handoffTitle === afterNew.handoffTitle,
        'older host response replaced newer handoff: ' + JSON.stringify({ afterNew, afterOld }));
      assert(afterOld.handoffText === newerPoints.text && afterOld.handoffText !== olderTracks.text,
        'copy-out did not retain the latest requested payload');
      assert(afterOld.announcement.includes('newer points denied') &&
        !afterOld.announcement.includes('older tracks denied'),
      'older host response replaced newer live feedback: ' + afterOld.announcement);

      // The copy fallback is asynchronous too. If its older clipboard request
      // settles after another export replaces the panel, it must not label the
      // newer payload as copied.
      await page.evaluate(() => {
        document.execCommand = () => false;
        window.__mtrackCopyResolve = null;
        Object.defineProperty(navigator, 'clipboard', {
          configurable: true,
          value: {
            writeText() {
              return new Promise((resolve) => { window.__mtrackCopyResolve = resolve; });
            },
          },
        });
      });
      await page.getByRole('button', { name: 'Copy the text above to the clipboard' }).click();
      await clickAndCapture(page, ARTIFACTS.tracks);
      await page.evaluate(() => window.__mtrackSaveResponders[2]({
        ok: false,
        error: 'newest tracks denied',
      }));
      await page.waitForFunction(() =>
        (document.querySelector('.handoff-title')?.textContent || '').includes('_tracks_all.csv'));
      await page.evaluate(() => window.__mtrackCopyResolve());
      await page.waitForTimeout(80);
      const afterCopy = await readFeedback(page);
      assert(afterCopy.handoffText === olderTracks.text,
        'newest tracks payload was not retained after stale clipboard completion');
      assert(afterCopy.copyLabel === 'Copy',
        'stale clipboard completion labelled a different payload copied: ' + afterCopy.copyLabel);
      return 'newer host failure/payload/focus survived older host and clipboard completions';
    }),
  },
  {
    id: 'host-timeout',
    name: 'host claims and never responds',
    run: () => withViewer({ shortHostTimeout: true }, async (page) => {
      await prepareCuration(page);
      await installHost(
        page,
        falsify === 'host-timeout' ? 'success' : 'silent',
        { path: '/wrongly/early.csv' }
      );
      const started = performance.now();
      const received = await clickAndCapture(page, ARTIFACTS.points);
      await page.waitForFunction(
        () => (document.querySelector('.curate-say .say-text') || {}).textContent?.includes('host did not answer'),
        null,
        { timeout: 2000 }
      );
      const elapsedMs = Math.round(performance.now() - started);
      const beforeLate = await readFeedback(page);

      assert(/\bwarn\b/.test(beforeLate.announcementClass), 'silent host timeout was not warning-toned');
      assert(beforeLate.handoffShown, 'silent host timeout did not open the copy-out textarea');
      assert(beforeLate.handoffText === received.text, 'timeout copy-out did not preserve the exact payload');
      assert(elapsedMs < 1500, 'shortened timeout did not terminate promptly: ' + elapsedMs + ' ms');

      await page.evaluate(() => {
        window.__mtrackLateRespond({
          ok: true,
          path: '/too-late/points.csv',
        });
      });
      await page.waitForTimeout(100);
      const afterLate = await readFeedback(page);
      assert(
        afterLate.announcement === beforeLate.announcement,
        'late success changed the terminal timeout announcement'
      );
      assert(afterLate.handoffShown, 'late success hid the timeout copy-out textarea');
      assert(!afterLate.announcement.includes('/too-late/points.csv'), 'late success path was announced');
      return 'terminal warning after ' + elapsedMs + ' ms; late response ignored';
    }),
  },
  {
    id: 'payload-schemas',
    name: 'real JSON payload schemas',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      await installHost(page, 'success', { path: '/captured/payload' });
      const curationEvent = await clickAndCapture(page, ARTIFACTS.curation);
      const groundtruthEvent = await clickAndCapture(page, ARTIFACTS.groundtruth);

      let curation;
      let groundtruth;
      try {
        curation = JSON.parse(curationEvent.text);
        groundtruth = JSON.parse(groundtruthEvent.text);
      } catch (err) {
        throw new Error('host received non-JSON text: ' + err.message);
      }
      const expectedCuration = falsify === 'payload-schemas'
        ? 'mtrack.curation.deliberately-wrong'
        : 'mtrack.curation.v1';
      assert(
        curation.schema === expectedCuration,
        'curation payload schema was ' + curation.schema + ', expected ' + expectedCuration
      );
      assert(
        groundtruth.schema === 'mtrack.groundtruth.v1',
        'ground-truth payload schema was ' + groundtruth.schema
      );
      return 'curation=' + curation.schema + ', groundtruth=' + groundtruth.schema;
    }),
  },
  {
    id: 'header-export-csv-kind',
    name: 'title-row File menu to track table CSV kind, nothing edited',
    run: () => withViewer({}, async (page) => {
      await openFileMenu(page);
      const headerCsv = page.locator(HEADER_CSV.selector);
      assert(await headerCsv.isVisible(), 'the File menu did not show the track table row');

      await installHost(page, 'success', { path: '/captured/tracks.csv' });
      const received = await clickAndCapture(page, HEADER_CSV);
      assert(
        received.kind === HEADER_CSV.kind,
        'track table row sent kind=' + received.kind + ', expected ' + HEADER_CSV.kind
      );
      assert(
        received.scope === HEADER_CSV.scope,
        'track table row sent scope=' + received.scope + ', expected ' + HEADER_CSV.scope
      );
      // The three calibration comment lines come first; the header follows.
      const header = received.text.split('\n').filter((line) => !line.startsWith('#'))[0];
      assert(/^# mtrack calibration: /.test(received.text), 'track table CSV does not open with its calibration lines');
      assert(header.endsWith(',export_scope'), 'track table CSV header does not end in export_scope: ' + header);
      assert(received.schema === 'mtrack.save.v1', 'track table row sent schema=' + received.schema);
      return 'kind=' + received.kind + ', scope=' + received.scope;
    }),
  },
  {
    id: 'kind-routing',
    name: 'every artifact kind and scope route',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      await installHost(page, 'success', { path: '/captured/artifact' });
      const routes = [];

      for (const [identity, artifact] of Object.entries(ARTIFACTS)) {
        const received = await clickAndCapture(page, artifact);
        const expected = falsify === 'kind-routing' && identity === 'groundtruth'
          ? 'deliberately_wrong_kind'
          : artifact.kind;
        assert(
          received.kind === expected,
          identity + ' button sent kind=' + received.kind + ', expected ' + expected
        );
        assert(received.schema === 'mtrack.save.v1', identity + ' button sent schema=' + received.schema);
        assert(
          received.scope === artifact.scope,
          identity + ' button sent scope=' + received.scope + ', expected ' + artifact.scope
        );
        routes.push(identity + '→' + received.kind + (received.scope ? '/' + received.scope : ''));
      }
      return routes.join(', ');
    }),
  },
  {
    id: 'closed-kind-set',
    name: 'all reachable save controls stay in the closed kind set',
    run: () => withViewer({}, async (page) => {
      await prepareCuration(page);
      await installHost(page, 'success', { path: '/captured/export' });
      await openFileMenu(page, true);

      // Discover save actions from the rendered UI instead of replaying the
      // hardcoded ARTIFACTS list. A newly added export control is therefore
      // exercised here as soon as it appears in the UI.
      const controls = await page.locator(SAVE_CONTROL_SELECTOR).all();
      assert(controls.length > 0, 'no save controls matched ' + SAVE_CONTROL_SELECTOR);
      const observations = [];
      let nEvents = 0;

      for (const control of controls) {
        const label = await control.getAttribute('aria-label') || '(unlabelled save control)';
        // Reachable means visible once the File menu and its More are open.
        await openFileMenu(page, true);
        assert(await control.isVisible(), 'save control was not reachable: ' + label);
        if (!(await control.isEnabled())) {
          // A file this result cannot produce (segments without calibration,
          // say) is disabled, and its name must say why.
          assert(/cannot be saved: \S/.test(label), 'disabled save control gives no reason: ' + label);
          observations.push(label.slice(0, 60) + '→disabled with reason');
          continue;
        }

        const before = await eventCount(page);
        await control.click();
        await page.waitForTimeout(30);
        const emitted = await page.evaluate(
          (index) => (window.__mtrackSaveEvents || []).slice(index),
          before
        );

        for (const received of emitted) {
          assert(
            HOST_SAVE_KINDS.has(received.kind),
            label + ' dispatched kind=' + received.kind + ', outside closed set ' +
              Array.from(HOST_SAVE_KINDS).join(', ')
          );
          assert(received.schema === 'mtrack.save.v1', label + ' sent schema=' + received.schema);
          if (SCOPED_KINDS.has(received.kind) && received.kind !== 'tracks_table_csv') {
            assert(SAVE_SCOPES.has(received.scope), label + ' sent scope=' + received.scope);
            assert(
              received.text.split('\n').filter((row) => row && !row.startsWith('#')).slice(1).every((row) => row.endsWith(',' + received.scope)),
              label + ' sent rows whose export_scope differs from scope ' + received.scope
            );
          } else {
            assert(received.scope === undefined, label + ' sent scope=' + received.scope + ' for ' + received.kind);
          }
        }
        nEvents += emitted.length;
        observations.push(label + '→' + (emitted.length
          ? emitted.map((event) => event.kind).join('+')
          : 'no host-save event'));
      }

      assert(nEvents > 0, 'save-control pass captured no mtrack:save events');
      return controls.length + ' controls, ' + nEvents + ' events: ' + observations.join('; ');
    }),
  },
];

if (falsify !== null) {
  process.stdout.write('falsification target: ' + falsify + '\n');
}

let failures = 0;
const checksToRun = falsify === null ? checks : checks.filter((check) => check.id === falsify);
for (const check of checksToRun) {
  try {
    const observation = await check.run();
    process.stdout.write('PASS ' + check.name + '  ' + observation + '\n');
  } catch (err) {
    failures++;
    process.stdout.write('FAIL ' + check.name + '\n');
    process.stdout.write('       ' + String(err && err.message ? err.message : err) + '\n');
  }
}

await context.close();
await browser.close();

if (failures) {
  process.stdout.write('\nFAIL viewer save seam — ' + failures + ' check(s) failed\n');
  process.exit(1);
}
process.stdout.write(
  '\nPASS viewer save seam — immediate fallback, host outcomes/races, payload schemas, File menu, scope and closed-set kind routes\n'
);

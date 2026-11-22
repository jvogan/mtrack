#!/usr/bin/env node
// Browser smoke for the emitted self-contained kymograph artifacts.
//
// Usage:
//   node kymograph-viewer/smoke.mjs
//   node kymograph-viewer/smoke.mjs --fixtures out/kymograph-smoke
//   node kymograph-viewer/smoke.mjs --allow-skip

import { existsSync, readFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from '../viewer/lib/browser.mjs';
import { checkClockWording, closePane, openLayers, openPane } from './panel-checks.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const CURRENT_APP_SOURCE = readFileSync(resolve(HERE, 'src', 'app.js'), 'utf8');
let fixtures = resolve(REPO, 'out', 'kymograph-smoke');
let allowSkip = false;
const args = process.argv.slice(2);
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--fixtures') fixtures = resolve(args[++i]);
  else if (args[i] === '--allow-skip') allowSkip = true;
  else throw new Error('unknown argument: ' + args[i]);
}

await mkdir(fixtures, { recursive: true });
const fixtureNames = [
  'initial.html',
  'playback.html',
  'rectangular-pixels.html',
  'whole-movie.html',
  'narrow.html',
  'partial.html',
  'comet.html',
  'single-frame.html',
  'track-multi.html',
  'measured.html',
  'large.html',
];
// This directory is disposable test output. Regenerate on every run: checking
// only for existence silently exercises HTML from an older asset build, while
// mtime checks can false-fail after a checkout or a harmless file touch.
// Export is one button with three choices under it.
async function exportChoice(scope, name) {
  const toggle = scope.getByRole('button', { name: 'File', exact: true });
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click();
  await scope.getByRole('button', { name, exact: true }).click();
}

// The copy-out panel a host that blocks downloads gets instead of a file.
async function copyOut(page, name) {
  await page.evaluate(() => {
    window.__mkCreateObjectURL = URL.createObjectURL;
    URL.createObjectURL = () => { throw new Error('downloads blocked'); };
  });
  try {
    await exportChoice(page, name);
  } finally {
    await page.evaluate(() => { URL.createObjectURL = window.__mkCreateObjectURL; });
  }
}

async function picturePixels(page, savedAs) {
  await page.evaluate((name) => {
    const old = HTMLCanvasElement.prototype.toDataURL;
    HTMLCanvasElement.prototype.toDataURL = function (...args) {
      if (this.matches('.mk-kymograph')) {
        window[name] = this.getContext('2d').getImageData(0, 0, this.width, this.height);
        HTMLCanvasElement.prototype.toDataURL = old;
      }
      return old.apply(this, args);
    };
  }, savedAs);
  await exportChoice(page, 'Picture');
}

async function openDetails(scope) {
  await openPane(scope, 'Info');
  const details = scope.locator('details.mk-context');
  if (!(await details.evaluate((node) => node.open))) await details.locator(':scope > summary').click();
}

async function openEnds(scope) {
  await openPane(scope, 'Lines');
  const ends = scope.locator('details.mk-endpoints-details');
  if (!(await ends.evaluate((node) => node.open))) await ends.locator('summary').click();
}

const python = process.env.MTRACK_PYTHON || resolve(REPO, '.venv', 'bin', 'python');
const generated = spawnSync(
  python,
  [resolve(HERE, 'make_fixture.py'), fixtures],
  {
    cwd: REPO,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: resolve(REPO, 'python', 'src') },
  },
);
if (generated.error) throw generated.error;
if (generated.status !== 0) {
  process.stderr.write(generated.stdout || '');
  process.stderr.write(generated.stderr || '');
  throw new Error('fixture generation failed: ' + (generated.signal || 'exit ' + generated.status));
}
process.stdout.write(generated.stdout);
const missingFixtures = fixtureNames.filter((name) => !existsSync(resolve(fixtures, name)));
if (missingFixtures.length) {
  throw new Error('fixture generation omitted: ' + missingFixtures.join(', '));
}

const loaded = await loadPlaywright(import.meta.url);
if (!loaded.module) {
  noBrowser({
    label: 'kymograph viewer smoke',
    reason: loaded.reason,
    allowSkip,
    gap: 'the standalone kymograph HTML was not exercised in a browser.',
  });
}
process.stdout.write('kymograph viewer smoke: browser from ' + loaded.from + '\n');

const { chromium } = loaded.module;
const failures = [];
let assertions = 0;
let artifactOpenSequence = 0;
const artifactBrowsers = new Map();

function check(condition, message) {
  assertions++;
  if (!condition) failures.push(message);
}

// The kymograph_id a record must carry after a test edits it. Measurements and
// calibration are part of the scientific identity, so an edited record without
// a recomputed id is correctly blocked before the behaviour under test runs.
function identityView(doc) {
  const rois = doc.rois.map((roi) => {
    const out = {};
    for (const key of Object.keys(roi)) {
      if (key === 'label' || key === 'axes') continue;
      if (key === 'sampling') {
        const sampling = {};
        for (const sampleKey of Object.keys(roi.sampling)) {
          if (sampleKey === 'data_base64' || sampleKey === 'display') continue;
          sampling[sampleKey] = roi.sampling[sampleKey];
        }
        out.sampling = sampling;
      } else out[key] = roi[key];
    }
    return out;
  });
  const projection = {};
  for (const key of Object.keys(doc.projection)) {
    if (key === 'data_url' || key === 'contrast') continue;
    projection[key] = doc.projection[key];
  }
  const params = { ...doc.params };
  delete params.execution;
  return {
    schema: doc.schema,
    mtrack_version: doc.mtrack_version,
    source: doc.source,
    observation: doc.observation,
    params,
    projection,
    rois,
    measurements: doc.measurements,
    ...(doc.auto_measurements === undefined ? {} : { auto_measurements: doc.auto_measurements }),
  };
}
function canonicalNumbers(value) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number') {
    const bytes = Buffer.alloc(8);
    bytes.writeDoubleBE(value);
    return 'f64:' + bytes.toString('hex');
  }
  if (Array.isArray(value)) return value.map(canonicalNumbers);
  const out = {};
  for (const key of Object.keys(value).sort()) out[key] = canonicalNumbers(value[key]);
  return out;
}
function kymographIdentity(doc) {
  return 'sha256:' + createHash('sha256')
    .update(JSON.stringify(canonicalNumbers(identityView(doc))))
    .digest('hex');
}

async function openArtifact(name, width = 1280, colorScheme = 'light') {
  // Each artifact gets a fresh browser process. Some Chromium releases leave
  // the file-origin WebCrypto service pending when several local documents
  // are opened sequentially in one process, which is unrelated to the HTML.
  const artifactBrowser = await chromium.launch({ headless: true });
  const artifactContext = await artifactBrowser.newContext({ acceptDownloads: true, offline: true });
  const page = await artifactContext.newPage();
  // Fresh browser processes can take longer than Playwright's 30 s action
  // default to settle under the full multi-artifact suite. The scientific
  // integrity gate below remains explicit, so this only removes scheduler
  // flakiness rather than accepting an indeterminate page.
  page.setDefaultTimeout(Number(process.env.MTRACK_SMOKE_TIMEOUT_MS) || 60_000);
  artifactBrowsers.set(page, artifactBrowser);
  process.stdout.write(`kymograph viewer smoke: opening ${name}\n`);
  await page.setViewportSize({ width, height: 900 });
  await page.emulateMedia({ colorScheme });
  const pageErrors = [];
  const consoleErrors = [];
  const external = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('request', (request) => {
    const url = request.url();
    if (!/^(file|data|blob):/.test(url)) external.push(url);
  });
  const artifactUrl = pathToFileURL(resolve(fixtures, name));
  artifactUrl.searchParams.set('smoke_open', String(++artifactOpenSequence));
  await page.goto(artifactUrl.href, { waitUntil: 'load' });
  await page.waitForSelector('.mk-app, .mk-fatal');
  const fatal = page.locator('.mk-fatal');
  if (await fatal.count()) {
    const fatalText = await fatal.first().textContent();
    throw new Error(name + ' rendered a fatal page: ' + fatalText);
  }
  await page.waitForSelector('.mk-integrity[data-state="verified"]', { state: 'attached', timeout: 60_000 });
  check(pageErrors.length === 0, name + ' page errors: ' + pageErrors.join(' | '));
  check(consoleErrors.length === 0, name + ' console errors: ' + consoleErrors.join(' | '));
  check(external.length === 0, name + ' external requests: ' + external.join(', '));
  return page;
}

async function retireArtifact(page) {
  const artifactBrowser = artifactBrowsers.get(page);
  artifactBrowsers.delete(page);
  await artifactBrowser?.close();
}

async function canvasesPainted(page, label) {
  const result = await page.evaluate(() => [...document.querySelectorAll('canvas')].map((canvas) => {
    const ctx = canvas.getContext('2d');
    if (!ctx || !canvas.width || !canvas.height) return false;
    // The whole backing store: at 650 px the large fixture's black data
    // region covers the canvas centre, which a 16 px centre probe read as
    // unpainted although 63% of the pixels were drawn.
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    return data.some((value, index) => index % 4 !== 3 && value !== 0);
  }));
  check(result.length === 2 && result.every(Boolean), label + ' did not paint both canvases');
}

// WCAG 2.x non-text contrast for the border that draws control boundaries.
// Measured from computed style rather than from the token, because several
// rules override --mk-border-firm and the check must follow what renders.
async function borderContrast(page, label) {
  // The theme toggle starts 120 ms background-color transitions on buttons.
  // Under load the reading below could land mid-transition and measure a
  // colour between the two themes (2.71:1 and 2.84:1 seen on the danger button).
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => null)),
  ));
  const worst = await page.evaluate(() => {
    const srgb = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    const lum = (colour) => {
      const [r, g, b] = colour.match(/[\d.]+/g).slice(0, 3).map((n) => Number(n) / 255);
      return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b);
    };
    const ratio = (a, b) => {
      const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
      return (x + 0.05) / (y + 0.05);
    };
    const hex = (colour) => '#' + colour.match(/\d+/g).slice(0, 3)
      .map((v) => Number(v).toString(16).padStart(2, '0')).join('');
    const firm = getComputedStyle(document.documentElement)
      .getPropertyValue('--mk-border-firm').trim();
    let lowest = Infinity;
    let where = '';
    for (const node of document.querySelectorAll('button, select, input, .mk-card, canvas')) {
      const style = getComputedStyle(node);
      if (style.borderTopWidth === '0px' && style.borderLeftWidth === '0px') continue;
      const colour = style.borderTopWidth === '0px'
        ? style.borderLeftColor
        : style.borderTopColor;
      if (hex(colour) !== firm) continue;
      let background = style.backgroundColor;
      for (let n = node; n && /rgba\(0, 0, 0, 0\)|transparent/.test(background); n = n.parentElement) {
        background = getComputedStyle(n).backgroundColor;
      }
      const value = ratio(colour, background);
      if (value < lowest) {
        lowest = value;
        where = node.tagName.toLowerCase() + '.' + String(node.className || '').split(' ')[0];
      }
    }
    return { lowest, where, firm, seen: lowest !== Infinity };
  });
  check(worst.seen, label + ' rendered no element using --mk-border-firm');
  check(worst.seen && worst.lowest >= 3,
    label + ' control border ' + worst.firm + ' is ' + worst.lowest.toFixed(2) +
      ':1 against the surface it encloses at ' + worst.where + ' (needs 3:1)');
}

try {
// ReviewApp renders while it verifies the payload hashes. Keep edits and exports
// unavailable until verification finishes.
{
  const delayedSource = CURRENT_APP_SOURCE.replace(
    'async function sha256(bytes) {',
    'async function sha256(bytes) { await new Promise(resolve => setTimeout(resolve, 1000));',
  );
  check(delayedSource !== CURRENT_APP_SOURCE,
    'checking-state regression could not inject a deterministic hash delay');
  const fixtureText = readFileSync(resolve(fixtures, 'measured.html'), 'utf8');
  const recordMatch = fixtureText.match(
    /<script id="mtrack-kymograph-document" type="application\/json">([\s\S]*?)<\/script>/u,
  );
  check(!!recordMatch, 'DPR lifecycle fixture did not contain its kymograph document');
  check(!!recordMatch, 'checking-state regression could not read measured fixture JSON');
  const delayedBrowser = await chromium.launch({ headless: true });
  const page = await delayedBrowser.newPage();
  try {
    await page.setContent('<main id="checking-root"></main>');
    await page.addScriptTag({ content: delayedSource });
    await page.evaluate((record) => {
      window.__checkingMount = window.MTrackKymograph.mount(
        document.getElementById('checking-root'), record,
      );
      return true;
    }, JSON.parse(recordMatch[1]));
    await page.waitForFunction(() =>
      document.querySelector('.mk-integrity')?.textContent === 'Checking file integrity');
    await openEnds(page);
    await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('2');
    await page.getByLabel('Start distance in pixels').fill('6');
    await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('12');
    await page.getByLabel('End distance in pixels').fill('17');
    await page.getByLabel('Segment phase').selectOption('growth');
    const checking = await page.evaluate(() => {
      const root = document.getElementById('checking-root');
      const add = root.querySelector('button[aria-label="Add streak"]');
      const edit = root.querySelector('button[aria-label^="Edit "]');
      const remove = root.querySelector('button[aria-label^="Delete "]');
      const direction = root.querySelector('[aria-label="Growth direction for selected ROI"]');
      const reject = [...root.querySelectorAll('button')]
        .find((button) => button.textContent === 'Reject line');
      const originalDirection = direction.value;
      const before = {
        rows: root.querySelectorAll('.mk-table tbody tr').length,
        add: add.disabled,
        edit: edit.disabled,
        remove: remove.disabled,
        direction: direction.disabled,
        reject: reject.disabled,
        exports: [...root.querySelectorAll('.mk-export-choice')]
          .every((button) => button.disabled),
        exportStep: root.querySelector('.mk-export-choice')?.disabled ? 'blocked' : 'open',
      };
      // Removing disabled proves method guards protect scripted activation too.
      add.disabled = false;
      add.click();
      edit.disabled = false;
      edit.click();
      remove.disabled = false;
      remove.click();
      direction.disabled = false;
      direction.value = originalDirection === 'start_to_end' ? 'end_to_start' : 'start_to_end';
      direction.dispatchEvent(new Event('change', { bubbles: true }));
      reject.disabled = false;
      reject.click();
      return {
        before,
        after: {
          rows: root.querySelectorAll('.mk-table tbody tr').length,
          direction: direction.value,
          originalDirection,
          dirty: root.dataset.unsavedReview,
          addLabel: add.textContent,
          decision: root.querySelector('.mk-decision-state')?.textContent || '',
        },
      };
    });
    check(checking.before.rows === 1 && checking.before.add && checking.before.edit &&
      checking.before.remove && checking.before.direction && checking.before.reject &&
      checking.before.exports && checking.before.exportStep === 'blocked',
      'checking-state controls were not all visibly blocked: ' + JSON.stringify(checking.before));
    check(checking.after.rows === 1 && checking.after.dirty === 'false' &&
      checking.after.direction === checking.after.originalDirection &&
      checking.after.addLabel === 'Add streak' && /Checking the file/i.test(checking.after.decision),
    'scripted review mutations bypassed checking-state guards: ' + JSON.stringify(checking.after));
    await page.evaluate(() => window.__checkingMount);
    const verified = await page.evaluate(() => {
      const root = document.getElementById('checking-root');
      return {
        integrity: root.querySelector('.mk-integrity')?.textContent,
        add: root.querySelector('button[aria-label="Add streak"]')?.disabled,
        edit: root.querySelector('button[aria-label^="Edit "]')?.disabled,
        remove: root.querySelector('button[aria-label^="Delete "]')?.disabled,
        direction: root.querySelector('[aria-label="Growth direction for selected ROI"]')?.disabled,
        exports: [...root.querySelectorAll('.mk-export-choice')]
          .some((button) => button.disabled),
        exportStep: root.querySelector('.mk-export-choice')?.disabled ? 'blocked' : 'open',
      };
    });
    check(verified.integrity === 'File checks passed' &&
      !verified.add && !verified.edit && !verified.remove && !verified.direction &&
      !verified.exports && verified.exportStep !== 'blocked',
    'verified review controls did not unlock coherently: ' + JSON.stringify(verified));
  } finally {
    await delayedBrowser.close();
  }
}

// Canvas backing stores must follow a live DPR transition even when their CSS
// boxes do not resize, and the resolution listener must not survive teardown.
{
  const fixtureText = readFileSync(resolve(fixtures, 'measured.html'), 'utf8');
  const recordMatch = fixtureText.match(
    /<script id="mtrack-kymograph-document" type="application\/json">([\s\S]*?)<\/script>/u,
  );
  const dprBrowser = await chromium.launch({ headless: true });
  const page = await dprBrowser.newPage();
  try {
    await page.setContent('<main id="dpr-root"></main>');
    await page.evaluate(() => {
      const nativeMatchMedia = window.matchMedia.bind(window);
      const nativeCreateObjectUrl = URL.createObjectURL.bind(URL);
      const nativeRevokeObjectUrl = URL.revokeObjectURL.bind(URL);
      window.__mtrackResolutionQueries = [];
      window.__mtrackActiveObjectUrls = new Set();
      window.matchMedia = (query) => {
        const result = nativeMatchMedia(query);
        if (/^\(resolution:/u.test(query)) window.__mtrackResolutionQueries.push(result);
        return result;
      };
      URL.createObjectURL = (blob) => {
        const url = nativeCreateObjectUrl(blob);
        window.__mtrackActiveObjectUrls.add(url);
        return url;
      };
      URL.revokeObjectURL = (url) => {
        window.__mtrackActiveObjectUrls.delete(url);
        return nativeRevokeObjectUrl(url);
      };
    });
    await page.addScriptTag({ content: CURRENT_APP_SOURCE });
    await page.evaluate((record) => {
      window.__dprMount = window.MTrackKymograph.mount(
        document.getElementById('dpr-root'), record,
      );
      return true;
    }, JSON.parse(recordMatch[1]));
    await page.evaluate(() => window.__dprMount.then((app) => { window.__dprApp = app; }));
    const transition = await page.evaluate(() => {
      const app = window.__dprApp;
      const canvases = [app.projectionCanvas, app.kymoCanvas];
      const css = canvases.map((canvas) => {
        const rect = canvas.getBoundingClientRect();
        return [rect.width, rect.height];
      });
      const before = canvases.map((canvas) => [canvas.width, canvas.height]);
      const queryCount = window.__mtrackResolutionQueries.length;
      Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 2 });
      window.__mtrackResolutionQueries.at(-1).dispatchEvent(new Event('change'));
      return {
        css,
        before,
        after: canvases.map((canvas) => [canvas.width, canvas.height]),
        queryCount,
        rearmedCount: window.__mtrackResolutionQueries.length,
      };
    });
    const expected = transition.css.map(([width, height]) => [
      Math.max(120, Math.round(width)) * 2,
      Math.max(120, Math.round(height)) * 2,
    ]);
    check(JSON.stringify(transition.after) === JSON.stringify(expected),
      'kymograph canvases did not rebuild at DPR 2: ' +
        JSON.stringify({ expected, transition }));
    check(transition.rearmedCount > transition.queryCount,
      'kymograph DPR listener did not re-arm after a transition');
    check(await page.evaluate(() => window.__dprApp.v.initialMeasurements === null),
      'validated measurement objects were retained and re-cloned instead of transferred');
    const downloadEvent = page.waitForEvent('download');
    await exportChoice(page, 'Marks file');
    const download = await downloadEvent;
    await download.cancel();
    check(await page.evaluate(() => window.__mtrackActiveObjectUrls.size) === 1,
      'kymograph URL teardown fixture did not create exactly one download URL');
    const retired = await page.evaluate(() => {
      const app = window.__dprApp;
      const canvases = [app.projectionCanvas, app.kymoCanvas];
      window.__retiredKymoCanvases = canvases;
      const before = canvases.map((canvas) => [canvas.width, canvas.height]);
      const latest = window.__mtrackResolutionQueries.at(-1);
      window.MTrackKymograph.destroy(document.getElementById('dpr-root'), {
        discardUnsavedReview: true,
      });
      Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 1 });
      latest.dispatchEvent(new Event('change'));
      return before;
    });
    const afterDestroy = await page.evaluate(() =>
      window.__retiredKymoCanvases.map((canvas) => [canvas.width, canvas.height]));
    check(JSON.stringify(afterDestroy) === JSON.stringify(retired),
      'destroyed kymograph app still answered its DPR listener: ' +
        JSON.stringify({ retired, afterDestroy }));
    check(await page.evaluate(() => window.__mtrackActiveObjectUrls.size) === 0,
      'destroyed kymograph app retained its download object URL');
  } finally {
    await dprBrowser.close();
  }
}

{
  const page = await openArtifact('whole-movie.html');
  await checkClockWording(page, check, 'time (s, downward)');
  check(await page.getByRole('button', { name: 'Play movie', exact: true }).count() === 0,
    'an older record without movie frames offered playback');
  await retireArtifact(page);
}

{
  const page = await openArtifact('playback-tall.html', 660);
  await page.setViewportSize({ width: 660, height: 725 });
  const movie = page.locator('.mk-projection');
  // The resize event can redraw after setViewportSize returns. Measure the
  // stationary crop only once the canvas has been painted at the new size.
  await page.waitForFunction(() => {
    const canvas = document.querySelector('.mk-projection');
    const box = canvas.getBoundingClientRect();
    const dpr = Math.min(2, devicePixelRatio);
    return canvas.width === Math.round(Math.round(box.width) * dpr) &&
      canvas.height === Math.round(Math.round(box.height) * dpr);
  });
  const projection = () => movie.evaluate((node) => ({
    frame: node.dataset.movieFrame,
    cursor: document.querySelector('.mk-kymograph').dataset.movieFrame,
    top: parseFloat(getComputedStyle(node).getPropertyValue('--mk-film-top')),
    side: parseFloat(getComputedStyle(node).getPropertyValue('--mk-film-side')),
  }));
  const first = await projection();
  check(first.frame === '0' && first.cursor === first.frame && first.top <= 1,
    'a near-vertical line opens on the first movie frame and the crop fills the column: ' + JSON.stringify(first));
  await page.getByRole('button', { name: 'Play movie', exact: true }).click();
  await page.waitForFunction(() => Number(document.querySelector('.mk-projection').dataset.movieFrame) >= 2);
  const playing = await projection();
  check(playing.frame === playing.cursor && playing.frame !== first.frame &&
    playing.top === first.top && playing.side === first.side,
  'playing advances the cursor without changing the crop: ' + JSON.stringify({ first, playing }));
  await retireArtifact(page);
}

{
  const page = await openArtifact('playback.html', 660);
  await page.setViewportSize({ width: 660, height: 725 });
  const movie = page.locator('.mk-projection');
  const kymo = page.locator('.mk-kymograph');
  const play = page.getByRole('button', { name: 'Play movie', exact: true });
  const pause = page.getByRole('button', { name: 'Pause movie', exact: true });
  const still = await movie.evaluate((canvas) => canvas.toDataURL());
  check(await movie.getAttribute('data-movie-frame') === '7' && await kymo.getAttribute('data-movie-row') === '0',
    'the trimmed movie opens on its first recorded frame');
  check(await movie.getAttribute('data-letter') === 'm2', 'the inset did not name the viewer mark');
  check((await page.locator('.mk-movie-caption').textContent()).includes('32 frames shown'),
    'the inset did not explain its stride');

  await page.keyboard.press('Space');
  await pause.waitFor();
  await page.waitForFunction(() => Number(document.querySelector('.mk-kymograph').dataset.movieRow) >= 2);
  const playing = await page.evaluate(() => ({
    frame: document.querySelector('.mk-projection').dataset.movieFrame,
    plotFrame: document.querySelector('.mk-kymograph').dataset.movieFrame,
    swept: document.querySelector('.mk-movie-sweep').hasAttribute('data-playing'),
  }));
  check(playing.swept && playing.frame === playing.plotFrame && Number(playing.frame) >= 13,
    'Space did not advance the inset frame and sweep in sync: ' + JSON.stringify(playing));
  check(await movie.evaluate((canvas) => canvas.toDataURL()) !== still,
    'the playing inset still showed the projection');
  await pause.click();
  check(await play.isVisible() && await page.locator('.mk-movie-sweep').isVisible(),
    'pausing did not retain a visible frame cursor');
  check(await page.locator('.mk-movie-sweep').getAttribute('data-playing') === null,
    'pausing still dimmed the future rows');

  const box = await kymo.boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + 18);
  check(await movie.getAttribute('data-movie-frame') === '7' &&
    await kymo.getAttribute('data-movie-row') === '0', 'click in the first row did not seek to source frame 7');
  const firstTime = await page.evaluate(() => {
    const { source } = JSON.parse(document.querySelector('#mtrack-kymograph-document').textContent);
    const interval = source.frame_interval_s / (source.source_frame_indices[1] - source.source_frame_indices[0]);
    return (7 * interval).toFixed(1);
  });
  check(await page.locator('.mk-movie-caption span').first().textContent() === 'Frame 7 · ' + firstTime + '\u00a0s',
    'the movie label shows the original frame and its calibrated time');
  const first = await movie.evaluate((canvas) => canvas.toDataURL());
  await page.keyboard.press('ArrowRight');
  check(await movie.getAttribute('data-movie-frame') === '13' &&
    await kymo.getAttribute('data-movie-row') === '2', 'Right did not step by one stored frame');
  check(await movie.evaluate((canvas) => canvas.toDataURL()) !== first,
    'adjacent stored frames painted identical inset pixels');
  await page.keyboard.press('ArrowLeft');
  check(await movie.getAttribute('data-movie-frame') === '7', 'Left did not step back');
  const slider = page.getByRole('slider', { name: 'Frame', exact: true });
  const counter = page.getByRole('button', { name: 'Frame: click to type one', exact: true });
  check((await page.locator('.mk-movie-counter').innerText()).replace(/\u00a0/g, ' ') === '7 / 190 · ' + firstTime + ' s',
    'the playback strip shows source frame, last shown frame and calibrated time in one line');
  await slider.focus();
  await page.keyboard.press('Shift+ArrowRight');
  check(await slider.inputValue() === '10' && await movie.getAttribute('data-movie-frame') === '67' &&
    await kymo.getAttribute('data-movie-row') === '20', 'Shift+Right on the slider seeks 10 stored frames');
  await page.keyboard.press('Shift+ArrowLeft');
  check(await slider.inputValue() === '0' && await kymo.getAttribute('data-movie-row') === '0',
    'Shift+Left on the slider seeks back 10 stored frames');
  await slider.evaluate((node) => {
    node.value = '3';
    node.dispatchEvent(new Event('input', { bubbles: true }));
  });
  check(await movie.getAttribute('data-movie-frame') === '25' &&
    await kymo.getAttribute('data-movie-row') === '6', 'scrubbing moves the movie and cursor together');
  await counter.click();
  const entry = page.getByRole('textbox', { name: 'Go to a frame number, then press Enter', exact: true });
  await entry.fill('42');
  await entry.press('Enter');
  check(await counter.isVisible() && await slider.inputValue() === '6' &&
    await movie.getAttribute('data-movie-frame') === '43' && await kymo.getAttribute('data-movie-row') === '12',
  'entering a movie frame seeks to the nearest stored frame and returns the counter');
  await page.mouse.click(box.x + box.width / 2, box.y + box.height - 49);
  check(await movie.getAttribute('data-movie-frame') === '190' &&
    await kymo.getAttribute('data-movie-row') === '61', 'the shorter final stride did not reach the last frame');
  await play.click();
  await pause.waitFor();
  const restarted = Number(await kymo.getAttribute('data-movie-row'));
  check(restarted < 61, 'Play at the last frame did not restart');
  await pause.click();

  const frameForKey = async (key) => {
    await page.keyboard.press(key);
    return [await movie.getAttribute('data-movie-frame'), await kymo.getAttribute('data-movie-frame')];
  };
  await kymo.focus();
  for (const [key, frame] of [['End', '190'], ['Home', '7'], ['.', '13'], [',', '7']]) {
    const frames = await frameForKey(key);
    check(frames.every((value) => value === frame), `${key} seeks the movie and the kymograph cursor to frame ${frame}: ${frames}`);
  }

  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {
    configurable: true, value: { writeText: async () => {} },
  }));
  const copyReply = page.locator('.mk-st-say');
  const copyChat = async () => {
    await kymo.focus();
    await page.keyboard.press('c');
    await page.waitForFunction(() => document.querySelector('.mk-st-say').textContent === 'Copied. Paste it into the chat.');
  };
  await copyChat();
  await page.getByRole('button', { name: 'Enlarge movie', exact: true }).click();
  check(await copyReply.textContent() === '', 'enlarging the movie clears the copy reply');
  const shrink = page.getByRole('button', { name: 'Shrink movie', exact: true });
  await shrink.focus();
  await page.keyboard.press('Space');
  check(await shrink.isVisible() && await pause.isVisible(),
    'Space with the movie size button focused plays without shrinking the movie');
  await pause.click();
  await copyChat();
  await page.keyboard.press('Escape');
  check(await copyReply.textContent() === '', 'Escape clears the copy reply');
  await copyChat();
  await page.waitForFunction(() => document.querySelector('.mk-st-say').textContent === '', null, { timeout: 5000 });
  check(await copyReply.getAttribute('title') === '', 'the copy reply and its tooltip expire after four seconds');

  const layout = () => page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
    const film = rect('.mk-movie-panel');
    const plot = rect('.mk-kymograph');
    const sweep = rect('.mk-movie-sweep');
    return {
      beside: film.left >= plot.right - 0.5,
      above: film.bottom <= plot.top + 0.5,
      height: rect('.mk-projection').height,
      plotHeight: plot.height,
      cursor: sweep.height > 0 && sweep.top >= plot.top && sweep.bottom <= plot.bottom + 1,
      sync: document.querySelector('.mk-projection').dataset.movieFrame ===
        document.querySelector('.mk-kymograph').dataset.movieFrame,
      scroll: document.documentElement.scrollWidth > innerWidth || document.documentElement.scrollHeight > innerHeight,
    };
  });
  for (const [width, height] of [[660, 725], [796, 860], [523, 860], [604, 429]]) {
    await page.setViewportSize({ width, height });
    const screen = await layout();
    const placement = width === 523 ? screen.above && screen.height >= 200 : screen.beside;
    check(placement && !screen.scroll,
      `${width} × ${height}: the movie and kymograph fit without overlap or scroll: ${JSON.stringify(screen)}`);
    const transport = await page.evaluate(() => {
      const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
      const row = rect('.mk-movie-transport');
      const counter = rect('.mk-movie-counter-btn');
      const slider = rect('.mk-movie-slider');
      return row.top >= rect('.mk-stage').bottom && row.bottom <= innerHeight &&
        row.height === (innerHeight < 560 ? 32 : 36) && rect('.mk-play-movie').right < counter.left &&
        counter.right < slider.left && slider.right >= innerWidth - 16 &&
        getComputedStyle(document.querySelector('.mk-movie-counter')).whiteSpace === 'nowrap' &&
        (innerHeight >= 560 || rect('.mk-toolstrip').width === 44);
    });
    check(transport, `${width} × ${height}: bottom strip has Play, a single-line counter and a full-width slider`);
    const enlarge = page.getByRole('button', { name: 'Enlarge movie', exact: true });
    if (height < 560) {
      check(!await page.locator('.mk-movie-panel .mk-panel-meta').isVisible(), 'the short movie column hides the source dimensions');
      check(await enlarge.isVisible() && (await enlarge.textContent()) === '' &&
        await enlarge.evaluate((node) => node.parentElement.classList.contains('mk-canvas-wrap')),
      'the short panel has an icon on the movie with an accessible label');
    }
    await enlarge.click();
    const enlarged = await layout();
    check(enlarged.above && enlarged.plotHeight >= 120 && enlarged.cursor && enlarged.sync && !enlarged.scroll,
      `${width} × ${height}: enlarged movie leaves a synchronized kymograph strip: ${JSON.stringify(enlarged)}`);
    await page.keyboard.press('Escape');
  }
  await page.setViewportSize({ width: 390, height: 725 });
  const narrow = await layout();
  check(narrow.above && narrow.height >= 200 && !narrow.scroll,
    'a narrow stage uses a stacked movie when there is room above the kymograph: ' + JSON.stringify(narrow));
  await page.setViewportSize({ width: 390, height: 429 });
  const fallback = await layout();
  check(!fallback.beside && !fallback.above && !fallback.scroll,
    'a narrow, short stage keeps a corner inset when neither arrangement fits: ' + JSON.stringify(fallback));

  const invalid = await page.evaluate(async () => {
    const raw = JSON.parse(document.querySelector('#mtrack-kymograph-document').textContent);
    const problems = [];
    for (const [key, value] of [['row_stride', 0], ['sha256', 'sha256:' + '0'.repeat(64)]]) {
      const record = structuredClone(raw);
      record.rois[0].inset_movie[key] = value;
      const target = document.createElement('div');
      document.body.append(target);
      const app = await window.MTrackKymograph.mount(target, record);
      problems.push(app ? '' : target.textContent);
      app?.destroy();
      target.remove();
    }
    return problems;
  });
  check(invalid[0].includes('inset_movie.row_stride'), 'a malformed stride was accepted');
  check(invalid[1].includes('inset_movie.sha256'), 'corrupted movie pixels were accepted');
  await retireArtifact(page);
}

{
  const page = await openArtifact('rectangular-pixels.html', 604);
  await page.setViewportSize({ width: 604, height: 429 });
  await page.getByRole('button', { name: 'Fiji', exact: true }).click();
  const menu = page.getByRole('menu', { name: 'Fiji' });
  check(await menu.getByRole('menuitem', { name: 'Copy for ImageJ', exact: true }).isDisabled(),
    'the Fiji macro was enabled for a resampled record');
  check(await menu.getByText('This movie has rectangular pixels. Draw the line on the original movie in Fiji.').isVisible(),
    'the Fiji menu did not explain the rectangular pixels');
  check(await menu.getByRole('menuitem', { name: 'Copy request: a line from Fiji', exact: true }).isEnabled(),
    'disabling the resampled macro also blocked the Fiji request');
  await retireArtifact(page);
}

// Initial record: identity, metadata, interaction, sign guard, table and both
// normal download and visible copy-out.
{
  const page = await openArtifact('initial.html');
  await checkClockWording(page, check, 'time since the first frame shown (s, downward)', ' (of the frames shown)');
  check(await page.locator('.mk-integrity').textContent() === 'File checks passed',
    'initial integrity did not pass');
  // Light is the default: Python writes data-theme="light" and the page paints
  // the --mt-bg white of the shared token block.
  check(await page.evaluate(() =>
    document.documentElement.getAttribute('data-theme') === 'light' &&
    getComputedStyle(document.documentElement).getPropertyValue('--mk-bg').trim() === '#ffffff'),
  'light theme did not apply by default');
  await canvasesPainted(page, 'initial');
  await borderContrast(page, 'light');
  // The type floor of the shared mtrack design: no rendered text on the page is
  // under 13px. Canvas text is gated separately, by its ctx.font below.
  const smallText = await page.evaluate(() => {
    const small = [];
    const walker = document.createTreeWalker(document.querySelector('.mk-app'), NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const host = node.parentElement;
      if (!node.textContent.trim() || !host || host.closest('.mk-sr-only')) continue;
      if (!host.getClientRects().length) continue;
      const style = getComputedStyle(host);
      if (parseFloat(style.fontSize) < 13 || Number(style.opacity) < 1) {
        small.push(host.className + ' ' + style.fontSize + ' opacity ' + style.opacity + ': ' +
          node.textContent.trim().slice(0, 30));
      }
    }
    return small;
  });
  check(smallText.length === 0,
    'text under the 13px floor or dimmed with opacity: ' + smallText.slice(0, 6).join(' | '));

  // Record-level QC codes appear before the instrument. The provenance section carries
  // their messages.
  await openDetails(page);
  const banner = await page.evaluate(() => {
    const node = document.querySelector('.mk-qc');
    if (!node) return null;
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    const box = node.getBoundingClientRect();
    const kymo = document.querySelector('.mk-kymo-card').getBoundingClientRect();
    const summary = document.querySelector('.mk-qc-more > summary');
    return {
      isNotice: node.classList.contains('mk-notice'),
      insideLayout: !!node.closest('.mk-layout'),
      insideDetails: !!node.closest('details.mk-context'),
      aboveInstrument: box.bottom <= kymo.top,
      chips: [...node.querySelectorAll('.mk-qc-chip')].map((chip) => ({
        level: chip.dataset.level,
        code: chip.querySelector('.mk-qc-chip-code')?.textContent,
      })),
      // The banner must not restate any flag's prose.
      repeatsProse: raw.qc.flags.some((flag) => node.textContent.includes(flag.message)),
      lineText: node.querySelector('.mk-qc-line').innerText.replace(/\n/g, ' '),
      collapsed: document.querySelector('.mk-qc-more')?.open === false,
      summaryText: summary?.textContent || '',
      recordLevels: raw.qc.flags.map((flag) => flag.level),
      recordCodes: raw.qc.flags.map((flag) => flag.code),
      showsCode: raw.qc.flags.some((flag) => node.innerText.includes(flag.code)),
    };
  });
  check(banner !== null, 'a record with QC flags rendered no document-level banner');
  // The QC banner belongs in the closed Details section. The summary leads
  // the page.
  check(banner && !banner.isNotice && !banner.insideLayout && banner.insideDetails,
    'the QC banner is not in the Details section');
  // The banner displays counts and a link to the full messages.
  check(banner && banner.chips.length === 0 && !banner.showsCode,
    'the QC banner shows flag codes: ' + JSON.stringify(banner?.chips));
  check(banner && !banner.repeatsProse,
    'the QC banner duplicates flag prose that also lives in provenance');
  check(banner && banner.collapsed && banner.summaryText.length > 0,
    'the QC banner detail is not collapsed by default');
  check(banner && /\d+ notes?/.test(banner.lineText) && /\d+ warnings?/.test(banner.lineText),
    'the QC banner line does not state how many flags and at what level: ' + banner?.lineText);
  // The route to the full text has to actually arrive somewhere. Guarded on the
  // banner existing: without the guard a missing banner makes this click time
  // out and throws, which aborts every assertion after it. A gate that dies is
  // worse than one that names what broke and keeps going.
  let landed = null;
  if (banner !== null) {
    await page.getByText('What these levels mean').click();
    await page.getByRole('button', { name: 'Full messages' }).click();
    landed = await page.evaluate(() => {
      const heading = document.activeElement;
      const box = heading?.getBoundingClientRect();
      return {
        text: heading?.textContent || '',
        onScreen: !!box && box.top >= 0 && box.bottom <= window.innerHeight,
        flagsFollow: heading?.nextElementSibling?.classList.contains('mk-flag-list'),
      };
    });
  }
  check(landed !== null && landed.text === 'File notes' &&
    landed.flagsFollow && landed.onScreen,
  'the QC banner route did not land focus on the visible flag list: ' + JSON.stringify(landed));

  // The empty measurements table gives the reviewer a next action.
  const empty = await page.evaluate(() => {
    const node = document.querySelector('.mk-empty');
    if (!node) return null;
    return {
      title: node.querySelector('.mk-empty-title')?.textContent || '',
      body: node.querySelector('.mk-empty-body')?.textContent || '',
      routes: [...node.querySelectorAll('.mk-empty-routes li')].map((li) => li.textContent),
      blocker: node.querySelector('.mk-empty-blocker')?.textContent || '',
    };
  });
  check(empty !== null && empty.title === 'No drawn streaks' && /Drag across/.test(empty.body),
    'the empty drawn-streak table does not say how to draw one: ' + JSON.stringify(empty));
  // A new line ROI is a proposal. Before the reviewer accepts it, the page
  // names the decision that gates drawing, once, in the decision line.
  await openPane(page, 'Lines');
  const decision = await page.locator('.mk-decision-state').innerText();
  await openDetails(page);
  check(/Accept the line to draw streaks on it\./u.test(decision),
    'the fresh proposed path did not name acceptance as its drawing blocker: ' +
      JSON.stringify(decision));
  check(empty !== null && empty.blocker === '',
    'the empty table repeats a prerequisite the decision line already names: ' +
      JSON.stringify(empty?.blocker));

  // Pointer readout and mark hover redraw the foreground, not the underlying
  // intensity raster. Rebuilding the full Float32 -> RGBA image for each move
  // makes the 8-million-sample contract maximum unusable. Contrast is the one
  // interaction that must invalidate the cached raster.
  const rasterReuse = await page.evaluate(() => {
    const proto = CanvasRenderingContext2D.prototype;
    const native = proto.createImageData;
    let calls = 0;
    proto.createImageData = function (...args) {
      calls++;
      return native.apply(this, args);
    };
    try {
      const canvas = document.querySelector('.mk-kymograph');
      const box = canvas.getBoundingClientRect();
      for (let index = 0; index < 20; index++) {
        canvas.dispatchEvent(new PointerEvent('pointermove', {
          bubbles: true,
          clientX: box.left + 80 + index * 3,
          clientY: box.top + 70 + index * 2,
        }));
      }
      const afterMoves = calls;
      const black = document.querySelector('[aria-label="Kymograph black point"]');
      black.value = String(Math.min(999, Number(black.value) + 1));
      black.dispatchEvent(new Event('input', { bubbles: true }));
      return { afterMoves, afterContrast: calls };
    } finally {
      proto.createImageData = native;
    }
  });
  check(rasterReuse.afterMoves === 0,
    'pointer movement rebuilt the full intensity raster ' + rasterReuse.afterMoves + ' times');
  check(rasterReuse.afterContrast === 1,
    'a contrast change rebuilt the intensity raster ' + rasterReuse.afterContrast +
      ' times instead of exactly once');

  const structure = await page.evaluate(() => {
    const box = (selector) => document.querySelector(selector)?.getBoundingClientRect() || null;
    const area = (selector) => {
      const bounds = box(selector);
      return bounds ? bounds.width * bounds.height : 0;
    };
    const roi = document.querySelector('.mk-roi');
    return {
      roiTag: roi?.tagName || '',
      roiRole: roi?.getAttribute('role'),
      roiParent: roi?.parentElement?.tagName || '',
      roiDisabled: roi?.disabled,
      projectionArea: area('.mk-projection'),
      kymographArea: area('.mk-kymograph'),
      verticesOpen: document.querySelector('.mk-details')?.open,
      steps: document.querySelectorAll('.mk-step').length,
    };
  });
  check(structure.roiTag === 'BUTTON' && structure.roiRole === null &&
    structure.roiParent === 'LI' && structure.roiDisabled === false,
  'ROI selectors are not real buttons inside list items');
  check(structure.kymographArea > structure.projectionArea,
    'the kymograph is not the largest image on the page');
  check(structure.verticesOpen === false,
    'the raw ROI vertex list is expanded instead of collapsed');
  check(structure.steps === 0, 'the numbered step strip is still rendered');
  check(
    await page.getByRole('button', { name: 'File', exact: true }).isVisible(),
    'edit mode does not show the Export button',
  );
  const geometryText = await page.locator('.mk-geometry').innerText();
  check(
    geometryText.includes('along the line') && geometryText.includes('start to end straight') &&
      geometryText.includes('path/straight'),
    'length along the line and the straight start-to-end distance are not both reported',
  );
  const roiProgress = await page.locator('.mk-rois-summary').innerText();
  check(roiProgress.includes('0 of 1 lines reviewed') && roiProgress.includes('0 drawn'),
  'fresh line ROI did not remain proposed in the review progress');
  // The ROI chip names the warning.
  const roiWarn = await page.evaluate(() => {
    const node = document.querySelector('.mk-roi-warn');
    return node ? { text: node.textContent, title: node.getAttribute('title') } : null;
  });
  check(roiWarn !== null && !/^\d+ warnings?$/.test(roiWarn.text) &&
    roiWarn.text.includes('direction unknown'),
  'the ROI chip reports a warning count instead of the warning: ' + JSON.stringify(roiWarn));
  const emptyTableSummary = await page.locator('.mk-table-summary').innerText();
  // The table's empty state says "No drawn streaks".
  check(
    !emptyTableSummary.includes('No drawn streaks') &&
      emptyTableSummary.includes('0 of 1 lines accepted'),
    'an unmeasured review was presented as a completed one, or says it twice: ' + emptyTableSummary,
  );
  await openDetails(page);
  const text = await page.locator('body').innerText();
  check(text.includes('Pixel size') && text.includes('0.11 µm/px (user)'),
    'pixel calibration provenance is not visible');
  check(text.includes('Frame interval (of the frames shown)') && text.includes('4 s (user)'),
    'time calibration provenance is not visible');
  check(text.includes('Projection') && text.includes('max · loaded intensities · sampled loaded frames'),
    'projection provenance is not visible');
  check(text.includes('Source-file frames') && text.includes('0–34 of 0–35'),
    'original source-file frame mapping is not visible');
  await page.addScriptTag({ content: CURRENT_APP_SOURCE });
  const sourceValidation = await page.evaluate(async () => {
    const base = JSON.parse(
      document.getElementById('mtrack-kymograph-document').textContent,
    );
    const render = async (mutate) => {
      const raw = structuredClone(base);
      mutate(raw);
      const target = document.createElement('div');
      document.body.appendChild(target);
      const app = await window.MTrackKymograph.mount(target, raw);
      // Open the Info pane before reading the visible sampling details.
      app?.openDrawer('info');
      if (app) app.detailsSection.open = true;
      const text = target.innerText;
      app?.destroy();
      target.remove();
      return text;
    };
    return {
      valid: await render(() => {}),
      validAlternateUtcTimestamp: await render(raw => {
        raw.generated_at = '2026-08-12T12:00:00+0000';
      }),
      invalidTimestamp: await render(raw => { raw.generated_at = '0'; }),
      invalidCalendarTimestamp: await render(raw => {
        raw.generated_at = '2026-02-30T12:00:00Z';
      }),
      nonUtcTimestamp: await render(raw => {
        raw.generated_at = '2026-08-12T12:00:00+01:00';
      }),
      rootExtra: await render(raw => { raw.unexpected = 'blocked'; }),
      observationExtra: await render(raw => { raw.observation.unexpected = 'blocked'; }),
      paramsExtra: await render(raw => { raw.params.unexpected = 'blocked'; }),
      selectionExtra: await render(raw => { raw.params.roi_selection.unexpected = 'blocked'; }),
      projectionExtra: await render(raw => { raw.projection.unexpected = 'blocked'; }),
      contrastExtra: await render(raw => { raw.projection.contrast.unexpected = 'blocked'; }),
      roiExtra: await render(raw => { raw.rois[0].unexpected = 'blocked'; }),
      samplingExtra: await render(raw => { raw.rois[0].sampling.unexpected = 'blocked'; }),
      displayExtra: await render(raw => { raw.rois[0].sampling.display.unexpected = 'blocked'; }),
      axesExtra: await render(raw => { raw.rois[0].axes.unexpected = 'blocked'; }),
      distanceExtra: await render(raw => { raw.rois[0].axes.distance.unexpected = 'blocked'; }),
      timeExtra: await render(raw => { raw.rois[0].axes.time.unexpected = 'blocked'; }),
      summaryExtra: await render(raw => { raw.summary.unexpected = 'blocked'; }),
      missing: await render(raw => { delete raw.source.z_reduction; }),
      extra: await render(raw => { raw.source.unexpected = 'blocked'; }),
      booleanZ: await render(raw => { raw.source.z_reduction = true; }),
      negativeZ: await render(raw => { raw.source.z_reduction = -1; }),
      lowercaseAxes: await render(raw => { raw.source.axes_override = 'tyx'; }),
      longAxes: await render(raw => { raw.source.axes_override = `Y${'Q'.repeat(63)}X`; }),
      missingY: await render(raw => { raw.source.axes_override = 'TX'; }),
      duplicateX: await render(raw => { raw.source.axes_override = 'TYXX'; }),
      duplicateZ: await render(raw => { raw.source.axes_override = 'ZZYX'; }),
      duplicateChannel: await render(raw => { raw.source.axes_override = 'CCYX'; }),
      repeatedUnknown: await render(raw => { raw.source.axes_override = 'QQYX'; }),
      channelWithoutAxis: await render(raw => {
        raw.source.channel = 1;
        raw.source.axes_override = 'TYX';
      }),
      reductionWithoutAxis: await render(raw => {
        raw.source.z_reduction = 'mean';
        raw.source.axes_override = 'TYX';
      }),
      zeroAutoMinSize: await render(raw => {
        raw.params.roi_mode = 'auto';
        raw.params.roi_selection = {
          mode: 'auto',
          n_lines_requested: 1,
          extend_px: 5,
          straight: false,
          min_separation_px: 8,
          ridge: {
            method: 'sato',
            sigmas_px: [1, 2, 3],
            black_ridges: false,
            threshold_value: 0.031,
            threshold_spec: null,
            noise_floor_sd: 5,
            min_length_px: 15,
            min_size_px: 0,
            simplify_eps_px: 1,
          },
        };
        raw.rois[0].source = 'auto_ridge';
      }),
      oversizedRoi: await render(raw => {
        raw.rois[0].sampling.shape = [2, 4_500_001];
      }),
      oversizedProjection: await render(raw => {
        raw.source.width_px = 8192;
        raw.source.height_px = 8193;
        raw.projection.width_px = 8192;
        raw.projection.height_px = 8193;
      }),
      intermediateDistance: await render(raw => {
        raw.rois[0].axes.distance.values[1] +=
          raw.rois[0].step_px * raw.source.pixel_size_um * 0.25;
      }),
    };
  });
  check(
    sourceValidation.valid.includes('Z reduction\nnot recorded') &&
      sourceValidation.valid.includes('Axes override\nnot supplied'),
    'load-time Z reduction and axes override are not visible in Sampling details',
  );
  check(sourceValidation.validAlternateUtcTimestamp.includes('Sampling details'),
    'a valid explicit UTC generated_at offset was rejected');
  check(sourceValidation.invalidTimestamp.includes('UTC ISO timestamp'),
    'a non-ISO generated_at value was accepted');
  check(sourceValidation.invalidCalendarTimestamp.includes('valid timezone-aware UTC ISO timestamp'),
    'an impossible generated_at calendar date was accepted');
  check(sourceValidation.nonUtcTimestamp.includes('UTC ISO timestamp'),
    'a non-UTC generated_at value was accepted');
  for (const [name, path] of [
    ['rootExtra', 'document'],
    ['observationExtra', 'observation'],
    ['paramsExtra', 'params'],
    ['selectionExtra', 'params.roi_selection'],
    ['projectionExtra', 'projection'],
    ['contrastExtra', 'projection.contrast'],
    ['roiExtra', 'rois[0]'],
    ['samplingExtra', 'rois[0].sampling'],
    ['displayExtra', 'rois[0].sampling.display'],
    ['axesExtra', 'roi.axes'],
    ['distanceExtra', 'roi.axes.distance'],
    ['timeExtra', 'roi.axes.time'],
    ['summaryExtra', 'summary'],
  ]) {
    check(
      sourceValidation[name].includes(path + ' must contain exactly'),
      'an unexpected ' + path + ' field was accepted',
    );
  }
  check(sourceValidation.missing.includes('source must contain exactly'),
    'missing source.z_reduction was accepted');
  check(sourceValidation.extra.includes('source must contain exactly'),
    'an unexpected source field was accepted');
  check(sourceValidation.booleanZ.includes('source.z_reduction'),
    'boolean source.z_reduction was accepted');
  check(sourceValidation.negativeZ.includes('source.z_reduction'),
    'negative source.z_reduction was accepted');
  check(sourceValidation.lowercaseAxes.includes('uppercase ASCII axis letters'),
    'lowercase source.axes_override was accepted');
  check(sourceValidation.longAxes.includes('at most 64'),
    'source.axes_override over 64 characters was accepted');
  check(sourceValidation.missingY.includes('exactly one Y and one X'),
    'source.axes_override without Y was accepted');
  check(sourceValidation.duplicateX.includes('exactly one Y and one X'),
    'source.axes_override with duplicate X was accepted');
  check(sourceValidation.duplicateZ.includes('only Q may repeat'),
    'source.axes_override with duplicate Z was accepted');
  check(sourceValidation.duplicateChannel.includes('only Q may repeat'),
    'source.axes_override with duplicate C was accepted');
  check(sourceValidation.repeatedUnknown.includes('Sampling details'),
    'source.axes_override rejected repeated unknown Q axis labels');
  check(sourceValidation.channelWithoutAxis.includes('channel must be 0'),
    'a nonzero source channel without a C axis was accepted');
  check(sourceValidation.reductionWithoutAxis.includes('z_reduction must be null or "max"'),
    'a nondefault Z policy without a Z axis was accepted');
  check(sourceValidation.zeroAutoMinSize.includes('safe integer from 1'),
    'an automatic ridge minimum size of zero was accepted');
  check(sourceValidation.oversizedRoi.includes('per-ROI sample limit'),
    'a kymograph ROI over 8,000,000 float cells was accepted');
  check(sourceValidation.oversizedProjection.includes('decoded-pixel limit'),
    'a highly compressed projection could request an oversized decoded bitmap');
  check(sourceValidation.intermediateDistance.includes('distance.values disagree'),
    'a tampered intermediate distance-axis value was accepted');

  // Host-driven mounting is long-lived. Replacements must own exactly one set
  // of listeners and one decoded projection, preserve dirty state on refused
  // or malformed updates, and release images on every abandoned path.
  const lifecycle = await page.evaluate(async () => {
    const base = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    let resizeListeners = 0;
    let blurListeners = 0;
    let unloadListeners = 0;
    let releasedImages = 0;
    const nativeAdd = window.addEventListener.bind(window);
    const nativeRemove = window.removeEventListener.bind(window);
    const nativeRemoveAttribute = HTMLImageElement.prototype.removeAttribute;
    window.addEventListener = function (type, listener, options) {
      if (type === 'resize') resizeListeners++;
      if (type === 'blur') blurListeners++;
      if (type === 'beforeunload') unloadListeners++;
      return nativeAdd(type, listener, options);
    };
    window.removeEventListener = function (type, listener, options) {
      if (type === 'resize') resizeListeners--;
      if (type === 'blur') blurListeners--;
      if (type === 'beforeunload') unloadListeners--;
      return nativeRemove(type, listener, options);
    };
    HTMLImageElement.prototype.removeAttribute = function (name) {
      if (String(name).toLowerCase() === 'src') releasedImages++;
      return nativeRemoveAttribute.call(this, name);
    };

    const target = document.createElement('div');
    document.body.appendChild(target);
    let app = await window.MTrackKymograph.mount(target, structuredClone(base));
    app.setTool('streak');
    const mountedCounts = { resizeListeners, blurListeners, unloadListeners };

    // Concurrent calls make the first decoded image stale. It must be released
    // without disturbing the later instance.
    const raceTarget = document.createElement('div');
    document.body.appendChild(raceTarget);
    const raceBefore = releasedImages;
    const race = await Promise.all([
      window.MTrackKymograph.mount(raceTarget, structuredClone(base)),
      window.MTrackKymograph.mount(raceTarget, structuredClone(base)),
    ]);
    const staleReleased = race[0] === null && releasedImages > raceBefore;
    race[1]?.destroy();
    raceTarget.remove();
    const afterRaceCounts = { resizeListeners, blurListeners, unloadListeners };

    // Constructor failure happens after decode. The catch path must release the
    // image even though no ReviewApp assignment completed.
    const constructionTarget = document.createElement('div');
    document.body.appendChild(constructionTarget);
    const nativeReplace = constructionTarget.replaceChildren.bind(constructionTarget);
    let firstReplace = true;
    constructionTarget.replaceChildren = (...children) => {
      if (firstReplace) {
        firstReplace = false;
        throw new Error('synthetic construction failure');
      }
      return nativeReplace(...children);
    };
    const constructionBefore = releasedImages;
    const constructionApp = await window.MTrackKymograph.mount(
      constructionTarget,
      structuredClone(base),
    );
    const constructionReleased = constructionApp === null &&
      releasedImages > constructionBefore &&
      /synthetic construction failure/.test(constructionTarget.textContent || '');
    constructionTarget.remove();

    // Integrity failure after construction owns listeners and an image. A
    // throwing TextEncoder reaches that exact async phase; teardown must return
    // listener counts to the still-live primary app and release its image.
    const integrityTarget = document.createElement('div');
    document.body.appendChild(integrityTarget);
    const NativeTextEncoder = window.TextEncoder;
    window.TextEncoder = class ThrowingTextEncoder {
      encode() { throw new Error('synthetic integrity failure'); }
    };
    const integrityBefore = releasedImages;
    const integrityApp = await window.MTrackKymograph.mount(
      integrityTarget,
      structuredClone(base),
    );
    window.TextEncoder = NativeTextEncoder;
    const integrityReleased = integrityApp === null &&
      releasedImages > integrityBefore &&
      /synthetic integrity failure/.test(integrityTarget.textContent || '');
    integrityTarget.remove();
    const afterFailureCounts = { resizeListeners, blurListeners, unloadListeners };

    // The fixture deliberately starts proposed. Accepting it is the lifecycle
    // mutation that makes this mounted review dirty before replacement tests.
    app.setReviewStatus('accepted');
    const dirtyEvent = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(dirtyEvent);
    const dirtyState = {
      dirty: app.hasUnsavedReview(),
      badge: target.querySelector('.mk-save-state')?.textContent || '',
      unloadPrevented: dirtyEvent.defaultPrevented,
    };

    const malformed = structuredClone(base);
    malformed.unexpected = 'blocked';
    const malformedResult = await window.MTrackKymograph.mount(target, malformed);
    const malformedState = {
      same: malformedResult === app,
      dirty: app.hasUnsavedReview(),
      visible: /replacement not loaded.*existing review was kept/i.test(
        target.querySelector('.mk-alert')?.textContent || '',
      ),
      focused: document.activeElement === target.querySelector('.mk-alert'),
    };

    const blockedBefore = releasedImages;
    const blockedResult = await window.MTrackKymograph.mount(target, structuredClone(base));
    const blockedState = {
      same: blockedResult === app,
      dirty: app.hasUnsavedReview(),
      visible: /update paused.*unexported review/i.test(
        target.querySelector('.mk-alert')?.textContent || '',
      ),
      imageReleased: releasedImages > blockedBefore,
      counts: { resizeListeners, blurListeners, unloadListeners },
    };

    const clipboard = { writeText: async () => {} };
    Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true });
    await app.deliver('csv', false);
    const csvStayedDirty = app.hasUnsavedReview();
    await app.deliver('json', false);
    const jsonClearedDirty = !app.hasUnsavedReview();

    // A clipboard grant may settle after the reviewer has changed the review
    // again. Completion of that stale JSON handoff must not mark newer state
    // clean merely because an older snapshot reached the clipboard.
    let resolveClipboard;
    const delayedClipboard = new Promise((resolve) => { resolveClipboard = resolve; });
    clipboard.writeText = () => delayedClipboard;
    app.setReviewStatus('proposed');
    const staleDelivery = app.deliver('json', false);
    app.setReviewStatus('accepted');
    resolveClipboard();
    await staleDelivery;
    const staleJsonStayedDirty = app.hasUnsavedReview();
    app.markReviewSaved();

    // Two clipboard permission requests can settle out of order. Completion
    // of the older JSON request must not claim that the newer CSV panel was
    // copied. The copy-out is also a focus-taking disclosure, so it needs a
    // named region and a keyboard route back to the invoking control.
    const pendingWrites = [];
    clipboard.writeText = (text) => new Promise((resolve, reject) => {
      pendingWrites.push({ text, resolve, reject });
    });
    const olderJson = app.deliver('json', false);
    const newerCsv = app.deliver('csv', false);
    const handoffBefore = {
      title: app.handoff.querySelector('h3')?.textContent || '',
      message: app.handoff.querySelector('p')?.textContent || '',
      role: app.handoff.getAttribute('role'),
      label: app.handoff.getAttribute('aria-label'),
      closeButtons: app.handoff.querySelectorAll('button').length,
    };
    pendingWrites[0].resolve();
    await olderJson;
    const handoffAfterStale = {
      title: app.handoff.querySelector('h3')?.textContent || '',
      message: app.handoff.querySelector('p')?.textContent || '',
    };
    pendingWrites[1].reject(new Error('synthetic clipboard denial'));
    await newerCsv;
    app.handoff.querySelector('textarea')?.focus();
    app.root.dispatchEvent(new KeyboardEvent('keydown', {
      bubbles: true,
      key: 'Escape',
    }));
    const handoffAfterEscape = {
      hidden: app.handoff.hidden,
      focused: document.activeElement?.textContent || '',
    };
    const handoffRace = { handoffBefore, handoffAfterStale, handoffAfterEscape };

    // The provenance vertex copy does not open a handoff until clipboard
    // access fails. That late failure must not replace a review export started
    // afterwards while the permission request was pending.
    const vertexWrites = [];
    clipboard.writeText = (text) => new Promise((resolve, reject) => {
      vertexWrites.push({ text, resolve, reject });
    });
    const vertexCopy = app.geometry.querySelector(
      'button[aria-label="Copy line points, y then x"]',
    );
    vertexCopy.click();
    const newerReview = app.deliver('json', false);
    const vertexBefore = app.handoff.querySelector('h3')?.textContent || '';
    vertexWrites[0].reject(new Error('synthetic older vertex denial'));
    await Promise.resolve();
    await Promise.resolve();
    const vertexAfter = app.handoff.querySelector('h3')?.textContent || '';
    vertexWrites[1].reject(new Error('synthetic review denial'));
    await newerReview;
    const vertexHandoffRace = { vertexBefore, vertexAfter, writes: vertexWrites.length };

    const pointerAccessibility = await (async () => {
      const readout = app.kymoReadout;
      const projectionReadout = app.projectionReadout;
      let readoutMutations = 0;
      let projectionMutations = 0;
      let nameMutations = 0;
      const readoutObserver = new MutationObserver(
        (records) => { readoutMutations += records.length; },
      );
      const nameObserver = new MutationObserver(
        (records) => { nameMutations += records.length; },
      );
      const projectionObserver = new MutationObserver(
        (records) => { projectionMutations += records.length; },
      );
      readoutObserver.observe(readout, { childList: true });
      projectionObserver.observe(projectionReadout, { childList: true, subtree: true });
      nameObserver.observe(app.kymoCanvas, {
        attributes: true,
        attributeFilter: ['aria-label'],
      });
      const rect = app.kymoCanvas.getBoundingClientRect();
      const plot = app.kymoPlot;
      for (let index = 0; index < 25; index++) {
        app.kymoCanvas.dispatchEvent(new PointerEvent('pointermove', {
          bubbles: true,
          pointerId: 91,
          isPrimary: true,
          clientX: rect.left + plot.left + plot.plotW * (0.15 + index / 100),
          clientY: rect.top + plot.top + plot.plotH * (0.2 + index / 100),
        }));
      }
      const projectionRect = app.projectionCanvas.getBoundingClientRect();
      for (let index = 0; index < 25; index++) {
        app.projectionCanvas.dispatchEvent(new PointerEvent('pointermove', {
          bubbles: true,
          pointerId: 92,
          isPrimary: true,
          clientX: projectionRect.left + projectionRect.width * (0.15 + index / 40),
          clientY: projectionRect.top + projectionRect.height * 0.5,
        }));
      }
      await Promise.resolve();
      readoutObserver.disconnect();
      projectionObserver.disconnect();
      nameObserver.disconnect();
      app.onKymoKey({
        key: 'ArrowRight',
        shiftKey: false,
        preventDefault() {},
      });
      return {
        readoutLive: readout.getAttribute('aria-live'),
        readoutMutations,
        projectionLive: projectionReadout.getAttribute('aria-live'),
        projectionMutations,
        nameMutations,
        keyboardStatus: app.kymoCursorStatus.textContent,
      };
    })();

    const pointerLifecycle = (() => {
      const rect = app.kymoCanvas.getBoundingClientRect();
      const plot = app.kymoPlot;
      const point = (x, y, pointerId) => ({
        button: 0,
        isPrimary: true,
        pointerId,
        clientX: rect.left + plot.left + plot.plotW * x,
        clientY: rect.top + plot.top + plot.plotH * y,
      });
      app.kymoCanvas.setPointerCapture = () => {};
      app.kymoCanvas.releasePointerCapture = () => {};

      // Cancellation must preserve even an incomplete, temporarily invalid
      // keyboard-authored editor state rather than normalizing it away.
      app.startFrame.value = '';
      app.endDistance.value = '90.25';
      app.endpointsAuthored = true;
      app.draftFromInputs();
      app.updateEditControls();
      const beforeCancel = {
        draft: structuredClone(app.draft),
        authored: app.endpointsAuthored,
        fields: [app.startFrame, app.startDistance, app.endFrame, app.endDistance]
          .map((input) => input.value),
        range: app.endDistance.nextElementSibling.textContent,
      };
      app.onKymoDown(point(0.1, 0.75, 11));
      app.onKymoMove(point(0.8, 0.25, 11));
      app.kymoCanvas.dispatchEvent(new PointerEvent('pointercancel', {
        pointerId: 11,
      }));
      const cancelled = {
        draft: structuredClone(app.draft),
        authored: app.endpointsAuthored,
        fields: [app.startFrame, app.startDistance, app.endFrame, app.endDistance]
          .map((input) => input.value),
        range: app.endDistance.nextElementSibling.textContent,
        dragging: app.dragging,
        addDisabled: app.addMeasurementButton.disabled,
      };
      app.discardDraft();

      app.onKymoDown(point(0.1, 0.75, 12));
      app.onKymoMove(point(0.45, 0.55, 12));
      app.kymoCanvas.dispatchEvent(new PointerEvent('lostpointercapture', {
        pointerId: 12,
      }));
      const lostCapture = { dragging: app.dragging, authored: app.endpointsAuthored };

      app.onKymoDown(point(0.1, 0.75, 13));
      app.onKymoUp(point(0.8, 0.25, 99));
      const foreignPointerUp = { dragging: app.dragging, pointerId: app.dragPointerId };
      app.cancelKymoDrag();

      app.onKymoDown(point(0.1, 0.75, 14));
      app.onKymoMove(point(0.45, 0.55, 14));
      globalThis.dispatchEvent(new Event('blur'));
      const blurred = { dragging: app.dragging, authored: app.endpointsAuthored };
      return { beforeCancel, cancelled, lostCapture, foreignPointerUp, blurred };
    })();

    const remountBefore = releasedImages;
    app.exportToggle.focus();
    const replacement = await window.MTrackKymograph.mount(target, structuredClone(base));
    const remountState = {
      replaced: replacement !== null && replacement !== app,
      oldDestroyed: app.destroyed,
      oldImageReleased: releasedImages > remountBefore,
      counts: { resizeListeners, blurListeners, unloadListeners },
      focused: document.activeElement?.getAttribute('aria-label') ||
        (document.activeElement?.textContent || '').trim(),
    };
    app = replacement;
    // The successful remount also starts proposed; make an explicit dirty
    // review so the first destroy is required to refuse it.
    app.setReviewStatus('accepted');
    const blockedDestroy = window.MTrackKymograph.destroy(target);
    const forcedDestroy = window.MTrackKymograph.destroy(
      target,
      { discardUnsavedReview: true },
    );
    const cleanEvent = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(cleanEvent);
    const finalState = {
      blockedDestroy,
      forcedDestroy,
      empty: target.childElementCount === 0,
      resizeListeners,
      blurListeners,
      unloadListeners,
      unloadPrevented: cleanEvent.defaultPrevented,
      releasedImages,
    };
    target.remove();
    delete navigator.clipboard;
    window.addEventListener = nativeAdd;
    window.removeEventListener = nativeRemove;
    HTMLImageElement.prototype.removeAttribute = nativeRemoveAttribute;
    return {
      mountedCounts,
      staleReleased,
      afterRaceCounts,
      constructionReleased,
      integrityReleased,
      afterFailureCounts,
      dirtyState,
      malformedState,
      blockedState,
      csvStayedDirty,
      jsonClearedDirty,
      staleJsonStayedDirty,
      handoffRace,
      vertexHandoffRace,
      pointerAccessibility,
      pointerLifecycle,
      remountState,
      finalState,
    };
  });
  check(lifecycle.mountedCounts.resizeListeners === 1 &&
    lifecycle.mountedCounts.blurListeners === 1 &&
    lifecycle.mountedCounts.unloadListeners === 1,
  'initial host mount did not own exactly one resize/unload listener: ' +
    JSON.stringify(lifecycle.mountedCounts));
  check(lifecycle.staleReleased && lifecycle.afterRaceCounts.resizeListeners === 1 &&
    lifecycle.afterRaceCounts.blurListeners === 1 &&
    lifecycle.afterRaceCounts.unloadListeners === 1,
  'superseded mount leaked its decoded image or listeners: ' + JSON.stringify(lifecycle));
  check(lifecycle.constructionReleased && lifecycle.integrityReleased &&
    lifecycle.afterFailureCounts.resizeListeners === 1 &&
    lifecycle.afterFailureCounts.blurListeners === 1 &&
    lifecycle.afterFailureCounts.unloadListeners === 1,
  'construction/integrity failure did not release its image and listeners: ' +
    JSON.stringify(lifecycle));
  check(lifecycle.dirtyState.dirty && lifecycle.dirtyState.unloadPrevented &&
    /not exported/i.test(lifecycle.dirtyState.badge),
  'review mutation did not expose dirty state and beforeunload protection: ' +
    JSON.stringify(lifecycle.dirtyState));
  check(lifecycle.malformedState.same && lifecycle.malformedState.dirty &&
    lifecycle.malformedState.visible && lifecycle.malformedState.focused,
  'malformed replacement was not surfaced while retaining dirty state: ' +
    JSON.stringify(lifecycle.malformedState));
  check(lifecycle.blockedState.same && lifecycle.blockedState.dirty &&
    lifecycle.blockedState.visible && lifecycle.blockedState.imageReleased &&
    lifecycle.blockedState.counts.resizeListeners === 1 &&
    lifecycle.blockedState.counts.blurListeners === 1 &&
    lifecycle.blockedState.counts.unloadListeners === 1,
  'refused valid replacement leaked or replaced the dirty review: ' +
    JSON.stringify(lifecycle.blockedState));
  check(lifecycle.csvStayedDirty && lifecycle.jsonClearedDirty,
    'CSV cleared dirty state or successful Review JSON copy did not clear it');
  check(lifecycle.staleJsonStayedDirty,
    'stale Review JSON clipboard completion cleared a newer review mutation');
  check(lifecycle.handoffRace.handoffBefore.title === 'Streaks table' &&
    lifecycle.handoffRace.handoffBefore.message === 'Select and copy the complete text below.' &&
    lifecycle.handoffRace.handoffBefore.role === 'region' &&
    lifecycle.handoffRace.handoffBefore.label === 'Export copy-out' &&
    lifecycle.handoffRace.handoffBefore.closeButtons === 1 &&
    lifecycle.handoffRace.handoffAfterStale.title === 'Streaks table' &&
    lifecycle.handoffRace.handoffAfterStale.message ===
      'Select and copy the complete text below.' &&
    lifecycle.handoffRace.handoffAfterEscape.hidden &&
    lifecycle.handoffRace.handoffAfterEscape.focused === 'File',
  'stale clipboard completion or copy-out dismissal corrupted the current handoff: ' +
    JSON.stringify(lifecycle.handoffRace));
  check(lifecycle.vertexHandoffRace.vertexBefore === 'Marks file' &&
    lifecycle.vertexHandoffRace.vertexAfter === 'Marks file' &&
    lifecycle.vertexHandoffRace.writes === 2,
  'older ROI-vertex clipboard failure replaced the newer review handoff: ' +
    JSON.stringify(lifecycle.vertexHandoffRace));
  check(lifecycle.pointerAccessibility.readoutLive === null &&
    lifecycle.pointerAccessibility.readoutMutations > 0 &&
    lifecycle.pointerAccessibility.projectionLive === null &&
    lifecycle.pointerAccessibility.projectionMutations > 0 &&
    lifecycle.pointerAccessibility.nameMutations === 0 &&
    /Kymograph cursor/.test(lifecycle.pointerAccessibility.keyboardStatus),
  'pointer motion flooded a live region/canvas name, or keyboard cursor feedback disappeared: ' +
    JSON.stringify(lifecycle.pointerAccessibility));
  check(JSON.stringify(lifecycle.pointerLifecycle.cancelled.draft) ===
    JSON.stringify(lifecycle.pointerLifecycle.beforeCancel.draft) &&
    lifecycle.pointerLifecycle.cancelled.authored ===
      lifecycle.pointerLifecycle.beforeCancel.authored &&
    JSON.stringify(lifecycle.pointerLifecycle.cancelled.fields) ===
      JSON.stringify(lifecycle.pointerLifecycle.beforeCancel.fields) &&
    lifecycle.pointerLifecycle.cancelled.range === 'Use 0–42 px.' &&
    lifecycle.pointerLifecycle.cancelled.range === lifecycle.pointerLifecycle.beforeCancel.range &&
    !lifecycle.pointerLifecycle.cancelled.dragging &&
    lifecycle.pointerLifecycle.cancelled.addDisabled &&
    !lifecycle.pointerLifecycle.lostCapture.dragging &&
    !lifecycle.pointerLifecycle.lostCapture.authored &&
    lifecycle.pointerLifecycle.foreignPointerUp.dragging &&
    lifecycle.pointerLifecycle.foreignPointerUp.pointerId === 13 &&
    !lifecycle.pointerLifecycle.blurred.dragging &&
    !lifecycle.pointerLifecycle.blurred.authored,
  'cancel/lost-capture/foreign-pointer/blur did not preserve pointer ownership: ' +
    JSON.stringify(lifecycle.pointerLifecycle));
  check(lifecycle.remountState.replaced && lifecycle.remountState.oldDestroyed &&
    lifecycle.remountState.oldImageReleased &&
    lifecycle.remountState.counts.resizeListeners === 1 &&
    lifecycle.remountState.counts.blurListeners === 1 &&
    lifecycle.remountState.counts.unloadListeners === 1 &&
    lifecycle.remountState.focused === 'File',
  'successful remount did not transfer lifecycle/image ownership: ' +
    JSON.stringify(lifecycle.remountState));
  check(lifecycle.finalState.blockedDestroy === false &&
    lifecycle.finalState.forcedDestroy === true && lifecycle.finalState.empty &&
    lifecycle.finalState.resizeListeners === 0 && lifecycle.finalState.blurListeners === 0 &&
    lifecycle.finalState.unloadListeners === 0 &&
    !lifecycle.finalState.unloadPrevented,
  'destroy guard/cleanup left resources behind: ' + JSON.stringify(lifecycle.finalState));
  check(
    text.includes('How rates are computed'),
    'the rate method section is missing',
  );
  await openLayers(page);
  const blackSlider = page.getByLabel('Kymograph black point');
  await blackSlider.fill('200');
  check(
    await blackSlider.getAttribute('aria-valuetext') ===
      await page.locator('.mk-toolbar .mk-control').nth(0).locator('.mk-small').innerText(),
    'black-point slider aria-valuetext does not match its displayed intensity',
  );
  const whiteSlider = page.getByLabel('Kymograph white point');
  await whiteSlider.fill('850');
  check(
    await whiteSlider.getAttribute('aria-valuetext') ===
      await page.locator('.mk-toolbar .mk-control').nth(1).locator('.mk-small').innerText(),
    'white-point slider aria-valuetext does not match its displayed intensity',
  );
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  // File notes show the flag messages.
  const unknownMessage = await page.evaluate(() => JSON.parse(
    document.getElementById('mtrack-kymograph-document').textContent,
  ).qc.flags.find((flag) => flag.code === 'unknown_growth_direction')?.message || '');
  check(text.includes('File notes') && unknownMessage.length > 0 &&
    text.includes(unknownMessage.slice(0, 40)) && !text.includes('unknown_growth_direction'),
  'QC flag message is not visible, or its code name is');

  // The artifact's CSP disallows web fonts. Read the canvas context's parsed font family
  // and check that it matches the document's installed family.
  const typography = await page.evaluate(() => ({
    cssSans: getComputedStyle(document.documentElement).getPropertyValue('--mk-sans').trim(),
    cssMono: getComputedStyle(document.documentElement).getPropertyValue('--mk-mono').trim(),
    domFamily: getComputedStyle(document.querySelector('.mk-app')).fontFamily,
    canvasFont: document.querySelector('.mk-kymograph').getContext('2d').font,
  }));
  check(typography.domFamily === typography.cssSans,
    'the document font-family is not --mk-sans: ' + typography.domFamily);
  // Every canvas label is in the document's one sans face, numerals included,
  // and none is under the 13px floor.
  check(typography.canvasFont === '13px ' + typography.cssSans,
    'canvas tick font is not 13px of the document\'s --mk-sans: ' + typography.canvasFont);
  check(!/\bInter\b/.test(typography.cssSans + typography.cssMono + typography.domFamily),
    'a font family the artifact cannot carry is still named in the stack');

  // Apply the style for each flag's level. The record still carries exactly three keys for
  // each flag.
  const severity = await page.evaluate(() => {
    const list = document.querySelector('.mk-flag-list');
    const first = list?.querySelector('li');
    if (!first) return null;
    // No kymograph document can raise an info flag today — every producer in
    // _qc() is warn — so the info rule is exercised on the markup the app
    // builds, in the artifact's own stylesheet, rather than on a document that
    // could not validate.
    const probe = first.cloneNode(true);
    probe.setAttribute('data-level', 'info');
    list.appendChild(probe);
    // Severity is carried by the glyph (▲ for warn, a dot for info) and the
    // colour of the level word; the list has no fill or border to compare.
    const result = {
      levels: [...list.querySelectorAll('li[data-level]')].map((li) => li.dataset.level),
      warnLevel: getComputedStyle(first.querySelector('.mk-flag-level')).color,
      warnGlyph: getComputedStyle(first, '::before').content,
      infoLevel: getComputedStyle(probe.querySelector('.mk-flag-level')).color,
      infoGlyph: getComputedStyle(probe, '::before').content,
      keys: 0,
    };
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    result.keys = Math.max(...raw.qc.flags.map((flag) => Object.keys(flag).length));
    probe.remove();
    return result;
  });
  check(severity !== null && severity.levels.includes('warn'),
    'QC flags do not carry their level as a styling hook');
  check(severity !== null && severity.warnLevel !== severity.infoLevel &&
    severity.warnGlyph !== severity.infoGlyph,
    'info and warn flags are styled identically: ' + JSON.stringify(severity));
  check(severity !== null && severity.keys === 3,
    'a QC flag gained a key; kymograph_id and every committed record would change');

  // Show the complete ROI label in the wrapping provenance list so it remains readable by
  // touch and keyboard when the rail clips it.
  await openDetails(page);
  const truncation = await page.evaluate(() => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    const label = raw.rois[0].label;
    const name = document.querySelector('.mk-roi-name');
    const terms = [...document.querySelectorAll('.mk-side-section dt')].map((n) => n.textContent);
    const labelDd = document.querySelector('.mk-roi-label-full');
    const clippedWithoutTitle = [];
    for (const node of document.querySelectorAll('.mk-app *')) {
      if (node.children.length || node.closest('.mk-sr-only')) continue;
      if (node.scrollWidth - node.clientWidth <= 1 || !node.clientWidth) continue;
      if (!node.getAttribute('title')) {
        clippedWithoutTitle.push(node.className + ':' + node.textContent.slice(0, 40));
      }
    }
    return {
      label,
      nameTitle: name?.getAttribute('title'),
      hasLabelTerm: terms.includes('Label'),
      labelDdText: labelDd?.textContent || '',
      labelDdClipped: labelDd ? labelDd.scrollWidth - labelDd.clientWidth > 1 : true,
      labelDdWraps: labelDd ? getComputedStyle(labelDd).whiteSpace !== 'nowrap' : false,
      clippedWithoutTitle,
    };
  });
  check(truncation.nameTitle === truncation.label,
    'the ROI name does not carry its full label on title');
  check(truncation.hasLabelTerm && truncation.labelDdText === truncation.label,
    'the provenance list does not carry the full ROI label');
  check(!truncation.labelDdClipped && truncation.labelDdWraps,
    'the provenance ROI label is itself clipped instead of wrapping');
  check(truncation.clippedWithoutTitle.length === 0,
    'text is clipped with no title and is unrecoverable: ' +
      truncation.clippedWithoutTitle.join(' | '));

  const beforeAcceptance = await page.evaluate(() => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    return {
      reviewStatus: raw.rois[0]?.review_status,
      decision: document.querySelector('.mk-decision-state')?.textContent || '',
      addDisabled: document.querySelector('button[aria-label="Add streak"]')?.disabled,
    };
  });
  check(beforeAcceptance.reviewStatus === 'proposed' &&
    /Accept the line to draw streaks on it\./u.test(beforeAcceptance.decision) &&
    beforeAcceptance.addDisabled,
  'line fixture default was not a blocked proposed ROI: ' + JSON.stringify(beforeAcceptance));

  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  await page.getByRole('button', { name: 'Accept line' }).click();
  await openDetails(page);
  const liveDetails = await page.locator('.mk-context .mk-side-section').first().innerText();
  check(liveDetails.includes('Review status\naccepted'),
    'sampling details did not update accepted review status');
  check(liveDetails.includes('Growth direction\nstart to end'),
    'sampling details did not update growth direction');
  // The endpoint fields open empty: all four are typed.
  await openEnds(page);
  await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('0');
  await page.getByLabel('Start distance in pixels').fill('0');
  await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('1');
  await page.getByLabel('End distance in pixels').fill('1');
  const oneFramePreview = await page.locator('.mk-preview').innerText();
  // Still the singular check it always was. The numeral moved from "1" to
  // "1.00" when durations went to three significant figures — a duration is the
  // difference of two fractional rows, not a count — so this matches the number
  // rather than a literal, and keeps asserting the noun agrees with it.
  check(/duration 1(\.0+)? frame(?![s\w])/u.test(oneFramePreview) &&
    !/\b1(\.0+)? frames\b/u.test(oneFramePreview),
  'one-frame duration was not rendered in the singular: ' + oneFramePreview.slice(0, 80));
  const endFrameInput = page.getByLabel('End frame (of the frames shown)', { exact: true });
  const endDistanceInput = page.getByLabel('End distance in pixels');
  const addStreak = page.getByRole('button', { name: 'Add streak', exact: true });
  const range = (input) => input.evaluate((node) => {
    const hint = document.getElementById(node.getAttribute('aria-describedby'));
    return hint && !hint.hidden ? hint.textContent : '';
  });
  await endFrameInput.fill('90.25');
  await endFrameInput.blur();
  check(await endFrameInput.inputValue() === '90.25' && await addStreak.isDisabled() &&
    await range(endFrameInput) === 'Use 0–17 frames.',
  'an out-of-range frame stays typed, names the frame range and blocks Add');
  await endFrameInput.fill('1');
  await endDistanceInput.fill('-12.25');
  await endDistanceInput.blur();
  check(await endDistanceInput.inputValue() === '-12.25' && await addStreak.isDisabled() &&
    await range(endDistanceInput) === 'Use 0–42 px.',
  'an out-of-range position stays typed, names the pixel range and blocks Add');
  await endDistanceInput.fill('1');
  check(await addStreak.isEnabled() && !(await range(endFrameInput)) && !(await range(endDistanceInput)),
    'correcting the typed ends clears both range messages and restores Add');
  // A fractional pointer row is a measurement. Python interpolates its source frame from
  // the recorded row. Use four screen pixels per sampled interval so the test can select
  // exact quarter rows through the UI.
  const START_ROW = 3.25;
  const END_ROW = 12;
  await page.locator('.mk-draft-cancel').click();
  const shape = await page.evaluate(() => JSON.parse(
    document.getElementById('mtrack-kymograph-document').textContent).rois[0].sampling.shape);
  const canvas = page.locator('.mk-kymograph');
  const height = 4 * (shape[0] - 1) * 4 + 16 + 48;
  const old = await canvas.boundingBox();
  const viewport = page.viewportSize();
  await page.setViewportSize({ width: viewport.width, height: viewport.height + height - old.height });
  await page.waitForFunction((height) => document.querySelector('.mk-kymograph').height === height, height);
  const kymoBox = await canvas.boundingBox();
  const pos = (row) => kymoBox.y + 16 + row * ((height - 64) / (shape[0] - 1));
  await page.mouse.move(kymoBox.x + kymoBox.width * 0.52, pos(START_ROW));
  await page.mouse.down();
  await page.mouse.move(kymoBox.x + kymoBox.width * 0.64, pos(END_ROW));
  await page.mouse.up();
  const landedRows = {
    start: Number(await page.getByLabel('Start frame (of the frames shown)', { exact: true }).inputValue()),
    end: Number(await page.getByLabel('End frame (of the frames shown)', { exact: true }).inputValue()),
  };
  check(landedRows.start === START_ROW && landedRows.end === END_ROW,
    'the pointer could not be landed on rows ' + START_ROW + ' and ' + END_ROW
      + '; it stopped at ' + landedRows.start + ' and ' + landedRows.end + '. If those are whole '
      + 'numbers, the row is being quantised on its way out of dataPoint and no drag can reach a '
      + 'fractional row at all — which is the defect, not a flaky pointer.');
  check(
    Number(await page.getByLabel('End frame (of the frames shown)', { exact: true }).inputValue()) >
      Number(await page.getByLabel('Start frame (of the frames shown)', { exact: true }).inputValue()),
    'pointer drag did not set time-ordered numeric endpoints',
  );
  // The columns are typed rather than dragged. This test is about the row, and
  // an exact 18 px of displacement is what lets the rate below be a number
  // instead of a range.
  await page.getByLabel('Start distance in pixels').fill('10');
  await page.getByLabel('End distance in pixels').fill('28');
  await page.getByLabel('Segment phase').selectOption('pause');
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'pause measurement without a criterion was addable');
  check((await page.getByRole('button', { name: 'Add streak' }).getAttribute('title') || '')
    .includes('Record the pause criterion'),
  'Add, disabled for a missing pause criterion, does not say so in its title');
  await page.getByLabel('Note', { exact: true }).fill('absolute rate below 0.1 µm/min');
  check(!(await page.locator('button[aria-label="Add streak"]').isDisabled()),
    'pause measurement with a criterion remained disabled');
  await page.getByLabel('Note', { exact: true }).fill('');
  await page.getByLabel('Segment phase').selectOption('shrink');
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'sign-conflicting shrink measurement was addable');
  check((await page.locator('.mk-preview').innerText()).includes('conflicts with the growth-axis slope'),
    'sign conflict is not explained');
  await page.getByLabel('Segment phase').selectOption('growth');
  await page.getByLabel('Note', { exact: true }).fill('=1+1');
  check(!(await page.locator('button[aria-label="Add streak"]').isDisabled()),
    'valid growth measurement was disabled');
  // Every number the fractional row reaches, stated rather than pattern-matched.
  //
  //   rows 3.25 -> 12          8.75 frames
  //   x 4.00 s per loaded frame  35.0 s
  //   18 px x 0.11 µm/px         1.98 µm
  //   1.98 µm / 35 s x 60        3.394285714... -> 3.39 µm/min
  //
  // Round the start row to 3 and all four move together: 9.00 frames, 36.0 s,
  // and 3.30 µm/min. The displacement is the only one that does not, which is
  // why asserting it alone would prove nothing. A reviewer reading 3.30 has no
  // way to tell it from 3.39 — same units, same shape, plausible either way —
  // so this is exactly the kind of wrong number that leaves a suite green.
  const fractionalPreview = await page.locator('.mk-preview').innerText();
  check(fractionalPreview.includes('duration 8.75 frames / 35.0 s'),
    'a fractional-row duration was not reported exactly: rows 3.25 and 12 span 8.75 frames at '
      + '4.00 s each. Quantising either row moves both numbers — the contract\'s own example, '
      + '3.25 rounded to 3, reads "9.00 frames / 36.0 s". Shown: '
      + fractionalPreview.replace(/\n/gu, ' · '));
  check(fractionalPreview.includes('ROI rate 3.39 µm/min'),
    'the growth rate does not follow from the fractional rows: 18 px at 0.11 µm/px over 35.0 s '
      + 'is 3.39 µm/min. Quantising the start row moves it while the displacement stays 18.0 px, '
      + 'so the displacement alone would never show it — 3.25 rounded to 3 reads 3.30. Shown: '
      + fractionalPreview.replace(/\n/gu, ' · '));
  check(/fractional/.test(await page.getByLabel('Start frame (of the frames shown)', { exact: true }).getAttribute('title') || ''),
  'fractional endpoint timing was not explained on the reviewer-visible surface');
  await page.getByRole('button', { name: 'Add streak' }).click();
  // When adding disables the focused Add button, move focus within the app so it can
  // receive Escape and undo.
  check(await page.evaluate(() =>
    document.activeElement?.getAttribute('aria-label') === 'Start frame (of the frames shown)'),
  'adding a segment dropped keyboard focus out of the editor');
  await openPane(page, 'Streaks');
  check(await page.locator('.mk-table').getAttribute('aria-label') ===
    'Kymograph segment measurements',
  'segment table has no complete accessible name');
  // The table uses the movie's frames. Loaded frame 3.25 in this stride-two
  // fixture is movie frame 6.5, and must keep the fractional position.
  check((await page.locator('.mk-table').innerText()).includes('(6.5, 10)'),
    'the table did not show the fractional movie frame the reviewer placed: '
      + (await page.locator('.mk-table').innerText()).replace(/\n/gu, ' · ').slice(0, 200));
  check(await page.locator('.mk-table tbody tr').count() === 1,
    'new measurement did not appear in table');
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'committing a segment left the same endpoints armed for an accidental duplicate');
  check((await page.locator('.mk-preview').innerText()).includes('Draw or type new endpoints'),
    'committing a segment did not explain that a new measurement needs new endpoints');
  // Replace the empty-state paragraph with the confirmation.
  check(!(await page.locator('.mk-preview').innerText()).includes('No segment defined yet'),
    'the "Segment 1 added" confirmation sits beside a stale "No segment defined yet": ' +
      (await page.locator('.mk-preview').innerText()).replace(/\s+/gu, ' '));
  // A disabled Add says why, on hover and to assistive technology.
  const addReason = await page.evaluate(() => {
    const add = document.querySelector('button[aria-label="Add streak"]');
    const described = document.getElementById(add?.getAttribute('aria-describedby') || '');
    return { disabled: add?.disabled, title: add?.title || '', described: described?.textContent || '' };
  });
  check(addReason.disabled && addReason.title.includes('Draw or type new endpoints') &&
    addReason.described === addReason.title,
  'the disabled Add does not carry its reason as title and description: ' + JSON.stringify(addReason));
  check((await page.locator('.mk-table').innerText()).includes('New'),
    'new measurement was not marked as a browser preview');
  await openPane(page, 'Lines');
  check((await page.locator('.mk-rois-summary').innerText()).includes('1 drawn'),
    'ROI progress did not count the added segment');
  await openPane(page, 'Streaks');
  check(
    (await page.locator('.mk-table-summary').innerText())
      .includes('1 drawn streak on 1 path · 0 stored, 1 new'),
    'the segment summary did not separate browser previews from Python values',
  );

  const downloadPromise = page.waitForEvent('download');
  await exportChoice(page, 'Marks file');
  const download = await downloadPromise;
  check((await download.suggestedFilename()).endsWith('.review.json'),
    'review JSON normal download had the wrong filename');
  // The movie extension is dropped and the record identity prefix is kept, so
  // two records from one movie export to different names.
  const identityPrefix = await page.evaluate(() => JSON.parse(
    document.getElementById('mtrack-kymograph-document').textContent,
  ).kymograph_id.slice(7, 15));
  check(await download.suggestedFilename() ===
    'browser-fixture.kymograph-' + identityPrefix + '.review.json',
  'review JSON filename does not name the movie stem and record identity: ' +
    await download.suggestedFilename());
  check(await page.locator('.mk-save-state').textContent() === 'Review exported',
    'the save badge does not report the export it just made');
  const csvDownloadPromise = page.waitForEvent('download');
  await exportChoice(page, 'Streaks table');
  const csvDownload = await csvDownloadPromise;
  // "*.measurements.csv" is the name the docs give Python's authoritative CSV.
  check(csvDownload.suggestedFilename().endsWith('.streaks.csv'),
    'the streak CSV downloads under the wrong name: ' +
      csvDownload.suggestedFilename());
  const applyNote = await page.evaluate(() =>
    document.querySelector('.mk-apply-note')?.textContent || '');
  // The chat instruction names the exported review file.
  check(applyNote.includes('Export the marks file, then apply it') &&
    applyNote.includes('mtrack kymograph-apply-review') &&
    applyNote.includes('in the chat: ask the assistant to apply') &&
    !applyNote.includes('mt_apply_kymograph_review') && !/Python|mtrack\.apply_/u.test(applyNote),
  'the export does not state that the review must be applied before a rate is reported');
  // The commands quote the file the page just saved, not a REVIEW.json
  // placeholder. Only the record path stays a placeholder: nothing in the
  // record says where Python wrote it.
  const reviewName = await download.suggestedFilename();
  const reviewBase = reviewName.replace(/\.review\.json$/u, '');
  // The shell command continues its lines with a backslash; read it joined.
  const joined = applyNote.replace(/ \\\n\s*/gu, ' ');
  check(joined.includes('mtrack kymograph-apply-review RECORD.json ' + reviewName +
      ' --output ' + reviewBase + '.reviewed.json --csv ' + reviewBase + '.measurements.csv') &&
    applyNote.includes('ask the assistant to apply ' + reviewName + ' to this kymograph') &&
    !/\bREVIEW(ED)?\.json\b/u.test(applyNote),
  'the Python commands do not name the review file the page saves (' + reviewName + '): ' +
    applyNote.replace(/\s+/gu, ' ').slice(0, 400));

  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('end_to_start');
  await copyOut(page, 'Marks file');
  const exported = JSON.parse(await page.locator('.mk-handoff textarea').inputValue());
  check(exported.schema === 'mtrack.kymograph.review.v1', 'copy-out review schema is wrong');
  check(/^sha256:[a-f0-9]{64}$/u.test(exported.projection_sha256),
    'copy-out review did not bind the projection digest');
  check(exported.measurements.length === 1, 'copy-out review lost the measurement');
  // The row Python will interpolate the frame from. `=== 3.25`, not "is a
  // number": the previous form of this line asserted `=== 0`, which a rounded
  // row satisfies as readily as a preserved one.
  check(exported.measurements[0].start.row === START_ROW &&
    exported.measurements[0].end.row === END_ROW,
  'the review JSON did not carry the drawn endpoint rows out unquantised: '
    + JSON.stringify([exported.measurements[0].start.row, exported.measurements[0].end.row])
    + ' rather than [' + START_ROW + ', ' + END_ROW + ']');
  // The two derived values a quantised row moves, asserted as exact arithmetic
  // on the rows rather than as formatted text: 12 - 3.25 and 8.75 x 4.00 s.
  // The rate is left to the rendered string above — three significant figures
  // is all the reviewer is shown and all this fixture can defend.
  check(exported.measurements[0].preview.duration_frames === END_ROW - START_ROW &&
    exported.measurements[0].preview.duration_s === (END_ROW - START_ROW) * 4,
  'the exported preview does not follow from the exported rows: '
    + JSON.stringify(exported.measurements[0].preview));
  check(exported.roi_reviews[0].review_status === 'accepted',
    'copy-out review lost ROI acceptance');
  check(exported.measurements[0].classification === 'unclassified',
    'direction reversal left a sign-conflicting biological classification');
  check(exported.measurements[0].classification_note === '=1+1',
    'review JSON altered reviewer text while preparing CSV-safe output');
  await copyOut(page, 'Streaks table');
  const previewCsv = await page.locator('.mk-handoff textarea').inputValue();
  check(previewCsv.includes("'=1+1"),
    'preview CSV did not neutralize a reviewer-controlled formula cell');
  check(
    previewCsv.includes('start_source_frame') &&
      previewCsv.includes('end_source_frame'),
    'preview CSV omitted original source-frame columns');

  // A different valid projection PNG cannot be substituted while retaining
  // the record's declared digest, and required QC cannot be suppressed.
  const tampered = await page.evaluate(async () => {
    const raw = JSON.parse(
      document.getElementById('mtrack-kymograph-document').textContent,
    );
    const canvas = document.createElement('canvas');
    canvas.width = raw.projection.width_px;
    canvas.height = raw.projection.height_px;
    const context = canvas.getContext('2d');
    context.fillStyle = '#7f3fbf';
    context.fillRect(0, 0, canvas.width, canvas.height);
    raw.projection.data_url = canvas.toDataURL('image/png');
    const target = document.createElement('div');
    document.body.appendChild(target);
    const app = await window.MTrackKymograph.mount(target, raw);
    const exportButtons = [...target.querySelectorAll('button')]
      .filter((button) => /^(?:Marks file|Streaks table|Picture)$/u
        .test(button.textContent || ''));
    const copy = target.querySelector('.mk-copy-chat');
    const points = target.querySelector('[aria-label="Copy line points, y then x"]');
    const fiji = [...target.querySelectorAll('.mk-fiji-menu [role="menuitem"]')];
    const before = app.handoffOperationVersion;
    target.querySelector('canvas.mk-kymograph').dispatchEvent(
      new KeyboardEvent('keydown', { key: 'c', bubbles: true, cancelable: true }),
    );
    copy.click();
    points.click();
    fiji.forEach((item) => item.click());
    return {
      badge: target.querySelector('.mk-integrity')?.textContent || '',
      state: target.querySelector('.mk-integrity')?.dataset.state || '',
      alert: target.querySelector('.mk-alert')?.textContent || '',
      exportCount: exportButtons.length,
      allExportsDisabled: exportButtons.every((button) => button.disabled),
      copiesBlocked: copy.disabled && points.disabled && fiji.length === 2 && fiji.every((item) => item.disabled) &&
        before === app.handoffOperationVersion,
      sameReason: [copy, points, ...fiji].every((button) => button.title === exportButtons[0].title) &&
        copy.title.includes('File check failed'),
    };
  });
  check(tampered.badge === 'File check failed',
    'substituted projection did not fail browser integrity');
  // The badge text is built from the problem list, and the delete and undo
  // guards read the integrity state. Both have to say failed.
  check(tampered.state === 'failed',
    'a projection digest mismatch left the integrity state at ' + JSON.stringify(tampered.state));
  check(tampered.alert.includes('the movie picture has changed'),
    'projection digest failure was not explained');
  check(tampered.exportCount === 3 && tampered.allExportsDisabled,
    'review export remained enabled after projection substitution');
  check(tampered.copiesBlocked && tampered.sameReason,
    'failed file check blocks Copy for chat, c, Fiji and line points with the same reason as Marks file');
  const suppressedQc = await page.evaluate(async () => {
    const raw = JSON.parse(
      document.getElementById('mtrack-kymograph-document').textContent,
    );
    raw.qc.flags = [];
    const target = document.createElement('div');
    document.body.appendChild(target);
    await window.MTrackKymograph.mount(target, raw);
    return target.textContent || '';
  });
  check(suppressedQc.includes('qc must exactly match'),
    'browser accepted a record with required QC warnings removed');

  // Both aspect modes centre raster cells on their sample coordinates.
  const registration = await page.evaluate(async () => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    const target = document.createElement('div');
    document.body.appendChild(target);
    const app = await window.MTrackKymograph.mount(target, raw);
    const decoded = app.currentDecoded();
    const raster = app.makeIntensityCanvas();
    const errors = {};
    const original = CanvasRenderingContext2D.prototype.drawImage;
    for (const aspect of ['fit', 'square']) {
      app.aspect = aspect;
      const calls = [];
      CanvasRenderingContext2D.prototype.drawImage = function (image, ...rest) {
        if (image === raster) calls.push(rest);
        return original.call(this, image, ...rest);
      };
      try {
        app.drawKymograph();
      } finally {
        CanvasRenderingContext2D.prototype.drawImage = original;
      }
      if (calls.length !== 1 || (calls[0].length !== 4 && calls[0].length !== 8)) {
        errors[aspect] = 'raster drawn ' + calls.length + ' times';
        continue;
      }
      // The page may draw a column range only (edge columns are left out).
      const [sx, , sw] = calls[0].length === 8 ? calls[0] : [0, 0, decoded.cols];
      const [dx, dy, dw, dh] = calls[0].slice(-4);
      let worst = 0;
      for (const row of [0, decoded.rows - 1]) {
        for (const column of [sx, sx + sw - 1]) {
          const point = app.canvasPoint({ row, column });
          worst = Math.max(
            worst,
            Math.abs(dx + (column - sx + 0.5) * dw / sw - point.x),
            Math.abs(dy + (row + 0.5) * dh / decoded.rows - point.y),
          );
        }
      }
      errors[aspect] = worst;
    }
    // Source coordinates identify pixel centres. Pointing to the centre of the last pixel
    // reads its index.
    const plot = app.projectionPlot;
    const rect = app.projectionCanvas.getBoundingClientRect();
    app.onProjectionPointer({
      clientX: rect.left + plot.x0 + (raw.source.width_px - 0.5) * plot.scale,
      clientY: rect.top + plot.y0 + (raw.source.height_px - 0.5) * plot.scale,
    });
    errors.projection = app.projectionCursor;
    errors.expected = { x: raw.source.width_px - 1, y: raw.source.height_px - 1 };
    window.MTrackKymograph.destroy(target, { discardUnsavedReview: true });
    target.remove();
    return errors;
  });
  check(registration.fit < 0.01 && registration.square < 0.01,
    'kymograph raster cells are not centred on their sample coordinates (worst offset, ' +
      'screen px): ' + JSON.stringify(registration));
  check(registration.projection !== null &&
    Math.abs(registration.projection.x - registration.expected.x) < 1e-6 &&
    Math.abs(registration.projection.y - registration.expected.y) < 1e-6,
  'the projection does not map source coordinates to pixel centres: ' +
    JSON.stringify([registration.projection, registration.expected]));

  // Rejecting an ROI with a segment opens an in-page prompt that works in a sandbox
  // without `allow-modals`.
  const dialogs = [];
  const onDialog = (dialog) => {
    dialogs.push(dialog.message());
    dialog.dismiss().catch(() => {});
  };
  page.on('dialog', onDialog);
  // The tamper checks above mounted two more apps on this page; stay on the
  // artifact's own root.
  const mainRoot = page.locator('#mtrack-kymograph-root');
  const rejectState = () => page.evaluate(() => {
    const root = document.getElementById('mtrack-kymograph-root');
    return {
      open: root.querySelector('.mk-reject-confirm')?.hidden === false,
      text: root.querySelector('.mk-reject-confirm-text')?.textContent || '',
      focus: document.activeElement?.textContent || '',
      status: root.querySelector('.mk-roi[aria-current="true"] .mk-state')?.textContent,
      rows: root.querySelectorAll('.mk-table tbody tr').length,
    };
  });
  await openPane(mainRoot, 'Lines');
  await mainRoot.getByRole('button', { name: 'Reject line' }).click();
  const asked = await rejectState();
  check(dialogs.length === 0 && asked.open && asked.text.includes('1 streak') &&
    asked.focus === 'Keep line' && asked.status === 'accepted' && asked.rows === 1,
  'rejecting an ROI with a segment did not ask on the page first: ' + JSON.stringify(asked));
  // Without the on-page question there is nothing below to press.
  if (asked.open) {
    await mainRoot.getByRole('button', { name: 'Keep line' }).click();
    const kept = await rejectState();
    check(!kept.open && kept.status === 'accepted' && kept.rows === 1 &&
      kept.focus === 'Reject line',
    'Keep line did not leave the ROI and its segment unchanged: ' + JSON.stringify(kept));
    await openPane(mainRoot, 'Lines');
    await mainRoot.getByRole('button', { name: 'Reject line' }).click();
    await mainRoot.getByRole('button', { name: 'Reject and remove 1 streak' }).click();
    const rejected = await rejectState();
    check(dialogs.length === 0 && !rejected.open && rejected.status === 'rejected' &&
      rejected.rows === 0,
    'confirming the on-page rejection did not reject the ROI: ' + JSON.stringify(rejected));
  }
  // Undo restores the line decision first. Only the next undo restores the
  // deleted streak, once its line is accepted again.
  await mainRoot.getByRole('button', { name: 'Accept line' }).click();
  await openEnds(mainRoot);
  await mainRoot.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('2');
  await mainRoot.getByLabel('Start distance in pixels').fill('0');
  await mainRoot.getByLabel('End frame (of the frames shown)', { exact: true }).fill('12');
  await mainRoot.getByLabel('End distance in pixels').fill('10');
  await mainRoot.getByRole('button', { name: 'Add streak' }).click();
  await openPane(mainRoot, 'Streaks');
  await mainRoot.locator('.mk-table tbody tr button.mk-btn-danger').first().click();
  await openPane(mainRoot, 'Lines');
  await mainRoot.getByRole('button', { name: 'Reject line' }).click();
  const afterRejectUndo = await page.evaluate(() => {
    const root = document.getElementById('mtrack-kymograph-root');
    root.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'z', ctrlKey: true }));
    return {
      undoHidden: root.querySelector('.mk-undo')?.hidden,
      rows: root.querySelectorAll('.mk-table tbody tr').length,
      status: root.querySelector('.mk-roi[aria-current="true"] .mk-state')?.textContent,
    };
  });
  check(afterRejectUndo.undoHidden === false && afterRejectUndo.rows === 0 &&
    afterRejectUndo.status === 'accepted',
    'undo did not restore the rejected line before its streak: ' + JSON.stringify(afterRejectUndo));
  await mainRoot.locator('.mk-kymograph').press('Meta+z');
  check(await mainRoot.locator('.mk-table tbody tr').count() === 1,
    'the second undo did not restore the streak onto its accepted line');
  page.off('dialog', onDialog);
  await retireArtifact(page);
}

// A still image is a real degenerate input, not a time series. The browser
// must accept Python's fail-closed QC list while withholding every visual or
// interactive suggestion that a slope could be measured.
{
  const page = await openArtifact('single-frame.html');
  await openDetails(page);
  const info = await page.locator('[data-pane="info"]').innerText();
  await openPane(page, 'Streaks');
  const streaks = await page.locator('[data-pane="streaks"]').innerText();
  await openLayers(page);
  const state = await page.evaluate(({ info, streaks }) => {
    const raw = JSON.parse(
      document.getElementById('mtrack-kymograph-document').textContent,
    );
    const integrity = document.querySelector('.mk-integrity');
    const integrityDetail = document.querySelector('.mk-alert');
    const noTimeNotice = document.querySelector('.mk-notice');
    const kymograph = document.querySelector('.mk-kymograph');
    const bodyText = document.body.innerText;
    const colorProbe = document.createElement('span');
    colorProbe.style.color = 'var(--mk-warn)';
    colorProbe.style.backgroundColor = 'var(--mk-warn-soft)';
    document.body.appendChild(colorProbe);
    const expectedWarningColor = getComputedStyle(colorProbe).color;
    const expectedWarningBackground = getComputedStyle(colorProbe).backgroundColor;
    colorProbe.remove();
    const noticeStyle = noTimeNotice ? getComputedStyle(noTimeNotice) : null;
    const noticeBox = noTimeNotice?.getBoundingClientRect();
    const kymographBox = kymograph?.getBoundingClientRect();
    return {
      normalRoot:
        document.querySelectorAll('.mk-app > .mk-header, .mk-app > .mk-stage').length === 2 &&
        !document.querySelector('.mk-fatal'),
      oneFrame:
        raw.source.n_frames === 1 &&
        raw.rois.length === 1 &&
        raw.rois[0].sampling.shape[0] === 1 &&
        JSON.stringify(raw.rois[0].sampling.frame_indices) === '[0]',
      qcVisible:
        !info.includes('single_frame_no_time_axis') &&
        info.includes('Only one frame was sampled'),
      integrityText: integrity?.textContent || '',
      integrityState: integrity?.dataset.state || '',
      integrityDetail: integrityDetail?.textContent || '',
      warningProminent:
        noTimeNotice?.hidden === false &&
        noTimeNotice.getAttribute('role') === 'status' &&
        noTimeNotice.textContent === 'One frame. No time axis or rate.' &&
        noTimeNotice.title === 'A single loaded frame means no time axis: no slope, duration, or rate ' +
          'can be measured. A kymograph needs at least two frames.' &&
        noticeStyle?.color === expectedWarningColor &&
        noticeStyle?.backgroundColor === expectedWarningBackground &&
        noticeBox?.width > 0 &&
        noticeBox?.height > 0 &&
        kymographBox?.width > 0 &&
        noticeBox.bottom <= kymographBox.top,
      noTimeAxis:
        bodyText.includes('Single loaded frame: the vertical axis carries no time') &&
        /there is no time axis/i.test(streaks) &&
        ![bodyText, info, streaks].some((text) => text.includes('0→0')),
    };
  }, { info, streaks });
  check(state.normalRoot, 'single-frame artifact did not render the normal app UI');
  check(state.oneFrame, 'single-frame fixture is not a genuine one-row Python document');
  check(state.qcVisible, 'single_frame_no_time_axis QC warning is not visible');
  // Digest integrity and scientific fitness answer different questions. A
  // valid document can faithfully say that it contains no measurable time
  // axis; making its SHA-256 state fail because that warning is present would
  // blur the exact signal used to detect substituted data. Keep that signal
  // narrow, and separately require the scientific limitation to occupy a
  // visible amber status row immediately before the kymograph it qualifies.
  check(
    state.integrityText === 'File checks passed' &&
      state.integrityState === 'verified' &&
      state.integrityDetail.includes(
        'The movie picture, the sampled values and the record are unchanged since mtrack wrote them.',
      ) &&
      state.warningProminent,
    'single-frame artifact did not separate verified digests from a prominent no-time-axis warning',
  );
  // The strip is hidden until a streak is started; Add stays disabled under it.
  check(await page.evaluate(() => [...document.querySelectorAll('button')]
    .find((node) => node.textContent.trim() === 'Add streak')?.disabled === true),
    'single-frame artifact allowed a speed measurement to be added');
  check(state.noTimeAxis, 'single-frame artifact presented 0→0 as a real time axis');
  // The single-frame path is the one whose last ctx.font is the sans stack, so
  // it pairs with the mono check on initial.html to cover both families.
  const sansFont = await page.evaluate(() => ({
    css: getComputedStyle(document.documentElement).getPropertyValue('--mk-sans').trim(),
    canvas: document.querySelector('.mk-kymograph').getContext('2d').font,
  }));
  check(sansFont.canvas === '13px ' + sansFont.css,
    'canvas sans font is not the document\'s --mk-sans: ' + JSON.stringify(sansFont));
  // The other half of the empty-state pair: here there is a real blocker, and
  // it has to be named rather than left to be found as a greyed-out button.
  const blocked = await page.evaluate(() =>
    document.querySelector('.mk-empty-blocker')?.textContent || '');
  check(/no time axis/.test(blocked) && /at least two frames|two frames/.test(blocked),
    'the single-frame empty state does not name the missing time axis: ' + JSON.stringify(blocked));
  await retireArtifact(page);
}

// Comet pixels can support a growth streak but do not offer pause or shrink
// labels in the authoring control.
{
  const page = await openArtifact('comet.html');
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  const values = await page.getByLabel('Segment phase').locator('option')
    .evaluateAll((options) => options.map((option) => option.value));
  check(values.includes('growth'), 'comet artifact did not offer growth classification');
  check(!values.includes('pause') && !values.includes('shrink'),
    'comet artifact offered pause or shrink classification');
  const cometMessage = await page.evaluate(() => JSON.parse(
    document.getElementById('mtrack-kymograph-document').textContent,
  ).qc.flags.find((flag) => flag.code === 'comet_marks_growth_only')?.message || '');
  await openDetails(page);
  const cometText = await page.locator('body').innerText();
  check(cometMessage.length > 0 && cometText.includes(cometMessage.slice(0, 40)) &&
    !cometText.includes('comet_marks_growth_only'),
  'comet scientific limitation is not visible, or its code name is');
  await retireArtifact(page);
}

// Partial calibration: physical distance remains available, time stays in
// frames, and no µm/min claim appears.
{
  const page = await openArtifact('partial.html');
  await checkClockWording(page, check, 'time since the first frame shown (frame, downward)', ' (of the frames shown)');
  check((await page.locator('.mk-facts').textContent()).includes('space calibrated; time in frames'),
    'partial calibration facts are wrong');
  await openEnds(page);
  await page.waitForFunction(() => {
    const select = document.querySelector(
      'select[aria-label="Growth direction for selected ROI"]',
    );
    return select && !select.disabled && select.getClientRects().length > 0;
  }, undefined, { timeout: 60_000 });
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  await page.getByRole('button', { name: 'Accept line' }).click();
  await page.getByRole('button', { name: 'Streak', exact: true }).click();
  // The endpoint fields open on placeholder values. An accepted ROI alone must
  // not be committable, or a click would write a rate the reviewer never drew.
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'a measurement was addable from untouched endpoint placeholders');
  check((await page.locator('.mk-preview').innerText()).includes('Drag on the kymograph to draw a streak'),
    'the unauthored state previewed a rate instead of saying nothing is defined');
  await page.getByLabel('Note', { exact: true }).evaluate((note) => {
    note.value = 'classification metadata is not an endpoint';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  });
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'editing only classification metadata authored placeholder endpoints');
  await page.getByLabel('Note', { exact: true }).evaluate((note) => {
    note.value = '';
    note.dispatchEvent(new Event('input', { bubbles: true }));
  });
  // The first Enter on an unauthored ROI must open a new segment at the cursor.
  // A draft always exists, built from the placeholder fields, so an Enter that
  // tests for the draft instead of for authorship silently keeps the
  // placeholder origin as the segment start.
  await page.locator('.mk-kymograph').focus();
  for (let step = 0; step < 3; step++) await page.keyboard.press('ArrowDown');
  for (let step = 0; step < 4; step++) await page.keyboard.press('ArrowRight');
  await page.keyboard.press('Enter');
  const firstEnter = {
    startFrame: await page.getByLabel('Start frame (of the frames shown)', { exact: true }).inputValue(),
    endFrame: await page.getByLabel('End frame (of the frames shown)', { exact: true }).inputValue(),
    startDistance: await page.getByLabel('Start distance in pixels').inputValue(),
    endDistance: await page.getByLabel('End distance in pixels').inputValue(),
  };
  check(
    firstEnter.startFrame === firstEnter.endFrame &&
      firstEnter.startDistance === firstEnter.endDistance &&
      Number(firstEnter.startFrame) === 3 &&
      Number(firstEnter.startDistance) === 4,
    'the first Enter kept the placeholder origin instead of starting the segment at the cursor',
  );
  for (let step = 0; step < 3; step++) await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  check(
    Number(await page.getByLabel('End frame (of the frames shown)', { exact: true }).inputValue()) === 6 &&
      Number(await page.getByLabel('Start frame (of the frames shown)', { exact: true }).inputValue()) === 3,
    'the second Enter did not close the segment on the cursor',
  );
  await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('2');
  await page.getByLabel('Start distance in pixels').fill('1');
  await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('9');
  await page.getByLabel('End distance in pixels').fill('5');
  // 4 px over 7 frames at 0.11 µm/px is 0.0629 µm/frame. The unit check below
  // passes on a pixel slope printed with a µm label (0.571).
  const spatialPreview = (await page.locator('.mk-preview').innerText()).replace(/\s+/gu, ' ');
  check(/ROI rate 0\.0629 µm\/frame/u.test(spatialPreview),
    'spatial-only ROI rate is not 4 px / 7 frames x 0.11 µm/px: ' + spatialPreview);
  await page.getByRole('button', { name: 'Add streak' }).click();
  await openPane(page, 'Streaks');
  const tableText = await page.locator('.mk-table').innerText();
  check(tableText.includes('µm/frame'), 'spatial-only rate is not shown in µm/frame');
  check(!tableText.includes('µm/min'), 'spatial-only artifact claimed µm/min');
  await retireArtifact(page);
}

// A shrink keeps its sign, and a record calibrated on the time axis only gives
// its rate in px/min. The other previews under test are growth segments with
// both axes calibrated, where a lost sign or a missing factor of 60 cannot show.
{
  const page = await openArtifact('initial.html');
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  await page.getByRole('button', { name: 'Accept line' }).click();
  await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('0');
  await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('10');
  await page.getByLabel('Start distance in pixels').fill('28');
  await page.getByLabel('End distance in pixels').fill('10');
  await page.getByLabel('Segment phase').selectOption('shrink');
  // -18 px over 10 frames: -1.98 µm, and -1.8 px/frame x 0.11 µm/px x 60 / 4 s
  // is -2.97 µm/min along the growth axis (start to end).
  const shrinkPreview = (await page.locator('.mk-preview').innerText()).replace(/\s+/gu, ' ');
  check(/displacement -18\.0 px \/ -1\.98 µm/u.test(shrinkPreview),
    'a shrink displacement lost its sign: ' + shrinkPreview);
  check(/growth-axis rate -2\.97 µm\/min/u.test(shrinkPreview),
    'the growth-axis rate of a shrink is not -2.97 µm/min: ' + shrinkPreview);
  // WebKit does not focus a button on a mouse click, and the click blurs the
  // field that had focus, so Add runs with focus on <body>. Focus must still
  // end in the editor, inside the app root that handles Escape.
  const focusAfterBodyClick = await page.evaluate(() => {
    document.activeElement?.blur();
    [...document.querySelectorAll('button')]
      .find((button) => button.textContent === 'Add streak')?.click();
    const active = document.activeElement;
    return {
      rows: document.querySelectorAll('.mk-table tbody tr').length,
      label: active?.getAttribute('aria-label') || active?.tagName || '',
    };
  });
  check(focusAfterBodyClick.rows === 1 && focusAfterBodyClick.label === 'Start frame (of the frames shown)',
    'Add streak clicked with focus on <body> left focus outside the editor: ' +
      JSON.stringify(focusAfterBodyClick));

  const temporalRaw = JSON.parse(await page.locator('#mtrack-kymograph-document').textContent());
  temporalRaw.source.pixel_size_um = null;
  temporalRaw.source.pixel_size_calibration_source = 'assumed';
  temporalRaw.source.calibration_source = 'assumed';
  temporalRaw.qc.physical_rate_calibrated = false;
  temporalRaw.qc.flags.unshift({
    level: 'warn',
    code: 'no_calibration',
    message: 'Physical values that require pixel size are not given. ' +
      'Pixel and frame measurements remain available.',
  });
  for (const roi of temporalRaw.rois) {
    roi.axes.distance.unit = 'px';
    roi.axes.distance.physical = false;
    roi.axes.distance.values = roi.axes.distance.values.map((_, index) => index * roi.step_px);
  }
  temporalRaw.kymograph_id = kymographIdentity(temporalRaw);
  const temporalPreview = await page.evaluate(async (raw) => {
    const target = document.createElement('div');
    document.body.appendChild(target);
    const app = await window.MTrackKymograph.mount(target, raw);
    if (!app) return 'not mounted: ' + (target.textContent || '').slice(0, 300);
    for (const [input, value] of [
      [app.startFrame, 0], [app.startDistance, 10], [app.endFrame, 10], [app.endDistance, 28],
    ]) {
      input.value = String(value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const text = (target.querySelector('.mk-preview')?.textContent || '');
    app.destroy();
    target.remove();
    return text;
  }, temporalRaw);
  // 18 px over 10 frames at 4 s per frame is 1.8 x 60 / 4 = 27.0 px/min.
  check(/ROI rate\s*27\.0 px\/min/u.test(temporalPreview),
    'time-only ROI rate is not 18 px / 10 frames x 60 / 4 s = 27.0 px/min: ' + temporalPreview);

  // A line that starts on the image border: its letter badge (a 22 px box)
  // stays whole inside the projection canvas, and a dot marks the true start.
  const borderRaw = JSON.parse(await page.locator('#mtrack-kymograph-document').textContent());
  borderRaw.rois[0].vertices_yx = [[0, 0], [0, 42]];
  borderRaw.kymograph_id = kymographIdentity(borderRaw);
  const badges = await page.evaluate(async (raw) => {
    const arcs = [];
    const boxes = [];
    const arc = CanvasRenderingContext2D.prototype.arc;
    const rect = CanvasRenderingContext2D.prototype.rect;
    CanvasRenderingContext2D.prototype.arc = function (x, y, radius, ...rest) {
      if (this.canvas.classList.contains('mk-projection')) arcs.push({ x, y, radius });
      return arc.call(this, x, y, radius, ...rest);
    };
    CanvasRenderingContext2D.prototype.rect = function (x, y, w, h) {
      if (this.canvas.classList.contains('mk-projection')) boxes.push({ x, y, w, h });
      return rect.call(this, x, y, w, h);
    };
    const target = document.createElement('div');
    document.body.appendChild(target);
    try {
      const app = await window.MTrackKymograph.mount(target, raw);
      arcs.length = 0;
      boxes.length = 0;
      app?.drawProjection();
      const box = target.querySelector('.mk-projection')?.getBoundingClientRect();
      app?.destroy();
      return { app: !!app, width: box?.width || 0, height: box?.height || 0, arcs, boxes };
    } finally {
      CanvasRenderingContext2D.prototype.arc = arc;
      CanvasRenderingContext2D.prototype.rect = rect;
      target.remove();
    }
  }, borderRaw);
  const badgeBoxes = badges.boxes.filter((value) => value.h === 22);
  check(badges.app && badgeBoxes.length === 1 && badgeBoxes.every((value) =>
    value.x >= 0 && value.y >= 0 &&
      value.x + value.w <= Math.round(badges.width) && value.y + value.h <= Math.round(badges.height)) &&
    badges.arcs.some((value) => value.radius === 3),
  'an end badge on the image border was cut by the canvas edge: ' + JSON.stringify(badges));
  check(badges.arcs.some((value) => value.radius === 3),
    'a badge moved off the border left no dot at the true end: ' + JSON.stringify(badges));
  await retireArtifact(page);
}

// Reopened reviewed record: preserve Python source state and reject tampered
// authoritative rate arithmetic before it can be displayed.
{
  const page = await openArtifact('measured.html');
  await openPane(page, 'Streaks');
  // The µm/min rate is the number a reviewer opens the table for, so it must
  // show without a sideways scroll at the three widths the page is built for,
  // and the pinned Action column must not cover it.
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(200);
    const rate = await page.evaluate(() => {
      const table = document.querySelector('.mk-table');
      const wrap = table?.closest('.mk-table-wrap');
      if (!table || !wrap) return { error: 'no segment table' };
      wrap.scrollLeft = 0;
      table.scrollIntoView({ block: 'center' });
      const heads = [...table.querySelectorAll('thead th')].map((th) => th.textContent.trim());
      const at = heads.indexOf('Rate');
      const cell = table.querySelector('tbody tr')?.children[at];
      if (at < 0 || !cell) return { error: 'no Rate column', heads };
      const range = document.createRange();
      range.selectNodeContents(cell);
      const text = range.getBoundingClientRect();
      const view = wrap.getBoundingClientRect();
      const hit = document.elementFromPoint(text.right - 2, text.top + text.height / 2);
      return {
        text: cell.textContent.trim(),
        inside: text.left >= view.left && text.right <= view.right,
        uncovered: !!hit && cell.contains(hit),
      };
    });
    check(!rate.error && /µm\/min/.test(rate.text) && rate.inside && rate.uncovered,
      'the segment rate is not visible without scrolling at ' + width + ' px: ' + JSON.stringify(rate));
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  const tableText = await page.locator('.mk-table').innerText();
  check(tableText.includes('Stored'), 'reviewed row lost its stored state');
  check(tableText.includes('front edge followed'), 'reviewed classification note was lost');
  check(tableText.includes('source frames 4→24'),
    'reviewed row did not map loaded endpoints to strided source frames');
  await page.locator('.mk-table tbody tr').first().focus();
  await page.keyboard.press('Enter');
  const keyboardEdit = await page.evaluate(() => ({
    label: document.activeElement?.getAttribute('aria-label') || '',
    tag: document.activeElement?.tagName || '',
    addLabel: [...document.querySelectorAll('button')]
      .find((button) => /Save streak/.test(button.textContent || ''))?.textContent || '',
  }));
  check(keyboardEdit.label === 'Note' && keyboardEdit.tag === 'INPUT' &&
    /Save streak/.test(keyboardEdit.addLabel),
  'keyboard row activation dropped focus instead of entering the streak card: ' +
    JSON.stringify(keyboardEdit));
  await page.getByRole('button', {
    name: 'Cancel this edit and leave the saved segment unchanged',
  }).click();
  const rowsBeforeKeyboardDelete = await page.locator('.mk-table tbody tr').count();
  await page.locator('button[aria-label^="Delete "]').first().focus();
  await page.keyboard.press('Space');
  const keyboardDelete = await page.evaluate(() => ({
    rows: document.querySelectorAll('.mk-table tbody tr').length,
    editing: [...document.querySelectorAll('button')]
      .some((button) => /Save streak/.test(button.textContent || '')),
    active: document.activeElement?.getAttribute('aria-label') || '',
  }));
  check(keyboardDelete.rows === rowsBeforeKeyboardDelete - 1 &&
    !keyboardDelete.editing && /Undo the last delete/.test(keyboardDelete.active),
  'Space on the nested Delete button was stolen by the row edit handler: ' +
    JSON.stringify({ rowsBeforeKeyboardDelete, keyboardDelete }));
  // The native edit shortcuts belong to the focused field.
  await openEnds(page);
  const number = page.getByLabel('Start frame (of the frames shown)', { exact: true });
  const note = page.getByLabel('Note', { exact: true });
  const modifier = process.platform === 'darwin' ? 'Meta' : 'Control';
  const rowsNow = () => page.locator('.mk-table tbody tr').count();
  const fieldHasFocus = (field) => field.evaluate((node) => node === document.activeElement);
  await number.fill('2');
  await number.press(modifier + '+z');
  check(await fieldHasFocus(number) && await rowsNow() === rowsBeforeKeyboardDelete - 1,
    'Cmd/Ctrl+Z in an Exact ends field restored a deleted segment or lost field focus');
  // Native Undo can clear the number, which closes the draft card. Reopen it
  // before pressing Undo on the note itself.
  await number.fill('2');
  await note.fill('word');
  await note.press(modifier + '+z');
  const restoredFromNote =
    await rowsNow() !== rowsBeforeKeyboardDelete - 1;
  check(await fieldHasFocus(note) && !restoredFromNote,
    'Cmd/Ctrl+Z in the note field restored a deleted segment or lost field focus');
  if (await rowsNow() === rowsBeforeKeyboardDelete - 1) {
    await openPane(page, 'Streaks');
    await page.getByRole('button', { name: /Undo the last delete/ }).click();
  }
  check(await rowsNow() === rowsBeforeKeyboardDelete,
    'keyboard-deleted measurement was not restored for the remaining fixture');
  await openEnds(page);
  await number.fill('2');
  await number.press(modifier + '+Shift+z');
  check(await fieldHasFocus(number) && await rowsNow() === rowsBeforeKeyboardDelete,
    'redo in an Exact ends field reapplied a saved streak deletion or lost field focus');
  await note.fill('word');
  await note.press(modifier + '+Shift+z');
  check(await fieldHasFocus(note) && await rowsNow() === rowsBeforeKeyboardDelete,
    'redo in the note field reapplied a saved streak deletion or lost field focus');
  const fatal = await page.evaluate(async () => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    raw.measurements[0].rate.value += 1000;
    const target = document.createElement('div');
    document.body.appendChild(target);
    await window.MTrackKymograph.mount(target, raw);
    return target.textContent;
  });
  check(fatal.includes('stale endpoint arithmetic'), 'tampered Python rate was accepted');
  await page.addScriptTag({ content: CURRENT_APP_SOURCE });
  const strictMeasurement = await page.evaluate(async () => {
    const base = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    const render = async (mutate) => {
      const raw = structuredClone(base);
      mutate(raw);
      const target = document.createElement('div');
      document.body.appendChild(target);
      const app = await window.MTrackKymograph.mount(target, raw);
      const text = target.textContent || '';
      app?.destroy();
      target.remove();
      return text;
    };
    return {
      measurement: await render(raw => { raw.measurements[0].unexpected = 'blocked'; }),
      endpoint: await render(raw => { raw.measurements[0].start.unexpected = 'blocked'; }),
      rate: await render(raw => { raw.measurements[0].rate.unexpected = 'blocked'; }),
      endpointPhysical: await render(raw => { raw.measurements[0].start.distance_um += 1; }),
      speed: await render(raw => { raw.measurements[0].speed_um_min += 1; }),
    };
  });
  check(strictMeasurement.measurement.includes('measurements[0] must contain exactly'),
    'an unexpected measurement field was accepted');
  check(strictMeasurement.endpoint.includes('measurements[0].start must contain exactly'),
    'an unexpected endpoint field was accepted');
  check(strictMeasurement.rate.includes('measurements[0].rate must contain exactly'),
    'an unexpected rate field was accepted');
  check(strictMeasurement.endpointPhysical.includes('stale endpoint arithmetic'),
    'tampered endpoint physical arithmetic was accepted');
  check(strictMeasurement.speed.includes('measurements[0].speed_um_min'),
    'a stored speed_um_min that disagrees with its endpoints was accepted: ' +
      strictMeasurement.speed.slice(0, 300));

  const boundedRaw = JSON.parse(
    await page.locator('#mtrack-kymograph-document').textContent(),
  );
  const boundedTemplate = boundedRaw.measurements[0];
  boundedRaw.measurements = Array.from({ length: 2001 }, (_, index) => ({
    ...structuredClone(boundedTemplate),
    id: 'bulk-' + index,
  }));
  boundedRaw.summary.n_measurements = boundedRaw.measurements.length;
  // Measurements are part of the scientific identity. This adversarial-size
  // fixture must therefore carry a valid identity too; otherwise the viewer is
  // correct to block every mutation before the presentation cap is exercised.
  boundedRaw.kymograph_id = kymographIdentity(boundedRaw);
  const boundedPresentation = await page.evaluate(async (raw) => {
    const template = raw.measurements[0];
    const target = document.createElement('div');
    document.body.appendChild(target);
    const app = await window.MTrackKymograph.mount(target, raw);
    const retainedVerificationBytes = Boolean(
      app?.v.projectionBytes || app?.v.decoded.some((value) => value.bytes),
    );
    // Add one browser-authored segment after the presentation cap. It must be
    // pinned into the bounded view rather than silently existing only in the
    // export where its author cannot inspect, edit or delete it.
    const authored = structuredClone(template);
    for (const [input, value] of [
      [app.startFrame, authored.start.frame],
      [app.startDistance, authored.start.distance_px],
      [app.endFrame, authored.end.frame],
      [app.endDistance, authored.end.distance_px],
    ]) {
      input.value = String(value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
    app.classSelect.value = authored.classification;
    app.classSelect.dispatchEvent(new Event('input', { bubbles: true }));
    app.commitMeasurement();
    const newId = app.measurements.at(-1).id;
    const visibleIds = [...target.querySelectorAll(
      '.mk-table tbody tr button[aria-label^="Edit "]',
    )].map((button) => button.getAttribute('aria-label').slice(5));
    const presentationStable = app.renderedMeasurements() === app.renderedMeasurements();
    const originalMeasurements = app.measurements;
    let browserCreatedReads = 0;
    let summaryReads = 0;
    let roiReads = 0;
    let idReads = 0;
    app.measurements = Array.from({ length: 10_000 }, (_, index) => ({
      get id() {
        idReads++;
        return index === 9_999 ? 'hover-target' : 'hostile-' + index;
      },
      get roi_id() {
        roiReads++;
        return template.roi_id;
      },
      get browserCreated() {
        browserCreatedReads++;
        return false;
      },
      get authoritative() {
        summaryReads++;
        return null;
      },
      get classification() {
        summaryReads++;
        return 'unclassified';
      },
    }));
    app.invalidateMeasurementPresentation();
    app.markScope();
    const initialPresentationReads = browserCreatedReads;
    const initialSummaryReads = summaryReads;
    const initialRoiReads = roiReads;
    browserCreatedReads = 0;
    summaryReads = 0;
    roiReads = 0;
    idReads = 0;
    app.hovered = 'hover-target';
    app.hoveredMeasurement = app.measurements.at(-1);
    for (let index = 0; index < 20; index++) {
      app.markScope();
      app.renderTableSummary();
      app.updateSteps();
      app.syncMarkTarget();
    }
    const cachedPresentationReads = browserCreatedReads;
    const cachedSummaryReads = summaryReads;
    const cachedRoiReads = roiReads;
    const cachedIdReads = idReads;
    app.measurements = originalMeasurements;
    app.hovered = null;
    app.hoveredMeasurement = null;
    app.invalidateMeasurementPresentation();
    app.renderTableSummary();
    const result = {
      app: !!app,
      rows: target.querySelectorAll('.mk-table tbody tr').length,
      summary: target.querySelector('.mk-table-summary')?.textContent || '',
      canvasLabel: target.querySelector('.mk-kymograph')?.getAttribute('aria-label') || '',
      reviewMeasurements: app?.reviewDocument().measurements.length || 0,
      csvLines: app?.csvText().trim().split(/\r?\n/).length || 0,
      retainedVerificationBytes,
      newId,
      newVisible: visibleIds.includes(newId),
      presentationStable,
      initialPresentationReads,
      cachedPresentationReads,
      initialSummaryReads,
      cachedSummaryReads,
      initialRoiReads,
      cachedRoiReads,
      cachedIdReads,
    };
    app?.destroy();
    target.remove();
    return result;
  }, boundedRaw);
  check(boundedPresentation.app && boundedPresentation.rows === 2000,
    'large valid record was rejected or rendered an unbounded table: ' +
      JSON.stringify(boundedPresentation));
  check(/2,000.*all 2,002/i.test(boundedPresentation.summary) &&
    /2,000.*2,002.*exports retain all/i.test(boundedPresentation.canvasLabel),
  'bounded presentation did not disclose shown/total and full export retention: ' +
    JSON.stringify(boundedPresentation));
  check(boundedPresentation.reviewMeasurements === 2002 && boundedPresentation.csvLines === 2003,
    'presentation cap truncated Review JSON or CSV export: ' +
      JSON.stringify(boundedPresentation));
  check(boundedPresentation.newVisible,
    'a segment authored after the presentation cap was hidden from its own reviewer: ' +
      JSON.stringify(boundedPresentation));
  check(boundedPresentation.presentationStable &&
    boundedPresentation.initialPresentationReads === 10_000 &&
    boundedPresentation.cachedPresentationReads === 0 &&
    boundedPresentation.initialSummaryReads === 20_000 &&
    boundedPresentation.cachedSummaryReads === 0 &&
    boundedPresentation.initialRoiReads === 10_000 &&
    // syncMarkTarget reads the one cached hovered object once per call. That
    // is bounded; the regression is a scan of the 10k backing array.
    boundedPresentation.cachedRoiReads <= 20 &&
    boundedPresentation.cachedIdReads === 0,
  'bounded presentation, step, or hover state rescanned the hostile source: ' +
    JSON.stringify(boundedPresentation));
  check(!boundedPresentation.retainedVerificationBytes,
    'integrity-only projection or ROI byte copies remained live after verification');

  // A resumed review whose ids skip a number (a segment was deleted before the
  // record was applied). New ids, Undo delete and export must keep every
  // measurement id distinct: Python refuses a review that repeats one.
  const gapRaw = JSON.parse(await page.locator('#mtrack-kymograph-document').textContent());
  gapRaw.measurements = ['measurement-1', 'measurement-3'].map((id) => ({
    ...structuredClone(gapRaw.measurements[0]),
    id,
  }));
  gapRaw.summary.n_measurements = gapRaw.measurements.length;
  gapRaw.kymograph_id = kymographIdentity(gapRaw);
  const resumed = await page.evaluate(async (raw) => {
    const open = async () => {
      const target = document.createElement('div');
      document.body.appendChild(target);
      const app = await window.MTrackKymograph.mount(target, structuredClone(raw));
      return { target, app };
    };
    const close = ({ target, app }) => {
      app?.destroy();
      target.remove();
    };
    const ids = (app) => app.measurements.map((measurement) => measurement.id);
    const byId = (app, id) => app.measurements.find((measurement) => measurement.id === id);
    const addSegment = (app) => {
      const template = raw.measurements[0];
      for (const [input, value] of [
        [app.startFrame, template.start.frame],
        [app.startDistance, template.start.distance_px],
        [app.endFrame, template.end.frame],
        [app.endDistance, template.end.distance_px],
      ]) {
        input.value = String(value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }
      app.classSelect.value = template.classification;
      app.classSelect.dispatchEvent(new Event('input', { bubbles: true }));
      app.commitMeasurement();
    };
    const out = {};
    let view = await open();
    if (!view.app) return { mounted: (view.target.textContent || '').slice(0, 300) };
    out.integrity = view.app.integrity;
    addSegment(view.app);
    addSegment(view.app);
    out.twoAdds = ids(view.app);
    close(view);

    view = await open();
    view.app.deleteMeasurement(byId(view.app, 'measurement-3'));
    addSegment(view.app);
    view.app.stepHistory(-1);
    view.app.stepHistory(-1);
    out.deleteAddUndo = ids(view.app);
    out.exported = view.app.reviewDocument().measurements.map((measurement) => measurement.id);
    close(view);

    view = await open();
    view.app.deleteMeasurement(byId(view.app, 'measurement-1'));
    view.app.deleteMeasurement(byId(view.app, 'measurement-3'));
    view.app.stepHistory(-1);
    out.undoOnce = ids(view.app);
    // However a repeat arises, export refuses it rather than write a file
    // Python will reject.
    view.app.measurements.push(view.app.measurements[0]);
    await view.app.deliver('json', true);
    out.refusal = (view.app.handoff.querySelector('h3')?.textContent || '') + ' | ' +
      (view.app.handoff.querySelector('textarea')?.value || '').slice(0, 300);
    view.app.measurements.pop();
    close(view);
    return out;
  }, gapRaw);
  const distinct = (values) => Array.isArray(values) && new Set(values).size === values.length;
  check(resumed.integrity === 'verified',
    'the resumed record with an id gap did not open verified: ' + JSON.stringify(resumed));
  check(distinct(resumed.twoAdds) && resumed.twoAdds.length === 4,
    'a new segment reused an existing measurement id: ' + JSON.stringify(resumed.twoAdds));
  check(distinct(resumed.deleteAddUndo) && resumed.deleteAddUndo.length === 2 &&
    resumed.deleteAddUndo.includes('measurement-3') && distinct(resumed.exported),
  'delete, add and Undo delete repeated a measurement id: ' + JSON.stringify(resumed));
  check(JSON.stringify(resumed.undoOnce) === JSON.stringify(['measurement-3']),
    'Undo delete did not restore the latest deletion: ' + JSON.stringify(resumed.undoOnce));
  check(/^Export unavailable \| Two segments have the id measurement-3,/u.test(resumed.refusal || ''),
    'export did not refuse two segments with one id: ' + JSON.stringify(resumed.refusal));
  await retireArtifact(page);
}

// Track-mode provenance and more than one ROI reach the same browser artifact.
{
  const page = await openArtifact('track-multi.html');
  check(await page.locator('.mk-roi').count() === 2,
    'track-mode artifact did not render both selected tracks');
  check(await page.locator('.mk-roi').nth(0).getAttribute('aria-current') === 'true',
    'first track ROI was not selected initially');
  check(/^2 lines/u.test(await page.locator('.mk-summary').innerText()),
    'a record with two lines does not lead with them');
  await openPane(page, 'Lines');
  await page.locator('.mk-roi').nth(0).click();
  await page.getByRole('button', { name: 'Accept line' }).click();
  // The fixture's marker is lattice. A lattice speckle moves with growth and
  // shrinkage alike, so the track ROI arrives with no polarity and the page
  // offers no phase label until the reviewer sets one.
  await openDetails(page);
  const unsetDirection = await page.locator('.mk-context .mk-side-section').first().innerText();
  check(/Growth direction\s+unknown/u.test(unsetDirection) &&
    /Direction source\s+unknown/u.test(unsetDirection),
    'a lattice track ROI arrived with a growth direction: ' + JSON.stringify(unsetDirection));
  const phasesBeforeDirection = await page.getByLabel('Segment phase')
    .locator('option').evaluateAll((options) => options.map((option) => option.value));
  check(JSON.stringify(phasesBeforeDirection) === '["unclassified"]',
    'a phase label was offered before the track ROI had a growth direction: ' +
      JSON.stringify(phasesBeforeDirection));
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('1');
  await page.getByLabel('Start distance in pixels').fill('1');
  await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('7');
  await page.getByLabel('End distance in pixels').fill('6');
  await page.getByLabel('Segment phase').selectOption('growth');
  check(!(await page.locator('button[aria-label="Add streak"]').isDisabled()),
    'an intentionally authored first-ROI measurement remained disabled');
  await page.getByRole('button', { name: 'Add streak', exact: true }).click();
  await openPane(page, 'Lines');
  await page.locator('.mk-roi').nth(1).click();
  check(await page.locator('.mk-roi').nth(1).getAttribute('aria-current') === 'true',
    'second track ROI could not be selected');
  await page.getByRole('button', { name: 'Accept line' }).click();
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  check(await page.locator('button[aria-label="Add streak"]').isDisabled(),
    'switching ROIs carried authored endpoints into the new ROI');
  check((await page.locator('.mk-preview').innerText()).includes('Drag on the kymograph to draw a streak'),
    'switching ROIs retained a stale measurement preview');
  await openDetails(page);
  const provenance = await page.locator('.mk-context .mk-side-section').first().innerText();
  check(provenance.includes('track 22') && /Direction source\s+reviewer/u.test(provenance),
    'selected track provenance did not update after the ROI switch');

  // The cross-ROI seam. A measurement's endpoints are in its own ROI's axes, so
  // only the selected ROI's segments can be drawn — but the table listed every
  // segment unconditionally, so a reviewer on track 22 saw rows over an
  // unmarked image and had no way to tell that from marks that had been lost.
  // The rows must stay (hiding them is the same lie inverted) and must say so,
  // and the plot must name whose marks it is showing.
  const seam = await page.evaluate(() => {
    const canvas = document.querySelector('.mk-kymograph');
    const ctx = canvas.getContext('2d');
    const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
    // '#5BD88F' is the opaque colour of a drawn growth mark running A to B
    // (DIRECTION_PALETTES.standard.ab, the tracking viewer's "away"; it was
    // the phase green '#00A878' until the pair was made to differ in
    // lightness for red-green colour-blind readers). The former probe still named
    // the historical '#5cc8ff', so it could not see a current growth mark and
    // its ±40-channel box instead admitted OS-dependent antialiasing fringes.
    // Require exact current pixels; the positive control below proves they are
    // present when the real mark is selected, so this cannot pass by blindness.
    let exactMarkPixels = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i] === 0xe2 && data[i + 1] === 0xe5 && data[i + 2] === 0xea &&
        data[i + 3] === 0xff) exactMarkPixels++;
    }
    return {
      exactMarkPixels,
      rows: document.querySelectorAll('.mk-table tbody tr').length,
      flagged: document.querySelectorAll('.mk-table tbody tr[data-elsewhere="true"]').length,
      note: document.querySelector('.mk-elsewhere-note')?.textContent || '',
      canvasLabel: canvas.getAttribute('aria-label') || '',
      rowLabel: document.querySelector('.mk-table tbody tr')?.getAttribute('aria-label') || '',
    };
  });
  check(seam.exactMarkPixels === 0,
    'a segment from another ROI was drawn onto this ROI\'s axes: ' + JSON.stringify(seam));
  check(seam.rows === 1 && seam.flagged === 1,
    'the off-ROI segment was hidden from the table instead of marked: ' + JSON.stringify(seam));
  check(seam.note.includes('not shown'),
    'the off-ROI row does not say its mark is not drawn');
  check(seam.rowLabel.includes('Line A') && seam.rowLabel.includes('not drawn'),
    'the off-ROI row does not name its ROI in its accessible name: ' + seam.rowLabel);
  check(seam.canvasLabel.includes('Line A') && seam.canvasLabel.includes('not shown'),
    'the plot does not name the ROI whose marks are shown: ' + seam.canvasLabel);
  await openPane(page, 'Streaks');
  await page.locator('.mk-table tbody tr').first().hover();
  // The fill eases in over 120 ms.
  await page.waitForTimeout(200);
  const redirected = await page.evaluate(() => [...document.querySelectorAll('.mk-roi')]
    .map((button, index) => ({
      index,
      targeted: button.getAttribute('data-marks-target') === 'true',
      // Pointed out by its fill, never by an outline.
      filled: getComputedStyle(button).backgroundColor !== getComputedStyle(document.body).backgroundColor,
      shadow: getComputedStyle(button).boxShadow,
    })));
  check(redirected[0].targeted && !redirected[1].targeted && redirected[0].filled &&
    redirected[0].shadow === 'none',
    'hovering a cross-ROI row does not point at the ROI that holds its mark: ' + JSON.stringify(redirected));
  check(await page.locator('.mk-statusline').innerText().then((text) => text.includes('Streak on Line A')),
    'the off-line hover target is hidden behind the Lines tab');
  await openPane(page, 'Lines');
  await page.locator('.mk-roi').nth(0).click();
  const restored = await page.evaluate(() => {
    const canvas = document.querySelector('.mk-kymograph');
    const ctx = canvas.getContext('2d');
    const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
    let exactMarkPixels = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i] === 0xe2 && data[i + 1] === 0xe5 && data[i + 2] === 0xea &&
        data[i + 3] === 0xff) exactMarkPixels++;
    }
    return {
      exactMarkPixels,
      flagged: document.querySelectorAll('.mk-table tbody tr[data-elsewhere="true"]').length,
      canvasLabel: canvas.getAttribute('aria-label') || '',
    };
  });
  check(restored.exactMarkPixels > 0 && restored.flagged === 0 &&
    restored.canvasLabel.includes('Showing all 1 streak'),
    'rows stayed marked not-shown after selecting the ROI that holds them: ' +
      JSON.stringify(restored));
  await openPane(page, 'Lines');
  await page.locator('.mk-roi').nth(1).click();

  await page.addScriptTag({ content: CURRENT_APP_SOURCE });
  const selectionExtra = await page.evaluate(async () => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    raw.params.roi_selection.unexpected = 'blocked';
    const target = document.createElement('div');
    document.body.appendChild(target);
    await window.MTrackKymograph.mount(target, raw);
    return target.textContent || '';
  });
  check(selectionExtra.includes('params.roi_selection must contain exactly'),
    'an unexpected track-selection field was accepted');
  await canvasesPainted(page, 'track-multi');
  await retireArtifact(page);
}

// Narrow Claude Science panel: metadata and QC remain rendered, with no page
// horizontal overflow. Also exercise the dark palette, which only the page's
// own toggle (or data-theme) turns on: a dark operating system does not.
{
  const page = await openArtifact('narrow.html', 390, 'dark');
  const themeBefore = await page.evaluate(() => ({
    attribute: document.documentElement.getAttribute('data-theme'),
    background: getComputedStyle(document.documentElement).getPropertyValue('--mk-bg').trim(),
  }));
  check(themeBefore.attribute === 'light' && themeBefore.background === '#ffffff',
    'the page followed the operating system into dark instead of opening light: ' +
      JSON.stringify(themeBefore));
  // The accessible name is the visible label, so a voice command that says
  // what is on the button reaches it. Theme lives in Layers.
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
  const themeAfter = await page.evaluate(() => ({
    attribute: document.documentElement.getAttribute('data-theme'),
    text: document.querySelector('.mk-theme-toggle')?.textContent || '',
    ariaLabel: document.querySelector('.mk-theme-toggle')?.getAttribute('aria-label'),
  }));
  check(themeAfter.attribute === 'dark' && themeAfter.text === 'Light theme' &&
      themeAfter.ariaLabel === null,
    'the theme toggle did not switch the page to dark: ' + JSON.stringify(themeAfter));
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  await openDetails(page);
  const narrow = await page.evaluate(() => {
    const provenance = document.querySelector('.mk-context .mk-side-section');
    const top = (selector) => {
      const node = document.querySelector(selector);
      return node ? node.getBoundingClientRect().top + window.scrollY : Number.NaN;
    };
    return {
      order: {
        roi: top('.mk-roi'),
        projection: top('.mk-projection'),
        kymograph: top('.mk-kymograph'),
        context: top('.mk-context'),
        vertices: top('.mk-details'),
      },
      projectionHeight: document.querySelector('.mk-projection')?.getBoundingClientRect().height || 0,
      kymographHeight: document.querySelector('.mk-kymograph')?.getBoundingClientRect().height || 0,
      overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      provenanceVisible: !!provenance && getComputedStyle(provenance).display !== 'none' &&
        provenance.getBoundingClientRect().height > 0,
      hasQc: document.body.innerText.includes('File notes'),
      background: getComputedStyle(document.documentElement).getPropertyValue('--mk-bg').trim(),
      csp: document.querySelector('meta[http-equiv="Content-Security-Policy"]')?.content || '',
      externalTags: document.querySelectorAll(
        'script[src],link[href],img[src^="http:"],img[src^="https:"]',
      ).length,
    };
  });
  check(!narrow.overflow, '390px artifact scrolls horizontally');
  check(narrow.order.kymograph < narrow.order.context &&
    await page.locator('#mk-tab-lines').isVisible(),
    '390px panel does not keep the picture above the Info drawer and the Lines route in view');
  check(narrow.kymographHeight > narrow.projectionHeight,
    'the projection outsizes the kymograph at 390px');
  check(narrow.provenanceVisible, 'sampling metadata is hidden at 390px');
  check(narrow.hasQc, 'QC messages are hidden at 390px');
  check(narrow.background === '#17191d', 'dark theme did not apply');
  await borderContrast(page, 'dark');
  // After borderContrast, not before: a role query reads the style of every
  // button, including those inside closed <details>. Read there mid-theme-change,
  // it starts colour transitions Chromium never advances, and the wait for
  // running animations above never returns.
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  check(await page.getByRole('button', { name: 'Light theme', exact: true }).count() === 1,
    'the theme toggle is not named by its visible label in the dark theme');
  // Printing from the dark theme uses the light palette. Paper is white, and
  // the dark ink #eef0f3 printed as faint grey (title 2.71:1).
  await page.emulateMedia({ media: 'print' });
  const printed = await page.evaluate(() => {
    const root = getComputedStyle(document.documentElement);
    return {
      theme: document.documentElement.getAttribute('data-theme'),
      bg: root.getPropertyValue('--mt-bg').trim(),
      ink: root.getPropertyValue('--mt-ink').trim(),
      scheme: root.colorScheme,
      title: getComputedStyle(document.querySelector('.mk-app h1') || document.body).color,
    };
  });
  await page.emulateMedia({ media: 'screen' });
  check(printed.theme === 'dark' && printed.bg === '#ffffff' && printed.ink === '#14171c' &&
    printed.scheme === 'light' && printed.title === 'rgb(20, 23, 28)',
  'printing from the dark theme did not use the light palette: ' + JSON.stringify(printed));
  for (const directive of [
    "default-src 'none'", "connect-src 'none'", "font-src 'none'",
    "object-src 'none'", "frame-src 'none'", "base-uri 'none'", "form-action 'none'",
  ]) {
    check(narrow.csp.includes(directive), 'CSP is missing ' + directive);
  }
  check(narrow.externalTags === 0, 'artifact contains external resource tags');
  // Step notes wrap instead of ellipsising, ROI cards name every warning, and
  // the column toolbar does not turn a slider's flex-basis into its height.
  await openLayers(page);
  const narrowText = await page.evaluate(() => ({
    roiWarn: document.querySelector('.mk-roi-warn')?.textContent || '',
    sliderHeights: [...document.querySelectorAll('.mk-toolbar .mk-slider')]
      .map((node) => Math.round(node.getBoundingClientRect().height)),
  }));
  check(!/\+\d+ more/u.test(narrowText.roiWarn),
    'an ROI card hides a warning behind a count: ' + narrowText.roiWarn);
  check(narrowText.sliderHeights.length === 2 &&
    narrowText.sliderHeights.every((height) => height < 80),
  'contrast sliders stand far taller than their controls at 390px: ' +
    JSON.stringify(narrowText.sliderHeights));
  await retireArtifact(page);
}

// A large valid record opens. The former base64 check repeated a regex group
// across the whole payload and overflowed V8's stack above about 1M float
// cells; this ROI has 2.0M, inside the contract's 8M-per-ROI limit.
// openArtifact throws on the fatal page and waits for verified integrity.
{
  const page = await openArtifact('large.html', 650, 'dark');
  const large = await page.evaluate(() => {
    const raw = JSON.parse(document.getElementById('mtrack-kymograph-document').textContent);
    return {
      cells: raw.rois[0].sampling.shape[0] * raw.rois[0].sampling.shape[1],
      integrity: document.querySelector('.mk-integrity')?.dataset.state,
    };
  });
  check(large.cells >= 2_000_000 && large.integrity === 'verified',
    'a 2M-cell record did not open and verify: ' + JSON.stringify(large));
  await canvasesPainted(page, 'large record');
  await retireArtifact(page);
}

// The main drawing task needs no scrolling or drawer.
{
  const page = await openArtifact('initial.html');
  await page.setViewportSize({ width: 1280, height: 720 });
  const accept = page.getByRole('button', { name: 'Accept proposed line' });
  const firstScreen = await accept.boundingBox();
  check(firstScreen && firstScreen.y >= 0 && firstScreen.y + firstScreen.height <= 720,
    'Accept line is not on the first screen at 1280 x 720: ' + JSON.stringify(firstScreen));
  check(await page.locator('.mk-line-chip').innerText().then((text) => text.startsWith('Line A')),
    'the on-screen Accept button does not identify the line it decides');
  await accept.click();
  await page.getByRole('button', { name: 'Streak', exact: true }).click();
  check(!(await page.locator('.mk-draft-bar').isVisible()),
    'the draft card covers the canvas before anything is drawn');
  const canvasBox = await page.locator('.mk-kymograph').boundingBox();
  await page.mouse.move(canvasBox.x + canvasBox.width * 0.3, canvasBox.y + canvasBox.height * 0.15);
  await page.mouse.down();
  await page.mouse.move(canvasBox.x + canvasBox.width * 0.5, canvasBox.y + canvasBox.height * 0.5,
    { steps: 6 });
  await page.mouse.up();
  await page.locator('.mk-draft-bar').waitFor();
  const inView = () => page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector)?.getBoundingClientRect();
    const add = rect('button[aria-label="Add streak"]');
    const stats = rect('.mk-preview-stats');
    const phase = rect('select[aria-label="Segment phase"]');
    const canvas = rect('.mk-kymograph');
    const bar = rect('.mk-draft-bar');
    const fits = (box) => !!box && box.top >= 0 && box.bottom <= innerHeight && box.height > 0;
    return {
      add: fits(add), stats: fits(stats), phase: fits(phase),
      canvasTop: Math.round(canvas.top), canvasBottom: Math.round(canvas.bottom),
      barTop: Math.round(bar.top), barBottom: Math.round(bar.bottom), height: innerHeight,
      preview: document.querySelector('.mk-preview-stats')?.textContent || '',
    };
  });
  const drawn = await inView();
  check(drawn.add && drawn.stats && drawn.phase && /ROI rate/u.test(drawn.preview),
    'after a drag at 1280 x 720 the preview, phase or Add is off screen: ' + JSON.stringify(drawn));
  // The card belongs to the canvas and keeps Add fully on screen.
  check(drawn.add && drawn.barTop >= drawn.canvasTop && drawn.barBottom <= drawn.canvasBottom &&
    await page.evaluate(() => window.scrollY === 0),
    'the card or Add is outside the stage or the page scrolled: ' + JSON.stringify(drawn));
  await openLayers(page);
  // Display settings carry three significant figures, not 22.221.
  const contrastValues = await page.locator('.mk-slider-head .mk-small').allTextContents();
  check(contrastValues.length === 2 && contrastValues.every((text) => {
    const digits = text.replace(/^[-0.]+|[^0-9]/gu, '');
    return text.includes('.') ? digits.length <= 3 : true;
  }), 'black and white points carry more than three significant figures: ' +
    JSON.stringify(contrastValues));
  // Labels, units, badges and code a reader must read are 14 px; 13 px is the
  // floor for column heads and the footer only.
  const small = await page.evaluate(() => {
    const out = [];
    for (const selector of [
      '.mk-control > span:first-child', '.mk-slider-head .mk-small', '.mk-state',
      '.mk-roi-meta', '.mk-panel-meta',
      '.mk-legend', '.mk-apply-note code', '.mk-flag-level',
    ]) {
      const nodes = [...document.querySelectorAll(selector)];
      if (!nodes.length) out.push(selector + ': none rendered');
      for (const node of nodes) {
        const size = parseFloat(getComputedStyle(node).fontSize);
        if (size < 14) out.push(selector + ' ' + size + 'px "' + node.textContent.slice(0, 30) + '"');
      }
    }
    return out;
  });
  check(small.length === 0, 'text a reader must read is under 14 px: ' + small.join(' | '));
  await retireArtifact(page);
}

// Phase is not severity, and absence must not be loud. Two separate claims:
// the tags must read from their own phase tokens (--mk-tag-*, the --mk-phase-*
// hues shifted in lightness to hold 4.5:1 on every row fill) rather than
// borrowing the severity tokens, and on the canvas a pause or an
// unclassified mark must be drawn more quietly than a measured phase.
{
  const page = await openArtifact('initial.html');
  await openEnds(page);
  await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
  await page.getByRole('button', { name: 'Accept line' }).click();
  const addSegment = async ([sf, sd, ef, ed], phase, note) => {
    await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill(String(sf));
    await page.getByLabel('Start distance in pixels').fill(String(sd));
    await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill(String(ef));
    await page.getByLabel('End distance in pixels').fill(String(ed));
    await page.getByLabel('Segment phase').selectOption(phase);
    if (note !== undefined) await page.getByLabel('Note', { exact: true }).fill(note);
    await page.getByRole('button', { name: 'Add streak', exact: true }).click();
  };
  // Measuring stroke weight from pixels does not work, and the three failed
  // attempts are recorded so nobody repeats them: counting pixels near a mark's
  // colour compares anti-aliasing per hue (a saturated green leaves its
  // tolerance window in one pixel, a near-neutral blue-grey lingers, and the
  // quieter mark scored *higher*); diffing against the bare canvas is
  // hue-independent but confounded by the image underneath; and counting
  // non-grey pixels is saturation-weighted for the same reason as the first.
  // All three gave pause/growth ratios that barely moved when the weight rule
  // was switched off, so none of them was measuring weight.
  //
  // Instrument the drawing instead. Recording strokeStyle and lineWidth off the
  // real 2D context during a real redraw is unambiguous and hue-independent.
  await page.evaluate(() => {
    window.__strokes = [];
    const proto = CanvasRenderingContext2D.prototype;
    const original = proto.stroke;
    proto.stroke = function patched(...args) {
      window.__strokes.push({
        style: String(this.strokeStyle),
        width: this.lineWidth,
        lineCap: this.lineCap,
      });
      return original.apply(this, args);
    };
  });
  await addSegment([0, 2, 4, 16], 'growth');
  await addSegment([8, 2, 12, 16], 'pause', 'absolute rate below 0.1 \u00b5m/min');
  // Unclassified is drawn quietly by the same rule and was NOT covered here for
  // a whole release: the comment above named it, the fixture never created one,
  // and `widest()` never looked for it. Deleting 'unclassified' from
  // QUIET_CLASSIFICATIONS passed this file clean, because removing 'pause' at
  // the same time was what actually tripped it.
  await addSegment([4, 2, 8, 16], 'unclassified');
  // Draw a negative growth-axis slope so the test measures the shrink stroke itself.
  await addSegment([12, 16, 16, 2], 'shrink');
  // The canvas draws with CLASSIFICATION_COLORS, not with the CSS tokens: the
  // imagery is the #090a0c matte whatever the page theme, so the marks always take the
  // dark values. These must equal CLASSIFICATION_COLORS, and the "no plot
  // stroke recorded" check below fails loudly if any of them ever drift.
  await picturePixels(page, '__phasePicture');
  const strokeWeights = await page.evaluate(() => {
    // drawMark explicitly uses a round cap. The legend swatch that made the
    // previous gate 25% too loose keeps the canvas default butt cap, so this
    // selects the plot mark rather than taking the maximum across both.
    const widestPlotStroke = (colour) => window.__strokes
      .filter((s) => s.style.toLowerCase() === colour && s.lineCap === 'round')
      .reduce((m, s) => Math.max(m, s.width), 0);
    return {
      // A drawn growth streak strokes in its direction's colour (A to B here).
      growth: widestPlotStroke('#5bd88f'),
      pause: widestPlotStroke('#679fc9'),
      shrink: widestPlotStroke('#e55a32'),
      unclassified: widestPlotStroke('#5e72af'),
      total: window.__strokes.length,
    };
  });

  const phase = await page.evaluate(() => {
    const root = getComputedStyle(document.documentElement);
    const token = (name) => root.getPropertyValue(name).trim();
    const hex = (colour) => '#' + colour.match(/\d+/g).slice(0, 3)
      .map((v) => Number(v).toString(16).padStart(2, '0')).join('');
    const srgb = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    const lum = (colour) => {
      const [r, g, b] = colour.match(/[\d.]+/g).slice(0, 3).map((n) => Number(n) / 255);
      return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b);
    };
    const ratio = (a, b) => {
      const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
      return (x + 0.05) / (y + 0.05);
    };
    const tags = {};
    // Probed inside a real table cell, the only place a tag renders, on the
    // resting row. The hovered and marked row fills are gated by
    // viewer/palette-check.mjs, which reads the same --mk-tag-* rules.
    const host = document.querySelector('.mk-table td') || document.querySelector('.mk-card');
    for (const cls of ['growth', 'pause', 'shrink']) {
      const node = document.createElement('span');
      node.className = 'mk-tag';
      node.setAttribute('data-class', cls);
      node.textContent = cls;
      host.appendChild(node);
      const s = getComputedStyle(node);
      let bg = s.backgroundColor;
      for (let n = node; n && /rgba\(0, 0, 0, 0\)|transparent/.test(bg); n = n.parentElement) {
        bg = getComputedStyle(n).backgroundColor;
      }
      tags[cls] = { fg: hex(s.color), border: hex(s.borderTopColor), contrast: ratio(s.color, bg) };
      node.remove();
    }
    return {
      tags,
      severity: { warn: token('--mk-warn'), bad: token('--mk-bad'), accent: token('--mk-accent') },
      canvasContrast: {
        growth: ratio('rgb(0, 168, 120)', 'rgb(9, 10, 12)'),
        pause: ratio('rgb(103, 159, 201)', 'rgb(9, 10, 12)'),
        shrink: ratio('rgb(229, 90, 50)', 'rgb(9, 10, 12)'),
      },
      phaseTokens: {
        growth: token('--mk-tag-growth'),
        pause: token('--mk-tag-pause'),
        shrink: token('--mk-tag-shrink'),
      },
    };
  });
  check(
    phase.tags.growth.fg === phase.phaseTokens.growth &&
      phase.tags.pause.fg === phase.phaseTokens.pause &&
      phase.tags.shrink.fg === phase.phaseTokens.shrink,
    'phase tags do not read from --mk-tag-*: ' + JSON.stringify(phase.tags),
  );
  check(
    phase.tags.pause.fg !== phase.severity.warn && phase.tags.shrink.fg !== phase.severity.bad,
    'phase is riding on the severity tokens again: ' + JSON.stringify(phase.severity),
  );
  for (const cls of ['growth', 'pause', 'shrink']) {
    check(phase.tags[cls].contrast >= 4.5,
      'the ' + cls + ' tag text is ' + phase.tags[cls].contrast.toFixed(2) +
        ':1 against its own background (needs 4.5:1)');
  }
  check(strokeWeights.growth > 0 && strokeWeights.pause > 0 && strokeWeights.shrink > 0 &&
      strokeWeights.unclassified > 0,
    'no plot stroke was recorded for one of the four marks, so a hex here has drifted from '
      + 'CLASSIFICATION_COLORS and this check is silently measuring nothing: '
      + JSON.stringify(strokeWeights));
  check(strokeWeights.pause < strokeWeights.growth,
    'a pause is stroked as heavily as a measured phase: pause ' + strokeWeights.pause +
      'px vs growth ' + strokeWeights.growth + 'px');
  check(strokeWeights.unclassified < strokeWeights.growth,
    'an unclassified mark is stroked as heavily as a measured phase: unclassified ' +
      strokeWeights.unclassified + 'px vs growth ' + strokeWeights.growth + 'px');
  const loudness = {
    growth: phase.canvasContrast.growth * strokeWeights.growth,
    pause: phase.canvasContrast.pause * strokeWeights.pause,
    shrink: phase.canvasContrast.shrink * strokeWeights.shrink,
  };
  check(loudness.pause < Math.min(loudness.growth, loudness.shrink),
    'pause no longer stays quieter than both measured phases after colour and '
      + 'stroke are combined: ' + JSON.stringify(loudness));
  await retireArtifact(page);
}

// The raster is achromatic because `makeIntensityCanvas` writes one intensity into all
// three channels. Blur the real plot by 9 px to measure the chroma of the rendered marks.
// Stroke weight, the dark under-stroke and endpoint discs all affect what survives the
// blur.
//
// Measure the middle 40% of the changed-pixel extent. The endpoint chip and the legend
// swatch can survive blur on their own. `overlayRect` can place a panel in any corner, so
// the central band excludes all four corners.
{
  const measureSquint = async (phase, note) => {
    const page = await openArtifact('initial.html');
    await openEnds(page);
    await page.getByLabel('Growth direction for selected ROI').selectOption('start_to_end');
    await page.getByRole('button', { name: 'Accept line' }).click();
    await picturePixels(page, '__bare');
    await page.getByLabel('Start frame (of the frames shown)', { exact: true }).fill('0');
    await page.getByLabel('Start distance in pixels').fill('2');
    await page.getByLabel('End frame (of the frames shown)', { exact: true }).fill('12');
    await page.getByLabel('End distance in pixels').fill('26');
    await page.getByLabel('Segment phase').selectOption(phase);
    if (note !== undefined) await page.getByLabel('Note', { exact: true }).fill(note);
    await page.getByRole('button', { name: 'Add streak', exact: true }).click();
    // Move the pointer off the plot: a hovered mark is drawn at its highlighted
    // weight, and the rule is about the resting one.
    await page.mouse.move(2, 2);
    await picturePixels(page, '__drawnPicture');
    const measured = await page.evaluate((sigma) => {
      const after = window.__drawnPicture;
      const { width: w, height: h } = after;
      const bare = window.__bare;
      // Where did the mark change anything? Includes the chip and the legend;
      // the midsection band below is what removes them.
      let yMin = h;
      let yMax = -1;
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = (y * w + x) * 4;
          if (Math.abs(after.data[i] - bare.data[i]) > 8 ||
              Math.abs(after.data[i + 1] - bare.data[i + 1]) > 8 ||
              Math.abs(after.data[i + 2] - bare.data[i + 2]) > 8) {
            if (y < yMin) yMin = y;
            if (y > yMax) yMax = y;
            break;
          }
        }
      }
      if (yMax < 0) return { drew: false };
      const span = yMax - yMin;
      const bandTop = Math.round(yMin + span * 0.3);
      const bandBottom = Math.round(yMax - span * 0.3);
      let xMin = w;
      let xMax = -1;
      for (let y = bandTop; y <= bandBottom; y++) {
        for (let x = 0; x < w; x++) {
          const i = (y * w + x) * 4;
          if (Math.abs(after.data[i] - bare.data[i]) > 8 ||
              Math.abs(after.data[i + 1] - bare.data[i + 1]) > 8 ||
              Math.abs(after.data[i + 2] - bare.data[i + 2]) > 8) {
            if (x < xMin) xMin = x;
            if (x > xMax) xMax = x;
          }
        }
      }
      if (xMax < 0) return { drew: false };
      // Blur is fed from 3 sigma outside the band, so the crop edge never
      // manufactures or swallows signal.
      const pad = sigma * 3;
      const x0 = Math.max(0, xMin - pad);
      const x1 = Math.min(w - 1, xMax + pad);
      const y0 = Math.max(0, bandTop - pad);
      const y1 = Math.min(h - 1, bandBottom + pad);
      const cw = x1 - x0 + 1;
      const ch = y1 - y0 + 1;
      const kernel = [];
      const radius = Math.ceil(sigma * 3);
      let sum = 0;
      for (let t = -radius; t <= radius; t++) {
        const v = Math.exp(-(t * t) / (2 * sigma * sigma));
        kernel.push(v);
        sum += v;
      }
      for (let i = 0; i < kernel.length; i++) kernel[i] /= sum;
      // Blur in LINEAR light. Averaging gamma-encoded bytes overstates how much
      // a dark surround swallows a mark, which would flatter every colour here.
      const linear = (v) => {
        const s = v / 255;
        return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      const encode = (v) => {
        const c = Math.min(1, Math.max(0, v));
        return 255 * (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055);
      };
      const residual = (source) => {
        const planes = [0, 1, 2].map(() => new Float64Array(cw * ch));
        for (let y = 0; y < ch; y++) {
          for (let x = 0; x < cw; x++) {
            const i = ((y + y0) * w + (x + x0)) * 4;
            for (let c = 0; c < 3; c++) planes[c][y * cw + x] = linear(source.data[i + c]);
          }
        }
        const pass = (plane, horizontal) => {
          const out = new Float64Array(cw * ch);
          for (let y = 0; y < ch; y++) {
            for (let x = 0; x < cw; x++) {
              let acc = 0;
              for (let t = -radius; t <= radius; t++) {
                const sx = horizontal ? Math.min(cw - 1, Math.max(0, x + t)) : x;
                const sy = horizontal ? y : Math.min(ch - 1, Math.max(0, y + t));
                acc += kernel[t + radius] * plane[sy * cw + sx];
              }
              out[y * cw + x] = acc;
            }
          }
          return out;
        };
        const blurred = planes.map((p) => pass(pass(p, true), false));
        // Only the band itself is scored; the 3-sigma skirt exists to feed the
        // blur, not to be measured.
        let peak = 0;
        for (let y = bandTop - y0; y <= bandBottom - y0; y++) {
          for (let x = pad; x < cw - pad; x++) {
            const at = y * cw + x;
            const bytes = [0, 1, 2].map((c) => encode(blurred[c][at]));
            const spread = Math.max(...bytes) - Math.min(...bytes);
            if (spread > peak) peak = spread;
          }
        }
        return peak;
      };
      return { drew: true, mark: residual(after), bare: residual(bare), band: [bandTop, bandBottom] };
    }, 9);
    await retireArtifact(page);
    return measured;
  };

  const unclassified = await measureSquint('unclassified');
  const pause = await measureSquint('pause', 'absolute rate below 0.1 µm/min');
  const growth = await measureSquint('growth');
  check(unclassified.drew && pause.drew && growth.drew,
    'no mark reached the canvas, so this check measured nothing: '
      + JSON.stringify({ unclassified, pause, growth }));
  if (unclassified.drew && pause.drew && growth.drew) {
    // Compare the blurred mark with the bare plot and with growth on the
    // same plot. A four-unit margin covers channel rounding even when the
    // bare residue is zero. The 25% growth threshold scales with the image.
    // The combined floor is 12.3 on this fixture (growth 49.3) and about 5 on
    // the real EB3 image (bare 1, growth 15).
    const BARE_RATIO = 3;
    const MARGIN = 4;
    const PHASE_SHARE = 0.25;
    for (const [classification, subject] of [
      ['unclassified', unclassified],
      ['pause', pause],
    ]) {
      const floor = Math.max(
        subject.bare * BARE_RATIO,
        subject.bare + MARGIN,
        growth.mark * PHASE_SHARE,
      );
      check(subject.mark >= floor,
        'the ' + classification + ' mark leaves a chromatic residual of '
          + subject.mark.toFixed(1) + ' after a 9px blur against the bare plot\'s own '
          + subject.bare.toFixed(1) + ', short of the required ' + floor.toFixed(1)
          + ' (the largest of ' + BARE_RATIO + 'x the bare plot, ' + MARGIN
          + ' units above it, and ' + (PHASE_SHARE * 100) + '% of growth\'s '
          + growth.mark.toFixed(1) + '). At a glance it is not a mark, it is the image: '
          + 'the kymograph ground is written rgb(b,b,b), so luminance alone cannot '
          + 'separate a mark from it and CLASSIFICATION_COLORS.' + classification
          + ' needs chroma, not brightness. Contrast ratios will not show you this.');
    }
    // And the other end: findable is not the same as loud. An unclassified mark
    // is the absence of a judgement and must stay quieter than the phase
    // somebody measured, on this axis as well as on the luminance one.
    //
    // Be clear about what this bound can and cannot catch, because a guard
    // nobody has watched fail is decoration. NO colour alone trips it. At
    // 1.25px a mark would have to out-score growth's 2.0px, which needs roughly
    // 2/1.25 of growth's chromatic amplitude — past C* 80 at L* 49, outside
    // sRGB in the band the rule above allows. Handing `unclassified` growth's
    // own `#00A878` scores 40.0 against growth's 49.3 and passes here (it fails
    // the stroke-weight check instead). What DOES trip it is the pairing: a
    // saturated hue plus removal from QUIET_CLASSIFICATIONS scores 68.1, and
    // this fired. So it is a tripwire on the weight rule and the colour
    // together, not on the colour — which is exactly the case the ceiling in
    // palette-check.mjs cannot see, because that one reads a hex.
    check(unclassified.mark < growth.mark,
      'the unclassified mark is as chromatically salient as growth after a 9px blur: '
        + unclassified.mark.toFixed(1) + ' against ' + growth.mark.toFixed(1)
        + '. The absence of a judgement must not outshine a measurement on the axis that '
        + 'actually decides whether a mark is found.');
    check(pause.mark < growth.mark,
      'the pause mark is as chromatically salient as growth after a 9px blur: '
        + pause.mark.toFixed(1) + ' against ' + growth.mark.toFixed(1)
        + '. A pause must remain findable without outshining measured growth.');
    process.stdout.write('kymograph viewer smoke: 9px-blur chromatic residual — bare '
      + unclassified.bare.toFixed(1) + ', unclassified ' + unclassified.mark.toFixed(1)
      + ', pause ' + pause.mark.toFixed(1) + ', growth ' + growth.mark.toFixed(1) + '\n');
  }
}

// A sandboxed frame has no download permission. Save must expose copy-out and
// must not claim success through a discarded anchor click.
{
  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({ acceptDownloads: true, offline: true });
    const page = await context.newPage();
    const artifactUrl = 'https://mtrack.invalid/kymograph-smoke.html';
    await page.route(artifactUrl, (route) => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: readFileSync(resolve(fixtures, 'initial.html'), 'utf8'),
    }));
    await page.setContent(
      '<iframe sandbox="allow-scripts" src="' + artifactUrl +
        '" style="width:900px;height:850px;border:0"></iframe>',
      { waitUntil: 'load' },
    );
    const frame = page.frames().find((value) => value !== page.mainFrame());
    await frame.waitForSelector('.mk-integrity[data-state="verified"]', { state: 'attached' });
    await exportChoice(frame, 'Marks file');
    check(await frame.locator('.mk-handoff textarea').isVisible(),
      'sandboxed save did not expose copy-out');
  } finally {
    await browser.close();
  }
}
} finally {
  for (const browser of artifactBrowsers.values()) await browser.close();
}
// The results-page checks (streak drawing, review round trip, empty state,
// panel size, word budget) run in their own script, on these same fixtures.
{
  const flow = spawnSync(
    process.execPath,
    [resolve(HERE, 'results-check.mjs'), '--fixtures', fixtures],
    { cwd: REPO, encoding: 'utf8', env: process.env },
  );
  process.stdout.write(flow.stdout || '');
  check(flow.status === 0,
    'results-check.mjs failed: ' + ((flow.stderr || '') + (flow.stdout || '')).trim().slice(0, 1500));
}
// A check skipped by a changed branch would otherwise pass unnoticed: the
// suite printed its total and exited 0 at any count.
const MIN_ASSERTIONS = 321;
if (assertions < MIN_ASSERTIONS) {
  failures.push('ran ' + assertions + ' assertions, fewer than the ' + MIN_ASSERTIONS +
    ' this suite has; a check was skipped');
}
if (failures.length) {
  process.stderr.write(
    'kymograph viewer smoke: FAIL (' + failures.length + ' of ' + assertions + ' assertions)\n' +
    failures.map((value) => '  - ' + value).join('\n') + '\n',
  );
  process.exit(1);
}
process.stdout.write(
  'kymograph viewer smoke: PASS (' + assertions +
  ' assertions; initial, partial, comet, single-frame, track-multi, measured, tamper, narrow, large, sandbox)\n',
);

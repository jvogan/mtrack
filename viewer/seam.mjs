#!/usr/bin/env node
// Exercises the `window.mtrackViewer` host seam the way the Claude Science MCP
// App bridge does: mount an empty page, push bundles into update() repeatedly,
// alternate two byte-distinct bundles, then destroy.
//
// The point is the things a screenshot cannot show. Every mount registers a
// document-level keydown handler, two ResizeObservers and a movie's worth of
// decoded ImageBitmaps; a bridge that calls update() once per tool result would
// accumulate all three for the life of the session. This asserts it does not.
//
// Playwright is resolved beside the caller first, then from MTRACK_PLAYWRIGHT,
// then from the connector's declared development dependency. A missing browser
// exits 3 unless --allow-skip explicitly accepts the coverage gap.
//
// Usage: node viewer/seam.mjs [--allow-skip] <bundleA.json> <bundleB.json>

import { readFileSync } from 'node:fs';
import { dirname, resolve, basename } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { fmt, fmtSig } from './src/util.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

// The flag has to come out before the rest is resolved as paths, or
// "--allow-skip" becomes a filename.
let allowSkip = false;
const args = [];
for (const a of process.argv.slice(2)) {
  if (a === '--allow-skip') { allowSkip = true; continue; }
  args.push(resolve(a));
}
if (args.length !== 2) {
  process.stderr.write('usage: node viewer/seam.mjs [--allow-skip] <bundleA.json> <bundleB.json>\n');
  process.exit(2);
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'viewer seam',
    reason: playwright.reason,
    allowSkip,
    gap: 'the host mount/update/destroy seam was not exercised, so handler, '
      + 'observer and ImageBitmap accumulation went unchecked. This is a '
      + 'coverage gap, not a pass.',
  });
}
process.stdout.write(`viewer seam: browser from ${playwright.from}\n`);

const js = readFileSync(resolve(REPO, 'viewer/dist/mtrack-viewer.js'), 'utf8');
const css = readFileSync(resolve(REPO, 'viewer/dist/mtrack-viewer.css'), 'utf8');
const bundleTexts = args.map((p) => readFileSync(p, 'utf8'));
const bundles = bundleTexts.map((value) => JSON.parse(value));
if (new Set(bundleTexts).size !== bundleTexts.length) {
  throw new Error('viewer seam requires two byte-distinct bundles; the same fixture was supplied twice.');
}
const declaredResultIds = bundles.map((bundle) => bundle?.result?.result_id ?? null);
if (new Set(declaredResultIds).size !== declaredResultIds.length || declaredResultIds.includes(null)) {
  throw new Error(
    'viewer seam requires two bundles with distinct declared result_id values; received '
      + JSON.stringify(declaredResultIds),
  );
}

const { chromium } = playwright.module;
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1200, height: 800 } });

const pageErrors = [];
const consoleErrors = [];
const external = [];
page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
page.on('request', (r) => { if (!/^(about|data|blob):/.test(r.url())) external.push(r.url()); });

// The MCP App page: our CSS and JS, a root div, and no inlined bundle at all.
await page.setContent(
  '<!DOCTYPE html><html data-theme="dark"><head><meta charset="utf-8">' +
  '<style>' + css + '</style></head><body><div id="mtrack-root"></div>' +
  '<script>' + js + '<\/script></body></html>',
  { waitUntil: 'load' }
);

// Count listeners by proxying addEventListener before anything mounts.
await page.evaluate(() => {
  window.__keydownCount = 0;
  window.__resizeObserverCount = 0;
  window.__openBitmapCount = 0;
  const add = document.addEventListener.bind(document);
  const remove = document.removeEventListener.bind(document);
  document.addEventListener = function (type, fn, opts) {
    if (type === 'keydown') window.__keydownCount++;
    return add(type, fn, opts);
  };
  document.removeEventListener = function (type, fn, opts) {
    if (type === 'keydown') window.__keydownCount--;
    return remove(type, fn, opts);
  };

  const NativeResizeObserver = window.ResizeObserver;
  window.ResizeObserver = class CountingResizeObserver {
    constructor(callback) {
      this.inner = new NativeResizeObserver(callback);
      this.live = true;
      window.__resizeObserverCount++;
    }
    observe(...args) { return this.inner.observe(...args); }
    unobserve(...args) { return this.inner.unobserve(...args); }
    disconnect() {
      if (this.live) {
        this.live = false;
        window.__resizeObserverCount--;
      }
      return this.inner.disconnect();
    }
  };

  const nativeCreateImageBitmap = window.createImageBitmap.bind(window);
  const nativeBitmapClose = window.ImageBitmap?.prototype?.close;
  const closed = new WeakSet();
  window.createImageBitmap = async (...args) => {
    const bitmap = await nativeCreateImageBitmap(...args);
    window.__openBitmapCount++;
    return bitmap;
  };
  if (nativeBitmapClose) {
    window.ImageBitmap.prototype.close = function () {
      if (!closed.has(this)) {
        closed.add(this);
        window.__openBitmapCount--;
      }
      return nativeBitmapClose.call(this);
    };
  }
});

const problems = [];
const record = (label, value) => process.stdout.write('  ' + label.padEnd(34) + value + '\n');

const global = await page.evaluate(() => ({
  present: !!window.mtrackViewer,
  mount: typeof (window.mtrackViewer || {}).mount,
  update: typeof (window.mtrackViewer || {}).update,
  setStatus: typeof (window.mtrackViewer || {}).setStatus,
  destroy: typeof (window.mtrackViewer || {}).destroy,
  hasUnsavedCuration: typeof (window.mtrackViewer || {}).hasUnsavedCuration,
  serializeCuration: typeof (window.mtrackViewer || {}).serializeCuration,
  curationState: typeof (window.mtrackViewer || {}).curationState,
  autoBooted: !!document.querySelector('.fatal'),
}));
record('window.mtrackViewer', JSON.stringify(global));
if (!global.present) problems.push('window.mtrackViewer is not defined');
for (const fn of [
  'mount', 'update', 'setStatus', 'destroy',
  'hasUnsavedCuration', 'serializeCuration', 'curationState',
]) {
  if (global[fn] !== 'function') problems.push('window.mtrackViewer.' + fn + ' is not a function');
}
if (global.autoBooted) {
  problems.push('self-boot rendered a fatal panel on a page with no #mtrack-bundle');
}

// 1. mount(root, null) — the resting state, before any data exists.
const idle = await page.evaluate(() => {
  window.mtrackViewer.mount(document.getElementById('mtrack-root'), null);
  return {
    idle: !!document.querySelector('.idle'),
    fatal: !!document.querySelector('.fatal'),
    text: (document.body.textContent || '').slice(0, 60),
  };
});
record('mount(root, null)', JSON.stringify(idle));
if (!idle.idle) problems.push('mount(root, null) did not render the idle state');
if (idle.fatal) problems.push('mount(root, null) rendered a fatal panel');

// 2. update() repeatedly, alternating bundles, and watch for accumulation.
for (let i = 0; i < 4; i++) {
  const bundle = bundles[i % bundles.length];
  const state = await page.evaluate(async (b) => {
    window.mtrackViewer.update(b);
    await new Promise((r) => setTimeout(r, 700));
    return {
      canvases: document.querySelectorAll('canvas').length,
      apps: document.querySelectorAll('#mtrack-app').length,
      rows: document.querySelectorAll('.tr').length,
      keydown: window.__keydownCount,
      observers: window.__resizeObserverCount,
      fatal: !!document.querySelector('.fatal'),
      frames: (document.querySelector('.chip b') || {}).textContent || '',
      resultId: window.mtrackViewer.curationState().resultId,
    };
  }, bundle);
  record('update #' + (i + 1) + ' (' + basename(args[i % args.length]) + ')', JSON.stringify(state));
  if (state.apps !== 1) problems.push('update #' + (i + 1) + ' left ' + state.apps + ' app roots');
  if (state.fatal) problems.push('update #' + (i + 1) + ' rendered a fatal panel');
  if (state.keydown !== 1) {
    problems.push('update #' + (i + 1) + ' leaked keydown handlers: ' + state.keydown + ' live');
  }
  // The drawer and stage each have an observer. The colour key is on
  // the image and uses the stage observer.
  if (state.observers !== 2) {
    problems.push('update #' + (i + 1) + ' leaked ResizeObservers: ' + state.observers + ' live');
  }
  if (!state.canvases) problems.push('update #' + (i + 1) + ' rendered no canvas');
  if (state.resultId !== declaredResultIds[i % declaredResultIds.length]) {
    problems.push('update #' + (i + 1) + ' did not mount the supplied fixture identity: '
      + state.resultId + ' != ' + declaredResultIds[i % declaredResultIds.length]);
  }
}

const remountFocus = await page.evaluate(async (b) => {
  // The title row's File button is named by its visible words (no
  // aria-label), so focus is compared by the name a screen reader reads:
  // aria-label when present, else the text.
  const nameOf = (node) => (node?.getAttribute('aria-label') || node?.textContent || '').trim();
  const control = document.querySelector('.hdr button.file-btn');
  const expected = control ? nameOf(control) : '(no File button found)';
  control?.focus();
  window.mtrackViewer.update(b);
  await new Promise((resolve) => setTimeout(resolve, 100));
  const active = document.activeElement;
  return {
    expected,
    active: nameOf(active) || active?.tagName || '',
    inApp: !!active?.closest?.('#mtrack-app'),
    statusHeader: document.querySelector(
      '.tbl-head [role="columnheader"][aria-colindex="1"]',
    )?.getAttribute('aria-label') || '',
  };
}, bundles[0]);
record('focus + screen-reader names', JSON.stringify(remountFocus));
if (!remountFocus.inApp || remountFocus.active !== remountFocus.expected) {
  problems.push('clean host remount dropped focus instead of restoring its control: ' +
    JSON.stringify(remountFocus));
}
if (remountFocus.statusHeader !== 'Review: curation status') {
  problems.push('curation-status column header has no complete accessible name: ' +
    JSON.stringify(remountFocus));
}

const importOwnership = await page.evaluate(async (bundle) => {
  // Editing is always live (no Curate mode) and Verify has no
  // button: a picked track is verified with the v key.
  const rows = () => [...document.querySelectorAll('div.tr')];
  const verify = () => document.body.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'v', bubbles: true, cancelable: true }),
  );
  rows()[0]?.click();
  verify();
  const one = window.mtrackViewer.serializeCuration();
  rows()[1]?.click();
  verify();
  const two = window.mtrackViewer.serializeCuration();

  const NativeFileReader = window.FileReader;
  const readers = { active: 0, aborted: 0, completed: [] };
  window.FileReader = class ControlledFileReader {
    constructor() {
      this.result = null;
      this.error = null;
      this.onload = null;
      this.onerror = null;
      this.onabort = null;
      this.live = false;
    }
    readAsText(file) {
      this.live = true;
      readers.active++;
      file.text().then((text) => setTimeout(() => {
        if (!this.live) return;
        this.live = false;
        readers.active--;
        readers.completed.push(file.name);
        this.result = text;
        this.onload?.();
      }, file.name.startsWith('slow') ? 180 : 10), (error) => {
        if (!this.live) return;
        this.live = false;
        readers.active--;
        this.error = error;
        this.onerror?.();
      });
    }
    abort() {
      if (!this.live) return;
      this.live = false;
      readers.active--;
      readers.aborted++;
      this.onabort?.();
    }
  };
  const input = document.querySelector('.file-log input[type="file"]');
  const choose = (name, text) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([text], name, { type: 'application/json' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  };
  choose('slow-one.json', one);
  choose('fast-two.json', two);
  await new Promise((resolveWait) => setTimeout(resolveWait, 240));
  const afterRace = {
    state: window.mtrackViewer.curationState(),
    readers: structuredClone(readers),
    announcement: document.querySelector('.curate-say')?.textContent || '',
  };
  choose('slow-after-destroy.json', one);
  const beforeDestroy = structuredClone(readers);
  window.mtrackViewer.destroy({ discardUnsavedCuration: true });
  const afterDestroy = structuredClone(readers);
  await new Promise((resolveWait) => setTimeout(resolveWait, 220));
  const afterDelay = structuredClone(readers);
  window.FileReader = NativeFileReader;
  window.mtrackViewer.update(bundle);
  return { afterRace, beforeDestroy, afterDestroy, afterDelay };
}, bundles[0]);
record('curation import ownership', JSON.stringify(importOwnership));
if (importOwnership.afterRace.state.dirty ||
    importOwnership.afterRace.state.nOperations !== 2 ||
    !importOwnership.afterRace.announcement.includes('fast-two.json') ||
    importOwnership.afterRace.readers.aborted !== 1 ||
    JSON.stringify(importOwnership.afterRace.readers.completed) !==
      JSON.stringify(['fast-two.json'])) {
  problems.push('out-of-order curation import was not cancelled: ' +
    JSON.stringify(importOwnership));
}
if (importOwnership.beforeDestroy.active !== 1 ||
    importOwnership.afterDestroy.active !== 0 ||
    importOwnership.afterDestroy.aborted !== 2 ||
    JSON.stringify(importOwnership.afterDelay) !== JSON.stringify(importOwnership.afterDestroy)) {
  problems.push('destroy did not abort the pending curation reader: ' +
    JSON.stringify(importOwnership));
}

// 3. Flags with a duplicated code must render once.
const dedup = await page.evaluate(async (b) => {
  const doc = JSON.parse(JSON.stringify(b));
  doc.result.qc = doc.result.qc || {};
  doc.result.qc.flags = [
    { level: 'info', code: 'noise_dominated_tracking', message: 'Short wording.' },
    { level: 'info', code: 'noise_dominated_tracking', message: 'A considerably longer and more specific wording.' },
    { level: 'warn', code: 'many_short_tracks', message: 'Lots of short tracks.' },
  ];
  window.mtrackViewer.update(doc);
  await new Promise((r) => setTimeout(r, 400));
  const tab = document.querySelector('#tab-summary');
  if (tab) tab.click();
  await new Promise((r) => setTimeout(r, 200));
  const codes = Array.from(document.querySelectorAll('.flag .code')).map((e) => e.textContent);
  const messages = Array.from(document.querySelectorAll('.flag .msg')).map((e) => e.textContent);
  return { codes, keptLonger: messages.some((m) => m.indexOf('considerably longer') >= 0) };
}, bundles[0]);
record('duplicate flag codes', JSON.stringify(dedup));
if (dedup.codes.length !== new Set(dedup.codes).size) {
  problems.push('duplicate flag codes rendered twice: ' + dedup.codes.join(', '));
}
if (!dedup.keptLonger) problems.push('de-duplication did not keep the more specific message');

// An older v1 result can carry segments without any marker-mode carrier. The
// browser surface must preserve that third state and withhold every quantity
// that would turn "unknown marker" into the assertion "labelled tip".
const unknownMarker = await page.evaluate(async (b) => {
  const doc = JSON.parse(JSON.stringify(b));
  delete doc.result.qc.comet_mode;
  if (doc.result.params?.dynamics) delete doc.result.params.dynamics.comet_mode;
  if (doc.result.summary?.dynamics) delete doc.result.summary.dynamics.comet_mode;
  doc.result.qc.flags = doc.result.qc.flags.filter((flag) =>
    !['segments_from_comets', 'labelled_tip_mode_asserted', 'marker_mode_unrecorded']
      .includes(flag.code)
  );
  doc.result.qc.flags.push({
    level: 'warn',
    code: 'marker_mode_unrecorded',
    message: 'Marker mode was not recorded.',
  });
  Object.assign(doc.result.summary, {
    shrink_rate_um_min: { median: 99, n: 1 },
    rescue_freq_per_min: 99,
    dynamicity_um_min: 99,
    percent_time: { growth: 40, pause: 10, shrink: 50 },
    transition_counts: { growth: { shrink: 1 } },
  });
  window.mtrackViewer.update(doc, null, { identityVerified: false });
  await new Promise((r) => setTimeout(r, 250));
  document.querySelector('#tab-summary')?.click();
  await new Promise((r) => setTimeout(r, 100));
  const pane = document.querySelector('#pane-summary');
  // Row and column labels of the Stats tables.
  const labels = [...pane.querySelectorAll('th')].map((node) => (node.querySelector('.st-name') || node).textContent.trim());
  const text = pane.textContent || '';
  return {
    markerWarning: [...pane.querySelectorAll('.sec h2')]
      .some((node) => node.textContent === 'Marker mode'),
    forbidden: labels.filter((label) =>
      ['Shrink rate', 'Rescue', 'Dynamicity'].includes(label)
    ),
    shrinkUnknown: /shrink\s+n\/a/i.test(text),
    hasBiologicalTransition: /Transition/i.test(text),
    hasTable: !!pane.querySelector('table.dstat'),
  };
}, bundles[0]);
record('unknown marker mode', JSON.stringify(unknownMarker));
if (!unknownMarker.hasTable || !unknownMarker.markerWarning || unknownMarker.forbidden.length ||
    !unknownMarker.shrinkUnknown || unknownMarker.hasBiologicalTransition) {
  problems.push('unknown marker mode leaked labelled-tip claims: ' +
    JSON.stringify(unknownMarker));
}

// Partial calibration keeps the display useful in pixel/time units, but the
// fallback speed is endpoint displacement over elapsed time. It must not be
// presented in the Plots tab as a measured path speed merely because the
// canonical physical `mean_speed_um_min` key is unavailable and therefore
// cannot carry the model's usual derived marker.
const partialCalibration = await page.evaluate(async (b) => {
  const doc = JSON.parse(JSON.stringify(b));
  doc.result.source.calibration_source = 'assumed';
  doc.result.source.pixel_size_calibration_source = 'assumed';
  doc.result.source.frame_interval_calibration_source = 'user';
  doc.result.qc.flags = [{
    level: 'warn', code: 'no_calibration', message: 'Pixel size is unknown.',
  }];
  window.mtrackViewer.update(doc, undefined, { identityVerified: false });
  await new Promise((r) => setTimeout(r, 250));
  // Plots are a collapsed section of the Results tab.
  document.querySelector('#tab-summary')?.click();
  const plotsSec = document.querySelector('#pane-summary details.plots-sec');
  if (plotsSec) plotsSec.open = true;
  await new Promise((r) => setTimeout(r, 100));
  const text = plotsSec?.querySelector('.plots-host')?.textContent || '';
  return {
    text,
    endpointTitle: /Endpoint displacement speed/i.test(text),
    pathTitle: /Path speed|Path and endpoint speed/i.test(text),
    pxPerMinute: /px\/min/i.test(text),
  };
}, bundles[0]);
record('partial-calibration plot labels', JSON.stringify(partialCalibration));
if (!partialCalibration.endpointTitle || partialCalibration.pathTitle ||
    !partialCalibration.pxPerMinute) {
  problems.push('partial calibration mislabeled an endpoint fallback as path speed: ' +
    JSON.stringify(partialCalibration));
}

// QC chooses the qualified population for Results. On the Track tab, both
// eligible and excluded tracks keep their measured value and the latter says
// why it was left out of the median.
const pathSpeedReceipt = await page.evaluate(async (b) => {
  const doc = JSON.parse(JSON.stringify(b));
  const measured = doc.result.tracks
    .filter((track) => Number.isFinite(track.mean_speed_um_min))
    .sort((left, right) => left.mean_speed_um_min - right.mean_speed_um_min);
  const excluded = measured.at(-1);
  const eligible = measured.slice(0, -1);
  const medianSpeed = (tracks) => {
    if (!tracks.length) return null;
    const middle = tracks.length >> 1;
    return tracks.length % 2 ? tracks[middle].mean_speed_um_min
      : (tracks[middle - 1].mean_speed_um_min + tracks[middle].mean_speed_um_min) / 2;
  };
  const rawMedian = medianSpeed(measured);
  const qualifiedMedian = medianSpeed(eligible);
  doc.result.summary.median_path_speed_um_min = rawMedian;
  doc.result.summary.median_speed_um_min = rawMedian;
  doc.result.qc.path_speed_unreliable_track_ids = excluded ? [excluded.id] : [];
  doc.result.qc.median_speed_um_min = qualifiedMedian;
  doc.result.qc.path_speed_report = {
    raw_median_um_min: rawMedian,
    reportable_median_um_min: qualifiedMedian,
    n_tracks_considered: measured.length,
    n_tracks_eligible: eligible.length,
    n_tracks_excluded: excluded ? 1 : 0,
    n_tracks_unavailable: doc.result.tracks.length - measured.length,
    exclusion_reason: 'path_speed_unreliable',
    population_scope: 'all_tracks',
  };
  window.mtrackViewer.update(doc, undefined, { identityVerified: false });
  await new Promise((resolve) => setTimeout(resolve, 250));
  document.querySelector('#tab-summary')?.click();
  await new Promise((resolve) => setTimeout(resolve, 100));
  const cell = (stat) => document.querySelector('#pane-summary table.dstat tr[data-stat="' + stat + '"] td[data-col="path_speed"]')?.textContent ?? null;
  const summary = { n: cell('n'), median: cell('median') };
  const growthColumn = document.querySelector('#pane-tracks .id-head + [role="columnheader"]')?.textContent;
  const trackView = (track) => {
    if (!track) return null;
    document.querySelector('#tab-tracks')?.click();
    const scroll = document.querySelector('#pane-tracks .tbl-scroll');
    if (!scroll?.clientHeight) return null;
    const selector = '.tr[data-id="' + track.id + '"]';
    let row = scroll.querySelector(selector);
    // A larger bundle can put the requested track outside the virtual row window.
    for (let offset = 0; !row && offset < scroll.scrollHeight; offset += scroll.clientHeight) {
      scroll.scrollTop = offset;
      scroll.dispatchEvent(new Event('scroll'));
      row = scroll.querySelector(selector);
    }
    if (!row) return null;
    row.click();
    document.querySelector('#tab-track')?.click();
    if (document.querySelector('#tab-track span')?.textContent !== 'Track ' + track.id) return null;
    const pane = document.querySelector('#pane-track');
    const label = [...(pane?.querySelectorAll('dt') || [])].find((dt) => dt.textContent === 'Path speed');
    const value = label?.nextElementSibling;
    return { id: track.id, expected: track.mean_speed_um_min, visible: !!value?.getClientRects().length,
      speed: value?.firstElementChild?.textContent, unit: value?.querySelector('.u')?.textContent,
      excluded: /speed kept for audit, left out of the median/i.test(pane?.textContent || '') };
  };
  return { summary, growthColumn, n: eligible.length, qualifiedMedian, eligible: trackView(eligible[0]), excluded: trackView(excluded) };
}, bundles[0]);
record('raw and QC-qualified path-speed views', JSON.stringify(pathSpeedReceipt));
const speedMatches = (view, excluded) => view?.visible && view.speed === fmt(view.expected, 2) &&
  view.unit === 'µm/min' && view.excluded === excluded;
if (pathSpeedReceipt.summary.n !== pathSpeedReceipt.n + ' non-zigzag tracks' ||
    pathSpeedReceipt.summary.median !== fmtSig(pathSpeedReceipt.qualifiedMedian, 3) ||
    !/growth rate/i.test(pathSpeedReceipt.growthColumn || '') ||
    !speedMatches(pathSpeedReceipt.eligible, false) || !speedMatches(pathSpeedReceipt.excluded, true)) {
  problems.push('viewer did not distinguish raw and QC-qualified path-speed values: ' +
    JSON.stringify(pathSpeedReceipt));
}

// 4. Dirty curation survives a same-result refresh, requests a native unload
// warning, and blocks a different-result replacement when the user declines.
const guarded = await page.evaluate(async (b) => {
  window.mtrackViewer.update(b);
  await new Promise((r) => setTimeout(r, 200));
  // No Curate mode and no Verify button: pick, then v.
  document.querySelector('.tr')?.click();
  document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'v', bubbles: true, cancelable: true }));

  const before = window.mtrackViewer.curationState();
  let parsed = null;
  try { parsed = JSON.parse(window.mtrackViewer.serializeCuration()); } catch (err) { /* reported below */ }
  const unload = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(unload);

  // Same result id: no prompt and no lost operation.
  window.mtrackViewer.update(b);
  await new Promise((r) => setTimeout(r, 200));
  const afterSame = window.mtrackViewer.curationState();
  const beforeFailureResources = {
    keydown: window.__keydownCount,
    observers: window.__resizeObserverCount,
    bitmaps: window.__openBitmapCount,
  };

  // A malformed same-result refresh must be visible to the host without
  // destroying the live dirty review it was trying to replace.
  const malformed = JSON.parse(JSON.stringify(b));
  malformed.result.source.frame_interval_s = 0;
  let malformedThrew = false;
  try { window.mtrackViewer.update(malformed); } catch (err) { malformedThrew = true; }
  const afterMalformed = window.mtrackViewer.curationState();
  const malformedWarning = document.querySelector('.host-status')?.textContent || '';
  const appAfterMalformed = Boolean(document.querySelector('#mtrack-app'));
  const afterMalformedResources = {
    keydown: window.__keydownCount,
    observers: window.__resizeObserverCount,
    bitmaps: window.__openBitmapCount,
  };

  // This document mounts successfully, then fails while replaying the carried
  // operation because the track it names is absent. That exercises cleanup of
  // the partial replacement, not only validation-before-mount.
  const incompatible = JSON.parse(JSON.stringify(b));
  incompatible.result.tracks = [];
  let restoreThrew = false;
  try { window.mtrackViewer.update(incompatible); } catch (err) { restoreThrew = true; }
  await new Promise((r) => setTimeout(r, 300));
  const afterRestoreFailure = window.mtrackViewer.curationState();
  const restoreWarning = document.querySelector('.host-status')?.textContent || '';
  const appAfterRestoreFailure = Boolean(document.querySelector('#mtrack-app'));
  const afterRestoreResources = {
    keydown: window.__keydownCount,
    observers: window.__resizeObserverCount,
    bitmaps: window.__openBitmapCount,
  };

  // A different result (the idle state has no result id) asks. Declining keeps
  // the live viewer and its recovery payload intact.
  const priorConfirm = window.confirm;
  let confirms = 0;
  window.confirm = () => { confirms++; return false; };
  window.mtrackViewer.update(null);
  window.confirm = priorConfirm;
  const afterDecline = window.mtrackViewer.curationState();
  const warning = document.querySelector('.host-status')?.textContent || '';
  const appStayed = Boolean(document.querySelector('#mtrack-app'));

  // Leave the later teardown case clean so it is testing cleanup rather than a
  // second confirmation branch.
  window.mtrackViewer.markCurationSaved();
  return {
    before,
    schema: parsed?.schema || null,
    operations: parsed?.operations?.length || 0,
    unloadPrevented: unload.defaultPrevented,
    afterSame,
    beforeFailureResources,
    malformedThrew,
    afterMalformed,
    malformedWarning,
    appAfterMalformed,
    afterMalformedResources,
    restoreThrew,
    afterRestoreFailure,
    restoreWarning,
    appAfterRestoreFailure,
    afterRestoreResources,
    confirms,
    afterDecline,
    warning,
    appStayed,
  };
}, bundles[0]);
record('unsaved curation guard', JSON.stringify(guarded));
if (!guarded.before.dirty || guarded.before.nOperations !== 1) {
  problems.push('a curation operation did not expose dirty state: ' + JSON.stringify(guarded.before));
}
if (guarded.schema !== 'mtrack.curation.v1' || guarded.operations !== 1) {
  problems.push('serializeCuration did not return the recoverable log');
}
if (!guarded.unloadPrevented) problems.push('dirty standalone curation did not prevent beforeunload');
if (!guarded.afterSame.dirty || guarded.afterSame.nOperations !== 1) {
  problems.push('same-result update lost dirty curation: ' + JSON.stringify(guarded.afterSame));
}
if (
  !guarded.malformedThrew || !guarded.appAfterMalformed ||
  !guarded.afterMalformed.dirty || guarded.afterMalformed.nOperations !== 1
) {
  problems.push('malformed same-result update did not preserve the dirty app: ' +
    JSON.stringify(guarded));
}
if (!/replacement not loaded.*existing review was kept/i.test(guarded.malformedWarning)) {
  problems.push('malformed same-result update gave no visible error status');
}
if (
  !guarded.restoreThrew || !guarded.appAfterRestoreFailure ||
  !guarded.afterRestoreFailure.dirty || guarded.afterRestoreFailure.nOperations !== 1
) {
  problems.push('restoreCuration failure did not preserve the dirty app: ' +
    JSON.stringify(guarded));
}
if (!/replacement not loaded.*existing review was kept/i.test(guarded.restoreWarning)) {
  problems.push('restoreCuration failure gave no visible error status');
}
for (const [label, resources] of [
  ['mount failure', guarded.afterMalformedResources],
  ['restore failure', guarded.afterRestoreResources],
]) {
  if (resources.keydown !== 1 || resources.observers !== 2) {
    problems.push(label + ' leaked replacement lifecycle resources: ' + JSON.stringify(resources));
  }
  if (resources.bitmaps !== guarded.beforeFailureResources.bitmaps) {
    problems.push(label + ' leaked decoded movie imagery: before=' +
      guarded.beforeFailureResources.bitmaps + ' after=' + resources.bitmaps);
  }
}
if (guarded.confirms !== 1 || !guarded.appStayed || !guarded.afterDecline.dirty) {
  problems.push('declining a different-result update did not preserve the live session: ' +
    JSON.stringify(guarded));
}
if (!/unsaved curation/i.test(guarded.warning)) {
  problems.push('a blocked update gave no visible unsaved-curation status');
}

// 5. setStatus and destroy.
const teardown = await page.evaluate(async () => {
  window.mtrackViewer.setStatus('transferring 3/8 chunks');
  const shown = (document.querySelector('.host-status') || {}).textContent || '';
  window.mtrackViewer.destroy();
  await new Promise((r) => setTimeout(r, 100));
  return {
    status: shown,
    afterDestroy: document.getElementById('mtrack-root').childElementCount,
    keydown: window.__keydownCount,
    statusGone: !document.querySelector('.host-status'),
  };
});
record('setStatus + destroy', JSON.stringify(teardown));
if (!teardown.status) problems.push('setStatus did not render');
if (teardown.afterDestroy !== 0) problems.push('destroy() left ' + teardown.afterDestroy + ' children');
if (teardown.keydown !== 0) problems.push('destroy() left ' + teardown.keydown + ' keydown handlers');
if (!teardown.statusGone) problems.push('destroy() left the status line behind');

if (external.length) problems.push('non-local requests: ' + external.join(', '));
if (pageErrors.length) problems.push('page errors: ' + pageErrors.join(' | '));
if (consoleErrors.length) problems.push('console errors: ' + consoleErrors.join(' | '));

await browser.close();

if (problems.length) {
  process.stdout.write('\nFAIL viewer seam\n');
  for (const p of problems) process.stdout.write('       ' + p + '\n');
  process.exit(1);
}
process.stdout.write('\nPASS viewer seam — mount/update/setStatus/destroy, no leaks, no external requests\n');

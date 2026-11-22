#!/usr/bin/env node
// The tracking viewer's display controls and layout, one item at a time:
//
//   1  contrast: black point, white point, invert and reset change the drawn
//      movie, by keyboard, while playing and in dark; exported files do not
//      change
//   2  narrow widths: at 420 px the transport scrolls under the movie and
//      covers no tab or table; Stats fits from 523 px up and scrolls inside
//      its box below that when needed; the curator field shows
//      its placeholder; at 832 x 788 (the Claude Science side panel) the movie,
//      the transport and the result line share the first screen uncovered, and
//      a table row picked with Curate on leaves the Curate bar, its status
//      line and the movie on screen, and the status line names the track;
//      the picked row, and each row ArrowDown selects, is on screen above
//      the transport
//   3  one way out: the header's Export opens the Export tab; no second
//      "Export" control; "Marked" says what a mark is; a blocked download
//      offers the copy route in place, selected
//   4  frame wording: the counter counts in the range the header's frame
//      count implies, and a windowed run names its source frames
//   5  pixel readout: x, y and value under the pointer, beside the movie and
//      not on it, read from the sheets and not the display contrast
//   6  the one-line "mtrack · Tracking viewer" header, and the 13 px text floor
//
// Each item runs in its own browser (single-process Chromium dies with its last
// page) and reports PASS or FAIL on its own line, so a page missing one fix
// shows which.
//
// Usage: node viewer/controls-check.mjs [--allow-skip] <viewer.html>

import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { openTab, closeDrawer, openLayers, closePopover, openFile, fileRow, openSections, seek, statusLine, counter, parseCounter, pageScrolls } from './lib/panel-drive-a.mjs';

const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
// --only 2,4 runs just those items (the page is named as usual).
const onlyAt = argv.indexOf('--only');
const only = onlyAt >= 0 ? new Set(String(argv[onlyAt + 1] || '').split(',').map((n) => n.trim())) : null;
const files = argv.filter((a, i) => a !== '--allow-skip' && a !== '--only' && !(onlyAt >= 0 && i === onlyAt + 1));
if (files.length !== 1) {
  process.stderr.write('usage: node viewer/controls-check.mjs [--allow-skip] <viewer.html>\n');
  process.exit(2);
}
const file = resolve(files[0]);
if (!existsSync(file)) {
  process.stdout.write('FAIL ' + file + ': file does not exist\n');
  process.exit(1);
}
const url = pathToFileURL(file).href;

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'viewer controls check',
    reason: playwright.reason,
    allowSkip,
    gap: 'the viewer controls were not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write(`viewer controls check: browser from ${playwright.from}\n`);
const { chromium } = playwright.module;

async function openPage(width, height) {
  const browser = await chromium.launch({ args: ['--single-process'] });
  const context = await browser.newContext({
    viewport: { width, height }, deviceScaleFactor: 1, acceptDownloads: true,
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForSelector('.stage canvas.image', { timeout: 10000 });
  await page.waitForTimeout(1200);
  return { browser, page, errors };
}

/** The drawn movie's central 40 %: mean level and a hash of the pixels. */
async function imageStats(page) {
  return page.evaluate(() => {
    const c = document.querySelector('.stage canvas.image');
    const w = c.width;
    const h = c.height;
    const d = c.getContext('2d').getImageData(
      Math.floor(w * 0.3), Math.floor(h * 0.3), Math.floor(w * 0.4), Math.floor(h * 0.4)
    ).data;
    let sum = 0;
    let hash = 0;
    for (let i = 0; i < d.length; i += 4) {
      sum += d[i];
      hash = (Math.imul(hash, 31) + d[i] + 7 * d[i + 1]) >>> 0;
    }
    return { mean: sum / (d.length / 4), hash };
  });
}

/** Every file the Export tab can save, as the host receives it (text) or as
 *  the download delivers it (the PNG, hashed). */
async function captureExports(page) {
  await page.evaluate(() => {
    if (window.__ctlSaves) return;
    window.__ctlSaves = [];
    window.addEventListener('mtrack:save', (event) => {
      const d = event.detail || {};
      window.__ctlSaves.push({ kind: d.kind, text: d.text });
      if (typeof d.claim === 'function') d.claim();
      if (typeof d.respond === 'function') setTimeout(() => d.respond({ ok: true, path: '/captured/' + d.name }), 0);
    });
  });
  // The files are in the File menu now (the Export tab is gone).
  const out = {};
  for (const id of ['tracks', 'points', 'segments', 'summary']) {
    const { save } = await fileRow(page, id);
    if (!(await save.count()) || !(await save.isEnabled())) continue;
    const before = await page.evaluate(() => window.__ctlSaves.length);
    await save.click();
    await page.waitForFunction((n) => window.__ctlSaves.length > n, before, { timeout: 3000 });
    out[id] = await page.evaluate((n) => window.__ctlSaves[n].text, before);
  }
  const png = (await fileRow(page, 'png')).save;
  const downloaded = page.waitForEvent('download', { timeout: 5000 });
  await png.click();
  const download = await downloaded;
  out.png = createHash('sha256').update(readFileSync(await download.path())).digest('hex');
  await closePopover(page);
  return out;
}

function rectsOverlap(a, b) {
  return a.left < b.right - 0.5 && a.right > b.left + 0.5 && a.top < b.bottom - 0.5 && a.bottom > b.top + 0.5;
}

async function rect(scope, selector) {
  return scope.evaluate((s) => {
    const n = document.querySelector(s);
    if (!n || !n.getClientRects().length) return null;
    const r = n.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height };
  }, selector);
}

/* ── 1 contrast ─────────────────────────────────────────────── */

async function itemContrast() {
  const problems = [];
  const { browser, page, errors } = await openPage(1440, 900);
  try {
    // Contrast lives in the Layers popover now (no separate toggle).
    if (!(await page.locator('#mtrack-contrast').count())) return ['no contrast control (#mtrack-contrast in the Layers popover)'];
    const recorded = await imageStats(page);
    const exportsBefore = await captureExports(page);
    await openLayers(page);
    const black = page.getByRole('slider', { name: 'Black point' });
    const white = page.getByRole('slider', { name: 'White point' });
    if (!(await black.count()) || !(await white.count())) return ['Contrast opened no Black point / White point sliders'];
    await black.focus();
    for (let i = 0; i < 60; i++) await page.keyboard.press('ArrowRight');
    await white.focus();
    for (let i = 0; i < 100; i++) await page.keyboard.press('ArrowLeft');
    await page.waitForTimeout(150);
    const levels = { black: Number(await black.inputValue()), white: Number(await white.inputValue()) };
    if (levels.black !== 60 || levels.white !== 155) problems.push('keyboard did not move the sliders: ' + JSON.stringify(levels));
    const stretched = await imageStats(page);
    if (stretched.hash === recorded.hash || Math.abs(stretched.mean - recorded.mean) < 5) {
      problems.push('black/white points did not change the drawn movie: mean ' +
        recorded.mean.toFixed(1) + ' → ' + stretched.mean.toFixed(1));
    }
    await closePopover(page);
    const exportsAfter = await captureExports(page);
    await openLayers(page);
    for (const key of Object.keys(exportsBefore)) {
      if (exportsBefore[key] !== exportsAfter[key]) {
        const a = String(exportsBefore[key]), b = String(exportsAfter[key]);
        let i = 0; while (i < a.length && a[i] === b[i]) i++;
        problems.push('the ' + key + ' export changed with the display contrast (first difference at ' + i + ': ' + JSON.stringify(a.slice(Math.max(0, i - 30), i + 40)) + ' → ' + JSON.stringify(b.slice(Math.max(0, i - 30), i + 40)) + ')');
      }
    }
    if (!Object.keys(exportsBefore).includes('png')) problems.push('the PNG export was not captured');

    const invert = page.getByRole('button', { name: 'Invert' });
    await invert.focus();
    await page.keyboard.press('Space');
    await page.waitForTimeout(150);
    const inverted = await imageStats(page);
    // Inverting maps every drawn level o to 255 - o, so the means mirror.
    if (Math.abs(inverted.mean + stretched.mean - 255) > 2) {
      problems.push('Invert (Space) did not invert the drawn movie: mean ' +
        stretched.mean.toFixed(1) + ' → ' + inverted.mean.toFixed(1));
    }

    // While playing: frames drawn with Invert on mirror frames drawn with it
    // off, and Space on the focused Invert toggles it without stopping play.
    const frameOf = async () => parseCounter((await counter(page)).text)?.frame;
    const sample = async () => {
      const means = [];
      for (let i = 0; i < 3; i++) {
        await page.waitForTimeout(180);
        means.push((await imageStats(page)).mean);
      }
      return means;
    };
    const f0 = await frameOf();
    await page.locator('.slider-row button.play[aria-label="Play"]').click();
    // A click outside closes the popover, so Layers is opened again.
    await openLayers(page);
    const onMeans = await sample();
    const fMid = await frameOf();
    await invert.focus();
    await page.keyboard.press('Space');
    const offMeans = await sample();
    const f1 = await frameOf();
    await page.locator('.slider-row button.play[aria-label="Pause"]').click();
    await openLayers(page);
    const offAvg = offMeans.reduce((a, b) => a + b, 0) / offMeans.length;
    if (fMid === f0 || f1 === fMid) problems.push('playback did not advance the frame (' + [f0, fMid, f1].join(' → ') + ')');
    if (onMeans.some((m) => Math.abs(m + offAvg - 255) > 8)) {
      problems.push('frames drawn while playing do not mirror with Invert: on ' +
        onMeans.map((m) => m.toFixed(0)).join(',') + ', off ' + offMeans.map((m) => m.toFixed(0)).join(','));
    }
    await invert.focus();
    await page.keyboard.press('Space');
    await page.waitForTimeout(150);

    // Dark theme redraws the stage; the display must survive it unchanged.
    const light = await imageStats(page);
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
    await page.waitForTimeout(300);
    const dark = await imageStats(page);
    if (dark.hash !== light.hash) problems.push('switching to dark changed the adjusted movie: mean ' + light.mean.toFixed(1) + ' → ' + dark.mean.toFixed(1));
    const small = await page.evaluate(() => [...document.querySelectorAll('#mtrack-contrast, #mtrack-contrast *, button[aria-controls="mtrack-contrast"]')]
      .filter((n) => n.getClientRects().length && parseFloat(getComputedStyle(n).fontSize) < 13).length);
    if (small) problems.push(small + ' contrast elements under 13 px');

    // Reset brings back the recorded display exactly, at the frame it was read.
    await page.getByRole('button', { name: 'Reset contrast' }).click();
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'));
    // The frame is typed into the counter (a click on the number opens the field).
    await closePopover(page);
    await page.locator('.slider-row .counter-btn').click();
    const go = page.locator('.slider-row input.goto');
    await go.fill(String(f0));
    await go.press('Enter');
    await page.waitForTimeout(400);
    const reset = await imageStats(page);
    if (reset.hash !== recorded.hash) problems.push('Reset did not restore the recorded display at frame ' + f0);
    if (errors.length) problems.push('page errors: ' + errors.join(' | '));
    if (!problems.length) {
      return { ok: 'mean ' + recorded.mean.toFixed(0) + ' → ' + stretched.mean.toFixed(0) + ' (60/155) → ' +
        inverted.mean.toFixed(0) + ' inverted; playing ' + f0 + '→' + f1 + ' mirrors with Invert (Space); dark unchanged; reset exact; ' +
        Object.keys(exportsBefore).length + ' exports unchanged (' + Object.keys(exportsBefore).join(', ') + ')' };
    }
    return problems;
  } finally {
    await browser.close();
  }
}

/* ── 2 narrow widths ───────────────────────────────────────── */

// The frame slider sits between the image and
// the drawer's tab row; the track table, the statistics and the plots are in
// the drawer; a picked track is named in the status line; the curator's name
// is asked in the File menu when the log is first saved. Item 2 keeps its
// questions and asks them of the new places:
//   420 px   the slider scrolls with the page (no sticky or fixed row), sits
//            between the image and the tabs, and nothing runs sideways or
//            down; the track table scrolls in its own box and its edge is not
//            covered; the statistics table fits; every tab can be reached; the
//            File menu fits the window and the curator field shows its whole
//            placeholder
//   832 x 788, 660 x 725, 604 x 429
//            the title row, tool strip, status line, image and frame slider
//            share the first screen, uncovered; a table row picked in the
//            drawer leaves the image, the status line and the slider on
//            screen, and the status line names the track; the picked row, and
//            each row ArrowDown selects, is on screen inside the table's box
//            and not covered; an armed Join keeps its prompt through the next
//            row pick; a track clicked on the image is the one the status
//            line names.
// Removed with the Curate mode: the Curate bar's own rows (its status line,
// its Merge button, its tab-hiding at 420) and the page scrolling down to the
// table (the page does not scroll). The tab-reach and the status-line checks
// keep their questions.

/** Where the image sits on screen, found from its pixels (see item 5). */
async function imageGeo(page) {
  return page.evaluate(() => {
    const c = document.querySelector('.stage canvas.image');
    const ctx = c.getContext('2d');
    const row = ctx.getImageData(0, Math.floor(c.height / 2), c.width, 1).data;
    const col = ctx.getImageData(Math.floor(c.width / 2), 0, 1, c.height).data;
    const matte = [row[0], row[1], row[2]];
    const differs = (d, i) => Math.abs(d[i] - matte[0]) + Math.abs(d[i + 1] - matte[1]) + Math.abs(d[i + 2] - matte[2]) > 6;
    const scan = (d, n, fromEnd) => {
      for (let k = 0; k < n; k++) {
        const i = (fromEnd ? n - 1 - k : k) * 4;
        if (differs(d, i)) return fromEnd ? n - 1 - k : k;
      }
      return -1;
    };
    const b = c.getBoundingClientRect();
    const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    // The canvas bitmap is drawn at devicePixelRatio, so its pixels are not CSS pixels.
    const kx = b.width / c.width;
    const ky = b.height / c.height;
    return {
      left: b.left + scan(row, c.width, false) * kx, right: b.left + (scan(row, c.width, true) + 1) * kx,
      top: b.top + scan(col, c.height, false) * ky, bottom: b.top + (scan(col, c.height, true) + 1) * ky,
      width: bundle.result.source.width_px, height: bundle.result.source.height_px,
    };
  });
}

async function itemNarrow() {
  const problems = [];
  const notes = [];
  async function checkStats(page, width) {
    const stats = await page.evaluate(() => {
      const s = document.querySelector('#pane-summary .st-scroll');
      if (!s) return null;
      const { scrollWidth: sw, clientWidth: cw } = s;
      const left = s.scrollLeft;
      s.scrollLeft = sw;
      const scrolls = s.scrollLeft > 0 && /^(auto|scroll)$/.test(getComputedStyle(s).overflowX);
      s.scrollLeft = left;
      return { sw, cw, scrolls };
    });
    if (!stats) problems.push(width + ' px: no Stats table');
    else if (!stats.cw) problems.push(width + ' px: the Stats table box has no size, so its fit was not measured');
    else if (stats.sw > stats.cw && width >= 523) problems.push(width + ' px: the Stats table is ' + (stats.sw - stats.cw) + ' px wider than its box');
    else if (stats.sw > stats.cw && !stats.scrolls) problems.push(width + ' px: the Stats table overflows and cannot scroll inside its box');
    if (stats?.cw) notes.push(width + ' px Stats ' + stats.sw + '/' + stats.cw);
  }
  {
    const { browser, page } = await openPage(420, 900);
    try {
      const layout = await page.evaluate(() => {
        const box = (s) => { const n = document.querySelector(s); if (!n) return null; const r = n.getBoundingClientRect(); return { top: r.top, bottom: r.bottom }; };
        const t = document.querySelector('.slider-row');
        return {
          position: getComputedStyle(t).position,
          slider: box('.slider-row'), stage: box('.stage'), tabs: box('.tabbar'),
          docW: document.documentElement.scrollWidth, docH: document.documentElement.scrollHeight,
        };
      });
      if (layout.position === 'sticky' || layout.position === 'fixed') problems.push('420 px: the frame slider row is ' + layout.position);
      if (layout.slider.top < layout.stage.bottom - 1 || layout.slider.bottom > layout.tabs.top + 1) {
        problems.push('420 px: the frame slider is not between the image and the tabs: ' + JSON.stringify(layout));
      }
      if (layout.docW > 420) problems.push('420 px: the page scrolls sideways (' + layout.docW + ')');
      if (layout.docH > 900) problems.push('420 px: the page scrolls down (' + layout.docH + ' > 900)');

      // Every tab can be reached: the one at the point where it is drawn is
      // the tab itself, with the drawer closed and open.
      const tabsReach = () => page.evaluate(() => [...document.querySelectorAll('[role="tab"]')].filter((t) => t.getClientRects().length).map((tab) => {
        const r = tab.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return { name: tab.textContent.trim(), ok: !!hit && tab.contains(hit) && r.left >= 0 && r.right <= innerWidth + 0.5 && r.bottom <= innerHeight + 0.5, by: hit && !tab.contains(hit) ? hit.className || hit.tagName : '' };
      }));
      const closedTabs = await tabsReach();
      if (!closedTabs.length) problems.push('420 px: no drawer tab is drawn');
      const hiddenClosed = closedTabs.filter((t) => !t.ok);
      if (hiddenClosed.length) problems.push('420 px, drawer closed: tab ' + hiddenClosed.map((t) => '"' + t.name + '" under ' + (t.by || 'the window edge')).join(', '));

      // The track table scrolls sideways in its own box, and its bottom edge
      // is not covered.
      await openTab(page, 'tracks');
      const tracks = await page.evaluate(() => {
        const s = document.querySelector('#pane-tracks .tbl-scroll');
        if (!s) return { missing: true };
        const r = s.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.bottom - 4);
        return {
          canScroll: /auto|scroll/.test(getComputedStyle(s).overflowX),
          right: r.right, width: r.width,
          covered: !!hit && !s.contains(hit) ? (hit.closest('.slider-row, .tabbar, .toolstrip, .statusline') ? hit.closest('.slider-row, .tabbar, .toolstrip, .statusline').className : hit.className) : '',
        };
      });
      if (tracks.missing) problems.push('420 px: no track table scroll box');
      else {
        if (!tracks.width) problems.push('420 px: the track table box has no size');
        // The table has 5 columns now and fits at 420 px, so it need not
        // overflow; it must still be able to scroll in its own box.
        if (!tracks.canScroll) problems.push('420 px: the track table box cannot scroll sideways (overflow-x is not auto or scroll)');
        if (tracks.right > 420.5) problems.push('420 px: the track table box runs past the window');
        if (tracks.covered) problems.push('420 px: the track table\'s bottom edge is covered by "' + tracks.covered + '"');
      }
      const openTabs = await tabsReach();
      const hiddenOpen = openTabs.filter((t) => !t.ok);
      if (hiddenOpen.length) problems.push('420 px, drawer open: tab ' + hiddenOpen.map((t) => '"' + t.name + '" under ' + (t.by || 'the window edge')).join(', '));

      // The Stats table, in the Results tab's "Statistics and flags" section.
      await openTab(page, 'summary');
      await openSections(page);
      await checkStats(page, 420);
      for (const width of [523, 796]) {
        await page.setViewportSize({ width, height: 860 });
        await checkStats(page, width);
      }
      await page.setViewportSize({ width: 420, height: 900 });

      // The File menu fits, and the curator's name field (asked at the first
      // save of the curation log, which needs one edit) shows its placeholder.
      await openTab(page, 'tracks');
      await page.locator('#pane-tracks .tr[data-id]').first().click();
      await page.waitForTimeout(150);
      await page.keyboard.press('v');
      await page.waitForTimeout(150);
      const log = await fileRow(page, 'curation');
      const menu = await page.evaluate(() => {
        const r = document.querySelector('.file-pop').getBoundingClientRect();
        return { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom), vw: innerWidth, vh: innerHeight };
      });
      if (menu.l < 0 || menu.t < 0 || menu.r > menu.vw + 0.5 || menu.b > menu.vh + 0.5) problems.push('420 px: the File menu runs past the window ' + JSON.stringify(menu));
      if (await log.save.isDisabled()) problems.push('420 px: a verified track did not enable the curation log row, so the curator field was not reached');
      else {
        await log.save.click();
        await page.waitForTimeout(250);
        const curator = await page.evaluate(() => {
          const n = document.querySelector('.file-curator .curator');
          if (!n || !n.getClientRects().length) return null;
          const cs = getComputedStyle(n);
          const ctx = document.createElement('canvas').getContext('2d');
          ctx.font = cs.fontSize + ' ' + cs.fontFamily;
          return {
            need: ctx.measureText(n.placeholder).width,
            have: n.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight),
            placeholder: n.placeholder,
          };
        });
        if (!curator) problems.push('420 px: the first curation-log Save did not show the curator field');
        else if (curator.need > curator.have) {
          problems.push('420 px: the curator placeholder "' + curator.placeholder + '" is clipped (' +
            Math.round(curator.need) + ' > ' + Math.round(curator.have) + ' px)');
        }
      }
      notes.push('420: slider ' + layout.position + ' ' + Math.round(layout.slider.top) + '-' + Math.round(layout.slider.bottom) + ' under the image');
    } finally {
      await browser.close();
    }
  }
  for (const [vw, vh] of [[832, 788], [660, 725], [604, 429]]) {
    const { browser, page } = await openPage(vw, vh);
    try {
      const where = vw + 'x' + vh;
      const onScreen = (r) => r && r.top >= -1 && r.bottom <= vh + 0.5 && r.left >= -1 && r.right <= vw + 0.5;
      const parts = [['title row', '.hdr'], ['growth rate', '.hdr .growth-chip'], ['tool strip', '.toolstrip'], ['status line', '.statusline'], ['image', '.stage'], ['frame slider', '.slider-row']];
      const first = {};
      for (const [name, sel] of parts) {
        first[name] = await rect(page, sel);
        if (!first[name]) problems.push(where + ': no ' + name);
        else if (!onScreen(first[name])) problems.push(where + ': the ' + name + ' is not on the first screen (' + Math.round(first[name].top) + '-' + Math.round(first[name].bottom) + ')');
      }
      // Each part has its own place: nothing covers the image, the slider, the
      // strip or the status line. In the short panel the strip is a rail at
      // the image's left and the title shares a row with the status line, so
      // only the image and the slider are held apart there.
      const apart = vh < 560 ? [['image', 'frame slider'], ['image', 'tool strip']] : [['image', 'frame slider'], ['image', 'tool strip'], ['image', 'status line'], ['tool strip', 'status line'], ['title row', 'tool strip']];
      for (const [a, b] of apart) {
        if (first[a] && first[b] && rectsOverlap(first[a], first[b])) problems.push(where + ': the ' + b + ' covers the ' + a);
      }
      const scroll = await pageScrolls(page);
      if (scroll.x || scroll.y) problems.push(where + ': the page scrolls ' + JSON.stringify(scroll.dims));
      if (first.image && first['frame slider']) notes.push(where + ': image ' + Math.round(first.image.top) + '-' + Math.round(first.image.bottom) + ', slider ' + Math.round(first['frame slider'].top) + '-' + Math.round(first['frame slider'].bottom));

      // A table row picked in the drawer.
      const fitZoom = (await statusLine(page)).zoom;
      await openTab(page, 'tracks');
      const rows = page.locator('#pane-tracks .tr[data-id]');
      const row = rows.nth(2);
      await row.scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);
      await row.click();
      await page.waitForTimeout(300);
      const picked = await page.evaluate(() => [...document.querySelectorAll('#pane-tracks .tr[aria-selected="true"]')].length);
      const pickedId = await page.evaluate(() => document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.dataset.id ?? null);
      const named = (id) => page.evaluate((i) => {
        const box = document.querySelector('.pick-box');
        const r = box && box.getClientRects().length ? box.getBoundingClientRect() : null;
        return { text: r ? (box.textContent || '').replace(/\s+/g, ' ').trim() : '', right: r ? r.right : null, top: r ? r.top : null, bottom: r ? r.bottom : null, ok: !!r && new RegExp('^Track ' + i + '\\b').test((box.textContent || '').trim()) };
      }, id);
      if (picked !== 1) problems.push(where + ': the row click selected ' + picked + ' rows, not one');
      let say = await named(pickedId);
      if (!say.ok) problems.push(where + ': after a row click the status line does not name the picked track ' + pickedId + ': "' + say.text + '"');
      const hostCorner = (r) => r.right !== null && r.right > vw - 100 && r.top < 40;
      if (say.ok && (say.right > vw + 0.5 || hostCorner(say))) problems.push(where + ': the picked track\'s box runs past the window or under the host\'s button (' + Math.round(say.right) + ' of ' + vw + ')');
      const after = {};
      for (const [name, sel] of [['status line', '.statusline'], ['image', '.stage'], ['frame slider', '.slider-row'], ['drawer', '.side']]) after[name] = await rect(page, sel);
      for (const name of ['status line', 'image', 'frame slider']) {
        if (!after[name]) problems.push(where + ': after a row click there is no ' + name);
        else if (!onScreen(after[name])) problems.push(where + ': after a row click the ' + name + ' is off screen (' + Math.round(after[name].top) + '-' + Math.round(after[name].bottom) + ')');
      }
      if (!after.drawer) problems.push(where + ': the drawer is not drawn with a tab open');
      else {
        // In the tall panel the drawer is a bottom sheet under the image; in
        // the short one it is a right sheet laid over the image (style.css),
        // so only the tall panel holds the two apart.
        if (vh >= 560 && after.image && rectsOverlap(after.image, after.drawer)) problems.push(where + ': the drawer covers the image\'s bottom ' + Math.round(after.image.bottom - after.drawer.top) + ' px');
        if (vh < 560 && say.ok && say.right > after.drawer.left + 0.5) problems.push(where + ': the drawer covers the picked track\'s box (' + Math.round(say.right) + ' > ' + Math.round(after.drawer.left) + ')');
        if (after['frame slider'] && rectsOverlap(after['frame slider'], after.drawer)) problems.push(where + ': the drawer covers the frame slider');
      }
      // The picked row is in its table's box and nothing covers it.
      const rowView = () => page.evaluate(() => {
        const r = document.querySelector('#pane-tracks .tr[aria-selected="true"]');
        const box = document.querySelector('#pane-tracks .tbl-scroll');
        if (!r || !box) return null;
        const a = r.getBoundingClientRect();
        const b = box.getBoundingClientRect();
        const hit = document.elementFromPoint(a.left + Math.min(40, a.width / 2), a.top + a.height / 2);
        return { top: a.top, bottom: a.bottom, boxTop: b.top, boxBottom: b.bottom, covered: !!hit && !r.contains(hit) ? (hit.className || hit.tagName).toString().slice(0, 30) : '' };
      });
      let rv = await rowView();
      if (!rv) problems.push(where + ': after a row click the selected row is not drawn');
      else if (rv.top < rv.boxTop - 1 || rv.bottom > rv.boxBottom + 1 || rv.covered) {
        problems.push(where + ': after a row click the selected row ' + pickedId + ' is out of its table\'s box or covered (' + Math.round(rv.top) + '-' + Math.round(rv.bottom) + ' in ' + Math.round(rv.boxTop) + '-' + Math.round(rv.boxBottom) + (rv.covered ? ', under ' + rv.covered : '') + ')');
      } else notes.push(where + ' after a row click: row ' + Math.round(rv.top) + '-' + Math.round(rv.bottom));
      // A second click on the picked row keeps it picked and named.
      await page.locator('#pane-tracks .tr[data-id="' + pickedId + '"]').first().click();
      await page.waitForTimeout(250);
      const againId = await page.evaluate(() => document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.dataset.id ?? null);
      say = await named(pickedId);
      if (againId !== pickedId || !say.ok) problems.push(where + ': a second click on row ' + pickedId + ' left selection ' + againId + ', status "' + say.text + '"');
      if (againId !== pickedId) await page.locator('#pane-tracks .tr[data-id="' + pickedId + '"]').first().click();
      // An armed Join keeps its prompt through the next row pick, and the
      // status line names the track now picked.
      const join = page.locator('.pick-box .pick-act[aria-label^="Join"]');
      if (!(await join.count()) || !(await join.isVisible())) problems.push(where + ': no Join button for the picked track');
      else {
        await join.click();
        await page.waitForTimeout(150);
        const second = page.locator('#pane-tracks .tr[data-id]').nth(4);
        await second.scrollIntoViewIfNeeded();
        await second.click();
        await page.waitForTimeout(250);
        const secondId = await page.evaluate(() => document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.dataset.id ?? null);
        const joinState = await page.evaluate(() => {
          const line = document.querySelector('.curate-say');
          const hint = line?.querySelector('.say-hint');
          const button = document.querySelector('.pick-box .pick-act[aria-label^="Join"] .txt');
          return { standing: !!line && line.classList.contains('standing'), prompt: (hint?.textContent || '').trim(), shown: !!hint && hint.getClientRects().length > 0, button: button?.textContent || '' };
        });
        say = await named(secondId);
        const suggestion = /^Join → (\d+)$/.exec(joinState.button);
        const promptOK = secondId !== pickedId
          ? suggestion?.[1] === secondId && joinState.prompt === 'j joins ' + secondId
          : /\bj\b/.test(joinState.prompt) && (suggestion
            ? joinState.prompt.startsWith('j joins ' + suggestion[1] + ' ·')
            : joinState.prompt.includes('no nearby track starts 1 to 3 frames later'));
        if (!joinState.standing || !joinState.shown || !promptOK || !say.ok) {
          problems.push(where + ': with a Join armed from track ' + pickedId + ', picking row ' + secondId + ' lost the join prompt or the picked track\'s name: ' + JSON.stringify({ joinState, say: say.text }));
        }
        await page.keyboard.press('Escape');
        await page.waitForTimeout(150);
        const stood = await page.evaluate(() => !!document.querySelector('.curate-say.standing'));
        if (stood) problems.push(where + ': Esc did not cancel the armed Join');
      }
      // ArrowDown walks the rows; every row it selects is in its table's box,
      // uncovered, with the image and the status line on screen.
      await page.evaluate(() => document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.focus({ preventScroll: true }));
      const rowIndex = () => page.evaluate(() => Number(document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.getAttribute('aria-rowindex') ?? NaN));
      for (let k = 0; k < 6; k++) {
        const fromIndex = await rowIndex();
        await page.keyboard.press('ArrowDown');
        await page.waitForTimeout(120);
        // Each press selects the next row, or this step checks nothing.
        const toIndex = await rowIndex();
        if (!(toIndex === fromIndex + 1)) { problems.push(where + ': ArrowDown ' + (k + 1) + ' moved the selection from row ' + fromIndex + ' to ' + toIndex + ', not to the next row'); break; }
        rv = await rowView();
        const off = [];
        if (!rv || rv.top < rv.boxTop - 1 || rv.bottom > rv.boxBottom + 1 || rv.covered) off.push('selected row' + (rv ? ' ' + Math.round(rv.top) + '-' + Math.round(rv.bottom) + ' in ' + Math.round(rv.boxTop) + '-' + Math.round(rv.boxBottom) + (rv.covered ? ' under ' + rv.covered : '') : ' not drawn'));
        for (const [name, sel] of [['image', '.stage'], ['status line', '.statusline']]) {
          const r = await rect(page, sel);
          if (!onScreen(r)) off.push(name + (r ? ' ' + Math.round(r.top) + '-' + Math.round(r.bottom) : ' not drawn'));
        }
        if (off.length) { problems.push(where + ': after ArrowDown ' + (k + 1) + ' off screen or covered: ' + off.join(', ')); break; }
        if (k === 5) notes.push(where + ' after 6 ArrowDown: row ' + Math.round(rv.top) + '-' + Math.round(rv.bottom));
      }
      // A track clicked on the image is the one the status line names (it
      // kept naming the previous pick once). The drawer is closed first; the
      // track is one other than the picked one with a point on this frame,
      // found on screen from the image's geometry.
      await closeDrawer(page);
      await page.waitForTimeout(400);
      const closedZoom = (await statusLine(page)).zoom;
      if (!fitZoom || closedZoom !== fitZoom) problems.push(where + ': closing the drawer after picking rows did not restore fit (' + closedZoom + ' instead of ' + fitZoom + ')');
      const before = await page.evaluate(() => document.querySelector('#pane-tracks .tr[aria-selected="true"]')?.dataset.id ?? null);
      const box = await page.locator('.stage canvas.image').boundingBox();
      let hit = null;
      for (let y = box.y + 12; !hit && y < box.y + box.height - 12; y += 12) {
        for (let x = box.x + 12; !hit && x < box.x + box.width - 12; x += 12) {
          await page.mouse.move(x, y);
          const hover = await page.evaluate(() => { const h = document.querySelector('.hover-id'); return h && !h.hidden ? h.textContent : null; });
          const m = hover && /Track (\d+)/.exec(hover);
          if (m && m[1] !== before) hit = { x, y, id: m[1] };
        }
      }
      if (!hit) problems.push(where + ': no other track under the pointer on the image, so the image pick was not checked');
      else {
        await page.mouse.click(hit.x, hit.y);
        await page.waitForTimeout(250);
        say = await named(hit.id);
        if (!say.ok) problems.push(where + ': after clicking track ' + hit.id + ' on the image (track ' + before + ' picked before), the status line says "' + say.text + '"');
        else notes.push(where + ' image pick: "' + say.text.slice(0, 40) + '"');
      }
      await openTab(page, 'summary');
      await openSections(page);
      await checkStats(page, vw);
    } finally {
      await browser.close();
    }
  }
  return problems.length ? problems : { ok: notes.join('; ') };
}

/* ── 3 one way out ─────────────────────────────────────────── */

// The title row's File menu holds every export. Each row has a Save and a Copy
// whose names say what they write. File > More holds the curation log.
// "Marked" says what a mark is, but
// a mark is now made with Cmd/Ctrl-click: the key x became Reject, so the
// old "x" clause of the gloss is dropped, not weakened (click and "not a
// verdict" both stay). A blocked save, and a Copy the clipboard refuses, open
// the text in place, selected.
async function itemExportRoute() {
  const problems = [];
  const notes = [];
  {
    const { browser, page } = await openPage(832, 788);
    try {
      const file = page.locator('.hdr button.file-btn');
      const exportish = await page.evaluate(() => [...document.querySelectorAll('button')]
        .filter((b) => b.getClientRects().length && b.getAttribute('role') !== 'tab' && /^\s*Export\b/i.test((b.textContent || '') + ' ' + (b.getAttribute('aria-label') || '')))
        .map((b) => b.textContent.trim()));
      if ((await file.count()) !== 1) problems.push('the title row has ' + (await file.count()) + ' File controls');
      else {
        await file.click();
        await page.waitForTimeout(300);
        const state = await page.evaluate(() => {
          const btn = document.querySelector('.hdr button.file-btn');
          const menu = document.querySelector('.file-pop');
          const r = menu ? menu.getBoundingClientRect() : null;
          return {
            expanded: btn ? btn.getAttribute('aria-expanded') : null,
            open: !!menu && !menu.hidden && menu.getClientRects().length > 0,
            inWindow: !!r && r.left >= 0 && r.top >= 0 && r.right <= innerWidth + 0.5 && r.bottom <= innerHeight + 0.5,
            rect: r ? [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)] : null,
          };
        });
        if (state.expanded !== 'true' || !state.open) problems.push('the title row\'s File did not open its menu: ' + JSON.stringify(state));
        if (!state.inWindow) problems.push('832 x 788: the File menu runs past the window ' + JSON.stringify(state.rect));
        // Every enabled Save and Copy names what it writes: "Save track table
        // (name.csv)", not a bare "Save".
        const rows = await page.evaluate(() => [...document.querySelectorAll('.file-pop .xrow[data-export]')].map((row) => ({
          id: row.getAttribute('data-export'),
          buttons: [...row.querySelectorAll('button')].filter((b) => !b.disabled).map((b) => ({
            text: (b.textContent || '').trim(), name: b.getAttribute('aria-label') || '',
          })),
        })));
        const vague = rows.flatMap((r) => r.buttons.filter((b) => !(new RegExp('^' + b.text + ' .+\\(.+\\.(csv|json|png)\\)$')).test(b.name)).map((b) => r.id + ': "' + b.name + '"'));
        const withSave = rows.filter((r) => r.buttons.some((b) => b.text === 'Save'));
        if (!withSave.length) problems.push('the File menu has no enabled Save row');
        if (vague.length) problems.push('File rows whose Save or Copy is not named for the file it writes: ' + vague.slice(0, 3).join('; '));
        notes.push('File menu on screen with ' + withSave.length + ' Save rows, each named for its file');
      }
      if (exportish.length) problems.push('a control is still named Export: ' + JSON.stringify(exportish));
      await closePopover(page);
      // "Marked" says what a mark is: in the File menu's table scope, and on
      // the Layers toggle that shows only marked tracks.
      await openLayers(page);
      const marks = await page.evaluate(() => {
        const only = [...document.querySelectorAll('.layers-pop button.tog')].find((b) => /Only marked/.test(b.textContent));
        const option = document.querySelector('.file-pop .file-scope option[value="marked"]');
        return { scope: option ? option.title || '' : null, only: only ? only.title || '' : null };
      });
      const explains = (t) => typeof t === 'string' && /click/i.test(t) && /verdict/i.test(t);
      if (!explains(marks.scope)) problems.push('the File menu\'s "Marked" does not say what a mark is: ' + JSON.stringify(marks.scope));
      if (!explains(marks.only)) problems.push('"Only marked" does not say what a mark is: ' + JSON.stringify(marks.only));
      notes.push('no Export control; "Marked" says what a mark is');
    } finally {
      await browser.close();
    }
  }
  {
    // Framed and sandboxed without allow-downloads, as Claude Science shows it.
    const browser = await chromium.launch({ args: ['--single-process'] });
    try {
      const page = await browser.newPage({ viewport: { width: 900, height: 860 } });
      let downloaded = false;
      page.on('download', () => { downloaded = true; });
      const framedUrl = 'https://mtrack.invalid/controls-check.html';
      await page.route(framedUrl, (route) => route.fulfill({ contentType: 'text/html; charset=utf-8', body: readFileSync(file, 'utf8') }));
      await page.setContent(`<iframe sandbox="allow-scripts" src="${framedUrl}" style="width:832px;height:788px;border:0"></iframe>`, { waitUntil: 'load' });
      await page.waitForTimeout(1500);
      const frame = page.frames().find((f) => f !== page.mainFrame());
      if (!frame) return ['the sandboxed frame never loaded'];
      // An opaque-origin frame mounts view-only; the connector passes the
      // verified identity across the bridge, as here.
      await frame.evaluate(() => {
        const data = document.getElementById('mtrack-bundle');
        window.mtrackViewer.update(JSON.parse(data.textContent), null, { identityVerified: true });
      });
      await page.waitForTimeout(500);
      const probeCopyRoute = () => frame.evaluate(() => {
        const handoff = document.querySelector('.handoff');
        const row = document.querySelector('.xrow[data-export="tracks"]');
        const text = document.querySelector('.handoff-text');
        const first = handoff ? handoff.querySelector('.handoff-bar button') : null;
        const r = handoff ? handoff.getBoundingClientRect() : null;
        const stage = document.querySelector('.stage-box').getBoundingClientRect();
        return {
          shown: !!handoff && !handoff.hidden && handoff.getClientRects().length > 0,
          underRow: !!handoff && handoff.previousElementSibling === row,
          overImage: !!r && r.width > 0 && r.height > 0 && r.top >= stage.top && r.bottom <= stage.bottom
            && r.left >= stage.left && r.right <= stage.right && row.closest('.file-pop').hidden,
          first: first ? first.textContent.trim() : '',
          focused: document.activeElement === text,
          selected: !!text && text.value.length > 0 && text.selectionStart === 0 && text.selectionEnd === text.value.length,
          onScreen: !!r && r.top >= 0 && r.top < innerHeight && r.bottom > 0,
        };
      });
      const check = (what, h, fromSave) => {
        if (!h.shown) problems.push(what + ': offered no copy route that can be seen');
        else {
          if (fromSave && !h.underRow) problems.push(what + ': the copy route did not open under the row that asked for it');
          if (!fromSave && !h.overImage) problems.push(what + ': the copy route did not open over the image with File closed');
          if (h.first !== 'Copy') problems.push(what + ': Copy is not the first control of the copy route (' + JSON.stringify(h.first) + ')');
          if (!h.focused || !h.selected) problems.push(what + ': the text is not focused and selected for Cmd/Ctrl+C (focused ' + h.focused + ', selected ' + h.selected + ')');
          if (!h.onScreen) problems.push(what + ': the copy route opened off screen');
        }
      };
      const tracks = await fileRow(frame, 'tracks');
      await tracks.save.click();
      await page.waitForTimeout(700);
      if (downloaded) problems.push('framed: a download arrived, so this case tests nothing');
      check('framed, a blocked Save', await probeCopyRoute(), true);
      notes.push('framed blocked Save: copy route under its row, Copy first, text selected');
      // The row's Copy, where the sandbox refuses the clipboard, opens the
      // handoff over the image, with the text selected.
      const again = await fileRow(frame, 'tracks');
      await frame.evaluate(() => document.querySelector('.handoff .handoff-bar button:last-child')?.click());
      await page.waitForTimeout(200);
      await again.copy.click();
      await page.waitForTimeout(700);
      check('framed, a Copy the clipboard refuses', await probeCopyRoute());
      notes.push('framed refused Copy: checked');
    } finally {
      await browser.close();
    }
  }
  return problems.length ? problems : { ok: notes.join('; ') };
}

/* ── 4 frame wording ───────────────────────────────────────── */

async function itemFrames() {
  const problems = [];
  const { browser, page, errors } = await openPage(1440, 900);
  try {
    // The frame count is in the title row's tooltip (the facts sentence), the
    // counter is on the frame slider's row, and the counter's own tooltip
    // names its range and says that Fiji counts from 1.
    const read = () => page.evaluate(() => {
      const btn = document.querySelector('.slider-row .counter-btn');
      return {
        facts: (document.querySelector('.hdr h1')?.title || '').split('\n').slice(1).join(' '),
        counter: (btn?.textContent || '').replace(/\s+/g, ' ').trim(),
        buttonTitle: btn?.title || '',
        spanTitle: btn?.querySelector('.counter')?.title || '',
      };
    });
    const first = await read();
    const frameOrder = await page.evaluate(() => ['.play', '.counter-btn', '.scrub'].map((sel) => {
      const r = document.querySelector('.slider-row ' + sel)?.getBoundingClientRect();
      return r && { left: r.left, right: r.right };
    }));
    if (!frameOrder.every(Boolean) || frameOrder[0].right > frameOrder[1].left || frameOrder[1].right > frameOrder[2].left) {
      problems.push('the frame controls are not in Play, counter, slider order: ' + JSON.stringify(frameOrder));
    }
    const n = Number((first.facts.match(/^(\d+) frames?/) || [])[1]);
    const m = first.counter.match(/^(\d+) \/ (\d+) · /);
    const tip = first.buttonTitle.match(/^Frames 0 to (\d+) \((\d+) frames?\); Fiji counts from 1\b/);
    if (!n) problems.push('the title row\'s tooltip states no frame count: ' + JSON.stringify(first.facts));
    if (!m) problems.push('the counter does not say the range it counts in ("19 / 119 · 38.0 s"): ' + JSON.stringify(first.counter));
    else if (Number(m[2]) !== n - 1) problems.push('the counter\'s range 0–' + m[2] + ' disagrees with "' + n + ' frames"');
    if (!tip) problems.push('the counter\'s tooltip does not say "Frames 0 to N (N+1 frames); Fiji counts from 1": ' + JSON.stringify(first.buttonTitle));
    else if (Number(tip[1]) !== n - 1 || Number(tip[2]) !== n) {
      problems.push('the counter\'s tooltip range (0 to ' + tip[1] + ', ' + tip[2] + ' frames) disagrees with "' + n + ' frames"');
    }
    // Frames count from 0 on screen: the first frame reads 0, the last n - 1.
    for (const f of [0, n - 1]) {
      await seek(page, f);
      const c = parseCounter((await counter(page)).text);
      if (!c || c.frame !== f || c.last !== n - 1) problems.push('at frame ' + f + ' the counter reads ' + JSON.stringify(c) + ', not ' + f + ' / ' + (n - 1));
    }

    // A run that read source frames 20-139 of a 160-frame movie.
    await page.evaluate(() => {
      const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
      const count = bundle.movie ? bundle.movie.n_frames : bundle.result.source.n_frames;
      bundle.result.params.load = {
        channel: 0,
        frame_range: [20, 20 + count, null],
        source_n_frames: count + 40,
        source_frame_indices: Array.from({ length: count }, (_, i) => 20 + i),
      };
      window.mtrackViewer.update(bundle, null, { identityVerified: true });
    });
    await page.waitForTimeout(800);
    const windowed = await read();
    const want = 'source 20–' + (20 + n - 1) + ' of ' + (n + 40);
    if (!windowed.facts.includes(want)) problems.push('a windowed run does not name its source frames ("' + want + '") in the title row\'s tooltip: ' + JSON.stringify(windowed.facts));
    // The counter keeps counting the tracked frames from 0 and also names the
    // movie's frame, the number a mark's text carries; its tooltip says so,
    // with Fiji's number.
    const mw = windowed.counter.match(/^(\d+) \/ (\d+) · movie frame (\d+)$/);
    if (!mw || Number(mw[2]) !== n - 1) problems.push('the windowed counter changed its range: ' + JSON.stringify(windowed.counter));
    else {
      if (Number(mw[3]) !== 20 + Number(mw[1])) problems.push('the windowed counter names movie frame ' + mw[3] + ' at frame ' + mw[1] + ', not ' + (20 + Number(mw[1])));
      const spanWant = 'is the movie\'s frame ' + mw[3] + ' (Fiji ' + (Number(mw[3]) + 1) + ')';
      if (!windowed.spanTitle.includes(spanWant)) {
        problems.push('the windowed counter\'s tooltip does not name the movie frame with Fiji\'s number ("' + spanWant + '"): ' + JSON.stringify(windowed.spanTitle));
      }
    }
    if (errors.length) problems.push('page errors: ' + errors.join(' | '));
    return problems.length ? problems : { ok: JSON.stringify(first.counter) + ' under "' + n + ' frames", tooltip "Frames 0 to ' + (n - 1) + '"; windowed: "' + want + '", counter "' + windowed.counter + '"' };
  } finally {
    await browser.close();
  }
}

/* ── 5 pixel readout ───────────────────────────────────────── */

async function itemReadout() {
  const problems = [];
  const { browser, page } = await openPage(1440, 900);
  try {
    if (!(await page.$('.px-readout'))) return ['no pixel readout (.px-readout)'];
    // Contrast is in the Layers popover, which does not move the stage; it is
    // opened later by keyboard so the pointer stays on the movie.
    const contrastOpen = (await page.locator('#mtrack-contrast').count()) > 0;
    const geo = await page.evaluate(() => {
      // Where the image sits, found from the pixels: the first non-matte
      // pixel along the stage's middle row and middle column.
      const c = document.querySelector('.stage canvas.image');
      const ctx = c.getContext('2d');
      const row = ctx.getImageData(0, Math.floor(c.height / 2), c.width, 1).data;
      const col = ctx.getImageData(Math.floor(c.width / 2), 0, 1, c.height).data;
      const matte = [row[0], row[1], row[2]];
      const differs = (d, i) => Math.abs(d[i] - matte[0]) + Math.abs(d[i + 1] - matte[1]) + Math.abs(d[i + 2] - matte[2]) > 6;
      const scan = (d, n, fromEnd) => {
        for (let k = 0; k < n; k++) {
          const i = (fromEnd ? n - 1 - k : k) * 4;
          if (differs(d, i)) return fromEnd ? n - 1 - k : k;
        }
        return -1;
      };
      const b = c.getBoundingClientRect();
      const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
      return {
        left: b.left + scan(row, c.width, false), right: b.left + scan(row, c.width, true) + 1,
        top: b.top + scan(col, c.height, false), bottom: b.top + scan(col, c.height, true) + 1,
        width: bundle.result.source.width_px, height: bundle.result.source.height_px,
        contrast: bundle.movie ? bundle.movie.contrast : null,
      };
    });
    const sx = (geo.right - geo.left) / geo.width;
    const sy = (geo.bottom - geo.top) / geo.height;
    const readout = () => page.evaluate(() => document.querySelector('.px-readout').textContent);
    const at = (y, x) => [geo.left + (x + 0.5) * sx, geo.top + (y + 0.5) * sy];
    const seen = [];
    for (const [y, x] of [[40, Math.min(300, geo.width - 5)], [Math.min(300, geo.height - 5), 40]]) {
      const [px, py] = at(y, x);
      await page.mouse.move(px, py);
      await page.waitForTimeout(120);
      const text = await readout();
      seen.push(text);
      // x first, then y, as Fiji says them ("x 300  y 40 · value ≈112").
      const m = text.match(/^x (\d+)\s+y (\d+)/);
      if (!m || Math.abs(Number(m[2]) - y) > 1 || Math.abs(Number(m[1]) - x) > 1) {
        problems.push('pointer on pixel y=' + y + ', x=' + x + ' read ' + JSON.stringify(text));
      }
    }
    // Zoomed far in, one pixel is a block of screen pixels and the drawn
    // level is the sheet's own (no smoothing): the value must be that level
    // mapped back through the build's contrast.
    await page.mouse.move(geo.left + (geo.right - geo.left) / 2, geo.top + (geo.bottom - geo.top) / 2);
    for (let i = 0; i < 6; i++) await page.keyboard.press('+');
    await page.waitForTimeout(300);
    const c = geo.contrast;
    const sigFmt = (v) => {
      const a = Math.abs(v);
      if (v === 0) return '0';
      return v.toFixed(Math.min(Math.max(0, 2 - Math.floor(Math.log10(a))), 6));
    };
    const expectText = (lvl) => {
      const u = c.invert ? 255 - lvl : lvl;
      if (u <= 0) return '≤' + sigFmt(c.lo);
      if (u >= 255) return '≥' + sigFmt(c.hi);
      return '≈' + sigFmt(c.lo + (u + 0.5) * (c.hi - c.lo) / 255);
    };
    let checkedValue = null;
    const center = await rect(page, '.stage');
    // Up to 30 points on a short diagonal walk: whether a fixed point lands
    // two pixels inside a zoomed block depends on where the blocks fall, which
    // moves with the stage's size.
    for (let k = 0; k < 30 && checkedValue === null; k++) {
      const px = Math.round(center.left + (center.right - center.left) / 2) + 3 * k;
      const py = Math.round(center.top + (center.bottom - center.top) / 2) + 2 * k;
      await page.mouse.move(px, py);
      await page.waitForTimeout(150);
      const lv = await page.evaluate(([x, y]) => {
        const cv = document.querySelector('.stage canvas.image');
        const b = cv.getBoundingClientRect();
        const ctx = cv.getContext('2d');
        const get = (dx, dy) => { const d = ctx.getImageData(Math.floor(x - b.left + dx), Math.floor(y - b.top + dy), 1, 1).data; return Math.round(0.299 * d[0] + 0.587 * d[1] + 0.114 * d[2]); };
        const v = get(0, 0);
        return [get(-2, 0), get(2, 0), get(0, -2), get(0, 2)].every((w) => w === v) ? v : null;
      }, [px, py]);
      if (lv === null) continue;
      const text = await readout();
      const value = (text.match(/value (\S+)$/) || [])[1];
      checkedValue = { lv, value, want: expectText(lv) };
      if (value !== checkedValue.want) problems.push('value under the pointer: level ' + lv + ' should read ' + checkedValue.want + ', read ' + JSON.stringify(text));
      // The display contrast must not reach the readout.
      if (contrastOpen) {
        await page.locator('.toolstrip button[aria-label="Layers"]').focus();
        await page.keyboard.press('Enter');
        const invert = page.getByRole('button', { name: 'Invert' });
        await invert.focus();
        await page.keyboard.press('Space');
        await page.waitForTimeout(200);
        const after = await readout();
        await page.keyboard.press('Escape');
        if (after !== text) problems.push('Invert changed the pixel readout: ' + JSON.stringify(text) + ' → ' + JSON.stringify(after));
      }
    }
    if (checkedValue === null) problems.push('found no uniform zoomed pixel block to check the value against');
    const strip = await rect(page, '.px-readout');
    const stage = await rect(page, '.stage');
    if (!strip) problems.push('the readout is not shown');
    else if (rectsOverlap(strip, stage)) problems.push('the readout covers the movie');
    await page.mouse.move(5, 5);
    await page.waitForTimeout(120);
    if ((await readout()) !== '') problems.push('the readout stays after the pointer leaves the movie');
    return problems.length ? problems : { ok: seen.join(' | ') + '; level ' + checkedValue.lv + ' reads ' + checkedValue.value + '; beside the movie; Invert leaves it alone' };
  } finally {
    await browser.close();
  }
}

/* ── 6 the title row and the text floor ───────────────────── */

// The title row shows the file name with an ellipsis when needed, its facts
// in its tooltip, the growth rate and its trust word. Check the
// 13 px text floor, a long title on one line beside the buttons with the whole
// name one hover away, and the calibration printed in three significant
// digits. New: the title row is one row high.

/** Every visible text node smaller than 13 px, as "text (size px)". */
async function smallText(page) {
  return page.evaluate(() => {
    const small = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let t = walker.nextNode(); t; t = walker.nextNode()) {
      if (!t.textContent.trim()) continue;
      const el = t.parentElement;
      if (!el || !el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') continue;
      const size = parseFloat(getComputedStyle(el).fontSize);
      if (size < 13) small.push(t.textContent.trim().slice(0, 30) + ' (' + size + ' px)');
    }
    return small;
  });
}

async function itemHeader() {
  const problems = [];
  const notes = [];
  for (const width of [1440, 420]) {
    const { browser, page } = await openPage(width, 900);
    try {
      const h = await page.evaluate(() => {
        const hdr = document.querySelector('.hdr');
        const h1 = hdr && hdr.querySelector('h1');
        return {
          found: !!h1 && !!(h1.textContent || '').trim(),
          rows: hdr ? Math.round(hdr.getBoundingClientRect().height) : 0,
          growth: !!document.querySelector('.hdr .growth-chip'),
        };
      });
      if (!h.found) problems.push(width + ' px: the title row shows no file name (.hdr h1)');
      if (!h.growth) problems.push(width + ' px: the title row shows no growth rate (.hdr .growth-chip)');
      const small = await smallText(page);
      if (small.length) problems.push(width + ' px: text under 13 px: ' + small.slice(0, 4).join('; '));
      notes.push(width + ' px: no text under 13 px');
    } finally {
      await browser.close();
    }
  }
  // The same floor with the drawer open on each tab, and with the Layers
  // popover and the File menu open, at the design size (660 x 725).
  {
    const { browser, page } = await openPage(660, 725);
    try {
      for (const tab of ['tracks', 'marks', 'summary']) {
        await openTab(page, tab);
        if (tab === 'summary') await openSections(page);
        const small = await smallText(page);
        if (small.length) problems.push('660 x 725, drawer open on ' + tab + ': text under 13 px: ' + small.slice(0, 4).join('; '));
      }
      await closeDrawer(page);
      await openLayers(page);
      const layers = await smallText(page);
      if (layers.length) problems.push('660 x 725, Layers open: text under 13 px: ' + layers.slice(0, 4).join('; '));
      await closePopover(page);
      await openFile(page);
      const fileText = await smallText(page);
      if (fileText.length) problems.push('660 x 725, File menu open: text under 13 px: ' + fileText.slice(0, 4).join('; '));
      notes.push('660 x 725: none under 13 px in the drawer tabs, Layers or File');
    } finally {
      await browser.close();
    }
  }
  // The title stays one line beside the buttons, as in the app's 735 px pane;
  // the whole name is one hover away (the first line of the tooltip), cut
  // by an ellipsis, with the facts on the lines after it.
  const long = 'DMSO_220412_cell0004_after_long_file_name_from_the_microscope — EB3 tracks';
  for (const width of [1440, 832, 735]) {
    const { browser, page } = await openPage(width, 788);
    try {
      const t = await page.evaluate((name) => {
        const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
        window.mtrackViewer.update(bundle, name);
        const hdr = document.querySelector('.hdr');
        const h1 = document.querySelector('.hdr h1');
        const chip = document.querySelector('.hdr .growth-chip');
        const lh = parseFloat(getComputedStyle(h1).lineHeight);
        const hr = hdr.getBoundingClientRect();
        const cr = chip ? chip.getBoundingClientRect() : null;
        return {
          lines: Math.round(h1.getBoundingClientRect().height / lh), title: h1.title,
          overflow: getComputedStyle(h1).textOverflow, cut: h1.scrollWidth > h1.clientWidth,
          rowHeight: Math.round(hr.height), chipInRow: !!cr && cr.top >= hr.top - 1 && cr.bottom <= hr.bottom + 1,
          buttonsInWindow: [...hdr.querySelectorAll('button')].every((b) => b.getBoundingClientRect().right <= innerWidth + 0.5),
        };
      }, long);
      const [name, ...facts] = t.title.split('\n');
      if (t.lines !== 1) problems.push(width + ' px: a long title takes ' + t.lines + ' lines');
      if (name !== long) problems.push(width + ' px: the tooltip does not start with the whole name: ' + JSON.stringify(name));
      if (t.overflow !== 'ellipsis') problems.push(width + ' px: a long title is not cut with an ellipsis (text-overflow ' + t.overflow + ')');
      if (!/^\d+ frames? · \d+ × \d+ px/.test(facts.join(' '))) problems.push(width + ' px: the tooltip carries no facts after the name: ' + JSON.stringify(facts.join(' ')));
      if (t.rowHeight > 40) problems.push(width + ' px: the title row is ' + t.rowHeight + ' px high (one 32 px row, plus a line for a warning)');
      if (!t.chipInRow) problems.push(width + ' px: the growth rate is not on the title row');
      if (!t.buttonsInWindow) problems.push(width + ' px: a title-row button runs past the window');
      // Calibration as the other pages print it: three significant digits, no trailing zeros.
      for (const unit of ['µm/px', 's/frame']) {
        const m = facts.join(' ').match(new RegExp('([0-9.]+) ' + unit));
        if (m && (/\.\d*0$/.test(m[1]) || m[1].replace(/^0\.0*|\./g, '').length > 3)) {
          problems.push(width + ' px: the title row prints "' + m[0] + '", not three significant digits without trailing zeros');
        }
      }
      notes.push(width + ' px: long title on one line, cut, whole name and facts in the tooltip');
    } finally {
      await browser.close();
    }
  }
  return problems.length ? problems : { ok: notes.join('; ') };
}

/* ── 7 the panel at the host's sizes ───────────── */

// At 660 x 725, 796 x 860, 523 x 860 and 604 x 429 the page
// does not scroll, the image and its tools are on screen, the image is at
// least 65 % of the height at 660 x 725 with the drawer closed, and the status
// line's content fits its box (in the short panel it also ends 104 px short of
// the right edge, where the host puts its own button), with and without a
// picked track. The title and transport controls clear the host's overlays.
async function itemPanelSizes() {
  const problems = [];
  const notes = [];
  for (const [w, h] of [[660, 725], [796, 860], [523, 860], [604, 429]]) {
    const { browser, page, errors } = await openPage(w, h);
    const at = w + ' x ' + h;
    try {
      // Use the kymograph copy icon.
      const fijiIcon = page.locator('[data-mt-fiji] svg path');
      if (!await fijiIcon.isVisible() || await fijiIcon.getAttribute('d') !== 'M6 6h9v9H6zM12 6V3H3v9h3') {
        problems.push(at + ': Fiji does not show the shared copy icon');
      }
      for (const state of ['nothing picked', 'a track picked']) {
        if (state === 'a track picked') {
          await openTab(page, 'tracks');
          await page.locator('div.tr[data-id]').first().click();
          await page.waitForTimeout(250);
          await closeDrawer(page);
          await page.waitForTimeout(300);
        }
        const sc = await pageScrolls(page);
        if (sc.x || sc.y) problems.push(at + ' (' + state + '): the page scrolls ' + JSON.stringify(sc.dims));
        const m = await page.evaluate(() => {
          const r = (sel) => { const e = document.querySelector(sel); if (!e) return null; const b = e.getBoundingClientRect(); return { l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height }; };
          const line = document.querySelector('.statusline');
          const box = line.getBoundingClientRect();
          const saySelector = innerHeight < 560 ? '#mtrack-app > .curate-say' : '#mtrack-app > .statusline > .curate-say';
          const cells = ['.statusline .px-readout', '.statusline .zoom-readout', saySelector, '.pick-box']
            .map((sel) => ({ sel, el: document.querySelector(sel) }))
            .filter((c) => c.el && c.el.getClientRects().length);
          // In the short panel a picked track's box floats on the image's
          // corner instead of sitting in the status line; it is held to the
          // window and the host's corner (top right 100 x 40) instead.
          const inLine = cells.filter((c) => line.contains(c.el));
          const floating = cells.filter((c) => !line.contains(c.el)).map(({ sel, el }) => {
            const b = el.getBoundingClientRect();
            return { sel, top: b.top, right: b.right, left: b.left };
          })
            .filter((b) => b.right > innerWidth + 0.5 || (b.right > innerWidth - 100 && b.top < 40));
          const over = inLine.map((c) => ({ sel: c.sel, right: c.el.getBoundingClientRect().right, left: c.el.getBoundingClientRect().left }))
            .filter((c) => c.right > box.right + 0.5 || c.left < box.left - 0.5)
            .concat(floating);
          const contentRight = Math.max(...inLine.map((c) => c.el.getBoundingClientRect().right));
          const outsideInset = (sel, inset) => [...document.querySelectorAll(sel)]
            .filter((e) => e.getClientRects().length && e.getBoundingClientRect().right > innerWidth - inset + 0.5)
            .map((e) => e.getAttribute('aria-label') || e.textContent);
          const coveredTitle = outsideInset('.hdr button', 100);
          // The slider extends under the notice, with its left end still
          // reachable. Play and the counter must clear the notice entirely.
          const coveredTransport = outsideInset('.slider-row button, .slider-row .goto', 360);
          return { contentRight, stage: r('.stage'), strip: r('.toolstrip'), line: r('.statusline'), slider: r('.slider-row'), over,
            coveredTitle, coveredTransport, vw: innerWidth, vh: innerHeight, lineScroll: [line.scrollWidth, line.clientWidth] };
        });
        if (!m.stage || !m.strip) { problems.push(at + ': no image or no tool strip'); continue; }
        if (m.stage.r > m.vw + 0.5 || m.stage.b > m.vh + 0.5 || m.strip.r > m.vw + 0.5 || m.strip.b > m.vh + 0.5) problems.push(at + ' (' + state + '): the image or the tool strip runs past the window ' + JSON.stringify({ stage: m.stage, strip: m.strip }));
        if (m.over.length) problems.push(at + ' (' + state + '): the status line\'s content runs past its box: ' + JSON.stringify(m.over));
        if (m.lineScroll[0] > m.lineScroll[1] + 1) problems.push(at + ' (' + state + '): the status line scrolls (' + m.lineScroll.join(' > ') + ')');
        if (m.coveredTitle.length) problems.push(at + ' (' + state + '): the host Comment button can cover ' + m.coveredTitle.join(', '));
        if (m.coveredTransport.length) problems.push(at + ' (' + state + '): the host notice can cover ' + m.coveredTransport.join(', '));
        if (h < 560 && m.vw - m.contentRight < 104 - 0.5) problems.push(at + ' (' + state + '): in the short panel the status line\'s content ends ' + Math.round(m.vw - m.contentRight) + ' px short of the right edge; want 104 or more (the host\'s button)');
        if (w === 660 && h === 725 && state === 'nothing picked' && m.stage.h / m.vh < 0.65) problems.push(at + ': the image is ' + Math.round(100 * m.stage.h / m.vh) + ' % of the height with the drawer closed (want 65 % or more)');
        if (state === 'nothing picked') notes.push(at + ' image ' + Math.round(100 * m.stage.h / m.vh) + ' %');
      }
      const lastFrame = Number(await page.locator('.scrub').getAttribute('max'));
      await seek(page, 0);
      const firstSlider = await rect(page, '.scrub');
      await seek(page, lastFrame);
      const lastSlider = await rect(page, '.scrub');
      if (Math.abs(firstSlider.left - lastSlider.left) > 0.5) problems.push(at + ': the frame counter shifts the slider as it grows');
      // Play and the counter clear the host notice (checked above). The slider
      // starts one flex gap after them, so its left end stays reachable, and
      // runs under the notice to the right gutter.
      const lead = await page.evaluate(() => {
        const scrub = document.querySelector('.scrub');
        const row = scrub.closest('.slider-row');
        let right = 0;
        for (const e of row.children) {
          if (e.contains(scrub)) break;
          const b = e.getBoundingClientRect();
          if (b.width) right = Math.max(right, b.right);
        }
        return { right, gap: parseFloat(getComputedStyle(row).columnGap) || 0 };
      });
      if (lastSlider.right < w - 16) {
        problems.push(at + ': the slider ends at ' + Math.round(lastSlider.right) + ' px; it must reach the right gutter at ' + (w - 16) + ' px');
      }
      if (lastSlider.left < lead.right - 0.5 || lastSlider.left > lead.right + lead.gap + 0.5) {
        problems.push(at + ': the slider starts at ' + lastSlider.left.toFixed(1) + ' px; it must start ' + lead.gap + ' px after the controls before it, which end at ' + lead.right.toFixed(1) + ' px');
      }
      const legend = await page.locator('.counter').innerText();
      if (!/^\d+ \/ \d+ · \d+\.\d s$/.test(legend)) problems.push(at + ': the frame and time must fit on one line: ' + JSON.stringify(legend));
      await page.locator('.counter-btn').click();
      const goto = await rect(page, '.slider-row .goto');
      if (!goto || goto.right > w - 360 + 0.5) problems.push(at + ': the host notice can cover the frame entry field');
      if (lastFrame >= 12) {
        await page.locator('.slider-row .goto').fill('2');
        await page.keyboard.press('Enter');
        const slider = page.getByRole('slider', { name: 'Frame', exact: true });
        if (await slider.inputValue() !== '2') problems.push(at + ': typing a frame did not move the slider');
        await slider.focus();
        await page.keyboard.press('Shift+ArrowRight');
        if (await slider.inputValue() !== '12') problems.push(at + ': Shift+Right on the slider did not step 10 frames');
        await page.keyboard.press('Shift+ArrowLeft');
        if (await slider.inputValue() !== '2') problems.push(at + ': Shift+Left on the slider did not step 10 frames');
        await page.locator('.counter-btn').click();
      }
      await page.keyboard.press('Escape');
      await page.locator('.slider-row .play').click({ button: 'right' });
      const options = await rect(page, '.play-pop');
      if (!options || rectsOverlap(options, { left: w - 360, right: w, top: h - 110, bottom: h })) {
        problems.push(at + ': playback options overlap the host notice');
      }
      await closePopover(page);
      const saySelector = h < 560 ? '#mtrack-app > .curate-say' : '#mtrack-app > .statusline > .curate-say';
      await page.keyboard.press('ControlOrMeta+Shift+z');
      const reply = await page.evaluate((sel) => {
        const text = document.querySelector(sel + ' .say-text');
        if (!text?.getClientRects().length) return null;
        const bounds = text.getBoundingClientRect();
        return { text: text.innerText, left: bounds.left, right: bounds.right, top: bounds.top, bottom: bounds.bottom };
      }, saySelector);
      if (reply?.text !== 'Nothing to redo.') problems.push(at + ': no visible redo reply at ' + saySelector);
      else {
        const box = await rect(page, h < 560 ? '.stage' : '.statusline');
        const right = h < 560 ? w - 104 : box.right;
        if (reply.left < box.left || reply.right > right + 0.5 || reply.top < box.top || reply.bottom > box.bottom + 0.5) {
          problems.push(at + ': the redo reply lies outside its space: ' + JSON.stringify(reply));
        }
      }
      if (errors.length) problems.push(at + ': page errors: ' + errors.join(' | '));
    } finally {
      await browser.close();
    }
  }
  return problems.length ? problems : { ok: 'no scroll, controls clear the host overlays, status line fits (' + notes.join('; ') + ')' };
}

const items = [
  ['1 contrast', itemContrast],
  ['2 narrow widths', itemNarrow],
  ['3 one way out', itemExportRoute],
  ['4 frame wording', itemFrames],
  ['5 pixel readout', itemReadout],
  ['6 header', itemHeader],
  ['7 panel sizes', itemPanelSizes],
];
let failures = 0;
let ran = 0;
for (const [name, run] of items) {
  if (only && !only.has(name.split(' ')[0])) continue;
  ran++;
  let result;
  try {
    result = await run();
  } catch (err) {
    result = ['threw: ' + String(err && err.message ? err.message : err).split('\n')[0]];
  }
  if (Array.isArray(result)) {
    failures++;
    process.stdout.write('FAIL item ' + name + '\n');
    for (const p of result) process.stdout.write('       ' + p + '\n');
  } else {
    process.stdout.write('PASS item ' + name + '  ' + result.ok + '\n');
  }
}
process.stdout.write(failures ? '\nFAIL viewer controls — ' + failures + ' of ' + ran + ' items failed\n'
  : '\nPASS viewer controls — ' + ran + ' items\n');
process.exit(failures ? 1 : 0);

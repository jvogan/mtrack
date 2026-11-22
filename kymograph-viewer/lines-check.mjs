#!/usr/bin/env node
// Where each kymograph's line lies, read off a built kymograph page.
//
//   1. Enlarge movie expands the panel while keeping its recorded frame or
//      source projection. "Line on movie" draws every other line of the
//      record (data-other-paths), with white dashes over a dark rim;
//   2. the shown line carries its letter at its start and one arrowhead at
//      its end (data-letter, data-arrowheads), and the list names it the same;
//   3. clicking another line opens that line's kymograph;
//   4. every measured streak ends in a bar (data-streak-ends equals the
//      counted automatic streaks plus the drawn ones on the shown path).
//
// Usage: node kymograph-viewer/lines-check.mjs PAGE.html [--allow-skip]
// PAGE needs at least two paths (mtrack kymograph --mode auto).

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from '../viewer/lib/browser.mjs';
import { openPane, closePane } from './panel-checks.mjs';

const args = process.argv.slice(2);
const page = args.find((a) => !a.startsWith('--'));
if (!page) {
  process.stderr.write('usage: node kymograph-viewer/lines-check.mjs PAGE.html\n');
  process.exit(2);
}
const loaded = await loadPlaywright(import.meta.url);
if (!loaded.module) {
  noBrowser({
    label: 'kymograph lines check',
    reason: loaded.reason,
    allowSkip: args.includes('--allow-skip'),
    gap: 'where each kymograph line lies was not checked.',
  });
}
const { chromium } = loaded.module;

const failures = [];
let checks = 0;
function check(ok, message, detail) {
  checks++;
  if (!ok) failures.push(message);
  process.stdout.write((ok ? '  ok   ' : '  FAIL ') + message + (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
}

const html = readFileSync(resolve(page), 'utf8');
const embedded = JSON.parse(/<script[^>]*type="application\/json"[^>]*>([\s\S]*?)<\/script>/.exec(html)[1]);
const record = embedded.record ?? embedded;
const rois = record.rois;
const measured = (roi) => (record.auto_measurements?.segments || []).filter((streak) =>
  streak.roi_id === roi.id && streak.quality.passes && streak.status !== 'rejected' &&
  roi.review_status !== 'rejected').length;
const drawn = (roi) => record.measurements.filter((streak) => streak.roi_id === roi.id).length;
check(rois.length >= 2, 'the record has at least two paths', rois.length);

const browser = await chromium.launch({ headless: true, args: ['--single-process'] });
try {
  const tab = await browser.newPage({ viewport: { width: 1440, height: 900 }, offline: true });
  const errors = [];
  tab.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
  await tab.goto(pathToFileURL(resolve(page)).href);
  await tab.waitForSelector('canvas.mk-projection', { timeout: 120000 });
  await tab.locator('.mk-integrity[data-state="verified"]').waitFor({ state: 'attached' });
  await openPane(tab, 'Lines');
  const named = await tab.locator('.mk-roi-name').allInnerTexts();
  check(named.length === rois.length, 'the Lines drawer shows every line', named);
  await closePane(tab);
  const movie = tab.locator('canvas.mk-projection');
  const compact = await movie.boundingBox();
  const frame = await movie.getAttribute('data-movie-frame');
  await tab.getByRole('button', { name: 'Enlarge movie', exact: true }).click();
  const expanded = await movie.boundingBox();
  const plot = await tab.locator('canvas.mk-kymograph').boundingBox();
  check(await tab.getByRole('button', { name: 'Shrink movie', exact: true }).getAttribute('aria-pressed') === 'true' &&
    expanded.width * expanded.height > compact.width * compact.height &&
    expanded.y + expanded.height <= plot.y + 0.5 && plot.height > 0,
  'Enlarge movie gives the movie more space above the kymograph', { compact, expanded, plot });
  const info = () => tab.evaluate(() => {
    const p = document.querySelector('canvas.mk-projection');
    const k = document.querySelector('canvas.mk-kymograph');
    const cur = document.querySelector('.mk-roi[aria-current="true"]');
    const items = [...document.querySelectorAll('.mk-roi')];
    return { others: p.dataset.otherPaths, letter: p.dataset.letter, arrows: p.dataset.arrowheads,
      shown: items.indexOf(cur), names: items.map((n) => n.querySelector('.mk-roi-name')?.textContent || ''),
      ends: k ? k.dataset.streakEnds : null,
      labels: k ? k.dataset.labels : '', current: cur ? cur.textContent : '' };
  });
  const first = await info();
  check(first.others === String(rois.length - 1), 'every other path is drawn on the movie', first.others);
  // The page opens on the line with the most streaks; the list, the letter
  // at the line's start and its one arrowhead name the same line.
  check(/^[A-Z]+$/.test(first.letter || '') && first.arrows === '1' &&
    first.names[first.shown] === 'Line ' + first.letter,
    'the shown line carries its list name\'s letter at its start and an arrowhead at its end', first);
  const shown = rois[first.shown];
  const { width_px: width, height_px: height } = record.source;
  const bounds = shown.inset_movie?.bounds_yx ?? [0, 0, height, width];
  const [top, left, bottom, right] = bounds;
  const zoom = right - left < width || bottom - top < height ? 'line' : 'movie';
  check((frame !== null) === Boolean(shown.inset_movie) &&
    await movie.getAttribute('data-movie-frame') === frame && await movie.getAttribute('data-zoom') === zoom,
  'the enlarged canvas keeps the recorded frame crop or shows the full source projection', { frame, bounds });
  const other = first.shown === 0 ? 1 : 0;
  check(first.ends === String(measured(shown) + drawn(shown)), 'each measured or drawn streak ends in one bar', first.ends);

  // Pixels along path 2: white dashes over a dark rim, sampled at its vertices'
  // midpoints, in the projection's own mapping (pixel centres at c + 0.5).
  const along = await movie.evaluate((c, { verts, bounds: [top, left, bottom, right] }) => {
    const r = c.getBoundingClientRect();
    const dpr = c.width / r.width;
    const g = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    const wPx = right - left;
    const hPx = bottom - top;
    const scale = Math.min(r.width / wPx, r.height / hPx);
    const x0 = (r.width - wPx * scale) / 2;
    const y0 = (r.height - hPx * scale) / 2;
    let hits = 0;
    let tried = 0;
    let pt = null;
    for (let i = 1; i < verts.length; i++) {
      const y = (verts[i - 1][0] + verts[i][0]) / 2;
      const x = (verts[i - 1][1] + verts[i][1]) / 2;
      if (x + 0.5 < left || x + 0.5 >= right || y + 0.5 < top || y + 0.5 >= bottom) continue;
      const cx = (x0 + (x + 0.5 - left) * scale) * dpr;
      const cy = (y0 + (y + 0.5 - top) * scale) * dpr;
      if (!pt) pt = { x: cx / dpr, y: cy / dpr };
      let white = 0;
      let dark = 0;
      for (let dy = -3; dy <= 3; dy++) {
        for (let dx = -3; dx <= 3; dx++) {
          const k = (Math.round(cy + dy) * c.width + Math.round(cx + dx)) * 4;
          if (g[k] > 200 && g[k + 1] > 200 && g[k + 2] > 200) white++;
          if (g[k] < 40 && g[k + 1] < 40 && g[k + 2] < 40) dark++;
        }
      }
      tried++;
      if (white > 0 && dark > 0) hits++;
    }
    return { hits, tried, pt };
  }, { verts: rois[other].vertices_yx, bounds });
  check(along.tried > 0 && along.hits / along.tried >= 0.5, 'another line shows as white over dark along its length', along);

  // Click path 2's line: its kymograph opens.
  if (along.pt) {
    await movie.click({ position: along.pt });
  }
  const second = await info();
  check(second.shown === other && second.names[other] === 'Line ' + second.letter,
    'clicking another line on the movie opens its kymograph', second.current.slice(0, 60));
  check(second.others === String(rois.length - 1), 'and path 1 is now among the faint ones', second.others);
  const chips = tab.getByRole('group', { name: 'Choose line' }).getByRole('button');
  check(await chips.count() === rois.length, 'the status shows one chip for every line');
  await chips.nth(first.shown).click();
  check(await chips.nth(first.shown).getAttribute('aria-pressed') === 'true' &&
    await tab.locator('.mk-roi').nth(first.shown).getAttribute('aria-current') === 'true',
    'one status-chip click switches the line');
  const n = measured(shown);
  const manual = drawn(shown);
  const title = await tab.locator('.mk-summary-chip').innerText();
  const count = n ? n + (n === 1 ? ' streak' : ' streaks') : manual ? '0 measured' : 'No streaks measured';
  const expected = manual ? count + ' · + ' + manual + ' drawn' : count;
  check(title === expected || (n > 0 && title.endsWith(' · ' + expected)),
    'the title counts the shown line’s streaks', title);
  check(errors.length === 0, 'no page error', errors.slice(0, 3));
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL kymograph lines check: ' + failures.length + ' of ' + checks + ' checks failed\n');
  process.exit(1);
}
process.stdout.write('PASS kymograph lines check: ' + checks + ' checks\n');

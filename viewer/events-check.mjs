#!/usr/bin/env node
// The events layer and the kymograph-lines layer, read off built pages.
//
//   comet:PAGE     a comet result with endings (mtrack synth --preset easy --html):
//     1. the bundle lists exactly the endings the disappearance rate counts
//        (summary.dynamics.catastrophe.risk_set.n_events_upper), and the key
//        prints that count and the rate;
//     2. an ending's bar is drawn on its own frame, faint afterwards, and not
//        before (overlay pixels with the layer on against off);
//     3. an area drawn with the mouse prints the endings and the rate inside it,
//        counted from the shipped rows and interval positions by the regions rule;
//     4. with --python, the same page with two kymograph paths injected draws
//        them when "Kymograph lines" is pressed, and not before.
//   labelled:PAGE  a labelled-tip result (viewer/make_demo.py): the key prints
//     the result's catastrophe and rescue counts.
// Before the pages, with no browser: an area holding 1 or 23 endings prints
// "too few for a rate" and one holding 24 prints its rate, as `mtrack regions`
// withholds a region's rate below 24 endings (mtrack.events.MIN_ENDINGS).
//
// Usage: node viewer/events-check.mjs comet:PAGE labelled:PAGE [--python PY] [--allow-skip]

import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { openLayers, closeLayers, layerKeysText, setKeyToggle, gotoFrame } from './lib/panel-drive-b.mjs';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const pages = {};
let python = null;
const allowSkip = args.includes('--allow-skip');
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--python') { python = args[++i]; continue; }
  if (args[i] === '--allow-skip') continue;
  const m = /^(comet|labelled):(.+)$/.exec(args[i]);
  if (m) pages[m[1]] = resolve(m[2]);
}
if (!pages.comet || !pages.labelled) {
  process.stderr.write('usage: node viewer/events-check.mjs comet:PAGE labelled:PAGE [--python PY]\n');
  process.exit(2);
}

const failures = [];
let checks = 0;
function check(ok, message, detail) {
  checks++;
  if (!ok) failures.push(message);
  process.stdout.write((ok ? '  ok   ' : '  FAIL ') + message + (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
}
const bundleOf = (path) => {
  const html = readFileSync(path, 'utf8');
  const m = /<script[^>]*id="mtrack-bundle"[^>]*>([\s\S]*?)<\/script>/.exec(html);
  return JSON.parse(m[1]);
};
const fmt1 = (v) => Number(v).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const hazard = (e, i, dt) => (i > 0 && e / i < 1 ? (-Math.log1p(-e / i) / dt) * 60 : null);
const MIN_ENDINGS = 24; // mtrack.events.MIN_ENDINGS
const plain = (s) => String(s).replace(/ /g, ' ');
/** The area's part of the comet key, as `mtrack regions` would print it. */
const areaWant = (e, iv, dt, fieldRate, min = MIN_ENDINGS) => {
  if (fieldRate !== null && e < min) return `area ${e} ending${e === 1 ? '' : 's'}: too few for a rate`;
  const r = fieldRate === null ? null : hazard(e, iv + e, dt);
  return 'area ' + e + (r === null ? '' : ' · ' + fmt1(r) + '/min');
};

// ── an area's rate follows `mtrack regions` (no browser) ──
{
  const E = await import('./src/events.js');
  const model = { tracks: [], height: 100, width: 100 };
  const box = { y0: 9.5, x0: 9.5, y1: 60.5, x1: 60.5 };
  // n endings in the box, 200 intervals at risk in it, 2 s per frame.
  const events = (n, extra) => E.parseEvents({ params: { viewer: { events: {
    marker: 'comet', columns: ['track_id', 'frame', 'y_px', 'x_px', 'kind', 'at_field_edge'],
    rows: Array.from({ length: n }, (_, i) => [i, 5, 20 + (i % 10), 20 + Math.floor(i / 10), 'ending', false]),
    rate_per_min: 7.2, at_risk_yx: Array(400).fill(30), frame_interval_s: 2, ...extra } } } });
  const text = (ev) => (typeof E.cometAreaText === 'function'
    ? plain(E.cometAreaText(E.cometAreaCounts(model, ev, box))) : 'no cometAreaText');
  for (const [n, extra, min, field] of [[1, {}, 24, 7.2], [23, {}, 24, 7.2], [24, {}, 24, 7.2],
    [9, { min_endings: 10 }, 10, 7.2], [10, { min_endings: 10 }, 10, 7.2],
    [1, { rate_per_min: null, at_risk_yx: undefined }, 24, null]]) {
    const want = areaWant(n, 200, 2, field, min);
    const got = text(events(n, extra));
    check(got === want, `area holding ${n} of a minimum ${min}${field === null ? ', field rate withheld' : ''}: "${want}"`, got === want ? undefined : got);
  }

  // ── a position on the area's edge counts as `mtrack regions` counts it ──
  // The pixel it falls in (floor(v + 0.5), held in the image) must have its
  // centre inside: on the top edge out; on the bottom, left or right edge in.
  const edge = { y0: 250, x0: 250, y1: 400, x1: 400 };
  for (const [y, x, want, why] of [[300, 400.06, true, 'falls in the right edge\'s pixel'],
    [300, 400.6, false, 'falls one pixel right of the area'], [250, 300, false, 'falls in the top edge\'s pixel'],
    [250.4, 300, false, 'rounds to the top edge'], [250.5, 300, true, 'rounds to the row below the top edge'],
    [400.49, 300, true, 'rounds to the bottom edge'], [300, 249.5, true, 'rounds to the left edge']]) {
    check(E.areaContains(edge, y, x, 512, 512) === want,
      `area 250..400: an ending at y ${y}, x ${x} ${why}, so it is ${want ? 'in' : 'out'}`);
  }
  check(E.areaContains({ y0: 0, x0: 0, y1: 10, x1: 10 }, 5, -0.7, 512, 512),
    'area from the image edge: an ending at x -0.7 counts in pixel 0');

  // With --python, `mtrack regions`' own polygon and sampling decide the same
  // positions for areas on pixel centres, on pixel borders and in between.
  if (python) {
    const vals = [-0.7, 0, 19.5, 19.94, 20, 20.06, 20.4, 20.5, 20.6, 21, 30, 30.06, 30.5, 59.5, 60, 60.06,
      60.5, 61, 69.5, 70, 70.06, 70.49, 70.5, 71, 99, 99.4, 99.6];
    const points = vals.flatMap((y) => vals.map((x) => [y, x]));
    const boxes = [[20, 30, 60, 70], [20.5, 30.5, 60.5, 70.5], [20.3, 30.7, 60.2, 70.9], [0, 0, 99, 99]];
    const code = [
      'import json, sys',
      'import numpy as np',
      'from mtrack.events import _sample, part_labels',
      'd = json.load(sys.stdin); p = np.asarray(d["points"], float); out = []',
      'for y0, x0, y1, x1 in d["boxes"]:',
      '    labels, _ = part_labels((100, 100), (), [("area", [(y0, x0), (y0, x1), (y1, x1), (y1, x0)])])',
      '    out.append([bool(v) for v in _sample(labels, np.zeros(len(p), int), p[:, 0], p[:, 1])])',
      'print(json.dumps(out))',
    ].join('\n');
    const ran = spawnSync(python, ['-c', code], {
      encoding: 'utf8', input: JSON.stringify({ points, boxes }),
      env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
    });
    check(ran.status === 0, 'regions rule: mtrack.events sampled the test positions', ran.status === 0 ? undefined : (ran.stderr || '').slice(-300));
    if (ran.status === 0) {
      const tool = JSON.parse(ran.stdout);
      boxes.forEach(([y0, x0, y1, x1], k) => {
        const differ = points.filter(([y, x], i) => E.areaContains({ y0, x0, y1, x1 }, y, x, 100, 100) !== tool[k][i]);
        check(differ.length === 0, `area ${y0},${x0} to ${y1},${x1}: page and mtrack regions agree on ${points.length} positions`,
          differ.length ? differ.slice(0, 5) : undefined);
      });
    }
  }
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({ label: 'events check', reason: playwright.reason, allowSkip,
    gap: 'the events layer, its area counts and the kymograph-lines layer were not checked.' });
}
const { chromium } = playwright.module;

async function withPage(path, size, fn) {
  // One browser per page: --single-process Chromium dies with its last page.
  const browser = await chromium.launch({ headless: true, args: ['--single-process'] });
  try {
    const page = await browser.newPage({ viewport: size || { width: 1440, height: 900 } });
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
    await page.goto(pathToFileURL(path).href);
    await page.waitForSelector('.slider-row .counter-btn', { timeout: 120000 });
    await page.waitForTimeout(800);
    await fn(page);
    check(errors.length === 0, 'no page error', errors.slice(0, 3));
  } finally {
    await browser.close();
  }
}
// The events, kymograph-line and short-track keys sit in the Layers popover,
// beside their switches; the colour key on the image holds the colouring only.
const legend = (page) => layerKeysText(page);
const seek = (page, f) => gotoFrame(page, f);
/** Stage css position of a source point, by the view's fit (view.js). */
async function cssOf(page, y, x) {
  return page.evaluate(([y, x]) => {
    const st = document.querySelector('#mtrack-app .stage');
    const b = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    const m = b.movie;
    const src = b.result.source;
    const W = st.clientWidth;
    const H = st.clientHeight;
    const s = Math.min((W - 12) / m.tile_w_px, (H - 12) / m.tile_h_px);
    const tx = (W - m.tile_w_px * s) / 2;
    const ty = (H - m.tile_h_px * s) / 2;
    const r = st.getBoundingClientRect();
    return { x: tx + (x + 0.5) * (m.tile_w_px / src.width_px) * s, y: ty + (y + 0.5) * (m.tile_h_px / src.height_px) * s,
      left: r.left, top: r.top };
  }, [y, x]);
}
/** Overlay pixels inside a css box: count bright-white and count any ink. */
async function ink(page, cx, cy, half) {
  return page.evaluate(([cx, cy, half]) => {
    const ov = document.querySelector('#mtrack-app canvas.overlay');
    const dpr = ov.width / ov.getBoundingClientRect().width;
    const x0 = Math.max(0, Math.round((cx - half) * dpr));
    const y0 = Math.max(0, Math.round((cy - half) * dpr));
    const w = Math.round(2 * half * dpr);
    const d = ov.getContext('2d').getImageData(x0, y0, w, w).data;
    let white = 0;
    let any = 0;
    for (let i = 0; i < d.length; i += 4) {
      if (d[i + 3] > 0) any++;
      if (d[i] > 200 && d[i + 1] > 200 && d[i + 2] > 200 && d[i + 3] > 200) white++;
    }
    return { white, any };
  }, [cx, cy, half]);
}
async function layer(page, on) {
  await setKeyToggle(page, 'events-tog', on);
  await page.waitForTimeout(300);
}

// ── comet page ──
{
  const b = bundleOf(pages.comet);
  const ev = b.result.params.viewer.events;
  const cat = b.result.summary.dynamics.catastrophe;
  const want = cat.risk_set.n_events_upper;
  check(ev && ev.marker === 'comet', 'comet page: the bundle carries the events block');
  const rows = ev ? ev.rows : [];
  const c = Object.fromEntries(ev.columns.map((k, i) => [k, i]));
  check(rows.length === want, 'comet page: one row per ending the disappearance rate counts', [rows.length, want]);
  check(ev.at_risk_yx.length / 2 + rows.length === cat.risk_set.intervals_at_risk_upper,
    'comet page: shipped interval positions plus endings are the rate\'s intervals at risk',
    [ev.at_risk_yx.length / 2, rows.length, cat.risk_set.intervals_at_risk_upper]);
  // An interior ending with no earlier ending within 20 px and frames left after it.
  const nFrames = b.movie.n_encoded_frames || b.result.source.n_frames;
  const pick = rows.find((r) => !r[c.at_field_edge] && r[c.frame] >= 2 && r[c.frame] + 2 < nFrames &&
    !rows.some((o) => o !== r && o[c.frame] <= r[c.frame] + 2 && Math.hypot(o[c.y_px] - r[c.y_px], o[c.x_px] - r[c.x_px]) < 20));
  await withPage(pages.comet, null, async (page) => {
    const text = await legend(page);
    check(new RegExp('Comet disappearances · ' + want + ' · ' + fmt1(cat.freq_per_min.upper).replace('.', '\\.') + '/min').test(text),
      'comet page: the key prints the count and the rate', text.slice(0, 200));
    check(pick !== undefined, 'comet page: an isolated interior ending to look at');
    if (pick) {
      const at = await cssOf(page, pick[c.y_px], pick[c.x_px]);
      const look = async (f, on) => { await seek(page, f); await layer(page, on); return ink(page, at.x, at.y, 14); };
      const before = [await look(pick[c.frame] - 1, true), await look(pick[c.frame] - 1, false)];
      const now = [await look(pick[c.frame], true), await look(pick[c.frame], false)];
      const after = [await look(pick[c.frame] + 2, true), await look(pick[c.frame] + 2, false)];
      check(now[0].white - now[1].white >= 6, 'comet page: the bar is drawn on the ending\'s frame', now);
      check(after[0].any - after[1].any >= 6 && after[0].white - after[1].white < now[0].white - now[1].white,
        'comet page: it stays, fainter, two frames later', after);
      check(before[0].any === before[1].any, 'comet page: nothing is drawn there the frame before', before);
      await layer(page, true);
    }
    // An area over the middle of the field, drawn with the mouse. The area's
    // counts show in the events key, so its layer is on.
    await layer(page, true);
    const H = b.result.source.height_px;
    const W = b.result.source.width_px;
    const p0 = await cssOf(page, H * 0.25, W * 0.25);
    const p1 = await cssOf(page, H * 0.7, W * 0.65);
    await page.locator('.toolstrip button[aria-label="Area"]').click();
    await page.mouse.move(p0.left + p0.x, p0.top + p0.y);
    await page.mouse.down();
    await page.mouse.move(p0.left + (p0.x + p1.x) / 2, p0.top + (p0.y + p1.y) / 2, { steps: 4 });
    await page.mouse.move(p1.left + p1.x, p1.top + p1.y, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(500);
    await openLayers(page);
    const area = await page.evaluate(() => document.querySelector('.layers-pop .events-row')?.dataset.area || '');
    await closeLayers(page);
    check(/^[\d.]+,[\d.]+,[\d.]+,[\d.]+$/.test(area), 'comet page: the drawn area is recorded on the key', area);
    const [y0, x0, y1, x1] = area.split(',').map(Number);
    // The regions rule: the pixel a position falls in, its centre in the area.
    const px = (v, n) => Math.min(Math.max(Math.floor(v + 0.5), 0), n - 1);
    const inside = (y, x) => px(y, H) > y0 && px(y, H) <= y1 && px(x, W) >= x0 && px(x, W) <= x1;
    const e = rows.filter((r) => inside(r[c.y_px], r[c.x_px])).length;
    let iv = 0;
    for (let i = 0; i < ev.at_risk_yx.length; i += 2) if (inside(ev.at_risk_yx[i], ev.at_risk_yx[i + 1])) iv++;
    const t2 = plain(await legend(page));
    const wantText = areaWant(e, iv, ev.frame_interval_s, ev.rate_per_min ?? null);
    check(e > 0 && t2.includes(wantText), 'comet page: the key prints the endings inside the area, and its rate from 24 endings',
      [wantText, t2.slice(0, 200)]);
    // The area is a mark now: its card's Delete button clears it, and with it
    // the area's part of the key.
    await page.locator('.mt-card button', { hasText: /^Delete$/ }).click();
    await page.waitForTimeout(300);
    check(!/ · area /.test(await legend(page)), 'comet page: deleting the area clears it from the key');
  });

  if (python) {
    // The same page with two kymograph paths (transport, outside identity).
    const dir = mkdtempSync(join(tmpdir(), 'mtrack-events-check-'));
    const out = join(dir, 'kymo-lines.html');
    const inject = [
      'import json, re, sys',
      'html = open(sys.argv[1], encoding="utf-8").read()',
      'm = re.search(r\'(<script[^>]*id="mtrack-bundle"[^>]*>)(.*?)(</script>)\', html, re.S)',
      'b = json.loads(m.group(2)); h = b["result"]["source"]["height_px"]; w = b["result"]["source"]["width_px"]',
      'b["result"]["params"]["viewer"]["kymograph_lines"] = [',
      '  {"label": "Line 1", "vertices_yx": [[h * 0.2, w * 0.2], [h * 0.2, w * 0.8]]},',
      '  {"label": "Line 2", "vertices_yx": [[h * 0.8, w * 0.2], [h * 0.5, w * 0.5]]}]',
      'text = json.dumps(b, ensure_ascii=False).replace("<", "\\\\u003c").replace(">", "\\\\u003e").replace("&", "\\\\u0026")',
      'open(sys.argv[2], "w", encoding="utf-8").write(html[:m.start(2)] + text + html[m.end(2):])',
    ].join('\n');
    const made = spawnSync(python, ['-c', inject, pages.comet, out], { encoding: 'utf8' });
    check(made.status === 0, 'kymograph lines: page with two paths built', (made.stderr || '').slice(-300));
    const H = b.result.source.height_px;
    const W = b.result.source.width_px;
    await withPage(out, null, async (page) => {
      await openLayers(page);
      const btn = page.locator('.layers-pop button.kymo-tog');
      check(await btn.count() === 1 && /Kymograph lines\s·\s2/.test(await btn.textContent()), 'kymograph lines: the switch names two paths');
      check(await btn.getAttribute('aria-pressed') === 'false', 'kymograph lines: off until pressed');
      await closeLayers(page);
      await layer(page, false);
      // Line A's arrowhead: white, just before its end (it runs left to right).
      const at = await cssOf(page, H * 0.2, W * 0.8);
      const off = await ink(page, at.x - 6, at.y, 5);
      await setKeyToggle(page, 'kymo-tog', true);
      await page.waitForTimeout(400);
      const on = await ink(page, at.x - 6, at.y, 5);
      check(on.white - off.white >= 4, 'kymograph lines: line A is drawn where it lies, arrowhead at its end', [off, on]);
    });
  }
}

// ── labelled-tip page ──
{
  const b = bundleOf(pages.labelled);
  const ev = b.result.params.viewer.events;
  const dyn = b.result.summary.dynamics;
  const kinds = ev ? ev.rows.map((r) => r[ev.columns.indexOf('kind')]) : [];
  const nc = kinds.filter((k) => k === 'catastrophe').length;
  const nr = kinds.filter((k) => k === 'rescue').length;
  check(ev && ev.marker === 'labelled_tip', 'labelled-tip page: the bundle carries the events block');
  check(nc === dyn.catastrophe.n_events && nr === dyn.rescue.n_events, 'labelled-tip page: rows are the result\'s catastrophes and rescues',
    [nc, dyn.catastrophe.n_events, nr, dyn.rescue.n_events]);
  await withPage(pages.labelled, null, async (page) => {
    const text = await legend(page);
    check(text.includes('Catastrophes · ' + nc) && text.includes('Rescues · ' + nr), 'labelled-tip page: the key prints both counts', text.slice(0, 200));
  });
}

if (failures.length) {
  process.stdout.write('FAIL events check: ' + failures.length + ' of ' + checks + ' checks failed\n');
  process.exit(1);
}
process.stdout.write('PASS events check: ' + checks + ' checks\n');

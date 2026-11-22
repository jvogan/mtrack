#!/usr/bin/env node
// Marks sit on the pixel they were measured on, in a real built viewer.
//
// Integer result coordinates identify pixel centres (docs/CONTRACT.md).
// Compare overlay coordinates with the image canvas because a round-trip
// coordinate check can miss a systematic half-pixel offset.
//
//   1. it builds a synthetic movie whose comets peak on single pixels at known
//      integer positions, tracks it with this checkout's Python, and opens the
//      built page in Chromium at device pixel ratio 2;
//   2. at three zoom levels, for each marked detection on the shown frame, it finds the
//      bright pixel's square on the image canvas and the comet mark's centre
//      on the overlay canvas, and requires the mark to sit at the point's
//      coordinate relative to that pixel's centre to within 0.05 px;
//   3. the pixel readout under the pointer names that pixel;
//   4. with the track picked (editing is always live), a point dragged onto the centre of the next pixel is saved
//      (in the curation log) at that pixel's integer coordinates, within
//      0.05 px;
//   5. no page error and no network request.
//
// Usage:
//   node viewer/pixel-centre-check.mjs [--allow-skip] [--python PATH] [--keep DIR]
//
// Python is PATH, else $MTRACK_PYTHON, else .venv/bin/python, else python3,
// with PYTHONPATH set to this checkout's python/src. --keep writes the page
// and the zoomed screenshots into DIR.

import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { setLayer, fileRow, closePopover, statusLine } from './lib/panel-drive-a.mjs';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
let python = null;
let keep = null;
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--allow-skip') continue;
  if (argv[i] === '--python') { python = argv[++i]; continue; }
  if (argv[i] === '--keep') { keep = resolve(argv[++i]); continue; }
  process.stderr.write('usage: node viewer/pixel-centre-check.mjs [--allow-skip] [--python PATH] [--keep DIR]\n');
  process.exit(2);
}
python = python || process.env.MTRACK_PYTHON?.trim() ||
  (existsSync(join(REPO, '.venv', 'bin', 'python')) ? join(REPO, '.venv', 'bin', 'python') : 'python3');

const TOL_PX = 0.05;
const dir = keep || mkdtempSync(join(tmpdir(), 'mtrack-pixel-centre-'));
mkdirSync(dir, { recursive: true });
const page_html = join(dir, 'pixel-centre.html');

// Two comets, each a single bright pixel at an integer position, so exactly
// one pixel per comet is drawn bright. They move one pixel per frame in
// opposite directions, close enough to the middle that both stay on the stage
// when zoomed in, and away from the scale bar and the legend.
const build = [
  'import sys, subprocess',
  'from pathlib import Path',
  'import numpy as np',
  'out = Path(sys.argv[1])',
  'rng = np.random.default_rng(7)',
  'T, H, W = 12, 48, 48',
  'yy, xx = np.mgrid[0:H, 0:W]',
  'mov = np.zeros((T, H, W), np.float32)',
  'for f in range(T):',
  '    img = 100 + rng.normal(0, 2, (H, W))',
  '    for (y, x) in ((20, 18 + f), (27, 30 - f)):',
  '        img[y, x] += 400',
  '    mov[f] = img',
  'np.save(out / "movie.npy", mov)',
  'cmd = [sys.executable, "-m", "mtrack", "track", str(out / "movie.npy"), "--axes", "TYX",',
  '       "--pixel-size-um", "0.1", "--frame-interval-s", "1", "--min-track-length-frames", "3",',
  '       "-o", str(out / "result.json")]',
  'r = subprocess.run(cmd, capture_output=True, text=True)',
  'sys.stdout.write(r.stdout[-400:]); sys.stderr.write(r.stderr[-2000:])',
  'if r.returncode: sys.exit(r.returncode)',
  // Lossless and min-max: JPEG rings around a single pixel, and the default
  // 99.7th-percentile white point would saturate the noise as well.
  'from mtrack.io import read_result',
  'from mtrack import viewer',
  'viewer.write_html(read_result(out / "result.json"), sys.argv[2], movie=mov, encoding="png", contrast="minmax")',
].join('\n');
const made = spawnSync(python, ['-c', build, dir, page_html], {
  env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
  encoding: 'utf8',
});
if (made.status !== 0 || !existsSync(page_html)) {
  process.stdout.write('FAIL pixel centre check: could not build the synthetic page\n' +
    (made.stderr || String(made.error || '')) + '\n');
  process.exit(1);
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'pixel centre check',
    reason: playwright.reason,
    allowSkip,
    gap: 'where marks are drawn relative to their pixels was not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write('pixel centre check: browser from ' + playwright.from + '\n');

const failures = [];
function check(condition, message, detail) {
  if (!condition) failures.push(message);
  process.stdout.write((condition ? '  ok   ' : '  FAIL ') + message +
    (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
}

/**
 * Read both canvases inside the page. The bright pixels are the image canvas
 * pixels at or above 90 % of the frame's peak; each connected patch is one
 * source pixel drawn as a square, whose centre and side are measured in css
 * px. A comet's mark is the alpha-weighted centroid of the overlay canvas in a
 * window around that square: the ring and its rim are symmetric about the
 * point they mark.
 */
function measure() {
  const img = document.querySelector('#mtrack-app canvas.image');
  const ov = document.querySelector('#mtrack-app canvas.overlay');
  const dpr = img.width / img.getBoundingClientRect().width;
  const W = img.width;
  const H = img.height;
  const id = img.getContext('2d').getImageData(0, 0, W, H).data;
  const lum = new Float32Array(W * H);
  let peak = 0;
  for (let i = 0; i < W * H; i++) {
    const v = 0.299 * id[i * 4] + 0.587 * id[i * 4 + 1] + 0.114 * id[i * 4 + 2];
    lum[i] = v;
    if (v > peak) peak = v;
  }
  const on = new Uint8Array(W * H);
  for (let i = 0; i < W * H; i++) on[i] = lum[i] >= 0.9 * peak ? 1 : 0;
  const seen = new Uint8Array(W * H);
  const squares = [];
  for (let start = 0; start < W * H; start++) {
    if (!on[start] || seen[start]) continue;
    let x0 = W, x1 = -1, y0 = H, y1 = -1, n = 0;
    const stack = [start];
    seen[start] = 1;
    while (stack.length) {
      const i = stack.pop();
      const x = i % W;
      const y = (i - x) / W;
      n++;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
      for (const j of [i - 1, i + 1, i - W, i + W]) {
        if (j >= 0 && j < W * H && on[j] && !seen[j] && Math.abs((j % W) - x) <= 1) {
          seen[j] = 1;
          stack.push(j);
        }
      }
    }
    if (n < 16) continue;
    squares.push({
      cx: (x0 + x1 + 1) / 2 / dpr,
      cy: (y0 + y1 + 1) / 2 / dpr,
      side: (x1 - x0 + 1) / dpr,
      sideY: (y1 - y0 + 1) / dpr,
    });
  }
  const od = ov.getContext('2d').getImageData(0, 0, ov.width, ov.height).data;
  for (const s of squares) {
    const half = Math.max(2.5 * s.side, 22) * dpr;
    const xa = Math.max(0, Math.floor(s.cx * dpr - half));
    const xb = Math.min(ov.width - 1, Math.ceil(s.cx * dpr + half));
    const ya = Math.max(0, Math.floor(s.cy * dpr - half));
    const yb = Math.min(ov.height - 1, Math.ceil(s.cy * dpr + half));
    let sw = 0, sx = 0, sy = 0;
    for (let y = ya; y <= yb; y++) {
      for (let x = xa; x <= xb; x++) {
        const a = od[(y * ov.width + x) * 4 + 3];
        if (!a) continue;
        sw += a;
        sx += a * (x + 0.5);
        sy += a * (y + 0.5);
      }
    }
    s.markX = sw ? sx / sw / dpr : NaN;
    s.markY = sw ? sy / sw / dpr : NaN;
  }
  const r = img.getBoundingClientRect();
  return { dpr, left: r.left, top: r.top, squares };
}

// Single-process for the same reason as save-seam.mjs: the managed macOS
// workspace denies Chromium's child-process rendezvous.
const browser = await playwright.module.chromium.launch({ args: ['--single-process'] });
const context = await browser.newContext({
  acceptDownloads: true, viewport: { width: 1100, height: 860 }, deviceScaleFactor: 2,
});
const page = await context.newPage();
const pageErrors = [];
const external = [];
page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
page.on('console', (m) => { if (m.type() === 'error') pageErrors.push(m.text()); });
page.on('request', (r) => { if (!/^(file|data|blob):/.test(r.url())) external.push(r.url()); });
const fsPromises = await import('node:fs/promises');

try {
  await page.goto(pathToFileURL(page_html).href, { waitUntil: 'load' });
  // The drawer is closed at first: the image and its frame slider are the page.
  await page.waitForSelector('#mtrack-app canvas.image', { state: 'visible', timeout: 15000 });
  await page.waitForSelector('.slider-row .counter-btn', { state: 'visible', timeout: 15000 });
  await page.waitForFunction(() => !document.querySelector('.overlay-msg') ||
    getComputedStyle(document.querySelector('.overlay-msg')).display === 'none', null, { timeout: 15000 });
  // Comets only: tails would pull the overlay centroid along the track.
  // Tails are a Layers toggle now (on by default).
  const tailsOn = await setLayer(page, 'Tails', false);
  check(tailsOn === false, 'Tails are off, so only the comets are drawn');
  const bundle = await page.evaluate(() => JSON.parse(document.getElementById('mtrack-bundle').textContent));
  const frame = await page.evaluate(() => Number(document.querySelector('input[type=range].scrub').value));
  const points = [];
  for (const t of bundle.result.tracks) {
    for (const p of t.points) if (p.frame === frame) points.push({ id: t.id, y: p.y_px, x: p.x_px });
  }
  check(points.length === 2, 'the shown frame has the two synthetic comets as track points', points);
  for (const p of points) {
    check(Math.abs(p.y - Math.round(p.y)) < 0.1 && Math.abs(p.x - Math.round(p.x)) < 0.1,
      'track ' + p.id + ' was detected on its integer pixel', p);
  }

  // Double-click zooms 1.8x about the pointer, aimed between the comets, so
  // both stay on the stage at all three levels.
  const zooms = ['fit', 'zoomed in once', 'zoomed in twice'];
  let last = null;
  for (let z = 0; z < zooms.length; z++) {
    if (z > 0) {
      const m = await page.evaluate(measure);
      const mx = (m.squares[0].cx + m.squares[1].cx) / 2;
      const my = (m.squares[0].cy + m.squares[1].cy) / 2;
      await page.mouse.dblclick(m.left + mx, m.top + my);
      await page.waitForTimeout(250);
    }
    // Pointer off the stage, so nothing hover-driven is drawn.
    await page.mouse.move(2, 2);
    await page.waitForTimeout(150);
    const m = await page.evaluate(measure);
    // The page's own zoom note, css px per source px: the bright square must
    // be exactly one pixel, or every offset below is scaled wrongly.
    // (the status line's zoom button, "1.42×", in the new panel)
    const note = await page.textContent('.statusline .zoom-readout');
    const zoom = Number((note.match(/^\s*([\d.]+)×/) || [])[1]);
    last = m;
    if (keep) await page.screenshot({ path: join(dir, 'zoom-' + z + '.png') });
    check(m.squares.length === 2, zooms[z] + ': two bright pixels are drawn', m.squares.length);
    // The comets sit on different rows, so the upper square is the point
    // with the smaller y. Its offset from its integer pixel is the expectation.
    const byRow = points.slice().sort((a, b) => a.y - b.y);
    m.squares.sort((a, b) => a.cy - b.cy);
    for (let k = 0; k < m.squares.length && k < byRow.length; k++) {
      const s = m.squares[k];
      const best = byRow[k];
      check(Math.abs(s.side - zoom) <= 1 && Math.abs(s.sideY - zoom) <= 1,
        zooms[z] + ': the bright square is one pixel at the page\'s zoom (' + zoom + ')', s);
      const wantX = best.x - Math.round(best.x);
      const wantY = best.y - Math.round(best.y);
      const gotX = (s.markX - s.cx) / s.side;
      const gotY = (s.markY - s.cy) / s.sideY;
      check(Math.abs(gotX - wantX) <= TOL_PX && Math.abs(gotY - wantY) <= TOL_PX,
        zooms[z] + ' (' + s.side.toFixed(1) + ' css px per pixel): the mark is on its pixel to ' + TOL_PX + ' px',
        { dx: +(gotX - wantX).toFixed(3), dy: +(gotY - wantY).toFixed(3) });
    }
  }

  // The readout under the pointer names the pixel the mark is drawn on, from
  // just inside each edge of its square.
  const s0 = last.squares[0];
  const readouts = [];
  for (const f of [-0.4, 0.4]) {
    await page.mouse.move(last.left + s0.cx + f * s0.side, last.top + s0.cy + f * s0.sideY);
    await page.waitForTimeout(120);
    readouts.push((await statusLine(page)).pixel);
  }
  const top = points.slice().sort((a, b) => a.y - b.y)[0];
  // The readout says x first, then y, as Fiji does ("x 18 y 20 · value ...").
  const want0 = 'x ' + Math.round(top.x) + ' y ' + Math.round(top.y);
  check(readouts.every((t) => (t || '').startsWith(want0)),
    'the pixel readout names the marked pixel (' + want0 + ') from both sides of its square', readouts);

  // Select the comet under the first square (a click with the Pick tool; there
  // is no Curate mode, editing is live), and drag its point onto the centre of
  // the pixel to its right.
  await page.mouse.move(2, 2);
  await page.waitForTimeout(300);
  let m = await page.evaluate(measure);
  const s = m.squares[0];
  // The upper comet's track.
  const upper = points.slice().sort((a, b) => a.y - b.y)[0];
  // A click picks a track by its tail (with Tails off nothing on the image is a
  // target), so the tails come back for the pick; the drag measures the image.
  await setLayer(page, 'Tails', true);
  await page.mouse.move(2, 2);
  await page.waitForTimeout(200);
  const before = (await statusLine(page)).pick;
  await page.mouse.click(m.left + s.cx, m.top + s.cy);
  await page.waitForTimeout(400);
  const after = (await statusLine(page)).pick;
  const picked = Number((/^Track\s+(\d+)/.exec(after) || [])[1]);
  check(picked === upper.id, 'track ' + upper.id + ' is picked from the status line', { before, after, at: [m.left + s.cx, m.top + s.cy] });
  await page.mouse.move(2, 2);
  m = await page.evaluate(measure);
  const sq = m.squares.reduce((a, b) => (Math.hypot(b.cx - s.cx, b.cy - s.cy) < Math.hypot(a.cx - s.cx, a.cy - s.cy) ? b : a));
  const from = { x: m.left + sq.cx, y: m.top + sq.cy };
  const to = { x: from.x + sq.side, y: from.y };
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(from.x + 4, from.y + 1, { steps: 2 });
  await page.mouse.move(to.x, to.y, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(250);
  if (keep) await page.screenshot({ path: join(dir, 'drag.png') });
  // The curation log is saved from the File menu (under More).
  const logRow = await fileRow(page, 'curation');
  // The first Save asks for the curator's name ("type it, then Save again.
  // Empty saves without one"); the second Save writes the file.
  const [item] = await Promise.all([
    page.waitForEvent('download', { timeout: 12000 }).catch(() => null),
    (async () => {
      await logRow.save.click();
      await page.waitForTimeout(400);
      if (/name goes in the log/i.test((await statusLine(page)).say)) await logRow.save.click();
    })(),
  ]);
  await closePopover(page);
  // No download means no operation to save: the press missed the point's
  // handle and panned instead.
  const log = item ? JSON.parse(await fsPromises.readFile(await item.path(), 'utf8')) : { operations: [] };
  const moves = (log.operations || []).filter((o) => o.op === 'move_point');
  check(moves.length === 1, 'the drag saved one move_point', { moves: moves.length, ops: (log.operations || []).map((o) => o.op), saved: !!item });
  if (moves.length === 1) {
    const mv = moves[0];
    const p = points.find((q) => q.id === mv.track_id);
    const want = p ? { y: Math.round(p.y), x: Math.round(p.x) + 1 } : null;
    check(want && Math.abs(mv.y_px - want.y) <= TOL_PX && Math.abs(mv.x_px - want.x) <= TOL_PX,
      'a point dragged onto the centre of pixel ' + (want ? want.y + ',' + want.x : '?') +
      ' is saved there to ' + TOL_PX + ' px', { y_px: mv.y_px, x_px: mv.x_px, point_source: mv.point_source });
  }
  check(pageErrors.length === 0, 'no page error', pageErrors.slice(0, 3));
  check(external.length === 0, 'no network request', external.slice(0, 3));
} catch (err) {
  failures.push('the check could not run: ' + (err && err.stack ? err.stack : err));
  process.stdout.write('  FAIL ' + failures.at(-1) + '\n');
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL pixel centre check: ' + failures.length + ' problem(s)\n');
  process.exit(1);
}
process.stdout.write('PASS pixel centre check\n');

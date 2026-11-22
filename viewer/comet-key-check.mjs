#!/usr/bin/env node
// Check the tracking marks and short-track rings on the viewer's canvas.
// Direction colours follow each track's motion. The exported CSV states
// its calibration.
//
//   1. It builds a synthetic movie with this checkout's Python: comet A moves
//      right for 12 frames, comet B moves left for 12 frames, comet C is seen
//      on frames 4 to 6 only. The linker keeps tracks of 5 frames or more, so
//      A and B are kept and C is not.
//   2. Frame 5: A and B carry a filled mark; C carries a ring with an empty
//      centre. The legend reads "<5 frames · 1". On
//      frame 0, where C is absent, it reads "· 0" and no ring is drawn.
//      The "<5 frames" switch removes the ring and the legend row.
//   3. Colour "Direction" with no cell body: A (growth angle 0) is drawn in
//      hue 0 and B (angle 180°) in hue 180; the legend names the compass.
//   4. The same page with a cell body left of both tracks: A, growing away,
//      is green and B, growing toward, is red; "Colour-blind safe" turns them
//      blue and orange; the legend says which is which.
//   5. The tracks CSV opens with the three calibration lines Python writes.
//   6. --withheld PAGE (optional): a page whose growth rate is withheld for a
//      linking reason shows "Links unreliable here" and draws dashed tails.
//   7. The opening colouring is a rule on what the result holds (overlay.js):
//      a cell body and trusted links open in Direction, else Speed when
//      calibrated, else Track; a colouring picked on an earlier result is kept
//      only where it can draw. The key always shows a heading of at most six
//      words that names the colouring and why the page chose it.
//
// A kept comet's mark is a hollow ring, the faint ring on
// short-lived comets is off until its switch in Layers is pressed, the keys for
// those rings sit in the Layers popover beside their switches, the colouring
// and the colour-blind switch are in Layers, the tracks CSV is saved from the
// File menu, frames are typed through the frame counter, and the colour key
// sits on the image as one line (its heading is hidden; Track colours have no
// key). The checks follow.
//
// Usage:
//   node viewer/comet-key-check.mjs [--allow-skip] [--python PATH] [--keep DIR] [--withheld PAGE]

import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { openLayers, closeLayers, layerKeyRow, setKeyToggle, setLayer, gotoFrame, fileRow, pageScrolls } from './lib/panel-drive-b.mjs';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
let python = null;
let keep = null;
let withheld = null;
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--allow-skip') continue;
  if (argv[i] === '--python') { python = argv[++i]; continue; }
  if (argv[i] === '--keep') { keep = resolve(argv[++i]); continue; }
  if (argv[i] === '--withheld') { withheld = resolve(argv[++i]); continue; }
  process.stderr.write('usage: node viewer/comet-key-check.mjs [--allow-skip] [--python PATH] [--keep DIR] [--withheld PAGE]\n');
  process.exit(2);
}
python = python || process.env.MTRACK_PYTHON?.trim() ||
  (existsSync(join(REPO, '.venv', 'bin', 'python')) ? join(REPO, '.venv', 'bin', 'python') : 'python3');

const dir = keep || mkdtempSync(join(tmpdir(), 'mtrack-comet-key-'));
mkdirSync(dir, { recursive: true });
const plainPage = join(dir, 'comet-key.html');
const bodyPage = join(dir, 'comet-key-body.html');
const rowsPage = join(dir, 'comet-key-rows.html');

// Comets are 3x3 bright blocks so the detector finds each one every frame.
const COMETS = { A: [12, 8], B: [36, 40], C: [40, 10] };
const build = [
  'import sys, subprocess',
  'from pathlib import Path',
  'import numpy as np',
  'out = Path(sys.argv[1])',
  'rng = np.random.default_rng(11)',
  'T, H, W = 12, 48, 48',
  'mov = np.zeros((T, H, W), np.float32)',
  'for f in range(T):',
  '    img = 100 + rng.normal(0, 2, (H, W))',
  '    spots = [(' + COMETS.A[0] + ', ' + COMETS.A[1] + ' + 2 * f), (' + COMETS.B[0] + ', ' + COMETS.B[1] + ' - 2 * f)]',
  '    if 4 <= f <= 6: spots.append((' + COMETS.C[0] + ', ' + COMETS.C[1] + '))',
  '    for (y, x) in spots:',
  '        img[y - 1:y + 2, x - 1:x + 2] += 150',
  '        img[y, x] += 250',
  '    mov[f] = img',
  'np.save(out / "movie.npy", mov)',
  'cmd = [sys.executable, "-m", "mtrack", "track", str(out / "movie.npy"), "--axes", "TYX",',
  '       "--pixel-size-um", "0.1", "--frame-interval-s", "1", "--min-track-length-frames", "5",',
  '       "-o", str(out / "result.json")]',
  'r = subprocess.run(cmd, capture_output=True, text=True)',
  'sys.stdout.write(r.stdout[-400:]); sys.stderr.write(r.stderr[-2000:])',
  'if r.returncode: sys.exit(r.returncode)',
  'from mtrack.io import read_result',
  'from mtrack import viewer',
  'viewer.write_html(read_result(out / "result.json"), sys.argv[2], movie=mov, encoding="png", contrast="minmax")',
].join('\n');
const made = spawnSync(python, ['-c', build, dir, plainPage], {
  env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
  encoding: 'utf8',
});
if (made.status !== 0 || !existsSync(plainPage)) {
  process.stdout.write('FAIL comet key check: could not build the synthetic page\n' +
    (made.stderr || String(made.error || '')) + '\n');
  process.exit(1);
}

// The same page with a cell body at the left edge, between the two tracks:
// A (moving right) grows away from it and B (moving left) toward it. The
// result's identity covers every key, so Python recomputes it.
{
  const inject = [
    'import json, re, sys',
    'from mtrack.io import _document_result_identity',
    'html = open(sys.argv[1], encoding="utf-8").read()',
    'm = re.search(r\'(<script[^>]*id="mtrack-bundle"[^>]*>)(.*?)(</script>)\', html, re.S)',
    'bundle = json.loads(m.group(2))',
    'doc = bundle["result"]',
    'doc["cell_body"] = {"found": True, "source": "given", "centre_yx": [24.0, 0.0], "radius_um": 1.0}',
    'doc["result_id"] = _document_result_identity(doc)',
    'text = json.dumps(bundle, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")',
    'open(sys.argv[2], "w", encoding="utf-8").write(html[:m.start(2)] + text + html[m.end(2):])',
  ].join('\n');
  const done = spawnSync(python, ['-c', inject, plainPage, bodyPage], {
    env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
    encoding: 'utf8',
  });
  if (done.status !== 0 || !existsSync(bodyPage)) {
    process.stdout.write('FAIL comet key check: could not add a cell body\n' + (done.stderr || '') + '\n');
    process.exit(1);
  }
}

// The same page with the biology table's rows (params.viewer.cell_body, as
// `mtrack track --html` writes it): the rows say A grows toward the body and B
// away, against their ends, so the colours must follow the table, not geometry.
{
  const inject = [
    'import json, re, sys',
    'html = open(sys.argv[1], encoding="utf-8").read()',
    'm = re.search(r\'(<script[^>]*id="mtrack-bundle"[^>]*>)(.*?)(</script>)\', html, re.S)',
    'bundle = json.loads(m.group(2))',
    'doc = bundle["result"]',
    'rows = {"away": [], "toward": []}',
    'for t in doc["tracks"]:',
    '    pts = t["points"]',
    '    kind = "toward" if pts[-1]["x_px"] > pts[0]["x_px"] else "away"',
    '    for s in t["segments"]:',
    '        if s["kind"] == "growth": rows[kind].append([t["id"], s["start_frame"], s["end_frame"]])',
    'doc["params"]["viewer"]["cell_body"] = {"found": True, "source": "thickest part of the cell outline", "centre_yx": [24.0, 24.0], "radius_um": 0.5, "away_share_pct": 50.0, "segments": rows}',
    'text = json.dumps(bundle, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")',
    'open(sys.argv[2], "w", encoding="utf-8").write(html[:m.start(2)] + text + html[m.end(2):])',
  ].join('\n');
  const done = spawnSync(python, ['-c', inject, plainPage, rowsPage], {
    env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
    encoding: 'utf8',
  });
  if (done.status !== 0 || !existsSync(rowsPage)) {
    process.stdout.write('FAIL comet key check: could not add the table rows\n' + (done.stderr || '') + '\n');
    process.exit(1);
  }
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'comet key check',
    reason: playwright.reason,
    allowSkip,
    gap: 'rings, direction colours and CSV calibration lines were not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write('comet key check: browser from ' + playwright.from + '\n');

const failures = [];
function check(condition, message, detail) {
  if (!condition) failures.push(message);
  process.stdout.write((condition ? '  ok   ' : '  FAIL ') + message +
    (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
}

// 7. The opening rule and the key's heading, on every kind of result.
{
  const ov = await import(new URL('./src/overlay.js', import.meta.url).href);
  const calib = (physical) => ({ physical, timeUnit: 's', speedUnit: 'µm/min' });
  const result = (cellBody, unreliable, physical, n = 5) => ({
    cellBody: cellBody ? { y: 0, x: 0, segments: null } : null, linksUnreliable: unreliable,
    calib: calib(physical), tracks: n === null ? [] : [{ n }],
  });
  const cases = [
    ['cell body, trusted links', result(true, false, true), 'direction', 'Direction from cell body'],
    ['cell body, links unreliable', result(true, true, true), 'track', 'Track: links unreliable'],
    ['no cell body, calibrated', result(false, false, true), 'speed', 'Speed'],
    ['no cell body, links unreliable', result(false, true, true), 'track', 'Track: links unreliable'],
    ['no cell body, no µm calibration', result(false, false, false), 'track', 'Track: no µm calibration'],
    ['no track of two points', result(false, false, true, 1), 'track', 'Track'],
    ['no tracks', result(false, false, true, null), 'track', 'Track'],
  ];
  ov.rememberColorMode(null);
  for (const [what, m, mode, head] of cases) {
    check(ov.openingColorMode(m) === mode, what + ': opens in ' + mode, ov.openingColorMode(m));
    check(ov.colorKeyHeading(m, mode) === head, what + ': key heading "' + head + '"', ov.colorKeyHeading(m, mode));
    for (const { id } of ov.COLOR_MODES) {
      const h = ov.colorKeyHeading(m, id);
      check(typeof h === 'string' && h.trim() && h.split(/\s+/).length <= 6, what + ', ' + id + ': heading of 1 to 6 words', h);
    }
  }
  // A colouring picked on one result is kept on the next only where it draws.
  ov.rememberColorMode('direction');
  check(ov.openingColorMode(result(false, false, true)) === 'speed', 'Direction picked earlier, no cell body: opens in Speed, not grey marks');
  check(ov.openingColorMode(result(true, true, true)) === 'track', 'Direction picked earlier, links unreliable: opens in Track');
  check(ov.openingColorMode(result(true, false, true)) === 'direction', 'Direction picked earlier, cell body: kept');
  ov.rememberColorMode('speed');
  check(ov.openingColorMode(result(false, false, false)) === 'track', 'Speed picked earlier, no µm calibration: opens in Track');
  ov.rememberColorMode('track');
  check(ov.openingColorMode(result(true, false, true)) === 'track', 'Track picked earlier: kept');
  check(ov.colorKeyHeading(result(true, false, true), 'track') === 'Track', 'Track picked over Direction: heading gives no reason');
  check(ov.colorKeyHeading(result(true, false, true), 'speed') === 'Speed', 'Speed picked over Direction: heading gives no reason');
  check(ov.colorKeyHeading(result(true, true, true), 'direction') === 'Direction: links unreliable', 'Direction picked on unreliable links: heading says why the marks are grey');
  ov.rememberColorMode(null);
  // Under Speed a table row's dot sits on the movie's ramp at that row's path
  // speed, not in the track's own colour.
  const sm = { scales: { speedMax: 40 }, linksUnreliable: false, calib: calib(true) };
  const tr = (v, color) => ({ color, stats: { display_mean_speed: v } });
  const lum = (c) => (String(c).match(/\d+/g) || []).slice(0, 3).reduce((s, v) => s + Number(v), 0);
  const slow = ov.dotColor(sm, tr(8, '#ff0000'), 'speed', false);
  const fast = ov.dotColor(sm, tr(32, '#ff0000'), 'speed', false);
  check(slow !== '#ff0000' && fast !== '#ff0000', 'Speed: a table dot is not the track colour', [slow, fast]);
  check(ov.dotColor(sm, tr(8, '#00ff00'), 'speed', false) === slow, 'Speed: equal speeds give equal dots', slow);
  check(lum(fast) > lum(slow), 'Speed: a faster row has the brighter ramp colour, as on the movie', [slow, fast]);
  check(ov.dotColor(sm, tr(NaN, '#ff0000'), 'speed', false) !== '#ff0000', 'Speed: a row with no speed gets the grey dot');
  check(ov.dotColor(sm, tr(8, '#ff0000'), 'track', false) === '#ff0000', 'Track: a table dot keeps the track colour');
}

/** Bright 3x3 blocks on the image canvas, as device-pixel centres, and the
 *  overlay's colour and alpha at each centre and on a ring around it. */
function probe() {
  const img = document.querySelector('#mtrack-app canvas.image');
  const ov = document.querySelector('#mtrack-app canvas.overlay');
  const W = img.width, H = img.height;
  const id = img.getContext('2d').getImageData(0, 0, W, H).data;
  const od = ov.getContext('2d').getImageData(0, 0, ov.width, ov.height).data;
  let peak = 0;
  const lum = new Float32Array(W * H);
  for (let i = 0; i < W * H; i++) {
    lum[i] = 0.299 * id[i * 4] + 0.587 * id[i * 4 + 1] + 0.114 * id[i * 4 + 2];
    if (lum[i] > peak) peak = lum[i];
  }
  const seen = new Uint8Array(W * H);
  const blobs = [];
  for (let i = 0; i < W * H; i++) {
    if (seen[i] || lum[i] < 0.9 * peak) continue;
    const stack = [i]; seen[i] = 1;
    let sx = 0, sy = 0, n = 0;
    while (stack.length) {
      const k = stack.pop();
      const x = k % W, y = (k - x) / W;
      sx += x; sy += y; n++;
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const xx = x + dx, yy = y + dy;
        if (xx < 0 || yy < 0 || xx >= W || yy >= H) continue;
        const kk = yy * W + xx;
        if (!seen[kk] && lum[kk] >= 0.9 * peak) { seen[kk] = 1; stack.push(kk); }
      }
    }
    if (n >= 4) blobs.push({ x: sx / n, y: sy / n, n });
  }
  const dpr = img.width / img.getBoundingClientRect().width;
  const at = (x, y) => {
    const k = (Math.round(y) * ov.width + Math.round(x)) * 4;
    return [od[k], od[k + 1], od[k + 2], od[k + 3]];
  };
  return blobs.map((b) => {
    const centre = at(b.x, b.y);
    // Largest overlay alpha on circles 3 to 14 css px out, any angle.
    let ring = 0;
    let ringPx = [0, 0, 0, 0];
    for (let rr = 3; rr <= 14; rr += 0.5) {
      for (let a = 0; a < 32; a++) {
        const v = at(b.x + Math.cos(a / 32 * 2 * Math.PI) * rr * dpr, b.y + Math.sin(a / 32 * 2 * Math.PI) * rr * dpr);
        ring = Math.max(ring, v[3]);
        // Use the strongest ink on the ring that surrounds the visible comet.
        if (v[3] > ringPx[3]) ringPx = v;
      }
    }
    return { x: b.x / dpr, y: b.y / dpr, centre, ring, ringPx };
  });
}

function hue([r, g, b]) {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
  if (d < 1e-6) return NaN;
  let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  h *= 60;
  return h < 0 ? h + 360 : h;
}
function hueNear(h, target, tol) {
  const d = Math.abs(((h - target) % 360 + 540) % 360 - 180);
  return d <= tol;
}
function rgbNear(c, hex, tol) {
  const n = parseInt(hex.slice(1), 16);
  const t = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  return Math.max(...t.map((v, i) => Math.abs(v - c[i]))) <= tol;
}

const { chromium } = playwright.module;
const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 2, acceptDownloads: true });

async function open(path) {
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
  await page.goto(pathToFileURL(path).href);
  await page.waitForSelector('.slider-row .counter-btn', { timeout: 60000 });
  await page.waitForTimeout(600);
  page.errors = errors;
  return page;
}
// A click on the frame counter opens the field a frame is typed into.
const frame = (page, f) => gotoFrame(page, f);
/** What a person reads in that key: visible text only. */
async function legendText(page) {
  return page.evaluate(() => {
    const strip = document.querySelector('.legend-strip');
    return strip?.getClientRects().length ? strip.innerText.replace(/\s+/g, ' ').trim() : '';
  });
}
/** The Layers popover's row for rings on short-lived comets: it holds the
 *  switch and the count on this frame. */
const shortRow = (page) => layerKeyRow(page, '.short-row');
/** The colouring in force (the select sits in the Layers popover). */
const colourMode = (page) => page.evaluate(() => document.querySelector('select[aria-label="Colour tracks by"]')?.value);
async function colour(page, mode) {
  await openLayers(page);
  await page.selectOption('select[aria-label="Colour tracks by"]', mode);
  await closeLayers(page);
  await page.waitForTimeout(400);
}
/** Is a Layers switch with this text shown (the popover is opened for it)? */
async function layersSwitch(page, text) {
  await openLayers(page);
  const sw = page.locator('.layers-pop button.tog', { hasText: text });
  const out = { shown: (await sw.count()) > 0 && await sw.first().isVisible(), sw };
  return out;
}
// Which blob is which, by where the comets sit on frame 5.
function name(blobs) {
  const out = {};
  for (const b of blobs) {
    if (b.y < blobs.reduce((m, o) => Math.min(m, o.y), Infinity) + 1) out.A = b;
  }
  const rest = blobs.filter((b) => b !== out.A).sort((p, q) => q.x - p.x);
  out.B = rest[0];
  out.C = rest[1];
  return out;
}

try {
  const page = await open(plainPage);
  await frame(page, 5);
  let blobs = await page.evaluate(probe);
  check(blobs.length === 3, 'frame 5 shows three comets', blobs.length);
  let c = name(blobs);
  if (c.A && c.B && c.C) {
    // A kept comet's mark is a ring with the comet showing inside it,
    // not a filled dot; a short-lived comet's faint ring is off until its
    // switch in Layers is pressed.
    check(c.A.ring > 150 && c.B.ring > 150, 'kept comets A and B carry a ring', [c.A.ring, c.B.ring]);
    check(c.C.ring < 30, 'short-lived comet C carries no ring while its layer is off (the default)', c.C.ring);
  }
  // The ring is hollow: the comet shows inside it. (A track's tail ends at the
  // comet, so the centre is read with Tails off.)
  await setLayer(page, 'Tails', false);
  blobs = await page.evaluate(probe);
  c = name(blobs);
  if (c.A && c.B) check(c.A.centre[3] < 60 && c.B.centre[3] < 60, 'the rings of A and B are hollow: the comet shows inside', [c.A.centre[3], c.B.centre[3]]);
  await setLayer(page, 'Tails', true);
  const row5 = await shortRow(page);
  check(/<5 frames\s·\s1\b/.test(row5), 'the key row in Layers names the ring and counts 1 on frame 5', row5);
  check(await setKeyToggle(page, 'short-tog', true), 'the short-lived rings switch on in Layers');
  blobs = await page.evaluate(probe);
  c = name(blobs);
  if (c.C) check(c.C.centre[3] < 60 && c.C.ring > 60, 'short-lived comet C carries a ring with an empty centre', [c.C.centre[3], c.C.ring]);
  let text = await legendText(page);
  // V1: no cell body, calibrated and trusted links: the page opens coloured by
  // Speed, keyed in µm/min, with the 98th percentile of step speeds at the top.
  check(await colourMode(page) === 'speed', 'no cell body: the page opens coloured by Speed');
  check(/^Speed/.test(text) && !/no cell body/.test(text) && /≥\d+ µm\/min/.test(text), 'Speed key says "Speed", not why, and the top of the ramp in µm/min', text.slice(0, 160));
  check(/≥\d+ µm\/min/.test(text), 'the key a person reads shows the top of the Speed ramp in µm/min', text);

  await frame(page, 0);
  const row0 = await shortRow(page);
  check(/<5 frames\s·\s0\b/.test(row0), 'the key row counts 0 on frame 0, where C is absent', row0);
  await frame(page, 5);
  check(!(await setKeyToggle(page, 'short-tog', false)), 'the short-lived rings switch off in Layers');
  blobs = await page.evaluate(probe);
  c = name(blobs);
  check(c.C && c.C.ring < 30, 'Rings off removes the ring', c.C && c.C.ring);
  // The row is the layer's own switch, so it stays when the layer is off (the
  // old page dropped the row; there was no switch in it). The colour key on
  // the image never carries it.
  const rowOff = await shortRow(page);
  check(/<5 frames/.test(rowOff), 'Rings off: the key row stays in Layers, beside its switch', rowOff);
  check(!/<5 frames/.test(await legendText(page)), 'the colour key on the image does not carry the short-lived row');

  await colour(page, 'direction');
  blobs = await page.evaluate(probe);
  c = name(blobs);
  if (c.A && c.B) {
    check(hueNear(hue(c.A.ringPx), 0, 25), 'Direction, no cell body: A (moving right) is hue 0', [hue(c.A.ringPx), c.A.ringPx]);
    check(hueNear(hue(c.B.ringPx), 180, 25), 'Direction, no cell body: B (moving left) is hue 180', [hue(c.B.ringPx), c.B.ringPx]);
  }
  text = await legendText(page);
  check(/Direction: no cell body/.test(text) && /Hue shows growth angle/.test(text), 'legend names the compass, and that there is no cell body', text.slice(0, 160));
  const noSafe = await layersSwitch(page, 'Colour-blind safe');
  check(!noSafe.shown, 'no colour-blind switch without a cell body');
  await closeLayers(page);

  // Item 3: the tracks CSV opens with the calibration lines. It is saved from
  // the File menu's Track table row.
  const pending = page.waitForEvent('download', { timeout: 5000 });
  const trackRow = await fileRow(page, 'tracks');
  await trackRow.save.click();
  const dl = await pending;
  const csv = readFileSync(await dl.path(), 'utf8');
  const lines = csv.split('\n');
  check(lines[0] === '# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)',
    'tracks CSV line 1 says how to skip the calibration lines', lines[0]);
  check(lines[1] === '# pixel_size_um: 0.1 µm (user)', 'tracks CSV line 2 gives the pixel size and its source', lines[1]);
  check(lines[2] === '# frame_interval_s: 1 s (user)', 'tracks CSV line 3 gives the frame interval and its source', lines[2]);
  check(/^track_id,/.test(lines[3] || ''), 'tracks CSV header follows on line 4', (lines[3] || '').slice(0, 40));
  check(page.errors.length === 0, 'no page error (plain page)', page.errors.slice(0, 3));
  await page.close();

  const page2 = await open(bodyPage);
  await frame(page2, 5);
  check(await colourMode(page2) === 'direction', 'cell body: the page opens coloured by Direction');
  blobs = await page2.evaluate(probe);
  c = name(blobs);
  if (c.A && c.B) {
    check(rgbNear(c.A.ringPx, '#5BD88F', 40), 'cell body: A, growing away, is green', c.A.ringPx);
    check(rgbNear(c.B.ringPx, '#D5333A', 40), 'cell body: B, growing toward, is red', c.B.ringPx);
  }
  text = await legendText(page2);
  check(/Direction from cell body/.test(text) && /Away/.test(text) && /Toward/.test(text), 'legend says direction from the cell body: away, and toward', text.slice(0, 160));
  const safeSw = await layersSwitch(page2, 'Colour-blind safe');
  check(safeSw.shown, 'colour-blind switch shown with a cell body');
  await safeSw.sw.first().click();
  await closeLayers(page2);
  await page2.waitForTimeout(400);
  blobs = await page2.evaluate(probe);
  c = name(blobs);
  if (c.A && c.B) {
    check(rgbNear(c.A.ringPx, '#56B4E9', 40), 'colour-blind safe: A is blue', c.A.ringPx);
    check(rgbNear(c.B.ringPx, '#E69F00', 40), 'colour-blind safe: B is orange', c.B.ringPx);
  }
  check(page2.errors.length === 0, 'no page error (cell-body page)', page2.errors.slice(0, 3));
  await page2.close();

  const page4 = await open(rowsPage);
  await frame(page4, 5);
  text = await legendText(page4);
  // V1: with a cell body and trusted links the page opens in Direction, its
  // key in force before any control is touched.
  check(await colourMode(page4) === 'direction',
    'cell body and table rows: the page opens coloured by Direction');
  check(/Away · 50%/.test(text), 'and its key is on screen from the start', text.slice(0, 160));
  // A person's own choice wins, and is kept when the page shows a new result.
  await colour(page4, 'track');
  await page4.evaluate(() => {
    const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    window.mtrackViewer.update(bundle);
  });
  await page4.waitForSelector('.slider-row .counter-btn', { timeout: 20000 });
  await page4.waitForTimeout(600);
  check(await colourMode(page4) === 'track',
    'a colouring the person picked is kept when a new result is shown');
  await colour(page4, 'direction');
  await frame(page4, 5);
  blobs = await page4.evaluate(probe);
  c = name(blobs);
  if (c.A && c.B) {
    check(rgbNear(c.A.ringPx, '#D5333A', 40), 'table rows: A, classified toward, is red whatever its ends say', c.A.ringPx);
    check(rgbNear(c.B.ringPx, '#5BD88F', 40), 'table rows: B, classified away, is green', c.B.ringPx);
  }
  text = await legendText(page4);
  check(/Away · 50%/.test(text), 'legend gives the rows\' away share (1 of 2)', text.slice(0, 160));
  // Movie pixel (24, 24), placed from A (x 18, y 12) and B (x 30, y 36) on frame 5.
  const plus = c.A && c.B ? await page4.evaluate(([ax, ay, bx]) => {
    const ov = document.querySelector('#mtrack-app canvas.overlay');
    const img = document.querySelector('#mtrack-app canvas.image');
    const dpr = img.width / img.getBoundingClientRect().width;
    const s = (bx - ax) / 12;
    const px = (ax + 6 * s) * dpr, py = (ay + 12 * s) * dpr;
    const d = ov.getContext('2d').getImageData(0, 0, ov.width, ov.height).data;
    let best = [0, 0, 0, 0];
    for (let y = Math.round(py - 3 * dpr); y <= Math.round(py + 3 * dpr); y++) {
      for (let x = Math.round(px - 3 * dpr); x <= Math.round(px + 3 * dpr); x++) {
        const k = (y * ov.width + x) * 4;
        if (d[k] + d[k + 1] + d[k + 2] > best[0] + best[1] + best[2] && d[k + 3] > 150) best = [d[k], d[k + 1], d[k + 2], d[k + 3]];
      }
    }
    return best;
  }, [c.A.x, c.A.y, c.B.x]) : [0, 0, 0, 0];
  check(plus[3] > 150 && plus[0] > 200 && plus[1] > 200 && plus[2] > 200, 'a white plus marks the cell body under Direction', plus);
  check(page4.errors.length === 0, 'no page error (table-rows page)', page4.errors.slice(0, 3));
  await page4.close();

  // At the panel's sizes (832 x 788 is the Claude Science side panel; 660 x 725
  // and 604 x 429 are the panel itself, tall and short) the colour key is on
  // the image, inside the window and above the frame slider, in every colouring
  // that has a key, and the page does not scroll. Track colours identify
  // individual tracks, so the strip stays hidden in that mode.
  for (const [w, h] of [[832, 788], [660, 725], [604, 429]]) {
    const small = await browser.newContext({ viewport: { width: w, height: h } });
    const p5 = await small.newPage();
    await p5.goto(pathToFileURL(rowsPage).href);
    await p5.waitForSelector('.slider-row .counter-btn', { timeout: 60000 });
    await p5.waitForTimeout(600);
    for (const mode of ['direction', 'speed', 'track']) {
      await openLayers(p5);
      await p5.selectOption('select[aria-label="Colour tracks by"]', mode);
      await closeLayers(p5);
      await p5.waitForTimeout(300);
      const box = await p5.evaluate(() => {
        const strip = document.querySelector('.legend-strip');
        // The first part a person sees, including the heading.
        const key = [...document.querySelectorAll('.legend-strip .legend > *')].find((e) => e.getBoundingClientRect().width > 0);
        const bar = document.querySelector('.slider-row');
        const st = document.querySelector('#mtrack-app .stage').getBoundingClientRect();
        const k = key && getComputedStyle(strip).display !== 'none' ? key.getBoundingClientRect() : null;
        const b = bar ? bar.getBoundingClientRect() : null;
        return { keyTop: k ? k.top : null, keyBottom: k ? k.bottom : null, keyLeft: k ? k.left : null, keyRight: k ? k.right : null,
          barTop: b ? b.top : null, stage: [st.left, st.top, st.right, st.bottom],
          stripShown: !!strip && getComputedStyle(strip).display !== 'none',
          scrolled: window.scrollY, text: key ? key.textContent.slice(0, 40) : '' };
      });
      const at = w + ' x ' + h + ', ' + mode;
      if (mode === 'track') {
        check(!box.stripShown, at + ': Track colours show no key strip', box);
        continue;
      }
      check(box.keyBottom !== null && box.keyTop >= 0 && box.keyBottom <= box.barTop && box.scrolled === 0,
        at + ': the first key row is above the frame slider', box);
      check(box.keyLeft >= box.stage[0] - 0.5 && box.keyRight <= box.stage[2] + 0.5 && box.keyTop >= box.stage[1] - 0.5 && box.keyBottom <= box.stage[3] + 0.5,
        at + ': the key lies inside the image pane', box);
    }
    const sc = await pageScrolls(p5);
    check(!sc.x && !sc.y, w + ' x ' + h + ': the page does not scroll', sc);
    await small.close();
  }

  if (withheld) {
    const page3 = await open(withheld);
    const t3 = await legendText(page3);
    const links = await layerKeyRow(page3, '.links-row');
    check(/Links unreliable here/.test(links), 'withheld-for-linking page: the key row in Layers says links unreliable', links);
    check(await colourMode(page3) === 'track' && /Track: links unreliable/.test(t3),
      'withheld-for-linking page: opens in Track, and the key says why', t3.slice(0, 160));
    await colour(page3, 'direction');
    const t4 = await legendText(page3);
    check(!/Hue shows growth angle|Away/.test(t4), 'withheld-for-linking page: no direction colours', t4.slice(0, 160));
    check(/Direction: links unreliable/.test(t4), 'withheld-for-linking page, Direction: the key says why the marks are grey', t4.slice(0, 160));
    check(page3.errors.length === 0, 'no page error (withheld page)', page3.errors.slice(0, 3));
    await page3.close();
  }
} catch (err) {
  check(false, 'comet key check ran to the end', String(err && err.message ? err.message : err).slice(0, 300));
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL comet key check: ' + failures.length + ' failure(s)\n');
  process.exit(1);
}
process.stdout.write('PASS comet key check\n');

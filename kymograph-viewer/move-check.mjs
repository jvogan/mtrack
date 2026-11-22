#!/usr/bin/env node
// Moving a line on a built kymograph page hands back a line for the chat.
//
//   1. The Line tool opens a box with the request: an mtrack
//      mark whose line is the shown line's own points,
//      x before y in source pixels, and a note asking to redraw that line.
//      The check reads it back as mt_kymograph's mode "line" and lines_yx;
//   2. dragging the start and the end puts those pixels in the box;
//   3. arrow keys move the chosen point, Enter picks the next one;
//   4. "Add bend" and pressing the line each add a point;
//   5. "Reset" brings back the opening points, "Done" closes the box.
//
// Usage: node kymograph-viewer/move-check.mjs PAGE.html [--dpr 2] [--out ARGS.json]
// --out writes {mode, lines_yx} after the two drags, for a real mt_kymograph call.

import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from '../viewer/lib/browser.mjs';

const args = process.argv.slice(2);
const page = args.find((a, i) => !a.startsWith('--') && !['--dpr', '--out'].includes(args[i - 1]));
if (!page) {
  process.stderr.write('usage: node kymograph-viewer/move-check.mjs PAGE.html [--dpr 2] [--out ARGS.json]\n');
  process.exit(2);
}
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : null);
const dpr = Number(option('--dpr') || 1);
const out = option('--out');
const loaded = await loadPlaywright(import.meta.url);
if (!loaded.module) {
  noBrowser({
    label: 'kymograph move check',
    reason: loaded.reason,
    allowSkip: args.includes('--allow-skip'),
    gap: 'moving a kymograph line was not checked.',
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
const record = JSON.parse(/<script[^>]*type="application\/json"[^>]*>([\s\S]*?)<\/script>/.exec(html)[1]);
const H = record.source.height_px;
const W = record.source.width_px;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 }, deviceScaleFactor: dpr, offline: true,
  });
  await context.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: (text) => { window.copied = text; return Promise.resolve(); } },
    });
  });
  const tab = await context.newPage();
  const errors = [];
  tab.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
  await tab.goto(pathToFileURL(resolve(page)).href);
  await tab.waitForSelector('canvas.mk-projection', { timeout: 120000 });
  await tab.waitForTimeout(800);
  const shown = await tab.evaluate(() => [...document.querySelectorAll('.mk-roi')]
    .indexOf(document.querySelector('.mk-roi[aria-current="true"]')));
  const roi = record.rois[Math.max(0, shown)];
  const remount = () => tab.evaluate(async (record) => {
    const root = document.querySelector('.mk-app');
    const canvas = root.querySelector('.mk-projection');
    await window.MTrackKymograph.mount(root, record);
    return {
      same: canvas === root.querySelector('.mk-projection'),
      dirty: root.dataset.unsavedReview,
      reason: root.querySelector('.mk-alert')?.textContent,
    };
  }, record);
  // The mark's line, "x X, y Y to x X, y Y ... px", read back as [y, x] pairs.
  const box = () => tab.evaluate(() => {
    const code = document.querySelector('.mk-move code');
    if (!code) return null;
    const [sentence, detail = '', note = ''] = code.textContent.split('\n');
    const shape = /^all frames · line (.+) px \(\d+\.\d px(?:, \d+\.\d µm)?\)$/.exec(detail);
    const pts = shape ? shape[1].split(' to ').map((vertex) => {
      const xy = /^x (-?\d+\.\d), y (-?\d+\.\d)$/.exec(vertex);
      return xy ? [Number(xy[2]), Number(xy[1])] : null;
    }) : [];
    return { sentence, note, args: { mode: 'line', lines_yx: pts.every(Boolean) && pts.length ? [pts] : [] } };
  });
  // The canvas position of source pixel [y, x], as the page draws it.
  const at = async ([y, x]) => {
    const r = await tab.locator('canvas.mk-projection').boundingBox();
    const scale = Math.min(r.width / W, r.height / H);
    const x0 = (r.width - W * scale) / 2;
    const y0 = (r.height - H * scale) / 2;
    return { x: r.x + x0 + (x + 0.5) * scale, y: r.y + y0 + (y + 0.5) * scale };
  };
  const drag = async (from, to) => {
    const a = await at(from);
    const b = await at(to);
    await tab.mouse.move(a.x, a.y);
    await tab.mouse.down();
    await tab.mouse.move((a.x + b.x) / 2, (a.y + b.y) / 2, { steps: 4 });
    await tab.mouse.move(b.x, b.y, { steps: 4 });
    await tab.mouse.up();
  };
  const copyFiji = async () => {
    await tab.getByRole('button', { name: 'Fiji', exact: true }).click();
    await tab.getByRole('menuitem', { name: 'Copy for ImageJ' }).click();
    return tab.evaluate(() => window.copied);
  };
  const fijiPath = (points) => {
    const xs = points.map((point) => point[1].toFixed(1));
    const ys = points.map((point) => point[0].toFixed(1));
    return points.length === 2
      ? `makeLine(${xs[0]}, ${ys[0]}, ${xs[1]}, ${ys[1]});`
      : `makeSelection("polyline", newArray(${xs.join(', ')}), newArray(${ys.join(', ')}));`;
  };

  check(await box() === null, 'the box is closed until the person asks for it');
  await tab.getByRole('button', { name: 'Line', exact: true }).click();
  const first = await box();
  // Not rounded to whole pixels: the text has one decimal, as Copy for chat's.
  const tenth = (v) => Number(v.toFixed(1));
  const original = roi.vertices_yx.map((point) => point.map(tenth));
  const pts0 = first && first.args.lines_yx[0];
  check(first && first.args.mode === 'line' && first.args.lines_yx.length === 1 && !('movie_path' in first.args) &&
    Object.values(first.args).every((v) => v !== null),
    'the box holds one line in line mode, no empty argument, for the movie the assistant already has', first && first.args);
  check(pts0 && same(pts0[0], original[0]) && same(pts0.at(-1), original.at(-1)),
    'it opens on the shown line\'s own ends, in source pixels', { pts0, original });
  check(same(pts0, original), 'opening Line keeps every path vertex', pts0 && pts0.length);
  const chat = await tab.locator('[data-mark="line"]').textContent();
  const shape = (text) => (/^all frames · line .+? px \([^)]*\)/m.exec(text) || [''])[0];
  const openingMark = await tab.locator('.mk-move code').textContent();
  check(shape(chat) !== '' && shape(chat) === shape(openingMark),
    'opening Line preserves the full path and its length in the copied mark', [shape(chat), shape(openingMark)]);
  check(first && /^mtrack mark [A-Z]{1,3}-moved · /.test(first.sentence) &&
    first.sentence.includes(record.source.filename) && /^note: redraw kymograph line [A-Z]{1,3} /.test(first.note),
  'the mark names the moved line and the movie, and its note asks for a redraw', first && [first.sentence, first.note]);

  const handle = await at(roi.vertices_yx[0]);
  const undo = tab.getByRole('button', { name: 'Undo', exact: true });
  await tab.mouse.click(handle.x + 9, handle.y);
  check(same((await box()).args.lines_yx[0], pts0) && await undo.isDisabled(),
    'clicking inside a handle hit area leaves its vertex and history unchanged');
  await tab.mouse.move(handle.x + 7, handle.y);
  await tab.mouse.down();
  await tab.mouse.move(handle.x + 9, handle.y);
  await tab.mouse.up();
  check(same((await box()).args.lines_yx[0], pts0) && await undo.isDisabled(),
    'a two-CSS-pixel movement still only picks the handle');

  // Drag the start, then the end, to chosen pixels.
  const start = [Math.round(H * 0.2), Math.round(W * 0.25)];
  const end = [Math.round(H * 0.7), Math.round(W * 0.8)];
  await drag(pts0[0], start);
  await drag(pts0[pts0.length - 1], end);
  const moved = await box();
  const pts1 = moved.args.lines_yx[0];
  // A Marks file saves streak decisions but contains no draft line points.
  await tab.getByRole('button', { name: 'File', exact: true }).click();
  const download = tab.waitForEvent('download');
  await tab.getByRole('button', { name: 'Marks file', exact: true }).click();
  await download;
  const movedRemount = await remount();
  check(movedRemount.same && movedRemount.dirty === 'true' && /unsaved line/.test(movedRemount.reason) &&
    same((await box()).args.lines_yx[0], pts1),
  'a host remount preserves a moved line even after the Marks file was saved', movedRemount);
  await tab.locator('.mk-drawer-toggle').click();
  await tab.locator('.mk-projection').press('Meta+z');
  check(same((await box()).args.lines_yx[0].at(-1), pts0.at(-1)), 'undo restores the line endpoint');
  await tab.locator('.mk-projection').press('Meta+Shift+z');
  check(same((await box()).args.lines_yx[0].at(-1), end), 'redo moves the line endpoint again');
  await tab.getByRole('button', { name: 'Copy the moved line for the chat' }).click();
  const movedText = await tab.evaluate(() => window.copied ||
    document.querySelector('.mk-handoff textarea')?.value);
  const movedMark = await tab.locator('.mk-move code').textContent();
  check(movedText?.startsWith('Redraw kymograph line ') &&
    movedText.endsWith('\n\n```text\nFor the assistant\n' + movedMark + '\n```'),
    'the moved line copy wraps the unchanged mark', movedText);
  if (await tab.locator('.mk-handoff').isVisible()) await tab.keyboard.press('Escape');
  await tab.getByRole('button', { name: 'Copy for chat', exact: true }).click();
  check(await tab.evaluate(() => window.copied) === movedText &&
    (await copyFiji()).includes(fijiPath(pts1)),
  'Copy for chat and Fiji both use the displayed moved path');
  check(await tab.locator('.mk-app').getAttribute('data-unsaved-review') === 'false',
    'copying the current line clears the replacement guard for that draft');
  check(same(pts1[0], start) && same(pts1.at(-1), end) && pts1.length === pts0.length,
    'dragging the ends puts the dropped pixels in the box', { start, end, got: [pts1[0], pts1.at(-1)] });
  check(same(pts1.slice(1, -1), pts0.slice(1, -1)), 'dragging the ends leaves every other vertex in place');
  if (out) writeFileSync(out, JSON.stringify(moved.args) + '\n');

  // Keys: Enter picks the next point; arrows move it by one pixel, ten with Shift.
  // The end was dragged last, so Enter twice picks the second point.
  await tab.locator('canvas.mk-projection').focus();
  await tab.keyboard.press('Enter');
  await tab.keyboard.press('Enter');
  await tab.keyboard.press('ArrowRight');
  await tab.keyboard.press('Shift+ArrowDown');
  const keyed = (await box()).args.lines_yx[0];
  const keyedEnd = [tenth(Math.min(pts1[1][0] + 10, H - 1)), tenth(Math.min(pts1[1][1] + 1, W - 1))];
  check(same(keyed[1], keyedEnd) && same(keyed[0], start),
    'Enter picks the next point and the arrow keys move it', { before: pts1[1], after: keyed[1] });

  await tab.getByRole('button', { name: 'Add bend' }).click();
  const bent = (await box()).args.lines_yx[0];
  check(bent.length === keyed.length + 1, 'Add bend adds a point', bent.length);

  // Pressing on the line halfway along its longest stretch adds a bend there.
  let k = 1;
  for (let i = 1; i < bent.length; i++) {
    const len = (j) => Math.hypot(bent[j][0] - bent[j - 1][0], bent[j][1] - bent[j - 1][1]);
    if (len(i) > len(k)) k = i;
  }
  const mid = [Math.round((bent[k - 1][0] + bent[k][0]) / 2), Math.round((bent[k - 1][1] + bent[k][1]) / 2)];
  const m = await at(mid);
  await tab.mouse.move(m.x, m.y);
  await tab.mouse.down();
  await tab.mouse.up();
  const pressed = (await box()).args.lines_yx[0];
  check(pressed.length === bent.length + 1 && Math.abs(pressed[k][0] - mid[0]) <= 1 && Math.abs(pressed[k][1] - mid[1]) <= 1,
    'pressing the line adds a bend where it was pressed', { mid, got: pressed[k] });

  // Off the movie, a point stops at the edge.
  await drag(pressed[0], [0, 0]);
  const edge = await at([0, 0]);
  await tab.mouse.move(edge.x, edge.y);
  await tab.mouse.down();
  await tab.mouse.move(edge.x - 40, edge.y - 40, { steps: 3 });
  await tab.mouse.up();
  const clamped = (await box()).args.lines_yx[0][0];
  check(same(clamped, [0, 0]), 'a point dragged off the movie stays on its edge', clamped);

  await tab.getByRole('button', { name: 'Reset' }).click();
  check(same((await box()).args.lines_yx[0], pts0), 'Reset brings back the opening points');

  await tab.getByRole('button', { name: 'Done' }).click();
  check(await box() === null && await tab.getByRole('button', { name: 'Pick', exact: true }).getAttribute('aria-pressed') === 'true',
    'Done closes the box');
  await tab.getByRole('button', { name: 'Line', exact: true }).click();
  await tab.getByRole('button', { name: 'New line', exact: true }).click();
  check((await tab.locator('.mk-statusline').innerText()).includes('Click the start, then the end'),
    'a new line names the next two clicks');
  const copyNew = tab.getByRole('button', { name: 'Copy the new line for the chat' });
  const copyChat = tab.getByRole('button', { name: 'Copy for chat', exact: true });
  check(await copyNew.isDisabled(), 'a new line needs two points before copy');
  check(await copyChat.isDisabled() && /two different points/.test(await copyChat.getAttribute('title')),
    'Copy for chat is off and explains why before there is a new path');
  const previousCopy = await tab.evaluate(() => window.copied);
  const dot = await at(start);
  await tab.mouse.click(dot.x, dot.y);
  check(await copyChat.isDisabled(), 'one point cannot be copied as a new line');
  await tab.mouse.click(dot.x, dot.y);
  await tab.locator('.mk-projection').press('c');
  check(await copyChat.isDisabled() && await tab.evaluate(() => window.copied) === previousCopy,
    'two coincident points keep Copy for chat and c blocked');
  await tab.getByRole('button', { name: 'Reset' }).click();
  await drag(start, end);
  const drawn = await box();
  check(drawn && same(drawn.args.lines_yx, [[start, end]]) &&
    /^mtrack mark [A-Z]{1,3}-new · /.test(drawn.sentence) &&
    /^note: make a kymograph along this new path/.test(drawn.note) &&
    await copyNew.isEnabled(), 'drawing a new line makes a new request at those source pixels', drawn);
  const newRemount = await remount();
  check(newRemount.same && newRemount.dirty === 'true' && same((await box()).args, drawn.args),
    'a host remount keeps a new line that has not been copied', newRemount);
  await tab.locator('.mk-drawer-toggle').click();
  check(await copyChat.isEnabled() && !/two different points/.test(await copyChat.getAttribute('title')),
    'two distinct points enable Copy for chat and clear its blocked tooltip');
  await copyChat.click();
  check(await tab.evaluate(() => window.copied?.includes('Make a kymograph along this new line')),
    'Copy for chat hands off the new path once it is ready');
  check((await copyFiji()).includes(fijiPath(drawn.args.lines_yx[0])),
    'Fiji uses the same new path as the chat request');
  await tab.locator('.mk-projection').press('Escape');
  check(await box() === null &&
    await tab.getByRole('button', { name: 'Pick', exact: true }).getAttribute('aria-pressed') === 'true',
    'Escape closes the new line and returns to Pick');
  await tab.getByRole('button', { name: 'Enlarge movie', exact: true }).click();
  await tab.keyboard.press('Escape');
  check(await tab.locator('.mk-app').getAttribute('data-movie') !== 'big',
    'Escape returns from the enlarged movie');
  check(errors.length === 0, 'no page error', errors.slice(0, 3));
  await context.close();
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL kymograph move check: ' + failures.length + ' of ' + checks + ' checks failed\n');
  process.exit(1);
}
process.stdout.write('PASS kymograph move check: ' + checks + ' checks\n');

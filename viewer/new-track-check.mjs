#!/usr/bin/env node
// A person adds the comet the tracker missed, in a real built viewer.
//
// `python/tests/test_curation_new_track.py` holds the replay rules: it runs
// `curate.js` under Node and checks that Python applies what the viewer saves.
// It cannot see the page. This gate opens a built viewer in Chromium and
// checks what a person sees and does:
//
//   1. `a` arms New track without a selected track, and the page says so in
//      words; the status line's Add reads pressed (its stop control), names
//      New track, and the stage shows placement;
//   2. a click on the movie creates the track, selects it, steps one frame and
//      stays armed; three more clicks and an Enter at the crosshair trace it
//      to five points on five consecutive frames;
//   3. Esc ends tracing and says how many points the track has;
//   4. undo removes the last point and redo puts it back; undo of the
//      creation removes the track, redo restores it;
//   5. the saved log holds one new_track (no track_id) and four add_point
//      operations, and Python's strict apply_curation, run on the page's own
//      result, puts the same five points on the same frames as the page's
//      Points CSV;
//   6. no page error, no network request, no horizontal overflow at 1360,
//      740 (the Claude Science side pane), 420 and 390 px; at 660 x 725 and
//      604 x 429 (the host's sizes) the page does not scroll and the status
//      line's content fits its box, clear of the host's button in the short
//      panel.
//
// The drawer is closed until a tab opens it, editing is live
// with no Curate mode, New track is `a` with nothing picked (`t` keeps a
// drawn mark), its stop control is the status line's Add, the curation log
// and the Points CSV are saved from the title row's File menu (the log under
// its "More"; the first Save asks for the curator's name), and replies are
// the status line's, for 6 s.
//
// Usage:
//   node viewer/new-track-check.mjs [--allow-skip] [--python PATH] <viewer.html>
//
// Python is PATH, else $MTRACK_PYTHON, else .venv/bin/python, else python3,
// with PYTHONPATH set to this checkout's python/src.

import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
let python = null;
const files = [];
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--allow-skip') continue;
  if (argv[i] === '--python') { python = argv[++i]; continue; }
  files.push(argv[i]);
}
if (files.length !== 1) {
  process.stderr.write('usage: node viewer/new-track-check.mjs [--allow-skip] [--python PATH] <viewer.html>\n');
  process.exit(2);
}
const file = resolve(files[0]);
if (!existsSync(file)) {
  process.stdout.write('FAIL ' + basename(file) + ': file does not exist\n');
  process.exit(1);
}
python = python || process.env.MTRACK_PYTHON?.trim() ||
  (existsSync(join(REPO, '.venv', 'bin', 'python')) ? join(REPO, '.venv', 'bin', 'python') : 'python3');

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'new track check',
    reason: playwright.reason,
    allowSkip,
    gap: 'adding a missed comet in the page was not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write('new track check: browser from ' + playwright.from + '\n');

const failures = [];
function check(condition, message) {
  if (!condition) failures.push(message);
  process.stdout.write((condition ? '  ok   ' : '  FAIL ') + message + '\n');
}

/**
 * Python's strict replay of `log` on the page's own result, and the created
 * track's points. Python reads the result from the bundle text in the HTML
 * itself: a round trip through JavaScript would respell 2.0 as 2 and change
 * the result identity the log is bound to.
 */
function applyInPython(htmlPath, log, trackId) {
  const dir = mkdtempSync(join(tmpdir(), 'mtrack-new-track-'));
  const resultPath = join(dir, 'result.json');
  const logPath = join(dir, 'log.json');
  writeFileSync(logPath, JSON.stringify(log));
  const script = [
    'import json, re, sys',
    'from pathlib import Path',
    'from mtrack import curation',
    'from mtrack.io import read_result',
    'html = Path(sys.argv[4]).read_text(encoding="utf-8")',
    'text = re.search(r\'<script[^>]*id="mtrack-bundle"[^>]*>(.*?)</script>\', html, re.S).group(1)',
    'Path(sys.argv[1]).write_text(json.dumps(json.loads(text)["result"]), encoding="utf-8")',
    'result = read_result(sys.argv[1])',
    'log = curation.read_curation(sys.argv[2])',
    'tid = int(sys.argv[3])',
    'curated = curation.apply_curation(result, log)',
    'pts = curated.points[curated.points["track_id"] == tid].sort_values("frame")',
    'stats = curated.track_stats[curated.track_stats["track_id"] == tid]',
    'print(json.dumps({',
    '  "frames": [int(f) for f in pts["frame"]],',
    '  "ys": [round(float(v), 4) for v in pts["y_px"]],',
    '  "xs": [round(float(v), 4) for v in pts["x_px"]],',
    '  "det_ids": [int(v) for v in pts["det_id"]],',
    '  "gaps": [bool(v) for v in pts["gap"]],',
    '  "status": str(stats["status"].iloc[0]),',
    '  "n_points": int(stats["n_points"].iloc[0]),',
    '  "created": curated.params["curation"].get("created_track_ids"),',
    '  "n_tracks_created": curated.qc["curation"]["n_tracks_created"],',
    '}))',
  ].join('\n');
  const run = spawnSync(python, ['-c', script, resultPath, logPath, String(trackId), htmlPath], {
    env: { ...process.env, PYTHONPATH: join(REPO, 'python', 'src') },
    encoding: 'utf8',
  });
  if (run.status !== 0) throw new Error('Python refused the saved log: ' + (run.stderr || run.error));
  return JSON.parse(run.stdout.trim().split('\n').at(-1));
}

function parseCsv(text) {
  // Exported CSVs open with three '#' calibration lines; the header follows.
  const [header, ...lines] = text.trim().split('\n').filter((line) => !line.startsWith('#'));
  const names = header.split(',');
  return lines.map((line) => Object.fromEntries(line.split(',').map((v, i) => [names[i], v])));
}

// Single-process for the same reason as save-seam.mjs: the managed macOS
// workspace denies Chromium's child-process rendezvous.
const browser = await playwright.module.chromium.launch({ args: ['--single-process'] });
const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1100, height: 860 } });
const page = await context.newPage();
const pageErrors = [];
const external = [];
page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
page.on('console', (m) => { if (m.type() === 'error') pageErrors.push(m.text()); });
page.on('request', (r) => { if (!/^(file|data|blob):/.test(r.url())) external.push(r.url()); });

// The status line's reply, not its hint; a reply clears after 6 s, so it is
// read straight after the action.
const say = () => page.evaluate(() => document.querySelector('.curate-say .say-text')?.textContent || '');
const frame = () => page.evaluate(() => Number(document.querySelector('input[type=range].scrub').value));
const selected = () => page.evaluate(() => {
  const row = document.querySelector('.tr.sel');
  return row ? Number(row.getAttribute('data-id')) : null;
});
// Add in the status line carries the armed state: it shows
// only while placement is on, as the way to stop it, and the picked-track
// label reads "New track" while a new one waits for its first click.
const ADD = '.pick-box .pick-act[aria-label^="Add a point"]';
const armed = () => page.evaluate((sel) => {
  const add = document.querySelector(sel);
  return {
    pressed: add ? add.getAttribute('aria-pressed') : 'missing',
    shown: !!add && !add.hidden && add.getClientRects().length > 0,
    label: document.querySelector('.pick-box .pick-label')?.textContent || '',
    placing: document.querySelector('.placing') !== null,
  };
}, ADD);
const mod = process.platform === 'darwin' ? 'Meta' : 'Control';
const fsPromises = await import('node:fs/promises');
async function download(click) {
  const [item] = await Promise.all([page.waitForEvent('download'), click()]);
  return fsPromises.readFile(await item.path(), 'utf8');
}

const FILE_BUTTON = '.hdr button.file-btn';
const FILE_MENU = '#mtrack-app .popover.file-pop';
const saveIn = (id) => FILE_MENU + ' .xrow[data-export="' + id + '"] > button:first-of-type';
const UNDO = '.toolstrip button[aria-label="Undo"]';

/** The drawer at its Tracks tab: closed by default, opened by
 *  its tab; the open tab clicked again would close it. In the short panel
 *  (under 560 px tall) the closed drawer's tabs are hidden and the rail's
 *  Results button opens it. */
async function openTracks() {
  const open = await page.evaluate(() =>
    !!document.querySelector('#mtrack-app.drawer-open')
      && document.querySelector('#tab-tracks')?.getAttribute('aria-selected') === 'true');
  if (!open && !(await page.locator('#tab-tracks').isVisible())) {
    await page.locator('.toolstrip button.strip-results').click();
    await page.locator('#tab-tracks').waitFor({ state: 'visible', timeout: 2000 });
  }
  if (!open) await page.locator('#tab-tracks').click();
  await page.waitForSelector('div.tr', { state: 'visible', timeout: 10000 });
}

/** The title row's File menu, and its "More" for the curation log. */
async function openFileMenu(more = false) {
  const menu = page.locator(FILE_MENU);
  if (!(await menu.isVisible())) {
    await page.locator(FILE_BUTTON).click();
    await menu.waitFor({ state: 'visible', timeout: 2000 });
  }
  if (more) {
    const details = page.locator(FILE_MENU + ' details.file-more');
    if (!(await details.evaluate((node) => node.open))) await details.locator('summary').click();
  }
}

async function closeFileMenu() {
  if (await page.locator(FILE_MENU).isVisible()) await page.locator(FILE_BUTTON).click();
  await page.locator(FILE_MENU).waitFor({ state: 'hidden', timeout: 2000 });
}

/** The curation log, saved from File > More. The first Save of a page asks
 *  for the curator's name and saves nothing; the name is typed and Save
 *  pressed again, as a person does. The name goes in the log's `curator`,
 *  never in an operation's `author`. */
let curatorNamed = false;
async function saveLog() {
  await openFileMenu(true);
  const save = page.locator(saveIn('curation'));
  if (!curatorNamed) {
    await save.click();
    const name = page.locator(FILE_MENU + ' .file-curator input');
    await name.waitFor({ state: 'visible', timeout: 2000 });
    await name.fill('new-track gate');
    curatorNamed = true;
  }
  const text = await download(() => save.click());
  await closeFileMenu();
  return text;
}

async function load() {
  await page.goto(pathToFileURL(file).href, { waitUntil: 'load' });
  await page.waitForSelector('div.tr', { state: 'attached', timeout: 10000 });
  curatorNamed = false;
  await openTracks();
}

try {
  await load();
  const bundle = await page.evaluate(() => JSON.parse(document.getElementById('mtrack-bundle').textContent));
  const result = bundle.result;
  const newId = Math.max(...result.tracks.map((t) => t.id)) + 1;
  const nFrames = result.source.n_frames;

  // ── 1. arm it ─────────────────────────────────────────────────────────
  // Editing is available as soon as a track is selected.
  const start = Math.min(3, nFrames - 6);
  await page.evaluate((f) => {
    const scrub = document.querySelector('input[type=range].scrub');
    scrub.value = String(f);
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  }, start);
  check((await selected()) === null, 'no track is selected before New track');
  await page.keyboard.press('a');
  let said = await say();
  check(new RegExp('New track: click the missed comet at frame ' + start).test(said) && /Esc ends/.test(said),
    'the page says in words that New track is armed, and at which frame: ' + JSON.stringify(said));
  let state = await armed();
  check(state.shown && state.label === 'New track' && state.placing,
    'the status line names New track, shows Add (the stop control), and the stage shows placement: ' +
    JSON.stringify(state));
  check(state.pressed === 'true', 'Add reads pressed (aria-pressed) while New track is armed: ' +
    JSON.stringify(state));
  // Add reads pressed in weight while armed, and no text in the status line,
  // which took over the curation bar's controls, is under the 13 px floor.
  const look = await page.evaluate((sel) => {
    const add = document.querySelector(sel);
    const small = [...document.querySelectorAll('.statusline *, .pick-box *')]
      .filter((n) => !n.childElementCount && (n.textContent || '').trim() && n.getClientRects().length &&
        parseFloat(getComputedStyle(n).fontSize) < 13)
      .map((n) => n.textContent.trim() + ' ' + getComputedStyle(n).fontSize);
    return { weight: add ? getComputedStyle(add).fontWeight : null, small };
  }, ADD);
  check(Number(look.weight) >= 600, 'Add is drawn pressed (weight 600 or more) while New track is armed: ' +
    JSON.stringify(look));
  check(!look.small.length, 'no status-line text is under 13 px: ' + JSON.stringify(look));

  // ── 2. trace it ───────────────────────────────────────────────────────
  // The fitted movie is centred in the stage, so points a few pixels from its
  // centre lie inside the image.
  const box = await page.locator('.stage').boundingBox();
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  await page.mouse.click(cx, cy);
  said = await say();
  check((await selected()) === newId && (await frame()) === start + 1,
    'the first click creates track ' + newId + ', selects it and steps to frame ' + (start + 1));
  check(new RegExp('Created track ' + newId + ' at frame ' + start).test(said) &&
    new RegExp('Tracing track ' + newId + ': click the comet at frame ' + (start + 1)).test(said),
  'the page says the track was created and what the next click does: ' + JSON.stringify(said));
  state = await armed();
  check(state.pressed === 'true' && state.placing, 'placement stays armed after the first click');
  for (let k = 1; k <= 3; k++) {
    await page.mouse.click(cx + 6 * k, cy + 2 * k);
  }
  check((await frame()) === start + 4, 'three more clicks add three frames and step to frame ' + (start + 4));
  // The crosshair follows the pointer. Enter places it, and Left and Right
  // step frames.
  await page.mouse.move(cx + 24, cy + 8);
  await page.keyboard.press('Enter');
  check((await frame()) === start + 5, 'Enter at the crosshair adds the fifth point');
  const rowTitle = await page.getAttribute('.tr[data-id="' + newId + '"]', 'title');
  check(/created in curation for a missed comet/.test(rowTitle || ''),
    'the track\'s row says it was created in curation: ' + JSON.stringify(rowTitle));

  // ── 3. end it ─────────────────────────────────────────────────────────
  await page.keyboard.press('Escape');
  said = await say();
  check(new RegExp('Tracing ended\\. Track ' + newId + ' has 5 points').test(said),
    'Esc ends tracing and says how many points the track has: ' + JSON.stringify(said));
  state = await armed();
  check(state.pressed === 'false' && !state.shown && !state.placing,
    'Add is released (and, its job done, hidden) and placement is off: ' + JSON.stringify(state));
  check((await selected()) === newId, 'the created track stays selected');

  // ── 4. undo and redo ──────────────────────────────────────────────────
  // The points the log gives the track, read from a fresh save each time.
  const pointCount = async () => {
    const saved = JSON.parse(await saveLog());
    return saved.operations.filter((op) => op.op === 'add_point' && op.track_id === newId).length + 1;
  };
  await page.keyboard.press(mod + '+z');
  said = await say();
  check(/Undid add point on track/.test(said) && (await pointCount()) === 4,
    'undo removes the last point: ' + JSON.stringify(said));
  await page.keyboard.press(mod + '+Shift+z');
  check((await pointCount()) === 5, 'redo puts it back');
  for (let k = 0; k < 5; k++) await page.keyboard.press(mod + '+z');
  said = await say();
  const gone = await page.evaluate((id) => !document.querySelector('.tr[data-id="' + id + '"]'), newId);
  check(new RegExp('Undid new track ' + newId).test(said) && gone,
    'undoing the creation removes the track: ' + JSON.stringify(said));
  for (let k = 0; k < 5; k++) await page.keyboard.press(mod + '+Shift+z');
  check(new RegExp('Redid add point on track ' + newId).test(await say()) && (await pointCount()) === 5,
    'redo restores the track and its four added points');

  // ── 5. what is saved, and what Python makes of it ─────────────────────
  const saved = JSON.parse(await saveLog());
  const kinds = saved.operations.map((op) => op.op);
  check(JSON.stringify(kinds) === JSON.stringify(['new_track', 'add_point', 'add_point', 'add_point', 'add_point']),
    'the saved log holds one new_track and four add_point operations: ' + JSON.stringify(kinds));
  const created = saved.operations[0];
  check(created.new_track_id === newId && created.track_id === undefined && created.frame === start &&
    /^manual_(raw|snapped_to_display_pixels)$/.test(created.point_source) && created.author === undefined,
  'the new_track names its id, carries no track_id or author, and records display-derived provenance');
  check(saved.summary.n_tracks_created === 1 && saved.summary.n_points_added === 4 &&
    saved.summary.source_resolution_groundtruth_eligible === false,
  'the saved summary counts one created track and four added points');
  check(!saved.track_status[String(newId)], 'the created track is unreviewed until someone verifies it');

  await openFileMenu();
  const csv = parseCsv(await download(() => page.click(saveIn('points'))))
    .filter((row) => Number(row.track_id) === newId);
  await closeFileMenu();
  const python = applyInPython(file, saved, newId);
  const frames = Array.from({ length: 5 }, (_, k) => start + k);
  check(JSON.stringify(python.frames) === JSON.stringify(frames),
    'Python puts the created track on frames ' + frames.join(', ') + ': ' + JSON.stringify(python.frames));
  check(python.det_ids.every((d) => d === -1) && python.gaps.every((g) => g === false),
    'Python records every point as curator-placed: det_id -1, not a gap');
  check(JSON.stringify(python.created) === JSON.stringify([newId]) && python.n_tracks_created === 1 &&
    python.status === 'unreviewed' && python.n_points === 5,
  'Python lists the track in created_track_ids, unreviewed, with 5 points');
  const same = csv.length === 5 && csv.every((row, k) =>
    Number(row.frame) === python.frames[k] &&
    Math.abs(Number(row.y_px) - python.ys[k]) < 1e-4 &&
    Math.abs(Number(row.x_px) - python.xs[k]) < 1e-4);
  check(same, 'the page\'s Points CSV and Python agree point for point: ' +
    JSON.stringify({ page: csv.map((r) => [r.frame, r.y_px, r.x_px]), python: python.frames.map((f, k) => [f, python.ys[k], python.xs[k]]) }));

  // ── 6. a focused control keeps its keys; undo while tracing ──────────
  // A fresh load. Placement takes Enter from the movie only: Enter on a
  // focused Undo undoes, the arrows on the frame slider move the frame, Enter
  // on the pressed Add (New track's stop control) ends the trace, and a
  // Cmd/Ctrl-click places nothing. Undo while tracing, by key or by the
  // strip's Undo, returns to the undone point's frame, so the next click
  // leaves no hole.
  await load();
  await page.evaluate((f) => {
    const scrub = document.querySelector('input[type=range].scrub');
    scrub.value = String(f);
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  }, start);
  await page.keyboard.press('a');
  const box2 = await page.locator('.stage').boundingBox();
  const mx = box2.x + box2.width / 2;
  const my = box2.y + box2.height / 2;
  await page.mouse.click(mx, my);
  await page.mouse.click(mx + 6, my + 2);
  check((await frame()) === start + 2, 'setup: two clicks trace frames ' + start + ' and ' + (start + 1));
  await page.keyboard.press(mod + '+z');
  said = await say();
  check((await frame()) === start + 1 && new RegExp('click the comet at frame ' + (start + 1)).test(said),
    'undo while tracing returns to frame ' + (start + 1) + ', the undone point\'s frame, and says so: ' +
    JSON.stringify({ frame: await frame(), said }));
  await page.mouse.click(mx + 6, my + 2);
  said = await say();
  check(new RegExp('Added frame ' + (start + 1) + ' to track ' + newId).test(said) &&
    (await frame()) === start + 2,
  'the next click fills frame ' + (start + 1) + ' again, so the trace has no hole: ' + JSON.stringify(said));

  // A mouse click on the strip's Undo undoes the same way while tracing: the
  // movie returns to the frame the trace asks for. Left and Right step frames.
  await page.click(UNDO);
  said = await say();
  check((await frame()) === start + 1 && new RegExp('click the comet at frame ' + (start + 1)).test(said),
    'after a mouse click on Undo the movie is back on frame ' + (start + 1) + ', the undone point\'s ' +
    'frame, and the line asks for it: ' + JSON.stringify({ frame: await frame(), said }));
  await page.mouse.click(mx + 6, my + 2);
  said = await say();
  check(new RegExp('Added frame ' + (start + 1) + ' to track ' + newId).test(said),
    'the click after that fills frame ' + (start + 1) + ', so the trace has no hole: ' + JSON.stringify(said));

  // Undoing a delete puts a point back, so the trace must not ask for a click
  // on that frame, which now has a point.
  await page.evaluate((f) => {
    const scrub = document.querySelector('input[type=range].scrub');
    scrub.value = String(f);
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  }, start + 1);
  await page.keyboard.press('Delete');
  said = await say();
  check(new RegExp('Deleted the point of track ' + newId + ' at frame ' + (start + 1)).test(said),
    'setup: Delete removes the traced track\'s point at frame ' + (start + 1) + ': ' + JSON.stringify(said));
  await page.keyboard.press(mod + '+z');
  said = await say();
  check(/Undid delete point/.test(said) && !/click the comet/.test(said),
    'undoing the delete does not ask for a click on frame ' + (start + 1) + ', which has its point ' +
    'again: ' + JSON.stringify(said));

  await page.focus(UNDO);
  await page.keyboard.press('Enter');
  said = await say();
  check(/Undid add point/.test(said), 'Enter on the focused Undo button undoes: ' + JSON.stringify(said));
  const before = await frame();
  await page.focus('input[type=range].scrub');
  await page.keyboard.press('ArrowRight');
  check((await frame()) === before + 1,
    'ArrowRight on the focused frame slider moves the frame from ' + before + ' to ' + (before + 1) +
    '; it read ' + (await frame()));
  state = await armed();
  check(state.pressed === 'true' && state.shown, 'setup: while tracing, Add shows pressed: ' + JSON.stringify(state));
  await page.focus(ADD);
  await page.keyboard.press('Enter');
  said = await say();
  state = await armed();
  check(/Tracing ended/.test(said) && state.pressed === 'false' && !state.placing,
    'Enter on the pressed Add, New track\'s stop control, ends the trace: ' + JSON.stringify({ said, state }));

  await page.keyboard.press('a');
  const sel = await selected();
  check((await armed()).placing, 'setup: a arms Add point for track ' + sel);
  await page.keyboard.down(mod);
  await page.mouse.click(mx - 30, my - 20);
  await page.keyboard.up(mod);
  state = await armed();
  check(state.placing && (await selected()) === sel,
    'a ' + mod + '-click on the movie leaves Add point armed and track ' + sel + ' selected: ' +
    JSON.stringify({ state, selected: await selected() }));
  await page.keyboard.press('Escape');
  const keysLog = JSON.parse(await saveLog());
  const keyOps = keysLog.operations.map((op) => op.op + '@' + op.frame);
  check(JSON.stringify(keyOps) === JSON.stringify(['new_track@' + start]),
    'Enter on Undo, the slider\'s arrows, Enter on Add and the ' + mod + '-click wrote no ' +
    'operation; the log holds only the created track: ' + JSON.stringify(keyOps));

  // ── 7. layout ─────────────────────────────────────────────────────────
  await openTracks();
  // The Tracks table mounts only the rows that fit. Growing the pane must
  // mount the rows the new height shows, with no scroll or tab switch.
  await page.setViewportSize({ width: 1360, height: 500 });
  await page.waitForTimeout(300);
  // Scrolled to the top, so growing the pane cannot clamp the scroll position
  // and refresh the table through a scroll event; then a tab round trip
  // mounts the window for 500 px whatever the build does.
  await page.evaluate(() => { document.querySelector('.tbl-scroll').scrollTop = 0; });
  await page.waitForTimeout(100);
  await page.click('#tab-summary');
  await page.click('#tab-tracks');
  await page.waitForTimeout(200);
  const small = await page.evaluate(() => document.querySelectorAll('.tbl-rows .tr').length);
  await page.setViewportSize({ width: 1360, height: 2400 });
  await page.waitForTimeout(500);
  const fill = await page.evaluate(() => {
    const box = document.querySelector('.tbl-scroll').getBoundingClientRect();
    const rows = [...document.querySelectorAll('.tbl-rows .tr')];
    const last = rows.at(-1).getBoundingClientRect();
    const total = Number(document.querySelector('[role=grid]').getAttribute('aria-rowcount')) - 1;
    return { mounted: rows.length, total, blankBelow: Math.round(box.bottom - last.bottom) };
  });
  check(small < fill.total, 'setup: at 500 px tall the table mounts ' + small + ' of ' + fill.total + ' rows');
  check(fill.mounted === fill.total || fill.blankBelow <= 0,
    'after the window grows from 500 to 2400 px tall the Tracks table mounts the rows that now fit: ' +
    JSON.stringify(fill));
  check((await selected()) !== null, 'setup: a track is picked, so its actions show in the status line');
  for (const width of [1360, 740, 420, 390]) {
    await page.setViewportSize({ width, height: 860 });
    const wide = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    check(!wide, 'no horizontal overflow at ' + width + ' px with the picked track\'s actions showing');
  }

  // The host's sizes: 660 x 725 is the design target,
  // 604 x 429 the short panel under the chat. The page does not scroll, and
  // the status line's content fits its box: no part of
  // it runs past the line's right edge, and in the short panel it ends 104 px
  // short of the panel's right edge, clear of the host's 100 x 40 px button.
  // Measured at its fullest, a track picked with Add armed (a standing
  // prompt beside Join, Split, Reject and Add), then the reply Esc leaves,
  // with the drawer closed and open.
  const fit = (state) => page.evaluate((state) => {
    const doc = document.documentElement;
    const line = document.querySelector('.statusline');
    const box = line.getBoundingClientRect();
    let right = -Infinity;
    const over = [];
    for (const n of line.querySelectorAll('*')) {
      const r = n.getBoundingClientRect();
      if (!r.width || !r.height || getComputedStyle(n).visibility === 'hidden') continue;
      right = Math.max(right, r.right);
      if (r.right > box.right + 0.5) over.push((n.className || n.tagName) + ' ' + Math.round(r.right));
    }
    return {
      state,
      scroll: [doc.scrollWidth, doc.scrollHeight],
      window: [window.innerWidth, window.innerHeight],
      line: [Math.round(box.left), Math.round(box.right)],
      contentRight: Math.round(right),
      over,
      say: document.querySelector('.curate-say .say-text')?.textContent || '',
    };
  }, state);
  for (const [width, height, short] of [[660, 725, false], [604, 429, true]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(200);
    const seen = [];
    for (const drawer of [false, true]) {
      const isOpen = await page.evaluate(() => !!document.querySelector('#mtrack-app.drawer-open'));
      if (isOpen !== drawer) {
        // The open drawer's own tab closes it, in both arrangements.
        if (drawer) await openTracks();
        else await page.locator('#tab-tracks').click();
        await page.waitForFunction((want) => !!document.querySelector('#mtrack-app.drawer-open') === want,
          drawer, { timeout: 2000 });
      }
      await page.locator('.stage').focus();
      await page.keyboard.press('a');
      seen.push(await fit((drawer ? 'drawer open' : 'drawer closed') + ', Add armed'));
      await page.keyboard.press('Escape');
      seen.push(await fit((drawer ? 'drawer open' : 'drawer closed') + ', reply after Esc'));
    }
    const armedSeen = seen.filter((s) => /Add armed/.test(s.state));
    check(armedSeen.every((s) => /Click where the comet is/.test(s.say)),
      'setup: a with a track picked arms Add at ' + width + ' x ' + height + ': ' +
      JSON.stringify(armedSeen.map((s) => s.say)));
    const scrolls = seen.filter((s) => s.scroll[0] > s.window[0] || s.scroll[1] > s.window[1]);
    check(!scrolls.length, 'the page does not scroll at ' + width + ' x ' + height + ': ' +
      JSON.stringify(scrolls.length ? scrolls : seen.map((s) => s.scroll)));
    const spill = seen.filter((s) => s.over.length);
    check(!spill.length, 'the status line\'s content fits its box at ' + width + ' x ' + height + ': ' +
      JSON.stringify(spill.length ? spill : seen.map((s) => [s.contentRight, s.line[1]])));
    if (short) {
      const late = seen.filter((s) => s.contentRight > s.window[0] - 104);
      check(!late.length, 'in the short panel at ' + width + ' x ' + height + ' the status line\'s content ' +
        'ends at least 104 px short of the right edge, clear of the host\'s button: ' +
        JSON.stringify(late.length ? late : seen.map((s) => s.window[0] - s.contentRight)));
    }
  }
  await page.setViewportSize({ width: 390, height: 860 });
  await openTracks();
  // Tab labels wider than the row (a wide fallback font, such as DejaVu Sans
  // on Linux) must scroll inside the row, not widen the page. Letter spacing
  // widens the labels regardless of font. At 3 px the four short tabs fit
  // inside 390 px, so widen the spacing further to exercise overflow.
  await page.addStyleTag({ content: '.tab, .tab * { letter-spacing: 8px !important; }' });
  await page.waitForTimeout(200);
  const wideTabs = await page.evaluate(() => {
    const tabs = document.querySelector('.tabs');
    return { page: document.documentElement.scrollWidth, window: window.innerWidth,
      row: tabs.clientWidth, labels: tabs.scrollWidth };
  });
  check(wideTabs.labels > wideTabs.window + 1, 'setup: the spaced tab labels are wider than the 390 px ' +
    'window: ' + JSON.stringify(wideTabs));
  check(wideTabs.page <= wideTabs.window + 1,
    'tab labels wider than the row scroll inside it and leave the page at 390 px: ' + JSON.stringify(wideTabs));
  check(!pageErrors.length, 'no page errors: ' + JSON.stringify(pageErrors));
  check(!external.length, 'no network requests: ' + JSON.stringify(external));
} catch (error) {
  failures.push(String(error && error.stack ? error.stack : error));
  process.stdout.write('  FAIL ' + String(error && error.message ? error.message : error) + '\n');
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL new track check — ' + failures.length + ' check(s) failed\n');
  process.exit(1);
}
process.stdout.write('PASS new track check — arm, trace, end, undo, redo, saved log and Python replay\n');

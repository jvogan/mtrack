#!/usr/bin/env node
// A person confirms the assistant's edits in a real built viewer.
//
// `python/tests/test_viewer_authorship.py` holds the replay rules: it runs
// `curate.js` under Node against logs Python's `add_operations` wrote and
// feeds what the viewer saves back to Python's strict replay. It cannot see
// the page. This gate opens a built viewer in Chromium, opens an assistant-
// authored log through the Open log… picker, and checks what a person sees and
// does:
//
//   1. the load message says how many operations the assistant wrote and how
//      many tracks await review, and the review strip says the same;
//   2. the rev column marks a proposal ✓?, an unconfirmed rejection ✕? and a
//      changed track ✎?, each with an accessible name, and the help keys all
//      three;
//   3. n selects the next waiting track and moves the movie to its first frame;
//   4. y and d write a person's operation even when the track already shows
//      the status (a confirmed rejection, a withdrawn proposal);
//   5. undo brings a settled decision back and redo settles it again;
//   6. the saved log and the ground truth count people only: a proposal stays
//      out until confirmed, and the ground truth carries `authorship`;
//   7. no page error, no network request, no horizontal overflow at 650 px
//      and 390 px.
//
// The log is built from the page's own bundle, so any viewer artifact with
// three tracks of three or more points will do.
//
// The drawer is closed until a tab opens it, editing is live
// with no Curate mode, Open log… and the curation log and ground truth rows
// sit under the title row's File menu's "More", confirm is y (c is Copy for
// chat), and replies are the status line's, for 6 s.
//
// Usage:
//   node viewer/assistant-review-check.mjs [--allow-skip] <viewer.html>

import { existsSync } from 'node:fs';
import { basename, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';

const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
const files = argv.filter((a) => a !== '--allow-skip');
if (files.length !== 1) {
  process.stderr.write('usage: node viewer/assistant-review-check.mjs [--allow-skip] <viewer.html>\n');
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
    label: 'assistant review check',
    reason: playwright.reason,
    allowSkip,
    gap: 'confirming assistant edits in the page was not exercised, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write('assistant review check: browser from ' + playwright.from + '\n');

const failures = [];
function check(condition, message) {
  if (!condition) failures.push(message);
  process.stdout.write((condition ? '  ok   ' : '  FAIL ') + message + '\n');
}

// Single-process for the same reason as save-seam.mjs: the managed macOS
// workspace denies Chromium's child-process rendezvous. One context; closing
// a context in this mode closes the browser.
const browser = await playwright.module.chromium.launch({ args: ['--single-process'] });
const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 650, height: 860 } });
const page = await context.newPage();
const pageErrors = [];
const external = [];
page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
page.on('console', (m) => { if (m.type() === 'error') pageErrors.push(m.text()); });
page.on('request', (r) => { if (!/^(file|data|blob):/.test(r.url())) external.push(r.url()); });

// The status line's reply, not its hint; a reply clears after 6 s, so it is
// read straight after the action.
const sayText = () => page.evaluate(() => document.querySelector('.curate-say .say-text')?.textContent || '');
const FILE_BUTTON = '.hdr button.file-btn';
const FILE_MENU = '#mtrack-app .popover.file-pop';
const saveIn = (id) => FILE_MENU + ' .xrow[data-export="' + id + '"] > button:first-of-type';

/** The drawer at its Tracks tab: closed by default, opened by
 *  its tab; the open tab clicked again would close it. */
async function openTracks() {
  const open = await page.evaluate(() =>
    !!document.querySelector('#mtrack-app.drawer-open')
      && document.querySelector('#tab-tracks')?.getAttribute('aria-selected') === 'true');
  if (!open) await page.locator('#tab-tracks').click();
  await page.waitForSelector('div.tr', { state: 'visible', timeout: 10000 });
}

/** The title row's File menu and its "More", where Open log…, the curation
 *  log and ground truth are. */
async function openFileMore() {
  const menu = page.locator(FILE_MENU);
  if (!(await menu.isVisible())) {
    await page.locator(FILE_BUTTON).click();
    await menu.waitFor({ state: 'visible', timeout: 2000 });
  }
  const details = page.locator(FILE_MENU + ' details.file-more');
  if (!(await details.evaluate((node) => node.open))) await details.locator('summary').click();
}

async function closeFileMenu() {
  if (await page.locator(FILE_MENU).isVisible()) await page.locator(FILE_BUTTON).click();
  await page.locator(FILE_MENU).waitFor({ state: 'hidden', timeout: 2000 });
}

/** A File > More row's Save, read back from the download. The curation log's
 *  first Save asks for the curator's name when there is none; the opened log
 *  names one ('Review Check'), so this Save saves at once; were it to ask,
 *  no download would come and the gate would fail here. */
async function saveFromMore(id) {
  await openFileMore();
  const [item] = await Promise.all([
    page.waitForEvent('download', { timeout: 10000 }),
    page.click(saveIn(id)),
  ]);
  const text = await (await import('node:fs/promises')).readFile(await item.path(), 'utf8');
  await closeFileMenu();
  return JSON.parse(text);
}

try {
  await page.goto(pathToFileURL(file).href, { waitUntil: 'load' });
  await page.waitForSelector('div.tr', { state: 'attached', timeout: 10000 });
  await openTracks();

  // ── an assistant-authored log for this page's own result ──────────────
  const bundle = await page.evaluate(() => JSON.parse(document.getElementById('mtrack-bundle').textContent));
  const result = bundle.result;
  const usable = result.tracks
    .filter((t) => t.points.length >= 3)
    .map((t) => ({ id: t.id, frames: t.points.map((p) => p.frame).sort((a, b) => a - b) }))
    .sort((a, b) => a.id - b.id);
  if (usable.length < 3) throw new Error('the artifact needs three tracks with three or more points');
  const [proposed, rejected, changed] = usable;
  const newId = Math.max(...result.tracks.map((t) => t.id)) + 1;
  const at = '2026-11-11T09:00:00Z';
  const author = { kind: 'assistant', name: 'Claude' };
  const log = {
    schema: 'mtrack.curation.v1',
    mtrack_version: result.mtrack_version,
    created_at: at,
    curator: 'Review Check',
    source_result: {
      filename: result.source.filename === undefined ? null : result.source.filename,
      sha256: result.source.sha256 === undefined ? null : result.source.sha256,
      result_id: result.result_id,
      generated_at: result.generated_at,
      n_tracks: result.tracks.length,
    },
    operations: [
      { op: 'verify_track', track_id: proposed.id, at, author },
      { op: 'reject_track', track_id: rejected.id, at, author,
        selection: { batch: 1, criterion: 'frame_span_below', parameters: { frames: 99 } } },
      { op: 'split_track', track_id: changed.id, at_frame: changed.frames[1], new_track_id: newId, at, author },
    ],
    track_status: { [String(rejected.id)]: 'rejected' },
    summary: { n_operations: 3, n_operations_undone: 0 },
  };
  const waitingIds = [proposed.id, rejected.id, changed.id, newId].sort((a, b) => a - b);

  // ── 1. open it ──────────────────────────────────────────────────────────
  // File > More > Open log… opens the file picker.
  await openFileMore();
  const openLog = page.locator(FILE_MENU + ' .file-log button');
  check(await openLog.isVisible() && /Open log/.test(await openLog.textContent()),
    'File > More shows Open log…');
  const [chooser] = await Promise.all([page.waitForEvent('filechooser', { timeout: 5000 }), openLog.click()]);
  await chooser.setFiles({
    name: 'assistant.curation.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(log)),
  });
  await page.waitForFunction(() => /Loaded/.test(document.querySelector('.curate-say .say-text')?.textContent || ''));
  const say = await sayText();
  await closeFileMenu();
  check(/The assistant \(Claude\) wrote 3 of them/.test(say) && /4 tracks await your review/.test(say),
    'the load message names the assistant, its 3 operations and the 4 waiting tracks: ' + JSON.stringify(say));
  const strip = await page.evaluate(() => {
    const s = document.querySelector('.review-strip');
    // The key to the three marks lives in the keyboard-shortcut help.
    return { hidden: s.hidden, text: s.querySelector('.rv-text').textContent, keys: [...document.querySelectorAll('.curate-help .rv-item')].map((k) => k.textContent + '|' + k.title) };
  });
  check(!strip.hidden && /wrote 3 of 3 operations\. 4 tracks await your review/.test(strip.text),
    'the review strip says the same: ' + JSON.stringify(strip.text));
  check(strip.keys.length === 3 && strip.keys.every((k) => /\|.+ by the assistant/.test(k)),
    'the help keys three marks, each with a title: ' + JSON.stringify(strip.keys));

  // ── 2. the marks ──────────────────────────────────────────────────────
  // The table is virtualised, so sort by the rev column: what awaits a
  // person sorts first, and every waiting row is then in the DOM.
  await page.click('.th.pin[aria-label="Review: curation status"]');
  const marks = () => page.evaluate(() => Object.fromEntries(
    [...document.querySelectorAll('.td.status[data-review]')].map((c) => [
      c.closest('.tr').getAttribute('data-id'), [c.textContent, c.getAttribute('aria-label')],
    ])));
  const m = await marks();
  check(m[proposed.id]?.[0] === '✓?' && /proposed by the assistant/.test(m[proposed.id]?.[1]),
    'a proposal reads ✓? and is named as one');
  check(m[rejected.id]?.[0] === '✕?' && /rejected by the assistant/.test(m[rejected.id]?.[1]),
    'an unconfirmed rejection reads ✕? and is named as one');
  check(m[changed.id]?.[0] === '✎?' && m[newId]?.[0] === '✎?' && /changed by the assistant/.test(m[newId]?.[1]),
    'both halves of the split read ✎? and are named as changed');

  // ── 3. step through ───────────────────────────────────────────────────
  const selected = () => page.evaluate(() => {
    const row = document.querySelector('.tr.sel');
    const scrub = document.querySelector('input[type=range].scrub');
    return { id: row ? Number(row.getAttribute('data-id')) : null, frame: scrub ? Number(scrub.value) : null };
  });
  const firstFrame = (id) => (id === newId ? changed.frames[1]
    : usable.find((t) => t.id === id).frames[0]);
  // The movie starts on its last frame, so n must move it: at frame 0 a
  // first waiting track that starts there would pass without any move.
  await page.evaluate(() => {
    const scrub = document.querySelector('input[type=range].scrub');
    scrub.value = scrub.max;
    scrub.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await page.locator('.th.pin[aria-label="Review: curation status"]').focus();
  await page.keyboard.press('n');
  let sel = await selected();
  check(sel.id === waitingIds[0] && sel.frame === firstFrame(waitingIds[0]),
    'n selects the first waiting track at its first frame: ' + JSON.stringify(sel));
  await page.keyboard.press('Shift+N');
  sel = await selected();
  check(sel.id === waitingIds[waitingIds.length - 1], 'Shift+N wraps back to the last waiting track');

  // ── 4. confirm and decline ────────────────────────────────────────────
  async function settle(id, key) {
    for (let i = 0; i < waitingIds.length + 1; i++) {
      if ((await selected()).id === id) break;
      await page.keyboard.press('n');
    }
    await page.keyboard.press(key);
    return sayText();
  }
  // Confirm is y (c is Copy for chat).
  let said = await settle(rejected.id, 'y');
  check(/rejected by you/.test(said) && !(await marks())[rejected.id],
    'y on an unconfirmed rejection writes a person\'s rejection although the track already shows rejected');
  said = await settle(proposed.id, 'd');
  check(/proposal withdrawn/.test(said) && !(await marks())[proposed.id],
    'd on a proposal withdraws it although the track already shows unreviewed');
  said = await settle(changed.id, 'd');
  check(/Cannot decline/.test(said) && (await marks())[changed.id],
    'd on a changed track says why it cannot, and leaves the mark');
  await settle(changed.id, 'y');
  await settle(newId, 'y');
  const after = await page.evaluate(() => document.querySelector('.review-strip .rv-text').textContent);
  check(/Nothing awaits your review/.test(after) && !Object.keys(await marks()).length,
    'after the last confirmation nothing awaits review');

  // ── 5. undo and redo ──────────────────────────────────────────────────
  const mod = process.platform === 'darwin' ? 'Meta' : 'Control';
  await page.keyboard.press(mod + '+z');
  check((await marks())[newId]?.[0] === '✎?', 'undo brings the last settled decision back');
  await page.keyboard.press(mod + '+Shift+z');
  check(!Object.keys(await marks()).length, 'redo settles it again');

  // ── 6. what is saved ──────────────────────────────────────────────────
  const saved = await saveFromMore('curation');
  const expectStatus = { [String(changed.id)]: 'verified', [String(newId)]: 'verified', [String(rejected.id)]: 'rejected' };
  check(JSON.stringify(Object.entries(saved.track_status).sort()) === JSON.stringify(Object.entries(expectStatus).sort()),
    'the saved status map holds only what a person decided: ' + JSON.stringify(saved.track_status));
  check(saved.operations.slice(0, 3).every((op) => op.author && op.author.kind === 'assistant') &&
    saved.operations.slice(3).every((op) => op.author === undefined) &&
    saved.operations[1].selection && saved.operations[1].selection.criterion === 'frame_span_below',
  'the assistant\'s operations keep their author and selection; the person\'s carry none');
  check(saved.summary.n_operations_assistant === 3 && saved.summary.n_needs_human_review === 0 &&
    saved.summary.n_operations_human === saved.operations.length - 3,
  'the saved summary carries the authorship counts');

  const gt = await saveFromMore('groundtruth');
  const gtIds = gt.tracks.map((t) => t.id);
  check(!gtIds.includes(proposed.id) && gtIds.includes(changed.id) && gtIds.includes(newId),
    'ground truth leaves out the withdrawn proposal and keeps what a person verified: ' + JSON.stringify(gtIds));
  const authorship = gt.provenance && gt.provenance.curation && gt.provenance.curation.authorship;
  check(authorship && authorship.n_operations_assistant === 3 &&
    authorship.needs_human_review_track_ids.length === 0 &&
    gt.coverage.verdict_population === 'human_verdicts',
  'ground truth carries provenance.curation.authorship and counts human verdicts');

  // ── 7. layout ─────────────────────────────────────────────────────────
  for (const width of [650, 390]) {
    await page.setViewportSize({ width, height: 860 });
    await openTracks();
    await page.keyboard.press(mod + '+z');
    const wide = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    check(!wide, 'no horizontal overflow at ' + width + ' px with the review strip showing');
    await page.keyboard.press(mod + '+Shift+z');
  }
  check(!pageErrors.length, 'no page errors: ' + JSON.stringify(pageErrors));
  check(!external.length, 'no network requests: ' + JSON.stringify(external));
} catch (error) {
  failures.push(String(error && error.stack ? error.stack : error));
  process.stdout.write('  FAIL ' + String(error && error.message ? error.message : error) + '\n');
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL assistant review check — ' + failures.length + ' check(s) failed\n');
  process.exit(1);
}
process.stdout.write('PASS assistant review check — marks, step-through, confirm/decline, undo, saved log and ground truth\n');

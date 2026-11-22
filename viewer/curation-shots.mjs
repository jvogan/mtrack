// Recapture docs/images/curation-*.png from the synthetic e2e viewer.
// usage, from the repository root:
//   node viewer/curation-shots.mjs out/e2e/e2e_viewer.html <outdir>
// docs/CURATION.md embeds four of the images this writes: curation-help.png,
// curation-mode-on.png, curation-merge-refused.png and curation-resume.png.
//
// The drawer is closed until a tab opens it, there is no
// Curate mode (editing is live whenever a track is picked, and the picked
// track's Join, Split and Reject sit in the status line), Merge is Join (j),
// Reject is x, the Export tab is the title row's File menu (the curation log,
// the curator's name and Open log… sit under its "More"), and a reply in the
// status line clears after 6 s, so each is read as it lands. The file names
// stay, since docs/CURATION.md embeds them by name:
//   mode-on        a curation session as it now looks: the Tracks drawer with
//                  five reviewed rows, track 1 picked, its Join/Split/Reject in
//                  the status line (the "mode on" moment has no counterpart).
//   help           the ? popover, scrolled to its "With a track picked" keys.
//   exports        the File menu, More open, after the curation log was saved.
//   merge-armed    j pressed on track 0: the status line's standing join prompt.
//   merge-refused  j on track 1 after it: "Cannot join: …".
//   resume         Open log… under File > More, after the five-operation log loaded.
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const require = createRequire(resolve('connector/package.json'));
const { chromium } = require('playwright');
const [file, out] = process.argv.slice(2);
const url = pathToFileURL(file).href;
// The tour stills' viewport. At 1500 px the track table's scroll area shows a
// sliver of a seventh column ("ga…") at its right edge; at 1440 it ends on a
// whole column, with the rest behind "8 more columns".
const VIEW = { width: 1440, height: 900 };
const FILE_BUTTON = '.hdr button.file-btn';
const FILE_MENU = '#mtrack-app .popover.file-pop';
const saveIn = (id) => FILE_MENU + ' .xrow[data-export="' + id + '"] > button:first-of-type';
const errors = [];
const external = [];
const notes = [];

async function withPage(fn) {
  const browser = await chromium.launch({ args: ['--single-process'] });
  try {
    const ctx = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 2, acceptDownloads: true, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(String(e.message || e)));
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('request', (r) => { if (!/^(file|data|blob):/.test(r.url())) external.push(r.url()); });
    await page.goto(url, { waitUntil: 'load' });
    // The rows are built with the page; they show once a tab opens the drawer.
    await page.waitForSelector('div.tr', { state: 'attached' });
    await page.waitForFunction(() => {
      const c = document.querySelector('.stage canvas.image');
      if (!c || !c.width) return false;
      const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
      const seen = new Set();
      for (let i = 0; i < d.length; i += 4 * 97) seen.add(d[i]);
      return seen.size > 8;
    });
    const theme = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
    if (theme === 'dark') throw new Error('viewer opened dark');
    return await fn(page);
  } finally {
    await browser.close().catch(() => {});
  }
}

const settle = (page) => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

// Drag from the matte to keep the movie and scale visible beside a menu.
async function panLeft(page, distance) {
  const stage = await page.locator('.stage').boundingBox();
  const x = stage.x + stage.width / 5;
  const y = stage.y + stage.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x - distance, y);
  await page.mouse.up();
}

// The reply in the status line ('' once it has cleared).
const say = (page) => page.evaluate(() => (document.querySelector('.curate-say .say-text')?.textContent || '').trim());
// The status line's standing prompt (an armed join or Add) or hint.
const hint = (page) => page.evaluate(() => (document.querySelector('.curate-say .say-hint')?.textContent || '').trim());
// "19 / 119 · 38.0 s": the frame number is the counter's first <b>.
const counter = (page) => page.evaluate(() => Number(document.querySelector('.counter b')?.textContent));

async function seek(page, f) {
  await page.evaluate((frame) => {
    const s = document.querySelector('input.scrub');
    s.value = String(frame);
    s.dispatchEvent(new Event('input', { bubbles: true }));
  }, f);
  await page.waitForFunction((frame) => Number(document.querySelector('.counter b')?.textContent) === frame, f);
  await page.waitForTimeout(300);
  await settle(page);
}

/** The drawer at its Tracks tab: closed by default. */
async function openTracks(page) {
  const open = await page.evaluate(() =>
    !!document.querySelector('#mtrack-app.drawer-open')
      && document.querySelector('#tab-tracks')?.getAttribute('aria-selected') === 'true');
  if (!open) await page.locator('#tab-tracks').click();
  await page.waitForSelector('div.tr', { state: 'visible' });
}

/** The title row's File menu, and its "More" when asked. */
async function openFileMenu(page, more = false) {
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

/** Pick a track from the table. The clicked row keeps focus, and a focused
 *  row passes the curation letters (j s x v a) to the page. */
async function select(page, id) {
  await openTracks(page);
  const row = page.locator(`div.tr[data-id="${id}"]`);
  const already = await page.evaluate(() => document.querySelector('div.tr.sel')?.getAttribute('data-id') ?? null);
  if (already !== String(id)) await row.click();
  else await row.focus();
  await page.waitForFunction((want) => document.querySelector('div.tr.sel')?.getAttribute('data-id') === want, String(id));
  await page.waitForFunction((want) => (document.querySelector('.pick-box:not([hidden]) .pick-label')?.textContent || '') === 'Track ' + want, String(id));
}

async function key(page, k, expect) {
  await page.keyboard.press(k);
  if (expect) await page.waitForFunction((re) => new RegExp(re).test(document.querySelector('.curate-say .say-text')?.textContent || ''), expect.source);
  await settle(page);
}

/** The picked track's actions, as the status line shows them. */
async function pickActions(page) {
  return page.evaluate(() => [...document.querySelectorAll('.pick-box:not([hidden]) .pick-act')]
    .filter((b) => !b.hidden && b.getClientRects().length).map((b) => (b.querySelector('.txt')?.textContent || b.textContent).trim()));
}

async function shot(page, name, { reply, clip } = {}) {
  // A reply clears after 6 s: no extra wait when the shot is of one.
  if (!reply) await page.waitForTimeout(250);
  // Leave both edges of the scrolling table between text lines.
  await page.evaluate(() => {
    const table = document.querySelector('.tbl-scroll');
    const row = table?.querySelector('.tr');
    if (!table?.clientHeight || !row) return;
    const { top, bottom } = table.getBoundingClientRect();
    const labels = [...table.querySelectorAll('.tr .td')].flatMap((cell) => {
      const range = document.createRange();
      range.selectNodeContents(cell);
      return [...range.getClientRects()];
    });
    const offset = Array.from({ length: row.offsetHeight }, (_, i) => i).find((i) =>
      labels.every((box) => [top, bottom].every((edge) => box.top - i >= edge || box.bottom - i <= edge)));
    if (offset) table.scrollTop += offset;
  });
  await settle(page);
  const before = await say(page);
  const path = join(out, 'curation-' + name + '.png');
  await page.screenshot({ path, clip, animations: 'disabled' });
  const after = await say(page);
  if (reply && !(reply.test(before) && reply.test(after))) {
    throw new Error(name + ': the status line reply ' + JSON.stringify(reply.source) + ' was not on screen for the shot (before ' +
      JSON.stringify(before) + ', after ' + JSON.stringify(after) + ')');
  }
  const info = { name, frame: await counter(page), say: before, hint: await hint(page),
    pick: await page.evaluate(() => (document.querySelector('.pick-box:not([hidden]) .pick-label')?.textContent || '').trim()),
    actions: await pickActions(page),
    drawer: await page.evaluate(() => (document.querySelector('#mtrack-app.drawer-open [role="tab"][aria-selected="true"]')?.textContent || '').trim()) };
  notes.push(info);
  console.log(JSON.stringify(info));
}

let logText = null;

// A five-operation session, then help and the File menu.
await withPage(async (page) => {
  await seek(page, 21);
  await select(page, 4); await key(page, 'x', /rejected/i);
  await select(page, 0); await key(page, 'v', /verified/i);
  await select(page, 2); await key(page, 'v', /verified/i);
  await select(page, 7); await key(page, 'x', /rejected/i);
  await select(page, 1); await key(page, 'v', /Track 1 verified/);
  // What "mode on" showed is now the picked track's own actions.
  const acts = await pickActions(page);
  for (const want of ['Join', 'Split', 'Reject']) {
    if (!acts.includes(want)) throw new Error('the picked track shows no ' + want + ' in the status line: ' + JSON.stringify(acts));
  }
  // Once the reply clears, the status line shows the track's frames and rate.
  await page.waitForFunction(() => !document.querySelector('.curate-say .say-text')?.textContent);
  await shot(page, 'mode-on');

  await page.locator('#tab-tracks').click();
  // Frame Help without the fragment of the disabled button behind its edge.
  await page.setViewportSize({ ...VIEW, width: VIEW.width + 104 });
  await panLeft(page, 90);
  await page.click('.hdr .help-btn');
  await page.waitForSelector('.popover.curate-help', { state: 'visible' });
  await page.waitForTimeout(400);
  // The list can be taller than its popover, which scrolls; the curation keys
  // are what this page documents, so scroll their heading to the top.
  const scrolled = await page.evaluate(() => {
    const panel = document.querySelector('.popover.curate-help');
    const head = [...panel.querySelectorAll('*')].find((n) => !n.childElementCount && /^With a track picked/.test((n.textContent || '').trim()));
    if (!head) return null;
    panel.scrollTop = head.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop - 12;
    // The scroll limit can land in the middle of a line. Find the nearest
    // scroll position with a whole shortcut at each edge.
    const { top, bottom } = panel.getBoundingClientRect();
    const lines = [...panel.querySelectorAll('kbd, dd, .ttl, .sub, p')].flatMap((node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      return [...range.getClientRects()];
    });
    const offset = Array.from({ length: 80 }, (_, i) => i).find((i) =>
      lines.every((box) => [top, bottom].every((edge) => box.top + i >= edge || box.bottom + i <= edge)));
    if (offset) panel.scrollTop -= offset;
    return panel.scrollTop;
  });
  if (scrolled === null) throw new Error('no "With a track picked" heading in the help');
  await shot(page, 'help', { clip: { x: 0, y: 0, ...VIEW } });
  await page.keyboard.press('Escape');
  await page.waitForSelector('.popover.curate-help', { state: 'hidden' });
  await page.setViewportSize(VIEW);

  // The curation log's first Save asks for the curator's name and saves
  // nothing; the name is typed and Save pressed again.
  await openFileMenu(page, true);
  await page.click(saveIn('curation'));
  const curator = page.locator(FILE_MENU + ' .file-curator input');
  await curator.waitFor({ state: 'visible', timeout: 2000 });
  await curator.fill('A. Curator');
  const [dl] = await Promise.all([page.waitForEvent('download'), page.click(saveIn('curation'))]);
  logText = readFileSync(await dl.path(), 'utf8');
  writeFileSync(join(out, 'curation-log.json'), logText);
  const ops = JSON.parse(logText).operations;
  if (!Array.isArray(ops) || ops.length !== 5) throw new Error('the saved log holds ' + (ops && ops.length) + ' operations, not 5');
  await page.waitForFunction(() => /curation/i.test(document.querySelector('.curate-say .say-text')?.textContent || ''));
  await shot(page, 'exports');
});

// The light theme, one verified track (unreferenced in docs; kept in step).
await withPage(async (page) => {
  await seek(page, 21);
  await select(page, 1); await key(page, 'v', /Track 1 verified/);
  await shot(page, 'light-theme', { reply: /Track 1 verified/ });
});

// Join: armed, then refused on overlapping tracks.
await withPage(async (page) => {
  await seek(page, 4);
  await select(page, 0);
  // An armed join is the status line's standing prompt, not a reply.
  await page.keyboard.press('j');
  await page.waitForFunction(() => {
    const prompt = document.querySelector('.curate-say.standing .say-hint');
    return !!prompt?.getClientRects().length && /^(j joins \d+ ·|no nearby track starts 1 to 3 frames later · pick one, then j$)/.test(prompt.textContent);
  });
  await settle(page);
  await shot(page, 'merge-armed');
  await select(page, 1); await key(page, 'j', /Cannot join/);
  await shot(page, 'merge-refused', { reply: /Cannot join/ });
});

// Add point: armed at frame 22 on track 9, then placed at the crosshair.
await withPage(async (page) => {
  // Select first: choosing a row whose track is not on screen moves the
  // movie to that track, so the frame is set after it.
  await select(page, 9);
  await seek(page, 22);
  const step = await page.evaluate(() => {
    const b = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    const t = b.result.tracks.find((tr) => tr.id === 9);
    const pts = t.points || t;
    return { n: (pts.frame || pts.frames || []).length, keys: Object.keys(t).slice(0, 12) };
  });
  console.log('track 9 shape', JSON.stringify(step));
  await key(page, 'a', /Click where the comet is at frame 22/);
  await shot(page, 'placing-armed', { reply: /Click where the comet is at frame 22/ });
  // Arming moves focus to the movie, where Enter places at the crosshair
  // (it starts on the track's point nearest in time).
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => /Added a point to track 9/.test(document.querySelector('.curate-say .say-text')?.textContent || ''));
  await settle(page);
  await shot(page, 'point-added', { reply: /Added a point to track 9/ });
});

// Split track 1 at frame 20 on the workshop movie, or inside the track on another movie.
await withPage(async (page) => {
  const frame = await page.evaluate(() => {
    const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    const track = bundle.result.tracks.find((candidate) => candidate.id === 1);
    if (!track || track.start_frame >= track.end_frame) throw new Error('Track 1 needs at least two frames to split.');
    if (track.start_frame < 20 && 20 <= track.end_frame) return 20;
    return Math.ceil((track.start_frame + track.end_frame) / 2);
  });
  await select(page, 1);
  await seek(page, frame);
  const splitReply = new RegExp(`^Track 1 split at frame ${frame};`);
  await key(page, 's', splitReply);
  await shot(page, 'split', { reply: splitReply });
});

// Resume from the saved five-operation log: Open log… under File > More.
await withPage(async (page) => {
  await seek(page, 21);
  await panLeft(page, 175);
  await openFileMenu(page, true);
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.click(FILE_MENU + ' .file-log button')]);
  await chooser.setFiles({ name: 'curation-log.json', mimeType: 'application/json', buffer: Buffer.from(logText, 'utf8') });
  await page.waitForFunction(() => /Loaded 5 operation/.test(document.querySelector('.curate-say .say-text')?.textContent || ''));
  await settle(page);
  await shot(page, 'resume', { reply: /Loaded 5 operation/ });
});

writeFileSync(join(out, 'notes.json'), JSON.stringify({ notes, errors, external }, null, 2));
console.log('errors', errors.length, 'external', external.length);

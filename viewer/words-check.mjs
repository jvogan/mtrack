// Interface text length and legibility on each mtrack page.
//
//   node viewer/words-check.mjs [--viewer PATH.html] [--kymograph PATH.html] [--region PATH.html]... [--gallery PATH.html]... [--json OUT.json] [--shots DIR]
//
// Opens each page's committed demo in headless Chromium at 1440x900 and
// 832x788 and fails a page that breaks the budget on first load:
//   - interface words on the first screen (data values excluded);
//   - a sentence over 14 words anywhere open by default;
//   - text under 13 px;
//   - a word from the never-shown list, open or inside a closed section;
//   - horizontal scroll at 832x788.
// The tracking viewer's panel is checked at four more sizes (660x725 and
// 604x429 as well, the two the host shows it at) and in every place a person
// can open from it: each drawer tab (Results with every section open, Track N
// with a track picked), the Layers popover, the File menu with More open, and
// Help. Each of those is held to the never-shown list and to 13 px, and the
// page must not scroll in either direction at any of the four sizes.
// A word is a token with a letter in it. Data values are not interface words:
// numbers with their units, and the text of elements the page marks with
// data-v (titles, file names, region and tile labels) or that a page entry
// below names (a table body is data). Text inside a closed <details> is not
// on the first screen; its summary is.
import {resolve} from 'node:path';
import {writeFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {loadPlaywright, noBrowser} from './lib/browser.mjs';
import {openTab, openSections, openLayers, openFile, closeDrawer, closePopover} from './lib/panel-drive-a.mjs';

const REPO = resolve(new URL('..', import.meta.url).pathname);
const EB3_DEMO = 'examples/demo/eb3-kymograph/eb3-growth-review.kymograph.html';
const FIRST_SCREEN = 60, SENTENCE = 14, MIN_PX = 13;
const SIZES = [[1440, 900], [832, 788]];
// The tracking viewer's panel sizes: two wide windows and the host's two (a tall
// panel at 660x725, a short one at 604x429).
const PANEL_SIZES = [[1440, 900], [832, 788], [660, 725], [604, 429]];
// Words that never appear in the interface: implementation words, and code
// names written as snake_case or dotted module paths. File names are data.
const BANNED = /\b(python|registry|json|schema|sha-?\d*|digest|raster|payload|snake_case|null|undefined|nan|stdout|stderr)\b|\bmtrack\.[a-z_.]+\b|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/gi;
const PAGES = [
  // The tracking viewer has about 25 words on its first screen. The gate
  // checks open tabs, menus and popovers and reports findings in closed sections.
  {name: 'tracking viewer', path: 'examples/viewer-demo.html', budget: 70,
   data: ['header h1', 'tbody', '[role=rowgroup]'], closedBannedIsNote: true,
   sizes: PANEL_SIZES, noScroll: true, panelStates: true},
  {name: 'region page', path: 'examples/demo/region-context/region-context.html', budget: FIRST_SCREEN, data: []},
  // The audit counts gallery tile text per tile outside the page word budget.
  {name: 'review gallery', path: 'examples/demo/review-gallery/review-gallery.html', budget: FIRST_SCREEN, data: [], tiles: '.tile', result: '.t-rate'},
  // The kymograph panel has its own word limit.
  {name: 'kymograph page', path: EB3_DEMO, budget: 120,
   data: ['h1', 'tbody']},
];
const args = process.argv.slice(2);
let jsonOut = null, shots = null;
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--region' || args[i] === '--gallery') PAGES.push({name: `${args[i].slice(2)} ${args[i + 1]}`, path: args[++i], budget: FIRST_SCREEN, data: [], ...(args[i - 1] === '--gallery' ? {tiles: '.tile', result: '.t-rate'} : {})});
  else if (args[i] === '--viewer') PAGES[0].path = args[++i];  // a freshly built demo instead of the committed one
  else if (args[i] === '--kymograph') PAGES.find(pg => pg.name === 'kymograph page').path = args[++i];
  else if (args[i] === '--json') jsonOut = args[++i];
  else if (args[i] === '--shots') shots = args[++i];
  else if (args[i] === '--allow-skip') continue;
  else throw new Error(`unknown argument ${args[i]}`);
}

function measure({data, sentenceLimit, bannedSource, tiles, result}) {
  const W = innerWidth, H = innerHeight;
  const unit = /^(µm|um|nm|min|s|ms|px|µm\/min|um\/min|µm\/px|um\/px|s\/frame|px\/frame|\/min|\/µm|frames?\/s|fps|×)$/i;
  const isData = w => /^[-+−±~≈<>(\[]*[\d.,:%×x/\-–—]+[a-zµ%/·²)\]]*[,;.)]*$/i.test(w) || unit.test(w.replace(/[,;.()]+$/g, '').replace(/^\(/, ''));
  const words = t => t.split(/\s+/).filter(w => /[A-Za-z]/.test(w) && !isData(w));
  const dataSel = ['[data-v]', 'script', 'style', 'noscript', 'template', ...data].join(',');
  const shown = el => {
    for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
    }
    return true;
  };
  const closed = el => {const d = el.closest('details:not([open])'); return d && !el.closest('summary');};
  const out = {first: 0, firstText: [], open: 0, minPx: 99, minText: '', long: [], banned: [], hscroll: 0, tileWords: 0, tilesInView: 0};
  // Screen-reader-only text (a 1 px clipped box) is not on the screen.
  const srOnly = el => {
    for (let a = el; a && a !== document.body; a = a.parentElement) {
      const cs = getComputedStyle(a);
      if (cs.display === 'contents' || (cs.overflow !== 'hidden' && cs.clip === 'auto' && cs.clipPath === 'none')) continue;
      const b = a.getBoundingClientRect();
      if (b.width <= 1 && b.height <= 1) return true;
    }
    return false;
  };
  const perTile = new Map();
  const blocks = new Map();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) {
    const t = n.textContent.replace(/\s+/g, ' ').trim();
    const el = n.parentElement;
    if (!t || !el || el.closest('script,style,noscript,template')) continue;
    const banned = !el.closest('[data-v]') && !data.some(s => el.closest(s)) ? (t.replace(/\S+\.(tiff?|ome|nd2|czi|lif|png|html|csv|json)\b/gi, '').match(new RegExp(bannedSource, 'gi')) || []) : [];
    if (closed(el)) { for (const b of banned) out.banned.push(`closed: ${b} in "${t.slice(0, 60)}"`); continue; }
    if (!shown(el)) continue;
    const r = document.createRange(); r.selectNodeContents(n);
    const rects = [...r.getClientRects()].filter(b => b.width > 0 && b.height > 0);
    if (!rects.length || srOnly(el)) continue;
    const px = parseFloat(getComputedStyle(el).fontSize);
    if (words(t).length && px < out.minPx) { out.minPx = px; out.minText = t.slice(0, 60); }
    for (const b of banned) out.banned.push(`${b} in "${t.slice(0, 60)}"`);
    if (el.closest(dataSel)) continue;
    const w = words(t).length;
    const tile = tiles && el.closest(tiles);
    if (tile) { if (rects.some(q => q.bottom > 0 && q.top < H)) perTile.set(tile, (perTile.get(tile) || 0) + w); continue; }
    out.open += w;
    if (rects.some(q => q.bottom > 0 && q.top < H && q.right > 0 && q.left < W)) { out.first += w; if (w) out.firstText.push(t); }
    const block = el.closest('p,li,dd,dt,td,th,h1,h2,h3,h4,label,summary,button,div,span') || el;
    blocks.set(block, (blocks.get(block) || '') + ' ' + t);
  }
  // Placeholders are words a reader sees in the first screen too.
  for (const input of document.querySelectorAll('input[placeholder],textarea[placeholder]')) {
    if (!shown(input) || closed(input) || input.value) continue;
    const b = input.getBoundingClientRect();
    if (b.width && b.bottom > 0 && b.top < H) { const w = words(input.placeholder).length; out.first += w; out.open += w; if (w) out.firstText.push(`[${input.placeholder}]`); }
  }
  for (const text of blocks.values()) {
    for (const s of text.split(/(?<=[.!?])\s+/)) {
      const n = s.split(/\s+/).filter(w => /[A-Za-z]/.test(w)).length;
      if (n > sentenceLimit) out.long.push(`${n} words: "${s.trim().slice(0, 140)}"`);
    }
  }
  out.tilesInView = perTile.size;
  // Each tile in the first row shows its picture and its result on the first screen.
  if (tiles && result) {
    const shownTiles = [...document.querySelectorAll(tiles)].filter(e => e.offsetParent);
    const row = shownTiles.filter(e => shownTiles.length && Math.abs(e.getBoundingClientRect().top - shownTiles[0].getBoundingClientRect().top) < 2);
    out.firstRow = row.map(e => { const r = e.querySelector(result); const b = r ? r.getBoundingClientRect() : null; return b && b.height > 0 && b.top >= 0 && b.bottom <= H; });
  }
  out.tileWords = Math.max(0, ...perTile.values());
  out.hscroll = document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth;
  out.vscroll = document.scrollingElement.scrollHeight - document.scrollingElement.clientHeight;
  out.banned = [...new Set(out.banned)];
  out.long = [...new Set(out.long)];
  return out;
}

// Open each place a person can reach from the panel and measure it there. Every
// state is one the page's own controls open; none is forced by a script.
async function panelStates(page, measureArgs) {
  const states = [];
  const take = async label => states.push({label, m: await page.evaluate(measure, measureArgs)});
  await openTab(page, 'tracks');
  await take('Tracks tab');
  await openTab(page, 'marks');
  await take('Marks tab');
  await openTab(page, 'summary');
  await openSections(page);
  await take('Results tab, every section open');
  await openTab(page, 'tracks');
  const row = page.locator('#mtrack-root .tr[data-id]').first();
  if (await row.count()) {
    await row.click();
    await openTab(page, 'track');
    await take('Track tab, a track picked');
  }
  await closeDrawer(page);
  await openLayers(page);
  await take('Layers popover');
  await closePopover(page);
  await openFile(page);
  const more = page.locator('.file-pop details.file-more');
  if (await more.count()) { await more.locator('summary').click(); await page.waitForTimeout(100); }
  await take('File menu, More open');
  await closePopover(page);
  // Help has a button where there is room for it and the ? key everywhere.
  const help = page.locator('.help-btn');
  if (await help.isVisible()) await help.click();
  else await page.keyboard.press('?');
  await page.locator('.curate-help').waitFor({state: 'visible'});
  await take('Help');
  await closePopover(page);
  return states;
}

const {module: pw, reason} = await loadPlaywright(import.meta.url);
if (!pw) noBrowser({label: 'Words check', reason, allowSkip: args.includes('--allow-skip'),
                    gap: 'Interface word budgets were not checked.'});
const browser = await pw.chromium.launch({headless: true});
const report = {};
let failed = 0;
for (const pg of PAGES) {
  const problems = [];
  for (const [w, h] of pg.sizes || SIZES) {
    const ctx = await browser.newContext({viewport: {width: w, height: h}});
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(pathToFileURL(resolve(REPO, pg.path)).href);
    await page.waitForLoadState('load');
    await page.waitForTimeout(1200);
    if (shots) await page.screenshot({path: resolve(shots, `${pg.name.replace(/[^a-z0-9]+/gi, '-').slice(-40)}-${w}x${h}.png`)});
    const m = await page.evaluate(measure, {data: pg.data, sentenceLimit: SENTENCE, bannedSource: BANNED.source, tiles: pg.tiles || null, result: pg.result || null});
    report[`${pg.name} @ ${w}x${h}`] = m;
    const at = `${w}x${h}`;
    const budget = pg.budget;
    console.log(`${pg.name} ${at}: first screen ${m.first} words (budget ${budget}), open ${m.open}, smallest ${m.minPx} px, long ${m.long.length}, banned ${m.banned.length}, h-scroll ${m.hscroll} px${pg.tiles ? `, ${m.tilesInView} tiles in view, at most ${m.tileWords} words each (reported)` : ''}`);
    if (errors.length) problems.push(`${at}: page error ${errors[0]}`);
    if (pg.path === EB3_DEMO) {
      const creditFits = await page.evaluate(() => {
        const footer = document.querySelector('#mtrack-publication-attribution')?.getBoundingClientRect();
        const panel = document.querySelector('#mtrack-kymograph-root')?.getBoundingClientRect();
        return footer?.height > 0 && panel?.height > 0 &&
          footer.top >= panel.bottom && footer.bottom <= innerHeight + 1;
      });
      if (!creditFits) problems.push(`${at}: EB3 source credit must fit below the kymograph panel`);
    }
    if (m.first > budget) problems.push(`${at}: ${m.first} words on the first screen, budget ${budget}: ${m.firstText.join(' | ').slice(0, 900)}`);
    if (m.minPx < MIN_PX) problems.push(`${at}: text at ${m.minPx} px: "${m.minText}"`);
    for (const s of m.long) problems.push(`${at}: sentence over ${SENTENCE} words: ${s}`);
    const closedNotes = pg.closedBannedIsNote ? m.banned.filter(b => b.startsWith('closed: ')) : [];
    for (const b of m.banned) if (!closedNotes.includes(b)) problems.push(`${at}: never-shown word: ${b}`);
    if (closedNotes.length) console.log(`  note: ${closedNotes.length} never-shown words in closed sections (reported, not failed), e.g. ${closedNotes.slice(0, 3).join('; ')}`);
    if (m.firstRow && (!m.firstRow.length || m.firstRow.some(ok => !ok))) problems.push(`${at}: the first row of tiles does not show every result on the first screen (${m.firstRow.filter(Boolean).length} of ${m.firstRow.length})`);
    if (w === 832 && m.hscroll > 1) problems.push(`${at}: scrolls sideways by ${m.hscroll} px`);
    // The panel never scrolls the page, at any of its sizes.
    if (pg.noScroll && w !== 832 && m.hscroll > 1) problems.push(`${at}: scrolls sideways by ${m.hscroll} px`);
    if (pg.noScroll && m.vscroll > 1) problems.push(`${at}: scrolls down by ${m.vscroll} px`);
    if (pg.panelStates && !(await page.locator('.toolstrip').count())) {
      problems.push(`${at}: tracking viewer tool strip is missing`);
    } else if (pg.panelStates) {
      const states = await panelStates(page, {data: pg.data, sentenceLimit: SENTENCE, bannedSource: BANNED.source, tiles: null, result: null});
      for (const {label, m: sm} of states) {
        report[`${pg.name} @ ${w}x${h} / ${label}`] = {open: sm.open, minPx: sm.minPx, banned: sm.banned, hscroll: sm.hscroll, vscroll: sm.vscroll};
        console.log(`  ${at} ${label}: ${sm.open} words open, smallest ${sm.minPx} px, banned ${sm.banned.length}, scroll ${sm.hscroll} x ${sm.vscroll} px`);
        // A state that did not open would be measured as the closed page and pass.
        if (sm.open <= m.open) problems.push(`${at} ${label}: did not open (${sm.open} words open, ${m.open} on the closed page)`);
        if (sm.minPx < MIN_PX) problems.push(`${at} ${label}: text at ${sm.minPx} px: "${sm.minText}"`);
        const stateNotes = pg.closedBannedIsNote ? sm.banned.filter(b => b.startsWith('closed: ')) : [];
        for (const b of sm.banned) if (!stateNotes.includes(b)) problems.push(`${at} ${label}: never-shown word: ${b}`);
        if (stateNotes.length) console.log(`  note: ${stateNotes.length} never-shown words in closed sections of ${label} (reported, not failed), e.g. ${stateNotes.slice(0, 3).join('; ')}`);
        if (sm.hscroll > 1 || sm.vscroll > 1) problems.push(`${at} ${label}: the page scrolls (${sm.hscroll} x ${sm.vscroll} px)`);
      }
    }
    await ctx.close();
  }
  const uniq = [...new Set(problems)];
  if (!uniq.length) { console.log(`  PASS ${pg.name}`); continue; }
  for (const p of uniq) console.log(`  FAIL: ${p}`);
  failed++;
}
await browser.close();
if (jsonOut) writeFileSync(jsonOut, JSON.stringify(report, null, 1));
console.log(failed ? `words check: ${failed} page(s) over budget` : 'words check: PASS');
process.exit(failed ? 1 : 0);

// Browser checks for the tiled review page (mtrack.gallery.write_html).
//
//   node viewer/gallery-smoke.mjs [page.html] [--out DIR] [--min-checks N] [--allow-skip] [--3d] [--track-baseline OLD.html]
//
// The check total must not fall: a page change that skips a block or empties a
// loop passes every check it still reaches. For the demo page (title and nine
// tiles below) the floor is DEMO_MIN_CHECKS; --min-checks sets it for any page.
// Defaults to the committed demo, examples/demo/review-gallery/review-gallery.html.
// Loads the page over file:// in headless Chromium and checks that tiles
// mount and paint, playback advances every synced tile, typed jumps land,
// a tile can scrub alone and rejoin, the focus view opens and closes by
// keyboard, sort and filter change what is shown, each tile prints the growth
// rate only when the result's qc.trust says it can be used and its status in
// words always, the track list marks path speeds that QC excluded, the review
// sheet exports what was marked, the theme toggle reaches the dark theme,
// no text renders under 13 px, and the page opens a linked viewer. The
// panel fits six Claude Science sizes without document scroll, makes
// no network request and logs no error. A plane gallery with a 3D view
// (mtrack.volume; --3d requires one) is checked for its switch, a solid that
// is drawn, turns by itself and by dragging, an outline that follows the
// picked plane, the strip's time points, a plain line without WebGL and no
// overflow at five panel sizes. Screenshots go to --out (default
// out/gallery-check/<page name>).
import assert from 'node:assert/strict';
import {isDeepStrictEqual} from 'node:util';
import {access, mkdir, readFile, writeFile} from 'node:fs/promises';
import {basename, resolve} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {loadPlaywright, noBrowser} from './lib/browser.mjs';
import {viridis} from './src/colors.js';

const args = process.argv.slice(2);
const allowSkip = args.includes('--allow-skip');
const need3d = args.includes('--3d');
const outIndex = args.indexOf('--out');
const outArg = outIndex >= 0 ? args[outIndex + 1] : null;
const minIndex = args.indexOf('--min-checks');
const minArg = minIndex >= 0 ? Number(args[minIndex + 1]) : null;
const baselineIndex = args.indexOf('--track-baseline');
const baseline = baselineIndex >= 0 ? resolve(args[baselineIndex + 1]) : null;
const withValue = [outIndex, minIndex, baselineIndex].filter(i => i >= 0).map(i => i + 1);
const positional = args.filter((a, i) => !a.startsWith('--') && !withValue.includes(i));
const DEMO_TITLE = 'Simulated EB comets: six presets and one z stack';
const DEMO_MIN_CHECKS = 525;
const target = resolve(positional[0] || 'examples/demo/review-gallery/review-gallery.html');
const out = resolve(outArg || resolve('out/gallery-check', basename(target, '.html')));

const {module: pw, reason} = await loadPlaywright(import.meta.url);
if (!pw) noBrowser({label: 'Review gallery', reason, allowSkip,
                   gap: 'Tiles, shared playback, focus view, filters and export were not checked.'});
await mkdir(out, {recursive: true});

let checks = 0;
const check = (condition, message) => { assert.ok(condition, message); checks++; };
const browser = await pw.chromium.launch({headless: true});
const errors = [], remote = [];
function watch(page, name) {
  page.setDefaultTimeout(15_000);
  page.on('pageerror', e => errors.push(`${name}: ${e.message}`));
  // Headless Chromium without a GPU composites a WebGL canvas by reading it
  // back, and its software driver logs that as a performance note; the page
  // logs nothing of its own.
  const softwareReadback = /GL Driver Message \(OpenGL, Performance, [^)]*\): GPU stall due to ReadPixels/;
  page.on('console', m => { if ((m.type() === 'error' || m.type() === 'warning') && !softwareReadback.test(m.text())) errors.push(`${name} console ${m.type()}: ${m.text()}`); });
  page.on('request', r => { if (!/^(file|data|blob):/.test(r.url())) remote.push(r.url()); });
}
async function open(viewport, {theme = 'dark', reducedMotion = 'no-preference', name, path = target, init}) {
  const context = await browser.newContext({viewport, deviceScaleFactor: 1, colorScheme: theme, reducedMotion, locale: 'en-US', acceptDownloads: true});
  if (init) await context.addInitScript(init);
  const page = await context.newPage();
  watch(page, name);
  const started = Date.now();
  await page.goto(pathToFileURL(path).href);
  await page.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
  return {page, context, readyMs: Date.now() - started};
}
const state = page => page.evaluate(() => window.mtrackGallery.state());
const flagDisplay = flag => (flag.message || '').replace(
  'from a structural channel via reference_movie, fiducials or tracks',
  'using a structural reference movie, fiducials or tracks',
);
// RFC 4180 reader for the review-sheet CSV: quoted cells, doubled quotes, CRLF.
function parseCsv(text) {
  const rows = [[]];
  let cell = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { rows.at(-1).push(cell); cell = ''; }
    else if (c === '\r' && text[i + 1] === '\n') { rows.at(-1).push(cell); cell = ''; rows.push([]); i++; }
    else cell += c;
  }
  if (cell || rows.at(-1).length) rows.at(-1).push(cell);
  if (!rows.at(-1).length) rows.pop();
  return rows;
}
const frameOf = (page, id) => page.evaluate(i => window.mtrackGallery.tileFrame(i), id);
const tile = (page, id) => page.locator(`.tile[data-id="${id}"]`);
async function showDisclosure(page, details) {
  if (await details.evaluate(d => d.open)) return;
  // A different drawer may cover the tile that opens this menu.
  if (await page.locator('details.panel-menu[open]').count()) await page.locator('.mast').click({position: {x: 3, y: 3}});
  await details.locator(':scope > summary').click();
}
async function showMenu(page, id) {
  const details = page.locator('#' + id);
  if (id === 'tp-more') {
    if (!(await details.evaluate(d => d.open))) await page.locator('#tp-play').click({button: 'right'});
    return;
  }
  await showDisclosure(page, details);
}
const byFocusTitle = d => d.plane?.axis === 'z' ? `Plane ${d.plane.index} (Fiji ${d.plane.index + 1})` : d.label;
async function defaultSort(page, stackPage) {
  if (!stackPage) return 'input';
  return await page.locator('#sort option[value=best]').count() ? 'best' : 'plane';
}
async function tileActions(page, id) {
  const card = tile(page, id);
  await showDisclosure(page, card.locator('.tile-menu'));
  return card;
}
async function jumpInput(page, value) {
  if (!(await page.locator('#goto-in').isVisible())) await page.locator('#tp-read').click();
  await page.locator('#goto-in').fill(value);
  await page.locator('#goto-in').press('Enter');
}
async function playback(page, control) {
  await showMenu(page, 'tp-more');
  await page.locator('#' + control).click();
}
async function select(page, id, value) {
  await showMenu(page, id === 'sort' ? 'sort-menu' : 'filters');
  await page.locator('#' + id).selectOption(value);
}
async function search(page, value) {
  await showMenu(page, 'filters');
  await page.locator('#q').fill(value);
}
// Rendered text below the 13 px floor, by element, ignoring hidden subtrees.
const smallText = page => page.evaluate(() => {
  const bad = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const e = n.parentElement;
    if (!n.textContent.trim() || !e || !e.getClientRects().length) continue;
    const size = parseFloat(getComputedStyle(e).fontSize);
    if (size < 13) bad.push(`${e.tagName.toLowerCase()}.${e.className} ${size}px "${n.textContent.trim().slice(0, 20)}"`);
  }
  return [...new Set(bad)];
});

const PANEL_SIZES = [[660, 725], [796, 860], [523, 860], [604, 429], [850, 900], [1031, 884]];
const DATA_SCRIPT = /(<script id="mtrack-gallery-data" type="application\/json">)([\s\S]*?)(<\/script>)/;
const legend = page => page.getByRole('group', {name: 'Growth speed legend'});
const colourChoice = page => page.getByRole('group', {name: 'Colour tracks by'});
async function chooseColour(page, name) {
  await showMenu(page, 'layers');
  await colourChoice(page).getByRole('button', {name, exact: true}).click();
}
const settle = page => page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));

async function checkGrowthLayout(page, width, height, hasSpeeds) {
  const name = width + '×' + height;
  await showMenu(page, 'layers');
  check(await colourChoice(page).count() === Number(hasSpeeds), `${name} offers colour modes only with recorded growth speeds`);
  if (!hasSpeeds) { await page.keyboard.press('Escape'); return; }
  check(await colourChoice(page).getByRole('button', {name: 'Track', exact: true}).getAttribute('aria-pressed') === 'true'
    && await legend(page).isHidden(), `${name} starts in Track mode without a speed legend`);
  await chooseColour(page, 'Growth speed');
  check(await legend(page).isVisible(), `${name} shows a growth speed legend`);
  const fits = await legend(page).evaluate(e => {
    const box = node => node.getBoundingClientRect();
    const l = box(e), root = document.documentElement;
    const others = ['#grid', '#transport', '#tools', '#layers .panel-pop'].map(s => box(document.querySelector(s)));
    return root.scrollWidth === innerWidth && root.scrollHeight === innerHeight
      && l.left >= 0 && l.right <= innerWidth && l.top >= 0 && l.bottom <= innerHeight
      && e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight
      && [...e.children].every(c => parseFloat(getComputedStyle(c).fontSize) >= 15)
      && others.every(r => l.right <= r.left || l.left >= r.right || l.bottom <= r.top || l.top >= r.bottom);
  });
  check(fits, `${name} fits the legend without covering the tiles or controls`);
  await chooseColour(page, 'Track');
  check(await legend(page).isHidden(), `${name} hides the legend again in Track mode`);
  await page.keyboard.press('Escape');
}

async function checkGrowthDrawing(html, data) {
  const wide = {width: 1031, height: 884};
  const options = {theme: 'light', name: 'Growth speed'};
  const view = await open(wide, options);
  const p = view.page;
  const frame = Math.min(28, ...data.items.map(d => d.timeline.n_frames - 1));
  const canvasPixels = async page => {
    await settle(page);
    return page.locator('.tile canvas').evaluateAll(canvases => canvases.map(c => c.toDataURL()));
  };
  const ready = page => page.waitForFunction(() => [...document.querySelectorAll('.stage-wait')].every(n => n.hidden || !n.closest('.tile').getClientRects().length));
  const seek = page => page.locator('#tp-scrub').evaluate((slider, f) => {
    slider.value = f;
    slider.dispatchEvent(new Event('input', {bubbles: true}));
  }, frame);
  const smallTiles = async page => {
    await showMenu(page, 'layers');
    await page.locator('#layers').getByRole('button', {name: 'Small', exact: true}).click();
    await page.keyboard.press('Escape');
  };
  const groups = [...new Set(data.items.map(d => d.group))];
  const twoGroupsOfSix = groups.length === 2 && groups.every(g => g && data.items.filter(d => d.group === g).length === 6);
  await ready(p);
  await seek(p);
  let trackPixels = await canvasPixels(p);
  if (baseline) {
    const old = await open(wide, {...options, path: baseline, name: 'Track baseline'});
    await ready(old.page);
    await seek(old.page);
    check(isDeepStrictEqual(await canvasPixels(old.page), trackPixels), 'default Track canvases match the earlier page pixel for pixel');
    if (twoGroupsOfSix) {
      await smallTiles(p);
      await smallTiles(old.page);
      trackPixels = await canvasPixels(p);
      check(isDeepStrictEqual(await canvasPixels(old.page), trackPixels), 'the wide film’s Track canvases match the earlier page pixel for pixel');
    }
    await old.context.close();
    await p.locator('.mast').click({position: {x: 3, y: 3}});
    await p.screenshot({path: resolve(out, 'track-1031x884.png')});
  }
  await chooseColour(p, 'Growth speed');
  await p.keyboard.press('Escape');
  const growthPixels = await canvasPixels(p);
  check(growthPixels.some((b, i) => b !== trackPixels[i]), 'Growth speed changes actual tile pixels');
  if (baseline) {
    if (twoGroupsOfSix) {
      const rows = await p.locator('.tile').evaluateAll(cards => {
        const groups = new Map();
        for (const card of cards) {
          const {top} = card.getBoundingClientRect();
          if (!groups.has(top)) groups.set(top, []);
          groups.get(top).push(card.dataset.id);
        }
        return [...groups.values()];
      });
      const expected = groups.map(g => data.items.filter(d => d.group === g).map(d => d.id));
      check(isDeepStrictEqual(rows, expected), 'the wide film has two rows of six, one per condition');
    }
    await p.locator('.mast').click({position: {x: 3, y: 3}});
    await p.screenshot({path: resolve(out, 'growth-speed-1031x884.png')});
    const subject = data.items.find(d => d.overlay?.growth_speed?.some(Number.isFinite));
    await tile(p, subject.id).locator('.stage').click({position: {x: 6, y: 6}});
    check(await legend(p).isVisible(), 'the larger view keeps the speed legend');
    await seek(p);
    await settle(p);
    await p.screenshot({path: resolve(out, 'growth-speed-focus.png')});
    await p.locator('#fv-back').click();
    const panel = await open({width: 850, height: 900}, options);
    await ready(panel.page);
    await seek(panel.page);
    await chooseColour(panel.page, 'Growth speed');
    await panel.page.keyboard.press('Escape');
    await panel.page.locator('.mast').click({position: {x: 3, y: 3}});
    await settle(panel.page);
    await panel.page.screenshot({path: resolve(out, 'growth-speed-850x900.png')});
    await panel.context.close();
  }
  await chooseColour(p, 'Track');
  await p.keyboard.press('Escape');
  check(isDeepStrictEqual(await canvasPixels(p), trackPixels), 'returning to Track restores the original pixels');
  await view.context.close();

  // Use identical speeds in otherwise different tiles, and a withheld tile
  // with deliberately injected speeds to check the drawing's trust gate.
  const seed = data.items.find(d => d.overlay?.growth_speed?.some(Number.isFinite));
  const fixture = {...data, items: [[18, 10], [18, 28, null], [100, 101]].map((speeds, i) => {
    const d = structuredClone(seed);
    d.id = 'colour-' + i;
    d.index = i;
    d.label = 'Movie ' + i;
    d.plane = null;
    d.group = null;
    d.trust.growth_rate.status = i === 2 ? 'withheld' : 'usable';
    d.overlay = {t: speeds.map((_, j) => i * 4 + j), f: speeds.map(() => 0),
      x: speeds.map((_, j) => (j + 1) * d.timeline.width_px / 4),
      y: speeds.map(() => d.timeline.height_px / 2), growth_speed: speeds};
    return d;
  })};
  const fixturePath = resolve(out, 'growth-colour-fixture.html');
  await writeFile(fixturePath, html.replace(DATA_SCRIPT,
    (_, start, old, end) => start + JSON.stringify(fixture).replace(/</g, '\\u003c') + end));
  const run = await open(wide, {...options, path: fixturePath, name: 'Known growth colours', init: () => {
    const original = CanvasRenderingContext2D.prototype.stroke;
    window.growthStrokes = {};
    CanvasRenderingContext2D.prototype.stroke = function (...args) {
      const id = this.canvas.closest('.tile')?.dataset.id || this.canvas.id;
      if (id && this.strokeStyle.startsWith('#')) (window.growthStrokes[id] ??= new Set()).add(this.strokeStyle);
      return original.apply(this, args);
    };
  }});
  const q = run.page;
  await ready(q);
  await q.evaluate(() => { window.growthStrokes = {}; });
  await chooseColour(q, 'Growth speed');
  await q.keyboard.press('Escape');
  await settle(q);
  const strokes = key => q.evaluate(id => [...(window.growthStrokes[id] || [])], key);
  const first = await strokes('colour-0'), second = await strokes('colour-1');
  const grey = '#a3a3a3';
  const same = first.find(c => second.includes(c));
  check(first.length === 2 && second.length === 3 && same && same !== grey,
    'equal growth speeds draw the same colour in different movies');
  check(!first.includes(grey) && second.includes(grey), 'a track left out of the growth rate is grey');
  check(isDeepStrictEqual(await strokes('colour-2'), [grey]), 'all tracks in a withheld movie are grey');
  const ramp = await q.locator('#growth-ramp').evaluate(e => e.style.backgroundImage.match(/rgb\([^)]+\)/g).map(c => c.replaceAll(' ', '')));
  check(isDeepStrictEqual(ramp, Array.from({length: 14}, (_, i) => viridis(i / 13))), 'the legend uses the tracking viewer’s Viridis colours');
  const endpoints = await q.locator('.growth-scale').innerText();
  check(await legend(q).isVisible() && endpoints.includes('Growth speed') && (endpoints.match(/µm\/min/g) || []).length === 2,
    'the legend names the quantity and gives units at both ends');
  check((await q.locator('#growth-low').textContent()) === '≤ 16 µm/min'
    && (await q.locator('#growth-high').textContent()) === '≥ 21 µm/min',
    'the shared endpoints are the pooled quartiles rounded outward and exclude withheld speeds');
  const expectedColour = '#' + viridis(5 / 13).match(/\d+/g).map(n => Number(n).toString(16).padStart(2, '0')).join('');
  check(same === expectedColour, 'the tracks draw the Viridis bucket that matches the legend');
  await tile(q, 'colour-0').locator('.stage').click({position: {x: 6, y: 6}});
  await settle(q);
  check(isDeepStrictEqual(await strokes('fv-canvas'), first) && (await q.locator('.growth-scale').innerText()) === endpoints,
    'the larger view draws the same colours and keeps the same scale');
  await q.locator('#fv-back').click();
  await showMenu(q, 'layers');
  check(await colourChoice(q).getByRole('button', {name: 'Growth speed'}).getAttribute('aria-pressed') === 'true',
    'Growth speed stays selected when returning to the tiles');
  await run.context.close();
}

try {
  const html = await readFile(target, 'utf8');
  const data = JSON.parse(html.match(DATA_SCRIPT)[2]);
  const items = data.items;
  const planes = items.filter(d => d.plane?.axis === 'z');
  const stackPage = planes.length > 0
    && items.every(d => d.plane?.axis === 'z' || d.projection)
    && new Set(items.map(d => d.identity.filename)).size === 1;
  const partialPlaneReport = stackPage && planes.length < planes[0].plane.count
    && /<p id="plane-summary">[^<]/.test(html);
  const printable = d => !!d.trust && ['usable', 'usable_with_caveats'].includes(d.trust.growth_rate.status) && Number.isFinite(d.trust.growth_rate.median);
  const reportableRates = items.filter(printable).length;
  // The header counts the growth rates the tiles shown give, or says none did; never a count of zero.
  const rateWords = (n, unit) => n ? `${n} growth rate${n === 1 ? '' : 's'}${unit}` : 'None gave a growth rate';
  check(data.schema === 'mtrack.gallery.v1', 'gallery schema');
  const volumeData = html.match(/<script id="mtrack-volume-data" type="application\/json"[^>]*>([\s\S]*?)<\/script>/);
  if (need3d) check(volumeData !== null, 'the page carries a 3D view of the stack');
  const hasSpeeds = items.some(d => d.overlay?.growth_speed?.some(Number.isFinite));
  if (baseline) check(hasSpeeds, 'the gallery embeds measured growth speeds');
  check((html.match(/<script\b/g) || []).length === (volumeData ? 4 : 2),
    volumeData ? 'four script elements: the data, the page code, the 3D data and its code' : 'exactly two script elements: the data and the page code');

  // The whole page stays fixed. Large sets scroll inside the tile grid and
  // the drawer has its own overflow, so both transport and tabs stay put.
  if (hasSpeeds) await checkGrowthDrawing(html, data);
  for (const [width, height] of PANEL_SIZES) {
    const name = width + '×' + height;
    const panel = await open({width, height}, {theme: 'light', name});
    const p = panel.page;
    const layout = () => p.evaluate(() => {
      const box = sel => document.querySelector(sel).getBoundingClientRect();
      const g = box('#grid'), toolbar = box('#transport'), root = document.documentElement;
      const fullTiles = [...document.querySelectorAll('.tile')].filter(e => {
        const r = e.getBoundingClientRect();
        return r.top >= g.top && r.bottom <= g.bottom && r.left >= g.left && r.right <= g.right;
      }).length;
      return {
        height: root.scrollHeight, width: root.scrollWidth, scrollY, fullTiles,
        gridHeight: g.height, toolbarTop: toolbar.top, toolbarBottom: toolbar.bottom,
        titleRight: Math.max(box('#title').right, box('#lede').right),
        tabsRight: box('#about > summary').right,
        open: document.querySelectorAll('details.panel-menu[open]').length,
        rail: box('#tools').width,
        stripOrder: ['#tp-play', '#readout-box', '#tp-scrub'].map(sel => box(sel).left),
        imageEdges: [...document.querySelectorAll('.tile[data-plane] canvas')].map(canvas => {
          const r = canvas.getBoundingClientRect();
          return Math.min(r.width, r.height);
        }),
      };
    });
    const before = await layout();
    check(before.height === height && before.width === width && before.scrollY === 0, `${name} has no page overflow (${JSON.stringify(before)})`);
    check(before.toolbarTop >= 40 && before.titleRight <= width - 100, `${name} leaves the host's top-right corner clear`);
    check(before.tabsRight <= width - 360, `${name} puts the drawer tabs to the left of host notices`);
    check(before.open === 0 && before.gridHeight >= 0.65 * height && before.fullTiles > 0, `${name} starts on the tiles with the drawers closed`);
    check(before.stripOrder.every((x, i, xs) => !i || x > xs[i - 1]), `${name} orders the strip Play, frame counter, slider`);
    check(await p.locator('.plate-frame').count() === 0, `${name} uses the shared frame counter without a label on each image`);
    const compactStatuses = await p.locator('.tile:not([data-plane]) .t-head .t-trust').evaluateAll(chips => chips.map(chip => {
      const words = chip.querySelector('.bt'), containing = chip.getBoundingClientRect(), box = words.getBoundingClientRect();
      return box.top >= containing.bottom - 1
        ? chip.firstElementChild !== words && chip.firstElementChild.getBoundingClientRect().bottom <= containing.bottom + 1
        : box.right <= containing.right + 1 && box.bottom <= containing.bottom + 1;
    }));
    check(compactStatuses.every(Boolean), `${name} shows each movie’s full status or its symbol`);
    if (height < 560) {
      check(before.rail === 44 && await p.locator('#tools .rail-icon').first().isVisible(), `${name} uses a 44 px icon rail`);
      check(await p.locator('.tile .plates').first().isHidden() && await p.locator('.tile .plate-mark').first().isHidden(),
        `${name} leaves labels off the imagery`);
    }
    if (stackPage && items.length === 12 && [660, 796].includes(width)) {
      const minImage = width === 660 ? 145 : 180;
      check(before.imageEdges.every(edge => edge >= minImage), `${name} gives each square plane at least ${minImage} px (got ${Math.min(...before.imageEdges)})`);
      check(before.fullTiles === 12, `${name} shows the whole stack in the larger tiles`);
    }
    if (stackPage) {
      const namesFit = await p.locator('.tile[data-plane]').evaluateAll(cards => cards.every(card => {
        const title = card.querySelector('.open-name').getBoundingClientRect();
        const name = card.querySelector('.plane-name').getBoundingClientRect();
        return name.left >= title.left && name.right <= title.right;
      }));
      check(namesFit, `${name} leaves every full plane name visible`);
      if (items.length === 12 && height < 560) check(before.fullTiles === 12, `${name} shows all 12 planes at a glance`);
    }
    if (items.length === 6 || (stackPage && items.length === 12 && width === 796)) {
      check(before.fullTiles === items.length, `${name} shows all ${items.length} tiles on the first screen (${before.fullTiles})`);
    }
    await checkGrowthLayout(p, width, height, hasSpeeds);
    // Each toolbar menu opens whole: inside the page and as wide as its rows,
    // so no row is cut and no click scrolls the menu sideways.
    for (const id of ['sort-menu', 'filters', 'layers']) {
      await showMenu(p, id);
      const pop = await p.locator(`#${id} > .panel-pop`).evaluate(e => {
        const r = e.getBoundingClientRect();
        return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, cut: e.scrollWidth - e.clientWidth};
      });
      check(pop.cut === 0 && pop.left >= 0 && pop.right <= width && pop.top >= 0 && pop.bottom <= height,
        `${name} opens ${id} whole (${JSON.stringify(pop)})`);
      await p.keyboard.press('Escape');
    }
    await showMenu(p, 'review');
    check(await p.locator('#sheet').isVisible() && await p.locator('#tp-play').isVisible(), `${name} opens Review with playback available`);
    const after = await layout();
    check(after.height === height && after.width === width && after.scrollY === 0
      && after.toolbarBottom === before.toolbarBottom, `${name} keeps the panel fixed when the drawer opens`);
    check((await smallText(p)).length === 0, `${name} has no text under 13 px`);
    await p.keyboard.press('Escape');
    const initial = await state(p);
    const subject = items.find(d => d.id === initial.order[0]);
    await tile(p, subject.id).locator('.stage').click({position: {x: 6, y: 6}});
    check((await state(p)).focus === subject.id && (await p.locator('#fv-title').textContent()) === byFocusTitle(subject),
      `${name} opens the chosen picture, naming the Fiji plane when applicable`);
    check(await p.locator('#fv-back').evaluate(e => getComputedStyle(e).outlineStyle === 'none'), `${name} leaves pointer focus without a ring`);
    const fit = await p.evaluate(() => {
      const stage = document.querySelector('#fv-stage'), canvas = document.querySelector('#fv-canvas');
      const title = document.querySelector('#fv-title');
      return {cw: canvas.clientWidth, ch: canvas.clientHeight, sw: stage.clientWidth, sh: stage.clientHeight,
        titleFits: title.scrollWidth <= title.clientWidth,
        scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight,
        focusScroll: document.querySelector('#focus').scrollHeight - document.querySelector('#focus').clientHeight};
    });
    const scale = Math.min(fit.sw / subject.preview.tile_w, fit.sh / subject.preview.tile_h);
    check(Math.abs(fit.cw - scale * subject.preview.tile_w) <= 1 && Math.abs(fit.ch - scale * subject.preview.tile_h) <= 1,
      `${name} uses the available focus area without distorting the image (${JSON.stringify(fit)})`);
    check(fit.scrollWidth === width && fit.scrollHeight === height && fit.focusScroll === 0,
      `${name} focus view has no document or image-panel scroll`);
    if (subject.plane?.axis === 'z') check(fit.titleFits, `${name} shows both the plane and Fiji number without clipping`);
    check(await p.locator('#fv-viewer :is(a,button)').count() === 1 && await p.locator('#focus-details .drawer').isHidden(),
      `${name} shows one viewer action and keeps details in the closed drawer`);
    check(await p.locator('#fv-canvas').evaluate(c => c.getContext('2d').imageSmoothingEnabled
      && c.getContext('2d').imageSmoothingQuality === 'high' && getComputedStyle(c).imageRendering === 'auto'),
    `${name} draws the enlarged preview with smooth interpolation`);
    check(!/QC flags|QC verdict|Proposed:|Sync by|result JSON|sha256|mtrack\.viewer|mt_export_viewer/i.test(await p.locator('body').innerText()),
      `${name} keeps storage and QC vocabulary off the focus screen`);
    await p.locator('#fv-back').click();
    check((await state(p)).focus === null && await p.locator('#grid').isVisible(), `${name} Back returns to the grid`);
    check((await state(p)).pos === initial.pos, `${name} Back restores the shared frame`);
    await panel.context.close();
  }

  {
    const linking = await open({width: 796, height: 860}, {theme: 'light', name: 'viewer link'});
    const {page: p, context: ctx} = linking;
    let linked = null, destination = null;
    for (const d of items.filter(d => d.viewer_html)) {
      const url = new URL(d.viewer_html, pathToFileURL(target));
      if (url.protocol !== 'file:') continue;
      if (await access(fileURLToPath(url)).then(() => true, () => false)) {
        linked = d;
        destination = url;
        break;
      }
    }
    const fallback = items.find(d => !d.viewer_html);
    if (fallback) {
      const button = tile(p, fallback.id).locator('button.open-name');
      check((await button.getAttribute('aria-label')).startsWith('Focus '), 'an unlinked tile advertises its focus view');
      await button.click();
      check((await state(p)).focus === fallback.id, 'an unlinked tile name opens its focus view');
      check(await p.locator('#fv-viewer button').innerText() === 'Copy for chat', 'an unlinked movie offers Copy for chat');
      // Exercise clipboard delivery without changing the workstation clipboard.
      await p.evaluate(() => {
        document.execCommand = () => false;
        Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.copiedRequest = text; }}});
      });
      await p.getByRole('button', {name: 'Copy for chat', exact: true}).click();
      const name = (fallback.identity.filename || fallback.label).replace(/\s+/g, ' ').trim();
      const subject = fallback.plane?.axis === 'z' ? `plane ${fallback.plane.index} of ${name}` : name;
      check(await p.evaluate(() => window.copiedRequest) === `Open ${subject} in the tracks viewer.`, 'Copy for chat delivers one plain request about the chosen image');
      check(await p.locator('#status').innerText() === 'Copied. Paste it into the chat.', 'copy success is confirmed in the notice');
      await p.evaluate(() => { navigator.clipboard.writeText = async () => { throw new Error('blocked clipboard'); }; });
      await p.getByRole('button', {name: 'Copy for chat', exact: true}).click();
      check(await p.locator('#copy-request').evaluate(e => !e.hidden && e.selectionStart === 0 && e.selectionEnd === e.value.length),
        'when the host blocks copying, the request remains selected');
      await p.keyboard.press('Escape');
      await p.keyboard.press('Escape');
    }
    const realViewer = !!linked;
    if (!linked) {
      // The committed mixed demo has no viewer files attached. Add a local
      // destination to a separate copy to exercise navigation on that page too.
      const copy = structuredClone(data);
      linked = copy.items[0];
      linked.viewer_html = 'linked-viewer.html';
      destination = pathToFileURL(resolve(out, linked.viewer_html));
      await writeFile(destination, '<!doctype html><title>Tracking viewer destination</title>');
      const withLink = resolve(out, 'linked-gallery.html');
      await writeFile(withLink, html.replace(/(<script id="mtrack-gallery-data" type="application\/json">)[\s\S]*?(<\/script>)/,
        (_, start, end) => start + JSON.stringify(copy).replace(/</g, '\\u003c') + end));
      await p.goto(pathToFileURL(withLink).href);
      await p.waitForFunction(() => window.mtrackGallery?.decoded().length > 0);
    }
    await tile(p, linked.id).locator('.stage').click();
    const link = p.getByRole('link', {name: 'Open in tracks viewer', exact: true});
    check(await link.getAttribute('href') === linked.viewer_html, 'the focus action uses the supplied viewer path');
    await Promise.all([p.waitForURL(destination.href), link.click()]);
    check(p.url() === destination.href && (realViewer
      ? await p.locator('#mtrack-app').count() === 1 : (await p.title()) === 'Tracking viewer destination'),
    `the focus action opens ${destination.href} (opened ${p.url()})`);
    check(ctx.pages().length === 1, 'the viewer opens in the same panel');
    await ctx.close();
  }

  // ── 1280 px, light: mount, paint, playback, jumps, unsync, ended ─────────
  const {page, context, readyMs} = await open({width: 1280, height: 900}, {theme: 'light', name: 'desktop'});
  if (stackPage) {
    const title = await page.locator('#title').textContent();
    check(title.includes(planes[0].identity.filename || 'one stack')
      && (!partialPlaneReport || title.startsWith(`Tracked ${planes.length} of ${planes[0].plane.count} surveyed planes · `)),
    'the title names the stack and a survey title counts tracked and surveyed planes');
    const lede = '(Fiji = plane + 1) · ' + rateWords(reportableRates, ' in µm/min');
    check(await page.locator('#lede').textContent() === lede
      && (await page.locator('body').innerText()).split('(Fiji = plane + 1)').length === 2
      && (await page.locator('#lede').boundingBox()).y > (await page.locator('#title').boundingBox()).y,
    'one Fiji offset appears under the title, with the growth-rate count or "None gave a growth rate"');
    const best = await page.locator('#grid').getAttribute('data-best-plane');
    for (const d of planes) {
      const heading = tile(page, d.id).locator('.open-name');
      const name = await heading.getAttribute('aria-label');
      check(name.includes('Plane ' + d.plane.index + (d.plane.count ? ' of ' + d.plane.count : '')), `${d.label} names its plane in the stack`);
      check(await heading.locator('.plane-name').innerText() === 'Plane ' + d.plane.index + (String(d.plane.index) === best ? ' · Best' : ''),
        `${d.label} has a readable, numbered tile header`);
    }
    if (best) {
      const bestItem = planes.find(d => String(d.plane.index) === best);
      const marked = page.locator('.tile[data-best]');
      check(!!bestItem && await marked.count() === 1 && await marked.getAttribute('data-id') === bestItem.id, 'the report marks exactly its recommended plane');
      const accents = await page.locator('.tile').evaluateAll(cards => cards.map(card => {
        const css = getComputedStyle(card);
        return {best: card.hasAttribute('data-best'), fill: css.backgroundColor, border: css.borderColor, weight: getComputedStyle(card.querySelector('.t-label')).fontWeight};
      }));
      const first = accents.find(a => a.best), others = accents.filter(a => !a.best);
      check(others.every(a => first.border === a.border && (first.fill !== a.fill || first.weight !== a.weight)), 'the recommended plane uses fill or weight');
      const reason = page.locator('#plane-summary');
      check(await reason.isVisible() && (await reason.innerText()).startsWith('Plane ' + best + ' '), 'the title states why the recommended plane came first');
      check(/growth (rate|segments)|comets|only plane tracked/.test(await reason.innerText()), 'the plane sentence gives the ranking criterion');
      check((await reason.boundingBox()).y > (await page.locator('#title').boundingBox()).y, 'the reason sits under the title');
      check(await marked.locator('.plane-name').innerText() === 'Plane ' + best + ' · Best', 'the leading tile always pairs Best with its plane number');
      check(await reason.evaluate(e => getComputedStyle(e).color === getComputedStyle(document.querySelector('#title')).color),
        'the reason uses the normal text colour');
      if (planes[0].identity.filename === 'Simulated EB3 z stack.tif' && best === '5' && planes.length === 12) {
        check((await reason.innerText()).includes('14, tied with planes 3, 6 and 7') && (await reason.innerText()).includes('4.4'),
          'the reason names the segment ties and the deciding comet count');
      }
      await showMenu(page, 'sort-menu');
      check(await page.locator('#sort option:checked').textContent() === 'Best first', 'the stack starts with Best first selected');
      await select(page, 'sort', 'plane');
      check(await page.locator('#sort-menu').evaluate(e => !e.open), 'choosing plane number closes Sort');
      check((await state(page)).order[0] === planes.reduce((first, d) => d.plane.index < first.plane.index ? d : first).id,
        'plane number changes the displayed order');
      check(await page.locator('#lede').textContent() === lede, 'sorting preserves the subtitle');
      await select(page, 'sort', 'best');
      check((await state(page)).order[0] === bestItem.id, 'Best first returns the recommended plane to the first tile');
    }
  } else {
    check(await page.locator('#lede').textContent() === rateWords(reportableRates, ''),
      'the header counts the movies\' growth rates or says none gave one');
  }
  check(!(await page.evaluate(() => document.getElementById('filters').open)), 'the filters disclosure is closed at load');
  check((await page.locator('#status').textContent()) === '', 'no idle status line at load');
  check(await page.locator('#sheet .btn.pri').count() === 1 && (await page.locator('#sheet .btn.pri').textContent()) === 'Save', 'the Review drawer has one Save menu for the mark and table exports');
  check(await page.locator('.btn.pri').count() === 1, 'the page has one primary button');
  check(await page.locator('#q').isHidden(), 'the search box stays behind Filters');
  await showMenu(page, 'layers');
  if (await page.evaluate(() => document.documentElement.dataset.theme !== 'light')) await page.locator('#theme').click();
  check(await page.evaluate(() => document.documentElement.dataset.theme) === 'light', 'the theme button switches to the light theme');
  check(await page.locator('.tile').count() === items.length, 'one tile per item');
  check((await page.locator('#count').textContent()).startsWith(`Showing ${items.length} of ${items.length}`), 'count names every movie');
  await page.waitForFunction(() => window.mtrackGallery.decoded().length >= 2);
  const painted = await tile(page, items[0].id).locator('canvas').evaluate(c => {
    const g = c.getContext('2d'), d = g.getImageData(0, 0, c.width, c.height).data;
    let lo = 255, hi = 0;
    for (let i = 0; i < d.length; i += 4 * 97) { lo = Math.min(lo, d[i]); hi = Math.max(hi, d[i]); }
    return hi - lo;
  });
  check(painted > 40, `first tile canvas is painted with imagery (range ${painted})`);
  const lastFrame = Math.max(...items.map(d => d.timeline.n_frames - 1));
  const startTime = items.some(d => d.timeline.n_frames === lastFrame + 1 && d.timeline.frame_interval_s !== null) ? ' · 0.0 s' : '';
  check(await page.locator('#tp-read').textContent() === `0 / ${lastFrame}${startTime}` && await page.locator('.plate-frame').count() === 0,
    'the shared counter starts at frame 0 with no redundant image labels');
  // A painted tile drops its wait message; one still off screen says why it is dark.
  // isHidden() is also true for a missing element, so count them first.
  check(await page.locator('#grid article.tile .stage-wait').count() === items.length, 'not every tile has a wait message');
  check(await tile(page, items[0].id).locator('.stage-wait').count() === 1 && await tile(page, items[0].id).locator('.stage-wait').isHidden(), 'a painted tile still shows its wait message');
  if (items.length > 6) {
    const short = await open({width: 390, height: 300}, {theme: 'light', name: 'lazy previews'});
    const last = tile(short.page, items.at(-1).id);
    check(await last.evaluate(t => t.getBoundingClientRect().top > t.closest('#grid').getBoundingClientRect().bottom + 192), 'the last tile starts beyond the preview-loading margin');
    check(await last.locator('.stage-wait').evaluate(e => !e.hidden && e.textContent === 'Preview loads when this tile is on screen'), 'an off-screen preview says when it will load');
    await last.scrollIntoViewIfNeeded();
    await short.page.waitForFunction(id => window.mtrackGallery.decoded().includes(id), items.at(-1).id);
    check(await last.locator('.stage-wait').isHidden(), 'scrolling inside the grid paints the formerly off-screen tile');
    await short.context.close();
  }
  // The theme button is named by its visible words.
  check(await page.locator('#theme').getAttribute('aria-label') === null && await page.getByRole('button', {name: 'Dark theme', exact: true}).count() === 1, 'the theme button name is not its visible label');
  // The skip link is a 24 px target with and without focus.
  const skipHeights = [await page.locator('a.skip').evaluate(a => a.getBoundingClientRect().height)];
  await page.locator('a.skip').focus();
  skipHeights.push(await page.locator('a.skip').evaluate(a => a.getBoundingClientRect().height));
  await page.locator('a.skip').blur();
  check(skipHeights.every(h => h >= 24), `skip link height ${skipHeights.join(' / ')} px is under 24`);
  const tiny = await smallText(page);
  check(tiny.length === 0, `1280 px: no text under 13 px: ${tiny.join(' | ')}`);
  await page.keyboard.press('Escape');
  await page.screenshot({path: resolve(out, 'w1280-light.png')});

  await page.getByRole('button', {name: 'Play', exact: true}).click();
  await page.waitForFunction(() => window.mtrackGallery.state().pos >= 6);
  await page.getByRole('button', {name: 'Pause', exact: true}).click();
  const played = await state(page);
  check(!played.playing && played.pos >= 6, 'playback advances shared time and pauses');
  for (const d of items) check(await frameOf(page, d.id) === Math.floor(played.pos + 1e-9), `${d.label} follows shared frame index`);

  await jumpInput(page, '10');
  check((await state(page)).pos === 10, 'typed frame jump lands on frame 10');
  check((await page.locator('#tp-read').textContent()).startsWith('10 / '), 'transport readout shows the typed frame');
  const stepped = items.filter(d => d.preview.step > 1);
  await playback(page, 'tp-fwd');
  const afterStep = (await state(page)).pos;
  check(afterStep > 10 && afterStep <= 10 + Math.min(...items.map(d => d.preview.step)), 'step forward moves to the next frame any tile shows');
  if (stepped.length) {
    const d = stepped[0];
    const canvas = tile(page, d.id).locator('canvas');
    const shownFrame = Math.min(d.preview.n - 1, Math.floor(afterStep / d.preview.step)) * d.preview.step;
    const drawn = await canvas.evaluate(e => e.toDataURL());
    await jumpInput(page, String(shownFrame));
    check(await canvas.evaluate(e => e.toDataURL()) === drawn, `${d.label} holds its preview image between acquired preview frames`);
  }

  // Shorter movies hold their last frame and read "ended".
  await playback(page, 'tp-end');
  const end = await state(page);
  const longest = Math.max(...items.map(d => d.timeline.n_frames - 1));
  check(end.pos === longest, 'last-frame button goes to the longest movie end');
  for (const d of items.filter(d => d.timeline.n_frames - 1 < longest)) {
    check((await tile(page, d.id).locator('.plate-state').textContent()).startsWith('Ended at frame'), `${d.label} reads ended past its last frame`);
  }

  // A tile taken out of sync stays put while shared time moves, then rejoins.
  const soloItem = items[1] || items[0];
  await playback(page, 'tp-start');
  await (await tileActions(page, soloItem.id)).getByRole('button', {name: 'Scrub separately'}).click();
  const range = tile(page, soloItem.id).locator('.solo input[type=range]');
  await range.fill(String(Math.min(20, soloItem.timeline.n_frames - 1) - (Math.min(20, soloItem.timeline.n_frames - 1) % soloItem.preview.step)));
  const soloFrame = await frameOf(page, soloItem.id);
  check(soloFrame > 0, 'the solo scrubber moves its own tile');
  await jumpInput(page, '3');
  check(await frameOf(page, soloItem.id) === soloFrame, 'shared time leaves a solo tile where it is');
  check(await frameOf(page, items[0].id) === 3 || soloItem === items[0], 'shared time moves the other tiles');
  check((await page.locator('#count').textContent()).includes('1 scrubbing separately'), 'count reports the solo tile');
  await tile(page, soloItem.id).locator('.solo').getByRole('button', {name: 'Follow shared time'}).click();
  check(await frameOf(page, soloItem.id) === 3, 'the tile rejoins shared time at the shared frame');
  check((await state(page)).focus === null, 'rejoining leaves the gallery grid open');

  // Time sync: offered only when every shown tile has a frame interval.
  const timed = items.filter(d => d.timeline.frame_interval_s !== null);
  const timeButton = page.locator('#sync-time');
  if (timed.length === items.length) {
    check(await timeButton.getAttribute('aria-disabled') === 'false', 'time sync offered when every tile has an interval');
  } else {
    check(await timeButton.getAttribute('aria-disabled') === 'true', 'time sync disabled while a shown tile lacks an interval');
    check((await page.locator('#sync-note').textContent()).includes("Time sync needs every tile's frame interval") && (await timeButton.getAttribute('title')).includes('none ('), 'the reason for disabled time sync is visible, and the Time tooltip names the movies');
  }
  if (timed.length >= 2) {
    // Hide the tiles with no interval through the page's own controls: mark
    // them Exclude, then show only movies not yet marked.
    const untimed = items.filter(d => d.timeline.frame_interval_s === null);
    for (const d of untimed) await (await tileActions(page, d.id)).getByRole('button', {name: 'Exclude', exact: true}).click();
    if (untimed.length) await select(page, 'f-mark', 'none');
    check(await timeButton.getAttribute('aria-disabled') === 'false', 'time sync available once every shown tile has an interval');
    await playback(page, 'sync-time');
    check((await state(page)).mode === 'time', 'time sync engaged');
    check((await page.locator('#goto-label').textContent()) === 'Go to time (s)', 'typed jump asks for seconds in time sync');
    const t = 30;
    await jumpInput(page, String(t));
    const shown = (await state(page)).shown;
    for (const d of timed) {
      const expected = Math.floor(t / d.timeline.frame_interval_s + 1e-6);
      check(shown.includes(d.id) && await frameOf(page, d.id) === expected, `${d.label} is shown and shows frame ${expected} at ${t} s (interval ${d.timeline.frame_interval_s} s)`);
    }
    await playback(page, 'sync-frame');
    if (untimed.length) {
      await select(page, 'f-mark', '*');
      for (const d of untimed) await (await tileActions(page, d.id)).getByRole('button', {name: 'Exclude', exact: true}).click();
    }
    check((await state(page)).mode === 'frame', 'back to frame sync');
  }

  // Sort and filter.
  await select(page, 'sort', 'label');
  check(await page.locator('#sort-menu').evaluate(e => !e.open), 'Sort closes on a choice');
  await showMenu(page, 'sort-menu');
  check(await page.locator('#sort option:checked').textContent() === 'Label', 'Sort shows the current order when reopened');
  const sorted = (await state(page)).order;
  const byLabel = [...items].sort((a, b) => a.label.localeCompare(b.label, 'en', {numeric: true}) || a.index - b.index).map(d => d.id);
  check(JSON.stringify(sorted) === JSON.stringify(byLabel), 'sort by label');
  await select(page, 'sort', 'verdict');
  const rank = d => d.tracked ? {fail: 3, warn: 2, pass: 1}[d.qc.verdict] : 0;
  const order = (await state(page)).order.map(id => items.find(d => d.id === id));
  check(order.every((d, i) => i === 0 || rank(order[i - 1]) >= rank(d)), 'sort by QC verdict puts the worst first');
  await select(page, 'sort', await defaultSort(page, stackPage));
  const codes = [...new Set(items.flatMap(d => d.qc.flags.map(f => f.code)))];
  if (codes.length) {
    const code = codes.find(c => items.some(d => !d.qc.flags.some(f => f.code === c))) || codes[0];
    await select(page, 'f-flag', code);
    const expected = items.filter(d => d.qc.flags.some(f => f.code === code)).length;
    check((await state(page)).shown.length === expected, `flag filter ${code} shows ${expected} movies`);
    check((await page.locator('#count').textContent()).startsWith(`Showing ${expected} of ${items.length}`), 'count follows the filter');
    check((await page.locator('#filters-summary').getAttribute('aria-label')).includes('1 active'), 'the filters disclosure counts the active filter');
    await select(page, 'f-flag', '*');
    // A tile's flag list gives each flag's message in words; the code is only in the exported sheet.
    const flagged = items.find(d => d.tracked && d.qc.flags.some(f => f.message !== flagDisplay(f)))
      || items.find(d => d.tracked && d.qc.flags.length);
    const flagBadge = (await tileActions(page, flagged.id)).locator('button.flags-btn');
    check(await flagBadge.count() === 1, `${flagged.label}: the tile's QC flag count is not a button`);
    await flagBadge.click();
    const listed = await tile(page, flagged.id).locator('.flag-list li').evaluateAll(lis => lis.map(li => ({
      code: (li.querySelector('.code') || {}).textContent || '', msg: (li.querySelector('.msg') || {}).textContent || '',
    })));
    check(listed.length === flagged.qc.flags.length && listed.every((l, i) => l.code === ''
      && l.msg.length > 0 && l.msg === flagDisplay(flagged.qc.flags[i])), 'a tile lists each QC flag in plain words, without the code');
    await flagBadge.click();
  }
  const query = items[0].label.slice(0, Math.max(3, Math.min(8, items[0].label.length)));
  await search(page, query);
  check(await page.locator('#f-group').isHidden() === (await page.locator('#f-group option').count() <= 1),
    'a Group filter with only All groups is hidden');
  const matching = items.filter(d => [d.label, d.group || '', d.identity.filename || ''].join(' ').toLowerCase().includes(query.toLowerCase())).length;
  check((await state(page)).shown.length === matching, 'text filter matches label, group or file');
  check((await page.locator('#title').textContent()).startsWith(`${matching} of ${items.length}`), 'the filtered title gives the shown and original counts');
  await page.keyboard.press('Escape');
  const filteredFrames = await page.locator('.tile canvas').evaluateAll(cs => cs.map(c => [c.clientWidth, c.clientHeight]));
  check(filteredFrames.every(([w, h]) => w > 0 && h > 0 && h < 1.6 * w), 'filtering keeps preview cards from stretching into tall empty mattes');
  await search(page, '');
  check((await state(page)).shown.length === items.length, 'clearing the filter shows every movie');
  // A search that shows only a shorter movie clamps the position; clearing it
  // brings back the position the reader chose.
  const shortest = [...items].sort((a, b) => a.timeline.n_frames - b.timeline.n_frames)[0];
  const far = Math.max(...items.map(d => d.timeline.n_frames - 1));
  if (shortest.timeline.n_frames - 1 < far && items.filter(d => d.label === shortest.label).length === 1) {
    await jumpInput(page, String(far));
    await search(page, shortest.label);
    check((await state(page)).pos < far, `a search for ${shortest.label} alone clamps the shared position`);
    await search(page, '');
    check((await state(page)).pos === far, `clearing the search returns to frame ${far} (at ${(await state(page)).pos})`);
  }

  // Triage: marks and a note reach both exports, with movie identity.
  await (await tileActions(page, items[0].id)).getByRole('button', {name: 'Keep', exact: true}).click();
  if (items[1]) {
    await (await tileActions(page, items[1].id)).getByRole('button', {name: 'Needs fix', exact: true}).click();
    await (await tileActions(page, items[1].id)).getByRole('button', {name: 'Note', exact: true}).click();
    await tile(page, items[1].id).locator('.note-in').fill('comet swap near frame 30, "quoted", =SUM(1)');
    await tile(page, items[1].id).locator('.note-in').press('Enter');
  }
  check((await page.locator('#sheet-counts').textContent()).startsWith(`Keep 1 · Needs fix ${items[1] ? 1 : 0}`), 'review sheet counts the marks');
  check(await (await tileActions(page, items[0].id)).getByRole('button', {name: 'Keep', exact: true}).getAttribute('aria-pressed') === 'true', 'the chosen mark is pressed');
  check((await tile(page, items[0].id).locator('.plate-mark').textContent()).includes('Keep'), 'a marked tile shows its mark on the imagery');
  await showMenu(page, 'review');
  await page.locator('#sheet-save > summary').click();
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', {name: 'Save marks', exact: true}).click();
  const file = resolve(out, 'review-sheet.json');
  await (await downloaded).saveAs(file);
  const sheet = JSON.parse(await readFile(file, 'utf8'));
  check(sheet.schema === 'mtrack.gallery.triage.v1', 'triage schema');
  check(/not measurements/.test(sheet.about), 'the export says marks are not measurements');
  check(sheet.gallery_id === data.gallery_id, 'the export names the gallery');
  check(sheet.items.length === items.length, 'every movie appears in the export');
  const first = sheet.items[0];
  check(first.reviewer_mark === 'keep' && first.result_id === items[0].identity.result_id, 'mark exported with the result id');
  check(first.source_sha256 === items[0].identity.source_sha256 && first.filename === items[0].identity.filename, 'export carries the movie identity');
  if (items[1]) check(sheet.items[1].reviewer_mark === 'needs_fix' && sheet.items[1].reviewer_note.startsWith('comet swap'), 'note exported');
  const csvDownload = page.waitForEvent('download');
  await page.getByRole('button', {name: 'Save table', exact: true}).click();
  const csvFile = resolve(out, 'review-sheet.csv');
  await (await csvDownload).saveAs(csvFile);
  const csv = await readFile(csvFile, 'utf8');
  // Three calibration lines first, as every mtrack table (io.csv_calibration_preamble).
  const csvLines = csv.split('\r\n');
  check(csvLines[0] === '# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)'
    && /^# pixel_size_um: (\S+ µm \((metadata|user)\)|unknown \(\S+\)|differs per movie \(see each result\))$/.test(csvLines[1])
    && /^# frame_interval_s: (\S+ s \((metadata|user)\)|unknown \(\S+\)|differs per movie \(see each result\))$/.test(csvLines[2]),
    `CSV calibration lines: ${JSON.stringify(csvLines.slice(0, 3))}`);
  const tracked = items.filter(d => d.tracked);
  const sameAxis = k => new Set(tracked.map(d => { const src = d.timeline[k.replace(/_um$|_s$/, '') + '_source'], v = d.timeline[k];
    return ((src === 'metadata' || src === 'user') && v !== null && v !== undefined ? String(v) : 'unknown') + '|' + (src || 'assumed'); })).size <= 1;
  check(/differs per movie/.test(csvLines[1]) === !sameAxis('pixel_size_um') && /differs per movie/.test(csvLines[2]) === !sameAxis('frame_interval_s'), `CSV calibration lines disagree with the tiles: ${JSON.stringify(csvLines.slice(1, 3))}`);
  check(csvLines[3].startsWith('item_id,label,group,plane,filename,source_sha256'), 'CSV header');
  check(csvLines.filter(Boolean).length === items.length + 4, 'one CSV row per movie');
  check(csv.includes('not a measurement'), 'CSV rows say the marks are not measurements');
  // One kind of value per CSV column: the record's z_reduction (a plane index
  // for a z-plane tile, a projection name otherwise) is split in two.
  // A quoted cell may hold commas, quotes and line breaks; split by RFC 4180.
  const parseCsv = text => {
    const rows = []; let row = [], cell = '', quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') quoted = false; else cell += c;
      } else if (c === '"') quoted = true;
      else if (c === ',') { row.push(cell); cell = ''; }
      else if (c === '\r' && text[i + 1] === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; i++; }
      else cell += c;
    }
    if (cell || row.length) { row.push(cell); rows.push(row); }
    return rows;
  };
  const csvRows = parseCsv(csvLines.slice(3).join('\r\n'));
  const head = csvRows[0];
  const zPlane = head.indexOf('z_plane'), zProj = head.indexOf('z_projection');
  check(zPlane > 0 && zProj === zPlane + 1 && !head.includes('z_reduction'), `CSV header splits z_reduction: ${head.join(',')}`);
  const idCol = head.indexOf('item_id');
  let zChecked = 0;
  for (const row of csvRows.slice(1)) {
    const item = items.find(d => d.id === row[idCol]);
    const z = item ? item.identity.z_reduction : undefined;
    check(row[zPlane] === '' || /^\d+$/.test(row[zPlane]), `z_plane holds only whole numbers: "${row[zPlane]}"`);
    check(row[zProj] === '' || /^[a-z]+$/.test(row[zProj]), `z_projection holds only names: "${row[zProj]}"`);
    check(row[zPlane] === (Number.isInteger(z) ? String(z) : '') && row[zProj] === (typeof z === 'string' ? z : ''), `${row[idCol]}: z_plane "${row[zPlane]}" / z_projection "${row[zProj]}" != record z_reduction ${JSON.stringify(z)}`);
    zChecked++;
  }
  check(zChecked === items.length, 'every CSV row had its z columns checked');
  // The JSON keeps the record's field as it is.
  check(sheet.items.every((r, i) => r.z_reduction === (items[i].identity.z_reduction ?? null)), 'the JSON sheet keeps z_reduction as the record has it');
  if (items[1]) check(csv.includes('"comet swap near frame 30, ""quoted"", =SUM(1)"'), 'CSV quotes a note with commas and quotes');
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value: {
    writeText: async () => { throw new Error('blocked clipboard'); },
  }}));
  await page.getByRole('button', {name: 'Copy marks', exact: true}).click();
  check(JSON.parse(await page.locator('#sheet-text').inputValue()).items.length === items.length, 'when blocked, Copy marks exposes the whole marks export for keyboard copy');
  await page.getByRole('button', {name: 'Copy table', exact: true}).click();
  check((await page.locator('#sheet-text').inputValue()).startsWith(csvLines[0]), 'Copy table offers the same spreadsheet export and calibration');
  check(await page.locator('#sheet-text').evaluate(e => !e.parentElement.hidden && e.selectionStart === 0 && e.selectionEnd === e.value.length),
    'the clipboard fallback selects the entire export');

  // A mouse click focuses the button; Space must then play, not press it again.
  const lastItem = items[items.length - 1];
  const excludeLast = (await tileActions(page, lastItem.id)).getByRole('button', {name: 'Exclude', exact: true});
  await excludeLast.click();
  await page.keyboard.press(' ');
  check(await excludeLast.getAttribute('aria-pressed') === 'true', 'Space after clicking Exclude leaves the mark in place');
  check((await state(page)).playing, 'Space after clicking a mark button plays');
  await page.keyboard.press(' ');
  check(!(await state(page)).playing, 'Space pauses again with the mark button still focused');
  const countsBefore = await page.locator('#sheet-counts').textContent();
  await showMenu(page, 'review');
  await page.locator('#clear-marks').click();
  await page.keyboard.press(' ');
  check((await page.locator('#sheet-counts').textContent()) === countsBefore, 'Space after one click on Clear all marks clears nothing');
  check(!/Cleared every mark/.test(await page.locator('#status').textContent()), 'Space does not confirm Clear all marks');
  await page.keyboard.press(' ');
  // Sliders take no typed text: after a click on the scrubber, Space and the step keys work.
  await jumpInput(page, '4');
  await page.locator('#tp-scrub').focus();
  await page.keyboard.press('.');
  check((await state(page)).pos > 4, 'full stop steps forward with the scrubber focused');
  await page.keyboard.press(' ');
  check((await state(page)).playing, 'Space plays with the scrubber focused');
  await page.keyboard.press(' ');
  check(!(await state(page)).playing, 'Space pauses with the scrubber focused');
  await context.close();

  // ── 650 px, dark: keyboard focus view, overflow, screenshots ────────────
  const narrow = await open({width: 650, height: 1000}, {theme: 'dark', name: 'panel'});
  const p2 = narrow.page;
  if (await p2.evaluate(() => document.documentElement.dataset.theme !== 'dark')) {
    await showMenu(p2, 'layers');
    await p2.locator('#theme').click();
    await p2.keyboard.press('Escape');
  }
  check(await p2.evaluate(() => document.documentElement.dataset.theme) === 'dark', 'the theme button switches to the dark theme');
  check(await p2.evaluate(() => getComputedStyle(document.body).backgroundColor) === 'rgb(23, 25, 29)', 'the dark theme paints the dark page token');
  check(await p2.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '650 px: no horizontal overflow');
  const cols = await p2.evaluate(() => {
    const t = [...document.querySelectorAll('.tile')].filter(e => e.offsetParent);
    return t.filter(e => e.offsetTop === t[0].offsetTop).length;
  });
  check(cols >= 2 && cols <= (stackPage ? 5 : 4), `650 px fits ${cols} columns for this gallery`);
  // Below 1000 px the playback options start closed, so the first row of tiles and their rates are on screen.
  check(await p2.evaluate(() => !document.getElementById('tp-more').open), '650 px: the playback options start closed');
  await p2.locator('#tp-read').click();
  check(await p2.locator('#goto-in').evaluate(e => document.activeElement === e), 'clicking the frame counter focuses its editor');
  await jumpInput(p2, '12');
  check(await p2.locator('#goto-in').isHidden(), 'Enter closes the frame editor');
  await p2.locator('#tp-read').click();
  await p2.locator('#goto-in').fill('1000');
  await p2.keyboard.press('Escape');
  check((await state(p2)).pos === 12 && await p2.locator('#goto-in').isHidden(), 'Escape cancels the frame edit');
  await p2.screenshot({path: resolve(out, 'w650-dark-grid.png')});
  // The page gathers each group under its first tile, so the order on screen
  // can differ from input order; follow the order the page defines.
  const seq = (await state(p2)).order.map(id => items.find(d => d.id === id));
  check(seq.length === items.length, `with no filter the page orders every movie (${seq.length} of ${items.length})`);
  const firstTile = tile(p2, seq[0].id);
  const firstName = firstTile.locator('.open-name');
  await firstName.focus();
  await p2.keyboard.press('ArrowRight');
  check((await state(p2)).pos > 12 && await firstName.evaluate(e => e === document.activeElement),
    'Right steps frames without moving keyboard focus to another tile');
  await p2.keyboard.press('ArrowLeft');
  check((await state(p2)).pos <= 12, 'Left steps back');
  await p2.keyboard.press('End');
  check((await state(p2)).pos === Math.max(...seq.map(d => d.timeline.n_frames - 1)), 'End goes to the last shared frame');
  await p2.keyboard.press('Home');
  check((await state(p2)).pos === 0, 'Home goes to the first frame');
  await p2.keyboard.press('Shift+ArrowRight');
  check((await state(p2)).pos === Math.min(10, lastFrame), 'Shift+Right steps ten acquired frames');
  await p2.keyboard.press('Shift+ArrowLeft');
  check((await state(p2)).pos === 0, 'Shift+Left steps ten acquired frames back');
  await p2.keyboard.press('.');
  const advanced = (await state(p2)).pos;
  check(advanced > 0, 'full stop goes forward');
  await p2.keyboard.press(',');
  check((await state(p2)).pos === 0, 'comma steps back');
  await p2.keyboard.press('Tab');
  check(await firstTile.locator('.tile-menu > summary').evaluate(e => e === document.activeElement), 'Tab reaches the tile actions');
  if (seq[1]) {
    await p2.keyboard.press('Tab');
    check(await tile(p2, seq[1].id).locator('.open-name').evaluate(e => e === document.activeElement), 'Tab continues to the next tile');
  } else await firstName.focus();
  const target2 = seq[1] || seq[0];
  const activeCard = tile(p2, target2.id);
  const keyboardStyle = await activeCard.evaluate(e => {
    const css = getComputedStyle(e);
    return {outline: css.outlineStyle, ring: css.outlineColor, ink: css.color, fill: css.backgroundColor};
  });
  check(keyboardStyle.outline === 'solid' && keyboardStyle.ring === keyboardStyle.ink && keyboardStyle.fill === 'rgb(43, 47, 54)',
    `keyboard focus uses a neutral outline and selected fill (got ${JSON.stringify(keyboardStyle)})`);
  await jumpInput(p2, '12');
  await activeCard.locator('.open-name').focus();
  await activeCard.locator('.open-name').evaluate(e => e.addEventListener('click', () => { window.focusEntry = window.mtrackGallery.state(); }, {once: true}));
  await p2.keyboard.press('Enter');
  check(await p2.locator('#focus').isVisible(), 'Enter opens the focus view');
  check((await p2.locator('#fv-title').textContent()) === byFocusTitle(target2), 'focus view shows the chosen movie');
  const start = Math.min(target2.preview.n - 1, Math.floor(Math.min(12, target2.timeline.n_frames - 1) / target2.preview.step)) * target2.preview.step;
  const entry = await p2.evaluate(() => window.focusEntry);
  check(entry?.playing && entry?.pos === start, 'focus view starts playing at the preview frame the tile displayed');
  await p2.getByRole('button', {name: 'Pause', exact: true}).click();
  await showMenu(p2, 'focus-details');
  if (target2.tracked && target2.qc.flags.length) check(await p2.locator('.flag-table tr').count() === target2.qc.flags.length, 'the details drawer lists every warning and note');
  if (target2.tracked) check(await p2.locator('#fv-tracks tbody tr').count() === target2.tracks.shown, 'the details drawer lists the tracks');
  const viewerText = await p2.locator('#fv-viewer').textContent();
  check(viewerText === (target2.viewer_html ? 'Open in tracks viewer' : 'Copy for chat'), 'focus shows the linked viewer or offers to copy a request');
  await p2.keyboard.press('Escape');
  await p2.waitForTimeout(250);
  await p2.screenshot({path: resolve(out, 'w650-dark-focus.png')});
  await p2.screenshot({path: resolve(out, 'w650-dark-focus-full.png'), fullPage: true});
  if (items.length > 2) {
    await p2.keyboard.press(']');
    check((await p2.locator('#fv-title').textContent()) === byFocusTitle(seq[2]), '] opens the next movie');
    await p2.keyboard.press('[');
  }
  await p2.keyboard.press('Escape');
  check(await p2.locator('#grid').isVisible() && !(await p2.locator('#focus').isVisible()), 'Escape returns to the grid');
  check(await tile(p2, target2.id).locator('.open-name').evaluate(e => e === document.activeElement), 'focus returns to the tile that was opened');
  check((await state(p2)).pos === 12, 'the grid keeps the same time position');
  await p2.keyboard.press(' ');
  await p2.waitForFunction(() => window.mtrackGallery.state().pos > 12);
  await p2.keyboard.press(' ');
  check(!(await state(p2)).playing && (await state(p2)).focus === null, 'Space plays and pauses without opening the focused tile');

  // An open tile note box takes up the note the focus view wrote, and holds
  // nothing after Clear all marks.
  const noted = tile(p2, items[0].id);
  await tileActions(p2, items[0].id);
  await noted.getByRole('button', {name: 'Note', exact: true}).click();
  await noted.locator('.note-in').pressSequentially('abc');
  await noted.getByRole('button', {name: `Open ${items[0].label} in the focus view`}).click();
  await showMenu(p2, 'focus-details');
  await p2.locator('#fv-note').fill('xyz from focus view');
  await p2.keyboard.press('Escape');
  await p2.keyboard.press('Escape');
  await tileActions(p2, items[0].id);
  await noted.locator('.note-in').evaluate(e => { e.focus(); e.setSelectionRange(e.value.length, e.value.length); });
  await noted.locator('.note-in').pressSequentially('d');
  check(await noted.locator('.note-in').inputValue() === 'xyz from focus viewd', 'an open tile note box continues the note the focus view wrote');
  await showMenu(p2, 'review');
  await p2.locator('#clear-marks').click();
  await p2.locator('#clear-marks').click();
  await tileActions(p2, items[0].id);
  await noted.locator('.note-in').pressSequentially('!');
  check(await noted.locator('.note-in').inputValue() === '!', 'an open tile note box holds no note after Clear all marks');
  await noted.locator('.note-in').press('Escape');
  await showMenu(p2, 'review');
  await p2.locator('#clear-marks').click();
  await p2.locator('#clear-marks').click();

  // Under a "Not yet marked" filter, marking the open movie hides it; the
  // focus view says so and Next opens the movie after it, not the first.
  if (items.length > 2) {
    await showMenu(p2, 'filters');
    await select(p2, 'f-mark', 'none');
    await (await tileActions(p2, seq[1].id)).getByRole('button', {name: `Open ${seq[1].label} in the focus view`}).click();
    await showMenu(p2, 'focus-details');
    await p2.locator('#fv-marks [data-mark="keep"]').click();
    check(!(await p2.locator('#fv-pos').textContent()).startsWith('2 of'), `the focus view position follows the filter after a mark (reads "${await p2.locator('#fv-pos').textContent()}")`);
    await p2.locator('#fv-next').click();
    check((await p2.locator('#fv-title').textContent()) === byFocusTitle(seq[2]), 'Next after marking under a mark filter opens the following movie');
    await p2.keyboard.press('Escape');
    await select(p2, 'f-mark', '*');
  }
  await narrow.context.close();

  // ── 740 px side pane: fixed sizes and automatic fit
  const pane = await open({width: 740, height: 900}, {theme: 'light', name: 'pane'});
  const colsAt = p => p.evaluate(() => {
    const t = [...document.querySelectorAll('.tile')].filter(e => e.offsetParent);
    return t.filter(e => e.offsetTop === t[0].offsetTop).length;
  });
  const available = 740 - 24;
  const gap = stackPage ? 6 : 8;
  const small = Math.min(6, Math.floor((available + gap) / ((stackPage ? 120 : 152) + gap)));
  const want = {Small: small, Large: 2};
  await showMenu(pane.page, 'layers');
  for (const [name, n] of Object.entries(want)) {
    await pane.page.getByRole('button', {name, exact: true}).click();
    const got = await colsAt(pane.page);
    check(got === Math.min(n, items.length), `740 px ${name} shows ${Math.min(n, items.length)} columns (got ${got})`);
  }
  await pane.page.getByRole('button', {name: 'Fit', exact: true}).click();
  check(await pane.page.getByRole('button', {name: 'Fit', exact: true}).getAttribute('aria-pressed') === 'true'
    && await colsAt(pane.page) >= 2, 'Fit restores an automatically sized tile grid');
  await pane.page.keyboard.press('Escape');
  // Clear all marks with nothing marked says so instead of asking twice.
  await showMenu(pane.page, 'review');
  await pane.page.locator('#clear-marks').click();
  check((await pane.page.locator('#clear-marks').textContent()) === 'Clear all marks' && /Nothing to clear/.test(await pane.page.locator('#status').textContent()), 'Clear all marks with nothing marked says there is nothing to clear');
  check((await pane.page.locator('#tp-play').getAttribute('title')).includes('Play or pause (Space)'), 'the Play button has a tooltip naming its key');
  // A tile carries nothing that is the same on every tile (VIEWER2 item 5): no
  // "rates in µm/min" (the unit sits beside the rate), no "No source file
  // recorded", and the "Growth rate" label is for screen readers only.
  for (const d of items) {
    const face = tile(pane.page, d.id), text = await face.innerText();
    check(!/rates in µm\/min|No source file recorded|Growth rate/.test(text) && await face.getByRole('group', {name: 'Growth rate', exact: true}).count() === 1, `${d.label}: the tile repeats filler: ${JSON.stringify(text.slice(0, 160))}`);
    if (d.timeline.units !== 'µm/min') check((await face.locator('.t-facts').textContent()).includes('rates in ' + d.timeline.units), `${d.label}: a tile in ${d.timeline.units} does not say so`);
  }
  // Space on a disclosure the keyboard focused opens it; it does not play.
  await pane.page.keyboard.press('Escape');
  await pane.page.locator('#filters summary').focus();
  await pane.page.keyboard.press(' ');
  check(await pane.page.evaluate(() => document.getElementById('filters').open) && !(await state(pane.page)).playing, 'Space on the keyboard-focused Filters disclosure opens it and does not play');
  await pane.context.close();

  // ── Marks across a reload and across galleries, the mark and group
  // filters, group heading counts, the whole tally, a long note, and the CSV
  // formula guard for a leading minus.
  {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'reduce', locale: 'en-US'});
    const pm = await ctx.newPage();
    watch(pm, 'marks');
    const ready = () => pm.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    const sheetNow = async p => JSON.parse(await p.evaluate(() => window.mtrackGallery.sheetJSON()));
    await pm.goto(pathToFileURL(target).href);
    await ready();
    await showMenu(pm, 'filters');
    await select(pm, 'f-mark', 'keep');
    check((await state(pm)).shown.length === 0, 'the Keep filter shows no movie while nothing is marked');
    await select(pm, 'f-mark', '*');
    const groupValues = await pm.locator('#f-group option').evaluateAll(os => os.map(o => o.value));
    if (groupValues.includes('')) {
      await select(pm, 'f-group', '');
      const shownIds = (await state(pm)).shown;
      const ungrouped = items.filter(d => d.group === null).map(d => d.id);
      check(JSON.stringify(shownIds) === JSON.stringify(ungrouped), `the no-group filter shows the ${ungrouped.length} ungrouped movies (shows ${shownIds.length})`);
      await select(pm, 'f-group', '*');
    }
    const heads = await pm.locator('.group-head h2').evaluateAll(hs => hs.map(h => [h.firstChild.textContent, parseInt(h.querySelector('.n').textContent, 10)]));
    check(heads.length > 0 || !items.some(d => d.group), 'grouped movies get group headings');
    for (const [name, n] of heads) {
      const members = items.filter(d => (d.group === null ? 'No group' : d.group) === name).length;
      check(n === members, `the ${name} heading counts its ${members} movies (reads ${n})`);
    }
    const a = items[0];
    await (await tileActions(pm, a.id)).getByRole('button', {name: 'Keep', exact: true}).click();
    await (await tileActions(pm, a.id)).getByRole('button', {name: 'Note', exact: true}).click();
    await tile(pm, a.id).locator('.note-in').fill('n'.repeat(400));
    await tile(pm, a.id).locator('.note-in').press('Enter');
    const b = items[1];
    if (b) {
      await (await tileActions(pm, b.id)).getByRole('button', {name: 'Needs fix', exact: true}).click();
      await (await tileActions(pm, b.id)).getByRole('button', {name: 'Note', exact: true}).click();
      await tile(pm, b.id).locator('.note-in').fill('-2+3 px drift');
      await tile(pm, b.id).locator('.note-in').press('Enter');
    }
    const tally = `Keep 1 · Needs fix ${b ? 1 : 0} · Exclude 0 · Not yet marked ${items.length - (b ? 2 : 1)}.`;
    check((await pm.locator('#sheet-counts').textContent()) === tally, `the review sheet tallies every mark: ${tally}`);
    check((await sheetNow(pm)).items[0].reviewer_note.length === 400, 'a 400-character note is exported whole');
    if (b) check(/(^|,)'-2\+3 px drift(,|\r)/m.test(await pm.evaluate(() => window.mtrackGallery.sheetCSV())), 'the CSV quotes a note that starts with a minus as text');
    await pm.reload();
    await ready();
    check(await (await tileActions(pm, a.id)).getByRole('button', {name: 'Keep', exact: true}).getAttribute('aria-pressed') === 'true', 'a mark survives a reload in the same browser');
    check((await sheetNow(pm)).items[0].reviewer_note.length === 400, 'a note survives a reload in the same browser');
    // A second gallery opened in the same browser keeps its own marks.
    const html2 = html.split(data.gallery_id).join(data.gallery_id.slice(0, -4) + 'f00d');
    const second = resolve(out, 'second-gallery.html');
    await writeFile(second, html2);
    const p2nd = await ctx.newPage();
    watch(p2nd, 'second gallery');
    await p2nd.goto(pathToFileURL(second).href);
    await p2nd.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    const counts2 = (await sheetNow(p2nd)).counts;
    check(counts2.keep === 0 && counts2.needs_fix === 0 && counts2.unmarked === items.length, `a second gallery in the same browser shows no marks from the first (${JSON.stringify(counts2)})`);
    // Two tabs of one gallery: a mark made in each survives.
    const tabB = await ctx.newPage();
    watch(tabB, 'second tab');
    await tabB.goto(pathToFileURL(target).href);
    await tabB.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    const c = items[2] || items[0];
    await (await tileActions(tabB, c.id)).getByRole('button', {name: 'Exclude', exact: true}).click();
    await pm.waitForFunction(id => JSON.parse(window.mtrackGallery.sheetJSON()).items.some(r => r.item_id === id && r.reviewer_mark === 'exclude'), c.id, {timeout: 5000}).catch(() => {});
    if (b) await (await tileActions(pm, b.id)).getByRole('button', {name: 'Exclude', exact: true}).click();
    await tabB.reload();
    await tabB.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    const rowsB = (await sheetNow(tabB)).items;
    const markIn = id => (rowsB.find(r => r.item_id === id) || {}).reviewer_mark;
    check(markIn(c.id) === 'exclude' && markIn(a.id) === 'keep' && (!b || markIn(b.id) === 'exclude'), `marks made in two tabs of one gallery both survive (${a.id} ${markIn(a.id)}, ${c.id} ${markIn(c.id)})`);
    await tabB.close();
    // The no-group filter needs an ungrouped movie; when every movie has a
    // group, test it on a copy with the last movie's group removed.
    if (items.every(d => d.group !== null) && items.length > 1) {
      const variant = JSON.parse(JSON.stringify(data));
      variant.items[variant.items.length - 1].group = null;
      variant.gallery_id = data.gallery_id.slice(0, -4) + 'beef';
      // A curated tile states the pair the focus view's "Tracks in result"
      // fact states: every track in the result, then how many were rejected.
      const cur = variant.items.find(d => d.tracked && d.tracks.n >= 3);
      if (cur) {
        cur.curation = {curated: true, n_verified: 0, n_rejected: 2};
        cur.tracks.rejected = 2;
        const f = cur.facts.find(x => x.label === 'Tracks in result');
        if (f) f.detail = '2 rejected';
      }
      const html3 = html.replace(/(<script id="mtrack-gallery-data" type="application\/json">)[\s\S]*?(<\/script>)/,
                                 (_, open, close) => open + JSON.stringify(variant).replace(/</g, '\\u003c') + close);
      const third = resolve(out, 'ungrouped-gallery.html');
      await writeFile(third, html3);
      const p3 = await ctx.newPage();
      watch(p3, 'ungrouped gallery');
      await p3.goto(pathToFileURL(third).href);
      await p3.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
      await showMenu(p3, 'filters');
      await select(p3, 'f-group', '');
      const shown3 = (await state(p3)).shown;
      check(JSON.stringify(shown3) === JSON.stringify([variant.items[variant.items.length - 1].id]), `the no-group filter shows only the ungrouped movie (shows ${shown3.length})`);
      await select(p3, 'f-group', '*');
      if (cur) {
        const fact = cur.facts.find(x => x.label === 'Tracks in result');
        const want = `${fact.value.toLocaleString('en-US')} tracks in the table (${fact.detail})`;
        const line = await tile(p3, cur.id).locator('.t-facts').textContent();
        check(line.includes(want), `a curated tile states the focus view's track pair "${want}" (reads "${line}")`);
        await (await tileActions(p3, cur.id)).getByRole('button', {name: `Open ${cur.label} in the focus view`}).click();
        const chips = await p3.locator('#fv-detail-chips').textContent();
        check(chips.includes(want), `the focus view's track line reads "${want}" too (reads "${chips}")`);
        await p3.keyboard.press('Escape');
      }
    }
    // ArrowDown and ArrowUp go to the nearest tile in the next row, also when
    // a group heading makes the rows different lengths.
    const boxes = await pm.locator('#grid .tile').evaluateAll(ts => ts.map(t => ({id: t.dataset.id, top: t.offsetTop, c: t.offsetLeft + t.offsetWidth / 2})));
    const rowTops = [...new Set(boxes.map(x => x.top))].sort((x, y) => x - y);
    const nearestIn = (top, c) => boxes.filter(x => x.top === top).reduce((m, x) => (!m || Math.abs(x.c - c) < Math.abs(m.c - c) ? x : m), null);
    let vertical = 0;
    for (const from of boxes) {
      const k = rowTops.indexOf(from.top);
      for (const [key, dir] of [['ArrowDown', 1], ['ArrowUp', -1]]) {
        if (k + dir < 0 || k + dir >= rowTops.length) continue;
        const want = nearestIn(rowTops[k + dir], from.c).id;
        await tile(pm, from.id).focus();
        await pm.keyboard.press(key);
        const got = await pm.evaluate(() => document.activeElement.closest('.tile')?.dataset.id);
        if (got !== want) { check(false, `${key} from ${from.id} goes to ${want}, the nearest tile in the next row (went to ${got})`); }
        vertical++;
      }
    }
    check(vertical > 0 || rowTops.length < 2, `ArrowDown and ArrowUp reach the nearest tile in the next row (${vertical} moves checked)`);

    // Groups that interleave in input order still get one heading each, and
    // the keyboard order follows the screen.
    const groupsInOrder = [...new Set(items.map(d => d.group))];
    if (groupsInOrder.length > 1 && items.length > 2) {
      const mixed = JSON.parse(JSON.stringify(data));
      const moved = mixed.items.pop();
      mixed.items.splice(1, 0, moved);
      // A distinct id, also when the page under test is itself this copy.
      mixed.gallery_id = data.gallery_id.slice(0, -4) + (data.gallery_id.endsWith('cafe') ? 'fade' : 'cafe');
      const html4 = html.replace(/(<script id="mtrack-gallery-data" type="application\/json">)[\s\S]*?(<\/script>)/,
                                 (_, open, close) => open + JSON.stringify(mixed).replace(/</g, '\\u003c') + close);
      const fourth = resolve(out, 'interleaved-gallery.html');
      await writeFile(fourth, html4);
      const p4 = await ctx.newPage();
      watch(p4, 'interleaved gallery');
      await p4.goto(pathToFileURL(fourth).href);
      await p4.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
      const heads4 = await p4.locator('.group-head h2').evaluateAll(hs => hs.map(h => [h.firstChild.textContent, parseInt(h.querySelector('.n').textContent, 10)]));
      const names4 = heads4.map(h => h[0]);
      check(new Set(names4).size === names4.length, `interleaved groups get one heading each (${names4.join(', ')})`);
      const domOrder = await p4.locator('#grid .tile').evaluateAll(ts => ts.map(t => t.dataset.id));
      const groupAt = id => mixed.items.find(d => d.id === id).group ?? 'No group';
      const runs = [];
      for (const id of domOrder) {
        const group = groupAt(id);
        if (runs.at(-1)?.[0] === group) runs.at(-1)[1]++;
        else runs.push([group, 1]);
      }
      check(JSON.stringify(heads4) === JSON.stringify(runs), `the About drawer lists each run of tiles (${JSON.stringify(heads4)} vs ${JSON.stringify(runs)})`);
      check(JSON.stringify((await state(p4)).order) === JSON.stringify(domOrder), 'the keyboard order follows the tiles on screen');

      // Under "Not yet marked", marking the first tile hides it. Its group
      // keeps its place, and Next, ], [ and the arrow keys follow the screen.
      const item4 = id => mixed.items.find(d => d.id === id);
      const label4 = id => item4(id).label;
      const focus4 = id => byFocusTitle(item4(id));
      await showMenu(p4, 'filters');
      await select(p4, 'f-mark', 'none');
      const before4 = (await state(p4)).order;
      check(before4.length === mixed.items.length, `with nothing marked, "Not yet marked" shows every movie (${before4.length} of ${mixed.items.length})`);
      await (await tileActions(p4, before4[0])).getByRole('button', {name: `Open ${label4(before4[0])} in the focus view`}).click();
      await showMenu(p4, 'focus-details');
      await p4.locator('#fv-marks [data-mark="keep"]').click();
      const after4 = (await state(p4)).order;
      check(JSON.stringify(after4) === JSON.stringify(before4.slice(1)), `marking the first tile under "Not yet marked" moves no group (order ${after4.join(', ')})`);
      await p4.locator('#fv-next').click();
      check((await p4.locator('#fv-title').textContent()) === focus4(before4[1]), `Next after marking the first tile of interleaved groups opens ${label4(before4[1])} (opened ${await p4.locator('#fv-title').textContent()})`);
      await p4.keyboard.press(']');
      check((await p4.locator('#fv-title').textContent()) === focus4(before4[2]), `] then opens ${label4(before4[2])}, the next tile on screen`);
      await p4.keyboard.press('[');
      check((await p4.locator('#fv-title').textContent()) === focus4(before4[1]), `[ returns to ${label4(before4[1])}`);
      await p4.keyboard.press('Escape');
      const heads4After = await p4.locator('.group-head h2').evaluateAll(hs => hs.map(h => h.firstChild.textContent));
      check(JSON.stringify(heads4After) === JSON.stringify(names4), `the group headings keep their order after a mark (${heads4After.join(', ')})`);
      const domOrder4 = await p4.locator('#grid .tile').evaluateAll(ts => ts.map(t => t.dataset.id));
      check(JSON.stringify(domOrder4) === JSON.stringify(after4), 'after a mark the keyboard order still follows the tiles on screen');
      const last4 = before4.length - 1;
      await tile(p4, before4[last4 - 1]).locator('.open-name').focus();
      await p4.keyboard.press('Tab');
      await p4.keyboard.press('Tab');
      check(await p4.evaluate(() => document.activeElement.closest('.tile')?.dataset.id) === before4[last4],
        `Tab from ${before4[last4 - 1]} through its actions reaches ${before4[last4]}`);
      await select(p4, 'f-mark', '*');
    }
    await ctx.close();
  }

  // ── Blocked storage: the page says marks last only for this visit.
  {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'no-preference', locale: 'en-US'});
    await ctx.addInitScript(() => Object.defineProperty(window, 'localStorage', {get() { throw new DOMException('blocked for the test', 'SecurityError'); }}));
    const pb = await ctx.newPage();
    watch(pb, 'blocked storage');
    await pb.goto(pathToFileURL(target).href);
    await pb.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    check(/keeps marks and notes only until the page reloads/.test(await pb.locator('#status').textContent()), 'with storage blocked, the page says marks last only for this visit');
    await ctx.close();
  }
  // Claude Science's in-memory stand-in never throws and forgets
  // everything on a reload; the page must warn for it too.
  {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'no-preference', locale: 'en-US'});
    await ctx.addInitScript(() => {
      const m = {};
      const shim = {getItem(k) { return k in m ? m[k] : null; }, setItem(k, v) { m[k] = String(v); }, removeItem(k) { delete m[k]; }, clear() { for (const k in m) delete m[k]; }, key(i) { return Object.keys(m)[i] ?? null; }, get length() { return Object.keys(m).length; }};
      Object.defineProperty(window, 'localStorage', {value: shim, configurable: true});
    });
    const ps = await ctx.newPage();
    watch(ps, 'storage stand-in');
    await ps.goto(pathToFileURL(target).href);
    await ps.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
    check(/keeps marks and notes only until the page reloads/.test(await ps.locator('#status').textContent()), 'with an in-memory storage stand-in, the page says marks last only until a reload');
    await ctx.close();
  }

  // ── Playback through the end on a fake clock: Loop on shows the last frame
  // and wraps; Loop off stops on the last frame. A wall clock would let a
  // stalled runner pass the broken page, so time here moves only when told.
  {
    const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'reduce', locale: 'en-US'});
    const pc = await ctx.newPage();
    watch(pc, 'clock');
    await pc.clock.install();
    await pc.goto(pathToFileURL(target).href);
    for (let i = 0; i < 100 && !(await pc.evaluate(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0)); i++) await pc.clock.runFor(100);
    const gridTop = () => pc.locator('#grid').evaluate(e => e.getBoundingClientRect().top);
    const top = await gridTop();
    await jumpInput(pc, '3');
    check(await pc.locator('#status').isVisible() && await gridTop() === top, 'status overlays the strip without moving the grid');
    await pc.clock.runFor(5500);
    check(await pc.locator('#status').isVisible(), 'the status stays visible before six seconds');
    await pc.clock.runFor(600);
    check(await pc.locator('#status').isHidden(), 'the status clears after six seconds');
    const throughEnd = async mode => {
      for (const loop of [true, false]) {
        if ((await pc.locator('#loop').getAttribute('aria-pressed') === 'true') !== loop) await playback(pc, 'loop');
        await playback(pc, 'tp-end');
        const last = (await state(pc)).pos;
        await playback(pc, 'tp-back');
        await pc.locator('#tp-play').click();
        const seen = [];
        for (let i = 0; i < 150; i++) { await pc.clock.runFor(1000 / 60); seen.push(await state(pc)); }
        const atLast = seen.filter(s => s.pos === last).length;
        if (loop) {
          check(atLast > 0, `${mode} sync, Loop on: playback shows the last position ${last} (seen ${atLast} times)`);
          check(seen.some((s, i) => i && s.pos < seen[i - 1].pos), `${mode} sync, Loop on: playback wraps to the start`);
          check(seen[seen.length - 1].playing, `${mode} sync, Loop on: still playing after the wrap`);
          await pc.locator('#tp-play').click();
        } else {
          const final = seen[seen.length - 1];
          check(atLast > 0 && !final.playing && final.pos === last, `${mode} sync, Loop off: playback stops on the last position ${last} (pos ${final.pos}, playing ${final.playing})`);
          check(await pc.locator('#tp-play').getAttribute('aria-label') === 'Play', `${mode} sync, Loop off: the button reads Play after the end`);
        }
      }
    };
    await throughEnd('frame');
    const untimed = items.filter(d => d.timeline.frame_interval_s === null);
    if (items.length - untimed.length >= 1) {
      for (const d of untimed) await (await tileActions(pc, d.id)).getByRole('button', {name: 'Exclude', exact: true}).click();
      if (untimed.length) {
        await showMenu(pc, 'filters');
        await select(pc, 'f-mark', 'none');
      }
      await playback(pc, 'sync-time');
      check((await state(pc)).mode === 'time', 'fake clock: time sync engaged');
      await throughEnd('time');
    }
    await ctx.close();
  }

  // ── Growth rate on each tile, as the result's qc.trust records it ────────
  // The median only when the status is usable or usable with caveats, the
  // status in words always, a withheld number never; the flag count stays
  // reachable. Then the growth-rate filter and sort, the review sheet's
  // fields, the track list's path speed and its excluded marks, and a copy
  // with a result that has no trust block and a movie that was not tracked.
  {
    const WORDS = {usable: 'Usable', usable_with_caveats: 'Usable with caveats', withheld: 'Withheld',
                   not_measured: 'Not measured', unreadable: 'Status unreadable', no_record: 'No trust record', untracked: 'Not tracked'};
    const ORDER = Object.keys(WORDS);
    const keyOf = d => !d.tracked ? 'untracked' : d.trust ? d.trust.growth_rate.status : 'no_record';
    const rateText = v => v.toLocaleString('en-US', {minimumFractionDigits: 1, maximumFractionDigits: 1});
    const isDemo = data.title === DEMO_TITLE;
    const openTrust = async (file, name) => {
      const ctx = await browser.newContext({viewport: {width: 1280, height: 900}, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'reduce', locale: 'en-US'});
      const p = await ctx.newPage();
      watch(p, name);
      await p.goto(pathToFileURL(file).href);
      await p.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
      return {ctx, p};
    };
    // Every tile's growth-rate line against the page data.
    const tileFaces = async (p, list, where) => {
      for (const d of list) {
        const face = tile(p, d.id).locator('.t-rate');
        check(await face.count() === 1, `${where} ${d.label}: the tile shows one growth-rate line`);
        const chip = await face.locator('.t-trust .bt').textContent();
        // A withheld chip may add its reason: a clause of 6 words or fewer from the tile's own trust line.
        const reason = chip.startsWith(WORDS[keyOf(d)] + ': ') ? chip.slice(WORDS[keyOf(d)].length + 2) : null;
        check(chip === WORDS[keyOf(d)] || (keyOf(d) === 'withheld' && reason !== null
          && reason.split(/\s+/).length <= 6 && (d.trust?.growth_rate?.line || '').includes(reason)),
        `${where} ${d.label}: the growth-rate chip reads "${chip}", want "${WORDS[keyOf(d)]}" or "Withheld: <reason from the trust line>"`);
        const rv = face.locator('.rv');
        if (printable(d)) {
          const want = `${rateText(d.trust.growth_rate.median)} ${d.trust.growth_rate.unit}`;
          const got = await rv.count() ? await rv.textContent() : 'nothing';
          check(got === want, `${where} ${d.label}: the tile prints the usable growth rate "${want}" (reads "${got}")`);
        } else {
          check(await rv.count() === 0, `${where} ${d.label}: a ${keyOf(d)} growth rate prints a number on the tile`);
        }
        if (d.trust) check(await face.locator('.t-trust').getAttribute('title') === d.trust.growth_rate.line, `${where} ${d.label}: the chip's tooltip is not the trust line`);
        check((await tile(p, d.id).getAttribute('title')).toLowerCase().includes(WORDS[keyOf(d)].toLowerCase()),
          `${where} ${d.label}: the tile tooltip gives the full status`);
        if (d.tracked) {
          const warnings = d.qc.flags.filter(f => f.level !== 'info').length, notes = d.qc.flags.length - warnings;
          const words = [warnings ? `${warnings} warning${warnings === 1 ? '' : 's'}` : '', notes ? `${notes} note${notes === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ') || 'No warnings or notes';
          check((await tile(p, d.id).locator('.flags-btn').allTextContents()).join('|') === words, `${where} ${d.label}: the tile's flag count should read "${words}"`);
        }
      }
    };
    const {ctx, p: pt} = await openTrust(target, 'trust');
    const usable = items.filter(printable), withheld = items.filter(d => keyOf(d) === 'withheld');
    if (isDemo) check(usable.length >= 1 && withheld.length >= 1, `the demo needs a usable and a withheld tile (${usable.length} usable, ${withheld.length} withheld)`);
    await tileFaces(pt, items, 'page');
    // A withheld tile: no number in its page data; the focus view prints the
    // trust line and its numbers read "withheld".
    if (withheld.length) {
      const w = withheld[0];
      check(w.trust.growth_rate.median === null, `${w.label}: the page data for a withheld growth rate holds a number`);
      await (await tileActions(pt, w.id)).getByRole('button', {name: `Open ${w.label} in the focus view`}).click();
      check((await pt.locator('#fv-trust').textContent()).includes(w.trust.growth_rate.line), `${w.label}: the focus view does not print the growth-rate trust line`);
      const row = pt.locator('#fv-facts dt:text-is("Growth rate, median") + dd .val');
      const got = await row.count() ? await row.textContent() : null;
      check(got === 'withheld', `${w.label}: the focus view's growth-rate number reads "${got}", want "withheld"`);
      // "Withheld", or "Withheld: <reason>" with a clause of 6 words or fewer from the trust line; never a number.
      const fvChip = await pt.locator('#fv-chips .t-trust .bt').textContent();
      const fvReason = fvChip.startsWith('Withheld: ') ? fvChip.slice('Withheld: '.length) : null;
      check((fvChip === 'Withheld' || (fvReason !== null && fvReason.split(/\s+/).length <= 6 && w.trust.growth_rate.line.includes(fvReason)))
        && await pt.locator('#fv-chips .rv').count() === 0, `${w.label}: the focus view's growth-rate line is not "Withheld" with at most its short reason`);
      await pt.keyboard.press('Escape');
    } else check(!isDemo, 'the demo has no withheld tile, so a withheld tile was not checked');
    if (usable.length) {
      const u = usable[0];
      await (await tileActions(pt, u.id)).getByRole('button', {name: `Open ${u.label} in the focus view`}).click();
      const want = `${rateText(u.trust.growth_rate.median)} ${u.trust.growth_rate.unit}`;
      check((await pt.locator('#fv-chips .rv').textContent()) === want, `${u.label}: the focus view prints the usable growth rate ${want}`);
      check(await pt.locator('#fv-chips .bt').innerText() === WORDS[keyOf(u)], `${u.label}: focus restores the full growth-rate status`);
      check((await pt.locator('#fv-trust').textContent()).includes(u.trust.growth_rate.line), `${u.label}: the focus view does not print the growth-rate trust line`);
      await pt.keyboard.press('Escape');
    } else check(!isDemo, 'the demo has no usable tile, so a usable tile was not checked');
    // The growth-rate filter shows each status's movies; the menu counts them.
    await showMenu(pt, 'filters');
    const present = ORDER.filter(k => items.some(d => keyOf(d) === k));
    const options = await pt.locator('#f-trust option').evaluateAll(os => os.map(o => [o.value, o.textContent]));
    check(JSON.stringify(options.map(o => o[0])) === JSON.stringify(['*', ...present]), `the growth-rate filter offers All and the statuses present (${options.map(o => o[0]).join(', ')})`);
    for (const k of present) {
      await select(pt, 'f-trust', k);
      const want = items.filter(d => keyOf(d) === k).map(d => d.id);
      const shown = (await state(pt)).shown;
      check(JSON.stringify(shown) === JSON.stringify(want), `growth-rate filter ${k} shows ${want.length} movies (shows ${shown.length})`);
      const lede = await pt.locator('#lede').innerText();
      const rated = items.filter(d => keyOf(d) === k && printable(d)).length;
      check(lede.endsWith(rateWords(rated, stackPage ? ' in µm/min' : '')) && !/\b0 growth rate/u.test(lede),
        `growth-rate filter ${k} keeps the header wording for the shown status ("${lede}")`);
      check(options.find(o => o[0] === k)[1].endsWith(`${WORDS[k]} (${want.length})`), `the ${k} filter option counts its ${want.length} movies ("${options.find(o => o[0] === k)[1]}")`);
      check((await pt.locator('#filters-summary').getAttribute('aria-label')).includes('1 active'), 'the filters disclosure counts the growth-rate filter');
    }
    await select(pt, 'f-trust', '*');
    // Sorted usable first; within a status, the higher printed rate first.
    await select(pt, 'sort', 'trust');
    const sortedT = (await state(pt)).order.map(id => items.find(d => d.id === id));
    const rank = d => ORDER.indexOf(keyOf(d)), rateOf = d => printable(d) ? d.trust.growth_rate.median : 0;
    check(sortedT.length === items.length && sortedT.every((d, i) => i === 0 || rank(sortedT[i - 1]) < rank(d) || (rank(sortedT[i - 1]) === rank(d) && rateOf(sortedT[i - 1]) >= rateOf(d))), `sort by growth rate puts usable first and the higher rate first (${sortedT.map(keyOf).join(', ')})`);
    await select(pt, 'sort', await defaultSort(pt, stackPage));
    // The saved files keep every triage v1 field and add the figures the marks
    // rest on: the track count, the growth-rate status and the usable median.
    const sheetT = JSON.parse(await pt.evaluate(() => window.mtrackGallery.sheetJSON()));
    check(JSON.stringify(Object.keys(sheetT)) === JSON.stringify(['schema', 'about', 'mark_meanings', 'gallery_id', 'gallery_title', 'gallery_generated_at', 'exported_at', 'counts', 'items']), `the review sheet's top-level fields changed: ${Object.keys(sheetT).join(', ')}`);
    const ROW = ['item_id', 'label', 'group', 'plane', 'filename', 'source_sha256', 'frames_sha256', 'result_id', 'analysis_result_id', 'channel', 'z_reduction', 'tracked', 'qc_verdict', 'qc_flag_codes', 'n_tracks', 'growth_trust', 'growth_rate_um_min', 'reviewer_mark', 'reviewer_note', 'proposed_mark'];
    check(sheetT.items.every(r => JSON.stringify(Object.keys(r)) === JSON.stringify(ROW)), 'a review-sheet row gained or lost a field');
    // Each row carries what its tile shows: the status word key, the median only
    // when qc.trust lets the tile print it (a blank otherwise), and the count.
    for (const [i, d] of items.entries()) {
      const r = sheetT.items[i];
      check(r.item_id === d.id, `${d.label}: sheet row ${i} is item ${r.item_id}, want ${d.id}`);
      check(r.growth_trust === keyOf(d), `${d.label}: the sheet's growth_trust is ${r.growth_trust}, the tile shows ${keyOf(d)}`);
      check(r.growth_rate_um_min === (printable(d) ? d.trust.growth_rate.median : null), `${d.label}: the sheet's growth rate is ${r.growth_rate_um_min}, want ${printable(d) ? d.trust.growth_rate.median : null}`);
      check(r.n_tracks === (d.tracked ? d.tracks.n : null), `${d.label}: the sheet's n_tracks is ${r.n_tracks}, want ${d.tracked ? d.tracks.n : null}`);
      const base = {usable: 'keep', usable_with_caveats: 'keep', withheld: 'needs_fix', not_measured: 'needs_fix'}[keyOf(d)] || null;
      const proposal = stackPage || (base === 'keep' && d.trust.event_rates.status === 'withheld') ? null : base;
      check(r.proposed_mark === proposal, `${d.label}: the sheet's proposed_mark is ${r.proposed_mark}, want ${proposal} from ${keyOf(d)}`);
      const suggestion = tile(pt, d.id).locator('.suggestion');
      if (proposal && r.reviewer_mark === null) {
        check(await suggestion.isHidden(), `${d.label}: the suggestion stays off the preview`);
        await tileActions(pt, d.id);
        check(await suggestion.isVisible() && (await suggestion.innerText()).startsWith('mtrack suggests '),
          `${d.label}: the tile's actions show mtrack's suggestion`);
      }
    }
    if (isDemo) {
      check(new Set(sheetT.items.map(r => r.growth_trust)).size >= 3, 'the demo sheet does not tell usable, caveated and withheld movies apart');
      check(new Set(sheetT.items.map(r => r.qc_verdict)).size === 1, 'the demo no longer has one qc_verdict for every movie, so the new columns are not what tells them apart');
      check(sheetT.items.some(r => r.growth_trust === 'withheld' && r.growth_rate_um_min === null) && sheetT.items.some(r => r.growth_trust === 'usable' && r.growth_rate_um_min > 0), 'the demo sheet lacks a withheld blank row and a usable row with a rate');
    }
    const csvHeadT = (await pt.evaluate(() => window.mtrackGallery.sheetCSV())).split('\r\n')[3];
    check(csvHeadT === 'item_id,label,group,plane,filename,source_sha256,frames_sha256,result_id,channel,z_plane,z_projection,qc_verdict,qc_flag_codes,n_tracks,growth_trust,growth_rate_um_min,reviewer_mark,reviewer_note,proposed_mark,record', `the review-sheet CSV columns changed: ${csvHeadT}`);
    // The CSV cells match the JSON rows, and a withheld movie's rate cell is empty.
    const csvRows = parseCsv((await pt.evaluate(() => window.mtrackGallery.sheetCSV())).split('\r\n').slice(3).join('\r\n'));
    const head = csvRows[0];
    check(csvRows.length === items.length + 1, `the CSV has ${csvRows.length - 1} rows for ${items.length} movies`);
    for (const [i, d] of items.entries()) {
      const cell = k => csvRows[i + 1][head.indexOf(k)];
      check(cell('growth_trust') === keyOf(d), `${d.label}: CSV growth_trust ${cell('growth_trust')}, want ${keyOf(d)}`);
      check(cell('growth_rate_um_min') === (printable(d) ? String(d.trust.growth_rate.median) : ''), `${d.label}: CSV growth_rate_um_min "${cell('growth_rate_um_min')}", want "${printable(d) ? d.trust.growth_rate.median : ''}"`);
      check(cell('n_tracks') === (d.tracked ? String(d.tracks.n) : ''), `${d.label}: CSV n_tracks "${cell('n_tracks')}", want "${d.tracked ? d.tracks.n : ''}"`);
    }
    // The track list: "Path speed", not "Speed", and speeds that path-speed QC
    // excluded are marked, the same tracks the result lists.
    const xItem = items.find(d => d.tracked && d.tracks.columns.speed_excluded);
    if (xItem) {
      await (await tileActions(pt, xItem.id)).getByRole('button', {name: `Open ${xItem.label} in the focus view`}).click();
      const heads = await pt.locator('#fv-tracks thead th').allTextContents();
      check(heads.some(h => h.startsWith('Path speed')) && !heads.some(h => /^Speed/.test(h)), `the track list heads its speed column "Path speed" (${heads.join(' | ')})`);
      const c = xItem.tracks.columns;
      const wantIds = c.id.filter((_, i) => c.speed_excluded[i]);
      const marked = await pt.locator('#fv-tracks tbody tr:has(td.sx)').evaluateAll(rs => rs.map(r => Number(r.dataset.track)));
      const words = await pt.locator('#fv-tracks td.sx').allTextContents();
      check(wantIds.length > 0 && JSON.stringify(marked) === JSON.stringify(wantIds), `${xItem.label}: the marked speeds are tracks ${marked.join(',')}, want ${wantIds.join(',')}`);
      check(words.every(t => / excluded$/.test(t)), `${xItem.label}: each excluded speed reads "<speed> excluded"`);
      check(/not the growth rate/.test(await pt.locator('#fv-tracks-note').textContent()) && /excluded/.test(await pt.locator('#fv-tracks-note').textContent()), `${xItem.label}: the track note does not say path speed is not the growth rate and what "excluded" means`);
      await pt.keyboard.press('Escape');
    } else check(!isDemo, 'the demo has no track whose path speed QC excluded, so the marks were not checked');
    await ctx.close();
    // A copy where one tracked result has no trust block (written before
    // qc.trust) and one movie was not tracked: each says which it is.
    const copy = JSON.parse(JSON.stringify(data));
    copy.gallery_id = data.gallery_id.slice(0, -4) + (data.gallery_id.endsWith('7357') ? '7358' : '7357');
    const old = copy.items.find(d => d.tracked);
    old.trust = null;
    const raw = copy.items.find(d => d !== old) || null;
    if (raw) Object.assign(raw, {tracked: false, trust: null, tracks: null, overlay: null, facts: [], qc: {verdict: null, flags: []}, curation: {curated: false, n_verified: 0, n_rejected: 0}});
    // A third, whose qc.trust block cannot be read (mtrack.gallery.read_trust_block
    // gives this payload): "Status unreadable", no number, and a line whose
    // markup must render as text.
    const MARKUP_LINE = 'Status unreadable: this result\'s trust status cannot be read (<b id="mtrack-markup-probe">bold</b><img src=x onerror="window.__mtrackMarkup=1">), so the page prints no growth rate.';
    const unr = copy.items.find(d => d !== old && d !== raw && d.tracked) || null;
    if (unr) {
      unr.trust = {growth_rate: {status: 'unreadable', line: MARKUP_LINE, median: null, unit: null},
                   event_rates: {status: 'unreadable', line: MARKUP_LINE}};
      for (const f of unr.facts) if (f.label === 'Growth rate, median') Object.assign(f, {value: 'status unreadable', unit: null, detail: ''});
    }
    const copyPath = resolve(out, 'trust-copy-gallery.html');
    await writeFile(copyPath, html.replace(/(<script id="mtrack-gallery-data" type="application\/json">)[\s\S]*?(<\/script>)/,
                                           (_, open, close) => open + JSON.stringify(copy).replace(/</g, '\\u003c') + close));
    const {ctx: ctx2, p: pc2} = await openTrust(copyPath, 'trust copy');
    await tileFaces(pc2, [old, ...(raw ? [raw] : []), ...(unr ? [unr] : [])], 'copy');
    // `check` returns nothing, so the block tests `unr` itself.
    check(!!unr, 'no third tracked tile to give an unreadable trust block');
    if (unr) {
      await (await tileActions(pc2, unr.id)).getByRole('button', {name: `Open ${unr.label} in the focus view`}).click();
      const fvText = await pc2.locator('#fv-trust').textContent();
      check(fvText === MARKUP_LINE, `${unr.label}: the focus view does not print the unreadable line once, as text ("${fvText.slice(0, 120)}")`);
      const injected = await pc2.evaluate(() => ({found: !!document.getElementById('mtrack-markup-probe'), ran: window.__mtrackMarkup !== undefined}));
      check(!injected.found && !injected.ran, `${unr.label}: markup in a trust line became an element`);
      const row = pc2.locator('#fv-facts dt:text-is("Growth rate, median") + dd .val');
      check(await row.count() === 1 && await row.textContent() === 'status unreadable', `${unr.label}: the focus view's growth-rate number does not read "status unreadable"`);
      check(await pc2.locator('#fv-chips .rv').count() === 0, `${unr.label}: the focus view prints a growth rate for an unreadable block`);
      await pc2.keyboard.press('Escape');
    }
    await (await tileActions(pc2, old.id)).getByRole('button', {name: `Open ${old.label} in the focus view`}).click();
    check(/written before mtrack recorded whether each number can be used/.test(await pc2.locator('#fv-trust').textContent()), `${old.label}: a result with no trust block does not say it predates the record`);
    await pc2.keyboard.press('Escape');
    if (raw) {
      check(await tile(pc2, raw.id).locator('.flags-btn').count() === 0, `${raw.label}: an untracked tile shows a QC flag count`);
      await (await tileActions(pc2, raw.id)).getByRole('button', {name: `Open ${raw.label} in the focus view`}).click();
      check((await pc2.locator('#fv-trust').textContent()) === '' && !(await pc2.locator('#fv-trust').isVisible()), `${raw.label}: an untracked movie prints a trust line`);
      await pc2.keyboard.press('Escape');
    } else check(items.length < 2, 'no second tile to make untracked');
    check((await smallText(pc2)).length === 0, `copy: text under 13 px: ${(await smallText(pc2)).join(' | ')}`);
    await ctx2.close();
  }

  // ── 390 px phone and 1920 px desktop ────────────────────────────────────
  const phone = await open({width: 390, height: 844}, {theme: 'dark', reducedMotion: 'reduce', name: 'phone'});
  check(await phone.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '390 px: no horizontal overflow');
  const phoneCols = await phone.page.evaluate(() => {
    const t = [...document.querySelectorAll('.tile')].filter(e => e.offsetParent);
    return t.filter(e => e.offsetTop === t[0].offsetTop).length;
  });
  check(phoneCols >= 1 && phoneCols <= (stackPage ? 3 : 2), `390 px fits ${phoneCols} readable tile columns`);
  const stuck = await phone.page.evaluate(() => document.getElementById('transport').offsetHeight);
  check(stuck <= 44, `390 px: the toolbar is at most 44 px tall (got ${stuck})`);
  // The QC flag menu gives each code a plain label, the first clause of one of
  // its messages, and stays inside the page with the filters open.
  await phone.page.locator('#filters summary').click();
  const flagMenu = await phone.page.evaluate(() => {
    const menu = document.getElementById('f-flag');
    return {
      right: menu.getBoundingClientRect().right,
      options: [...menu.options].map(o => ({value: o.value, text: o.textContent})),
      overflow: document.documentElement.scrollWidth > innerWidth,
    };
  });
  check(!flagMenu.overflow && flagMenu.right <= 390, `390 px: the open QC flag menu stays inside the page (right edge ${flagMenu.right})`);
  const unlabelled = flagMenu.options.filter(o => o.value !== '*').filter(o => {
    const messages = items.flatMap(d => d.qc.flags.filter(f => f.code === o.value).map(f => f.message || ''));
    const m = o.text.match(/^(.*) \((\d+)\)$/), label = m ? m[1] : '';
    if (!m || Number(m[2]) !== messages.length || o.text.includes(o.value)) return true;
    if (!messages.some(Boolean)) return label !== 'Unlabelled flag';
    return !messages.some(msg => msg.startsWith(label.replace(/…$/, '')));
  });
  check(unlabelled.length === 0, `each QC flag option reads "plain label (n)" with no code name: ${unlabelled.map(o => o.text).join(' | ')}`);
  const phoneTiny = await smallText(phone.page);
  check(phoneTiny.length === 0, `390 px: no text under 13 px: ${phoneTiny.join(' | ')}`);
  check((await phone.page.locator('#status').textContent()).includes('The gallery is paused'), 'reduced motion: nothing plays on its own');
  check(!(await state(phone.page)).playing, 'reduced motion: not playing at load');
  await phone.page.screenshot({path: resolve(out, 'w390-dark.png')});
  await phone.context.close();
  const wide = await open({width: 1920, height: 1080}, {theme: 'dark', name: 'wide'});
  await wide.page.screenshot({path: resolve(out, 'w1920-dark.png')});
  await wide.context.close();

  // ── review flow: phone first screen and labels, tile buttons, focus stage,
  //    About wording, flag messages ──────────────────────────────────────────
  {
    const narrow = await open({width: 420, height: 844}, {theme: 'light', name: 'narrow420'});
    const np = narrow.page;
    check(await np.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '420 px: no horizontal overflow');
    // The playback options start closed on a phone, so the first movie is on the
    // first screen: half of its image, at least, is above the fold.
    const first = await np.evaluate(() => {
      const box = document.querySelector('.stage').getBoundingClientRect();
      const more = document.getElementById('tp-more');
      return {top: box.top, height: box.height, fold: innerHeight, open: more ? more.open : true, playHeight: document.getElementById('tp-play').getBoundingClientRect().height};
    });
    check(!first.open && first.playHeight > 20, `420 px: playback options are closed and the Play button is ${first.playHeight} px`);
    check(first.top + first.height / 2 <= first.fold, `420 px: less than half of the first movie is on the first screen (image top ${Math.round(first.top)} px, height ${Math.round(first.height)} px, fold ${first.fold} px)`);
    // Every label is on screen and 13 px or more; none is clipped away.
    const labelBoxes = () => np.evaluate(() => ['#size-label', '#sync-label', '.tp-opts label.opt .tp-label'].map(sel => {
      const e = document.querySelector(sel), b = e.getBoundingClientRect(), cs = getComputedStyle(e);
      return {sel, text: e.textContent, w: b.width, h: b.height, right: b.right, font: parseFloat(cs.fontSize), clipped: cs.position === 'absolute' && b.width <= 1};
    }));
    await showMenu(np, 'layers');
    let labels = await labelBoxes();
    check(labels[0].w > 20 && !labels[0].clipped && labels[0].font >= 13, `420 px: the tile-size label is not shown (${JSON.stringify(labels[0])})`);
    check(await np.locator('#layers .panel-pop').isVisible(), '420 px: Layers opens in the toolbar');
    await showMenu(np, 'tp-more');
    labels = await labelBoxes();
    for (const l of labels.slice(1)) check(l.w > 20 && l.h > 10 && !l.clipped && l.font >= 13 && l.right <= 420, `420 px: the label "${l.text}" is hidden, clipped or off screen (${JSON.stringify(l)})`);
    const controls = await np.evaluate(() => ['#sync-frame', '#sync-time', '#tp-read', '#speed', '#loop'].map(sel => {
      const b = document.querySelector(sel).getBoundingClientRect();
      return {sel, w: b.width, right: b.right};
    }));
    check(controls.every(c => c.w > 20 && c.right <= 420), `420 px: an opened playback control is hidden or off screen (${JSON.stringify(controls)})`);
    check(await np.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '420 px: the opened options overflow the page');
    const bar = await np.evaluate(() => document.getElementById('transport').offsetHeight);
    check(bar <= 44, `420 px: opened options leave the toolbar at most 44 px tall (got ${bar})`);
    await np.keyboard.press('Escape');
    const groupLink = np.locator('.group-head button').last();
    if (await groupLink.count()) {
      await showMenu(np, 'about');
      const name = await groupLink.textContent();
      const id = (await state(np)).order.find(id => (items.find(d => d.id === id).group ?? 'No group') === name);
      await groupLink.click();
      check(await tile(np, id).locator('.open-name').evaluate(e => e === document.activeElement), 'the group link focuses its first tile');
    } else await tile(np, items.at(-1).id).focus();
    const jumps = await np.evaluate(() => {
      const card = document.activeElement.getBoundingClientRect();
      const grid = document.getElementById('grid').getBoundingClientRect();
      return {cardTop: card.top, gridTop: grid.top, cardBottom: card.bottom, gridBottom: grid.bottom, scrollY};
    });
    check(jumps.scrollY === 0 && jumps.cardTop >= jumps.gridTop - 1 && jumps.cardBottom <= jumps.gridBottom + 1,
      `420 px: the focused tile scrolls into the grid (${JSON.stringify(jumps)})`);
    await narrow.context.close();
    const desk = await open({width: 1280, height: 900}, {theme: 'light', name: 'review-flow-desktop'});
    const dp = desk.page;
    check(await dp.locator('#tp-read').isVisible() && await dp.locator('#goto-in').isHidden(), '1280 px: the frame counter is visible and the editor starts closed');
    await dp.locator('#tp-read').click();
    check(await dp.locator('#goto-in').isVisible(), '1280 px: clicking the counter opens the editor');
    await dp.keyboard.press('Escape');
    // Note and Scrub separately are bordered controls like Focus view.
    const buttons = await dp.evaluate(() => {
      const row = document.querySelector('.tile .t-actions');
      const read = b => { const cs = getComputedStyle(b); return {text: b.textContent, width: parseFloat(cs.borderTopWidth), color: cs.borderTopColor}; };
      return [...row.querySelectorAll('button')].map(read);
    });
    const byText = Object.fromEntries(buttons.map(b => [b.text, b]));
    for (const name of ['Note', 'Scrub separately', 'Focus view']) check(byText[name] && byText[name].width >= 1 && !/, 0\)$/.test(byText[name].color) && byText[name].color !== 'transparent', `1280 px: "${name}" has no visible border (${JSON.stringify(byText[name])})`);
    check(byText.Note.color === byText['Focus view'].color && byText['Scrub separately'].color === byText['Focus view'].color, '1280 px: Note and Scrub separately are drawn like Focus view');
    // About: the preview block in its short form, built from the page's own limits.
    const p = data.preview, wantPreviews = `Previews show up to ${p.max_tile_px} px and ${p.max_frames} frames. Longer movies skip frames. Contrast is scaled per tile, so brightness is not comparable.`;
    check(data.notes.previews === wantPreviews, `the About preview block reads "${data.notes.previews}"`);
    check((await dp.locator('.about-body').textContent()).includes(wantPreviews), 'the About text does not show the preview block');
    // Focus view: the movie fills the available matte, and each warning shows its
    // first sentence with the rest behind "more".
    const sentences = text => (text.match(/[.!?](?=\s+[A-Z0-9“"(])/g) || []).length + 1;
    const norm = text => text.replace(/\s+/g, ' ').trim();
    let longFlags = 0, folded = 0;
    for (const idx of [0, items.length - 1]) {
      const d = items[idx];
      await (await tileActions(dp, d.id)).getByRole('button', {name: `Open ${d.label} in the focus view`}).click();
      const fit = await dp.evaluate(() => {
        const c = document.getElementById('fv-canvas'), s = document.getElementById('fv-stage');
        return {cw: c.clientWidth, ch: c.clientHeight, sw: s.clientWidth, sh: s.clientHeight};
      });
      const ar = d.preview.tile_w / d.preview.tile_h;
      check(Math.abs(fit.cw / fit.ch - ar) < 0.012 && Math.min(fit.sw - fit.cw, fit.sh - fit.ch) <= 1,
        `${d.label}: the focus canvas fills its ${fit.sw}×${fit.sh} px stage up to its ${ar.toFixed(3)}:1 aspect ratio`);
      await showMenu(dp, 'focus-details');
      for (const [fi, f] of d.qc.flags.entries()) {
        const row = dp.locator('.flag-table tr').nth(fi);
        const msg = row.locator('.msg');
        const shown = norm(await msg.evaluate(e => [...e.childNodes].filter(n => !(n.nodeType === 1 && (n.classList.contains('msg-more') || n.tagName === 'BUTTON'))).map(n => n.textContent).join('')));
        const full = norm(flagDisplay(f));
        const multi = sentences(full) > 1;
        check(full.startsWith(shown) && shown.length > 0, `${d.label} / ${f.code}: the shown message "${shown.slice(0, 60)}" is not the start of the flag message`);
        check(await row.locator('.code').count() === 0, `${d.label} / ${f.code}: the page shows the flag code; it belongs in the exported sheet`);
        if (multi) {
          longFlags++;
          check(shown.length < full.length && /[.!?]$/.test(shown) && sentences(shown) === 1, `${d.label} / ${f.code}: the flag shows more than its first sentence (${shown.split(' ').length} of ${full.split(' ').length} words)`);
          const more = row.locator('button.more');
          check(await more.count() === 1 && (await more.textContent()) === 'more' && (await more.getAttribute('aria-expanded')) === 'false', `${d.label} / ${f.code}: no "more" control, or it starts open`);
          if (await more.count() !== 1) continue;
          await more.click();
          const opened = norm(await msg.evaluate(e => [...e.childNodes].filter(n => !(n.nodeType === 1 && n.tagName === 'BUTTON')).map(n => n.textContent).join('')));
          check(opened === full && (await more.getAttribute('aria-expanded')) === 'true' && (await more.textContent()) === 'less', `${d.label} / ${f.code}: "more" does not show the whole message`);
          await more.click();
          check(await msg.locator('.msg-more').isHidden(), `${d.label} / ${f.code}: "less" does not fold the message again`);
          folded++;
        } else check(await row.locator('button.more').count() === 0, `${d.label} / ${f.code}: a one-sentence message has a "more" control`);
      }
      await dp.keyboard.press('Escape');
      await dp.keyboard.press('Escape');
    }
    check(data.title !== DEMO_TITLE || (longFlags >= 2 && folded === longFlags), `the demo's focus views hold ${longFlags} multi-sentence flag messages, ${folded} folded`);
    await desk.context.close();
  }

  if (volumeData) await check3d(JSON.parse(volumeData[1]), items);

  // Unlabelled controls are unusable by keyboard and screen reader alike.
  const unnamed = await (await open({width: 1280, height: 900}, {name: 'a11y'})).page.evaluate(() => {
    const bad = [];
    for (const e of document.querySelectorAll('button, input, select, textarea')) {
      if (e.closest('[hidden]')) continue;
      const name = (e.getAttribute('aria-label') || e.textContent || '').trim() || (e.labels && e.labels.length ? 'label' : '') || e.getAttribute('aria-labelledby');
      if (!name) bad.push(e.outerHTML.slice(0, 80));
    }
    return bad;
  });
  check(unnamed.length === 0, `every control has a name: ${unnamed.join(' | ')}`);

  check(errors.length === 0, `browser errors or warnings: ${errors.join('; ')}`);
  check(remote.length === 0, `unexpected network requests: ${remote.join('; ')}`);
  const floor = minArg ?? (data.title === DEMO_TITLE && items.length === 9 ? DEMO_MIN_CHECKS : 0);
  assert.ok(checks >= floor, `only ${checks} checks ran; this page needs at least ${floor}, so a block was skipped or a loop ran empty`);
  console.log(`${checks} review-gallery browser checks passed; ${items.length} tiles; first tile decoded ${readyMs} ms after navigation; zero browser errors; zero network requests.`);
  console.log(`Screenshots and exported sheets: ${out}`);
} finally {
  await browser.close();
}

// ── the 3D view of a plane gallery ─────────────────────────────────────────
async function check3d(V, items) {
  const s3 = page => page.evaluate(() => window.mtrack3d.state());
  // The labels on the solid stay inside the picture, off each other and off the plane's outline.
  const labelsClear = async (page, name) => {
    const m = await page.evaluate(() => {
      const b = document.getElementById('vol-stage').getBoundingClientRect();
      return {plates: window.mtrack3d.plates?.() ?? null, outline: window.mtrack3d.outline(), w: b.width, h: b.height};
    });
    if (!m.plates) return check(false, `${name}: the 3D view reports the labels it draws`);
    const crosses = ([p, q], [l, t, w, h]) => {
      const dx = q[0] - p[0], dy = q[1] - p[1];
      let a = 0, b = 1;
      for (const [num, den] of [[p[0] - l, -dx], [l + w - p[0], dx], [p[1] - t, -dy], [t + h - p[1], dy]]) {
        if (den === 0) { if (num < 0) return false; continue; }
        if (den < 0) a = Math.max(a, num / den); else b = Math.min(b, num / den);
      }
      return a <= b;
    };
    const sides = m.outline.map((p, i) => [p, m.outline[(i + 1) % 4]]);
    const inner = ([l, t, w, h]) => [l + 1, t + 1, w - 2, h - 2];
    const apart = (a, b) => a[0] + a[2] <= b[0] || b[0] + b[2] <= a[0] || a[1] + a[3] <= b[1] || b[1] + b[3] <= a[1];
    const texts = m.plates.map(p => p.text).join(', ');
    check(m.plates.some(p => /^Plane \d+$/.test(p.text)), `${name}: the outlined plane is named on the solid (${texts})`);
    check(m.plates.every(p => p.box[0] >= 0 && p.box[1] >= 0 && p.box[0] + p.box[2] <= m.w && p.box[1] + p.box[3] <= m.h),
      `${name}: every label on the solid is inside the picture`);
    check(m.plates.every((a, i) => m.plates.every((b, j) => i === j || apart(a.box, b.box))), `${name}: no label on the solid covers another (${texts})`);
    const across = m.plates.filter(p => sides.some(side => crosses(side, inner(p.box)))).map(p => p.text);
    check(!across.length, `${name}: no label lies across the plane's outline (${across.join(', ')})`);
  };
  const settle = page => page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
  const to3d = async page => {
    await page.locator('#vol-switch button').nth(1).click();
    await page.waitForFunction(() => window.mtrack3d.state().shown >= 0, null, {timeout: 30_000});
    await settle(page);
  };
  const v = await open({width: 850, height: 900}, {theme: 'light', name: '3D 850×900'});
  const p = v.page;
  const buttons = p.locator('#vol-switch button');
  check(await buttons.count() === 2 && await buttons.nth(0).textContent() === 'Planes' && await buttons.nth(1).textContent() === '3D',
    'the top of the page switches between Planes and 3D');
  check(await buttons.nth(0).getAttribute('aria-pressed') === 'true' && await p.locator('#vol-view').isHidden() && await p.locator('#grid').isVisible(),
    'Planes is the view the page opens on');
  const tileTools = ['#sort-menu', '#filters', '#layers'];
  const shown = async () => (await Promise.all(tileTools.map(t => p.locator(t).isVisible()))).filter(Boolean).length;
  const toolsInPlanes = await shown();
  await to3d(p);
  check(await buttons.nth(1).getAttribute('aria-pressed') === 'true' && await p.locator('#vol-view').isVisible() && await p.locator('#grid').isHidden(),
    '3D takes the place of the plane tiles');
  check(toolsInPlanes === 3 && await shown() === 0, `Sort, Filters and Layers, which act on the tiles, leave the bar in 3D (${toolsInPlanes} in Planes)`);
  check(await p.locator('#vol-plane').textContent() === `Plane ${V.best_plane} · Best`, 'the outlined plane starts as the best one, named');
  const notes = await p.locator('.vol-note').allTextContents();
  check(notes.some(n => n.includes('not to scale')) === (V.z_step_um === null || V.pixel_size_um === null),
    `the view says depth is not to scale exactly when the file gives no z step (${notes.join(' / ')})`);
  check(V.frames.length > 1 || notes.some(n => n === `3D shows frame ${V.frames[0]} only.`), 'one time point is named when only one fits');
  // It turns by itself, and a press stops it where it is.
  const y0 = (await s3(p)).yaw;
  await p.waitForTimeout(700);
  const y1 = (await s3(p)).yaw;
  check(y1 > y0 && (await s3(p)).auto, 'the solid turns by itself on opening');
  const box = await p.locator('#vol-stage').boundingBox();
  const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
  await p.mouse.move(cx, cy);
  const before = await s3(p);
  await p.mouse.down();
  const pressed = await s3(p);
  await p.mouse.up();
  check(!pressed.auto && Math.abs(pressed.yaw - before.yaw) < 0.1, `a press stops the turn without a jump (${before.yaw} to ${pressed.yaw})`);
  await p.waitForTimeout(300);
  check((await s3(p)).yaw === pressed.yaw, 'after the press the solid stays where it stopped');
  // Pixels are read while the view is still: reading a canvas mid-turn stalls the GPU.
  await labelsClear(p, '3D 850×900 where the turn stopped');
  const p0 = await p.evaluate(() => window.mtrack3d.probe());
  check(p0 && p0.lit > 0.02 * p0.w * p0.h, `the 3D canvas is not blank (${p0 && p0.lit} of ${p0 && p0.w * p0.h} samples lit)`);
  await p.mouse.move(cx, cy); await p.mouse.down(); await p.mouse.move(cx + 160, cy + 40, {steps: 8}); await p.mouse.up();
  await settle(p);
  const p1 = await p.evaluate(() => window.mtrack3d.probe()), dragged = await s3(p);
  check(p1.sum !== p0.sum && dragged.yaw !== pressed.yaw, 'a drag turns the solid and changes its pixels');
  await p.mouse.move(cx, cy); await p.mouse.down(); await p.mouse.move(cx, cy + 3000, {steps: 6}); await p.mouse.up();
  const top = (await s3(p)).elev;
  await settle(p);
  await labelsClear(p, '3D 850×900 seen from above');
  await p.mouse.move(cx, cy); await p.mouse.down(); await p.mouse.move(cx, cy - 6000, {steps: 6}); await p.mouse.up();
  const bottom = (await s3(p)).elev;
  await settle(p);
  await labelsClear(p, '3D 850×900 seen from below');
  check(top < Math.PI / 2 && bottom > -Math.PI / 2 && top > 1 && bottom < -1, `up and down turn within limits (${bottom.toFixed(2)} to ${top.toFixed(2)})`);
  // The outline follows the plane picked here.
  const o0 = await p.evaluate(() => window.mtrack3d.outline());
  const step = V.best_plane < V.n_z - 1 ? 1 : -1;
  await p.locator(step > 0 ? '#vol-next' : '#vol-prev').click();
  await settle(p);
  const o1 = await p.evaluate(() => window.mtrack3d.outline());
  check((await s3(p)).plane === V.best_plane + step && JSON.stringify(o1) !== JSON.stringify(o0)
    && await p.locator('#vol-plane').textContent() === `Plane ${V.best_plane + step}`, 'the plane control moves the outline to the next plane');
  // ... and the plane picked in Planes.
  const other = items.find(d => d.plane?.axis === 'z' && d.plane.index !== V.best_plane);
  if (other) {
    await buttons.nth(0).click();
    check(await p.locator('#grid').isVisible() && await p.locator('#vol-view').isHidden(), 'Planes comes back with its tiles');
    check(await shown() === 3, 'Sort, Filters and Layers come back with the tiles');
    await tile(p, other.id).locator('button.open-name').click();
    check((await state(p)).focus === other.id, 'a plane is picked in Planes');
    await to3d(p);
    check((await s3(p)).plane === other.plane.index && await p.locator('#vol-plane').textContent() === `Plane ${other.plane.index}`,
      `the outline moves to the plane picked in Planes (plane ${other.plane.index})`);
    const o2 = await p.evaluate(() => window.mtrack3d.outline());
    check(JSON.stringify(o2) !== JSON.stringify(o1), 'the outline is drawn at the picked plane');
  }
  // The strip plays the 3D view through its time points.
  if (V.frames.length > 1) {
    // A picked plane's focus view starts playing by itself.
    if (!(await state(p)).playing) await p.locator('#tp-play').click();
    await p.waitForFunction(() => window.mtrack3d.state().frame > 0, null, {timeout: 20_000});
    await p.locator('#tp-play').click();
    check(!(await state(p)).playing, 'the strip pauses the 3D view');
    await settle(p);
    const st = await s3(p), g = await state(p);
    const f = g.focus ? Math.floor(g.pos) : await frameOf(p, items.find(d => d.plane?.axis === 'z' && d.plane.index === V.best_plane).id);
    const want = V.frames.filter(x => x <= f).at(-1);
    check(st.frame === want, `the 3D view shows the strip's time point (frame ${f}: ${st.frame}, expected ${want})`);
  }
  if (await p.locator('#vol-comets').count()) {
    const c = p.locator('#vol-comets');
    check(await c.getAttribute('aria-pressed') === 'false', 'comets start hidden');
    await c.click();
    check(await c.getAttribute('aria-pressed') === 'true' && (await s3(p)).comets, 'Comets shows the tracked comets');
  }
  await p.screenshot({path: `${out}/3d-850x900.png`});
  await v.context.close();

  // No overflow or overlap at the panel sizes, with the view drawn.
  for (const [width, height] of [[523, 860], [660, 725], [796, 860], [850, 900], [604, 429]]) {
    const name = `3D ${width}×${height}`;
    const panel = await open({width, height}, {theme: 'light', reducedMotion: 'reduce', name});
    await to3d(panel.page);
    const m = await panel.page.evaluate(() => {
      const r = sel => { const e = document.querySelector(sel); if (!e) return null; const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height}; };
      const parts = ['#vol-switch', '#vol-prev', '#vol-plane', '#vol-next', '#vol-comets', '#vol-stage', '#title'].map(r).filter(Boolean);
      const notes = [...document.querySelectorAll('.vol-note')].map(e => { const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom}; });
      const plane = document.getElementById('vol-plane');
      return {sw: document.documentElement.scrollWidth, sh: document.documentElement.scrollHeight, parts, notes,
        stage: r('#vol-stage'), strip: r('#transport'), sw3: r('#vol-switch'), title: r('#title'),
        planeFits: plane.scrollWidth <= plane.clientWidth + 1};
    });
    const inside = b => b.l >= 0 && b.t >= 0 && b.r <= width + 0.5 && b.b <= height + 0.5;
    const overlap = (a, b) => a.l < b.r - 0.5 && b.l < a.r - 0.5 && a.t < b.b - 0.5 && b.t < a.b - 0.5;
    check(m.sw === width && m.sh === height, `${name} has no page overflow (${m.sw}×${m.sh})`);
    check([...m.parts, ...m.notes].every(inside), `${name} keeps the switch, plane control, notes and picture inside the panel`);
    check(m.parts.every((a, i) => m.parts.every((b, j) => i === j || !overlap(a, b))), `${name} has no overlapping controls`);
    check(m.stage.b <= m.strip.t + 0.5 && m.stage.h >= 120, `${name} gives the picture ${Math.round(m.stage.h)} px above the strip`);
    check(m.title.r <= width - 100 && m.sw3.r <= m.title.l, `${name} keeps the switch left of the title and the host's corner clear`);
    check(m.planeFits, `${name} shows the full plane name`);
    const drawn = await panel.page.evaluate(() => window.mtrack3d.probe());
    check(drawn.lit > 0, `${name} draws the solid`);
    await labelsClear(panel.page, name);
    const still = (await s3(panel.page)).yaw;
    await panel.page.waitForTimeout(400);
    check(!(await s3(panel.page)).auto && (await s3(panel.page)).yaw === still, `${name} with reduced motion does not turn by itself`);
    await panel.page.screenshot({path: `${out}/3d-${width}x${height}.png`});
    await panel.context.close();
  }

  // Without WebGL the 3D view says so in one line, and Planes still works.
  const context = await browser.newContext({viewport: {width: 796, height: 860}, deviceScaleFactor: 1, colorScheme: 'light', locale: 'en-US'});
  await context.addInitScript(() => {
    const real = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...rest) { return kind === 'webgl2' ? null : real.call(this, kind, ...rest); };
  });
  const bare = await context.newPage();
  watch(bare, 'no WebGL');
  await bare.goto(pathToFileURL(target).href);
  await bare.waitForFunction(() => window.mtrackGallery && window.mtrackGallery.decoded().length > 0);
  await bare.locator('#vol-switch button').nth(1).click();
  check(await bare.locator('.vol-msg').textContent() === 'This browser cannot draw the 3D view.', 'without WebGL the 3D view says so in one plain line');
  await bare.locator('#vol-switch button').nth(0).click();
  check(await bare.locator('#grid').isVisible() && await bare.locator('.tile').first().isVisible(), 'without WebGL Planes still works');
  await context.close();
}

#!/usr/bin/env node
// An area drawn on the movie shows its counts in full, in the window of the
// Claude Science side panel (832 x 788), at 1440 x 900, and at the panel's own
// sizes, 660 x 725 and 604 x 429 (the short panel).
//
//   node viewer/area-key-check.mjs [--allow-skip] [--shots DIR] PAGE.html
//
// PAGE is a tracking page whose result holds comet or labelled-tip events.
// `mtrack synth --preset easy --html PAGE.html` writes a comet page. Area is
// in the tool strip. Drag a rectangle to show counts in the area's note card
// beside it ("1 comet on frame 5 · 67.7 µm² · ...") and, with the
// Disappearances layer on, the key row that sits in the Layers popover beside
// that layer's switch ("Comet disappearances · 17 · 3.9/min · area 1 ...").
// With the page at the top, the check picks the Area tool, drags a small area
// and then a large one over the movie, and reads both:
//   - every word of the key row lies inside the window and inside the Layers
//     popover, and the popover lies inside the window;
//   - nothing in the popover scrolls inside its box or clips a word;
//   - the row's text is 13 px or larger and prints the area's count, and the
//     small area explains its comet disappearance rate status or lists the
//     labelled-tip catastrophe and rescue counts;
//   - the card lies inside the window and the image pane, its words are not
//     clipped, and its facts line prints the count and is 13 px or larger;
//   - one-frame and all-frames cards agree with `mtrack regions` on the
//     growth median and segment count for the same result and rectangle.
//     Use MTRACK_PYTHON (or python3) for the CLI.
//   - as the page opens, the Area tool is on screen and clear of the frame
//     slider, and the page does not scroll (at any size, through the drag);
//   - the card's Delete button and, from the image, the Delete key remove the
//     picked area: the row prints no area, the card goes, and the colour key
//     on the image and the Area tool stay on screen.

import {spawnSync} from 'node:child_process';
import {mkdirSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {loadPlaywright, noBrowser} from './lib/browser.mjs';
import {openLayers, closePopover, openTab, pageScrolls} from './lib/panel-drive-a.mjs';
import {parseMarksText} from './src/marks.js';

const args = process.argv.slice(2);
const shotsAt = args.indexOf('--shots');
const shots = shotsAt === -1 ? null : args[shotsAt + 1];
const pagePath = args.find((a, i) => !a.startsWith('--') && (shotsAt === -1 || i !== shotsAt + 1));
if (!pagePath || shotsAt !== -1 && !shots) {
  throw new Error('usage: node viewer/area-key-check.mjs [--allow-skip] [--shots DIR] PAGE.html');
}
const bundleText = /<script[^>]*id="mtrack-bundle"[^>]*>([\s\S]*?)<\/script>/.exec(readFileSync(pagePath, 'utf8'))?.[1];
const eventMarker = bundleText && JSON.parse(bundleText).result?.params?.viewer?.events?.marker;
if (eventMarker !== 'comet' && eventMarker !== 'labelled_tip') {
  throw new Error('The area fixture needs comet or labelled-tip events.');
}
const {module: pw, reason} = await loadPlaywright(import.meta.url);
if (!pw) noBrowser({label: 'Area key check', reason, allowSkip: args.includes('--allow-skip'),
                    gap: 'The area counts were not checked at 832 x 788.'});

let failed = 0;
let checks = 0;
const check = (ok, what, detail) => {
  checks++;
  if (!ok) failed++;
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${what}${!ok && detail !== undefined ? ' ' + JSON.stringify(detail).slice(0, 400) : ''}`);
  return ok;
};

/** The movie's box on screen, by the view's fit (view.js: 6 px of margin). */
const movieBox = (page) => page.evaluate(() => {
  const st = document.querySelector('#mtrack-app .stage');
  const m = JSON.parse(document.getElementById('mtrack-bundle').textContent).movie;
  const W = st.clientWidth;
  const H = st.clientHeight;
  const s = Math.min((W - 12) / m.tile_w_px, (H - 12) / m.tile_h_px);
  const r = st.getBoundingClientRect();
  return {x: r.left + (W - m.tile_w_px * s) / 2, y: r.top + (H - m.tile_h_px * s) / 2, w: m.tile_w_px * s, h: m.tile_h_px * s};
});

/** Where `rowSel`'s words are drawn, against `boxSel` (the popover or the
 *  card that holds them) and the window: words outside either, words clipped
 *  by an ancestor that clips, boxes that scroll, and the smallest text. */
const readWords = (page, rowSel, boxSel) => page.evaluate(([rowSel, boxSel]) => {
  const box = document.querySelector(boxSel);
  const row = document.querySelector(rowSel);
  const out = {text: (row?.textContent || '').replace(/\s+/g, ' ').trim(), outside: [], scrolls: [], clipped: [],
               minPx: 99, scrollY: Math.round(scrollY), box: null, boxInWindow: false};
  if (!row || !box) return out;
  const bb = box.getBoundingClientRect();
  out.box = [Math.round(bb.left), Math.round(bb.top), Math.round(bb.right), Math.round(bb.bottom)];
  out.boxInWindow = bb.left >= -0.5 && bb.top >= -0.5 && bb.right <= innerWidth + 0.5 && bb.bottom <= innerHeight + 0.5;
  for (const e of [box, ...box.querySelectorAll('*')]) {
    const cs = getComputedStyle(e);
    if ((e.scrollWidth > e.clientWidth + 1 && cs.overflowX !== 'visible') || (e.scrollHeight > e.clientHeight + 1 && cs.overflowY !== 'visible')) {
      out.scrolls.push(`${e.className}: ${e.scrollWidth}x${e.scrollHeight} in ${e.clientWidth}x${e.clientHeight}`);
    }
  }
  const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) {
    const t = n.textContent.trim();
    if (!t) continue;
    out.minPx = Math.min(out.minPx, parseFloat(getComputedStyle(n.parentElement).fontSize));
    const range = document.createRange();
    range.selectNodeContents(n);
    for (const b of range.getClientRects()) {
      if (b.left < -0.5 || b.right > innerWidth + 0.5 || b.top < -0.5 || b.bottom > innerHeight + 0.5
          || b.left < bb.left - 0.5 || b.right > bb.right + 0.5 || b.top < bb.top - 0.5 || b.bottom > bb.bottom + 0.5) {
        out.outside.push(`"${t.slice(0, 40)}" at ${Math.round(b.left)},${Math.round(b.top)} to ${Math.round(b.right)},${Math.round(b.bottom)}`);
      }
      for (let a = n.parentElement; a && a !== document.body; a = a.parentElement) {
        const cs = getComputedStyle(a);
        if (cs.overflowX === 'visible' && cs.overflowY === 'visible') continue;
        const q = a.getBoundingClientRect();
        if (b.left < q.left - 0.5 || b.right > q.right + 0.5 || b.top < q.top - 0.5 || b.bottom > q.bottom + 0.5) {
          out.clipped.push(`"${t.slice(0, 40)}" by ${a.className}`);
          break;
        }
      }
    }
  }
  return out;
}, [rowSel, boxSel]);

/** The Area tool's button, its box, and where the frame slider and the image
 *  pane are, as the page draws them now. */
const areaTool = (page) => page.evaluate(() => {
  const btns = [...document.querySelectorAll('.toolstrip button[aria-label="Area"]')];
  const b = btns[0] ? btns[0].getBoundingClientRect() : null;
  const bar = document.querySelector('.slider-row');
  const bt = bar ? bar.getBoundingClientRect() : null;
  return {n: btns.length, box: b && [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)],
    visible: !!b && b.width > 0 && b.height > 0 && b.left >= -0.5 && b.top >= -0.5 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5,
    overSlider: !!(b && bt && b.left < bt.right && b.right > bt.left && b.top < bt.bottom && b.bottom > bt.top),
    slider: bt && [Math.round(bt.left), Math.round(bt.top), Math.round(bt.right), Math.round(bt.bottom)]};
});

/** The colour key on the image: inside the window and inside the image pane. */
const colourKey = (page) => page.evaluate(() => {
  const k = document.querySelector('.legend-strip');
  const st = document.querySelector('#mtrack-app .stage').getBoundingClientRect();
  if (!k) return {present: false};
  const b = k.getBoundingClientRect();
  const hidden = getComputedStyle(k).display === 'none' || b.width === 0;
  return {present: true, hidden, box: [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)],
    inWindow: b.left >= -0.5 && b.top >= -0.5 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5,
    inImage: b.left >= st.left - 0.5 && b.top >= st.top - 0.5 && b.right <= st.right + 0.5 && b.bottom <= st.bottom + 0.5};
});

async function drag(page, f0, f1) {
  const m = await movieBox(page);
  await page.mouse.move(m.x + m.w * f0, m.y + m.h * f0);
  await page.mouse.down();
  await page.mouse.move(m.x + m.w * (f0 + f1) / 2, m.y + m.h * (f0 + f1) / 2, {steps: 4});
  await page.mouse.move(m.x + m.w * f1, m.y + m.h * f1, {steps: 4});
  const hint = page.locator('.curate-say .say-hint');
  const measured = await hint.isVisible() ? await hint.innerText() : '';
  await page.mouse.up();
  await page.waitForTimeout(500);
  return measured;
}

/** Turn the Disappearances layer on (its key row carries the area counts) and
 *  leave the Layers popover closed. */
async function eventsLayerOn(page) {
  await openLayers(page);
  const tog = page.locator('.layers-pop .events-tog');
  if ((await tog.getAttribute('aria-pressed')) !== 'true') await tog.click();
  const pressed = (await tog.getAttribute('aria-pressed')) === 'true';
  await closePopover(page);
  return pressed;
}

/** Close the Layers popover with its own button, which leaves the picked mark
 *  and the tool as they were (Esc would end the tool). */
async function closeLayers(page) {
  const btn = page.locator('.toolstrip button[aria-label="Layers"]');
  if ((await btn.getAttribute('aria-expanded')) === 'true') await btn.click();
  await page.waitForTimeout(100);
}

async function areaMark(page) {
  const text = await page.locator('[data-mt-mark]').last().textContent();
  return parseMarksText(text).marks[0];
}

async function measureRegion(page, mark) {
  const dir = mkdtempSync(join(tmpdir(), 'mtrack-area-key-'));
  const bundle = join(dir, 'viewer.json');
  const output = join(dir, 'box.json');
  writeFileSync(bundle, await page.locator('#mtrack-bundle').textContent());
  const [[y0, x0], , [y1, x1]] = mark.points_yx;
  // mt_marks sends rectangle pixel edges to mt_regions, so the polygon
  // includes the centres of the first and last rows and columns.
  const outline = [[y0 - 0.5, x0 - 0.5], [y0 - 0.5, x1 + 0.5],
    [y1 + 0.5, x1 + 0.5], [y1 + 0.5, x0 - 0.5]];
  const polygon = 'Box=' + outline.map((p) => p.join(',')).join(';');
  const cli = spawnSync(process.env.MTRACK_PYTHON || 'python3', ['-m', 'mtrack', 'regions',
    '--result', bundle, '--region', polygon, '--output', output], {
    encoding: 'utf8',
    env: {...process.env, PYTHONPATH: resolve('python/src'), PYTHONDONTWRITEBYTECODE: '1'},
  });
  if (cli.status !== 0) throw new Error(cli.error?.message || cli.stderr || cli.stdout);
  return JSON.parse(readFileSync(output, 'utf8')).regions[0];
}

function compareGrowth(card, region, scope) {
  const {median, n} = region.growth_rate_um_min;
  const observed = card.match(/Inside this area, all frames: ([\d.]+) µm\/min median growth \((\d+) segments?\)/);
  const rounded = Number.isInteger(median) ? String(median) : median.toFixed(median >= 1 ? 1 : 2);
  check(observed?.[1] === rounded && Number(observed?.[2]) === n,
    `${scope}: card and mtrack regions agree on median growth and segment count`, {card, median, n});
  console.log(`       ${scope} card: ${card}\n       mtrack regions: ${rounded} µm/min (${n} segments), raw median ${median}`);
}

async function checkPanel(browser, w, h) {
  const at = `${w} x ${h}`;
  const ctx = await browser.newContext({viewport: {width: w, height: h}});
  const page = await ctx.newPage();
  if (h < 560) await page.addInitScript(() => {
    // Record the filled path of an area's picked outline, in CSS pixels.
    const ctx = CanvasRenderingContext2D.prototype;
    const beginPath = ctx.beginPath;
    ctx.beginPath = function (...args) {
      if (this.canvas.classList.contains('marks')) this.pickedAreaPath = [];
      return beginPath.apply(this, args);
    };
    for (const name of ['moveTo', 'lineTo']) {
      const draw = ctx[name];
      ctx[name] = function (x, y) {
        this.pickedAreaPath?.push([x, y]);
        return draw.call(this, x, y);
      };
    }
    const fill = ctx.fill;
    ctx.fill = function (...args) {
      if (this.pickedAreaPath?.length === 4) window.pickedAreaPath = this.pickedAreaPath;
      return fill.apply(this, args);
    };
  });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.goto(pathToFileURL(resolve(pagePath)).href);
  await page.waitForLoadState('load');
  await page.waitForTimeout(1200);
  await page.evaluate(() => scrollTo(0, 0));
  const tool = await areaTool(page);
  if (!check(tool.n === 1, `${at}: the tool strip has one Area tool`, tool)) { await ctx.close(); return; }
  check(tool.visible, `${at}: as the page opens, the Area tool is on screen`, tool);
  check(!tool.overSlider, `${at}: as the page opens, the Area tool is clear of the frame slider`, tool);
  const scrolls0 = await pageScrolls(page);
  check(!scrolls0.x && !scrolls0.y, `${at}: as the page opens, the page does not scroll`, scrolls0);
  if (!check(await eventsLayerOn(page), `${at}: the Disappearances layer switches on in Layers`)) { await ctx.close(); return; }
  const key0 = await colourKey(page);
  check(key0.present && !key0.hidden && key0.inWindow && key0.inImage, `${at}: the colour key is on the image, inside the window`, key0);

  let ratedMark;
  for (const [name, f0, f1] of [['small', 0.46, 0.54], ['large', 0.15, 0.85]]) {
    if (name === 'small') await page.locator('.toolstrip button[aria-label="Area"]').click();
    const hint = await drag(page, f0, f1);
    check(/^\d+\.\d\u00a0µm × \d+\.\d\u00a0µm$/.test(hint), `${at}, ${name} area: the live hint gives width and height in µm`, hint);
    // The card, beside the area, with the counts on a line of their own.
    const c = await readWords(page, '.mt-card-facts', '.mt-card');
    check(/(?:\d+|no) comets? on frame \d+|\d+ tracks?\b|no tracks on frame \d+/.test(c.text), `${at}, ${name} area: the card prints the area's count`, c.text);
    check(c.box !== null && c.boxInWindow, `${at}, ${name} area: the card lies inside the window`, c.box);
    check(c.outside.length === 0, `${at}, ${name} area: every word of the card's counts is inside the card and the window`, c.outside);
    check(c.clipped.length === 0, `${at}, ${name} area: no word of the card's counts is clipped`, c.clipped);
    check(c.minPx >= 13, `${at}, ${name} area: the card's counts are 13 px or larger`, c.minPx);
    if (h < 560) {
      const state = await page.evaluate(() => {
        const stage = document.querySelector('.stage').getBoundingClientRect();
        const card = document.querySelector('.mt-card').getBoundingClientRect();
        const x = window.pickedAreaPath?.map(([x]) => stage.left + x) ?? [];
        const y = window.pickedAreaPath?.map(([, y]) => stage.top + y) ?? [];
        const mark = [Math.min(...x), Math.min(...y), Math.max(...x), Math.max(...y)];
        return {
          mark, card: [card.left, card.top, card.right, card.bottom],
          clear: x.length === 4 && (card.right + 4 <= mark[0] || card.bottom + 4 <= mark[1] ||
            card.left - 4 >= mark[2] || card.top - 4 >= mark[3]),
          host: card.right <= innerWidth - 360 || card.bottom <= innerHeight - 110,
        };
      });
      check(state.clear && state.host, `${at}, ${name} area: the card clears the outline and the host notice`, state);
    }
    // The key row, in the Layers popover.
    await openLayers(page);
    const r = await readWords(page, '.layers-pop .events-row', '.layers-pop');
    check(/ · area \d/.test(r.text), `${at}, ${name} area: the row prints the area's count`, r.text);
    if (name === 'small') {
      if (eventMarker === 'comet') {
        check(/too few for a rate|no rate|withheld/.test(r.text), `${at}, small area: the row says why there is no rate`, r.text);
      } else {
        check(/^Catastrophes · [\d,]+ · area [\d,]+\s*Rescues · [\d,]+ · area [\d,]+$/.test(r.text),
          `${at}, small area: the row gives the catastrophe and rescue counts`, r.text);
      }
    }
    check(r.boxInWindow, `${at}, ${name} area: the Layers popover lies inside the window`, r.box);
    check(r.outside.length === 0, `${at}, ${name} area: every word of the row is on screen, inside the popover`, r.outside);
    check(r.scrolls.length === 0, `${at}, ${name} area: nothing in the popover scrolls inside its box`, r.scrolls);
    check(r.clipped.length === 0, `${at}, ${name} area: no word of the row is clipped`, r.clipped);
    check(r.minPx >= 13, `${at}, ${name} area: the row's text is 13 px or larger`, r.minPx);
    check(r.scrollY === 0, `${at}, ${name} area: the page did not scroll`, r.scrollY);
    const sc = await pageScrolls(page);
    check(!sc.x && !sc.y, `${at}, ${name} area: the page does not scroll sideways or down`, sc);
    await closeLayers(page);
    // The small area goes by the card's own Delete button; the next round
    // draws a fresh one.
    if (name === 'small') {
      await page.locator('.mt-card button', {hasText: /^Delete$/}).click();
      await page.waitForTimeout(300);
    } else {
      const oneFrame = await areaMark(page);
      if (w === 832) {
        ratedMark = oneFrame;
        const region = await measureRegion(page, oneFrame);
        const {median, n} = region.growth_rate_um_min;
        if (median === null || n < 1 || region.touching_track_ids.length <= region.stable_track_ids.length) {
          throw new Error('The area fixture needs a measured growth rate and tracks crossing the box.');
        }
        check(oneFrame.frame !== null, 'the drawn rectangle starts on one frame');
        const facts = await page.locator('.mt-card-facts').evaluate((el) => {
          const growth = el.querySelector('.mt-card-growth');
          const rate = growth?.querySelector('.mt-card-rate');
          const headline = document.querySelector('.growth-chip .g-num');
          return { count: el.firstChild.textContent, growth: growth?.textContent,
            separate: !!growth && getComputedStyle(growth).display === 'block',
            rateSize: rate && parseFloat(getComputedStyle(rate).fontSize),
            headlineSize: headline && parseFloat(getComputedStyle(headline).fontSize) };
        });
        check(/on frame \d+ · [\d.]+\u00a0µm²$/.test(facts.count) &&
          /^ Inside this area, all frames: [\d.]+\u00a0µm\/min/.test(facts.growth) && facts.separate,
        'the one-frame card shows count and area above the all-frames rate inside the area, with joined units', facts);
        check(facts.rateSize >= 13 && facts.rateSize === facts.headlineSize,
          'the area rate has the headline rate’s size', facts);
        compareGrowth(c.text, region, 'one frame');
        await page.locator('.mt-card .mt-every').click();
        const allFrames = await areaMark(page);
        check(allFrames.frame === null && JSON.stringify(allFrames.points_yx) === JSON.stringify(oneFrame.points_yx),
          'All frames keeps the rectangle geometry');
        const all = await readWords(page, '.mt-card-facts', '.mt-card');
        compareGrowth(all.text, region, 'all frames');
        check(all.text.includes(`${region.touching_track_ids.length} tracks`), 'All frames counts touching tracks separately', all.text);
      } else {
        await page.locator('.mt-card .mt-every').click();
      }
      const all = await readWords(page, '.mt-card-facts', '.mt-card');
      check(all.boxInWindow && !all.outside.length && !all.clipped.length && all.minPx >= 13,
        `${at}: the all-frames card fits and its facts remain readable`, all);
      const allScroll = await pageScrolls(page);
      check(!allScroll.x && !allScroll.y, `${at}: the all-frames card does not make the page scroll`, allScroll);
      if (shots && w !== 832 && w !== 1440) await page.screenshot({path: join(shots, `box-${w}x${h}.png`)});
    }
  }
  // Delete belongs to the note field while typing. With Layers focused it
  // removes the area, clears its count and closes its card.
  const note = page.locator('.mt-card .mt-note');
  await note.focus();
  await page.keyboard.press('Delete');
  check(await note.isVisible(), `${at}: Delete in the note field keeps the area`);
  const layers = page.locator('.toolstrip button[aria-label="Layers"]');
  await layers.focus();
  await page.keyboard.press('Delete');
  await page.waitForTimeout(400);
  await openLayers(page);
  const cleared = await readWords(page, '.layers-pop .events-row', '.layers-pop');
  check(cleared.text !== '' && !/ · area /.test(cleared.text), `${at}: Delete removes the area, and the row prints no area`, cleared.text);
  await closeLayers(page);
  check(await page.locator('.mt-card').isHidden(), `${at}: Delete closes the area's card`);
  const key1 = await colourKey(page);
  check(key1.present && !key1.hidden && key1.inWindow && key1.inImage, `${at}: with the area gone the colour key stays on the image`, key1);
  const tool1 = await areaTool(page);
  check(tool1.visible && !tool1.overSlider, `${at}: with the area gone the Area tool stays on screen`, tool1);
  if (ratedMark) {
    await page.evaluate((mark) => {
      const bundle = JSON.parse(document.getElementById('mtrack-bundle').textContent);
      const marks = JSON.parse(window.mtrackViewer.serializeMarks());
      const { source, params } = bundle.result;
      Object.assign(source, { z_reduction: 23, effective_axes: 'TZYX', raw_axes: 'TZYX', axes_override: null });
      params.load = { ...params.load, source_z_index: 23, source_n_z_planes: 51 };
      marks.marks = [
        { id: 'empty-first', kind: 'area', shape: 'rectangle', frame: 0,
          points_yx: [[0, 0], [0, 1], [1, 1], [1, 0]] },
        { ...structuredClone(mark), id: 'other-plane', z_index: 24 },
        { ...mark, id: 'rate-first', z_index: 23 },
        { ...structuredClone(mark), id: 'rate-later' },
      ];
      const title = document.querySelector('meta[name="mtrack-title"]')?.content;
      window.mtrackViewer.update({ ...bundle, marks }, title, { identityVerified: true });
    }, ratedMark);
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const opening = await page.evaluate(() => ({
      visible: !document.querySelector('.mt-card').hidden,
      title: document.querySelector('.mt-card-ttl').textContent,
      rate: document.querySelector('.mt-card-rate')?.textContent,
      frame: Number(document.querySelector('.scrub').value),
      drawer: document.querySelector('#mtrack-app').classList.contains('drawer-open'),
    }));
    check(opening.visible && opening.title.startsWith('rate-first · ') && Number(opening.rate) > 0 &&
      opening.title.includes('Fiji Z plane 24') && opening.frame === ratedMark.frame && !opening.drawer,
    'the tracked-plane area opens on its frame and shows its rate', opening);
    await openTab(page, 'marks');
    const otherPlane = page.locator('[data-mt-mark-row="other-plane"]');
    await otherPlane.click();
    check(await page.locator('.mt-card').isHidden() && (await otherPlane.textContent()).includes('Fiji Z plane 25'),
      'the other-plane mark stays listed with its plane and shows no rate card');
  }
  check(errors.length === 0, `${at}: no page errors`, errors);
  await ctx.close();
}

if (shots) mkdirSync(shots, {recursive: true});
const sizes = [[832, 788], [1440, 900], [660, 725], [796, 860], [523, 860], [604, 429]];
const browser = await pw.chromium.launch({headless: true});
try {
  for (const [w, h] of sizes) await checkPanel(browser, w, h);
} finally {
  await browser.close();
}
console.log(`area key check: ${checks - failed}/${checks} passed`);
process.exit(failed ? 1 : 0);

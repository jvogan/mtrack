#!/usr/bin/env node
// Text drawn on the tracking viewer's canvases is 13 CSS px or larger, the
// same floor as DOM text in viewer/words-check.mjs.
//
//   node viewer/canvas-text-check.mjs [--allow-skip] [--json OUT.json] [PAGE.html]
//
// The page check (viewer/words-check.mjs) reads font sizes from the DOM, and a
// canvas has none: its labels are pixels. This check wraps fillText and
// strokeText before the page loads and records, for every call, the font's
// pixel size times the context's vertical scale times the canvas's CSS height
// per backing pixel. That product is the drawn height in CSS px whatever the
// backing store's resolution or transform. It opens the page at 1440x900 and
// 832x788, at device pixel ratio 1 and 2, turns the track IDs on, selects a
// track and visits every tab, then fails any label drawn under 13 CSS px.
// PAGE defaults to the committed demo, examples/viewer-demo.html.
import {resolve} from 'node:path';
import {writeFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {loadPlaywright, noBrowser} from './lib/browser.mjs';
import {openTab, closeDrawer, setLayer, openSections} from './lib/panel-drive-a.mjs';

const REPO = resolve(new URL('..', import.meta.url).pathname);
const MIN_PX = 13;
// The two sizes the check always used, and the panel's design target (660 x 725)
// and its short arrangement (604 x 429), where the tool strip is a rail.
const SIZES = [[1440, 900], [832, 788], [660, 725], [604, 429]];
const RATIOS = [1, 2];
const args = process.argv.slice(2);
let jsonOut = null;
let pagePath = 'examples/viewer-demo.html';
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--allow-skip') continue;
  else if (args[i] === '--json') jsonOut = args[++i];
  else pagePath = args[i];
}

// Runs in the page before its own scripts.
function wrapText() {
  window.__canvasText = [];
  for (const name of ['fillText', 'strokeText']) {
    const original = CanvasRenderingContext2D.prototype[name];
    CanvasRenderingContext2D.prototype[name] = function (text, ...rest) {
      try {
        const canvas = this.canvas;
        const box = canvas.getBoundingClientRect();
        const m = /(\d+(?:\.\d+)?)px/.exec(this.font);
        const t = this.getTransform();
        const drawn = m && canvas.height && box.height
          ? Number(m[1]) * Math.hypot(t.b, t.d) * (box.height / canvas.height) : NaN;
        if (String(text).trim() && box.width > 0 && box.height > 0) {
          window.__canvasText.push({
            canvas: (canvas.dataset.plot ? 'plot:' + canvas.dataset.plot : canvas.className) || canvas.id || 'canvas',
            text: String(text).slice(0, 40), font: this.font, drawn,
            // Drawn before the backing store caught up with a resized box.
            stale: Math.abs(box.width / box.height - canvas.width / canvas.height) > 0.01 * (canvas.width / canvas.height),
            box: Math.round(box.width) + 'x' + Math.round(box.height), backing: canvas.width + 'x' + canvas.height,
          });
        }
      } catch {
        // A probe failure must not change what the page draws.
      }
      return original.call(this, text, ...rest);
    };
  }
}

const {module: pw, reason} = await loadPlaywright(import.meta.url);
if (!pw) noBrowser({label: 'Canvas text check', reason, allowSkip: args.includes('--allow-skip'),
                    gap: 'Text drawn on canvases was not measured.'});
const browser = await pw.chromium.launch({headless: true});
const report = {};
const problems = [];
let calls = 0;
for (const [w, h] of SIZES) {
  for (const dpr of RATIOS) {
    const at = `${w}x${h} @${dpr}x`;
    const ctx = await browser.newContext({viewport: {width: w, height: h}, deviceScaleFactor: dpr});
    await ctx.addInitScript(wrapText);
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    await page.goto(pathToFileURL(resolve(REPO, pagePath)).href);
    await page.waitForLoadState('load');
    await page.waitForTimeout(1200);
    // Every canvas label the page can draw without a person's edits: the
    // track IDs on the movie, the scale bar, the picked track's plots and
    // projection, and each drawer tab's charts (the plots are a closed
    // section of Results, so it is opened).
    if (!(await page.locator('.toolstrip button[aria-label="Layers"]').count())) problems.push(`${at}: no Layers button`);
    else {
      await page.locator('.toolstrip button[aria-label="Layers"]').click();
      const ids = page.locator('.layers-pop button.tog', {hasText: /^\s*IDs\s*$/});
      if (await ids.count()) await setLayer(page, 'IDs', true);
      else { problems.push(`${at}: no IDs switch in Layers`); await page.keyboard.press('Escape'); }
    }
    const visit = async () => {
      for (const id of ['tracks', 'marks', 'summary', 'track']) {
        if (id === 'track' && !(await page.locator('#tab-track').isVisible())) continue;
        await openTab(page, id);
        if (id === 'summary') await openSections(page);
        await page.waitForTimeout(400);
      }
    };
    await visit();
    await openTab(page, 'tracks');
    const row = page.locator('div.tr[data-id]').first();
    if (await row.count()) { await row.click(); await page.waitForTimeout(400); }
    else problems.push(`${at}: no track row to select`);
    await visit();
    // Zoomed out and in on the movie (the wheel, as a person zooms), and with
    // the drawer opened and closed over it: the labels are drawn in screen
    // pixels, so neither may shrink them.
    await closeDrawer(page);
    const stageBox = await page.locator('.stage').boundingBox();
    await page.mouse.move(stageBox.x + stageBox.width / 2, stageBox.y + stageBox.height / 2);
    for (const dy of [300, 300, -300, -300, -300]) {
      await page.mouse.wheel(0, dy);
      await page.waitForTimeout(250);
    }
    await openTab(page, 'tracks');
    await page.waitForTimeout(300);
    await closeDrawer(page);
    await page.waitForTimeout(300);
    const seen = await page.evaluate(() => window.__canvasText);
    calls += seen.length;
    const small = seen.filter((s) => !(s.drawn >= MIN_PX - 0.01));
    const min = seen.reduce((a, s) => (s.drawn < a.drawn ? s : a), {drawn: Infinity});
    const canvases = [...new Set(seen.map((s) => s.canvas))];
    const samples = Object.fromEntries(canvases.map((c) => [c, [...new Set(seen.filter((s) => s.canvas === c).map((s) => s.text))].slice(0, 12)]));
    report[at] = {labels: seen.length, canvases, min, small: small.slice(0, 20), samples};
    console.log(`${at}: ${seen.length} labels on ${canvases.length} canvases (${canvases.join(', ')}), smallest ${min.drawn.toFixed(2)} px "${min.text}"`);
    if (!seen.length) problems.push(`${at}: no text was drawn on any canvas, so nothing was measured`);
    for (const s of small) {
      const stale = s.stale ? ` — backing store ${s.backing} in a ${s.box} box: a frame drawn before the canvas was resized` : '';
      problems.push(`${at}: "${s.text}" on ${s.canvas} drawn at ${Number(s.drawn).toFixed(2)} px (font ${s.font})${stale}`);
    }
    if (errors.length) problems.push(`${at}: page error ${errors[0]}`);
    await ctx.close();
  }
}
await browser.close();
if (jsonOut) writeFileSync(jsonOut, JSON.stringify(report, null, 1));
const uniq = [...new Set(problems)];
for (const p of uniq.slice(0, 40)) console.log(`  FAIL: ${p}`);
console.log(uniq.length ? `canvas text check: ${uniq.length} problem(s)` : `canvas text check: PASS, ${calls} labels at ${MIN_PX} px or larger`);
process.exit(uniq.length ? 1 : 0);

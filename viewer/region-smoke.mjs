// Real offline artifact QA: node viewer/region-smoke.mjs path/to/cell-context.html
import assert from 'node:assert/strict';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {resolve, basename} from 'node:path';
import {pathToFileURL} from 'node:url';
import {loadPlaywright, noBrowser} from './lib/browser.mjs';

const target = process.argv[2];
if (!target) throw new Error('Pass an existing region-viewer HTML artifact.');
const {module: pw, reason} = await loadPlaywright(import.meta.url);
if (!pw) noBrowser({label: 'Region viewer', reason, allowSkip: false,
                   gap: 'Playback, cell selection and kymograph axes were not checked.'});
const out = resolve(process.argv[3] || resolve('out/region-viewer-check', basename(target, '.html')));
// Run the demo checks at both panel widths. The assertion floor guards the source
// growth-rate status, selected region, mask and controls.
const DEMO_TITLE = 'Simulated EB comets in four simulated cells', DEMO_MIN_CHECKS = 328;
await mkdir(out, {recursive: true});
const browser = await pw.chromium.launch({headless: true});
let checks = 0;
const check = (condition, message) => {assert.ok(condition, message); checks++;};
// The page formats numbers with toLocaleString and at most one decimal.
const fmt = x => Number(x).toLocaleString('en-US', {maximumFractionDigits: 1});
// Every rate (median, IQR, path speed) at one precision: one decimal, as the reply and the viewer header.
const fmtRate = x => Number(x).toLocaleString('en-US', {minimumFractionDigits: 1, maximumFractionDigits: 1});
const tally = tracks => {const n = {stable: 0, crossing: 0, mixed: 0, unassigned: 0};
  for (const t of tracks) if (t.status in n) n[t.status]++; return n;};
const trackCounts = n => `${fmt(n.stable)} in one region only, ${fmt(n.crossing)} in several regions, ${fmt(n.mixed)} partly unassigned`;
const selectRegion = (page, label) => page.getByRole('combobox', {name: 'Region'}).selectOption({label});
const layerButton = page => page.locator('#layers-menu > summary');
const fileButton = page => page.locator('#file-menu > summary');
async function saveReport(page) {
  await fileButton(page).click();
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', {name: 'Save report', exact: true}).click();
  return downloaded;
}
async function openDrawer(page, section = 'All regions') {
  const drawer = page.locator('#drawer-toggle');
  if (await drawer.getAttribute('aria-expanded') === 'false') await drawer.click();
  await page.locator('.drawer-tabs').getByRole('button', {name: section, exact: true}).click();
}
const closeDrawer = page => page.locator('#drawer-toggle').click();
const panelSizes = [[660, 725], [796, 860], [523, 860], [604, 429]];
// The smallest share of the panel the demo's movie keeps at each host width,
// with a region selected and Details closed. The floors hold for the system
// font and for wider sans fonts such as DejaVu Sans and Verdana; a layout that
// gives the movie's room to the measurements, the toolbar or empty space falls below.
const demoMovieShares = {660: .59, 796: .61, 523: .39, 604: .38};

async function checkPanel(page, width, height, selected, demo = false) {
  const size = `${width} × ${height}`;
  const geometry = () => page.evaluate(() => {
    const bounds = selector => document.querySelector(selector).getBoundingClientRect();
    const areas = ['.stage', '.measurements', '.toolbar', '.page-head'].map(selector => {
      const box = bounds(selector);
      return box.width * box.height;
    });
    const ids = ['#play', '#scrubber', '#time', '#filters', '#drawer-toggle', '#layers-menu > summary', '#file-menu > summary', '#point-count', '#stable-count'];
    ids.push('#dis-trust');
    for (const selector of ['#growth-rate', '#growth-n', '#growth-trust', '#whole-growth-rate', '#whole-growth-trust', '#dis-rate', '#dis-endings']) {
      const {width, height} = bounds(selector);
      if (width > 0 && height > 0) ids.push(selector);
    }
    // A control or measurement is reachable when it shows in the window once
    // each box that scrolls it is scrolled to it, and no box that clips it cuts
    // any of it off. Scroll positions are restored afterwards.
    const reachable = selector => {
      const el = document.querySelector(selector), {width, height} = bounds(selector);
      if (!(width > 0 && height > 0)) return false;
      const scrolled = [];
      for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
        if (!/^(auto|scroll)$/.test(getComputedStyle(box).overflowY)) continue;
        scrolled.push([box, box.scrollTop]);
        box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientTop;
      }
      const b = el.getBoundingClientRect();
      let shown = b.top >= 0 && b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight;
      for (let box = el.parentElement; shown && box && box !== document.body; box = box.parentElement) {
        const style = getComputedStyle(box);
        if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
        const f = box.getBoundingClientRect();
        shown = b.top >= f.top - 1 && b.bottom <= f.bottom + 1 && b.left >= f.left - 1 && b.right <= f.right + 1;
      }
      for (const [box, top] of scrolled.reverse()) box.scrollTop = top;
      return shown;
    };
    const inside = ids.every(reachable);
    const unreachable = ids.filter(selector => !reachable(selector));
    const {scrollWidth, scrollHeight} = document.scrollingElement;
    const map = bounds('.stage'), results = bounds('.measurements'), image = bounds('#microscopy');
    const slider = bounds('#scrubber'), play = bounds('#play'), counter = bounds('#time');
    const strip = bounds('.transport'), rail = bounds('.toolbar');
    const tools = ['#filters', '#layers-menu > summary', '#file-menu > summary', '#drawer-toggle'].map(bounds);
    const measures = document.querySelector('.measurements'), workspace = bounds('.workspace');
    return {scrollWidth, scrollHeight, areas, inside, unreachable, slideWidth: slider.width,
      bottomStrip: strip.top >= map.bottom && strip.bottom === innerHeight && strip.right - slider.right <= 12,
      toolsInLine: tools.every(b => innerHeight < 560 ? b.left === tools[0].left : b.top === tools[0].top),
      rail: rail.width,
      belowMap: strip.top - map.bottom,
      // The measurements box stays inside its row; lines it cannot show at
      // once are reached by scrolling the box.
      resultsFit: results.top >= workspace.top - 1 && results.bottom <= workspace.bottom + 1
        && (measures.scrollHeight <= measures.clientHeight + 1 || /^(auto|scroll)$/.test(getComputedStyle(measures).overflowY)),
      resultsSize: `${measures.scrollHeight} px of measurements in a ${measures.clientHeight} px box`,
      transportOrder: play.right <= counter.left && counter.right <= slider.left,
      share: image.width * image.height / (innerWidth * innerHeight),
      matteFits: Math.abs(map.width - image.width) < 1 && Math.abs(map.height - image.height) < 1,
      imageFits: image.width > 0 && image.height > 0 && image.top >= map.top - 1 && image.bottom <= map.bottom + 1 && image.left >= map.left - 1 && image.right <= map.right + 1,
      beside: results.left >= map.right, below: results.top >= map.bottom};
  });
  const initial = await geometry();
  check(initial.scrollWidth === width && initial.scrollHeight === height && initial.inside && initial.resultsFit, `${size}: the default panel is ${initial.scrollWidth} × ${initial.scrollHeight}, or cannot reach ${initial.unreachable.join(' ') || 'its measurements'} (${initial.resultsSize})`);
  check(initial.bottomStrip && initial.slideWidth >= width * .6, `${size}: playback does not fill the bottom row (${initial.slideWidth}px)`);
  check(initial.toolsInLine && initial.rail === (height < 560 ? 44 : width), `${size}: the four tools do not share one toolbar or 44 px rail`);
  if (selected) await selectRegion(page, selected.name);
  const closed = await geometry();
  check(closed.scrollWidth === width && closed.scrollHeight === height && closed.inside && closed.resultsFit, `${size}: the selected panel is ${closed.scrollWidth} × ${closed.scrollHeight}, or cannot reach ${closed.unreachable.join(' ') || 'its measurements'} (${closed.resultsSize})`);
  check(closed.areas[0] > Math.max(...closed.areas.slice(1)) && closed.imageFits, `${size}: map is not the largest pane or crops the movie`);
  check(closed.matteFits, `${size}: the matte extends past the movie`);
  check(closed.transportOrder && closed.slideWidth >= 65, `${size}: playback must be Play, counter, slider with room to scrub (${closed.slideWidth}px)`);
  if (demo) {
    const share = (100 * closed.share).toFixed(1);
    check(height < 560 ? closed.beside : closed.below, `${size}: the measurements are not in the layout with the larger movie`);
    check(closed.share >= demoMovieShares[width], `${size}: the movie takes only ${share}% of the panel`);
    if (height < 560) check(Math.max(initial.belowMap, closed.belowMap) <= 56, `${size}: a blank band remains below the movie`);
    console.log(`${size}: movie occupies ${share}% of the panel (floor ${(100 * demoMovieShares[width]).toFixed(1)}%); ${closed.resultsSize}`);
  }
  await openDrawer(page);
  const open = await geometry();
  check(open.scrollWidth === width && open.scrollHeight === height && await page.locator('#drawer').isVisible(), `${size}: opening Details scrolls the page or hides the drawer`);
  if (demo && width === 660) {
    const fit = await page.locator('#growth-by-region table').evaluate(table => {
      const body = table.closest('.drawer-body'), bounds = body.getBoundingClientRect(), t = table.getBoundingClientRect();
      return t.top >= bounds.top && t.bottom <= bounds.bottom + 1 && t.right <= bounds.right + 1 && body.scrollHeight <= body.clientHeight + 1;
    });
    check(fit, `${size}: the four-region growth table requires scrolling`);
    check(open.beside, `${size}: the movie did not recover space beside the measurements after the drawer opened`);
    check(open.resultsFit, `${size}: the selected measurements are cut off above the drawer (${open.resultsSize})`);
    console.log(`${size} with Details open: ${open.resultsSize}`);
  }
  await page.keyboard.press('Escape');
  check(await page.locator('#drawer').isHidden() && await page.locator('#drawer-toggle').evaluate(el => el === document.activeElement), `${size}: Escape does not close Details and return focus`);
}

async function checkPlaybackKeys(page, frames) {
  const last = frames - 1, scrubber = page.locator('#scrubber'), sliderFrame = async () => Number(await scrubber.inputValue());
  const play = page.locator('#play'), options = page.locator('#playback-menu'), counter = page.locator('#time');
  const input = page.getByRole('textbox', {name: 'Go to frame', exact: true});
  await page.locator('h1').click();
  for (const [key, frame] of [['Home', 0], ['ArrowRight', 1], ['ArrowLeft', 0], ['.', 1], [',', 0], ['End', last]]) {
    await page.keyboard.press(key);
    check(await sliderFrame() === frame, `${key} did not go to frame ${frame}`);
  }
  await page.keyboard.press('Home');
  await page.keyboard.press('Shift+ArrowRight');
  check(await sliderFrame() === 10 % frames, 'Shift+Right jumps ten frames from the page');
  await page.keyboard.press('Shift+ArrowLeft');
  check(await sliderFrame() === 0, 'Shift+Left jumps ten frames from the page');
  await scrubber.focus();
  await page.keyboard.press('Shift+ArrowRight');
  check(await sliderFrame() === 10 % frames, 'Shift+Right jumps ten frames from the focused slider');
  await page.keyboard.press('Shift+ArrowLeft');
  check(await sliderFrame() === 0, 'Shift+Left jumps ten frames from the focused slider');
  await page.locator('h1').click();
  await page.keyboard.press('End');
  await page.keyboard.press('Space');
  check(await play.getAttribute('aria-label') === 'Pause movie', 'Space starts playback');
  await page.waitForFunction(end => Number(document.getElementById('scrubber').value) !== end, last);
  await page.keyboard.press('Space');
  check(await play.getAttribute('aria-label') === 'Play movie', 'Space pauses playback');
  await openDrawer(page);
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowRight');
  check(await sliderFrame() === 1 && await page.locator('#drawer-regions').isVisible(), 'arrow steps from a drawer tab without switching tabs');
  await closeDrawer(page);

  const before = await scrubber.boundingBox();
  await counter.click();
  check(await input.isVisible() && await input.inputValue() === '1', 'clicking the counter opens the current frame for editing');
  await input.fill(String(last + 1));
  await input.press('Enter');
  check(await sliderFrame() === 1 && await input.getAttribute('aria-invalid') === 'true' && await page.locator('#frame-message').isVisible(), 'an out-of-range frame is explained without seeking');
  await input.fill(String(last));
  await input.press('Home');
  check(await sliderFrame() === 1 && await input.isVisible(), 'navigation keys are left to the frame text box');
  await input.press('Enter');
  const after = await scrubber.boundingBox();
  check(await sliderFrame() === last && await input.isHidden(), 'Enter seeks to the typed frame and restores the counter');
  check(Math.abs(before.x - after.x) < 1 && Math.abs(before.width - after.width) < 1, `the slider moved from ${before.x} to ${after.x} when the counter gained digits`);
  await counter.click();
  await input.fill('0');
  await input.press('Escape');
  check(await sliderFrame() === last && await input.isHidden() && await counter.evaluate(e => e === document.activeElement), 'Escape cancels a typed frame and restores focus');

  await play.click({button: 'right'});
  check(await options.isVisible(), 'right-click Play opens playback options');
  check(await options.locator('option').count() === 6, 'the speed menu has the tracks viewer’s six speeds');
  await options.getByRole('combobox', {name: 'Playback speed'}).selectOption('8');
  await options.getByRole('checkbox', {name: 'Loop playback'}).uncheck();
  await page.keyboard.press('Escape');
  check(await options.isHidden() && await play.evaluate(e => e === document.activeElement), 'Escape closes playback options and restores focus');
  await scrubber.fill(String(last - 1));
  await play.click();
  await page.waitForFunction(() => document.getElementById('play').getAttribute('aria-label') === 'Play movie');
  check(await sliderFrame() === last, 'playback with Loop off stops on the final frame');
  await play.click({delay: 650});
  check(await options.isVisible() && await play.getAttribute('aria-label') === 'Play movie', 'a long press opens options without starting playback');
  await options.getByRole('combobox', {name: 'Playback speed'}).selectOption('1');
  await options.getByRole('checkbox', {name: 'Loop playback'}).check();
  await page.keyboard.press('Escape');
}

// Only stable tracks that are not rejected give regional rates (CONTRACT.md,
// measurement_track_ids). Every count the page shows is checked against the
// embedded report, so a count line that reads the wrong list fails here.
async function checkCounts(page, data, label) {
  const R = data.report, measured = R.tracks.filter(t => t.status === 'stable' && t.source_track_status !== 'rejected');
  check(measured.length === R.regions.reduce((sum, r) => sum + r.measurement_track_ids.length, 0), `${label}: field measured count is the sum over regions`);
  await selectRegion(page, 'All regions');
  check(await page.locator('#stable-count').textContent() === fmt(measured.length), `${label}: All-regions measured count ${await page.locator('#stable-count').textContent()} != ${measured.length}`);
  check(await page.locator('#point-count').textContent() === fmt(R.summary.n_observed_points), `${label}: All-regions observed point count`);
  const n = tally(R.tracks);
  const want = `${trackCounts(n)}, ${fmt(n.unassigned)} outside or overlapping.`;
  // Each count names what it counts (VIEWER2 item 4): the stat, and the track list's total.
  check(await page.locator('#stable-title').textContent() === 'Tracks in regions', `${label}: All-regions stat is named "${await page.locator('#stable-title').textContent()}"`);
  check(await page.locator('#track-total').textContent() === `${fmt(R.tracks.length)} track${R.tracks.length === 1 ? '' : 's'} in the result`, `${label}: track list total "${await page.locator('#track-total').textContent()}"`);
  check((await page.locator('#status-line').textContent()).endsWith(want), `${label}: status line "${await page.locator('#status-line').textContent()}" != "${want}"`);
  const options = await page.locator('#filters option').allTextContents();
  check(JSON.stringify(options) === JSON.stringify(['All regions', ...R.regions.map(r => r.name)]), `${label}: region choices ${JSON.stringify(options)} do not match the report`);
  for (const r of R.regions) {
    await selectRegion(page, r.name);
    check(await page.locator('#stable-count').textContent() === fmt(r.measurement_track_ids.length), `${label}: ${r.name} does not show its measurement track count`);
  }
  // A region whose stable and touching tracks differ tells the three lists apart.
  const r = R.regions.find(x => x.stable_track_ids.length !== x.touching_track_ids.length && x.stable_track_ids.length !== x.measurement_track_ids.length)
         || R.regions.find(x => x.stable_track_ids.length !== x.touching_track_ids.length) || R.regions[0];
  if (!r) return;
  await selectRegion(page, r.name);
  const nStable = r.stable_track_ids.length, nMeasured = r.measurement_track_ids.length;
  check(await page.locator('#stable-count').textContent() === fmt(nMeasured), `${label}: ${r.name} measured count ${await page.locator('#stable-count').textContent()} != ${nMeasured} (stable ${nStable}, touching ${r.touching_track_ids.length})`);
  check(await page.locator('#stable-label').textContent() === `${fmt(nStable)} track${nStable === 1 ? '' : 's'} in one region only, ${fmt(nStable - nMeasured)} rejected.`, `${label}: ${r.name} detail "${await page.locator('#stable-label').textContent()}"`);
  check(await page.locator('#stable-title').textContent() === 'Tracks in this region', `${label}: ${r.name} stat is named "${await page.locator('#stable-title').textContent()}"`);
  check(await page.locator('#track-total').textContent() === `${fmt(r.touching_track_ids.length)} track${r.touching_track_ids.length === 1 ? '' : 's'} touching this region`, `${label}: ${r.name} track list total "${await page.locator('#track-total').textContent()}"`);
  // The status key and the card labels define the shown number in the same words.
  check(/Every detection is in the same region/.test(await page.locator('.status-key').textContent()), `${label}: status key does not define tracks in one region`);
  const m = tally(R.tracks.filter(t => r.touching_track_ids.includes(t.track_id)));
  const wantRegion = `Tracks touching this region: ${trackCounts(m)}.`;
  check((await page.locator('#status-line').textContent()).endsWith(wantRegion), `${label}: ${r.name} status line "${await page.locator('#status-line').textContent()}" != "${wantRegion}"`);
  await selectRegion(page, 'All regions');
}
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 1080}, locale: 'en-US'});
  const errors = [], remote = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {if (/^https?:/.test(request.url())) remote.push(request.url());});
  await page.goto(pathToFileURL(resolve(target)).href);
  await page.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
  const data = await page.locator('#mtrack-region-data').textContent().then(JSON.parse);
  check(data.report.schema === 'mtrack.regions.v1', 'region schema');
  check(data.frames.length === data.shape[0], 'one display frame per source frame');
  check(data.label_images.length === 1 || data.label_images.length === data.shape[0], 'mask frame mapping');
  await checkCounts(page, data, 'page');
  check(await page.getByRole('combobox', {name: 'Region', exact: true}).count() === 1, 'single named region picker');
  check(await page.locator('#drawer').isHidden() && await page.locator('#drawer-toggle').getAttribute('aria-expanded') === 'false', 'details start closed');
  check(/These tracks count toward regional rates unless rejected/.test(await page.locator('.status-key dd').first().textContent()), 'status key says rejected tracks give no rate');
  const first = data.report.regions[0];
  for (const [width, height] of panelSizes) {
    const panel = await browser.newPage({viewport: {width, height}, locale: 'en-US'});
    panel.on('pageerror', error => errors.push(error.message));
    panel.on('request', request => {if (/^https?:/.test(request.url())) remote.push(request.url());});
    await panel.goto(pathToFileURL(resolve(target)).href);
    await panel.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
    await checkPanel(panel, width, height, first, data.title === DEMO_TITLE);
    await panel.close();
  }
  if (first) {
    await selectRegion(page, first.name);
    check(await page.locator('#region-name').textContent() === first.name, 'cell filter');
    check(await page.locator('#point-count').textContent() === first.n_observed_points.toLocaleString('en-US'), 'selected-cell observations');
    check((await page.locator('#track-list button').count()) === first.touching_track_ids.length, 'selected-cell track register');
    await page.locator('#scrubber').fill(String(data.shape[0] - 1));
    check((await page.locator('#time').textContent()).startsWith(`${data.shape[0] - 1} / ${data.shape[0] - 1}`), 'last-frame navigation');
    // Pick an actual nonzero label pixel from the embedded native mask.
    const targetPixel = await page.evaluate(async () => {
      const d = JSON.parse(document.getElementById('mtrack-region-data').textContent);
      const im = new Image(); im.src = d.label_images.at(-1); await im.decode();
      const c = document.createElement('canvas'); c.width = im.width; c.height = im.height;
      const g = c.getContext('2d'); g.drawImage(im, 0, 0);
      const pixels = g.getImageData(0, 0, c.width, c.height).data;
      const inside = (x, y) => {const i = (y * c.width + x) * 4;
        return pixels[i] === 1 && pixels[i + 1] === 0 && pixels[i + 2] === 0;};
      for (let y = 8; y < c.height - 8; y += 3) for (let x = 8; x < c.width - 8; x += 3) {
        if (inside(x,y) && inside(x-7,y) && inside(x+7,y) && inside(x,y-7) && inside(x,y+7))
          return {x: (x + .5) / c.width, y: (y + .5) / c.height};
      }
      return null;
    });
    if (targetPixel) {
      await selectRegion(page, 'All regions');
      const box = await page.locator('#microscopy').boundingBox();
      await page.mouse.click(box.x + targetPixel.x * box.width, box.y + targetPixel.y * box.height);
      check(await page.locator('#region-name').textContent() === first.name, 'native-resolution mask picking');
      // Picking does not depend on the mask layer being shown.
      await selectRegion(page, 'All regions');
      await layerButton(page).click();
      await page.locator('#masks-toggle').uncheck();
      await layerButton(page).click();
      const hidden = await page.locator('#microscopy').boundingBox();
      await page.mouse.click(hidden.x + targetPixel.x * hidden.width, hidden.y + targetPixel.y * hidden.height);
      check(await page.locator('#region-name').textContent() === first.name, `mask picking with the mask layer off gave "${await page.locator('#region-name').textContent()}"`);
      await layerButton(page).click();
      await page.locator('#masks-toggle').check();
      await layerButton(page).click();
      await selectRegion(page, 'All regions');
    }
  }
  // A layer toggle can only change pixels when that layer has something on it.
  await layerButton(page).click();
  const layers = ['masks-toggle', ...(data.report.summary.n_observed_points ? ['tracks-toggle'] : []),
                  ...(data.context_image ? ['context-toggle'] : [])];
  for (const id of layers) {
    const before = await page.locator('#microscopy').evaluate(c => c.toDataURL());
    await page.locator(`#${id}`).uncheck();
    check(await page.locator('#microscopy').evaluate(c => c.toDataURL()) !== before, `${id} changes image layer`);
    await page.locator(`#${id}`).check();
  }
  // Masks draw as outlines, so with every region shown most of the movie keeps
  // its own grey levels. A filled mask layer tinted 86% of the demo.
  await layerButton(page).click();
  if (data.report.regions.length) {
    await selectRegion(page, 'All regions');
    await layerButton(page).click();
    await page.locator('#tracks-toggle').uncheck();
    const tinted = await page.locator('#microscopy').evaluate(c => {
      const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0;
      for (let i = 0; i < d.length; i += 4) if (Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) > 12) n++;
      return n / (d.length / 4);});
    await page.locator('#tracks-toggle').check();
    await layerButton(page).click();
    check(tinted < 0.2, `mask layer tints ${(tinted * 100).toFixed(1)}% of the movie with all regions shown`);
  }
  if (data.kymographs.length) {
    const kymo = data.kymographs[0];
    const region = data.report.regions.find(r => r.region_id === kymo.region_id);
    await selectRegion(page, region.name);
    await openDrawer(page, 'Tracks & kymograph');
    await page.locator('.track-row').filter({has: page.locator('.track-id').filter({hasText: new RegExp(`^#${kymo.track_id}$`)})}).click();
    check(await page.locator('#kymo-content').isVisible(), 'track-linked raw-intensity preview');
    const top = await page.locator('#kymo-t0').boundingBox(), bottom = await page.locator('#kymo-t1').boundingBox();
    check(top.y < bottom.y, 'time increases DOWN the sampled-intensity image');
    const left = await page.locator('#kymo-d0').boundingBox(), right = await page.locator('#kymo-distance').boundingBox();
    check(left.x < right.x, 'distance increases to the right on the sampled-intensity image');
    await closeDrawer(page);
  }
  if (data.shape[0] > 1) {
    await checkPlaybackKeys(page, data.shape[0]);
    await page.locator('#scrubber').fill('0');
    await page.getByRole('button', {name: 'Play movie', exact: true}).click();
    await page.waitForFunction(() => Number(document.getElementById('scrubber').value) > 0);
    await page.getByRole('button', {name: 'Pause movie', exact: true}).click();
    check(await page.locator('#scrubber').inputValue() !== '0', 'movie playback advances');
    // Stepping reaches the last frame and stops there; playback shows the last
    // frame before it wraps to frame 0.
    const T = data.shape[0], frameText = () => page.locator('#time').textContent();
    await page.locator('#scrubber').fill(String(Math.max(0, T - 2)));
    await page.locator('#scrubber').press('ArrowRight');
    check((await frameText()).startsWith(`${T - 1} / ${T - 1}`), `step forward from frame ${T - 2} gave "${await frameText()}"`);
    await page.locator('#scrubber').press('ArrowRight');
    check((await frameText()).startsWith(`${T - 1} / ${T - 1}`), `step forward at the last frame gave "${await frameText()}"`);
    await page.locator('#scrubber').press('ArrowLeft');
    check((await frameText()).startsWith(`${Math.max(0, T - 2)} / ${T - 1}`), `step back from the last frame gave "${await frameText()}"`);
    await page.evaluate(() => {window.__frames = [];
      new MutationObserver(() => window.__frames.push(document.getElementById('time').textContent.split(' · ')[0]))
        .observe(document.getElementById('time'), {childList: true, characterData: true, subtree: true});});
    await page.getByRole('button', {name: 'Play movie', exact: true}).click();
    await page.waitForFunction(() => window.__frames.some(f => f.startsWith('0 / ')));
    await page.getByRole('button', {name: 'Pause movie', exact: true}).click();
    const shown = await page.evaluate(() => window.__frames), wrap = shown.findIndex(f => f.startsWith('0 / '));
    check(wrap > 0 && shown[wrap - 1] === `${T - 1} / ${T - 1}`, `playback shows ${JSON.stringify(shown.slice(0, wrap + 1))}: frame 0 must follow "Frame ${T - 1} of ${T - 1}"`);
  }
  // Notes retain the replicate scope and mask review status.
  await openDrawer(page, 'Notes & help');
  check((await page.locator('#scope-note').textContent()).includes('not biological replicates'), 'replicate scope stated in Notes & help');
  // One short line: what made the masks, plus a checkpoint and review status
  // only when the record has one that says something (a simulated mask has
  // neither, so its line is just what it is).
  const maskLine = (await page.locator('#mask-provenance').textContent()).trim();
  check(/^(Masks|Regions): .+\.$/.test(maskLine) && maskLine.split(/\s+/).length <= 20 && !/[.!?] [A-Z]/.test(maskLine), `the mask line is not one short sentence: "${maskLine}"`);
  const maskProv = data.report.provenance || {};
  // Regions mtrack drew itself carry no review: the line says mtrack drew them, and how.
  const drawnByMtrack = /^mtrack named regions \(/.test(String(maskProv.model || ''));
  if (data.title === DEMO_TITLE) check(maskLine === 'Masks: simulated regions drawn in code.', `the simulated-mask line reads "${maskLine}"`);
  else if (drawnByMtrack) check(/^Regions: drawn by mtrack[, ]/.test(maskLine) && !/manual/.test(maskLine), `the line for regions mtrack drew reads "${maskLine}"`);
  else if (maskProv.review_status && !/no review applies/i.test(String(maskProv.review_status))) check(maskLine.includes(String(maskProv.review_status)), 'the mask review status is not on the mask line');
  // Masks with no review, or an unfinished one, carry the instruction once, on the mask line.
  const review = maskProv.review_status ?? maskProv.mask_review ?? null;
  const unreviewed = review === null ? data.title !== DEMO_TITLE : /unreview|not reviewed|pending|draft|propos/i.test(String(review));
  check(maskLine.endsWith('; treat as proposals.') === unreviewed, `the mask line "${maskLine}" ${unreviewed ? 'lacks' : 'adds'} the treat-as-proposals instruction`);
  check((await page.locator('.status-key dt').allTextContents()).join(',') === 'one region only,several regions,partly unassigned,outside or overlap,overlap', 'track statuses defined where counts are shown');
  check(await page.locator('#legend-ambiguous').isVisible() === (data.report.labels.n_ambiguous_pixels > 0), 'ambiguity legend matches the labels');
  await closeDrawer(page);
  const calibrated = data.calibration.pixel_size_um !== null && data.calibration.frame_interval_s !== null;
  // The source run's growth-rate status, copied from its qc.trust (null for a
  // result written before qc.trust). Withheld or not measured: no regional
  // median is shown as a result.
  const ST = data.source_growth_trust ?? null;
  const growthShown = !ST || ['usable', 'usable_with_caveats'].includes(ST.status);
  const stWord = ST && ST.status === 'not_measured' ? 'not measured' : ST && ST.status === 'unreadable' ? 'status unreadable' : 'withheld';
  if (data.title === DEMO_TITLE) check(ST !== null && typeof ST.line === 'string', 'the demo page carries no source growth-rate status');
  if (!calibrated && first) {
    await selectRegion(page, first.name);
    check(!(await page.locator('#growth-rate').textContent()).match(/\d/) && (await page.locator('#growth-unit').textContent()) === '', 'no physical rate without calibration');
  }
  const grown = data.report.regions.find(r => r.growth_rate_um_min && r.growth_rate_um_min.median !== null);
  const plural = (n, one) => `${fmt(n)} ${one}${n === 1 ? '' : 's'}`;
  if (grown && !growthShown) {
    await selectRegion(page, grown.name);
    check(await page.locator('#growth-rate').textContent() === stWord && await page.locator('#growth-unit').textContent() === '', `${grown.name}: a ${ST.status} source rate still shows a regional median`);
    await selectRegion(page, 'All regions');
  } else if (calibrated && grown) {
    await selectRegion(page, grown.name);
    const g = grown.growth_rate_um_min;
    check(await page.locator('#growth-rate').textContent() === fmtRate(g.median) && await page.locator('#growth-unit').textContent() === 'µm/min', `${grown.name} growth "${await page.locator('#growth-rate').textContent()}" != ${fmtRate(g.median)} µm/min`);
    // The spread and n the exported report holds sit beside the median.
    const from = plural(g.n_tracks_contributing, 'track') + ' with growth';
    const wantCount = Array.isArray(g.iqr) ? `IQR ${fmtRate(g.iqr[0])}–${fmtRate(g.iqr[1])} µm/min · ${from}.` : `From ${from}.`;
    check((await page.locator('#growth-count').textContent()) === wantCount, `${grown.name} growth count "${await page.locator('#growth-count').textContent()}" != "${wantCount}"`);
    check(await page.locator('#growth-value').isVisible() && !(await page.locator('#growth-regions').isVisible()), `${grown.name}: one region shows its own median, not the per-region list`);
    await selectRegion(page, 'All regions');
  }
  // The whole-field rate comes from the original tracking run. The region
  // medians, IQRs and counts remain available as separate rows in Details.
  if (data.report.regions.length) {
    await selectRegion(page, 'All regions');
    check(!(await page.locator('#growth-value').isVisible()), 'All regions does not show an individual region’s rate');
    if (data.title === DEMO_TITLE) check(calibrated && Number.isFinite(ST?.median), 'the demo carries the whole-field growth median');
    if (calibrated && ST && Number.isFinite(ST.median)) {
      const rate = page.locator('#whole-growth');
      check(await rate.isVisible() && await rate.locator('#whole-growth-rate').textContent() === fmtRate(ST.median)
        && await rate.locator('#whole-growth-unit').textContent() === 'µm/min', 'All regions opens with the whole-field median');
      check(await rate.locator('#whole-growth-trust').textContent() === ST.status.replaceAll('_', ' '),
        'the whole-field median has its recorded trust status');
      check((await rate.boundingBox()).x < (await page.locator('#dis-selection').boundingBox()).x
        || (await rate.boundingBox()).y < (await page.locator('#dis-selection').boundingBox()).y, 'whole-field growth leads comet disappearance');
    }
    await openDrawer(page);
    // One table row per region under one header: name, median, IQR, segments, tracks.
    const rows = await page.locator('#growth-regions tr').evaluateAll(trs => trs.map(tr => [...tr.cells].map(c => c.textContent.replace(/\s+/g, ' ').trim())));
    // The growth table, not the disappearance table above it that shares its class.
    const growthTable = 'table.by-region:has(#growth-regions)';
    const heads = await page.locator(`${growthTable} thead th`).evaluateAll(ths => ths.map(th => th.textContent.trim()));
    const anyRate = calibrated && growthShown && data.report.regions.some(r => r.growth_rate_um_min && r.growth_rate_um_min.median !== null && r.growth_rate_um_min.median !== undefined);
    check(heads.join('|') === '|Medianµm/min|IQR|Segments|Tracks' && await page.locator(`${growthTable} thead`).isVisible() === anyRate, `All regions table header reads ${JSON.stringify(heads)}, shown with no rate to head`);
    check(rows.length === data.report.regions.length, `All regions lists ${rows.length} regions, report has ${data.report.regions.length}`);
    data.report.regions.forEach((r, i) => {
      const g = r.growth_rate_um_min, has = g && g.median !== null && g.median !== undefined;
      const row = rows[i] || [];
      const want = has && calibrated && growthShown
        ? [r.name, fmtRate(g.median), Array.isArray(g.iqr) ? `${fmtRate(g.iqr[0])}–${fmtRate(g.iqr[1])}` : '—', fmt(g.n), fmt(g.n_tracks_contributing)]
        : [r.name, !calibrated ? 'withheld' : !growthShown ? stWord : 'no growth segment'];
      check(JSON.stringify(row) === JSON.stringify(want), `All regions row ${i} ${JSON.stringify(row)} != ${JSON.stringify(want)}`);
    });
    check(!(await page.locator('#growth-count').textContent()).includes('—'), 'All regions headline is still an em dash');
    const firstRegion = data.report.regions[0], growthRows = page.locator('#growth-regions tr');
    const formerMap = await page.locator('#microscopy').evaluate(c => c.toDataURL());
    await growthRows.first().locator('td').last().click();
    check(await page.locator('#region-name').textContent() === firstRegion.name && await page.locator('#filters option:checked').textContent() === firstRegion.name, 'clicking a growth row selects its region');
    check(await growthRows.first().getByRole('button').getAttribute('aria-pressed') === 'true' && await growthRows.first().evaluate(el => el.classList.contains('picked')), 'the selected growth row is filled and has a pressed button');
    check(await page.locator('#microscopy').evaluate(c => c.toDataURL()) !== formerMap, 'the growth row click updates the map');
    if (data.report.regions.length > 1) {
      await growthRows.nth(1).getByRole('button').press('Enter');
      check(await page.locator('#region-name').textContent() === data.report.regions[1].name && await growthRows.first().getByRole('button').getAttribute('aria-pressed') === 'false', 'Enter on a growth row selects it and clears the old one');
    }
    await selectRegion(page, 'All regions');
  }
  // Each track row's accessible name starts with what the row shows.
  await openDrawer(page, 'Tracks & kymograph');
  const rowNames = await page.locator('#track-list .track-row').evaluateAll(rows => rows.map(r => [r.getAttribute('aria-label') || '', r.innerText.replace(/\s+/g, ' ').trim()]));
  check(rowNames.length > 0, 'no track rows to name');
  const badName = rowNames.find(([name, shown]) => !name.startsWith(shown.split(' ').slice(0, 2).join(' ')) || !/^#\d+ /.test(name));
  check(!badName, `track row name ${JSON.stringify(badName)} does not start with its visible label`);
  // The theme button is named by its visible words.
  await openDrawer(page, 'Notes & help');
  await layerButton(page).click();
  check(await page.locator('#theme').getAttribute('aria-label') === null && await page.getByRole('button', {name: 'Dark theme', exact: true}).count() === 1, 'theme button name is not its visible label');
  check(await page.locator('#drawer-notes #theme, #drawer-notes #download').count() === 0, 'theme and saving are outside Notes & help');
  await layerButton(page).click();
  await page.locator('#scrubber').fill('0');
  const time = calibrated || data.calibration.frame_interval_s !== null ? ' · 0.0 s' : '';
  check(await page.locator('#time').textContent() === `0 / ${data.shape[0] - 1}${time}`
    && (await page.locator('#scrubber').getAttribute('aria-valuetext')).startsWith(`Frame 0 of ${data.shape[0] - 1}`), 'transport and accessible slider share zero-based frame numbering');
  await openDrawer(page);
  const warnings = data.report.source_flags.filter(f => ['warn', 'error'].includes(f.level));
  if (ST) {
    // The banner restates the source line in short sentences; every number in
    // the line is still on the banner (rates to one decimal), and the whole line is its tooltip.
    const banner = await page.locator('#qc-text').textContent();
    const numbers = ST.line.replace(/\(\+\d+ more\)/g, '').match(/\d[\d.,–]*\d|\d/g) || [];
    check(await page.locator('#qc-status').isVisible() && await page.locator('#qc-status').getAttribute('title') === ST.line && numbers.every(n => banner.includes(n.replace(/\d+\.\d+/g, x => fmtRate(+x)))) && !/Exploratory/.test(banner), `the banner "${banner}" does not state the source growth-rate line "${ST.line}"`);
  } else check(await page.locator('#qc-status').isVisible() === (warnings.length > 0), 'source QC visible beside measurements');
  // QC flags: one plain sentence each, worst first, at most five, then a count
  // of the rest. No code name, digest or raw record anywhere on the page.
  {
    const rank = f => ({error: 0, warn: 1, info: 2})[f.level] ?? 3;
    const ranked = data.report.source_flags.map((f, i) => [f, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(x => x[0]);
    const rows = await page.locator('#flags .status').evaluateAll(ps => ps.map(p => ({text: p.textContent, title: p.title, first: p.querySelector('.first')?.textContent ?? '', rest: p.querySelector('.msg-more')?.textContent.trim() ?? '', restHidden: p.querySelector('.msg-more')?.hidden ?? true, more: p.querySelector('button')?.textContent ?? null})));
    check(rows.length === Math.min(5, ranked.length), `the flag list shows ${rows.length} flags, want ${Math.min(5, ranked.length)}`);
    rows.forEach((r, i) => {
      // Field names and "null" in a message read as words on the page.
      const f = ranked[i], full = (f.message || '').replace(/\bnull\b/g, 'not reported').replace(/\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/g, m => m.replace(/_/g, ' ')), joined = r.rest ? r.first + ' ' + r.rest : r.first;
      check(r.title === full && r.first.length > 0 && full.startsWith(r.first) && (r.first === full || /[.!?]$/.test(r.first)) && joined === full && r.restHidden && r.more === (r.rest ? 'more' : null) && !r.text.includes(f.code), `flag ${i} (${f.code}): first "${r.first}", rest "${r.rest.slice(0, 40)}", more ${r.more}`);
    });
    const withRest = await page.locator('#flags .status button').count();
    if (withRest) {
      if (warnings.length) {
        await page.locator('#qc-open').click();
        check(await page.locator('#flags-box').getAttribute('open') !== null && await page.locator('#flags-title').evaluate(el => el === document.activeElement), 'QC flag link opens and focuses the flags');
      } else {
        await openDrawer(page, 'Notes & help');
        await page.locator('#flags-box > summary').click();
      }
      const b = page.locator('#flags .status button').first();
      await b.click();
      check(await page.locator('#flags .status .msg-more').first().isVisible() && (await b.textContent()) === 'less' && (await b.getAttribute('aria-expanded')) === 'true', '"more" does not show the rest of the flag message');
      await b.click();
      check(await page.locator('#flags .status .msg-more').first().isHidden(), '"less" does not fold the flag message');
      await page.locator('#flags-box > summary').click();
    }
    if (warnings.length) check((await page.locator('#qc-open').textContent()) === plural(data.report.source_flags.length, 'tracking check'), `the checks link reads "${await page.locator('#qc-open').textContent()}"`);
    const more = ranked.length > 5 ? `+${ranked.length - 5} more in the exported report.` : null;
    check(await page.locator('#flags .more').count() === (more ? 1 : 0) && (!more || (await page.locator('#flags .more').textContent()) === more), 'the flag list does not count the flags it leaves out');
    const all = await page.locator('main').textContent();
    check(!/sha256|source_result_id|mtrack\.regions\.v1|\{\s*"/.test(all) && !data.report.source_flags.some(f => all.includes(f.code)), 'a digest, schema name, raw record or flag code is on the page');
  }
  // The selected region shows the median, n, trust word and counts with the map.
  // The whole-field line belongs in the drawer above the growth table.
  await openDrawer(page);
  if (ST) check(await page.locator('#qc-text b').textContent() === 'Whole field' && await page.locator('#qc-status').evaluate(e => !!(e.compareDocumentPosition(document.getElementById('growth-by-region')) & Node.DOCUMENT_POSITION_FOLLOWING)), 'the whole-field line labels its scope above the growth table');
  await closeDrawer(page);
  const withMedian = data.report.regions.filter(x => x.growth_rate_um_min && x.growth_rate_um_min.median !== null && x.growth_rate_um_min.median !== undefined);
  if (data.title === DEMO_TITLE) check(withMedian.length >= 2 && new Set(withMedian.map(x => x.growth_rate_um_min.n < 5)).size === 2, 'the demo needs a region with fewer than five segments and one with five or more');
  if (calibrated && growthShown) {
    for (const r of withMedian) {
      await selectRegion(page, r.name);
      const g = r.growth_rate_um_min;
      const seen = await page.evaluate(() => {
        // A missing element is a failed check below, not an exception here.
        const el = id => document.getElementById(id), top = id => el(id) ? el(id).getBoundingClientRect().top : NaN;
        const style = id => { if (!el(id)) return ''; const s = getComputedStyle(el(id)); return s.fontSize + '/' + s.fontWeight; };
        const shown = id => !!el(id) && !el(id).hidden && el(id).getClientRects().length > 0;
        return {rate: top('growth-rate'), points: top('point-count'), nStyle: style('growth-n'), rateStyle: style('growth-rate'), nShown: shown('growth-n'), nText: el('growth-n-pair')?.textContent, few: shown('growth-few'), trust: shown('growth-trust') ? el('growth-trust').textContent : null};
      });
      check(seen.nShown && seen.nText === `from ${plural(g.n, 'growth segment')}`, `${r.name}: the headline count reads "${seen.nText}"`);
      check(seen.nStyle === '15px/400' && seen.rateStyle !== seen.nStyle, `${r.name}: n is set in ${seen.nStyle}, the median in ${seen.rateStyle}`);
      check(seen.few === (g.n < 5), `${r.name}: "few segments" is ${seen.few ? 'shown' : 'missing'} for n = ${g.n}`);
      check(ST ? seen.trust === ST.status.replaceAll('_', ' ') : seen.trust === null, `${r.name}: the trust word is ${JSON.stringify(seen.trust)}`);
      check(seen.rate < seen.points, `${r.name}: the growth rate (${Math.round(seen.rate)} px) is not above the counts (${Math.round(seen.points)} px)`);
      if (ST) check(await page.locator('#qc-status').isHidden() && await page.locator('#growth-trust').isVisible(), `${r.name}: the regional status stays with its rate when the drawer is closed`);
    }
    await selectRegion(page, 'All regions');
    check(await page.locator('#growth-n-pair').isHidden() && await page.locator('#growth-few').isHidden() && await page.locator('#growth-trust').isHidden(), 'All regions shows a region-sized n, trust word or few-segments mark');
    if (withMedian.length) {
      const phone = await browser.newPage({viewport: {width: 420, height: 844}, locale: 'en-US'});
      await phone.goto(pathToFileURL(resolve(target)).href);
      await phone.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
      await selectRegion(phone, withMedian[0].name);
      const geo = await phone.evaluate(() => {
        const box = id => { const e = document.getElementById(id); return e ? e.getBoundingClientRect() : {bottom: NaN, top: NaN}; };
        return {rateBottom: box('growth-rate').bottom, rateTop: box('growth-rate').top, nBottom: box('growth-n').bottom, stageBottom: document.querySelector('.stage').getBoundingClientRect().bottom, fold: innerHeight, overflow: document.documentElement.scrollWidth > innerWidth, pickerBottom: box('filters').bottom};
      });
      check(geo.rateBottom <= geo.fold && geo.nBottom <= geo.fold, `420 px: the growth rate and n are below the fold (${Math.round(geo.rateBottom)} px of ${geo.fold})`);
      check(geo.pickerBottom < geo.stageBottom && geo.stageBottom < geo.rateTop && await phone.locator('#growth-trust').isVisible() === Boolean(ST), '420 px: the selected rate and its status follow the map');
      check(!geo.overflow, '420 px: the page overflows horizontally');
      await phone.close();
    }
  }
  // Presentation rules shared by every mtrack page: no text under 13 px, and
  // the theme button flips the document between the light and dark tokens.
  await openDrawer(page, 'Notes & help');
  const small = await page.evaluate(() => [...document.querySelectorAll('body *')]
    .filter(e => e.getClientRects().length && [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
    .filter(e => parseFloat(getComputedStyle(e).fontSize) < 13).map(e => e.id || e.className || e.tagName));
  check(small.length === 0, `text under 13 px: ${small.join(', ')}`);
  const oldLabels = /Context projection|\bProvenance\b|source QC applied|Raw median|stable · crossing · mixed|Observed points|\b1 ending\b/;
  check(!oldLabels.test(await page.locator('main').textContent()), 'developer wording remains in the region page');
  const themeBefore = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  const outline = locator => locator.evaluate(el => {
    const s = getComputedStyle(el);
    return {style: s.outlineStyle, color: s.outlineColor, ink: getComputedStyle(document.body).color};
  });
  await layerButton(page).click();
  check((await outline(layerButton(page))).style === 'none', 'a pointer click on Layers has no outline');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Escape');
  const lightFocus = await outline(layerButton(page));
  check(lightFocus.style === 'solid' && lightFocus.color === lightFocus.ink, `light Layers focus after Escape is ${JSON.stringify(lightFocus)}`);
  await layerButton(page).click();
  await page.locator('#theme').click();
  check(await page.evaluate(() => getComputedStyle(document.body).backgroundColor) !== themeBefore, 'theme button switches the page theme');
  await page.keyboard.press('Escape');
  const darkFocus = await outline(layerButton(page));
  check(darkFocus.style === 'solid' && darkFocus.color === darkFocus.ink, `dark Layers focus after Escape is ${JSON.stringify(darkFocus)}`);
  await page.locator('#drawer-toggle').click();
  await page.locator('#drawer-toggle').click();
  await page.keyboard.press('Escape');
  const detailsFocus = await outline(page.locator('#drawer-toggle'));
  check(detailsFocus.style === 'solid' && detailsFocus.color === detailsFocus.ink, `dark Details focus after Escape is ${JSON.stringify(detailsFocus)}`);
  await layerButton(page).click();
  await page.locator('#theme').click();
  await layerButton(page).click();
  // Print uses the light palette whatever the screen theme.
  const lightInk = await page.evaluate(() => getComputedStyle(document.getElementById('title')).color);
  for (const theme of ['dark', 'auto']) {
    await page.evaluate(t => document.documentElement.setAttribute('data-theme', t), theme);
    await page.emulateMedia({media: 'print', colorScheme: 'dark'});
    const printInk = await page.evaluate(() => getComputedStyle(document.getElementById('title')).color);
    await page.emulateMedia({media: 'screen', colorScheme: 'light'});
    check(printInk === lightInk, `${theme}-theme print title colour ${printInk} != light ${lightInk}`);
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'));
  check(await page.locator('#export-state').textContent() === '', 'export status shows before any export');
  check(await page.locator('#file-menu #download').textContent() === 'Save report' && await page.locator('#download').isHidden(), 'Save report belongs to the closed File menu');
  const download = await saveReport(page);
  await download.saveAs(resolve(out, 'exported.regions.json'));
  const saved = JSON.parse(await readFile(resolve(out, 'exported.regions.json'), 'utf8'));
  check(saved.report_id === data.report.report_id, 'export preserves scientific report identity');
  check(JSON.stringify(saved) === JSON.stringify(data.report) && !('source_growth_trust' in saved), 'the exported report is not exactly the embedded mtrack.regions.v1 report');
  // The file is named after the movie (or the page title when the movie has
  // no file name), and the page reports its download request.
  const slug = t => String(t || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);
  const stem = String(data.report.source.filename || '').replace(/\.[A-Za-z0-9]{1,5}$/, '').replace(/\.ome$/i, '').replace(/[^\w.-]+/g, '_').replace(/^[._-]+/, '') || slug(data.title) || 'mtrack';
  check(download.suggestedFilename() === `${stem}.regions.json` && download.suggestedFilename() !== 'mtrack.regions.json', `region report saved as "${download.suggestedFilename()}", want "${stem}.regions.json"`);
  check(await page.locator('#export-state').textContent() === 'Download requested.' && await page.locator('#export-state').isVisible(), `export status "${await page.locator('#export-state').textContent()}"`);
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await fileButton(page).click();
  await page.getByRole('button', {name: 'Copy report', exact: true}).click();
  await page.waitForFunction(() => document.getElementById('export-state').textContent === 'Report copied.');
  check(await page.evaluate(() => navigator.clipboard.readText()) === await readFile(resolve(out, 'exported.regions.json'), 'utf8'), 'Copy report preserves the download bytes');
  if (first) await selectRegion(page, first.name);
  await fileButton(page).click();
  await page.getByRole('button', {name: 'Copy for chat', exact: true}).click();
  await page.waitForFunction(() => document.getElementById('export-state').textContent === 'Copied. Paste it into the chat.');
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const chat = copied.match(/^Help me interpret these region measurements\.\n\n```text\nFor the assistant\n([\s\S]+)\n```$/);
  check(chat && JSON.parse(chat[1]).report_id === data.report.report_id && JSON.parse(chat[1]).region === (first?.name ?? 'Whole field'), 'Copy for chat includes the selected region and report in the viewer format');
  await page.locator('#scrubber').fill(String(Math.floor(data.shape[0] / 2)));
  await page.screenshot({path: resolve(out, 'desktop.png'), fullPage: true});
  // 650 px is roughly the Claude Science artifact panel; 390 px a phone.
  for (const width of [650, 390]) {
    await page.setViewportSize({width, height: 844});
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${width}px layout has no horizontal overflow`);
  }
  await page.screenshot({path: resolve(out, 'mobile.png'), fullPage: true});
  // The same page with two stable tracks of one region marked rejected, as
  // regions.py writes them: they stay stable but leave measurement_track_ids.
  const html = await readFile(resolve(target), 'utf8');
  const tag = /(<script id="mtrack-region-data" type="application\/json">)([\s\S]*?)(<\/script>)/;
  // The simulated demo omits disappearance. Render the same page with a
  // display fixture that exercises every status and both table heading modes.
  if (data.title === DEMO_TITLE) {
    const statuses = ['usable', 'usable_with_caveats', 'withheld', 'not_measured'];
    const words = ['usable', 'usable with caveats', 'withheld', 'not measured'];
    assert.equal(data.report.regions.length, statuses.length);
    for (const uniform of [false, true]) {
      const v = structuredClone(data);
      const rows = v.report.regions.map(({region_id, name}, i) => ({
        region_id, name, status: uniform ? statuses[1] : statuses[i],
        rate_per_min: uniform || i < 2 ? 2.5 + i : null, endings: i + 1,
      }));
      v.disappearance = {regions: rows, qualifying_detections: 3,
        whole_field: {status: statuses[1], rate_per_min: 4.5, endings: 10}};
      const variantPath = resolve(out, uniform ? 'disappearance-uniform.html' : 'disappearance-mixed.html');
      await writeFile(variantPath, html.replace(tag, (_, open, _body, close) => open + JSON.stringify(v).replace(/</g, '\\u003c') + close));
      const dp = await browser.newPage({viewport: {width: 604, height: 429}, locale: 'en-US'});
      dp.on('pageerror', error => errors.push(error.message));
      dp.on('request', request => {if (/^https?:/.test(request.url())) remote.push(request.url());});
      await dp.goto(pathToFileURL(variantPath).href);
      await dp.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
      check(await dp.locator('#dis-label').textContent() === 'Comet disappearance · whole field'
        && await dp.locator('#dis-rate').textContent() === '4.5'
        && await dp.locator('#dis-trust').textContent() === words[1],
      'the all-regions disappearance headline names the whole field and its status');
      if (!uniform) await checkPanel(dp, 604, 429, data.report.regions[1]);
      for (const [i, row] of rows.entries()) {
        await selectRegion(dp, row.name);
        check(await dp.locator('#dis-label').textContent() === 'Comet disappearance'
          && await dp.locator('#dis-trust').textContent() === words[uniform ? 1 : i], `${row.name}: the disappearance headline lost its status`);
        check(await dp.locator('#dis-value').isVisible() === (row.rate_per_min !== null)
          && await dp.locator('#dis-rate').textContent() === (row.rate_per_min === null ? '' : fmtRate(row.rate_per_min))
          && await dp.locator('#dis-unit').textContent() === (row.rate_per_min === null ? '' : 'per min of growth')
          && await dp.locator('#dis-endings').textContent() === `from ${plural(row.endings, 'vanished comet')}`,
        `${row.name}: disappearance rate, unit or count differs from its record`);
      }
      await openDrawer(dp);
      check(await dp.locator('#dis-regions tr').count() === rows.length + 1
        && await dp.locator('#dis-status-col').isVisible() !== uniform
        && await dp.locator('#dis-title').textContent() === (uniform ? 'Comet disappearance · usable with caveats' : 'Comet disappearance'),
      'the disappearance table lost rows or its shared status heading');
      check((await dp.locator('#dis-regions tr.picked td.name').textContent()).trim() === rows.at(-1).name, 'the disappearance table highlights the selected region');
      if (!uniform) check((await dp.locator('#dis-regions td.st').allTextContents()).join('|') === [...words, words[1]].join('|'), 'the same disappearance status wording appears in the cards and the table');
      await dp.locator('#dis-regions tr').first().locator('td.rate').click();
      check(await dp.locator('#region-name').textContent() === rows[0].name && await dp.locator('#growth-regions tr.picked button').textContent() === rows[0].name, 'clicking a disappearance row selects its region in both tables and the map');
      await dp.locator('#dis-regions tr').last().getByRole('button', {name: 'whole field'}).click();
      check(await dp.locator('#region-name').textContent() === 'All regions', 'the whole-field row returns to all regions');
      await dp.close();
    }
    const withheld = structuredClone(data);
    const reason = 'Comet disappearance rate withheld for this movie: only 1 ending.';
    withheld.disappearance = {regions: [], first_line: reason, qualifying_detections: 3,
      whole_field: {status: 'withheld', rate_per_min: null, endings: 1}};
    const withheldPath = resolve(out, 'disappearance-withheld.html');
    await writeFile(withheldPath, html.replace(tag, (_, open, _body, close) => open + JSON.stringify(withheld).replace(/</g, '\\u003c') + close));
    const wp = await browser.newPage({viewport: {width: 660, height: 725}, locale: 'en-US'});
    wp.on('pageerror', error => errors.push(error.message));
    wp.on('request', request => {if (/^https?:/.test(request.url())) remote.push(request.url());});
    await wp.goto(pathToFileURL(withheldPath).href);
    await wp.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
    await openDrawer(wp);
    check(await wp.locator('#answer').textContent() === reason.replace('1 ending', '1 vanished comet')
      && await wp.locator('#dis-trust').textContent() === 'withheld', 'the low-count reason says vanished comet and keeps the withheld status');
    await wp.close();
  }
  const variant = JSON.parse(html.match(tag)[2]);
  const victim = variant.report.regions.find(r => r.measurement_track_ids.length >= 2);
  if (victim) {
    const gone = victim.measurement_track_ids.slice(0, 2), wantMeasured = victim.measurement_track_ids.length - 2;
    for (const t of variant.report.tracks) if (gone.includes(t.track_id)) t.source_track_status = 'rejected';
    victim.measurement_track_ids = victim.measurement_track_ids.filter(t => !gone.includes(t));
    const variantPath = resolve(out, 'rejected-tracks.html');
    await writeFile(variantPath, html.replace(tag, (_, open, _body, close) => open + JSON.stringify(variant).replace(/</g, '\\u003c') + close));
    const rejectedPage = await browser.newPage({viewport: {width: 1440, height: 1080}, locale: 'en-US'});
    rejectedPage.on('pageerror', error => errors.push(error.message));
    await rejectedPage.goto(pathToFileURL(variantPath).href);
    await rejectedPage.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
    await checkCounts(rejectedPage, variant, 'rejected-track copy');
    await selectRegion(rejectedPage, victim.name);
    check(await rejectedPage.locator('#stable-count').textContent() === fmt(wantMeasured), `rejected tracks counted in ${victim.name}: ${await rejectedPage.locator('#stable-count').textContent()} != ${wantMeasured}`);
    await rejectedPage.close();
  }
  // Copies with the source growth-rate status set to each value and removed
  // (a result written before qc.trust). The banner states the status and
  // line, or keeps the older flag-count sentence; a withheld or unmeasured
  // status shows no regional median, and the export stays the same report.
  const LINES = {
    usable: 'Growth rate usable: median 13.03 µm/min (IQR 9.90–14.97), 22 segments from 22 tracks.',
    usable_with_caveats: 'Growth rate usable with caveats: median 13.03 µm/min; few tracks were kept for reliable statistics.',
    withheld: 'Growth rate withheld: steps pile up at the 5.00 px linking distance (95th percentile at 87%, bound 80%); re-run with ≥ 7.5 px.',
    not_measured: 'Growth rate not measured: no track was long enough to fit a growth segment.',
    // A qc.trust block of the wrong shape (mtrack.gallery.read_trust_block);
    // its line holds markup, which must render as text.
    unreadable: 'Status unreadable: this result\'s trust status cannot be read (<b id="mtrack-markup-probe">bold</b><img src=x onerror="window.__mtrackMarkup=1">), so the page prints no growth rate.',
  };
  const TONE = {usable: 'ok', usable_with_caveats: 'warn', withheld: 'bad', not_measured: null, unreadable: 'warn'};
  const grownAny = data.report.regions.filter(r => r.growth_rate_um_min && r.growth_rate_um_min.median !== null);
  // 'calibration' is a withheld status whose blocking reason names the
  // calibration: path speeds must then be in px/frame.
  for (const variant of [...Object.keys(LINES), 'calibration', null]) {
    const status = variant === 'calibration' ? 'withheld' : variant;
    const v = JSON.parse(html.match(tag)[2]);
    // path_speed_shown as regions.source_growth_trust writes it: false beside a rate
    // withheld for more than its calibration, or an unreadable block.
    const speedShown = variant === 'calibration' || (status !== 'withheld' && status !== 'unreadable');
    if (status) v.source_growth_trust = {status, line: LINES[status], median: 13.03,
      calibration_blocked: variant === 'calibration', path_speed_shown: speedShown};
    else delete v.source_growth_trust;
    const name = variant ?? 'no-trust';
    const vPath = resolve(out, `source-${name}.html`);
    await writeFile(vPath, html.replace(tag, (_, open, _body, close) => open + JSON.stringify(v).replace(/</g, '\\u003c') + close));
    const vp = await browser.newPage({viewport: {width: 1280, height: 1000}, locale: 'en-US'});
    vp.on('pageerror', error => errors.push(error.message));
    await vp.goto(pathToFileURL(vPath).href);
    await vp.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
    await openDrawer(vp);
    const visible = await vp.locator('#qc-status').isVisible(), banner = await vp.locator('#qc-text').textContent();
    const cls = await vp.locator('#qc-status').getAttribute('class');
    // A usable line is split into status, numbers and caveat; any other line is shown as written.
    const BANNER = {usable: 'Whole field: usable. Median 13.0 µm/min, IQR 9.9–15.0, 22 segments in 22 tracks.',
                    usable_with_caveats: 'Whole field: usable with caveats. Median 13.0 µm/min. Few tracks were kept for reliable statistics.',
                    withheld: 'Whole field: growth rate withheld. Steps pile up at the 5.00 px linking distance (95th percentile at 87%, bound 80%); re-run with ≥ 7.5 px.',
                    not_measured: 'Whole field: growth rate not measured. No track was long enough to fit a growth segment.'};
    if (status) {
      check(visible && banner === (BANNER[status] || `Whole field · ${LINES[status].replace(/^Status unreadable/, 'status unreadable')}`) && await vp.locator('#qc-status').getAttribute('title') === LINES[status], `source ${name}: banner reads "${banner}"`);
      check(TONE[status] ? cls.split(' ').includes(TONE[status]) : !/\b(ok|warn|bad)\b/.test(cls), `source ${name}: banner tone "${cls}"`);
    } else {
      const want = warnings.length ? `Exploratory: the tracking run has ${plural(warnings.length, 'warning')}.` : null;
      check(want ? visible && banner === want : !visible, `source ${name}: the older banner reads "${visible ? banner : '(hidden)'}", want "${want ?? '(hidden)'}"`);
    }
    const injected = await vp.evaluate(() => ({found: !!document.getElementById('mtrack-markup-probe'), ran: window.__mtrackMarkup !== undefined}));
    check(!injected.found && !injected.ran, `source ${name}: markup in the source line became an element`);
    const shown = !status || status === 'usable' || status === 'usable_with_caveats';
    const word = status === 'not_measured' ? 'not measured' : status === 'unreadable' ? 'status unreadable' : 'withheld';
    await selectRegion(vp, 'All regions');
    const whole = await vp.locator('#whole-growth-rate').textContent();
    check(whole === (status && shown && calibrated ? '13.0' : ''), `source ${name}: whole-field median "${whole}" disagrees with its trust and calibration`);
    const rows = await vp.locator('#growth-regions tr').evaluateAll(trs => trs.map(tr => [...tr.cells].map(c => c.textContent.replace(/\s+/g, ' ').trim())));
    check(rows.length === data.report.regions.length, `source ${name}: All regions lists ${rows.length} regions`);
    if (shown) check(grownAny.every(r => rows.some(row => row[0] === r.name && row[1] === (calibrated ? fmtRate(r.growth_rate_um_min.median) : 'withheld'))), `source ${name}: the regional medians are missing: ${JSON.stringify(rows)}`);
    else check(rows.every(row => row.length === 2 && row[1] === word), `source ${name}: All regions still prints a median: ${JSON.stringify(rows)}`);
    if (grownAny.length) {
      await selectRegion(vp, grownAny[0].name);
      const rate = await vp.locator('#growth-rate').textContent(), unit = await vp.locator('#growth-unit').textContent();
      if (shown && calibrated) check(rate === fmtRate(grownAny[0].growth_rate_um_min.median) && unit === 'µm/min', `source ${name}: ${grownAny[0].name} median "${rate} ${unit}"`);
      else if (!shown) check(rate === word && unit === '' && /no regional median is shown/.test(await vp.locator('#growth-count').textContent()), `source ${name}: ${grownAny[0].name} shows "${rate} ${unit}"`);
      // Path speed: px/frame when the calibration is rejected, and named as
      // not the growth rate whenever the growth rate is not shown.
      const note = await vp.locator('#metric-note').textContent();
      if (calibrated && status && !speedShown) {
        check(!/Path speed|[\d.] µm\/min|px\/frame/.test(note), `source ${name}: a path-speed median beside a ${status} source rate: ${note}`);
      } else if (calibrated && /Path speed/.test(note)) {
        if (variant === 'calibration') check(/Path speed [\d.,]+ px\/frame|Path speed unavailable/.test(note) && !/[\d.] µm\/min/.test(note), `source ${name}: path speed is not in px/frame: ${note}`);
        else check(/[\d.] µm\/min|unavailable/.test(note), `source ${name}: path speed lost its µm/min: ${note}`);
        check(shown === !/Path speed measures distance along a track/.test(note), `source ${name}: the path-speed note and the growth status disagree: ${note}`);
      } else check(!calibrated, `source ${name}: no path speed in the region note, so its unit went unchecked`);
    } else check(data.title !== DEMO_TITLE, 'the demo has no region with a growth median');
    await openDrawer(vp, 'Notes & help');
    const vDown = await saveReport(vp);
    const vFile = resolve(out, `source-${name}.regions.json`);
    await vDown.saveAs(vFile);
    check(await readFile(vFile, 'utf8') === JSON.stringify(data.report, null, 2) + '\n', `source ${name}: the exported report changed`);
    await vp.close();
  }
  // A movie much larger than the pane: the same page with every label image
  // scaled up (nearest neighbour) to at least 1536 px and shifted so the first
  // region is cut in half by the image's left edge. Region outlines must stay
  // visible on screen at 390 px, at device pixel ratio 1 and 2, including along
  // the image edge, and must still leave most of the movie untinted.
  if (data.report.regions.length) {
    const f = Math.max(2, Math.ceil(1536 / Math.max(data.shape[1], data.shape[2])));
    const big = JSON.parse(html.match(tag)[2]);
    big.label_images = await page.evaluate(async ({urls, f}) => {
      const first = await new Promise((ok, no) => {const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = urls[0];});
      const g0 = Object.assign(document.createElement('canvas'), {width: first.naturalWidth, height: first.naturalHeight}).getContext('2d');
      g0.drawImage(first, 0, 0); const px = g0.getImageData(0, 0, first.naturalWidth, first.naturalHeight).data;
      let x0 = Infinity, x1 = -Infinity;
      for (let i = 0; i < px.length; i += 4) if (px[i] + (px[i + 1] << 8) + (px[i + 2] << 16) === 1) {const x = (i / 4) % first.naturalWidth; x0 = Math.min(x0, x); x1 = Math.max(x1, x);}
      const shift = Number.isFinite(x0) ? Math.floor((x0 + x1) / 2) : 0;
      return Promise.all(urls.map(async url => {
        const img = await new Promise((ok, no) => {const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url;});
        const c = Object.assign(document.createElement('canvas'), {width: img.naturalWidth * f, height: img.naturalHeight * f}), g = c.getContext('2d');
        g.imageSmoothingEnabled = false; g.fillStyle = '#000'; g.fillRect(0, 0, c.width, c.height);
        g.drawImage(img, -shift * f, 0, img.naturalWidth * f, img.naturalHeight * f); return c.toDataURL('image/png');}));
    }, {urls: big.label_images, f});
    big.shape = [big.shape[0], big.shape[1] * f, big.shape[2] * f];
    // Display frames grow to the viewer's 768 px cap, as region_viewer.py writes
    // them for a large movie, so the canvas is wider than a 390 px pane.
    big.frames = await page.evaluate(async urls => Promise.all(urls.map(async url => {
      const img = await new Promise((ok, no) => {const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url;});
      const s = 768 / Math.max(img.naturalWidth, img.naturalHeight);
      const c = Object.assign(document.createElement('canvas'), {width: Math.round(img.naturalWidth * s), height: Math.round(img.naturalHeight * s)});
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height); return c.toDataURL('image/jpeg', 0.9);})), big.frames);
    const bigPath = resolve(out, 'large-movie.html');
    await writeFile(bigPath, html.replace(tag, (_, open, _body, close) => open + JSON.stringify(big).replace(/</g, '\\u003c') + close));
    for (const [width, dpr, scheme] of [[390, 1, 'light'], [390, 2, 'dark'], [1280, 1, 'dark'], [1280, 2, 'light']]) {
      const context = await browser.newContext({viewport: {width, height: 844}, deviceScaleFactor: dpr, colorScheme: scheme, locale: 'en-US'});
      const bp = await context.newPage();
      bp.on('pageerror', error => errors.push(error.message));
      await bp.goto(pathToFileURL(bigPath).href);
      await bp.waitForFunction(() => document.getElementById('load-state').dataset.state === 'ready');
      await selectRegion(bp, 'All regions');
      await layerButton(bp).click();
      await bp.locator('#tracks-toggle').uncheck();
      await layerButton(bp).click();
      const tag2 = `large movie ${big.shape[2]} px at ${width} px, dpr ${dpr}, ${scheme}`;
      const on = (await bp.locator('#microscopy').screenshot()).toString('base64');
      await layerButton(bp).click();
      await bp.locator('#masks-toggle').uncheck();
      await layerButton(bp).click();
      const off = (await bp.locator('#microscopy').screenshot()).toString('base64');
      await layerButton(bp).click();
      await bp.locator('#masks-toggle').check();
      await layerButton(bp).click();
      // Mean |dRGB| (0 to 765), masks on against off, over the screen pixels whose
      // source block, widened by one source pixel, holds both a region and its
      // boundary; and along the image edge, away from the rounded corners.
      const rings = await bp.evaluate(async ({on, off}) => {
        const D = JSON.parse(document.getElementById('mtrack-region-data').textContent), H = D.shape[1], W = D.shape[2];
        const read = async (src, w, h) => {const i = new Image(); await new Promise((ok, no) => {i.onload = ok; i.onerror = no; i.src = src;});
          const g = Object.assign(document.createElement('canvas'), {width: w || i.naturalWidth, height: h || i.naturalHeight}).getContext('2d', {willReadFrequently: true});
          g.drawImage(i, 0, 0); return {w: g.canvas.width, h: g.canvas.height, d: g.getImageData(0, 0, g.canvas.width, g.canvas.height).data};};
        const a = await read('data:image/png;base64,' + on), b = await read('data:image/png;base64,' + off), lab = await read(D.label_images[0], W, H);
        const idx = new Uint32Array(W * H); for (let i = 0; i < idx.length; i++) idx[i] = lab.d[i * 4] + (lab.d[i * 4 + 1] << 8) + (lab.d[i * 4 + 2] << 16);
        const res = D.region_ids.map(() => ({edge: [0, 0], border: [0, 0]}));
        for (let py = 0; py < a.h; py++) for (let px = 0; px < a.w; px++) {
          const x0 = Math.max(0, Math.floor(px * W / a.w) - 1), x1 = Math.min(W - 1, Math.floor((px + 1) * W / a.w)), y0 = Math.max(0, Math.floor(py * H / a.h) - 1), y1 = Math.min(H - 1, Math.floor((py + 1) * H / a.h));
          const seen = new Set(); for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) seen.add(idx[y * W + x]);
          const o = (py * a.w + px) * 4, d = Math.abs(a.d[o] - b.d[o]) + Math.abs(a.d[o + 1] - b.d[o + 1]) + Math.abs(a.d[o + 2] - b.d[o + 2]);
          const corner = 16 * devicePixelRatio, inside = (px > corner && px < a.w - corner) || (py > corner && py < a.h - corner);
          const atBorder = inside && (px === 1 || py === 1 || px === a.w - 2 || py === a.h - 2);
          for (const v of seen) if (v >= 1 && v <= res.length) {
            if (seen.size > 1) {res[v - 1].edge[0] += d; res[v - 1].edge[1]++;}
            else if (atBorder) {res[v - 1].border[0] += d; res[v - 1].border[1]++;}}
        }
        return res.map((r, i) => ({id: D.region_ids[i], edge: r.edge[1] ? r.edge[0] / r.edge[1] : null, border: r.border[1] ? r.border[0] / r.border[1] : null}));
      }, {on, off});
      const tinted = await bp.locator('#microscopy').evaluate(c => {
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0;
        for (let i = 0; i < d.length; i += 4) if (Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) > 12) n++;
        return n / (d.length / 4);});
      console.log(`${tag2}: outline |dRGB| ${rings.map(r => `${r.id}:${r.edge === null ? '-' : r.edge.toFixed(0)}/${r.border === null ? '-' : r.border.toFixed(0)}`).join(' ')}; tinted ${(tinted * 100).toFixed(1)}%`);
      await bp.screenshot({path: resolve(out, `large-movie-${width}-dpr${dpr}-${scheme}.png`)});
      for (const r of rings) if (r.edge !== null) check(r.edge >= 150, `${tag2}: region ${r.id} outline mean |dRGB| ${r.edge.toFixed(0)} < 150 (barely visible)`);
      // The first region is cut by the image edge along half its height; others may
      // touch it at a tip narrower than one canvas pixel, so only the cut is checked.
      check(rings[0].border !== null && rings[0].border >= 150, `${tag2}: region ${rings[0].id} outline along the image edge mean |dRGB| ${rings[0].border === null ? 'none' : rings[0].border.toFixed(0)} < 150`);
      check(tinted < 0.2, `${tag2}: mask layer tints ${(tinted * 100).toFixed(1)}% of the movie`);
      await context.close();
    }
  }
  check(errors.length === 0, `browser errors: ${errors.join('; ')}`);
  check(remote.length === 0, `unexpected network requests: ${remote.join('; ')}`);
  // The check total must not fall on the demo page: a data guard that stops
  // matching (no calibrated region, no growth) skips its block and prints PASS.
  // DEMO_TITLE and DEMO_MIN_CHECKS are at the top.
  const regionData = await page.locator('#mtrack-region-data').textContent().then(JSON.parse);
  if (regionData.title === DEMO_TITLE) assert.ok(checks >= DEMO_MIN_CHECKS, `only ${checks} checks ran on the demo; it needs at least ${DEMO_MIN_CHECKS}, so a block was skipped`);
  console.log(`${checks} region viewer browser checks passed; zero browser errors; zero network requests.`);
  console.log(`Screenshots and exported report: ${out}`);
} finally {
  await browser.close();
}

#!/usr/bin/env node
// Headless browser smoke test for the emitted viewer.
//
// A string check over the HTML cannot catch the failure mode that matters most
// here: a single `</script>` inside a JavaScript string literal terminates the
// inlined script element, the page loads, the file looks fine to grep, and
// nothing runs. Only actually loading the page finds that. So this opens the
// artifact over `file://` — the way a scientist opens a downloaded result, and
// a stricter origin than http:// — and asserts the app really mounted.
//
// Playwright is resolved beside the caller first, then from MTRACK_PLAYWRIGHT,
// then from the connector's declared development dependency. A missing browser
// exits 3 unless --allow-skip explicitly accepts the gap.
//
// Usage:
//   node viewer/smoke.mjs [--allow-skip] [file.html ...]
//   node viewer/smoke.mjs --shots DIR file    (also save a screenshot per file)

import { existsSync, readFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import { dirname, resolve, basename } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { openTab, closeDrawer, openLayers, closePopover, openFile, fileRow, openSections, seek } from './lib/panel-drive-a.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

const argv = process.argv.slice(2);
let shotDir = null;
let allowSkip = false;
const files = [];
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--shots') { shotDir = resolve(argv[++i]); continue; }
  if (argv[i] === '--allow-skip') { allowSkip = true; continue; }
  files.push(resolve(argv[i]));
}
if (!files.length) files.push(resolve(REPO, 'examples/viewer-demo.html'));

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'viewer smoke',
    reason: playwright.reason,
    allowSkip,
    gap: 'the viewer was not loaded, so this is a coverage gap, not a pass.',
  });
}
process.stdout.write(`viewer smoke: browser from ${playwright.from}\n`);
const { chromium } = playwright.module;

/** Everything the page must satisfy. Each returns null when it passes. */
function checkResult(r) {
  const problems = [];
  if (r.pageErrors.length) problems.push('page errors: ' + r.pageErrors.join(' | '));
  if (r.consoleErrors.length) problems.push('console errors: ' + r.consoleErrors.join(' | '));
  if (r.external.length) problems.push('non-file:// requests: ' + r.external.join(', '));
  if (r.fatal) problems.push('rendered the fatal error panel: ' + r.fatalText);
  if (!r.canvases) problems.push('no canvas rendered — the app did not mount');
  if (!r.painted) problems.push('the movie canvas is blank (never painted)');
  if (!r.controls) problems.push('no controls rendered');
  if (r.horizontalOverflow) problems.push('page scrolls horizontally at ' + r.width + 'px');
  // Provenance, not appearance. When the document omits a statistic the viewer
  // fills it in from the track's own points, and an unmarked derived value is
  // indistinguishable from a measured one in the table — the surface people
  // actually scan and sort. Silent on artifacts that carry every statistic, so
  // it guards the case without constraining the ordinary one.
  if (r.derivedTracks === -1) {
    problems.push('could not read the inlined bundle to check derived-value marking');
  } else if (r.derivedTracks > 0 && !r.markedHeaders) {
    problems.push(
      r.derivedTracks + ' track(s) have statistics the viewer must derive, but no table '
      + 'column is marked as containing derived values — a derived number is being '
      + 'presented as a measured one',
    );
  } else if (r.derivedTracks > 0 && !r.markedCells) {
    problems.push(
      r.derivedTracks + ' track(s) have derived statistics and a column is marked, but no '
      + 'rendered cell carries the mark',
    );
  } else if (r.derivedTracks === 0 && r.markedHeaders) {
    problems.push('a column claims to contain derived values but the document carries every statistic');
  }
  if (Array.isArray(r.expectedDerivedHeaders)) {
    const marked = new Set(r.markedDerivedHeaders);
    // Each derived column is matched by the head it shows. The speed column is
    // labelled for what it holds: "path speed", or "raw path speed" when QC
    // issued a path-speed receipt. Expecting the literal "speed" failed every
    // uncalibrated artifact while the column was correctly marked; the
    // committed demo is calibrated, so nothing had run this branch.
    const LABELS = {
      dur: ['duration'],
      displ: ['displacement'],
      path: ['path length'],
      straight: ['straightness'],
      speed: ['path speed', 'raw path speed'],
      dir: ['direction'],
    };
    const missing = r.expectedDerivedHeaders.filter((column) =>
      !(LABELS[column] || [column]).some((label) => marked.has(label)));
    if (missing.length) {
      problems.push(
        'the viewer derived values for these table columns but left them unmarked: '
        + missing.join(', '),
      );
    }
  }
  return problems;
}

async function probe(page) {
  return page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas.image');
    let painted = false;
    if (canvas) {
      // A canvas that was never drawn into is uniformly transparent black.
      const ctx = canvas.getContext('2d');
      const w = Math.min(canvas.width, 64);
      const h = Math.min(canvas.height, 64);
      if (ctx && w && h) {
        const data = ctx.getImageData(0, 0, w, h).data;
        for (let i = 3; i < data.length; i += 4) {
          if (data[i] !== 0) { painted = true; break; }
        }
      }
    }
    // How many tracks the viewer must fill in a statistic for, read from the
    // inlined bundle rather than from the table, so the expectation comes from
    // the data and not from the code under test.
    let derivedTracks = -1;
    let expectedDerivedHeaders = null;
    try {
      const raw = document.getElementById('mtrack-bundle');
      const doc = raw ? JSON.parse(raw.textContent || '{}') : {};
      const result = doc.result || doc;
      const tracks = result.tracks || [];
      const source = result.source || {};
      const qc = result.qc || {};
      const params = result.params || {};
      const flags = Array.isArray(qc.flags) ? qc.flags : [];
      const noCalibration = flags.some((flag) =>
        flag && typeof flag === 'object' && flag.code === 'no_calibration'
      );
      const knownAxis = (status) =>
        status === 'provided' || status === 'metadata' || status === 'user';
      const axisKnown = (sourceKey, qcKey) => {
        const sourceStatus = source[sourceKey];
        if (sourceStatus !== undefined && sourceStatus !== null) {
          return knownAxis(sourceStatus);
        }
        const qcStatus = qc[qcKey];
        if (qcStatus !== undefined && qcStatus !== null) return knownAxis(qcStatus);
        return source.calibration_source !== 'assumed' && !noCalibration;
      };
      const hasSpatial = axisKnown(
        'pixel_size_calibration_source',
        'pixel_size_calibration',
      );
      const hasTemporal = axisKnown(
        'frame_interval_calibration_source',
        'frame_interval_calibration',
      );
      const physical = hasSpatial && hasTemporal;
      const frameStride = params.viewer && Number.isInteger(params.viewer.frame_stride)
        ? params.viewer.frame_stride
        : 1;
      const frameInterval = hasTemporal ? Number(source.frame_interval_s) * frameStride : frameStride;
      const expected = new Set();
      derivedTracks = 0;
      for (const t of tracks) {
        const points = Array.isArray(t.points) ? t.points : [];
        const frames = points.map((point) => Number(point.frame));
        const missing = (key) => t[key] === null || t[key] === undefined;
        let derivedHere = false;
        const missingDuration = t.duration_s === null || t.duration_s === undefined;
        if (!hasTemporal || missingDuration) {
          expected.add('dur');
          derivedHere = true;
        }
        // The geometric fills need two points; a lone point derives nothing
        // beyond its zero-duration value.
        if (points.length >= 2) {
          let pathPx = 0;
          for (let i = 1; i < points.length; i++) {
            pathPx += Math.hypot(
              Number(points[i].y_px) - Number(points[i - 1].y_px),
              Number(points[i].x_px) - Number(points[i - 1].x_px),
            );
          }
          if (!hasSpatial || missing('displacement_um')) {
            expected.add('displ');
            derivedHere = true;
          }
          if (!hasSpatial || missing('path_length_um')) {
            expected.add('path');
            derivedHere = true;
          }
          if (missing('straightness') && pathPx > 0) {
            expected.add('straight');
            derivedHere = true;
          }
          const frameSpan = frames[frames.length - 1] - frames[0];
          const duration = hasTemporal && !missingDuration
            ? Number(t.duration_s)
            : frameSpan * frameInterval;
          if (duration > 0 && (!physical || missing('mean_speed_um_min'))) {
            expected.add('speed');
            derivedHere = true;
          }
          if (missing('direction_rad')) {
            expected.add('dir');
            derivedHere = true;
          }
        }
        if (derivedHere) derivedTracks++;
      }
      const displayOrder = ['dur', 'displ', 'path', 'straight', 'speed', 'dir'];
      expectedDerivedHeaders = displayOrder.filter((column) => expected.has(column));
    } catch {
      derivedTracks = -1;
      expectedDerivedHeaders = null;
    }

    const fatal = document.querySelector('.fatal');
    const markedDerivedHeaders = [...document.querySelectorAll('.th[role="columnheader"]')]
      .filter((header) => (header.querySelector('.dv-col')?.textContent || '').trim().length)
      .map((header) => (header.querySelector('.th-l span')?.textContent || '').trim());
    return {
      derivedTracks,
      expectedDerivedHeaders,
      markedDerivedHeaders,
      // Headers are not virtualised, so this is a whole-table fact rather than
      // a fact about whichever rows happen to be scrolled into view.
      markedHeaders: markedDerivedHeaders.length,
      markedCells: document.querySelectorAll('.tr .td.derived').length,
      canvases: document.querySelectorAll('canvas').length,
      controls: document.querySelectorAll('button, select, input').length,
      tracks: document.querySelectorAll('.tr').length,
      bodyTextChars: (document.body.textContent || '').length,
      fatal: !!fatal,
      fatalText: fatal ? (fatal.textContent || '').slice(0, 200) : '',
      painted,
      horizontalOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      width: document.documentElement.clientWidth,
      hasGlobal: !!(window.mtrackViewer && typeof window.mtrackViewer.mount === 'function'
        && typeof window.mtrackViewer.update === 'function'),
      // A disabled button (a File row with nothing to save, a blocked edit)
      // A disabled labelled button starts its accessible name with its visible
      // label, so a person can still identify the control by speaking its name.
      blockedLabels: [...document.querySelectorAll('button:disabled')].map((button) => ({
        label: (button.querySelector('.txt')?.textContent || '').trim(),
        name: button.getAttribute('aria-label') || '',
      })).filter((b) => b.label && b.name && !b.name.toLowerCase().startsWith(b.label.toLowerCase())),
    };
  });
}

/** A sandbox without allow-downloads cannot save a download. The viewer
 *  offers copy-out there and confirms the download in a top-level page. */
/** The track table's save, the first button of a row in the File menu.
 *  Matched by the row's own data attribute, not by its label, so a wording
 *  change cannot turn the checks that need it into skips. */
const TRACKS_SAVE = '.xrow[data-export="tracks"] > button:first-of-type';

/** Every file is a row of the title row's File menu, which opens over the
 *  image. Open it that way, so a click on a row is a click a reader could
 *  make. A page without that control fails here rather than skipping what
 *  follows. `scope` is a page or a frame. */
async function openExportMenu(scope) {
  if (!(await scope.$('.hdr button.file-btn'))) throw new Error('the title row has no File menu (.hdr button.file-btn)');
  await openFile(scope);
}

async function checkDownloadHonesty(context, file) {
  // Find enabled artifact actions by what they export. A view-only page disables them.
  const CSV = TRACKS_SAVE + ':not([disabled])';
  const url = pathToFileURL(file).href;
  const problems = [];

  async function probeHandoff(scope) {
    return scope.evaluate(() => {
      const panel = document.querySelector('.handoff');
      const text = document.querySelector('.handoff-text');
      const title = document.querySelector('.handoff-title');
      return {
        exists: !!panel,
        shown: !!panel && !panel.hidden,
        chars: text ? text.value.length : 0,
        title: title ? title.textContent || '' : '',
      };
    });
  }

  // ── sandboxed, downloads not permitted ────────────────────────────────
  {
    const page = await context.newPage();
    await page.setViewportSize({ width: 1280, height: 900 });
    let downloaded = false;
    page.on('download', () => { downloaded = true; });
    // Use a neutral wrapper served from a synthetic origin. The viewer itself
    // deliberately declares `frame-src 'none'`; turning that document into its
    // own iframe host would test the CSP blocking child frames, not Claude
    // Science framing the viewer. Routing also avoids browser-specific
    // about:blank → file:// navigation rules for sandboxed opaque origins.
    const framedUrl = 'https://mtrack.invalid/sandboxed-viewer.html';
    await page.route(framedUrl, route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: readFileSync(file, 'utf8'),
    }));
    await page.setContent(
      `<iframe sandbox="allow-scripts" src="${framedUrl}" style="width:1240px;height:860px;border:0"></iframe>`,
      { waitUntil: 'load' },
    );
    await page.waitForTimeout(1200);
    const frame = page.frames().find((f) => f !== page.mainFrame());
    if (!frame) {
      problems.push('sandboxed: the iframe never produced a frame');
    } else {
      // An opaque-origin standalone frame cannot use WebCrypto on Chromium, so
      // the viewer correctly mounts it view-only. Claude Science does not ask
      // that untrusted page to bless itself: the connector validates the
      // result, then passes this explicit capability across the bridge. Promote
      // the already-loaded fixture through the same seam before testing save
      // delivery; otherwise the selector disappears because exports are
      // intentionally disabled, not because the viewer failed to mount.
      let csvControl = await frame.$(CSV);
      if (!csvControl) {
        const promoted = await frame.evaluate((selector) => {
          const button = document.querySelector(selector);
          if (!button || !button.disabled || !window.mtrackViewer) return false;
          const data = document.getElementById('mtrack-bundle');
          const bundle = data ? JSON.parse(data.textContent || 'null') : null;
          window.mtrackViewer.update(bundle, null, { identityVerified: true });
          return true;
        }, TRACKS_SAVE);
        if (promoted) {
          await page.waitForTimeout(200);
          csvControl = await frame.$(CSV);
        }
      }
      if (!csvControl) {
        problems.push('sandboxed: the viewer did not expose CSV after the validated host remount');
      } else {
        await openExportMenu(frame);
        await frame.click(CSV);
        await page.waitForTimeout(600);
        const h = await probeHandoff(frame);
        if (downloaded) problems.push('sandboxed: a download arrived, so this case no longer tests anything');
        if (!h.exists) problems.push('sandboxed: no handoff panel in the DOM');
        else if (!h.shown) problems.push('sandboxed: the export claimed success and offered no way to recover the text');
        else if (!h.chars) problems.push('sandboxed: the handoff panel is empty');
        else if (/\bsaved\b/i.test(h.title)) problems.push('sandboxed: the handoff panel claims a save: ' + h.title);

        // The curation log is the export whose loss actually costs an afternoon,
        // and recovering *text* is only useful if the text is a loadable document.
        // So curate one track, export the log, and parse what comes back. The
        // log is a row of the File menu's "More" now, and editing is always
        // live: a picked track shows its edit controls, Verify is the key v.
        const firstTrack = await frame.$('.tr');
        if (!firstTrack) {
          // A zero-track result has nothing to curate, so there is no log to
          // recover; the control that would save one must say so by being off.
          const log = await fileRow(frame, 'curation');
          if (!(await log.save.isDisabled())) {
            problems.push('sandboxed: a zero-track result offered to save an empty curation log');
          }
        } else {
          await page.keyboard.press('Escape');            // the File menu out of the way
          await openTab(frame, 'tracks');
          await frame.click('.tr');                       // select the first track
          await page.waitForTimeout(200);
          const edits = await frame.$('.pick-box .pick-act');
          if (!edits || !(await edits.isVisible())) {
            problems.push('sandboxed: selecting a track did not show its edit controls');
          } else {
            await page.keyboard.press('v');               // Verify
            await page.waitForTimeout(100);
          }
          const log = await fileRow(frame, 'curation');
          if (!(await log.save.count())) problems.push('sandboxed: the File menu has no curation log row');
          else if (await log.save.isDisabled()) {
            problems.push('sandboxed: verifying a track did not enable the curation log Save');
          } else {
            // The first Save asks for the curator's name, once, in the menu;
            // a second Save (the name may stay empty) writes the log.
            await log.save.click();
            await page.waitForTimeout(250);
            const asked = await frame.evaluate(() => {
              const row = document.querySelector('.file-curator');
              const input = document.querySelector('.file-curator .curator');
              return { shown: !!row && !row.hidden && !!input && input.getClientRects().length > 0, focused: document.activeElement === input };
            });
            if (!asked.shown || !asked.focused) {
              problems.push('sandboxed: the first curation-log Save did not ask for a curator name: ' + JSON.stringify(asked));
            }
            const again = await fileRow(frame, 'curation');
            await again.save.click();
            await page.waitForTimeout(400);
            const text = await frame.evaluate(() => {
              const t = document.querySelector('.handoff-text');
              return t ? t.value : '';
            });
            let doc = null;
            try {
              doc = JSON.parse(text);
            } catch (err) {
              problems.push('sandboxed: the recovered curation text is not JSON: ' + err.message);
            }
            if (doc && doc.schema !== 'mtrack.curation.v1') {
              problems.push('sandboxed: recovered document is not mtrack.curation.v1: ' + doc.schema);
            }
            if (doc && !(Array.isArray(doc.operations) && doc.operations.length)) {
              problems.push('sandboxed: the recovered curation log records no operations');
            }
          }
        }
      }
    }
    await page.close();
  }

  // ── top-level, downloads work: the fallback must stay out of the way ──
  {
    const page = await context.newPage();
    await page.setViewportSize({ width: 1280, height: 900 });
    const waitDownload = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await page.goto(url, { waitUntil: 'load' });
    await page.waitForTimeout(1200);
    await openExportMenu(page);
    await page.click(CSV);
    const download = await waitDownload;
    await page.waitForTimeout(300);
    const h = await probeHandoff(page);
    if (!download) problems.push('top-level: no download was delivered');
    if (h.shown) problems.push('top-level: the copy-out fallback fired even though the file was saved');
    await page.close();
  }

  return problems;
}

/** A track id renders in full, bold as it is when its row is selected or
 *  marked, at two and three digits and at four. The column is sized from
 *  measured text, and half a pixel short is enough for the ellipsis to turn
 *  "12" into "…". Probed with a copy of a real row, so the page needs no track
 *  with a long id of its own. */
async function checkIdCells(page) {
  if (await page.locator('#tab-tracks').count()) await openTab(page, 'tracks');
  return page.evaluate(() => {
    const template = document.querySelector('.tr[data-id]');
    if (!template) return [];
    const problems = [];
    for (const text of ['88', '888', '8888']) {
      const row = template.cloneNode(true);
      row.removeAttribute('data-id');
      row.classList.add('sel', 'marked');
      const cell = row.querySelector('.td.id');
      for (const node of [...cell.childNodes]) if (node.nodeType === 3) node.remove();
      cell.appendChild(document.createTextNode(text));
      template.parentNode.appendChild(row);
      const clipped = cell.scrollWidth > cell.clientWidth;
      const widths = cell.scrollWidth + ' > ' + cell.clientWidth;
      row.remove();
      if (clipped) problems.push('a selected track id of ' + text.length + ' digits is cut off: ' + widths + ' px');
    }
    return problems;
  });
}

/** No control sits over a column head. The column-scroll button once floated
 *  on the last visible head and cut "points" to "po". Measured at the three
 *  widths the page is designed for, with the head scrolled into view so a
 *  sticky transport at the bottom of a scrolling page is not what is found. */
async function checkHeadsUncovered(page) {
  const problems = [];
  // The table is in the drawer's Tracks tab; closed, its boxes are all zero
  // and every probe below would pass for nothing.
  if (await page.locator('#tab-tracks').count()) await openTab(page, 'tracks');
  for (const width of [1440, 740, 420]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(250);
    const hits = await page.evaluate(() => {
      const head = document.querySelector('.tbl-head');
      if (!head) return [];
      head.scrollIntoView({ block: 'center' });
      const box = head.getBoundingClientRect();
      if (!box.width || !box.height) return ['the table head is not laid out, so nothing was probed'];
      const heads = [...head.querySelectorAll('.th')].map((th) => {
        const r = th.getBoundingClientRect();
        return {
          name: (th.textContent || '').trim(),
          l: Math.max(r.left, box.left), r: Math.min(r.right, box.right), t: r.top, b: r.bottom,
        };
      }).filter((h) => h.r - h.l > 1);
      const out = [];
      for (const control of document.querySelectorAll('button, select, input, [role="tab"]')) {
        if (head.contains(control) || !control.getClientRects().length) continue;
        if (getComputedStyle(control).visibility === 'hidden') continue;
        const r = control.getBoundingClientRect();
        if (!r.width || !r.height) continue;
        for (const h of heads) {
          if (r.left < h.r - 0.5 && r.right > h.l + 0.5 && r.top < h.b - 0.5 && r.bottom > h.t + 0.5) {
            out.push((control.getAttribute('aria-label') || control.textContent || control.tagName).trim()
              + ' over "' + h.name + '"');
          }
        }
      }
      return out;
    });
    if (hits.length) problems.push('a control covers a table head at ' + width + ' px: ' + hits.slice(0, 3).join('; '));
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => window.scrollTo(0, 0));
  return problems;
}

/** With the table scrolled sideways, the pinned verdict and id cells cover the
 *  columns passing under them. An empty verdict cell once collapsed to 0 px
 *  tall, so a scrolled column's numbers showed under "review". Probed in both
 *  themes at 1440 and 390 px, at the middle and near both edges of each cell. */
async function checkPinnedCellsCover(page) {
  const problems = [];
  // The table is in the drawer's Tracks tab; closed, its boxes are all zero
  // and every probe below would pass for nothing.
  if (await page.locator('#tab-tracks').count()) await openTab(page, 'tracks');
  const theme0 = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
  for (const theme of ['light', 'dark']) {
    for (const width of [1440, 390]) {
      await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(250);
      const found = await page.evaluate(async () => {
        const scroll = document.querySelector('.tbl-scroll');
        if (!scroll || scroll.scrollWidth <= scroll.clientWidth) return [];
        scroll.scrollIntoView({ block: 'center' });
        scroll.scrollLeft = Math.min(260, scroll.scrollWidth - scroll.clientWidth);
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        const view = scroll.getBoundingClientRect();
        const out = [];
        for (const cell of scroll.querySelectorAll('.tr .td.pin')) {
          const r = cell.getBoundingClientRect();
          const row = cell.parentElement.getBoundingClientRect();
          if (row.top < view.top || row.bottom > view.bottom) continue;
          for (const y of [row.top + 3, row.top + row.height / 2, row.bottom - 4]) {
            const hit = document.elementFromPoint(r.left + r.width / 2, y);
            if (hit && !cell.contains(hit)) {
              out.push('row ' + cell.parentElement.getAttribute('data-id') + ' shows "'
                + (hit.textContent || '').trim() + '" inside its pinned '
                + (cell.classList.contains('id') ? 'id' : 'verdict') + ' cell ('
                + Math.round(r.height) + ' of ' + Math.round(row.height) + ' px tall)');
              break;
            }
          }
          if (out.length >= 3) break;
        }
        scroll.scrollLeft = 0;
        return out;
      });
      if (found.length) problems.push('pinned cells let scrolled columns through at ' + width + ' px, ' + theme + ': ' + found.join('; '));
    }
  }
  await page.evaluate((t) => {
    if (t === null) document.documentElement.removeAttribute('data-theme');
    else document.documentElement.setAttribute('data-theme', t);
  }, theme0);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => window.scrollTo(0, 0));
  return problems;
}

/** The colour key on the image is whole in every colouring at every size:
 *  no word in it is cut off. Its heading once ended in an ellipsis, so a
 *  withheld page in the host's panel read "Track: links un…". Measured on the
 *  closed panel, where the key is placed beside or on the image. */
async function checkKeyWhole(page) {
  const problems = [];
  const select = 'select[aria-label="Colour tracks by"]';
  await closeDrawer(page);
  await openLayers(page);
  const start = await page.locator(select).inputValue();
  const modes = await page.locator(select).evaluate((s) => [...s.options].filter((o) => !o.disabled).map((o) => o.value));
  await closePopover(page);
  for (const mode of modes) {
    await openLayers(page);
    await page.selectOption(select, mode);
    await closePopover(page);
    for (const [width, height] of [[1440, 900], [1015, 788], [832, 788], [740, 900], [660, 725], [604, 429], [420, 880], [390, 900]]) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(250);
      const cut = await page.evaluate(() => {
        const strip = document.querySelector('.stage-box > .legend-strip');
        if (!strip || !strip.getClientRects().length) return [];
        const out = [];
        for (const node of [strip, ...strip.querySelectorAll('*')]) {
          if (!node.getClientRects().length || !(node.textContent || '').trim()) continue;
          if (node.scrollWidth > node.clientWidth + 1 && (node === strip || getComputedStyle(node).overflowX !== 'visible')) {
            out.push('"' + node.textContent.trim().slice(0, 40) + '" (' + node.clientWidth + ' of ' + node.scrollWidth + ' px)');
          }
        }
        return out;
      });
      if (cut.length) problems.push('colour key cut in ' + mode + ' at ' + width + 'x' + height + ': ' + cut.slice(0, 2).join('; '));
    }
  }
  await openLayers(page);
  await page.selectOption(select, start);
  await closePopover(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  return problems;
}

async function checkDprLifecycle(page) {
  const pointerOwnership = await page.locator('.stage').evaluate((node) => {
    const rect = node.getBoundingClientRect();
    const send = (type, pointerId, x, y, isPrimary = true) => node.dispatchEvent(
      new PointerEvent(type, {
        bubbles: true,
        pointerId,
        pointerType: isPrimary ? 'mouse' : 'touch',
        isPrimary,
        button: 0,
        buttons: type === 'pointerup' ? 0 : 1,
        clientX: rect.left + x,
        clientY: rect.top + y,
      }),
    );
    send('pointerdown', 41, 40, 40);
    send('pointermove', 41, 80, 80);
    node.dispatchEvent(new PointerEvent('lostpointercapture', {
      bubbles: true,
      pointerId: 41,
    }));
    const lostCaptureClean = !node.classList.contains('dragging');

    send('pointerdown', 42, 40, 40, false);
    send('pointermove', 42, 80, 80, false);
    const secondaryIgnored = !node.classList.contains('dragging');

    send('pointerdown', 43, 40, 40);
    send('pointermove', 43, 80, 80);
    window.dispatchEvent(new Event('blur'));
    const blurClean = !node.classList.contains('dragging');
    return {
      lostCaptureClean,
      secondaryIgnored,
      blurClean,
      blurListeners: window.__mtrackBlurListeners,
    };
  });
  const problems = [];
  if (!pointerOwnership.lostCaptureClean || !pointerOwnership.secondaryIgnored ||
      !pointerOwnership.blurClean || pointerOwnership.blurListeners !== 1) {
    problems.push('stage did not own/cancel exactly one primary pointer gesture: ' +
      JSON.stringify(pointerOwnership));
  }
  const before = await page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas.image');
    const queries = window.__mtrackResolutionQueries || [];
    if (!canvas || !queries.length) return null;
    const rect = canvas.getBoundingClientRect();
    const first = queries[queries.length - 1];
    const previousCount = queries.length;
    Object.defineProperty(window, 'devicePixelRatio', {
      configurable: true,
      value: 2,
    });
    first.dispatchEvent(new Event('change'));
    return { css: [rect.width, rect.height], previousCount };
  });
  if (!before) return problems.concat('stage did not install a device-pixel-ratio listener');
  await page.waitForTimeout(80);
  const changed = await page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas.image');
    return {
      backing: [canvas.width, canvas.height],
      queryCount: window.__mtrackResolutionQueries.length,
    };
  });
  const expected = before.css.map((value) => Math.max(1, Math.round(value * 2)));
  if (JSON.stringify(changed.backing) !== JSON.stringify(expected)) {
    problems.push('stage did not rebuild its backing store after DPR 1→2: ' +
      JSON.stringify({ expected, changed }));
  }
  if (changed.queryCount <= before.previousCount) {
    problems.push('stage DPR listener did not re-arm after the first transition');
  }
  const downloadEvent = page.waitForEvent('download');
  await openExportMenu(page);
  await page.locator(TRACKS_SAVE).click();
  const download = await downloadEvent;
  await download.cancel();
  const saveLifecycle = await page.evaluate((selector) => {
    const beforeUrlDestroy = window.__mtrackActiveObjectUrls.size;
    window.addEventListener('mtrack:save', (event) => event.detail.claim(), { once: true });
    document.querySelector(selector).click();
    const beforeHostTimers = [...window.__mtrackPendingTimers.values()]
      .filter((delay) => delay >= 19_000).length;
    return { beforeUrlDestroy, beforeHostTimers };
  }, TRACKS_SAVE);
  if (saveLifecycle.beforeUrlDestroy !== 1 || saveLifecycle.beforeHostTimers !== 1) {
    problems.push('async teardown fixture did not arm one URL and one host timeout: ' +
      JSON.stringify(saveLifecycle));
  }
  const retired = await page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas.image');
    const latest = window.__mtrackResolutionQueries.at(-1);
    window.__retiredStageCanvas = canvas;
    window.mtrackViewer.destroy({ discardUnsavedCuration: true });
    const width = canvas.width;
    const height = canvas.height;
    Object.defineProperty(window, 'devicePixelRatio', {
      configurable: true,
      value: 1,
    });
    latest.dispatchEvent(new Event('change'));
    return { width, height };
  });
  await page.waitForTimeout(80);
  const afterDestroy = await page.evaluate(() => ({
    width: window.__retiredStageCanvas.width,
    height: window.__retiredStageCanvas.height,
    activeUrls: window.__mtrackActiveObjectUrls.size,
    hostTimers: [...window.__mtrackPendingTimers.values()]
      .filter((delay) => delay >= 19_000).length,
    blurListeners: window.__mtrackBlurListeners,
  }));
  if (JSON.stringify(afterDestroy) !== JSON.stringify(retired)) {
    if (afterDestroy.width !== retired.width || afterDestroy.height !== retired.height) {
      problems.push('destroyed stage still answered its DPR listener: ' +
        JSON.stringify({ retired, afterDestroy }));
    }
  }
  if (afterDestroy.activeUrls !== 0 || afterDestroy.hostTimers !== 0) {
    problems.push('destroyed viewer retained export URLs or host timeouts: ' +
      JSON.stringify(afterDestroy));
  }
  if (afterDestroy.blurListeners !== 0) {
    problems.push('destroyed stage retained its window blur listener: ' +
      JSON.stringify(afterDestroy));
  }
  return problems;
}

async function checkDrawingEscape(page) {
  const problems = [];
  const tool = (name) => page.locator('[data-mt-tool="' + name + '"]');
  const stage = page.locator('#mtrack-app .stage');
  const help = page.locator('.curate-help');
  for (const name of ['point', 'line', 'area']) {
    await tool(name).click();
    await stage.focus();
    await page.keyboard.press('?');
    const opened = await help.isVisible();
    await page.keyboard.press('Escape');
    if (!opened || await help.isVisible() || await tool(name).getAttribute('aria-pressed') !== 'true') {
      problems.push('Esc should close Help and leave the ' + name + ' tool active');
    }
    await stage.focus();
    await page.keyboard.press('Escape');
    if (await tool('pick').getAttribute('aria-pressed') !== 'true') {
      problems.push('a second Esc from ' + name + ' should return to Pick');
    }
  }
  await tool('area').click();
  await openLayers(page);
  await page.keyboard.press('Escape');
  if (await page.locator('.layers-pop').isVisible() || await tool('area').getAttribute('aria-pressed') !== 'true') {
    problems.push('Esc should close Layers and leave the Area tool active');
  }
  await stage.focus();
  await page.keyboard.press('Escape');
  return problems;
}

async function checkJoinSuggestion(context, file) {
  const page = await context.newPage();
  try {
    await page.goto(pathToFileURL(file).href);
    await page.waitForSelector('#mtrack-app .stage');
    await page.evaluate(() => {
      const track = (id, frame, x) => ({
        id, start_frame: frame, end_frame: frame, n_points: 1, n_gaps: 0,
        points: [{ frame, y_px: 32, x_px: x, gap: false, det_id: -1 }],
      });
      const runtime = window.mtrackViewer;
      runtime.update({ schema: 'mtrack.viewer.v1', result: {
        schema: 'mtrack.result.v1', result_id: 'sha256:' + 'b'.repeat(64),
        mtrack_version: 'test', generated_at: '2026-11-20T00:00:00Z',
        source: { filename: 'Join check.tif', channel: 0, height_px: 64, width_px: 64, n_frames: 4,
          calibration_source: 'user', frame_interval_s: 1, pixel_size_um: 0.1 },
        params: {}, qc: { flags: [] },
        tracks: [track(10, 1, 32), track(20, 3, 33), track(30, 2, 32)],
        summary: { n_tracks: 3, n_tracks_analysed: 3, n_detections: 0, min_track_length_frames: null },
      } }, null, { identityVerified: true });
      // A suggested track gets a unique halo stroke on the overlay canvas.
      const ctx = document.querySelector('canvas.overlay').getContext('2d');
      const { clearRect, stroke } = ctx;
      window.__joinHalos = 0;
      ctx.clearRect = function (...args) {
        window.__joinHalos = 0;
        return clearRect.apply(this, args);
      };
      ctx.stroke = function (...args) {
        if (this.strokeStyle === 'rgba(255, 255, 255, 0.45)') window.__joinHalos++;
        return stroke.apply(this, args);
      };
    });
    await openTab(page, 'tracks');
    const pick = (id) => page.locator('#pane-tracks .tr[data-id="' + id + '"]').click();
    const join = () => page.keyboard.press('j');
    const state = () => page.evaluate(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return {
        button: document.querySelector('.pick-act[aria-label^="Join"] .txt')?.textContent,
        prompt: document.querySelector('.say-hint')?.textContent,
        halos: window.__joinHalos,
      };
    });
    await pick(10);
    await join();
    const suggested = await state();
    await pick(20);
    const manual = await state();
    await pick(10);
    const repicked = await state();
    await pick(20);
    await join();
    const operations = await page.evaluate(() => JSON.parse(window.mtrackViewer.serializeCuration()).operations);
    const isSuggestion = (s) => s.button === 'Join → 30' && /^j joins 30 ·/.test(s.prompt) && s.halos === 1;
    const actual = operations[0];
    if (!isSuggestion(suggested) || !isSuggestion(repicked) ||
        manual.button !== 'Join → 20' || manual.prompt !== 'j joins 20' || manual.halos !== 0 ||
        operations.length !== 1 || actual.op !== 'merge_tracks' || actual.track_id !== 10 || actual.from_track_id !== 20) {
      return ['Join label, prompt, halo and recorded edit disagreed: ' +
        JSON.stringify({ suggested, manual, repicked, operations })];
    }
    return [];
  } catch (error) {
    return ['Join suggestion check threw: ' + error.message];
  } finally {
    await page.close();
  }
}

// The managed macOS workspace denies Chromium's Mach rendezvous registration
// for child processes. Keep the same real-browser, single-process launch used
// by the other browser gates.
const browser = await chromium.launch({ args: ['--single-process'] });
// Closing a context can terminate single-process Chromium. Keep one context for
// the whole gate and isolate scenarios with pages; browser.close() owns cleanup.
const context = await browser.newContext({
  acceptDownloads: true,
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 1,
});
await context.addInitScript(() => {
  const nativeMatchMedia = window.matchMedia.bind(window);
  const nativeCreateObjectUrl = URL.createObjectURL.bind(URL);
  const nativeRevokeObjectUrl = URL.revokeObjectURL.bind(URL);
  const nativeSetTimeout = window.setTimeout.bind(window);
  const nativeClearTimeout = window.clearTimeout.bind(window);
  const nativeAddEventListener = window.addEventListener.bind(window);
  const nativeRemoveEventListener = window.removeEventListener.bind(window);
  window.__mtrackResolutionQueries = [];
  window.__mtrackActiveObjectUrls = new Set();
  window.__mtrackPendingTimers = new Map();
  window.__mtrackBlurListeners = 0;
  window.addEventListener = (type, listener, options) => {
    if (type === 'blur') window.__mtrackBlurListeners++;
    return nativeAddEventListener(type, listener, options);
  };
  window.removeEventListener = (type, listener, options) => {
    if (type === 'blur') window.__mtrackBlurListeners--;
    return nativeRemoveEventListener(type, listener, options);
  };
  window.matchMedia = (query) => {
    const result = nativeMatchMedia(query);
    if (/^\(resolution:/u.test(query)) window.__mtrackResolutionQueries.push(result);
    return result;
  };
  URL.createObjectURL = (blob) => {
    const url = nativeCreateObjectUrl(blob);
    window.__mtrackActiveObjectUrls.add(url);
    return url;
  };
  URL.revokeObjectURL = (url) => {
    window.__mtrackActiveObjectUrls.delete(url);
    return nativeRevokeObjectUrl(url);
  };
  window.setTimeout = (callback, delay, ...args) => {
    let timer = null;
    timer = nativeSetTimeout(() => {
      window.__mtrackPendingTimers.delete(timer);
      callback(...args);
    }, delay);
    window.__mtrackPendingTimers.set(timer, Number(delay) || 0);
    return timer;
  };
  window.clearTimeout = (timer) => {
    window.__mtrackPendingTimers.delete(timer);
    return nativeClearTimeout(timer);
  };
});
let failures = 0;
// MTRACK_SMOKE_TRACE=1 prints each step as it passes, so a quiet PASS can be
// told from a run that skipped a block.
const trace = (msg) => { if (process.env.MTRACK_SMOKE_TRACE) process.stdout.write('  . ' + msg + '\n'); };

for (const file of files) {
  if (!existsSync(file)) {
    process.stdout.write('FAIL ' + basename(file) + ': file does not exist\n');
    failures++;
    continue;
  }
  const page = await context.newPage();
  const pageErrors = [];
  const consoleErrors = [];
  const external = [];
  page.on('pageerror', (e) => pageErrors.push(String(e && e.message ? e.message : e)));
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('request', (req) => { if (!req.url().startsWith('file://')) external.push(req.url()); });

  await page.goto(pathToFileURL(file).href, { waitUntil: 'load' });
  // Sprite-sheet decoding is async; give it a moment to paint the first frame.
  await page.waitForTimeout(1200);

  const probed = await probe(page);
  const result = { ...probed, pageErrors, consoleErrors, external };
  const problems = checkResult(result);
  // Reported at the end, so that this finding does not stop the interaction
  // checks below from running.
  const labelProblems = probed.blockedLabels.map((b) => 'the disabled button "' + b.label
    + '" is named "' + b.name + '", which does not start with its visible word');

  // The transport, the overlay and the panels must survive being driven.
  if (!problems.length) {
    try {
      problems.push(...(await checkDrawingEscape(page)));
      trace('Esc closes Help or Layers before changing a drawing tool');
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('Space');
      await page.waitForTimeout(250);
      await page.keyboard.press('Space');
      // The drawer's tabs (Track N appears only when a track is picked).
      for (const id of ['summary', 'marks', 'tracks']) await openTab(page, id);
      // Tab moves focus, Enter and Space activate, and frame
      // keys still drive the movie with focus on a tab.
      await page.focus('#tab-tracks');
      const tabState = () => page.evaluate(() => {
        const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
        const visible = tabs.filter((tab) => tab.getClientRects().length);
        const selected = tabs.filter((tab) => tab.getAttribute('aria-selected') === 'true');
        const active = selected[0];
        const panel = active && document.getElementById(active.getAttribute('aria-controls'));
        const scrub = document.querySelector('.scrub');
        return {
          visible: visible.map((tab) => tab.id),
          selected: selected.map((tab) => tab.id),
          tabStops: visible.filter((tab) => tab.tabIndex === 0).map((tab) => tab.id),
          focused: document.activeElement?.id || null,
          panelActive: Boolean(panel?.classList.contains('active') && panel.getClientRects().length),
          frame: Number(scrub?.value),
          last: Number(scrub?.max),
          playing: !!document.querySelector('#mtrack-app [aria-label="Pause"]'),
        };
      });
      const initialTabs = await tabState();
      const [tracksTab, nextTab, thirdTab] = initialTabs.visible;
      if (tracksTab !== 'tab-tracks' || !nextTab || !thirdTab || initialTabs.visible.includes('tab-track')) {
        problems.push('unexpected visible tabs with no track picked: ' + JSON.stringify(initialTabs));
      }
      const pressTabKey = async (key, focused, selected, frame) => {
        await page.keyboard.press(key);
        const state = await tabState();
        if (!focused || state.focused !== focused || state.selected.length !== 1 ||
            state.selected[0] !== selected || !state.panelActive || state.playing || state.frame !== frame ||
            JSON.stringify(state.tabStops) !== JSON.stringify(initialTabs.visible)) {
          problems.push(key + ' on drawer tabs: expected ' + JSON.stringify({ focused, selected, frame }) +
            ', got ' + JSON.stringify(state));
        }
      };
      await pressTabKey('Tab', nextTab, tracksTab, initialTabs.frame);
      await pressTabKey('Home', nextTab, tracksTab, 0);
      await pressTabKey('ArrowRight', nextTab, tracksTab, Math.min(1, initialTabs.last));
      await pressTabKey('ArrowLeft', nextTab, tracksTab, 0);
      await pressTabKey('End', nextTab, tracksTab, initialTabs.last);
      await pressTabKey('Enter', nextTab, nextTab, initialTabs.last);
      await pressTabKey('Tab', thirdTab, nextTab, initialTabs.last);
      await pressTabKey('Space', thirdTab, thirdTab, initialTabs.last);
      trace('tabs: Tab moves focus, Enter and Space open tabs, arrows and Home/End step frames');

      // A theme toggle must repaint the canvas background and plots. Open Layers, select
      // the visible Dark theme control and close Layers before checking the cached
      // background.
      const themeButton = page.locator('.layers-pop button.theme-toggle');
      const pressTheme = async () => {
        await openLayers(page);
        await themeButton.click();
        await page.waitForTimeout(80);
        await closePopover(page);
      };
      if (!(await themeButton.count())) {
        problems.push('no theme toggle (.layers-pop button.theme-toggle) found, so the theme checks did not run');
      } else {
        const canvasSurface = () => page.evaluate(() => {
          const stage = document.querySelector('.stage');
          const canvas = stage?.querySelector('canvas.image');
          const pixel = canvas?.getContext('2d')?.getImageData(1, 1, 1, 1).data;
          const css = stage ? getComputedStyle(stage).backgroundColor.match(/\d+/g) : null;
          return {
            pixel: pixel ? [...pixel.slice(0, 3)] : null,
            css: css ? css.slice(0, 3).map(Number) : null,
          };
        });
        await pressTheme();
        await page.waitForTimeout(80);
        const themed = await canvasSurface();
        trace('theme toggle (Layers popover): canvas ' + JSON.stringify(themed.pixel) + ' css ' + JSON.stringify(themed.css));
        if (!themed.pixel || !themed.css ||
            themed.pixel.some((value, index) => value !== themed.css[index])) {
          problems.push('theme toggle left the stage canvas in the previous theme: ' +
            JSON.stringify(themed));
        }
        await pressTheme();
        await page.waitForTimeout(80);

        // A host page can set data-theme itself. The canvases and the toggle's
        // label must follow it as they follow the toggle.
        for (const [theme, label] of [['dark', 'Light theme'], ['light', 'Dark theme']]) {
          await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
          await page.waitForTimeout(80);
          const hosted = await canvasSurface();
          // The accessible name is the visible label: no aria-label may
          // replace it with other words.
          const hostedLabel = await themeButton.evaluate((b) =>
            (b.getAttribute('aria-label') ?? b.textContent).trim());
          if (!hosted.pixel || !hosted.css || hostedLabel !== label ||
              hosted.pixel.some((value, index) => value !== hosted.css[index])) {
            problems.push('after the host set data-theme="' + theme + '" the stage canvas or the ' +
              'toggle did not follow: ' + JSON.stringify({ ...hosted, label: hostedLabel }));
          }
        }
        // The charts cache their colour tokens (chart.js), so the Plots
        // canvases after the host sets dark must match the ones the toggle
        // draws in dark.
        // The plots are sections of the drawer's Results tab, closed until
        // opened; the charts that are drawn are the ones that matter here.
        await openTab(page, 'summary');
        await openSections(page);
        const plotPixels = () => page.evaluate(() =>
          [...document.querySelectorAll('.pane.active canvas')].map((c) => c.toDataURL()).join('|'));
        await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'));
        await page.waitForTimeout(150);
        const hostPlots = await plotPixels();
        await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'));
        await page.waitForTimeout(150);
        await pressTheme();
        await page.waitForTimeout(150);
        const togglePlots = await plotPixels();
        trace('plots: ' + (hostPlots ? hostPlots.split('|').length : 0) + ' chart canvases compared');
        await pressTheme();
        await page.waitForTimeout(80);
        await openTab(page, 'tracks');
        if (!hostPlots || hostPlots !== togglePlots) {
          problems.push('after the host set data-theme="dark" the Plots canvases differ from the ' +
            'ones the theme toggle draws in dark (' + (hostPlots ? 'charts kept the light colours' : 'no chart canvas') + ')');
        }
      }

      // Space on a focused button belongs to the button. If the document-level
      // movie shortcut also handles it, playback toggles twice and ends where it
      // started, which is the subtle failure this pins down.
      const transport = '.slider-row button[aria-label="Play"], .slider-row button[aria-label="Pause"]';
      const transportButton = await page.$(transport);
      if (transportButton) {
        const label = await transportButton.getAttribute('aria-label');
        if (label === 'Pause') await transportButton.click();
        await page.focus('.slider-row button[aria-label="Play"]');
        await page.keyboard.press('Space');
        await page.waitForTimeout(80);
        const afterSpace = await page.getAttribute('.slider-row button.play', 'aria-label');
        trace('Space on the focused Play button: ' + afterSpace);
        if (afterSpace !== 'Pause') {
          problems.push('Space on the focused Play button did not activate it exactly once: ' + afterSpace);
        }
        await page.keyboard.press('Space');
      }

      // Track rows are click targets, so the same action has to be reachable
      // and visible from the keyboard. Exercise both activation keys before
      // using that selection for a decoded-image curation edit.
      const firstRow = page.locator('.tr').first();
      if (await firstRow.count()) {
        await firstRow.focus();
        const rowSemantics = await firstRow.evaluate((row) => ({
          role: row.getAttribute('role'),
          tabIndex: row.tabIndex,
          focused: document.activeElement === row,
          selected: row.getAttribute('aria-selected'),
        }));
        trace('track rows: ' + JSON.stringify(rowSemantics));
        if (rowSemantics.role !== 'row' || rowSemantics.tabIndex !== 0 || !rowSemantics.focused) {
          problems.push('clickable track row is not keyboard-focusable: ' + JSON.stringify(rowSemantics));
        }
        await page.emulateMedia({ forcedColors: 'active' });
        const forcedFocus = await firstRow.evaluate((row) => {
          const style = getComputedStyle(row);
          return {
            visible: row.matches(':focus-visible'),
            outlineStyle: style.outlineStyle,
            outlineWidth: style.outlineWidth,
          };
        });
        await page.emulateMedia({ forcedColors: 'none' });
        if (!forcedFocus.visible || forcedFocus.outlineStyle !== 'solid' ||
            parseFloat(forcedFocus.outlineWidth) < 2) {
          problems.push('forced-colours suppressed the focused track-row indicator: ' +
            JSON.stringify(forcedFocus));
        }
        await page.keyboard.press('Enter');
        if (await firstRow.getAttribute('aria-selected') !== 'true') {
          problems.push('Enter did not select the focused track row');
        }
        await page.keyboard.press('Space');
        if (await firstRow.getAttribute('aria-selected') !== 'false') {
          problems.push('Space did not activate the focused track row');
        }
        await page.keyboard.press('Enter');

        // ArrowDown moves both selection and focus in the virtual grid. Otherwise
        // scrolling can remove the focused row.
        const secondId = await page.locator('.tr').nth(1).getAttribute('data-id');
        await page.keyboard.press('ArrowDown');
        const arrowDown = await page.evaluate(() => ({
          focused: document.activeElement?.getAttribute('data-id') || null,
          selected: document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-id') || null,
        }));
        if (!secondId || arrowDown.focused !== secondId || arrowDown.selected !== secondId) {
          problems.push('ArrowDown did not move grid focus with selection: ' +
            JSON.stringify({ secondId, arrowDown }));
        }
        await page.keyboard.press('ArrowUp');
        const returnedId = await firstRow.getAttribute('data-id');
        const arrowUp = await page.evaluate(() => ({
          focused: document.activeElement?.getAttribute('data-id') || null,
          selected: document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-id') || null,
        }));
        if (!returnedId || arrowUp.focused !== returnedId || arrowUp.selected !== returnedId) {
          problems.push('ArrowUp did not return grid focus with selection: ' +
            JSON.stringify({ returnedId, arrowUp }));
        }

        // Scrolling a virtual window can remove the focused row. DOM focus
        // must remain inside the grid instead of collapsing to <body>; arrow
        // navigation from the rowgroup then resumes from the selected track.
        await page.locator('.tr[data-id="' + returnedId + '"]').focus();
        await page.locator('.tbl-scroll').evaluate((node) => {
          node.scrollTop = node.scrollHeight;
          node.dispatchEvent(new Event('scroll'));
        });
        await page.waitForTimeout(50);
        const virtualFocus = await page.evaluate((id) => ({
          activeClass: document.activeElement?.className || '',
          activeLabel: document.activeElement?.getAttribute('aria-label') || '',
          activeId: document.activeElement?.getAttribute('data-id') || null,
          rowMounted: !!document.querySelector('.tr[data-id="' + id + '"]'),
          inGrid: document.querySelector('[role="grid"]')?.contains(document.activeElement),
        }), returnedId);
        // A result shorter than one table screenful never unmounts the row:
        // there, focus must simply stay on it. Only a removed row hands focus
        // to the rowgroup.
        const removed = virtualFocus.rowMounted === false;
        if (!virtualFocus.inGrid || (removed
          ? !/tbl-scroll/.test(virtualFocus.activeClass) || virtualFocus.activeLabel !== 'Track statistics rows'
          : virtualFocus.activeId !== returnedId)) {
          problems.push('virtual row removal dropped focus out of the track grid: ' +
            JSON.stringify(virtualFocus));
        }
        await page.keyboard.press('ArrowDown');
        const virtualRecovered = await page.evaluate(() => ({
          focused: document.activeElement?.getAttribute('data-id') || null,
          selected: document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-id') || null,
        }));
        if (!secondId || virtualRecovered.focused !== secondId ||
            virtualRecovered.selected !== secondId) {
          problems.push('grid navigation did not recover from a virtualized focused row: ' +
            JSON.stringify({ secondId, virtualRecovered }));
        }

        // Editing is always live: a picked track shows
        // Join, Split and Reject in the status line; Verify is the key v and
        // Add the key a (both listed in Help). There is no Curate mode to
        // switch on. The edit count the old "Curate · 1" badge showed is now
        // the page's dirty flag and the File menu's curation row ("1 edit").
        const editState = () => page.evaluate(() => ({
          dirty: document.querySelector('#mtrack-app')?.getAttribute('data-curation-dirty') || '',
          meta: (document.querySelector('.file-pop .xrow[data-export="curation"] .xmeta')?.textContent || '').trim(),
        }));
        const sayText = () => page.evaluate(() => (document.querySelector('.curate-say .say-text')?.textContent || '').trim());
        const splitButton = page.locator('.pick-box .pick-act[aria-label^="Split"]');
        if (!(await splitButton.count())) {
          problems.push('no edit control (.pick-box .pick-act, Split) was found with a track picked');
        }
        if (await splitButton.count() && await splitButton.isVisible() && !(await splitButton.isDisabled())) {
          // Joined browser regression for the real-image Add point path. This is
          // intentionally not a geometry-unit test: the sprite sheet must decode,
          // the stage must read its pixels, the snap grid must return its origin,
          // and the curation store must record the operation. The historical bug
          // was a ReferenceError only at that final joined return.

          // Plot inputs are live curation state, not a mount-time snapshot. A
          // split changes both the track population and every distribution
          // derived from it. Exercise the joined UI path and then undo so the
          // rest of this smoke run still sees the committed fixture unchanged.
          // The plots are sections of the drawer's Results tab; open them first
          // so their captions are the ones a reader sees.
          await openTab(page, 'summary');
          await openSections(page);
          const trackLengthCaption = () => page.evaluate(() => {
            const section = [...document.querySelectorAll('#pane-summary .sec')]
              .find((entry) => entry.querySelector('h2')?.textContent === 'Track length');
            return section?.querySelector('.plot-cap')?.textContent || '';
          });
          const splitProbe = await page.evaluate(() => {
            const selected = Number(
              document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-id'),
            );
            const payload = document.getElementById('mtrack-bundle')?.textContent;
            if (!Number.isSafeInteger(selected) || !payload) return null;
            const bundle = JSON.parse(payload);
            const track = bundle?.result?.tracks?.find((candidate) => candidate.id === selected);
            if (!track || !Array.isArray(track.points) || track.points.length < 3) return null;
            const interior = track.points[Math.floor(track.points.length / 2)]?.frame;
            return { frame: interior };
          });
          trace('split probe: ' + JSON.stringify(splitProbe));
          if (splitProbe && Number.isSafeInteger(splitProbe.frame)) {
            splitProbe.caption = await trackLengthCaption();
            await seek(page, splitProbe.frame);
            if (await splitButton.count() && !(await splitButton.isDisabled())) {
              await splitButton.click();
              await page.waitForTimeout(80);
              const afterSplit = await trackLengthCaption();
              if (!splitProbe.caption || afterSplit === splitProbe.caption) {
                problems.push('splitting a track did not rebuild the track-length plot: ' +
                  JSON.stringify({ before: splitProbe.caption, after: afterSplit }));
              }
              // One Undo in the tool strip undoes the last edit.
              await page.locator('.toolstrip button[aria-label="Undo"]').click();
              await page.waitForTimeout(80);
              const afterUndo = await trackLengthCaption();
              if (afterUndo !== splitProbe.caption) {
                problems.push('undoing a split did not restore the track-length plot: ' +
                  JSON.stringify({ before: splitProbe.caption, afterUndo }));
              }
            } else {
              problems.push('interior-frame split regression could not enable Split');
            }
          }
          trace('split, plot rebuilt, undone');
          await openTab(page, 'tracks');

          // A focused track row is the natural keyboard review surface. The
          // generic interactive-control guard once swallowed every curation
          // letter there, and also ran before Ctrl/Cmd-Z, despite the live
          // instructions advertising both routes. Verify and undo must work
          // without first moving focus out of the selected row.
          const shortcutRow = page.locator('.tr[aria-selected="true"]');
          const shortcutId = await shortcutRow.getAttribute('data-id');
          // A Python-curated result can arrive with this row already verified,
          // and then v un-verifies it. Both directions are one logged toggle;
          // the check below follows whichever this row starts in.
          const startStatus = await shortcutRow.getAttribute('data-status');
          const toggled = startStatus === 'verified' ? 'unreviewed' : 'verified';
          // "Undid verify track 7.", not "verify track on track 7".
          const verbRe = startStatus === 'verified' ? /^Undid unverify track \d+\.$/ : /^Undid verify track \d+\.$/;
          const editsBefore = await editState();
          await shortcutRow.focus();
          await page.keyboard.press('v');
          await page.waitForTimeout(50);
          const rowVerified = await page.evaluate(() => ({
            status: document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-status'),
            focused: document.activeElement?.getAttribute('data-id') || null,
          }));
          const editsAfterVerify = await editState();
          if (!shortcutId || rowVerified.status !== toggled ||
              rowVerified.focused !== shortcutId || editsAfterVerify.dirty !== 'true' ||
              editsAfterVerify.meta !== '1 edit') {
            problems.push('focused-row verify shortcut did not commit/preserve focus: ' +
              JSON.stringify({ shortcutId, rowVerified, editsBefore, editsAfterVerify }));
          }
          trace('verify key: ' + JSON.stringify([rowVerified, editsAfterVerify]));
          await page.keyboard.press('Control+z');
          await page.waitForTimeout(50);
          const rowUndone = await page.evaluate(() => ({
            status: document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-status'),
            focused: document.activeElement?.getAttribute('data-id') || null,
          }));
          rowUndone.message = await sayText();
          rowUndone.edits = await editState();
          if (rowUndone.status !== startStatus || rowUndone.focused !== shortcutId ||
              !verbRe.test(rowUndone.message) || rowUndone.edits.dirty !== 'false' ||
              rowUndone.edits.meta !== '0 edits') {
            problems.push('focused-row undo shortcut did not restore history/focus: ' +
              JSON.stringify({ shortcutId, rowUndone }));
          }

          // Add at a frame the selected track does not already occupy. Using
          // frame zero happened to work for the original fixture, but made
          // this joined regression fail on any valid result whose first track
          // starts at zero — exercising the duplicate-point refusal instead
          // of the decoded-image add path this block exists to cover.
          const addFrame = await page.evaluate(() => {
            const selected = Number(
              document.querySelector('.tr[aria-selected="true"]')?.getAttribute('data-id'),
            );
            const payload = document.getElementById('mtrack-bundle')?.textContent;
            const maximum = Number(document.querySelector('.scrub')?.max);
            if (!Number.isSafeInteger(selected) || !payload || !Number.isSafeInteger(maximum)) {
              return null;
            }
            const bundle = JSON.parse(payload);
            const track = bundle?.result?.tracks?.find((candidate) => candidate.id === selected);
            if (!track || !Array.isArray(track.points)) return null;
            const occupied = new Set(track.points.map((point) => point.frame));
            for (let frame = 0; frame <= maximum; frame++) {
              if (!occupied.has(frame)) return frame;
            }
            return null;
          });
          if (addFrame === null) {
            problems.push('decoded-image Add point regression found no unoccupied frame');
          }
          await seek(page, addFrame ?? 0);
          // Add (key a) arms point placement; its button shows in the status
          // line only while it is armed, as the way to stop.
          await page.keyboard.press('a');
          await page.waitForTimeout(100);
          // The armed border has to be drawn above the canvases: an inset
          // shadow on the stage itself is painted over by them and never shows.
          const armed = await page.evaluate(() => {
            const stage = document.querySelector('.stage');
            const after = stage ? getComputedStyle(stage, '::after') : null;
            const canvas = stage?.querySelector('canvas.overlay');
            const add = document.querySelector('.pick-box .pick-act[aria-label^="Add a point"]');
            return {
              placing: document.querySelector('#mtrack-app')?.classList.contains('placing') || false,
              content: after?.content || '',
              shadow: after?.boxShadow || '',
              position: after?.position || '',
              // The pseudo-element follows the canvases in paint order unless a
              // canvas is lifted above it.
              canvasZ: canvas ? getComputedStyle(canvas).zIndex : '',
              addShown: !!add && add.getClientRects().length > 0 && add.getAttribute('aria-pressed') === 'true',
            };
          });
          if (!armed.placing || armed.content === 'none' || !/255, 255, 255/.test(armed.shadow) ||
              armed.position !== 'absolute' || (armed.canvasZ !== 'auto' && Number(armed.canvasZ) >= 2) ||
              !armed.addShown) {
            problems.push('armed point placement shows no border above the movie: ' + JSON.stringify(armed));
          }
          trace('undo key: ' + JSON.stringify(rowUndone));
          trace('armed: ' + JSON.stringify(armed));
          const stageBox = await page.locator('.stage').boundingBox();
          if (!stageBox) {
            problems.push('decoded-image Add point regression could not locate the stage');
          } else {
            await page.mouse.click(
              stageBox.x + stageBox.width / 2,
              stageBox.y + stageBox.height / 2,
            );
            await page.waitForTimeout(100);
            const edit = await page.evaluate(() => {
              const unload = new Event('beforeunload', { cancelable: true });
              window.dispatchEvent(unload);
              const add = document.querySelector('.pick-box .pick-act[aria-label^="Add a point"]');
              return {
                message: (document.querySelector('.curate-say .say-text')?.textContent || '').trim(),
                dirty: document.getElementById('mtrack-app')?.getAttribute('data-curation-dirty'),
                meta: (document.querySelector('.file-pop .xrow[data-export="curation"] .xmeta')?.textContent || '').trim(),
                armed: document.querySelector('#mtrack-app')?.classList.contains('placing'),
                addStillShown: !!add && add.getClientRects().length > 0,
                unloadPrevented: unload.defaultPrevented,
              };
            });
            trace('added: ' + JSON.stringify(edit));
            if (!/^Added a point/.test(edit.message) || edit.dirty !== 'true' ||
                edit.meta !== '1 edit' || edit.armed !== false || edit.addStillShown ||
                !edit.unloadPrevented) {
              problems.push('decoded-image Add point did not commit cleanly: ' + JSON.stringify(edit));
            }
          }
        }
      }
      await page.waitForTimeout(150);
      const after = await probe(page);
      if (after.fatal) problems.push('fatal panel appeared after interaction: ' + after.fatalText);
      if (pageErrors.length) problems.push('page errors after interaction: ' + pageErrors.join(' | '));
    } catch (err) {
      problems.push('interaction threw: ' + err.message);
    }
  }

  // Narrow layout: labelled controls must not collapse to blank boxes. Under
  // 620 px the tool strip's words go and the icons stay, so a
  // hidden word is no fault by itself; what must hold is that the button
  // keeps a name, a tooltip and a drawn icon.
  if (!problems.length) {
    await page.setViewportSize({ width: 420, height: 880 });
    await page.waitForTimeout(250);
    const narrow = await page.evaluate(() => {
      const buttons = Array.from(document.querySelectorAll('.hdr .btn, .toolstrip .btn, .slider-row .btn'))
        .filter((b) => b.getClientRects().length);
      const blanks = buttons.filter((b) => {
        const label = (b.textContent || '').trim();
        return label.length === 0 && !b.getAttribute('aria-label');
      });
      const iconOnly = buttons.filter((b) => {
        const txt = b.querySelector('.txt');
        return txt && getComputedStyle(txt).display === 'none';
      });
      const nameless = iconOnly.filter((b) => !b.getAttribute('aria-label') || !b.title);
      const undrawn = iconOnly.filter((b) => {
        const icon = b.querySelector('svg');
        const r = icon ? icon.getBoundingClientRect() : null;
        return !r || r.width < 8 || r.height < 8;
      });
      return {
        blanks: blanks.length,
        iconOnly: iconOnly.length,
        nameless: nameless.map((b) => (b.className || '').toString().slice(0, 30)),
        undrawn: undrawn.map((b) => b.getAttribute('aria-label') || b.className),
        overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      };
    });
    trace('420 px: ' + JSON.stringify(narrow));
    if (narrow.blanks) problems.push(narrow.blanks + ' unlabelled blank buttons at 420px');
    if (narrow.nameless.length) problems.push('icon-only buttons at 420px without a name or a tooltip: ' + narrow.nameless.join(', '));
    if (narrow.undrawn.length) problems.push('icon-only buttons at 420px with no icon drawn: ' + narrow.undrawn.join(', '));
    if (narrow.overflow) problems.push('horizontal overflow at 420px');
    await page.setViewportSize({ width: 1440, height: 900 });
  }

  if (shotDir) {
    await mkdir(shotDir, { recursive: true });
    await page.screenshot({ path: resolve(shotDir, basename(file, '.html') + '.png') });
  }

  // Needs the track table's save row, so skip pages built without a track
  // table. Matched by the row, not a label: a label match skipped this whole
  // check silently once the header menu that carried it was removed.
  if (!problems.length && (await page.$(TRACKS_SAVE))) {
    problems.push(...(await checkDownloadHonesty(context, file)));
    trace('download honesty (sandboxed and top-level): ' + (problems.length ? 'problems' : 'clean'));
  }
  if (!problems.length) problems.push(...(await checkIdCells(page)));
  trace('id cells: ' + (problems.length ? 'problems' : 'clean'));
  if (!problems.length) problems.push(...(await checkHeadsUncovered(page)));
  trace('heads uncovered: ' + (problems.length ? 'problems' : 'clean'));
  if (!problems.length) problems.push(...(await checkKeyWhole(page)));
  trace('colour key whole: ' + (problems.length ? 'problems' : 'clean'));
  if (!problems.length) problems.push(...(await checkPinnedCellsCover(page)));
  trace('pinned cells: ' + (problems.length ? 'problems' : 'clean'));
  if (!problems.length) problems.push(...(await checkDprLifecycle(page)));
  trace('stage pointer, DPR, save and destroy lifecycle: ' + (problems.length ? 'problems' : 'clean'));
  if (!problems.length) problems.push(...(await checkJoinSuggestion(context, file)));
  trace('Join label, prompt, halo and recorded edit: ' + (problems.length ? 'problems' : 'clean'));

  problems.push(...labelProblems);

  const name = basename(file);
  if (problems.length) {
    failures++;
    process.stdout.write('FAIL ' + name + '\n');
    for (const p of problems) process.stdout.write('       ' + p + '\n');
  } else {
    process.stdout.write(
      'PASS ' + name + '  canvases=' + result.canvases + ' controls=' + result.controls +
      ' rows=' + result.tracks + ' painted=' + result.painted +
      ' global=' + result.hasGlobal + ' external=0' +
      ' derived=' + result.derivedTracks + '/' + result.markedHeaders + 'col/' + result.markedCells + 'cell\n'
    );
  }
  await page.close();
}

await browser.close();
process.stdout.write(failures ? failures + ' file(s) failed\n' : 'all viewer smoke checks passed\n');
process.exit(failures ? 1 : 0);

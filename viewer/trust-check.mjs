#!/usr/bin/env node
// Does the tracking page answer "what is the growth rate, and can I use it?"
// first, and print only what `qc.trust` lets it print?
//
// The page reads `qc.trust` (docs/CONTRACT.md, "Trust per quantity") and
// decides nothing for itself. This gate opens real pages and checks, per page
// kind, what a person sees.
//
// The page is a compact panel: a title row, a tool
// strip, a status line, the image, a frame slider and a drawer with the tabs
// Tracks, Marks, Results and Track N. The number and its trust word are the
// growth chip in the title row, on screen whatever the drawer shows; the full
// result block, the statistics and flags, and the plots are the Results tab
// (two collapsed sections); files are saved from the File menu; the display
// switches, the theme button and Tail length are in the Layers popover; Help
// moves into the File menu in the short panel; editing is always live (there
// is no Curate mode and no Expand button). The sizes are the host's panel
// sizes: 660 x 725, 796 x 860, 523 x 860 and 604 x 429.
//
//   usable:PAGE    at every panel size the title row shows the stored median
//                  with its trust word, inside the window and clear of the
//                  host's top-right corner, and the page does not scroll; with
//                  the Results tab open the full block is on screen, at most
//                  three lines and 30 words at 660 x 725, with the stored
//                  median, counts and IQR; the chip says the status in words;
//                  the statistics table shows the stored statistics and both
//                  copy buttons give the expected text; Plots leads with the
//                  growth dot plot, one mark per growth segment, every plot
//                  150 px or taller and drawn at its width; the flags are
//                  grouped as the command line groups them.
//   withheld:PAGE  the title row and the block say "withheld" and the block
//                  carries Python's sentence, and the stored median is printed
//                  nowhere as a result: not in the title row, the block, the
//                  statistics tables (the growth column is "—" under its
//                  status word), the clipboard or the Plots key.
//   notmeasured:PAGE  "not measured", and no number.
//   old:PAGE       a file without `qc.trust` renders as it did, with one
//                  sentence saying it predates the trust status; the title
//                  row says "Older file" and shows no number.
//   unreadable:PAGE  a `qc.trust` block of the wrong shape: the title row and
//                  the block say the status cannot be read, and no growth or
//                  event rate prints.
//   eventswithheld:PAGE  the growth rate usable and the event rates withheld:
//                  the growth rate prints, no event rate does.
//
// For every quantity a page must not print (the growth and shrink medians,
// their IQR bounds and means, every event estimate, dynamicity), the stored
// number is searched in every drawer tab's text with its details open, in the
// Layers popover, the File menu (with "More"), the Fiji menu and Help, in
// every `title` and `aria-label`, in both copy buttons' text and in the saved
// Summary CSV. A trust line or reason that holds markup must render as text:
// an element with an id from the markup must not exist. After a Reject (edits
// are live) the title row and the block keep their trust word, and a page that
// withholds its number prints no recomputed one.
//
// On every page it also checks the behaviour fixes that came with this:
// Detections draws a visible mark for each detection and counts the frame; a
// table row shows its track; a refused Go to says why; an edit key with
// nothing picked says why; Tail length is off while Tails is off; toggles and
// the theme button are named by their visible words; nothing is smaller than
// 13 px; nothing scrolls, in either direction, at any panel size; Help is
// drawn whole inside the window.
//
// Each check that looks for an element fails when the element is missing: an
// earlier rename made a gate skip its checks and print PASS.
//
// Usage: node viewer/trust-check.mjs usable:a.html withheld:b.html old:c.html …

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import * as P from './lib/panel-drive-b.mjs';
import { DETECTION_COLOR } from './src/colors.js';
import { fmtSig } from './src/util.js';
import { lineAfterStatus, pathSpeedSummaryShown } from './src/result.js';

const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
const pages = argv.filter((a) => !a.startsWith('--')).map((a) => {
  const cut = a.indexOf(':');
  return { kind: a.slice(0, cut), path: resolve(a.slice(cut + 1)) };
});
const KINDS = new Set(['usable', 'withheld', 'notmeasured', 'old', 'unreadable', 'eventswithheld']);
if (!pages.length || pages.some((p) => !KINDS.has(p.kind))) {
  process.stderr.write('usage: node viewer/trust-check.mjs usable:PAGE withheld:PAGE notmeasured:PAGE old:PAGE '
    + 'unreadable:PAGE eventswithheld:PAGE\n');
  process.exit(2);
}

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'trust check', reason: playwright.reason, allowSkip,
    gap: 'no page was opened, so this is a coverage gap, not a pass.',
  });
}
const { chromium } = playwright.module;

const problems = [];
let checks = 0;
function check(ok, what, detail) {
  checks++;
  if (!ok) problems.push(what + (detail === undefined ? '' : ': ' + JSON.stringify(detail).slice(0, 600)));
  return ok;
}

// The path-speed rule on its own, for the cases no page above covers: a rate
// withheld only for its calibration keeps its px/frame speeds; one more reason
// of another source hides them.
{
  const cal = { code: 'pixel_size_unknown', source: 'calibration' };
  const flag = { code: 'linking_too_permissive', source: 'flag' };
  const model = (state, growth) => ({ trust: { state, growth, events: { status: 'usable', blocking: [] } } });
  for (const [name, m, want] of [
    ['calibration only', model('present', { status: 'withheld', blocking: [cal] }), true],
    ['calibration and a flag', model('present', { status: 'withheld', blocking: [cal, flag] }), false],
    ['a flag', model('present', { status: 'withheld', blocking: [flag] }), false],
    ['not measured', model('present', { status: 'not_measured', blocking: [] }), true],
    ['usable with caveats', model('present', { status: 'usable_with_caveats', blocking: [] }), true],
    ['unreadable', model('unreadable', null), false],
    ['no qc.trust', { trust: null }, true],
  ]) check(pathSpeedSummaryShown(m) === want, 'path-speed rule, ' + name + ': summaries ' + (want ? 'hidden' : 'shown'));
}

/** The bundle the page embeds, as the page reads it. */
function bundleOf(path) {
  const text = readFileSync(path, 'utf8');
  const m = text.match(/<script type="application\/json" id="mtrack-bundle">([\s\S]*?)<\/script>/);
  if (!m) throw new Error('no #mtrack-bundle in ' + path);
  return JSON.parse(m[1].replace(/<\\\//g, '</').replace(/<\\!/g, '<!'));
}

//: The host's panel sizes: the design target, the large
//: and the narrow tall panel, and the short panel under the chat.
const SIZES = [[660, 725], [796, 860], [523, 860], [604, 429]];
const WORDS = { usable: 'usable', usable_with_caveats: 'usable with caveats', withheld: 'withheld', not_measured: 'not measured' };
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
//: Pixels of a 2 px stroke in the detection colour each detection must add at
//: 1280 x 720. Four pages measured 27 to 85; with marks 1 px wide and no halo
//: the same pages gave 4 to 6.
const DETECTION_PIXELS_EACH = 15;
const browser = await chromium.launch();

async function open(path, w, h) {
  const context = await browser.newContext({ viewport: { width: w, height: h }, acceptDownloads: true });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto(pathToFileURL(path).href);
  await page.waitForSelector('#mtrack-app canvas', { timeout: 60000 });
  await page.waitForTimeout(400);
  return { context, page, errors };
}

/** Growth segments a page plots: non-rejected tracks, a finite rate. */
function growthSegmentCount(result) {
  let n = 0;
  for (const t of result.tracks || []) {
    if (t.status === 'rejected' || !Array.isArray(t.segments)) continue;
    for (const s of t.segments) {
      // The rate's population: segments Python flagged (counts_for_growth_rate).
      if (s && s.kind === 'growth' && s.counts_for_growth_rate !== false
        && typeof s.speed_um_min === 'number' && Number.isFinite(s.speed_um_min)) n++;
    }
  }
  return n;
}

/** The plots, as drawn in the Results tab's Plots section (its sections open). */
function plotFacts() {
  const pane = document.querySelector('#pane-summary');
  const canvases = [...document.querySelectorAll('#pane-summary canvas.plot')];
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const doc = document.documentElement;
  return {
    plots: canvases.length,
    // Drawn at device-pixel resolution for the width they have, not stretched.
    crisp: canvases.length > 0 && canvases.every((c) => c.clientWidth > 0
      && Math.abs(c.width - Math.round(c.clientWidth * dpr)) <= 1),
    widths: canvases.map((c) => [c.clientWidth, c.width]),
    inside: canvases.every((c) => {
      const b = c.getBoundingClientRect();
      return b.left >= -1 && b.right <= window.innerWidth + 1;
    }),
    sideways: doc.scrollWidth > doc.clientWidth + 1,
    paneSideways: !!pane && pane.scrollWidth > pane.clientWidth + 1,
  };
}

/** Layout facts at one size: the result block's headline, the smallest text. */
function layout() {
  const rect = (sel) => {
    const e = document.querySelector(sel);
    if (!e) return null;
    const b = e.getBoundingClientRect();
    return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, height: b.height };
  };
  let smallest = 99;
  let smallestText = '';
  for (const e of document.querySelectorAll('#mtrack-app *')) {
    const own = [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const b = e.getBoundingClientRect();
    if (!b.width || !b.height) continue;
    const cs = getComputedStyle(e);
    if (cs.visibility === 'hidden' || cs.display === 'none') continue;
    const size = parseFloat(cs.fontSize);
    if (size < smallest) { smallest = size; smallestText = e.textContent.trim().slice(0, 40); }
  }
  return {
    head: rect('.result-block .rb-head') || rect('.result-block'),
    block: rect('.result-block'),
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    smallest,
    smallestText,
  };
}

/** The status line and the picked track's actions, as drawn: nothing cut off,
 *  nothing outside the window, nothing under the host's top-right 100 x 40. */
function statusFacts() {
  const shown = (e) => {
    const b = e.getBoundingClientRect();
    return b.width > 0 && b.height > 0 && getComputedStyle(e).visibility !== 'hidden';
  };
  const sl = document.querySelector('.statusline');
  const slBox = sl ? sl.getBoundingClientRect() : null;
  const boxes = [...document.querySelectorAll('.statusline, .pick-box')].filter(shown);
  const leaves = [...document.querySelectorAll('.statusline *, .pick-box *')]
    .filter((e) => shown(e) && !e.children.length);
  const name = (e) => (e.className && e.className.toString().slice(0, 24)) + ' "' + e.textContent.trim().slice(0, 20) + '"';
  return {
    present: !!sl,
    cut: boxes.filter((e) => e.scrollWidth > e.clientWidth + 1).map(name),
    outside: leaves.filter((e) => {
      const b = e.getBoundingClientRect();
      return b.left < -1 || b.top < -1 || b.right > window.innerWidth + 1 || b.bottom > window.innerHeight + 1;
    }).map(name),
    corner: leaves.filter((e) => {
      const b = e.getBoundingClientRect();
      return b.right > window.innerWidth - 100 && b.top < 40;
    }).map(name),
    beyond: sl ? [...sl.querySelectorAll('*')].filter((e) => shown(e) && e.getBoundingClientRect().right > slBox.right + 1
      && e.closest('.statusline') === sl).map(name) : [],
    text: sl ? sl.innerText.replace(/\s+/g, ' ').trim().slice(0, 120) : '',
  };
}

/** Help as drawn: its words and its box. Help must be open. */
function helpFacts() {
  const h = document.querySelector('.curate-help');
  if (!h) return null;
  const b = h.getBoundingClientRect();
  const text = h.innerText || '';
  return {
    text,
    intro: text.split(/\nKeys\n/)[0],
    box: { left: b.left, top: b.top, right: b.right, bottom: b.bottom },
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
  };
}

/** RFC 4180 rows: quoted cells may hold commas, quotes and newlines. */
function parseCsv(text) {
  // Exported CSVs open with three '#' calibration lines; the header follows.
  text = text.split('\n').filter((line) => !line.startsWith('#')).join('\n');
  const rows = [];
  let row = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { row.push(cell); cell = ''; } else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(cell); cell = '';
      if (row.length > 1 || row[0] !== '') rows.push(row);
      row = [];
    } else cell += c;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return { header: rows[0] || [], rows: rows.slice(1) };
}

/** The finite numbers stored for a quantity the page must not print. */
function hiddenValues(summary, growthHidden, eventsHidden) {
  const out = [];
  const push = (name, v) => { if (typeof v === 'number' && Number.isFinite(v)) out.push({ name, v }); };
  const rate = (key) => {
    const r = summary[key];
    if (!r || typeof r !== 'object') return;
    push(key + '.median', r.median);
    if (Array.isArray(r.iqr)) { push(key + '.iqr[0]', r.iqr[0]); push(key + '.iqr[1]', r.iqr[1]); }
    push(key + '.mean', r.mean);
  };
  const freq = (key) => {
    const v = summary[key];
    if (typeof v === 'number') { push(key, v); return; }
    if (!v || typeof v !== 'object') return;
    for (const k of ['point', 'upper', 'lower', 'unexplained_termination_rate', 'backgap_linked_reappearance_rate']) {
      push(key + '.' + k, v[k]);
    }
  };
  if (growthHidden) {
    rate('growth_rate_um_min');
    rate('shrink_rate_um_min');
    push('dynamicity_um_min', summary.dynamicity_um_min);
  }
  if (eventsHidden) {
    freq('catastrophe_freq_per_min');
    freq('catastrophe_freq_per_um');
    freq('rescue_freq_per_min');
  }
  // A zero prints as "0.00" for many unrelated rows; it says nothing here.
  return out.filter((x) => x.v !== 0);
}

/** The forms the page prints a number in, each followed by a rate unit, with
 *  an optional range ("10.0–14.0") or parenthesis ("(SD 2.00)") between. */
function printedForms(v) {
  const forms = new Set([fmtSig(v, 3), Number(v).toFixed(2)]);
  return [...forms].filter((f) => f && f !== 'NaN').map((form) => new RegExp(
    '(^|[^\\d.])' + form.replace(/[.\-]/g, '\\$&') + '(?!\\d)(\\s*[–-]\\s*[\\d.,]+)?(\\s*\\([^)]{0,24}\\))?'
      + '\\s*(µm\\/min|\\/min|\\/µm|µm⁻¹|min⁻¹)'));
}

/** The median of finite values; NaN for none. */
function medianOf(values) {
  const s = values.filter((v) => typeof v === 'number' && Number.isFinite(v)).sort((a, b) => a - b);
  const n = s.length;
  return !n ? NaN : n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
}

/** Every path-speed median the bundle stores or the page could compute. */
function pathSpeedMedians(result, qc) {
  const out = [];
  const push = (name, v) => { if (typeof v === 'number' && Number.isFinite(v) && v !== 0) out.push({ name, v }); };
  const sm = result.summary || {};
  const report = qc.path_speed_report || {};
  push('summary.median_path_speed_um_min', sm.median_path_speed_um_min);
  push('summary.median_speed_um_min', sm.median_speed_um_min);
  push('qc.median_speed_um_min', qc.median_speed_um_min);
  push('path_speed_report.raw_median_um_min', report.raw_median_um_min);
  push('path_speed_report.reportable_median_um_min', report.reportable_median_um_min);
  const tracks = (result.tracks || []).filter((t) => t && t.status !== 'rejected');
  const left = new Set(qc.path_speed_unreliable_track_ids || []);
  push('median speed of the tracks in scope', medianOf(tracks.map((t) => t.mean_speed_um_min)));
  push('median speed of the eligible tracks', medianOf(tracks.filter((t) => !left.has(t.id)).map((t) => t.mean_speed_um_min)));
  return out;
}

/** Where a path-speed median is printed in `text`, at three to four figures
 *  or at full precision. */
function speedHits(text, medians, where) {
  const hits = [];
  for (const { name, v } of medians) {
    const forms = new Set([fmtSig(v, 3), fmtSig(v, 4), v.toFixed(2), v.toFixed(3), String(v)]);
    for (const form of forms) {
      if (new RegExp('(^|[^\\d.])' + form.replace(/[.\-]/g, '\\$&') + '(?![\\d])').test(text)) {
        hits.push(where + ': ' + name + ' as ' + form);
      }
    }
  }
  return hits;
}

/** `qc.trust` as the page must read it: the same rule as `parseTrust`. */
function trustReadable(raw) {
  const STATUSES = ['usable', 'usable_with_caveats', 'withheld', 'not_measured'];
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  for (const q of ['growth_rate', 'event_rates']) {
    const e = raw[q];
    if (!e || typeof e !== 'object' || !STATUSES.includes(e.status)) return false;
    if (typeof e.line !== 'string' || !e.line.trim()) return false;
    const blocking = e.blocking === undefined ? [] : e.blocking;
    if (!Array.isArray(blocking) || (e.status === 'withheld') !== (blocking.length > 0)) return false;
  }
  return Array.isArray(raw.routine_notes);
}

/** Ids of elements a trust line's markup would create if it were parsed. */
function markupIds(trust) {
  return [...new Set([...JSON.stringify(trust || {}).matchAll(/id=\\?"([\w-]+)\\?"/g)].map((m) => m[1]))];
}

for (const { kind, path } of pages) {
  const label = kind + ' ' + path.split('/').pop();
  const bundle = bundleOf(path);
  const qc = bundle.result.qc || {};
  const trust = qc.trust || null;
  const growth = bundle.result.summary && bundle.result.summary.growth_rate_um_min;
  const median = growth && typeof growth === 'object' ? growth.median : null;

  if (kind === 'old') check(!trust, label + ': an old-file page must carry no qc.trust');
  else check(!!trust, label + ': this page kind needs qc.trust in its bundle');
  const readable = trustReadable(trust);
  if (kind === 'unreadable') check(!!trust && !readable, label + ': the bundle\'s qc.trust is readable, so this is not an unreadable page');
  else if (kind !== 'old') check(readable, label + ': the bundle\'s qc.trust cannot be read, so this page is not of its kind');
  if (kind === 'withheld') check(readable && trust.growth_rate.status === 'withheld', label + ': growth rate is not withheld in the bundle');
  if (kind === 'usable' || kind === 'eventswithheld') {
    check(readable && /^usable/.test(trust.growth_rate.status), label + ': growth rate is not usable in the bundle');
  }
  if (kind === 'eventswithheld') check(readable && trust.event_rates.status === 'withheld', label + ': event rates are not withheld in the bundle');
  if (kind === 'notmeasured') check(readable && trust.growth_rate.status === 'not_measured', label + ': growth rate is measured in the bundle');
  // What this page must not print, from the bundle alone.
  const growthHidden = kind === 'unreadable' || (readable && !/^usable/.test(trust.growth_rate.status));
  const eventsHidden = kind === 'unreadable' || (readable && !/^usable/.test(trust.event_rates.status));
  const hidden = hiddenValues(bundle.result.summary || {}, growthHidden, eventsHidden);
  // A calibration that a blocking reason rejects: no speed in µm/min at all,
  // because each is about as wrong as the calibration (107 µm/px gives 1000x).
  const calibrationBlocked = readable && ['growth_rate', 'event_rates'].some((q) =>
    (trust[q].blocking || []).some((r) => r && r.source === 'calibration'));
  if (calibrationBlocked) {
    const sm = bundle.result.summary || {};
    const report = qc.path_speed_report || {};
    for (const [name, v] of [['median_path_speed_um_min', sm.median_path_speed_um_min],
      ['path_speed_report.reportable_median_um_min', report.reportable_median_um_min],
      ['path_speed_report.raw_median_um_min', report.raw_median_um_min]]) {
      if (typeof v === 'number' && Number.isFinite(v) && v !== 0) hidden.push({ name, v });
    }
  }
  if (kind === 'unreadable' || kind === 'eventswithheld' || calibrationBlocked) {
    check(hidden.length > 0, label + ': the bundle stores no number for a hidden quantity, so the search proves nothing');
  }
  const ids = markupIds(trust);
  // Path-speed summaries follow the growth-rate status: hidden beside a rate
  // withheld for any reason but its calibration, and beside an unreadable block.
  const speedHidden = kind === 'unreadable' || (readable && trust.growth_rate.status === 'withheld'
    && trust.growth_rate.blocking.some((r) => !r || r.source !== 'calibration'));
  const speedMedians = pathSpeedMedians(bundle.result, qc);
  if (speedHidden) check(speedMedians.length > 0, label + ': the bundle stores no path-speed median, so the search proves nothing');

  // What the title row's growth chip must show: the stored median only where
  // the page may print it, and a trust word beside it always.
  const status = readable ? trust.growth_rate.status : null;
  const wantPill = kind === 'unreadable' ? 'Status unreadable' : kind === 'old' ? 'Older file' : cap(WORDS[status] || '');
  const wantNumber = kind === 'usable' || kind === 'eventswithheld' ? fmtSig(median, 3) : null;
  const chipChecks = (chip, at, { sameNumber = true } = {}) => {
    if (!check(!!chip, at + ': no growth chip in the title row')) return;
    check(chip.shown && !chip.cut, at + ': the growth chip is hidden or cut off', chip);
    // Inside the window, and clear of the host's own button (top-right 100 x 40).
    check(chip.rect.left >= 0 && chip.rect.top >= 0 && chip.rect.bottom <= chip.innerHeight
      && chip.rect.right <= chip.innerWidth - 100,
    at + ': the growth chip is off the window or under the host\'s top-right corner', [chip.rect, chip.innerWidth]);
    check(!!chip.pill && chip.pill.shown && chip.pill.text === wantPill,
      at + ': the chip\'s trust word is not "' + wantPill + '"', chip.pill);
    if (wantNumber !== null) {
      const numberOk = sameNumber ? chip.num && chip.num.text === wantNumber : chip.num && /^\d+(\.\d+)?$/.test(chip.num.text);
      check(!!chip.num && chip.num.shown && !!numberOk && !!chip.unit && chip.unit.shown && chip.unit.text === 'µm/min',
        at + ': the chip does not show ' + (sameNumber ? 'the stored median ' + wantNumber : 'a growth rate') + ' in µm/min', [chip.num, chip.unit]);
    } else {
      check(!(chip.num && chip.num.shown) && !(chip.unit && chip.unit.shown) && !/\d\s*µm\/min/.test(chip.text),
        at + ': the chip prints a number beside a "' + wantPill + '" growth rate', chip.text);
    }
    // The accessible name carries every visible word, in order.
    const aria = chip.aria.toLowerCase();
    if (kind === 'withheld') {
      const roomForLabel = chip.innerWidth >= 580 && chip.innerHeight >= 560;
      check(!!chip.label?.shown === roomForLabel && aria.startsWith('growth rate withheld for this run'),
        at + ': the withheld chip does not preserve the compact header and its full accessible name', chip);
    }
    const words = [chip.label && chip.label.shown ? chip.label.text : '', chip.num && chip.num.shown ? chip.num.text : '',
      chip.unit && chip.unit.shown ? chip.unit.text : '', chip.pill ? chip.pill.text : ''].filter(Boolean);
    let from = 0;
    let ordered = true;
    for (const w of words) {
      const i = aria.indexOf(w.toLowerCase(), from);
      if (i < 0) { ordered = false; break; }
      from = i + w.length;
    }
    check(ordered && aria.length > 0, at + ': the chip\'s accessible name does not carry its visible words in order', [words, chip.aria]);
  };
  // The status line fits its box, stays inside the window and stays clear of
  // the host's own button (the top-right 100 x 40 px).
  const statusChecks = async (page, at) => {
    const st = await page.evaluate(statusFacts);
    if (!check(st.present, at + ': no status line')) return;
    check(!st.cut.length, at + ': the status line or the picked track\'s actions are cut off', [st.cut, st.text]);
    check(!st.outside.length, at + ': a status-line part is outside the window', st.outside);
    check(!st.corner.length, at + ': a status-line part is under the host\'s top-right corner', st.corner);
    check(!st.beyond.length, at + ': a status-line part runs past the end of its box', st.beyond);
  };
  // Help says what the page is, before the keys, and is drawn whole.
  const helpChecks = async (page, at) => {
    await P.openHelp(page);
    const help = await page.evaluate(helpFacts);
    if (check(!!help, at + ': Help did not open')) {
      check(help.box.left >= -1 && help.box.top >= -1 && help.box.right <= help.innerWidth + 1 && help.box.bottom <= help.innerHeight + 1,
        at + ': Help is not drawn whole inside the window', [help.box, help.innerWidth, help.innerHeight]);
      check(/^What am I looking at\?/.test(help.text) && /[Gg]rowth rate/.test(help.text),
        at + ': Help does not open with what the page shows', help.text.slice(0, 200));
      const words = (s) => s.split(/\s+/).filter((w) => /\p{L}/u.test(w)).length;
      // Check the 120-word limit for the opening section and the 200-word limit for Help
      // including the mark and edit controls.
      check(words(help.intro) < 120, at + ': the part of Help before the keys runs to ' + words(help.intro) + ' words', words(help.intro));
      check(words(help.text) < 200, at + ': Help runs to ' + words(help.text) + ' words', words(help.text));
    }
    await page.keyboard.press('Escape');
    await page.waitForTimeout(100);
  };

  // ── every panel size: the answer is in the title row, the page does not
  // scroll, no tiny type, and with Results open the whole block is on screen.
  for (const [w, h] of SIZES) {
    const at = `${label} ${w}x${h}`;
    const { context, page, errors } = await open(path, w, h);
    const closed = await page.evaluate(layout);
    const scrolled = await P.pageScrolls(page);
    check(!scrolled.x && !scrolled.y, `${at}: the page scrolls (drawer closed)`, scrolled.dims);
    check(closed.smallest >= 13, `${at}: text below 13 px`, [closed.smallest, closed.smallestText]);
    chipChecks(await P.titleChip(page), at + ' drawer closed');
    await statusChecks(page, at + ' at rest');
    // The image, the tools to act on it and the frame slider are all on screen
    // (what the old "transport is not sticky in a short window" check guarded).
    const parts = await page.evaluate(() => {
      const r = (sel) => {
        const e = document.querySelector(sel);
        if (!e) return null;
        const b = e.getBoundingClientRect();
        return { left: b.left, top: b.top, right: b.right, bottom: b.bottom };
      };
      return { toolstrip: r('.toolstrip'), stage: r('.stage'), slider: r('.slider-row'), w: window.innerWidth, h: window.innerHeight };
    });
    for (const part of ['toolstrip', 'stage', 'slider']) {
      if (check(!!parts[part], `${at}: no ${part} on the page`)) {
        const b = parts[part];
        check(b.left >= -1 && b.top >= -1 && b.right <= parts.w + 1 && b.bottom <= parts.h + 1,
          `${at}: the ${part} is not all on screen`, [b, parts.w, parts.h]);
      }
    }
    await helpChecks(page, at);
    // Results opens: the title row keeps its number and word, the block is whole.
    await P.openTab(page, 'summary');
    chipChecks(await P.titleChip(page), at + ' Results open');
    const opened = await page.evaluate(layout);
    if (check(!!opened.head, `${at}: no result block in the Results tab`)) {
      check(opened.head.top >= 0 && opened.head.bottom <= opened.innerHeight
        && opened.head.left >= 0 && opened.head.right <= opened.innerWidth,
      `${at}: the result headline is not on screen with Results open`, opened.head);
    }
    await P.openSections(page);
    const full = await page.evaluate(layout);
    check(full.smallest >= 13, `${at}: text below 13 px with Results and its sections open`, [full.smallest, full.smallestText]);
    const drawn = await page.evaluate(plotFacts);
    if (check(drawn.plots > 0, `${at}: the Plots section has no plot`)) {
      check(drawn.crisp, `${at}: a plot is not drawn at its width`, drawn.widths);
      check(drawn.inside && drawn.widths.every(([css]) => css <= w), `${at}: a plot is wider than the window`, drawn.widths);
    }
    check(!drawn.sideways && !drawn.paneSideways, `${at}: Results scrolls sideways`, drawn);
    const scrolledOpen = await P.pageScrolls(page);
    check(!scrolledOpen.x && !scrolledOpen.y, `${at}: the page scrolls with Results open`, scrolledOpen.dims);
    // A picked track gives the status line its longest content: the track, its
    // frames and rate, and three actions.
    await P.openTab(page, 'tracks');
    const pickRow = page.locator('div.tr[data-id]').first();
    if (check(await pickRow.count() === 1, `${at}: no table row to pick a track by`)) {
      await pickRow.click({ force: true });
      await page.waitForTimeout(200);
      await P.closeDrawer(page);
      await statusChecks(page, at + ' with a track picked');
    }
    check(!errors.length, `${at}: page errors`, errors);
    await context.close();
  }

  // ── 660 x 725: what the title row, the Results block and its sections say
  const { context, page, errors } = await open(path, 660, 725);
  // A click on the growth chip opens the drawer at Results.
  const chipButton = page.locator('.hdr .growth-chip');
  if (check(await chipButton.count() === 1, label + ': no growth chip to click')) {
    await chipButton.click();
    await page.waitForTimeout(200);
    check(await P.drawerOpen(page) && (await page.locator('#tab-summary').getAttribute('aria-selected')) === 'true',
      label + ': a click on the growth chip does not open Results');
  }
  await P.openTab(page, 'summary');
  const seen = await page.evaluate(() => {
    const text = (sel) => (document.querySelector(sel)?.innerText || '').trim();
    return {
      block: text('.result-block'),
      blockAll: (document.querySelector('.result-block')?.textContent || '').trim(),
      blockOld: !!document.querySelector('.result-block.old'),
      value: text('.result-block .rb-value'),
      blockLines: (() => {
        const b = document.querySelector('.result-block');
        if (!b) return 99;
        let n = 0;
        for (const e of b.querySelectorAll(':scope > .rb-head, :scope > .rb-line, :scope > .rb-body > *')) {
          if (e.closest('[hidden]') || !e.getBoundingClientRect().height) continue;
          const h = e.getBoundingClientRect().height;
          if (e.classList.contains('rb-head')) { n += h > 48 ? 2 : 1; continue; }
          const cs = getComputedStyle(e);
          const lh = parseFloat(cs.lineHeight) || 1.45 * parseFloat(cs.fontSize);
          n += Math.max(1, Math.round(h / Math.max(lh, 24)));
        }
        return n;
      })(),
    };
  });
  check(!errors.length, label + ': page errors at 660x725', errors);
  // The theme button and the display switches are in the Layers popover.
  await P.openLayers(page);
  const layers = await page.evaluate(() => {
    const b = document.querySelector('.layers-pop button.theme-toggle');
    return {
      theme: b ? { aria: b.getAttribute('aria-label'), text: b.textContent.trim() } : null,
      // A toggle's accessible name must start with the words it shows.
      unnamedToggles: [...document.querySelectorAll('.layers-pop button.tog')]
        .filter((t) => t.hasAttribute('aria-label')
          && !t.getAttribute('aria-label').startsWith(t.textContent.trim()))
        .map((t) => t.getAttribute('aria-label')),
    };
  });
  await P.closeLayers(page);
  if (check(!!layers.theme, label + ': no theme toggle in the Layers popover')) {
    check(layers.theme.aria === null && /^(Dark|Light) theme$/.test(layers.theme.text),
      label + ': the theme button must be named by its visible words', layers.theme);
  }
  check(!layers.unnamedToggles.length, label + ': display toggles carry names other than their words', layers.unnamedToggles);
  await P.openTab(page, 'summary');

  if (kind === 'unreadable') {
    check(seen.value === 'status unreadable', label + ': the block headline is not "status unreadable"', seen.value);
    check(/cannot be read/.test(seen.block) && !/predates/.test(seen.block),
      label + ': the block does not say the trust status cannot be read, or says the file predates it', seen.block);
    check(/\b\d+ flags?\b|No flags/.test(seen.block), label + ': an unreadable block lost its flag count', seen.block);
  } else if (kind === 'old') {
    check(seen.blockOld && /predates mtrack’s trust status/.test(seen.block),
      label + ': the old-file sentence is missing', seen.block);
    check(/\b\d+ flags?\b|No flags/.test(seen.block), label + ': an old file lost its flag count', seen.block);
  }
  if (kind === 'usable' || kind === 'eventswithheld') {
    const want = fmtSig(median, 3);
    check(seen.value.startsWith(want) && /µm\/min/.test(seen.value),
      label + ': the block does not show the stored median ' + want, seen.value);
    const nSeg = growth.n;
    const nTr = growth.n_tracks_contributing;
    // "of K" names the analysed tracks the header counts, once, when more than M.
    const nAn = bundle.result.summary.n_tracks_analysed;
    const whole = Number.isFinite(nAn) && nAn > nTr ? ' of ' + nAn + ' tracks' : ' tracks?';
    check(new RegExp('^' + nSeg + ' segments? in ' + nTr + whole + ' · IQR ' + fmtSig(growth.iqr[0], 3).replace('.', '\\.')
      + '–' + fmtSig(growth.iqr[1], 3).replace('.', '\\.') + '$', 'm').test(seen.block),
      label + ': line 2 is not "N segments in M [of K] tracks · IQR a–b" with the stored values', seen.block);
    // Line 3: the event-rate status in words; a withheld one keeps its reason in the block.
    // A comet run names its one event rate with the word the key under the movie uses.
    const evName = /^Comet disappearance rate\b/.test(trust.event_rates.line) ? 'Disappearances' : 'Events';
    check(seen.block.includes(evName + ': ' + WORDS[trust.event_rates.status]),
      label + ': the event-rate status is not on line 3 as "' + evName + ': …"', seen.block);
    if (kind === 'eventswithheld') {
      const rest = trust.event_rates.line.slice(trust.event_rates.line.indexOf(': ') + 2);
      check(seen.blockAll.toLowerCase().includes(rest.toLowerCase()), label + ': the event-rate reason is missing', seen.blockAll);
    }
    check(!/^Calibration |State th(is|ese) caveats?|Read the verdict|Hide details|Median of \d/m.test(seen.block),
      label + ': a sentence the block no longer carries is back', seen.block);
    check(seen.blockLines <= 3, label + ': the result block is more than three lines at 1280x720', seen.blockLines);
    const blockWords = seen.block.split(/\s+/).filter((w) => /\p{L}/u.test(w)).length;
    check(blockWords <= 30, label + ': the result block shows more than 30 words', blockWords);
    // Opened, each caveat reads whole: none is cut off with an ellipsis.
    const cav = await page.evaluate(() => {
      const b = document.querySelector('.result-block .rb-cav');
      if (!b) return null;
      b.click();
      const items = [...document.querySelectorAll('.result-block .rb-notes li')]
        .filter((li) => li.getBoundingClientRect().height)
        .map((li) => ({ text: li.textContent.slice(0, 40), cut: li.scrollWidth > li.clientWidth + 1 }));
      b.click();
      return items;
    });
    if (cav) check(cav.length && cav.every((c) => !c.cut), label + ': an opened caveat is cut off at 1280x720', cav);
  }
  if (kind === 'withheld' || kind === 'notmeasured') {
    check(seen.value === WORDS[status], label + ': the block headline is not the status word', seen.value);
    // The reason is clamped to two lines, so the block may take four.
    check(seen.blockLines <= 4, label + ': the withheld block is more than four lines at 1280x720', seen.blockLines);
    const after = trust.growth_rate.line.slice(trust.growth_rate.line.indexOf(': ') + 2);
    const lead = kind === 'withheld' ? after.split('; ', 1)[0] : after;
    check(seen.block.toLowerCase().includes(lead.toLowerCase().slice(0, 60)),
      label + ': the trust line is not in the block', seen.block);
    if (kind === 'withheld') {
      check(seen.block.includes('for this run'), label + ': the withheld status has no run scope');
      const link = page.locator('.result-block').getByRole('button', { name: 'Why? Growth rate QC details', exact: true });
      check(await link.count() === 1 && await link.innerText() === 'Why?',
        label + ': the result has no compact link to the growth checks');
    }
  }

  // The Results tab: the statistics and flags (a section), the verdict behind
  // a closed disclosure.
  const tabName = await page.evaluate(() => document.querySelector('#tab-summary')?.textContent.trim() || '');
  check(tabName === 'Results', label + ': the third tab is not named "Results"', tabName);
  await P.openSections(page);
  const summary = await page.evaluate(() => {
    const pane = document.querySelector('#pane-summary');
    const table = pane.querySelector('table.dstat');
    const cols = table ? [...table.querySelectorAll('thead th')].map((th) => ({
      name: th.querySelector('.st-name')?.textContent || '',
      chip: th.querySelector('.st-chip')?.textContent || '',
    })) : [];
    const cell = (stat, col) => table?.querySelector('tr[data-stat="' + stat + '"] td[data-col="' + col + '"]')?.textContent ?? null;
    const growthCells = {};
    for (const stat of ['n', 'median', 'q25', 'q75', 'mean', 'sd', 'min', 'max']) growthCells[stat] = cell(stat, 'growth_rate_um_min');
    const speedCells = {};
    for (const stat of ['n', 'median', 'q25', 'q75', 'mean', 'sd', 'min', 'max']) speedCells[stat] = cell(stat, 'path_speed');
    const ev = pane.querySelector('.sec-events');
    const titled = [...pane.querySelectorAll('table th')].filter((th) => th.textContent.trim());
    const verdictBox = pane.querySelector('details.sec-verdict');
    return {
      hasTable: !!table,
      cols,
      growthCells,
      speedCells,
      // The path-speed column and the notes under the table; the other
      // columns can hold the same digits by chance (an SD of 14.7 s).
      descText: [...pane.querySelectorAll('.sec-desc td[data-col="path_speed"], .sec-desc .st-foot')]
        .map((n) => n.innerText).join('\n'),
      evRows: ev ? [...ev.querySelectorAll('.evtab tbody tr')].map((tr) => ({
        label: tr.querySelector('th')?.textContent || '',
        value: [...tr.querySelectorAll('td')].map((td) => td.textContent).join(' '),
      })) : [],
      hasEvents: !!ev,
      tablesText: [...pane.querySelectorAll('.sec-desc, .sec-events')].map((n) => n.innerText).join('\n'),
      evText: ev ? ev.innerText : '',
      untitled: titled.filter((th) => !th.title).map((th) => th.textContent.trim()),
      longTitles: titled.filter((th) => th.title && th.title.split(/\s+/).length > 12).map((th) => th.title),
      groups: [...pane.querySelectorAll('.flag-group')].map((g) => g.textContent),
      cards: [...pane.querySelectorAll('.sec-flags .flag')].map((c) => ({
        code: c.querySelector('.code')?.textContent,
        tag: c.querySelector('.flag-tag')?.textContent || '',
        group: (() => {
          let n = c.previousElementSibling;
          while (n && !n.classList.contains('flag-group')) n = n.previousElementSibling;
          return n ? n.textContent : '';
        })(),
      })),
      verdict: verdictBox?.querySelector('.verdict')?.textContent || '',
      verdictAttr: verdictBox?.querySelector('.verdict')?.getAttribute('title') || '',
      verdictOpen: verdictBox ? verdictBox.open : null,
      verdictTitle: verdictBox?.querySelector('summary')?.textContent || '',
      glosses: pane.querySelectorAll('dd.gloss').length,
      text: pane.innerText,
    };
  });
  check(summary.hasTable, label + ': the Stats tab has no descriptive-statistics table');
  if (kind === 'withheld') {
    const explanation = page.locator('.sec-desc .st-withheld');
    const metrics = speedHidden ? 'Growth rate and summary path speed' : 'Growth rate';
    check((await explanation.innerText()).includes(metrics + ' ' + (speedHidden ? 'are' : 'is') + ' withheld for this run.'),
      label + ': the Statistics explanation does not say which summaries are withheld');
    await explanation.getByRole('button', { name: 'Growth rate QC details' }).press('Enter');
    await page.waitForFunction(() => document.activeElement.matches('[data-growth-blocking-check], .sec-flags'));
    const focused = await page.evaluate(() => ({
      code: document.activeElement.dataset.growthBlockingCheck,
      detail: document.activeElement.querySelector('details')?.open,
      assessment: document.activeElement.querySelector('.msg')?.textContent,
      evidence: document.activeElement.querySelector('details summary')?.textContent,
    }));
    const first = trust.growth_rate.blocking[0];
    if (first.source !== 'flag' || qc.flags?.some((flag) => flag.code === first.code)) {
      check(focused.code === first.code && focused.detail !== false,
        label + ': the first growth blocking check is not focused and expanded', focused);
    }
    if (first.code === 'linking_too_permissive' && qc.flags?.some((flag) => flag.code === first.code)) {
      check(focused.assessment === lineAfterStatus(trust.growth_rate.line) && focused.evidence === 'Evidence',
        label + ': the linking check does not show the run-specific assessment above its evidence', focused);
    }
  }
  check(summary.cols[0] && summary.cols[0].name === 'Growth rate', label + ': Growth rate is not the first column', summary.cols);
  check(!summary.glosses, label + ': a gloss sentence is back on the Stats tab', summary.glosses);
  check(!summary.untitled.length, label + ': a table label has no tooltip', summary.untitled);
  check(!summary.longTitles.length, label + ': a table tooltip runs past 12 words', summary.longTitles);
  if (qc.verdict) {
    check(summary.verdictTitle === 'Full QC verdict' && summary.verdictOpen === false,
      label + ': the verdict is not behind a closed "Full QC verdict" disclosure', [summary.verdictTitle, summary.verdictOpen]);
    if (kind !== 'unreadable') {
      // A person reads the codes as words ("many_short_tracks" is "many short
      // tracks"); the tooltip keeps the text as stored, for
      // a developer.
      const asWords = qc.verdict.trim().replace(/\b[a-z0-9]+(?:_[a-z0-9]+)+\b/g, (c) => c.replace(/_/g, ' '));
      check(summary.verdict === asWords, label + ': the verdict paragraph is not in Results, with its codes written as words');
      check(summary.verdictAttr.trim() === qc.verdict.trim(), label + ': the verdict\'s tooltip is not the stored verdict as written', summary.verdictAttr.slice(0, 120));
    }
  }
  check(!/QC-qualified|Raw median path speed|Expected step @/.test(summary.text), label + ': an old jargon label is back');
  // The growth column: the stored statistics when the rate is shown, a dash
  // in every cell and the status word under the header when it is not.
  const growthIsShown = !growthHidden && median !== null && median !== undefined;
  if (growthIsShown && summary.cols[0]) {
    const g = growth;
    const want = { median: fmtSig(g.median, 3), mean: fmtSig(g.mean, 3), sd: fmtSig(g.sd, 3) };
    if (Array.isArray(g.iqr)) { want.q25 = fmtSig(g.iqr[0], 3); want.q75 = fmtSig(g.iqr[1], 3); }
    for (const [stat, v] of Object.entries(want)) {
      if (v === '—') continue;
      check(summary.growthCells[stat] === v, label + ': the growth ' + stat + ' cell is not the stored value ' + v, summary.growthCells);
    }
    check((summary.growthCells.n || '').startsWith(String(g.n) + ' segment'),
      label + ': the growth n cell is not the stored segment count', summary.growthCells.n);
    check(!summary.cols[0].chip, label + ': a shown growth column carries a status chip', summary.cols[0]);
  }
  if (growthHidden && summary.cols[0]) {
    const cells = Object.values(summary.growthCells);
    check(cells.length === 8 && cells.every((c) => c === '—'), label + ': a hidden growth column prints a value', summary.growthCells);
    const word = kind === 'unreadable' ? 'status unreadable' : WORDS[status];
    check(summary.cols[0].chip === word, label + ': the hidden growth column does not carry its status word', summary.cols[0]);
  }
  // The path-speed column: a dash in every cell and the growth status word
  // under its header beside a withheld rate; numbers otherwise.
  const speedCol = summary.cols.find((c) => c.name === 'Path speed');
  if (check(!!speedCol, label + ': the Stats table has no Path speed column', summary.cols)) {
    const cells = Object.values(summary.speedCells);
    if (speedHidden) {
      check(cells.length === 8 && cells.every((c) => c === '—'), label + ': a hidden path-speed column prints a value', summary.speedCells);
      const word = kind === 'unreadable' ? 'status unreadable' : WORDS[status];
      check(speedCol.chip === word, label + ': the hidden path-speed column does not carry the growth status word', speedCol);
      const hits = speedHits(summary.descText, speedMedians, 'Stats table');
      check(!hits.length, label + ': the Stats table prints a path-speed median beside a withheld rate', hits);
      check(!/zigzag|median of all/i.test(summary.descText), label + ': the zigzag footnote states a path-speed median', summary.descText.slice(-200));
    } else if (kind === 'usable' || kind === 'old') {
      check(/^\d/.test(summary.speedCells.median || '') && !speedCol.chip,
        label + ': a shown path-speed column has no median or carries a chip', [summary.speedCells, speedCol]);
    }
  }
  if (kind === 'unreadable' || kind === 'old') {
    check(!summary.groups.length, label + ': flags must stay ungrouped here', summary.groups);
  } else {
    const blockingGrowth = new Set(trust.growth_rate.blocking.map((r) => r.code));
    for (const card of summary.cards) {
      if (blockingGrowth.has(card.code)) {
        check(card.group.startsWith('Growth rate ·') && card.tag === 'withholds the growth rate',
          label + ': a blocking reason is not in the growth group with its tag', card);
      }
      if ((trust.routine_notes || []).includes(card.code)) {
        check(card.group.startsWith('Notes ·'), label + ': a routine note is not grouped as one', card);
      }
    }
    // What withholds comes first in its group.
    const growthCards = summary.cards.filter((c) => c.group.startsWith('Growth rate ·'));
    const firstPlain = growthCards.findIndex((c) => !c.tag);
    const lastTagged = growthCards.map((c) => !!c.tag).lastIndexOf(true);
    check(firstPlain < 0 || lastTagged < firstPlain, label + ': a blocking flag follows a caveat', growthCards);
    if (trust.growth_rate.blocking.length) {
      check(summary.cards.some((c) => c.tag), label + ': no flag says it withholds the growth rate');
    }
  }

  // The copy buttons, through a recording clipboard: the text they produce,
  // and nothing the page must not print.
  const copied = await page.evaluate(async () => {
    const got = [];
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true, value: { writeText: async (t) => { got.push(t); } },
    });
    const btn = (name) => [...document.querySelectorAll('#pane-summary .stats-tools button')]
      .find((b) => b.textContent.trim() === name) || null;
    const table = btn('Copy table');
    const rates = btn('Copy growth rates');
    const out = { table: null, rates: null, tableBtn: !!table, ratesBtn: !!rates, ratesDisabled: rates ? rates.disabled : null,
      ratesTitle: rates ? rates.title : '', label: '' };
    if (table) { table.click(); await new Promise((r) => setTimeout(r, 50)); out.table = got.pop() ?? null; out.label = table.textContent; }
    if (rates && !rates.disabled) { rates.click(); await new Promise((r) => setTimeout(r, 50)); out.rates = got.pop() ?? null; }
    return out;
  });
  if (check(copied.tableBtn && copied.ratesBtn, label + ': the Stats tab lacks Copy table or Copy growth rates', copied)) {
    check(copied.label === 'Copied', label + ': Copy table does not say "Copied"', copied.label);
    const lines = (copied.table || '').trim().split('\n').map((l) => l.split('\t'));
    check(lines.length === 9 && lines[0][0] === 'statistic' && lines[0][1] === 'growth rate (µm/min)',
      label + ': the copied table is not a header row and eight statistic rows', lines.slice(0, 2));
    const medianRow = lines.find((l) => l[0] === 'Median') || [];
    if (growthIsShown) {
      check(Number(medianRow[1]) === Number(growth.median), label + ': the copied median is not the stored one at full precision', medianRow);
      const rateLines = (copied.rates || '').trim().split('\n');
      check(rateLines[0] === 'growth rate (µm/min)' && rateLines.length > 1 && rateLines.slice(1).every((v) => Number.isFinite(Number(v))),
        label + ': Copy growth rates is not a header and one rate per line', rateLines.slice(0, 3));
      check(rateLines.length - 1 === growth.n, label + ': Copy growth rates does not give one line per stored segment',
        [rateLines.length - 1, growth.n]);
    }
    if (growthHidden) {
      check(medianRow[1] === '' && lines.slice(1).every((l) => l[1] === ''), label + ': the copied table fills a hidden growth column', lines);
      const word = kind === 'unreadable' ? 'status unreadable' : WORDS[status];
      check(copied.ratesDisabled === true && copied.ratesTitle === 'Growth rate ' + word,
        label + ': Copy growth rates is not disabled with the status as its title', copied);
    }
    // No hidden number, at any precision, in either clipboard text.
    const clip = [copied.table || '', copied.rates || ''].join('\n');
    const nums = (clip.match(/-?\d+(\.\d+)?(e-?\d+)?/g) || []).map(Number);
    const clipLeaks = hidden.filter(({ v }) => nums.some((n) => Math.abs(n - v) <= 1e-9 * Math.max(1, Math.abs(v))));
    check(!clipLeaks.length, label + ': the clipboard carries a number the page must not print', clipLeaks);
    if (speedHidden) {
      const at = lines[0].findIndex((h) => /^path speed /.test(h));
      check(at > 0 && lines.slice(1).every((l) => l[at] === ''), label + ': the copied table fills a hidden path-speed column', lines);
      const speedLeaks = speedMedians.filter(({ v }) => nums.some((n) => Math.abs(n - v) <= 1e-9 * Math.max(1, Math.abs(v))));
      check(!speedLeaks.length, label + ': the clipboard carries a path-speed median beside a withheld rate', speedLeaks);
    }
  }
  // Without a clipboard API the text appears in a selectable box.
  const fallback = await page.evaluate(async () => {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
    const table = [...document.querySelectorAll('#pane-summary .stats-tools button')].find((b) => /^Copy table|^Copied/.test(b.textContent.trim()));
    if (!table) return null;
    table.click();
    await new Promise((r) => setTimeout(r, 50));
    const box = document.querySelector('#pane-summary .copy-box');
    return box ? { hidden: box.hidden, text: box.querySelector('textarea')?.value || '' } : null;
  });
  check(!!fallback && fallback.hidden === false && fallback.text.startsWith('statistic\t'),
    label + ': without a clipboard API the table text is not shown in a box', fallback);

  // Plots, the second section of Results (opened above): the growth dot plot
  // first, one mark per growth segment, its median line only where the growth
  // rate is shown; a hidden median is not printed in the section's text,
  // titles or labels.
  await page.waitForTimeout(250);
  const plots = await page.evaluate(() => {
    const pane = document.querySelector('#pane-summary .plots-sec');
    const dots = pane ? pane.querySelector('canvas.plot[data-plot="rate-dots"]') : null;
    return {
      first: pane?.querySelector('.sec h2')?.textContent || '',
      text: pane?.innerText || '',
      attrs: pane ? [pane, ...pane.querySelectorAll('*')]
        .flatMap((e) => [e.getAttribute('title'), e.getAttribute('aria-label')]).filter(Boolean).join('\n') : '',
      firstIsDots: !!dots && pane.querySelector('canvas.plot') === dots,
      dots: dots ? {
        growth: dots.getAttribute('data-growth-marks'),
        summary: dots.getAttribute('data-summary-marks'),
        aria: dots.getAttribute('aria-label') || '',
      } : null,
      heights: pane ? [...pane.querySelectorAll('canvas.plot')].map((c) => c.clientHeight) : [],
      speed: pane ? [...pane.querySelectorAll('.plot-sec')].filter((sec) => /speed/i.test(sec.querySelector('h2')?.textContent || ''))
        .map((sec) => [sec.innerText, ...[sec, ...sec.querySelectorAll('*')].flatMap((e) => [e.getAttribute('title'), e.getAttribute('aria-label')])]
          .filter(Boolean).join('\n')).join('\n') : '',
    };
  });
  const growthSegs = growthSegmentCount(bundle.result);
  if (median !== null && median !== undefined && growthSegs > 0) {
    check(/^Growth (rate|and shrink rates)$/.test(plots.first), label + ': Plots does not lead with the growth rate plot', plots.first);
    if (check(plots.firstIsDots && !!plots.dots, label + ': Plots has no growth dot plot as its first plot')) {
      check(Number(plots.dots.growth) === growthSegs,
        label + ': the dot plot draws ' + plots.dots.growth + ' growth marks for ' + growthSegs + ' growth segments');
      check(plots.dots.summary === (growthHidden ? 'none' : 'drawn'),
        label + ': the dot plot ' + (growthHidden ? 'draws a median line for a hidden growth rate' : 'draws no median line'), plots.dots);
      check(/one dot per segment/.test(plots.dots.aria), label + ': the dot plot has no accessible name', plots.dots.aria);
    }
  }
  if (speedHidden && check(!!plots.speed, label + ': the Plots tab has no speed plot, so its caption went unchecked')) {
    const hits = speedHits(plots.speed, speedMedians, 'Plots speed caption');
    check(!hits.length, label + ': the speed plot states a path-speed median beside a withheld rate', hits);
    const word = kind === 'unreadable' ? 'status unreadable' : WORDS[status];
    check(plots.speed.includes('median ' + word) && !/reportable|without \d+ zigzag|median \d/.test(plots.speed),
      label + ': the speed plot caption does not say "median ' + word + '" or states a median', plots.speed.slice(0, 300));
  }
  // The floor is plots.js PLOT_H_MIN. It was 220 px until the fit began
  // sizing the first two plots to show whole in the pane (about 153 px at
  // 1440 x 900 under the two-line page header).
  if (check(plots.heights.length > 0, label + ': the Plots tab has no plot')) {
    check(plots.heights.every((hh) => hh >= 150), label + ': a plot is shorter than 150 px', plots.heights);
  }

  if (kind === 'withheld' || kind === 'notmeasured') {
    const forms = [fmtSig(median, 3), Number(median).toFixed(2)].filter((s) => s && s !== 'NaN');
    const hits = [];
    for (const form of forms) {
      const re = new RegExp('(^|[^\\d.])' + form.replace('.', '\\.') + '\\s*µm/min');
      if (re.test(seen.block)) hits.push('result block: ' + form);
      if (re.test(summary.tablesText)) hits.push('Stats tables: ' + form);
      if (re.test(plots.text)) hits.push('Plots: ' + form);
      if (re.test(plots.attrs)) hits.push('Plots titles and labels: ' + form);
      if (plots.attrs.includes('median ' + form) || plots.text.includes('median ' + form)) hits.push('Plots median: ' + form);
    }
    check(!hits.length, label + ': the withheld median is printed as a result', hits);
    check(/median (withheld|not measured)/.test(plots.text) || !/growth/i.test(plots.first),
      label + ': the Plots growth key does not say the median is withheld', plots.text.slice(0, 300));
  }
  // Dynamicity follows the growth-rate status and the time in each state the
  // event-rate status (docs/CONTRACT.md, "Trust per quantity"). A hidden one
  // keeps its row, with the status word in place of the number.
  if (readable) {
    const hiddenStatus = (entry) => entry.status === 'withheld' || entry.status === 'not_measured';
    const s = bundle.result.summary || {};
    const pct = s.percent_time && typeof s.percent_time === 'object' ? s.percent_time : null;
    const hasPct = !!pct && ['growth', 'pause', 'shrink'].some((k) => Number.isFinite(pct[k]));
    if (hasPct && summary.hasEvents && hiddenStatus(trust.event_rates)) {
      const row = summary.evRows.find((r) => r.label === 'Time in state');
      check(row && row.value === WORDS[trust.event_rates.status],
        label + ': the Events table has no "Time in state" row with the event-rate status word', summary.evRows);
      check(!/\b(growth|pause|shrink) \d+(\.\d+)?%/.test(summary.evText),
        label + ': the Stats tab prints the time in each state while the event rates are '
        + trust.event_rates.status, summary.evText.slice(0, 400));
    }
    if (s.transition_counts && typeof s.transition_counts === 'object' && summary.hasEvents
        && hiddenStatus(trust.event_rates)) {
      check(!/Transitions, from row to column/.test(summary.evText),
        label + ': the Stats tab prints the transition table while the event rates are '
        + trust.event_rates.status);
    }
    if (Number.isFinite(s.dynamicity_um_min) && summary.hasEvents && hiddenStatus(trust.growth_rate)) {
      const row = summary.evRows.find((r) => r.label === 'Dynamicity');
      check(!row || row.value === WORDS[trust.growth_rate.status],
        label + ': the Stats tab prints dynamicity while the growth rate is ' + trust.growth_rate.status, row);
    }
  }
  if (kind === 'unreadable') {
    check(/median status unreadable/.test(plots.text) || !/growth/i.test(plots.first),
      label + ': the Plots growth key does not say the status is unreadable', plots.text.slice(0, 300));
    if (median !== null && median !== undefined) {
      const form = fmtSig(median, 3);
      check(!plots.text.includes('median ' + form) && !plots.attrs.includes('median ' + form),
        label + ': the Plots tab prints the median of an unreadable status', form);
    }
  }

  // ── behaviour on the movie
  // An edit key with nothing picked says why it did nothing, and changes
  // nothing. (The old Curate mode's disabled Reject said "Select a track
  // first"; edits are live now and the key answers in the status line.)
  await P.closeDrawer(page);
  await page.evaluate(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); });
  const chipBefore = (await P.titleChip(page)).text;
  await page.keyboard.press('x');
  await page.waitForTimeout(250);
  const refusedEdit = await P.statusLine(page);
  check(/^Pick a track first/.test(refusedEdit.say),
    label + ': Reject (x) with nothing picked does not say to pick a track first', refusedEdit);
  check((await P.titleChip(page)).text === chipBefore, label + ': Reject with nothing picked changed the title row');

  const detectionsInBundle = Array.isArray(bundle.result.detections) ? bundle.result.detections.length
    : bundle.result.detections && Array.isArray(bundle.result.detections.frame)
      ? bundle.result.detections.frame.length : 0;
  if (detectionsInBundle) {
    await P.openLayers(page);
    const hasDetections = await P.layerToggle(page, 'Detections').count() === 1;
    await P.closeLayers(page);
    if (check(hasDetections, label + ': no Detections toggle in Layers on a page with detections')) {
      // Only the detections on the movie: Comets and Tails off.
      await P.setLayer(page, 'Comets', false);
      await P.setLayer(page, 'Tails', false);
      await page.waitForTimeout(150);
      const stageBefore = await page.evaluate(() => document.querySelector('.stage').getBoundingClientRect().height);
      await P.setLayer(page, 'Detections', true);
      await page.waitForTimeout(300);
      const shown = await page.evaluate((hex) => {
        const want = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
        // Read detection pixels from the overlay canvas under the marks canvas.
        const canvas = document.querySelector('.stage canvas.overlay');
        const ctx = canvas.getContext('2d');
        const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        const W = canvas.width;
        const H = canvas.height;
        const mask = new Uint8Array(W * H);
        let near = 0;
        for (let i = 0, j = 0; i < data.length; i += 4, j++) {
          if (data[i + 3] > 128 && Math.abs(data[i] - want[0]) < 40 && Math.abs(data[i + 1] - want[1]) < 40
              && Math.abs(data[i + 2] - want[2]) < 40) { near++; mask[j] = 1; }
        }
        // A stroke at least 2 px wide: a mark pixel with a mark pixel beside
        // it both along and across the line. A 1 px outline has almost none.
        let thick = 0;
        for (let y = 1; y < H - 1; y++) {
          for (let x = 1; x < W - 1; x++) {
            const j = y * W + x;
            if (mask[j] && (mask[j - 1] || mask[j + 1]) && (mask[j - W] || mask[j + W])) thick++;
          }
        }
        return {
          near,
          thick,
          key: document.querySelector('.stage-note .det-count')?.textContent || '',
          // Turning the layer on must not resize the movie.
          stageHeight: document.querySelector('.stage').getBoundingClientRect().height,
        };
      }, DETECTION_COLOR);
      const m = shown.key.match(/^([\d,]+) detections? in this frame$/);
      if (check(!!m, label + ': the key does not count the detections in this frame', shown.key)) {
        const n = Number(m[1].replace(/,/g, ''));
        // Per detection, not per frame: a capped total let marks 1 px wide
        // with no halo pass on a crowded frame.
        const perDetection = n ? shown.thick / n : 0;
        check(n === 0 || perDetection >= DETECTION_PIXELS_EACH,
          label + ': the detection marks are not plainly drawn in the detection colour, 2 px wide',
          { ...shown, thickPerDetection: Math.round(perDetection) });
        check(Math.abs(shown.stageHeight - stageBefore) < 1,
          label + ': turning Detections on resized the movie', [stageBefore, shown.stageHeight]);
      }
      await P.setLayer(page, 'Detections', false);
      await P.setLayer(page, 'Comets', true);
      await P.setLayer(page, 'Tails', true);
    }
  }

  // Tail length is off while Tails is off.
  await P.openLayers(page);
  const tailToggle = P.layerToggle(page, 'Tails');
  const tailsBefore = await tailToggle.count() === 1 ? await tailToggle.getAttribute('aria-pressed') : null;
  await P.closeLayers(page);
  if (check(tailsBefore !== null, label + ': no Tails toggle in Layers')) {
    await P.setLayer(page, 'Tails', false);
    await P.openLayers(page);
    const tailSelect = page.locator('select[aria-label="Tail length"]');
    if (check(await tailSelect.count() === 1, label + ': no Tail length control in Layers')) {
      const off = await tailSelect.evaluate((s) => ({ disabled: s.disabled, title: s.title }));
      check(off.disabled && /turn on Tails/.test(off.title), label + ': Tail length stays live with Tails off', off);
    }
    await P.closeLayers(page);
    await P.setLayer(page, 'Tails', tailsBefore === 'true');
  }

  // A refused Go to says why, and the slider row keeps its shape.
  const rowHeight = () => page.evaluate(() => document.querySelector('.slider-row').getBoundingClientRect().height);
  const before = await rowHeight();
  await page.locator('.slider-row .counter-btn').click();
  await page.locator('input.goto').waitFor({ state: 'visible' });
  await page.fill('input.goto', 'abc');
  await page.press('input.goto', 'Enter');
  await page.waitForTimeout(80);
  const refusal = await page.evaluate(() => ({
    msg: document.querySelector('.goto-msg:not([hidden])')?.textContent || '',
    height: document.querySelector('.slider-row').getBoundingClientRect().height,
  }));
  check(/is not a frame/.test(refusal.msg), label + ': Go to refuses "abc" without a word', refusal);
  check(Math.abs(refusal.height - before) < 1, label + ': the refusal reflowed the slider row', [before, refusal.height]);
  await page.press('input.goto', 'Escape');

  // A table row shows its track: pick a listed one that is not on the
  // current frame, click it, and the movie must go to its first frame.
  // From the last frame, where the tracks listed first have usually ended.
  await P.openTab(page, 'tracks');
  const lastFrame = Number(await page.locator('.slider-row .scrub').getAttribute('max'));
  await P.seek(page, lastFrame);
  const pick = await page.evaluate(() => {
    const frame = Number(document.querySelector('.slider-row .scrub').value);
    const doc = JSON.parse(document.getElementById('mtrack-bundle').textContent);
    const listed = new Set([...document.querySelectorAll('div.tr[data-id]')].map((r) => Number(r.dataset.id)));
    const off = doc.result.tracks.find((t) => listed.has(t.id) && t.points.length
      && (t.points[0].frame > frame || t.points[t.points.length - 1].frame < frame));
    return off ? { id: off.id, first: off.points[0].frame, frame } : null;
  });
  if (check(!!pick, label + ': no listed track lies off the current frame, so the row jump went untested')) {
    await page.locator('div.tr[data-id="' + pick.id + '"]').first().click({ force: true });
    await page.waitForTimeout(150);
    const frame = P.parseCounter((await P.counter(page)).text);
    check(!!frame && frame.frame === pick.first, label + ': a table row click did not show the track', { pick, frame });
    // The row's track is the picked one: the status line names it and offers
    // Join, Split and Reject (edits are live; there is no Curate mode).
    const picked = await P.statusLine(page);
    check(picked.pick.startsWith('Track ' + pick.id) && /Join/.test(picked.pick) && /Split/.test(picked.pick) && /Reject/.test(picked.pick),
      label + ': a picked track does not show its name and Join, Split and Reject in the status line', picked);
    // An edit keeps the trust word: the title row still carries it, with a
    // number only where the page prints one; a page that withholds its rate
    // prints no recomputed one, in the title row or in the block.
    const reject = page.locator('.statusline button', { hasText: /^\s*Reject/ }).first();
    if (check(await reject.count() === 1 && !(await reject.isDisabled()), label + ': no enabled Reject button for the picked track')) {
      await reject.click();
      await page.waitForTimeout(400);
      chipChecks(await P.titleChip(page), label + ' after a Reject', { sameNumber: false });
      await P.openTab(page, 'summary');
      const afterBlock = await page.evaluate(() => (document.querySelector('.result-block')?.innerText || ''));
      if (wantNumber !== null) {
        check(/µm\/min/.test(afterBlock) && afterBlock.includes(wantPill),
          label + ': after a Reject the block lost its number or its trust word', afterBlock);
      } else {
        // A diagnostic may cite a reference speed without reporting the run's median.
        check(await page.locator('.result-block .rb-num').count() === 0,
          label + ': after a Reject the block prints a number beside a "' + wantPill + '" growth rate', afterBlock);
        if (kind === 'withheld' || kind === 'notmeasured') {
          check(new RegExp('^' + WORDS[status] + '$', 'm').test(afterBlock), label + ': after a Reject the block headline is not the status word', afterBlock);
        }
      }
    }
  }
  await context.close();

  // In a fresh page, so the clicks and open details below change nothing the
  // behaviour checks above relied on.
  {
    const { context, page, errors } = await open(path, 660, 725);
    // ── every surface: no hidden number, and markup in a trust line stays text.
    // The opening page, each drawer tab with its details open, the Track tab,
    // the Layers popover, the File menu with "More", the Fiji menu, then Help.
    const surfaces = [];
    const collect = async (where) => {
      const d = await page.evaluate(() => {
        for (const det of document.querySelectorAll('details')) det.open = true;
        return {
          text: document.body.innerText,
          attrs: [...document.querySelectorAll('[title], [aria-label]')]
            .flatMap((e) => [e.getAttribute('title'), e.getAttribute('aria-label')]).filter(Boolean).join('\n'),
        };
      });
      surfaces.push({ where: where + ' text', text: d.text }, { where: where + ' titles and aria-labels', text: d.attrs });
    };
    await collect('opening page');
    for (const tab of ['tracks', 'marks', 'summary']) {
      await P.openTab(page, tab);
      if (tab === 'summary') await P.openSections(page);
      await collect(tab + ' tab');
    }
    await P.openTab(page, 'tracks');
    const firstRow = page.locator('div.tr[data-id]').first();
    if (check(await firstRow.count() === 1, label + ': no table row to open on the Track tab')) {
      await firstRow.click({ force: true });
      await page.waitForTimeout(150);
      await P.openTab(page, 'track');
      await collect('Track tab');
    }
    await P.closeDrawer(page);
    await P.openLayers(page);
    await collect('Layers popover');
    await P.closeLayers(page);
    await P.openFile(page);
    const more = page.locator('.file-pop details.file-more');
    if (await more.count()) {
      await more.locator('summary').click();
      await page.waitForTimeout(100);
    }
    await collect('File menu');
    await page.keyboard.press('Escape');
    const fijiButton = page.locator('.toolstrip button[aria-label="Fiji"]');
    if (check(await fijiButton.count() === 1, label + ': no Fiji button in the tool strip')) {
      await fijiButton.click();
      await page.waitForTimeout(150);
      await collect('Fiji menu');
      await page.keyboard.press('Escape');
    }
    await P.openHelp(page);
    surfaces.push({ where: 'Help', text: await page.evaluate(() => document.querySelector('.curate-help')?.innerText || '') });
    await page.keyboard.press('Escape');
    const leaks = [];
    for (const { name, v } of hidden) {
      for (const re of printedForms(v)) {
        for (const surface of surfaces) {
          const m = surface.text.match(re);
          if (m) {
            const at = Math.max(0, m.index - 60);
            leaks.push(name + ' ' + v + ' in ' + surface.where + ': "…'
              + surface.text.slice(at, m.index + m[0].length).replace(/\s+/g, ' ') + '"');
          }
        }
      }
    }
    check(!leaks.length, label + ': a number the page must not print is printed', leaks.slice(0, 8));
    if (ids.length) {
      const injected = await page.evaluate((list) => ({
        found: list.filter((id) => document.getElementById(id)),
        ran: window.__mtrackMarkup !== undefined,
      }), ids);
      check(!injected.found.length && !injected.ran, label + ': markup in a trust line became an element', injected);
    }
    if (kind === 'eventswithheld') {
      const literal = (trust.event_rates.line.match(/<b [^>]*>/) || [''])[0];
      check(!!literal && seen.blockAll.includes(literal), label + ': the event-rate line with markup is not shown as text', seen.blockAll.slice(0, 300));
    }


    // ── the saved Summary CSV (File menu, "Summary", all tracks). The rule: a
    // growth, shrink or event-rate row has a blank value when the page does not
    // print that quantity; dynamicity follows the growth rate; percent time and
    // transitions follow the event rates; four rows state the two statuses.
    const summaryRow = kind !== 'old' ? await P.fileRow(page, 'summary') : null;
    if (kind !== 'old' && check(await summaryRow.row.count() === 1 && !(await summaryRow.save.isDisabled()),
      label + ': the Summary CSV cannot be saved, so it went unchecked')) {
      const [download] = await Promise.all([page.waitForEvent('download', { timeout: 15000 }), summaryRow.save.click()]);
      const csv = parseCsv(readFileSync(await download.path(), 'utf8'));
      const col = (name) => csv.header.indexOf(name);
      const rows = csv.rows.map((r) => ({ q: r[col('quantity')], value: r[col('value')], unit: r[col('unit')] }));
      const bad = [];
      for (const r of rows) {
        if (/_trust_(status|line)$/.test(r.q) || r.value === '' || r.value === undefined) continue;
        const growthRow = /^(growth_rate|shrink_rate)_/.test(r.q) || /^dynamicity/.test(r.q);
        const eventRow = r.unit === '1/min' || r.unit === '1/um' || /^(percent_time|transition)/.test(r.q);
        if ((growthRow && growthHidden) || (eventRow && eventsHidden)) bad.push(r.q + '=' + r.value);
        const n = Number(r.value);
        for (const { name, v } of hidden) {
          if (Number.isFinite(n) && Math.abs(n - v) <= 1e-6 * Math.max(1, Math.abs(v))) bad.push(r.q + ' carries ' + name);
        }
      }
      check(!bad.length, label + ': [summary CSV] a row prints a quantity the page does not show', bad.slice(0, 8));
      if (speedHidden) {
        const speedRows = rows.filter((r) => /_path_speed_um_min$/.test(r.q) && /^median_/.test(r.q));
        const filled = speedRows.filter((r) => r.value !== '');
        check(speedRows.length > 0 && !filled.length, label + ': [summary CSV] a path-speed median row has a value beside a withheld rate', filled);
        const carried = [];
        for (const r of rows) {
          const n = Number(r.value);
          if (r.value === '' || !Number.isFinite(n)) continue;
          for (const { name, v } of speedMedians) if (Math.abs(n - v) <= 1e-6 * Math.max(1, Math.abs(v))) carried.push(r.q + ' carries ' + name);
        }
        check(!carried.length, label + ': [summary CSV] a row carries a path-speed median beside a withheld rate', carried);
      }
      const statusRow = (q) => rows.find((r) => r.q === q);
      for (const [q, entry] of [['growth_rate', 'growth_rate'], ['event_rates', 'event_rates']]) {
        const st = statusRow(q + '_trust_status');
        const line = statusRow(q + '_trust_line');
        const want = kind === 'unreadable' ? null : trust[entry].status;
        check(!!st && !!line && !!st.value && !!line.value
            && (want === null ? !/^usable/.test(st.value) : st.value.replace(/ /g, '_') === want),
          label + ': [summary CSV] no ' + q + '_trust_status and _trust_line rows stating the status', { st, line, want });
      }
    }
    check(!errors.length, label + ': page errors while reading every surface', errors);
    await context.close();
  }
}

await browser.close();
if (problems.length) {
  process.stderr.write(`FAIL trust check — ${problems.length} of ${checks} checks failed\n`);
  for (const p of problems) process.stderr.write('  - ' + p + '\n');
  process.exit(1);
}
process.stdout.write(`PASS trust check — ${checks} checks over ${pages.length} pages: the answer comes first, `
  + 'a withheld number is not printed, an old file says it predates the trust status, and the '
  + 'page behaves\n');

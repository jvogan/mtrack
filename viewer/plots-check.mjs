#!/usr/bin/env node
// The tracking viewer's numbers and plots, as a reader sees them at 1440 x 900.
//
//   1. After a track is rejected, the Stats table, the headline, the dot plot
//      and the Events table all describe the tracks left: the growth column
//      is the surviving segments', the run's event statistics wait for Python.
//   2. The rate histogram keeps values past its axis end out of the last bin:
//      they get their own labelled bar (`histogram()` is checked directly too).
//   3. The Plots section of the drawer's Results tab shows its first two plots
//      whole (they fit the pane when scrolled to); the dot plot's median
//      and quartile marks sit beside the dots, not over them, and its key
//      draws dots as dots.
//   4. The drawer's Track N tab shows the track projection whole, with a key naming
//      the phase colours and the unit of its rates.
//   5. The track table's header row is one Tab stop whose arrows move along
//      the headers without stepping the movie, and Enter on a selected row
//      keeps it selected.
//
// Expected values come from the page's own inlined bundle, never from the
// page's drawing code. Run it on a page built from the source under test:
//
//   node viewer/build.mjs
//   python viewer/make_demo.py --out "$SCRATCH/viewer-demo.html"
//   node viewer/plots-check.mjs "$SCRATCH/viewer-demo.html"
//
// Usage: node viewer/plots-check.mjs [--allow-skip] <viewer.html>

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';
import { openTab, openSections } from './lib/panel-drive-a.mjs';
import { histogram } from './src/chart.js';

const argv = process.argv.slice(2);
const allowSkip = argv.includes('--allow-skip');
const files = argv.filter((a) => a !== '--allow-skip').map((a) => resolve(a));
if (files.length !== 1) {
  process.stderr.write('usage: node viewer/plots-check.mjs [--allow-skip] <viewer.html>\n');
  process.exit(2);
}
const page0 = files[0];

const problems = [];
const notes = [];
function check(ok, msg, detail) {
  if (!ok) problems.push(msg + (detail === undefined ? '' : ': ' + JSON.stringify(detail)));
  return ok;
}

/* ── 2a. histogram() itself: a value past `hi` is not in the last bin ── */
{
  const h = histogram([1, 2, 2.5, 3, 10, -1], 3, 0, 3);
  check(JSON.stringify(Array.from(h.counts)) === '[0,1,3]' && h.over === 1 && h.under === 1,
    'histogram([1, 2, 2.5, 3, 10, -1], 3 bins over [0, 3]) must count 0, 1, 3 with 1 over and 1 under',
    { counts: Array.from(h.counts), over: h.over, under: h.under });
}

/* ── the bundle ─────────────────────────────────────────────────────── */
const html = readFileSync(page0, 'utf8');
const embedded = html.match(/<script[^>]*id="mtrack-bundle"[^>]*>([\s\S]*?)<\/script>/);
if (!embedded) {
  process.stderr.write(`plots check: no inlined #mtrack-bundle in ${page0}\n`);
  process.exit(2);
}
const result = JSON.parse(embedded[1]).result;
const tracks = result.tracks || [];
const cometMode = result.params?.dynamics?.comet_mode;
const rateKinds = cometMode === false ? ['growth', 'shrink'] : ['growth'];
const ratesOf = (t, kinds) => (t.segments || [])
  .filter((s) => kinds.includes(s.kind) && Number.isFinite(s.speed_um_min))
  // A growth segment counts when Python flagged it for the rate.
  .filter((s) => s.kind !== 'growth' || s.counts_for_growth_rate !== false)
  .map((s) => Math.abs(s.speed_um_min));
const sorted = (v) => v.slice().sort((a, b) => a - b);
const quantile = (v, p) => {
  const pos = p * (v.length - 1);
  const lo = Math.floor(pos);
  return v[lo] + (v[Math.ceil(pos)] - v[lo]) * (pos - lo);
};
/** The page prints three significant figures; within half a unit of the last. */
const near3 = (printed, want) => Number.isFinite(printed)
  && Math.abs(printed - want) <= 0.5 * 10 ** (Math.floor(Math.log10(Math.abs(want))) - 2) + 1e-9;

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'plots check',
    reason: playwright.reason,
    allowSkip,
    gap: 'the plots were not drawn, so this is a coverage gap, not a pass.',
  });
}
const browser = await playwright.module.chromium.launch({ args: ['--single-process'] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
const errors = [];

async function openPage() {
  const page = await context.newPage();
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.goto(pathToFileURL(page0).href);
  await page.waitForSelector('#mtrack-app canvas', { timeout: 60000 });
  await page.waitForTimeout(400);
  return page;
}

try {
  /* ── 3. the Plots tab ────────────────────────────────────────────── */
  {
    const page = await openPage();
    // The plots are a closed section of the Results tab in the drawer now.
    await openTab(page, 'summary');
    await openSections(page);
    await page.waitForTimeout(500);
    const plots = await page.evaluate(() => {
      // How much of a box lies outside the pane's visible area, in px.
      const out = (el, box) => {
        const r = el.getBoundingClientRect();
        const p = box.getBoundingClientRect();
        return Math.max(0, p.top - r.top) + Math.max(0, r.bottom - p.bottom);
      };
      const pane = document.querySelector('#pane-summary');
      const secs = [...pane.querySelectorAll('.plot-sec')];
      // Whole once scrolled to: the Results pane scrolls (the plots sit below
      // the headline and the statistics), so each of the first two is brought
      // into view, and what must hold is that it fits the pane.
      for (const sec of secs.slice(0, 2)) sec.scrollIntoView({ block: 'nearest' });
      const dots = pane.querySelector('canvas[data-plot="rate-dots"]');
      const hist = pane.querySelector('canvas[data-plot="rate-histogram"]');
      const ink = getComputedStyle(document.documentElement).getPropertyValue('--mt-ink').trim();
      let probe = null;
      if (dots && dots.dataset.columns) {
        const ctx = dots.getContext('2d');
        const scale = dots.width / dots.getBoundingClientRect().width;
        const m = ink.match(/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i);
        const rgb = m ? m.slice(1).map((h) => parseInt(h, 16)) : [20, 23, 28];
        const isInk = (d, i) => d[i + 3] > 200
          && Math.abs(d[i] - rgb[0]) + Math.abs(d[i + 1] - rgb[1]) + Math.abs(d[i + 2] - rgb[2]) < 60;
        probe = JSON.parse(dots.dataset.columns).map((c) => {
          if (!Number.isFinite(c.yMedian)) return { name: c.name, drawn: false };
          // Across the dots at the median's height: how much of it is ink.
          const x0 = Math.round((c.cx - c.half * 0.8) * scale);
          const w = Math.max(1, Math.round(c.half * 1.6 * scale));
          const row = ctx.getImageData(x0, Math.round(c.yMedian * scale), w, 1).data;
          let over = 0;
          for (let i = 0; i < row.length; i += 4) if (isInk(row, i)) over++;
          // At the summary line, between the quartiles: it is drawn there.
          const y1 = Math.round(Math.min(c.yQ1, c.yQ3) * scale);
          const h = Math.max(1, Math.round(Math.abs(c.yQ1 - c.yQ3) * scale));
          const col = ctx.getImageData(Math.round(c.x * scale), y1, 1, h).data;
          let line = 0;
          for (let i = 0; i < col.length; i += 4) if (isInk(col, i)) line++;
          return { name: c.name, drawn: true, inkAcrossDots: over / (row.length / 4), inkOnLine: line / (col.length / 4) };
        });
      }
      const dotSec = dots ? dots.closest('.plot-sec') : null;
      const swatches = dotSec ? [...dotSec.querySelectorAll('.plot-key .sw')].map((s) => {
        const cs = getComputedStyle(s);
        return { radius: parseFloat(cs.borderTopLeftRadius), width: s.getBoundingClientRect().width };
      }) : [];
      return {
        titles: secs.map((s) => s.querySelector('h2')?.textContent),
        outside: secs.slice(0, 2).map((s) => { s.scrollIntoView({ block: 'nearest' }); return out(s, pane); }),
        probe,
        swatches,
        yLabel: dots ? dots.dataset.yLabel || null : null,
        axisEnd: hist ? Number(hist.dataset.axisEnd) : NaN,
        overflow: hist && hist.dataset.overflow !== undefined ? Number(hist.dataset.overflow) : NaN,
        lastBin: hist && hist.dataset.lastBin !== undefined ? Number(hist.dataset.lastBin) : NaN,
        histCaption: hist ? hist.closest('.plot-sec').querySelector('.plot-cap')?.textContent || '' : '',
      };
    });
    check(plots.outside.length === 2 && plots.outside.every((px) => px <= 1),
      'at 1440 x 900 the first two plots (' + plots.titles.slice(0, 2).join(', ') + ') do not fit the Results pane when scrolled to: px outside the pane',
      plots.outside);
    if (check(Array.isArray(plots.probe) && plots.probe.length > 0,
      'the dot plot carries no data-columns, so its summary marks cannot be located')) {
      for (const c of plots.probe) {
        if (!c.drawn) continue;
        check(c.inkAcrossDots < 0.05, `the ${c.name} median mark covers the dots: share of ink across the column`, c.inkAcrossDots);
        check(c.inkOnLine > 0.5, `no ${c.name} quartile line beside the column`, c.inkOnLine);
      }
    }
    // One series has its numbers in a caption and no key; two have a key.
    const series = rateKinds.filter((k) => tracks.some((t) => t.status !== 'rejected' && ratesOf(t, [k]).length)).length;
    check(plots.swatches.length === (series > 1 ? 2 : 0)
      && plots.swatches.every((s) => s.radius >= s.width / 2 - 0.5),
      'the dot plot key draws its dots as squares', plots.swatches);
    check(/^rate \(µm\/min\)$/.test(plots.yLabel || ''), 'the dot plot y axis is not labelled "rate (µm/min)"', plots.yLabel);

    /* ── 2b. the histogram's overflow bar ── */
    const values = sorted(tracks.filter((t) => t.status !== 'rejected').flatMap((t) => ratesOf(t, rateKinds)));
    const beyond = values.filter((v) => v > plots.axisEnd).length;
    if (check(Number.isFinite(plots.axisEnd), 'the rate histogram does not expose its axis end')) {
      check(plots.overflow === beyond,
        `the rate histogram ends at ${plots.axisEnd.toFixed(3)} µm/min; ${beyond} rate(s) lie beyond it, its overflow bar holds`,
        plots.overflow);
      if (beyond) {
        check(new RegExp(beyond + ' above ').test(plots.histCaption),
          'the rate histogram caption does not say how many rates lie past the axis', plots.histCaption);
      }
      notes.push(`rate histogram: axis ends at ${plots.axisEnd.toFixed(2)}, ${beyond} of ${values.length} rates in the overflow bar, ${plots.lastBin} in the last bin`);
    }
    await page.close();
  }

  /* ── 4. the Selected tab ─────────────────────────────────────────── */
  {
    const page = await openPage();
    await openTab(page, 'tracks');
    const listed = await page.evaluate(() => [...document.querySelectorAll('div.tr[data-id]')].map((r) => Number(r.dataset.id)));
    const kindsOf = (t) => [...new Set((t.segments || []).map((s) => s.kind))];
    const pick = tracks.filter((t) => listed.includes(t.id)).sort((a, b) => kindsOf(b).length - kindsOf(a).length)[0];
    if (check(!!pick, 'no listed track to select')) {
      await page.locator(`div.tr[data-id="${pick.id}"]`).first().click();
      await openTab(page, 'track');
      await page.waitForTimeout(400);
      const sel = await page.evaluate(() => {
        const out = (el, box) => {
          const r = el.getBoundingClientRect();
          const p = box.getBoundingClientRect();
          return Math.max(0, p.top - r.top) + Math.max(0, r.bottom - p.bottom);
        };
        const pane = document.querySelector('#pane-track');
        const canvas = pane.querySelector('canvas[data-plot="projection"]') || pane.querySelector('canvas.plot');
        const key = pane.querySelector('.proj-key');
        const fonts = [...pane.querySelectorAll('.proj-key, .proj-key span')].map((n) => parseFloat(getComputedStyle(n).fontSize));
        return {
          outside: canvas ? out(canvas, pane) : null,
          key: key ? key.textContent.replace(/\s+/g, ' ').trim() : null,
          minFont: fonts.length ? Math.min(...fonts) : null,
        };
      });
      check(sel.outside === 0, `the projection of track ${pick.id} is not shown whole when the Selected tab opens: px outside the pane`, sel.outside);
      const names = { growth: /growth|forward/, pause: /pause|slow/, shrink: /shrink|backward/ };
      const missing = kindsOf(pick).filter((k) => !(sel.key && names[k] && names[k].test(sel.key)));
      check(!!sel.key && !missing.length, `the projection has no key for the phase colours ${missing.join(', ') || kindsOf(pick).join(', ')}`, sel.key);
      check(!!sel.key && /µm\/min/.test(sel.key), 'the projection key does not give the unit of its rates', sel.key);
      check(sel.minFont === null || sel.minFont >= 13, 'projection key text under 13 px', sel.minFont);
    }
    await page.close();
  }

  /* ── 5. the track table's keyboard ───────────────────────────────── */
  {
    const page = await openPage();
    await openTab(page, 'tracks');
    await page.waitForTimeout(150);
    const stops = await page.evaluate(() => [...document.querySelectorAll('.tbl-head [role="columnheader"]')]
      .map((h) => h.tabIndex));
    check(stops.length > 1 && stops.filter((t) => t === 0).length === 1,
      `the track table's header row has ${stops.filter((t) => t === 0).length} Tab stops; want 1`, stops);
    await page.focus('.tbl-head [role="columnheader"][tabindex="0"]');
    const frameBefore = await page.evaluate(() => document.querySelector('.scrub')?.value);
    await page.keyboard.press('ArrowRight');
    const moved = await page.evaluate(() => ({
      col: document.activeElement?.getAttribute('aria-colindex') || null,
      frame: document.querySelector('.scrub')?.value,
    }));
    check(moved.col === '2' && moved.frame === frameBefore,
      'ArrowRight on the first table header must move to the next header and leave the frame', { frameBefore, ...moved });
    const row = page.locator('div.tr[data-id]').first();
    await row.focus();
    await page.keyboard.press('Enter');
    await page.keyboard.press('Enter');
    check(await row.getAttribute('aria-selected') === 'true', 'Enter on a selected track row cleared the selection');
    await page.close();
  }

  /* ── 1. reject a track: every statistic describes the tracks left ── */
  {
    const page = await openPage();
    await openTab(page, 'tracks');
    const listed = await page.evaluate(() => [...document.querySelectorAll('div.tr[data-id]')].map((r) => Number(r.dataset.id)));
    const growth = (t) => ratesOf(t, ['growth']);
    const victim = tracks.filter((t) => t.status !== 'rejected' && listed.includes(t.id) && growth(t).length)
      .sort((a, b) => Math.max(...growth(b)) - Math.max(...growth(a)))[0];
    if (check(!!victim, 'no listed track with a growth rate to reject')) {
      const kept = sorted(tracks.filter((t) => t.status !== 'rejected' && t.id !== victim.id).flatMap(growth));
      const want = { n: kept.length, median: quantile(kept, 0.5), mean: kept.reduce((a, b) => a + b, 0) / kept.length };
      // Editing is always live (no Curate mode): a picked track can be rejected.
      await page.locator(`div.tr[data-id="${victim.id}"]`).first().click();
      await page.waitForTimeout(150);
      const rejected = await page.evaluate(() => {
        const b = [...document.querySelectorAll('.pick-box .pick-act')].find((x) => /^Reject/.test(x.textContent.trim()));
        if (!b || b.disabled) return false;
        b.click();
        return true;
      });
      if (check(rejected, `could not reject track ${victim.id} from the status line's Reject`)) {
        await page.waitForTimeout(300);
        await openTab(page, 'summary');
        await openSections(page);
        await page.waitForTimeout(200);
        const shown = await page.evaluate(() => {
          const cell = (stat) => document.querySelector(`#pane-summary tr[data-stat="${stat}"] td[data-col="growth_rate_um_min"]`)?.textContent || '';
          const ev = document.querySelector('#pane-summary .sec-events');
          return {
            n: cell('n'), median: cell('median'), mean: cell('mean'),
            headline: document.querySelector('.result-block .rb-num')?.textContent || '',
            line2: document.querySelector('.result-block .rb-l2')?.textContent || '',
            eventNumbers: ev ? [...ev.querySelectorAll('td.num')].map((td) => td.textContent).filter((t) => /\d/.test(t)) : [],
            eventChip: ev ? [...ev.querySelectorAll('.st-chip')].map((c) => c.textContent) : [],
          };
        });
        check(parseInt(shown.n, 10) === want.n, `after rejecting track ${victim.id} the Stats table counts ${shown.n}; the tracks left have ${want.n} growth segments`);
        check(near3(parseFloat(shown.median), want.median), `after rejecting track ${victim.id} the table median is ${shown.median}; the tracks left give ${want.median.toFixed(4)}`);
        check(near3(parseFloat(shown.mean), want.mean), `after rejecting track ${victim.id} the table mean is ${shown.mean}; the tracks left give ${want.mean.toFixed(4)}`);
        // A file without qc.trust prints no headline number at all.
        if (result.qc && result.qc.trust) {
          check(near3(parseFloat(shown.headline), want.median) && shown.line2.startsWith(want.n + ' segments in '),
            `after rejecting track ${victim.id} the headline says ${shown.headline} (${shown.line2}); the tracks left give ${want.median.toFixed(4)} from ${want.n} segments`);
        }
        check(!shown.eventNumbers.length && shown.eventChip.includes('pending'),
          `after rejecting track ${victim.id} the Events table still prints the run's numbers`, shown.eventNumbers.slice(0, 4));
        await page.waitForTimeout(300);
        const marks = await page.evaluate(() => Number(document.querySelector('#pane-summary canvas[data-plot="rate-dots"]')?.dataset.growthMarks));
        check(marks === want.n, `after rejecting track ${victim.id} the dot plot draws ${marks} growth dots; the table counts ${want.n}`);
        notes.push(`rejecting track ${victim.id}: table, ${result.qc && result.qc.trust ? 'headline ' : ''}and dot plot all give ${want.n} segments, median ${want.median.toFixed(3)}; Events wait for Python`);
      }
    }
    await page.close();
  }
} finally {
  await browser.close();
}

check(!errors.length, 'page errors', errors);
if (problems.length) {
  process.stderr.write(`plots check: FAIL (${problems.length})\n`);
  for (const p of problems) process.stderr.write(`  - ${p}\n`);
  process.exit(1);
}
process.stdout.write('plots check: ok\n');
for (const n of notes) process.stdout.write(`  ${n}\n`);

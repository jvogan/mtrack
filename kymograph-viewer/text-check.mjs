#!/usr/bin/env node
// Every word on a built kymograph page, with each drawer tab and tool open, at 1440x900 and 832x788 and at the four host panel sizes
// (660x725, 523x860, 796x860, 604x429), device pixel ratio 1 and 2:
//
//   1. no text under 13 px: page text, SVG text after its scale, and canvas
//      text after the canvas's own scale on screen;
//   2. no text cut off by its box (screen-reader-only text excepted);
//   3. no page scroll or unexpected sideways scroll in a table's box.
//      The drawn-streaks table has a scroll hint and pinned Edit/Delete;
//   4. nothing in the top-right 100 x 40 px, where the host puts its own button.
//
// Usage: node kymograph-viewer/text-check.mjs PAGE.html

import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from '../viewer/lib/browser.mjs';
import { closePane, measurePanel, openLayers, openPane } from './panel-checks.mjs';

const page = process.argv[2];
if (!page) {
  process.stderr.write('usage: node kymograph-viewer/text-check.mjs PAGE.html\n');
  process.exit(2);
}
const loaded = await loadPlaywright(import.meta.url);
if (!loaded.module) {
  noBrowser({
    label: 'kymograph text check',
    reason: loaded.reason,
    allowSkip: process.argv.includes('--allow-skip'),
    gap: 'the kymograph viewer text was not checked.',
  });
}
const { chromium } = loaded.module;

const failures = [];
let checks = 0;
function check(ok, message, detail) {
  checks++;
  if (!ok) failures.push(message);
  process.stdout.write((ok ? '  ok   ' : '  FAIL ') + message + (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
}

const browser = await chromium.launch({ headless: true });
try {
  for (const [width, height] of [[1440, 900], [832, 788], [660, 725], [523, 860], [796, 860], [604, 429]]) {
    for (const dpr of [1, 2]) {
      const size = width + 'x' + height + ' at ' + dpr + 'x';
      const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: dpr, offline: true });
      // Record the size of every canvas word as it is drawn.
      await context.addInitScript(() => {
        window.__canvasText = [];
        const proto = CanvasRenderingContext2D.prototype;
        for (const name of ['fillText', 'strokeText']) {
          const original = proto[name];
          proto[name] = function (text, ...rest) {
            const px = /(\d+(?:\.\d+)?)px/.exec(this.font);
            const t = this.getTransform();
            window.__canvasText.push({
              text: String(text).slice(0, 30), px: px ? Number(px[1]) : null,
              scale: Math.hypot(t.a, t.b) * this.canvas.clientWidth / this.canvas.width,
            });
            return original.call(this, text, ...rest);
          };
        }
      });
      const tab = await context.newPage();
      const errors = [];
      tab.on('pageerror', (e) => errors.push(String(e && e.message ? e.message : e)));
      await tab.goto(pathToFileURL(resolve(page)).href);
      await tab.waitForSelector('canvas.mk-projection', { timeout: 120000 });
      await tab.locator('.mk-integrity[data-state="verified"]').waitFor({ state: 'attached' });
      const closed = await tab.evaluate(measurePanel);
      check(closed.topRight.length === 0, size + ': nothing in the host’s top-right 100 x 40 px', closed.topRight);

      const surfaces = ['Info', 'Layers', 'Lines', 'Streaks', 'Help', 'Line'];
      const measurements = [];
      for (const surface of surfaces) {
        if (surface === 'Help' || surface === 'Layers') {
          await closePane(tab);
          if (surface === 'Layers') await openLayers(tab);
          else await tab.getByRole('button', { name: 'Help', exact: true }).click();
        } else if (surface === 'Line') {
          await tab.keyboard.press('Escape');
          await tab.getByRole('button', { name: 'Line', exact: true }).click();
        } else {
          await closePane(tab);
          await openPane(tab, surface);
          await tab.locator('[role="tabpanel"]:visible details').evaluateAll((items) => {
            for (const detail of items) detail.open = true;
          });
        }
        const r = await tab.evaluate(() => {
          const small = [];
          const clipped = [];
          for (const node of document.querySelectorAll('body *')) {
            const cs = getComputedStyle(node);
            if (cs.display === 'none' || cs.visibility === 'hidden' || node.closest('[hidden]')) continue;
            const box = node.getBoundingClientRect();
            const own = [...node.childNodes].filter((n) => n.nodeType === 3 && n.textContent.trim())
              .map((n) => n.textContent.trim()).join(' ');
            if (!own) continue;
            if (box.width === 0 || box.height === 0) {
              if (node.matches('.mk-roi-name')) clipped.push(own);
              continue;
            }
            let px = parseFloat(cs.fontSize);
            if (node instanceof SVGElement && node.getScreenCTM) {
              const m = node.getScreenCTM();
              if (m) px *= Math.hypot(m.a, m.b);
            }
            if (px < 12.95) small.push({ px: Number(px.toFixed(2)), text: own.slice(0, 40) });
            const hides = cs.overflowX === 'hidden' || cs.overflow === 'hidden' || cs.textOverflow === 'ellipsis';
            // The filename and summary intentionally ellipsize. Both carry
            // their complete text in the title. Other clipped text fails.
            const allowed = node.matches('.mk-title, .mk-summary-chip') &&
              !!node.title && (node.matches('.mk-title') || node.title.startsWith(own));
            // Screen-reader-only text: the class, or any box clipped to nothing
            // (a narrow table's direction words are hidden that way).
            const srOnly = node.classList.contains('mk-sr-only') || /rect\(0(px)?,? 0(px)?,? 0(px)?,? 0(px)?\)/.test(cs.clip);
            if (!(node instanceof SVGElement) && hides && node.scrollWidth > node.clientWidth + 1 && !srOnly && !allowed) {
              clipped.push(own.slice(0, 40));
            }
          }
          const drawn = window.__canvasText.filter((t) => t.px !== null && t.scale > 0)
            .map((t) => ({ text: t.text, px: Number((t.px * t.scale).toFixed(2)) }));
          const boxes = [];
          for (const node of document.querySelectorAll('.mk-results-wrap, .mk-table-wrap')) {
            const overflow = node.scrollWidth - node.clientWidth;
            if (!node.getClientRects().length || overflow <= 1) continue;
            const actions = node.querySelector('.mk-table tbody td.mk-action-col');
            const hint = node.nextElementSibling;
            if (node.matches('.mk-table-wrap[data-scrollable="true"]') && actions &&
                hint?.matches('.mk-table-hint:not([hidden])') && hint.getClientRects().length &&
                hint.textContent.includes('scroll it sideways') && getComputedStyle(node).overflowX === 'auto' &&
                getComputedStyle(actions).position === 'sticky') {
              const initial = node.scrollLeft;
              node.scrollLeft = 0;
              const right = actions.getBoundingClientRect().right;
              node.scrollLeft = overflow;
              const reachesEnd = node.scrollLeft >= overflow - 1;
              const staysPinned = Math.abs(actions.getBoundingClientRect().right - right) <= 1 &&
                Math.abs(right - (node.getBoundingClientRect().left + node.clientWidth)) <= 1;
              node.scrollLeft = initial;
              if (reachesEnd && staysPinned) continue;
            }
            boxes.push(node.className + ' ' + overflow + ' px');
          }
          return {
            small, clipped, drawn: drawn.length, smallCanvas: drawn.filter((t) => t.px < 12.95),
            scroll: [
              document.documentElement.scrollWidth - window.innerWidth,
              document.documentElement.scrollHeight - window.innerHeight,
            ], boxes,
          };
        });
        measurements.push({ ...r, surface });
      }
      const r = {
        small: measurements.flatMap((m) => m.small.map((item) => ({ ...item, surface: m.surface }))),
        clipped: measurements.flatMap((m) => m.clipped.map((item) => m.surface + ': ' + item)),
        drawn: measurements.at(-1).drawn,
        smallCanvas: measurements.at(-1).smallCanvas,
        scroll: measurements.filter((m) => m.scroll.some((n) => n > 0))
          .map((m) => ({ surface: m.surface, scroll: m.scroll })),
        boxes: measurements.flatMap((m) => m.boxes.map((item) => m.surface + ': ' + item)),
      };
      check(r.small.length === 0, size + ': no page or SVG text under 13 px', r.small.slice(0, 4));
      check(r.drawn > 0 && r.smallCanvas.length === 0, size + ': no canvas text under 13 px on screen',
        { drawn: r.drawn, small: r.smallCanvas.slice(0, 4) });
      check(r.clipped.length === 0, size + ': no text cut off', r.clipped.slice(0, 4));
      check(r.scroll.length === 0, size + ': no page scroll', r.scroll);
      check(r.boxes.length === 0, size + ': no unexpected sideways scroll in a table', r.boxes);
      check(errors.length === 0, size + ': no page error', errors.slice(0, 2));
      await context.close();
    }
  }
} finally {
  await browser.close();
}

if (failures.length) {
  process.stdout.write('FAIL kymograph text check: ' + failures.length + ' of ' + checks + ' checks failed\n');
  process.exit(1);
}
process.stdout.write('PASS kymograph text check: ' + checks + ' checks\n');

// Helpers for browser checks of events, trust, ring labels and keys.
// Re-exports the base panel controls from panel-drive-a.mjs.

import * as A from './panel-drive-a.mjs';
export * from './panel-drive-a.mjs';

/** Close the Layers popover with its own button. Unlike Esc, that leaves the
 *  active tool and the picked mark as they were. */
export async function closeLayers(page) {
  const btn = page.locator('.toolstrip button[aria-label="Layers"]');
  if ((await btn.count()) && (await btn.getAttribute('aria-expanded')) === 'true') await btn.click();
  await page.waitForTimeout(100);
}

/** The text of the keys that sit in the Layers popover beside their switches
 *  (disappearances with their count and rate, the area's part of it, short
 *  tracks, kymograph lines, unreliable links, the caveat ring), whitespace
 *  folded. Opens the popover and closes it again. */
export async function layerKeysText(page) {
  await A.openLayers(page);
  const text = await page.evaluate(() => (document.querySelector('.layers-pop .layer-keys')?.textContent || '').replace(/[\s ]+/g, ' ').trim());
  await closeLayers(page);
  return text;
}

/** One key row in the Layers popover (`.events-row`, `.short-row`, `.kymo-row`,
 *  `.links-row`, ...), text folded; popover opened and closed. */
export async function layerKeyRow(page, rowClass) {
  await A.openLayers(page);
  const text = await page.evaluate((sel) => (document.querySelector('.layers-pop ' + sel)?.textContent || '').replace(/[\s ]+/g, ' ').trim(), rowClass);
  await closeLayers(page);
  return text;
}

/** Switch one Layers key-toggle (`.events-tog`, `.kymo-tog`, `.short-tog`)
 *  on or off, leaving the popover closed. Returns its pressed state. */
export async function setKeyToggle(page, toggleClass, on) {
  await A.openLayers(page);
  const tog = page.locator('.layers-pop button.' + toggleClass);
  if ((await tog.getAttribute('aria-pressed') === 'true') !== on) await tog.click();
  const now = (await tog.getAttribute('aria-pressed')) === 'true';
  await closeLayers(page);
  return now;
}

/** Go to a frame by typing it: a click on the frame counter opens the field. */
export async function gotoFrame(page, frame) {
  await page.locator('.slider-row .counter-btn').click();
  const input = page.locator('input.goto');
  await input.waitFor({ state: 'visible' });
  await input.fill(String(frame));
  await input.press('Enter');
  await page.waitForTimeout(500);
}

/** The title row's growth chip as a reader sees it: its words split into the
 *  label ("Growth", hidden in a narrow panel), the number, the unit and the
 *  trust word, each with whether it is drawn, plus the chip's box and its
 *  accessible name. `null` when the page has no chip. */
export async function titleChip(page) {
  return page.evaluate(() => {
    const c = document.querySelector('.hdr .growth-chip');
    if (!c) return null;
    const drawn = (e) => !!e && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
    const part = (sel) => {
      const e = c.querySelector(sel);
      return e ? { text: e.textContent.trim(), shown: drawn(e), cls: e.className } : null;
    };
    const b = c.getBoundingClientRect();
    return {
      text: (c.innerText || '').replace(/\s+/g, ' ').trim(),
      aria: c.getAttribute('aria-label') || '',
      title: c.title || '',
      label: part('.g-lbl'),
      num: part('.g-num'),
      unit: part('.g-unit'),
      pill: part('.badge-pill'),
      shown: drawn(c),
      cut: c.scrollWidth > c.clientWidth + 1,
      rect: { left: b.left, top: b.top, right: b.right, bottom: b.bottom },
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
    };
  });
}

/** Open Help in either arrangement: the "?" in the title row when it is drawn,
 *  else the File menu's Help row (the short panel moves Help there). Leaves
 *  Help open; Esc closes it. */
export async function openHelp(page) {
  const btn = page.locator('.hdr .help-btn');
  if (await btn.isVisible()) {
    await btn.click();
  } else {
    await A.openFile(page);
    await page.locator('.file-pop .xrow.file-help button').first().click();
  }
  await page.locator('.curate-help').waitFor({ state: 'visible' });
  await page.waitForTimeout(100);
}

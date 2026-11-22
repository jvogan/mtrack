// Drives the tracks viewer's panel from a gate: the drawer, the
// Layers popover, the status line and the frame counter. Page-side selectors
// live here so a gate says what it wants ("turn on IDs", "open the Tracks
// tab") and not where the control sits.
//
// The panel has two arrangements chosen by its height: a tall one (tab row
// under the frame slider) and a short one (a rail at the image's left; the
// drawer opens from the rail's Results button, and its tabs sit in the sheet).
// These helpers work in both.

const APP = '#mtrack-app';

/** True when the drawer is open. */
export async function drawerOpen(page) {
  return page.evaluate((app) => document.querySelector(app)?.classList.contains('drawer-open') || false, APP);
}

/** Open the drawer at one tab ('tracks', 'marks', 'summary', 'track') and
 *  leave it open. A tab clicked while it is the open tab closes the drawer,
 *  so this clicks only when it has to. */
export async function openTab(page, id) {
  const tab = page.locator('#tab-' + id);
  const selected = async () => (await tab.getAttribute('aria-selected')) === 'true';
  if (!(await drawerOpen(page))) {
    if (await tab.isVisible()) {
      // A tab opens the drawer at it, whether or not it was the active one.
      await tab.click();
    } else {
      // Short panel: the drawer opens from the rail's Results button.
      await page.locator('.toolstrip .strip-results').click();
    }
    await page.waitForFunction((app) => document.querySelector(app)?.classList.contains('drawer-open'), APP);
  }
  if (!(await selected())) await tab.click();
  await page.waitForFunction((tabId) => document.querySelector('#tab-' + tabId)?.getAttribute('aria-selected') === 'true', id);
  await page.waitForTimeout(150);
}

/** Close the drawer when it is open (the Results rail button in the short
 *  panel, the open tab in the tall one). */
export async function closeDrawer(page) {
  if (!(await drawerOpen(page))) return;
  const rail = page.locator('.toolstrip .strip-results');
  if (await rail.isVisible()) await rail.click();
  else await page.locator('[role="tab"][aria-selected="true"]').click();
  await page.waitForFunction((app) => !document.querySelector(app)?.classList.contains('drawer-open'), APP);
  await page.waitForTimeout(100);
}

/** Open the Layers popover (no-op when open). */
export async function openLayers(page) {
  const btn = page.locator('.toolstrip button[aria-label="Layers"]');
  if ((await btn.getAttribute('aria-expanded')) !== 'true') await btn.click();
  await page.locator('.layers-pop').waitFor({ state: 'visible' });
}

/** Close whatever popover is open, with Esc. */
export async function closePopover(page) {
  await page.keyboard.press('Escape');
  await page.waitForTimeout(80);
}

/** The Layers popover's toggle whose text is `name` (Comets, Tails, IDs ...). */
export function layerToggle(page, name) {
  return page.locator('.layers-pop button.tog', { hasText: new RegExp('^\\s*' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '(\\s|$)') }).first();
}

/** Turn one Layers toggle on or off (default on), then close the popover.
 *  Returns the pressed state it left. */
export async function setLayer(page, name, on = true) {
  await openLayers(page);
  const toggle = layerToggle(page, name);
  const pressed = (await toggle.getAttribute('aria-pressed')) === 'true';
  if (pressed !== on) await toggle.click();
  const now = (await toggle.getAttribute('aria-pressed')) === 'true';
  await closePopover(page);
  return now;
}

/** The status line's pieces, as text. `pixel` is the readout ("x 300  y 40 ·
 *  value ≈112"), `say` the sentence (a reply, or the tool's hint), `zoom` the
 *  zoom button. */
export async function statusLine(page) {
  return page.evaluate(() => {
    const text = (sel) => (document.querySelector(sel)?.textContent || '').replace(/\s+/g, ' ').trim();
    return {
      pixel: text('.statusline .px-readout'),
      say: text('.curate-say'),
      zoom: text('.zoom-readout'),
      pick: text('.pick-box'),
    };
  });
}

/** The frame counter button's text ("19 / 119 · 38.0 s") and its tooltip. */
export async function counter(page) {
  return page.evaluate(() => {
    const b = document.querySelector('.slider-row .counter-btn');
    return { text: (b?.textContent || '').replace(/\s+/g, ' ').trim(), title: b?.title || '' };
  });
}

/** Parse "19 / 119 · 38.0 s" into { frame, last, seconds }. */
export function parseCounter(text) {
  const m = /^(\d+)\s*\/\s*(\d+)(?:\s*·\s*([\d.]+)\s*s)?/.exec(text || '');
  return m ? { frame: Number(m[1]), last: Number(m[2]), seconds: m[3] === undefined ? null : Number(m[3]) } : null;
}

/** Move the frame slider to a frame the way the page's own scrub input takes
 *  one (an input event on the range). */
export async function seek(page, frame) {
  await page.locator('.slider-row .scrub').evaluate((input, f) => {
    input.value = String(f);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }, frame);
  await page.waitForTimeout(60);
}

/** True when the page itself scrolls (the panel must not, at any size). */
export async function pageScrolls(page) {
  return page.evaluate(() => {
    const d = document.documentElement;
    return {
      x: d.scrollWidth > innerWidth + 1,
      y: d.scrollHeight > innerHeight + 1,
      dims: [d.scrollWidth, d.scrollHeight, innerWidth, innerHeight],
    };
  });
}

/** Open every closed section of the Results tab (Statistics and flags,
 *  Plots), so their charts are drawn. The tab must be open. */
export async function openSections(page) {
  const closed = page.locator('#pane-summary details.drawer-sec:not([open]) > summary');
  while (await closed.count()) {
    await closed.first().click();
    await page.waitForTimeout(250);
  }
}

/** Open the File menu (no-op when open). */
export async function openFile(page) {
  const btn = page.locator('.hdr .file-btn');
  if ((await btn.getAttribute('aria-expanded')) !== 'true') await btn.click();
  await page.locator('.file-pop').waitFor({ state: 'visible' });
}

/** One File-menu row's buttons ({ save, copy }), opening the menu and, when
 *  the row sits under "More" (curation log, ground truth, scope), that too.
 *  Row ids: tracks, points, segments, summary, curation, groundtruth, png. */
export async function fileRow(page, id) {
  await openFile(page);
  const row = page.locator('.file-pop .xrow[data-export="' + id + '"]');
  if (!(await row.first().isVisible())) {
    const more = page.locator('.file-pop details.file-more');
    if (await more.count()) {
      await more.locator('summary').click();
      await page.waitForTimeout(100);
    }
  }
  // By position: after a save the first button's text reads "saved" for a while.
  return { save: row.locator('button').nth(0), copy: row.locator('button').nth(1), row };
}

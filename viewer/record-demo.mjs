#!/usr/bin/env node
// Records demo videos and labelled stills of a built mtrack viewer.
//
// The repository ships a self-contained viewer HTML file, which is exactly the
// artifact a reader cannot evaluate from source: "it tracks microtubules and
// shows you the numbers" is a claim about pixels. This drives a real Chromium
// over `file://` — the way a scientist opens a downloaded result — and captures
// what actually appears.
//
// Wait for the canvas, frame counter and selected controls before capturing.
// Record each still's canvas measurements and visible dated text in the manifest.
//   * Reproducible. Fixed viewport, fixed device scale, and the source file's
//     SHA-256 recorded next to the output.
//
// The side drawer is closed until a tab opens it (the open
// tab clicked again closes it); the track table is five columns (id, path
// speed, start, end, points), the rest are in the saved track table; Stats and
// Plots are the Results tab's closed sections; the display bar's toggles, the
// colour menu and the theme are in the tool strip's Layers popover; the
// Export tab is the title row's File menu; there is no Curate mode (a picked
// track's Join, Split and Reject sit in the status line, and v verifies); the
// zoom buttons are the + and - keys with a readout in the status line; and the
// frame counter reads "19 / 119 · 38.0 s", the frame being its first <b>.
//
// Playwright is resolved beside the caller first, then from MTRACK_PLAYWRIGHT,
// then from the connector's declared development dependency. Missing
// Playwright exits 3 unless --allow-skip explicitly accepts producing no
// artifacts.
//
// Usage:
//   node viewer/record-demo.mjs <viewer.html> [options]
//   node viewer/record-demo.mjs --help
//
// Examples:
//   # refresh the synthetic ground-truth viewer, then record the full tour
//   PYTHONPATH=python/src .venv/bin/python scripts/e2e_smoke.py
//   node viewer/record-demo.mjs out/e2e/e2e_viewer.html --scenario tour \
//     --out out/demo/synthetic-tour --gif --verify-frames 6

import { createHash } from 'node:crypto';
import { existsSync, readFileSync, statSync } from 'node:fs';
import { mkdir, rm, writeFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright, noBrowser } from './lib/browser.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

// The managed macOS workspace denies Chromium's Mach port rendezvous for child
// processes ("MachPortRendezvousServer: Permission denied (1100)"), so a normal
// multi-process launch never comes up. Single-process mode keeps a real
// Chromium — real DOM, real canvas, real screencast — and is what save-seam.mjs
// already relies on here.
const LAUNCH_ARGS = ['--single-process'];
const SHA256 = /^[0-9a-f]{64}$/;

const DEFAULTS = {
  scenario: 'tour',
  width: 1440,
  height: 900,
  scale: 1,
  theme: 'light',
  widths: [1440, 1024, 420],
  video: true,
  gif: false,
  mp4: false,
  gifWidth: 560,
  gifFps: 10,
  gifCrop: 'movie',
  verifyFrames: 0,
  frame: null,
  zoom: 3,
  shotFrames: [],
  play: null,
};

function executionIdentityFromViewerHtml(html, sourcePath) {
  const embedded = html.match(
    /<script type="application\/json" id="mtrack-bundle">([\s\S]*?)<\/script>/,
  );
  if (!embedded) {
    throw new Error(`${sourcePath} has no embedded mtrack viewer bundle`);
  }

  let bundle;
  try {
    bundle = JSON.parse(embedded[1]);
  } catch (error) {
    throw new Error(`${sourcePath} has an invalid embedded mtrack viewer bundle: ${error.message}`);
  }
  const execution = bundle?.result?.params?.execution;
  const identity = {};
  for (const field of ['source_tree_sha256', 'parameter_profile_sha256']) {
    const value = execution?.[field];
    if (typeof value !== 'string' || !SHA256.test(value)) {
      throw new Error(
        `${sourcePath} result.params.execution.${field} is not a lowercase sha256`,
      );
    }
    identity[field] = value;
  }
  return identity;
}

// A function, not a constant: it quotes the scenario registry, which is declared
// further down and would still be in its temporal dead zone up here.
function helpText() {
  return `mtrack viewer demo recorder

Drives a built, self-contained viewer HTML in a real Chromium and captures a
screen recording plus labelled stills at named moments.

  node viewer/record-demo.mjs <viewer.html> [options]

Options
  --out DIR             where artifacts go (default: out/demo/<scenario>)
  --scenario NAME       which sequence to run (default: ${DEFAULTS.scenario})
  --width N             viewport width for the recording (default: ${DEFAULTS.width})
  --height N            viewport height for the recording (default: ${DEFAULTS.height})
  --scale N             device scale factor; 2 doubles pixels and bytes (default: ${DEFAULTS.scale})
  --theme dark|light    theme for the recording (default: ${DEFAULTS.theme})
  --widths A,B,C        extra still-only widths, narrow ones included
                        (default: ${DEFAULTS.widths.join(',')}; use "none" to skip)
  --no-video            capture stills only
  --gif                 also write an optimised GIF of the playback segment (needs ffmpeg)
  --mp4                 also write an H.264 clip of the playback segment (needs ffmpeg);
                        far smaller than the GIF on noisy movie data
  --gif-width N         GIF width in px (default: ${DEFAULTS.gifWidth})
  --gif-fps N           GIF frame rate (default: ${DEFAULTS.gifFps})
  --gif-crop movie|full crop the GIF to the movie canvas, or keep the whole UI
                        (default: ${DEFAULTS.gifCrop} — a full-UI GIF small enough to commit
                        has unreadable text, and the stills show the text better)
  --frame N             pin the frame to photograph instead of letting the tool
                        pick the busiest one — use it to compare two results of
                        the same movie at the identical frame
  --zoom N              zoom-in steps for the closeup scenario, 1.35x each
                        (default: ${DEFAULTS.zoom})
  --shot-frames A,B     frames to capture stills at (drugresponse scenario)
  --play FROM:TO        play this frame range instead of the whole movie, and mark
                        it so --gif/--mp4 cut exactly that segment
  --verify-frames N     extract N evenly spaced PNGs from the video so a human
                        can confirm it holds real frames (needs ffmpeg)
  --allow-skip          exit 0 without artifacts when Playwright is unavailable
  --list                print the available scenarios and exit
  --help                this text

Scenarios
${scenarioHelp()}
Outputs
  <out>/stills/NN-label.png     one still per labelled moment
  <out>/<scenario>.webm         the screen recording, if video is enabled
  <out>/<scenario>.gif          optimised loop of the playback segment, with --gif
  <out>/<scenario>.mp4          H.264 clip of the same segment, with --mp4
  <out>/video-frames/*.png      extracted video frames, with --verify-frames
  <out>/manifest.json           every artifact, its byte size, and what was
                                measured in it — including per-still canvas
                                statistics that reveal a blank capture

Licensing note
  A recording of a movie is a derivative of that movie. Record artifacts that
  will be committed from the synthetic movie (out/e2e/e2e_viewer.html, which
  also has verified ground truth) or from a permissively licensed real movie.
  See research/DATA.md for the per-dataset terms before committing anything.
`;
}

/* ── argument parsing ───────────────────────────────────────────────────── */

function fail(message, code = 2) {
  process.stderr.write(message.endsWith('\n') ? message : message + '\n');
  process.exit(code);
}

function parseArgs(argv) {
  const opts = { ...DEFAULTS, out: null, file: null };
  const number = (raw, flag) => {
    const v = Number(raw);
    if (!Number.isFinite(v) || v <= 0) fail(`${flag} needs a positive number, got "${raw}"`);
    return v;
  };

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    switch (arg) {
      case '--help': case '-h': process.stdout.write(helpText()); process.exit(0); break;
      case '--list': process.stdout.write(scenarioHelp()); process.exit(0); break;
      case '--allow-skip': opts.allowSkip = true; break;
      case '--out': opts.out = resolve(argv[++i] || ''); break;
      case '--scenario': opts.scenario = argv[++i] || ''; break;
      case '--width': opts.width = number(argv[++i], '--width'); break;
      case '--height': opts.height = number(argv[++i], '--height'); break;
      case '--scale': opts.scale = number(argv[++i], '--scale'); break;
      case '--theme': opts.theme = argv[++i] || ''; break;
      case '--gif-width': opts.gifWidth = number(argv[++i], '--gif-width'); break;
      case '--gif-fps': opts.gifFps = number(argv[++i], '--gif-fps'); break;
      case '--gif-crop': opts.gifCrop = argv[++i] || ''; break;
      case '--verify-frames': opts.verifyFrames = number(argv[++i], '--verify-frames'); break;
      case '--zoom': opts.zoom = number(argv[++i], '--zoom'); break;
      case '--shot-frames': {
        const raw = (argv[++i] || '').trim();
        opts.shotFrames = raw ? raw.split(',').map((f) => {
          const v = Number(f.trim());
          if (!Number.isInteger(v) || v < 0) fail(`--shot-frames wants frame indices, got "${f}"`);
          return v;
        }) : [];
        break;
      }
      case '--play': {
        const raw = (argv[++i] || '').trim();
        const m = /^(\d+):(\d+)$/.exec(raw);
        if (!m) fail(`--play wants FROM:TO, got "${raw}"`);
        opts.play = { from: Number(m[1]), to: Number(m[2]) };
        if (opts.play.to <= opts.play.from) fail('--play needs TO greater than FROM');
        break;
      }
      case '--frame': {
        const raw = argv[++i];
        const v = Number(raw);
        if (!Number.isInteger(v) || v < 0) fail(`--frame needs a frame index, got "${raw}"`);
        opts.frame = v;
        break;
      }
      case '--no-video': opts.video = false; break;
      case '--gif': opts.gif = true; break;
      case '--mp4': opts.mp4 = true; break;
      case '--widths': {
        const raw = (argv[++i] || '').trim();
        opts.widths = raw === 'none' || raw === ''
          ? []
          : raw.split(',').map((w) => number(w.trim(), '--widths'));
        break;
      }
      default:
        if (arg.startsWith('-')) fail(`unknown option ${arg}\n\n${helpText()}`);
        if (opts.file) fail('give exactly one viewer HTML file');
        opts.file = resolve(arg);
    }
  }

  if (!opts.file) fail(`no viewer HTML given\n\n${helpText()}`);
  if (!existsSync(opts.file)) fail(`${opts.file} does not exist`, 1);
  if (!SCENARIOS[opts.scenario]) {
    fail(`unknown scenario "${opts.scenario}"\n\navailable:\n${scenarioHelp()}`);
  }
  if (opts.theme !== 'dark' && opts.theme !== 'light') {
    fail(`--theme must be dark or light, got "${opts.theme}"`);
  }
  if (!opts.out) opts.out = resolve(REPO, 'out/demo', opts.scenario);
  if ((opts.gif || opts.mp4) && !opts.video) {
    fail('--gif and --mp4 cut the recording, so they need it; drop --no-video');
  }
  if (opts.gifCrop !== 'movie' && opts.gifCrop !== 'full') {
    fail(`--gif-crop must be movie or full, got "${opts.gifCrop}"`);
  }
  return opts;
}

/* ── page-state waits ───────────────────────────────────────────────────── */

const MOUNT_TIMEOUT_MS = 30000;
const STATE_TIMEOUT_MS = 15000;

/** "Has this canvas been drawn into?", as page source shared by every wait.
 *
 *  It samples the whole canvas on a stride rather than a band at the top, and
 *  that is not a micro-optimisation gone wrong — it is the fix for a real
 *  failure. The movie is centred and letterboxed inside the stage, so whenever
 *  the stage is taller than it is wide (which is what happens at 1024 px once
 *  the side panel has taken its share) the top of the canvas is empty margin.
 *  A top-band check reads that as "never painted" and waits forever.
 */
//  Installed into every context with addInitScript rather than pasted into each
//  wait, because Playwright evaluates a string predicate as an *expression* and
//  a pasted function declaration is a syntax error there. It only adds one
//  window function; it does not touch the viewer.
const HAS_CONTENT_INIT = () => {
  window.__mtrackDemoHasContent = (canvas) => {
    if (!canvas || !canvas.width || !canvas.height) return false;
    const ctx = canvas.getContext('2d');
    if (!ctx) return false;
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const step = Math.max(1, Math.floor(Math.min(canvas.width, canvas.height) / 64)) * 4;
    let seen = -1;
    for (let i = 0; i < data.length; i += step) {
      if (data[i + 3] === 0) continue;
      if (seen < 0) seen = data[i];
      else if (data[i] !== seen) return true;
    }
    return false;
  };
};

/** Measure a canvas so a blank capture is a number, not an impression.
 *
 *  A canvas that was never drawn into is uniformly transparent; a canvas that
 *  was cleared to a background colour is uniformly opaque. Both are "blank" for
 *  the purpose of a demo, and only `distinct` separates either from a real
 *  frame, so all of it is recorded.
 */
async function probeCanvas(page, selector) {
  return page.evaluate((sel) => {
    const canvas = document.querySelector(sel);
    if (!canvas || !canvas.width || !canvas.height) return null;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    const step = Math.max(1, Math.floor(Math.min(canvas.width, canvas.height) / 96));
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const seen = new Set();
    let min = 255;
    let max = 0;
    let sum = 0;
    let n = 0;
    let opaque = 0;
    for (let y = 0; y < canvas.height; y += step) {
      for (let x = 0; x < canvas.width; x += step) {
        const i = (y * canvas.width + x) * 4;
        const luma = Math.round(0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]);
        if (data[i + 3] !== 0) opaque++;
        if (luma < min) min = luma;
        if (luma > max) max = luma;
        sum += luma;
        n++;
        if (seen.size < 512) seen.add(luma);
      }
    }
    return {
      width: canvas.width,
      height: canvas.height,
      sampled: n,
      opaqueFraction: n ? Number((opaque / n).toFixed(3)) : 0,
      lumaMin: min,
      lumaMax: max,
      lumaMean: n ? Number((sum / n).toFixed(1)) : 0,
      distinctLuma: seen.size,
    };
  }, selector);
}

/** Any date-like text visible in the page right now.
 *
 *  A committed screenshot that silently carries a date stops being reproducible,
 *  and the honest way to state that is to measure it rather than to promise it.
 *  The viewer's own transport shows experiment time, but a result bundle carries
 *  a "Generated <timestamp> UTC" provenance line, and a panel that prints it
 *  dates every still that shows it.
 */
async function datedText(page) {
  return page.evaluate(() => {
    const DATE = /\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\s*(?:UTC|Z))?)?/g;
    const found = new Set();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    // Only what the camera would catch. Searching body.innerText instead would
    // flag the provenance line even when it is scrolled below the fold of the
    // side panel and appears in no pixel of the screenshot — a false alarm that
    // makes the honest answer ("this one is dated, that one is not") useless.
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const matches = (node.nodeValue || '').match(DATE);
      if (!matches) continue;
      const el = node.parentElement;
      if (!el) continue;
      const r = el.getBoundingClientRect();
      const onScreen = r.width > 0 && r.height > 0
        && r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
      if (!onScreen) continue;
      const style = getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0') continue;
      for (const m of matches) found.add(m.trim());
    }
    return [...found];
  });
}

/** Wait until the app is genuinely usable, not merely loaded.
 *
 *  `load` fires before the sprite sheet decodes, so a screenshot taken then
 *  catches an empty stage. The movie canvas holding more than one luminance is
 *  the first moment a frame is really on screen.
 */
async function waitMounted(page, expectMovie) {
  await page.waitForSelector('#mtrack-app', { state: 'visible', timeout: MOUNT_TIMEOUT_MS });

  const fatal = await page.evaluate(() => {
    const el = document.querySelector('.fatal');
    return el ? (el.textContent || '').slice(0, 400) : null;
  });
  if (fatal) throw new Error('the viewer rendered its fatal error panel: ' + fatal);

  // The rows are built with the page; they show once a tab opens the drawer.
  await page.waitForSelector('div.tr', { state: 'attached', timeout: MOUNT_TIMEOUT_MS });

  if (expectMovie) {
    await page.waitForFunction(
      () => window.__mtrackDemoHasContent(document.querySelector('.stage canvas.image')),
      null,
      { timeout: MOUNT_TIMEOUT_MS }
    );
  }
  await settle(page);
}

/** Let layout, fonts and any queued canvas repaint finish. */
async function settle(page) {
  await page.evaluate(async () => {
    if (document.fonts && document.fonts.ready) await document.fonts.ready;
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  });
}

/** Keep the clip's closing frame on screen after its end marker.
 *
 *  The cut is taken between wall-clock marks, but Chromium's screencast is
 *  change-driven: once playback pauses, the screen stops changing and no new
 *  video frames are emitted. ffmpeg's `fps` filter still needs a frame for the
 *  clip's last slot, so it takes the next one that exists. The tour seeks
 *  back to the busiest frame, which would make the GIF jump backward.
 *
 *  Holding here means the next emitted frame is still the frame the clip ended
 *  on, so an overrun duplicates it instead of showing something else.
 */
async function holdLastFrame(page, ms = 900) {
  await settle(page);
  await page.waitForTimeout(ms);
}

/** The frame the transport says it is on, read from the counter the user reads. */
async function currentFrame(page) {
  return page.evaluate(() => {
    const b = document.querySelector('.counter b');
    return b ? Number(b.textContent) : NaN;
  });
}

async function movieShape(page) {
  return page.evaluate(() => {
    const scrub = document.querySelector('input.scrub');
    return {
      nFrames: scrub ? Number(scrub.max) + 1 : 0,
      tracks: document.querySelectorAll('.tab .badge').length
        ? Number(document.querySelector('.tab .badge').textContent)
        : null,
    };
  });
}

/** Seek through the real transport, then assert we arrived.
 *
 *  Setting the range input's value directly would skip the keyboard path a user
 *  actually takes, and would silently "succeed" against a broken transport. Home
 *  plus shift-stepped arrows is exact and cheap: shift moves ten frames.
 */
async function canvasSignature(page) {
  return page.evaluate(() => {
    const canvas = document.querySelector('.stage canvas.image');
    if (!canvas || !canvas.width) return null;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const step = Math.max(4, Math.floor(data.length / 4096 / 4) * 4);
    let hash = 0;
    for (let i = 0; i < data.length; i += step) {
      hash = (hash * 31 + data[i] + data[i + 1] * 3 + data[i + 2] * 7) | 0;
    }
    return hash;
  });
}

async function seekTo(page, frame) {
  const startFrame = await currentFrame(page);
  const before = startFrame === frame ? null : await canvasSignature(page);

  await page.locator('body').click({ position: { x: 4, y: 4 } }).catch(() => {});
  await page.keyboard.press('Home');
  await page.waitForFunction(() => {
    const b = document.querySelector('.counter b');
    return b && Number(b.textContent) === 0;
  }, null, { timeout: STATE_TIMEOUT_MS });

  for (let i = 0; i < Math.floor(frame / 10); i++) await page.keyboard.press('Shift+ArrowRight');
  for (let i = 0; i < frame % 10; i++) await page.keyboard.press('ArrowRight');

  await page.waitForFunction((target) => {
    const b = document.querySelector('.counter b');
    return b && Number(b.textContent) === target;
  }, frame, { timeout: STATE_TIMEOUT_MS });

  // The counter updates synchronously; the movie does not. Frame tiles decode
  // asynchronously, so on a large movie the stage can still be showing the old
  // frame — measured: three stills of a real 15 MB EB1 viewer captured a dark
  // frame 0 while the counter already read 55. Waiting for the canvas itself to
  // change is the only wait that actually means "this frame is on screen".
  if (before !== null) {
    await page.waitForFunction(
      (prev) => {
        const canvas = document.querySelector('.stage canvas.image');
        if (!canvas || !canvas.width) return false;
        const ctx = canvas.getContext('2d');
        if (!ctx) return false;
        const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        const step = Math.max(4, Math.floor(data.length / 4096 / 4) * 4);
        let hash = 0;
        for (let i = 0; i < data.length; i += step) {
          hash = (hash * 31 + data[i] + data[i + 1] * 3 + data[i + 2] * 7) | 0;
        }
        return hash !== prev;
      },
      before,
      { timeout: STATE_TIMEOUT_MS }
    );
  }
  await settle(page);
}

/** Play until the movie has actually been through `throughFrame`.
 *
 *  Counting frame changes in the page rather than waiting a computed number of
 *  seconds means a slow machine records a slower but complete pass instead of a
 *  truncated one.
 */
/** Step exactly one frame forward with the real key, and wait for the movie to
 *  catch up. Used for the consecutive-frame linking check, where the whole point
 *  is that the view transform must not change between captures — so this never
 *  re-seeks from zero the way seekTo does. */
async function stepFrame(page) {
  const before = await currentFrame(page);
  const signature = await canvasSignature(page);
  await page.locator('body').click({ position: { x: 4, y: 4 } }).catch(() => {});
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction((prev) => {
    const b = document.querySelector('.counter b');
    return b && Number(b.textContent) === prev + 1;
  }, before, { timeout: STATE_TIMEOUT_MS });
  if (signature !== null) {
    await page.waitForFunction((prev) => {
      const canvas = document.querySelector('.stage canvas.image');
      if (!canvas || !canvas.width) return false;
      const ctx = canvas.getContext('2d');
      if (!ctx) return false;
      const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      const step = Math.max(4, Math.floor(data.length / 4096 / 4) * 4);
      let hash = 0;
      for (let i = 0; i < data.length; i += step) {
        hash = (hash * 31 + data[i] + data[i + 1] * 3 + data[i + 2] * 7) | 0;
      }
      return hash !== prev;
    }, signature, { timeout: STATE_TIMEOUT_MS });
  }
  await settle(page);
  return before + 1;
}

async function playThrough(page, throughFrame) {
  await page.evaluate(() => {
    const counter = document.querySelector('.counter b');
    window.__demoPlayback = { changes: 0, maxFrame: counter ? Number(counter.textContent) : 0 };
    const observer = new MutationObserver(() => {
      const b = document.querySelector('.counter b');
      if (!b) return;
      const f = Number(b.textContent);
      window.__demoPlayback.changes++;
      if (f > window.__demoPlayback.maxFrame) window.__demoPlayback.maxFrame = f;
    });
    observer.observe(document.querySelector('.counter'), {
      childList: true, subtree: true, characterData: true,
    });
    window.__demoPlaybackObserver = observer;
  });

  await page.keyboard.press('Space');
  await page.waitForFunction(
    () => document.querySelector('.btn.icon.play')?.getAttribute('aria-label') === 'Pause',
    null,
    { timeout: STATE_TIMEOUT_MS }
  );
  await page.waitForFunction(
    (target) => window.__demoPlayback && window.__demoPlayback.maxFrame >= target,
    throughFrame,
    { timeout: 120000 }
  );
  await page.keyboard.press('Space');
  await page.waitForFunction(
    () => document.querySelector('.btn.icon.play')?.getAttribute('aria-label') === 'Play',
    null,
    { timeout: STATE_TIMEOUT_MS }
  );
  const played = await page.evaluate(() => {
    if (window.__demoPlaybackObserver) window.__demoPlaybackObserver.disconnect();
    return window.__demoPlayback;
  });
  return played;
}

/** Is the drawer open at this tab? */
async function tabOpen(page, id) {
  return page.evaluate((tab) => !!document.querySelector('#mtrack-app.drawer-open')
    && document.querySelector('#tab-' + tab)?.getAttribute('aria-selected') === 'true', id);
}

/** Take focus off whatever control a click left it on, so the movie keys
 *  (Space, the arrows) reach the page and not a focused button. */
async function blur(page) {
  await page.evaluate(() => { if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); });
}

/** Click the requested tab to open the drawer. Leave it alone if it is
 *  already open, since clicking the active tab closes the drawer. */
async function openTab(page, id) {
  if (!(await tabOpen(page, id))) await page.locator('#tab-' + id).click();
  await page.waitForFunction((tab) => {
    const btn = document.querySelector('#tab-' + tab);
    const pane = document.querySelector('#pane-' + tab);
    return !!document.querySelector('#mtrack-app.drawer-open')
      && btn && pane && btn.getAttribute('aria-selected') === 'true'
      && pane.classList.contains('active');
  }, id, { timeout: STATE_TIMEOUT_MS });

  // Plots and the kymograph draw lazily when their tab opens; wait for every
  // canvas in the pane to hold real content before calling the tab ready.
  await page.waitForFunction((tab) => {
    const pane = document.querySelector('#pane-' + tab);
    if (!pane) return false;
    const canvases = Array.from(pane.querySelectorAll('canvas'));
    return !canvases.length || canvases.every(window.__mtrackDemoHasContent);
  }, id, { timeout: STATE_TIMEOUT_MS });
  await settle(page);
}

/** Open one of the Results tab's sections (`stats-sec`, `plots-sec`) and
 *  scroll the pane so it starts at the top. Stats and Plots are closed
 *  <details> under Results, and Plots draws
 *  when its section opens, so every canvas in it must hold content first. */
async function openResultsSection(page, cls) {
  await openTab(page, 'summary');
  const sel = '#pane-summary details.' + cls;
  const details = page.locator(sel);
  if (!(await details.count())) throw new Error('the Results tab has no section ' + cls);
  if (!(await details.evaluate((node) => node.open))) await details.locator('summary').first().click();
  await page.waitForFunction((s) => {
    const node = document.querySelector(s);
    if (!node || !node.open) return false;
    const canvases = Array.from(node.querySelectorAll('canvas'));
    return !canvases.length || canvases.every(window.__mtrackDemoHasContent);
  }, sel, { timeout: STATE_TIMEOUT_MS });
  await page.evaluate((s) => {
    const pane = document.querySelector('#pane-summary');
    const node = document.querySelector(s);
    pane.scrollTop = Math.max(0, node.getBoundingClientRect().top - pane.getBoundingClientRect().top + pane.scrollTop - 8);
  }, sel);
  await settle(page);
}

async function closeResultsSection(page, cls) {
  const details = page.locator('#pane-summary details.' + cls);
  if (await details.evaluate((node) => node.open)) await details.locator('summary').first().click();
  await page.waitForFunction((s) => !document.querySelector(s).open, '#pane-summary details.' + cls,
    { timeout: STATE_TIMEOUT_MS });
  await settle(page);
}

/** The tool strip's Layers popover, which holds the display
 *  toggles (#mtrack-display-bar), the colour menu, contrast and the theme. */
const LAYERS_BUTTON = '.toolstrip button[aria-label="Layers"]';
const LAYERS_POP = '#mtrack-app .popover.layers-pop';

async function openLayers(page) {
  const pop = page.locator(LAYERS_POP);
  if (await pop.isVisible()) return;
  await page.locator(LAYERS_BUTTON).click();
  await pop.waitFor({ state: 'visible', timeout: STATE_TIMEOUT_MS });
}

/** Close it with its own button, then take focus off the button so a later
 *  Space plays the movie instead of pressing Layers. */
async function closeLayers(page) {
  const pop = page.locator(LAYERS_POP);
  if (await pop.isVisible()) await page.locator(LAYERS_BUTTON).click();
  await pop.waitFor({ state: 'hidden', timeout: STATE_TIMEOUT_MS });
  await blur(page);
  await settle(page);
}

/** A labelled toggle in the Layers popover, by its description.
 *
 *  A toggle's accessible name is its visible word ("Comets") and its
 *  description is the tooltip ("Show comet markers"); both are matched. */
const TOGGLE_SCOPES = [LAYERS_POP + ' #mtrack-display-bar'];
const toggleSelector = (label) => TOGGLE_SCOPES
  .map((scope) => `${scope} .btn[aria-label="${label}"], ${scope} .btn[title="${label}"]`).join(', ');

async function setToggle(page, ariaLabel, on) {
  await openLayers(page);
  const button = page.locator(toggleSelector(ariaLabel)).first();
  if (!(await button.count())) throw new Error('no toggle named: ' + ariaLabel);
  const pressed = await button.getAttribute('aria-pressed');
  if ((pressed === 'true') !== on) {
    await button.click();
    await page.waitForFunction(
      ([selector, want]) => {
        const el = document.querySelector(selector);
        return el && (el.getAttribute('aria-pressed') === 'true') === want;
      },
      [toggleSelector(ariaLabel), on],
      { timeout: STATE_TIMEOUT_MS }
    );
  }
  await closeLayers(page);
}

/** Every track's [start, end] frame span, read out of the track table.
 *
 *  The table is virtualised — only the rows near the scroll position exist in
 *  the DOM — so this scrolls it through and accumulates. Worth the trouble
 *  because the alternative is guessing which frame to photograph.
 */
async function trackSpans(page) {
  // A closed drawer lays the table out at no height, so its virtualiser holds
  // only the first rows: open it at Tracks to read, and put it back after, so
  // a still taken next shows the page as it was.
  const wasOpen = await page.evaluate(() => !!document.querySelector('#mtrack-app.drawer-open'));
  const wasTab = await page.evaluate(() => document.querySelector('[role="tab"][aria-selected="true"]')?.id || null);
  await openTab(page, 'tracks');
  const spans = await page.evaluate(async () => {
    const scroll = document.querySelector('.tbl-scroll');
    if (!scroll) return [];
    const spans = new Map();
    // The columns are found by their headers: the review
    // column shows only once a track has a verdict, and the growth rate sits
    // between the id and the start frame.
    const colOf = (prefix) => document.querySelector(`[role="columnheader"][title^="${prefix}"]`)?.getAttribute('aria-colindex');
    const startCol = colOf('start');
    const endCol = colOf('end');
    if (!startCol || !endCol) throw new Error('the track table has no start or end column');
    const harvest = () => {
      for (const row of document.querySelectorAll('div.tr')) {
        const id = row.getAttribute('data-id');
        const start = Number(row.querySelector(`.td[aria-colindex="${startCol}"]`)?.textContent);
        const end = Number(row.querySelector(`.td[aria-colindex="${endCol}"]`)?.textContent);
        if (id !== null && Number.isFinite(start) && Number.isFinite(end)) {
          spans.set(id, { start, end });
        }
      }
    };
    const step = Math.max(1, scroll.clientHeight - 40);
    const previous = scroll.scrollTop;
    for (let top = 0; ; top += step) {
      scroll.scrollTop = top;
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      harvest();
      if (top + scroll.clientHeight >= scroll.scrollHeight) break;
    }
    scroll.scrollTop = previous;
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    return [...spans.values()];
  });
  if (!wasOpen) await page.locator('#tab-tracks').click();
  else if (wasTab && wasTab !== 'tab-tracks') await page.locator('#' + wasTab).click();
  await page.waitForFunction((open) => !!document.querySelector('#mtrack-app.drawer-open') === open, wasOpen,
    { timeout: STATE_TIMEOUT_MS });
  await blur(page);
  await settle(page);
  return spans;
}

/** The frame where the most tracks are simultaneously alive.
 *
 *  A blind "60% of the way in" is wrong on real data and wrong in the worst way:
 *  measured on cil-40366-eb1, tracking produced 27 tracks that all end by frame
 *  40 of 93, so the 60% frame showed a beautiful cell full of comets and not one
 *  overlaid trajectory — a still that reads as "this tool found nothing". The
 *  busiest frame is the honest answer to "show it working", and it is derived
 *  from the result rather than assumed.
 */
async function busiestFrame(page, nFrames, fallbackFraction = 0.6, pinned = null) {
  if (pinned !== null) {
    const frame = Math.max(0, Math.min(nFrames - 1, pinned));
    const spans = await trackSpans(page);
    const live = spans.filter((s) => s.start <= frame && frame <= s.end).length;
    return { frame, liveTracks: live, basis: 'pinned', trackCount: spans.length };
  }
  const spans = await trackSpans(page);
  const fallback = Math.max(0, Math.min(nFrames - 1, Math.floor(nFrames * fallbackFraction)));
  if (!spans.length) return { frame: fallback, liveTracks: null, basis: 'fallback' };

  let best = fallback;
  let bestCount = -1;
  for (let f = 0; f < nFrames; f++) {
    let count = 0;
    for (const s of spans) if (s.start <= f && f <= s.end) count++;
    // Strictly greater keeps the earliest of equally busy frames, which is
    // reproducible and tends to be where the tails have most history behind
    // them without the field having thinned out.
    if (count > bestCount) { bestCount = count; best = f; }
  }
  return { frame: best, liveTracks: bestCount, basis: 'busiest', trackCount: spans.length };
}

/** Select the row of track `id`, scrolling the virtualised table to it, and
 *  end up with it selected.
 *
 *  A row click is a *toggle* (table.js: clicking the selected row clears the
 *  selection), so a blind click on an already-selected row deselects it. That
 *  cost a whole recording: the curation beat clicked the row it had selected two
 *  beats earlier, every curate control stayed disabled, and the still captured
 *  the "Select a track first" refusal instead of a working curation bar. So the
 *  current selection is read first, and the postcondition is asserted. Focus
 *  ends in the table either way: `app.js` refuses single-key shortcuts while an
 *  interactive control has focus, so a `press('v')` after a button press went
 *  into the button. The tour picks a track by id from the saved track table.
 */
async function selectRowById(page, id) {
  await openTab(page, 'tracks');
  const found = await page.evaluate(async (want) => {
    const scroll = document.querySelector('.tbl-scroll');
    const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    const step = Math.max(1, scroll.clientHeight - 40);
    for (let top = 0; ; top += step) {
      scroll.scrollTop = top;
      await frame();
      const row = document.querySelector(`div.tr[data-id="${want}"]`);
      if (row) {
        const r = row.getBoundingClientRect();
        const s = scroll.getBoundingClientRect();
        if (r.top >= s.top && r.bottom <= s.bottom) return true;
      }
      if (top + scroll.clientHeight >= scroll.scrollHeight) return false;
    }
  }, String(id));
  if (!found) throw new Error('no row for track ' + id + ' in the track table');
  const row = page.locator(`div.tr[data-id="${id}"]`);
  const already = await page.evaluate(
    () => document.querySelector('div.tr.sel')?.getAttribute('data-id') ?? null
  );
  if (already !== String(id)) await row.click();
  await page.locator('.tbl-scroll').focus();
  await page.waitForFunction(
    (want) => document.querySelector('div.tr.sel')?.getAttribute('data-id') === want,
    String(id),
    { timeout: STATE_TIMEOUT_MS }
  );
  await settle(page);
  return String(id);
}

/** A small CSV reader for the saved track table: quoted fields, no '#' lines. */
function parseCsv(text) {
  const rows = [];
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim() || line.startsWith('#')) continue;
    const out = [];
    let cur = '';
    let quoted = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (quoted) {
        if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; } else if (ch === '"') quoted = false; else cur += ch;
      } else if (ch === '"') quoted = true;
      else if (ch === ',') { out.push(cur); cur = ''; } else cur += ch;
    }
    out.push(cur);
    rows.push(out);
  }
  return rows;
}

/** The track that leads the saved track table on one column, selected.
 *
 *  Finding the track worth looking at is data-driven: whichever track this
 *  movie's longest is, that is the one the kymograph shows. Nothing here
 *  hardcodes a track id. The drawer's table has five columns
 *  (id, growth rate, start, end, points)
 *  and "every other measurement is on the Track tab and in the saved tables"
 *  (table.js), so the measurement is read where a reader now finds it: the
 *  track table saved from the title row's File menu. Ties keep the table's
 *  order, as a stable sort would.
 */
async function selectTopTrackBy(page, column, ascending = false) {
  const fileBtn = page.locator('.hdr button.file-btn');
  const menu = page.locator('#mtrack-app .popover.file-pop');
  if (!(await menu.isVisible())) await fileBtn.click();
  await menu.waitFor({ state: 'visible', timeout: STATE_TIMEOUT_MS });
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: STATE_TIMEOUT_MS }),
    page.locator('#mtrack-app .popover.file-pop .xrow[data-export="tracks"] > button:first-of-type').click(),
  ]);
  const text = readFileSync(await download.path(), 'utf8');
  await fileBtn.click();
  await menu.waitFor({ state: 'hidden', timeout: STATE_TIMEOUT_MS });
  await blur(page);
  // The save's reply ("Track table, all tracks: … Downloaded …") holds the
  // status line for 6 s. It belongs to the recorder, not to the tour, so the
  // stills that follow wait for it to clear.
  await page.waitForFunction(() => !(document.querySelector('.curate-say .say-text')?.textContent || ''),
    null, { timeout: STATE_TIMEOUT_MS });
  const [head, ...body] = parseCsv(text);
  const idAt = head.indexOf('track_id');
  const at = head.indexOf(column);
  if (idAt < 0 || at < 0) throw new Error('the saved track table has no ' + (at < 0 ? column : 'track_id') + ' column');
  let best = null;
  for (const row of body) {
    const v = Number(row[at]);
    if (!Number.isFinite(v)) continue;
    if (!best || (ascending ? v < best.v : v > best.v)) best = { id: row[idAt], v };
  }
  if (!best) throw new Error('no track has a value in the saved table\'s ' + column + ' column');
  return selectRowById(page, best.id);
}

/** Choose an option in one of the Layers popover's dropdowns, by accessible
 *  name, and close the popover again so the still shows the movie. */
async function chooseOption(page, ariaLabel, value) {
  await openLayers(page);
  const select = page.locator(`${LAYERS_POP} select.sel[aria-label="${ariaLabel}"]`).first();
  if (!(await select.count())) throw new Error('no dropdown named: ' + ariaLabel);
  await select.selectOption(value);
  await page.waitForFunction(
    ([label, want]) => document.querySelector(`select.sel[aria-label="${label}"]`)?.value === want,
    [ariaLabel, value],
    { timeout: STATE_TIMEOUT_MS }
  );
  await closeLayers(page);
}

/** Scroll a side panel pane to the bottom, so a still can show what a 900 px
 *  window cuts off. Returns whether there was anything below the fold. */
async function scrollPaneToEnd(page, id) {
  const moved = await page.evaluate((tab) => {
    const pane = document.querySelector('#pane-' + tab);
    if (!pane) return false;
    const before = pane.scrollTop;
    pane.scrollTop = pane.scrollHeight;
    return pane.scrollTop > before;
  }, id);
  await settle(page);
  return moved;
}

/** Scroll a side panel pane so the section headed `heading` starts at its top,
 *  or as near as the pane's scroll range allows.
 *
 *  The redesigned panels are roomier than a 900 px window: the Selected pane's
 *  projection chart and segment list, and the Stats tab's lower tables and
 *  termination estimators, start below the fold. A still that claims to show
 *  them has to scroll to them. Returns the heading's text, or throws when the
 *  pane has no such heading, so a renamed section fails the run instead of
 *  silently photographing the wrong part of the panel. */
async function scrollPaneToHeading(page, id, heading) {
  const found = await page.evaluate(([tab, text]) => {
    const pane = document.querySelector('#pane-' + tab);
    if (!pane) return null;
    const head = [...pane.querySelectorAll('h2, h3')]
      .find((node) => (node.textContent || '').trim().startsWith(text));
    if (!head) return null;
    const offset = head.getBoundingClientRect().top - pane.getBoundingClientRect().top + pane.scrollTop;
    pane.scrollTop = Math.max(0, offset - 16);
    return (head.textContent || '').trim();
  }, [id, heading]);
  if (!found) throw new Error(`no section headed "${heading}" in the ${id} pane`);
  await settle(page);
  return found;
}

/** Zoom in by `steps` presses of the real + key, 1.35x each, centred on the
 *  stage. Use + and - to zoom
 *  (listed in Help) and the status line's readout shows the magnification.
 *  Waits on that readout, which is the only evidence that the view actually
 *  changed. Returns the readout text. */
async function zoomIn(page, steps) {
  const readout = page.locator('.statusline .zoom-readout').first();
  if (!(await readout.count())) throw new Error('no zoom readout found');
  const read = () => page.evaluate(
    () => (document.querySelector('.statusline .zoom-readout') || {}).textContent || ''
  );
  await blur(page);
  for (let i = 0; i < steps; i++) {
    const before = await read();
    await page.keyboard.press('+');
    await page.waitForFunction(
      (prev) => ((document.querySelector('.statusline .zoom-readout') || {}).textContent || '') !== prev,
      before,
      { timeout: STATE_TIMEOUT_MS }
    );
  }
  await settle(page);
  return read();
}

async function setTheme(page, theme) {
  const current = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (current === theme) return;
  // Use the button in the Layers popover because it also
  // resets the cached palettes the canvases read.
  await openLayers(page);
  await page.locator(LAYERS_POP + ' .theme-toggle').first().click();
  await page.waitForFunction(
    (want) => document.documentElement.getAttribute('data-theme') === want,
    theme,
    { timeout: STATE_TIMEOUT_MS }
  );
  await closeLayers(page);
}

/* ── capture ────────────────────────────────────────────────────────────── */

/** Everything one run collects, so the manifest is a record and not a retelling. */
function createRecorder(page, outDir, notes) {
  let index = 0;
  return {
    stills: [],
    async shot(label, description, extra = {}) {
      index += 1;
      const name = String(index).padStart(2, '0') + '-' + label + '.png';
      const path = join(outDir, 'stills', name);
      await settle(page);
      await page.screenshot({ path, animations: 'disabled' });
      const canvas = await probeCanvas(page, '.stage canvas.image');
      const viewport = page.viewportSize();
      const dated = await datedText(page);
      const record = {
        file: 'stills/' + name,
        label,
        description,
        bytes: statSync(path).size,
        viewport,
        frame: await currentFrame(page),
        movieCanvas: canvas,
        datedText: dated,
        ...extra,
      };
      this.stills.push(record);
      const blank = canvas && canvas.distinctLuma <= 2;
      notes.push(
        `still ${record.file}  ${record.bytes} B  ${viewport.width}x${viewport.height}` +
        (Number.isFinite(record.frame) ? `  frame=${record.frame}` : '') +
        (canvas ? `  canvasLuma=${canvas.lumaMin}..${canvas.lumaMax} distinct=${canvas.distinctLuma}` : '  canvas=absent') +
        (blank ? '  ** LOOKS BLANK **' : '') +
        (dated.length ? `  ** DATED: ${dated.join(', ')} **` : '')
      );
      return record;
    },
  };
}

/* ── scenarios ──────────────────────────────────────────────────────────── */

const SCENARIOS = {
  tour: {
    summary: 'the whole story in order: the movie loads, plays with tracks overlaid, '
      + 'tails recoloured by growth state, one track in close-up with its kymograph, '
      + 'the population numbers and their QC, the distributions, then hand curation',
    needsMovie: true,
    async run(ctx) {
      const { page, rec, mark, opts } = ctx;
      const { nFrames } = await movieShape(page);

      // Bounds-check before anything is written, so a bad range fails with an
      // empty output directory rather than one orphaned screenshot.
      if (opts.play && opts.play.to > nFrames - 1) {
        fail(`--play TO is ${opts.play.to}, but this movie has ${nFrames} frames `
          + `(last index ${nFrames - 1})`);
      }

      // Derived from the result, not from a fraction of the movie: the frame to
      // photograph is the one where the most tracks are alive at once.
      const busiest = await busiestFrame(page, nFrames, 0.6, opts.frame);

      await rec.shot('loaded', 'First frame as it opens: the title row carries the growth rate and '
        + 'how far to trust it, the tool strip and status line sit above the movie, and the '
        + 'drawer is closed, its tabs (Tracks with the track count, Marks, Results) one click '
        + 'away.');

      // The GIF and mp4 are cut from these two marks, so the playback span sets
      // the recording's length. --play bounds it; without it the pass runs from
      // wherever the viewer opened through the last frame, which on a long movie
      // is what puts the hero image over any committable size. Frame range is
      // one lever of three — width and fps trade against it — but it is the only
      // one that changes what is shown rather than how finely.
      const playTo = opts.play ? opts.play.to : nFrames - 1;
      if (opts.play) await seekTo(page, opts.play.from);
      mark('play-start');
      const played = await playThrough(page, playTo);
      mark('play-end');
      await holdLastFrame(page);
      await seekTo(page, busiest.frame);
      await rec.shot('tracking', 'Paused after ' + (opts.play
        ? `playing frames ${opts.play.from} to ${opts.play.to}`
        : 'a full pass') + ' at the frame where the most tracks are '
        + 'alive at once: comets with their trajectory tails, coloured by track.',
        { framesAdvancedDuringPlayback: played.changes, frameChoice: busiest,
          playedRange: opts.play ? { from: opts.play.from, to: opts.play.to } : null });

      // "All tracks" is the obvious beat here and it is not usable for a still:
      // the ghost layer is a 0.8 px line at alpha 0.25 in mid-grey, which is
      // invisible over a noisy movie (see the report accompanying this file).
      // Colouring the tails by segment kind carries the same "the overlay knows
      // things" message, is legible, and draws its own legend.
      await chooseOption(page, 'Colour tracks by', 'direction');
      await page.waitForFunction(
        () => {
          // The key is in the strip under the movie. Use the floating image key in hosts
          // without that strip.
          const legend = document.querySelector('.legend-strip .legend')
            || document.querySelector('.stage .legend');
          return legend && getComputedStyle(legend).display !== 'none'
            && (legend.textContent || '').length > 0;
        },
        null,
        { timeout: STATE_TIMEOUT_MS }
      );
      await rec.shot('segment-colour', 'The same frame with tails coloured by growth, pause or '
        + 'shrink, and a legend the viewer draws for the mode it is in.');
      await chooseOption(page, 'Colour tracks by', 'track');

      const trackId = await selectTopTrackBy(page, 'duration_s');
      await openTab(page, 'track');
      // The projection chart leads the track's section; the segment list
      // follows its statistics.
      await scrollPaneToHeading(page, 'track', 'Track ' + trackId);
      await rec.shot('selected-track', 'Longest-lived track, found from the duration column of '
        + 'the saved track table: its path statistics, projection chart and '
        + 'growth/pause/shrink segmentation, in the drawer\'s Track tab.',
        { selectedTrackId: trackId });

      // Stats is the Results tab's "Statistics and flags" section.
      await openResultsSection(page, 'stats-sec');
      // The comet estimator pair on the Events table: one row each, per minute
      // and per µm of growth.
      const catastrophePerGrowthTime = await page.evaluate(() => {
        const rows = Array.from(document.querySelectorAll('#pane-summary .evtab tbody tr'));
        return rows
          .filter((tr) => /^(Unexplained ends|Back-gap reappearances)$/.test((tr.querySelector('th')?.textContent || '').trim()))
          .map((tr) => ({
            label: (tr.querySelector('th')?.textContent || '').trim(),
            value: (tr.querySelector('td')?.textContent || '').trim(),
          }));
      });
      if (catastrophePerGrowthTime.length !== 2
          || catastrophePerGrowthTime.some((row) => !row.value || row.value === '—')) {
        throw new Error(
          'the flagship Stats tab does not visibly name both catastrophe estimators: ' +
          JSON.stringify(catastrophePerGrowthTime),
        );
      }
      await rec.shot('summary', 'The Results tab\'s Statistics and flags section: the '
        + 'descriptive-statistics table (growth rate, path speed, duration, displacement) and the '
        + 'Events table with both comet disappearance estimators, per minute and per µm.',
        { catastrophePerGrowthTime });

      // The QC block is below the fold at 900 px, and it is the part that says
      // what not to trust — the least skippable section in the panel.
      if (await scrollPaneToEnd(page, 'summary')) {
        await rec.shot('summary-qc', 'The rest of the same section: the run table and the flags '
          + 'that say which numbers this movie does not support.');
      }

      // Plots is the Results tab's "Plots" section; the
      // statistics close first so the still holds the distributions alone.
      await closeResultsSection(page, 'stats-sec');
      await openResultsSection(page, 'plots-sec');
      await rec.shot('plots', 'Distributions behind the summary numbers, in the Results tab\'s '
        + 'Plots section.');

      // No Curate mode: editing is live whenever a track is
      // picked. The longest-lived track, still picked, is verified with v.
      await selectRowById(page, trackId);
      await page.keyboard.press('v');

      // Assert the edit landed instead of hoping. A refusal still writes a
      // message to the same status line, so a screenshot alone cannot tell a
      // verified track from "Select a track first" — the row's own class can.
      await page.waitForFunction(
        () => document.querySelector('div.tr.sel')?.classList.contains('verified') === true,
        null,
        { timeout: STATE_TIMEOUT_MS }
      );
      // The reply is the status line's, for 6 s, so it is read at once. The
      // Verify button went with the curation bar; the controls a picked track
      // now offers are Join, Split and Reject in the status line, and they
      // must be there and enabled.
      const feedback = await page.evaluate(() => {
        const say = document.querySelector('.curate-say');
        const acts = [...document.querySelectorAll('.pick-box:not([hidden]) .pick-act')]
          .filter((b) => !b.hidden && b.getClientRects().length);
        return {
          announcement: say ? say.querySelector('.say-text')?.textContent || '' : '',
          tone: say ? say.className : '',
          pickedTrack: (document.querySelector('.pick-box:not([hidden]) .pick-label')?.textContent || '').trim(),
          pickActions: acts.map((b) => (b.querySelector('.txt')?.textContent || b.textContent).trim()),
          pickActionsEnabled: acts.length > 0 && acts.every((b) => !b.disabled),
        };
      });
      if (/\b(warn|err)\b/.test(feedback.tone)) {
        throw new Error('curation refused the demo edit: ' + feedback.announcement);
      }
      for (const want of ['Join', 'Split', 'Reject']) {
        if (!feedback.pickActions.includes(want)) {
          throw new Error('the picked track shows no ' + want + ' in the status line: ' + JSON.stringify(feedback.pickActions));
        }
      }
      if (!feedback.pickActionsEnabled) throw new Error('curate controls stayed disabled');
      if (feedback.pickedTrack !== 'Track ' + trackId) {
        throw new Error('the status line names ' + JSON.stringify(feedback.pickedTrack) + ', not track ' + trackId);
      }
      await rec.shot('curate', 'Curation, live whenever a track is picked: the longest-lived track '
        + 'verified with v, its row ticked in the Tracks tab, and its Join, Split and Reject in the '
        + 'status line. Add a point, new track, delete point, undo/redo and the assistant\'s marks '
        + 'are keys listed under ?; the curation log, the curator\'s name and Open log are under '
        + 'File, More.', feedback);
    },
  },

  drugresponse: {
    summary: 'detection-only before/after for a drug experiment: raw detections with the track '
      + 'overlay off, two stable frames either side of the transition, and a recording that plays '
      + 'through it',
    needsMovie: true,
    async run(ctx) {
      const { page, rec, mark, opts } = ctx;
      const { nFrames } = await movieShape(page);
      const shots = opts.shotFrames.length ? opts.shotFrames : [
        Math.floor(nFrames * 0.45), Math.floor(nFrames * 0.8),
      ];

      // Tracks OFF, not de-emphasised. On a movie whose linking is known to be
      // artifactual, drawing trajectories at all would make the frame assert
      // something the data does not support — and the story here is entirely in
      // the detections, which are sound. Comets, tails, IDs and the ghost layer
      // all come off; only raw detections stay.
      await setToggle(page, 'Show comet markers', false);
      await setToggle(page, 'Show track tails', false);
      await setToggle(page, 'Show track ID labels', false);
      await setToggle(page, 'Show every track faintly', false);
      await setToggle(page, 'Show raw detections for this frame', true);

      for (const f of shots) {
        await seekTo(page, f);
        await rec.shot('f' + f + '-detections',
          'Raw detections only, no trajectories: frame ' + f + '.',
          { detectionsOnly: true });
      }

      // Play through the transition. Bounded rather than a full pass, because the
      // interesting interval is a few frames wide and a whole-movie pass buries it.
      if (opts.play) {
        await seekTo(page, opts.play.from);
        mark('play-start');
        await playThrough(page, opts.play.to);
        mark('play-end');
        await rec.shot('f' + (await currentFrame(page)) + '-after-playback',
          'Where the playback stopped.', { detectionsOnly: true });
      }

      // Evidence for the report, not for the demo: what the same frame looks like
      // if the trajectories this movie cannot support are drawn anyway.
      await setToggle(page, 'Show raw detections for this frame', false);
      await setToggle(page, 'Show comet markers', true);
      await setToggle(page, 'Show track tails', true);
      await seekTo(page, shots[0]);
      await rec.shot('f' + shots[0] + '-tracks-for-comparison',
        'The same pre-treatment frame with tracks drawn — kept only to judge whether showing '
        + 'them would mislead.', { detectionsOnly: false });
    },
  },

  linkcheck: {
    summary: 'linking diagnostic: one magnified region held fixed while the overlay is stripped '
      + 'back to raw detections, then stepped across consecutive frames to see whether a track '
      + 'follows one punctum or hops between them',
    needsMovie: true,
    async run(ctx) {
      const { page, rec, opts } = ctx;
      const { nFrames } = await movieShape(page);
      const choice = await busiestFrame(page, nFrames, 0.6, opts.frame);
      await seekTo(page, choice.frame);
      const magnification = await zoomIn(page, opts.zoom);
      const shared = { frameChoice: choice, magnification };

      // Track IDs on for every capture: without a label there is no way to tell
      // "this track followed the punctum" from "a different track happens to be
      // here now", which is the entire question the frame steps are asking.
      await setToggle(page, 'Show track ID labels', true);
      await rec.shot('f' + choice.frame + '-tracks',
        'Magnified: comet markers, tails and track IDs.', shared);

      // Detection quality and linking quality, separated. Same frame, same view.
      await setToggle(page, 'Show track tails', false);
      await setToggle(page, 'Show raw detections for this frame', true);
      await rec.shot('f' + choice.frame + '-detections-no-tails',
        'Same frame and view, tails off and every raw detection ringed: does the detector fire '
        + 'on puncta?', shared);

      await setToggle(page, 'Show comet markers', false);
      await rec.shot('f' + choice.frame + '-detections-only',
        'Raw detections alone over the movie, with nothing the linker produced.', shared);
      await setToggle(page, 'Show comet markers', true);
      await setToggle(page, 'Show raw detections for this frame', false);
      await setToggle(page, 'Show track tails', true);

      // Consecutive frames, view transform untouched.
      for (let i = 0; i < 2; i++) {
        const f = await stepFrame(page);
        await rec.shot('f' + f + '-tracks',
          'One frame later, identical view: each numbered marker should have moved along its own '
          + 'punctum, not jumped to a neighbouring one.', shared);
      }

      // The least straight track, and what the panel is willing to say about it.
      // Sorting on straightness ascending is how a reader finds the tracks whose
      // shape cannot support a path-derived speed, so this is the frame that
      // shows whether the viewer states a number it should not.
      const worstId = await selectTopTrackBy(page, 'straightness', true);
      await openTab(page, 'track');
      const panel = await page.evaluate(() => {
        const rows = {};
        for (const row of document.querySelectorAll('#pane-track .kv, #pane-track .row')) {
          const cells = row.querySelectorAll('span, b, div');
          if (cells.length >= 2) {
            rows[(cells[0].textContent || '').trim()] = (cells[cells.length - 1].textContent || '').trim();
          }
        }
        return { text: (document.querySelector('#pane-track')?.innerText || '').slice(0, 900), rows };
      });
      await rec.shot('worst-track-panel',
        'The least straight track selected, with the Track tab: does it state a speed for a '
        + 'track whose geometry cannot support one?',
        { ...shared, worstTrackId: worstId, panelText: panel.text });
    },
  },

  closeup: {
    summary: 'magnified diagnostic: are the drawn tracks sitting on real comets, or on '
      + 'background speckle? Same frame with tracks, then with raw detections, then bare movie',
    needsMovie: true,
    async run(ctx) {
      const { page, rec, opts } = ctx;
      const { nFrames } = await movieShape(page);
      const choice = await busiestFrame(page, nFrames, 0.6, opts.frame);
      await seekTo(page, choice.frame);
      const magnification = await zoomIn(page, opts.zoom);

      // Three captures of one identical frame at one identical magnification.
      // The comparison only means anything if nothing else moves between them,
      // which is why the frame and the zoom are established once, up front.
      const shared = { frameChoice: choice, magnification };
      await rec.shot('tracks', 'Magnified, with comet markers and trajectory tails: each marker '
        + 'should sit on a bright punctum.', shared);

      await setToggle(page, 'Show raw detections for this frame', true);
      await rec.shot('detections', 'The same frame with every raw detection added — what the '
        + 'detector fired on before linking and filtering.', shared);
      await setToggle(page, 'Show raw detections for this frame', false);

      await setToggle(page, 'Show comet markers', false);
      await setToggle(page, 'Show track tails', false);
      await rec.shot('bare', 'The same frame with the overlay off — the movie alone, to judge by '
        + 'eye which puncta are real.', shared);
      await setToggle(page, 'Show comet markers', true);
      await setToggle(page, 'Show track tails', true);
    },
  },

  frame: {
    summary: 'one still of the movie mid-playback and nothing else — for a README hero image',
    needsMovie: true,
    async run(ctx) {
      const { page, rec } = ctx;
      const { nFrames } = await movieShape(page);
      const busiest = await busiestFrame(page, nFrames, 0.6, ctx.opts.frame);
      await seekTo(page, busiest.frame);
      await rec.shot('frame', 'The frame where the most tracks are alive at once, with the '
        + 'trajectory overlay.', { frameChoice: busiest });
    },
  },
};

function scenarioHelp() {
  return Object.entries(SCENARIOS)
    .map(([name, s]) => `  ${name.padEnd(10)} ${s.summary}`)
    .join('\n') + '\n';
}

/* ── ffmpeg helpers (best effort, never required) ───────────────────────── */

function ffmpegAvailable(bin) {
  const probe = spawnSync(bin, ['-version'], { encoding: 'utf8' });
  return !probe.error && probe.status === 0;
}

function ffprobeVideo(file) {
  if (!ffmpegAvailable('ffprobe')) return { available: false };
  const run = spawnSync('ffprobe', [
    '-v', 'error',
    '-select_streams', 'v:0',
    '-count_frames',
    // Chromium's screencast writes no per-stream duration, only a container
    // one, so both are asked for and the container is the fallback. Without
    // this the duration reads null and every frame-extraction step silently
    // does nothing.
    '-show_entries', 'stream=nb_read_frames,width,height,avg_frame_rate,duration',
    '-show_entries', 'format=duration',
    '-of', 'json', file,
  ], { encoding: 'utf8' });
  if (run.status !== 0) return { available: true, error: (run.stderr || '').trim() };
  try {
    const parsed = JSON.parse(run.stdout);
    const stream = (parsed.streams || [])[0] || {};
    const raw = stream.duration && stream.duration !== 'N/A'
      ? stream.duration
      : (parsed.format || {}).duration;
    return {
      available: true,
      frames: Number(stream.nb_read_frames) || 0,
      width: stream.width,
      height: stream.height,
      avgFrameRate: stream.avg_frame_rate,
      durationS: raw ? Number(Number(raw).toFixed(2)) : null,
    };
  } catch (err) {
    return { available: true, error: String(err.message) };
  }
}

function extractFrames(file, dir, count, durationS) {
  if (!ffmpegAvailable('ffmpeg')) return { available: false };
  const written = [];
  for (let i = 0; i < count; i++) {
    // Evenly spaced, and never at 0 or the exact end where a screencast can
    // legitimately hold a partial frame.
    const at = durationS * ((i + 0.5) / count);
    const out = join(dir, 'frame-' + String(i).padStart(2, '0') + '.png');
    const run = spawnSync('ffmpeg', ['-nostdin', '-y', '-ss', at.toFixed(3), '-i', file,
      '-frames:v', '1', out], { encoding: 'utf8' });
    if (run.status === 0 && existsSync(out)) {
      written.push({ file: 'video-frames/' + basename(out), atS: Number(at.toFixed(3)), bytes: statSync(out).size });
    }
  }
  return { available: true, frames: written };
}

/** An optimised GIF of one segment, cropped by default to the movie itself.
 *
 *  A GIF of the whole 1440 px UI is both enormous and useless: scaled down far
 *  enough to be committable, every number in it is unreadable, and the stills
 *  already show the numbers better than a moving image can. Cropping to the
 *  movie canvas cuts the pixel count by roughly three quarters and leaves the
 *  one thing that has to move — comets tracking across frames.
 */
/** Build the crop+scale filter chain shared by the GIF and MP4 paths. */
function clipFilters(width, fps, crop) {
  const even = (n) => Math.max(2, Math.round(n / 2) * 2);
  const cropFilter = crop
    ? `crop=${even(crop.width)}:${even(crop.height)}:${even(crop.x)}:${even(crop.y)},`
    : '';
  return `${cropFilter}fps=${fps},scale=${even(width)}:-2:flags=lanczos`;
}

/** An H.264 clip of one segment.
 *
 *  Worth having alongside the GIF because of what this data is: a noisy
 *  fluorescence movie changes essentially every pixel every frame, which is the
 *  case GIF's per-frame palette and LZW handle worst. An inter-frame codec on
 *  the same seconds is smaller by more than an order of magnitude, so this is
 *  the only motion artifact small enough to consider committing.
 */
function makeMp4(file, out, startS, durationS, width, fps, crop) {
  if (!ffmpegAvailable('ffmpeg')) return { available: false };
  const run = spawnSync('ffmpeg', ['-nostdin', '-y',
    '-ss', startS.toFixed(3), '-t', durationS.toFixed(3), '-i', file,
    '-vf', clipFilters(width, fps, crop),
    '-c:v', 'libx264', '-preset', 'veryslow', '-crf', '28',
    '-pix_fmt', 'yuv420p', '-an', '-movflags', '+faststart',
    out], { encoding: 'utf8' });
  if (run.status !== 0) return { available: true, error: (run.stderr || '').slice(-400) };
  return { available: true, bytes: statSync(out).size };
}

function makeGif(file, out, startS, durationS, width, fps, crop) {
  if (!ffmpegAvailable('ffmpeg')) return { available: false };
  // Two passes: a per-clip palette is what keeps a noisy microscopy frame from
  // banding into mush at GIF's 256 colours.
  const palette = out.replace(/\.gif$/, '') + '.palette.png';
  const filters = clipFilters(width, fps, crop);
  const one = spawnSync('ffmpeg', ['-nostdin', '-y', '-ss', startS.toFixed(3), '-t', durationS.toFixed(3),
    '-i', file, '-vf', `${filters},palettegen=stats_mode=diff`, palette], { encoding: 'utf8' });
  if (one.status !== 0) return { available: true, error: 'palettegen: ' + (one.stderr || '').slice(-400) };
  const two = spawnSync('ffmpeg', ['-nostdin', '-y', '-ss', startS.toFixed(3), '-t', durationS.toFixed(3),
    '-i', file, '-i', palette, '-lavfi', `${filters}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3`,
    out], { encoding: 'utf8' });
  spawnSync('rm', ['-f', palette]);
  if (two.status !== 0) return { available: true, error: 'paletteuse: ' + (two.stderr || '').slice(-400) };
  return { available: true, bytes: statSync(out).size };
}

/* ── main ───────────────────────────────────────────────────────────────── */

const opts = parseArgs(process.argv.slice(2));

const playwright = await loadPlaywright(import.meta.url);
if (!playwright.module) {
  noBrowser({
    label: 'viewer demo recorder',
    reason: playwright.reason,
    allowSkip: opts.allowSkip,
    gap: 'no demo artifacts were produced, so this is a gap, not a successful recording.',
  });
}
process.stdout.write(`viewer demo recorder: browser from ${playwright.from}\n`);

const scenario = SCENARIOS[opts.scenario];
const sourceFile = readFileSync(opts.file);
const sourceHtml = sourceFile.toString('utf8');
const sourceBytes = statSync(opts.file).size;
const sourceSha = createHash('sha256').update(sourceFile).digest('hex');
const sourceExecutionIdentity = executionIdentityFromViewerHtml(sourceHtml, opts.file);
const url = pathToFileURL(opts.file).href;
const notes = [];
const markers = [];
// Marker times exist to cut a clip out of the recording, so they must be measured
// against the RECORDING's clock, not the process's. Chromium's launch takes about
// a second, and screencasting only begins when the page exists — so timing from
// process start put every cut ~1.2 s late. Measured: a clip meant to hold the
// drug transition instead held the frames captured after playback finished.
// `markVideoStart` is called the moment the recorded page is created.
let videoEpoch = Date.now();
const markVideoStart = () => { videoEpoch = Date.now(); };
const mark = (name) => {
  markers.push({ name, atS: Number(((Date.now() - videoEpoch) / 1000).toFixed(3)) });
};

await rm(join(opts.out, 'stills'), { recursive: true, force: true });
await rm(join(opts.out, 'video-frames'), { recursive: true, force: true });
await mkdir(join(opts.out, 'stills'), { recursive: true });

const { chromium } = playwright.module;

// One browser per pass, not one browser reused. Single-process Chromium has no
// separate renderer to keep alive, so closing the first context takes the whole
// browser down with it and the next newPage() fails with "Target page, context
// or browser has been closed". Launching again costs about a second.
async function withBrowser(run) {
  const browser = await chromium.launch({ args: LAUNCH_ARGS });
  try {
    return await run(browser);
  } finally {
    await browser.close().catch(() => {});
  }
}

const runtime = { pageErrors: [], consoleErrors: [], external: [] };
function watch(page) {
  page.on('pageerror', (e) => runtime.pageErrors.push(String(e && e.message ? e.message : e)));
  page.on('console', (m) => { if (m.type() === 'error') runtime.consoleErrors.push(m.text()); });
  page.on('request', (r) => { if (!/^(file|data|blob):/.test(r.url())) runtime.external.push(r.url()); });
  // A dialog would block the run forever, and the viewer is not supposed to
  // raise one; record it and dismiss so the failure is visible, not a hang.
  page.on('dialog', async (d) => {
    runtime.pageErrors.push('unexpected ' + d.type() + ' dialog: ' + d.message());
    await d.dismiss().catch(() => {});
  });
}

let videoRecord = null;
let exitCode = 0;
let failure = null;
let stills = [];
const responsiveStills = [];

let movieRegion = null;
const videoTarget = join(opts.out, opts.scenario + '.webm');

try {
  /* the recorded pass, at one fixed size */
  const savedVideo = await withBrowser(async (browser) => {
    const context = await browser.newContext({
      viewport: { width: opts.width, height: opts.height },
      deviceScaleFactor: opts.scale,
      acceptDownloads: true,
      reducedMotion: 'reduce',
      ...(opts.video
        ? { recordVideo: { dir: join(opts.out, '.video-raw'), size: { width: opts.width, height: opts.height } } }
        : {}),
    });
    await context.addInitScript(HAS_CONTENT_INIT);
    const page = await context.newPage();
    markVideoStart();
    watch(page);
    const handle = opts.video ? page.video() : null;

    await page.goto(url, { waitUntil: 'load' });
    await waitMounted(page, scenario.needsMovie);
    await setTheme(page, opts.theme);
    mark('mounted');

    // Where the movie sits in the frame, for cropping the clips later. CSS
    // pixels, which is also the video's coordinate space: recordVideo is sized
    // in CSS pixels regardless of the device scale factor.
    //
    // The canvas element fills the whole stage, but the movie is letterboxed
    // inside it, so the element's box can be a quarter dark margin. The drawn
    // region is found by scanning for painted pixels instead of assuming a fit,
    // which also stays correct if the movie has been zoomed or panned.
    movieRegion = await page.evaluate(() => {
      const canvas = document.querySelector('.stage canvas.image');
      if (!canvas || !canvas.width) return null;
      const box = canvas.getBoundingClientRect();
      const full = { x: box.x, y: box.y, width: box.width, height: box.height };
      const ctx = canvas.getContext('2d');
      if (!ctx) return full;
      const W = canvas.width;
      const H = canvas.height;
      const data = ctx.getImageData(0, 0, W, H).data;

      // Trim the uniform letterbox border rather than looking for transparency:
      // the stage paints its background into the canvas, so the margin is opaque
      // and an alpha test finds nothing to trim. A row or column counts as
      // margin only when every one of its pixels matches the corner colour,
      // which the noisy movie interior never does.
      const at = (x, y) => (y * W + x) * 4;
      const corner = [data[0], data[1], data[2], data[3]];
      const same = (i) => data[i] === corner[0] && data[i + 1] === corner[1]
        && data[i + 2] === corner[2] && data[i + 3] === corner[3];
      const colIsMargin = (x) => {
        for (let y = 0; y < H; y++) if (!same(at(x, y))) return false;
        return true;
      };
      const rowIsMargin = (y) => {
        for (let x = 0; x < W; x++) if (!same(at(x, y))) return false;
        return true;
      };
      let minX = 0;
      let maxX = W - 1;
      let minY = 0;
      let maxY = H - 1;
      while (minX < maxX && colIsMargin(minX)) minX++;
      while (maxX > minX && colIsMargin(maxX)) maxX--;
      while (minY < maxY && rowIsMargin(minY)) minY++;
      while (maxY > minY && rowIsMargin(maxY)) maxY--;

      const sx = box.width / canvas.width;
      const sy = box.height / canvas.height;
      const rect = {
        x: box.x + minX * sx,
        y: box.y + minY * sy,
        width: (maxX - minX + 1) * sx,
        height: (maxY - minY + 1) * sy,
      };
      // An opaque canvas yields the whole element back, which is the safe answer.
      return rect.width >= 16 && rect.height >= 16 ? rect : full;
    });

    const rec = createRecorder(page, opts.out, notes);
    await scenario.run({ page, rec, mark, opts });
    mark('end');
    stills = rec.stills;

    await page.close();
    // The recording is only finalised when its context closes, and the artifact
    // can only be fetched while the browser is still up — so it is saved here,
    // between the two, rather than after this function returns.
    await context.close();
    if (!handle) return false;
    await handle.saveAs(videoTarget);
    return true;
  });

  if (savedVideo) {
    const target = videoTarget;
    await rm(join(opts.out, '.video-raw'), { recursive: true, force: true });
    videoRecord = {
      file: basename(target),
      bytes: statSync(target).size,
      size: { width: opts.width, height: opts.height },
      probe: ffprobeVideo(target),
    };
    notes.push(`video ${videoRecord.file}  ${videoRecord.bytes} B  `
      + (videoRecord.probe.frames !== undefined
        ? `${videoRecord.probe.frames} frames, ${videoRecord.probe.durationS ?? '?'} s`
        : 'not probed (no ffprobe)'));

    if (opts.verifyFrames && videoRecord.probe.durationS) {
      await mkdir(join(opts.out, 'video-frames'), { recursive: true });
      videoRecord.extracted = extractFrames(
        target, join(opts.out, 'video-frames'), opts.verifyFrames, videoRecord.probe.durationS
      );
    }

    if (opts.gif || opts.mp4) {
      const from = markers.find((m) => m.name === 'play-start');
      const to = markers.find((m) => m.name === 'play-end');
      if (from && to && to.atS > from.atS) {
        const crop = opts.gifCrop === 'movie' ? movieRegion : null;
        const spanS = Number((to.atS - from.atS).toFixed(2));
        const describe = (kind, path, result) => {
          if (!result.bytes) return;
          result.file = basename(path);
          result.spanS = spanS;
          result.crop = crop;
          notes.push(`${kind} ${basename(path)}  ${result.bytes} B  `
            + `${opts.gifWidth}px @ ${opts.gifFps} fps, ${spanS} s of playback`
            + (crop ? ', cropped to the movie' : ', whole UI'));
        };
        if (opts.gif) {
          const gifPath = join(opts.out, opts.scenario + '.gif');
          videoRecord.gif = makeGif(
            target, gifPath, from.atS, to.atS - from.atS, opts.gifWidth, opts.gifFps, crop
          );
          describe('gif', gifPath, videoRecord.gif);
        }
        if (opts.mp4) {
          const mp4Path = join(opts.out, opts.scenario + '.mp4');
          videoRecord.mp4 = makeMp4(
            target, mp4Path, from.atS, to.atS - from.atS, opts.gifWidth, opts.gifFps, crop
          );
          describe('mp4', mp4Path, videoRecord.mp4);
        }
      } else {
        const problem = { error: 'this scenario marked no playback segment to cut' };
        if (opts.gif) videoRecord.gif = problem;
        if (opts.mp4) videoRecord.mp4 = problem;
      }
    }
  }

  /* still-only pass for the width sweep. A video whose viewport changes
     mid-recording letterboxes, so this is deliberately outside the recording —
     and each width gets its own browser for the teardown reason above. */
  for (const width of opts.widths) {
    await withBrowser(async (browser) => {
    const ctx2 = await browser.newContext({
      viewport: { width, height: opts.height },
      deviceScaleFactor: opts.scale,
      reducedMotion: 'reduce',
    });
    await ctx2.addInitScript(HAS_CONTENT_INIT);
    const p2 = await ctx2.newPage();
    watch(p2);
    await p2.goto(url, { waitUntil: 'load' });
    await waitMounted(p2, scenario.needsMovie);
    await setTheme(p2, opts.theme);
    const { nFrames } = await movieShape(p2);
    if (scenario.needsMovie && nFrames > 1) {
      await seekTo(p2, (await busiestFrame(p2, nFrames, 0.6, opts.frame)).frame);
    }

    const name = 'width-' + width + '.png';
    const path = join(opts.out, 'stills', name);
    await p2.screenshot({ path, animations: 'disabled' });
    const overflow = await p2.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    const record = {
      file: 'stills/' + name,
      label: 'width-' + width,
      description: 'Layout at ' + width + ' px wide.',
      bytes: statSync(path).size,
      viewport: { width, height: opts.height },
      frame: await currentFrame(p2),
      movieCanvas: await probeCanvas(p2, '.stage canvas.image'),
      datedText: await datedText(p2),
      horizontalOverflow: overflow.scrollWidth > overflow.clientWidth + 1,
    };
    responsiveStills.push(record);
    notes.push(`still ${record.file}  ${record.bytes} B  ${width}px`
      + (record.horizontalOverflow ? '  ** HORIZONTAL OVERFLOW **' : '')
      + (record.movieCanvas && record.movieCanvas.distinctLuma <= 2 ? '  ** LOOKS BLANK **' : '')
      + (record.datedText.length ? `  ** DATED: ${record.datedText.join(', ')} **` : ''));
    await p2.close();
    await ctx2.close();
    });
  }
} catch (err) {
  failure = String(err && err.stack ? err.stack : err);
  exitCode = 1;
} finally {
  await rm(join(opts.out, '.video-raw'), { recursive: true, force: true }).catch(() => {});
}

const manifest = {
  tool: 'viewer/record-demo.mjs',
  scenario: opts.scenario,
  source: {
    file: relative(REPO, opts.file),
    bytes: sourceBytes,
    sha256: sourceSha,
    execution_identity: sourceExecutionIdentity,
  },
  capture: {
    viewport: { width: opts.width, height: opts.height },
    deviceScaleFactor: opts.scale,
    theme: opts.theme,
    chromiumArgs: LAUNCH_ARGS,
    extraWidths: opts.widths,
  },
  markers,
  stills: stills.concat(responsiveStills),
  video: videoRecord,
  runtime: {
    pageErrors: runtime.pageErrors,
    consoleErrors: runtime.consoleErrors,
    nonLocalRequests: runtime.external,
  },
  failure,
};
await mkdir(opts.out, { recursive: true });
await writeFile(join(opts.out, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');

for (const note of notes) process.stdout.write(note + '\n');
if (runtime.pageErrors.length) process.stdout.write('page errors: ' + runtime.pageErrors.join(' | ') + '\n');
if (runtime.consoleErrors.length) process.stdout.write('console errors: ' + runtime.consoleErrors.join(' | ') + '\n');
if (runtime.external.length) process.stdout.write('NON-LOCAL REQUESTS: ' + runtime.external.join(', ') + '\n');
process.stdout.write('manifest ' + join(opts.out, 'manifest.json') + '\n');

if (failure) {
  process.stdout.write('\nFAILED: ' + failure + '\n');
} else {
  const total = manifest.stills.reduce((a, s) => a + s.bytes, 0) + (videoRecord ? videoRecord.bytes : 0);
  process.stdout.write(`\nrecorded ${manifest.stills.length} still(s)`
    + (videoRecord ? ' and 1 video' : '') + `, ${total} B total, into ${opts.out}\n`);
}
process.exit(exitCode);

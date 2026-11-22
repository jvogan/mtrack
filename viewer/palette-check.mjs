#!/usr/bin/env node
// Can a reader tell two tracks apart — including a reader with colour-vision
// deficiency?
//
// Track colour is not decoration here. It is the only thing tying a line on the
// movie to a row in the table, and `colorFor` also encodes speed and segment
// kind. If two marks are indistinguishable, the viewer is asserting a
// relationship that does not exist. Roughly 1 in 12 men has a red-green
// deficiency, so "distinguishable" cannot mean "distinguishable to me".
//
// What this asserts:
//
//   1. **The nine categorical hues stay separated under red-green deficiency.**
//      Seven are Okabe-Ito, which is designed for exactly this; two are
//      extensions, and extensions are precisely what this catches. The first
//      ninth hue tried, `#B7A1DE`, measured ΔE 3.4 against `#56B4E9` under
//      protanopia — indistinguishable to about 1% of men while looking obviously
//      different to everyone who reviewed it. This is not a claim that someone
//      once chose well; it is the thing that noticed they had not.
//   2. **Growth, pause and shrink stay separated under dichromacy.** Those
//      three encode a scientific classification, and `docs/SCIENCE.md` treats
//      the distinction as a result. Two of them collapsing is a wrong reading,
//      not an ugly one.
//   3. **The two documented ceilings are the measured ceilings.** `trackColor`
//      cycles, so past some track count two tracks *must* share a colour —
//      `DISTINCT_TRACK_COLORS`, 27. But the number that matters is smaller and
//      is reached first: `DISTINGUISHABLE_TRACK_COLORS`, the point at which some
//      pair falls below ΔE 10 under red-green deficiency, which is **10**. Both
//      are recomputed here so neither can drift from the palette. A stated limit
//      is the honest outcome; a claim of uniqueness would be false at track 11,
//      not track 28.
//   4. **Marks hold on the black matte.** Track hues, phase colours and the
//      bottom of each continuous ramp keep their contrast floors against the
//      background the stage and the kymograph actually draw on.
//   5. **The four pages carry one token block, and its text clears AA.** The
//      `--mt-*` block is pasted into each page's stylesheet; the copies are
//      compared value for value, and the chrome text, status and control
//      tokens are measured against the surfaces they sit on, in both themes.
//
// Method. Dichromacy is simulated with Viénot, Brettel & Mollon (1999): linear
// RGB → LMS, project onto the plane the missing cone leaves behind, back to
// RGB. Applied to *linear* RGB, which is the form the derivation is in — many
// implementations apply these matrices to gamma-encoded values and overstate
// how well a palette survives. Separation is CIE76 ΔE in CIELAB: cruder than
// CIEDE2000 around saturated hues, but it never flatters a palette the way a
// naive RGB distance does, and the failures here are gross rather than
// marginal, so the extra machinery would not change a verdict.
//
// Thresholds are reported at several values rather than one, because a single
// number chosen after seeing the data is a threshold tuned to pass.
//
// Usage:
//   node viewer/palette-check.mjs [--verbose]

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  CATEGORICAL, SEGMENT_COLORS, DISTINCT_TRACK_COLORS,
  DISTINGUISHABLE_TRACK_COLORS, RAMPS, trackColor, DETECTION_COLOR,
} from './src/colors.js';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');

const VERBOSE = process.argv.includes('--verbose');
const problems = [];
const notes = [];
const fail = (m) => problems.push(m);

/* ── colour maths ──────────────────────────────────────────────────── */

function toRgb(css) {
  if (css.charAt(0) === '#') {
    const h = css.slice(1);
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  const m = css.match(/-?[\d.]+/g);
  if (!m || m.length < 3) throw new Error('cannot parse colour: ' + css);
  return [Number(m[0]), Number(m[1]), Number(m[2])];
}

const srgbToLinear = (v) => {
  const s = v / 255;
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
};

/** Viénot/Brettel/Mollon dichromacy, on linear RGB. */
function simulate(rgb, kind) {
  const [r, g, b] = rgb.map(srgbToLinear);
  if (kind === 'normal') return [r, g, b];
  let L = 17.8824 * r + 43.5161 * g + 4.11935 * b;
  let M = 3.45565 * r + 27.1554 * g + 3.86714 * b;
  let S = 0.0299566 * r + 0.184309 * g + 1.46709 * b;
  if (kind === 'protanopia') L = 2.02344 * M - 2.52581 * S;
  else if (kind === 'deuteranopia') M = 0.494207 * L + 1.24827 * S;
  else if (kind === 'tritanopia') S = -0.395913 * L + 0.801109 * M;
  else throw new Error('unknown deficiency: ' + kind);
  return [
    0.080944 * L - 0.130504 * M + 0.116721 * S,
    -0.0102485 * L + 0.0540194 * M - 0.113615 * S,
    -0.000365294 * L - 0.00412163 * M + 0.693513 * S,
  ];
}

const WHITE = [0.95047, 1.0, 1.08883];

function lab(linear) {
  const [r, g, b] = linear.map((v) => (v < 0 ? 0 : v > 1 ? 1 : v));
  const xyz = [
    0.4124564 * r + 0.3575761 * g + 0.1804375 * b,
    0.2126729 * r + 0.7151522 * g + 0.0721750 * b,
    0.0193339 * r + 0.1191920 * g + 0.9503041 * b,
  ];
  const f = (t) => (t > 216 / 24389 ? Math.cbrt(t) : (24389 / 27 * t + 16) / 116);
  const [fx, fy, fz] = xyz.map((v, i) => f(v / WHITE[i]));
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}

/** CIE76 ΔE between two CSS colours as seen with `kind`. */
function deltaE(a, b, kind) {
  const [l1, a1, b1] = lab(simulate(toRgb(a), kind));
  const [l2, a2, b2] = lab(simulate(toRgb(b), kind));
  return Math.hypot(l1 - l2, a1 - a2, b1 - b2);
}

const KINDS = ['normal', 'protanopia', 'deuteranopia', 'tritanopia'];

/** WCAG 2.1 relative luminance and contrast ratio. */
function lum(css) {
  const [r, g, b] = toRgb(css).map(srgbToLinear);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function ratio(a, b) {
  const x = lum(a);
  const y = lum(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
const TEXT_FLOOR = 4.5;     // WCAG AA, body-size text
const GRAPHIC_FLOOR = 3;    // WCAG 2.1 non-text: marks, control boundaries, focus
const RAMP_FLOOR_MIN = 1.3; // Minimum contrast for a continuous ramp against the matte.

/**
 * What is asserted, versus what is only reported.
 *
 * Okabe-Ito is built for red-green deficiency, which is where the population
 * is: protan and deutan forms affect roughly 8% of men. It makes no claim about
 * tritanopia, and this palette measurably does not survive it — `#D55E00` and
 * `#CC79A7`, two *genuine* Okabe-Ito hues, come out at ΔE 0.9. That is a
 * property of the published set, not something introduced here, and no
 * rearrangement of it fixes tritan safety without abandoning red-green safety.
 *
 * So the gate is red-green, and tritanopia is measured and printed every run
 * rather than quietly dropped from the loop. Narrowing the assertion to what
 * the palette actually guarantees is the opposite of lowering a threshold until
 * it passes: the tritan number stays in the output where it can be argued with.
 */
const ASSERTED = ['normal', 'protanopia', 'deuteranopia'];

/** Smallest ΔE among a colour list, and which pair produced it. */
function worstPair(colors, kind) {
  let min = Infinity;
  let at = null;
  for (let i = 0; i < colors.length; i++) {
    for (let j = i + 1; j < colors.length; j++) {
      const d = deltaE(colors[i], colors[j], kind);
      if (d < min) { min = d; at = [i, j]; }
    }
  }
  return { min, at };
}

/* ── 1. the nine categorical hues ──────────────────────────────────── */
// 10 is roughly where two swatches stop being confusable at a glance for a
// reader who is not comparing them side by side; below ~5 they read as the
// same colour. Both numbers are reported so the verdict does not rest on one.
const HUE_MIN = 10;
{
  const rows = [];
  let worst = Infinity;
  for (const kind of KINDS) {
    const { min, at } = worstPair(CATEGORICAL, kind);
    if (ASSERTED.includes(kind)) worst = Math.min(worst, min);
    rows.push(`      ${kind.padEnd(13)}${ASSERTED.includes(kind) ? ' ' : '*'} min ΔE `
      + `${min.toFixed(1).padStart(5)}  (${CATEGORICAL[at[0]]} vs ${CATEGORICAL[at[1]]})`);
  }
  if (worst < HUE_MIN) {
    fail(`the ${CATEGORICAL.length} categorical hues fall to ΔE ${worst.toFixed(1)} under `
      + `simulated red-green deficiency, below ${HUE_MIN}:\n` + rows.join('\n'));
  } else {
    notes.push(`${CATEGORICAL.length} categorical hues: worst ΔE ${worst.toFixed(1)} `
      + `across normal vision, protanopia and deuteranopia\n` + rows.join('\n')
      + '\n      * reported, not asserted — see the note on tritanopia in this file');
  }
}

/* ── 2. growth / pause / shrink ────────────────────────────────────── */
{
  const kinds = Object.keys(SEGMENT_COLORS);
  const colors = kinds.map((k) => SEGMENT_COLORS[k]);
  const rows = [];
  let worst = Infinity;
  let worstKind = '';
  for (const kind of KINDS) {
    const { min, at } = worstPair(colors, kind);
    if (ASSERTED.includes(kind) && min < worst) {
      worst = min; worstKind = `${kinds[at[0]]}/${kinds[at[1]]} under ${kind}`;
    }
    rows.push(`      ${kind.padEnd(13)}${ASSERTED.includes(kind) ? ' ' : '*'} min ΔE `
      + `${min.toFixed(1).padStart(5)}  (${kinds[at[0]]} vs ${kinds[at[1]]})`);
  }
  if (worst < HUE_MIN) {
    fail(`growth/pause/shrink fall to ΔE ${worst.toFixed(1)} (${worstKind}), below ${HUE_MIN}. `
      + `These encode a classification the science reports:\n` + rows.join('\n'));
  } else {
    notes.push(`growth/pause/shrink: worst ΔE ${worst.toFixed(1)} (${worstKind})\n`
      + rows.join('\n'));
  }
}

/* ── 3. the ceiling, measured ──────────────────────────────────────── */
{
  // Exact repeat, not perceptual closeness: this is the point at which the
  // viewer hands two different tracks the identical colour value.
  let period = null;
  const seen = new Map();
  for (let id = 0; id < 4096 && period === null; id++) {
    const c = trackColor(id);
    if (seen.has(c)) period = id;
    else seen.set(c, id);
  }
  if (period === null) {
    fail('trackColor did not repeat within 4096 ids — the ceiling could not be measured');
  } else {
    if (period !== DISTINCT_TRACK_COLORS) {
      fail(`DISTINCT_TRACK_COLORS is ${DISTINCT_TRACK_COLORS} but trackColor actually repeats at `
        + `track ${period}. The number the viewer shows a user must be the measured one.`);
    } else {
      notes.push(`ceiling: ${period} distinct track colours, then track ${period} reuses `
        + `track 0's — matching the exported DISTINCT_TRACK_COLORS`);
    }

    // How well separated are they *within* one period? A cycle that is unique
    // but visually degenerate would satisfy the count and fail the reader.
    const cycle = [];
    for (let id = 0; id < period; id++) cycle.push(trackColor(id));
    const rows = [];
    let worst = Infinity;
    let worstAt = null;
    let worstKind = '';
    for (const kind of KINDS) {
      const { min, at } = worstPair(cycle, kind);
      if (ASSERTED.includes(kind) && min < worst) { worst = min; worstAt = at; worstKind = kind; }
      rows.push(`      ${kind.padEnd(13)}${ASSERTED.includes(kind) ? ' ' : '*'} min ΔE `
        + `${min.toFixed(1).padStart(5)}  (track ${at[0]} vs track ${at[1]})`);
    }
    notes.push(`within one cycle of ${period}: worst ΔE ${worst.toFixed(1)} `
      + `(track ${worstAt[0]} vs ${worstAt[1]}, ${worstKind})`);
    if (VERBOSE) notes.push('within one cycle, by vision model:\n' + rows.join('\n'));

    // Reported, never asserted. This is the honest shape of the limit: the
    // number of tracks that stay separable falls as the bar rises, and the
    // reader is entitled to the curve rather than one number chosen to pass.
    const separable = (t, kinds) => {
      let n = 1;
      while (n < period) {
        const next = [];
        for (let id = 0; id <= n; id++) next.push(trackColor(id));
        let ok = true;
        for (const kind of kinds) if (worstPair(next, kind).min < t) { ok = false; break; }
        if (!ok) break;
        n++;
      }
      return n;
    };
    const table = [];
    for (const t of [3, 5, 10, 15, 20]) {
      table.push(`      ΔE ≥ ${String(t).padStart(2)}  ->  ${String(separable(t, ASSERTED)).padStart(2)} `
        + `tracks red-green safe, ${String(separable(t, KINDS)).padStart(2)} including tritanopia`);
    }
    notes.push('how many tracks stay separable as the bar rises:\n' + table.join('\n'));

    // The number the viewer shows a user, pinned to the measurement.
    const measured = separable(HUE_MIN, ASSERTED);
    if (measured !== DISTINGUISHABLE_TRACK_COLORS) {
      fail(`DISTINGUISHABLE_TRACK_COLORS is ${DISTINGUISHABLE_TRACK_COLORS} but only ${measured} `
        + `tracks stay ΔE ≥ ${HUE_MIN} apart under red-green deficiency. The viewer tells the user `
        + `this number; it has to be the measured one.`);
    } else {
      notes.push(`the limit the viewer states — ${measured} distinguishable track colours — `
        + `is the measured one`);
    }
  }
}

/* ── 4. the shared token block ─────────────────────────────────────── */
/**
 * Four pages, one interface. Each page pastes the same `--mt-*` block at the
 * top of its stylesheet. Nothing can share it at build time: two pages are
 * hand-written HTML that Python fills in, and `kymograph-viewer/build.mjs`
 * rejects imports. So the copies stay equal only if something reads them.
 *
 * Each page's three theme rules are parsed and compared value for value with
 * the tracking viewer's. A copy that drifts fails, naming the page and the
 * token. So does a shared token declared anywhere else in a page's CSS: a
 * later `:root { --mt-ink-3: … }` wins the cascade and quietly forks that page
 * while its block still looks identical.
 *
 * Every figure below is computed from these parsed values, never from a
 * literal in this file, so a token edit moves the numbers with it.
 */
const PAGES = [
  ['tracking viewer', 'viewer/src/style.css'],
  ['kymograph review', 'kymograph-viewer/src/style.css'],
  ['regions page', 'python/src/mtrack/_region_viewer.html'],
  ['review gallery', 'python/src/mtrack/_gallery.html'],
];
const THEME_RULES = {
  light: ':root, :root[data-theme="light"]',
  dark: ':root[data-theme="dark"]',
  auto: ':root[data-theme="auto"]',
};

/** A page's CSS with comments removed: the `<style>` elements of an HTML page. */
function cssOf(path) {
  const text = readFileSync(resolve(REPO, path), 'utf8');
  const css = path.endsWith('.html')
    ? [...text.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => m[1]).join('\n')
    : text;
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Every rule whose selector list is exactly `selector`, with its body. */
function rules(css, selector) {
  const re = new RegExp('(?:^|[{};])\\s*' + escapeRe(selector) + '\\s*\\{([^}]*)\\}', 'g');
  return [...css.matchAll(re)].map((m) => ({ body: m[1], at: m.index }));
}

/** Custom-property declarations with `prefix` in a rule body, values normalised. */
function decls(body, prefix) {
  const out = {};
  const re = new RegExp('(?:^|[;{\\s])(' + escapeRe(prefix) + '[\\w-]+)\\s*:\\s*([^;]+)', 'g');
  for (const m of body.matchAll(re)) out[m[1]] = m[2].trim().replace(/\s+/g, ' ').toLowerCase();
  return out;
}

/**
 * Where the two dark rules may sit, and so which media they reach. Unscoped,
 * the dark tokens also apply when the page is printed, which gives grey text
 * on white paper; scoped to the screen, a page printed from the dark theme
 * falls back to the light tokens. Both forms pass. Any other wrapper fails,
 * `@media print` included, and so does a page whose two dark rules use
 * different forms, because then one way of asking for dark still prints grey.
 * Each pattern must match the text that ends at the rule's opening, so the
 * rule is the first one inside that block.
 */
const DARK_SCOPES = {
  dark: {
    'all media': null, // at the top level, outside every block
    'screen only': /@media\s+screen\s*\{\s*$/,
  },
  auto: {
    'all media': /@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{\s*$/,
    'screen only': /@media\s+screen\s+and\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{\s*$/,
  },
};
const DARK_FORMS = {
  dark: 'at the top level or inside @media screen',
  auto: 'inside @media (prefers-color-scheme: dark) or '
    + '@media screen and (prefers-color-scheme: dark)',
};

/** Which DARK_SCOPES form the rule starting after `before` uses, or null. */
function darkScope(theme, before) {
  const depth = (before.match(/\{/g) || []).length - (before.match(/\}/g) || []).length;
  for (const [scope, wrapper] of Object.entries(DARK_SCOPES[theme])) {
    if (wrapper === null ? depth === 0 : depth === 1 && wrapper.test(before)) return scope;
  }
  return null;
}

/**
 * One theme rule's own declarations with `prefix`; exactly one such rule per
 * theme. `scope` is the DARK_SCOPES form of a dark or auto rule.
 */
function themeRule(css, path, theme, prefix) {
  const hits = rules(css, THEME_RULES[theme])
    .filter((r) => new RegExp(escapeRe(prefix) + '[\\w-]+\\s*:').test(r.body));
  if (hits.length !== 1) {
    throw new Error(`${path}: expected one "${THEME_RULES[theme]}" rule declaring ${prefix}*, `
      + `found ${hits.length}`);
  }
  let scope = null;
  if (theme in DARK_SCOPES) {
    scope = darkScope(theme, css.slice(0, hits[0].at + 1));
    if (!scope) {
      throw new Error(`${path}: the ${THEME_RULES[theme]} rule declaring ${prefix}* is not `
        + `${DARK_FORMS[theme]}`);
    }
  }
  return { decls: decls(hits[0].body, prefix), scope };
}

/** The `decls` of each theme rule, after checking the two dark rules share one scope. */
function themeRules(css, path, prefix) {
  const got = {};
  for (const theme of Object.keys(THEME_RULES)) got[theme] = themeRule(css, path, theme, prefix);
  if (got.dark.scope !== got.auto.scope) {
    throw new Error(`${path}: the ${prefix}* dark rule applies to ${got.dark.scope} and the auto `
      + `rule to ${got.auto.scope}; scope both to the screen or neither, or one way of asking `
      + 'for dark prints grey text on white');
  }
  const own = {};
  for (const theme of Object.keys(got)) own[theme] = got[theme].decls;
  return { own, scope: got.dark.scope };
}

function readPageTokens(path) {
  const css = cssOf(path);
  const { own, scope } = themeRules(css, path, '--mt-');
  const declared = {};
  for (const m of css.matchAll(/(?:^|[;{\s])(--mt-[\w-]+)\s*:/g)) {
    declared[m[1]] = (declared[m[1]] || 0) + 1;
  }
  const inBlock = {};
  for (const theme of Object.keys(own)) {
    for (const k of Object.keys(own[theme])) inBlock[k] = (inBlock[k] || 0) + 1;
  }
  const stray = Object.keys(inBlock).filter((k) => declared[k] !== inBlock[k]);
  return { css, own, scope, stray };
}

/** Differences between two declaration maps, as readable lines. */
function diffDecls(ref, got) {
  const out = [];
  for (const k of Object.keys(ref)) {
    if (!(k in got)) out.push(`${k} missing (reference ${ref[k]})`);
    else if (got[k] !== ref[k]) out.push(`${k} is ${got[k]}, reference ${ref[k]}`);
  }
  for (const k of Object.keys(got)) if (!(k in ref)) out.push(`${k} is extra (${got[k]})`);
  return out;
}

const REQUIRED = ['bg', 'surface', 'surface-2', 'matte', 'ink', 'ink-2', 'ink-3', 'on-ink',
  'line', 'line-control', 'ok', 'ok-bg', 'warn', 'warn-bg', 'bad', 'bad-bg', 'focus']
  .map((k) => '--mt-' + k);

/** Resolved tokens per theme: `T.light['--mt-bg']`, `T.dark['--mt-bg']`. */
let T = null;
const pageTokens = {};
{
  try {
    for (const [name, path] of PAGES) pageTokens[name] = { path, ...readPageTokens(path) };
    const [refName] = PAGES[0];
    const ref = pageTokens[refName];
    let drift = 0;
    for (const [name, page] of Object.entries(pageTokens)) {
      if (page.stray.length) {
        drift++;
        fail(`${page.path} declares ${page.stray.join(', ')} outside its token block. A second `
          + 'declaration wins the cascade and forks this page from the other three; '
          + 'alias it under a page-local name instead.');
      }
      const autoVsDark = diffDecls(page.own.dark, page.own.auto);
      if (autoVsDark.length) {
        drift++;
        fail(`${page.path}: the data-theme="auto" rule does not repeat the dark rule, so dark `
          + 'looks different depending on how it was asked for:\n      ' + autoVsDark.join('\n      '));
      }
      if (name === refName) continue;
      for (const theme of Object.keys(THEME_RULES)) {
        const d = diffDecls(ref.own[theme], page.own[theme]);
        if (d.length) {
          drift++;
          fail(`${page.path} has drifted from ${ref.path} in its ${theme} token rule:\n      `
            + d.join('\n      '));
        }
      }
    }
    const light = ref.own.light;
    const dark = { ...ref.own.light, ...ref.own.dark };
    const missing = REQUIRED.filter((k) => !/^#[0-9a-f]{6}$/.test(light[k] || '')
      || !/^#[0-9a-f]{6}$/.test(dark[k] || ''));
    if (missing.length) {
      fail(`${ref.path}: ${missing.join(', ')} missing or not a #rrggbb colour in a theme`);
    } else {
      T = { light, dark };
    }
    if (!drift) {
      const n = Object.keys(light).length + Object.keys(ref.own.dark).length;
      notes.push(`token block: ${PAGES.length} pages carry the same ${n} --mt-* declarations `
        + '(light, dark, and auto repeating dark), with no shared token redeclared elsewhere — '
        + 'asserted');
    }
  } catch (err) {
    fail(`could not read the shared token block: ${err.message}`);
  }
}

/* ── 5. marks on the matte ─────────────────────────────────────────── */
/**
 * Imagery sits on a black matte in every theme, and every data mark on the
 * stage is drawn on it. The ground is read off the rule that paints the stage,
 * not assumed, so a stage that moves to another token is followed.
 *
 * Asserted, each against the matte:
 *   - the nine categorical hues and the three segment colours, ≥ 3:1. A mark
 *     must be findable on an empty background;
 *   - the bottom of each continuous ramp, ≥ 1.3:1, as the minimum over the
 *     whole ramp, because a ramp that crosses the ground's luminance on the way
 *     up hides a band of the scale even when its endpoint clears.
 *
 * Reported, not asserted: each hue against a saturated comet head (white).
 * Five of the nine fall under 3:1 there, four of them genuine Okabe-Ito hues,
 * and no hue can clear 3:1 against both near-black and white unless its
 * luminance sits in a narrow middle band. That figure chose the ninth hue
 * (`#EE6677` over `#332288`); it is not a property the shipped set has. On a
 * bright punctum the dark ring that overlay.js draws outside every marker fill
 * carries the mark. Same for the 27-colour cycle's darkest tier, printed
 * below: it was never asserted, and the identity ceiling stops at ten anyway.
 */
let STAGE = null;
if (T) {
  try {
    const css = cssOf('viewer/src/style.css');
    const stage = rules(css, '.stage')
      .map((r) => r.body.match(/(?:^|[;\s])background(?:-color)?\s*:\s*var\((--mt-[\w-]+)\)/))
      .find(Boolean);
    if (!stage) throw new Error('no `.stage { background: var(--mt-…) }` in viewer/src/style.css');
    const name = stage[1];
    if (T.light[name] !== T.dark[name]) {
      throw new Error(`the stage reads ${name}, which is ${T.light[name]} light and `
        + `${T.dark[name]} dark; the matte must be one colour in every theme`);
    }
    STAGE = { name, hex: T.light[name] };
  } catch (err) {
    fail(`could not find the stage ground: ${err.message}`);
  }
}
if (STAGE) {
  const rows = [];
  for (const hex of CATEGORICAL) {
    const v = ratio(hex, STAGE.hex);
    if (v < GRAPHIC_FLOOR) {
      fail(`track hue ${hex} is ${v.toFixed(2)}:1 against the matte ${STAGE.hex}, below `
        + `${GRAPHIC_FLOOR}:1. A marker must be findable on an empty stage.`);
    }
    rows.push(`      ${hex}  matte ${v.toFixed(2).padStart(5)}   comet head* ${ratio(hex, '#ffffff').toFixed(2)}`);
  }
  for (const [kind, hex] of Object.entries(SEGMENT_COLORS)) {
    const v = ratio(hex, STAGE.hex);
    if (v < GRAPHIC_FLOOR) {
      fail(`segment colour ${kind} ${hex} is ${v.toFixed(2)}:1 against the matte ${STAGE.hex}, `
        + `below ${GRAPHIC_FLOOR}:1`);
    }
    rows.push(`      ${kind.padEnd(7)}  matte ${v.toFixed(2).padStart(5)}   (${hex})`);
  }
  notes.push(`marks against the matte ${STAGE.hex} (${STAGE.name}, read from .stage), `
    + `asserted ≥ ${GRAPHIC_FLOOR}:1:\n` + rows.join('\n')
    + '\n      * reported, not asserted — see the note on comet heads in this file');

  let worst = Infinity;
  let worstId = 0;
  for (let id = 0; id < DISTINCT_TRACK_COLORS; id++) {
    const v = ratio(trackColor(id), STAGE.hex);
    if (v < worst) { worst = v; worstId = id; }
  }
  notes.push(`whole ${DISTINCT_TRACK_COLORS}-colour cycle against the matte, reported: lowest `
    + `${worst.toFixed(2)}:1 at track ${worstId} (${trackColor(worstId)})`);

  const rampRows = [];
  for (const [rampName, fn] of Object.entries(RAMPS)) {
    let min = Infinity;
    let at = 0;
    for (let i = 0; i <= 1000; i++) {
      const v = ratio(fn(i / 1000), STAGE.hex);
      if (v < min) { min = v; at = i / 1000; }
    }
    rampRows.push(`      ${rampName.padEnd(8)} floor ${fn(0)}  lowest ${min.toFixed(3)}:1 at t=${at}`);
    if (min < RAMP_FLOOR_MIN) {
      fail(`the ${rampName} ramp reaches only ${min.toFixed(3)}:1 against the matte ${STAGE.hex} `
        + `(at t=${at}, ${fn(at)}), below the ${RAMP_FLOOR_MIN}:1 minimum for continuous ramps. `
        + 'Its lowest values are drawn on that matte and disappear into it. Darken the matte '
        + '(the token block in all four pages, and every literal that copies it) or raise '
        + 'RAMP_FLOOR in viewer/src/colors.js.');
    }
  }
  notes.push(`continuous ramps against the matte, asserted ≥ ${RAMP_FLOOR_MIN}:1 over the whole `
    + 'ramp:\n' + rampRows.join('\n'));
}

/* ── 6. the kymograph ──────────────────────────────────────────────── */
/**
 * The kymograph viewer's phase palette, read rather than imported.
 *
 * The two viewers cannot share a JS module: `kymograph-viewer/build.mjs`
 * rejects any file containing a line that starts with `import` or `export`,
 * because its output is inlined as a classic script. So there is no way to
 * import its palette, and a second copy of this maths on that side would be a
 * second thing to keep true. Reading its source is the only enforcement
 * mechanism the architecture leaves, and it is enough: what has to hold is a
 * property of the values, not of the code that draws them.
 *
 * Growth, pause and shrink share hues across both viewers. Check that the
 * phases are distinguishable on the canvas and in table tags in both themes.
 *
 * Extraction is deliberately brittle. If a constant is renamed this throws
 * instead of quietly checking nothing, because a palette check that silently
 * stops finding the palette would pass while checking nothing.
 */
function readKymographPalette() {
  const root = resolve(REPO, 'kymograph-viewer', 'src');
  const js = readFileSync(resolve(root, 'app.js'), 'utf8');
  const css = pageTokens['kymograph review'].css;

  const block = js.match(/const CLASSIFICATION_COLORS = \{([^}]*)\}/);
  if (!block) throw new Error('CLASSIFICATION_COLORS not found in kymograph-viewer/src/app.js');
  const canvas = {};
  for (const m of block[1].matchAll(/(\w+)\s*:\s*'(#[0-9a-fA-F]{6})'/g)) canvas[m[1]] = m[2];
  for (const key of ['growth', 'pause', 'shrink', 'unclassified']) {
    if (!canvas[key]) throw new Error(`CLASSIFICATION_COLORS is missing ${key}`);
  }

  // The ground is what the canvas fills before it draws the imagery, which is
  // a literal in app.js; it must be the shared matte, or the two viewers judge
  // their marks against different blacks.
  const matte = js.match(/const MATTE = '(#[0-9a-fA-F]{6})'/);
  if (!matte) throw new Error("`const MATTE = '#rrggbb'` not found in kymograph-viewer/src/app.js");

  // Read the phase tag's colour token from the CSS rule that uses it. Fail if the rule
  // stops naming a token.
  const tagTokens = {};
  for (const m of css.matchAll(/\.mk-tag\[data-class="(\w+)"\][^{]*\{[^}]*?(?:^|[\s;])(?:border-)?color:\s*var\(--mk-([\w-]+)\)/gm)) {
    tagTokens[m[1]] = '--mk-' + m[2];
  }
  for (const key of ['growth', 'pause', 'shrink']) {
    if (!tagTokens[key]) {
      throw new Error(`no .mk-tag[data-class="${key}"] colour rule found in `
        + 'kymograph-viewer/src/style.css; the phase tags cannot be checked');
    }
  }

  // The `--mk-*` aliases, resolved per theme the way the cascade does: the
  // light rule, overridden by the dark rule, with `var(--mt-…)` read from the
  // page's own token block. A literal and an alias resolve the same way.
  const { own, scope } = themeRules(css, 'kymograph-viewer/src/style.css', '--mk-');
  if (scope !== pageTokens['kymograph review'].scope) {
    throw new Error(`the --mk-* dark rules apply to ${scope} and the --mt-* ones to `
      + `${pageTokens['kymograph review'].scope}; scope them the same way`);
  }
  const autoVsDark = diffDecls(own.dark, own.auto);
  if (autoVsDark.length) {
    throw new Error('the data-theme="auto" --mk-* rule does not repeat the dark one: '
      + autoVsDark.join('; '));
  }
  const tokens = pageTokens['kymograph review'].own;
  const resolveTag = (theme, name) => {
    const set = theme === 'light' ? own.light : { ...own.light, ...own.dark };
    const mt = theme === 'light' ? tokens.light : { ...tokens.light, ...tokens.dark };
    const v = set[name];
    if (!v) throw new Error(`${name} is not declared for the ${theme} theme`);
    if (/^#[0-9a-f]{6}$/.test(v)) return v;
    const ref = v.match(/^var\((--mt-[\w-]+)\)$/);
    if (ref && mt[ref[1]]) return mt[ref[1]];
    throw new Error(`${name} is ${v} in the ${theme} theme, which this check cannot resolve`);
  };
  const tag = (theme) => ({
    growth: resolveTag(theme, tagTokens.growth),
    pause: resolveTag(theme, tagTokens.pause),
    shrink: resolveTag(theme, tagTokens.shrink),
  });
  // A colour written in a rule: a literal, `var(--mk-…)` or `var(--mt-…)`.
  const resolveValue = (theme, value) => {
    const v = value.toLowerCase();
    if (/^#[0-9a-f]{6}$/.test(v)) return v;
    const ref = v.match(/^var\((--m[tk]-[\w-]+)\)$/);
    if (!ref) throw new Error(`cannot resolve ${value}`);
    if (ref[1].startsWith('--mk-')) return resolveTag(theme, ref[1]);
    const mt = theme === 'light' ? tokens.light : { ...tokens.light, ...tokens.dark };
    if (!mt[ref[1]]) throw new Error(`${ref[1]} is not a token`);
    return mt[ref[1]];
  };

  // The segment table's 10 px row dot, read off whatever paints it: a
  // `.mk-swatch[data-class="…"]` rule when one exists, otherwise the inline
  // `swatch.style.background = CLASSIFICATION_COLORS[…]` in app.js. When the
  // base `.mk-swatch` rule draws a ring (an inset box-shadow or a border in a
  // named colour), the ring is the dot's boundary and is what gets measured.
  const CLASSES = ['growth', 'pause', 'shrink', 'unclassified'];
  const BG = /(?:^|[;\s])background(?:-color)?\s*:\s*(var\(--m[tk]-[\w-]+\)|#[0-9a-fA-F]{6})/;
  const dotRules = {};
  for (const m of css.matchAll(/\.mk-swatch\[data-class="(\w+)"\][^{]*\{([^}]*)\}/g)) {
    const bg = m[2].match(BG);
    if (bg) dotRules[m[1]] = bg[1];
  }
  // A class with no rule of its own takes the base `.mk-swatch` background.
  const baseBg = ((rules(css, '.mk-swatch')[0] || { body: '' }).body.match(BG) || [])[1];
  if (baseBg) for (const k of CLASSES) dotRules[k] = dotRules[k] || baseBg;
  let dot;
  if (CLASSES.every((k) => dotRules[k])) {
    const per = (theme) => Object.fromEntries(CLASSES.map((k) => [k, resolveValue(theme, dotRules[k])]));
    dot = { source: '.mk-swatch[data-class] rules', light: per('light'), dark: per('dark') };
  } else if (/swatch\.style\.background(?:Color)?\s*=\s*CLASSIFICATION_COLORS\[/.test(js)) {
    dot = { source: 'CLASSIFICATION_COLORS, inline', light: canvas, dark: canvas };
  } else {
    throw new Error('cannot tell how the segment-table row dot (.mk-swatch) is coloured: no '
      + '.mk-swatch[data-class] rule for every class and no inline CLASSIFICATION_COLORS fill');
  }
  const base = (rules(css, '.mk-swatch')[0] || { body: '' }).body;
  const ring = base.match(/(?:box-shadow\s*:\s*inset[^;]*?|border(?:-color)?\s*:[^;]*?)(var\(--m[tk]-[\w-]+\)|#[0-9a-fA-F]{6})/);
  if (ring) {
    dot.ring = { light: resolveValue('light', ring[1]), dark: resolveValue('dark', ring[1]) };
  }

  return {
    canvas,
    dot,
    tagLight: tag('light'),
    tagDark: tag('dark'),
    imagery: matte[1].toLowerCase(),
    // The page the segment table sits on, light then dark. Its rows carry the
    // phase tags and the 10 px phase dot that ties a row to its line.
    panel: [tokens.light['--mt-bg'], { ...tokens.light, ...tokens.dark }['--mt-bg']],
    rowFills: rowFills(css, tokens),
    tagTokens,
  };
}

/**
 * Every fill a segment-table row can take — resting, hovered, marked — read
 * off the `tr.mk-row` rules that set `--mk-row-bg`, so a new row state or a
 * repointed one is followed rather than missed. Per theme: [[token, hex], …].
 */
function rowFills(css, tokens) {
  const names = new Set(['--mt-bg']);
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!/tr\.mk-row/.test(m[1])) continue;
    const fill = m[2].match(/--mk-row-bg\s*:\s*var\((--mt-[\w-]+)\)/);
    if (fill) names.add(fill[1]);
  }
  if (names.size < 2) {
    throw new Error('no `tr.mk-row` rule sets --mk-row-bg in kymograph-viewer/src/style.css; '
      + 'the hovered and marked row fills cannot be found');
  }
  const dark = { ...tokens.light, ...tokens.dark };
  const out = { light: [], dark: [] };
  for (const name of names) {
    if (!tokens.light[name] || !dark[name]) throw new Error(`row fill ${name} is not a token`);
    out.light.push([name, tokens.light[name]]);
    out.dark.push([name, dark[name]]);
  }
  return out;
}

{
  let kymo = null;
  try {
    if (!pageTokens['kymograph review']) throw new Error('its token block could not be read');
    kymo = readKymographPalette();
    if (T && kymo.imagery !== T.light['--mt-matte']) {
      fail(`the kymograph canvas fills MATTE ${kymo.imagery} but the shared --mt-matte is `
        + `${T.light['--mt-matte']}. The two viewers would judge their marks against different `
        + 'blacks; make kymograph-viewer/src/app.js MATTE the token value.');
    }
  } catch (err) {
    fail(`could not read the kymograph palette: ${err.message}`);
  }
  if (kymo) {
    const phaseOnly = (m) => ({ growth: m.growth, pause: m.pause, shrink: m.shrink });
    // Check separation for unclassified marks as well as the three phases so a reviewer
    // can distinguish them from measured growth.
    for (const [what, set] of [
      ['kymograph canvas marks', phaseOnly(kymo.canvas)],
      ['kymograph canvas marks with unclassified', kymo.canvas],
      ['kymograph phase tags, light', kymo.tagLight],
      ['kymograph phase tags, dark', kymo.tagDark],
    ]) {
      const names = Object.keys(set);
      const colors = names.map((k) => set[k]);
      const rows = [];
      let worst = Infinity;
      let worstAt = '';
      for (const kind of KINDS) {
        const { min, at } = worstPair(colors, kind);
        if (ASSERTED.includes(kind) && min < worst) {
          worst = min; worstAt = `${names[at[0]]}/${names[at[1]]} under ${kind}`;
        }
        rows.push(`      ${kind.padEnd(13)}${ASSERTED.includes(kind) ? ' ' : '*'} min ΔE `
          + `${min.toFixed(1).padStart(5)}  (${names[at[0]]} vs ${names[at[1]]})`);
      }
      if (worst < HUE_MIN) {
        fail(`${what} fall to ΔE ${worst.toFixed(1)} (${worstAt}), below ${HUE_MIN}:\n`
          + rows.join('\n'));
      } else {
        notes.push(`${what}: worst ΔE ${worst.toFixed(1)} (${worstAt})`);
      }
    }

    notes.push('tracking SEGMENT_COLORS against kymograph canvas, normal-vision ΔE, reported: '
      + ['growth', 'pause', 'shrink'].map((k) => `${k} ${deltaE(SEGMENT_COLORS[k], kymo.canvas[k], 'normal')
        .toFixed(2)}`).join(', '));

    // The phase tags are words in the segment table and the only text that
    // names a segment's phase, so they are held to the text floor on every
    // fill their row can take, in both themes: a marked row is the one being
    // edited, and that is when the phase matters most.
    {
      const lines = [];
      for (const [theme, set] of [['light', kymo.tagLight], ['dark', kymo.tagDark]]) {
        for (const phase of ['growth', 'pause', 'shrink']) {
          const cells = kymo.rowFills[theme].map(([k, hex]) => {
            const v = ratio(set[phase], hex);
            if (v < TEXT_FLOOR) {
              fail(`the ${theme} ${phase} tag ${set[phase]} (${kymo.tagTokens[phase]}) is `
                + `${v.toFixed(2)}:1 on a row filled with ${k} ${hex}, below ${TEXT_FLOOR}:1. `
                + 'It is the only text that names the phase.');
            }
            return `${k.slice(5)} ${v.toFixed(2)}`;
          });
          lines.push(`${theme.padEnd(5)} ${phase.padEnd(6)} ${set[phase]}  ${cells.join('  ')}`);
        }
      }
      notes.push(`kymograph phase tags as text, asserted ≥ ${TEXT_FLOOR}:1 on every row fill:\n      `
        + lines.join('\n      '));
    }

    // An unclassified mark is the absence of a judgement and must not shout
    // louder than a phase somebody actually measured. Asserted for
    // `unclassified` only. `pause` is also an absence and is also brighter per
    // pixel than growth, yet it is deliberately NOT gated on contrast alone: at
    // 1.25px against a phase's 2.0px, its combined contrast×stroke loudness
    // ends up below both growth and shrink. That mitigation and the real-render
    // blur have their own hard gates in kymograph-viewer/smoke.mjs.
    // Unclassified needed a colour fix because its old 2.0x contrast gap was
    // more than a 1.6x weight reduction could cover.
    const contrast = (hex) => ratio(hex, kymo.imagery);
    const order = ['growth', 'pause', 'shrink', 'unclassified']
      .map((k) => ({ k, c: kymo.canvas[k], v: contrast(kymo.canvas[k]) }))
      .sort((a, b) => b.v - a.v);
    const lines = order.map((o) => `      ${o.k.padEnd(13)} ${o.c}  ${o.v.toFixed(2)}:1`);
    notes.push(`kymograph canvas marks against its imagery (${kymo.imagery}), loudest first:\n`
      + lines.join('\n'));
    for (const o of order) {
      if (o.v < GRAPHIC_FLOOR) {
        fail(`the kymograph ${o.k} mark ${o.c} is ${o.v.toFixed(2)}:1 against the matte `
          + `${kymo.imagery}, below ${GRAPHIC_FLOOR}:1`);
      }
    }

    // A phase somebody measured: growth and shrink are events, pause and
    // unclassified are the two kinds of absence.
    const MEASURED = ['growth', 'shrink'];
    const quietestMeasured = MEASURED
      .map((k) => ({ k, v: contrast(kymo.canvas[k]) }))
      .sort((a, b) => a.v - b.v)[0];
    const unclassifiedContrast = contrast(kymo.canvas.unclassified);
    if (unclassifiedContrast >= quietestMeasured.v) {
      fail(`the unclassified mark (${kymo.canvas.unclassified}, `
        + `${unclassifiedContrast.toFixed(2)}:1 against the imagery ${kymo.imagery}) is at `
        + `least as loud as ${quietestMeasured.k} (${kymo.canvas[quietestMeasured.k]}, `
        + `${quietestMeasured.v.toFixed(2)}:1), the quietest phase anybody actually `
        + `measures. The absence of a judgement must not outshine a measurement. Darken `
        + `CLASSIFICATION_COLORS.unclassified in kymograph-viewer/src/app.js below `
        + `${quietestMeasured.v.toFixed(2)}:1 — and keep it above about 3:1 against the `
        + `page, or its row dot stops being visible there.`);
    } else {
      notes.push(`unclassified ${unclassifiedContrast.toFixed(2)}:1 stays below `
        + `${quietestMeasured.k} ${quietestMeasured.v.toFixed(2)}:1, the quietest measured `
        + 'phase — asserted. pause is gated on combined stroke loudness and a real-render '
        + 'blur in kymograph-viewer/smoke.mjs');
    }

    // Apply the 3:1 non-text contrast floor on the plot and on both page
    // backgrounds, where the segment table uses the colour for a 10 px dot.
    const FLOOR = GRAPHIC_FLOOR;
    const grounds = [['the imagery', kymo.imagery], ...kymo.panel.map(
      (p, i) => [`the ${i === 0 ? 'light' : 'dark'} page`, p])];
    for (const [where, ground] of grounds) {
      const c = ratio(kymo.canvas.unclassified, ground);
      if (c < FLOOR) {
        fail(`the unclassified mark (${kymo.canvas.unclassified}) reaches only `
          + `${c.toFixed(2)}:1 against ${where} (${ground}), below the ${FLOOR}:1 floor `
          + `WCAG sets for graphical objects. Quieter than a measured phase is the ceiling; `
          + `this is the floor, and a mark a reviewer cannot see is not a quiet mark.`);
      } else {
        notes.push(`unclassified ${c.toFixed(2)}:1 against ${where} (${ground}), `
          + `clearing the ${FLOOR}:1 floor — asserted`);
      }
    }
    // The row dot ties a table row to its line on the canvas. It is a
    // graphical object, so 3:1 against every fill its row can take, in both
    // themes. If the dot carries a ring, the ring is its boundary and is gated
    // instead; the fill figures are then printed only.
    {
      const dots = [];
      const ringed = Boolean(kymo.dot.ring);
      for (const [theme, list] of Object.entries(kymo.rowFills)) {
        for (const [k, hex] of list) {
          const cells = ['growth', 'pause', 'shrink', 'unclassified'].map((p) => {
            const v = ratio(kymo.dot[theme][p], hex);
            if (!ringed && v < GRAPHIC_FLOOR) {
              fail(`the ${theme} ${p} row dot ${kymo.dot[theme][p]} (${kymo.dot.source}) is `
                + `${v.toFixed(2)}:1 on a row filled with ${k} ${hex}, below ${GRAPHIC_FLOOR}:1. `
                + 'It is the only link between a table row and its line on the kymograph.');
            }
            return `${p} ${v.toFixed(2)}`;
          });
          if (ringed) {
            const r = ratio(kymo.dot.ring[theme], hex);
            if (r < GRAPHIC_FLOOR) {
              fail(`the ${theme} row-dot ring ${kymo.dot.ring[theme]} is ${r.toFixed(2)}:1 on a row `
                + `filled with ${k} ${hex}, below ${GRAPHIC_FLOOR}:1`);
            }
            cells.push(`ring ${r.toFixed(2)}`);
          }
          dots.push(`${theme.padEnd(5)} ${k.slice(5).padEnd(9)} ${cells.join('  ')}`);
        }
      }
      notes.push(`kymograph row dots (${kymo.dot.source}), asserted ≥ ${GRAPHIC_FLOOR}:1 on every `
        + `row fill${ringed ? ' by their ring; fills printed only' : ''}:\n      `
        + dots.join('\n      '));
    }

    /**
     * Check chroma separately from contrast against the matte. The browser
     * regression blurs the real plot by 9 px to check that the marks remain visible.
     *
     * The reason is structural rather than incidental. The kymograph's imagery
     * is written rgb(b,b,b) — one byte, three channels, see makeIntensityCanvas
     * — so the ground is EXACTLY achromatic at every brightness it can take.
     * There is no lightness a mark can occupy that the imagery cannot also
     * occupy somewhere along a comet streak, and a 1.25px stroke's luminance
     * edge is the first thing a glance throws away. Chroma is the only signal
     * the ground cannot imitate.
     *
     * WHAT THIS ASSERTS, EXACTLY. That the mark is not a grey *for any reader*.
     * The threshold is not a new number and is not tuned: CIE76 ΔE between a
     * colour and the neutral of its own lightness — (L,a,b) against (L,0,0) —
     * is identically hypot(a,b), which is C*. So "C* ≥ 10" IS "ΔE ≥ 10 from
     * the grey it would otherwise be", at the same HUE_MIN this file already
     * defends as the point where two colours stop being confusable at a glance.
     * Measured under each simulated deficiency as well as normal vision,
     * because chroma is not preserved by dichromacy and the normal-vision
     * figure would certify a mark that is grey for a deuteranope: `#6f7673`,
     * the previous value, measured C* 3.3 normal and 0.5 deuteranopic.
     *
     * WHAT THIS DOES NOT ASSERT, and must not be read as asserting: that either
     * mark survives the blur. What survives is chromatic amplitude times ink
     * laid down — stroke weight, halo, endpoint discs — and none of that is a
     * property of a hex. This file is browser-free by design and reads source,
     * so the sufficient condition is not available to it. It is measured where
     * the pixels are, in kymograph-viewer/smoke.mjs, which blurs real renders of
     * both quiet classifications. This floor is the necessary half; that test
     * is the sufficient half; neither substitutes for the other.
     *
     * Asserted for both quiet classifications. `pause` is shared with the
     * tracking viewer and phase tags while `unclassified` exists only here;
     * sharing makes a regression more consequential, not exempt from the one
     * source-only condition every greyscale plot requires.
     */
    const chroma = (hex, kind) => {
      const [, a, b] = lab(simulate(toRgb(hex), kind));
      return Math.hypot(a, b);
    };
    const chromaRows = ['growth', 'shrink', 'pause', 'unclassified'].map((k) => {
      const byKind = KINDS.map((kind) => ({ kind, c: chroma(kymo.canvas[k], kind) }));
      const worst = byKind.reduce((m, r) => (r.c < m.c ? r : m));
      return { k, hex: kymo.canvas[k], byKind, worst };
    });
    notes.push('kymograph canvas marks, chroma against the achromatic imagery '
      + '(C* = ΔE from the grey of the same lightness), by vision model:\n'
      + chromaRows.map((r) => `      ${r.k.padEnd(13)} ${r.hex}  `
        + r.byKind.map((x) => `${x.kind.slice(0, 5)} ${x.c.toFixed(1).padStart(5)}`).join('  ')
        + `   worst ${r.worst.c.toFixed(1)} (${r.worst.kind})`).join('\n'));
    for (const classification of ['unclassified', 'pause']) {
      const row = chromaRows.find((r) => r.k === classification);
      if (row.worst.c < HUE_MIN) {
        fail(`the ${classification} mark (${row.hex}) falls to C* ${row.worst.c.toFixed(1)} under `
          + `${row.worst.kind}, below ${HUE_MIN}. That is ΔE ${row.worst.c.toFixed(1)} from the `
          + `grey of its own lightness, i.e. it IS a grey at a glance for that reader — and the `
          + `kymograph imagery is written rgb(b,b,b), so a grey mark is competing with the one `
          + `signal the ground can produce at every brightness. Give it chroma: L* is a function `
          + `of luminance alone, so a* and b* can move without disturbing any contrast ratio the `
          + `band above asserts.`);
      } else {
        notes.push(`${classification} C* ${row.worst.c.toFixed(1)} at worst across normal vision and `
          + `all three simulated deficiencies (${row.worst.kind}), clearing ${HUE_MIN} — `
          + 'asserted. Necessary, not sufficient: the 9px real-render blur in '
          + 'kymograph-viewer/smoke.mjs is the sufficient half');
      }
    }

    // The two rules must not be able to squeeze each other out. This is not a
    // remark, it is the thing that makes the pair safe to add to: if the band
    // and the chroma floor ever have no colour in common, whoever tightens one
    // of them finds out here rather than in review.
    {
      const inGamut = (L, a, b) => {
        // CIELAB -> linear sRGB, then reject anything outside [0,1].
        const fy = (L + 16) / 116;
        const fx = fy + a / 500;
        const fz = fy - b / 200;
        const inv = (f) => (f ** 3 > 216 / 24389 ? f ** 3 : (116 * f - 16) * 27 / 24389);
        const [X, Y, Z] = [inv(fx) * WHITE[0], inv(fy) * WHITE[1], inv(fz) * WHITE[2]];
        const rgb = [
          3.2404542 * X - 1.5371385 * Y - 0.4985314 * Z,
          -0.9692660 * X + 1.8760108 * Y + 0.0415560 * Z,
          0.0556434 * X - 0.2040259 * Y + 1.0572252 * Z,
        ].map((v) => (v <= 0.0031308 ? v * 12.92 : 1.055 * v ** (1 / 2.4) - 0.055));
        if (!rgb.every((v) => Number.isFinite(v) && v >= -0.002 && v <= 1.002)) return null;
        return '#' + rgb.map((v) => Math.round(Math.min(1, Math.max(0, v)) * 255)
          .toString(16).padStart(2, '0')).join('');
      };
      const quietest = MEASURED
        .map((k) => contrast(kymo.canvas[k])).sort((a, b) => a - b)[0];
      let survivors = 0;
      let witness = null;
      for (let L = 30; L <= 80; L += 0.5) {
        for (let hue = 0; hue < 360; hue += 5) {
          for (let C = HUE_MIN; C <= 60; C += 1) {
            const hex = inGamut(L, C * Math.cos(hue * Math.PI / 180),
              C * Math.sin(hue * Math.PI / 180));
            if (!hex) continue;
            if (KINDS.some((kind) => chroma(hex, kind) < HUE_MIN)) continue;
            if (contrast(hex) >= quietest || contrast(hex) < FLOOR) continue;
            if (kymo.panel.some((p) => ratio(hex, p) < FLOOR)) continue;
            survivors++;
            if (!witness) witness = hex;
          }
        }
      }
      if (!survivors) {
        fail('the luminance band and the chroma floor no longer have a single colour in '
          + 'common: nothing in sRGB is quieter than the quietest measured phase, at least '
          + `${FLOOR}:1 against the imagery and both pages, AND at least C* ${HUE_MIN} for `
          + 'every vision model. One of the two rules has been tightened past the other and '
          + 'the pair is now unsatisfiable, so whichever mark they govern cannot be fixed, '
          + 'only argued about.');
      } else {
        notes.push(`the band and the chroma floor remain jointly satisfiable: ${survivors} `
          + `sRGB colours on a coarse L*/hue/C* lattice meet both (e.g. ${witness}) — so `
          + `neither rule has quietly swallowed the other`);
      }
    }
  }
}

/* ── 7. chrome text and controls ─────────────────────────────────────
 *
 * The chrome is neutral ink on light paper, or the neutral dark theme, and
 * the same tokens colour all four pages. Text is held to WCAG AA on every
 * surface it can sit on: `--mt-bg`, `--mt-surface` (toolbars, table heads,
 * hovered rows) and `--mt-surface-2` (selected rows and chips). Tertiary text
 * is no exception: it carries units, column heads and hints, and the line that
 * says whether a column is µm/min or px/frame is the last place to save
 * contrast. Status text is measured on its own tinted fill and on the page,
 * because a status line is plain text when nothing is wrong. Control
 * boundaries and the focus ring are non-text, so 3:1 against the page. */
if (T) {
  const lines = [];
  const check = (theme, fg, bg, floor, why) => {
    const v = ratio(T[theme][fg], T[theme][bg]);
    if (v < floor) {
      fail(`${theme} ${fg} ${T[theme][fg]} on ${bg} ${T[theme][bg]} is ${v.toFixed(2)}:1, below `
        + `${floor}:1 (${why}).`);
    }
    return v;
  };
  for (const theme of ['light', 'dark']) {
    for (const ink of ['--mt-ink', '--mt-ink-2', '--mt-ink-3']) {
      const cells = ['--mt-bg', '--mt-surface', '--mt-surface-2']
        .map((s) => `${s.slice(5)} ${check(theme, ink, s, TEXT_FLOOR, 'text').toFixed(2)}`);
      lines.push(`${theme.padEnd(5)} ${ink.slice(5).padEnd(12)} ${T[theme][ink]}  ${cells.join('  ')}`);
    }
    lines.push(`${theme.padEnd(5)} ${'on-ink'.padEnd(12)} ${T[theme]['--mt-on-ink']}  `
      + `ink ${check(theme, '--mt-on-ink', '--mt-ink', TEXT_FLOOR, 'primary button text').toFixed(2)}`);
    for (const s of ['ok', 'warn', 'bad']) {
      const fill = check(theme, `--mt-${s}`, `--mt-${s}-bg`, TEXT_FLOOR, 'status text on its fill');
      const page = check(theme, `--mt-${s}`, '--mt-bg', TEXT_FLOOR, 'status text on the page');
      lines.push(`${theme.padEnd(5)} ${s.padEnd(12)} ${T[theme][`--mt-${s}`]}  `
        + `${s}-bg ${fill.toFixed(2)}  bg ${page.toFixed(2)}`);
    }
    for (const [tok, why] of [['--mt-line-control', 'control boundary'], ['--mt-focus', 'focus ring']]) {
      lines.push(`${theme.padEnd(5)} ${tok.slice(5).padEnd(12)} ${T[theme][tok]}  `
        + `bg ${check(theme, tok, '--mt-bg', GRAPHIC_FLOOR, why).toFixed(2)}`);
    }
  }
  notes.push(`chrome tokens, asserted (text ≥ ${TEXT_FLOOR}:1, control boundary and focus ≥ `
    + `${GRAPHIC_FLOOR}:1):\n      ` + lines.join('\n      '));
}

/* ── 8. region viewer hues ───────────────────────────────────────────
 *
 * python/src/mtrack/_region_viewer.html colours its regions with a `PALETTE`
 * constant that mirrors `REGION_COLOURS` in python/src/mtrack/events.py (the
 * colours regions.png gives each region), as RGB triples because that page is
 * one hand-written file with no import step. The two are compared value for
 * value, and those hues are held to the categorical floor (ΔE ≥ HUE_MIN under
 * normal vision, protanopia and deuteranopia). Read-only; a missing file or
 * constant fails rather than passing on nothing. */
{
  try {
    const page = readFileSync(resolve(REPO, 'python/src/mtrack/_region_viewer.html'), 'utf8');
    const m = page.match(/const PALETTE\s*=\s*(\[\s*\[[\d\s,[\]]*\]\s*\])\s*;/);
    if (!m) throw new Error('no `const PALETTE=[[r,g,b],…]` in _region_viewer.html');
    const region = JSON.parse(m[1]);
    const py = readFileSync(resolve(REPO, 'python/src/mtrack/events.py'), 'utf8');
    const named = Object.fromEntries([...py.matchAll(/^([A-Z_]+) = "(#[0-9A-Fa-f]{6})"$/gm)].map((x) => [x[1], x[2]]));
    const listed = py.match(/^REGION_COLOURS = \(([^)]*)\)/m);
    if (!listed) throw new Error('no `REGION_COLOURS = (…)` in events.py');
    const hexes = listed[1].split(',').map((s) => s.trim()).filter(Boolean)
      .map((s) => (s.startsWith('"') ? s.slice(1, -1) : named[s]));
    if (hexes.some((h) => !/^#[0-9A-Fa-f]{6}$/.test(h ?? ''))) throw new Error(`unreadable REGION_COLOURS: ${listed[1]}`);
    const ours = hexes.map((hex) => toRgb(hex));
    const same = region.length === ours.length
      && region.every((rgb, i) => rgb.length === 3 && rgb.every((v, k) => v === ours[i][k]));
    const worst = Math.min(...ASSERTED.map((kind) => worstPair(hexes, kind).min));
    if (!same) {
      fail('the region viewer PALETTE (' + JSON.stringify(region) + ') is not events.REGION_COLOURS ('
        + JSON.stringify(ours) + ') in the same order. Change both together.');
    } else if (worst < HUE_MIN) {
      fail(`the ${hexes.length} region hues fall to ΔE ${worst.toFixed(1)}, below ${HUE_MIN}`);
    } else {
      notes.push(`region viewer PALETTE matches the ${ours.length} REGION_COLOURS in order; worst ΔE ${worst.toFixed(1)}`);
    }
  } catch (err) {
    fail(`could not compare the region viewer palette: ${err.message}`);
  }
}

/* ── 9. the detection mark ───────────────────────────────────────────
 *
 * Raw detections are drawn in `DETECTION_COLOR` so they cannot be read as a
 * track, a growth/pause/shrink phase, the QC caveat ring or the region
 * outline. Asserted: ΔE ≥ HUE_MIN from every one of those under normal
 * vision, protanopia and deuteranopia; at least 3:1 on the matte (the dark
 * halo carries it across a bright comet head); and `--mt-stage-detect`, which
 * draws the key's sample, is the same value. Tritanopia is printed. */
{
  try {
    const css = cssOf('viewer/src/style.css');
    const token = css.match(/--mt-stage-detect\s*:\s*(#[0-9a-fA-F]{6})/);
    if (!token) throw new Error('no --mt-stage-detect in viewer/src/style.css');
    if (token[1].toLowerCase() !== DETECTION_COLOR.toLowerCase()) {
      fail(`--mt-stage-detect ${token[1]} is not DETECTION_COLOR ${DETECTION_COLOR}; the key `
        + 'would show a different mark from the one on the movie');
    }
    const warn = css.match(/--mt-stage-warn\s*:\s*(#[0-9a-fA-F]{6})/);
    const line = css.match(/--mt-stage-line\s*:\s*(#[0-9a-fA-F]{6})/);
    const others = [...CATEGORICAL, ...Object.values(SEGMENT_COLORS)]
      .concat(warn ? [warn[1]] : [], line ? [line[1]] : []);
    let worst = Infinity;
    let worstAt = '';
    let trit = Infinity;
    for (const other of others) {
      for (const kind of ASSERTED) {
        const d = deltaE(DETECTION_COLOR, other, kind);
        if (d < worst) { worst = d; worstAt = `${other} under ${kind}`; }
      }
      trit = Math.min(trit, deltaE(DETECTION_COLOR, other, 'tritanopia'));
    }
    if (worst < HUE_MIN) {
      fail(`the detection colour ${DETECTION_COLOR} falls to ΔE ${worst.toFixed(1)} against `
        + `${worstAt}, below ${HUE_MIN}: a detection could be read as a track or a phase`);
    }
    const matte = STAGE ? STAGE.hex : '#090a0c';
    const onMatte = ratio(DETECTION_COLOR, matte);
    if (onMatte < GRAPHIC_FLOOR) {
      fail(`the detection colour ${DETECTION_COLOR} is ${onMatte.toFixed(2)}:1 on the matte, `
        + `below ${GRAPHIC_FLOOR}:1`);
    }
    notes.push(`detection mark ${DETECTION_COLOR}: worst ΔE ${worst.toFixed(1)} (${worstAt}) `
      + `against ${others.length} track, phase and stage colours; tritanopia ${trit.toFixed(1)}*; `
      + `${onMatte.toFixed(2)}:1 on the matte`);
  } catch (err) {
    fail(`could not check the detection colour: ${err.message}`);
  }
}

const label = 'palette';
if (problems.length) {
  process.stderr.write(`${label}: FAIL (${problems.length})\n`);
  for (const p of problems) process.stderr.write(`  - ${p}\n`);
  if (VERBOSE) for (const n of notes) process.stderr.write(`  ${n}\n`);
  process.exit(1);
}
process.stdout.write(`${label}: ok — categorical hues and the three segment kinds stay `
  + `separated under simulated protanopia and deuteranopia, both ceilings the viewer reports `
  + `are the ones the palette has, every mark clears its floor on the matte, the four pages `
  + `carry one token block, and its text clears AA on every surface. Tritanopia is measured `
  + `and printed, not gated — see the note in this file for why\n`);
for (const n of notes) process.stdout.write(`  ${n}\n`);

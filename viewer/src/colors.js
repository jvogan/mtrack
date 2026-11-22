// Colour system. The UI is greyscale; every saturated colour on screen encodes
// data. Seven of the nine categorical hues are Okabe-Ito; the other two are
// named below, because "the Okabe-Ito set" was not true of all nine and a file
// that overstates a guarantee stops being worth consulting.

import { clamp } from './util.js';

// Saturated track colours remain visible on the greyscale movie. The last two extend the
// Okabe–Ito palette. `viewer/palette-check.mjs` checks their CIE76 ΔE under simulated
// dichromacy.
export const CATEGORICAL = [
  '#56B4E9', // sky blue        — Okabe-Ito
  '#E69F00', // orange          — Okabe-Ito
  '#009E73', // bluish green    — Okabe-Ito
  '#F0E442', // yellow          — Okabe-Ito
  '#0072B2', // blue            — Okabe-Ito
  '#D55E00', // vermillion      — Okabe-Ito
  '#CC79A7', // reddish purple  — Okabe-Ito
  '#8FD0C4', // pale teal       — extension
  '#EE6677', // rose            — extension, Paul Tol "bright"
];

// growth / pause / shrink. Green vs orange-red differ in hue AND lightness.
// Pause is a cool blue rather than a neutral grey because every movie surface
// under these marks is greyscale: neutral pause marks disappeared into bright
// comet streaks under a 9 px glance-blur. It stays semantically quiet through
// the kymograph viewer's thinner 1.25 px pause stroke, whose measured effective
// loudness remains below both growth and shrinkage.
export const SEGMENT_COLORS = {
  growth: '#00A878',
  pause: '#679FC9',
  shrink: '#E4572E',
};
export const SEGMENT_ORDER = ['growth', 'pause', 'shrink'];

// Draw raw detections as violet open squares on a dark halo. `viewer/palette-check.mjs`
// checks separation from tracks, phases and marks under normal vision, protanopia and
// deuteranopia (ΔE ≥ 10, measured about 22) and contrast on the matte (at least 3:1,
// measured 6.8:1). `--mt-stage-detect` matches this colour in the key.
export const DETECTION_COLOR = '#B07CFF';
export const NO_SEGMENT_COLOR = '#5c6570';

// Viridis, 12 anchors — perceptually uniform and colourblind-safe.
const VIRIDIS = [
  [68, 1, 84], [72, 33, 115], [67, 62, 133], [56, 88, 140],
  [45, 112, 142], [37, 133, 142], [30, 155, 138], [42, 176, 127],
  [82, 197, 105], [134, 213, 73], [194, 223, 35], [253, 231, 37],
];

// Inferno, for the second continuous channel (track duration).
const INFERNO = [
  [0, 0, 4], [22, 11, 57], [66, 10, 104], [106, 23, 110],
  [147, 38, 103], [188, 55, 84], [221, 81, 58], [243, 120, 25],
  [252, 165, 10], [246, 215, 70], [252, 255, 164],
];

function sample(anchors, t) {
  const x = clamp(t, 0, 1) * (anchors.length - 1);
  const i = Math.min(anchors.length - 2, Math.floor(x));
  const f = x - i;
  const a = anchors[i];
  const b = anchors[i + 1];
  return [
    Math.round(a[0] + (b[0] - a[0]) * f),
    Math.round(a[1] + (b[1] - a[1]) * f),
    Math.round(a[2] + (b[2] - a[2]) * f),
  ];
}

function rgbCss(c) {
  return 'rgb(' + c[0] + ',' + c[1] + ',' + c[2] + ')';
}

/**
 * The bottom of a continuous ramp is a value like any other, and it has to be
 * visible to mean anything.
 *
 * Measured against the stage matte these marks are drawn on (then
 * `--stage-bg` #06070a, now `--mt-matte` #090a0c, where
 * `viewer/palette-check.mjs` asserts the floor at 1.3:1 or more): inferno's floor rgb(0,0,4) scores 1.04:1 — the lowest-duration track was
 * black on black. Worse, the ramp *crosses* the background's own luminance on
 * the way up, so t=0.05 is 1.02:1, dimmer against the stage than t=0 is; a band
 * of the scale simply is not there. Viridis is better at 1.32:1 but starts from
 * the same premise.
 *
 * So both ramps start at a common floor instead of at their true zero. 0.18 is
 * where inferno reaches viridis's own starting contrast, which is what makes
 * this one number rather than two. `rampGradient` builds the legend from these
 * same functions, so the swatch and the marks move together and the mapping a
 * reader infers from the legend stays the mapping that was drawn.
 */
const RAMP_FLOOR = 0.18;

function lift(t) {
  const v = clamp(t, 0, 1);
  return RAMP_FLOOR + v * (1 - RAMP_FLOOR);
}

export function viridis(t) {
  return rgbCss(sample(VIRIDIS, lift(t)));
}

export function inferno(t) {
  return rgbCss(sample(INFERNO, lift(t)));
}

export const RAMPS = { viridis, inferno };

/** CSS `linear-gradient` for a ramp legend. */
export function rampGradient(name) {
  const fn = RAMPS[name] || viridis;
  const stops = [];
  for (let i = 0; i <= 8; i++) stops.push(fn(i / 8) + ' ' + ((i / 8) * 100).toFixed(0) + '%');
  return 'linear-gradient(90deg,' + stops.join(',') + ')';
}

/** Lightness ladder applied to each hue. Tier 0 is the hue itself. */
const TIERS = [0, 0.26, -0.24];

/**
 * Where the colour value literally repeats: hues × tiers. Track 27 is drawn in
 * track 0's exact colour.
 */
export const DISTINCT_TRACK_COLORS = CATEGORICAL.length * TIERS.length;

/**
 * How many tracks a reader can actually tell apart — which is a much smaller
 * number, and the one worth showing anyone.
 *
 * Measured by `viewer/palette-check.mjs`: simulate protanopia and deuteranopia,
 * take CIE76 ΔE, and walk the cycle until some pair falls under 10. The answer
 * is **10**, not 27. The mechanism is that the lightness ladder collides with
 * the hue ring: a darkened `#E69F00` is a `#D55E00` under deuteranopia (ΔE 1.6),
 * so tiers stop buying identity long before the values repeat.
 *
 * Widening was measured rather than assumed, and every arrangement lands in the
 * same place: 7 Okabe-Ito hues × 3 tiers gives 8, this palette gives 10,
 * deepening the ladder to ±0.4 gives 11. Nothing reaches 27, let alone the 46
 * tracks the demo carries. Encoding identity in colour has a ceiling around a
 * dozen and no palette edit moves it far — which is why the viewer states the
 * limit and offers the ID labels, rather than pretending 46 colours exist.
 */
export const DISTINGUISHABLE_TRACK_COLORS = 10;

/** Stable colour for a track id — categorical, cycled with a lightness ladder
 *  so neighbouring ids stay distinguishable past the tenth track. Repeats every
 *  `DISTINCT_TRACK_COLORS` ids. */
export function trackColor(id) {
  const n = CATEGORICAL.length;
  const base = CATEGORICAL[((id % n) + n) % n];
  const tier = TIERS[Math.floor(Math.abs(id) / n) % TIERS.length];
  if (!tier) return base;
  return shade(base, tier);
}

function hexToRgb(hex) {
  const h = hex.replace('#', '');
  return [
    parseInt(h.slice(0, 2), 16),
    parseInt(h.slice(2, 4), 16),
    parseInt(h.slice(4, 6), 16),
  ];
}

/** Blend toward white (amount > 0) or black (amount < 0). */
export function shade(hex, amount) {
  const [r, g, b] = hexToRgb(hex);
  const t = Math.abs(amount);
  const target = amount > 0 ? 255 : 0;
  return rgbCss([
    Math.round(r + (target - r) * t),
    Math.round(g + (target - g) * t),
    Math.round(b + (target - b) * t),
  ]);
}

export function withAlpha(color, alpha) {
  if (color.charAt(0) === '#') {
    const [r, g, b] = hexToRgb(color);
    return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
  }
  if (color.startsWith('rgb(')) {
    return 'rgba(' + color.slice(4, -1) + ',' + alpha + ')';
  }
  return color;
}

export function segmentColor(kind) {
  return SEGMENT_COLORS[kind] || NO_SEGMENT_COLOR;
}

// Direction colours. With a cell body: growth away from it, growth toward it.
// Green and red by default, as biologists read them. The green is light and the
// red dark (CIE L* 78 and 48; 76 and 52 under simulated deuteranopia, 82 and 38
// under protanopia), so a red-green colour-blind reader still tells them apart
// by lightness; the old pair was 69 and 61 under deuteranopia. Both stay above
// 4:1 on the stage matte. The colour-blind switch swaps them for Okabe-Ito sky
// blue and orange. The kymograph page draws its two growth directions in the
// same pair (kymograph-viewer/src/app.js, DIRECTION_PALETTES).
export const DIRECTION_COLORS = {
  standard: { away: '#5BD88F', toward: '#D5333A' },
  safe: { away: '#56B4E9', toward: '#E69F00' },
};

// Tracks whose links the analysis does not trust: a neutral, never a hue.
export const UNRELIABLE_LINK_COLOR = '#aeb6c2';

/** Hue for a growth angle in image coordinates (y down), in degrees: 0 is
 *  right, 90 is down. The compass key draws the same mapping with a
 *  conic gradient, so key and marks cannot drift apart. */
export function angleColor(rad) {
  if (!Number.isFinite(rad)) return NO_SEGMENT_COLOR;
  const deg = ((rad * 180 / Math.PI) % 360 + 360) % 360;
  return 'hsl(' + Math.round(deg) + ',80%,62%)';
}

/** CSS for the compass key: hue follows the angle clockwise from the right. */
export function compassGradient() {
  const stops = [];
  for (let d = 0; d <= 360; d += 30) stops.push('hsl(' + (d % 360) + ',80%,62%) ' + d + 'deg');
  return 'conic-gradient(from 90deg,' + stops.join(',') + ')';
}

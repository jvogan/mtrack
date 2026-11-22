// Minimal charting primitives — axes, ticks, a linear plot frame. Everything is
// drawn by hand; the viewer ships no plotting library.

import { dprOf, fitCanvas, clamp } from './util.js';

let cachedTheme = null;

/** Canvas drawing needs concrete colours and fonts; take them from the
 *  stylesheet's tokens so the plots follow the theme. Chart text is 13 px or
 *  larger, the same floor as the page. */
export function theme() {
  if (cachedTheme) return cachedTheme;
  const cs = getComputedStyle(document.documentElement);
  const pick = (name, fallback) => {
    const v = cs.getPropertyValue(name).trim();
    return v || fallback;
  };
  const sans = pick('--mt-font', 'system-ui, -apple-system, sans-serif');
  const meta = pick('--mt-t-meta', '13px');
  cachedTheme = {
    text: pick('--mt-ink', '#14171c'),
    dim: pick('--mt-ink-2', '#454b55'),
    mute: pick('--mt-ink-3', '#626975'),
    // The axis frame is a control-strength line; the grid is a hairline.
    line: pick('--mt-line-control', '#8a92a0'),
    soft: pick('--mt-line', '#e2e5ea'),
    panel: pick('--mt-bg', '#ffffff'),
    // The current-frame marker and other pointers into the chart: ink, since
    // the interface carries no hue of its own.
    sel: pick('--mt-ink-2', '#454b55'),
    warn: pick('--mt-warn', '#7d5200'),
    // Canvas cannot inherit a stylesheet, so the type comes from the same
    // tokens the DOM uses rather than a literal per chart.
    tick: meta + ' ' + sans,
    mark: '600 ' + meta + ' ' + sans,
    note: pick('--mt-t-ui', '14px') + ' ' + sans,
  };
  return cachedTheme;
}

/** Drop the cached palette — after a theme change, before anything redraws. */
export function resetTheme() {
  cachedTheme = null;
}

if (typeof window !== 'undefined' && window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  if (mq.addEventListener) mq.addEventListener('change', resetTheme);
}

/** Tick positions covering [min, max] with a 1-2-5 step, roughly `target` of them. */
export function ticks(min, max, target) {
  if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) return [min || 0];
  const raw = (max - min) / Math.max(1, target);
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  const out = [];
  const start = Math.ceil(min / step) * step;
  for (let v = start; v <= max + step * 1e-6; v += step) {
    out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  }
  return out;
}

function tickLabel(v, step) {
  const d = step >= 10 ? 0 : step >= 1 ? (Number.isInteger(v) ? 0 : 1) : step >= 0.1 ? 1 : 2;
  return v.toFixed(d);
}

/**
 * Prepare a plot: size the canvas, clear it, and return coordinate mappings.
 * @param {HTMLCanvasElement} canvas
 * @param {{cssW:number, cssH:number, x0:number, x1:number, y0:number, y1:number,
 *          pad?:{l:number,r:number,t:number,b:number}}} spec
 */
export function beginPlot(canvas, spec) {
  const dpr = dprOf();
  fitCanvas(canvas, spec.cssW, spec.cssH);
  canvas.style.height = spec.cssH + 'px';
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, spec.cssW, spec.cssH);

  const pad = spec.pad || { l: 52, r: 12, t: 10, b: 42 };
  const plotW = Math.max(1, spec.cssW - pad.l - pad.r);
  const plotH = Math.max(1, spec.cssH - pad.t - pad.b);
  let { x0, x1, y0, y1 } = spec;
  if (!(x1 > x0)) x1 = x0 + 1;
  if (!(y1 > y0)) y1 = y0 + 1;

  const X = (v) => pad.l + ((v - x0) / (x1 - x0)) * plotW;
  const Y = (v) => pad.t + plotH - ((v - y0) / (y1 - y0)) * plotH;
  const invX = (px) => x0 + ((px - pad.l) / plotW) * (x1 - x0);

  return { ctx, cssW: spec.cssW, cssH: spec.cssH, pad, plotW, plotH, x0, x1, y0, y1, X, Y, invX, dpr };
}

/** Grid, frame and tick labels. `xLabel`/`yLabel` should carry units.
 *  `xCategories` names one column per unit of x (a dot plot): the x axis then
 *  carries those names, centred, and no numeric ticks or vertical grid.
 *  `xTickMax` stops the x ticks there, for an axis that ends in an overflow
 *  bar rather than in more of the scale. */
export function drawFrame(p, opts) {
  const t = theme();
  const ctx = p.ctx;
  const cats = Array.isArray(opts.xCategories) ? opts.xCategories : null;
  const tickTo = Number.isFinite(opts.xTickMax) ? Math.min(p.x1, opts.xTickMax) : p.x1;
  const xt = cats ? [] : ticks(p.x0, tickTo, opts.xTicks || 5);
  const yt = ticks(p.y0, p.y1, opts.yTicks || 4);
  const xStep = xt.length > 1 ? xt[1] - xt[0] : 1;
  const yStep = yt.length > 1 ? yt[1] - yt[0] : 1;

  ctx.strokeStyle = t.soft;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const v of xt) {
    const x = Math.round(p.X(v)) + 0.5;
    if (x < p.pad.l - 1 || x > p.pad.l + p.plotW + 1) continue;
    ctx.moveTo(x, p.pad.t);
    ctx.lineTo(x, p.pad.t + p.plotH);
  }
  for (const v of yt) {
    const y = Math.round(p.Y(v)) + 0.5;
    if (y < p.pad.t - 1 || y > p.pad.t + p.plotH + 1) continue;
    ctx.moveTo(p.pad.l, y);
    ctx.lineTo(p.pad.l + p.plotW, y);
  }
  ctx.stroke();

  ctx.strokeStyle = t.line;
  ctx.beginPath();
  ctx.moveTo(p.pad.l + 0.5, p.pad.t);
  ctx.lineTo(p.pad.l + 0.5, p.pad.t + p.plotH + 0.5);
  ctx.lineTo(p.pad.l + p.plotW, p.pad.t + p.plotH + 0.5);
  ctx.stroke();

  ctx.font = t.tick;
  ctx.fillStyle = t.mute;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  for (const v of xt) {
    const x = p.X(v);
    if (x < p.pad.l - 2 || x > p.pad.l + p.plotW + 2) continue;
    ctx.fillText(tickLabel(v, xStep), x, p.pad.t + p.plotH + 5);
  }
  if (cats) {
    ctx.fillStyle = t.dim;
    cats.forEach((name, i) => ctx.fillText(name, p.X(p.x0 + i + 0.5), p.pad.t + p.plotH + 6));
    ctx.fillStyle = t.mute;
  }
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  for (const v of yt) {
    const y = p.Y(v);
    if (y < p.pad.t - 2 || y > p.pad.t + p.plotH + 2) continue;
    ctx.fillText(tickLabel(v, yStep), p.pad.l - 6, y);
  }

  if (opts.xLabel) {
    // On its own row under the tick labels, centred on the plot. Anchored to
    // the bottom-right it sat inside the plot box and collided with the last
    // tick value — `20` and `µm/min` overprinting each other, on a chart whose
    // whole job is to say what the numbers mean. Clamped so a caller with a
    // shallow bottom pad loses no glyphs off the canvas.
    const y = Math.min(p.pad.t + p.plotH + 22, p.cssH - 16);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.fillStyle = t.dim;
    ctx.fillText(opts.xLabel, p.pad.l + p.plotW / 2, y);
  }
  if (opts.yLabel) {
    // Centred on the plot rather than anchored to its far end: anchoring pushes
    // the first glyph off the bottom of the canvas on short plots.
    ctx.save();
    ctx.translate(2, 0);
    ctx.rotate(-Math.PI / 2);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.fillStyle = t.dim;
    ctx.fillText(opts.yLabel, -(p.pad.t + p.plotH / 2), 0);
    ctx.restore();
  }
}

/** Text that never leaves the plot box. */
export function label(p, text, x, y, color, align) {
  const ctx = p.ctx;
  ctx.font = theme().tick;
  ctx.textAlign = align || 'left';
  ctx.textBaseline = 'middle';
  ctx.lineWidth = 2.5;
  ctx.strokeStyle = theme().panel;
  const cx = clamp(x, p.pad.l + 2, p.pad.l + p.plotW - 2);
  const cy = clamp(y, p.pad.t + 5, p.pad.t + p.plotH - 5);
  ctx.strokeText(text, cx, cy);
  ctx.fillStyle = color;
  ctx.fillText(text, cx, cy);
}

/**
 * Histogram counts over `nBins` equal-width bins covering [lo, hi]. A value
 * outside the range is counted in `under` or `over`, never in an end bin it
 * does not belong to; `hi` itself falls in the last bin.
 */
export function histogram(values, nBins, lo, hi) {
  const counts = new Int32Array(nBins);
  if (!(hi > lo)) return { counts, lo, hi, max: 0, width: 0, under: 0, over: 0 };
  const w = (hi - lo) / nBins;
  let under = 0;
  let over = 0;
  for (const v of values) {
    if (!Number.isFinite(v)) continue;
    if (v < lo) { under++; continue; }
    if (v > hi) { over++; continue; }
    counts[Math.min(nBins - 1, Math.floor((v - lo) / w))]++;
  }
  let max = 0;
  for (let i = 0; i < nBins; i++) if (counts[i] > max) max = counts[i];
  return { counts, lo, hi, max, width: w, under, over };
}

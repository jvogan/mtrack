// Distribution plots: the growth rate first, one dot per segment with its
// median and quartiles, then histograms of growth rate, track speed and track
// length. Inline canvas, no library. Each caption is one line: n, median,
// IQR, unit.

import { clamp, el, clear, fmt, fmtInt, fmtSig, isNum, median, quantile } from './util.js';
import { PENDING_WORD, hiddenWord, pathSpeedSummaryShown, quantityShown, rateScope } from './result.js';
import { beginPlot, drawFrame, histogram, theme } from './chart.js';
import { segmentColor } from './colors.js';

// Every plot is at least this tall and the full width of its column. The fit
// sizes them so the first two rows show whole in the pane; taller panes grow
// them up to the ceiling, so two plots in a tall pane do not turn into posters.
const PLOT_H_MIN = 150;
const PLOT_H_MAX = 320;
const PLOT_PAD = { l: 52, r: 14, t: 12, b: 42 };
const DOT_PAD = { l: 52, r: 14, t: 12, b: 30 };
const SPEED_COLOR = '#56B4E9';
const NEUTRAL_COLOR = '#9AA4B2';

function bar(p, h, color, alpha) {
  const ctx = p.ctx;
  const n = h.counts.length;
  const w = p.plotW / n;
  ctx.fillStyle = color;
  ctx.globalAlpha = alpha === undefined ? 0.85 : alpha;
  for (let i = 0; i < n; i++) {
    if (!h.counts[i]) continue;
    const x = p.X(h.lo + i * h.width);
    const y = p.Y(h.counts[i]);
    const hh = p.Y(0) - y;
    ctx.fillRect(x + 0.4, y, Math.max(0.6, w - 0.8), Math.max(0.6, hh));
  }
  ctx.globalAlpha = 1;
}

/**
 * The same histogram drawn as an outline.
 *
 * The second channel beside hue for an overlaid pair. Growth green and shrink
 * vermillion differ in hue and in lightness, but where the two distributions
 * overlap the fills blend into a third colour that is neither, and the reader
 * is left inferring which is which from the caption. Filled versus outlined
 * survives that overlap, and survives being printed grey.
 */
function barOutline(p, h, color) {
  const ctx = p.ctx;
  const n = h.counts.length;
  const w = p.plotW / n;
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.5;
  ctx.lineJoin = 'miter';
  for (let i = 0; i < n; i++) {
    if (!h.counts[i]) continue;
    const x = p.X(h.lo + i * h.width);
    const y = p.Y(h.counts[i]);
    const hh = p.Y(0) - y;
    ctx.strokeRect(x + 0.4 + 0.75, y + 0.75, Math.max(0.6, w - 0.8 - 1.5), Math.max(0.6, hh - 0.75));
  }
}

/**
 * Where the overflow bar sits: half a bin past the axis end, one bin wide.
 * The axis stops at `h.hi`, so the bar holds the values beyond the last
 * bin instead of that bin silently holding them.
 */
function overflowSpan(h) {
  return [h.hi + h.width * 0.5, h.hi + h.width * 1.5];
}

/** The x-axis end that leaves room for the overflow bar when there is one. */
function axisEnd(hi, width, over) {
  return over > 0 ? hi + width * 1.6 : hi;
}

/** The overflow bar for one series, filled or outlined like its bins. */
function overflowBar(p, h, color, outline) {
  if (!h.over) return;
  const ctx = p.ctx;
  const [a, b] = overflowSpan(h);
  const x = p.X(a);
  const w = p.X(b) - x;
  const y = p.Y(h.over);
  const hh = p.Y(0) - y;
  if (outline) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x + 0.4 + 0.75, y + 0.75, Math.max(0.6, w - 0.8 - 1.5), Math.max(0.6, hh - 0.75));
  } else {
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.8;
    ctx.fillRect(x + 0.4, y, Math.max(0.6, w - 0.8), Math.max(0.6, hh));
    ctx.globalAlpha = 1;
  }
}

/** `>35.6` over the overflow bar, the value the axis stops at. */
function overflowLabel(p, h, top) {
  const ctx = p.ctx;
  const [a, b] = overflowSpan(h);
  ctx.font = theme().tick;
  ctx.fillStyle = theme().dim;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  ctx.fillText('>' + fmtSig(h.hi, 3), p.X((a + b) / 2), Math.max(p.pad.t + 13, p.Y(top) - 3));
}

function marker(p, value, color, text) {
  if (!isNum(value)) return;
  const ctx = p.ctx;
  const x = p.X(value);
  if (x < p.pad.l || x > p.pad.l + p.plotW) return;
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.setLineDash([3, 2]);
  ctx.beginPath();
  ctx.moveTo(x + 0.5, p.pad.t);
  ctx.lineTo(x + 0.5, p.pad.t + p.plotH);
  ctx.stroke();
  ctx.setLineDash([]);
  if (text) {
    ctx.font = theme().tick;
    ctx.fillStyle = color;
    ctx.textBaseline = 'top';
    const right = x > p.pad.l + p.plotW * 0.6;
    ctx.textAlign = right ? 'right' : 'left';
    ctx.fillText(text, x + (right ? -4 : 4), p.pad.t + 2);
  }
}

/** Freedman-Diaconis bin width, or 0 when the rule cannot be applied. */
function binWidth(sorted) {
  const n = sorted.length;
  if (n < 4) return 0;
  const iqr = quantile(sorted, 0.75) - quantile(sorted, 0.25);
  if (!(iqr > 0)) return 0;
  const width = (2 * iqr) / Math.cbrt(n);
  return width > 0 ? width : 0;
}

/**
 * Bin count for a histogram drawn over `[lo, hi]`.
 *
 * Freedman-Diaconis fixes a bin *width*; the count that follows depends on how
 * much axis is drawn. These axes are anchored at zero — a rate axis that starts
 * at the smallest observed rate flatters the spread — so the drawn range is
 * wider than the data's own span, and taking the count from the span and then
 * spreading it over the wider range silently widened every bin. On the demo's
 * 46 track speeds the rule asks for 2.30 µm/min bins and the plot drew 3.60,
 * which is the ~5 very wide bins you could see.
 *
 * Falls back to the square-root rule when FD has nothing to say (fewer than
 * four values, or an IQR of zero).
 */
function binsFor(sorted, lo, hi) {
  const n = sorted.length;
  if (n < 4) return Math.max(1, n);
  const width = binWidth(sorted);
  if (!(width > 0) || !(hi > lo)) return Math.min(24, Math.max(6, Math.round(Math.sqrt(n))));
  // The ceiling keeps a bar drawable: these plots are at least 150 px wide, so
  // 48 bins is a ~3 px bar and anything beyond that is a comb, not a histogram.
  return Math.min(48, Math.max(6, Math.round((hi - lo) / width)));
}

/**
 * A number in [0, 1) from a segment's index (the murmur3 finaliser).
 *
 * The dot plot's sideways jitter comes from here and never from
 * `Math.random`, so one page draws one picture on every load, in every
 * screenshot and for every reader.
 */
export function jitter01(index) {
  let h = Math.imul((index | 0) + 1, 0x9e3779b1);
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return (h >>> 0) / 4294967296;
}

/**
 * Dot radius (CSS px) and opacity for a column of `n` dots: 4 px and nearly
 * opaque at 14 segments, 2.2 px and half transparent at 600, so a crowded
 * column shows its density instead of a solid blot.
 */
export function dotStyle(n) {
  const ln = Math.log(Math.max(1, n));
  return { r: clamp(5.5 - 0.55 * ln, 2.2, 4.2), alpha: clamp(1.05 - 0.09 * ln, 0.45, 0.9) };
}

/**
 * How crowded each height of a column is, from 0 to 1: a smoothed histogram
 * over the axis. Dots spread sideways in proportion, so the column takes the
 * outline of its distribution (a sina plot) and a dense band does not pile
 * dots on top of each other.
 */
function crowding(values, top) {
  const nb = 28;
  const counts = new Float64Array(nb);
  const bin = (v) => clamp(Math.floor((v / top) * nb), 0, nb - 1);
  for (const v of values) counts[bin(v)]++;
  const kernel = [1, 2, 3, 2, 1];
  const smooth = new Float64Array(nb);
  let max = 0;
  for (let i = 0; i < nb; i++) {
    let s = 0;
    for (let j = -2; j <= 2; j++) {
      const b = i + j;
      if (b >= 0 && b < nb) s += counts[b] * kernel[j + 2];
    }
    smooth[i] = s;
    if (s > max) max = s;
  }
  return (v) => (max > 0 ? smooth[bin(v)] / max : 1);
}

/** Half-width of the median tick drawn beside a column, in CSS px. */
const SUMMARY_TICK = 7;

/**
 * The quartile line and the median tick, in ink, beside a column rather than
 * across it, so no dot is hidden under them. `x` is the line's position.
 * Drawn only for a quantity the trust record lets the page show. Returns the
 * positions drawn, for the gates.
 */
function medianAndQuartiles(plot, x, sorted) {
  const t = theme();
  const ctx = plot.ctx;
  const yM = plot.Y(median(sorted));
  const y1 = plot.Y(quantile(sorted, 0.25));
  const y3 = plot.Y(quantile(sorted, 0.75));
  ctx.lineCap = 'butt';
  ctx.strokeStyle = t.text;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(x, y1);
  ctx.lineTo(x, y3);
  ctx.stroke();
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(x - SUMMARY_TICK, yM);
  ctx.lineTo(x + SUMMARY_TICK, yM);
  ctx.stroke();
  return { x, yMedian: yM, yQ1: y1, yQ3: y3 };
}

/**
 * The column dot plot: one dot per segment, a column per series.
 *
 * Every segment is drawn, outliers included, so the axis runs to the largest
 * value rather than to a percentile. The canvas carries the count of dots it
 * drew per series in `data-growth-marks` and `data-shrink-marks`, which the
 * gates compare with the result file.
 */
function drawDots(canvas, cssW, cssH, columns, shown) {
  let top = 0;
  for (const c of columns) for (const pt of c.pts) if (pt.v > top) top = pt.v;
  top = top > 0 ? top * 1.06 : 1;
  const plot = beginPlot(canvas, {
    cssW, cssH, x0: 0, x1: columns.length, y0: 0, y1: top, pad: DOT_PAD,
  });
  drawFrame(plot, { yLabel: 'rate (µm/min)', yTicks: 5, xCategories: columns.map((c) => c.name) });
  const ctx = plot.ctx;
  const colW = plot.plotW / columns.length;
  // Room on the right of each column for the quartile line and median tick.
  const half = Math.max(6, Math.min(colW * 0.34, 76, colW / 2 - 2 * SUMMARY_TICK - 8));
  const drawn = [];
  columns.forEach((c, ci) => {
    const cx = plot.X(ci + 0.5);
    const crowd = crowding(c.values, top);
    const style = dotStyle(c.pts.length);
    ctx.globalAlpha = c.hollow ? Math.min(1, style.alpha + 0.15) : style.alpha;
    ctx.lineWidth = 1.25;
    for (const pt of c.pts) {
      const u = jitter01(pt.i) * 2 - 1;
      const spread = c.pts.length < 8 ? 0.5 : 0.15 + 0.85 * crowd(pt.v);
      const x = cx + u * half * spread;
      const y = plot.Y(pt.v);
      ctx.beginPath();
      ctx.arc(x, y, c.hollow ? Math.max(1.6, style.r - 0.6) : style.r, 0, Math.PI * 2);
      if (c.hollow) {
        ctx.strokeStyle = c.color;
        ctx.stroke();
      } else {
        ctx.fillStyle = c.color;
        ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
    canvas.setAttribute('data-' + c.name + '-marks', String(c.pts.length));
    const col = { name: c.name, cx, half };
    if (shown && c.values.length) {
      Object.assign(col, medianAndQuartiles(plot, cx + half + SUMMARY_TICK + 6, c.values));
    }
    drawn.push(col);
  });
  // For the gates: whether a median line and quartile whiskers were drawn,
  // and where each column's dots and summary marks are, in CSS px.
  canvas.setAttribute('data-summary-marks', shown ? 'drawn' : 'none');
  canvas.setAttribute('data-columns', JSON.stringify(drawn.map((col) => {
    const out = {};
    for (const [k, v] of Object.entries(col)) out[k] = typeof v === 'number' ? Math.round(v * 10) / 10 : v;
    return out;
  })));
  canvas.setAttribute('data-y-label', 'rate (µm/min)');
}

/** `110 segments · median 14.2 · IQR 11.4–17.5 µm/min`, or the status word. */
function rateText(sorted, shown, word) {
  const n = sorted.length;
  const head = fmtInt(n) + (n === 1 ? ' segment' : ' segments');
  if (!shown) return head + ' · median ' + word;
  if (n < 2) return head + ' · ' + fmtSig(sorted[0], 3) + ' µm/min';
  return head + ' · median ' + fmtSig(median(sorted), 3) + ' · IQR '
    + fmtSig(quantile(sorted, 0.25), 3) + '–' + fmtSig(quantile(sorted, 0.75), 3) + ' µm/min';
}

/** `N tracks · median X`, or the status word in place of X. */
function trackText(sorted, word) {
  const n = sorted.length;
  return fmtInt(n) + (n === 1 ? ' track' : ' tracks') + ' · median ' + (word || fmtSig(median(sorted), 3));
}

function panel(title, caption, ariaText) {
  const canvas = el('canvas', { class: 'plot', role: 'img', 'aria-label': title + ': ' + ariaText });
  const wrap = el('div', { class: 'sec plot-sec' }, [
    el('h2', { text: title }),
    el('div', { class: 'plot-wrap' }, [canvas]),
    typeof caption === 'string' ? el('div', { class: 'plot-cap', text: caption }) : caption,
  ]);
  return { wrap, canvas };
}

function swatch(color, hollow, round) {
  const sw = el('span', { class: 'sw' + (hollow ? ' hollow' : '') + (round ? ' dot' : '') });
  if (hollow) sw.style.borderColor = color;
  else sw.style.background = color;
  if (round) sw.style.borderRadius = '50%';
  return sw;
}

/**
 * Legend row: the mark as it is actually drawn, then the series and its numbers.
 *
 * `outline` renders the swatch hollow, matching `barOutline`, so the key is
 * readable without relying on the reader telling green from vermillion;
 * `round` draws it as a dot, for the dot plot.
 */
function seriesKey(entries) {
  const wrap = el('div', { class: 'plot-key' });
  for (const entry of entries) {
    wrap.appendChild(el('div', { class: 'plot-key-row' }, [
      swatch(entry.color, entry.outline, entry.round),
      el('span', { class: 'plot-key-name', text: entry.name }),
      el('span', { class: 'plot-key-val', text: entry.value }),
    ]));
  }
  return wrap;
}

/** A one-line key, `■ growth  □ shrink · tail`, for a plot whose numbers are
 *  in the caption above it. */
function inlineKey(entries, tail) {
  const line = el('div', { class: 'plot-cap plot-inline-key' });
  for (const entry of entries) {
    line.appendChild(swatch(entry.color, entry.outline));
    line.appendChild(el('span', { text: entry.name }));
  }
  if (tail) line.appendChild(el('span', { text: '· ' + tail }));
  return line;
}

function widthOf(node) {
  return Math.max(150, (node && node.clientWidth) || 300);
}

function buildPlotSnapshot(container, model) {
  const t = () => theme();
  const speeds = [];
  const pathSpeeds = [];
  const endpointSpeeds = [];
  const lengths = [];
  // Each dot remembers its segment's position in the result, which seeds its
  // jitter.
  const growthPts = [];
  const shrinkPts = [];
  let segIndex = 0;

  for (const tr of model.tracks) {
    const segs = Array.isArray(tr.segments) ? tr.segments : [];
    // The result contract's top-level scientific scope is non-rejected. Rejected
    // proposals stay in the audit table and overlay, but must not enter a
    // distribution that looks like the accepted population.
    if (tr.status === 'rejected') {
      segIndex += segs.length;
      continue;
    }
    if (isNum(tr.stats.display_mean_speed)) {
      speeds.push(tr.stats.display_mean_speed);
      // With incomplete calibration the canonical physical speed is withheld,
      // but the viewer still exposes an honest px/frame, px/min or µm/frame
      // endpoint fallback for orientation. `deriveMissingStats` cannot mark
      // that fallback with the physical key `mean_speed_um_min` because the
      // key must remain unavailable in the model. Treat every incomplete-
      // calibration display speed as endpoint-derived here; otherwise this
      // panel labels the fallback as a measured path speed while the table
      // correctly marks it as derived.
      if (!model.calib.physical || tr.stats.derived.includes('mean_speed_um_min')) {
        endpointSpeeds.push(tr.stats.display_mean_speed);
      } else {
        pathSpeeds.push(tr.stats.display_mean_speed);
      }
    }
    lengths.push(tr.n);
    if (!model.calib.physical) {
      segIndex += segs.length;
      continue;
    }
    for (const s of segs) {
      const i = segIndex++;
      if (!isNum(s.speedUmMin)) continue;
      // The dots are the rate's segments, the ones Python flagged.
      if (s.kind === 'growth' && s.countsForRate === false) continue;
      if (s.kind === 'growth') growthPts.push({ v: Math.abs(s.speedUmMin), i });
      else if (model.cometMode === false && s.kind === 'shrink') {
        shrinkPts.push({ v: Math.abs(s.speedUmMin), i });
      }
    }
  }
  const byValue = (a, b) => a - b;
  const growth = growthPts.map((p) => p.v).sort(byValue);
  const shrink = shrinkPts.map((p) => p.v).sort(byValue);
  speeds.sort(byValue);
  pathSpeeds.sort(byValue);
  endpointSpeeds.sort(byValue);
  lengths.sort(byValue);

  const panels = [];
  clear(container);

  if (!lengths.length) {
    container.appendChild(el('div', {
      class: 'empty',
      text: model.tracks.length ? 'Every track is rejected: nothing to plot.' : 'No tracks to plot.',
    }));
    return { render() {} };
  }

  const grid = el('div', { class: 'plots-grid' });
  container.appendChild(grid);

  // The fitted growth rate first: it is the number the analysis exists to
  // produce, and path speed is the one the documentation says not to quote.
  // A growth rate the trust record does not show keeps its dots and bars,
  // because their shape is often why it was withheld, but no median, no
  // quartile and no median line.
  // After a geometry edit the edited tracks have no phases, so the dots that
  // remain are not the population: their median waits for Python.
  const scope = rateScope(model);
  const pending = scope === 'stale' && quantityShown(model, 'growth');
  const growthShown = quantityShown(model, 'growth') && !pending;
  const word = pending ? PENDING_WORD : hiddenWord(model, 'growth') || 'not shown';
  // After verdict edits the dots are the segments of the tracks still
  // shown, so their median is the page's own, not the result's.
  const edits = scope === 'curated' ? ' · after your edits' : '';
  if (growth.length || shrink.length) {
    const columns = [];
    if (growth.length) {
      columns.push({ name: 'growth', pts: growthPts, values: growth, color: segmentColor('growth'), hollow: false });
    }
    if (shrink.length) {
      columns.push({ name: 'shrink', pts: shrinkPts, values: shrink, color: segmentColor('shrink'), hollow: true });
    }
    const title = !shrink.length ? 'Growth rate' : growth.length ? 'Growth and shrink rates' : 'Shrink rate';
    let caption;
    let aria;
    if (columns.length === 1) {
      caption = rateText(columns[0].values, growthShown, word) + edits;
      aria = 'one dot per segment, ' + caption;
    } else {
      const g = rateText(growth, growthShown, word) + edits;
      const s = rateText(shrink, growthShown, word);
      caption = seriesKey([
        { name: 'growth', color: segmentColor('growth'), outline: false, round: true, value: g },
        { name: 'shrink', color: segmentColor('shrink'), outline: true, round: true, value: s },
      ]);
      aria = 'one dot per segment; growth ' + g + '; shrink ' + s;
    }
    const pDots = panel(title, caption, aria);
    pDots.canvas.setAttribute('data-plot', 'rate-dots');
    panels.push({
      ...pDots,
      draw(p, plotH) {
        drawDots(p.canvas, widthOf(p.canvas.parentNode), plotH, columns, growthShown);
      },
    });

    const all = growth.concat(shrink).sort(byValue);
    const hi = quantile(all, 0.99) * 1.05 || 1;
    const nBins = binsFor(all, 0, hi);
    // Rates past the axis end get their own bar, labelled, not the last bin.
    const nOver = all.filter((v) => v > hi).length;
    // The bin width follows from the quartiles, so a hidden rate does not
    // print it either.
    const tail = growthShown
      ? 'bins of ' + fmtSig(hi / nBins, 3) + ' µm/min'
        + (nOver ? ' · ' + fmtInt(nOver) + ' above ' + fmtSig(hi, 3) + ' at right' : '')
      : 'median ' + word;
    const histCap = shrink.length
      ? inlineKey([
        { name: 'growth', color: segmentColor('growth'), outline: false },
        { name: 'shrink', color: segmentColor('shrink'), outline: true },
      ], tail)
      : tail;
    const pHist = panel(shrink.length ? 'Rate histogram' : 'Growth rate histogram', histCap,
      'segments per bin, ' + tail);
    pHist.canvas.setAttribute('data-plot', 'rate-histogram');
    panels.push({
      ...pHist,
      draw(p, plotH) {
        const hg = histogram(growth, nBins, 0, hi);
        const hs = histogram(shrink, nBins, 0, hi);
        const over = hg.over + hs.over;
        const top = Math.max(hg.max, hs.max, hg.over, hs.over);
        const plot = beginPlot(p.canvas, {
          cssW: widthOf(p.canvas.parentNode), cssH: plotH,
          x0: 0, x1: axisEnd(hi, hg.width, over), y0: 0, y1: Math.max(1, top * 1.12),
          pad: PLOT_PAD,
        });
        drawFrame(plot, { xLabel: 'µm/min', yLabel: 'segments', xTicks: 5, yTicks: 4, xTickMax: hi });
        if (growth.length) bar(plot, hg, segmentColor('growth'), 0.8);
        if (shrink.length) barOutline(plot, hs, segmentColor('shrink'));
        if (over) {
          overflowBar(plot, hg, segmentColor('growth'), false);
          overflowBar(plot, hs, segmentColor('shrink'), true);
          overflowLabel(plot, hg, Math.max(hg.over, hs.over));
        }
        // For the gates: the axis end, and the count drawn in the last bin
        // and in the overflow bar.
        p.canvas.setAttribute('data-axis-end', String(hi));
        p.canvas.setAttribute('data-last-bin', String(hg.counts[nBins - 1] + hs.counts[nBins - 1]));
        p.canvas.setAttribute('data-overflow', String(over));
      },
    });
  }

  const unit = model.calib.speedUnit;
  // Beside a withheld rate the speed bars stay and every median goes. After a
  // geometry edit the edited tracks' speeds are endpoint estimates.
  const speedShown = pathSpeedSummaryShown(model) && scope !== 'stale';
  const speedWord = speedShown ? ''
    : scope === 'stale' && pathSpeedSummaryShown(model) ? PENDING_WORD : hiddenWord(model, 'growth') || 'not shown';
  const trackLine = (values) => trackText(values, speedWord) + (speedShown ? ' ' + unit : '');
  let speedTitle;
  let speedCaption;
  let speedAria;
  if (pathSpeeds.length && endpointSpeeds.length) {
    speedTitle = 'Path and endpoint speed';
    const a = trackLine(pathSpeeds);
    const b = trackLine(endpointSpeeds);
    speedCaption = seriesKey([
      { name: 'path speed', color: SPEED_COLOR, outline: false, value: a },
      { name: 'from endpoints', color: NEUTRAL_COLOR, outline: true, value: b },
    ]);
    speedAria = 'path speed ' + a + '; from endpoints ' + b;
  } else if (endpointSpeeds.length) {
    speedTitle = 'Endpoint displacement speed';
    speedCaption = trackLine(endpointSpeeds);
    speedAria = speedCaption;
  } else {
    speedTitle = 'Path speed';
    speedCaption = trackLine(pathSpeeds);
    speedAria = speedCaption;
  }
  const pathSpeedReport = model.pathSpeedReport;
  let reportTitle = null;
  if (pathSpeedReport && speedShown) {
    const left = pathSpeedReport.excluded;
    let reportText;
    if (!isNum(pathSpeedReport.reportableMedian)) reportText = 'no reportable median';
    else if (!(left > 0)) reportText = 'no track left out';
    else {
      reportText = fmtSig(pathSpeedReport.reportableMedian, 3) + ' without ' + left
        + (left === 1 ? ' zigzagging track' : ' zigzagging tracks');
    }
    reportTitle = 'Zigzagging tracks are left out of the reported median.';
    if (typeof speedCaption === 'string') speedCaption += ' · ' + reportText;
    else speedCaption.appendChild(el('div', { class: 'plot-cap', text: reportText }));
    speedAria += ' · ' + reportText;
  }
  const pSpeed = panel(speedTitle, speedCaption, speedAria);
  if (reportTitle) pSpeed.wrap.lastChild.title = reportTitle;
  panels.push({
    ...pSpeed,
    draw(p, plotH) {
      const hi = quantile(speeds, 0.99);
      const top = hi > 0 ? hi * 1.05 : 1;
      const nBins = binsFor(speeds, 0, top);
      const hp = histogram(pathSpeeds, nBins, 0, top);
      const he = histogram(endpointSpeeds, nBins, 0, top);
      const over = hp.over + he.over;
      const plot = beginPlot(p.canvas, {
        cssW: widthOf(p.canvas.parentNode), cssH: plotH,
        x0: 0, x1: axisEnd(top, hp.width, over), y0: 0,
        y1: Math.max(1, Math.max(hp.max, he.max, hp.over, he.over) * 1.12),
        pad: PLOT_PAD,
      });
      drawFrame(plot, { xLabel: unit, yLabel: 'tracks', xTicks: 5, yTicks: 4, xTickMax: top });
      if (pathSpeeds.length) bar(plot, hp, SPEED_COLOR);
      if (endpointSpeeds.length) barOutline(plot, he, NEUTRAL_COLOR);
      if (over) {
        overflowBar(plot, hp, SPEED_COLOR, false);
        overflowBar(plot, he, NEUTRAL_COLOR, true);
        overflowLabel(plot, hp, Math.max(hp.over, he.over));
      }
      p.canvas.setAttribute('data-axis-end', String(top));
      p.canvas.setAttribute('data-overflow', String(over));
      if (speedShown && (!pathSpeeds.length || !endpointSpeeds.length)) {
        marker(plot, median(speeds), t().text, 'median');
      }
    },
  });

  const lengthCaption = fmtInt(lengths.length) + ' tracks · median ' + fmt(median(lengths), 0) + ' frames';
  const pLen = panel('Track length', lengthCaption, lengthCaption);
  panels.push({
    ...pLen,
    draw(p, plotH) {
      const hi = Math.max(2, lengths[lengths.length - 1]);
      const nBins = Math.min(30, Math.max(4, hi));
      const h = histogram(lengths, nBins, 0, hi + 1);
      const plot = beginPlot(p.canvas, {
        cssW: widthOf(p.canvas.parentNode), cssH: plotH,
        x0: 0, x1: hi + 1, y0: 0, y1: Math.max(1, h.max * 1.12),
        pad: PLOT_PAD,
      });
      drawFrame(plot, { xLabel: 'frames', yLabel: 'tracks', xTicks: 5, yTicks: 4 });
      bar(plot, h, NEUTRAL_COLOR);
      const minLen = model.summary.min_track_length_frames;
      // The length filter is a QC threshold, so it is marked in the warning
      // colour the QC flags use.
      if (isNum(minLen) && minLen > 1) marker(plot, minLen, t().warn, 'min ' + minLen);
    },
  });

  for (const p of panels) grid.appendChild(p.wrap);

  /** Columns the grid laid out: one in the side panel, two once expanded. */
  function columnCount() {
    const tpl = getComputedStyle(grid).gridTemplateColumns || '';
    return Math.max(1, tpl.split(' ').filter((s) => s && s !== 'none').length);
  }

  /**
   * The plot height that shows the first two rows of charts whole in the
   * pane; the rest scroll in below.
   *
   * Everything around a canvas — heading, caption or key, section padding — is
   * measured rather than assumed, because the panels do not all carry the same
   * furniture: a row takes the furniture of its tallest panel. Returns the
   * floor while the Plots tab is hidden, where the pane measures zero;
   * `render(true)` runs again the moment the tab is shown.
   */
  function fitHeight() {
    const avail = container.clientHeight || 0;
    if (!(avail > 0)) return PLOT_H_MIN;
    const cols = columnCount();
    const rows = Math.min(2, Math.ceil(panels.length / cols));
    let chrome = 0;
    for (let r = 0; r < rows; r++) {
      let row = 0;
      for (const p of panels.slice(r * cols, (r + 1) * cols)) {
        row = Math.max(row, p.wrap.offsetHeight - p.canvas.offsetHeight);
      }
      chrome += row;
    }
    if (!(chrome > 0)) return PLOT_H_MIN;
    // Two px for the grid's pulled-up first rule and rounding.
    return clamp(Math.floor((avail - chrome - 2) / rows), PLOT_H_MIN, PLOT_H_MAX);
  }

  let plotH = PLOT_H_MIN;
  let lastWidth = 0;
  let lastHeight = 0;
  function render(force) {
    const w = widthOf(container);
    const h = container.clientHeight || 0;
    if (!force && w === lastWidth && h === lastHeight) return;
    lastWidth = w;
    lastHeight = h;
    for (const p of panels) p.draw(p, plotH);
    // Second pass only when the fit moved: the first one is what gives the
    // canvases a height to measure the surrounding furniture against.
    const next = fitHeight();
    if (next !== plotH) {
      plotH = next;
      for (const p of panels) p.draw(p, plotH);
    }
  }

  return { render };
}

/**
 * Live plot controller. A curation commit replaces `model.tracks` wholesale;
 * rebuilding is therefore a data operation, not merely a canvas repaint.
 */
export function createPlots(container, model) {
  let snapshot = buildPlotSnapshot(container, model);
  return {
    render(force) { snapshot.render(force); },
    rebuild() {
      snapshot = buildPlotSnapshot(container, model);
      snapshot.render(true);
    },
  };
}

/**
 * Percent-time-in-state bar.
 *
 * When a state is `null` — not measurable, as shrink is from comet data — the
 * parts do not sum to 100. The shortfall is drawn as an explicit hatched
 * remainder rather than left as an unlabelled gap, because a gap in a stacked
 * bar reads as "zero" and this is "unknown". Returns `{node, unaccounted}`.
 */
export function percentTimeParts(percent) {
  const values = [];
  let total = 0;
  for (const kind of ['growth', 'pause', 'shrink']) {
    const raw = percent ? percent[kind] : null;
    const v = raw === null || raw === undefined
      ? 0
      : (typeof raw === 'number' && Number.isFinite(raw) ? raw : NaN);
    if (!isNum(v) || v < 0 || v > 100) return null;
    values.push([kind, v]);
    total += v;
  }
  // A small overrun can arise from independently rounded percentages. Larger
  // totals are malformed scientific input, not a bar to squeeze or truncate.
  if (total > 100.5) return null;
  return { values, total };
}

export function percentTimeBar(percent) {
  const wrap = el('div', {
    class: 'ptbar',
    role: 'img',
    'aria-label': 'Percent of time in growth, pause and shrink',
  });
  const parts = percentTimeParts(percent);
  if (!parts) return null;
  const total = parts.total;
  let any = false;
  for (const [kind, v] of parts.values) {
    if (v <= 0) continue;
    any = true;
    const seg = el('span', { title: kind + ': ' + fmt(v, 1) + '%' });
    seg.style.width = v + '%';
    seg.style.background = segmentColor(kind);
    wrap.appendChild(seg);
  }
  if (!any) return null;

  const unaccounted = 100 - total;
  if (unaccounted > 0.5) {
    const rest = el('span', {
      class: 'ptbar-rest',
      title: fmt(unaccounted, 1) + '% not measurable from this data',
    });
    rest.style.width = unaccounted + '%';
    wrap.appendChild(rest);
  }
  return { node: wrap, unaccounted: unaccounted > 0.5 ? unaccounted : 0 };
}

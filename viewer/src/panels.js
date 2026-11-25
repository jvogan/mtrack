// The side-panel content: run summary, QC flags, and the selected-track report.

import { DERIVED_MARK, el, clear, fmt, fmtInt, fmtSig, isNum, median, num, quantile } from './util.js';
import { percentTimeBar } from './plots.js';
import { segmentColor } from './colors.js';
import { endingRateUnit } from './events.js';
import { STATUS_REJECTED, STATUS_VERIFIED } from './curate.js';
import { reviewMark } from './table.js';
import { PENDING_WORD, calibrationBlocked, flagOpening, groupFlags, growthChecksButton, hiddenWord, lineAfterStatus, pathSpeedSummaryShown, quantityShown, rateScope, segmentRates, shownRateBlock, trustEntry, trustUnreadable } from './result.js';

const COMET_FLAG = 'segments_from_comets';
const NOISE_FLAG = 'noise_dominated_tracking';

function segmentDisplayName(segment, cometMode) {
  if (cometMode === false) return segment.kind;
  if (cometMode === true) {
    if (segment.kind === 'growth') return 'growth';
    if (segment.kind === 'shrink' || segment.backward) return 'backward comet';
    return 'slow/ambiguous comet';
  }
  if (segment.kind === 'growth') return 'forward segment';
  if (segment.kind === 'shrink' || segment.backward) return 'backward segment';
  return 'slow/ambiguous segment';
}

function kvRow(list, label, value, unit, strong, flag) {
  const dt = el('dt', { text: label });
  const dd = el('dd', {}, [
    el('span', { text: value }),
    unit ? el('span', { class: 'u', text: unit }) : null,
    flag ? el('span', { class: 'dv', text: flag }) : null,
  ]);
  if (strong) { dt.classList.add('k-strong'); dd.classList.add('v-strong'); }
  list.appendChild(dt);
  list.appendChild(dd);
  return { dt, dd };
}

function section(title, children, cls) {
  return el('div', { class: 'sec' + (cls ? ' ' + cls : '') },
    [el('h2', { text: title })].concat(children));
}

/**
 * A rate block from `summary`.
 *
 * The contract leads with `median`, `iqr` and `mad`, and so does this panel.
 * Against ground truth the mean of a rate distribution carries ~61 % error
 * where the median carries ~5 %: a handful of mislinked tracks contribute
 * enormous spurious velocities and the mean has no defence against them. The
 * mean and sd are still shown, subordinate, because they are what older
 * documents carry and what reviewers ask for — but never as `median ± sd`,
 * which pairs a robust centre with a non-robust spread.
 *
 * Accepts the older `{mean, sd, median, n}` shape too; `null` means "not
 * measurable", which is a different statement from zero and renders as nothing.
 */
function rateBlock(stat) {
  if (!stat || typeof stat !== 'object') return null;
  const iqr = Array.isArray(stat.iqr) && stat.iqr.length >= 2
    ? [num(stat.iqr[0], NaN), num(stat.iqr[1], NaN)]
    : null;
  const block = {
    median: num(stat.median, NaN),
    iqr: iqr && isNum(iqr[0]) && isNum(iqr[1]) ? iqr : null,
    mad: num(stat.mad, NaN),
    mean: num(stat.mean, NaN),
    sd: num(stat.sd, NaN),
    n: num(stat.n, NaN),
    nTracks: num(stat.n_tracks_contributing, NaN),
  };
  return isNum(block.median) || isNum(block.mean) ? block : null;
}

/**
 * A point frequency or the contract's two operational estimates. The v1 field
 * names are `upper` and `lower`, but they do not guarantee bounds. A bare
 * number from an older document still renders.
 */
function freqBracket(value) {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? { point: value, upper: NaN, lower: NaN } : null;
  }
  if (!value || typeof value !== 'object') return null;
  const out = {
    upper: num(value.unexplained_termination_rate ?? value.upper, NaN),
    lower: num(value.backgap_linked_reappearance_rate ?? value.lower, NaN),
    point: num(value.point, NaN),
    exclBorder: num(value.excluding_border_terminations, NaN),
    calibration: num(value.calibration_ratio, NaN),
    convention: typeof value.convention === 'string' ? value.convention : '',
  };
  return isNum(out.upper) || isNum(out.lower) || isNum(out.point) ? out : null;
}

const KINDS = ['growth', 'pause', 'shrink'];

/**
 * The 3x3 transition-count matrix. Strictly more informative than any pair of
 * frequencies — both the strict (growth↔shrink) and permissive
 * (growth-or-pause → shrink) conventions are recoverable from it — so it is
 * worth the twenty lines. Rows are the FROM state.
 */
function transitionTable(counts) {
  let total = 0;
  const cell = (from, to) => {
    const row = counts[from];
    const v = row && typeof row === 'object' ? num(row[to], NaN) : NaN;
    if (isNum(v)) total += v;
    return v;
  };
  const values = KINDS.map((from) => KINDS.map((to) => cell(from, to)));
  if (!total) return null;

  // Phase names in ink beside a swatch of the phase colour: the colour keys the
  // ribbon and the bars, and text in a data colour is not reliably readable.
  const phaseHead = (kind) => {
    const sw = el('span', { class: 'sw' });
    sw.style.background = segmentColor(kind);
    return el('span', { class: 'xtab-h' }, [sw, el('span', { text: kind })]);
  };
  const wrap = el('div', { class: 'xtab' });
  wrap.appendChild(el('div', { class: 'xtab-ttl', text: 'Transitions, from row to column' }));
  const grid = el('div', { class: 'xtab-grid' });
  grid.appendChild(el('span', {}));
  for (const to of KINDS) grid.appendChild(phaseHead(to));
  for (let i = 0; i < KINDS.length; i++) {
    grid.appendChild(phaseHead(KINDS[i]));
    for (let j = 0; j < KINDS.length; j++) {
      const v = values[i][j];
      grid.appendChild(el('span', {
        class: 'xtab-v' + (i === j ? ' xtab-diag' : ''),
        text: isNum(v) ? fmtInt(v) : '—',
      }));
    }
  }
  wrap.appendChild(grid);
  return wrap;
}

/* ── Stats tab ─────────────────────────────────────────────────────── */

/**
 * The name of a count of `n` tracks taken from the table: "analysed tracks"
 * only when it is the result's recorded analysed count, so the header, the
 * Stats table and the Run section never give that name to two numbers.
 * A hand-built result can store tracks the length filter dropped, and
 * rejecting a track takes it out of every rate.
 */
export function tableTrackName(model, n, otherwise) {
  const analysed = model.summary ? num(model.summary.n_tracks_analysed, NaN) : NaN;
  return isNum(analysed) && n === analysed ? 'analysed tracks' : otherwise;
}

/** The statistics rows of the descriptive table, GraphPad's order. */
const STAT_ROWS = [
  { key: 'n', label: 'n', title: 'Values counted: growth segments, or tracks.' },
  { key: 'median', label: 'Median', title: 'Middle value.' },
  { key: 'q25', label: '25%', title: 'Lower quartile.' },
  { key: 'q75', label: '75%', title: 'Upper quartile.' },
  { key: 'mean', label: 'Mean', title: 'Average; outliers pull it, so prefer the median.' },
  { key: 'sd', label: 'SD', title: 'Spread of segments, not the error of the mean.' },
  { key: 'min', label: 'Min', title: 'Smallest value.' },
  { key: 'max', label: 'Max', title: 'Largest value.' },
];

/** n, median, quartiles, mean, sample SD, min and max of finite values. */
function describe(values) {
  const v = values.filter(isNum).sort((a, b) => a - b);
  const out = { n: v.length, median: NaN, q25: NaN, q75: NaN, mean: NaN, sd: NaN, min: NaN, max: NaN };
  if (!v.length) return out;
  out.median = median(v);
  out.q25 = quantile(v, 0.25);
  out.q75 = quantile(v, 0.75);
  out.mean = v.reduce((a, b) => a + b, 0) / v.length;
  out.sd = v.length > 1
    ? Math.sqrt(v.reduce((a, b) => a + (b - out.mean) ** 2, 0) / (v.length - 1)) : NaN;
  out.min = v[0];
  out.max = v[v.length - 1];
  return out;
}

/**
 * The columns of the descriptive table. Growth and shrink: n, median,
 * quartiles, mean and SD as stored in `summary`, or computed here from the
 * surviving segments once verdicts change them (`shownRateBlock`); min and
 * max from those same segments. Path speed, duration and displacement: the
 * tracks in scope. A column the page may not print keeps its header and its
 * status word.
 */
function statColumns(model) {
  const cols = [];
  const growthShown = quantityShown(model, 'growth');
  const pending = rateScope(model) === 'stale';
  const stored = (key, kind, name, title) => {
    const block = rateBlock(shownRateBlock(model, key, kind));
    const segs = segmentRates(model, kind);
    const ok = growthShown && model.calib.physical && !!block;
    const stats = ok ? {
      n: block.n, median: block.median, q25: block.iqr ? block.iqr[0] : NaN,
      q75: block.iqr ? block.iqr[1] : NaN, mean: block.mean, sd: block.sd,
      min: segs.length ? Math.min(...segs) : NaN, max: segs.length ? Math.max(...segs) : NaN,
    } : null;
    const status = !growthShown ? hiddenWord(model, 'growth')
      : !model.calib.physical ? 'not calibrated' : pending ? PENDING_WORD : !block ? 'not measured' : '';
    cols.push({ key, name, title, unit: 'µm/min', nUnit: 'segments', stats, status });
  };
  stored('growth_rate_um_min', 'growth', 'Growth rate', 'Straight-line fits to growth segments.');
  if (model.cometMode === false) {
    stored('shrink_rate_um_min', 'shrink', 'Shrink rate', 'Straight-line fits to shrink segments.');
  }
  const scoped = model.tracks.filter((t) => t.status !== STATUS_REJECTED);
  const excluded = model.pathSpeedReport ? model.pathSpeedReport.excludedIds : new Set();
  const lengthUnit = model.calib.hasSpatial ? 'µm' : 'px';
  // An edited track's speed is an endpoint estimate, not a path speed.
  const speedShown = pathSpeedSummaryShown(model) && !pending;
  cols.push({
    key: 'path_speed', name: 'Path speed', title: 'Track length ÷ duration; reads above growth rate.',
    // Only a path-speed report names the zigzag tracks it leaves out.
    unit: model.calib.speedUnit,
    nUnit: model.pathSpeedReport ? 'non-zigzag tracks' : tableTrackName(model, scoped.length, 'tracks not rejected'),
    status: speedShown ? '' : pending && pathSpeedSummaryShown(model) ? PENDING_WORD : hiddenWord(model, 'growth'),
    stats: speedShown
      ? describe(scoped.filter((t) => !excluded.has(t.id)).map((t) => t.stats.display_mean_speed))
      : null,
  });
  cols.push({
    key: 'duration', name: 'Duration', title: 'Time from first to last point.',
    unit: model.calib.timeUnit, nUnit: tableTrackName(model, scoped.length, 'tracks not rejected'), status: '',
    stats: describe(scoped.map((t) => t.stats.display_duration)),
  });
  cols.push({
    key: 'displacement', name: 'Displacement', title: 'Start-to-end distance.',
    unit: lengthUnit, nUnit: tableTrackName(model, scoped.length, 'tracks not rejected'), status: '',
    stats: describe(scoped.map((t) => t.stats.display_displacement)),
  });
  return cols;
}

/** The descriptive table as tab-separated text, full precision, hidden cells empty. */
export function statsTableText(model) {
  const cols = statColumns(model);
  const lines = [['statistic'].concat(cols.map((c) => c.name.toLowerCase() + ' (' + c.unit + ')')).join('\t')];
  for (const row of STAT_ROWS) {
    lines.push([row.label].concat(cols.map((c) => {
      const v = c.stats ? c.stats[row.key] : NaN;
      return isNum(v) ? String(v) : '';
    })).join('\t'));
  }
  return lines.join('\n') + '\n';
}

/** One growth-segment rate per line under a header; null when the rate is not shown. */
export function growthRatesText(model) {
  if (!quantityShown(model, 'growth') || !model.calib.physical) return null;
  if (rateScope(model) === 'stale') return null;
  const rates = segmentRates(model, 'growth');
  return ['growth rate (µm/min)'].concat(rates.map((v) => String(v))).join('\n') + '\n';
}

/** A copy button: the clipboard when it works, else a selectable box. */
function copyButton(label, getText, box) {
  const btn = el('button', { class: 'btn copy-btn', type: 'button', text: label });
  let timer = 0;
  btn.addEventListener('click', async () => {
    const text = getText();
    if (text === null) return;
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch { copied = false; }
    if (copied) {
      box.hidden = true;
      btn.textContent = 'Copied';
      clearTimeout(timer);
      timer = setTimeout(() => { btn.textContent = label; }, 2000);
      return;
    }
    const area = box.querySelector('textarea');
    area.value = text;
    box.querySelector('.copy-ttl').textContent = label + ': press ⌘C or Ctrl+C';
    box.hidden = false;
    area.focus();
    area.select();
  });
  return btn;
}

function chip(text, level) {
  return el('span', { class: 'badge-pill st-chip' + (level ? ' ' + level : ''), text });
}

function statusLevel(word) {
  return word === 'withheld' ? 'bad' : 'warn';
}

function renderStatsTable(root, model, hooks) {
  const cols = statColumns(model);
  const table = el('table', { class: 'dstat' });
  table.appendChild(el('caption', { class: 'sr-only', text: 'Descriptive statistics' }));
  const head = el('tr', {}, [el('td', {})]);
  for (const c of cols) {
    const th = el('th', { scope: 'col', title: c.title }, [el('span', { class: 'st-name', text: c.name })]);
    if (c.status) th.appendChild(chip(c.status, statusLevel(c.status)));
    head.appendChild(th);
  }
  const unitRow = el('tr', { class: 'st-unit' }, [el('th', { scope: 'row', text: 'unit', title: 'Unit of every value in the column.' })]);
  for (const c of cols) unitRow.appendChild(el('td', { text: c.unit }));
  const body = el('tbody', {}, [unitRow]);
  for (const row of STAT_ROWS) {
    const tr = el('tr', { 'data-stat': row.key }, [el('th', { scope: 'row', text: row.label, title: row.title })]);
    for (const c of cols) {
      const v = c.stats ? c.stats[row.key] : NaN;
      let text = '—';
      if (isNum(v)) {
        text = row.key === 'n' ? fmtInt(v) + ' ' + (v === 1 ? c.nUnit.replace(/tracks|segments/, (w) => w.slice(0, -1)) : c.nUnit) : fmtSig(v, 3);
      }
      tr.appendChild(el('td', { 'data-col': c.key, text }));
    }
    body.appendChild(tr);
  }
  table.appendChild(el('thead', {}, [head]));
  table.appendChild(body);
  const children = [];
  const growth = trustEntry(model, 'growth');
  if (growth && growth.status === 'withheld') {
    const cause = flagOpening(growth.blocking[0].reason).split('; ')[0].replace(/\.?$/, '.');
    const status = pathSpeedSummaryShown(model)
      ? 'Growth rate is withheld for this run.'
      : 'Growth rate and summary path speed are withheld for this run.';
    children.push(el('p', { class: 'st-foot st-withheld' }, [
      el('strong', { text: status }), ' ' + cause + ' ', growthChecksButton(hooks),
    ]));
  }
  children.push(el('div', { class: 'st-scroll' }, [table]));
  const report = model.pathSpeedReport;
  const scope = rateScope(model);
  if (scope === 'curated') {
    children.push(el('p', { class: 'st-foot st-scope', text: 'Rates from the tracks you kept, computed here.' }));
  } else if (scope === 'stale') {
    children.push(el('p', { class: 'st-foot st-scope', text: 'Edited tracks have no phases until the assistant recomputes them with your edits (Results: Copy request).' }));
  }
  if (calibrationBlocked(model)) {
    children.push(el('p', { class: 'st-foot', text: 'A check rejects the calibration: speeds in ' + model.calib.speedUnit + '.' }));
  } else if (!model.calib.physical) {
    children.push(el('p', { class: 'st-foot', text: 'Calibration incomplete: physical rates withheld.' }));
  } else if (report && report.excluded && pathSpeedSummaryShown(model) && scope !== 'stale') {
    children.push(el('p', {
      class: 'st-foot',
      text: 'Path speed leaves out ' + report.excluded + ' zigzag ' + (report.excluded === 1 ? 'track' : 'tracks')
        + (isNum(report.rawMedian) ? '; median of all ' + fmtSig(report.rawMedian, 3) + ' ' + model.calib.speedUnit : '') + '.',
    }));
  }
  root.appendChild(el('div', { class: 'sec sec-desc' }, children));
}

/** One row of the Events table. */
function evRow(tbody, label, title, cells, unit) {
  const tr = el('tr', {}, [el('th', { scope: 'row', text: label, title })]);
  for (const c of cells) tr.appendChild(c);
  if (unit !== undefined) tr.appendChild(el('td', { class: 'ev-unit', text: unit }));
  tbody.appendChild(tr);
}

function valueCell(v, digits) {
  return el('td', { class: 'num', text: isNum(v) ? fmtSig(v, digits || 3) : '—' });
}

function statusCell(word, span) {
  const td = el('td', { class: 'ev-status', colSpan: span || 1 });
  td.appendChild(chip(word, statusLevel(word)));
  return td;
}

/**
 * The Events table: one row per estimate the result carries for its marker
 * mode, per minute and per µm, then the time in each state and the
 * transitions. Gated by the event-rate status; dynamicity by the growth-rate
 * status (docs/CONTRACT.md, "Trust per quantity").
 */
function renderEvents(root, model) {
  const s = model.summary;
  const comet = model.cometMode === true;
  const unknown = model.cometMode === null;
  const physical = model.calib.physical;
  // The run's event statistics cover the tracks the result was computed over.
  // Once curation changes those, they wait for Python rather than describe
  // other tracks than the rates beside them.
  const pending = rateScope(model) !== 'document';
  const growthShown = quantityShown(model, 'growth') && !pending;
  const eventsShown = quantityShown(model, 'events') && !pending;
  const cat = physical ? freqBracket(s.catastrophe_freq_per_min) : null;
  const catUm = physical ? freqBracket(s.catastrophe_freq_per_um) : null;
  const res = physical && model.cometMode === false ? freqBracket(s.rescue_freq_per_min) : null;
  const dyn = physical && model.cometMode === false ? num(s.dynamicity_um_min, NaN) : NaN;
  const pct = physical && s.percent_time && typeof s.percent_time === 'object'
    ? (model.cometMode === false ? s.percent_time : { ...s.percent_time, shrink: null })
    : null;
  const hasPct = !!pct && KINDS.some((k) => isNum(num(pct[k], NaN)));
  const transitions = physical && model.cometMode === false ? s.transition_counts : null;
  if (!(cat || catUm || res || isNum(dyn) || hasPct || transitions)) return;

  const strict = !!(s.dynamics && typeof s.dynamics === 'object' && s.dynamics.strict_transitions === true);
  const entryNames = !comet && !unknown && !strict;
  const catName = comet ? 'Comet disappearance' : unknown ? 'Termination' : entryNames ? 'Shrink entry' : 'Catastrophe';
  const perTime = comet ? endingRateUnit(model)
    : cat && cat.convention ? cat.convention : 'per minute of growth';
  const evWord = pending && quantityShown(model, 'events') ? PENDING_WORD : hiddenWord(model, 'events');
  const dynWord = pending && quantityShown(model, 'growth') ? PENDING_WORD : hiddenWord(model, 'growth');

  const table = el('table', { class: 'evtab' });
  table.appendChild(el('thead', {}, [el('tr', {}, [
    el('td', {}),
    el('th', { scope: 'col', text: '/min', title: perTime.charAt(0).toUpperCase() + perTime.slice(1) + '.' }),
    el('th', { scope: 'col', text: '/µm', title: 'Per micrometre grown.' }),
  ])]));
  const tbody = el('tbody');
  const pair = (label, title, a, b, digits) => {
    if (!isNum(a) && !isNum(b)) return;
    if (!eventsShown) { evRow(tbody, label, title, [statusCell(evWord, 2)]); return; }
    evRow(tbody, label, title, [valueCell(a, digits), valueCell(b, digits)]);
  };
  const c = cat || {};
  const u = catUm || {};
  const twoEstimates = (isNum(c.lower) && isNum(c.upper)) && (comet || !isNum(c.point));
  if (twoEstimates) {
    pair('Unexplained ends', 'Tracks that end and never reappear.', c.upper, u.upper);
    pair('Back-gap reappearances', 'Comets reappearing just behind: likely brief shrink and regrowth.', c.lower, u.lower);
  } else {
    const one = (b) => (isNum(b.point) ? b.point : isNum(b.upper) ? b.upper : b.lower);
    pair(catName, comet ? 'Comet ends; not necessarily catastrophes.' : 'Switches into shrinkage.', one(c), one(u));
  }
  pair('Excl. border ends', 'Same, without tracks ending at the image edge.', c.exclBorder, u.exclBorder);
  if (res) {
    const r = isNum(res.point) ? res.point : isNum(res.upper) ? res.upper : res.lower;
    pair(entryNames ? 'Shrink exit' : 'Rescue', 'Exits from shrinkage, per minute shrinking.', r, NaN);
  }
  pair('Calibration ratio', 'Apparent over true rate on matched simulations; not applied.', c.calibration, u.calibration, 2);
  if (isNum(dyn)) {
    evRow(tbody, 'Dynamicity', 'Length grown and shrunk per minute.', growthShown
      ? [el('td', { class: 'num', colSpan: 2, text: fmtSig(dyn, 3) + ' µm/min' })]
      : [statusCell(dynWord, 2)]);
  }
  if (hasPct && !eventsShown) evRow(tbody, 'Time in state', 'Share of observed time in growth, pause, shrink.', [statusCell(evWord, 2)]);
  if (transitions && typeof transitions === 'object' && !eventsShown) {
    evRow(tbody, 'Transitions', 'Phase changes, from row to column.', [statusCell(evWord, 2)]);
  }
  table.appendChild(tbody);

  const head = [el('span', { text: 'Events' })];
  if (!eventsShown && evWord) head.push(chip(evWord, statusLevel(evWord)));
  const children = [];
  if (tbody.childNodes.length) children.push(table);
  if (hasPct && eventsShown) {
    const bar = percentTimeBar(pct);
    if (bar) {
      bar.node.title = 'Share of observed time in each phase'
        + (typeof pct.basis === 'string' && pct.basis ? '; basis: ' + pct.basis.replace(/_/g, ' ') : '') + '.';
      children.push(bar.node);
      const legend = el('div', { class: 'plot-cap pt-key' });
      for (const kind of KINDS) {
        const v = num(pct[kind], NaN);
        const sw = el('span', { class: 'sw' });
        sw.style.background = segmentColor(kind);
        legend.appendChild(el('span', { class: 'pt-item' }, [sw, kind + ' ' + (isNum(v) ? fmt(v, 1) + '%' : 'n/a')]));
      }
      if (bar.unaccounted) {
        legend.appendChild(el('span', { class: 'pt-item' }, [el('span', { class: 'ptkey-rest' }), 'unmeasured ' + fmt(bar.unaccounted, 1) + '%']));
      }
      children.push(legend);
    }
  }
  if (transitions && typeof transitions === 'object' && eventsShown) {
    const grid = transitionTable(transitions);
    if (grid) children.push(grid);
  }
  // One footnote: the comet caveat, or the recorded convention verbatim,
  // which says what a non-strict labelled-tip row counts.
  const convention = s.dynamics && typeof s.dynamics.transition_convention === 'string'
    ? s.dynamics.transition_convention.trim() : '';
  if (pending && quantityShown(model, 'events')) {
    children.push(el('p', { class: 'st-foot', text: 'The assistant recomputes event rates with your edits (Results: Copy request).' }));
  }
  if (comet) {
    children.push(el('p', { class: 'st-foot', text: 'EB comets mark growing ends only: no shrink or rescue, and an end is not a catastrophe.' }));
  } else if (eventsShown && entryNames && (cat || res) && convention) {
    children.push(el('p', { class: 'st-foot', text: convention }));
  }
  const sec = el('div', { class: 'sec sec-events' }, [el('h2', {}, head)].concat(children));
  root.appendChild(sec);
}

const RUN_SOURCE_WORDS = { metadata: 'from the file', user: 'entered by hand', provided: 'entered by hand', assumed: 'assumed', unknown: 'not known' };

/** `label: value` rows: frames, calibration, linking, detection, track counts. */
function renderRun(root, model) {
  const s = model.summary;
  const qc = model.qc || {};
  const c = model.calib;
  const tbody = el('tbody');
  const row = (label, title, value) => {
    if (value === null || value === undefined || value === '') return;
    tbody.appendChild(el('tr', {}, [el('th', { scope: 'row', text: label, title }), el('td', { text: value })]));
  };
  row('Frames', 'Frames in the movie.', fmtInt(num(model.source.n_frames, model.nFrames))
    + (c.frameStride > 1 ? ' · every ' + fmtInt(c.frameStride) + 'th shown' : ''));
  row('Pixel size', 'Microns per pixel.', c.hasSpatial ? fmtSig(c.pixelSizeUm, 4) + ' µm'
    : isNum(c.suspectPixelSizeUm) ? fmtSig(c.suspectPixelSizeUm, 4) + ' µm, rejected' : 'unknown');
  row('Frame interval', 'Seconds between frames.', c.hasTemporal ? fmtSig(c.sourceIntervalS, 4) + ' s'
    : isNum(c.suspectIntervalS) ? fmtSig(c.suspectIntervalS, 4) + ' s, rejected' : 'unknown');
  const px = RUN_SOURCE_WORDS[c.pixelSource] || '';
  const dt = RUN_SOURCE_WORDS[c.timeSource] || '';
  row('Calibration', 'Source of pixel size and frame interval.',
    px && px === dt ? px : [px && 'pixel ' + px, dt && 'interval ' + dt].filter(Boolean).join(' · ')
      || RUN_SOURCE_WORDS[c.source] || String(c.source || ''));
  const linkPx = num(qc.linking_distance_px, NaN);
  const linkUm = num(qc.linking_distance_um, NaN);
  if (isNum(linkPx)) {
    row('Linking distance', 'Farthest a spot may move per frame and stay linked.',
      fmtSig(linkPx, 3) + ' px' + (c.hasSpatial && isNum(linkUm) ? ' · ' + fmtSig(linkUm, 3) + ' µm' : ''));
  }
  const thr = num(qc.detection_threshold_snr, NaN);
  if (isNum(thr)) {
    const src = typeof qc.detection_threshold_source === 'string' && qc.detection_threshold_source
      ? ' (' + qc.detection_threshold_source.replace(/_/g, ' ') + ')' : '';
    row('Detection threshold', 'Spot strength over noise needed to count.', 'SNR ' + fmtSig(thr, 3) + src);
  }
  const analysed = num(s.n_tracks_analysed, NaN);
  row('Linked tracks', 'Linked before the length filter; after applied curation, those not rejected.',
    fmtInt(num(s.n_tracks, model.tracks.length)));
  if (isNum(analysed)) row('Analysed tracks', 'Tracks passing the length filter; all rates use these.', fmtInt(analysed));
  if (isNum(num(s.min_track_length_frames, NaN))) {
    row('Min track length', 'Shorter tracks are left out of every rate.', fmtInt(s.min_track_length_frames) + ' frames');
  }
  const children = [el('table', { class: 'kvt' }, [tbody])];
  if (model.derivedTracks) {
    children.push(el('p', {
      class: 'st-foot',
      text: 'Geometry of ' + model.derivedTracks + ' of ' + model.tracks.length + ' tracks computed here: speed is net displacement over duration.',
    }));
  }
  root.appendChild(section('Run', children, 'sec-run'));
}

/**
 * The Stats tab: the descriptive-statistics table, the Events table, the Run
 * table, the flags, and the full QC verdict behind a closed disclosure.
 */
export function renderSummary(root, model, hooks) {
  clear(root);
  const copyBox = el('div', { class: 'copy-box', hidden: true }, [
    el('div', { class: 'copy-ttl', text: '' }),
    el('textarea', { readOnly: true, rows: 6, 'aria-label': 'Text to copy', spellcheck: false }),
  ]);
  const growthText = growthRatesText(model);
  const copyRates = copyButton('Copy growth rates', () => growthRatesText(model), copyBox);
  if (growthText === null) {
    copyRates.disabled = true;
    const word = quantityShown(model, 'growth') && model.calib.physical && rateScope(model) === 'stale'
      ? PENDING_WORD
      : hiddenWord(model, 'growth') || (model.calib.physical ? 'not measured' : 'not calibrated');
    copyRates.title = 'Growth rate ' + word;
  } else {
    copyRates.title = 'One growth-segment rate per line';
  }
  const copyTable = copyButton('Copy table', () => statsTableText(model), copyBox);
  copyTable.title = 'Tab-separated, full precision; pastes into Excel or Prism';
  root.appendChild(el('div', { class: 'stats-tools' }, [copyTable, copyRates]));
  root.appendChild(copyBox);

  const grid = el('div', { class: 'stats-grid' });
  root.appendChild(grid);
  renderStatsTable(grid, model, hooks);
  renderEvents(grid, model);
  if (model.cometMode === null) {
    grid.appendChild(section('Marker mode', [el('p', {
      class: 'st-foot', text: 'Not recorded: shrink, rescue and dynamicity withheld.',
    })], 'sec-marker'));
  }
  renderRun(grid, model);
  renderFlags(root, model);

  if (model.verdict) {
    const verdict = el('details', { class: 'sec sec-verdict' }, [
      el('summary', { text: 'Full QC verdict' }),
      el('p', {
        class: 'verdict',
        text: trustUnreadable(model)
          ? 'Not shown: the verdict quotes rates, and this file’s trust status cannot be read.'
          : model.verdict.replace(/\b[a-z0-9]+(?:_[a-z0-9]+)+\b/g, (c) => c.replace(/_/g, ' ')),
        // The flag codes as written, for a developer.
        title: trustUnreadable(model) ? null : model.verdict,
      }),
    ]);
    verdict.tabIndex = -1;
    root.appendChild(verdict);
  }

  const identity = [];
  if (model.mtrackVersion) identity.push('mtrack ' + model.mtrackVersion);
  // The result's checksum is for a developer: in the tooltip, not the text.
  if (identity.length) {
    root.appendChild(el('p', { class: 'page-foot', text: identity.join(' · '),
      title: model.resultId ? 'result ' + model.resultId : null }));
  }
}

/** A flag's code in words ("noise_dominated_tracking" reads "Noise dominated
 *  tracking"); the code itself stays in the tooltip. */
function codeWords(code) {
  const t = String(code || '').replace(/_/g, ' ');
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** One flag card: level and code, the opening assessment, and details on demand. */
function flagCard(item, quantityName, keepMore, assessment = '') {
  const f = item.flag;
  const cls = 'flag ' + (f ? f.level : 'check') + (item.blocking ? ' blocking' : '')
    + (f && f.code === COMET_FLAG ? ' headline' : '');
  const code = f ? f.code : item.check.code;
  const name = codeWords(code);
  const head = el('div', { class: 'flag-head' }, [
    el('span', { class: 'lvl', text: f ? f.level : 'check' }),
    el('span', { class: 'code', text: name, title: code }),
    item.blocking ? el('span', { class: 'flag-tag', text: 'withholds the ' + quantityName }) : null,
  ]);
  const message = f ? (f.message || '(no message)') : item.check.reason;
  const flagLead = flagOpening(message);
  const opening = assessment || flagLead;
  const body = [head, el('div', { class: 'msg', text: opening })];
  const evidence = assessment ? message.trim().replace(/\s+/gu, ' ').slice(flagLead.length).trim() : message;
  if (keepMore && evidence && (assessment || flagLead.length < message.trim().length)) {
    body.push(el('details', { class: 'flag-more' }, [
      el('summary', { text: assessment ? 'Evidence' : 'More' }),
      el('div', { class: 'msg', text: evidence }),
    ]));
  }
  const growthBlock = item.blocking && quantityName === 'growth rate';
  return el('div', {
    class: cls,
    'data-growth-blocking-check': growthBlock ? code : null,
    role: growthBlock ? 'group' : null,
    'aria-label': growthBlock ? name + '. ' + opening : null,
    tabIndex: growthBlock ? -1 : null,
  }, [el('div', {}, body)]);
}

function renderFlags(root, model) {
  const flagBox = el('div', { class: 'flags' });
  let heading = 'Flags (' + model.flags.length + ')';
  if (model.trust && model.trust.state === 'present') {
    // Grouped as the command line groups them, blocking ones first. When a
    // quantity is not shown, only its blocking reasons keep the full text.
    let cards = 0;
    for (const group of groupFlags(model)) {
      if (!group.items.length) continue;
      cards += group.items.length;
      const quantity = group.key === 'events' ? 'event rates' : 'growth rate';
      const shown = group.key === 'notes' || quantityShown(model, group.key === 'events' ? 'events' : 'growth');
      flagBox.appendChild(el('h3', { class: 'flag-group', text: group.title + ' · ' + group.items.length }));
      for (const item of group.items) {
        // The trust line assesses whether the current run admits a narrower
        // linking distance. The flag's generic suggestion can contradict it.
        const growth = model.trust.growth;
        const assessedLinking = group.key === 'growth' && item.flag?.code === 'linking_too_permissive'
          && growth.status === 'withheld' && growth.blocking[0]?.code === item.flag.code;
        const assessment = assessedLinking ? lineAfterStatus(growth.line) : '';
        flagBox.appendChild(flagCard(item, quantity, shown || item.blocking, assessment));
      }
    }
    if (!cards) flagBox.appendChild(el('div', { class: 'hint', text: 'No flags; no check withholds a number.' }));
    heading = 'Flags (' + cards + ')';
  } else {
    // A file without `qc.trust` keeps its flags ungrouped: the comet caveat first.
    const ordered = model.flags.slice().sort((a, b) => {
      if (a.code === COMET_FLAG) return -1;
      if (b.code === COMET_FLAG) return 1;
      return 0;
    });
    if (!ordered.length) flagBox.appendChild(el('div', { class: 'hint', text: 'No flags.' }));
    const unreadable = trustUnreadable(model);
    for (const f of ordered) flagBox.appendChild(flagCard({ flag: f, blocking: false }, 'growth rate', !unreadable));
  }
  // `.sec-flags` is what "5 flags" and the header chip open; `tabIndex -1`
  // lets it take focus.
  const flagSec = section(heading, [flagBox], 'sec-flags');
  flagSec.tabIndex = -1;
  root.appendChild(flagSec);
}

/* ── selected track ────────────────────────────────────────────────── */

/**
 * When no track is selected, show counts from the same verdicts the table and curation
 * log use. Keyboard controls are listed in Help.
 */
function renderNoSelection(root, model) {
  root.appendChild(el('div', {
    class: 'empty',
    text: model.tracks.length
      ? 'Click a track on the movie, or a row in the table, to inspect it.'
      : 'This result contains no tracks.',
  }));
  if (!model.tracks.length) return;

  let verified = 0;
  let rejected = 0;
  let edited = 0;
  let created = 0;
  for (const t of model.tracks) {
    if (t.status === STATUS_VERIFIED) verified++;
    else if (t.status === STATUS_REJECTED) rejected++;
    if (t.edited) edited++;
    if (t.created) created++;
  }
  const reviewed = verified + rejected;
  const dl = el('dl', { class: 'kv' });
  kvRow(dl, 'Tracks in the table', fmtInt(model.tracks.length), '', true);
  kvRow(dl, 'Reviewed', fmtInt(reviewed) + ' / ' + fmtInt(model.tracks.length)
    + '  ·  ' + fmt((reviewed / model.tracks.length) * 100, 0) + '%');
  kvRow(dl, '· verified', fmtInt(verified));
  kvRow(dl, '· rejected', fmtInt(rejected));
  kvRow(dl, '· not reviewed', fmtInt(model.tracks.length - reviewed));
  if (edited) kvRow(dl, 'Edited by hand', fmtInt(edited), 'tracks');
  if (created) kvRow(dl, '· created for missed comets', fmtInt(created), 'tracks');

  const children = [dl];
  if (edited) {
    children.push(el('div', {
      class: 'hint curate-only',
      text: 'Phase measurements are withheld on edited tracks until the assistant recomputes them.',
    }));
  }
  // The Tracks table shows its review column only once a track carries a
  // verdict, an edit or an assistant's decision (table.js).
  if (reviewed || edited || model.tracks.some((t) => reviewMark(t))) {
    children.push(el('div', {
      class: 'hint',
      text: 'Sort the Tracks table by its review column to pull everything still '
        + 'unreviewed to the top.',
    }));
  }
  root.appendChild(section('Review progress', children));
}

/** `hooks.seek(frame)`, when given, makes the first and last frame numbers
 *  buttons that move the movie there — the same as `[` and `]`. */
export function renderTrackPanel(root, model, track, hooks) {
  clear(root);
  if (!track) {
    renderNoSelection(root, model);
    return null;
  }

  const s = track.stats;
  // `model.js` fills in geometry the result document did not carry, and records
  // which keys it filled. Reading that set is the difference between showing a
  // measurement and showing a substitute for one.
  const derived = new Set(Array.isArray(s.derived) ? s.derived : []);
  const d = (key) => (derived.has(key) ? DERIVED_MARK : '');
  // The section heading names the track, so the list starts with its frames.
  const dl = el('dl', { class: 'kv' });
  const framesRow = kvRow(dl, 'Frames', fmtInt(s.start_frame) + ' – ' + fmtInt(s.end_frame));
  if (hooks && typeof hooks.seek === 'function' && track.n) {
    const jump = (frame, which, key) => {
      const label = 'Go to the track’s ' + which + ' frame, ' + frame + ' (' + key + ')';
      const b = el('button', {
        class: 'jump', type: 'button', text: String(frame), title: label, 'aria-label': label,
      });
      b.addEventListener('click', () => hooks.seek(frame));
      return b;
    };
    clear(framesRow.dd);
    framesRow.dd.append(
      jump(track.frames[0], 'first', '['),
      ' – ',
      jump(track.frames[track.n - 1], 'last', ']'),
    );
  }
  kvRow(dl, 'Points', fmtInt(s.n_points) + (s.n_gaps ? ' (+' + fmtInt(s.n_gaps) + ' gap)' : ''));
  kvRow(
    dl,
    'Duration',
    // One duration format on the page: seconds with one decimal, as the
    // track table and the CSV give them ("82.0 s", not "1:22.0").
    fmt(s.display_duration, model.calib.hasTemporal ? 1 : 0),
    model.calib.timeUnit,
    false,
    model.calib.hasTemporal ? d('duration_s') : DERIVED_MARK
  );
  kvRow(
    dl,
    'Displacement',
    fmt(s.display_displacement, 2),
    model.calib.distanceUnit,
    false,
    model.calib.hasSpatial ? d('displacement_um') : DERIVED_MARK
  );
  kvRow(
    dl,
    'Path length',
    fmt(s.display_path_length, 2),
    model.calib.distanceUnit,
    false,
    model.calib.hasSpatial ? d('path_length_um') : DERIVED_MARK
  );
  kvRow(dl, 'Straightness', fmt(s.straightness, 3), '', false, d('straightness'));
  kvRow(
    dl,
    derived.has('mean_speed_um_min') ? 'Endpoint speed' : 'Path speed',
    fmt(s.display_mean_speed, 2),
    model.calib.speedUnit,
    false,
    model.calib.physical ? d('mean_speed_um_min') : DERIVED_MARK
  );
  if (model.calib.physical) {
    kvRow(dl, 'Path-speed SD', fmt(s.speed_sd_um_min, 2), 'µm/min');
  }
  kvRow(dl, 'Direction', fmt(s.display_direction_deg, 0), '°', false, d('direction_rad'));
  kvRow(dl, 'MSD α', fmt(s.msd_alpha, 2));

  const trackChildren = [dl];
  // The raw value remains visible for audit. The criteria belong to qc.assess,
  // so this note names the receipt decision without duplicating a threshold the
  // viewer cannot author.
  const rawSpeedExcluded = !track.edited && (model.pathSpeedReport
    ? model.pathSpeedReport.excludedIds.has(track.id)
    : model.pathSpeedUnreliable.has(track.id));
  if (rawSpeedExcluded) {
    trackChildren.push(el('div', {
      class: 'hint warn',
      text: 'Zigzag: speed kept for audit, left out of the median.',
      title: NOISE_FLAG,
    }));
  }
  if (derived.size) {
    trackChildren.push(el('div', {
      class: 'hint',
      text: DERIVED_MARK + ' computed here from the points: speed is net displacement over duration.',
    }));
  }

  // The projection leads, so a 900 px window shows all of it beside the
  // numbers. Its key names the ribbon's phase colours and the unit of the
  // rates printed on the fitted lines.
  const kymoCanvas = el('canvas', { class: 'plot', 'data-plot': 'projection' });
  const kinds = KINDS.filter((kind) => track.segments.some((seg) => seg.kind === kind));
  const projection = [el('div', { class: 'plot-wrap' }, [kymoCanvas])];
  if (kinds.length) {
    const projKey = el('div', { class: 'plot-cap plot-inline-key proj-key' });
    for (const kind of kinds) {
      const sw = el('span', { class: 'sw' });
      sw.style.background = segmentColor(kind);
      projKey.appendChild(sw);
      projKey.appendChild(el('span', { text: segmentDisplayName({ kind }, model.cometMode) }));
    }
    if (model.calib.physical) projKey.appendChild(el('span', { text: '· rates in µm/min' }));
    projection.push(projKey);
  }
  projection.push(el('div', {
    class: 'plot-cap',
    text: 'Position along the track axis over ' + (model.calib.hasTemporal ? 'time' : 'frames')
      + '; not a kymograph.',
  }));
  trackChildren.unshift(...projection);
  const secs = [section('Track ' + track.id, trackChildren)];

  if (track.segments.length) {
    // One row per phase: its kind beside a swatch of the phase colour, its
    // frames, its fitted rate when the calibration supports one, and length
    // and r² underneath.
    const list = el('div', { class: 'seglist' });
    for (let i = 0; i < track.segments.length; i++) {
      const seg = track.segments[i];
      const swatch = el('span', { class: 'sw' });
      swatch.style.background = segmentColor(seg.backward ? 'shrink' : seg.kind);
      const more = [];
      if (isNum(seg.lengthUm)) more.push(fmt(seg.lengthUm, 2) + ' µm');
      if (isNum(seg.r2)) more.push('r² = ' + fmt(seg.r2, 2));
      list.appendChild(el('div', { class: 'segrow' }, [
        el('span', { class: 'seg-kind' }, [swatch, el('span', { text: segmentDisplayName(seg, model.cometMode) })]),
        el('span', { class: 'seg-frames', text: 'frames ' + seg.startFrame + '–' + seg.endFrame }),
        el('span', {
          class: 'seg-rate',
          text: model.calib.physical ? fmt(seg.speedUmMin, 2) + ' µm/min' : '',
        }),
        el('span', { class: 'seg-more', text: more.join(' · ') }),
      ]));
    }
    secs.push(section('Segments (' + track.segments.length + ')', [list]));
  } else {
    secs.push(section('Segments', [el('div', {
      class: 'hint',
      text: model.calib.physical
        ? 'No growth/pause/shrink segmentation for this track.'
        : 'Segment labels are withheld because physical calibration is incomplete.',
    })]));
  }

  for (const sec of secs) root.appendChild(sec);
  return kymoCanvas;
}

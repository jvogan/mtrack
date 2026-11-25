// The answer first: the growth rate, and whether it can be used.
//
// Python decides, per reported number, whether it can be used, and writes the
// decision into `qc.trust` (docs/CONTRACT.md, "Trust per quantity"). Every
// function here reads that decision; none of them makes one. A withheld number
// stays in the file, and the page does not print it.

import { el, clear, fmtInt, fmtSig, isNum, num } from './util.js';

/** The four statuses in words, as the command line prints them. */
export const TRUST_WORDS = {
  usable: 'usable',
  usable_with_caveats: 'usable with caveats',
  withheld: 'withheld',
  not_measured: 'not measured',
};

/** `growth` or `events` from `qc.trust`, or null for a file without one. */
export function trustEntry(model, which) {
  const trust = model.trust;
  if (!trust || trust.state !== 'present') return null;
  return which === 'events' ? trust.events : trust.growth;
}

/** Whether the file carries a `qc.trust` block the page cannot read. */
export function trustUnreadable(model) {
  return !!(model.trust && model.trust.state === 'unreadable');
}

/**
 * Whether the page may print this quantity's number. True for a usable number
 * and for a file that predates `qc.trust` (which renders as it always did);
 * false when Python withheld it, measured nothing, or wrote a block the page
 * cannot read.
 */
export function quantityShown(model, which) {
  if (trustUnreadable(model)) return false;
  const entry = trustEntry(model, which);
  if (!entry) return true;
  return entry.status === 'usable' || entry.status === 'usable_with_caveats';
}

/**
 * Whether the page may print a path-speed summary (median, quartiles, mean).
 * The path speed rests on the tracks the growth rate does, so it is hidden
 * beside a withheld rate, as the command line and the connector hide it. A
 * rate withheld only for its calibration keeps the px/frame speeds, which do
 * not depend on that calibration. Per-track speeds stay either way.
 */
export function pathSpeedSummaryShown(model) {
  if (trustUnreadable(model)) return false;
  const entry = trustEntry(model, 'growth');
  if (!entry || entry.status !== 'withheld') return true;
  return entry.blocking.every((r) => r.source === 'calibration');
}

/** "Growth rate withheld: the linking distance…" gives "The linking distance…". */
export function lineAfterStatus(line) {
  const text = String(line || '').trim();
  const cut = text.indexOf(': ');
  if (cut < 0 || cut > 70) return text;
  const rest = text.slice(cut + 2);
  return rest.charAt(0).toUpperCase() + rest.slice(1);
}

/**
 * A flag message's first sentence, which says what to do. The same rule as
 * `mtrack.trust.flag_opening`: every QC message opens with one plain sentence
 * followed by ". ", and a message with no explanation is returned whole.
 */
export function flagOpening(message) {
  const text = String(message || '').split(/\s+/).filter(Boolean).join(' ');
  const cut = text.indexOf('. ');
  return cut < 0 ? text : text.slice(0, cut + 1);
}

/** The header chip: the growth-rate status in words. Null for an older file. */
export function trustChip(model) {
  const growth = trustEntry(model, 'growth');
  if (!growth) return null;
  const text = 'Growth rate ' + TRUST_WORDS[growth.status];
  const level = growth.status === 'usable' ? 'ok'
    : growth.status === 'withheld' ? 'bad'
      : growth.status === 'not_measured' ? 'warn' : '';
  const n = model.flags.length;
  return {
    text,
    level,
    title: 'Why: ' + n + (n === 1 ? ' flag' : ' flags'),
    aria: text + ': open the flags',
  };
}

/**
 * The title row's answer: the growth rate and its trust word, or, when the
 * number must not be printed, only the word. Reads what the result block
 * reads, so the two never disagree.
 */
export function growthHeadline(model) {
  const trust = model.trust || { state: 'absent' };
  if (trust.state === 'unreadable') return { value: null, unit: '', word: UNREADABLE_WORDS, level: 'warn' };
  if (trust.state !== 'present') return { value: null, unit: '', word: 'Older file', level: '' };
  const growth = trust.growth;
  const scope = rateScope(model);
  const stat = shownRateBlock(model, 'growth_rate_um_min', 'growth');
  const median = stat && typeof stat === 'object' ? num(stat.median, NaN) : NaN;
  const pending = scope === 'stale' && quantityShown(model, 'growth') && model.calib.physical;
  const shown = quantityShown(model, 'growth') && isNum(median) && model.calib.physical;
  const before = pending ? storedGrowthMedian(model) : NaN;
  if (isNum(before)) return { value: fmtSig(before, 3), unit: 'µm/min', word: BEFORE_EDITS, level: 'warn' };
  if (shown) {
    return {
      value: fmtSig(median, 3), unit: 'µm/min',
      word: growth.status === 'usable' ? 'Usable' : 'Usable with caveats',
      level: growth.status === 'usable' ? 'ok' : '',
    };
  }
  return {
    value: null, unit: '',
    word: pending ? PENDING_WORD : TRUST_WORDS[growth.status],
    level: growth.status === 'withheld' ? 'bad' : 'warn',
  };
}

/** After a geometry edit the title and Results keep the result's own number,
 *  marked as from before the edits. */
const BEFORE_EDITS = 'before edits';
function storedGrowthMedian(model) {
  const stored = model.summary && model.summary.growth_rate_um_min;
  return stored && typeof stored === 'object' ? num(stored.median, NaN) : NaN;
}

function pill(text, level, title) {
  const chip = el('span', { class: 'badge-pill rb-pill' + (level ? ' ' + level : ''), text });
  if (title) chip.title = title;
  return chip;
}

/** "More" / "Less" at the end of the headline: shown below 900 px and while folded. */
function foldControl(root, head, body, hooks) {
  if (!hooks || typeof hooks.onToggle !== 'function') return;
  const open = !hooks.collapsed;
  const fold = el('button', {
    class: 'rb-fold', type: 'button', text: open ? 'Less' : 'More',
    'aria-expanded': open ? 'true' : 'false', 'aria-controls': 'mtrack-result-body',
  });
  fold.addEventListener('click', () => hooks.onToggle(open));
  head.appendChild(fold);
  body.hidden = !open;
  root.classList.toggle('folded', !open);
}

/** "5 flags", which opens the flags on the Stats tab. */
function flagsLink(model, hooks) {
  const n = model.flags.length;
  if (!n) return null;
  const words = n + (n === 1 ? ' flag' : ' flags');
  if (!hooks || typeof hooks.showFlags !== 'function') return el('span', { text: words });
  const btn = el('button', { class: 'rb-link rb-flags', type: 'button', text: words });
  btn.title = 'Open the flags';
  btn.addEventListener('click', () => hooks.showFlags());
  return btn;
}

/** A text button that shows or hides the element after it. */
function disclosure(label, target, cls) {
  const btn = el('button', {
    class: 'rb-link' + (cls ? ' ' + cls : ''), type: 'button', text: label, 'aria-expanded': 'false',
  });
  target.hidden = true;
  btn.addEventListener('click', () => {
    target.hidden = !target.hidden;
    btn.setAttribute('aria-expanded', target.hidden ? 'false' : 'true');
  });
  return btn;
}

/** Line 3's parts joined by " · ". */
function dotLine(cls, parts) {
  const line = el('div', { class: 'rb-line ' + cls });
  parts.filter(Boolean).forEach((part, i) => {
    if (i) line.appendChild(el('span', { class: 'rb-dot', 'aria-hidden': 'true', text: '·' }));
    line.appendChild(typeof part === 'string' ? el('span', { text: part }) : part);
  });
  return line;
}

export function growthChecksButton(hooks, short = false) {
  if (!hooks || typeof hooks.showGrowthChecks !== 'function') return null;
  const button = el('button', {
    class: 'rb-link growth-checks-link', type: 'button',
    text: short ? 'Why?' : 'Growth rate QC details',
    'aria-label': short ? 'Why? Growth rate QC details' : null,
  });
  button.addEventListener('click', hooks.showGrowthChecks);
  return button;
}

/**
 * The result block, at most three lines:
 *
 *   Growth rate  14.2 µm/min  [Usable with caveats]
 *   110 segments in 109 of 140 tracks · IQR 11.4–17.5
 *   Disappearances: usable with caveats · 1 caveat · 5 flags
 *
 * Line 3 says "Events:" where the rates are catastrophe and rescue, or unknown.
 * A hidden growth rate gives its status as the value and Python's reason as
 * line 2. Lines 2 and 3 fold away below 900 px and while Curate is on.
 * `hooks.showFlags()` opens the Stats tab at the flags.
 */
export function renderResultBlock(root, model, hooks) {
  clear(root);
  const trust = model.trust || { state: 'absent' };
  root.className = 'result-block' + (trust.state === 'absent' ? ' old' : '');
  root.appendChild(el('h2', { class: 'rb-title sr-only', text: 'Result' }));

  if (trust.state === 'unreadable') {
    // No number: the page cannot tell a withheld rate from a usable one.
    const head = el('div', { class: 'rb-head' }, [
      el('span', { class: 'rb-label', text: 'Growth rate' }),
      el('span', { class: 'rb-value rb-status warn', text: UNREADABLE_WORDS }),
    ]);
    root.appendChild(head);
    const body = el('div', { class: 'rb-body', id: 'mtrack-result-body' }, [
      el('p', { class: 'rb-line rb-why', text: unreadableSentence(model) }),
      dotLine('rb-l3', [flagsLink(model, hooks)]),
    ]);
    foldControl(root, head, body, hooks);
    root.appendChild(body);
    return;
  }
  if (trust.state !== 'present') {
    root.appendChild(dotLine('rb-l1', ['Older file: predates mtrack’s trust status.', flagsLink(model, hooks)]));
    return;
  }

  const growth = trust.growth;
  const events = trust.events;
  const head = el('div', { class: 'rb-head' });
  head.appendChild(el('span', { class: 'rb-label', text: 'Growth rate' }));
  // The stored rate, or after curation the one the Stats table and the plots
  // show: the same segments everywhere on the page.
  const scope = rateScope(model);
  const stat = shownRateBlock(model, 'growth_rate_um_min', 'growth');
  const median = stat && typeof stat === 'object' ? num(stat.median, NaN) : NaN;
  const pending = scope === 'stale' && quantityShown(model, 'growth') && model.calib.physical;
  const shown = quantityShown(model, 'growth') && isNum(median) && model.calib.physical;
  const before = pending ? storedGrowthMedian(model) : NaN;
  if (isNum(before)) {
    head.appendChild(el('span', { class: 'rb-value' }, [
      el('span', { class: 'rb-num', text: fmtSig(before, 3) }),
      el('span', { class: 'rb-unit', text: 'µm/min' }),
    ]));
    head.appendChild(pill('Before edits', 'warn'));
  } else if (shown) {
    head.appendChild(el('span', { class: 'rb-value' }, [
      el('span', { class: 'rb-num', text: fmtSig(median, 3) }),
      el('span', { class: 'rb-unit', text: 'µm/min' }),
    ]));
    head.appendChild(pill(growth.status === 'usable' ? 'Usable' : 'Usable with caveats',
      growth.status === 'usable' ? 'ok' : ''));
  } else {
    head.appendChild(el('span', {
      class: 'rb-value rb-status ' + (growth.status === 'withheld' ? 'bad' : 'warn'),
      text: pending ? PENDING_WORD : TRUST_WORDS[growth.status],
    }));
  }
  if (growth.status === 'withheld') {
    head.appendChild(el('span', { class: 'rb-line', text: 'for this run' }));
    const checks = growthChecksButton(hooks, true);
    if (checks) head.appendChild(checks);
  }
  // On the headline, outside the fold: Curate folds the block, and the
  // headline alone would not say which tracks it describes.
  if (scope === 'curated') {
    head.appendChild(pill('After your edits', 'warn rb-curated',
      'From the tracks you kept, computed here. Ask the assistant to recompute them to confirm.'));
  }
  root.appendChild(head);
  const bodyBox = el('div', { class: 'rb-body', id: 'mtrack-result-body' });
  foldControl(root, head, bodyBox, hooks);
  root.appendChild(bodyBox);

  // Line 2: counts and spread, or the reason the number is not printed,
  // whose "more" opens line 3.
  let moreBtn = null;
  let othersList = null;
  if (shown) {
    const parts = [];
    const nSeg = num(stat.n, NaN);
    const nTracks = num(stat.n_tracks_contributing, NaN);
    // One phrase naming its population: the growth segments and the tracks
    // holding them, out of the analysed tracks the header counts ("1224
    // segments in 1147 of 1373 tracks"), so the two numbers read as a part
    // and its whole. The whole is named only when the header prints that
    // same count as "analysed tracks", and once when the two are equal. It
    // must stay on one line at 1280 px (viewer/trust-check.mjs).
    if (isNum(nSeg) && isNum(nTracks)) {
      const analysed = model.summary ? num(model.summary.n_tracks_analysed, NaN) : NaN;
      const whole = isNum(analysed) && analysed > nTracks && model.tracks.length === analysed
        ? ' of ' + fmtInt(analysed) : '';
      parts.push(fmtInt(nSeg) + (nSeg === 1 ? ' segment in ' : ' segments in ') +
        fmtInt(nTracks) + whole + (nTracks === 1 && !whole ? ' track' : ' tracks'));
    } else if (isNum(nSeg)) {
      parts.push(fmtInt(nSeg) + (nSeg === 1 ? ' segment' : ' segments'));
    }
    if (Array.isArray(stat.iqr) && stat.iqr.length >= 2
        && isNum(num(stat.iqr[0], NaN)) && isNum(num(stat.iqr[1], NaN))) {
      parts.push('IQR ' + fmtSig(num(stat.iqr[0], NaN), 3) + '–' + fmtSig(num(stat.iqr[1], NaN), 3));
    }
    if (parts.length) bodyBox.appendChild(el('p', { class: 'rb-line rb-l2', text: parts.join(' · ') }));
  } else if (pending) {
    bodyBox.appendChild(el('p', {
      class: 'rb-line rb-why',
      text: 'Your edits are not in these numbers yet. Copy the request, paste it into the chat, and the assistant recomputes them with your edits.',
    }));
    if (hooks && hooks.copyRequest) {
      const ask = el('button', { class: 'btn', type: 'button', title: 'Copy a request for the chat: recompute with my edits' }, [
        el('span', { class: 'txt', text: 'Copy request' }),
      ]);
      ask.addEventListener('click', () => hooks.copyRequest(ask));
      bodyBox.appendChild(el('p', { class: 'rb-line rb-ask' }, [ask]));
    }
  } else {
    const details = lineAfterStatus(growth.line);
    const firstClause = growth.status === 'withheld' ? details.split('; ', 1)[0] : details;
    const brief = firstClause === details ? details : firstClause + '.';
    const why = el('p', { class: 'rb-line rb-why rb-clamp', text: brief });
    bodyBox.appendChild(why);
    const others = growth.blocking.length > 1 ? reasonList(growth.blocking.slice(1)) : null;
    if (others || details !== brief || details.length > 90) {
      const more = el('button', { class: 'rb-link rb-more-btn', type: 'button', text: 'more', 'aria-expanded': 'false' });
      if (others) { others.hidden = true; }
      more.addEventListener('click', () => {
        const open = why.classList.toggle('open');
        why.textContent = open ? details : brief;
        if (others) others.hidden = !open;
        more.textContent = open ? 'less' : 'more';
        more.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
      moreBtn = more;
      if (others) othersList = others;
    }
  }

  // Line 3: the event-rate status, the caveats behind a link, the flags.
  const notes = [];
  const seen = new Set();
  const note = (text) => {
    const t = String(text || '').trim();
    if (t && !seen.has(t)) { seen.add(t); notes.push(t); }
  };
  if (shown) for (const r of growth.caveats) note(r.reason);
  const eventsShown = quantityShown(model, 'events');
  if (eventsShown) for (const r of events.caveats) note(r.reason);
  const sameReasons = !eventsShown && !shown
    && lineAfterStatus(events.line) === lineAfterStatus(growth.line);
  let eventNote = false;
  if (!eventsShown && !sameReasons) { note(lineAfterStatus(events.line)); eventNote = true; }
  const cut = events.line.indexOf(': ');
  // A comet run has one event rate: name it as the key under the movie does.
  const evName = /^Comet disappearance rate\b/.test(events.line) ? 'Disappearances' : 'Events';
  const evWords = el('span', { class: 'rb-ev', text: evName + ': ' + TRUST_WORDS[events.status] });
  if (cut > 0 && cut <= 70) evWords.title = events.line.slice(0, cut);
  let list = null;
  let link = null;
  if (notes.length) {
    list = el('ul', { class: 'rb-reasons rb-notes' });
    for (const t of notes) list.appendChild(el('li', { text: t }));
    const word = eventNote ? 'note' : 'caveat';
    link = disclosure(notes.length + ' ' + word + (notes.length === 1 ? '' : 's'), list, 'rb-cav');
  }
  bodyBox.appendChild(dotLine('rb-l3', [moreBtn, evWords, link, flagsLink(model, hooks)]));
  if (othersList) bodyBox.appendChild(othersList);
  if (list) bodyBox.appendChild(list);
}

function reasonList(reasons, cls) {
  const list = el('ul', { class: 'rb-reasons' + (cls ? ' ' + cls : '') });
  for (const r of reasons) list.appendChild(el('li', { text: r.reason }));
  return list;
}

/**
 * The flags in the three groups the command line prints: those that affect the
 * growth rate, those that affect only the event rates, and routine notes that
 * change no reported number. Membership is read from `qc.trust`: a flag named
 * in a quantity's blocking or caveat reasons affects that quantity; a code in
 * `routine_notes` is a routine note. A flag the block does not name — on a run
 * where nothing was measured, `qc.trust` lists no reasons — goes with the
 * growth rate when it is a warning and with the routine notes when it is
 * information, which is the rule `mtrack.trust` applies to a code it does not
 * know. Reasons that are not flags (calibration, the linking distance) lead the
 * group they block. Within a group, what withholds the number comes first.
 */
export function groupFlags(model) {
  const trust = model.trust;
  const codes = (list) => new Set(list.map((r) => r.code));
  const gBlock = codes(trust.growth.blocking);
  const gAny = new Set([...gBlock, ...codes(trust.growth.caveats)]);
  const eBlock = codes(trust.events.blocking);
  const eAny = new Set([...eBlock, ...codes(trust.events.caveats)]);
  const routine = new Set(trust.routine);
  const growth = [];
  const events = [];
  const notes = [];
  const seenChecks = new Set();
  const checks = (entry, target, blockSet) => {
    for (const r of entry.blocking.concat(entry.caveats)) {
      if (r.source === 'flag' || seenChecks.has(r.code + '|' + r.reason)) continue;
      seenChecks.add(r.code + '|' + r.reason);
      target.push({ check: r, blocking: blockSet.has(r.code) });
    }
  };
  checks(trust.growth, growth, gBlock);
  checks(trust.events, events, eBlock);
  for (const flag of model.flags) {
    if (routine.has(flag.code)) notes.push({ flag, blocking: false });
    else if (gAny.has(flag.code)) growth.push({ flag, blocking: gBlock.has(flag.code), affects: 'growth' });
    else if (eAny.has(flag.code)) events.push({ flag, blocking: eBlock.has(flag.code), affects: 'events' });
    else if (flag.level === 'warn' || flag.level === 'error') growth.push({ flag, blocking: false });
    else notes.push({ flag, blocking: false });
  }
  const order = (list) => list.filter((x) => x.blocking).concat(list.filter((x) => !x.blocking));
  return [
    { key: 'growth', title: 'Growth rate', items: order(growth) },
    { key: 'events', title: 'Event rates only', items: order(events) },
    { key: 'notes', title: 'Notes', items: notes },
  ];
}

/** What the page prints in place of a number when `qc.trust` cannot be read. */
export const UNREADABLE_WORDS = 'status unreadable';

/** The one sentence for a block the page cannot read, with the problem. */
export function unreadableSentence(model) {
  const problem = model.trust && model.trust.problem ? ' (' + model.trust.problem + ')' : '';
  return 'Trust status cannot be read' + problem + '. Track the movie again with this mtrack.';
}

/**
 * Used by panels and plots: "withheld", "not measured" or "status unreadable"
 * for a hidden number.
 */
export function hiddenWord(model, which) {
  if (trustUnreadable(model)) return UNREADABLE_WORDS;
  const entry = trustEntry(model, which);
  return entry ? TRUST_WORDS[entry.status] : '';
}

/**
 * Which segments the page's phase-rate statistics describe after curation.
 *
 * `document`: no track's geometry was edited and the rejected tracks are the
 * ones the result was computed without, so the result's summary still
 * describes the tracks in scope. `curated`: verdicts changed the tracks in
 * scope, so every rate statistic is computed here from the segments of the
 * tracks not rejected. `stale`: a geometry edit dropped the edited tracks'
 * phases until Python applies the log, so the rates and the run's event
 * statistics are withheld.
 */
export function rateScope(model) {
  if (!model.curationPending) return 'document';
  if (model.tracks.some((t) => t.edited)) return 'stale';
  const before = model.documentRejected instanceof Set ? model.documentRejected : new Set();
  const now = model.tracks.filter((t) => t.status === 'rejected');
  return now.length === before.size && now.every((t) => before.has(t.id)) ? 'document' : 'curated';
}

/** The word printed for a statistic that waits for Python to apply the log. */
export const PENDING_WORD = 'pending';

/** Eligible fitted speeds and the number of tracks those speeds came from. */
function phaseRatePopulation(model, kind) {
  const values = [];
  let nTracks = 0;
  if (!model.calib.physical || (kind === 'shrink' && model.cometMode !== false)) return { values, nTracks };
  for (const tr of model.tracks) {
    if (tr.status === 'rejected') continue;
    const before = values.length;
    for (const s of tr.segments) {
      if (kind === 'growth' && s.countsForRate === false) continue; // not in the rate
      if (s.kind === kind && isNum(s.speedUmMin)) values.push(Math.abs(s.speedUmMin));
    }
    if (values.length > before) nTracks += 1;
  }
  return { values, nTracks };
}

/** Absolute fitted speeds of one phase kind over the tracks not rejected. */
export function segmentRates(model, kind) {
  return phaseRatePopulation(model, kind).values;
}

/**
 * The rate block (`median`, `iqr`, `mean`, `sd`, `n`, `n_tracks_contributing`)
 * the page shows for `summary[key]`: the stored one, one computed from the
 * segments of the tracks not rejected, or null when it is not measured or is
 * pending (a geometry edit). Quantiles interpolate linearly, as numpy's do.
 */
export function shownRateBlock(model, key, kind) {
  const scope = rateScope(model);
  const stored = model.summary && model.summary[key] && typeof model.summary[key] === 'object'
    ? model.summary[key] : null;
  if (scope === 'document') return stored;
  if (scope === 'stale') return null;
  const { values, nTracks } = phaseRatePopulation(model, kind);
  if (!values.length) return stored ? { n: 0, n_tracks_contributing: 0, median: null, iqr: null, mean: null, sd: null } : null;
  values.sort((a, b) => a - b);
  const q = (p) => {
    const pos = p * (values.length - 1);
    const lo = Math.floor(pos);
    return values[lo] + (values[Math.ceil(pos)] - values[lo]) * (pos - lo);
  };
  const mean = values.reduce((a, b) => a + b, 0) / values.length;
  return {
    n: values.length,
    n_tracks_contributing: nTracks,
    median: q(0.5),
    iqr: [q(0.25), q(0.75)],
    mean,
    sd: values.length > 1
      ? Math.sqrt(values.reduce((a, b) => a + (b - mean) ** 2, 0) / (values.length - 1)) : null,
  };
}

/**
 * The `growth_rate_status` column of the tracks and segments CSVs: the
 * growth-rate status from `qc.trust`, `unreadable` for a block the page
 * cannot read, blank for a file written before `qc.trust`.
 */
export function growthRateCsvStatus(model) {
  if (trustUnreadable(model)) return 'unreadable';
  const entry = trustEntry(model, 'growth');
  return entry ? entry.status : '';
}

/** Whether a blocking reason of `qc.trust` names the calibration. */
export function calibrationBlocked(model) {
  return !!(model.calib && (isNum(model.calib.suspectPixelSizeUm) || isNum(model.calib.suspectIntervalS)));
}

// Sortable, virtualised track table. Columns and units mirror the `*_tracks.csv`
// export so a number seen here is the number that lands in the CSV.

import { DERIVED_MARK, el, clear, fmt, fmtInt, isNum } from './util.js';
import { STATUS_REJECTED, STATUS_UNREVIEWED, STATUS_VERIFIED, TRACKS_CSV_STAT_KEY } from './curate.js';
import { pathSpeedQcStatus } from './model.js';
import { growthRateCsvStatus, quantityShown } from './result.js';

/** Glyph, accessible name and row class per curation verdict. The glyph alone
 *  would not be readable by a screen reader, and colour alone would not be
 *  readable by a third of the people who use this — so every row carries all
 *  three. */
const STATUS_MARK = {};
STATUS_MARK[STATUS_VERIFIED] = { glyph: '✓', name: 'verified', cls: 'ok' };
STATUS_MARK[STATUS_REJECTED] = { glyph: '✕', name: 'rejected', cls: 'bad' };
// Unreviewed is the resting state, so its cell is empty; the accessible name
// still says it.
STATUS_MARK[STATUS_UNREVIEWED] = { glyph: '', name: 'not reviewed', cls: '' };

/** Marks for an assistant's decision that awaits a person. Each keeps the
 *  glyph of the verdict it stands for and adds `?`, so the column reads
 *  without colour; the amber is the app's "needs your attention" colour.
 *  Exported because the review strip's legend shows the same three. */
export const REVIEW_MARKS = [
  { key: 'proposed', glyph: '✓?', short: 'proposed', name: 'proposed by the assistant, awaiting your verification' },
  { key: 'rejected', glyph: '✕?', short: 'rejected, unconfirmed', name: 'rejected by the assistant, awaiting your confirmation' },
  { key: 'changed', glyph: '✎?', short: 'changed', name: 'changed by the assistant, awaiting your verification' },
];

/** The review mark a track shows, or null. An unconfirmed rejection is shown
 *  first, because it is the one already taking the track out of the
 *  measurements. */
export function reviewMark(track) {
  const r = track.review;
  if (!r) return null;
  if (r.rejected) return REVIEW_MARKS[1];
  if (r.proposed) return REVIEW_MARKS[0];
  if (r.changed) return REVIEW_MARKS[2];
  return null;
}

export const COLUMNS = [
  { key: 'track_id', label: 'ID', unit: '', w: 46, digits: 0 },
  { key: 'start_frame', label: 'start', unit: 'frame', w: 46, digits: 0 },
  { key: 'end_frame', label: 'end', unit: 'frame', w: 44, digits: 0 },
  { key: 'n_points', label: 'points', unit: '', w: 38, digits: 0 },
  { key: 'n_gaps', label: 'gaps', unit: '', w: 40, digits: 0 },
  { key: 'duration_s', label: 'duration', unit: 's', w: 52, digits: 1 },
  { key: 'displacement_um', label: 'displacement', unit: 'µm', w: 54, digits: 2 },
  { key: 'path_length_um', label: 'path length', unit: 'µm', w: 52, digits: 2 },
  { key: 'straightness', label: 'straightness', unit: '', w: 58, digits: 3 },
  { key: 'mean_speed_um_min', label: 'path speed', unit: 'µm/min', w: 68, digits: 2 },
  { key: 'speed_sd_um_min', label: 'speed SD', unit: 'µm/min', w: 62, digits: 2 },
  { key: 'direction_rad', label: 'direction', unit: 'rad', w: 52, digits: 2 },
  { key: 'msd_alpha', label: 'α', unit: 'MSD', w: 48, digits: 2 },
];

/** Row height, in CSS pixels. **Also written in `style.css` as `.tr { height }`
 *  — the two must agree.** This one drives the virtualiser's scroll maths
 *  (`sizer` height, first visible index, translateY); the stylesheet one draws
 *  the row. Change one alone and the rows still look right while the window
 *  they are painted into slides progressively out of register down the list. */
const ROW_H = 36;
const OVERSCAN = 8;
const STATUS_COL_W = 72;

/** Horizontal padding on `.th` / `.td`, and the room the sort arrow and the
 *  derived-column dagger need beside the text they annotate. Kept here because
 *  `fitColumns` sizes columns from measured text and has to add the same space
 *  the stylesheet will. `DOT_W` is the id cell's colour dot and its gap. */
const CELL_PAD = 16;
const ARROW_W = 14;
const DAGGER_W = 12;
const DOT_W = 18;
/** Sub-pixel room, so a canvas measurement that rounds down cannot leave the
 *  DOM text a fraction of a pixel too wide and trip the ellipsis. */
const ID_SLACK = 2;

/** Not a `stats` key — sorting by verdict goes through `statusRank`. */
const STATUS_SORT_KEY = '__status';

/** Unreviewed first: the review queue is what a curator is working through,
 *  and anything already decided is out of the way. */
const STATUS_RANK = {};
STATUS_RANK[STATUS_UNREVIEWED] = 0;
STATUS_RANK[STATUS_VERIFIED] = 1;
STATUS_RANK[STATUS_REJECTED] = 2;

/** A copy, always: `fitColumns` widens `w` to whatever the header text needs,
 *  and `COLUMNS` is the shared CSV column list, not this table's scratch space. */
function copyOf(key) {
  return {
    ...COLUMNS.find((column) => column.key === key),
    derivationKeys: [key],
  };
}

function displayColumns(model) {
  // The status line shows the picked track's ID and growth rate. The Track
  // tab and saved tables show its path speed.
  const growth = {
    key: 'growth_rate_um_min',
    label: 'growth rate',
    unit: 'µm/min',
    w: 64,
    digits: 1,
    value: (t) => trackGrowthRate(model, t),
  };
  // Five columns at panel width: the id, growth rate, start, end and points.
  // Every other measurement is on the Track tab and in the saved tables.
  const columns = [
    { ...COLUMNS[0] },
    growth,
    ...COLUMNS.slice(1, 4).map((column) => ({ ...column })),
  ];
  return columns;
}

/** A track's growth rate in µm/min, as the status line shows it: the median
 *  of its growth-segment fits that count toward the rate; NaN with none. */
export function trackGrowthRate(model, t) {
  if (!quantityShown(model, 'growth')) return NaN;
  const v = (t.segments || []).filter((s) => s.kind === 'growth' && s.countsForRate !== false &&
    Number.isFinite(s.speedUmMin)).map((s) => Math.abs(s.speedUmMin)).sort((a, b) => a - b);
  if (!v.length) return NaN;
  const h = v.length >> 1;
  return v.length % 2 ? v[h] : (v[h - 1] + v[h]) / 2;
}

/**
 * Whether this displayed value was worked out in the browser.
 *
 * A missing calibrated statistic is named in `track.stats.derived` under its
 * canonical result-document key, never the `display_*` key used by this table.
 * When an axis is uncalibrated, `model.js` instead computes a display fallback
 * in px and/or frames without creating a calibrated canonical statistic. That
 * fallback still needs the mark: it came from endpoint geometry here, not from
 * the result document. `speed_sd_um_min` and `msd_alpha` have canonical links
 * but are never named as derived by the model, so they remain unmarked.
 */
function isBrowserDerived(col, keys) {
  if (col.browserFallback) return true;
  if (!keys || !Array.isArray(col.derivationKeys)) return false;
  return col.derivationKeys.some((key) => keys.indexOf(key) >= 0);
}

/**
 * Widen every column until its header fits.
 *
 * The declared `w` values are sized for the *numbers*, and a header that does
 * not fit is ellipsised to a fragment: `displ µ…`, `gap…`, `pat`. Naming the
 * quantity and its unit is not decoration on a table of calibrated
 * measurements, and the unit strings are not knowable here — the same speed
 * column reads `µm/min`, `px/min`, `µm/frame` or `px/frame` depending on which
 * calibration axes the result carries.
 *
 * Measured on a canvas rather than by laying the cells out, because the Tracks
 * pane is not guaranteed to be the visible one when the table is built and a
 * `display: none` subtree measures zero.
 */
/** A column head's tooltip: label, note, then unit. */
function headTitle(col) {
  return col.label + (col.note ? ' ' + col.note.replace(/\u00a0/g, ' ') : '')
    + (col.unit ? ' (' + col.unit + ')' : '');
}

function fitColumns(columns, labelEl, unitEl, valueEl, tracks) {
  const ctx = document.createElement('canvas').getContext('2d');
  if (!ctx) return;
  // Letter-spacing is carried separately: it is not part of the `font`
  // shorthand, and on a header of eight-letter words at 0.02em it is the
  // couple of pixels between "fits" and "ellipsised".
  const styleOf = (node) => {
    const cs = getComputedStyle(node);
    return {
      font: cs.fontStyle + ' ' + cs.fontWeight + ' ' + cs.fontSize + '/' + cs.lineHeight
        + ' ' + cs.fontFamily,
      spacing: parseFloat(cs.letterSpacing) || 0,
    };
  };
  const labelStyle = styleOf(labelEl);
  const unitStyle = styleOf(unitEl);
  const valueStyle = valueEl ? styleOf(valueEl) : null;
  const width = (style, text) => {
    if (!text) return 0;
    ctx.font = style.font;
    return ctx.measureText(text).width + style.spacing * text.length;
  };
  for (const col of columns) {
    // The arrow shares the label's line and the dagger the unit's, so each
    // needs room on its own line rather than both on the widest one.
    // The label may wrap onto a second line above its unit, so only its
    // longest word has to fit; the sort arrow follows the last word.
    // A note is read aloud only (`.th-note` is visually hidden), so it costs
    // no width.
    const words = col.label.split(' ');
    let need = Math.max(
      ...words.map((word) => width(labelStyle, word)),
      width(labelStyle, words[words.length - 1]) + ARROW_W,
      width(unitStyle, col.unit) + DAGGER_W
    );
    // And the longest value the column will show, at the cell's own size: the
    // declared widths were set for a smaller face. Only the longest string by
    // character count is measured, so this stays cheap on a large result.
    if (valueStyle && tracks && tracks.length) {
      let longest = '';
      for (const t of tracks) {
        const v = col.value ? col.value(t) : t.stats[col.key];
        const shown = col.digits === 0 ? fmtInt(v) : fmt(v, col.digits);
        if (shown.length > longest.length) longest = shown;
      }
      // Digits measured as zeros: the cells use tabular figures, which canvas
      // text does not, and a proportional "1" is narrower than the cell's.
      // The id is bold when its row is selected or marked, and a split or a
      // merge can add ids, so it is measured bold at four digits or more.
      if (col.key === 'track_id') {
        const bold = { ...valueStyle, font: valueStyle.font.replace(/^(\S+) \S+ /, '$1 650 ') };
        need = Math.max(need, width(bold, '0'.repeat(Math.max(4, longest.length))) + DOT_W + ID_SLACK);
      } else {
        need = Math.max(need, width(valueStyle, longest.replace(/\d/g, '0')));
      }
    }
    col.w = Math.max(col.w, Math.ceil(need) + CELL_PAD);
  }
}

/**
 * `onMark(id)`, when given, receives Cmd- or Ctrl-clicks on a row: they add the
 * track to, or remove it from, the marked set instead of selecting it.
 * `onMarkRange(ids)` receives a Shift-click: every row from the last one
 * clicked to this one, in the order shown. Without it, Shift-click marks one
 * row as Cmd/Ctrl-click does.
 */
export function createTable(root, model, onSelect, onMark, onMarkRange, dotColorOf = (t) => t.color) {
  // The row a Shift-click range starts from: the last row clicked by any means.
  let anchorId = null;
  // When true, a click on the selected row picks it again instead of clearing
  // it. Space and Escape still clear it.
  let clickKeepsSelection = () => false;
  const columns = displayColumns(model);

  // Grid semantics across a virtualised, split-header table.
  //
  // Three things were wrong and each one alone is enough to make the table
  // unreadable aloud. `role="grid"` sat on `.tbl-scroll`, but the header row is
  // a *sibling* of that element — it has to scroll independently — so every
  // `columnheader` lived outside the grid and a screen reader in the table had
  // no column names at all. Inside, `.tbl-sizer` and `.tbl-rows` are generic
  // divs between the grid and its rows, and `grid` may only own `row` or
  // `rowgroup`; two anonymous divs in between break that ownership. And there
  // was no `aria-rowcount`, so the only row count available was the count of
  // *rendered* rows — the virtualiser keeps roughly a screenful, so a 46-track
  // result announced itself as about 24 rows and the other 22 did not exist.
  //
  // So the grid moves up to the element that actually contains both halves, the
  // scroller becomes a `rowgroup`, and the two layout divs are marked
  // presentational so the rows they hold are exposed as the rowgroup's own.
  // Counts and indices are set against `order`, never against what is mounted.
  const head = el('div', { class: 'tbl-head', role: 'row', 'aria-rowindex': '1' });
  const scroll = el('div', {
    class: 'tbl-scroll', tabIndex: 0, role: 'rowgroup',
    'aria-label': 'Track statistics rows',
  });
  const sizer = el('div', { class: 'tbl-sizer', role: 'presentation' });
  const rows = el('div', { class: 'tbl-rows', role: 'presentation' });
  sizer.appendChild(rows);
  scroll.appendChild(sizer);
  clear(root);
  root.setAttribute('role', 'grid');
  root.setAttribute('aria-label', 'Track statistics');
  // +1 column for the verdict; the colour dot is part of the id cell.
  root.setAttribute('aria-colcount', String(columns.length + 1));
  root.appendChild(head);
  root.appendChild(scroll);

  let sortKey = 'track_id';
  let sortDir = 1;
  let order = model.tracks.slice();
  let selectedId = null;
  // Marked tracks (a set the app owns) and an optional row filter, for the
  // "Only marked" view. Both are display state, never curation state.
  let marked = new Set();
  let filter = null;
  const headCells = new Map();
  const arrowCells = new Map();

  // Data columns start at 2, behind the verdict, and must agree with the
  // `aria-colindex` each body cell gets.
  let headColIndex = 1;
  for (const col of columns) {
    headColIndex++;
    // Two lines: the quantity, then its unit. One line forced the unit to
    // compete with the name for the same 46-72 px and the loser was ellipsised
    // away — see `fitColumns`.
    const arrow = el('span', { class: 'arw', text: '' });
    const cell = el('div', {
      class: 'th',
      role: 'columnheader',
      'aria-colindex': String(headColIndex),
      tabIndex: 0,
      title: headTitle(col),
    }, [
      el('div', { class: 'th-l' }, col.note
        ? [el('span', { text: col.label }), el('span', { class: 'th-note sr-only', text: ' ' + col.note }), arrow]
        : [el('span', { text: col.label }), arrow]),
      // Filled by `refreshDerivedColumns` when this column contains any derived
      // value; it annotates the whole column, so it sits with the unit.
      el('div', { class: 'u' }, [
        el('span', { text: col.unit || '' }),
        el('span', { class: 'dv-col', text: '' }),
      ]),
    ]);
    arrowCells.set(col.key, arrow);
    const activate = () => {
      if (sortKey === col.key) sortDir = -sortDir;
      else { sortKey = col.key; sortDir = col.key === 'track_id' ? 1 : -1; }
      resort();
    };
    cell.addEventListener('click', activate);
    cell.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); activate(); }
    });
    if (col.key === 'track_id') cell.classList.add('id-head');
    headCells.set(col.key, cell);
    head.appendChild(cell);
  }

  // Curation verdict, pinned at the front. The table scrolls horizontally and
  // is wider than the panel, so a trailing column is off-screen exactly when a
  // curator is scanning for it. Sortable like the rest, so everything still
  // unreviewed can be pulled to the top — which is the whole review loop.
  const stArrow = el('span', { class: 'arw', text: '' });
  const stHead = el('div', {
    class: 'th pin',
    role: 'columnheader',
    'aria-colindex': '1',
    // The name starts with the word the head shows.
    'aria-label': 'Review: curation status',
    tabIndex: 0,
    title: 'Curation status — ✓ verified, ✕ rejected, empty when not reviewed, ✎ edited '
      + 'by hand; from the assistant, awaiting you: ✓? proposed, ✕? rejected, '
      + '✎? changed. Click to sort what awaits you first, then unreviewed.',
  }, [
    el('div', { class: 'th-l' }, [el('span', { text: 'review' }), stArrow]),
    el('div', { class: 'u' }, [el('span', { text: '' })]),
  ]);
  arrowCells.set(STATUS_SORT_KEY, stArrow);
  stHead.style.width = STATUS_COL_W + 'px';
  stHead.style.left = '0px';
  const activateStatus = () => {
    if (sortKey === STATUS_SORT_KEY) sortDir = -sortDir;
    else { sortKey = STATUS_SORT_KEY; sortDir = 1; }
    resort();
  };
  stHead.addEventListener('click', activateStatus);
  stHead.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); activateStatus(); }
  });
  headCells.set(STATUS_SORT_KEY, stHead);
  head.insertBefore(stHead, head.firstChild);

  // The header row is one Tab stop, not fifteen: Tab lands on the header last
  // focused (the review column at first), and ArrowLeft, ArrowRight, Home and
  // End move along the row. The arrows stop here, so they do not also step
  // the movie.
  const headOrder = [stHead, ...columns.map((c) => headCells.get(c.key))];
  headOrder.forEach((h, i) => {
    h.tabIndex = i === 0 ? 0 : -1;
    h.addEventListener('focus', () => {
      for (const other of headOrder) other.tabIndex = other === h ? 0 : -1;
    });
    h.addEventListener('keydown', (ev) => {
      const to = ev.key === 'ArrowRight' ? i + 1 : ev.key === 'ArrowLeft' ? i - 1
        : ev.key === 'Home' ? 0 : ev.key === 'End' ? headOrder.length - 1 : null;
      if (to === null) return;
      ev.preventDefault();
      ev.stopPropagation();
      headOrder[Math.max(0, Math.min(headOrder.length - 1, to))].focus();
    });
  });

  // Sized only now: `fitColumns` measures the header's own rendered fonts, so
  // the cells have to exist and be styled first. A throwaway row cell gives the
  // value font.
  const probe = el('div', { class: 'tr', 'aria-hidden': 'true' }, [el('div', { class: 'td' })]);
  rows.appendChild(probe);
  fitColumns(columns, stHead.querySelector('.th-l'), stHead.querySelector('.u'),
    probe.firstChild, model.tracks);
  rows.removeChild(probe);
  for (const col of columns) headCells.get(col.key).style.width = col.w + 'px';

  // The verdict and the track id stay put while the measurements scroll under
  // them. A dozen calibrated columns do not fit a 420 px panel, and a row of
  // figures whose track id has scrolled off is a row nobody can use.
  //
  // The verdict column shows only when it has something to say: a track a
  // person verified, rejected or edited, or an assistant's decision waiting
  // for a person. Empty, it took 72 px of a 360 px sheet.
  let PIN_W = 0;
  let reviewShown = null;
  const idHead = headCells.get('track_id');
  idHead.classList.add('pin', 'pin-edge');
  function reviewHasContent() {
    return model.tracks.some((t) => reviewMark(t) || t.edited
      || (t.status && t.status !== STATUS_UNREVIEWED));
  }
  function applyReviewColumn() {
    const shown = reviewHasContent();
    if (shown === reviewShown) return;
    reviewShown = shown;
    PIN_W = shown ? STATUS_COL_W : 0;
    stHead.style.display = shown ? '' : 'none';
    idHead.style.left = PIN_W + 'px';
    // The data columns count from 2 while the verdict is column 1.
    columns.forEach((col, i) => headCells.get(col.key).setAttribute('aria-colindex', String(i + (shown ? 2 : 1))));
    if (!shown && stHead.tabIndex === 0) { stHead.tabIndex = -1; idHead.tabIndex = 0; }
    // Only the sizer: it is what tells `.tbl-scroll` how wide its content is.
    // The header takes its width from the pane and gets its scroll range from
    // its own `flex: none` cells — a `min-width` there would beat the panel's
    // grid track and push the header out over the movie instead of clipping it.
    sizer.style.minWidth = columns.reduce((a, c) => a + c.w, PIN_W) + 'px';
    setLeftInset(PIN_W + columns[0].w);
  }

  // The rows reserve a gutter for the vertical scrollbar and the header does
  // not, so the header's own scroll range is shorter by exactly that much and
  // it stops short of the body — leaving the last column's title cut off at the
  // moment you have scrolled all the way over to read it. Matched with a spacer
  // rather than assumed: the gutter is 0 where the platform overlays its
  // scrollbars and about 15 px where it does not.
  const gutter = el('div', { class: 'tbl-gutter', 'aria-hidden': 'true' });
  head.appendChild(gutter);
  let gutterW = -1;

  /*
   * Indicate horizontal overflow even when the browser hides its scrollbar. Keep the edge
   * treatment away from numeric glyphs.
   */
  const veilL = el('div', { class: 'tbl-veil left', 'aria-hidden': 'true', hidden: true });
  const veilR = el('div', { class: 'tbl-veil right', 'aria-hidden': 'true', hidden: true });
  root.appendChild(veilL);
  root.appendChild(veilR);
  // The left pair starts after the pinned run, not at the pane edge. Pinned
  // columns do not scroll, so covering them says the opposite of what is true —
  // and the first thing the left veil hid was the colour that ties each row to
  // its comet on the movie.
  function setLeftInset(px) {
    veilL.style.left = px + 'px';
  }
  // `fitColumns` has already widened `columns[0]` to whatever its header needs,
  // so this is the pinned run's real width, not its declared one.
  applyReviewColumn();

  /** css offset of each column within the scrolled content. */
  function columnOffsets() {
    const offs = [];
    let at = PIN_W;
    for (const col of columns) { offs.push(at); at += col.w; }
    return offs;
  }

  function updateEdges() {
    const left = scroll.scrollLeft;
    const right = left + scroll.clientWidth;
    const offs = columnOffsets();
    let hiddenL = 0;
    let hiddenR = 0;
    for (let i = 0; i < columns.length; i++) {
      // The first column is in the pinned run and never scrolls away.
      if (i > 0 && offs[i] < left + PIN_W) hiddenL++;
      if (offs[i] + columns[i].w > right) hiddenR++;
    }
    veilL.hidden = hiddenL === 0;
    veilR.hidden = hiddenR === 0;
  }

  function syncHead() {
    const w = scroll.offsetWidth - scroll.clientWidth;
    if (w !== gutterW) {
      gutterW = w;
      gutter.style.width = w + 'px';
    }
    head.scrollLeft = scroll.scrollLeft;
    updateEdges();
  }

  /** `stats.derived`, or null when the document carried every statistic. */
  function derivedKeys(track) {
    const d = track.stats && track.stats.derived;
    return Array.isArray(d) && d.length ? d : null;
  }

  /**
   * Which columns hold at least one derived value.
   *
   * Only used to decide whether a column header carries the mark. The per-cell
   * dagger is positioned out of flow (see `.tr .td .dv`), so marking a cell
   * costs its number no horizontal space and the column stays aligned — which
   * matters on a table whose whole job is letting you compare a figure against
   * the ones above it.
   *
   * The header mark is the part that needs a whole-column answer: sorting by a
   * mixed column ranks measured values against ones worked out from endpoint
   * geometry, and you want to know that before reading an order into it.
   *
   * Recomputed on rebuild, because a curation split or merge changes which
   * tracks exist and not only what their numbers are.
   */
  let derivedColumns = new Set();

  function refreshDerivedColumns() {
    derivedColumns = new Set();
    for (const col of columns) {
      const cell = headCells.get(col.key);
      if (!cell) continue;
      const slot = cell.querySelector('.dv-col');
      const mixed = model.tracks.some((track) =>
        isBrowserDerived(col, derivedKeys(track)) && isNum(track.stats[col.key])
      );
      if (mixed) derivedColumns.add(col.key);
      if (slot) slot.textContent = mixed ? DERIVED_MARK : '';
      const base = headTitle(col);
      // Said on the header as well as the cell, because sorting by a mixed
      // column ranks measured values against ones worked out from endpoint
      // geometry, and that is worth knowing before you read an order into it.
      cell.title = mixed
        ? base + ' — ' + DERIVED_MARK + ' marks values computed here from a '
          + 'track\'s points because the result document did not carry them; '
          + 'this column mixes those with measured ones'
        : base;
    }
  }

  function valueOf(track, key) {
    if (key === STATUS_SORT_KEY) {
      // An assistant decision awaiting a person sorts ahead of everything:
      // it is the first thing a review pass has to settle.
      if (reviewMark(track)) return -1;
      const r = STATUS_RANK[track.status || STATUS_UNREVIEWED];
      return r === undefined ? 0 : r;
    }
    const col = columns.find((c) => c.key === key && c.value);
    const v = col ? col.value(track) : track.stats[key];
    return isNum(v) ? v : NaN;
  }

  function resort() {
    order = (filter ? model.tracks.filter(filter) : model.tracks.slice()).sort((a, b) => {
      const va = valueOf(a, sortKey);
      const vb = valueOf(b, sortKey);
      const na = Number.isNaN(va);
      const nb = Number.isNaN(vb);
      if (na && nb) return a.id - b.id;
      if (na) return 1;
      if (nb) return -1;
      if (va === vb) return a.id - b.id;
      return (va - vb) * sortDir;
    });
    for (const [key, cell] of headCells) {
      const active = key === sortKey;
      cell.setAttribute('aria-sort', active ? (sortDir > 0 ? 'ascending' : 'descending') : 'none');
      const arrow = arrowCells.get(key);
      if (arrow) arrow.textContent = active ? (sortDir > 0 ? '▲' : '▼') : '';
    }
    renderRows(true);
  }

  scroll.addEventListener('scroll', () => {
    syncHead();
    renderRows(false);
  });
  // Tab focus on a header cell scrolls the overflow-hidden head on its own,
  // which would put every column label over the wrong numbers. The body
  // follows the head, and syncHead() then clamps the head to the body.
  head.addEventListener('scroll', () => {
    if (head.scrollLeft !== scroll.scrollLeft) scroll.scrollLeft = head.scrollLeft;
  });

  let lastStart = -1;
  let lastCount = -1;
  // Blank space after the last row, so `revealIn` can lift a row near the end
  // into a band at the top of the box. Zero unless it needed some.
  let tail = 0;

  function renderRows(force) {
    // Never more than a box less one row: after a resize, a filter or a
    // rebuild, scrolled to the end, the last row still shows at the top.
    if (scroll.clientHeight) tail = Math.min(tail, Math.max(0, scroll.clientHeight - ROW_H));
    sizer.style.height = Math.max(1, order.length * ROW_H + tail) + 'px';
    // The whole result, not the mounted window. This is the number a screen
    // reader says out loud, and the window is roughly a screenful.
    root.setAttribute('aria-rowcount', String(order.length + 1));
    const viewH = scroll.clientHeight || 200;
    const start = Math.max(0, Math.floor(scroll.scrollTop / ROW_H) - OVERSCAN);
    const count = Math.min(order.length - start, Math.ceil(viewH / ROW_H) + OVERSCAN * 2);
    if (!force && start === lastStart && count === lastCount) return;
    lastStart = start;
    lastCount = count;

    // Rebuilding a virtual window removes its row elements. If one of those
    // rows owns DOM focus, clearing the window silently drops focus to <body>
    // and takes a keyboard/screen-reader user out of the grid. Preserve focus
    // on the replacement row when it remains in the window; when scrolling
    // moved it out, hand focus to the labelled rowgroup. Arrow navigation from
    // there still resumes from `selectedId` and reveals the next real row.
    const active = document.activeElement;
    const focusedRow = active instanceof Element && rows.contains(active)
      ? active.closest('.tr')
      : null;
    const focusedId = focusedRow?.getAttribute('data-id') ?? null;

    clear(rows);
    if (!order.length) {
      rows.style.transform = 'none';
      rows.appendChild(el('div', {
        class: 'empty',
        text: filter && model.tracks.length
          ? 'None of the marked tracks remain. Turn off Only marked to see every track.'
          : 'No tracks in this result. Check the QC flags on the Summary tab.',
      }));
      return;
    }
    rows.style.transform = 'translateY(' + start * ROW_H + 'px)';
    for (let i = 0; i < count; i++) {
      const track = order[start + i];
      if (!track) break;
      // Position in `order`, offset past the header. Without this a row that is
      // physically third in the DOM announces as the third row of the result
      // however far down the list it actually is.
      rows.appendChild(buildRow(track, start + i + 2));
    }
    syncTabStop();
    if (focusedId !== null) {
      const replacement = rows.querySelector('.tr[data-id="' + focusedId + '"]');
      (replacement || scroll).focus({ preventScroll: true });
    }
  }

  function buildRow(track, rowIndex) {
    // A one-point "track" is a detection that never linked to anything. It is
    // not a trajectory, and counting it alongside real tracks overstates how
    // much data there is — so it is dimmed and says why on hover.
    const stub = track.n < 2;
    const status = track.status || STATUS_UNREVIEWED;
    const mark = STATUS_MARK[status] || STATUS_MARK[STATUS_UNREVIEWED];
    const parts = ['Track ' + track.id];
    if (stub) parts.push('a single unlinked point, not a trajectory');
    const isMarked = marked.has(track.id);
    if (isMarked) parts.push('marked');
    const pending = reviewMark(track);
    if (pending) parts.push(pending.name);
    else if (status !== STATUS_UNREVIEWED) parts.push(mark.name);
    if (track.review && track.review.changed && pending && pending.key !== 'changed') {
      parts.push(REVIEW_MARKS[2].name);
    }
    if (track.created) {
      parts.push('created in curation for a missed comet — no detection lies behind its points');
    }
    if (track.edited) {
      parts.push('edited — geometry statistics recomputed; phase measurements withheld until the assistant recomputes them');
    }
    const derivedHere = derivedKeys(track);
    if (derivedHere) {
      parts.push(DERIVED_MARK + ' ' + derivedHere.length + ' value'
        + (derivedHere.length === 1 ? '' : 's')
        + ' computed here from this track\'s points, not read from the result');
    }
    const row = el('div', {
      class: 'tr' + (track.id === selectedId ? ' sel' : '') + (stub ? ' stub' : '') +
        (status === STATUS_REJECTED ? ' rejected' : '') +
        (status === STATUS_VERIFIED ? ' verified' : '') +
        (pending ? ' pending' : '') +
        (isMarked ? ' marked' : ''),
      role: 'row',
      tabIndex: -1,
      'aria-selected': track.id === selectedId ? 'true' : 'false',
      'aria-rowindex': String(rowIndex),
      'data-id': String(track.id),
      'data-status': status,
      title: parts.join(' — '),
    });
    const st = el('div', {
      class: 'td status pin' + (pending ? ' pending' : mark.cls ? ' ' + mark.cls : ''),
      role: 'gridcell',
      'aria-colindex': '1',
      'aria-label': pending ? pending.name : mark.name,
      'data-review': pending ? pending.key : null,
      text: pending ? pending.glyph : (track.edited ? '✎' : '') + mark.glyph,
    });
    st.style.width = STATUS_COL_W + 'px';
    st.style.left = '0px';
    if (reviewShown) row.appendChild(st);
    const keys = derivedKeys(track);
    // Data columns start at 2 while the verdict takes 1.
    let colIndex = reviewShown ? 1 : 0;
    for (const col of columns) {
      colIndex++;
      const v = col.value ? col.value(track) : track.stats[col.key];
      const shown = col.digits === 0 ? fmtInt(v) : fmt(v, col.digits);
      // `indexOf` on a list of at most six keys, rather than a Set built per
      // row: this runs for every visible cell on every scroll frame.
      const isDerived = derivedColumns.has(col.key)
        && isBrowserDerived(col, keys) && isNum(v);
      const cell = isDerived
        ? el('div', {
          class: 'td derived',
          role: 'gridcell',
          // A gridcell's label replaces its text for a screen reader, so the
          // value has to be repeated here. The glyph carries the same meaning
          // visually, and neither depends on colour.
          'aria-label': shown + (col.unit ? ' ' + col.unit : '')
            + ', derived from this track\'s points',
        }, [
          el('span', { text: shown }),
          el('span', { class: 'dv', text: DERIVED_MARK, 'aria-hidden': 'true' }),
        ])
        : el('div', { class: 'td', role: 'gridcell', text: shown });
      cell.setAttribute('aria-colindex', String(colIndex));
      cell.style.width = col.w + 'px';
      // The id travels with the verdict; see `PIN_W`. Its colour dot is the
      // track's identity on the movie, so it sits before the number.
      if (col.key === 'track_id') {
        cell.classList.add('pin', 'pin-edge', 'id');
        cell.style.left = PIN_W + 'px';
        const dot = el('span', { class: 'dot', 'aria-hidden': 'true' });
        dot.style.background = dotColorOf(track);
        cell.insertBefore(dot, cell.firstChild);
        if (isMarked) cell.setAttribute('aria-label', shown + ', marked');
      }
      row.appendChild(cell);
    }
    const activate = () => onSelect(track.id === selectedId ? null : track.id);
    row.addEventListener('click', (ev) => {
      if (onMarkRange && ev.shiftKey && !ev.metaKey && !ev.ctrlKey) {
        const from = anchorId === null ? -1 : order.findIndex((t) => t.id === anchorId);
        const to = order.findIndex((t) => t.id === track.id);
        if (from >= 0 && to >= 0) {
          const lo = Math.min(from, to);
          const hi = Math.max(from, to);
          onMarkRange(order.slice(lo, hi + 1).map((t) => t.id));
        } else if (onMark) {
          onMark(track.id);
        }
        anchorId = track.id;
        return;
      }
      anchorId = track.id;
      if (onMark && (ev.shiftKey || ev.metaKey || ev.ctrlKey)) { onMark(track.id); return; }
      if (track.id === selectedId && clickKeepsSelection()) { onSelect(track.id); return; }
      activate();
    });
    row.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      ev.preventDefault();
      // Enter selects and keeps the selection; Space still toggles it.
      if (ev.key === 'Enter') onSelect(track.id);
      else activate();
    });
    return row;
  }

  /** One row is a Tab stop: the selected one, else the first mounted one.
   *
   *  Every row was `tabIndex = 0`, so Tab walked the whole mounted window —
   *  about thirty rows at 900 px — before it reached the playback controls, and
   *  the count changed with the scroll position. A grid is one stop; ArrowUp and
   *  ArrowDown move within it (see the keydown handler below), which is how the
   *  ARIA grid pattern is meant to be used. */
  function syncTabStop() {
    const stop = rows.querySelector('.tr.sel') || rows.querySelector('.tr');
    for (const row of rows.children) {
      if (row.classList.contains('tr')) row.tabIndex = row === stop ? 0 : -1;
    }
  }

  function setSelected(id) {
    if (id === selectedId) return;
    selectedId = id;
    for (const row of rows.children) {
      const selected = row.getAttribute('data-id') === String(id);
      row.classList.toggle('sel', selected);
      row.setAttribute('aria-selected', selected ? 'true' : 'false');
    }
    syncTabStop();
  }

  /** Scroll the selected row into view without stealing focus. */
  function reveal(id) {
    const idx = order.findIndex((t) => t.id === id);
    if (idx < 0) return;
    const top = idx * ROW_H;
    const viewH = scroll.clientHeight || 200;
    if (top < scroll.scrollTop || top + ROW_H > scroll.scrollTop + viewH) {
      scroll.scrollTop = Math.max(0, top - viewH / 2 + ROW_H / 2);
      renderRows(true);
      // Scroll anchoring undid part of a short move (see `revealIn`): at
      // 1280 px, ArrowDown left the selected row below the box.
      scroll.scrollTop = Math.max(0, top - viewH / 2 + ROW_H / 2);
    }
  }

  /** Scroll the rows, not the page, so the row lies inside `top`..`bottom`
   *  (window coordinates), the part of the table the viewer can see. `reveal`
   *  measures the whole box; below 900 px the box runs past the window and
   *  under the pinned transport, so it called a hidden row visible. False
   *  when under a row of the table shows, or the row cannot reach that band. */
  function revealIn(id, top, bottom) {
    const idx = order.findIndex((t) => t.id === id);
    const box = scroll.getBoundingClientRect();
    if (idx < 0 || !box.height) return false;
    const from = Math.max(0, top - box.top);
    const to = Math.min(scroll.clientHeight, bottom - box.top);
    if (to - from < ROW_H) return false;
    const at = () => idx * ROW_H - scroll.scrollTop;
    if (at() < from || at() + ROW_H > to) {
      const want = Math.max(0, idx * ROW_H - from - (to - from - ROW_H) / 2);
      tail = Math.max(0, Math.ceil(want + scroll.clientHeight - order.length * ROW_H));
      sizer.style.height = Math.max(1, order.length * ROW_H + tail) + 'px';
      scroll.scrollTop = want;
      renderRows(true);
      // Rebuilding the window removes the rows above, and the browser's scroll
      // anchoring pulled the position back by their height (67 px to 0).
      scroll.scrollTop = want;
    }
    return at() >= from - 1 && at() + ROW_H <= to + 1;
  }

  scroll.addEventListener('keydown', (ev) => {
    if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
    // Alt+arrows nudge a point in Curate mode; they are not row navigation.
    if (ev.altKey || ev.metaKey || ev.ctrlKey) return;
    ev.preventDefault();
    // A grid's reading cursor follows its selection. Keeping focus on the old
    // row while ArrowUp/ArrowDown selected another one made a screen reader
    // announce stale cells, and eventually virtualization could remove the
    // focused row from the DOM altogether. Prefer the focused row as the
    // navigation origin, then synchronously focus the newly revealed row.
    const focusedRow = ev.target instanceof Element ? ev.target.closest('.tr') : null;
    const focusedId = focusedRow ? Number(focusedRow.getAttribute('data-id')) : null;
    const originId = Number.isFinite(focusedId) ? focusedId : selectedId;
    const idx = order.findIndex((t) => t.id === originId);
    const next = ev.key === 'ArrowDown'
      ? Math.min(order.length - 1, idx < 0 ? 0 : idx + 1)
      : Math.max(0, idx < 0 ? 0 : idx - 1);
    const track = order[next];
    if (track) {
      onSelect(track.id);
      reveal(track.id);
      rows.querySelector('.tr[data-id="' + track.id + '"]')?.focus({ preventScroll: true });
    }
  });

  refreshDerivedColumns();
  resort();
  syncHead();

  return {
    setSelected(id) { setSelected(id); reveal(id); },
    revealIn,
    keepSelectionOnClick(fn) { clickKeepsSelection = fn; },
    refresh() { syncHead(); renderRows(true); },
    /** Re-read `model.tracks` from scratch. Needed after a curation edit,
     *  because a split or a merge changes which tracks exist, not just what
     *  their numbers are. */
    rebuild() { refreshDerivedColumns(); applyReviewColumn(); resort(); },
    /** Replace the marked set and the row filter (null shows every track). */
    setMarks(ids, rowFilter) {
      marked = ids;
      filter = rowFilter || null;
      resort();
    },
    get order() { return order; },
  };
}

/** The table's CSV header, in the contract's `*_tracks.csv` column order: the
 *  track statistics, then `path_speed_qc_status`, `track_review_status` and
 *  `growth_rate_status`.
 *  `python/tests/test_csv_headers_agree_across_components.py` compares this
 *  list with Python's and the connector's. */
export const TRACKS_TABLE_CSV_COLUMNS = [
  'track_id', 'start_frame', 'end_frame', 'n_points', 'n_gaps', 'duration_s',
  'displacement_um', 'path_length_um', 'straightness', 'mean_path_speed_um_min',
  'path_speed_sd_um_min', 'direction_rad', 'msd_alpha', 'path_speed_qc_status',
  'track_review_status', 'growth_rate_status',
];

/** CSV of the whole table, in the contract's `*_tracks.csv` column order. */
export function tracksCsv(model) {
  if (model.exportsAvailable === false) {
    throw new Error('Track export requires a verified, unstrided result timeline.');
  }
  const stats = TRACKS_TABLE_CSV_COLUMNS.slice(0, TRACKS_TABLE_CSV_COLUMNS.indexOf('path_speed_qc_status'));
  const lines = [TRACKS_TABLE_CSV_COLUMNS.join(',')];
  const growthStatus = growthRateCsvStatus(model);
  for (const t of model.tracks) {
    const row = stats.map((column) => {
      const v = t.stats[TRACKS_CSV_STAT_KEY[column] || column];
      return isNum(v) ? String(Number(v.toFixed(6))) : '';
    });
    row.push(pathSpeedQcStatus(model, t), t.status || STATUS_UNREVIEWED, growthStatus);
    lines.push(row.join(','));
  }
  return lines.join('\n') + '\n';
}

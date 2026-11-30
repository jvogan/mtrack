// Application shell: builds the DOM, wires the transport, the overlay controls,
// the panels and the keyboard map. Entry point at the bottom.

import { ViewerError, el, clear, fmt, fmtBytes, fmtSig, downloadBlob, assertSafeJsonText } from './util.js';
import { buildModel, openingFrame, pointAtFrame, sourceFrameAt, timelineFrameAtSource } from './model.js';
import { parseBundleJson, verifyStandaloneBundle } from './identity.js';
import { decodeSheets } from './sheets.js';
import { createStage } from './stage.js';
import { createPlayer, SPEEDS, BASE_FPS, speedLabel } from './player.js';
import { COLOR_MODES, TAIL_OPTIONS, dotColor, openingColorMode, rememberColorMode } from './overlay.js';
import { createTable, REVIEW_MARKS, reviewMark, trackGrowthRate } from './table.js';
import { renderSummary, renderTrackPanel, tableTrackName } from './panels.js';
import { growthHeadline, quantityShown, renderResultBlock, trustChip, trustEntry, trustUnreadable } from './result.js';
import { createKymograph } from './kymo.js';
import { createPlots } from './plots.js';
import { resetTheme } from './chart.js';
import { resetCurationTheme } from './overlay.js';
// One line, deliberately: viewer/build.mjs strips imports with a per-line
// regex, so a wrapped import statement would survive into the bundle and the
// page would die with "Cannot use import statement outside a module". The build
// now refuses the wrapped form by name and line rather than shipping it, so
// this is a convention with a guard behind it, not a convention on trust.
import { createCuration, groundTruthDoc, operationTrackId, STATUS_REJECTED, STATUS_VERIFIED } from './curate.js';
import { createMarks, mountTools, bindCopyButton, fillFijiMenu, mountMarksPanel } from './tools.js';
import { sourceMovieChecksum, validateMarks } from './marks.js';
import { EXPORT_SCOPES, EXPORT_COLUMNS, scopeInfo, scopedTracks, segmentsUnavailableReason, blankedColumns, scopedTracksCsv, scopedPointsCsv, scopedSegmentsCsv, scopedSummaryCsv, segmentRowCount, summaryRowCount, modelCsvPreamble } from './exports.js';

const MAX_CURATION_LOG_FILE_BYTES = 16 * 1024 * 1024;

/** The keyboard map, in one place so the help panel and the handler cannot
 *  drift apart. The movie keys work in and out of curation, and this list is
 *  the only place the viewer names them; a button title is not somewhere
 *  anyone reads. Curation is repetitive work, so every operation is reachable
 *  without leaving the home row. */
const MOVIE_KEYS = [
  ['Space', 'play'],
  ['← → , .', 'step (⇧ ×10)'],
  ['< >', 'step one frame'],
  ['wheel ⌥-wheel', 'zoom, step frames'],
  ['Home End', 'ends'],
  ['f + −', 'fit, zoom'],
  ['[ ]', 'track ends'],
  ['Space-drag', 'pan, with any tool'],
  ['⌘-click', 'mark'],
  ['⇧-click', 'mark rows'],
  ['Esc', 'cancel, back to Pick'],
  ['?', 'help'],
];
const DRAWING_KEYS = [
  ['Enter t', 'keep the drawing'],
  ['Backspace', 'take back a corner'],
  ['Delete', 'delete the picked mark'],
  ['c', 'copy marks for chat'],
];
const CURATION_KEYS = [
  ['j s x', 'join, split, reject'],
  ['v', 'verify'],
  ['a', 'add a point, or a new track'],
  ['drag Alt+←→↑↓', 'move point (⇧ 5 px)'],
  ['Delete', 'delete point'],
  ['n ⇧N', 'next, previous unreviewed'],
  ['y d', 'confirm, decline the assistant’s edit'],
  ['⌘Z ⇧⌘Z', 'undo, redo'],
];

// What a mark is, wherever "marked" sits beside Verify and Reject.
const MARK_GLOSS = 'Marked: picked with ⌘/Ctrl-click to view or export together. Not a review verdict.';

/* Stats (the `summary` pane) sits second, ahead of Selected.
 *
 * It was third, and the QC flags are the last section on it, so the only WARN
 * a run raises — the one that says over half the linked tracks were discarded —
 * took two tabs sideways and four sections of scrolling to reach. "Selected" is
 * empty until the reader picks a track, so it was also the one tab with nothing
 * in it standing between the table and the findings. The flag chip in the
 * header is the other half of this: it states the count where the reader
 * already is, and clicking it lands on the flags themselves. */
const TABS = [
  { id: 'tracks', label: 'Tracks', flush: true },
  { id: 'marks', label: 'Marks' },
  { id: 'summary', label: 'Results' },
  { id: 'track', label: 'Track' },
];

/** Flag counts by severity, worst first, for the QC badge in the header. */
function flagTally(flags) {
  const counts = { error: 0, warn: 0, info: 0 };
  for (const f of flags) {
    if (counts[f.level] === undefined) counts.info++;
    else counts[f.level]++;
  }
  const parts = [];
  if (counts.error) parts.push(counts.error + (counts.error === 1 ? ' error' : ' errors'));
  if (counts.warn) parts.push(counts.warn + (counts.warn === 1 ? ' warning' : ' warnings'));
  if (counts.info) parts.push(counts.info + ' info');
  return {
    counts,
    total: flags.length,
    /** Amber or red are earned; a run whose only flags are informational is
     *  not a run with a problem, and colouring it as one is what teaches a
     *  reader to skip the colour. */
    alert: counts.error > 0 || counts.warn > 0,
    level: counts.error > 0 ? 'bad' : counts.warn > 0 ? 'warn' : '',
    text: parts.length ? 'QC: ' + parts.join(', ') : 'No QC flags',
  };
}

/** An independent on/off control. `cls` defaults to the toggle-chip look; the
 *  pressed state is `aria-pressed`, which the stylesheet reads. */
/** The accessible name for a button whose description does not contain its
 *  visible word: the word first, so a voice command that says what the button
 *  shows finds it. A description that already starts with the word is kept. */
function nameWithLabel(label, aria) {
  const word = label.replace(/[‹›…]/g, '').trim();
  if (aria.toLowerCase().startsWith(word.toLowerCase())) return aria;
  return word + ': ' + aria.charAt(0).toLowerCase() + aria.slice(1);
}

function toggleButton(label, aria, pressed, onChange, cls) {
  // The visible word is the accessible name, so a voice command that says
  // what the button shows finds it; the description is the tooltip.
  const btn = el('button', {
    class: cls || 'btn tog',
    type: 'button',
    'aria-pressed': pressed ? 'true' : 'false',
    title: aria,
  }, [el('span', { class: 'txt', text: label })]);
  btn.addEventListener('click', () => {
    const next = btn.getAttribute('aria-pressed') !== 'true';
    btn.setAttribute('aria-pressed', next ? 'true' : 'false');
    onChange(next);
  });
  return btn;
}

function iconButton(glyph, aria, onClick, cls) {
  const btn = el('button', {
    class: cls || 'btn icon quiet',
    type: 'button',
    'aria-label': aria,
    title: aria,
    text: glyph,
  });
  btn.addEventListener('click', onClick);
  return btn;
}

/** Whether the page is currently dark. Light is the default: a page with no
 *  data-theme, or `light`, is light; `dark` is dark; and only `auto` follows
 *  the operating system's preference. */
function currentThemeIsDark() {
  const attr = document.documentElement.getAttribute('data-theme');
  if (attr === 'dark') return true;
  if (attr === 'auto') {
    return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  }
  return false;
}

function selectControl(aria, options, value, onChange) {
  const sel = el('select', { class: 'sel', 'aria-label': aria, title: aria });
  for (const o of options) {
    sel.appendChild(el('option', { value: o.id, text: o.label, selected: o.id === value }));
  }
  sel.addEventListener('change', () => onChange(sel.value));
  return sel;
}

/** A select inside the wrapper that draws its chevron. */
function selectWrap(sel) {
  return el('span', { class: 'sel-wrap' }, [sel]);
}

/* Strip icons, drawn as one stroked path each: the page loads nothing. */
const SHELL_SVG_NS = 'http://www.w3.org/2000/svg';
const SHELL_ICONS = {
  undo: 'M7 4 3 8l4 4M3 8h8.5a3.5 3.5 0 0 1 0 7H9',
  layers: 'M9 2.5 16 6l-7 3.5L2 6zM2 9.5 9 13l7-3.5M2 13l7 3.5 7-3.5',
  fiji: 'M6 6h9v9H6zM12 6V3H3v9h3',
  results: 'M2.5 3.5h13v11h-13zM2.5 7.5h13M2.5 11h13M7 7.5v7',
  chat: 'M3 3.5h12v8.5H8l-3.5 3v-3H3z',
};
function shellIcon(name) {
  const svg = document.createElementNS(SHELL_SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 18 18');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const path = document.createElementNS(SHELL_SVG_NS, 'path');
  path.setAttribute('d', SHELL_ICONS[name]);
  path.setAttribute('fill', 'none');
  path.setAttribute('stroke', 'currentColor');
  path.setAttribute('stroke-width', '1.6');
  path.setAttribute('stroke-linecap', 'round');
  path.setAttribute('stroke-linejoin', 'round');
  svg.appendChild(path);
  return svg;
}

function viewerModel(bundle, options) {
  return buildModel(bundle, {
    // The only two callers are boot(), which recomputes the inline identity,
    // and the connector bridge, which validates it before transport. Only a
    // literal `true` passes: a `!!` coercion turned the bridge's honest
    // 'unavailable' into verified, which is the one value that must not be
    // trusted. `buildModel` already fails closed on anything else.
    identityVerified: options ? options.identityVerified : undefined,
  });
}

export function mount(bundle, host, title, options, model = viewerModel(bundle, options)) {
  const app = el('div', { id: 'mtrack-app' });
  clear(host);
  host.appendChild(app);
  let disposed = false;
  const ownedTimers = new Set();
  const downloadUrls = new Set();
  const pendingHostSaves = new Set();
  const pendingFileReaders = new Set();
  let fileLoadGeneration = 0;
  let textDeliveryVersion = 0;
  // Built with the side panel's Export tab further down; `refreshExport` is a
  // no-op until then, because marks and curation can change before it exists.
  let exportUi = null;
  let exportScope = 'all';

  function later(callback, delay) {
    let timer = null;
    timer = setTimeout(() => {
      ownedTimers.delete(timer);
      callback();
    }, delay);
    ownedTimers.add(timer);
    return timer;
  }

  function cancelLater(timer) {
    if (timer === null || !ownedTimers.delete(timer)) return;
    clearTimeout(timer);
  }

  function deferDownloadRevoke(url) {
    downloadUrls.add(url);
    later(() => {
      if (!downloadUrls.delete(url)) return;
      URL.revokeObjectURL(url);
    }, 4000);
  }

  function cancelPendingFileReads() {
    fileLoadGeneration++;
    for (const reader of pendingFileReaders) {
      try { reader.abort(); } catch (err) { /* already complete */ }
    }
    pendingFileReaders.clear();
  }

  /* ── header ─────────────────────────────────────────────── */

  // The line above already says "mtrack", so a title of "mtrack — name" shows only the name.
  const headingText = (title || model.source.filename || 'tracking result').replace(/^mtrack — /u, '');
  // Cut to one line by the stylesheet, so the whole name is one hover away.
  const heading = el('h1', { title: headingText, text: headingText });

  /* The facts, as one sentence: frames, size, calibration, tracks, the region
   * when the analysis covers one, and the QC count. Each value keeps the
   * precision the header has always shown. */
  const facts = el('p', { class: 'facts' });
  // A run that read part of a longer movie says which source frames frame 0
  // onwards are: "30 frames (source 20–49 of 127)".
  const win = model.sourceWindow;
  const windowText = win
    ? ' (source ' + win.first + '–' + win.last +
      (win.step > 1 ? ' step ' + win.step : win.step === 0 ? ', uneven,' : '') +
      ' of ' + win.total + ')'
    : '';
  const factParts = [
    model.nFrames + (model.nFrames === 1 ? ' frame' : ' frames') + windowText,
    // Width × height, as the stage badge prints it.
    model.width + ' × ' + model.height + ' px',
  ];
  // A movie read from a z-stack or a multi-channel file says which plane (or
  // projection) and which channel the picture and the numbers come from, in
  // the reply's words; planes and channels count from 0. Results that do not
  // record the file's plane or channel count say nothing (params.load).
  {
    const load = model.result && model.result.params && typeof model.result.params.load === 'object'
      ? model.result.params.load || {} : {};
    const int = (v) => (Number.isSafeInteger(v) && v >= 0 ? v : null);
    const nz = int(load.source_n_z_planes);
    const nc = int(load.source_n_channels);
    if (nz !== null && nz > 1) {
      const zi = int(load.source_z_index);
      const text = zi !== null ? 'z plane ' + zi + ' of ' + nz
        : load.z_reduction === 'max' ? 'maximum projection of ' + nz + ' planes'
          : load.z_reduction === 'mean' ? 'mean of ' + nz + ' planes' : '';
      if (text) factParts.push(text);
    }
    if (nc !== null && nc > 1 && int(load.channel) !== null) factParts.push('channel ' + load.channel + ' of ' + nc);
  }
  // Three significant digits, no trailing zeros, as the other pages print them.
  if (model.calib.hasSpatial) factParts.push(String(Number(model.calib.pixelSizeUm.toPrecision(3))) + ' µm/px');
  if (model.calib.hasTemporal) factParts.push(String(Number(model.calib.sourceIntervalS.toPrecision(3))) + ' s/frame');
  // Three track counts exist and each has its own name on every surface:
  // linked tracks (summary.n_tracks), analysed tracks (the stored ones, past
  // the length filter) and tracks with growth (a rate's n_tracks_contributing).
  // Name which tracking population this count describes.
  const trackName = tableTrackName(model, model.tracks.length, 'tracks in the table');
  factParts.push(model.tracks.length + ' ' + (model.tracks.length === 1 ? trackName.replace('tracks', 'track') : trackName));
  facts.appendChild(document.createTextNode(factParts.join(' · ')));

  // Supplied inputs change what the numbers describe, so the header says so
  // where a reader would otherwise assume the whole field and mtrack's own
  // detector.
  const region = model.analysisRegion;
  if (region) {
    const share = region.fractionOfField === null
      ? 'part of the field'
      : fmtSig(region.fractionOfField * 100, 2) + '% of the field';
    const area = region.areaUm2 !== null
      ? fmtSig(region.areaUm2, 3) + ' µm²'
      : region.areaPx2 !== null ? fmtSig(region.areaPx2, 3) + ' px²' : '';
    facts.appendChild(document.createTextNode(' · '));
    facts.appendChild(el('span', {
      class: 'region-fact',
      title: 'The analysis covers a region of interest, ' + share +
        (area ? ' (' + area + ')' : '') + '. Counts and rates describe the region, ' +
        'not the whole field.' + (region.problem ? ' Its outline cannot be drawn: ' +
        region.problem + '.' : ''),
      text: 'region ' + share,
    }));
  }

  /* The QC verdict, where the reader already is.
   *
   * Everything the flag cards say is good — severity, machine code, the number,
   * the threshold it crossed, two remedies. None of it was reachable without
   * knowing to go and look: a reader who opens the viewer, reads the track
   * table and closes it never learns that a check failed. This badge is the one
   * piece of that which is unconditionally on screen, and it is a button, so
   * the count is also the way to the cards it counts. */
  /* With `qc.trust` the chip says the growth-rate status in words, which is
   * what a reader needs from it; counting flags said "QC: 4 warnings" on runs
   * whose rate was fine and on runs whose rate must not be quoted alike. A
   * file written before `qc.trust` keeps the count. */
  const tally = flagTally(model.flags);
  const chip = trustChip(model);
  const flagChip = el('button', {
    class: 'flag-link' + (chip ? (chip.level ? ' ' + chip.level : '') : (tally.level ? ' ' + tally.level : '')),
    type: 'button',
    title: chip ? chip.title : tally.total
      ? 'Open the ' + tally.total + (tally.total === 1 ? ' flag' : ' flags')
      : 'No flags. Open Stats.',
    'aria-label': chip ? chip.aria
      : (tally.total ? tally.text + ' (quality-control flags)' : tally.text)
        + '. Open the flags.',
    text: chip ? chip.text : tally.text,
  });
  flagChip.addEventListener('click', () => showFlags());
  // The result block says the same thing, so the chip shows only while the
  // side panel, and the block in it, is collapsed (style.css, .hdr-chip).
  facts.appendChild(el('span', { class: 'hdr-chip' }, [' · ', flagChip]));

  /* Defects in the science, as sentences on the warning fill. Each sentence is
   * a `.chip` span because the connector's identity seam reads `.chip` text. */
  const alerts = [];
  // An axis a blocking reason rejects is shown as unknown; say which it is.
  if (!model.calib.hasSpatial) {
    alerts.push(model.calib.suspectPixelSizeUm !== null && model.calib.suspectPixelSizeUm !== undefined
      ? 'A check rejects the pixel size, so distances are in px.' : 'Pixel size unknown, so distances are in px.');
  }
  if (!model.calib.hasTemporal) {
    alerts.push(model.calib.suspectIntervalS !== null && model.calib.suspectIntervalS !== undefined
      ? 'A check rejects the frame interval, so times are in frames.' : 'Frame interval unknown, so times are in frames.');
  }
  if (model.calib.frameStride > 1) {
    alerts.push('One frame in ' + model.calib.frameStride + ' is shown (' + model.calib.frameStride +
      '× stride) · view only: curation and exports are off.');
  }
  // The connector's identity seam looks for the literal "unverified · view
  // only" in the built viewer, so the sentence keeps that phrase.
  if (!model.identityVerified) {
    alerts.push('Result identity unverified · view only: curation and exports are off.');
  }
  const hdrAlert = el('p', { class: 'hdr-alert status-line warn', role: 'note', hidden: true });
  for (const sentence of alerts) hdrAlert.appendChild(el('span', { class: 'chip', text: sentence }));
  if (model.detector) {
    const d = model.detector;
    const tracks = d.what === 'Tracks';
    hdrAlert.appendChild(el('span', {
      class: 'chip detector-chip',
      title: tracks
        ? 'Tracks were supplied by ' + d.name + ', not linked by mtrack, so mtrack could not check how they ' +
          'were made. Check the overlay against the movie before quoting a number.'
        : 'Detections were supplied by ' + d.name + (d.version ? ' ' + d.version : '') +
          ', not found by mtrack’s detector, so mtrack could not check their quality. ' +
          'Check the overlay against the movie before quoting a number.',
      text: tracks
        ? 'Tracks from ' + d.name + ': mtrack did not check how they were made.'
        : 'Detections from ' + d.name + ': mtrack did not check their quality.',
    }));
  }
  if (model.simulation) {
    // A simulated movie: the known answer beside the measured one.
    const sim = model.simulation;
    hdrAlert.appendChild(el('span', {
      class: 'chip sim-chip',
      'data-simulated': '',
      title: 'A movie simulated by mtrack' + (sim.preset ? ' (preset ' + sim.preset + ')' : '') +
        '. The true rate is the median of the growth rates the simulator drew.',
      text: 'Simulated' + (sim.trueGrowth !== null ? ': true rate ' + fmtSig(sim.trueGrowth, 3) + ' µm/min' : ''),
    }));
  }
  hdrAlert.hidden = !hdrAlert.childElementCount;
  // One 24 px line in the panel; the whole of it is the tooltip.
  hdrAlert.title = [...hdrAlert.children].map((c) => c.textContent).join(' ');
  // The facts sentence is the title's tooltip: one hover away, no row of its own.
  heading.title = headingText + '\n' + facts.textContent.replace(/ · [^·]*$/, '');
  /* The answer, beside the file name: the growth rate and its trust word. A
   * click opens Results. A withheld rate prints its status, never a number. */
  const growthBtn = el('button', { class: 'growth-chip', type: 'button' });
  growthBtn.addEventListener('click', () => showSummarySection('.result-block'));
  function refreshGrowth() {
    const g = growthHeadline(model);
    const withheld = g.word === 'withheld';
    clear(growthBtn);
    growthBtn.appendChild(el('span', { class: 'g-lbl', text: withheld ? 'Growth rate' : 'Growth' }));
    if (g.value !== null) {
      growthBtn.appendChild(el('span', { class: 'g-num', text: g.value }));
      growthBtn.appendChild(el('span', { class: 'g-unit', text: g.unit }));
    }
    const word = g.word.charAt(0).toUpperCase() + g.word.slice(1);
    growthBtn.appendChild(el('span', { class: 'badge-pill' + (g.level ? ' ' + g.level : ''), text: word }));
    const said = 'Growth rate ' + (g.value !== null ? g.value + ' ' + g.unit + ', ' : '') + g.word.toLowerCase()
      + (withheld ? ' for this run' : '');
    growthBtn.title = said + '. Open Results.';
    growthBtn.setAttribute('aria-label', said + ': open Results');
  }
  const header = el('header', { class: 'hdr' }, [heading, growthBtn]);
  app.appendChild(header);
  app.appendChild(hdrAlert);

  /* ── stage + panel ──────────────────────────────────────── */

  const stageEl = el('div', { class: 'stage' });
  /* The colour key sits on the image, bottom left, as one line; the keys for
   * rings, events and lines are in Layers beside their switches. */
  const legendStrip = el('div', { class: 'legend-strip', role: 'note', 'aria-label': 'Colour key' });
  const stageBox = el('div', { class: 'stage-box' }, [stageEl, legendStrip]);
  // The drawer: closed by default, its tab row under the frame slider.
  const side = el('aside', { class: 'side drawer', 'aria-label': 'Tables and results' });

  const tabStrip = el('div', { class: 'tabs', role: 'tablist' });
  const drawerBtn = el('button', {
    class: 'btn icon quiet drawer-toggle', type: 'button', 'aria-expanded': 'false',
    'aria-label': 'Open the drawer', title: 'Open the drawer', text: '˄',
  });
  const tabBar = el('div', { class: 'tabbar' }, [tabStrip, drawerBtn]);
  const panes = new Map();
  const tabButtons = new Map();
  let activeTab = 'tracks';
  const closeTabTip = 'Click again to close the drawer';

  let resultsBtn = null;   // the strip's Results, built with the strip
  function drawerIsOpen() { return app.classList.contains('drawer-open'); }
  /** The picked track's comet on this frame (or its nearest point) on screen
   *  at the current zoom: centred when it is off screen, else left alone. */
  function trackIntoView(track) {
    if (!track || !track.n) return;
    let i = 0;
    while (i < track.n - 1 && track.frames[i] < player.frame) i++;
    const v = stage.view;
    const x = v.sx(track.xs[i]);
    const y = v.sy(track.ys[i]);
    const m = 24;
    // In the part of the stage still showing: the short panel's drawer is a
    // sheet over the image's right side (shownWidth).
    const W = shownWidth();
    if (x < m || y < m || x > W - m || y > v.cssH - m) stage.centerOn(v.ux(x + (v.cssW - W) / 2), track.ys[i]);
  }
  /** The stage's width still showing: the short panel's drawer is a sheet
   *  over the image's right side (as in placeKey). */
  function shownWidth() {
    const w = stageEl.clientWidth;
    if (!drawerIsOpen() || getComputedStyle(side).position !== 'absolute') return w;
    const shown = side.getBoundingClientRect().left - stageEl.getBoundingClientRect().left;
    return shown > 0 && shown < w ? shown : w;
  }
  let onDrawerChange = null;
  let drawerFitVersion = null;
  function setDrawer(open) {
    if (open === drawerIsOpen()) return;
    // Picking a row can centre the view without changing the user's zoom.
    // Restore the original fit on close unless they zoomed in the drawer.
    const restoreFit = !open && drawerFitVersion === stage.zoomVersion;
    drawerFitVersion = open && stage.fitted ? stage.zoomVersion : null;
    app.classList.toggle('drawer-open', open);
    tabButtons.get(activeTab).title = open ? closeTabTip : '';
    // The canvases take the new size and are redrawn in this frame, not the
    // next one, so no frame shows the old backing store stretched.
    stage.resize(restoreFit);
    drawerBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    drawerBtn.textContent = open ? '˅' : '˄';
    drawerBtn.title = open ? 'Close the drawer' : 'Open the drawer';
    drawerBtn.setAttribute('aria-label', drawerBtn.title);
    if (resultsBtn) resultsBtn.setAttribute('aria-pressed', open ? 'true' : 'false');
    if (open) requestAnimationFrame(() => selectTab(activeTab));
    // The image shrinks to the room left; the picked track stays on screen.
    // Checked a frame later: the first call comes before the pick state exists.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (restoreFit) return;
      if (selectedId !== null) trackIntoView(model.trackById.get(selectedId));
      if (drawing) drawing.keepInView();
    }));
    // A sheet over the image moves the colour key (placeKey).
    if (onDrawerChange) onDrawerChange();
  }
  drawerBtn.addEventListener('click', () => setDrawer(!drawerIsOpen()));

  function selectTab(id) {
    activeTab = id;
    for (const [key, btn] of tabButtons) {
      const selected = key === id;
      btn.setAttribute('aria-selected', selected ? 'true' : 'false');
      btn.title = selected && drawerIsOpen() ? closeTabTip : '';
      btn.tabIndex = 0;
    }
    for (const [key, pane] of panes) pane.classList.toggle('active', key === id);
    if (id === 'summary' && plotsSec.open) plots.render(true);
    if (id === 'track' && kymo) kymo.render();
    if (id === 'tracks') table.refresh();
    if (id === 'export') refreshExport();
  }

  /** Open the Stats tab *at the flags*, not at the top of it.
   *
   *  Selecting the tab alone leaves the flags four sections below the fold,
   *  which is most of the reason nobody reads them. Expands the side panel
   *  first: the chip is in the header and stays clickable while the panel it
   *  points at is collapsed. */
  function showFlags() { showSummarySection('.sec-flags'); }

  function showGrowthChecks() {
    const reason = trustEntry(model, 'growth')?.blocking[0];
    const cards = statsHost.querySelectorAll('[data-growth-blocking-check]');
    const card = [...cards].find((node) => node.dataset.growthBlockingCheck === reason?.code);
    const detail = card?.querySelector('details');
    if (detail) detail.open = true;
    showSummarySection(card || '.sec-flags');
  }

  /** The Stats tab at one section. */
  function showSummarySection(selector) {
    if (!drawerIsOpen()) setDrawer(true);
    selectTab('summary');
    const pane = panes.get('summary');
    const sec = typeof selector === 'string'
      ? pane && (pane.querySelector(selector) || pane.querySelector('.sec-flags'))
      : selector;
    if (!sec) return;
    if (statsSec.contains(sec)) statsSec.open = true;
    // Measured after the pane is displayed, or the boxes are all zero. Two
    // rects rather than `offsetTop`: `.pane` is a positioned element, so the
    // section's `offsetTop` is already relative to it and subtracting the
    // pane's own offset under-scrolled by exactly that much — which at 900 px,
    // where the panel is short and sits below the stage, left the flags off
    // screen after a click whose entire purpose was to show them.
    requestAnimationFrame(() => {
      const delta = sec.getBoundingClientRect().top - pane.getBoundingClientRect().top;
      pane.scrollTop = Math.max(0, pane.scrollTop + delta);
      sec.focus({ preventScroll: true });
    });
  }

  for (const tab of TABS) {
    const btn = el('button', {
      class: 'tab',
      type: 'button',
      role: 'tab',
      id: 'tab-' + tab.id,
      'aria-selected': tab.id === activeTab ? 'true' : 'false',
      'aria-controls': 'pane-' + tab.id,
      tabIndex: 0,
    }, [el('span', { text: tab.label })]);
    // A tab opens the drawer at it; the open tab, clicked again, closes it.
    btn.addEventListener('click', () => {
      if (drawerIsOpen() && activeTab === tab.id) { setDrawer(false); return; }
      selectTab(tab.id);
      if (!drawerIsOpen()) setDrawer(true);
    });
    tabButtons.set(tab.id, btn);
    tabStrip.appendChild(btn);

    const pane = el('div', {
      class: 'pane' + (tab.flush ? ' flush' : '') + (tab.id === activeTab ? ' active' : ''),
      id: 'pane-' + tab.id,
      role: 'tabpanel',
      'aria-labelledby': 'tab-' + tab.id,
    });
    panes.set(tab.id, pane);
  }
  // The tab list takes Tab, Enter and Space only: the arrows, Home and End
  // step frames wherever the focus is.
  // tools.js fills this pane (mountMarksPanel, below).
  panes.get('marks').setAttribute('data-mt-marks-pane', '');
  tabButtons.get('tracks').appendChild(el('span', {
    class: 'badge', text: String(model.tracks.length), title: 'Tracks in the table',
  }));

  /* The answer, where a reader looks first. Beside the movie it heads the
   * side panel, above the tabs, so it stays whichever tab is open. Below
   * 900 px, where the panel falls under the movie, the same element moves up
   * under the header: one live block, moved, never copied. It is rebuilt when
   * curation changes, because edits make its numbers the pre-edit ones. */
  const resultBlock = el('section', { class: 'result-block', 'aria-label': 'Result', tabIndex: -1 });
  // Folded to its headline on request.
  // On a phone the block starts folded to its headline, so the movie is on the
  // first screen (61 px of it showed at 390 x 844 with the block open); from
  // 760 px wide the open block leaves the movie about 400 px, so it starts
  // open: in the app's 859 px pane "Disappearances" once sat behind "More".
  let resultCollapsed = false;
  /* The Results pane: the result block first, then the statistics and the
   * plots, each a closed section a click opens. */
  const statsHost = el('div', { class: 'stats-host' });
  const statsSec = el('details', { class: 'sec drawer-sec stats-sec' }, [el('summary', { text: 'Statistics and flags' }), statsHost]);
  const plotsHost = el('div', { class: 'plots-host' });
  const plotsSec = el('details', { class: 'sec drawer-sec plots-sec' }, [el('summary', { text: 'Plots' }), plotsHost]);
  function renderResults() {
    const pane = panes.get('summary');
    renderSummary(statsHost, model, { showGrowthChecks });
    if (resultBlock.parentNode !== pane) pane.appendChild(resultBlock);
    pane.appendChild(statsSec);
    pane.appendChild(plotsSec);
  }
  function refreshResult() {
    refreshGrowth();
    renderResultBlock(resultBlock, model, {
      showFlags,
      showGrowthChecks,
      collapsed: resultCollapsed,
      copyRequest: (btn) => void copyOut('Request', recomputeRequest(), btn, 'Copied. Paste it into the chat.'),
    });
  }
  refreshResult();
  side.appendChild(tabBar);
  const paneHost = el('div', { class: 'pane-host' });
  for (const pane of panes.values()) paneHost.appendChild(pane);
  side.appendChild(paneHost);

  /* ── controls ───────────────────────────────────────────── */

  // The pixel readout only where there is a pointer that hovers.
  const pointerFine = !!(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);
  const readoutShown = () => pointerFine;
  // The short arrangement (style.css, max-height 559px): title and status
  // share one row, so the status says less.
  const shortPanel = window.matchMedia ? window.matchMedia('(max-height: 559px)') : null;
  // The layers that have a key on the movie (rings, events, kymograph lines,
  // the region): in Layers, each switch carrying its own swatch (stage.js).
  const layerKeys = el('div', { class: 'legend in-strip layer-keys', role: 'group', 'aria-label': 'Layers with a key' });
  const zoomBtn = el('button', {
    class: 'zoom-readout', type: 'button', title: 'Zoom. Click to fit (f)', 'aria-label': 'Zoom: click to fit',
  });
  zoomBtn.addEventListener('click', () => stage.fit());
  /* Where the colour key goes. Whole, in the black matte under or beside the
   * image when there is room, else on the image's bottom-left corner clear
   * of the scale bar. When neither holds it whole, it is cut to its swatches
   * (the words in its tooltip) and tried in the same places, so it never
   * rises over the movie's pixels while there is matte free. Measured only
   * when the image rectangle or the key's words change, not every frame. */
  const KEY_GAP = 8;
  // The scale bar's widest footprint from the image's right edge (overlay.js
  // draws at most 120 px, 14 px in).
  const SCALE_BAR_ROOM = 142;
  let keyPlacedFor = '';
  function keyWords() {
    const part = (c) => (c.hasAttribute('data-growth-mark') ? 'growth rate ' : '') + c.textContent.trim();
    return [...legendStrip.querySelectorAll('.legend > .row, .legend > .ttl:not(.plain-track)')]
      .map((row) => (row.children.length ? [...row.children].map(part) : [row.textContent.trim()])
        .filter(Boolean).join(' ').replace(/\s+/g, ' '))
      .filter(Boolean).join(' · ');
  }
  function placeKey(r, w, h) {
    const words = keyWords();
    const sheetOpen = drawerIsOpen();
    const sig = [r.x0, r.y0, r.x1, r.y1, w, h].map(Math.round).join(',') + '|' + sheetOpen + '|' + words;
    if (sig === keyPlacedFor) return;
    keyPlacedFor = sig;
    // The short panel's drawer is a sheet over the image's right side: the
    // key keeps to the part still showing.
    if (sheetOpen && getComputedStyle(side).position === 'absolute') {
      const shown = side.getBoundingClientRect().left - stageEl.getBoundingClientRect().left;
      if (shown > 0 && shown < w) {
        w = shown;
        const x1 = Math.min(r.x1, w);
        r = { ...r, x1, w: Math.max(0, x1 - r.x0) };
      }
    }
    const st = legendStrip.style;
    /** The key's size when held to `maxW`, whole or cut; its rows wrap. */
    const size = (maxW, compact) => {
      legendStrip.classList.toggle('compact', compact);
      st.maxWidth = Math.max(0, maxW) + 'px';
      return {
        kw: Math.max(legendStrip.offsetWidth, legendStrip.scrollWidth),
        kh: legendStrip.offsetHeight,
        maxW,
      };
    };
    if (!size(Math.floor(w - 2 * KEY_GAP), false).kw) { keyPlacedFor = ''; return; }
    const below = h - r.y1;
    const leftM = r.x0;
    const rightM = w - r.x1;
    // Each place: the width it offers, whether a key of that size fits, and
    // where the key's left and bottom then go.
    const places = [
      { room: w - 2 * KEY_GAP, fits: (k) => k.kh + 2 * KEY_GAP <= below,
        at: (k) => [Math.max(KEY_GAP, Math.min(r.x0, w - k.kw - KEY_GAP)), below - k.kh - KEY_GAP] },
      { room: leftM - 2 * KEY_GAP, fits: (k) => k.kh <= r.h, at: (k) => [leftM - KEY_GAP - k.kw, h - r.y1] },
      { room: rightM - 2 * KEY_GAP, fits: (k) => k.kh <= r.h, at: () => [r.x1 + KEY_GAP, h - r.y1] },
    ];
    const inside = { room: r.w - KEY_GAP - SCALE_BAR_ROOM, fits: (k) => k.kh <= r.h / 3,
      at: () => [r.x0 + KEY_GAP, h - r.y1 + KEY_GAP] };
    const tryIn = (list, compact) => {
      for (const p of list) {
        const room = Math.floor(p.room);
        if (room < 40) continue;
        const k = size(room, compact);
        if (k.kw <= room && p.fits(k)) return { k, p };
      }
      return null;
    };
    let compact = false;
    let hit = tryIn(places.concat(inside), false);
    if (!hit) { hit = tryIn(places.concat(inside), true); compact = !!hit; }
    let at;
    if (hit) {
      at = hit.p.at(hit.k);
    } else {
      // No room anywhere: cut, on the image above the scale bar.
      size(Math.floor(r.w - 2 * KEY_GAP), true);
      compact = true;
      at = [r.x0 + KEY_GAP, h - r.y1 + KEY_GAP + 30];
    }
    legendStrip.classList.toggle('compact', compact);
    legendStrip.title = compact ? words : '';
    st.left = Math.round(at[0]) + 'px';
    st.bottom = Math.max(KEY_GAP, Math.round(at[1])) + 'px';
  }
  const stage = createStage(stageEl, model, {
    onSelect: (id, ev) => {
      const modified = ev && (ev.shiftKey || ev.metaKey || ev.ctrlKey);
      if (id !== null && modified) { toggleMark(id); return; }
      // A Cmd/Ctrl-click marks, and while placement is armed it places
      // nothing (stage.js). On empty canvas there is nothing to mark, and
      // clearing the selection would end the trace without a word.
      if (id === null && modified && placing) return;
      select(id, 'canvas');
    },
    legendHost: legendStrip,
    layerKeyHost: layerKeys,
    keepLegendHost: false,
    onPixel: (p) => writePixel(p),
    onImageRect: (r, w, h) => placeKey(r, w, h),
    onZoom: (z) => {
      const text = (z >= 1 ? z.toFixed(z < 10 ? 2 : 1) : z.toFixed(2)) + '×';
      if (zoomBtn.textContent !== text) zoomBtn.textContent = text;
    },
  });
  const overlayState = stage.overlay.state;
  onDrawerChange = () => stage.invalidate();


  /* ── pixel readout ──
   * x, then y (as Fiji says them) and the value under the pointer, in the
   * status line. The value is read from the 8-bit
   * sheet and mapped back through the contrast the bundle was built with, so
   * it is an estimate: "≈", or "≤"/"≥" where the build clipped it. */
  const pxReadout = el('span', {
    class: 'px-readout',
    title: 'Pixel x, y (image pixels, as in Fiji) and value, estimated from the 8-bit movie copy',
  });
  pxReadout.hidden = !readoutShown();
  {
    // Reserve the widest text, so pointing never reflows the strip.
    const value = model.movie
      ? ' · value ' + [0, 1, 127, 254, 255].map(levelText).reduce((a, b) => (b.length > a.length ? b : a))
      : '';
    pxReadout.style.minWidth = ('x ' + (model.width - 1) + '  y ' + (model.height - 1) + value).length + 1 + 'ch';
  }
  function levelText(v) {
    const c = model.movie ? model.movie.contrast : null;
    if (!c || !(Number.isFinite(c.lo) && Number.isFinite(c.hi) && c.hi > c.lo)) return v + '/255';
    // The level before the build's own invert, which flips 0-255.
    const u = c.invert ? 255 - v : v;
    if (u <= 0) return '≤' + fmtSig(c.lo, 3);
    if (u >= 255) return '≥' + fmtSig(c.hi, 3);
    return '≈' + fmtSig(c.lo + (u + 0.5) * (c.hi - c.lo) / 255, 3);
  }
  // A picked track shares the tall status line with the readout, which then
  // takes the short form (refreshPick sets this).
  let pickShown = false;
  function writePixel(p) {
    const short = !!(shortPanel && shortPanel.matches) || pickShown;
    pxReadout.textContent = !p ? ''
      : 'x ' + p.x + (short ? ' y ' : '  y ') + p.y
        + (p.level === null ? '' : (short ? ' · ' : ' · value ') + levelText(p.level));
  }

  /* The toolbar says what the movie shows, left to right: which layers, what
   * the colour means, how long the tails are, and the zoom. Exporting, curation,
   * help and the theme are page actions and sit in the header. */
  const bar = el('div', {
    class: 'layers-list', id: 'mtrack-display-bar', role: 'group', 'aria-label': 'What the movie shows',
  });
  // `.grp` keeps a label on the same row as the control it names when the bar
  // wraps; see the stylesheet.
  const group = (...nodes) => el('span', { class: 'grp' }, nodes);
  // The pressed toggles identify the visible layers.
  bar.appendChild(group(
    toggleButton('Comets', 'Show comet markers', true, (v) => {
      overlayState.showMarkers = v; stage.invalidate();
    }),
  ));
  bar.appendChild(toggleButton('Tails', 'Show track tails', true, (v) => {
    overlayState.showTails = v; stage.invalidate();
    // A menu that changes nothing says so: with Tails off the length has
    // nothing to act on, so it is off too and its tooltip says why.
    tailSel.disabled = !v;
    tailSel.title = v ? 'Tail length' : 'Tail length: turn on Tails to choose one';
  }));
  bar.appendChild(toggleButton('IDs', 'Show track ID labels', false, (v) => {
    overlayState.showIds = v; stage.invalidate();
  }));
  bar.appendChild(toggleButton('All tracks', 'Show every track faintly', false, (v) => {
    overlayState.showGhost = v; stage.invalidate();
  }));
  // `count`, not mere presence: a result that recorded a detector run which
  // found nothing carries a detections block, and a toggle that can only ever
  // reveal nothing is a control that does not work. The panel still reports
  // the honest `0` — that is where "we looked and found none" belongs.
  if (model.detections && model.detections.count) {
    bar.appendChild(toggleButton('Detections', 'Show raw detections for this frame', false, (v) => {
      overlayState.showDetections = v; stage.renderLegend(); stage.invalidate();
    }));
  }
  // The short-lived rings, the events, the zigzag rings and the region
  // outline switch from their keys, in `layerKeys`; all start off, so the
  // movie opens with tails and comet rings only.


  /* "Show me just these few." A marked set is display state — which tracks the
   * reader wants to look at — and never a curation verdict, so it is not in the
   * log. Cmd- or Ctrl-click a row or a comet, Shift-click a range of rows, or
   * press x on the selected track, to mark it. "Only marked" then hides every other track on the movie
   * and in the table, the pressed button reads "Showing 3 of 109", and pressing
   * it again brings everything back. With nothing marked, the button shows the
   * selected track alone. */
  const marked = new Set();
  let onlyMarked = false;
  const onlyBtn = el('button', { class: 'btn tog', type: 'button', 'aria-pressed': 'false' }, [
    el('span', { class: 'txt', text: 'Only marked' }),
  ]);
  const clearMarksBtn = iconButton('×', 'Clear marks', () => {
    marked.clear();
    refreshMarks();
  });
  onlyBtn.addEventListener('click', () => {
    if (!marked.size && selectedId !== null) marked.add(selectedId);
    if (!marked.size) return;
    onlyMarked = !onlyMarked;
    refreshMarks();
  });
  clearMarksBtn.hidden = true;
  const onlyGroup = group(onlyBtn, clearMarksBtn);
  onlyGroup.classList.add('tight');
  bar.appendChild(onlyGroup);
  bar.appendChild(layerKeys);

  function toggleMark(id) {
    if (id === null || id === undefined || !model.trackById.has(id)) return;
    if (marked.has(id)) marked.delete(id);
    else marked.add(id);
    refreshMarks();
  }

  /** Shift-click in the table: mark every listed track between the last row
   *  clicked and this one, in the order the table shows them. Adds, never
   *  removes, as a range selection does in a file list. */
  function markRange(ids) {
    let added = 0;
    for (const id of ids) {
      if (!model.trackById.has(id) || marked.has(id)) continue;
      marked.add(id);
      added++;
    }
    if (added) refreshMarks();
  }

  /** Pressed, the button is the "N of M shown" indicator; its name adds what a
   *  press would do, after the visible words so the two agree. */
  function refreshMarkButton() {
    const n = marked.size;
    const total = model.tracks.length;
    const text = onlyMarked ? 'Showing ' + n + ' of ' + total
      : n ? 'Only marked · ' + n : 'Only marked';
    const action = onlyMarked ? 'press to show all ' + total + ' tracks again'
      : n ? 'show only the ' + n + ' marked track' + (n === 1 ? '' : 's')
        : selectedId !== null ? 'show only the selected track'
          : 'mark tracks first: ⌘/Ctrl-click them, Shift-click a range of rows, or press x on the selected track';
    onlyBtn.disabled = !n && selectedId === null;
    // Out of sight until there is a track to show alone: two words fewer on the first screen.
    onlyBtn.hidden = onlyBtn.disabled;
    onlyBtn.title = text + ' — ' + action + '. ' + MARK_GLOSS;
    onlyBtn.setAttribute('aria-label', text + ' — ' + action);
    onlyBtn.querySelector('.txt').textContent = text;
  }

  function refreshMarks() {
    // A split or merge can retire a marked id.
    for (const id of [...marked]) if (!model.trackById.has(id)) marked.delete(id);
    if (!marked.size) onlyMarked = false;
    overlayState.markedIds = new Set(marked);
    overlayState.visibleIds = onlyMarked ? new Set(marked) : null;
    table.setMarks(new Set(marked), onlyMarked ? (t) => marked.has(t.id) : null);
    onlyBtn.setAttribute('aria-pressed', onlyMarked ? 'true' : 'false');
    clearMarksBtn.hidden = marked.size === 0;
    refreshTrackCount();
    refreshMarkButton();
    stage.renderLegend();
    stage.invalidate();
    refreshExport();
  }

  /** "Tracks 109", or "Tracks 3/109" while only the marked ones are listed. */
  function refreshTrackCount() {
    const tabBadge = tabButtons.get('tracks').querySelector('.badge');
    if (!tabBadge) return;
    tabBadge.textContent = onlyMarked
      ? marked.size + '/' + model.tracks.length
      : String(model.tracks.length);
  }
  // Colour, tail length and the colour-blind switch: one row under the layers.
  const colourRow = el('div', { class: 'layers-list colour-row', role: 'group', 'aria-label': 'Colour and tails' });
  // Green and red to blue and orange. Only where the two colours carry
  // meaning: Direction on a result with a cell body.
  const safeBtn = toggleButton('Colour-blind safe', 'Use blue and orange for away and toward', false, (v) => {
    overlayState.colourBlind = v;
    stage.renderLegend();
    stage.invalidate();
    if (activeTab === 'tracks') table.refresh();
  });
  const safeShown = (v) => v === 'direction' && !!model.cellBody && !model.linksUnreliable;
  // The switch sits at the end of the away/toward key under the movie, beside
  // the two colours it changes, and costs the toolbar no width.
  // In Layers, beside the colour choice it changes.
  // The page opens in the most informative colouring this result supports
  // (overlay.js, defaultColorMode), or in the one the person last picked.
  const openingMode = openingColorMode(model);
  overlayState.colorMode = openingMode;
  safeBtn.hidden = !safeShown(openingMode);
  colourRow.appendChild(group(
    el('span', { class: 'field-lbl', text: 'Colour' }),
    selectWrap(selectControl('Colour tracks by', COLOR_MODES, openingMode, (v) => {
      overlayState.colorMode = v;
      rememberColorMode(v);
      safeBtn.hidden = !safeShown(v);
      stage.renderLegend();
      stage.invalidate();
      if (activeTab === 'tracks') table.refresh();
    })),
  ));
  const tailSel = selectControl('Tail length', TAIL_OPTIONS, 'full', (v) => {
    overlayState.tail = v; stage.invalidate();
  });
  colourRow.appendChild(group(
    el('span', { class: 'field-lbl', text: 'Tail' }),
    selectWrap(tailSel),
  ));
  colourRow.appendChild(safeBtn);

  /* ── display contrast ──
   * The sheets were contrast-stretched once, when the bundle was built. These
   * re-map their levels on screen only (stage.js `setDisplay`), so a dim comet
   * can be checked against the pixels; no measurement, export or saved file
   * reads them. */
  const display = { lo: 0, hi: 255, invert: false };
  let contrastSec = null;
  function displayAdjusted() {
    return display.lo !== 0 || display.hi !== 255 || display.invert;
  }
  if (model.movie) {
    const level = (label, min, max, value) => el('input', {
      type: 'range', class: 'lvl', min: String(min), max: String(max), step: '1',
      value: String(value), 'aria-label': label,
    });
    const blackInput = level('Black point', 0, 254, 0);
    const whiteInput = level('White point', 1, 255, 255);
    const invertBtn = toggleButton('Invert', 'Invert the movie display', false, () => applyDisplay());
    const resetBtn = el('button', {
      class: 'btn quiet', type: 'button', title: 'Reset black point, white point and invert',
      'aria-label': 'Reset contrast',
    }, [el('span', { class: 'txt', text: 'Reset' })]);
    // In Layers, always open there: Black, White, Invert, Reset.
    contrastSec = el('div', {
      class: 'contrast-grid', id: 'mtrack-contrast', role: 'group', 'aria-label': 'Contrast, display only',
    }, [
      el('span', { class: 'field-lbl', text: 'Black', 'aria-hidden': 'true' }), blackInput,
      el('span', { class: 'field-lbl', text: 'White', 'aria-hidden': 'true' }), whiteInput,
      el('div', { class: 'acts' }, [invertBtn, resetBtn]),
    ]);
    /** Say a level as the source value it stands for, as the readout does. */
    const valueText = (v) => levelText(v).replace(/^[≈≤≥]/, '≈ ');
    function applyDisplay(moved) {
      let lo = Number(blackInput.value);
      let hi = Number(whiteInput.value);
      // The two points never cross: the one being moved pushes the other.
      if (hi <= lo) {
        if (moved === whiteInput) { lo = hi - 1; blackInput.value = String(lo); }
        else { hi = lo + 1; whiteInput.value = String(hi); }
      }
      display.lo = lo;
      display.hi = hi;
      display.invert = invertBtn.getAttribute('aria-pressed') === 'true';
      blackInput.style.setProperty('--fill', (lo / 255) * 100 + '%');
      whiteInput.style.setProperty('--fill', (hi / 255) * 100 + '%');
      blackInput.setAttribute('aria-valuetext', valueText(lo));
      whiteInput.setAttribute('aria-valuetext', valueText(hi));
      blackInput.title = 'Black point ' + valueText(lo);
      whiteInput.title = 'White point ' + valueText(hi);
      const adjusted = displayAdjusted();
      resetBtn.disabled = !adjusted;
      stage.setDisplay(display);
      if (exportUi) exportUi.refreshFrame();
    }
    blackInput.addEventListener('input', () => applyDisplay(blackInput));
    whiteInput.addEventListener('input', () => applyDisplay(whiteInput));
    resetBtn.addEventListener('click', () => {
      blackInput.value = '0';
      whiteInput.value = '255';
      invertBtn.setAttribute('aria-pressed', 'false');
      applyDisplay();
    });
    applyDisplay();
  }


  /* The theme toggle, the same on all four mtrack pages: a quiet text button
   * at the right end of the header that names the theme it switches to. It
   * sets data-theme on <html> and is not persisted. Under data-theme="auto" it
   * flips to the opposite of what the system currently shows. */
  const themeBtn = el('button', { class: 'btn quiet theme-toggle', type: 'button' }, [
    el('span', { class: 'txt' }),
  ]);
  function refreshThemeLabel() {
    const toDark = !currentThemeIsDark();
    themeBtn.querySelector('.txt').textContent = toDark ? 'Dark theme' : 'Light theme';
    // The visible words are the whole accessible name, as on the other mtrack
    // pages; the tooltip says what a press does.
    themeBtn.title = toDark ? 'Switch to dark theme' : 'Switch to light theme';
  }
  themeBtn.addEventListener('click', () => {
    document.documentElement.setAttribute('data-theme', currentThemeIsDark() ? 'light' : 'dark');
    refreshThemeLabel();
    redrawThemeSurfaces();
  });

  /* ── the tool strip ─────────────────────────────────────── */

  /** A strip button: an icon and a word. Under 620 px, and on the rail, the
   *  word goes and the tooltip stays. */
  function stripButton(iconName, label, title, onClick, cls) {
    const btn = el('button', {
      class: 'btn tbtn' + (cls ? ' ' + cls : ''), type: 'button', title, 'aria-label': label,
    }, [shellIcon(iconName), el('span', { class: 'txt', text: label })]);
    if (onClick) btn.addEventListener('click', onClick);
    return btn;
  }
  // The drawing tools (Pick, Point, Line, Area) are mounted here by tools.js.
  const toolMount = el('div', { class: 'tool-mount', 'data-mt-tools': '', role: 'group', 'aria-label': 'Tools' });
  // The marks (tools.js), made once the stage exists; null until then.
  let drawing = null;
  // One Undo for every change: a mark's when the last change was to the
  // marks, otherwise the curation's, as ⌘Z decides.
  const undoTool = stripButton('undo', 'Undo', 'Undo the last change (⌘Z)', () => {
    if (drawing && drawing.undoIsMine()) drawing.undo(); else doUndo();
  }, 'icon-only');
  const layersBtn = stripButton('layers', 'Layers', 'Layers: what the movie shows, colour and contrast',
    () => togglePop(layersPop, layersBtn));
  const fijiBtn = stripButton('fiji', 'Fiji', 'Fiji: send marks to ImageJ and bring them back',
    () => togglePop(fijiPop, fijiBtn));
  resultsBtn = stripButton('results', 'Results', 'Results: tracks, numbers and plots, in the drawer', () => {
    if (drawerIsOpen()) { setDrawer(false); return; }
    selectTab('summary');
    setDrawer(true);
  }, 'strip-results');
  resultsBtn.setAttribute('aria-pressed', 'false');
  layersBtn.setAttribute('aria-expanded', 'false');
  layersBtn.setAttribute('aria-haspopup', 'dialog');
  fijiBtn.setAttribute('aria-expanded', 'false');
  fijiBtn.setAttribute('data-mt-fiji', '');
  fijiBtn.setAttribute('aria-haspopup', 'true');
  // The panel's one filled button. tools.js enables it once there is a mark.
  const copyChatBtn = el('button', {
    class: 'btn primary copy-chat', type: 'button', disabled: true, 'data-mt-copy-chat': '',
    title: 'Draw a mark first', 'aria-label': 'Copy for chat: draw a mark first',
  }, [shellIcon('chat'), el('span', { class: 'txt', text: 'Copy for chat' })]);
  const stripLeft = el('div', { class: 'tgroup left' }, [toolMount, undoTool]);
  const stripRight = el('div', { class: 'tgroup right' }, [layersBtn, fijiBtn, resultsBtn, copyChatBtn]);
  const toolStrip = el('div', { class: 'toolstrip', role: 'toolbar', 'aria-label': 'Tools' }, [stripLeft, stripRight]);
  app.appendChild(toolStrip);

  /* ── the status line: pixel, zoom, replies, the host's messages ── */
  const hostSlot = el('span', { class: 'host-slot', 'data-mt-host-status': '' });
  const statusLine = el('div', { class: 'statusline' }, [pxReadout, zoomBtn, hostSlot]);
  app.appendChild(statusLine);

  /* ── popovers: one open at a time; Esc or a click elsewhere closes it ── */
  const layersPop = el('div', {
    class: 'popover layers-pop', role: 'dialog', 'aria-label': 'Layers', hidden: true, tabIndex: -1,
  }, [
    el('div', { class: 'pop-sec' }, [bar, colourRow]),
  ]);
  // Contrast and the theme: how the movie is drawn, not what is drawn on it.
  if (contrastSec) {
    contrastSec.querySelector('.acts').appendChild(themeBtn);
    layersPop.appendChild(el('div', { class: 'pop-sec' }, [contrastSec]));
  } else {
    layersPop.appendChild(el('div', { class: 'pop-sec' }, [themeBtn]));
  }
  // tools.js fills it (fillFijiMenu, below).
  const fijiPop = el('div', {
    class: 'popover menu-pop fiji-pop', 'aria-label': 'Fiji', hidden: true, tabIndex: -1, 'data-mt-fiji-menu': '',
  });
  const filePop = el('div', { class: 'popover menu-pop file-pop', 'aria-label': 'File', hidden: true, tabIndex: -1 });
  const fileBtn = el('button', {
    class: 'btn quiet file-btn', type: 'button', text: 'File', 'aria-haspopup': 'true', 'aria-expanded': 'false',
    title: 'Save or copy the tables, the curation log and the frame',
  });
  fileBtn.addEventListener('click', () => togglePop(filePop, fileBtn));
  let openPop = null;
  /** Under its button; on the rail, beside it and growing upward; `above`
   *  for the slider row's menu. */
  function placePop(pop, btn, above) {
    const a = app.getBoundingClientRect();
    const b = btn.getBoundingClientRect();
    const r = toolStrip.getBoundingClientRect();
    const rail = r.height > r.width;
    for (const k of ['left', 'right', 'top', 'bottom']) pop.style[k] = 'auto';
    if (above) {
      // The host notice reaches 110 px up from the bottom of the panel.
      const bottom = Math.max(110, Math.round(a.bottom - b.top + 6));
      pop.style.left = Math.round(b.left - a.left) + 'px';
      pop.style.bottom = bottom + 'px';
      pop.style.maxHeight = Math.max(0, Math.round(a.height - bottom - 6)) + 'px';
    } else if (rail && toolStrip.contains(btn)) {
      // Level with its button's foot and growing upward; when the room above
      // is too little it slides down, so a tall list is whole on a short panel.
      const room = Math.round(a.height - 16);
      pop.style.left = Math.round(b.right - a.left + 6) + 'px';
      pop.style.maxHeight = room + 'px';
      const need = Math.min(pop.scrollHeight, room);
      pop.style.bottom = Math.min(Math.max(8, Math.round(a.bottom - b.bottom)), Math.round(a.height - 8 - need)) + 'px';
    } else {
      const top = Math.round(b.bottom - a.top + 6);
      pop.style.top = top + 'px';
      pop.style.right = Math.max(8, Math.round(a.right - b.right)) + 'px';
      pop.style.maxHeight = Math.round(a.bottom - b.bottom - 14) + 'px';
    }
    // Never past the panel's left edge.
    if (pop.getBoundingClientRect().left < a.left + 8) { pop.style.right = 'auto'; pop.style.left = '8px'; }
  }
  function closePop() {
    if (!openPop) return;
    openPop.pop.hidden = true;
    openPop.btn.setAttribute('aria-expanded', 'false');
    openPop = null;
  }
  function togglePop(pop, btn, above) {
    const was = openPop && openPop.pop === pop;
    closePop();
    if (was) return;
    pop.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    openPop = { pop, btn };
    // The File menu names the frame on screen, the one its Save writes.
    if (pop === filePop && exportUi) exportUi.refreshFrame();
    placePop(pop, btn, above);
    pop.focus({ preventScroll: true });
  }
  function onDocPointerDown(ev) {
    if (!openPop || openPop.pop.contains(ev.target) || openPop.btn.contains(ev.target)) return;
    closePop();
  }
  document.addEventListener('pointerdown', onDocPointerDown, true);

  /* ── curation ───────────────────────────────────────────── */

  // The last operation list known to have a durable copy. Comparing content,
  // rather than only the count, means undoing back to a saved state becomes
  // clean and replacing one operation with another stays dirty.
  let savedCurationFingerprint = '[]';
  let curationDirty = false;

  function curationFingerprint() {
    return JSON.stringify(curation.operations);
  }

  function refreshCurationDirty() {
    curationDirty = curationFingerprint() !== savedCurationFingerprint;
    app.setAttribute('data-curation-dirty', curationDirty ? 'true' : 'false');
  }

  function markCurationSaved() {
    savedCurationFingerprint = curationFingerprint();
    refreshCurationDirty();
  }

  const curation = createCuration(model, {
    readPatch: (f, y, x, r) => stage.readPatch(f, y, x, r),
    onChange: () => {
      table.rebuild();
      if (marked.size) refreshMarks();
      renderResults();
      refreshResult();
      stage.invalidate();
      // A split or a merge changes which tracks exist, so the selection may
      // name a track that is gone. Re-selecting rebuilds the Selected panel
      // and the kymograph against the curated points.
      if (selectedId !== null && !model.trackById.has(selectedId)) select(null, 'curate');
      else if (selectedId !== null) select(selectedId, 'curate');
      else table.setSelected(null);
      refreshEditing();
      refreshCurationDirty();
      refreshReview();
      plots.rebuild();
      stage.renderLegend();
      refreshExport();
    },
  });
  refreshCurationDirty();

  /* No Curate mode: the edit actions are live whenever a track is picked, and
   * dragging a picked track's point moves it. A view-only result (unverified
   * identity, a strided timeline) keeps curation unavailable, as before. */
  /** Verdict rings and the picked track's handles are drawn while a track is
   *  picked or once there are edits; the saved events layer steps aside then,
   *  because edits change the tracks it describes. */
  function refreshOverlayEditing() {
    const on = curation.active && (selectedId !== null || curation.summary().n_operations > 0);
    if (stage.overlay.state.curating === on) return;
    stage.overlay.state.curating = on;
    stage.renderLegend();
    stage.invalidate();
  }

  let mergeFrom = null;
  let joinCandidate = null;   // the track a second j joins (joinCandidateFor)
  let pointerSrc = null;   // last pointer position over the stage, in source px

  // Point placement is *armed*, not implicit. Letting any click on empty
  // canvas insert a point makes a mis-click write to the scientific record,
  // and it lands in the provenance log looking entirely deliberate. Undo makes
  // that recoverable, not harmless: a curator who does not notice never undoes
  // it. So placement costs one keystroke, and says so while it is waiting.
  let placing = false;
  // What an armed click does. 'add' joins a point to the selected track; 'new'
  // creates a track for a comet the tracker missed. While `tracing`, placement
  // stays armed after each point and the movie steps one frame, so a missed
  // comet is traced click by click on `traceId` until Esc.
  let placeMode = 'add';
  let tracing = false;
  let traceId = null;

  // The sentence sits in its own span so the status glyph can stand beside a
  // two-line clamp of the text.
  const sayText = el('span', { class: 'say-text' });
  const say = el('div', {
    class: 'curate-say',
    role: 'status',
    'aria-live': 'polite',
    'aria-atomic': 'true',
  }, [sayText]);
  /* The status line's sentence: replies to every action, and, when nothing
   * has been said, the active tool's one-line hint. */
  const sayHint = el('span', { class: 'say-hint', text: 'Click a track to pick it · drag to pan · scroll to zoom' });
  say.appendChild(sayHint);
  statusLine.insertBefore(say, hostSlot);

  /* The picked track and what can be done to it, in the status line. */
  const pickLabel = el('span', { class: 'pick-label' });
  // Its frames and growth rate; a reply or a prompt takes their room.
  const pickFacts = el('span', { class: 'pick-facts' });
  const pickAct = (label, key, title, fn) => {
    const b = el('button', { class: 'pick-act', type: 'button', title: title + ' (' + key + ')', 'aria-label': title }, [
      el('span', { class: 'txt', text: label }), el('kbd', { text: key }),
    ]);
    b.addEventListener('click', fn);
    return b;
  };
  const pJoin = pickAct('Join', 'j', 'Join to a later track: press, pick that track, press again', () => doMerge());
  const pSplit = pickAct('Split', 's', 'Split this track at this frame', () => doSplit());
  const pReject = pickAct('Reject', 'x', 'Reject this track, or restore it', () => doReject());
  // Verify (v) and Add (a) are keys, listed in Help; Add shows only while it
  // is on, as the way to stop.
  const pAdd = pickAct('Add', 'a', 'Add a point to this track at this frame', () => toggleAdd());
  const pickActs = [pJoin, pSplit, pReject, pAdd];
  const pickBox = el('span', { class: 'pick-box', role: 'group', 'aria-label': 'Picked track', hidden: true }, [pickLabel, pickFacts, ...pickActs]);
  statusLine.insertBefore(pickBox, say);
  // The short panel's status cell is too narrow for a picked track and its
  // actions, so there they float on the image's top-left corner (style.css);
  // a reply, a prompt or a drawing tool's hint is one line over the image's
  // top edge, and the cell keeps the pixel readout.
  function placePickBox() {
    if (shortPanel && shortPanel.matches) {
      if (pickBox.parentNode !== app) app.appendChild(pickBox);
      if (say.parentNode !== app) app.appendChild(say);
    } else {
      if (say.parentNode !== statusLine) statusLine.insertBefore(say, hostSlot);
      if (pickBox.parentNode !== statusLine) statusLine.insertBefore(pickBox, say);
    }
  }
  placePickBox();
  if (shortPanel && shortPanel.addEventListener) shortPanel.addEventListener('change', placePickBox);
  function refreshPick() {
    const t = selectedId !== null && model.trackById.has(selectedId) ? model.trackById.get(selectedId) : null;
    pickBox.hidden = !t && !placing;
    pickShown = !pickBox.hidden;
    // An armed Add or a pending join is a standing prompt: it shows even with
    // a track picked, until it ends.
    say.classList.toggle('standing', placing || mergeFrom !== null);
    say.classList.toggle('toolhint', !!drawing && drawing.tool !== 'pick');
    sayHint.textContent = placing && tracing ? 'Click the comet on each frame · Esc ends'
      : placing ? 'Click where the comet is · Esc cancels'
        : mergeFrom !== null ? joinPrompt()
          : drawing && drawing.tool !== 'pick' ? drawing.hint
            : 'Click a track or a mark to pick it · drag to pan';
    if (!sayText.textContent) say.title = sayHint.textContent;
    pAdd.setAttribute('aria-pressed', placing ? 'true' : 'false');
    if (!t) { for (const b of pickActs) b.hidden = b !== pAdd || !placing; pickLabel.textContent = placing ? 'New track' : ''; pickFacts.textContent = ''; return; }
    pickLabel.textContent = 'Track ' + t.id;
    pickFacts.textContent = (t.n ? ' · ' + t.frames[0] + '–' + t.frames[t.n - 1] : '') + pickRate(t) +
      (t.status === STATUS_VERIFIED ? ' · verified' : '');
    for (const b of pickActs) b.hidden = !curation.available || (b === pAdd && !placing);
    pReject.querySelector('.txt').textContent = t.status === STATUS_REJECTED ? 'Restore' : 'Reject';
    pJoin.setAttribute('aria-pressed', mergeFrom !== null ? 'true' : 'false');
    const target = pendingJoinTarget();
    pJoin.querySelector('.txt').textContent = target === null ? 'Join' : 'Join → ' + target;
  }
  /** " · 20.0 µm/min": the median of the track's growth-segment fits that
   *  count toward the rate, as the headline counts them; '' when it has none. */
  function pickRate(t) {
    // The same number as the Tracks table's growth rate column.
    const rate = trackGrowthRate(model, t);
    return Number.isFinite(rate) ? ' · ' + rate.toFixed(1) + ' µm/min' : '';
  }
  /** The nearest track that starts 1 to 3 frames after `t` ends and that a
   *  join takes without a warning; null when there is none. */
  function joinCandidateFor(t) {
    if (!t || !t.n) return null;
    const end = t.frames[t.n - 1];
    let best = null;
    for (const c of model.tracks) {
      if (c === t || !c.n || c.status === STATUS_REJECTED) continue;
      const gap = c.frames[0] - end;
      if (gap < 1 || gap > 3) continue;
      const px = Math.hypot(c.ys[0] - t.ys[t.n - 1], c.xs[0] - t.xs[t.n - 1]);
      if (best && px >= best.px) continue;
      const check = curation.checkMerge(t.id, c.id);
      if (check.ok && !check.warnings.length) best = { id: c.id, gap, px };
    }
    return best;
  }
  function pendingJoinTarget() {
    if (mergeFrom === null || selectedId === null) return null;
    return selectedId === mergeFrom ? joinCandidate?.id ?? null : selectedId;
  }
  /** The pending join's prompt names the same target as the button and j. */
  function joinPrompt() {
    const target = pendingJoinTarget();
    if (target === null) return 'no nearby track starts 1 to 3 frames later · pick one, then j';
    const c = joinCandidate;
    if (!c) return 'j joins ' + target;
    const um = model.calib.physical && Number.isFinite(model.calib.pixelSizeUm);
    return 'j joins ' + target + ' · ' + plural(c.gap, 'frame') + ' later, ' +
      (um ? (c.px * model.calib.pixelSizeUm).toFixed(1) + ' µm' : c.px.toFixed(1) + ' px') +
      ' away';
  }
  /** Add: a point on the picked track, or, with none picked, a new track
   *  traced click by click. Pressed again, it stops. */
  function toggleAdd() {
    if (placing) {
      const message = tracing ? endTraceMessage() : 'Point placement cancelled.';
      disarmPlacement();
      announce(message);
      return;
    }
    if (selectedId !== null && model.trackById.has(selectedId)) armPlacement();
    else armNewTrack();
  }

  /** One-line feedback. `tone` is '', 'warn' or 'err'; every refusal says why,
   *  because a silently ignored keystroke during repetitive work reads as a
   *  broken viewer. */
  function announce(text, tone) {
    // `fresh`: the reply takes the pixel readout's place (style.css) for six
    // seconds, then clears; a tool change clears it sooner.
    say.className = 'curate-say' + (tone ? ' ' + tone : '') + (text ? ' fresh' : '');
    sayText.textContent = text || '';
    refreshPick();
    clearTimeout(announce.timer);
    if (text) announce.timer = setTimeout(() => { if (!disposed) announce(''); }, 6000);
    // A reply cut short by the line's width is whole one hover away.
    say.title = text || sayHint.textContent;
  }

  function curateButton(label, aria, onClick) {
    const btn = el('button', {
      class: 'btn', type: 'button', 'aria-label': nameWithLabel(label, aria), title: aria,
    }, [el('span', { class: 'txt', text: label })]);
    btn.addEventListener('click', onClick);
    return btn;
  }

  const curatorInput = el('input', {
    type: 'text',
    class: 'curator',
    placeholder: 'curator name',
    'aria-label': 'Curator name, recorded in the curation log',
    maxLength: 120,
  });

  // "Help", in words: a biologist opening this page for the first time does
  // not know that "?" opens anything, and the first thing it says is what the
  // page shows and how far to trust it, not the keys. The name is the visible
  // word; ? still opens it from the keyboard.
  const helpBtn = el('button', {
    class: 'btn quiet help-btn', type: 'button', text: '?', 'aria-label': 'Help',
    title: 'Help and keys (?)',
    'aria-expanded': 'false',
  });
  const helpPanel = el('div', {
    class: 'popover curate-help',
    role: 'region',
    'aria-label': 'Help',
    tabIndex: -1,
    hidden: true,
  }, [el('div', { class: 'ttl', text: 'What am I looking at?' })]);
  {
    const growthWords = trustChip(model);
    const status = growthWords ? 'This run: ' + growthWords.text.toLowerCase() + '.'
      : trustUnreadable(model) ? 'Trust status unreadable: no rate printed.'
        : 'Older file: no trust status; check the flags.';
    const plain = [
      'Growth rate: median of growth-segment fits, µm/min. ' + status + ' Path speed is not growth rate.',
      'Results: the numbers · Tracks: the table · File: save or copy every file.',
    ];
    if (model.detections && model.detections.count) {
      plain.push('Check: turn on Detections; boxes should sit on ' + (model.cometMode === false ? 'tips.' : 'comets.'));
    }
    for (const text of plain) helpPanel.appendChild(el('p', { class: 'help-plain', text }));
    helpPanel.appendChild(el('div', { class: 'ttl', text: 'Keys' }));
    const keyList = (pairs) => {
      const dl = el('dl');
      for (const pair of pairs) {
        dl.appendChild(el('dt', {}, [el('kbd', { text: pair[0] })]));
        dl.appendChild(el('dd', { text: pair[1] }));
      }
      return dl;
    };
    helpPanel.appendChild(keyList(MOVIE_KEYS));
    helpPanel.appendChild(el('div', { class: 'sub', text: 'Drawing (Point, Line, Area)' }));
    helpPanel.appendChild(keyList(DRAWING_KEYS));
    helpPanel.appendChild(el('div', { class: 'sub', text: 'With a track picked' }));
    helpPanel.appendChild(keyList(CURATION_KEYS));
    // Mark the assistant's decisions in the review column until a person confirms or
    // changes them.
    helpPanel.appendChild(el('div', { class: 'sub', text: 'Assistant marks' }));
    const marks = el('dl', { class: 'rv-key', 'aria-label': 'Marks in the review column' });
    for (const mark of REVIEW_MARKS) {
      marks.appendChild(el('div', { class: 'rv-item', title: mark.glyph + ' ' + mark.name }, [
        el('dt', {}, [el('b', { class: 'rv-glyph', text: mark.glyph })]),
        el('dd', { text: mark.short }),
      ]));
    }
    helpPanel.appendChild(marks);
    helpPanel.appendChild(el('p', { text: 'None counts until confirmed.' }));

  }
  function toggleHelp(force) {
    const show = force === undefined ? helpPanel.hidden : force;
    helpPanel.hidden = !show;
    helpBtn.setAttribute('aria-expanded', show ? 'true' : 'false');
    // Under ?, or under File in the short panel, where ? lives in that menu;
    // as tall as the room below it, and it scrolls the rest.
    if (show) {
      placePop(helpPanel, helpBtn.getClientRects().length ? helpBtn : fileBtn);
      helpPanel.focus({ preventScroll: true });
    }
  }
  function closeHelp() {
    if (helpPanel.hidden) return false;
    const focused = helpPanel.contains(document.activeElement);
    toggleHelp(false);
    if (focused) (helpBtn.getClientRects().length ? helpBtn : fileBtn).focus({ preventScroll: true });
    return true;
  }
  helpBtn.addEventListener('click', () => toggleHelp());
  helpPanel.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && closeHelp()) ev.stopPropagation();
  });

  // Resuming a session. Curating a whole field is not a one-sitting job, and a
  // session that cannot be resumed is one that gets abandoned half-done.
  const loadInput = el('input', {
    type: 'file',
    accept: 'application/json,.json',
    'aria-hidden': 'true',
    tabIndex: -1,
  });
  loadInput.style.display = 'none';
  // Opening a log REPLACES the session rather than merging into it: `loadDoc`
  // calls `setOperations`, which assigns `ops` outright and empties the redo
  // stack, so there is no undo back to what was on screen. That makes this the
  // only irreversible control in the bar, and it was built by the same factory,
  // with the same styling, as the four exports sitting beside it — an affordance
  // that looks as safe as "Tracks" and is not. In an app that cannot even confirm
  // a save while embedded, one mis-click discarding an hour of annotation is the
  // same loss the export path goes to great lengths to avoid. So it arms first,
  // exactly the way Merge and Add point do, and only when there is work to lose.
  let loadArmed = false;
  const loadBtn = curateButton(
    'Open log…',
    'Resume from a saved curation log — replaces the edits in this session',
    () => {
      const pending = curation.summary().n_operations;
      if (pending > 0 && !loadArmed) {
        loadArmed = true;
        loadBtn.setAttribute('aria-pressed', 'true');
        announce('Opening a log discards the ' + pending + ' edit(s) in this session and' +
          ' cannot be undone. Save them first, or press Open log again to discard them.' +
          ' Esc cancels.', 'warn');
        return;
      }
      // Disarm as the picker opens, not when the load lands: a curator who opens
      // the dialog and cancels it must not be left one stray click from a discard.
      disarmLoad();
      loadInput.click();
    },
  );

  /** Drop the pending "press again to discard" state. */
  function disarmLoad() {
    if (!loadArmed) return;
    loadArmed = false;
    loadBtn.setAttribute('aria-pressed', 'false');
  }
  loadInput.addEventListener('change', () => {
    const file = loadInput.files && loadInput.files[0];
    loadInput.value = '';
    if (!file) return;
    // FileReader completions are not ordered by selection. The latest picker
    // choice owns the import; abort an older read so a large first file cannot
    // overwrite a smaller log selected afterwards.
    cancelPendingFileReads();
    const generation = fileLoadGeneration;
    if (file.size > MAX_CURATION_LOG_FILE_BYTES) {
      announce(
        'That curation log is larger than the 16 MiB load limit and was not read.',
        'err'
      );
      return;
    }
    const reader = new FileReader();
    pendingFileReaders.add(reader);
    const retire = () => pendingFileReaders.delete(reader);
    reader.onabort = retire;
    reader.onerror = () => {
      retire();
      if (disposed || generation !== fileLoadGeneration) return;
      announce('That file could not be read.', 'err');
    };
    reader.onload = () => {
      retire();
      if (disposed || generation !== fileLoadGeneration) return;
      let doc;
      try {
        const text = String(reader.result);
        assertSafeJsonText(text, 'Curation log');
        doc = JSON.parse(text);
      } catch (err) {
        announce('That file is not a curation log mtrack can read: ' + (err && err.message ? err.message : err), 'err');
        return;
      }
      const res = curation.loadDoc(doc);
      if (!res.ok) { announce('Cannot load that curation log: ' + res.reason, 'err'); return; }
      cancelMerge();
      disarmPlacement();
      if (res.curator) curatorInput.value = res.curator;
      // The opened file is already the durable copy of this exact operation
      // list. Only edits made after opening it should trigger the unload guard.
      markCurationSaved();
      const notes = res.warnings.concat(res.problems || []);
      announce('Loaded ' + res.n + (res.n === 1 ? ' operation' : ' operations') + ' from ' + file.name +
        (notes.length ? ' — but ' + notes.join('; ') + '.' : '.') + assistantSummary(res),
        notes.length || res.nNeedsReview ? 'warn' : '');
    };
    reader.readAsText(file);
  });

  /** Why ground truth cannot be saved now, or ''. The File menu's row says it. */
  function groundTruthBlocked(s) {
    if (!model.exportsAvailable) {
      return model.identityVerified === false
        ? 'this result’s identity was not verified, so nothing can be exported.'
        : 'the movie is shown on a subsampled timeline, so nothing can be exported.';
    }
    if (!curation.available) return curation.blockedReason;
    if (!s.source_resolution_groundtruth_eligible) {
      return 'a point was added or moved from display pixels. Save the curation log, or relocalise from full-resolution source pixels.';
    }
    if (s.n_verified === 0) return 'no track is verified yet; ground truth holds verified tracks only.';
    return '';
  }

  /* ── assistant review ───────────────────────────────────── */

  /* An assistant's edits are requests until a person settles them: a
   * verification is a proposal, a rejection is unconfirmed, a changed track
   * waits for a person's verification. The strip says how many wait, keys the
   * three marks the table shows, and walks the waiting tracks one at a time,
   * each selected at its first frame, so the person confirms or declines with
   * the movie in front of them. */
  const reviewText = el('span', { class: 'rv-text' });
  const reviewCurrent = el('span', { class: 'rv-current' });
  reviewText.appendChild(el('span', { class: 'rv-count' }));
  reviewText.appendChild(document.createTextNode(' '));
  reviewText.appendChild(reviewCurrent);
  const prevReviewBtn = curateButton('‹ Previous', 'Select the previous track awaiting your review (Shift + N)', () => stepReview(-1));
  const nextReviewBtn = curateButton('Next to review ›', 'Select the next track awaiting your review and go to its first frame (n)', () => stepReview(1));
  const confirmBtn = curateButton('Confirm', 'Confirm the assistant’s decision on the picked track (y)', () => doConfirm());
  // Confirming is what the person is on this strip to do.
  confirmBtn.classList.add('primary');
  const declineBtn = curateButton('Decline', 'Decline the assistant’s decision on the picked track (d)', () => doDecline());
  const reviewActions = el('span', { class: 'rv-actions' }, [prevReviewBtn, nextReviewBtn, confirmBtn, declineBtn]);
  const reviewStrip = el('div', {
    class: 'review-strip',
    role: 'region',
    'aria-label': 'Assistant edits awaiting your review',
    hidden: true,
  }, [
    reviewText,
    reviewActions,
  ]);
  app.appendChild(reviewStrip);

  function plural(n, word) {
    return n + ' ' + word + (n === 1 ? '' : 's');
  }

  /** "Claude", "Claude and Helper": who the log says the assistant was. */
  function assistantLabel() {
    const names = curation.assistantNames();
    if (!names.length) return 'The assistant';
    return 'The assistant (' + names.join(', ') + ')';
  }

  /** What the assistant did to this track, in words, or ''. */
  function reviewPhrase(t) {
    const mark = t ? reviewMark(t) : null;
    if (!mark) return '';
    const also = t.review.changed && mark.key !== 'changed' ? ', and changed its points' : '';
    return mark.key === 'rejected' ? 'rejected by the assistant' + also + '; Confirm keeps the rejection, Decline restores the track'
      : mark.key === 'proposed' ? 'verification proposed by the assistant' + also + '; Confirm verifies it, Decline withdraws the proposal'
        : 'points changed by the assistant; Confirm verifies the track as it is now, or correct it first';
  }

  function refreshReview() {
    if (!curation.available) { reviewStrip.hidden = true; return; }
    const s = curation.summary();
    const waiting = curation.needsReview();
    const involved = s.n_operations_assistant > 0 || waiting.length > 0;
    reviewStrip.hidden = !involved;
    if (!involved) return;
    reviewStrip.classList.toggle('settled', waiting.length === 0);
    const who = s.n_operations_assistant > 0
      ? assistantLabel() + ' wrote ' + s.n_operations_assistant + ' of ' +
        plural(s.n_operations, 'operation') + '. '
      : 'This result carries assistant decisions from an earlier review. ';
    reviewText.firstChild.textContent = who + (waiting.length
      ? plural(waiting.length, 'track') + (waiting.length === 1 ? ' awaits' : ' await') + ' your review.'
      : 'Nothing awaits your review.');
    const t = selectedId !== null ? model.trackById.get(selectedId) : null;
    const phrase = reviewPhrase(t);
    later(() => { reviewText.title = reviewText.textContent; }, 0);
    reviewCurrent.textContent = phrase
      ? 'Track ' + t.id + ' (' + (waiting.indexOf(t.id) + 1) + ' of ' + waiting.length + '): ' + phrase + '.'
      : '';
    reviewActions.hidden = waiting.length === 0;
    for (const b of [prevReviewBtn, nextReviewBtn]) b.disabled = waiting.length === 0;
    confirmBtn.disabled = !phrase;
    declineBtn.disabled = !phrase || (t.review.changed && !t.review.proposed && !t.review.rejected);
    const confirmWhat = !phrase ? 'select a track that awaits your review first'
      : t.review.rejected ? 'reject track ' + t.id + ' as the assistant did'
        : 'verify track ' + t.id;
    const declineWhat = !phrase ? 'select a track that awaits your review first'
      : t.review.rejected ? 'restore track ' + t.id + ' to the measurements'
        : t.review.proposed ? 'withdraw the assistant’s proposal on track ' + t.id
          : 'the assistant changed this track’s points; correct them, or reject the track';
    confirmBtn.title = 'Confirm (y): ' + confirmWhat;
    confirmBtn.setAttribute('aria-label', confirmBtn.title);
    declineBtn.title = 'Decline (d): ' + declineWhat;
    declineBtn.setAttribute('aria-label', declineBtn.title);
  }

  /** Select the next (or previous) track awaiting review, in id order, and
   *  show its first frame. Wraps at either end. */
  function stepReview(direction) {
    const waiting = curation.needsReview();
    if (!waiting.length) {
      announce('No track awaits your review.');
      return;
    }
    const at = selectedId;
    let target = direction > 0
      ? waiting.find((id) => at === null || id > at)
      : waiting.slice().reverse().find((id) => at === null || id < at);
    if (target === undefined) target = direction > 0 ? waiting[0] : waiting[waiting.length - 1];
    select(target, 'review');
    const t = model.trackById.get(target);
    if (t && t.n) seekTo(t.frames[0]);
    // The strip names what the assistant did; this line says where we are.
    announce('Track ' + target + ' selected at frame ' + (t && t.n ? t.frames[0] : player.frame) +
      ', its first frame.');
  }

  function settle(confirming) {
    const t = requireSelection();
    // Confirm and Decline write operations; a view-only result cannot.
    if (!t || !curation.available || !curation.active) return;
    const res = confirming ? curation.confirm(t.id) : curation.decline(t.id);
    if (!res.ok) {
      announce((confirming ? 'Nothing to confirm: ' : 'Cannot decline: ') + res.reason + '.');
      return;
    }
    const left = curation.needsReview().length;
    const done = confirming
      ? (res.decision === 'rejection' ? ' rejected by you.' : ' verified by you.')
      : (res.decision === 'rejection' ? ' restored to the measurements.' : ': proposal withdrawn.');
    announce('Track ' + t.id + done + ' ' + (left
      ? plural(left, 'track') + ' still ' + (left === 1 ? 'awaits' : 'await') + ' you; n goes to the next.'
      : 'Nothing else awaits your review.'));
  }

  function doConfirm() { settle(true); }
  function doDecline() { settle(false); }

  /** The load message's second sentence: what the assistant wrote and what
   *  waits for a person. Empty for a log people wrote alone. */
  function assistantSummary(res) {
    if (!res.nAssistant && !res.nNeedsReview) return '';
    const who = res.assistantNames && res.assistantNames.length
      ? 'The assistant (' + res.assistantNames.join(', ') + ')'
      : 'The assistant';
    return ' ' + (res.nAssistant ? who + ' wrote ' + res.nAssistant + ' of them' : 'The assistant wrote none of them') +
      '; ' + (res.nNeedsReview
      ? plural(res.nNeedsReview, 'track') + (res.nNeedsReview === 1 ? ' awaits' : ' await') +
        ' your review. n steps through them.'
      : 'nothing awaits your review.');
  }
  // On the panel, not in the title row, whose `overflow: hidden` cut it to
  // nothing; placed under its button when it opens (toggleHelp).
  app.appendChild(helpPanel);

  header.appendChild(fileBtn);
  header.appendChild(helpBtn);

  /** After a pick or an edit: the status line's track and actions, the
   *  overlay's edit layer, and the Tracks tab's count. */
  function refreshEditing() {
    refreshPick();
    refreshOverlayEditing();
    const has = selectedId !== null && model.trackById.has(selectedId);
    // New track needs no selection: the track it makes does not exist yet.
    if (!has && placing && placeMode !== 'new') disarmPlacement();
    if (!has && nudge) commitNudge();
    // A split adds a track and a merge removes one, so the tab's count is not
    // a mount-time constant any more.
    refreshTrackCount();
  }

  function requireSelection() {
    if (selectedId !== null && model.trackById.has(selectedId)) return model.trackById.get(selectedId);
    announce('Pick a track first: click it on the image or in Tracks.');
    return null;
  }

  function doReject() {
    const t = requireSelection();
    if (!t) return;
    const was = t.status;
    curation.toggleReject(t.id);
    announce('Track ' + t.id + (was === STATUS_REJECTED ? ' restored.' : ' rejected.'));
  }

  function doVerify() {
    const t = requireSelection();
    if (!t) return;
    const was = t.status;
    curation.toggleVerify(t.id);
    announce('Track ' + t.id + (was === STATUS_VERIFIED
      ? ' returned to unreviewed.'
      : ' verified; it goes into the ground-truth file.'));
  }

  function doSplit() {
    const t = requireSelection();
    if (!t) return;
    const res = curation.splitTrack(t.id, player.frame);
    if (!res.ok) { announce('Cannot split: ' + res.reason); return; }
    announce('Track ' + t.id + ' split at frame ' + player.frame + '; the tail is track ' +
      res.newTrackId + '. Both halves are unreviewed again.');
  }

  function cancelMerge() {
    if (mergeFrom === null) return;
    mergeFrom = null;
    joinCandidate = null;
    stage.overlay.state.mergeFromId = null;
    stage.overlay.state.suggestId = null;
    refreshPick();
    stage.invalidate();
  }

  function doMerge() {
    const t = requireSelection();
    if (!t) return;
    if (mergeFrom === null) {
      mergeFrom = t.id;
      joinCandidate = joinCandidateFor(t);
      stage.overlay.state.mergeFromId = t.id;
      stage.overlay.state.suggestId = joinCandidate ? joinCandidate.id : null;
      // The prompt stands in the status line until the join ends.
      announce('');
      stage.invalidate();
      return;
    }
    const other = model.trackById.get(pendingJoinTarget());
    if (!other) {
      announce('Pick a different track to join to track ' + t.id + ', or press Esc to cancel.');
      return;
    }
    const from = mergeFrom;
    const check = curation.checkMerge(from, other.id);
    if (!check.ok) {
      announce('Cannot join: ' + check.reason);
      cancelMerge();
      return;
    }
    cancelMerge();
    const res = curation.mergeTracks(from, other.id);
    if (!res.ok) { announce('Cannot join: ' + res.reason); return; }
    select(res.intoId, 'curate');
    if (res.warnings.length) {
      announce('Joined ' + from + ' and ' + other.id + ' into track ' + res.intoId +
        ', but ' + res.warnings.join('; ') + '. Undo with Cmd or Ctrl + Z if that is wrong.', 'warn');
    } else {
      announce('Joined tracks ' + from + ' and ' + other.id + ' into track ' + res.intoId + '.');
    }
  }

  function doDeletePoint() {
    // Delete with nothing picked: the marks are what it deletes (tools.js).
    if (selectedId === null || !model.trackById.has(selectedId)) {
      announce('Pick a mark first: click it on the image or in Marks; Delete then removes it.');
      return;
    }
    const t = model.trackById.get(selectedId);
    const res = curation.deletePoint(t.id, player.frame);
    if (!res.ok) { announce('Cannot delete: ' + res.reason); return; }
    announce(res.emptied
      ? 'Track ' + t.id + ' had one point; deleting it removed the track.'
      : 'Deleted the point of track ' + t.id + ' at frame ' + player.frame + '.');
  }

  /** Where the keyboard crosshair starts: the pointer if it is over the movie,
   *  else the selected track's point nearest in time, else the image centre. */
  function crosshairStart(t) {
    if (pointerSrc && Number.isFinite(pointerSrc.x) && Number.isFinite(pointerSrc.y)) {
      return { y: pointerSrc.y, x: pointerSrc.x };
    }
    // The image centre in pixel-centre coordinates (view.js).
    if (!t) return { y: (model.height - 1) / 2, x: (model.width - 1) / 2 };
    let best = -1;
    for (let i = 0; i < t.n; i++) {
      if (best < 0 || Math.abs(t.frames[i] - player.frame) < Math.abs(t.frames[best] - player.frame)) best = i;
    }
    return best >= 0 ? { y: t.ys[best], x: t.xs[best] } : { y: (model.height - 1) / 2, x: (model.width - 1) / 2 };
  }

  function setCrosshair(point) {
    stage.overlay.state.crosshair = point;
    stage.invalidate();
  }

  function armPlacement() {
    const t = requireSelection();
    if (!t) return;
    commitNudge();
    if (placing) disarmPlacement();
    placing = true;
    app.classList.add('placing');
    setCrosshair(crosshairStart(t));
    // The movie takes focus, so Enter places at the crosshair.
    stageEl.focus({ preventScroll: true });
    announce('Click where the comet is at frame ' + player.frame + '; the point joins track ' + t.id + '. Esc cancels.');
  }

  function disarmPlacement() {
    if (!placing) return;
    placing = false;
    placeMode = 'add';
    tracing = false;
    traceId = null;
    app.classList.remove('placing');
    setCrosshair(null);
  }

  /** What Escape, `t` or the pressed New track button says as it ends a trace. */
  function endTraceMessage() {
    const t = traceId === null ? null : model.trackById.get(traceId);
    if (placeMode === 'new') return 'New track cancelled; nothing was created.';
    return t
      ? 'Tracing ended. Track ' + t.id + ' has ' + plural(t.n, 'point') +
        '; verify it with v when it is right.'
      : 'Tracing ended.';
  }

  /**
   * Arm placement for a comet the tracker missed. The first click creates the
   * track and selects it; from then on each click adds the point at the
   * current frame and steps one frame, until Esc. No track needs to be
   * selected, because the one this makes does not exist yet.
   */
  function armNewTrack() {
    commitNudge();
    cancelMerge();
    if (placing) disarmPlacement();
    placing = true;
    placeMode = 'new';
    tracing = true;
    traceId = null;
    app.classList.add('placing');
    setCrosshair(crosshairStart(null));
    stageEl.focus({ preventScroll: true });
    announce('New track: click the missed comet at frame ' + player.frame +
      '. Each later click adds the next frame. Esc ends.');
  }

  /** After a traced point: step one frame and stay armed, or stop at the end. */
  function stepTrace(id, frame, done) {
    if (frame >= model.nFrames - 1) {
      disarmPlacement();
      announce(done + ' That was the last frame, so tracing ended.');
      return;
    }
    seekTo(frame + 1);
    announce(done + ' Tracing track ' + id + ': click the comet at frame ' + (frame + 1) +
      '. Esc ends.');
  }

  function snapNote(res) {
    return res.snapped
      ? ', snapped ' + res.distance.toFixed(2) + ' px to the local intensity maximum.'
      : ', placed raw' + (res.reason ? ' — ' + res.reason : '') + '.';
  }

  function doNewTrack(ySrc, xSrc) {
    const frame = player.frame;
    const res = curation.newTrack(frame, ySrc, xSrc);
    if (!res.ok) {
      announce('Cannot create a track: ' + res.reason + '. New track is still armed; Esc cancels.');
      return;
    }
    placeMode = 'add';
    traceId = res.newTrackId;
    select(res.newTrackId, 'curate');
    stepTrace(res.newTrackId, frame,
      'Created track ' + res.newTrackId + ' at frame ' + frame + snapNote(res));
  }

  function doTracePoint(ySrc, xSrc) {
    const id = traceId;
    if (id === null || !model.trackById.has(id)) {
      disarmPlacement();
      announce('The traced track no longer exists, so tracing ended.', 'warn');
      return;
    }
    const frame = player.frame;
    const res = curation.addPoint(id, frame, ySrc, xSrc);
    if (!res.ok) {
      announce('Cannot add a point: ' + res.reason + '. Still tracing track ' + id +
        '; move the frame slider to another frame, or press Esc.');
      return;
    }
    stepTrace(id, frame, 'Added frame ' + frame + ' to track ' + id + snapNote(res));
  }

  /** An armed click, or Enter at the crosshair. */
  function placeAt(ySrc, xSrc) {
    if (placeMode === 'new') { doNewTrack(ySrc, xSrc); return; }
    if (tracing) { doTracePoint(ySrc, xSrc); return; }
    disarmPlacement();
    doAddPoint(ySrc, xSrc);
  }

  function placeAtCrosshair() {
    const ch = stage.overlay.state.crosshair;
    if (!ch) return;
    placeAt(ch.y, ch.x);
  }

  /* Alt+arrows nudge the selected track's point at this frame. A run of
   * nudges is one edit: the preview moves with each press, and a single
   * move_point lands in the log when Alt is released, another key is pressed,
   * the frame or selection changes, or the keys pause for a moment. Twenty
   * one-pixel operations would bury the log and make undo step by pixels. */
  const NUDGE_IDLE_MS = 1200;
  let nudge = null;

  function nudgePoint(key, step) {
    const t = requireSelection();
    if (!t) return;
    if (!nudge || nudge.trackId !== t.id || nudge.frame !== player.frame) {
      commitNudge();
      const i = pointAtFrame(t, player.frame);
      if (i < 0) {
        announce('Track ' + t.id + ' has no point at frame ' + player.frame +
          ' to nudge. Press a to add one.');
        return;
      }
      nudge = { trackId: t.id, frame: player.frame, fromY: t.ys[i], fromX: t.xs[i], y: t.ys[i], x: t.xs[i], timer: null };
    }
    const dy = key === 'ArrowUp' ? -step : key === 'ArrowDown' ? step : 0;
    const dx = key === 'ArrowLeft' ? -step : key === 'ArrowRight' ? step : 0;
    nudge.y = Math.min(model.height - 1, Math.max(0, nudge.y + dy));
    nudge.x = Math.min(model.width - 1, Math.max(0, nudge.x + dx));
    stage.overlay.state.dragPoint = { trackId: nudge.trackId, frame: nudge.frame, y: nudge.y, x: nudge.x };
    stage.invalidate();
    cancelLater(nudge.timer);
    nudge.timer = later(commitNudge, NUDGE_IDLE_MS);
    announce('Nudging track ' + nudge.trackId + ' at frame ' + nudge.frame + ': ' +
      Math.hypot(nudge.y - nudge.fromY, nudge.x - nudge.fromX).toFixed(1) +
      ' px from where it was. Release Alt to record the move.');
  }

  function commitNudge() {
    if (!nudge) return;
    const pending = nudge;
    nudge = null;
    cancelLater(pending.timer);
    stage.overlay.state.dragPoint = null;
    stage.invalidate();
    if (disposed) return;
    const res = curation.movePoint(pending.trackId, pending.frame, pending.y, pending.x);
    if (!res.ok) {
      announce(res.reason === 'the point did not move'
        ? 'The point is back where it started; nothing was recorded.'
        : 'Cannot move: ' + res.reason);
      return;
    }
    announce('Moved the point of track ' + pending.trackId + ' at frame ' + pending.frame + ' by ' +
      res.op.moved_px.toFixed(2) + ' px, as one edit.');
  }

  function doAddPoint(ySrc, xSrc) {
    const t = requireSelection();
    if (!t) return;
    const res = curation.addPoint(t.id, player.frame, ySrc, xSrc);
    if (!res.ok) { announce('Cannot add a point: ' + res.reason); return; }
    announce(res.snapped
      ? 'Added a point to track ' + t.id + ' at frame ' + player.frame +
        ', snapped ' + res.distance.toFixed(2) + ' px to the local intensity maximum.'
      : 'Added a point to track ' + t.id + ' at frame ' + player.frame +
        ', placed raw' + (res.reason ? ' — ' + res.reason : '') + '.');
  }

  function doUndo() {
    if (!curation.canUndo()) {
      announce(curation.undoDepth === 0 ? 'Nothing to undo.' : 'Undo history limit reached.');
      return;
    }
    const op = curation.undo();
    if (!op) return;
    cancelMerge();
    // While tracing, undoing a placed point goes back to its frame, so the next
    // click places it there again and the trace keeps no one-frame hole. An
    // undone delete or move puts a point back, so it leaves the frame alone.
    if (tracing && traceId !== null && operationTrackId(op) === traceId &&
        (op.op === 'add_point' || op.op === 'new_track') && typeof op.frame === 'number') {
      seekTo(op.frame);
      if (op.op === 'new_track') {
        disarmPlacement();
        announce('Undid new track ' + op.new_track_id + ', so tracing ended.');
        return;
      }
      announce('Undid ' + describeOp(op) + ' at frame ' + op.frame + '. Still tracing track ' +
        traceId + ': click the comet at frame ' + op.frame + ', or press Esc.');
      return;
    }
    announce('Undid ' + describeOp(op) + '.');
  }

  function doRedo() {
    const op = curation.redo();
    if (!op) { announce('Nothing to redo.'); return; }
    // The redone point fills its frame again, so a trace moves on to the next.
    if (tracing && traceId !== null && op.op === 'add_point' && op.track_id === traceId) {
      stepTrace(traceId, op.frame, 'Redid add point on track ' + traceId + ' at frame ' + op.frame + '.');
      return;
    }
    announce('Redid ' + describeOp(op) + '.');
  }

  /** "add point on track 4", or "new track 12" for the one op without a track_id. */
  function describeOp(op) {
    const id = operationTrackId(op);
    // "reject track 7" and "merge into track 7", not "reject track on track 7".
    if (op.op === 'new_track') return 'new track ' + id;
    if (op.op === 'merge_tracks') return 'join into track ' + id;
    if (/_track$/.test(op.op)) return op.op.replace(/_/g, ' ') + ' ' + id;
    return op.op.replace(/_/g, ' ') + ' on track ' + id;
  }

  /* Canvas editing: place a point on empty space, drag a handle to move one. */

  // While placement is armed the next click means "put a point here", full
  // stop. Letting it grab a nearby handle instead would silently turn an
  // intended addition into a move — two different operations in the log, one
  // of which the curator did not ask for.
  stage.edit.findPoint = (cx, cy, tol) => (placing ? null : stage.overlay.hitTestPoint(cx, cy, tol));

  stage.edit.onMovePoint = (trackId, frame, ySrc, xSrc) => {
    const res = curation.movePoint(trackId, frame, ySrc, xSrc);
    if (!res.ok) {
      if (res.reason !== 'the point did not move') announce('Cannot move: ' + res.reason);
      return;
    }
    announce('Moved the point of track ' + trackId + ' at frame ' + frame + ' by ' +
      res.op.moved_px.toFixed(2) + ' px.');
  };

  stage.edit.onPlace = (frame, ySrc, xSrc) => {
    if (!placing) return false;
    if (placeMode !== 'new' && (selectedId === null || !model.trackById.has(selectedId))) {
      disarmPlacement();
      return false;
    }
    placeAt(ySrc, xSrc);
    return true;
  };

  stageEl.addEventListener('pointermove', (ev) => {
    const rect = stageEl.getBoundingClientRect();
    pointerSrc = stage.toSource(ev.clientX - rect.left, ev.clientY - rect.top);
    // The crosshair follows the mouse too, so the two ways of aiming agree.
    if (placing && pointerSrc) setCrosshair({ y: pointerSrc.y, x: pointerSrc.x });
  });
  stageEl.addEventListener('pointerleave', () => { pointerSrc = null; });

  /* Exports — all client-side, all Blob, no network. */

  function baseName() {
    // `.ome.tif` is one extension; leaving `.ome` behind named exports
    // `cell07.ome_tracks.csv`.
    return (model.source.filename || 'mtrack').replace(/(\.ome)?\.[^.]+$/i, '');
  }

  // A download is not observable from inside a sandboxed frame (util.js
  // `downloadSupport`), and Claude Science runs this viewer sandboxed. So an
  // hour of curation can be discarded by the browser while the viewer says
  // "downloaded". Every text export therefore keeps its payload, and any
  // outcome short of a confirmed save offers it back for copying.
  const handoff = el('section', { class: 'handoff', hidden: true });
  const handoffTitle = el('p', { class: 'handoff-title status-line warn' });
  const handoffText = el('textarea', {
    class: 'handoff-text mono', readOnly: true, spellcheck: false,
    'aria-label': 'Export text, for copying out',
  });
  let handoffReturnFocus = null;
  let handoffVersion = 0;
  const handoffCopy = curateButton('Copy', 'Copy the text above to the clipboard', () => {
    const version = handoffVersion;
    const text = handoffText.value;
    handoffText.focus();
    handoffText.select();
    let ok = false;
    try {
      ok = document.execCommand && document.execCommand('copy');
    } catch (err) {
      ok = false;
    }
    // `navigator.clipboard` needs a permission a sandboxed frame may not have,
    // and it resolves asynchronously, so it is the fallback, not the primary.
    if (!ok && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => { if (version === handoffVersion) flash(handoffCopy, 'copied'); },
        () => { if (version === handoffVersion) flash(handoffCopy, 'select it'); }
      );
      return;
    }
    flash(handoffCopy, ok ? 'copied' : 'select it');
  });
  const handoffClose = curateButton('Close', 'Hide the export text', () => {
    handoffVersion++;
    const returnFocus = handoffReturnFocus;
    handoffReturnFocus = null;
    handoff.hidden = true;
    handoffText.value = '';
    if (returnFocus?.isConnected && !returnFocus.disabled) {
      returnFocus.focus({ preventScroll: true });
    }
  });
  // Copy leads and is the filled button: when a save cannot land, copying is
  // the next step, so it is the first thing in the bar.
  handoffCopy.classList.add('primary');
  handoff.appendChild(el('div', { class: 'handoff-bar' }, [handoffCopy, handoffTitle, handoffClose]));
  handoff.appendChild(handoffText);

  /** A blocked Save opens under its row. A refused File Copy closes the
   *  menu and opens over the image. Other requests use the page's own slot. */
  function placeHandoff(origin) {
    const row = origin && typeof origin.closest === 'function' ? origin.closest('.xrow') : null;
    if (row) row.after(handoff);
    else if (origin === fileBtn) stageBox.appendChild(handoff);
    else if (handoff.parentNode !== app) app.insertBefore(handoff, transport.parentNode === app ? transport : null);
  }

  /** Offer `text` for copying, naming the file it was meant to become. */
  function offerText(name, text, why, returnFocus) {
    handoffVersion++;
    handoffReturnFocus = returnFocus instanceof HTMLElement ? returnFocus : null;
    handoffTitle.textContent = why + ' — ' + name + ', ' + fmtBytes(text.length);
    handoffText.value = text;
    placeHandoff(handoffReturnFocus);
    handoff.hidden = false;
    handoffText.focus({ preventScroll: true });
    // Selected, so Cmd/Ctrl+C copies at once. Backward, so the caret sits at
    // the start: a box scrolled to the caret at the end opened a CSV on its
    // last five rows, which reads like a truncated file.
    handoffText.setSelectionRange(0, text.length, 'backward');
    handoffText.scrollTop = 0;
    handoff.scrollIntoView({ block: 'nearest' });
  }

  // How long to wait for a host that said it would handle the save. Long enough
  // for a round trip through the app bridge and a disk write, short enough that
  // a wedged host does not leave the button dead with no explanation.
  const HOST_SAVE_TIMEOUT_MS = 20000;
  const HOST_SAVE_KINDS = new Set([
    'curation',
    'groundtruth',
    'marks',
    'tracks_table_csv',
    'tracks_csv',
    'points_csv',
    'segments_csv',
    'summary_csv',
  ]);
  // The kinds whose file holds a chosen set of tracks. Their request names the
  // scope, and the host puts it in the file name, so a subset can never be
  // written over the all-tracks table.
  const HOST_SCOPED_KINDS = new Set(['tracks_csv', 'points_csv', 'segments_csv', 'summary_csv']);
  const HOST_SAVE_SCOPES = new Set(EXPORT_SCOPES.map((scope) => scope.id));

  /** Refuse programmer errors before untrusted data can reach the host event. */
  function requireHostSaveKind(kind) {
    if (HOST_SAVE_KINDS.has(kind)) return kind;
    throw new TypeError(
      'Invalid mtrack host-save kind: expected one of ' + [...HOST_SAVE_KINDS].join(', ') +
      '; received ' + String(kind)
    );
  }

  function requireHostSaveScope(kind, scope) {
    if (scope === undefined || scope === null) {
      if (kind === 'segments_csv' || kind === 'summary_csv') {
        throw new TypeError('The ' + kind + ' host save needs a scope.');
      }
      return undefined;
    }
    if (!HOST_SCOPED_KINDS.has(kind) || !HOST_SAVE_SCOPES.has(scope)) {
      throw new TypeError('Invalid mtrack host-save scope ' + String(scope) + ' for ' + kind);
    }
    return scope;
  }

  /**
   * Ask the host to write this export beside the run it came from.
   *
   * The seam is a `mtrack:save` `CustomEvent`, matching the existing
   * `mtrack:state` pattern — the viewer stays a static page that announces what
   * it wants, rather than one that needs a handler injected into it.
   *
   * Two rules make this safe and non-annoying:
   *
   * - The page names a `kind`, never a path. The host derives the destination
   *   from the run it already loaded. A page that could name its own path would
   *   be an arbitrary-file-overwrite primitive, and this page is untrusted
   *   browser content.
   * - A listener must call `claim()` synchronously to say it will answer. With
   *   no host — every plain browser — nothing claims, and delivery falls through
   *   to the ordinary download immediately instead of waiting out a timeout.
   *
   * Resolves to `null` when there is no host, or `{ ok, path, error }`.
   */
  function requestHostSave(kind, name, text, mime, scope) {
    if (disposed) return Promise.resolve({ aborted: true });
    const safeKind = requireHostSaveKind(kind);
    const safeScope = requireHostSaveScope(safeKind, scope);
    let claimed = false;
    let settle = null;
    const answered = new Promise((resolve) => { settle = resolve; });
    let done = false;
    let timeout = null;
    const abort = () => respond({ aborted: true });
    const respond = (result) => {
      if (done) return;
      done = true;
      cancelLater(timeout);
      timeout = null;
      pendingHostSaves.delete(abort);
      settle(result && typeof result === 'object' ? result : { ok: false });
    };

    const detail = {
      kind: safeKind, name, mime, text,
      schema: 'mtrack.save.v1',
      claim: () => { claimed = true; },
      respond,
    };
    // Additive: a request without `scope` is the original whole-result save,
    // which older hosts and older pages still exchange unchanged.
    if (safeScope) detail.scope = safeScope;
    try {
      window.dispatchEvent(new CustomEvent('mtrack:save', { detail }));
    } catch (err) {
      return Promise.resolve(null);
    }
    if (!claimed) return Promise.resolve(null);
    if (!done) {
      pendingHostSaves.add(abort);
      timeout = later(() => respond({
        ok: false,
        error: 'the host did not answer in ' +
          Math.round(HOST_SAVE_TIMEOUT_MS / 1000) + ' s',
      }), HOST_SAVE_TIMEOUT_MS);
    }
    return answered;
  }

  /** Deliver one text export and report its outcome after the host answers. */
  async function deliverText(text, name, mime, btn, kind, scope) {
    // Several save controls remain intentionally available while a host write
    // is pending. Their responses can arrive in any order, but the one most
    // recently requested owns the single feedback/copy-out surface. An older
    // failure must not replace a newer payload or steal focus back to itself.
    const deliveryVersion = ++textDeliveryVersion;
    const hosted = await requestHostSave(kind, name, text, mime, scope);
    if (disposed || hosted?.aborted) return { saved: false, sentence: '', aborted: true };
    const superseded = deliveryVersion !== textDeliveryVersion;
    if (hosted && hosted.ok) {
      const where = typeof hosted.path === 'string' && hosted.path ? hosted.path : name;
      return { saved: true, hosted: true, sentence: ' Saved to ' + where + '.', superseded };
    }
    if (hosted && !hosted.ok) {
      // A host that tried and failed is worth reporting in its own words: it
      // knows things this page cannot, like a read-only directory.
      if (!superseded) {
        flash(btn, 'not saved');
        offerText(name, text, 'The host could not save this file', btn);
      }
      const why = typeof hosted.error === 'string' && hosted.error ? hosted.error : 'no reason given';
      return {
        saved: false,
        sentence: ' The host could not save ' + name + ' (' + why + '), so the text' +
          ' is below — copy it out.', superseded,
      };
    }

    const blob = new Blob([text], { type: mime });
    const outcome = downloadBlob(blob, name, deferDownloadRevoke);
    if (outcome === 'saved') {
      return { saved: true, sentence: ' Downloaded ' + name + '.', superseded };
    }
    if (outcome === 'blocked') {
      if (!superseded) {
        flash(btn, 'blocked');
        offerText(name, text, 'This viewer cannot save files here', btn);
      }
      return {
        saved: false,
        sentence: ' This viewer cannot download files here, so the text is below —' +
          ' copy it into ' + name + '.', superseded,
      };
    }
    if (!superseded) {
      flash(btn, 'check below');
      offerText(name, text, 'Download attempted; delivery cannot be confirmed here', btn);
    }
    return {
      saved: false,
      sentence: ' A download of ' + name + ' was attempted, but an embedded viewer' +
        ' cannot confirm it arrived — if it did not, copy the text below.', superseded,
    };
  }

  /** Report an export, warning-toned unless the file is known to be saved.
   *
   *  The status line carries it. */
  function announceExport(what, d) {
    if (disposed || d?.aborted || d?.superseded) return;
    announce(what + d.sentence, d.saved ? '' : 'warn');
  }

  async function exportCurationLog(btn) {
    // The curator's name is asked once, at the first save, in the File menu.
    if (!curatorInput.value.trim() && !curatorAsked && curatorRow) {
      curatorAsked = true;
      curatorRow.hidden = false;
      if (curatorRow.parentNode && curatorRow.parentNode.tagName === 'DETAILS') curatorRow.parentNode.open = true;
      if (!(openPop && openPop.pop === filePop)) togglePop(filePop, fileBtn);
      curatorInput.focus({ preventScroll: true });
      announce('Your name goes in the log: type it, then Save again. Empty saves without one.');
      return;
    }
    const name = baseName() + '_curation.json';
    const exportedFingerprint = curationFingerprint();
    const exportedOperations = curation.summary().n_operations;
    const text = JSON.stringify(curation.doc(curatorInput.value), null, 1) + '\n';
    const delivered = await deliverText(text, name, 'application/json', btn, 'curation');
    // A sandboxed download attempt and the copy-out fallback are deliberately
    // not "saved": the bytes may still exist only inside this page. A confirmed
    // host write or top-level download establishes the new clean baseline.
    const stillCurrent = curationFingerprint() === exportedFingerprint;
    if (delivered.saved && stillCurrent) markCurationSaved();
    announceExport('Curation log: ' + exportedOperations +
      (exportedOperations === 1 ? ' operation.' : ' operations.') +
      (delivered.saved && !stillCurrent ? ' Newer edits remain unsaved.' : ''),
    delivered.saved && !stillCurrent ? { ...delivered, saved: false } : delivered);
  }

  async function exportGroundTruth(btn) {
    const s = curation.summary();
    if (!s.n_verified) {
      announceExport('Nothing to export: ground truth is built from verified tracks only, and none are verified yet.',
        { saved: false, sentence: '' });
      return;
    }
    const name = baseName() + '_groundtruth.json';
    const text = JSON.stringify(groundTruthDoc(model, curation.doc(curatorInput.value)), null, 1) + '\n';
    announceExport('Ground truth: ' + s.n_verified + ' verified track(s), scoreable ' +
      'with mtrack.validate.score.',
      await deliverText(text, name, 'application/json', btn, 'groundtruth'));
  }

  /* The scoped table files. One description per file: what the Export tab
   * says about it, how its text is built, and which host kind saves it. */
  const SCOPED_FILES = {
    tracks: {
      title: 'Track table',
      what: 'Per track: start, end, distance, speed, review and QC status.',
      unit: 'track',
      kind: 'tracks_csv',
      build: scopedTracksCsv,
      rows: (tracks) => tracks.length,
    },
    points: {
      title: 'Points',
      what: 'Per point: frame, time, position (px, µm). Intensity and SNR: not covered by result_id.',
      unit: 'point',
      kind: 'points_csv',
      build: scopedPointsCsv,
      rows: (tracks) => tracks.reduce((total, t) => total + t.n, 0),
    },
    segments: {
      title: 'Segments',
      what: model.cometMode === true
        ? 'Per comet-motion phase. Shrink = backward motion, pause = slow; not lattice events.'
        : 'One row per growth, pause or shrink phase, with its fitted speed.',
      unit: 'segment',
      kind: 'segments_csv',
      build: scopedSegmentsCsv,
      rows: (tracks) => segmentRowCount(model, tracks),
      unavailable: () => segmentsUnavailableReason(model),
    },
    summary: {
      title: 'Summary',
      what: 'Per quantity, with unit: counts and medians in scope, plus the unedited run summary.',
      unit: 'row',
      kind: 'summary_csv',
      build: scopedSummaryCsv,
      rows: (tracks, scope) => summaryRowCount(model, tracks, scope),
    },
  };

  function scopedFileName(file, scope) {
    return baseName() + '_' + file + '_' + scope + '.csv';
  }

  /** Save one scoped table. `scope` is read at the click, never cached, so the
   *  file holds what the Export tab said it would. */
  async function exportScoped(file, btn, scopeOverride) {
    if (!model.exportsAvailable) return;
    const spec = SCOPED_FILES[file];
    const scope = scopeOverride || exportScope;
    const tracks = scopedTracks(model, scope, marked);
    if (spec.unavailable && spec.unavailable()) {
      announceExport(spec.title + ' not saved: ' + spec.unavailable(), { saved: false, sentence: '' });
      return;
    }
    if (scope === 'marked' && !tracks.length) {
      announceExport('Nothing to save: no tracks are marked. ⌘/Ctrl-click tracks, Shift-click a range of rows, or press x.',
        { saved: false, sentence: '' });
      return;
    }
    const n = spec.rows(tracks, scope);
    const text = modelCsvPreamble(model) + spec.build(model, tracks, scope);
    const delivered = await deliverText(
      text, scopedFileName(file, scope), 'text/csv;charset=utf-8', btn, spec.kind, scope,
    );
    if (delivered.saved && btn && !delivered.superseded) flash(btn, delivered.hosted ? 'saved' : 'downloaded');
    announceExport(spec.title + ', ' + scopeInfo(scope).phrase + ': ' + n + ' ' + spec.unit
      + (n === 1 ? '' : 's') + '.', delivered);
  }

  app.appendChild(stageBox);
  app.appendChild(handoff);

  /* The drawing tools, the marks and their routes out (tools.js), in the
   * shell's places: the tools in the strip (the rail in a short panel), Copy
   * for chat on the strip's filled button, the Fiji items in the Fiji
   * popover, the marks list in the drawer's Marks tab, the tool's hint and
   * the replies in the status line. Esc closes an open popover first. */
  drawing = createMarks({
    model, stage, stageEl, movieName: model.source.filename,
    markContext: bundle.mark_context,
    seek: (f) => { player.pause(); player.seek(f); }, togglePlay: () => player.toggle(),
    curationUndoDepth: () => curation.undoDepth, shownWidth, closeHelp,
  });
  mountTools(toolMount, drawing, { undo: false });
  bindCopyButton(copyChatBtn, drawing);
  fillFijiMenu(fijiPop, drawing, () => closePop());
  let readingMarksFile = false;
  mountMarksPanel(panes.get('marks'), drawing, {
    tab: tabButtons.get('marks'),
    saveFile: (text, button) => deliverText(text, baseName() + '.marks.json', 'application/json', button, 'marks'),
    onFileRead: (pending) => { readingMarksFile = pending; },
  });
  drawing.registerMenu({
    close() { const had = !!openPop; closePop(); return had; },
    contains: (node) => !!openPop && (openPop.pop.contains(node) || openPop.btn.contains(node)),
  });
  drawing.on('hint', () => {
    // A new rectangle's size takes over from the previous mark's reply.
    if (stage.marks.state.draft?.kind === 'rect' && sayText.textContent) announce('');
    else refreshPick();
  });
  // A tool change clears a standing reply. Point, Line or Area lets go of a
  // picked track, and a picked mark lets go of it too: one thing is picked.
  drawing.on('tool', (t) => { announce(''); if (t !== 'pick' && selectedId !== null) select(null, 'tool'); });
  drawing.on('pick', (id) => { if (id && selectedId !== null) select(null, 'mark'); });
  // A reply from the drawing stands in the status line until the next one,
  // or until it clears itself, unless something else spoke in between.
  let drawingReply = '';
  drawing.on('reply', (text) => {
    if (text) announce(text);
    else if (sayText.textContent === drawingReply) announce('');
    drawingReply = text;
  });

  /* ── transport ──────────────────────────────────────────── */

  // Where the viewer opens. Frame 0 of a real acquisition usually carries no
  // tracks at all, so opening there shows sensor noise and none of the result;
  // `openingFrame` picks the earliest frame that actually carries evidence.
  const opening = openingFrame(model);

  const playBtn = el('button', {
    class: 'btn icon play',
    type: 'button',
    'aria-label': 'Play',
    title: 'Play / pause (space)',
    text: '▶',
  });
  const scrub = el('input', {
    type: 'range',
    class: 'scrub',
    min: '0',
    max: String(Math.max(0, model.nFrames - 1)),
    step: '1',
    value: String(opening.frame),
    'aria-label': 'Frame',
  });
  const counter = el('span', { class: 'counter', 'aria-live': 'off' });
  const compactTransport = window.matchMedia?.('(max-width: 579px)');
  /** "19 / 119 · 38.0 s": the frame, the last frame, and the experiment
   *  time. Frames count from 0, as in every mtrack file; Fiji's number is only
   *  in copied text. The frame number is the first `<b>`, which the demo
   *  recorder reads. A windowed run names the source frame in the tooltip. */
  // A result that tracked a trimmed or strided selection: the counter also
  // names the movie's frame, the number a mark's text carries.
  const remapped = Array.from({ length: model.nFrames }, (_, f) => sourceFrameAt(model, f)).some((s, f) => s !== f);
  function writeCounter(f) {
    clear(counter);
    counter.appendChild(el('b', { text: String(f) }));
    counter.appendChild(document.createTextNode(' / ' + (model.nFrames - 1)));
    let context;
    if (remapped) {
      const s = sourceFrameAt(model, f);
      context = 'movie frame ' + s;
      counter.title = 'Frame ' + f + ' of the ' + model.nFrames + ' frames this result tracked is the movie\'s frame ' + s +
        ' (Fiji ' + (s + 1) + '); marks name the movie\'s frame';
    } else {
      context = fmt(f * model.calib.timeStep, model.calib.hasTemporal ? 1 : 0) + ' ' + model.calib.timeUnit;
      if (win && win.step) counter.title = 'Source frame ' + (win.first + f * win.step) + ' of 0–' + (win.total - 1);
    }
    counter.appendChild(el('span', { class: 'counter-context' }, [el('span', { class: 'counter-sep', text: ' · ' }), context]));
  }
  /* Wide enough for the last frame, from the start.
   *
   * "0 / 59 · 0.0 s" is shorter than "59 / 59 · 118.0 s". Reserve the width
   * of the last frame after mounting the transport so the slider's start
   * and thumb travel stay fixed during playback. */
  function reserveCounterWidth() {
    if (counterBtn.hidden) return;
    counterBtn.style.removeProperty('--counter-width');
    writeCounter(Math.max(0, model.nFrames - 1));
    const width = counter.scrollWidth + counterBtn.clientWidth - counter.clientWidth;
    if (width > 0) counterBtn.style.setProperty('--counter-width', width + 'px');
  }
  function refreshCounterWidth() {
    reserveCounterWidth();
    writeCounter(player.frame);
  }

  /* "Take me to that moment." A frame number, or on a calibrated timeline a
   * time — "38s" or "1:20". Enter goes there and pauses; Escape leaves. Frames
   * count from 0, as the counter beside it does. */
  const gotoLabel = model.calib.hasTemporal
    ? 'Go to a frame number, or a time such as 38s or 1:20, then press Enter'
    : 'Go to a frame number, then press Enter';
  const gotoInput = el('input', {
    type: 'text',
    class: 'goto',
    inputMode: 'decimal',
    spellcheck: false,
    autocomplete: 'off',
    placeholder: 'Go to',
    'aria-label': gotoLabel,
    title: gotoLabel,
  });

  /* The refusal floats above the field, so the transport does not reflow
   * when it appears. Polite live region: it is said once, when it changes. */
  const gotoMsg = el('span', {
    class: 'goto-msg', id: 'mtrack-goto-msg', role: 'status', 'aria-live': 'polite', hidden: true,
  });
  gotoInput.setAttribute('aria-describedby', 'mtrack-goto-msg');
  const gotoWrap = el('span', { class: 'goto-wrap' }, [gotoInput, gotoMsg]);

  /** A displayed frame index, or null when the text is not a moment. */
  function parseMoment(text) {
    const v = text.trim().toLowerCase();
    if (/^\d+$/.test(v)) return Number(v);
    if (!model.calib.hasTemporal || !(model.calib.timeStep > 0)) return null;
    let seconds = null;
    let m = v.match(/^(\d+(?:\.\d+)?)\s*s$/);
    if (m) seconds = Number(m[1]);
    m = v.match(/^(\d+):(\d{1,2}(?:\.\d+)?)$/);
    if (m) seconds = Number(m[1]) * 60 + Number(m[2]);
    return seconds === null ? null : Math.round(seconds / model.calib.timeStep);
  }
  gotoInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      ev.stopPropagation();
      const frame = parseMoment(gotoInput.value);
      const ok = frame !== null && Number.isFinite(frame);
      gotoInput.classList.toggle('bad', !ok);
      gotoInput.setAttribute('aria-invalid', ok ? 'false' : 'true');
      // Announce invalid input when the user presses Enter.
      gotoMsg.textContent = ok ? '' : '“' + gotoInput.value.trim().slice(0, 24) + '” is not a frame. '
        + (model.calib.hasTemporal
          ? 'Type a frame from 0 to ' + (model.nFrames - 1) + ', or a time such as 38s or 1:20.'
          : 'Type a frame from 0 to ' + (model.nFrames - 1) + '.');
      gotoMsg.hidden = ok;
      if (!ok) return;
      seekTo(frame);
      gotoInput.value = '';
    } else if (ev.key === 'Escape') {
      ev.stopPropagation();
      gotoInput.value = '';
      gotoInput.classList.remove('bad');
      gotoInput.removeAttribute('aria-invalid');
      gotoMsg.hidden = true;
      gotoInput.blur();
    }
  });
  gotoInput.addEventListener('input', () => {
    gotoInput.classList.remove('bad');
    gotoInput.removeAttribute('aria-invalid');
    gotoMsg.hidden = true;
  });
  gotoInput.addEventListener('blur', () => { gotoMsg.hidden = true; });

  // Opening away from t=0 is only honest if the reader cannot mistake the
  // opening view for the start of the movie. The counter beside this note
  // already carries the frame and the experiment time; the note is what makes
  // those numbers *land*, because a reader who has no reason to doubt the start
  // does not read them. It clears itself once the frame moves — from then on the
  // reader chose the frame, and a sentence about where the viewer opened is just
  // clutter over the counter.
  // Why the page opens where it does, one hover away on the frame number.
  const openingTip = opening.frame > 0
    ? 'Opened at frame ' + opening.frame + ', the first busy frame: at least half the peak track count (' +
      opening.count + ' of ' + opening.peak + ').'
    : '';
  // Seconds per shown frame (stride included), or null without a known
  // frame interval: the labels then fall back to frames per second.
  const shownFrameS = model.calib.hasTemporal ? model.calib.frameIntervalS : null;
  const speedTitle = (s) => 'Playback speed: ' + String(BASE_FPS * s) + ' frames per second' +
    (shownFrameS ? ' (' + speedLabel(s, shownFrameS) + ')' : '');
  const speedSel = selectControl(
    'Playback speed',
    SPEEDS.map((s) => ({ id: String(s), label: speedLabel(s, shownFrameS) })),
    '1',
    (v) => {
      player.setSpeed(Number(v) || 1);
      speedSel.title = speedTitle(Number(v) || 1);
    }
  );
  speedSel.title = speedTitle(1);
  const loopBtn = toggleButton('Loop', 'Loop playback', true, (v) => player.setLoop(v));

  /* Speed and Loop sit behind Play, as Fiji's Animation Options do: a
   * right-click or a long press on Play opens them. */
  const playPop = el('div', {
    class: 'popover play-pop', role: 'group', 'aria-label': 'Playback', hidden: true, tabIndex: -1,
  }, [el('span', { class: 'field-lbl', text: 'Speed' }), selectWrap(speedSel), loopBtn]);
  playBtn.title = 'Play / pause (Space). Right-click for speed and loop.';
  let pressTimer = null;
  let pressOpened = false;
  playBtn.addEventListener('contextmenu', (ev) => {
    ev.preventDefault();
    togglePop(playPop, playBtn, true);
  });
  playBtn.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    pressOpened = false;
    cancelLater(pressTimer);
    pressTimer = later(() => { pressOpened = true; togglePop(playPop, playBtn, true); }, 550);
  });
  for (const type of ['pointerup', 'pointerleave', 'pointercancel']) {
    playBtn.addEventListener(type, () => { cancelLater(pressTimer); pressTimer = null; });
  }

  /* The frame number is also the way to type one: a click turns it into a
   * field; Enter goes there, Esc or leaving puts the number back. */
  const counterBtn = el('button', {
    class: 'counter-btn', type: 'button', 'aria-label': 'Frame: click to type one',
    title: 'Frames 0 to ' + (model.nFrames - 1) + ' (' + plural(model.nFrames, 'frame') + '); Fiji counts from 1. ' +
      'Click to type a frame' + (model.calib.hasTemporal ? ' or a time' : '') + (openingTip ? '. ' + openingTip : ''),
  }, [counter]);
  // Alt+wheel on the image steps frames, as Fiji's wheel does; the plain wheel
  // zooms (stage.js). A notch is one frame; a trackpad steps every 50 px.
  let wheelRest = 0;
  stageEl.addEventListener('wheel', (ev) => {
    if (!ev.altKey) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    const d = (Math.abs(ev.deltaY) >= Math.abs(ev.deltaX) ? ev.deltaY : ev.deltaX) *
      (ev.deltaMode === 1 ? 40 : ev.deltaMode === 2 ? 400 : 1);
    wheelRest = Math.abs(d) >= 50 ? d : wheelRest + d;
    if (Math.abs(wheelRest) < 50) return;
    player.step(wheelRest > 0 ? 1 : -1);
    wheelRest = 0;
  }, { capture: true, passive: false });
  gotoWrap.hidden = true;
  function openGoto() {
    counterBtn.hidden = true;
    gotoWrap.hidden = false;
    gotoInput.value = String(player.frame);
    gotoInput.focus();
    gotoInput.select();
  }
  function closeGoto() {
    if (gotoWrap.hidden) return;
    gotoWrap.hidden = true;
    gotoMsg.hidden = true;
    counterBtn.hidden = false;
    refreshCounterWidth();
  }
  counterBtn.addEventListener('click', openGoto);
  gotoInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !gotoInput.classList.contains('bad')) { closeGoto(); counterBtn.focus(); }
  });
  gotoInput.addEventListener('blur', () => closeGoto());

  const transport = el('div', { class: 'slider-row', role: 'group', 'aria-label': 'Frames' }, [
    playBtn, counterBtn, gotoWrap, scrub,
  ]);
  app.appendChild(transport);
  app.appendChild(side);
  for (const pop of [layersPop, fijiPop, playPop, filePop]) app.appendChild(pop);
  reserveCounterWidth();

  const player = createPlayer(model.nFrames, onFrame, (playing) => {
    playBtn.textContent = playing ? '❙❙' : '▶';
    playBtn.setAttribute('aria-label', playing ? 'Pause' : 'Play');
  }, opening.frame);
  compactTransport?.addEventListener?.('change', refreshCounterWidth);
  playBtn.addEventListener('click', () => player.toggle());
  scrub.addEventListener('input', () => {
    player.pause();
    player.seek(Number(scrub.value));
  });

  function onFrame(f) {
    if (nudge && nudge.frame !== f) commitNudge();
    stage.setFrame(f);
    if (kymo) kymo.setFrame(f);
    if (scrub.value !== String(f)) scrub.value = String(f);
    // The ink fill up to the thumb; the stylesheet draws it from this share.
    scrub.style.setProperty('--fill', (model.nFrames > 1 ? (f / (model.nFrames - 1)) * 100 : 0) + '%');
    if (exportUi && openPop && openPop.pop === filePop) exportUi.refreshFrame();
    writeCounter(f);
  }

  /* ── panels ─────────────────────────────────────────────── */

  const table = createTable(
    panes.get('tracks'), model, (id) => select(id, 'table'), (id) => toggleMark(id), (ids) => markRange(ids),
    (track) => dotColor(model, track, overlayState.colorMode, overlayState.colourBlind),
  );
  // The picked row is the track Reject and Split act on, so a second click
  // on it picks it again rather than clearing it.
  table.keepSelectionOnClick(() => curation.active);
  renderResults();
  const plots = createPlots(plotsHost, model);
  plotsSec.addEventListener('toggle', () => { if (plotsSec.open) plots.render(true); });
  let kymo = null;
  let selectedId = null;

  /* ── export tab ─────────────────────────────────────────── */

  /** Open the Export tab, expanding the side panel first if it is collapsed. */
  function showExport() {
    if (!(openPop && openPop.pop === filePop)) togglePop(filePop, fileBtn);
  }

  /* The File menu: every file the page writes, one line each, with Save and
   * Copy. Copy is the route that always works in an app's panel, where a
   * download may be blocked or cannot be confirmed. The scope applies to the
   * four tables; nothing here says "saved" unless the host confirmed it. */
  function scopedText(file) {
    const spec = SCOPED_FILES[file];
    const tracks = scopedTracks(model, exportScope, marked);
    if (!model.exportsAvailable || (spec.unavailable && spec.unavailable())) return null;
    if (exportScope === 'marked' && !tracks.length) return null;
    return { name: scopedFileName(file, exportScope), text: modelCsvPreamble(model) + spec.build(model, tracks, exportScope) };
  }
  function curationText() { return JSON.stringify(curation.doc(curatorInput.value), null, 1) + '\n'; }
  /** Results' "Copy request": a sentence for the chat, then the edits. */
  function recomputeRequest() {
    return 'Please recompute the numbers for ' + baseName() + ' with my '
      + plural(curation.summary().n_operations, 'track edit') + ' applied.\n\n```text\nFor the assistant\n'
      + 'Save the JSON below unchanged as curation.json beside the result, then run mt_apply_curation with it and mt_export_viewer on the new bundle.\n\n'
      + curationText() + '```\n';
  }
  function groundTruthText() {
    return JSON.stringify(groundTruthDoc(model, curation.doc(curatorInput.value)), null, 1) + '\n';
  }
  /** Copy a file's text. Where the clipboard is refused, the text opens
   *  below, selected, for Cmd/Ctrl+C. */
  async function copyOut(name, text, btn, reply) {
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); ok = true; }
    } catch (err) {
      ok = false;
    }
    if (disposed) return;
    if (ok) {
      flash(btn, 'copied');
      announce(reply || name + ' copied (' + fmtBytes(text.length) + '). Paste it into a file or the chat.');
      return;
    }
    closePop();
    offerText(name, text, 'The clipboard is closed here: copy the text below', filePop.contains(btn) ? fileBtn : btn);
    announce('The clipboard is closed here, so the text of ' + name + ' is below, selected.', 'warn');
  }

  let curatorRow = null;
  let curatorAsked = false;
  function buildFileMenu(menu) {
    const scopeSel = el('select', { class: 'sel', 'aria-label': 'Tracks to include in the tables' });
    for (const scope of EXPORT_SCOPES) {
      scopeSel.appendChild(el('option', { value: scope.id, text: scope.label, title: scope.id === 'marked' ? MARK_GLOSS : null }));
    }
    scopeSel.value = exportScope;
    scopeSel.addEventListener('change', () => { exportScope = scopeSel.value; refreshExport(); });
    // Says when "Not rejected" also leaves out rejections no person confirmed.
    const scopeNote = el('p', { class: 'hint warn scope-note', hidden: true });
    menu.appendChild(el('div', { class: 'file-scope' }, [
      el('span', { class: 'field-lbl', text: 'Tables hold' }), selectWrap(scopeSel),
    ]));
    menu.appendChild(scopeNote);
    const rows = new Map();
    function fileRow(id, title, format, what, onSave, getText) {
      const save = el('button', { class: 'btn', type: 'button' }, [el('span', { class: 'txt', text: 'Save' })]);
      const copy = getText
        ? el('button', { class: 'btn', type: 'button' }, [el('span', { class: 'txt', text: 'Copy' })])
        : null;
      const meta = el('span', { class: 'xmeta' });
      const row = el('div', { class: 'xrow', 'data-export': id }, [
        el('span', { class: 'xlabel', title: what }, [el('span', { class: 'xtitle', text: title }), meta]),
        save, copy,
      ]);
      save.addEventListener('click', () => { void onSave(save); });
      if (copy) {
        copy.addEventListener('click', () => {
          const t = getText();
          if (t) void copyOut(t.name, t.text, copy);
        });
      }
      menu.appendChild(row);
      const r = { save, copy, meta, title, format };
      rows.set(id, r);
      return r;
    }
    for (const [id, spec] of Object.entries(SCOPED_FILES)) {
      fileRow(id, spec.title, 'CSV', spec.what, (btn) => exportScoped(id, btn), () => scopedText(id));
    }
    fileRow('curation', 'Curation log', '', 'Every edit in order, for this result. Open log… resumes it.',
      (btn) => exportCurationLog(btn), () => ({ name: baseName() + '_curation.json', text: curationText() }));
    fileRow('groundtruth', 'Ground truth', '', 'Verified tracks and fully reviewed frames.',
      (btn) => exportGroundTruth(btn), () => ({ name: baseName() + '_groundtruth.json', text: groundTruthText() }));
    fileRow('png', 'Current frame', 'PNG', 'The frame and its overlay as shown.', (btn) => exportPng(btn), null);
    curatorRow = el('div', { class: 'xrow file-curator', hidden: true }, [
      el('span', { class: 'field-lbl', text: 'Your name, for the log' }), curatorInput,
    ]);
    menu.insertBefore(curatorRow, rows.get('groundtruth').save.parentNode);
    menu.appendChild(el('div', { class: 'xrow file-log' }, [loadInput, loadBtn]));
    // The short panel's title row has no room for ?, so help is here too.
    const helpItem = el('button', { class: 'btn quiet', type: 'button', title: 'Help and keys (?)' }, [
      el('span', { class: 'txt', text: 'Help and keys' }),
    ]);
    helpItem.addEventListener('click', () => { closePop(); toggleHelp(true); });
    menu.appendChild(el('div', { class: 'xrow file-help' }, [helpItem]));
    // The rarely used rows wait under one "More", closed until pressed.
    const more = el('details', { class: 'file-more' }, [el('summary', { text: 'More' })]);
    for (const node of [menu.querySelector('.file-scope'), scopeNote, rows.get('curation').save.parentNode,
      curatorRow, rows.get('groundtruth').save.parentNode, menu.querySelector('.file-log')]) {
      if (node) more.appendChild(node);
    }
    menu.insertBefore(more, menu.querySelector('.file-help'));

    function setRow(r, meta, disabled, name) {
      r.meta.textContent = (r.format ? r.format + ' · ' : '') + meta;
      for (const b of [r.save, r.copy]) {
        if (!b) continue;
        b.disabled = !!disabled;
        const verb = b === r.save ? 'Save ' : 'Copy ';
        const label = verb + r.title.toLowerCase() + (disabled ? ': ' + disabled : ' (' + name + ')');
        b.title = label;
        b.setAttribute('aria-label', label);
      }
    }
    function refresh() {
      const assistantRejected = model.tracks.filter((t) => t.review && t.review.rejected).length;
      const pending = assistantRejected
        ? plural(assistantRejected, 'track') + ' the assistant rejected'
          + (assistantRejected === 1 ? ' is' : ' are') + ' out of Not rejected, unconfirmed.'
        : '';
      scopeNote.textContent = pending;
      scopeNote.hidden = !pending || exportScope !== 'non_rejected';
      scopeSel.value = exportScope;
      const tracks = scopedTracks(model, exportScope, marked);
      const blockedAll = model.exportsAvailable ? '' : (model.identityVerified === false
        ? 'this result’s identity was not verified, so nothing can be exported.'
        : 'the movie is shown on a subsampled timeline, so nothing can be exported.');
      for (const [id, spec] of Object.entries(SCOPED_FILES)) {
        const unavailable = spec.unavailable ? spec.unavailable() : '';
        const n = unavailable || blockedAll ? 0 : spec.rows(tracks, exportScope);
        setRow(rows.get(id), unavailable ? 'not available' : n + ' ' + spec.unit + (n === 1 ? '' : 's'),
          blockedAll || unavailable || (exportScope === 'marked' && !tracks.length ? 'no tracks are marked.' : ''),
          scopedFileName(id, exportScope));
      }
      const s = curation.summary();
      setRow(rows.get('curation'), plural(s.n_operations, 'edit'),
        blockedAll || (!curation.available ? curation.blockedReason : s.n_operations === 0 ? 'no edits yet.' : ''),
        baseName() + '_curation.json');
      setRow(rows.get('groundtruth'), s.n_verified + ' verified', groundTruthBlocked(s), baseName() + '_groundtruth.json');
      refreshFrame(blockedAll);
    }
    function refreshFrame(blockedAll) {
      const blocked = blockedAll === undefined ? (model.exportsAvailable ? '' : 'nothing can be exported.') : blockedAll;
      setRow(rows.get('png'), 'frame ' + player.frame + (displayAdjusted() ? ', recorded contrast' : ''), blocked, pngName());
    }
    return { refresh, refreshFrame, say: (text, tone) => announce(text, tone) };
  }

  function refreshExport() {
    if (exportUi) exportUi.refresh();
  }

  exportUi = buildFileMenu(filePop);
  refreshExport();

  // The theme the canvases were last drawn in, so a data-theme change that
  // does not change light or dark (light to auto under a light system)
  // redraws nothing.
  let drawnDark = currentThemeIsDark();
  function redrawThemeSurfaces() {
    drawnDark = currentThemeIsDark();
    resetTheme();
    resetCurationTheme();
    stage.refreshTheme();
    stage.renderLegend();
    plots.render(true);
    if (kymo) kymo.render();
  }

  // A page written with data-theme="auto" follows the operating system. CSS
  // updates automatically; canvas pixels do not, so redraw them and keep the
  // toggle's accessible label in sync. The listener is instance-owned because
  // the MCP host remounts viewers in place.
  const themeMedia = window.matchMedia
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null;
  const onSystemThemeChange = () => {
    if (document.documentElement.getAttribute('data-theme') !== 'auto') return;
    refreshThemeLabel();
    redrawThemeSurfaces();
  };
  if (themeMedia && themeMedia.addEventListener) {
    themeMedia.addEventListener('change', onSystemThemeChange);
  }
  // A host page can set data-theme itself, as the gallery, regions and
  // kymograph pages expect. The toggle's label and the canvases follow it the
  // same way they follow the toggle.
  const themeObserver = typeof MutationObserver === 'function'
    ? new MutationObserver(() => {
      refreshThemeLabel();
      if (currentThemeIsDark() !== drawnDark) redrawThemeSurfaces();
    })
    : null;
  themeObserver?.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function select(id, origin) {
    if (nudge && nudge.trackId !== id) commitNudge();
    const track = id === null || id === undefined ? null : model.trackById.get(id) || null;
    const previousId = selectedId;
    selectedId = track ? track.id : null;
    if (mergeFrom !== null && selectedId !== previousId) {
      if (!track) cancelMerge();
      else {
        joinCandidate = selectedId === mergeFrom ? joinCandidateFor(track) : null;
        stage.overlay.state.suggestId = joinCandidate ? joinCandidate.id : null;
      }
    }
    // Selecting another track ends a trace: the next click would otherwise
    // add a point to a track the curator is no longer looking at.
    if (placing && tracing && traceId !== null && selectedId !== traceId) disarmPlacement();
    stage.overlay.state.selectedId = selectedId;
    if (track && drawing && drawing.pickedId) drawing.pick(null);
    stage.invalidate();
    table.setSelected(selectedId);
    // A row selects its track. If the track is absent from the displayed frame, jump to
    // its first frame.
    if (track && origin === 'table' && track.n) {
      const at = player.frame;
      if (at < track.frames[0] || at > track.frames[track.n - 1]) seekTo(track.frames[0]);
      trackIntoView(track);
    }

    const canvas = renderTrackPanel(panes.get('track'), model, track, { seek: seekTo });
    kymo = canvas ? createKymograph(canvas, model, (f) => { player.pause(); player.seek(f); }) : null;
    if (kymo) {
      kymo.setTrack(track);
      kymo.setFrame(player.frame);
    }
    // While curating, a canvas click must not move focus or switch tabs: the
    // curator is working on the movie with the keyboard, and yanking focus to
    // the side panel between every edit makes the shortcuts feel broken.
    // The Track tab names the picked track and is there only while one is.
    const trackTab = tabButtons.get('track');
    trackTab.querySelector('span').textContent = track ? 'Track ' + track.id : 'Track';
    trackTab.hidden = !track;
    if (!track && activeTab === 'track') selectTab('tracks');
    // A pick on the movie shows the track's tab only when the drawer is open:
    // the image keeps its room, and focus stays on the movie.
    if (track && origin === 'canvas' && !curation.active && drawerIsOpen() && activeTab !== 'track') selectTab('track');
    refreshEditing();
    refreshMarkButton();
    refreshReview();
  }

  function seekTo(frame) {
    player.pause();
    player.seek(frame);
  }

  /** `[` and `]`: the selected track's first and last frame. */
  function seekTrackEdge(last) {
    const t = selectedId === null ? null : model.trackById.get(selectedId);
    if (!t || !t.n) return false;
    seekTo(last ? t.frames[t.n - 1] : t.frames[0]);
    return true;
  }

  // Live editing (no Curate mode), once the table and panels exist.
  if (curation.available) {
    curation.active = true;
    stage.edit.enabled = true;
    app.classList.add('curating');
  }
  select(null, 'init');
  stage.renderLegend();
  refreshThemeLabel();

  /* ── export ─────────────────────────────────────────────── */

  /** The frame as it is drawn. The movie's name leads, as it does for every
   *  other export, so a folder of frames from several movies says which movie
   *  each came from; `_marked` follows when Only marked is hiding tracks, so
   *  the picture's name says it does not show them all. */
  function pngName() {
    return baseName() + '_frame' + String(player.frame).padStart(4, '0')
      + (onlyMarked ? '_marked' : '') + '.png';
  }

  function exportPng(btn) {
    const button = btn;
    if (!model.exportsAvailable) return;
    const canvas = stage.snapshot();
    const name = pngName();
    const report = (sentence, saved) => announceExport('Frame ' + player.frame + ' as PNG.',
      { saved, sentence });
    if (!canvas.toBlob) { flash(button, 'blocked'); report(' This viewer cannot save images here.', false); return; }
    canvas.toBlob((blob) => {
      if (disposed) return;
      if (!blob) { flash(button, 'blocked'); report(' The image could not be encoded.', false); return; }
      // A PNG has no copy-out fallback — bytes are not text — so an embedded
      // viewer can only be honest that it does not know the image arrived.
      const outcome = downloadBlob(blob, name, deferDownloadRevoke);
      if (outcome === 'blocked') {
        flash(button, 'blocked');
        report(' This viewer cannot download files here; take a screenshot instead.', false);
      } else if (outcome === 'unverified') {
        flash(button, 'unconfirmed');
        report(' A download of ' + name + ' was attempted, but an embedded viewer cannot confirm it arrived.', false);
      } else {
        report(' Downloaded ' + name + '.', true);
      }
    }, 'image/png');
  }

  const flashStates = new WeakMap();

  function flash(btn, text) {
    if (disposed) return;
    const span = btn.querySelector('.txt');
    if (!span) return;
    const previous = flashStates.get(btn);
    if (previous) cancelLater(previous.timer);
    const original = previous ? previous.original : span.textContent;
    span.textContent = text;
    const state = { original, timer: null };
    state.timer = later(() => {
      if (!disposed && flashStates.get(btn) === state) span.textContent = original;
      if (flashStates.get(btn) === state) flashStates.delete(btn);
    }, 1600);
    flashStates.set(btn, state);
  }

  /* ── keyboard ───────────────────────────────────────────── */

  // Controls that swallow a keystroke because the user is entering text into
  // them. A range slider is NOT one: it takes no text, and treating it as one
  // meant that after dragging the frame scrubber — which a curator does
  // constantly — every single-letter shortcut silently stopped working until
  // you clicked somewhere else.
  const TEXT_INPUT_TYPES = new Set([
    'text', 'search', 'email', 'number', 'password', 'url', 'tel', 'date',
    'datetime-local', 'month', 'time', 'week',
  ]);

  function typingTarget(ev) {
    const t = ev.target;
    if (!t || !t.tagName) return false;
    if (t.isContentEditable === true) return true;
    const tag = t.tagName.toLowerCase();
    if (tag === 'textarea' || tag === 'select') return true;
    if (tag !== 'input') return false;
    return TEXT_INPUT_TYPES.has(String(t.type || 'text').toLowerCase());
  }

  // Keys a focused track row passes on to the viewer: they act on the selected
  // track, which is the row's own subject, rather than driving the movie.
  const ROW_PASS_KEYS = new Set(['Escape', '[', ']', 'ArrowLeft', 'ArrowRight', ',', '.']);

  const NAV_KEYS = new Set([
    'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown',
  ]);
  const ARROW_KEYS = new Set(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown']);

  /**
   * Check whether the focused control uses the key. Controls use Space and Enter for
   * activation. Arrows and Home/End belong to inputs that navigate with them. Keep viewer
   * shortcuts available for keys the focused control does not use.
   */
  function controlOwnsKey(ev) {
    const t = ev.target;
    if (!t || typeof t.closest !== 'function') return false;
    const control = t.closest(
      'button, a, input, select, textarea, [role="tab"], [role="columnheader"][tabindex]'
    );
    if (!control) return false;
    if (ev.key === ' ' || ev.key === 'Enter') return true;
    if (control === scrub && ev.shiftKey && (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight')) return false;
    return NAV_KEYS.has(ev.key) && control.matches('input, select, textarea');
  }

  // Named, not inline: this is a document-level listener, and the MCP App
  // re-mounts on every tool result. An anonymous handler could never be
  // removed, so N updates would mean N handlers stepping N stale players.
  function onKeyDown(ev) {
    // A key another part of the page already used (the drawing tools) is theirs.
    if (ev.defaultPrevented) return;
    const typing = typingTarget(ev);
    const tableRow = ev.target && typeof ev.target.closest === 'function'
      ? ev.target.closest('[role="row"][tabindex]')
      : null;
    const arrow = ARROW_KEYS.has(ev.key);

    // A pending nudge ends at the first key that does not continue it.
    const modifierOnly = ev.key === 'Alt' || ev.key === 'Shift' || ev.key === 'Meta' || ev.key === 'Control';
    if (nudge && !modifierOnly && !(ev.altKey && arrow)) commitNudge();

    // Armed placement takes Enter unless the focused control owns it: Enter
    // on Undo undoes, and Enter on the pressed New track button ends the trace
    // (docs/CURATION.md, "Press Esc, t or New track to stop"). Left and Right
    // always step frames.
    const keyOwned = tableRow || controlOwnsKey(ev);
    if (curation.active && placing && !keyOwned && !typing && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
      // Left and Right step frames, always; the crosshair follows the pointer.
      if (ev.key === 'Enter') {
        ev.preventDefault();
        placeAtCrosshair();
        return;
      }
    }
    if (curation.active && !typing && arrow && ev.altKey && !ev.metaKey && !ev.ctrlKey) {
      ev.preventDefault();
      nudgePoint(ev.key, ev.shiftKey ? 5 : 1);
      return;
    }

    // Handle undo and redo on the viewer before delegating to focused controls.
    // Text fields retain their native editing history.
    if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && (ev.key === 'z' || ev.key === 'Z')) {
      if (typing || !curation.active) return;
      ev.preventDefault();
      if (ev.shiftKey) doRedo(); else doUndo();
      return;
    }
    // Native controls own their keyboard contract. In particular, Space must
    // activate a focused button and arrows must navigate the ARIA tablist,
    // rather than toggling playback or stepping the movie behind the control.
    // Only the keys a control actually uses are its own; see `controlOwnsKey`.
    // A track row is the natural keyboard selection surface, and the live
    // instructions tell its user to press r/v/s/m there. Its own Enter, Space
    // and arrows remain owned by the grid and are stopped below, before the
    // global movie shortcuts.
    if (!tableRow && controlOwnsKey(ev)) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;

    if (curation.active && !typing) {
      switch (ev.key) {
        case 'x':
        case 'X':
          ev.preventDefault(); doReject(); return;
        case 'v':
        case 'V':
          ev.preventDefault(); doVerify(); return;
        case 's':
        case 'S':
          ev.preventDefault(); doSplit(); return;
        case 'j':
        case 'J':
          ev.preventDefault(); doMerge(); return;
        case 'a':
        case 'A':
          ev.preventDefault(); toggleAdd(); return;
        case 'Delete':
        case 'Backspace':
          ev.preventDefault(); doDeletePoint(); return;
        // c is Copy for chat (tools.js takes it first); the assistant's
        // edits are settled with y (confirm) and d (decline).
        case 'y':
        case 'Y':
          ev.preventDefault(); doConfirm(); return;
        case 'd':
        case 'D':
          ev.preventDefault(); doDecline(); return;
        case 'n':
        case 'N':
          ev.preventDefault(); stepReview(ev.shiftKey ? -1 : 1); return;
        case '?':
          ev.preventDefault(); toggleHelp(); return;
        default:
          break;
      }
    }

    // The row/grid handlers own Enter, Space, and arrows. Once the curation
    // letters above have had their chance, do not also drive the movie. Escape
    // is not the grid's: it must still clear the selection from a focused row.
    if (tableRow && !ROW_PASS_KEYS.has(ev.key)) return;

    switch (ev.key) {
      case ' ':
        if (typing) return;
        ev.preventDefault();
        player.toggle();
        break;
      case 'ArrowLeft':
      case ',':
      case '<':
        if (typing) return;
        ev.preventDefault();
        // < and > step one frame, as in Fiji, though Shift types them.
        player.step(ev.shiftKey && ev.key !== '<' ? -10 : -1);
        break;
      case 'ArrowRight':
      case '.':
      case '>':
        if (typing) return;
        ev.preventDefault();
        player.step(ev.shiftKey && ev.key !== '>' ? 10 : 1);
        break;
      case 'Home':
        if (typing) return;
        ev.preventDefault();
        player.seek(0);
        break;
      case 'End':
        if (typing) return;
        ev.preventDefault();
        player.seek(model.nFrames - 1);
        break;
      case 'Escape':
        // Escape unwinds one layer at a time: the help panel, then a pending
        // discard, then a pending merge, then the selection. Collapsing them at
        // once would make a half-finished merge vanish without the curator
        // noticing. The pending discard is unwound before the rest deliberately —
        // it is the one armed state whose confirmation destroys work, so Escape
        // must reach it while the curator is still thinking about it.
        if (openPop) { ev.preventDefault(); const b = openPop.btn; closePop(); b.focus({ preventScroll: true }); break; }
        if (closeHelp()) { ev.preventDefault(); break; }
        if (loadArmed) {
          ev.preventDefault();
          disarmLoad();
          announce('Kept this session’s edits. Nothing was opened.');
          break;
        }
        if (placing) {
          ev.preventDefault();
          const message = tracing ? endTraceMessage() : 'Point placement cancelled.';
          disarmPlacement();
          announce(message);
          break;
        }
        if (mergeFrom !== null) {
          ev.preventDefault();
          cancelMerge();
          announce('Join cancelled.');
          break;
        }
        if (selectedId !== null) { ev.preventDefault(); select(null, 'key'); }
        break;
      case '[':
      case ']':
        if (typing) return;
        if (seekTrackEdge(ev.key === ']')) ev.preventDefault();
        break;
      case '?':
        if (typing) return;
        ev.preventDefault();
        toggleHelp();
        break;
      case 'f':
      case 'F':
        if (typing) return;
        stage.fit();
        break;
      case '+':
      case '=':
        if (typing) return;
        stage.zoom(1.35);
        break;
      case '-':
      case '_':
        if (typing) return;
        stage.zoom(1 / 1.35);
        break;
      default:
        break;
    }
  }
  document.addEventListener('keydown', onKeyDown);

  /** Releasing Alt ends a run of nudges, which records it as one move. */
  function onKeyUp(ev) {
    if (ev.key === 'Alt' && nudge) commitNudge();
  }
  document.addEventListener('keyup', onKeyUp);

  /** Native standalone navigation guard. Browsers intentionally choose their
   * own wording, but `preventDefault` + `returnValue` is the interoperable way
   * to request it. The host seam below handles in-place bundle replacement,
   * which never fires `beforeunload`. */
  function onBeforeUnload(ev) {
    if (!curationDirty && !drawing.hasUnsavedMarks) return;
    ev.preventDefault();
    ev.returnValue = '';
    return '';
  }
  window.addEventListener('beforeunload', onBeforeUnload);

  /* ── responsive re-layout ───────────────────────────────── */

  const ro = new ResizeObserver(() => {
    // The Tracks table mounts only the rows that fit and counts the columns
    // that do not, so a taller or narrower pane needs both recomputed.
    if (activeTab === 'tracks') table.refresh();
    if (activeTab === 'summary' && plotsSec.open) plots.render(true);
    if (activeTab === 'track' && kymo) kymo.render();
  });
  ro.observe(side);

  /* ── movie decode ───────────────────────────────────────── */

  onFrame(player.frame);

  let marksLoadError = null;
  if (bundle.marks !== undefined) {
    const loaded = drawing.load(JSON.stringify(bundle.marks), true);
    if (!loaded.ok) {
      marksLoadError = loaded.message;
      announce(loaded.message);
    } else {
      drawing.recordSave(drawing.serialize());
      const mark = drawing.openingMark();
      if (mark) {
        drawing.show(mark.id);
        const absent = mark.frame !== null && timelineFrameAtSource(model, mark.frame) < 0;
        const plane = drawing.planeMessage(mark);
        announce('Imported ' + drawing.marks.map((mark) => mark.id).join(', ') +
          (plane ? ' · ' + plane : absent ? ' · frame ' + mark.frame + ' is outside this view' : ''));
      } else {
        announce('Opened an empty marks file.');
      }
    }
  }

  if (model.movie) {
    stage.setMessage('Decoding movie…', 0);
    decodeSheets(model.movie, (done, total) => {
      if (!stage.disposed) stage.setMessage('Decoding movie… ' + done + '/' + total, done / total);
    }, () => !stage.disposed).then((bitmaps) => {
      // setBitmaps closes them itself if the viewer was torn down mid-decode.
      stage.setBitmaps(bitmaps);
      if (stage.disposed) return;
      stage.setMessage(null);
      stage.fit();
    }).catch((err) => {
      if (stage.disposed) return;
      // The movie is optional: keep the tracks usable and say what broke.
      const detail = err instanceof ViewerError && err.detail ? ' ' + err.detail : '';
      stage.setMessage('Movie could not be decoded — showing tracks only. ' +
        String(err && err.message ? err.message : err) + detail);
    });
  } else {
    stage.setMessage(model.tracks.length
      ? 'No movie imagery in this bundle — showing tracks only.'
      : 'This bundle has neither movie imagery nor tracks.', undefined, model.tracks.length > 0);
    stage.fit();
  }

  /**
   * Release everything this instance owns: the document-level key handler, both
   * ResizeObservers, the playback loop and the decoded movie frames. The host
   * calls this between bundle swaps; without it a long MCP App session would
   * accumulate one keyboard handler and one movie's worth of GPU memory per
   * tool result. Safe to call twice.
   */
  function destroy() {
    if (disposed) return;
    disposed = true;
    for (const abort of [...pendingHostSaves]) abort();
    pendingHostSaves.clear();
    cancelPendingFileReads();
    for (const timer of ownedTimers) clearTimeout(timer);
    ownedTimers.clear();
    for (const url of downloadUrls) URL.revokeObjectURL(url);
    downloadUrls.clear();
    document.removeEventListener('keydown', onKeyDown);
    document.removeEventListener('keyup', onKeyUp);
    nudge = null;
    document.removeEventListener('pointerdown', onDocPointerDown, true);
    window.removeEventListener('beforeunload', onBeforeUnload);
    compactTransport?.removeEventListener?.('change', refreshCounterWidth);
    if (shortPanel && shortPanel.removeEventListener) shortPanel.removeEventListener('change', placePickBox);
    if (themeMedia && themeMedia.removeEventListener) {
      themeMedia.removeEventListener('change', onSystemThemeChange);
    }
    themeObserver?.disconnect();
    ro.disconnect();
    player.pause();
    drawing.destroy();
    stage.destroy();
  }

  /** A complete recovery payload for the host seam and diagnostic callers. It
   * is text, not a live object, so nobody outside this instance can mutate the
   * log behind the curation store's replay and validation boundary. */
  function serializeCuration() {
    if (!curation.available) return null;
    return JSON.stringify(curation.doc(curatorInput.value), null, 1) + '\n';
  }

  function curationState() {
    return {
      dirty: curationDirty,
      nOperations: curation.summary().n_operations,
      resultId: model.resultId || null,
      text: curationDirty ? serializeCuration() : null,
    };
  }

  /** Restore a serialized session during a same-result host refresh. Restored
   * host state remains dirty unless the caller explicitly says it came from a
   * durable file; an in-memory handoff is preservation, not a save. */
  function restoreCuration(value, restoreOptions) {
    let doc = value;
    if (typeof value === 'string') {
      assertSafeJsonText(value, 'Curation log');
      doc = JSON.parse(value);
    }
    const result = curation.loadDoc(doc);
    if (!result.ok) throw new ViewerError('Cannot restore curation: ' + result.reason);
    curatorInput.value = result.curator || '';
    if (restoreOptions && restoreOptions.saved) markCurationSaved();
    else refreshCurationDirty();
    return result;
  }

  return {
    root: app,
    model,
    player,
    stage,
    select,
    destroy,
    serializeCuration,
    curationState,
    restoreCuration,
    markCurationSaved,
    get nMarks() { return drawing.marks.length; },
    get hasUnsavedMarks() { return drawing.hasUnsavedMarks; },
    get readingMarksFile() { return readingMarksFile; },
    get savedMarksDocument() { return drawing.savedMarksDocument; },
    marksLoadError,
    sameMovie(next) {
      const name = model.source.filename || '';
      const checksum = sourceMovieChecksum(model.source);
      const sameResult = model.resultId && model.resultId === next.resultId;
      return Boolean(name || checksum || sameResult) && name === (next.source.filename || '') && model.width === next.width &&
        model.height === next.height && model.sourceMovieFrames === next.sourceMovieFrames &&
        (!checksum || checksum === sourceMovieChecksum(next.source));
    },
    announce,
    serializeMarks: () => drawing.serialize(),
    loadMarks: (text) => drawing.load(text),
    restoreMarks(text, saved) {
      const loaded = drawing.load(text, true, false, true);
      if (loaded.ok) drawing.recordSave(saved);
      return loaded;
    },
    hasUnsavedCuration() { return curationDirty; },
    get curationDirty() { return curationDirty; },
  };
}

/* ── error surface ────────────────────────────────────────── */

export function showFatal(err, host) {
  const isViewerError = err instanceof ViewerError;
  const box = el('div', { class: 'fatal', role: 'alert', tabIndex: -1 }, [
    el('h2', { text: isViewerError ? 'This viewer cannot render the bundle' : 'The viewer hit an unexpected error' }),
    el('p', { text: String(err && err.message ? err.message : err) }),
    isViewerError && err.detail ? el('pre', { text: err.detail }) : null,
    !isViewerError && err && err.stack ? el('pre', { text: String(err.stack).split('\n').slice(0, 6).join('\n') }) : null,
  ]);
  clear(host);
  host.appendChild(box);
  box.focus({ preventScroll: true });
}

/** Neutral "nothing to show yet" state for the host-driven page, before any
 *  tracking result has arrived. Deliberately quiet: this is the resting state
 *  of the MCP App, not a problem to be reported. */
export function showIdle(host) {
  const box = el('div', { class: 'idle' }, [
    el('h2', { text: 'No tracking result loaded yet' }),
    el('p', { text: 'Run a tracking analysis and open the result here, and the movie will play with its tracks overlaid.' }),
  ]);
  clear(host);
  host.appendChild(box);
}

/* ── bootstrap ────────────────────────────────────────────── */

export async function boot() {
  const host = document.getElementById('mtrack-root') || document.body;
  let raw;
  const node = document.getElementById('mtrack-bundle');
  if (!node) {
    // Not an error. A standalone artifact always carries its bundle inline, so
    // reaching here means we are the host-driven MCP App page, which is served
    // as a ui:// resource before any tracking result exists. The bridge will
    // call window.mtrackViewer.mount() when a tool result arrives. Showing a
    // red failure box for the normal initial state would tell the user
    // something is broken when nothing is.
    showIdle(host);
    return;
  }
  let parsed;
  try {
    parsed = parseBundleJson(node.textContent || 'null');
    raw = parsed.bundle;
  } catch (err) {
    showFatal(err, host);
    return;
  }
  try {
    const identity = await verifyStandaloneBundle(raw, parsed.numberSources);
    const titleNode = document.querySelector('meta[name="mtrack-title"]');
    const title = titleNode ? titleNode.getAttribute('content') : null;
    const options = { identityVerified: identity.verified };
    // Standalone artifacts expose the same imperative seam as the MCP App.
    // Let that seam own this instance too: otherwise update()/destroy() cannot
    // release boot's observers, document listeners or decoded movie frames,
    // and a later host-driven mount silently stacks a second live renderer on
    // the same root. The seam is installed before this awaited verification
    // resumes; keep the local fallback for direct test harnesses.
    if (window.mtrackViewer?.mount) {
      window.mtrackViewer.mount(host, raw, title, options);
    } else {
      mount(raw, host, title, options);
    }
  } catch (err) {
    showFatal(err, host);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => { void boot(); });
} else {
  void boot();
}

/* ── host integration seam ────────────────────────────────────
 *
 * The standalone HTML artifact boots itself from the inlined bundle above.
 * The Claude Science MCP App cannot do that: its page is served as a `ui://`
 * resource before any tracking result exists, and bundles arrive later as
 * tool results. So it needs an imperative entry point, and `connector/app/
 * bridge.ts` polls for exactly this global before pushing anything into it.
 *
 * Keep the two paths sharing one implementation — `update` is `mount` against
 * the remembered host. A second renderer for the in-app surface is how the
 * two views would silently drift apart.
 */
function bundleResultId(bundle) {
  if (!bundle || typeof bundle !== 'object' || Array.isArray(bundle)) return null;
  const result = bundle.result && typeof bundle.result === 'object' ? bundle.result : bundle;
  return typeof result.result_id === 'string' && result.result_id ? result.result_id : null;
}

if (typeof window !== 'undefined') {
  let hostEl = null;
  let instance = null;
  let mountedMarks = null;
  let mountRevision = 0;
  let statusEl = null;
  let curationBlockStatus = false;

  /** Tear down the live instance, if any, before the host replaces it. */
  function release() {
    if (!instance) return;
    try {
      instance.destroy();
    } catch (err) {
      // A teardown failure must never block the next mount.
    }
    instance = null;
    mountedMarks = null;
  }

  function resolveHost(rootEl) {
    return rootEl || hostEl || document.getElementById('mtrack-root') || document.body;
  }

  /** Inside the live viewer the status is the app grid's last row, below the
   *  transport, so it takes its own space instead of floating over controls.
   *  With no viewer mounted (idle, fatal) it falls back to the host. The element
   *  is held here, not built by `mount`, so a re-mount re-attaches the same
   *  status rather than erasing it. */
  function reattachStatus(host) {
    if (!statusEl) return;
    const app = instance && instance.root && instance.root.isConnected ? instance.root : null;
    // In the live viewer, the status line's own slot; else the host.
    const target = (app && app.querySelector('[data-mt-host-status]')) || app || host;
    if (target) target.appendChild(statusEl);
    if (target) statusEl.title = statusEl.textContent;
  }

  function currentCurationState() {
    if (!instance || typeof instance.curationState !== 'function') {
      return { dirty: false, nOperations: 0, resultId: null, text: null };
    }
    return instance.curationState();
  }

  // A host update replaces the entire app subtree without navigating. If the
  // keyboard focus was inside that subtree, removing it otherwise drops focus
  // onto <body> and a screen-reader user has no idea where the refreshed result
  // went. Record only stable, data-independent attributes and restore the same
  // control in the replacement; fall back to its selected tab when a control
  // legitimately disappeared.
  function accessibleText(node) {
    return (node.getAttribute('aria-label') || node.textContent || '').trim();
  }

  function focusBookmark(root) {
    const active = document.activeElement;
    if (!(active instanceof HTMLElement) || !root?.contains(active)) return null;
    return {
      id: active.id || null,
      ariaLabel: active.getAttribute('aria-label'),
      // Controls named by their visible words (the theme button, the display
      // toggles) have no aria-label, so the name is kept as read.
      name: accessibleText(active),
      dataId: active.getAttribute('data-id'),
      role: active.getAttribute('role'),
      tag: active.tagName,
    };
  }

  function restoreFocus(root, bookmark) {
    if (!root || !bookmark) return;
    const candidates = [...root.querySelectorAll(
      'button, input, select, textarea, [tabindex], [role="tab"], [role="row"]',
    )].filter((node) => node instanceof HTMLElement && !node.disabled && !node.hidden);
    let target = bookmark.id
      ? candidates.find((node) => node.id === bookmark.id)
      : null;
    if (!target && bookmark.ariaLabel) {
      target = candidates.find(
        (node) => node.getAttribute('aria-label') === bookmark.ariaLabel,
      );
    }
    if (!target && bookmark.name) {
      target = candidates.find(
        (node) => node.tagName === bookmark.tag && accessibleText(node) === bookmark.name,
      );
    }
    if (!target && bookmark.dataId !== null) {
      target = candidates.find((node) =>
        node.getAttribute('data-id') === bookmark.dataId &&
        node.getAttribute('role') === bookmark.role,
      );
    }
    if (!target) {
      target = candidates.find((node) =>
        node.tagName === bookmark.tag && node.getAttribute('role') === bookmark.role,
      );
    }
    target ||= root.querySelector('[role="tab"][aria-selected="true"], .stage');
    target?.focus({ preventScroll: true });
  }

  /** An in-place host update does not navigate and therefore never reaches the
   * browser's beforeunload guard. Preserve dirty state automatically when the
   * same verified result is being refreshed. A different result can only
   * replace it after an explicit discard or a user confirmation. Sandboxed MCP
   * Apps do not reliably support modal dialogs, so their safe default is to keep
   * the current viewer mounted and expose the recovery payload to the host. */
  function replacementDecision(bundle, options, carryMarks) {
    const state = currentCurationState();
    const incomingId = bundleResultId(bundle);
    const carry = state.resultId && state.resultId === incomingId ? state.text : null;
    const losesMarks = !carryMarks && instance?.hasUnsavedMarks === true;
    const losesCuration = state.dirty && !carry;
    if (!losesCuration && !losesMarks) return { proceed: true, carry, state };
    if (options && options.discardUnsavedCuration === true) {
      return { proceed: true, carry, state };
    }

    let confirmed = false;
    const mayPrompt = (options && options.confirmDiscardUnsavedCuration === true) ||
      window.self === window.top;
    if (mayPrompt && typeof window.confirm === 'function') {
      try {
        confirmed = window.confirm(
          (losesCuration ? 'This tracking result has ' + state.nOperations +
            ' unsaved curation operation(s). Replace it and discard those edits' +
            (losesMarks ? ' and unsaved mark changes' : '') + '?' :
            'Replace this movie and discard unsaved mark changes?')
        );
      } catch (err) {
        confirmed = false;
      }
    }
    return { proceed: confirmed, carry, state };
  }

  function reportBlockedReplacement(state, issue, losesMarks) {
    const message = issue
      ? 'Replacement not loaded; the existing review was kept. ' + issue
      : state.dirty ? 'Update paused: ' + state.nOperations +
        ' unsaved curation operation(s). Save the curation log before replacing this result.' +
        (losesMarks ? ' Save your marks before replacing this movie.' : '')
      : 'Update paused: Save your marks before replacing this movie.';
    if (!statusEl) statusEl = el('div', { class: 'host-status', role: 'status' });
    statusEl.textContent = message;
    curationBlockStatus = true;
    reattachStatus(resolveHost(null));
    // A host that has its own confirmation surface can read the exact recovery
    // text from this event or from mtrackViewer.serializeCuration(), then retry
    // with discardUnsavedCuration only after the user decides.
    try {
      window.dispatchEvent(new CustomEvent('mtrack:unsaved-curation', { detail: state }));
    } catch (err) {
      // The global methods remain the recovery seam if CustomEvent is absent.
    }
  }

  window.mtrackViewer = {
    /** Render `bundle` into `rootEl`. Idempotent: the previous instance is
     *  released and the host cleared, so calling it twice on the same element
     *  re-renders rather than appending a second copy — and does not leave the
     *  old instance's listeners, observers or decoded frames behind. */
    mount(rootEl, bundle, title, options) {
      const targetHost = resolveHost(rootEl);
      const previous = instance;
      if (previous?.readingMarksFile) {
        reportBlockedReplacement(currentCurationState(), 'Wait for the marks file to finish opening, then try again.');
        return hostEl || targetHost;
      }
      const nMarks = previous?.nMarks || 0;
      let incomingMarks = null;
      if (bundle?.marks !== undefined) {
        try {
          // validateMarks gives equal documents the same key order.
          incomingMarks = JSON.stringify(validateMarks(bundle.marks));
        } catch (err) {
          if (previous) {
            reportBlockedReplacement(currentCurationState(), String(err.message || err));
            return hostEl || targetHost;
          }
        }
      }
      const replaceMarks = incomingMarks !== null && incomingMarks !== mountedMarks;
      let model;
      let carryMarks = null;
      if (previous && !replaceMarks && bundle != null &&
          (nMarks || previous.hasUnsavedMarks || previous.savedMarksDocument !== null)) {
        try {
          model = viewerModel(bundle, options);
          // An empty dirty list is a deletion to save against the old result.
          if (previous.sameMovie(model) &&
              (nMarks || previous.model.resultId === model.resultId)) {
            carryMarks = previous.serializeMarks();
          }
        } catch (err) {
          reportBlockedReplacement(currentCurationState(), String(err.message || err));
          throw err;
        }
      }
      const decision = replacementDecision(bundle, options, carryMarks);
      if (!decision.proceed) {
        reportBlockedReplacement(decision.state, null, !carryMarks && previous?.hasUnsavedMarks);
        return hostEl || targetHost;
      }
      if (curationBlockStatus) {
        if (statusEl && statusEl.parentNode) statusEl.parentNode.removeChild(statusEl);
        statusEl = null;
        curationBlockStatus = false;
      }
      hostEl = targetHost;
      const bookmark = instance ? focusBookmark(instance.root) : null;
      // A null bundle is how the host says "prepare yourself, data is coming" —
      // the bridge pre-mounts at startup so the runtime is live before any tool
      // result arrives. That is the resting state, not a failure, so render the
      // idle panel rather than throwing an error the host would surface as a
      // warning banner over an otherwise healthy page.
      if (bundle == null) {
        release();
        showIdle(hostEl);
        reattachStatus(hostEl);
        mountRevision++;
        return hostEl;
      }
      let next = null;
      // Keep the existing review until a replacement marks file has loaded.
      const keepPrevious = decision.state.dirty || previous?.hasUnsavedMarks || carryMarks !== null || replaceMarks;
      if (!keepPrevious) release();
      try {
        next = mount(bundle, hostEl, title || null, options, model);
        if (previous && replaceMarks && next.marksLoadError) throw new ViewerError(next.marksLoadError);
        if (decision.carry) next.restoreCuration(decision.carry);
        if (carryMarks) {
          const sameResult = previous.model.resultId === next.model.resultId;
          const loaded = next.restoreMarks(carryMarks, sameResult ? previous.savedMarksDocument : null);
          if (!loaded.ok) throw new ViewerError(loaded.message);
        } else if (nMarks && !replaceMarks) {
          next.announce(nMarks + (nMarks === 1 ? ' mark belonged to the previous movie and was removed.' :
            ' marks belonged to the previous movie and were removed.'));
        }
      } catch (err) {
        if (next) {
          try { next.destroy(); } catch (destroyError) { /* best-effort cleanup */ }
        }
        if (keepPrevious && previous) {
          clear(hostEl);
          hostEl.appendChild(previous.root);
          instance = previous;
          restoreFocus(previous.root, bookmark);
          reportBlockedReplacement(
            decision.state,
            String(err && err.message ? err.message : err),
          );
        } else {
          showFatal(err, hostEl);
        }
        throw err;
      }
      if (keepPrevious && previous) {
        try { previous.destroy(); } catch (err) { /* replacement is already live */ }
      }
      instance = next;
      mountedMarks = next.marksLoadError ? null : incomingMarks ?? (carryMarks ? mountedMarks : null);
      mountRevision++;
      restoreFocus(next?.root, bookmark);
      reattachStatus(hostEl);
      return hostEl;
    },

    /** Swap the whole mtrack.viewer.v1 object, including different movie
     *  imagery, with no page reload. Falls back to the last mounted host, or
     *  the default root, so the bridge can call update() without tracking
     *  where the viewer was put. */
    update(bundle, title, options) {
      return window.mtrackViewer.mount(resolveHost(null), bundle, title, options);
    },

    // The bridge uses this to distinguish a refused update from a new mount
    // of the same tracking result with a different marks file.
    get mountRevision() { return mountRevision; },

    /** Dirty state and an immutable recovery payload for the bridge. These are
     * intentionally callable before deciding whether to replace the viewer. */
    hasUnsavedCuration() {
      return currentCurationState().dirty;
    },

    serializeCuration() {
      return instance && typeof instance.serializeCuration === 'function'
        ? instance.serializeCuration()
        : null;
    },

    curationState() {
      return currentCurationState();
    },

    /** The marks drawn on the image as mtrack.marks.v1 text, and marks
     *  pasted back (a document or copied mark text): {ok, message}. */
    serializeMarks() {
      return instance && typeof instance.serializeMarks === 'function' ? instance.serializeMarks() : null;
    },
    loadMarks(text) {
      return instance && typeof instance.loadMarks === 'function'
        ? instance.loadMarks(text) : { ok: false, message: 'No viewer is mounted.' };
    },

    markCurationSaved() {
      if (instance && typeof instance.markCurationSaved === 'function') {
        instance.markCurationSaved();
      }
    },

    /** Bridge status line — chunked transfer progress, integrity checks and so
     *  on. Kept outside the mounted tree so a re-mount does not erase it. */
    setStatus(text) {
      curationBlockStatus = false;
      const message = text === null || text === undefined ? '' : String(text);
      if (!message) {
        if (statusEl && statusEl.parentNode) statusEl.parentNode.removeChild(statusEl);
        statusEl = null;
        return;
      }
      if (!statusEl) statusEl = el('div', { class: 'host-status', role: 'status' });
      statusEl.textContent = message;
      reattachStatus(resolveHost(null));
    },

    /** Release everything and leave the host empty. */
    destroy(options) {
      const decision = replacementDecision(null, options);
      if (!decision.proceed) {
        reportBlockedReplacement(decision.state, null, instance?.hasUnsavedMarks);
        return false;
      }
      release();
      if (statusEl && statusEl.parentNode) statusEl.parentNode.removeChild(statusEl);
      statusEl = null;
      curationBlockStatus = false;
      if (hostEl) clear(hostEl);
      return true;
    },
  };
}

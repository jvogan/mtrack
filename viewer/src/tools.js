// Drawing on the movie: the tools (Pick, Point, Line, Area), the marks a
// drawing leaves, the note beside a mark, the Marks panel, "Copy for chat"
// and the Fiji menu.
//
// `createMarks(ctx)` holds the marks and their undo history and owns the keys
// that act on them. The interface is built by functions handed a container:
// `mountTools`, `mountMarksPanel`, and, for a page that has its own strip
// controls, `bindCopyButton` (its Copy for chat button) and `fillFijiMenu` (its
// Fiji popover); `mountCopyButton`, `mountHint` and `mountFijiMenu` build those
// parts for a page that has none. The tools' hint and replies are events
// (`on('hint')`, `on('reply')`), so a page can show them in its status line.
//
// File delivery is supplied by the host page. Clipboard routes also offer
// selectable text if the browser blocks copying.

import { el, clear, assertSafeJsonText } from './util.js';
import { MARKS_SCHEMA, MARKS_LIMITS, resultShort, marksText, marksMacro, marksJson, markBlock, readMarksPaste, movieBaseName, lineLengthPx, tracksInArea, tracksNearMarkPoint, areaGrowthRate, areaPixelCount, boundsOf, noteOneLine, driftShiftAt, snapMarkPoint } from './marks.js';
import { sourceMovieChecksum } from './marks.js';
import { sourceFrameAt, timelineFrameAtSource } from './model.js';
import { quantityShown, rateScope } from './result.js';

const SVG_NS = 'http://www.w3.org/2000/svg';

/** A 20 px line icon from path data, drawn in the text colour. */
function toolIcon(paths) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 20 20');
  svg.setAttribute('width', '20');
  svg.setAttribute('height', '20');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'mt-icon');
  for (const d of paths) {
    const p = document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  }
  return svg;
}

const TOOL_LIST = [
  { id: 'pick', name: 'Pick', icon: ['M5 3 L5 16 L8.6 12.6 L11 17.5 L13 16.6 L10.7 11.8 L15.5 11.6 Z'],
    tip: 'Pick: click a track or a mark, drag to pan (Esc)' },
  { id: 'point', name: 'Point', icon: ['M10 2.5 V7.5 M10 12.5 V17.5 M2.5 10 H7.5 M12.5 10 H17.5', 'M10 9.2 a0.8 0.8 0 1 0 0.01 0'],
    tip: 'Point: click a spot on the image' },
  { id: 'line', name: 'Line', icon: ['M3.5 16.5 L16.5 3.5', 'M2.5 15.5 h2 v2 h-2 z M15.5 2.5 h2 v2 h-2 z'],
    tip: 'Line: click, click; double-click, right-click or Enter ends. Or drag a straight line' },
  { id: 'area', name: 'Area', icon: ['M3.5 5.5 H16.5 V14.5 H3.5 Z'],
    tip: 'Area: drag a rectangle, or click corners for a polygon; double-click or Enter closes' },
];

const HINTS = {
  pick: 'Click a track or a mark · drag pans · wheel zooms',
  point: 'Point: click a spot · Space-drag pans · Esc ends',
  line: 'Line: click, click · double-click, right-click or Enter ends',
  area: 'Area: drag a box, or click corners · double-click closes',
};

/** Whether the key is going into a text field. */
function typingInto(target) {
  if (!target || typeof target.closest !== 'function') return false;
  if (target.isContentEditable) return true;
  const tag = String(target.tagName || '').toLowerCase();
  if (tag === 'textarea' || tag === 'select') return true;
  if (tag !== 'input') return false;
  return !['button', 'checkbox', 'radio', 'range', 'submit', 'reset', 'color', 'file'].includes(String(target.type || 'text').toLowerCase());
}

/** A focused control that uses Space and Enter itself. */
function controlHasKey(target) {
  return !!(target && typeof target.closest === 'function' && target.closest(
    'button, a, input, select, textarea, summary, [role="tab"], [role="menuitem"], [role="columnheader"][tabindex], [role="row"][tabindex]',
  ));
}

/** The old way to copy, for a frame that refuses the clipboard API. */
function copyByCommand(text) {
  const area = el('textarea', { class: 'mt-copy-scratch', readOnly: true, value: text, 'aria-hidden': 'true' });
  const back = document.activeElement;
  document.body.appendChild(area);
  let ok = false;
  try {
    area.select();
    ok = !!(document.execCommand && document.execCommand('copy'));
  } catch (err) {
    ok = false;
  }
  area.remove();
  if (back && typeof back.focus === 'function') back.focus({ preventScroll: true });
  return ok;
}

/**
 * The marks of one mounted viewer.
 *
 * `ctx`: `model`, `stage` (stage.js), `stageEl` (the stage element, where the
 * note box and the hidden mark text go), `movieName`, `seek(frame)` (a
 * timeline frame), `togglePlay()`, `curating()` (true while the old Curate
 * mode owns the letter keys), `curationUndoDepth()` (so Cmd-Z undoes whichever
 * of a mark or a curation edit came last).
 */
export function createMarks(ctx) {
  const { model, stage, stageEl } = ctx;
  const layer = stage.marks;
  const movieName = movieBaseName(ctx.movieName || model.source?.filename) || 'tracking result';
  const movieChecksum = sourceMovieChecksum(model.source);
  const loadParams = model.params?.load;
  const zReduction = model.sourceInterpretation?.zReduction;
  const recordedPlane = loadParams?.source_z_index;
  const trackedPlane = Number.isSafeInteger(recordedPlane) && recordedPlane >= 0 ? recordedPlane
    : (Number.isSafeInteger(zReduction) ? zReduction
    : zReduction === 'middle' && Number.isSafeInteger(loadParams?.source_n_z_planes)
      ? Math.floor(loadParams.source_n_z_planes / 2) : undefined);
  const markPlane = loadParams?.source_n_z_planes === 1 ? undefined : trackedPlane;
  const onPlane = (mark) => mark.z_index === undefined || mark.z_index === trackedPlane;
  function planeMessage(mark) {
    if (onPlane(mark)) return '';
    const where = 'Fiji Z plane ' + (mark.z_index + 1);
    return where + (trackedPlane === undefined ? ' is outside this view.'
      : ' is outside this view of Fiji Z plane ' + (trackedPlane + 1) + '.');
  }
  // `hint`: the active tool's standing one-line hint; `reply`: what was just
  // done ("Copied …"), cleared again after a while with an empty string.
  const listeners = { change: new Set(), tool: new Set(), pick: new Set(), hint: new Set(), reply: new Set() };
  const emit = (kind, arg) => { for (const fn of listeners[kind]) fn(arg); };

  let savedDocument = null;
  let marks = [];
  layer.state.marks = marks;
  let pickedId = null;
  let nextNumber = 1;
  const past = [];
  const future = [];
  let hint = HINTS.pick;
  let disposed = false;

  /* ── the document ── */

  function doc(list) {
    const out = { schema: MARKS_SCHEMA, movie: { name: movieName } };
    if (movieChecksum) out.movie.sha256 = movieChecksum;
    if (model.resultId) out.result_id = model.resultId;
    out.marks = list || marks;
    return out;
  }
  const find = (id) => marks.find((m) => m.id === id) || null;

  function freeMarkNumber(number, ids) {
    while (ids.has('m' + number)) number++;
    return number;
  }

  /** Time and length, kept with the mark so its text needs nothing else. */
  function derive(m) {
    delete m.time_s;
    delete m.length_um;
    if (m.frame !== null) {
      const recorded = model.sourceFrameTimesS?.[m.frame];
      if (Number.isFinite(recorded)) m.time_s = recorded;
      else if (Number.isFinite(model.sourceMovieIntervalS)) m.time_s = m.frame * model.sourceMovieIntervalS;
    }
    // A line of no length has none in µm either: Python refuses a 0.
    const px = m.kind === 'line' ? lineLengthPx(m.points_yx) : 0;
    if (px > 0 && model.calib && model.calib.hasSpatial && Number.isFinite(model.calib.pixelSizeUm) && model.calib.pixelSizeUm > 0) {
      m.length_um = px * model.calib.pixelSizeUm;
    }
    return m;
  }

  /** The tracks a mark touches: the comets near a point, or every track
   *  inside an area on its frame (on any frame for an all-frames area). */
  function touch(m) {
    delete m.track_ids;
    if (!onPlane(m)) return m;
    const frame = m.frame === null ? null : timelineFrameAtSource(model, m.frame);
    if (frame === -1) return m;
    let ids = [];
    if (m.kind === 'point' && frame !== null) {
      ids = tracksNearMarkPoint(model, m.points_yx[0], frame);
    } else if (m.kind === 'area') {
      ids = tracksInArea(model, m, frame);
    }
    if (ids.length) m.track_ids = ids;
    return m;
  }

  /** Canonical key order, the document's: id, kind, shape, frame, time_s,
   *  points_yx, length_um, track_ids, note. */
  function canonical(m) {
    const out = { id: m.id, kind: m.kind };
    if (m.kind === 'area') out.shape = m.shape;
    out.frame = m.frame;
    if (m.z_index !== undefined) out.z_index = m.z_index;
    if (m.time_s !== undefined) out.time_s = m.time_s;
    out.points_yx = m.points_yx.map((p) => [p[0], p[1]]);
    if (m.length_um !== undefined) out.length_um = m.length_um;
    if (m.track_ids && m.track_ids.length) out.track_ids = m.track_ids.slice();
    if (m.note) out.note = m.note;
    return out;
  }

  function snapshot() {
    return { marks: marks.map(canonical), pickedId, depth: curationDepth() };
  }
  function curationDepth() {
    try { return typeof ctx.curationUndoDepth === 'function' ? ctx.curationUndoDepth() : 0; } catch (err) { return 0; }
  }
  function remember() {
    past.push(snapshot());
    if (past.length > 200) past.shift();
    future.length = 0;
  }
  function restore(s) {
    marks = s.marks.map(canonical);
    pickedId = s.pickedId && find(s.pickedId) ? s.pickedId : null;
    changed();
  }

  /** What one step changed, from marks `a` to marks `b`, in a few words:
   *  "m2 deleted", "m3 on all frames", "note on m1". Empty when no mark differs. */
  function changeWords(a, b) {
    const was = new Map(a.map((m) => [m.id, m]));
    const now = new Map(b.map((m) => [m.id, m]));
    const added = [...now.keys()].filter((id) => !was.has(id));
    const gone = [...was.keys()].filter((id) => !now.has(id));
    const words = [];
    if (added.length) words.push(added.length > 2 ? added.length + ' marks added' : added.join(', ') + ' added');
    if (gone.length) words.push(gone.length > 2 ? gone.length + ' marks deleted' : gone.join(', ') + ' deleted');
    for (const [id, m] of now) {
      const o = was.get(id);
      if (!o || JSON.stringify(o) === JSON.stringify(m)) continue;
      if ((o.frame === null) !== (m.frame === null)) words.push(id + (m.frame === null ? ' on all frames' : ' on frame ' + m.frame + ' only'));
      else if ((o.note || '') !== (m.note || '')) words.push('note on ' + id);
      else if (JSON.stringify(o.points_yx) !== JSON.stringify(m.points_yx)) words.push(id + ' moved');
      else words.push(id + ' changed');
    }
    return words.length > 3 ? words.length + ' mark changes' : words.join(', ');
  }
  function undo() {
    if (!past.length) return false;
    const now = snapshot();
    future.push(now);
    const s = past.pop();
    restore(s);
    const words = changeWords(s.marks, now.marks);
    say(words ? 'Undid: ' + words : 'Undone.');
    return true;
  }
  function redo() {
    if (!future.length) return false;
    const now = snapshot();
    past.push(now);
    const s = future.pop();
    restore(s);
    const words = changeWords(now.marks, s.marks);
    say(words ? 'Redid: ' + words : 'Redone.');
    return true;
  }
  /** Cmd-Z undoes a mark change when no curation edit was made after it. */
  function undoIsMine() {
    return past.length > 0 && past[past.length - 1].depth === curationDepth();
  }

  /* ── changes ── */

  function changed() {
    layer.state.marks = marks.some(mark => !onPlane(mark)) ? marks.filter(onPlane) : marks;
    layer.state.pickedId = pickedId;
    showAreaCounts();
    stage.renderMarks();
    renderBlocks();
    placeCard(true);
    emit('change', marks);
    emit('pick', pickedId);
  }

  /** The events key counts inside the picked area mark, as it did inside the
   *  area the old Area button drew. */
  function showAreaCounts() {
    const st = stage.overlay.state;
    const m = pickedId ? find(pickedId) : null;
    const was = st.area;
    if (m && m.kind === 'area' && onPlane(m)) {
      // The legend's fixed footprint and event positions use display pixels.
      const frame = m.frame === null ? stage.frame : timelineFrameAtSource(model, m.frame);
      const [dy, dx] = driftShiftAt(model, frame);
      const pts = m.points_yx.map(([y, x]) => [y - dy, x - dx]);
      st.area = { ...boundsOf(pts), mark: m.id, polygon: m.shape === 'polygon' ? pts : null };
    } else if (was && was.mark) {
      st.area = null;
    } else {
      return;
    }
    stage.renderLegend();
  }

  function add(shape) {
    const points = shape.points_yx.map((p) => snapMarkPoint(model, stage.frame, p));
    if (shape.shape === 'rectangle') {
      const b = boundsOf(points);
      if (b.y0 === b.y1 || b.x0 === b.x1) return;
    }
    remember();
    nextNumber = freeMarkNumber(nextNumber, new Set(marks.map((m) => m.id)));
    const m = {
      id: 'm' + nextNumber++,
      kind: shape.kind,
      shape: shape.shape,
      frame: sourceFrameAt(model, stage.frame),
      ...(markPlane === undefined ? {} : { z_index: markPlane }),
      points_yx: points,
    };
    marks.push(canonical(touch(derive(m))));
    pickedId = m.id;
    changed();
    const made = find(m.id);
    say(markTitle(made) + ' · type a note, or c copies it for chat');
    openCard(true);
    return made;
  }

  function update(id, fn, words) {
    const m = find(id);
    if (!m) return false;
    remember();
    const next = { ...m, points_yx: m.points_yx.map((p) => p.slice()) };
    fn(next);
    const i = marks.indexOf(m);
    marks[i] = canonical(touch(derive(next)));
    changed();
    if (words) say(words);
    return true;
  }

  function move(id, points) {
    const m = find(id);
    if (!m) return;
    if (m.shape === 'rectangle') {
      const b = boundsOf(points);
      if (b.y0 === b.y1 || b.x0 === b.x1) { stage.renderMarks(); return; }
    }
    pickedId = id;
    update(id, (n) => { n.points_yx = points; }, markTitle(m) + ' moved.');
  }

  function remove(id) {
    const m = find(id);
    if (!m) return false;
    remember();
    marks.splice(marks.indexOf(m), 1);
    if (pickedId === id) pickedId = null;
    changed();
    say(m.id + ' deleted. Cmd-Z brings it back.');
    return true;
  }

  function pick(id) {
    const next = id && find(id) ? id : null;
    if (next === pickedId) { if (next) openCard(false); return; }
    pickedId = next;
    changed();
    if (next) openCard(false);
  }

  function setFrameScope(id, every) {
    const m = find(id);
    if (!m || m.kind === 'point') return;
    const frame = sourceFrameAt(model, stage.frame);
    update(id, (n) => { n.frame = every ? null : frame; },
      m.id + (every ? ' is on every frame.' : ' is on frame ' + frame + '.'));
  }

  /* ── the tool ── */

  function setTool(name) {
    stage.setTool(name);
    // A tool change puts the note card away, so the next press is the tool's.
    if (cardOpen) {
      const inside = card.contains(document.activeElement);
      cardOpen = false;
      card.hidden = true;
      if (inside) stageEl.focus({ preventScroll: true, focusVisible: false });
    }
    const t = stage.tool;
    say(HINTS[t], true);
    emit('tool', t);
  }

  /** A standing hint (the tool's, or a draft's progress), or a reply that
   *  stands for six seconds and is then cleared. */
  let reply = '';
  function say(text, standing) {
    if (standing) {
      hint = text;
      emit('hint', text);
      return;
    }
    reply = text;
    emit('reply', text);
    clearTimeout(say.timer);
    say.timer = setTimeout(() => { if (!disposed && reply === text) { reply = ''; emit('reply', ''); } }, 6000);
  }

  stage.markHooks.commit = (shape) => add(shape);
  stage.markHooks.pick = (id) => pick(id);
  stage.markHooks.move = (id, pts) => move(id, pts);
  stage.markHooks.changed = () => {
    const d = layer.state.draft;
    let text = HINTS[stage.tool];
    if (d && d.kind === 'line' && d.pts.length) {
      // As Fiji's status bar: the length so far and the angle of the
      // segment under the pointer, live while the line is drawn.
      const pts = d.dragged || !d.hover ? d.pts : d.pts.concat([d.hover]);
      const a = pts[pts.length - 2];
      const b = pts[pts.length - 1];
      const angle = a ? Math.round(Math.atan2(a[0] - b[0], b[1] - a[1]) * 180 / Math.PI) : null;
      text = (pts.length > 1 ? lengthWords(lineLengthPx(pts)) + ', ' + angle + '°' : 'Line') +
        (d.dragged ? '' : ' · double-click, right-click or Enter ends · Esc drops it');
    } else if (d && d.kind === 'rect' && d.pts.length === 2) {
      const [a, b] = d.pts;
      text = lengthWords(Math.abs(b[1] - a[1])) + ' × ' + lengthWords(Math.abs(b[0] - a[0]));
    } else if (d && d.kind === 'poly' && d.pts.length) {
      text = d.pts.length + (d.pts.length === 1 ? ' corner' : ' corners') + ' · double-click or Enter closes · Esc drops it';
    }
    if (text !== hint) say(text, true);
  };

  /** A length in µm where the pixel size is known, else in px. */
  function lengthWords(px) {
    const um = model.calib && model.calib.hasSpatial && Number.isFinite(model.calib.pixelSizeUm) && model.calib.pixelSizeUm > 0
      ? model.calib.pixelSizeUm : null;
    return um ? (px * um).toFixed(1) + '\u00a0µm' : px.toFixed(1) + '\u00a0px';
  }

  /* ── text ── */

  function markTitle(m) {
    const kind = m.kind === 'area' ? m.shape : m.kind;
    return m.id + ' · ' + kind + (m.z_index === undefined ? '' : ' · Fiji Z plane ' + (m.z_index + 1));
  }

  /** The region reply's precision, including its half-even rounding. */
  function formatRegionRate(value) {
    if (Number.isInteger(value)) return String(value);
    const digits = Math.abs(value) >= 1 ? 1 : 2;
    const exact = value.toFixed(digits + 60);
    const cut = exact.indexOf('.') + 1 + digits;
    const kept = exact.slice(0, cut);
    return /^50*$/.test(exact.slice(cut)) && Number(kept.at(-1)) % 2 === 0 ? kept : value.toFixed(digits);
  }

  /** A frame count or a touching-track count, the size, and the growth rate
   *  from tracks that stayed inside the area throughout the result. */
  function areaFacts(m) {
    const n = m.track_ids?.length ?? 0;
    const word = m.frame === null || model.cometMode === false ? 'track' : 'comet';
    const scope = m.frame === null ? ' touching area' : ' on frame ' + m.frame;
    const parts = [(n || 'no') + ' ' + word + (n === 1 ? '' : 's') + scope];
    const px2 = areaPixelCount(m, model.height, model.width);
    const um = model.calib && model.calib.hasSpatial && Number.isFinite(model.calib.pixelSizeUm) && model.calib.pixelSizeUm > 0
      ? model.calib.pixelSizeUm : null;
    parts.push(um ? (px2 * um * um).toFixed(1) + '\u00a0µm²' : px2 + '\u00a0px²');
    return { count: parts.join(' · '), rate: markAreaRate(m) };
  }

  function markAreaRate(m) {
    // The mark names the saved result. A subsampled viewer has lost some
    // observations, and mt_regions refuses drift-corrected coordinates.
    if (model.calib?.physical && quantityShown(model, 'growth') && rateScope(model) === 'document' &&
        model.calib.frameStride === 1 && model.params?.preprocess?.drift?.applied !== true) {
      return areaGrowthRate(model, m);
    }
    return null;
  }

  function chosen() {
    return pickedId ? [pickedId] : null;
  }

  function chatText(ids) {
    return marksText(doc(), ids || chosen());
  }

  function imagejText(ids) {
    return marksMacro(doc(), ids || chosen(), { width: model.width, height: model.height,
      trackedPlane: markPlane, channel: model.source?.channel });
  }

  function scopeWords(ids) {
    const n = ids ? ids.length : marks.length;
    return ids && ids.length === 1 ? ids[0] : n === 1 ? '1 mark' : n + ' marks';
  }

  /** A request for the chat: one sentence in the person's words, then a
   *  fenced block for the assistant. Mark text sits unindented at the block's
   *  top level, so the whole paste reads back with mt_marks. */
  function forAssistant(sentence, lines) {
    return sentence + '\n\n```text\nFor the assistant\n' + lines.join('\n') + '\n```';
  }
  const plainName = movieName.replace(/(\.ome)?\.[^.]+$/i, '');

  function requestText(kind) {
    const movieLine = 'Movie ' + movieName + (model.resultId ? ', result ' + resultShort(model.resultId) : '') + '.';
    const { result_path, movie_path, viewer_path } = ctx.markContext || {};
    const paths = JSON.stringify({ result_path, movie_path });
    const context = paths === '{}' ? [] : ['Pass these file paths with the call. ' + paths];
    if (kind === 'open') {
      const ids = chosen();
      const n = ids ? 1 : marks.length;
      const sentence = 'Open ' + plainName + ' in Fiji with its tracks' +
        (n ? ' and ' + (ids ? 'my mark ' + ids[0] : n === 1 ? 'my mark' : 'my ' + n + ' marks') : '') + '.';
      return forAssistant(sentence, n ? [
        'Read the marks below with mt_marks and pass the path on the "Marks file:" line as marks_path to mt_export with to "imagej". Then tell me how to open the folder in Fiji.',
        ...context,
        '',
        chatText(ids),
      ] : [
        movieLine,
        'Export this result with mt_export to "imagej", then tell me how to open the folder in Fiji.',
        ...context,
      ]);
    }
    return forAssistant('Bring the selections I saved in Fiji\'s ROI Manager back into the viewer for ' + plainName + '.', [
      movieLine,
      'I will attach the RoiSet.zip or .roi file I saved from the ROI Manager.',
      'Bring back the selections I drew. mtrack skips its exported tracks, comets, analysis regions and kymograph lines.',
      'Call mt_marks with roi_file set to the attached file\'s path.',
      ...(context.length ? context : ['Use the tracking result path or original movie path from this chat.']),
      'Open the Marks file it returns with mt_export_viewer using marks_path.',
      ...(viewer_path ? ['Pass ' + JSON.stringify(viewer_path) + ' as result_path to mt_export_viewer.'] : []),
      'Also return the mark text for Marks > Clipboard > Paste marks.',
    ]);
  }

  /* ── copying ── */

  const copyBox = el('div', { class: 'mt-copybox', role: 'dialog', 'aria-label': 'Text to copy', hidden: true });
  const copyBoxTitle = el('p', { class: 'mt-copybox-ttl' });
  const copyBoxText = el('textarea', { class: 'mt-copybox-text', readOnly: true, spellcheck: false, rows: 6, 'aria-label': 'Text to copy' });
  const copyBoxClose = el('button', { class: 'btn', type: 'button', text: 'Close' });
  copyBox.append(copyBoxTitle, copyBoxText, el('div', { class: 'mt-copybox-row' }, [copyBoxClose]));
  copyBoxClose.addEventListener('click', () => { copyBox.hidden = true; stageEl.focus({ preventScroll: true, focusVisible: false }); });
  copyBox.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  copyBox.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') { ev.stopPropagation(); copyBox.hidden = true; stageEl.focus({ preventScroll: true, focusVisible: false }); }
  });

  /** Put `text` on the clipboard and say so; where the page may not, show it
   *  in a box to copy by hand. Resolves true when the clipboard took it. */
  async function copy(text, what, reply) {
    let ok = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (err) {
      ok = false;
    }
    if (!ok) ok = copyByCommand(text);
    if (disposed) return ok;
    if (ok) {
      copyBox.hidden = true;
      say(reply || 'Copied ' + what + '.');
      return true;
    }
    copyBoxTitle.textContent = 'This page may not use the clipboard. Copy ' + what + ' by hand: ⌘C or Ctrl+C.';
    copyBoxText.value = text;
    copyBox.hidden = false;
    copyBoxText.focus({ preventScroll: true });
    copyBoxText.select();
    say('Select the text and copy it.');
    return false;
  }

  function copyForChat(ids) {
    const want = ids || chosen();
    if (!marks.length) { say('No marks yet. Choose Point, Line or Area and draw on the image.'); return Promise.resolve(false); }
    return copy(chatText(want), scopeWords(want) + ' for chat');
  }
  function copyForImageJ(ids) {
    const want = ids || chosen();
    if (!marks.length) { say('No marks yet to send to Fiji.'); return Promise.resolve(false); }
    return copy(imagejText(want), 'an ImageJ macro for ' + scopeWords(want) + '. In Fiji: Plugins > New > Macro, paste, Run');
  }
  function copyRequest(kind) {
    return copy(requestText(kind), kind === 'open' ? 'a request to open this in Fiji' : 'a request to bring ROIs from Fiji', 'Copied. Paste it into the chat.');
  }
  /** The line card's Kymograph: the line goes on every frame, and a request
   *  for the chat that carries it as a mark is copied. */
  function copyKymograph(id) {
    const m = find(id);
    if (!m || m.kind !== 'line' || !onPlane(m)) return Promise.resolve(false);
    if (m.frame !== null) setFrameScope(id, true);
    const text = forAssistant('Make a kymograph along my line ' + id + ' on ' + plainName + ', over every frame.', [
      'Read the mark below with mt_marks and run the kymograph call it offers.',
      '',
      chatText([id]),
    ]);
    return copy(text, 'a kymograph request for ' + id, 'Copied. Paste it into the chat.');
  }
  function copyGrowthRequest(id) {
    const m = find(id);
    if (!m || m.kind !== 'area' || !onPlane(m)) return;
    const { result_path, movie_path } = ctx.markContext || {};
    const paths = JSON.stringify({ result_path, movie_path });
    const text = forAssistant('Check the growth rate inside my area ' + id + ' on ' + plainName + '.', [
      'Read this mark with mt_marks and run the regional call it offers. The drawn frame locates the area. Measure growth across the movie.',
      ...(paths === '{}' ? [] : ['Use these paths to locate the source run and movie. ' + paths]),
      'If the run withholds growth, explain the cause and check suitable tracking settings in the same area when possible. Keep each run’s scope and quality status attached to its rate.',
      'If a rerun is useful, export its viewer with marks_path from mt_marks so it opens back on this area.',
      '',
      chatText([id]),
    ]);
    return copy(text, 'a growth request for ' + id, 'Copied. Paste it into the chat.');
  }
  function copyDocument() {
    return copy(serialize(), 'the marks document (' + scopeWords(null) + ')');
  }

  /* ── the document in and out ── */

  function serialize() {
    return marksJson(doc(marks.map(canonical)));
  }

  /**
   * Take marks pasted back: a marks document or copied mark text. Marks
   * with the same id, kind, frame and points replace the existing mark.
   * Other marks are added, with a free id if needed. One undo step.
   * Returns {ok, added, replaced, message}.
   */
  function load(text, restoring, fromFile = false, replace = false) {
    const original = replace ? [] : marks;
    const next = original.slice();
    let number = nextNumber;
    let added = 0;
    let replaced = 0;
    let other;
    let fileDocument;
    try {
      const raw = String(text || '');
      if (raw.trim().startsWith('{')) assertSafeJsonText(raw, 'Marks file');
      const got = readMarksPaste(raw, { height: model.height, width: model.width, frames: model.sourceMovieFrames });
      if (movieBaseName(got.movie.name) !== movieName) {
        return { ok: false, message: 'These marks are for ' + got.movie.name + ', not ' + movieName + '.' };
      }
      if (got.movie.sha256 && got.movie.sha256 !== movieChecksum) {
        return { ok: false, message: movieChecksum ? 'These marks were drawn on another movie of the same name.' :
          'This page cannot confirm that these marks belong to its movie.' };
      }
      if (fromFile) fileDocument = marksJson({ ...got, marks: got.marks.map(canonical) });
      const importedId = got.result_id?.replace(/^sha256:/, '');
      const hereId = model.resultId?.replace(/^sha256:/, '');
      const same = importedId && hereId && (importedId.length === 12 ? hereId.startsWith(importedId) : hereId === importedId);
      other = importedId && hereId && !same;
      const incomingIds = new Set(got.marks.map((m) => m.id));
      const ids = new Set([...original.map((m) => m.id), ...incomingIds]);
      const remapped = new Map();
      const contentKey = (mark) => JSON.stringify(canonical({ ...mark, id: '' }));
      if (fromFile) {
        for (const mark of original) {
          if (incomingIds.has(mark.id)) continue;
          const key = contentKey(mark);
          remapped.set(key, (remapped.get(key) || 0) + 1);
        }
      }
      for (const m of got.marks) {
        const at = original.findIndex((k) => k.id === m.id);
        const existing = original[at];
        // Use this movie's clock and pixel size for the labels.
        const local = derive({ ...m });
        if (!same || !m.track_ids?.length || !onPlane(m)) touch(local);
        markBlock(local, movieName, model.resultId);
        const content = fromFile ? contentKey(local) : null;
        if (existing && existing.kind === m.kind && existing.frame === m.frame && existing.z_index === m.z_index &&
            JSON.stringify(existing.points_yx) === JSON.stringify(m.points_yx) &&
            (!fromFile || contentKey(existing) === content)) {
          next[at] = canonical(local);
          replaced++;
        } else {
          if (existing) {
            // A previous open may have assigned this mark a free ID.
            const imported = remapped.get(content);
            if (imported) {
              remapped.set(content, imported - 1);
              replaced++;
              continue;
            }
            number = freeMarkNumber(number, ids);
            local.id = 'm' + number++;
            ids.add(local.id);
          }
          next.push(canonical(local));
          added++;
        }
      }
      if (next.length > MARKS_LIMITS.marks) {
        return { ok: false, message: 'More than ' + MARKS_LIMITS.marks + ' marks.' };
      }
    } catch (err) {
      return { ok: false, message: 'Not loaded: ' + String(err && err.message ? err.message : err) };
    }
    if (!restoring) remember();
    marks = next;
    if (fromFile && fileDocument === serialize()) savedDocument = fileDocument;
    nextNumber = number;
    if (!restoring || (replace && !find(pickedId))) pickedId = null;
    changed();
    const message = 'Loaded ' + (added + replaced) + (added + replaced === 1 ? ' mark' : ' marks') +
      ' (' + added + ' added, ' + replaced + ' already there).' +
      (other ? ' They name another result of this movie; their track numbers may differ.' : '');
    if (!restoring) say(message);
    return { ok: true, added, replaced, message };
  }

  /* ── each mark as page text, for a host's pointing tool ── */

  const blocks = el('div', { class: 'sr-only mt-mark-blocks', 'data-mt-mark-blocks': '' });
  function renderBlocks() {
    clear(blocks);
    for (const m of marks) {
      blocks.appendChild(el('p', { 'data-mt-mark': m.id, text: markBlock(m, movieName, model.resultId || null) }));
    }
  }

  /* ── the note box beside the picked mark ── */

  const cardTitle = el('p', { class: 'mt-card-ttl' });
  const noteInput = el('input', {
    class: 'mt-note', type: 'text', maxLength: MARKS_LIMITS.note, placeholder: 'Note for the agent',
    'aria-label': 'Note on this mark', spellcheck: true,
  });
  const everyBtn = el('button', {
    class: 'btn tog mt-every', type: 'button', 'aria-pressed': 'false', text: 'All frames',
    title: 'Keep this line or area on every frame, not only this one',
  });
  const cardCopy = el('button', { class: 'btn mt-card-copy', type: 'button', text: 'Copy for chat', title: 'Copy this mark for the chat (c)' });
  const cardDelete = el('button', { class: 'btn quiet', type: 'button', text: 'Delete', title: 'Delete this mark (Delete)' });
  const cardClose = el('button', { class: 'btn quiet icon mt-card-x', type: 'button', text: '×', 'aria-label': 'Close the note box', title: 'Close (Esc)' });
  // What an area holds: the comets or tracks in it, its size, their rate.
  const cardFacts = el('p', { class: 'mt-card-facts' });
  const cardKymo = el('button', {
    class: 'btn mt-card-kymo', type: 'button', text: 'Kymograph',
    title: 'Put this line on every frame and copy a kymograph request for the chat',
  });
  const cardGrowth = el('button', {
    class: 'btn', type: 'button', text: 'Ask in chat',
    'aria-label': 'Ask in chat about growth',
    title: 'Copy a request to check growth inside this area',
  });
  // The buttons keep their places whatever is pressed: All frames (a fixed
  // width) and Kymograph in a row of their own, Delete at the left of the
  // last row and Copy for chat at its right.
  const cardScope = el('div', { class: 'mt-card-row mt-card-scope' }, [everyBtn, cardKymo, cardGrowth]);
  const card = el('div', { class: 'mt-card', role: 'group', 'aria-label': 'Mark', hidden: true }, [
    el('div', { class: 'mt-card-head' }, [cardTitle, cardClose]),
    cardFacts,
    noteInput,
    cardScope,
    el('div', { class: 'mt-card-row' }, [cardDelete, el('span', { class: 'mt-card-gap' }), cardCopy]),
  ]);
  let cardFor = null;
  // Open after a mark is drawn or picked; closed by Enter or Esc in the note,
  // by ×, and when the next shape is begun, so it never sits over the image
  // the person is about to press on. The mark stays picked.
  let cardOpen = false;
  // The marks as they were when the note box took focus: the first keystroke
  // makes it one undo step, however long the note.
  let noteSnap = null;
  // The card is a control surface over the image: its presses are not the
  // stage's, or a click in it would draw or pan.
  card.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  card.addEventListener('dblclick', (ev) => ev.stopPropagation());
  card.addEventListener('wheel', (ev) => ev.stopPropagation());

  noteInput.addEventListener('focus', () => { noteSnap = snapshot(); });
  noteInput.addEventListener('input', () => {
    const m = cardFor && find(cardFor);
    if (!m) return;
    if (noteSnap) {
      past.push(noteSnap);
      future.length = 0;
      noteSnap = null;
    }
    const note = noteOneLine(noteInput.value);
    if (note) m.note = note; else delete m.note;
    const i = marks.indexOf(m);
    marks[i] = canonical(m);
    renderBlocks();
    emit('change', marks);
  });
  noteInput.addEventListener('blur', () => { noteSnap = null; });
  noteInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' || ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      closeCard();
    }
  });
  everyBtn.addEventListener('click', () => {
    if (cardFor) setFrameScope(cardFor, everyBtn.getAttribute('aria-pressed') !== 'true');
  });
  cardCopy.addEventListener('click', () => { if (cardFor) copyForChat([cardFor]); });
  cardKymo.addEventListener('click', () => { if (cardFor) copyKymograph(cardFor); });
  cardGrowth.addEventListener('click', () => { if (cardFor) copyGrowthRequest(cardFor); });
  cardDelete.addEventListener('click', () => { if (cardFor) remove(cardFor); stageEl.focus({ preventScroll: true, focusVisible: false }); });
  cardClose.addEventListener('click', () => closeCard());

  function closeCard() {
    cardOpen = false;
    card.hidden = true;
    stageEl.focus({ preventScroll: true, focusVisible: false });
  }

  function openCard(focusNote) {
    cardOpen = true;
    placeCard(true);
    if (focusNote && !card.hidden) noteInput.focus({ preventScroll: true });
  }

  /** The stage's width still showing: the short panel's drawer is a sheet
   *  over the image's right side. */
  const shownWidth = () => (typeof ctx.shownWidth === 'function' ? ctx.shownWidth() : stageEl.clientWidth);
  /** Centre a mark in the part of the stage still showing when any of it is
   *  off that part; the zoom stays. */
  function intoView(id) {
    const box = layer.screenBox(id);
    const W = shownWidth();
    const H = stageEl.clientHeight;
    if (box && (box.x0 < 0 || box.y0 < 0 || box.x1 > W || box.y1 > H)) {
      const v = stage.view;
      stage.centerOn(v.ux((box.x0 + box.x1) / 2 + (stageEl.clientWidth - W) / 2), v.uy((box.y0 + box.y1) / 2));
    }
  }

  /** Beside the picked mark: right of it where there is room, else left,
   *  under or over it; where none of those is clear of it, the stage corner
   *  that covers the least of it. Hidden while the mark is off this frame,
   *  and left in place while a drag is under way. */
  function placeCard(refill) {
    const m = pickedId ? find(pickedId) : null;
    const box = m ? layer.screenBox(m.id) : null;
    if (!m || !box || !cardOpen) { card.hidden = true; cardFor = null; return; }
    if (layer.state.moving || layer.state.draft) return;
    if (refill || cardFor !== m.id) {
      cardFor = m.id;
      const where = m.frame === null ? 'all frames' : 'frame ' + m.frame;
      // A line's length in the header; an area's counts on a line of their own.
      cardTitle.textContent = markTitle(m) +
        (m.kind === 'line' ? ' · ' + lengthWords(lineLengthPx(m.points_yx)) : '') +
        (m.kind === 'area' ? '' : ' · ' + where) +
        (m.kind === 'point' && m.track_ids && m.track_ids.length ? ' · track ' + m.track_ids[0] : '');
      cardTitle.title = cardTitle.textContent;
      cardFacts.hidden = m.kind !== 'area';
      if (m.kind === 'area') {
        const { count, rate } = areaFacts(m);
        cardFacts.textContent = count;
        if (rate) {
          const number = el('strong', { class: 'mt-card-rate', text: formatRegionRate(rate.median) });
          cardFacts.appendChild(el('span', {
            class: 'mt-card-growth', title: 'From growth segments on tracks that stayed inside this area.',
          }, [
            document.createTextNode(' Inside this area, all frames: '),
            number,
            document.createTextNode('\u00a0µm/min median growth (' + rate.n + (rate.n === 1 ? ' segment)' : ' segments)')),
          ]));
        }
      } else {
        cardFacts.textContent = '';
      }
      if (document.activeElement !== noteInput) noteInput.value = m.note || '';
      cardScope.hidden = m.kind === 'point';
      cardKymo.hidden = m.kind !== 'line';
      cardGrowth.hidden = m.kind !== 'area';
      everyBtn.setAttribute('aria-pressed', m.frame === null ? 'true' : 'false');
    }
    card.hidden = false;
    const sr = stageEl.getBoundingClientRect();
    const W = Math.min(shownWidth(), sr.width ?? stageEl.clientWidth);
    const H = stageEl.clientHeight;
    const vw = window.innerWidth || sr.right;
    const vh = window.innerHeight || sr.bottom;
    const short = vh < 560;
    const edge = 8;
    const top = short ? 36 : edge; // Clear the short panel's status reply.
    const bottom = short ? Math.min(H - edge, vh - 110 - sr.top - edge) : H - edge;
    card.setAttribute('data-narrow', W < (short ? 262 : 332) ? 'true' : 'false');
    card.style.maxWidth = Math.max(0, Math.floor(W - 2 * edge)) + 'px';
    card.style.maxHeight = Math.max(0, Math.floor(bottom - top)) + 'px';
    const cw = card.offsetWidth || 316;
    const ch = card.offsetHeight || 120;
    const gap = 12;
    const fit = (x, y) => [Math.max(edge, Math.min(x, W - cw - edge)), Math.max(top, Math.min(y, bottom - ch))];
    const covered = ([x, y]) => {
      const w = Math.max(0, Math.min(x + cw, box.x1) - Math.max(x, box.x0));
      const h = Math.max(0, Math.min(y + ch, box.y1) - Math.max(y, box.y0));
      return w * h;
    };
    // Beside the mark first (right, left, under, over, each at either end
    // of that side), then the stage's corners.
    const spots = [
      fit(box.x1 + gap, box.y0), fit(box.x1 + gap, box.y1 - ch),
      fit(box.x0 - gap - cw, box.y0), fit(box.x0 - gap - cw, box.y1 - ch),
      fit(box.x0, box.y1 + gap), fit(box.x1 - cw, box.y1 + gap),
      fit(box.x0, box.y0 - gap - ch), fit(box.x1 - cw, box.y0 - gap - ch),
      fit(edge, top), fit(W, top), fit(edge, bottom), fit(W, bottom),
    ];
    // The host may lay its notices over the window's bottom-right 360 x 110
    // px: the note box, the one place to type a
    // note, keeps out of there when another spot is as clear of the mark.
    const inHostCorner = ([x, y]) => {
      const w = Math.max(0, Math.min(sr.left + x + cw, vw) - Math.max(sr.left + x, vw - 360));
      const h = Math.max(0, Math.min(sr.top + y + ch, vh) - Math.max(sr.top + y, vh - 110));
      return w * h;
    };
    // The card never covers its mark where a spot clear of it exists; among
    // spots as clear, the one out of the host's corner wins.
    const cost = (s) => [covered(s), inHostCorner(s)];
    let best = spots[0];
    let least = cost(best);
    for (const s of spots) {
      const c = cost(s);
      if (c[0] < least[0] - 0.5 || (Math.abs(c[0] - least[0]) <= 0.5 && c[1] < least[1] - 0.5)) { best = s; least = c; }
    }
    // A large mark can fill every place where the short panel can fit the
    // card. Put the card on the right and bring the mark into the clear space.
    if (short && least[0] > 0 && stage.frameMarkBox) {
      best = fit(W, top);
      const left = { x0: edge, x1: best[0] - gap, y0: top, y1: H - edge };
      const below = { x0: edge, x1: W - edge, y0: best[1] + ch + gap, y1: H - edge };
      stage.frameMarkBox(box, left.x1 - left.x0 >= 72 ? left : below);
    }
    card.style.left = best[0] + 'px';
    card.style.top = best[1] + 'px';
  }
  const offRender = stage.onRender(() => placeCard(false));

  stageEl.appendChild(card);
  stageEl.appendChild(copyBox);
  stageEl.appendChild(blocks);

  /* ── keys ──
   * On the window, in the capture phase, so the marks' keys are decided
   * before the viewer's document handler: Esc, Enter, t and Delete act on
   * the drawing when there is one and pass through when there is not. */

  let spaceDown = false;
  let spaceUsed = false;
  function stopKey(ev) { ev.preventDefault(); ev.stopPropagation(); }
  function onKeyDown(ev) {
    if (disposed || ev.defaultPrevented) return;
    const key = ev.key;
    if (key === 'Escape' && !ev.metaKey && !ev.ctrlKey && !ev.altKey &&
        (ctx.closeHelp?.() || closeMenus())) {
      stopKey(ev);
      return;
    }
    if (typingInto(ev.target) && (key !== 'Delete' || ev.target.tagName !== 'SELECT')) return;
    const owned = controlHasKey(ev.target);
    if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && (key === 'z' || key === 'Z')) {
      if (ev.shiftKey ? future.length && (!past.length || undoIsMine()) : undoIsMine()) {
        stopKey(ev);
        if (ev.shiftKey) redo(); else undo();
      }
      return;
    }
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    switch (key) {
      case ' ':
        if (owned) return;
        stopKey(ev);
        if (!ev.repeat && !spaceDown) { spaceDown = true; spaceUsed = false; stage.setSpacePan(true); }
        return;
      case 'Escape':
        if (!copyBox.hidden) { stopKey(ev); copyBox.hidden = true; return; }
        // Esc from anywhere in the note card closes it; the mark stays picked.
        if (!card.hidden && card.contains(ev.target)) { stopKey(ev); closeCard(); return; }
        if (stage.hasDraft || stage.tool !== 'pick') { stopKey(ev); stage.cancelDraft(); setTool('pick'); return; }
        if (pickedId) { stopKey(ev); pick(null); }
        return;
      case 'Enter':
        if (owned || !stage.hasDraft) return;
        stopKey(ev);
        stage.finishDraft();
        return;
      case 't':
      case 'T':
        if (!stage.hasDraft) return;
        stopKey(ev);
        stage.finishDraft();
        return;
      case 'Delete':
      case 'Backspace':
        if (stage.hasDraft) { stopKey(ev); stage.undoDraftVertex(); return; }
        if (pickedId && (key === 'Delete' || !owned)) { stopKey(ev); remove(pickedId); }
        return;
      case 'c':
      case 'C':
        if (typeof ctx.curating === 'function' && ctx.curating()) return;
        stopKey(ev);
        copyForChat();
        return;
      default:
    }
  }
  function onKeyUp(ev) {
    if (ev.key !== ' ' || !spaceDown) return;
    spaceDown = false;
    stage.setSpacePan(false);
    stopKey(ev);
    if (!spaceUsed && typeof ctx.togglePlay === 'function') ctx.togglePlay();
  }
  const onStageDown = (ev) => {
    if (spaceDown) spaceUsed = true;
    // Beginning the next shape puts the last one's note box away.
    if (stage.tool !== 'pick' && !card.hidden && !card.contains(ev.target)) { cardOpen = false; card.hidden = true; }
  };
  stage.markHooks.spaceReleased = () => { spaceDown = false; };
  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('keyup', onKeyUp, true);
  stageEl.addEventListener('pointerdown', onStageDown, true);

  /* Menus opened from this module close on Esc and on a press elsewhere. */
  const menus = new Set();
  function closeMenus() {
    let any = false;
    for (const m of menus) if (m.close()) any = true;
    return any;
  }
  const onDocDown = (ev) => {
    for (const m of menus) if (!m.contains(ev.target)) m.close();
  };
  document.addEventListener('pointerdown', onDocDown, true);

  renderBlocks();

  const api = {
    model,
    movieName,
    get marks() { return marks; },
    get hasUnsavedMarks() { return savedDocument === null ? marks.length > 0 : serialize() !== savedDocument; },
    get savedMarksDocument() { return savedDocument; },
    recordSave(text) { savedDocument = text; emit('change', marks); },
    get pickedId() { return pickedId; },
    get tool() { return stage.tool; },
    get hint() { return hint; },
    get reply() { return reply; },
    tools: TOOL_LIST,
    setTool,
    pick,
    remove,
    undo,
    redo,
    canUndo: () => past.length > 0,
    /** Whether Cmd-Z, or a shared Undo button, should undo a mark change:
     *  one was made and no curation edit came after it. */
    undoIsMine,
    copyForChat,
    copyForImageJ,
    copyRequest,
    copyDocument,
    chatText,
    imagejText,
    requestText,
    serialize,
    load,
    planeMessage,
    openingMark() {
      return marks.find((mark) => mark.kind === 'area' &&
        onPlane(mark) && (mark.frame === null || timelineFrameAtSource(model, mark.frame) >= 0) && markAreaRate(mark))
        ?? marks.find(onPlane) ?? marks[0];
    },
    /** Go to a mark: its frame, into view at the current zoom (centred when
     *  any of it is off the stage), and pick it, its card beside it. */
    show(id) {
      const m = find(id);
      if (!m) return;
      if (!onPlane(m)) {
        pick(id);
        say(planeMessage(m));
        return;
      }
      const frame = m.frame === null ? -1 : timelineFrameAtSource(model, m.frame);
      if (frame >= 0 && typeof ctx.seek === 'function') ctx.seek(frame);
      // The marks layer learns the frame when it next draws; for this box it
      // is the mark's frame now.
      const was = layer.state.frame;
      if (frame >= 0) layer.state.frame = stage.frame;
      intoView(id);
      layer.state.frame = was;
      pick(id);
    },
    /** Keep the picked mark in view, as when the drawer opens over the image
     *  or the image shrinks to make room for it. */
    keepInView() { if (pickedId) intoView(pickedId); },
    on(kind, fn) { listeners[kind].add(fn); return () => listeners[kind].delete(fn); },
    registerMenu(menu) { menus.add(menu); return () => menus.delete(menu); },
    destroy() {
      if (disposed) return;
      disposed = true;
      clearTimeout(say.timer);
      offRender();
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('keyup', onKeyUp, true);
      stageEl.removeEventListener('pointerdown', onStageDown, true);
      document.removeEventListener('pointerdown', onDocDown, true);
      for (const k of Object.keys(listeners)) listeners[k].clear();
      menus.clear();
      card.remove();
      copyBox.remove();
      blocks.remove();
    },
  };
  return api;
}

/* ── the parts a page mounts ─────────────────────────────────────── */

/** Pick, Point, Line, Area (one pressed), then Undo; `{undo: false}` leaves
 *  out the Undo button, for a page that has one Undo for every change. */
export function mountTools(element, api, options) {
  const withUndo = !(options && options.undo === false);
  const group = el('div', { class: 'mt-toolset', role: 'group', 'aria-label': 'Tool' });
  const buttons = new Map();
  for (const t of api.tools) {
    const b = el('button', {
      class: 'btn mt-tool', type: 'button', 'data-mt-tool': t.id, 'aria-pressed': 'false',
      'aria-label': t.name, title: t.tip,
    }, [toolIcon(t.icon)]);
    b.addEventListener('click', () => api.setTool(t.id));
    // A press on a tool leaves the focus where it was (the image), so Space
    // held next still pans; Tab still reaches the buttons.
    b.addEventListener('mousedown', (ev) => ev.preventDefault());
    buttons.set(t.id, b);
    group.appendChild(b);
  }
  const undoBtn = el('button', {
    class: 'btn mt-tool mt-undo', type: 'button', 'aria-label': 'Undo', title: 'Undo the last change to the marks (Cmd or Ctrl + Z)',
  }, [toolIcon(['M7.5 5 L3.5 9 L7.5 13', 'M3.8 9 H12 a4.5 4.5 0 0 1 0 9 H9'])]);
  undoBtn.addEventListener('click', () => api.undo());
  undoBtn.addEventListener('mousedown', (ev) => ev.preventDefault());
  const sync = () => {
    for (const [id, b] of buttons) b.setAttribute('aria-pressed', id === api.tool ? 'true' : 'false');
    undoBtn.disabled = !api.canUndo();
  };
  api.on('tool', sync);
  api.on('change', sync);
  sync();
  element.appendChild(group);
  if (withUndo) element.appendChild(undoBtn);
  return { group, undoBtn: withUndo ? undoBtn : null };
}

/** The one filled button: the picked mark, or every mark, as text for chat. */
export function mountCopyButton(element, api) {
  const btn = el('button', {
    class: 'btn primary mt-copy-chat', type: 'button', 'data-mt-copy-chat': '',
    title: 'Copy the picked mark, or every mark, for the chat (c)',
  }, [toolIcon(['M7 6.5 H15.5 V16.5 H7 Z', 'M4.5 13.5 V3.5 H12.5']), el('span', { class: 'mt-label', text: 'Copy for chat' })]);
  btn.setAttribute('aria-label', 'Copy for chat');
  btn.addEventListener('click', () => api.copyForChat());
  element.appendChild(btn);
  return btn;
}

/** Make a page's own button the Copy for chat button: a click copies the
 *  picked mark, or every mark; it is enabled once there is a mark. */
export function bindCopyButton(btn, api) {
  btn.addEventListener('click', () => api.copyForChat());
  const sync = () => {
    const n = api.marks.length;
    btn.disabled = n === 0;
    const what = n === 0 ? 'draw a mark first' : api.pickedId ? 'mark ' + api.pickedId + ' (c)' : (n === 1 ? 'the mark' : 'all ' + n + ' marks') + ' (c)';
    btn.title = 'Copy for chat: ' + what;
    btn.setAttribute('aria-label', 'Copy for chat: ' + what);
  };
  api.on('change', sync);
  api.on('pick', sync);
  sync();
  return btn;
}

/** The active tool's one-line hint, and the replies to what was done. */
export function mountHint(element, api) {
  const hint = el('span', { class: 'mt-hint', role: 'status', 'aria-live': 'polite', text: api.hint });
  const show = () => { const t = api.reply || api.hint; hint.textContent = t; hint.title = t; };
  api.on('hint', show);
  api.on('reply', show);
  element.appendChild(hint);
  return hint;
}

/**
 * The Fiji menu's items, put into `menu` (a page's own popover): copy the
 * marks as an ImageJ macro, or copy a request for the agent. `close()` puts
 * the menu away before an item acts. Up and Down move between the items.
 */
export function fillFijiMenu(menu, api, close) {
  const item = (label, sub, fn) => {
    const sublabel = el('span', { class: 'mt-menu-sub', text: sub });
    const b = el('button', { class: 'mt-menu-item', type: 'button', role: 'menuitem' }, [
      el('span', { class: 'mt-menu-main', text: label }), sublabel,
    ]);
    b.addEventListener('click', () => { close(); fn(); });
    b.sub = sublabel;
    return b;
  };
  const ij = item('Copy for ImageJ', 'A macro that adds the picked or all marks to the ROI Manager', () => api.copyForImageJ());
  menu.setAttribute('role', 'menu');
  menu.append(
    ij,
    item('Copy request: open in Fiji', 'Asks the agent to export the movie, tracks and marks for Fiji', () => api.copyRequest('open')),
    item('Copy request: bring from Fiji', 'Asks the agent to read ROIs you saved in Fiji', () => api.copyRequest('bring')),
    el('p', { class: 'mt-menu-foot', text: 'Fiji counts pixels from the corner and frames from 1. The macro converts.' }),
  );
  const sync = () => {
    const n = api.marks.length;
    ij.disabled = n === 0;
    ij.sub.textContent = n === 0 ? 'Draw a mark first'
      : api.pickedId ? 'A macro that adds mark ' + api.pickedId + ' to the ROI Manager'
        : 'A macro that adds ' + (n === 1 ? 'the mark' : 'all ' + n + ' marks') + ' to the ROI Manager';
  };
  api.on('change', sync);
  api.on('pick', sync);
  sync();
  menu.addEventListener('keydown', (ev) => {
    if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
    const items = [...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')];
    if (!items.length) return;
    ev.preventDefault();
    ev.stopPropagation();
    const at = items.indexOf(document.activeElement);
    const next = at < 0 ? items[0] : items[(at + (ev.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length];
    next.focus();
  });
  return menu;
}

/** "Fiji": a button and its own menu (`fillFijiMenu`), for a page without one. */
export function mountFijiMenu(element, api) {
  const btn = el('button', {
    class: 'btn mt-fiji', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
    title: 'Take the marks to Fiji, or ask the agent to move files either way',
  }, [el('span', { class: 'mt-label-keep', text: 'Fiji' }), el('span', { class: 'mt-caret', 'aria-hidden': 'true', text: '▾' })]);
  const menu = el('div', { class: 'mt-menu', 'aria-label': 'Fiji', hidden: true });
  fillFijiMenu(menu, api, () => close());
  const wrap = el('div', { class: 'mt-menu-wrap' }, [btn, menu]);
  function open() {
    menu.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    const first = menu.querySelector('[role="menuitem"]:not(:disabled)');
    if (first) first.focus({ preventScroll: true });
  }
  function close() {
    if (menu.hidden) return false;
    menu.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    return true;
  }
  btn.addEventListener('click', () => { if (menu.hidden) open(); else close(); });
  menu.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      ev.stopPropagation();
      close();
      btn.focus();
    }
  });
  api.registerMenu({ close, contains: (node) => wrap.contains(node) });
  element.appendChild(wrap);
  return wrap;
}

/** The Marks panel: each mark (id, kind, frame, note; a click goes to its
 *  frame), the copy routes, and a box to paste marks back. `options.tab`, the
 *  tab that opens the pane, gets the count (else the pane's aria-labelledby). */
export function mountMarksPanel(element, api, options) {
  const save = el('button', { class: 'btn', type: 'button', text: 'Save marks…', title: 'Save all marks as a JSON file' });
  const open = el('button', { class: 'btn', type: 'button', text: 'Open marks…', title: 'Add marks from a saved JSON file to this movie' });
  const file = el('input', { type: 'file', accept: '.json,application/json', hidden: true, 'aria-label': 'Open marks file' });
  const copyJson = el('button', { class: 'btn', type: 'button', text: 'Copy marks file', title: 'Copy the file contents to save or paste back here' });
  const pasteBtn = el('button', { class: 'btn', type: 'button', text: 'Paste marks', 'aria-expanded': 'false', title: 'Load marks: a marks document, or copied mark text' });
  const clipboard = el('button', {
    class: 'btn', type: 'button', text: 'Clipboard', 'aria-expanded': 'false', 'aria-controls': 'mtrack-marks-clipboard',
  });
  const clipboardActions = el('div', { class: 'mt-marks-actions', id: 'mtrack-marks-clipboard', hidden: true }, [pasteBtn, copyJson]);
  const del = el('button', { class: 'btn quiet', type: 'button', text: 'Delete', title: 'Delete the picked mark (Delete)' });
  copyJson.addEventListener('click', () => api.copyDocument());
  del.addEventListener('click', () => { if (api.pickedId) api.remove(api.pickedId); });

  const pasteText = el('textarea', {
    class: 'mt-paste-text', rows: 5, spellcheck: false,
    placeholder: 'Paste marks copied from a viewer ("mtrack mark …"), or a saved marks file',
    'aria-label': 'Marks to load',
  });
  const pasteLoad = el('button', { class: 'btn primary', type: 'button', text: 'Load' });
  const pasteCancel = el('button', { class: 'btn quiet', type: 'button', text: 'Cancel' });
  const pasteMsg = el('p', { class: 'mt-paste-msg', role: 'status' });
  const pasteBox = el('div', { class: 'mt-paste', hidden: true }, [pasteText, el('div', { class: 'mt-paste-row' }, [pasteLoad, pasteCancel]), pasteMsg]);
  clipboard.addEventListener('click', () => {
    clipboardActions.hidden = !clipboardActions.hidden;
    clipboard.setAttribute('aria-expanded', String(!clipboardActions.hidden));
    if (clipboardActions.hidden) {
      pasteBox.hidden = true;
      pasteBtn.setAttribute('aria-expanded', 'false');
    }
  });
  pasteBtn.addEventListener('click', () => {
    pasteBox.hidden = !pasteBox.hidden;
    pasteBtn.setAttribute('aria-expanded', pasteBox.hidden ? 'false' : 'true');
    pasteMsg.textContent = '';
    if (!pasteBox.hidden) pasteText.focus();
  });
  pasteCancel.addEventListener('click', () => { pasteBox.hidden = true; pasteBtn.setAttribute('aria-expanded', 'false'); });
  pasteLoad.addEventListener('click', () => {
    const r = api.load(pasteText.value);
    pasteMsg.textContent = r.message;
    pasteMsg.classList.toggle('bad', !r.ok);
    if (r.ok) { pasteText.value = ''; pasteBox.hidden = true; pasteBtn.setAttribute('aria-expanded', 'false'); }
  });

  const list = el('ul', { class: 'mt-mark-list', 'aria-label': 'Marks' });
  const empty = el('p', { class: 'mt-marks-empty', text: 'No marks yet. Choose Point, Line or Area in the tools and draw on the image.' });
  const loaded = el('p', { class: 'mt-marks-msg', role: 'status' });

  const backup = el('p', { class: 'mt-marks-msg' });
  let saving = false;
  save.addEventListener('click', async () => {
    if (saving || !options?.saveFile) return;
    const text = api.serialize();
    saving = true;
    render();
    try {
      const result = await options.saveFile(text, save);
      if (result.saved) api.recordSave(text);
      loaded.textContent = result.sentence.trim();
    } catch (err) {
      loaded.textContent = 'Could not save marks. ' + err.message;
    } finally {
      saving = false;
      render();
    }
  });
  open.addEventListener('click', () => file.click());
  let readGeneration = 0;
  file.addEventListener('change', async () => {
    const selected = file.files?.[0];
    if (!selected) return;
    file.value = '';
    const generation = ++readGeneration;
    options?.onFileRead?.(true);
    loaded.textContent = 'Opening marks…';
    try {
      const text = await selected.text();
      if (generation !== readGeneration || file.isConnected === false) return;
      const result = api.load(text, false, true);
      loaded.textContent = result.message;
    } catch (err) {
      if (generation === readGeneration) {
        loaded.textContent = 'Could not read ' + selected.name + '. ' + err.message;
      }
    } finally {
      if (generation === readGeneration) options?.onFileRead?.(false);
    }
  });

  // The tab that opens this pane carries the count.
  const tabId = element.getAttribute && element.getAttribute('aria-labelledby');
  const tab = (options && options.tab) || (tabId ? element.ownerDocument.getElementById(tabId) : null);
  const badge = tab ? el('span', { class: 'badge', text: '0', title: 'Marks drawn' }) : null;
  if (tab && badge) tab.appendChild(badge);

  function render() {
    clear(list);
    const marks = api.marks;
    for (const m of marks) {
      const kind = m.kind === 'area' ? m.shape : m.kind;
      const plane = m.z_index === undefined ? '' : 'Fiji Z plane ' + (m.z_index + 1);
      const note = m.note || (m.track_ids?.length === 1 ? 'track ' + m.track_ids[0]
        : m.track_ids?.length ? m.track_ids.length + ' tracks' : '');
      const row = el('button', {
        class: 'mt-mark-row', type: 'button', 'data-mt-mark-row': m.id,
        'aria-pressed': m.id === api.pickedId ? 'true' : 'false',
        title: api.planeMessage(m) || (m.frame === null ? 'Pick ' + m.id : 'Go to frame ' + m.frame + ' and pick ' + m.id),
      }, [
        el('span', { class: 'mt-c-id', text: m.id }),
        el('span', { class: 'mt-c-kind', text: kind }),
        el('span', { class: 'mt-c-frame', text: m.frame === null ? 'Show mark' :
          api.planeMessage(m) || timelineFrameAtSource(api.model, m.frame) < 0 ? 'Frame ' + m.frame + ' unavailable' : 'Go to frame ' + m.frame }),
        el('span', { class: 'mt-c-note', text: [plane, note].filter(Boolean).join(' · ') }),
        // The whole block, for a host's pointing tool that reads element text.
        el('span', { class: 'sr-only', text: '\n' + markBlock(m, api.movieName, api.model.resultId || null) }),
      ]);
      row.addEventListener('click', () => api.show(m.id));
      list.appendChild(el('li', {}, [row]));
    }
    empty.hidden = marks.length > 0;
    list.hidden = !marks.length;
    copyJson.disabled = !marks.length;
    save.disabled = saving || (!marks.length && !api.hasUnsavedMarks);
    backup.textContent = api.hasUnsavedMarks ? 'Unsaved changes' : marks.length ? 'Marks backed up' : '';
    backup.hidden = !backup.textContent;
    save.hidden = !options?.saveFile;
    del.disabled = !api.pickedId;
    if (badge) badge.textContent = String(marks.length);
  }
  api.on('change', render);
  render();

  const head = el('div', { class: 'mt-marks-head' }, [
    el('span', { class: 'mt-c-id', text: 'Mark' }), el('span', { class: 'mt-c-kind', text: 'Kind' }),
    el('span', { class: 'mt-c-frame', text: 'Frame' }), el('span', { class: 'mt-c-note', text: 'Note' }),
  ]);
  const panel = el('div', { class: 'mt-marks-panel' }, [
    el('div', { class: 'mt-marks-actions' }, [save, open, file, clipboard, del]),
    backup, clipboardActions, pasteBox, loaded, empty, head, list,
  ]);
  api.on('change', () => { head.hidden = !api.marks.length; });
  head.hidden = !api.marks.length;
  element.appendChild(panel);
  return panel;
}

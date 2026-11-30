// Run with node --test viewer/marks-drawing-check.mjs. No browser required.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { areaGrowthRate, areaMarkContains, areaPixelCount, macroSelection, readMarksPaste } from './src/marks.js';
import { buildModel } from './src/model.js';
import { createMarksLayer, createOverlay } from './src/overlay.js';
import { createMarks, mountMarksPanel } from './src/tools.js';

class Element {
  children = [];
  attributes = {};
  listeners = {};
  style = {};
  get firstChild() { return this.children[0]; }
  appendChild(child) { this.children.push(child); }
  append(...children) { this.children.push(...children); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  addEventListener(kind, fn) { this.listeners[kind] = fn; }
  removeEventListener() {}
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name]; }
  remove() {}
  focus() {}
  find(predicate) {
    if (predicate(this)) return this;
    for (const child of this.children) {
      const found = child.find?.(predicate);
      if (found) return found;
    }
    return null;
  }
}
globalThis.document = {
  createElement: () => new Element(), createTextNode: (text) => text,
  addEventListener() {}, removeEventListener() {},
};
globalThis.window = { addEventListener() {}, removeEventListener() {} };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' });
globalThis.Path2D = class { moveTo() {} lineTo() {} arc() {} };

const currentId = 'sha256:' + 'b'.repeat(64);
const otherId = 'sha256:' + 'a'.repeat(64);

function track(id, coords) {
  const points = coords.map(([frame, y_px, x_px, gap = false]) => ({ frame, y_px, x_px, gap, det_id: -1 }));
  const gaps = points.filter((p) => p.gap).length;
  return { id, points, start_frame: points[0].frame, end_frame: points.at(-1).frame,
    n_points: points.length - gaps, n_gaps: gaps };
}

function page(t, { frame = 1, load, shifts, tracks = [], viewer, adaptation, sha256, zReduction } = {}) {
  const result = {
    schema: 'mtrack.result.v1',
    mtrack_version: 'test',
    generated_at: '2026-11-20T00:00:00Z',
    source: { filename: 'source.npy', sha256, channel: 0, z_reduction: zReduction, n_frames: 3, height_px: 42, width_px: 90,
      calibration_source: 'user', frame_interval_s: 2, pixel_size_um: 0.2 },
    params: { load, preprocess: shifts && { drift: { applied: true, cumulative_shift_yx_px: shifts } },
      viewer },
    qc: { flags: adaptation ? [{ code: 'viewer_frames_subsampled', level: 'info', message: 'Subsampled.' }] : [],
      viewer_adaptation: adaptation },
    summary: { n_tracks: tracks.length, n_tracks_analysed: tracks.length, n_detections: 0,
      min_track_length_frames: null },
    result_id: currentId,
    tracks,
  };
  const model = buildModel(JSON.parse(JSON.stringify({ schema: 'mtrack.viewer.v1', result })));
  const arcs = [];
  const rectangles = [];
  const widths = [];
  const canvas = { getContext: () => new Proxy({
    arc: (x, y) => arcs.push([y, x]),
    fillRect: (...box) => rectangles.push(box),
    stroke() { widths.push(this.lineWidth); },
    measureText: () => ({ width: 20 }),
  }, { get: (ctx, key) => ctx[key] ?? (() => {}) }) };
  const view = { sx: (x) => x, sy: (y) => y, cssW: 90, cssH: 42, imgRect: { visible: false } };
  const layer = createMarksLayer(canvas, model, view);
  const overlay = createOverlay(canvas, model, view);
  const stageEl = new Element();
  const sync = () => {
    layer.state.frame = stage.frame;
    overlay.state.frame = stage.frame;
    overlay.draw();
  };
  const stage = { frame, marks: layer, markHooks: {}, overlay, view,
    renderMarks() {}, renderLegend() {}, onRender: () => () => {} };
  const seeks = [];
  sync();
  const marks = createMarks({ model, stage, stageEl, seek(f) { seeks.push(f); stage.frame = f; sync(); } });
  stageEl.clientWidth = 500;
  stageEl.clientHeight = 400;
  stageEl.getBoundingClientRect = () => ({ top: 0, left: 0, right: 500, bottom: 400 });
  t.after(() => marks.destroy());
  return { marks, stage, layer, overlay, seeks, arcs, rectangles, widths,
    advance(f) { stage.frame = f; sync(); } };
}

function sidecar(marks, result_id = otherId) {
  return JSON.stringify({ schema: 'mtrack.marks.v1', movie: { name: 'source.npy' }, result_id, marks });
}

test('Fiji marks keep their Z and frame through a copy and draw only on the tracked plane', (t) => {
  const { marks, stage, layer, seeks } = page(t, {
    load: { source_n_z_planes: 4, source_z_index: 1 }, zReduction: 1,
    tracks: [track(8, [[0, 13, 45], [1, 13, 45], [2, 13, 45]])],
  });
  const point = { kind: 'point', frame: 1, points_yx: [[13, 45]] };
  assert.equal(marks.load(sidecar([
    { ...point, id: 'Far', z_index: 2, track_ids: [8] },
    { ...point, id: 'Here', z_index: 1 },
  ], currentId)).ok, true);
  assert.deepEqual(layer.state.marks.map(mark => mark.id), ['Here']);
  assert.equal(marks.openingMark().id, 'Here');
  assert.match(marks.chatText(), /frame 1 \(Fiji 2\), 2\.0 s, Fiji Z plane 3/u);
  assert.deepEqual(readMarksPaste(marks.chatText()).marks.map(({ z_index, track_ids }) => [z_index, track_ids]),
    [[2, undefined], [1, [8]]]);
  assert.match(marks.imagejText(), /Stack\.setPosition\(1, 3, 2\);/u);
  marks.show('Far');
  assert.equal(marks.reply, 'Fiji Z plane 3 is outside this view of Fiji Z plane 2.');
  assert.deepEqual(seeks, []);
  assert.equal(stage.overlay.state.area, null);
  marks.show('Here');
  assert.deepEqual(seeks, [1]);
});

test('copied marks retain movie identity and refuse another movie of the same name', (t) => {
  const checksum = 'a'.repeat(64);
  const original = page(t, { sha256: 'sha256:' + checksum });
  original.stage.markHooks.commit({ kind: 'point', points_yx: [[13, 45]] });
  const copied = original.marks.serialize();
  assert.equal(JSON.parse(copied).movie.sha256, checksum);
  assert.equal(page(t, { sha256: checksum }).marks.load(copied).ok, true);
  const other = page(t, { sha256: 'b'.repeat(64) });
  assert.deepEqual(other.marks.load(copied), {
    ok: false, message: 'These marks were drawn on another movie of the same name.',
  });
  assert.equal(other.marks.marks.length, 0);
  const legacy = page(t);
  assert.equal(legacy.marks.load(copied).ok, false);
  assert.equal(legacy.marks.load(sidecar(JSON.parse(copied).marks)).ok, true);
});

test('a marks file must omit track_ids or give an array', () => {
  const point = { id: 'point', kind: 'point', frame: 1, points_yx: [[13, 45]] };
  assert.throws(() => readMarksPaste(sidecar([{ ...point, track_ids: null }])),
    { message: 'marks[0].track_ids must be an array' });
  assert.equal(readMarksPaste(sidecar([point])).marks.length, 1);
  assert.equal(readMarksPaste(sidecar([{ ...point, track_ids: [] }])).marks.length, 1);
});

test('picked polygons keep vertex handles up to 24 corners and retain every outline point', (t) => {
  for (const size of [24, 25]) {
    const { marks, layer, rectangles, widths } = page(t);
    const points = Array.from({ length: size }, (_, i) => {
      const angle = 2 * Math.PI * i / size;
      return [20 + 10 * Math.sin(angle), 45 + 15 * Math.cos(angle)];
    });
    const polygon = { id: 'outline', kind: 'area', shape: 'polygon', frame: 1, points_yx: points };
    assert.equal(marks.load(sidecar([polygon])).ok, true);
    rectangles.length = widths.length = 0;
    layer.draw();
    const unpickedWidth = widths.at(-1);
    marks.pick(polygon.id);
    rectangles.length = widths.length = 0;
    layer.draw();
    // The label is the one filled rectangle common to both outlines.
    assert.equal(rectangles.length, size === 24 ? 2 * size + 1 : 1);
    assert.ok(widths.at(-1) > unpickedWidth);
    assert.deepEqual(layer.hit(points[0][1], points[0][0]), { id: polygon.id, vertex: size === 24 ? 0 : -1 });
    assert.deepEqual(JSON.parse(marks.serialize()).marks[0].points_yx, points);
  }
});

const selectedFrames = { source_frame_indices: [2, 4, 6], source_n_frames: 9, frame_range: [2, 7, 2] };

test('R1 stores, displays, copies and seeks a mark in source frames', (t) => {
  const { marks, stage, layer, seeks, advance } = page(t, {
    load: selectedFrames, tracks: [track(7, [[1, 13, 45]])],
  });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 45]] });
  assert.equal(mark.frame, 4);
  assert.equal(mark.time_s, 4);
  assert.deepEqual(mark.track_ids, [7]);
  assert.equal(layer.visible(mark), true);
  assert.match(marks.chatText(), /frame 4 \(Fiji 5\), 4.0 s/);
  assert.match(marks.imagejText(), /Stack\.setFrame\(5\);/);
  assert.match(marks.requestText('open'), /frame 4 \(Fiji 5\)/);
  assert.match(marks.requestText('open'), /pass the path on the "Marks file:" line as marks_path to mt_export/);

  advance(2);
  assert.equal(layer.screenBox(mark.id), null);
  const panel = mountMarksPanel(new Element(), marks);
  const row = panel.find((el) => el.getAttribute('data-mt-mark-row') === mark.id);
  assert.equal(row.find((el) => el.className === 'mt-c-frame').textContent, 'Go to frame 4');
  row.listeners.click();
  assert.deepEqual(seeks, [1]);
  assert.equal(layer.visible(mark), true);

  assert.equal(marks.load(marks.serialize()).ok, true);
  assert.equal(marks.load(sidecar([{ id: 'off', kind: 'point', frame: 8, points_yx: [[2, 3]] }])).ok, true);
  marks.show('off');
  assert.deepEqual(seeks, [1]);
  assert.equal(layer.screenBox('off'), null);
  assert.equal(marks.load(sidecar([{ id: 'past', kind: 'point', frame: 9, points_yx: [[2, 3]] }])).ok, false);
});

test('R1 composes sparse frame maps and drift rows with viewer image subsampling', (t) => {
  const adaptation = { frame_stride: 2, source_result_id: otherId, n_source_frames: 5, n_encoded_frames: 3 };
  const { marks, stage, seeks } = page(t, {
    adaptation, viewer: { ...adaptation, frames_remapped: true },
    load: { source_frame_indices: [3, 5, 8, 9, 14], source_n_frames: 15 },
    shifts: [[0, 0], [0, 2], [0, 7], [0, 9], [0, 12]],
  });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[15, 13]] });
  assert.equal(mark.frame, 8);
  assert.equal(mark.time_s, 8);
  assert.deepEqual(mark.points_yx, [[15, 20]]);
  marks.show(mark.id);
  assert.deepEqual(seeks, [1]);
});

test('R1 uses the saved slice when a legacy result has no source frame map', (t) => {
  const { stage, layer } = page(t, { load: { frame_range: [-7, -2, 2], source_n_frames: 9 } });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 45]] });
  assert.equal(mark.frame, 4);
  assert.equal(mark.time_s, 4);
  assert.equal(layer.visible(mark), true);
});

test('marks files round-trip and concurrent edits stay unsaved', async (t) => {
  const { marks } = page(t);
  const point = { id: 'm1', kind: 'point', frame: 1, points_yx: [[3, 4]], note: 'original' };
  marks.load(sidecar([point], currentId));
  let sent;
  let finish;
  const panel = mountMarksPanel(new Element(), marks, { saveFile(text) {
    sent = text;
    return new Promise(resolve => { finish = resolve; });
  } });
  const button = panel.find(el => el.textContent === 'Save marks…');
  const pending = button.listeners.click();
  marks.load(sidecar([{ ...point, note: 'edited while saving' }], currentId));
  finish({ saved: true, sentence: 'Downloaded marks.json.' });
  await pending;
  assert.equal(marks.hasUnsavedMarks, true);
  assert.equal(marks.undo(), true);
  assert.equal(marks.hasUnsavedMarks, false);

  const fresh = page(t).marks;
  const newPanel = mountMarksPanel(new Element(), fresh);
  const file = newPanel.find(el => el.getAttribute('aria-label') === 'Open marks file');
  file.files = [{ name: 'marks.json', text: async () => sent }];
  await file.listeners.change();
  assert.equal(fresh.serialize(), sent);
  assert.equal(fresh.hasUnsavedMarks, false);
  fresh.load(sidecar([{ ...point, note: 'my unsaved note' }], currentId));
  await file.listeners.change();
  assert.deepEqual(fresh.marks.map(m => m.note), ['my unsaved note', 'original']);
  assert.equal(fresh.hasUnsavedMarks, true);
  await file.listeners.change();
  assert.deepEqual(fresh.marks.map(m => m.note), ['my unsaved note', 'original']);
});

test('drawn and pasted marks use the recorded time of the original movie frame', (t) => {
  const { marks, stage } = page(t, { load: {
    ...selectedFrames, source_frame_times_s: [0, 2.6, 5.2, 7.8, 10.4, null, 14.6, 16.1, 17.4],
  } });
  const drawn = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 45]] });
  assert.equal(drawn.frame, 4);
  assert.equal(drawn.time_s, 10.4);
  assert.match(marks.chatText(), /frame 4 \(Fiji 5\), 10\.4 s/);

  const pasted = 'mtrack mark pasted · source.npy\nframe 4 (Fiji 5), 4.0 s · point x 12.0, y 10.0 px';
  assert.equal(marks.load(pasted).ok, true);
  assert.equal(marks.marks.find((m) => m.id === 'pasted').time_s, 10.4);
  assert.match(marks.chatText(['pasted']), /frame 4 \(Fiji 5\), 10\.4 s/);

  const missing = { id: 'missing', kind: 'point', frame: 5, points_yx: [[10, 12]] };
  assert.equal(marks.load(sidecar([missing])).ok, true);
  assert.equal(marks.marks.find((m) => m.id === 'missing').time_s, 5);
});

test('R2 writes, draws, hit-tests and picks tracks with the frame shift', (t) => {
  const { marks, stage, layer, arcs, advance } = page(t, {
    shifts: [[0, 0], [-2, 10], [1.25, 20]], tracks: [
      track(7, [[1, 13, 35]]),
      track(8, [[0, 12, 40], [1, 13, 35, true], [2, 12, 40]]),
    ],
  });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 35]] });
  assert.deepEqual(mark.points_yx, [[11, 45]]);
  assert.deepEqual(mark.track_ids, [7]);
  assert.match(marks.chatText(), /point x 45.0, y 11.0 px/);
  layer.draw();
  assert.ok(arcs.some(([y, x]) => y === 13 && x === 35));
  assert.deepEqual(layer.hit(35, 13), { id: mark.id, vertex: -1 });
  // A track under the point wins the click; the point is picked by its label or row.
  assert.equal(layer.hit(35, 13, () => true), null);
  assert.equal(layer.hit(45, 11), null);
  assert.equal(layer.screenBox(mark.id).x0, 26);

  const outline = [[10, 43], [10, 48], [14, 48], [14, 43]];
  assert.equal(marks.load(sidecar([{ id: 'area', kind: 'area', frame: null,
    shape: 'rectangle', points_yx: outline }])).ok, true);
  assert.deepEqual(marks.marks.find((m) => m.id === 'area').track_ids, [7]);
  advance(2);
  assert.equal(layer.hit(23, 9)?.id, 'area');
  assert.equal(layer.screenBox('area').y0, 4.75);
});

test('a picked point over a track can be grabbed for a drag and the move can be undone', (t) => {
  const { marks, stage, layer, overlay } = page(t, { tracks: [track(7, [[1, 13, 35]])] });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 35]] });
  marks.pick(null);
  assert.equal(layer.hitPickedPoint(35, 13), null);
  marks.pick(mark.id);
  const trackUnder = (x, y) => !!overlay.hitTest(x, y, 8);
  assert.equal(layer.hit(35, 13, trackUnder), null);
  const grab = layer.hitPickedPoint(35, 13);
  assert.deepEqual(grab, { id: mark.id, vertex: -1 });
  stage.markHooks.move(grab.id, [[16, 40]]);
  assert.deepEqual(marks.marks[0].points_yx, [[16, 40]]);
  assert.equal(marks.undo(), true);
  assert.deepEqual(marks.marks[0].points_yx, [[13, 35]]);
});

test('R3 re-picks tracks on their own frames for both sidecars and text', (t) => {
  const { marks, stage } = page(t, {
    frame: 0, tracks: [track(7, [[0, 13, 45]]), track(12, [[1, 13, 45]])],
  });
  const point = { id: 'p', kind: 'point', frame: 1, points_yx: [[13, 45]], track_ids: [7], note: 'Check it.' };
  const outside = { ...point, id: 'q', points_yx: [[35, 75]] };
  const area = { id: 'a', kind: 'area', shape: 'rectangle', frame: 1,
    points_yx: [[12, 44], [12, 47], [15, 47], [15, 44]], track_ids: [7] };
  const loaded = marks.load(sidecar([point, outside, area]));
  assert.equal(loaded.ok, true);
  assert.match(loaded.message, /They name another result of this movie/);
  assert.deepEqual(marks.marks[0], { ...point, time_s: 2, track_ids: [12] });
  assert.equal(marks.marks[1].track_ids, undefined);
  assert.deepEqual(marks.marks[2].track_ids, [12]);
  assert.equal(stage.frame, 0);
  assert.match(marks.chatText(['p']), /result bbbbbbbbbbbb\n.*track 12\nnote: Check it\./);
  assert.equal(marks.load('mtrack mark p · source.npy · result aaaaaaaaaaaa\n' +
    'frame 1 (Fiji 2) · point x 45.0, y 13.0 px · track 7\nnote: Check it.').ok, true);
  assert.deepEqual(marks.marks[0].track_ids, [12]);
  assert.equal(marks.load(sidecar([point], 'b'.repeat(12))).ok, true);
  assert.deepEqual(marks.marks[0].track_ids, [7]);
  assert.equal(marks.load(sidecar([point], currentId.slice(0, 19) + 'a'.repeat(52))).ok, true);
  assert.deepEqual(marks.marks[0].track_ids, [12]);
});

test('a pasted one-column Fiji rectangle keeps its pixels and copy text', (t) => {
  const { marks, layer } = page(t, { tracks: [
    track(7, [[1, 13, 12]]), track(8, [[1, 13, 13]]),
  ] });
  const shape = 'rectangle x 12.0 to 12.0, y 10.0 to 20.0 px';
  const text = 'mtrack mark m1 · source.npy\nframe 1 (Fiji 2) · ' + shape;
  assert.equal(marks.load(text).ok, true);
  assert.deepEqual(marks.marks[0].track_ids, [7]);
  assert.ok(marks.chatText().includes(shape));
  assert.match(marks.imagejText(), /makeRectangle\(12, 10, 1, 11\)/);
  assert.equal(layer.screenBox('m1').x0, 7.5);
});

test('rectangle corners trace the boundary from any corner in either direction', () => {
  const read = (points_yx) => readMarksPaste(sidecar([
    { id: 'box', kind: 'area', shape: 'rectangle', frame: null, points_yx },
  ]));
  const corners = [[2, 2], [2, 3], [3, 3], [3, 2]];
  for (let start = 0; start < corners.length; start++) {
    const rotated = corners.slice(start).concat(corners.slice(0, start));
    for (const order of [rotated, rotated.slice().reverse()]) {
      assert.deepEqual(read(order).marks[0].points_yx, order);
    }
  }
  assert.throws(() => read([[2, 2], [3, 3], [2, 3], [3, 2]]),
    /must trace the four corners of an axis-aligned rectangle/);
});

test('point attribution ranks observed comets within three source pixels on the mark frame', (t) => {
  const { marks, stage, overlay } = page(t, {
    load: selectedFrames, shifts: [[0, 0], [-2, 10], [0, 0]],
    tracks: [track(2, [[1, 16, 35]]), track(5, [[1, 13, 38.1]]),
      track(7, [[0, 13, 35]]), track(9, [[1, 13, 36]]), track(11, [[1, 13, 34]])],
  });
  const mark = stage.markHooks.commit({ kind: 'point', points_yx: [[13, 35]] });
  assert.deepEqual(mark.track_ids, [9, 11, 2]);
  overlay.state.showTails = false;
  assert.equal(marks.load(sidecar([{ ...mark, track_ids: [] }], currentId)).ok, true);
  assert.deepEqual(marks.marks[0].track_ids, [9, 11, 2]);
});

test('area growth counts eligible segments from fully contained tracks, independent of the mark frame', () => {
  const growth = (speedUmMin, options = {}) => ({ kind: 'growth', speedUmMin, ...options });
  const tr = (xs, gaps, segments, status = 'unreviewed') => ({ n: xs.length, xs, ys: xs.map(() => 11), gaps, segments, status });
  const model = { width: 20, height: 20, tracks: [
    tr([9.5, 3, 12.49], [0, 1, 0], [growth(5), growth(10), growth(80, { backward: true })]),
    tr([11], [0], [growth(6, { countsForRate: true }), growth(90, { countsForRate: false }), growth(NaN), growth(75, { kind: 'shrink' })]),
    tr([11, 12.5], [0, 0], [growth(70)]),
    tr([11], [1], [growth(50)]),
    tr([11], [0], [growth(60)], 'rejected'),
  ] };
  const mark = { shape: 'rectangle', frame: 1, points_yx: [[10, 10], [10, 12], [12, 12], [12, 10]] };
  assert.deepEqual(areaGrowthRate(model, mark), { median: 6, n: 3 });
  assert.deepEqual(areaGrowthRate(model, { ...mark, frame: null }), { median: 6, n: 3 });
});

const cases = JSON.parse(readFileSync(new URL('fixtures/marks-area-edges.json', import.meta.url), 'utf8'));
for (const { name, shape, points_yx, mask, macro_rectangle } of cases) {
  test('R8 ' + name, () => {
    let polygon = points_yx;
    // Fiji ovals arrive as polygons, using imagej.roi_polygon's 256 vertices.
    if (shape === 'oval') {
      const [[y0, x0], [y1, x1]] = points_yx;
      polygon = Array.from({ length: 256 }, (_, i) => {
        const angle = i * Math.PI / 128;
        return [(y0 + y1) / 2 + (y1 - y0) / 2 * Math.sin(angle),
          (x0 + x1) / 2 + (x1 - x0) / 2 * Math.cos(angle)];
      });
    }
    for (const vertices of [polygon, polygon.slice().reverse()]) {
      const mark = { kind: 'area', shape: shape === 'rectangle' ? shape : 'polygon', points_yx: vertices };
      const h = mask.length;
      const w = mask[0].length;
      const actual = mask.map((row, y) => Array.from(row, (_, x) => Number(areaMarkContains(mark, y, x, h, w))).join(''));
      assert.deepEqual(actual, mask);
      assert.equal(areaPixelCount(mark, h, w), mask.join('').replaceAll('0', '').length);
      if (macro_rectangle) {
        const macro = macroSelection(mark);
        assert.equal(macro, 'makeRectangle(' + macro_rectangle.join(', ') + ');');
        const [left, top, width, height] = macro_rectangle;
        const filled = mask.map((row, y) => Array.from(row, (_, x) =>
          Number(x >= left && x < left + width && y >= top && y < top + height)).join(''));
        assert.deepEqual(filled, actual);
      }
    }
  });
}

test('the Fiji referee rectangle includes the final row and column', () => {
  const mark = { kind: 'area', shape: 'rectangle', points_yx: [[60, 40], [60, 220], [300, 220], [300, 40]] };
  assert.equal(macroSelection(mark), 'makeRectangle(40, 60, 181, 241);');
  assert.equal(181 * 241, 43621);
});

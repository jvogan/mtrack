#!/usr/bin/env node
// Check that the derived-value marker identifies statistics the viewer
// calculates for omitted values or geometry edits. A complete document and
// verdict-only edits retain the document's measurements. Undo restores them.
//
// The primary fixture gives a zig-zag track a document speed of 40.00 µm/min
// and a derived speed of 60.00 µm/min. The difference exposes accidental
// recomputation. Speed SD and MSD exponent cannot be derived by the viewer.
//
// Run against a supplied artifact as well when one is available.
// Use --require-real-artifacts to fail if no usable artifact is found. This
// script tests viewer/src. Browser smoke tests cover the embedded bundle.
//
// Usage:
//   node viewer/curation-stats-check.mjs [--require-real-artifacts] [viewer.html | bundle.json]

import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildModel } from './src/model.js';
import { createCuration, curationTracksCsv, groundTruthDoc } from './src/curate.js';
import { tracksCsv } from './src/table.js';
import { scopedSegmentsCsv, scopedSummaryCsv, scopedTracks } from './src/exports.js';
import { growthRatesText, statsTableText } from './src/panels.js';
// A namespace, so the population cases below still run, and fail by name,
// against a source without `shownRateBlock`.
import * as resultJs from './src/result.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

/** Every statistic the track table renders, plus the two counts beside them. */
const KEYS = [
  'duration_s', 'displacement_um', 'path_length_um', 'straightness',
  'mean_speed_um_min', 'speed_sd_um_min', 'direction_rad', 'msd_alpha',
  'n_points', 'n_gaps',
];

/** The keys `deriveMissingStats` will fill in. `speed_sd_um_min` and
 *  `msd_alpha` are deliberately absent — the viewer refuses to derive those. */
const DERIVABLE = [
  'duration_s', 'displacement_um', 'path_length_um', 'straightness',
  'mean_speed_um_min', 'direction_rad',
];

const problems = [];
const notes = [];
function fail(msg) { problems.push(msg); }

/* ── the fixture ───────────────────────────────────────────────────── */

// 1 px = 1 µm and 1 frame = 1 s, so every expected number below is readable by
// hand rather than being whatever the arithmetic happened to produce.
const PX_UM = 1.0;
const DT_S = 1.0;

/** A zig-zag: it advances 1 px in x per frame and swings between y=0 and y=3,
 *  so its path length is far longer than its net displacement. That gap is what
 *  makes a re-derivation obvious instead of a 1e-6 rounding difference. */
function zigzag(n) {
  const pts = [];
  for (let f = 0; f <= n; f++) {
    pts.push({ frame: f, y_px: (f % 2) * 3, x_px: f, det_id: f, gap: false });
  }
  return pts;
}

/** A bundle with one track per spec. `stats: null` means the document supplies
 *  nothing derivable; otherwise the spec's keys are merged onto the track. */
function fixture(perTrack) {
  return {
    schema: 'mtrack.viewer.v1',
    result: {
      schema: 'mtrack.result.v1',
      mtrack_version: '0.1.1',
      generated_at: '2026-07-27T12:00:00Z',
      source: {
        pixel_size_um: PX_UM,
        frame_interval_s: DT_S,
        calibration_source: 'user',
        width_px: 64,
        height_px: 64,
        n_frames: 24,
        channel: 0,
      },
      params: { dynamics: { comet_mode: false } },
      tracks: perTrack.map((spec, i) => {
        const points = zigzag(spec.n === undefined ? 10 : spec.n);
        const t = {
          id: i,
          start_frame: points[0].frame,
          end_frame: points[points.length - 1].frame,
          n_points: points.length,
          n_gaps: 0,
          points,
          segments: [{
            kind: 'growth',
            start_frame: points[0].frame,
            end_frame: points[points.length - 1].frame,
            duration_s: points[points.length - 1].frame - points[0].frame,
            length_um: 1.0,
            speed_um_min: 6.0,
            r2: 0.9,
          }],
        };
        return Object.assign(t, spec.stats || {});
      }),
      summary: {
        n_detections: 0,
        n_tracks: perTrack.length,
        n_tracks_analysed: perTrack.length,
        min_track_length_frames: 1,
      },
      qc: { flags: [] },
      detections: [],
    },
  };
}

/** Statistics deliberately unlike anything endpoint derivation would produce.
 *  From `zigzag(10)` the viewer would derive duration 10.0 s, displacement
 *  10.00 µm, path 31.62 µm, straightness 0.316, speed 60.00 µm/min and
 *  direction 0.000 rad — so every key below differs, most of them grossly. */
const COMPLETE = {
  duration_s: 10.0,
  displacement_um: 7.15,
  path_length_um: 22.22,
  straightness: 0.321,
  mean_speed_um_min: 40.0,
  speed_sd_um_min: 3.75,
  direction_rad: 0.125,
  msd_alpha: 1.42,
};

const opts = { now: () => '2026-01-01T00:00:00Z', readPatch: () => null };

/* ── helpers ───────────────────────────────────────────────────────── */

function snapshot(model) {
  return new Map(model.tracks.map((t) => [t.id, {
    ...t.stats, derived: t.stats.derived.slice(),
  }]));
}

/** Statistics that moved between `before` and now, as readable strings.
 *  NaN-vs-number counts as a change: a real value becoming an em-dash is the
 *  loudest form of this bug, and `NaN !== NaN` would hide it. */
function changed(before, tracks, skipIds) {
  const out = [];
  for (const t of tracks) {
    if (skipIds && skipIds.has(t.id)) continue;
    const b = before.get(t.id);
    if (!b) continue;
    for (const k of KEYS) {
      const a = b[k];
      const c = t.stats[k];
      if (Number.isFinite(a) !== Number.isFinite(c) || (Number.isFinite(a) && a !== c)) {
        out.push(`track ${t.id} ${k}: ${a} -> ${c}`);
      }
    }
    const bd = b.derived.join(',');
    const cd = t.stats.derived.join(',');
    if (bd !== cd) out.push(`track ${t.id} derived: [${bd}] -> [${cd}]`);
  }
  return out;
}

function some(list, n = 6) {
  return '\n    ' + list.slice(0, n).join('\n    ')
    + (list.length > n ? `\n    ...and ${list.length - n} more` : '');
}

/* ── case 1: a document that omits a statistic gets it marked ──────── */
// Deliberately independent of curation. This is the only coverage the marking
// path has: both artifacts this repo generates carry every derivable statistic,
// so both read zero derived tracks and would exercise none of this.
{
  const model = buildModel(fixture([
    { stats: COMPLETE },
    { stats: null },
    { stats: { ...COMPLETE, mean_speed_um_min: null } },
  ]));
  const [complete, empty, partial] = model.tracks;

  if (complete.stats.derived.length) {
    fail(`fixture track 0 supplies every statistic but the viewer marked `
      + `[${complete.stats.derived}] as derived`);
  }
  if (complete.stats.mean_speed_um_min !== COMPLETE.mean_speed_um_min) {
    fail(`fixture track 0 supplies mean_speed_um_min=${COMPLETE.mean_speed_um_min} but the `
      + `viewer reports ${complete.stats.mean_speed_um_min}`);
  }

  // The table shows direction in degrees on the picture: 0.125 rad with y down
  // is 7.16° clockwise, so 352.84° anticlockwise from the right.
  if (!(Math.abs(complete.stats.display_direction_deg - (360 - (0.125 * 180) / Math.PI)) < 1e-9)) {
    fail(`direction_rad 0.125 shows as ${complete.stats.display_direction_deg}°, not 352.84°`);
  }

  // The header names what another tool supplied: tracks imported whole are
  // tracks, named by their tracker; supplied spots are detections.
  const supplied = (link) => {
    const raw = fixture([{ stats: COMPLETE }]);
    raw.result.params.detect = { source: 'external', method: 'external', detector: { name: 'SpotTool' } };
    if (link) raw.result.params.link = link;
    return buildModel(raw).detector;
  };
  const imported = supplied({ method: 'external', source: 'external', tracker: { name: 'TrackMate' } });
  if (imported?.what !== 'Tracks' || imported?.name !== 'TrackMate') {
    fail(`imported tracks are named ${JSON.stringify(imported)}, not Tracks from TrackMate`);
  }
  const spots = supplied(null);
  if (spots?.what !== 'Detections' || spots?.name !== 'SpotTool') {
    fail(`supplied spots are named ${JSON.stringify(spots)}, not Detections from SpotTool`);
  }

  const unmarked = DERIVABLE.filter((k) => !empty.stats.derived.includes(k));
  if (unmarked.length) {
    fail(`fixture track 1 supplies no statistics at all, so the viewer must derive and mark `
      + `every derivable key — but did not mark: ${unmarked.join(', ')}`);
  }
  for (const k of ['speed_sd_um_min', 'msd_alpha']) {
    if (empty.stats.derived.includes(k)) {
      fail(`fixture track 1 marked ${k} as derived, but the viewer must refuse to derive it — `
        + `a net-displacement mean paired with a per-step spread is the incoherence an `
        + `em-dash exists to avoid`);
    }
    if (Number.isFinite(empty.stats[k])) {
      fail(`fixture track 1 supplied no ${k} but the viewer produced ${empty.stats[k]} `
        + `instead of leaving it blank`);
    }
  }
  // The derived speed must be the endpoint estimate, and visibly not the
  // document's 40.00 — that gap is what lets cases 2-4 see a regression at all.
  // Asserted rather than assumed: if the fixture's geometry drifts so that the
  // two happen to agree, every case below silently stops testing anything.
  const derivedSpeed = empty.stats.mean_speed_um_min;
  if (!(Math.abs(derivedSpeed - 60.0) < 1e-6)) {
    fail(`fixture track 1's derived mean speed is ${derivedSpeed}, expected 60.0 µm/min `
      + `(10 µm net displacement over 10 s); the fixture's geometry is not what this `
      + `check assumes and the other cases are weaker than they look`);
  }
  if (Math.abs(derivedSpeed - COMPLETE.mean_speed_um_min) < 1.0) {
    fail(`the fixture's derived speed (${derivedSpeed}) and its document speed `
      + `(${COMPLETE.mean_speed_um_min}) are too close to tell apart — a track silently `
      + `re-deriving would not move the number, so cases 2-4 would pass on a broken viewer`);
  }

  if (partial.stats.derived.join(',') !== 'mean_speed_um_min') {
    fail(`fixture track 2 omits only mean_speed_um_min, so exactly that key must be marked — `
      + `got [${partial.stats.derived}]`);
  }
  if (partial.stats.duration_s !== COMPLETE.duration_s) {
    fail(`fixture track 2 supplied duration_s=${COMPLETE.duration_s}; deriving one key must `
      + `not disturb the others, but it reports ${partial.stats.duration_s}`);
  }
  notes.push(`case 1: an omission is derived and marked — all-absent track marked `
    + `${empty.stats.derived.length}/6 derivable keys with SD and alpha left blank, `
    + `one-key-absent track marked exactly [${partial.stats.derived}], `
    + `complete track marked none`);
}

/* ── cases 2-4, over the fixture and over a real artifact ──────────── */

/** Run the curation invariants against one bundle. */
function curationCases(label, raw) {
  const load = () => buildModel(JSON.parse(JSON.stringify(raw)));

  /* 2. a non-geometric operation changes nothing and marks nothing */
  {
    const model = load();
    const baseline = snapshot(model);
    const markedAtLoad = model.tracks.filter((t) => t.stats.derived.length).length;
    const cur = createCuration(model, opts);
    const id = model.tracks[0].id;
    const segmentsBefore = JSON.stringify(model.trackById.get(id).segments);
    cur.toggleVerify(id);
    if (!model.curationPending) {
      fail(`[${label}] a pending status edit did not mark the original run summary as stale`);
    }

    const moved = changed(baseline, model.tracks);
    if (moved.length) {
      fail(`[${label}] verifying track ${id} changed ${moved.length} statistic(s) on tracks it `
        + `did not edit — a curator reading the table sees a different number than the `
        + `analysis reported:` + some(moved, 8));
    }
    const markedNow = model.tracks.filter((t) => t.stats.derived.length).length;
    if (markedNow > markedAtLoad) {
      fail(`[${label}] verifying track ${id} marked ${markedNow} of ${model.tracks.length} `
        + `tracks as carrying derived statistics, up from ${markedAtLoad} at document load. `
        + `Verifying changes no geometry, so the dagger now marks values the document `
        + `supplied and distinguishes nothing.`);
    }
    const editedNow = model.tracks.filter((t) => t.edited).map((t) => t.id);
    if (editedNow.length) {
      fail(`[${label}] verifying track ${id} flagged ${editedNow.length} track(s) as edited by `
        + `hand: ` + editedNow.slice(0, 10).join(', '));
    }
    if (JSON.stringify(model.trackById.get(id).segments) !== segmentsBefore) {
      fail(`[${label}] verifying track ${id} changed its phase measurements even though `
        + `status-only curation changed no geometry`);
    }
  }

  /* 3. a geometric edit IS marked, on exactly the tracks it touched.
     4. and undoing it restores the document's numbers. */
  {
    const model = load();
    const baseline = snapshot(model);
    const cur = createCuration(model, opts);
    // Split the longest track so both halves keep two points and derive geometry.
    const victim = model.tracks.slice().sort((a, b) => b.n - a.n)[0];
    const at = victim.frames[Math.floor(victim.n / 2)];
    // What the document carried for this track, which may be no phases at all:
    // a result Python already curated has none on a track whose geometry it
    // edited. Undo must restore exactly this, whatever it is.
    const victimSegments = JSON.stringify(victim.segments);
    const res = cur.splitTrack(victim.id, at);
    if (!res || !res.ok) {
      fail(`[${label}] could not split track ${victim.id} at frame ${at} to test the edited `
        + `case: ` + (res ? res.reason : 'no result'));
      return;
    }
    const touched = new Set([victim.id, res.newTrackId]);
    for (const id of touched) {
      const t = model.trackById.get(id);
      if (!t) { fail(`[${label}] split produced no track ${id}`); continue; }
      const unmarked = DERIVABLE.filter((k) => !t.stats.derived.includes(k));
      if (unmarked.length) {
        fail(`[${label}] track ${id} was rebuilt from split points — its document statistics `
          + `no longer describe it — but ${unmarked.join(', ')} carries no derived mark, so a `
          + `recomputed number is being presented as a measured one`);
      }
      if (!t.edited) fail(`[${label}] track ${id} was split but is not flagged as edited`);
      if (t.segments.length) {
        fail(`[${label}] split track ${id} still displays ${t.segments.length} stale phase `
          + `measurement(s) inherited from the pre-edit trajectory`);
      }
    }
    const spilled = changed(baseline, model.tracks, touched);
    if (spilled.length) {
      fail(`[${label}] splitting track ${victim.id} changed ${spilled.length} statistic(s) on `
        + `tracks it did not touch:` + some(spilled));
    }
    const strays = model.tracks.filter((t) => !touched.has(t.id) && t.stats.derived.length
      && !baseline.get(t.id).derived.length).map((t) => t.id);
    if (strays.length) {
      fail(`[${label}] splitting track ${victim.id} put a derived mark on ${strays.length} `
        + `untouched track(s): ` + strays.slice(0, 10).join(', '));
    }

    cur.undo();
    if (model.curationPending) {
      fail(`[${label}] undoing the only edit left the original run summary marked stale`);
    }
    const afterUndo = changed(baseline, model.tracks);
    if (afterUndo.length) {
      fail(`[${label}] undoing the split did not restore the document's statistics — `
        + `${afterUndo.length} differ:` + some(afterUndo));
    }
    const stillMarked = model.tracks.filter((t) => t.stats.derived.length
      && !baseline.get(t.id).derived.length).map((t) => t.id);
    if (stillMarked.length) {
      fail(`[${label}] undoing the split left a derived mark on ${stillMarked.length} `
        + `track(s): ` + stillMarked.slice(0, 10).join(', '));
    }
    if (JSON.stringify(model.trackById.get(victim.id).segments) !== victimSegments) {
      fail(`[${label}] undoing the split did not restore the document's phase measurements`);
    }
  }

  /* 2b. a document omission survives curation rather than being laundered
        into a measurement — the mirror of case 2. */
  {
    const stripped = JSON.parse(JSON.stringify(raw));
    for (const t of stripped.result.tracks) t.mean_speed_um_min = null;
    // A fixture that omits all path speeds must also omit their QC receipt, which counts
    // the raw measurements.
    if (stripped.result.qc) delete stripped.result.qc.path_speed_report;
    const model = buildModel(stripped);
    const atLoad = model.tracks.filter((t) => t.stats.derived.includes('mean_speed_um_min'));
    if (!atLoad.length) {
      fail(`[${label}] nulling mean_speed_um_min on every track left nothing marked derived at `
        + `load — this case is not testing what it claims to`);
      return;
    }
    const baseline = snapshot(model);
    const cur = createCuration(model, opts);
    cur.toggleVerify(model.tracks[0].id);
    const lost = model.tracks
      .filter((t) => baseline.get(t.id).derived.includes('mean_speed_um_min')
        && !t.stats.derived.includes('mean_speed_um_min')).map((t) => t.id);
    if (lost.length) {
      fail(`[${label}] entering curation cleared the derived mark from mean_speed_um_min on `
        + `${lost.length} track(s) whose document never carried it — a value the viewer worked `
        + `out has been laundered into a measurement: ` + lost.slice(0, 10).join(', '));
    }
    const moved = changed(baseline, model.tracks);
    if (moved.length) {
      fail(`[${label}] with mean_speed_um_min absent from the document, curation changed `
        + `${moved.length} statistic(s):` + some(moved));
    }
  }
  notes.push(`cases 2-4 over ${label}`);
}

/* Moving an interpolated gap coordinate turns it into a manual point. The old
   gap claim and any original phase fit must not survive the edit. */
{
  const raw = fixture([{ stats: COMPLETE, n: 10 }]);
  raw.result.tracks[0].points[4].gap = true;
  raw.result.tracks[0].points[4].det_id = -1;
  raw.result.tracks[0].n_points -= 1;
  raw.result.tracks[0].n_gaps = 1;
  const model = buildModel(raw);
  const cur = createCuration(model, opts);
  const moved = cur.movePoint(0, 4, 7.0, 4.0);
  if (!moved.ok) fail(`moving the gap fixture point was refused: ${moved.reason}`);
  const track = model.trackById.get(0);
  const index = Array.from(track.frames).indexOf(4);
  if (track.gaps[index] || track.detIds[index] !== -1) {
    fail('a human-moved linker interpolation still claims to be a gap or detector observation');
  }
  if (track.segments.length) {
    fail('moving a point left the original phase measurement visible as current');
  }
  notes.push('a moved gap becomes a manual point and geometry edits withhold stale phases');
}

// A fixture that is complete in places and not in others, so curation is
// exercised over both kinds of track in one document.
curationCases('fixture, 4 tracks', fixture([
  { stats: COMPLETE, n: 10 },
  { stats: COMPLETE, n: 14 },
  { stats: { ...COMPLETE, mean_speed_um_min: null }, n: 12 },
  { stats: null, n: 8 },
]));

/*
 * Reopen a curated result from its stored verdicts. A new verification must preserve
 * rejected tracks and their entries in the log's status map.
 */
{
  const raw = fixture([
    { stats: COMPLETE, n: 10 },
    { stats: COMPLETE, n: 10 },
  ]);
  raw.result.tracks[0].status = 'rejected';
  const model = buildModel(raw);
  const cur = createCuration(model, opts);
  cur.toggleVerify(1);
  const statuses = cur.doc('second pass').track_status;
  if (model.trackById.get(0).status !== 'rejected' || statuses['0'] !== 'rejected') {
    fail('reopening a curated result lost the existing rejected verdict');
  }
  if (model.trackById.get(1).status !== 'verified' || statuses['1'] !== 'verified') {
    fail('a second curation pass did not combine its verdict with persisted statuses');
  }
  notes.push('persisted verdicts survive a second curation pass');
}

/* ── edits that must change a verdict, a scope or an id ──────────────
   Each block pins one rule a one-line mutant of curate.js or exports.js broke
   while every other gate stayed green. */

const AT = '2026-01-01T00:00:00Z';
const twoTracks = () => buildModel(fixture([{ stats: COMPLETE, n: 10 }, { stats: COMPLETE, n: 10 }]));

/* A geometry edit withdraws a verification: the verdict was given for a
   trajectory that no longer exists (curation.py replays the same rule). */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  cur.toggleVerify(0);
  const del = cur.deletePoint(0, model.trackById.get(0).frames[1]);
  if (!del.ok) fail(`deleting a point of verified track 0 was refused: ${del.reason}`);
  const status = model.trackById.get(0).status;
  if (status !== 'unreviewed' || cur.doc('check').track_status['0'] === 'verified') {
    fail(`track 0 was verified and then lost a point, so its verification must be withdrawn; `
      + `its status is ${status}`);
  }
  notes.push('a geometry edit withdraws a verification');
}

/* A new edit after an undo empties the redo stack, or redo would bring back
   the undone edit on top of the new one. */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  cur.toggleVerify(0);
  cur.undo();
  cur.toggleReject(1);
  const depth = cur.redoDepth;
  const redone = cur.redo();
  if (depth !== 0 || redone !== null || cur.operations.length !== 1) {
    fail(`verify 0, undo, reject 1 must leave nothing to redo; redo depth was ${depth}, `
      + `redo() returned ${redone && redone.op}, and the log holds ${cur.operations.length} `
      + `operation(s)`);
  }
  notes.push('a new edit after undo clears the redo stack');
}

/* An assistant's verify_track is a proposal: the track stays unreviewed, and
   the saved log's status map must not call it verified. */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  cur.setOperations([
    { op: 'verify_track', track_id: 0, at: AT, author: { kind: 'assistant', name: 'Claude' } },
  ]);
  const status = model.trackById.get(0).status;
  const saved = cur.doc('check').track_status['0'];
  if (status !== 'unreviewed' || saved !== undefined || !cur.review.assistant_proposed_track_ids.includes(0)) {
    fail(`an assistant's verify_track on track 0 must load as a proposal: status ${status}, `
      + `saved track_status ${saved}, proposed ${JSON.stringify(cur.review.assistant_proposed_track_ids)}`);
  }
  notes.push("an assistant's verify_track loads as a proposal, not a person's verification");
}

/* Splitting a rejected track leaves both halves rejected. */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  cur.toggleReject(0);
  const split = cur.splitTrack(0, 5);
  if (!split.ok) fail(`splitting rejected track 0 at frame 5 was refused: ${split.reason}`);
  const head = model.trackById.get(0).status;
  const tail = split.ok ? model.trackById.get(split.newTrackId).status : 'missing';
  if (head !== 'rejected' || tail !== 'rejected') {
    fail(`splitting rejected track 0 must leave both halves rejected; head ${head}, tail ${tail}`);
  }
  notes.push('a split of a rejected track leaves both halves rejected');
}

/* A split after undo and redo of an earlier split takes the next id and is
   applied; reusing the redone id would make replay drop it. */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  const nBefore = model.tracks.length;
  const first = cur.splitTrack(0, 5);
  cur.undo();
  cur.redo();
  const second = cur.splitTrack(1, 5);
  const ids = [first.newTrackId, second.newTrackId];
  if (!first.ok || !second.ok || ids[1] !== ids[0] + 1 || model.tracks.length !== nBefore + 2
      || cur.problems.length) {
    fail(`split, undo, redo, split must give ids n and n+1 and two more tracks; ids `
      + `${JSON.stringify(ids)}, ${model.tracks.length - nBefore} more track(s), problems `
      + `${JSON.stringify(cur.problems)}`);
  }
  notes.push('a split after undo and redo takes the next id and is applied');
}

/* "Not rejected" holds no rejected track and as many tracks as are not
   rejected. */
{
  const model = twoTracks();
  const cur = createCuration(model, opts);
  cur.toggleReject(0);
  const kept = scopedTracks(model, 'non_rejected', new Set());
  const expected = model.tracks.filter((t) => t.status !== 'rejected').length;
  if (kept.some((t) => t.status === 'rejected') || kept.length !== expected || expected !== 1) {
    fail(`the non_rejected scope after rejecting track 0 holds ids `
      + `${JSON.stringify(kept.map((t) => t.id))}; expected only track 1`);
  }
  notes.push('the "Not rejected" scope leaves out rejected tracks');
}

/* After a geometry edit the summary CSV carries none of the run's rates: they
   describe the pre-edit geometry (the fail-closed rule). The fixture carries a
   run growth rate so the check has rows to remove. */
{
  const raw = fixture([{ stats: COMPLETE, n: 10 }, { stats: COMPLETE, n: 10 }]);
  raw.result.summary.growth_rate_um_min = {
    median: 6.0, mean: 6.0, sd: 1.0, n: 2, n_tracks_contributing: 2, iqr: [5.5, 6.5],
  };
  const model = buildModel(raw);
  const cur = createCuration(model, opts);
  const runRows = () => scopedSummaryCsv(model, model.tracks, 'all')
    .split('\n').filter((line) => line.includes(',python_run,')).length;
  const before = runRows();
  if (before === 0) fail('setup: the summary CSV of an unedited fixture has no python_run rows');
  cur.deletePoint(0, model.trackById.get(0).frames[1]);
  const after = runRows();
  if (after !== 0) {
    fail(`after a point was deleted the all-tracks summary CSV still carries ${after} `
      + `python_run row(s), computed over the geometry before the edit`);
  }
  notes.push(`a geometry edit removes the run's ${before} summary rows from the summary CSV`);
}

/* The summary CSV names a labelled-tip transition rate by the convention the
   result records. Under strict_transitions=false the per-minute value is
   entries into shrink from growth or pause per minute of growth or pause, and
   the shrink-exit rate counts exits to growth or pause: exporting them as
   catastrophe_per_growth_time_per_min and rescue_per_min named a growth-only
   statistic and a shrink->growth count that the numbers are not. A result
   without the field is not read as strict. */
for (const [label, dynamics, convention, want, banned] of [
  ['strict', { comet_mode: false, strict_transitions: true }, 'per minute of growth',
    { catastrophe_per_growth_time_per_min: 1.0, rescue_per_min: 0.5 },
    ['shrink_entry_per_growth_or_pause_time_per_min', 'shrink_exit_per_shrink_time_per_min']],
  ['permissive', { comet_mode: false, strict_transitions: false },
    'per minute of growth or pause',
    { shrink_entry_per_growth_or_pause_time_per_min: 0.2,
      shrink_exit_per_shrink_time_per_min: 0.5 },
    ['catastrophe_per_growth_time_per_min', 'rescue_per_min']],
  ['unrecorded-convention', { comet_mode: false }, 'per minute of growth',
    { shrink_entry_per_growth_time_per_min: 1.0, shrink_exit_per_shrink_time_per_min: 0.5 },
    ['catastrophe_per_growth_time_per_min', 'rescue_per_min']],
]) {
  const raw = fixture([{ stats: COMPLETE, n: 10 }]);
  const permissive = label === 'permissive';
  const value = permissive ? 0.2 : 1.0;
  Object.assign(raw.result.summary, {
    dynamics,
    catastrophe_freq_per_min: {
      upper: value, lower: value, point: value, excluding_border_terminations: value,
      calibration_ratio: null, convention,
    },
    catastrophe_freq_per_um: permissive ? { upper: null, lower: null } : { upper: 0.2, lower: 0.2 },
    rescue_freq_per_min: 0.5,
  });
  const model = buildModel(raw);
  const csv = scopedSummaryCsv(model, model.tracks, 'all');
  const rows = new Map(csv.trim().split('\n').slice(1)
    .filter((line) => line.includes(',python_run,'))
    .map((line) => line.split(','))
    .map((cells) => [cells[0], Number(cells[1])]));
  for (const [quantity, expected] of Object.entries(want)) {
    if (!rows.has(quantity) || Math.abs(rows.get(quantity) - expected) > 1e-12) {
      fail(`the ${label} summary CSV should carry ${quantity} = ${expected}; its run rows are `
        + JSON.stringify([...rows]));
    }
  }
  for (const quantity of banned) {
    if (rows.has(quantity)) {
      fail(`the ${label} summary CSV exports ${quantity}, a name its convention does not count`);
    }
  }
  // A labelled tip's per-length rate is one count: one row, never the two
  // comet estimator names.
  if ([...rows.keys()].some((quantity) => /_(unexplained_ends|backgap_linked)_per_um$/u.test(quantity))) {
    fail(`the ${label} summary CSV exports a labelled-tip per-length rate under comet estimator names: `
      + JSON.stringify([...rows.keys()]));
  }
  if (!permissive) {
    const perLength = label === 'strict'
      ? 'catastrophe_per_growth_length_per_um'
      : 'shrink_entry_per_growth_length_per_um';
    if (!rows.has(perLength) || Math.abs(rows.get(perLength) - 0.2) > 1e-12) {
      fail(`the ${label} summary CSV should carry ${perLength} = 0.2; its run rows are `
        + JSON.stringify([...rows]));
    }
  }
  // A pause-origin entry has no growth length as exposure, so the permissive
  // per-length rate is withheld and no row of any name may carry it.
  if (permissive && [...rows.keys()].some((quantity) => quantity.includes('per_growth_length'))) {
    fail('the permissive summary CSV exports a per-growth-length rate: '
      + JSON.stringify([...rows.keys()]));
  }
  notes.push(`the ${label} summary CSV names its transition rates `
    + Object.keys(want).join(', '));
}

/* The summary CSV follows `qc.trust` as the Summary tab does (docs/CONTRACT.md,
   "Trust per quantity"): the two statuses and their lines open the run rows,
   and a withheld or unmeasured quantity keeps its row with a blank value.
   Dynamicity follows the growth-rate status; the time in each state follows
   the event-rate status. A file without `qc.trust` is written as before. */
{
  const parseCsvLine = (line) => {
    const cells = [];
    let cell = '';
    let quoted = false;
    for (let i = 0; i < line.length; i += 1) {
      const c = line[i];
      if (quoted) {
        if (c === '"' && line[i + 1] === '"') { cell += '"'; i += 1; } else if (c === '"') quoted = false;
        else cell += c;
      } else if (c === '"') quoted = true;
      else if (c === ',') { cells.push(cell); cell = ''; } else cell += c;
    }
    cells.push(cell);
    return cells;
  };
  const GROWTH_LINE = 'Growth rate withheld: the linking distance, 2.0 µm, is shorter than one frame’s step at 20 µm/min, so "fast" comets were cut off.';
  const EVENTS_LINE = 'Comet-disappearance rates withheld: the linking distance cuts off fast comets.';
  const USABLE_EVENTS = 'Catastrophe rates usable: 0.5 per minute of growth.';
  const runSummary = {
    growth_rate_um_min: { median: 6.0, mean: 6.1, sd: 1.0, n: 4, n_tracks_contributing: 2, iqr: [5.5, 6.5] },
    shrink_rate_um_min: { median: 9.0, mean: 9.0, sd: 1.0, n: 2, n_tracks_contributing: 1, iqr: [8.5, 9.5] },
    dynamics: { comet_mode: false, strict_transitions: true },
    catastrophe_freq_per_min: {
      upper: 0.5, lower: 0.5, point: 0.5, excluding_border_terminations: 0.4,
      calibration_ratio: 1.25, convention: 'per minute of growth',
    },
    catastrophe_freq_per_um: { upper: 0.2, lower: 0.2 },
    rescue_freq_per_min: 0.3,
    dynamicity_um_min: 4.5,
    percent_time: { growth: 60, pause: 10, shrink: 30 },
  };
  const reason = { code: 'linking_too_permissive', source: 'flag', reason: 'The linking distance is too permissive.' };
  const trustOf = (growth, events) => ({
    growth_rate: growth === 'withheld'
      ? { status: 'withheld', blocking: [reason], caveats: [], line: GROWTH_LINE }
      : { status: 'usable', blocking: [], caveats: [], line: 'Growth rate usable: 6.0 µm/min.' },
    event_rates: events === 'withheld'
      ? { status: 'withheld', blocking: [reason], caveats: [], line: EVENTS_LINE }
      : { status: 'usable', blocking: [], caveats: [], line: USABLE_EVENTS },
    routine_notes: [],
  });
  const runRows = (trust) => {
    const raw = fixture([{ stats: COMPLETE, n: 10 }]);
    Object.assign(raw.result.summary, JSON.parse(JSON.stringify(runSummary)));
    if (trust) raw.result.qc.trust = JSON.parse(JSON.stringify(trust));
    const model = buildModel(raw);
    const csv = scopedSummaryCsv(model, model.tracks, 'all');
    const lines = csv.trim().split('\n');
    const width = lines[0].split(',').length;
    for (const line of lines) {
      if (parseCsvLine(line).length !== width) fail(`summary CSV row has the wrong width: ${line}`);
    }
    return new Map(lines.slice(1).map(parseCsvLine)
      .filter((cells) => cells[4] === 'python_run')
      .map((cells) => [cells[0], { value: cells[1], unit: cells[2] }]));
  };
  const GROWTH_ROWS = ['growth_rate_median_um_min', 'growth_rate_iqr_low_um_min', 'growth_rate_mean_um_min',
    'growth_rate_n_segments', 'shrink_rate_median_um_min', 'dynamicity_um_min'];
  const EVENT_ROWS = ['catastrophe_per_growth_time_per_min', 'catastrophe_freq_excluding_border_per_min',
    'catastrophe_calibration_ratio', 'catastrophe_per_growth_length_per_um', 'rescue_per_min',
    'percent_time_growth', 'percent_time_pause', 'percent_time_shrink'];
  const expectRows = (label, rows, names, blank) => {
    for (const name of names) {
      const row = rows.get(name);
      if (!row) { fail(`${label}: the summary CSV has no ${name} row`); continue; }
      if (blank !== (row.value === '')) {
        fail(`${label}: ${name} should ${blank ? 'be blank' : 'carry its number'}; it is ${JSON.stringify(row.value)}`);
      }
    }
  };

  const both = runRows(trustOf('withheld', 'withheld'));
  for (const [name, want] of [
    ['growth_rate_trust_status', 'withheld'], ['growth_rate_trust_line', GROWTH_LINE],
    ['event_rates_trust_status', 'withheld'], ['event_rates_trust_line', EVENTS_LINE],
  ]) {
    const row = both.get(name);
    if (!row || row.value !== want || row.unit !== 'text') {
      fail(`withheld run: ${name} should be ${JSON.stringify(want)} with unit text; it is ${JSON.stringify(row)}`);
    }
  }
  expectRows('withheld run', both, GROWTH_ROWS, true);
  expectRows('withheld run', both, EVENT_ROWS, true);

  const growthOnly = runRows(trustOf('withheld', 'usable'));
  expectRows('growth withheld, events usable', growthOnly, GROWTH_ROWS, true);
  expectRows('growth withheld, events usable', growthOnly, EVENT_ROWS, false);
  if (growthOnly.get('catastrophe_freq_excluding_border_per_min')?.value !== '0.4'
      || growthOnly.get('catastrophe_calibration_ratio')?.value !== '1.25'
      || growthOnly.get('catastrophe_calibration_ratio')?.unit !== 'ratio') {
    fail('the summary CSV does not carry the excluding-border rate 0.4 and calibration ratio 1.25: '
      + JSON.stringify([...growthOnly]));
  }
  if (growthOnly.get('event_rates_trust_line')?.value !== USABLE_EVENTS) {
    fail('a usable event-rate line is not written verbatim: ' + JSON.stringify(growthOnly.get('event_rates_trust_line')));
  }

  const eventsOnly = runRows(trustOf('usable', 'withheld'));
  expectRows('events withheld, growth usable', eventsOnly, GROWTH_ROWS, false);
  expectRows('events withheld, growth usable', eventsOnly, EVENT_ROWS, true);

  const old = runRows(null);
  if ([...old.keys()].some((name) => name.includes('_trust_'))) {
    fail('a result without qc.trust gains trust rows in the summary CSV');
  }
  expectRows('a result without qc.trust', old, GROWTH_ROWS, false);
  expectRows('a result without qc.trust', old, EVENT_ROWS, false);
  notes.push('the summary CSV writes both trust statuses and lines, and blanks each quantity its status withholds');
}

/* Comet mode: the summary CSV names the comet ending rates as Python's table
   does (mtrack.table._estimates), so `mtrack table` and a viewer export carry
   one column name per quantity. */
{
  const table = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '..', 'python', 'src',
    'mtrack', 'table.py'), 'utf8');
  for (const pattern of ['f"comet_disappearance_{unit}"', 'f"comet_backgap_reappearance_{unit}"',
    '"comet_disappearance_excluding_border_per_min"']) {
    if (!table.includes(pattern)) fail(`mtrack/table.py no longer names ${pattern}; update this check and exports.js`);
  }
  const raw = fixture([{ stats: COMPLETE, n: 10 }]);
  Object.assign(raw.result.summary, {
    growth_rate_um_min: { median: 6.0, mean: 6.1, sd: 1.0, n: 4, n_tracks_contributing: 2, iqr: [5.5, 6.5] },
    dynamics: { comet_mode: true },
    catastrophe_freq_per_min: {
      unexplained_termination_rate: 0.6, backgap_linked_reappearance_rate: 0.1,
      excluding_border_terminations: 0.4, convention: 'per minute of growth',
    },
    catastrophe_freq_per_um: { unexplained_termination_rate: 0.2, backgap_linked_reappearance_rate: 0.05 },
  });
  if (raw.result.params?.dynamics) raw.result.params.dynamics.comet_mode = true;
  const model = buildModel(raw);
  if (model.cometMode !== true) fail('the comet-mode fixture did not read as comet mode');
  const rows = new Map(scopedSummaryCsv(model, model.tracks, 'all').trim().split('\n').slice(1)
    .map((line) => line.split(',')).filter((cells) => cells[4] === 'python_run')
    .map((cells) => [cells[0], cells[1]]));
  for (const [name, value] of [
    ['comet_disappearance_per_min', '0.6'], ['comet_backgap_reappearance_per_min', '0.1'],
    ['comet_disappearance_excluding_border_per_min', '0.4'],
    ['comet_disappearance_per_um', '0.2'], ['comet_backgap_reappearance_per_um', '0.05'],
  ]) {
    if (rows.get(name) !== value) fail(`comet mode: the summary CSV has no ${name} = ${value}: ${JSON.stringify([...rows])}`);
  }
  if ([...rows.keys()].some((name) => /catastrophe|unexplained_ends|backgap_linked/.test(name))) {
    fail('comet mode: the summary CSV still names a comet rate by its old name: ' + [...rows.keys()].join(' '));
  }
  notes.push('in comet mode the summary CSV names the ending rates as mtrack table does');
}

/* The two tracks CSV writers name the path-speed columns
   mean_path_speed_um_min and path_speed_sd_um_min, and fill them from the
   track statistics mean_speed_um_min and speed_sd_um_min. A header renamed
   without its value mapping would write two blank columns under the new names. */
{
  const model = buildModel(fixture([{ stats: COMPLETE, n: 10 }]));
  for (const [label, csv] of [
    ['curationTracksCsv', curationTracksCsv(model)],
    ['curationTracksCsv (scoped)', curationTracksCsv(model, { tracks: model.tracks, scope: 'all' })],
    ['tracksCsv', tracksCsv(model)],
  ]) {
    const [header, row] = csv.trim().split('\n').map((line) => line.split(','));
    const cell = (name) => row[header.indexOf(name)];
    if (header.includes('mean_speed_um_min') || header.includes('speed_sd_um_min')) {
      fail(`${label} still writes a pre-rename speed column: ${header.join(',')}`);
    }
    if (cell('mean_path_speed_um_min') !== String(COMPLETE.mean_speed_um_min)
        || cell('path_speed_sd_um_min') !== String(COMPLETE.speed_sd_um_min)) {
      fail(`${label} does not carry the path speed ${COMPLETE.mean_speed_um_min} and its SD `
        + `${COMPLETE.speed_sd_um_min} under the renamed columns: ${csv}`);
    }
  }
  notes.push('both tracks CSV writers carry the path speed and its SD under the renamed columns');
}

/*
 * After a verdict edit, every copied rate statistic uses the surviving segments. After a
 * geometry edit, rates wait for Python. The fixture's uneven rates distinguish the
 * populations in every statistic.
 */

/** The descriptive-table column `name` from `statsTableText`, as numbers. */
function statsColumn(text, name) {
  const lines = text.trim().split('\n').map((line) => line.split('\t'));
  const at = lines[0].indexOf(name);
  const out = {};
  for (const row of lines.slice(1)) out[row[0]] = at < 0 || row[at] === '' ? NaN : Number(row[at]);
  return out;
}

/** n, median, quartiles, mean, SD, min and max, numpy's linear quantiles. */
function describeRates(values) {
  const v = values.slice().sort((a, b) => a - b);
  const q = (p) => {
    const pos = p * (v.length - 1);
    const lo = Math.floor(pos);
    return v[lo] + (v[Math.ceil(pos)] - v[lo]) * (pos - lo);
  };
  const mean = v.reduce((a, b) => a + b, 0) / v.length;
  const sd = Math.sqrt(v.reduce((a, b) => a + (b - mean) ** 2, 0) / (v.length - 1));
  return { n: v.length, Median: q(0.5), '25%': q(0.25), '75%': q(0.75), Mean: mean, SD: sd, Min: v[0], Max: v[v.length - 1] };
}

/** Rows of `want` the column misses, beyond rounding. */
function statMisses(column, want) {
  return Object.entries(want).filter(([k, v]) => !(Math.abs(column[k] - v) <= 1e-9 * Math.max(1, Math.abs(v))))
    .map(([k, v]) => `${k} ${column[k]} (want ${v})`);
}

const GROWTH_COLUMN = 'growth rate (µm/min)';

/** One track per entry of `rates`, its growth segments at those speeds, with
 *  the summary Python would write and a usable-with-caveats growth rate. */
function rateFixture(rates) {
  const raw = fixture(rates.map(() => ({ stats: COMPLETE, n: 10 })));
  const all = [];
  raw.result.tracks.forEach((t, i) => {
    const span = 10 / rates[i].length;
    t.segments = rates[i].map((speed, j) => ({
      kind: 'growth', start_frame: Math.round(j * span), end_frame: Math.round((j + 1) * span),
      duration_s: span, length_um: (speed * span) / 60, speed_um_min: speed, r2: 0.95,
    }));
    all.push(...rates[i]);
  });
  const d = describeRates(all);
  raw.result.summary.growth_rate_um_min = {
    median: d.Median, iqr: [d['25%'], d['75%']], mad: 0, mean: d.Mean, sd: d.SD, n: d.n,
    n_tracks_contributing: rates.length,
  };
  raw.result.qc.trust = {
    growth_rate: { status: 'usable_with_caveats', blocking: [], caveats: [], line: 'Growth rate usable with caveats.' },
    event_rates: { status: 'usable', blocking: [], caveats: [], line: 'Events usable.' },
    routine_notes: [],
  };
  return raw;
}

/** The checks that hold for any document: reject the track whose growth
 *  segments move the statistics most, then compare every copied number. */
function populationCases(label, raw) {
  const model = buildModel(JSON.parse(JSON.stringify(raw)));
  const growthOf = (t) => t.segments.filter((s) => s.kind === 'growth' && s.countsForRate !== false
    && Number.isFinite(s.speedUmMin))
    .map((s) => Math.abs(s.speedUmMin));
  const candidates = model.tracks.filter((t) => t.status !== 'rejected' && growthOf(t).length);
  if (candidates.length < 2 || !model.calib.physical) {
    notes.push(`[${label}] population case skipped: fewer than two tracks with growth rates`);
    return;
  }
  const before = statsColumn(statsTableText(model), GROWTH_COLUMN);
  const victim = candidates.slice().sort((a, b) => Math.max(...growthOf(b)) - Math.max(...growthOf(a)))[0];
  const cur = createCuration(model, opts);
  cur.setStatus(victim.id, 'rejected');
  const copied = growthRatesText(model);
  const rates = copied === null ? [] : copied.trim().split('\n').slice(1).map(Number);
  const keptTracks = candidates.filter((t) => t !== victim);
  const kept = keptTracks.flatMap(growthOf);
  if (rates.length !== kept.length) {
    fail(`[${label}] after rejecting track ${victim.id}, Copy growth rates gives ${rates.length} `
      + `values; the tracks left have ${kept.length} growth segments`);
  }
  const table = statsColumn(statsTableText(model), GROWTH_COLUMN);
  const misses = rates.length > 1 ? statMisses(table, describeRates(rates)) : ['no rates copied'];
  if (misses.length) {
    fail(`[${label}] after rejecting track ${victim.id}, Copy table's growth column is not `
      + `the ${rates.length} copied rates': ${misses.join('; ')} (before the edit: n ${before.n}, `
      + `median ${before.Median})`);
  }
  const block = typeof resultJs.shownRateBlock === 'function'
    ? resultJs.shownRateBlock(model, 'growth_rate_um_min', 'growth') : null;
  if (!block || block.n !== rates.length || Math.abs(block.median - table.Median) > 1e-9) {
    fail(`[${label}] after rejecting track ${victim.id} the headline's rate block is `
      + `${JSON.stringify(block && { n: block.n, median: block.median })}, not the table's `
      + `n ${table.n}, median ${table.Median}`);
  }
  if (!block || block.n_tracks_contributing !== keptTracks.length) {
    fail(`[${label}] the headline counts ${block?.n_tracks_contributing} contributing tracks; `
      + `the ${rates.length} eligible segments come from ${keptTracks.length} tracks`);
  }
  cur.setStatus(victim.id, 'unreviewed');
  const restored = statsColumn(statsTableText(model), GROWTH_COLUMN);
  if (restored.n !== before.n || restored.Median !== before.Median || restored.Mean !== before.Mean) {
    fail(`[${label}] restoring track ${victim.id} did not bring back the result's own statistics: `
      + `n ${restored.n}, median ${restored.Median}, mean ${restored.Mean}`);
  }
}

{
  // Track 3's 30 µm/min is the one to reject; tracks 0-2 keep 4, 9, 11, 15.
  const raw = rateFixture([[4], [9, 11], [15], [30]]);
  populationCases('fixture, rates 4/9+11/15/30', raw);
  const withShortPhase = rateFixture([[4], [9, 11], [15], [30], []]);
  withShortPhase.result.tracks[4].segments = [{
    ...withShortPhase.result.tracks[0].segments[0], counts_for_growth_rate: false,
  }];
  withShortPhase.result.summary.growth_rate_um_min.n_tracks_contributing = 4;
  populationCases('fixture with an excluded growth phase on a separate track', withShortPhase);

  // Worked by hand: 4, 9, 11, 15 give median 10, quartiles 7.75 and 12, mean
  // 9.75, SD √(62.75/3); the result said 11, 9, 15, 13.8 and √(390.8/4).
  const model = buildModel(JSON.parse(JSON.stringify(raw)));
  const cur = createCuration(model, opts);
  cur.toggleVerify(0);
  const verified = statsColumn(statsTableText(model), GROWTH_COLUMN);
  if (verified.Median !== 11 || verified.Mean !== 13.8 || verified.n !== 5) {
    fail(`verifying a track must leave the result's growth statistics (n 5, median 11, mean `
      + `13.8); the table shows n ${verified.n}, median ${verified.Median}, mean ${verified.Mean}`);
  }
  cur.setStatus(3, 'rejected');
  const hand = statMisses(statsColumn(statsTableText(model), GROWTH_COLUMN), {
    n: 4, Median: 10, '25%': 7.75, '75%': 12, Mean: 9.75, SD: Math.sqrt(62.75 / 3), Min: 4, Max: 15,
  });
  if (hand.length) fail(`with track 3 rejected the growth column must be 4, 9, 11, 15's: ${hand.join('; ')}`);

  // The CSVs keep the rejected track, and say so in Python's two columns.
  const segs = scopedSegmentsCsv(model, scopedTracks(model, 'all'), 'all').trim().split('\n')
    .map((line) => line.split(','));
  const segHead = segs[0].slice(9).join(',');
  const want = 'backward,track_review_status,growth_rate_status,counts_for_growth_rate,status,export_scope';
  const rejectedRows = segs.slice(1).filter((r) => r[0] === '3');
  if (segHead !== want || rejectedRows.length !== 1
      || rejectedRows[0][10] !== 'rejected' || rejectedRows[0][11] !== 'usable_with_caveats'
      || segs.slice(1).some((r) => r[0] !== '3' && r[10] === 'rejected')) {
    fail(`the segments CSV must end ${want}, keep track 3's row with track_review_status `
      + `rejected and growth_rate_status usable_with_caveats; got ${segHead} and `
      + `${JSON.stringify(rejectedRows)}`);
  }
  const [tHead, ...tRows] = tracksCsv(model).trim().split('\n').map((line) => line.split(','));
  const t3 = tRows.find((r) => r[0] === '3') || [];
  if (tHead.slice(-3).join(',') !== 'path_speed_qc_status,track_review_status,growth_rate_status'
      || t3.slice(-2).join(',') !== 'rejected,usable_with_caveats') {
    fail(`the tracks-table CSV must end path_speed_qc_status,track_review_status,`
      + `growth_rate_status with track 3 rejected,usable_with_caveats; got `
      + `${tHead.slice(-3).join(',')} and ${t3.slice(-2).join(',')}`);
  }

  const [cHead, ...cRows] = curationTracksCsv(model, { tracks: model.tracks, scope: 'all' }).trim()
    .split('\n').map((line) => line.split(','));
  const c3 = cRows.find((r) => r[0] === '3') || [];
  if (cHead.slice(-4).join(',') !== 'path_speed_qc_status,track_review_status,growth_rate_status,export_scope'
      || c3.slice(-3).join(',') !== 'rejected,usable_with_caveats,all') {
    fail(`the Export tab's tracks CSV must end path_speed_qc_status,track_review_status,`
      + `growth_rate_status,export_scope with track 3 rejected,usable_with_caveats; got `
      + `${cHead.slice(-4).join(',')} and ${c3.slice(-3).join(',')}`);
  }

  // Save summary after the edit states the kept segments' rate, the run's
  // status and where the measured value comes from, in every scope.
  const summaryRows = (m, sc) => new Map(scopedSummaryCsv(m, scopedTracks(m, sc), sc).trim()
    .split('\n').slice(1).map((line) => {
      const cells = [];
      const re = /("(?:[^"]|"")*"|[^,]*)(,|$)/g;
      for (let hit = re.exec(line); hit && hit.index < line.length; hit = re.exec(line)) cells.push(hit[1]);
      return [cells[0], { value: cells[1], n: cells[3], source: cells[4] }];
    }));
  for (const sc of ['all', 'non_rejected']) {
    const rows = summaryRows(model, sc);
    const med = rows.get('growth_rate_median_um_min');
    const nSeg = rows.get('growth_rate_n_segments');
    const status = rows.get('growth_rate_trust_status');
    const line = rows.get('growth_rate_trust_line');
    if (!med || med.value !== '10' || med.source !== 'viewer' || med.n !== '3'
        || !nSeg || nSeg.value !== '4' || !status || status.value !== 'usable_with_caveats'
        || !line || !/curation log in Python/.test(line.value)) {
      fail(`after rejecting track 3 the ${sc} summary CSV must give growth_rate_median_um_min `
        + `10 over 3 tracks (viewer), growth_rate_n_segments 4, the status `
        + `usable_with_caveats and a line naming the curation log; got `
        + `${JSON.stringify({ med, nSeg, status, line })}`);
    }
  }

  // A geometry edit: the edited track has no phases until Python reapplies
  // the log, so no growth statistic is printed or copied.
  const edited = buildModel(JSON.parse(JSON.stringify(raw)));
  const cur2 = createCuration(edited, opts);
  cur2.setStatus(3, 'rejected');
  const split = cur2.splitTrack(1, 5);
  const scope = typeof resultJs.rateScope === 'function' ? resultJs.rateScope(edited) : 'missing';
  const stale = statsColumn(statsTableText(edited), GROWTH_COLUMN);
  if (!split || !split.ok || scope !== 'stale' || growthRatesText(edited) !== null
      || Object.values(stale).some((v) => Number.isFinite(v))) {
    fail(`after splitting track 1 the growth rates must be withheld: scope ${scope}, `
      + `Copy growth rates ${JSON.stringify(growthRatesText(edited))}, table `
      + `${JSON.stringify(stale)}`);
  }
  const staleMed = summaryRows(edited, 'all').get('growth_rate_median_um_min');
  if (!staleMed || staleMed.value !== '') {
    fail(`after splitting track 1 the summary CSV must keep growth_rate_median_um_min blank; `
      + `got ${JSON.stringify(staleMed)}`);
  }
  notes.push('after a verdict edit the copied table, the copied rates and the headline share one '
    + 'population; a geometry edit withholds them; the CSVs keep rejected tracks with '
    + 'track_review_status and growth_rate_status');
}

/* Ground truth carries the result's own calibration numbers, never null: a
   null pixel size or interval makes Python's read_groundtruth and the
   connector refuse the file. An uncalibrated result and a half-calibrated
   one both keep their numbers and say which axis is assumed. */
for (const [label, px, pxSrc, dtSrc] of [
  ['an uncalibrated', 0.1, 'assumed', 'assumed'],
  ['a pixel-size-only', 0.133, 'user', 'assumed'],
]) {
  const raw = fixture([{ stats: COMPLETE, n: 10 }]);
  Object.assign(raw.result.source, {
    pixel_size_um: px,
    frame_interval_s: 1.0,
    calibration_source: 'assumed',
    pixel_size_calibration_source: pxSrc,
    frame_interval_calibration_source: dtSrc,
  });
  const model = buildModel(raw);
  const cur = createCuration(model, opts);
  cur.toggleVerify(0);
  const src = groundTruthDoc(model, cur.doc('check')).source;
  const got = [src.pixel_size_um, src.frame_interval_s, src.calibration_source,
    src.pixel_size_calibration_source, src.frame_interval_calibration_source];
  const want = [px, 1.0, 'assumed', pxSrc, dtSrc];
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    fail(`ground truth from ${label} result must carry the result's source numbers and `
      + `sources ${JSON.stringify(want)}; it carries ${JSON.stringify(got)}`);
  }
  notes.push(`ground truth from ${label} result keeps its calibration numbers`);
}

/* ── curated points and the analysis region ───────────────────────────
   A region-restricted result describes the region only, so a placed point
   must lie in the union of its shapes, boundary included, tested on the
   coordinates the log records. Python's add-ops refuses the same points
   (`_need_inside_region`); these are the cases its test uses. */
{
  const regionFixture = (roi) => {
    const raw = fixture([{ stats: COMPLETE, n: 10 }]);
    raw.result.source.width_px = 128;
    if (roi !== undefined) raw.result.params.roi = roi;
    return buildModel(raw);
  };
  // Rectangles (0,0)-(40,40) and (0,60)-(40,100) as [y, x] polygons.
  const TWO_RECTS = {
    polygons_yx: [
      [[0, 0], [0, 40], [40, 40], [40, 0]],
      [[0, 60], [0, 100], [40, 100], [40, 60]],
    ],
  };
  const model = regionFixture(TWO_RECTS);
  const cur = createCuration(model, opts);
  const nOps = () => cur.operations.length;
  const expectRefused = (what, res) => {
    if (res.ok || !/outside the analysis region/.test(res.reason)) {
      fail(`${what} must be refused as outside the analysis region; got ok=${res.ok}, `
        + `reason "${res.reason}"`);
    }
  };
  const expectPlaced = (what, res) => {
    if (!res.ok) fail(`${what} must be placed; it was refused: ${res.reason}`);
  };

  let ops = nOps();
  // (20, 50) lies in the bounding box of the two shapes and in neither shape.
  expectRefused('a move to (20, 50), between the two rectangles', cur.movePoint(0, 2, 20, 50));
  expectRefused('a move to (20, 40.0001)', cur.movePoint(0, 2, 20, 40.0001));
  expectRefused('a new track at (20, 50)', cur.newTrack(3, 20, 50));
  expectRefused('a point added at frame 12, (20, 50)', cur.addPoint(0, 12, 20, 50));
  if (nOps() !== ops) fail(`a refused placement wrote ${nOps() - ops} operation(s) to the log`);

  expectPlaced('a move onto the boundary, (20, 40)', cur.movePoint(0, 2, 20, 40));
  const near = cur.movePoint(0, 3, 20, 40.00004);
  expectPlaced('a move to (20, 40.00004), recorded as x 40', near);
  if (near.ok && near.op.x_px !== 40) {
    fail(`a move to x 40.00004 must be recorded as x_px 40; it was ${near.op.x_px}`);
  }
  expectPlaced('a new track at (20, 80), inside the second rectangle', cur.newTrack(3, 20, 80));
  expectPlaced('a point added at frame 12, (20, 70)', cur.addPoint(0, 12, 20, 70));

  // Replay is unchanged: a log that already holds an outside point loads.
  const replayModel = regionFixture(TWO_RECTS);
  const replay = createCuration(replayModel, opts);
  replay.setOperations([{
    op: 'new_track', new_track_id: 1, frame: 3, y_px: 20, x_px: 50, raw_y_px: 20, raw_x_px: 50,
    snapped: false, snap_distance_px: 0, point_source: 'manual_raw', at: AT,
  }]);
  if (!replayModel.trackById.has(1) || replay.problems.length) {
    fail(`replaying a log with a point outside the region must load it as before; track 1 `
      + `present: ${replayModel.trackById.has(1)}, problems ${JSON.stringify(replay.problems)}`);
  }

  // A whole-field result (no params.roi, or roi null) places anywhere in the movie.
  for (const roi of [undefined, null]) {
    const whole = createCuration(regionFixture(roi), opts);
    expectPlaced(`a new track at (20, 50) with params.roi ${roi}`, whole.newTrack(3, 20, 50));
  }
  // An outline that cannot be read refuses every placement, as Python does.
  const unreadable = createCuration(regionFixture({ polygons_yx: 'not a list' }), opts);
  const res = unreadable.newTrack(3, 20, 20);
  if (res.ok || !/cannot be read/.test(res.reason)) {
    fail(`a new track on a result whose params.roi cannot be read must be refused; got `
      + `ok=${res.ok}, reason "${res.reason}"`);
  }
  // Vertices are read rounded to 6 decimals, half to even, as Python's
  // AnalysisRegion.from_record reads them: 39.9999996 is 40, and 40.0078125
  // (exactly half way) is 40.007812, where toFixed alone gives 40.007813.
  const digits = regionFixture({ polygons_yx: [[[0, 0], [0, 39.9999996], [40, 40.0078125], [40, 0]]] });
  const read = digits.analysisRegion.polygons && digits.analysisRegion.polygons[0];
  if (!read || read[1][1] !== 40 || read[2][1] !== 40.007812) {
    fail(`region vertices 39.9999996 and 40.0078125 must read as 40 and 40.007812, as Python `
      + `rounds them; read ${JSON.stringify(read)}`);
  }
  expectPlaced('a move to (0, 40), on a vertex written as x 39.9999996 that Python reads as 40',
    createCuration(digits, opts).movePoint(0, 2, 0, 40));
  notes.push('placed points are refused outside the analysis region (union, boundary inside, '
    + 'tested after rounding); replay and whole-field results are unchanged');
}

/** The bundle JSON, from an emitted viewer page or from a bare bundle file. */
function readBundle(path) {
  const text = readFileSync(path, 'utf8');
  if (path.endsWith('.json')) return text;
  const m = text.match(/<script[^>]*id="mtrack-bundle"[^>]*>([\s\S]*?)<\/script>/);
  if (!m) throw new Error(`no inlined #mtrack-bundle in ${path}`);
  return m[1];
}

const USAGE = 'usage: node viewer/curation-stats-check.mjs [--require-real-artifacts] '
  + '[viewer.html | bundle.json]';

/** Flags and the optional path. An unrecognised `--flag` is a usage error, not
 *  a path and not a shrug: a mistyped `--require-real-artifacts` that parsed as
 *  "off" would disarm the very check this option exists to arm. */
function parseArgs(argv) {
  let requireReal = false;
  const positional = [];
  for (const a of argv) {
    if (a === '--require-real-artifacts') { requireReal = true; continue; }
    if (a.startsWith('--')) {
      process.stderr.write(`unknown option: ${a}\n${USAGE}\n`);
      process.exit(2);
    }
    positional.push(a);
  }
  if (positional.length > 1) {
    process.stderr.write(`expected at most one artifact path, got ${positional.length}\n`
      + `${USAGE}\n`);
    process.exit(2);
  }
  return { requireReal, arg: positional[0] };
}

const { requireReal, arg } = parseArgs(process.argv.slice(2));
const artifact = arg ? resolve(process.cwd(), arg) : resolve(REPO, 'out/e2e/e2e_viewer.html');
const where = arg || 'out/e2e/e2e_viewer.html';
if (existsSync(artifact)) {
  const raw = JSON.parse(readBundle(artifact));
  const n = ((raw.result && raw.result.tracks) || []).length;
  if (requireReal && n === 0) {
    fail(`--require-real-artifacts was passed and ${where} is present, but it carries no `
      + `tracks, so cases 2-4 ran over nothing from it. The artifact was meant to be a `
      + `second data source and is not one.`);
  } else {
    curationCases(`${where}, ${n} tracks`, raw);
    populationCases(`${where}, ${n} tracks`, raw);
  }
} else if (arg) {
  fail(`no such artifact: ${artifact}`);
} else if (requireReal) {
  fail('--require-real-artifacts was passed but there is no built artifact at '
    + 'out/e2e/e2e_viewer.html. Run scripts/e2e_smoke.py first, in this same job — the '
    + 'fixture cases alone exit 0, so without this the run would report coverage over a '
    + 'real 51-track document that it does not have.');
} else {
  notes.push('no built artifact at out/e2e/e2e_viewer.html — fixture cases only');
}

const label = 'curation statistics';
if (problems.length) {
  process.stderr.write(`${label}: FAIL (${problems.length})\n`);
  for (const p of problems) process.stderr.write(`  - ${p}\n`);
  process.exit(1);
}
process.stdout.write(`${label}: ok — a document omission is derived and marked; a complete `
  + `document is marked nowhere and stays bit-identical through verifying; a split marks both `
  + `halves and nothing else; undo restores the document\n`);
for (const n of notes) process.stdout.write(`  ${n}\n`);

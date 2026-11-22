#!/usr/bin/env node
// Is the caveat ring's key true of every track it counts?
//
// The key prints words and a number. This check reads the words, decides for
// each track whether they are true of it, and requires the number beside them
// to equal the count of tracks they are true of. Claims it understands:
//
//   "Zigzag"               the track's path zigzags: QC flagged it
//                          (path_speed_qc_status) and it was not edited.
//   "path speed excluded"  the track's path speed is left out of the
//                          path-speed median (QC's path_speed_qc_status).
//   "speed excluded"       no speed of the track is used: its path speed is
//                          left out and none of its growth segments enters
//                          the growth rate.
//
// The key's tooltip says what the ring means for the numbers: the path speed
// is left out of the path-speed median (a file with QC's report) or stays in it
// (a file without), and the growth segments still count.

// Default: a fixture shaped like the control neuron, where some zigzag tracks
// still give growth segments to the growth rate. Real data:
//   node viewer/ring-label-check.mjs --tracks T_tracks.csv --segments T_segments.csv
// (the CSVs `mtrack track` exports; their three calibration lines are skipped).

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const argv = process.argv.slice(2);
let tracksCsv = null;
let segmentsCsv = null;
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--tracks') { tracksCsv = resolve(argv[++i]); continue; }
  if (argv[i] === '--segments') { segmentsCsv = resolve(argv[++i]); continue; }
  process.stderr.write('usage: node viewer/ring-label-check.mjs [--tracks CSV --segments CSV]\n');
  process.exit(2);
}

const stage = await import(pathToFileURL(resolve(HERE, 'src', 'stage.js')).href);
// A tree that predates the exported key still has the words in its source.
function keyText(n, reported) {
  if (typeof stage.caveatKeyText === 'function') return stage.caveatKeyText(n, reported);
  const src = readFileSync(resolve(HERE, 'src', 'stage.js'), 'utf8');
  const m = src.match(/'(Zigzag[^']*)'\s*\+\s*n/);
  if (!m) throw new Error('no caveat key text found in viewer/src/stage.js');
  return JSON.parse('"' + m[1] + '"') + n;
}
// reported: the file carries QC's path-speed report, so the viewer leaves the
// named tracks' path speeds out of its median. Without it (an older file) the
// viewer keeps them in.
function keyTitle(reported) {
  return typeof stage.caveatKeyTitle === 'function' ? stage.caveatKeyTitle(reported) : null;
}
function keyCount(excluded, tracks, reported) {
  const model = reported
    ? { pathSpeedReport: { excludedIds: excluded } }
    : { pathSpeedReport: null, pathSpeedUnreliable: excluded };
  if (typeof stage.caveatKeyCount === 'function') return stage.caveatKeyCount(model, tracks);
  return tracks.filter((t) => excluded.has(t.id)).length;
}

function readCsv(path) {
  const lines = readFileSync(path, 'utf8').split(/\r?\n/).filter((l) => l && !l.startsWith('#'));
  const head = lines[0].split(',');
  return lines.slice(1).map((l) => {
    const cells = l.split(',');
    const row = {};
    head.forEach((h, i) => { row[h] = cells[i]; });
    return row;
  });
}

// Each track: id, pathExcluded (path speed left out of the path-speed median),
// inGrowthRate (at least one growth segment with a finite speed).
let tracks;
if (tracksCsv && segmentsCsv) {
  const growthIds = new Set(readCsv(segmentsCsv)
    .filter((s) => s.kind === 'growth' && Number.isFinite(Number(s.speed_um_min)))
    .map((s) => Number(s.track_id)));
  tracks = readCsv(tracksCsv).map((t) => ({
    id: Number(t.track_id),
    pathExcluded: t.path_speed_qc_status === 'excluded',
    inGrowthRate: growthIds.has(Number(t.track_id)),
  }));
} else {
  tracks = [
    { id: 1, pathExcluded: true, inGrowthRate: true },
    { id: 2, pathExcluded: true, inGrowthRate: false },
    { id: 3, pathExcluded: false, inGrowthRate: true },
    { id: 4, pathExcluded: true, inGrowthRate: true },
    // Moved by hand: QC's verdict no longer applies and no ring is drawn.
    { id: 5, pathExcluded: true, inGrowthRate: true, edited: true },
  ];
}

const named = new Set(tracks.filter((t) => t.pathExcluded).map((t) => t.id));

let failed = 0;
function check(ok, what, detail) {
  process.stdout.write((ok ? 'ok   ' : 'FAIL ') + what + (detail === undefined ? '' : ' ' + JSON.stringify(detail)) + '\n');
  if (!ok) failed++;
}
for (const reported of [true, false]) {
  const n = keyCount(named, tracks, reported);
  const text = keyText(n, reported).replace(/\u00a0/g, ' ');
  const words = text.replace(/·\s*\d+\s*$/, '').trim().split(/\s+/);
  // An edited track has no QC assessment: no verdict about its path speed holds.
  const assessed = (t) => t.pathExcluded && !t.edited;
  let isTrue;
  if (/^Zigzag\s·\s\d+$/.test(text)) isTrue = assessed;
  else if (/path speed excluded/i.test(text)) isTrue = (t) => reported && assessed(t);
  else if (/path speed unreliable/i.test(text)) isTrue = assessed;
  else if (/speed excluded/i.test(text)) isTrue = (t) => reported && assessed(t) && !t.inGrowthRate;
  else isTrue = null;
  const mode = reported ? '' : ' (file without a path-speed report)';
  check(isTrue !== null, 'the key names a claim this check can test' + mode, text);
  const trueOf = isTrue ? tracks.filter(isTrue).length : -1;
  check(n === trueOf, 'the number in the key equals the tracks its words are true of' + mode, { key: text, count: n, trueOf });
  check(words.length <= 5, 'the key is at most 5 words plus the count' + mode, words.length);
  const title = keyTitle(reported);
  if (title !== null) {
    const leftOut = /is left out of the path-speed median/.test(title);
    const kept = /stays in the path-speed median/.test(title);
    check(leftOut !== kept, 'the tooltip says whether the path speed is left out of the median or stays in it' + mode, title);
    check(leftOut === reported, 'the tooltip matches what the viewer does with these path speeds' + mode, { title, reported });
    check(!leftOut || /growth segments still count/.test(title), 'the tooltip keeps the growth segments in the growth rate' + mode, title);
  }
}
process.stdout.write(failed ? 'ring-label-check: ' + failed + ' failed\n' : 'ring-label-check: passed\n');
process.exit(failed ? 1 : 0);

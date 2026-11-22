// Check the mt_kymograph reply on real records: every line is named with its
// ends, the count says measured and left out, and the prose stays short.
// Usage: node connector/scripts/kymograph-reply-check.mjs RECORD.json [MODE] ...
// MODE is line, track or auto (default auto). The connector's strict reader
// parses each record first, so a field Python adds and the reader lacks fails.
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { assertWithinBudget } from './lib/reply-budget.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const outdir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), 'kymo-reply-'));
await build({
  entryPoints: {
    reply: join(root, 'src', 'kymographReply.ts'),
    doc: join(root, 'src', 'kymograph-document.ts'),
  },
  outdir, bundle: true, platform: 'node', format: 'esm', target: 'node22', logLevel: 'silent',
});
const reply = await import(pathToFileURL(join(outdir, 'reply.js')));
const { readKymographRecord } = await import(pathToFileURL(join(outdir, 'doc.js')));
const words = text => (text.match(/\S+/gu) ?? []).length;

const args = process.argv.slice(2);
let checked = 0;
for (let i = 0; i < args.length; i += 1) {
  const path = args[i];
  const mode = ['line', 'track', 'auto'].includes(args[i + 1]) ? args[++i] : 'auto';
  const { record } = readKymographRecord(path);
  const lead = reply.kymographLead(record, mode);
  const rows = reply.kymographLineRows(record);
  if (record.auto_measurements?.pooled.n_found === undefined) {
    // A record from before the counts: only the depth sentence is checked.
    const depth = reply.kymographDepth(record);
    console.log(`ok (old record)${depth ? ' (merged z)' : ''}: ${lead}`);
    continue;
  }
  const pooled = record.auto_measurements.pooled;
  assert.match(lead, /streaks? measured|no streak/u, `${path}: the lead names measured streaks`);
  assert.doesNotMatch(lead, /comets? (grew|measured)/u, `${path}: a streak count is not a comet count`);
  if (pooled.n_left_out > 0) assert.match(lead, new RegExp(`${pooled.n_left_out} (more )?found, not measured\\.$`, 'u'));
  // The reasons follow the line rows, so the answer line stays one short sentence (it was 35 words).
  assert(words(lead) <= 22, `${path}: the answer line is ${words(lead)} words: ${lead}`);
  if (pooled.n_left_out > 0 && (pooled.left_out ?? []).length > 0) assert.match(reply.kymographNotMeasured(record), /^Not measured: \d+ /u);
  assert.equal(rows.length, record.rois.length, `${path}: one row per line`);
  rows.forEach((row, index) => {
    // Ends as a person reads them, x then y and named (a bare "212,148" in y,x order was misread).
    const line = record.auto_measurements.lines[index];
    const end = yx => `x ${Math.round(yx[1])}, y ${Math.round(yx[0])}`;
    assert(row.startsWith(`${line.letter}  ${end(line.start_yx)} → ${end(line.end_yx)} · `), `${path}: row ${index} gives letter and ends as x, y: ${row}`);
    assert.match(row, /^[A-H] {2}x \d+, y \d+ → x \d+, y \d+ · [^·]*\d+ (µm|px)/u, `${path}: row ${index} gives letter and ends`);
    if (rows.length > 1) assert.match(row, /\d+ of \d+ streaks? measured/u, `${path}: row ${index} gives the streak count`);
    assert.doesNotMatch(row, /A to B|B to A|left to right/u, `${path}: row ${index} names no line ends`);
  });
  const prose = [lead, reply.kymographCrossCheck(record),
    reply.kymographDirection(record), reply.KYMOGRAPH_NEXT].filter(Boolean).join(' ');
  assert(words(prose) <= 62, `${path}: prose is ${words(prose)} words`);
  const depth = reply.kymographDepth(record);
  // The reply, at most 60 words above its files (lib/reply-budget.mjs); the summary file keeps every sentence it leaves out.
  const caveats = { full: ['Some flag sentence.'], short: ['Some flag sentence.'] };
  const { reply: shortReply, summary } = reply.kymographReplyText(record, mode, caveats);
  assert(words(shortReply.join(' ')) <= 60, `${path}: the reply is ${words(shortReply.join(' '))} words:\n${shortReply.join('\n')}`);
  for (const line of [...rows, reply.kymographNotMeasured(record), reply.kymographCrossCheck(record), reply.kymographOtherTracks(record), depth]) {
    if (line) assert(summary.includes(line), `${path}: "${line}" is in neither the reply nor the summary file`);
  }
  // Where the line runs, in words: no pixel ends in the reply (they stay in the summary file's rows).
  const where = reply.kymographWhere(record);
  if (rows.length > 0) {
    assert(where !== null && shortReply.includes(where), `${path}: the reply says where the line runs`);
    assert.match(where, /\d+ (µm|px)/u, `${path}: the reply gives the line's length`);
  }
  assert.doesNotMatch(shortReply.join('\n'), /\bx \d+, y \d+|\[\d+(\.\d+)?, \d+(\.\d+)?\]/u, `${path}: no pixel ends in the reply`);
  // The reasons for the streaks left out, in at most one short line. It is the
  // first line the reply drops to stay within 60 words; the summary file keeps
  // "Not measured: ..." (checked above). With nothing left out, no line.
  const reasons = shortReply.filter(line => line.startsWith('Not measured: '));
  const why = reply.kymographNotMeasuredShort(record);
  if (why === null) assert.equal(reasons.length, 0, `${path}: a reasons line with nothing left out`);
  else if (reasons.length === 0) {
    assert(words([...shortReply, why].join(' ')) > 60, `${path}: the reasons line was dropped from a reply with room for it`);
  } else assert.deepEqual(reasons, [why], `${path}: one line of reasons`);
  if (reasons.length === 1) assert(words(reasons[0]) <= 12, `${path}: the reasons line is ${words(reasons[0])} words`);
  // With long caveats (a merged z-stack and an assumed unit) the reply still keeps to 60 words, answer first, one next step.
  const heavy = { full: [], short: ['Planes merged: speeds omit motion along z.', 'Rates in px/frame: no calibration given here.'] };
  const { reply: heavyReply } = reply.kymographReplyText(record, mode, heavy);
  assert(words(heavyReply.join(' ')) <= 60, `${path}: with caveats the reply is ${words(heavyReply.join(' '))} words`);
  assert.equal(heavyReply[0], lead, `${path}: with caveats the answer still comes first`);
  assert.equal(heavyReply.at(-1), reply.kymographShowPicture(record), `${path}: with caveats one next step`);
  // Every sentence at most 20 words.
  for (const sentence of shortReply.join(' ').split(/(?<=\.) /u)) {
    assert(words(sentence) <= 20, `${path}: a ${words(sentence)}-word sentence: ${sentence}`);
  }
  // The one next step shows the attached picture (the app showed it only when told to); how to move a line is in the summary file.
  assert.equal(shortReply.at(-1), reply.kymographShowPicture(record), `${path}: the reply's next step shows the picture`);
  // Most streaks found but not measured: the step moves the line on the page, in place of showing the pictures.
  const mostUnmeasured = (pooled.n_left_out ?? 0) > (pooled.n_measured ?? pooled.n_segments);
  const dragStep = /^Next: open the page; drag the lines? onto the streaks\.$/u;
  // The attached picture shows the line on the movie; the kymograph itself is on the page, and the step says so.
  assert.match(shortReply.at(-1), mostUnmeasured ? dragStep : /^Next: show the picture of the lines?; the kymograph is on the page\.$/u, `${path}: the step does not say where the kymograph is`);
  assert.equal(shortReply.filter(line => line.startsWith('Next: ')).length, 1, `${path}: one next step`);
  // With the kymograph picture attached, the next step shows both pictures and the reply keeps its budget.
  const { reply: withPicture } = reply.kymographReplyText(record, mode, { full: [], short: [] }, { kymograph: true });
  assert.match(withPicture.at(-1), mostUnmeasured ? dragStep : /^Next: show the lines? and kymograph pictures\.$/u, `${path}: the next step shows the kymograph picture`);
  assert.equal(withPicture[0], lead, `${path}: with the kymograph picture the answer still comes first`);
  assert(words(withPicture.join(' ')) <= 60, `${path}: with the kymograph picture the reply is ${words(withPicture.join(' '))} words`);
  assert(summary.includes(reply.KYMOGRAPH_NEXT), `${path}: how to move a line is in the summary file`);
  // A line whose far end is within 3 µm of the picture's edge says so in the summary file, drawn or automatic.
  const size = record.projection;
  const atEdge = size !== undefined && (record.auto_measurements?.lines ?? []).some(line => {
    const [y, x] = line.end_yx;
    const gap = Math.min(y, x, size.height_px - 1 - y, size.width_px - 1 - x);
    return line.length_um !== null && line.length_px > 0 && gap * (line.length_um / line.length_px) <= 3;
  });
  if (atEdge) assert(summary.some(text => /\breach(es)? the picture edge\b/u.test(text)), `${path}: a line at the picture's edge does not say so in the summary file`);
  if (/Z/u.test(record.source.raw_axes ?? '') && ['max', 'mean'].includes(record.source.z_reduction)) {
    assert(depth !== null, `${path}: a merged z-stack says so`);
  }
  // Two record changes, on a copy of this record: a line capped at
  // its 400 strongest streaks, and the planes_merged flag.
  const capped = structuredClone(record);
  const cappedRow = capped.auto_measurements.rois[0];
  cappedRow.reason = 'over 400 streaks traced; the 400 strongest were kept';
  cappedRow.n_found = 400;
  cappedRow.n_measured = Math.min(cappedRow.n_measured ?? 0, 400);
  assert.match(reply.kymographLineRows(capped)[0], /\d+ of over 400 streaks measured/u, `${path}: a capped line says over 400`);
  const merged = structuredClone(record);
  merged.qc.flags.push({ level: 'warn', code: 'planes_merged', message: 'Planes were merged: streaks are in-plane speeds.' });
  assert.equal(reply.kymographDepth(merged), null, `${path}: the planes_merged flag line and the depth sentence say the same thing`);
  console.log(`ok ${words(prose)} words${depth ? ' (merged z)' : ''}: ${lead}`);
  checked += 1;
}

// Two lines drawn by hand from the cell body into empty background: the reply
// gives their start and length, not "along a process"; lines mtrack placed on
// comet traffic keep it.
for (const method of ['given', 'comet_traffic']) {
  const lines = ['A', 'B'].map((letter, i) => ({
    roi_id: i + 1, letter, method, start_yx: [100, 100], end_yx: [100 + 50 * (i ? 1 : -1), 150], heading: 'down', length_px: 70,
    length_um: 25, start_at_cell_body: true, start_from_cell_body_um: 0, outward: true, tracks_along: null,
  }));
  const where = reply.kymographWhere({ auto_measurements: { lines } });
  if (method === 'given') assert.equal(where, 'Each runs from the cell body, 25 µm out.', 'drawn lines are not said to follow a process');
  else assert.equal(where, 'Each runs from the cell body, 25 µm out along a process.');
  console.log(`ok ${method}: ${where}`);
}

// Below five measured streaks the answer line gives no median: the speeds (a
// range from four, or when the subject is long), and too few for a rate. A
// median of 1 to 3 streaks moved 60% when a line moved 3 µm. Five: as before.
assert.equal(reply.MIN_STREAKS_FOR_RATE, 5);
for (const [speeds, mode, expected] of [
  [[19.7, 11.04, 14.5, 12.2], 'line', 'Line A: 4 streaks measured, 11.0–19.7 µm/min. Too few for a rate; 16 more found, not measured.'],
  [[14.5, 11.0, 12.2], 'line', 'Line A: 3 streaks measured, 11.0, 12.2 and 14.5 µm/min. Too few for a rate; 16 more found, not measured.'],
  [[14.5, 11.0, 12.2], 'auto', 'Line A, along the busiest comet route: 3 streaks measured, 11.0–14.5 µm/min. Too few for a rate; 16 more found, not measured.'],
  [[19.7], 'line', 'Line A: 1 streak measured, 19.7 µm/min. Too few for a rate; 16 more found, not measured.'],
  [[19.7, 11.0, 14.5, 12.2, 17.0], 'line', 'Line A: 5 streaks measured, median 14.5 µm/min (IQR 12.2–17.0); 16 more found, not measured.'],
]) {
  const n = speeds.length;
  const line = { roi_id: 1, letter: 'A', method: mode === 'line' ? 'given' : 'comet_traffic', start_yx: [200, 10], end_yx: [20, 10],
    heading: 'up', length_px: 180, length_um: 26, start_at_cell_body: true, start_from_cell_body_um: 0, outward: true, tracks_along: null };
  const record = {
    rois: [{ id: 1, source_track_id: null, review_status: 'proposed' }],
    auto_measurements: {
      lines: [line],
      // A failing streak and a rejected one are not among the speeds.
      segments: [...speeds.map(value => ({ roi_id: 1, status: 'auto', quality: { passes: true }, rate: { value } })),
        { roi_id: 1, status: 'auto', quality: { passes: false }, rate: { value: 99 } },
        { roi_id: 1, status: 'rejected', quality: { passes: true }, rate: { value: 98 } }],
      rois: [{ roi_id: 1, cross_check: null, n_found: n + 16, n_measured: n, n_segments: n, reason: null }],
      pooled: {
        cross_check: { n_pairs: 0 }, n_segments: n, n_measured: n, n_found: n + 16, median: 14.5, q1: 12.2, q3: 17.0, unit: 'µm/min',
        n_left_out: 16, left_out: [{ n: 11, reason: 'too faint' }, { n: 5, reason: 'speed uncertain' }],
      },
    },
    qc: { flags: [] }, source: {},
  };
  const lead = reply.kymographLead(record, mode);
  assert.equal(lead, expected);
  assert(words(lead) <= 22, `${n} streaks: the answer line is ${words(lead)} words`);
  const { reply: text, summary } = reply.kymographReplyText(record, mode, { full: [], short: [] });
  assert.equal(text[0], lead, `${n} streaks: the reply opens with it`);
  assert.equal(summary[0], lead, `${n} streaks: the summary file opens with it`);
  assertWithinBudget('mt_kymograph', `${text.join('\n')}\n\nFiles\n/x.json`, assert);
  for (const sentence of text.join(' ').split(/(?<=\.) /u)) assert(words(sentence) <= 20, `a ${words(sentence)}-word sentence: ${sentence}`);
  console.log(`ok ${n} streaks, ${mode}: ${lead}`);
}

// A speed per frame keeps three significant figures, as the page prints it:
// a fitted 0.06778 px/frame streak read "0.1". Per minute stays at one decimal.
for (const [speeds, expected] of [
  [[0.06778], 'Line A: 1 streak measured, 0.0678 px/frame. Too few for a rate.'],
  [[0.0612, 0.0598, 0.25, 0.75, 0.0701], 'Line A: 5 streaks measured, median 0.250 px/frame (IQR 0.0612–0.750).'],
]) {
  const n = speeds.length;
  const record = {
    rois: [{ id: 1, source_track_id: null, review_status: 'proposed' }],
    auto_measurements: {
      segments: speeds.map(value => ({ roi_id: 1, status: 'auto', quality: { passes: true }, rate: { value } })),
      rois: [{ roi_id: 1, cross_check: { kymograph_rate: speeds[0], tracker_rate: 0.0712 }, n_found: n, n_measured: n, n_segments: n, reason: null }],
      pooled: { cross_check: { n_pairs: 0 }, n_segments: n, n_measured: n, n_found: n, median: 0.25, q1: 0.0612, q3: 0.75, unit: 'px/frame', n_left_out: 0, left_out: [] },
    },
    qc: { flags: [] }, source: {},
  };
  assert.equal(reply.kymographLead(record, 'line'), expected);
  assert.equal(reply.kymographCrossCheck(record), `Tracked comet: ${reply.rateText(speeds[0], 'px/frame')} here, 0.0712 px/frame by tracking.`);
  console.log(`ok per frame: ${expected}`);
}
assert.deepEqual([0.06778, 0.25, 1.234, 0, 0.0004321].map(value => reply.rateText(value, 'px/frame')), ['0.0678', '0.250', '1.23', '0', '4.32e-4']);
assert.deepEqual([14.56, 0.25].map(value => reply.rateText(value, 'µm/min')), ['14.6', '0.3']);

// 1, 5 and 8 lines with every short caveat the connector can add: the reply
// stays within 60 words above its files (an eight-line reply was 68), and a
// drawn line is not said to run along a process. The pin fails on 61 words.
const sixtyOne = Array.from({ length: 61 }, () => 'word').join(' ');
assert.throws(() => assertWithinBudget('mt_kymograph', `${sixtyOne}\n\nFiles\n/x.json`, assert), /61 words/u, 'the pin fails on 61 words');
const heavy = [
  'Marker not given: streaks unclassified; for EB comets pass marker_mode "comet".',
  'One axis uncalibrated: rates in px or frames.',
  'Planes were merged: streaks are in-plane speeds.',
  'Unknown growth direction on a line.',
];
for (const n of [1, 5, 8]) {
  for (const mode of ['line', 'auto']) {
    for (const mixed of [false, true]) {
      const lines = Array.from({ length: n }, (_, i) => ({
        roi_id: i + 1, letter: 'ABCDEFGH'[i], method: mode === 'line' ? 'given' : 'comet_traffic',
        start_yx: [200, 10 + 20 * i], end_yx: [20, 10 + 20 * i], heading: 'up', length_px: 180, length_um: 19.3,
        start_at_cell_body: true, start_from_cell_body_um: 0, outward: !mixed || i % 2 === 1, tracks_along: null,
      }));
      const record = {
        rois: lines.map(line => ({ id: line.roi_id, source_track_id: null })),
        auto_measurements: {
          lines,
          rois: lines.map(line => ({ roi_id: line.roi_id, cross_check: null, n_found: 30, n_measured: 4, reason: null })),
          pooled: {
            cross_check: { n_pairs: 0 }, n_measured: 4 * n, n_found: 30 * n, median: 0.62, q1: 0.55, q3: 0.81, unit: 'µm/frame',
            n_left_out: 26 * n, left_out: [{ n: 10 * n, reason: 'too faint' }, { n: 9 * n, reason: 'speed uncertain' }, { n: 7 * n, reason: 'too short' }],
          },
        },
        qc: { flags: [] }, source: {},
      };
      const label = `${n} line${n === 1 ? '' : 's'}, mode ${mode}${mixed ? ', mixed directions' : ''}`;
      const { reply: text, summary } = reply.kymographReplyText(record, mode, { full: heavy, short: heavy });
      assertWithinBudget('mt_kymograph', `${text.join('\n')}\n\nFiles\n/x.json`, assert);
      assert.equal(text[0], reply.kymographLead(record, mode), `${label}: the answer comes first`);
      assert.equal(text.at(-1), reply.kymographShowPicture(record), `${label}: one next step`);
      for (const caveat of heavy) assert(summary.includes(caveat), `${label}: "${caveat}" is in the summary file`);
      const dropped = heavy.filter(caveat => !text.includes(caveat)).length;
      if (dropped > 0) assert(text.includes(`${dropped} more ${dropped === 1 ? 'caveat' : 'caveats'} in the summary file.`), `${label}: the dropped caveats are counted`);
      for (const sentence of text) assert(words(sentence) <= 20, `${label}: a ${words(sentence)}-word sentence: ${sentence}`);
      if (mode === 'line') assert(!text.join(' ').includes('process'), `${label}: a drawn line is said to run along a process`);
      console.log(`ok ${words(text.join(' '))} words: ${label}`);
    }
  }
}

// "The longest process": every line mtrack placed is in the summary file, longest first, with its length and
// whether it reaches the picture edge; no pixel ends in that line.
{
  const line = (letter, length, endYx, method = 'comet_traffic') => ({
    roi_id: letter.charCodeAt(0) - 64, letter, method, start_yx: [250, 250], end_yx: endYx, length_px: length / 0.147,
    length_um: length, heading: 'up', start_at_cell_body: true, outward: true, start_from_cell_body_um: 1,
    end_from_cell_body_um: length, tracks_along: 10, tracks_start_to_end: 8, tracks_end_to_start: 2,
  });
  const lines = [line('A', 24, [200, 120]), line('B', 30, [12.8, 255.8]), line('C', 18, [300, 400], 'image_ridge')];
  const record = {
    projection: { width_px: 512, height_px: 512 },
    rois: lines.map(l => ({ id: l.roi_id, source_track_id: null })),
    auto_measurements: {
      lines, rois: lines.map(l => ({ roi_id: l.roi_id, cross_check: null, n_found: 5, n_measured: 2, reason: null })),
      pooled: { cross_check: { n_pairs: 0 }, n_measured: 6, n_found: 15, median: 17.2, q1: 16, q3: 19, unit: 'µm/min', n_left_out: 9, left_out: [] },
    },
    qc: { flags: [] }, source: {},
  };
  const { summary } = reply.kymographReplyText(record, 'auto', { full: [], short: [] });
  const at = summary.findIndex(text => text.startsWith('Longest first: '));
  const lengths = summary.slice(at, at + 4);
  assert.deepEqual(lengths, ['Longest first: B 30, A 24, C 18 µm.', 'B reaches the picture edge.',
    'A ends where its comets stop.', 'C ends where its bright ridge fades.'], 'the lines, longest first, with their ends');
  for (const text of lengths) assert(!/\bx \d/u.test(text) && (text.match(/\S+/gu) ?? []).length <= 20, `a long or pixel line: ${text}`);
  console.log('ok the lines are listed longest first');
}

assert(checked > 0, 'give at least one record');

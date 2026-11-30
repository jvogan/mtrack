// The text mt_track returns leads with the answer and stays at or under 60
// words above the files: the control neuron's reply is what `mtrack track`
// prints (CONTROL_STDOUT) with the biology table it wrote
// (fixtures/cell0004-track-reply.v1.json), and must read as an answer, with no
// flag, flag code or internal name, and each quantity once. The table's other
// rows go to structuredContent and mt_summarize (biologyRowLines).
// Run alone with `node scripts/track-reply-regressions.mjs`.
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { ABOVE_FILES_LIMIT, wordsAboveFiles } from './lib/reply-budget.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');

// The short reply's own names, one per quantity.
const NAMES = [
  'Growth rate', 'Tracked growth lifetime', 'Tracked growth length', 'Comet density', 'New comets',
  'Comet disappearance rate', 'head away from the cell body', 'Growth direction', 'Speed in cell body vs processes',
];
// What `mtrack track` printed on the control neuron (python/src/mtrack/cli.py _short_reply).
const CONTROL_STDOUT = 'Growth rate: 19.8 µm/min ±4%, usable (1224 segments in 1147 of 1373 tracks).\n'
  + "Comet disappearance rate: 7.2 per min of growth after a comet's fifth detection (1,062 endings); usable with caveats.\n"
  + '86.0% of growth segments in processes head away from the cell body.\nMarker: EB comets, judged from the image.\n'
  + "Next: For each measurement's spread, run mtrack track /data/DMSO_220412_cell0004_after.ome.tif --orientation-source=net_displacement --verbose\n"
  + 'wrote x/result.json\n';
// What `mtrack track` printed through the connector on three demo movies whose replies
// came out over 60 words above the files: the taxol neuron, plane 25 of the
// lattice light-sheet z-stack, and the control neuron saved as a TIFF with no calibration. The movie paths are shortened.
const OVER_60 = {
  tax0: 'Growth rate: 15.8 µm/min, usable with caveats (464 segments in 440 of 567 tracks). Drift could not be checked: no fixed features; expected error unknown.\n'
    + "Comet disappearance rate: 8.7 per min of growth after a comet's fifth detection (430 endings); usable with caveats.\n"
    + 'Marker: EB comets, judged from the image.\n'
    + "Next: For each measurement's spread, run mtrack track /data/demo/neurons/Tax_220412_cell0000_after.ome.tif --orientation-source=net_displacement --verbose\n"
    + 'wrote x/result.json\n',
  hz25: 'Growth rate withheld (221 segments in 217 of 340 tracks). Comets are too close to follow and may leave this plane between frames; image faster (shorter frame interval).\n'
    + 'Z: plane 25 of 51 (planes count from 0); a comet leaving this plane ends its track there.\n'
    + 'Withheld: comet disappearance rate.\n'
    + 'Marker: EB comets, judged from the image.\n'
    + "Next: Image faster (shorter frame interval): the current detections leave no narrower linking distance to recommend; for each measurement's spread, run mtrack track /data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif --z=25 --orientation-source=net_displacement --verbose\n"
    + 'wrote x/result.json\n',
  nocal: 'Track speed: 1.9 px/frame (1364 tracks); pixel size and frame interval unknown.\n'
    + 'Pixels and frames only; µm and seconds need calibration.\n'
    + 'Marker: EB comets, judged from the image.\n'
    + 'Axes: planes read as time; pass --axes ZYX if they are z slices.\n'
    + "Next: For µm/min, replace UM_PER_PIXEL and SECONDS_PER_FRAME with your microscope's values and run mtrack track /data/plain.tif --pixel-size-um=UM_PER_PIXEL --frame-interval-s=SECONDS_PER_FRAME --verbose\n"
    + 'wrote x/result.json\n',
};

export async function testTrackReplyIsShort({ scratch, pass = () => {} }) {
  const outfile = join(scratch, 'track-reply.mjs');
  await build({
    entryPoints: [join(connectorRoot, 'src', 'trackReply.ts')],
    outfile, bundle: true, platform: 'node', format: 'esm', target: 'node22', logLevel: 'silent',
  });
  const { biologyRowLines, NO_VIEWER_LINE, readBiologyRows, trackReplyText } = await import(pathToFileURL(outfile));
  const fixture = JSON.parse(readFileSync(join(connectorRoot, 'fixtures', 'cell0004-track-reply.v1.json'), 'utf8'));
  // A ready viewer travels with the reply, so the tail is the files alone.
  const tail = '\n\nFiles\n/r/result.json\n/r/viewer.json';
  const text = trackReplyText(CONTROL_STDOUT, { table: fixture.biology_table, withheld: [] }, tail, [], 'viewer.json');
  assert.equal(typeof text, 'string');

  assert(wordsAboveFiles(text) <= ABOVE_FILES_LIMIT, `${wordsAboveFiles(text)} words above the files:\n${text}`);
  assert.match(text.split('\n')[0], /^Growth rate: 19\.8 µm\/min ±4%, usable \(1224 segments in 1147 of 1373 tracks\)\.$/u);
  // The viewer first: in the app's own check the assistant answered and never opened it.
  // One next step: the viewer when it is ready, otherwise every number.
  assert.match(text, /^Next: mt_export_viewer on viewer\.json \(below\) shows the tracks\.\n\nFiles\n/mu);
  assert.match(trackReplyText(CONTROL_STDOUT, { table: fixture.biology_table, withheld: [] }, tail), /^Next: mt_summarize has every number\.$/mu);
  for (const banned of [/\bdog\b/iu, /\bpca\b/iu, /backgap/iu, /\bgate\b/iu, /\bcontract\b/iu, /mtrack\.result/u,
    /--[a-z]/u, /\bverbose\b/iu, /\[[a-z_]+\]/u, /^(wrote|replaced) /mu, /\b[1-9]\d*\.\d{2,}\b/u]) {
    assert.doesNotMatch(text, banned);
  }
  for (const name of NAMES) {
    const count = text.toLowerCase().split(name.toLowerCase()).length - 1;
    assert(count <= 1, `"${name}" appears ${count} times`);
  }
  assert.equal(text.match(/^Next: /gmu)?.length, 1);
  assert(text.endsWith(tail));
  // The rows the reply leaves out keep their spreads and counts, at one decimal, for mt_summarize and structuredContent.
  const tableRows = biologyRowLines(fixture.biology_table);
  for (const kept of ['Tracked growth lifetime: 8.0 s (IQR 6.0-12; 948 complete segments).',
    '86% of growth segments in processes head away from the cell body (CI 83-88%; 776 segments).',
    'Growth direction: R 0.07 (mean 107.3°, Rayleigh p 0.0029; 1147 tracks).',
    'Speed in cell body vs processes: 19.8 vs 19.9 µm/min (371 / 820 segments).']) {
    assert(tableRows.includes(kept), `lost "${kept}" from ${JSON.stringify(tableRows)}`);
  }
  // Without a biology table there is nothing for mt_summarize to add: the pointer goes.
  const bare = trackReplyText(CONTROL_STDOUT, undefined, tail);
  assert.doesNotMatch(bare, /mt_summarize|verbose|^Next: /mu);
  assert.match(trackReplyText('Growth rate withheld: x.\nNext: Shorten the frame interval; --verbose prints every measurement with its spread.\n', undefined, tail),
    /^Next: Shorten the frame interval\.\n\nFiles/mu);
  pass('mt_track reply: answer first, at most 60 words, no flags or internal names');

  // The three demo runs over 60 words: each fails on 61. The command line's pointer to every
  // spread becomes one tool; a step line 1 already gives is not said again; the line that says
  // the run stays in pixels and frames goes when line 1 names both unknowns.
  const expected = {
    tax0: [/^Growth rate: 15\.8 µm\/min, usable with caveats \(464 segments in 440 of 567 tracks\)\. Drift could not be checked: no fixed features; expected error unknown\.$/mu,
      /^Comet disappearance rate: 8\.7 per min of growth after a comet's fifth detection \(430 endings\); usable with caveats\.$/mu],
    hz25: [/^Growth rate withheld \(221 segments in 217 of 340 tracks\)\. Comets are too close to follow and may leave this plane between frames; image faster \(shorter frame interval\)\.$/mu,
      /^Z: plane 25 of 51, counted from 0\.$/mu, /^Withheld: comet disappearance rate\.$/mu],
    nocal: [/^Track speed: 1\.9 px\/frame \(1364 tracks\); pixel size and frame interval unknown\.$/mu,
      /^Axes: planes read as time; say if they are z slices\.$/mu],
  };
  // The uncalibrated run's one step asks for the two values, with the viewer or without it.
  const asksForCalibration = { nocal: 'Next: Give the pixel size and frame interval for µm/min.' };
  for (const [name, stdout] of Object.entries(OVER_60)) {
    const reply = trackReplyText(stdout, { table: fixture.biology_table, withheld: [] }, tail, [], 'viewer.json');
    assert(wordsAboveFiles(reply) <= ABOVE_FILES_LIMIT, `${name}: ${wordsAboveFiles(reply)} words above the files:\n${reply}`);
    for (const line of expected[name]) assert.match(reply, line, `${name} lost a line:\n${reply}`);
    const next = asksForCalibration[name] ?? 'Next: mt_export_viewer on viewer.json (below) shows the tracks.';
    const ending = reply.slice(reply.indexOf('Marker: EB comets, judged from the image.\n')).split('\n');
    assert.deepEqual(ending.filter(line => !line.startsWith('Axes: ')).slice(0, 4), ['Marker: EB comets, judged from the image.', next, '', 'Files'], reply);
    assert.doesNotMatch(reply, /--|verbose|mtrack track|spread|Pixels and frames only|narrower linking distance|UM_PER_PIXEL/u, reply);
    assert.equal(reply.match(/^Next: /gmu)?.length, 1);
    // Without the viewer, the one step is every number in mt_summarize, or the two values.
    const alone = trackReplyText(stdout, { table: fixture.biology_table, withheld: [] }, tail);
    assert.equal(alone.match(/^Next: .*$/mu)?.[0], asksForCalibration[name] ?? 'Next: mt_summarize has every number.', alone);
    // The limit is 60: one word more fails.
    assert.throws(() => assert(wordsAboveFiles(`${reply.split('\n\nFiles')[0]}${' w'.repeat(61 - wordsAboveFiles(reply))}`) <= ABOVE_FILES_LIMIT));
  }
  // The pixels-and-frames line stays when line 1 does not name the unknowns.
  assert.match(trackReplyText('Track speed: 1.9 px/frame (1364 tracks).\nPixels and frames only; µm and seconds need calibration.\n', undefined, tail),
    /^Pixels and frames only; µm and seconds need calibration\.$/mu);
  pass('mt_track reply: the taxol, z-plane and uncalibrated demo runs at most 60 words, one next step');
  // Three runs with no viewer file came out at 64, 64 and 67 words (two demo neurons and another movie).
  const NO_VIEWER = {
    dmso3: 'Growth rate: 21.9 µm/min, usable with caveats (707 segments in 677 of 807 tracks). Drift could not be checked: no fixed features; expected error unknown.\n'
      + "Comet disappearance rate: 8.2 per min of growth after a comet's fifth detection (637 endings); usable with caveats.\n"
      + 'Marker: EB comets, judged from the image.\n'
      + "Next: For each measurement's spread, run mtrack track /data/demo/neurons/DMSO_220412_cell0003_after.ome.tif --verbose\n"
      + 'wrote x/result.json\n',
    tax0: 'Growth rate: 15.8 µm/min, usable with caveats (464 segments in 440 of 567 tracks). Drift could not be checked: no fixed features; expected error unknown.\n'
      + "Comet disappearance rate: 8.7 per min of growth after a comet's fifth detection (430 endings); usable with caveats.\n"
      + 'Marker: EB comets, judged from the image.\n'
      + "Next: For each measurement's spread, run mtrack track /data/demo/neurons/Tax_220412_cell0000_after.ome.tif --verbose\n"
      + 'wrote x/result.json\n',
    own: 'Growth rate: 12.0 µm/min, usable with caveats (79 segments, 79 tracks); drift could not be checked: no fixed features. Expected error unknown.\n'
      + "Comet disappearance rate: 0.7 per min of growth after a comet's fifth detection (44 endings); usable with caveats.\n"
      + 'Marker: EB comets assumed (image inconclusive); confirm with --marker-mode comet.\n'
      + "Next: For each measurement's spread, run mtrack track /data/own-movie.tif --pixel-size-um=0.1 --frame-interval-s=2.0 --axes=TYX --verbose\n"
      + 'wrote x/result.json\n',
  };
  for (const [name, stdout] of Object.entries(NO_VIEWER)) {
    const reply = trackReplyText(stdout, undefined, `${NO_VIEWER_LINE}\n\nFiles\n/r/result.json`);
    assert(wordsAboveFiles(reply) <= ABOVE_FILES_LIMIT, `${name} with no viewer: ${wordsAboveFiles(reply)} words above the files:\n${reply}`);
    assert.match(reply, /^No viewer file: pass viewer_bundle_path to see the tracks\.$/mu, reply);
    assert.doesNotMatch(reply, /--|verbose|mtrack track/u, reply);
  }
  pass('mt_track reply: three runs with no viewer file at most 60 words');

  // Another detector's spots with a usable rate came out at 70 words. Line 1 and the Next line stay whole.
  const spotsLine1 = "Growth rate: 14.9 µm/min, usable with caveats (63 segments in 61 of 64 tracks). Positions match the movie, but the detector's spot choices are unchecked; expected error unknown.";
  const spotsReply = trackReplyText(`${spotsLine1}\nSpots from nnspot, not mtrack's detector.\n`
    + "Comet disappearance rate: 3.1 per min of growth after a comet's fifth detection (57 endings). Usable with caveats: review the overlay.\n"
    + 'Marker: EB comets, judged from the image.\n'
    + "Next: For each measurement's spread, run mtrack track /data/s1/movie.tif --detections spots_xy.csv --verbose\n",
  undefined, '\nFiles\n/r/result.json\n/r/viewer.json', [], 'viewer.json');
  assert(wordsAboveFiles(spotsReply) <= ABOVE_FILES_LIMIT, `supplied spots: ${wordsAboveFiles(spotsReply)} words above the files:\n${spotsReply}`);
  assert.equal(spotsReply.split('\n')[0], spotsLine1);
  for (const line of ['Spots from nnspot.', "Comet disappearance rate: 3.1 per min of growth after a comet's fifth detection (57 endings); usable with caveats.",
    'Marker: EB comets.', 'Next: mt_export_viewer on viewer.json (below) shows the tracks.']) {
    assert(spotsReply.split('\n').includes(line), `supplied spots reply lost "${line}":\n${spotsReply}`);
  }
  pass('mt_track reply: another detector\'s spots with a usable rate at most 60 words');

  // No calibration: the plain words for what to give.
  const uncalibrated = trackReplyText(
    'Track speed: 1.7 px/frame (459 tracks); pixel size and frame interval unknown: give --pixel-size-um and --frame-interval-s for µm/min.\n'
    + 'Axes: planes read as time (every plane is in focus); pass --axes ZYX if they are z slices.\n'
    + 'Flags and the full table: --verbose.\nwrote x/result.json\n',
    undefined, tail,
  );
  assert.match(uncalibrated, /^Track speed: 1\.7 px\/frame .*give the pixel size in µm and the frame interval in s for µm\/min\.$/mu);
  assert.match(uncalibrated, /; say if they are z slices\.$/mu);
  assert.doesNotMatch(uncalibrated, /--|verbose|Flags/u);
  // The uncalibrated run's command with blanks becomes a request for the two values.
  const blanks = trackReplyText(
    'Track speed: 1.9 px/frame (1364 tracks); pixel size and frame interval unknown.\n'
    + 'Pixels and frames only; µm and seconds need calibration.\n'
    + "Next: For µm/min, replace UM_PER_PIXEL and SECONDS_PER_FRAME with your microscope's values and run mtrack track /data/plain.tif --axes=TYX --pixel-size-um=UM_PER_PIXEL --frame-interval-s=SECONDS_PER_FRAME --verbose\n",
    undefined, tail,
  );
  assert.match(blanks, /^Next: Give the pixel size and frame interval for µm\/min\.$/mu);
  assert.doesNotMatch(blanks, /UM_PER_PIXEL|--|Pixels and frames only/u);
  // A row with no value or count does not end the table: the rows after it keep theirs.
  const gap = fixture.biology_table.map(line => (line.startsWith('Growth direction') ? 'Growth direction' : line));
  assert(biologyRowLines(gap).includes('Speed in cell body vs processes: 19.8 vs 19.9 µm/min (371 / 820 segments).'));
  // A row its biology file withholds prints no value, whatever the command printed.
  const biologyPath = join(scratch, 'biology.json');
  writeFileSync(biologyPath, JSON.stringify({
    schema: 'mtrack.biology.v1',
    measurements: { appearance_rate: { value: 109.9, withheld: 'comets move too far between frames' }, comet_density: { value: null } },
  }));
  const rows = readBiologyRows(biologyPath);
  assert.deepEqual(rows.withheld, ['New comets']);
  const hela = trackReplyText(
    'Growth rate withheld: comets move too far between frames to follow.\nNew comets: 109.9 per 100 µm²/min.\n'
    + 'Withheld: comet density.\nNext: Shorten the frame interval.\n', rows, tail);
  assert.doesNotMatch(hela, /109\.9|^New comets/mu);
  assert.match(hela, /^Withheld: comet density, new comets\.$/mu);
  assert.match(trackReplyText('Growth rate withheld: x.\nNew comets: 1.0 per 100 µm²/min.\nNext: y.\n', rows, tail),
    /^Withheld: new comets\.\nNext: y\.$/mu);
  // A quantity not measured carries its reason; advice names no flag or internal value.
  const unmeasured = trackReplyText(
    'Growth rate withheld: x.\nNot measured: comet density, share of growth segments in processes heading away from the cell body.\n'
    + 'Next: Re-run with --orientation-source first_phase, or give --growth-direction-yx DY,DX.\n',
    { withheld: [], notMeasured: { 'comet density': 'comets crowd the whole field (15 per 100 µm² of field), so the detector misses dim ones' } },
    tail,
  );
  assert.match(unmeasured, /^Not measured: comet density, because comets crowd the whole field \(15 per 100 µm² of field\), so the detector misses dim ones\.\nNot measured: share of growth segments in processes heading away from the cell body\.$/mu);
  assert.doesNotMatch(unmeasured, /--|_phase|DY,DX|orientation source/u);
  // Spreads below 1 take one decimal too.
  const small = biologyRowLines(['Measurement            Value    Spread / 95% CI             n',
    'Tracked growth length  0.3 µm   IQR 0.12-0.46               20 complete segments']);
  assert.deepEqual(small, ['Tracked growth length: 0.3 µm (IQR 0.1-0.5; 20 complete segments).']);
  // A run that printed nothing keeps the connector's own summary.
  assert.equal(trackReplyText('wrote x/result.json\n', undefined, tail), null);
  pass('mt_track reply: plain words without calibration; fallback when nothing printed');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const scratch = mkdtempSync(join(tmpdir(), 'mtrack-track-reply-'));
  try {
    await testTrackReplyIsShort({ scratch, pass: name => console.log(`ok - ${name}`) });
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { ABOVE_FILES_LIMIT, summaryFileOf as summaryOf, wordsAboveFiles as aboveFiles } from './lib/reply-budget.mjs';

/**
 * mt_track_many over stdio and real Python: per-movie results equal single
 * mt_track calls at the same settings, a broken movie does not stop the rest,
 * a resent call skips finished movies, and a short wait returns what is left.
 */
export async function testTrackMany({ modules, withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'track-many');
  const folder = join(directory, 'movies');
  mkdirSync(folder, { recursive: true });
  // Two movies whose comets move at different speeds (1 and 2 px per frame),
  // so a mix-up between them changes the rate, and one file that is no movie.
  const made = spawnSync(python, ['-c', [
    'import numpy as np, sys, os',
    'folder=sys.argv[1]',
    'for name, speed, seed in [("a_slow", 1.0, 3), ("b_fast", 2.0, 5)]:',
    ' rng=np.random.default_rng(seed)',
    ' a=rng.normal(100, 2, (30,128,128)).astype("float32")',
    ' y,x=np.mgrid[:128,:128]',
    ' for t in range(30):',
    // Fourteen comets, one growth segment each (above the 12-segment floor);
    // alternate rows run the other way, so the comets do not read as drift.
    '  for i in range(14):',
    '   cy, s = 6+8*i, (speed if i%2==0 else -speed)',
    '   cx = (6,12,4,16,8)[i%5] if s > 0 else 120-(6,12,4,16,8)[i%5]',
    '   a[t] += 80*np.exp(-((y-cy)**2+(x-cx-s*t)**2)/(2*1.3**2))',
    ' np.save(os.path.join(folder, name + ".npy"), a)',
    'np.save(os.path.join(folder, "c_broken.npy"), np.arange(7, dtype="float32"))',
    'open(os.path.join(folder, "notes.txt"), "w").write("not a movie")',
  ].join('\n'), folder], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
  assert.equal(made.status, 0, made.stderr);
  const calibration = { pixel_size_um: 0.1, frame_interval_s: 1, axes: 'TYX' };
  const request = {
    folder, ...calibration, max_frames: 30,
    groups: { slow: 'a_*', fast: 'b_*', broken: 'c_*' },
  };
  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const outputDir = join(directory, 'out');

  // The threshold rule, on its own: one value inside every range, or none.
  const { chooseThreshold, movieGroups, movieNames, namePattern, progressLine } = modules.batch;
  // The reply's short caveats: each at most 8 words, one per Python design, none for a sound design.
  const { comparisonCaveats, progressWithStatus, reuseCaveat, movieStatusLine, batchThresholdCaveat } = modules.batch;
  const designs = [
    ['3 movies per group from one imaging date (2022-04-12): an estimate for these movies, not yet a replicated result.', 'One imaging date: not yet a replicated result.'],
    ['1 movie per group, experiments not recorded: an estimate for these movies, not yet a replicated result.', 'Experiments not recorded: not yet a replicated result.'],
    ['3 movies per group, each group from a different single experiment (B, A): day and condition cannot be separated, so this is not a replicated result.', 'Day and condition confounded: not a replicated result.'],
    ['4 and 3 movies from 2 and 2 imaging dates, too few for an interval over imaging dates: an estimate for these movies, not yet a replicated result.', 'Too few imaging dates: not a replicated result.'],
  ];
  for (const [sentence, short] of designs) assert.deepEqual(comparisonCaveats([sentence]), [short]);
  assert.deepEqual(comparisonCaveats(['3 and 3 experiments (6 movies): the interval is over experiments, so it speaks for the condition at that n.']), []);
  assert.deepEqual(comparisonCaveats([]), []);
  assert.deepEqual(comparisonCaveats(['The interval includes no difference.', 'The groups were acquired or analysed differently, so part of the difference may not be biology.']),
    ['The interval includes no difference.', 'Groups acquired differently: may not be biology.']);
  for (const line of [...designs.map(([, short]) => short), 'Within the acquisition artefact: not shown as biology.', 'Groups acquired differently: may not be biology.']) {
    assert(line.split(' ').length <= 8, `a caveat over 8 words: ${line}`);
  }
  assert.deepEqual(progressWithStatus('6 of 6 movies tracked.', '4 usable, 2 with caveats'), ['6 of 6 movies tracked: 4 usable, 2 with caveats.']);
  assert.deepEqual(progressWithStatus('2 of 3 movies tracked, 1 failed.', '2 usable'), ['2 of 3 movies tracked, 1 failed: 2 usable.']);
  assert.deepEqual(progressWithStatus('1 of 3 movies tracked, 2 left. Send the same call again to continue.', '1 usable'), ['1 of 3 movies tracked, 2 left. Send the same call again to continue.', 'Rates: 1 usable.']);
  assert.deepEqual(progressWithStatus('6 of 6 movies tracked.', null), ['6 of 6 movies tracked.']);
  assert.equal(reuseCaveat('All 2 movies were tracked on 17 Nov 2026 by this same version and reused.'), null);
  assert.equal(reuseCaveat('All 2 movies were tracked on 17 Nov 2026 by an earlier version; track again with fresh true.'), 'Tracked by an earlier version; fresh true tracks again.');
  assert.equal(reuseCaveat(null), null);
  const tracked = (status, medianUmMin) => ({ state: 'tracked', growth: { status, medianUmMin, nSegments: 10, line: '' } });
  assert.equal(movieStatusLine([]), null);
  const failed = (name, reason) => ({ name, state: 'failed', reason });
  assert.deepEqual(modules.batch.noRateLines([failed('a', 'ValueError: axes are wrong'), failed('b', 'The file could not be read at all, it is empty.')]),
    ['a: failed (ValueError).', 'b: failed (The file could not be read).']);
  assert.deepEqual(modules.batch.noRateLines([1, 2, 3, 4, 5].map(n => failed(`m${n}`, 'OSError: gone'))).slice(3), ['2 more movies without a rate: see the summary file.']);
  assert.deepEqual(modules.batch.noRateLines([]), []);
  assert.equal(movieStatusLine([tracked('withheld', null), { state: 'failed' }]), null);
  assert.equal(movieStatusLine([tracked('usable', 20), tracked('usable_with_caveats', 18), tracked('withheld', null)]), '1 usable, 1 with caveats');
  const given = value => ({ threshold: { value, source: 'given', range: null }, movies: [{ suggestion: { plausibleRange: [5, 7] } }, { suggestion: { plausibleRange: [6, 8] } }] });
  assert.equal(batchThresholdCaveat(given(6)), null);
  assert.equal(batchThresholdCaveat(given(7.5)), 'Threshold 7.5 outside 1 movie\'s plausible range.');
  assert.equal(batchThresholdCaveat(given(9)), 'Threshold 9 outside 2 movies\' plausible range.');
  assert.equal(batchThresholdCaveat({ threshold: { value: null, source: 'per_movie', range: null }, movies: [] }), 'No shared threshold: detection differs between movies.');
  // Patterns are matched without a backtracking regex, so a hostile one is cheap.
  const started = Date.now();
  assert.equal(namePattern('*a'.repeat(18) + 'b').test('a'.repeat(36) + '.npy'), false);
  assert(Date.now() - started < 200, `a wildcard pattern took ${Date.now() - started} ms`);
  assert.equal(namePattern('DMSO_*').test('dmso_cell1.ome.tif'), true);
  assert.equal(namePattern('a?c.tif').test('abc.tif'), true);
  assert.equal(namePattern('a?c.tif').test('abbc.tif'), false);
  // Every movie tracked while the table is still being written is not finished.
  assert.equal(progressLine({ movies: [{ name: 'a', state: 'tracked' }, { name: 'b', state: 'tracked' }] }, true),
    'Still running: drawing the table and plot; 2 of 2 movies tracked. Send the same call again to wait for the rest.');
  // Every reply of a running batch starts with the same words and names the step and the movie.
  assert.equal(progressLine({ movies: [{ name: 'a', state: 'suggested' }, { name: 'b', state: 'pending' }] }, true),
    'Still running: measuring the detection threshold of movie 2 of 2 (b); 0 of 2 movies tracked. Send the same call again to wait for the rest.');
  assert.equal(progressLine({ movies: [{ name: 'a', state: 'tracked' }, { name: 'b', state: 'failed' }, { name: 'c', state: 'suggested' }] }, true),
    'Still running: tracking movie 3 of 3 (c); 1 of 3 movies tracked, 1 failed. Send the same call again to wait for the rest.');
  assert.deepEqual(chooseThreshold([
    { thresholdSnr: 5.5, plausibleRange: [5.5, 8.2], reliable: true },
    { thresholdSnr: 7.4, plausibleRange: [6.0, 9.0], reliable: true },
    { thresholdSnr: 6.6, plausibleRange: [5.0, 7.0], reliable: true },
  ]), { value: 6.6, source: 'common', range: [6, 7] });
  assert.deepEqual(chooseThreshold([
    { thresholdSnr: 9, plausibleRange: [8.5, 9.5], reliable: true },
    { thresholdSnr: 4, plausibleRange: [3.5, 4.5], reliable: true },
  ]), { value: null, source: 'per_movie', range: null });
  assert.deepEqual(chooseThreshold([
    { thresholdSnr: 9, plausibleRange: [5, 10], reliable: true },
    { thresholdSnr: 8, plausibleRange: [4, 6], reliable: true },
  ]).value, 6, 'the median must be moved into the shared range');
  assert.deepEqual(movieNames(['/x/DMSO/cell1.ome.tif', '/x/Tax/cell1.ome.tif', '/x/Tax/cell2.tif']), ['DMSO__cell1', 'Tax__cell1', 'cell2']);
  assert.deepEqual(movieGroups(['/d/DMSO_1.tif', '/d/Tax_1.tif'], undefined), ['d', 'd']);
  assert.throws(() => movieGroups(['/d/DMSO_1.tif', '/d/Tax_1.tif'], { DMSO: 'DMSO_*' }), /Tax_1\.tif matches no group pattern/u);
  assert.throws(() => movieGroups(['/d/DMSO_1.tif'], { a: '*', b: 'DMSO*' }), /more than one group/u);
  assert.deepEqual(movieGroups(['/d/a_1.tif', '/d/b_1.tif'], { c1: '*_1.tif' }, 'experiments'), ['c1', 'c1']);
  assert.throws(() => movieGroups(['/d/a_1.tif', '/d/b_2.tif'], { c1: '*_1.tif' }, 'experiments'), /b_2\.tif matches no experiment pattern/u);
  assert.throws(() => movieGroups(['/d/a_1.tif', '/d/b_2.tif'], ['c1'], 'experiments'), /^Error: experiments has 1 name for 2 movies/u);
  // Experiment names differing only in spaces or case are one culture, spelled as first given:
  // counted apart, they gave one culture on three dates p = 0.000128.
  const days = ['/d/241101_a.tif', '/d/241102_a.tif', '/d/241103_a.tif'];
  assert.deepEqual(movieGroups(days, ['culture A', 'culture A ', ' Culture  a'], 'experiments'), Array(3).fill('culture A'));
  assert.deepEqual(movieGroups(days, { 'culture A': '241101*', 'culture A ': '241102*', ' CULTURE A': '241103*' }, 'experiments'),
    Array(3).fill('culture A'));
  assert.deepEqual(movieGroups(days, { 'culture A': '*', ' culture a': '241101*' }, 'experiments'), Array(3).fill('culture A'));
  assert.deepEqual(movieGroups(days, ['b ', 'B', 'b'], 'groups'), ['b ', 'B', 'b'], 'group names are left as given');

  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const call = args => client.callTool({ name: 'mt_track_many', arguments: args }, undefined, { timeout: 600_000 });
    const listed = (await client.listTools()).tools.find(tool => tool.name === 'mt_track_many');
    assert(listed, 'mt_track_many is missing from tools/list');
    assert.equal(listed.annotations?.readOnlyHint, false);

    const reply = await call({ ...request, output_dir: outputDir });
    assert.notEqual(reply.isError, true, text(reply));
    const report = reply.structuredContent;
    assert.equal(report.status, 'complete', text(reply));
    assert.deepEqual(report.movies.map(movie => [movie.name, movie.group, movie.state]), [
      ['a_slow', 'slow', 'tracked'], ['b_fast', 'fast', 'tracked'], ['c_broken', 'broken', 'failed'],
    ], 'notes.txt must be left out, and the broken file must fail without stopping the others');
    const broken = report.movies[2];
    assert(broken.reason && broken.reason.length > 10, `the failed movie gives no reason: ${JSON.stringify(broken)}`);
    assert.equal(report.threshold.source, 'common');
    const lines = text(reply).split('\n');
    // The reply keeps the answer, its caveats and one next step inside 60 words above
    // its files (lib/reply-budget.mjs); every other sentence is in the summary file it lists first.
    assert(aboveFiles(reply) <= ABOVE_FILES_LIMIT, `mt_track_many: ${aboveFiles(reply)} words above the files:\n${text(reply)}`);
    const full = summaryOf(reply).split('\n');
    // The comparison leads; the progress line follows it.
    // Two short lines (it was one sentence of 21 words): the difference, then the means.
    assert.match(lines[0], /^Growth rate, fast against slow: \+\d+\.\d µm\/min \(\+\d+\.\d%\), no interval from one movie in a group\.$/u, lines[0]);
    assert.match(lines[1], /^Means of movie medians: fast \d+\.\d, slow \d+\.\d µm\/min\.$/u, lines[1]);
    assert(lines.some(line => /^2 of 3 movies tracked, 1 failed: \d+ usable|^2 of 3 movies tracked, 1 failed: \d+ with caveats/u.test(line)), text(reply));
    assert(full.includes('2 of 3 movies tracked, 1 failed.'), full.join('\n'));
    // The next step is the gallery, where each movie can be checked.
    assert(lines.includes('Next: mt_review_gallery checks each movie.'), text(reply));
    // A value left uncompared changes with other things, never with itself ("comet density ... changes with comet density").
    const notCompared = full.find(line => line.startsWith('Not compared between groups: '));
    assert(notCompared, full.join('\n'));
    const [uncompared, movers] = notCompared.match(/^Not compared between groups: (.*?)\. Each also changes with (.*?)\. /u).slice(1);
    for (const name of uncompared.split(', ')) assert(!movers.includes(name), notCompared);
    for (const movie of report.movies.slice(0, 2)) {
      assert.equal(movie.thresholdSnr, report.threshold.value);
      const line = full.find(entry => entry.startsWith(`${movie.name}: `));
      assert(line, `no line for ${movie.name}: ${text(reply)}`);
      if (movie.growth.medianUmMin !== null) {
        assert(line.startsWith(`${movie.name}: ${movie.growth.medianUmMin.toFixed(1)} µm/min`) && line.includes(`(${movie.growth.nSegments} segments`), line);
      } else {
        assert.match(line, /growth rate (?:withheld|not measured)/u, line);
      }
    }
    assert(full.some(line => line.startsWith('c_broken: failed — ')), full.join('\n'));
    assert(lines.includes('c_broken: failed (ValueError).'), text(reply));
    const slow = report.movies[0].growth.medianUmMin;
    const fast = report.movies[1].growth.medianUmMin;
    assert(slow !== null && fast !== null, `both synthetic movies should give a rate: ${text(reply)}`);
    assert(fast > slow * 1.5, `the fast movie must measure faster: ${slow} vs ${fast}`);
    // With a comparison on line 1, the group means are not repeated in their own block.
    assert.doesNotMatch(text(reply), /\nGroups \(mean of movie medians\):\n/u);
    // One movie per group: a difference, no interval, and no claim beyond these movies.
    assert.match(full.join('\n'), /\n1 movie per group, experiments not recorded: an estimate for these movies, not yet a replicated result\.\n/u, full.join('\n'));
    assert(lines.includes('Experiments not recorded: not yet a replicated result.'), text(reply));
    assert.doesNotMatch(text(reply), /SEM|p = /u);
    // Biology by group: one row per measurement, one column per group, and the
    // figure written as PNG, SVG and the CSV of its plotted values.
    // The biology rows follow as lines; growth speed is not repeated, line 1 carries it.
    assert.doesNotMatch(text(reply), /^Growth speed/mu, text(reply));
    assert.match(full.join('\n'), /Tracked growth lifetime/iu, full.join('\n'));
    assert.doesNotMatch(text(reply), /Tracked growth lifetime/iu, 'the biology rows stay in the summary file');
    assert(report.table.biology?.length > 3, 'the manifest holds no biology table');
    for (const key of ['plot', 'plot_twin', 'plot_csv', 'stats_csv', 'biology_csv', 'table_json']) {
      assert(report.table.files[key] && existsSync(report.table.files[key]), `${key} was not written`);
      assert(text(reply).includes(report.table.files[key]), `${key} is not in the reply`);
    }

    // Each movie's result equals a single mt_track call's at the same settings.
    for (const movie of report.movies.slice(0, 2)) {
      const single = join(directory, `${movie.name}.single.json`);
      const alone = await client.callTool({ name: 'mt_track', arguments: {
        movie_path: movie.path, output_path: single, ...calibration, max_frames: 30, threshold_snr: movie.thresholdSnr,
      } }, undefined, { timeout: 600_000 });
      assert.notEqual(alone.isError, true, text(alone));
      const batchResult = JSON.parse(readFileSync(movie.resultPath, 'utf8'));
      const singleResult = JSON.parse(readFileSync(single, 'utf8'));
      assert.equal(batchResult.result_id, singleResult.result_id, `${movie.name}: the batch result differs from a single mt_track call`);
      assert.equal(batchResult.summary.growth_rate_um_min.median, singleResult.summary.growth_rate_um_min.median);
    }

    // Experiments named in the call reach the table: one culture is one experiment, whatever the file names say.
    const cultured = await call({
      movies: report.movies.slice(0, 2).map(movie => movie.path), groups: ['slow', 'fast'],
      experiments: { 'culture A': '*' }, ...calibration, max_frames: 30, output_dir: join(directory, 'out-experiments'),
    });
    assert.equal(cultured.structuredContent?.status, 'complete', text(cultured));
    assert.deepEqual(cultured.structuredContent.movies.map(movie => movie.experiment), ['culture A', 'culture A']);
    assert(text(cultured).includes('One experiment: not yet a replicated result.'), text(cultured));
    assert(text(cultured).includes('Experiments as given, one per movie.'), text(cultured));
    assert.match(summaryOf(cultured), /1 movie per group from one experiment \(culture A\): an estimate for these movies/u);
    const table = JSON.parse(readFileSync(cultured.structuredContent.table.files.table_json, 'utf8'));
    assert.equal(table.replicates.source, 'given', JSON.stringify(table.replicates));
    const unmatched = await call({
      movies: report.movies.slice(0, 2).map(movie => movie.path), experiments: { 'culture A': 'a_*' },
      ...calibration, max_frames: 30, output_dir: join(directory, 'out-unmatched'),
    });
    assert.equal(unmatched.isError, true, text(unmatched));
    assert.match(text(unmatched), /b_fast\.npy matches no experiment pattern/u);

    // The same call again: nothing is redone.
    const stamps = report.movies.slice(0, 2).map(movie => statSync(movie.resultPath).mtimeMs);
    const again = await call({ ...request, output_dir: outputDir });
    assert.equal(again.structuredContent.status, 'complete', text(again));
    assert.deepEqual(again.structuredContent.movies.slice(0, 2).map(movie => statSync(movie.resultPath).mtimeMs), stamps);
    assert(again.structuredContent.elapsedMs < 5000, `a finished batch took ${again.structuredContent.elapsedMs} ms to reply`);

    // Other settings in the same folder are refused rather than mixed in.
    const other = await call({ ...request, output_dir: outputDir, threshold_snr: 9 });
    assert.equal(other.isError, true);
    assert.match(text(other), /already holds a batch of other movies or settings/u);
    const both = await call({ ...request, movies: [join(folder, 'a_slow.npy'), join(folder, 'b_fast.npy')] });
    assert.equal(both.isError, true);
    assert.match(text(both), /give movies .* or folder, not both/u);
    const one = await call({ folder, pattern: 'a_*' });
    assert.equal(one.isError, true);
    assert.match(text(one), /folder holds 1 movie file matching a_\*/u);
    const many = await call({ movies: Array.from({ length: 25 }, () => join(folder, 'a_slow.npy')) });
    assert.equal(many.isError, true, 'more than the movie cap was accepted');
    const twice = await call({ movies: [join(folder, 'a_slow.npy'), join(folder, 'a_slow.npy')] });
    assert.equal(twice.isError, true);
    assert.match(text(twice), /are the same file/u);
  });

  // A process that stopped mid-batch: the next process resumes from the
  // manifest, keeps the finished movie and redoes only the unfinished one.
  const manifestPath = join(outputDir, 'batch.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const keptStamp = statSync(manifest.movies[0].resultPath).mtimeMs;
  const redoneStamp = statSync(manifest.movies[1].resultPath).mtimeMs;
  Object.assign(manifest.movies[1], { state: 'suggested', attempted: true });
  delete manifest.movies[1].growth;
  delete manifest.table;
  writeFileSync(manifestPath, JSON.stringify(manifest));
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '1000' }, async client => {
    const call = args => client.callTool({ name: 'mt_track_many', arguments: args }, undefined, { timeout: 600_000 });
    const first = await call({ ...request, output_dir: outputDir });
    assert.notEqual(first.isError, true, text(first));
    assert.equal(first.structuredContent.status, 'running', text(first));
    assert.match(text(first).split('\n')[0], /^Still running: tracking movie 2 of 3 \(b_fast\); 1 of 3 movies tracked, 1 failed\. Send the same call again/u, text(first));
    let latest = first;
    for (let attempt = 0; attempt < 120 && latest.structuredContent?.status === 'running'; attempt += 1) {
      latest = await call({ ...request, output_dir: outputDir });
    }
    assert.equal(latest.structuredContent.status, 'complete', text(latest));
    const [kept, redone] = latest.structuredContent.movies;
    assert.equal(statSync(kept.resultPath).mtimeMs, keptStamp, 'a finished movie was tracked again');
    assert.notEqual(statSync(redone.resultPath).mtimeMs, redoneStamp, 'the unfinished movie was not tracked again');
    assert.equal(redone.state, 'tracked');
    assert.match(latest.structuredContent.table.files.plot, /conditions-2\.png$/u, 'an existing figure was replaced');
  });
  // A fresh process trusts batch.json only where it agrees with the call, and
  // retries a table that was refused; a movie changed since is refused.
  const finished = readFileSync(manifestPath, 'utf8');
  const tampered = JSON.parse(finished);
  tampered.movies[1].name = '../escaped';
  writeFileSync(manifestPath, JSON.stringify(tampered));
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const call = args => client.callTool({ name: 'mt_track_many', arguments: args }, undefined, { timeout: 600_000 });
    const refused = await call({ ...request, output_dir: outputDir });
    assert.equal(refused.isError, true, 'a batch.json naming a file outside output_dir was trusted');
    assert.match(text(refused), /does not match this call's movies, names or groups/u);
    const retry = JSON.parse(finished);
    retry.table = { error: 'a file was in the way' };
    writeFileSync(manifestPath, JSON.stringify(retry));
    const retried = await call({ ...request, output_dir: outputDir });
    assert.equal(retried.structuredContent.status, 'complete', text(retried));
    assert.match(retried.structuredContent.table.files.plot, /conditions-3\.png$/u);
    assert.match(retried.structuredContent.table.files.stats_csv, /movies-3_stats\.csv$/u, 'earlier table files were not kept');
  });

  // Reused tracking. A later process that finds the finished
  // batch says when its movies were tracked and whether by this code; a table
  // drawn by other code is drawn again; fresh true tracks every movie again.
  const reuseSentence = reply => summaryOf(reply).split('\n').find(line => / tracked (?:on|between) .* by (?:this same|an earlier) version/u.test(line));
  const stampsOf = reply => reply.structuredContent.movies.slice(0, 2).map(movie => statSync(movie.resultPath).mtimeMs);
  const today = new Date();
  const day = `${today.getDate()} ${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][today.getMonth()]} ${today.getFullYear()}`;
  const recorded = JSON.parse(readFileSync(manifestPath, 'utf8'));
  for (const movie of recorded.movies.slice(0, 2)) {
    assert.match(movie.trackedAt ?? '', /^\d{4}-\d\d-\d\dT/u, `${movie.name}: no tracking time recorded`);
    assert.match(movie.source?.python ?? '', /^[0-9a-f]{64}$/u, `${movie.name}: no Python source digest recorded`);
    assert.match(movie.source?.connector ?? '', /^[0-9a-f]{64}$/u, `${movie.name}: no connector digest recorded`);
  }
  // The digest is the one Python itself records in every result.
  const ownResult = JSON.parse(readFileSync(recorded.movies[0].resultPath, 'utf8'));
  assert.equal(recorded.movies[0].source.python, ownResult.params.execution.source_tree_sha256, 'the batch and Python disagree on the source digest');
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const call = args => client.callTool({ name: 'mt_track_many', arguments: args }, undefined, { timeout: 600_000 });
    // Same code: reused, said once with the date, the table kept.
    const before = stampsOf({ structuredContent: recorded });
    const same = await call({ ...request, output_dir: outputDir });
    assert.equal(same.structuredContent.status, 'complete', text(same));
    assert.equal(reuseSentence(same), `All 2 movies were tracked on ${day} by this same version and reused.`, text(same));
    assert.deepEqual(stampsOf(same), before, 'a reused movie was tracked again');
    assert.match(same.structuredContent.table.files.plot, /conditions-3\.png$/u, 'a table drawn by this code was drawn again');
    assert.deepEqual(Object.keys(same.structuredContent.movies[0]).filter(key => key === 'trackedAt' || key === 'source'), [], 'structuredContent changed shape');
  });
  // Check a batch without tracking time or source identity.
  const older = JSON.parse(readFileSync(manifestPath, 'utf8'));
  for (const movie of older.movies) { delete movie.trackedAt; delete movie.source; }
  delete older.table.source;
  writeFileSync(manifestPath, JSON.stringify(older));
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '300000' }, async client => {
    const call = args => client.callTool({ name: 'mt_track_many', arguments: args }, undefined, { timeout: 600_000 });
    const before = stampsOf({ structuredContent: older });
    const changed = await call({ ...request, output_dir: outputDir });
    assert.equal(changed.structuredContent.status, 'complete', text(changed));
    assert.equal(reuseSentence(changed), `All 2 movies were tracked on ${day} by an earlier version; track again with fresh true.`, text(changed));
    assert.deepEqual(stampsOf(changed), before, 'reuse tracked a movie again');
    assert.match(changed.structuredContent.table.files.plot, /conditions-4\.png$/u, 'the table of other code was not drawn again');
    assert(text(changed).includes(changed.structuredContent.table.files.plot), 'the reply names the old figure');
    // fresh true: every movie tracked again by this code; the same call sent again collects that run.
    const fresh = await call({ ...request, output_dir: outputDir, fresh: true });
    assert.equal(fresh.structuredContent.status, 'complete', text(fresh));
    assert.equal(reuseSentence(fresh), undefined, text(fresh));
    const freshStamps = stampsOf(fresh);
    freshStamps.forEach((stamp, index) => assert(stamp > before[index], 'fresh true did not track the movie again'));
    const collected = await call({ ...request, output_dir: outputDir, fresh: true });
    assert.deepEqual(stampsOf(collected), freshStamps, 'the same fresh call sent again started over');
    assert.equal(collected.structuredContent.status, 'complete');
    const moved = statSync(join(folder, 'a_slow.npy'));
    utimesSync(join(folder, 'a_slow.npy'), moved.atime, new Date(moved.mtimeMs + 5000));
    const refused = await call({ ...request, output_dir: outputDir });
    assert.equal(refused.isError, true, 'a finished batch was returned after its movie changed');
    assert.match(text(refused), /a_slow\.npy changed after this batch started.*fresh true/u);
  });
  rmSync(directory, { recursive: true, force: true });
  pass('mt_track_many matches single mt_track calls, survives a broken movie, refuses mixed settings, resumes without redoing finished movies, says when reused tracking was done and by which code, and tracks again on fresh true');
}

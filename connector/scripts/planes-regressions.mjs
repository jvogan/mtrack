import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { appendFileSync, chmodSync, cpSync, mkdirSync, readFileSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { ABOVE_FILES_LIMIT, summaryFileOf as summaryOf, wordsAboveFiles as aboveFiles } from './lib/reply-budget.mjs';

/**
 * mt_track_planes over stdio and real Python: a short wait returns "still
 * running" with the planes done so far, the same call collects the answer, and
 * the answer names the best plane, the table and a page of the tracked planes.
 * The same call sent after that returns the same result at once and tracks
 * nothing; a changed argument or a changed movie file tracks again. A kept
 * result made by other mtrack code is tracked again, and the reply says so.
 */
export async function testTrackPlanes({ withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'track-planes');
  mkdirSync(directory, { recursive: true });
  const movie = join(directory, 'stack.ome.tif');
  const made = spawnSync(python, ['-c', [
    'import sys',
    'sys.path.insert(0, sys.argv[2])',
    'from _zstack import comet_stack, write_ome',
    'stack, _ = comet_stack(n_t=12, n_z=4, size=64, n_comets=8, seed=3, z_centre_plane=2, z_spread_planes=0.4)',
    'write_ome(sys.argv[1], stack)',
  ].join('\n'), movie, join(repositoryRoot, 'python', 'tests')], {
    encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') },
  });
  assert.equal(made.status, 0, made.stderr);
  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const replyBytes = reply => Buffer.byteLength(JSON.stringify({ content: reply.content, structuredContent: reply.structuredContent }));

  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '1000', MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const listed = (await client.listTools()).tools.find(tool => tool.name === 'mt_track_planes');
    assert(listed, 'mt_track_planes is not listed');
    assert.match(listed.description, /^Use when the person has a z-stack and asks to track every plane, compare planes or find the best one\./u);

    const call = (extra = {}) => client.callTool({ name: 'mt_track_planes', arguments: { movie_path: movie, best: 1, ...extra } }, undefined, { timeout: 600_000 });
    // Polls as an assistant's code does: by the reply's first words only.
    const collect = async (extra = {}) => {
      let reply = await call(extra);
      const waits = [];
      for (let tries = 0; tries < 400 && text(reply).startsWith('Still running'); tries += 1) {
        waits.push(text(reply));
        reply = await call(extra);
      }
      return { reply, waits };
    };
    const { reply, waits } = await collect();
    assert.notEqual(reply.isError, true, text(reply));
    assert(waits.length > 0, 'a 1 s wait must answer "still running" at least once');
    assert(waits.some(line => /\d+ of 4 planes|\d+ of 1\b/u.test(line)),
      `no still-running reply said how many planes are done:\n${waits.join('\n')}`);
    assert.doesNotMatch(text(reply), /^Still running/u);
    const lines = text(reply).split('\n');
    // This stack's best plane has under 12 growth segments, so no plane gives a rate and the
    // plane with the most moving comets leads.
    // The count tracked comes first: only the tracked planes were ranked (python/src/mtrack/planes.py).
    assert.match(lines[0], /^Most comets of \d tracked: plane \d \(\d/u);
    // At most 60 words above the files; the survey sentence moved to the summary file.
    assert(aboveFiles(reply) <= ABOVE_FILES_LIMIT, `mt_track_planes: ${aboveFiles(reply)} words above the files:\n${text(reply)}`);
    assert.match(summaryOf(reply), /^Surveyed 4 planes on \d+ frames, ranked by moving comets/mu, summaryOf(reply));
    assert.match(lines[1], /^plane\s+comets\/frame\s+signal\s+growth rate\s+tracks$/u);
    assert.equal(reply.structuredContent.n_z_planes, 4);
    assert.equal(reply.structuredContent.planes.filter(row => row.tracked).length, 1);
    // The page is a file the reply names, not an attachment: inline, all 51 planes of the demo
    // stack made a 9 MB reply the app's assistant could not parse. Reply and fields under 100 KB.
    assert(!reply.content.some(part => part.type === 'resource'), 'the reply attaches no page');
    assert(replyBytes(reply) < 100_000, `mt_track_planes reply is ${replyBytes(reply)} bytes`);
    const galleryHtml = readFileSync(reply.structuredContent.gallery_html, 'utf8');
    assert.equal(/<title>([^<]+)<\/title>/u.exec(galleryHtml)?.[1],
      'Tracked 1 of 4 surveyed planes · stack.ome.tif · mtrack review gallery');
    assert(lines.includes('Next: save planes-gallery.html as an artifact.'), text(reply));
    // The page carries its 3D view, and the reply says so above the next step.
    assert(galleryHtml.includes('id="mtrack-volume-data"'), 'the page carries its 3D view');
    assert.equal(lines[lines.indexOf('Next: save planes-gallery.html as an artifact.') - 1],
      'The page\'s 3D button shows the stack in 3D.', text(reply));
    assert.match(listed.description, /side-by-side page with a 3D view\./u);
    assert(lines.includes('Files'), 'the reply lists its files');
    // Everything an assistant needs is in the text: the table and every file.
    assert(text(reply).includes(reply.structuredContent.table_csv), 'the text names the table file');
    assert(text(reply).includes(reply.structuredContent.gallery_html), 'the text names the page file');
    assert.doesNotMatch(text(reply), /^Earlier result/mu, 'a fresh result is not called earlier');

    // The same call after the job finished: the earlier result at once, no new run.
    const started = Date.now();
    const again = await call();
    const seconds = (Date.now() - started) / 1000;
    assert.notEqual(again.isError, true, text(again));
    assert(seconds < 2, `the repeated call took ${seconds.toFixed(1)} s`);
    assert.equal(again.structuredContent.table_csv, reply.structuredContent.table_csv, 'the repeated call ran the job again');
    assert.deepEqual(again.structuredContent.planes, reply.structuredContent.planes);
    assert.equal(again.structuredContent.best_plane, reply.structuredContent.best_plane);
    const reusedLine = text(again).split('\n').find(line => line.startsWith('Earlier result'));
    assert.match(reusedLine ?? '', /^Earlier result: tracked at \d{2}:\d{2} on \d{1,2} [A-Z][a-z]{2} \d{4} and reused\.$/u, text(again));
    assert(reusedLine.split(/\s+/u).length <= 12, 'the reuse line is at most 12 words');
    assert(aboveFiles(again) <= ABOVE_FILES_LIMIT, `mt_track_planes (reused): ${aboveFiles(again)} words above the files:\n${text(again)}`);
    assert.equal(text(again).split('\n')[0], lines[0], 'the repeated reply leads with the same answer');
    assert(!again.content.some(part => part.type === 'resource') && replyBytes(again) < 100_000, 'the repeated reply stays small');

    // One argument changed: a new run.
    const changed = await collect({ channel: 0 });
    assert.notEqual(changed.reply.isError, true, text(changed.reply));
    assert.notEqual(changed.reply.structuredContent.table_csv, reply.structuredContent.table_csv, 'a changed argument reused the earlier run');
    assert.doesNotMatch(text(changed.reply), /^Earlier result/mu);

    // The movie file changed: a new run.
    const later = new Date(Date.now() + 5_000);
    utimesSync(movie, later, later);
    const touched = await collect();
    assert.notEqual(touched.reply.isError, true, text(touched.reply));
    assert.notEqual(touched.reply.structuredContent.table_csv, reply.structuredContent.table_csv, 'a changed movie reused the earlier run');
    assert.doesNotMatch(text(touched.reply), /^Earlier result/mu);

    // One plain line an assistant's code cannot misread: progress, then what to do.
    const stillRunning = /^Still running: (\d+ of 4 planes surveyed|4 planes surveyed, \d+ of 1 tracked|4 planes surveyed, 1 tracked, building the page|\d+ s so far)\. Call mt_track_planes again with the same arguments; it returns the result when done\.$/u;
    for (const line of waits) assert.match(line, stillRunning);
    for (const line of [...changed.waits, ...touched.waits]) assert.match(line, stillRunning);
    assert.match(listed.description, /"Still running"/u, 'the description says what a still-running reply means');
    assert(listed.description.split(/\s+/u).length <= 60, 'the description is at most 60 words');
  });

  // The Python code changes after a result is kept: the same call tracks again
  // and says why, then keeps the new result. A copy of the package stands in
  // for an edited checkout.
  const source = join(directory, 'src');
  cpSync(join(repositoryRoot, 'python', 'src', 'mtrack'), join(source, 'mtrack'), {
    recursive: true, filter: path => !path.includes('__pycache__'),
  });
  await withClient({ MTRACK_PYTHON: python, MTRACK_BATCH_WAIT_MS: '1000', MTRACK_PYTHONPATH: source,
    MTRACK_DATA_HOME: join(directory, 'managed-code') }, async client => {
    const call = () => client.callTool({ name: 'mt_track_planes', arguments: { movie_path: movie, best: 1 } }, undefined, { timeout: 600_000 });
    const collect = async () => {
      let reply = await call();
      for (let tries = 0; tries < 400 && text(reply).startsWith('Still running'); tries += 1) reply = await call();
      return reply;
    };
    const first = await collect();
    assert.notEqual(first.isError, true, text(first));
    const kept = await call();
    assert.equal(kept.structuredContent.table_csv, first.structuredContent.table_csv, 'unchanged code did not reuse the result');
    assert.match(text(kept), /^Earlier result: /mu);
    appendFileSync(join(source, 'mtrack', 'planes.py'), '\n# An edit after the result was kept.\n');
    const again = await collect();
    assert.notEqual(again.isError, true, text(again));
    assert.notEqual(again.structuredContent.table_csv, first.structuredContent.table_csv, 'changed code reused the earlier result');
    assert.doesNotMatch(text(again), /^Earlier result/mu);
    const why = text(again).split('\n').filter(line => line === 'Tracked again: the mtrack code changed after the earlier result.');
    assert.equal(why.length, 1, text(again));
    const thenKept = await call();
    assert.equal(thenKept.structuredContent.table_csv, again.structuredContent.table_csv, 'the new result was not kept');
    assert.doesNotMatch(text(thenKept), /^Tracked again/mu, 'the note repeats on a reused result');
  });

  // The package is installed, not configured: Python imports it from a site
  // folder that MTRACK_PYTHONPATH does not name. An edit there tracks again too.
  const site = join(directory, 'site');
  const installed = join(site, 'package');
  cpSync(join(repositoryRoot, 'python', 'src', 'mtrack'), join(installed, 'mtrack'), {
    recursive: true, filter: path => !path.includes('__pycache__'),
  });
  mkdirSync(join(site, 'not-configured'), { recursive: true });
  const venv = spawnSync(python, ['-c', [
    'import pathlib, site, sys, venv',
    'target = pathlib.Path(sys.argv[1])',
    'venv.EnvBuilder(system_site_packages=True, symlinks=True).create(target)',
    'folder = next((target / "lib").glob("python*/site-packages"))',
    '(folder / "installed_mtrack.pth").write_text("\\n".join([sys.argv[2], *site.getsitepackages()]) + "\\n")',
  ].join('\n'), join(site, 'venv'), installed], { encoding: 'utf8' });
  assert.equal(venv.status, 0, venv.stderr);
  const sitePython = join(site, 'python');
  writeFileSync(sitePython, `#!/bin/sh\nexport OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2\nexec "${join(site, 'venv', 'bin', 'python')}" "$@"\n`);
  chmodSync(sitePython, 0o755);
  await withClient({ MTRACK_PYTHON: sitePython, MTRACK_BATCH_WAIT_MS: '1000', MTRACK_PYTHONPATH: join(site, 'not-configured'),
    MTRACK_DATA_HOME: join(directory, 'managed-site') }, async client => {
    const call = () => client.callTool({ name: 'mt_track_planes', arguments: { movie_path: movie, best: 1 } }, undefined, { timeout: 600_000 });
    const collect = async () => {
      let reply = await call();
      for (let tries = 0; tries < 400 && text(reply).startsWith('Still running'); tries += 1) reply = await call();
      return reply;
    };
    const first = await collect();
    assert.notEqual(first.isError, true, text(first));
    const kept = await call();
    assert.equal(kept.structuredContent.table_csv, first.structuredContent.table_csv, 'an unchanged installed package did not reuse the result');
    appendFileSync(join(installed, 'mtrack', 'planes.py'), '\n# An edit to the installed package.\n');
    const again = await collect();
    assert.notEqual(again.isError, true, text(again));
    assert.notEqual(again.structuredContent.table_csv, first.structuredContent.table_csv, 'an edited installed package reused the earlier result');
    assert.equal(text(again).split('\n').filter(line => line === 'Tracked again: the mtrack code changed after the earlier result.').length, 1, text(again));
  });
  pass('mt_track_planes: still-running replies count planes in one line; the same call returns the result, then reuses it at once; a changed argument, movie or mtrack code tracks again, configured or installed');
}

/**
 * The app ends a call at 60 s and each "still running" reply costs the person
 * one approval. A planes job that ends 48 s after the call, past the 45 s the
 * other tools wait, is answered by that one call the moment it ends. A stub
 * stands in for the planes run, so the job's length does not depend on load.
 */
export async function testPlanesCallWaitsForTheJob({ withClient, scratch, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const folder = join(scratch, 'track-planes-wait');
  mkdirSync(folder, { recursive: true });
  const movie = join(folder, 'stack.ome.tif');
  writeFileSync(movie, 'read by the stub only');
  const stub = join(folder, 'python');
  writeFileSync(stub, [
    `#!${process.execPath}`,
    "const { spawn } = require('node:child_process');",
    "const { writeFileSync } = require('node:fs');",
    'const args = process.argv.slice(2);',
    "if (!args.includes('planes') || args.includes('--describe')) {",
    `  spawn(${JSON.stringify(python)}, args, { stdio: 'inherit' }).on('exit', code => process.exit(code ?? 1));`,
    '} else setTimeout(() => {',
    "  const out = args[args.indexOf('--out') + 1];",
    "  writeFileSync(out + '/planes.csv', 'plane,rank\\n0,1\\n');",
    "  process.stdout.write(JSON.stringify({ schema: 'mtrack.planes.v1', file: 'stack.ome.tif', movie: args.at(-1),",
    "    n_z_planes: 1, n_frames: 2, survey_frames: [0, 1], ranked: [0], best_plane: null,",
    "    best_sentence: 'No plane was tracked.', planes: [], table_csv: out + '/planes.csv', gallery_html: null,",
    "    seconds: { survey: 1, total: 48 }, reply: ['No plane was tracked.'] }) + '\\n');",
    '}, 48_000);',
    '',
  ].join('\n'));
  chmodSync(stub, 0o755);
  // An empty MTRACK_BATCH_WAIT_MS is unset: each tool's own wait applies.
  await withClient({ MTRACK_PYTHON: stub, MTRACK_BATCH_WAIT_MS: '', MTRACK_DATA_HOME: join(folder, 'managed') }, async client => {
    const started = Date.now();
    const reply = await client.callTool({ name: 'mt_track_planes', arguments: { movie_path: movie } }, undefined, { timeout: 120_000 });
    const seconds = (Date.now() - started) / 1000;
    const first = reply.content.find(part => part.type === 'text')?.text ?? '';
    assert.doesNotMatch(first, /^Still running/u, `a 48 s job took a second call (${seconds} s): ${first}`);
    assert.match(first, /^No plane was tracked\./u, first);
    assert(seconds >= 48 && seconds < 56, `the call answered after ${seconds} s, not when the job ended`);
  });
  pass('mt_track_planes: one call waits up to 55 s, inside the app\'s 60 s, and answers when the job ends');
}

/**
 * A two-channel movie with comets in channel 1 only: mt_track and mt_suggest
 * on channel 1 each name it, and say channels count from 0.
 */
export async function testChannelLine({ withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'two-channels');
  mkdirSync(directory, { recursive: true });
  const movie = join(directory, 'two.ome.tif');
  // The same pixels in a file that calls its channels z planes.
  const mislabeled = join(directory, 'two-as-planes.ome.tif');
  const made = spawnSync(python, ['-c', [
    'import sys',
    'import numpy as np',
    'import tifffile',
    'sys.path.insert(0, sys.argv[2])',
    'from _zstack import comet_stack',
    'stack, _ = comet_stack(n_t=14, n_z=1, size=72, n_comets=10, seed=4)',
    'comets = stack[:, 0]',
    'blank = (100.0 + np.random.default_rng(5).normal(0, 8.0, comets.shape)).clip(0).astype(comets.dtype)',
    'tifffile.imwrite(sys.argv[1], np.stack([blank, comets], axis=1), ome=True, metadata={"axes": "TCYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1, "TimeIncrement": 1.0})',
    'tifffile.imwrite(sys.argv[3], np.stack([blank, comets], axis=1), ome=True, metadata={"axes": "TZYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1, "TimeIncrement": 1.0})',
  ].join('\n'), movie, join(repositoryRoot, 'python', 'tests'), mislabeled], {
    encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') },
  });
  assert.equal(made.status, 0, made.stderr);
  const text = reply => reply.content.find(part => part.type === 'text')?.text ?? '';
  const line = 'Channel 1, the second of 2 (channels count from 0).';
  await withClient({ MTRACK_PYTHON: python, MTRACK_DATA_HOME: join(directory, 'managed') }, async client => {
    const call = (name, extra) => client.callTool({ name, arguments: { movie_path: movie, ...extra } }, undefined, { timeout: 600_000 });
    let tracked = await call('mt_track', { channel: 1 });
    for (let tries = 0; tries < 200 && text(tracked).startsWith('Still running'); tries += 1) tracked = await call('mt_track', { channel: 1 });
    assert.notEqual(tracked.isError, true, text(tracked));
    assert.equal(text(tracked).split('\n')[1], line, text(tracked));
    const suggested = await call('mt_suggest', { channel: 1 });
    assert.notEqual(suggested.isError, true, text(suggested));
    assert.equal(text(suggested).split('\n').filter(entry => entry === line).length, 1, text(suggested));
    // An axes override: the lines follow the axes the suggestion was measured with.
    const overridden = await client.callTool({ name: 'mt_suggest', arguments: { movie_path: mislabeled, axes: 'TCYX', channel: 1 } }, undefined, { timeout: 600_000 });
    assert.notEqual(overridden.isError, true, text(overridden));
    assert.deepEqual(overridden.structuredContent.suggestion, suggested.structuredContent.suggestion);
    const labels = text(overridden).split('\n').filter(entry => /^(Channel |Z: )/u.test(entry));
    assert.deepEqual(labels, [line], text(overridden));
  });
  pass('mt_track and mt_suggest on channel 1 of a two-channel movie name the channel and say channels count from 0, with or without an axes override');
}

/**
 * The reply's "N more planes" counts every tracked plane omitted from the reply table.
 * The 51-plane fixture leaves 48 tracked planes after displaying three.
 */
export async function testPlanesReplyCounts({ scratch, pass }) {
  const { build } = await import('esbuild');
  const { dirname: dirOf } = await import('node:path');
  const { fileURLToPath, pathToFileURL } = await import('node:url');
  const connectorRoot = join(dirOf(fileURLToPath(import.meta.url)), '..');
  const directory = join(scratch, 'planes-reply-counts');
  mkdirSync(directory, { recursive: true });
  await build({ entryPoints: { planes: join(connectorRoot, 'src', 'planes.ts') }, outdir: directory, bundle: true,
    platform: 'node', format: 'esm', target: 'node22', logLevel: 'silent' });
  const { trackPlanesText } = await import(pathToFileURL(join(directory, 'planes.js')));
  const planes = Array.from({ length: 51 }, (_, plane) => ({ plane, rank: plane + 1, comets_per_frame: 100 - plane, signal: 3.5,
    tracked: true, status: 'withheld', growth_rate_um_min: null, n_segments: 100, n_tracks: 300 }));
  const rows = planes.slice(0, 10).map(row => `${row.plane}     ${row.comets_per_frame.toFixed(1)}         3.5     withheld     300`);
  const report = { reply: [
    'Most comets of 51 tracked: plane 0 (100.0 comets per frame). None gave a growth rate: comets are too close to follow and may leave this plane between frames.',
    'Surveyed 51 planes on 6 frames, ranked by moving comets; each tracked plane on its own, in 2-D:',
    'plane  comets/frame  signal  growth rate  tracks', ...rows, '41 more tracked planes in the table file.',
  ], planes, table_csv: join(directory, 'planes.csv'), gallery_html: join(directory, 'planes-gallery.html') };
  const text = trackPlanesText(report);
  const shown = text.split('\n').filter(line => /^\d+ {2,}/u.test(line)).length;
  assert(shown > 0 && shown < 10, text);
  assert.match(text, new RegExp(`^${51 - shown} more planes: planes\\.csv\\.$`, 'mu'), text);
  assert.doesNotMatch(text, /more tracked planes in the table file/u, text);
  assert(aboveFiles(text) <= ABOVE_FILES_LIMIT, text);
  // The page's 3D view keeps its line above the next step; the rows give way to it.
  const viewLine = 'The page\'s 3D button shows the stack in 3D.';
  const viewText = trackPlanesText({ ...report, reply: [...report.reply, viewLine] });
  const viewShown = viewText.split('\n').filter(line => /^\d+ {2,}/u.test(line)).length;
  assert(viewShown > 0 && viewShown < shown, viewText);
  assert(viewText.includes(`${viewLine}\nNext: save planes-gallery.html as an artifact.\n`), viewText);
  assert.match(viewText, new RegExp(`^${51 - viewShown} more planes: planes\\.csv\\.$`, 'mu'), viewText);
  assert(aboveFiles(viewText) <= ABOVE_FILES_LIMIT, viewText);
  // Every plane shown: no count line.
  const few = { ...report, planes: planes.slice(0, 2), reply: [report.reply[0], 'Surveyed 2 planes on 6 frames:', report.reply[2], ...rows.slice(0, 2)] };
  assert.doesNotMatch(trackPlanesText(few), /more planes/u);
  // Count omitted planes separately from the merged projection. If the merged row does not
  // fit, name it separately.
  const mergedRow = { plane: 'merged', rank: null, comets_per_frame: 8, signal: 3.5, tracked: true, status: 'withheld',
    growth_rate_um_min: null, n_segments: 100, n_tracks: 3 };
  const three = { ...report, gallery_html: null, planes: [...planes.slice(0, 3), mergedRow],
    reply: ['Best plane: 1.', 'Surveyed 3 planes; tracked 3.', 'plane  comets/frame  tracks', '1  8  3', '0  6  2', '2  4  1', 'merged  8  3'] };
  const threeText = trackPlanesText(three);
  assert.doesNotMatch(threeText, /more plane|merged projection/u, threeText);
  assert.match(threeText, /^merged {2}8 {2}3$/mu, threeText);
  const oneLeft = { ...three, planes: [...planes.slice(0, 4), mergedRow] };
  assert.match(trackPlanesText(oneLeft), /^1 more plane: planes\.csv\.$/mu, trackPlanesText(oneLeft));
  const many = { ...report, planes: [...planes, mergedRow], reply: [...report.reply.slice(0, -1), 'merged  8.0  3.5  withheld  300'] };
  const manyText = trackPlanesText(many);
  const manyShown = manyText.split('\n').filter(line => /^\d+ {2,}/u.test(line)).length;
  assert.match(manyText, new RegExp(`^${51 - manyShown} more planes(?: and the merged projection)?: planes\\.csv\\.$`, 'mu'), manyText);
  assert.notEqual(/^merged /mu.test(manyText), / and the merged projection/u.test(manyText), manyText);
  assert(aboveFiles(manyText) <= ABOVE_FILES_LIMIT, manyText);
  pass(`mt_track_planes counts the planes it leaves out of the reply against planes.csv (${51 - shown} of 51)`);
}

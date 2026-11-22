#!/usr/bin/env node

/**
 * Batch cache folders identify the movies, groups, settings, code digests and file
 * stamps. Check that changing the code or a movie produces a separate folder and
 * preserves the existing batch.
 *
 *     node connector/scripts/batch-folder-check.mjs
 */

import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { build } from 'esbuild';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-batch-folder-'));
const outfile = join(scratch, 'batch.mjs');
await build({
  entryPoints: [join(connectorRoot, 'src', 'batch.ts')],
  bundle: true, platform: 'node', format: 'esm', outfile, logLevel: 'error',
});
const { batchKey, batchMovieStamp, managedBatchName, sameBatchMovie } = await import(pathToFileURL(outfile));
assert.equal(typeof managedBatchName, 'function', 'batch.ts names no managed batch folder from the running code');

// Two small movie files and one results root.
const movies = join(scratch, 'movies');
const root = join(scratch, 'results');
mkdirSync(movies);
mkdirSync(root);
const paths = ['DMSO_a.tif', 'Tax_b.tif'].map(name => join(movies, name));
paths.forEach((path, index) => writeFileSync(path, Buffer.alloc(64 + index)));
const key = batchKey(paths.map((path, index) => ({ path, group: index === 0 ? 'DMSO' : 'taxol' })), {});
const stamps = () => paths.map(path => statSync(path));

const current = { python: 'a'.repeat(64), connector: 'b'.repeat(64) };
const older = { python: 'c'.repeat(64), connector: 'd'.repeat(64) };
const store = (name, source, trackedAt) => {
  mkdirSync(join(root, name));
  const manifest = {
    schema: 'mtrack.batch/1', key, options: {}, threshold: { value: 5.3, source: 'common', range: [5.3, 7.8] },
    movies: paths.map(path => ({ path, state: 'tracked', trackedAt, source })),
  };
  writeFileSync(join(root, name, 'batch.json'), JSON.stringify(manifest));
  return readFileSync(join(root, name, 'batch.json'), 'utf8');
};

// The fixture covers a directory keyed only by settings and one keyed with a different
// source digest.
const earlierRule = `batch-${key.slice(0, 16)}`;
const olderText = store(earlierRule, older, '2026-11-18T03:43:32.935Z');
const olderName = managedBatchName(key, older, stamps());
store(olderName, older, '2026-11-18T03:43:32.935Z');
// A batch tracked by the running code from these same files.
const currentName = managedBatchName(key, current, stamps());
store(currentName, current, '2026-11-19T05:00:00.000Z');

// The call picks the current code's batch, never the older one.
assert.notEqual(currentName, earlierRule, 'the call would answer from the batch older code stored under the key alone');
assert.notEqual(currentName, olderName, 'the call would answer from the batch older code stored');
const picked = JSON.parse(readFileSync(join(root, currentName, 'batch.json'), 'utf8'));
assert.deepEqual(picked.movies.map(movie => movie.source), [current, current]);
// The same request, code and files give the same folder, so a finished batch is collected, not run again.
assert.equal(managedBatchName(key, current, stamps()), currentName);
assert.match(currentName, /^batch-[0-9a-f]{16}$/u);

// Other code: Python alone, or the connector alone, gives another folder.
assert.notEqual(managedBatchName(key, { ...current, python: older.python }, stamps()), currentName);
assert.notEqual(managedBatchName(key, { ...current, connector: older.connector }, stamps()), currentName);
assert.notEqual(managedBatchName(key, { ...current, python: null }, stamps()), currentName);

// A movie changed since: another folder, tracked afresh, with no error.
const first = statSync(paths[0]);
utimesSync(paths[0], first.atime, new Date(first.mtimeMs + 5000));
assert.notEqual(managedBatchName(key, current, stamps()), currentName, 'a changed movie would reuse the stored batch');
writeFileSync(paths[1], Buffer.alloc(99));
assert.notEqual(managedBatchName(key, current, stamps()), currentName);

// Other settings: another key, so another folder.
const otherKey = batchKey(paths.map((path, index) => ({ path, group: index === 0 ? 'DMSO' : 'taxol' })), { marker_mode: 'comet' });
assert.notEqual(managedBatchName(otherKey, current, stamps()), managedBatchName(key, current, stamps()));

// An .oif movie's pixels live in its companion folder. Changing a plane file changes the
// movie identity and its batch folder, even when the .oif itself is unchanged.
const oif = join(movies, 'DMSO_c.oif');
writeFileSync(oif, 'oif header');
mkdirSync(`${oif}.files`);
writeFileSync(join(`${oif}.files`, 's_C001T001.tif'), Buffer.alloc(32));
const oifPaths = [oif, paths[1]];
const oifKey = batchKey(oifPaths.map((path, index) => ({ path, group: index === 0 ? 'DMSO' : 'taxol' })), {});
const oifName = managedBatchName(oifKey, current, oifPaths.map(batchMovieStamp));
const recorded = { path: oif, ...batchMovieStamp(oif) };
assert.equal(sameBatchMovie(recorded), true, 'an unchanged .oif reads as changed');
const oifStat = statSync(oif);
writeFileSync(join(`${oif}.files`, 's_C001T001.tif'), Buffer.alloc(33));
assert.equal(statSync(oif).mtimeMs, oifStat.mtimeMs, 'the .oif itself changed');
assert.notEqual(managedBatchName(oifKey, current, oifPaths.map(batchMovieStamp)), oifName, 'a changed .oif plane file would reuse the stored batch');
assert.equal(sameBatchMovie(recorded), false, 'a changed .oif plane file passes the staleness check');
// A movie with no companion files keeps the folder name it had before.
assert.deepEqual(batchMovieStamp(paths[1]), { size: statSync(paths[1]).size, mtimeMs: statSync(paths[1]).mtimeMs });
// A record written without a companion stamp: unchanged for a movie that has
// none, changed for an .oif, whose plane files it never saw.
const { companions: _never, ...unstampedOif } = { path: oif, ...batchMovieStamp(oif) };
assert.equal(sameBatchMovie(unstampedOif), false, 'an .oif recorded without its plane files reads as unchanged');
assert.equal(sameBatchMovie({ path: paths[1], ...batchMovieStamp(paths[1]) }), true, 'a movie with no plane files reads as changed');
// An .oif whose companion folder holds nothing still records a stamp, so it
// is not counted as changed every call, and a record without one is changed.
const bare = join(movies, 'bare.oif');
writeFileSync(bare, 'oif header');
mkdirSync(`${bare}.files`);
assert.equal(batchMovieStamp(bare).companions, '');
assert.equal(sameBatchMovie({ path: bare, ...batchMovieStamp(bare) }), true);
const { companions: _none, ...unstampedBare } = { path: bare, ...batchMovieStamp(bare) };
assert.equal(sameBatchMovie(unstampedBare), false, 'an .oif recorded without its plane files reads as unchanged');

// Nothing here wrote over the older batch.
assert.equal(readFileSync(join(root, earlierRule, 'batch.json'), 'utf8'), olderText);

console.log('batch-folder-check: a stored batch answers only when the same code tracked the same movie files with the same settings');

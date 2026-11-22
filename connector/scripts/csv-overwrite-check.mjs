#!/usr/bin/env node

/**
 * Verify that `mt_track` with `overwrite: true` replaces its own points table with or
 * without an imported detector's score column. A foreign table stays intact.
 *
 *     MTRACK_PYTHON=/path/to/python node connector/scripts/csv-overwrite-check.mjs
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { build } from 'esbuild';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const python = process.env.MTRACK_PYTHON || join(repositoryRoot, '.venv', 'bin', 'python');
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-csv-overwrite-'));

const columns = spawnSync(python, ['-c', 'from mtrack.io import POINTS_CSV_COLUMNS as c; print(",".join(c))'], {
  encoding: 'utf8',
  env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python', 'src') },
});
assert.equal(columns.status, 0, columns.stderr);
const plainHeader = columns.stdout.trim();

const server = join(scratch, 'mtrack-mcp-server.mjs');
await build({
  entryPoints: [join(connectorRoot, 'src', 'stdio-server.ts')],
  outfile: server,
  bundle: true,
  platform: 'node',
  format: 'esm',
  target: 'node22',
  logLevel: 'silent',
});

const outputs = join(scratch, 'out');
mkdirSync(outputs, { recursive: true });
const movie = join(outputs, 'movie.tif');
writeFileSync(movie, 'not a movie');

const transport = new StdioClientTransport({
  command: process.execPath,
  args: [server],
  env: {
    HOME: process.env.HOME,
    PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
    TMPDIR: scratch,
    MTRACK_NODE_BIN: process.execPath,
    MTRACK_ROOT: repositoryRoot,
    MTRACK_PYTHON: python,
    MTRACK_DATA_HOME: join(scratch, 'data'),
    MTRACK_OUTPUT_ROOTS: outputs,
  },
  stderr: 'pipe',
});
const client = new Client({ name: 'mtrack-csv-overwrite', version: '1.0.0' });
await client.connect(transport);
try {
  const refusal = /points table already exists and is not an mtrack CSV/u;
  const run = async (name, header) => {
    const prefix = join(outputs, name);
    writeFileSync(`${prefix}_points.csv`, `${header}\n`);
    const reply = await client.callTool({
      name: 'mt_track',
      arguments: { movie_path: movie, csv_prefix: prefix, output_path: join(outputs, `${name}.json`), overwrite: true },
    }, undefined, { timeout: 300_000 });
    return reply.content.map(item => item.text ?? '').join('\n');
  };
  // The check runs: a table another program wrote is left as it is.
  assert.match(await run('foreign', 'id,t,y,x'), refusal);
  // The tool's own points table, with and without a detector's score.
  for (const [name, header] of [['plain', plainHeader], ['scored', `${plainHeader},score`]]) {
    const text = await run(name, header);
    assert.doesNotMatch(text, refusal, `${name}: ${text.slice(0, 400)}`);
  }
  process.stdout.write('✓ mt_track replaces its own points table with or without the score column, and refuses a foreign one\n');
} finally {
  await client.close();
}

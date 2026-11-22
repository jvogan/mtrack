#!/usr/bin/env node
/**
 * Bundle the MCP server to a single `.mjs`.
 *
 * One file with no runtime `node_modules` lookup means the registered launcher
 * path is the whole dependency: the connector cannot half-start because an
 * install was pruned.
 */

import { build } from 'esbuild';
import { mkdirSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const entry = join(connectorRoot, 'src', 'stdio-server.ts');
const outfile = join(connectorRoot, 'dist', 'mtrack-mcp-server.mjs');

export async function buildServer({ entryPoint = entry, out = outfile } = {}) {
  mkdirSync(dirname(out), { recursive: true });
  await build({
    entryPoints: [entryPoint],
    outfile: out,
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    // Keep dependency licence banners in the redistributed single-file bundle.
    // dist/THIRD_PARTY_NOTICES.txt carries the corresponding full texts.
    legalComments: 'eof',
    logLevel: 'warning',
  });
  return out;
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  try {
    process.stdout.write(`Wrote MCP server ${await buildServer()}\n`);
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

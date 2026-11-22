#!/usr/bin/env node
/** Real Python 3.10+ safe-path integration smoke for CI/release preflight. */

import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { build } from 'esbuild';

import { resolveInterpreter as resolveInstallerInterpreter } from './lib/python-env.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const configured = process.env.MTRACK_PYTHON?.trim();
if (!configured || !configured.startsWith('/')) {
  throw new Error('Set MTRACK_PYTHON to the absolute Python 3.10+ interpreter under test.');
}

/**
 * The commands in the usage block of `mtrack --help`: the command group, the
 * last brace group of the block followed by `...`. The block starts at the
 * `usage: mtrack` line and ends at the first blank line, so a list further
 * down the help text does not count. The choices of an option are not
 * commands, whether the option is optional (in brackets) or required (a flag
 * followed by its brace group).
 */
function commandsFromUsage(helpText) {
  const header = /^usage: mtrack(?=\s)/mu.exec(helpText);
  if (!header) return [];
  const end = helpText.indexOf('\n\n', header.index);
  let block = end === -1 ? helpText.slice(header.index) : helpText.slice(header.index, end);
  for (let previous = ''; previous !== block;) {
    previous = block;
    block = block.replace(/\[[^[\]]*\]/gu, ' ');
  }
  block = block.replace(/(?<![\w-])-{1,2}[\w-]+\s+\{[^{}]*\}(?:\s+\.\.\.)?/gu, ' ');
  const groups = [...block.matchAll(/\{([^{}]+)\}\s+\.\.\./gu)];
  return groups.at(-1)?.[1].split(',') ?? [];
}

const usageSamples = [
  ['an option with choices before the commands', 'usage: mtrack [-h] [--format {text,json}]\n              {track,check}\n              ...\n\npositional arguments:\n  {track,check}\n', ['track', 'check']],
  ['an option that takes several values', 'usage: mtrack [--only {a,b} ...] {track,check} ...\n\noptions:\n', ['track', 'check']],
  ['a required option with choices', 'usage: mtrack --format {text,json} {track,check} ...\n\n', ['track', 'check']],
  ['a required option that takes the rest of the line', 'usage: mtrack [-h] --profile {text,json} ...\n              {track,check}\n              ...\n\noptions:\n', ['track', 'check']],
  ['the commands as the choices of a required option', 'usage: mtrack [-h] --profile {track,check} ...\n\npositional arguments:\n', []],
  ['a usage line without the list', 'usage: mtrack COMMAND\n\npositional arguments:\n  {track,check}\n    track   run\n', []],
  ['another program', 'usage: other [-h] {track,check} ...\n\n', []],
  ['help text without a usage line', 'options:\n  {track,check} ...\n', []],
];
for (const [label, text, expected] of usageSamples) {
  assert.deepEqual(commandsFromUsage(text), expected, `usage parsing: ${label}`);
}

const scratch = mkdtempSync(join(tmpdir(), 'mtrack-python-compat-'));
try {
  const hostileCwd = join(scratch, 'hostile-cwd');
  const dataHome = join(scratch, 'data-home');
  const moduleOut = join(scratch, 'python.js');
  mkdirSync(hostileCwd);
  mkdirSync(dataHome);
  const shadowMarker = join(scratch, 'cwd-shadow-loaded');
  for (const name of ['mtrack.py', 'runpy.py', 'sitecustomize.py']) {
    writeFileSync(
      join(hostileCwd, name),
      `from pathlib import Path\nPath(${JSON.stringify(shadowMarker)}).write_text(${JSON.stringify(name)})\nraise RuntimeError("cwd shadow loaded")\n`,
    );
  }

  await build({
    entryPoints: [join(connectorRoot, 'src', 'python.ts')],
    outfile: moduleOut,
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    logLevel: 'silent',
  });
  const runtime = await import(pathToFileURL(moduleOut));
  const environment = {
    ...process.env,
    // Exercise the documented override itself. Replacing it with `auto` here
    // allowed a checkout-owned .venv to outrank the interpreter supplied by
    // the release lane, so the smoke was testing a different configuration
    // from the command that invoked it.
    MTRACK_PYTHON: configured,
    MTRACK_ROOT: repositoryRoot,
    MTRACK_PYTHONPATH: join(repositoryRoot, 'python', 'src'),
    MTRACK_DATA_HOME: dataHome,
    VIRTUAL_ENV: dirname(dirname(configured)),
    CONDA_PREFIX: undefined,
    PATH: '',
  };

  const installer = resolveInstallerInterpreter(environment, repositoryRoot);
  assert.equal(installer.ok, true, installer.reason);
  assert.equal(resolve(installer.path), resolve(configured));
  const discovered = runtime.resolveInterpreter(environment, repositoryRoot);
  assert.equal(resolve(discovered.path), resolve(configured));
  const childEnv = runtime.childEnvironment(repositoryRoot, environment);

  const inline = await runtime.runPython(
    discovered.path,
    runtime.buildPythonCodeArgv(
      'import json, sys, mtrack; print(json.dumps({"argv": sys.argv[1:], "file": mtrack.__file__}))',
      ['--literal', 'value with spaces;$(false)'],
    ),
    { cwd: hostileCwd, env: childEnv, timeoutMs: 20_000 },
  );
  assert.equal(inline.exitCode, 0, inline.stderr);
  const receipt = JSON.parse(inline.stdout.trim());
  assert.deepEqual(receipt.argv, ['--literal', 'value with spaces;$(false)']);
  assert(resolve(receipt.file).startsWith(join(repositoryRoot, 'python', 'src')));
  assert.equal(existsSync(shadowMarker), false, 'Python imported a malicious cwd shadow');

  const help = await runtime.runPython(
    discovered.path,
    runtime.buildPythonModuleArgv('mtrack', ['--help']),
    { cwd: hostileCwd, env: childEnv, timeoutMs: 20_000 },
  );
  assert.equal(help.exitCode, 0, help.stderr);
  // The module entry point must reach the real command line, so its usage line
  // must list every command below. A command added later does not break this.
  const listed = commandsFromUsage(help.stdout);
  const reviewed = [
    'track', 'check', 'table', 'suggest', 'synth', 'apply-curation', 'planes', 'gallery',
    'kymograph', 'kymograph-apply-review', 'import-tracks', 'export', 'compare',
  ];
  const unlisted = reviewed.filter((name) => !listed.includes(name));
  assert.deepEqual(unlisted, [], `module help did not list: ${unlisted.join(', ')}`);
  const rejected = await runtime.runPython(
    discovered.path,
    runtime.buildPythonModuleArgv('mtrack', ['not-a-real-command']),
    { cwd: hostileCwd, env: childEnv, timeoutMs: 20_000 },
  );
  assert.notEqual(rejected.exitCode, 0, 'module SystemExit was swallowed');

  const synthOutput = join(scratch, 'synth');
  const synth = await runtime.runPython(
    discovered.path,
    runtime.buildSynthArgv({
      outputDir: synthOutput,
      seed: 41,
      nMicrotubules: 1,
      track: false,
      viewerBundle: false,
    }),
    { cwd: hostileCwd, env: childEnv, timeoutMs: 60_000 },
  );
  assert.equal(synth.exitCode, 0, synth.stderr);
  assert.equal(existsSync(join(synthOutput, 'movie.tif')), true);
  assert.equal(existsSync(join(synthOutput, 'groundtruth.json')), true);
  assert.equal(existsSync(shadowMarker), false, 'real tool loaded a malicious cwd shadow');

  process.stdout.write(
    `Python safe-path compatibility smoke passed: ${configured}; installer + runtime discovery, `
      + 'inline argv, module exit, malicious cwd, and real synth child.\n',
  );
} finally {
  rmSync(scratch, { recursive: true, force: true });
}

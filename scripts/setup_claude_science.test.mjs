#!/usr/bin/env node

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  bootstrapPython,
  classifyServerLogs,
  classifySpawnLog,
  hostAccessRequest,
  hostExecutionExitCode,
  independentCheckEnvironment,
  inspectHostExecution,
  ownsRepoVenv,
  parseArgs,
  productionViewerBuildEnvironment,
  readerInstallCommand,
  repoPipInstallArgs,
  skillPublishPrompt,
  venvFailureAdvice,
  venvPipEnvironment,
  versionAtLeast,
} from './setup_claude_science.mjs';

// Create test scratch space under the system temporary directory.
const scratchRoot = mkdtempSync(join(tmpdir(), 'mtrack-setup-tests-'));

assert.deepEqual(parseArgs([]), {
  check: false,
  sandbox: true,
  npmCi: true,
  help: false,
});
assert.deepEqual(parseArgs(['--no-sandbox', '--skip-npm-ci']), {
  check: false,
  sandbox: false,
  npmCi: false,
  help: false,
});
assert.throws(() => parseArgs(['--check', '--no-sandbox']), /cannot be combined/u);
assert.throws(() => parseArgs(['--unknown']), /Unknown option/u);

assert.equal(versionAtLeast('v22.12.0'), true);
assert.equal(versionAtLeast('v22.11.9'), false);
assert.equal(versionAtLeast('v23.0.0'), true);
assert.equal(versionAtLeast('not-a-version'), false);

const prompt = skillPublishPrompt('/example/microtubules');
assert.match(prompt, /\/example\/microtubules\/skills\/microtubule-tracking\/SKILL\.md/u);
assert.match(prompt, /host\.skills\.edit/u);
assert.match(prompt, /host\.skills\.read/u);
assert.match(prompt, /host\.skills\.publish/u);
assert.match(prompt, /Do not edit[\s\S]*catalog cache/u);
assert.match(prompt, /ask before replacing/u);

const parentEnvironment = {
  PATH: '/example/bin',
  MTRACK_PYTHON: '/answer/selected/by/setup',
  MTRACK_PYTHONPATH: '/answer/source/selected/by/setup',
  MTRACK_VIEWER_BUNDLE: '/unreviewed/viewer.js',
  MTRACK_VIEWER_CSS: '/unreviewed/viewer.css',
  MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER: '1',
  UNRELATED: 'preserved',
};
assert.deepEqual(independentCheckEnvironment(parentEnvironment), {
  PATH: '/example/bin',
  UNRELATED: 'preserved',
});
assert.deepEqual(productionViewerBuildEnvironment(parentEnvironment), {
  PATH: '/example/bin',
  MTRACK_PYTHON: '/answer/selected/by/setup',
  MTRACK_PYTHONPATH: '/answer/source/selected/by/setup',
  UNRELATED: 'preserved',
});

const fixtureLogs = {
  fail: [
    '[claude-science] data dir: /old',
    "[MCP] server 'mtrack-local' connected via stdio (0.100s)",
    '[claude-science] data dir: /current',
    '[MCP] Failed to connect to server \'mtrack-local\': Connection closed',
    '/bin/bash: [REDACTED:MTRACK_ROOT]/connector/scripts/run-mtrack-mcp.sh: Operation not permitted',
  ].join('\n'),
  pass: [
    '[claude-science] data dir: /current',
    '/bin/bash: [REDACTED:MTRACK_ROOT]/connector/scripts/run-mtrack-mcp.sh: Operation not permitted',
    "[MCP] server 'mtrack-local' connected via stdio (0.241s)",
  ].join('\n'),
  unobserved: [
    '[claude-science] data dir: /old',
    '/bin/bash: [REDACTED:MTRACK_ROOT]/connector/scripts/run-mtrack-mcp.sh: Operation not permitted',
    '[claude-science] data dir: /current',
    "[MCP] server 'other-local' connected via stdio (0.125s)",
  ].join('\n'),
};

for (const [name, contents] of Object.entries(fixtureLogs)) {
  writeFileSync(join(scratchRoot, `${name}.spawn.log`), contents, 'utf8');
}
const failed = classifySpawnLog(readFileSync(join(scratchRoot, 'fail.spawn.log'), 'utf8'));
assert.equal(failed.status, 'fail');
assert.match(failed.line, /run-mtrack-mcp\.sh: Operation not permitted/u);
assert.equal(hostExecutionExitCode(failed), 1);

const passed = classifySpawnLog(readFileSync(join(scratchRoot, 'pass.spawn.log'), 'utf8'));
assert.equal(passed.status, 'pass');
assert.match(passed.line, /mtrack-local' connected via stdio/u);
assert.equal(hostExecutionExitCode(passed), 0);

const unobserved = classifySpawnLog(
  readFileSync(join(scratchRoot, 'unobserved.spawn.log'), 'utf8'),
);
assert.equal(unobserved.status, 'unobserved');
assert.match(unobserved.detail, /current Claude Science session/u);
assert.match(unobserved.line, /data dir: \/current/u);
assert.equal(hostExecutionExitCode(unobserved), 2);

const missing = inspectHostExecution(join(scratchRoot, 'no-such-logs-directory'));
assert.equal(missing.status, 'unobserved');
assert.match(missing.detail, /no server-YYYYMMDD\.log/u);
assert.match(missing.detail, /spawn\.log is missing or unreadable/u);

// Runtime 0.1.72 layout: dated server logs, one or more daemon generations per
// file. Shapes copied from the real files' line formats, not their contents.
const daemonStart = iso => `--- daemon start ${iso} pid=4242 (tee) ---`;
const connected = "[MCP] server 'mtrack-local' connected via stdio (7.648s)";
const lazily = "[MCPPool] Lazily connecting to 'mtrack-local' (refCount=1)";
const refused = '/bin/bash: [REDACTED:MTRACK_ROOT]/connector/scripts/run-mtrack-mcp.sh: Operation not permitted';
const connectFailed = "[MCP] Failed to connect to server 'mtrack-local': Connection closed";

const serverPass = classifyServerLogs([{
  name: 'server-20261111.log',
  text: ['', daemonStart('2026-11-11T20:25:15.246Z'), '[daemon] listening on 127.0.0.1:8765 (pid 4242, version 0.1.72)', lazily, connected].join('\n'),
}]);
assert.equal(serverPass.status, 'pass');
assert.equal(serverPass.source, 'server-20261111.log');
assert.equal(serverPass.lineNumber, 5);
assert.equal(serverPass.startedAtMs, Date.parse('2026-11-11T20:25:15.246Z'));

const serverOldSessionOnly = classifyServerLogs([{
  name: 'server-20261111.log',
  text: [daemonStart('2026-11-11T08:00:00.000Z'), connected, daemonStart('2026-11-11T20:25:15.246Z'), lazily].join('\n'),
}]);
assert.equal(serverOldSessionOnly.status, 'unobserved', 'a pass from an earlier daemon generation counted');
assert.match(serverOldSessionOnly.detail, /current Claude Science session/u);

const serverMount = classifyServerLogs([{
  name: 'server-20261111.log',
  text: [daemonStart('2026-11-11T20:25:15.246Z'), connectFailed, refused].join('\n'),
}]);
assert.equal(serverMount.status, 'fail');
assert.equal(serverMount.cause, 'mount');
assert.equal(hostExecutionExitCode(serverMount), 1);

const serverConnect = classifyServerLogs([{
  name: 'server-20261111.log',
  text: [daemonStart('2026-11-11T20:25:15.246Z'), connectFailed].join('\n'),
}]);
assert.equal(serverConnect.status, 'fail');
assert.equal(serverConnect.cause, 'connect');

// A generation that started before midnight continues in the next day's file.
const spansMidnight = classifyServerLogs([
  { name: 'server-20261110.log', text: [daemonStart('2026-11-10T23:50:00.000Z'), lazily].join('\n') },
  { name: 'server-20261111.log', text: ['[perf] unrelated', connected].join('\n') },
]);
assert.equal(spansMidnight.status, 'pass');
assert.equal(spansMidnight.source, 'server-20261111.log');

const noMarker = classifyServerLogs([{ name: 'server-20261111.log', text: connected }]);
assert.equal(noMarker.status, 'unobserved');
assert.match(noMarker.detail, /no "--- daemon start" marker/u);

function logsDirectory(name, { server = {}, spawn = null, spawnMtime = null }) {
  const directory = join(scratchRoot, name);
  mkdirSync(directory);
  for (const [file, lines] of Object.entries(server)) {
    writeFileSync(join(directory, file), lines.join('\n'), 'utf8');
  }
  if (spawn !== null) {
    const spawnPath = join(directory, 'spawn.log');
    writeFileSync(spawnPath, spawn.join('\n'), 'utf8');
    if (spawnMtime !== null) utimesSync(spawnPath, spawnMtime, spawnMtime);
  }
  return directory;
}

// The reported failure: a successful call in the current session, while
// spawn.log was last written a day earlier and has no mtrack line.
const liveRun = inspectHostExecution(logsDirectory('live-run', {
  server: { 'server-20261111.log': [daemonStart('2026-11-11T20:25:15.246Z'), lazily, connected] },
  spawn: ['[claude-science] data dir: /old', '[daemon] gracefulExit(0) via SIGTERM'],
  spawnMtime: new Date('2026-11-10T21:08:00.000Z'),
}));
assert.equal(liveRun.status, 'pass');
assert.equal(hostExecutionExitCode(liveRun), 0);
assert.match(liveRun.notes.join(' '), /predates the current daemon session/u);

// A stale spawn.log failure must not override the current session either.
const staleFailure = inspectHostExecution(logsDirectory('stale-failure', {
  server: { 'server-20261111.log': [daemonStart('2026-11-11T20:25:15.246Z'), connected] },
  spawn: ['[claude-science] data dir: /old', refused],
  spawnMtime: new Date('2026-11-10T21:08:00.000Z'),
}));
assert.equal(staleFailure.status, 'pass');

// Older runtimes: no server log mentions mtrack, spawn.log is fresh and does.
const legacyFresh = inspectHostExecution(logsDirectory('legacy-fresh', {
  server: { 'server-20261111.log': [daemonStart('2026-11-11T20:25:15.246Z'), lazily] },
  spawn: ['[claude-science] data dir: /current', connected],
  spawnMtime: new Date('2026-11-11T21:00:00.000Z'),
}));
assert.equal(legacyFresh.status, 'pass');
assert.equal(legacyFresh.source, 'spawn.log');

// No server logs at all: spawn.log alone decides, as before.
const spawnOnly = inspectHostExecution(logsDirectory('spawn-only', {
  spawn: ['[claude-science] data dir: /current', refused],
}));
assert.equal(spawnOnly.status, 'fail');
assert.equal(spawnOnly.cause, 'mount');
assert.equal(spawnOnly.source, 'spawn.log');

// Two current sources that disagree: the failure wins.
const disagreement = inspectHostExecution(logsDirectory('disagreement', {
  server: { 'server-20261111.log': [daemonStart('2026-11-11T20:25:15.246Z'), connected] },
  spawn: ['[claude-science] data dir: /current', refused],
  spawnMtime: new Date('2026-11-11T21:00:00.000Z'),
}));
assert.equal(disagreement.status, 'fail');
assert.equal(disagreement.source, 'spawn.log');

// Only the three newest dated logs are read, in date order.
const manyDays = inspectHostExecution(logsDirectory('many-days', {
  server: {
    'server-20261101.log': [daemonStart('2026-11-01T10:00:00.000Z'), connected],
    'server-20261109.log': [daemonStart('2026-11-09T10:00:00.000Z'), refused],
    'server-20261110.log': ['[perf] unrelated'],
    'server-20261111.log': [daemonStart('2026-11-11T10:00:00.000Z'), lazily],
  },
}));
assert.equal(manyDays.status, 'unobserved');

// Check that the venv bootstrap tries a tested interpreter before unversioned `python3`.
function fakeBin(name, executables) {
  const directory = join(scratchRoot, name);
  mkdirSync(directory, { recursive: true });
  for (const executable of executables) {
    const file = join(directory, executable);
    writeFileSync(file, '#!/bin/sh\n');
    chmodSync(file, 0o755);
  }
  return directory;
}
const bothPythons = fakeBin('bin-both', ['python3', 'python3.12']);
assert.equal(bootstrapPython({ PATH: bothPythons }), join(bothPythons, 'python3.12'));
const barePython = fakeBin('bin-bare', ['python3']);
assert.equal(bootstrapPython({ PATH: barePython }), join(barePython, 'python3'));
assert.equal(bootstrapPython({ PATH: fakeBin('bin-none', []) }), null);
assert.equal(
  bootstrapPython({ PATH: bothPythons, MTRACK_BOOTSTRAP_PYTHON: '/opt/py/bin/python3.10' }),
  '/opt/py/bin/python3.10',
);
assert.throws(
  () => bootstrapPython({ PATH: bothPythons, MTRACK_BOOTSTRAP_PYTHON: 'python3.10' }),
  /must be an absolute path/u,
);
// A candidate that exists but does not run (an unselected pyenv shim) is
// skipped, and the next one that runs is chosen.
function scriptBin(name, scripts) {
  const directory = join(scratchRoot, name);
  mkdirSync(directory, { recursive: true });
  for (const [executable, body] of Object.entries(scripts)) {
    const file = join(directory, executable);
    writeFileSync(file, `#!/bin/sh\n${body}\n`);
    chmodSync(file, 0o755);
  }
  return directory;
}
const brokenFirst = scriptBin('bin-broken-first', { 'python3.12': 'exit 127', 'python3.10': 'exit 0' });
assert.equal(bootstrapPython({ PATH: brokenFirst }), join(brokenFirst, 'python3.10'));
assert.equal(bootstrapPython({ PATH: scriptBin('bin-all-broken', { 'python3.12': 'exit 1', python3: 'exit 1' }) }), null);

// pip runs with the venv's bin first on PATH: a source build that calls
// `env python` (scikit-image on 3.15) fails without it.
const venvRoot = join(scratchRoot, 'repo', '.venv');
const pipEnvironment = venvPipEnvironment(venvRoot, { PATH: '/usr/bin:/bin', HOME: '/h' });
assert.equal(pipEnvironment.PATH, `${join(venvRoot, 'bin')}:/usr/bin:/bin`);
assert.equal(pipEnvironment.VIRTUAL_ENV, venvRoot);
assert.equal(pipEnvironment.HOME, '/h');
// Variables that move pip's destination are dropped; index and proxy settings
// are kept.
const destinations = { PIP_TARGET: '/elsewhere/target', PIP_PREFIX: '/elsewhere/prefix', PIP_USER: '1', PIP_ROOT: '/elsewhere/root', PYTHONUSERBASE: '/elsewhere/user' };
const redirected = venvPipEnvironment(venvRoot, { PATH: '/usr/bin', ...destinations, PIP_INDEX_URL: 'https://index.example/simple', HTTPS_PROXY: 'http://proxy.example:3128' });
for (const name of Object.keys(destinations)) assert.equal(name in redirected, false, `${name} reaches the .venv pip install`);
assert.equal(redirected.PIP_INDEX_URL, 'https://index.example/simple');
assert.equal(redirected.HTTPS_PROXY, 'http://proxy.example:3128');

// A failed install names why the retry repeats it and how to choose another
// interpreter.
const advice = venvFailureAdvice(venvRoot);
assert.match(advice, /reuses this \.venv/u);
assert.match(advice, /MTRACK_BOOTSTRAP_PYTHON/u);
assert.ok(advice.includes(venvRoot), 'the advice names the .venv it reuses');

// The host-folder mount is requested in the app, not granted in a settings
// page, and setup does not read the stored grant.
const setupSource = readFileSync(new URL('./setup_claude_science.mjs', import.meta.url), 'utf8');
assert.ok(!setupSource.includes('Customize -> Permissions'), 'setup still says to grant under Customize -> Permissions');
assert.ok(!/cannot be (read|observed) from a terminal/u.test(setupSource), 'setup still says the grant cannot be read from a terminal');
assert.equal((setupSource.match(/hostAccessRequest\(\)\.map\(/gu) ?? []).length, 2, 'both banners must print hostAccessRequest()');
assert.ok(!setupSource.includes('request_host_access on ${repositoryRoot}'), 'setup prints the untested absolute form');
assert.ok(setupSource.includes('[sandbox] user_read_paths in\\n'), 'the --no-sandbox step does not name config.toml');

// docs/INSTALL.md 2.4 documents the `~/` form; an absolute path is untested.
assert.deepEqual(hostAccessRequest('/home/someone/code/mtrack', '/home/someone'), [
  'Call request_host_access on ~/code/mtrack with mode "rw", then list_host_grants.',
]);
const outsideHome = hostAccessRequest('/external/data/mtrack', '/home/someone');
assert.equal(outsideHome[0], 'Call request_host_access on /external/data/mtrack with mode "rw", then list_host_grants.');
assert.match(outsideHome.join(' '), /outside your home folder\. Whether the tool accepts an absolute path is untested/u);
// A sibling folder that shares the home folder's prefix is not under it.
assert.match(hostAccessRequest('/home/someone2/mtrack', '/home/someone')[0], / on \/home\/someone2\/mtrack /u);
assert.match(hostAccessRequest('/home/someone', '/home/someone')[0], / on \/home\/someone /u);

// createRepoVenv must use the pip helpers, not only define them: the pip call
// passes the venv environment, and a pip failure carries the advice.
const createRepoVenvSource = setupSource.slice(
  setupSource.indexOf('function createRepoVenv()'),
  setupSource.indexOf('function selectPython('),
);
assert.ok(createRepoVenvSource.startsWith('function createRepoVenv()'), 'createRepoVenv not found in setup');
assert.match(
  createRepoVenvSource,
  /run\(repoPython, repoPipInstallArgs\(\), \{\n\s*env: venvPipEnvironment\(venvRoot, process\.env\),\n\s*\}\);/u,
  'the pip install in createRepoVenv does not run with venvPipEnvironment',
);
// One pip call for creation and for a reader added later; no --upgrade, so
// installed packages that satisfy the requirements stay as they are.
assert.deepEqual(repoPipInstallArgs('/example/mtrack'), ['-m', 'pip', 'install', '-e', '/example/mtrack/python[microscope]']);
assert.match(
  createRepoVenvSource,
  /\} catch \(error\) \{\n\s*throw new Error\(`\$\{error\.message\}\\n\$\{venvFailureAdvice\(venvRoot\)\}`\);\n\s*\}/u,
  'a pip failure in createRepoVenv does not carry venvFailureAdvice',
);

// Microscope readers. A stand-in Python answers the reader probe from
// state.json, logs each pip call with its VIRTUAL_ENV, and on pip copies
// after.json over state.json. The probe runs with a fixed PATH and no caller
// variables, so the stand-in finds its files next to itself.
const STAND_IN_PYTHON = `#!/bin/sh
here=$(dirname "$0")
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  printf '%s|%s\\n' "$*" "$VIRTUAL_ENV" >> "$here/pip.log"
  env | grep -E '^(PIP_|PYTHONUSERBASE=)' | sort > "$here/pip-env.log"
  if [ -f "$here/pip-fails" ]; then
    echo "ERROR: No matching distribution found for nd2>=0.12.0,<0.13" >&2
    exit 1
  fi
  if [ -f "$here/after.json" ]; then cp "$here/after.json" "$here/state.json"; fi
  if [ -f "$here/probe-fails-after" ]; then : > "$here/probe-fails"; fi
  echo "Collecting nd2"
  echo "Successfully installed mtrack-0.1.1 nd2-0.12.0"
  exit 0
fi
if [ -f "$here/probe-fails" ]; then
  echo "ModuleNotFoundError: No module named 'mtrack'" >&2
  exit 1
fi
echo MTRACK_SETUP_READERS_READY
cat "$here/state.json"
`;
const READER_ROWS = {
  nd2: { package: 'nd2', formats: ['.nd2'], requirement: 'nd2>=0.12.0,<0.13', python: '3.10' },
  czifile: { package: 'czifile', formats: ['.czi'], requirement: 'czifile>=2026.11.12', python: '3.12' },
  liffile: { package: 'liffile', formats: ['.lif'], requirement: 'liffile>=2026.11.12', python: '3.12' },
  oiffile: { package: 'oiffile', formats: ['.oib', '.oif'], requirement: 'oiffile>=2026.10.15', python: '3.12' },
};
function readerState(python, states) {
  return JSON.stringify({
    python,
    readers: Object.entries(READER_ROWS).map(([name, row]) => ({ ...row, state: states[name] ?? states.all })),
  });
}
function standInRepo(name, { before, after = null, pipFails = false, probeFails = false, probeFailsAfter = false }) {
  const root = join(scratchRoot, name);
  const bin = join(root, '.venv', 'bin');
  mkdirSync(bin, { recursive: true });
  mkdirSync(join(root, 'python', 'src'), { recursive: true });
  writeFileSync(join(root, '.venv', 'pyvenv.cfg'), 'home = /usr/bin\n');
  writeFileSync(join(bin, 'state.json'), before);
  if (after !== null) writeFileSync(join(bin, 'after.json'), after);
  if (pipFails) writeFileSync(join(bin, 'pip-fails'), '');
  if (probeFails) writeFileSync(join(bin, 'probe-fails'), '');
  if (probeFailsAfter) writeFileSync(join(bin, 'probe-fails-after'), '');
  const python = join(bin, 'python');
  writeFileSync(python, STAND_IN_PYTHON);
  chmodSync(python, 0o755);
  return { root, python, pipLog: join(bin, 'pip.log') };
}
const setupModuleUrl = new URL('./setup_claude_science.mjs', import.meta.url).href;
// Runs the step in a child so its stdout is compared byte for byte.
function readerStep(repo, options = {}, environment = process.env) {
  const code = `import { microscopeReaders } from ${JSON.stringify(setupModuleUrl)};\n`
    + `microscopeReaders({ path: ${JSON.stringify(repo.python)} }, ${JSON.stringify({ ...options, root: repo.root })});\n`;
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', code], { encoding: 'utf8', env: environment });
  return {
    status: result.status,
    stdout: result.stdout,
    stderr: result.stderr,
    pip: existsSync(repo.pipLog) ? readFileSync(repo.pipLog, 'utf8') : '',
  };
}
const allMissing = version => readerState(version, { all: 'missing' });
const allPresent = version => readerState(version, { all: 'ok' });
const pipLine = repo => `-m pip install -e ${join(repo.root, 'python')}[microscope]|${join(repo.root, '.venv')}\n`;

// An existing repository .venv without readers gets the extra, through the
// creation pip call and venv environment, and setup prints pip's own line.
const ownedMissing = standInRepo('readers-owned-missing', { before: allMissing('3.12.4'), after: allPresent('3.12.4') });
const installRun = readerStep(ownedMissing, { owned: true });
assert.equal(installRun.status, 0, installRun.stderr);
assert.equal(installRun.pip, pipLine(ownedMissing));
assert.equal(
  installRun.stdout,
  `\n→ ${ownedMissing.python} -m pip install -e ${join(ownedMissing.root, 'python')}[microscope]\n`
  + '✓ Microscope readers installed for .nd2 .czi .lif .oib .oif: Successfully installed mtrack-0.1.1 nd2-0.12.0\n',
);

// A caller's PIP_TARGET (and the other destination variables) does not reach
// the install, so the readers land in the .venv; the index setting does.
const ownedRedirected = standInRepo('readers-owned-pip-target', { before: allMissing('3.12.4'), after: allPresent('3.12.4') });
const redirectedRun = readerStep(ownedRedirected, { owned: true }, {
  ...Object.fromEntries(Object.entries(process.env).filter(([name]) => !/^(PIP_|PYTHONUSERBASE$)/u.test(name))),
  ...destinations,
  PIP_INDEX_URL: 'https://index.example/simple',
});
assert.equal(redirectedRun.status, 0, redirectedRun.stderr);
assert.equal(redirectedRun.pip, pipLine(ownedRedirected));
assert.equal(readFileSync(join(ownedRedirected.root, '.venv', 'bin', 'pip-env.log'), 'utf8'), 'PIP_INDEX_URL=https://index.example/simple\n');

// With every reader present, setup installs nothing and prints nothing.
const ownedPresent = standInRepo('readers-owned-present', { before: allPresent('3.12.4') });
const quietRun = readerStep(ownedPresent, { owned: true });
assert.equal(quietRun.status, 0, quietRun.stderr);
assert.equal(quietRun.stdout, '');
assert.equal(quietRun.pip, '');

// A Python setup does not own gets the command, never an install.
const outside = standInRepo('readers-outside', { before: readerState('3.12.4', { all: 'ok', nd2: 'missing' }), after: allPresent('3.12.4') });
const outsideRun = readerStep(outside, { owned: false });
assert.equal(outsideRun.status, 0, outsideRun.stderr);
assert.equal(outsideRun.pip, '');
assert.equal(
  outsideRun.stdout,
  `! Microscope readers missing for .nd2. Setup does not install into this Python; run: ${outside.python} -m pip install 'nd2>=0.12.0,<0.13'\n`,
);

// Python 3.10 and 3.11 read .nd2 only; setup names the formats that need 3.12.
const old = standInRepo('readers-python310', { before: readerState('3.10.14', { all: 'needs-python', nd2: 'ok' }) });
const oldRun = readerStep(old, { owned: false });
assert.equal(oldRun.status, 0, oldRun.stderr);
assert.equal(oldRun.stdout, '! Python 3.12 or newer reads .czi .lif .oib .oif; this is Python 3.10.14.\n');
assert.equal(oldRun.pip, '');
const oldOwned = standInRepo('readers-python311-owned', {
  before: readerState('3.11.9', { all: 'needs-python', nd2: 'missing' }),
  after: readerState('3.11.9', { all: 'needs-python', nd2: 'ok' }),
});
const oldOwnedRun = readerStep(oldOwned, { owned: true });
assert.equal(oldOwnedRun.pip, pipLine(oldOwned));
assert.ok(
  oldOwnedRun.stdout.endsWith(
    '✓ Microscope readers installed for .nd2: Successfully installed mtrack-0.1.1 nd2-0.12.0\n'
    + '! Python 3.12 or newer reads .czi .lif .oib .oif; this is Python 3.11.9.\n',
  ),
  oldOwnedRun.stdout,
);

// --check installs nothing, names the readers it found, and gives the command
// for the missing ones. The step itself never fails.
const checkMissing = standInRepo('readers-check-missing', { before: allMissing('3.12.4'), after: allPresent('3.12.4') });
const checkMissingRun = readerStep(checkMissing, { owned: true, check: true });
assert.equal(checkMissingRun.status, 0, checkMissingRun.stderr);
assert.equal(checkMissingRun.pip, '');
assert.equal(
  checkMissingRun.stdout,
  '! Microscope readers missing for .nd2 .czi .lif .oib .oif. Install them with: node scripts/setup_claude_science.mjs\n',
);
const checkOutsideRun = readerStep(outside, { owned: false, check: true });
assert.equal(checkOutsideRun.pip, '');
assert.match(checkOutsideRun.stdout, /^! Microscope readers missing for \.nd2\. Setup does not install into this Python; run: \S+ -m pip install 'nd2>=0\.12\.0,<0\.13'\n$/u);
const checkPresentRun = readerStep(ownedPresent, { owned: true, check: true });
assert.equal(checkPresentRun.stdout, '✓ Microscope readers: .nd2 .czi .lif .oib .oif\n');
assert.equal(checkPresentRun.pip, '');

// A failed reader install or probe is one line and setup goes on.
const pipFails = standInRepo('readers-pip-fails', { before: allMissing('3.12.4'), pipFails: true });
const pipFailsRun = readerStep(pipFails, { owned: true });
assert.equal(pipFailsRun.status, 0, pipFailsRun.stderr);
assert.equal(pipFailsRun.pip, pipLine(pipFails));
assert.ok(pipFailsRun.stdout.endsWith(
  '! Microscope readers for .nd2 .czi .lif .oib .oif not installed (ERROR: No matching distribution found for nd2>=0.12.0,<0.13). '
  + `Install them with: ${pipFails.python} -m pip install 'nd2>=0.12.0,<0.13' 'czifile>=2026.11.12' 'liffile>=2026.11.12' 'oiffile>=2026.10.15'\n`,
), pipFailsRun.stdout);
const probeFails = standInRepo('readers-probe-fails', { before: allPresent('3.12.4'), probeFails: true });
const probeFailsRun = readerStep(probeFails, { owned: true });
assert.equal(probeFailsRun.status, 0, probeFailsRun.stderr);
assert.equal(probeFailsRun.stdout, "? Microscope readers not checked: ModuleNotFoundError: No module named 'mtrack'\n");
assert.equal(probeFailsRun.pip, '');
// pip reports success but the readers do not import in this Python (its
// configuration installed them elsewhere): one line with the command, no tick.
const stillMissing = standInRepo('readers-still-missing', { before: allMissing('3.12.4') });
assert.equal(
  readerStep(stillMissing, { owned: true }).stdout,
  `\n→ ${stillMissing.python} -m pip install -e ${join(stillMissing.root, 'python')}[microscope]\n`
  + `! Still missing for .nd2 .czi .lif .oib .oif. Install with: ${stillMissing.python} -m pip install 'nd2>=0.12.0,<0.13' 'czifile>=2026.11.12' 'liffile>=2026.11.12' 'oiffile>=2026.10.15'\n`,
);
// The check after the install fails: one line with the command, no tick, and
// setup goes on.
const probeFailsAfter = standInRepo('readers-probe-fails-after', { before: allMissing('3.12.4'), probeFailsAfter: true });
const probeFailsAfterRun = readerStep(probeFailsAfter, { owned: true });
assert.equal(probeFailsAfterRun.status, 0, probeFailsAfterRun.stderr);
assert.equal(
  probeFailsAfterRun.stdout,
  `\n→ ${probeFailsAfter.python} -m pip install -e ${join(probeFailsAfter.root, 'python')}[microscope]\n`
  + "! Microscope readers for .nd2 .czi .lif .oib .oif not confirmed after the install (ModuleNotFoundError: No module named 'mtrack'). "
  + `Install them with: ${probeFailsAfter.python} -m pip install 'nd2>=0.12.0,<0.13' 'czifile>=2026.11.12' 'liffile>=2026.11.12' 'oiffile>=2026.10.15'\n`,
);

// Some land and some do not: the tick names only those that import.
const partly = standInRepo('readers-partly', { before: allMissing('3.12.4'), after: readerState('3.12.4', { all: 'missing', nd2: 'ok' }) });
assert.equal(
  readerStep(partly, { owned: true }).stdout,
  `\n→ ${partly.python} -m pip install -e ${join(partly.root, 'python')}[microscope]\n`
  + '✓ Microscope readers installed for .nd2: Successfully installed mtrack-0.1.1 nd2-0.12.0\n'
  + `! Still missing for .czi .lif .oib .oif. Install with: ${partly.python} -m pip install 'czifile>=2026.11.12' 'liffile>=2026.11.12' 'oiffile>=2026.10.15'\n`,
);

// Setup owns only a real .venv directory with pyvenv.cfg.
assert.equal(ownsRepoVenv(ownedMissing.root), true);
const linkedRoot = join(scratchRoot, 'readers-linked');
mkdirSync(linkedRoot);
symlinkSync(join(ownedMissing.root, '.venv'), join(linkedRoot, '.venv'));
assert.equal(ownsRepoVenv(linkedRoot), false, 'a symlinked .venv counts as owned');
const notVenvRoot = join(scratchRoot, 'readers-not-venv');
mkdirSync(join(notVenvRoot, '.venv'), { recursive: true });
assert.equal(ownsRepoVenv(notVenvRoot), false);
assert.equal(ownsRepoVenv(join(scratchRoot, 'no-such-root')), false);
assert.equal(readerInstallCommand('/opt/my python/bin/python', [READER_ROWS.nd2]), "'/opt/my python/bin/python' -m pip install 'nd2>=0.12.0,<0.13'");

// MTRACK_PYTHON and a discovered interpreter are never owned, and main runs
// the step right after the Python lines, before any check can fail.
const selectSource = setupSource.slice(setupSource.indexOf('function selectPython('), setupSource.indexOf('export function skillPublishPrompt('));
assert.match(selectSource, /MTRACK_PYTHON is not usable[^\n]*\n\s*return \{ \.\.\.probe, owned: false \};/u);
assert.match(selectSource, /pythonProbe\(discovered\.path\);\n\s*if \(probe\.ok\) return \{ \.\.\.probe, owned: false \};/u);
assert.equal((selectSource.match(/owned: ownsRepoVenv\(\)/gu) ?? []).length, 3, 'every repository-venv return checks ownership');
assert.match(
  setupSource,
  /environments were not modified\.\\n'\);\n\s*microscopeReaders\(python, \{ owned: python\.owned, check: options\.check \}\);\n\n\s*if \(options\.check\) \{/u,
);
// The probe asks mtrack's own reader table and import check.
const microscopeSource = readFileSync(new URL('../python/src/mtrack/_microscope.py', import.meta.url), 'utf8');
for (const name of ['FORMATS: dict[str, Format]', 'def _import_reader(fmt: Format, name: str)', 'class ReaderMissing(', 'min_python:', 'def requirement(self)']) {
  assert.ok(microscopeSource.includes(name), `the reader probe relies on ${name} in mtrack/_microscope.py`);
}

// A start through a symlinked folder (on macOS /tmp is one) or with
// --preserve-symlinks-main runs the script. The entry check compares the path
// as given and then its real path; a mismatch exits 0 and prints nothing.
const checkoutRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const checkoutAlias = join(scratchRoot, 'checkout-alias');
symlinkSync(checkoutRoot, checkoutAlias);
for (const [script, firstLine] of [
  ['scripts/setup_claude_science.mjs', 'Set up mtrack for Claude Science from a source checkout.'],
  ['connector/scripts/install-local.mjs', 'Register the local mtrack connector with Claude Science.'],
]) {
  for (const [label, argv] of [
    ['the plain path', [join(checkoutRoot, script)]],
    ['a symlinked folder', [join(checkoutAlias, script)]],
    ['a symlinked folder, keeping the path as given', ['--preserve-symlinks-main', join(checkoutAlias, script)]],
  ]) {
    const started = spawnSync(process.execPath, [...argv, '--help'], { encoding: 'utf8' });
    assert.equal(started.status, 0, `${script} through ${label}: ${started.stderr}`);
    assert.ok(started.stdout.startsWith(firstLine), `${script} through ${label} printed: ${JSON.stringify(started.stdout.slice(0, 120))}`);
  }
}
// caveat-list-regressions.mjs needs esbuild, which this gate does not install,
// so its entry check is held to the same function text as the scripts above
// and as scripts/setup_codex.mjs, whose test starts it every way.
const isMainText = path => {
  const source = readFileSync(join(checkoutRoot, path), 'utf8');
  const start = source.indexOf('function isMain() {');
  assert.ok(start >= 0, `${path} defines isMain()`);
  return source.slice(start, source.indexOf('\n}\n', start) + 2);
};
for (const path of [
  'scripts/setup_claude_science.mjs',
  'connector/scripts/install-local.mjs',
  'connector/scripts/caveat-list-regressions.mjs',
]) {
  assert.equal(isMainText(path), isMainText('scripts/setup_codex.mjs'), `${path} has the entry check of setup_codex.mjs`);
  assert.match(readFileSync(join(checkoutRoot, path), 'utf8'), /\nif \(isMain\(\)\) /u, `${path} calls isMain()`);
  assert.match(readFileSync(join(checkoutRoot, path), 'utf8'), /resolve\(dirname\(realpathSync\(fileURLToPath\(import\.meta\.url\)\)\), '\.\.'\)/u, `${path} finds its root from its own real path`);
}

process.stdout.write('Claude Science setup tests passed: 127 assertions\n');

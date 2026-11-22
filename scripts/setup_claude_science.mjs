#!/usr/bin/env node
/**
 * Build, verify, and register the source-checkout connector for Claude Science.
 *
 * This deliberately does not write to Claude Science's application-owned
 * Python environment or its on-disk skill catalog cache. The connector imports
 * mtrack from this checkout through PYTHONPATH. Skill publication is a
 * supported in-app host.skills API operation, so this command prints the exact
 * one-time prompt for that final step.
 */

import {
  accessSync,
  constants,
  existsSync,
  lstatSync,
  readdirSync,
  readFileSync,
  realpathSync,
  statSync,
} from 'node:fs';
import { homedir } from 'node:os';
import { delimiter, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';

import {
  resolveInterpreter,
  runtimeImportNames,
} from '../connector/scripts/lib/python-env.mjs';
import { isolatedPythonCodeArgv } from '../connector/scripts/lib/python-safe-path.mjs';
import { productionViewerBuildEnvironment } from '../connector/scripts/lib/viewer-build-environment.mjs';

export { productionViewerBuildEnvironment };

const repositoryRoot = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), '..');
const connectorRoot = join(repositoryRoot, 'connector');
const skillPath = join(repositoryRoot, 'skills', 'microtubule-tracking', 'SKILL.md');
const repoPython = join(repositoryRoot, '.venv', 'bin', 'python');
const logsDirectoryPath = join(homedir(), '.claude-science', 'logs');
const READY = 'MTRACK_SETUP_PYTHON_READY';
const MINIMUM_NODE = [22, 12, 0];
const HOST_EXECUTION_EXIT = {
  pass: 0,
  fail: 1,
  unobserved: 2,
};

function usage() {
  return `Set up mtrack for Claude Science from a source checkout.

Usage:
  node scripts/setup_claude_science.mjs [options]

Options:
  --check          Verify the existing build, Python runtime, registration, and grant.
                   Writes nothing and does not query the in-app skill API.
  --no-sandbox     Register the connector but leave Claude Science config.toml alone.
  --skip-npm-ci    Reuse connector/node_modules instead of running npm ci.
  --help

The default command may create a repository-owned .venv only when no usable
Python runtime exists. It installs missing microscope readers into that .venv
and into no other Python. It never installs into ~/.claude-science/conda. Skill
publication remains one explicit in-app step because host.skills.publish is
available only inside Claude Science.
`;
}

export function parseArgs(argv) {
  const options = {
    check: false,
    sandbox: true,
    npmCi: true,
    help: false,
  };
  for (const arg of argv) {
    if (arg === '--check') options.check = true;
    else if (arg === '--no-sandbox') options.sandbox = false;
    else if (arg === '--skip-npm-ci') options.npmCi = false;
    else if (arg === '--help' || arg === '-h') options.help = true;
    else throw new Error(`Unknown option: ${arg}`);
  }
  if (options.check && !options.sandbox) {
    throw new Error('--no-sandbox cannot be combined with --check');
  }
  if (options.check && !options.npmCi) {
    throw new Error('--skip-npm-ci cannot be combined with --check');
  }
  return options;
}

export function versionAtLeast(actual, minimum = MINIMUM_NODE) {
  const match = /^v?(\d+)\.(\d+)\.(\d+)/u.exec(actual);
  if (!match) return false;
  const parsed = match.slice(1).map(Number);
  for (let index = 0; index < minimum.length; index += 1) {
    if (parsed[index] > minimum[index]) return true;
    if (parsed[index] < minimum[index]) return false;
  }
  return true;
}

function commandPath(name, environment = process.env) {
  for (const directory of (environment.PATH ?? '').split(delimiter)) {
    if (!directory || !isAbsolute(directory)) continue;
    const candidate = join(directory, name);
    try {
      accessSync(candidate, constants.X_OK);
      return candidate;
    } catch {
      // Keep looking.
    }
  }
  return null;
}

function run(command, args, {
  cwd = repositoryRoot,
  env = process.env,
  timeout = 20 * 60_000,
  capture = false,
} = {}) {
  process.stdout.write(`\n→ ${[command, ...args].join(' ')}\n`);
  const result = spawnSync(command, args, {
    cwd,
    env,
    encoding: 'utf8',
    input: '',
    maxBuffer: 16 * 1024 * 1024,
    timeout,
    shell: false,
    stdio: capture ? 'pipe' : 'inherit',
  });
  if (result.error) throw result.error;
  if (result.status !== 0 || result.signal !== null) {
    const detail = capture
      ? [result.stdout, result.stderr].filter(Boolean).join('\n').trim().slice(-8_000)
      : '';
    throw new Error(
      `${command} exited ${result.status ?? `on signal ${result.signal}`}`
      + (detail ? `\n${detail}` : ''),
    );
  }
  return result;
}

function checkViewerFreshness(environment) {
  const result = run(process.execPath, [
    join(repositoryRoot, 'viewer', 'build.mjs'), '--hash',
  ], {
    env: environment,
    capture: true,
  });
  process.stdout.write(result.stdout);
  if (result.stderr) process.stderr.write(result.stderr);
  const computed = /^\s*hash\s+([0-9a-f]{16})\s*$/mu.exec(result.stdout)?.[1];
  const generated = /^BUILD_HASH = ['"]([0-9a-f]{16})['"]\s*$/mu.exec(
    readFileSync(join(repositoryRoot, 'python', 'src', 'mtrack', '_viewer_assets.py'), 'utf8'),
  )?.[1];
  if (!computed || !generated) {
    throw new Error('Could not read both the in-memory and generated viewer build hashes.');
  }
  if (computed !== generated) {
    throw new Error(
      `Viewer outputs are stale (source ${computed}, generated ${generated}). `
      + 'Run setup without --check to rebuild them.',
    );
  }
  const viewerOutputs = [
    join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.js'),
    join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.css'),
  ];
  const connectorOutputs = [
    join(connectorRoot, 'dist', 'mtrack-mcp-app.html'),
    join(connectorRoot, 'dist', 'mtrack-viewer-artifact.html'),
  ];
  if ([...viewerOutputs, ...connectorOutputs].some(path => !existsSync(path))) {
    throw new Error('Viewer or connector outputs are missing. Run setup without --check.');
  }
  const newestViewer = Math.max(...viewerOutputs.map(path => statSync(path).mtimeMs));
  const staleConnector = connectorOutputs.find(path => statSync(path).mtimeMs < newestViewer);
  if (staleConnector) {
    throw new Error(
      `Connector viewer output is older than viewer/dist (${staleConnector}). `
      + 'Run setup without --check to rebuild it.',
    );
  }
  process.stdout.write(`✓ generated viewer matches source hash ${computed}\n`);
}

/**
 * A setup-selected interpreter is useful evidence that Python itself works,
 * but it is not evidence that the stored registration names the interpreter
 * independent discovery would choose. In check mode the install verifier and
 * doctor must therefore receive neither conclusion from their parent.
 */
export function independentCheckEnvironment(environment = process.env) {
  const clean = productionViewerBuildEnvironment(environment);
  delete clean.MTRACK_PYTHON;
  delete clean.MTRACK_PYTHONPATH;
  return clean;
}

/**
 * One connector log line, classified. The last outcome in the current session
 * wins, because the host retries and a later success supersedes an earlier
 * failure within one daemon generation.
 *
 * - `fail` with cause `mount`: the launcher was refused with "Operation not
 *   permitted", the signature of a missing host-folder mount.
 * - `fail` with cause `connect`: Claude Science reports it could not connect to
 *   mtrack-local for another reason.
 * - `pass`: Claude Science reports mtrack-local connected over stdio.
 */
function connectorOutcome(line) {
  if (line.includes('Operation not permitted')
      && (line.includes('run-mtrack-mcp.sh') || line.includes("'mtrack-local'"))) {
    return { status: 'fail', cause: 'mount' };
  }
  if (/Failed to connect to server 'mtrack-local'/u.test(line)) {
    return { status: 'fail', cause: 'connect' };
  }
  if (/\[MCP\] server 'mtrack-local' connected via stdio\b/u.test(line)) {
    return { status: 'pass' };
  }
  return null;
}

function lastOutcome(lines, startIndex, source) {
  let outcome = null;
  for (let index = startIndex; index < lines.length; index += 1) {
    const classified = connectorOutcome(lines[index]);
    if (classified) outcome = { ...classified, source, lineNumber: index + 1, line: lines[index] };
  }
  return outcome;
}

/**
 * Classify only the current Claude Science daemon generation in spawn.log.
 *
 * spawn.log is append-only in observed Claude Science releases, and each new
 * generation writes "[claude-science] data dir:" before connector activity.
 * We therefore ignore every connector outcome before the final such marker and
 * let the last mtrack outcome after it win. This assumes lines are appended in
 * occurrence order. If the marker is absent, recency cannot be established, so
 * even a historical permission failure is deliberately not treated as current.
 */
export function classifySpawnLog(text) {
  const lines = text.split(/\r?\n/u);
  let sessionIndex = -1;
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].startsWith('[claude-science] data dir:')) sessionIndex = index;
  }
  if (sessionIndex < 0) {
    return {
      status: 'unobserved',
      detail: 'spawn.log has no Claude Science session marker, so mtrack attempt recency cannot be established',
    };
  }
  return lastOutcome(lines, sessionIndex + 1, 'spawn.log') ?? {
    status: 'unobserved',
    detail: 'the current Claude Science session contains no mtrack spawn outcome',
    source: 'spawn.log',
    lineNumber: sessionIndex + 1,
    line: lines[sessionIndex],
  };
}

const DAEMON_START = /^--- daemon start (\S+) pid=\d+/u;
const SERVER_LOG_NAME = /^server-(\d{8})\.log$/u;
const MAX_LOG_TAIL_BYTES = 8 * 1024 * 1024;
const SERVER_LOGS_CONSIDERED = 3;

/**
 * Classify the current daemon generation across dated server logs.
 *
 * Claude Science runtime 0.1.72 writes connector activity to
 * logs/server-YYYYMMDD.log, and every daemon generation begins with
 * "--- daemon start <ISO time> pid=<n> (tee) ---". A day's file can hold
 * several generations, and a generation that runs past midnight continues in
 * the next day's file, so `files` is the newest few logs in date order and the
 * session runs from the last start marker in any of them to the end of the
 * newest one. Outcomes before that marker belong to an earlier generation and
 * are ignored, exactly as in spawn.log.
 *
 * `files` is `[{ name, text }]`, oldest first.
 */
export function classifyServerLogs(files) {
  let session = null;
  for (let fileIndex = files.length - 1; fileIndex >= 0 && session === null; fileIndex -= 1) {
    const lines = files[fileIndex].text.split(/\r?\n/u);
    for (let index = lines.length - 1; index >= 0; index -= 1) {
      const match = DAEMON_START.exec(lines[index]);
      if (match) {
        const started = Date.parse(match[1]);
        session = {
          fileIndex,
          lineIndex: index,
          startedAtMs: Number.isFinite(started) ? started : null,
          marker: lines[index],
        };
        break;
      }
    }
  }
  if (session === null) {
    return {
      status: 'unobserved',
      detail: files.length === 0
        ? 'no server-YYYYMMDD.log file exists'
        : 'the newest server logs have no "--- daemon start" marker, so the current session cannot be located',
      startedAtMs: null,
    };
  }
  let outcome = null;
  for (let fileIndex = session.fileIndex; fileIndex < files.length; fileIndex += 1) {
    const lines = files[fileIndex].text.split(/\r?\n/u);
    const start = fileIndex === session.fileIndex ? session.lineIndex + 1 : 0;
    outcome = lastOutcome(lines, start, files[fileIndex].name) ?? outcome;
  }
  return outcome
    ? { ...outcome, startedAtMs: session.startedAtMs }
    : {
        status: 'unobserved',
        detail: 'the current Claude Science session contains no mtrack-local connection outcome',
        source: files[session.fileIndex].name,
        lineNumber: session.lineIndex + 1,
        line: session.marker,
        startedAtMs: session.startedAtMs,
      };
}

function readLogTail(path) {
  const text = readFileSync(path);
  const tail = text.byteLength > MAX_LOG_TAIL_BYTES
    ? text.subarray(text.byteLength - MAX_LOG_TAIL_BYTES)
    : text;
  return tail.toString('utf8');
}

/**
 * Combine the evidence a terminal can read about the current session.
 *
 * The newest server logs locate the current daemon generation. spawn.log
 * counts only when it was written at or after that generation started (older
 * runtimes wrote connector activity there; 0.1.72 may not write it at all), or
 * when no server log exists. When both current sources report an outcome and
 * they disagree, a failure wins: within one generation the folder grant is
 * fixed only by a relaunch, so a success elsewhere does not show the failure
 * was resolved.
 */
export function inspectHostExecution(logsDirectory = logsDirectoryPath) {
  let serverFiles = [];
  try {
    serverFiles = readdirSync(logsDirectory)
      .filter(name => SERVER_LOG_NAME.test(name))
      .sort()
      .slice(-SERVER_LOGS_CONSIDERED)
      .map(name => ({ name, text: readLogTail(join(logsDirectory, name)) }));
  } catch {
    serverFiles = [];
  }
  const server = classifyServerLogs(serverFiles);

  const spawnPath = join(logsDirectory, 'spawn.log');
  let spawn = null;
  let spawnNote = null;
  try {
    const modifiedMs = statSync(spawnPath).mtimeMs;
    const serverSessionKnown = server.startedAtMs !== null && server.startedAtMs !== undefined;
    const serverLocatedSession = server.status !== 'unobserved' || server.lineNumber !== undefined;
    if (serverSessionKnown && modifiedMs < server.startedAtMs) {
      spawnNote = 'spawn.log predates the current daemon session and was ignored';
    } else if (!serverSessionKnown && serverLocatedSession) {
      spawnNote = 'spawn.log was ignored because the current session start time is unknown';
    } else {
      spawn = classifySpawnLog(readLogTail(spawnPath));
    }
  } catch {
    spawnNote = 'spawn.log is missing or unreadable';
  }

  const outcomes = [server, ...(spawn ? [spawn] : [])].filter(entry => entry.status !== 'unobserved');
  const chosen = outcomes.find(entry => entry.status === 'fail')
    ?? outcomes.find(entry => entry.status === 'pass');
  const notes = [spawnNote].filter(Boolean);
  if (chosen) return { ...chosen, path: logsDirectory, notes };
  const detail = [
    server.detail,
    spawn?.status === 'unobserved' ? `spawn.log: ${spawn.detail}` : null,
    spawnNote,
  ].filter(Boolean).join('; ');
  return {
    status: 'unobserved',
    detail,
    path: logsDirectory,
    notes,
    ...(server.lineNumber ? { source: server.source, lineNumber: server.lineNumber, line: server.line } : {}),
  };
}

export function hostExecutionExitCode(result) {
  return HOST_EXECUTION_EXIT[result.status] ?? HOST_EXECUTION_EXIT.unobserved;
}

// docs/INSTALL.md 2.4: the `~/` form is the one that has worked. Whether
// request_host_access accepts an absolute path has not been checked, so print
// the `~/` form whenever the checkout is under the home folder.
export function hostAccessRequest(root = repositoryRoot, home = homedir()) {
  const fromHome = relative(home, root);
  const underHome = fromHome !== ''
    && fromHome !== '..'
    && !fromHome.startsWith(`..${sep}`)
    && !isAbsolute(fromHome);
  if (underHome) {
    return [`Call request_host_access on ~/${fromHome} with mode "rw", then list_host_grants.`];
  }
  return [
    `Call request_host_access on ${root} with mode "rw", then list_host_grants.`,
    '(This checkout is outside your home folder. Whether the tool accepts an',
    'absolute path is untested; see docs/INSTALL.md 2.4.)',
  ];
}

function printHostExecution(result) {
  process.stdout.write('\nHOST EXECUTION\n');
  if (result.status === 'pass') {
    process.stdout.write('✓ PASS: Claude Science connected to mtrack-local in its current session.\n');
  } else if (result.status === 'fail' && result.cause === 'connect') {
    process.stdout.write(
      '✗ FAIL: the most recent mtrack-local connection attempt in the current Claude\n'
      + '      Science session failed, without the folder-permission signature. Run\n'
      + '      "npm --prefix connector run doctor" and read the line below.\n',
    );
  } else if (result.status === 'fail') {
    process.stdout.write(
      '✗ FAIL: the most recent mtrack spawn attempt in the current Claude Science\n'
      + '      session was refused with "Operation not permitted". The host-folder\n'
      + '      mount is missing. Ask Claude Science:\n'
      + hostAccessRequest().map(line => `        ${line}\n`).join('')
      + '      Approve the prompt, fully quit/reopen Claude Science, make one mt_*\n'
      + '      call, and re-run --check (docs/INSTALL.md 2.4).\n',
    );
  } else {
    process.stdout.write(
      `? NOT OBSERVED: ${result.detail}.\n`
      + '      The host-folder mount cannot be inferred from old attempts. Make one\n'
      + '      mt_* call in Claude Science, then re-run --check to record the answer.\n',
    );
  }
  if (result.lineNumber && result.line) {
    process.stdout.write(`      ${result.source ?? 'log'}:${result.lineNumber}: ${result.line}\n`);
  } else if (result.detail && result.status !== 'unobserved') {
    process.stdout.write(`      ${result.detail}\n`);
  }
  for (const note of result.notes ?? []) process.stdout.write(`      (${note})\n`);
}

// The probe sees only the checkout's source, never the caller's PYTHON*
// variables or a PATH that could select another interpreter.
function isolatedProbeEnvironment(sourceRoot) {
  return {
    HOME: process.env.HOME ?? repositoryRoot,
    PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
    TMPDIR: process.env.TMPDIR ?? '/tmp',
    LANG: 'C.UTF-8',
    PYTHONNOUSERSITE: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    MPLBACKEND: 'Agg',
    PYTHONPATH: sourceRoot,
  };
}

function pythonProbe(path) {
  if (!path || !isAbsolute(path)) return { ok: false, reason: 'path is not absolute' };
  const runtimeImports = runtimeImportNames(repositoryRoot);
  const code = [
    'import sys',
    'from pathlib import Path',
    'assert sys.version_info >= (3, 10)',
    ...runtimeImports.map(name => `import ${name}`),
    'import mtrack',
    'assert Path(mtrack.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())',
    `print("${READY}")`,
    'print(sys.executable)',
    'print(mtrack.__file__)',
    'print(sys.version.split()[0])',
    'print(getattr(mtrack, "__version__", "unknown"))',
  ].join('\n');
  const sourceRoot = join(repositoryRoot, 'python', 'src');
  const result = spawnSync(path, isolatedPythonCodeArgv([sourceRoot], code, [sourceRoot]), {
    cwd: repositoryRoot,
    env: isolatedProbeEnvironment(sourceRoot),
    encoding: 'utf8',
    input: '',
    maxBuffer: 64 * 1024,
    timeout: 20_000,
    shell: false,
  });
  const lines = result.stdout?.trim().split(/\r?\n/u) ?? [];
  if (result.status !== 0 || lines[0] !== READY) {
    return {
      ok: false,
      reason: (result.stderr || result.stdout || `exit ${result.status}`).trim().slice(-2_000),
    };
  }
  return {
    ok: true,
    path,
    executable: lines[1],
    module: lines[2],
    version: lines[3],
    packageVersion: lines[4],
  };
}

function assertSafeRepoVenv() {
  const venvRoot = join(repositoryRoot, '.venv');
  if (!existsSync(venvRoot)) return;
  if (lstatSync(venvRoot).isSymbolicLink()) {
    throw new Error(`Refusing to install through symlinked repository environment: ${venvRoot}`);
  }
  if (!existsSync(join(venvRoot, 'pyvenv.cfg'))) {
    throw new Error(
      `${venvRoot} exists but is not a Python venv (pyvenv.cfg is missing). `
      + 'Move it aside or set MTRACK_PYTHON to a usable absolute interpreter.',
    );
  }
}

/**
 * True when `root/.venv` is a real venv directory, the one setup creates.
 * Setup installs packages only there. A symlinked .venv may lead into another
 * checkout's or application's environment, so it counts as not owned.
 */
export function ownsRepoVenv(root = repositoryRoot) {
  const venvRoot = join(root, '.venv');
  try {
    return !lstatSync(venvRoot).isSymbolicLink() && existsSync(join(venvRoot, 'pyvenv.cfg'));
  } catch {
    return false;
  }
}

// The one pip call that installs into the repository's .venv, at creation and
// when a reader is missing later. Without --upgrade, pip leaves installed
// packages that satisfy the requirements as they are.
export function repoPipInstallArgs(root = repositoryRoot) {
  return ['-m', 'pip', 'install', '-e', `${join(root, 'python')}[microscope]`];
}

const READERS_READY = 'MTRACK_SETUP_READERS_READY';

// Asks mtrack itself, through the same check it runs when a file is opened,
// so a reader of the wrong version counts as missing. Formats that share one
// package (.oib and .oif) are reported together.
const READER_PROBE_CODE = [
  'import json, sys',
  'from mtrack import _microscope as m',
  'readers = {}',
  'for suffix, fmt in m.FORMATS.items():',
  '    if fmt.package is None:',
  '        continue',
  '    entry = readers.get(fmt.package)',
  '    if entry is None:',
  '        entry = readers[fmt.package] = {',
  '            "package": fmt.package,',
  '            "formats": [],',
  '            "requirement": fmt.requirement(),',
  '            "python": ".".join(str(part) for part in fmt.min_python),',
  '        }',
  '        if sys.version_info[:2] < fmt.min_python:',
  '            entry["state"] = "needs-python"',
  '        else:',
  '            try:',
  '                m._import_reader(fmt, "probe" + suffix)',
  '                entry["state"] = "ok"',
  '            except m.ReaderMissing:',
  '                entry["state"] = "missing"',
  '    entry["formats"].append(suffix)',
  `print("${READERS_READY}")`,
  'print(json.dumps({',
  '    "python": ".".join(str(part) for part in sys.version_info[:3]),',
  '    "readers": list(readers.values()),',
  '}))',
].join('\n');

export function probeMicroscopeReaders(path, root = repositoryRoot) {
  const sourceRoot = join(root, 'python', 'src');
  const result = spawnSync(path, isolatedPythonCodeArgv([sourceRoot], READER_PROBE_CODE), {
    cwd: root,
    env: isolatedProbeEnvironment(sourceRoot),
    encoding: 'utf8',
    input: '',
    maxBuffer: 64 * 1024,
    timeout: 60_000,
    shell: false,
  });
  const lines = result.stdout?.trim().split(/\r?\n/u) ?? [];
  const ready = lines.indexOf(READERS_READY);
  if (result.status !== 0 || ready < 0) {
    return { ok: false, reason: lastLine(result.error?.message || result.stderr || result.stdout || `exit ${result.status}`) };
  }
  try {
    const parsed = JSON.parse(lines[ready + 1]);
    if (!Array.isArray(parsed.readers)) throw new Error('no reader list');
    return { ok: true, python: parsed.python, readers: parsed.readers };
  } catch (error) {
    return { ok: false, reason: `unreadable probe reply (${error.message})` };
  }
}

function lastLine(text) {
  return String(text).trim().split(/\r?\n/u).filter(Boolean).pop() ?? '';
}

function shellWord(text) {
  return /^[A-Za-z0-9_@%+=:,./-]+$/u.test(text) ? text : `'${text.replaceAll("'", "'\\''")}'`;
}

function formatList(readers) {
  return readers.flatMap(reader => reader.formats).join(' ');
}

export function readerInstallCommand(path, readers) {
  return [path, '-m', 'pip', 'install', ...readers.map(reader => reader.requirement)]
    .map(shellWord)
    .join(' ');
}

/**
 * Report the microscope readers of the selected Python, and install the
 * missing ones when that Python is the repository's own .venv and this is not
 * a check. A missing reader never fails setup: the core reads TIFF without
 * one. Prints nothing when every reader this Python can have is present,
 * except in a check, which names them.
 */
export function microscopeReaders(python, {
  owned = false,
  check = false,
  root = repositoryRoot,
} = {}) {
  const write = text => process.stdout.write(text);
  let probe = probeMicroscopeReaders(python.path, root);
  if (!probe.ok) {
    write(`? Microscope readers not checked: ${probe.reason}\n`);
    return;
  }
  const missingOf = result => result.readers.filter(reader => reader.state === 'missing');
  const missing = missingOf(probe);
  if (missing.length > 0 && owned && !check) {
    let installed;
    try {
      const result = run(python.path, repoPipInstallArgs(root), {
        env: venvPipEnvironment(join(root, '.venv'), process.env),
        capture: true,
      });
      installed = /^Successfully installed .*$/mu.exec(result.stdout)?.[0] ?? 'pip installed nothing';
    } catch (error) {
      write(
        `! Microscope readers for ${formatList(missing)} not installed (${lastLine(error.message)}). `
        + `Install them with: ${readerInstallCommand(python.path, missing)}\n`,
      );
      installed = null;
    }
    if (installed !== null) {
      // Confirmed in the same Python: pip can report success for an install
      // its own configuration sent elsewhere.
      const after = probeMicroscopeReaders(python.path, root);
      if (!after.ok) {
        // The first probe's rows still describe this Python for the lines below.
        write(
          `! Microscope readers for ${formatList(missing)} not confirmed after the install (${after.reason}). `
          + `Install them with: ${readerInstallCommand(python.path, missing)}\n`,
        );
      } else {
        probe = after;
        const still = missingOf(probe);
        const added = missing.filter(reader => !still.some(left => left.package === reader.package));
        if (added.length > 0) write(`✓ Microscope readers installed for ${formatList(added)}: ${installed}\n`);
        if (still.length > 0) {
          write(`! Still missing for ${formatList(still)}. Install with: ${readerInstallCommand(python.path, still)}\n`);
        }
      }
    }
  } else if (missing.length > 0) {
    const remedy = owned
      ? 'Install them with: node scripts/setup_claude_science.mjs'
      : `Setup does not install into this Python; run: ${readerInstallCommand(python.path, missing)}`;
    write(`! Microscope readers missing for ${formatList(missing)}. ${remedy}\n`);
  } else if (check) {
    const present = probe.readers.filter(reader => reader.state === 'ok');
    if (present.length > 0) write(`✓ Microscope readers: ${formatList(present)}\n`);
  }
  const byPython = new Map();
  for (const reader of probe.readers.filter(entry => entry.state === 'needs-python')) {
    byPython.set(reader.python, [...(byPython.get(reader.python) ?? []), reader]);
  }
  for (const [version, readers] of byPython) {
    write(`! Python ${version} or newer reads ${formatList(readers)}; this is Python ${probe.python}.\n`);
  }
}

// Try supported interpreter versions before unversioned `python3`, which can be newer than
// the available dependency wheels.
const BOOTSTRAP_NAMES = ['python3.12', 'python3.10', 'python3.11', 'python3.13', 'python3.14', 'python3'];

const PYTHON_FLOOR_CHECK = 'import sys; assert sys.version_info >= (3, 10)';

// A version manager's shim can exist on PATH for a version it does not
// select (pyenv does this), so run each candidate before choosing it.
function meetsPythonFloor(path) {
  const result = spawnSync(path, ['-c', PYTHON_FLOOR_CHECK], {
    stdio: 'ignore',
    timeout: 15_000,
    shell: false,
  });
  return result.status === 0;
}

export function bootstrapPython(environment = process.env, usable = meetsPythonFloor) {
  const configured = environment.MTRACK_BOOTSTRAP_PYTHON?.trim();
  if (configured) {
    if (!isAbsolute(configured)) {
      throw new Error('MTRACK_BOOTSTRAP_PYTHON must be an absolute path');
    }
    return configured;
  }
  for (const name of BOOTSTRAP_NAMES) {
    const found = commandPath(name, environment);
    if (found && usable(found)) return found;
  }
  return null;
}

// Variables that send pip's install somewhere other than the .venv. The rest
// of pip's configuration (index, proxy, certificates) is the person's and
// passes through.
const PIP_DESTINATION_VARIABLES = ['PIP_TARGET', 'PIP_PREFIX', 'PIP_USER', 'PIP_ROOT', 'PYTHONUSERBASE'];

// pip must run with the venv's bin first on PATH. scikit-image has no wheel
// for every Python release, and its source build runs `env python`; a venv
// provides `python` on PATH only when activated.
export function venvPipEnvironment(venvRoot, environment = process.env) {
  const bin = join(venvRoot, 'bin');
  const kept = { ...environment };
  for (const name of PIP_DESTINATION_VARIABLES) delete kept[name];
  return {
    ...kept,
    VIRTUAL_ENV: venvRoot,
    PATH: environment.PATH ? `${bin}${delimiter}${environment.PATH}` : bin,
  };
}

export function venvFailureAdvice(venvRoot) {
  return `pip failed inside ${venvRoot}. The next setup run reuses this .venv `
    + 'and ignores MTRACK_BOOTSTRAP_PYTHON while it exists. To build it from '
    + 'another Python, move it aside, then run setup again with '
    + 'MTRACK_BOOTSTRAP_PYTHON set to the absolute path of Python 3.10 to 3.14 '
    + '(for example /opt/homebrew/bin/python3.12).';
}

function createRepoVenv() {
  assertSafeRepoVenv();
  const venvRoot = join(repositoryRoot, '.venv');
  if (!existsSync(repoPython)) {
    const bootstrap = bootstrapPython(process.env);
    if (!bootstrap) {
      throw new Error(
        `None of ${BOOTSTRAP_NAMES.join(', ')} on PATH runs as Python 3.10 or `
        + 'newer. Install Python 3.10+ or set MTRACK_BOOTSTRAP_PYTHON to its '
        + 'absolute path.',
      );
    }
    run(bootstrap, ['-c', PYTHON_FLOOR_CHECK], {
      capture: true,
      timeout: 15_000,
    });
    run(bootstrap, ['-m', 'venv', venvRoot]);
  }
  try {
    // [microscope]: the .nd2, .czi, .lif, .oib and .oif readers, so opening one
    // needs no second install step.
    run(repoPython, repoPipInstallArgs(), {
      env: venvPipEnvironment(venvRoot, process.env),
    });
  } catch (error) {
    throw new Error(`${error.message}\n${venvFailureAdvice(venvRoot)}`);
  }
  const probe = pythonProbe(repoPython);
  if (!probe.ok) {
    throw new Error(`Repository Python runtime is still incomplete: ${probe.reason}`);
  }
  return probe;
}

function selectPython({ allowCreate }) {
  const explicit = process.env.MTRACK_PYTHON?.trim();
  if (explicit && explicit.toLowerCase() !== 'auto') {
    const probe = pythonProbe(explicit);
    if (!probe.ok) throw new Error(`MTRACK_PYTHON is not usable: ${probe.reason}`);
    return { ...probe, owned: false };
  }

  if (existsSync(repoPython)) {
    const probe = pythonProbe(repoPython);
    if (probe.ok) return { ...probe, owned: ownsRepoVenv() };
    if (allowCreate) return { ...createRepoVenv(), owned: ownsRepoVenv() };
  }

  // `resolveInterpreter` returns a resolved path (or throws); it does not carry
  // an `ok` discriminator. Probe the path it selected before deciding that a
  // new repository venv is necessary.
  try {
    const discovered = resolveInterpreter(process.env, repositoryRoot);
    const probe = pythonProbe(discovered.path);
    if (probe.ok) return { ...probe, owned: false };
  } catch {
    // The setup path below can bootstrap a repository-owned venv. In --check
    // mode the generic failure names the non-mutating recovery command.
  }
  if (!allowCreate) {
    throw new Error(
      'No usable Python runtime found. Run the setup command without --check; '
      + 'it may create a repository-owned .venv.',
    );
  }
  return { ...createRepoVenv(), owned: ownsRepoVenv() };
}

export function skillPublishPrompt(root = repositoryRoot) {
  const source = join(root, 'skills', 'microtubule-tracking', 'SKILL.md');
  return `Use the Customize skill and its repl control-plane API to publish the mtrack skill.
Read ${source} as UTF-8. Call host.skills.list() and look for the exact name
"microtubule-tracking". If it is absent, create SKILL.md with
host.skills.edit("microtubule-tracking", "SKILL.md", content), then call
host.skills.publish("microtubule-tracking"). If a draft or published personal
skill already exists, read it with host.skills.read(). If its content is
identical, publish the draft if needed and make no edit. If it differs, show me
a concise diff and ask before replacing it; after approval, use the exact old
content as old_string and publish with overwrite=True. Do not edit
~/.claude-science/skills directly: that directory is a catalog cache. Finally,
confirm host.skills.list() reports the skill as personal or organization and
host.skills.read() exactly matches the repository file.`;
}

function printSkillStep({
  sandboxReady = true,
  hostExecutionObserved = false,
} = {}) {
  process.stdout.write('\n============================================================\n');
  process.stdout.write(
    sandboxReady
      ? 'DONE: Python, viewer, connector, registration, and this checkout\'s path in\n'
        + '      config.toml [sandbox] user_read_paths -- that path was checked.\n'
      : 'DONE: Python, viewer, and connector registration are ready; config.toml was deliberately untouched.\n',
  );
  if (!sandboxReady) {
    process.stdout.write(
      `MANUAL STEP: add ${repositoryRoot} to [sandbox] user_read_paths in\n`
      + '      ~/.claude-science/config.toml, then request the host-folder mount\n'
      + '      (docs/INSTALL.md 2.4) and relaunch.\n',
    );
  }
  // The sandbox needs two independent grants. `install-local.mjs --check` can
  // read config.toml but not the application's host-folder permission state.
  // A successful current-session spawn proves the grant's effect, not its
  // configuration; without that runtime evidence, claiming readiness would
  // reproduce the docs/INSTALL.md 2.4 failure: enabled connector, refused calls.
  if (hostExecutionObserved) {
    process.stdout.write(
      '\nNOT DIRECTLY VERIFIED: the second grant itself. Setup does not read the\n'
      + '      application\'s stored grants. The current session\'s log does, however,\n'
      + '      show that its effect was sufficient for Claude Science to start mtrack\n'
      + '      successfully in this session.\n',
    );
  } else {
    process.stdout.write(
      '\nNOT VERIFIED: the second grant. Claude Science also needs a host-folder mount\n'
      + '      covering this checkout. Ask Claude Science:\n'
      + hostAccessRequest().map(line => `        ${line}\n`).join('')
      + '      Setup does not read the application\'s stored grants, so nothing above\n'
      + '      tested it.\n'
      + '      With only the config.toml path, the connector still shows as enabled\n'
      + '      and every mt_* call fails.\n'
      + '      If that happens, the one honest signal is in the newest daemon log\n'
      + '      (or spawn.log on older Claude Science releases):\n'
      + '        grep -n -e mtrack-local -e run-mtrack-mcp.sh ~/.claude-science/logs/server-*.log ~/.claude-science/logs/spawn.log | tail\n'
      + '      "Operation not permitted" there means the mount is missing. The log\n'
      + '      redacts your repository path, so grepping for the path finds nothing.\n'
      + '      docs/INSTALL.md 2.4 has the full diagnosis.\n',
    );
  }
  process.stdout.write('REQUIRED IN APP: fully quit/reopen Claude Science, then paste this once:\n\n');
  process.stdout.write(`${skillPublishPrompt()}\n`);
  process.stdout.write('\nAfter publication, start with docs/CLAUDE_SCIENCE_QUICKSTART.md.\n');
  process.stdout.write('============================================================\n');
}

export function main(argv = process.argv.slice(2)) {
  const options = parseArgs(argv);
  if (options.help) {
    process.stdout.write(usage());
    return 0;
  }
  if (!versionAtLeast(process.version)) {
    throw new Error(`Node 22.12 or newer is required; found ${process.version}`);
  }
  if (!existsSync(skillPath) || !readFileSync(skillPath, 'utf8').startsWith('---\n')) {
    throw new Error(`Skill source is missing or malformed: ${skillPath}`);
  }

  const python = selectPython({ allowCreate: !options.check });
  process.stdout.write(`✓ Python ${python.version}: ${python.path}\n`);
  process.stdout.write(`  mtrack ${python.packageVersion} source: ${python.module}\n`);
  process.stdout.write('  Claude Science application environments were not modified.\n');
  microscopeReaders(python, { owned: python.owned, check: options.check });

  if (options.check) {
    const checkEnvironment = independentCheckEnvironment(process.env);
    const failures = [];
    checkViewerFreshness(checkEnvironment);
    for (const [script, args] of [
      [join(connectorRoot, 'scripts', 'install-local.mjs'), ['--check']],
      [join(connectorRoot, 'scripts', 'doctor.mjs'), ['--strict']],
    ]) {
      try {
        run(process.execPath, [script, ...args], { env: checkEnvironment });
      } catch (error) {
        failures.push(error instanceof Error ? error.message : String(error));
      }
    }
    const hostExecution = inspectHostExecution();
    printHostExecution(hostExecution);
    if (hostExecution.status === 'fail') {
      failures.push(
        hostExecution.cause === 'connect'
          ? 'Claude Science could not connect to mtrack-local in its current session'
          : 'Claude Science host execution is blocked by a missing folder mount',
      );
    }
    if (failures.length > 0) {
      throw new Error(`Setup check failed:\n- ${failures.join('\n- ')}`);
    }
    if (hostExecution.status === 'unobserved') {
      process.stdout.write('\nCHECK INCOMPLETE: host execution has not been observed; exit 2.\n');
      return HOST_EXECUTION_EXIT.unobserved;
    }
    printSkillStep({ hostExecutionObserved: true });
    return 0;
  }

  const childEnvironment = {
    ...productionViewerBuildEnvironment(process.env),
    MTRACK_PYTHON: python.path,
    MTRACK_PYTHONPATH: join(repositoryRoot, 'python', 'src'),
  };
  run(process.execPath, [join(repositoryRoot, 'viewer', 'build.mjs')], {
    env: childEnvironment,
  });
  if (options.npmCi) {
    run('npm', ['--prefix', connectorRoot, 'ci'], { env: childEnvironment });
  }
  run('npm', ['--prefix', connectorRoot, 'run', 'build'], { env: childEnvironment });
  run('npm', ['--prefix', connectorRoot, 'run', 'doctor:unregistered'], {
    env: childEnvironment,
  });
  run(process.execPath, [
    join(connectorRoot, 'scripts', 'install-local.mjs'),
    ...(options.sandbox ? [] : ['--no-sandbox']),
  ], { env: childEnvironment });
  if (options.sandbox) {
    run(process.execPath, [join(connectorRoot, 'scripts', 'install-local.mjs'), '--check'], {
      env: childEnvironment,
    });
  }
  printSkillStep({ sandboxReady: options.sandbox });
  return 0;
}

// Node reports the symlink-resolved path in import.meta.url unless it runs with
// --preserve-symlinks-main, which keeps the path as given. Compare the entry
// point as given first, then its real path, so both starts run the script. A
// mismatch exits 0 without output.
function isMain() {
  const entry = process.argv[1];
  if (!entry) return false;
  const given = resolve(entry);
  if (pathToFileURL(given).href === import.meta.url) return true;
  try {
    return pathToFileURL(realpathSync(given)).href === import.meta.url;
  } catch {
    return false;
  }
}

if (isMain()) {
  try {
    process.exitCode = main();
  } catch (error) {
    process.stderr.write(`✗ ${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

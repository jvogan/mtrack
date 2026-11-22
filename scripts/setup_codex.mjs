#!/usr/bin/env node
/**
 * Prepare one explicit Codex config.toml for the local mtrack STDIO server.
 *
 * This is intentionally narrower than the Claude Science installer. Codex
 * reads TOML, not the Claude plugin's .mcp.json, and it does not have a stable
 * terminal API for choosing a user's intended account. The target config is
 * therefore always an explicit argument. A plain invocation only prints the
 * exact paths and TOML block; --install is the one opt-in write operation.
 * --check writes nothing either: it compares the config with the block, then
 * starts the registered command, completes the MCP `initialize` exchange with
 * it and closes it, so the launcher decides whether the server starts.
 */

import { spawn } from 'node:child_process';
import {
  accessSync,
  chmodSync,
  constants,
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// The launcher compares MTRACK_ROOT with its own physical path (pwd -P), so the
// root comes from the real path of this file, whatever symlink started it.
const repositoryRoot = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), '..');
const SERVER_NAME = 'mtrack';
const CONFIG_NAME = 'config.toml';
const launcherPath = join(repositoryRoot, 'connector', 'scripts', 'run-mtrack-mcp.sh');
// The launcher refuses to start unless each of these is a regular file and not
// a symlink, and an empty file is no build. Looking first spares the check from
// starting a server that cannot start, and names the fault; the launcher
// decides everything else.
const builtDirectory = join(repositoryRoot, 'connector', 'dist');
const builtFiles = ['mtrack-mcp-server.mjs', 'mtrack-mcp-app.html', 'mtrack-viewer-artifact.html'];
const BUILD_COMMANDS = 'node viewer/build.mjs && npm --prefix connector ci && npm --prefix connector run build';
const bashPath = '/bin/bash';
// How long Codex waits for the server to start. The config states it, and
// --check waits as long.
const STARTUP_TIMEOUT_SECONDS = 20;
// The variables of the calling shell that reach the server, besides the config's
// `env`. Codex passes a short list of this kind and no more.
const INHERITED_VARIABLES = ['HOME', 'LANG', 'LC_ALL', 'LOGNAME', 'PATH', 'SHELL', 'TERM', 'TMPDIR', 'TZ', 'USER', '__CF_USER_TEXT_ENCODING'];
const nodePath = process.execPath;
const INSTALL_COMMENT = '# Added by scripts/setup_codex.mjs. This is a local STDIO MCP server.';

/**
 * Printable form of a path. A control character in a path would end the line,
 * start another one or send a terminal escape sequence, so it is written as an
 * escape, and a backslash is doubled so that no two paths print alike.
 */
export function displayPath(path) {
  return String(path).replace(/[\\\u0000-\u001f\u007f-\u009f\u2028\u2029]/gu, (character) => {
    if (character === '\\') return '\\\\';
    if (character === '\n') return '\\n';
    if (character === '\r') return '\\r';
    if (character === '\t') return '\\t';
    const code = character.codePointAt(0);
    return code <= 0xff ? `\\x${code.toString(16).padStart(2, '0')}` : `\\u${code.toString(16).padStart(4, '0')}`;
  });
}

/**
 * A shell word that reads back as the path. An ordinary path stays as it is,
 * a path with a space or another special character is single-quoted, and a
 * path with a control character is written in the $'...' form.
 */
export function shellWord(path) {
  const text = String(path);
  if (/^[A-Za-z0-9_@%+=:,.\/-]+$/u.test(text)) return text;
  if (!/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/u.test(text)) return `'${text.replace(/'/gu, `'\\''`)}'`;
  // bash 3.2 reads no \u escape, and \x writes one byte, so a character above
  // 0x7f goes in as the bytes of its UTF-8 form.
  const escaped = text.replace(/[\\'\u0000-\u001f\u007f-\u009f\u2028\u2029]/gu, (character) => {
    if (character === '\\' || character === "'") return `\\${character}`;
    if (character === '\n') return '\\n';
    if (character === '\r') return '\\r';
    if (character === '\t') return '\\t';
    return [...Buffer.from(character, 'utf8')].map((byte) => `\\x${byte.toString(16).padStart(2, '0')}`).join('');
  });
  return `$'${escaped}'`;
}

function usage() {
  return `Configure the local mtrack MCP server for one explicit Codex host.

Usage:
  node scripts/setup_codex.mjs --config /absolute/path/config.toml [options]
  node scripts/setup_codex.mjs --codex-home /absolute/path/to/codex-home [options]

Options:
  --config <path>       Explicit Codex config.toml to inspect or update.
  --codex-home <path>   Explicit alternate CODEX_HOME; uses <path>/config.toml.
  --root <path>         mtrack checkout root (default: this checkout).
  --python <path>       Absolute mtrack Python executable (default: <root>/.venv/bin/python).
  --data-home <path>    Optional absolute writable root for managed results, demos, and Python HOME.
  --install             Atomically merge the mtrack table into the explicit config.
  --check               Exit successfully only when the explicit config is current
                        and the registered server starts and answers initialize.
  --help                Show this help.

With neither --install nor --check, print a no-write plan. This command never
uses ~/.codex or CODEX_HOME implicitly, so it cannot update a different Codex
account by accident. It never reads Claude's .mcp.json.
`;
}

function requireAbsolute(value, option) {
  if (!value || value.startsWith('--')) throw new Error(`${option} requires a path`);
  if (!isAbsolute(value)) throw new Error(`${option} must be an absolute path; received ${JSON.stringify(value)}`);
  return resolve(value);
}

export function parseArgs(argv) {
  const options = {
    mode: 'plan',
    configPath: null,
    codexHome: null,
    root: repositoryRoot,
    python: null,
    dataHome: null,
    help: false,
  };

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--help' || arg === '-h') {
      options.help = true;
      continue;
    }
    if (arg === '--install' || arg === '--check') {
      if (options.mode !== 'plan') throw new Error(`${arg} cannot be combined with --${options.mode}`);
      options.mode = arg.slice(2);
      continue;
    }
    if (!['--config', '--codex-home', '--root', '--python', '--data-home'].includes(arg)) {
      throw new Error(`Unknown option: ${arg}`);
    }
    const value = requireAbsolute(argv[index + 1], arg);
    index += 1;
    if (arg === '--config') options.configPath = value;
    else if (arg === '--codex-home') options.codexHome = value;
    else if (arg === '--root') options.root = value;
    else if (arg === '--python') options.python = value;
    else options.dataHome = value;
  }

  if (options.help) return options;
  if (!options.configPath && !options.codexHome) {
    throw new Error('Choose the target with --config or --codex-home; the default Codex account is never inferred. For ~/.codex, pass --codex-home "$HOME/.codex".');
  }
  if (options.codexHome) {
    const fromHome = join(options.codexHome, CONFIG_NAME);
    if (options.configPath && options.configPath !== fromHome) {
      throw new Error('--config and --codex-home identify different config.toml files.');
    }
    options.configPath = fromHome;
  }
  if (options.configPath !== join(dirname(options.configPath), CONFIG_NAME)) {
    throw new Error(`--config must name ${CONFIG_NAME}; received ${options.configPath}`);
  }
  options.python ??= join(options.root, '.venv', 'bin', 'python');
  return options;
}

function executable(path, label) {
  if (!isAbsolute(path)) throw new Error(`${label} must use an absolute path: ${path}`);
  let stat;
  try {
    stat = lstatSync(path);
  } catch {
    throw new Error(`${label} does not exist: ${path}`);
  }
  if (stat.isSymbolicLink()) {
    try {
      stat = statSync(path);
    } catch {
      throw new Error(`${label} has an unreadable symlink target: ${path}`);
    }
  }
  if (!stat.isFile() || !(stat.mode & 0o111)) {
    throw new Error(`${label} must be an executable file: ${path}`);
  }
}

// The registered command is `bash <launcher>`, so bash reads the launcher and
// the file needs no execute bit.
function readableFile(path, label) {
  let stat;
  try {
    stat = statSync(path);
    accessSync(path, constants.R_OK);
  } catch {
    throw new Error(`${label} does not exist or cannot be read: ${path}`);
  }
  if (!stat.isFile()) throw new Error(`${label} must be a file: ${path}`);
}

function validatePaths(options) {
  if (options.root !== repositoryRoot) {
    throw new Error(
      `--root must identify this checkout (${repositoryRoot}). The launcher is checkout-bound and refuses a different MTRACK_ROOT.`,
    );
  }
  executable(bashPath, 'The configured shell');
  executable(nodePath, 'The configured Node.js runtime');
  readableFile(launcherPath, 'The mtrack launcher');
  executable(options.python, '--python');
}

function tomlString(value) {
  if (value.includes('\0')) throw new Error('Configuration paths may not contain NUL bytes.');
  // JSON escapes the control characters below U+0020. TOML allows the others
  // literally, but they do not belong on a terminal either.
  return JSON.stringify(value).replace(/[\u007f-\u009f\u2028\u2029]/gu, (character) => `\\u${character.codePointAt(0).toString(16).padStart(4, '0')}`);
}

/**
 * How the config starts the server. The TOML block and the start in --check
 * both read this one description, so the check starts what the block registers.
 */
function registeredServer({ root, python, dataHome }) {
  return {
    command: bashPath,
    args: [launcherPath],
    cwd: root,
    startupTimeoutSeconds: STARTUP_TIMEOUT_SECONDS,
    toolTimeoutSeconds: 600,
    env: {
      MTRACK_ROOT: root,
      MTRACK_PYTHON: python,
      MTRACK_NODE_BIN: nodePath,
      ...(dataHome ? { MTRACK_DATA_HOME: dataHome } : {}),
    },
  };
}

export function desiredMtrackTable(options) {
  const server = registeredServer(options);
  const env = Object.entries(server.env).map(([name, value]) => `${name} = ${tomlString(value)}\n`).join('');
  return `${INSTALL_COMMENT}\n[mcp_servers.${SERVER_NAME}]\ncommand = ${tomlString(server.command)}\nargs = [${server.args.map(tomlString).join(', ')}]\ncwd = ${tomlString(server.cwd)}\nstartup_timeout_sec = ${server.startupTimeoutSeconds}\ntool_timeout_sec = ${server.toolTimeoutSeconds}\n\n[mcp_servers.${SERVER_NAME}.env]\n${env}`;
}

function linesWithOffsets(text) {
  const lines = [];
  const expression = /.*(?:\n|$)/gu;
  let match;
  while ((match = expression.exec(text)) !== null) {
    if (match[0] === '') break;
    lines.push({ text: match[0], start: match.index, end: match.index + match[0].length });
  }
  return lines;
}

function skipSpace(text, index) {
  while (index < text.length && (text[index] === ' ' || text[index] === '\t')) index += 1;
  return index;
}

function parseQuotedKey(text, index) {
  const quote = text[index];
  let end = index + 1;
  if (quote === '"') {
    let escaped = false;
    while (end < text.length) {
      const character = text[end];
      if (!escaped && character === '"') break;
      escaped = !escaped && character === '\\';
      if (character !== '\\') escaped = false;
      end += 1;
    }
    if (end >= text.length) return null;
    try {
      const key = JSON.parse(text.slice(index, end + 1));
      return typeof key === 'string' ? { key, end: end + 1 } : null;
    } catch {
      return null;
    }
  }
  while (end < text.length && text[end] !== "'") end += 1;
  if (end >= text.length) return null;
  return { key: text.slice(index + 1, end), end: end + 1 };
}

/** Parse a TOML dotted key used in a table header, including quoted segments. */
function parseTablePath(text) {
  const path = [];
  let index = skipSpace(text, 0);
  while (index < text.length) {
    let part;
    if (text[index] === '"' || text[index] === "'") {
      part = parseQuotedKey(text, index);
      if (!part) return null;
    } else {
      const match = /^[A-Za-z0-9_-]+/u.exec(text.slice(index));
      if (!match) return null;
      part = { key: match[0], end: index + match[0].length };
    }
    path.push(part.key);
    index = skipSpace(text, part.end);
    if (index === text.length) return path;
    if (text[index] !== '.') return null;
    index = skipSpace(text, index + 1);
    if (index === text.length) return null;
  }
  return null;
}

/** The value of a TOML assignment as written, without a comment after it. */
function valueWithoutComment(text) {
  let quote = null;
  let escaped = false;
  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];
    if (quote === '"') {
      if (!escaped && character === '"') quote = null;
      escaped = !escaped && character === '\\';
      continue;
    }
    if (quote === "'") {
      if (character === "'") quote = null;
      continue;
    }
    if (character === '"' || character === "'") quote = character;
    else if (character === '#') return text.slice(0, index).trim();
  }
  return text.trim();
}

/** Parse one single-line TOML assignment into its dotted key and its value as written. */
function parseAssignment(line) {
  const text = line.replace(/\r?\n$/u, '');
  let index = skipSpace(text, 0);
  if (index === text.length || text[index] === '#') return null;
  let quote = null;
  let escaped = false;
  for (; index < text.length; index += 1) {
    const character = text[index];
    if (quote === '"') {
      if (!escaped && character === '"') quote = null;
      escaped = !escaped && character === '\\';
      if (character !== '\\') escaped = false;
      continue;
    }
    if (quote === "'") {
      if (character === "'") quote = null;
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
      continue;
    }
    if (character === '#') return null;
    if (character === '=') {
      const path = parseTablePath(text.slice(0, index));
      return path ? { path, value: valueWithoutComment(text.slice(index + 1)) } : null;
    }
  }
  return null;
}

/** Parse the dotted key on the left side of one single-line TOML assignment. */
function assignmentKeyPath(line) {
  return parseAssignment(line)?.path ?? null;
}

/**
 * Parse one TOML table or array-table header without treating brackets in a
 * quoted key as structure. The merger does not need a general TOML parser, but
 * it does need to know every table boundary so a later [[array]] is never
 * absorbed into an mtrack replacement range.
 */
function tableHeader(line) {
  const text = line.replace(/\r?\n$/u, '');
  let index = skipSpace(text, 0);
  if (text[index] !== '[') return null;
  const array = text[index + 1] === '[';
  index += array ? 2 : 1;
  const start = index;
  let quote = null;
  let escaped = false;
  for (; index < text.length; index += 1) {
    const character = text[index];
    if (quote === '"') {
      if (!escaped && character === '"') quote = null;
      escaped = !escaped && character === '\\';
      if (character !== '\\') escaped = false;
      continue;
    }
    if (quote === "'") {
      if (character === "'") quote = null;
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
      continue;
    }
    if (character !== ']') continue;
    const body = text.slice(start, index);
    index += 1;
    if (array) {
      if (text[index] !== ']') return null;
      index += 1;
    }
    const tail = text.slice(index).trimStart();
    if (tail && !tail.startsWith('#')) return null;
    const path = parseTablePath(body);
    return path ? { kind: array ? 'array' : 'table', path } : null;
  }
  return null;
}

function isMtrackPath(path) {
  return path.length >= 2 && path[0] === 'mcp_servers' && path[1] === SERVER_NAME;
}

function isMtrackRoot(path) {
  return path.length === 2 && path[0] === 'mcp_servers' && path[1] === SERVER_NAME;
}

function assertSafeTomlForReplacement(text, lines) {
  // A lightweight updater must never mistake a bracket-looking line inside a
  // multiline TOML string for a table header. Refuse that rare configuration
  // shape rather than risk touching unrelated settings; no TOML dependency is
  // needed for the normal Codex config format.
  if (/^[^#\n]*(?:"""|''')/mu.test(text)) {
    throw new Error('This config contains a TOML multiline string. Refusing an unsafe text merge; use `codex mcp add` or edit the mtrack table manually.');
  }
  let activeTablePath = [];
  for (const line of lines) {
    const header = tableHeader(line.text);
    if (/^\s*\[/u.test(line.text) && header === null) {
      throw new Error('This config contains a table header the safe merger cannot parse. Refusing to modify it.');
    }
    if (header?.kind === 'array' && (header.path[0] === 'mcp_servers' || isMtrackPath(header.path))) {
      throw new Error('This config uses an MCP array table. Refusing to overwrite it; use one [mcp_servers.mtrack] table.');
    }
    if (header !== null) {
      activeTablePath = header.path;
      continue;
    }
    const assignmentPath = assignmentKeyPath(line.text);
    const rootMcpAssignment = activeTablePath.length === 0 && assignmentPath?.[0] === 'mcp_servers';
    const mtrackParentAssignment = activeTablePath.length === 1
      && activeTablePath[0] === 'mcp_servers'
      && assignmentPath?.[0] === SERVER_NAME;
    if (rootMcpAssignment || mtrackParentAssignment) {
      throw new Error('This config defines mtrack through an inline or dotted mcp_servers key. Refusing to overwrite it; use one [mcp_servers.mtrack] table.');
    }
  }
}

/**
 * Replace only the mtrack table and its nested tables. The rest of the file is
 * copied byte-for-byte, including unrelated Codex settings and MCP servers.
 */
export function mergeMtrackTable(existing, table) {
  const lines = linesWithOffsets(existing);
  assertSafeTomlForReplacement(existing, lines);
  const headers = lines
    .map((line, index) => ({ ...line, index, header: tableHeader(line.text) }))
    .filter(line => line.header !== null);
  const targetHeaders = headers.filter(line => line.header.kind === 'table' && isMtrackPath(line.header.path));
  const roots = targetHeaders.filter(line => isMtrackRoot(line.header.path));
  if (roots.length > 1) {
    throw new Error('This config has multiple [mcp_servers.mtrack] tables. Refusing to choose one.');
  }
  if (roots.length === 0 && targetHeaders.length > 0) {
    throw new Error('This config has an mtrack nested table without [mcp_servers.mtrack]. Refusing to repair an ambiguous config.');
  }

  const ranges = targetHeaders.map(header => {
    const next = headers.find(candidate => candidate.index > header.index);
    const ownsInstallerComment = isMtrackRoot(header.header.path)
      && lines[header.index - 1]?.text.trim() === INSTALL_COMMENT;
    return {
      start: ownsInstallerComment ? lines[header.index - 1].start : header.start,
      end: next ? next.start : existing.length,
    };
  });
  let retained = '';
  let offset = 0;
  for (const range of ranges) {
    retained += existing.slice(offset, range.start);
    offset = range.end;
  }
  retained += existing.slice(offset);

  const separator = retained.length === 0
    ? ''
    : retained.endsWith('\n\n') ? ''
      : retained.endsWith('\n') ? '\n' : '\n\n';
  return `${retained}${separator}${table}`;
}

/**
 * The settings of the mtrack table and its nested tables, keyed as TOML dots
 * them (`startup_timeout_sec`, `env.MTRACK_ROOT`), each with its value as
 * written.
 */
function mtrackSettings(text) {
  const settings = new Map();
  let found = false;
  let within = null;
  for (const line of linesWithOffsets(text)) {
    const header = tableHeader(line.text);
    if (header !== null) {
      within = header.kind === 'table' && isMtrackPath(header.path) ? header.path.slice(2) : null;
      if (within?.length === 0) found = true;
      continue;
    }
    const assignment = within === null ? null : parseAssignment(line.text);
    if (assignment) settings.set([...within, ...assignment.path].join('.'), assignment.value);
  }
  return { settings, found };
}

const NAMED_DIFFERENCES = 4;

/** Say which settings of the config differ from the block setup would write. */
function notCurrentMessage(existing, table, configPath) {
  const registered = mtrackSettings(existing);
  const ending = 'review the plan, then run again with --install.';
  if (!registered.found) return `mtrack is not current in ${configPath}: it has no [mcp_servers.${SERVER_NAME}] table; ${ending}`;
  const wanted = mtrackSettings(table).settings;
  const differences = [];
  for (const [key, value] of wanted) {
    if (!registered.settings.has(key)) differences.push(`${key} is not set in the config and setup would write ${value}`);
    else if (registered.settings.get(key) !== value) differences.push(`${key} is ${registered.settings.get(key)} in the config and setup would write ${value}`);
  }
  for (const [key, value] of registered.settings) {
    if (!wanted.has(key)) differences.push(`${key} is ${value} in the config and setup would not write it`);
  }
  const named = differences.slice(0, NAMED_DIFFERENCES);
  if (differences.length > named.length) named.push(`and ${differences.length - named.length} more`);
  const detail = named.length ? named.join('; ') : 'the table is not the text setup would write, though no setting differs';
  return `mtrack is not current in ${configPath}: ${detail}; ${ending}`;
}

/** The wait the config registers for the server to start, when it states one. */
function registeredStartupTimeout(existing) {
  const seconds = Number(mtrackSettings(existing).settings.get('startup_timeout_sec'));
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

function readConfig(path, { required }) {
  if (!existsSync(path)) {
    if (required) throw new Error(`Codex config is missing: ${path}`);
    return '';
  }
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || !stat.isFile()) {
    throw new Error(`Codex config must be a regular, non-symlink file: ${path}`);
  }
  return readFileSync(path, 'utf8');
}

function replaceAtomically(path, content) {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  const mode = existsSync(path) ? (lstatSync(path).mode & 0o777) : 0o600;
  const temporary = join(dirname(path), `.${CONFIG_NAME}.mtrack-${process.pid}-${Date.now()}`);
  try {
    writeFileSync(temporary, content, { encoding: 'utf8', mode: mode || 0o600, flag: 'wx' });
    chmodSync(temporary, mode || 0o600);
    renameSync(temporary, path);
  } catch (error) {
    try { unlinkSync(temporary); } catch { /* no temporary file to remove */ }
    throw error;
  }
}

/** Sort the files the launcher requires by what is wrong with each. */
function builtProblems() {
  const problems = { missing: [], linked: [], empty: [] };
  for (const name of builtFiles) {
    let stat;
    try {
      stat = lstatSync(join(builtDirectory, name));
    } catch {
      problems.missing.push(name);
      continue;
    }
    if (stat.isSymbolicLink()) problems.linked.push(name);
    else if (!stat.isFile()) problems.missing.push(name);
    else if (stat.size === 0) problems.empty.push(name);
  }
  return problems;
}

function buildError({ missing, linked, empty }) {
  const parts = [];
  if (missing.length) parts.push(`missing or not a regular file: ${missing.join(', ')}`);
  if (linked.length) parts.push(`symlinked: ${linked.join(', ')}`);
  if (empty.length) parts.push(`empty: ${empty.join(', ')}`);
  // A build writes through a symlink and leaves it in place, so the file would
  // stay a symlink, which the launcher refuses.
  const remove = linked.length ? `Remove ${linked.join(', ')} before building: a build writes through a symlink and leaves it in place. ` : '';
  return `the connector is not built in ${builtDirectory}: ${parts.join('; ')}. ${remove}Run in ${repositoryRoot}: ${BUILD_COMMANDS}`;
}

const INITIALIZE_REQUEST = {
  jsonrpc: '2.0',
  id: 1,
  method: 'initialize',
  params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'mtrack-setup-check', version: '1' } },
};
// A launcher says what failed on one line and what to do on the next, and the
// tool or file behind it may come first.
const LAST_LINES = 3;
const OUTPUT_LENGTH_LIMIT = 600;

const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);

/**
 * What a client needs in the reply to `initialize`: the JSON-RPC envelope, and a
 * result with a protocol version, capabilities and a server name and version.
 * Returns what the reply lacks.
 */
function initializeLacks(message) {
  const lacks = [];
  if (message.jsonrpc !== '2.0') lacks.push('jsonrpc "2.0"');
  const result = message.result;
  if (!isObject(result)) return [...lacks, 'result'];
  if (typeof result.protocolVersion !== 'string') lacks.push('result.protocolVersion');
  if (!isObject(result.capabilities)) lacks.push('result.capabilities');
  if (!isObject(result.serverInfo) || typeof result.serverInfo.name !== 'string') lacks.push('result.serverInfo.name');
  if (!isObject(result.serverInfo) || typeof result.serverInfo.version !== 'string') lacks.push('result.serverInfo.version');
  return lacks;
}

/**
 * The last lines of a server's stderr, as the server wrote them. A Node error
 * report is the exception: its class and message sit on one line among a stack
 * and properties, so that line stands for it.
 */
function lastWords(stderr) {
  const lines = stderr.split(/\r?\n/u)
    .map((line) => line.trim())
    // Node closes an uncaught error with a stack and its own version line.
    .filter((line) => line !== '' && !/^at /u.test(line) && !/^Node\.js v\d/u.test(line) && !/^[\s^~]+$/u.test(line));
  const report = lines.findLastIndex((line) => /^[A-Za-z]*Error\b/u.test(line));
  const text = report >= 0 ? lines[report] : lines.slice(-LAST_LINES).join(' | ');
  return text.length > OUTPUT_LENGTH_LIMIT ? `...${text.slice(-OUTPUT_LENGTH_LIMIT)}` : text;
}

/**
 * Start the server as the config registers it, complete the MCP `initialize`
 * exchange over stdio and close it. Resolves to { ok: true } or
 * { ok: false, problem } with the problem as a sentence part.
 *
 * The server runs in a process group of its own, so that ending the group ends
 * the server and everything it started. Every way out of the check ends the
 * group, including a signal sent to the check.
 */
export function startRegisteredServer(server) {
  const environment = { ...server.env };
  for (const name of INHERITED_VARIABLES) {
    if (process.env[name] !== undefined && !(name in environment)) environment[name] = process.env[name];
  }
  return new Promise((resolvePromise) => {
    let child;
    let stdout = '';
    let stderr = '';
    let answered = false;
    let finished = false;
    let timer;
    let stopTimer;
    let exitTimer;
    const endGroup = () => {
      if (!child?.pid) return;
      try {
        process.kill(-child.pid, 'SIGKILL');
      } catch {
        // The group has ended, or could not be signalled: end the server itself.
        child.kill('SIGKILL');
      }
    };
    // A held pipe keeps this process running, so the check lets go of them.
    const stop = () => {
      endGroup();
      for (const stream of [child?.stdin, child?.stdout, child?.stderr]) stream?.destroy();
    };
    const signals = ['SIGINT', 'SIGTERM', 'SIGHUP'];
    const onSignal = (signal) => {
      stop();
      release();
      // With the handlers gone, the signal ends this process as it would have.
      process.kill(process.pid, signal);
    };
    const release = () => {
      for (const signal of signals) process.removeListener(signal, onSignal);
      process.removeListener('exit', endGroup);
    };
    const finish = (outcome) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      const done = () => {
        clearTimeout(stopTimer);
        clearTimeout(exitTimer);
        stop();
        release();
        resolvePromise(outcome);
      };
      if (!child?.pid || child.exitCode !== null || child.signalCode !== null) {
        done();
        return;
      }
      // A server that failed is stopped at once. One that answered is told its
      // input has ended, and stopped only if it stays.
      if (outcome.ok) {
        try { child.stdin.end(); } catch { /* the pipe is already closed */ }
      } else {
        stop();
      }
      stopTimer = setTimeout(() => {
        stop();
        stopTimer = setTimeout(done, 500);
      }, 2000);
      child.once('exit', done);
    };
    const fail = (problem) => finish({ ok: false, problem });
    const words = () => (lastWords(stderr) ? ` It printed: "${lastWords(stderr)}".` : '');

    for (const signal of signals) process.on(signal, onSignal);
    process.on('exit', endGroup);
    try {
      child = spawn(server.command, server.args, { cwd: server.cwd, env: environment, stdio: ['pipe', 'pipe', 'pipe'], detached: true });
    } catch (error) {
      fail(`could not be started (${error.code ?? error.message}).`);
      return;
    }
    timer = setTimeout(() => fail(`did not answer initialize within ${server.startupTimeoutSeconds} s.${words()}`), server.startupTimeoutSeconds * 1000);
    child.on('error', (error) => fail(`could not be started (${error.code ?? error.message}).`));
    child.stdin.on('error', () => { /* the exit handler reports a server that closed its input */ });
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => { stderr = (stderr + chunk).slice(-8192); });
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdout += chunk;
      if (stdout.length > 1_000_000 && !stdout.includes('\n')) {
        fail('wrote more than 1 MB to its protocol output without a line break.');
        return;
      }
      for (let newline = stdout.indexOf('\n'); newline >= 0; newline = stdout.indexOf('\n')) {
        const line = stdout.slice(0, newline).trim();
        stdout = stdout.slice(newline + 1);
        if (line === '' || answered) continue;
        let message;
        try {
          message = JSON.parse(line);
        } catch {
          fail(`wrote text that is not JSON to its protocol output: "${line.slice(0, 120)}".`);
          return;
        }
        if (message?.id !== INITIALIZE_REQUEST.id) continue;
        const lacks = message.error ? [] : initializeLacks(message);
        if (message.error || lacks.length > 0) {
          fail(`answered initialize with ${message.error ? `an error: ${JSON.stringify(message.error).slice(0, 200)}` : `a reply that lacks ${lacks.join(', ')}`}.`);
          return;
        }
        answered = true;
        try { child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' })}\n`); } catch { /* closed */ }
        finish({ ok: true });
      }
    });
    const exited = (code, signal) => {
      if (!answered) fail(`${signal ? `stopped on ${signal}` : `exited with status ${code}`} before it answered initialize.${words()}`);
    };
    // The streams of a server that has exited stay open while a child of it holds
    // them, so the exit itself ends the wait, after the output that is already on its way.
    child.on('close', exited);
    child.on('exit', (code, signal) => { exitTimer = setTimeout(() => exited(code, signal), 1000); });
    child.stdin.write(`${JSON.stringify(INITIALIZE_REQUEST)}\n`);
  });
}

function report(options, table, state) {
  process.stdout.write('mtrack Codex MCP configuration\n');
  process.stdout.write(`  config:  ${displayPath(options.configPath)}\n`);
  process.stdout.write(`  root:    ${displayPath(options.root)}\n`);
  process.stdout.write(`  python:  ${displayPath(options.python)}\n`);
  const data = options.dataHome ? displayPath(options.dataHome) : `${displayPath(options.root)}/out (source-checkout fallback)`;
  process.stdout.write(`  data:    ${data}\n`);
  process.stdout.write(`  command: ${bashPath} ${shellWord(launcherPath)}\n`);
  process.stdout.write(`  status:  ${state}\n\n`);
  process.stdout.write('TOML block:\n');
  process.stdout.write(table);
}

export async function run(options) {
  if (options.help) {
    process.stdout.write(usage());
    return { ok: true };
  }
  validatePaths(options);
  const table = desiredMtrackTable(options);
  const existing = readConfig(options.configPath, { required: options.mode === 'check' });
  const merged = mergeMtrackTable(existing, table);
  const current = existing === merged;

  if (options.mode === 'plan') {
    report(options, table, current ? 'current (no write)' : existing ? 'would update (no write)' : 'missing (no write)');
    return { ok: true, current };
  }
  if (options.mode === 'check') {
    report(options, table, current ? 'current' : 'not current');
    if (!current) throw new Error(notCurrentMessage(existing, table, options.configPath));
    const problems = builtProblems();
    if (problems.missing.length || problems.linked.length || problems.empty.length) throw new Error(buildError(problems));
    // The wait is the one the config registers; for a current config it is the
    // one setup writes.
    const server = registeredServer(options);
    server.startupTimeoutSeconds = registeredStartupTimeout(existing) ?? server.startupTimeoutSeconds;
    const started = await startRegisteredServer(server);
    if (!started.ok) throw new Error(`the registered server ${started.problem}`);
    return { ok: true, current: true };
  }

  if (!current) replaceAtomically(options.configPath, merged);
  report(options, table, current ? 'already current (no write)' : 'installed');
  return { ok: true, current };
}

async function main() {
  try {
    await run(parseArgs(process.argv.slice(2)));
  } catch (error) {
    // Every message names paths, so one pass keeps the error to one line.
    process.stderr.write(`setup_codex: ${displayPath(error instanceof Error ? error.message : String(error))}\n`);
    process.exitCode = 1;
  }
}

// Node reports the symlink-resolved path in import.meta.url unless it runs with
// --preserve-symlinks-main, which keeps the path as given. Compare the entry
// point as given first, then its real path, so both starts run the script. A
// mismatch exits 0 without output, and --check would pass without checking.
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

if (isMain()) await main();

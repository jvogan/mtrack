/**
 * Editing the two Claude Science configuration files, carefully.
 *
 * `~/.claude-science/mcp/local-mcp.json` lists every local connector the user
 * has, and `~/.claude-science/config.toml` grants sandbox read access. Both are
 * shared with other tools and other projects. So:
 *
 * - Read, merge, write. Never generate a file from a template.
 * - Back up first, with mode 0600, to a timestamped sibling.
 * - Write to a temporary file and `rename` it into place, so a crash mid-write
 *   cannot leave a truncated config.
 * - Re-check the file's identity (device, inode, size, nanosecond mtime and
 *   ctime) immediately before the rename, so a concurrent editor is detected
 *   rather than clobbered.
 * - Refuse anything ambiguous. A TOML shape we cannot round-trip produces an
 *   instruction to edit by hand, not a guess.
 *
 * Every function is idempotent: applying a change twice reports "already up to
 * date" and writes nothing.
 */

import { randomUUID } from 'node:crypto';
import {
  chmodSync,
  closeSync,
  constants,
  existsSync,
  fstatSync,
  fsyncSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  realpathSync,
  readSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { TextDecoder } from 'node:util';

export const MTRACK_CONNECTOR_NAME = 'mtrack-local';
export const CLAUDE_SCIENCE_HOME = join(homedir(), '.claude-science');
export const DEFAULT_LOCAL_MCP_PATH = join(CLAUDE_SCIENCE_HOME, 'mcp', 'local-mcp.json');
export const DEFAULT_CONFIG_TOML_PATH = join(CLAUDE_SCIENCE_HOME, 'config.toml');
/** Shared host configuration is metadata, not a payload transport. */
export const MAX_CLAUDE_SCIENCE_CONFIG_BYTES = 8 * 1024 * 1024;

const MANAGED_ENV_KEYS = ['MTRACK_NODE_BIN', 'MTRACK_ROOT', 'MTRACK_PYTHON'];
// Keep a BOM visible to the format parser (`ignoreBOM: true` means do not
// consume it). This preserves the previous fail-closed behavior for BOM-prefixed
// JSON/TOML instead of silently normalizing another byte sequence while adding
// fatal rejection for malformed UTF-8.
const STRICT_UTF8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

function decodeUtf8(bytes, purpose, path) {
  try {
    return STRICT_UTF8.decode(bytes);
  } catch {
    throw new Error(`${purpose} is not valid UTF-8 and will not be rewritten: ${path}`);
  }
}

function assertConfigByteLimit(contents, purpose, path) {
  const bytes = Buffer.byteLength(contents, 'utf8');
  if (bytes > MAX_CLAUDE_SCIENCE_CONFIG_BYTES) {
    throw new Error(
      `${purpose} would be ${bytes} bytes, over the ${MAX_CLAUDE_SCIENCE_CONFIG_BYTES}-byte configuration limit and will not be written: ${path}`,
    );
  }
}

function isPlainObject(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function assertRegularFile(path, purpose) {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink()) throw new Error(`${purpose} must not be a symbolic link: ${path}`);
  if (!stat.isFile()) throw new Error(`${purpose} must be a regular file: ${path}`);
  return stat;
}

function executable(path) {
  try {
    const entry = lstatSync(path);
    const target = entry.isSymbolicLink() ? statSync(realpathSync(path)) : entry;
    return target.isFile() && Boolean(target.mode & 0o111);
  } catch {
    return false;
  }
}

function fingerprintFromStat(stat) {
  return {
    dev: stat.dev,
    ino: stat.ino,
    size: stat.size,
    mtimeNs: stat.mtimeNs,
    ctimeNs: stat.ctimeNs,
  };
}

function fingerprintsEqual(left, right) {
  return left.dev === right.dev
    && left.ino === right.ino
    && left.size === right.size
    && left.mtimeNs === right.mtimeNs
    && left.ctimeNs === right.ctimeNs;
}

/** Read the bytes through the exact regular-file inode whose stamp we retain. */
function readRegularFileSnapshot(path, purpose) {
  let descriptor;
  try {
    descriptor = openSync(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
    const before = fstatSync(descriptor, { bigint: true });
    if (!before.isFile()) throw new Error(`${purpose} must be a regular file: ${path}`);
    if (before.size > BigInt(MAX_CLAUDE_SCIENCE_CONFIG_BYTES)) {
      throw new Error(
        `${purpose} is larger than the ${MAX_CLAUDE_SCIENCE_CONFIG_BYTES}-byte configuration limit and will not be read or rewritten: ${path}`,
      );
    }
    // A size check followed by readFileSync still lets a concurrent grow turn
    // the read into an unbounded allocation. Read through the already-opened
    // inode into a buffer that grows only to maximum-plus-one. The sentinel byte
    // distinguishes an exact-limit file from one that grew after `fstat`.
    let bounded = Buffer.allocUnsafe(Math.min(
      MAX_CLAUDE_SCIENCE_CONFIG_BYTES + 1,
      Math.max(64 * 1024, Number(before.size) + 1),
    ));
    let offset = 0;
    while (true) {
      if (offset === bounded.byteLength) {
        if (bounded.byteLength === MAX_CLAUDE_SCIENCE_CONFIG_BYTES + 1) break;
        const grown = Buffer.allocUnsafe(Math.min(
          MAX_CLAUDE_SCIENCE_CONFIG_BYTES + 1,
          bounded.byteLength * 2,
        ));
        bounded.copy(grown, 0, 0, offset);
        bounded = grown;
      }
      const count = readSync(descriptor, bounded, offset, bounded.byteLength - offset, null);
      if (count === 0) break;
      offset += count;
    }
    if (offset > MAX_CLAUDE_SCIENCE_CONFIG_BYTES) {
      throw new Error(
        `${purpose} grew beyond the ${MAX_CLAUDE_SCIENCE_CONFIG_BYTES}-byte configuration limit while it was being read and will not be rewritten: ${path}`,
      );
    }
    const originalBytes = Buffer.from(bounded.subarray(0, offset));
    const after = fstatSync(descriptor, { bigint: true });
    if (!fingerprintsEqual(fingerprintFromStat(before), fingerprintFromStat(after))) {
      throw new Error(`${purpose} changed while it was being read: ${path}`);
    }
    return { originalBytes, fingerprint: fingerprintFromStat(before) };
  } catch (error) {
    if (error?.code === 'ELOOP') {
      throw new Error(`${purpose} must not be a symbolic link: ${path}`);
    }
    throw error;
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
}

export function resolveNodeBinary({ environment = process.env, current = process.execPath } = {}) {
  const configured = environment.MTRACK_NODE_BIN;
  if (configured) {
    if (!isAbsolute(configured) || !executable(configured)) {
      throw new Error('MTRACK_NODE_BIN must be an absolute path to an executable file');
    }
    return configured;
  }
  const candidates = [current, '/opt/homebrew/bin/node', '/usr/local/bin/node'];
  const found = candidates.find(candidate => isAbsolute(candidate) && executable(candidate));
  if (!found) throw new Error('Could not locate an absolute Node.js executable for the mtrack connector');
  return found;
}

export function connectorPaths(repositoryRoot) {
  const root = resolve(repositoryRoot);
  const connector = join(root, 'connector');
  return {
    root,
    connector,
    launcher: join(connector, 'scripts', 'run-mtrack-mcp.sh'),
    server: join(connector, 'dist', 'mtrack-mcp-server.mjs'),
    app: join(connector, 'dist', 'mtrack-mcp-app.html'),
    artifactTemplate: join(connector, 'dist', 'mtrack-viewer-artifact.html'),
  };
}

export function preflightConnectorFiles(repositoryRoot, { requireBuild = true } = {}) {
  const paths = connectorPaths(repositoryRoot);
  assertRegularFile(paths.launcher, 'The mtrack connector launcher');
  if (!(lstatSync(paths.launcher).mode & 0o111)) {
    throw new Error(`The mtrack connector launcher is not executable: ${paths.launcher} (chmod +x it)`);
  }
  if (requireBuild) {
    assertRegularFile(paths.server, 'The mtrack MCP server bundle');
    assertRegularFile(paths.app, 'The mtrack MCP App page');
    assertRegularFile(paths.artifactTemplate, 'The mtrack standalone artifact template');
    const app = readFileSync(paths.app, 'utf8');
    if (
      !/data-mtrack-viewer=["']present["']/u.test(app)
      || !app.includes('data-mtrack-viewer-bundle')
      || !app.includes('data-mtrack-bridge')
    ) {
      throw new Error(
        `The mtrack MCP App build is incomplete at ${paths.app}. Build the viewer first, then run "npm run build" in connector/.`,
      );
    }
    const artifact = readFileSync(paths.artifactTemplate, 'utf8');
    if (
      !/<meta name=["']mtrack-artifact-build["'] content=["'][0-9a-f]{64}["']/u.test(artifact)
      || !artifact.includes('id="mtrack-bundle"')
      || !artifact.includes('id="mtrack-root"')
    ) {
      throw new Error(
        `The mtrack standalone artifact build is incomplete at ${paths.artifactTemplate}. Build the viewer first, then run "npm run build" in connector/.`,
      );
    }
  }
  return paths;
}

export function desiredServerEntry(repositoryRoot, options = {}) {
  const paths = connectorPaths(repositoryRoot);
  return {
    name: MTRACK_CONNECTOR_NAME,
    command: '/bin/bash',
    args: [paths.launcher],
    env: {
      // Let the launcher resolve Node through PATH and stable Homebrew
      // prefixes. Storing process.execPath here pins a Cellar version and
      // breaks registration on the next `brew upgrade node`.
      MTRACK_NODE_BIN: options.nodeBinary,
      MTRACK_ROOT: paths.root,
      MTRACK_PYTHON: options.pythonBinary,
    },
  };
}

// ------------------------------------------------------------ local-mcp.json

export function validateLocalMcpConfig(config) {
  if (!isPlainObject(config) || !Array.isArray(config.servers)) {
    throw new Error('The Claude Science local MCP config must be an object with a "servers" array');
  }
  const managed = config.servers.filter(server => isPlainObject(server) && server.name === MTRACK_CONNECTOR_NAME);
  if (managed.length > 1) {
    throw new Error(`The Claude Science local MCP config has duplicate ${MTRACK_CONNECTOR_NAME} entries; remove one by hand`);
  }
  return config;
}

export function readLocalMcpConfig(configPath = DEFAULT_LOCAL_MCP_PATH) {
  if (!existsSync(configPath)) {
    return { config: { servers: [] }, originalBytes: null, fingerprint: null, configPath };
  }
  const snapshot = readRegularFileSnapshot(configPath, 'The Claude Science local MCP config');
  const { originalBytes } = snapshot;
  const text = decodeUtf8(originalBytes, 'The Claude Science local MCP config', configPath);
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`The Claude Science local MCP config is not valid JSON: ${configPath}`);
  }
  return {
    config: validateLocalMcpConfig(parsed),
    originalBytes,
    fingerprint: snapshot.fingerprint,
    configPath,
  };
}

function arraysEqual(left, right) {
  return Array.isArray(left) && Array.isArray(right)
    && left.length === right.length
    && left.every((value, index) => value === right[index]);
}

export function describeServerMismatch(server, desired) {
  if (!server) return ['entry is missing'];
  const mismatches = [];
  if (server.command !== desired.command) mismatches.push('command');
  if (!arraysEqual(server.args, desired.args)) mismatches.push('args');
  if (!isPlainObject(server.env)) {
    mismatches.push('env');
  } else {
    for (const key of MANAGED_ENV_KEYS) {
      if (server.env[key] !== desired.env[key]) mismatches.push(`env.${key}`);
    }
  }
  return mismatches;
}

export function serverMatches(server, desired) {
  return describeServerMismatch(server, desired).length === 0;
}

/** Add or update our entry, leaving every other server byte-identical. */
export function installServerEntry(config, desired) {
  validateLocalMcpConfig(config);
  const managedEnv = Object.fromEntries(
    Object.entries(desired.env).filter(([, value]) => value !== undefined),
  );
  const index = config.servers.findIndex(server => isPlainObject(server) && server.name === MTRACK_CONNECTOR_NAME);
  if (index < 0) {
    return { changed: true, config: { ...config, servers: [...config.servers, { ...desired, env: managedEnv }] } };
  }
  const existing = config.servers[index];
  if (serverMatches(existing, desired)) return { changed: false, config };
  const servers = [...config.servers];
  const preservedEnv = isPlainObject(existing.env) ? { ...existing.env } : {};
  for (const key of MANAGED_ENV_KEYS) delete preservedEnv[key];
  servers[index] = {
    ...existing,
    ...desired,
    env: { ...preservedEnv, ...managedEnv },
  };
  return { changed: true, config: { ...config, servers } };
}

export function removeServerEntry(config) {
  validateLocalMcpConfig(config);
  const servers = config.servers.filter(
    server => !(isPlainObject(server) && server.name === MTRACK_CONNECTOR_NAME),
  );
  if (servers.length === config.servers.length) return { changed: false, config };
  return { changed: true, config: { ...config, servers } };
}

// ------------------------------------------------------- where writes may go

function isInside(root, path) {
  const child = relative(root, path);
  return child === '' || (child !== '..' && !child.startsWith(`..${sep}`) && !isAbsolute(child));
}

/**
 * The folder a configuration write may not leave. A path under
 * ~/.claude-science is confined to ~/.claude-science; an explicit --config or
 * --toml path elsewhere is the person's own choice, so its folder is the bound.
 */
function writeBoundaryFor(path) {
  const absolute = resolve(path);
  return isInside(CLAUDE_SCIENCE_HOME, absolute) ? CLAUDE_SCIENCE_HOME : dirname(absolute);
}

function danglingLink(link, boundary) {
  const remedy = link === boundary
    ? `Create the folder it points to, or remove the link so this command can create ${boundary}`
    : `Create the folder it points to inside ${boundary}, or replace the link with a real folder`;
  return new Error(
    `${link} is a symbolic link to a folder that does not exist. ${remedy}, then run this command again.`,
  );
}

/**
 * Require the folder that holds `path` to resolve inside its write boundary,
 * and return that folder's resolved path. A symbolic link at the boundary
 * itself is followed: a person may keep all of ~/.claude-science on another
 * volume on purpose. A link below the boundary that resolves outside it is
 * refused, because the backup, the temporary file and the rename would all land
 * outside the folder this installer is meant to change. With `create`, each missing folder is made only
 * after its parent has been checked; without it, checking stops at the first
 * missing folder, since nothing below it exists yet.
 */
export function confineConfigDirectory(path, { create = false } = {}) {
  const boundary = writeBoundaryFor(path);
  const directory = dirname(resolve(path));
  if (!existsSync(boundary)) {
    let entry = null;
    try {
      entry = lstatSync(boundary);
    } catch {
      // Missing altogether; created below when asked.
    }
    if (entry?.isSymbolicLink()) throw danglingLink(boundary, boundary);
    if (!create) return null;
    mkdirSync(boundary, { recursive: true, mode: 0o700 });
  }
  const boundaryReal = realpathSync.native(boundary);
  if (!statSync(boundaryReal).isDirectory()) throw new Error(`${boundary} must be a folder.`);
  let current = boundary;
  for (const part of relative(boundary, directory).split(sep).filter(Boolean)) {
    current = join(current, part);
    let entry;
    try {
      entry = lstatSync(current);
    } catch (error) {
      if (error?.code !== 'ENOENT') throw error;
      if (!create) return null;
      mkdirSync(current, { mode: 0o700 });
      entry = lstatSync(current);
    }
    if (entry.isSymbolicLink()) {
      let target;
      try {
        target = realpathSync.native(current);
      } catch {
        throw danglingLink(current, boundary);
      }
      if (!isInside(boundaryReal, target)) {
        throw new Error(
          `${current} is a symbolic link to ${target}, which is outside ${boundary}. mtrack writes Claude Science `
          + `configuration only inside ${boundary}. Replace the link with a real folder (move in any files you `
          + 'need from the link target), then run this command again.',
        );
      }
      if (!statSync(target).isDirectory()) throw new Error(`${current} must lead to a folder.`);
    } else if (!entry.isDirectory()) {
      throw new Error(`${current} must be a folder.`);
    }
  }
  const real = realpathSync.native(directory);
  if (!isInside(boundaryReal, real)) {
    throw new Error(
      `${directory} resolves to ${real}, outside ${boundary}. mtrack writes Claude Science configuration only `
      + `inside ${boundary}. Check the folders on that path for a symbolic link, then run this command again.`,
    );
  }
  return real;
}

// -------------------------------------------------------- atomic file writes

function fingerprintMatches(path, expected) {
  if (!expected) return !existsSync(path);
  try {
    const current = lstatSync(path, { bigint: true });
    if (current.isSymbolicLink() || !current.isFile()) return false;
    return fingerprintsEqual(fingerprintFromStat(current), expected);
  } catch {
    return false;
  }
}

function allocateBackupPath(path, label, now) {
  const stamp = now.toISOString().replace(/[:.]/g, '-');
  const base = `${path}.before-${label}-${stamp}`;
  if (!existsSync(base)) return base;
  for (let suffix = 1; suffix < 10_000; suffix += 1) {
    const candidate = `${base}-${suffix}`;
    if (!existsSync(candidate)) return candidate;
  }
  throw new Error(`Could not allocate a unique backup path beside ${path}`);
}

function syncDirectory(directory) {
  let descriptor;
  try {
    descriptor = openSync(directory, constants.O_RDONLY);
    fsyncSync(descriptor);
  } catch {
    // Directory fsync is best effort; the rename itself is the atomic step.
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
}

/**
 * Back up, write to a temporary file, verify nothing changed underneath us, then
 * rename into place. Returns the backup path, or null when the file was new.
 */
export function writeFileAtomically(path, contents, document, { label, now = new Date(), nonce = randomUUID() } = {}) {
  const directory = dirname(path);
  assertConfigByteLimit(contents, 'The updated configuration file', path);
  // Checked again before the backup, the temporary file and the rename, so a
  // folder swapped for a link part-way through is refused before the next write.
  confineConfigDirectory(path, { create: true });

  if (!fingerprintMatches(path, document.fingerprint)) {
    throw new Error(`${path} changed while this command was running; re-run it rather than overwriting the new content`);
  }

  let backupPath = null;
  if (document.originalBytes) {
    confineConfigDirectory(path);
    backupPath = allocateBackupPath(path, label, now);
    const descriptor = openSync(backupPath, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY, 0o600);
    try {
      writeFileSync(descriptor, document.originalBytes);
      fsyncSync(descriptor);
    } finally {
      closeSync(descriptor);
    }
    chmodSync(backupPath, 0o600);
  }

  const temporaryPath = join(directory, `.${basename(path)}.tmp-${process.pid}-${nonce}`);
  let created = false;
  try {
    confineConfigDirectory(path);
    const descriptor = openSync(temporaryPath, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY, 0o600);
    created = true;
    try {
      writeFileSync(descriptor, contents, 'utf8');
      fsyncSync(descriptor);
    } finally {
      closeSync(descriptor);
    }
    chmodSync(temporaryPath, 0o600);
    if (!fingerprintMatches(path, document.fingerprint)) {
      throw new Error(`${path} changed while this command was running; re-run it rather than overwriting the new content`);
    }
    confineConfigDirectory(path);
    renameSync(temporaryPath, path);
    created = false;
    chmodSync(path, 0o600);
    syncDirectory(directory);
  } finally {
    if (created && existsSync(temporaryPath)) unlinkSync(temporaryPath);
  }
  return backupPath;
}

export function planLocalMcpConfigFile({
  configPath = DEFAULT_LOCAL_MCP_PATH,
  desired,
  mode = 'install',
} = {}) {
  if (!['install', 'remove'].includes(mode)) throw new Error(`Unsupported mode: ${mode}`);
  if (mode === 'install' && (!isPlainObject(desired) || desired.name !== MTRACK_CONNECTOR_NAME)) {
    throw new Error(`Install mode requires a ${MTRACK_CONNECTOR_NAME} server definition`);
  }
  // Before reading, so a refused link stops both files before either is written.
  confineConfigDirectory(configPath);
  const document = readLocalMcpConfig(configPath);
  const result = mode === 'install'
    ? installServerEntry(document.config, desired)
    : removeServerEntry(document.config);
  const contents = `${JSON.stringify(result.config, null, 2)}\n`;
  assertConfigByteLimit(contents, 'The updated Claude Science local MCP config', configPath);
  return {
    ...result,
    document,
    contents,
    configPath,
    kind: 'local-mcp.json',
  };
}

function publicPlanResult(plan, { wrote = false, backupPath = null } = {}) {
  const { document: _document, contents: _contents, kind: _kind, ...result } = plan;
  return { ...result, wrote, backupPath };
}

export function commitLocalMcpConfigPlan(plan, { dryRun = false, now, nonce } = {}) {
  if (!plan.changed || dryRun) return publicPlanResult(plan);
  const backupPath = writeFileAtomically(
    plan.configPath,
    plan.contents,
    plan.document,
    { label: 'mtrack-local', now, nonce },
  );
  return publicPlanResult(plan, { wrote: true, backupPath });
}

export function updateLocalMcpConfigFile({
  configPath = DEFAULT_LOCAL_MCP_PATH,
  desired,
  mode = 'install',
  dryRun = false,
  now,
  nonce,
} = {}) {
  const plan = planLocalMcpConfigFile({ configPath, desired, mode });
  return commitLocalMcpConfigPlan(plan, { dryRun, now, nonce });
}

// ---------------------------------------------------------------- config.toml
//
// There is no TOML parser in Node's standard library and pulling one in for a
// single array would put a dependency in the trust path of a file that grants
// filesystem access. Instead we edit exactly one key, and refuse — loudly — any
// shape we cannot round-trip.

const SANDBOX_TABLE = 'sandbox';
const USER_READ_PATHS = 'user_read_paths';

function tomlEscape(value) {
  let out = '';
  for (const character of value) {
    const code = character.codePointAt(0) ?? 0;
    if (character === '\\') out += '\\\\';
    else if (character === '"') out += '\\"';
    else if (character === '\n') out += '\\n';
    else if (character === '\t') out += '\\t';
    else if (character === '\r') out += '\\r';
    else if (code < 0x20 || code === 0x7f) out += `\\u${code.toString(16).padStart(4, '0')}`;
    else out += character;
  }
  return out;
}

function renderPathArray(paths, indent) {
  const single = `[${paths.map(path => `"${tomlEscape(path)}"`).join(', ')}]`;
  if (`${indent}${USER_READ_PATHS} = ${single}`.length <= 120) return single;
  const inner = paths.map(path => `${indent}  "${tomlEscape(path)}",`).join('\n');
  return `[\n${inner}\n${indent}]`;
}

/** Walk from `start` over one TOML array literal, respecting strings and comments. */
function scanArray(text, start) {
  let index = start;
  while (index < text.length && (text[index] === ' ' || text[index] === '\t')) index += 1;
  if (text[index] !== '[') return { ok: false, reason: `${USER_READ_PATHS} is not an inline array` };
  let depth = 0;
  while (index < text.length) {
    const character = text[index];
    if (character === '"' || character === "'") {
      if (text.startsWith(character.repeat(3), index)) {
        return { ok: false, reason: `${USER_READ_PATHS} uses a multi-line string, which this installer will not rewrite` };
      }
      const quote = character;
      index += 1;
      while (index < text.length && text[index] !== quote) {
        if (quote === '"' && text[index] === '\\') index += 1;
        index += 1;
      }
      if (index >= text.length) return { ok: false, reason: 'unterminated string in config.toml' };
      index += 1;
      continue;
    }
    if (character === '#') {
      while (index < text.length && text[index] !== '\n') index += 1;
      continue;
    }
    if (character === '[') depth += 1;
    if (character === ']') {
      depth -= 1;
      if (depth === 0) return { ok: true, end: index + 1 };
    }
    index += 1;
  }
  return { ok: false, reason: `${USER_READ_PATHS} has an unterminated array` };
}

function parsePathArray(literal) {
  const inner = literal.slice(1, -1);
  const paths = [];
  let index = 0;
  let expectValue = true;
  while (index < inner.length) {
    const character = inner[index];
    if (character === undefined) break;
    if (character === ' ' || character === '\t' || character === '\n' || character === '\r') {
      index += 1;
      continue;
    }
    if (character === '#') {
      while (index < inner.length && inner[index] !== '\n') index += 1;
      continue;
    }
    if (character === ',') {
      if (expectValue) return { ok: false, reason: `${USER_READ_PATHS} contains an empty element` };
      expectValue = true;
      index += 1;
      continue;
    }
    if (!expectValue) return { ok: false, reason: `${USER_READ_PATHS} is missing a comma between values` };
    if (character !== '"' && character !== "'") {
      return { ok: false, reason: `${USER_READ_PATHS} contains a non-string value, which this installer will not rewrite` };
    }
    const quote = character;
    index += 1;
    let value = '';
    while (index < inner.length && inner[index] !== quote) {
      if (quote === '"' && inner[index] === '\\') {
        const escape = inner[index + 1];
        index += 2;
        if (escape === 'n') value += '\n';
        else if (escape === 't') value += '\t';
        else if (escape === 'r') value += '\r';
        else if (escape === '"') value += '"';
        else if (escape === '\\') value += '\\';
        else if (escape === 'u' || escape === 'U') {
          const width = escape === 'u' ? 4 : 8;
          const hex = inner.slice(index, index + width);
          if (!/^[0-9a-fA-F]+$/u.test(hex) || hex.length !== width) {
            return { ok: false, reason: `${USER_READ_PATHS} contains an invalid \\${escape} escape` };
          }
          value += String.fromCodePoint(Number.parseInt(hex, 16));
          index += width;
        } else {
          return { ok: false, reason: `${USER_READ_PATHS} contains an unsupported escape sequence` };
        }
        continue;
      }
      value += inner[index];
      index += 1;
    }
    if (index >= inner.length) return { ok: false, reason: `${USER_READ_PATHS} has an unterminated string` };
    index += 1;
    paths.push(value);
    expectValue = false;
  }
  return { ok: true, paths };
}

/**
 * Locate `[sandbox].user_read_paths`.
 *
 * @returns one of
 *   `{ ok: true, found: true, paths, replaceStart, replaceEnd, indent }`
 *   `{ ok: true, found: false, insertAt }`   — `[sandbox]` exists, the key does not
 *   `{ ok: true, found: false, insertAt: null }` — no `[sandbox]` table at all
 *   `{ ok: false, reason }`                  — refuse and tell the user
 */
export function locateSandboxPaths(text) {
  // A table header or key-looking line inside a multiline string is data, not
  // TOML structure. This intentionally narrow editor cannot tokenize that
  // safely, so refuse the whole document instead of inserting a duplicate key.
  if (text.includes('"""') || text.includes("'''")) {
    return { ok: false, reason: 'config.toml contains a multi-line string, which this installer will not rewrite' };
  }
  // Quoted keys can carry escapes, so a textual comparison is not a semantic
  // comparison: `["sand\u0062ox"]` is `[sandbox]`. Refuse quoted structural
  // syntax rather than append a second table/key that a TOML parser rejects.
  if (/^\s*\[\[?\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')/mu.test(text)) {
    return { ok: false, reason: 'config.toml uses a quoted table name, which this installer will not rewrite' };
  }
  if (/^\s*\[\[?\s*sandbox\s*\.\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')/mu.test(text)) {
    return { ok: false, reason: 'config.toml uses a quoted table below sandbox, which this installer will not rewrite' };
  }
  if (/^\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')\s*\./mu.test(text)
      || /^\s*sandbox\s*\.\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')/mu.test(text)) {
    return { ok: false, reason: 'config.toml uses quoted dotted-key syntax, which this installer will not rewrite' };
  }
  if (/^\s*\[\[\s*(?:"sandbox"|'sandbox'|sandbox)\s*\]\]/mu.test(text)) {
    return { ok: false, reason: 'config.toml represents sandbox as an array of tables ([[sandbox]])' };
  }
  if (/^\s*(?:"sandbox"|'sandbox'|sandbox)\s*\.\s*(?:"user_read_paths"|'user_read_paths'|user_read_paths)(?:\s*\.|\s*=)/mu.test(text)) {
    return { ok: false, reason: 'config.toml defines sandbox.user_read_paths with dotted-key syntax' };
  }
  if (/^\s*\[\[?\s*sandbox\s*\.\s*user_read_paths(?:\s*\.|\s*\]\]?)/mu.test(text)) {
    return { ok: false, reason: 'config.toml represents sandbox.user_read_paths as a table' };
  }
  if (/^\s*(?:"sandbox"|'sandbox'|sandbox)\s*=\s*\{/mu.test(text)) {
    return { ok: false, reason: 'config.toml defines sandbox as an inline table' };
  }
  if (/^\s*\[\s*(?:"sandbox"|'sandbox')\s*\]/mu.test(text)) {
    return { ok: false, reason: 'config.toml uses a quoted sandbox table name, which this installer will not rewrite' };
  }
  const lines = text.split('\n');
  let offset = 0;
  let table = '';
  let sandboxCount = 0;
  let sandboxBodyEnd = null;
  let keyHit = null;

  for (const line of lines) {
    const lineStart = offset;
    offset += line.length + 1;
    const trimmed = line.trim();
    if (table === '' && /^\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')\s*=/u.test(line)) {
      return { ok: false, reason: 'config.toml uses a quoted top-level key, which this installer will not rewrite' };
    }
    // A bare assignment makes `sandbox` a value, while a dotted key defines
    // it implicitly as a table. Appending an explicit `[sandbox]` after either
    // is invalid TOML ("Cannot declare ('sandbox',) twice"). Only inspect the
    // top-level region: the same spelling beneath another table is unrelated.
    if (table === '' && /^\s*sandbox\s*(?:=|\.)/u.test(line)) {
      return {
        ok: false,
        reason: 'config.toml defines sandbox with top-level bare or dotted-key syntax, which this installer will not rewrite',
      };
    }
    if (trimmed.startsWith('[')) {
      const header = /^\[\[?\s*([^\]]*?)\s*\]\]?\s*(?:#.*)?$/u.exec(trimmed);
      if (header) {
        table = header[1];
        if (table === SANDBOX_TABLE) {
          sandboxCount += 1;
          sandboxBodyEnd = offset;
        }
        continue;
      }
    }
    if (table !== SANDBOX_TABLE) continue;
    if (trimmed !== '' && !trimmed.startsWith('#')) sandboxBodyEnd = offset;
    if (/^\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')\s*=/u.test(line)) {
      return { ok: false, reason: 'config.toml uses a quoted key under [sandbox], which this installer will not rewrite' };
    }
    if (/^\s*user_read_paths\s*\./u.test(line)) {
      return { ok: false, reason: 'config.toml defines user_read_paths with dotted-key syntax under [sandbox]' };
    }
    const key = /^(\s*)user_read_paths\s*=/u.exec(line);
    if (!key) continue;
    if (keyHit) return { ok: false, reason: `config.toml defines ${USER_READ_PATHS} more than once under [sandbox]` };
    keyHit = { lineStart, indent: key[1] ?? '', valueStart: lineStart + line.indexOf('=') + 1 };
  }

  if (sandboxCount > 1) {
    return { ok: false, reason: 'config.toml defines the [sandbox] table more than once' };
  }
  if (!keyHit) {
    return { ok: true, found: false, insertAt: sandboxCount === 1 ? sandboxBodyEnd : null };
  }

  const scanned = scanArray(text, keyHit.valueStart);
  if (!scanned.ok) return { ok: false, reason: scanned.reason };
  const literal = text.slice(text.indexOf('[', keyHit.valueStart), scanned.end);
  const parsed = parsePathArray(literal);
  if (!parsed.ok) return { ok: false, reason: parsed.reason };
  return {
    ok: true,
    found: true,
    paths: parsed.paths,
    replaceStart: keyHit.lineStart,
    replaceEnd: scanned.end,
    indent: keyHit.indent,
  };
}

/**
 * Add or remove one sandbox path.
 *
 * @returns `{ changed, text, paths, before }`
 */
export function applySandboxPath(text, targetPath, mode = 'add') {
  const located = locateSandboxPaths(text);
  if (!located.ok) {
    throw new Error(
      `${located.reason}. Edit ~/.claude-science/config.toml by hand: under [sandbox], ${mode === 'add' ? 'add' : 'remove'} ${JSON.stringify(targetPath)} in the ${USER_READ_PATHS} array.`,
    );
  }

  if (!located.found) {
    if (mode === 'remove') return { changed: false, text, paths: [], before: [] };
    const block = `[${SANDBOX_TABLE}]\n${USER_READ_PATHS} = ${renderPathArray([targetPath], '')}\n`;
    if (located.insertAt === null) {
      const separator = text.length === 0 || text.endsWith('\n\n') ? '' : text.endsWith('\n') ? '\n' : '\n\n';
      return { changed: true, text: `${text}${separator}${block}`, paths: [targetPath], before: [] };
    }
    const head = text.slice(0, located.insertAt);
    const tail = text.slice(located.insertAt);
    return {
      changed: true,
      text: `${head}${USER_READ_PATHS} = ${renderPathArray([targetPath], '')}\n${tail}`,
      paths: [targetPath],
      before: [],
    };
  }

  const before = located.paths;
  const has = before.includes(targetPath);
  if (mode === 'add' && has) return { changed: false, text, paths: before, before };
  if (mode === 'remove' && !has) return { changed: false, text, paths: before, before };
  const paths = mode === 'add' ? [...before, targetPath] : before.filter(path => path !== targetPath);

  // Removing our path from an array that held only ours leaves an empty array,
  // which is valid TOML and preserves the user's structure.
  const rendered = `${located.indent}${USER_READ_PATHS} = ${renderPathArray(paths, located.indent)}`;
  return {
    changed: true,
    text: `${text.slice(0, located.replaceStart)}${rendered}${text.slice(located.replaceEnd)}`,
    paths,
    before,
  };
}

export function readConfigToml(configPath = DEFAULT_CONFIG_TOML_PATH) {
  if (!existsSync(configPath)) {
    return { text: '', originalBytes: null, fingerprint: null, configPath };
  }
  const snapshot = readRegularFileSnapshot(configPath, 'The Claude Science config.toml');
  const { originalBytes } = snapshot;
  return {
    text: decodeUtf8(originalBytes, 'The Claude Science config.toml', configPath),
    originalBytes,
    fingerprint: snapshot.fingerprint,
    configPath,
  };
}

export function planSandboxGrantFile({
  configPath = DEFAULT_CONFIG_TOML_PATH,
  repositoryRoot,
  mode = 'add',
} = {}) {
  const target = resolve(repositoryRoot);
  // Before reading, so a refused link stops both files before either is written.
  confineConfigDirectory(configPath);
  const document = readConfigToml(configPath);
  const applied = applySandboxPath(document.text, target, mode);
  assertConfigByteLimit(applied.text, 'The updated Claude Science config.toml', configPath);
  return {
    changed: applied.changed,
    configPath,
    paths: applied.paths,
    before: applied.before,
    target,
    document,
    contents: applied.text,
    kind: 'config.toml',
  };
}

export function commitSandboxGrantPlan(plan, { dryRun = false, now, nonce } = {}) {
  if (!plan.changed || dryRun) return publicPlanResult(plan);
  const backupPath = writeFileAtomically(
    plan.configPath,
    plan.contents,
    plan.document,
    { label: 'mtrack-local', now, nonce },
  );
  return publicPlanResult(plan, { wrote: true, backupPath });
}

export function updateSandboxGrantFile({
  configPath = DEFAULT_CONFIG_TOML_PATH,
  repositoryRoot,
  mode = 'add',
  dryRun = false,
  now,
  nonce,
} = {}) {
  const plan = planSandboxGrantFile({ configPath, repositoryRoot, mode });
  return commitSandboxGrantPlan(plan, { dryRun, now, nonce });
}

function currentDocumentForRollback(path) {
  return readRegularFileSnapshot(path, 'A configuration file being rolled back');
}

/**
 * Restore one plan only when the path still contains the exact bytes we wrote.
 * A concurrent editor wins: rollback refuses to overwrite their newer work.
 */
export function rollbackConfigurationPlan(plan, { now, nonce } = {}) {
  if (!plan.changed) return { restored: false, reason: 'plan made no change' };
  if (!existsSync(plan.configPath)) {
    if (plan.document.originalBytes === null) {
      return { restored: false, reason: 'new file was not created' };
    }
    throw new Error(`${plan.configPath} disappeared before rollback`);
  }
  const current = currentDocumentForRollback(plan.configPath);
  const expected = Buffer.from(plan.contents, 'utf8');
  if (plan.document.originalBytes !== null && current.originalBytes.equals(plan.document.originalBytes)) {
    return { restored: false, reason: 'original content is still present' };
  }
  if (!current.originalBytes.equals(expected)) {
    throw new Error(`${plan.configPath} changed after mtrack wrote it; refusing to overwrite the newer content`);
  }
  if (plan.document.originalBytes === null) {
    confineConfigDirectory(plan.configPath);
    unlinkSync(plan.configPath);
    syncDirectory(dirname(plan.configPath));
    return { restored: true, removedNewFile: true, backupPath: null };
  }
  const backupPath = writeFileAtomically(
    plan.configPath,
    plan.document.originalBytes,
    current,
    { label: 'mtrack-rollback', now, nonce },
  );
  return { restored: true, removedNewFile: false, backupPath };
}

export function sandboxGrantPresent(repositoryRoot, configPath = DEFAULT_CONFIG_TOML_PATH) {
  const target = resolve(repositoryRoot);
  const document = readConfigToml(configPath);
  const located = locateSandboxPaths(document.text);
  if (!located.ok) return { ok: false, reason: located.reason, paths: [] };
  if (!located.found) return { ok: false, reason: `[sandbox] ${USER_READ_PATHS} is not set`, paths: [] };
  return {
    ok: located.paths.includes(target),
    reason: located.paths.includes(target) ? undefined : `${target} is not granted`,
    paths: located.paths,
  };
}

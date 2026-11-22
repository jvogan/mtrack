#!/usr/bin/env node
/** Isolated configuration tests for scripts/setup_codex.mjs. */

import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import {
  chmodSync,
  copyFileSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const checkout = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const temporary = realpathSync(mkdtempSync(join(tmpdir(), 'mtrack-codex-setup-')));
// The script binds itself to the checkout it sits in. These tests run a copy of
// it, with the real launcher, inside a temporary checkout, so each test sets the
// build state itself and never reads or writes connector/dist of the real one.
function makeCheckout(path) {
  const script = join(path, 'scripts', 'setup_codex.mjs');
  const launcherCopy = join(path, 'connector', 'scripts', 'run-mtrack-mcp.sh');
  mkdirSync(dirname(script), { recursive: true });
  mkdirSync(dirname(launcherCopy), { recursive: true });
  copyFileSync(join(checkout, 'scripts', 'setup_codex.mjs'), script);
  copyFileSync(join(checkout, 'connector', 'scripts', 'run-mtrack-mcp.sh'), launcherCopy);
  chmodSync(launcherCopy, 0o755);
  return { path, script, launcher: launcherCopy };
}
const root = join(temporary, 'checkout');
const { script: setup, launcher } = makeCheckout(root);
const dist = join(root, 'connector', 'dist');
// The built files come from the launcher, so a file it starts to require is
// required of the check as well.
const builtNames = [...new Set(
  [...readFileSync(launcher, 'utf8').matchAll(/\$CONNECTOR_ROOT\/dist\/([\w.-]+)/gu)].map((match) => match[1]),
)];
assert.ok(builtNames.includes('mtrack-mcp-server.mjs'), 'the launcher names the built server');

// A complete build. The server answers the MCP initialize request the way a
// real one does, ends when its input ends, and records how it was started. Each
// page marker sits on a line of its own, so removing one line removes one marker.
const buildId = 'a'.repeat(64);
const answerInitialize = "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: message.params.protocolVersion, capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }";
const serverSource = (behaviour = '', reply = answerInitialize) => `import { writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
writeFileSync(join(dirname(fileURLToPath(import.meta.url)), 'started.json'), JSON.stringify({ cwd: process.cwd(), env: process.env, pid: process.pid, argv: process.argv.slice(1) }));
${behaviour}
let buffer = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => {
  buffer += chunk;
  for (let end = buffer.indexOf('\\n'); end >= 0; end = buffer.indexOf('\\n')) {
    const message = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    if (message.method === 'initialize'${reply ? '' : ' && false'}) {
      process.stdout.write(JSON.stringify(${reply ?? 'null'}) + '\\n');
    }
  }
});
`;
const fixtures = {
  'mtrack-mcp-server.mjs': serverSource(),
  'mtrack-mcp-app.html': [
    '<!doctype html>',
    '<html data-mtrack-viewer="present">',
    '<script data-mtrack-viewer-bundle></script>',
    '<script data-mtrack-bridge></script>',
    '',
  ].join('\n'),
  'mtrack-viewer-artifact.html': [
    '<!doctype html>',
    `<meta name="mtrack-artifact-build" content="${buildId}">`,
    '<script id="mtrack-bundle"></script>',
    '<div id="mtrack-root"></div>',
    '',
  ].join('\n'),
};
assert.deepEqual(Object.keys(fixtures).sort(), [...builtNames].sort(), 'the fixture builds each file the launcher requires');

function writeBuild(names = builtNames) {
  mkdirSync(dist, { recursive: true });
  for (const name of names) writeFileSync(join(dist, name), fixtures[name], 'utf8');
}

function removeBuild(name) {
  unlinkSync(join(dist, name));
}

// The check starts the server, and the server needs no Python before it
// answers: the stub leaves a trace when something runs it.
const pythonTrace = join(temporary, 'python-was-run');
const python = join(temporary, 'python');
writeFileSync(python, `#!/bin/sh\ntouch ${JSON.stringify(pythonTrace)}\nexit 0\n`, { mode: 0o700 });
chmodSync(python, 0o700);

function run(args, env = {}) {
  return spawnSync(process.execPath, [setup, ...args], {
    cwd: root,
    encoding: 'utf8',
    env: { PATH: process.env.PATH ?? '', ...env },
  });
}

function invoke(args, expected = 0) {
  const result = run(args);
  assert.equal(result.status, expected, [result.stdout, result.stderr].join('\n'));
  return result;
}

function base(config) {
  return ['--config', config, '--root', root, '--python', python];
}

// The test runs these programs from PATH, and names one that is absent at the
// start. Bash resolves them, as the launcher does.
function toolPath(name) {
  const found = spawnSync('/bin/bash', ['-c', 'command -v "$1"', 'bash', name], { encoding: 'utf8' });
  const path = found.status === 0 ? (found.stdout ?? '').trim() : '';
  if (!isAbsolute(path)) {
    assert.fail(found.error ? `this test needs /bin/bash to find ${name} on PATH: ${found.error.code}` : `this test needs ${name} on PATH`);
  }
  return path;
}

try {
  for (const name of ['dirname', 'sleep', 'touch']) toolPath(name);
  assert.throws(() => toolPath('no-such-tool-in-any-path'), /this test needs no-such-tool-in-any-path on PATH/u, 'a tool that is absent is named');
  const config = join(temporary, 'account-a', 'config.toml');
  const plan = invoke(base(config));
  assert.equal(existsSync(config), false, 'the no-flag plan must not create a config');
  assert.match(plan.stdout, new RegExp(`config:  ${config.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  assert.match(plan.stdout, /MTRACK_PYTHON/u);

  const noTarget = invoke(['--install', '--root', root, '--python', python], 1);
  assert.match(noTarget.stderr, /default Codex account is never inferred/u);
  assert.match(noTarget.stderr, /--codex-home "\$HOME\/\.codex"/u, 'the refusal says what to pass for the default Codex home');

  mkdirSync(dirname(config), { recursive: true });
  writeFileSync(config, [
    'model = "example-model"',
    '',
    '[features]',
    'web_search = true',
    '',
    '[mcp_servers.docs]',
    'command = "docs-mcp"',
    'args = ["--offline"]',
    '',
  ].join('\n'), 'utf8');
  invoke([...base(config), '--install']);
  const first = readFileSync(config, 'utf8');
  assert.match(first, /^model = "example-model"/mu, 'unrelated scalar survives');
  assert.match(first, /\[features\]\nweb_search = true/u, 'unrelated table survives');
  assert.match(first, /\[mcp_servers\.docs\]\ncommand = "docs-mcp"/u, 'unrelated MCP server survives');
  assert.match(first, /\[mcp_servers\.mtrack\]/u);
  assert.match(first, /command = "\/bin\/bash"/u);
  assert.match(first, new RegExp(`MTRACK_ROOT = ${JSON.stringify(root).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  assert.match(first, new RegExp(`MTRACK_PYTHON = ${JSON.stringify(python).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  assert.match(first, new RegExp(`MTRACK_NODE_BIN = ${JSON.stringify(process.execPath).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  assert.doesNotMatch(first, /MTRACK_DATA_HOME/u, 'managed data stays at the source-checkout fallback unless selected explicitly');

  // The plan and the install above ran with nothing built: registering first
  // and building afterwards is allowed. Only --check needs the build.
  assert.equal(existsSync(dist), false, 'nothing is built yet');
  const unbuilt = invoke([...base(config), '--check'], 1);
  const unbuiltLines = unbuilt.stderr.trimEnd().split('\n');
  assert.equal(unbuiltLines.length, 1, `the failure is one line: ${unbuilt.stderr}`);
  assert.match(unbuiltLines[0], /^setup_codex: the connector is not built in /u);
  for (const name of builtNames) assert.ok(unbuiltLines[0].includes(name), `the line names ${name}`);
  assert.ok(
    unbuiltLines[0].endsWith(`Run in ${root}: node viewer/build.mjs && npm --prefix connector ci && npm --prefix connector run build`),
    'the line ends with what to run',
  );
  assert.match(unbuilt.stdout, /^  status:  current$/mu, 'the config itself is reported as current');

  writeBuild();
  const built = invoke([...base(config), '--check']);
  assert.equal(built.stdout, unbuilt.stdout, 'a missing build changes no line of the report');
  assert.equal(built.stderr, '');

  for (const name of builtNames) {
    removeBuild(name);
    const lacking = invoke([...base(config), '--check'], 1);
    assert.equal(lacking.stderr.trimEnd().split('\n').length, 1, `one line when only ${name} is missing`);
    assert.ok(lacking.stderr.includes(name), `the line names the missing ${name}`);
    for (const other of builtNames.filter((candidate) => candidate !== name)) {
      assert.ok(!lacking.stderr.includes(other), `the line does not name ${other}, which exists`);
    }
    writeBuild([name]);
  }

  // The launcher refuses a symlink, so a symlink does not count as built. A
  // build writes through a symlink and leaves it in place, so the advice names
  // the symlinked files and says to remove them before building.
  const target = join(temporary, 'elsewhere');
  writeFileSync(target, 'built\n', 'utf8');
  for (const name of builtNames) {
    removeBuild(name);
    symlinkSync(target, join(dist, name));
    const linked = invoke([...base(config), '--check'], 1);
    assert.equal(linked.stderr.trimEnd().split('\n').length, 1, `one line for a symlinked ${name}: ${linked.stderr}`);
    assert.match(linked.stderr, new RegExp(`symlinked: ${name.replace(/\./gu, '\\.')}[.;]`, 'u'), `${name} is named as symlinked`);
    assert.ok(linked.stderr.includes(`Remove ${name} before building`), `the line says to remove ${name} first`);
    assert.ok(!/missing or not a regular file/u.test(linked.stderr), 'no file is reported missing');
    for (const other of builtNames.filter((candidate) => candidate !== name)) {
      assert.ok(!linked.stderr.includes(other), `the line does not name ${other}, which is a regular file`);
    }
    // Building again writes through the link: the file is a symlink still.
    writeFileSync(join(dist, name), 'rebuilt\n', 'utf8');
    assert.equal(lstatSync(join(dist, name)).isSymbolicLink(), true, 'a write goes through the symlink');
    invoke([...base(config), '--check'], 1);
    // Removing the link first, as the line says, lets the build replace it.
    removeBuild(name);
    writeBuild([name]);
    invoke([...base(config), '--check']);
  }
  // A missing file and a symlink in one build are both named, each under its own heading.
  removeBuild(builtNames[0]);
  removeBuild(builtNames[1]);
  symlinkSync(target, join(dist, builtNames[1]));
  const mixed = invoke([...base(config), '--check'], 1);
  assert.equal(mixed.stderr.trimEnd().split('\n').length, 1, 'one line for a missing file and a symlink');
  assert.ok(mixed.stderr.includes(`missing or not a regular file: ${builtNames[0]}; symlinked: ${builtNames[1]}.`), mixed.stderr);
  assert.ok(mixed.stderr.includes(`Remove ${builtNames[1]} before building`) && !mixed.stderr.includes(`Remove ${builtNames[0]}`));
  removeBuild(builtNames[1]);
  writeBuild();
  const server = builtNames[0];

  // --check starts the server the config registers, so the launcher decides
  // whether the build is good. The test asks the launcher the same question on
  // its own: it reads the command, the arguments, the directory and the
  // environment out of the config text, starts that, sends initialize and looks
  // for the reply. --check must give the same verdict for every build, and for
  // every launcher, including one edited to demand something the script has
  // never heard of.
  const initializeLine = `${JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'test', version: '0' } } })}\n`;
  function registeredCommand(configPath) {
    const text = readFileSync(configPath, 'utf8');
    const table = text.slice(text.indexOf('[mcp_servers.mtrack]'));
    const value = (key) => JSON.parse(new RegExp(`^${key} = (.*)$`, 'mu').exec(table)[1]);
    const envText = table.slice(table.indexOf('[mcp_servers.mtrack.env]'));
    const env = {};
    for (const match of envText.matchAll(/^([A-Z_]+) = (".*")$/gmu)) env[match[1]] = JSON.parse(match[2]);
    return { command: value('command'), args: JSON.parse(/^args = (.*)$/mu.exec(table)[1]), cwd: value('cwd'), env };
  }
  function launcherVerdict(configPath, environment = {}) {
    const registered = registeredCommand(configPath);
    const started = spawnSync(registered.command, registered.args, {
      cwd: registered.cwd,
      input: initializeLine,
      encoding: 'utf8',
      env: { PATH: process.env.PATH ?? '', ...environment, ...registered.env },
      timeout: 30_000,
    });
    // What the MCP SDK's client reads from the reply: the JSON-RPC envelope with
    // the request's id, and a result with a protocol version, capabilities and a
    // server name and version.
    const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
    const answered = started.stdout.split('\n').some((line) => {
      try {
        const message = JSON.parse(line);
        const result = message.result;
        return message.jsonrpc === '2.0' && message.id === 1 && isObject(result) && typeof result.protocolVersion === 'string'
          && isObject(result.capabilities) && isObject(result.serverInfo)
          && typeof result.serverInfo.name === 'string' && typeof result.serverInfo.version === 'string';
      } catch {
        return false;
      }
    });
    return { answered, stderr: started.stderr };
  }

  function setBuild(overrides = {}) {
    mkdirSync(dist, { recursive: true });
    rmSync(join(dist, 'started.json'), { force: true });
    for (const name of builtNames) {
      rmSync(join(dist, name), { force: true });
      const content = name in overrides ? overrides[name] : fixtures[name];
      if (content === null) continue;
      if (typeof content === 'object' && !Buffer.isBuffer(content)) symlinkSync(content.link, join(dist, name));
      else writeFileSync(join(dist, name), content, 'utf8');
    }
  }
  const lastLine = (text) => text.trimEnd().split('\n').at(-1);
  const REBUILD_ADVICE = 'npm --prefix connector ci';
  function agree(label, { mustRefuse, rebuilds = false, config: configPath = config, args = base(config), env = {}, environment = {} }) {
    const asked = launcherVerdict(configPath, environment);
    const checked = run([...args, '--check'], env);
    assert.equal(checked.status === 0, asked.answered, `--check and the launcher disagree when ${label}: launcher "${asked.stderr.trim()}", check "${checked.stderr.trim()}"`);
    if (mustRefuse) assert.equal(asked.answered, false, `the launcher refuses the build when ${label}`);
    if (!asked.answered) {
      assert.equal(checked.stderr.trimEnd().split('\n').length, 1, `the failure is one line when ${label}: ${checked.stderr}`);
      assert.equal(checked.stderr.includes(REBUILD_ADVICE), rebuilds, `the build commands are printed only for a file that is missing, symlinked or empty, when ${label}: ${checked.stderr}`);
      assert.match(checked.stderr, /^setup_codex: /u, `the failure comes from the script when ${label}`);
      const words = lastLine(asked.stderr).trim();
      // The launcher's own last words reach the reader, unless the build is
      // missing a file the script names before it starts anything.
      if (words && /^\[mtrack\]/u.test(words)) {
        assert.ok(checked.stderr.includes(words) || checked.stderr.includes('is not built in'), `--check reports the launcher's last words when ${label}: ${words}`);
      }
    }
    return { asked, checked };
  }

  setBuild();
  const complete = agree('the build is complete', { mustRefuse: false });
  assert.equal(complete.asked.answered, true, `the launcher answers initialize on the fixture build: ${complete.asked.stderr}`);
  assert.equal(complete.checked.stderr, '');
  assert.equal(existsSync(pythonTrace), false, 'the server answers initialize without starting Python');

  // What the check starts is what the config registers: the same program,
  // arguments, directory and environment. A variable of the shell that the
  // config does not carry stays out, and the config's own values win.
  const oddEnvironment = { MTRACK_ROOT: '/somewhere/else', MTRACK_PYTHON: '/not/python', SECRET_FROM_THE_SHELL: 'x' };
  setBuild();
  const fromElsewhere = spawnSync(process.execPath, [setup, ...base(config), '--check'], {
    cwd: temporary,
    encoding: 'utf8',
    env: { PATH: process.env.PATH ?? '' },
  });
  assert.equal(fromElsewhere.status, 0, fromElsewhere.stderr);
  assert.ok(existsSync(join(dist, 'started.json')), '--check starts the server the config registers');
  const registered = registeredCommand(config);
  const seen = JSON.parse(readFileSync(join(dist, 'started.json'), 'utf8'));
  assert.equal(seen.cwd, registered.cwd, 'the server starts in the registered directory');
  assert.equal(registered.cwd, root, 'the config registers the checkout as the directory');
  for (const [name, value] of Object.entries(registered.env)) assert.equal(seen.env[name], value, `the server sees the registered ${name}`);
  assert.equal(seen.env.MTRACK_NODE_BIN, process.execPath);
  setBuild();
  const shellEnvironment = run([...base(config), '--check'], oddEnvironment);
  assert.equal(shellEnvironment.status, 0, shellEnvironment.stderr);
  const seenAgain = JSON.parse(readFileSync(join(dist, 'started.json'), 'utf8'));
  assert.equal(seenAgain.env.MTRACK_ROOT, root, 'the registered MTRACK_ROOT wins over the shell');
  assert.equal(seenAgain.env.MTRACK_PYTHON, python, 'the registered MTRACK_PYTHON wins over the shell');
  assert.equal(seenAgain.env.SECRET_FROM_THE_SHELL, undefined, 'a variable the config does not carry stays out');
  assert.ok(seenAgain.env.PATH, 'PATH reaches the server');
  assert.equal(existsSync(pythonTrace), false, 'no Python started');

  // The launcher starts in the registered directory and takes no arguments of
  // its own. It changes directory itself later, so a copy that records both on
  // its first line shows what the check started.
  const originalLauncher = readFileSync(launcher, 'utf8');
  writeFileSync(launcher, originalLauncher.replace('set -euo pipefail\n', () => 'set -euo pipefail\nprintf \'%s\\n\' "$PWD" "$#" > "$(dirname "${BASH_SOURCE[0]}")/../dist/launcher-start.txt"\n'), 'utf8');
  setBuild();
  const recorded = spawnSync(process.execPath, [setup, ...base(config), '--check'], { cwd: temporary, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } });
  assert.equal(recorded.status, 0, recorded.stderr);
  assert.deepEqual(readFileSync(join(dist, 'launcher-start.txt'), 'utf8').trimEnd().split('\n'), [root, '0'], 'the launcher starts in the registered directory with no arguments');
  rmSync(join(dist, 'launcher-start.txt'));
  writeFileSync(launcher, originalLauncher, 'utf8');

  const mutants = [];
  const pageWithoutMarkers = '<!doctype html>\n<title>diagnostic</title>\n';
  for (const name of builtNames) {
    mutants.push([`${name} is absent`, { [name]: null }, true, true]);
    mutants.push([`${name} is empty`, { [name]: '' }, true, true]);
    mutants.push([`${name} is a symlink`, { [name]: { link: target } }, true, true]);
    if (name.endsWith('.html')) mutants.push([`${name} is a page without the markers`, { [name]: pageWithoutMarkers }, true]);
    const lines = fixtures[name].split('\n').filter(Boolean);
    if (name.endsWith('.html')) {
      lines.forEach((line, index) => {
        mutants.push([`${name} lacks the line ${JSON.stringify(line)}`, { [name]: `${lines.filter((_, other) => other !== index).join('\n')}\n` }, false]);
      });
    }
  }
  for (const [label, content, mustRefuse] of [
    ['the server has a syntax error', 'export const broken =', true],
    ['the server exits at once without a word', 'process.exit(0);\n', true],
    ['the server exits with a status', 'process.stderr.write("cannot open its data\\n"); process.exit(7);\n', true],
    ['the server throws', 'throw new Error("no module named x");\n', true],
    ['the server answers initialize with an error', serverSource('', "{ jsonrpc: '2.0', id: message.id, error: { code: -32603, message: 'refused' } }"), true],
    ['the server answers with a result that names no server', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: {} }"), true],
    ['the server answers with a server name alone', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { serverInfo: { name: 'mtrack' } } }"), true],
    ['the server answers without a protocol version', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers with a protocol version that is not a string', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: 20250618, capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers without capabilities', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers with capabilities that are null', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: null, serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers with capabilities that are a list', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: [], serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers without a server version', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub' } } }"), true],
    ['the server answers with a server version that is a number', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub', version: 1 } } }"), true],
    ['the server answers with a server name that is a number', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 7, version: '0' } } }"), true],
    ['the server answers without the JSON-RPC version', serverSource('', "{ id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers with another JSON-RPC version', serverSource('', "{ jsonrpc: '1.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }"), true],
    ['the server answers with a result that is a list', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: [] }"), true],
    // A reply with more than the client needs is a whole reply.
    ['the server answers with capabilities, instructions and a title', serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-11-25', capabilities: { tools: { listChanged: true }, logging: {} }, serverInfo: { name: 'stub', version: '1.2.3', title: 'Stub' }, instructions: 'text', _meta: {} } }"), false],
  ]) {
    mutants.push([label, { [server]: content }, mustRefuse]);
  }
  for (const [label, overrides, mustRefuse, rebuilds] of mutants) {
    setBuild(overrides);
    agree(label, { mustRefuse, rebuilds });
  }
  // An empty file is named as empty, apart from a missing one or a symlink.
  for (const name of builtNames) {
    setBuild({ [name]: '' });
    const emptied = invoke([...base(config), '--check'], 1);
    assert.match(emptied.stderr, new RegExp(`empty: ${name.replace(/\./gu, '\\.')}\\.`, 'u'), `${name} is named as empty: ${emptied.stderr}`);
    assert.doesNotMatch(emptied.stderr, /missing|symlinked/u, `${name}: an empty file is neither missing nor symlinked`);
    assert.ok(emptied.stderr.trimEnd().endsWith(`Run in ${root}: node viewer/build.mjs && npm --prefix connector ci && npm --prefix connector run build`));
  }
  setBuild();
  // An incomplete reply is refused by name: the line says what the reply lacks.
  setBuild({ [server]: serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { serverInfo: { name: 'mtrack' } } }") });
  const incomplete = invoke([...base(config), '--check'], 1);
  assert.equal(incomplete.stderr.trimEnd().split('\n').length, 1, incomplete.stderr);
  assert.match(incomplete.stderr, /answered initialize with a reply that lacks result\.protocolVersion, result\.capabilities, result\.serverInfo\.version\./u);
  setBuild({ [server]: serverSource('', "{ jsonrpc: '2.0', id: message.id, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }") });
  invoke([...base(config), '--check']);
  // A byte that is not valid UTF-8 on a marker line: whether grep still finds
  // the marker depends on its locale handling, and the launcher decides.
  for (const locale of ['C', 'C.UTF-8', 'en_US.UTF-8']) {
    setBuild({ 'mtrack-mcp-app.html': Buffer.concat([Buffer.from([0xff]), Buffer.from(fixtures['mtrack-mcp-app.html'])]) });
    agree(`the app page starts with a stray byte under LC_ALL=${locale}`, { mustRefuse: false, env: { LC_ALL: locale }, environment: { LC_ALL: locale } });
  }
  setBuild();

  // A server that throws is reported by the line that names the error, not by
  // the properties and the Node.js version line that follow it.
  setBuild({ [server]: serverSource('throw Object.assign(new Error("Cannot find package \'zzz\'"), { code: \'ERR_MODULE_NOT_FOUND\' });') });
  const thrown = invoke([...base(config), '--check'], 1);
  assert.ok(thrown.stderr.includes('Error: Cannot find package \'zzz\''), thrown.stderr);
  assert.doesNotMatch(thrown.stderr, /Node\.js v\d/u);
  setBuild();

  // A build that works for a server that does not end on its own: the check
  // closes the input, waits briefly, and stops it. Nothing is left running.
  setBuild({ [server]: serverSource('setInterval(() => {}, 1000);') });
  const lingering = Date.now();
  invoke([...base(config), '--check']);
  assert.ok(Date.now() - lingering < 15_000, 'a server that ignores the end of its input is stopped');
  const lingeringPid = JSON.parse(readFileSync(join(dist, 'started.json'), 'utf8')).pid;
  assert.throws(() => process.kill(lingeringPid, 0), /ESRCH/u, 'the check leaves no server running');
  setBuild();

  // Text that is not JSON on the protocol output fails the check with the text.
  setBuild({ [server]: serverSource('process.stdout.write("hello from a profile script\\n");') });
  const noisy = invoke([...base(config), '--check'], 1);
  assert.match(noisy.stderr, /not JSON/u);
  assert.match(noisy.stderr, /hello from a profile script/u);
  setBuild();

  // The registered command is `bash <launcher>`, so the launcher needs to be
  // readable and needs no execute bit. One that bash cannot read fails before
  // anything starts.
  const launcherMode = lstatSync(launcher).mode & 0o777;
  chmodSync(launcher, 0o644);
  agree('the launcher is readable and not executable', { mustRefuse: false });
  assert.equal(launcherVerdict(config).answered, true, 'bash runs a launcher without the execute bit');
  chmodSync(launcher, 0o000);
  const unreadable = run([...base(config), '--check']);
  chmodSync(launcher, launcherMode);
  assert.equal(unreadable.status, 1, 'an unreadable launcher fails the check');
  assert.equal(unreadable.stderr.trimEnd().split('\n').length, 1);

  // The launcher is the judge, so a launcher edited to demand something new
  // changes the verdict with no change to the script. Each edit is made after
  // `set -euo pipefail`, and the edited text is checked to be in place.
  const launcherText = readFileSync(launcher, 'utf8');
  const anchor = 'export MTRACK_ROOT="$REPO_ROOT"\n';
  assert.ok(launcherText.includes(anchor), 'the launcher exports MTRACK_ROOT on a line of its own, after it has found its folders');
  const editedLaunchers = [
    ['the launcher demands a file the script has never heard of', launcherText.replace(anchor, () => `[[ -e "$CONNECTOR_ROOT/dist/never-built" ]] || { echo '[mtrack] never-built is missing' >&2; exit 3; }\n${anchor}`), {}, true],
    ['the launcher demands a variable in its environment', launcherText.replace(anchor, () => `: "\${MTRACK_NEVER_SET:?MTRACK_NEVER_SET is required}"\n${anchor}`), {}, true],
    ['the launcher refuses a managed data folder', launcherText.replace(anchor, () => `if [[ -n "\${MTRACK_DATA_HOME:-}" ]]; then echo '[mtrack] no data home here' >&2; exit 4; fi\n${anchor}`), { dataHome: true }, true],
    ['the launcher stops asking for the artifact page', launcherText.replace(/grep -\w+ '[^']*' "\$ARTIFACT_HTML"/gu, () => 'true'), { artifactPage: pageWithoutMarkers }, false],
    ['the launcher raises its Node.js floor', launcherText.replace(/a>22\|\|\(a===22&&b>=12\)/u, () => 'a>99||(a===99&&b>=12)'), {}, true],
  ];
  for (const [label, edited, options, mustRefuse] of editedLaunchers) {
    assert.notEqual(edited, launcherText, `${label}: the edit applies to the launcher`);
    writeFileSync(launcher, edited, 'utf8');
    chmodSync(launcher, 0o755);
    setBuild(options.artifactPage ? { 'mtrack-viewer-artifact.html': options.artifactPage } : {});
    if (options.dataHome) {
      const dataConfigPath = join(temporary, 'launcher-edit-data', 'config.toml');
      const dataArgs = [...base(dataConfigPath), '--data-home', join(temporary, 'launcher-edit-data-home')];
      invoke([...dataArgs, '--install']);
      agree(label, { mustRefuse, config: dataConfigPath, args: dataArgs });
    } else {
      agree(label, { mustRefuse });
    }
    writeFileSync(launcher, launcherText, 'utf8');
    chmodSync(launcher, launcherMode);
  }
  setBuild();
  agree('the launcher is as it was', { mustRefuse: false });

  // A checkout whose connector folder is a symlink to another checkout's: the
  // launcher resolves its own folder and refuses a MTRACK_ROOT that is not the
  // checkout it sits in.
  const other = makeCheckout(join(temporary, 'other-checkout'));
  mkdirSync(join(dirname(other.launcher), '..', 'dist'), { recursive: true });
  for (const name of builtNames) writeFileSync(join(dirname(other.launcher), '..', 'dist', name), fixtures[name], 'utf8');
  const connectorDirectory = join(root, 'connector');
  const connectorAside = join(root, 'connector-aside');
  renameSync(connectorDirectory, connectorAside);
  symlinkSync(join(other.path, 'connector'), connectorDirectory);
  const crossed = agree('the connector folder is another checkout', { mustRefuse: true });
  assert.match(crossed.checked.stderr, /does not match this checkout/u, 'the launcher says why');
  unlinkSync(connectorDirectory);
  renameSync(connectorAside, connectorDirectory);
  setBuild();

  // No grep on PATH: the launcher cannot test the pages and refuses them.
  const binOnly = join(temporary, 'bin-without-grep');
  mkdirSync(binOnly);
  symlinkSync(toolPath('dirname'), join(binOnly, 'dirname'));
  const noGrep = agree('grep is not on PATH', { mustRefuse: true, env: { PATH: binOnly }, environment: { PATH: binOnly } });
  assert.match(noGrep.checked.stderr, /^setup_codex: the registered server /u);
  assert.match(noGrep.checked.stderr, /grep: command not found/u, 'the line that says what the launcher could not run reaches the reader');
  assert.ok(!noGrep.checked.stderr.includes(REBUILD_ADVICE), 'a build that is whole is not rebuilt for a missing tool');

  // A start that never answers ends with the registered wait, and the
  // server it started does not outlive the check. This copy of the script waits
  // five seconds in place of the twenty the config registers.
  const quick = makeCheckout(join(temporary, 'quick-checkout'));
  const quickText = readFileSync(quick.script, 'utf8').replace('const STARTUP_TIMEOUT_SECONDS = 20;', 'const STARTUP_TIMEOUT_SECONDS = 5;');
  assert.ok(quickText.includes('STARTUP_TIMEOUT_SECONDS = 5;'), 'the script states the wait on a line of its own');
  writeFileSync(quick.script, quickText, 'utf8');
  const quickDist = join(quick.path, 'connector', 'dist');
  mkdirSync(quickDist, { recursive: true });
  for (const name of builtNames) writeFileSync(join(quickDist, name), name === server ? serverSource('setInterval(() => {}, 1000);', null) : fixtures[name], 'utf8');
  const quickConfig = join(temporary, 'quick-home', 'config.toml');
  const quickArgs = ['--config', quickConfig, '--root', quick.path, '--python', python];
  const quickRun = (extra) => spawnSync(process.execPath, [quick.script, ...quickArgs, ...extra], { cwd: quick.path, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } });
  assert.equal(quickRun(['--install']).status, 0);
  assert.match(readFileSync(quickConfig, 'utf8'), /^startup_timeout_sec = 5$/mu, 'the config registers the wait the check applies');
  const startedAt = Date.now();
  const silent = quickRun(['--check']);
  const waited = Date.now() - startedAt;
  assert.equal(silent.status, 1, silent.stdout + silent.stderr);
  assert.match(silent.stderr, /the registered server did not answer initialize within 5 s\./u);
  assert.equal(silent.stderr.trimEnd().split('\n').length, 1);
  assert.ok(waited >= 4900 && waited < 30_000, `the check waits for the registered time and stops: ${waited} ms`);
  assert.ok(existsSync(join(quickDist, 'started.json')), 'the server started within the wait');
  const silentPid = JSON.parse(readFileSync(join(quickDist, 'started.json'), 'utf8')).pid;
  assert.throws(() => process.kill(silentPid, 0), /ESRCH/u, 'a server that never answers is stopped');

  // Nothing the check starts outlives it. A helper of the launcher that holds
  // the output pipes open, a signal sent to the check, a server that leaves a
  // child behind and a server that exits while a child holds its pipes each
  // leave no process running, and the check never waits for a helper to end.
  const helperLog = join(temporary, 'helper-pids');
  const helperBin = join(temporary, 'helper-bin');
  mkdirSync(helperBin);
  writeFileSync(join(helperBin, 'grep'), `#!/bin/bash\necho "$$ $PPID" >> ${JSON.stringify(helperLog)}\nexec sleep 12\n`, { mode: 0o755 });
  const helperPids = () => (existsSync(helperLog) ? readFileSync(helperLog, 'utf8').split(/\s+/u).filter(Boolean).map(Number) : []);
  const isRunning = (pid) => {
    try {
      process.kill(pid, 0);
    } catch (error) {
      return error.code === 'EPERM';
    }
    // A process that has ended and that nothing has reaped yet is a zombie.
    try {
      return !/^\d+ \(.*\) Z/su.test(readFileSync(`/proc/${pid}/stat`, 'utf8'));
    } catch {
      return true;
    }
  };
  const pause = (milliseconds) => new Promise((resolveWait) => setTimeout(resolveWait, milliseconds));
  async function until(condition, milliseconds) {
    for (const start = Date.now(); Date.now() - start < milliseconds; await pause(50)) {
      if (condition()) return true;
    }
    return condition();
  }
  const stopProcesses = (pids) => {
    for (const pid of pids) {
      try { process.kill(pid, 'SIGKILL'); } catch { /* already gone */ }
    }
  };
  function startCheck(scriptPath, args, { workingDirectory = root, path = process.env.PATH ?? '' } = {}) {
    const child = spawn(process.execPath, [scriptPath, ...args], { cwd: workingDirectory, env: { PATH: path }, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8').on('data', (chunk) => { stdout += chunk; });
    child.stderr.setEncoding('utf8').on('data', (chunk) => { stderr += chunk; });
    const finished = new Promise((resolveRun) => child.on('close', (status, signal) => resolveRun({ status, signal, stdout, stderr })));
    return { child, finished, begun: Date.now() };
  }
  // Settled within the limit, or the check is stopped and the test fails.
  async function settle(running, milliseconds, label) {
    let timer;
    const overdue = new Promise((resolveWait) => { timer = setTimeout(() => resolveWait(null), milliseconds); });
    const outcome = await Promise.race([running.finished, overdue]);
    clearTimeout(timer);
    if (outcome === null) running.child.kill('SIGKILL');
    assert.ok(outcome !== null, `${label}: the check is still running after ${milliseconds} ms`);
    return { ...outcome, elapsed: Date.now() - running.begun };
  }
  const slowPath = `${helperBin}:${process.env.PATH ?? ''}`;

  // The wait ends with the limit even when a helper holds the pipes.
  const hurried = makeCheckout(join(temporary, 'hurried-checkout'));
  const hurriedText = readFileSync(hurried.script, 'utf8').replace('const STARTUP_TIMEOUT_SECONDS = 20;', 'const STARTUP_TIMEOUT_SECONDS = 1;');
  assert.ok(hurriedText.includes('STARTUP_TIMEOUT_SECONDS = 1;'), 'the script states the wait on a line of its own');
  writeFileSync(hurried.script, hurriedText, 'utf8');
  mkdirSync(join(hurried.path, 'connector', 'dist'), { recursive: true });
  for (const name of builtNames) writeFileSync(join(hurried.path, 'connector', 'dist', name), fixtures[name], 'utf8');
  const hurriedArgs = ['--config', join(temporary, 'hurried-home', 'config.toml'), '--root', hurried.path, '--python', python];
  assert.equal(spawnSync(process.execPath, [hurried.script, ...hurriedArgs, '--install'], { cwd: hurried.path, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } }).status, 0);
  try {
    const held = await settle(startCheck(hurried.script, [...hurriedArgs, '--check'], { workingDirectory: hurried.path, path: slowPath }), 9000, 'a helper holds the pipes');
    assert.equal(held.status, 1, held.stderr);
    assert.match(held.stderr, /did not answer initialize within 1 s/u);
    assert.ok(held.elapsed < 8000, `the check returns soon after its limit, not when the helper ends: ${held.elapsed} ms`);
    assert.ok(helperPids().length >= 2, 'the helper ran');
    assert.ok(await until(() => helperPids().every((pid) => !isRunning(pid)), 3000), 'the helper and the launcher are not running after the check');
  } finally {
    stopProcesses(helperPids());
    rmSync(helperLog, { force: true });
  }

  // A reply to another request is no reply to this one.
  writeFileSync(join(hurried.path, 'connector', 'dist', server), serverSource('', "{ jsonrpc: '2.0', id: message.id + 1, result: { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'stub', version: '0' } } }"), 'utf8');
  const otherId = spawnSync(process.execPath, [hurried.script, ...hurriedArgs, '--check'], { cwd: hurried.path, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' }, timeout: 20_000 });
  assert.equal(otherId.status, 1, otherId.stdout + otherId.stderr);
  assert.match(otherId.stderr, /did not answer initialize within 1 s/u);

  // A signal sent to the check ends the launcher and its helper with it, and the
  // check ends by the signal, as it would without a server.
  for (const signal of ['SIGTERM', 'SIGINT']) {
    setBuild();
    const running = startCheck(setup, [...base(config), '--check'], { path: slowPath });
    try {
      assert.ok(await until(() => helperPids().length >= 2, 15_000), `${signal}: the helper started`);
      running.child.kill(signal);
      const ended = await settle(running, 5000, signal);
      assert.ok(ended.signal === signal || ended.status === (signal === 'SIGINT' ? 130 : 143), `${signal}: the check ends by the signal: ${ended.signal} ${ended.status}`);
      assert.ok(await until(() => helperPids().every((pid) => !isRunning(pid)), 3000), `${signal}: the helper and the launcher are not running after the check`);
    } finally {
      running.child.kill('SIGKILL');
      stopProcesses(helperPids());
      rmSync(helperLog, { force: true });
    }
  }

  // A check that ends by another way than its own end, here a process.exit while
  // the launcher waits on its helper, still ends the launcher and the helper.
  try {
    const exiting = spawnSync(process.execPath, ['--input-type=module', '-e', `
      import { existsSync, readFileSync } from 'node:fs';
      import { pathToFileURL } from 'node:url';
      const { startRegisteredServer } = await import(pathToFileURL(${JSON.stringify(setup)}).href);
      startRegisteredServer({ command: '/bin/bash', args: [${JSON.stringify(launcher)}], cwd: ${JSON.stringify(root)}, env: ${JSON.stringify(registeredCommand(config).env)}, startupTimeoutSeconds: 30 });
      setInterval(() => { if (existsSync(${JSON.stringify(helperLog)}) && readFileSync(${JSON.stringify(helperLog)}, 'utf8').trim().split(/\\s+/u).length >= 2) process.exit(0); }, 50);
    `], { cwd: root, encoding: 'utf8', env: { PATH: slowPath }, timeout: 20_000 });
    assert.equal(exiting.status, 0, exiting.stderr);
    assert.ok(helperPids().length >= 2, 'the helper ran');
    assert.ok(await until(() => helperPids().every((pid) => !isRunning(pid)), 3000), 'the helper and the launcher are not running after the check exits');
  } finally {
    stopProcesses(helperPids());
    rmSync(helperLog, { force: true });
  }

  // A server that starts a child of its own: the child ends with the check,
  // whether the server answered, failed or exited while the child held its pipes.
  const childPidFile = join(dist, 'child.pid');
  const childMaker = (stdio, after, detached = false) => `const { spawn: spawnChild } = await import('node:child_process');
const child = spawnChild('sleep', ['12'], { stdio: ${stdio}, detached: ${detached} });
child.unref();
writeFileSync(join(dirname(fileURLToPath(import.meta.url)), 'child.pid'), String(child.pid));
${after}`;
  for (const [label, behaviour, reply, expected, escapes] of [
    ['a server that answers', childMaker("'ignore'", ''), undefined, 0],
    ['a server that writes text that is not JSON', childMaker("'ignore'", "process.stdout.write('not json\\n');"), undefined, 1],
    ['a server that exits while its child holds the pipes', childMaker("'inherit'", 'setTimeout(() => process.exit(3), 300);'), null, 1],
    // A child that leaves the group cannot be ended, but it cannot keep the check waiting either.
    ['a server whose child has left its group and holds the pipes', childMaker("'inherit'", '', true), undefined, 0, true],
  ]) {
    setBuild({ [server]: serverSource(behaviour, reply) });
    const begun = Date.now();
    const result = run([...base(config), '--check']);
    const childPid = Number(readFileSync(childPidFile, 'utf8'));
    try {
      assert.equal(result.status, expected, `${label}: ${result.stdout}${result.stderr}`);
      assert.ok(Date.now() - begun < 8000, `${label}: the check does not wait for the child: ${Date.now() - begun} ms`);
      if (!escapes) assert.ok(await until(() => !isRunning(childPid), 3000), `${label}: the child of the server is not running after the check`);
    } finally {
      stopProcesses([childPid]);
    }
  }
  setBuild();


  // A stale config is reported as stale, whatever the build state.
  const staleText = readFileSync(config, 'utf8');
  writeFileSync(config, staleText.replace('tool_timeout_sec = 600', 'tool_timeout_sec = 60'), 'utf8');
  removeBuild(server);
  const staleAndUnbuilt = invoke([...base(config), '--check'], 1);
  assert.match(staleAndUnbuilt.stderr, /not current/u);
  assert.doesNotMatch(staleAndUnbuilt.stderr, /not built/u);
  writeBuild([server]);
  writeFileSync(config, staleText, 'utf8');

  invoke([...base(config), '--check']);
  invoke([...base(config), '--install']);
  assert.equal(readFileSync(config, 'utf8'), first, 'a second install must be byte-for-byte idempotent');

  writeFileSync(config, first.replace('tool_timeout_sec = 600', 'tool_timeout_sec = 60'), 'utf8');
  const stale = invoke([...base(config), '--check'], 1);
  assert.match(stale.stderr, /not current/u);

  // A config that is not current is reported with the settings that differ: the
  // key, the value in the config and the value setup would write, on one line.
  const quoteForPattern = (text) => text.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
  function staleLine(text) {
    writeFileSync(config, text, 'utf8');
    const checked = invoke([...base(config), '--check'], 1);
    writeFileSync(config, first, 'utf8');
    assert.equal(checked.stderr.trimEnd().split('\n').length, 1, `the line is one line: ${checked.stderr}`);
    assert.ok(checked.stderr.startsWith(`setup_codex: mtrack is not current in ${config}: `), checked.stderr);
    assert.ok(checked.stderr.trimEnd().endsWith('; review the plan, then run again with --install.'), checked.stderr);
    assert.match(checked.stdout, /^  status:  not current$/mu);
    return checked.stderr;
  }
  const nodeLine = `MTRACK_NODE_BIN = ${JSON.stringify(process.execPath)}`;
  assert.ok(first.includes(nodeLine) && first.includes('startup_timeout_sec = 20') && first.includes('tool_timeout_sec = 600'));
  assert.ok(staleLine(first.replace('tool_timeout_sec = 600', 'tool_timeout_sec = 60')).includes(': tool_timeout_sec is 60 in the config and setup would write 600; review'));
  assert.ok(staleLine(first.replace('startup_timeout_sec = 20', 'startup_timeout_sec = 45')).includes(': startup_timeout_sec is 45 in the config and setup would write 20; review'));
  assert.ok(staleLine(first.replace(nodeLine, 'MTRACK_NODE_BIN = "/other/node"')).includes(`: env.MTRACK_NODE_BIN is "/other/node" in the config and setup would write ${JSON.stringify(process.execPath)}; review`));
  const both = staleLine(first.replace('startup_timeout_sec = 20', 'startup_timeout_sec = 45').replace(nodeLine, 'MTRACK_NODE_BIN = "/other/node"'));
  assert.ok(both.includes('startup_timeout_sec is 45 in the config and setup would write 20; env.MTRACK_NODE_BIN is "/other/node" in the config'), both);
  assert.ok(staleLine(first.replace('tool_timeout_sec = 600\n', '')).includes(': tool_timeout_sec is not set in the config and setup would write 600; review'));
  assert.ok(staleLine(first.replace('tool_timeout_sec = 600\n', 'tool_timeout_sec = 600\nenabled = false\n')).includes(': enabled is false in the config and setup would not write it; review'));
  assert.ok(staleLine(first.replace('tool_timeout_sec = 600', 'tool_timeout_sec = 60 # slow')).includes(': tool_timeout_sec is 60 in the config and setup would write 600; review'), 'a comment after the value is not part of it');
  assert.ok(staleLine(first.replace('startup_timeout_sec = 20', 'startup_timeout_sec = 20.0')).includes('startup_timeout_sec is 20.0 in the config'));
  const tableStart = first.indexOf('# Added by scripts/setup_codex.mjs');
  const docsStart = first.indexOf('[mcp_servers.docs]');
  const moved = `${first.slice(0, docsStart)}${first.slice(tableStart)}\n${first.slice(docsStart, tableStart)}`;
  assert.ok(staleLine(moved).includes(': the table is not the text setup would write, though no setting differs; review'), 'a table in another place differs in no setting');
  assert.ok(staleLine(first.slice(0, tableStart)).includes(': it has no [mcp_servers.mtrack] table; review'));
  // Seven settings differ here; the line names four and counts the rest.
  const manyDifferences = staleLine(first.replace(/^(command|cwd|startup_timeout_sec|tool_timeout_sec) = .*$/gmu, '$1 = 1').replace(/^(MTRACK_\w+) = .*$/gmu, '$1 = 1'));
  assert.ok(manyDifferences.includes('; and 3 more; review the plan'), manyDifferences);

  const home = join(temporary, 'alternate-codex-home');
  const homeConfig = join(home, 'config.toml');
  invoke(['--codex-home', home, '--root', root, '--python', python, '--install']);
  assert.equal(existsSync(homeConfig), true, '--codex-home must target only its own config.toml');
  invoke(['--codex-home', home, '--root', root, '--python', python, '--check']);

  const dataHome = join(temporary, 'external-ssd-data');
  const dataConfig = join(temporary, 'data-home', 'config.toml');
  invoke([...base(dataConfig), '--data-home', dataHome, '--install']);
  assert.match(readFileSync(dataConfig, 'utf8'), new RegExp(`MTRACK_DATA_HOME = ${JSON.stringify(dataHome).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  invoke([...base(dataConfig), '--data-home', dataHome, '--check']);

  const unsupported = join(temporary, 'unsupported', 'config.toml');
  mkdirSync(dirname(unsupported), { recursive: true });
  writeFileSync(unsupported, 'mcp_servers = { existing = "server" }\n', 'utf8');
  const beforeUnsupported = readFileSync(unsupported, 'utf8');
  const rejected = invoke([...base(unsupported), '--install'], 1);
  assert.match(rejected.stderr, /Refusing to overwrite/u);
  assert.equal(readFileSync(unsupported, 'utf8'), beforeUnsupported, 'unsupported TOML is left untouched');

  const spaced = join(temporary, 'spaced-header', 'config.toml');
  mkdirSync(dirname(spaced), { recursive: true });
  writeFileSync(spaced, [
    '[mcp_servers . mtrack]',
    'command = "old-mtrack"',
    '',
    '[[audit.records]]',
    'label = "must survive after mtrack"',
    '',
  ].join('\n'), 'utf8');
  invoke([...base(spaced), '--install']);
  const spacedInstalled = readFileSync(spaced, 'utf8');
  assert.doesNotMatch(spacedInstalled, /old-mtrack/u, 'a spaced mtrack header is replaced, not duplicated');
  assert.match(spacedInstalled, /\[\[audit\.records\]\]\nlabel = "must survive after mtrack"/u, 'an unrelated array table after mtrack survives');
  invoke([...base(spaced), '--check']);

  const quoted = join(temporary, 'quoted-header', 'config.toml');
  mkdirSync(dirname(quoted), { recursive: true });
  writeFileSync(quoted, [
    '["mcp_servers" . "mtrack"]',
    'command = "old-quoted-mtrack"',
    '',
    '["mcp_servers" . "mtrack" . "env"]',
    'MTRACK_PYTHON = "/old/python"',
    '',
    '["mcp_servers" . "docs"]',
    'command = "docs-mcp"',
    '',
  ].join('\n'), 'utf8');
  invoke([...base(quoted), '--install']);
  const quotedInstalled = readFileSync(quoted, 'utf8');
  assert.doesNotMatch(quotedInstalled, /old-quoted-mtrack|\/old\/python/u, 'quoted parent mtrack tables are replaced');
  assert.match(quotedInstalled, /\["mcp_servers" . "docs"\]\ncommand = "docs-mcp"/u, 'a quoted unrelated MCP parent table survives');
  invoke([...base(quoted), '--check']);

  const arrayMtrack = join(temporary, 'array-mtrack', 'config.toml');
  mkdirSync(dirname(arrayMtrack), { recursive: true });
  writeFileSync(arrayMtrack, '[[mcp_servers.mtrack]]\ncommand = "ambiguous"\n', 'utf8');
  const beforeArrayMtrack = readFileSync(arrayMtrack, 'utf8');
  const arrayRejected = invoke([...base(arrayMtrack), '--install'], 1);
  assert.match(arrayRejected.stderr, /MCP array table/u);
  assert.equal(readFileSync(arrayMtrack, 'utf8'), beforeArrayMtrack, 'an mtrack array table is rejected without modification');

  const parentInline = join(temporary, 'parent-inline', 'config.toml');
  mkdirSync(dirname(parentInline), { recursive: true });
  writeFileSync(parentInline, '[mcp_servers]\nmtrack = { command = "old" }\n', 'utf8');
  const beforeParentInline = readFileSync(parentInline, 'utf8');
  const parentInlineRejected = invoke([...base(parentInline), '--install'], 1);
  assert.match(parentInlineRejected.stderr, /inline or dotted mcp_servers key/u);
  assert.equal(readFileSync(parentInline, 'utf8'), beforeParentInline, 'a parent-table inline mtrack server is rejected without modification');

  const parentDotted = join(temporary, 'parent-dotted', 'config.toml');
  mkdirSync(dirname(parentDotted), { recursive: true });
  writeFileSync(parentDotted, '[mcp_servers]\nmtrack.command = "old"\n', 'utf8');
  const beforeParentDotted = readFileSync(parentDotted, 'utf8');
  const parentDottedRejected = invoke([...base(parentDotted), '--install'], 1);
  assert.match(parentDottedRejected.stderr, /inline or dotted mcp_servers key/u);
  assert.equal(readFileSync(parentDotted, 'utf8'), beforeParentDotted, 'a parent-table dotted mtrack server is rejected without modification');

  const escapedParent = join(temporary, 'escaped-parent', 'config.toml');
  mkdirSync(dirname(escapedParent), { recursive: true });
  writeFileSync(escapedParent, '"mcp_ser\\u0076ers" = { mtrack = { command = "old" } }\n', 'utf8');
  const beforeEscapedParent = readFileSync(escapedParent, 'utf8');
  const escapedParentRejected = invoke([...base(escapedParent), '--install'], 1);
  assert.match(escapedParentRejected.stderr, /inline or dotted mcp_servers key/u);
  assert.equal(readFileSync(escapedParent, 'utf8'), beforeEscapedParent, 'an escaped quoted mcp_servers key is rejected without modification');

  // A control character in the checkout path must not end the line, start
  // another one or reach the terminal. Each name holds a different kind.
  const plainPlan = invoke(base(join(temporary, 'plain-home', 'config.toml'))).stdout;
  const controlNames = ['line\nbreak', 'tab\there', 'carriage\rreturn', 'esc\u001b[2Jx', 'del\u007fx', 'c1\u0085x'];
  for (const name of controlNames) {
    const odd = makeCheckout(join(temporary, name));
    const oddConfig = join(temporary, 'odd-home', 'config.toml');
    const oddArgs = ['--config', oddConfig, '--root', odd.path, '--python', python];
    const oddRun = (extra, expected = 0) => {
      const result = spawnSync(process.execPath, [odd.script, ...oddArgs, ...extra], {
        cwd: odd.path,
        encoding: 'utf8',
        env: { PATH: process.env.PATH ?? '' },
      });
      assert.equal(result.status, expected, `${JSON.stringify(name)}: ${result.stdout}${result.stderr}`);
      return result;
    };
    const label = JSON.stringify(name);
    const planned = oddRun([]);
    for (const text of [planned.stdout, oddRun(['--install']).stdout]) {
      assert.doesNotMatch(text, /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u2028\u2029]/u, `${label}: the report holds no control character`);
      assert.equal(text.split('\n').length, plainPlan.split('\n').length, `${label}: the report has the lines of an ordinary path`);
    }
    const unbuiltOdd = oddRun(['--check'], 1);
    assert.equal(unbuiltOdd.stderr.trimEnd().split('\n').length, 1, `${label}: the failure is one line: ${JSON.stringify(unbuiltOdd.stderr)}`);
    assert.doesNotMatch(unbuiltOdd.stderr, /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u2028\u2029]/u, `${label}: the error holds no control character`);
    const readable = name.replace(/[\u0000-\u001f\u007f-\u009f]/gu, (character) => (
      { '\n': '\\n', '\r': '\\r', '\t': '\\t' }[character] ?? `\\x${character.codePointAt(0).toString(16).padStart(2, '0')}`
    ));
    assert.ok(unbuiltOdd.stderr.includes(readable), `${label}: the error names the path as ${readable}`);
    assert.match(readFileSync(oddConfig, 'utf8'), /MTRACK_ROOT = "/u, `${label}: the config holds the root`);
    rmSync(dirname(oddConfig), { recursive: true, force: true });
  }

  // Two different paths never print alike: a newline and the two characters
  // backslash and n are different names. The error line carries both.
  const newlineName = join(temporary, 'twin', 'a\nb', 'config.toml');
  const backslashName = join(temporary, 'twin', 'a\\nb', 'config.toml');
  const twins = [newlineName, backslashName].map((path) => run(['--check', '--config', path, '--python', python]));
  for (const twin of twins) assert.equal(twin.status, 1);
  assert.notEqual(twins[0].stderr, twins[1].stderr, 'a newline and a backslash with n print differently');
  assert.ok(twins[0].stderr.includes('a\\nb/config.toml'), 'a newline prints as \\n');
  assert.ok(twins[1].stderr.includes('a\\\\nb/config.toml'), 'a backslash prints as two backslashes');
  assert.equal(twins[1].stderr.trimEnd().split('\n').length, 1);

  // The command line of the report can be pasted. An ordinary path prints as
  // it is. A path with a space, a quote or another character the shell reads
  // is quoted, and bash reads the line back as the program and the launcher.
  assert.equal(
    /^  command: (.*)$/mu.exec(plainPlan)?.[1],
    `/bin/bash ${launcher}`,
    'an ordinary path prints without quotes',
  );
  const pasted = join(temporary, 'pasted');
  mkdirSync(pasted);
  for (const name of ['with space', "single'quote", 'dollar$(touch pwned)x', 'semi;colon', 'glob*star', 'hash#tag', 'tilde~name', 'caf\u00e9', 'line\nbreak', 'esc\u001b[2Jx', 'tab\there', 'c1\u0085x', 'del\u007fx', 'separator\u2028x', "quote'and\u001bx"]) {
    const odd = makeCheckout(join(temporary, 'pasted-checkouts', name));
    const planned = spawnSync(process.execPath, [odd.script, '--config', join(temporary, 'pasted-home', 'config.toml'), '--root', odd.path, '--python', python], {
      cwd: odd.path,
      encoding: 'utf8',
      env: { PATH: process.env.PATH ?? '' },
    });
    assert.equal(planned.status, 0, `${JSON.stringify(name)}: ${planned.stderr}`);
    const commandLine = /^  command: (.*)$/mu.exec(planned.stdout)?.[1];
    assert.ok(commandLine?.startsWith('/bin/bash '), `${JSON.stringify(name)}: the command line starts with the shell`);
    assert.doesNotMatch(planned.stdout, /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u2028\u2029]/u, `${JSON.stringify(name)}: the report holds no control character`);
    const words = spawnSync('/bin/bash', ['-c', `for word in ${commandLine}; do printf '%s\\0' "$word"; done`], { cwd: pasted, encoding: 'utf8' });
    assert.deepEqual(words.stdout.split('\0').slice(0, -1), ['/bin/bash', odd.launcher], `${JSON.stringify(name)}: bash reads the printed command back`);
    assert.equal(existsSync(join(pasted, 'pwned')), false, `${JSON.stringify(name)}: pasting the line runs nothing`);
  }

  // The launcher reads its own folder with $(pwd -P), which drops trailing
  // newlines, so a checkout whose name ends in a newline cannot start. The check
  // starts it and reports the launcher's refusal.
  const trailing = makeCheckout(join(temporary, 'ends-with-newline\n'));
  mkdirSync(join(trailing.path, 'connector', 'dist'), { recursive: true });
  for (const name of builtNames) writeFileSync(join(trailing.path, 'connector', 'dist', name), fixtures[name], 'utf8');
  const trailingArgs = ['--config', join(temporary, 'trailing-home', 'config.toml'), '--root', trailing.path, '--python', python];
  const trailingRun = (mode) => spawnSync(process.execPath, [trailing.script, ...trailingArgs, mode], { cwd: trailing.path, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } });
  assert.equal(trailingRun('--install').status, 0);
  const trailingCheck = trailingRun('--check');
  assert.equal(trailingCheck.status, 1, trailingCheck.stdout + trailingCheck.stderr);
  assert.match(trailingCheck.stderr, /does not match this checkout/u);
  assert.equal(trailingCheck.stderr.trimEnd().split('\n').length, 1);

  // Every way of starting the script must run it. A start that runs nothing
  // exits 0 without output, and --check would pass without checking. The
  // missing config makes a real run exit 1 with a message.
  const alias = join(temporary, 'alias');
  symlinkSync(root, alias);
  const fileLink = join(temporary, 'link-to-file', 'entry.mjs');
  mkdirSync(dirname(fileLink));
  symlinkSync(setup, fileLink);
  const folderLink = join(temporary, 'link-to-folder');
  symlinkSync(join(root, 'scripts'), folderLink);
  const missingConfig = join(temporary, 'no-such-home', 'config.toml');
  const starts = [
    ['the plain path', [setup]],
    ['a symlinked folder', [join(alias, 'scripts', 'setup_codex.mjs')]],
    ['a symlinked folder, keeping the path as given', ['--preserve-symlinks-main', join(alias, 'scripts', 'setup_codex.mjs')]],
    ['a symlink to the script file', [fileLink]],
    ['a symlink to the script file, keeping the path as given', ['--preserve-symlinks-main', fileLink]],
    ['a symlink to the scripts folder', [join(folderLink, 'setup_codex.mjs')]],
    ['a symlink to the scripts folder, keeping the path as given', ['--preserve-symlinks-main', join(folderLink, 'setup_codex.mjs')]],
  ];
  for (const [label, prefix] of starts) {
    const started = spawnSync(
      process.execPath,
      [...prefix, '--check', '--config', missingConfig, '--python', python],
      { cwd: temporary, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } },
    );
    assert.equal(started.status, 1, `${label}: ${started.stdout}${started.stderr}`);
    assert.match(started.stderr, /Codex config is missing/u, `${label} runs the script`);
  }
  // The launcher compares MTRACK_ROOT with its real path, so a start that keeps
  // the symlinked path still registers the real one.
  const keptRoot = join(temporary, 'kept-root', 'config.toml');
  const kept = spawnSync(
    process.execPath,
    ['--preserve-symlinks-main', join(alias, 'scripts', 'setup_codex.mjs'), '--install', '--config', keptRoot, '--python', python],
    { cwd: temporary, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } },
  );
  assert.equal(kept.status, 0, `${kept.stdout}${kept.stderr}`);
  assert.match(readFileSync(keptRoot, 'utf8'), new RegExp(`MTRACK_ROOT = ${JSON.stringify(root).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`));
  // The same holds when the symlink is to the script file, or to its folder.
  for (const [label, entry] of [['file', fileLink], ['folder', join(folderLink, 'setup_codex.mjs')]]) {
    const linkedRoot = join(temporary, `kept-root-${label}`, 'config.toml');
    const linked = spawnSync(
      process.execPath,
      ['--preserve-symlinks-main', entry, '--install', '--config', linkedRoot, '--python', python],
      { cwd: temporary, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } },
    );
    assert.equal(linked.status, 0, `${label}: ${linked.stdout}${linked.stderr}`);
    assert.match(readFileSync(linkedRoot, 'utf8'), new RegExp(`MTRACK_ROOT = ${JSON.stringify(root).replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')}`), `${label}: the config holds the real root`);
    const checked = spawnSync(process.execPath, ['--preserve-symlinks-main', entry, '--check', '--config', linkedRoot, '--python', python], { cwd: temporary, encoding: 'utf8', env: { PATH: process.env.PATH ?? '' } });
    assert.equal(checked.status, 0, `${label}: ${checked.stdout}${checked.stderr}`);
  }

  // The documents print commands for this script. Each document is one
  // workflow: its printed steps run in order, from the checkout root, in a home
  // of their own, with Node started directly and no shell. A printed command is
  // parsed under a strict rule first, and anything outside it fails the test.
  setBuild();
  mkdirSync(join(root, '.venv', 'bin'), { recursive: true });
  writeFileSync(join(root, '.venv', 'bin', 'python'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });

  // A word is a bare run of path characters or one double-quoted string of path
  // characters and the variables $HOME and $ROOT.
  const printedWord = /(?:[A-Za-z0-9_.\/-]+|"(?:[A-Za-z0-9_.\/-]|\$(?:HOME|ROOT)(?![A-Za-z0-9_]))*")/uy;
  const withinHome = (home, path) => {
    const relation = relative(home, path);
    return relation === '' || (!relation.startsWith('..') && !isAbsolute(relation));
  };

  /** The argument list of one printed command, with its variables expanded. */
  function parsePrinted(text, { home, variables }) {
    const words = [];
    let index = 0;
    const source = text.trim();
    while (index < source.length) {
      printedWord.lastIndex = index;
      const match = printedWord.exec(source);
      assert.ok(match, `this test does not run ${JSON.stringify(text)}: it stops at ${JSON.stringify(source.slice(index))}`);
      words.push(match[0]);
      index += match[0].length;
      assert.ok(index === source.length || source[index] === ' ', `this test does not run ${JSON.stringify(text)}: a word ends at ${JSON.stringify(source.slice(index))}`);
      while (source[index] === ' ') index += 1;
    }
    assert.deepEqual(words.slice(0, 2), ['node', 'scripts/setup_codex.mjs'], `${JSON.stringify(text)} starts with node and the script`);
    const expand = (word) => {
      const value = word.replace(/^"|"$/gu, '').replace(/\$(HOME|ROOT)/gu, (_, name) => {
        assert.ok(variables[name] !== undefined, `${JSON.stringify(text)} uses $${name} before it is set`);
        return variables[name];
      });
      assert.ok(isAbsolute(value) && !value.split('/').includes('..'), `${JSON.stringify(text)}: ${value} is an absolute path without ..`);
      return value;
    };
    const args = [];
    const options = {};
    let mode = 'plan';
    for (let position = 2; position < words.length; position += 1) {
      const word = words[position];
      if (word === '--install' || word === '--check') {
        assert.equal(mode, 'plan', `${JSON.stringify(text)} names one of --install and --check`);
        mode = word.slice(2);
        args.push(word);
      } else if (['--config', '--codex-home', '--root', '--python', '--data-home'].includes(word)) {
        assert.ok(position + 1 < words.length, `${JSON.stringify(text)}: ${word} has no value`);
        position += 1;
        options[word] = expand(words[position]);
        args.push(word, options[word]);
      } else {
        assert.fail(`${JSON.stringify(text)}: ${word} is not an option this test runs`);
      }
    }
    // Every path the script would write lies under the home of this workflow.
    for (const option of ['--config', '--codex-home', '--data-home']) {
      if (option in options) assert.ok(withinHome(home, options[option]), `${JSON.stringify(text)}: ${option} ${options[option]} is outside ${home}`);
    }
    if ('--root' in options) assert.equal(options['--root'], root, `${JSON.stringify(text)}: --root names the checkout`);
    const config = options['--config'] ?? (options['--codex-home'] ? join(options['--codex-home'], 'config.toml') : null);
    assert.ok(config, `${JSON.stringify(text)} names a target`);
    // The documents register mtrack with the default Codex home.
    assert.equal(config, join(home, '.codex', 'config.toml'), `${JSON.stringify(text)} names the default Codex home`);
    return { args, mode, config };
  }

  /**
   * The logical lines of one fenced block, as bash reads them: a backslash
   * followed by a newline is removed and joins nothing with a space, except
   * inside single quotes and a comment, where it is no continuation. Blank
   * and comment lines run nothing.
   */
  function logicalLines(block) {
    const text = block.join('\n');
    let joined = '';
    let quote = null;
    let comment = false;
    for (let index = 0; index < text.length; index += 1) {
      const character = text[index];
      if (comment) {
        joined += character;
        if (character === '\n') comment = false;
      } else if (quote === "'") {
        joined += character;
        if (character === "'") quote = null;
      } else if (character === '\\') {
        if (text[index + 1] !== '\n') joined += character + (text[index + 1] ?? '');
        index += 1;
      } else if (quote === '"') {
        joined += character;
        if (character === '"') quote = null;
      } else if (character === "'" || character === '"') {
        quote = character;
        joined += character;
      } else if (character === '#' && (joined === '' || /\s/u.test(joined.at(-1)))) {
        comment = true;
        joined += character;
      } else {
        joined += character;
      }
    }
    return joined.split('\n').map((line) => line.trim()).filter((line) => line !== '' && !line.startsWith('#'));
  }

  /**
   * The printed steps of one document, in order. A fenced block that names the
   * script is a setup block: pasted, every line of it runs, so every line must
   * be the ROOT assignment or a command of the script. The last step of a block
   * carries `last`, because a block exits with its last command.
   */
  function printedSteps(text) {
    const steps = [];
    let block = null;
    for (const line of text.split('\n')) {
      if (/^\s*(```|~~~)/u.test(line)) {
        if (block === null) {
          block = [];
        } else {
          if (block.some((code) => code.includes('setup_codex.mjs'))) {
            const lines = logicalLines(block);
            lines.forEach((code, index) => {
              const root = /^(?:export\s+)?ROOT\s*=(.*)$/u.exec(code);
              if (root) {
                assert.equal(root[1], '"$(pwd -P)"', `this test does not run ${JSON.stringify(code)}`);
                steps.push({ kind: 'root' });
              } else if (/^node scripts\/setup_codex\.mjs(?: |$)/u.test(code)) {
                steps.push({ kind: 'command', text: code, last: index === lines.length - 1 });
              } else {
                assert.fail(`this test does not run ${JSON.stringify(code)}: a setup block holds only ROOT="$(pwd -P)" and commands of the script`);
              }
            });
          }
          block = null;
        }
      } else if (block !== null) {
        block.push(line);
      } else {
        for (const span of line.matchAll(/`([^`\n]+)`/gu)) {
          if (span[1].includes('setup_codex.mjs')) steps.push({ kind: 'command', text: span[1], last: true });
        }
      }
    }
    return steps;
  }

  const filesUnder = (directory) => {
    const found = new Map();
    for (const entry of readdirSync(directory, { recursive: true, withFileTypes: true })) {
      if (entry.isFile()) {
        const path = join(entry.parentPath, entry.name);
        found.set(path, readFileSync(path, 'utf8'));
      }
    }
    return found;
  };

  /** Run the printed steps of one document and return their modes in order. */
  function runDocument(name, text) {
    const modes = [];
    const steps = printedSteps(text);
    if (steps.length === 0) return modes;
    const home = mkdtempSync(join(temporary, 'document-home-'));
    const variables = { HOME: home };
    for (const step of steps) {
      if (step.kind === 'root') {
        variables.ROOT = root;
        continue;
      }
      const command = parsePrinted(step.text, { home, variables });
      if (command.mode === 'check') assert.ok(step.last, `${name}: a check ends its block, because a later command would hide its exit status`);
      const before = filesUnder(home);
      const existed = before.has(command.config);
      const result = spawnSync(process.execPath, [setup, ...command.args], {
        cwd: root,
        encoding: 'utf8',
        env: { PATH: process.env.PATH ?? '', HOME: home },
      });
      const label = `${name}: ${step.text}`;
      assert.equal(result.status, 0, `${label}\n${result.stdout}${result.stderr}`);
      assert.match(result.stdout, /^mtrack Codex MCP configuration$/mu, `${label} printed its report`);
      const status = /^  status:  (.*)$/mu.exec(result.stdout)?.[1];
      const after = filesUnder(home);
      const changed = [...after.keys()].filter((path) => after.get(path) !== before.get(path));
      if (command.mode === 'install') {
        assert.equal(status, existed ? 'already current (no write)' : 'installed', `${label} printed its status`);
        assert.deepEqual(changed, existed ? [] : [command.config], `${label} wrote only the config`);
        assert.match(after.get(command.config) ?? '', /^\[mcp_servers\.mtrack\]$/mu, `${label} wrote the mtrack table`);
      } else {
        assert.equal(status, command.mode === 'check' ? 'current' : existed ? 'current (no write)' : 'missing (no write)', `${label} printed its status`);
        assert.deepEqual(changed, [], `${label} wrote nothing`);
      }
      modes.push(command.mode);
    }
    return modes;
  }

  // The lines are joined as Bash joins them: a block of printf commands with
  // every kind of continuation prints the same words when Bash reads the block
  // and when it reads the logical lines one by one.
  const continued = [
    "printf '%s|' one\\", 'two "three\\', 'four" \\', '  five',
    "printf '%s|' six # seven \\", "printf '%s|' eight \\\\", "printf '%s|' 'nine\\ten'", "printf '%s|' eleven",
  ];
  const wordsOf = (script) => spawnSync('/bin/bash', ['-c', script], { encoding: 'utf8' }).stdout;
  assert.equal(wordsOf(continued.join('\n')), 'onetwo|threefour|five|six|eight|\\|nine\\ten|eleven|', 'Bash joins a continuation with nothing');
  assert.equal(logicalLines(continued).map(wordsOf).join(''), wordsOf(continued.join('\n')), 'the logical lines read as Bash reads the block');
  assert.deepEqual(logicalLines(['a\\', 'b c']), ['ab c'], 'a continuation joins with nothing');

  const documents = [
    'README.md',
    'AGENTS.md',
    'connector/README.md',
    ...readdirSync(join(checkout, 'docs')).filter((name) => name.endsWith('.md')).map((name) => `docs/${name}`),
  ];
  const expectedModes = {
    'README.md': ['plan'],
    'docs/MCP_HOSTS.md': ['install'],
    'docs/CODEX_QUICKSTART.md': ['plan', 'install', 'check'],
  };
  const documentText = Object.fromEntries(documents.map((name) => [name, readFileSync(join(checkout, name), 'utf8')]));
  const checkDocument = (name, text) => {
    assert.deepEqual(runDocument(name, text), expectedModes[name] ?? [], `${name} prints the steps this test expects`);
  };
  for (const name of documents) checkDocument(name, documentText[name]);

  // The checks above must fail when a printed workflow breaks or a printed
  // command carries more than it should, and nothing a document prints may run
  // in a shell.
  const edit = (name, from, to) => {
    assert.ok(documentText[name].includes(from), `${name} holds ${from}`);
    return documentText[name].replace(from, to);
  };
  const outside = join(root, 'outside');
  const broken = [
    ['a shell command after the command', 'README.md', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex"`', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex" && printf x > "$ROOT/outside"`', /does not run/u],
    ['a shell command before the command', 'README.md', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex"`', '`printf x > "$HOME/outside"; node scripts/setup_codex.mjs --codex-home "$HOME/.codex"`', /does not run/u],
    ['a target other than the default Codex home', 'README.md', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex"`', '`node scripts/setup_codex.mjs --codex-home "$HOME"`', /names the default Codex home/u],
    ['no --install in the MCP hosts example', 'docs/MCP_HOSTS.md', 'setup_codex.mjs --codex-home "$HOME/.codex" --install`', 'setup_codex.mjs --codex-home "$HOME/.codex"`', /prints the steps this test expects/u],
    ['ROOT set to HOME', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"', 'ROOT="$HOME"', /does not run/u],
    ['ROOT never set', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', '', /before it is set/u],
    ['no install step in the quickstart', 'docs/CODEX_QUICKSTART.md', '"$ROOT/.venv/bin/python" --install', '"$ROOT/.venv/bin/python" --data-home "$HOME/data"', /Codex config is missing/u],
    ['a config outside the home', 'docs/CODEX_QUICKSTART.md', '--config "$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --install', '--config "/srv/elsewhere/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --install', /is outside/u],
    ['a command that is not the script', 'docs/MCP_HOSTS.md', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --install`', '`node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --install` and `bash -c "node scripts/setup_codex.mjs"`', /does not run/u],
    ['a directory change before ROOT', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', 'cd /\nROOT="$(pwd -P)"\n', /does not run/u],
    ['a write before ROOT', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', 'printf x > "$HOME/outside"\nROOT="$(pwd -P)"\n', /does not run/u],
    ['a command between ROOT and the plan', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', 'ROOT="$(pwd -P)"\ncd "$HOME"\n', /does not run/u],
    ['a redirect in the plan', 'docs/CODEX_QUICKSTART.md', '--python "$ROOT/.venv/bin/python"\n```\n\nIt prints', '--python "$ROOT/.venv/bin/python" > "$HOME/outside"\n```\n\nIt prints', /does not run/u],
    ['a plan after the check in one block', 'docs/CODEX_QUICKSTART.md', '"$ROOT/.venv/bin/python" --check\n', '"$ROOT/.venv/bin/python" --check\nnode scripts/setup_codex.mjs --config "$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python"\n', /ends its block/u],
    ['a continuation that Bash joins into one word', 'docs/CODEX_QUICKSTART.md', '"$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --install', '"$HOME/.codex/config.toml"\\\n--root "$ROOT" --python "$ROOT/.venv/bin/python" --install', /does not run/u],
    ['a listing after the check in one block', 'docs/CODEX_QUICKSTART.md', '"$ROOT/.venv/bin/python" --check\n```\n\nThe check prints', '"$ROOT/.venv/bin/python" --check\ncodex mcp list\n```\n\nThe check prints', /does not run/u],
  ];
  // Spellings that run the same steps in bash.
  const equivalent = [
    ['an exported ROOT', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', 'export ROOT="$(pwd -P)"\n'],
    ['a backslash continuation', 'docs/CODEX_QUICKSTART.md', '"$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --install', '"$HOME/.codex/config.toml" \\\n  --root "$ROOT" \\\n  --python "$ROOT/.venv/bin/python" --install'],
    ['a continuation inside a quoted word', 'docs/CODEX_QUICKSTART.md', '"$HOME/.codex/config.toml" --root', '"$HOME/.codex/con\\\nfig.toml" --root'],
    ['a continuation inside an option name', 'docs/CODEX_QUICKSTART.md', '--root "$ROOT" --python "$ROOT/.venv/bin/python" --install', '--ro\\\not "$ROOT" --python "$ROOT/.venv/bin/python" --install'],
    ['a comment line', 'docs/CODEX_QUICKSTART.md', 'ROOT="$(pwd -P)"\n', '# the checkout\nROOT="$(pwd -P)"\n'],
  ];
  for (const [label, name, from, to, failure] of broken) {
    assert.throws(() => checkDocument(name, edit(name, from, to)), (error) => {
      assert.match(error.message, failure, `${label} fails for its own reason`);
      return true;
    }, `${label} fails the document test`);
    assert.equal(existsSync(outside), false, `${label} ran nothing in a shell`);
  }
  for (const text of [
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" ; id',
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" | tee out',
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" > out',
    'node scripts/setup_codex.mjs --codex-home "$(id)"',
    'node scripts/setup_codex.mjs --codex-home "`id`"',
    "node scripts/setup_codex.mjs --codex-home '$HOME/.codex'",
    'node scripts/setup_codex.mjs --codex-home $HOME/.codex',
    'node scripts/setup_codex.mjs --codex-home "$HOME/../outside"',
    'node scripts/setup_codex.mjs --codex-home "$HOMEX/.codex"',
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --force',
    'node scripts/setup_codex.mjs --codex-home',
    'node scripts/setup_codex.mjs --install --check --codex-home "$HOME/.codex"',
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --root "$HOME"',
    'node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --data-home "/srv/elsewhere/data"',
    'node scripts/setup_codex.mjs --codex-home "$ROOT/.codex"',
    'node scripts/setup_codex.mjs --codex-home "$HOME/other"',
    'node scripts/setup_codex.mjs',
    'node scripts/other.mjs --codex-home "$HOME/.codex"',
    'bash scripts/setup_codex.mjs --codex-home "$HOME/.codex"',
    'node ./scripts/setup_codex.mjs --codex-home "$HOME/.codex"',
  ]) {
    assert.throws(
      () => parsePrinted(text, { home: join(temporary, 'parse-home'), variables: { HOME: join(temporary, 'parse-home') } }),
      undefined,
      `${text} is refused`,
    );
  }
  for (const [label, name, from, to] of equivalent) {
    assert.deepEqual(runDocument(name, edit(name, from, to)), expectedModes[name], `${label} runs the same steps`);
  }
  assert.equal(existsSync(outside), false, 'nothing ran outside the homes');

  process.stdout.write('PASS setup Codex — explicit target, TOML preservation, idempotence, and temp-only writes\n');
} finally {
  rmSync(temporary, { recursive: true, force: true });
}

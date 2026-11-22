#!/usr/bin/env node
/**
 * Prove the assembled plugin starts from its own directory and serves real MCP.
 * Uses only Node built-ins so the release check does not borrow the SDK or
 * node_modules from the source checkout.
 */

import {
  existsSync,
  lstatSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  realpathSync,
  rmSync,
  statSync,
} from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { delimiter, dirname, isAbsolute, join, resolve } from 'node:path';
import { execFileSync, spawn } from 'node:child_process';

const pluginRoot = resolve(process.argv[2] || 'dist/mtrack-plugin');
const launcher = join(pluginRoot, 'connector', 'scripts', 'run-mtrack-mcp.sh');
const fixture = join(pluginRoot, 'connector', 'fixtures', 'minimal-result.v1.json');
const pending = new Map();
let nextId = 1;
let stdout = '';
let stderr = '';

function treeSignature(root, relative = '') {
  const directory = join(root, relative);
  const rows = [];
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const child = join(relative, entry.name);
    if (entry.isDirectory()) {
      rows.push(`d:${child}`);
      rows.push(...treeSignature(root, child));
    } else if (entry.isFile()) {
      const stat = statSync(join(root, child));
      rows.push(`f:${child}:${stat.size}:${stat.mtimeMs}`);
    } else {
      rows.push(`x:${child}`);
    }
  }
  return rows;
}

const pluginTreeBefore = treeSignature(pluginRoot);
for (const relative of [
  join('examples', 'demo', 'eb3-nocodazole', 'manifest.json'),
  join('examples', 'demo', 'eb1-reference', 'manifest.json'),
]) {
  const path = join(pluginRoot, relative);
  const manifest = JSON.parse(readFileSync(path, 'utf8'));
  for (const field of ['source_record', 'attribution', 'modifications']) {
    if (!manifest?.source?.[field]) {
      throw new Error(`packaged demo metadata ${relative} omits source.${field}`);
    }
  }
  for (const mediaName of Object.keys(manifest.files ?? {})) {
    if (existsSync(join(dirname(path), mediaName))) {
      throw new Error(`plugin unexpectedly contains demo media declared by ${relative}: ${mediaName}`);
    }
  }
}
const fixturePython = process.env.MTRACK_SMOKE_PYTHON?.trim();
if (!fixturePython || !isAbsolute(fixturePython)) {
  throw new Error(
    'MTRACK_SMOKE_PYTHON must name the absolute interpreter used to generate the smoke fixture.',
  );
}
const dataHome = mkdtempSync(join(tmpdir(), 'mtrack-plugin-smoke-'));
const moviePath = join(dataHome, 'synthetic.npy');
const resultPath = join(dataHome, 'synthetic.result.json');
const bundlePath = join(dataHome, 'synthetic.viewer.json');
const kymographPath = join(dataHome, 'synthetic.kymograph.json');
const discoveryPrefix = dirname(dirname(fixturePython));
const discoveredPython = join(discoveryPrefix, 'bin', 'python');
const fixturePythonReal = realpathSync(fixturePython);
if (!existsSync(discoveredPython) || realpathSync(discoveredPython) !== fixturePythonReal) {
  rmSync(dataHome, { recursive: true, force: true });
  throw new Error(
    'MTRACK_SMOKE_PYTHON must belong to an environment with a matching bin/python '
    + 'so auto discovery can exercise the same interpreter without resolving its symlink',
  );
}
const discoveredPythonIsSymlink = lstatSync(discoveredPython).isSymbolicLink();
if (process.env.MTRACK_SMOKE_REQUIRE_SYMLINK === '1' && !discoveredPythonIsSymlink) {
  rmSync(dataHome, { recursive: true, force: true });
  throw new Error('the adversarial smoke requires a symlinked environment bin/python');
}
const stagedPython = join(pluginRoot, 'python', 'src');
const pythonProbe = String.raw`
import json
from pathlib import Path
import sys
import numpy as np
import mtrack
from mtrack import synth

plugin_root = Path(sys.argv[1]).resolve()
module_path = Path(mtrack.__file__).resolve()
expected_root = (plugin_root / "python" / "src").resolve()
if expected_root not in module_path.parents:
    raise SystemExit(
        f"import escaped staged plugin: {module_path} is not under {expected_root}"
    )
environment_prefix = Path(sys.argv[3]).resolve()
runtime_prefix = Path(sys.prefix).resolve()
base_prefix = Path(sys.base_prefix).resolve()
numpy_path = Path(np.__file__).resolve()
if runtime_prefix != environment_prefix:
    raise SystemExit(
        f"invocation lost its environment prefix: {runtime_prefix} != {environment_prefix}"
    )
if runtime_prefix not in numpy_path.parents and base_prefix not in numpy_path.parents:
    raise SystemExit(
        "numpy escaped the selected environment and its interpreter base: "
        f"{numpy_path} is under neither {runtime_prefix} nor {base_prefix}"
    )
movie, _ = synth.simulate_preset(
    "easy",
    n_frames=8,
    height_px=64,
    width_px=64,
    n_microtubules=2,
    seed_margin_px=8.0,
    max_length_um=4.0,
    burn_in_s=0.0,
)
np.save(sys.argv[2], movie.frames)
print(json.dumps({
    "executable": sys.executable,
    "mtrack": str(module_path),
    "numpy": str(numpy_path),
    "prefix": str(runtime_prefix),
    "base_prefix": str(base_prefix),
}, sort_keys=True))
`;
let pythonEnvironment;
try {
  pythonEnvironment = JSON.parse(execFileSync(
    discoveredPython,
    ['-c', pythonProbe, pluginRoot, moviePath, discoveryPrefix],
    {
      cwd: dataHome,
      env: {
        ...process.env,
        PYTHONPATH: stagedPython,
        PYTHONNOUSERSITE: '1',
        PYTHONDONTWRITEBYTECODE: '1',
      },
      encoding: 'utf8',
      timeout: 30_000,
    },
  ).trim());
} catch (error) {
  rmSync(dataHome, { recursive: true, force: true });
  throw error;
}

const child = spawn('/bin/bash', [launcher], {
  cwd: pluginRoot,
  env: {
    ...process.env,
    MTRACK_ROOT: pluginRoot,
    MTRACK_PYTHON: 'auto',
    MTRACK_PYTHONPATH: stagedPython,
    VIRTUAL_ENV: discoveryPrefix,
    CONDA_PREFIX: '',
    MTRACK_DATA_HOME: dataHome,
    MTRACK_DATA_DIR: join(dataHome, 'datasets'),
    MTRACK_DEMO_CACHE: join(dataHome, 'demo'),
    PYTHONDONTWRITEBYTECODE: '1',
    PATH: process.env.PATH?.split(delimiter).join(delimiter) || '',
  },
  stdio: ['pipe', 'pipe', 'pipe'],
});

function finishError(message) {
  for (const waiter of pending.values()) waiter.reject(new Error(message));
  pending.clear();
}

child.stdout.setEncoding('utf8');
child.stdout.on('data', chunk => {
  stdout += chunk;
  for (;;) {
    const newline = stdout.indexOf('\n');
    if (newline < 0) break;
    const line = stdout.slice(0, newline).trim();
    stdout = stdout.slice(newline + 1);
    if (!line) continue;
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      finishError(`server wrote non-JSON stdout: ${line.slice(0, 300)}`);
      continue;
    }
    const waiter = pending.get(message.id);
    if (!waiter) continue;
    pending.delete(message.id);
    if (message.error) waiter.reject(new Error(JSON.stringify(message.error)));
    else waiter.resolve(message.result);
  }
});
child.stderr.setEncoding('utf8');
child.stderr.on('data', chunk => { stderr += chunk; });
child.on('error', error => finishError(`server failed to start: ${error.message}`));
child.on('exit', code => {
  if (pending.size) finishError(`server exited ${code}: ${stderr.slice(-1200)}`);
});

function send(message) {
  child.stdin.write(`${JSON.stringify(message)}\n`);
}

function request(method, params = {}, timeoutMs = 15_000) {
  const id = nextId++;
  return new Promise((resolvePromise, reject) => {
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`${method} timed out; stderr: ${stderr.slice(-1200)}`));
    }, timeoutMs);
    pending.set(id, {
      resolve(value) {
        clearTimeout(timeout);
        resolvePromise(value);
      },
      reject(error) {
        clearTimeout(timeout);
        reject(error);
      },
    });
    send({ jsonrpc: '2.0', id, method, params });
  });
}

try {
  const initialized = await request('initialize', {
    protocolVersion: '2025-06-18',
    capabilities: {},
    clientInfo: { name: 'mtrack-plugin-smoke', version: '1.0.0' },
  });
  if (!initialized?.serverInfo?.name) throw new Error('initialize returned no serverInfo');
  send({ jsonrpc: '2.0', method: 'notifications/initialized', params: {} });

  const listed = await request('tools/list');
  const names = new Set((listed?.tools || []).map(tool => tool.name));
  for (const required of [
    'mt_summarize',
    'mt_view',
    'mt_track',
    'mt_kymograph',
    'mt_open_movie',
    'mt_demo_menu',
  ]) {
    if (!names.has(required)) throw new Error(`packaged server is missing ${required}`);
  }

  const menu = await request('tools/call', {
    name: 'mt_demo_menu',
    arguments: {},
  });
  if (menu?.isError || menu?.structuredContent?.schema !== 'mtrack.mcp.demo-menu.v1') {
    throw new Error(`mt_demo_menu failed: ${JSON.stringify(menu).slice(0, 1000)}`);
  }
  if (menu.structuredContent.datasets?.length !== 4) {
    throw new Error('mt_demo_menu did not load all four packaged demo profiles');
  }
  if (!menu.structuredContent.datasets.some(
    entry => entry.id === 'zenodo-6850280-llcpk1-apoptotic'
      && entry.pixelSizeUm === 0.043
      && entry.frameIntervalS === 2
      && entry.capability?.quantitativeGrowthRatesTrustworthy === false,
  )) {
    throw new Error('mt_demo_menu omitted or changed the calibrated apoptotic EB3 profile');
  }

  const summarized = await request('tools/call', {
    name: 'mt_summarize',
    arguments: { result_path: fixture },
  });
  if (summarized?.isError) {
    throw new Error(`mt_summarize failed: ${JSON.stringify(summarized).slice(0, 1000)}`);
  }
  if (summarized?.structuredContent?.schema !== 'mtrack.mcp.summary.v1') {
    throw new Error('mt_summarize returned the wrong structured schema');
  }

  const tracked = await request('tools/call', {
    name: 'mt_track',
    arguments: {
      movie_path: moviePath,
      output_path: resultPath,
      viewer_bundle_path: bundlePath,
      axes: 'TYX',
      pixel_size_um: 0.107,
      frame_interval_s: 2.0,
      method: 'dog',
      background: 'none',
      sigma_px: 1.5,
      threshold_snr: 5.0,
      max_distance_px: 8.0,
      min_track_length_frames: 2,
      max_frames: 8,
      timeout_s: 60,
    },
  }, 75_000);
  if (tracked?.isError) {
    throw new Error(`mt_track failed from the staged plugin: ${JSON.stringify(tracked).slice(0, 1600)}`);
  }
  if (tracked?.structuredContent?.interpreter !== discoveredPython) {
    throw new Error(
      `packaged server did not use auto discovery: ${tracked?.structuredContent?.interpreter} !== ${discoveredPython}`,
    );
  }
  if (
    tracked?.structuredContent?.document?.source?.axesOverride !== 'TYX'
    || tracked?.structuredContent?.document?.source?.effectiveAxes !== 'TYX'
    || tracked?.structuredContent?.document?.source?.axisInterpretationSource !== 'user'
  ) {
    throw new Error('mt_track did not preserve the explicit TYX interpretation of the NPY fixture');
  }
  if (!statSync(resultPath).isFile() || !statSync(bundlePath).isFile()) {
    throw new Error('mt_track returned success without writing both staged-plugin outputs');
  }

  const kymographed = await request('tools/call', {
    name: 'mt_kymograph',
    arguments: {
      movie_path: moviePath,
      output_path: kymographPath,
      mode: 'line',
      axes: 'TYX',
      lines_yx: [
        [[8, 8], [55, 55]],
        [[8, 55], [55, 8]],
      ],
      marker_mode: 'lattice',
      pixel_size_um: 0.107,
      frame_interval_s: 2.0,
      width_px: 3,
      max_frames: 8,
      timeout_s: 60,
    },
  }, 75_000);
  if (kymographed?.isError) {
    throw new Error(
      `mt_kymograph failed from the staged plugin: ${JSON.stringify(kymographed).slice(0, 1600)}`,
    );
  }
  if (kymographed?.structuredContent?.interpreter !== discoveredPython) {
    throw new Error('mt_kymograph did not use the staged plugin interpreter');
  }
  if (
    kymographed?.structuredContent?.source?.axesOverride !== 'TYX'
    || kymographed?.structuredContent?.source?.effectiveAxes !== 'TYX'
    || kymographed?.structuredContent?.source?.axisInterpretationSource !== 'user'
  ) {
    throw new Error('mt_kymograph did not preserve the explicit TYX interpretation of the NPY fixture');
  }
  if (kymographed?.structuredContent?.nRois !== 2 || !statSync(kymographPath).isFile()) {
    throw new Error('mt_kymograph did not write both requested manual ROIs');
  }
  // The reply names the page beside the record under Files.
  const kymographPage = kymographed.structuredContent.artifact;
  // The connector names the canonical path (/private/var on macOS).
  const kymographPagePath = join(realpathSync(dataHome), 'synthetic.kymograph.html');
  const kymographHtml = kymographPage?.path === kymographPagePath && existsSync(kymographPagePath)
    && lstatSync(kymographPagePath).isFile() ? readFileSync(kymographPagePath) : null;
  const kymographText = kymographHtml?.toString('utf8') ?? '';
  const kymographFiles = kymographed.content?.find(entry => entry.type === 'text')?.text?.split('\n\nFiles\n')[1]?.split('\n') ?? [];
  if (
    kymographHtml === null
    || !kymographText.startsWith('<!doctype html>')
    || !kymographText.includes("connect-src 'none'")
    || !kymographText.includes(kymographed.structuredContent.kymographId)
    || kymographPage.bytes !== kymographHtml.byteLength
    || kymographPage.sha256 !== createHash('sha256').update(kymographHtml).digest('hex')
    || !kymographFiles.includes(kymographPagePath)
  ) {
    throw new Error(
      `mt_kymograph did not write and list its self-contained offline HTML page at ${kymographPagePath}: `
      + JSON.stringify({ artifact: kymographPage, files: kymographFiles }).slice(0, 800),
    );
  }

  const pluginTreeAfter = treeSignature(pluginRoot);
  if (JSON.stringify(pluginTreeAfter) !== JSON.stringify(pluginTreeBefore)) {
    throw new Error('packaged server modified its plugin installation directory');
  }
  console.log(
    `plugin smoke passed: ${names.size} tools; staged import ${pythonEnvironment.mtrack}; ` +
    `${discoveredPythonIsSymlink ? 'symlinked' : 'regular'} environment Python ` +
    `${pythonEnvironment.executable}; site-packages numpy ${pythonEnvironment.numpy}; ` +
    `summary QC ${summarized.structuredContent.document?.qc?.verdict ?? 'unknown'}; ` +
    'default auto Python wrote result + viewer bundle; kymograph wrote 2 ROIs + offline HTML',
  );
} finally {
  child.kill('SIGTERM');
  rmSync(dataHome, { recursive: true, force: true });
}

#!/usr/bin/env node
// Regression checks for the kymograph viewer builder's read-only freshness gate.

import { spawnSync } from 'node:child_process';
import {
  appendFileSync,
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  unlinkSync,
} from 'node:fs';
import { dirname, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const temporaryRoot = mkdtempSync(resolve(tmpdir(), 'mtrack-kymograph-build-check-'));
const temporaryViewer = resolve(temporaryRoot, 'kymograph-viewer');
const temporaryBuild = resolve(temporaryViewer, 'build.mjs');
const temporaryDistJs = resolve(temporaryViewer, 'dist', 'mtrack-kymograph.js');
const temporaryPythonAsset = resolve(
  temporaryRoot,
  'python',
  'src',
  'mtrack',
  '_kymograph_assets.py',
);
let assertions = 0;

function check(condition, message) {
  assertions++;
  if (!condition) throw new Error(message);
}

function runBuild(...args) {
  return spawnSync(process.execPath, [temporaryBuild, ...args], {
    cwd: temporaryRoot,
    encoding: 'utf8',
  });
}

function output(result) {
  return (result.stdout || '') + (result.stderr || '');
}

try {
  mkdirSync(resolve(temporaryViewer, 'src'), { recursive: true });
  mkdirSync(dirname(temporaryPythonAsset), { recursive: true });
  copyFileSync(resolve(HERE, 'build.mjs'), temporaryBuild);
  copyFileSync(resolve(HERE, 'src', 'app.js'), resolve(temporaryViewer, 'src', 'app.js'));
  copyFileSync(resolve(HERE, 'src', 'style.css'), resolve(temporaryViewer, 'src', 'style.css'));

  const built = runBuild();
  check(built.status === 0, 'initial build failed:\n' + output(built));

  const current = runBuild('--check');
  check(current.status === 0, 'current outputs failed the freshness check:\n' + output(current));
  check(
    current.stdout.includes('generated outputs are current'),
    'successful freshness check did not report that outputs are current',
  );

  const marker = '\n// build-check stale marker\n';
  appendFileSync(temporaryDistJs, marker);
  const stale = runBuild('--check');
  check(stale.status !== 0, 'stale JavaScript passed the freshness check');
  check(
    output(stale).includes('stale kymograph-viewer/dist/mtrack-kymograph.js'),
    'stale JavaScript was not identified by path:\n' + output(stale),
  );
  check(
    readFileSync(temporaryDistJs, 'utf8').endsWith(marker),
    'the freshness check rewrote the stale JavaScript',
  );

  const rebuilt = runBuild();
  check(rebuilt.status === 0, 'rebuild after stale-output check failed:\n' + output(rebuilt));
  unlinkSync(temporaryPythonAsset);
  const missing = runBuild('--check');
  check(missing.status !== 0, 'a missing Python asset passed the freshness check');
  check(
    output(missing).includes('missing python/src/mtrack/_kymograph_assets.py'),
    'missing Python asset was not identified by path:\n' + output(missing),
  );
  check(
    !existsSync(temporaryPythonAsset),
    'the freshness check recreated the missing Python asset',
  );

  const cssSource = resolve(temporaryViewer, 'src', 'style.css');
  appendFileSync(cssSource, '\n.trap::after { content: "</StYlE>"; }\n');
  const cssBreakout = runBuild();
  check(cssBreakout.status !== 0, 'CSS containing </style> passed the inline-safety gate');
  check(
    /CSS[\s\S]*<\/style/i.test(output(cssBreakout)),
    'the CSS breakout was refused without identifying </style>:\n' + output(cssBreakout),
  );

  process.stdout.write('kymograph viewer build check: ' + assertions + ' assertions passed\n');
} finally {
  rmSync(temporaryRoot, { recursive: true, force: true });
}

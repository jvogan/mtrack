#!/usr/bin/env node
// Zero-dependency builder for the self-contained kymograph review artifact.
//
// The Python writer inlines these assets. Keep the source free of imports,
// network dependencies, and literal script-closing tags.

import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const JS_PATH = resolve(HERE, 'src', 'app.js');
const CSS_PATH = resolve(HERE, 'src', 'style.css');
const DIST = resolve(HERE, 'dist');
const PY_ASSET = resolve(REPO, 'python', 'src', 'mtrack', '_kymograph_assets.py');
const CHECK = process.argv.includes('--check');

function inlineSafe(text, label, element) {
  if (/^\s*(?:import|export)\b/m.test(text)) {
    throw new Error(label + ' must be a classic, self-contained script (no import/export).');
  }
  for (const needle of ['</' + element, '<!--', '<![CDATA[']) {
    if (text.toLowerCase().includes(needle.toLowerCase())) {
      throw new Error(label + ' contains inline-unsafe text: ' + needle);
    }
  }
}

function pyLiteral(text) {
  return "'" + text
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r/g, '\\r')
    .replace(/\n/g, '\\n\\\n') + "'";
}

function kb(text) {
  return (Buffer.byteLength(text, 'utf8') / 1024).toFixed(1) + ' kB';
}

function pythonAsset(js, css, hash) {
  return [
    '"""Generated kymograph viewer assets — DO NOT EDIT.',
    '',
    'Produced by ``node kymograph-viewer/build.mjs`` from ``kymograph-viewer/src``.',
    'The Python artifact writer inlines these strings and therefore needs no',
    'browser-side package or network access.',
    '"""',
    '',
    'BUILD_HASH = ' + pyLiteral(hash),
    '',
    'KYMOGRAPH_JS = ' + pyLiteral(js),
    '',
    'KYMOGRAPH_CSS = ' + pyLiteral(css),
    '',
  ].join('\n');
}

function outputState(outputs) {
  const problems = [];
  for (const output of outputs) {
    let actual;
    try {
      actual = readFileSync(output.path, 'utf8');
    } catch (error) {
      if (error?.code === 'ENOENT') {
        problems.push({ kind: 'missing', path: output.path });
        continue;
      }
      throw error;
    }
    if (actual !== output.text) {
      problems.push({ kind: 'stale', path: output.path });
    }
  }
  return problems;
}

function main() {
  const js = readFileSync(JS_PATH, 'utf8').trim() + '\n';
  const css = readFileSync(CSS_PATH, 'utf8').trim() + '\n';
  inlineSafe(js, 'JavaScript', 'script');
  inlineSafe(css, 'CSS', 'style');
  const hash = createHash('sha256').update(js).update(css).digest('hex').slice(0, 16);
  const outputs = [
    { path: resolve(DIST, 'mtrack-kymograph.js'), text: js },
    { path: resolve(DIST, 'mtrack-kymograph.css'), text: css },
    { path: PY_ASSET, text: pythonAsset(js, css, hash) },
  ];

  process.stdout.write('mtrack kymograph viewer build\n');
  process.stdout.write('  js   ' + kb(js) + '\n');
  process.stdout.write('  css  ' + kb(css) + '\n');
  process.stdout.write('  hash ' + hash + '\n');
  if (CHECK) {
    const problems = outputState(outputs);
    if (problems.length > 0) {
      const details = problems
        .map(({ kind, path }) => '    ' + kind + ' ' + relative(REPO, path))
        .join('\n');
      throw new Error(
        'generated outputs are stale or missing:\n' + details +
        '\n  Run node kymograph-viewer/build.mjs to update them.',
      );
    }
    process.stdout.write('  generated outputs are current (--check: nothing written)\n');
    return;
  }

  mkdirSync(DIST, { recursive: true });
  for (const output of outputs) {
    writeFileSync(output.path, output.text);
  }
  process.stdout.write(
    '  wrote ' + relative(REPO, DIST) + '/ and ' + relative(REPO, PY_ASSET) + '\n',
  );
}

try {
  main();
} catch (error) {
  process.stderr.write('build failed: ' + (error?.message || String(error)) + '\n');
  process.exit(1);
}

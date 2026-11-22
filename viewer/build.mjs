#!/usr/bin/env node
// Zero-dependency bundler for the mtrack viewer.
//
// The repo has no node_modules and the viewer must not acquire one: the output
// is a single classic script that Python inlines into a self-contained HTML
// file. So this walks the ES-module import graph itself, orders the modules
// dependencies-first, strips the `import`/`export` keywords (every module ends
// up in one shared scope) and concatenates.
//
// Because that flattening removes module boundaries, a top-level name declared
// in two modules would silently shadow. The build fails loudly on that instead.
//
// Usage:
//   node viewer/build.mjs            build dist/ + the Python asset module
//   node viewer/build.mjs --no-min   keep comments and indentation
//   node viewer/build.mjs --check    build in memory, write nothing, and fail
//                                    if what is on disk is not what that build
//                                    would have written
//   node viewer/build.mjs --hash     build in memory, print the hash, write
//                                    nothing, and compare nothing
//
// `--hash` exists so that a non-zero exit can mean one thing. Four callers ask
// this program a single question — what does the source build to? — and each
// does its own, narrower comparison with the answer: the two connector builders
// and `connector/app-smoke.mjs` hash `viewer/dist` themselves, and
// `scripts/setup_claude_science.mjs` compares against `_viewer_assets.py`'s
// `BUILD_HASH`. All four treat a non-zero exit as "the viewer source does not
// build". Folding the freshness gate into the mode they call would make that
// assumption false, and they would report a stale checkout as a broken one.

import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { dirname, resolve, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = resolve(HERE, 'src');
const DIST = resolve(HERE, 'dist');
const PY_ASSET = resolve(HERE, '..', 'python', 'src', 'mtrack', '_viewer_assets.py');
const ENTRY = resolve(SRC, 'app.js');
const CSS = resolve(SRC, 'style.css');

const args = new Set(process.argv.slice(2));
const MINIFY = !args.has('--no-min');
const CHECK_ONLY = args.has('--check');
const HASH_ONLY = args.has('--hash');
if (CHECK_ONLY && HASH_ONLY) {
  // They disagree about what a non-zero exit means, which is the whole reason
  // both exist. Silently preferring one would hand the caller the other's
  // semantics without saying so.
  process.stderr.write('build failed: --check and --hash are mutually exclusive.\n');
  process.exit(2);
}

const IMPORT_RE = /^import\s+(?:[\w${},\s*]+\s+from\s+)?['"]([^'"]+)['"];?\s*$/;
const DECL_RE = /^(?:export\s+)?(?:async\s+)?(const|let|var|function|class)\s+([A-Za-z_$][\w$]*)/;

/** Reject an import this bundler would mangle instead of bundling.
 *
 *  `IMPORT_RE` is anchored to a whole line, so a statement wrapped across lines
 *  matches nothing: the dependency is never followed *and* `import {` survives
 *  into the output. The build then reports success and the page dies at load
 *  with "Cannot use import statement outside a module" — a silent corruption
 *  that a string check over the HTML cannot see either. Anything that starts
 *  like an import and is not one this bundler understands stops the build. */
function checkImportLine(path, trimmed, lineNo) {
  if (!/^import\b/.test(trimmed) || IMPORT_RE.test(trimmed)) return;
  throw new Error(
    rel(path) + ':' + lineNo + ': this bundler only understands a complete ' +
    'single-line import.\n    ' + trimmed.slice(0, 80) +
    '\n  Put the whole statement on one line: import { a, b } from \'./mod.js\';'
  );
}

/** Depth-first module order, dependencies before dependents. */
function collect(entry) {
  const order = [];
  const state = new Map(); // path → 'visiting' | 'done'

  function visit(path, from) {
    const seen = state.get(path);
    if (seen === 'done') return;
    if (seen === 'visiting') {
      throw new Error('Import cycle involving ' + rel(path) + ' (from ' + rel(from) + ')');
    }
    state.set(path, 'visiting');
    let text;
    try {
      text = readFileSync(path, 'utf8');
    } catch (err) {
      throw new Error('Cannot read ' + rel(path) + (from ? ' imported by ' + rel(from) : ''));
    }
    const deps = [];
    const lines = text.split('\n');
    for (let i = 0; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      checkImportLine(path, trimmed, i + 1);
      const m = IMPORT_RE.exec(trimmed);
      if (!m) continue;
      if (!m[1].startsWith('./')) {
        throw new Error(rel(path) + ' imports "' + m[1] + '"; only relative imports are allowed.');
      }
      deps.push(resolve(dirname(path), m[1]));
    }
    for (const dep of deps) visit(dep, path);
    state.set(path, 'done');
    order.push({ path, text });
  }

  visit(entry, null);
  return order;
}

function rel(p) {
  return p ? relative(resolve(HERE, '..'), p) : '(entry)';
}

/** Remove import lines and the `export` keyword; return the module body. */
function flatten(mod, declarations) {
  const out = [];
  const lines = mod.text.split('\n');
  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const trimmed = raw.trim();
    // `collect` already refused these; checked again here because this is the
    // loop that would emit the broken line, and the two must never diverge.
    checkImportLine(mod.path, trimmed, i + 1);
    if (IMPORT_RE.test(trimmed)) continue;
    if (/^export\s*\{[^}]*\}\s*;?\s*$/.test(trimmed)) {
      throw new Error(rel(mod.path) + ': re-export blocks are not supported by this bundler.');
    }
    if (/^export\s+default\b/.test(trimmed)) {
      throw new Error(rel(mod.path) + ': default exports are not supported by this bundler.');
    }
    let line = raw;
    if (/^export\s/.test(raw)) line = raw.replace(/^export\s+/, '');
    const decl = DECL_RE.exec(raw);
    if (decl && raw[0] !== ' ' && raw[0] !== '\t') {
      const name = decl[2];
      const prev = declarations.get(name);
      if (prev && prev !== mod.path) {
        throw new Error(
          'Top-level name "' + name + '" is declared in both ' + rel(prev) + ' and ' +
          rel(mod.path) + '. After flattening they would collide — rename one.'
        );
      }
      declarations.set(name, mod.path);
    }
    out.push(line);
  }
  return out.join('\n');
}

/** Comment stripping that respects strings. Conservative by construction: it
 *  walks the text character by character rather than using regexes. */
function stripComments(text) {
  let out = '';
  let i = 0;
  const n = text.length;
  let quote = null;
  while (i < n) {
    const c = text[i];
    if (quote) {
      out += c;
      if (c === '\\') { out += text[i + 1] || ''; i += 2; continue; }
      if (c === quote) quote = null;
      i++;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') { quote = c; out += c; i++; continue; }
    if (c === '/' && text[i + 1] === '/') {
      while (i < n && text[i] !== '\n') i++;
      continue;
    }
    if (c === '/' && text[i + 1] === '*') {
      i += 2;
      while (i < n && !(text[i] === '*' && text[i + 1] === '/')) i++;
      i += 2;
      continue;
    }
    if (c === '/') {
      // A regex literal: copy it verbatim so `//` inside it survives.
      const before = out.replace(/\s+$/, '');
      const prev = before[before.length - 1];
      const isRegex = prev === undefined || '(,=:[!&|?{};+-*%~^<>'.includes(prev) ||
        /(^|[^\w$])(return|typeof|case|in|of|new|delete|void|do|else)$/.test(before);
      if (isRegex) {
        out += c;
        i++;
        let inClass = false;
        while (i < n) {
          const d = text[i];
          out += d;
          i++;
          if (d === '\\') { out += text[i] || ''; i++; continue; }
          if (d === '[') inClass = true;
          else if (d === ']') inClass = false;
          else if (d === '/' && !inClass) break;
        }
        continue;
      }
    }
    out += c;
    i++;
  }
  return out;
}

function squeeze(text, allowIndentStrip) {
  const lines = text.split('\n').map((l) => l.replace(/\s+$/, ''));
  const kept = [];
  for (const line of lines) {
    const value = allowIndentStrip ? line.replace(/^[ \t]+/, '') : line;
    if (value === '') {
      if (kept.length && kept[kept.length - 1] === '') continue;
      kept.push('');
    } else {
      kept.push(value);
    }
  }
  return kept.join('\n').replace(/\n{2,}/g, '\n').trim();
}

function buildJs() {
  const modules = collect(ENTRY);
  const declarations = new Map();
  const parts = [];
  for (const mod of modules) {
    let body = flatten(mod, declarations);
    if (MINIFY) {
      body = stripComments(body);
      // Multi-line template literals would not survive indentation stripping.
      body = squeeze(body, !body.includes('`'));
    }
    parts.push('/* ' + rel(mod.path) + ' */\n' + body);
  }
  const banner = '/* mtrack viewer — generated by viewer/build.mjs. Edit viewer/src/*.js instead. */\n';
  const bundled = banner + '(function(){\n"use strict";\n' + parts.join('\n') + '\n})();\n';
  assertInlineSafe(bundled, 'JS bundle', 'script');
  return bundled;
}

/** The output is inlined into a <script> element, so a literal closing tag —
 *  even inside a string — would truncate the script in the HTML parser. `<!--`
 *  would open a legacy comment. Neither can be escaped away after the fact, so
 *  the build refuses to produce output containing them. */
function assertInlineSafe(text, what, element) {
  for (const needle of ['</' + element, '<!--', '<![CDATA[']) {
    const at = text.toLowerCase().indexOf(needle.toLowerCase());
    if (at < 0) continue;
    const context = text.slice(Math.max(0, at - 70), at + 40).replace(/\n/g, '\\n');
    throw new Error(
      what + ' contains "' + needle + '", which would break out of the inlined ' +
      '<' + element + '> element. Rewrite it (e.g. split the string) near:\n    …' + context + '…'
    );
  }
}

function buildCss() {
  const text = readFileSync(CSS, 'utf8');
  const out = MINIFY ? squeeze(stripComments(text), true) : text;
  assertInlineSafe(out, 'CSS', 'style');
  return out;
}

function pyLiteral(text) {
  // A plain triple-quoted string would break on a stray backslash or quote, so
  // the generated module carries an explicit, escaped single-quoted literal.
  const escaped = text
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r/g, '\\r')
    .replace(/\n/g, '\\n\\\n');
  return "'" + escaped + "'";
}

function pythonAsset(js, css, hash) {
  return [
    '"""Generated viewer assets — DO NOT EDIT.',
    '',
    'Produced by ``node viewer/build.mjs`` from ``viewer/src/``. Kept as a Python',
    'module rather than package data so that ``mtrack.viewer`` can inline the',
    'browser bundle without depending on how the package was installed.',
    '"""',
    '',
    'BUILD_HASH = ' + pyLiteral(hash),
    '',
    'VIEWER_JS = ' + pyLiteral(js),
    '',
    'VIEWER_CSS = ' + pyLiteral(css),
    '',
  ].join('\n');
}

/**
 * Compare what a build would write against what is on disk.
 *
 * `optional` marks an output that is gitignored, so its absence is a fresh
 * checkout rather than a defect. That distinction is not fussiness: the
 * kymograph twin compared its gitignored `dist/` unconditionally, and
 * `node kymograph-viewer/build.mjs --check` therefore *could not pass on CI at
 * all* — a clean checkout has no dist, both files read as `missing`, and it
 * threw. It was green on developer machines only because dist already existed
 * there. `release-gates.yml` had to delete that line; the comment there is the
 * post-mortem. Present-but-different is still a hard failure on every output,
 * which is the state that actually ships stale code.
 */
function outputState(outputs) {
  const problems = [];
  for (const output of outputs) {
    let actual;
    try {
      actual = readFileSync(output.path, 'utf8');
    } catch (error) {
      if (error && error.code === 'ENOENT') {
        if (!output.optional) problems.push({ kind: 'missing', path: output.path });
        continue;
      }
      throw error;
    }
    if (actual !== output.text) problems.push({ kind: 'stale', path: output.path });
  }
  return problems;
}

function main() {
  const js = buildJs();
  const css = buildCss();
  const hash = createHash('sha256').update(js).update(css).digest('hex').slice(0, 16);
  const distJs = resolve(DIST, 'mtrack-viewer.js');
  const distCss = resolve(DIST, 'mtrack-viewer.css');
  // One list, used both to check and to write, so the two can never describe
  // different bytes. A `--check` comparing text assembled separately from the
  // text the writer emits is a gate that agrees with itself and nothing else.
  const outputs = [
    { path: distJs, text: js, optional: true },
    { path: distCss, text: css, optional: true },
    { path: PY_ASSET, text: pythonAsset(js, css, hash) },
  ];

  const kb = (s) => (Buffer.byteLength(s, 'utf8') / 1024).toFixed(1) + ' kB';
  process.stdout.write('mtrack viewer build\n');
  process.stdout.write('  js   ' + kb(js) + '\n');
  process.stdout.write('  css  ' + kb(css) + '\n');
  // The line four callers scrape, matched as `^\s*hash <16 hex>$`. Printed in
  // every mode, and before the freshness comparison, so a failing `--check`
  // still says what the source builds to.
  process.stdout.write('  hash ' + hash + '\n');

  if (HASH_ONLY) {
    // Deliberately no comparison. Reaching here at all means the source built,
    // which is exactly what this mode's exit code promises.
    process.stdout.write('  (--hash: nothing written, nothing compared)\n');
    return;
  }

  if (CHECK_ONLY) {
    const problems = outputState(outputs);
    if (problems.length > 0) {
      const details = problems
        .map(({ kind, path }) => '    ' + kind + ' ' + rel(path))
        .join('\n');
      throw new Error(
        'generated outputs are stale or missing:\n' + details +
        '\n  Run node viewer/build.mjs to update them.'
      );
    }
    process.stdout.write('  generated outputs are current (--check: nothing written)\n');
    return;
  }

  mkdirSync(DIST, { recursive: true });
  for (const output of outputs) writeFileSync(output.path, output.text);
  process.stdout.write('  wrote ' + rel(distJs) + ', ' + rel(distCss) + ', ' +
    rel(PY_ASSET) + '\n');
}

try {
  main();
} catch (err) {
  process.stderr.write('build failed: ' + (err && err.message ? err.message : err) + '\n');
  process.exit(1);
}

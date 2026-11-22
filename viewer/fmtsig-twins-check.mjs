#!/usr/bin/env node
// Compare significant-figure formatting in both viewers. The kymograph viewer
// bundles a classic script. The tracking viewer bundles ES modules.
//
// Check identical outputs on a shared corpus, require the corpus to distinguish
// deliberate mutations, and compare normalized function structure. Evaluate
// the actual isNum helper because it supplies the tracking viewer's finite check.
//
// Usage: node viewer/fmtsig-twins-check.mjs
// Exit status: 0 for agreement, 1 for a failed check, 2 for missing source.

import { readFileSync } from 'node:fs';
import { dirname, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

const TWINS = [
  { name: 'viewer', file: resolve(REPO, 'viewer', 'src', 'util.js') },
  { name: 'kymograph', file: resolve(REPO, 'kymograph-viewer', 'src', 'app.js') },
];
const ISNUM_FILE = resolve(REPO, 'viewer', 'src', 'util.js');

const failures = [];
let checks = 0;

function check(condition, message) {
  checks++;
  if (!condition) failures.push(message);
}

function fail(message) {
  process.stderr.write(`fmtSig twins: ${message}\n`);
  process.exit(2);
}

/* ── extraction ──────────────────────────────────────────────────────── */

/**
 * Pull one `function <name>(...) { ... }` out of a source file.
 *
 * THE ANCHOR IS THE DECLARATION `function <name>(`, AND NOTHING ELSE. No line
 * numbers, no surrounding context, no position in the file. That is deliberate:
 * `kymograph-viewer/src/app.js` is a five-thousand-line file under active
 * editing, and a gate anchored to a line number would go red the first time
 * somebody inserted a paragraph above the twin — a false red that costs two
 * people an argument about whose change broke it. Move the function anywhere in
 * either file and this still finds it. Rename it and this exits 2, saying so.
 *
 * Brace-matched rather than regex-terminated, and string- and comment-aware,
 * because a `'{'` inside a string literal would otherwise end the function
 * early and hand back something that still parses.
 *
 * Every failure here is exit 2, not a failed check. A gate that cannot find
 * what it is comparing has not found them equal; it has found nothing, and
 * saying so is the only honest report.
 */
function extractFunction(source, name, where) {
  const signature = new RegExp(`(?:^|\\n)\\s*(?:export\\s+)?function\\s+${name}\\s*\\(`, 'gu');
  const matches = [...source.matchAll(signature)];
  if (matches.length === 0) {
    fail(
      `${where} no longer declares "function ${name}(" — nothing was compared. ` +
      `That declaration is this gate's only anchor; if the function was ` +
      `deliberately renamed or converted to a const/arrow form, update the ` +
      `anchor in viewer/fmtsig-twins-check.mjs in the same change.`,
    );
  }
  if (matches.length > 1) {
    // Silently taking the first would compare one definition while the file
    // ships another. Under concurrent editing that is exactly how a gate comes
    // to report on code nobody runs.
    const lines = matches.map(match => source.slice(0, match.index).split('\n').length);
    fail(
      `${where} declares "function ${name}(" ${matches.length} times (lines ${lines.join(', ')}) — ` +
      'this gate cannot tell which one ships, so it compared neither',
    );
  }
  const found = matches[0];
  const start = found.index + found[0].indexOf('function');
  let index = source.indexOf('{', found.index + found[0].length - 1);
  if (index < 0) fail(`${where}: could not find the body of ${name}`);

  let depth = 0;
  let inString = null;
  let inComment = null;
  for (; index < source.length; index++) {
    const character = source[index];
    const next = source[index + 1];
    if (inComment === 'line') {
      if (character === '\n') inComment = null;
      continue;
    }
    if (inComment === 'block') {
      if (character === '*' && next === '/') { inComment = null; index++; }
      continue;
    }
    if (inString) {
      if (character === '\\') { index++; continue; }
      if (character === inString) inString = null;
      continue;
    }
    if (character === '/' && next === '/') { inComment = 'line'; index++; continue; }
    if (character === '/' && next === '*') { inComment = 'block'; index++; continue; }
    if (character === "'" || character === '"' || character === '`') { inString = character; continue; }
    if (character === '{') depth++;
    else if (character === '}') {
      depth--;
      if (depth === 0) return source.slice(start, index + 1);
    }
  }
  fail(`${where}: the body of ${name} is unbalanced, so it could not be read`);
  return '';
}

const sources = TWINS.map(twin => {
  let text;
  try {
    text = readFileSync(twin.file, 'utf8');
  } catch (error) {
    fail(`could not read ${relative(REPO, twin.file)}: ${error.message}`);
  }
  return { ...twin, source: extractFunction(text, 'fmtSig', relative(REPO, twin.file)) };
});

// `isNum` is the reason one twin's guard is equivalent to the other's, so the
// real one is used. Re-implementing it here would make this file agree with
// itself rather than with the viewer.
const isNumSource = extractFunction(readFileSync(ISNUM_FILE, 'utf8'), 'isNum', relative(REPO, ISNUM_FILE));

/**
 * Turn extracted source into something callable.
 *
 * `new Function` rather than a temporary module: nothing here is loaded from an
 * untrusted place — both inputs are files in this repository that the build
 * already executes — and it keeps the twin under test isolated from every other
 * binding in its own file, so an accidental reliance on a module-scope helper
 * shows up as a ReferenceError here rather than as silent agreement.
 */
function compile(twin) {
  const body = twin.source.replace(/^\s*export\s+/u, '');
  try {
    return new Function(`"use strict";\n${isNumSource}\n${body}\nreturn fmtSig;`)();
  } catch (error) {
    fail(`the ${twin.name} twin does not compile on its own: ${error.message}`);
    return null;
  }
}

const viewerFmtSig = compile(sources[0]);
const kymographFmtSig = compile(sources[1]);

/* ── the corpus ──────────────────────────────────────────────────────── */

/** A seeded generator, so a failure here is a failure everyone can reproduce. */
function mulberry32(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** The next representable double above or below `value`. JavaScript has no
 *  `Math.nextafter`, and a threshold check has to be probed at the step, not
 *  near it: `>=` against `>` differs on exactly one value. */
function step(value, direction) {
  const buffer = new DataView(new ArrayBuffer(8));
  buffer.setFloat64(0, value);
  const bits = buffer.getBigInt64(0);
  buffer.setBigInt64(0, value > 0 === direction > 0 ? bits + 1n : bits - 1n);
  return buffer.getFloat64(0);
}

function buildCorpus() {
  const values = [];

  // The branch boundaries, from both sides and to the last representable step.
  // `1e-3` and `1e6` are where the function switches to exponential notation,
  // and an off-by-one there is invisible anywhere else.
  for (const edge of [1e-3, 1e6, 1, 0.1, 10, 1e5, 1e-2]) {
    values.push(edge, -edge, step(edge, -1), step(edge, 1));
  }
  values.push(0, -0, 999999.9999, 999999.99999, 0.0009999999, 0.001000001);

  // Every decade the function can format, and the ones just outside it, because
  // `Math.floor(Math.log10(x))` is the digit count and decade edges are where
  // floating-point `log10` is least trustworthy.
  for (let exponent = -12; exponent <= 12; exponent++) {
    const decade = 10 ** exponent;
    values.push(decade, -decade, decade * 1.5, decade * 9.999, decade * 1.0000001);
  }

  // Values that exercise the six-decimal cap and the trailing-zero behaviour.
  values.push(1.5, 1.50, 0.001234567, 0.0012345, 1.005, 2.675, 1234.5678, 0.1 + 0.2);

  // The ends of the double range, including subnormals. `Math.log10` of a
  // subnormal is around -323, so the digit arithmetic runs far outside the
  // range any real measurement reaches — which is exactly where a rewritten
  // rule is most likely to differ and least likely to be tried by hand.
  values.push(
    Number.MIN_VALUE, -Number.MIN_VALUE, 1e-323, 5e-324,
    Number.MAX_VALUE, -Number.MAX_VALUE, Number.EPSILON,
    Number.MAX_SAFE_INTEGER, Number.MIN_SAFE_INTEGER,
  );

  // Anything that is not a finite number takes the guard, which is the one
  // place the two twins are spelled differently.
  const nonNumbers = [
    NaN, Infinity, -Infinity, undefined, null, '', '0', '3.5', '1e6', ' 1 ',
    true, false, {}, [], [3], () => 3, 3n, new Date(0), /x/u,
  ];

  // Numeric wrappers deserve their own mention: `typeof new Number(3)` is
  // 'object', so both guards must reject it, and a guard rewritten as a
  // coercion (`isFinite`, `!isNaN`) would accept it. Held in a separate list
  // because it is the specific weakening this catches.
  const wrappers = [new Number(3), new String('3'), new Boolean(true)];

  const random = mulberry32(0x5eed);
  for (let exponent = -9; exponent <= 9; exponent++) {
    for (let index = 0; index < 400; index++) {
      const mantissa = 1 + random() * 9;
      values.push(mantissa * 10 ** exponent, -mantissa * 10 ** exponent);
    }
  }

  const inputs = [];
  // `sig` is a parameter, and a rule change can hide in its arithmetic just as
  // easily as in the thresholds. `undefined` exercises the shared default.
  for (const sig of [undefined, 1, 2, 3, 4, 5, 6, 7, 0]) {
    for (const value of values) inputs.push({ value, sig });
    for (const value of nonNumbers) inputs.push({ value, sig });
    for (const value of wrappers) inputs.push({ value, sig });
  }
  return inputs;
}

const CORPUS = buildCorpus();

/** Compare two implementations over the corpus; return the first differences. */
function disagreements(left, right, limit = 5) {
  const found = [];
  for (const { value, sig } of CORPUS) {
    let a;
    let b;
    try { a = sig === undefined ? left(value) : left(value, sig); } catch (error) { a = `threw ${error.name}`; }
    try { b = sig === undefined ? right(value) : right(value, sig); } catch (error) { b = `threw ${error.name}`; }
    if (a !== b) {
      found.push(`fmtSig(${describe(value)}${sig === undefined ? '' : ', ' + sig}) → ${JSON.stringify(a)} vs ${JSON.stringify(b)}`);
      if (found.length >= limit) break;
    }
  }
  return found;
}

function describe(value) {
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'function') return '() => 3';
  if (typeof value === 'object' && value !== null) {
    if (Array.isArray(value)) return JSON.stringify(value);
    if (value instanceof Date) return 'new Date(0)';
    if (value instanceof RegExp) return String(value);
    return `new ${value.constructor.name}(${String(value.valueOf())})`;
  }
  if (Object.is(value, -0)) return '-0';
  return String(value);
}

/* ── 1. behaviour ────────────────────────────────────────────────────── */

{
  const differences = disagreements(viewerFmtSig, kymographFmtSig);
  check(differences.length === 0,
    'the two fmtSig implementations disagree — viewer/src/util.js against ' +
    'kymograph-viewer/src/app.js:\n    ' + differences.join('\n    ') +
    '\n    (first ' + differences.length + ' of the corpus; the two viewers would ' +
    'print the same measurement differently)');
}

/* ── 2. corpus adequacy ──────────────────────────────────────────────── */

/**
 * A mutation the corpus has to be able to see.
 *
 * Each entry rewrites the *kymograph* twin's source and asserts the corpus then
 * separates it from the viewer twin. If a mutation survives, the corpus is
 * blind in that direction and the check above was worth less than it looked —
 * which is reported here rather than discovered the next time somebody edits
 * one of the twins for real.
 *
 * `from` is asserted to be present before the replacement, so a rename that
 * makes a mutation inapplicable fails loudly instead of quietly turning that
 * row of this table into a no-op.
 */
const MUTATIONS = [
  { what: 'the lower exponential threshold', from: '1e-3', to: '1e-4' },
  { what: 'the upper exponential threshold', from: '1e6', to: '1e7' },
  { what: 'the exponential digit count', from: 'toExponential(sig - 1)', to: 'toExponential(sig)' },
  { what: 'the fixed digit count', from: 'sig - 1 - Math.floor', to: 'sig - Math.floor' },
  { what: 'the six-decimal cap', from: 'Math.min(digits, 6)', to: 'digits' },
  { what: 'the zero special case', from: "if (value === 0) return '0';", to: '' },
  { what: 'the digit rounding direction', from: 'Math.floor(Math.log10', to: 'Math.round(Math.log10' },
  { what: 'the negative-value handling', from: 'Math.abs(value)', to: 'value' },
  { what: 'the non-negative digit floor', from: 'Math.max(0,', to: 'Math.max(-1,' },
  // The guard, weakened three ways. `isFinite` and `!isNaN` coerce, so each
  // accepts a numeric string and a Number wrapper that both twins must reject.
  { what: 'the finiteness guard, coerced', from: '!Number.isFinite(value)', to: '!isFinite(value)' },
  { what: 'the finiteness guard, NaN-only', from: '!Number.isFinite(value)', to: 'Number.isNaN(value)' },
  { what: 'the finiteness guard, type-only', from: '!Number.isFinite(value)', to: "typeof value !== 'number'" },
];

for (const mutation of MUTATIONS) {
  const source = sources[1].source;
  checks++;
  if (!source.includes(mutation.from)) {
    failures.push(
      'the corpus self-test cannot apply its "' + mutation.what + '" mutation: ' +
      JSON.stringify(mutation.from) + ' is no longer in the kymograph twin. ' +
      'Update this mutation to match the current source — leaving it inapplicable ' +
      'turns a row of the adequacy table into a no-op that always passes.',
    );
    continue;
  }
  let mutated;
  try {
    mutated = new Function(
      `"use strict";\n${isNumSource}\n${source.replace(mutation.from, mutation.to)}\nreturn fmtSig;`,
    )();
  } catch (error) {
    failures.push('mutating ' + mutation.what + ' produced source that will not compile: ' + error.message);
    continue;
  }
  const caught = disagreements(viewerFmtSig, mutated, 1);
  if (caught.length === 0) {
    failures.push(
      'the corpus cannot detect a change to ' + mutation.what + ' (' +
      JSON.stringify(mutation.from) + ' → ' + JSON.stringify(mutation.to) +
      ') — every value it tries formats identically either way, so the behavioural ' +
      'check above would not notice that edit in either twin',
    );
  }
}

/* ── 3. shape ────────────────────────────────────────────────────────── */

/**
 * Reduce a twin to the form the two are supposed to share.
 *
 * Removed: comments, whitespace, and the names of parameters and locals, since
 * those already differ on purpose. Canonicalised: the two spellings of the
 * finiteness guard, which are equivalent only because of how `isNum` is
 * defined — a fact this file checks separately by compiling the real one.
 *
 * What survives is the branch structure, the thresholds, the digit arithmetic
 * and the method calls. If that differs, one twin has been edited and the other
 * has not.
 */
function skeleton(source) {
  const KEPT = new Set([
    'function', 'return', 'const', 'let', 'var', 'if', 'else', 'typeof',
    'Math', 'Number', 'String', 'Boolean', 'Infinity', 'NaN', 'undefined',
    'null', 'true', 'false', 'fmtSig',
  ]);
  // Both guards mean "this is not a finite number". Canonicalised to one token
  // so the rest of the skeleton can be compared literally.
  const canonical = source
    .replace(/!isNum\s*\(\s*(\w+)\s*\)/gu, '!__finite__($1)')
    .replace(/!Number\s*\.\s*isFinite\s*\(\s*(\w+)\s*\)/gu, '!__finite__($1)');

  const tokens = [];
  const names = new Map();
  let index = 0;
  let previous = '';
  while (index < canonical.length) {
    const rest = canonical.slice(index);
    const whitespace = /^\s+/u.exec(rest);
    if (whitespace) { index += whitespace[0].length; continue; }
    const lineComment = /^\/\/[^\n]*/u.exec(rest);
    if (lineComment) { index += lineComment[0].length; continue; }
    const blockComment = /^\/\*[\s\S]*?\*\//u.exec(rest);
    if (blockComment) { index += blockComment[0].length; continue; }
    const string = /^(['"`])(?:\\.|(?!\1)[\s\S])*\1/u.exec(rest);
    if (string) { tokens.push(string[0].replace(/^"|"$/gu, "'")); index += string[0].length; previous = 'string'; continue; }
    const number = /^(?:\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)/u.exec(rest);
    if (number) {
      // 1e6 and 1000000 are the same threshold; compare the value, not how it
      // was typed, so a reformat is not reported as a divergence.
      tokens.push(`#${Number(number[0])}`);
      index += number[0].length;
      previous = 'number';
      continue;
    }
    const identifier = /^[A-Za-z_$][\w$]*/u.exec(rest);
    if (identifier) {
      const word = identifier[0];
      // A property name is part of the API being called, not a local name, so
      // it is never renamed: `.toFixed` differing from `.toExponential` is a
      // real difference.
      if (previous === '.' || KEPT.has(word) || word === '__finite__') tokens.push(word);
      else {
        if (!names.has(word)) names.set(word, `_${names.size}`);
        tokens.push(names.get(word));
      }
      index += word.length;
      previous = 'identifier';
      continue;
    }
    const punctuation = /^(?:===|!==|==|!=|<=|>=|&&|\|\||\?\?|=>|\*\*|.)/u.exec(rest);
    tokens.push(punctuation[0]);
    index += punctuation[0].length;
    previous = punctuation[0];
  }
  return tokens.join(' ');
}

{
  const shapes = sources.map(twin => ({ name: twin.name, shape: skeleton(twin.source) }));
  const same = shapes[0].shape === shapes[1].shape;
  let detail = '';
  if (!same) {
    const a = shapes[0].shape.split(' ');
    const b = shapes[1].shape.split(' ');
    let at = 0;
    while (at < a.length && at < b.length && a[at] === b[at]) at++;
    detail = '\n    first difference at token ' + at + ':' +
      '\n      viewer:    …' + a.slice(Math.max(0, at - 6), at + 8).join(' ') +
      '\n      kymograph: …' + b.slice(Math.max(0, at - 6), at + 8).join(' ');
  }
  check(same,
    'the two fmtSig implementations no longer have the same shape. They may ' +
    'still agree on every value this corpus tries, but one of them has been ' +
    'edited and the other has not, and the next edit will not be so lucky. ' +
    'Mirror the change into the other twin. If the divergence really is ' +
    'deliberate and behaviour-preserving, extend the normalisation in ' +
    'viewer/fmtsig-twins-check.mjs and say there why.' + detail);
}

/* ── the twins are not the only copies ───────────────────────────────── */

// `python/src/mtrack/_viewer_assets.py` and `_kymograph_assets.py` carry
// generated copies of both bundles, and those are already pinned: the release
// workflow rebuilds them and runs `git diff --exit-code` over each. Checking
// them here would duplicate that and would report a stale checkout as a twin
// divergence, which is a different problem wearing this file's error message.
// They are named rather than silently omitted so the next reader knows the
// question was asked.

if (failures.length) {
  process.stderr.write(`FAIL fmtSig twins — ${failures.length} of ${checks} checks failed\n`);
  for (const failure of failures) process.stderr.write('  ' + failure + '\n');
  process.exit(1);
}
process.stdout.write(
  `PASS fmtSig twins — ${checks} checks over ${CORPUS.length} inputs: ` +
  'viewer/src/util.js and kymograph-viewer/src/app.js round every value ' +
  `identically, ${MUTATIONS.length} mutations of the rule are all detectable, ` +
  'and the two share one normalised shape. Agreement is the expected result — ' +
  'this gate exists to catch future drift, not a present bug\n',
);

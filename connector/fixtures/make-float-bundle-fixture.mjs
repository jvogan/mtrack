#!/usr/bin/env node
/**
 * Regenerate `float-bundle.v1.json` — the bundle fixture that carries float
 * spelling.
 *
 * `minimal-bundle.v1.json` is built by round-tripping the result through
 * `JSON.stringify`, so every `2.0` in it reads `2`. That is not a cosmetic
 * difference. mtrack's content identity is defined over Python's `repr` of each
 * number, so `2.0` and `2` hash differently, and the viewer recomputes that
 * identity from the JSON it is handed before it will render anything. A fixture
 * with no float tokens is therefore the one bundle in existence that cannot
 * detect a serializer which drops them — and for a while nothing else could
 * either, while twenty-odd assertion groups passed over the top of it.
 *
 * This one keeps them. Its `result` is the text of `minimal-result.v1.json`
 * verbatim, spliced in rather than parsed and re-emitted, with only a
 * `result_id` inserted — 76 `X.0` tokens preserved exactly as written. The
 * movie is lifted from `minimal-bundle.v1.json`, which was drawn from these same
 * detections and is not covered by the identity anyway.
 *
 * Deterministic: same inputs, same bytes out. `--check` therefore compares
 * against the committed bytes rather than run-to-run — a generator that drifts
 * away from what shipped agrees with itself perfectly, and only the committed
 * file disagrees with it.
 *
 *   node connector/fixtures/make-float-bundle-fixture.mjs
 *   node connector/fixtures/make-float-bundle-fixture.mjs --check
 */

import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { build } from 'esbuild';

const here = dirname(fileURLToPath(import.meta.url));
const connectorRoot = dirname(here);
const resultPath = join(here, 'minimal-result.v1.json');
const moviePath = join(here, 'minimal-bundle.v1.json');
const outPath = join(here, 'float-bundle.v1.json');

const unknownFlags = process.argv.slice(2).filter(argument => argument !== '--check');
if (unknownFlags.length > 0) {
  process.stderr.write(
    `make-float-bundle-fixture: unknown option ${unknownFlags[0]}\n`
    + '  usage: node connector/fixtures/make-float-bundle-fixture.mjs [--check]\n',
  );
  process.exit(2);
}
const checkOnly = process.argv.includes('--check');

// The identity has exactly one definition and it lives in the connector. A
// second implementation here could disagree with it and the fixture would then
// pin the wrong number, which is the failure mode this fixture exists to catch.
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-float-fixture-'));
let document;
try {
  await build({
    entryPoints: { document: join(connectorRoot, 'src', 'document.ts') },
    outdir: scratch,
    bundle: true,
    platform: 'node',
    format: 'esm',
    target: 'node22',
    logLevel: 'silent',
  });
  document = await import(pathToFileURL(join(scratch, 'document.js')));
} finally {
  // The module is loaded; the file on disk is no longer needed.
  process.on('exit', () => rmSync(scratch, { recursive: true, force: true }));
}

const resultText = readFileSync(resultPath, 'utf8').trimEnd();
const resultId = document.readMtrackDocument(resultPath, 'minimal result').computedResultId;

// `result_id` is excluded from the identity, so inserting it cannot change the
// value being inserted. Spliced after `generated_at` to match where the Python
// writer puts it.
const declared = resultText.replace(
  /^([ \t]*)("generated_at"\s*:\s*"[^"]+",\n)/mu,
  `$1$2$1"result_id": ${JSON.stringify(resultId)},\n`,
);
if (declared === resultText) {
  throw new Error('Could not find a "generated_at" line to insert "result_id" after.');
}

const movie = JSON.parse(readFileSync(moviePath, 'utf8')).movie;
if (!movie || typeof movie !== 'object') {
  throw new Error(`${moviePath} has no movie object to reuse.`);
}

// Assembled as text, not as an object: passing through JSON.stringify is
// precisely the thing this fixture must not do.
const indented = declared.split('\n').map(line => (line ? `  ${line}` : line)).join('\n');
const text = `{
  "schema": "mtrack.viewer.v1",
  "result": ${indented.trimStart()},
  "movie": ${JSON.stringify(movie, null, 2).split('\n').map((line, index) => (index === 0 ? line : `  ${line}`)).join('\n')}
}
`;

// Both modes read back a freshly generated fixture. `--check` also compares its bytes with
// the committed file.
const verifyPath = join(scratch, 'float-bundle.v1.json');
writeFileSync(verifyPath, text);
const parsed = document.readMtrackDocument(verifyPath, 'float bundle');
if (parsed.computedResultId !== resultId) {
  throw new Error(`Wrote a bundle whose identity is ${parsed.computedResultId}, not ${resultId}.`);
}
const floatTokens = (text.match(/(?<![\w.])-?\d+\.0(?![0-9])/gu) ?? []).length;
if (floatTokens === 0) {
  throw new Error('The fixture carries no X.0 tokens, so it cannot detect a serializer that drops them.');
}

if (checkOnly) {
  const committed = readFileSync(outPath, 'utf8');
  if (committed === text) {
    process.stdout.write(`ok  ${outPath} is what this generator produces\n`);
    process.stdout.write(`  X.0 tokens preserved: ${floatTokens}\n`);
    process.exit(0);
  }
  const committedTokens = (committed.match(/(?<![\w.])-?\d+\.0(?![0-9])/gu) ?? []).length;
  process.stderr.write(
    `FAIL ${outPath} is not what this generator produces.\n`
    + `  committed: ${committed.length} chars, ${committedTokens} X.0 tokens\n`
    + `  generated: ${text.length} chars, ${floatTokens} X.0 tokens\n`
    + '  Regenerate it: node connector/fixtures/make-float-bundle-fixture.mjs\n'
    + '  This is the only fixture carrying float spelling. Stale, it keeps passing\n'
    + '  while it has stopped guarding the serializer that drops those tokens.\n',
  );
  process.exit(1);
}

writeFileSync(outPath, text);
process.stdout.write(`Wrote ${outPath}\n`);
process.stdout.write(`  result_id: ${resultId}\n`);
process.stdout.write(`  X.0 tokens preserved: ${floatTokens}\n`);

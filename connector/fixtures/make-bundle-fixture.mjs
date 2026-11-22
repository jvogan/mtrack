#!/usr/bin/env node
/**
 * Regenerate `minimal-bundle.v1.json` from `minimal-result.v1.json`.
 *
 * The bundle fixture exists so the connector's transport can be tested against a
 * real `mtrack.viewer.v1` document: a genuine PNG sprite sheet, laid out by the
 * row-major rule in `docs/CONTRACT.md` §2, with a blob drawn at every detection
 * in the result. It is a synthetic 8-frame toy, not sample data — the numbers in
 * the result it wraps are illustrative and internally consistent, nothing more.
 *
 * `--check` compares the generated bundle with the committed fixture bytes.
 *
 * A trap worth naming, because the sister generator does the opposite and both
 * are right. `make-float-bundle-fixture.mjs` splices the result *text* verbatim,
 * so its content keeps its `X.0` spelling and its identity is the one
 * `minimal-result.v1.json` computes to: sha256:48ea35d2…. This generator builds
 * an object and emits it through `JSON.stringify`, which re-spells every `2.0`
 * as `2` — different bytes, different content identity, sha256:f7c04db5…. The
 * `result_id` written here must be the identity of what *this* file emits, so it
 * is computed from the emitted content rather than from the input. Copying the
 * float generator's line would declare an identity the bundle does not have, and
 * `readMtrackDocument` would then reject the fixture as tampered.
 *
 *   node connector/fixtures/make-bundle-fixture.mjs
 *   node connector/fixtures/make-bundle-fixture.mjs --check
 */

import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { build } from 'esbuild';

const here = dirname(fileURLToPath(import.meta.url));
const connectorRoot = dirname(here);
const resultPath = join(here, 'minimal-result.v1.json');
const outPath = join(here, 'minimal-bundle.v1.json');

const unknownFlags = process.argv.slice(2).filter(argument => argument !== '--check');
if (unknownFlags.length > 0) {
  process.stderr.write(
    `make-bundle-fixture: unknown option ${unknownFlags[0]}\n`
    + '  usage: node connector/fixtures/make-bundle-fixture.mjs [--check]\n',
  );
  process.exit(2);
}
const checkOnly = process.argv.includes('--check');

// The identity has exactly one definition and it lives in the connector. A
// second implementation here could disagree with it, and the fixture would then
// pin a number the code under test does not compute.
const scratch = mkdtempSync(join(tmpdir(), 'mtrack-bundle-fixture-'));
process.on('exit', () => rmSync(scratch, { recursive: true, force: true }));
await build({
  entryPoints: { document: join(connectorRoot, 'src', 'document.ts') },
  outdir: scratch,
  bundle: true,
  platform: 'node',
  format: 'esm',
  target: 'node22',
  logLevel: 'silent',
});
const document = await import(pathToFileURL(join(scratch, 'document.js')));

const TILE = 32;
const COLS = 4;
const ROWS = 2;
const DISPLAY_SCALE = 0.5; // tile pixels per source pixel
const BACKGROUND = 28;

/** PNG CRC-32, implemented here so fixture bytes do not depend on Node's zlib. */
function crc32(data) {
  let value = 0xffffffff;
  for (const byte of data) {
    value ^= byte;
    for (let bit = 0; bit < 8; bit += 1) {
      value = (value >>> 1) ^ ((value & 1) === 0 ? 0 : 0xedb88320);
    }
  }
  return (value ^ 0xffffffff) >>> 0;
}

/** Adler-32 trailer required by the zlib wrapper around the DEFLATE stream. */
function adler32(data) {
  const modulus = 65_521;
  let first = 1;
  let second = 0;
  for (const byte of data) {
    first = (first + byte) % modulus;
    second = (second + first) % modulus;
  }
  return ((second << 16) | first) >>> 0;
}

/**
 * Canonical zlib stream made only of DEFLATE stored blocks (RFC 1950/1951).
 *
 * `deflateSync(..., { level: 9 })` delegates the bitstream to the zlib version
 * shipped with Node. Equal pixels can therefore produce different fixture
 * bytes across Node/platform releases. Stored blocks have one representation:
 * a fixed zlib header, byte-aligned chunks of at most 65,535 bytes, and the
 * Adler-32 trailer. The fixture is tiny, so trading compression for portable
 * committed evidence is deliberate.
 */
function encodeZlibStored(data) {
  const parts = [Buffer.from([0x78, 0x01])];
  let offset = 0;
  do {
    const length = Math.min(0xffff, data.length - offset);
    const final = offset + length === data.length;
    const header = Buffer.alloc(5);
    header[0] = final ? 0x01 : 0x00; // BFINAL, BTYPE=00, then byte padding
    header.writeUInt16LE(length, 1);
    header.writeUInt16LE((~length) & 0xffff, 3);
    parts.push(header, data.subarray(offset, offset + length));
    offset += length;
  } while (offset < data.length);
  const trailer = Buffer.alloc(4);
  trailer.writeUInt32BE(adler32(data), 0);
  parts.push(trailer);
  return Buffer.concat(parts);
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body) >>> 0, 0);
  return Buffer.concat([length, body, crc]);
}

/** Minimal 8-bit greyscale PNG encoder — enough for a sprite sheet, nothing more. */
function encodeGreyPng(width, height, pixels) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8; // bit depth
  header[9] = 0; // colour type: greyscale
  const raw = Buffer.alloc((width + 1) * height);
  for (let y = 0; y < height; y += 1) {
    raw[y * (width + 1)] = 0; // filter: none
    pixels.copy(raw, y * (width + 1) + 1, y * width, (y + 1) * width);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', encodeZlibStored(raw)),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

const result = JSON.parse(readFileSync(resultPath, 'utf8'));
const detections = result.detections ?? [];
const nFrames = result.source.n_frames;
if (nFrames !== COLS * ROWS) {
  throw new Error(`This generator assumes ${COLS * ROWS} frames; the result declares ${nFrames}.`);
}

const sheetWidth = TILE * COLS;
const sheetHeight = TILE * ROWS;
const pixels = Buffer.alloc(sheetWidth * sheetHeight, BACKGROUND);

// A faint deterministic texture, so the viewer has something to auto-contrast.
for (let y = 0; y < sheetHeight; y += 1) {
  for (let x = 0; x < sheetWidth; x += 1) {
    pixels[y * sheetWidth + x] = BACKGROUND + ((x * 7 + y * 13) % 5);
  }
}

for (const detection of detections) {
  const frame = detection.frame;
  const col = frame % COLS;
  const row = Math.floor(frame / COLS);
  const cx = col * TILE + detection.x_px * DISPLAY_SCALE;
  const cy = row * TILE + detection.y_px * DISPLAY_SCALE;
  const amplitude = Math.min(255 - BACKGROUND, Math.round((detection.intensity / 1400) * 210));
  const sigma = Math.max(0.9, (detection.sigma_px ?? 1.8) * DISPLAY_SCALE);
  const reach = Math.ceil(sigma * 3);
  for (let dy = -reach; dy <= reach; dy += 1) {
    for (let dx = -reach; dx <= reach; dx += 1) {
      const x = Math.round(cx) + dx;
      const y = Math.round(cy) + dy;
      // Never bleed across a tile boundary: each tile is its own frame.
      if (x < col * TILE || x >= (col + 1) * TILE) continue;
      if (y < row * TILE || y >= (row + 1) * TILE) continue;
      const value = amplitude * Math.exp(-(dx * dx + dy * dy) / (2 * sigma * sigma));
      const index = y * sheetWidth + x;
      pixels[index] = Math.min(255, pixels[index] + Math.round(value));
    }
  }
}

const png = encodeGreyPng(sheetWidth, sheetHeight, pixels);
const movie = {
  encoding: 'png',
  n_frames: nFrames,
  tile_w_px: TILE,
  tile_h_px: TILE,
  display_scale: DISPLAY_SCALE,
  cols: COLS,
  rows: ROWS,
  frames_per_sheet: COLS * ROWS,
  sheets: [`data:image/png;base64,${png.toString('base64')}`],
  contrast: { mode: 'percentile', lo: 20.0, hi: 1400.0, invert: false },
  bytes: png.byteLength,
};

const serialize = value => `${JSON.stringify(value, null, 2)}\n`;

// The identity of what this generator emits, which is not the identity of what
// it reads: `JSON.stringify` re-spells `2.0` as `2` on the way out. Measured on
// the emitted text through the connector's own reader, so there is no second
// opinion about what the number is.
const identityProbe = join(scratch, 'emitted-result.json');
writeFileSync(identityProbe, serialize(result));
const resultId = document.readMtrackDocument(identityProbe, 'emitted result').computedResultId;

// `result_id` is excluded from the identity, so inserting it cannot change the
// value being inserted. Placed after `generated_at` to match where the Python
// writer puts it.
const identified = Object.fromEntries(
  Object.entries(result).flatMap(([key, value]) => (
    key === 'generated_at'
      ? [[key, value], ['result_id', resultId]]
      : [[key, value]]
  )),
);
if (identified.result_id === undefined) {
  throw new Error('minimal-result.v1.json has no "generated_at" key to insert "result_id" after.');
}

const text = serialize({ schema: 'mtrack.viewer.v1', result: identified, movie });

if (checkOnly) {
  const committed = readFileSync(outPath, 'utf8');
  if (committed === text) {
    process.stdout.write(`ok  ${outPath} is what this generator produces\n`);
    process.exit(0);
  }
  process.stderr.write(
    `FAIL ${outPath} is not what this generator produces.\n`
    + `  committed: ${committed.length} chars\n`
    + `  generated: ${text.length} chars\n`
    + '  Regenerate it: node connector/fixtures/make-bundle-fixture.mjs\n'
    + '  A run-to-run comparison would not have caught this; only the committed bytes do.\n',
  );
  process.exit(1);
}

// Never ship a fixture that has not been read back by the code under test.
writeFileSync(outPath, text);
const parsed = document.readMtrackDocument(outPath, 'minimal bundle');
if (parsed.computedResultId !== resultId) {
  throw new Error(`Wrote a bundle whose identity is ${parsed.computedResultId}, not the ${resultId} it declares.`);
}

process.stdout.write(`Wrote ${outPath}\n`);
process.stdout.write(`  result_id: ${resultId}\n`);
process.stdout.write(`  sheet: ${sheetWidth}x${sheetHeight} PNG, ${png.byteLength} bytes\n`);
process.stdout.write(`  frames: ${nFrames}, tiles ${TILE}x${TILE}, display_scale ${DISPLAY_SCALE}\n`);

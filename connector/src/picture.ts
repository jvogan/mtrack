/**
 * The one rule for a picture in a reply (mt_regions, mt_kymograph,
 * mt_compare, mt_look): at most `MTRACK_LIMITS.maxPictureBytes` as it travels (base64).
 * A larger PNG is scaled down to fit, never below 800 px wide so its text stays
 * readable there; one that still does not fit goes by file name, which every
 * reply lists under Files.
 */

import { readFileSync, statSync } from 'node:fs';
import { crc32, deflateSync, inflateSync } from 'node:zlib';

import { MTRACK_LIMITS } from './limits.js';

/** A picture a reply attaches, as an MCP image item. */
export type AttachedPicture = { type: 'image'; data: string; mimeType: 'image/png' };

/** Narrowest a scaled picture may be: its text must stay readable at 800 px wide. */
export const PICTURE_MIN_SCALED_WIDTH = 800;

const SIGNATURE = Buffer.from('89504e470d0a1a0a', 'hex');

const base64Length = (bytes: number): number => Math.ceil(bytes / 3) * 4;

/** The picture at `path` as an image item under the rule, or null to send it by file name. */
export function attachedPicture(path: string | null | undefined): AttachedPicture | null {
  if (path === null || path === undefined || path === '') return null;
  let bytes: Buffer;
  try {
    // A picture this large is not decoded: past 8 MiB even a scaled copy is not worth the time.
    if (statSync(path).size > 8 * 1024 * 1024) return null;
    bytes = readFileSync(path);
  } catch {
    return null;
  }
  if (bytes.length === 0 || !bytes.subarray(0, 8).equals(SIGNATURE)) return null;
  const fitted = base64Length(bytes.length) <= MTRACK_LIMITS.maxPictureBytes ? bytes : scaledToFit(bytes);
  return fitted === null ? null : { type: 'image', data: fitted.toString('base64'), mimeType: 'image/png' };
}

type Raster = { width: number; height: number; channels: number; pixels: Uint8Array };

/** A smaller copy that fits the rule, at least 800 px wide; null when none does or the PNG is of a kind not read here. */
function scaledToFit(png: Buffer): Buffer | null {
  const raster = decode(png);
  if (raster === null) return null;
  const opaque = dropOpaqueAlpha(raster);
  const fits = (encoded: Buffer): boolean => base64Length(encoded.length) <= MTRACK_LIMITS.maxPictureBytes;
  const budget = Math.floor(MTRACK_LIMITS.maxPictureBytes / 4) * 3;
  // An opaque alpha channel dropped may be enough at full width.
  let size = png.length;
  if (opaque !== raster) {
    const full = encode(opaque);
    if (fits(full)) return full;
    size = full.length;
  }
  // Bytes go roughly with area: aim just under the budget, then aim again from what that gave.
  let width = opaque.width;
  for (let attempt = 0; attempt < 4 && width > PICTURE_MIN_SCALED_WIDTH; attempt += 1) {
    width = Math.max(PICTURE_MIN_SCALED_WIDTH, Math.min(width - 1, Math.floor(width * Math.sqrt(budget / size) * 0.95)));
    const encoded = encode(resize(opaque, width));
    if (fits(encoded)) return encoded;
    size = encoded.length;
  }
  return null;
}

/** 8-bit, non-interlaced grey, grey+alpha, RGB or RGBA; anything else is null. */
function decode(png: Buffer): Raster | null {
  let offset = 8;
  let width = 0; let height = 0; let channels = 0;
  const data: Buffer[] = [];
  while (offset + 8 <= png.length) {
    const length = png.readUInt32BE(offset);
    const type = png.toString('latin1', offset + 4, offset + 8);
    const body = png.subarray(offset + 8, offset + 8 + length);
    if (type === 'IHDR') {
      width = body.readUInt32BE(0); height = body.readUInt32BE(4);
      const depth = body[8]; const colour = body[9]; const interlace = body[12];
      channels = colour === 0 ? 1 : colour === 4 ? 2 : colour === 2 ? 3 : colour === 6 ? 4 : 0;
      if (depth !== 8 || interlace !== 0 || channels === 0) return null;
    } else if (type === 'IDAT') {
      data.push(body);
    } else if (type === 'IEND') {
      break;
    }
    offset += 12 + length;
  }
  if (width === 0 || height === 0 || width * height > 40_000_000) return null;
  let filtered: Buffer;
  try { filtered = inflateSync(Buffer.concat(data)); } catch { return null; }
  const stride = width * channels;
  if (filtered.length < height * (stride + 1)) return null;
  const pixels = new Uint8Array(height * stride);
  for (let y = 0; y < height; y += 1) {
    const filter = filtered[y * (stride + 1)];
    const row = y * stride;
    const source = y * (stride + 1) + 1;
    for (let x = 0; x < stride; x += 1) {
      const left = x >= channels ? pixels[row + x - channels]! : 0;
      const up = y > 0 ? pixels[row - stride + x]! : 0;
      const corner = y > 0 && x >= channels ? pixels[row - stride + x - channels]! : 0;
      const value = filtered[source + x]!;
      let predicted: number;
      if (filter === 0) predicted = 0;
      else if (filter === 1) predicted = left;
      else if (filter === 2) predicted = up;
      else if (filter === 3) predicted = (left + up) >> 1;
      else if (filter === 4) predicted = paeth(left, up, corner);
      else return null;
      pixels[row + x] = (value + predicted) & 0xff;
    }
  }
  return { width, height, channels, pixels };
}

function paeth(left: number, up: number, corner: number): number {
  const estimate = left + up - corner;
  const toLeft = Math.abs(estimate - left); const toUp = Math.abs(estimate - up); const toCorner = Math.abs(estimate - corner);
  return toLeft <= toUp && toLeft <= toCorner ? left : toUp <= toCorner ? up : corner;
}

/** RGBA or grey+alpha whose alpha is opaque everywhere loses the alpha channel. */
function dropOpaqueAlpha(raster: Raster): Raster {
  const { width, height, channels, pixels } = raster;
  if (channels !== 2 && channels !== 4) return raster;
  for (let index = channels - 1; index < pixels.length; index += channels) if (pixels[index] !== 255) return raster;
  const kept = channels - 1;
  const out = new Uint8Array(width * height * kept);
  for (let pixel = 0, from = 0, to = 0; pixel < width * height; pixel += 1, from += channels, to += kept) {
    for (let c = 0; c < kept; c += 1) out[to + c] = pixels[from + c]!;
  }
  return { width, height, channels: kept, pixels: out };
}

/** Area-average downscale to `width`, keeping the aspect ratio. */
function resize(raster: Raster, width: number): Raster {
  const { channels, pixels } = raster;
  const height = Math.max(1, Math.round(raster.height * width / raster.width));
  const sx = raster.width / width; const sy = raster.height / height;
  const out = new Uint8Array(width * height * channels);
  const sums = new Float64Array(channels);
  for (let y = 0; y < height; y += 1) {
    const y0 = Math.floor(y * sy); const y1 = Math.max(y0 + 1, Math.min(raster.height, Math.floor((y + 1) * sy)));
    for (let x = 0; x < width; x += 1) {
      const x0 = Math.floor(x * sx); const x1 = Math.max(x0 + 1, Math.min(raster.width, Math.floor((x + 1) * sx)));
      sums.fill(0);
      for (let yy = y0; yy < y1; yy += 1) {
        for (let xx = x0; xx < x1; xx += 1) {
          const at = (yy * raster.width + xx) * channels;
          for (let c = 0; c < channels; c += 1) sums[c] = sums[c]! + pixels[at + c]!;
        }
      }
      const count = (y1 - y0) * (x1 - x0);
      const to = (y * width + x) * channels;
      for (let c = 0; c < channels; c += 1) out[to + c] = Math.round(sums[c]! / count);
    }
  }
  return { width, height, channels, pixels: out };
}

function chunk(type: string, body: Buffer): Buffer {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(body.length, 0);
  head.write(type, 4, 'latin1');
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), body])) >>> 0, 0);
  return Buffer.concat([head, body, crc]);
}

/** PNG with the Paeth filter on every row, deflated at zlib's default level. */
function encode(raster: Raster): Buffer {
  const { width, height, channels, pixels } = raster;
  const stride = width * channels;
  const filtered = Buffer.alloc(height * (stride + 1));
  for (let y = 0; y < height; y += 1) {
    const row = y * stride; const target = y * (stride + 1);
    filtered[target] = 4;
    for (let x = 0; x < stride; x += 1) {
      const left = x >= channels ? pixels[row + x - channels]! : 0;
      const up = y > 0 ? pixels[row - stride + x]! : 0;
      const corner = y > 0 && x >= channels ? pixels[row - stride + x - channels]! : 0;
      filtered[target + 1 + x] = (pixels[row + x]! - paeth(left, up, corner)) & 0xff;
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4);
  header[8] = 8; header[9] = channels === 1 ? 0 : channels === 2 ? 4 : channels === 3 ? 2 : 6;
  return Buffer.concat([SIGNATURE, chunk('IHDR', header), chunk('IDAT', deflateSync(filtered)), chunk('IEND', Buffer.alloc(0))]);
}

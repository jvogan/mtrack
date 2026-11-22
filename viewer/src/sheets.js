// Sprite-sheet decoding. Sheets arrive as data URLs; we convert them to Blobs
// and decode with createImageBitmap so no `img-src data:` CSP allowance and no
// network request of any kind is needed. Decoding happens once, up front.

import { ViewerError } from './util.js';

function dataUrlBytes(dataUrl, index, expectedMime) {
  const comma = dataUrl.indexOf(',');
  if (comma < 0 || !dataUrl.startsWith('data:')) {
    throw new ViewerError('Sheet ' + index + ' is not a data URL.');
  }
  const header = dataUrl.slice(5, comma);
  const isB64 = /;base64$/i.test(header);
  const mime = header.replace(/;base64$/i, '') || 'image/jpeg';
  if (mime !== expectedMime) {
    throw new ViewerError(
      'Sheet ' + index + ' declares media type "' + mime + '"; expected "' +
      expectedMime + '" from movie.encoding.'
    );
  }
  const payload = dataUrl.slice(comma + 1);
  if (!isB64) {
    throw new ViewerError('Sheet ' + index + ' is not base64-encoded.');
  }
  let bin;
  try {
    bin = atob(payload);
  } catch (err) {
    throw new ViewerError('Sheet ' + index + ' contains invalid base64 data.');
  }
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i) & 0xff;
  return { bytes, mime };
}

function u16be(bytes, at) {
  return (bytes[at] << 8) | bytes[at + 1];
}

function u24le(bytes, at) {
  return bytes[at] | (bytes[at + 1] << 8) | (bytes[at + 2] << 16);
}

/** Dimensions from image headers, before a browser decoder allocates pixels. */
function encodedDimensions(bytes, mime) {
  if (mime === 'image/png') {
    if (bytes.length < 24 ||
        bytes[0] !== 0x89 || bytes[1] !== 0x50 || bytes[2] !== 0x4e || bytes[3] !== 0x47) {
      return null;
    }
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    return { width: view.getUint32(16), height: view.getUint32(20) };
  }

  if (mime === 'image/jpeg') {
    if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
    const sof = new Set([
      0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7,
      0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf,
    ]);
    let at = 2;
    while (at + 3 < bytes.length) {
      while (at < bytes.length && bytes[at] !== 0xff) at++;
      while (at < bytes.length && bytes[at] === 0xff) at++;
      if (at >= bytes.length) break;
      const marker = bytes[at++];
      if (marker === 0xd8 || marker === 0xd9 || marker === 0x01 ||
          (marker >= 0xd0 && marker <= 0xd7)) continue;
      if (at + 1 >= bytes.length) break;
      const length = u16be(bytes, at);
      if (length < 2 || at + length > bytes.length) break;
      if (sof.has(marker) && length >= 7) {
        return { height: u16be(bytes, at + 3), width: u16be(bytes, at + 5) };
      }
      at += length;
    }
    return null;
  }

  if (mime === 'image/webp') {
    if (bytes.length < 30 ||
        String.fromCharCode(...bytes.slice(0, 4)) !== 'RIFF' ||
        String.fromCharCode(...bytes.slice(8, 12)) !== 'WEBP') return null;
    const kind = String.fromCharCode(...bytes.slice(12, 16));
    if (kind === 'VP8X') {
      return {
        width: u24le(bytes, 24) + 1,
        height: u24le(bytes, 27) + 1,
      };
    }
    if (kind === 'VP8L' && bytes[20] === 0x2f) {
      return {
        width: 1 + bytes[21] + ((bytes[22] & 0x3f) << 8),
        height: 1 + ((bytes[22] & 0xc0) >> 6) + (bytes[23] << 2) +
          ((bytes[24] & 0x0f) << 10),
      };
    }
    if (kind === 'VP8 ' && bytes.length >= 30 &&
        bytes[23] === 0x9d && bytes[24] === 0x01 && bytes[25] === 0x2a) {
      return {
        width: (bytes[26] | (bytes[27] << 8)) & 0x3fff,
        height: (bytes[28] | (bytes[29] << 8)) & 0x3fff,
      };
    }
  }
  return null;
}

/**
 * Decode every sheet to an ImageBitmap.
 * @param {object} movie parsed movie block from the model
 * @param {(done:number,total:number)=>void} onProgress
 * @param {()=>boolean} shouldContinue false once the owning stage is stale
 * @returns {Promise<ImageBitmap[]>}
 */
export async function decodeSheets(movie, onProgress, shouldContinue) {
  if (typeof createImageBitmap !== 'function') {
    throw new ViewerError(
      'This browser cannot decode the embedded movie (createImageBitmap is unavailable).',
      'Tracks and statistics will still render if you reload with the movie disabled.'
    );
  }
  const needed = Math.ceil(movie.nFrames / movie.perSheet);
  const expectedMime = {
    jpeg: 'image/jpeg',
    png: 'image/png',
    webp: 'image/webp',
  }[movie.encoding];
  if (!expectedMime) {
    throw new ViewerError('Unsupported embedded movie encoding "' + movie.encoding + '".');
  }
  const out = [];
  const cancelled = () => shouldContinue && shouldContinue() === false;
  try {
    for (let i = 0; i < needed; i++) {
      if (cancelled()) throw new ViewerError('Movie decoding was cancelled.');
      const encoded = dataUrlBytes(movie.sheets[i], i, expectedMime);
      const remaining = Math.min(movie.perSheet, movie.nFrames - i * movie.perSheet);
      const expectW = movie.cols * movie.tileW;
      const expectH = Math.ceil(remaining / movie.cols) * movie.tileH;
      const dimensions = encodedDimensions(encoded.bytes, encoded.mime);
      if (!dimensions || dimensions.width !== expectW || dimensions.height !== expectH) {
        throw new ViewerError(
          'Sprite sheet ' + i + ' header declares ' +
          (dimensions ? dimensions.width + '×' + dimensions.height + ' px' : 'no readable dimensions') +
          '; expected exactly ' + expectW + '×' + expectH + ' px from the tile grid.'
        );
      }
      const blob = new Blob([encoded.bytes], { type: encoded.mime });
      let bmp;
      try {
        bmp = await createImageBitmap(blob);
      } catch (err) {
        throw new ViewerError(
          'Sprite sheet ' + i + ' could not be decoded as an image.',
          String(err && err.message ? err.message : err)
        );
      }
      if (cancelled()) {
        if (bmp && typeof bmp.close === 'function') bmp.close();
        throw new ViewerError('Movie decoding was cancelled.');
      }
      if (bmp.width !== expectW || bmp.height !== expectH) {
        if (typeof bmp.close === 'function') bmp.close();
        throw new ViewerError(
          'Sprite sheet ' + i + ' is ' + bmp.width + '×' + bmp.height + ' px, which does not ' +
          'match the declared tile grid (' + movie.cols + '×' + movie.rows + ' tiles of ' +
          movie.tileW + '×' + movie.tileH + ' px).'
        );
      }
      out.push(bmp);
      if (onProgress) onProgress(i + 1, needed);
    }
  } catch (err) {
    // A multi-sheet decode is all-or-nothing. If sheet N is malformed or its
    // decoder fails, the ImageBitmaps for 0..N-1 are still large live GPU/CPU
    // allocations even though no stage will ever take ownership of them.
    for (const bmp of out) {
      if (bmp && typeof bmp.close === 'function') bmp.close();
    }
    throw err;
  }
  return out;
}

/** Total decoded pixel count, for the diagnostics chip. */
export function decodedPixels(bitmaps) {
  let px = 0;
  for (const b of bitmaps) px += b.width * b.height;
  return px;
}

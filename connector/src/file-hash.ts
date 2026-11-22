/**
 * SHA-256 of a file without holding the event loop.
 *
 * A label stack can be gigabytes and a detections table up to 1 GiB. Hashing
 * either with a synchronous read loop stopped every other request to this
 * process until the last byte, and neither a cancellation nor a timeout could
 * interrupt it. Here each 1 MiB block is read through the libuv thread pool, so
 * other requests run between blocks, and the loop stops at the next block once
 * the call is cancelled or its deadline passes.
 */

import { createHash } from 'node:crypto';
import { lstatSync, readdirSync } from 'node:fs';
import { open } from 'node:fs/promises';
import { basename, extname, join } from 'node:path';

import { describeBytes } from './limits.js';

const BLOCK_BYTES = 1024 * 1024;

export interface FileHashOptions {
  /** Names the file in a refusal, for example `labels_path`. */
  label: string;
  /** The tool call's cancellation signal. */
  signal?: AbortSignal;
  /** Epoch milliseconds after which hashing stops. */
  deadline?: number;
  /** Refuse a file that grows past this many bytes while it is read. */
  maxBytes?: number;
}

export async function sha256OfFile(
  path: string,
  { label, signal, deadline, maxBytes }: FileHashOptions,
): Promise<{ sha256: string; bytes: number }> {
  const digest = createHash('sha256');
  const handle = await open(path, 'r');
  let bytes = 0;
  try {
    const block = Buffer.allocUnsafe(BLOCK_BYTES);
    for (;;) {
      if (signal?.aborted) {
        throw new Error(`The call was cancelled while ${label} was being hashed (${describeBytes(bytes)} read).`);
      }
      if (deadline !== undefined && Date.now() > deadline) {
        throw new Error(
          `The call's time limit passed while ${label} was being hashed (${describeBytes(bytes)} read): ${path}. `
          + 'Check that the path names the intended file; if it does, raise timeout_s.',
        );
      }
      const { bytesRead } = await handle.read(block, 0, BLOCK_BYTES, null);
      if (bytesRead === 0) break;
      bytes += bytesRead;
      if (maxBytes !== undefined && bytes > maxBytes) {
        throw new Error(`${label} grew past the ${describeBytes(maxBytes)} limit while it was being hashed: ${path}. Wait until the file is complete, then call again.`);
      }
      digest.update(block.subarray(0, bytesRead));
    }
  } finally {
    await handle.close();
  }
  return { sha256: digest.digest('hex'), bytes };
}

/**
 * The plane and settings files of an Olympus .oif, in name order: each .tif and
 * .pty file in the folder named after the file plus `.files`, as mtrack reads
 * them. The folder must be a real folder and each file a regular file, not a link.
 */
export function oifCompanionFiles(path: string): string[] {
  const folder = `${path}.files`;
  const info = lstatSync(folder);
  if (info.isSymbolicLink() || !info.isDirectory()) throw new Error(`${basename(folder)} is a link or not a folder.`);
  // Python orders names by code point, which is the order of their UTF-8 bytes.
  const names = readdirSync(folder)
    .filter(name => /\.(?:tif|pty)$/u.test(name.toLowerCase()))
    .sort((left, right) => Buffer.compare(Buffer.from(left, 'utf8'), Buffer.from(right, 'utf8')));
  return names.map(name => {
    const file = join(folder, name);
    const entry = lstatSync(file);
    if (entry.isSymbolicLink() || !entry.isFile()) throw new Error(`${basename(folder)}/${name} is a link or not a regular file.`);
    return file;
  });
}

/**
 * The checksum mtrack records for a movie (mtrack.io.movie_sha256): the file's
 * SHA-256, except for an Olympus .oif, whose pixels are in its plane files. Its
 * checksum is the SHA-256 of one line per file, "<name> <SHA-256 of the file>"
 * and a newline: the .oif, then each companion file as "<name>.oif.files/<file>".
 */
export async function movieSha256(path: string, options: FileHashOptions): Promise<string> {
  const own = await sha256OfFile(path, options);
  if (extname(path).toLowerCase() !== '.oif') return own.sha256;
  const name = basename(path);
  const lines = [`${name} ${own.sha256}\n`];
  for (const file of oifCompanionFiles(path)) {
    lines.push(`${name}.files/${basename(file)} ${(await sha256OfFile(file, options)).sha256}\n`);
  }
  return createHash('sha256').update(lines.join(''), 'utf8').digest('hex');
}

/**
 * What else a movie's content depends on, for a stamp that tells whether the
 * movie changed: an .oif's companion files, by name, size and change times;
 * empty for any other movie. A folder that cannot be listed gives its own value.
 */
export function movieCompanionStamp(path: string): string {
  if (extname(path).toLowerCase() !== '.oif') return '';
  try {
    return oifCompanionFiles(path).map(file => {
      const stat = lstatSync(file, { bigint: true });
      return `${basename(file)} ${stat.ino} ${stat.size} ${stat.mtimeNs} ${stat.ctimeNs}`;
    }).join('\n');
  } catch {
    return 'unreadable';
  }
}

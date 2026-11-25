/**
 * The viewer-bundle registry: how imagery reaches the MCP App without ever
 * passing through a model's context.
 *
 * A `mtrack.viewer.v1` bundle for a 300-frame movie is tens of megabytes of
 * base64 JPEG. Inlining that into a tool result would be a category error — the
 * model does not need the pixels and cannot use them, and most hosts would
 * either truncate the result or spend the entire context window on it. So the
 * bundle stays here, in the connector process, keyed by the SHA-256 of its own
 * bytes. `mt_view` returns only a handle; the App then pulls the bytes with
 * repeated `mt_viewer_chunk` calls, which are declared app-visible only.
 *
 * Content addressing means re-viewing the same file is free and two callers
 * viewing the same file share one buffer.
 */

import { createHash } from 'node:crypto';
import { basename, dirname, extname, isAbsolute } from 'node:path';

import { serializeViewerBundle } from './document.js';
import { MTRACK_LIMITS, describeBytes } from './limits.js';

/**
 * Where a save derived from a bundle is allowed to write.
 *
 * This exists so that saving never takes a path from the page. The viewer runs
 * as untrusted browser content; if it could name its own destination, a save
 * tool would be an arbitrary-file-overwrite primitive wearing a curation
 * costume. Instead the destination is derived here, from the file the run
 * already read, and the page supplies only bytes.
 */
export type BundleTarget = {
  /** Absolute directory of the document this bundle was built from. */
  readonly dir: string;
  /** That document's base name with its final extension removed. */
  readonly stem: string;
  /** Exact source path, retained only for a bounded ambiguity explanation. */
  readonly sourcePath: string;
};

const MAX_CONFLICTING_SOURCE_SAMPLES = 8;

export type RetainedBundle = {
  readonly id: string;
  readonly sha256: string;
  readonly bytes: Buffer;
  readonly nChunks: number;
  readonly chunkBytes: number;
  lastUsedAt: number;
  /** Derived destination, or null when this bundle came from inline content. */
  target: BundleTarget | null;
  /**
   * Set when two different source files produced byte-identical bundles. The
   * destination is then genuinely unknowable and a save must refuse rather than
   * guess: picking either one writes a user's curation into a directory they
   * were not looking at.
   *
   * This latches deliberately and cannot be cleared by viewing one file again.
   * The handle is the hash of the bundle's own bytes, so re-viewing either file
   * returns this same handle; a "clear on next view" rule would let whichever
   * file was opened most recently silently redirect a save.
   */
  targetConflict: boolean;
  /**
   * A bounded first-seen sample of source files. It is deliberately capped:
   * source paths come from repeated tool calls, while the bundle bytes are
   * content-addressed, so an unbounded list lets one tiny bundle pin arbitrary
   * process memory. File paths, rather than directories, also distinguish two
   * conflicting source files in the same directory.
   */
  conflictingSources: string[];
  /** True once more distinct-looking source paths arrive than the sample holds. */
  conflictingSourcesTruncated: boolean;
};

/** Split an absolute document path into the directory and stem a save may use. */
function targetFor(sourcePath: string | undefined): BundleTarget | null {
  if (!sourcePath || !isAbsolute(sourcePath)) return null;
  const base = basename(sourcePath);
  const stem = base.slice(0, base.length - extname(base).length) || base;
  return { dir: dirname(sourcePath), stem, sourcePath };
}

function sameTarget(left: BundleTarget, right: BundleTarget): boolean {
  return left.dir === right.dir && left.stem === right.stem;
}

function rememberSource(bundle: RetainedBundle, sourcePath: string): void {
  if (bundle.conflictingSources.includes(sourcePath)) return;
  if (bundle.conflictingSources.length < MAX_CONFLICTING_SOURCE_SAMPLES) {
    bundle.conflictingSources.push(sourcePath);
  } else {
    bundle.conflictingSourcesTruncated = true;
  }
}

export type BundleChunk = {
  readonly index: number;
  readonly nChunks: number;
  /** Base64 of this chunk's source bytes. Chunks decode independently. */
  readonly data: string;
  readonly sourceBytes: number;
};

export class BundleRegistry {
  private readonly bundles = new Map<string, RetainedBundle>();

  private retainedBytes = 0;

  constructor(private readonly now: () => number = () => Date.now()) {}

  /**
   * Serialize a bundle, retain it, and return its handle.
   *
   * Serialization happens once, here, so the SHA-256 in the handle is the hash
   * of exactly the bytes the App will reassemble — the App can verify what it
   * received rather than trusting the transport.
   */
  store(bundle: unknown, sourcePath?: string): RetainedBundle {
    let serialized: string;
    try {
      // Not `JSON.stringify`: the App reassembles these bytes and the viewer
      // recomputes the result identity from them, and stringifying re-spells
      // `1.0` as `1`, which is a different identity. See
      // `serializeViewerBundle`, which also proves the identity survived.
      serialized = serializeViewerBundle(bundle);
    } catch (error) {
      // Room for the identity failure's own explanation, which names a concrete
      // connector defect and a next step. Truncating it to 200 characters cut
      // it off mid-sentence and left the caller with a bare pair of hashes.
      throw new Error(
        `The viewer bundle could not be prepared for the App: ${error instanceof Error ? error.message.slice(0, 800) : 'unknown error'}`,
      );
    }
    const bytes = Buffer.from(serialized, 'utf8');
    if (bytes.byteLength === 0) throw new Error('The viewer bundle serialized to zero bytes.');
    if (bytes.byteLength > MTRACK_LIMITS.maxRetainedBundleBytes) {
      throw new Error(
        `The viewer bundle is ${describeBytes(bytes.byteLength)}, over the ${describeBytes(MTRACK_LIMITS.maxRetainedBundleBytes)} the connector will retain. Reduce the bundle's byte budget when writing it, or raise MTRACK_MAX_RETAINED_BYTES.`,
      );
    }

    const sha256 = createHash('sha256').update(bytes).digest('hex');
    const target = targetFor(sourcePath);
    const existing = this.bundles.get(sha256);
    if (existing) {
      existing.lastUsedAt = this.now();
      // Content addressing means this same bundle may now be arriving from a
      // different file. Adopt a destination when there wasn't one, keep it when
      // it agrees, and mark the collision when it does not.
      if (target) {
        if (!existing.target) existing.target = target;
        else if (!sameTarget(existing.target, target)) {
          existing.targetConflict = true;
        }
        rememberSource(existing, target.sourcePath);
      }
      // Re-insert so Map iteration order stays least-recently-used first.
      this.bundles.delete(sha256);
      this.bundles.set(sha256, existing);
      return existing;
    }

    const chunkBytes = MTRACK_LIMITS.chunkBytes;
    const nChunks = Math.max(1, Math.ceil(bytes.byteLength / chunkBytes));
    if (nChunks > MTRACK_LIMITS.maxViewerChunks) {
      throw new Error(
        `The viewer bundle would require ${nChunks} chunks, but the embedded viewer accepts at most ${MTRACK_LIMITS.maxViewerChunks}. `
        + 'Reduce the bundle byte budget or raise MTRACK_CHUNK_BYTES.',
      );
    }
    const retained: RetainedBundle = {
      id: sha256,
      sha256,
      bytes,
      chunkBytes,
      nChunks,
      lastUsedAt: this.now(),
      target,
      targetConflict: false,
      conflictingSources: target ? [target.sourcePath] : [],
      conflictingSourcesTruncated: false,
    };
    this.bundles.set(sha256, retained);
    this.retainedBytes += bytes.byteLength;
    this.evict();
    return retained;
  }

  /** Fetch one chunk. Throws with recovery instructions when the handle is stale. */
  chunk(bundleId: string, index: number): { bundle: RetainedBundle; chunk: BundleChunk } {
    this.expire();
    const bundle = this.bundles.get(bundleId);
    if (!bundle) {
      throw new Error(
        `Viewer bundle ${bundleId.slice(0, 12)}… is no longer held by the connector (it expired, was evicted, or the connector restarted). Call mt_view again to obtain a fresh bundle handle.`,
      );
    }
    if (!Number.isInteger(index) || index < 0 || index >= bundle.nChunks) {
      throw new Error(`Chunk index must be an integer from 0 to ${bundle.nChunks - 1}; received ${index}.`);
    }
    bundle.lastUsedAt = this.now();
    this.bundles.delete(bundleId);
    this.bundles.set(bundleId, bundle);

    const start = index * bundle.chunkBytes;
    const end = Math.min(bundle.bytes.byteLength, start + bundle.chunkBytes);
    const slice = bundle.bytes.subarray(start, end);
    return {
      bundle,
      chunk: {
        index,
        nChunks: bundle.nChunks,
        data: slice.toString('base64'),
        sourceBytes: slice.byteLength,
      },
    };
  }

  /**
   * The only sanctioned way to learn where a save may write.
   *
   * Every failure here is a refusal to write, never a fallback: there is no
   * default directory that would be right, and writing to a plausible-looking
   * wrong one is the failure this whole indirection exists to prevent.
   */
  saveTarget(bundleId: string): BundleTarget & { readonly bundleBytes: Buffer } {
    this.expire();
    const bundle = this.bundles.get(bundleId);
    if (!bundle) {
      throw new Error(
        `Viewer bundle ${bundleId.slice(0, 12)}… is no longer held by the connector (it expired, was evicted, or the connector restarted). Call mt_view again to obtain a fresh bundle handle, then save.`,
      );
    }
    if (bundle.targetConflict) {
      // Deliberately does NOT suggest re-viewing one file: the handle is the
      // hash of the bundle's bytes, so that returns this same conflicted handle.
      // Offering a step that cannot work is worse than naming the real options.
      const sampledSources = bundle.conflictingSources.join(', ');
      const omitted = bundle.conflictingSourcesTruncated
        ? ' Additional source files were seen but are omitted from this bounded diagnostic.'
        : '';
      throw new Error(
        `Viewer bundle ${bundleId.slice(0, 12)}… was produced from more than one file, so where to save is ambiguous. `
        + 'Two runs whose viewer bundles are byte-identical share one handle. '
        + `The conflicting source-file sample is: ${sampledSources}.${omitted} `
        + 'Re-viewing one of them returns this same handle and will not resolve it, because the handle is derived from the bundle bytes rather than the path. '
        + 'Either download the export from the viewer and file it yourself, or restart the connector and open only the file you mean to save beside.',
      );
    }
    if (!bundle.target) {
      throw new Error(
        `Viewer bundle ${bundleId.slice(0, 12)}… was built from inline content rather than a file on disk, so there is no directory to save into. Call mt_view with a result path, then save against the handle it returns.`,
      );
    }
    bundle.lastUsedAt = this.now();
    // Saving is use, too. `evict` walks Map insertion order as its LRU order;
    // without re-inserting here, a bundle just saved remained the first victim
    // when the next view crossed the retention limit.
    this.bundles.delete(bundleId);
    this.bundles.set(bundleId, bundle);
    return { ...bundle.target, bundleBytes: bundle.bytes };
  }

  has(bundleId: string): boolean {
    this.expire();
    return this.bundles.has(bundleId);
  }

  get size(): number {
    return this.bundles.size;
  }

  get bytes(): number {
    return this.retainedBytes;
  }

  private drop(id: string): void {
    const bundle = this.bundles.get(id);
    if (!bundle) return;
    this.bundles.delete(id);
    this.retainedBytes -= bundle.bytes.byteLength;
  }

  private expire(): void {
    const cutoff = this.now() - MTRACK_LIMITS.bundleTtlMs;
    for (const [id, bundle] of [...this.bundles]) {
      if (bundle.lastUsedAt < cutoff) this.drop(id);
    }
  }

  private evict(): void {
    this.expire();
    for (const [id] of [...this.bundles]) {
      if (
        this.bundles.size <= MTRACK_LIMITS.maxRetainedBundles
        && this.retainedBytes <= MTRACK_LIMITS.maxRetainedBundleBytes
      ) return;
      if (this.bundles.size === 1) return; // Never evict the bundle just stored.
      this.drop(id);
    }
  }
}

/**
 * Every bound the connector enforces, in one place.
 *
 * A microtubule movie is large and a `mtrack.viewer.v1` bundle carries JPEG
 * sprite sheets, so the difference between "bounded" and "unbounded" here is
 * the difference between a connector that stays responsive and one that pins
 * the host. Nothing in this package reads a file, builds a tool result, or
 * spawns a process without consulting a value below.
 */

/**
 * A limit from the environment. Only digits are accepted, with no leading zero
 * (`/^[1-9][0-9]*$/` after trimming), the rule Python applies to the limits it
 * shares with this process (`mtrack.io._positive_count_from_env`), so `1e7`,
 * `0x10` and `1000.0` are refused here as they are there. A value above
 * `maximum` is refused, unless `above` is `'clamp'`: then this process uses
 * `maximum`, says so on stderr, and Python keeps the value as set.
 */
function envInteger(
  name: string,
  fallback: number,
  minimum: number,
  maximum: number,
  above: 'refuse' | 'clamp' = 'refuse',
): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === '') return fallback;
  const text = raw.trim();
  if (!/^[1-9][0-9]*$/u.test(text)) {
    throw new Error(
      `${name} must be a positive whole number written in digits, such as ${fallback}; `
      + `it is set to ${JSON.stringify(text.slice(0, 40))}. Correct it or unset it.`,
    );
  }
  const parsed = Number(text);
  if (parsed > maximum && above === 'clamp') {
    process.stderr.write(
      `mtrack connector: ${name} is ${text.slice(0, 40)}, above the ${maximum} this process uses; `
      + `it uses ${maximum} and passes the value as set to Python.\n`,
    );
    return maximum;
  }
  if (parsed < minimum || parsed > maximum) {
    throw new Error(`${name} must be between ${minimum} and ${maximum}; it is set to ${text.slice(0, 40)}.`);
  }
  return parsed;
}

const MIB = 1024 * 1024;
const MAX_VIEWER_CHUNKS = 512;
/**
 * The same name and default as Python's own JSON reader (`mtrack.io`), so one
 * variable governs one limit on both sides. Python accepts any positive whole
 * number, and so does this process up to 512 MiB: a value below 1 MiB is used
 * as set, with a warning, because a smaller limit only refuses more files and
 * both sides then refuse the same ones. Above 512 MiB this process refuses to
 * start, as `mtrack.io` tells the owner (`_CONNECTOR_MAX_INPUT_BYTES`); see
 * below for the heap a read of that size needs. 256 MiB admits mtrack's own
 * realistic result: 2,000 frames with 150 comets per frame write 105 MB and
 * 5.1 million JSON values, which this process reads in about 7 s at 1.2 GB
 * peak memory; a 228 MB result takes about 14 s and 2.6 GB (measured
 * 2026-11-14 at nice 10). A read needs about 9.5 bytes of heap per file byte,
 * so 256 MiB fits Node's default 4 GiB heap. The 512 MiB ceiling does not:
 * above about 400 MiB the owner must also raise Node's heap
 * (NODE_OPTIONS=--max-old-space-size).
 */
const DEFAULT_MAX_INPUT_BYTES = 256 * MIB;
const maxInputBytes = envInteger('MTRACK_MAX_INPUT_BYTES', DEFAULT_MAX_INPUT_BYTES, 1, 512 * MIB);
if (maxInputBytes < MIB) {
  process.stderr.write(
    `mtrack connector: MTRACK_MAX_INPUT_BYTES is ${maxInputBytes}, below 1 MiB; `
    + 'the connector and Python will refuse every result or bundle larger than that.\n',
  );
}
/**
 * JSON values one document may hold. Python's reader uses the same variable
 * and the same 25,000,000 default (`mtrack.io._json_value_limit`). The count is
 * taken after parsing, so it bounds the walk over the document, not the parse:
 * the byte limit above is what bounds memory (about 9.5 bytes of heap per file
 * byte for an mtrack result). Python accepts any positive whole number, and a
 * value the owner sets for Python must not stop this process from starting, so
 * a value above 1,000,000,000 is clamped here with a warning and reaches
 * Python as set. The clamp is harmless: the byte limit bounds memory long
 * before a billion values.
 */
const maxJsonValues = envInteger('MTRACK_MAX_JSON_VALUES', 25_000_000, 1, 1_000_000_000, 'clamp');
const maxContentBytes = envInteger('MTRACK_MAX_CONTENT_BYTES', 8 * MIB, 64 * 1024, 64 * MIB);
const maxSaveBytes = envInteger('MTRACK_MAX_SAVE_BYTES', 16 * MIB, 64 * 1024, 64 * MIB);
// Valid JSON and CSV payload text may nearly double when JSON-RPC escapes its
// quotes, backslashes and line breaks. The SDK's 10 MiB default is therefore
// smaller than even the advertised 16 MiB default save ceiling. Keep the wire
// buffer derived and bounded so every valid logical payload can reach the
// handler without turning stdin into an unbounded allocation.
const maxStdioRequestBytes = 2 * Math.max(maxContentBytes, maxSaveBytes) + MIB;
const chunkBytes = envInteger('MTRACK_CHUNK_BYTES', 1 * MIB, 1024, 4 * MIB);
const maxArtifactBytes = envInteger('MTRACK_MAX_ARTIFACT_BYTES', 24 * MIB, 1 * MIB, 64 * MIB);
const maxRetainedBundleBytes = envInteger('MTRACK_MAX_RETAINED_BYTES', 192 * MIB, 8 * MIB, 1024 * MIB);

const largestRetainableInput = Math.min(maxInputBytes, maxRetainedBundleBytes);
if (Math.ceil(largestRetainableInput / chunkBytes) > MAX_VIEWER_CHUNKS) {
  throw new Error(
    `MTRACK_CHUNK_BYTES=${chunkBytes} would require more than ${MAX_VIEWER_CHUNKS} chunks for a permitted viewer bundle. `
    + `Raise MTRACK_CHUNK_BYTES to at least ${Math.ceil(largestRetainableInput / MAX_VIEWER_CHUNKS)}, `
    + 'or lower MTRACK_MAX_INPUT_BYTES / MTRACK_MAX_RETAINED_BYTES.',
  );
}

export const MTRACK_LIMITS = Object.freeze({
  /** Largest `mtrack.result.v1` / `mtrack.viewer.v1` file the connector will read. */
  maxInputBytes,

  /**
   * Largest inline `content` string a tool will accept. Smaller than
   * `maxInputBytes` on purpose: inline content travels inside a JSON-RPC
   * message, while a path is read straight off disk.
   */
  maxContentBytes,

  /**
   * Largest curation/ground-truth/curated-CSV payload accepted by
   * `mt_save_curation`, measured after UTF-8 encoding. Save text crosses a
   * JSON-RPC request before it reaches disk, so it needs its own bound rather
   * than inheriting the much larger on-disk document limit.
   */
  maxSaveBytes,

  /** Maximum serialized JSON-RPC request accepted by the stdio transport. */
  maxStdioRequestBytes,

  /**
   * Source bytes carried by one `mt_viewer_chunk` reply, before base64 expansion.
   * The floor is deliberately far below anything sensible in production so that
   * `npm run doctor` can force a small fixture across several chunks and exercise
   * real multi-chunk reassembly.
   */
  chunkBytes,

  /** Hard protocol ceiling mirrored by the embedded viewer bridge. */
  maxViewerChunks: MAX_VIEWER_CHUNKS,

  /**
   * Largest self-contained HTML artifact `mt_export_viewer` will return. This
   * one travels inside a JSON-RPC reply, so it is capped well below the
   * on-disk input limit; past it, `mtrack.viewer.write_html` in a python cell
   * writes the file directly instead.
   */
  maxArtifactBytes,

  /** Total bytes of viewer bundles the server keeps in memory across all sessions. */
  maxRetainedBundleBytes,

  /** Number of distinct bundles retained before the least recently used is dropped. */
  maxRetainedBundles: 4,

  /** A retained bundle is dropped this long after its last use. */
  bundleTtlMs: 30 * 60 * 1000,

  /**
   * Largest detections CSV `mt_track` hashes and passes to Python, equal to
   * `MAX_EXTERNAL_DETECTIONS_BYTES` in `python/src/mtrack/cli.py`, which refuses
   * anything larger; a Python test holds the two numbers together. It is not
   * `maxInputBytes`: Python accepts 5,000,000 rows, which take 116 MiB as three
   * float32 columns and 1.37 GB as all sixteen columns mtrack's detectors write
   * at full precision, while 64 MiB holds only 0.45 to 2.75 million rows.
   */
  maxDetectionsBytes: 1_600_000_000,

  /** Wall-clock ceiling for `mt_track` and `mt_kymograph`; callers may only lower it. */
  maxTrackTimeoutMs: envInteger('MTRACK_TRACK_TIMEOUT_MS', 600_000, 10_000, 3_600_000),

  /**
   * Kymograph records carry decoded float32 intensity matrices. The JSON file
   * limit bounds their base64 representation; these tighter structural limits
   * also bound allocation before a digest is checked and prevent many small
   * matrices from evading a per-ROI ceiling.
   */
  maxKymographRois: 8,
  maxKymographVerticesPerRoi: 4096,
  maxKymographCellsPerRoi: 8_000_000,
  maxKymographCellsTotal: 12_000_000,
  maxKymographDecodedBytes: 48 * MIB,
  maxKymographProjectionBytes: 8 * MIB,

  /**
   * Largest picture a reply attaches (mt_regions, mt_kymograph, mt_compare),
   * counted as it travels, in base64. `attachedPicture` (picture.ts) scales a
   * larger one down to fit or sends it by file name.
   */
  maxPictureBytes: 500_000,

  /** Bytes of child stdout/stderr retained (tail-biased) for error reporting. */
  maxChildStreamBytes: 64 * 1024,

  /**
   * Structural ceilings applied while walking parsed JSON. `maxJsonNodes`
   * comes from `MTRACK_MAX_JSON_VALUES` (default 25,000,000, Python's default).
   */
  maxJsonNodes: maxJsonValues,
  maxJsonDepth: 64,

  /** Bounds on what may reach `structuredContent`. */
  maxFlags: 32,
  /**
   * Equal to the contract's own message bound. Python flag messages reach
   * about 1,000 characters (`drift_not_estimable`, `linking_too_permissive`),
   * and the earlier 400 cut real messages mid-sentence in replies that tell
   * the reader to quote flags as given.
   */
  maxFlagMessageChars: 2000,
  maxSummaryEntries: 64,
  maxPathChars: 4096,

  /**
   * The contract's own bounds on a `notes` array, and the values every schema and
   * every builder consults. They were 12 and 400 here while the schemas enforced
   * 16 and 600 and nothing read these at all, which made this file's claim to hold
   * every bound untrue exactly where a bound was load-bearing: a note overflowing
   * 600 threw *after* `mt_track` had written both its files, and a reader
   * consulting the 400 here would have concluded that could not happen.
   */
  maxNotes: 16,
  maxNoteChars: 600,

  /**
   * How many caveat lines the text summary will emit — a separate question from
   * how many notes a result may carry, and lower on purpose, so the caveats cannot
   * fill the array and push out the notes that say what was written where.
   */
  maxCaveatLines: 12,
});

export type MtrackLimits = typeof MTRACK_LIMITS;

/** Human-readable byte count for error messages ("64 MiB", "512 KiB"). */
export function describeBytes(bytes: number): string {
  if (bytes >= MIB) return `${Math.round((bytes / MIB) * 10) / 10} MiB`;
  if (bytes >= 1024) return `${Math.round((bytes / 1024) * 10) / 10} KiB`;
  return `${bytes} bytes`;
}

/**
 * The two sizes in a refusal. Rounding prints 1 GiB + 1 byte and 1 GiB both as
 * "1024 MiB", so exact byte counts are used when the rounded sizes would match.
 */
export function describeOverLimit(bytes: number, limit: number): { size: string; limit: string } {
  const size = describeBytes(bytes);
  const ceiling = describeBytes(limit);
  return size === ceiling ? { size: `${bytes} bytes`, limit: `${limit}-byte` } : { size, limit: ceiling };
}

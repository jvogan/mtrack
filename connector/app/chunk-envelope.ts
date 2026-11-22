import type { CallToolResult } from '@modelcontextprotocol/sdk/types.js';

export type BundleHandle = {
  id: string;
  bytes: number;
  sha256: string;
  chunkBytes: number;
  nChunks: number;
  hasMovie: boolean;
  movieFrames: number | null;
};

export type ChunkPayload = {
  schema: 'mtrack.mcp.chunk.v1';
  bundleId: string;
  index: number;
  nChunks: number;
  totalBytes: number;
  sourceBytes: number;
  encoding: 'base64';
  data: string;
};

const SHA256_HEX = /^[a-f0-9]{64}$/u;
// Bind untrusted host-delivered handles to the server's hard transport limits.
// Safe-integer validation alone still admits petabyte-sized claims that can
// drive nonsensical progress, retries, and allocation accounting in the app.
const MAX_BUNDLE_BYTES = 512 * 1024 * 1024;
const MAX_CHUNK_BYTES = 4 * 1024 * 1024;
const HANDLE_FIELDS = [
  'bytes', 'chunkBytes', 'hasMovie', 'id', 'movieFrames', 'nChunks', 'sha256',
] as const;
const CHUNK_FIELDS = [
  'bundleId', 'data', 'encoding', 'index', 'nChunks', 'schema', 'sourceBytes', 'totalBytes',
] as const;

function record(value: unknown, label: string): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} is not an object.`);
  }
  return value as Record<string, unknown>;
}

function requireExactFields(
  value: Record<string, unknown>,
  expected: readonly string[],
  label: string,
): void {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((name, index) => name !== wanted[index])) {
    const missing = wanted.filter(name => !Object.hasOwn(value, name));
    const unexpected = actual.filter(name => !wanted.includes(name));
    throw new Error(
      `${label} has the wrong fields (missing ${missing.join(', ') || 'none'}; `
      + `unexpected ${unexpected.join(', ') || 'none'}).`,
    );
  }
}

function positiveSafeInteger(value: unknown, label: string): number {
  if (!Number.isSafeInteger(value) || (value as number) < 1) {
    throw new Error(`${label} must be a positive safe integer.`);
  }
  return value as number;
}

function nonnegativeSafeInteger(value: unknown, label: string): number {
  if (!Number.isSafeInteger(value) || (value as number) < 0) {
    throw new Error(`${label} must be a non-negative safe integer.`);
  }
  return value as number;
}

/** Validate the untrusted handle delivered through a host tool-result message. */
export function validateBundleHandle(value: unknown, maxChunks: number): BundleHandle {
  const handle = record(value, 'The viewer bundle handle');
  requireExactFields(handle, HANDLE_FIELDS, 'The viewer bundle handle');
  if (typeof handle['id'] !== 'string' || !SHA256_HEX.test(handle['id'])) {
    throw new Error('The viewer bundle handle id is not a SHA-256 digest.');
  }
  if (typeof handle['sha256'] !== 'string' || !SHA256_HEX.test(handle['sha256'])) {
    throw new Error('The viewer bundle handle digest is not a SHA-256 value.');
  }
  const bytes = positiveSafeInteger(handle['bytes'], 'The viewer bundle byte count');
  const chunkBytes = positiveSafeInteger(handle['chunkBytes'], 'The viewer bundle chunk size');
  const nChunks = positiveSafeInteger(handle['nChunks'], 'The viewer bundle chunk count');
  if (bytes > MAX_BUNDLE_BYTES) {
    throw new Error(`The bundle reports ${bytes} bytes, over the ${MAX_BUNDLE_BYTES}-byte hard limit.`);
  }
  if (chunkBytes > MAX_CHUNK_BYTES) {
    throw new Error(`The bundle reports ${chunkBytes}-byte chunks, over the ${MAX_CHUNK_BYTES}-byte hard limit.`);
  }
  if (nChunks > maxChunks) {
    throw new Error(`The bundle reports ${nChunks} chunks, which is outside the supported range of 1 to ${maxChunks}.`);
  }
  const computedChunks = Math.ceil(bytes / chunkBytes);
  if (nChunks !== computedChunks) {
    throw new Error(
      `The viewer bundle handle is inconsistent: ${bytes} bytes in ${chunkBytes}-byte chunks requires `
      + `${computedChunks} chunks, not ${nChunks}.`,
    );
  }
  if (typeof handle['hasMovie'] !== 'boolean') {
    throw new Error('The viewer bundle handle hasMovie field is not boolean.');
  }
  const movieFrames = handle['movieFrames'];
  if (movieFrames !== null && (!Number.isSafeInteger(movieFrames) || (movieFrames as number) < 0)) {
    throw new Error('The viewer bundle handle movieFrames field is not null or a non-negative safe integer.');
  }
  return {
    id: handle['id'],
    bytes,
    sha256: handle['sha256'],
    chunkBytes,
    nChunks,
    hasMovie: handle['hasMovie'],
    movieFrames: movieFrames as number | null,
  };
}

/**
 * Parse one chunk response and bind every envelope field to the exact request.
 *
 * This runs before digest verification. That ordering matters when Web Crypto is
 * unavailable: view-only is an acceptable state for the requested bytes, not a
 * licence to display a different bundle, duplicated chunk, or truncated payload.
 */
export function validateChunkPayload(
  result: CallToolResult,
  handle: BundleHandle,
  requestedIndex: number,
): ChunkPayload {
  if (result.isError) {
    const text = result.content?.find(item => item.type === 'text');
    throw new Error(text && text.type === 'text' ? text.text : 'mt_viewer_chunk returned an error.');
  }
  const payload = record(result.structuredContent, 'The mt_viewer_chunk response');
  requireExactFields(payload, CHUNK_FIELDS, 'The mt_viewer_chunk response');
  if (payload['schema'] !== 'mtrack.mcp.chunk.v1') {
    throw new Error('mt_viewer_chunk returned an unexpected document.');
  }
  if (typeof payload['bundleId'] !== 'string' || !SHA256_HEX.test(payload['bundleId'])) {
    throw new Error('mt_viewer_chunk returned an invalid bundle id.');
  }
  const index = nonnegativeSafeInteger(payload['index'], 'The returned chunk position');
  const nChunks = positiveSafeInteger(payload['nChunks'], 'The returned chunk count');
  const totalBytes = positiveSafeInteger(payload['totalBytes'], 'The returned bundle byte count');
  const sourceBytes = positiveSafeInteger(payload['sourceBytes'], 'The returned chunk byte count');
  if (payload['encoding'] !== 'base64' || typeof payload['data'] !== 'string') {
    throw new Error('mt_viewer_chunk returned no base64 payload.');
  }
  if (payload['bundleId'] !== handle.id) {
    throw new Error('mt_viewer_chunk returned a chunk for a different bundle id.');
  }
  if (index !== requestedIndex) {
    throw new Error(`mt_viewer_chunk returned chunk index ${index}, but chunk ${requestedIndex} was requested.`);
  }
  if (nChunks !== handle.nChunks) {
    throw new Error(`mt_viewer_chunk returned ${nChunks} chunks, but the bundle handle declares ${handle.nChunks}.`);
  }
  if (totalBytes !== handle.bytes) {
    throw new Error(`mt_viewer_chunk returned a ${totalBytes}-byte total, but the bundle handle declares ${handle.bytes}.`);
  }
  const expectedSourceBytes = Math.min(
    handle.chunkBytes,
    handle.bytes - requestedIndex * handle.chunkBytes,
  );
  if (sourceBytes !== expectedSourceBytes) {
    throw new Error(
      `mt_viewer_chunk returned ${sourceBytes} source bytes for chunk ${requestedIndex}, expected ${expectedSourceBytes}.`,
    );
  }
  const expectedBase64Chars = 4 * Math.ceil(sourceBytes / 3);
  if (payload['data'].length !== expectedBase64Chars) {
    throw new Error(
      `mt_viewer_chunk returned ${payload['data'].length} base64 characters for chunk `
      + `${requestedIndex}, expected ${expectedBase64Chars}.`,
    );
  }
  let decodedBytes: number;
  try {
    decodedBytes = atob(payload['data']).length;
  } catch (error) {
    throw new Error(
      `mt_viewer_chunk returned invalid base64 for chunk ${requestedIndex}: `
      + `${error instanceof Error ? error.message : 'decode failed'}.`,
    );
  }
  if (decodedBytes !== sourceBytes) {
    throw new Error(
      `mt_viewer_chunk declared ${sourceBytes} source bytes for chunk ${requestedIndex}, `
      + `but its base64 payload decodes to ${decodedBytes}.`,
    );
  }
  return {
    schema: 'mtrack.mcp.chunk.v1',
    bundleId: payload['bundleId'],
    index,
    nChunks,
    totalBytes,
    sourceBytes,
    encoding: 'base64',
    data: payload['data'],
  };
}

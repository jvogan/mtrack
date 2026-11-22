// Result-identity verification for the standalone viewer.
//
// The connector recomputes result_id before it hands a bundle to the MCP App,
// but a standalone HTML file parses its own inline JSON directly. Without this
// check, changing one coordinate while leaving the old result_id in place could
// produce a curation log that strict Python replay accepts against the original
// run. Number-token capture preserves Python's distinction between e.g. `1`
// and `1.0`, so this implements the same canonical JSON as mtrack.io.

import { ViewerError, assertSafeJson, assertSafeJsonText } from './util.js';

function compareCodePoints(left, right) {
  const a = Array.from(left, (character) => character.codePointAt(0));
  const b = Array.from(right, (character) => character.codePointAt(0));
  for (let index = 0; index < Math.min(a.length, b.length); index++) {
    if (a[index] !== b[index]) return a[index] - b[index];
  }
  return a.length - b.length;
}

function pythonFloat(value) {
  if (Object.is(value, -0)) return '-0.0';
  const sign = value < 0 ? '-' : '';
  const exponential = Math.abs(value).toExponential();
  const parts = exponential.split('e');
  const coefficient = parts[0] || '0';
  const exponent = Number(parts[1] || '0');
  const digits = coefficient.replace('.', '');
  if (exponent < -4 || exponent >= 16) {
    const exponentSign = exponent >= 0 ? '+' : '-';
    return sign + coefficient + 'e' + exponentSign +
      Math.abs(exponent).toString().padStart(2, '0');
  }
  if (exponent < 0) return sign + '0.' + '0'.repeat(-exponent - 1) + digits;
  const integerDigits = exponent + 1;
  if (digits.length <= integerDigits) {
    return sign + digits + '0'.repeat(integerDigits - digits.length) + '.0';
  }
  return sign + digits.slice(0, integerDigits) + '.' + digits.slice(integerDigits);
}

function canonicalJson(value, numberSources, parent, key, viewerParamsObject) {
  if (value === null) return 'null';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') {
    const source = parent === undefined || key === undefined
      ? undefined
      : numberSources.get(parent)?.get(key);
    if (source !== undefined && !/[.eE]/.test(source)) {
      const integer = BigInt(source);
      return integer === 0n ? '0' : integer.toString();
    }
    return pythonFloat(value);
  }
  if (Array.isArray(value)) {
    return '[' + value.map((entry, index) =>
      canonicalJson(entry, numberSources, value, String(index), viewerParamsObject)
    ).join(',') + ']';
  }
  if (value === null || typeof value !== 'object') {
    throw new ViewerError('The result identity contains a non-JSON value.');
  }
  const record = value;
  const entries = Object.keys(record)
    // Runtime/viewer receipts describe where and how a document was rendered;
    // neither is scientific input to result_id.  Keep this byte-for-byte in
    // step with Python mtrack.io and connector/src/document.ts.
    .filter((entryKey) => !(
      record === viewerParamsObject &&
      (entryKey === 'viewer' || entryKey === 'execution')
    ))
    .sort(compareCodePoints)
    .map((entryKey) =>
      JSON.stringify(entryKey) + ':' +
      canonicalJson(record[entryKey], numberSources, record, entryKey, viewerParamsObject)
    );
  return '{' + entries.join(',') + '}';
}

export function parseBundleJson(text) {
  assertSafeJsonText(text, 'Viewer bundle JSON');
  const numberSources = new WeakMap();
  let numberCount = 0;
  let sourceCount = 0;
  const parsed = JSON.parse(text, function captureNumberSource(key, value, context) {
    if (typeof value === 'number') {
      numberCount++;
      if (context && typeof context.source === 'string' &&
          this !== null && typeof this === 'object') {
        const sources = numberSources.get(this) || new Map();
        sources.set(key, context.source);
        numberSources.set(this, sources);
        sourceCount++;
      }
    }
    return value;
  });
  assertSafeJson(parsed, 'Viewer bundle', { allowMovieSheets: true });
  return {
    bundle: parsed,
    // Older engines did not expose the JSON reviver's source token. Refusing
    // curation is safer than approximating an identity and claiming it matched.
    numberSources: numberCount === sourceCount ? numberSources : null,
  };
}

export async function computeResultIdentity(result, numberSources) {
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new ViewerError('bundle.result is missing or is not a JSON object.');
  }
  if (!numberSources) {
    return null;
  }
  if (
    !globalThis.crypto || !globalThis.crypto.subtle ||
    typeof globalThis.crypto.subtle.digest !== 'function'
  ) {
    return null;
  }

  const params = result.params && typeof result.params === 'object' &&
    !Array.isArray(result.params) ? result.params : null;
  const keys = Object.keys(result)
    .filter((key) => key !== 'generated_at' && key !== 'result_id' && key !== 'detections')
    .sort(compareCodePoints);
  const canonical = '{' + keys.map((key) =>
    JSON.stringify(key) + ':' +
    canonicalJson(result[key], numberSources, result, key, params)
  ).join(',') + '}';
  let digest;
  try {
    digest = await globalThis.crypto.subtle.digest(
      'SHA-256', new TextEncoder().encode(canonical)
    );
  } catch (error) {
    // Opaque-origin sandboxed frames can expose `crypto.subtle` but reject its
    // use. That is a view-only environment, not a corrupt result.
    return null;
  }
  return 'sha256:' + Array.from(
    new Uint8Array(digest),
    (byte) => byte.toString(16).padStart(2, '0')
  ).join('');
}

export async function verifyResultIdentity(result, numberSources) {
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new ViewerError('bundle.result is missing or is not a JSON object.');
  }
  const declared = result.result_id;
  if (declared === undefined) {
    return { verified: false, reason: 'This legacy result has no result_id.' };
  }
  if (typeof declared !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(declared)) {
    throw new ViewerError(
      'result.result_id must be "sha256:" followed by 64 lowercase hexadecimal characters.'
    );
  }
  const computed = await computeResultIdentity(result, numberSources);
  if (computed === null) {
    return {
      verified: false,
      reason: 'This browser cannot cryptographically verify the result identity.',
    };
  }
  if (computed !== declared) {
    throw new ViewerError(
      'The result_id does not match the scientific content. The bundle may have been modified after it was written.',
      'declared ' + declared + '; computed ' + computed
    );
  }
  return { verified: true, reason: '' };
}

export async function verifyStandaloneBundle(bundle, numberSources) {
  if (!bundle || typeof bundle !== 'object' || Array.isArray(bundle)) {
    throw new ViewerError('The standalone viewer bundle is not a JSON object.');
  }
  const result = bundle.result;
  if (
    bundle.movie !== null && bundle.movie !== undefined &&
    (!result || typeof result !== 'object' || result.result_id === undefined)
  ) {
    throw new ViewerError(
      'A movie-bearing viewer bundle requires result.result_id. Regenerate this legacy bundle before viewing it.',
      'Without a declared identity, removed stride metadata could compress time and make displayed rates incorrect.'
    );
  }
  return verifyResultIdentity(result, numberSources);
}

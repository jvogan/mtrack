/**
 * The self-contained HTML delivery path.
 *
 * Two ways exist to get the viewer in front of a user, and they fail
 * independently:
 *
 * 1. The MCP App — `ui://mtrack/viewer.html`, driven over the `App` bridge.
 *    Better when it works, but a host is not obliged to mount it, and current
 *    Claude Science local-connector builds may not.
 * 2. This one — one HTML file with the viewer and the tracking bundle inlined,
 *    returned as an embedded resource. The host stores it as an ordinary
 *    `text/html` artifact and renders it. Nothing has to be mounted, no
 *    handshake has to succeed, and no follow-up tool call has to be permitted.
 *
 * The page structure mirrors `mtrack.viewer.write_html` exactly — same
 * `#mtrack-root` host, same `<script type="application/json" id="mtrack-bundle">`,
 * same `<meta name="mtrack-title">` — so the Python and connector routes produce
 * the same artifact from the same viewer code, and the viewer needs no knowledge
 * of which one built the page.
 *
 * Trade-off worth stating: the returned page is an immutable snapshot. It cannot
 * fetch more data, so the whole bundle is inlined and the byte cap is real.
 */

import { createHash } from 'node:crypto';

import {
  MTRACK_ARTIFACT_SCHEMA,
  mtrackArtifactResultSchema,
  type MtrackArtifactResult,
  type MtrackDocumentSummary,
} from './contracts.js';
import { serializeViewerBundle } from './document.js';
import {
  MTRACK_KYMOGRAPH_RECORD_SCHEMA,
  computeKymographId,
  type KymographRecord,
} from './kymograph-document.js';
import { parseJsonText } from './json-text.js';
import { MTRACK_LIMITS, describeBytes } from './limits.js';

/** The empty data slot the build leaves in the template. */
const DATA_TAG_PATTERN = /(<script type="application\/json" id="mtrack-bundle">)([\s\S]*?)(<\/script>)/u;
const TITLE_META_PATTERN = /(<meta name="mtrack-title" content=")([^"]*)("\s*\/?>)/u;
const TITLE_TAG_PATTERN = /(<title>)([\s\S]*?)(<\/title>)/u;
const ARTIFACT_BUILD_PLACEHOLDER = '__MTRACK_ARTIFACT_BUILD__';
const BUILD_META_PATTERN = /(<meta name="mtrack-artifact-build" content=")([a-f0-9]{64})("\s*\/?>)/u;

/**
 * Authenticate the template body against the identity the builder stamped.
 *
 * The builder hashes the page while the build meta contains the fixed
 * placeholder, then replaces that placeholder with the digest. Restoring the
 * placeholder here makes the computation reproducible without a self-referential
 * hash. Merely accepting a 64-character value would let a stale or corrupted
 * template retain a plausible-looking identity and be exported as though the
 * running connector recognised it.
 */
export function authenticatedArtifactBuildId(template: string): string {
  const match = BUILD_META_PATTERN.exec(template);
  if (!match || match.index === undefined) {
    throw new Error(
      'The artifact template carries no build identity. Rebuild the connector: npm run build inside connector/.',
    );
  }
  const tag = match[0];
  const open = match[1]!;
  const buildId = match[2]!;
  const close = match[3]!;
  const canonical = `${template.slice(0, match.index)}${open}${ARTIFACT_BUILD_PLACEHOLDER}${close}`
    + template.slice(match.index + tag.length);
  const expected = createHash('sha256').update(canonical, 'utf8').digest('hex');
  if (buildId !== expected) {
    throw new Error(
      `The artifact template build identity does not match its body (declared ${buildId.slice(0, 12)}…, `
      + `computed ${expected.slice(0, 12)}…). Rebuild the connector: npm run build inside connector/.`,
    );
  }
  return buildId;
}

/**
 * Serialize a viewer bundle for a `<script>` body. Preserve numeric spellings such as
 * `1.0` because the viewer recomputes their identity, and verify the identity before
 * writing. Escape `<`, `>`, `&` and U+2028/2029 without touching numeric tokens so the
 * embedded text stays valid JSON.
 */
export function jsonForScriptTag(value: unknown): string {
  return serializeViewerBundle(value)
    .replace(/</gu, '\\u003C')
    .replace(/>/gu, '\\u003E')
    .replace(/&/gu, '\\u0026')
    .replace(/\u2028/gu, '\\u2028')
    .replace(/\u2029/gu, '\\u2029');
}

function escapeHtmlText(value: string): string {
  return value
    .replace(/&/gu, '&amp;')
    .replace(/</gu, '&lt;')
    .replace(/>/gu, '&gt;')
    .replace(/"/gu, '&quot;');
}

/**
 * The exact text an embedded HTML resource carries, with its size and digest.
 *
 * Templates and Python writers end the page with a newline after `</html>`.
 * Hosts and assistants saving the resource as an artifact commonly drop that
 * final newline, and a digest that matched only when the newline was restored
 * sent one session on a detour to explain a "mismatch". Trailing whitespace
 * after the closing tag carries nothing, so it is removed before hashing: the
 * reported SHA-256 is of the UTF-8 bytes of the returned text exactly, and that
 * text ends at `</html>` with no trailing newline.
 */
export type DeliverableHtml = {
  readonly html: string;
  readonly bytes: number;
  readonly sha256: string;
};

export function deliverableHtml(html: string): DeliverableHtml {
  const text = html.replace(/\s+$/u, '');
  const encoded = Buffer.from(text, 'utf8');
  return {
    html: text,
    bytes: encoded.byteLength,
    sha256: createHash('sha256').update(encoded).digest('hex'),
  };
}

/**
 * For a page Python also wrote to `path`. Python's writers end the file with a
 * newline that the returned text drops, so the file's own size and digest are
 * stated whenever its bytes differ from the returned text's.
 */
export function writtenFileDigestSentence(path: string, fileBytes: Uint8Array, delivered: DeliverableHtml): string {
  const file = Buffer.from(fileBytes);
  const fileSha = createHash('sha256').update(file).digest('hex');
  if (fileSha === delivered.sha256) return `The file ${path} holds exactly that text.`;
  const text = Buffer.from(delivered.html, 'utf8');
  const extra = file.byteLength - text.byteLength;
  const sameTextThenWhitespace = extra > 0
    && file.subarray(0, text.byteLength).equals(text)
    && /^\s+$/u.test(file.subarray(text.byteLength).toString('utf8'));
  return sameTextThenWhitespace
    ? `The file ${path} holds the same text followed by ${extra} whitespace byte${extra === 1 ? '' : 's'}, so its own SHA-256 differs: ${fileSha} (${file.byteLength} bytes).`
    : `The file ${path} differs from the attached text: SHA-256 ${fileSha} (${file.byteLength} bytes).`;
}

/** The sentence every HTML-returning tool uses to say what its digest covers. */
export function htmlDigestSentence(delivered: DeliverableHtml): string {
  return `SHA-256 ${delivered.sha256} covers the UTF-8 bytes of the attached HTML text exactly as returned (${delivered.bytes} bytes, ending at </html> with no trailing newline).`;
}

/** A filename safe to hand a host, derived from whatever the caller suggested. */
export function safeArtifactFilename(suggestion: string | undefined, fallback: string): string {
  const requested = (suggestion ?? '').trim().replace(/\.html?$/iu, '');
  const base = (requested || fallback)
    .normalize('NFKD')
    .replace(/[^A-Za-z0-9._-]+/gu, '-')
    .replace(/^[.-]+|[.-]+$/gu, '')
    .slice(0, 120) || 'mtrack-tracking';
  return `${base}.html`;
}

export type RenderArtifactRequest = {
  /** The built template, with an empty data slot. */
  readonly template: string;
  /** The `mtrack.viewer.v1` document to inline. */
  readonly bundle: unknown;
  readonly document: MtrackDocumentSummary;
  readonly hasMovie: boolean;
  readonly movieFrames: number | null;
  readonly title?: string;
  readonly filename?: string;
  /** Replaces the default "make it smaller" advice when the page is over the limit. */
  readonly tooLargeAdvice?: string;
};

export type RenderedArtifact = {
  readonly html: string;
  readonly summary: MtrackArtifactResult;
};

export function renderViewerArtifact(request: RenderArtifactRequest): RenderedArtifact {
  if (!DATA_TAG_PATTERN.test(request.template)) {
    throw new Error(
      'The artifact template has no #mtrack-bundle data slot. Rebuild the connector: npm run build inside connector/.',
    );
  }
  const buildId = authenticatedArtifactBuildId(request.template);

  const sourceName = request.document.source.filename ?? 'tracking';
  // "cell_after.ome.tif" reads "cell_after": the .ome goes with the extension.
  const title = (request.title ?? '').trim() || `mtrack — ${sourceName.replace(/(\.ome)?\.[^.]+$/iu, '')}`;
  const filename = safeArtifactFilename(request.filename, title);

  let html = request.template.replace(
    DATA_TAG_PATTERN,
    (_match, open: string, _old: string, close: string) => `${open}${jsonForScriptTag(request.bundle)}${close}`,
  );
  html = html.replace(
    TITLE_META_PATTERN,
    (_match, open: string, _old: string, close: string) => `${open}${escapeHtmlText(title)}${close}`,
  );
  html = html.replace(
    TITLE_TAG_PATTERN,
    (_match, open: string, _old: string, close: string) => `${open}${escapeHtmlText(title)}${close}`,
  );

  const delivered = deliverableHtml(html);
  if (delivered.bytes > MTRACK_LIMITS.maxArtifactBytes) {
    throw new Error(
      `The artifact would be ${describeBytes(delivered.bytes)}, over the ${describeBytes(MTRACK_LIMITS.maxArtifactBytes)} the connector returns in one tool reply (MTRACK_MAX_ARTIFACT_BYTES, set where the connector is launched). `
      + (request.tooLargeAdvice ?? ('Make the bundle smaller: run mt_track again with omit_detections: true or a smaller max_frames. '
      + 'Or write the page from a Python cell with mtrack.viewer.write_html(res, path), which has no size limit.')),
    );
  }

  const summary = mtrackArtifactResultSchema.parse({
    schema: MTRACK_ARTIFACT_SCHEMA,
    delivery: 'embedded-html-resource',
    visibleMountConfirmed: false,
    runtimeBuildId: buildId,
    filename,
    bytes: delivered.bytes,
    htmlSha256: delivered.sha256,
    hasMovie: request.hasMovie,
    movieFrames: request.movieFrames,
    document: request.document,
    // Nothing here reaches the page or the reply, so no notes are taken.
    notes: [],
  });
  return { html: delivered.html, summary };
}

/** The mount host and the data slot `mtrack.kymograph.write_html` writes. */
const KYMOGRAPH_ROOT_PATTERN = /<(\w+)\b[^>]*\bid\s*=\s*["']mtrack-kymograph-root["'][^>]*>/u;
const KYMOGRAPH_MOUNT_PATTERN = /MTrackKymograph\s*\.\s*mount\s*\(/u;
const KYMOGRAPH_DATA_PATTERN = /<script\b[^>]*\bid\s*=\s*["']mtrack-kymograph-document["'][^>]*>([\s\S]*?)<\/script\s*>/u;

/** Remove HTML comments before looking for executable page structure. */
function withoutHtmlComments(html: string): string {
  let visible = '';
  let cursor = 0;
  for (;;) {
    const start = html.indexOf('<!--', cursor);
    if (start < 0) return `${visible}${html.slice(cursor)}`;
    visible += html.slice(cursor, start);
    const end = html.indexOf('-->', start + 4);
    if (end < 0) return visible;
    cursor = end + 3;
  }
}

/**
 * Prove a delivered kymograph page carries the record this run measured.
 *
 * The acceptance test this replaces was `html.includes('mtrack.kymograph.v1')`
 * and `html.includes(kymographId)`: two bare substrings, which a page consisting
 * of nothing but those two strings inside an HTML comment passes. That is not a
 * hypothetical hole. Every real-data *viewer* artifact this connector exported
 * rendered as one error sentence with zero canvases while the tool reported
 * `isError: false`, a real sha256 and a correct summary, and substring
 * acceptance is the reason nobody saw it. The same shape of check was guarding
 * this path.
 *
 * So the checks here are the static counterparts of what actually separated a
 * dead page from a live one on real data:
 *
 * - a mount host, and something in the page that mounts into it — a record with
 *   no renderer draws nothing;
 * - the record recovered *from the page* and re-hashed to the run's identity,
 *   which no comment, truncation, escaping bug or substituted record can
 *   reproduce, and which is what an inlined payload gets wrong in transit;
 * - per-ROI sampled intensity that decodes to the declared cell count and hashes
 *   to its declared digest — those floats are the canvas pixels — and distance
 *   and time axis values, which are the table rows.
 *
 * `readKymographRecord` has already validated the record on disk when this runs.
 * That is deliberately not the same claim: this one is about the artifact being
 * returned to the caller, and the two have been observed to disagree.
 */
export function assertKymographArtifactCarriesRecord(html: string, kymographId: string): void {
  const complain = (reason: string): never => {
    throw new Error(`The kymograph HTML does not carry the record written by this run: ${reason}`);
  };

  // A tag-shaped string inside an HTML comment is not a mount host, data slot,
  // or executable call. The earlier substring acceptance could be satisfied by
  // putting the entire alleged page in one comment, recreating the dead-page
  // failure this guard exists to catch.
  const visibleHtml = withoutHtmlComments(html);
  if (!KYMOGRAPH_ROOT_PATTERN.test(visibleHtml)) {
    complain('it has no #mtrack-kymograph-root element for the viewer to mount into.');
  }
  if (!KYMOGRAPH_MOUNT_PATTERN.test(visibleHtml)) {
    complain('nothing in it calls MTrackKymograph.mount, so the record would never be drawn.');
  }
  const slot = KYMOGRAPH_DATA_PATTERN.exec(visibleHtml);
  if (slot === null) {
    complain('it has no <script id="mtrack-kymograph-document" type="application/json"> record slot.');
  }
  let embedded: unknown;
  try {
    embedded = parseJsonText(slot![1]!, { label: 'its embedded record' }, { maxBytes: MTRACK_LIMITS.maxArtifactBytes });
  } catch (error) {
    return complain(error instanceof Error ? error.message : 'its embedded record is not valid JSON.');
  }
  if (embedded === null || typeof embedded !== 'object' || Array.isArray(embedded)) {
    complain('its embedded record is not a JSON object.');
  }
  const record = embedded as Record<string, unknown>;
  if (record['schema'] !== MTRACK_KYMOGRAPH_RECORD_SCHEMA) {
    complain(`its embedded record declares schema ${JSON.stringify(record['schema'])}.`);
  }
  if (record['kymograph_id'] !== kymographId) {
    complain(
      `its embedded record declares ${JSON.stringify(record['kymograph_id'])}, not ${kymographId}.`,
    );
  }

  let recomputed: string;
  try {
    recomputed = computeKymographId(record as unknown as KymographRecord);
  } catch (error) {
    return complain(
      `its embedded record could not be re-identified (${error instanceof Error ? error.message.slice(0, 200) : 'identity failed'}).`,
    );
  }
  if (recomputed !== kymographId) {
    complain(
      `the scientific content embedded in it hashes to ${recomputed}, not the ${kymographId} this run wrote. `
      + 'The page carries the right label over different measurements.',
    );
  }

  const rois = record['rois'];
  if (!Array.isArray(rois) || rois.length === 0) {
    complain('its embedded record carries no ROIs, so the page has nothing to draw or tabulate.');
  }
  for (const [index, entry] of (rois as unknown[]).entries()) {
    const label = `ROI ${index}`;
    if (entry === null || typeof entry !== 'object') complain(`${label} in its embedded record is not an object.`);
    const roi = entry as Record<string, unknown>;
    const sampling = roi['sampling'];
    if (sampling === null || typeof sampling !== 'object') {
      complain(`${label} in its embedded record carries no sampling block.`);
    }
    const sampled = sampling as Record<string, unknown>;
    const shape = sampled['shape'];
    if (!Array.isArray(shape) || shape.length !== 2
        || !Number.isInteger(shape[0]) || !Number.isInteger(shape[1])) {
      complain(`${label} in its embedded record has no [rows, columns] sampling shape.`);
    }
    const cells = (shape as number[])[0]! * (shape as number[])[1]!;
    const encoded = sampled['data_base64'];
    if (typeof encoded !== 'string') complain(`${label} in its embedded record carries no sampled intensity.`);
    const bytes = Buffer.from(encoded as string, 'base64');
    if (bytes.byteLength !== sampled['byte_count']) {
      complain(
        `${label} in its embedded record decodes to ${bytes.byteLength} bytes, not the declared ${String(sampled['byte_count'])}.`,
      );
    }
    if (bytes.byteLength !== cells * 4) {
      complain(
        `${label} in its embedded record decodes to ${bytes.byteLength} bytes for ${cells} float32 cells.`,
      );
    }
    const intensityDigest = `sha256:${createHash('sha256').update(bytes).digest('hex')}`;
    if (intensityDigest !== sampled['intensity_sha256']) {
      complain(`${label}'s sampled intensity in its embedded record does not match its own digest.`);
    }
    for (let offset = 0; offset + 4 <= bytes.byteLength; offset += 4) {
      const value = bytes.readFloatLE(offset);
      if (!Number.isFinite(value)) complain(`${label}'s sampled intensity contains NaN or infinity.`);
    }
    const axes = roi['axes'];
    if (axes === null || typeof axes !== 'object') complain(`${label} in its embedded record carries no axes.`);
    for (const axis of ['distance', 'time'] as const) {
      const values = (axes as Record<string, unknown>)[axis];
      if (values === null || typeof values !== 'object'
          || !Array.isArray((values as Record<string, unknown>)['values'])
          || ((values as Record<string, unknown>)['values'] as unknown[]).length === 0) {
        complain(`${label} in its embedded record has no ${axis} axis values, so it has no table rows.`);
      }
    }
  }
}

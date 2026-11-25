/**
 * The client half of the mtrack MCP App.
 *
 * This file is the only thing that knows about MCP inside the page. It receives
 * tool results from the host, pulls the viewer bundle over `mt_viewer_chunk`,
 * and hands the assembled `mtrack.viewer.v1` document to the viewer through one
 * documented global. It never touches the viewer's internals and never sets
 * `innerHTML` from data — every dynamic string goes through `textContent`.
 *
 * The viewer is built by a separate part of the repository. If its bundle is not
 * present, this bridge still loads and reports why nothing is rendering, which is
 * far more useful than a blank frame.
 */

import { App } from '@modelcontextprotocol/ext-apps';
import type { CallToolResult } from '@modelcontextprotocol/sdk/types.js';

import {
  validateBundleHandle,
  validateChunkPayload,
  type BundleHandle,
  type ChunkPayload,
} from './chunk-envelope.js';
import { MTRACK_VERSION } from '../src/version.js';

/** The seam. Anything the viewer exposes beyond this is not the bridge's business. */
type MtrackViewerRuntime = {
  mount(rootEl: HTMLElement, bundle: unknown, title?: string, options?: { identityVerified?: boolean }): void;
  update(bundle: unknown, title?: string, options?: { identityVerified?: boolean }): void;
  /** The result identity currently mounted, even when an update was refused
   *  to protect an unsaved curation session. */
  curationState(): { resultId: string | null };
  setStatus?(text: string): void;
  destroy?(): void;
};

type MtrackWindow = Window & { mtrackViewer?: MtrackViewerRuntime };

type DisplayableStructuredContent = {
  schema:
    | 'mtrack.mcp.view.v1'
    | 'mtrack.mcp.open.v1'
    | 'mtrack.mcp.track.v1'
    | 'mtrack.mcp.demo.v1';
  kind?: 'tracking' | 'movie';
  bundle?: BundleHandle;
  nextStep?: string;
  notes?: string[];
};

const RUNTIME_WAIT_TIMEOUT_MS = 10_000;
const HANDSHAKE_WARN_MS = 20_000;
const RUNTIME_WAIT_INTERVAL_MS = 25;
const CHUNK_ATTEMPTS = 2;
const MAX_CHUNKS = 512;
const ROOT_ID = 'mtrack-root';
const STATUS_ID = 'mtrack-status';

let appHandle: App | null = null;
let mounted = false;
/** Guards against two overlapping results racing to replace the bundle. */
let loadSequence = 0;
/** Keep page-owned callbacks bound to the current App instance. Reconnects can
 * create another App in the same document; leaving the old save listener or
 * handshake watchdog alive would duplicate writes or overwrite fresh state. */
let saveListener: ((event: Event) => void) | null = null;
let handshakeTimer: number | null = null;
let bridgeGeneration = 0;

function statusElement(): HTMLElement | null {
  return document.getElementById(STATUS_ID);
}

function setState(state: 'connecting' | 'loading' | 'ready' | 'empty' | 'error', message?: string): void {
  document.documentElement.dataset['mtrackState'] = state;
  const text = message?.slice(0, 1000) ?? '';
  if (text) document.documentElement.dataset['mtrackMessage'] = text;
  else delete document.documentElement.dataset['mtrackMessage'];

  const element = statusElement();
  if (element) {
    element.textContent = text;
    element.hidden = text.length === 0;
  } else {
    // The runtime is a fallback when the shell has no status element. Showing
    // both would repeat the message over the idle prompt or in the viewer.
    const runtime = (window as MtrackWindow).mtrackViewer;
    try {
      runtime?.setStatus?.(text);
    } catch {
      // A viewer that cannot show a status line is not a reason to stop.
    }
  }
  window.dispatchEvent(new CustomEvent('mtrack:state', { detail: { state, message: text } }));
}

/**
 * Wait for the viewer bundle to define its global.
 *
 * The bundle is a classic script inlined ahead of this one, so in practice the
 * global is already there; the wait exists for the case where the viewer defers
 * its own initialisation, and the timeout exists so a missing bundle produces a
 * sentence instead of a spinner.
 */
function waitForRuntime(): Promise<MtrackViewerRuntime> {
  const startedAt = Date.now();
  return new Promise((resolvePromise, rejectPromise) => {
    const check = (): void => {
      const runtime = (window as MtrackWindow).mtrackViewer;
      if (
        runtime
        && typeof runtime.update === 'function'
        && typeof runtime.mount === 'function'
        && typeof runtime.curationState === 'function'
      ) {
        resolvePromise(runtime);
        return;
      }
      if (Date.now() - startedAt >= RUNTIME_WAIT_TIMEOUT_MS) {
        rejectPromise(new Error(
          'The mtrack viewer bundle did not load (window.mtrackViewer is missing). From the repository root run "node viewer/build.mjs", then run "npm run build" inside connector/.',
        ));
        return;
      }
      window.setTimeout(check, RUNTIME_WAIT_INTERVAL_MS);
    };
    check();
  });
}

function ensureMounted(runtime: MtrackViewerRuntime): void {
  if (mounted) return;
  const root = document.getElementById(ROOT_ID);
  if (!root) throw new Error(`The app page has no #${ROOT_ID} element to mount into.`);
  runtime.mount(root, null);
  mounted = true;
}

function base64ToBytes(base64: string): Uint8Array {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function toHex(buffer: ArrayBuffer): string {
  return Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, '0')).join('');
}

/**
 * Verify the reassembled bytes against the hash the server computed.
 *
 * `crypto.subtle` is unavailable outside a secure context in some embeddings, so
 * an *absent* API is a skip; a *mismatch* is fatal, because a bundle that does
 * not match its hash is silently wrong data, which is worse than no data.
 */
async function verifyDigest(bytes: Uint8Array, expected: string): Promise<'verified' | 'unavailable'> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle || typeof subtle.digest !== 'function') return 'unavailable';
  const digest = await subtle.digest('SHA-256', bytes as unknown as ArrayBuffer);
  const actual = toHex(digest);
  if (actual !== expected) {
    throw new Error(`The viewer bundle failed its integrity check (expected ${expected.slice(0, 12)}…, got ${actual.slice(0, 12)}…).`);
  }
  return 'verified';
}

/** What `fetchBundle` decoded, and whether anything actually vouched for it. */
type FetchedBundle = { bundle: unknown; verification: 'verified' | 'unavailable' };

/**
 * Read the bundle chunks in order, decode them as UTF-8 JSON, and pass the digest
 * verification result to the viewer. Curation and exports require a verified identity.
 */
async function fetchBundle(app: App, handle: BundleHandle, sequence: number): Promise<FetchedBundle> {
  handle = validateBundleHandle(handle, MAX_CHUNKS);
  const parts: Uint8Array[] = [];
  let received = 0;

  for (let index = 0; index < handle.nChunks; index += 1) {
    let lastError: unknown;
    let payload: ChunkPayload | null = null;
    for (let attempt = 0; attempt < CHUNK_ATTEMPTS; attempt += 1) {
      try {
        payload = validateChunkPayload(
          await app.callServerTool({
            name: 'mt_viewer_chunk',
            arguments: { bundle_id: handle.id, index },
          }),
          handle,
          index,
        );
        break;
      } catch (error) {
        lastError = error;
      }
    }
    if (sequence !== loadSequence) throw new Error('superseded');
    if (!payload) {
      throw new Error(
        `Could not fetch chunk ${index + 1} of ${handle.nChunks}: ${lastError instanceof Error ? lastError.message : 'unknown error'}`,
      );
    }
    let bytes: Uint8Array;
    try {
      bytes = base64ToBytes(payload.data);
    } catch (error) {
      throw new Error(
        `mt_viewer_chunk returned invalid base64 for chunk ${index}: `
        + `${error instanceof Error ? error.message : 'decode failed'}.`,
      );
    }
    if (bytes.byteLength !== payload.sourceBytes) {
      throw new Error(
        `mt_viewer_chunk declared ${payload.sourceBytes} source bytes for chunk ${index}, `
        + `but its base64 payload decoded to ${bytes.byteLength}.`,
      );
    }
    parts.push(bytes);
    received += bytes.byteLength;
    setState('loading', `Loading tracking data — ${Math.round((received / Math.max(1, handle.bytes)) * 100)}%`);
  }

  if (received !== handle.bytes) {
    throw new Error(`The viewer bundle arrived incomplete (${received} of ${handle.bytes} bytes).`);
  }
  const assembled = new Uint8Array(received);
  let offset = 0;
  for (const part of parts) {
    assembled.set(part, offset);
    offset += part.byteLength;
  }
  // Deliberately not wrapped in a catch that falls back to 'unavailable'. A
  // mismatch is a statement about the bytes — they are wrong — and downgrading
  // that to view-only would put wrong data on screen under a caveat, which is
  // the failure this check exists to prevent.
  const verification = await verifyDigest(assembled, handle.sha256);
  try {
    return {
      bundle: JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(assembled)),
      verification,
    };
  } catch (error) {
    throw new Error(`The viewer bundle did not decode as JSON: ${error instanceof Error ? error.message : 'decode failed'}.`);
  }
}

/**
 * Which tool results this bridge will render.
 *
 * `mtrack.mcp.track.v1` and `mtrack.mcp.demo.v1` are here because each is how a
 * movie becomes visible tracks in one call. Leaving either out is not a harmless
 * omission: the server returns a bundle handle and the host mounts the app, so
 * a dropped result looks exactly like a viewer that failed to paint, with
 * nothing anywhere saying why.
 *
 * Track and demo results count only when they carry a bundle. A numbers-only
 * track or a non-ready demo has nothing to draw, and must not blank a viewer the
 * user is reading.
 */
function isDisplayableResult(value: unknown): value is DisplayableStructuredContent {
  if (!value || typeof value !== 'object') return false;
  const schema = (value as { schema?: unknown }).schema;
  if (schema === 'mtrack.mcp.view.v1' || schema === 'mtrack.mcp.open.v1') return true;
  if (schema !== 'mtrack.mcp.track.v1' && schema !== 'mtrack.mcp.demo.v1') return false;
  return Boolean((value as { bundle?: unknown }).bundle);
}

function bundleResultId(bundle: unknown): string | null {
  if (!bundle || typeof bundle !== 'object' || Array.isArray(bundle)) return null;
  const result = 'result' in bundle && bundle.result && typeof bundle.result === 'object'
    ? bundle.result
    : bundle;
  return 'result_id' in result && typeof result.result_id === 'string' && result.result_id
    ? result.result_id
    : null;
}

/**
 * `mtrackViewer.update()` deliberately returns the host element for backwards
 * compatibility, not an "accepted" bit. A dirty viewer may therefore keep
 * the old instance when the host asks for a replacement. Read the public
 * curation state after the call so the save destination follows what is
 * actually on screen rather than what the host most recently requested.
 */
function mountedResultId(runtime: MtrackViewerRuntime): string | null {
  const state = runtime.curationState();
  return typeof state.resultId === 'string' && state.resultId ? state.resultId : null;
}

/**
 * The id of the bundle currently on screen, which is the only thing that says
 * where a save belongs.
 *
 * Held here rather than passed through the save event on purpose. The viewer is
 * untrusted browser content, so a page that could name its own destination
 * would be an arbitrary-write primitive. It names a `kind`; the connector
 * derives the filename from the bundle it already resolved.
 */
let currentBundleId: string | null = null;

/** Shape of the `mtrack:save` event the viewer dispatches. See `app.js`. */
type SaveRequest = {
  kind: string;
  /** Which tracks a table holds; additive to mtrack.save.v1. */
  scope?: string;
  name?: string;
  text: string;
  claim?: () => void;
  respond?: (result: { ok: boolean; path?: string; error?: string }) => void;
};

const SAVE_KINDS = new Set([
  'curation', 'groundtruth', 'marks', 'tracks_table_csv', 'tracks_csv', 'points_csv',
  'segments_csv', 'summary_csv',
]);
const SAVE_SCOPES = new Set(['all', 'non_rejected', 'marked']);

/**
 * Answer the viewer's save request with `mt_save_curation`. Claim the save event
 * synchronously when a bundle is available. The viewer downloads the file when the event
 * is unclaimed.
 */
function handleSaveRequest(detail: SaveRequest): void {
  const app = appHandle;
  const bundleId = currentBundleId;
  if (!app || bundleId === null || typeof detail?.text !== 'string') return;
  if (!SAVE_KINDS.has(detail.kind)) return;
  // A scope the connector does not know is not claimed: the page then falls
  // back to its own download rather than saving under the wrong name.
  const scope = detail.scope === undefined ? undefined : detail.scope;
  if (scope !== undefined && !SAVE_SCOPES.has(scope)) return;
  if (typeof detail.claim !== 'function' || typeof detail.respond !== 'function') return;

  detail.claim();
  const respond = detail.respond;
  void (async () => {
    try {
      const outcome = await app.callServerTool({
        name: 'mt_save_curation',
        arguments: scope === undefined
          ? { bundle_id: bundleId, kind: detail.kind, text: detail.text }
          : { bundle_id: bundleId, kind: detail.kind, scope, text: detail.text },
      });
      const structured = outcome?.structuredContent as { path?: unknown } | undefined;
      const path = typeof structured?.path === 'string' ? structured.path : undefined;
      if (outcome?.isError === true || path === undefined) {
        // No path means no write, whatever else came back. Reporting success
        // here would be the same failure this seam already had once, in the
        // other direction, when a sandboxed download claimed a save it could
        // not observe.
        const text = (outcome?.content ?? [])
          .filter((entry): entry is { type: 'text'; text: string } =>
            (entry as { type?: string }).type === 'text')
          .map(entry => entry.text)
          .join(' ');
        respond({ ok: false, error: text || 'the connector did not report a path' });
        return;
      }
      respond({ ok: true, path });
    } catch (error) {
      respond({ ok: false, error: error instanceof Error ? error.message : 'the save call failed' });
    }
  })();
}

export async function applyToolResult(result: CallToolResult): Promise<void> {
  const structured = result.structuredContent;
  if (!isDisplayableResult(structured)) return;

  const sequence = ++loadSequence;
  try {
    const runtime = await waitForRuntime();
    // Runtime discovery is asynchronous during startup. A newer tool result or
    // reconnect may supersede this one while it waits; in particular, an old
    // bundle-less movie-open must not wake later and blank a newer result.
    if (sequence !== loadSequence) return;
    ensureMounted(runtime);

    if (!structured.bundle) {
      // A movie was opened. There is nothing to draw yet, and saying so beats an
      // empty canvas that looks like a failed render. Explicitly replace the
      // mounted result with the viewer's idle state: leaving the old tracks on
      // screen while the status describes a newly opened movie makes those
      // tracks look as though they belong to the new input.
      // Clearing the id matters: a save must never land beside the previous
      // result once the viewer has stopped showing it.
      runtime.update(null);
      if (mountedResultId(runtime) === null) {
        currentBundleId = null;
      } else {
        // A dirty viewer can refuse the idle-state replacement. Keep the old
        // save destination because that result is still what the user sees.
        setState('ready', 'The movie was not opened because the current review has unsaved edits.');
        return;
      }
      setState('empty', structured.nextStep ?? 'No tracking result is loaded yet.');
      return;
    }

    const app = appHandle;
    if (!app) throw new Error('The app bridge is not connected.');
    setState('loading', 'Loading tracking data…');
    const { bundle, verification } = await fetchBundle(app, structured.bundle, sequence);
    if (sequence !== loadSequence) return;
    // Only a completed digest check is a verification. `'unavailable'` means
    // nothing checked these bytes, and the viewer's policy for that is
    // view-only — it must reach that state as a boolean `false`, not as a
    // truthy string, because the flag is read as a trust decision.
    const identityVerified = verification === 'verified';
    runtime.update(bundle, undefined, { identityVerified });
    // Set only after the bundle is on screen, so a save cannot be answered with
    // the id of a result the user is not looking at.
    if (mountedResultId(runtime) !== bundleResultId(bundle)) {
      // `mount()` can keep the previous instance when it would otherwise
      // discard unsaved edits. Do not retarget saves or clear the bridge's
      // status in that case; the visible result is still the old one.
      setState('ready', 'The new result was not loaded because the current review has unsaved edits.');
      return;
    }
    currentBundleId = structured.bundle.id;
    if (identityVerified) {
      setState('ready');
    } else {
      // Said out loud rather than left to the viewer's chip alone: the chip
      // explains the disabled buttons to someone who goes looking, and this is
      // what the host surfaces to someone who does not.
      setState(
        'ready',
        'This result could not be integrity-checked (no Web Crypto in this context), so it is displayed read-only.',
      );
    }
  } catch (error) {
    // Every failure is owned by the load sequence that produced it. In
    // particular, Web Crypto is asynchronous: an older digest can reject after
    // a newer result is already ready, and must not replace that newer state
    // with its stale error. Keep the explicit sentinel for the ordinary chunk
    // supersession path, and bind every other late failure by sequence too.
    if (sequence !== loadSequence || (error instanceof Error && error.message === 'superseded')) return;
    setState('error', error instanceof Error ? error.message : 'The tracking data could not be loaded.');
  }
}

export async function startBridge(): Promise<App> {
  const generation = ++bridgeGeneration;
  // Reconnect-capable hosts may invoke this more than once without replacing
  // the page. Remove the previous page-owned callbacks before installing the
  // new instance; its eventual teardown is guarded below, so it cannot
  // invalidate the replacement.
  if (saveListener) {
    window.removeEventListener('mtrack:save', saveListener);
    saveListener = null;
  }
  if (handshakeTimer !== null) {
    window.clearTimeout(handshakeTimer);
    handshakeTimer = null;
  }
  // Reset the mount flag so the new connection performs its own initial mount.
  mounted = false;
  // Invalidate the outgoing connection's chunk and digest work before it can publish a
  // result or retarget a save.
  loadSequence += 1;
  setState('connecting', 'Connecting to Claude Science…');
  const app = new App(
    { name: 'mtrack tracking viewer', version: MTRACK_VERSION },
    { availableDisplayModes: ['inline', 'fullscreen'] },
    { autoResize: false },
  );
  appHandle = app;
  // `connect()` never rejects when the host simply does not answer the
  // handshake, so without this the page would sit on "Connecting…" for good.
  // The attempt is left running — this only replaces the message.
  let connected = false;
  const watchdog = window.setTimeout(() => {
    if (connected || appHandle !== app || bridgeGeneration !== generation) return;
    setState(
      'error',
      'Claude Science did not answer the app handshake. Press Reconnect on the mtrack-local connector, or fully quit and reopen Claude Science.',
    );
  }, HANDSHAKE_WARN_MS);
  handshakeTimer = watchdog;
  app.ontoolresult = (params) => {
    if (appHandle !== app || bridgeGeneration !== generation) return;
    void applyToolResult(params as CallToolResult);
  };
  const onSave = (event: Event): void => {
    if (appHandle !== app || bridgeGeneration !== generation) return;
    handleSaveRequest((event as CustomEvent<SaveRequest>).detail);
  };
  saveListener = onSave;
  window.addEventListener('mtrack:save', onSave);
  app.onteardown = async () => {
    // A stale App may tear down after a replacement has already connected. It
    // owns only its own listener/watchdog and must not destroy the current
    // viewer or clear the current bundle's save route.
    if (saveListener === onSave) {
      window.removeEventListener('mtrack:save', onSave);
      saveListener = null;
    }
    if (handshakeTimer === watchdog) {
      window.clearTimeout(watchdog);
      handshakeTimer = null;
    }
    if (appHandle !== app || bridgeGeneration !== generation) return {};
    // Invalidate an in-flight chunk/digest load and make stale save events
    // harmless before releasing the viewer. A host may deliver teardown while
    // the page is still draining queued notifications.
    loadSequence += 1;
    currentBundleId = null;
    appHandle = null;
    mounted = false;
    const runtime = (window as MtrackWindow).mtrackViewer;
    try {
      runtime?.destroy?.();
    } catch {
      // Teardown must not throw back into the host.
    }
    return {};
  };
  try {
    await app.connect();
  } catch (error) {
    // Only the active connection can report a startup failure to the page.
    if (appHandle !== app || bridgeGeneration !== generation) return app;
    throw error;
  }
  // `connect()` may resolve after a newer reconnect has installed its App.
  // Do not publish a stale "Connected" state or start a mount promise for it.
  if (appHandle !== app || bridgeGeneration !== generation) return app;
  connected = true;
  if (handshakeTimer === watchdog) {
    window.clearTimeout(watchdog);
    handshakeTimer = null;
  }
  setState('empty', 'Connected. Call mt_view with a tracking result to display it.');
  // Mount early so the viewer can paint its own empty state before data arrives.
  void waitForRuntime().then(runtime => {
    if (appHandle !== app || bridgeGeneration !== generation) return;
    ensureMounted(runtime);
  }).catch((error: unknown) => {
    if (appHandle !== app || bridgeGeneration !== generation) return;
    setState('error', error instanceof Error ? error.message : 'The viewer bundle did not load.');
  });
  return app;
}

if (typeof window !== 'undefined' && window.parent !== window) {
  void startBridge().catch((error: unknown) => {
    setState('error', error instanceof Error ? error.message : 'Claude Science could not connect to the mtrack viewer.');
  });
} else if (typeof window !== 'undefined') {
  // Opened directly in a browser rather than embedded: still mount the viewer so
  // the page is inspectable during development.
  void waitForRuntime().then(runtime => {
    ensureMounted(runtime);
    setState('empty', 'Standalone preview — no Claude Science host is attached, so no tracking data can be fetched.');
  }).catch((error: unknown) => {
    setState('error', error instanceof Error ? error.message : 'The viewer bundle did not load.');
  });
}

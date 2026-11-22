#!/usr/bin/env node
/**
 * Build the MCP App page: the shell, plus the viewer bundle, plus the bridge,
 * inlined into one self-contained HTML file.
 *
 * The viewer lives elsewhere in this repository and is built separately.
 * Production builds require its current JS and CSS: silently packaging a
 * placeholder, or yesterday's viewer, produces a connector that installs cleanly
 * and then cannot do its one job. Set MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER=1 only
 * when deliberately building the explanatory placeholder for diagnosis.
 */

import { buildSync } from 'esbuild';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { viewerOverridePair } from './lib/viewer-build-environment.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const shellPath = join(connectorRoot, 'app', 'shell.html');
const bridgePath = join(connectorRoot, 'app', 'bridge.ts');
const outfile = join(connectorRoot, 'dist', 'mtrack-mcp-app.html');

/**
 * Where the viewer's build output may appear. `MTRACK_VIEWER_BUNDLE` /
 * `MTRACK_VIEWER_CSS` override the search entirely.
 */
const VIEWER_JS_CANDIDATES = [
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.js'),
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.iife.js'),
  join(repositoryRoot, 'viewer', 'dist', 'viewer.js'),
];
const VIEWER_CSS_CANDIDATES = [
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.css'),
  join(repositoryRoot, 'viewer', 'dist', 'viewer.css'),
];

const MAX_INLINE_BYTES = 24 * 1024 * 1024;
const PRIMARY_VIEWER_JS = VIEWER_JS_CANDIDATES[0];
const PRIMARY_VIEWER_CSS = VIEWER_CSS_CANDIDATES[0];
const ZOD_JITLESS_BANNER =
  'globalThis.__zod_globalConfig=Object.assign(globalThis.__zod_globalConfig||{},{jitless:true});';

function firstExisting(candidates) {
  for (const candidate of candidates) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
  }
  return null;
}

function resolveViewerAsset(configured, envName, candidates, label) {
  if (configured) {
    const path = resolve(configured);
    if (!existsSync(path) || !statSync(path).isFile()) {
      throw new Error(`${envName} points at a file that does not exist: ${path}`);
    }
    if (statSync(path).size > MAX_INLINE_BYTES) {
      throw new Error(`${label} is larger than ${MAX_INLINE_BYTES} bytes and will not be inlined: ${path}`);
    }
    return path;
  }
  const found = firstExisting(candidates);
  if (found && statSync(found).size > MAX_INLINE_BYTES) {
    throw new Error(`${label} is larger than ${MAX_INLINE_BYTES} bytes and will not be inlined: ${found}`);
  }
  return found;
}

/**
 * Prove the default dist assets are exactly what viewer/src builds today.
 *
 * A modification-time check lies after checkouts and archive extraction. The
 * viewer builder already computes a content hash over freshly bundled JS+CSS,
 * so compare that with the two files about to be embedded.
 */
function requireFreshDefaultViewer(viewerJsPath, viewerCssPath, hasExternalOverride) {
  if (hasExternalOverride) {
    return 'external override (freshness belongs to the supplied assets)';
  }
  if (resolve(viewerJsPath) !== resolve(PRIMARY_VIEWER_JS) ||
      resolve(viewerCssPath) !== resolve(PRIMARY_VIEWER_CSS)) {
    throw new Error(
      'Production builds require viewer/dist/mtrack-viewer.js and mtrack-viewer.css so their source freshness can be verified. ' +
      'Build them with "node viewer/build.mjs", or set both MTRACK_VIEWER_BUNDLE and MTRACK_VIEWER_CSS for an intentional external build.',
    );
  }
  const onDisk = createHash('sha256')
    .update(readFileSync(viewerJsPath, 'utf8'))
    .update(readFileSync(viewerCssPath, 'utf8'))
    .digest('hex')
    .slice(0, 16);
  let output;
  try {
    output = execFileSync(
      process.execPath,
      [join(repositoryRoot, 'viewer', 'build.mjs'), '--hash'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
    );
  } catch (error) {
    const detail = String(error?.stderr || error?.message || error).trim().split('\n')[0];
    throw new Error(`The viewer source does not build: ${detail}`);
  }
  const match = /^\s*hash\s+([0-9a-f]{16})\s*$/mu.exec(output);
  if (!match) {
    throw new Error('viewer/build.mjs --hash printed no content hash, so viewer freshness cannot be proved.');
  }
  if (match[1] !== onDisk) {
    throw new Error(
      `viewer/dist is stale (on-disk hash ${onDisk}, current source hash ${match[1]}). ` +
      'Run "node viewer/build.mjs" before building the connector.',
    );
  }
  return onDisk;
}

/** Neutralise a closing script tag inside inlined text so it cannot end the block early. */
function scriptSafe(text) {
  return text.replace(/<\/script/giu, '<\\/script');
}

function styleSafe(text) {
  return text.replace(/<\/style/giu, '\\3c /style');
}

function replaceMarker(html, marker, replacement) {
  if (!html.includes(marker)) throw new Error(`The app shell is missing its ${marker} marker.`);
  return html.replace(marker, () => replacement);
}

export function buildApp({
  shell = shellPath,
  bridge = bridgePath,
  out = outfile,
  allowDiagnosticPlaceholder =
    process.env.MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER?.trim() === '1',
} = {}) {
  const overrides = viewerOverridePair();
  if (!existsSync(shell)) throw new Error(`The app shell is missing at ${shell}.`);
  if (!existsSync(bridge)) throw new Error(`The MCP bridge is missing at ${bridge}.`);

  const bridgeJs = buildSync({
    entryPoints: [bridge],
    bundle: true,
    platform: 'browser',
    format: 'iife',
    target: ['es2022'],
    // Preserve dependency licence banners in the redistributed inline bundle.
    // dist/THIRD_PARTY_NOTICES.txt carries the corresponding full texts.
    legalComments: 'eof',
    minify: true,
    write: false,
    // Zod otherwise probes `new Function` and attempts generated object parsers.
    // Both violate a strict no-unsafe-eval CSP even when the caught probe falls
    // back successfully. This global is Zod's documented runtime switch and the
    // banner executes before any bundled module initialises.
    banner: { js: ZOD_JITLESS_BANNER },
  }).outputFiles[0].text;
  if (!bridgeJs.startsWith(ZOD_JITLESS_BANNER)) {
    throw new Error('The bridge build lost the Zod jitless banner; refusing a CSP-unsafe app.');
  }

  const foundViewerJs = resolveViewerAsset(
    overrides?.bundle,
    'MTRACK_VIEWER_BUNDLE',
    VIEWER_JS_CANDIDATES,
    'The viewer bundle',
  );

  /**
   * A bundle that exists is not necessarily a bundle this page can drive.
   *
   * The seam is `window.mtrackViewer = { mount, update }`. A viewer built only
   * for the standalone HTML artifact self-boots from an inline
   * `#mtrack-bundle` element instead, and inlining that here would produce a
   * page that looks built, renders its own "no bundle found" error into the
   * mount point, and leaves the bridge waiting for a global that never
   * arrives. So an incompatible bundle is not inlined at all, and the page
   * says which contract is missing.
   */
  const viewerJsText = foundViewerJs ? readFileSync(foundViewerJs, 'utf8') : null;
  const compatible = viewerJsText !== null && viewerJsText.includes('mtrackViewer');
  let viewerJsPath = compatible ? foundViewerJs : null;
  let viewerCssPath = compatible
    ? resolveViewerAsset(
        overrides?.css,
        'MTRACK_VIEWER_CSS',
        VIEWER_CSS_CANDIDATES,
        'The viewer stylesheet',
      )
    : null;
  let viewerState = compatible && viewerCssPath
    ? 'present'
    : foundViewerJs && !compatible ? 'incompatible' : 'missing';
  let viewerFreshness = null;
  let diagnosticReason = null;

  if (viewerState !== 'present') {
    const reason = !foundViewerJs
      ? `no viewer JavaScript bundle was found (searched ${VIEWER_JS_CANDIDATES.join(', ')})`
      : !compatible
        ? `the viewer bundle ${foundViewerJs} does not define window.mtrackViewer`
        : `no viewer stylesheet was found (searched ${VIEWER_CSS_CANDIDATES.join(', ')})`;
    if (!allowDiagnosticPlaceholder) {
      throw new Error(
        `Production MCP App build refused: ${reason}. Run "node viewer/build.mjs" first. ` +
        'Set MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER=1 only to build the explanatory diagnostic page.',
      );
    }
    // Never inline one half of the viewer in a diagnostic placeholder.
    diagnosticReason = reason;
    viewerJsPath = null;
    viewerCssPath = null;
  } else {
    try {
      viewerFreshness = requireFreshDefaultViewer(viewerJsPath, viewerCssPath, overrides !== null);
    } catch (error) {
      if (!allowDiagnosticPlaceholder) throw error;
      diagnosticReason = error instanceof Error ? error.message : String(error);
      viewerState = 'missing';
      viewerJsPath = null;
      viewerCssPath = null;
    }
  }

  let html = readFileSync(shell, 'utf8');
  html = replaceMarker(
    html,
    '<!--MTRACK_VIEWER_CSS-->',
    viewerCssPath ? `<style data-mtrack-viewer-css>\n${styleSafe(readFileSync(viewerCssPath, 'utf8'))}\n</style>` : '',
  );
  html = replaceMarker(
    html,
    '<!--MTRACK_VIEWER_JS-->',
    viewerJsPath && viewerJsText ? `<script data-mtrack-viewer-bundle>\n${scriptSafe(viewerJsText)}\n</script>` : '',
  );
  html = replaceMarker(html, '<!--MTRACK_BRIDGE-->', `<script data-mtrack-bridge>\n${scriptSafe(bridgeJs)}\n</script>`);
  html = html.replace('data-mtrack-viewer="missing"', `data-mtrack-viewer="${viewerState}"`);

  // The CSP allowlists are empty, so any surviving external reference would be a
  // silent blocked request at runtime. Fail the build instead.
  const externalReference = /(?:src|href)\s*=\s*["'](?!#)(?:[a-z]+:)?\/\//iu.exec(html);
  if (externalReference) {
    throw new Error(`The app page must not reference an external host: ${externalReference[0]}`);
  }
  for (const marker of ['id="mtrack-root"', 'data-mtrack-bridge', 'mtrack.mcp.chunk.v1']) {
    if (!html.includes(marker)) throw new Error(`The built app page is missing ${marker}.`);
  }

  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, html);
  return {
    out,
    bytes: Buffer.byteLength(html, 'utf8'),
    sha256: createHash('sha256').update(html, 'utf8').digest('hex'),
    viewerState,
    viewerJsPath,
    viewerCssPath,
    foundViewerJs,
    viewerFreshness,
    diagnosticPlaceholder: viewerState !== 'present',
    diagnosticReason,
  };
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  try {
    const result = buildApp();
    process.stdout.write(`Wrote MCP App ${result.out} (${result.bytes} bytes, sha256 ${result.sha256.slice(0, 12)}…)\n`);
    if (result.viewerState === 'present') {
      process.stdout.write(`  viewer bundle: ${result.viewerJsPath}\n`);
      process.stdout.write(`  viewer stylesheet: ${result.viewerCssPath ?? 'none (bundle carries its own styles)'}\n`);
      process.stdout.write(`  viewer freshness: ${result.viewerFreshness}\n`);
    } else if (result.viewerState === 'incompatible') {
      process.stdout.write(`  viewer bundle: INCOMPATIBLE — ${result.foundViewerJs}\n`);
      process.stdout.write('    it does not define window.mtrackViewer, so it was NOT inlined; the page explains this.\n');
      process.stdout.write('    the seam is: window.mtrackViewer = { mount(rootEl, bundle), update(bundle) }\n');
    } else {
      process.stdout.write('  viewer bundle: NOT FOUND — wrote the placeholder page.\n');
      if (result.diagnosticReason) process.stdout.write(`    reason: ${result.diagnosticReason}\n`);
      process.stdout.write(`    searched: ${VIEWER_JS_CANDIDATES.join(', ')}\n`);
      process.stdout.write('    build the viewer, then re-run this script. Set both MTRACK_VIEWER_BUNDLE and MTRACK_VIEWER_CSS to use another build.\n');
    }
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

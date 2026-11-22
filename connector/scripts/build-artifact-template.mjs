#!/usr/bin/env node
/**
 * Build the standalone HTML artifact template.
 *
 * This is the second, independent delivery path: one file with the viewer
 * inlined and an empty data slot that `mt_export_viewer` fills at call time.
 * The host stores the result as an ordinary `text/html` artifact, so it does not
 * depend on the host mounting an MCP App.
 *
 * The page mirrors `mtrack.viewer.write_html`'s template exactly — same
 * `#mtrack-root`, same `<script type="application/json" id="mtrack-bundle">`,
 * same `<meta name="mtrack-title">`, same empty `data:` favicon so the file
 * makes no network request at all. One difference: an extra
 * `<meta name="mtrack-artifact-build">` carrying the SHA-256 of the template, so
 * the runtime can refuse a template that does not match the build it expects.
 *
 * Unlike the MCP App page, this template requires the viewer bundle to exist
 * and to match viewer/src. A production build fails when either is false.
 * MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER=1 retains the old no-output diagnostic
 * mode for deliberately investigating an incomplete checkout.
 */

import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { viewerOverridePair } from './lib/viewer-build-environment.mjs';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repositoryRoot = resolve(connectorRoot, '..');
const outfile = join(connectorRoot, 'dist', 'mtrack-viewer-artifact.html');

const VIEWER_JS_CANDIDATES = [
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.js'),
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.iife.js'),
  join(repositoryRoot, 'viewer', 'dist', 'viewer.js'),
];
const VIEWER_CSS_CANDIDATES = [
  join(repositoryRoot, 'viewer', 'dist', 'mtrack-viewer.css'),
  join(repositoryRoot, 'viewer', 'dist', 'viewer.css'),
];
const PRIMARY_VIEWER_JS = VIEWER_JS_CANDIDATES[0];
const PRIMARY_VIEWER_CSS = VIEWER_CSS_CANDIDATES[0];

function firstExisting(candidates) {
  for (const candidate of candidates) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
  }
  return null;
}

function resolveAsset(configured, envName, candidates) {
  if (configured) {
    const path = resolve(configured);
    if (!existsSync(path) || !statSync(path).isFile()) {
      throw new Error(`${envName} points at a file that does not exist: ${path}`);
    }
    return path;
  }
  return firstExisting(candidates);
}

function requireFreshDefaultViewer(viewerJsPath, viewerCssPath, hasExternalOverride) {
  if (hasExternalOverride) {
    return 'external override';
  }
  if (resolve(viewerJsPath) !== resolve(PRIMARY_VIEWER_JS) ||
      resolve(viewerCssPath) !== resolve(PRIMARY_VIEWER_CSS)) {
    throw new Error(
      'Production artifact builds require viewer/dist/mtrack-viewer.js and mtrack-viewer.css so freshness can be verified.',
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
  if (!match) throw new Error('viewer/build.mjs --hash printed no content hash.');
  if (match[1] !== onDisk) {
    throw new Error(
      `viewer/dist is stale (on-disk hash ${onDisk}, current source hash ${match[1]}). ` +
      'Run "node viewer/build.mjs" before building the connector.',
    );
  }
  return onDisk;
}

const scriptSafe = text => text.replace(/<\/script/giu, '<\\/script');
const styleSafe = text => text.replace(/<\/style/giu, '\\3c /style');

export function buildArtifactTemplate({
  out = outfile,
  allowDiagnosticPlaceholder =
    process.env.MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER?.trim() === '1',
} = {}) {
  const overrides = viewerOverridePair();
  const viewerJsPath = resolveAsset(overrides?.bundle, 'MTRACK_VIEWER_BUNDLE', VIEWER_JS_CANDIDATES);
  if (!viewerJsPath) {
    if (!allowDiagnosticPlaceholder) {
      throw new Error(
        'Production artifact build refused: no viewer bundle found. Run "node viewer/build.mjs" first. ' +
        'Set MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER=1 only for an intentional diagnostic build.',
      );
    }
    if (existsSync(out)) rmSync(out);
    return { built: false, out, reason: 'no viewer bundle found', searched: VIEWER_JS_CANDIDATES };
  }
  const viewerCssPath = resolveAsset(overrides?.css, 'MTRACK_VIEWER_CSS', VIEWER_CSS_CANDIDATES);
  if (!viewerCssPath) {
    if (!allowDiagnosticPlaceholder) {
      throw new Error(
        'Production artifact build refused: no viewer stylesheet found. Run "node viewer/build.mjs" first.',
      );
    }
    if (existsSync(out)) rmSync(out);
    return { built: false, out, reason: 'no viewer stylesheet found', searched: VIEWER_CSS_CANDIDATES };
  }
  let freshness;
  try {
    freshness = requireFreshDefaultViewer(viewerJsPath, viewerCssPath, overrides !== null);
  } catch (error) {
    if (!allowDiagnosticPlaceholder) throw error;
    if (existsSync(out)) rmSync(out);
    return {
      built: false,
      out,
      reason: error instanceof Error ? error.message : String(error),
      searched: VIEWER_JS_CANDIDATES,
    };
  }
  const js = readFileSync(viewerJsPath, 'utf8');

  // The self-boot contract the viewer already implements. Without it the page
  // would inline a viewer that never runs.
  for (const marker of ['mtrack-bundle', 'mtrack-root']) {
    if (!js.includes(marker)) {
      throw new Error(
        `The viewer bundle at ${viewerJsPath} does not reference #${marker}, so it will not boot from an inlined bundle.`,
      );
    }
  }

  const css = viewerCssPath ? readFileSync(viewerCssPath, 'utf8') : '';
  const body = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; font-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="mtrack-title" content="mtrack tracking">
<meta name="mtrack-artifact-build" content="__MTRACK_ARTIFACT_BUILD__">
<title>mtrack tracking</title>
<!-- An empty data: icon. Without it the browser issues a /favicon.ico request,
     which would be the one network access an otherwise offline file makes. -->
<link rel="icon" href="data:,">
<style>
${styleSafe(css)}
</style>
</head>
<body>
<div id="mtrack-root"></div>
<script type="application/json" id="mtrack-bundle"></script>
<script>
${scriptSafe(js)}
</script>
</body>
</html>
`;

  // The build id is the hash of the template with the placeholder still in it,
  // so it identifies the viewer code and page shape, not the data.
  const buildId = createHash('sha256').update(body, 'utf8').digest('hex');
  const html = body.replace('__MTRACK_ARTIFACT_BUILD__', buildId);

  const external = /(?:src|href)\s*=\s*["'](?!#|data:)(?:[a-z]+:)?\/\//iu.exec(html);
  if (external) {
    throw new Error(`The artifact template must not reference an external host: ${external[0]}`);
  }
  for (const directive of ["connect-src 'none'", "object-src 'none'", "base-uri 'none'"]) {
    if (!html.includes(directive)) throw new Error(`The artifact template CSP is missing ${directive}.`);
  }

  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, html);
  return {
    built: true,
    out,
    bytes: Buffer.byteLength(html, 'utf8'),
    buildId,
    viewerJsPath,
    viewerCssPath,
    freshness,
  };
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  try {
    const result = buildArtifactTemplate();
    if (result.built) {
      process.stdout.write(`Wrote artifact template ${result.out} (${result.bytes} bytes, build ${result.buildId.slice(0, 12)}…)\n`);
      process.stdout.write(`  viewer bundle: ${result.viewerJsPath}\n`);
      process.stdout.write(`  viewer stylesheet: ${result.viewerCssPath ?? 'none (bundle carries its own styles)'}\n`);
      process.stdout.write(`  viewer freshness: ${result.freshness}\n`);
    } else {
      process.stdout.write('Artifact template: NOT BUILT — no viewer bundle found.\n');
      process.stdout.write(`  searched: ${result.searched.join(', ')}\n`);
      process.stdout.write('  mt_export_viewer will report this at call time. Build the viewer, then re-run.\n');
    }
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

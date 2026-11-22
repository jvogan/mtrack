#!/usr/bin/env node
/**
 * stdio entry point for the mtrack Claude Science connector.
 *
 * stdout belongs to the JSON-RPC transport and nothing else — every diagnostic
 * goes to stderr, and only when `MTRACK_MCP_TRACE=1`. Trace lines carry counters
 * and names, never a path or any document content.
 */

import { statSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';

import { createMtrackServer, type MtrackTraceEvent } from './server.js';
import { jobsSettled, stopAllJobs } from './batch.js';
import { MTRACK_LIMITS } from './limits.js';
import { setViewerPageTemplateBytes } from './python.js';
import { MTRACK_VERSION } from './version.js';

/**
 * The repository root. `MTRACK_ROOT` is set by the launcher; the fallback walks
 * up from this file's built location (`<root>/connector/dist/…`).
 */
function repositoryRoot(): string {
  const configured = process.env['MTRACK_ROOT']?.trim();
  if (configured) return resolve(configured);
  return resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
}

function viewerHtmlPath(root: string): string {
  const configured = process.env['MTRACK_APP_HTML']?.trim();
  return configured ? resolve(configured) : join(root, 'connector', 'dist', 'mtrack-mcp-app.html');
}

function artifactTemplatePath(root: string): string {
  const configured = process.env['MTRACK_ARTIFACT_HTML']?.trim();
  return configured ? resolve(configured) : join(root, 'connector', 'dist', 'mtrack-viewer-artifact.html');
}

const root = repositoryRoot();
const appPath = viewerHtmlPath(root);
const templatePath = artifactTemplatePath(root);
try { setViewerPageTemplateBytes(statSync(templatePath).size); } catch { setViewerPageTemplateBytes(null); }
const tracing = process.env['MTRACK_MCP_TRACE'] === '1';

const trace = (event: MtrackTraceEvent): void => {
  if (!tracing) return;
  const fields = [
    event.event,
    event.tool ? `tool=${event.tool}` : '',
    event.status ? `status=${event.status}` : '',
    event.durationMs === undefined ? '' : `ms=${event.durationMs}`,
    event.bytes === undefined ? '' : `bytes=${event.bytes}`,
    event.errorName ? `error=${event.errorName}` : '',
  ].filter(Boolean).join(' ');
  process.stderr.write(`[mtrack] ${fields}\n`);
};

const server = createMtrackServer({
  version: MTRACK_VERSION,
  root,
  readViewerHtml: async () => {
    try {
      return await readFile(appPath, 'utf8');
    } catch {
      throw new Error(
        `The mtrack MCP App page is missing at ${appPath}. Run "npm run build" inside connector/ and reconnect the connector in Claude Science.`,
      );
    }
  },
  readArtifactTemplate: async () => {
    try {
      return await readFile(templatePath, 'utf8');
    } catch {
      throw new Error(
        `The standalone viewer template is missing at ${templatePath}. It is built from viewer/dist — build the viewer, then run "npm run build" inside connector/. Until then, mtrack.viewer.write_html(res, path) in a python cell writes the same self-contained page directly.`,
      );
    }
  },
  trace,
});

await server.connect(new StdioServerTransport(
  process.stdin,
  process.stdout,
  { maxBufferSize: MTRACK_LIMITS.maxStdioRequestBytes },
));

// Long calls run as jobs that outlive their call (batch.ts), each Python
// process in its own process group. Once the host closes stdin or signals the
// connector, nothing can collect a job's reply, so stop them all first.
process.stdin.once('end', () => { stopAllJobs(); });
process.stdin.once('close', () => { stopAllJobs(); });
for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP'] as const) {
  process.once(signal, () => {
    stopAllJobs();
    // Up to the hard kill a stubborn Python process gets (5 s, python.ts),
    // then the signal ends the process as it would have: the listener is gone.
    void jobsSettled(6_000).then(() => {
      try { process.kill(process.pid, signal); } catch { process.exit(1); }
    });
  });
}

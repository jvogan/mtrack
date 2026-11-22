#!/usr/bin/env node
/**
 * Register the mtrack connector with Claude Science.
 *
 * Touches exactly two files, both shared with other projects:
 *   ~/.claude-science/mcp/local-mcp.json   — adds one server named mtrack-local
 *   ~/.claude-science/config.toml          — adds this checkout to the sandbox
 *
 * Every other server entry, every other sandbox path, and every unrelated
 * setting is preserved. Both files are backed up (mode 0600) before any change
 * and replaced atomically. Running the command twice changes nothing the second
 * time.
 */

import { realpathSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import {
  DEFAULT_CONFIG_TOML_PATH,
  DEFAULT_LOCAL_MCP_PATH,
  MTRACK_CONNECTOR_NAME,
  connectorPaths,
  commitLocalMcpConfigPlan,
  commitSandboxGrantPlan,
  describeServerMismatch,
  desiredServerEntry,
  planLocalMcpConfigFile,
  planSandboxGrantFile,
  preflightConnectorFiles,
  readLocalMcpConfig,
  rollbackConfigurationPlan,
  sandboxGrantPresent,
  serverMatches,
} from './lib/claude-science-config.mjs';
import { MTRACK_PYTHON_ENV, resolveInterpreter } from './lib/python-env.mjs';

const connectorRoot = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), '..');
const repositoryRoot = resolve(connectorRoot, '..');

function usage() {
  return `Register the local mtrack connector with Claude Science.

Usage:
  node connector/scripts/install-local.mjs [options]

Options:
  --check          Report the build, registration, and config.toml read path. Writes nothing.
  --remove         Remove only the registration and config.toml read-path entry.
  --dry-run        Validate and report the change without writing.
  --no-sandbox     Leave config.toml alone; add [sandbox] user_read_paths yourself.
  --config <path>  Alternate local-mcp.json path (for testing).
  --toml <path>    Alternate config.toml path (for testing).
  --help

Existing connectors and sandbox paths are preserved. A timestamped mode-0600
backup is written beside each file before it changes.

A separate host-folder mount is also required: in Claude Science, ask the
assistant to call request_host_access on the repository folder with mode "rw",
then approve the permission prompt. This script cannot grant or verify that
mount, and the mount does not replace user_read_paths.
`;
}

export function parseArgs(argv) {
  const options = {
    mode: 'install',
    dryRun: false,
    sandbox: true,
    mcpPath: DEFAULT_LOCAL_MCP_PATH,
    tomlPath: DEFAULT_CONFIG_TOML_PATH,
    help: false,
  };
  let selected = null;
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--help' || arg === '-h') { options.help = true; continue; }
    if (arg === '--dry-run') { options.dryRun = true; continue; }
    if (arg === '--no-sandbox') { options.sandbox = false; continue; }
    if (arg === '--check' || arg === '--remove') {
      if (selected) throw new Error(`${arg} cannot be combined with ${selected}`);
      selected = arg;
      options.mode = arg === '--check' ? 'check' : 'remove';
      continue;
    }
    if (arg === '--config' || arg === '--toml') {
      const value = argv[index + 1];
      if (!value || value.startsWith('--')) throw new Error(`${arg} requires a path`);
      index += 1;
      if (arg === '--config') options.mcpPath = resolve(value);
      else options.tomlPath = resolve(value);
      continue;
    }
    throw new Error(`Unknown option: ${arg}`);
  }
  if (options.mode === 'check' && options.dryRun) throw new Error('--dry-run is not meaningful with --check');
  if (options.sandbox && options.mcpPath === options.tomlPath) {
    throw new Error('--config and --toml must name two different files');
  }
  return options;
}

const ok = '✓';
const bad = '✗';
const info = '•';

function reportNextSteps(paths) {
  process.stdout.write('\n  Next, in this order:\n');
  process.stdout.write('    1. In Claude Science, ask the assistant to call request_host_access on\n');
  process.stdout.write(`       ${paths.root} with mode "rw", then approve the permission prompt.\n`);
  process.stdout.write('       This host-folder mount is separate from config.toml, and this script\n');
  process.stdout.write('       cannot verify it.\n');
  process.stdout.write('    2. Fully quit Claude Science (Cmd-Q). The connector and permissions\n');
  process.stdout.write('       are read at startup.\n');
  process.stdout.write('    3. Reopen it and open Customize -> Connectors -> mtrack-local.\n');
  process.stdout.write('    4. Press Reconnect if the tools are not listed yet.\n');
  process.stdout.write('    5. Expect the model-facing tools: mt_view, mt_export_viewer,\n');
  process.stdout.write('       mt_summarize, mt_dataset_catalog, mt_track, mt_kymograph,\n');
  process.stdout.write('       mt_apply_kymograph_review, mt_regions, mt_review_gallery,\n');
  process.stdout.write('       mt_read_review_sheet, mt_marks, mt_look, mt_curation_add_ops, mt_curation_review,\n');
  process.stdout.write('       mt_curation_select, mt_stats_table, mt_suggest, mt_check, mt_methods,\n');
  process.stdout.write('       mt_apply_curation, mt_save_curation, mt_demo_menu, mt_demo,\n');
  process.stdout.write('       mt_synth, mt_track_many, mt_track_planes, mt_import_tracks, mt_export,\n');
  process.stdout.write('       mt_columns, mt_compare and mt_open_movie. mt_viewer_chunk is\n');
  process.stdout.write('       app-visible transport only.\n');
  process.stdout.write(`\n  Checkout: ${paths.root}\n`);
}

export function run(options) {
  if (options.help) {
    process.stdout.write(usage());
    return { ok: true };
  }

  const interpreter = resolveInterpreter(process.env, repositoryRoot);
  const paths = connectorPaths(repositoryRoot);
  const desired = desiredServerEntry(repositoryRoot, {
    ...(interpreter.ok ? { pythonBinary: interpreter.path } : {}),
  });

  if (options.mode !== 'remove') {
    preflightConnectorFiles(repositoryRoot, { requireBuild: true });
    process.stdout.write(`${ok} built connector files present\n`);
    process.stdout.write(`    server: ${paths.server}\n`);
    process.stdout.write(`    app:    ${paths.app}\n`);
    if (!interpreter.ok) {
      process.stdout.write(`${info} ${MTRACK_PYTHON_ENV} not resolvable yet (${interpreter.reason} at ${interpreter.path});\n`);
      process.stdout.write('    mt_view and mt_summarize work without it; mt_track needs it.\n');
    }
  }

  if (options.mode === 'check') {
    const document = readLocalMcpConfig(options.mcpPath);
    const existing = document.config.servers.find(server => server?.name === MTRACK_CONNECTOR_NAME);
    const grant = options.sandbox
      ? sandboxGrantPresent(repositoryRoot, options.tomlPath)
      : null;
    let failed = false;

    if (serverMatches(existing, desired)) {
      process.stdout.write(`${ok} ${MTRACK_CONNECTOR_NAME} is registered in ${options.mcpPath}\n`);
    } else {
      failed = true;
      process.stdout.write(`${bad} ${MTRACK_CONNECTOR_NAME} registration needs attention in ${options.mcpPath}\n`);
      process.stdout.write(`    mismatched: ${describeServerMismatch(existing, desired).join(', ')}\n`);
    }
    process.stdout.write(`${info} other connectors preserved: ${
      document.config.servers.filter(server => server?.name !== MTRACK_CONNECTOR_NAME).map(server => server?.name).join(', ') || 'none'
    }\n`);

    if (grant?.ok) {
      process.stdout.write(`${ok} config.toml user_read_paths entry present for ${paths.root}\n`);
    } else if (grant) {
      failed = true;
      process.stdout.write(`${bad} config.toml user_read_paths entry missing: ${grant.reason}\n`);
      process.stdout.write(`    add ${paths.root} to [sandbox] user_read_paths, or re-run without --check.\n`);
    } else {
      process.stdout.write(`${info} config.toml sandbox grant not checked (--no-sandbox).\n`);
    }
    process.stdout.write('    The separate host-folder mount cannot be checked here. In Claude Science, ask the assistant to call request_host_access on the repository folder with mode "rw", then approve the permission prompt.\n');
    if (grant) {
      process.stdout.write(`${info} config.toml sandbox paths now: ${grant.paths.length === 0 ? 'none' : grant.paths.join(', ')}\n`);
    }
    return { ok: !failed };
  }

  // Plan and parse both shared configuration files before either can change.
  // This makes a malformed TOML document a clean preflight failure rather than
  // a half-installed connector.
  const mcpPlan = planLocalMcpConfigFile({
    configPath: options.mcpPath,
    desired,
    mode: options.mode,
  });
  const grantPlan = options.sandbox
    ? planSandboxGrantFile({
        configPath: options.tomlPath,
        repositoryRoot,
        mode: options.mode === 'remove' ? 'remove' : 'add',
      })
    : null;

  const attempted = [];
  let mcpResult;
  let grant;
  try {
    if (mcpPlan.changed && !options.dryRun) attempted.push(mcpPlan);
    mcpResult = commitLocalMcpConfigPlan(mcpPlan, { dryRun: options.dryRun });
    if (grantPlan !== null) {
      if (grantPlan.changed && !options.dryRun) attempted.push(grantPlan);
      grant = commitSandboxGrantPlan(grantPlan, { dryRun: options.dryRun });
    }
  } catch (error) {
    const rollbackFailures = [];
    for (const plan of attempted.reverse()) {
      try {
        rollbackConfigurationPlan(plan);
      } catch (rollbackError) {
        rollbackFailures.push(
          `${plan.configPath}: ${rollbackError instanceof Error ? rollbackError.message : rollbackError}`,
        );
      }
    }
    const cause = error instanceof Error ? error.message : String(error);
    if (rollbackFailures.length > 0) {
      throw new Error(
        `Configuration update only partially completed. Automatic rollback could not safely restore: ${rollbackFailures.join('; ')}. `
        + `Inspect those exact files and their .before-mtrack-* backups. Original failure: ${cause}`,
      );
    }
    throw new Error(`Configuration update failed; every committed file was restored. Original failure: ${cause}`);
  }

  const verb = options.mode === 'remove' ? 'removal' : 'registration';
  if (!mcpResult.changed) {
    process.stdout.write(`${ok} ${MTRACK_CONNECTOR_NAME} ${verb} already up to date in ${mcpResult.configPath}\n`);
  } else if (options.dryRun) {
    process.stdout.write(`${ok} ${MTRACK_CONNECTOR_NAME} ${verb} passed dry-run validation; nothing written\n`);
  } else {
    process.stdout.write(`${ok} ${MTRACK_CONNECTOR_NAME} ${verb} written atomically to ${mcpResult.configPath}\n`);
    if (mcpResult.backupPath) process.stdout.write(`    backup: ${mcpResult.backupPath}\n`);
  }
  const remaining = mcpResult.config.servers.map(server => server?.name);
  process.stdout.write(`${info} servers now: ${remaining.join(', ') || 'none'}\n`);

  if (options.sandbox) {
    if (!grant) throw new Error('Internal error: sandbox plan was not committed');
    if (!grant.changed) {
      process.stdout.write(`${ok} config.toml read-path grant already ${options.mode === 'remove' ? 'absent' : 'present'} in ${grant.configPath}\n`);
    } else if (!grant.wrote) {
      process.stdout.write(`${ok} config.toml read-path change passed dry-run validation; nothing written\n`);
    } else {
      process.stdout.write(`${ok} config.toml read-path grant ${options.mode === 'remove' ? 'removed from' : 'merged into'} ${grant.configPath}\n`);
      if (grant.backupPath) process.stdout.write(`    backup: ${grant.backupPath}\n`);
    }
    process.stdout.write(`${info} config.toml sandbox paths before: ${grant.before.length === 0 ? 'none' : grant.before.join(', ')}\n`);
    process.stdout.write(`${info} config.toml sandbox paths after:  ${grant.paths.length === 0 ? 'none' : grant.paths.join(', ')}\n`);
  } else {
    process.stdout.write(`${info} config.toml untouched (--no-sandbox). Add ${paths.root} to [sandbox] user_read_paths yourself.\n`);
    process.stdout.write('    A separate host-folder mount is also required: in Claude Science, ask the assistant to call request_host_access on the repository folder with mode "rw", then approve the permission prompt.\n');
  }

  if (options.mode === 'install' && !options.dryRun) reportNextSteps(paths);
  return { ok: true };
}

// Node reports the symlink-resolved path in import.meta.url unless it runs with
// --preserve-symlinks-main, which keeps the path as given. Compare the entry
// point as given first, then its real path, so both starts run the script. A
// mismatch exits 0 without output.
function isMain() {
  const entry = process.argv[1];
  if (!entry) return false;
  const given = resolve(entry);
  if (pathToFileURL(given).href === import.meta.url) return true;
  try {
    return pathToFileURL(realpathSync(given)).href === import.meta.url;
  } catch {
    return false;
  }
}

if (isMain()) {
  try {
    const result = run(parseArgs(process.argv.slice(2)));
    if (!result.ok) process.exitCode = 1;
  } catch (error) {
    process.stderr.write(`${bad} ${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}

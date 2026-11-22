import { existsSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const INSTALL_PLAYWRIGHT =
  'npm --prefix connector ci && npm --prefix connector exec -- playwright install chromium';

async function importPlaywright(entry) {
  const loaded = await import(entry);
  // Normalize Playwright's CommonJS default export and its ESM named browser exports.
  return loaded.chromium ? loaded : loaded.default || loaded;
}

function browserExecutable(module) {
  try {
    return module?.chromium?.executablePath?.() || null;
  } catch {
    return null;
  }
}

/**
 * Load Playwright from development-only locations. The connector pins it as a
 * development dependency, but neither the viewer nor the plugin ships it.
 *
 * Resolution is deliberately caller-relative: connector/app-smoke.mjs must see
 * connector/node_modules, while viewer scripts must see a package installed
 * beside the caller. MTRACK_PLAYWRIGHT is strict when reached. Viewer scripts
 * finally use the connector's declared development dependency, resolved from a
 * repository-relative package file; no machine-specific checkout is consulted.
 */
export async function loadPlaywright(callerUrl) {
  const require = createRequire(callerUrl);
  let localEntry = null;
  try {
    localEntry = require.resolve('playwright');
  } catch (error) {
    if (error?.code !== 'MODULE_NOT_FOUND') throw error;
  }
  if (localEntry) {
    const module = await importPlaywright(pathToFileURL(localEntry).href);
    const executable = browserExecutable(module);
    if (executable && existsSync(executable)) {
      return {
        module,
        from: `playwright (resolved locally at ${localEntry})`,
      };
    }
  }

  if (Object.hasOwn(process.env, 'MTRACK_PLAYWRIGHT')) {
    const configured = process.env.MTRACK_PLAYWRIGHT.trim();
    if (!configured) {
      return {
        module: null,
        reason: 'MTRACK_PLAYWRIGHT is set but empty',
      };
    }
    const entry = configured.startsWith('file:')
      ? fileURLToPath(configured)
      : resolve(process.cwd(), configured);
    if (!existsSync(entry)) {
      return {
        module: null,
        reason: `MTRACK_PLAYWRIGHT does not exist: ${entry}`,
      };
    }
    const module = await importPlaywright(pathToFileURL(entry).href);
    const executable = browserExecutable(module);
    if (!executable || !existsSync(executable)) {
      return {
        module: null,
        reason: `MTRACK_PLAYWRIGHT resolved, but its Chromium executable is missing: ${executable || '(unknown path)'}`,
      };
    }
    return {
      module,
      from: `MTRACK_PLAYWRIGHT (${entry})`,
    };
  }

  const connectorRequire = createRequire(
    new URL('../../connector/package.json', import.meta.url),
  );
  let connectorEntry = null;
  try {
    connectorEntry = connectorRequire.resolve('playwright');
  } catch (error) {
    if (error?.code !== 'MODULE_NOT_FOUND') throw error;
  }
  if (connectorEntry && connectorEntry !== localEntry) {
    const module = await importPlaywright(pathToFileURL(connectorEntry).href);
    const executable = browserExecutable(module);
    if (executable && existsSync(executable)) {
      return {
        module,
        from: `connector development dependency (${connectorEntry})`,
      };
    }
    return {
      module: null,
      reason: `the connector's Playwright package was found, but its Chromium executable is missing (${executable || 'unknown path'})`,
    };
  }
  return {
    module: null,
    reason: localEntry || connectorEntry
      ? 'playwright is installed, but its Chromium executable is missing'
      : 'playwright is not installed beside the caller or in connector/node_modules',
  };
}

/**
 * A missing browser is a coverage gap, not a passing gate. Exit 3 distinguishes
 * it from a failed assertion; --allow-skip is the only way to accept the gap.
 */
export function noBrowser({ label, reason, allowSkip, gap }) {
  process.stdout.write(
    `${label}: SKIPPED (${reason})\n`
    + `  install a browser to run it: ${INSTALL_PLAYWRIGHT}\n`,
  );
  if (allowSkip) process.exit(0);
  process.stderr.write(
    `  ${gap}\n`
    + '  pass --allow-skip to accept that gap and exit 0.\n',
  );
  process.exit(3);
}

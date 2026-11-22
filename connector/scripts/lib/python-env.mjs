/**
 * Interpreter resolution for the install and doctor scripts.
 *
 * Deliberately a second implementation of what `src/python.ts` does, so the
 * doctor can disagree with the server rather than share its bugs. The doctor
 * prints the path it resolved *and* the path recorded in the connector registry;
 * if those two ever diverge, the table says so.
 */

import { spawnSync } from 'node:child_process';
import {
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  statSync,
} from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { delimiter, isAbsolute, join, resolve } from 'node:path';

import { isolatedPythonCodeArgv } from './python-safe-path.mjs';

export const MTRACK_PYTHON_ENV = 'MTRACK_PYTHON';

/**
 * The Python project declares distributions, while an interpreter probe must
 * import their top-level modules. Keep the translation explicit: PyPI names
 * are not import names (notably pillow/PIL and scikit-image/skimage).
 */
export const RUNTIME_IMPORT_PROVIDERS = Object.freeze({
  imageio: 'imageio',
  matplotlib: 'matplotlib',
  numpy: 'numpy',
  pandas: 'pandas',
  pillow: 'PIL',
  scipy: 'scipy',
  'scikit-image': 'skimage',
  tifffile: 'tifffile',
});

/** The conda environment Claude Science already provides for this project. */
export const DEFAULT_MTRACK_PYTHON = join(
  homedir(),
  '.claude-science',
  'conda',
  'envs',
  'mt-track',
  'bin',
  'python',
);

export function defaultPythonPath(root) {
  return join(root, 'python', 'src');
}

const READY_LINE = 'MTRACK_DOCTOR_PYTHON_READY';
const MAX_PROBE_BYTES = 16 * 1024;
const PROBE_TIMEOUT_MS = 5_000;
const DISCOVERY_BUDGET_MS = 20_000;
const MAX_PATH_CHARS = 4096;
const FORWARDED_DATA_PATHS = [
  'MTRACK_DATA_HOME',
  'MTRACK_DATA_DIR',
  'MTRACK_DEMO_CACHE',
];

function normalizedDistribution(name) {
  return name.replace(/[-_.]+/gu, '-').toLowerCase();
}

function declaredRuntimeDependencies(root) {
  const path = join(root, 'python', 'pyproject.toml');
  let text;
  try {
    text = readFileSync(path, 'utf8');
  } catch (error) {
    throw new Error(
      `Cannot read the Python runtime dependency declaration at ${path}: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
  // The project dependency array is deliberately a small, explicit TOML list.
  // Capture only that array, not the later optional-dependencies arrays.
  const match = /^\s*dependencies\s*=\s*\[([\s\S]*?)\]/mu.exec(text);
  if (!match) {
    throw new Error(`python/pyproject.toml has no readable [project].dependencies array at ${path}`);
  }
  const requirements = [...match[1].matchAll(/["']([^"']+)["']/gu)].map(item => item[1]);
  if (requirements.length === 0) {
    throw new Error(`python/pyproject.toml declares no unconditional runtime dependencies at ${path}`);
  }
  const names = requirements.map(requirement => {
    const name = /^\s*([A-Za-z0-9][A-Za-z0-9._-]*)/u.exec(requirement)?.[1];
    if (!name) throw new Error(`Unparseable runtime dependency ${JSON.stringify(requirement)} in ${path}`);
    return normalizedDistribution(name);
  });
  return [...new Set(names)];
}

/**
 * Return the imports required by the declared unconditional runtime set.
 * Missing or stale map entries are errors, never an invitation to probe less.
 */
export function runtimeImportNames(root) {
  const declared = declaredRuntimeDependencies(root);
  const mapped = Object.keys(RUNTIME_IMPORT_PROVIDERS).map(normalizedDistribution);
  const missing = declared.filter(name => !Object.hasOwn(RUNTIME_IMPORT_PROVIDERS, name));
  const stale = mapped.filter(name => !declared.includes(name));
  if (missing.length || stale.length) {
    const details = [];
    if (missing.length) details.push(`unmapped declared dependencies: ${missing.join(', ')}`);
    if (stale.length) details.push(`stale probe mappings: ${stale.join(', ')}`);
    throw new Error(
      `Python interpreter probe is out of sync with python/pyproject.toml; ${details.join('; ')}. `
        + 'Add or remove an explicit distribution-to-import mapping before probing.',
    );
  }
  return declared.map(name => RUNTIME_IMPORT_PROVIDERS[name]);
}

function importProbeCode(requiredImports) {
  return `
import sys
from pathlib import Path

assert sys.version_info >= (3, 10), "Python 3.10 or newer is required"
${requiredImports.map(name => `import ${name}`).join('\n')}
import mtrack
module_file = getattr(mtrack, "__file__", None)
assert module_file, "mtrack resolved to an implicit namespace package"
module_path = Path(module_file).resolve()
allowed_roots = [Path(item).resolve() for item in sys.argv[1:]]
assert not allowed_roots or any(root == module_path or root in module_path.parents for root in allowed_roots), (
    "mtrack did not import from the configured staged/source tree"
)
print("${READY_LINE}")
`;
}

function allowlistedDataPaths(environment) {
  const forwarded = {};
  for (const key of FORWARDED_DATA_PATHS) {
    const value = environment[key]?.trim();
    if (!value) continue;
    if (!isAbsolute(value) || value.includes('\0') || value.length > MAX_PATH_CHARS) {
      throw new Error(`${key} must be an absolute, bounded path; received ${JSON.stringify(value)}.`);
    }
    forwarded[key] = resolve(value);
  }
  return forwarded;
}

function isolatedProbeEnvironment(environment) {
  const dataPaths = allowlistedDataPaths(environment);
  const dataHome = dataPaths.MTRACK_DATA_HOME;
  const temporaryRoot = resolve(tmpdir());
  const temporary = !dataHome;
  let home;
  try {
    if (dataHome) {
      home = join(dataHome, 'python-home');
      mkdirSync(home, { recursive: true, mode: 0o700 });
    } else {
      mkdirSync(temporaryRoot, { recursive: true, mode: 0o700 });
      home = mkdtempSync(join(temporaryRoot, 'mtrack-python-home-'));
    }
  } catch (error) {
    throw new Error(
      `The isolated Python HOME is not writable under ${dataHome || temporaryRoot}: ${
        error instanceof Error ? error.message : String(error)
      }. Set MTRACK_DATA_HOME to an absolute writable directory.`,
    );
  }
  return {
    environment: {
      HOME: home,
      PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
      TMPDIR: temporaryRoot,
      LANG: 'C.UTF-8',
      ...dataPaths,
      PYTHONNOUSERSITE: '1',
      PYTHONDONTWRITEBYTECODE: '1',
      MPLBACKEND: 'Agg',
    },
    cleanup: temporary ? () => rmSync(home, { recursive: true, force: true }) : () => {},
  };
}

function inspectExecutable(path) {
  const base = { path, realPath: path };
  if (!isAbsolute(path)) return { ...base, ok: false, reason: 'not an absolute path' };
  let stat;
  try {
    stat = lstatSync(path);
  } catch {
    return { ...base, ok: false, reason: 'no such file' };
  }
  let realPath = path;
  if (stat.isSymbolicLink()) {
    try {
      realPath = realpathSync(path);
      stat = statSync(realPath);
    } catch {
      return { ...base, ok: false, reason: 'symlink target is missing' };
    }
  }
  if (!stat.isFile()) return { ...base, realPath, ok: false, reason: 'not a regular file' };
  if (!(stat.mode & 0o111)) return { ...base, realPath, ok: false, reason: 'not executable' };
  return { path, realPath, ok: true };
}

/**
 * Keep invocation identity separate from executable identity. Python uses the
 * path it was invoked through to find a nearby pyvenv.cfg, so resolving a
 * symlink here would make a virtualenv indistinguishable from its base Python
 * and could skip the virtualenv's site-packages probe.
 */
function invocationPathKey(path) {
  return resolve(path);
}

/**
 * This list intentionally lives separately from src/python.ts. The doctor is an
 * independent check, but it follows the same documented precedence.
 */
function discoveryCandidates(environment, root) {
  const paths = [];
  for (const variable of ['VIRTUAL_ENV', 'CONDA_PREFIX']) {
    const prefix = environment[variable]?.trim();
    if (prefix && isAbsolute(prefix)) paths.push(join(prefix, 'bin', 'python'));
  }
  paths.push(
    join(root, '.venv', 'bin', 'python'),
    DEFAULT_MTRACK_PYTHON,
    '/opt/homebrew/bin/python3',
    '/usr/local/bin/python3',
    '/usr/bin/python3',
    '/opt/homebrew/bin/python',
    '/usr/local/bin/python',
    '/usr/bin/python',
  );
  for (const directory of (environment.PATH ?? '').split(delimiter)) {
    if (!directory || !isAbsolute(directory)) continue;
    paths.push(join(directory, 'python3'));
    paths.push(join(directory, 'python'));
  }
  return [...new Set(paths)];
}

function sourceEnvironment(environment, root) {
  const pythonPath = environment.MTRACK_PYTHONPATH?.trim() || defaultPythonPath(root);
  const roots = pythonPath
    .split(delimiter)
    .filter(Boolean)
    .map(item => isAbsolute(item) ? resolve(item) : resolve(root, item));
  return { pythonPath: roots.join(delimiter), roots };
}

function acceptsRuntime(interpreter, environment, root, timeout, probeCode) {
  const source = sourceEnvironment(environment, root);
  const isolated = isolatedProbeEnvironment(environment);
  try {
    const result = spawnSync(
      interpreter.path,
      isolatedPythonCodeArgv(source.roots, probeCode, source.roots),
      {
        cwd: root,
        env: {
          ...isolated.environment,
          PYTHONPATH: source.pythonPath,
        },
        encoding: 'utf8',
        input: '',
        maxBuffer: MAX_PROBE_BYTES,
        timeout,
        killSignal: 'SIGKILL',
        windowsHide: true,
        shell: false,
      },
    );
    return result.status === 0
      && result.signal === null
      && result.stdout.trim().split(/\r?\n/u).at(-1) === READY_LINE;
  } finally {
    isolated.cleanup();
  }
}

const discoveryCache = new Map();

/**
 * @returns {{ path: string, realPath: string, fromEnv: boolean, ok: boolean, reason?: string, checked?: number }}
 */
export function resolveInterpreter(environment = process.env, repositoryRoot) {
  const requested = environment[MTRACK_PYTHON_ENV]?.trim();
  const configured = requested && requested.toLowerCase() !== 'auto' ? requested : undefined;
  if (configured !== undefined) {
    const base = { path: configured, realPath: configured, fromEnv: true };
    if (!isAbsolute(configured)) {
      return { ...base, ok: false, reason: `${MTRACK_PYTHON_ENV} must be an absolute path` };
    }
    const inspected = inspectExecutable(configured);
    return inspected.ok
      ? { ...base, realPath: inspected.realPath, ok: true }
      : { ...base, realPath: inspected.realPath, ok: false, reason: inspected.reason };
  }

  const root = resolve(repositoryRoot?.trim() || environment.MTRACK_ROOT?.trim() || process.cwd());
  const requiredImports = runtimeImportNames(root);
  const probeCode = importProbeCode(requiredImports);
  const cacheKey = JSON.stringify([
    root,
    requiredImports,
    environment.MTRACK_PYTHONPATH ?? '',
    environment.VIRTUAL_ENV ?? '',
    environment.CONDA_PREFIX ?? '',
    environment.PATH ?? '',
    environment.MTRACK_DATA_HOME ?? '',
    environment.MTRACK_DATA_DIR ?? '',
    environment.MTRACK_DEMO_CACHE ?? '',
  ]);
  const cached = discoveryCache.get(cacheKey);
  if (cached) return cached;

  const seenInvocationPaths = new Set();
  const deadline = Date.now() + DISCOVERY_BUDGET_MS;
  let checked = 0;
  for (const candidate of discoveryCandidates(environment, root)) {
    const invocationPath = invocationPathKey(candidate);
    const interpreter = inspectExecutable(candidate);
    if (!interpreter.ok || seenInvocationPaths.has(invocationPath)) continue;
    seenInvocationPaths.add(invocationPath);
    checked += 1;
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    if (acceptsRuntime(
      interpreter,
      environment,
      root,
      Math.min(PROBE_TIMEOUT_MS, remaining),
      probeCode,
    )) {
      const found = {
        path: interpreter.path,
        realPath: interpreter.realPath,
        fromEnv: false,
        ok: true,
        checked,
      };
      discoveryCache.set(cacheKey, found);
      return found;
    }
  }

  return {
    path: DEFAULT_MTRACK_PYTHON,
    realPath: DEFAULT_MTRACK_PYTHON,
    fromEnv: false,
    ok: false,
    checked,
    reason:
      'automatic discovery found no Python 3.10+ interpreter that imports '
      + `${requiredImports.join(', ')}, and the configured mtrack source. `
      + 'If Python is usable but the source checkout moved, set MTRACK_ROOT to the checkout '
      + 'root or MTRACK_PYTHONPATH to its python/src directory; otherwise set MTRACK_PYTHON '
      + 'to an absolute interpreter path with the runtime dependencies.',
  };
}

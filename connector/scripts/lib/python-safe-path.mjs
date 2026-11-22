/**
 * Cross-version Python launchers that keep cwd and script directories off
 * sys.path. Python 3.10 has no -P flag, so source roots are passed explicitly
 * after an isolated -c bootstrap instead of relying on PYTHONPATH.
 */

import { realpathSync, statSync } from 'node:fs';
import { isAbsolute } from 'node:path';

/**
 * Contract shared by the production TypeScript launcher and the Node release
 * tools. The Python release helper is held byte-for-byte to the same argv by
 * `test_python_safe_path_launchers_share_one_contract`.
 */
export const PYTHON_SAFE_PATH_MAX_CHARS = 4096;

export const PYTHON_CODE_BOOTSTRAP = [
  'import sys',
  '_n = int(sys.argv.pop(1))',
  '_roots = sys.argv[1:1 + _n]',
  'del sys.argv[1:1 + _n]',
  'sys.path[:0] = _roots',
  '_payload = sys.argv.pop(1)',
  'exec(compile(_payload, "<mtrack-inline>", "exec"), {"__name__": "__main__"})',
].join('; ');

export const PYTHON_MODULE_BOOTSTRAP = [
  'import sys, runpy',
  '_n = int(sys.argv.pop(1))',
  '_roots = sys.argv[1:1 + _n]',
  'del sys.argv[1:1 + _n]',
  'sys.path[:0] = _roots',
  '_module = sys.argv.pop(1)',
  'runpy.run_module(_module, run_name="__main__", alter_sys=True)',
].join('; ');

export function checkedPythonRoots(sourceRoots, maxPathChars = PYTHON_SAFE_PATH_MAX_CHARS) {
  const checked = [];
  for (const root of sourceRoots) {
    if (typeof root !== 'string' || root.length === 0) {
      throw new Error(`Python source roots must be absolute paths; received ${JSON.stringify(root)}.`);
    }
    if (root.includes('\0')) {
      throw new Error(`Python source roots must not contain NUL bytes; received ${JSON.stringify(root)}.`);
    }
    if (!isAbsolute(root)) {
      throw new Error(`Python source roots must be absolute paths; received ${JSON.stringify(root)}.`);
    }
    if (root.length > maxPathChars) {
      throw new Error(`Python source roots must be at most ${maxPathChars} characters; received ${JSON.stringify(root)}.`);
    }
    let canonical;
    try {
      canonical = realpathSync(root);
      if (!statSync(canonical).isDirectory()) throw new Error('not a directory');
    } catch (error) {
      throw new Error(
        `Python source roots must name existing directories; received ${JSON.stringify(root)} (${
          error instanceof Error ? error.message : String(error)
        }).`,
      );
    }
    checked.push(canonical);
  }
  return checked;
}

export function isolatedPythonCodeArgv(sourceRoots, code, args = [], maxPathChars = PYTHON_SAFE_PATH_MAX_CHARS) {
  const roots = checkedPythonRoots(sourceRoots, maxPathChars);
  return ['-I', '-B', '-u', '-c', PYTHON_CODE_BOOTSTRAP, String(roots.length), ...roots, code, ...args];
}

export function isolatedPythonModuleArgv(sourceRoots, module, args = [], maxPathChars = PYTHON_SAFE_PATH_MAX_CHARS) {
  if (!/^[A-Za-z_][A-Za-z0-9_.]*$/u.test(module)) {
    throw new Error(`Invalid static Python module name: ${JSON.stringify(module)}.`);
  }
  const roots = checkedPythonRoots(sourceRoots, maxPathChars);
  return ['-I', '-B', '-u', '-c', PYTHON_MODULE_BOOTSTRAP, String(roots.length), ...roots, module, ...args];
}

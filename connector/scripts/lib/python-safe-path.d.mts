export const PYTHON_SAFE_PATH_MAX_CHARS: number;
export const PYTHON_CODE_BOOTSTRAP: string;
export const PYTHON_MODULE_BOOTSTRAP: string;

export function checkedPythonRoots(
  sourceRoots: readonly string[],
  maxPathChars?: number,
): string[];

export function isolatedPythonCodeArgv(
  sourceRoots: readonly string[],
  code: string,
  args?: readonly string[],
  maxPathChars?: number,
): string[];

export function isolatedPythonModuleArgv(
  sourceRoots: readonly string[],
  module: string,
  args?: readonly string[],
  maxPathChars?: number,
): string[];

"""Cross-version safe-path argv builders for release subprocesses."""

from __future__ import annotations

import re
import os
import sys
from pathlib import Path
from typing import Iterable


_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
PYTHON_SAFE_PATH_MAX_CHARS = 4096
_ISOLATED_MODULE = (
    "import sys, runpy; "
    "_n = int(sys.argv.pop(1)); "
    "_roots = sys.argv[1:1 + _n]; "
    "del sys.argv[1:1 + _n]; "
    "sys.path[:0] = _roots; "
    "_module = sys.argv.pop(1); "
    'runpy.run_module(_module, run_name="__main__", alter_sys=True)'
)
_ENVIRONMENT_MODULE = (
    "import os, sys; "
    "_cwd = os.path.realpath(os.getcwd()); "
    "sys.path[:] = [entry for entry in sys.path "
    "if entry and os.path.realpath(entry) != _cwd]; "
    "import runpy; "
    "_module = sys.argv.pop(1); "
    "runpy.run_module(_module, run_name='__main__', alter_sys=True)"
)


def python_module_argv(
    module: str,
    args: Iterable[str] = (),
    *,
    source_roots: Iterable[Path] = (),
    isolated: bool = True,
) -> list[str]:
    """Return a Python 3.10+ argv with cwd/script-directory import disabled."""
    if _MODULE.fullmatch(module) is None:
        raise ValueError(f"invalid static Python module name: {module!r}")
    roots: list[str] = []
    for raw_path in source_roots:
        raw = os.fspath(raw_path)
        if "\0" in raw:
            raise ValueError(
                f"Python source roots must not contain NUL bytes; received {raw!r}"
            )
        if not raw or not Path(raw).is_absolute():
            raise ValueError(
                f"Python source roots must be absolute paths; received {raw!r}"
            )
        if len(raw) > PYTHON_SAFE_PATH_MAX_CHARS:
            raise ValueError(
                "Python source roots must be at most "
                f"{PYTHON_SAFE_PATH_MAX_CHARS} characters; received {raw!r}"
            )
        resolved = Path(raw).resolve(strict=True)
        if not resolved.is_dir():
            raise ValueError(
                f"Python source roots must name existing directories; received {raw!r}"
            )
        roots.append(str(resolved))
    if isolated:
        return [
            sys.executable,
            "-I",
            "-B",
            "-u",
            "-c",
            _ISOLATED_MODULE,
            str(len(roots)),
            *roots,
            module,
            *args,
        ]
    if roots:
        raise ValueError("the environment-preserving launcher does not accept source roots")
    return [
        sys.executable,
        "-E",
        "-B",
        "-s",
        "-c",
        _ENVIRONMENT_MODULE,
        module,
        *args,
    ]

#!/usr/bin/env python3
"""Scan exactly Git-visible working-tree files with the pinned gitleaks."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_GITLEAKS = "8.30.1"
MAX_FILES = 20_000
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_TOTAL_BYTES = 500 * 1024 * 1024


def main() -> int:
    executable = shutil.which("gitleaks")
    if executable is None:
        raise SystemExit("gitleaks is unavailable")
    version = subprocess.run(
        [executable, "version"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout.strip()
    if version != EXPECTED_GITLEAKS:
        raise SystemExit(
            f"gitleaks {EXPECTED_GITLEAKS} is required; found {version or 'no version'}"
        )
    listed = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "-z",
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    relative_paths = [
        Path(raw.decode("utf-8"))
        for raw in listed
        if raw
    ]
    if len(relative_paths) > MAX_FILES:
        raise SystemExit(
            f"working-tree secret scan exceeds its {MAX_FILES}-file bound"
        )

    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix="mtrack-gitleaks-tree-") as raw:
        staged = Path(raw)
        for relative in relative_paths:
            source = ROOT / relative
            if source.is_symlink() or not source.is_file():
                raise SystemExit(
                    f"working-tree secret source is missing or symlinked: {relative}"
                )
            size = source.stat().st_size
            if size > MAX_FILE_BYTES:
                raise SystemExit(
                    f"working-tree secret source exceeds {MAX_FILE_BYTES} bytes: "
                    f"{relative}"
                )
            total_bytes += size
            if total_bytes > MAX_TOTAL_BYTES:
                raise SystemExit(
                    f"working-tree secret scan exceeds {MAX_TOTAL_BYTES} total bytes"
                )
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as input_file, target.open("xb") as output_file:
                shutil.copyfileobj(input_file, output_file)

        environment = {
            key: os.environ[key]
            for key in ("LANG", "LC_ALL", "PATH", "TMPDIR")
            if key in os.environ
        }
        completed = subprocess.run(
            [
                executable,
                "dir",
                "--redact",
                "--no-banner",
                "--no-color",
                "--timeout=300",
                str(staged),
            ],
            cwd=ROOT,
            env=environment,
            timeout=310,
            check=False,
        )
        if completed.returncode != 0:
            raise SystemExit(
                f"gitleaks working-tree scan failed with exit {completed.returncode}"
            )
    print(
        "gitleaks working-tree scan passed: "
        f"{len(relative_paths)} Git-visible files, {total_bytes} bytes"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

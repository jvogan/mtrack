#!/usr/bin/env python3
"""Extract the built sdist and run tests that depend on its private helpers."""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 release job
    import tomli as tomllib  # type: ignore[no-redef]

from release_files import (
    PYTHON_PACKAGE_FILES,
    RELEASE_MANIFEST_HINT,
    SDIST_TEST_FILES,
    SDIST_EGG_INFO_FILES,
    SDIST_ROOT_FILES,
)
from python_safe_path import python_module_argv


ROOT = Path(__file__).resolve().parents[1]
TEST_TARGETS = (
    "tests/test_preprocess.py::test_background_subtraction_flattens_and_keeps_spots",
    "tests/test_detect.py::test_finds_every_spot_no_false_positives",
    "tests/test_link.py::test_recovers_known_constant_velocity",
    "tests/test_io.py::test_load_npy_and_array",
)


def expected_archive() -> Path:
    project = tomllib.loads((ROOT / "python" / "pyproject.toml").read_text())
    version = project["project"]["version"]
    return ROOT / "python" / "dist" / f"mtrack-{version}.tar.gz"


def validate_members(archive: tarfile.TarFile, top_level: str) -> set[str]:
    names: set[str] = set()
    prefix = f"{top_level}/"
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        canonical = path.as_posix().rstrip("/")
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in member.name
            or canonical in names
        ):
            raise SystemExit(f"sdist contains an unsafe or duplicate path: {member.name}")
        if not member.isfile() and not member.isdir():
            raise SystemExit(f"sdist contains an unsupported special entry: {member.name}")
        if canonical != top_level and not canonical.startswith(prefix):
            raise SystemExit(
                f"sdist entry escapes the expected {top_level}/ root: {member.name}"
            )
        names.add(canonical)

    expected_regular = {
        f"{top_level}/{relative}" for relative in SDIST_ROOT_FILES
    } | {
        f"{top_level}/src/mtrack/{relative}" for relative in PYTHON_PACKAGE_FILES
    } | {
        f"{top_level}/src/mtrack.egg-info/{relative}"
        for relative in SDIST_EGG_INFO_FILES
    } | {
        f"{top_level}/tests/{relative}" for relative in SDIST_TEST_FILES
    }
    actual_regular = {
        member.name for member in archive.getmembers() if member.isfile()
    }
    if actual_regular != expected_regular:
        raise SystemExit(
            "sdist regular files differ from the reviewed release manifest: "
            f"missing={sorted(expected_regular - actual_regular)}, "
            f"unexpected={sorted(actual_regular - expected_regular)}"
            f"\n{RELEASE_MANIFEST_HINT}"
        )
    expected_directories = {top_level}
    for filename in expected_regular:
        parent = PurePosixPath(filename).parent
        while parent.as_posix() not in {".", top_level}:
            expected_directories.add(parent.as_posix())
            parent = parent.parent
    expected_directories.add(top_level)
    actual_directories = {
        PurePosixPath(member.name).as_posix().rstrip("/")
        for member in archive.getmembers()
        if member.isdir()
    }
    if actual_directories != expected_directories:
        raise SystemExit(
            "sdist directories differ from the reviewed release manifest: "
            f"missing={sorted(expected_directories - actual_directories)}, "
            f"unexpected={sorted(actual_directories - expected_directories)}"
        )
    return names


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sdist", nargs="?", type=Path)
    args = parser.parse_args()
    sdist = (args.sdist or expected_archive()).resolve()
    if not sdist.is_file():
        raise SystemExit(f"no built mtrack sdist found at {sdist}")
    if importlib.util.find_spec("pytest") is None:
        raise SystemExit(
            "pytest is unavailable; install the repository development extra "
            "before running the sdist smoke"
        )

    name = sdist.name
    if not name.startswith("mtrack-") or not name.endswith(".tar.gz"):
        raise SystemExit(f"unexpected sdist filename: {name}")
    top_level = name.removesuffix(".tar.gz")

    with tempfile.TemporaryDirectory(prefix="mtrack-sdist-smoke-") as raw:
        scratch = Path(raw)
        with tarfile.open(sdist, mode="r:gz") as archive:
            validate_members(archive, top_level)
            # The archive is trusted only after the checks above. Naming the
            # filter avoids Python 3.12's future-default warning; Python 3.10
            # and 3.11 do not yet accept the keyword.
            try:
                archive.extractall(scratch, filter="fully_trusted")
            except TypeError:  # pragma: no cover - Python 3.10/3.11 compatibility
                archive.extractall(scratch)

        extracted = scratch / top_level
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.update(
            {
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "MPLBACKEND": "Agg",
            }
        )
        completed = subprocess.run(
            python_module_argv(
                "pytest",
                [
                    "-q",
                    "-p",
                    "no:warnings",
                    *TEST_TARGETS,
                ],
                source_roots=[extracted / "src"],
            ),
            cwd=extracted,
            env=environment,
            text=True,
            capture_output=True,
        )
        if completed.returncode != 0:
            detail = "\n".join(
                part.strip()
                for part in (completed.stdout, completed.stderr)
                if part.strip()
            )
            raise SystemExit(f"extracted sdist test smoke failed:\n{detail}")
        summary = completed.stdout.strip().splitlines()
        print(
            "sdist smoke passed: extracted archive contains private test helpers; "
            + (summary[-1] if summary else f"{len(TEST_TARGETS)} targets passed")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

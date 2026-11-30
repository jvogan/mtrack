#!/usr/bin/env python3
"""Build byte-reproducible mtrack wheel and sdist release artifacts."""

from __future__ import annotations

import gzip
import hashlib
import importlib.metadata
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

from python_safe_path import python_module_argv

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 release job
    import tomli as tomllib  # type: ignore[no-redef]

from release_files import (
    PYTHON_PACKAGE_FILES,
    PYTHON_TEST_FILES,
    RELEASE_MANIFEST_HINT,
)
from sdist_smoke import validate_members
from wheel_smoke import validate_wheel_archive


ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = ROOT / "python"
OUTPUT = PYTHON_ROOT / "dist"
SOURCE_DATE_EPOCH = 946_684_800  # 2000-01-01T00:00:00Z
RELEASE_PIP_VERSION = "26.1.2"
RELEASE_BUILD_VERSION = "1.4.0"
RELEASE_SETUPTOOLS_VERSION = "84.2.1"
RELEASE_WHEEL_VERSION = "0.47.0"
ROOT_INPUTS = ("LICENSE", "MANIFEST.in", "NOTICE", "README.md", "pyproject.toml")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked_source(relative: str) -> Path:
    source = PYTHON_ROOT / relative
    if source.is_symlink() or not source.is_file():
        raise SystemExit(f"release source is missing or symlinked: python/{relative}")
    if source.stat().st_nlink != 1:
        raise SystemExit(f"release source is hard-linked: python/{relative}")
    cursor = PYTHON_ROOT
    for part in Path(relative).parts[:-1]:
        cursor /= part
        if cursor.is_symlink():
            raise SystemExit(
                f"release source is reached through a symlink directory: python/{relative}"
            )
    return source


def source_inputs() -> tuple[str, ...]:
    return (
        ROOT_INPUTS
        + tuple(f"src/mtrack/{relative}" for relative in PYTHON_PACKAGE_FILES)
        + tuple(f"tests/{relative}" for relative in PYTHON_TEST_FILES)
    )


def validate_source_tree() -> None:
    if PYTHON_ROOT.is_symlink() or not PYTHON_ROOT.is_dir():
        raise SystemExit(f"python release source root is missing or unsafe: {PYTHON_ROOT}")
    expected = {Path(relative) for relative in source_inputs()}
    actual: set[Path] = set()
    unsafe: list[Path] = []
    for path in sorted(PYTHON_ROOT.rglob("*")):
        relative = path.relative_to(PYTHON_ROOT)
        if any(part in {"build", "dist", "__pycache__", ".pytest_cache"} for part in relative.parts):
            if len(relative.parts) == 1 and relative.name in {"build", "dist"}:
                if path.is_symlink() or not path.is_dir():
                    unsafe.append(relative)
            continue
        if path.is_symlink():
            unsafe.append(relative)
        elif path.is_dir():
            continue
        elif path.is_file():
            # setuptools-generated metadata is never a release input.
            if any(part.endswith(".egg-info") for part in relative.parts):
                continue
            actual.add(relative)
            if path.stat().st_nlink != 1:
                unsafe.append(relative)
        else:
            unsafe.append(relative)
    if actual != expected or unsafe:
        raise SystemExit(
            "python release source differs from the reviewed input manifest: "
            f"missing={sorted(str(path) for path in expected - actual)}, "
            f"unexpected={sorted(str(path) for path in actual - expected)}, "
            f"unsafe={sorted(str(path) for path in unsafe)}"
            f"\n{RELEASE_MANIFEST_HINT}"
        )


def copy_clean_source(destination: Path) -> None:
    for relative in source_inputs():
        source = checked_source(relative)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        target.chmod(0o644)


def build_once(workspace: Path, version: str) -> tuple[Path, Path]:
    source = workspace / "python"
    output = workspace / "dist"
    source.mkdir(parents=True)
    output.mkdir()
    copy_clean_source(source)
    environment = dict(os.environ)
    # The build intentionally honours only the deterministic Python controls
    # below. In particular, ambient PYTHONPATH/PYTHONHOME can redirect imports,
    # while PYTHONINSPECT can hold a completed child open and PYTHONOPTIMIZE can
    # change generated metadata or bytecode.
    for name in tuple(environment):
        if name.startswith("PYTHON"):
            environment.pop(name)
    environment.update(
        {
            "SOURCE_DATE_EPOCH": str(SOURCE_DATE_EPOCH),
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "TZ": "UTC",
            "LC_ALL": "C",
            "LANG": "C",
            "PYTHONUTF8": "1",
        }
    )
    completed = subprocess.run(
        python_module_argv(
            "build",
            [
                "--no-isolation",
                "--outdir",
                str(output),
                str(source),
            ],
            isolated=False,
        ),
        cwd=workspace,
        env=environment,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = "\n".join(
            part.strip()[-8_000:]
            for part in (completed.stdout, completed.stderr)
            if part.strip()
        )
        raise SystemExit(f"isolated Python release build failed:\n{detail}")

    wheels = sorted(output.glob(f"mtrack-{version}-*.whl"))
    sdists = sorted(output.glob(f"mtrack-{version}.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1 or len(list(output.iterdir())) != 2:
        raise SystemExit(
            "release build emitted an unexpected artifact set: "
            f"{[path.name for path in sorted(output.iterdir())]}"
        )
    return wheels[0], sdists[0]


def normalize_sdist(path: Path, version: str) -> None:
    top_level = f"mtrack-{version}"
    with tarfile.open(path, mode="r:gz") as source:
        validate_members(source, top_level)
        entries: list[tuple[str, bool, bytes]] = []
        for member in source.getmembers():
            if member.isdir():
                entries.append((member.name.rstrip("/") + "/", True, b""))
            elif member.isfile():
                file_object = source.extractfile(member)
                if file_object is None:
                    raise SystemExit(f"could not read sdist member: {member.name}")
                entries.append((member.name, False, file_object.read()))
            else:  # validate_members already rejects this; keep normalization fail-closed.
                raise SystemExit(f"cannot normalize special sdist member: {member.name}")

    temporary = path.with_name(f".{path.name}.normalized")
    with temporary.open("wb") as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            compresslevel=9,
            fileobj=raw,
            mtime=SOURCE_DATE_EPOCH,
        ) as compressed:
            with tarfile.open(
                fileobj=compressed,
                mode="w|",
                format=tarfile.USTAR_FORMAT,
            ) as target:
                for name, is_directory, contents in sorted(entries):
                    info = tarfile.TarInfo(name)
                    info.type = tarfile.DIRTYPE if is_directory else tarfile.REGTYPE
                    info.mode = 0o755 if is_directory else 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = SOURCE_DATE_EPOCH
                    info.size = 0 if is_directory else len(contents)
                    target.addfile(info, None if is_directory else io.BytesIO(contents))
    os.replace(temporary, path)
    with tarfile.open(path, mode="r:gz") as normalized:
        validate_members(normalized, top_level)


def emit(artifact: Path) -> Path:
    validate_output_directory(project_version())
    target = OUTPUT / artifact.name
    descriptor, raw_temporary = tempfile.mkstemp(
        dir=OUTPUT,
        prefix=f".{artifact.name}.",
        suffix=".tmp",
    )
    temporary = Path(raw_temporary)
    try:
        with artifact.open("rb") as source, os.fdopen(descriptor, "wb") as destination:
            shutil.copyfileobj(source, destination)
            destination.flush()
            os.fsync(destination.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def project_version() -> str:
    project = tomllib.loads((PYTHON_ROOT / "pyproject.toml").read_text())
    return project["project"]["version"]


def inspect_output_directory(
    version: str,
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    """Classify current, unexpected, and unsafe output-root entries."""
    if OUTPUT.is_symlink():
        raise SystemExit(f"python release output directory is symlinked: {OUTPUT}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if not OUTPUT.is_dir():
        raise SystemExit(f"python release output is not a directory: {OUTPUT}")
    expected = {
        f"mtrack-{version}.tar.gz",
        f"mtrack-{version}-py3-none-any.whl",
    }
    present: list[Path] = []
    unexpected: list[Path] = []
    unsafe: list[Path] = []
    for existing in OUTPUT.iterdir():
        if (
            existing.is_symlink()
            or not existing.is_file()
            or existing.stat().st_nlink != 1
        ):
            unsafe.append(existing)
            continue
        (present if existing.name in expected else unexpected).append(existing)
    return tuple(present), tuple(unexpected), tuple(unsafe)


def validate_output_directory(version: str) -> tuple[Path, ...]:
    """Return the reviewed current-version artifacts in a clean output root."""
    present, unexpected, unsafe = inspect_output_directory(version)
    if unsafe:
        raise SystemExit(f"python/dist contains an unsafe entry: {unsafe[0]}")
    if unexpected:
        raise SystemExit(
            "python/dist contains an unexpected file; move it before release: "
            f"{unexpected[0]}"
        )
    return present


def prepare_output(version: str) -> None:
    """Invalidate exact old artifacts before attempting a new release build."""
    # ``emit`` writes these private same-directory leaves before its atomic
    # replace. A killed builder can strand one, and the old preflight called it
    # an unrelated operator file and required manual cleanup. Remove only the
    # exact regular single-link shape this builder owns; symlinks, hardlinks,
    # directories, and every other unexpected name remain fail-closed below.
    owned = re.compile(
        rf"^\.mtrack-{re.escape(version)}(?:\.tar\.gz|-py3-none-any\.whl)\."
        r"[A-Za-z0-9_-]+\.tmp$"
    )
    if OUTPUT.is_dir() and not OUTPUT.is_symlink():
        for candidate in OUTPUT.iterdir():
            if not owned.fullmatch(candidate.name):
                continue
            if (
                candidate.is_symlink()
                or not candidate.is_file()
                or candidate.stat().st_nlink != 1
            ):
                continue
            candidate.unlink()
    present, unexpected, unsafe = inspect_output_directory(version)
    for existing in present:
        existing.unlink()
    if unsafe:
        raise SystemExit(f"python/dist contains an unsafe entry: {unsafe[0]}")
    if unexpected:
        raise SystemExit(
            "python/dist contains an unexpected file; move it before release: "
            f"{unexpected[0]}"
        )


def validate_toolchain_metadata() -> None:
    project = tomllib.loads((PYTHON_ROOT / "pyproject.toml").read_text())
    expected_backend = [f"setuptools=={RELEASE_SETUPTOOLS_VERSION}"]
    actual_backend = project.get("build-system", {}).get("requires")
    if actual_backend != expected_backend:
        raise SystemExit(
            "pyproject build backend does not match the reproducible release "
            f"toolchain: expected {expected_backend}, found {actual_backend}"
        )
    locked: dict[str, str] = {}
    for raw_line in (ROOT / ".github" / "python-release-tools.txt").read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "==" not in line:
            raise SystemExit(f"unpinned Python release tool requirement: {line}")
        name, version = line.split("==", 1)
        locked[name.casefold()] = version
    expected_locks = {
        "pip": RELEASE_PIP_VERSION,
        "build": RELEASE_BUILD_VERSION,
        "setuptools": RELEASE_SETUPTOOLS_VERSION,
        "wheel": RELEASE_WHEEL_VERSION,
    }
    mismatches = {
        package: (expected, locked.get(package, "missing"))
        for package, expected in expected_locks.items()
        if locked.get(package) != expected
    }
    if mismatches:
        raise SystemExit(
            "Python release tool lock disagrees with the builder: "
            + ", ".join(
                f"{package}=={expected} required, found {actual}"
                for package, (expected, actual) in mismatches.items()
            )
        )


def main() -> int:
    version = project_version()
    # A failed build must not leave exact-name artifacts that look like the
    # output of this attempt. Invalidate only the reviewed current-version set
    # before any later toolchain or source-tree check can fail.
    prepare_output(version)
    expected_tools = {
        "pip": RELEASE_PIP_VERSION,
        "build": RELEASE_BUILD_VERSION,
        "setuptools": RELEASE_SETUPTOOLS_VERSION,
        "wheel": RELEASE_WHEEL_VERSION,
    }
    installed_tools: dict[str, str] = {}
    for package, expected in expected_tools.items():
        try:
            installed_tools[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            installed_tools[package] = "missing"
    mismatches = {
        package: (expected_tools[package], installed)
        for package, installed in installed_tools.items()
        if installed != expected_tools[package]
    }
    if mismatches:
        raise SystemExit(
            "Python release build toolchain does not match its lock: "
            + ", ".join(
                f"{package}=={expected} required, found {installed}"
                for package, (expected, installed) in mismatches.items()
            )
            + ". Install .github/python-release-tools.txt."
        )
    validate_toolchain_metadata()
    validate_source_tree()
    with tempfile.TemporaryDirectory(prefix="mtrack-python-release-") as raw:
        scratch = Path(raw)
        first_wheel, first_sdist = build_once(scratch / "first", version)
        second_wheel, second_sdist = build_once(scratch / "second", version)
        normalize_sdist(first_sdist, version)
        normalize_sdist(second_sdist, version)

        with zipfile.ZipFile(first_wheel) as archive:
            validate_wheel_archive(archive, version)
        with zipfile.ZipFile(second_wheel) as archive:
            validate_wheel_archive(archive, version)

        wheel_hashes = (sha256(first_wheel), sha256(second_wheel))
        sdist_hashes = (sha256(first_sdist), sha256(second_sdist))
        if len(set(wheel_hashes)) != 1 or len(set(sdist_hashes)) != 1:
            raise SystemExit(
                "Python release artifacts are not reproducible: "
                f"wheel={wheel_hashes}, sdist={sdist_hashes}"
            )

        wheel = emit(first_wheel)
        sdist = emit(first_sdist)
        if sha256(wheel) != wheel_hashes[0] or sha256(sdist) != sdist_hashes[0]:
            raise SystemExit("emitted Python release artifacts changed while copying")
        print(
            f"python release build passed: two clean builds byte-identical\n"
            f"  wheel {wheel} sha256 {wheel_hashes[0]}\n"
            f"  sdist {sdist} sha256 {sdist_hashes[0]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

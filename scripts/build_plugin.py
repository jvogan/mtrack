#!/usr/bin/env python3
"""Build and verify the self-contained mtrack Claude plugin archive.

The generated directory and zip contain no microscopy movies, local caches,
virtual environments, or package-manager trees.  The MCP server and browser app
are bundled ahead of time; the scientific Python source is carried in the
plugin and runs with the host's configured interpreter.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from pathlib import PurePosixPath

from release_files import (
    CONNECTOR_DIST_FILES as REVIEWED_CONNECTOR_DIST_FILES,
    PLUGIN_SKILL_FILES,
    PYTHON_PACKAGE_FILES,
)


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
STAGE = DIST / "mtrack-plugin"
LOCAL_CLAUDE = ROOT / ".github" / "release-tools" / "node_modules" / ".bin" / "claude"
#: Dependency trees a scratch verification root needs but does not copy from
#: the working tree. Split by whether the tree's *contents* end up inside a
#: shipped artifact, because that decides whether it may be symlinked.
#:
#: `.github/release-tools/node_modules` is a genuine build tool — it provides
#: the `claude` CLI that validates manifests — and nothing in it is bundled, so
#: a symlink is free and correct. It is also 245 MB.
#:
#: `connector/node_modules` is different: esbuild **bundles** it into
#: `mtrack-mcp-server.mjs`. Reached through a symlink pointing outside the build
#: root, esbuild records the *real* absolute paths, and they land in the output.
#: A symlink to a shared dependency tree can put the same absolute paths in
#: both verification archives, giving matching hashes for archives with paths
#: from outside the build root. A hardlink copy keeps resolved paths inside
#: each build root without duplicating dependency bytes.
SHARED_BUILD_TOOL_TREES = (Path(".github/release-tools/node_modules"),)
BUNDLED_DEPENDENCY_TREES = (Path("connector/node_modules"),)
SHARED_BUILD_DEPENDENCY_TREES = SHARED_BUILD_TOOL_TREES + BUNDLED_DEPENDENCY_TREES
VIEWER_BUILD_ENVIRONMENT_KEYS = (
    "MTRACK_VIEWER_BUNDLE",
    "MTRACK_VIEWER_CSS",
    "MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER",
)

ROOT_FILES = (
    ".mcp.json",
    "CHANGELOG.md",
    "CITATION.cff",
    "LICENSE",
    "NOTICE",
    "RELEASE_REQUIREMENTS.json",
    "SECURITY.md",
    "THIRD_PARTY_DATA.md",
)
CONNECTOR_DIST_FILES = tuple(
    f"connector/dist/{relative}" for relative in REVIEWED_CONNECTOR_DIST_FILES
)
PYTHON_SOURCE_FILES = tuple(
    f"python/src/mtrack/{relative}" for relative in PYTHON_PACKAGE_FILES
)
SKILL_SOURCE_FILES = tuple(f"skills/{relative}" for relative in PLUGIN_SKILL_FILES)
SINGLE_FILES = (
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    "connector/scripts/run-mtrack-mcp.sh",
    "connector/fixtures/minimal-result.v1.json",
    "connector/fixtures/minimal-bundle.v1.json",
    "data/registry.json",
    "examples/demo/eb3-nocodazole/manifest.json",
    "examples/demo/eb1-reference/manifest.json",
    "python/LICENSE",
    "python/NOTICE",
    "python/README.md",
    "python/pyproject.toml",
) + CONNECTOR_DIST_FILES + PYTHON_SOURCE_FILES + SKILL_SOURCE_FILES
DOCS = (
    "ARCHITECTURE.md",
    "ASSISTANT_REFERENCE.md",
    "CLAUDE_SCIENCE_QUICKSTART.md",
    "CONTRACT.md",
    "CURATION.md",
    "DATA_WORKFLOW.md",
    "KYMOGRAPH.md",
    "SCIENCE.md",
    "VALIDATION.md",
)
FORBIDDEN_SUFFIXES = {
    ".avi",
    ".czi",
    ".lif",
    ".lsm",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".nd2",
    ".npy",
    ".npz",
    ".oib",
    ".oif",
    ".stk",
    ".tif",
    ".tiff",
    ".wmv",
}
STAGED_FILES = (
    ROOT_FILES
    + SINGLE_FILES
    + ("README.md",)
    + tuple(f"docs/{name}" for name in DOCS)
)


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True)


def production_build_environment(
    environment: dict[str, str] | None = None,
) -> dict[str, str]:
    """Remove developer-only viewer inputs from a production plugin build."""

    clean = dict(os.environ if environment is None else environment)
    for name in VIEWER_BUILD_ENVIRONMENT_KEYS:
        clean.pop(name, None)
    return clean


def smoke_python_path(executable: str) -> str:
    """Keep the interpreter's invocation path so virtualenv semantics survive.

    A virtualenv's ``bin/python`` is commonly a symlink to the base CPython
    binary.  Resolving that symlink before spawning Python bypasses the nearby
    ``pyvenv.cfg`` and therefore drops the virtualenv's site-packages.
    ``abspath`` makes the path unambiguous without changing that behavior.
    """

    if not executable:
        raise SystemExit("the release smoke Python path is empty")
    return os.path.abspath(executable)


def resolve_release_claude(expected_version: str) -> str:
    configured = os.environ.get("MTRACK_CLAUDE_BIN", "").strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise SystemExit("MTRACK_CLAUDE_BIN must be an absolute executable path")
    elif LOCAL_CLAUDE.exists() or LOCAL_CLAUDE.is_symlink():
        path = LOCAL_CLAUDE
    else:
        discovered = shutil.which("claude")
        if discovered is None:
            raise SystemExit(
                "Claude Code release tooling is missing; run "
                "'npm --prefix .github/release-tools ci'"
            )
        path = Path(discovered)

    try:
        real_path = path.resolve(strict=True)
    except OSError as error:
        raise SystemExit(f"Claude Code release tool is not resolvable: {path}: {error}") from error
    if not real_path.is_file() or not os.access(real_path, os.X_OK):
        raise SystemExit(f"Claude Code release tool is not executable: {path}")

    completed = subprocess.run(
        [str(path), "--version"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    version = completed.stdout.strip().split(maxsplit=1)[0] if completed.returncode == 0 else ""
    if version != expected_version:
        raise SystemExit(
            "plugin release validation requires Claude Code "
            f"{expected_version}; {path} reported "
            f"{version or f'exit {completed.returncode}'}"
        )
    return str(path)


def checked_source_file(relative: str) -> Path:
    source = ROOT / relative
    if source.is_symlink() or not source.is_file():
        raise SystemExit(f"required plugin file is missing: {relative}")
    if source.stat().st_nlink != 1:
        raise SystemExit(f"required plugin file is hard-linked and unsafe to package: {relative}")
    cursor = ROOT
    for part in Path(relative).parts[:-1]:
        cursor /= part
        if cursor.is_symlink():
            raise SystemExit(
                f"required plugin file is reached through a symbolic-link directory: {relative}"
            )
    return source


def copy_file(relative: str) -> None:
    source = checked_source_file(relative)
    target = STAGE / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def copy_file_as(relative: str, destination: str) -> None:
    source = checked_source_file(relative)
    target = STAGE / destination
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def ignored(path: Path) -> bool:
    return any(part in {"__pycache__", ".pytest_cache"} for part in path.parts) or (
        path.suffix in {".pyc", ".pyo"}
    )


def validate_exact_tree(base: Path, expected: set[Path], label: str) -> None:
    if base.is_symlink() or not base.is_dir():
        raise SystemExit(f"required plugin directory is missing or unsafe: {label}")

    actual: set[Path] = set()
    symlinks: list[Path] = []
    hardlinks: list[Path] = []
    special: list[Path] = []
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(base)
        if ignored(relative):
            continue
        if path.is_symlink():
            symlinks.append(relative)
        elif path.is_dir():
            continue
        elif path.is_file():
            actual.add(relative)
            if path.stat().st_nlink != 1:
                hardlinks.append(relative)
        else:
            special.append(relative)

    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    if symlinks or hardlinks or special or missing or unexpected:
        details = []
        if missing:
            details.append(f"missing expected files: {[str(path) for path in missing]}")
        if unexpected:
            details.append(f"unexpected files: {[str(path) for path in unexpected]}")
        if symlinks:
            details.append(f"symbolic links: {[str(path) for path in symlinks]}")
        if hardlinks:
            details.append(f"hard links: {[str(path) for path in hardlinks]}")
        if special:
            details.append(f"special entries: {[str(path) for path in special]}")
        raise SystemExit(
            f"{label} is not the exact reviewed release file set; " + "; ".join(details)
        )


def validate_connector_dist() -> None:
    """Require the generated connector directory to contain only reviewed outputs."""
    validate_exact_tree(
        ROOT / "connector" / "dist",
        {Path(relative) for relative in REVIEWED_CONNECTOR_DIST_FILES},
        "connector/dist",
    )


def validate_source_trees() -> None:
    validate_exact_tree(
        ROOT / "python" / "src" / "mtrack",
        {Path(relative) for relative in PYTHON_PACKAGE_FILES},
        "python/src/mtrack",
    )
    validate_exact_tree(
        ROOT / "skills",
        {Path(relative) for relative in PLUGIN_SKILL_FILES},
        "skills",
    )


def validate_source() -> str:
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    version = manifest.get("version")
    if not isinstance(version, str) or not version:
        raise SystemExit("plugin manifest has no version")

    source_registry = ROOT / "data" / "registry.json"
    package_registry = ROOT / "python" / "src" / "mtrack" / "_data" / "registry.json"
    if source_registry.read_bytes() != package_registry.read_bytes():
        raise SystemExit(
            "the packaged dataset registry is stale; sync "
            "python/src/mtrack/_data/registry.json with data/registry.json"
        )
    return version


def release_claude_version() -> str:
    requirements = json.loads(
        checked_source_file("RELEASE_REQUIREMENTS.json").read_text()
    )
    claude = requirements.get("claude_code", {})
    minimum = claude.get("minimum_version")
    validation = claude.get("validation_version")
    if not isinstance(minimum, str) or minimum != validation:
        raise SystemExit(
            "Claude Code minimum and validation versions must be identical in "
            "RELEASE_REQUIREMENTS.json"
        )
    return minimum


def prepare_dist_root() -> None:
    if DIST.is_symlink():
        raise SystemExit(f"plugin release output directory is symlinked: {DIST}")
    if DIST.exists() and not DIST.is_dir():
        raise SystemExit(f"plugin release output is not a directory: {DIST}")
    DIST.mkdir(mode=0o755, exist_ok=True)


def validate_dist_root(version: str) -> None:
    prepare_dist_root()
    allowed = {
        STAGE.name,
        f"mtrack-{version}.claude-plugin.zip",
        f"mtrack-{version}.claude-plugin.zip.sha256",
    }
    unexpected: list[str] = []
    unsafe: list[str] = []
    for entry in sorted(DIST.iterdir()):
        if entry.name not in allowed:
            unexpected.append(entry.name)
            continue
        if entry.is_symlink():
            unsafe.append(entry.name)
        elif entry.name == STAGE.name:
            if not entry.is_dir():
                unsafe.append(entry.name)
        elif not entry.is_file() or entry.stat().st_nlink != 1:
            unsafe.append(entry.name)
    if unexpected or unsafe:
        raise SystemExit(
            "plugin release output directory is not the exact current artifact set: "
            f"unexpected={unexpected}, unsafe={unsafe}"
        )


def assemble(version: str) -> None:
    validate_dist_root(version)
    validate_connector_dist()
    validate_source_trees()
    if STAGE.is_symlink():
        raise SystemExit(f"plugin staging directory is symlinked: {STAGE}")
    if STAGE.exists() and not STAGE.is_dir():
        raise SystemExit(f"plugin staging path is not a directory: {STAGE}")
    if STAGE.is_dir():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    for relative in ROOT_FILES + SINGLE_FILES:
        copy_file(relative)
    copy_file_as("docs/PLUGIN.md", "README.md")
    for name in DOCS:
        copy_file(f"docs/{name}")

    launcher = STAGE / "connector" / "scripts" / "run-mtrack-mcp.sh"
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    forbidden = [
        path.relative_to(STAGE)
        for path in STAGE.rglob("*")
        if path.is_file() and path.suffix.lower() in FORBIDDEN_SUFFIXES
    ]
    if forbidden:
        raise SystemExit(f"plugin unexpectedly contains microscopy/media bytes: {forbidden}")
    validate_exact_tree(
        STAGE,
        {Path(relative) for relative in STAGED_FILES},
        "assembled plugin",
    )


def refuse_unsafe_output_target(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise SystemExit(f"plugin release output target is unsafe: {path}")


def sync_directory(path: Path) -> None:
    """Best-effort durability barrier for release-output metadata changes."""

    descriptor = os.open(path, os.O_RDONLY)
    try:
        try:
            os.fsync(descriptor)
        except OSError:
            # Some supported filesystems reject directory fsync. The file-level
            # fsync and atomic rename still retain the ordinary process-crash
            # guarantee there; a power-loss guarantee is filesystem-specific.
            pass
    finally:
        os.close(descriptor)


def atomic_write(path: Path, contents: bytes) -> None:
    prepare_dist_root()
    refuse_unsafe_output_target(path)
    descriptor, raw_temporary = tempfile.mkstemp(
        dir=DIST,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(raw_temporary)
    try:
        with os.fdopen(descriptor, "wb") as destination:
            destination.write(contents)
            destination.flush()
            os.fsync(destination.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
        sync_directory(DIST)
    finally:
        temporary.unlink(missing_ok=True)


def validate_plugin_zip(archive: Path) -> None:
    expected = {Path(relative).as_posix() for relative in STAGED_FILES}
    names: set[str] = set()
    with zipfile.ZipFile(archive) as packaged:
        for info in packaged.infolist():
            member = PurePosixPath(info.filename)
            if (
                member.is_absolute()
                or ".." in member.parts
                or "\\" in info.filename
                or info.filename in names
                or info.is_dir()
            ):
                raise SystemExit(
                    f"plugin archive contains an unsafe or duplicate entry: {info.filename}"
                )
            names.add(info.filename)
            if info.create_system != 3:
                raise SystemExit(
                    f"plugin archive entry has an unexpected platform mode: {info.filename}"
                )
            kind = stat.S_IFMT(info.external_attr >> 16)
            if kind != stat.S_IFREG:
                raise SystemExit(
                    f"plugin archive contains a non-regular entry: {info.filename}"
                )
            source = STAGE / info.filename
            if packaged.read(info) != source.read_bytes():
                raise SystemExit(
                    f"plugin archive content differs from its staged source: {info.filename}"
                )
    if names != expected:
        raise SystemExit(
            "plugin archive differs from the exact staged manifest: "
            f"missing={sorted(expected - names)}, unexpected={sorted(names - expected)}"
        )


def write_zip(version: str) -> tuple[Path, str]:
    validate_dist_root(version)
    validate_exact_tree(
        STAGE,
        {Path(relative) for relative in STAGED_FILES},
        "assembled plugin",
    )
    archive = DIST / f"mtrack-{version}.claude-plugin.zip"
    refuse_unsafe_output_target(archive)
    checksum = archive.with_suffix(f"{archive.suffix}.sha256")
    refuse_unsafe_output_target(checksum)
    descriptor, raw_temporary = tempfile.mkstemp(
        dir=DIST,
        prefix=f".{archive.name}.",
        suffix=".tmp",
    )
    temporary = Path(raw_temporary)
    try:
        with os.fdopen(descriptor, "w+b") as destination:
            with zipfile.ZipFile(
                destination,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            ) as out:
                for source in sorted(path for path in STAGE.rglob("*") if path.is_file()):
                    relative = source.relative_to(STAGE).as_posix()
                    info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    mode = source.stat().st_mode & 0o777
                    info.external_attr = (stat.S_IFREG | mode) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    out.writestr(info, source.read_bytes())
            destination.flush()
            os.fsync(destination.fileno())
        os.chmod(temporary, 0o644)
        validate_plugin_zip(temporary)
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        # Never leave a new archive beside a stale digest. There is no atomic
        # two-path rename: remove the old sidecar before committing the archive,
        # so a crash or sidecar-write exception leaves an obviously incomplete
        # release rather than a plausible checksum that authenticates different
        # bytes. A retry reconstructs the pair deterministically.
        checksum.unlink(missing_ok=True)
        sync_directory(DIST)
        os.replace(temporary, archive)
        sync_directory(DIST)
    finally:
        temporary.unlink(missing_ok=True)
    atomic_write(checksum, f"{digest}  {archive.name}\n".encode())
    return archive, digest


def verification_source_paths() -> list[Path]:
    """Return every tracked or non-ignored source file for a scratch rebuild."""
    completed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    paths: list[Path] = []
    for raw in completed.stdout.split(b"\0"):
        if not raw:
            continue
        relative = Path(raw.decode("utf-8"))
        if relative in SHARED_BUILD_DEPENDENCY_TREES:
            continue
        source = ROOT / relative
        if source.is_symlink() or not source.is_file():
            raise SystemExit(
                "determinism verification source is missing or symlinked: "
                f"{relative}"
            )
        paths.append(relative)
    return paths


def link_or_copy(source: str, destination: str) -> str | None:
    """Hard-link a dependency file, copying only across filesystems."""
    try:
        return os.link(source, destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        return shutil.copy2(source, destination)


def prepare_verification_root(destination: Path) -> None:
    """Copy the working tree inputs and share only immutable build tooling."""
    source_paths = verification_source_paths()
    for relative in source_paths:
        source = ROOT / relative
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    # `git worktree` checkouts carry a `.git` *file* pointing into the common
    # repository, not a directory. Copying the source checkout's Git metadata
    # therefore made reproducibility unavailable from an otherwise ordinary
    # clean worktree. The metadata check only needs `git ls-files`, so create a
    # private index over the exact source set already selected above. This also
    # avoids copying unrelated hooks, logs and object history into scratch.
    subprocess.run(["git", "init", "--quiet"], cwd=destination, check=True)
    subprocess.run(
        ["git", "add", "--intent-to-add", "--all", "--force", "--", "."],
        cwd=destination,
        check=True,
    )

    # Build tooling only — nothing here is bundled, so a symlink is correct and
    # saves copying 245 MB. Each build writes its generated outputs only below
    # its own temporary source root.
    for relative in SHARED_BUILD_TOOL_TREES:
        source = ROOT / relative
        target = destination / relative
        if not source.is_dir():
            raise SystemExit(
                "determinism verification requires the local dependency tree: "
                f"{relative}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(source, target_is_directory=True)

    # Bundled into a shipped artifact, so it must live *inside* the root or
    # esbuild resolves through the symlink and bakes the real absolute paths
    # into the output. Hardlinked when the temporary directory is on the same
    # filesystem, copied otherwise, and every resolved path stays under
    # `destination`.
    for relative in BUNDLED_DEPENDENCY_TREES:
        source = ROOT / relative
        target = destination / relative
        if not source.is_dir():
            raise SystemExit(
                "determinism verification requires the local dependency tree: "
                f"{relative}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, copy_function=link_or_copy, symlinks=True)


def verify_full_build_determinism() -> tuple[str, str]:
    """Compare archives made by two independent build-and-assembly runs."""
    with tempfile.TemporaryDirectory(prefix="mtrack-plugin-determinism-") as temporary:
        base = Path(temporary)
        digests: list[str] = []
        for label in ("first", "second"):
            scratch_root = base / label
            prepare_verification_root(scratch_root)
            environment = production_build_environment()
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            subprocess.run(
                [sys.executable, "scripts/build_plugin.py", "--no-smoke"],
                cwd=scratch_root,
                env=environment,
                check=True,
            )
            version = json.loads(
                (scratch_root / ".claude-plugin" / "plugin.json").read_text()
            )["version"]
            archive = scratch_root / "dist" / f"mtrack-{version}.claude-plugin.zip"
            digests.append(hashlib.sha256(archive.read_bytes()).hexdigest())

    first_digest, second_digest = digests
    if first_digest != second_digest:
        raise SystemExit(
            "plugin full-build determinism failed: independent builds in "
            f"separate temporary roots produced {first_digest} and {second_digest}"
        )
    return first_digest, second_digest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="reuse existing connector/viewer bundles (validation and smoke still run)",
    )
    parser.add_argument("--no-smoke", action="store_true", help="skip the packaged MCP protocol smoke")
    parser.add_argument(
        "--verify-determinism",
        action="store_true",
        help=(
            "compare archives from two complete scratch-root rebuilds; intended "
            "for CI because it runs the builders twice"
        ),
    )
    args = parser.parse_args()

    if args.verify_determinism:
        verification_digests = verify_full_build_determinism()
    else:
        verification_digests = None

    version = validate_source()
    validate_dist_root(version)
    claude = resolve_release_claude(release_claude_version())
    if not args.skip_build:
        build_environment = production_build_environment()
        run(["node", "viewer/build.mjs"], env=build_environment)
        run(["node", "kymograph-viewer/build.mjs"], env=build_environment)
        run(
            ["npm", "--prefix", "connector", "run", "build"],
            env=build_environment,
        )
    run([sys.executable, "scripts/check_release_metadata.py"])
    run([claude, "plugin", "validate", "--strict", ".claude-plugin/plugin.json"])
    run([claude, "plugin", "validate", "--strict", "."])

    assemble(version)
    run(
        [
            claude,
            "plugin",
            "validate",
            "--strict",
            str(STAGE / ".claude-plugin" / "plugin.json"),
        ]
    )
    run([claude, "plugin", "validate", "--strict", str(STAGE)])
    if not args.no_smoke:
        smoke_env = dict(os.environ)
        smoke_env["MTRACK_SMOKE_PYTHON"] = smoke_python_path(sys.executable)
        smoke_env["MTRACK_PYTHON"] = "auto"
        run(["node", "scripts/plugin_smoke.mjs", str(STAGE)], env=smoke_env)
        run(
            [
                sys.executable,
                "scripts/plugin_install_smoke.py",
                str(STAGE),
                claude,
            ]
        )

    archive, digest = write_zip(version)
    validate_dist_root(version)
    print(f"plugin directory: {STAGE}")
    print(f"plugin archive:   {archive}")
    print(f"sha256:           {digest}")
    if verification_digests is None:
        print("determinism:      not verified (run with --verify-determinism)")
    else:
        # Require both scratch builds to match the archive written here.
        if verification_digests[0] != digest:
            raise SystemExit(
                "plugin determinism failed: a build from copied sources in a "
                f"scratch root produced {verification_digests[0]}, but the "
                f"build in this repository produced {digest}. The shipped "
                "archive therefore depends on something outside the tracked "
                "sources — an absolute path, a stale generated file, or a "
                "dependency reached outside the build root."
            )
        print(
            "determinism:      verified by independent full builds in separate "
            f"temporary roots, matching this archive ({digest})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

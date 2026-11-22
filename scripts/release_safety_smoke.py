#!/usr/bin/env python3
"""Adversarial checks for release archive and output-path protections."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import tempfile
import venv
from pathlib import Path, PurePosixPath
from typing import Callable

import build_plugin
import build_python_release
from release_files import (
    PYTHON_PACKAGE_FILES,
    SDIST_TEST_FILES,
    SDIST_EGG_INFO_FILES,
    SDIST_ROOT_FILES,
)
from sdist_smoke import validate_members

# Read from pyproject.toml, not `import mtrack`: the CI integrity job runs this
# script in a static-tools venv that does not install mtrack or numpy. The
# release archive names this script checks come from the same pyproject field.
RELEASE_VERSION = build_python_release.project_version()


def expect_refusal(action: Callable[[], object], message: str) -> None:
    try:
        action()
    except SystemExit as error:
        if message not in str(error):
            raise AssertionError(
                f"refusal did not identify {message!r}: {error}"
            ) from error
    else:
        raise AssertionError(f"unsafe action was accepted; expected {message!r}")


def sdist_regular_files(top_level: str) -> set[str]:
    return {
        f"{top_level}/{relative}" for relative in SDIST_ROOT_FILES
    } | {
        f"{top_level}/src/mtrack/{relative}" for relative in PYTHON_PACKAGE_FILES
    } | {
        f"{top_level}/src/mtrack.egg-info/{relative}"
        for relative in SDIST_EGG_INFO_FILES
    } | {
        f"{top_level}/tests/{relative}" for relative in SDIST_TEST_FILES
    }


def sdist_directories(top_level: str, files: set[str]) -> set[str]:
    result = {top_level}
    for filename in files:
        parent = PurePosixPath(filename).parent
        while parent.as_posix() not in {".", top_level}:
            result.add(parent.as_posix())
            parent = parent.parent
    return result


def unsafe_sdist(extra_directory: str | None = None) -> io.BytesIO:
    top_level = f"mtrack-{RELEASE_VERSION}"
    files = sdist_regular_files(top_level)
    directories = sdist_directories(top_level, files)
    if extra_directory:
        directories.add(extra_directory)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in sorted(directories):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            archive.addfile(info)
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = 0
            info.mode = 0o644
            archive.addfile(info, io.BytesIO())
    buffer.seek(0)
    return buffer


def check_sdist_directory_manifest() -> None:
    payload = unsafe_sdist(f"mtrack-{RELEASE_VERSION}/unreviewed")
    with tarfile.open(fileobj=payload, mode="r:") as archive:
        expect_refusal(
            lambda: validate_members(archive, f"mtrack-{RELEASE_VERSION}"),
            "sdist directories differ",
        )


def check_python_outputs(scratch: Path) -> None:
    original_output = build_python_release.OUTPUT
    try:
        output = scratch / "python-output"
        output.mkdir()
        build_python_release.OUTPUT = output
        artifact = scratch / f"mtrack-{RELEASE_VERSION}-py3-none-any.whl"
        artifact.write_bytes(b"reviewed artifact")
        victim = scratch / "python-victim"
        victim.write_bytes(b"do not overwrite")
        target = output / artifact.name
        target.symlink_to(victim)
        expect_refusal(lambda: build_python_release.emit(artifact), "unsafe entry")
        assert victim.read_bytes() == b"do not overwrite"

        target.unlink()
        os.link(victim, target)
        expect_refusal(lambda: build_python_release.emit(artifact), "unsafe entry")
        assert victim.read_bytes() == b"do not overwrite"

        target.unlink()
        output.rmdir()
        output.symlink_to(scratch)
        expect_refusal(
            lambda: build_python_release.emit(artifact),
            "output directory is symlinked",
        )
        assert victim.read_bytes() == b"do not overwrite"
    finally:
        build_python_release.OUTPUT = original_output


def check_failed_python_build_cannot_leave_stale_artifacts(scratch: Path) -> None:
    """Starting a build invalidates exact-name output before later failures."""

    original_output = build_python_release.OUTPUT
    try:
        output = scratch / "python-stale-output"
        output.mkdir()
        build_python_release.OUTPUT = output
        stale = {
            output / f"mtrack-{RELEASE_VERSION}-py3-none-any.whl": b"old wheel",
            output / f"mtrack-{RELEASE_VERSION}.tar.gz": b"old sdist",
        }
        for path, payload in stale.items():
            path.write_bytes(payload)

        build_python_release.prepare_output(RELEASE_VERSION)
        # Model a toolchain/source/build failure immediately after preflight.
        if any(path.exists() for path in stale):
            raise AssertionError("failed release attempt left stale exact-name artifacts")
        if list(output.iterdir()):
            raise AssertionError("release output preflight left an unexpected entry")

        interrupted = output / f".mtrack-{RELEASE_VERSION}.tar.gz.abcd1234.tmp"
        interrupted.write_bytes(b"private partial written by an interrupted builder")
        build_python_release.prepare_output(RELEASE_VERSION)
        if interrupted.exists():
            raise AssertionError("release preflight kept its own interrupted temp file")

        # A non-release file is preserved and diagnosed, but must not keep an
        # exact-name stale artifact alive for the default smoke commands.
        for path, payload in stale.items():
            path.write_bytes(payload)
        unrelated = output / "keep-me.txt"
        unrelated.write_bytes(b"unrelated user file")
        expect_refusal(
            lambda: build_python_release.prepare_output(RELEASE_VERSION),
            "unexpected file",
        )
        if any(path.exists() for path in stale):
            raise AssertionError("dirty output root kept stale release artifacts")
        if unrelated.read_bytes() != b"unrelated user file":
            raise AssertionError("output preflight changed an unrelated file")
        unrelated.unlink()

        victim = scratch / "python-unsafe-victim"
        victim.write_bytes(b"do not change")
        unsafe_cases = (
            (
                output / "unsafe-link",
                lambda path: path.symlink_to(victim),
                lambda path: path.unlink(),
            ),
            (
                output / "unsafe-hardlink",
                lambda path: os.link(victim, path),
                lambda path: path.unlink(),
            ),
            (
                output / "unsafe-directory",
                lambda path: path.mkdir(),
                lambda path: path.rmdir(),
            ),
        )
        for unsafe, create_unsafe, remove_unsafe in unsafe_cases:
            for path, payload in stale.items():
                path.write_bytes(payload)
            create_unsafe(unsafe)
            expect_refusal(
                lambda: build_python_release.prepare_output(RELEASE_VERSION),
                "unsafe entry",
            )
            if any(path.exists() for path in stale):
                raise AssertionError(
                    f"unsafe {unsafe.name} kept stale release artifacts"
                )
            if not unsafe.exists() or victim.read_bytes() != b"do not change":
                raise AssertionError(f"output preflight changed {unsafe.name}")
            remove_unsafe(unsafe)

        # Prove the real entry point, not merely the helper, performs that
        # invalidation before a later toolchain failure.
        for path, payload in stale.items():
            path.write_bytes(payload)
        original_version = build_python_release.importlib.metadata.version
        build_python_release.importlib.metadata.version = lambda _package: "0.0.0"
        try:
            expect_refusal(build_python_release.main, "toolchain does not match")
        finally:
            build_python_release.importlib.metadata.version = original_version
        if any(path.exists() for path in stale):
            raise AssertionError("main() left stale artifacts after toolchain refusal")
    finally:
        build_python_release.OUTPUT = original_output


def check_plugin_outputs(scratch: Path) -> None:
    original_dist = build_plugin.DIST
    original_stage = build_plugin.STAGE
    try:
        victim_directory = scratch / "plugin-victim-directory"
        victim_directory.mkdir()
        linked_dist = scratch / "linked-dist"
        linked_dist.symlink_to(victim_directory)
        build_plugin.DIST = linked_dist
        build_plugin.STAGE = linked_dist / "mtrack-plugin"
        expect_refusal(build_plugin.prepare_dist_root, "output directory is symlinked")

        output = scratch / "plugin-output"
        output.mkdir()
        build_plugin.DIST = output
        build_plugin.STAGE = output / "mtrack-plugin"
        stale = output / "mtrack-0.0.9.claude-plugin.zip"
        stale.write_bytes(b"stale")
        expect_refusal(
            lambda: build_plugin.validate_dist_root(RELEASE_VERSION),
            "not the exact current artifact set",
        )
        stale.unlink()
        victim = scratch / "plugin-victim"
        victim.write_bytes(b"do not overwrite")
        target = output / f"mtrack-{RELEASE_VERSION}.claude-plugin.zip.sha256"
        target.symlink_to(victim)
        expect_refusal(
            lambda: build_plugin.atomic_write(target, b"replacement"),
            "output target is unsafe",
        )
        assert victim.read_bytes() == b"do not overwrite"

        target.unlink()
        os.link(victim, target)
        expect_refusal(
            lambda: build_plugin.atomic_write(target, b"replacement"),
            "output target is unsafe",
        )
        assert victim.read_bytes() == b"do not overwrite"
    finally:
        build_plugin.DIST = original_dist
        build_plugin.STAGE = original_stage


def check_invalid_plugin_archive_is_not_committed(scratch: Path) -> None:
    """A rejected candidate must not replace the last reviewed archive."""

    original_dist = build_plugin.DIST
    original_stage = build_plugin.STAGE
    original_validate_tree = build_plugin.validate_exact_tree
    original_validate_zip = build_plugin.validate_plugin_zip
    try:
        output = scratch / "plugin-transaction"
        output.mkdir()
        stage = output / "mtrack-plugin"
        stage.mkdir()
        (stage / "candidate.txt").write_bytes(b"unreviewed candidate")
        build_plugin.DIST = output
        build_plugin.STAGE = stage

        archive = output / f"mtrack-{RELEASE_VERSION}.claude-plugin.zip"
        reviewed = b"previous reviewed archive"
        archive.write_bytes(reviewed)

        build_plugin.validate_exact_tree = lambda *_args, **_kwargs: None

        def reject_candidate(_archive: Path) -> None:
            raise SystemExit("deliberate archive validation failure")

        build_plugin.validate_plugin_zip = reject_candidate
        expect_refusal(
            lambda: build_plugin.write_zip(RELEASE_VERSION),
            "deliberate archive validation failure",
        )
        if archive.read_bytes() != reviewed:
            raise AssertionError(
                "a rejected plugin archive replaced the previous reviewed artifact"
            )
        temporary_files = list(output.glob(f".{archive.name}.*.tmp"))
        if temporary_files:
            raise AssertionError(
                f"rejected plugin archive left temporary files: {temporary_files}"
            )
    finally:
        build_plugin.DIST = original_dist
        build_plugin.STAGE = original_stage
        build_plugin.validate_exact_tree = original_validate_tree
        build_plugin.validate_plugin_zip = original_validate_zip


def check_plugin_checksum_failure_is_fail_closed(scratch: Path) -> None:
    """A sidecar failure must not leave an old digest beside new ZIP bytes."""

    original_dist = build_plugin.DIST
    original_stage = build_plugin.STAGE
    original_staged_files = build_plugin.STAGED_FILES
    original_validate_tree = build_plugin.validate_exact_tree
    original_validate_zip = build_plugin.validate_plugin_zip
    original_atomic_write = build_plugin.atomic_write
    try:
        output = scratch / "plugin-checksum-transaction"
        output.mkdir()
        stage = output / "mtrack-plugin"
        stage.mkdir()
        (stage / "candidate.txt").write_bytes(b"new candidate")
        build_plugin.DIST = output
        build_plugin.STAGE = stage
        build_plugin.STAGED_FILES = ("candidate.txt",)
        build_plugin.validate_exact_tree = lambda *_args, **_kwargs: None
        build_plugin.validate_plugin_zip = lambda *_args, **_kwargs: None

        archive = output / f"mtrack-{RELEASE_VERSION}.claude-plugin.zip"
        checksum = archive.with_suffix(f"{archive.suffix}.sha256")
        archive.write_bytes(b"previous reviewed archive")
        checksum.write_text(
            f"{'0' * 64}  {archive.name}\n",
            encoding="utf-8",
        )

        def fail_sidecar(*_args: object, **_kwargs: object) -> None:
            raise OSError("deliberate sidecar write failure")

        build_plugin.atomic_write = fail_sidecar
        try:
            build_plugin.write_zip(RELEASE_VERSION)
        except OSError as error:
            if "deliberate sidecar write failure" not in str(error):
                raise
        else:
            raise AssertionError("injected checksum failure unexpectedly succeeded")
        if checksum.exists():
            raise AssertionError(
                "checksum failure left a stale digest beside the new plugin archive"
            )

        # The failed update must be self-healing: a normal retry recreates an
        # exact digest pair without manual cleanup.
        build_plugin.atomic_write = original_atomic_write
        rebuilt, digest = build_plugin.write_zip(RELEASE_VERSION)
        expected = f"{digest}  {rebuilt.name}\n"
        if checksum.read_text(encoding="utf-8") != expected:
            raise AssertionError("plugin checksum retry did not authenticate the rebuilt ZIP")
    finally:
        build_plugin.DIST = original_dist
        build_plugin.STAGE = original_stage
        build_plugin.STAGED_FILES = original_staged_files
        build_plugin.validate_exact_tree = original_validate_tree
        build_plugin.validate_plugin_zip = original_validate_zip
        build_plugin.atomic_write = original_atomic_write


def check_plugin_build_environment() -> None:
    dirty = {
        "PATH": "/reviewed/bin",
        "MTRACK_PYTHON": "/reviewed/python",
        "MTRACK_VIEWER_BUNDLE": "/unreviewed/viewer.js",
        "MTRACK_VIEWER_CSS": "/unreviewed/viewer.css",
        "MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER": "1",
    }
    assert build_plugin.production_build_environment(dirty) == {
        "PATH": "/reviewed/bin",
        "MTRACK_PYTHON": "/reviewed/python",
    }


def check_plugin_determinism_from_linked_worktree(scratch: Path) -> None:
    """A standard worktree `.git` file must not disable scratch rebuilds."""

    original_root = build_plugin.ROOT
    original_paths = build_plugin.verification_source_paths
    original_tools = build_plugin.SHARED_BUILD_TOOL_TREES
    original_bundled = build_plugin.BUNDLED_DEPENDENCY_TREES
    try:
        source = scratch / "linked-worktree-source"
        source.mkdir()
        (source / ".git").write_text(
            "gitdir: /tmp/example-common-git/worktrees/mtrack\n",
            encoding="utf-8",
        )
        (source / "tracked.txt").write_text("reviewed source\n", encoding="utf-8")
        build_plugin.ROOT = source
        build_plugin.verification_source_paths = lambda: [Path("tracked.txt")]
        build_plugin.SHARED_BUILD_TOOL_TREES = ()
        build_plugin.BUNDLED_DEPENDENCY_TREES = ()

        destination = scratch / "linked-worktree-build"
        build_plugin.prepare_verification_root(destination)
        if not (destination / ".git").is_dir():
            raise AssertionError("scratch verification root has no private Git directory")
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z"],
            cwd=destination,
        ).decode().split("\0")
        if [path for path in tracked if path] != ["tracked.txt"]:
            raise AssertionError(f"scratch Git index did not bind the copied source set: {tracked}")
    finally:
        build_plugin.ROOT = original_root
        build_plugin.verification_source_paths = original_paths
        build_plugin.SHARED_BUILD_TOOL_TREES = original_tools
        build_plugin.BUNDLED_DEPENDENCY_TREES = original_bundled


def check_symlinked_smoke_interpreter(scratch: Path) -> None:
    """Prove release smoke keeps the virtualenv path and its site-packages."""

    environment = scratch / "symlinked-smoke-env"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    interpreter = environment / "bin" / "python"
    if not interpreter.is_symlink():
        raise AssertionError("the adversarial smoke environment did not create a symlinked Python")

    selected = Path(build_plugin.smoke_python_path(str(interpreter)))
    if selected != interpreter:
        raise AssertionError(f"release smoke changed the interpreter path: {selected}")
    if selected == interpreter.resolve():
        raise AssertionError("release smoke resolved through the virtualenv interpreter symlink")

    purelib = Path(
        subprocess.check_output(
            [
                str(selected),
                "-I",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    sentinel = purelib / "mtrack_release_site_sentinel.py"
    sentinel.write_text("VALUE = 'site-packages-preserved'\n", encoding="utf-8")
    observed_text = subprocess.check_output(
        [
            str(selected),
            "-I",
            "-c",
            (
                "import json, sys, mtrack_release_site_sentinel as sentinel; "
                "print(json.dumps([sys.prefix, sentinel.VALUE]))"
            ),
        ],
        text=True,
    ).strip()
    observed = json.loads(observed_text)
    if (
        not isinstance(observed, list)
        or len(observed) != 2
        or not isinstance(observed[0], str)
        or Path(observed[0]).resolve() != environment.resolve()
        or observed[1] != "site-packages-preserved"
    ):
        raise AssertionError(
            "symlinked virtualenv site-packages were not preserved: "
            f"{observed_text}"
        )


def main() -> int:
    check_sdist_directory_manifest()
    check_plugin_build_environment()
    with tempfile.TemporaryDirectory(prefix="mtrack-release-safety-") as raw:
        scratch = Path(raw)
        check_python_outputs(scratch)
        check_failed_python_build_cannot_leave_stale_artifacts(scratch)
        check_plugin_outputs(scratch)
        check_invalid_plugin_archive_is_not_committed(scratch)
        check_plugin_checksum_failure_is_fail_closed(scratch)
        check_plugin_determinism_from_linked_worktree(scratch)
        check_symlinked_smoke_interpreter(scratch)
    print(
        "release safety smoke passed: exact sdist directories and "
        "symlink/hardlink output targets refused; failed Python builds cannot "
        "leave stale exact-name artifacts and interrupted builder temps are "
        "reclaimed; symlinked virtualenv "
        "site-packages preserved; invalid archive candidates not committed; "
        "checksum update failures leave no stale digest and retry cleanly; "
        "linked-worktree scratch roots supported; ambient viewer build inputs stripped"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

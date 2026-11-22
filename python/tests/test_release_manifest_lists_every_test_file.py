"""Every file in ``python/tests`` must be listed in ``PYTHON_TEST_FILES``.

``scripts/build_python_release.py`` refuses a checkout whose ``python/tests``
differs from the hand-maintained ``PYTHON_TEST_FILES`` tuple in
``scripts/release_files.py``. Without this test the suite stays green after a
new test file is added, and the refusal appears only at release time. This
test reports the same difference while the change is still being made.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
MANIFEST = TESTS.parents[1] / "scripts" / "release_files.py"
IGNORED_PARTS = {"__pycache__", ".pytest_cache"}


def _manifest_test_files() -> set[str]:
    spec = importlib.util.spec_from_file_location("_release_files", MANIFEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return set(module.PYTHON_TEST_FILES)


def _files_on_disk() -> set[str]:
    return {
        path.relative_to(TESTS).as_posix()
        for path in TESTS.rglob("*")
        if path.is_file()
        and not IGNORED_PARTS.intersection(path.relative_to(TESTS).parts)
    }


@pytest.mark.skipif(
    not MANIFEST.is_file(),
    reason="scripts/release_files.py is absent: not a full repository checkout",
)
def test_python_tests_match_the_release_manifest() -> None:
    listed = _manifest_test_files()
    on_disk = _files_on_disk()
    unlisted = sorted(on_disk - listed)
    missing = sorted(listed - on_disk)
    assert not unlisted and not missing, (
        "python/tests and PYTHON_TEST_FILES in scripts/release_files.py differ, "
        "so scripts/build_python_release.py will refuse this checkout.\n"
        f"  on disk, not listed: {unlisted}\n"
        f"  listed, not on disk: {missing}\n"
        "Add each new test file's name to PYTHON_TEST_FILES (keep the tuple "
        "sorted), or remove the name of a file you renamed or deleted. A "
        "scratch file that should not ship does not belong in python/tests."
    )

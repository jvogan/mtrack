"""Semantic checks for release-visible structured configuration."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

from scripts.check_structured_files import load_yaml_documents, validate_github_workflow


def _workflow(job: dict[str, object]) -> list[dict[str, object]]:
    if "steps" in job and "timeout-minutes" not in job:
        job = {"timeout-minutes": 10, **job}
    return [{"jobs": {"test": job}}]


def test_workflow_validator_accepts_local_and_reusable_jobs() -> None:
    validate_github_workflow(
        [
            {
                "jobs": {
                    "local": {
                        "timeout-minutes": 10,
                        "steps": [{"run": "echo ok"}],
                    },
                    "reused": {
                        "uses": "owner/repo/.github/workflows/test.yml@commit"
                    },
                }
            }
        ]
    )


@pytest.mark.parametrize(
    ("job", "message"),
    [
        ({"steps": [{"name": "does nothing"}]}, "exactly one of run or uses"),
        ({"steps": [{"run": "   "}]}, "has empty run"),
        (
            {"steps": [{"run": "echo ok", "uses": "owner/action@commit"}]},
            "exactly one of run or uses",
        ),
        (
            {"steps": [{"run": "echo ok"}], "uses": "owner/workflow@commit"},
            "exactly one of steps or uses",
        ),
    ],
)
def test_workflow_validator_rejects_non_executable_shapes(
    job: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_github_workflow(_workflow(job))


@pytest.mark.parametrize("timeout", [None, 0, 361, True, "10"])
def test_workflow_validator_requires_bounded_literal_job_timeout(
    timeout: object,
) -> None:
    job: dict[str, object] = {"steps": [{"run": "echo ok"}]}
    if timeout is not None:
        job["timeout-minutes"] = timeout
    with pytest.raises(ValueError, match="timeout-minutes"):
        validate_github_workflow([{"jobs": {"test": job}}])


def test_yaml_loader_rejects_duplicate_mapping_keys() -> None:
    with pytest.raises(yaml.YAMLError, match="duplicate key 'if'"):
        load_yaml_documents(
            "steps:\n"
            "  - uses: owner/action@commit\n"
            "    if: first\n"
            "    if: second\n"
        )


def test_outside_a_git_checkout_the_check_says_so_without_a_traceback(tmp_path: Path) -> None:
    """It called git ls-files with check=True and printed CalledProcessError."""
    script = Path(__file__).resolve().parents[2] / "scripts" / "check_structured_files.py"
    (tmp_path / "scripts").mkdir()
    shutil.copy(script, tmp_path / "scripts" / script.name)
    environment = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)}
    completed = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / script.name)],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 1
    assert "Traceback" not in completed.stderr
    assert completed.stderr.startswith("check_structured_files.py needs a git checkout")
    assert "Run it from a clone of the repository." in completed.stderr

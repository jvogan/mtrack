#!/usr/bin/env python3
"""Strictly parse release-visible JSON/YAML and validate workflow steps."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import yaml
from yaml.constructor import ConstructorError


ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 20 * 1024 * 1024


NEEDS_CHECKOUT = (
    "check_structured_files.py needs a git checkout: it checks the files git "
    "tracks, plus new files git does not ignore, and only git can list those. "
    "A walk of the folder would also check build outputs and installed "
    "packages, so a pass or a failure would say nothing about the release. "
    "Run it from a clone of the repository."
)


def repository_paths(patterns: tuple[str, ...]) -> list[Path]:
    try:
        completed = subprocess.run(
            [
                "git",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
                "--",
                *patterns,
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )
    except FileNotFoundError:
        raise SystemExit(NEEDS_CHECKOUT + " (git is not installed here.)") from None
    except subprocess.CalledProcessError as error:
        said = (error.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise SystemExit(
            NEEDS_CHECKOUT + (f" git said: {said[0]}" if said else "")
        ) from None
    paths: list[Path] = []
    for raw in completed.stdout.split(b"\0"):
        if not raw:
            continue
        relative = Path(raw.decode("utf-8"))
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"structured source is missing or symlinked: {relative}")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise SystemExit(
                f"structured source exceeds {MAX_FILE_BYTES} bytes: {relative}"
            )
        paths.append(path)
    return sorted(set(paths))


def reject_duplicate_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def reject_nonstandard_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON numeric constant: {value}")


class UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses duplicate mapping keys."""


def construct_unique_mapping(
    loader: UniqueKeyLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError as error:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found unhashable key",
                key_node.start_mark,
            ) from error
        if duplicate:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    construct_unique_mapping,
)


def parse_json(path: Path) -> None:
    with path.open(encoding="utf-8") as source:
        json.load(
            source,
            object_pairs_hook=reject_duplicate_json,
            parse_constant=reject_nonstandard_json_constant,
        )


def load_yaml_documents(source: str) -> list[Any]:
    return list(yaml.load_all(source, Loader=UniqueKeyLoader))


def validate_github_workflow(documents: list[Any]) -> None:
    """Reject workflow steps that GitHub Actions cannot execute."""

    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise ValueError("GitHub Actions workflow must contain one mapping document")
    jobs = documents[0].get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError("GitHub Actions workflow must define a non-empty jobs mapping")
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            raise ValueError(f"workflow job {job_name!r} must be a mapping")
        modes = [mode for mode in ("steps", "uses") if mode in job]
        if len(modes) != 1:
            raise ValueError(
                f"workflow job {job_name!r} must define exactly one of steps or uses"
            )
        if modes[0] == "uses":
            # Reusable-workflow jobs use ``uses`` at job scope instead.
            if not isinstance(job["uses"], str) or not job["uses"].strip():
                raise ValueError(f"workflow job {job_name!r} has empty uses")
            continue
        timeout = job.get("timeout-minutes")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int)
            or not 1 <= timeout <= 360
        ):
            raise ValueError(
                f"workflow job {job_name!r} with local steps must define "
                "timeout-minutes as an integer from 1 through 360"
            )
        steps = job["steps"]
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"workflow job {job_name!r} must define non-empty steps")
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                raise ValueError(
                    f"workflow job {job_name!r} step {index} must be a mapping"
                )
            modes = [mode for mode in ("run", "uses") if mode in step]
            if len(modes) != 1:
                raise ValueError(
                    f"workflow job {job_name!r} step {index} must define exactly "
                    "one of run or uses"
                )
            value = step[modes[0]]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"workflow job {job_name!r} step {index} has empty "
                    f"{modes[0]}"
                )


def parse_yaml(path: Path) -> None:
    with path.open(encoding="utf-8") as source:
        documents = load_yaml_documents(source.read())
    if path.parent == ROOT / ".github" / "workflows":
        validate_github_workflow(documents)


def main() -> int:
    json_paths = repository_paths(("*.json",))
    yaml_paths = repository_paths(("*.yml", "*.yaml", "*.cff"))
    failures: list[str] = []
    for path in json_paths:
        try:
            parse_json(path)
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
            failures.append(f"{path.relative_to(ROOT)}: {error}")
    for path in yaml_paths:
        try:
            parse_yaml(path)
        except (OSError, UnicodeError, ValueError, yaml.YAMLError) as error:
            failures.append(f"{path.relative_to(ROOT)}: {error}")
    if failures:
        raise SystemExit(
            "structured-file parsing failed:\n  " + "\n  ".join(failures)
        )
    print(
        "structured-file parse passed: "
        f"{len(json_paths)} JSON and {len(yaml_paths)} YAML/CFF files"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

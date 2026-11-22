"""Recording-stack checks shared by committed generated-artifact tests.

Generated HTML and kymograph records can contain codec bytes or last-bit float
spellings that legitimately vary between supported dependency stacks. Tests
still require two live builds to be byte-identical everywhere, but compare those
live bytes with the committed copy only when the artifact's own exact runtime
provenance matches. Artifacts without a full receipt use the committed e2e stack
snapshot as a fallback. Source-tree and parameter-profile identities are checked
before either decision: changing platforms must never turn a stale scientific
record into a skip.
"""

from __future__ import annotations

import json
import platform
from importlib.metadata import version
from pathlib import Path


STACK_FIELDS = (
    "python_version",
    "platform",
    "system",
    "machine",
    "numpy_version",
    "scipy_version",
    "scikit_image_version",
    "pillow_version",
    "tifffile_version",
)

# These fields either change serializer/codec output or are written verbatim into
# every execution receipt. The remaining STACK_FIELDS are required provenance,
# but do not themselves occur in the generated artifact as independent values.
BYTE_STACK_FIELDS = (
    "platform",
    "numpy_version",
    "scipy_version",
    "scikit_image_version",
    "pillow_version",
    "tifffile_version",
)

EXECUTION_IDENTITY_FIELDS = (
    "source_tree_sha256",
    "parameter_profile_sha256",
)

EXECUTION_RUNTIME_FIELDS = (
    "semantic_version",
    "python_version",
    "platform",
    "implementation",
)


def _live_stack() -> dict[str, str]:
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "numpy_version": version("numpy"),
        "scipy_version": version("scipy"),
        "scikit_image_version": version("scikit-image"),
        "pillow_version": version("Pillow"),
        "tifffile_version": version("tifffile"),
    }


def _read_recorded_stack(snapshot: Path) -> dict[str, str]:
    if not snapshot.is_file():
        raise FileNotFoundError(
            f"{snapshot} is absent; canonical artifact stack evidence is required"
        )
    try:
        document = json.loads(snapshot.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{snapshot} is not valid JSON: {exc}") from exc
    environment = document.get("environment")
    if not isinstance(environment, dict):
        raise ValueError(f"{snapshot} has no environment object")
    missing = [
        key
        for key in STACK_FIELDS
        if not isinstance(environment.get(key), str) or not environment[key].strip()
    ]
    if missing:
        raise ValueError(
            f"{snapshot} has incomplete artifact stack evidence: {', '.join(missing)}"
        )
    return {key: environment[key] for key in STACK_FIELDS}


def stack_difference(snapshot: Path) -> dict[str, tuple[str | None, str | None]]:
    """Return ``recorded -> live`` differences for artifact-producing tools."""
    recorded = _read_recorded_stack(snapshot)
    live = _live_stack()
    differences = {
        key: (recorded.get(key), live.get(key))
        for key in BYTE_STACK_FIELDS
        if recorded.get(key) != live.get(key)
    }
    # The full version is present in the execution receipt. Even a patch-only
    # difference therefore changes bytes, independent of whether Python's JSON
    # spelling changed.
    if recorded["python_version"] != live["python_version"]:
        differences = {
            "python_version": (recorded["python_version"], live["python_version"]),
            **differences,
        }
    return differences


def _execution_identity(
    receipt: object,
    artifact: str,
) -> dict[str, str]:
    if not isinstance(receipt, dict):
        raise ValueError(f"{artifact} has no execution receipt")
    identity: dict[str, str] = {}
    for field in EXECUTION_IDENTITY_FIELDS:
        value = receipt.get(field)
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
        ):
            raise ValueError(
                f"{artifact} execution.{field} is not a lowercase sha256"
            )
        identity[field] = value
    return identity


def assert_execution_identity_matches(
    recorded_receipt: object,
    fresh_receipt: object,
    artifact: str,
) -> None:
    """Require stable scientific/build identity before excusing runtime bytes."""
    recorded = _execution_identity(recorded_receipt, f"recorded {artifact}")
    fresh = _execution_identity(fresh_receipt, f"fresh {artifact}")
    changed = [
        f"{field}: {recorded[field]} -> {fresh[field]}"
        for field in EXECUTION_IDENTITY_FIELDS
        if recorded[field] != fresh[field]
    ]
    if changed:
        raise AssertionError(
            f"{artifact} was generated from another source or parameter profile; "
            "runtime provenance cannot excuse stale identity:\n  "
            + "\n  ".join(changed)
            + "\nAny change to the package source causes this. Regenerate the "
            "committed demos and commit them with the change: the commands are "
            "in AGENTS.md, section 5 (Traps), and docs/RELEASE.md, section 2."
        )


def _execution_runtime_difference(
    recorded_receipt: object,
    fresh_receipt: object,
    artifact: str,
) -> dict[str, tuple[str | None, str | None]]:
    if not isinstance(recorded_receipt, dict) or not isinstance(fresh_receipt, dict):
        raise ValueError(f"{artifact} has no execution receipt")
    differences: dict[str, tuple[str | None, str | None]] = {}
    for field in EXECUTION_RUNTIME_FIELDS:
        recorded = recorded_receipt.get(field)
        fresh = fresh_receipt.get(field)
        if recorded != fresh:
            differences[f"execution.{field}"] = (
                None if recorded is None else str(recorded),
                None if fresh is None else str(fresh),
            )

    recorded_dependencies = recorded_receipt.get("dependencies")
    fresh_dependencies = fresh_receipt.get("dependencies")
    if not isinstance(recorded_dependencies, dict) or not isinstance(
        fresh_dependencies, dict
    ):
        raise ValueError(f"{artifact} execution receipt has no dependencies object")
    for dependency in sorted(set(recorded_dependencies) | set(fresh_dependencies)):
        recorded = recorded_dependencies.get(dependency)
        fresh = fresh_dependencies.get(dependency)
        if recorded != fresh:
            differences[f"execution.dependencies.{dependency}"] = (
                None if recorded is None else str(recorded),
                None if fresh is None else str(fresh),
            )
    return differences


def recording_stack_skip_reason(
    snapshot: Path | None,
    artifact: str,
    *,
    recorded_execution: object | None = None,
    fresh_execution: object | None = None,
) -> str | None:
    """Explain why ``artifact`` cannot be compared to canonical whole bytes."""
    if (recorded_execution is None) != (fresh_execution is None):
        raise ValueError(
            "recorded_execution and fresh_execution must be supplied together"
        )
    if recorded_execution is not None and fresh_execution is not None:
        assert_execution_identity_matches(
            recorded_execution,
            fresh_execution,
            artifact,
        )
        differences = _execution_runtime_difference(
            recorded_execution,
            fresh_execution,
            artifact,
        )
    else:
        if snapshot is None:
            raise ValueError(
                "a stack snapshot is required when execution receipts are absent"
            )
        differences = stack_difference(snapshot)
    if not differences:
        return None
    detail = "; ".join(
        f"{key}: {recorded!r} -> {live!r}"
        for key, (recorded, live) in differences.items()
    )
    return (
        f"{artifact} was generated on another supported dependency stack; "
        "live-build determinism and semantic invariants passed, but committed "
        f"whole bytes are stack-specific ({detail})"
    )

"""Bounded execution provenance shared by scientific document writers.

The semantic version alone cannot distinguish a tagged release from a later
source checkout.  This module records both the runtime stack and a digest of
the exact installed Python source.  The content digest is the stable build
identifier: live Git ``HEAD``/dirty state is deliberately not embedded because
a generated artifact committed with its source cannot contain the hash of the
commit that does not exist yet.  Release machinery checks Git independently.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
from importlib import metadata
import json
import platform
from pathlib import Path
import sys
from typing import Any, Mapping

from . import __version__


_DEPENDENCIES = (
    "numpy",
    "scipy",
    "pandas",
    "scikit-image",
    "tifffile",
    "imageio",
    "pillow",
)


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@lru_cache(maxsize=1)
def source_tree_sha256() -> str:
    """Digest the installed analysis implementation, independent of Git."""
    package = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix not in {".py", ".json"}:
            continue
        relative = path.relative_to(package).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=1)
def _dependency_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in _DEPENDENCIES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def execution_receipt(
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the bounded, JSON-safe receipt embedded in scientific records."""
    clean_params = {
        key: value
        for key, value in dict(params or {}).items()
        if key not in {"execution", "viewer"}
    }
    return {
        "semantic_version": __version__,
        # Reserved nullable v1 fields.  Git state is checked by the release
        # gate rather than stamped into deterministic generated artifacts.
        "source_revision": None,
        "source_dirty": None,
        "source_tree_sha256": source_tree_sha256(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "implementation": sys.implementation.name,
        "dependencies": _dependency_versions(),
        "parameter_profile_sha256": _canonical_digest(clean_params),
    }

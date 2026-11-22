#!/usr/bin/env python
"""Fetch the pinned SynthMT real-IRM annotation set into gitignored ``data/``.

The dataset is a 29 MB Parquet file containing 66 static 512 x 512 IRM images
and one human instance-mask stack per image.  This command deliberately does
not use the Hugging Face ``datasets`` client: the exact repository revision,
byte count, SHA-256, and destination are declared in
``research/synthmt-real-irm/manifest.json`` and verified here.

Examples
--------
    .venv/bin/python scripts/fetch_synthmt_real_irm.py
    .venv/bin/python scripts/fetch_synthmt_real_irm.py --check-only

Downloaded bytes stay under ``data/``, which is gitignored.  The dataset card
declares CC-BY-4.0, while the pinned repository has no sibling LICENSE file;
the manifest records both facts and the required attribution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "research" / "synthmt-real-irm" / "manifest.json"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CHUNK_BYTES = 1024 * 1024


class AcquisitionError(RuntimeError):
    """The manifest or downloaded artifact failed a provenance check."""


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    """Load and validate the acquisition fields used by this script."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AcquisitionError(f"cannot read manifest {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise AcquisitionError(f"{path}: top level must be a JSON object")
    if value.get("manifest_version") != 1:
        raise AcquisitionError(
            f"{path}: expected manifest_version 1, got "
            f"{value.get('manifest_version')!r}"
        )

    dataset = value.get("dataset")
    artifact = value.get("artifact")
    licence = value.get("licence")
    if not isinstance(dataset, dict) or not isinstance(artifact, dict):
        raise AcquisitionError(f"{path}: dataset and artifact must be objects")
    if not isinstance(licence, dict):
        raise AcquisitionError(f"{path}: licence must be an object")

    revision = dataset.get("revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise AcquisitionError(f"{path}: dataset.revision must be a 40-hex commit")
    url = artifact.get("url")
    if (
        not isinstance(url, str)
        or not url.startswith("https://")
        or revision not in url
    ):
        raise AcquisitionError(
            f"{path}: artifact.url must be HTTPS and pin dataset.revision"
        )
    local_path = artifact.get("local_path")
    if (
        not isinstance(local_path, str)
        or Path(local_path).is_absolute()
        or ".." in Path(local_path).parts
        or Path(local_path).parts[:1] != ("data",)
    ):
        raise AcquisitionError(
            f"{path}: artifact.local_path must be a relative path under data/"
        )
    expected_bytes = artifact.get("bytes")
    if (
        isinstance(expected_bytes, bool)
        or not isinstance(expected_bytes, int)
        or expected_bytes <= 0
    ):
        raise AcquisitionError(f"{path}: artifact.bytes must be a positive integer")
    digest = artifact.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        raise AcquisitionError(
            f"{path}: artifact.sha256 must be 64 lowercase hexadecimal characters"
        )
    if artifact.get("magic") != "PAR1":
        raise AcquisitionError(f"{path}: artifact.magic must be 'PAR1'")
    if licence.get("declared") != "CC-BY-4.0":
        raise AcquisitionError(
            f"{path}: expected the observed CC-BY-4.0 declaration, got "
            f"{licence.get('declared')!r}"
        )
    return value


def sha256_file(path: Path) -> str:
    """Return a streaming SHA-256 without loading the Parquet file in memory."""
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def verify_artifact(path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Verify byte count, SHA-256, and both Parquet magic markers."""
    artifact = manifest["artifact"]
    if not path.is_file():
        raise AcquisitionError(f"artifact not found: {path}")
    observed_bytes = path.stat().st_size
    expected_bytes = int(artifact["bytes"])
    if observed_bytes != expected_bytes:
        raise AcquisitionError(
            f"{path}: expected {expected_bytes:,} bytes, found {observed_bytes:,}"
        )
    with path.open("rb") as handle:
        head = handle.read(4)
        handle.seek(-4, os.SEEK_END)
        tail = handle.read(4)
    if head != b"PAR1" or tail != b"PAR1":
        raise AcquisitionError(
            f"{path}: not a complete Parquet file "
            f"(head={head!r}, tail={tail!r})"
        )
    observed_sha256 = sha256_file(path)
    if observed_sha256 != artifact["sha256"]:
        raise AcquisitionError(
            f"{path}: SHA-256 mismatch; expected {artifact['sha256']}, "
            f"found {observed_sha256}"
        )
    return {
        "path": str(path),
        "bytes": observed_bytes,
        "sha256": observed_sha256,
        "parquet_magic": True,
    }


def download_artifact(
    destination: Path, manifest: dict[str, Any], *, quiet: bool = False
) -> dict[str, Any]:
    """Download through a temporary file and atomically install after verification."""
    if destination.exists():
        try:
            result = verify_artifact(destination, manifest)
        except AcquisitionError as exc:
            raise AcquisitionError(
                f"{exc}. Refusing to overwrite an existing file; move it aside "
                "and run the command again."
            ) from exc
        if not quiet:
            print(
                f"have {destination}  {result['bytes']:,} bytes  "
                f"sha256:{result['sha256']}"
            )
        return result

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Request construction can reject malformed direct API input. Do it before
    # acquiring a staging descriptor so that failure cannot leave an empty
    # sibling behind.
    request = urllib.request.Request(
        manifest["artifact"]["url"],
        headers={"User-Agent": "mtrack-synthmt-real-validation/1"},
    )
    # The staging name must be unique.  A deterministic ``<dest>.part`` path
    # could belong to another interrupted process (or to the user), and
    # deleting it here would be an unrelated destructive action. Keep the
    # returned descriptor open: closing it and reopening ``staging`` by name
    # would reintroduce a symlink-swap window before the first downloaded byte.
    staging_fd, staging_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".part",
        dir=destination.parent,
    )
    staging = Path(staging_name)
    try:
        handle = os.fdopen(staging_fd, "wb")
        staging_fd = -1
        # Own the descriptor before opening the network response. If another
        # same-user process swaps the staging pathname while urlopen blocks,
        # bytes continue to the already-open private inode and verification
        # fails closed instead of following the replacement link.
        with handle:
            with urllib.request.urlopen(request) as response:  # noqa: S310
                while chunk := response.read(_CHUNK_BYTES):
                    handle.write(chunk)
    except urllib.error.HTTPError as exc:
        staging.unlink(missing_ok=True)
        raise AcquisitionError(
            f"{manifest['artifact']['url']} -> HTTP {exc.code} {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        staging.unlink(missing_ok=True)
        raise AcquisitionError(
            f"{manifest['artifact']['url']} -> {exc.reason}"
        ) from exc
    except BaseException:
        if staging_fd >= 0:
            os.close(staging_fd)
        staging.unlink(missing_ok=True)
        raise

    try:
        result = verify_artifact(staging, manifest)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    staging.replace(destination)
    result["path"] = str(destination)
    if not quiet:
        print(
            f"fetched {destination}  {result['bytes']:,} bytes  "
            f"sha256:{result['sha256']}"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--dest",
        type=Path,
        help="override the gitignored destination declared by the manifest",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="verify an existing file without network access",
    )
    parser.add_argument(
        "--print-attribution",
        action="store_true",
        help="print the dataset attribution recorded in the manifest",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    destination = (
        args.dest
        if args.dest is not None
        else REPO_ROOT / manifest["artifact"]["local_path"]
    )
    try:
        result = (
            verify_artifact(destination, manifest)
            if args.check_only
            else download_artifact(destination, manifest)
        )
    except AcquisitionError as exc:
        parser.exit(2, f"fetch_synthmt_real_irm: {exc}\n")

    if args.check_only:
        print(
            f"verified {destination}  {result['bytes']:,} bytes  "
            f"sha256:{result['sha256']}"
        )
    if args.print_attribution:
        print(manifest["licence"]["attribution"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

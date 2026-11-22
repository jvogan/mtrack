"""The verified dataset registry: fetch real microscopy data, load it, score it.

``data/registry.json`` is the machine-readable catalogue of every real dataset
this project is tested against. This module is the programmatic interface to it.

Why a registry at all
---------------------
The registry records calibration, file identity and licence terms.

**Calibration.** Zenodo 6850280 has 167 EB3 timepoints at 43 nm per pixel and
2 s per frame. Its header describes ImageJ slices and supplies no time interval.
The loader treats the default ImageJ inch unit as uncalibrated. The registry
records the two measured values and their source.

**File identity.** BioStudies can return HTTP 200 with a 14,750-byte HTML error
page. A figshare redirect can reject HEAD with 403. Use :func:`verify_file` to
check the byte count, magic bytes and SHA-256 when recorded.

**Dataset licences.** Use :data:`LICENCE_TIERS`, :func:`may_fetch_by_default`
and :func:`may_redistribute` to check download and redistribution separately.
The ``noncommercial`` and ``unknown`` tiers require ``allow_noncommercial=True``
and disallow redistribution. The ``policy`` tier permits default downloads
and disallows redistribution.

Ground truth
------------
:func:`load_ground_truth` parses the four formats real ground truth actually
arrives in, into the project's :class:`~mtrack.types.GroundTruth`, and tags each
with a ``reference_kind`` saying **what it licenses you to claim**:

``trackmate-xml`` → ``tool-output``
    TrackMate's exported tracks. Both the simplified ``<Tracks>`` export and a
    full ``<TrackMate><Model>`` session file are read. **A TrackMate reference
    is that tool's output, not annotated truth** — recall against it is
    interpretable, precision against it is not an error rate.
``isbi-xml`` → ``true-ground-truth``
    The ISBI Particle Tracking Challenge's ``TrackContestISBI2012`` annotation,
    which *is* genuine truth: it was generated with the pixels. Precision
    against it is a real false-positive rate.
``ctc`` → ``topology-only``
    Cell Tracking Challenge ``res_track.txt``. Track lifetimes without
    positions, so localisation metrics are meaningless and the coordinates come
    back as ``NaN`` rather than as something invented.
``mtrack-curated`` → ``human-curated``
    An ``mtrack.groundtruth.v1`` document exported from human-verified tracks in
    the viewer. This is how a real movie becomes a first-class benchmark
    dataset — see ``docs/DATA_WORKFLOW.md`` and :func:`register_curated`.

Coordinates
-----------
Every XML format here writes ``x`` for the **column** and ``y`` for the **row**;
mtrack uses ``x_px`` for the column and ``y_px`` for the row, so the names map
straight across. The EB1 reference uses a 288-pixel width and 352-pixel height.
"""

from __future__ import annotations

import fnmatch
import hashlib
import http.client
import io
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Sequence

import numpy as np
import pandas as pd

from .types import (
    POINT_COLUMNS,
    SEGMENT_COLUMNS,
    MAX_SAFE_INTEGER,
    Calibration,
    GroundTruth,
    Movie,
    SourceMeta,
    _safe_finite_number,
    _safe_whole_number,
    _positive_bytes_from_env,
    _safe_value_repr,
    _validate_point_table,
    empty_frame,
)

__all__ = [
    "DatasetError",
    "DatasetNotFound",
    "LicenceError",
    "VerificationError",
    "LICENCE_TIERS",
    "may_fetch_by_default",
    "may_redistribute",
    "GROUND_TRUTH_KINDS",
    "SCHEMA_REGISTRY",
    "registry_path",
    "data_dir",
    "load_registry",
    "list_datasets",
    "get_dataset",
    "validate_registry",
    "local_path",
    "verify_file",
    "is_available",
    "fetch",
    "load",
    "load_ground_truth",
    "read_trackmate_xml",
    "read_isbi_xml",
    "read_ctc",
    "read_mtrack_groundtruth",
    "register_curated",
]

SCHEMA_REGISTRY = "mtrack.datasets.v1"

#: What each tier permits. The tier is the *only* field that gates behaviour.
#:
#: ``unknown`` deliberately behaves like ``noncommercial``: no licence
#: identifier at the source means all rights reserved, which is stricter than
#: non-commercial, not looser. Both need an explicit opt-in.
#:
#: ``policy`` is the tier for a deposit that carries no per-record licence but
#: sits under a repository-wide rights statement broad enough to permit use —
#: EMBL-EBI's Terms of Use over a BioImage Archive accession, for instance.
#: That is a real basis to fetch and analyse, and it is *not* a grant to
#: redistribute, so it is neither ``permissive`` nor ``unknown``.
LICENCE_TIERS: dict[str, str] = {
    "permissive": "CC0 or CC-BY. Fetched by default; may be vendored with attribution.",
    "policy": "No per-record licence; a repository-wide policy permits use. "
              "Fetched by default; never vendored or redistributed.",
    "noncommercial": "Non-commercial terms. Explicit opt-in to fetch; never commit.",
    "unknown": "No licence seen at the source. Treated as all-rights-reserved.",
}

#: Tiers that :func:`fetch` will download without ``allow_noncommercial=True``.
_FETCHABLE_BY_DEFAULT = frozenset({"permissive", "policy"})

#: Tiers whose bytes may be committed to this repository or shipped inside a
#: release artefact. Deliberately narrower than :data:`_FETCHABLE_BY_DEFAULT`:
#: ``policy`` data is freely fetchable and still may not be redistributed.
_REDISTRIBUTABLE = frozenset({"permissive"})

# Archive preflight bounds. The expansion budget scales with the downloaded
# bytes so large microscopy deposits remain usable, while a tiny custom ZIP
# cannot claim terabytes of output. The absolute ceiling prevents a malformed
# registry from turning that proportional allowance into an unbounded write.
_MAX_ZIP_MEMBERS = 100_000
_MIN_ZIP_EXPANSION_BUDGET_BYTES = 512 * 1024**2
_MAX_ZIP_EXPANSION_BUDGET_BYTES = 16 * 1024**3
_MAX_ZIP_EXPANSION_FACTOR = 20
_MAX_ZIP_MEMBER_COMPRESSION_RATIO = 1_000.0
_EXTRACTION_RECEIPT = ".mtrack-extraction.json"
_EXTRACTION_RECEIPT_SCHEMA = "mtrack.extraction.v1"
_MAX_EXTRACTION_RECEIPT_BYTES = 64 * 1024**2

#: Ground-truth formats :func:`load_ground_truth` can parse. ``None`` means the
#: dataset has none and can be loaded but not scored.
GROUND_TRUTH_KINDS = (None, "trackmate-xml", "isbi-xml", "ctc", "mtrack-curated")

#: Recognised ``movie.kind`` values.
MOVIE_KINDS = ("file", "frame-directory", "unresolved", "not-a-movie")

#: Where calibration came from. ``deposit-prose`` is the interesting one: a
#: human read the number off a landing page because it is nowhere in the file.
CALIBRATION_SOURCES = (
    "none-in-file", "metadata", "deposit-prose", "user", "curated", "unknown",
)

#: Leading bytes a file of each kind must start with. Checked after every fetch,
#: because a status code proves nothing (see the module docstring).
_MAGIC: dict[str, tuple[bytes, ...]] = {
    ".tif": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".tiff": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".stk": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".zip": (b"PK\x03\x04", b"PK\x05\x06"),
    ".npy": (b"\x93NUMPY",),
}

#: An HTML body where a movie was expected. BioStudies serves these with a 200.
_HTML_PREFIXES = (b"<!DOCTYPE html", b"<!doctype html", b"<html", b"<HTML", b"<?xml")

_CHUNK = 1 << 20
#: Seconds a download may wait for the server to connect or send the next
#: bytes. Without it a stalled server held the fetch until the caller's
#: wall-clock limit (ten minutes by default in the connector).
_NETWORK_TIMEOUT_S = 60.0
#: Environment variable holding the most bytes any one download may bring, in
#: bytes. It binds every entry, whatever ``bytes`` the entry declares: a
#: registry of the caller's own is trusted for what it names, not for how much
#: disk and time it may take.
DOWNLOAD_CEILING_ENV = "MTRACK_MAX_DOWNLOAD_BYTES"
#: The ceiling when ``MTRACK_MAX_DOWNLOAD_BYTES`` is unset. The largest
#: download in the committed registry is the 1,051,221,309-byte NuMA-Lis1
#: ``.stk``; 4 GiB is 4.1 times that. An entry with a smaller size stops at
#: its size, and an entry declaring more is refused before any byte is read.
_DEFAULT_DOWNLOAD_CEILING_BYTES = 4 << 30
#: The whole transfer must finish within ``_DOWNLOAD_START_S`` plus its byte
#: ceiling at ``_DOWNLOAD_MIN_RATE`` (1 Mbit/s). That gives REAL.zip (12 MB)
#: 11.5 minutes, the 1.05 GB ``.stk`` 2.4 hours and the 4 GiB default ceiling
#: 9.3 hours. The idle timeout alone let a server that sends a byte every 59 s
#: hold a fetch for ever.
_DOWNLOAD_START_S = 600.0
_DOWNLOAD_MIN_RATE = 128 * 1024
#: Names a dataset folder keeps for its own bookkeeping. A registry
#: ``filename`` may not take one (compared without case, as macOS and Windows
#: do), or a forced fetch would replace it with downloaded bytes.
_RESERVED_FILENAMES = frozenset(
    {"registry.json", "manifest.md", ".gitkeep", "curated", ".mtrack-extraction.json"}
)
#: Minimum age, in seconds, before an unlocked staging file is removed as a
#: killed fetch's leftover (see ``_remove_stale_staging``). The lock tells a
#: live fetch's file apart; the age covers the instants before it is locked.
_STALE_STAGING_S = 10 * 60.0


class DatasetError(Exception):
    """Base class for every failure this module raises."""


class DatasetNotFound(DatasetError, KeyError):
    """No registry entry with that id."""

    def __str__(self) -> str:  # KeyError would quote the message
        return self.args[0] if self.args else ""


class LicenceError(DatasetError):
    """Refused on licence grounds. Raised *before* any network access."""


class VerificationError(DatasetError):
    """A file is present but is not the file the registry describes.

    ``reason`` names the failed check when the raiser knows it: ``"transfer"``
    (the server sent fewer bytes than it declared), ``"short"`` (fewer bytes
    than the registry records), ``"larger"``, ``"html"``, ``"magic"`` or
    ``"sha256"``. ``detail`` states the measurement without a file name, so
    :func:`fetch` can report a deleted staging file without naming the cache.
    """

    def __init__(
        self,
        message: str = "",
        *,
        reason: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail


# --------------------------------------------------------------------------- #
# What a tier permits
# --------------------------------------------------------------------------- #


def _tier_of(entry_or_tier: dict[str, Any] | str) -> str:
    tier = (
        entry_or_tier
        if isinstance(entry_or_tier, str)
        else entry_or_tier.get("licence_tier")
    )
    if tier not in LICENCE_TIERS:
        raise DatasetError(
            f"unknown licence_tier {tier!r}; must be one of {sorted(LICENCE_TIERS)}"
        )
    return str(tier)


def may_fetch_by_default(entry_or_tier: dict[str, Any] | str) -> bool:
    """True when :func:`fetch` will download this without an explicit opt-in."""
    return _tier_of(entry_or_tier) in _FETCHABLE_BY_DEFAULT


def may_redistribute(entry_or_tier: dict[str, Any] | str) -> bool:
    """True when these bytes may be committed here or shipped in a release.

    Ask this, never ``licence_tier == "permissive"``. Until ``policy`` existed
    the two were the same question and the codebase answered both with the same
    string comparison; they are now different questions, and that comparison
    silently answers the wrong one for a ``policy`` entry.
    """
    return _tier_of(entry_or_tier) in _REDISTRIBUTABLE


# --------------------------------------------------------------------------- #
# Locating the registry and the data directory
# --------------------------------------------------------------------------- #


def _source_repo_root() -> Optional[Path]:
    """Return the repository root only when this module is in a source checkout.

    An installed wheel has a superficially similar number of parent directories,
    but treating ``site-packages`` as the repository root makes the public
    dataset API look for ``<venv>/lib/data/registry.json``.  Verify the expected
    source file rather than trusting directory depth.
    """
    module = Path(__file__).resolve()
    try:
        candidate = module.parents[3]
    except IndexError:
        return None
    source_file = candidate / "python" / "src" / "mtrack" / "datasets.py"
    try:
        return candidate if source_file.samefile(module) else None
    except (FileNotFoundError, OSError):
        return None


def _user_data_dir() -> Path:
    """A writable, platform-native default for downloaded dataset bytes."""
    if os.name == "nt":
        base = Path(
            os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or (Path.home() / "AppData" / "Local")
        )
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "mtrack"


def registry_path() -> Path:
    """Path to ``registry.json``. ``MTRACK_REGISTRY`` overrides it."""
    env = os.environ.get("MTRACK_REGISTRY")
    if env:
        return Path(env).expanduser()
    root = _source_repo_root()
    if root is not None:
        return root / "data" / "registry.json"
    return Path(__file__).resolve().parent / "_data" / "registry.json"


def data_dir() -> Path:
    """Where fetched data lives. ``MTRACK_DATA_DIR`` overrides it.

    Everything under it is gitignored except ``registry.json`` itself and
    curated ground truth, which is small, text, and the whole point.
    """
    env = os.environ.get("MTRACK_DATA_DIR")
    if env:
        return Path(env).expanduser()
    root = _source_repo_root()
    return root / "data" if root is not None else _user_data_dir()


# --------------------------------------------------------------------------- #
# Reading and validating the registry
# --------------------------------------------------------------------------- #


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise DatasetError(msg)


def _safe_registry_path(value: Any, *, basename_only: bool = False) -> bool:
    """Whether a registry path is relative and confined below its data root."""
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    portable = value.replace("\\", "/")
    path = Path(portable)
    if path.is_absolute() or re.match(r"^[A-Za-z]:", portable):
        return False
    parts = path.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    return not basename_only or len(parts) == 1


def _needs_sha256(entry: dict[str, Any]) -> bool:
    """A download the committed registry calls verified, or a benchmark."""
    return entry.get("url") is not None and (
        entry.get("status") == "verified" or entry.get("benchmark") is True
    )


def validate_registry(
    doc: Any, *, where: str = "registry", committed: bool = False
) -> list[dict[str, Any]]:
    """Check a registry document and return its ``datasets`` list.

    Raises :class:`DatasetError` naming the offending entry. Every rule here
    exists because breaking it would make some *other* function silently do the
    wrong thing — an unknown ``licence_tier`` would sail past the tier gate, a
    duplicate id would make ``get_dataset`` order-dependent, and a
    ``ground_truth`` kind nobody parses would fail deep inside a benchmark run
    rather than here.

    ``committed`` is true for the registry shipped with mtrack: there, every
    verified or benchmark download must carry a ``sha256``, because size and
    leading bytes cannot tell the registered file from another of the same
    length. A user's own registry may omit it, and :func:`fetch` then says the
    file is unverified.
    """
    _require(isinstance(doc, dict), f"{where}: top level must be a JSON object")
    schema = doc.get("schema")
    if schema != SCHEMA_REGISTRY:
        from .io import describe_document_schema  # noqa: PLC0415

        raise DatasetError(
            f"{where}: expected schema {SCHEMA_REGISTRY!r}, got "
            f"{describe_document_schema(doc)}. Refusing to guess at an unknown "
            "version."
        )
    datasets = doc.get("datasets")
    _require(isinstance(datasets, list), f"{where}: 'datasets' must be a list")

    seen: set[str] = set()
    by_filename: dict[str, dict[str, Any]] = {}
    for i, e in enumerate(datasets):
        _require(isinstance(e, dict), f"{where}: datasets[{i}] must be an object")
        did = e.get("id")
        _require(
            isinstance(did, str) and did.strip() != "",
            f"{where}: datasets[{i}] has no 'id'",
        )
        _require(did not in seen, f"{where}: duplicate dataset id {did!r}")
        seen.add(did)

        tier = e.get("licence_tier")
        _require(
            tier in LICENCE_TIERS,
            f"{where}: {did!r} has licence_tier {tier!r}; "
            f"must be one of {sorted(LICENCE_TIERS)}",
        )
        if tier == "policy":
            # The tier's whole claim is that a repository-wide statement, not a
            # per-record grant, is what permits use. Both halves of that have to
            # be on the record or the classification is unauditable.
            _require(
                isinstance(e.get("rights_basis"), str)
                and e["rights_basis"].strip() != "",
                f"{where}: {did!r} is licence_tier 'policy' but has no "
                "'rights_basis' naming the policy that permits use",
            )
            _require(
                e.get("licence") is None,
                f"{where}: {did!r} is licence_tier 'policy' but declares licence "
                f"{e.get('licence')!r}. A record with its own licence is not "
                "relying on a repository policy — tier it by the licence.",
            )
        gt = e.get("ground_truth")
        _require(
            gt in GROUND_TRUTH_KINDS,
            f"{where}: {did!r} has ground_truth {gt!r}; "
            f"must be one of {GROUND_TRUTH_KINDS}",
        )
        if gt is not None:
            _require(
                isinstance(e.get("ground_truth_path"), str),
                f"{where}: {did!r} declares ground_truth {gt!r} but no "
                "'ground_truth_path'",
            )
            _require(
                _safe_registry_path(e.get("ground_truth_path")),
                f"{where}: {did!r} ground_truth_path must stay below the data directory",
            )
        for key in ("name", "licence_source", "status", "verified_on"):
            _require(key in e, f"{where}: {did!r} is missing {key!r}")
        _require(
            isinstance(e.get("benchmark"), bool),
            f"{where}: {did!r} needs a boolean 'benchmark'",
        )
        _require(
            isinstance(e.get("tags", []), list),
            f"{where}: {did!r} 'tags' must be a list",
        )

        for key in ("bytes", "n_frames"):
            v = e.get(key)
            _require(
                v is None
                or (isinstance(v, int) and not isinstance(v, bool) and v > 0),
                f"{where}: {did!r} '{key}' must be a positive int or null, got {v!r}",
            )
        sha = e.get("sha256")
        _require(
            sha is None
            or (
                isinstance(sha, str)
                and re.fullmatch(r"[0-9a-f]{64}", sha) is not None
            ),
            f"{where}: {did!r} 'sha256' must be 64 hex chars or null",
        )

        movie = e.get("movie") or {}
        _require(isinstance(movie, dict), f"{where}: {did!r} 'movie' must be an object")
        _require(
            movie.get("kind") in MOVIE_KINDS,
            f"{where}: {did!r} movie.kind {movie.get('kind')!r} "
            f"must be one of {MOVIE_KINDS}",
        )
        if movie.get("path") is not None:
            _require(
                _safe_registry_path(movie.get("path")),
                f"{where}: {did!r} movie.path must stay below the data directory",
            )
        archive = e.get("archive")
        if archive is not None:
            _require(isinstance(archive, dict), f"{where}: {did!r} archive must be an object")
            _require(
                archive.get("format") == "zip",
                f"{where}: {did!r} archive.format must be 'zip'",
            )
            _require(
                _safe_registry_path(archive.get("extract_dir")),
                f"{where}: {did!r} archive.extract_dir must stay below the data directory",
            )

        calib = _calibration_block(e)
        _require(
            calib["source"] in CALIBRATION_SOURCES,
            f"{where}: {did!r} calibration.source {calib['source']!r} "
            f"must be one of {CALIBRATION_SOURCES}",
        )
        for key in ("pixel_size_um", "frame_interval_s"):
            v = calib.get(key)
            _require(
                v is None
                or (
                    isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and math.isfinite(float(v))
                    and v > 0
                ),
                f"{where}: {did!r} calibration.{key} must be positive or null, "
                f"got {v!r}",
            )
        # A number with no stated origin is exactly the failure mode this file
        # exists to prevent, so it is an error rather than a warning.
        if calib["source"] in ("none-in-file", "unknown"):
            _require(
                calib.get("pixel_size_um") is None
                and calib.get("frame_interval_s") is None,
                f"{where}: {did!r} carries a calibration number but declares "
                f"source={calib['source']!r}. Say where the number came from.",
            )
        else:
            _require(
                calib.get("pixel_size_um") is not None
                or calib.get("frame_interval_s") is not None,
                f"{where}: {did!r} declares calibration source="
                f"{calib['source']!r} but supplies neither calibration axis",
            )

        url, status = e.get("url"), e.get("status")
        if status == "verified":
            _require(
                url is not None or e.get("movie", {}).get("kind") == "unresolved",
                f"{where}: {did!r} is marked verified but has no url",
            )
        if url is not None:
            _require(
                isinstance(url, str) and url.startswith(("http://", "https://")),
                f"{where}: {did!r} url must be an http(s) string, got {url!r}",
            )
            _require(
                isinstance(e.get("filename"), str),
                f"{where}: {did!r} has a url but no 'filename' to save it as",
            )
            _require(
                _safe_registry_path(e.get("filename"), basename_only=True),
                f"{where}: {did!r} filename must be a plain basename",
            )
            filename = e["filename"]
            _require(
                filename.casefold() not in _RESERVED_FILENAMES,
                f"{where}: {did!r} would save its download as {filename!r}, a "
                "name the dataset folder keeps for its own records "
                f"({', '.join(sorted(_RESERVED_FILENAMES))}); a fetch would "
                "replace that file. Give the download its own filename.",
            )
            # Several entries may share one download (four datasets unpack
            # REAL.zip), but only when they describe the same bytes; otherwise
            # fetching one would replace the file the other verified.
            other = by_filename.setdefault(filename.casefold(), e)
            if other is not e:
                _require(
                    all(other.get(key) == e.get(key) for key in ("url", "bytes", "sha256")),
                    f"{where}: {did!r} and {other['id']!r} both save to "
                    f"{filename!r} but differ in url, bytes or sha256, so "
                    "fetching one would replace the other's file. Give each "
                    "download its own filename.",
                )
            if committed and _needs_sha256(e):
                _require(
                    sha is not None,
                    f"{where}: {did!r} is a "
                    f"{'benchmark' if e.get('benchmark') is True else 'verified'} "
                    "download in the registry mtrack ships, but it has no sha256, "
                    "so a different file of the same size would pass as it. "
                    "Download it once, check that its size equals 'bytes', and "
                    "record its SHA-256 (docs/DATA_WORKFLOW.md).",
                )
    return datasets


def _calibration_block(entry: dict[str, Any]) -> dict[str, Any]:
    """Normalise ``calibration``, which may be a bare source string.

    ``"calibration": "none-in-file"`` is shorthand for
    ``{"source": "none-in-file"}``. Both forms appear in hand-written entries
    and both are accepted; everything downstream sees the object.
    """
    raw = entry.get("calibration")
    if raw is None:
        return {"pixel_size_um": None, "frame_interval_s": None,
                "source": "unknown", "note": None}
    if isinstance(raw, str):
        return {"pixel_size_um": None, "frame_interval_s": None,
                "source": raw, "note": None}
    if not isinstance(raw, dict):
        raise DatasetError(
            f"{entry.get('id')!r}: 'calibration' must be an object or a source "
            f"string, got {type(raw).__name__}"
        )
    return {
        "pixel_size_um": raw.get("pixel_size_um"),
        "frame_interval_s": raw.get("frame_interval_s"),
        "source": raw.get("source", "unknown"),
        "note": raw.get("note"),
    }


def _shipped_registry_paths() -> list[Path]:
    """The registry files mtrack itself ships: the source copy and the packaged one."""
    paths = [Path(__file__).resolve().parent / "_data" / "registry.json"]
    root = _source_repo_root()
    if root is not None:
        paths.append(root / "data" / "registry.json")
    return paths


def _is_shipped_registry(path: Path) -> bool:
    for shipped in _shipped_registry_paths():
        try:
            if path.samefile(shipped):
                return True
        except OSError:
            continue
    return False


def _read_registry(p: Path) -> Any:
    if not p.exists():
        raise DatasetError(
            f"No dataset registry at {p}. It is committed at data/registry.json; "
            "set MTRACK_REGISTRY to point elsewhere."
        )
    try:
        from .io import _load_json_file  # noqa: PLC0415

        return _load_json_file(p, label="dataset registry")
    except ValueError as exc:
        raise DatasetError(f"{p} is not valid bounded JSON: {exc}") from exc


def load_registry(path: Optional[str | os.PathLike[str]] = None) -> list[dict[str, Any]]:
    """Read and validate the registry, returning the list of entries."""
    p = Path(path) if path is not None else registry_path()
    doc = _read_registry(p)
    return validate_registry(doc, where=str(p), committed=_is_shipped_registry(p))


def _shipped_entry(entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The shipped registry's entry for the same download, if there is one.

    Same id, url and filename. Read without the shipped registry's sha256 rule,
    so an entry that lost its digest there is still recognised here.
    """
    for shipped in _shipped_registry_paths():
        try:
            entries = validate_registry(_read_registry(shipped), where=str(shipped))
        except DatasetError:
            continue
        for candidate in entries:
            if all(candidate.get(key) == entry.get(key) for key in ("id", "url", "filename")):
                return candidate
        return None
    return None


def list_datasets(
    tier: Optional[str] = None,
    has_ground_truth: Optional[bool] = None,
    *,
    tag: Optional[str] = None,
    benchmark: Optional[bool] = None,
    registry: Optional[str | os.PathLike[str]] = None,
) -> list[dict[str, Any]]:
    """Registry entries matching every filter given.

    Parameters
    ----------
    tier
        One of :data:`LICENCE_TIERS`.
    has_ground_truth
        ``True`` keeps only entries that can be scored; ``False`` only those
        that cannot.
    tag
        Keep entries carrying this tag, e.g. ``"microtubule"``, ``"heavy"``,
        ``"loader-trap"``.
    benchmark
        Keep entries by their ``benchmark`` flag — ``True`` is the standing
        microtubule benchmark set.
    """
    if tier is not None and tier not in LICENCE_TIERS:
        raise ValueError(
            f"tier must be one of {sorted(LICENCE_TIERS)}; got {tier!r}"
        )
    out = []
    for e in load_registry(registry):
        if tier is not None and e["licence_tier"] != tier:
            continue
        if has_ground_truth is not None:
            if (e.get("ground_truth") is not None) != has_ground_truth:
                continue
        if tag is not None and tag not in (e.get("tags") or []):
            continue
        if benchmark is not None and bool(e.get("benchmark")) != benchmark:
            continue
        out.append(e)
    return out


def get_dataset(
    dataset_id: str, registry: Optional[str | os.PathLike[str]] = None
) -> dict[str, Any]:
    """One entry by id, or :class:`DatasetNotFound` listing what does exist."""
    entries = load_registry(registry)
    for e in entries:
        if e["id"] == dataset_id:
            return e
    known = ", ".join(sorted(x["id"] for x in entries))
    raise DatasetNotFound(f"No dataset {dataset_id!r} in the registry. Known ids: {known}")


# --------------------------------------------------------------------------- #
# Verification — bytes, hash, magic number. Never a status code.
# --------------------------------------------------------------------------- #


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _refuse_unpinned_shipped_entry(entry: dict[str, Any], name: str) -> None:
    """Refuse a shipped verified or benchmark entry whose sha256 was removed."""
    if entry.get("sha256") or not _needs_sha256(entry):
        return
    shipped = _shipped_entry(entry)
    if shipped is None or not _needs_sha256(shipped):
        return
    raise VerificationError(
        f"{name}: {entry.get('id')!r} is a verified download in the registry "
        "mtrack ships, but this copy of its entry carries no sha256, so a "
        "different file of the same size would pass as it. Use the shipped "
        "entry (datasets.get_dataset with no registry argument), or restore "
        "the sha256 in your registry before fetching or trusting the file.",
        reason="unpinned",
        detail=(
            "The registry entry has no sha256, so the download's content could "
            "not be checked."
        ),
    )


def verify_file(
    path: str | os.PathLike[str],
    entry: dict[str, Any],
    *,
    check_hash: bool = True,
) -> None:
    """Raise :class:`VerificationError` unless ``path`` is the described file.

    Three independent checks, cheapest first:

    1. **Byte count.** Catches a truncated or interrupted download, and catches
       the BioStudies HTML error page, which is served with HTTP 200.
    2. **Magic number.** Catches the same error page when the registry has no
       byte count to compare against, and catches a login/redirect body that
       happens to be the right length.
    3. **SHA-256**, when the registry records one. Catches everything else,
       including a source that silently re-encoded the file.

    A verified or benchmark download from the registry mtrack ships must carry
    its SHA-256: such an entry without one is refused (``reason="unpinned"``)
    when ``check_hash`` is true, so a copy of the entry with its digest removed
    cannot pass a same-size substitute. An entry of the caller's own may omit
    the digest; only its size and leading bytes are then checked.
    """
    p = Path(path)
    if not p.exists():
        raise VerificationError(f"{p} does not exist")
    if check_hash:
        _refuse_unpinned_shipped_entry(entry, p.name)

    want = entry.get("bytes")
    have = p.stat().st_size
    if want is not None and have != want:
        raise VerificationError(
            f"{p.name}: got {have:,} bytes, registry says {want:,}. "
            + (
                "Short by {:,} — the download was interrupted or the source "
                "returned an error page. Delete it and refetch.".format(want - have)
                if have < want
                else "Larger than expected; the source may have changed. "
                "Re-verify against research/DATA.md before trusting it."
            ),
            reason="short" if have < want else "larger",
            detail=f"The download is {have:,} bytes; the registry records {want:,}.",
        )

    with open(p, "rb") as fh:
        head = fh.read(64)
    suffix = p.suffix.lower()
    if suffix not in _MAGIC:
        # A download is verified under its staging name (".verify"), which
        # says nothing about the format; the registry's filename does.
        suffix = Path(str(entry.get("filename") or "")).suffix.lower() or suffix
    expected = _MAGIC.get(suffix)
    if expected and not head.startswith(expected):
        if head.startswith(_HTML_PREFIXES):
            raise VerificationError(
                f"{p.name} is an HTML/XML document, not a {suffix} file. "
                "BioStudies answers a wrong path with HTTP 200 and an HTML error "
                "page — the path must repeat 'u/jcb/<ACCESSION>/' after "
                "'/files/<ACCESSION>/'. See docs/DATA_WORKFLOW.md.",
                reason="html",
                detail=f"The download is an HTML/XML page, not a {suffix} file.",
            )
        raise VerificationError(
            f"{p.name} does not start with a {suffix} magic number "
            f"(got {head[:8]!r}). The download is not what it claims to be.",
            reason="magic",
            detail=(
                f"The download does not start with a {suffix} magic number "
                f"(got {head[:8]!r})."
            ),
        )

    want_hash = entry.get("sha256")
    if check_hash and want_hash:
        got = sha256_file(p)
        if got != want_hash:
            raise VerificationError(
                f"{p.name}: sha256 {got} != registry {want_hash}. Same size, "
                "different content — the source changed under us. Do not use "
                "this file until research/DATA.md is updated.",
                reason="sha256",
                detail=(
                    f"The download's sha256 is {got}; the registry records "
                    f"{want_hash}."
                ),
            )


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #


def local_path(dataset_id: str, dest: Optional[str | os.PathLike[str]] = None,
               registry: Optional[str | os.PathLike[str]] = None) -> Path:
    """Where the downloaded artefact for this dataset lives locally."""
    entry = get_dataset(dataset_id, registry)
    fn = entry.get("filename")
    if not fn:
        raise DatasetError(
            f"{dataset_id!r} has no downloadable artefact "
            f"(status={entry.get('status')!r}). {entry.get('notes') or ''}".strip()
        )
    return (Path(dest) if dest is not None else data_dir()) / fn


def _check_licence(entry: dict[str, Any], allow_noncommercial: bool) -> None:
    tier = entry["licence_tier"]
    if may_fetch_by_default(tier) or allow_noncommercial:
        return
    licence = entry.get("licence") or "no licence identifier at the source"
    raise LicenceError(
        f"{entry['id']!r} is licence_tier {tier!r} ({licence}). "
        + (
            "Non-commercial data may be used locally but never committed or "
            "redistributed."
            if tier == "noncommercial"
            else "No licence was stated at the source, so it is treated as "
            "all-rights-reserved — stricter than non-commercial, not looser."
        )
        + " Pass allow_noncommercial=True to fetch it anyway, and keep it out of "
        "version control."
    )


def is_available(dataset_id: str, dest: Optional[str | os.PathLike[str]] = None,
                 registry: Optional[str | os.PathLike[str]] = None) -> bool:
    """True when the dataset's files are on disk and verify.

    Checks the **extracted** movie and the ground-truth file, not the archive: a
    verified zip that was never unpacked is not usable, and a movie whose
    reference file is missing cannot be benchmarked. Never raises — a benchmark
    wants to report "not present, run fetch" rather than fall over.
    """
    try:
        entry = get_dataset(dataset_id, registry)
        root = Path(dest) if dest is not None else data_dir()
        archive = entry.get("archive") or {}
        if archive:
            target = root / archive["extract_dir"]
            if target.is_symlink() or not target.is_dir():
                return False
        if entry.get("ground_truth") and not (root / entry["ground_truth_path"]).exists():
            return False
        movie = entry.get("movie") or {}
        if movie.get("kind") in ("file", "frame-directory"):
            _resolve_movie_path(entry, dest)
            return True
        p = local_path(dataset_id, dest, registry)
        verify_file(p, entry, check_hash=False)
        return True
    except Exception:  # noqa: BLE001 - availability is a question, not an error
        return False


def _lock_staging(fd: int) -> None:
    """Hold an exclusive ``flock`` on a staging file while ``fd`` stays open.

    The kernel drops the lock when the descriptor closes, including when a
    signal kills the process, so :func:`_remove_stale_staging` can tell a file
    a live fetch holds from one a killed fetch left.
    """
    try:
        import fcntl  # noqa: PLC0415
    except ImportError:  # pragma: no cover - Windows has no fcntl
        return
    fcntl.flock(fd, fcntl.LOCK_EX)


def _staging_names(out: Path) -> "re.Pattern[str]":
    """Match the two staging names a fetch of ``out`` creates beside it.

    :func:`fetch` verifies through ``.<name>.<random>.verify`` and downloads
    into it through :func:`_download`, whose own ``.part`` prefix adds a dot:
    ``..<name>.<random>.verify.<random>.part``.
    """
    name = re.escape(out.name)
    token = r"[a-z0-9_]+"  # tempfile's random name characters
    return re.compile(
        rf"\.{name}\.{token}\.verify|\.\.{name}\.{token}\.verify\.{token}\.part"
    )


def _remove_stale_staging(out: Path, *, now: Optional[float] = None) -> list[Path]:
    """Delete staging files a killed fetch of ``out`` left beside it.

    A fetch removes its staging files itself on any exception Python sees. A
    process killed by a signal removes nothing, so the next fetch removes a
    regular file with a staging name (:func:`_staging_names`) when both hold:
    no process has it locked (a live fetch keeps an ``flock`` on its ``.part``
    while writing and on its ``.verify`` while verifying), and it is older than
    ``_STALE_STAGING_S``, which covers the instants between creating a file
    and locking it. Returns the paths removed.
    """
    now = time.time() if now is None else now
    pattern = _staging_names(out)
    removed: list[Path] = []
    try:
        siblings = list(out.parent.iterdir())
    except OSError:
        return removed
    for path in siblings:
        if not pattern.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or now - info.st_mtime < _STALE_STAGING_S:
            continue
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            continue
        try:
            try:
                import fcntl  # noqa: PLC0415
            except ImportError:  # pragma: no cover - Windows has no fcntl
                pass
            else:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue  # a live fetch holds it
            try:
                path.unlink()
            except OSError:
                continue
            removed.append(path)
        finally:
            os.close(fd)
    return removed


def _download_ceiling() -> tuple[int, str]:
    """The most bytes one download may bring, and where that number came from."""
    try:
        configured = _positive_bytes_from_env(DOWNLOAD_CEILING_ENV)
    except ValueError as exc:
        raise DatasetError(str(exc)) from None
    if configured is not None:
        return configured, f"set by {DOWNLOAD_CEILING_ENV}"
    return _DEFAULT_DOWNLOAD_CEILING_BYTES, f"the default; {DOWNLOAD_CEILING_ENV} changes it"


def _final_url(response: Any, requested: str) -> str:
    """The address a response came from after redirects (the request's own when unknown)."""
    final = getattr(response, "url", None)
    if not isinstance(final, str) or not final:
        geturl = getattr(response, "geturl", None)
        final = geturl() if callable(geturl) else None
    return final if isinstance(final, str) and final else requested


def _receipt_url(url: str) -> str:
    """A URL without its query or fragment.

    A redirect to object storage usually carries a short-lived signature in
    its query, which has no place in a log.
    """
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _download(
    url: str, out: Path, *, quiet: bool = False, max_bytes: Optional[int] = None
) -> str:
    """Stream a URL to a temporary file, then rename it into place.

    The private, unpredictable sibling is the point: concurrent fetches cannot
    share one staging leaf, and a pre-existing symlink or hardlink cannot
    redirect downloaded bytes into an unrelated file. ``mkstemp`` deliberately
    leaves the cache file mode 0600; some fetchable datasets are licensed for
    local/non-commercial use but not redistribution. An interrupted transfer
    removes its staging leaf, never leaving a truncated final file that the next
    run could mistake for complete.

    ``max_bytes`` is the registry's size for the file. The transfer stops as
    soon as the server sends more, or declares more in ``Content-Length``.
    Every download also stops at the global ceiling (:func:`_download_ceiling`),
    and an entry that declares more than the ceiling is refused before the
    request is made. The whole transfer must finish by a deadline
    (``_DOWNLOAD_START_S`` plus the byte limit at ``_DOWNLOAD_MIN_RATE``),
    however steadily the server trickles. An ``https`` request that a redirect
    took to any other scheme is stopped before its body is read.

    Returns the address the bytes came from after redirects; the registry's
    sha256 remains the authority for what the bytes are.
    """
    ceiling, ceiling_source = _download_ceiling()
    sized = max_bytes is not None
    if sized and int(max_bytes) > ceiling:
        raise DatasetError(
            f"{out.name}: the registry entry declares {int(max_bytes):,} bytes, more "
            f"than the {ceiling:,}-byte download ceiling ({ceiling_source}), so "
            "nothing was downloaded. To fetch a file this large, set "
            f"{DOWNLOAD_CEILING_ENV} to at least {int(max_bytes)} in the "
            "environment that runs mtrack."
        )
    limit = int(max_bytes) if sized else ceiling
    deadline_s = _DOWNLOAD_START_S + limit / _DOWNLOAD_MIN_RATE

    def too_large(amount: str) -> VerificationError:
        if sized:
            return VerificationError(
                f"{out.name}: the server {amount} than the {limit:,} bytes the "
                "registry records, so the download was stopped.",
                reason="larger",
                detail=(
                    f"The server {amount} than the {limit:,} bytes the registry "
                    "records, so the download was stopped."
                ),
            )
        return VerificationError(
            f"{out.name}: the server {amount} than {limit:,} bytes, the download "
            f"ceiling ({ceiling_source}).",
            reason="ceiling",
            detail=(
                f"The server {amount} than {limit:,} bytes, the download ceiling "
                f"({ceiling_source}). Record the file's size in the entry's "
                f"'bytes'; a file larger than the ceiling also needs "
                f"{DOWNLOAD_CEILING_ENV} raised to at least its size."
            ),
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    # Request construction can itself reject malformed user input. Do it before
    # acquiring a file descriptor so that path cannot leak an empty temp file.
    req = urllib.request.Request(url, headers={"User-Agent": "mtrack/0.1"})
    fd, raw_tmp = tempfile.mkstemp(
        dir=out.parent,
        prefix=f".{out.name}.",
        suffix=".part",
    )
    tmp = Path(raw_tmp)
    try:
        _lock_staging(fd)
        started = time.monotonic()
        with os.fdopen(fd, "wb") as fh:
            with urllib.request.urlopen(  # noqa: S310
                req, timeout=_NETWORK_TIMEOUT_S
            ) as resp:
                final_url = _final_url(resp, url)
                final_scheme = urllib.parse.urlsplit(final_url).scheme.lower()
                if (
                    urllib.parse.urlsplit(url).scheme.lower() == "https"
                    and final_scheme != "https"
                ):
                    raise DatasetError(
                        f"{url} -> a redirect took this https download to "
                        f"{_receipt_url(final_url)}, which is not https, so it "
                        "stopped before any bytes were saved. Check the URL in the "
                        "registry entry, or download the file another way and "
                        "check its size and SHA-256 against the registry."
                    )
                declared = resp.headers.get("Content-Length")
                if declared is not None and declared.strip().isdigit():
                    if int(declared) > limit:
                        raise too_large(f"declared {int(declared):,} bytes, more")
                # read1 returns whatever one socket read brings, so the
                # deadline is checked at least once per idle timeout; read(n)
                # would wait for all n bytes from a server sending one at a time.
                read = (
                    resp.read1
                    if isinstance(resp, http.client.HTTPResponse)
                    else resp.read
                )
                got = 0
                while True:
                    chunk = read(min(_CHUNK, limit - got + 1))
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > limit:
                        raise too_large("sent more")
                    fh.write(chunk)
                    if time.monotonic() - started > deadline_s:
                        raise DatasetError(
                            f"{url} -> the download had not finished after "
                            f"{deadline_s:,.0f} s ({got:,} of at most {limit:,} "
                            "bytes received), so it stopped. Nothing was saved. "
                            "Run the fetch again on a faster connection, or "
                            "download the file another way and check its size "
                            "and SHA-256 against the registry."
                        )
        if declared is not None and got != int(declared):
            raise VerificationError(
                f"{out.name}: transfer ended at {got:,} of {int(declared):,} "
                "declared bytes.",
                reason="transfer",
                detail=(
                    f"The transfer ended at {got:,} of the {int(declared):,} "
                    "bytes the server declared."
                ),
            )
    except urllib.error.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise DatasetError(f"{url} -> HTTP {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        tmp.unlink(missing_ok=True)
        raise DatasetError(f"{url} -> {exc.reason}") from exc
    except TimeoutError as exc:
        tmp.unlink(missing_ok=True)
        raise DatasetError(
            f"{url} -> the server sent nothing for {_NETWORK_TIMEOUT_S:g} s, so "
            "the download stopped. Nothing was saved; run the fetch again."
        ) from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, out)
    if not quiet:
        via = "" if final_url == url else f"  via {_receipt_url(final_url)}"
        print(f"  fetched {out.name}  {out.stat().st_size:,} bytes{via}")
    return final_url


def _normalised_zip_member(member: str, archive: Path) -> tuple[str, ...]:
    """Return one confined, portable ZIP path without trusting host semantics."""
    portable = member.replace("\\", "/")
    raw_parts = portable.split("/")
    parts = tuple(part for part in raw_parts if part not in {"", "."})
    if (
        not parts
        or "\x00" in portable
        or portable.startswith("/")
        or re.match(r"^[A-Za-z]:", portable)
        or any(part == ".." for part in raw_parts)
    ):
        raise DatasetError(
            f"{archive.name}: refusing to extract unsafe member {member!r}"
        )
    if "/".join(parts) == _EXTRACTION_RECEIPT:
        raise DatasetError(
            f"{archive.name}: archive member {_EXTRACTION_RECEIPT!r} is reserved"
        )
    return parts


def _preflight_zip(
    archive: Path, zf: zipfile.ZipFile
) -> tuple[dict[str, zipfile.ZipInfo], set[str]]:
    """Validate ZIP structure/resources and return its exact extracted tree."""
    infos = zf.infolist()
    if len(infos) > _MAX_ZIP_MEMBERS:
        raise DatasetError(
            f"{archive.name}: refusing {len(infos):,} archive members; "
            f"limit is {_MAX_ZIP_MEMBERS:,}"
        )
    archive_bytes = max(1, archive.stat().st_size)
    expansion_budget = min(
        _MAX_ZIP_EXPANSION_BUDGET_BYTES,
        max(
            _MIN_ZIP_EXPANSION_BUDGET_BYTES,
            archive_bytes * _MAX_ZIP_EXPANSION_FACTOR,
        ),
    )
    expanded_bytes = 0
    explicit: set[str] = set()
    files: dict[str, zipfile.ZipInfo] = {}
    directories: set[str] = set()
    for info in infos:
        parts = _normalised_zip_member(info.filename, archive)
        portable = "/".join(parts)
        if portable in explicit:
            raise DatasetError(
                f"{archive.name}: refusing duplicate archive member {portable!r}"
            )
        explicit.add(portable)
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise DatasetError(
                f"{archive.name}: refusing special archive member {info.filename!r}"
            )
        if info.flag_bits & 0x1:
            raise DatasetError(
                f"{archive.name}: refusing encrypted archive member {info.filename!r}"
            )
        for end in range(1, len(parts)):
            parent = "/".join(parts[:end])
            if parent in files:
                raise DatasetError(
                    f"{archive.name}: archive member crosses file {parent!r}"
                )
            directories.add(parent)
        if info.is_dir():
            if portable in files:
                raise DatasetError(
                    f"{archive.name}: member {portable!r} is both file and directory"
                )
            directories.add(portable)
            continue
        if portable in directories:
            raise DatasetError(
                f"{archive.name}: member {portable!r} is both file and directory"
            )
        files[portable] = info
        expanded_bytes += info.file_size
        ratio = info.file_size / max(1, info.compress_size)
        if ratio > _MAX_ZIP_MEMBER_COMPRESSION_RATIO:
            raise DatasetError(
                f"{archive.name}: refusing archive member {info.filename!r} "
                f"with compression ratio {ratio:.1f}:1"
            )
    if expanded_bytes > expansion_budget:
        raise DatasetError(
            f"{archive.name}: refusing {expanded_bytes:,} extracted bytes; "
            f"budget is {expansion_budget:,}"
        )
    return files, directories


def _receipt_identity(entry: dict[str, Any]) -> dict[str, Any]:
    spec = entry.get("archive") or {}
    return {
        "schema": _EXTRACTION_RECEIPT_SCHEMA,
        "archive_filename": entry.get("filename"),
        "registry_archive_bytes": entry.get("bytes"),
        "registry_archive_sha256": entry.get("sha256"),
        "extract_dir": spec.get("extract_dir"),
    }


def _tree_lstat(target: Path, portable: str) -> os.stat_result:
    """lstat a receipt member after proving every parent is a real directory."""
    current = target
    parts = portable.split("/")
    for part in parts[:-1]:
        current = current / part
        info = os.lstat(current)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(f"non-directory archive parent: {current}")
    return os.lstat(current / parts[-1])


def _actual_tree_paths(target: Path) -> set[str]:
    """List the extracted tree without following any directory symlink."""
    paths: set[str] = set()
    pending: list[tuple[Path, tuple[str, ...]]] = [(target, ())]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as entries:
            for item in entries:
                if not prefix and item.name == _EXTRACTION_RECEIPT:
                    continue
                parts = (*prefix, item.name)
                portable = "/".join(parts)
                paths.add(portable)
                info = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append((Path(item.path), parts))
    return paths


def _receipt_matches(target: Path, entry: dict[str, Any]) -> bool:
    """Validate an extraction receipt against its archive member. Require a matching CRC
    because timestamps may be too coarse to reveal same-size changes on overlay and
    network filesystems.
    """
    marker = target / _EXTRACTION_RECEIPT
    try:
        target_info = os.lstat(target)
        if not stat.S_ISDIR(target_info.st_mode):
            return False
        marker_info = os.lstat(marker)
        if (
            not stat.S_ISREG(marker_info.st_mode)
            or marker_info.st_nlink != 1
            or marker_info.st_size > _MAX_EXTRACTION_RECEIPT_BYTES
        ):
            return False
        document = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            return False
        identity = _receipt_identity(entry)
        if any(document.get(key) != value for key, value in identity.items()):
            return False
        archive_bytes = document.get("archive_bytes")
        archive_digest = document.get("archive_sha256")
        if (
            not isinstance(archive_bytes, int)
            or isinstance(archive_bytes, bool)
            or archive_bytes <= 0
            or not isinstance(archive_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", archive_digest) is None
        ):
            return False
        if entry.get("bytes") is not None and archive_bytes != entry["bytes"]:
            return False
        if entry.get("sha256") is not None and archive_digest != entry["sha256"]:
            return False
        records = document.get("members")
        if not isinstance(records, list):
            return False
        expected: set[str] = set()
        for record in records:
            if not isinstance(record, dict):
                return False
            portable = record.get("path")
            if not isinstance(portable, str):
                return False
            parts = _normalised_zip_member(portable, marker)
            if "/".join(parts) != portable or portable in expected:
                return False
            expected.add(portable)
            info = _tree_lstat(target, portable)
            kind = record.get("kind")
            if kind == "directory":
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_mtime_ns != record.get("mtime_ns")
                    or info.st_ctime_ns != record.get("ctime_ns")
                ):
                    return False
            elif kind == "file":
                if not stat.S_ISREG(info.st_mode):
                    return False
                crc32 = record.get("crc32")
                if (
                    info.st_nlink != 1
                    or not isinstance(crc32, str)
                    or re.fullmatch(r"[0-9a-f]{8}", crc32) is None
                    or info.st_size != record.get("size")
                    or info.st_mtime_ns != record.get("mtime_ns")
                    or info.st_ctime_ns != record.get("ctime_ns")
                ):
                    return False
                if _crc32_file(target.joinpath(*portable.split("/"))) != int(
                    crc32, 16
                ):
                    return False
            else:
                return False
        return _actual_tree_paths(target) == expected
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def _crc32_file(path: Path) -> int:
    checksum = 0
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            checksum = zlib.crc32(block, checksum)
    return checksum & 0xFFFFFFFF


def _legacy_tree_matches(
    target: Path,
    files: dict[str, zipfile.ZipInfo],
    directories: set[str],
) -> bool:
    """One-time content verification before a legacy tree receives a receipt."""
    expected = set(files) | directories
    try:
        if _actual_tree_paths(target) - {_EXTRACTION_RECEIPT} != expected:
            return False
        for portable in directories:
            if not stat.S_ISDIR(_tree_lstat(target, portable).st_mode):
                return False
        for portable, member in files.items():
            path = target.joinpath(*portable.split("/"))
            info = _tree_lstat(target, portable)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != member.file_size
            ):
                return False
            if _crc32_file(path) != member.CRC:
                return False
        return True
    except OSError:
        return False


def _write_extraction_receipt(
    target: Path,
    entry: dict[str, Any],
    archive: Path,
    files: dict[str, zipfile.ZipInfo],
    directories: set[str],
) -> None:
    """Atomically bind an exact extracted tree to its verified archive."""
    archive_info = archive.stat()
    archive_digest = sha256_file(archive)
    expected_bytes = entry.get("bytes")
    expected_digest = entry.get("sha256")
    if expected_bytes is not None and archive_info.st_size != int(expected_bytes):
        raise VerificationError(
            f"{archive.name}: {archive_info.st_size:,} bytes != registry "
            f"{int(expected_bytes):,}"
        )
    if expected_digest is not None and archive_digest != expected_digest:
        raise VerificationError(
            f"{archive.name}: sha256 {archive_digest} != registry {expected_digest}"
        )
    records: list[dict[str, Any]] = []
    for portable in sorted(directories):
        info = _tree_lstat(target, portable)
        if not stat.S_ISDIR(info.st_mode):
            raise DatasetError(f"{portable!r} was not extracted as a directory")
        records.append(
            {
                "path": portable,
                "kind": "directory",
                "mtime_ns": int(info.st_mtime_ns),
                "ctime_ns": int(info.st_ctime_ns),
            }
        )
    for portable, member in sorted(files.items()):
        info = _tree_lstat(target, portable)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size != member.file_size
        ):
            raise DatasetError(f"{portable!r} was not extracted as a regular file")
        records.append(
            {
                "path": portable,
                "kind": "file",
                "size": int(info.st_size),
                "crc32": f"{member.CRC:08x}",
                "mtime_ns": int(info.st_mtime_ns),
                "ctime_ns": int(info.st_ctime_ns),
            }
        )
    document = {
        **_receipt_identity(entry),
        "archive_bytes": int(archive_info.st_size),
        "archive_sha256": archive_digest,
        "members": records,
    }
    payload = (json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8")
    from .io import _atomic_write_bytes  # noqa: PLC0415 - avoid eager I/O imports

    _atomic_write_bytes(target / _EXTRACTION_RECEIPT, payload)


def _require_confined_parent(target: Path, dest_root: Path, entry: dict[str, Any]) -> None:
    """Refuse an extraction whose parent folder resolves outside the dataset folder.

    ``extract_dir`` is checked lexically when the registry is read, but mkdir,
    the staging folder and the final rename all follow a symlinked folder on
    the way. The dataset folder itself may be a symlink (a data folder on
    another disk); what lies beneath it must stay beneath it once resolved.
    """
    root = dest_root.resolve()
    parent = target.parent.resolve()
    if parent != root and root not in parent.parents:
        raise DatasetError(
            f"{entry['id']!r}: extract_dir {entry['archive']['extract_dir']!r} "
            f"passes through a symlink to {parent}, outside the dataset folder "
            f"{root}, so nothing was extracted. Replace the symlink with a real "
            "folder, or fetch into a dataset folder without it."
        )


def _extract(archive: Path, entry: dict[str, Any], dest_root: Path,
             *, quiet: bool = False) -> Path:
    """Unpack a registry archive under ``dest_root/<extract_dir>``, idempotently."""
    spec = entry.get("archive") or {}
    fmt = spec.get("format")
    if fmt != "zip":
        raise DatasetError(
            f"{entry['id']!r}: archive format {fmt!r} is not supported (zip only)"
        )
    target = dest_root / spec["extract_dir"]
    _require_confined_parent(target, dest_root, entry)
    if target.is_symlink():
        raise DatasetError(
            f"{entry['id']!r}: refusing symlink extraction target {target}"
        )
    if target.exists() and not target.is_dir():
        raise DatasetError(
            f"{entry['id']!r}: extraction target {target} is not a directory"
        )
    if target.exists() and _receipt_matches(target, entry):
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    # Again after mkdir: a symlink swapped in meanwhile would take the staging
    # folder and the extracted tree with it.
    _require_confined_parent(target, dest_root, entry)
    staging: Optional[Path] = None
    try:
        with zipfile.ZipFile(archive) as zf:
            files, directories = _preflight_zip(archive, zf)
            if target.exists() and _legacy_tree_matches(
                target, files, directories
            ):
                _write_extraction_receipt(
                    target, entry, archive, files, directories
                )
                return target
            staging = Path(
                tempfile.mkdtemp(prefix=f".{target.name}.part-", dir=target.parent)
            )
            zf.extractall(staging)
        _write_extraction_receipt(staging, entry, archive, files, directories)
        if not _receipt_matches(staging, entry):
            raise DatasetError(
                f"{archive.name}: extracted tree failed its own integrity receipt"
            )
        if target.is_symlink():
            raise DatasetError(
                f"{entry['id']!r}: refusing symlink extraction target {target}"
            )
        if target.exists() and not target.is_dir():
            raise DatasetError(
                f"{entry['id']!r}: extraction target {target} is not a directory"
            )
        if target.exists() and _receipt_matches(target, entry):
            shutil.rmtree(staging, ignore_errors=True)
            return target
        if target.exists():
            if any(target.iterdir()):
                raise DatasetError(
                    f"{entry['id']!r}: existing extraction target {target} "
                    "failed its integrity receipt/CRC check and was left "
                    "untouched. Move it aside, then fetch or load again."
                )
            target.rmdir()
        _require_confined_parent(target, dest_root, entry)
        try:
            staging.replace(target)
        except OSError:
            # Another fetch can publish the same verified tree after our final
            # existence check but before this rename.  Treat that exact,
            # receipt-bound tree as success; any other rename failure still
            # surfaces and our private staging directory is cleaned below.
            if target.exists() and _receipt_matches(target, entry):
                shutil.rmtree(staging, ignore_errors=True)
                return target
            raise
        staging = None
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
    if not quiet:
        print(f"  extracted {archive.name} -> {target}")
    return target


def _failed_download_message(name: str, exc: VerificationError) -> str:
    """Say why a fresh download of ``name`` failed, and what will fix it.

    The staging file is deleted by then and the cached ``name`` is untouched,
    so the message speaks of "the download" and never of ``name`` as suspect.
    Only a short download can be cured by fetching again.
    """
    head = (
        f"The new download of {name} failed verification and was removed; "
        "the cache is unchanged."
    )
    detail = exc.detail or str(exc)
    if exc.reason == "transfer":
        return f"{head} {detail} Run the fetch again."
    if exc.reason == "short":
        return (
            f"{head} {detail} The connection dropped or the source sent an "
            "error page. Run the fetch again; if the new download is short by "
            "the same amount, the source is sending another file: check the "
            "dataset's URL in research/DATA.md."
        )
    if exc.reason in {"larger", "html", "magic", "sha256"}:
        return (
            f"{head} {detail} Fetching again downloads the same bytes: the "
            "source has changed or the registry entry is wrong. Compare the "
            "dataset's URL, size and sha256 in research/DATA.md with the "
            "source, and update the registry entry before fetching again."
        )
    return f"{head} {detail}"


def _existing_file_mismatch(
    out: Path, dataset_id: str, entry: dict[str, Any], exc: VerificationError
) -> VerificationError:
    """Refuse to replace a file that is not the registered download.

    The message describes the mismatch without quoting the file: it may be
    the caller's own data under a name a custom registry happens to use.
    """
    size = out.stat().st_size
    want = entry.get("bytes")
    suffix = Path(str(entry.get("filename") or out.name)).suffix.lower()
    why = {
        "short": f"it is {size:,} bytes and the entry records {want:,}" if want else None,
        "larger": f"it is {size:,} bytes and the entry records {want:,}" if want else None,
        "html": "it is an HTML or XML page",
        "magic": f"it does not start like a {suffix} file",
        "sha256": "its SHA-256 differs from the entry's",
    }.get(exc.reason or "") or "it failed verification"
    return VerificationError(
        f"{out} does not match the registry entry {dataset_id!r} ({why}), so "
        "mtrack left it as it is. Move it away and fetch again, or replace it "
        "with a verified download: pass --force to "
        "`python -m mtrack.datasets fetch` (force=True to datasets.fetch).",
        reason="existing",
        detail=f"The file already at that path does not match the entry ({why}).",
    )


def fetch(
    dataset_id: str,
    dest: Optional[str | os.PathLike[str]] = None,
    allow_noncommercial: bool = False,
    *,
    force: bool = False,
    extract: bool = True,
    quiet: bool = False,
    registry: Optional[str | os.PathLike[str]] = None,
) -> Path:
    """Download a dataset, verify it, and unpack it if it is an archive.

    Idempotent: a file already present and verifying is left alone and its path
    returned without touching the network. A file present but *failing*
    verification is refused and left as it is (``reason="existing"``): nothing
    proves mtrack wrote it, and a custom registry entry can name any file in
    the folder. ``force=True`` replaces it, and any verifying file, with a
    download that passes verification first.

    Returns the path to the downloaded artefact (the archive itself, for
    archived datasets — :func:`load` is what resolves the movie inside it).

    Raises :class:`LicenceError` **before any network access** for a
    ``noncommercial`` or ``unknown`` dataset unless ``allow_noncommercial``.
    """
    entry = get_dataset(dataset_id, registry)
    _check_licence(entry, allow_noncommercial)

    url = entry.get("url")
    if not url:
        raise DatasetError(
            f"{dataset_id!r} has no URL in the registry "
            f"(status={entry.get('status')!r}). {entry.get('notes') or ''}".strip()
        )

    root = Path(dest) if dest is not None else data_dir()
    out = root / entry["filename"]
    _refuse_unpinned_shipped_entry(entry, out.name)
    # Said on every receipt line for an entry without a digest: size and
    # leading bytes cannot tell the registered file from another of that size.
    unverified = (
        ""
        if entry.get("sha256")
        else "  UNVERIFIED: the registry records no sha256, so only the size "
        "and leading bytes were checked"
    )

    need = force or not out.exists()
    if not need:
        try:
            verify_file(out, entry)
        except VerificationError as exc:
            raise _existing_file_mismatch(out, dataset_id, entry, exc) from None
        if not quiet:
            print(f"  have    {out.name}  {out.stat().st_size:,} bytes  "
                  f"{entry.get('licence') or 'licence not stated'}{unverified}")
    if need:
        # Verify each candidate's size, magic bytes and digest in a private sibling before
        # atomically publishing it. This preserves a valid cache entry if a concurrent
        # refresh fails verification.
        out.parent.mkdir(parents=True, exist_ok=True)
        _remove_stale_staging(out)
        candidate_fd, raw_candidate = tempfile.mkstemp(
            dir=out.parent,
            prefix=f".{out.name}.",
            suffix=".verify",
        )
        os.close(candidate_fd)
        candidate = Path(raw_candidate)
        candidate.unlink()
        try:
            final_url = _download(url, candidate, quiet=True, max_bytes=entry.get("bytes"))
            try:
                held = os.open(candidate, os.O_RDONLY)
            except FileNotFoundError:
                held = None  # verify_file reports the missing file
            try:
                if held is not None:
                    _lock_staging(held)
                verify_file(candidate, entry)
                os.replace(candidate, out)
            finally:
                if held is not None:
                    os.close(held)
            if not quiet:
                via = (
                    f"  via {_receipt_url(final_url)}"
                    if isinstance(final_url, str) and final_url != url
                    else ""
                )
                print(f"  fetched {out.name}  {out.stat().st_size:,} bytes{via}{unverified}")
        except VerificationError as exc:
            raise VerificationError(
                _failed_download_message(out.name, exc),
                reason=exc.reason,
                detail=exc.detail,
            ) from exc
        finally:
            candidate.unlink(missing_ok=True)

    if extract and entry.get("archive"):
        _extract(out, entry, root, quiet=quiet)
    return out


# --------------------------------------------------------------------------- #
# Loading pixels
# --------------------------------------------------------------------------- #


def _resolve_movie_path(
    entry: dict[str, Any], dest: Optional[str | os.PathLike[str]] = None
) -> Path:
    """Absolute path to the movie file or frame directory, or explain why not."""
    movie = entry.get("movie") or {}
    kind = movie.get("kind")
    root = Path(dest) if dest is not None else data_dir()

    if kind == "not-a-movie":
        raise DatasetError(
            f"{entry['id']!r} is not a movie. {entry.get('notes') or ''}".strip()
        )
    if kind == "unresolved":
        raise DatasetError(
            f"{entry['id']!r} has no resolved movie path in the registry — the "
            "archive has not been opened, so the member name is unknown. Fetch "
            "it, look inside, and fill in movie.path. "
            f"{entry.get('notes') or ''}".strip()
        )
    p = root / movie["path"]
    if not p.exists():
        raise DatasetError(
            f"{entry['id']!r}: nothing at {p}. Run "
            f"`python -m mtrack.datasets fetch {entry['id']}` or "
            "`bash scripts/fetch_test_data.sh` first."
        )
    return p


def _stack_frame_directory(
    directory: Path, pattern: str
) -> tuple[np.ndarray, list[Path]]:
    """Read a directory of one-frame TIFFs into a ``(T, Y, X)`` array.

    Ordering is by filename, which is correct for every dataset registered here
    because all of them zero-pad their frame numbers. It is checked rather than
    assumed: mismatched shapes raise instead of being broadcast into silence.
    """
    from .io import _read_whole_tiff  # noqa: PLC0415 - heavy, and only this branch needs it

    files = sorted(p for p in directory.iterdir()
                   if fnmatch.fnmatch(p.name, pattern))
    if not files:
        raise DatasetError(f"No files matching {pattern!r} in {directory}")

    planes: list[np.ndarray] = []
    for f in files:
        a = _read_whole_tiff(f)
        if a.ndim != 2:
            raise DatasetError(
                f"{f.name} is {a.ndim}-dimensional; a frame directory must hold "
                "single 2-D planes"
            )
        if planes and a.shape != planes[0].shape:
            raise DatasetError(
                f"{f.name} is {a.shape}, but {files[0].name} is "
                f"{planes[0].shape}. Frames of one movie must agree."
            )
        planes.append(a)
    return np.stack(planes, axis=0), files


def load(
    dataset_id: str,
    dest: Optional[str | os.PathLike[str]] = None,
    *,
    fetch_if_missing: bool = True,
    allow_noncommercial: bool = False,
    frame_range: Optional[Sequence[int]] = None,
    registry: Optional[str | os.PathLike[str]] = None,
    quiet: bool = True,
) -> Movie:
    """Load a registered dataset as a :class:`~mtrack.types.Movie`.

    The registry's calibration is applied when — and only when — the file itself
    does not carry it. That is the point of the whole module: Zenodo 6850280's
    43 nm pixel and 2 s interval exist nowhere but the deposit's prose, and
    without this they are lost the moment anyone loads the file directly.

    Note that a registry-supplied number arrives as ``calibration_source ==
    "user"``, which is correct: a human read it off a landing page and typed it
    in. Where it came from is in ``calibration.note`` in the registry.
    """
    entry = get_dataset(dataset_id, registry)
    from . import io as _io  # noqa: PLC0415 - avoids paying for io at import

    root = Path(dest) if dest is not None else data_dir()
    archive = entry.get("archive") or {}
    target = root / archive["extract_dir"] if archive else None
    if archive and (target is None or not _receipt_matches(target, entry)):
        if fetch_if_missing and entry.get("url"):
            fetch(dataset_id, dest, allow_noncommercial, quiet=quiet, registry=registry)
        else:
            archive_path = local_path(dataset_id, dest, registry)
            verify_file(archive_path, entry)
            _extract(archive_path, entry, root, quiet=quiet)
    elif (
        fetch_if_missing
        and entry.get("url")
        and not is_available(dataset_id, dest, registry)
    ):
        fetch(dataset_id, dest, allow_noncommercial, quiet=quiet, registry=registry)

    path = _resolve_movie_path(entry, dest)
    calib = _calibration_block(entry)
    px, dt = calib.get("pixel_size_um"), calib.get("frame_interval_s")

    spec = entry.get("movie") or {}
    if spec.get("kind") != "frame-directory":
        # ``movie.axes`` overrides what the file claims. Zenodo 6850280 writes
        # 167 **timepoints** into an ImageJ header that calls them `slices`, and
        # load_movie's default z="max" then maximum-projects the whole movie
        # into a single frame — 167 timepoints in, one frame out. The registry
        # is the right place to record which specific files lie about their
        # axes; `axes` is load_movie's own override for exactly this.
        #
        # ``movie.channel`` matters for the same reason and fails more quietly.
        # SSBD:11740 is 37 timepoints x 2 channels with the comets in channel 1
        # and an mCherry tight-junction marker in channel 0, so defaulting to 0
        # returns a movie of the right shape and frame count showing the wrong
        # protein — an error no downstream check can see. 0-based, matching
        # load_movie.
        return _io.load_movie(
            path,
            pixel_size_um=px,
            frame_interval_s=dt,
            frame_range=frame_range,
            channel=int(spec.get("channel") or 0),
            **({"axes": spec["axes"]} if spec.get("axes") else {}),
        )

    array, _files = _stack_frame_directory(path, spec.get("glob") or "*.tif")
    movie = _io.load_movie(
        array,
        axes="TYX",
        pixel_size_um=px,
        frame_interval_s=dt,
        frame_range=frame_range,
    )
    # load_movie cannot know a directory's provenance, so fill it in here.
    movie.meta.filename = path.name
    movie.meta.path = str(path)
    movie.meta.dtype = str(array.dtype)
    return movie


# --------------------------------------------------------------------------- #
# Ground truth
# --------------------------------------------------------------------------- #


_PIXEL_UNITS = {"", " ", "pixel", "pixels", "px", "none", "unitless"}

#: Ground-truth XML is downloaded from the internet, so it is untrusted input.
#: 256 MB is comfortably above the largest file registered here (the ISBI
#: high-density annotation is ~7 MB) and well below anything that would exhaust
#: memory on parse.
_MAX_XML_BYTES = 256 << 20
_MAX_XML_NODES = 2_000_000
_MAX_GROUND_TRUTH_POINTS = 1_000_000
_MAX_CTC_BYTES = 64 << 20
_MAX_CTC_RECORDS = 1_000_000
_XML_DTD_RE = re.compile(br"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def _parse_xml_file(path: Path) -> ET.Element:
    """Parse an XML file fetched from a public repository.

    ``xml.etree.ElementTree`` expands internal entities, so a crafted deposit
    could mount a billion-laughs memory exhaustion, and a DTD with an external
    entity could read local files. DTD and entity declarations are rejected
    before parsing. ``defusedxml`` supplies additional checks when installed.
    None of the formats read here — TrackMate exports, TrackContestISBI2012
    annotations — carry a ``DOCTYPE``.

    This follows ``mtrack.io._parse_xml_safely`` but **raises** instead of
    warning and returning ``None``: a ground-truth file that cannot be parsed
    must not quietly become an empty ground truth and a perfect recall score.
    """
    with open(path, "rb") as handle:
        payload = handle.read(_MAX_XML_BYTES + 1)
    if len(payload) > _MAX_XML_BYTES:
        raise DatasetError(
            f"{path.name} is over the {_MAX_XML_BYTES:,}-byte "
            "limit for ground-truth XML. Refusing to parse it."
        )
    # UTF-16/UTF-32 interleave ASCII declaration bytes with NULs. Scan both
    # representations because defusedxml is optional and the stdlib fallback
    # must never see an entity declaration either.
    if _XML_DTD_RE.search(payload) or _XML_DTD_RE.search(
        payload.replace(b"\0", b"")
    ):
        raise DatasetError(
            f"{path.name} declares a DTD, which no TrackMate or ISBI export "
            "does. Refusing to parse untrusted XML with entity declarations."
        )
    try:
        from defusedxml.ElementTree import fromstring as _fromstring  # type: ignore  # noqa: PLC0415
        from defusedxml.ElementTree import iterparse as _iterparse  # type: ignore  # noqa: PLC0415
    except ImportError:
        _fromstring = ET.fromstring
        _iterparse = ET.iterparse
    try:
        nodes = 0
        for event, element in _iterparse(
            io.BytesIO(payload), events=("start", "end")
        ):
            if event == "start":
                nodes += 1
                if nodes > _MAX_XML_NODES:
                    raise DatasetError(
                        f"{path.name} contains more than {_MAX_XML_NODES:,} XML "
                        "elements. Refusing to construct an unbounded annotation tree."
                    )
            else:
                element.clear()
        return _fromstring(payload)
    except DatasetError:
        raise
    except (ET.ParseError, ValueError) as exc:
        raise DatasetError(f"{path.name} is not well-formed XML: {exc}") from exc


def _points_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a POINT_COLUMNS table, correctly typed even when empty."""
    if not rows:
        return empty_frame(POINT_COLUMNS)
    df = pd.DataFrame(rows)[list(POINT_COLUMNS)]
    for c in ("track_id", "frame", "det_id"):
        df[c] = df[c].astype("int64")
    df["gap"] = df["gap"].astype(bool)
    for c in ("y_px", "x_px"):
        df[c] = df[c].astype("float64")
    return df.sort_values(["track_id", "frame"], kind="stable").reset_index(drop=True)


def _groundtruth_from_particles(
    particles: Iterable[tuple[list[tuple[int, float, float]]]],
    *,
    filename: str,
    path: str,
    calib: Calibration,
    params: dict[str, Any],
) -> GroundTruth:
    rows: list[dict[str, Any]] = []
    n_frames = 0
    for tid, dets in enumerate(particles):
        if len(rows) + len(dets) > _MAX_GROUND_TRUTH_POINTS:
            raise DatasetError(
                f"{filename}: annotation expands past the "
                f"{_MAX_GROUND_TRUTH_POINTS:,}-point limit"
            )
        frames = [frame for frame, _x, _y in dets]
        if len(frames) != len(set(frames)):
            raise DatasetError(
                f"{filename}: particle {tid} contains duplicate frame entries"
            )
        for frame, x, y in dets:
            if (
                frame < 0
                or frame > MAX_SAFE_INTEGER
                or not math.isfinite(x)
                or not math.isfinite(y)
            ):
                raise DatasetError(
                    f"{filename}: particle {tid} contains an invalid frame or "
                    "non-finite coordinate"
                )
            n_frames = max(n_frames, frame + 1)
            rows.append(
                {
                    "track_id": tid,
                    "frame": frame,
                    # x is the column, y is the row, in every format read here.
                    "y_px": y,
                    "x_px": x,
                    "det_id": -1,
                    "gap": False,
                }
            )
    points = _points_frame(rows)
    meta = SourceMeta(filename=filename, path=path, n_frames=n_frames)
    return GroundTruth(
        source=meta,
        calib=calib,
        seed=0,
        points=points,
        segments=empty_frame(SEGMENT_COLUMNS),
        params=params,
    )


def _iter_particle_elements(
    parent: ET.Element,
    filename: str,
) -> Iterator[list[tuple[int, float, float]]]:
    """Yield ``[(frame, x, y), ...]`` for each ``<particle>`` under ``parent``."""
    for particle_index, particle in enumerate(parent.findall("particle")):
        dets: list[tuple[int, float, float]] = []
        for detection_index, d in enumerate(particle.findall("detection")):
            dets.append(
                (
                    _xml_nonnegative_integer(
                        d.get("t"),
                        f"{filename}: particle {particle_index} detection "
                        f"{detection_index} t",
                    ),
                    _xml_finite_number(
                        d.get("x"),
                        f"{filename}: particle {particle_index} detection "
                        f"{detection_index} x",
                    ),
                    _xml_finite_number(
                        d.get("y"),
                        f"{filename}: particle {particle_index} detection "
                        f"{detection_index} y",
                    ),
                )
            )
        if dets:
            dets.sort(key=lambda r: r[0])
            yield dets


def _xml_finite_number(value: Optional[str], label: str) -> float:
    if value is None:
        raise DatasetError(f"{label} is missing")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise DatasetError(f"{label} must be a finite number; got {value!r}") from exc
    if not math.isfinite(number):
        raise DatasetError(f"{label} must be a finite number; got {value!r}")
    return number


def _xml_nonnegative_integer(value: Optional[str], label: str) -> int:
    number = _xml_finite_number(value, label)
    if not number.is_integer() or number < 0 or number > MAX_SAFE_INTEGER:
        raise DatasetError(
            f"{label} must be a nonnegative safe integer; got {value!r}"
        )
    return int(number)


def _optional_calibration_value(value: Any, label: str) -> Optional[float]:
    """Validate an adapter's explicit physical scale before any coercion."""
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"{label} must be a positive finite number; "
            f"got {_safe_value_repr(value)}"
        )
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"{label} must be a positive finite number; "
            f"got {_safe_value_repr(value)}"
        ) from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(
            f"{label} must be a positive finite number; "
            f"got {_safe_value_repr(value)}"
        )
    return number


def _scale_for(
    unit: Optional[str], coords: str, pixel_size_um: Optional[float], what: str
) -> float:
    """Multiplier turning stored coordinates into pixels."""
    if coords == "pixel":
        return 1.0
    if coords != "auto":
        if coords != "physical":
            raise ValueError(
                f"coords must be 'auto', 'pixel' or 'physical'; got {coords!r}"
            )
    if (unit or "").strip().lower() in _PIXEL_UNITS:
        if coords == "physical":
            raise DatasetError(
                f"{what}: coords='physical' but the file declares pixel/unitless "
                f"coordinates ({unit!r})"
            )
        return 1.0
    if pixel_size_um is None:
        raise DatasetError(
            f"{what}: coordinates are in physical units ({unit!r}), not pixels, "
            "but no pixel_size_um was given, so they cannot be converted."
        )
    from .io import _length_to_um  # noqa: PLC0415

    unit_um = _length_to_um(1.0, unit)
    if unit_um is None:
        raise DatasetError(
            f"{what}: spatial unit {unit!r} cannot be converted to micrometres. "
            "Pass coords='pixel' only if the declaration is known to be wrong."
        )
    px = float(pixel_size_um)
    if not math.isfinite(px) or px <= 0:
        raise ValueError(
            "pixel_size_um must be a positive finite number; "
            f"got {pixel_size_um!r}"
        )
    return float(unit_um) / px


def read_trackmate_xml(
    path: str | os.PathLike[str],
    *,
    coords: str = "auto",
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    calibration_source: str = "assumed",
    filtered_only: bool = True,
) -> GroundTruth:
    """Parse TrackMate tracks into a :class:`~mtrack.types.GroundTruth`.

    Handles both shapes TrackMate emits:

    **The simplified export** (``Tracks > particle > detection``), which is what
    the *Export tracks to XML file* action writes and what every real deposit
    here ships. Positions are attributes ``t``, ``x``, ``y``.

    **A full session file** (``TrackMate > Model > AllSpots`` /
    ``AllTracks``), where spots carry ``POSITION_X``/``POSITION_Y``/``FRAME``
    and tracks are edge lists that have to be walked. Positions there are in
    the model's spatial units, so ``Settings > ImageData/@pixelwidth`` is used
    to convert when present.

    Parameters
    ----------
    coords
        ``"auto"`` reads the file's declared unit; ``"pixel"`` forces the
        coordinates to be taken as pixels. Force it when the file lies — the
        ISBI-derived export declares ``spaceUnits="cm"`` for coordinates that
        are unambiguously pixels, since they run to 511 on a 512-pixel image.
    filtered_only
        For a session file, use ``<FilteredTracks>`` when present. That is the
        set TrackMate displays and exports, so it is the set a user would call
        "the tracks".

    Notes
    -----
    **A TrackMate file is a tool's output, not an annotation.** Scoring against
    it measures agreement with TrackMate at its authors' settings. Recall is
    interpretable; precision is not an error rate, because a detection
    TrackMate's threshold missed is indistinguishable from a false positive.
    """
    pixel_size_um = _optional_calibration_value(pixel_size_um, "pixel_size_um")
    frame_interval_s = _optional_calibration_value(
        frame_interval_s, "frame_interval_s"
    )
    p = Path(path)
    root = _parse_xml_file(p)

    if root.tag == "Tracks":
        unit = root.get("spaceUnits")
        scale = _scale_for(unit, coords, pixel_size_um, p.name)
        dt = frame_interval_s
        if dt is None and root.get("frameInterval") is not None:
            from .io import _time_to_s  # noqa: PLC0415

            interval = _xml_finite_number(
                root.get("frameInterval"), f"{p.name}: frameInterval"
            )
            if interval <= 0:
                raise DatasetError(f"{p.name}: frameInterval must be positive")
            dt = _time_to_s(interval, root.get("timeUnits"))
        particles = [
            [(t, x * scale, y * scale) for t, x, y in dets]
            for dets in _iter_particle_elements(root, p.name)
        ]
        declared = root.get("nTracks")
        if declared is not None and _xml_nonnegative_integer(
            declared, f"{p.name}: nTracks"
        ) != len(particles):
            raise DatasetError(
                f"{p.name}: header declares nTracks={declared} but the file "
                f"contains {len(particles)} <particle> elements."
            )
        params = {
            "ground_truth_format": "trackmate-xml",
            "ground_truth_variant": "simplified-export",
            "trackmate_version": root.get("from"),
            "declared_space_units": unit,
            "coordinate_scale_to_px": scale,
            "reference_kind": "tool-output",
            "reference_note": (
                "TrackMate output at its authors' settings, not a hand "
                "annotation. Precision against it is not an error rate."
            ),
        }
    elif root.tag == "TrackMate":
        particles, params = _parse_trackmate_session(
            root, p, coords, pixel_size_um, frame_interval_s, filtered_only
        )
        metadata_px = params.pop("_px", None)
        effective_px = (
            pixel_size_um if pixel_size_um is not None else metadata_px
        )
        dt = frame_interval_s if frame_interval_s is not None else params.pop("_dt", None)
    else:
        raise DatasetError(
            f"{p.name}: root element is <{root.tag}>, not <Tracks> or <TrackMate>. "
            "This does not look like a TrackMate export."
        )

    if root.tag != "TrackMate":
        effective_px = pixel_size_um
    provided_source = calibration_source if calibration_source != "assumed" else "user"
    px_source = (
        provided_source
        if pixel_size_um is not None
        else ("metadata" if effective_px is not None else "assumed")
    )
    dt_source = (
        provided_source
        if frame_interval_s is not None
        else ("metadata" if dt is not None else "assumed")
    )
    aggregate_source = (
        "assumed"
        if "assumed" in {px_source, dt_source}
        else ("user" if "user" in {px_source, dt_source} else "metadata")
    )
    calib = Calibration(
        pixel_size_um=(
            float(effective_px)
            if effective_px is not None
            else Calibration().pixel_size_um
        ),
        frame_interval_s=(
            float(dt) if dt is not None else Calibration().frame_interval_s
        ),
        source=aggregate_source,  # type: ignore[arg-type]
        pixel_size_source=px_source,  # type: ignore[arg-type]
        frame_interval_source=dt_source,  # type: ignore[arg-type]
    )
    return _groundtruth_from_particles(
        particles, filename=p.name, path=str(p.resolve()), calib=calib, params=params
    )


def _parse_trackmate_session(
    root: ET.Element,
    p: Path,
    coords: str,
    pixel_size_um: Optional[float],
    frame_interval_s: Optional[float],
    filtered_only: bool,
) -> tuple[list[list[tuple[int, float, float]]], dict[str, Any]]:
    """Walk a full ``<TrackMate>`` session: spots by id, then edges into tracks."""
    model = root.find("Model")
    if model is None:
        raise DatasetError(f"{p.name}: <TrackMate> file has no <Model> element")

    metadata_px: Optional[float] = None
    image = root.find("./Settings/ImageData")
    unit = model.get("spatialunits")
    if (
        pixel_size_um is None
        and image is not None
        and image.get("pixelwidth") is not None
    ):
        width_in_unit = _xml_finite_number(
            image.get("pixelwidth"), f"{p.name}: ImageData pixelwidth"
        )
        height_in_unit = _xml_finite_number(
            image.get("pixelheight"), f"{p.name}: ImageData pixelheight"
        )
        if width_in_unit <= 0 or height_in_unit <= 0:
            raise DatasetError(
                f"{p.name}: ImageData pixel width/height must be positive"
            )
        if not math.isclose(
            width_in_unit, height_in_unit, rel_tol=1e-6, abs_tol=0.0
        ):
            raise DatasetError(
                f"{p.name}: anisotropic TrackMate pixels "
                f"({width_in_unit:g} x {height_in_unit:g} {unit or 'units'}) "
                "cannot be represented by mtrack's single pixel_size_um"
            )
        from .io import _length_to_um  # noqa: PLC0415

        metadata_px = _length_to_um(width_in_unit, unit)
    px = pixel_size_um if pixel_size_um is not None else metadata_px
    scale = _scale_for(unit, coords, px, p.name)

    spots: dict[str, tuple[int, float, float]] = {}
    for frame_index, frame_el in enumerate(model.findall("./AllSpots/SpotsInFrame")):
        frame_attr = frame_el.get("frame")
        for spot_index, spot in enumerate(frame_el.findall("Spot")):
            sid = spot.get("ID")
            if sid is None:
                raise DatasetError(
                    f"{p.name}: frame block {frame_index} spot {spot_index} has no ID"
                )
            if sid in spots:
                raise DatasetError(f"{p.name}: duplicate TrackMate spot ID {sid!r}")
            frame = _xml_nonnegative_integer(
                spot.get("FRAME", frame_attr), f"{p.name}: spot {sid} FRAME"
            )
            spots[sid] = (
                frame,
                _xml_finite_number(
                    spot.get("POSITION_X"), f"{p.name}: spot {sid} POSITION_X"
                )
                * scale,
                _xml_finite_number(
                    spot.get("POSITION_Y"), f"{p.name}: spot {sid} POSITION_Y"
                )
                * scale,
            )

    keep: Optional[set[str]] = None
    if filtered_only:
        filtered = model.find("./FilteredTracks")
        if filtered is not None:
            ids = {t.get("TRACK_ID") for t in filtered.findall("TrackID")}
            ids.discard(None)
            keep = ids  # type: ignore[assignment]

    particles: list[list[tuple[int, float, float]]] = []
    seen_track_ids: set[str] = set()
    for track in model.findall("./AllTracks/Track"):
        tid = track.get("TRACK_ID")
        if tid is None:
            raise DatasetError(f"{p.name}: TrackMate track has no TRACK_ID")
        if tid in seen_track_ids:
            raise DatasetError(f"{p.name}: duplicate TrackMate TRACK_ID {tid!r}")
        seen_track_ids.add(tid)
        if keep is not None and tid not in keep:
            continue
        members: set[str] = set()
        for edge in track.findall("Edge"):
            for key in ("SPOT_SOURCE_ID", "SPOT_TARGET_ID"):
                sid = edge.get(key)
                if sid is not None:
                    members.add(sid)
        missing = sorted(member for member in members if member not in spots)
        if missing:
            raise DatasetError(
                f"{p.name}: track {tid} references unknown spot IDs "
                + ", ".join(missing[:5])
            )
        dets = [spots[s] for s in members]
        if dets:
            dets.sort(key=lambda r: r[0])
            particles.append(dets)

    params: dict[str, Any] = {
        "ground_truth_format": "trackmate-xml",
        "ground_truth_variant": "session-file",
        "trackmate_version": root.get("version"),
        "declared_space_units": unit,
        "coordinate_scale_to_px": scale,
        "filtered_only": filtered_only,
        "reference_kind": "tool-output",
        "reference_note": (
            "TrackMate output at its authors' settings, not a hand annotation. "
            "Precision against it is not an error rate."
        ),
    }
    if image is not None:
        if metadata_px is not None:
            params["_px"] = metadata_px
        if frame_interval_s is None and image.get("timeinterval") is not None:
            interval = _xml_finite_number(
                image.get("timeinterval"), f"{p.name}: ImageData timeinterval"
            )
            from .io import _time_to_s  # noqa: PLC0415

            dt = _time_to_s(interval, model.get("timeunits"))
            if dt is not None:
                if dt <= 0:
                    raise DatasetError(
                        f"{p.name}: ImageData timeinterval must be positive"
                    )
                params["_dt"] = dt
    return particles, params


def read_isbi_xml(
    path: str | os.PathLike[str],
    *,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    calibration_source: str = "assumed",
) -> GroundTruth:
    """Parse an ISBI Particle Tracking Challenge ``TrackContestISBI2012`` file.

    Unlike a TrackMate export this **is** ground truth: it was generated with
    the pixels by the challenge's simulator, so precision against it is a real
    error rate. Coordinates are unitless sub-pixel positions.
    """
    pixel_size_um = _optional_calibration_value(pixel_size_um, "pixel_size_um")
    frame_interval_s = _optional_calibration_value(
        frame_interval_s, "frame_interval_s"
    )
    p = Path(path)
    root = _parse_xml_file(p)
    node = root if root.tag == "TrackContestISBI2012" else root.find(
        ".//TrackContestISBI2012"
    )
    if node is None:
        raise DatasetError(
            f"{p.name}: no <TrackContestISBI2012> element; root is <{root.tag}>."
        )
    particles = list(_iter_particle_elements(node, p.name))
    provided_source = calibration_source if calibration_source != "assumed" else "user"
    px_source = provided_source if pixel_size_um is not None else "assumed"
    dt_source = provided_source if frame_interval_s is not None else "assumed"
    aggregate_source = (
        "assumed"
        if "assumed" in {px_source, dt_source}
        else provided_source
    )
    calib = Calibration(
        pixel_size_um=(
            float(pixel_size_um)
            if pixel_size_um is not None
            else Calibration().pixel_size_um
        ),
        frame_interval_s=(
            float(frame_interval_s)
            if frame_interval_s is not None
            else Calibration().frame_interval_s
        ),
        source=aggregate_source,  # type: ignore[arg-type]
        pixel_size_source=px_source,  # type: ignore[arg-type]
        frame_interval_source=dt_source,  # type: ignore[arg-type]
    )
    params = {
        "ground_truth_format": "isbi-xml",
        "scenario": node.get("scenario"),
        "snr": node.get("SNR"),
        "density": node.get("density"),
        "generated": node.get("generationDateTime"),
        "reference_kind": "true-ground-truth",
        "reference_note": (
            "The challenge's own annotation, generated with the pixels. "
            "Precision against it is a genuine error rate."
        ),
    }
    return _groundtruth_from_particles(
        particles, filename=p.name, path=str(p.resolve()), calib=calib, params=params
    )


def read_ctc(
    path: str | os.PathLike[str],
    *,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
) -> GroundTruth:
    """Parse a Cell Tracking Challenge ``res_track.txt`` / ``man_track.txt``.

    Four whitespace-separated integers per line: ``L B E P`` — label, begin
    frame, end frame, parent label. The file records *track topology only*; it
    carries no positions, because CTC positions live in the per-frame label
    masks beside it. So the points table has the right ``track_id``/``frame``
    structure with ``NaN`` coordinates, which is enough for track-lifetime
    checks and honest about the rest.
    """
    pixel_size_um = _optional_calibration_value(pixel_size_um, "pixel_size_um")
    frame_interval_s = _optional_calibration_value(
        frame_interval_s, "frame_interval_s"
    )
    p = Path(path)
    with open(p, "rb") as handle:
        payload = handle.read(_MAX_CTC_BYTES + 1)
    if len(payload) > _MAX_CTC_BYTES:
        raise DatasetError(
            f"{p.name} exceeds the {_MAX_CTC_BYTES:,}-byte CTC input limit"
        )
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DatasetError(f"{p.name} is not valid UTF-8 text: {exc}") from exc

    records: list[tuple[int, int, int, int]] = []
    seen_labels: set[int] = set()
    point_count = 0
    for lineno, line in enumerate(io.StringIO(text), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if len(records) >= _MAX_CTC_RECORDS:
            raise DatasetError(
                f"{p.name} contains more than {_MAX_CTC_RECORDS:,} CTC records"
            )
        parts = line.split()
        if len(parts) != 4:
            raise DatasetError(
                f"{p.name}:{lineno}: expected 4 fields 'L B E P', got {len(parts)}"
            )
        try:
            label, begin, end, parent = (int(v) for v in parts)
        except ValueError as exc:
            raise DatasetError(f"{p.name}:{lineno}: non-integer field — {exc}") from exc
        if not 1 <= label <= MAX_SAFE_INTEGER:
            raise DatasetError(
                f"{p.name}:{lineno}: label must be a positive safe integer"
            )
        if not 0 <= parent <= MAX_SAFE_INTEGER:
            raise DatasetError(
                f"{p.name}:{lineno}: parent must be a nonnegative safe integer"
            )
        if begin < 0 or end < 0:
            raise DatasetError(
                f"{p.name}:{lineno}: frame bounds must be nonnegative"
            )
        if end > MAX_SAFE_INTEGER:
            raise DatasetError(
                f"{p.name}:{lineno}: end frame exceeds the safe integer range"
            )
        if end < begin:
            raise DatasetError(
                f"{p.name}:{lineno}: end frame {end} precedes begin frame {begin}"
            )
        if label in seen_labels:
            raise DatasetError(f"{p.name}:{lineno}: duplicate track label {label}")
        seen_labels.add(label)
        point_count += end - begin + 1
        if point_count > _MAX_GROUND_TRUTH_POINTS:
            raise DatasetError(
                f"{p.name}: CTC lifetimes expand past the "
                f"{_MAX_GROUND_TRUTH_POINTS:,}-point limit"
            )
        records.append((label, begin, end, parent))

    missing_parents = sorted(
        {parent for _label, _begin, _end, parent in records}
        - {0}
        - seen_labels
    )
    if missing_parents:
        raise DatasetError(
            f"{p.name}: parent labels are absent from the file: "
            + ", ".join(str(parent) for parent in missing_parents[:5])
        )

    rows: list[dict[str, Any]] = []
    n_frames = 0
    for label, begin, end, _parent in records:
        n_frames = max(n_frames, end + 1)
        for f in range(begin, end + 1):
            rows.append({"track_id": label, "frame": f, "y_px": float("nan"),
                         "x_px": float("nan"), "det_id": -1, "gap": False})

    px_source = "user" if pixel_size_um is not None else "assumed"
    dt_source = "user" if frame_interval_s is not None else "assumed"
    calib = Calibration(
        pixel_size_um=(
            float(pixel_size_um)
            if pixel_size_um is not None
            else Calibration().pixel_size_um
        ),
        frame_interval_s=(
            float(frame_interval_s)
            if frame_interval_s is not None
            else Calibration().frame_interval_s
        ),
        source="assumed" if "assumed" in {px_source, dt_source} else "user",
        pixel_size_source=px_source,
        frame_interval_source=dt_source,
    )
    return GroundTruth(
        source=SourceMeta(filename=p.name, path=str(p.resolve()), n_frames=n_frames),
        calib=calib,
        points=_points_frame(rows),
        segments=empty_frame(SEGMENT_COLUMNS),
        params={
            "ground_truth_format": "ctc",
            "reference_kind": "topology-only",
            "parent_by_track_id": {
                str(label): parent for label, _begin, _end, parent in records
            },
            "reference_note": (
                "CTC res_track.txt carries track lifetimes, not positions. "
                "y_px/x_px are NaN; localisation metrics are meaningless here."
            ),
        },
    )


#: Why a curated reference is not simply "truth". Kept in one place so the
#: benchmark, the registry and the parser all say the same thing.
_CURATED_NOTE = (
    "Human-verified tracks exported from the viewer. Precision against it is an "
    "error rate only over the region a human actually inspected — check the "
    "curation coverage before quoting it."
)

_SYNTHETIC_NOTE = (
    "Exact simulator ground truth with known peak, centroid and plus-end "
    "positions and a complete simulated dynamic-instability trace."
)


def read_mtrack_groundtruth(path: str | os.PathLike[str]) -> GroundTruth:
    """Read an ``mtrack.groundtruth.v1`` document.

    The format has two shapes and each has an owner, so this delegates rather
    than duplicating either:

    * the **simulator's** shape, with ``peak_*``/``centroid_*``/``tip_*``
      positions and a ``microtubules`` block, is read by
      :func:`mtrack.synth.read_groundtruth`;
    * the **minimal** shape of ``docs/CONTRACT.md`` §4, which is what a human
      curator can actually produce, is read by
      :func:`mtrack.curation.read_groundtruth`.

    The tolerant reader below is the last resort, for a file written by neither
    — a hand-authored fixture, or an export from a future tool. It accepts any
    document with ``tracks[].points[]`` carrying ``frame``, ``y_px``, ``x_px``.
    """
    p = Path(path)
    try:
        from .io import _load_json_file  # noqa: PLC0415

        doc = _load_json_file(
            p, label="mtrack ground truth", reject_nonfinite=False
        )
    except ValueError as exc:
        raise DatasetError(f"{p.name}: invalid ground-truth JSON: {exc}") from exc
    schema = doc.get("schema") if isinstance(doc, dict) else None
    if schema != "mtrack.groundtruth.v1":
        from .io import describe_document_schema  # noqa: PLC0415

        raise DatasetError(
            f"{p.name}: expected schema 'mtrack.groundtruth.v1', got "
            f"{describe_document_schema(doc)}."
        )
    raw_tracks = doc.get("tracks")
    tracks = [] if raw_tracks is None else raw_tracks
    if not isinstance(tracks, list):
        raise ValueError("ground truth tracks must be a list")
    # Keep simulator-shaped documents on the simulator reader's strict path.
    # Falling through to the tolerant curated parser after simulator validation
    # fails would silently discard peak/centroid/tip measurements and turn a
    # malformed scientific record into a plausible-looking curated truth.
    simulator_point_keys = (
        "peak_y_px", "peak_x_px", "centroid_y_px", "centroid_x_px",
        "tip_y_px", "tip_x_px", "length_um", "speed_um_min",
    )
    rich = "params" in doc or "microtubules" in doc
    for track_index, tr in enumerate(tracks):
        if not isinstance(tr, dict):
            raise ValueError(f"tracks[{track_index}] must be an object")
        raw_points = tr.get("points")
        preview = [] if raw_points is None else raw_points
        if not isinstance(preview, list):
            raise ValueError(f"tracks[{track_index}].points must be a list")
        rich = rich or any(
            isinstance(point, dict)
            and any(key in point for key in simulator_point_keys)
            for point in preview
        )

    modules = ("synth",) if rich else ("curation", "synth")
    for module_name in modules:
        try:
            from importlib import import_module  # noqa: PLC0415

            module = import_module(f".{module_name}", __package__)
            gt = module.read_groundtruth(p)
        except Exception as exc:  # noqa: BLE001 - interoperability fallback
            if rich:
                raise ValueError(
                    f"simulator-shaped ground truth failed validation: {exc}"
                ) from exc
            continue
        if rich:
            gt.params.setdefault("ground_truth_format", "mtrack-simulated")
            gt.params.setdefault("reference_kind", "synthetic")
            gt.params.setdefault("reference_note", _SYNTHETIC_NOTE)
        else:
            gt.params.setdefault("ground_truth_format", "mtrack-curated")
            gt.params.setdefault("reference_kind", "human-curated")
            gt.params.setdefault("reference_note", _CURATED_NOTE)
        return gt

    raw_source = doc.get("source")
    src = {} if raw_source is None else raw_source
    if not isinstance(src, dict):
        raise ValueError("ground truth source must be an object")

    def whole(value: Any, field: str, *, minimum: int = 0) -> int:
        parsed = _safe_whole_number(value, field)
        if parsed < minimum:
            raise ValueError(f"{field} must be an integer >= {minimum}")
        return parsed

    def optional_number(value: Any, field: str) -> float:
        if value is None:
            return float("nan")
        return _safe_finite_number(value, field)

    calib = Calibration(
        pixel_size_um=(
            Calibration().pixel_size_um
            if src.get("pixel_size_um") is None
            else src.get("pixel_size_um")
        ),
        frame_interval_s=(
            Calibration().frame_interval_s
            if src.get("frame_interval_s") is None
            else src.get("frame_interval_s")
        ),
        source=src.get("calibration_source", "assumed"),
        pixel_size_source=src.get("pixel_size_calibration_source"),
        frame_interval_source=src.get("frame_interval_calibration_source"),
    )
    rows: list[dict[str, Any]] = []
    n_frames = whole(src.get("n_frames", 0), "source.n_frames")
    declared_n_frames = n_frames
    height_px = whole(src.get("height_px", 0), "source.height_px")
    width_px = whole(src.get("width_px", 0), "source.width_px")
    for track_index, tr in enumerate(tracks):
        if not isinstance(tr, dict):
            raise ValueError(f"tracks[{track_index}] must be an object")
        tid = whole(tr.get("id"), f"tracks[{track_index}].id")
        raw_points = tr.get("points")
        points = [] if raw_points is None else raw_points
        if not isinstance(points, list):
            raise ValueError(f"tracks[{track_index}].points must be a list")
        for point_index, pt in enumerate(points):
            if not isinstance(pt, dict):
                raise ValueError(
                    f"tracks[{track_index}].points[{point_index}] must be an object"
                )
            prefix = f"tracks[{track_index}].points[{point_index}]"
            frame = whole(pt.get("frame"), f"{prefix}.frame")
            if declared_n_frames and frame >= declared_n_frames:
                raise ValueError(
                    f"{prefix}.frame must be within the declared source frame range"
                )
            det_id = whole(pt.get("det_id", -1), f"{prefix}.det_id", minimum=-1)
            gap = pt.get("gap", False)
            if not isinstance(gap, (bool, np.bool_)):
                raise ValueError(f"{prefix}.gap must be a boolean")
            if bool(gap) and det_id != -1:
                raise ValueError(f"{prefix} gap points must use det_id -1")
            y_px = _safe_finite_number(pt.get("y_px"), f"{prefix}.y_px")
            x_px = _safe_finite_number(pt.get("x_px"), f"{prefix}.x_px")
            if y_px < 0 or (height_px and y_px >= height_px):
                raise ValueError(
                    f"{prefix}.y_px must be within the declared source image"
                )
            if x_px < 0 or (width_px and x_px >= width_px):
                raise ValueError(
                    f"{prefix}.x_px must be within the declared source image"
                )
            n_frames = max(n_frames, frame + 1)
            rows.append(
                {
                    "track_id": tid,
                    "frame": frame,
                    "y_px": y_px,
                    "x_px": x_px,
                    "det_id": det_id,
                    "gap": bool(gap),
                }
            )
    points = _points_frame(rows)
    _validate_point_table(
        points,
        label="ground truth points",
        validate_detection_references=True,
    )
    seg_rows: list[dict[str, Any]] = []
    for track_index, tr in enumerate(tracks):
        tid = whole(tr.get("id"), f"tracks[{track_index}].id")
        raw_segments = tr.get("segments")
        segment_values = [] if raw_segments is None else raw_segments
        if not isinstance(segment_values, list):
            raise ValueError(f"tracks[{track_index}].segments must be a list")
        for i, sg in enumerate(segment_values):
            if not isinstance(sg, dict):
                raise ValueError(f"tracks[{track_index}].segments[{i}] must be an object")
            prefix = f"tracks[{track_index}].segments[{i}]"
            kind = sg.get("kind", "growth")
            if kind not in {"growth", "pause", "shrink"}:
                raise ValueError(f"{prefix}.kind is unknown")
            start = whole(sg.get("start_frame", -1), f"{prefix}.start_frame")
            end = whole(sg.get("end_frame", -1), f"{prefix}.end_frame")
            if end < start:
                raise ValueError(f"{prefix}.end_frame must not precede start_frame")
            if declared_n_frames and end >= declared_n_frames:
                raise ValueError(
                    f"{prefix} must be within the declared source frame range"
                )
            seg_rows.append(
                {
                    "track_id": tid,
                    "segment_index": whole(
                        sg.get("segment_index", i), f"{prefix}.segment_index"
                    ),
                    "kind": kind,
                    "start_frame": start,
                    "end_frame": end,
                    "duration_s": optional_number(sg.get("duration_s"), f"{prefix}.duration_s"),
                    "length_um": optional_number(sg.get("length_um"), f"{prefix}.length_um"),
                    "speed_um_min": optional_number(sg.get("speed_um_min"), f"{prefix}.speed_um_min"),
                    "r2": optional_number(sg.get("r2"), f"{prefix}.r2"),
                }
            )
    segments = (
        pd.DataFrame(seg_rows)[list(SEGMENT_COLUMNS)]
        if seg_rows
        else empty_frame(SEGMENT_COLUMNS)
    )
    meta = SourceMeta(
        filename=src.get("filename") or p.name,
        path=src.get("path"),
        sha256=src.get("sha256"),
        n_frames=n_frames,
        height_px=height_px,
        width_px=width_px,
        dtype=src.get("dtype", "float32"),
        channel=whole(src.get("channel", 0), "source.channel"),
        z_reduction=src.get("z_reduction"),
        axes_override=src.get("axes_override"),
        raw_axes=src.get("raw_axes"),
        effective_axes=src.get("effective_axes"),
        axis_interpretation_source=src.get("axis_interpretation_source"),
    )
    raw_params = doc.get("params")
    params = {} if raw_params is None else raw_params
    if not isinstance(params, dict):
        raise ValueError("ground truth params must be an object")
    params = dict(params)
    params.setdefault("ground_truth_format", "mtrack-curated")
    params.setdefault("reference_kind", "human-curated")
    params.setdefault("reference_note", _CURATED_NOTE)
    return GroundTruth(
        source=meta,
        calib=calib,
        seed=whole(doc.get("seed", 0), "seed"),
        points=points,
        segments=segments,
        params=params,
    )


def load_ground_truth(
    dataset_id: str,
    dest: Optional[str | os.PathLike[str]] = None,
    *,
    registry: Optional[str | os.PathLike[str]] = None,
) -> Optional[GroundTruth]:
    """Ground truth for a registered dataset, or ``None`` if it has none.

    The returned object's ``source.n_frames`` is taken from the registry when it
    is known, because scoring needs the movie's frame count and a reference file
    only knows the frames in which something was tracked.
    """
    entry = get_dataset(dataset_id, registry)
    kind = entry.get("ground_truth")
    if kind is None:
        return None

    root = Path(dest) if dest is not None else data_dir()
    p = root / entry["ground_truth_path"]
    if not p.exists():
        raise DatasetError(
            f"{dataset_id!r}: no ground truth at {p}. Fetch the dataset first."
        )

    calib = _calibration_block(entry)
    px, dt = calib.get("pixel_size_um"), calib.get("frame_interval_s")
    cal_source = "user" if (px or dt) else "assumed"

    if kind == "trackmate-xml":
        gt = read_trackmate_xml(
            p,
            coords=entry.get("ground_truth_coords", "auto"),
            pixel_size_um=px,
            frame_interval_s=dt,
            calibration_source=cal_source,
        )
    elif kind == "isbi-xml":
        gt = read_isbi_xml(p, pixel_size_um=px, frame_interval_s=dt,
                           calibration_source=cal_source)
    elif kind == "ctc":
        gt = read_ctc(p, pixel_size_um=px, frame_interval_s=dt)
    elif kind == "mtrack-curated":
        gt = read_mtrack_groundtruth(p)
    else:  # pragma: no cover - validate_registry rejects this first
        raise DatasetError(f"{dataset_id!r}: unknown ground_truth kind {kind!r}")

    if entry.get("n_frames"):
        gt.source.n_frames = int(entry["n_frames"])
    shape = entry.get("shape_yx")
    if shape:
        gt.source.height_px, gt.source.width_px = int(shape[0]), int(shape[1])
    gt.params["dataset_id"] = dataset_id
    if entry.get("ground_truth_note"):
        gt.params["registry_note"] = entry["ground_truth_note"]

    counts = entry.get("ground_truth_counts") or {}
    for key, got in (("tracks", gt.n_tracks), ("detections", len(gt.points))):
        want = counts.get(key)
        if want is not None and int(want) != got:
            raise VerificationError(
                f"{dataset_id!r}: parsed {got} {key} but the registry records "
                f"{want}. Either the file changed or the parser is wrong; "
                "neither should be papered over."
            )
    return gt


# --------------------------------------------------------------------------- #
# The curation loop: a curated real movie becomes a benchmark dataset
# --------------------------------------------------------------------------- #


def _register_curated_unlocked(
    dataset_id: str,
    groundtruth_path: str | os.PathLike[str],
    *,
    source_dataset: Optional[str] = None,
    name: Optional[str] = None,
    curated_by: Optional[str] = None,
    curated_on: Optional[str] = None,
    notes: Optional[str] = None,
    benchmark: bool = True,
    registry: Optional[str | os.PathLike[str]] = None,
) -> dict[str, Any]:
    """Register a curated ``mtrack.groundtruth.v1`` file as a benchmark dataset.

    This is the last step of the loop that lets this project stop depending
    solely on synthetic validation:

        fetch a real movie -> track it -> curate the tracks in the viewer ->
        export ground truth -> **register it** -> it is in the standing
        benchmark from then on.

    ``source_dataset`` names the registered movie the curation was done on, and
    the new entry inherits its pixels, licence and calibration — curating tracks
    creates no new rights over someone else's imagery, so the licence must not
    be silently upgraded. Pass ``source_dataset=None`` only for a movie that is
    not itself registered, in which case the entry is written with the curated
    file as its only artefact and no pixels.

    The file is read and validated before anything is written, so a malformed
    export cannot land in the registry.
    """
    gt_path = Path(groundtruth_path)
    gt = read_mtrack_groundtruth(gt_path)  # validates, or raises

    reg_path = Path(registry) if registry is not None else registry_path()
    try:
        from .io import _load_json_file  # noqa: PLC0415

        doc = _load_json_file(reg_path, label="dataset registry")
    except ValueError as exc:
        raise DatasetError(f"{reg_path} is not valid bounded JSON: {exc}") from exc
    validate_registry(doc, where=str(reg_path))
    if any(e["id"] == dataset_id for e in doc["datasets"]):
        raise DatasetError(
            f"{dataset_id!r} is already in {reg_path}. Edit or remove it first; "
            "this function will not overwrite an existing entry."
        )

    root = data_dir()
    try:
        rel = str(gt_path.resolve().relative_to(root.resolve()))
    except ValueError as exc:
        raise DatasetError(
            f"{gt_path} is outside the data directory {root}. Curated ground "
            "truth must live under data/ so the registry path stays portable."
        ) from exc

    entry: dict[str, Any] = {
        "id": dataset_id,
        "name": name or f"Curated ground truth: {gt_path.stem}",
        "url": None,
        "filename": None,
        "bytes": None,
        "sha256": sha256_file(gt_path),
        "doi": None,
        "licence": None,
        "licence_tier": "unknown",
        "licence_source": "inherited from the curated movie",
        "status": "curated",
        "verified_on": curated_on or "",
        "modality": None,
        "label": None,
        "n_frames": int(gt.source.n_frames) or None,
        "shape_yx": (
            [int(gt.source.height_px), int(gt.source.width_px)]
            if gt.source.height_px and gt.source.width_px
            else None
        ),
        "dtype": None,
        "archive": None,
        "movie": {"kind": "unresolved", "path": None},
        "ground_truth": "mtrack-curated",
        "ground_truth_path": rel,
        "ground_truth_counts": {
            "tracks": int(gt.n_tracks),
            "detections": int(len(gt.points)),
        },
        "ground_truth_note": (
            "Human-curated in the mtrack viewer and exported as "
            "mtrack.groundtruth.v1. Unlike a TrackMate reference this is an "
            "annotation, so precision against it is an error rate — but only "
            "over what was actually inspected. Record the curation coverage."
        ),
        "calibration": {
            "pixel_size_um": (
                gt.calib.pixel_size_um
                if gt.calib.source != "assumed"
                or gt.calib.pixel_size_source in {"metadata", "user"}
                else None
            ),
            "frame_interval_s": (
                gt.calib.frame_interval_s
                if gt.calib.source != "assumed"
                or gt.calib.frame_interval_source in {"metadata", "user"}
                else None
            ),
            "source": (
                "curated"
                if gt.calib.source != "assumed"
                or gt.calib.pixel_size_source in {"metadata", "user"}
                or gt.calib.frame_interval_source in {"metadata", "user"}
                else "none-in-file"
            ),
            "note": "Carried through from the curated export.",
        },
        "exercises": ["human-curated real ground truth"],
        "tags": ["curated", "real-optics"],
        "benchmark": bool(benchmark),
        "provenance": None,
        "notes": notes,
        "curated_from": source_dataset,
        "curated_by": curated_by,
    }

    if source_dataset is not None:
        src = get_dataset(source_dataset, registry)
        for key in (
            "url", "filename", "bytes", "doi", "licence", "licence_tier",
            "licence_source", "modality", "label", "dtype", "archive", "movie",
            "provenance",
        ):
            entry[key] = src.get(key)
        entry["sha256"] = src.get("sha256")
        entry["n_frames"] = src.get("n_frames") or entry["n_frames"]
        entry["shape_yx"] = src.get("shape_yx") or entry["shape_yx"]
        if entry["calibration"]["source"] == "none-in-file":
            entry["calibration"] = dict(_calibration_block(src))
        entry["name"] = name or f"{src['name']} — human-curated ground truth"
        entry["tags"] = sorted(set((src.get("tags") or []) + ["curated"]))

    doc["datasets"].append(entry)
    validate_registry(doc, where="new entry")  # refuse to write an invalid file
    payload = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    from .io import _atomic_write_bytes  # noqa: PLC0415 - avoid eager I/O imports

    _atomic_write_bytes(reg_path, payload)
    return entry


def register_curated(
    dataset_id: str,
    groundtruth_path: str | os.PathLike[str],
    *,
    source_dataset: Optional[str] = None,
    name: Optional[str] = None,
    curated_by: Optional[str] = None,
    curated_on: Optional[str] = None,
    notes: Optional[str] = None,
    benchmark: bool = True,
    registry: Optional[str | os.PathLike[str]] = None,
) -> dict[str, Any]:
    """Register curated truth without losing a concurrent registry update."""
    reg_path = Path(registry) if registry is not None else registry_path()
    from .io import _cross_process_output_locks  # noqa: PLC0415

    # This lock deliberately covers the read, duplicate-ID check, append,
    # validation and atomic write. Locking only `_atomic_write_bytes` would keep
    # each JSON file well formed while still allowing last-writer-wins loss.
    with _cross_process_output_locks([reg_path]):
        return _register_curated_unlocked(
            dataset_id,
            groundtruth_path,
            source_dataset=source_dataset,
            name=name,
            curated_by=curated_by,
            curated_on=curated_on,
            notes=notes,
            benchmark=benchmark,
            registry=reg_path,
        )


register_curated.__doc__ = _register_curated_unlocked.__doc__


# --------------------------------------------------------------------------- #
# CLI: python -m mtrack.datasets
# --------------------------------------------------------------------------- #


def _cmd_list(args: Any) -> int:
    rows = list_datasets(
        tier=args.tier,
        has_ground_truth=args.with_gt if args.with_gt else None,
        tag=args.tag,
    )
    width = max((len(e["id"]) for e in rows), default=2)
    print(f"{'id':<{width}}  {'tier':<13} {'gt':<15} {'on disk':<8} name")
    for e in rows:
        here = "yes" if is_available(e["id"]) else "-"
        print(
            f"{e['id']:<{width}}  {e['licence_tier']:<13} "
            f"{str(e.get('ground_truth') or '-'):<15} {here:<8} {e['name']}"
        )
    return 0


def _cmd_fetch(args: Any) -> int:
    # The bare `fetch` with no ids stays permissive-only on purpose. `policy`
    # entries need no opt-in when named, but they are large enough that
    # sweeping them into a convenience bulk download would be a surprise.
    ids = args.ids or [
        e["id"] for e in list_datasets(tier="permissive") if e.get("url")
    ]
    seen: set[tuple[Any, Any]] = set()
    failed: list[str] = []
    for did in ids:
        entry = get_dataset(did)
        # Six registered datasets share REAL.zip. Deduplicate on the download
        # *and* where it unpacks, so one transfer serves all of them without
        # skipping a second archive that happens to reuse a filename.
        key = (entry.get("filename") or did,
               (entry.get("archive") or {}).get("extract_dir"))
        if key in seen:
            continue
        seen.add(key)
        try:
            fetch(did, allow_noncommercial=args.allow_noncommercial, force=args.force)
        except DatasetError as exc:
            print(f"  FAIL    {did}: {exc}")
            failed.append(did)
    if failed:
        print(f"\n{len(failed)} dataset(s) failed: {', '.join(failed)}")
        return 1
    return 0


def _cmd_info(args: Any) -> int:
    e = get_dataset(args.id)
    print(json.dumps(e, indent=2))
    print(f"\non disk: {is_available(args.id)}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser(
        prog="python -m mtrack.datasets",
        description="Inspect and fetch the verified dataset registry.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="list registered datasets")
    p_list.add_argument("--tier", choices=sorted(LICENCE_TIERS))
    p_list.add_argument("--tag")
    p_list.add_argument("--with-gt", action="store_true",
                        help="only datasets that can be scored")
    p_list.set_defaults(func=_cmd_list)

    p_fetch = sub.add_parser("fetch", help="download datasets (default: all permissive)")
    p_fetch.add_argument("ids", nargs="*")
    p_fetch.add_argument("--allow-noncommercial", action="store_true",
                         help="also fetch noncommercial/unknown-licence data. "
                              "Never commit it.")
    p_fetch.add_argument("--force", action="store_true",
                         help="replace a file already at the dataset's path, even "
                              "one that does not match the registry, with a "
                              "download that passes verification first")
    p_fetch.set_defaults(func=_cmd_fetch)

    p_info = sub.add_parser("info", help="print one registry entry")
    p_info.add_argument("id")
    p_info.set_defaults(func=_cmd_info)

    args = ap.parse_args(argv)
    from .io import MovieAnswer  # noqa: PLC0415

    try:
        return int(args.func(args))
    except MovieAnswer as answer:
        # A frame the reader cannot open asks the person for another file:
        # the answer goes last on stderr with the answer exit status.
        from .cli import print_answer  # noqa: PLC0415

        return print_answer(answer)
    except DatasetError as exc:
        print(f"error: {exc}")
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

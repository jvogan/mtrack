"""A dataset fetch stays inside its folder, its size and its digest.

No test touches the network: ``urlopen`` and ``_download`` are replaced.
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from mtrack import datasets as ds

REPO = Path(__file__).resolve().parents[2]
SHIPPED_REGISTRIES = (
    REPO / "data" / "registry.json",
    Path(ds.__file__).resolve().parent / "_data" / "registry.json",
)
needs_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")


def _entry(**over) -> dict:
    entry = {
        "id": "u", "name": "unit test", "url": "https://example.invalid/a.zip",
        "filename": "a.zip", "bytes": 4, "sha256": None, "licence": "CC0",
        "licence_tier": "permissive", "licence_source": "test", "status": "verified",
        "verified_on": "2026-07-24", "movie": {"kind": "file", "path": "a.zip"},
        "ground_truth": None, "ground_truth_path": None,
        "calibration": {"pixel_size_um": None, "frame_interval_s": None,
                        "source": "none-in-file", "note": None},
        "tags": [], "benchmark": False,
    }
    entry.update(over)
    return entry


def _doc(*entries) -> dict:
    return {"schema": ds.SCHEMA_REGISTRY, "datasets": list(entries)}


def _write_registry(path: Path, *entries) -> Path:
    path.write_text(json.dumps(_doc(*entries)), encoding="utf-8")
    return path


def _no_download(*args, **kwargs):
    raise AssertionError("the network was touched")


class _Endless(io.RawIOBase):
    """A response body that never ends, counting what was asked of it."""

    def __init__(self, headers: dict | None = None, per_read: int | None = None):
        super().__init__()
        self.headers = headers or {}
        self.per_read = per_read
        self.requested = 0

    def read(self, size: int = -1) -> bytes:
        size = 1024 if size is None or size < 0 else size
        if self.per_read is not None:
            size = min(size, self.per_read)
        self.requested += size
        return (b"PK\x03\x04" * (size // 4 + 1))[:size]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def _serve(monkeypatch, response) -> None:
    monkeypatch.setattr(ds.urllib.request, "urlopen", lambda req, timeout=None: response)


# --------------------------------------------------------------------------- #
# C. extraction stays below the dataset folder
# --------------------------------------------------------------------------- #


def _tiny_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as handle:
        handle.writestr("frame.txt", "tiny")
    return path


def _archive_entry(archive: Path, extract_dir: str) -> dict:
    return {
        "id": "audit-archive",
        "filename": archive.name,
        "bytes": archive.stat().st_size,
        "sha256": ds.sha256_file(archive),
        "archive": {"format": "zip", "extract_dir": extract_dir},
    }


@needs_symlinks
def test_extraction_through_a_symlinked_parent_outside_the_folder_is_refused(tmp_path):
    archive = _tiny_zip(tmp_path / "tiny.zip")
    destination = tmp_path / "datasets"
    outside = tmp_path / "elsewhere"
    destination.mkdir()
    outside.mkdir()
    os.symlink(outside, destination / "linked-parent")
    entry = _archive_entry(archive, "linked-parent/data")

    with pytest.raises(ds.DatasetError, match=r"'audit-archive': extract_dir "
                       r"'linked-parent/data' passes through a symlink to .*outside "
                       r"the dataset folder.*nothing was extracted"):
        ds._extract(archive, entry, destination, quiet=True)
    assert list(outside.iterdir()) == []


@needs_symlinks
def test_extraction_through_a_symlink_that_stays_inside_the_folder_works(tmp_path):
    archive = _tiny_zip(tmp_path / "tiny.zip")
    destination = tmp_path / "datasets"
    (destination / "real").mkdir(parents=True)
    os.symlink(destination / "real", destination / "linked")
    entry = _archive_entry(archive, "linked/data")

    ds._extract(archive, entry, destination, quiet=True)
    assert (destination / "real" / "data" / "frame.txt").read_text() == "tiny"


@needs_symlinks
def test_a_dataset_folder_that_is_itself_a_symlink_still_extracts(tmp_path):
    """A data folder on another disk, reached through a symlink, is honest."""
    archive = _tiny_zip(tmp_path / "tiny.zip")
    real = tmp_path / "big-disk" / "mtrack-data"
    real.mkdir(parents=True)
    os.symlink(real, tmp_path / "data")
    entry = _archive_entry(archive, "nested/unpacked")

    ds._extract(archive, entry, tmp_path / "data", quiet=True)
    assert (real / "nested" / "unpacked" / "frame.txt").read_text() == "tiny"


# --------------------------------------------------------------------------- #
# D. a download stops at its size, a ceiling, and a deadline
# --------------------------------------------------------------------------- #


def test_a_download_stops_as_soon_as_it_passes_the_registry_size(tmp_path, monkeypatch):
    body = _Endless()
    _serve(monkeypatch, body)
    out = tmp_path / "a.zip"
    with pytest.raises(ds.VerificationError) as caught:
        ds._download("https://example.invalid/a.zip", out, quiet=True, max_bytes=10)
    assert caught.value.reason == "larger"
    assert "sent more than the 10 bytes the registry records" in str(caught.value)
    assert body.requested <= 11
    assert list(tmp_path.iterdir()) == []


def test_a_declared_length_above_the_registry_size_is_refused_unread(tmp_path, monkeypatch):
    body = _Endless(headers={"Content-Length": "5000000000"})
    _serve(monkeypatch, body)
    with pytest.raises(ds.VerificationError, match=r"declared 5,000,000,000 bytes, more "
                       r"than the 10 bytes the registry records"):
        ds._download("https://example.invalid/a.zip", tmp_path / "a.zip",
                     quiet=True, max_bytes=10)
    assert body.requested == 0
    assert list(tmp_path.iterdir()) == []


def test_a_download_of_exactly_the_registry_size_is_kept(tmp_path, monkeypatch):
    class Exact(io.BytesIO):
        headers = {"Content-Length": "4"}

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    _serve(monkeypatch, Exact(b"PK\x03\x04"))
    out = tmp_path / "a.zip"
    ds._download("https://example.invalid/a.zip", out, quiet=True, max_bytes=4)
    assert out.read_bytes() == b"PK\x03\x04"


def test_a_download_with_no_registry_size_stops_at_the_ceiling(tmp_path, monkeypatch):
    monkeypatch.setenv("MTRACK_MAX_DOWNLOAD_BYTES", "5000")
    body = _Endless()
    _serve(monkeypatch, body)
    with pytest.raises(ds.VerificationError) as caught:
        ds._download("https://example.invalid/a.zip", tmp_path / "a.zip", quiet=True)
    assert caught.value.reason == "ceiling"
    assert "Record the file's size in the entry's 'bytes'" in caught.value.detail
    assert body.requested <= 5001
    assert list(tmp_path.iterdir()) == []


def test_the_default_ceiling_is_four_times_the_largest_committed_download(monkeypatch):
    monkeypatch.delenv("MTRACK_MAX_DOWNLOAD_BYTES", raising=False)
    largest = max(
        entry["bytes"]
        for registry in SHIPPED_REGISTRIES
        for entry in ds.load_registry(registry)
        if entry.get("url") and entry.get("bytes")
    )
    assert largest == 1_051_221_309
    assert ds._download_ceiling()[0] == ds._DEFAULT_DOWNLOAD_CEILING_BYTES >= 4 * largest


def test_a_trickling_download_stops_at_the_deadline(tmp_path, monkeypatch):
    clock = {"now": 0.0}

    def monotonic() -> float:
        clock["now"] += 4000.0  # each chunk arrives 4000 s after the last
        return clock["now"]

    monkeypatch.setattr(ds, "time", SimpleNamespace(monotonic=monotonic, time=time.time))
    _serve(monkeypatch, _Endless(per_read=1))
    # 4 KiB at 128 KiB/s after a 600 s start: a deadline of 600.03 s.
    with pytest.raises(ds.DatasetError, match=r"had not finished after 600 s \(1 of at "
                       r"most 4,096 bytes received\).*Nothing was saved"):
        ds._download("https://example.invalid/a.zip", tmp_path / "a.zip",
                     quiet=True, max_bytes=4096)
    assert list(tmp_path.iterdir()) == []


def test_a_real_http_server_trickling_bytes_meets_the_deadline(tmp_path, monkeypatch):
    """Over a loopback socket: a server that sends one byte every 0.1 s.

    ``read(n)`` on an HTTP response waits for all n bytes, so a deadline
    checked between reads would not fire until the server finished (30 s).
    """
    import http.server
    import threading
    import urllib.request

    class Trickle(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's naming
            self.send_response(200)
            self.send_header("Content-Length", "300")
            self.end_headers()
            try:
                for _ in range(300):
                    self.wfile.write(b"P")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass  # the client gave up, as it should

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(ds.urllib.request, "urlopen",
                        lambda req, timeout=None: opener.open(req, timeout=timeout))
    monkeypatch.setattr(ds, "_DOWNLOAD_START_S", 1.0)
    started = time.monotonic()
    try:
        with pytest.raises(ds.DatasetError, match="had not finished after"):
            ds._download(f"http://127.0.0.1:{server.server_address[1]}/a.zip",
                         tmp_path / "a.zip", quiet=True, max_bytes=300)
    finally:
        server.shutdown()
        server.server_close()
    assert time.monotonic() - started < 20
    assert list(tmp_path.iterdir()) == []


def test_fetch_passes_the_registry_size_to_the_download(tmp_path, monkeypatch):
    registry = _write_registry(tmp_path / "reg.json", _entry(bytes=4))
    seen = {}

    def download(url, out, quiet=False, max_bytes=None):
        seen["max_bytes"] = max_bytes
        out.write_bytes(b"PK\x03\x04")

    monkeypatch.setattr(ds, "_download", download)
    ds.fetch("u", dest=tmp_path / "cache", registry=registry, quiet=True)
    assert seen == {"max_bytes": 4}


# --------------------------------------------------------------------------- #
# E. a registry filename cannot replace bookkeeping or another download
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "filename", ["registry.json", "MANIFEST.md", "Registry.JSON", "curated", ".gitkeep",
                 ".mtrack-extraction.json"],
)
def test_a_registry_filename_may_not_take_a_bookkeeping_name(filename):
    with pytest.raises(ds.DatasetError, match=rf"'u' would save its download as "
                       rf"'{re.escape(filename)}', a name the dataset folder keeps"):
        ds.validate_registry(_doc(_entry(filename=filename)))


def test_a_forced_fetch_cannot_replace_the_registry_beside_it(tmp_path, monkeypatch):
    """The review's proof: a validated one-entry registry named registry.json."""
    registry = _write_registry(
        tmp_path / "registry.json",
        _entry(filename="registry.json", bytes=None, movie={"kind": "file", "path": "registry.json"}),
    )
    before = registry.read_bytes()
    monkeypatch.setattr(ds, "_download", _no_download)
    with pytest.raises(ds.DatasetError, match="a name the dataset folder keeps"):
        ds.fetch("u", dest=tmp_path, registry=registry, force=True, extract=False, quiet=True)
    assert registry.read_bytes() == before


def test_two_entries_may_not_save_different_downloads_to_one_filename():
    first = _entry(id="first", url="https://example.invalid/one.zip")
    second = _entry(id="second", url="https://example.invalid/two.zip")
    with pytest.raises(ds.DatasetError, match=r"'second' and 'first' both save to "
                       r"'a.zip' but differ in url, bytes or sha256"):
        ds.validate_registry(_doc(first, second))
    shouting = _entry(id="second", url="https://example.invalid/two.zip", filename="A.ZIP",
                      movie={"kind": "file", "path": "A.ZIP"})
    with pytest.raises(ds.DatasetError, match="both save to 'A.ZIP'"):
        ds.validate_registry(_doc(first, shouting))


def test_entries_that_share_one_download_still_validate():
    """Four committed entries unpack the same REAL.zip."""
    digest = "ab" * 32
    first = _entry(id="first", sha256=digest)
    second = _entry(id="second", sha256=digest,
                    archive={"format": "zip", "extract_dir": "elsewhere"})
    assert len(ds.validate_registry(_doc(first, second))) == 2
    real_zip = [e for e in ds.load_registry(SHIPPED_REGISTRIES[0]) if e.get("filename") == "REAL.zip"]
    assert len(real_zip) == 4


# --------------------------------------------------------------------------- #
# F. committed downloads carry a digest
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("registry", SHIPPED_REGISTRIES, ids=["data", "packaged"])
def test_every_downloadable_committed_entry_carries_a_sha256(registry):
    entries = json.loads(registry.read_text(encoding="utf-8"))["datasets"]
    downloadable = [entry for entry in entries if entry.get("url")]
    assert len(downloadable) >= 17
    unpinned = [
        entry["id"] for entry in downloadable
        if not (isinstance(entry.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]))
    ]
    assert unpinned == [], f"downloadable entries without a sha256: {unpinned}"


def test_the_shipped_registry_refuses_a_verified_download_without_a_digest():
    with pytest.raises(ds.DatasetError, match=r"'u' is a verified download in the "
                       r"registry mtrack ships, but it has no sha256"):
        ds.validate_registry(_doc(_entry()), committed=True)
    with pytest.raises(ds.DatasetError, match="'u' is a benchmark download"):
        ds.validate_registry(_doc(_entry(status="unverified", benchmark=True)), committed=True)
    # A user's own registry may omit it, and an unverified non-benchmark entry
    # in the shipped one may too.
    assert ds.validate_registry(_doc(_entry()))
    assert ds.validate_registry(_doc(_entry(status="unverified")), committed=True)


def test_load_registry_applies_the_digest_rule_to_the_shipped_file_only(tmp_path, monkeypatch):
    shipped = _write_registry(tmp_path / "shipped.json", _entry())
    users = _write_registry(tmp_path / "mine.json", _entry())
    monkeypatch.setattr(ds, "_shipped_registry_paths", lambda: [shipped])
    with pytest.raises(ds.DatasetError, match="has no sha256"):
        ds.load_registry(shipped)
    assert ds.load_registry(users)[0]["id"] == "u"


def _stripped_shipped_entry() -> dict:
    entry = copy.deepcopy(ds.get_dataset(
        "zenodo-15640817-filament-dataset", registry=SHIPPED_REGISTRIES[0]
    ))
    entry["sha256"] = None
    return entry


def test_verify_file_refuses_a_shipped_entry_whose_digest_was_removed(tmp_path):
    entry = _stripped_shipped_entry()
    substitute = tmp_path / entry["filename"]
    with open(substitute, "wb") as handle:
        handle.write(b"PK\x03\x04")
        handle.truncate(entry["bytes"])
    with pytest.raises(ds.VerificationError, match="this copy of its entry carries no "
                       "sha256") as caught:
        ds.verify_file(substitute, entry)
    assert caught.value.reason == "unpinned"
    # The availability check skips hashing on purpose, so it skips this too.
    ds.verify_file(substitute, entry, check_hash=False)


def test_fetch_refuses_a_stripped_shipped_entry_before_any_download(tmp_path, monkeypatch):
    registry = _write_registry(tmp_path / "mine.json", _stripped_shipped_entry())
    monkeypatch.setattr(ds, "_download", _no_download)
    with pytest.raises(ds.VerificationError, match="restore the sha256 in your registry"):
        ds.fetch("zenodo-15640817-filament-dataset", dest=tmp_path / "cache",
                 registry=registry, quiet=True)


def test_a_users_own_entry_without_a_digest_is_fetched_and_called_unverified(
    tmp_path, monkeypatch, capsys
):
    registry = _write_registry(tmp_path / "mine.json", _entry())
    monkeypatch.setattr(
        ds, "_download",
        lambda url, out, quiet=False, max_bytes=None: out.write_bytes(b"PK\x03\x04"),
    )
    cache = tmp_path / "cache"
    ds.fetch("u", dest=cache, registry=registry)
    ds.fetch("u", dest=cache, registry=registry)
    printed = capsys.readouterr().out.splitlines()
    assert printed[0].startswith("  fetched a.zip  4 bytes  UNVERIFIED: the registry "
                                 "records no sha256")
    assert printed[1].startswith("  have    a.zip  4 bytes  CC0  UNVERIFIED")


def test_a_pinned_entry_prints_no_unverified_note(tmp_path, monkeypatch, capsys):
    import hashlib

    digest = hashlib.sha256(b"PK\x03\x04").hexdigest()
    registry = _write_registry(tmp_path / "mine.json", _entry(sha256=digest))
    monkeypatch.setattr(
        ds, "_download",
        lambda url, out, quiet=False, max_bytes=None: out.write_bytes(b"PK\x03\x04"),
    )
    ds.fetch("u", dest=tmp_path / "cache", registry=registry)
    assert capsys.readouterr().out == "  fetched a.zip  4 bytes\n"

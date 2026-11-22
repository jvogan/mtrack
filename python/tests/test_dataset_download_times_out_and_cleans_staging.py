"""A stalled dataset download times out. A killed fetch's staging file is cleaned up.
Exercise both with the real fetch code in a child process and a stand-in for
``urlopen``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mtrack import datasets as ds

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="SIGKILL and flock are POSIX"
)

GOOD = b"PK\x03\x04"


class _StallingResponse(io.BytesIO):
    """Sends some bytes, then raises the timeout a stalled socket raises."""

    headers = {"Content-Length": "100"}

    def __init__(self) -> None:
        super().__init__(b"x" * 10)
        self._sent = False

    def read(self, size: int = -1) -> bytes:
        if not self._sent:
            self._sent = True
            return super().read(size)
        raise TimeoutError("timed out")

    def __enter__(self) -> "_StallingResponse":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def test_download_passes_a_timeout_and_reports_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=None):
        seen["timeout"] = timeout
        return _StallingResponse()

    monkeypatch.setattr(ds.urllib.request, "urlopen", fake_urlopen)
    out = tmp_path / "movie.tif"
    with pytest.raises(ds.DatasetError, match=r"the server sent nothing for 60 s"):
        ds._download("https://example.invalid/movie.tif", out, quiet=True)
    assert seen["timeout"] == ds._NETWORK_TIMEOUT_S
    assert 0 < ds._NETWORK_TIMEOUT_S <= 120
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


def _entry(sha256: str | None = None) -> dict:
    return {
        "id": "u", "name": "unit test", "url": "https://example.invalid/a.zip",
        "filename": "a.zip", "bytes": 4, "sha256": sha256, "licence": "CC0",
        "licence_tier": "permissive", "licence_source": "test", "status": "verified",
        "verified_on": "2026-07-24", "movie": {"kind": "file", "path": "a.zip"},
        "ground_truth": None, "ground_truth_path": None,
        "calibration": {"pixel_size_um": None, "frame_interval_s": None,
                        "source": "none-in-file", "note": None},
        "tags": [], "benchmark": False,
    }


def _registry(tmp_path: Path, entry: dict) -> Path:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema": ds.SCHEMA_REGISTRY, "datasets": [entry]}))
    return registry


class _Response(io.BytesIO):
    def __init__(self, body: bytes, declared: int | None) -> None:
        super().__init__(body)
        self.headers = {} if declared is None else {"Content-Length": str(declared)}

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _serve(monkeypatch: pytest.MonkeyPatch, body: bytes, declared: int | None) -> None:
    monkeypatch.setattr(
        ds.urllib.request, "urlopen",
        lambda req, timeout=None: _Response(body, declared),
    )


# The child runs a real fetch with urlopen replaced. In phase "download" the
# server sends two bytes and then stops sending; in phase "verify" the download
# completes and verification blocks. Either way the child writes the marker
# and waits to be killed.
_CHILD = r"""
import io, sys, time
from pathlib import Path
from mtrack import datasets as ds

phase, dest, registry, marker = sys.argv[1:5]

class Response(io.BytesIO):
    headers = {"Content-Length": "4"}
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        self.close()
    def read(self, size=-1):
        got = super().read(size)
        if not got and phase == "download":
            Path(marker).write_text("ready")
            time.sleep(600)
        return got

body = b"PK" if phase == "download" else b"PK\x03\x04"
ds.urllib.request.urlopen = lambda req, timeout=None: Response(body)
def blocking_verify(path, entry, **kw):
    Path(marker).write_text("ready")
    time.sleep(600)
ds.verify_file = blocking_verify
ds.fetch("u", dest=dest, registry=registry, quiet=True, extract=False)
"""


def _start_fetch(tmp_path: Path, phase: str) -> tuple[subprocess.Popen, Path]:
    dest = tmp_path / "cache"
    dest.mkdir()
    registry = _registry(tmp_path, _entry())
    marker = tmp_path / "marker"
    src = str(Path(ds.__file__).resolve().parents[1])
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (src, env.get("PYTHONPATH")) if p
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD, phase, str(dest), str(registry), str(marker)],
        env=env,
    )
    deadline = time.monotonic() + 120
    while not marker.exists():
        if proc.poll() is not None:
            pytest.fail(f"the child fetch exited with {proc.returncode}")
        if time.monotonic() > deadline:
            proc.kill()
            proc.wait()
            pytest.fail("the child fetch never reached its blocking point")
        time.sleep(0.05)
    return proc, dest


def _kill(proc: subprocess.Popen) -> None:
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=30)


def _staging(dest: Path) -> list[Path]:
    return sorted(p for p in dest.iterdir() if p.name.startswith("."))


def _age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


# The staging name each phase leaves: `_download` adds its own "." prefix to
# the ".verify" candidate's name, so the .part name starts with two dots.
_SHAPES = {
    "download": lambda n: n.startswith("..a.zip.")
    and ".verify." in n
    and n.endswith(".part"),
    "verify": lambda n: n.startswith(".a.zip.") and n.endswith(".verify"),
}


@pytest.mark.parametrize("phase", ["download", "verify"])
def test_the_next_fetch_removes_what_a_killed_fetch_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    proc, dest = _start_fetch(tmp_path, phase)
    _kill(proc)
    left = _staging(dest)
    assert len(left) == 1 and _SHAPES[phase](left[0].name), left
    leftover = left[0]

    # Young and unlocked: it could be a fetch that has not locked it yet.
    assert ds._remove_stale_staging(dest / "a.zip") == []
    assert leftover.exists()

    _age(leftover, ds._STALE_STAGING_S + 60)
    _serve(monkeypatch, GOOD, len(GOOD))
    path = ds.fetch("u", dest=dest, registry=tmp_path / "registry.json",
                    quiet=True, extract=False)
    assert path.read_bytes() == GOOD
    assert not leftover.exists()
    assert sorted(p.name for p in dest.iterdir()) == ["a.zip"]


@pytest.mark.parametrize("phase", ["download", "verify"])
def test_a_live_fetchs_staging_is_kept_however_old(
    tmp_path: Path, phase: str
) -> None:
    """A slow server can leave a live .part file unwritten for minutes, so age
    alone cannot tell it from a killed fetch's. The live fetch's lock can."""
    proc, dest = _start_fetch(tmp_path, phase)
    try:
        live = _staging(dest)
        assert len(live) == 1 and _SHAPES[phase](live[0].name), live
        _age(live[0], ds._STALE_STAGING_S + 60)
        assert ds._remove_stale_staging(dest / "a.zip") == []
        assert live[0].exists()
    finally:
        _kill(proc)
    assert ds._remove_stale_staging(dest / "a.zip") == [live[0]]
    assert not live[0].exists()


def test_a_fresh_download_is_checked_for_its_format_without_a_checksum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A download is verified under its staging name, whose suffix is
    ``.verify``. The format check must read the registry's filename, or a body
    of the right size that is not a zip is installed when the entry has no
    sha256."""
    registry = _registry(tmp_path, _entry(sha256=None))
    dest = tmp_path / "cache"
    dest.mkdir()
    _serve(monkeypatch, b"abcd", 4)
    with pytest.raises(ds.VerificationError, match=r"\.zip magic number"):
        ds.fetch("u", dest=dest, registry=registry, quiet=True, extract=False)
    assert list(dest.iterdir()) == []


def test_another_datasets_staging_is_not_matched(tmp_path: Path) -> None:
    out = tmp_path / "a.zip"
    other = tmp_path / ".a.zip.gz.abcd1234.verify"  # a fetch of a.zip.gz
    other.write_bytes(b"partial")
    _age(other, ds._STALE_STAGING_S + 60)
    assert ds._remove_stale_staging(out) == []
    assert other.exists()


_RETRY = "Run the fetch again."
_SHORT_AGAIN = "if the new download is short by the same amount"
_SAME_BYTES = "Fetching again downloads the same bytes"


@pytest.mark.parametrize(
    ("body", "declared", "present", "absent"),
    [
        pytest.param(
            b"PK", 4,
            ["The transfer ended at 2 of the 4 bytes the server declared.", _RETRY],
            [_SHORT_AGAIN, _SAME_BYTES],
            id="transfer-ended",
        ),
        pytest.param(
            b"PK", None,
            ["The download is 2 bytes; the registry records 4.", _SHORT_AGAIN],
            [_SAME_BYTES, "transfer ended"],
            id="short-of-registry",
        ),
        pytest.param(
            b"PK\x03\x04\x05\x06", None,
            # The transfer stops at the fifth byte, before verification.
            ["The server sent more than the 4 bytes the registry records, so "
             "the download was stopped.", _SAME_BYTES],
            [_RETRY, "Run the fetch again", _SHORT_AGAIN],
            id="larger-than-registry",
        ),
        pytest.param(
            b"PK\x05\x06", None,
            ["The download's sha256 is ", _SAME_BYTES],
            [_RETRY, "Run the fetch again", _SHORT_AGAIN],
            id="sha256-mismatch",
        ),
        pytest.param(
            b"abcd", None,
            ["The download does not start with a .zip magic number", _SAME_BYTES],
            [_RETRY, "Run the fetch again", _SHORT_AGAIN, "The download's sha256 is "],
            id="right-size-wrong-format",
        ),
    ],
)
def test_a_failed_download_gives_its_own_cause_and_remedy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    declared: int | None,
    present: list[str],
    absent: list[str],
) -> None:
    """The message named the deleted ``.verify`` file, told the reader to
    retry when a retry fetches the same wrong bytes, and after naming the cache
    said "Do not use this file" of a cache that had passed verification."""
    entry = _entry(sha256=hashlib.sha256(GOOD).hexdigest())
    registry = _registry(tmp_path, entry)
    cache = tmp_path / "a.zip"
    cache.write_bytes(GOOD)
    _serve(monkeypatch, body, declared)

    with pytest.raises(ds.VerificationError) as caught:
        ds.fetch("u", dest=tmp_path, registry=registry, quiet=True,
                 extract=False, force=True)
    message = str(caught.value)

    assert message.startswith(
        "The new download of a.zip failed verification and was removed; "
        "the cache is unchanged. "
    )
    for text in present:
        assert text in message
    for text in absent:
        assert text not in message
    for text in (".verify", "a.zip:", "Do not use this file", "trusting it",
                 "Delete it and refetch"):
        assert text not in message
    ds.verify_file(cache, entry)
    assert cache.read_bytes() == GOOD
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.zip", "registry.json"]

"""A registry entry cannot lift the download ceiling or replace someone's file.

Three rules, each tested without network access through a fake ``urlopen``:

- Every download stops at ``MTRACK_MAX_DOWNLOAD_BYTES`` (4 GiB by default),
  whatever ``bytes`` the entry declares; an entry declaring more is refused
  before the request is made, and the transfer deadline follows the ceiling.
- An ``https`` download that a redirect took to another scheme is stopped
  before its body is read, and the fetch line names a redirected source.
- A file already at the entry's path that fails verification is left as it is
  unless ``force=True`` (``--force`` on the command line).
"""

from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace
import time

import pytest

from mtrack import datasets as ds

ENV = "MTRACK_MAX_DOWNLOAD_BYTES"
TIFF = b"II*\x00"


class _Response(io.RawIOBase):
    """A response body that counts what was read, with an optional final URL."""

    def __init__(self, body: bytes = b"", *, url: str | None = None, per_read: int | None = None):
        super().__init__()
        self._body = io.BytesIO(body)
        self.headers: dict[str, str] = {}
        self.per_read = per_read
        self.requested = 0
        if url is not None:
            self.url = url

    def read(self, size: int = -1) -> bytes:
        if self.per_read is not None:
            size = self.per_read
            self.requested += size
            return b"P" * size
        self.requested += max(size, 0)
        return self._body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def _serve(monkeypatch: pytest.MonkeyPatch, response: _Response) -> None:
    monkeypatch.setattr(ds.urllib.request, "urlopen", lambda req, timeout=None: response)


def _no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("the request was made")

    monkeypatch.setattr(ds.urllib.request, "urlopen", refuse)


# --------------------------------------------------------------------------- #
# the ceiling binds every entry
# --------------------------------------------------------------------------- #


def test_a_declared_size_above_the_ceiling_is_refused_before_the_request(tmp_path, monkeypatch):
    """bytes=100 does not lift a 10-byte ceiling."""
    monkeypatch.setenv(ENV, "10")
    _no_request(monkeypatch)
    with pytest.raises(ds.DatasetError) as caught:
        ds._download("https://example.invalid/twenty.bin", tmp_path / "twenty.bin",
                     quiet=True, max_bytes=100)
    message = str(caught.value)
    assert "declares 100 bytes, more than the 10-byte download ceiling (set by " \
           "MTRACK_MAX_DOWNLOAD_BYTES), so nothing was downloaded" in message
    assert "set MTRACK_MAX_DOWNLOAD_BYTES to at least 100" in message
    assert list(tmp_path.iterdir()) == []


def test_the_default_ceiling_is_named_when_it_refuses(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    _no_request(monkeypatch)
    big = ds._DEFAULT_DOWNLOAD_CEILING_BYTES + 1
    with pytest.raises(ds.DatasetError, match=r"\(the default; MTRACK_MAX_DOWNLOAD_BYTES "
                       r"changes it\)"):
        ds._download("https://example.invalid/big.stk", tmp_path / "big.stk",
                     quiet=True, max_bytes=big)


def test_raising_the_ceiling_admits_the_declared_size(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, "100")
    _serve(monkeypatch, _Response(b"x" * 20))
    out = tmp_path / "twenty.bin"
    ds._download("https://example.invalid/twenty.bin", out, quiet=True, max_bytes=100)
    assert out.read_bytes() == b"x" * 20


def test_the_transfer_deadline_follows_the_ceiling(tmp_path, monkeypatch):
    clock = {"now": 0.0}

    def monotonic() -> float:
        clock["now"] += 4000.0  # each chunk arrives 4000 s after the last
        return clock["now"]

    monkeypatch.setattr(ds, "time", SimpleNamespace(monotonic=monotonic, time=time.time))
    monkeypatch.setenv(ENV, "4096")
    _serve(monkeypatch, _Response(per_read=1))
    # An unsized entry under a 4 KiB ceiling: 600 s plus 4 KiB at 128 KiB/s.
    with pytest.raises(ds.DatasetError, match=r"had not finished after 600 s \(1 of at "
                       r"most 4,096 bytes received\)"):
        ds._download("https://example.invalid/a.bin", tmp_path / "a.bin", quiet=True)


@pytest.mark.parametrize("value", ["0", "4G", "1e9", "-1"])
def test_the_ceiling_variable_must_be_a_positive_whole_number(tmp_path, monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    _no_request(monkeypatch)
    with pytest.raises(ds.DatasetError, match="MTRACK_MAX_DOWNLOAD_BYTES must be a positive "
                       "whole number of bytes"):
        ds._download("https://example.invalid/a.bin", tmp_path / "a.bin", quiet=True, max_bytes=4)


# --------------------------------------------------------------------------- #
# redirects
# --------------------------------------------------------------------------- #


def test_an_https_download_redirected_to_http_is_stopped_unread(tmp_path, monkeypatch):
    body = _Response(TIFF, url="http://mirror.invalid/a.tif?token=LOCALSECRET42")
    _serve(monkeypatch, body)
    with pytest.raises(ds.DatasetError) as caught:
        ds._download("https://example.invalid/a.tif", tmp_path / "a.tif", quiet=True, max_bytes=4)
    message = str(caught.value)
    assert "a redirect took this https download to http://mirror.invalid/a.tif, which is " \
           "not https, so it stopped before any bytes were saved" in message
    assert "LOCALSECRET42" not in message
    assert body.requested == 0
    assert list(tmp_path.iterdir()) == []


def _entry(payload: bytes, **fields) -> dict:
    entry = {
        "id": "custom",
        "filename": "valuable.tif",
        "url": "https://example.invalid/valuable.tif",
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "licence_tier": "permissive",
        "licence": "CC0-1.0",
    }
    entry.update(fields)
    return entry


def test_the_fetch_line_names_the_redirected_source_without_its_query(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(ds, "get_dataset", lambda *_a, **_k: _entry(TIFF))
    _serve(monkeypatch, _Response(TIFF, url="https://mirror.invalid/v/a.tif?X-Sig=LOCALSECRET42"))
    ds.fetch("custom", dest=tmp_path, extract=False)
    printed = capsys.readouterr().out
    assert "  fetched valuable.tif  4 bytes  via https://mirror.invalid/v/a.tif\n" == printed


def test_an_unredirected_fetch_line_is_unchanged(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ds, "get_dataset", lambda *_a, **_k: _entry(TIFF))
    _serve(monkeypatch, _Response(TIFF, url="https://example.invalid/valuable.tif"))
    ds.fetch("custom", dest=tmp_path, extract=False)
    assert capsys.readouterr().out == "  fetched valuable.tif  4 bytes\n"


# --------------------------------------------------------------------------- #
# an existing file is not replaced without force
# --------------------------------------------------------------------------- #


def test_a_custom_entry_does_not_replace_an_unrelated_file(tmp_path, monkeypatch):
    """An existing valuable.tif is not overwritten."""
    owner = b"LOCALSECRET42 owner data that is not a dataset download"
    existing = tmp_path / "valuable.tif"
    existing.write_bytes(owner)
    monkeypatch.setattr(ds, "get_dataset", lambda *_a, **_k: _entry(TIFF))
    calls = []
    monkeypatch.setattr(ds, "_download", lambda _url, out, **_k: calls.append(out) or out.write_bytes(TIFF))

    with pytest.raises(ds.VerificationError) as caught:
        ds.fetch("custom", dest=tmp_path, extract=False, quiet=True)
    message = str(caught.value)
    assert caught.value.reason == "existing"
    assert f"{existing} does not match the registry entry 'custom'" in message
    assert "mtrack left it as it is. Move it away and fetch again" in message
    # The file may be the owner's own data: describe it, never quote it.
    assert "LOCALSEC" not in message
    assert calls == [] and existing.read_bytes() == owner

    assert ds.fetch("custom", dest=tmp_path, extract=False, quiet=True, force=True) == existing
    assert len(calls) == 1 and existing.read_bytes() == TIFF


def test_the_command_line_fetch_has_a_force_flag(monkeypatch):
    seen = {}

    def fetch(dataset_id, allow_noncommercial=False, **kwargs):
        seen[dataset_id] = kwargs.get("force")
        return None

    dataset_id = next(e["id"] for e in ds.list_datasets(tier="permissive") if e.get("url"))
    monkeypatch.setattr(ds, "fetch", fetch)
    assert ds.main(["fetch", "--force", dataset_id]) == 0
    assert seen == {dataset_id: True}
    assert ds.main(["fetch", dataset_id]) == 0
    assert seen == {dataset_id: False}

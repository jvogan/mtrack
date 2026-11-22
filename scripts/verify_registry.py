#!/usr/bin/env python
"""Verify that every promised dataset URL still serves the registered file.

This is deliberately a prefix-only gate, not a downloader.  It asks each
unique URL for metadata and the first few bytes, then checks HTTP reachability,
the advertised total size, and the magic number implied by ``filename``.

Run:
    PYTHONPATH=python/src .venv/bin/python scripts/verify_registry.py

Exit code is non-zero when any registry entry marked ``verified`` is no longer
reachable or no longer looks like the registered artefact.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

USER_AGENT = "mtrack-registry-verifier/0.1"
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_WORKERS = 6
PREFIX_BYTES = 16

# Keep this small and format-level: it is only meant to distinguish an
# artefact from the HTML error documents that some archive hosts return with
# HTTP 200.  TIFF covers both classic TIFF and BigTIFF byte orders.
MAGIC: dict[str, tuple[bytes, ...]] = {
    ".tif": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".tiff": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".stk": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),
    ".zip": (b"PK\x03\x04", b"PK\x05\x06"),
    ".npy": (b"\x93NUMPY",),
}

MAGIC_NAMES = {
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".stk": "TIFF",
    ".zip": "ZIP",
    ".npy": "NumPy",
}

CONTENT_RANGE_RE = re.compile(r"^bytes\s+\d+-\d+/(\d+|\*)$", re.IGNORECASE)
RANGE_RETRY_STATUSES = {400, 403, 405, 416, 501}


@dataclass
class Observation:
    """What one bounded network probe learned about a URL."""

    seconds: float = 0.0
    head_status: int | None = None
    head_length: int | None = None
    get_status: int | None = None
    get_length: int | None = None
    range_total: int | None = None
    prefix: bytes = b""
    get_kind: str = "range GET"
    head_error: str | None = None
    error: str | None = None


@dataclass
class Stage:
    """One registry row: PASS, FAIL, or SKIP plus a concise reason."""

    name: str
    status: str = "SKIP"
    detail: str = ""
    seconds: float = 0.0


def _content_length(headers: Any) -> int | None:
    raw = headers.get("Content-Length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _content_range_total(headers: Any) -> int | None:
    raw = headers.get("Content-Range")
    if raw is None:
        return None
    match = CONTENT_RANGE_RE.match(raw.strip())
    if match is None or match.group(1) == "*":
        return None
    return int(match.group(1))


def _http_error(exc: urllib.error.HTTPError) -> str:
    reason = f" {exc.reason}" if exc.reason else ""
    return f"HTTP {exc.code}{reason}"


def _open(
    url: str,
    *,
    method: str,
    timeout: float,
    use_range: bool = False,
) -> tuple[int, Any, bytes]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "identity",
    }
    if use_range:
        headers["Range"] = f"bytes=0-{PREFIX_BYTES - 1}"
    request = urllib.request.Request(url, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        status = response.getcode()
        prefix = response.read(PREFIX_BYTES) if method == "GET" else b""
        return status, response.headers, prefix


def _probe_url(url: str, timeout: float) -> Observation:
    """Probe one URL without ever consuming more than ``PREFIX_BYTES``."""
    observed = Observation()
    started = time.perf_counter()

    try:
        try:
            status, headers, _ = _open(url, method="HEAD", timeout=timeout)
            observed.head_status = status
            observed.head_length = _content_length(headers)
        except urllib.error.HTTPError as exc:
            observed.head_error = _http_error(exc)
            exc.close()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            observed.head_error = str(reason)

        try:
            status, headers, prefix = _open(
                url, method="GET", timeout=timeout, use_range=True
            )
            observed.get_status = status
            observed.get_length = _content_length(headers)
            observed.range_total = _content_range_total(headers)
            observed.prefix = prefix
        except urllib.error.HTTPError as exc:
            range_error = _http_error(exc)
            retry_plain = exc.code in RANGE_RETRY_STATUSES
            exc.close()
            if not retry_plain:
                observed.error = f"range GET -> {range_error}"
            else:
                # A few object stores reject the Range header even though an
                # ordinary GET works.  Reading only PREFIX_BYTES and closing
                # the response keeps this bounded too.
                observed.get_kind = "prefix GET"
                try:
                    status, headers, prefix = _open(
                        url, method="GET", timeout=timeout
                    )
                    observed.get_status = status
                    observed.get_length = _content_length(headers)
                    observed.prefix = prefix
                except urllib.error.HTTPError as plain_exc:
                    observed.error = (
                        f"range GET -> {range_error}; "
                        f"prefix GET -> {_http_error(plain_exc)}"
                    )
                    plain_exc.close()
                except (urllib.error.URLError, TimeoutError, OSError) as plain_exc:
                    reason = getattr(plain_exc, "reason", plain_exc)
                    observed.error = (
                        f"range GET -> {range_error}; prefix GET -> {reason}"
                    )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            observed.error = f"range GET -> {reason}"
    except Exception as exc:  # noqa: BLE001 - every URL must become a table row
        observed.error = f"{type(exc).__name__}: {exc}"
    finally:
        observed.seconds = time.perf_counter() - started

    return observed


def _status_text(observed: Observation) -> str:
    parts = []
    if observed.head_status is not None:
        parts.append(f"HEAD {observed.head_status}")
    elif observed.head_error:
        parts.append(f"HEAD {observed.head_error}")
    if observed.get_status is not None:
        parts.append(f"{observed.get_kind} {observed.get_status}")
    return "; ".join(parts)


def _looks_like_html(prefix: bytes) -> bool:
    lowered = prefix.lstrip().lower()
    return lowered.startswith((b"<!doctype html", b"<html", b"<?xml"))


def _assess(entry: dict[str, Any], observed: Observation) -> Stage:
    stage = Stage(entry["id"], seconds=observed.seconds)
    registry_status = entry.get("status")

    if observed.error:
        detail = observed.error
        status_text = _status_text(observed)
        if status_text:
            detail = f"{status_text}; {detail}"
        if registry_status == "verified":
            stage.status = "FAIL"
            stage.detail = detail
        else:
            stage.status = "SKIP"
            stage.detail = (
                f"registry status={registry_status!r}; observed {detail}"
            )
        return stage

    if observed.get_status is None:
        stage.status = "FAIL" if registry_status == "verified" else "SKIP"
        stage.detail = f"{_status_text(observed)}; no GET response".strip("; ")
        return stage

    problems: list[str] = []
    expected_bytes = entry.get("bytes")
    full_lengths: list[tuple[str, int]] = []
    if observed.head_length is not None:
        full_lengths.append(("HEAD Content-Length", observed.head_length))
    if observed.get_status == 206:
        if observed.range_total is not None:
            full_lengths.append(("Content-Range total", observed.range_total))
    elif observed.get_length is not None:
        full_lengths.append(
            (f"{observed.get_kind} Content-Length", observed.get_length)
        )

    if expected_bytes is not None:
        for source, actual in full_lengths:
            if actual != expected_bytes:
                problems.append(
                    f"{source} {actual:,} bytes != registry {expected_bytes:,}"
                )

    filename = entry.get("filename") or ""
    suffix = Path(filename).suffix.lower()
    expected_magic = MAGIC.get(suffix)
    if expected_magic and not observed.prefix.startswith(expected_magic):
        if _looks_like_html(observed.prefix):
            problems.append(
                f"HTML/XML body returned where {MAGIC_NAMES[suffix]} was expected"
            )
        else:
            problems.append(
                f"bad {MAGIC_NAMES[suffix]} magic {observed.prefix[:8]!r}"
            )

    status_text = _status_text(observed)
    if problems:
        stage.status = "FAIL" if registry_status == "verified" else "SKIP"
        prefix = (
            ""
            if registry_status == "verified"
            else f"registry status={registry_status!r}; "
        )
        stage.detail = prefix + status_text + "; " + "; ".join(problems)
        return stage

    stage.status = "PASS" if registry_status == "verified" else "SKIP"
    details = [status_text]
    if expected_bytes is not None and full_lengths:
        details.append(f"{expected_bytes:,} bytes")
    elif expected_bytes is not None:
        details.append("server did not declare total size")
    else:
        details.append("no byte count registered")
    if expected_magic:
        details.append(f"{MAGIC_NAMES[suffix]} magic")
    else:
        details.append(f"no magic rule for {suffix or 'no extension'}")
    if registry_status != "verified":
        details.insert(0, f"registry status={registry_status!r}")
    stage.detail = "; ".join(details)
    return stage


def _skip_entry(entry: dict[str, Any]) -> Stage:
    status = entry.get("status")
    kind = (entry.get("movie") or {}).get("kind")
    notes = str(entry.get("notes") or "")
    reason = f"no URL; registry status={status!r}"
    if entry["id"] == "isbi-ptc-original-host":
        reason += "; original host is recorded dead and may require interaction"
    elif kind == "unresolved":
        reason += "; movie is unresolved"
    if "DEAD" in notes.upper() and "dead" not in reason.lower():
        reason += "; recorded dead"
    return Stage(entry["id"], status="SKIP", detail=reason)


def _report(stages: list[Stage]) -> bool:
    width = max((len(stage.name) for stage in stages), default=10) + 2
    print("\n" + "=" * (width + 70))
    print("mtrack dataset registry link verification")
    print("=" * (width + 70))
    ok = True
    for stage in stages:
        if stage.status == "FAIL":
            ok = False
        print(
            f"  {stage.status:<4}  {stage.name:<{width}} "
            f"{stage.seconds:6.2f}s  {stage.detail}"
        )
    print("=" * (width + 70))
    passed = sum(stage.status == "PASS" for stage in stages)
    failed = sum(stage.status == "FAIL" for stage in stages)
    skipped = sum(stage.status == "SKIP" for stage in stages)
    print(f"{passed} passed / {failed} failed / {skipped} skipped")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help=f"per-request timeout in seconds (default: {DEFAULT_TIMEOUT_S:g})",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"maximum concurrent URL probes (default: {DEFAULT_WORKERS})",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.workers <= 0:
        parser.error("--workers must be positive")

    from mtrack.datasets import load_registry

    entries = load_registry()
    urls = list(dict.fromkeys(entry["url"] for entry in entries if entry.get("url")))

    observations: dict[str, Observation] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {
            pool.submit(_probe_url, url, args.timeout): url
            for url in urls
        }
        for future in concurrent.futures.as_completed(pending):
            url = pending[future]
            try:
                observations[url] = future.result()
            except Exception as exc:  # noqa: BLE001 - keep the report complete
                observations[url] = Observation(
                    error=f"{type(exc).__name__}: {exc}"
                )

    stages = []
    for entry in entries:
        url = entry.get("url")
        if url:
            stages.append(_assess(entry, observations[url]))
        else:
            stages.append(_skip_entry(entry))

    return 0 if _report(stages) else 1


if __name__ == "__main__":
    raise SystemExit(main())

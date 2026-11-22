"""mtrack's JSON readers admit mtrack's own large results, and say how to go further.

A fixed cap of 3,000,000 JSON values refused a result of about 300,000
detections, which ``write_result`` had just written, and raising
``MTRACK_MAX_INPUT_BYTES`` only moved the refusal to that cap. A result for
2,000 frames with 150 comets each measured 105 MB and 5.1 million values.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import warnings

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_io import _example_result  # noqa: E402 - shared fixture, same directory

from mtrack import io as mtrack_io  # noqa: E402


def test_the_defaults_admit_a_2000_frame_150_comet_result() -> None:
    # Measured on a written result: 105,339,721 bytes, 5,147,423 values.
    assert mtrack_io._json_byte_limit() >= 2 * 105_339_721
    assert mtrack_io._json_value_limit() >= 4 * 5_147_423


def test_a_document_of_more_than_3_million_values_loads(tmp_path: Path) -> None:
    path = tmp_path / "values.json"
    path.write_bytes(b"[" + b"0," * 3_099_999 + b"0]")
    assert len(mtrack_io._load_json_file(path, label="test")) == 3_100_000


def test_the_value_limit_is_overridable_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mtrack_io.write_result(_example_result(), tmp_path / "result.json")
    values = mtrack_io._count_json_values(json.loads(path.read_bytes()))
    monkeypatch.setenv("MTRACK_MAX_JSON_VALUES", str(values - 1))
    with pytest.raises(ValueError) as refused:
        mtrack_io.read_result(path)
    message = str(refused.value)
    assert f"more than {values - 1:,} values" in message
    assert f"raise MTRACK_MAX_JSON_VALUES (for example to {2 * (values - 1)})" in message
    monkeypatch.setenv("MTRACK_MAX_JSON_VALUES", str(values))
    assert mtrack_io.read_result(path).n_tracks > 0


def test_the_byte_limit_reads_the_connector_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = mtrack_io.write_result(_example_result(), tmp_path / "result.json")
    size = path.stat().st_size
    monkeypatch.setenv("MTRACK_MAX_INPUT_BYTES", str(size - 1))
    with pytest.raises(ValueError) as refused:
        mtrack_io.read_result(path)
    message = str(refused.value)
    assert f"exceeds the {size - 1:,}-byte input limit: result.json is a {size:,}-byte file" in message
    assert "raise MTRACK_MAX_INPUT_BYTES to at least its size" in message
    monkeypatch.setenv("MTRACK_MAX_INPUT_BYTES", str(size))
    assert mtrack_io.read_result(path).n_tracks > 0


@pytest.mark.parametrize("name", ["MTRACK_MAX_JSON_VALUES", "MTRACK_MAX_INPUT_BYTES"])
@pytest.mark.parametrize("value", ["0", "-5", "3e6", "lots"])
def test_a_malformed_override_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    path = tmp_path / "doc.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=f"{name} must be a positive whole number"):
        mtrack_io._load_json_file(path, label="test")


def test_write_result_warns_when_its_readers_would_refuse_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _example_result()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        path = mtrack_io.write_result(result, tmp_path / "quiet.json")
    values = mtrack_io._count_json_values(json.loads(path.read_bytes()))
    size = path.stat().st_size

    monkeypatch.setattr(mtrack_io, "_MAX_JSON_NODES", 100)
    monkeypatch.setattr(mtrack_io, "_MAX_JSON_BYTES", 1_000)
    with pytest.warns(UserWarning) as caught:
        path = mtrack_io.write_result(result, tmp_path / "large.json")
    message = str(caught[0].message)
    assert message.startswith("large.json holds ")
    assert f"set MTRACK_MAX_INPUT_BYTES={size}" in message
    assert f"set MTRACK_MAX_JSON_VALUES={values}" in message
    assert "--no-detections" in message
    with pytest.raises(ValueError, match="input limit"):
        mtrack_io.read_result(path)
    monkeypatch.setenv("MTRACK_MAX_JSON_VALUES", str(values))
    monkeypatch.setenv("MTRACK_MAX_INPUT_BYTES", str(size))
    assert mtrack_io.read_result(path).n_tracks == result.n_tracks


WHERE = "in the environment that starts mtrack (for the connector, in its registration's env)"
CEILING = (
    "The connector refuses to start with MTRACK_MAX_INPUT_BYTES above 536,870,912 "
    "bytes (512 MiB), so only mtrack run outside the connector can read this file."
)


def test_the_large_result_warning_says_where_to_set_the_limits() -> None:
    """The connector reads both variables and refuses to start above 512 MiB.

    Advice to set MTRACK_MAX_INPUT_BYTES above 512 MiB says the connector
    cannot follow it; below that, it does not mention the ceiling.
    """
    for n_bytes, ceiling in ((300 << 20, False), (600 << 20, True)):
        with pytest.warns(UserWarning) as caught:
            mtrack_io._warn_if_readers_would_refuse({"tracks": []}, n_bytes, "big.json")
        message = str(caught[0].message)
        assert f"set MTRACK_MAX_INPUT_BYTES={n_bytes}" in message
        assert f"unless that variable is set {WHERE}." in message
        assert (CEILING in message) is ceiling


def test_the_value_refusal_says_where_to_set_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "values.json"
    path.write_bytes(b"[" + b"0," * 99 + b"0]")
    monkeypatch.setenv("MTRACK_MAX_JSON_VALUES", "50")
    with pytest.raises(ValueError) as refused:
        mtrack_io._load_json_file(path, label="test")
    assert f"raise MTRACK_MAX_JSON_VALUES (for example to 100) {WHERE}." in str(refused.value)


def _sparse(path: Path, size: int) -> bool:
    with open(path, "wb") as handle:
        handle.write(b"[")
        handle.seek(size - 1)
        handle.write(b"]")
    blocks = getattr(path.stat(), "st_blocks", None)
    return blocks is not None and blocks * 512 < (1 << 20)


def test_the_byte_refusal_says_when_the_connector_cannot_read_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 600 MiB document: raising the variable admits it in Python only."""
    large = tmp_path / "large.json"
    if not _sparse(large, 600 << 20):
        pytest.skip("this file system does not store sparse files")
    monkeypatch.setenv("MTRACK_MAX_INPUT_BYTES", str(1 << 20))
    with pytest.raises(ValueError) as refused:
        mtrack_io._load_json_file(large, label="test")
    message = str(refused.value)
    assert f"large.json is a {600 << 20:,}-byte file" in message
    assert f"raise MTRACK_MAX_INPUT_BYTES to at least its size {WHERE}." in message
    assert message.endswith(CEILING)
    small = tmp_path / "small.json"
    small.write_bytes(b"[" + b"0," * 999 + b"0]")
    monkeypatch.setenv("MTRACK_MAX_INPUT_BYTES", "100")
    with pytest.raises(ValueError) as refused:
        mtrack_io._load_json_file(small, label="test")
    assert str(refused.value).endswith(f"to at least its size {WHERE}.")


# ------------------------------------------------- the structure scan's oracle
#
# The byte loop checks the chunked scan's value count, nesting and first
# exceeded limit. The preflight wrapper also compares the resulting error.

import random  # noqa: E402
import string  # noqa: E402
from typing import Any  # noqa: E402

_json_value_limit = mtrack_io._json_value_limit
_MAX_JSON_DEPTH = mtrack_io._MAX_JSON_DEPTH
_too_many_json_values = mtrack_io._too_many_json_values


def _preflight_json_structure_byte_loop(payload: bytes, label: str) -> None:
    """Count JSON values/depth lexically before allocating the parsed tree.

    Colons name object values; array values are the first non-whitespace token
    and each token after an array comma. Brackets inside strings are skipped,
    including escaped quotes. Malformed syntax is left to ``json.loads``; this
    pass exists only to make the resource bounds effective *before* parsing.
    """
    limit = _json_value_limit()
    nodes = 1
    contexts: list[list[Any]] = []
    in_string = False
    escaped = False
    whitespace = b" \t\r\n"
    for byte in payload:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte in whitespace:
            continue

        if contexts and contexts[-1][0] == ord("[") and contexts[-1][1]:
            if byte not in (ord("]"), ord(",")):
                nodes += 1
                contexts[-1][1] = False
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("["), ord("{")):
            contexts.append([byte, byte == ord("[")])
            if len(contexts) > _MAX_JSON_DEPTH:
                raise ValueError(
                    f"{label} JSON exceeds {_MAX_JSON_DEPTH} levels of nesting"
                )
        elif byte in (ord("]"), ord("}")):
            if contexts:
                contexts.pop()
        elif byte == ord(":"):
            nodes += 1
        elif byte == ord(",") and contexts and contexts[-1][0] == ord("["):
            contexts[-1][1] = True
        if nodes > limit:
            raise _too_many_json_values(label, limit)


def _byte_loop(payload: bytes, limit: int, max_depth: int) -> tuple[Any, int, int]:
    """The loop above, reporting (first limit crossed, values, deepest)."""
    nodes = 1
    contexts: list[list[Any]] = []
    in_string = False
    escaped = False
    deepest = 0
    for byte in payload:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte in b" \t\r\n":
            continue
        if contexts and contexts[-1][0] == ord("[") and contexts[-1][1]:
            if byte not in (ord("]"), ord(",")):
                nodes += 1
                contexts[-1][1] = False
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("["), ord("{")):
            contexts.append([byte, byte == ord("[")])
            deepest = max(deepest, len(contexts))
            if len(contexts) > max_depth:
                return "depth", nodes, deepest
        elif byte in (ord("]"), ord("}")):
            if contexts:
                contexts.pop()
        elif byte == ord(":"):
            nodes += 1
        elif byte == ord(",") and contexts and contexts[-1][0] == ord("["):
            contexts[-1][1] = True
        if nodes > limit:
            return "values", nodes, deepest
    return None, nodes, deepest


#: String pieces that hold every byte the scan treats specially, escaped and not.
_TRICKY = ["", ",", ":", "[", "]", "{", "}", "\\", '"', '\\"', "\\\\", "\n", " ", "\u00e9",
           "\u2028", "[]", "{}", "\\u0022", "\t", "\U0001f600"]
_STYLES = [
    {"separators": (",", ":")},
    {"separators": (", ", ": ")},
    {"indent": 1},
    {"indent": 2},
    {"indent": "\t"},
    {"separators": (" , ", " : ")},
]


def _random_value(r: random.Random, depth: int = 0) -> Any:
    k = r.random()
    if depth > 7 or k < 0.35:
        return r.choice([0, -1.5e300, 3, True, False, None, 1.25, "", [], {},
                         "".join(r.choice(_TRICKY + list(string.ascii_letters))
                                 for _ in range(r.randint(0, 6)))])
    if k < 0.65:
        return [_random_value(r, depth + 1) for _ in range(r.randint(0, 5))]
    return {
        "".join(r.choice(_TRICKY) for _ in range(r.randint(0, 3))) + str(i):
        _random_value(r, depth + 1)
        for i in range(r.randint(0, 5))
    }


def _inputs(count: int) -> list[tuple[str, bytes]]:
    """Documents, cut-off prefixes, and two kinds of bytes that are not JSON."""
    r = random.Random(20261114)
    found = []
    for _ in range(count):
        style = r.choice(_STYLES)
        document = json.dumps(_random_value(r), ensure_ascii=r.random() < 0.5, **style).encode()
        found.append(("document", document))
        found.append(("prefix", document[: r.randint(0, len(document))]))
        found.append(("bytes with backslashes",
                      bytes(r.choice(b'[]{},:"\\ \n\t0a\xc3\xa9') for _ in range(r.randint(0, 60)))))
        found.append(("bytes without backslashes",
                      bytes(r.choice(b'[]{},:" \n\t0a\xc3\xa9') for _ in range(r.randint(0, 60)))))
    found.append(("deep", b"[" * 70 + b"]" * 70))
    found.append(("closes first", b"]]]]" + b"[" * 66 + b"0" + b"]" * 66))
    return found


def test_the_chunked_scan_counts_what_the_byte_loop_counted() -> None:
    """Same values, depth and first limit crossed on 6,002 inputs.

    Each input is also scanned at its own value count less one and its own
    depth less one, so the scan must stop at the token where the loop stopped;
    every tenth input is scanned in 7- and 61-byte chunks, so values and
    strings cross chunk boundaries.
    """
    for index, (kind, payload) in enumerate(_inputs(1500)):
        _, values, deepest = _byte_loop(payload, 10**12, 10**6)
        cases = [(10**12, 10**6), (values - 1, 64), (10**12, max(0, deepest - 1))]
        chunks = [mtrack_io._JSON_SCAN_CHUNK] + ([7, 61] if index % 10 == 0 else [])
        for limit, max_depth in cases:
            expected = _byte_loop(payload, limit, max_depth)
            for chunk in chunks:
                got = mtrack_io._json_structure(payload, limit, max_depth, chunk)
                assert got == expected, (kind, payload[:120], limit, max_depth, chunk)


def test_refusal_at_n_and_n_minus_1_values_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan admits a document at its own value count and refuses it one below."""
    for kind, payload in _inputs(150):
        _, values, _deepest = _byte_loop(payload, 10**12, 10**6)
        for limit in (values, values - 1):
            if limit < 1:
                continue
            monkeypatch.setenv("MTRACK_MAX_JSON_VALUES", str(limit))
            outcomes = []
            for preflight in (_preflight_json_structure_byte_loop, mtrack_io._preflight_json_structure):
                try:
                    preflight(payload, "test")
                    outcomes.append(None)
                except ValueError as exc:
                    outcomes.append(str(exc))
            assert outcomes[0] == outcomes[1], (kind, payload[:120], limit)

"""A repeated JSON key is named only when it is one of mtrack's field names.

Any other key is the file's own content: a tool pointed at the wrong file would
return it to the assistant. Python and the connector read one list,
``python/src/mtrack/_data/document_keys.json``, which ``scripts/document_keys.py``
gathers from the committed examples, the connector fixtures, the shipped
registries and ``docs/CONTRACT.md``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from mtrack import io as mtrack_io

REPO = Path(__file__).resolve().parents[2]
SECRET = "LOCALSECRET42"


def _generator():
    spec = importlib.util.spec_from_file_location(
        "document_keys", REPO / "scripts" / "document_keys.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_the_key_list_holds_only_names_its_sources_document() -> None:
    """Nothing is added by hand: every listed name comes from a source."""
    generator = _generator()
    listed = set(json.loads(generator.OUTPUT.read_text(encoding="utf-8"))["keys"])
    extra = sorted(listed - set(generator.document_keys()))
    assert extra == [], (
        f"listed but documented nowhere: {extra[:20]}; run python scripts/document_keys.py --write"
    )


def test_the_key_list_is_what_the_generator_writes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``scripts/document_keys.py --check``, run by the suite.

    The test above catches a listed name no source documents; this one catches
    the reverse, a name a source gained (a contract field, an example key)
    without ``--write``. Without it the list went stale with every gate green,
    and a repeated-key refusal said "a key" instead of naming the field.
    """
    code = _generator().main(["--check"])
    assert code == 0, capsys.readouterr().err


def _committed_documents() -> list[Path]:
    generator = _generator()
    return generator._example_documents() + [REPO / name for name in generator.REGISTRIES]


def test_every_key_in_the_committed_documents_is_nameable() -> None:
    """The list cannot fall behind mtrack's own documents."""
    documents = _committed_documents()
    assert len(documents) >= 20
    keys: set[str] = set()
    for path in documents:
        _generator()._object_keys(json.loads(path.read_text(encoding="utf-8")), keys)
    unnamed = sorted(keys - mtrack_io._nameable_json_keys())
    assert unnamed == [], (
        f"keys of committed documents a refusal could not name: {unnamed[:20]}; run "
        "python scripts/document_keys.py --write"
    )
    assert SECRET not in mtrack_io._nameable_json_keys()


def _refusal(tmp_path: Path, text: str) -> str:
    path = tmp_path / "doc.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        mtrack_io._load_json_file(path, label="result")
    return str(caught.value)


@pytest.mark.parametrize("key", [SECRET, "apiKey", "password", "x-amz-signature"])
def test_a_repeated_key_outside_the_list_is_not_printed(tmp_path: Path, key: str) -> None:
    message = _refusal(tmp_path, f'{{"schema": "mtrack.result.v1", "{key}": 1, "{key}": 2}}')
    assert "result JSON in doc.json repeats a key in one object" in message
    assert key not in message


@pytest.mark.parametrize("key", ["schema", "reviewer_note", "operations", "frame"])
def test_a_repeated_field_name_is_still_named(tmp_path: Path, key: str) -> None:
    message = _refusal(tmp_path, f'{{"{key}": 1, "{key}": 2}}')
    assert f"repeats the key {key!r} in one object" in message


def test_the_connector_reads_the_same_list() -> None:
    source = (REPO / "connector" / "src" / "json-text.ts").read_text(encoding="utf-8")
    assert "'../../python/src/mtrack/_data/document_keys.json'" in source
    assert "NAMEABLE_KEYS.has(repeat.key)" in source

"""A refusal names a foreign ``schema`` value by kind, never by its content.

The connector returns Python's error output to the assistant, and six Python
readers quoted a foreign file's ``schema`` with ``!r`` and no length limit:
``{"schema": "SECRET_SCHEMA_VALUE_abc123"}`` given as a curation file came
back as ``schema='SECRET_SCHEMA_VALUE_abc123'``. An mtrack schema name, even
one this build does not read, is still named, because it tells the reader
which export they have.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mtrack import curation, datasets, gallery, io, kymograph, regions

SECRET = "SECRET_SCHEMA_VALUE_abc123"
KIND = "a string that is not an mtrack schema name"


@pytest.mark.parametrize(
    "value, described",
    [
        ("mtrack.result.v2", "'mtrack.result.v2'"),
        (SECRET, KIND),
        ("mtrack." + "x" * 200, KIND),
        ("mtrack.result.v1'; drop", KIND),
        (None, "null"),
        (True, "a boolean"),
        (3, "a number"),
        (2.5, "a number"),
        ([SECRET], "a list"),
        ({"a": SECRET}, "an object"),
    ],
)
def test_schema_values_are_described_like_the_connector_does(value, described):
    assert io.describe_schema_value(value) == described
    assert io.describe_document_schema({"schema": value}) == described


def test_a_missing_schema_is_called_missing():
    assert io.describe_document_schema({}) == "missing"
    assert io.describe_document_schema([SECRET]) == "missing"


def _json(tmp_path: Path, name: str, document: object) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _kymograph_document(schema: str) -> dict:
    fields = ("mtrack_version", "generated_at", "kymograph_id", "source", "observation",
              "params", "projection", "rois", "measurements", "summary", "qc")
    return {"schema": schema, **{field: None for field in fields}}


def _readers(tmp_path: Path, schema: str):
    document = {"schema": schema, "auths": {"token": SECRET}}
    return {
        "read_result": lambda: io.read_result(_json(tmp_path, "r.json", document)),
        "validate_curation": lambda: curation.validate_curation({**document, "operations": []}),
        "groundtruth": lambda: curation._validate_groundtruth_document({"schema": schema}),
        "kymograph": lambda: kymograph.validate_document(_kymograph_document(schema)),
        "regions": lambda: regions._read_tracking_result(_json(tmp_path, "t.json", document)),
        "gallery": lambda: gallery.from_file(_json(tmp_path, "g.json", document)),
        "registry": lambda: datasets.validate_registry({"schema": schema, "datasets": []}),
        "dataset groundtruth": lambda: datasets.read_mtrack_groundtruth(
            _json(tmp_path, "gt.json", document)
        ),
    }


@pytest.mark.parametrize("reader", list(_readers(Path("."), SECRET)))
def test_no_python_reader_quotes_a_foreign_schema(tmp_path, reader):
    with pytest.raises((ValueError, datasets.DatasetError)) as refused:
        _readers(tmp_path, SECRET)[reader]()
    message = str(refused.value)
    assert SECRET not in message
    assert KIND in message


@pytest.mark.parametrize("reader", ["read_result", "validate_curation", "kymograph", "gallery"])
def test_an_mtrack_schema_this_build_does_not_read_is_still_named(tmp_path, reader):
    schema = {
        "read_result": "mtrack.result.v9",
        "validate_curation": "mtrack.curation.v9",
        "kymograph": "mtrack.kymograph.v9",
        "gallery": "mtrack.curation.v1",
    }[reader]
    with pytest.raises(ValueError) as refused:
        _readers(tmp_path, schema)[reader]()
    assert f"'{schema}'" in str(refused.value)

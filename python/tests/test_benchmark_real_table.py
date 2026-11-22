"""``examples/benchmark_real.csv`` is computed at the thresholds its documents state."""

from __future__ import annotations

import csv
import json
import re

import pytest

from scripts import benchmark_real as bench

TABLE = bench.REPO_ROOT / "examples" / "benchmark_real.csv"
PREFIX = "zenodo-14043236-"
DOCUMENTS = ("docs/DATA_WORKFLOW.md", "research/BENCHMARK_REAL.md")


def _table_rows() -> list[dict[str, str]]:
    with TABLE.open(encoding="utf-8", newline="") as fh:
        return [row for row in csv.DictReader(fh) if row["status"] == "ok"]


def test_every_row_records_its_table_threshold_as_user_set():
    rows = _table_rows()
    assert {row["dataset"] for row in rows} == set(bench.TABLE_THRESHOLD_SNR)
    for row in rows:
        detect = json.loads(row["params_detect"])
        assert detect["threshold_snr"] == bench.TABLE_THRESHOLD_SNR[row["dataset"]]
        assert detect["threshold_snr_source"] == "user"


@pytest.mark.parametrize("document", DOCUMENTS)
def test_documents_state_each_table_threshold(document):
    text = " ".join((bench.REPO_ROOT / document).read_text(encoding="utf-8").split())
    for dataset, threshold in bench.TABLE_THRESHOLD_SNR.items():
        assert f"{threshold:.1f} for `{dataset.removeprefix(PREFIX)}`" in text


@pytest.mark.parametrize("document", DOCUMENTS)
def test_documented_benchmark_commands_pass_the_table_thresholds(document):
    text = (bench.REPO_ROOT / document).read_text(encoding="utf-8")
    commands = re.findall(
        r"^PYTHONPATH=\S+ \S+ scripts/benchmark_real\.py(?:[^\n]*\\\n)*[^\n]*$",
        text,
        re.M,
    )
    assert commands
    for command in commands:
        assert "--table-thresholds" in command, command


@pytest.mark.parametrize("flag", [True, False])
def test_table_thresholds_reach_each_row(monkeypatch, tmp_path, flag):
    entries = [
        {"id": dataset, "name": dataset, "licence_tier": "permissive", "tags": []}
        for dataset in (*bench.TABLE_THRESHOLD_SNR, "unlisted-dataset")
    ]
    monkeypatch.setattr(bench.datasets, "list_datasets", lambda **_: entries)
    monkeypatch.setattr(bench.datasets, "is_available", lambda _: True)
    passed: dict[str, object] = {}

    def run_one(entry, _radius, track_kwargs, **_):
        passed[entry["id"]] = track_kwargs.get("threshold_snr")
        return {"dataset": entry["id"], "status": "skipped", "note": "not run"}

    monkeypatch.setattr(bench, "run_one", run_one)
    argv = ["--out", str(tmp_path / "rows.csv")]
    assert bench.main(argv + (["--table-thresholds"] if flag else [])) == 0
    expected = dict(bench.TABLE_THRESHOLD_SNR) if flag else {}
    assert passed == {entry["id"]: expected.get(entry["id"]) for entry in entries}

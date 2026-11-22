"""The default-detector evidence: the code that writes it, the files, the docs.

``scripts/detector_evidence.py`` writes two committed snapshots, and
``docs/VALIDATION.md`` quotes both. These tests hold the chain together in the
same way ``test_readme_numbers.py`` does for the README: the docs against the
snapshot, the snapshot against itself, and a small fresh run against the
snapshot, so neither file can drift from what the code computes.
"""

from __future__ import annotations

import csv
import statistics
from pathlib import Path

import pytest

from mtrack import cli
from scripts import detector_evidence as evidence

VALIDATION = evidence.ROOT / "docs" / "VALIDATION.md"
CONFIG_NAMES = [config[0] for config in evidence.CONFIGS]


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _parse(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(text.splitlines()))


def _percent(value: str | float) -> str:
    return f"{float(value):+.1%}".replace("-", "−").replace("%", " %")


def _table(heading: str) -> dict[str, list[str]]:
    """The first Markdown table after ``heading``, keyed by its first cells."""
    section = VALIDATION.read_text(encoding="utf-8").split(heading, 1)[1]
    rows: dict[str, list[str]] = {}
    in_table = False
    for line in section.splitlines():
        if line.startswith("| preset |"):
            in_table = True
            continue
        if in_table and line.startswith("|---"):
            continue
        if in_table and not line.startswith("|"):
            break
        if in_table:
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            rows[" ".join(cells[:2]) if cells[1].isdigit() else cells[0]] = (
                cells[2:] if cells[1].isdigit() else cells[1:]
            )
    return rows


@pytest.fixture(scope="module")
def comparison() -> list[dict[str, str]]:
    return _read(evidence.COMPARISON_PATH)


@pytest.fixture(scope="module")
def growth() -> list[dict[str, str]]:
    return _read(evidence.GROWTH_PATH)


def test_comparison_covers_every_preset_seed_and_configuration(comparison):
    seeds = [row for row in comparison if row["scope"] == "seed"]
    expected = {
        (preset, str(seed), config)
        for preset in evidence.PRESETS
        for seed in evidence.SEEDS
        for config in CONFIG_NAMES
    }
    assert len(seeds) == len(expected)
    assert {(r["preset"], r["seed"], r["config"]) for r in seeds} == expected

    means = [row for row in comparison if row["scope"] == "mean"]
    assert {(r["preset"], r["config"]) for r in means} == {
        (preset, config) for preset in evidence.PRESETS for config in CONFIG_NAMES
    }
    for mean in means:
        members = [
            row
            for row in seeds
            if row["preset"] == mean["preset"] and row["config"] == mean["config"]
        ]
        assert len(members) == len(evidence.SEEDS)
        for key in ("f1", "idf1", "rmse_px", "growth_rate_median_rel_err"):
            assert float(mean[key]) == pytest.approx(
                statistics.fmean(float(row[key]) for row in members), abs=2e-6
            )


def test_default_detector_leads_detection_and_identity_on_every_run(comparison):
    """The claim beside ``mtrack.cli.DEFAULT_METHOD``, checked against the file."""
    assert cli.DEFAULT_METHOD == "dog"
    rows = {
        (r["preset"], r["seed"], r["config"]): r
        for r in comparison
        if r["scope"] == "seed"
    }
    for preset in evidence.PRESETS:
        for seed in evidence.SEEDS:
            default = rows[(preset, str(seed), "dog")]
            assert default["method"] == cli.DEFAULT_METHOD
            for alternative in ("steerable", "steerable_tip"):
                other = rows[(preset, str(seed), alternative)]
                for metric in ("precision", "recall", "f1", "mota", "idf1"):
                    assert float(default[metric]) > float(other[metric]), (
                        preset,
                        seed,
                        alternative,
                        metric,
                    )


def test_validation_detector_table_quotes_the_snapshot(comparison):
    documented = _table("#### Choosing the detector")
    means = {
        (r["preset"], r["config"]): r for r in comparison if r["scope"] == "mean"
    }
    assert set(documented) == set(evidence.PRESETS)
    for preset in evidence.PRESETS:
        dog = means[(preset, "dog")]
        dog_tip = means[(preset, "dog_vs_tip")]
        tip = means[(preset, "steerable_tip")]
        assert documented[preset] == [
            f"{float(dog['f1']):.3f} / {float(dog['idf1']):.3f}",
            f"{float(dog['rmse_px']):.2f} px",
            f"{float(dog_tip['rmse_px']):.2f} px",
            f"{float(tip['f1']):.3f} / {float(tip['idf1']):.3f}",
            f"{float(tip['rmse_px']):.2f} px",
            f"{_percent(dog['growth_rate_median_rel_err'])} / "
            f"{_percent(tip['growth_rate_median_rel_err'])}",
        ], preset


def test_validation_growth_table_quotes_the_snapshot(growth):
    documented = _table("#### Growth rate across seeds and movie lengths")
    means = [row for row in growth if row["scope"] == "mean"]
    assert set(documented) == {f"{r['preset']} {r['n_frames']}" for r in means}
    for mean in means:
        assert documented[f"{mean['preset']} {mean['n_frames']}"] == [
            f"{float(mean['n_tracks_analysed']):.0f}",
            _percent(mean["growth_rate_median_rel_err"]),
            f"{mean['n_runs_low']} of {len(evidence.SEEDS)}",
        ]
    seeds = [row for row in growth if row["scope"] == "seed"]
    assert len(seeds) == (
        len(evidence.GROWTH_PRESETS)
        * len(evidence.GROWTH_FRAME_COUNTS)
        * len(evidence.SEEDS)
    )
    assert sum(int(row["n_runs_low"]) for row in seeds) == sum(
        int(row["n_runs_low"]) for row in means
    )


def _assert_rows_match(fresh: dict[str, str], committed: dict[str, str]) -> None:
    for key, value in fresh.items():
        try:
            expected = float(committed[key])
        except ValueError:
            assert value == committed[key], key
            continue
        # Six decimals are what the file stores; the tolerance covers the
        # last-digit differences that SIMD/FMA order can produce across CPUs.
        assert float(value) == pytest.approx(expected, abs=2e-5), key


def test_a_fresh_run_reproduces_committed_comparison_rows(comparison):
    """The code -> snapshot link, on the cheapest preset and one seed."""
    fresh = _parse(
        evidence.comparison_snapshot(presets=("easy",), seeds=(1,), progress=False)
    )
    committed = {
        (r["config"]): r
        for r in comparison
        if r["scope"] == "seed" and r["preset"] == "easy" and r["seed"] == "1"
    }
    fresh_seed_rows = [row for row in fresh if row["scope"] == "seed"]
    assert [row["config"] for row in fresh_seed_rows] == CONFIG_NAMES
    for row in fresh_seed_rows:
        _assert_rows_match(row, committed[row["config"]])


def test_a_fresh_run_reproduces_a_committed_growth_row(growth):
    fresh = _parse(
        evidence.growth_snapshot(
            presets=("easy",), frame_counts=(30,), seeds=(1,), progress=False
        )
    )
    committed = next(
        r
        for r in growth
        if r["scope"] == "seed"
        and r["preset"] == "easy"
        and r["n_frames"] == "30"
        and r["seed"] == "1"
    )
    _assert_rows_match(fresh[0], committed)

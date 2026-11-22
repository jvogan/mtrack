"""Machine-enforced scientific release gates for ``scripts/benchmark.py``."""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pandas as pd
import pytest

from scripts import benchmark


def _documented_benchmark_rows(heading: str) -> dict[str, list[str]]:
    text = (benchmark.REPO_ROOT / "docs" / "VALIDATION.md").read_text(
        encoding="utf-8"
    )
    section = text.split(heading, 1)[1]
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
            cells = [
                re.sub(r"\*\*", "", cell.strip())
                for cell in line.strip("|").split("|")
            ]
            rows[cells[0]] = cells[1:]
    return rows


def _expected_documented_row(row: pd.Series) -> list[str]:
    growth = float(row["biology_growth_rate_mean_rel_err"])
    growth_text = f"{growth:+.1%}".replace("-", "−").replace("%", " %")
    return [
        f"{row['detection_precision']:.3f}",
        f"{row['detection_recall']:.3f}",
        f"{row['detection_f1']:.3f}",
        f"{row['detection_rmse_nm']:.1f}",
        f"{row['tracking_mota']:+.3f}".replace("-", "−"),
        f"{row['tracking_idf1']:.3f}",
        str(int(row["tracking_id_switches"])),
        f"{row['tracking_track_purity']:.3f}",
        growth_text,
        f"{row['biology_growth_rate_ks_stat']:.2f}",
        f"{row['biology_path_length_inflation']:.2f}",
    ]


def test_ordinary_benchmark_outputs_are_untracked_and_pipeline_specific():
    out, tag = benchmark.resolve_benchmark_destination(
        pipeline="mtrack", out=None, tag="", update_snapshot=False
    )
    assert out == benchmark.REPO_ROOT / "out" / "benchmark_mtrack"
    assert tag == ""


@pytest.mark.parametrize(
    ("pipeline", "expected_out", "expected_tag"),
    [
        ("mtrack", Path("examples"), ""),
        ("product", Path("examples/product_benchmark"), "product"),
        ("baseline", Path("examples"), "baseline"),
    ],
)
def test_snapshot_update_selects_the_exact_canonical_destination(
    pipeline, expected_out, expected_tag
):
    out, tag = benchmark.resolve_benchmark_destination(
        pipeline=pipeline, out=None, tag="", update_snapshot=True
    )
    assert out == benchmark.REPO_ROOT / expected_out
    assert tag == expected_tag


def test_canonical_snapshot_cannot_be_overwritten_via_out():
    with pytest.raises(ValueError, match="refusing to overwrite tracked"):
        benchmark.resolve_benchmark_destination(
            pipeline="mtrack",
            out=benchmark.REPO_ROOT / "examples",
            tag="",
            update_snapshot=False,
        )


def test_product_gate_runs_exactly_the_default_command_line_call(monkeypatch):
    """The product row calls ``track(movie)``; a bare ``mtrack track`` must agree.

    The CLI forwards every option to ``track()`` explicitly, so a parser
    default that drifts from the library default (as ``--method`` once did,
    resolving comets to steerable) would leave the gate scoring a different
    workflow from the one users run. Compare each forwarded value with the
    signature default the benchmark relies on.
    """
    import inspect

    from mtrack import cli

    pipeline, label = benchmark._load_product_pipeline()
    assert pipeline is cli.track
    assert label == benchmark.PRODUCT_PIPELINE_LABEL

    captured: dict[str, object] = {}

    class StopAfterCapture(Exception):
        pass

    def capture_track(_source, **kwargs):
        captured.update(kwargs)
        raise StopAfterCapture

    monkeypatch.setattr(cli, "track", capture_track)
    with pytest.raises(StopAfterCapture):
        cli.main(["track", "movie.tif"])

    defaults = {
        name: parameter.default
        for name, parameter in inspect.signature(pipeline).parameters.items()
        if parameter.default is not inspect.Parameter.empty
    }
    assert captured, "the CLI forwarded nothing to track()"
    # With no marker named, the command line judges it from the image first.
    # The check records params["marker_inference"] and stops on a
    # filament-like movie; on comets it changes no number, so the gate's
    # library call scores the same workflow. Every other option must match.
    assert captured.pop("_infer_marker") is True
    differing = {
        name: (value, defaults.get(name, "<no default>"))
        for name, value in captured.items()
        if defaults.get(name, object()) != value
    }
    assert differing == {}
    assert captured["method"] == cli.DEFAULT_METHOD == "dog"


def test_product_rows_keep_the_segments_track_produced():
    """Re-segmenting with dynamics defaults would score a different workflow."""
    from types import SimpleNamespace

    segments = pd.DataFrame({"kind": ["growth"], "speed_um_min": [12.0]})
    measured = SimpleNamespace(
        points=pd.DataFrame({"track_id": [1]}),
        segments=segments,
        params={"measurement_contract": {"dynamics_status": "measured"}},
    )
    assert benchmark.keep_product_segments(measured) == "ok"
    assert measured.segments is segments

    withheld = SimpleNamespace(
        points=pd.DataFrame({"track_id": [1]}),
        segments=segments.iloc[0:0],
        params={"measurement_contract": {"dynamics_status": "withheld"}},
    )
    assert benchmark.keep_product_segments(withheld) == "product:withheld"

    coordinates_only = SimpleNamespace(
        points=pd.DataFrame({"track_id": [1]}),
        segments=segments,
        params={"measurement_contract": {"dynamics_status": "measured"}},
    )
    assert benchmark.keep_product_segments(coordinates_only, False) == "skipped"
    assert coordinates_only.segments.empty


def test_snapshot_update_rejects_auto_pipeline_and_conflicting_output():
    with pytest.raises(ValueError, match="explicit --pipeline"):
        benchmark.resolve_benchmark_destination(
            pipeline="auto", out=None, tag="", update_snapshot=True
        )
    with pytest.raises(ValueError, match="cannot be combined with --out"):
        benchmark.resolve_benchmark_destination(
            pipeline="mtrack",
            out=Path("elsewhere"),
            tag="",
            update_snapshot=True,
        )


@pytest.mark.parametrize(
    ("heading", "csv_path"),
    [
        (
            "### 5.3 `mtrack.cli.track` — the shipped product path",
            "examples/product_benchmark/benchmark_results_product.csv",
        ),
        (
            "### 5.4 `mtrack.detect` + `mtrack.link`",
            "examples/benchmark_results.csv",
        ),
        (
            "### 5.5 `validate.baseline_pipeline` — the floor",
            "examples/benchmark_results_baseline.csv",
        ),
    ],
)
def test_validation_headline_tables_match_canonical_snapshots(heading, csv_path):
    documented = _documented_benchmark_rows(heading)
    snapshot = pd.read_csv(benchmark.REPO_ROOT / csv_path)
    assert set(documented) == set(snapshot["preset"])
    for _, row in snapshot.iterrows():
        assert documented[row["preset"]] == _expected_documented_row(row)


def _row(preset: str) -> dict[str, object]:
    return {
        "preset": preset,
        "error": None,
        "dynamics": "ok",
        "n_frames": 120,
        "counts_n_gt_points": 1500,
        "counts_n_gt_tracks": 120,
        "detection_f1": 0.90,
        "detection_rmse_nm": 90.0,
        "tracking_mota": 0.75,
        "tracking_idf1": 0.82,
        "tracking_track_purity": 0.88,
        "biology_growth_rate_source": "segments",
        "biology_growth_rate_mean_rel_err": -0.04,
        "biology_growth_rate_ks_stat": 0.10,
        "biology_path_length_inflation": 1.05,
    }


def test_benchmark_gate_accepts_the_reference_measurements():
    reference = pd.DataFrame([_row("easy"), _row("realistic_tirf")])
    current = reference.copy(deep=True)
    assert benchmark.evaluate_benchmark_gate(
        current, reference, profile="product"
    ) == []


def test_benchmark_gate_catches_absolute_and_snapshot_regressions():
    reference = pd.DataFrame([_row("easy")])
    current_row = copy.deepcopy(_row("easy"))
    current_row["detection_f1"] = 0.50
    current_row["biology_growth_rate_mean_rel_err"] = 0.25
    failures = benchmark.evaluate_benchmark_gate(
        pd.DataFrame([current_row]), reference, profile="product"
    )
    joined = "\n".join(failures)
    assert "detection_f1" in joined
    assert "biology_growth_rate_mean_rel_err" in joined
    assert "fails absolute" in joined
    assert "regressed" in joined


def test_benchmark_gate_requires_the_same_truth_population_and_dynamics():
    reference = pd.DataFrame([_row("easy"), _row("crowded")])
    current_row = copy.deepcopy(_row("easy"))
    current_row["counts_n_gt_points"] = 1499
    current_row["dynamics"] = "failed:RuntimeError"
    current_row["biology_growth_rate_source"] = "coordinates"
    failures = benchmark.evaluate_benchmark_gate(
        pd.DataFrame([current_row]), reference, profile="mtrack"
    )
    joined = "\n".join(failures)
    # A missing preset fails before per-row comparisons, so it cannot be
    # hidden by otherwise good aggregate metrics.
    assert "missing reference presets: crowded" in joined

    failures = benchmark.evaluate_benchmark_gate(
        pd.DataFrame([current_row]),
        pd.DataFrame([_row("easy")]),
        profile="mtrack",
    )
    joined = "\n".join(failures)
    assert "counts_n_gt_points changed" in joined
    assert "dynamics status" in joined
    assert "biology_growth_rate_source" in joined


def test_benchmark_gate_requires_review_of_column_schema_changes():
    reference = pd.DataFrame([_row("easy")])
    current = reference.copy(deep=True)
    current["new_scientific_provenance"] = "whole_movie"
    failures = benchmark.evaluate_benchmark_gate(
        current, reference, profile="mtrack"
    )
    assert len(failures) == 1
    assert "column schema changed" in failures[0]
    assert "new_scientific_provenance" in failures[0]

    # Runtime columns vary by machine and never define the scientific schema.
    current = reference.assign(sim_seconds=1.0, track_seconds=2.0)
    reference = reference.assign(sim_seconds=3.0)
    assert benchmark.evaluate_benchmark_gate(
        current, reference, profile="mtrack"
    ) == []

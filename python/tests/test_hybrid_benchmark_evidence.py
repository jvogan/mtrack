"""Integrity and scope checks for the frozen real-background benchmark."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "examples" / "hybrid_benchmark"
EXPECTED_SHA256 = {
    "development.json": "127ac37a8db6eee714bd623dc11142756e404a1050869785770099c3e99ccb31",
    "holdout.json": "68eaaa475ad17730bfdf98a55e7a0cbf02f38c7553d1b45048f6a754d7a51eec",
    "protocol.json": "ad606ec22ba6ae408da25e765052bec416948c5de207023f12e543f74d2acfdd",
}
FINGERPRINT = "17867c4b48d67be2ae421776eb42b1a34ff738613c3c889ff334aaa2f7a9fc10"


def test_hybrid_benchmark_artifacts_are_the_audited_bytes() -> None:
    for name, expected in EXPECTED_SHA256.items():
        assert hashlib.sha256((EVIDENCE / name).read_bytes()).hexdigest() == expected


def test_hybrid_benchmark_scope_is_fail_closed() -> None:
    for phase in ("development", "holdout"):
        document = json.loads((EVIDENCE / f"{phase}.json").read_text())
        rows = document["rows"]
        assert document["protocol_fingerprint"] == FINGERPRINT
        assert len(rows) == 63
        assert len({(row["seed"], row["scenario"], row["pipeline_label"]) for row in rows}) == 63

        controlled = [row for row in rows if row["whole_movie_metrics_supported"]]
        raw = [row for row in rows if not row["whole_movie_metrics_supported"]]
        assert len(controlled) == 42
        assert len(raw) == 21
        assert all(row["background_audit_status"] == "passed" for row in controlled)
        assert all(row["background_audit_detection_rows"] == 0 for row in controlled)
        assert all(row["pipeline_parameters_covered_by_audit"] for row in controlled)
        assert all(row["background_audit_authorizes_metrics"] for row in controlled)
        assert all(row["resolved_pipeline_parameters"] == row["audited_resolved_pipeline_parameters"] for row in controlled)

        for row in raw:
            assert row["background_audit_status"] == "failed"
            assert not row["background_audit_authorizes_metrics"]
            assert row["detection_precision"] is None
            assert row["detection_f1"] is None
            assert row["identity_idf1"] is None
            assert row["growth_growth_rate_mean_rel_err"] is None

        for row in rows:
            assert row["scorer_n_pred_points"] == row["n_tracker_output_points"]
            assert row["catastrophe_metrics"] is None
            assert row["catastrophe_metrics_status"] == "unsupported_for_eb_comets"


def test_historical_growth_mean_erratum_remains_explicit() -> None:
    for phase in ("development", "holdout"):
        rows = json.loads((EVIDENCE / f"{phase}.json").read_text())["rows"]
        controlled = [row for row in rows if row["whole_movie_metrics_supported"]]
        assert all(row["growth_growth_rate_est_mean"] is None for row in controlled)
        assert all(row["growth_growth_rate_true_mean"] is None for row in controlled)
        assert sum(row["growth_growth_rate_mean_rel_err"] is not None for row in controlled) == 39

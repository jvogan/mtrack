"""Static-filament validation against the pinned SynthMT real IRM masks.

The real Parquet artifact is optional and gitignored.  Metric and provenance
logic is tested on hand-computed fixtures everywhere; one decoded-row smoke
runs only when the pinned bytes and optional pyarrow are already present.
"""

from __future__ import annotations

import copy
import hashlib
import json
from io import BytesIO
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from scripts import benchmark_synthmt_real_irm as bench
from scripts import fetch_synthmt_real_irm as fetch


def _png(array: np.ndarray, mode: str) -> bytes:
    output = BytesIO()
    Image.fromarray(array, mode=mode).save(output, format="PNG")
    return output.getvalue()


def test_manifest_pins_bytes_scope_and_a_label_free_method():
    manifest = fetch.load_manifest()
    assert manifest["dataset"]["revision"] == (
        "e369c376628b0157420a4f6e120bb69b302296a0"
    )
    assert manifest["artifact"]["bytes"] == 29_211_448
    assert manifest["artifact"]["sha256"] == (
        "e92fc52ff04bfe29e7d0849d7bb341b2a96a5e78f717ea2c878268203dbae766"
    )
    assert manifest["licence"]["declared"] == "CC-BY-4.0"
    assert manifest["licence"]["licence_file_present_at_revision"] is False
    fixed = manifest["fixed_evaluation"]
    assert fixed["method"] == "mtrack.filaments.detect_filaments"
    assert fixed["label_derived_parameters"] is False
    assert fixed["learned_models"] == []
    assert fixed["gate"] is False
    assert "EB-comet detection" in manifest["scientific_scope"]["excluded"]
    assert "kymograph time-axis or rate validation" in (
        manifest["scientific_scope"]["excluded"]
    )
    assert manifest["study_design_limits"]["strict_external_holdout"] is False
    assert (
        manifest["study_design_limits"]["transductive_for_upstream_synthmt_claims"]
        is True
    )


def test_fixed_visual_sample_is_identifier_hash_selected_before_scores():
    manifest = fetch.load_manifest()
    revision = manifest["dataset"]["revision"]
    ids = [f"irm_in_vitro_microtubules_{index}" for index in range(66)]
    expected = [
        row_id
        for _, row_id in sorted(
            (
                hashlib.sha256(f"{revision}:{row_id}".encode()).hexdigest(),
                row_id,
            )
            for row_id in ids
        )[:6]
    ]
    assert manifest["fixed_visual_sample"]["ids"] == expected


def test_artifact_verifier_checks_size_hash_and_both_parquet_markers(tmp_path):
    payload = b"PAR1" + b"hand-computed fixture" + b"PAR1"
    path = tmp_path / "fixture.parquet"
    path.write_bytes(payload)
    manifest = copy.deepcopy(fetch.load_manifest())
    manifest["artifact"]["bytes"] = len(payload)
    manifest["artifact"]["sha256"] = hashlib.sha256(payload).hexdigest()
    got = fetch.verify_artifact(path, manifest)
    assert got["bytes"] == len(payload)
    assert got["parquet_magic"] is True

    broken = tmp_path / "broken.parquet"
    broken.write_bytes(b"PAR1" + b"hand-computed fixture" + b"NOPE")
    manifest["artifact"]["sha256"] = hashlib.sha256(broken.read_bytes()).hexdigest()
    with pytest.raises(fetch.AcquisitionError, match="not a complete Parquet"):
        fetch.verify_artifact(broken, manifest)


def test_fetch_refuses_and_preserves_a_corrupt_existing_destination(tmp_path):
    destination = tmp_path / "train.parquet"
    original = b"this existing file is not the pinned artifact"
    destination.write_bytes(original)

    with pytest.raises(fetch.AcquisitionError, match="Refusing to overwrite"):
        fetch.download_artifact(destination, fetch.load_manifest(), quiet=True)

    assert destination.read_bytes() == original
    assert list(tmp_path.iterdir()) == [destination]


def test_fetch_does_not_follow_a_swapped_staging_symlink(tmp_path, monkeypatch):
    destination = tmp_path / "train.parquet"
    victim = tmp_path / "unrelated.bin"
    original = b"do not overwrite"
    victim.write_bytes(original)
    payload = b"PAR1" + b"downloaded fixture" + b"PAR1"
    manifest = copy.deepcopy(fetch.load_manifest())
    manifest["artifact"]["bytes"] = len(payload)
    manifest["artifact"]["sha256"] = hashlib.sha256(payload).hexdigest()

    def swapped_urlopen(_request):
        staging = next(tmp_path.glob(".train.parquet.*.part"))
        staging.unlink()
        staging.symlink_to(victim)
        return BytesIO(payload)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", swapped_urlopen)

    with pytest.raises(fetch.AcquisitionError, match="expected"):
        fetch.download_artifact(destination, manifest, quiet=True)

    assert victim.read_bytes() == original
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == [victim]


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        (
            ("artifact", "url"),
            "https://example.test/train.parquet",
            "pin dataset.revision",
        ),
        (
            ("artifact", "local_path"),
            "../outside.parquet",
            "relative path under data",
        ),
        (
            ("artifact", "sha256"),
            "NOT-A-SHA256",
            "64 lowercase hexadecimal",
        ),
    ],
)
def test_manifest_rejects_unpinned_or_unsafe_acquisition_fields(
    tmp_path, field, invalid_value, message
):
    manifest = copy.deepcopy(fetch.load_manifest())
    manifest[field[0]][field[1]] = invalid_value
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(fetch.AcquisitionError, match=message):
        fetch.load_manifest(path)


def test_semantic_overlap_is_hand_computed():
    gt = np.array([[1, 1, 0]], dtype=bool)
    pred = np.array([[1, 0, 1]], dtype=bool)
    got = bench.semantic_overlap(gt, pred)
    assert got["tp_px"] == 1
    assert got["fp_px"] == 1
    assert got["fn_px"] == 1
    assert got["precision"] == 0.5
    assert got["recall"] == 0.5
    assert got["iou"] == pytest.approx(1 / 3)
    assert got["dice"] == 0.5


def test_skiou_formula_is_one_for_identical_and_zero_for_disjoint_masks():
    gt = np.zeros((16, 16), dtype=bool)
    gt[7:10, 2:13] = True
    same = gt.copy()
    elsewhere = np.zeros_like(gt)
    elsewhere[1:4, 2:13] = True
    matrix = bench.skiou_matrix([gt], [same, elsewhere])
    assert matrix.shape == (1, 2)
    assert matrix[0, 0] == 1.0
    assert matrix[0, 1] == 0.0


def test_instance_precision_recall_penalize_an_extra_component_beside_skiou():
    got = bench.instance_skiou_metrics(
        np.array([[1.0, 0.1]], dtype=float), threshold=0.5
    )
    assert got["tp_components"] == 1
    assert got["fp_components"] == 1
    assert got["fn_instances"] == 0
    assert got["precision"] == 0.5
    assert got["recall"] == 1.0
    assert got["f1"] == pytest.approx(2 / 3)
    # Published GT-best mean has a false-positive blind spot; the symmetric
    # assignment variant and precision expose it.
    assert got["skiou_gt_best_mean"] == 1.0
    assert got["skiou_symmetric_assignment_mean"] == 0.5


def test_skiou_similarity_clips_and_exposes_raw_formula_values_above_one():
    got = bench.instance_skiou_metrics(
        np.array([[1.2]], dtype=float), threshold=0.5
    )
    assert got["skiou_gt_best_mean"] == 1.0
    assert got["skiou_symmetric_assignment_mean"] == 1.0
    assert got["skiou_raw_gt_best_mean"] == 1.2
    assert got["skiou_raw_symmetric_assignment_mean"] == 1.2
    assert got["raw_skiou_pairs_above_one"] == 1
    assert got["raw_skiou_max"] == 1.2
    assert got["scores_clipped_to_unit_interval"] is True


def test_only_length_accepted_ridge_components_enter_semantic_scoring():
    mask = np.zeros((12, 16), dtype=bool)
    mask[2:5, 1:7] = True
    mask[7:10, 9:15] = True
    # A third component is present in the raw threshold mask but has no accepted
    # path and therefore must not enter the prediction union.
    mask[0, 14] = True
    fake = SimpleNamespace(
        mask=mask,
        paths=[
            np.array([[3.0, 1.0], [3.0, 6.0]]),
            np.array([[8.0, 9.0], [8.0, 14.0]]),
        ],
    )
    components, paths = bench.accepted_component_masks(fake)
    assert components.shape == (2, 12, 16)
    assert np.count_nonzero(np.any(components, axis=0)) == 36
    assert not np.any(components[:, 0, 14])
    assert np.count_nonzero(paths) == 12


def test_decode_row_uses_the_seed_free_green_irm_channel_contract():
    manifest = copy.deepcopy(fetch.load_manifest())
    manifest["dataset"]["shape_yx"] = [8, 9]
    gray = np.arange(72, dtype=np.uint8).reshape(8, 9)
    rgb = np.stack([gray, gray, gray], axis=-1)
    rgb[2:4, 2:4, 0] = 255  # red-only seed overlay
    mask = np.zeros((8, 9), dtype=np.uint8)
    mask[4:6, 1:7] = 255
    row = {
        "id": "fixture",
        "image": {"bytes": _png(rgb, "RGB"), "path": None},
        "mask": [{"bytes": _png(mask, "L"), "path": None}],
    }
    row_id, decoded_rgb, decoded_masks = bench.decode_row(row, manifest)
    assert row_id == "fixture"
    assert decoded_rgb.shape == (8, 9, 3)
    assert np.array_equal(decoded_rgb[..., 1], gray)
    assert np.array_equal(decoded_rgb[..., 2], gray)
    assert decoded_masks.shape == (1, 8, 9)
    assert decoded_masks.dtype == bool


def test_centerline_overlap_is_exact_on_the_same_line():
    mask = np.zeros((20, 20), dtype=bool)
    mask[8:11, 3:17] = True
    path = np.zeros_like(mask)
    path[9, 3:17] = True
    got = bench.centerline_overlap([mask], path, tolerance_px=2.0)
    assert got["precision"] == 1.0
    assert got["recall"] == 1.0
    assert got["f1"] == 1.0


def test_report_writers_do_not_clobber_a_deterministic_part_filename(tmp_path):
    report_path = tmp_path / "report.json"
    csv_path = tmp_path / "report.per_image.csv"
    report_part = tmp_path / "report.json.part"
    csv_part = tmp_path / "report.per_image.csv.part"
    report_part.write_text("belongs to another process", encoding="utf-8")
    csv_part.write_text("also unrelated", encoding="utf-8")

    bench.write_report(report_path, {"value": 1})
    bench.write_per_image_csv(csv_path, [])

    assert json.loads(report_path.read_text(encoding="utf-8")) == {"value": 1}
    assert csv_path.read_bytes() == b""
    assert report_part.read_text(encoding="utf-8") == "belongs to another process"
    assert csv_part.read_text(encoding="utf-8") == "also unrelated"


def test_one_real_row_decodes_and_scores_when_the_gitignored_fixture_is_present():
    manifest = fetch.load_manifest()
    data_path = bench.REPO_ROOT / manifest["artifact"]["local_path"]
    if not data_path.is_file():
        pytest.skip("pinned SynthMT real-IRM Parquet is not cached")
    pytest.importorskip("pyarrow")
    fetch.verify_artifact(data_path, manifest)
    rows, _ = bench.load_parquet_rows(data_path, manifest)
    row_id = manifest["fixed_visual_sample"]["ids"][0]
    source = next(row for row in rows if row["id"] == row_id)
    decoded_id, rgb, gt_masks = bench.decode_row(source, manifest)
    scored, _ = bench.evaluate_decoded_row(decoded_id, rgb, gt_masks, manifest)
    assert scored["id"] == row_id
    assert scored["gt_instances"] == 28
    assert scored["pred_components"] > 0
    assert 0.0 <= scored["semantic_union"]["iou"] <= 1.0
    assert 0.0 <= scored["instance_approximation"]["skiou_gt_best_mean"] <= 1.0

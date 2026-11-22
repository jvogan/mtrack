"""Source identity and measurements for external cell labels."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

import mtrack
from mtrack.regions import RegionLabels

spec = importlib.util.spec_from_file_location(
    "demo_ai_cell_context", Path(__file__).resolve().parents[2] / "scripts/demo_ai_cell_context.py"
)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


def test_bands_partition_each_cell_and_keep_parent_identity():
    labels = np.zeros((2, 11, 22), np.uint16)
    labels[:, 2:9, 2:9] = 7
    labels[:, 2:9, 13:20] = 42
    bands, names = demo.compartments(RegionLabels(labels), 1.0, 1.0)
    assert set(names) == {1, 2, 3, 4}
    for frame in bands.labels:
        assert [(frame == i).sum() for i in (1, 2, 3, 4)] == [25, 24, 25, 24]
    np.testing.assert_array_equal(bands.labels > 0, labels > 0)
    assert bands.provenance["parent_cells"] == {"1": 7, "2": 7, "3": 42, "4": 42}


def test_narrow_cells_do_not_invent_empty_interior_groups():
    labels = np.zeros((8, 10), np.uint16)
    labels[2:5, 3:6] = 1
    bands, names = demo.compartments(RegionLabels(labels), 0.04, 2.0)
    assert set(names) == {2}
    assert set(np.unique(bands.labels)) == {0, 2}


def test_unknown_overlap_stays_unassigned_in_bands():
    labels = np.ones((7, 7), np.uint16)
    labels[3, 3] = 0
    ambiguity = np.zeros_like(labels, bool)
    ambiguity[3, 3] = True
    bands, _ = demo.compartments(RegionLabels(labels, ambiguity), 1.0, 1.0)
    assert bands.labels[3, 3] == 0
    assert bands.ambiguous[3, 3]


def test_external_mask_receipt_binds_pixels_source_and_frames(tmp_path):
    path = tmp_path / "cells.npy"
    np.save(path, np.ones((3, 8, 10), dtype=np.uint16))
    receipt = tmp_path / "provenance.json"
    provenance = {"source_sha256": "a" * 64, "source_frames": [0, 1, 2],
                  "labels_file_sha256": demo.digest(path), "inference_seconds": 123.0}
    receipt.write_text(json.dumps(provenance))
    movie = SimpleNamespace(meta=SimpleNamespace(sha256="a" * 64), n_frames=3)
    loaded = demo.load_masks(path, receipt, movie)
    assert "inference_seconds" not in loaded.provenance
    np.save(path, np.zeros((3, 8, 10), dtype=np.uint16))
    with pytest.raises(ValueError, match="provenance digest"):
        demo.load_masks(path, receipt, movie)
    provenance["labels_file_sha256"] = demo.digest(path)
    provenance["source_frames"] = [1, 2, 3]
    receipt.write_text(json.dumps(provenance))
    with pytest.raises(ValueError, match="same loaded source frames"):
        demo.load_masks(path, receipt, movie)
    provenance["source_frames"] = [0, 1, 2]
    provenance["source_sha256"] = "b" * 64
    receipt.write_text(json.dumps(provenance))
    with pytest.raises(ValueError, match="exact source movie"):
        demo.load_masks(path, receipt, movie)


def test_reused_tracking_must_match_movie_and_calibration():
    movie = mtrack.load_movie(np.arange(240).reshape(3, 8, 10), axes="TYX",
                             pixel_size_um=0.1, frame_interval_s=2.0)
    movie.meta.sha256 = "a" * 64
    result = mtrack.Result(source=deepcopy(movie.meta), calib=deepcopy(movie.calib))
    demo.validate_tracking_source(movie, result)
    result.source.sha256 = "b" * 64
    with pytest.raises(ValueError, match="SHA-256"):
        demo.validate_tracking_source(movie, result)
    result.source.sha256 = movie.meta.sha256
    result.calib.pixel_size_um = 0.2
    with pytest.raises(ValueError, match="calibration differs"):
        demo.validate_tracking_source(movie, result)


def test_external_labels_can_be_replaced_without_retracking(tmp_path):
    movie = tmp_path / "movie.npy"
    y, x = np.mgrid[:24, :40]
    frames = np.stack([
        10 + 80 * np.exp(-((y - 12)**2 + (x - 8 - 2 * frame)**2) / 2)
        for frame in range(8)
    ])
    np.save(movie, frames)
    labels = tmp_path / "labels.npy"
    receipt = tmp_path / "provenance.json"
    out = tmp_path / "context"
    command = [
        sys.executable, demo.__file__, str(movie),
        "--axes", "TYX", "--pixel-size-um", "0.12345678", "--frame-interval-s", "2",
        "--labels", str(labels), "--provenance", str(receipt), "--out", str(out),
    ]
    result = out / "tracking.result.json"
    source_result = None
    for region_id, options in [(7, []), (42, ["--reuse-tracking"])]:
        np.save(labels, np.full(frames.shape[1:], region_id, dtype=np.uint16))
        receipt.write_text(json.dumps({
            "source_sha256": demo.digest(movie),
            "source_frames": list(range(len(frames))),
            "labels_file_sha256": demo.digest(labels),
        }))
        completed = subprocess.run(
            command + options, capture_output=True, text=True, timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        if source_result is None:
            source_result = result.read_bytes()
        assert result.read_bytes() == source_result
        report = json.loads((out / "cells.regions.json").read_text())
        assert report["labels"]["region_ids"] == [region_id]
        assert report["source_result_id"] == json.loads(source_result)["result_id"]
        bands = json.loads((out / "compartments.regions.json").read_text())
        assert set(bands["provenance"]["parent_cells"].values()) == {region_id}
        manifest = json.loads((out / "manifest.json").read_text())
        assert manifest["artifacts"]["cell-context.html"]["sha256"] == demo.digest(
            out / "cell-context.html"
        )

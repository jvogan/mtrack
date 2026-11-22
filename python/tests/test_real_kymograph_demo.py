"""Regression checks for the distributable real-EB3 kymograph example."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from mtrack import datasets
from mtrack import _kymograph_assets
from mtrack.kymograph import read_document
from scripts import demo_eb3_kymograph as demo

from _artifact_stack import recording_stack_skip_reason


REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "examples" / "demo" / "eb3-kymograph"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_live_artifact_invariants(directory: Path) -> None:
    """Check one rebuild without assuming codec/float bytes from another stack."""
    manifest = json.loads((directory / demo.MANIFEST_NAME).read_text())
    document = read_document(directory / demo.RECORD_NAME)
    assert manifest["kymograph_id"] == document["kymograph_id"]
    for name, byte_count in manifest["files"].items():
        path = directory / name
        assert path.stat().st_size == byte_count
        assert _sha256(path) == manifest["file_sha256"][name]

    html = (directory / demo.HTML_NAME).read_text(encoding="utf-8")
    build = re.search(
        r'<meta name="mtrack-kymograph-build" content="([0-9a-f]+)"', html
    )
    assert build is not None and build.group(1) == _kymograph_assets.BUILD_HASH
    assert document["schema"] == "mtrack.kymograph.v1"
    assert document["generated_at"] == demo.GENERATED_AT
    assert document["source"]["sha256"] == f"sha256:{demo.SOURCE_SHA256}"
    assert document["measurements"] == []
    assert document["summary"]["status"] == "image_only"


#: Parts the record gained after the example was committed (where each line
#: runs, the cell body, found/measured counts). A fresh build carries them; a
#: committed example without them is compared on everything else.
_LATER_AUTO_FIELDS = ("lines", "cell_body", "track_choice")
_LATER_ROW_FIELDS = (
    "n_found", "n_measured", "n_left_out", "left_out", "n_start_to_end", "n_end_to_start",
)


def _drop_later_fields(fresh: dict, committed: dict) -> None:
    ours, theirs = fresh.get("auto_measurements"), committed.get("auto_measurements")
    if not ours or not theirs:
        return
    for key in _LATER_AUTO_FIELDS:
        if key not in theirs:
            ours.pop(key, None)
    for mine, old in [(row, (theirs["rois"] or [{}])[0]) for row in ours["rois"]] + [
        (ours["pooled"], theirs["pooled"])
    ]:
        for key in _LATER_ROW_FIELDS:
            if key not in old:
                mine.pop(key, None)


def _assert_close(actual, expected, path: str = "document") -> None:
    """Equal, except floats may differ in their last bits between Python builds."""
    if isinstance(expected, dict):
        assert isinstance(actual, dict) and set(actual) == set(expected), path
        for key in expected:
            _assert_close(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), path
        for index, (a, e) in enumerate(zip(actual, expected)):
            _assert_close(a, e, f"{path}[{index}]")
    elif isinstance(expected, float):
        assert actual == pytest.approx(expected, rel=1e-9, abs=1e-12), path
    else:
        assert actual == expected, path


def _assert_cross_stack_semantics(fresh_dir: Path) -> None:
    """Compare science exactly except proven last-bit line-coordinate spelling."""
    committed = read_document(EXAMPLE / demo.RECORD_NAME)
    fresh = read_document(fresh_dir / demo.RECORD_NAME)
    committed_coords = committed["rois"][0]["coords_yx"]
    fresh_coords = fresh["rois"][0]["coords_yx"]
    assert len(fresh_coords) == len(committed_coords)
    for actual, expected in zip(fresh_coords, committed_coords):
        assert actual[0] == pytest.approx(expected[0], rel=0.0, abs=1e-12)
        assert actual[1] == pytest.approx(expected[1], rel=0.0, abs=1e-12)

    committed_semantics = copy.deepcopy(committed)
    fresh_semantics = copy.deepcopy(fresh)
    for document in (committed_semantics, fresh_semantics):
        document["kymograph_id"] = "<content identity is stack-specific>"
        document["rois"][0]["coords_yx"] = "<coordinates compared numerically>"
        document["params"]["execution"] = "<runtime stack is recorded, not scientific input>"
    _drop_later_fields(fresh_semantics, committed_semantics)
    _assert_close(fresh_semantics, committed_semantics)

    committed_manifest = json.loads((EXAMPLE / demo.MANIFEST_NAME).read_text())
    fresh_manifest = json.loads((fresh_dir / demo.MANIFEST_NAME).read_text())
    for manifest in (committed_manifest, fresh_manifest):
        manifest["kymograph_id"] = "<content identity is stack-specific>"
        manifest["files"] = "<sizes checked against each live artifact>"
        manifest["file_sha256"] = "<hashes checked against each live artifact>"
    _assert_close(fresh_manifest, committed_manifest, "manifest")


def test_committed_real_kymograph_is_unmeasured_calibrated_face_validity():
    manifest = json.loads((EXAMPLE / demo.MANIFEST_NAME).read_text())
    document = read_document(EXAMPLE / demo.RECORD_NAME)
    roi = document["rois"][0]

    assert document["kymograph_id"] == manifest["kymograph_id"]
    assert document["source"]["path"] is None
    assert document["source"]["sha256"] == f"sha256:{demo.SOURCE_SHA256}"
    assert document["source"]["source_n_frames"] == 127
    assert document["source"]["source_frame_indices"] == list(
        range(demo.FRAME_STOP)
    )
    assert document["source"]["pixel_size_calibration_source"] == "metadata"
    assert document["source"]["frame_interval_calibration_source"] == "metadata"
    assert document["observation"] == {"marker_mode": "comet", "end": "plus"}
    assert document["measurements"] == []
    assert document["summary"] == {
        "status": "image_only",
        "n_rois": 1,
        "n_measurements": 0,
    }
    assert roi["label"] == "EB3 UI ROI — 10 s cadence (undersampled)"
    assert roi["vertices_yx"] == [list(point) for point in demo.ROI_YX]
    assert roi["review_status"] == "proposed"
    assert roi["growth_direction"] == "unknown"
    assert roi["direction_source"] == "unknown"
    assert roi["sampling"]["shape"] == [demo.FRAME_STOP, 248]
    assert [flag["code"] for flag in document["qc"]["flags"]] == [
        "roi_requires_review",
        "unknown_growth_direction",
        "comet_marks_growth_only",
    ]

    scope = manifest["scientific_scope"]
    assert scope["measurement_state"] == "image_only; zero saved measurements"
    assert scope["supported_classification"] == (
        "visible growth streak for UI inspection only"
    )
    assert "not a validated publishable rate" in scope["rate_status"]
    assert "do not report a biological growth rate" in scope[
        "sampling_limitations"
    ]["allowed_use"]
    assert "ground truth" in manifest["note"]
    assert manifest["derived_artifact_policy"]["redistributable"] is True
    assert manifest["source"]["licence"] == "CC-BY-4.0"
    assert manifest["source"]["creators"] == [
        "Mahlandt, E.K.",
        "Arts, J.J.G.",
        "Goedhart, J",
    ]
    assert manifest["source"]["attribution"]
    assert manifest["roi"]["intensity_sha256"] == roi["sampling"][
        "intensity_sha256"
    ]
    assert scope["rate_conversion_um_min_per_px_frame"] == pytest.approx(
        document["source"]["pixel_size_um"]
        * 60.0
        / document["source"]["frame_interval_s"]
    )

    for name, byte_count in manifest["files"].items():
        path = EXAMPLE / name
        assert path.stat().st_size == byte_count
        assert _sha256(path) == manifest["file_sha256"][name]


@pytest.mark.skipif(
    not datasets.is_available(demo.DATASET_ID),
    reason=(
        "real EB3 source not cached; run `python -m mtrack.datasets fetch "
        f"{demo.DATASET_ID}`"
    ),
)
def test_real_kymograph_builder_reproduces_committed_bytes(tmp_path):
    rebuilt = tmp_path / "eb3-kymograph-1"
    repeated = tmp_path / "eb3-kymograph-2"
    demo.build_demo(rebuilt)
    demo.build_demo(repeated)
    for name in (demo.RECORD_NAME, demo.HTML_NAME, demo.MANIFEST_NAME):
        assert (rebuilt / name).read_bytes() == (repeated / name).read_bytes(), (
            f"two live EB3 demo rebuilds produced different {name} bytes"
        )

    _assert_live_artifact_invariants(rebuilt)
    _assert_cross_stack_semantics(rebuilt)

    committed_document = read_document(EXAMPLE / demo.RECORD_NAME)
    fresh_document = read_document(rebuilt / demo.RECORD_NAME)
    reason = recording_stack_skip_reason(
        None,
        "the real-EB3 demo",
        recorded_execution=committed_document["params"]["execution"],
        fresh_execution=fresh_document["params"]["execution"],
    )
    if reason is not None:
        pytest.skip(reason)
    for name in (demo.RECORD_NAME, demo.HTML_NAME, demo.MANIFEST_NAME):
        assert (rebuilt / name).read_bytes() == (EXAMPLE / name).read_bytes()

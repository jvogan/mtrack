"""Regression checks for the committed simulated region-context demo.

``examples/demo/region-context/`` is the region workbench a fresh clone can
open. It embeds its own copy of the page template, so a template or analysis
change reaches it only when someone reruns the generator. Two checks:

* ``test_committed_demo_is_consistent_and_current`` reads the committed files
  only. It ties the manifest hashes, the embedded report, the standalone report
  and the template identity together, and is never skipped.
* ``test_builder_reproduces_committed_demo`` rebuilds the directory twice in a
  temporary directory. Both rebuilds must match byte for byte. The committed
  copy must come from the same mtrack source tree and parameter profile; on the
  same dependency stack it must also match byte for byte.

Expected values come from the committed manifest, not from literals here, so
regenerating the demo after an analysis change keeps this test valid.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import math
import re
from pathlib import Path

import pytest

from mtrack import region_viewer

from _artifact_stack import recording_stack_skip_reason


REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "examples" / "demo" / "region-context"
_SPEC = importlib.util.spec_from_file_location(
    "demo_region_context", REPO_ROOT / "scripts" / "demo_region_context.py"
)
demo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(demo)

CONTENT_FILES = (demo.HTML_NAME, demo.REPORT_NAME, demo.README_NAME)
ALL_FILES = CONTENT_FILES + (demo.MANIFEST_NAME,)
REGENERATE = f"Regenerate with `{demo.REPRODUCE}` and commit the result."


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(directory: Path) -> dict:
    return json.loads((directory / demo.MANIFEST_NAME).read_text(encoding="utf-8"))


def _report(directory: Path) -> dict:
    return json.loads((directory / demo.REPORT_NAME).read_text(encoding="utf-8"))


def _page(directory: Path) -> tuple[str, str, dict]:
    html = (directory / demo.HTML_NAME).read_text(encoding="utf-8")
    raw = re.search(
        r'<script id="mtrack-region-data" type="application/json">(.*?)</script>', html, re.S
    )
    assert raw is not None, f"no embedded region payload in {directory / demo.HTML_NAME}"
    return html, raw.group(1), json.loads(raw.group(1))


def _meta(html: str, name: str) -> str:
    match = re.search(rf'<meta name="{re.escape(name)}" content="([^"]*)">', html)
    assert match is not None, f"no {name} meta tag"
    return match.group(1)


def _assert_close(actual, expected, where="$"):
    """Equal structure and integers; floats equal to 1e-9 relative."""
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        assert math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-12), where
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys(), where
        for key in expected:
            _assert_close(actual[key], expected[key], f"{where}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), where
        for index, (left, right) in enumerate(zip(actual, expected)):
            _assert_close(left, right, f"{where}[{index}]")
    else:
        assert actual == expected, where


def _scientific_manifest(manifest: dict) -> dict:
    stripped = copy.deepcopy(manifest)
    stripped["execution"] = "<runtime stack is recorded, not scientific input>"
    stripped["files"] = "<sizes checked against each artifact>"
    stripped["file_sha256"] = "<hashes checked against each artifact>"
    return stripped


def _assert_self_consistent(directory: Path) -> None:
    manifest = _manifest(directory)
    assert set(manifest["files"]) == set(CONTENT_FILES)
    for name, byte_count in manifest["files"].items():
        path = directory / name
        assert path.stat().st_size == byte_count, f"{name} size differs from the manifest"
        assert _sha256(path) == manifest["file_sha256"][name], f"{name} hash differs from the manifest"
    html, raw, payload = _page(directory)
    report = _report(directory)
    assert payload["report"] == report, "the page and the standalone report disagree"
    assert _meta(html, "mtrack-payload-sha256") == hashlib.sha256(raw.encode()).hexdigest()
    assert _meta(html, "mtrack-region-viewer-template-sha256") == manifest["viewer"]["template_sha256"]
    assert f'data-theme="{manifest["viewer"]["theme"]}"' in html
    assert report["report_id"] == manifest["regions"]["report_id"]
    assert report["source_result_id"] == manifest["tracking"]["result_id"]
    assert report["labels"]["sha256"] == manifest["regions"]["label_sha256"]
    assert report["summary"]["track_status_counts"] == manifest["regions"]["track_status_counts"]
    assert payload["title"] == manifest["viewer"]["title"]


def test_committed_demo_is_consistent_and_current():
    _assert_self_consistent(EXAMPLE)
    manifest = _manifest(EXAMPLE)
    html, _, payload = _page(EXAMPLE)
    report = payload["report"]

    assert manifest["viewer"]["template_sha256"] == region_viewer.template_sha256(), (
        "examples/demo/region-context/ embeds an older region-viewer template than "
        "python/src/mtrack/_region_viewer.html. " + REGENERATE
    )
    # The demo states what it is in its own data, not only in the README.
    assert manifest["reproduce"] == demo.REPRODUCE
    assert manifest["generator"] == "scripts/demo_region_context.py"
    assert manifest["source"]["kind"] == "simulated"
    assert manifest["what_this_does_not_establish"]
    assert any("No segmentation model" in line for line in manifest["what_this_does_not_establish"])
    assert report["schema"] == "mtrack.regions.v1"
    assert report["provenance"] == demo.PROVENANCE
    assert "simulated" in report["provenance"]["review_status"]
    assert report["labels"]["axes"] == "YX"
    assert payload["calibration"]["pixel_size_um"] == demo.SIMULATION["pixel_size_um"]
    assert payload["calibration"]["frame_interval_s"] == demo.SIMULATION["frame_interval_s"]
    assert [r["name"] for r in report["regions"]] == list(demo.NAMES.values())
    # The page is a usable example of every track status it explains.
    counts = report["summary"]["track_status_counts"]
    assert all(counts[status] > 0 for status in ("stable", "crossing", "mixed")), counts
    assert all(r["stable_track_ids"] for r in report["regions"])
    assert payload["kymographs"], "no stable track received a kymograph preview"
    # Small enough to commit and to open inside an artifact panel.
    assert manifest["files"][demo.HTML_NAME] < 600_000

    readme = (EXAMPLE / demo.README_NAME).read_text(encoding="utf-8")
    assert "No segmentation model ran" in readme
    assert demo.REPRODUCE in readme
    assert "http://" not in html and "https://" not in html


def test_builder_reproduces_committed_demo(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    demo.build_demo(first)
    demo.build_demo(second)
    for name in ALL_FILES:
        assert (first / name).read_bytes() == (second / name).read_bytes(), (
            f"two rebuilds of the region-context demo produced different {name} bytes"
        )
    _assert_self_consistent(first)

    committed, fresh = _manifest(EXAMPLE), _manifest(first)
    try:
        reason = recording_stack_skip_reason(
            None,
            "the region-context demo",
            recorded_execution=committed["execution"],
            fresh_execution=fresh["execution"],
        )
    except AssertionError as error:
        raise AssertionError(f"{error}\n{REGENERATE}") from None

    _assert_close(_report(first), _report(EXAMPLE))
    _assert_close(_scientific_manifest(fresh), _scientific_manifest(committed))
    if reason is not None:
        pytest.skip(reason)
    for name in ALL_FILES:
        assert (first / name).read_bytes() == (EXAMPLE / name).read_bytes(), (
            f"examples/demo/region-context/{name} is not what the generator now "
            f"produces. {REGENERATE}"
        )

"""Regression checks for the committed viewer demo, `examples/viewer-demo.html`.

That file is what a new user opens from a clone. It embeds its own copy of the
viewer bundle, so a source change reaches it only when `viewer/make_demo.py`
runs again. `make_demo.py` pins `Result.generated_at` to
`make_demo.GENERATED_AT`, as `scripts/demo_eb3_kymograph.py` pins its own, so
two runs of the same code give the same bytes.

Two checks:

* `test_committed_viewer_demo_is_current` reads the build hash and the pinned
  time out of the committed file; it is cheap enough never to be skipped.
* `test_viewer_demo_builder_reproduces_committed_bytes` regenerates the page
  and compares every byte. It is the slower one, and it makes the cheap check
  trustworthy: without it, matching hashes could still hide a generator whose
  output drifts from run to run.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "viewer"))

from mtrack import _viewer_assets  # noqa: E402
import make_demo  # noqa: E402
from _artifact_stack import recording_stack_skip_reason  # noqa: E402

DEMO = REPO_ROOT / "examples" / "viewer-demo.html"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_builder(path: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "python" / "src")
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "viewer" / "make_demo.py"), "--out", str(path)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(
            "viewer/make_demo.py failed:\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )


def _bundle(path: Path) -> tuple[str, dict]:
    html = path.read_text(encoding="utf-8")
    build = re.search(r'name="mtrack-build" content="([0-9a-f]+)"', html)
    assert build is not None, f"no mtrack-build meta tag in {path}"
    embedded = re.search(
        r'<script type="application/json" id="mtrack-bundle">(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert embedded is not None, f"no embedded mtrack bundle in {path}"
    return build.group(1), json.loads(embedded.group(1))


def _assert_cross_stack_semantics(rebuilt: Path) -> None:
    live_build, live = _bundle(rebuilt)
    committed_build, committed = _bundle(DEMO)
    assert live_build == committed_build == _viewer_assets.BUILD_HASH
    assert live["schema"] == "mtrack.viewer.v1"
    assert live["result"]["schema"] == "mtrack.result.v1"
    assert live["result"]["generated_at"] == make_demo.GENERATED_AT
    result = live["result"]
    assert result["summary"]["dynamics"]["comet_mode"] is False
    assert result["params"]["dynamics"]["comet_mode"] is False
    assert result["qc"]["comet_mode"] is False
    assert result["summary"]["dynamics"]["n_segments"] > 0

    for location in (("movie",), ("result", "params", "viewer")):
        left = live
        right = committed
        for key in location:
            left = left[key]
            right = right[key]
        assert left["contrast"]["lo"] == pytest.approx(
            right["contrast"]["lo"], rel=0.0, abs=1e-4
        )
        assert left["contrast"]["hi"] == pytest.approx(
            right["contrast"]["hi"], rel=0.0, abs=1e-4
        )

    live_semantics = copy.deepcopy(live)
    committed_semantics = copy.deepcopy(committed)
    for bundle in (live_semantics, committed_semantics):
        bundle["movie"]["sheets"] = "<codec bytes are stack-specific>"
        bundle["movie"]["bytes"] = "<codec byte count is stack-specific>"
        bundle["movie"]["contrast"] = "<contrast compared numerically>"
        viewer_params = bundle["result"]["params"]["viewer"]
        viewer_params["bytes"] = "<codec byte count is stack-specific>"
        viewer_params["contrast"] = "<contrast compared numerically>"
        bundle["result"]["params"]["execution"] = (
            "<runtime stack is recorded, not scientific input>"
        )
    assert live_semantics == committed_semantics


def test_committed_viewer_demo_is_current():
    """The committed artifact carries the bundle the source builds today."""
    html = DEMO.read_text(encoding="utf-8", errors="replace")

    build = re.search(r'name="mtrack-build" content="([0-9a-f]+)"', html)
    assert build is not None, "no mtrack-build meta tag in examples/viewer-demo.html"
    assert build.group(1) == _viewer_assets.BUILD_HASH, (
        "examples/viewer-demo.html embeds viewer bundle "
        f"{build.group(1)} but the source builds {_viewer_assets.BUILD_HASH}. "
        "Anyone opening the committed demo is running older code than the repo. "
        "Rebuild with `node viewer/build.mjs`, then regenerate with "
        "`PYTHONPATH=python/src python viewer/make_demo.py`."
    )

    # The pinned time. A wall-clock time would make the byte test below fail
    # for a reason unrelated to the demo; this assertion names that cause.
    assert f'"generated_at":"{make_demo.GENERATED_AT}"' in html, (
        "examples/viewer-demo.html does not carry make_demo.GENERATED_AT "
        f"({make_demo.GENERATED_AT}). Either the demo predates the pin or "
        "`Result.generated_at` is being stamped from the wall clock again."
    )


def test_viewer_demo_builder_reproduces_committed_bytes(tmp_path):
    """Supported dependency stacks reproduce the committed artifact exactly."""
    rebuilt = tmp_path / "viewer-demo-1.html"
    repeated = tmp_path / "viewer-demo-2.html"
    _run_builder(rebuilt)
    _run_builder(repeated)

    assert rebuilt.read_bytes() == repeated.read_bytes(), (
        "two fresh viewer/make_demo.py processes produced different bytes"
    )
    _assert_cross_stack_semantics(rebuilt)

    _, fresh_bundle = _bundle(rebuilt)
    _, committed_bundle = _bundle(DEMO)
    reason = recording_stack_skip_reason(
        None,
        "the viewer demo",
        recorded_execution=committed_bundle["result"]["params"]["execution"],
        fresh_execution=fresh_bundle["result"]["params"]["execution"],
    )
    if reason is not None:
        pytest.skip(reason)

    if rebuilt.read_bytes() != DEMO.read_bytes():
        raise AssertionError(
            "examples/viewer-demo.html is not what viewer/make_demo.py now "
            f"produces (committed {_sha256(DEMO)[:16]}, rebuilt "
            f"{_sha256(rebuilt)[:16]}). If the difference is intended, "
            "regenerate the committed file in the same commit as the change "
            "that caused it."
        )


@pytest.mark.parametrize("comet_mode", [False, True])
def test_viewer_demo_statistics_are_the_ones_the_core_computes(comet_mode):
    """The demo page shows the statistics `mtrack.dynamics` computes for its tables.

    Each statistic must equal what `compute_summary` returns for the same
    tracks, so the page shows no event rate that an analysis did not produce.
    """
    from mtrack.dynamics import compute_summary

    result = make_demo.build_result(120, 384, 46, 20260724, False, comet_mode)
    core = compute_summary(
        result.points,
        result.track_stats,
        result.segments,
        result.calib,
        comet_mode=comet_mode,
        n_frames=120,
        shape_yx=(384, 384),
        min_track_length_frames=5,
        max_gap_frames=2,
    )
    keys = (
        "catastrophe_freq_per_min",
        "catastrophe_freq_per_um",
        "rescue_freq_per_min",
        "dynamicity_um_min",
        "percent_time",
        "transition_counts",
        "growth_rate_um_min",
        "shrink_rate_um_min",
    )
    differ = {}
    for key in keys:
        shown = json.dumps(result.summary.get(key), sort_keys=True, default=repr)
        computed = json.dumps(core.get(key), sort_keys=True, default=repr)
        if shown != computed:
            differ[key] = f"demo {shown} but the core computes {computed}"
    assert not differ, "the demo summary is not the core's:\n" + "\n".join(
        f"  {key}: {why}" for key, why in differ.items()
    )

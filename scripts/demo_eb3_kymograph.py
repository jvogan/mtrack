#!/usr/bin/env python
"""Build a real-data kymograph review artifact from registered EB3 pixels.

Run after fetching the verified source:

    PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
      zenodo-4501412-eb3-timelapse
    PYTHONPATH=python/src .venv/bin/python scripts/demo_eb3_kymograph.py

The selected ROI is a fixed face-validity example, not an annotation or
ground-truth trajectory.  The output intentionally contains no measurement:
the reviewer must confirm the biological direction and draw a visible streak.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "python" / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "python" / "src"))

import mtrack  # noqa: E402
from mtrack import datasets  # noqa: E402


DATASET_ID = "zenodo-4501412-eb3-timelapse"
SOURCE_SHA256 = "4bd3f89107c9687d4584af1fb64ba726ffe6d3e9ff8f0f102626ef84adaeae82"
DOI = "10.5281/zenodo.4501412"
ATTRIBUTION_FOOTER_HTML = f"""<footer id="mtrack-publication-attribution" style="box-sizing:border-box;max-width:1400px;margin:1.5rem auto 0;padding:0.9rem 1rem;border-top:1px solid var(--mt-line,#a9b9b4);color:var(--mt-ink-2,#41534f);font:var(--mt-t-ui,14px)/1.5 var(--mt-font,system-ui,sans-serif);background:var(--mt-surface,#f6f9f8)">
  <p style="margin:0 0 .35rem"><cite>Example data from timelapse fluorescence imaging experiments</cite> by E.K. Mahlandt, J.J.G. Arts, and J. Goedhart. <a href="https://doi.org/{DOI}" style="display:inline-flex;align-items:center;min-height:24px;color:var(--mt-ink,inherit);text-underline-offset:2px">DOI {DOI}</a>. Licensed <a href="https://creativecommons.org/licenses/by/4.0/" style="display:inline-flex;align-items:center;min-height:24px;color:var(--mt-ink,inherit);text-underline-offset:2px">CC BY 4.0</a>.</p>
  <p style="margin:0">mtrack maximum-projected frames 0–58 and sampled intensities along a fixed three-pixel-wide line. The source creators do not endorse this adaptation.</p>
</footer>"""
FRAME_STOP = 59  # source frames 0..58, before the inferred comet-count collapse
ROI_YX = ((260.0, 285.0), (430.0, 465.0))
WIDTH_PX = 3.0
STEP_PX = 1.0
GENERATED_AT = "2026-07-29T00:00:00Z"
OUTPUT_DIR = REPO_ROOT / "examples" / "demo" / "eb3-kymograph"
RECORD_NAME = "eb3-growth-review.kymograph.json"
HTML_NAME = "eb3-growth-review.kymograph.html"
MANIFEST_NAME = "manifest.json"
FETCH_COMMAND = (
    "PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch "
    f"{DATASET_ID}"
)


class DemoInvariantError(RuntimeError):
    """A registered premise or generated-artifact claim no longer holds."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_registry_entry(entry: dict[str, Any]) -> None:
    expected = {
        "doi": DOI,
        "licence": "CC-BY-4.0",
        "licence_tier": "permissive",
        "sha256": SOURCE_SHA256,
        "bytes": 33_396_000,
        "n_frames": 127,
        "shape_yx": [512, 512],
        "dtype": "uint8",
    }
    failures = [
        f"{key}: expected {want!r}, got {entry.get(key)!r}"
        for key, want in expected.items()
        if entry.get(key) != want
    ]
    if not datasets.may_redistribute(entry):
        failures.append(
            "the registry no longer permits redistribution; derived pixels "
            "must not be written under examples/"
        )
    if entry.get("movie") != {
        "kind": "file",
        "path": "eb3_timelapse.tif",
    }:
        failures.append(f"unexpected movie block: {entry.get('movie')!r}")
    calibration = entry.get("calibration") or {}
    for key, expected_value in (
        ("pixel_size_um", 0.26666673777779676),
        ("frame_interval_s", 10.000061988830566),
    ):
        actual = calibration.get(key)
        if not isinstance(actual, (int, float)) or not math.isclose(
            float(actual), expected_value, rel_tol=0.0, abs_tol=1e-12
        ):
            failures.append(
                f"calibration {key}: expected {expected_value!r}, got {actual!r}"
            )
    if calibration.get("source") != "metadata":
        failures.append(
            "registered calibration is no longer attributed to file metadata"
        )
    if failures:
        raise DemoInvariantError(
            "registered EB3 source no longer matches the demo:\n  - "
            + "\n  - ".join(failures)
        )


def _load_movie(entry: dict[str, Any]) -> Any:
    if not datasets.is_available(DATASET_ID):
        raise DemoInvariantError(
            f"Registered movie {DATASET_ID!r} is not cached.\n"
            "Fetch and verify it with exactly:\n"
            f"  {FETCH_COMMAND}\n"
            "The source TIFF remains gitignored."
        )
    source_path = datasets.local_path(DATASET_ID)
    datasets.verify_file(source_path, entry)
    movie = mtrack.load_movie(source_path, frame_range=(0, FRAME_STOP))

    failures: list[str] = []
    if tuple(movie.frames.shape) != (FRAME_STOP, 512, 512):
        failures.append(
            f"loaded shape: expected {(FRAME_STOP, 512, 512)}, "
            f"got {movie.frames.shape}"
        )
    if str(movie.frames.dtype) != "float32":
        failures.append(
            f"loaded dtype: expected normalized float32, got {movie.frames.dtype}"
        )
    if movie.meta.sha256 != SOURCE_SHA256:
        failures.append(
            f"loaded source digest: expected {SOURCE_SHA256}, "
            f"got {movie.meta.sha256!r}"
        )
    if movie.calib.pixel_size_source != "metadata":
        failures.append(
            "pixel-size provenance is no longer metadata: "
            f"{movie.calib.pixel_size_source!r}"
        )
    if movie.calib.frame_interval_source != "metadata":
        failures.append(
            "frame-interval provenance is no longer metadata: "
            f"{movie.calib.frame_interval_source!r}"
        )
    if failures:
        raise DemoInvariantError(
            "loaded EB3 source no longer matches the demo:\n  - "
            + "\n  - ".join(failures)
        )

    # A distributable artifact should not contain one developer's absolute
    # cache path. The filename, registered dataset ID in the adjacent manifest,
    # and verified source digest remain authoritative.
    movie.meta.path = None
    return movie


def _build_record(movie: Any) -> dict[str, Any]:
    document = mtrack.build_kymograph_document(
        movie,
        mode="line",
        line_yx=ROI_YX,
        line_review_status="proposed",
        width_px=WIDTH_PX,
        step_px=STEP_PX,
        interpolation="linear",
        reduce="mean",
        projection="max",
        marker_mode="comet",
        observed_end="plus",
        growth_direction="unknown",
        generated_at=GENERATED_AT,
    )
    document["rois"][0]["label"] = (
        "EB3 UI ROI — 10 s cadence (undersampled)"
    )
    return mtrack.validate_kymograph_document(document)


def _manifest(
    entry: dict[str, Any],
    movie: Any,
    document: dict[str, Any],
    record_bytes: bytes,
    html_bytes: bytes,
) -> dict[str, Any]:
    conversion = (
        float(movie.calib.pixel_size_um)
        * 60.0
        / float(movie.calib.frame_interval_s)
    )
    return {
        "note": (
            "Real EB3-GFP kymograph for face-validating the review workflow. "
            "The fixed line was chosen because it crosses visible diagonal "
            "comet streaks; it is not an annotation, a benchmark target, or "
            "ground truth."
        ),
        "what_it_shows": (
            "A calibrated source projection and the raw loaded intensities "
            "sampled along one fixed line during source frames 0-58. The record "
            "contains no measurement and leaves growth direction unknown for "
            "the reviewer to establish."
        ),
        "scientific_scope": {
            "marker": "EB3 comet",
            "supported_classification": (
                "visible growth streak for UI inspection only"
            ),
            "not_supported": (
                "Comet disappearance cannot identify catastrophe, shrinkage, "
                "pause, rescue, bleaching, focal-plane loss, or tracking loss."
            ),
            "measurement_state": "image_only; zero saved measurements",
            "rate_formula": (
                "slope_px_per_frame * pixel_size_um * 60 / frame_interval_s"
            ),
            "rate_conversion_um_min_per_px_frame": conversion,
            "rate_status": (
                "The conversion is calibrated arithmetic, not a validated "
                "publishable rate for this movie."
            ),
            "sampling_limitations": {
                "frame_interval_s": float(movie.calib.frame_interval_s),
                "plus_tip_tested_regime_s": [0.5, 2.0],
                "cadence_verdict": (
                    "About 10 s/frame is five times slower than the 2 s upper "
                    "edge of the documented plusTipTracker tested regime, so "
                    "fast growth is temporally undersampled."
                ),
                "pixel_size_um": float(movie.calib.pixel_size_um),
                "spatial_verdict": (
                    "0.267 µm/px is above the ~0.250 µm/px error threshold in "
                    "docs/SCIENCE.md for quantitative microtubule tracking."
                ),
                "allowed_use": (
                    "Exercise projection/ROI/kymograph rendering, direction "
                    "review, endpoint authoring, provenance and rate-unit "
                    "arithmetic only; do not report a biological growth rate "
                    "from this example."
                ),
            },
            "direction": (
                "unknown in the source record; confirm start→end or end→start "
                "against the projection before classifying a streak"
            ),
            "evaluation_claim": (
                "None. The ROI was selected for an interpretable UI example, "
                "so this artifact must not be used to estimate detection, "
                "tracking, segmentation, or rate-recovery accuracy."
            ),
        },
        "source": {
            "dataset_id": DATASET_ID,
            "name": entry["name"],
            "doi": entry["doi"],
            "source_record": f"https://doi.org/{entry['doi']}",
            "licence": entry["licence"],
            "licence_tier": entry["licence_tier"],
            "licence_source": entry["licence_source"],
            "creators": [
                "Mahlandt, E.K.",
                "Arts, J.J.G.",
                "Goedhart, J",
            ],
            "attribution": entry["attribution"],
            "modifications": (
                "mtrack loaded source frames 0-58, maximum-projected those "
                "frames for display, sampled a 3-pixel-wide fixed line into "
                "float32 kymograph intensities, and packaged the record and "
                "self-contained HTML with visible source attribution. These "
                "derivatives are not endorsed by the source creators."
            ),
            "sha256": entry["sha256"],
            "bytes": entry["bytes"],
            "frames_in_registered_movie": entry["n_frames"],
            "frames_sampled": [0, FRAME_STOP - 1],
            "shape_yx": entry["shape_yx"],
            "dtype": entry["dtype"],
            "calibration": entry["calibration"],
        },
        "roi": {
            "vertices_yx": [list(point) for point in ROI_YX],
            "width_px": WIDTH_PX,
            "step_px": STEP_PX,
            "selection": (
                "Fixed manual face-validity ROI, recorded in source-image [y,x] "
                "pixels. It was visually chosen once for clear streaks and is "
                "not selected by or scored against the measurements."
            ),
            "intensity_sha256": document["rois"][0]["sampling"][
                "intensity_sha256"
            ],
        },
        "derived_artifact_policy": {
            "redistributable": True,
            "basis": (
                "The registered input is CC-BY-4.0 and "
                "mtrack.datasets.may_redistribute(entry) is true."
            ),
            "attribution_location": "this manifest and the standalone HTML footer",
            "restricted_input_rule": (
                "Kymograph JSON/HTML contain pixel-derived imagery and sampled "
                "intensities. For policy, noncommercial, or unknown registry "
                "tiers, write them only to gitignored out/ and do not commit or "
                "redistribute them."
            ),
        },
        "reproduce": (
            f"{FETCH_COMMAND} && "
            "PYTHONPATH=python/src .venv/bin/python "
            "scripts/demo_eb3_kymograph.py"
        ),
        "tool": "scripts/demo_eb3_kymograph.py",
        "kymograph_id": document["kymograph_id"],
        "runtime": {
            "source_tiff_committed": False,
            "network": (
                "Only the explicit registry fetch may use the network. The "
                "builder verifies the cached byte count, magic number and "
                "SHA-256 before reading pixels."
            ),
        },
        "files": {
            RECORD_NAME: len(record_bytes),
            HTML_NAME: len(html_bytes),
        },
        "file_sha256": {
            RECORD_NAME: _sha256(record_bytes),
            HTML_NAME: _sha256(html_bytes),
        },
    }


def build_demo(output_dir: Path = OUTPUT_DIR) -> dict[str, Any]:
    entry = datasets.get_dataset(DATASET_ID)
    _verify_registry_entry(entry)
    movie = _load_movie(entry)
    document = _build_record(movie)

    output_dir.mkdir(parents=True, exist_ok=True)
    record_path = output_dir / RECORD_NAME
    html_path = output_dir / HTML_NAME
    mtrack.write_kymograph_document(
        document, record_path, overwrite=True, indent=1
    )
    mtrack.write_kymograph_html(document, html_path, overwrite=True)
    html = html_path.read_text(encoding="utf-8")
    html_start, closing_body, html_end = html.rpartition("</body>")
    if not closing_body:
        raise DemoInvariantError("generated kymograph HTML has no </body> tag")
    html_path.write_text(
        html_start + ATTRIBUTION_FOOTER_HTML + "\n" + closing_body + html_end,
        encoding="utf-8",
    )
    record_bytes = record_path.read_bytes()
    html_bytes = html_path.read_bytes()
    manifest = _manifest(
        entry, movie, document, record_bytes, html_bytes
    )
    manifest_path = output_dir / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate the real calibrated EB3 kymograph review artifact and "
            "its provenance manifest."
        )
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=OUTPUT_DIR,
        help="destination (default: examples/demo/eb3-kymograph)",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    manifest = build_demo(args.output_dir)
    print("REAL EB3 KYMOGRAPH REVIEW DEMO")
    print(f"  Dataset: {DATASET_ID} (verified CC-BY-4.0)")
    print(f"  Frames: 0-{FRAME_STOP - 1}; ROI [y,x]: {ROI_YX}")
    print("  State: no measurement; biological direction requires review")
    for name, size in manifest["files"].items():
        digest = manifest["file_sha256"][name]
        print(f"  Wrote {args.output_dir / name} ({size} bytes, sha256={digest})")
    print(f"  Wrote {args.output_dir / MANIFEST_NAME}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

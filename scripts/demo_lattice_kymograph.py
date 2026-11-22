#!/usr/bin/env python
"""Build a publication-data lattice kymograph review artifact.

Run after fetching the pinned eLife supplementary video:

    curl -L --fail --silent --show-error \
      -o data/elife-51992-video1.mp4 \
      'https://static-movie-usa.glencoesoftware.com/mp4/10.7554/105/7f92cecc668d3938c94c1f2d40b8355aa8d31367/elife-51992-video1.mp4'
    PYTHONPATH=python/src .venv/bin/python scripts/demo_lattice_kymograph.py

The record is an image-only review proposal. It stores no measurements and
leaves the biological end and direction for a reviewer to establish.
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


DATASET_ID = "elife-51992-video1"
SOURCE_FILENAME = "elife-51992-video1.mp4"
SOURCE_URL = (
    "https://static-movie-usa.glencoesoftware.com/mp4/10.7554/105/"
    "7f92cecc668d3938c94c1f2d40b8355aa8d31367/"
    "elife-51992-video1.mp4"
)
SOURCE_BYTES = 1_356_202
SOURCE_SHA256 = "33c99677c305aa46d8aaefe1d8716fbfdab2cc2e1a9751ffa28dd4bee8ed58bb"
DOI = "10.7554/eLife.51992"
ARTICLE_URL = f"https://doi.org/{DOI}"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
# Author list of the source article, in the "Family, Initials" form the other
# attributed demo manifests use.
CREATORS = (
    "Roostalu, J.",
    "Thomas, C.",
    "Cade, N.I.",
    "Kunzelmann, S.",
    "Taylor, I.A.",
    "Surrey, T.",
)

# The article's burned-in scale bar reads 5 µm and spans 47 pixels in the
# verified decoded video. This is an approximate, user-derived spatial scale.
SCALE_BAR_UM = 5.0
SCALE_BAR_PX = 47.0
PIXEL_SIZE_UM = SCALE_BAR_UM / SCALE_BAR_PX

# The source movie's timer advances by nonuniform amounts between frames. Its
# 30 fps MP4 rate is delivery playback, not the acquisition interval, so time
# remains in frames and no physical rate is produced.
N_FRAMES = 97
HEIGHT_PX = 350
WIDTH_PX = 352
DELIVERY_FPS = 30.0
# The proposed line follows the isolated down-right arm past the bright central
# junction in source frames 30 and 60. Its endpoint extends past the visible
# frame-60 excursion; frame 96 has no clearly visible distal arm. The manually
# chosen 5 px band tolerates the filament width and lossy source rendering.
ROI_YX = ((86.0, 180.0), (124.0, 250.0))
ROI_WIDTH_PX = 5.0
ROI_STEP_PX = 1.0
GENERATED_AT = "2026-10-23T00:00:00Z"

ATTRIBUTION_FOOTER_HTML = """<footer id="mtrack-publication-attribution" style="box-sizing:border-box;max-width:1400px;margin:1.5rem auto 0;padding:0.9rem 1rem;border-top:1px solid var(--mt-line,#a9b9b4);color:var(--mt-ink-2,#41534f);font:var(--mt-t-ui,14px)/1.5 var(--mt-font,system-ui,sans-serif);background:var(--mt-surface,#f6f9f8)">
  <p style="margin:0 0 .35rem"><strong style="color:var(--mt-ink,inherit)">Source video:</strong> Roostalu et al. (2020), <cite>eLife</cite> 9:e51992, Video 1. <a href="https://doi.org/10.7554/eLife.51992" style="display:inline-flex;align-items:center;min-height:24px;color:var(--mt-ink,inherit);text-underline-offset:2px">DOI 10.7554/eLife.51992</a>. Licensed <a href="https://creativecommons.org/licenses/by/4.0/" style="display:inline-flex;align-items:center;min-height:24px;color:var(--mt-ink,inherit);text-underline-offset:2px">CC BY 4.0</a>.</p>
  <p style="margin:0">Modified review derivative: grayscale sampling along one proposed fixed iSCAT lattice line. No end polarity, phase labels, or measurements are assigned. Not endorsed by the source authors.</p>
</footer>"""

OUTPUT_DIR = REPO_ROOT / "examples" / "demo" / "lattice-kymograph"
RECORD_NAME = "lattice-growth-review.kymograph.json"
HTML_NAME = "lattice-growth-review.kymograph.html"
MANIFEST_NAME = "manifest.json"
DEFAULT_SOURCE = REPO_ROOT / "data" / SOURCE_FILENAME
FETCH_COMMAND = (
    "curl -L --fail --silent --show-error "
    f"-o data/{SOURCE_FILENAME} '{SOURCE_URL}'"
)


class DemoInvariantError(RuntimeError):
    """A pinned publication source or generated-artifact claim no longer holds."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify_source(path: Path) -> None:
    if not path.is_file():
        raise DemoInvariantError(
            f"The pinned publication video is missing: {path}\n"
            "Fetch it with exactly:\n"
            f"  {FETCH_COMMAND}\n"
            "The downloaded source remains under gitignored data/."
        )
    failures: list[str] = []
    actual_bytes = path.stat().st_size
    if actual_bytes != SOURCE_BYTES:
        failures.append(
            f"byte count: expected {SOURCE_BYTES}, got {actual_bytes}"
        )
    actual_sha256 = _file_sha256(path)
    if actual_sha256 != SOURCE_SHA256:
        failures.append(
            f"SHA-256: expected {SOURCE_SHA256}, got {actual_sha256}"
        )
    if failures:
        raise DemoInvariantError(
            "The downloaded eLife video does not match the pinned source:\n  - "
            + "\n  - ".join(failures)
        )


def _load_movie(path: Path) -> Any:
    _verify_source(path)
    # The 5 µm / 47 px scale is read from the video's own overlay. No temporal
    # interval is supplied: the overlaid times vary between adjacent frames.
    movie = mtrack.load_movie(path, pixel_size_um=PIXEL_SIZE_UM)

    failures: list[str] = []
    if tuple(movie.frames.shape) != (N_FRAMES, HEIGHT_PX, WIDTH_PX):
        failures.append(
            f"loaded shape: expected {(N_FRAMES, HEIGHT_PX, WIDTH_PX)}, "
            f"got {movie.frames.shape}"
        )
    if movie.meta.sha256 != SOURCE_SHA256:
        failures.append(
            f"loaded source digest: expected {SOURCE_SHA256}, "
            f"got {movie.meta.sha256!r}"
        )
    if movie.calib.pixel_size_source != "user":
        failures.append(
            "scale-bar calibration provenance is no longer user-derived: "
            f"{movie.calib.pixel_size_source!r}"
        )
    if movie.calib.frame_interval_source != "assumed":
        failures.append(
            "the acquisition interval must remain uncalibrated; got "
            f"{movie.calib.frame_interval_source!r}"
        )
    if not math.isclose(
        movie.calib.pixel_size_um, PIXEL_SIZE_UM, rel_tol=0.0, abs_tol=1e-12
    ):
        failures.append(
            f"loaded pixel scale: expected {PIXEL_SIZE_UM}, "
            f"got {movie.calib.pixel_size_um}"
        )
    if failures:
        raise DemoInvariantError(
            "Loaded eLife video no longer matches the demo:\n  - "
            + "\n  - ".join(failures)
        )

    # The adjacent manifest records filename and digest. Do not serialize a
    # machine-specific absolute source path into the portable kymograph.
    movie.meta.path = None
    return movie


def _build_record(movie: Any) -> dict[str, Any]:
    document = mtrack.build_kymograph_document(
        movie,
        mode="line",
        line_yx=ROI_YX,
        line_review_status="proposed",
        width_px=ROI_WIDTH_PX,
        step_px=ROI_STEP_PX,
        interpolation="linear",
        reduce="mean",
        projection="max",
        marker_mode="lattice",
        observed_end="unknown",
        growth_direction="unknown",
        generated_at=GENERATED_AT,
    )
    document["rois"][0]["label"] = (
        "Proposed iSCAT lattice trace — inspect apparent end excursion"
    )
    return mtrack.validate_kymograph_document(document)


def _append_attribution_footer(html: str) -> str:
    """Keep source credit and derivative notice with a copied standalone page."""
    head, separator, tail = html.rpartition("</body>")
    if not separator:
        raise DemoInvariantError("generated kymograph HTML has no </body> tag")
    return head + ATTRIBUTION_FOOTER_HTML + "\n</body>" + tail


def _manifest(
    movie: Any,
    document: dict[str, Any],
    record_bytes: bytes,
    html_bytes: bytes,
) -> dict[str, Any]:
    return {
        "note": (
            "A real publication-video kymograph for reviewing continuously "
            "visible microtubule lattice contrast. The movie uses label-free "
            "iSCAT, not fluorescently labelled tubulin or EB comets."
        ),
        "what_it_shows": (
            "All 97 source frames of eLife Video 1, maximum-projected for the "
            "source view, and lossy-video grayscale intensities sampled along "
            "one fixed 5 px proposed line ROI from just beyond a persistent "
            "bright junction along the down-right filament arm to past its "
            "largest clearly visible extent. The record stores zero measurements."
        ),
        "scientific_scope": {
            "marker_mode": "lattice",
            "marker_semantics": (
                "The source video depicts unlabeled human wildtype tubulin "
                "microtubules by interference-scattering contrast (iSCAT). "
                "Here lattice means the continuously visible filament signal; "
                "it does not mean a fluorescent tubulin label."
            ),
            "supported_review": (
                "Review the apparent distal lattice excursion against the "
                "source frames before drawing or classifying any segment. The "
                "late loss of visible signal may reflect filament behavior or "
                "signal loss; this proposal does not decide between them."
            ),
            "measurement_state": "image_only; zero saved measurements",
            "direction": (
                "unknown in the source record; this ROI runs from just beyond "
                "a persistent bright junction toward a visible distal arm, but "
                "does not assign plus/minus polarity or phase"
            ),
            "temporal_calibration": {
                "frame_interval_s": None,
                "source": "assumed",
                "reason": (
                    "The MP4 reports 30 fps delivery playback, not acquisition "
                    "cadence. Burned-in timestamps advance nonuniformly between "
                    "adjacent frames, and mtrack's kymograph schema represents "
                    "uniform sampling only. The kymograph therefore uses source "
                    "frame units and reports no µm/min rate."
                ),
                "observed_burned_in_time": {
                    "frame_0": "01:00",
                    "frame_10": "01:44",
                    "frame_20": "02:34",
                    "frame_96": "08:54",
                },
                "delivery_frame_rate_fps": DELIVERY_FPS,
            },
            "intensity_limit": (
                "This is an 8-bit H.264 delivery video with contrast processing "
                "and burned-in text/scale overlays. Intensities are qualitative; "
                "do not use them for SNR, photometry, or quantitative rate fitting."
            ),
            "evaluation_claim": (
                "None. The fixed line was chosen by visual inspection for a "
                "face-validity review example, not as a benchmark or ground truth."
            ),
        },
        "source": {
            "dataset_id": DATASET_ID,
            "publication": (
                "Roostalu J, Thomas C, Cade NI, Kunzelmann S, Taylor IA, Surrey T. "
                "The speed of GTP hydrolysis determines GTP cap size and controls "
                "microtubule stability. eLife 9:e51992 (2020)."
            ),
            "doi": DOI,
            "publication_url": ARTICLE_URL,
            "source_record": ARTICLE_URL,
            "creators": list(CREATORS),
            "video_title": (
                "Video 1. Pure recombinant human wildtype tubulin polymerizes "
                "into dynamic microtubules."
            ),
            "video_description": (
                "iSCAT microscopy time-lapse of unlabeled microtubules growing "
                "in 12 µM human wildtype tubulin from immobilized stable seeds "
                "at 30 °C. The source states a 5 µm scale bar and displays time "
                "in min:s."
            ),
            "url": SOURCE_URL,
            "license": "CC BY 4.0",
            "license_url": LICENSE_URL,
            "license_source": (
                "The official eLife article page links Video 1 as a supplement "
                "and states that article content is under Creative Commons "
                "Attribution 4.0 unless otherwise noted; no video-specific "
                "restriction is displayed."
            ),
            "attribution": (
                "Roostalu et al. (2020), eLife 9:e51992, Video 1, "
                "https://doi.org/10.7554/eLife.51992, CC BY 4.0."
            ),
            "modifications": (
                "mtrack decoded the H.264 video to grayscale, maximum-projected "
                "the 97 frames for the source view, sampled a 5 px-wide line "
                "into float32 intensity rows, and packaged a kymograph record "
                "and self-contained HTML with visible source attribution. "
                "These derivatives are not endorsed by the source creators."
            ),
            "sha256": SOURCE_SHA256,
            "bytes": SOURCE_BYTES,
            "container": "MP4 / H.264",
            "decoded_rgb_dtype": "uint8",
            "frames_in_source_movie": N_FRAMES,
            "frames_sampled": [0, N_FRAMES - 1],
            "roi_inspection_frames": [0, 30, 60, 96],
            "n_frames_sampled": N_FRAMES,
            "shape_yx": [HEIGHT_PX, WIDTH_PX],
        },
        "calibration": {
            "pixel_size_um": PIXEL_SIZE_UM,
            "pixel_size_source": "user",
            "pixel_size_method": (
                f"Burned-in 5 µm scale bar measured as {SCALE_BAR_PX:g} px "
                "in the verified decoded video; used as an approximate "
                "scale-bar calibration, not file metadata."
            ),
            "frame_interval_s": None,
            "frame_interval_source": "assumed",
            "display_axes": {
                "distance": "µm (approximate scale-bar calibration)",
                "time": "frame",
                "rate": "µm/frame; no µm/min value",
            },
        },
        "roi": {
            "vertices_yx": [list(point) for point in ROI_YX],
            "width_px": ROI_WIDTH_PX,
            "step_px": ROI_STEP_PX,
            "selection": (
                "Fixed manual 5 px face-validity ROI along the down-right arm "
                "of the isolated upper filament, inspected at source frames "
                "0, 30, 60, and 96. The line starts just beyond the persistent "
                "bright junction and ends about 17 source pixels along the "
                "line beyond the "
                "largest clearly visible frame-60 extent. No clear distal arm "
                "is visible at frame 96; that loss may be biological or due to "
                "signal loss. The ROI is proposed, not an annotation, benchmark "
                "target, or ground truth."
            ),
            "review_status": "proposed",
            "growth_direction": "unknown",
            "intensity_sha256": document["rois"][0]["sampling"][
                "intensity_sha256"
            ],
        },
        "derived_artifact_policy": {
            "redistributable": True,
            "basis": (
                "The official eLife article page links the video supplement and "
                "states CC BY 4.0 for article content except where otherwise "
                "noted; no separate video restriction is displayed."
            ),
            "attribution_location": (
                "standalone HTML footer, this manifest, and README.md"
            ),
            "restricted_input_rule": (
                "This source is CC BY 4.0. Preserve attribution, the DOI and "
                "license links, and the modification notice in the HTML footer "
                "when sharing the derived record or HTML."
            ),
        },
        "reproduce": (
            f"{FETCH_COMMAND} && "
            "PYTHONPATH=python/src .venv/bin/python "
            "scripts/demo_lattice_kymograph.py"
        ),
        "video_backend_note": (
            "If the local mtrack video backend is unavailable, install the "
            "optional extra with: .venv/bin/python -m pip install -e 'python[video]'"
        ),
        "tool": "scripts/demo_lattice_kymograph.py",
        "kymograph_id": document["kymograph_id"],
        "runtime": {
            "source_video_committed": False,
            "network": (
                "Only the explicit curl command fetches the supplementary video. "
                "The builder requires the cached file and verifies its byte "
                "count and SHA-256 before reading pixels."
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


def build_demo(
    output_dir: Path = OUTPUT_DIR,
    source_path: Path = DEFAULT_SOURCE,
) -> dict[str, Any]:
    movie = _load_movie(source_path)
    document = _build_record(movie)

    output_dir.mkdir(parents=True, exist_ok=True)
    record_path = output_dir / RECORD_NAME
    html_path = output_dir / HTML_NAME
    mtrack.write_kymograph_document(
        document, record_path, overwrite=True, indent=1
    )
    mtrack.write_kymograph_html(document, html_path, overwrite=True)
    raw_html = html_path.read_text(encoding="utf-8")
    html_path.write_text(
        _append_attribution_footer(raw_html), encoding="utf-8"
    )
    record_bytes = record_path.read_bytes()
    html_bytes = html_path.read_bytes()
    manifest = _manifest(movie, document, record_bytes, html_bytes)
    (output_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate the eLife Video 1 lattice kymograph review artifact "
            "and its provenance manifest."
        )
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help=f"cached MP4 source (default: {DEFAULT_SOURCE})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=OUTPUT_DIR,
        help="destination (default: examples/demo/lattice-kymograph)",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    manifest = build_demo(args.output_dir, args.source)
    print("REAL LATTICE KYMOGRAPH REVIEW DEMO")
    print(f"  Source: {DATASET_ID} (eLife Video 1, CC BY 4.0)")
    print(
        f"  Frames: 0-{N_FRAMES - 1}; ROI [y,x]: "
        f"{[list(point) for point in ROI_YX]}"
    )
    print(
        "  Axes: µm (scale bar) × frame; temporal calibration unknown; "
        "no µm/min rate"
    )
    print("  State: proposed ROI; direction unknown; zero measurements")
    for name, size in manifest["files"].items():
        digest = manifest["file_sha256"][name]
        print(f"  Wrote {args.output_dir / name} ({size} bytes, sha256={digest})")
    print(f"  Wrote {args.output_dir / MANIFEST_NAME}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

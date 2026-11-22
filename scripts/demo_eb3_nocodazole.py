#!/usr/bin/env python
"""Build the real-EB3 nocodazole detection-collapse demo.

Run with no arguments:

    PYTHONPATH=python/src .venv/bin/python scripts/demo_eb3_nocodazole.py

The figure is deliberately detection-only.  A shuffled-frame negative control
showed that linking on this movie is largely artifactual, so no trajectory,
track marker, or track-derived quantity is drawn.  Panel times and detection
counts are calculated together from the same frame index.

The registered movie is real CC-BY-4.0 data and is intentionally absent from
git.  This script is offline by design: when the verified movie is not cached,
it stops and prints the exact registry fetch command instead of downloading or
inventing pixels.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
for import_root in (REPO_ROOT, REPO_ROOT / "python" / "src"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

# Matplotlib otherwise creates a randomly named fallback cache when the user's
# normal cache is not writable.  A stable temporary cache keeps reruns quiet
# without adding files outside this demo's owned repository paths.
os.environ.setdefault(
    "MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "mtrack-eb3-demo-mpl")
)

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from mtrack import cli, datasets  # noqa: E402
from scripts import detection_recall  # noqa: E402


DATASET_ID = "zenodo-4501412-eb3-timelapse"
ANALYSIS_FRAME_STOP = 91
PANEL_FRAMES = (40, 70)
OUTPUT_DIR = REPO_ROOT / "examples" / "demo" / "eb3-nocodazole"
STILL_NAME = "eb3-before-after.jpg"
MANIFEST_NAME = "manifest.json"
COMPANION_VIDEO_NAME = "drugresponse.mp4"
FETCH_COMMAND = (
    "PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch "
    f"{DATASET_ID}"
)
FIGURE_INCHES = (15.76, 10.48)
FIGURE_DPI = 100
JPEG_QUALITY = 90


class DemoInvariantError(RuntimeError):
    """A source or generated-artifact claim no longer matches reality."""


@dataclass(frozen=True)
class PanelMeasurement:
    """Everything printed or drawn for one panel, coupled to one frame."""

    frame: int
    time_min: float
    detection_count: int
    detections: Any


@dataclass(frozen=True)
class TransitionMeasurement:
    """Detection-count change point and the two stable regimes around it."""

    onset_frame: int
    onset_time_min: float
    pre_end_frame: int
    stable_post_start_frame: int
    pre_counts: np.ndarray
    post_counts: np.ndarray


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate the detection-only EB3 nocodazole before/after figure "
            "and its provenance manifest."
        )
    )
    return parser.parse_args()


def _verify_registry_entry(entry: dict[str, Any]) -> None:
    """Refuse to render when the registered premises no longer support it."""
    failures: list[str] = []
    if entry.get("id") != DATASET_ID:
        failures.append(f"dataset id changed: {entry.get('id')!r}")
    if entry.get("licence") != "CC-BY-4.0":
        failures.append(f"licence is not CC-BY-4.0: {entry.get('licence')!r}")
    if entry.get("licence_tier") != "permissive":
        failures.append(
            f"licence tier is not permissive: {entry.get('licence_tier')!r}"
        )
    if entry.get("ground_truth") is not None:
        failures.append("registry unexpectedly claims ground truth for this movie")

    shape = entry.get("shape_yx")
    if (
        not isinstance(shape, list)
        or len(shape) != 2
        or any(not isinstance(value, int) or value <= 0 for value in shape)
    ):
        failures.append(f"invalid registered frame shape: {shape!r}")
    if int(entry.get("n_frames") or 0) < ANALYSIS_FRAME_STOP:
        failures.append(
            "registered movie is shorter than the figure's analysis interval: "
            f"{entry.get('n_frames')!r} frames"
        )

    calibration = entry.get("calibration") or {}
    for key in ("pixel_size_um", "frame_interval_s"):
        value = calibration.get(key)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            failures.append(f"invalid registered calibration {key}: {value!r}")
    if calibration.get("source") != "metadata":
        failures.append(
            "calibration is no longer recorded as measured from file metadata: "
            f"{calibration.get('source')!r}"
        )
    if not entry.get("sha256"):
        failures.append("registered source has no SHA-256")

    if failures:
        raise DemoInvariantError(
            "registered EB3 source no longer matches the demo's claims:\n  - "
            + "\n  - ".join(failures)
        )


def _load_registered_movie(entry: dict[str, Any]) -> Any:
    if not datasets.is_available(DATASET_ID):
        raise DemoInvariantError(
            f"Registered movie {DATASET_ID!r} is not cached.\n"
            "Fetch it with exactly:\n"
            f"  {FETCH_COMMAND}\n"
            "The movie remains gitignored; only the rendered figure and manifest "
            "belong in the repository."
        )
    movie = datasets.load(
        DATASET_ID,
        fetch_if_missing=False,
        frame_range=(0, ANALYSIS_FRAME_STOP),
    )

    failures: list[str] = []
    expected_shape = (ANALYSIS_FRAME_STOP, *entry["shape_yx"])
    if tuple(movie.frames.shape) != expected_shape:
        failures.append(
            f"loaded shape: expected {expected_shape}, got {movie.frames.shape}"
        )
    if str(movie.frames.dtype) != "float32":
        failures.append(
            f"loaded dtype: expected normalized float32, got {movie.frames.dtype}"
        )
    if movie.meta.sha256 != entry["sha256"]:
        failures.append(
            "loaded source digest does not match the registry: "
            f"{movie.meta.sha256!r}"
        )
    registered_calibration = entry["calibration"]
    for key, actual in (
        ("pixel_size_um", movie.calib.pixel_size_um),
        ("frame_interval_s", movie.calib.frame_interval_s),
    ):
        expected = float(registered_calibration[key])
        if not math.isclose(float(actual), expected, rel_tol=0.0, abs_tol=1e-12):
            failures.append(
                f"loaded {key}: expected registered {expected!r}, got {actual!r}"
            )
    if failures:
        raise DemoInvariantError(
            "loaded EB3 movie no longer matches the registry:\n  - "
            + "\n  - ".join(failures)
        )
    return movie


def _detection_counts(result: Any, n_frames: int) -> np.ndarray:
    frames = result.detections["frame"].to_numpy(dtype=int)
    if frames.size == 0:
        raise DemoInvariantError("detector emitted no detections")
    if int(frames.min()) < 0 or int(frames.max()) >= n_frames:
        raise DemoInvariantError(
            "detection frame indices leave the analysed movie interval: "
            f"{int(frames.min())}..{int(frames.max())}"
        )
    return np.bincount(frames, minlength=n_frames)


def _measure_panel(result: Any, frame: int) -> PanelMeasurement:
    """Derive a panel's time and count together from exactly one frame index."""
    if not 0 <= frame < result.source.n_frames:
        raise DemoInvariantError(
            f"panel frame {frame} is outside 0..{result.source.n_frames - 1}"
        )
    detections = result.detections[result.detections["frame"] == frame]
    return PanelMeasurement(
        frame=frame,
        time_min=frame * float(result.calib.frame_interval_s) / 60.0,
        detection_count=int(len(detections)),
        detections=detections,
    )


def _measure_transition(
    counts: np.ndarray, frame_interval_s: float
) -> TransitionMeasurement:
    """Infer the marked interval from the detection trace itself.

    The onset is the target frame of the largest one-frame count drop.  The
    stable post-treatment regime starts at the first subsequent frame at or
    below the median of the post-onset tail.  This derives the pre/post windows
    from the same result series used by the plot.
    """
    if counts.size < 3:
        raise DemoInvariantError("too few frames to infer a treatment transition")
    onset = int(np.argmin(np.diff(counts)) + 1)
    post_median = float(np.median(counts[onset:]))
    stable_candidates = np.flatnonzero(counts[onset:] <= post_median)
    if stable_candidates.size == 0:
        raise DemoInvariantError("could not identify a stable post-treatment frame")
    stable_start = onset + int(stable_candidates[0])
    pre_end = onset - 1
    if stable_start <= onset:
        raise DemoInvariantError(
            "the inferred post-treatment regime has no transition interval"
        )
    pre_counts = counts[:onset]
    post_counts = counts[stable_start:]
    if pre_counts.size == 0 or post_counts.size == 0:
        raise DemoInvariantError("inferred pre/post detection regime is empty")
    if float(np.mean(pre_counts)) <= 2.0 * float(np.mean(post_counts)):
        raise DemoInvariantError(
            "the largest count drop no longer supports a detection-collapse demo"
        )
    return TransitionMeasurement(
        onset_frame=onset,
        onset_time_min=onset * float(frame_interval_s) / 60.0,
        pre_end_frame=pre_end,
        stable_post_start_frame=stable_start,
        pre_counts=pre_counts,
        post_counts=post_counts,
    )


def _stack_percentiles(
    frames: np.ndarray,
    lo_pct: float,
    hi_pct: float,
    max_samples: int = 4_000_000,
) -> tuple[float, float]:
    """Match the viewer's whole-stack percentile contrast calculation."""
    flat = frames.reshape(-1)
    finite = np.isfinite(flat)
    if not finite.all():
        flat = flat[finite]
    if flat.size == 0:
        return 0.0, 1.0
    if flat.size > max_samples:
        flat = flat[:: int(math.ceil(flat.size / max_samples))]
    lo = float(np.percentile(flat, lo_pct))
    hi = float(np.percentile(flat, hi_pct))
    if hi <= lo:
        return float(np.min(flat)), float(np.max(flat)) or 1.0
    return lo, hi


def _header_strings(
    before: PanelMeasurement,
    after: PanelMeasurement,
    transition: TransitionMeasurement,
    result: Any,
) -> tuple[str, str]:
    width = int(result.source.width_px)
    height = int(result.source.height_px)
    pixel_size = float(result.calib.pixel_size_um)
    return (
        f"BEFORE  {before.time_min:.1f} min  "
        f"{before.detection_count:,} detections  "
        f"{width}x{height} px @ {pixel_size:.4f} um/px",
        f"AFTER  {after.time_min:.1f} min  "
        f"{after.detection_count:,} detections   "
        f"detections drop at {transition.onset_time_min:.1f} min (drug time unrecorded)",
    )


def _render_still(
    result: Any,
    counts: np.ndarray,
    before: PanelMeasurement,
    after: PanelMeasurement,
    transition: TransitionMeasurement,
    out: Path,
) -> tuple[str, str]:
    if result.movie is None:
        raise DemoInvariantError("pipeline result did not retain display frames")

    bg = "#090b0f"
    fg = "#e8eaed"
    muted = "#b7bdc8"
    blue = "#3d9df5"
    orange = "#ff7a2f"
    grid = "#28303b"
    ring = "#e4e8ed"

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9,
            "text.color": fg,
            "axes.labelcolor": muted,
            "axes.edgecolor": "#505762",
            "xtick.color": muted,
            "ytick.color": muted,
        }
    )
    fig = plt.figure(figsize=FIGURE_INCHES, dpi=FIGURE_DPI, facecolor=bg)
    left = fig.add_axes((0.000, 0.248, 0.496, 0.725), facecolor=bg)
    right = fig.add_axes((0.504, 0.248, 0.496, 0.725), facecolor=bg)
    trace = fig.add_axes((0.051, 0.052, 0.939, 0.183), facecolor=bg)

    processed = result.movie.frames
    lo, hi = _stack_percentiles(processed, 1.0, 99.7)
    for ax, panel in ((left, before), (right, after)):
        ax.imshow(
            processed[panel.frame],
            cmap="gray",
            vmin=lo,
            vmax=hi,
            interpolation="nearest",
            aspect="auto",
        )
        # The ring has to clear the punctum it marks. Drawn tight and faint it
        # lands on top of a saturated comet and disappears, which turns this
        # figure into "the movie changed" rather than "the detector responded" —
        # the one thing it is here to show. Sized so the stroke sits on darker
        # background just outside the spot.
        ax.scatter(
            panel.detections["x_px"],
            panel.detections["y_px"],
            s=46,
            facecolors="none",
            edgecolors=ring,
            linewidths=0.9,
            alpha=0.9,
            zorder=3,
        )
        ax.set_xlim(-0.5, result.source.width_px - 0.5)
        ax.set_ylim(result.source.height_px - 0.5, -0.5)
        ax.set_axis_off()

    before_header, after_header = _header_strings(
        before, after, transition, result
    )
    fig.text(
        0.003,
        0.990,
        before_header,
        ha="left",
        va="top",
        fontsize=11,
        fontweight="bold",
        color=fg,
    )
    fig.text(
        0.507,
        0.990,
        after_header,
        ha="left",
        va="top",
        fontsize=11,
        fontweight="bold",
        color=fg,
    )

    times_min = (
        np.arange(counts.size, dtype=float)
        * float(result.calib.frame_interval_s)
        / 60.0
    )
    band_start = times_min[transition.pre_end_frame]
    band_end = times_min[transition.stable_post_start_frame]
    trace.axvspan(band_start, band_end, color=orange, alpha=0.25, linewidth=0)
    trace.plot(times_min, counts, color=blue, linewidth=1.8)
    trace.scatter(
        [before.time_min, after.time_min],
        [before.detection_count, after.detection_count],
        s=28,
        color=fg,
        edgecolors="none",
        zorder=4,
    )
    trace.text(
        band_end + (times_min[-1] - times_min[0]) * 0.006,
        float(np.max(counts)) * 0.80,
        "detection drop",
        color=orange,
        fontsize=9,
        va="center",
    )
    trace.set_xlim(float(times_min[0]), float(times_min[-1]))
    trace.set_ylim(0.0, float(np.max(counts)) * 1.10)
    trace.set_xlabel("time (min)")
    trace.set_ylabel("detections\nper frame")
    trace.grid(True, color=grid, linewidth=0.7, alpha=0.75)
    trace.set_axisbelow(True)

    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(
        out,
        format="jpeg",
        dpi=FIGURE_DPI,
        facecolor=fig.get_facecolor(),
        pil_kwargs={
            "quality": JPEG_QUALITY,
            "optimize": True,
            "progressive": False,
        },
    )
    plt.close(fig)
    return before_header, after_header


def _recall_measurements(
    raw_frames: np.ndarray,
    result: Any,
    before: PanelMeasurement,
    after: PanelMeasurement,
) -> dict[str, Any]:
    """Recompute the manifest's bright-punctum qualification."""

    def evaluate(
        panel: PanelMeasurement,
        rng: np.random.Generator,
        fixed_bar: float | None,
    ) -> dict[str, Any]:
        return detection_recall.evaluate_frame(
            np.asarray(raw_frames[panel.frame], dtype=float),
            panel.detections["y_px"].to_numpy(dtype=float),
            panel.detections["x_px"].to_numpy(dtype=float),
            99.0,
            4.0,
            rng,
            fixed_bar,
        )

    adaptive_rng = np.random.default_rng(detection_recall.SEED)
    adaptive_pre = evaluate(before, adaptive_rng, None)
    fixed_bar = round(float(adaptive_pre["contrast_threshold"]), 2)

    fixed_rng = np.random.default_rng(detection_recall.SEED)
    fixed_pre = evaluate(before, fixed_rng, fixed_bar)
    fixed_post = evaluate(after, fixed_rng, fixed_bar)

    def record(panel: PanelMeasurement, measured: dict[str, Any]) -> dict[str, Any]:
        return {
            "frame": panel.frame,
            "bright_puncta": int(measured["puncta"]),
            "detections": panel.detection_count,
            "matched": int(measured["matched"]),
            "recall": round(float(measured["recall"]), 3),
            "unmatched_detections": int(measured["unmatched_detections"]),
            "median_detection_contrast": measured["detection_median_contrast"],
            "median_background_contrast": measured["control_median_contrast"],
            "adaptive_contrast_bar": measured["contrast_threshold_adaptive"],
        }

    return {
        "tool": "scripts/detection_recall.py",
        "settings": {
            "contrast_percentile": 99.0,
            "match_px": 4.0,
            "contrast_bar_fixed": fixed_bar,
            "seed": detection_recall.SEED,
        },
        "pre_panel": record(before, fixed_pre),
        "post_panel_same_bar": record(after, fixed_post),
        "why_a_fixed_bar": (
            "The operational punctum reference recalibrates to each frame's "
            "background by default. The pre-panel adaptive bar is rounded to two "
            "decimal places and held fixed for both panels so the before/after "
            "comparison uses one standard."
        ),
        "qualification_of_the_after_panel": (
            f"Only {int(fixed_post['matched'])} of the "
            f"{after.detection_count} post-treatment detections match a bright "
            "punctum at the pre-treatment contrast bar. They are most likely "
            "filament texture, so the claim is that comet detections collapse, "
            "not that the remaining detections are comets."
        ),
    }


def _manifest(
    entry: dict[str, Any],
    raw_movie: Any,
    result: Any,
    counts: np.ndarray,
    before: PanelMeasurement,
    after: PanelMeasurement,
    transition: TransitionMeasurement,
    still_bytes: bytes,
) -> dict[str, Any]:
    pre_mean = float(np.mean(transition.pre_counts))
    post_mean = float(np.mean(transition.post_counts))
    pre_image_mean = float(np.mean(raw_movie.frames[before.frame]))
    post_image_mean = float(np.mean(raw_movie.frames[after.frame]))
    recall = _recall_measurements(
        raw_movie.frames, result, before, after
    )

    transition_frames = (
        transition.pre_end_frame,
        transition.onset_frame,
        transition.onset_frame + 1,
        transition.stable_post_start_frame,
    )
    transition_counts = {
        f"f{frame}": int(counts[frame]) for frame in transition_frames
    }
    companion_path = OUTPUT_DIR / COMPANION_VIDEO_NAME
    if not companion_path.is_file():
        raise DemoInvariantError(
            f"tracked companion video is missing: {companion_path.relative_to(REPO_ROOT)}"
        )
    companion_bytes = companion_path.read_bytes()

    return {
        "note": (
            "Detection-level demo of the nocodazole response in a real EB3-GFP "
            "movie. Tracks are deliberately NOT shown: a shuffled-frame negative "
            "control established that this movie's linking is largely artifactual, "
            "while its detection is sound. The claim here is a detection claim only."
        ),
        "what_it_shows": (
            "EB3 comets mark growing microtubule tips. Across the inferred "
            "nocodazole transition, the raw comet-detection count collapses while "
            "the mean image intensity does not collapse."
        ),
        "measured": {
            "shown_panels": {
                "before": {
                    "frame": before.frame,
                    "time_min": round(before.time_min, 6),
                    "detections": before.detection_count,
                },
                "after": {
                    "frame": after.frame,
                    "time_min": round(after.time_min, 6),
                    "detections": after.detection_count,
                },
                "coupling": (
                    "Each panel's frame index, time and detection count are created "
                    "together by _measure_panel from the in-memory result."
                ),
            },
            "detections_per_frame_pre": {
                "frames": f"0-{transition.pre_end_frame}",
                "mean": round(pre_mean, 1),
                "min": int(np.min(transition.pre_counts)),
                "max": int(np.max(transition.pre_counts)),
            },
            "detections_per_frame_post": {
                "frames": (
                    f"{transition.stable_post_start_frame}-{counts.size - 1}"
                ),
                "mean": round(post_mean, 1),
                "min": int(np.min(transition.post_counts)),
                "max": int(np.max(transition.post_counts)),
            },
            "ratio_pre_over_post": round(pre_mean / post_mean, 1),
            "transition": {
                "inference": (
                    "Onset is the target frame of the largest one-frame detection "
                    "drop. Stable post-treatment begins at the first later frame at "
                    "or below the median of the post-onset tail."
                ),
                "onset_frame": transition.onset_frame,
                "onset_time_min": round(transition.onset_time_min, 6),
                "stable_post_start_frame": transition.stable_post_start_frame,
                "counts": transition_counts,
            },
            "not_photobleaching": {
                "metric": "whole-frame mean raw intensity in the two shown panels",
                "before": round(pre_image_mean, 3),
                "after": round(post_image_mean, 3),
                "percent_retained": round(
                    100.0 * post_image_mean / pre_image_mean, 1
                ),
                "interpretation": (
                    "The mean raw intensity rises rather than collapsing with the "
                    "detection count; loss of the comet detections is therefore not "
                    "explained by whole-field photobleaching."
                ),
            },
            "detection_recall": recall,
        },
        "source": {
            "dataset_id": DATASET_ID,
            "name": entry["name"],
            "doi": entry["doi"],
            "licence": entry["licence"],
            "licence_tier": entry["licence_tier"],
            "licence_source": entry["licence_source"],
            "creators": ["Mahlandt, E.K.", "Arts, J.J.G.", "Goedhart, J"],
            "source_record": f"https://doi.org/{entry['doi']}",
            "attribution": entry["attribution"],
            "modifications": (
                "mtrack selected and contrast-scaled source frames, overlaid its "
                "own comet detections and annotations, assembled the before/after "
                "JPEG, and rendered the companion MP4. These derived files are not "
                "endorsed by the source creators."
            ),
            "sha256": entry["sha256"],
            "bytes": entry["bytes"],
            "frames_in_registered_movie": entry["n_frames"],
            "frames_analysed": [0, ANALYSIS_FRAME_STOP - 1],
            "shape_yx": copy.deepcopy(entry["shape_yx"]),
            "dtype": entry["dtype"],
            "calibration": {
                "pixel_size_um": entry["calibration"]["pixel_size_um"],
                "frame_interval_s": entry["calibration"]["frame_interval_s"],
                "source": entry["calibration"]["source"],
                "runtime_source": result.calib.source,
                "note": entry["calibration"]["note"],
            },
        },
        "reproduce": (
            f"{FETCH_COMMAND} && "
            "PYTHONPATH=python/src .venv/bin/python "
            "scripts/demo_eb3_nocodazole.py"
        ),
        "tool": "scripts/demo_eb3_nocodazole.py",
        "method": {
            "analysis": (
                "mtrack.cli.track over registered source frames 0 through "
                f"{ANALYSIS_FRAME_STOP - 1}, using auto-chosen defaults. Only "
                "Result.detections and the retained preprocessed pixels are used "
                "for the figure."
            ),
            "actual_detector_parameters": copy.deepcopy(result.params["detect"]),
            "tracks": (
                "No trajectories, linked points, track markers, track counts or "
                "track-derived quantities are drawn or claimed."
            ),
            "transition_source": (
                "Computed from the per-frame raw-detection counts in this result; "
                "no treatment frame or treatment time is entered separately."
            ),
        },
        "capture": {
            "kind": "deterministic matplotlib raster",
            "figure_inches": list(FIGURE_INCHES),
            "figure_pixels": [
                int(FIGURE_INCHES[0] * FIGURE_DPI),
                int(FIGURE_INCHES[1] * FIGURE_DPI),
            ],
            "dpi": FIGURE_DPI,
            "format": "JPEG",
            "quality": JPEG_QUALITY,
            "contrast": {
                "mode": "whole-stack percentile",
                "lo_percentile": 1.0,
                "hi_percentile": 99.7,
            },
            "shown_frames": [before.frame, after.frame],
            "overlays": "raw detections only",
        },
        "runtime": {
            "network": (
                "The reproduce command performs the registered, hash-verifying "
                "fetch first. The generator itself stays offline and, when run "
                "directly with a missing cache, fails with that exact fetch command."
            ),
            "dataset_cache_committed": False,
            "companion_video": (
                "drugresponse.mp4 is a pre-existing tracked companion rendered "
                "with viewer/record-demo.mjs; this script does not modify it."
            ),
        },
        "files": {
            STILL_NAME: len(still_bytes),
            COMPANION_VIDEO_NAME: len(companion_bytes),
        },
        "file_sha256": {
            STILL_NAME: _sha256(still_bytes),
            COMPANION_VIDEO_NAME: _sha256(companion_bytes),
        },
    }


def _verify_manifest(
    doc: dict[str, Any],
    still_bytes: bytes,
    before: PanelMeasurement,
    after: PanelMeasurement,
) -> None:
    failures: list[str] = []
    panels = (doc.get("measured") or {}).get("shown_panels") or {}
    if (panels.get("before") or {}).get("detections") != before.detection_count:
        failures.append("manifest before-panel count drifted from the result")
    if (panels.get("after") or {}).get("detections") != after.detection_count:
        failures.append("manifest after-panel count drifted from the result")
    if doc.get("tool") != "scripts/demo_eb3_nocodazole.py":
        failures.append("manifest tool does not name this generator")
    if "out/" in str(doc.get("reproduce") or ""):
        failures.append("reproduction command depends on a gitignored out/ path")
    if doc.get("files", {}).get(STILL_NAME) != len(still_bytes):
        failures.append("still byte count does not match the rendered file")
    if doc.get("file_sha256", {}).get(STILL_NAME) != _sha256(still_bytes):
        failures.append("still SHA-256 does not match the rendered file")
    if failures:
        raise DemoInvariantError(
            "generated manifest checks failed:\n  - " + "\n  - ".join(failures)
        )


def main() -> int:
    _parse_args()
    np.random.seed(detection_recall.SEED)

    print("REAL EB3 / NOCODAZOLE DETECTION DEMO")
    print("Methodology:")
    print("  Surface: raw detections only; no trajectories or track-derived claims.")
    print("  Panels: frame, time and count are derived together from one result.")
    print("  Transition: inferred from the per-frame detection-count collapse.")
    print("  Dataset: registered CC-BY-4.0 movie, read offline from the cache.")

    entry = datasets.get_dataset(DATASET_ID)
    _verify_registry_entry(entry)
    movie = _load_registered_movie(entry)
    print(f"  Cache: {DATASET_ID} is available and hash-verified.")

    load1, load5, load15 = os.getloadavg()
    print(
        "Load average at pipeline start: "
        f"{load1:.2f} {load5:.2f} {load15:.2f}"
    )
    timing_allowed = load1 <= 12.0
    started = time.perf_counter() if timing_allowed else None
    result = cli.track(
        movie,
        compute_hash=False,
        keep_movie=True,
        run_dynamics=False,
        run_qc=False,
    )
    elapsed = time.perf_counter() - started if started is not None else None

    counts = _detection_counts(result, movie.n_frames)
    before = _measure_panel(result, PANEL_FRAMES[0])
    after = _measure_panel(result, PANEL_FRAMES[1])
    transition = _measure_transition(counts, result.calib.frame_interval_s)
    if not (
        before.frame <= transition.pre_end_frame
        and after.frame >= transition.stable_post_start_frame
    ):
        raise DemoInvariantError(
            "selected panels no longer lie in the inferred stable pre/post regimes"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    still_path = OUTPUT_DIR / STILL_NAME
    headers = _render_still(
        result, counts, before, after, transition, still_path
    )
    still_bytes = still_path.read_bytes()
    manifest = _manifest(
        entry,
        movie,
        result,
        counts,
        before,
        after,
        transition,
        still_bytes,
    )
    _verify_manifest(manifest, still_bytes, before, after)
    manifest_path = OUTPUT_DIR / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=False, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    if elapsed is None:
        print(
            "Pipeline correctness run: completed; wall-clock timing skipped "
            "because 1-minute load average exceeded 12."
        )
    else:
        print(f"Pipeline correctness run: {elapsed:.3f} s")
    print(
        "Independently derived per-frame counts: "
        + "  ".join(
            f"frame {frame} -> {int(counts[frame])}"
            for frame in (
                before.frame - 1,
                before.frame,
                before.frame + 1,
                before.frame + 2,
                after.frame,
            )
        )
    )
    print(f"Figure header: {headers[0]}")
    print(f"Figure header: {headers[1]}")
    print(
        "Detection regimes: "
        f"frames 0-{transition.pre_end_frame} mean "
        f"{float(np.mean(transition.pre_counts)):.1f}; "
        f"frames {transition.stable_post_start_frame}-{counts.size - 1} mean "
        f"{float(np.mean(transition.post_counts)):.1f}"
    )
    print(
        f"Wrote {still_path.relative_to(REPO_ROOT)} "
        f"({len(still_bytes)} bytes, sha256={_sha256(still_bytes)})"
    )
    print(
        f"Wrote {manifest_path.relative_to(REPO_ROOT)} "
        f"({manifest_path.stat().st_size} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

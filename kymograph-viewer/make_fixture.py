#!/usr/bin/env python3
"""Create small standalone kymograph HTML fixtures for browser testing."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
import pandas as pd
import tifffile

from mtrack import (
    apply_kymograph_review,
    build_kymograph_document,
    write_kymograph_html,
)
from mtrack.types import Calibration, Movie, Result, SourceMeta
from mtrack import kymograph as _kymograph


def legacy(doc: dict) -> dict:
    """Hand-review fixtures also cover records from before inset playback."""
    doc.pop("auto_measurements", None)
    for roi in doc["rois"]:
        roi.pop("inset_movie", None)
    doc["kymograph_id"] = _kymograph.document_identity(doc)
    return doc


def movie(
    calibration: Calibration,
    *,
    source_n_frames: int = 36,
    source_frame_indices: list[int] | None = None,
    height: int = 34,
    width: int = 52,
) -> Movie:
    if source_frame_indices is None:
        source_frame_indices = list(range(0, source_n_frames, 2))
    frames = np.zeros((len(source_frame_indices), height, width), dtype=np.float32)
    yy, xx = np.mgrid[:height, :width]
    for frame in range(frames.shape[0]):
        tip = 8.0 + frame * 1.15
        shaft = np.exp(-0.5 * ((yy - 17.0) / 1.0) ** 2)
        front = 1.0 / (1.0 + np.exp((xx - tip) / 0.8))
        frames[frame] = 7.0 + 90.0 * shaft * front
        frames[frame] += 22.0 * np.exp(
            -0.5 * (((yy - 17.0) / 1.4) ** 2 + ((xx - tip) / 2.0) ** 2)
        )
    result = Movie(
        frames,
        calib=calibration,
        meta=SourceMeta(
            filename="browser-fixture.tif",
            dtype="float32",
            channel=0,
        ),
    )
    result.meta.__dict__["_source_n_frames"] = source_n_frames
    result.meta.__dict__["_source_frame_indices"] = source_frame_indices
    return result


def build(
    calibration: Calibration,
    marker_mode: str = "lattice",
    *,
    source: Movie | None = None,
    generated_at: str = "2026-07-28T12:00:00Z",
) -> dict:
    return legacy(build_kymograph_document(
        source if source is not None else movie(calibration),
        mode="line",
        line_yx=[[17.0, 4.0], [17.0, 46.0]],
        width_px=3.0,
        step_px=1.0,
        interpolation="linear",
        reduce="mean",
        projection="max",
        marker_mode=marker_mode,
        observed_end="plus",
        generated_at=generated_at,
    ))


def build_track_multi(calibration: Calibration) -> dict:
    source = movie(calibration)
    points = pd.DataFrame(
        {
            "track_id": [11] * 4 + [22] * 4,
            "frame": [0, 5, 10, 17] * 2,
            "y_px": [15.0] * 4 + [19.0] * 4,
            "x_px": [8.0, 14.0, 20.0, 28.0, 12.0, 18.0, 24.0, 32.0],
            "det_id": list(range(8)),
            "gap": [False] * 8,
        }
    )
    result = Result(source=source.meta, calib=calibration, points=points)
    return legacy(build_kymograph_document(
        source,
        mode="track",
        result=result,
        track_ids=[11, 22],
        width_px=3.0,
        step_px=1.0,
        interpolation="linear",
        reduce="mean",
        projection="max",
        marker_mode="lattice",
        observed_end="plus",
        generated_at="2026-07-28T12:00:00Z",
    ))


def build_large() -> dict:
    """One ROI of 1000 frames x 2001 samples: 2.0M float cells, 10.7 MB base64.

    The browser's former base64 check overflowed V8's regex stack above about
    1M cells, far inside the contract's 8M-per-ROI limit, so this record exists
    to open, not to be measured.
    """
    n_frames, height, width = 1000, 6, 2010
    frames = np.full((n_frames, height, width), 7.0, dtype=np.float32)
    columns = np.arange(width, dtype=np.float32)[None, :]
    for frame in range(n_frames):
        tip = 10.0 + (frame % 400) * 4.5
        frames[frame, 2:4, :] += 90.0 / (1.0 + np.exp(np.clip((columns - tip) / 0.8, -50, 50)))
    calibration = Calibration(
        pixel_size_um=0.11,
        frame_interval_s=1.0,
        source="user",
        pixel_size_source="user",
        frame_interval_source="user",
    )
    source = Movie(
        frames,
        calib=calibration,
        meta=SourceMeta(filename="large-fixture.tif", dtype="float32", channel=0),
    )
    return build_kymograph_document(
        source,
        mode="line",
        line_yx=[[2.5, 4.0], [2.5, 2004.0]],
        width_px=1.0,
        step_px=1.0,
        interpolation="linear",
        reduce="mean",
        projection="max",
        marker_mode="lattice",
        observed_end="plus",
        generated_at="2026-07-28T12:00:00Z",
    )


def main() -> None:
    destination = Path(sys.argv[1] if len(sys.argv) > 1 else "out/kymograph-smoke")
    destination.mkdir(parents=True, exist_ok=True)

    full_calibration = Calibration(
        pixel_size_um=0.11,
        frame_interval_s=4.0,
        source="user",
        pixel_size_source="user",
        frame_interval_source="user",
    )
    full = build(full_calibration)
    write_kymograph_html(full, destination / "initial.html", overwrite=True)
    playback = build_kymograph_document(
        movie(
            full_calibration,
            source_n_frames=200,
            source_frame_indices=list(range(7, 193, 3)),
            height=200,
            width=202,
        ),
        mode="line",
        line_yx=[[6, 5], [25, 180], [192, 193]],
        mark_name="m2",
        marker_mode="lattice",
        auto_measure_streaks=False,
        generated_at="2026-07-28T12:00:00Z",
    )
    write_kymograph_html(playback, destination / "playback.html", overwrite=True)
    tall_playback = build_kymograph_document(
        movie(full_calibration, height=220, width=160),
        mode="line",
        line_yx=[[20, 75], [198, 82]],
        mark_name="m2",
        marker_mode="lattice",
        auto_measure_streaks=False,
        generated_at="2026-07-28T12:00:00Z",
    )
    write_kymograph_html(tall_playback, destination / "playback-tall.html", overwrite=True)
    rectangular_path = destination / "rectangular-pixels.ome.tif"
    tifffile.imwrite(
        rectangular_path, movie(full_calibration).frames,
        ome=True, photometric="minisblack",
        metadata={"axes": "TYX", "PhysicalSizeX": 0.11, "PhysicalSizeY": 0.22, "TimeIncrement": 4.0},
    )
    rectangular = build_kymograph_document(
        rectangular_path, mode="line", line_yx=[[34, 4], [34, 46]],
        marker_mode="lattice", auto_measure_streaks=False,
    )
    write_kymograph_html(rectangular, destination / "rectangular-pixels.html", overwrite=True)
    whole_movie = movie(full_calibration, source_n_frames=18, source_frame_indices=list(range(18)))
    write_kymograph_html(
        build(full_calibration, source=whole_movie), destination / "whole-movie.html", overwrite=True,
    )
    narrow = build(full_calibration, generated_at="2026-07-28T12:00:01Z")
    write_kymograph_html(narrow, destination / "narrow.html", overwrite=True)

    partial = build(
        Calibration(
            pixel_size_um=0.11,
            frame_interval_s=4.0,
            source="assumed",
            pixel_size_source="user",
            frame_interval_source="assumed",
        )
    )
    write_kymograph_html(partial, destination / "partial.html", overwrite=True)

    comet = build(
        Calibration(
            pixel_size_um=0.11,
            frame_interval_s=4.0,
            source="user",
            pixel_size_source="user",
            frame_interval_source="user",
        ),
        marker_mode="comet",
    )
    write_kymograph_html(comet, destination / "comet.html", overwrite=True)

    single_frame_calibration = Calibration(
        pixel_size_um=0.11,
        frame_interval_s=4.0,
        source="user",
        pixel_size_source="user",
        frame_interval_source="user",
    )
    single_frame = build(
        single_frame_calibration,
        source=movie(
            single_frame_calibration,
            source_n_frames=1,
            source_frame_indices=[0],
        ),
    )
    write_kymograph_html(
        single_frame,
        destination / "single-frame.html",
        overwrite=True,
    )

    track_multi = build_track_multi(
        Calibration(
            pixel_size_um=0.11,
            frame_interval_s=4.0,
            source="user",
            pixel_size_source="user",
            frame_interval_source="user",
        )
    )
    write_kymograph_html(
        track_multi,
        destination / "track-multi.html",
        overwrite=True,
    )

    roi = full["rois"][0]
    review = {
        "schema": "mtrack.kymograph.review.v1",
        "generated_at": "2026-07-28T12:01:00Z",
        "kymograph_id": full["kymograph_id"],
        "source_sha256": full["source"]["sha256"],
        "projection_sha256": full["projection"]["sha256"],
        "roi_intensity_digests": [
            {
                "roi_id": roi["id"],
                "intensity_sha256": roi["sampling"]["intensity_sha256"],
            }
        ],
        "roi_reviews": [
            {
                "roi_id": roi["id"],
                "review_status": "accepted",
                "growth_direction": "start_to_end",
                "direction_source": "reviewer",
            }
        ],
        "measurements": [
            {
                "id": "measurement-python-1",
                "roi_id": roi["id"],
                "source": "reviewer",
                "classification": "growth",
                "classification_note": "front edge followed from frame 2 to frame 12",
                "start": {
                    "row": 2.0,
                    "column": 6.0,
                    "frame": 2.0,
                    "distance_px": 6.0,
                },
                "end": {
                    "row": 12.0,
                    "column": 17.0,
                    "frame": 12.0,
                    "distance_px": 17.0,
                },
            }
        ],
        "authority": {"measurements": "python_recomputes_from_endpoints"},
    }
    measured = apply_kymograph_review(full, review)
    write_kymograph_html(measured, destination / "measured.html", overwrite=True)

    write_kymograph_html(legacy(build_large()), destination / "large.html", overwrite=True)

    print(f"wrote {destination / 'initial.html'}")
    print(f"wrote {destination / 'playback.html'}")
    print(f"wrote {destination / 'playback-tall.html'}")
    print(f"wrote {destination / 'rectangular-pixels.html'}")
    print(f"wrote {destination / 'narrow.html'}")
    print(f"wrote {destination / 'partial.html'}")
    print(f"wrote {destination / 'comet.html'}")
    print(f"wrote {destination / 'single-frame.html'}")
    print(f"wrote {destination / 'track-multi.html'}")
    print(f"wrote {destination / 'measured.html'}")
    print(f"wrote {destination / 'large.html'}")


if __name__ == "__main__":
    main()

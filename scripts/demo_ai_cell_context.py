#!/usr/bin/env python
"""Review microtubule tracks in cell regions supplied as integer labels.

Pass a movie, a YX or TYX label file, and a provenance JSON that identifies
the movie hash, source frames, and label file hash.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "python" / "src"))
import mtrack  # noqa: E402
from mtrack import region_viewer, regions  # noqa: E402
from mtrack.io import _csv_calibration_axes  # noqa: E402


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def load_masks(path: Path, provenance_path: Path, movie):
    provenance = json.loads(provenance_path.read_text())
    provenance.pop("inference_seconds", None)
    if provenance.get("source_sha256") != movie.meta.sha256:
        raise ValueError("mask provenance does not identify this exact source movie")
    if provenance.get("source_frames") != list(range(movie.n_frames)):
        raise ValueError("mask provenance must identify the same loaded source frames")
    if provenance.get("labels_file_sha256") != digest(path):
        raise ValueError("mask file does not match its provenance digest")
    loaded = regions.load_region_labels(path)
    ambiguity = None
    if provenance.get("ambiguity_file"):
        filename = provenance["ambiguity_file"]
        if Path(filename).name != filename:
            raise ValueError("ambiguity_file must be a filename beside the provenance")
        ambiguity_path = provenance_path.parent / filename
        if digest(ambiguity_path) != provenance.get("ambiguity_file_sha256"):
            raise ValueError("ambiguity file does not match its provenance digest")
        ambiguity = np.load(ambiguity_path, allow_pickle=False)
    return regions.RegionLabels(loaded, ambiguity, provenance)


def compartments(cells: regions.RegionLabels, pixel_size_um: float, width_um: float):
    """Geometric peripheral band and interior, retaining each parent cell ID."""
    from scipy.ndimage import distance_transform_edt

    out = np.zeros_like(cells.labels, dtype=np.uint16)
    frames = cells.labels if cells.labels.ndim == 3 else cells.labels[None]
    target = out if out.ndim == 3 else out[None]
    ids = sorted(int(n) for n in np.unique(cells.labels) if n > 0)
    if len(ids) > 32767:
        raise ValueError("too many cells for this demonstration's compartment IDs")
    names = {}
    parent_map = {}
    for ordinal, rid in enumerate(ids):
        interior_id, band_id = 2 * ordinal + 1, 2 * ordinal + 2
        cell_name = cells.provenance.get("names", {}).get(str(rid), f"Cell {rid}")
        names[interior_id] = f"{cell_name} · interior"
        names[band_id] = f"{cell_name} · {width_um:g} µm edge"
        parent_map[str(interior_id)] = parent_map[str(band_id)] = rid
        for f, plane in enumerate(frames):
            mask = plane == rid
            # Pad explicitly so a cell clipped by the image boundary has a
            # defined distance to the observed footprint edge as well.
            distance = distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1] * pixel_size_um
            target[f][mask & (distance > width_um)] = interior_id
            target[f][mask & (distance <= width_um)] = band_id
    provenance = {
        "method": "Euclidean distance inside each observed cell footprint",
        "peripheral_width_um": width_um, "pixel_size_um": pixel_size_um,
        "parent_cells": parent_map,
        "interpretation": "Geometric regions, not inferred molecular compartments; "
                          "a clipped field edge is part of the observed footprint boundary",
        "mask_provenance": cells.provenance,
    }
    observed_ids = {int(rid) for rid in np.unique(out) if rid > 0}
    return regions.RegionLabels(out, cells.ambiguous, provenance), {
        rid: name for rid, name in names.items() if rid in observed_ids
    }


def validate_tracking_source(movie, result) -> None:
    """Bind a fresh or reused result before emitting any regional sidecar."""
    from mtrack.kymograph import _assert_result_matches_movie
    _assert_result_matches_movie(movie, result.source, result_params=result.params,
                                same_source_object=result.source is movie.meta)
    recorded = asdict(result.calib)
    loaded = asdict(movie.calib)
    for axis in ("pixel_size_um", "frame_interval_s"):
        recorded[axis] = round(recorded[axis], regions._CONTRACT_DECIMALS)
        loaded[axis] = round(loaded[axis], regions._CONTRACT_DECIMALS)
    if recorded != loaded:
        raise ValueError("tracking calibration differs from the loaded movie")


def write_group(
    result, movie, cells, out, *, names, context_image, temporal, title, report_name, page_name
):
    options = {
        "names": names,
        "temporal_identity_confirmed": temporal,
        "provenance": cells.provenance,
    }
    report = regions.assign_regions(result, cells, **options)
    page_path = region_viewer.write_html(
        result, cells, out / page_name, movie=movie, context_image=context_image,
        title=title, **options,
    )
    report_path = out / report_name
    write_json(report_path, report)
    return report, [report_path, page_path]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("movie", type=Path, help="source time-lapse movie")
    ap.add_argument("--labels", type=Path, required=True, help="integer YX or TYX label image")
    ap.add_argument("--provenance", type=Path, required=True, help="source-bound mask provenance JSON")
    ap.add_argument("--channel", type=int, default=0, help="0-based tracking channel")
    ap.add_argument("--context-channel", type=int, help="0-based channel for a static context image")
    ap.add_argument("--axes", help="movie axis order override, for example TCYX")
    ap.add_argument("--pixel-size-um", type=float)
    ap.add_argument("--frame-interval-s", type=float)
    ap.add_argument("--reuse-tracking", action="store_true",
                    help="reuse tracking.result.json in the output directory")
    ap.add_argument("--edge-width-um", type=float, default=2.0)
    ap.add_argument("--out", type=Path, default=REPO / "out" / "ai-cell-context")
    args = ap.parse_args()
    if not np.isfinite(args.edge_width_um) or args.edge_width_um <= 0:
        ap.error("--edge-width-um must be finite and positive")

    load_options = dict(
        axes=args.axes, pixel_size_um=args.pixel_size_um,
        frame_interval_s=args.frame_interval_s,
    )
    movie = mtrack.load_movie(args.movie, channel=args.channel, **load_options)
    cells = load_masks(args.labels, args.provenance, movie)
    names = {int(k): v for k, v in cells.provenance.get("names", {}).items()}
    temporal = cells.provenance.get("temporal_identity_confirmed") is True
    context_image = None
    if args.context_channel is not None:
        context_movie = mtrack.load_movie(args.movie, channel=args.context_channel, **load_options)
        context_image = np.median(context_movie.frames, axis=0)

    out = args.out
    result_path = out / "tracking.result.json"
    result = mtrack.read_result(result_path) if args.reuse_tracking else mtrack.track(movie)
    validate_tracking_source(movie, result)
    movie.calib = result.calib
    out.mkdir(parents=True, exist_ok=True)
    report, artifacts = write_group(
        result, movie, cells, out, names=names, context_image=context_image, temporal=temporal,
        title="Microtubule tracks by cell", report_name="cells.regions.json",
        page_name="cell-context.html",
    )

    space_known, _ = _csv_calibration_axes(result)
    if space_known:
        bands, band_names = compartments(cells, movie.calib.pixel_size_um, args.edge_width_um)
        _, band_paths = write_group(
            result, movie, bands, out, names=band_names, context_image=context_image,
            temporal=temporal, title="Cell edges and interiors",
            report_name="compartments.regions.json", page_name="compartments.html",
        )
        artifacts.extend(band_paths)

    artifacts.append(result_path)
    if not args.reuse_tracking:
        mtrack.write_result(result, result_path)
        artifacts.extend(mtrack.write_csv(result, out / "tracking"))

    write_json(out / "manifest.json", {
        "source_sha256": movie.meta.sha256,
        "calibration": asdict(movie.calib),
        "mask_provenance": cells.provenance,
        "tracking_result_id": report["source_result_id"],
        "artifacts": {
            p.name: {"bytes": p.stat().st_size, "sha256": digest(p)} for p in artifacts
        },
    })
    print(f"Open {out / 'cell-context.html'}")


if __name__ == "__main__":
    main()

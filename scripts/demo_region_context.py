#!/usr/bin/env python
"""Build the committed region-context demo from simulated data only.

The script simulates an EB-comet movie with ``mtrack.synth`` (fixed seed),
tracks it with explicit parameters, draws four adjoining simulated cells and a
background in code, assigns every observed track point to a cell, and writes
the offline cell-context page, the ``mtrack.regions.v1`` report, a manifest and
a README into ``examples/demo/region-context/``. No segmentation model runs and
nothing is downloaded.

    PYTHONPATH=python/src .venv/bin/python scripts/demo_region_context.py

``python/tests/test_region_context_demo.py`` rebuilds the directory and compares
it with the committed files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np
from scipy import ndimage as ndi

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "python" / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "python" / "src"))

import mtrack  # noqa: E402
from mtrack import region_viewer, regions, synth  # noqa: E402
from mtrack._provenance import execution_receipt  # noqa: E402

DEFAULT_OUT = REPO / "examples" / "demo" / "region-context"
HTML_NAME = "region-context.html"
REPORT_NAME = "region-context.regions.json"
README_NAME = "README.md"
MANIFEST_NAME = "manifest.json"
REPRODUCE = "PYTHONPATH=python/src .venv/bin/python scripts/demo_region_context.py"
TITLE = "Simulated EB comets in four simulated cells"
THEME = "light"

# A short, small movie keeps the committed page near 350 kB. A 1 s interval and
# 12 µm/min growth keep most tracks inside one simulated cell.
SIMULATION: dict[str, Any] = {
    "n_frames": 30, "height_px": 136, "width_px": 192, "pixel_size_um": 0.107,
    "frame_interval_s": 1.0, "n_microtubules": 20, "snr": 14.0,
    "background_photons": 60.0, "growth_rate_um_min": 12.0, "growth_rate_sd_um_min": 4.0,
    "catastrophe_freq_per_min": 0.5, "rescue_freq_per_min": 0.4,
    "max_length_um": 8.0, "seed": 3,
}

# Every detector choice is explicit, so a change to mtrack's defaults does not
# silently change this demo. The linking distance is the exception: it is left
# to mtrack's automatic rule, as in a user's run. A fixed 5 px was shorter than
# one frame's travel of the faster comets at 2 s per frame, so it cut their
# tracks and the growth rate of most movies here was withheld for that reason.
TRACKING: dict[str, Any] = {
    "method": "dog", "auto_params": False, "sigma_px": 1.2, "threshold_snr": 5.0,
    "min_separation_px": 2.4, "edge_margin_px": 2.4, "background": "gaussian",
    "background_radius_px": 15.0, "bleach": "none", "correct_drift": False,
    "link_method": "lap_motion", "max_gap_frames": 2,
    "min_track_length_frames": 5, "comet_mode": True, "coordinate_source": "centroid",
}

CELLS: dict[str, Any] = {
    "construction": ("nearest-seed partition of a sinusoidally warped pixel grid, "
                     "cut by a wavy elliptical tissue outline; label 0 is background"),
    "seeds_yx": [[38, 62], [40, 140], [100, 56], [100, 138]],
    "tissue_center_yx": [70, 98], "tissue_radii_yx": [72, 104],
    "warp_px": 3.0, "outline_wave_fraction": 0.05,
}
NAMES = {1: "Simulated cell 1", 2: "Simulated cell 2",
         3: "Simulated cell 3", 4: "Simulated cell 4"}
PROVENANCE: dict[str, Any] = {
    "model": "simulated regions drawn in code (no model)",
    "checkpoint": "none (no segmentation model was run)",
    "review_status": "simulated regions, not model output; no review applies",
    "label_source": "scripts/demo_region_context.py simulated_cell_labels()",
    "movie_source": f"mtrack.synth.simulate, seed {SIMULATION['seed']}",
    "context_display": "boundary rendering of the simulated labels; display only, never measured",
    "temporal_identity_confirmed": False,
}


def simulated_cell_labels(height: int, width: int) -> np.ndarray:
    """Return four adjoining cell labels plus background, without randomness."""
    yy, xx = np.mgrid[0:height, 0:width].astype(float)
    warp = CELLS["warp_px"]
    wy = yy + warp * np.sin(xx / 9.0 + 0.6) + 0.5 * warp * np.sin(yy / 5.3)
    wx = xx + warp * np.cos(yy / 8.1 + 1.1)
    distance = np.stack([(wy - y) ** 2 + (wx - x) ** 2 for y, x in CELLS["seeds_yx"]])
    labels = (np.argmin(distance, axis=0) + 1).astype(np.uint16)
    cy, cx = CELLS["tissue_center_yx"]
    ry, rx = CELLS["tissue_radii_yx"]
    outline = 1 + CELLS["outline_wave_fraction"] * np.sin(5 * np.arctan2(yy - cy, xx - cx))
    labels[np.hypot((yy - cy) / ry, (xx - cx) / rx) > outline] = 0
    return labels


def boundary_rendering(labels: np.ndarray) -> np.ndarray:
    """A junction-like display image derived from the labels; never measured."""
    edge = np.zeros(labels.shape, bool)
    edge[:-1] |= labels[:-1] != labels[1:]
    edge[1:] |= labels[:-1] != labels[1:]
    edge[:, :-1] |= labels[:, :-1] != labels[:, 1:]
    edge[:, 1:] |= labels[:, :-1] != labels[:, 1:]
    return ndi.gaussian_filter(edge.astype(float), 1.2)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _count(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _readme(report: dict[str, Any], result: mtrack.Result) -> str:
    counts = report["summary"]["track_status_counts"]
    statuses = ", ".join([
        _count(counts["stable"], "is stable", "are stable"),
        _count(counts["crossing"], "crosses between cells", "cross between cells"),
        _count(counts["mixed"], "mixes one cell with background", "mix one cell with background"),
    ]) + ", and " + _count(counts["unassigned"], "stays in the background", "stay in the background")
    per_region = "\n".join(
        f"| {r['name']} | {r['n_observed_points']} | {len(r['stable_track_ids'])} | "
        f"{r['n_mixed_or_crossing_tracks']} |" for r in report["regions"])
    sim = SIMULATION
    return f"""# Region-context demo (simulated)

This directory holds a cell-context page built only from simulated data.
Open [`{HTML_NAME}`]({HTML_NAME}) in a browser. The page is one
self-contained file: it makes no network requests and needs no install.

## What it shows

- A simulated EB-comet movie from `mtrack.synth` with seed {sim['seed']}:
  {sim['n_frames']} frames of {sim['width_px']} × {sim['height_px']} px at {sim['pixel_size_um']} µm/px
  and {sim['frame_interval_s']:g} s/frame. The simulator draws the speed of each
  growth phase from a normal distribution with mean {sim['growth_rate_um_min']:g} µm/min and SD
  {sim['growth_rate_sd_um_min']:g} µm/min.
- mtrack's tracking of that movie with the explicit parameters in
  [`{MANIFEST_NAME}`]({MANIFEST_NAME}): {_count(int(result.n_tracks), "track", "tracks")}.
- Four adjoining simulated cells and a background, drawn in code by
  `scripts/demo_region_context.py`.
- The `mtrack.regions.v1` report, [`{REPORT_NAME}`]({REPORT_NAME}),
  which assigns every observed track point to a cell or to the background.
  Of the {report['summary']['n_tracks']} tracks, {statuses}.
- One panel shows the movie with its regions and the selected region's
  measurements. Play the movie or type a frame, pick a region on the movie,
  in **Region** or in a table row, switch the masks, the context channel and
  the theme under **Layers**, find the tables, a stable track's kymograph
  preview, notes and help under **Details**, and save or copy the report from
  **File**.

| Cell | Observed points | Stable tracks | Crossing or mixed tracks |
|---|---|---|---|
{per_region}

## What it does not show

- No segmentation model ran. The cells are geometric shapes, so this demo says
  nothing about how well any model segments real cells.
- The movie is simulated. Rates on the page describe the simulator's settings,
  not a biological condition.
- The four cells come from one simulated field. They are descriptive groups,
  not biological replicates.
- The context channel is a blurred drawing of the simulated cell borders. It
  is display only and enters no measurement.

## Use your own segmentation

Replace the simulated labels with an integer `YX` or `TYX` label image in the
movie's pixel coordinates, where 0 is outside every cell.
[`docs/AI_CELL_CONTEXT.md`](../../../docs/AI_CELL_CONTEXT.md) shows the full
recipe, including overlapping SAM-style masks and tracked `TYX` labels.

```python
from mtrack import regions, region_viewer
# result = mtrack.track(movie, ...); provenance = {{"model": ..., "review_status": ...}}
cells = regions.load_region_labels("cell-labels.tif")
report = regions.assign_regions(result, cells, provenance=provenance)
region_viewer.write_html(result, cells, "cell-context.html", movie=movie,
                         provenance=provenance, title="EB1 in its cellular context")
```

## Rebuild

```bash
{REPRODUCE}
```

`python/tests/test_region_context_demo.py` rebuilds this directory and compares
it with the committed files.
"""


def build_demo(out_dir: Path = DEFAULT_OUT) -> dict[str, Any]:
    """Write the four demo files into ``out_dir`` and return the manifest."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    movie, _truth = synth.simulate(**SIMULATION)
    result = mtrack.track(movie, **TRACKING)
    labels = simulated_cell_labels(SIMULATION["height_px"], SIMULATION["width_px"])
    report = regions.assign_regions(result, labels, names=NAMES, provenance=PROVENANCE)
    region_viewer.write_html(
        result, labels, out_dir / HTML_NAME, movie=movie,
        context_image=boundary_rendering(labels), names=NAMES,
        provenance=PROVENANCE, title=TITLE, theme=THEME)
    (out_dir / REPORT_NAME).write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    (out_dir / README_NAME).write_text(_readme(report, result), encoding="utf-8")
    files = [HTML_NAME, REPORT_NAME, README_NAME]
    profile = {"simulation": SIMULATION, "tracking": TRACKING, "cells": CELLS,
               "names": {str(k): v for k, v in NAMES.items()}, "provenance": PROVENANCE,
               "title": TITLE, "theme": THEME}
    manifest = {
        "note": ("A region-context workbench built only from simulated data, so a fresh "
                 "clone can open one. Every input is generated by the script named in "
                 "'generator'; no third-party data, model or checkpoint is involved."),
        "what_it_shows": (
            "The workflow and the page: a simulated EB-comet movie tracked with explicit "
            "parameters, four simulated cells plus background, the mtrack.regions.v1 "
            "assignment of every observed track point, and the offline workbench with "
            "playback, region and track selection, layer toggles, kymograph previews and "
            "report export."),
        "what_this_does_not_establish": [
            "No segmentation model was run; the cells are geometric shapes drawn in code.",
            "Nothing here measures segmentation accuracy on real cells.",
            "The movie is simulated; its rates describe simulator settings, not biology.",
            "Cells from one field are descriptive groups, not biological replicates.",
            "The context channel is drawn from the simulated labels and is display only.",
        ],
        "generator": "scripts/demo_region_context.py",
        "reproduce": REPRODUCE,
        "source": {"kind": "simulated", "simulator": "mtrack.synth.simulate",
                   "parameters": SIMULATION,
                   "licence": "generated by this project; no third-party data"},
        "tracking": {"function": "mtrack.track", "parameters": TRACKING,
                     "result_id": report["source_result_id"], "n_tracks": int(result.n_tracks),
                     "source_qc_flags": [f["code"] for f in report["source_flags"]]},
        "regions": {"cells": CELLS, "names": {str(k): v for k, v in NAMES.items()},
                    "provenance": PROVENANCE, "label_axes": report["labels"]["axes"],
                    "label_shape": report["labels"]["shape"],
                    "label_sha256": report["labels"]["sha256"],
                    "report_id": report["report_id"],
                    "track_status_counts": report["summary"]["track_status_counts"]},
        "viewer": {"template_sha256": region_viewer.template_sha256(), "theme": THEME,
                   "title": TITLE},
        "execution": execution_receipt(profile),
        "files": {name: (out_dir / name).stat().st_size for name in files},
        "file_sha256": {name: _sha256(out_dir / name) for name in files},
    }
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="output directory (default: examples/demo/region-context)")
    args = parser.parse_args()
    manifest = build_demo(args.out)
    print(json.dumps({"out": str(args.out), "tracks": manifest["tracking"]["n_tracks"],
                      "track_status_counts": manifest["regions"]["track_status_counts"],
                      "files": manifest["files"]}, indent=2))


if __name__ == "__main__":
    main()

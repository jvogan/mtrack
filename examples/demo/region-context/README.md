# Region-context demo (simulated)

This directory holds a cell-context page built only from simulated data.
Open [`region-context.html`](region-context.html) in a browser. The page is one
self-contained file: it makes no network requests and needs no install.

## What it shows

- A simulated EB-comet movie from `mtrack.synth` with seed 3:
  30 frames of 192 × 136 px at 0.107 µm/px
  and 1 s/frame. The simulator draws the speed of each
  growth phase from a normal distribution with mean 12 µm/min and SD
  4 µm/min.
- mtrack's tracking of that movie with the explicit parameters in
  [`manifest.json`](manifest.json): 26 tracks.
- Four adjoining simulated cells and a background, drawn in code by
  `scripts/demo_region_context.py`.
- The `mtrack.regions.v1` report, [`region-context.regions.json`](region-context.regions.json),
  which assigns every observed track point to a cell or to the background.
  Of the 26 tracks, 15 are stable, 5 cross between cells, 5 mix one cell with background, and 1 stays in the background.
- One panel shows the movie with its regions and the selected region's
  measurements. Play the movie or type a frame, pick a region on the movie,
  in **Region** or in a table row, switch the masks, the context channel and
  the theme under **Layers**, find the tables, a stable track's kymograph
  preview, notes and help under **Details**, and save or copy the report from
  **File**.

| Cell | Observed points | Stable tracks | Crossing or mixed tracks |
|---|---|---|---|
| Simulated cell 1 | 95 | 6 | 3 |
| Simulated cell 2 | 73 | 3 | 3 |
| Simulated cell 3 | 85 | 3 | 5 |
| Simulated cell 4 | 108 | 3 | 4 |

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
# result = mtrack.track(movie, ...); provenance = {"model": ..., "review_status": ...}
cells = regions.load_region_labels("cell-labels.tif")
report = regions.assign_regions(result, cells, provenance=provenance)
region_viewer.write_html(result, cells, "cell-context.html", movie=movie,
                         provenance=provenance, title="EB1 in its cellular context")
```

## Rebuild

```bash
PYTHONPATH=python/src .venv/bin/python scripts/demo_region_context.py
```

`python/tests/test_region_context_demo.py` rebuilds this directory and compares
it with the committed files.

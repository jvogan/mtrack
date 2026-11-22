# Cell regions for tracked comets

mtrack groups microtubule tracks by cell or compartment using labels from a
segmentation tool. It writes a membership report and an offline page with
movie playback, tracks, per-region summaries, and track-axis kymographs.

Open the [region-context demo](../examples/demo/region-context/region-context.html)
to explore a 30-frame simulated movie with four simulated cells. The
[demo manifest](../examples/demo/region-context/manifest.json) records the
settings and rebuild command.

## Bring your own masks

Use an integer label image in the **same pixel coordinates as the tracked
movie**. Set outside pixels to `0` and identify cells with positive integers.
A `YX` image defines fixed regions. A `TYX` stack follows regions over time
with the same cell IDs across frames. `regions.load_region_labels` reads
`.npy`, `.tif`, and `.tiff` files, so a label image exported from micro-SAM,
InstanSeg, Cellpose, or a hand-reviewed segmentation works without installing
that model inside mtrack.

```python
import json
import mtrack
from mtrack import regions, region_viewer

movie = mtrack.load_movie("eb1.ome.tif", channel=1)
result = mtrack.track(movie)          # DoG detection, the default
cells = regions.load_region_labels("cell-labels.tif")
provenance = {
    "model": "your model and exact checkpoint revision",
    "input_channel": "cell boundary marker",
    "review_status": "AI proposals",
}

groups = regions.assign_regions(result, cells, provenance=provenance)
with open("cells.regions.json", "w") as output:
    json.dump(groups, output, indent=2, allow_nan=False)
region_viewer.write_html(
    result, cells, "cell-context.html", movie=movie,
    provenance=provenance, title="EB1 in its cellular context",
)
```

For tracked `TYX` masks, pass `temporal_identity_confirmed=True` to both calls.
Use it when a video segmenter or cell tracker preserves identities across
frames. Record source file hash, segmentation channel, frame selection,
checkpoint revision, prompts, transforms, and mask review in `provenance`.

**Cellpose output needs one conversion.** Cellpose's own `_seg.npy` file is a
pickled dictionary, and `load_region_labels` rejects it because it loads `.npy`
files with `allow_pickle=False`. Save the `masks` array as a plain label image:

```python
import numpy as np

# Unpickling can run code: do this only with a _seg.npy file you produced.
masks = np.load("image_seg.npy", allow_pickle=True).item()["masks"]
np.save("cell-labels.npy", masks)
```

SAM-family tools can produce overlapping binary masks instead of one label
image. Keep the returned `RegionLabels` wrapper so overlaps retain their
ambiguity:

```python
# sam_output: list of {"segmentation": boolean_YX_array, ...} records
cells = regions.labels_from_masks(sam_output)
# Also accepts a boolean NYX stack, or NTYX persistent-object video masks.
groups = regions.assign_regions(result, cells)
```

Convert model tensors to CPU boolean arrays first. Resize masks back to source
resolution with nearest-neighbour sampling in the model adapter and record
that transform. mtrack samples the labels at the tracker's observed coordinates.

## From Claude Science

Give `mt_regions` a tracking result and a label image. Pass the source movie
to also receive an offline cell-context page. To group tracks by ImageJ area
ROIs, use `--roi-file` with the
[`mtrack.regions` command](CONTRACT.md#71-command-line-python--m-mtrackregions).

## What mtrack reports by region

The report assigns every observed track point to a region, outside the masks,
or an ambiguous overlap. A boundary flag identifies points whose membership
is sensitive to the label edge. Outside, overlapping, and crossing
observations remain visible in the page.

Each region reports counts, growth rates and their contributing segment and
track counts, and path-speed medians. Whole-track measurements use only
non-rejected tracks whose observed points all belong to one region. The
report carries the tracking run's calibration and quality flags. Physical
rates require calibrated space and time, and the viewer follows the tracking
run's growth-rate status.

Regions within one field are descriptive groups. Use independent biological
replicates for statistical comparisons. Kymograph previews sample source
intensity along proposed track axes. Review the geometry and phases in the
[kymograph workbench](KYMOGRAPH.md) before reporting phase measurements.

## Compare cell edges and interiors

Run the external-label example with your movie, label file, and mask receipt.

```bash
python scripts/demo_ai_cell_context.py movie.ome.tif \
  --labels cell-labels.tif --provenance mask-provenance.json --out out/cell-context
```

In the receipt, set `source_sha256` and `labels_file_sha256` to the SHA-256
digests of the movie and label file, as hex strings. Set `source_frames` to the
0-based indices of the movie frames in order. For TYX labels with persistent
IDs, set `temporal_identity_confirmed` to `true`. Add model, input channel and
review details to the same object.

Open `cell-context.html` to review the grouping. With a calibrated pixel size,
`compartments.html` groups tracks by the 2 µm edge band and interior of each
observed cell footprint. Change the band width with `--edge-width-um`. To try
another label file on the same tracks, rerun with its receipt and
`--reuse-tracking`. The `*.regions.json` reports contain the point assignments
and measurements. The manifest records the inputs and output hashes.

## Code and checkpoint licences

Check a segmentation tool's code and checkpoint terms separately. SAM 2.1
code and checkpoints use Apache-2.0. Cellpose labels its code and weights
BSD-3-Clause and states that its models are trained on CC BY-NC data.
mtrack reads the exported masks without loading or downloading model weights.

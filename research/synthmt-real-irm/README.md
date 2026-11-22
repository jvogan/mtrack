# SynthMT real-IRM static-filament validation

This is a deliberately separate validation surface for
`mtrack.filaments.detect_filaments`. It tests whether the existing classical
ridge detector can propose useful whole-filament regions on human-annotated,
single-frame IRM images. It does **not** test EB-comet detection, temporal
tracking, dynamic-instability states, speeds, or kymographs.

## Pinned data and licence

The input is the 66-row real-IRM Parquet release associated with:

> Koddenbrock M, Westerhoff J, Fachet D, Reber S, Gers FA, Rodner E (2026),
> “Synthetic data enables human-grade microtubule analysis with foundation
> models for segmentation,” *PLOS Computational Biology* 22(5):e1013901,
> <https://doi.org/10.1371/journal.pcbi.1013901>.

The dataset card declares CC BY 4.0. At the pinned revision, direct probes for
`LICENSE`, `LICENSE.md`, `LICENSE.txt`, and `COPYING` all return 404, so the
licence evidence and that limitation are both recorded in `manifest.json`.
Downloaded and derived pixels remain under gitignored `data/` and `out/`;
they are not distributed with `mtrack`.

The manifest pins:

- dataset revision
  `e369c376628b0157420a4f6e120bb69b302296a0`;
- one 29,211,448-byte Parquet artifact with SHA-256
  `e92fc52ff04bfe29e7d0849d7bb341b2a96a5e78f717ea2c878268203dbae766`;
- all 66 ordered identifiers and the three-column schema;
- a fixed, identifier-hash-selected six-image visual sample;
- detector parameters, channel choice, and matching tolerances.

The upstream SynthMT code is MIT at the separately recorded commit, but this
benchmark neither imports nor copies it.

## Reproduce

From the repository root:

```bash
.venv/bin/python -m pip install -e './python[synthmt-validation]'
.venv/bin/python scripts/fetch_synthmt_real_irm.py
.venv/bin/python scripts/fetch_synthmt_real_irm.py --check-only
PYTHONPATH=python/src .venv/bin/python \
  scripts/benchmark_synthmt_real_irm.py --overlays
```

A quicker integrity-and-pipeline smoke uses the predeclared six IDs:

```bash
PYTHONPATH=python/src .venv/bin/python \
  scripts/benchmark_synthmt_real_irm.py --smoke --overlays \
  --out out/synthmt_real_irm/smoke_report.json
```

The full command writes:

- `out/synthmt_real_irm/report.json`;
- `out/synthmt_real_irm/report.per_image.csv`;
- `out/synthmt_real_irm/overlays/contact_sheet.png`.

The JSON and CSV omit timestamps and runtimes so identical inputs and software
produce byte-stable scientific content. The acquisition command refuses to
overwrite a corrupt existing destination and downloads through its own unique
temporary file before an atomic install.

## Fixed method

The benchmark uses the green channel. In the provider's RGB construction,
green and blue carry the IRM intensity while seed fluorescence is added only
to red; equality of green and blue is checked on every row.

`detect_filaments` runs Sato dark-ridge enhancement at sigmas 1, 2, and 3,
using its existing adaptive image-only threshold, 12-pixel minimum component
area, and 10-pixel minimum centerline length. No labels or released pixels were
used to select these parameters. No learned weights, SAM-family model,
hyperparameter search, or release gate is involved.

## Current result

On the pinned 66 images, containing 1,572 human masks, the fixed detector
returned 1,803 accepted connected ridge components:

| Surface | Result |
|---|---:|
| Semantic union, micro precision | 0.820 |
| Semantic union, micro recall | 0.329 |
| Semantic union, micro IoU | 0.307 |
| Semantic union, micro Dice | 0.470 |
| One-to-one component match at SKIoU 0.50, micro precision | 0.615 |
| One-to-one component match at SKIoU 0.50, micro recall | 0.705 |
| One-to-one component match at SKIoU 0.50, micro F1 | 0.657 |
| Bounded per-image best-per-GT SKIoU mean | 0.701 |
| Bounded per-image symmetric-assignment SKIoU mean | 0.557 |
| Two-pixel centerline proposal, per-image precision | 0.831 |
| Two-pixel centerline proposal, per-image recall | 0.754 |
| Two-pixel centerline proposal, per-image F1 | 0.765 |

This pattern is useful but modest: accepted ridge pixels are usually specific,
and centerlines often land close to annotated filaments, but the mask union
recovers only about one third of annotated foreground. The output supports an
automatic **line-ROI proposal** workflow with human review. It does not support
a claim of complete or crossing-resolved filament instance segmentation.

## SKIoU audit and comparison limits

The paper defines SKIoU as

```text
2 |S(G ∩ P)| / (|S(G)| + |S(P)|)
```

where `S` skeletonizes a mask. The numerator skeletonizes an intersection,
rather than intersecting two already-computed skeletons. Skeletonization is
not additive: fragmented intersections can contain more skeleton pixels than
the relevant whole-mask skeletons. On this run, 285 pair scores exceeded 1
before clipping, with a maximum of 1.263. That contradicts the paper's stated
“attains 1 only” bound and is also present in the pinned upstream
implementation.

The report therefore provides two families under unambiguous names:

- bounded scores clipped to `[0, 1]`, used for the headline matching metrics;
- raw compatibility scores, preserved for auditing the published/upstream
  behavior.

The raw per-image best-per-GT mean is 0.710 and the raw upstream-style
symmetric-assignment mean is 0.565. Best-per-GT SKIoU ignores false positives;
the symmetric mean and precision/recall must be read beside it.

Do not rank this result directly against SAM, SAM2, SAM3Text, or other SynthMT
paper rows. `mtrack` predicts connected ridge components, while those systems
predict instances; crossings and bundles merge components, and fragments split
them. The upstream benchmark also uses method-specific preprocessing and
postprocessing, including ground-truth-derived length/area ranges, while this
path fixes label-free defaults. The shared images make a qualitative stress
test possible, not an apples-to-apples leaderboard entry.

## Study-design limits

The released split is named `train`. The paper reports that the 66 crops came
from 44 videos from two wet labs, but the release does not map rows to source
video, lab, microscope, condition, experiment, or biological replicate.
Consequently the 66 rows are not treated as 66 independent replicates, and no
inferential p-values are reported.

For the upstream SynthMT generalization claim, this is same-domain and
transductive rather than a strict external pixel holdout: one of the ten real
reference frames from each crop was annotated, and the same ten-frame sets
were used without labels for DINOv2-based generator appearance matching.
`mtrack` itself used neither these pixels nor masks for parameter selection,
so its own fixed result remains an external descriptive check of the classical
detector.

Only one mask stack per image is present in the pinned Parquet schema, although
the paper reports two annotators. The inter-annotator result therefore cannot
be reconstructed from this artifact. No physical calibration or time axis is
released, so no biological length, rate, or dynamics result is valid here.

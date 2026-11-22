# Registered-reference benchmark

How closely do mtrack's detections and tracks agree with independently supplied
references? The benchmark covers six datasets: two EB1-GFP splits, two simulated
ISBI MICROTUBULE conditions, and two non-microtubule microscopy splits. Four
references are TrackMate exports. The two ISBI references are simulator truth.

## Method

Run the sweep from the repository root with the registered archives cached.

```bash
PYTHONPATH=python/src .venv/bin/python scripts/benchmark_real.py \
  --table-thresholds --out out/benchmark-real.csv
```

The [dataset workflow](../docs/DATA_WORKFLOW.md) gives the fetch commands and
terms. The benchmark loads cached files, reports each skipped or failed dataset,
and makes no network requests. Use `--benchmark-only` for the four
microtubule-domain rows.

The rows below are computed at these detection thresholds (`threshold_snr`),
which `--table-thresholds` passes: 5.0 for `eb1-test`, 5.5 for `eb1-train`,
5.6 for `isbi-mt-snr7-low`, 5.3 for `isbi-mt-snr7-high`, 14.0 for `ccr5-test`
and 5.3 for `lysosome-test`. Without the flag, each dataset gets mtrack's
automatic threshold.

The script runs `mtrack.cli.track` with seed 0, QC enabled, and a two-frame
minimum track length because the EB1 reference median is three frames. It
skips dynamics because the references lack physical calibration. The scorer
uses `mtrack.validate.score` with a 3 px per-frame assignment radius. It scores
retained track positions, including positions interpolated across gaps.

## Results

The [benchmark CSV](../examples/benchmark_real.csv) contains the six complete
rows. Dataset IDs in both tables have the prefix `zenodo-14043236-`.

| Dataset | Reference | Reference points | Scored points | Recall | Precision | F1 | RMSE (px) | Debiased RMSE (px) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `eb1-test` | TrackMate | 1,477 | 2,554 | 0.926 | 0.536 | 0.679 | 0.460 | 0.462 |
| `eb1-train` | TrackMate | 1,675 | 2,578 | 0.922 | 0.599 | 0.727 | 0.497 | 0.495 |
| `isbi-mt-snr7-low` | Simulator | 6,428 | 6,138 | 0.949 | 0.994 | 0.971 | 1.756 | 0.399 |
| `isbi-mt-snr7-high` | Simulator | 71,019 | 60,371 | 0.798 | 0.939 | 0.863 | 1.549 | 0.757 |
| `ccr5-test` | TrackMate | 3,054 | 4,340 | 0.951 | 0.669 | 0.786 | 0.560 | 0.590 |
| `lysosome-test` | TrackMate | 8,617 | 9,524 | 0.793 | 0.718 | 0.753 | 0.591 | 0.620 |

| Dataset | MOTA | MOTP (px) | IDF1 | ID switches | Purity | Target effectiveness | Fragments per reference track | Fragmentations |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `eb1-test` | −0.141 | 0.323 | 0.317 | 390 | 0.264 | 0.615 | 1.97 | 31 |
| `eb1-train` | 0.024 | 0.345 | 0.328 | 471 | 0.287 | 0.584 | 2.11 | 45 |
| `isbi-mt-snr7-low` | 0.937 | 1.723 | 0.936 | 44 | 0.969 | 0.930 | 1.07 | 51 |
| `isbi-mt-snr7-high` | 0.673 | 1.469 | 0.618 | 5,249 | 0.710 | 0.646 | 1.75 | 4,929 |
| `ccr5-test` | 0.391 | 0.371 | 0.552 | 277 | 0.639 | 0.695 | 1.87 | 23 |
| `lysosome-test` | 0.403 | 0.421 | 0.565 | 670 | 0.677 | 0.603 | 1.65 | 165 |

At SNR 7, higher ISBI density reduces point recall from 0.949 to 0.798 and
IDF1 from 0.936 to 0.618. The high-density result misses 14,320 of 71,019
reference points. The median along-axis offset is −1.71 px at low density
and −1.40 px at high density. The debiased RMSE measures the residual
scatter after this offset is removed. The [offset analysis](../docs/DATA_WORKFLOW.md#8-running-the-benchmark)
describes the annotation convention and spot scale.

A scorer control shuffles identities within each frame, leaving point F1
at 0.971192 and reducing IDF1 from 0.935859 to 0.128124. A `(+5, +5)` px
position offset gives F1 of 0.003979 and IDF1 of 0.003820. Run both controls
on the low-density ISBI row.

```bash
PYTHONPATH=python/src .venv/bin/python scripts/benchmark_real.py --table-thresholds \
  --only zenodo-14043236-isbi-mt-snr7-low --negative-control --seed 123 \
  --out out/benchmark-real-controls.csv
```

## Limits

TrackMate precision, MOTA and IDF1 measure agreement with a selected set of
tracks. Classifying detections reported by only one analysis requires
independent annotation. The benchmark contains zero human-annotated microscopy
datasets.

ISBI uses simulated 512 × 512 px sequences, with 625 tracks at low density and
6,743 at high density. The two SNR 7 conditions measure the effect of density
at that signal level. The challenge's α, β, JSC and JSCθ use a 5 px
whole-track matching procedure. Run [`scripts/isbi_parity.py`](../scripts/isbi_parity.py)
to check the separate scorer against the challenge specification. See
[Chenouard et al. (2014)](https://doi.org/10.1038/nmeth.2808) for the challenge
and the [dataset catalog](DATA.md) for the ISBI data terms.

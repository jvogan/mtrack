# Tracking with the direct adapter and the full workflow

How much do preprocessing, detector tuning and track filtering affect scores
on the same simulated movies? The direct adapter and the full workflow
produce different detection and identity scores across six presets. The
effect depends on the preset.

## Method

Both workflows use the same six preset seeds and a 3 px scoring radius
with these commands.

```bash
export PYTHONPATH=python/src
.venv/bin/python scripts/benchmark.py --pipeline mtrack --out out/benchmark-direct
.venv/bin/python scripts/benchmark.py --pipeline product --out out/benchmark-product
```

The direct adapter (`validate.load_pipeline("mtrack")`) calls
`detect_spots` on the unprocessed movie, then links the detections. The DoG
defaults are `sigma_px=1.5`, `threshold_snr=5.0`, `min_separation_px=3.0`
and `edge_margin_px=3.0`. The adapter retains all linked tracks.

The full workflow (`mtrack.cli.track`) subtracts a Gaussian background,
estimates the four detector settings from the movie, and requires five
detected points per retained track. Both workflows use a trusted calibration
when linking. `mtrack.cli.track` runs dynamics and QC on its filtered result.
Both benchmark modes score against the same simulator truth with
`mtrack.validate.score`.

## Results

| Preset | Workflow | Precision | Recall | F1 | RMSE (nm) | MOTA | IDF1 | ID switches | Purity |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `easy` | Direct | 0.836 | 0.968 | 0.897 | 84.7 | 0.769 | 0.878 | 2 | 0.825 |
| `easy` | Full | 0.886 | 0.911 | 0.898 | 63.7 | 0.777 | 0.866 | 4 | 0.870 |
| `realistic_tirf` | Direct | 0.848 | 0.961 | 0.901 | 101.5 | 0.782 | 0.866 | 10 | 0.832 |
| `realistic_tirf` | Full | 0.947 | 0.918 | 0.932 | 88.7 | 0.863 | 0.915 | 5 | 0.942 |
| `bleaching` | Direct | 0.929 | 0.623 | 0.746 | 103.4 | 0.563 | 0.713 | 20 | 0.920 |
| `bleaching` | Full | 0.980 | 0.569 | 0.720 | 87.5 | 0.555 | 0.690 | 5 | 0.971 |
| `drifting` | Direct | 0.915 | 0.974 | 0.943 | 92.8 | 0.881 | 0.938 | 3 | 0.912 |
| `drifting` | Full | 0.981 | 0.963 | 0.972 | 76.3 | 0.944 | 0.961 | 1 | 0.977 |
| `crowded` | Direct | 0.914 | 0.941 | 0.927 | 96.9 | 0.841 | 0.876 | 79 | 0.885 |
| `crowded` | Full | 0.908 | 0.906 | 0.907 | 79.3 | 0.805 | 0.854 | 63 | 0.873 |
| `low_snr` | Direct | 0.948 | 0.728 | 0.824 | 119.3 | 0.657 | 0.710 | 47 | 0.890 |
| `low_snr` | Full | 0.939 | 0.565 | 0.706 | 111.9 | 0.518 | 0.614 | 16 | 0.864 |

Full-precision results are in the [direct CSV](../examples/benchmark_results.csv)
and [full-workflow CSV](../examples/product_benchmark/benchmark_results_product.csv).

### Linking-gate control

The gate control uses the same six movies and holds each workflow's
detections and filter fixed. Read the realized distance from
`result.params["link"]["max_distance_px"]`. To exchange gates, select the
preset with `--presets` and pass the other workflow's distance as
`--param link_max_distance_px=<distance>` for the direct adapter or
`--param max_distance_px=<distance>` for the full workflow. The automatic
distance comes from the nearest-neighbor percentile in both workflows.

| Preset | Direct gate (px) | Full-workflow gate (px) |
|---|---:|---:|
| `easy` | 10.937 | 11.023 |
| `realistic_tirf` | 11.465 | 11.372 |
| `bleaching` | 12.154 | 12.171 |
| `drifting` | 11.279 | 11.190 |
| `crowded` | 11.096 | 11.056 |
| `low_snr` | 17.399 | 17.714 |

At six-decimal precision, the only IDF1 change after exchanging gates
was +0.000187 for the direct adapter on `crowded`. The measured gate
differences explain little of the IDF1 divergence between the workflows.

### Seed control

Running both workflows on each preset at seeds 0, 1 and 2 gave 18 paired
movies. Full-workflow recall was lower in each pair. Full-workflow IDF1 was
higher for `realistic_tirf` and `drifting` at all three seeds, and lower for
`bleaching` at all three. The direction varied for `easy`, `crowded` and
`low_snr`. For `crowded`, full-workflow purity was higher at seeds 0–2
and lower at the preset's canonical seed 3 (0.873 versus 0.885).

```bash
PYTHONPATH=python/src .venv/bin/python - <<'PY'
from mtrack import cli, synth, validate

direct, _ = validate.load_pipeline("mtrack")
for preset in ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr"):
    for seed in (0, 1, 2):
        movie, truth = synth.simulate_preset(preset, seed=seed)
        a = validate.score(direct(movie), truth, match_radius_px=3)
        b = validate.score(cli.track(movie), truth, match_radius_px=3)
        print(preset, seed, *(b[key] - a[key] for key in ("recall", "idf1", "track_purity")))
PY
```

## Limits

The paired tests isolate workflow choices on simulated movies with known
positions and identities. The results cover these presets and gates. The
[controlled crowding sweep](QC_CROWDING.md) measures the effect of much larger
gate changes with the detections held fixed.

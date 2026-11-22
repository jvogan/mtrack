# How detector thresholds change EB-comet counts

On CIL:40366, the threshold accounts for most of the difference between DoG
and steerable detection in this experiment. On the same 60 frames, DoG
reports 267 detections at a threshold of 27.5 and 18,231 at 8.8. An independent
cell mask and three visual crops test where the additional detections occur.

## Method

Use the cached registered `cil-40366-eb1` and
`zenodo-4501412-eb3-timelapse` movies. The experiment compares DoG on the
complete movie with steerable detection on its first 60 frames. Both use
channel 0, Gaussian background subtraction with a 15 px radius, centroid
refinement, a two-frame gap limit and a five-frame track filter.
The comparison exchanges thresholds on identical preprocessed pixels.

The tables record the run with the listed parameters, and the current command repeats the experiment with today's parameter selection, so its figures can differ.

The script writes `out/detect-consistency/comparison.json` with all realized
parameters, plus full-frame and crop overlays for frames 0, 30 and 59.
Run `PYTHONPATH=python/src .venv/bin/python scripts/detect_consistency.py`
to repeat the comparison with the installed parameter selector.

### Realized settings and counts

| Movie | Detector | Frames | Sigma (px) | Separation and margin (px) | Threshold | Selector | Link gate (px) | Detections | Linked / analyzed tracks |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|
| CIL | DoG | 93 | 1.305 | 2.6 | 27.5 | Knee | 20.0 | 300 | 125 / 27 |
| CIL | Steerable | 60 | 1.305 | 2.6 | 8.8 | Static background | 14.080027275402562 | 16,030 | 2,129 / 1,321 |
| EB3 | DoG | 127 | 1.369 | 2.7 | 20.0 | Static background | 9.14231284311744 | 16,204 | 2,080 / 1,300 |
| EB3 | Steerable | 60 | 1.454 | 2.9 | 7.9 | Noise floor | 9.024358580395369 | 19,002 | 2,397 / 1,498 |

CIL supplies 2 s/frame and no measured pixel size. The 20 px gate uses
the experiment's 0.1 µm/px placeholder. Both EB3 runs use TIFF metadata
(0.26666673777779676 µm/px and 10.000061988830566 s/frame).

### Threshold exchange

Each count uses frames 0–59. Thresholds are in units of the detector
response's standard deviation, so exchanging them tests sensitivity.

| Movie | Detector | Higher threshold | Detections | Lower threshold | Detections |
|---|---|---:|---:|---:|---:|
| CIL | DoG | 27.5 | 267 | 8.8 | 18,231 |
| CIL | Steerable | 27.5 | 456 | 8.8 | 16,030 |
| EB3 | DoG | 20.0 | 15,369 | 7.9 | 29,757 |
| EB3 | Steerable | 20.0 | 12,063 | 7.9 | 19,002 |

At their selected thresholds the two EB3 detectors report 256.15 and 316.70
detections/frame, a 1.24-fold difference. The 2,397 steerable tracks count
identities accumulated across the 60 frames.

### Cell region and visual counts

For each frame, the script blurs the image at σ = 12 px, applies a triangle
histogram threshold, removes components below 0.5% of frame area, fills holes
and dilates the mask by 6 px. This mask uses low-frequency fluorescence and
does not use either set of detections. A density ratio of 1 would indicate
uniform spatial density.

| Movie | Detector | Detections outside mask | Outside fraction | Exterior pixel fraction | Outside / inside density |
|---|---|---:|---:|---:|---:|
| CIL | DoG | 1 | 0.375% | 58.399% | 0.00268 |
| CIL | Steerable | 764 | 4.766% | 58.593% | 0.03537 |
| EB3 | DoG | 2 | 0.013% | 61.045% | 0.000083 |
| EB3 | Steerable | 347 | 1.826% | 61.057% | 0.01186 |

In the CIL 180 × 180 px crop (rows 150–330 and columns 385–565, zero-based
with exclusive upper bounds), frames 0, 30 and 59 contain roughly 25–35,
25–35 and 25–32 visible candidates. DoG at 27.5 detects zero in each crop.
At 10, it detects 30, 29 and 25. Steerable at 8.8 detects 35, 31 and 30.

To test either DoG cutoff on the CIL crop, run the fixed detector on the
first 60 frames and count its reported coordinates inside the crop.

```bash
PYTHONPATH=python/src .venv/bin/python - <<'PY'
from mtrack import datasets, detect, preprocess

movie = datasets.load("cil-40366-eb1", frame_range=(0, 60), fetch_if_missing=False)
pixels, _ = preprocess.preprocess(movie)
for threshold in (10, 27.5):
    points = detect.detect_spots(pixels, method="dog", sigma_px=1.305,
                                threshold_snr=threshold, min_separation_px=2.6,
                                edge_margin_px=2.6)
    crop = points[points.y_px.between(150, 330, inclusive="left")
                  & points.x_px.between(385, 565, inclusive="left")]
    counts = crop.groupby("frame").size()
    print(threshold, [int(counts.get(frame, 0)) for frame in (0, 30, 59)])
PY
```

In the EB3 crops, DoG detects 96, 97 and 31, while steerable detects 98, 100
and 111. The extra detections at frame 59 include faint maxima whose identity
is unclear in the image. The nocodazole-associated count drop around frame 70
falls beyond this common window.

### Threshold selection on structured background

The static-background proxy accepts at most 2% of detections recurring at
fixed positions in more than a quarter of sampled frames. The CIL
steerable sweep meets that criterion across a wide range of counts.

| Threshold | Detections/frame | Static fraction |
|---:|---:|---:|
| 8.8 | 267.000 | 0.0153 |
| 10 | 233.583 | 0.0105 |
| 12 | 183.458 | 0.0075 |
| 15 | 118.167 | 0.0113 |
| 20 | 39.750 | 0.0084 |
| 25 | 12.583 | 0 |
| 30 | 4.958 | 0 |

Among 16 CIL windows of 20–93 frames, the DoG selector under test chose either
8–12 with the static proxy (194–326 detections/frame) or 26.5–29 at a
tied-count knee (1.3–7.7/frame). The high knees consisted of three neighboring
thresholds with the same median count over ten sampled frames. The
[threshold documentation](../docs/SCIENCE.md) describes the automatic
selection and the `detection_count_threshold_dependent` QC flag.

## Limits

The crop counts are unblinded visual estimates. The cell mask establishes
that the detections are concentrated inside the fluorescent cell region.
It cannot distinguish comets from intracellular haze, vesicles or filament
texture. These movies lack annotations for measuring precision, recall and
identity accuracy.

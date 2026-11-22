# Real EB3 kymograph review example

Open `eb3-growth-review.kymograph.html` to inspect a kymograph built from a
real, calibrated EB3-GFP movie. The fixed line crosses several visible diagonal
comet streaks during source frames 0–58.

This is a review example, not ground truth. It deliberately opens with:

- zero measurements;
- a proposed ROI that requires a human decision;
- unknown biological direction; and
- the `comet_marks_growth_only` limitation.

This is also an **undersampled UI example, not a publishable growth-rate
example**. Its ~10 s cadence is five times slower than the 2 s upper edge of
the documented plusTipTracker tested regime, and 0.267 µm/px is above the
~0.250 µm/px error threshold in `docs/SCIENCE.md`. You may confirm direction
and draw a visible streak to exercise review and arithmetic, but do not report
the resulting number as a biological rate from this acquisition.

Classification is limited to a visible growth streak because an EB3 comet
disappearing does not distinguish catastrophe, shrinkage, pause, bleaching,
focal-plane loss, or a missed observation.

The source metadata provide 0.2666667378 µm/px and 10.00006199 s/frame, so the
unit conversion used by the review arithmetic is:

```text
rate (µm/min) = slope (px/frame) × 0.2666667378 × 60 / 10.00006199
              ≈ slope (px/frame) × 1.59999
```

That conversion is dimensionally correct; calibration alone does not repair
temporal or spatial undersampling.

Rebuild the artifacts and provenance manifest with:

```bash
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
  zenodo-4501412-eb3-timelapse
PYTHONPATH=python/src .venv/bin/python scripts/demo_eb3_kymograph.py
```

The source TIFF remains under gitignored `data/`. It is CC-BY-4.0; attribution,
the source digest, the modifications made, output hashes, and the limits of the
example are recorded in `manifest.json`.

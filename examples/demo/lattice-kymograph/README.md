# Real lattice kymograph review

This example samples an individual microtubule arm in eLife Video 1 from
Roostalu et al. (2020), *The speed of GTP hydrolysis determines GTP cap size
and controls microtubule stability*, eLife 9:e51992,
[doi:10.7554/eLife.51992](https://doi.org/10.7554/eLife.51992). The article
page describes the supplement as iSCAT imaging of **unlabeled** human wildtype
tubulin microtubules growing from immobilized seeds at 30 °C. The video is
listed under the article's **CC BY 4.0** terms. Attribution and the change
notice are in [manifest.json](manifest.json) and in the standalone HTML footer.

The signal is a continuously visible lattice in label-free iSCAT contrast; it
is not a fluorescent tubulin channel or an EB comet. In source frames 30 and
60, an arm runs down and right from a persistent bright junction and reaches
farther along the same diagonal; frame 96 has no clearly visible distal arm
beyond that junction. The fixed proposed ROI follows this arm from just beyond
the junction to about 17 pixels along the line beyond its largest clearly
visible extent.
Its 5 px width accommodates the filament and the lossy source rendering. The
kymograph shows the apparent end excursion, but late signal loss alone does not
prove shrinkage or catastrophe. End polarity remains unknown; the record stores
zero measurements and no phase labels. Reviewers can inspect the source frames
and draw phase segments in the standalone HTML after confirming the same
filament and deciding which end is visible.

## Reproduce

```bash
curl -L --fail --silent --show-error \
  -o data/elife-51992-video1.mp4 \
  'https://static-movie-usa.glencoesoftware.com/mp4/10.7554/105/7f92cecc668d3938c94c1f2d40b8355aa8d31367/elife-51992-video1.mp4'
PYTHONPATH=python/src .venv/bin/python scripts/demo_lattice_kymograph.py
```

The builder checks the pinned source byte count and SHA-256 before reading the
movie. If mtrack has no local video backend, install its optional decoder with
`.venv/bin/python -m pip install -e 'python[video]'`. The downloaded MP4 lives
in gitignored `data/` and is not committed.

## Calibration and limits

The approximate spatial scale is derived from the video's 5 µm scale bar,
measured as 47 decoded pixels (`5 / 47 = 0.10638 µm/px`). The burned-in time
stamps advance nonuniformly between frames. The MP4's 30 fps is playback rate,
not acquisition cadence, so the kymograph uses a frame axis and produces no
µm/min rate. The video is a contrast-processed 8-bit H.264 delivery copy, so its
intensities are qualitative and unsuitable for photometry or SNR measurement.

The output directory contains the mtrack record, self-contained HTML, and a
manifest with source/license attribution, source and output hashes, calibration
provenance, the ROI inspection frames (0, 30, 60, and 96), ROI geometry, and
measurement scope. The copied HTML carries its own visible DOI and CC BY 4.0
attribution footer. This is a face-validity review artifact, not ground truth
or a benchmark.

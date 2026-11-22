# Third-party data and derived demonstration media

The MIT software licence does not cover third-party microscopy data. Each
movie stays under its source's terms: `data/registry.json` records them for the
datasets `mtrack.datasets` fetches, and the sections below record them for
every source this repository uses. The plugin and Python wheel contain registry
metadata, not the movie bytes.

## EB3 nocodazole demonstration

- Source: *Example data from timelapse fluorescence imaging experiments*
- Creators: E.K. Mahlandt, J.J.G. Arts, and J. Goedhart
- Record: <https://doi.org/10.5281/zenodo.4501412>
- Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- Changes: mtrack selected and contrast-scaled source frames, overlaid its own
  comet detections and annotations, assembled the before/after JPEG, and
  rendered the companion MP4. The source creators do not endorse these
  derivatives.

The precise source hash, analysis parameters, output hashes, and modification
record are in `examples/demo/eb3-nocodazole/manifest.json`.

## EB1 reference comparison, numbers only

- Movie: Movie 2 of *The dynamic behavior of the APC-binding protein EB1 on the
  distal ends of microtubules*, Y. Mimori-Kiyosue, N. Shiina and S. Tsukita,
  Curr Biol 10:865–868 (2000), <https://doi.org/10.1016/S0960-9822(00)00600-X>
- Terms: the movie is the publisher's supplementary material, under Elsevier's
  user licence: non-commercial use, with no redistribution, display or
  adaptation. This repository does not redistribute the movie or any picture
  made from it. The article page above links to it.
- Frames and tracking reference: *Subcellular behavior model enables highly
  precise temporal super-resolved live-cell imaging* by Zixian Zhang,
  <https://doi.org/10.5281/zenodo.14043236>, deposited under CC BY 4.0. Its
  `REAL.zip` holds the movie as 68 frames in a train and a test split, each
  with TrackMate v7.12.2 tracks.
- What ships: the numbers mtrack measured against that TrackMate output, in
  `examples/demo/eb1-reference/manifest.json` and the two EB1 rows of
  `examples/benchmark_real.csv`.

The registry entries `zenodo-14043236-eb1-test` and `zenodo-14043236-eb1-train`
are tier `noncommercial`, so a fetch needs the opt-in:
`python -m mtrack.datasets fetch zenodo-14043236-eb1-test --allow-noncommercial`.
The TrackMate output is agreement data, not biological ground truth.

## Hybrid benchmark numeric derivatives

The frozen tables in `examples/hybrid_benchmark/` contain no source microscopy
pixels. They report measurements from transformed crops of two CC BY 4.0
acquisitions:

- *Example data from timelapse fluorescence imaging experiments* by E.K.
  Mahlandt, J.J.G. Arts, and J. Goedhart, DOI 10.5281/zenodo.4501412.
- *Live-cell imaging of LLC-PK1 cells microtubule dynamics* by Alejandro
  Linares, DOI 10.5281/zenodo.6850280.

Changes: mtrack cropped registered frame windows, retained a low-frequency real
background, Fourier-phase-scrambled and noise-matched the high-frequency
residual, quantised the transformed background, injected deterministic
synthetic comets, ran the tracker, and produced numeric benchmark tables and
receipts. The source creators do not endorse these derivatives. Exact source
and output hashes, frame windows, parameters and limitations are recorded
beside the artifacts.

## Restricted models

mtrack does not use SAM 3 and does not depend on it. It ships no SAM 3 code or
weights, and no SAM 3-produced mask, figure or result. Meta's custom, non-OSI
SAM License (<https://github.com/facebookresearch/sam3/blob/main/LICENSE>)
governs SAM 3, and its official checkpoints are gated. By this project's
policy, SAM 3 output is not for shipped generated media, and the release
metadata gate refuses SAM 3-produced media.

Before using any model, check the licence of its code and the licence of its
checkpoint separately. Use gated weights only after accepting the gate's terms.

## EB3 kymograph-review demonstration

- Source: *Example data from timelapse fluorescence imaging experiments*
- Creators: E.K. Mahlandt, J.J.G. Arts, and J. Goedhart
- Record: <https://doi.org/10.5281/zenodo.4501412>
- Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- Changes: mtrack loaded source frames 0–58, maximum-projected those frames,
  sampled the raw intensities along a fixed three-pixel-wide line, and packaged
  the resulting kymograph record and self-contained HTML review page. The
  source creators do not endorse these derivatives.

The precise source hash, fixed ROI, analysis parameters, output hashes,
calibration limits, and modification record are in
`examples/demo/eb3-kymograph/manifest.json`. The example contains zero saved
measurements and is a UI/review artifact, not biological ground truth.

## Lattice kymograph-review demonstration

- Source: Video 1 of *The speed of GTP hydrolysis determines GTP cap size and
  controls microtubule stability*, eLife 9:e51992 (2020)
- Creators: J. Roostalu, C. Thomas, N.I. Cade, S. Kunzelmann, I.A. Taylor, and
  T. Surrey
- Record: <https://doi.org/10.7554/eLife.51992>
- Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- Changes: mtrack decoded the H.264 supplementary video to grayscale,
  maximum-projected its 97 frames, sampled the intensities along a fixed
  5-pixel-wide line, and packaged the resulting kymograph record and
  self-contained HTML review page with a visible attribution footer. The source
  creators do not endorse these derivatives.

The precise source hash, fixed ROI, scale-bar calibration, output hashes, and
modification record are in `examples/demo/lattice-kymograph/manifest.json`.
The source video is a contrast-processed 8-bit delivery copy, so the sampled
intensities are qualitative. The example contains zero saved measurements and
is a UI/review artifact, not biological ground truth.

## Neuron EB3 movies, DMSO and taxol

- Source: *Microtubule retrograde flow retains neuronal polarization in a
  fluctuating state*
- Creators: M. Schelski and F. Bradke
- Record: <https://zenodo.org/records/7114108> (published 2022-09-28), archive
  `figS15_raw_data.zip`; also on Dryad, <https://doi.org/10.5061/dryad.2fqz612s8>
- Paper: Sci Adv 2022, <https://doi.org/10.1126/sciadv.abo2336>
- Licence: [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)
- Changes: mtrack took 12 EB3-mNeonGreen neuron movies (DMSO and 6 nM taxol,
  one imaging session), split each at frame 61 into before and after halves,
  and wrote the pixel size (0.147 µm) and frame interval (1 s) from the
  deposit's `movieData.mat` into the OME metadata. The source creators do not
  endorse these derivatives.

README's DMSO against taxol numbers and the control-neuron demo come from these
movies. The movie bytes are not in the repository: `data/demo/neurons` and
`data/demo/neurons-more` are git-ignored.
`python scripts/fetch_demo_movies.py` fetches the twelve source movies from the
archive and rebuilds these files, checked against pinned pixel checksums;
`--movie NAME` fetches one of them.
The README pictures `docs/images/mtrack-banner.png`,
`docs/images/claude-science-viewer.png`, `docs/images/kymograph-track-276.png`,
`docs/images/taxol-against-dmso.png` and `docs/images/regions-cell-body.png`
show mtrack's tracks and results on these movies, as does the demo film
`docs/media/mtrack-demo.mp4` outside its z-stack scene.

## HeLa EB3 z-stack, lattice light-sheet

- Source: *u-track 3D: measuring and interrogating dense particle dynamics in
  three dimensions*, example data, archive `prometaphase.zip`
- Creators: P. Roudot, K. Dean and W. Legant (imaging as cited on the deposit page)
- Record: <https://zenodo.org/records/6881276>
- Related paper: David et al., J Cell Biol 2019,
  <https://doi.org/10.1083/jcb.201805044>
- Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- Changes: mtrack stacked the first 40 EB3 volumes (channel 1) as one TZYX movie
  and wrote 0.1 µm per pixel, a 0.216 µm z step and 1 s per volume, from the
  deposit's tutorial script, into the OME metadata. The source creators do not
  endorse this derivative.

`docs/images/zstack-plane-ranking.png` shows mtrack's plane survey of this
derivative, with each plane's detections drawn on it.
`docs/images/claude-science-zstack-3d.png` and the z-stack scene of the demo
film `docs/media/mtrack-demo.mp4` show mtrack's 3D view of it.

## Single-molecule TIRF figures

- Source: BioStudies `S-BIAD2078`, *NuMA is a mitotic adaptor protein that
  activates dynein and connects it to microtubule minus ends*
  ([source paper](https://doi.org/10.1083/jcb.202408118)), file
  `2a_N-L 200-100.stk`
- Record: <https://doi.org/10.6019/S-BIAD2078>
- Licence: [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)
- Changes: `docs/images/real-tirf-frame.png` is one frame of the 488 nm
  mEGFP-dynein channel and `docs/images/real-tirf-maxprojection.png` its
  maximum projection over 200 frames (`docs/REAL_DATA_RESULTS.md` §1). The
  source creators do not endorse these derivatives.

The movie bytes are not in the repository; `data/registry.json` entry
`biostudies-sbiad2078-numa-lis1-stk` records the download and its checksum.

## Synthetic media generated by this project

These files hold no third-party data. This project generated them from
synthetic movies, under the MIT licence:

- `examples/viewer-demo.html`: `viewer/make_demo.py`, from a comet movie it
  draws with numpy.
- `examples/synthetic_frame.png`, `examples/synthetic_kymograph.png`:
  `scripts/benchmark.py` (`make_example_figures`), from `mtrack.synth`.
- `examples/benchmark_summary.png`, `examples/benchmark_summary_baseline.png`,
  `examples/product_benchmark/benchmark_summary_product.png`:
  `scripts/benchmark.py` (`make_summary_figure`), from runs on the
  `mtrack.synth` presets.

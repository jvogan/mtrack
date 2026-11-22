# Microtubule datasets and reference tracks

## The negative result

The catalog contains no real EB1 or EB3 movie with frame-exhaustive human
annotations and track identities. The real EB1 splits carry TrackMate output,
and the Schelski and Bradke archive carries plusTipTracker output. Agreement
with either reference measures agreement with the deposited tracks. The
independent ISBI simulator and `mtrack.synth` supply known point coordinates
and identities for accuracy measurements.

## Inspect and verify the data

Use the dataset CLI from the repository root to inspect the source, size,
SHA-256, calibration and licence before fetching.

```bash
export PYTHONPATH=python/src
.venv/bin/python -m mtrack.datasets list
.venv/bin/python -m mtrack.datasets info zenodo-14043236-eb1-test
bash scripts/fetch_test_data.sh --allow-noncommercial zenodo-14043236-eb1-test
```

The [registry](../data/registry.json) records archive identities and fetch
terms. `[V]` (verified) means bytes were inspected. `[U]` (unverified) marks a
record without inspected bytes. Fetches verify size, file signatures and the
registered SHA-256. Byte counts below describe the named download. The
[dataset workflow](../docs/DATA_WORKFLOW.md) covers calibration overrides and
licence opt-ins.

## Real EB-comet movies

### CIL:40366

Patricia Wadsworth and U Serder Tulu, CIL:40366 (2012), RRID:SCR_003510.
GFP-EB1 in LLC-PK1 pig kidney epithelial cells, imaged by spinning-disk
confocal microscopy. The public-domain OME-TIFF is 62,400,000 bytes and
contains 93 uncompressed `uint16` frames in `TYX` order (515 × 650 px per
frame). CIL requests courtesy credit. [Dataset record](https://doi.org/10.7295/W9CIL40366)

The CIL record gives a 2 s interval. The TIFF lacks `TimeIncrement`, `DeltaT`
and `PhysicalSizeX`, and CIL's pixel size field is empty. The registered load
supplies the 2 s interval. Spatial calibration and reference tracks are
unavailable.

### Zenodo 4501412

`EB3-timelapse.tif` (33,396,000 bytes, CC-BY-4.0) has 127 frames of
512 × 512 px, with nocodazole added during the acquisition. TIFF metadata
gives 0.26666673777779676 µm/px and 10.000061988830566 s/frame. The
[temporal-sampling study](SAMPLING.md) tests whether tracks from these frames
support growth measurements. The deposit supplies no reference tracks.
[Dataset record](https://doi.org/10.5281/zenodo.4501412)

### SSBD:11740

Tsukita et al. (2023), `339-Tsukita-Cobl`, `FigS1C_MovieS2.tif`
(155,203,007 bytes). Confocal images of Eph4 mouse epithelial cells at
0.04 µm/px and 3 s/frame. The 74 uncompressed 1024 × 1024 `uint16` planes
are 37 timepoints with two channels (`channels=2 slices=37`). Channel 1 is
mCherry-ZO-1 and channel 2 is Venus-EB1. Sampled EB1 intensities span
331–2,154 over roughly 990 levels. No reference tracks are supplied.
[Dataset project](https://ssbd.riken.jp/database/project/339-Tsukita-Cobl/)

The database project page says CC BY without a version. The SSBD repository
page gives CC BY-NC 4.0 for the same deposit. mtrack uses the non-commercial
tier for this entry.

### Zenodo 6850280

Apoptotic and healthy LLC-PK1 cells expressing mEmerald-EB3, both CC-BY-4.0.
Each TIFF has 167 `uint8` timepoints. The apoptotic file is 650 × 650 px and
70,590,287 bytes. The healthy file is 1100 × 1200 px and 220,472,787 bytes.
Both declare time as ImageJ `slices` and leave the unit at `inch`. The deposit
supplies the calibration of 43 nm/px and 2 s/frame. Neither sequence has
reference tracks. [Dataset record](https://doi.org/10.5281/zenodo.6850280)

### Zenodo 7114108

Schelski and Bradke (2022), one-minute neuron acquisitions with EB3-mNeonGreen.
`figS15_raw_data.zip` is 9,006,917,843 bytes with licence ID `cc-zero`. It
contains 200 movies (62.9–64.0 MB each), 390 TIFF masks and plusTipTracker
output in `TrackingPackage/mtTracks/`. A range-extracted movie contains 121
uncompressed 512 × 512 `uint16` frames. This member is 43,203,726 bytes
compressed and 63,452,864 bytes uncompressed. Its header says `unit=cm`
and lacks resolution tags. The archive supplies no independent annotations.
[Dataset record](https://doi.org/10.5281/zenodo.7114108)

### Zenodo 6881276

The u-track3D prometaphase acquisition contains 150 timepoints with EB3 and
CENPA channels. `prometaphase.zip` is 737,794,044 bytes, CC-BY-4.0. Each
timepoint is a 51-plane lattice light-sheet volume
(`IYX`, 51 × 273 × 247, `uint16` in the sampled file). The tutorial supplies
100 nm/px in-plane, 216 nm between planes and 1 s per volume. The TIFF lacks
calibration tags, and its generic `I` axis needs to be interpreted as Z.
No reference tracks are supplied. [Dataset record](https://doi.org/10.5281/zenodo.6881276)

## Journal movies and measurements

| Source | Data | Terms |
|---|---|---|
| Roostalu et al., eLife 51992, Video 4 | In-vitro mGFP-EB3 on growing human microtubules. 352 × 350 px, 97 frames, H.264. Scale and time overlays give 0.1064 µm/px and 5.27 s/frame. | CC-BY-4.0. [Article and videos](https://doi.org/10.7554/eLife.51992) |
| Hill et al., BMC Neural Development 7:34, Movies 1–7 | EB1-GFP in Drosophila dendrites in vivo. Grayscale 512 × 512 px MJPEG with 120, 200, 188, 184, 173, 120 and 164 frames, and about 1.7–2.0 s/frame from timestamps. Diffuse fluorescence and saturated cell bodies reduce comet contrast. | CC-BY-2.0. [Article and movies](https://doi.org/10.1186/1749-8104-7-34) |
| PLOS ONE MARK2, Videos S1–S3 | H.264, 61 frames each. S1 is 1264 × 418 px (3,715,301 bytes), S2 is 2268 × 804 px (6,875,947 bytes), and S3 is 1052 × 574 px (1,510,368 bytes). S2 shows mKO-EB3 in U2-OS cells, with three panels and 3.0 s/frame from timestamps. Select one panel before analysis. | Publisher originals are CC0. [Article and videos](https://doi.org/10.1371/journal.pone.0041413) |
| Meka et al., axon formation | EB3 movies and PDFs of displacement, track duration and speed. Stage 1 is 560 × 252 px, 151 frames, 8-bit MJPEG with raw and processed views side by side. Stage 2, Stage 3 and Figure S7 control are 2,545,062, 34,197,538 and 3,315,952 bytes. | CC-BY-4.0. [Dataset record](https://doi.org/10.17632/cvk3nf2mpr) |
| Geisterfer et al., microtubule growth rates and local density | `GrowthRates.xlsx` (2,512,357 bytes) supplies a growth-rate distribution. The deposit contains no imagery. | CC-BY-4.0. [Dataset record](https://doi.org/10.17632/fj8rrmgwny) |
| PNAS 2301457120 | 16 in-vitro EB TIRF supplementary movies. | CC BY-NC-ND. [Article and movies](https://doi.org/10.1073/pnas.2301457120) |

The journal movies above have no frame-level reference tracks. Compression,
contrast stretching and overlays affect pixel values. Intensity statistics on
a delivery video describe the rendering. Published distributions provide
ensemble context without point-by-point validation.

The seven Hill et al. movies are 4,749,225, 7,308,855, 6,542,078,
8,567,591, 6,525,800, 6,871,362 and 2,192,859 bytes, in order.

## Restricted acquisitions

| Source | Data | Terms |
|---|---|---|
| CIL:22705, 22707, 22708 | CIL:22705 shows Alexa488-EB1 and rhodamine microtubules by in-vitro TIRF. It contains 49 timepoints at 2 s/frame, 356 × 355 px at 0.05 µm/px. | The three CIL records state copyright protected. |
| CIL:26570, 26571, 31264, 32024 | EB3-GFP series with 80–125 timepoints and 0.5 s intervals. | CC BY-NC-SA, with version unstated on the individual records. |
| Mendeley Data, plant cotyledon cells | Six M4V/MP4 movies of microtubule behavior, from 330,607 to 4,175,331 bytes. | CC BY-NC-ND 4.0. [Dataset record](https://doi.org/10.17632/mtvms3fpdk) |

## Other imaging and format fixtures

| Source | Data | Terms |
|---|---|---|
| OSF `hpvne` | In-vitro TIRF microtubules in a mechanotransduction study. `Movie5.avi` has 209 frames, 1024 × 1024 px, 7 fps playback, 8-bit MJPEG, 189 decoded grey levels and no spatial calibration. The AVI is 19,352,044 bytes. Sibling movies `Movie1.mp4`, `Movie3A.avi` and `Movie4B.avi` are 10,772,609, 626,958 and 67,948 bytes. | CC0 1.0 Universal. [OSF record](https://osf.io/hpvne/) |
| BioStudies `S-BIAD2078` | In-vitro single-molecule TIRF on static microtubules. `1a_MTs.tif` (530,222 bytes) is the single-frame 640 nm microtubule channel with 50 ms exposure. The companion `.stk` (1,051,221,309 bytes) is the 488 nm NuMA-Lis1 channel. It stores 2,000 planes in one IFD, with 2,000 timestamps spanning 101.747 s and a median 51 ms interval. Neither file specifies pixel size. | CC0. [Dataset record](https://doi.org/10.6019/S-BIAD2078) |
| BioStudies `S-JCBD-201412075`, Fig 1E `.stk` | EB3-mCherry in COS-7 cells. The ZIP is 3,171,821 bytes. The MetaMorph TIFF stores 25 planes in one IFD. | CC-BY-NC-SA. Local use only for this repository. [Dataset record](https://www.ebi.ac.uk/biostudies/studies/S-JCBD-201412075) |
| BioStudies `S-JCBD-201412075`, Fig 5A `.lsm` | GFP-KIF2A in control cells. The ZIP is 787,769 bytes. The Zeiss LSM uses RGB photometric interpretation and two samples per pixel. mtrack reports unsupported LSM input. | CC-BY-NC-SA. Local use only for this repository. [Dataset record](https://www.ebi.ac.uk/biostudies/studies/S-JCBD-201412075) |
| Fiji `FakeTracks.tif` | 825,571-byte smoke fixture without registered reference coordinates. | Licence not stated. [Registry](../data/registry.json) |
| Zenodo 15640817 | `Filament_Dataset.zip` is a 16,452,683-byte YOLO export. The pinned archive contains 397 shuffled 640 × 640 RGB JPEGs with 397 bounding-box label files. Frame order and track identities are absent. | CC-BY-4.0. [Dataset record](https://doi.org/10.5281/zenodo.15640817) |

## Reference datasets

### Zenodo 14043236 real acquisitions

`REAL.zip` (12,137,710 bytes) includes two EB1-GFP splits from
Mimori-Kiyosue et al. (2000), each with 34 TIFFs, 288 px wide × 352 px high,
and 8-bit intensities. The publisher's non-commercial user licence covers
the movie. The tracking output in Zenodo 14043236 is CC BY 4.0. The `_Tracks.xml` files identify the reference as
TrackMate v7.12.2 output. The train split has 419 tracks and 1,675 detections.
The test split has 399 tracks and 1,477 detections. Track lengths range from
2 to 25 frames with a median of 3. The TIFFs lack pixel size and frame
interval. The CCR5 receptor and lysosome test splits in the same archive
also have TrackMate references and lack physical calibration.
[Dataset record](https://doi.org/10.5281/zenodo.14043236)

The [registered benchmark](BENCHMARK_REAL.md) scores the retained tracks.
The DoG sweep below measures detector agreement on the test split with
Gaussian background subtraction and a 3 px assignment radius.

```bash
PYTHONPATH=python/src .venv/bin/python - <<'PY'
from mtrack import datasets, track, validate

dataset = "zenodo-14043236-eb1-test"
movie = datasets.load(dataset, fetch_if_missing=False)
reference = datasets.load_ground_truth(dataset)
for threshold in (5, 6, 7):
    result = track(movie, method="dog", sigma_px=1.7, threshold_snr=threshold,
                   min_separation_px=3.4, edge_margin_px=3.4, run_dynamics=False)
    scores = validate.score(result.detections, reference, match_radius_px=3)
    print(threshold, len(result.detections), scores["precision"],
          scores["recall"], scores["f1"], scores["localisation_rmse_px"])
PY
```

| Threshold (response σ) | Detections | Precision | Recall | F1 | RMSE (px) |
|---:|---:|---:|---:|---:|---:|
| 5 | 2,319 | 0.589 | 0.926 | 0.720 | 0.434 |
| 6 | 2,130 | 0.641 | 0.925 | 0.757 | 0.434 |
| 7 | 2,022 | 0.670 | 0.917 | 0.774 | 0.434 |

At threshold 5, 0.926 of TrackMate's points match a detection, with 0.434 px
RMSE among matched pairs. Extra detections remain unclassified without
independent annotations.

### ISBI 2012 MICROTUBULE

`SIMULATED-test.zip` (100,229,535 bytes) in Zenodo 14043236 contains two
512 × 512 px, 100-frame scenarios at SNR 7. The challenge XML root is
`TrackContestISBI2012`. It holds 625 tracks / 6,428 points at low density and
6,743 tracks / 71,019 points at high density. A neighbouring low-density
`_Tracks.xml` file is a TrackMate output with 700 tracks / 6,243 points.

Zenodo labels the mirror CC-BY-4.0. The upstream challenge terms limit use
to educational, research and not-for-profit purposes and prohibit
redistribution of the material or derivatives. The mtrack registry requires
`--allow-noncommercial` to fetch these rows. Credit Chenouard et al. (2014)
when reporting results. [Challenge paper](https://doi.org/10.1038/nmeth.2808)

The low-density benchmark RMSE is 1.756 px and the along-axis median offset
is −1.71 px (MAD 0.22 px). Removing the offset gives 0.399 px. The offset
analysis measures the distance between the annotated point, the observable
intensity maximum and the estimated position to distinguish annotation
conventions from estimator bias.

```bash
PYTHONPATH=python/src .venv/bin/python scripts/axis_offset_decomposition.py --frames 100
```

The two SNR 7 conditions isolate density within one independent simulator.
The [benchmark](BENCHMARK_REAL.md) reports per-frame scores. The challenge's
official whole-track scores use a separate matching procedure.

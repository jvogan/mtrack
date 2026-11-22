# Results on real microscopy data

Everything here is a run on real deposited data, not simulation. Each section
names the file, its licence, and what the run actually printed.

Unless a section names its own run, these runs were recorded on 2026-07-24 and
2026-07-25.

Find dataset IDs and licence terms in the [data manifest](../data/MANIFEST.md).

---

## 1. Single-molecule TIRF on static microtubules

**`data/tirf_timelapse.stk`** — BioStudies `S-BIAD2078`, **CC0**, 1,051,221,309
bytes verified. **2000 frames, 512×512, uint16**, real TIRF
(`_IllumSetting_=TIRF-488`, `_MagSetting_=x100 NikonTIRF`).

> **Classification.** The deposit's prose describes the assay as in-vitro
> growth. The file contains single-molecule TIRF of mEGFP-dynein on
> surface-immobilised, static microtubules in the presence of NuMA, dynactin
> and Lis1. The [source paper](https://doi.org/10.1083/jcb.202408118) observes
> processive
> dynein motility in this assay. The movie is the 488
> mEGFP-dynein channel; the microtubules are Atto647N-labelled and recorded in
> the companion channel. The file's 2000-element
> `DatetimeCreated` array gives **50.90 ms/frame over a 101.7 s span**, and a
> dynamic-instability assay typically runs for 10–30 minutes at
> seconds-per-frame. This file runs at 20 Hz for 102 seconds, which matches
> single-molecule kinetics. A maximum projection shows long, gently curved
> streaks consistent with motors moving along immobilised
> microtubule paths. There are no comets in this movie and the microtubule
> lattice does not grow.
>
> **The deposit prose says "100 ms exposure, 5 s time-lapse". The file says
> 50 ms exposure and 50.9 ms intervals.** The file is right. Running at the
> prose's `frame_interval_s=5.0` would scale every derived speed by **98x**, so
> the registry entry carries the file-derived interval.

This assay measures motor movement on static microtubules.

### Loading

    tifffile: pages=1   series[0].shape=(2000, 512, 512)   is_stk=True
    mtrack:   (2000, 512, 512) loaded in 4.9 s, calibration_source="assumed"

**All 2000 planes live in a single IFD.** A loader that walks the IFD chain
reports one frame and silently discards the movie; reading tifffile's resolved
series recovers all of them. This is the MetaMorph trap, confirmed on a real
1 GB file rather than a constructed one.

The loader recovers a median **0.051 s** frame interval from the 2000
`DatetimeCreated` values. The file carries no trustworthy pixel size, so the
aggregate calibration source is still `assumed`: 0.1 µm/px is a placeholder
while the temporal calibration is file-derived.

### What is in it

`docs/images/real-tirf-frame.png` — a single frame looks punctate: bright
mEGFP-dynein spots on noise. From one frame alone, processive and immobile
particles cannot be distinguished.

`docs/images/real-tirf-maxprojection.png` — a maximum projection over 200 frames
shows what is actually there: **dozens of long, clean,
straight-to-gently-curved streaks along the surface-immobilised microtubule
paths**. In this motor channel, those streaks are consistent with mEGFP-dynein
moving processively along the paths; they are not evidence of microtubule
polymerisation.

One frame misleads in both directions: it shows little to track, while the max
projection integrates moving motors into filament-like trajectories.

### Pipeline

With no pixel size, mtrack links this movie in pixel units, leaves the physical
summary fields empty and skips dynamics, because dynamics need both axes
calibrated.

    detect settings   method dog, sigma 0.89 px, threshold_snr 18.0
    detect            6,266 spots over 200 frames
    link              701 tracks, 189 with >= 5 frames
    path inflation    2.594×

### What QC flagged

On data it had never seen and without spatial calibration, the tool raised four
warnings, plus the `segments_from_comets` information flag:

| flag | message (abridged) |
|---|---|
| `no_calibration` | Spatial calibration is absent; 0.1 µm/px is assumed, so physical distances and speeds are placeholders even though the 0.051 s interval is metadata-derived. |
| `many_short_tracks` | The 5-frame filter removed 512 of 701 linked tracks (73.0%); 189 remain, far above the 25% warning threshold. |
| `linking_too_permissive` | The 2.0 px gate is **3.88×** the observed 95th-percentile step of 0.516 px. |
| `noise_dominated_tracking` | Median total path divided by principal-axis range is **2.594×**. In this out-of-domain motor movie the ratio does not distinguish localisation jitter from curved/backtracking motion or mislinking. |

**What the flags were actually detecting.** The microtubule lattice is
surface-immobilised, but the mEGFP-dynein motors move along it. The tracker is
following motor-channel puncta, not polymerising plus ends. Its path-inflation,
short-track and linking warnings describe track geometry and linker behaviour;
they do not establish that every displacement is localisation noise, and they
do not validate the pipeline as a motor-motility assay.

This movie cannot answer the growth question. The tool marked the analysis as
uncalibrated and unreliable for that purpose. Four warnings fired without
requiring the assay type, and the run produced no usable microtubule-growth or
motor-motility rate.

It is a **format** fixture: 2000 planes in a single MetaMorph IFD, all
recovered; a `DatetimeCreated` array the loader reads; and
`SpatialCalibration=1` with `XCalibration=1.0` and empty `CalibrationUnits`, a
file that *claims* calibration it does not have, which mtrack does not trust.

---

## 2. Live-cell EB1-GFP with a TrackMate *reference* (not ground truth)

> **This dataset cannot score the pipeline.** The `_Tracks.xml` root attributes
> read `from="TrackMate v7.12.2"` with a generation timestamp of October 2024:
> it is a third party's *tracker output*, produced by running TrackMate over the
> frames, not hand-curated truth. Agreement with it measures **similarity to
> TrackMate v7.12.2**, and it inherits whatever linking errors TrackMate made on
> this movie — which are precisely the class of error our linker is being
> evaluated on.
>
> There is **no** permissively licensed real EB-comet movie with genuine
> frame-level ground truth (`research/DATA.md`): one movie with third-party
> tracker annotations, and nothing curated. **As far as public data goes, the
> synthetic ground truth carries all of the quantitative validation weight.**
> The recall, RMSE and growth-rate figures elsewhere in this repository are
> simulator-derived and labelled as such.
>
> The numbers below are a face-validity check on real optics and noise, and the
> localisation agreement is meaningful: two independent detectors agreeing
> within 0.43 px says something even when neither is known to be right. They
> are not a score.

**`data/REAL.zip`** (12,137,710 bytes) contains 34 frames, 288 × 352 px, 8-bit,
from EB1-GFP Movie 2 of Mimori-Kiyosue et al. 2000 (*Curr Biol*). The
publisher's non-commercial user licence covers the movie. The TrackMate
v7.12.2 output in Zenodo 14043236 (399 tracks, 1477 detections) is CC BY 4.0.

Matching per frame by Hungarian assignment within 3 px:

| threshold_snr | n | precision | recall | F1 | RMSE |
|---|---|---|---|---|---|
| 5 | 2319 | 0.589 | **0.926** | 0.720 | **0.434 px** |
| 6 | 2130 | 0.641 | 0.925 | 0.757 | 0.434 px |
| 7 | 2022 | 0.670 | 0.917 | 0.774 | 0.434 px |

These rows use the CLI's default preprocessing before detection and the
automatic spot size, sigma 1.70 px. The automatic threshold on this movie is the
noise floor, 4.9.

**Overlap 0.926 and RMSE 0.434 px are the interpretable agreement numbers.**
The movie has no trustworthy pixel size in its file or registry, so converting
that RMSE to nanometres would be invented calibration.

These rows score the **raw detector output**, which is also what
`examples/demo/eb1-reference/manifest.json` records for the threshold 5.0 row
(`scripts/demo_eb1_reference.py` detects at 5.0). The EB1 test row of
`examples/benchmark_real.csv` is computed at the same threshold, 5.0, and
reports **0.460 px** for this movie, as does `docs/DATA_WORKFLOW.md`, because
`validate.score()` scores a `Result`'s *tracked* points: 2,319 detections become
2,554 scored points, 13 omitted from scored tracks and 248 added by gap
interpolation. Both figures measure different point surfaces.

Comparing these figures with the synthetic movies needs care, because the raw
figures are not the same quantity. The synthetic presets run 0.60–1.05 px
raw, and 27 % to 42 % of that is the *systematic* along-axis detector lag;
debiased, the six give 0.34–0.76 px with a mean of 0.52 px (`rmse_debiased_px` in
`examples/product_benchmark/benchmark_results_product.csv`, tracked points from
`cli.track`; `docs/VALIDATION.md` §4.1). The EB1 reference has no such offset —
its along-axis median is −0.00 px, because TrackMate's centroid and ours are the
same kind of estimator — so both 0.43 px raw and the 0.460 px tracked figure above
are *already* scatter-only, and debiasing moves each by 0.002 px.

Scatter against scatter: **0.43 px raw and 0.46 px tracked on real optics, against
0.34–0.76 px synthetic with a six-preset mean of 0.52 px.** Tracked against
tracked is the like-for-like reading, and 0.46 px is within the synthetic range
and below its mean, between `drifting` at 0.43 px and `crowded` at 0.50 px. On
real optics the detector scatters about as much as on the simulator, a sign that
the simulator does not flatter it.

**The precision column is not an error rate.** That reference is TrackMate's
*output* at its authors' settings, not annotated truth. We find roughly twice as
many objects; whether those are comets TrackMate's threshold missed or genuine
false positives is **not distinguishable from this data**, and calling them
errors would assume TrackMate was right.

---

## 3. Format handling verified on real files

| file | format | result |
|---|---|---|
| `tirf_timelapse.stk` | MetaMorph, 2000 planes in one IFD | all 2000 recovered |
| `Figure1E_…EB3_mCherry.stk` | MetaMorph, 25 planes in one IFD | all 25 recovered |
| `1a_MTs.tif` | MetaMorph `<MetaData>` XML, 16-bit | loads, calibration `assumed` |
| `Fig5A_scramble.lsm` | Zeiss LSM, 2 channels stored as RGB samples | one 400 x 400 frame of 2 channels; 0.0830 µm pixels from the LSM header |
| `REAL/EB1/*.tif` | plain TIFF, JSON shape tag, no calibration | loads, `assumed` |
| ImageJ `unit=inch` | uncalibrated default | ignored as calibration; loads with source `assumed` instead of producing 84.67 µm/px |

---

## 4. Growth rate against the paper that recorded the movie

**`data/cil_40366_eb1.tif`** — CIL:40366, **public domain**, GFP-EB1 in LLC-PK1,
93 frames at 2 s. Its CIL record names its own source paper under Technical
Details: Salaycik, Fagerstrom, Murthy, Tulu & Wadsworth 2005, *Quantification of
microtubule nucleation, growth and dynamics in wound-edge cells*, J Cell Sci
118:4113-4122, [10.1242/jcs.02531](https://doi.org/10.1242/jcs.02531). So this
section compares mtrack against the people who recorded these frames, not
against a different study on a similar preparation. The paper's Methods say the
sequences ran "at an interval of 2 seconds for a total time of approximately 3
minutes", and 93 × 2 s = 3.1 min.

The default registry entry is spatially uncalibrated, so mtrack uses
calibration-independent pixel gates and emits no µm/min dynamics for the
default run. The physical-rate sweep later in this
section is a separate, explicitly derived-calibration analysis; it must not be
mistaken for output from the uncalibrated default workflow.

### The pixel size is derived, not stated

Neither the CIL record nor the paper states µm/px. The record's Pixel Size cells
are empty and the OME-TIFF has no `PhysicalSizeX`. Two independent routes give
**0.133 µm/px** and agree to 0.7%:

1. Rusan, Tulu, Fagerstrom & Wadsworth 2002
   ([10.1083/jcb.200204109](https://doi.org/10.1083/jcb.200204109), PMC2173209),
   same lab, writes of "a single pixel width (0.133 µm)" and describes the same
   rig: a 100× objective on a Perkin Elmer spinning disc head with a Roper
   Micromax cooled CCD, at 2 s intervals. The deposit's OME-XML preserves the
   original filename `06250206.stk`, which reads as 25 June 2002.
2. The MicroMAX 1300Y array is 1300×1030 at 6.7 µm pitch. This file is exactly
   650×515, so 2×2 binning: 6.7 × 2 / 100 = 0.134 µm/px.

Salaycik's Methods give the objective as 100× **1.3** NA where Rusan gives 1.4.
Pixel size depends on magnification and sensor pitch, not on NA, so the
derivation is unaffected. `data/registry.json` leaves `pixel_size_um`
null: this is inference about the microscope, not a statement about the deposit,
and v1 `Calibration` has no provenance level for "derived".

### Choose the comparator carefully, or manufacture a 2× error

The same paper reports two growth rates for the same cells:

| measure | LLCPK1 leading | LLCPK1 trailing | source |
|---|---|---|---|
| **GFP-EB1 comets, instantaneous** | **17.9 ± 7.7** (n=323) | **19.0 ± 8.8** (n=300) | Table 4 |
| GFP-tubulin, slope of growth phases | 8.93 ± 6.24 (33 MTs) | 9.08 ± 6.63 (30 MTs) | Table 5 |

The authors explain the gap themselves: "in the case of EB1-GFP instantaneous
rates were determined, and EB1-GFP only labels microtubules that are growing …
Slight pauses of the microtubule may be included in the measurement, thus
reducing the apparent growth rate." mtrack measures comet displacement between
consecutive frames, so **Table 4 is the comparator**. Table 5 would make a
correct tracker look twice too fast.

### Two published constraints, and the gate that satisfies both

Salaycik gives a centre and a shape. Table 4 reports a mean and an SD, so both
are compared against a mean and an SD here, not against a median. The Results add
that "less than 10% of the rates were >30 µm/minute". The shape constraint is
the useful one, because a linker that invents long jumps inflates the tail
before it moves the median much.

Detection threshold was set to SNR 15 from a visual comet count on a 200×200 px
crop, and the minimum track length to 3 frames because comets on this rig last
only a few frames. The linking gate was then fixed by Applegate *et al.* 2011's
published difficulty criterion, half the median within-frame nearest-neighbour
distance, which is 14.79 px here and so gives 7.4 px. That uses detection
geometry only. Nothing was fitted to a speed.

Every rate below is a frame-to-frame instantaneous rate, one value per
consecutive-frame step of a track, which is what Salaycik measured. It is not
the per-track path-over-time speed that `summary.median_speed_um_min` reports.

| gate | n steps | mean ± SD µm/min | median | fraction >30 µm/min |
|---|---|---|---|---|
| 5.01 px | 2283 | 15.55 ± 6.88 | 16.25 | 2.0% |
| 6.27 px | 3244 | 18.06 ± 7.37 | 19.11 | 4.3% |
| **7.52 px** | **3725** | **19.43 ± 8.02** | **20.16** | **6.0%** |
| 10.03 px | 4272 | 21.33 ± 9.90 | 20.89 | 15.4% |
| 12.53 px | 4557 | 22.99 ± 11.85 | 21.70 | 20.4% |
| 15.04 px | 4835 | 25.87 ± 15.29 | 22.82 | 27.1% |

At the criterion-selected gate the mean falls between the two published means
and the SD falls between the two published SDs, so both moments agree rather
than the centre alone. The tail satisfies the published bound. Every looser gate
is rejected by the tail constraint alone, at gates where the mean still looks
reasonable. Three things chosen independently agree: a geometric criterion from
one paper, and a centre and a shape from another.

**What this does not show.** The rate still rises monotonically with the gate
and never plateaus, so the data do not select the gate on their own; an external
rule does. A different rule would give a different answer. The supported claim
is agreement under the stated criterion.

The agreement is also on a statistic the tool does not itself report. These
rates were computed from the point table; `median_speed_um_min` is a different
estimand and is not what agrees with Table 4.

### The automatic threshold keeps background on this movie

The same paper's Table 3 gives EB1 comet density in these cells: 15.0 ± 3.5 per
100 µm² at leading edges and 18.3 ± 3.6 at trailing edges. Read it with its own
caveat, which is that it counts "the number of EB1-GFP dashes in a 7 µm wide
region along the leading and trailing edges" in a single ~1 µm focal plane
chosen to catch "the majority of microtubules in the lamellar region". It is a
thin peripheral density, so extrapolating it across a whole cell over-predicts.

The visual check is not subject to that caveat. On a 200×200 px crop of frame 5,
roughly 30 to 40 comets are plainly visible. The automatic threshold is the noise
floor, SNR 5.3 on this movie, and at it the detector circles 135 objects in the
crop, including background texture. At SNR 27.5 it circles 5 of the comets and
misses bright unambiguous streaks. Across the movie (`detect_spots` on all 93
background-subtracted frames at the suggested σ):

| threshold | 5.3 (automatic) | 10 | 12 | 15 | 20 | 27.5 |
|---|---|---|---|---|---|---|
| detections/frame | 470.0 | 238.3 | 176.5 | 92.6 | 20.4 | 3.2 |

The floor comes from a noise-only simulation at the movie's frame size, filtered
by the detector at the spot size fitted on the analysed frames. `suggest_params`
reports a "plausible range" of [5.3, 7.9] on this movie, which stops below the
thresholds, 10 to 15, that the visual counts below support. The automatic
threshold is the same, 5.3, on all 93 frames, on the first 60 and on the last
60; it is 5.2 on the first 30. One movie does not set the detector's default.

QC measures the local log-log slope of the detection count against the threshold
at the automatic threshold and raises `detection_count_threshold_dependent` when
it exceeds 2.5. On this movie the slope is 1.20, from about 882 detections per
frame at 3.5 to about 333 at 7.9, so the flag does not fire. These ladder counts
are medians of local maxima over 10 evenly spaced frames of the filtered response,
before the detector's edge margin, de-duplication and refinement; the table counts
`detect_spots` output over every frame. A full run at the automatic threshold,
with the derived 0.133 µm/px and 2 s per frame, withholds the growth rate and the
event rates: its trust line says the comets are too close together to follow from
frame to frame. Check the detections against the movie before quoting a count.

In the one crop whose position is recorded (rows 150–330, columns 385–565 of
`research/DETECTION_CONSISTENCY.md`), threshold 10 finds 30, 29 and 25
detections in frames 0, 30 and 59, against unblinded visual estimates of 25–35,
25–35 and 25–32. The 200×200 px crop used above to choose 15 has no recorded
position, and in the recorded crop threshold 15 finds 5 to 10. The two visual
anchors differ by about 1.5× in threshold, and neither is ground truth.

The growth rate above was measured at the hand-set SNR 15, not at the automatic
threshold. See `docs/SCIENCE.md` §5.5 for how the automatic threshold is set.

---

## 5. Catastrophe and time-in-growth against the literature

Growth rate is the quantity a comet tracker measures most directly. Catastrophe
is the one it measures least directly, so this section is mostly about why the
numbers do not line up and what has to be stated before quoting them.

Every figure from `cil_40366_eb1.tif` in this section was measured on
2026-11-12 and 2026-11-14 with the §4 settings: 0.133 µm/px, 2 s per frame, detection SNR 15,
a 3-frame minimum track length, and Applegate's gate.
That gate is half the median within-frame nearest-neighbour spacing the run
measures (`qc.within_frame_nn_median_px`, 14.79 px), so 7.394 px. Without
`--max-distance-px` the pipeline picks 15.04 px and raises
`linking_too_permissive`.

```bash
PYTHONPATH=python/src .venv/bin/mtrack track data/cil_40366_eb1.tif \
  --pixel-size-um 0.133 --frame-interval-s 2 --threshold-snr 15 \
  --min-track-length-frames 3 --max-distance-px 7.394 \
  -o out/cil_40366_eb1.section5.result.json
```

The growth-only catastrophe rate is
`summary.catastrophe_freq_per_min.unexplained_termination_rate` (3.454 min⁻¹)
divided by 60. The growth-plus-pause rate multiplies it by
`summary.percent_time.growth` / 100, which puts growth plus forward pause in the
denominator. The time shares are `summary.percent_time.growth` and
`summary.percent_time.pause`.

The last two of the movie's 93 frames are anomalous. Frames 91 and 92 have a
mean intensity of 195 and 194, against 78 at frame 90 and 78 to 85 over frames
0 to 90, and the detector finds 1 and 5 spots in them against 58 in frame 90.
No track continues into them, so every interval of growth time in the rate lies
in frames 0 to 90. With the 2-frame gap window the cutoff is frame 90, and the
14 tracks in the termination tally last seen there are censored as
`terminations.movie_end`. Nothing could be detected after frame 90, so those
comets were not seen to end. Counting those 14 as endings, as a rule that
censors only at the last frame would, gives 3.525 min⁻¹.

### Two denominators that are not the same denominator

Rusan *et al.* 2001 give their definition in Methods: catastrophe frequency is
transitions into shortening divided by "the sum of the duration of growth and
pause". In those cells growth is 15.0% of the time and pause 73.5%.
`catastrophe_freq_per_min` here divides by growth time alone, so the two differ
by a factor of about six, (15.0 + 73.5) / 15.0 = 5.9, before any measurement
error.

Published values for this cell line, all measured on labelled tubulin rather
than on comets, and all in s⁻¹ because that is how the papers report them:

| source | cells | catastrophe s⁻¹ |
|---|---|---|
| Rusan 2001 Table 1 (doi:10.1091/mbc.12.4.971) | LLC-PK1 interphase, n=62 MTs | 0.026 ± 0.024 |
| Rusan 2001 Table 1, rhodamine-tubulin | LLC-PK1 interphase, n=42 MTs | 0.035 ± 0.024 |
| Salaycik 2005 Table 5 (doi:10.1242/jcs.02531) | LLC-PK1 leading edge, n=33 | 0.015 ± 0.010 |
| Salaycik 2005 Table 5 | LLC-PK1 trailing edge, n=30 | 0.039 ± 0.022 |

Rusan 2002 Table I republishes the same 62-microtubule interphase column, so it
is not a second measurement.

On `cil_40366_eb1.tif` this package gives **0.058 s⁻¹** on its own growth-only
denominator. Dividing instead by growth plus the visible comet pause gives
0.051 s⁻¹. That is not Rusan's denominator: visible comet pause is 11.3% of
tracked time, while Rusan's microtubules paused 73.5% of the time, and a
comet's long pauses are absent from tracked time altogether (see the
percent-time section below). Applying Rusan's own growth-to-pause ratio
instead (15.0 to 73.5) gives 0.058 × 15.0/88.5 = 0.010 s⁻¹, below the
published range. Neither figure is like for like, because a comet ending also
counts pause onsets as events. The denominators cannot be matched from comet
data. Against 0.026, and against a regional range of 0.015-0.039, the
growth-only and growth-plus-visible-pause figures are high by roughly 1.3 to
3.8 times.

### That gap is expected, and the field says so

Thoma *et al.* 2010 (doi:10.1083/jcb.201006059) state the mechanism directly:
EB3 particles "disappear during MT pauses that last longer than the time it
takes EB3 aggregates to dissociate from the tip or because the growing MT tip
moves out of focus", and conclude that "direct comparison of the durations of
growth, shrinkage, and pause phases is not possible" between the two methods.
Matov *et al.* 2010 (doi:10.1038/nmeth.1493) estimate that "only 20-30% of pause
and shortening events are captured".

The growth-only value is high, the direction these sources predict. None of
them predicts a size, so the size of the gap tests nothing. This is a
consistency check on direction only. The only published comparison of
comet-derived and tubulin-derived catastrophe frequency found, Komarova *et
al.* 2009 (`docs/SCIENCE.md` §1.8), is from CHO-K1 cells, not LLC-PK1, so the
comparison cannot calibrate the method.

### The percent-time figure is the near-inverse of the published one

This run reports 88.7% of tracked time in growth and 11.3% in pause. Both
shares leave out fitted backward intervals, which the run reports separately as
`summary.dynamics.time_backward_comet_min` (30.8 min). Rusan 2001
reports 15.0% growth and 73.5% pause for the same cell line; Salaycik gives
14.7% and 76.1% at leading edges. Both are correct about different denominators.
A comet exists only while the tip grows, so a long pause does not appear in
`percent_time` as pause — it is absent from the denominator entirely.

A reader who compares the two directly concludes the opposite of the truth. The
`percent_time` block carries `"basis": "observed_comet_lifetime"` and a note
saying that its shares are of tracked comet lifetime, not the fraction of a
microtubule's lifetime in each state.

---

## What this establishes, and what it does not

**Establishes**: the loader handles the real TIFF, MetaMorph and LSM variants
of §3 at real scale; the detector agrees within 0.434 px with TrackMate on
92.6% of TrackMate's detections (raw detections; the tracked-point figure for
the same movie is 0.460 px, see §2);
`suggest_params` measures spot size and sets the threshold from each movie's noise; and the
QC layer flags bad results on real data without being told the answer.

§4 compares against published biology rather than another tracker: on the
movie whose own source paper measured it,
frame-to-frame step speeds computed from the point table agree with that paper
on both a centre and a distribution shape, under a gate fixed by an external
published criterion, a hand-set threshold and a derived pixel size. mtrack's
own growth-rate summary is a different estimand. The same section shows
the automatic detection threshold keeping background texture on that movie.

**Does not establish**: accuracy against *annotated truth* on real data, because
no such annotation exists publicly for EB comets beyond §2's TrackMate output
(see `research/DATA.md`, "The negative result"). The path out is manual curation —
`docs/CURATION.md` — which turns a human-verified real movie into
`mtrack.groundtruth.v1` and registers it as a permanent benchmark dataset.

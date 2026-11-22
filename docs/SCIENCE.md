# SCIENCE.md — what the numbers mean

Scientific rationale for `mtrack`. This document defines the scientific output
quantities and evidence-backed defaults; `result.params` also records
implementation controls that are not all scientific quantities or
literature-derived. Literature retrieved via PubMed/PMC; DOIs linked inline.

Values marked ⚠️ could not be traced to a primary source. Do not hard-code them.

---

## 0. The rule that governs everything below

There are two measurement modalities and their outputs are **not interchangeable**.

| | Direct MT imaging (labelled tubulin) | +TIP comet imaging (EB1/EB3-GFP) |
|---|---|---|
| Visible | whole polymer, all phases | **growing plus end only** |
| Measured directly | growth, shrink, pause, catastrophe, rescue | **growth only** |
| Additional v1 output | reviewed phase transitions from suitable kymographs | the comet disappearance rate (comets that stop being tracked, per minute of growth after a comet's fifth detection, the track minimum; it rises with catastrophe frequency and also counts comets that leave the focal plane or dim) and backward-gap reappearances; neither identifies a biological transition |
| Throughput | ~5–10 MTs/cell, hand-tracked | 100s–1000s tracks/cell, automated |
| Main sampling bias | individually resolvable polymers, often near the cell edge | detected, in-focus growing ends that pass the intensity and linking criteria |

Gierke, Kumar & Wittmann state the constraint that the tool must enforce:
*"absolute MT dynamics parameters are only of very limited value, and measurements should only
be used to compare different experimental conditions for which time-lapse sequences were
recorded identically."*
([10.1016/S0091-679X(10)97002-7](https://doi.org/10.1016/S0091-679X(10)97002-7), PMID 20719263)

**Current v1 limitation:** every result carries pixel size, frame interval,
calibration source and channel. It does **not** represent NA, wavelength,
exposure, temperature or assay type in `source`, and there is no comparison API
that refuses cross-assay numeric comparisons. Callers must preserve that
metadata separately and enforce the prohibition themselves.

The two represented calibration axes are nevertheless strict: pixel size and
frame interval must be positive finite values, and provenance must be exactly
`metadata`, `user`, or `assumed`. Invalid explicit values and malformed result
documents are rejected; they are never converted to JSON `null` while retaining
a confident provenance label. Per-axis provenance is stored structurally, so
subsampling an unknown 1 s/frame fallback into a numeric 2 s/frame fallback
does not make it appear supplied. Fallback numbers exist only to keep the v1
object model serialisable: they cannot set physical linking/gap gates, drive
growth/pause segmentation, trigger physical QC verdicts, or appear as measured
filament/kymograph quantities. With either axis unknown, linking stays in
pixels and dynamic-instability segmentation is skipped. A bare
`Calibration(source="assumed")` with no per-axis source keys leaves both axes
unknown regardless of its numeric values; only structural axis provenance (or
an explicit legacy result-QC axis record) can recover a known axis.

The same fail-closed rule applies to acquisition time and array axes. OME
`DeltaT` stamps are used as one scalar frame interval only when their time
indices are complete and successive intervals pass the frame-clock tests
(§3.3, "Frame clocks", gives the tests and what they guarantee). When an
OME-TIFF holds both a nominal `TimeIncrement` and `DeltaT` stamps, they must
agree; the result's load receipt records that check. v1 has no per-frame timestamp vector, so a burst
acquisition, dropped timepoint, or conflicting clock is not collapsed to a
regular movie. Multidimensional numpy arrays and `.npy` files carry no axis
metadata; they require an explicit declaration such as `axes="TYX"`. After C,
Z, and sample handling, only YX or one T/Y/X set is accepted: position, scene,
repeat, and unknown Q axes are never concatenated into time. An ImageJ `ZYX`
header without believable Z calibration is equally consistent with a time
series written as slices and a true volume, so it too requires an explicit
`axes="TYX"` or `axes="ZYX"` decision.

File headers are read in their own units. ImageJ expresses `finterval` in
`tunit` and omits `tunit` when it is seconds, so `finterval=2000, tunit=ms` is
2 s. An unrecognised `tunit` withholds
the interval rather than guessing. ImageJ's `fps` is the animation playback
speed: `ij/plugin/Animator.java` stores the "Speed (0.1-1000 fps)" field of
Image > Stacks > Animation Options in `Calibration.fps`
([ImageJ source](https://github.com/imagej/ImageJ/blob/master/ij/plugin/Animator.java)).
A header with `fps` and no `finterval` therefore leaves time uncalibrated, as a
video container's frame rate does. `YResolution` is read in `yunit` and the Z `spacing` in
`zunit` when ImageJ writes them, which it does only when they differ from
`unit`. MetaMorph `.stk` per-plane timestamps calibrate time only when they
pass the tests every per-frame clock follows (§3.3). A test on the standard
deviation of the intervals would pass a 3.5 s pause in a 200-frame, 1 s/frame
series or a dropped frame in a 2000-frame stream, and give every later frame
the wrong time. The interval reported is the mean over the series:
millisecond stamps of a 50.9 ms clock read 50 and 51 ms, whose median is
51 ms.

A colour-sample (`S`) axis is dropped only when its samples are identical,
which is greyscale stored as RGB. A TIFF or array whose samples differ is
refused rather than converted to luminance, because that conversion blends
separate fluorophores, or a pseudo-colour lookup table, into one intensity:
R=200, G=50, B=200 becomes 92.69. Relabelling the axis, for example
`axes="TYXC"`, and passing `channel=` selects one sample. Compressed video has
no channel axis to select, so colour video is converted to Rec. 709
luminance (0.2125 R + 0.7154 G + 0.0721 B), with a warning.

The same rule applies to the standalone MSD analysis. Its dimensionless
exponent and fit quality remain measurable in pixel/frame coordinates, but
`lag_s` requires trusted time calibration, `msd_um2`/`pair_sd_um2` require trusted
spatial calibration, and the amplitude `msd_at_1s_um2` requires both. Unknown
physical cells are `NaN`; fallback scales are never printed under physical-unit
column names.

---

## 1. Canonical parameter definitions

### 1.1 Definitions and units

| Parameter | Definition | Unit |
|---|---|---|
| Growth rate `v_g` | Δlength / Δtime during a growth phase | µm·min⁻¹ |
| Shrink rate `v_s` | Δlength / Δtime during a shrink phase (report positive magnitude; state sign convention) | µm·min⁻¹ |
| Catastrophe frequency `f_cat` | N(growth→shrink) / Σ(time growing) | min⁻¹ |
| Rescue frequency `f_res` | N(shrink→growth) / Σ(time shrinking) | min⁻¹ |
| Dynamicity | Σ\|Δlength\| (growth + shrink) / total observation time | µm·min⁻¹ |
| % time growing / shrinking / paused | phase time / total tracked time | % |

Two independent sources give the identical time-normalised definition:

- Gardner, Zanic & Howard: *"the 'catastrophe frequency', which is the number of observed
  catastrophes divided by the total period of microtubule growth"*
  ([10.1016/j.ceb.2012.09.006](https://doi.org/10.1016/j.ceb.2012.09.006), PMID 23092753)
- Wittmann: *"the number of transitions from growth to shortening divided by the time MTs spend
  growing"* — and notes this equals the inverse of the mean uninterrupted growth duration.

**Denominator is growth time only**, not growth + pause.

**A pause embedded inside a growth run must not terminate the growth phase and must not count as
a catastrophe.** Wittmann: *"we allow growth phases preceding a catastrophe to be interrupted by
apparent pauses."* If an embedded pause splits the run, `f_cat` becomes a function of the pause
threshold — circular. plusTipTracker does the same from the other side: fgaps reclassified as
growth are merged into their flanking growth sub-tracks for growth statistics.

Pause bridging is an **event-count convention only**: it recovers the
growth→shrink event across an intervening pause, but the paused duration remains
pause exposure and is excluded from `T_growth`. It applies to the strict
convention. The permissive convention (§1.5) counts the raw phase sequence,
because pause is one of its source states.

A negative-slope interval in comet data is different: the segmenter knows it is
backward motion but cannot call it shrinkage because an EB comet does not mark a
shrinking end. It is stored as `kind="pause", backward=true` for schema
compatibility, preserved per segment, and **excluded** from the growth-time
denominator. Folding known backward motion into growth exposure would dilute
the comet disappearance rate while hiding the reason.

**Labels a reader sees.** The segment table and its column guide give each phase
one word, and `pause` has one meaning:

| label | meaning |
|---|---|
| `growth` | moved forward: speed at least `max(floor, 2·SE_slope)` and moved at least the minimum displacement (§1.4) |
| `pause` | failed either test: moved under the minimum displacement (0.5 µm by default), or its speed is within `max(floor, 2·SE_slope)` of zero (floor 0.5 µm·min⁻¹). A phase of two or three frames has a wide SE and a short path, so it can read pause at up to about ±15 µm·min⁻¹ on 1 s frames |
| `backward` | a comet interval that passed both tests moving backward (`backward=true`); never shrinkage |
| `shrink` | the same, for labelled tips only |

A **sustained backward run** is a `backward` interval spanning 5 or more frame
intervals faster than 8 µm·min⁻¹ (`dynamics.backward_run_tracks`). A comet does not
run backward that long, so such a track almost always joins two comets: on the
control neuron (`DMSO_220412_cell0004_after`) 54 of 1,373 tracks hold one, every
one beside a growth phase (track 0: −20.3 then +23.7 µm·min⁻¹). The
`segments_from_comets` flag says how many tracks hold one. Naming them moves no
number: the growth rate and the disappearance rate already leave backward
intervals out, and no segment is added or removed.

### 1.2 Per-time vs per-length-grown — emit both, always

```
f_cat,time   = N_cat / T_growth      [min⁻¹]
f_cat,length = N_cat / L_growth      [µm⁻¹]
f_cat,time   = v_g × f_cat,length
```

For pooled segments, the rate that makes the last identity exact is the
exposure-weighted `v_g = L_growth / T_growth`, not the unweighted median of per-segment fitted
speeds that `summary.growth_rate_um_min` reports.

This distinction matters because a treatment that slows growth without changing
the per-dimer catastrophe probability lowers `f_cat,time` while leaving
`f_cat,length` unchanged. One convention would report stabilisation while the
other would report no change. The Gardner review describes this coupling for
kinesin-8/Kip3, which both slows growth and promotes catastrophe.

**Never emit a bare number called "catastrophe frequency."** Emit both, with `v_g` adjacent.

### 1.3 Transition definitions — strict is the default

Canonical definitions are strictly two-state:

- Wittmann: *"The transition from growth to shortening is referred to as 'catastrophe', and the
  transition from shortening to growth is referred to as 'rescue'."*
- Gardner: *"switching to rapid shrinkage (called 'catastrophe'), and then by switching back from
  shrinkage to growth (called 'rescue')."*

**Default: strict `growth→shrink` and `shrink→growth`.** Reasons: published values mean this, so
strict keeps us comparable; and it does not inherit the pause threshold's arbitrariness.

The counter-case is real and must be recorded: Rusan *et al.* measured **73.5% of time paused** in
interphase LLC-PK1 cells ([10.1091/mbc.12.4.971](https://doi.org/10.1091/mbc.12.4.971),
PMID 11294900). In that regime strict-only misses most transitions into shrinkage. The plant
literature needs three states as separate rates.

**Resolution: emit the full 3×3 transition-count matrix** (growth/pause/shrink × growth/pause/shrink).
Strictly more informative than either scalar, both conventions recoverable without a re-run, and
the three-state model requires it anyway. Report pause fraction alongside so a reader sees how
much strict mode excludes. This applies to labelled tips. In comet mode `transition_counts` is
null (§2.3): a comet cannot show a transition into or out of shrinkage, and its `pause` is a
visible motion class, so the shrink row and column would be zeros for unobservable counts.
`dynamics.comet_motion_class_transitions` counts changes between forward, slow and backward comet
motion instead; none of those is a catastrophe or a rescue.

### 1.4 Pause conventions — and why no absolute number is attributable

**There is no standard literature value in µm·min⁻¹.** That is a finding, not a gap. Wittmann:
*"the threshold below which an event is considered a pause is relatively arbitrary and largely
depends on the imaging conditions."* Any published absolute number is house style.

**What published pipelines actually use:**

| Pipeline | Rule | Absolute? |
|---|---|---|
| plusTipTracker (Applegate 2011) | fgap→growth if gap speed **> 70%** of prior growth speed; bgap→pause if speed **< 95th percentile** of bona-fide fgap-pause distribution | **No — relative** |
| Matov 2010 | reference is the **slowest 30%** of growth-track speeds ( *"less than 15% of the forward gaps had a speed larger than the slowest 30% of the growth tracks"* ) | **No — relative** |
| Gierke/Kumar/Wittmann 2010 | displacement threshold **at the optical resolution limit** | **No — derived from optics** |

⚠️ The 0.2 and 1.0 µm·min⁻¹ figures in circulation were not traced to a primary source.

**The detection floor is why a fixed cut is unsafe:**

```
v_min = err_px × pixel_size × 60 / Δt      [µm·min⁻¹]
```

At 107 nm/px with 1 px error: **3.2 µm·min⁻¹ at Δt=2 s; 10.3 µm·min⁻¹ at Δt=0.625 s.** Wittmann's
worked example is exactly this — at 0.625 s/frame *"any growth or shortening event below 10 µm/min
is classified as pause… overestimating the time MTs spend in a pause state [and] result[ing] in a
gross overestimation of the average rates."*

A 0.5 µm·min⁻¹ cut is 6–20× **below** the frame-to-frame noise floor: it never fires, and jitter
is scored as real growth/shrink. It becomes defensible only when the rate is fitted across the
whole phase. Slope SE for a linear fit ≈ `σ·√(12/(N(N²−1)))/Δt`; with σ=100 nm, Δt=2 s:

| Phase length | Slope SE | 0.5 µm·min⁻¹ is |
|---|---|---|
| N = 10 frames | 0.33 µm·min⁻¹ | ~1.5σ — usable |
| N = 4 frames | 1.34 µm·min⁻¹ | ~0.4σ — inside the noise |

**Convention adopted:** classify as pause when the phase's fitted rate is **not significantly
different from zero** (|rate| < 2·SE_slope), with a fixed floor as a backstop:
`threshold = max(floor, 2·SE_slope)`. This self-calibrates to phase length, pixel size, frame
interval and localisation precision. Emit both the configured floor and the derived threshold; warn
when configured < derived.

**Minimum-displacement criterion.** A phase must also move ≥ ~0.5 µm to be scored as growth or
shrink. Justification is **optical, not literature**: Rayleigh limit `d = 0.61λ/NA` = **222 nm** at
λ_em 510 nm / NA 1.4 (Wittmann quotes ~250 nm as the practical figure), so 0.5 µm ≈ **2× the
resolution limit ≈ 5 px at 107 nm/px**.

> ⚠️ **Do not attribute this criterion to Walker et al. 1988.** That paper is 33 ms video-DIC on
> axoneme-seeded in-vitro MTs and required no displacement threshold — it reports transitions as
> *"abrupt and stochastic."* No primary source for a 0.5 µm criterion was found. It is a tool
> convention with an optical rationale.

Both criteria must pass (AND logic). This biases toward **over-calling pause** — a slow-but-long
phase (0.3 µm·min⁻¹ × 100 s = 0.5 µm) passes displacement but fails rate. Conservative and
acceptable, but the bias direction must be stated wherever % time paused is reported. An
all-pause trace is a particularly sharp boundary: if the fitted pause displacement or raw
principal-axis excursion contains motion above the independent noise/displacement floor,
`percent_time` and `dynamicity_um_min` are null because no directional phase was resolved. Only a
stationary or noise-bounded trace may report the operational 0/100/0 split and zero dynamicity,
and its note says this is not proof of biological stasis. In comet mode the check judges the
forward pauses only. A fitted backward interval is resolved motion, a likely mislink that
`percent_time` leaves out, so the check leaves it out too and measures each track's raw
excursion on the stretches between its backward intervals. When every pause is backward, the
check reads them all; `percent_time` is null then in any case, because nothing is left in its
denominator.

### 1.5 Frame rate caps the measurable frequency

```
f_cat,acquisition ceiling = 1 / Δt
f_cat,analysis ceiling    = 1 / ((N_min - 1) Δt)
```

**30 min⁻¹ at Δt=2 s; 12 min⁻¹ at Δt=5 s.** Wittmann: *"the maximal observable catastrophe
frequency is identical to the frame rate."* That is the acquisition ceiling. A rate fitted by
this analysis also has to satisfy its phase-admissibility rule: the default `N_min = 3` points span
two intervals, so its operational ceiling is **15 min⁻¹ at Δt=2 s and 6 min⁻¹ at Δt=5 s**.
In comet mode the counted event is a track ending, and a track counts only once it reaches the
track minimum: `min_track_frames` real detections (default 4), or the linker's
`min_track_length_frames` when it is passed to `compute_summary()`. There `N_min` is that track
minimum, giving **10 min⁻¹ at Δt=2 s** with four detections and **7.5 min⁻¹** with five, the
value `mtrack.cli.track` reports, because it passes its linker's five-detection minimum.
`compute_summary()` records the acquisition ceiling as `dynamics.f_cat_acquisition_ceiling_per_min`,
the analysis ceiling as `dynamics.f_cat_max_observable_per_min` with
`dynamics.f_cat_max_observable_basis` (`phase_minimum` or `comet_track_minimum`), the phase-based
value as `dynamics.f_cat_phase_ceiling_per_min`, and the interval counts as
`dynamics.min_phase_intervals` and, in comet mode, `dynamics.min_track_intervals`.

What "near the ceiling" costs can be computed. If lifetimes are exponential at rate f, the share
shorter than the minimum duration `1 / f_max` is `1 − exp(−f / f_max)`, and those episodes are not
counted. `near_observable_ceiling` is set when the estimate exceeds one tenth of the ceiling
(`catastrophe.near_ceiling_fraction`), where that share is 1 − e^(−0.1) = 9.5%
(`catastrophe.expected_loss_at_near_ceiling_fraction`). The share at the reported rate is
`catastrophe.expected_loss_at_upper`: 23% for an `upper` of 2/min against the CLI's 7.5 min⁻¹ ceiling.
The comet rate leaves that minimum duration out of its exposure (§2.8), so it does not fall short
by `upper / f_max` as events over all growth time would (f / (1 + f / f_max) under exponential
lifetimes). In comet mode the ceiling is then a minimum-duration scale, not a bound, and
the loss share says which comets are never counted, not how biased the rate is.
`dynamics.catastrophe.near_observable_ceiling` and
`exceeds_observable_ceiling` are null when the phase-admissibility metadata or termination estimate
is unknown; otherwise they compare the estimate to the analysis ceiling. Under the default strict
transition convention, `exceeds_observable_ceiling` is a consistency diagnostic: every counted
event consumes an admissible growth phase, so the rate cannot exceed the ceiling. The permissive
convention (`strict_transitions=False`) counts entries into shrinkage from growth and from pause
on the raw phase sequence, without pause bridging, so it divides them by growth plus pause time
and labels the result "per minute of growth or pause"; each of its events consumes an admissible
growth or pause phase, so the same bound holds. Its rescue rate counts exits from shrinkage to
growth or to pause over shrink time. A pause after shrinkage is therefore an exit, and shrinkage
after that pause an entry from pause: shrink 1 min, pause 9 min, shrink 1 min gives 1/9 per minute
of growth or pause and 0.5 exits per minute of shrink. Its per-length form is null, because a
pause-origin event has no growth length as exposure.

A numerator-only comparison is insufficient. At 15 s sampling, a known 3/min alternating
growth/shrink trace can collapse to zero retained events and an inverted phase-time partition;
the resulting zero or null estimate cannot warn about itself. The summary therefore also records
`dynamics.phase_sampling_resolution` and compares raw consecutive direction reversals with those
retained by segmentation. With independently supplied localisation noise, a raw step must clear
both that noise floor and its share of the configured phase-displacement floor. The default noise
estimate is instead computed from gap-normalised adjacent-slope residuals of the same trajectory
(the usual second difference on a regular time grid). Frequent transitions
can inflate it, so it cannot circularly veto repeated reversals that clear the configured
phase-displacement screen. In that conflict the record preserves both floors and both counts and
raises `catastrophe_near_sampling_ceiling`; it does not choose between aliased motion, localisation
failure and mislinking. Any of those means the reported transition rate and phase fractions are
resolution-limited. Inspect localisation, linking and the trajectory; acquire faster only if the
reversals are real and sufficient signal can be preserved.

### 1.6 Time-to-catastrophe is NOT exponential

The most commonly violated assumption in the field.

The **single-step model** assumes constant hazard, `f_cat` independent of growth duration,
exponentially decaying lifetime and length distributions, and **σ_length = µ_length (CV = 1)**.

Observed instead: Odde, Cassimeris & Buettner found *"the slower growing… (minus) ends obeyed
first-order catastrophe kinetics, [but] the faster growing… (plus) ends did not… growing microtubule
plus ends have an effective frequency of catastrophe that depends on how long the microtubules have
been growing. This frequency is low initially but then rises asymptotically to a limiting value."*
([10.1016/S0006-3495(95)79953-2](https://doi.org/10.1016/S0006-3495(95)79953-2), PMID 8519980)

Gardner *et al.* confirmed with large high-resolution datasets: *"even in the absence of the
kinesins, the microtubule catastrophe frequency depends on the age of the microtubule, indicating
that catastrophe is a multistep process."* Kip3 **increases the aging rate**; MCAK **eliminates
aging**, reverting catastrophe to first-order.
([10.1016/j.cell.2011.10.037](https://doi.org/10.1016/j.cell.2011.10.037), PMID 22118464)

Not an artifact — the review is explicit: *"Recent work by Gardner et al. used large data sets of
high-resolution microtubule lifetime measurements to confirm that the lack of catastrophe events at
short time and length scales is real."* Mechanism: the tip **tapers as the MT ages**, confirmed by
fluorescence and EM (Coombes *et al.*,
[10.1016/j.cub.2013.05.059](https://doi.org/10.1016/j.cub.2013.05.059), PMID 23831290).

**The fit people publish — gamma:**

```
f(t; k, θ) = t^(k−1) e^(−t/θ) / (θ^k Γ(k))
mean = kθ ;  var = kθ² ;  CV = 1/√k
k = 1 ⇒ exponential (single-step);  k ≈ 3 typical  ⇒  CV = 0.577
```

Requirements:

1. Fit **both** k=1 and k free; report `k` with CI plus LRT or AIC/BIC.
2. Report `k` as a **primary output** — MCAK-like regulators change `k`, Kip3-like change `θ`. A
   pipeline reporting only mean `f_cat` cannot distinguish them, which is the whole point of
   Gardner 2011.
3. **Censoring is mandatory.** Phases truncated by movie end, focal-plane exit, or track
   termination are right-censored, not observed catastrophes. Use MLE with censoring indicators,
   not a histogram fit.
4. Report the **length**-to-catastrophe distribution too; aging is length-dependent.

**Current implementation gap:** the simulator can generate gamma-distributed
catastrophe times and validation checks their distribution, but the production
dynamics path does not fit `k`, confidence intervals, LRT/AIC/BIC, censored
survival models, or a length-to-catastrophe distribution. The four items above
are requirements, not current output fields.

**Rescue is mechanistically different — do not model it symmetrically.** Walker's data show `f_res`
is *insensitive* to tubulin concentration even as the on-rate rises ~5-fold (20→100 dimers·s⁻¹ over
7→14 µM; slope not significantly different from 0, p = 0.14). Current model: rescue is triggered by
**pre-existing lattice features** (GTP-tubulin islands), not stochastic re-addition. Consequence:
**rescue positions cluster spatially** along the MT path, so a spatial map of rescue sites is
meaningful; a map of catastrophe sites is dominated by aging and the cell boundary.

### 1.7 Dynamicity

```
dynamicity = Σ|Δlength| / T_total      [µm·min⁻¹]
```

Convert to dimers·s⁻¹ at **1625 dimers·µm⁻¹** (13 protofilaments ÷ 8 nm). Pause adds to the
denominator but not the numerator, so dynamicity is highly sensitive to the pause threshold and
therefore to frame rate. Rusan's 3.6-fold mitotic increase is driven mostly by the pause collapse
(73.5% → 11.4%), not by velocity change. **Export with pause threshold and frame interval attached
or it is uninterpretable.**

### 1.8 Typical ranges — gate plausibility checks on assay type

In-vitro pure-tubulin growth is about 10× slower than in-cell comet speed
because XMAP215/ch-TOG accelerate polymerisation in cells. Expected ranges must
therefore identify the assay. `14 µm·min⁻¹` is normal for EB3 in cells and
**5–9× too fast** for pure tubulin.

| System | growth (µm·min⁻¹) | shrink (µm·min⁻¹) | `f_cat` (min⁻¹) | `f_res` (min⁻¹) |
|---|---|---|---|---|
| In vitro, pure tubulin (no MAPs) | **0.5–3.5** | **10–30** | **0.13** | **0.09** |
| In vitro + EB3 | 1.9–2.8 | 10.5–15.5 | **0.76–1.17** | 0.16–0.59 |
| Mammalian interphase, direct label | **18–24** | **30 ± 9** *(CHO-K1)* | **0.2–0.3** *(CHO-K1; LLC-PK1 0.9–2.3)* | **≈ 10** *(CHO-K1)* |
| Mammalian interphase, EB comets | **12–25** | 17–25 *(inferred)* | 0.2–0.3 *(CHO-K1, CLIP-170 and labelled-tubulin tracks; not mtrack's disappearance rate, see §2.4)* | n/a in comet mode |
| *S. pombe* interphase | 3.0 | 4.5 | 1.0 | 1.9 |
| *S. cerevisiae* astral | 0.3–1.5 | 0.3–1.5 | — | — |
| *Arabidopsis* cortical, 21 °C | 3.5 | 9.0 (plus end) | 0.17 | 1.00 |

The QC bands in `qc.PLAUSIBLE_SPEED_UM_MIN`, chosen with the `assay` argument, are these typical
ranges with a margin, and a median growth rate outside its growth band raises `implausible_speed`;
no check reads the shrink band. The flag withholds the growth rate only outside the unspecified-assay
band, 0.2–40 µm·min⁻¹. A rate inside that band but outside a named assay's band is a caveat,
because a treatment can move a real rate outside the typical range (`trust.implausible_speed_blocks`).

| `assay` | growth band (µm·min⁻¹) | shrink band (µm·min⁻¹) |
|---|---|---|
| `in_cell_comet` | 8–30 | 10–40 |
| `in_vitro_tubulin` | 0.5–6 | 10–60 |
| `s_pombe` | 1–6 | 2–9 |
| `s_cerevisiae` | 0.1–3 | 0.1–3 |
| `plant_cortical` | 1.5–6 | 4–15 |
| `unknown` | 0.2–40 | 0.2–80 |

Anchors:

- **In-vitro growth** — Duellberg *et al.* 28 nm·s⁻¹ = 1.7 µm·min⁻¹ at 20 µM; 33 nm·s⁻¹ = 2.0 with
  Mal3 ([10.7554/eLife.13470](https://doi.org/10.7554/eLife.13470), PMID 27050486). Cross-checks
  against Walker's rate constants: `(8.9×10 − 44)/1625` = **1.66 µm·min⁻¹ at 10 µM**; at 15.5 µM →
  **3.47**. Two independent methods agreeing — good unit test.
- **In-vitro shrink** — Walker 733 s⁻¹ ÷ 1625 = **27.1 µm·min⁻¹**; Duellberg 480 nm·s⁻¹ = **28.8**.
  But O'Brien *et al.* show strong Mg²⁺ dependence, **individual MTs spanning 12–250 µm·min⁻¹ at
  6 mM Mg²⁺** ([10.1021/bi00480a014](https://doi.org/10.1021/bi00480a014), PMID 2397205) — keep the
  shrink window wide and do not assume unimodality.
- **In-cell growth** — Matov *et al.* 16.8 ± 7.4 raw / 18.7 ± 7.4 corrected
  ([10.1038/nmeth.1493](https://doi.org/10.1038/nmeth.1493), PMID 20729842); de Gaulejac *et al.*
  329 ± 171 nm·s⁻¹ = **19.7 µm·min⁻¹** (µ=13.9, σ=16.3)
  ([10.3389/fmolb.2021.745089](https://doi.org/10.3389/fmolb.2021.745089)); Zwetsloot, Tut &
  Straube 0.2–0.4 µm·s⁻¹ = **12–24** (Essays Biochem 2018;62(6):725–735, PMC6281472).
- **In-cell inferred shrink** — Matov 17.6 ± 14.7 raw / 24.4 ± 14.3 corrected.
- **Simulation ground truth** — best-specified parameter set in the literature (Applegate *et al.*,
  chosen to reflect experimental values): growth **20 ± 2**, shrink **30 ± 3**, growth time
  **20 ± 4 s** (→ `f_cat` = 3 min⁻¹), shrink time **10 ± 4 s** (→ `f_res` = 6 min⁻¹). Use for
  regression fixtures.
- **Yeast** — Drummond & Cross for *S. pombe*
  ([10.1016/s0960-9822(00)00570-4](https://doi.org/10.1016/s0960-9822(00)00570-4), PMID 10898975);
  Shaw *et al.* for *S. cerevisiae* astral
  ([10.1083/jcb.139.4.985](https://doi.org/10.1083/jcb.139.4.985), PMID 9362516). **Note
  *S. cerevisiae* shortens at velocities similar to growth — do not assume shrink > growth in
  validators; it is false for budding yeast.**
- **Plant** — Kawamura & Wasteneys 2008, as tabulated in PMC2808237. ⚠️ Secondhand from a
  simulation paper's parameter table; verify before publication. Wild-type 21 °C three-state set:
  `v_pg` 3.50, `v_ps` 9.00, `v_ms` 0.53 µm·min⁻¹; `f_gp` 0.20, `f_gs` 0.17, `f_ps` 1.02, `f_sg`
  1.00 min⁻¹. Plant cortical MTs treadmill — plus-end dynamic instability plus slow minus-end
  depolymerisation, translocation ~1–2 µm·min⁻¹ (Shaw, Kamyar & Ehrhardt,
  [10.1126/science.1083529](https://doi.org/10.1126/science.1083529), PMID 12714675). **Minus-end
  dynamics must be a first-class quantity**, not an afterthought.

**Transition frequencies** — the primary source for both regimes is Komarova *et al.* 2009
([10.1083/jcb.200807179](https://doi.org/10.1083/jcb.200807179), PMID 19255245), which is unusually
useful here because it reports in-vitro **and** in-cell measurements in one study, and measures the
in-cell numbers with **two independent labels**:

| Komarova Table I — CHO-K1, in cells | n | growth µm·min⁻¹ | `f_cat` min⁻¹ |
|---|---|---|---|
| Control, YFP-CLIP-170 (+TIP comet) | 100 MTs; 7 cells | 24.3 ± 8.3 | **0.3 ± 0.1** |
| Control, Cy3-tubulin (direct label) | 37 MTs; 3 cells | 18.5 ± 5.3 | **0.2 ± 0.1** |
| EB1/EB3 depleted | 101 MTs; 8 cells | 22.6 ± 8.4 | 3.2 ± 0.9 |

| Komarova Table II — CHO-K1, cell periphery | n | shrink µm·min⁻¹ | `f_res` min⁻¹ |
|---|---|---|---|
| Control cells | 200 MTs; 10 cells | **30.0 ± 9.4** | **10.0 ± 1.8** |

| Komarova Table III — in vitro | growth | shrink | `f_cat` | `f_res` |
|---|---|---|---|---|
| Pure tubulin, no EB | 0.50 ± 0.19 | 10.37 ± 2.85 | **0.13** | **0.09** |
| + EB3 (200 nM) | 2.36 ± 0.48 | 15.50 ± 4.85 | 1.17 | 0.59 |
| + EB3-GFP (200 nM) | 2.75 ± 0.37 | 14.67 ± 2.46 | 0.76 | 0.40 |

Three things follow that matter for QC:

1. **Comet-based and direct-label `f_cat` agree in the same cell line** (0.3 vs 0.2 min⁻¹, scored
   from CLIP-170 tracks in 7 cells and Cy3-tubulin in 3 others) — so 0.2–0.3 min⁻¹ is a defensible
   band for control CHO-K1 cells, not a modality artifact. LLC-PK1 tubulin values run 0.9–2.3 min⁻¹
   (`docs/REAL_DATA_RESULTS.md` §5).
2. **`f_res` is ~30–70× larger than `f_cat` in cells** (10 vs 0.2–0.3 min⁻¹). This is not a typo and
   not a biological paradox: the denominators differ enormously. Shrinkage is fast (30 µm·min⁻¹) so
   shrink phases are seconds long, while growth phases run minutes. A QC band that assumes `f_res`
   and `f_cat` are the same order of magnitude will fire constantly.
3. **Comet-*inferred* shrinkage (17–25 µm·min⁻¹) runs below directly-measured shrinkage
   (30 ± 9)** — expected, because comet gap-linking only recovers shrinkages that *end in an
   observed rescue*, and those are the shorter, slower ones. Do not cross-compare the two.

Walker *et al.*'s in-vitro figures corroborate the pure-tubulin row: catastrophe frequency spans
**0–0.008 s⁻¹ (0–0.48 min⁻¹)** over 7–16 µM tubulin (their Fig. 7 axis), decreasing with tubulin
concentration, plus end slightly higher than minus. Two internal cross-checks confirm the scale —
mean plus-end elongation duration at 7.7 µM was **2.6 ± 1.3 min** (⇒ `f_cat` = 0.38 min⁻¹), and mean
minus-end shortening duration at 11.2 µM was **0.08 ± 0.03 min** (⇒ `f_res` = 12.5 min⁻¹). Walker
also states that at 10–11 µM *"plus end microtubules were rarely rescued before complete
depolymerization took place"*, which is the basis for treating plus-end rescue in pure tubulin as
near-zero.

Walker is also the **origin of the growth-time denominator** in §1.1, stated operationally:
*"We calculated the frequency of catastrophe (kc) … by (a) summing the time of elongation for all
microtubules observed in elongation, and (b) dividing this time into the number of observed
catastrophes."*

⚠️ **Caveat on all pre-2011 frequencies.** Walker computed these under the explicit assumption that
*"phase transitions appeared to occur independently of the duration already spent in a particular
phase"* — the first-order assumption that Odde *et al.* 1995 and Gardner *et al.* 2011 later showed
is **false for plus ends** (§1.6). A single `f_cat` from that era is a population average over an
age-dependent hazard, so treat these as plausibility bands, not as parameters of a memoryless model.

⚠️ Rusan *et al.*'s absolute mitotic transition frequencies were not traced, so only their
mitotic-vs-interphase *ratios* are quoted here.

**QC hint from Rusan:** the mitotic phenotype lives almost entirely in the transition frequencies
and pause fraction — `f_cat` ↑2×, `f_res` ↓4×, pause 73.5%→11.4%, dynamicity ↑3.6×, while
**elongation and rapid-shortening rates were unchanged**. A verdict that only checks velocities
will report "no difference" between interphase and mitosis.

---

## 2. EB / +TIP comet limitations

### 2.1 What a comet is

EB proteins bind a **nucleotide-dependent structural region** at the growing end — not a point.
Maurer *et al.* showed by cryo-EM that the Mal3 CH domain **bridges protofilaments except at the
seam**, binding close to the exchangeable GTP site, so it is *"ideally positioned to sense the
microtubule's nucleotide state"*; the same region is the stabilising structural cap
([10.1016/j.cell.2012.02.049](https://doi.org/10.1016/j.cell.2012.02.049), PMID 22500803).

Duellberg *et al.* measured it: *"the protective caps are formed by the extended binding regions of
EB proteins. Cap lengths vary considerably and longer caps are more stable. Nevertheless, the
trigger of instability lies in a short region at the end of the cap."*

The comet shape arises because binding sites **mature (decay) exponentially behind the tip**.

### 2.2 Comet length and its relation to growth rate

```
I(x) = A · exp(−x / L)  ⊛  PSF(x)
L_comet ≈ v_g / k_m
```

`k_m` = end maturation rate. Duellberg measured **k_m = 0.16 s⁻¹**; EB cap decay after tubulin
washout **0.33 s⁻¹** (theory 0.35).

So comet length should scale linearly with growth rate — but **in cells the instantaneous
correlation is weak**: de Gaulejac *et al.* report maximum **R = 0.47**, and only after averaging
over **k = 5 frames (2.5 s)**, consistent with fast EB exchange (**decoration time ≈ 2 s**).
**Do not use comet length as a per-frame proxy for growth rate.**

The detector therefore names its image measurement
`comet_halfmax_extent_px`: the distance between the two half-height crossings
of the background-subtracted profile after detector smoothing. The front and
rear peak-to-crossing widths are stored separately. This is an operational
image-profile extent, not polymer length, GTP-cap length, or a universal cap
lifetime. `comet_length_px` remains only as an equal deprecated v1 alias.

The same half-widths provide `tip_direction_asymmetry =
(rear-front)/(rear+front)`. It is a descriptive 0–1 score, not a calibrated
probability. No threshold is used to accept or reject a tip because the
synthetic and hybrid data do not supply native biological ground truth for such
a cutoff. The value makes round/symmetric or overlapping profiles visible for
review without inventing certainty.

Photometry and profile measurements are made on the detector's input image. In
the product pipeline that is normally the preprocessed analysis image, so it is
not described as raw camera photometry. The result records the detection,
photometry, and profile image stages. A measurement whose complete annulus or
profile walk leaves the field is null while the detection coordinate remains;
the receipt names every affected detection ID. Border replication is a display
or filtering boundary rule, not missing experimental evidence.

Measured lengths: HT-1080 control **1252 ± 624 nm**, nocodazole **525 ± 245 nm**. In vitro
*"several hundred nanometers"* — consistent with `v_g/k_m` = 28/0.16 ≈ 175 nm. In vivo GTP cap:
**~270 EB1 dimers**, **cap ≈ 750 tubulin subunits**, ~60× a single-layer (13-subunit) cap; the cap
**tail** 500–2000 nm from the tip promotes rescue (Seetapun *et al.*,
[10.1016/j.cub.2012.06.068](https://doi.org/10.1016/j.cub.2012.06.068), PMID 22902755).

**Sanity check:** implied `k_m = v_g / L_comet`. HT-1080: 328/1252 = **0.26 s⁻¹**, same order as
in-vitro 0.16. A fit implying `k_m` outside ~0.05–1 s⁻¹ means a bad fit or wrong pixel calibration.

### 2.3 Comets mark growth only — the six-way confound

**Catastrophe and rescue cannot be measured directly from EB comets.** A comet vanishes when growth
stops, identically whether the cause is:

1. a genuine catastrophe,
2. a genuine pause (EB unbinds within ~2 s either way),
3. the MT leaving the focal plane,
4. a detection false negative (crossing comets, low peripheral SNR),
5. photobleaching,
6. a tracking / linking failure.

Applegate *et al.* state it directly: *"Gaps occur in the forward direction as a result of 1) [a MT]
moving out of the focal plane, 2) a false negative during detection (common when MT plus ends cross
one another), or 3) a MT pause."*

Two independent damage estimates:

- Matov *et al.*: *"only 20–30% of pause and shortening events are captured."*
- Wittmann: *"terminal shortening phases are hidden because a shortening phase has to be followed
  by a growth phase in order to be detected by the clustering algorithm"* — so **the last shrinkage
  of every MT in the movie is systematically missing.**

**Comet-mode contract:**

- **No shrink segments are ever emitted.**
- Shrink rate, rescue frequency, dynamicity and % time shrinking return **null, never 0**.
- Catastrophe frequency is reported as an **apparent** rate from comet disappearance over observed
  growth time.
- Tracks alive at the last frame are excluded from the termination-based
  `upper` numerator while their observed growth time remains in the denominator.
  So are tracks last seen inside the gap-closing window before it: with a 2-frame window a
  comet last seen at frame `n − 3` or later could have reappeared after the end and still been
  linked, so its ending was not observed. Growth after frame `n − 1 − window` leaves the
  termination denominators too (`dynamics.time_growth_movie_end_window_min`), because no ending
  there could have been counted. The window is `dynamics.catastrophe.movie_end_window_frames`.
  `mtrack track` and curation replay set it to the linker's `max_gap_frames`, whatever
  `--max-internal-gap-frames` says. A direct `compute_summary` call without `max_gap_frames`
  uses the segmentation's `max_internal_gap_frames` instead, which is 3 when `segment_tracks`
  runs with its default, one more than the linker's default of 2.
  A backward gap is an observed mid-track disappearance/reappearance event and
  remains in `lower` even if that track later survives to the last frame; this is
  why the two operational estimates need not be ordered. Border endings are
  included in `upper` and excluded in
  `excluding_border_terminations`, so both policies are visible.
- `summary.dynamics.comet_mode` records the modality and
  `result.params.dynamics` records the segmentation controls. There is no
  per-quantity `is_inferred` field in `mtrack.result.v1`.

**Which way a comet track points.** Comet mode orients each track by its net displacement: the sign
of the whole track's start-to-end displacement along its axis (`orientation_source` =
`net_displacement`, `params.dynamics.orient` = `net`). A comet is visible only while its tip grows,
so the whole track's direction is its growth direction. The alternative, the sign of the first
resolvable block (`first_phase`, the labelled-tip opt-in), reverses a track that opens with a few
mislinked points moving the other way: the mislink is reported as growth, the real comet becomes a
backward `pause`, and the track adds no ending. In a minimal case, four points at −3 px/frame
followed by 16 frames at +3 px/frame give one 6 s growth segment at the mislink's speed under
`first_phase`; net displacement makes the 32 s comet the growth segment. Against `first_phase`, on
the control neuron (DMSO cell 0004) net displacement flips 81 of 1,353 tracks and cuts the tracks
that mostly run backward from 84 to 32; on a taxol neuron (cell 0000) it flips 32 of 553, backward
from 39 to 18. The growth median is 19.78 against 19.59 and 15.84 against 15.57 µm/min, and the
share growing away from the cell body 85.3% against 85.3% and 92.6% against 92.3%
(VALIDATION §5.10). On the simulators the growth estimator's bias is the same or smaller with net
displacement (§2.8 study, both orientations). `dynamics.n_tracks_ending_backward_comet` counts the
tracks that end backward. `scripts/comet_orientation_audit.py` and
`examples/comet_orientation_audit.csv` compare the two rules on 18 preset movies.

Wittmann's cross-modality prohibition is binding: *"data derived by geometrical clustering of +TIP
growth tracks cannot be directly compared to conventionally determined MT dynamics parameters."*

### 2.4 Bias direction of apparent `f_cat` — bracket, don't correct

Two effects act on it:

- **Inflating** — tracking failure, focal-plane loss, bleaching, crossing comets all add spurious
  disappearances to the numerator.
- **Censoring** — a track still growing at the movie end, or last seen inside the gap-closing
  window before it, contributes its observed growth time up to that window and no event to any
  comet estimate. A track ending at the field edge is an event in `upper`
  (`unexplained_termination_rate`), which keeps all its growth time. It is no event in
  `excluding_border_terminations`, which also leaves out its growth time inside the field-edge
  band. Keeping observed censored exposure is required. The time
  before a track reaches the track minimum is not at risk and is not exposure (left truncation,
  §2.8). Under a constant hazard with censoring independent of the event, events over exposure is
  the usual maximum-likelihood estimator and is consistent, and censoring does not imply a universal
  downward bias. It is not
  unbiased in a finite sample: with n ≥ 2 fully observed episodes its expectation is n/(n−1) times
  the rate, so two exponential episodes at 1/min give 2/min on average. Informative censoring
  (endings at a boundary that itself changes catastrophe) or a hazard that depends on phase age
  biases it at any sample size, in a direction that depends on which of these holds.

**In the measured configurations the inflating terms dominated.** On the committed product
benchmark (`examples/product_benchmark/benchmark_results_product.csv`, columns
`biology_bracket_upper` and `biology_catastrophe_freq_per_min_true`), `upper` was **3.39 to 4.89
times** the simulator's true catastrophe frequency on all six presets (+239% to +389%). The
simulator's growth-termination rate (`biology_growth_termination_freq_per_min_true`, every growth
end whatever its cause) is itself 2.0 to 3.4 times its catastrophe frequency: growth also ends at
pauses, the field edge and the length cap. Against that rate `upper` was still +41% to +114%, the
risk-set estimator's excess on these movies: their growth lifetimes are not exponential and the
tracker makes endings of its own (§2.8). VALIDATION §4.5 measures the calibration
ratio for one preset. These results establish the bias direction for those runs, not a
mathematical upper bound for every acquisition.

Two caveats on generalising that factor:

- The synthetic harness is 2D and has **no focal-plane loss**, and its bleaching is a smooth
  exponential, not stochastic single-molecule bleaching (VALIDATION §7) — both can inflate the
  apparent rate in real data, but their presence does not prove the net bias direction.
- The harness may lack MTs that depolymerise to completion and never return. Those are Wittmann's
  hidden terminal shortenings, a deflating term present in real data but absent from the sim.

⚠️ **No published correction factor for comet-derived `f_cat` was found.** The nearest thing is
Matov *et al.*'s raw/corrected pairs (growth 16.8→18.7; shortening 17.6→24.4 µm·min⁻¹) — but those
correct **velocities, not frequencies**, and the derivation of the correction was not retrieved.

**Recommended: report two operational estimates rather than correct.** The
field names remain `upper` and `lower`, but coverage is an empirical validation
result, not a guarantee:

| Estimator | Counts | Expected bias |
|---|---|---|
| Every unexplained comet disappearance | includes tracking failure, focal loss and bleaching | often high |
| Only disappearances gap-linked to a re-appearance (bgap→shrink) | requires an observed rescue, so terminal shortenings are invisible | often low |

Emit both, plus the synthetic-calibrated ratio from our own harness, and score
`bracket_covers_truth` and `bracket_width_ratio` on synthetic data. The bias
depends on our detector, linker, SNR, comet density and movie length — which is
exactly why Applegate *et al.* benchmark against simulation rather than
publishing a universal factor.

**Border censoring can be informative.** The image border is a field-of-view boundary; it is not
evidence of a cell cortex. Where the field edge does coincide with the cell edge, comets can end
there partly *because* the cortex promotes catastrophe — reduced growth rate when tubulin cannot
access an end-on MT, plus cortical CLASP / paxillin / dynein; the Gardner review also notes
multi-step catastrophe alone predicts more catastrophes at the periphery. Not counting border
terminations as events (`excluding_border_terminations`) then removes catastrophe-enriched
endings from the numerator and lowers the rate by an unknown amount. An imaging edge can also be
informative with no biological boundary behind it, when which tracks leave through it, and how
soon, depends on their catastrophe risk. Retaining the growth time of border-ending tracks in the
denominator is correct under *non-informative* censoring; whether that assumption holds depends on
what the edge is, which the image alone does not show. **Emit `f_cat` with and without
counting border terminations** so the size of the effect is visible. The figure without them
leaves out those tracks' growth time as well as their endings, so it is not a bound on the
biological rate either.

### 2.5 Comet speed vs true growth rate

Comet speed is a **good** estimator of instantaneous growth rate — the one thing comets do well —
with two systematic biases:

1. **Slow growth is invisible.** Applegate: *"the manual method classified these slow growth phases
   as pauses… growth was defined by comet detectability and not by speed."* Their hand-tracking
   floor was **~10 µm·min⁻¹ (1 px/frame)**.
2. **Automated trackers report slower means than hand-tracking**, because manual tracers prefer
   bright fast comets and because *"the manual measurements contained many growth phases that were
   shorter in duration than the minimum number of frames used to generate growth tracks"* (4 frames
   in Matov, 3 in plusTipTracker). **Automated means are the more defensible number**; hand-tracked
   literature means are upward-biased.

Within a tracked EB-comet lifetime, the v1 segment enum uses `pause` for
compatibility. Interpret that label operationally as a **slow-or-ambiguous
visible comet state**, not as proof that the underlying microtubule paused. A
true pause can lose EB signal and disappear from the tracked lifetime entirely;
a sub-threshold or noisy visible trajectory can receive the same enum.

### 2.6 Nucleation / appearance events

A comet appearing de novo is a candidate nucleation — or a rescue, or an MT entering the focal
plane, or re-detection after a gap. +TIP imaging enabled *"the estimation of nucleation rates"*
(Applegate). Useful outputs: appearances per µm² per min; spatial map of appearance positions;
distance to nearest MTOC. **Only meaningful after true appearances are separated from post-gap
re-detections** — same linking machinery, same caveats.

### 2.7 Analysing part of the field

A region of interest changes what the counts describe, and it adds a boundary that comets
cross while still growing. `mtrack.track(roi=...)` therefore treats a comet track that ends at
the region boundary as censored, like one alive at the last frame, rather than as a
catastrophe. A track counts as leaving when its last point lies within 5 px of the boundary, or
when its final per-frame displacement carries it outside within one frame. The boundary is the
outline of the union of the shapes: an edge that two touching polygons share lies inside the
region. Counting those exits as events read 1.2 to 2.7 times the true in-region rate on
`mtrack.synth`.

The growth time and length spent where an ending would have been censored leave the
denominators of the termination estimates (`upper` and `excluding_border_terminations`) too;
this is the risk set of survival analysis. Without it, the estimate fell with the region's
perimeter-to-area ratio, so regions of different size were not comparable. `lower` counts
backward gaps, mid-track events in tracks that go on, so no ending of its own is censored and
it divides by all growth time and length (`catastrophe.growth_time_lower_min`,
`growth_length_lower_um`).

Against the true catastrophe rate inside a central half-width region (estimate / truth),
one-frame extrapolation read 0.95 on `realistic_tirf`, 0.94 on `crowded`, and 0.93 on comets
growing at 26 µm/min (8 px per frame). The distance rule alone read 1.61 on the fast comets,
because their last point inside the region often lies beyond 5 px of the boundary. Three-frame
extrapolation read 0.82 to 0.89. The whole-field estimator reads 1.10, 1.13 and 0.95 on the same
movies (`python/tests/test_analysis_inputs.py`).

What a region result supports:

- Growth-rate medians agree with the whole field within sampling: at most 0.16 of the
  whole-field IQR in the test.
- Counts, track numbers and population statistics describe the region. Divide by
  `summary.analysis_region.area_um2`, never the field area, for any per-area quantity, such as
  the appearances per µm² per min of §2.6.
- The termination estimates describe the region's interior and read somewhat low: `upper` was
  0.85 of in-region truth in the committed test. A comet that enters the region late is
  truncated, and below the 5-frame minimum it is dropped with its ending.
- If the boundary follows a cell edge, the excluded band is where the cortex promotes
  catastrophe (§2.4). The termination estimates then describe the cell interior and read below a whole-cell
  rate.
- Within-frame crowding QC sees only detections inside the region, so crowding near the
  boundary is understated.

### 2.8 The growth-rate and termination-rate estimators

**Growth rate.** The headline `growth_rate_um_min.median` is the median, over growth segments with at
least five real detections, of each segment's speed from a straight-line fit of position against
time along the track's axis. One value per growth episode, as plusTipTracker and the EB-comet
literature report it. `mtrack.dynamics.growth_segment_speeds` is the one function the summary,
`mtrack.biology` and `mtrack.validate` read the values through. We compared it with three
alternatives on two simulators, on true tracks and on mtrack's own, at 0.6 to 10.6 px per frame
(`scripts/growth_estimator_study.py`; VALIDATION §5.10): the all-segment median, a per-track
median of frame-to-frame speeds, and per-track net displacement over time. On mtrack's own tracks
the fit is lowest on mtrack's simulator (1.5% against the all-segment median's 1.8%) and ties the
all-segment median on the independent one (3.5%); it is lower than the all-segment median on both
simulators' true tracks, and its largest mean bias over the four columns is the smallest (3.6%).
The all-segment median has the smaller single worst condition (6.7% against 7.4%). A frame-to-frame median follows a curved path
(0.0% on the independent simulator's true tracks, where the fit reads 3.6% low), but localisation
noise adds length to every short step: at 0.6 px per frame it read 23% high on mtrack's tracks. Why
the fit reads low on curved paths: a line along one axis measures the chord, so the shortfall grows
with the distance a segment covers (−3.5% at 2.4 px per frame, −6% at 9-11 px, on curved true
tracks). The stated error (§5.7) carries it. It counts only segments with at least the track minimum of real detections
(`dynamics.growth_rate.min_observations`: the linker's `min_track_length_frames`, 5 by default;
else `min_track_frames`; never below `min_segment_frames`). Shorter pieces exist only inside longer
tracks, and the 0.5 µm displacement floor lets a piece be growth only when it is fast: 0.5 µm over
two intervals is 15 µm/min at 1 s frames, over three 10 µm/min. Counting them would add a
truncated, fast sample: on the neuron movies 21-31% of growth segments, median 22-27 µm/min whatever
the drug. They stay in classification, percent time and the exposure; `dynamics.growth_rate` gives
their count and median (`n_short_segments_excluded`, `short_segments_median_um_min`) and the
all-segment median (`all_segments_median_um_min`).

Beside the headline, per unit of growth time: `time_weighted_median_um_min` (each segment weighted by
its duration; half of all growth time is spent above it) and `pooled_um_min` (length grown / growth
time over the same segments). Real comets slow with segment length (Spearman about −0.3 on the neuron
movies), so these read lower than the per-segment median there; they are also less sensitive to how
short episodes and split segments are counted.

What remains selected: at the minimum, the displacement floor still implies 7.5 µm/min at 1 s
frames and 3.75 µm/min at 2 s, and the 2-SE slope test 3.8 µm/min for five 1 s points at σ = 0.1 µm.
Detection count depends on episode lifetime, so where speed and lifetime are related the population is
selected by speed too. The truth this median approximates is the median rate of growth episodes
lasting at least `min_observations` frames, which depends on the frame interval; the all-episode
median is lower by the selection (VALIDATION, "Growth-rate and termination-rate estimators"). It
is not exactly that
population, because the displacement floor still drops slow episodes at the shortest durations: two
noiseless five-point episodes at 3 and 12 µm/min at 1 s frames give 12, not their median 7.5.

**Comet disappearance rate.** Comets that stop being tracked, per minute of growth after a comet's
n-th detection, where n is the track minimum in force for that result (the fifth by default). The
reply names n and the endings counted, built from `dynamics.catastrophe.risk_set` whenever a result
is printed: "7.2 per min of growth after a comet's fifth detection (1,062 endings)" on the control
neuron (`mtrack.dynamics.ending_rate_unit`). It
rises with catastrophe frequency and also counts comets that leave the focal plane or dim. This is
what `catastrophe_freq_per_min.upper` holds in comet mode (the field keeps its v1 name). It counts
every way a comet track ends (catastrophe, pause, fading, leaving the focal plane, a tracking break),
so it is not a catastrophe frequency: on simulations it reads 12-19% above the true growth-ending
rate from tracker-made endings. When growth lifetimes are not exponential it reads high if the
ending rate rises with comet age (20-82% at 2-10 s frames, gamma shape 3) and low if it falls
(22-34%, gamma shape 0.5) (`mtrack.dynamics.ENDING_RATE_RELATION`). The event is a track whose last bridged phase is growth
ending at a last detection outside the movie-end gap window. `upper` (`unexplained_termination_rate`) counts
field-edge endings as events; `excluding_border_terminations` censors them. Region-boundary endings
are censored in both. A pause after a backward comet interval is not bridged into the growth before
it.

A comet is kept only once its track reaches the track minimum n (5), so a kept track could not have
ended in the n − 1 intervals before its n-th detection. Counting those intervals as exposure
(immortal time) would bias a constant hazard low: −12% at 2 s frames, −41% at 10 s. The exposure is
the risk set: the growth intervals after the n-th detection (growth only, as the rate is per minute
of growth; a pause bridged into growth still counts its ending), less the movie-end window and the
region band, plus one interval per counted ending, the one it ended in. Interval (k, k+1) is the trial
for an ending after frame k and is judged at the latest real detection at or before k: it leaves the
exposure when an ending there would have been censored (a region exit, and for
`excluding_border_terminations` a point within `border_px` of the field edge). With h = endings /
intervals, the rate is the constant-hazard estimate

```
rate = −ln(1 − h) / Δt        per µm = rate × (survived at-risk time / at-risk length)
```

`dynamics.catastrophe.risk_set` records the counts, intervals and exposures. h = 1 (every trial ended
the comet) gives no rate. `dynamics.catastrophe.events_over_all_growth_time` holds the endings over
all growth time, without left truncation.
`time_growth_for_fcat_min` and `catastrophe.growth_time_min` keep their meaning (growth time outside
the window and band), not the risk-set exposure.

The estimator is consistent for a common constant hazard with correctly observed endings and
non-informative censoring; it is not unbiased in a small sample. A hazard that rises with comet age
reads high (gamma shape 3: +20% at 2 s, +38% at 4 s, +82% at 10 s); one that falls reads low. The
real neuron movies show a flat ending hazard from 5 to 25 frames of age, which is why the
constant-hazard form is the reported one. Endings the tracker creates (fragmentation, focal-plane
loss) still inflate the count: on simulated constant-hazard movies through the full pipeline the
rate reads 12-19% high at 2-4 s frames (VALIDATION, "Growth-rate and termination-rate
estimators"). Missed
detections bias it too: a comet that dies inside a linked gap is recorded as ending at its last
detection, one trial early, so a track with many gaps reads high (about 10% at 10 s frames when every
other detection is missed), and its qualifying detection comes later than n − 1 intervals.

The ceiling `60 / (Δt (n − 1))` (§1.5) is a minimum-duration scale, not a bound: the
left-truncated estimate can exceed it. `expected_loss_at_upper` = 1 − exp(−upper (n − 1) Δt / 60) is the
share of comets, conditional on a first detection, that end before they can be counted, evaluated at
the same corrected rate.

`validate`'s track-level comet disappearance rate uses the same left truncation (the tracker's
`min_track_length_frames`) and movie-end window, over whole-track spans; it does not apply phase
classification, the field-edge band or the region band. The growth median is scored against both
the all-episode truth and the truth of episodes covering at least `min_observations` frames.

Labelled-tip transition rates and the backward-gap `lower` estimate keep their exposure.

---

## 3. Imaging parameters and linking-distance arithmetic

### 3.1 Diffraction limit and what a comet looks like in pixels

```
Rayleigh:      d = 0.61 λ / NA               → 222 nm  @ λ 510 nm, NA 1.4
Abbe:          d = λ / (2 NA)                → 182 nm
Airy FWHM:     FWHM ≈ 0.51 λ / NA            → 186 nm
Gaussian PSF:  σ = FWHM / (2√(2 ln 2))
                 = 0.2166 λ / NA             → 78.9 nm
```

The Gaussian σ is **derived, not cited**: `0.51 / (2√(2 ln 2)) = 0.216577…`; `0.51 λ/NA` is the
textbook FWHM of the Airy disc. The simulator uses the coefficient `0.21664`, which is 0.029%
higher. It is close to, but is **not the rounding of**, `0.216577…`, and its source is unknown.
The difference is negligible relative to the Gaussian approximation itself, and keeping it keeps
seeded movies and their benchmark snapshots reproducible.

Wittmann's practical figure: *"the resolution limit… with a 1.4 NA objective lens under optimal
conditions is ~250 nm"* — real systems are worse than theory. Applegate modelled comets as **2D
Gaussians, short-axis σ = 1.5 px at 0.1 µm/px (150 nm), matching the PSF of the microscope**, with
**eccentricity 1–5**, long axis parallel to growth.

**A comet is an anisotropic Gaussian ~3–4 px minor width × ~4–15 px major length at 100 nm/px.** The
detector must be anisotropy-aware; an isotropic LoG/DoG will mis-localise the comet head **along
the growth axis**, and that error propagates straight into velocity.

**The default sub-pixel refinement recovers about half of a sub-pixel offset.**
`_refine_centroid` in `detect.py` takes one Gaussian-weighted centroid of the
detector response, with the weighting envelope centred on the integer maximum,
so the envelope pulls each estimate towards that pixel's centre. On a noiseless
σ = 1.5 px spot with the DoG detector, true offsets of 0.1, 0.3 and 0.5 px came
back with errors of −0.048, −0.143 and −0.240 px. The steerable detector on the
same round spot gave −0.092, −0.272 and −0.456 px. The error depends on where
each spot falls within its pixel, so it adds position-dependent noise to every
track and inflates the localisation-noise s.d. that dynamics estimates from
track residuals (`noise_sigma_um`), which widens the slope standard error
behind the pause threshold (§1.4). `subpixel="parabolic"` recovered the same
offsets to within 0.013 px. Population median growth rates are the same under
centroid and parabolic refinement across 8 synthetic seeds, so the centroid is
the default; per-track positions and the noise estimate carry the bias.

Wittmann: *"tubulin dimers are about 8 nm long and are thus small compared to this approximate
diameter of the microscope point spread function, [so] any discernible MT length change represents
the addition or removal of several hundred tubulin subunits."*

### 3.2 Nyquist and pixel size

Requirement: *"the effective pixel size of the captured image should be ~2–3 fold smaller than the
resolution limit"* → **~85–125 nm/px**.

| Detector | Effective px @ 60× | Verdict |
|---|---|---|
| Sony Interline CCD, 6.45 µm | **107 nm/px** | ✅ |
| EMCCD, 16 µm | **266 nm/px** | ❌ *"insufficient for optimal sampling"* |

Binning halves detector resolution; two-photon halves optical resolution — **both contraindicated**.
Matov requires **< 100 nm** effective pixel size. Published values: 0.105 µm/px (Applegate EB3),
0.1 (Applegate sim), 103 nm with 63×/1.46 (de Gaulejac).

**Support 100–160 nm/px.** Warn above ~130; error above ~250.

### 3.3 Frame interval

| Modality | Recommended Δt |
|---|---|
| Semi-manual tracking of labelled tubulin | **2–5 s** |
| Automated +TIP comet tracking | **0.5–1 s (1–2 fps)** |
| plusTipTracker tested regime | **0.5–2.0 s** |

Exposure **~200–500 ms**. Wittmann: 4 fps at <200 ms is achievable, but *"slightly longer exposure
times (~500 ms) combined with lower illumination intensities are usually acceptable."* Movie length:
Applegate benchmarked 75–100 frames; Wittmann recommends **5–10 MTs per cell in ≥5 cells, 5–10 min
per MT**.

#### Frame clocks

mtrack gives a movie one frame interval. When a file stamps every frame (OME `DeltaT`, MetaMorph
`.stk`, the microscope readers), the stamps give that interval only when two tests hold on the
first-plane clock and on every contributing plane:

- no gap: every interval lies within 5% of the median, plus a stamp-resolution allowance of 1 ms or
  5% of the median, whichever is smaller. The band is 5.1% of the median at 1 s, 7% at 50 ms and
  10% at 20 ms or less, so at a 1 ms interval a doubled step is refused;
- no structure: over every run of 2 or more consecutive intervals, the mean interval lies within
  2% of the interval reported. Two steps (three points) is the shortest segment mtrack fits a speed
  to.

The interval reported is the mean, elapsed time over steps (`delta_t_within_tolerance`). A 3-frame
movie has one run, the whole movie, so the gap test alone decides it. A clock whose intervals lie
within 0.1% of the median, beside a declared interval as close, keeps the declared interval or the
median (`nominal_verified_by_delta_t`, `delta_t_regular`). Otherwise a declared interval agrees when
it lies within 2% of the mean. Beyond that an OME-TIFF's interval is withheld, because an export can
carry either field stale. A microscope file's stamps read frame by frame, in a unit the format
defines (`.lsm` `TimeStamps`, `.nd2` `relativeTimeMs`, `.czi` subblock `AcquisitionTime`, `.oib` and
`.oif` `AbsPositionValue`), supersede a declared interval more than 2% shorter than their mean
(`delta_t_supersedes_nominal`): an ND2 loop set to 1 ms took 16.1 to 16.4 s per frame. The `.czi`
`TimeStamps` attachment and the `.lif` `TimeStampList` never supersede one. A selection without
stamps, beside a stamped channel or plane of the same image, is timed by that clock only when it
passes both tests and agrees with the declared interval, and then takes the interval that clock is
given: the declared one inside the 0.1% band, the clock's mean outside it
(`nominal_verified_by_neighbour_delta_t`). Otherwise the interval is withheld; the warning gives the
reason, and `frame_interval_s` overrides the file.

A fitted speed scales with the frame interval. For a clock that passes both tests, no speed fitted
to 3 or more points is mistimed by more than 2.0%. That is the linear-programming bound for
least-squares fits of 2 to 20 steps at frame intervals of 20 ms to 1 s, and the worst accepted clock
found by search reaches it. Of 66,000 random clocks (jitter, steps, drifts, long frames, dropped
frames, millisecond stamps and separate plane clocks) the rule accepts 23,956 and refuses every
dropped frame. An exactly regular clock stamped to the millisecond passes from 25 ms per frame,
since two steps can lose almost 1 ms between them; below that it can be refused, and the warning
says to pass `frame_interval_s`.

Of the public ND2, CZI, LIF, LSM and OIB files of `docs/VALIDATION.md` §5.12, the rule
accepts every stamped series whose stamps only jitter: single departures reach 2.1% on one plane of
a 19-plane ND2 volume with 56 intervals and 3.4% in a 3-frame CZI. It withholds the two with
structure: a CZI FRAP series whose interval changes from 5.84 to 6.25 s part-way (a run departs by
6.5%) and an ND2 series taken by hand at 5.5 to 12.2 s.

#### Microscope files

Most microscope files record both the interval the acquisition was set to and
the time each frame was taken. mtrack uses the stamps only when they pass the
two tests under "Frame clocks"; otherwise it withholds the interval and the
warning says why. `frame_interval_s` (`--frame-interval-s`) sets it. The setting
and the stamps agree when they are within 2%. When they are not, and the stamps
are ones the table marks, stamps that show the frames came slower than the
setting replace it, because hardware can lag a setting but not beat it; the
load warns with both values. When an image of an `.nd2`, `.czi`, `.oib` or
`.oif` file has time stamps on some planes but not all, mtrack gives no interval
for that image, including for planes whose own stamps are complete; pass
`frame_interval_s`.

Where each value comes from, for the selected image, channel and z plane:

| format | pixel size | interval set | per-frame stamps | stamps replace a shorter setting |
|---|---|---|---|---|
| `.lsm` | `CZ_LSMINFO` `VoxelSizeX`, `VoxelSizeY` | `TimeIntervall` | `CZ_LSMINFO` `TimeStamps` | yes |
| `.nd2` | the first channel's `volume.axesCalibration` | the experiment's `TimeLoop` `periodMs` | each frame's `time.relativeTimeMs` | yes |
| `.czi` | `Metadata/Scaling/Items/Distance`, X and Y | the T scale | each subblock's `AcquisitionTime`, else the `TimeStamps` attachment | subblock times only |
| `.lif` | `DimensionDescription` Length / (NumberOfElements − 1), X and Y | the same for T | `TimeStampList` | no |
| `.oib`, `.oif` | `WidthConvertValue`, `HeightConvertValue`, checked against each axis's StartPosition and EndPosition | the T axis span over MaxSize − 1 or MaxSize steps, whichever is nearer the stamps' median step | each plane's `AbsPositionValue` for T | yes |

An `.oib` or `.oif` without plane times has its interval withheld, because the
span does not say which reading holds. A legacy (version 1) `.nd2` gives
neither value, and the load warns. `params.load.metadata_fields` names the
fields a result used.

### 3.4 Maximum linking distance

```
d_link[px] = v_max[µm·min⁻¹] × Δt[s] / (60 × pixel_size[µm/px])
```

**Canonical case** — a comet at **20 µm·min⁻¹** over **2 s** travels `20/60 × 2 = 0.667 µm`:

- at **105 nm/px** → 0.667 / 0.105 = **6.35 px**
- at **107 nm/px** → **6.2 px**  ← matches `expected_step_px_at_20um_min` in `CONTRACT.md`
- at **160 nm/px** → 0.667 / 0.160 = **4.17 px**

| v (µm·min⁻¹) | Δt 0.5 s @107 nm | Δt 1 s @107 nm | Δt 2 s @107 nm | Δt 2 s @160 nm | Δt 5 s @160 nm |
|---|---|---|---|---|---|
| 5 | 0.39 | 0.78 | 1.56 | 1.04 | 2.60 |
| 10 | 0.78 | 1.56 | 3.12 | 2.08 | 5.21 |
| 20 | 1.56 | 3.12 | **6.23** | **4.17** | 10.4 |
| 30 | 2.34 | 4.67 | 9.35 | 6.25 | 15.6 |

Rules:

- Size `d_link` from the **~99th percentile** of the expected speed distribution, not the mean —
  plusTipTracker uses the 99th percentile of growth speeds for its backward cone.
- **Too small** → tracks fragment; `f_cat` inflated by tracking failure.
- **Too generous** → spurious links; velocities corrupted, false rescue/pause manufactured. Expected
  spurious candidates inside the search disc scale as `N · π · d_link²` — **quadratic**. This is why
  plusTipTracker uses **directional cones (±25–45° forward, ±10–15° backward)** rather than a
  circle: ~5–10× fewer candidates at the same reach.
- **Two radii, not one.** Applegate *"changed the initialization function for the motion-propagating
  Kalman filter to allow a large search radius for particles upon their first appearance… since
  comet displacement between frames may be much larger than would be captured by the more
  conservative search radius required once track directionality has been established."*
- **Growth is unidirectional.** Applegate *"removed the possibility of back-and-forth linearly
  diffusive motion."* Do not use a symmetric Brownian model. A fitted backward
  comet interval is retained as an explicit diagnostic and does not contribute
  to growth exposure.

### 3.5 Path length vs linear fit — never use the sum as growth rate

**Computing growth rate from accumulated path length inflates it.** Positional noise contributes
positively to every step regardless of sign, so it accumulates instead of cancelling. In the
noise-dominated limit (σ ≫ vΔt) the summed path length measures **noise, not motion** — the 2D
frame-to-frame difference has per-axis s.d. `√2σ` when `σ` is the localisation
s.d. of each position, so its Rayleigh mean is `√πσ ≈ 1.772σ` per step,
independent of `v`.

On the committed product benchmark
(`examples/product_benchmark/benchmark_results_product.csv`, column `biology_path_length_inflation`)
path length runs **1.01 to 1.16 times** the linear-fit rate on the same tracks, highest on
`low_snr` (16.51 against 14.21 µm·min⁻¹).

`track_stats.mean_speed_um_min` is nevertheless defined as path length divided
by duration and is retained as a geometry/QC diagnostic. The biological
`summary.growth_rate_um_min` comes from fitted segment slopes; callers must not
substitute the former for the latter.

**Verified MT-specific attribution for the mechanism** — Applegate *et al.* on hand-tracking:
*"the positional error of the manual tracking was large compared to the comet displacement between
consecutive frames, resulting in an apparent increase of the instantaneous growth velocity in
manual tracking."* Same mechanism — positional error large relative to per-frame displacement —
applied to manual rather than path-length computation.

**TrackMate's `CONFINEMENT_RATIO` is endpoint displacement ÷ total path
length.** TrackMate deliberately separates `TOTAL_DISTANCE_TRAVELED` (path
length, inflated) from `TRACK_DISPLACEMENT` (endpoint displacement) and
`MEAN_STRAIGHT_LINE_SPEED` from `TRACK_MEAN_SPEED`. `mtrack` emits the
TrackMate-equivalent median as `qc.confinement_ratio_median`.

That is distinct from result QC's `qc.path_length_inflation`, which is the
median total path ÷ principal-axis range. They are not reciprocals: an axial
track can reverse or revisit a point, making its endpoint displacement smaller
than its principal-axis range. Both diagnose non-straight or non-monotonic
tracks, but their denominators answer different questions.

⚠️ **No paper quantifying path-length-vs-linear-fit specifically for MT growth rates was found.**
The rigorous general treatment lives in the MSD / localisation-error literature, which was not
retrieved here — do not cite it secondhand.

**Do not publish any of these ratios as a universal factor** — the inflation scales with `σ/(vΔt)`
and is acquisition-specific. The fix is structural: **fit, never sum.** The same-named
`biology.path_length_inflation` diagnostic returned by `mtrack.validate.score()`
is `path_length_rate / linear_fit_rate`; it is a direct estimator of tracking
noise-to-signal and is the quantity quoted above. Do not conflate it
with the result-QC principal-axis-range ratio.

### 3.6 Photobleaching, drift, density, temperature

**Photobleaching** degrades SNR monotonically through a movie, so detection sensitivity — and hence
apparent track lifetime and `f_cat` — **drifts within a single movie**. Mitigations: hardware
(camera-triggered) shutters rather than software, *"which typically adds several hundred
milliseconds of sample exposure before and after image acquisition"*; long-pass rather than
multi-bandpass emission filters (*"greater than 50% signal increase at the same exposure
settings"*); oxygen depletion for dyes; riboflavin-free media for FPs.
**Report detections/frame and mean comet SNR vs frame number.** A monotonic decline invalidates any
time-resolved comparison within the movie.

**Drift** adds one velocity vector to all motion in the field. At 20 µm·min⁻¹ true growth, 1 µm·min⁻¹ of
drift is a **5% velocity error plus a directional bias**, and it corrupts the collinearity test that
gap-linking depends on. Correct **before** tracking. But note Wittmann's caution that intracellular
MTs are *"subject to pulling and pushing forces, which result in MT buckling, breakage and movements
of MT ends that are not due to polymerization dynamics"* — **not** removable by global drift
correction. Fluorescent speckle microscopy (<1% labelled tubulin) is the orthogonal control that
separates polymerisation from whole-polymer translocation.

Previous-frame phase correlation is treated as a transform chain: every
consecutive pair must pass the confidence and displacement checks. A rejected
pair does not mean zero movement; it makes all later cumulative transforms
unknown, so correction is withheld. When estimable, the result receipt retains
the full per-frame transform rather than only its endpoint or average.

Each pair's shift is resolved on a 1/100 px grid (`DRIFT_UPSAMPLE` in
`preprocess.py`). The chain sums per-pair shifts, so a coarse grid's rounding
is a bias that grows with every frame rather than noise that averages out. On
a 1/4 px grid, 30 frames of static spots drifting (0.1, 0.1) px/frame measure
as (0, 0) with confidence 1.0, and the `drift_uncorrected` flag would read that
figure. Across 49 static-spot movies
(40 frames, drifts chosen off any grid, noiseless and Poisson), the median
per-frame error was 0.049 px on the 1/4 px grid, 0.0076 px on 1/20 and
0.0037 px on 1/100; the median worst cumulative error over the 40 frames was
1.95, 0.36 and 0.20 px. The finer grid costs two to three times as much per
frame pair: 8.0 ms against 3.2 ms at 256×256 and 88 ms against 43 ms at
1024×1024, on a loaded machine. On the comet-only `drifting` and `realistic_tirf` presets,
one frame pair measures just over the 2 px magnitude bound. A 1/4 px grid
rounds it to 2.0 and reports a wrong drift as estimable (−0.216 px/frame in
x on `realistic_tirf`, true −0.020); the 1/100 px grid rejects that pair and
reports drift as not estimable. The product benchmark's scored metrics are
identical under both grids on all six presets, because drift correction is off
by default.

A frame that is constant along y or x has no shift to register along that axis,
and the pair is rejected before correlation. Without that check the flat
correlation surface has no peak, the upsampled search returns the first
sample of its ±0.75 px window, and eight identical constant frames report
5.25 px of drift with confidence 1.0.

**Density** — Applegate benchmarked 10⁻³ to 1 MT·µm⁻¹, ~0.1 typical, **394 comets/frame** in their
real EB3 movie, with detection false positives and negatives both **< 4%**. Report comet density
per frame as QC.

**Temperature control is mandatory:** *"as any biochemical reaction, the rate of microtubule
polymerization is temperature-dependent."* The plant table shows growth nearly doubling 21→31 °C.

**Modality** — widefield: out-of-focus blur limits you to flat peripheral regions. TIRF: superior
contrast, but only within ~100–200 nm of the coverslip. **Spinning-disk confocal is the versatile
default.** Cells on #1.5 cover glass.

---

## 4. Kymograph sampling and measurement

A kymograph samples intensity along a line or polyline region of interest (ROI)
for each selected movie frame. The mtrack artifact places distance on the
horizontal axis and source time on the vertical axis. A moving end produces a
sloped intensity trace.

```
v[µm·min⁻¹] = (Δd[px] × pixel_size[µm/px]) / (Δt[frames] × frame_interval[s]) × 60

equivalently, from slope s in px·frame⁻¹:
v[µm·min⁻¹] = s × pixel_size[µm/px] × 60 / frame_interval[s]
```

**Worked example** — slope 2 px/frame, 0.107 µm/px, 2 s/frame:

```
2 × 0.107        = 0.214 µm/frame
0.214 / 2        = 0.107 µm·s⁻¹
0.107 × 60       = 6.42 µm·min⁻¹
```

The artifact stores the frame index in the loaded movie for every image row
and maps it to the frame index in the original movie. It also stores the
source coordinate for every distance column. This matters when loading uses a
slice or stride, when kymograph sampling skips loaded frames, or when the ROI
step differs from one source pixel. A slope measured from another program may
use time on the horizontal axis; in that layout the line-tool slope is the
reciprocal of the quantity in the equation above.

Motion by one distance column between adjacent sampled frames corresponds to
`step_px × pixel_size × 60 / frame_interval` in µm/min. This is a sampling
increment, not a general detection floor: a fit over several frames can resolve
a smaller average slope, and its uncertainty depends on image contrast, ROI
width, interpolation, and endpoint placement. With distance horizontal and
time vertical, a stationary end produces a vertical trace. A reviewer assigns
pause using a stated displacement or rate criterion, which the review record
stores with that segment.

### 4.1 What the marker supports

| Observation | Supported interpretation |
|---|---|
| Continuously labelled lattice with one resolvable filament | Reviewer-labelled growth, pause, shrink, or unclassified segments and their rates; transition events and frequencies require a later reviewed analysis |
| Labelled end that remains visible in both directions | Movement of that end; phase labels depend on what the marker does during pause and shrinkage |
| EB or other +TIP comet | Growth segments and growth rate only |

An EB comet can disappear during pause or shrinkage, but also after missed
detection, focal-plane motion, bleaching, or leaving the ROI. A comet
kymograph measures visible growth segments; it does not identify shrinkage,
rescue, or catastrophe.

### 4.2 The mtrack workflow

The Python sampler supports three ROI sources:

- a reviewer-supplied line or polyline;
- a proposed axis derived from selected point tracks; and
- ridge-based automatic proposals.

New line, track, and ridge ROIs begin proposed. A person's named line mark
opens as accepted in the connector. A caller can also record a completed
reviewer decision with `line_review_status="accepted"` (`--line-review-status
accepted` in the CLI). The review state leaves the sampled intensities
and slope arithmetic unchanged.
The reviewer accepts or rejects each ROI
and confirms or changes its growth direction before adding a classified
segment.

`mtrack.kymograph.v1` stores the float32 sampled intensity, frame maps for the
loaded and original movie, source-pixel coordinates, ROI width and step,
interpolation and reduction methods, calibration provenance, and SHA-256
digests. The self-contained HTML artifact shows the source projection with each
ROI, the sampled intensity, both frame coordinates at the cursor, intensity,
and a table of reviewer-drawn segments. It makes no network request.

The browser calculates a preview from the selected endpoints. Its review JSON
stores the endpoint rows and columns, ROI decision, direction, phase label, and
the reviewer criterion required for a pause label.
Python verifies the source kymograph identity and recomputes the numbers from
the stored axes before writing reviewed measurements. This workflow does
not trace intensity streaks or assign phases automatically.

Each axis follows its own calibration provenance:

| Spatial axis | Temporal axis | Distance | Time | Segment rate |
|---|---|---|---|---|
| known | known | µm | s | µm/min |
| known | unknown | µm | frame | µm/frame |
| unknown | known | px | s | px/min |
| unknown | unknown | px | frame | px/frame |

The rate calculation uses the row's frame index in the loaded movie and the
interval between loaded frames. The separate source-file map preserves which
acquisition frames supplied those rows.

### 4.3 Sources of error

The ROI must continue to follow the same filament. Bending, buckling, breakage,
pivoting, or whole-filament translocation mixes polymer motion with end
dynamics. Dense fields, bundles, and crossings can put more than one filament
in the sampled strip. Manual ROI selection also favors long, straight, bright,
well-separated filaments unless the experiment defines and reports a sampling
rule. In-vitro TIRF commonly satisfies these conditions; dense interphase
arrays and spindles often do not.

Related tools include KymographClear / KymographDirect, which use
Fourier-filter colour coding and a quantitative extractor (Mangeol, Prevo &
Peterman, [10.1091/mbc.E15-06-0404](https://doi.org/10.1091/mbc.E15-06-0404),
PMID 27099372), and KymoButler, a deep-learning tracing method compared with
expert manual analysis (Jakobs, Dimitracopoulos & Franze,
[10.7554/eLife.42288](https://doi.org/10.7554/eLife.42288), PMID 31405451).

---

## 5. Validation / QC conventions

### 5.1 Track-level QC — current output

QC eligibility is a derived reporting decision, not a rewrite of the measured
trajectory. `qc.assess` preserves raw per-track path speeds, their standard
deviations, summary values, points and segments. It records a separate
`qc.path_speed_report` with raw and reportable medians, population scope, and
eligible/excluded/unavailable counts. Only the combination of high path
inflation and low straightness excludes a finite path speed from that
reportable median. A speed outside the assay's expected range is a reason to
inspect the supporting frames; it does not by itself establish tracking error
or remove the observation.

Reassessing the same measured result under different QC thresholds therefore
does not require reconstructing lost measurements. Applying the same final
thresholds produces the same reporting decision regardless of earlier QC
passes. Curation keeps its non-rejected scientific population separate from
the rejected observations it retains.

| Metric | Detects | Red flag |
|---|---|---|
| Track length (real detections) distribution | fragmentation | mode at the minimum-length cutoff ⇒ linking failing, not biology |
| Fraction of tracks < N real detections | discard rate (state N: 3 plusTipTracker, 4 Matov) | high ⇒ detection/linking under-performing |
| Aggregate mean comet SNR | low-contrast detections | mean < 3 |
| Within-frame nearest-neighbour spacing and in-gate competitor fraction, pooled and by frame | identity ambiguity before motion history is considered | many detections have another same-frame candidate inside the linking gate |
| Step quantiles and `d_link` ratios | linking-distance adequacy | gate > 2× p95 step, >3× the physical anchor, or geometry consistent with over-merging |
| Reversal / suspect-merge fractions | spurious links | >90° reversal at an outlier step |
| Fraction of plotted positions that are gap fills | how much of the visible trajectory was inferred | high ⇒ the displayed path is substantially interpolation rather than detection |
| Track termination reason breakdown | uncertainty in `f_cat` | large `interior_cause_unknown` bucket |
| Border termination count | censoring bookkeeping | compare estimates with and without border endings |

The emitted termination categories are `movie_end`, `border`, and
`interior_cause_unknown`. Forward/backward gap **counts** are recorded in
`summary.dynamics.catastrophe`; they are not termination categories.

Interpolated gap coordinates remain in `Result.points` so trajectories can be
drawn continuously, but they add no observational evidence. The minimum-track
filter counts real detections only, and dynamic segmentation drops gap-filled
points by default. Suspect-merge geometry likewise drops gap rows before
measuring steps: otherwise linear interpolation divides one large link jump into
several small display steps and can hide an outlier reversal. Even when a caller explicitly fits through gaps,
`min_track_frames` still counts only real detections.

A result does **not** emit detections-per-frame or SNR-per-frame series,
per-gap length distributions or longest gap, an angular-deviation
distribution, or the fraction of tracks touching a boundary. Those QC
requirements are not implemented.

### 5.2 Linking-distance sensitivity

**Run at 0.75×, 1× and 1.5× `d_link` and report how much each output moves.** Growth speed should be
stable; `f_cat`, `f_res` and % pause typically are not. If `f_cat` varies by more than the effect
size being claimed, the result is a tracking artifact. Reviewers ask for this analysis.

`mtrack check` runs it for the growth rate: the same movie at 0.75, 1 and 1.5
times the linking distance (adding 0.9 and 1.1 when only the 1× run gives a
rate), with detection run once and shared, and the spread
of the growth-rate medians over the runs whose rate no check withholds, stated
against the 1× run. `mtrack.result.v1` has no field for its output; `mtrack
check --json` writes it as `mtrack.check.v1` (`docs/CONTRACT.md` §9). Beside a
movie's spread the check prints the spread it gives on the simulated presets
whose 1× rate is usable, 0.7% to 2.2% (`mtrack.check.SIMULATED_SPREAD_PERCENT`).
It gives only each run's event-rate status, so `f_cat`, `f_res` and % pause
still need the three configurations run separately and compared.

### 5.3 Synthetic ground truth

Applegate *et al.* give a complete citable recipe — implement as the regression suite:

- Radial array from a central MTOC, Gillespie kinetic Monte Carlo
- **Gamma-distributed** speeds and durations: growth 20 ± 2 µm·min⁻¹, shrink 30 ± 3, growth time
  20 ± 4 s, shrink time 10 ± 4 s
- Image 512², **0.1 µm/px**, **1 Hz**, 100 frames, density 0.1 MT·µm⁻¹
- Comets: 2D Gaussians, short-axis σ = 1.5 px, eccentricity 1–5, long axis along growth;
  **shrinking MTs carry no comet**
- Additive Gaussian noise spanning **SNR 2–10**; density sweep 10⁻³ to 1 MT·µm⁻¹

The `mtrack.synth` regression suite is **not** a literal implementation
of that recipe: the shipped presets are 160²/256², use the documented
Poisson-then-read-noise camera chain, and draw episode speeds from normal rather
than gamma distributions. The list above is a literature reference target.

Literature-derived target: **< 4% false positives and < 4% false negatives** for
detection. It is not an automated acceptance gate, and the six-preset
benchmark does not meet it in every regime.

Synthetic data is the only way to measure how far the **inferred** parameters (`f_cat`, `f_res`,
% pause) deviate from truth, because in real comet data the truth is unobservable by construction.

### 5.4 Reporting N, and pseudoreplication

**The most common statistical error in this field is treating each comet as an independent n.**

Comets within one cell are **not independent** — they share tubulin concentration, MAP expression,
cell-cycle stage, drug uptake, temperature history and transfection level. Cells within a dish share
the dish. Treating 400 comets from 3 cells as n = 400 inflates effective sample size by two orders
of magnitude and produces meaningless p-values. Comet tracking makes this **worse**, precisely
because it generates thousands of measurements per cell.

**Report N at three levels, always:**

> Growth speed 18.4 ± 6.2 µm·min⁻¹ (mean ± SD); n = 3 independent experiments, 12–15 cells per
> experiment, 8,412 growth tracks total.

**Statistics go on experiment-level means** (n = 3), or a hierarchical / mixed-effects model with
cell and experiment as random effects. Lord, Velle, Mullins & Fritz-Laylin: *"P values and error
bars help readers infer whether a reported difference would likely recur, with the sample size n
used for statistical tests representing biological replicates, independent measurements of the
population from separate experiments."*
([10.1083/jcb.202001064](https://doi.org/10.1083/jcb.202001064), PMID 32346721)

**What `mtrack table` and `mt_track_many` compute when they compare groups.**
Each group's figure is the mean of its movies' growth medians; the pooled
segments are description (median, IQR, the column CSV), never the n. Each
group is set against the first group, and the comparison states its unit:

- **Experiments known** (`--replicate`, `--experiments CSV` with the columns
  movie and experiment, `mt_track_many` `experiments`, or a date such as
  `220412` or `20220412` read from every file name, both read as 2022-04-12).
  An experiment is an independent culture or animal. A file-name date is only
  the imaging day: one culture imaged on three days gave p = 0.000128 from
  dates and no p-value once its one culture was named.
  Names that differ only in spaces or case are one experiment ("culture A",
  "culture A ", "Culture A"), in mtrack table and in mt_track_many. A name in
  the CSV that matches more than one movie, such as two files called
  control.tif, is refused, and so is a CSV that leaves a movie out.
  Each experiment contributes the mean of its movie medians. When two or more
  experiments hold both groups (control and drug imaged on each day), the
  interval is a paired Student t on their per-experiment differences,
  df = k − 1, and experiments holding one group are named and left out. When
  the groups share no experiment and each has two or more, it is a Welch t on
  the experiment means. A p-value is given only when each group has 3 or more
  experiments; with 2, the interval stays and the line says "too few for a
  test". The line names the source: "Experiments taken from the dates in the
  file names." or "Experiments as given, one per movie."
- **One experiment for both groups, experiments unknown, or too few** (one
  shared experiment also counts as too few). The
  difference of means of movie medians gets a Welch t interval over movies,
  labelled as such, with no p-value, and one sentence says what it supports:
  "3 movies per group from one imaging date (220412): an estimate for these
  movies, not yet a replicated result." When each group comes from a different
  single date, day and condition are confounded and the sentence says so.

With three or more groups, each is tested against the first and the p-values
are not adjusted for the number of comparisons, so each prints as
`unadjusted p = 0.012` where two groups print `p = 0.012`.

Why these statistics at small n. With three movies per group, a bootstrap over
movies has ten distinct resamples per group and its percentile interval is
too narrow; a t interval is the standard small-sample choice and covered the
true difference in 96% of 4000 simulated 3 + 3 comparisons.
Welch does not assume equal variances, which movie medians from two conditions
need not share. The percentage is the difference over the reference mean; it
carries no interval, because that mean is uncertain too. Medians per movie resist the right-skewed segment
distribution; the mean of those medians keeps every movie's weight equal,
whatever its segment count. A mixed model with cell and experiment as random
effects is the fuller answer and is not implemented; for a balanced design
its test of condition equals the experiment-mean analysis above.

**Acquisition differences.** The growth median reads low by about 0.89% per
px of per-frame step (speed × frame interval ÷ pixel size; SE 0.09, measured
from 2.0 to 9.3 px on simulated movies). Groups imaged at different frame intervals or
pixel sizes therefore differ before any biology: one true 15 µm/min read 15.27
at 2 s and 14.09 at 4 s frames. A comparison names any frame interval, pixel
size, z reduction, marker mode, detector or minimum track length that differs
between or within its groups. For frame interval and pixel size it gives the
expected artefact (slope × step difference, at the two groups' mean speed,
weighted as the estimate weighs movies or experiments) and the fit's 95% limit
on it (slope + 2 SE). That limit bounds the average bias only; movie-to-movie
scatter is already in the difference's interval. A difference whose interval
reaches into the limit is "not shown to be biology"; one whose interval
includes zero leaves the difference undetermined: not shown to differ, and not
shown to be the same. A detection threshold or linking distance
the user set differently per group is named too. Outside 2–9 px per frame, and
for settings other than frame interval and pixel size, the size is unknown and
the comparison says the groups were measured differently.

Not implemented: per-cell identifiers inside one movie, and a
SuperPlot-style figure that colours movies by experiment.
`mtrack.validate.score()` withholds its K-S p-value
(`withheld_samples_not_independent`), because segments from one microtubule
are not independent.

**Domain-specific traps:**

- **Never average per-track catastrophe frequencies.** Short tracks give absurd per-track rates.
  Pool: `Σ N_cat / Σ T_growth`, with bootstrap CIs over cells.
- Growth-speed distributions are **right-skewed and heavy-tailed** (Applegate's own simulation uses
  gamma). Report median and IQR alongside mean ± SD.
- **Do not K-S test pooled per-track data** — the n is pseudoreplicated and K-S will reject
  everything.
- Wittmann, worth surfacing to users: *"the number of observed catastrophes or rescues tends to be
  low, and care should be taken in interpreting differences in transition frequencies in different
  conditions."*

### 5.5 Detection-threshold sensitivity — the bound behind `detection_count_threshold_dependent`

Every quantity this package reports is computed from a set of detections, so the
detection count is upstream of all of them: growth rate, comet disappearance
rate, track counts, densities. `mtrack.track` calls
`mtrack.detect.suggest_params` whenever any detection parameter is left as
`None` and takes its `threshold_snr` when the caller supplied none, which is the
documented default path — `mtrack.track(path)` reaches it — so on most runs that
count was set by a number no human looked at.

#### How the automatic threshold is chosen

**What it controls.** The number of detections that noise alone produces:
about one per frame or fewer if the noise were white. The threshold is the
simulated-noise floor, `T_floor = round(max(3, 1.15 × T_null), 1)`. `T_null`
is the height, in units of the response's robust (MAD) sigma `s`, of the
highest local maximum in a frame of white Gaussian noise of this movie's size
after the same detector, the median of two simulated frames
(`null_peak_level`). At `T_null` a white-noise frame therefore holds about one
peak; the factor 1.15 is a margin, not a derived bound. `detect_spots` cuts
each frame at `T·s` of that frame, the same unit. Nothing else moves it.

**What is estimated.** The movie's spot size and raw noise (MAD over sampled
frames). The floor depends on the frame size, the detector and the fitted spot
size, which sets the detector's scale. It does not depend on the noise
amplitude, because it is in units of `s`. The spot size is fitted on the
analysed frames, so they can move the floor: tracked at defaults, frames 0–29
and 30–59 of the movie `mtrack synth --preset realistic_tirf` writes fit sigma
1.286 and 1.404 px and give floors of 4.8 and 4.9.

**What is assumed.** The background, after the detector's band-pass, behaves
like filtered white Gaussian noise whose scale the MAD measures: few enough
bright objects that the median is background, no structure at the filter
scale, and a raw noise wide enough not to tie. When over half the sampled raw
pixels share one value (raw MAD zero: coarse quantization, clipping), the
model does not hold, `knee_found` is false and the note says the floor bounds
nothing; rounding noise of SD 0.2 to integers gives about 900 noise detections
per frame at the floor.

**Checked.** On white noise from 16 to 1024 px square, DoG and steerable, the
floor gave fewer than one detection per frame. In the empty background of four
neuron movies (23 to 40% of the field, more than 12 px from the cell) it gave
0 to 0.5 per frame, 0 to about 1.5 scaled to the field (docs/VALIDATION.md
§5.9, `scripts/threshold_rule_validation.py background`).

**Where it fails, and in which direction.**
- Shot noise is larger on bright structures than in the background that sets
  `s`, so bright cytoplasm keeps noise-only marks. Measured on five real
  movies (docs/VALIDATION.md §5.11): in the bright half of the cell, 15-46% of
  marks are noise by the negated-image null and at most 28-65% by the
  time-shuffle bound; after nocodazole, where the comets are gone, 91% and at
  most 87%. In the background, under 9%. A local noise floor or a
  camera-noise transform would remove over 90% of those noise marks, but
  recall of injected comets at the real median amplitude would fall 4-39
  points in the dim or bright cytoplasm of each movie that has comets. So the
  floor is global, and each run measures the cost
  (`mtrack.detect.mark_noise_by_brightness`). For the marks in each
  brightness stratum, `p` is the share with a mark within the linking
  distance in the next frame and `p0` the same share against the frame half
  the movie away. A mark that is independent from frame to frame (camera
  noise) persists only by chance, so at most `1 - (p - p0)/(1 - p0)` of the
  marks are such noise. It bounds nothing else: an object present all movie
  counts as noise, one that stays put for part of it (a vesicle, a slow
  punctum) counts as a comet. It is loose where marks are dense (`p0` near
  1). The comet density row of `mtrack biology` carries it for the bright
  stratum as a caveat ("up to N% of marks in bright regions are noise") when
  it is 10% or more on 50 or more marks; the growth line does not, since
  tracks of five or more frames carry the rate. With drift correction on it is
  not measured. Strata: the temporal median of the loaded movie, smoothed 5 px;
  Otsu's threshold separates background from cell (padding carries no
  weight), and the cell splits at its median brightness.
- Background structure at the filter scale (textured cytoplasm, out-of-focus
  comets) inflates `s`, so every threshold in units of `s` overstates the noise
  and cuts comets: with `background_texture=0.5` recall was 0.14 to 0.16 at the
  floor.
- Static non-comet objects (vesicles, aggregates, static puncta) are signal,
  not noise, and the floor keeps them. With 300 static puncta added to a
  simulated movie (`realistic_tirf`, 60 frames, SNR 6, 40 microtubules, seeds
  1 and 2; `scripts/threshold_rule_validation.py synth`), precision against the
  comets is 0.10, and the median growth rate reads 48% and 62% low, from 2 and
  9 growth segments; mtrack withholds both rates for too few tracks. On
  CIL:40366 the floor keeps 470 detections per frame, many on faint texture a
  person would not call comets.
- A bright object that stays put or creeps is tracked like a comet. In the
  twelve demo neurons such tracks add at most 3 of a movie's 388 to 1,224
  growth segments, so no printed rate moves (control neuron: one, at
  1.5 µm/min). Dropping them by rule also drops real comets (tested on 13,024
  tracks), so mtrack keeps them.
- Very low photon counts (well under one photon per pixel) are skewed, and
  the MAD can tie; the floor's white-noise model does not hold there.
- The floor is simulated for the detector `suggest_params` measures: its own
  spot size, and for `steerable` an elongation of 3 and 12 orientations.
  `mtrack.track` passes only the method, so a run with its own `sigma_px`,
  `elongation` or `n_orientations` is cut at a floor for other settings: on
  white noise, steerable with elongation 10 and 48 orientations gave 9.3 noise
  detections per frame.

**Why the count curve and a background proxy do not choose.** A count-curve
knee (`plateau_index`: the first run of three rungs whose log-slope stays near
zero) ties in the sparse tail. There the median count over the sampled frames is
a small integer, neighbouring rungs tie, the slope is exactly zero, and the tie
reads as a plateau at a threshold that keeps a few detections per frame where
dozens of comets are visible. Real comet brightness is a continuum that runs into
the noise, so the count curve has no shelf to find. A static-background proxy
(climb the threshold until at most 2% of detections sit in 3 px bins occupied in
more than a quarter of frames) fails the other way: comets that follow the same
neurite or leave the same aster occupy the same bins in many frames, so it climbs
far above the floor.

**Why not a measured noise null.** Two fail. Local maxima of the
inverted response, the usual decoy for a zero-mean filter, line both flanks of
every bright neurite (DoG side lobes) and gave 10 to 26 on neuron movies whose
background is empty at 5.2. Peaks of the frame difference `(b − a)/√2`, counted
outside zones around detections, under-read the single-frame noise peaks of the
neuron movies' empty background 3- to 15-fold at thresholds 3 to 4; with zones
chosen from the same frames, noise that is higher where the detections are is
excluded with them (an 8× brighter region: 73.5 true noise peaks per frame read
as 0.4), and a difference cancels the skew of low-count shot noise. A null
that reads low would set the threshold too low, so neither is used.

**What the user is told.** `threshold_source` is `null_floor`; the note says the
count curve was not used and what the floor bounds. `plausible_range` is
`[T_floor, round(1.5 × T_floor, 1)]`: the floor and a margin above it, the upper
end rounded to one decimal, so a floor of 4.9 gives `[4.9, 7.4]`. It is not an
interval for the right threshold, and a movie whose comets lie above it needs a
higher value set from an overlay. `knee_found` is true when the floor was
measured from the movie's noise and false when the noise is not measurable or
`suggest_params` is called with `use_knee=False`, so readers that treat it as
"a data-driven threshold" keep that meaning; `threshold_knee` is null. The
threshold is the same for either value of `use_knee`; the argument changes
`knee_found` and the wording of the note. The count-slope check below runs at the
chosen threshold.

**The floor can keep background.** Structure at the filter scale is signal to the
detector, and the floor does not remove it. On the real EB1-GFP movie of
`docs/REAL_DATA_RESULTS.md` §4 the floor is 5.3 and the plausible range
[5.3, 7.9]; `detect_spots` returns **470.0 detections per frame** in a field where
30 to 40 comets are plainly visible in a 200×200 px crop, many of them on
background texture. Counts near the visible ones come at thresholds of 10 to 15,
above the range. The count-sensitivity check, overlay inspection and the
candidate-exhaustion guard stay necessary: a floor from noise says how many noise
peaks to expect, not that the remaining detections are comets.

**The criterion is that the answer must not depend on the operating point.** If a
small move in the threshold changes the detection count a lot, the count is a
property of the threshold rather than of the movie. That is measurable from data
`suggest_params` already computes: the local log-log slope
`|d log N / d log T|` at the chosen threshold, taken between rungs a factor 1.5
below and above it. Log-log because it is the only scale-free form — a factor
1.5 in threshold multiplies the count by `1.5^slope` regardless of whether the
field holds 8 comets or 800 — so one bound transfers between movies and between
detectors whose response scales are not comparable. A plateau has a slope near
zero.

An explicitly low threshold is permitted because it can be a deliberate
sensitivity experiment, but it is not allowed to exhaust memory silently. With
no `max_detections_per_frame`, a frame producing more than 25,000 local-maximum
candidates fails before per-candidate refinement patches are allocated. A caller
who genuinely intends to process such a dense field must pass an explicit cap;
the strongest N are then retained and that choice remains in the recorded
detection parameters.

**The bound is `2.5`, chosen from measurement.** Slope on each `mtrack.synth`
preset through `mtrack.track` at defaults, beside that preset's recall from the
product benchmark in `docs/VALIDATION.md` §5.3. That benchmark scores the points
on the result's tracks, gap-filled points included, so its recall is the
tracker's, not the detector's: on `realistic_tirf` the track points score 0.918
and the raw detections 0.962.

| preset | log-log slope | track-point recall |
|---|---|---|
| `crowded` | 0.59 | 0.906 |
| `drifting` | 1.43 | 0.963 |
| `realistic_tirf` | 1.64 (1.64–1.75 over seeds 11–15) | 0.918 |
| `easy` | 1.81 | 0.911 |
| `bleaching` | 3.58 | 0.569 |
| `low_snr` | 4.42 | 0.565 |

The slope is computed from the
suggestion's own sampled ladder — the median local-maximum count over the sampled
frames of the filtered response — so its absolute counts are not the same
quantity as a full-movie `detect_spots` count; the ratio between rungs, which is
what the slope tests, is.

2.5 is just below the geometric midpoint, 2.55, of the highest working preset
(`easy`, 1.81) and the lowest failing one (3.58): 1.4× clear of each.
`bleaching` and `low_snr` fall within the failure range, and those are the two
presets whose track-point recall falls to 0.56–0.57 while the other four remain at
0.91–0.96. The slope ranks the presets by measured recall, so the flag firing on
them is a true positive:
at SNR 2.5, and after a 45-frame bleach, the detection count really is decided by
the threshold.

**Limits of this calibration.** The bound rests on six synthetic presets, two of
which fail. No real movie here has ground truth, so no real-movie slope is
calibrated against recall.

Dense static clutter flattens the slope, so the flag stays off on a movie whose
detections are mostly not comets: the clutter keeps the count high at high
thresholds. On `realistic_tirf` (60 frames, SNR 6, 40 microtubules, seed 1) the
automatic threshold is 4.9 with 300, 600 or 1,500 static puncta added. The
detections' precision against the comets is 0.099, 0.062 and 0.023, and the
slope 0.628, 0.736 and 0.846; with 1,500 puncta recall also falls to 0.56. The
flag fires in none of the three.

**The automatic threshold on structured background.** On CIL:40366 EB1 the
automatic DoG threshold is 5.3 on all 93 frames, on the first 60 and on the last
60, and 5.2 on the first 30, where the fitted spot size is 1.353 px against
1.305 px on all frames. At 5.3 the count is
470.0 detections per frame and the slope is 1.20, from about 882 detections per
frame at 3.5 to about 333 at 7.9, so `detection_count_threshold_dependent` does
not fire. A full run (0.133 µm/px, 2 s per frame) withholds the growth rate and
the event rates (`linking_too_permissive`).

The only visible count whose crop position is recorded agrees with a higher
explicit threshold. In the 180×180 px crop of `research/DETECTION_CONSISTENCY.md`,
threshold 10 finds 30, 29 and 25 detections in frames 0, 30 and 59, against
unblinded visual estimates of 25–35, 25–35 and 25–32; threshold 27.5 finds none.
That is face validity on one crop, not accuracy: no real movie here has ground
truth, so no threshold on it is known to be correct.

The flag level is `warn`. In `mtrack.qc`, that level means "this changes the
values, not just the error bars", and the verdict includes it when determining
whether a run passed.

**This diagnostic flags threshold sensitivity.** It leaves the detector default
and the suggested threshold unchanged, because one movie does not justify a new
default, and reports the sensitivity.
`qc.detection_count_log_slope` carries the number and the flag names both counts;
the remedy is a threshold sweep checked against an overlay, which is the user's
judgement to make.

### 5.6 Detections from another tool

`mtrack.track(detections=...)` links a supplied table through the standard pipeline. Fed a
built-in run's own detections, it reproduces that run's tracks, statistics, segments and summary
exactly on `easy` and `realistic_tirf`, through a DataFrame or a CSV file, and with steerable tip
columns (`python/tests/test_analysis_inputs.py`). Only the detection provenance and the result
identity differ.

Nothing in such a result vouches for detection recall or precision. The threshold-sensitivity
check of §5.5 needs the detector's own count-versus-threshold sweep and cannot run on a table.
`low_snr` runs only on a supplied `snr` column, which is comparable only if it follows mtrack's
definition, peak over local background noise; a model probability is not an SNR. Every such
result carries `detection_quality_unassessed` (warn). Validate the detector on synthetic ground
truth or count comets in the overlay before quoting a count, rate or frequency.

### 5.7 What a growth-rate status lets you rely on

| Status | What it means |
|---|---|
| usable | The median is printed with its expected error, and every setting the call varied kept it inside that error. |
| usable with caveats | Printed with the same error, but a varied setting moved it further, no other setting could be measured, or the input is one the simulation does not cover (Z projection, region, curation, another tool's detections). |
| withheld | No linking distance the call tested passed the linking checks, or calibration, drift or undirected tracks block it; the line gives the reason and the fix. |
| not measured | No growth segment exists. |

**Expected error.** ±N% is the error seen on simulated movies with comets this fast; it assumes
correct calibration and near-straight paths (`mtrack.trust.EXPECTED_ERROR_MEANING`). Outside those
assumptions it does not hold: comets on curves of 2 µm radius read 8-11.5% low at "usable ±4%", and a
frame interval wrong by 2x read 91% high at "usable ±7%".

*Curved paths.* The printed ±N% assumes near-straight paths. The rate is fitted along one straight
axis per track, so a comet on a curve reads low, and the line still prints its ±N%: at the control
neuron's settings, 1.2% low on curves of 8 µm radius, 3.3% on 4 µm, 8.0% on 2 µm and 13.9% on 1 µm
(VALIDATION.md, "Curved paths"). mtrack has no check for this.

`mtrack.trust.GROWTH_EXPECTED_ERROR_PERCENT`: ±4% when the median comet moves up
to 3 px per frame, ±7% from 3 to 6 px, ±12% from 6 to 9.2 px, inside the calibrated range of 1.5 to 9.2 px
per frame (`GROWTH_CALIBRATED_STEP_PX`); outside it no figure is printed and the rate is usable with
caveats. Truth is the movie's own true growth-episode median, all episodes. Each figure is the
smallest whole percent at or above the 97.5th percentile of |median − truth| / truth over the runs
that printed a rate on the development seeds; the validation seeds, never used to choose it, then
show what share of usable runs it holds: 128 of 132 (97.0%; one-sided 95% lower bound 93.2%). Both splits ran the full pipeline (noise-floor threshold,
5-detection segments, net-displacement orientation) on 13 conditions, three built from the demo
movies: a taxol-speed neuron field, a neuron-like dense field and a HeLa-like plane. `scripts/trust_calibration.py` makes the table in
VALIDATION §5.10. The median reads about 1% low up to 3 px per frame and 5-6% low beyond 6 px (the
chord shortfall above), so the larger figures are mostly that offset. The error is not established
for Z projections, regions, curated tracks or another tool's detections, and the line says so
instead of printing a figure.

**When a rate is withheld.** Only when the tool has evidence its number can be wrong by more than
the largest stated error in that regime: a linking distance no tested setting could make pass
(crowding measured within the motion linker's own prediction miss, merged tracks, a gate that
truncates growth), undirected tracks, drift, or unknown calibration. A rate whose step lies outside
the calibrated range is printed as usable with caveats and no figure. Every other rate is printed
with its error.

The HeLa lattice-light-sheet planes (15, 25, 32) are withheld for crowding, and the simulations say
why rather than only the bound. Their comets miss the motion linker's own prediction by more than in
any calibration movie: the 95th-percentile miss R is 5.2-5.9 px, against 2.7-3.5 px on simulated
HeLa-like planes of the same pixel size, frame interval, field and up to 166 detections per frame.
With 2R above the linking distance, the crowding radius is the whole gate, and 30-45% of
detections have a same-frame neighbour inside it (bound 29.3%). Simulated planes pushed to R of
4.2-5.9 px (curved, SNR 3) reached at most 28% and read 3-8% low, one beyond its ±7%. No simulated
movie matched the real planes on both counts, so no stated error covers them (VALIDATION §5.10). A
faster frame interval, or a thinner region with fewer comets per frame, would bring them inside.

**Sensitivity, in the same call** (`mtrack.check.settle_track`). The median is recomputed without
the tracks `noise_dominated_tracking` names, without the growth fits that hold an unresolved
direction change (a small share can still move a bimodal median far), at 0.8× and 1.25× the
linking distance (0.9× and 1.1×
when neither gives a rate), and, when `detection_count_threshold_dependent` fires, after
re-detecting at the two thresholds `mtrack check` uses. A re-run counts only when its own status
prints a rate; a dependence no re-run could measure is a caveat, not a zero. Those flags, the
unresolved-reversal reason and the gate-width trigger of `linking_too_permissive` lower the status
only when their measured shift exceeds the expected error; otherwise the flags are routine notes.

**The linking search.** When the distance is automatic and the growth rate is withheld for
`linking_too_permissive` or `linking_gate_truncates_growth`, the call re-links (detections
reused) at the distance the trust rule advises, up to six distances, and stops at the first that
passes and prints a rate, when the advice ends, or when it moves the distance by under 3%. It
never reads the growth value; a distance that passes the checks but prints no rate keeps the last
linking verdict. A narrowed result keeps the automatic distance's median in its range, because narrowing can
drop fast comets. A distance the user sets is kept. `mtrack check` runs at fixed distances and does
not search.

**Crowding.** For the motion linker the crowding trigger counts same-frame neighbours within
min(gate, 2R), R the 95th-percentile miss from the position the linker itself predicts (its
velocity update replayed on the tracks): a neighbour farther
than 2R from the target is farther from the prediction than the target in about 95% of steps. On
24 simulated movies (`realistic_tirf` with 20, 60 and 100 microtubules and at 25 µm/min) the
gate-radius measure fired on 17, two of them within 1% of truth, with errors (−12% to +1%) that
overlap those of the 7 it passed (−4% to +5%). The 2R radius fired on none: at 100 microtubules
identities do swap (55–96 per movie, track purity 0.82–0.88), yet the median stayed within 6% of
truth, and the linking re-runs and the calibration above judge the rate instead. A track's first link has no prediction and is not covered. On the demo neuron movies 2R
exceeds the gate, so there the check is the gate measure.

---

## 6. Output formats

> Authoritative schemas live in **`docs/CONTRACT.md`**. The exports are
> narrower than the scientific target described below.

`mtrack.io.write_csv()` emits `*_tracks.csv` with one row per whole
track, `*_points.csv` with one row per point, and `*_segments.csv` with one row
per detected phase when dynamics ran. The segments file uses
`kind ∈ {growth, pause, shrink}`; it does not carry the plusTipTracker phase
taxonomy, `is_inferred`, censoring fields, `cell_id`, or `experiment_id`.
Physical units are explicit in the relevant column names.
When an axis is uncalibrated, every CSV cell requiring that axis is blank,
never zero and never converted through the fallback. The fixed CSV schema has
no provenance columns, so the result JSON/QC must travel beside it.

Applegate's own track-profile schema, for reference: *"compound track index, track type (e.g.
growth, fgap), starting frame, ending frame, average speed (μm·min), lifetime (frames), and total
displacement (pixels)."*

mtrack writes no CSV metadata sidecar. The complete JSON result carries
pixel size, frame interval, software version and pipeline parameters, but not
exposure, NA, magnification, wavelength, camera, temperature, marker or the
other acquisition fields listed here. A standalone CSV export therefore does
not meet this reproducibility requirement. A blank physical cell means
“unavailable,” not zero.

**TrackMate-compatible CSV** — the exporter writes the spot columns
`LABEL, ID, TRACK_ID, QUALITY, POSITION_X, POSITION_Y, POSITION_Z, POSITION_T,
FRAME, RADIUS, MEAN_INTENSITY_CH1`. It does not emit the TrackMate track-feature
columns `TRACK_MEAN_SPEED`, `TRACK_DISPLACEMENT`, `TOTAL_DISTANCE_TRAVELED`,
`CONFINEMENT_RATIO`, `NUMBER_GAPS`, or `LONGEST_GAP`.
Interpolated gap-closing coordinates are omitted: a TrackMate spot row denotes
an observation, while a gap point has no detection behind it. Manually placed
observations (`det_id=-1, gap=false`) are retained.
Because TrackMate requires physical positions and time but has no field for
unknown units, this export is refused unless both calibration axes are known.
(Tinevez *et al.* [10.1016/j.ymeth.2016.09.016](https://doi.org/10.1016/j.ymeth.2016.09.016);
Ershov *et al.* [10.1038/s41592-022-01507-1](https://doi.org/10.1038/s41592-022-01507-1))

**Cell Tracking Challenge `res_track.txt`** — space-separated `L B E P`, no header: unique track
label; **zero-based** begin frame; **zero-based** end frame; parent label (**0 = no parent**).
Caveat for this domain: the format is mask-based and lineage-oriented for dividing cells. `P` has no
natural meaning for comets and should be **0 throughout** — repurposing it for compound-track
parentage is a **non-standard extension** and CTC tools will score it as a division.
(Ulman *et al.* [10.1038/nmeth.4473](https://doi.org/10.1038/nmeth.4473))

**napari Tracks layer** — `[track_id, t, (z), y, x]`. **(y, x), not (x, y)** — NumPy axis order; the
most common integration bug. Use `properties` to colour by `phase_type`, and `graph`
(`{int: list[int]}`) for compound-track structure — a better fit than CTC's `P` because it is an
association graph, not a division lineage.

---

## Appendix A — formula reference

```
# Unit conversions
1 µm·min⁻¹           = 16.67 nm·s⁻¹
1 µm of 13-pf MT     = 1625 tubulin dimers        (13 pf ÷ 8 nm)
1 dimer·s⁻¹ (13 pf)  = 3.69e-2 µm·min⁻¹

# Transitions
f_cat,time    = N_cat / T_growth                  [min⁻¹]
f_cat,length  = N_cat / L_growth                  [µm⁻¹]
f_cat,time    = v_g × f_cat,length
f_res,time    = N_res / T_shrink                  [min⁻¹]

# Dynamicity
dynamicity    = Σ|Δlength| / T_total              [µm·min⁻¹]

# Gamma (multi-step catastrophe)
f(t; k, θ)    = t^(k−1) e^(−t/θ) / (θ^k Γ(k))
mean = kθ ;  var = kθ² ;  CV = 1/√k
k = 1 ⇒ exponential ;  k ≈ 3 typical

# Comet profile
I(x)          = A exp(−x/L) ⊛ PSF(x)
L_comet       ≈ v_g / k_m      (k_m ≈ 0.16 s⁻¹ in vitro; ~0.26 s⁻¹ implied in cells)

# Optics
Rayleigh      d = 0.61 λ / NA                     (222 nm @ 510 nm, NA 1.4)
Abbe          d = λ / (2 NA)                      (182 nm)
Airy FWHM     FWHM ≈ 0.51 λ / NA                  (186 nm)
Gaussian PSF  σ = FWHM / (2√(2 ln 2))
                = 0.2166 λ / NA                   (78.9 nm)   # derived, not cited
Nyquist       pixel_size ≈ d / 2.5                (~85–125 nm/px)

# Sampling-limit formulas
v_min         = err_px × pixel_size × 60 / Δt     [µm·min⁻¹]
f_cat,acq     = 60 / Δt[s]                        [min⁻¹]  (30 at Δt = 2 s)
f_cat,max     = 60 / (Δt[s] × min_phase_intervals) [min⁻¹] (15 at Δt = 2 s, 3-point phases)
d_link[px]    = v_max × Δt / (60 × pixel_size)

# Pause classification
threshold     = max(floor, 2 × SE_slope)
SE_slope      ≈ σ × √(12 / (N(N²−1))) / Δt

# Kymograph
v[µm·min⁻¹]   = slope[px/frame] × pixel_size[µm/px] × 60 / Δt[s]
```

The result records the acquisition ceiling `f_cat,acq` as
`summary.dynamics.f_cat_acquisition_ceiling_per_min`, the analysis ceiling
`f_cat,max` as `summary.dynamics.f_cat_max_observable_per_min` (with
`min_phase_intervals = min_segment_frames − 1`, recorded as
`summary.dynamics.min_phase_intervals`; in comet mode from the track minimum,
`summary.dynamics.min_track_intervals`, see §1.5), and `d_link` in the linking/QC
blocks. The frame-to-frame floor is also serialized as
`result.params["dynamics"]["frame_to_frame_floor_um_min"]`. The viewer does not
display either that floor or the catastrophe ceiling.

## Appendix B — references

| Citation | DOI |
|---|---|
| Walker *et al.* 1988, J Cell Biol 107:1437–48. PMID 3170635 | [10.1083/jcb.107.4.1437](https://doi.org/10.1083/jcb.107.4.1437) |
| O'Brien *et al.* 1990, Biochemistry 29:6648–56. PMID 2397205 | [10.1021/bi00480a014](https://doi.org/10.1021/bi00480a014) |
| Odde, Cassimeris & Buettner 1995, Biophys J 69:796–802. PMID 8519980 | [10.1016/S0006-3495(95)79953-2](https://doi.org/10.1016/S0006-3495(95)79953-2) |
| Shaw *et al.* 1997, J Cell Biol 139:985–94. PMID 9362516 | [10.1083/jcb.139.4.985](https://doi.org/10.1083/jcb.139.4.985) |
| Drummond & Cross 2000, Curr Biol 10:766–75. PMID 10898975 | [10.1016/s0960-9822(00)00570-4](https://doi.org/10.1016/s0960-9822(00)00570-4) |
| Rusan *et al.* 2001, Mol Biol Cell 12:971–80. PMID 11294900 | [10.1091/mbc.12.4.971](https://doi.org/10.1091/mbc.12.4.971) |
| Shaw, Kamyar & Ehrhardt 2003, Science 300:1715–18. PMID 12714675 | [10.1126/science.1083529](https://doi.org/10.1126/science.1083529) |
| Stepanova *et al.* 2003, J Neurosci 23:2655–64. PMID 12684451 | [10.1523/JNEUROSCI.23-07-02655.2003](https://doi.org/10.1523/JNEUROSCI.23-07-02655.2003) |
| Bieling *et al.* 2007, Nature 450:1100–5. PMID 18059460 | [10.1038/nature06386](https://doi.org/10.1038/nature06386) |
| Jaqaman *et al.* 2008 (u-track), Nat Methods 5:695–702. PMID 18641657 | [10.1038/nmeth.1237](https://doi.org/10.1038/nmeth.1237) |
| Komarova *et al.* 2009, J Cell Biol 184:691–706. PMID 19255245 | [10.1083/jcb.200807179](https://doi.org/10.1083/jcb.200807179) |
| Gierke, Kumar & Wittmann 2010, Methods Cell Biol 97:15–33. PMID 20719263 | [10.1016/S0091-679X(10)97002-7](https://doi.org/10.1016/S0091-679X(10)97002-7) |
| Matov *et al.* 2010, Nat Methods 7:761–8. PMID 20729842 | [10.1038/nmeth.1493](https://doi.org/10.1038/nmeth.1493) |
| Applegate *et al.* 2011 (plusTipTracker), J Struct Biol 176:168–84. PMID 21821130 | [10.1016/j.jsb.2011.07.009](https://doi.org/10.1016/j.jsb.2011.07.009) |
| Gardner *et al.* 2011, Cell 147:1092–103. PMID 22118464 | [10.1016/j.cell.2011.10.037](https://doi.org/10.1016/j.cell.2011.10.037) |
| Erent, Drummond & Cross 2012, PLoS One 7:e30738. PMID 22363481 | [10.1371/journal.pone.0030738](https://doi.org/10.1371/journal.pone.0030738) |
| Maurer *et al.* 2012, Cell 149:371–82. PMID 22500803 | [10.1016/j.cell.2012.02.049](https://doi.org/10.1016/j.cell.2012.02.049) |
| Seetapun *et al.* 2012, Curr Biol 22:1681–7. PMID 22902755 | [10.1016/j.cub.2012.06.068](https://doi.org/10.1016/j.cub.2012.06.068) |
| Gardner, Zanic & Howard 2013, Curr Opin Cell Biol 25:14–22. PMID 23092753 | [10.1016/j.ceb.2012.09.006](https://doi.org/10.1016/j.ceb.2012.09.006) |
| Coombes *et al.* 2013, Curr Biol 23:1342–8. PMID 23831290 | [10.1016/j.cub.2013.05.059](https://doi.org/10.1016/j.cub.2013.05.059) |
| Stout *et al.* 2014 (plusTip protocol), J Vis Exp 91:e52138. PMID 25225829 | [10.3791/52138](https://doi.org/10.3791/52138) |
| Duellberg *et al.* 2016, eLife 5:e13470. PMID 27050486 | [10.7554/eLife.13470](https://doi.org/10.7554/eLife.13470) |
| Mangeol, Prevo & Peterman 2016, Mol Biol Cell 27:1948–57. PMID 27099372 | [10.1091/mbc.E15-06-0404](https://doi.org/10.1091/mbc.E15-06-0404) |
| Tinevez *et al.* 2017 (TrackMate), Methods 115:80–90. PMID 27713081 | [10.1016/j.ymeth.2016.09.016](https://doi.org/10.1016/j.ymeth.2016.09.016) |
| Rickman *et al.* 2017, PNAS 114:3427–32. PMID 28280102 | [10.1073/pnas.1620274114](https://doi.org/10.1073/pnas.1620274114) |
| Fees, Estrem & Moore 2017, J Vis Exp 122. PMID 28448000 | [10.3791/55610](https://doi.org/10.3791/55610) |
| Ulman *et al.* 2017 (CTC), Nat Methods 14:1141–52. PMID 29083403 | [10.1038/nmeth.4473](https://doi.org/10.1038/nmeth.4473) |
| Zwetsloot, Tut & Straube 2018, Essays Biochem 62(6):725–35. PMC6281472 | [10.1042/EBC20180035](https://doi.org/10.1042/EBC20180035) |
| Jakobs, Dimitracopoulos & Franze 2019 (KymoButler), eLife 8:e42288. PMID 31405451 | [10.7554/eLife.42288](https://doi.org/10.7554/eLife.42288) |
| Lord *et al.* 2020 (SuperPlots), J Cell Biol 219(6). PMID 32346721 | [10.1083/jcb.202001064](https://doi.org/10.1083/jcb.202001064) |
| de Gaulejac *et al.* 2021, Front Mol Biosci 8:745089. PMC8606533 | [10.3389/fmolb.2021.745089](https://doi.org/10.3389/fmolb.2021.745089) |
| Ershov *et al.* 2022 (TrackMate 7), Nat Methods 19:829–32. PMID 35654950 | [10.1038/s41592-022-01507-1](https://doi.org/10.1038/s41592-022-01507-1) |

Image-analysis references used by the modules:

| Citation | DOI | Used for |
|---|---|---|
| Marr & Hildreth 1980, Proc R Soc Lond B 207(1167):187–217. PMID 6102765 | [10.1098/rspb.1980.0020](https://doi.org/10.1098/rspb.1980.0020) | DoG σ-ratio 1.6 approximating ∇²G |
| Bernardin & Stiefelhagen 2008, EURASIP J Image Video Process 2008:246309 | [10.1155/2008/246309](https://doi.org/10.1155/2008/246309) | MOTP eq. (1), MOTA eq. (2), mismatch rule |
| Chenouard *et al.* 2014, Nat Methods 11(3):281–9. PMID 24441936 | [10.1038/nmeth.2808](https://doi.org/10.1038/nmeth.2808) | particle-tracking benchmark SNR convention |
| Ristani *et al.* 2016, ECCV Workshop on Benchmarking Multi-Target Tracking | [arXiv:1609.01775](https://arxiv.org/abs/1609.01775) | IDF1, §3.4 |

---

## Appendix C — known gaps

1. **Rusan's absolute mitotic transition frequencies** were not traced; only the
   mitotic-vs-interphase ratios are sourced (§1.8).
2. **No published correction factor for comet-derived `f_cat`.** Matov's raw/corrected pairs are the
   nearest analogue but correct velocities, not frequencies, and the derivation was not retrieved.
   Use the bracket-plus-own-calibration approach in §2.4.
3. **No paper quantifying path-length-vs-linear-fit for MT growth rates.** The mechanism is
   attributable (Applegate on manual tracking, §3.5); the quantification is ours. The rigorous
   general treatment is in the MSD / localisation-error literature, not retrieved here.
4. **No attributable absolute pause threshold in µm·min⁻¹** — see §1.4. The rules are attributable;
   an absolute number is not. The 0.2 and 1.0 figures in circulation were not traced.
5. **plusTipTracker shipped GUI defaults** for `maxGapLength` and `maxShrinkageFactor` — the paper
   specifies them only structurally. Wittmann constrains the gap window to *"~10–20 frames in the
   future."* Treat as required user input.
6. **Plant parameters are secondhand** from a simulation paper's table (Kawamura & Wasteneys 2008
   via PMC2808237); Shaw 2003's own plus/minus-end rates were not retrieved.
7. **Mammalian mitotic-spindle absolute growth rates unverified** — ~11 µm·min⁻¹ (early mitotic,
   centrosomal) and ~12–14 (Xenopus extract, catastrophe 0.35 and 2.8 min⁻¹) appear in a secondary
   source only.

---

## Segmentation-defined cell and compartment groups

`mtrack.regions.assign_regions` is a model-neutral grouping operation over
already registered label pixels and existing detector-centroid tracks. It does
not improve or rerun detection, linking or dynamics, and makes no claim about a
segmentation model's scientific accuracy. Static YX masks assert a fixed spatial
partition throughout the movie. Moving TYX masks additionally require the caller
to confirm stable object identities; a fresh instance number per frame is not a
cell identity. Cell division, fusion, registration and lineage inference are
outside this method.

Every real observed point is sampled at its nearest pixel centre; gap-fill
coordinates are excluded. Outside pixels and overlap ambiguity remain
unassigned, while four-connected boundary membership remains assigned with an
explicit boundary indicator. The discrete boundary flag has no calibrated
confidence interpretation. Subpixel boundaries and centroid-to-tip offsets can
change assignment close to a membrane, so boundary counts must accompany cell
comparisons. The membership coordinate convention deliberately follows the
canonical detector centroid, regardless of which coordinates the source dynamics
fit used; the report records this choice. All coordinates and label arrays must
share the analysed image's origin, crop, spatial scale and frame indexing.

A track receives stable observed membership only if every observed point belongs
to one region. Visiting multiple regions is reported as crossing; mixing one
region with outside/ambiguous points is mixed. These are properties of sampled
observations, not proof of membrane crossing or a continuous intracellular path:
a linking error, cell motion, segmentation error or an unobserved excursion can
produce the same record. Gaps do not certify that the intervening path remained
inside a cell.

Regional rates reuse only existing measurements of wholly assigned,
non-rejected tracks. The report retains counts and IDs for touching, crossing,
mixed and stable tracks so that whole-track growth rates cannot silently be
attributed to every cell a track touches. It does not refit partial tracks or
assign a segment to a region when its parent track crosses regions. The
path-speed median excludes the source's QC-unreliable path-speed IDs and keeps a
separate raw median; its `path_speed_qc_applied` field distinguishes a
QC-assessed source from one with no such QC record. Growth rates remain segment-level
samples, with segment and contributing-track counts; these are neither cell
replicates nor independent biological replicates. Missing space or time
calibration withholds all speeds and growth segments, retaining membership and
counts. EB-comet grouping measures growth only: disappearance does not
identify catastrophe. This grouping reports no regional disappearance rate; tracking with `--roi`
reports one for the region, with endings at its edge censored (§2.7).

Separate label layers can describe cells, nuclei, organelles or compartments.
Overlapping binary masks in one layer are ambiguous by default rather than
resolved by mask order or model confidence. A layer's provenance should name its
source channel, segmentation model/checkpoint and prompts when applicable,
registration and review status. The label hash identifies exact input pixels;
provenance remains a caller assertion. These controls validate bookkeeping, not
native-cell segmentation, tracking correctness or biological interpretation.

---

## 7. Biological measurements (`mtrack.biology`)

A cell biologist reads seven things from an EB-comet movie: how fast
microtubules grow, how long and how far each growth lasts, how many growing
ends there are, how often new ones appear, how often growth ends, which way
growth points, and whether any of these differ between parts of the cell.
`mtrack biology RESULT.json --movie MOVIE` (or `mtrack.biology.measure`)
reports each with a definition a methods section can quote, its unit, n, a
spread or 95% interval, and a "not measurable because ..." clause when the
data cannot support it. `summary_figure` draws them; no panel shows a tool
setting.

Intervals on medians resample whole tracks (cluster bootstrap, 2000
resamples, percentile interval), because segments of one track are not
independent. Rates of counted events use the Garwood Poisson interval on the
count with the exposure held fixed. Its 95% coverage holds only for a count over a fixed
exposure whose endings are independent (97.95% for 100 one-frame trials at a 25% ending chance).
Endings that come together, as when comets end in step, can fall outside it (53.18%
in one check). The comet disappearance rate uses the exact binomial interval on
the chance that a growth interval ends (below, under "Per-region disappearance
rates"); it rests on the same independence. Every n is one field of view; cells
in a field are not separated, so the field, not the track, is the replicate
(§5.4).

| Measurement | Definition (quotable) | Unit | Elsewhere in the result |
|---|---|---|---|
| Growth speed | Median over growth segments with at least five detections of the speed from a straight-line fit of comet position against time (plusTipTracker's growth speed; Applegate 2011). IQR, mean and SD as spread; n segments, n tracks. | µm/min | The same values as `summary.growth_rate_um_min`, read through `mtrack.dynamics.growth_segment_speeds` and `dynamics.growth_rate.min_observations`. |
| Tracked growth lifetime | Duration of a tracked growth segment from its first to its last frame, (frames − 1) × Δt, for the speed row's segments seen from start to end: a segment first seen in the first W+1 frames or last seen in the last W+1 is censored, W being the linker's gap (2 frames by default), the window the comet disappearance rate censors endings with; so is a segment that ends near the image edge, or whose track enters the field there, as the comet may have grown unseen; growth shorter than the track filter (5 frames) is not tracked. Not the microtubule's growth lifetime: a track ends when its comet fades, leaves the focal plane or field, or crosses or blurs into another comet, so on dense movies it ends early. | s | Per segment: `duration_s`. |
| Tracked growth length | Distance grown in one tracked growth segment (fitted speed × duration), the same segments, seen from start to end; ends early for the same reason. | µm | Per segment: `length_um`. |
| Comet density | Comets per 100 µm² of cell in each frame: detections inside the cell outline, away from the detector's edge margin, less the false detections expected at the movie's noise floor (white noise of the frame size through the same detector and threshold, §5.5), divided by that area; median over every frame. It counts comets, not kept tracks: a comet seen in fewer than 5 frames counts. A movie in which no spot passes the detection threshold has a density of 0. Not measured when the outline fails its check (below), when comets crowd the whole field (more than 10 detections per 100 µm² of field), when the result was stored without its detections, and when the floor cannot be estimated (an absolute threshold, or quantized noise that is not white). | per 100 µm² | `qc.detections_per_frame_at_threshold` counts all detections in the whole frame, clutter included. |
| New comets | Tracks that begin inside the cell outline between frame W+1 (an earlier start may have begun before the movie; W as for the tracked lifetime) and frame N − 5 (a later start cannot reach the track filter), at least 5 px from the image edge, per 100 µm² of that cell area (the edge band left out) per minute. An apparent rate, not nucleation: a rescue, a comet entering the focal plane and a comet re-found after a gap longer than gap closing also begin a track (§2.6), and comets seen in fewer than 5 frames are missed, so the bias can run either way. | per 100 µm² per min | — |
| Comet disappearance rate | Comets that stop being tracked, per minute of growth after a comet's n-th detection: endings of tracks that reached the track minimum n (5 by default), over their growth time after that detection (the risk set, §2.8), as a constant hazard. Not a catastrophe frequency (§2.8): pauses, defocus, fading and tracking breaks also end a comet. Endings at the image edge are counted. The rate without them and the back-gap rate (only disappearances followed by a comet reappearing behind the vanishing point) are in the long output (`--verbose`) and the result file; the short reply carries neither. Exact binomial (Clopper-Pearson) 95% interval on the chance that an interval at risk ends, through the same transform as the rate (`mtrack.dynamics.ending_rate_interval`). | per min of growth after a comet's n-th detection | The same number as `catastrophe_freq_per_min.upper`; n and exposure are `dynamics.catastrophe.risk_set`'s. |
| Growth direction | Direction of each growth segment from its first to its last point (0° = image right, 90° = up). Each track contributes one direction, the mean of its segments' unit vectors; the mean resultant length R over tracks (0 = no preferred direction) is tested with a Rayleigh test (Zar, eq. 27.4). The rose plot counts segments. | R, degrees | `tracks[].direction_rad` is per track, not per growth segment, and turns the other way: +π/2 points down the image. |
| Share of growth segments in processes heading away from the cell body | Among segments that move along a process, the share heading away from the cell body. Distance from the cell body is measured along paths inside the cell outline. A segment counts when that distance changes by at least half its straight length. Both ends must lie within 1 µm of the outline. In an axon this is the plus-end-out fraction (Stepanova 2003). | % | — |
| Speed in cell body vs processes | Median growth speed of segments whose midpoint lies within 1.5 cell-body radii of its centre, and of segments in the processes. | µm/min | For regions you draw: `mtrack regions`. |

**The cell outline.** EB protein fills the cytoplasm at a low level, so the
time average of the movie outlines the cell. `cell_outline` smooths the
average at 0.3 µm (at least 1 px), subtracts its illumination background (the
minimum over 20 µm, averaged over 20 µm), takes the logarithm and thresholds it
by Otsu's method. A hole is filled only when it is under 4 µm² or holds comets
at a quarter of the cell's density or more; specks under 4 µm² are dropped.
Pixels that never change over the movie are padding and are left out (the HeLa
z-stack plane has a zero-filled column on its right edge).

The background is local because the fields have dark corners. With one
background value for the whole field, Otsu's threshold splits the corners from
the lit field, and on two of three sister control neurons
(DMSO_220412_cell0003 and 0005) the outline takes in the whole lit field:
4466 and 3915 µm² against 697 and 673 µm², which reads 2.6 and 3.8 comets per
100 µm² beside 26.8. Holes are filled selectively because on
DMSO_220412_cell0010 a loop of processes encloses background: filling every
hole gives 1415 µm² against 762.

**The outline check.** Comets are made only in the cell, so mtrack trusts an
outline when the detections agree with it: comets reach at least 80% of it
(the share of the outline within 1 µm of a detection in any frame; an outline
that takes in background has parts no comet reaches), at most 5% of
detections lie more than 1 µm outside it, and their density there is at most
5% of the density inside (an outline that misses cell leaves comets outside;
the share catches a missing process, the density an outline drawn around the
busiest part of a field full of comets), and at least 90% of detections fall
on outline pixels, the ones density counts (the 1 µm tolerance cannot hide a
count lost at the edge). When the outline already covers 30% of the field, too
many comets lie outside it and comets reach the whole field, the cell fills the
field and the field is the outline; comets all around a small bright cell are
not taken as a cell that fills the view. An outline that fails
gives "not measured" with the reason for comet density, new comets, the share
of growth segments heading away from the cell body and the body-against-processes speed, never a
number. On 17 movies the check fails the three oversized outlines above
(coverage 27%, 28%, 61%) and passes each neuron and HeLa outline
`cell_outline` draws; of the two presets, `realistic_tirf` (20
comets in the field, 58% coverage) is not measured and `crowded` takes the
whole field. The check bounds gross failures, not small ones: with a 1 µm
reach and 80% coverage a small outline can be about 50% too large and pass. A
given cell mask is used as given; its check is reported, and the table says
when it fails. Without
the movie or a mask the per-area values and the direction relative to the cell
body are not measurable.

**The cell body.** The cell body is a thick part of the outline: of the local
maxima of the distance to the cell edge that reach half the largest, the one
with the shortest mean path inside the cell to the rest of it, with that
distance as its radius. The thickest point alone can be debris: on
Tax_220412_cell0003 it is a clump of bright static debris on a process. Processes are cell pixels beyond
1.5 body radii that are thinner than half the body radius; the cell has
processes when they hold at least 10% of its area. The body cannot be placed,
and direction relative to it is not measured, when the body touches the image
edge (it may lie outside the field, as in the HeLa z-stack plane), when the
cell fills more than 90% of the field, or when the processes hold under 10% of
the area (a compact cell). `--cell-body Y,X` overrides the automatic centre.

**Density against simulation.** At the demo neurons' settings (0.147 µm/px,
1 s, 61 frames, SNR 5), comets are confined to a 200 × 200 px cell pasted into
a 512 × 512 px comet-free field of the same noise, so the cell is 15% of the
field as in the neurons; two seeds each:

| True comets per 100 µm² | Detections (what density counts) | Kept-track points, for comparison |
|---|---|---|
| 2.5-2.8 | +4.2%, +4.5% | -4.2%, -4.5% |
| 29-30 (neuron-like) | -6.9%, -9.0% | -14.6%, -16.4% |
| 48 (dense) | -15.3%, -16.2% | -23.7%, -24.3% |

With comets over the whole 200 × 200 px field, the detector's per-frame noise
estimate rises with them (response MAD +29% at neuron density), its recall
falls to 0.67, and density reads -37% at 29 and -69% at 48 per 100 µm²; at
2.7 per 100 µm² over the whole field it reads 0.0% and +4.3%. That is why
density is not measured above 10 detections per 100 µm² of field. The false
detections expected at the noise floor are 0.0 per frame on each of these
simulated movies, the two below and each demo movie.

**Comparing density between groups.** Groups are not compared on density
when any movie's bright-region noise bound passes 50%, the mean bounds differ
by over 5 points, or a group has none. Counted density is comets / (1 − share),
so a 5-point gap moves the ratio up to 10%, past the detector's 7-9% error.

**What these numbers do not cover.** Shrinkage rate, rescue frequency and time
spent shrinking are not measurable from comets (§2.3); the labelled-filament
quantities of §1.1 come from reviewed kymographs (§4). Per-region
disappearance rates come from `mtrack regions` and `--roi` (§2.7). In `mtrack
regions`, a comet that crosses a region's edge moves to the other side's count
and is no ending. With `--roi`, a comet that leaves the region is censored
there. Either way, a rate prints only when its 95% interval has both ends: at
least 24 endings, and at least one interval at risk that did not end. The
interval is the exact binomial one on the chance that an interval at risk
ends, so more endings or more intervals never withhold a rate that printed.
In 4,000 known-truth runs per case (`scripts/rate_interval_coverage.py`), the
binomial interval covered the truth in 95 to 98% of runs in every case, from
0.05 to 0.8 endings per interval and 24 to 1,000 comets.
A rate that only just passes the 24-ending minimum tends to read high, and its
interval is too narrow there. With 16 to 20 endings expected, the printed 95%
interval covered the truth in 43 to 92% of simulated runs.

**Validation on simulated movies with known truth.** `python/tests/test_biology.py`
plants the geometry (a cell body with one process, six comets growing away and
two towards it) and checks each estimator exactly. The end-to-end errors below
come from tracking `mtrack.synth` movies and comparing with the simulator's
record, with the whole field as the cell (measured − truth, as a percentage of
truth).

| Measurement | Default simulator, SNR 8, 30 microtubules | `realistic_tirf` |
|---|---|---|
| Growth speed (median) | −1.3% | −4.8% |
| Growth lifetime, against frames − 1 | 0.0% | −4.8% |
| Growth lifetime, against continuous time | −9.8% | −14.7% |
| Growth length, against frames − 1 | −6.8% | +2.0% |
| Comet density | +10.5% | +7.7% |
| New comets, against tracks of 5 frames or more | 0.0% | +1.0% |
| New comets, against each simulated comet that appears | −17.6% | −8.8% |
| Share growing away from a fixed point | −0.4 points | +0.5 points |
| Comet disappearance, against the true catastrophe rate | +69% | +176% |

The two movies are
`synth.simulate(SimParams(n_microtubules=30, n_frames=100, seed=3))` and
`synth.preset_params("realistic_tirf")`, tracked with `mtrack.track` defaults;
truth is computed from `GroundTruth.segments` and `GroundTruth.points` with
the same definitions and windows. The lifetime is a lower value by construction
(up to 2Δt short), and the appearance rate misses comets that live fewer than
5 frames. Comet disappearance reads well above catastrophe because fading,
defocus and pauses end comets too; `realistic_tirf` has pauses.

**At neuron density tracks end early.** Simulated at the demo neurons'
settings (0.147 µm/px, 1 s, 61 frames, SNR 5, curved, 200 × 200 px; true
growth lifetime exponential, mean 15 s), against true complete growth
segments of 5 frames or more with the same window, one seed per density:

| True comets per 100 µm² | Tracked density | Tracked lifetime | Tracked length |
|---|---|---|---|
| 2.7 | 2.3 (−13%) | 9.0 s against 10.0 s (−10%) | −11% |
| 11 | 8.8 (−21%) | 8.0 s against 8.0 s (0%) | −13% |
| 29 (demo neuron) | 15 (−47%) | 7.0 s against 10.0 s (−30%) | −32% |

Crossing and blurring comets end tracks early, more so where comets are dense,
so the rows say "tracked growth lifetime" and "tracked growth length". Comet
density differs between cells, so a comparison of conditions does not compare
them.

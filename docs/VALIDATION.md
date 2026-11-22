# Validation

`mtrack.synth` manufactures movies whose answer is known exactly. `mtrack.validate`
scores a tracking result against that answer. Together they are the reason any
claim in this repository can be checked instead of believed.

This document defines every metric, states what "good" looks like, gives the
command that reproduces the numbers, and is explicit about which measures are
exact and which are approximations.

- [1. Reproducing the benchmark](#1-reproducing-the-benchmark)
  - [1.1 Kymograph validation](#11-kymograph-validation)
  - [1.2 Descriptive real-IRM filament validation](#12-descriptive-real-irm-filament-validation)
  - [1.3 Controlled real-background comet injection](#13-controlled-real-background-comet-injection)
- [2. What the simulator models](#2-what-the-simulator-models)
- [3. Ground-truth conventions that matter](#3-ground-truth-conventions-that-matter)
- [4. Metric definitions](#4-metric-definitions)
- [5. Results](#5-results)
- [6. Choosing parameters with a recorded sweep](#6-choosing-parameters-with-a-recorded-sweep)
- [7. Limits of the validation suite](#7-limits-of-the-validation-suite)

---

## 1. Reproducing the benchmark

```bash
export PYTHONPATH=python/src

# The shipped product path (mtrack.cli.track), all six presets. Ordinary runs
# write below gitignored out/ and do not alter the checked-in reference.
.venv/bin/python scripts/benchmark.py --pipeline product

# The low-level mtrack.detect + mtrack.link adapter, all six presets.
.venv/bin/python scripts/benchmark.py --pipeline mtrack

# After reviewing a scientific change, explicitly refresh all tracked snapshots.
.venv/bin/python scripts/benchmark.py --pipeline mtrack --update-snapshot
.venv/bin/python scripts/benchmark.py --pipeline product --update-snapshot
.venv/bin/python scripts/benchmark.py --pipeline baseline --update-snapshot

# Release checks: fresh results must clear absolute scientific floors and the
# declared per-preset tolerances around the checked-in snapshots.
.venv/bin/python scripts/benchmark.py --pipeline mtrack \
  --out /tmp/mtrack-benchmark --gate
.venv/bin/python scripts/benchmark.py --pipeline product \
  --out /tmp/mtrack-product-benchmark --tag product --gate

# The floor: difference-of-Gaussians + nearest-neighbour, plus a parameter sweep.
.venv/bin/python scripts/benchmark.py --pipeline baseline --sweep

# Default detector against the steerable alternative (six presets, three seeds)
# and the default's growth-rate bias across seeds and movie lengths. Rewrites
# examples/detector_comparison.csv and examples/growth_rate_bias.csv; --check
# compares a fresh run with them instead. About 15 minutes.
.venv/bin/python scripts/detector_evidence.py
.venv/bin/python scripts/detector_evidence.py --check

# The two figures that let a human check the simulation looks right.
.venv/bin/python scripts/benchmark.py --examples-only

# Tests.
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests -q

# Both test files also self-run, for an environment with no pytest at all.
.venv/bin/python python/tests/test_synth.py
.venv/bin/python python/tests/test_validate.py
```

### 1.1 Kymograph validation

The kymograph checks cover intensity sampling, record validation, review
imports, measurement recomputation, and the self-contained browser artifact:

```bash
node kymograph-viewer/build.mjs
PYTHONPATH=python/src .venv/bin/python -m pytest \
  python/tests/test_kymograph_document.py \
  python/tests/test_filaments.py -q -p no:warnings
PYTHONPATH=python/src .venv/bin/python \
  kymograph-viewer/make_fixture.py /tmp/mtrack-kymograph-smoke
node kymograph-viewer/smoke.mjs \
  --fixtures /tmp/mtrack-kymograph-smoke
```

The Python tests exercise line, track, and automatic ROI selection; multiple
manual lines; a clean automatic no-match error; partial calibration; binary
intensity encoding; payload and identity checks; review imports; Python
measurement recomputation; CSV and command-line output; marker restrictions;
signed-rate checks; and the required note for a pause label.

The browser smoke opens newly sampled, partially calibrated, comet, and
Python-reviewed records. It checks source and kymograph canvases, cursor and
endpoint controls, ROI decisions, direction handling, exported review JSON and
preview CSV, digest failures, the copy fallback, a 390-pixel dark panel, and
zero network requests.

#### Automatic streak measurement

`scripts/validate_kymo_auto.py` checks the automatic streak speeds
(`docs/KYMOGRAPH.md`, "Automatic streak measurement") against known answers:

```bash
PYTHONPATH=python/src .venv/bin/python scripts/validate_kymo_auto.py
PYTHONPATH=python/src .venv/bin/python scripts/validate_kymo_auto.py \
  --real data/demo/neurons/DMSO_220412_cell0004_after.ome.tif RESULT.json
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests/test_kymo_auto.py -q
```

**Simulated movies.** `mtrack.synth` with straight microtubules, no drift,
100 frames at 2 s and 0.107 µm/px. Growth speeds 8, 15 and 25 µm/min (SD 15%),
SNR 3, 6 and 15, and 12 or 40 microtubules; 16 growth episodes of at least 6
frames per condition. Each episode gets a line kymograph along its principal
axis, extended by a quarter of its length at each end, and no track, so this
measures the unseeded search. Found = a passing streak matched to the
episode; false = a passing streak that no simulated comet follows on that
path. Seeds are split: `--split dev` seeds were used to tune the method,
`--split held_out` seeds (the numbers below) were not.

On held-out seeds at SNR 6 and 15, streaks without a track are found for 68%
of episodes, with 0.3% of passing streaks false; `--faint-off`, which turns
the faint-streak cut off, gives 77% found and 1.6% false.

`--seeded` measures the tracked comet's own streak. It draws kymographs
directly at 0.147 µm/px and 1 s/frame, with the track's slope error and
crossing comets at the rate measured on 160 real paths (0.11 per 10 rows) and
at three times it. The tracked comet is measured in straight pieces by
consensus through crossings (`docs/KYMOGRAPH.md`). On held-out seeds at SNR 6
and 15 the pieces find 89% and 88% of episodes (1× and 3× crossings) at 0.2%
false, and their interval holds the true speed in 99% (worst stratum 92%).

The interval uses the exact AR(1) variance for the actual frames and a t
quantile. On straight traces with known AR(1) errors it covers 82–91% for
6–30 rows at ρ up to 0.9, and 78% at 10 rows and ρ = 0.8 among fits that pass
the slope-significance cut; it is 2–3× too large for negative ρ or
near-noiseless traces.

The aliasing guard is checked on dense parallel comets stepping +6 columns
per row 8 columns apart (`test_aliased_dense_comets_never_pass`): no segment
passes, and each reports that the streaks repeat every 8 px.

**Real movies.** Track-mode kymographs for the 40 longest tracks (at least
10 points) of four neuron movies, calibrated from metadata (0.147 µm/px,
1 s). DMSO cell0004 and taxol cell0000 were used to tune the method; DMSO
cell0005 and taxol cell0001 were held out. A piece of the tracked comet's
streak passes on 87% (DMSO cell0004), 82% (DMSO cell0005), 61% (taxol
cell0000) and 59% (taxol cell0001) of paths, covering a median 56%, 50%, 30%
and 29% of their rows. On the control neuron (DMSO cell0004) the 40 paths
give 173 streaks, median 18.2 µm/min; on the 35 comets measured both ways,
kymograph and tracking differ by a median of −0.2 µm/min (18.2 against 19.0).
Each miss carries a reason: `scripts/validate_kymo_auto.py --real MOVIE RESULT
--json OUT` (`tracked_misses`).

**How many streaks a median needs.** A line's median of 5 to 9 streaks lies
within 25% of the line's true median about 9 times in 10. Comets in one cell
differ: the control neuron's 1,224 tracked speeds have SD 5.7 at 19.8 µm/min.
Drawing 5 to 9 of those speeds at random, the median of the draw lies within
25% of the median of all 1,224 in 93–98% of draws. On 24 simulated lines like
the neuron's busiest (55-69 comets each), it does in 83-93% of draws. Within
15% needs about 12 streaks on the neuron and about 20 in simulation. The limit
is the spread between comets, not the measuring: true speeds drawn the same
way give the same. So under 5 streaks mtrack lists the speeds and gives no
median.

### 1.2 Descriptive real-IRM filament validation

The optional SynthMT-associated real-IRM check is deliberately separate from
the EB-comet release gate. It verifies a pinned CC-BY-4.0-declared, 66-image
Parquet artifact and evaluates the fixed, label-free
`mtrack.filaments.detect_filaments` defaults against 1,572 human masks:

```bash
.venv/bin/python -m pip install -e './python[synthmt-validation]'
.venv/bin/python scripts/fetch_synthmt_real_irm.py
PYTHONPATH=python/src .venv/bin/python \
  scripts/benchmark_synthmt_real_irm.py --overlays
```

The full run returns 1,803 accepted ridge components. At a two-pixel
centerline tolerance, mean per-image precision/recall/F1 are
0.831/0.754/0.765. Semantic-union micro precision is 0.820 but recall is only
0.329. This supports reviewed line-ROI proposals, not complete or
crossing-resolved instance segmentation.

This result is descriptive and non-gating. The images are static in-vitro IRM,
not EB fluorescence movies; they contain no time axis, physical calibration,
track identities, dynamics, or biological-replicate mapping. The benchmark
also audits the published SKIoU formula: raw values can exceed one, so bounded
headline values are clipped while explicitly named raw compatibility values
remain in the report. Dataset provenance, exact limitations, and reproduction
details are in `research/synthmt-real-irm/README.md`.

### 1.3 Controlled real-background comet injection

`mtrack.hybrid` injects deterministic synthetic comets with exact tracks into
backgrounds derived from registered real fluorescence movies. The controlled
mode retains the real low-frequency field, Fourier-phase-scrambles the
high-frequency residual independently, matches the shipped detector's
DoG-response noise, and refuses whole-movie metrics unless a full-frame
background audit passes at the row's exact resolved operating point.

```bash
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
  zenodo-4501412-eb3-timelapse
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
  zenodo-6850280-llcpk1-live

# Create a new development receipt. Never overwrite an earlier protocol.
PYTHONPATH=python/src .venv/bin/python scripts/benchmark_hybrid.py \
  --phase development \
  --out out/hybrid_benchmark_development.csv \
  --freeze-protocol out/hybrid_protocol.json

# Reproduction of a viewed holdout is deterministic verification, not a new
# independent holdout. New scientific confirmation requires new unseen data.
PYTHONPATH=python/src .venv/bin/python scripts/benchmark_hybrid.py \
  --phase holdout \
  --protocol out/hybrid_protocol.json \
  --out out/hybrid_benchmark_holdout.csv
```

The checked-in run (2026-08-11) is in `examples/hybrid_benchmark/`. It used
EB3 nocodazole frames 91–126 for development and a separate healthy LLC-PK1
acquisition, frames 65–100, as the one-shot holdout. Its protocol pins source,
runtime, data hashes, frame windows, seeds, scenarios, and audit policy. Its
README lists one erratum in the report text.

Raw-background runs cannot distinguish native background objects from injected
truth matches and therefore authorize no quantitative metrics. Controlled rows
support injected-comet detection, localisation, identity, and selected-track
growth metrics. Catastrophe/rescue is never exported. This is semi-synthetic
ground truth, not human annotation of native comets.

`score()` returns nested blocks (`detection`, `tracking`, `biology`, `counts`,
`config`) **plus flat top-level aliases** for the headline numbers — `recall`,
`precision`, `f1`, `localisation_rmse_px`, `localisation_rmse_nm`,
`along_axis_median_px`, `across_axis_median_px`, `track_purity`,
`target_effectiveness`, `mota`, `idf1`, and the two scope labels
`precision_scope` and `tracking_scope` — so a smoke test can read
`score(...)["recall"]` without knowing the nesting. The nested blocks remain the
source of truth; `test_flat_aliases_match_the_nested_values` asserts they never
drift apart. The tracking aliases are `None` rather than absent when the
prediction has no `track_id`, so a caller that always reads them does not raise.

When the input is a `Result`, scoring uses `Result.points`, including any
retrospective interpolated gap rows. The headline detection block therefore
measures end-to-end reported tracker states, not raw detector output. It records
`prediction_scope="tracked_points_including_interpolated_gaps"` and the number
of such rows whenever they are present. To measure raw detector recall, call
`score(result.detections, groundtruth)`; that block reports
`prediction_scope="raw_detections"`. Biology estimators are deliberately
different: growth fits, minimum-point eligibility, and tracked-growth exposure
use real observations only. An interpolated gap is a linker hypothesis and
cannot become evidence for a rate or a termination denominator.

Validation never turns an assumed ground-truth scale into physical accuracy.
With unknown pixel size, nm fields are `null` while px localisation/tracking
metrics remain available. With either physical axis unknown, the `biology`
block reports `unavailable_no_calibration` instead of rates or transition
frequencies. Per-axis provenance survives frame striding, so multiplying an
unknown fallback interval cannot re-enable these metrics.

Loader validation exercises the same boundary before any benchmark runs:
multidimensional ndarray/NPY inputs without explicit axes are rejected, as are
unresolved Q/position/repeat axes and ambiguous uncalibrated ImageJ Z/slices;
regular OME `DeltaT` stamps recover their interval, an accompanying nominal
`TimeIncrement` must agree, and irregular or conflicting clocks withhold it and
warn; and a TIFF `frame_range` test instruments
`TiffPageSeries.asarray` to prove that direct `TYX` movies request only selected
pages. A paired hyperstack test proves the optimisation is not applied where a
page key would index flattened channel/Z planes rather than time. Complex TIFF
layouts retain the correct full-series fallback for bounded inputs, but a
deterministic allocation preflight refuses a hidden full-series read above 512
MiB when `frame_range` was requested. Its test lowers the ceiling and proves no
`asarray` call happens before refusal. Compressed-video ranges are resolved
against an independently counted source length and decoded only through the
last selected source frame; a fake iterator raises on the next pull, proving
the gate constrains decoder demand rather than merely slicing a fully decoded
list. Negative slice indices and empty out-of-range selections retain the same
Python slice semantics as TIFF and NumPy inputs. Result round-trips also preserve raw and
effective axes plus their interpretation source while redacting host-local
absolute paths. Drift tests reject an incomplete previous-frame
transform chain and assert that every accepted per-frame cumulative transform
is persisted in the preprocessing receipt. Each frame pair is cast to float64
before phase correlation, so the pair shifts do not depend on the numpy and
scipy versions (a float32 pair would run the upsampled correlation in
complex64). On comet-only movies the drift estimate is coarse: on `drifting` at
seeds 2, 7 and 20260724 (true total drift 36–37 px) the default run's
total-drift error is 20.9, 12.2 and 21.1 px, and seeds 1 and 5 report drift as
not estimable.

`simulate_preset(name, **overrides)` takes any `SimParams` field as a keyword and
the keyword wins over the preset — `simulate_preset("realistic_tirf",
n_frames=25, pixel_size_um=0.09, frame_interval_s=1.5, growth_rate_um_min=22.0,
seed=99)`. Presets are never mutated. `score()` accepts a `Result`, a points
`DataFrame`, or a detections `DataFrame` as its first argument.

Ordinary benchmark outputs are written below gitignored
`out/benchmark_<pipeline>/`. The validated `--update-snapshot` operation writes
the tracked references in `examples/`: `benchmark_results{,_baseline}.csv`,
`benchmark_summary{,_baseline}.png`, `benchmark_sweep_baseline.{csv,png}`, and
`product_benchmark/benchmark_{results,summary}_product.{csv,png}`. Simulator
illustrations are separately produced as `synthetic_frame.png` and
`synthetic_kymograph.png` by `--examples-only`.

Everything scientific is seeded. The same command gives the same pixels and
scientific metric columns; benchmark CSVs also contain measured `sim_seconds`
and `track_seconds`, so the files are **not** byte-identical. The named
`test_determinism_identical_pixels` asserts pixel equality with
`np.array_equal`; it does not compare CSV bytes.

`--gate` is machine-enforced rather than a visual comparison. It loads the
checked-in reference before writing output, requires the same preset and
ground-truth populations, requires successful segment-based dynamics, applies
absolute floors to detection, localisation, identity, purity and growth-rate
accuracy, and then applies tighter per-preset regression tolerances. Runtime
columns are deliberately ignored. A reference update is therefore an explicit
reviewed rebaseline, not something a gate run can self-bless.

| absolute gate, every preset | low-level `mtrack` | product | baseline |
|---|---:|---:|---:|
| detection F1 | ≥ 0.72 | ≥ 0.68 | ≥ 0.70 |
| localisation RMSE | ≤ 130 nm | ≤ 125 nm | ≤ 150 nm |
| MOTA | ≥ 0.55 | ≥ 0.48 | ≥ 0.45 |
| IDF1 | ≥ 0.68 | ≥ 0.58 | ≥ 0.48 |
| track purity | ≥ 0.80 | ≥ 0.82 | ≥ 0.78 |
| absolute mean-growth-rate error | ≤ 10 % | ≤ 10 % | ≤ 20 % |
| growth-rate KS statistic | ≤ 0.20 | ≤ 0.20 | ≤ 0.30 |
| path-length inflation | ≤ 1.20 | ≤ 1.20 | ≤ 1.35 |

There is deliberately no catastrophe-frequency or transition-matrix release
gate. EB-comet mode cannot observe shrinkage transitions, and disappearance does
not identify catastrophe even with perfect tracking. Those columns remain
diagnostics against synthetic truth; a passing release gate supports detection,
linking, and growth-rate claims only.

Against the checked-in row for the same preset, the allowed degradation is
0.02 F1, 10 nm RMSE, 0.03 MOTA/IDF1/purity, 0.03 additional absolute
growth-rate error, 0.05 KS, and 0.05 path-length inflation. These are release
regression limits around measured capability, not a claim that every assay has
that accuracy.

---

## 2. What the simulator models

The chain, in the order the photons see it:

1. **Geometry.** Each microtubule is nucleated at a fixed seed and grows along a
   fixed spatial path — a straight line, or a circular arc when
   `curvature_rad_per_um != 0`. The path never moves; only the plus-end position
   along it changes.
2. **Dynamic instability.** A continuous-time state machine over
   growth / pause / shrink. Growth rate is drawn per episode from
   `N(growth_rate_um_min, growth_rate_sd_um_min)`; shrinkage is 2–4× faster.
   Catastrophe, rescue, pause onset and resumption are competing exponential
   clocks with frequencies in per-minute units. `gamma_catastrophe=True` replaces
   the exponential time-to-catastrophe with `Gamma(k, mean/k)` at the same mean —
   the multi-step-catastrophe picture that the literature actually reports
   (Odde et al. 1995; Gardner et al. 2011). Transitions happen in continuous
   time, so ground-truth positions at frame times are exact rather than snapped
   to the frame grid.
   The observation window ends at the final sampled frame,
   `(n_frames - 1) * frame_interval_s`: `N` frames contain `N - 1` observed
   intervals. The simulator may advance internally beyond that boundary to
   determine the state at the final sample, but segment tables and dynamic
   events are clipped and right-censored there. One- and two-frame regression
   tests assert zero and one interval of exposure, respectively.
3. **The EB comet, during growth only.** The pre-optics line density is a step at
   the plus end decaying as `exp(-d / comet_length_um)` rearward along the
   lattice. **There is no comet during pause or shrinkage.** End-binding proteins
   recognise the GTP cap, and the cap exists only while the tip polymerises.
   `examples/synthetic_kymograph.png` shows this directly: the growth limbs of
   the true length trace produce sloping streaks, and the shrink limbs produce
   nothing at all.
4. **Optics.** Convolution with a Gaussian PSF, `sigma = 0.21664 * lambda / NA`.
   This is 0.029% above the direct `0.51 / (2 sqrt(2 ln 2)) = 0.216577...`
   conversion. Seeded movies and the benchmark snapshots use this coefficient;
   `psf_sigma_px` sets the width directly.
5. **Noise, in physical order.** photons → **Poisson** (shot) → **Gaussian**
   (read) → **offset** (camera baseline). This order is what makes the `snr`
   parameter mean something: shot noise scales with the square root of the
   signal, so a 2× brighter comet is only √2× better localised.

Optional nuisances: uneven illumination, photobleaching, stage drift (linear
and/or random walk), a dim lattice/seed signal, and arbitrary comet density.

### The SNR axis

`snr` is the **peak signal-to-noise ratio in photoelectrons** at the centre of
the field:

```
SNR = S / sqrt(S + B + sigma_read^2)
```

with `S` the peak signal above background, `B` the background level and
`sigma_read` the read noise — the definition used in the particle-tracking
benchmarking literature (Chenouard et al., *Nat. Methods* **11**, 281, 2014).
The renderer solves the quadratic for `S`,

```
S = [ SNR^2 + sqrt(SNR^4 + 4 SNR^2 (B + sigma_read^2)) ] / 2
```

and scales the photon budget to hit it, calibrating against a canonical
fully-grown comet averaged over four sub-pixel phases and three orientations.

**Measured against requested** (`test_snr_is_calibrated_to_the_request`, median
over ~100 comets):

| requested | measured | ratio |
|---|---|---|
| 2.5 | 2.34 | 0.94 |
| 6.0 | 5.66 | 0.94 |
| 10.0 | 9.49 | 0.95 |
| 15.0 | 14.30 | 0.95 |

The realised SNR runs **5–6 % low, consistently**. The residual is the
difference between averaging peak brightness over a discrete set of orientations
and phases in the calibration and the continuous distribution the simulation
actually draws from. The residual is a fixed multiplicative offset. The axis
stays monotone and linear, so `snr=6` is comparable between runs and against a
real microscope to within about 6 %. No correction factor is applied.

### Self-consistency: the parameters that come out are the ones that went in

If the simulator cannot reproduce its own inputs, every number downstream is
meaningless. Measured from the ground truth of 150 microtubules over 900 frames
with `boundary_catastrophe=False` (so the field edge does not confound the rate
parameters), averaged over 3–6 seeds:

| quantity | input | recovered | error |
|---|---|---|---|
| mean growth rate | 15.0 µm/min | 14.97 | −0.2 % |
| growth rate sd | 4.0 µm/min | 3.94 | −1.5 % |
| mean shrink rate | 30.0 µm/min | 29.77 | −0.8 % |
| shrink rate sd | 8.0 µm/min | 8.05 | +0.6 % |
| catastrophe frequency | 1.2 /min | 1.194 | −0.5 % |
| rescue frequency | 0.5 /min | 0.499 | −0.1 % |
| f_cat per µm | 0.0800 /µm | 0.0789 | −1.4 % |
| growth-duration CV, exponential | 1.000 | 1.00 | — |
| growth-duration CV, Gamma(k=3) | 0.577 | 0.578 | +0.2 % |

All residuals are within one standard error of the event counts. The Gamma
option changes the *distribution* (CV 1 → 0.577) without moving the *frequency*,
which is what makes it a fair test of a catastrophe-frequency estimator.

Positions are checked separately and **exactly**:
`test_positions_agree_exactly_with_the_segment_table` asserts that every
frame-to-frame step of every growth episode moves at precisely that segment's
stated `speed_um_min` (`rtol=1e-6`, >100 episodes). Geometry, state machine and
segment table are the same object seen three ways.

#### One deliberate, asserted bias

With `boundary_catastrophe=True`, a fast-growing plus end reaches the edge of the
field sooner than a slow one and therefore contributes fewer frames. Any
estimator that averages over **steps** or **frames** reads low — measured at
−6.6 % for the default parameters — while averaging over **episodes** stays
unbiased. The same sampling bias affects real field-of-view-limited
measurements, so the simulator includes it
(`test_boundary_truncation_biases_duration_weighted_speed`).

---

## 3. Ground-truth conventions that matter

Two choices here change scores by more than most algorithm changes do. Both are
recorded in the ground truth so nothing depends on reading this file.

### A ground-truth track is one growth episode, not one microtubule

A comet appears when the plus end starts polymerising and vanishes at
catastrophe. When the same microtubule is rescued a minute later, that is a *new*
comet, in a different place, with no observable continuity to the first. No
tracker can or should link across the gap.

So `GroundTruth.points.track_id` identifies a **comet track** — one contiguous
growth episode — and the microtubule is carried alongside in `mt_id`.
Scoring against per-microtubule identities would invent a fragmentation penalty
out of nothing.

`GroundTruth.segments.track_id` is, by contrast, the **microtubule** id, because
a growth/pause/shrink trace is a property of a polymer and a depolymerising
microtubule has no comet to belong to. `comet_track_id` cross-references the two
(−1 for pause and shrink segments). The extra columns `start_length_um` /
`end_length_um` carry absolute polymer length, so the complete
length-versus-time trajectory — shrinkage included — is reconstructable from the
table alone.

### Which point along the comet is "the position"

Three positions differ by several pixels, and the choice decides whether a 3 px
match radius is generous or impossible:

Measured on the noise-free render at λ = 0.8 µm (7.5 px) and PSF σ = 0.73 px,
comparing each convention against the brightest rendered pixel — the thing a
detector's local maximum actually finds:

| convention | offset behind the true plus end | distance to brightest pixel (mean / median) | within 1.5 px |
|---|---|---|---|
| `tip` — true plus end | 0 | 1.48 / 1.45 px | 52 % |
| **`peak` — maximum of the PSF-convolved profile** | **0.13 µm = 1.2 px** | **0.56 / 0.47 px** | **99 %** |
| `centroid` — intensity centre of the whole comet | 0.76 µm = 7.1 px | 4.08 / 4.67 px | 17 % |

`gt_position="peak"` is the default because it matches a detector's local
maximum plus small-window centroid, and it is therefore the only
convention under which the match radius means what it appears to mean. The
whole-comet centroid, though a correct centre of mass, is 4 px from anything a
local detector reports — more than the entire 3 px gate, which makes a perfectly
good detector score near zero.

All three are stored on every ground-truth point (`tip_*`, `peak_*`,
`centroid_*`) and `y_px`/`x_px` copies whichever `gt_position` selects, so
switching convention needs no re-simulation.
`test_ground_truth_peak_position_matches_the_rendered_maximum` asserts that the
default matches the rendered maximum.

---

## 4. Metric definitions

Matching is the same everywhere: **per frame, by Hungarian assignment
(`scipy.optimize.linear_sum_assignment`) on Euclidean distance, gated at
`match_radius_px` (default 3.0)**, with matches from the previous frame preserved
where they remain inside the gate. That last step is the CLEAR-MOT correspondence
procedure and it is what makes an identity switch a well-defined event rather
than an artefact of ties. For the remaining objects, distances outside the gate
receive a large finite cost **before** Hungarian assignment and any such pairs
are removed afterward. This is a gated-cost assignment even though the final
filter is also applied after solving.

That cost **scales with the matrix**: it exceeds
`min(n_gt, n_pred) × match_radius_px`, which is the most any assignment of
permitted edges can total, so no combination of near-gate edges can make an
out-of-gate one worth buying. A fixed cost fails at scale: at
`match_radius_px × 1000 + 1`, from about 1001 objects per frame the solver
prefers one forbidden edge over many near-gate ones, the filter discards that
pair, and a frame with a perfect matching scores one match short.

Default gate rationale: 3 px at 107 nm/px is 321 nm — around the localisation
error a comet detector achieves at moderate SNR, and comfortably below the ~4 px
a comet travels per frame at 15 µm/min with a 2 s interval.

### 4.1 Detection

| metric | definition | good |
|---|---|---|
| `precision` | TP / (TP + FP) | > 0.9 |
| `recall` | TP / (TP + FN) | > 0.9 |
| `f1` | 2·TP / (2·TP + FP + FN) | > 0.9 |
| `rmse_px`, `rmse_nm` | root-mean-square matched distance | < 1 px, < 120 nm |
| `median_err_px`, `p95_err_px` | robust and tail localisation error | — |
| `bias_y_px`, `bias_x_px`, `bias_norm_px` | mean signed offset, prediction − truth | \|bias\| < 0.3 px |
| `along_axis_median_px` / `_nm` | offset resolved **along** the comet's own direction of travel; positive = prediction is ahead of truth | \|along\| < 1 px |
| `across_axis_median_px` / `_nm` | offset **perpendicular** to it | \|across\| < 0.5 px |
| `along_axis_mad_px`, `across_axis_mad_px` | median absolute deviation of each — small MAD with a large median means *systematic*, not noise | — |
| `rmse_debiased_px` / `_nm` | RMSE with the median along-axis offset removed: the scatter that remains once a constant convention or scale difference is subtracted | close to `rmse_px` |

#### Why the along/across decomposition is not optional

`bias_norm_px` catches a systematic offset only when every object points the
same way. Comets do not: each one travels along its own microtubule, in every
direction, so **an along-axis bias of several pixels cancels almost exactly in
x and y.** RMSE sees it, but cannot distinguish it from ordinary noise.

`test_along_axis_bias_is_invisible_in_xy_but_caught_by_the_decomposition` makes
this concrete. Eight tracks fan out at 45° intervals; every prediction is
displaced **+2 px along its own track's heading** — a total, systematic error:

| metric | value | what it tells you |
|---|---|---|
| `bias_y_px`, `bias_x_px` | 0.0, 0.0 | no axis-aligned bias detected |
| `rmse_px` | 2.0 | "2 px of noise" |
| `along_axis_median_px` | **+2.0** | a 2 px systematic lead |
| `across_axis_median_px` | 0.0 | perfectly on-axis |
| `along_axis_mad_px` | 0.0 | zero spread, indicating a systematic offset |

#### Reading `rmse_px` against `rmse_debiased_px`

The decomposition tells you an offset is systematic; the pair of RMSE figures
tells you **how much of the headline number it was**. Measured against the ISBI
2012 MICROTUBULE annotation:

| | ISBI snr 7 **low** | ISBI snr 7 **high** | EB1 test |
|---|---|---|---|
| `along_axis_median_px` | −1.71 | −1.40 | −0.00 |
| `along_axis_mad_px` | 0.22 (**8× smaller**) | 0.32 | 0.10 |
| `across_axis_median_px` | −0.00 | −0.00 | +0.01 |
| `rmse_px` | 1.756 | 1.549 | 0.460 |
| `rmse_debiased_px` | **0.399** | **0.757** | **0.462** |
| share of RMSE that was offset | 77% | 51% | 0% |

77% of the low-density RMSE was a constant. Quoting 1.756 px as localisation
accuracy against a dataset that annotates a different point on the object
overstates the error by 4×; the debiased figure is 0.399 px.

**Debias both sides before comparing.** The three columns above are
`examples/benchmark_real.csv` rows, written by `scripts/benchmark_real.py`
with `--table-thresholds`, which runs `cli.track` at detection thresholds 5.6,
5.3 and 5.0 for the three columns. The like-for-like synthetic figures are therefore the
product-path presets in
`examples/product_benchmark/benchmark_results_product.csv`: 0.60–1.05 px raw
across the six, **0.34–0.76 px debiased**, and 0.83 → 0.51 px on the
`realistic_tirf` reference preset. Between 27 % and 42 % of our own headline RMSE
is the same detector lag, against 77 % on ISBI snr 7 low. Debiased against
debiased, the localisation scatter is 0.34–0.76 px on our presets and
0.40–0.76 px across the two ISBI scenarios and the EB1 reference — ranges that
overlap over almost their whole extent. The gap between our raw figures, none
above 1.05 px, and the ISBI raw 1.76 px is which point the two datasets annotate.
Comparing a debiased number against a raw one is how that gets misread in the
other direction.

Read the three columns together, because they are each other's controls. The
high-density scenario has the same convention and the same detector but more
crowding, so its MAD is larger and only half its RMSE is offset — the debiased
figure exposes the extra scatter instead of absorbing it. The EB1 row has no
systematic offset at all, and debiasing moves its RMSE by 0.002 px. So a large gap
means "a convention or a scale differs — go and find out which" (for ISBI it is
both: `docs/DATA_WORKFLOW.md` §8, reproducible via
`scripts/axis_offset_decomposition.py`), and a small gap means the raw RMSE really
is scatter and is the number to quote.

**`rmse_debiased_px` is a diagnostic, not a licence.** Subtracting a measured
offset is legitimate when you can say what causes it; it is laundering when you
cannot. Report both, and say which one you are claiming.

#### Choosing the convention: the `position` argument

```python
from mtrack import cli, synth, validate

movie, gt = synth.simulate_preset("easy", n_frames=20)
result = cli.track(movie)
validate.score(result, gt, position="as_recorded")  # default: the observable comet
validate.score(result, gt, position="tip")          # the true plus end
```

`"as_recorded"` uses `y_px`/`x_px` as the simulator wrote them — the observable
position, since a detector can only be scored against what is observable.
`"peak"`, `"centroid"` and `"tip"` name the stored conventions explicitly.
Because all three are on every ground-truth point, switching costs nothing and
needs no re-simulation.

Measured with `detect.detect_spots(threshold_snr=6)` on
`realistic_tirf` (n = 366 matched pairs), the same detections scored against
each convention:

| `position` | recall | precision | RMSE px | along median | across median |
|---|---|---|---|---|---|
| `tip` | 0.939 | 0.931 | 2.11 | −2.07 px | −0.01 px |
| **`as_recorded` = `peak`** | **0.957** | **0.950** | **0.94** | **−0.82 px** | **−0.01 px** |
| `centroid` | 0.242 | 0.240 | 1.67 | +0.66 px | −0.02 px |

Read the `across` column: it is −0.01 px in every row. The detector is
*exactly* on the microtubule axis; all disagreement is about **where along it**
the comet's position should be recorded. That is a definitional question, and
the table answers it — the peak convention costs the detector nothing, the tip
convention costs it a defensible 2 px of known bias, and the centroid convention
destroys recall by putting the truth outside the gate.

#### Scoring a plus-end estimate: `pred_position`

`mtrack.detect`'s steerable method emits its own plus-end estimate
(`tip_y_px`/`tip_x_px`) alongside the centroid, and `link(carry_columns=[...])`
carries it through to `Result.points`, so the tip is scoreable through the real
pipeline and not only off the raw detections table. Gap-filled points carry NaN
there — there is no detection behind an interpolated position, so a value would
be fabricated. Scoring that against the
ground-truth tip needs both sides moved together, or the score charges the
detector for a definitional offset of about one comet length that it did not
make. `pred_position` selects the predicted coordinate, and `"auto"` (the
default) pairs like with like — using the prediction's tip when the ground-truth
convention is `"tip"` and the column exists. `config.pred_position_used` records
what it chose.

`detect_spots(method="steerable", threshold_snr=8)` on `realistic_tirf`, all
1506 ground-truth points. Regenerate the table with
`scripts/method_snapshots.py`; the exact values are in
`examples/steerable_tip_scores.csv`.

| ground truth | predicted | recall | precision | RMSE | along median | across median |
|---|---|---|---|---|---|---|
| `as_recorded` (peak) | centroid | 0.552 | 0.582 | 2.17 px | −2.23 px | +0.01 px |
| `tip` | centroid (mismatched) | 0.164 | 0.173 | 2.28 px | −2.39 px | +0.02 px |
| **`tip`** | **tip** | **0.566** | **0.597** | **0.67 px = 71 nm** | **+0.09 px** | **−0.01 px** |

**The steerable plus-end estimate is close to unbiased: +0.09 px along-axis
(9 nm) and −0.01 px across.** The plus end is what growth rate and catastrophe
are defined on. This detector's *centroid* is −2.23 px from the peak where the
`dog` method's is at −0.75: where a detector puts its centroid is a per-method
property, which is a further argument for pairing conventions explicitly rather
than assuming one.

With `method="steerable"` the product pipeline carries the steerable
measurement columns automatically. Result-schema v1 writes and restores those
optional fields on both detections and track points, so a write/read boundary
cannot silently
change tip scoring back to centroids. The integrated regression runs
`track → write_result → read_result → score(position="tip")` and checks the
coordinate choice and finite error.

The detector also exports the two peak-to-half-height widths and their
normalised asymmetry. The tests assert that the canonical
`comet_halfmax_extent_px` is the exact sum of those components and equals the
deprecated `comet_length_px` alias. No pass/fail threshold is attached to the
asymmetry: the simulator validates arithmetic and direction on its own comet
model, but does not justify a universal biological confidence cutoff.

Measurement support has a separate fail-closed regression. A synthetic comet
whose photometry annulus remains inside the image but whose axial profile walk
leaves it is still detected and linkable, while its tip and profile widths are
null and its detection ID appears in
`params.detect.threshold_provenance.measurement_provenance`. A paired test
asserts that this receipt says `loaded` for a direct library call and
`analysis_preprocessed` for the product's analysis-image stage. Thus an edge
replication or preprocessing step cannot masquerade as raw, fully supported
photometry.

#### Choosing the detector: DoG by default, steerable for the plus end

`mtrack.track()`, `mtrack track` for both marker modes, and the connector run
the DoG detector unless told otherwise (`mtrack.cli.DEFAULT_METHOD`).

`scripts/detector_evidence.py` runs the shipped `mtrack.track` on every preset
at its canonical length and seeds 1, 7 and 20260724, and scores each run four
ways. `examples/detector_comparison.csv` holds every run and the means below.
`dog` scores the default against the recorded comet peak, as §5.3 does.
`steerable tip/tip` runs `method="steerable", coordinate_source="tip"` and
scores its plus end against the true plus end. `DoG RMSE (tip)` scores the DoG
centroid against the true plus end.

| preset | DoG F1 / IDF1 | DoG RMSE (peak) | DoG RMSE (tip) | steerable tip/tip F1 / IDF1 | steerable tip/tip RMSE | Δgrowth median DoG / steerable tip |
|---|---|---|---|---|---|---|
| easy | 0.911 / 0.900 | 0.59 px | 1.88 px | 0.629 / 0.625 | 0.52 px | −4.0 % / −2.3 % |
| realistic_tirf | 0.939 / 0.909 | 0.82 px | 1.93 px | 0.621 / 0.596 | 0.64 px | −3.8 % / −0.1 % |
| bleaching | 0.715 / 0.702 | 0.92 px | 2.02 px | 0.418 / 0.410 | 0.80 px | −2.2 % / +0.8 % |
| drifting | 0.951 / 0.939 | 0.76 px | 1.91 px | 0.638 / 0.629 | 0.56 px | −3.3 % / −2.3 % |
| crowded | 0.913 / 0.847 | 0.76 px | 1.87 px | 0.618 / 0.563 | 0.63 px | −2.8 % / +0.5 % |
| low_snr | 0.709 / 0.618 | 1.02 px | 1.93 px | 0.282 / 0.257 | 1.34 px | −4.3 % / −0.8 % |

DoG had the higher precision, recall, F1, MOTA and IDF1 on all 18 runs, against
the steerable detector scored at its centroid (`steerable` rows) and at its plus
end (`steerable_tip` rows). The steerable detector localises the plus end
better: 0.52–0.80 px RMSE on five presets, where the DoG centroid sits 1.9 px
behind the tip. Its plus-end growth rate was also less biased in the median,
−0.7 % averaged over the six presets against −3.4 % for DoG, and 0.0 % in the
mean.

Choose `method="steerable"` (`--method steerable`) with
`coordinate_source="tip"` when the plus-end position, comet length or
orientation is the measured quantity, and accept the lower recall: 0.59–0.66 of
DoG's on five presets and 0.41 of it on `low_snr`. `coordinate_source="tip"` is
refused for DoG and LoG, which report centroids only.

On real movies the default carries one known weakness. On `cil-40366-eb1`, an
LLC-PK1 EB1 movie with structured cytoplasmic background, DoG's automatic
threshold is the noise floor, 5.3, and keeps 43,707 detections in 93 frames,
many of them background texture; the steerable bank's floor, 8.8, keeps 23,423.
With a pixel size supplied, the run at DoG's automatic threshold withholds the
growth rate, and the result carries no `detection_count_threshold_dependent`
flag: the count's log-log slope there is 1.20. Set `threshold_snr` from
`mtrack suggest` and an overlay.

#### Comet length: naming the definition instead of quoting a ratio

A detector reporting a "comet length" has to pick a definition, and the
candidates differ by nearly a factor of two.
`synth.comet_profile_widths(params)` computes all of them from the same 1-D
PSF-convolved profile the renderer produces, so a reported figure can be checked
against the *right* quantity. For `realistic_tirf` (λ = 0.8 µm = 7.48 px,
PSF σ = 0.73 px):

| width | px | what it is |
|---|---|---|
| `decay_constant_px` | 7.48 | λ itself — the parameter that went in. Not directly measurable. |
| `fwhm_px` | 6.95 | rear + front half-maxima summed |
| **`hwhm_rear_px`** | **5.52** | peak → rearward half-maximum: the natural length of an asymmetric comet |
| `ln2_lambda_px` | 5.18 | `ln(2)·λ`, the same thing with no optics — the PSF-free limit |
| `hwhm_front_px` | 1.43 | peak → forward half-maximum: essentially just the PSF |

`score()` therefore reports the ratio against *every* candidate and names the
nearest in `comet_length_best_match`. That turns an uninterpretable "ratio 0.76"
into a statement: `detect_spots`' `comet_length_px` (median 5.43 px, IQR 2.24)
matches **`hwhm_rear_px` to within 1.6 %** — it is measuring the rearward
half-width, accurately, and the 0.73 against λ is fully explained by the
definitions rather than being an error. The forward side is PSF-limited at
1.43 px and carries no comet information, which is why a rearward half-width is
the sensible thing for a detector to report.

The measure does not follow the detector's own sampling window:
`comet_length_px` reads 5.43 / 5.48 / 5.46 px as the `elongation` filter
parameter goes 3 / 5 / 8, a spread of 0.05 px, and matches `hwhm_rear_px` at
0.984.

The ratios between these widths depend on `psf_sigma / comet_length`, so there
is no universal conversion factor; `comet_profile_widths` is computed per
parameter set for exactly that reason. Nothing here is asserted to be 1.0 — no
definition is the privileged one.

**The reference must include the detector's smoothing.** A detector measures the profile *after its own smoothing*, so a reference built
from the optical PSF alone is incomplete and the ratio drifts with the
detector's filter setting — it then describes the setting, not the comet:

| `detect_spots` `sigma_px` | 1.0 | 1.2 | 1.3 | 1.5 | 1.8 | drift |
|---|---|---|---|---|---|---|
| ratio vs `hwhm_rear_px` (optics only) | 0.946 | 0.964 | 0.982 | 1.004 | 1.042 | **0.096** |
| ratio vs `hwhm_rear_px` at `sqrt(psf² + filter²)` | 0.897 | 0.898 | 0.905 | 0.906 | 0.911 | **0.014** |

Passing `score(..., detector_smoothing_px=sigma)` adds the effective-sigma
reference, and the ratio becomes **0.90, flat to ±0.8 % across a filter sigma
range of 1.0–1.8**. That is a quotable constant; the optics-only figure is not.
It degrades beyond ~2.2, where the filter is 3× the optical PSF.

The filter sigma has to be supplied — it is deliberately **not** inferred from
the detections table's `sigma_px`. That column is a windowed second-moment
estimate whose window is itself sized from the filter sigma, so it carries both
the spot width and the filter and separates neither:

| requested filter sigma | 1.0 | 1.2 | 1.5 | 1.8 | 2.2 |
|---|---|---|---|---|---|
| median reported `sigma_px` | 0.85 | 1.20 | 1.22 | 1.64 | 2.13 |

It **partially** tracks, with plateaus — which is worse than a constant would be.
On the 1.2–1.5 plateau it looks unrelated to the filter; at 2.2 it looks like a
clean read of it. A spot check at either place misleads about the whole.

### 4.2 Tracking

**MOTA / MOTP** — Bernardin & Stiefelhagen, *EURASIP J. Image Video Process.*
2008:246309, eqs. 1–2:

```
MOTA = 1 - ( sum_t FN_t + FP_t + IDSW_t ) / sum_t GT_t
MOTP = sum(matched distances) / (number of matches)
```

MOTA is **unbounded below**: a tracker reporting many more objects than exist
scores negative, which is correct. `motp_px` is reported in the paper's distance
form (lower is better); `motp_normalised = 1 − MOTP/gate` is given separately
because some papers report that instead and the two point in opposite
directions.

An **identity switch** is recorded when a ground-truth object is matched to a
predicted id different from the last predicted id *it* was matched to, persisting
across frames in which it was unmatched. Note the consequence, asserted in
`test_merged_track_takes_both_targets`: a predicted track that abandons one
target and adopts a previously-untracked one records **no** switch, because
neither object's mapping *changed*. The error is charged entirely as misses. That
is a genuine blind spot in MOTA, and it is why IDF1 is also reported.

**IDF1** — Ristani et al., ECCVW 2016, §3.4. A *single global* one-to-one mapping
between ground-truth and predicted identities is chosen to minimise the number of
mis-assigned detections. With `a_ij` the number of frames in which ground truth
`i` and prediction `j` lie within the match radius of each other, pairing them
costs `(|GT_i| − a_ij) + (|PR_j| − a_ij)`; leaving `i` unpaired costs `|GT_i|`;
leaving `j` unpaired costs `|PR_j|`. Then

```
IDP  = IDTP / (IDTP + IDFP)
IDR  = IDTP / (IDTP + IDFN)
IDF1 = 2 IDTP / (2 IDTP + IDFP + IDFN)
```

Unlike MOTA, IDF1 penalises a long-lasting identity error in proportion to how
long it lasts — the failure mode that ruins a growth-rate histogram.

`a_ij` counts every in-gate frame, including frames where the CLEAR-MOT
assignment above paired `i` with another prediction. The frame-by-frame choice
is MOTA's; IDF1 matches whole trajectories and must not inherit it. Two truth
objects at x = 0 and x = 2, with predictions A and B at x = 0.9 and 1.1 in
frame 0 and at 2 and 0 in frame 1 (gate 1.2 px), give IDF1 1.0 (A follows truth
1, B follows truth 0, every frame in gate). Counting only the CLEAR-MOT pairs
gives 0.5. MOTA is 0.5 under both, for its two switches.
`test_idf1_counts_every_in_gate_frame_not_only_the_clear_mot_pairs` pins the
example.

**Against a truth with unreviewed tracks**, MOTA, IDF1, IDP, `track_purity`,
`track_purity_median` and `false_positive_tracks` are withheld (NaN, or `null`
for the count), and `tracking_scope` says `withheld_incomplete_truth`. Each of
them counts an unmatched prediction as an error, and when coverage says some
real tracks were never reviewed, an unmatched prediction may be one of them.
One reviewed track plus one unreviewed real track, both found, would otherwise
score MOTA 0 and IDF1 2/3 where the complete truth gives 1 and 1. No
reviewed-frames version is offered, unlike `precision`: an identity can cross
the edge of the reviewed frames, so restricting frames does not give a clean
population for identity metrics. IDR, target effectiveness, switches and the
coverage classes stay: each is counted over the truth tracks, so its
population and denominator are truth-side and an unmatched prediction does not
count against it, while its numerator still depends
on the predictions and their correspondence (IDR is IDTP / N_GT, 0 with no
predictions). `tracking_scope` is
`whole_movie` otherwise, including when coverage is absent.

**Structure metrics:**

| metric | definition | good |
|---|---|---|
| `track_purity` | `sum_j max_i m_ij / sum_j \|PR_j\|`, length-weighted over predicted tracks, with `m_ij` the CLEAR-MOT match count (not IDF1's `a_ij`). Unmatched points count against it. | > 0.9 |
| `target_effectiveness` | `sum_i max_j m_ij / sum_i \|GT_i\|` (Wu & Nevatia, WACV 2006) | > 0.9 |
| `fragments_per_gt_track` | mean number of *distinct* predicted ids that ever match a ground-truth track | → 1.0 |
| `fragmentations` | `FM`: tracked → untracked → tracked transitions, counted **over the frames in which the target exists** | → 0 |
| `mostly_tracked` / `partially_tracked` / `mostly_lost` | ground-truth tracks with matched coverage ≥ 0.8 / between / ≤ 0.2 (Li et al., CVPR 2009) | most MT |
| `missed_gt_tracks` | ground-truth tracks with zero matched points | 0 |
| `false_positive_tracks` | predicted tracks with zero matched points | 0 |

`fragments_per_gt_track` and `fragmentations` are different quantities and are
deliberately reported separately: the first counts identity changes, the second
counts interruptions of coverage. A track split cleanly in two scores 2 and 0; a
track with a two-frame hole scores 1 and 1. Both are asserted on hand-computed
fixtures in `test_validate.py`.

### 4.3 Biology — the level that decides whether a result is right

A tracker can post a fine MOTA and still get the biology wrong. These are the
numbers that would appear in a paper.

**Growth-rate distribution.** `growth_rate_est` vs `growth_rate_true`: mean, sd,
median, n, the relative error of each, and the two-sample
Kolmogorov–Smirnov statistic (`scipy.stats.ks_2samp`) between the estimated and
true samples. The KS statistic is the right summary because a tracker can match
the mean while badly distorting the shape — over-segmentation cuts long episodes
into short ones and yields a spuriously wide distribution with the correct
centre. `test_ks_statistic_detects_a_distorted_distribution` verifies it catches
exactly that. `sd` is the sample standard deviation; with fewer than two values
it is NaN, because one rate has no measured spread and 0 would claim a perfectly
reproducible one. The simulator's truth summaries follow the same rule.

`growth_rate_ks_pvalue` is always NaN, with
`growth_rate_ks_pvalue_status: "withheld_samples_not_independent"`. The KS test
assumes two independent samples of independent observations. These two samples
describe the same movie, segments from one microtubule are related, and the two
sides are selected differently, so no valid null exists for the p-value.
Repeating every value of `[1, 2, 3, 4]` and `[2, 3, 4, 5]` 100 times leaves the
statistic at 0.25 and moves the nominal p-value from 1.0 to 2 × 10⁻¹¹ without
adding any independent evidence. The benchmark gates the statistic, never the
p-value.

The estimate comes from the best scientifically valid source, and the source is
reported in `growth_rate_source`: a `segments` table from `mtrack.dynamics` if
the result was segmented, otherwise a linear fit to the raw coordinates. These
results have an empty growth sample (source `segments`, `n` 0, mean and median
NaN):

- a non-empty segment table with no growth segment;
- an empty table whose result records `measurement_contract.dynamics_status`
  as `completed_no_segments` or `measured` (the second when curation removed
  every segmented track);
- an empty table with no measurement contract whose `mtrack_dynamics`
  metadata, in `segments.attrs` or its copy in `params.dynamics`, was written
  by `segment_tracks`: every return of that function records
  `n_tracks_segmented`. This is a `Result` built in Python from
  `segment_tracks` output.

A whole-track fit there would score a rate that segmentation declined to
report. Ten points advancing 0.1 px/frame (0.3 µm/min at 0.1 µm/px and
2 s/frame) are one pause phase; a whole-track fit would score them as a growth
sample of 0.3 µm/min. Four points 10 px apart under a ten-point phase minimum
give `segment_tracks` no segment; wrapped in a `Result`, a whole-track fit would
score them as one growth rate of 30 µm/min. An empty table with none of these markers, a
`withheld` or `disabled` status, or the stale block curation keeps with
`status: "skipped"` is fitted from the points. The validator never
uses `track_stats.mean_speed_um_min`: that field is accumulated path length over
duration, retained for geometry/QC, and is positively biased by localisation
noise.

The segmentation boundary itself has adversarial arithmetic coverage. Two
three-point phases share their transition sample, so five points must recover
two two-interval rates rather than be rejected by a disjoint half-open DP as if
six points were required. `test_two_interval_phases_share_the_breakpoint_without_rate_bias`
pins +15/−30 µm/min exactly. A rapid 1 µm sawtooth whose one-interval phases are
below that admissibility limit is deliberately not assigned an exact zero:
`test_all_pause_summary_distinguishes_stationary_from_unresolved_motion` checks
that its percent time and dynamicity are null, while an actually stationary
control retains the operational 0/100/0 and zero result. The separate
`test_sampling_collapse_is_detected_before_the_event_numerator` samples a known
3/min alternating trace at 10 s (exact recovery with an independently supplied
localisation precision) and 15 s (zero retained events, phase-time inversion).
It also runs the 15 s trace through the full default path, where transitions
inflate the same-trajectory second-difference noise estimate. The test verifies
that this circular estimate cannot silence phase-scale raw reversals when the
numerator-only ceiling comparison has no rate left to inspect. A straight noisy
track is the negative control: ordinary localisation noise does not raise the
diagnostic.

`test_dynamics_edge_cases.py` checks five additional boundaries. Rejecting the
only track with a backward gap leaves the scoped gap count and reappearance
rates null, whether the rejected rows are kept or dropped; the source metadata
stays unchanged. With at least three second-difference residuals, a zero MAD
uses the existing 0.02 px noise floor instead of motion in first differences:
an exact 13-point trace recovers 15 µm/min growth, 30 µm/min shrinkage, 7.5
catastrophes/min and one-third pause time. First differences remain the fallback
when too few residuals exist; a long trace with known nonzero localisation noise
must retain that scale. Rejecting a clean neighbour preserves the fit-noise
parameter and withholding of collapsed growth, including after JSON reopen.
Lost reversals inside the samples used to fit a growth slope withhold the
population rate in both marker modes when at least 5% of growth fits are
affected, or when fewer than 20 growth fits exist and any is affected. A
median tolerates a small contaminated share; below the threshold the rate
remains usable with a caveat that reports affected and total fit counts.
Tests cover both sides of 5%, small populations, and simulated comet tracks
with a few percent of zigzag fits. The capped single-track cases remain
withheld with segment caps of one, two and three. A
resolved boundary and reversals confined to another track or shrinkage fit
leave clean growth usable. Collapse diagnostics missing from a saved result are
reconstructed from its points and segments, including saved results with the
boolean but no counts; missing reconstruction evidence withholds growth.
Shifting frame numbers by 100,000,000 or 2⁵² preserves segment bounds relative
to the origin, rates and phase shares on regular and uneven frame grids:
both partition prefix sums and segment finishing use centred working time.
A zero slope is pause even when all pause thresholds are zero, leaving no
shrink exposure for a rescue-rate bound. Nonzero speeds and displacements
exactly equal to their thresholds still qualify as directional motion.

**Three estimators, and why the default is `linear_fit`:**

| method | definition | behaviour |
|---|---|---|
| `linear_fit` (default) | least-squares line through `y(t)` and `x(t)`, speed = `hypot(dy/dt, dx/dt)` | maximum-likelihood for constant-velocity motion with isotropic Gaussian error; uses every point; each slope is unbiased, but their norm reads high when noise is large against the motion (below) |
| `displacement` | start-to-end distance / elapsed time | robust; discards interior points; slightly low on a curved path |
| `path_length` | summed step lengths / elapsed time | **biased upward** by roughly `sqrt(1 + 4 sigma^2 / s^2)` — 12 % at σ = 1 px, s = 4 px, and far worse once mislinking adds spurious jumps |

The `linear_fit` speed is a length, and under this noise model noise in the two
slopes adds length in expectation (the norm is convex), not in every
realisation: true slopes (3, 0) with slope errors (−1, 0) give a speed of 2,
below 3. For a stationary track with per-point error σ and frame offsets `f`, the
fitted speed averages `σ·sqrt(π / (2·Σ(f − f̄)²))` px/frame, not 0: 0.56 px/frame
for four frames at σ = 1 px, or 1.68 µm/min at 0.1 µm/px and 2 s/frame. A
50,000-track simulation of that case gave 0.560. The bias falls as the true
displacement grows against the noise, so long, fast comets are barely affected
and short, slow ones are. It is far smaller than `path_length`'s, which is why
`linear_fit` stays the default.

All three are computed on every benchmark row, and their ratio
`path_length_inflation` is a cheap, sensitive diagnostic. On perfect ground truth
it is **0.997** across all six presets — confirming `path_length` is unbiased on
noise-free data. On tracker output it reads 1.01 to 1.08 for the low-level
adapter and 1.01 to 1.16 for the product path; that excess is localisation noise
plus mislinking, not method.

**Comet disappearance rate and catastrophe frequency.** Comet disappearance rate: comets that stop
being tracked, per minute of growth after a comet's fifth detection (the track minimum). It rises with catastrophe frequency and also counts
comets that leave the focal plane or dim.

`comet_disappearance_freq_per_min_est` counts tracks whose growth ends before
the movie-end window, over the risk set: the growth time after each kept track
reaches the track minimum (SCIENCE §2.8). Tracks still alive in the final frame are right-censored: their time counts, their
unobserved ending does not.

This quantity estimates the observed *growth termination* rate, subject to
finite-movie censoring. A comet can vanish at catastrophe, when the plus end
pauses, when it leaves the field or focal plane, or when the detector loses it.
The estimate does not provide a guaranteed bound on catastrophe frequency. The
scorer reports it against both reference quantities:

- `growth_termination_rel_err` — against the quantity a comet tracker can
  actually measure. **On perfect ground truth this is +17.5 % to +26.7 %**
  (§5.1). On tracker output it runs from +39 % to +114 % on the committed
  product benchmark (`biology_growth_termination_rel_err` in
  `examples/product_benchmark/benchmark_results_product.csv`), so on these
  presets the estimator reads growth termination high even on perfect tracks,
  and higher on tracker output (§5.3).
- `catastrophe_freq_rel_err_if_reported_as_such` — against the underlying
  biological parameter a reader will assume the number means. **On perfect
  ground truth this is +148 % to +311 %.**

That gap is not tracker error. It is the method's ceiling, and no improvement to
`detect.py` or `link.py` will close it. It is why `CONTRACT.md` defines the
`segments_from_comets` flag and why that flag must accompany every reported
catastrophe frequency.

### 4.4 Scoring the contract's bracketed catastrophe frequency

`docs/CONTRACT.md` emits `summary.catastrophe_freq_per_min` as an operational
pair in a **bracket**
`{upper, lower, point, excluding_border_terminations, calibration_ratio}` rather
than a single number. The field names encode the expected bias directions, but
coverage is measured rather than assumed and no universal correction factor
exists. When the pair is ordered, `score()` picks it up automatically and judges
the interval on the two things that make one useful:

| metric | definition | good |
|---|---|---|
| `bracket_inverted` | is `lower > upper`, making the pair two estimates rather than an interval? | `False` |
| `bracket_covers_truth` | is the true `catastrophe_freq_per_min` inside `[lower, upper]`? | `True` |
| `bracket_width_ratio` | `(upper − lower) / true` | as small as possible |
| `bracket_lower_rel_err`, `bracket_upper_rel_err` | signed error of each bound | — |
| `bracket_excluding_border_rel_err` | error of the third estimator, against the matching truth | — |

Coverage alone is not a pass: `[0, 100 × true]` covers everything and is
worthless, which is why width is reported beside it and asserted in
`test_bracketed_catastrophe_frequency_is_scored_for_coverage_and_width`.
When `lower > upper`, coverage and width are `null`, because the contract says
the pair is not an interval; the signed error of each operational estimate
remains available.

The ground truth supplies the three relevant target quantities, so each
estimate is scored against the right thing rather than against a single number:

| `truth_dynamics` key | meaning | `realistic_tirf` |
|---|---|---|
| `growth_termination_freq_per_min` | every growth episode end, any cause — the permissive estimator's target | 2.358 /min |
| `growth_termination_freq_excluding_border_per_min` | excluding ends forced by the field edge or length cap | 0.991 /min |
| `catastrophe_freq_per_min` | spontaneous catastrophe only — the biological parameter | 0.832 /min |
| `termination_over_catastrophe_ratio` | ratio of the first to the last | 2.833 |

`transition_counts` — the full 3×3 matrix the contract requires — is also
provided as exact truth and scored (`transition_abs_err`, `transition_rel_err`,
plus the individual `growth→shrink`, `growth→pause` and `shrink→growth` cells).
A comet-mode result reports `transition_counts` as null, because comets cannot
show those transitions; its estimates and errors are then NaN, and the true
counts are still reported.
Diagonals are structurally zero, and
`test_true_transition_counts_are_a_consistent_3x3` checks the matrix against the
episode sequence it was derived from (total transitions = total episodes − one
terminal episode per microtubule).

### 4.5 The calibration ratio

The contract's `calibration_ratio` field must come from synthetic ground truth
and must **not** be published as a universal constant. It sits beside `upper`,
so it is measured on `upper`: the pipeline's own
`summary.catastrophe_freq_per_min.upper`, or, for a tracker that does not run
dynamics, the same estimator computed from its points. It is not the
whole-track disappearance rate `score()` reports as
`comet_disappearance_freq_per_min_est`. `validate` provides it:

```python
from mtrack import validate

validate.catastrophe_calibration_ratio(
    preset="realistic_tirf",
    pipeline=validate.baseline_pipeline,
    seeds=(0, 1),
    sim_overrides={"n_frames": 40},
)
# -> {"calibration_ratio": ..., "calibration_ratio_sd": ...,
#     "ideal_ratio": ..., "ideal_ratio_sd": ..., "per_seed": [...], "warning": ...}
```

Both `_sd` fields are sample standard deviations over seeds, NaN with fewer than
two usable seeds.

It returns **two** ratios, and the split is the point:

- `ideal_ratio` — the same `upper` estimator applied to the ground-truth points.
  This is what the *method* imposes even with flawless tracking. It cannot be
  tuned away.
- `calibration_ratio` — `upper` from the real pipeline. The gap between the two
  is tracker error.

The ratio depends on optics, comet density, tracker settings **and movie length**
(shorter movies censor more episodes). Measured for the baseline pipeline on
`realistic_tirf` at 40 frames over 2 seeds, with the snippet above:
`calibration_ratio` 5.09 ± 1.56, `ideal_ratio` 3.52 ± 0.81. Both the large value and the large spread are the
argument against a universal factor. Report it with its acquisition parameters
attached, or not at all.

---

## 5. Results

### 5.1 The ceiling: ground truth scored against itself

Establishes what a *perfect* tracker would score, so any number below can be read
against a real limit rather than against 1.0.

Regenerated by:

```bash
PYTHONPATH=python/src .venv/bin/python scripts/truth_ceiling.py
```

That script scores each preset's ground truth against itself —
`validate.score(gt.points, gt)`, no detector and no linker in the path — and
prints this table plus the ranges over it that §4.3 and §5.6 quote. There is no
`--pipeline truth` in `scripts/benchmark.py`; this is the only command that
produces these rows.

| preset | F1 | MOTA | IDF1 | RMSE nm | growth est / true (µm/min) | Δgrowth | KS | f_disappear est / true term | Δterm | overclaim if called f_cat |
|---|---|---|---|---|---|---|---|---|---|---|
| easy | 1.000 | 1.000 | 1.000 | 0.0 | 14.40 / 14.36 | +0.3 % | 0.133 | 2.89 / 2.28 | +26.7 % | **+168 %** |
| realistic_tirf | 1.000 | 1.000 | 1.000 | 0.0 | 15.02 / 15.09 | −0.5 % | 0.040 | 2.77 / 2.36 | +17.5 % | **+233 %** |
| bleaching | 1.000 | 1.000 | 1.000 | 0.0 | 14.75 / 14.80 | −0.3 % | 0.041 | 2.48 / 2.06 | +20.3 % | **+195 %** |
| drifting | 1.000 | 1.000 | 1.000 | 0.0 | 14.48 / 14.50 | −0.2 % | 0.048 | 2.15 / 1.77 | +21.7 % | **+187 %** |
| crowded | 1.000 | 1.000 | 1.000 | 0.0 | 14.90 / 15.00 | −0.7 % | 0.023 | 2.87 / 2.34 | +22.6 % | **+311 %** |
| low_snr | 1.000 | 1.000 | 1.000 | 0.0 | 15.44 / 15.55 | −0.7 % | 0.040 | 2.56 / 2.08 | +22.8 % | **+148 %** |

The disappearance estimate counts comet endings over the risk set, the growth
time after the track minimum (SCIENCE §2.8), so on perfect tracks it reads
17.5-26.7 % above the true termination rate.

The detection and tracking metrics are exactly 1.0 and RMSE is exactly 0, as they
must be. Growth rate is recovered to within 0.7 %. The KS ceiling is 0.02–0.13
rather than 0 because tracks shorter than `min_track_points=3` are excluded from
the biology block, so the estimator sees a subset of episodes.

### 5.2 The presets

| preset | frames | size | MTs | SNR | what it tests |
|---|---|---|---|---|---|
| `easy` | 60 | 160² | 6 | 15 | Sanity floor: sparse, straight, flat field, no drift or bleaching, exponential catastrophe. If a tracker fails here it is broken, not mistuned. |
| `realistic_tirf` | 120 | 256² | 20 | 6 | The working reference. Gamma catastrophe (k=3), curvature 0.03 rad/µm, pauses, 4 % lattice signal, 15 % uneven illumination, slow bleach (τ=400), sub-pixel drift. |
| `crowded` | 120 | 256² | 90 | 6 | Density: comet spacing comparable to the linking distance. |
| `low_snr` | 120 | 256² | 20 | 2.5 | Photon-limited. Where detection thresholds start costing recall. |
| `drifting` | 120 | 256² | 20 | 6 | 0.31 px/frame net stage drift plus a random walk; ~37 px total excursion. |
| `bleaching` | 120 | 256² | 20 | 9 | Starts at SNR 9, decays with τ = 45 frames, ends near SNR 1. |

Shared: 107 nm pixels, 2 s frames, growth 15 ± 4 µm/min, shrink 30 ± 8 µm/min,
f_cat 0.8–1.2 /min, f_rescue 0.5–0.6 /min, comet decay length 0.8–0.9 µm,
NA 1.45 at 520 nm (PSF σ = 0.73 px), background 80–150 photons, read noise 2 e⁻,
offset 100 ADU, uint16.

Every benchmark row below is scored from dynamics segments, so
`growth_rate_source` is `segments` and the biology numbers measure the dynamics
stage rather than a coordinate fallback. The product rows (§5.3) keep the
segments `mtrack.cli.track` produced, with the linker's own gap limit. The
adapter and floor rows (§5.4, §5.5) are segmented by the harness with
`mtrack.dynamics.segment_tracks(..., comet_mode=True)`. `--no-dynamics` scores
from raw coordinates instead.

### 5.3 `mtrack.cli.track` — the shipped product path

This is the call `mtrack track MOVIE`, `mtrack.track(movie)` and a connector
run that names no detector all make: DoG detection (`mtrack.cli.DEFAULT_METHOD`)
in comet mode with every other default. The benchmark calls `track(movie)`
with no arguments, and `test_product_gate_runs_exactly_the_default_command_line_call`
checks that every value the command line forwards equals the library default.

Generated by:

```bash
PYTHONPATH=python/src .venv/bin/python scripts/benchmark.py \
  --pipeline product --update-snapshot
```

> **This table is a deterministic snapshot.** `mtrack.synth` is
> bit-identical run to run and the product path is deterministic within a
> process, so any change in these numbers is a change in the shipped workflow,
> not in the harness. Re-run the command above to regenerate.
> `examples/product_benchmark/benchmark_results_product.csv` is the checked-in
> snapshot written by that command.

| preset | prec | recall | F1 | RMSE nm | MOTA | IDF1 | IDSW | purity | Δgrowth | KS | infl |
|---|---|---|---|---|---|---|---|---|---|---|---|
| easy | 0.886 | 0.911 | 0.898 | 63.7 | +0.777 | 0.866 | 4 | 0.870 | −0.6 % | 0.14 | 1.03 |
| realistic_tirf | 0.947 | 0.918 | 0.932 | 88.7 | +0.863 | 0.915 | 5 | 0.942 | −2.9 % | 0.07 | 1.01 |
| bleaching | 0.980 | 0.569 | 0.720 | 87.5 | +0.555 | 0.690 | 5 | 0.971 | −3.1 % | 0.11 | 1.02 |
| drifting | 0.981 | 0.963 | 0.972 | 76.3 | +0.944 | 0.961 | 1 | 0.977 | −1.4 % | 0.08 | 1.01 |
| crowded | 0.908 | 0.906 | 0.907 | 79.3 | +0.805 | 0.854 | 63 | 0.873 | −3.6 % | 0.08 | 1.08 |
| low_snr | 0.939 | 0.565 | 0.706 | 111.9 | +0.518 | 0.614 | 16 | 0.864 | −0.8 % | 0.08 | 1.16 |

The CSV also holds the comet disappearance rate
(`biology_comet_disappearance_freq_per_min_est`), which this table does not
print. Counted over the risk set, it reads 39 % to 114 % above the simulator's
growth-ending rate on the six presets (`biology_growth_termination_rel_err`:
+39 % on `realistic_tirf`, +114 % on `low_snr`). Events over all tracked
growth time (`biology_comet_disappearance_freq_per_min_all_tracked_time`) read
−5 % to +20 % on the same tracks. That agreement holds without the tracker: on
the simulator's true tracks, through the same code, the all-tracked-time figure
reads −1 % to +10 % and the risk-set figure +26 % to +38 %. The presets'
growth-ending rate rises with comet age, from 0.3 to 1.0 per min in a comet's
first 8 s to a peak of 4.7 to 6.7 per min, which reads high in the risk-set
figure (SCIENCE §2.8) and is offset in the all-tracked-time figure by its
immortal-time bias. The tracker's own endings then multiply the risk-set figure
by 1.05 to 1.64 and the all-tracked-time figure by 0.91 to 1.16. Read this
column as a disappearance rate, not as the growth-ending rate. The CSV's KS
p-value column is empty (§4.3).

This path adds Gaussian-background preprocessing, automatic detection-parameter
selection, calibration-aware linking, and a five-real-detection minimum track
length to the direct adapter in §5.4. Interpolated gap rows remain visible for
display and auditing, but cannot make a short track eligible for filtering or
dynamics. See `research/PIPELINE_DIVERGENCE.md` for the full mechanism and gate
ablation.

The difference is not a uniform improvement. Relative to §5.4,
`realistic_tirf` and `drifting` improve in IDF1 and purity, although switch
counts do not improve uniformly; `crowded` and `low_snr` have worse IDF1, MOTA,
and recall. In the three-seed stability panel, product recall was lower in all
18 paired movies. The directions of the other metrics depend on the preset, so
these measurements do not support a global claim that either path is more
accurate.

#### Growth rate across seeds and movie lengths

The default pipeline reports growth rates a few percent low. One seed cannot
show that, so `scripts/detector_evidence.py` also writes
`examples/growth_rate_bias.csv`: the default on `easy` and `realistic_tirf` at
30, 60 and 120 frames, seeds 1, 7 and 20260724, comparing the recovered median
growth rate with the realised truth median of the same movie.

| preset | frames | tracks analysed (mean) | Δgrowth median, mean of 3 seeds | runs low |
|---|---|---|---|---|
| easy | 30 | 11 | −4.9 % | 3 of 3 |
| easy | 60 | 22 | −4.0 % | 3 of 3 |
| easy | 120 | 40 | −2.1 % | 3 of 3 |
| realistic_tirf | 30 | 28 | −1.0 % | 2 of 3 |
| realistic_tirf | 60 | 51 | −0.8 % | 3 of 3 |
| realistic_tirf | 120 | 97 | −3.8 % | 2 of 3 |

The median came out low in 16 of 18 runs, by 2.8 % on average (−3.6 % on
`easy`, −1.9 % on `realistic_tirf`); single runs ranged from −9.2 % to +0.2 %.
More tracks did not remove the bias. The three runs resting on 11 tracks
erred by −3.0 % to −6.6 %, and the three resting on 81–109 tracks by +0.1 % to
−8.8 %. The next subsection gives the measured bias of the median against
each truth, which grows with the comet's step per frame from about 0 to −6 %
(all-episode truth). A recovered median reads about 3 % low, with a
seed-to-seed spread of several percent at any track count from 10 to 100; a longer movie does not
average it away. Segmenting the perfect ground-truth tracks of the same 18
movies (the §5.6 snippet, with `synth.preset_params` set to each preset,
length and seed) gives a median error of −1.3 % on average (−3.4 % to +0.5 %, low in 14 of 18).
That figure is not the segmenter's share of the product bias: it splits into
episode selection (−0.6), the peak coordinate's lag while a comet appears
(−0.56) and double counting (−0.1), and the double counting needs noiseless
input (§5.6).

#### Growth-rate and termination-rate estimators

SCIENCE §2.8 defines both estimators. 124 simulated movies (`realistic_tirf`,
one knob changed per condition, 8-12 seeds, seeds 2000+) were tracked and the
growth-rate median scored against three truths, each from every simulated
episode: *all* is the median of all growth-episode rates, *visible* the median
of episodes covering at least five frames, *time* the duration-weighted median
of all episodes. Mean error ± SE over seeds, in percent:

| condition | step px/frame | median vs visible | median vs all | time-weighted vs time | short pieces |
|---|---|---|---|---|---|
| neuron-like, 21 µm/min, 1 s, 0.147 µm/px | 2.4 | −0.4 ± 0.5 | −0.6 ± 0.4 | −0.7 ± 0.4 | 3.6 % |
| 15 µm/min, 1 s | 2.3 | −0.3 ± 0.4 | −0.0 ± 0.5 | −0.6 ± 0.4 | 4.6 % |
| 8 µm/min, 2 s | 2.5 | −1.3 ± 0.5 | −1.3 ± 0.6 | −0.6 ± 0.8 | 4.0 % |
| 15 µm/min, 2 s (preset) | 4.7 | −1.6 ± 0.4 | −2.7 ± 0.6 | −1.5 ± 0.4 | 5.4 % |
| SNR 3 | 4.7 | −0.3 ± 0.8 | −1.4 ± 1.0 | −0.5 ± 1.0 | 5.6 % |
| 60 microtubules | 4.7 | −1.0 ± 0.3 | −1.9 ± 0.3 | −1.8 ± 0.4 | 7.4 % |
| exponential catastrophe, 2 s | 4.7 | −2.6 ± 0.6 | −3.7 ± 1.0 | −2.6 ± 0.6 | 4.5 % |
| 25 µm/min, 2 s | 7.8 | −1.8 ± 0.6 | −4.4 ± 1.1 | −3.5 ± 1.0 | 4.6 % |
| 15 µm/min, 4 s | 9.3 | −0.9 ± 0.6 | −4.0 ± 0.9 | −2.6 ± 0.6 | 9.5 % |
| exponential, 4 s | 9.3 | −1.5 ± 0.7 | −5.6 ± 0.9 | −3.7 ± 0.7 | 11.6 % |
| exponential, 5 µm/min, 10 s | 7.8 | −3.4 ± 0.9 | −6.1 ± 1.2 | −5.1 ± 0.9 | 15.9 % |

The step dependence in SCIENCE §5.4 (about −0.9 % per px of step against all
episodes) has two parts. Most of it is which episodes exist to be measured:
episodes seen in fewer than five frames are faster in this simulator (an
episode that ends at the field edge ends sooner when faster). Leaving out the
3-4 point pieces removes most of the rest. What remains, −0.3 to −2.6 % at
1-4 s (−3.4 % at 10 s), is per-segment error that grows with the frame
interval, not with path length: the same condition at 1 s gives −0.3 %. Read
the median against the visible truth as 0 to 3 % low, and state the frame
interval: movies at different intervals estimate different populations.

The comet disappearance rate's estimator, on comets sampled directly (exponential or
gamma lifetimes, kept with five detections, 5 seeds of about 3,000 tracks;
`compute_summary` on hand-built segments), counted over the risk set and, for
comparison, as events over all growth time:

| true rate, Δt | clock | risk set | events over all growth time |
|---|---|---|---|
| 1.2/min, 2 s | exponential | +1.4 % | −13.4 % |
| 1.2/min, 4 s | exponential | −0.1 % | −23.9 % |
| 1.2/min, 10 s | exponential | +2.4 % | −41.6 % |
| 4/min, 1 s | exponential | +1.2 % | −20.1 % |
| 6/min, 1 s | exponential | +1.0 % | −27.1 % |
| 1.2/min, 2 s | gamma, shape 3 | +19.6 % | −0.0 % |
| 1.2/min, 4 s | gamma, shape 3 | +37.6 % | −2.8 % |
| 1.2/min, 10 s | gamma, shape 3 | +82.2 % | −21.5 % |

Through the full pipeline on the same movies, against the simulator's
growth-termination rate (every growth ending over all growth time), `upper`
reads +19 % (exponential, 2 s), +12 % (exponential, 4 s), −8 % (exponential,
10 s) and +36 % on the preset, whose gamma clock ages. The excess at constant
hazard is endings the tracker makes (fragmented tracks).
`excluding_border_terminations` reads much higher than its truth on every
condition (+8 % to +314 %): a comet that leaves the field is classified by its
last detection, which at 5-9 px steps often lies outside the 5 px band, so many
exits are counted as interior endings.

On the recorded simulated demo (`realistic_tirf` seed 2) the median reads
14.30 µm/min against a visible truth of 14.56 (all episodes 14.98) and `upper`
3.30/min against a termination truth of 2.36. The scorer (`validate`) applies
the same left truncation and movie-end window and reports
`growth_rate_median_rel_err_vs_visible` beside the all-episode error.

#### Pause share in comet mode

Over six presets and seeds 1–11 and 20260724 (72 movies), the product path
reports a mean pause share of 2.26 % of tracked comet time; seeds 1, 7 and
20260724 alone give 2.74 %. The simulator draws no comet during a pause, so the
true share is 0.04 %, and the ground truth of seeds 1, 7 and 20260724 holds 0 s
of pause in 73,162 s of comet time. `compute_summary` leaves fitted backward
intervals out of both shares of `percent_time`; the backward time stays in
`dynamics.time_backward_comet_min`. `docs/SCIENCE.md` §2.3 measures what a
mislinked opening block costs growth rates and `upper` when it sets a track's
orientation, the reason comet mode orients by net displacement.

#### Pauses at labelled-tip reversals

The change-point search gives the transition sample to both phases. When a
reversal falls between two samples, that sample lies on only one of the two
lines, and a three-point bridge between them can fit better than any
two-phase split; the bridge moves less than 0.5 µm and would classify as
pause. For labelled tips under the change-point method, `mtrack.dynamics`
therefore takes two more steps. It fits each rate without a boundary sample
shared with a neighbour, while `min_segment_frames` observations remain. After
merging like neighbours, it replaces a pause between growth and shrink by the
crossing of its two neighbouring lines when that hinge fits the pause's
samples within one change-point penalty. The lines and the fit use measured
samples only, and the penalty is the noise-scale one the search starts with,
whatever `max_segments` is. Comet mode and `method="velocity"` take neither
step.

Measured through `segment_tracks(comet_mode=False, growth_direction_yx=...)` and
`compute_summary`. The tracks are straight, at 0.107 µm/px and 2 s per frame,
with growth drawn from 15 ± 4 µm/min, shrinkage from 30 ± 8 µm/min and the
reversal at a uniform sub-frame offset; 2,000 tracks per row, 40 per call. A
pause counts when it lies between growth and shrinkage within one frame of the
true transition. Errors are one standard error.

| tracks | noise | pause at the transition |
|---|---|---|
| growth then shrinkage | 20 nm | 0.05 ± 0.05 % |
| growth then shrinkage | 80 nm | 0.30 ± 0.12 % |
| shrinkage then growth (rescue) | 20 nm | 0.15 ± 0.09 % |
| shrinkage then growth (rescue) | 80 nm | 0.40 ± 0.14 % |
| a real 4 s pause at the catastrophe | 20 nm | 95.3 ± 0.5 % |
| a real 4 s pause at the catastrophe | 80 nm | 83.7 ± 0.8 % |
| a real 6 s pause at the catastrophe | 80 nm | 94.3 ± 0.5 % |
| a real 8 s pause at the catastrophe | 80 nm | 97.6 ± 0.3 % |
| a real 4 s pause at the rescue | 80 nm | 79.4 ± 0.9 % |

Every catastrophe and rescue is counted. Four seconds is two intervals, the
shortest phase the segmenter can report; a 2 s pause is shorter than that
minimum and is reported in 6.8 % of tracks. Over these rows the mean error of
the fitted growth rates is −0.2 to 0.0 %, and that of the shrinkage rates −0.3
to 0.0 %.

With slow neighbours (growth 5 ± 1 and shrinkage 10 ± 2 µm/min, 800 tracks
per row), pauses at reversals with no pause read 0.9 % at 20 nm and 2.5 % at
80 nm, and real pauses at 80 nm are kept in 37.6 % of tracks (4 s) and 80.3 %
(6 s).

At 1, 3 and 5 s per frame (1,000 tracks per row, 20 nm), pauses at reversals
with no pause read 0.2, 0.0 and 0.0 %. A real 4 s pause at 80 nm is kept in
28.2 % of tracks at 3 s per frame and in 96.2 % at 1 s per frame.

On tip tracks sampled from the simulator's own state machine
(`synth._build_microtubules`, 40 microtubules × 150 frames × 25 seeds, 20 nm
noise, no pauses), the pause share is 0.73 ± 0.04 % of track time, the error of
the growth-rate median −1.1 ± 0.3 %, and that of the shrink-rate median
−5.1 ± 0.4 %. Catastrophes number 5,107 and rescues 5,054, of 5,802 and 5,733
in the truth. At 80 nm, and with pauses at 0.5 per minute, the excess pause
share is 0.5–0.7 points.

The next table shows what a population reads. Each track grows for about
40 s, stops for 4–12 s with the probability in the second column, then
shrinks for about 30 s; 2,000 tracks per row at 2 s per frame. The number in
brackets counts the reported pauses that sit on a simulated stop.

| speeds, noise | stops per reversal | true stops | reported pauses | true pause share | reported pause share |
|---|---|---|---|---|---|
| 15 and 30 µm/min, 20 nm | 0 | 0 | 0 (0) | 0.00 % | 0.00 % |
| 15 and 30 µm/min, 20 nm | 0.25 | 511 | 511 (511) | 2.79 % | 2.74 % |
| 15 and 30 µm/min, 20 nm | 1 | 2,000 | 1,999 (1,999) | 10.16 % | 10.06 % |
| 5 and 10 µm/min, 80 nm | 0 | 0 | 50 (0) | 0.00 % | 0.18 % |
| 5 and 10 µm/min, 80 nm | 0.25 | 473 | 438 (403) | 2.60 % | 2.55 % |
| 5 and 10 µm/min, 80 nm | 1 | 2,000 | 1,773 (1,756) | 10.21 % | 9.67 % |

With fast motion at 20 nm the reported pauses equal the true stops. With slow
motion at 80 nm some short real stops are missed.

Over 80 populations (20 and 80 nm noise, 1 to 5 s per frame, both speed pairs,
and a stop of 4, 6, 8 or 12 s at a quarter of reversals, 400 tracks each), the
mean absolute error of the pause count is 26.8 per 100 true pauses, and that of
the pause share 0.44 points. Where the stop lasts at least two frame intervals
(56 populations) the count error is 8.3; where it is shorter (24 populations)
it is 69.7.

Leaving out the shared sample gives a short phase less evidence: a four-sample
growth phase that covers 0.513 µm on all four samples (5.13 µm/min over 6 s)
covers 0.480 µm without the shared one, under the 0.5 µm floor, and reads as a
pause. The hinge test uses the noise-scale penalty because under a
`max_segments` cap that binds, the search's raised penalty would delete real
pauses: on 200 tracks of growth, a real 4 s pause, shrinkage and regrowth,
capped at four segments at 20 nm, 0.93 pauses per track are reported with the
raised penalty and 0.98 with the noise-scale one.

### 5.4 `mtrack.detect` + `mtrack.link`

Generated by
`scripts/benchmark.py --pipeline mtrack --update-snapshot`, default parameters.

> **This table is a deterministic snapshot.** `mtrack.synth` is bit-identical
> run to run and `detect`/`link` are deterministic within a process, so any change
> in these numbers is a change in the tracker, not in the harness. Re-run the
> explicit snapshot command in §1 to regenerate.
> `examples/benchmark_results.csv` is the checked-in snapshot; ordinary runs
> write under `out/` and cannot overwrite it.

| preset | prec | recall | F1 | RMSE nm | MOTA | IDF1 | IDSW | purity | Δgrowth | KS | infl |
|---|---|---|---|---|---|---|---|---|---|---|---|
| easy | 0.836 | 0.968 | 0.897 | **84.7** | +0.769 | **0.878** | 2 | 0.825 | −1.7 % | 0.12 | 1.01 |
| realistic_tirf | 0.848 | 0.961 | **0.901** | **101.5** | **+0.782** | **0.866** | 10 | **0.832** | **−4.7 %** | 0.09 | 1.02 |
| bleaching | 0.929 | 0.623 | **0.746** | **103.4** | **+0.563** | **0.713** | 20 | **0.920** | **−2.4 %** | 0.07 | 1.01 |
| drifting | 0.915 | 0.974 | **0.943** | **92.8** | **+0.881** | **0.938** | 3 | **0.912** | **−2.1 %** | 0.08 | 1.02 |
| crowded | 0.914 | 0.941 | **0.927** | **96.9** | **+0.841** | **0.876** | 79 | **0.885** | **−3.8 %** | 0.08 | 1.03 |
| low_snr | 0.948 | 0.728 | 0.824 | **119.3** | +0.657 | **0.710** | 47 | **0.890** | +0.2 % | 0.05 | 1.08 |

Localisation bias from the same run, decomposed per §4.1:

| preset | `bias_norm_px` | along median | across median | along MAD |
|---|---|---|---|---|
| easy | 0.19 | −0.70 px | −0.011 px | 0.25 |
| realistic_tirf | 0.24 | −0.78 px | −0.004 px | 0.28 |
| bleaching | 0.29 | −0.75 px | +0.013 px | 0.30 |
| drifting | 0.17 | −0.76 px | +0.004 px | 0.26 |
| crowded | 0.10 | −0.76 px | −0.003 px | 0.28 |
| low_snr | 0.18 | −0.76 px | −0.011 px | 0.41 |

Across-axis error is within ±0.013 px of zero on every preset: the detector is
exactly on the microtubule. Along-axis it lags the recorded peak by a very stable
**−0.75 ± 0.03 px**, with a MAD of only 0.25–0.41 px. A consistent median with a
small MAD means this is **systematic, not noise** — an intensity centroid taken
over a finite window of an exponentially-decaying profile is pulled slightly
rearward. It is sub-pixel (80 nm) and stable across SNR, density, drift and
bleaching, so it is a known offset rather than a defect. Only the decomposition
can see it: `bias_norm_px` reads 0.10–0.29 px because the comets point in every
direction and the offset largely cancels in x/y.

### 5.5 `validate.baseline_pipeline` — the floor

Difference-of-Gaussians detection plus nearest-neighbour Hungarian linking, ~50
lines, no gap closing, no motion model. Not the product; the number the product
has to beat. Generated by
`scripts/benchmark.py --pipeline baseline --update-snapshot`.

| preset | prec | recall | F1 | RMSE nm | MOTA | IDF1 | IDSW | purity | Δgrowth | KS | infl |
|---|---|---|---|---|---|---|---|---|---|---|---|
| easy | 0.879 | 0.968 | **0.921** | 108.1 | **+0.818** | **0.871** | 4 | **0.871** | **−1.6 %** | 0.17 | 1.06 |
| realistic_tirf | 0.811 | 0.931 | **0.867** | 115.2 | +0.611 | **0.543** | 155 | **0.803** | **−11.9 %** | 0.19 | 1.26 |
| bleaching | 0.892 | 0.627 | **0.736** | 121.6 | **+0.504** | **0.518** | 74 | **0.884** | **−5.4 %** | 0.12 | 1.13 |
| drifting | 0.891 | 0.972 | **0.930** | 113.6 | +0.779 | 0.637 | 110 | **0.882** | **−4.8 %** | 0.10 | 1.18 |
| crowded | 0.885 | 0.926 | **0.905** | 116.1 | +0.726 | **0.642** | 553 | **0.822** | **−8.6 %** | 0.13 | 1.18 |
| low_snr | 0.910 | 0.787 | **0.844** | 134.0 | **+0.638** | **0.563** | 108 | **0.899** | **−8.2 %** | 0.17 | 1.03 |

The §6 sweep (`examples/benchmark_sweep_baseline.csv`) scores growth from a
linear fit to raw coordinates rather than from segments.

### 5.6 Reading these tables together: attributing the error

The low-level adapter beats the baseline on IDF1 on all six presets (+0.01
to +0.32), on track purity on four, and on localisation everywhere (85–119 nm
against 108–134 nm). The baseline still edges the adapter on `easy` and
`low_snr` detection F1, by 0.024 and 0.020 respectively, and the two presets get
there differently. On `easy` both find the same 239 of 247 ground-truth points,
so recall is identical at 0.968 and the whole gap is precision, 0.879 against 0.836:
the adapter is paying 47 false positives where the baseline pays 33, and there
may be a little threshold left on the table. On `low_snr` the adapter is the more
precise of the two, 0.948 against 0.910, and loses on recall, 0.728 against
0.787. Raising its threshold there would widen the gap rather than close it.

The shipped product path beats the baseline on IDF1 on five presets (all but
`easy`), on track purity on four, and on localisation everywhere (64–112 nm).
Its detection F1 is lower than the floor on `easy`, `bleaching`, and `low_snr`,
while its identity recovery is substantially better than the floor on the
harder `realistic_tirf`, `drifting`, and `crowded` movies. Reading all three
tables is therefore essential: the floor isolates the value of the tracker,
the adapter provides a low-level regression snapshot, and §5.3 records the
defaults users actually run.

**Attributing the error stage by stage.** Each stage is measured separately
against the same ground truth:

| stage measured | input | growth-rate error | `path_length_inflation` |
|---|---|---|---|
| simulator against its own `SimParams` | — | −0.2 % | — |
| `validate` coordinate estimator | perfect ground truth | −0.7 to +0.3 % | 0.997 |
| `dynamics.segment_tracks` | perfect ground truth | +0.5 to −3.0 % | ~1.0 |
| `baseline` detect + link, then `dynamics` | rendered pixels | −1.6 to −11.9 % | 1.03–1.26 |
| `mtrack` detect + link, then `dynamics` | rendered pixels | **−4.7 to +0.2 %** | **1.01–1.08** |
| shipped `mtrack.cli.track`, then `dynamics` | rendered pixels | **−3.6 to −0.6 %** | **1.01–1.16** |

The segmenter row (`realistic_tirf` −3.0 %, `crowded` −2.5 %) is specific to
noiseless input and does not carry into the product path. On ground-truth
points the pooled noise estimate is at its 0.02 px floor, so the
change-point penalty is near zero and the segmenter cuts tracks at the
simulator's sub-10 nm peak-offset structure. A two-interval piece of a track
slower than 7.5 µm/min at 2 s frames fails the 0.5 µm displacement test and
is labelled pause, so the per-segment growth statistic counts that episode two
or three times. With 20–60 nm of localisation noise added to the same truth,
the double counting disappears: the row reads −0.7 % mean and −1.2 to −1.4 %
median. This reproduces the segmenter row:

```bash
PYTHONPATH=python/src .venv/bin/python - <<'EOF'
from mtrack import dynamics, synth, validate
from mtrack.types import Result
for name in ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr"):
    movie, gt = synth.simulate_preset(name)
    res = Result(source=movie.meta, calib=movie.calib, movie=movie)
    res.points = gt.points.copy()
    res.segments = dynamics.segment_tracks(res.points, res.calib, comet_mode=True)
    print(name, f'{validate.score(res, gt)["biology"]["growth_rate_mean_rel_err"]:+.1%}')
EOF
```

`path_length_inflation` is the sharpest single indicator: 0.997 on perfect
input, 1.01–1.08 on the adapter and 1.01–1.16 on the product path. KS reads
0.05–0.12 on the adapter and 0.07–0.14 on the product, so the whole
distribution is recovered and not just its mean. The §5.1 ceiling for KS is a
per-preset range, 0.023 on `crowded` to 0.133 on `easy`, and 0.040 is
`realistic_tirf`'s row alone. That ceiling describes one estimator on perfect
input and is not a lower bound: on `easy` the adapter's KS, 0.119, falls below
it. The product's KS is above its own preset's ceiling on all six presets, by
0.009 on `easy` (0.142) and by 0.027–0.065 on the other five.

**Disappearances and track counts.** On the adapter, `Δterm` is +28 % to +102 % where the ceiling is
+17.5 % to +26.7 %, so comet disappearances are still over-counted relative to true
growth terminations — expected, since a lost track is indistinguishable from a
vanished comet. Its `n_pred_tracks / n_gt_tracks` is **1.17–1.88**, above 1
on every preset: mild *over-splitting* rather than *merging* across
catastrophes, which is the safer error for a
growth-rate estimate (a split episode still has the right slope; a merged one
does not).

The product path has a different structural signature: its
`n_pred_tracks / n_gt_tracks` is **0.57–0.96**, below 1 on every preset, after
the five-real-detection filter. Its `low_snr` recall is 0.565 and its mean
growth-rate error −0.8 %, but its growth-rate **sd** is 16 % wider than the
truth's (`growth_rate_sd_rel_err` +0.16; no other preset exceeds +0.05): a fat
right tail from residual mislinking that the mean and median do not show.
KS reads 0.084 there, inside the other five presets' 0.067–0.142, so
`growth_rate_sd_rel_err` is the column that shows this tail.

**Error cancellation can produce misleading agreement.** A comet
disappearance rate can land near the true catastrophe frequency when a
tracking error that loses endings cancels the method's overestimate (+148 % on
`low_snr` at the ceiling, §5.1). Reporting the estimate against both reference
quantities and using the bracket in §4.4 reveals the cancellation.

### 5.7 Controlled real-background holdout

The first controlled-v2 protocol produced 63 rows in development and 63 in the
healthy LLC-PK1 holdout. Per phase, all 42 phase-scrambled controlled rows
passed a 36-frame zero-candidate audit at their exact resolved parameters; all
21 raw rows remained qualitative. The table shows holdout medians across three
coupled crop/truth/phase seeds. Growth is the scorer's mean relative bias and
must be read with recall and IDF1 because it describes selected tracks.

| scenario | threshold SNR | achieved SNR | recall | precision | F1 | IDF1 | RMSE nm | mean growth bias |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| clean | 10 | 24.0 | 0.859 | 0.799 | 0.834 | 0.810 | 23.9 | −16.8% |
| realistic | 10 | 18.0 | 0.814 | 0.925 | 0.867 | 0.834 | 26.4 | −9.0% |
| crowded | 10 | 18.0 | 0.770 | 0.913 | 0.835 | 0.753 | 30.5 | −9.6% |
| low contrast | 10 | 10.0 | 0.144 | 0.678 | 0.236 | 0.118 | 33.0 | −13.3% |
| bleaching | 10 | 24.0 | 0.361 | 0.878 | 0.506 | 0.498 | 28.2 | −5.6% |
| attenuation proxy | 10 | 24.0 | 0.237 | 0.864 | 0.379 | 0.372 | 28.3 | −9.9% |
| relative motion | 10 | 18.0 | 0.807 | 0.924 | 0.835 | 0.806 | 26.1 | −10.8% |
| clean | 14.5 | 24.0 | 0.859 | 0.992 | 0.916 | 0.916 | 23.9 | −8.5% |
| realistic | 14.5 | 18.0 | 0.745 | 0.978 | 0.846 | 0.801 | 25.3 | −10.0% |
| crowded | 14.5 | 18.0 | 0.170 | 0.714 | 0.275 | 0.126 | 34.3 | −15.1% |
| low contrast | 14.5 | 10.0 | 0.000 | undefined | 0.000 | 0.000 | undefined | undefined |

Threshold 10 transferred well on moderate, crowded, and relative-motion
backgrounds. Threshold 14.5 produced excellent clean/moderate precision but
collapsed on the crowded and below-threshold strata. This is a descriptive
holdout finding, not permission to retune without another untouched
confirmation set.

Development was the harder transformed background: 3.60–5.75% of background
pixels clipped low and one seed achieved only 13.7–14.7 SNR for targets 18–24.
The healthy holdout clipped 0–0.0301% low and matched target SNR almost exactly.
Development and holdout must therefore be compared by achieved SNR and clipping
receipts, not as interchangeable replicates.

The benchmark still lacks human labels. Phase scrambling removes native
high-frequency morphology and temporal correlation; the injected layer uses a
generic calibrated PSF/comet model and adds no separately calibrated photon
shot noise. Three technical seeds are not biological replicates, and the two
movies are not independent laboratories. The result supports robustness across
two acquisitions under the stated transformation—not native-movie precision or
broad biological validation.

### 5.8 How many growth segments a median growth rate needs

Measured on 2026-11-15. Each movie was tracked with
`mtrack track` at its defaults: the 12 neuron movies in `data/demo/neurons`
and `data/demo/neurons-more`, z planes 5, 10, 15 and 40 of the HeLa lattice
light-sheet stack, `eb3_timelapse.tif`, and `cil_40366_eb1.tif` with the
settings of `docs/REAL_DATA_RESULTS.md` §4. These 18 movies hold 196 to
1,540 growth segments each. From each movie, n growth segments were drawn
with replacement 4,000 times, and each draw's median was compared with the
whole movie's median. The table gives the half-width of the 95% range of that
relative difference, for the median movie and for the widest one (z plane
40). Drawing whole tracks instead of single segments moved no row by more
than one point.

| growth segments | median movie | widest movie |
|---:|---:|---:|
| 5 | ±39% | ±45% |
| 8 | ±30% | ±38% |
| 10 | ±26% | ±37% |
| 11 | ±26% | ±38% |
| 12 | ±24% | ±34% |
| 15 | ±22% | ±31% |
| 20 | ±19% | ±28% |
| 30 | ±15% | ±23% |
| 50 | ±12% | ±20% |

The criterion: a growth rate is withheld while the median movie's range is
wider than ±25%, and carries a caveat while it is wider than about ±15%,
because a difference between conditions smaller than that cannot be told
from one movie's sampling. That gives 12 and 30 segments
(`trust.GROWTH_MIN_SEGMENTS`, `trust.GROWTH_CAVEAT_SEGMENTS`). `few_tracks`
carries both: under 30 growth segments its opening names the count, and
under 12 it withholds the growth rate. The five simulator presets with 70 or
more segments give narrower ranges (±21% at 10, ±14% at 30), because their
speeds come from one normal distribution. The resampling measures sampling
spread only; it says nothing about bias.

The count is of growth segments, the values the median is taken over. In
comet mode it is close to the track count (8 segments from 8 tracks on z
plane 32; 1,540 from 1,353 tracks on neuron cell 4). A labelled tip that grows
many times gives many segments from one track, and each counts. Simulated
labelled tips (0.107 µm/px, 2 s per frame, growth 1.5 ± 0.3 µm/min, shrinkage
20 ± 4 µm/min, `--marker-mode labelled_tip --assay in_vitro_tubulin`, a 10 px
linking distance that keeps each filament in one track) show it: two
filaments gave 22 growth segments from 3 tracks, and four gave 30 from 5.
Both stay usable with caveats, at 1.49 and 1.58 µm/min; a count of tracks
would have withheld both. At the default linking distance the tracker splits
each filament at its shrinkage steps, and the counts agree again (19 segments
from 19 tracks, 30 from 30). The event
rates are counts over growth time, not a median, so the rule does not
withhold them. The shrink rate and the path speed have no status of their
own: every surface hides both whenever the growth rate is withheld.

### 5.9 The automatic detection threshold

The automatic threshold is the simulated-noise floor
(`docs/SCIENCE.md` §5.5). `scripts/threshold_rule_validation.py` measures it:
`synth` scores `mtrack.track` at defaults on simulated movies against the true
comets, and `real` reports the threshold, detections, rate and status on movies
on disk.

**Simulated, 60 frames, `realistic_tirf` base, seeds 1 and 2.** SNR 2.5, 4, 6
and 10 by 10 and 40 microtubules (16 movies):

| measure | value |
|---|---|
| threshold | 4.7-4.9 |
| detection recall (3 px, one-to-one) | 0.40-0.98 |
| detection precision | 0.74-0.97 |
| growth-rate error, median of abs | 3.2% |
| growth-rate error, largest | +11.1% (SNR 2.5, 40 microtubules, seed 1) |

At SNR 6 and 10 precision is 0.74-0.87. The unmatched detections there are
mostly dim lattice signal and comet tails, which the truth table does not list.

Structured background, SNR 6, 40 microtubules:

| | threshold | recall | rate |
|---|---|---|---|
| 300 static puncta, seed 1 | 4.9 | 0.952 | withheld |
| 300 static puncta, seed 2 | 4.9 | 0.968 | withheld |
| `background_texture=0.5`, seed 1 | 4.9 | 0.138 | withheld |
| `background_texture=0.5`, seed 2 | 4.8 | 0.140 | not measured: no growth segment |

The floor keeps the comets among static puncta (precision 0.10: the puncta are
detected too), and the rate is withheld, correctly: its median reads 48% and
62% low, from 2 and 9 growth segments. Texture inflates the response MAD, so
the floor still cuts most comets; `docs/SCIENCE.md` §5.5 lists it.

**Empty background of real movies** (`threshold_rule_validation.py
background`). Single-frame local maxima above `T·s`, more than 12 px from the
cell, per sampled frame (background share of the field):

| movie | share | T 4.0 | T 4.5 | T 5.0 | T 5.5 | floor |
|---|---|---|---|---|---|---|
| DMSO cell 4 | 0.40 | 2.4 | 0.3 | 0.0 | 0.0 | 5.3 |
| DMSO cell 8 | 0.31 | 2.4 | 0.6 | 0.5 | 0.4 | 5.2 |
| taxol cell 0 | 0.23 | 4.5 | 1.3 | 0.3 | 0.1 | 5.3 |
| taxol cell 2 | 0.28 | 3.2 | 0.7 | 0.2 | 0.1 | 5.2 |

At the floor, 0 to 0.5 noise detections per frame in a quarter to two fifths
of the field; scaled to the whole field, 0 to about 1.5 per frame. Ten sampled
frames per movie, so each entry rests on 0 to 45 peaks. The HeLa planes have
no empty background (dim puncta fill the space around the cell) and are not
in this table.

**Real demo movies at defaults.** The floor is 4.7-4.9 on HeLa planes 15, 25
and 32 and 5.2-5.3 on DMSO cells 3, 4 and 5 and taxol cells 0, 1 and 2;
§5.10 gives each movie's growth rate and status. On `realistic_tirf` (default seed) the floor is 4.8. The crowding
check sits at its bound on these movies.

---

### 5.10 The measurement core

One pipeline: the noise-floor threshold (§5.9), growth segments of at least five detections and the
comet disappearance rate over the risk set (§5.3, estimators), statuses with a stated error (SCIENCE §5.7),
orientation by net displacement (SCIENCE §2.3). Definitions live in SCIENCE §2.3, §2.8 and §5.7;
the numbers live here, each table with the script or settings that produce it.

**Growth-rate estimator.** `scripts/growth_estimator_study.py` (mtrack's `synth` and the
independent `scripts/sim2.py`, 10 conditions from 0.6 to 10.6 px per frame, held-out seeds
9001-9004, 160 movies). Truth: the median true speed of episodes spanning at least 5 frames. Mean
|bias| over conditions, %; the last column is the worst condition on mtrack's own tracks:

| Estimator | synth, true tracks | synth, mtrack tracks | sim2, true tracks | sim2, mtrack tracks | worst |
|---|---|---|---|---|---|
| (a) every fitted growth segment | 2.6 | 1.8 | 3.7 | 3.5 | 6.7 |
| (b) segments of ≥ 5 detections (kept) | 2.0 | 1.5 | 3.6 | 3.5 | 7.4 |
| (c) per-track median frame-to-frame speed | 2.1 | 3.3 | 0.0 | 3.8 | 23.3 |
| (d) per-track net displacement / time | 2.0 | 5.6 | 5.9 | 5.8 | 15.9 |
| (e) per-segment median frame-to-frame speed | 2.3 | 4.7 | 0.5 | 3.9 | 28.8 |

On mtrack's own tracks (b) is lowest on synth (1.5% against (a)'s 1.8%) and ties (a) on sim2 (3.51%
against 3.46%); it is lower than (a) on both simulators' true tracks, and its largest column is the
smallest (3.6%). (a) has the smaller single worst condition (6.7% against 7.4%). (b) is kept: its
5-detection rule is the population every other rate uses (risk set, lifetimes).
(c) and (e) read the independent simulator's curved true tracks almost exactly, but on mtrack's
tracks at 0.6 px per frame they read 23-29% high: localisation noise adds length to each short
step. (a) and (b) read low on curved paths because a straight line along one axis measures the
chord: −3.5% at 2.4 px per frame to −6% at 9-11 px on sim2's true tracks.

**Stated error.** `scripts/trust_calibration.py` on 13 conditions (8, 15, 25 µm/min; SNR 3 and 6;
20, 60, 150 microtubules; 1, 2, 4, 10 s frames; two neuron-like sets; a taxol-speed neuron set at
1.7 px per frame; a neuron-like dense field of about 90 detections per frame at 2.2 px per frame; a HeLa-like plane of 273 × 247 px, 40 frames,
0.1 µm/px, 1 s, about 77 detections per frame at 3.2 px per frame). Development seeds 4000-4011
chose the table; validation seeds 5000-5011 checked it. Truth: the movie's own all-episode median.

| Step px/frame | Development runs printed | p97.5 \|error\| | Stated error | Validation usable | Inside |
|---|---|---|---|---|---|
| ≤ 3 | 60 | 3.6% | ±4% | 59 | 57 |
| 3-6 | 60 | 6.3% | ±7% | 54 | 53 |
| 6-9.1 | 24 | 11.4% | ±12% | 19 | 18 |
| all | 144 | | | 132 | 128 (97.0%; one-sided 95% lower bound 93.2%) |

The four validation misses: −7.8% at 4.3 px (base condition), −4.9% at 2.4 px (8 µm/min), +4.1% at
1.7 px (taxol speed) and −17.6% at 7.7 px (4 s frames). So a usable rate outside its stated error
does occur, about 1 run in 33; the worst is a low reading at 6-9 px. The printed steps on the
development seeds ran from 1.60 to 9.10 px, so the calibrated range is 1.5 to 9.2 px. All 24 runs at 10 s frames (20-22 px per frame) were
withheld, every one 7-21% low.

**Crowding against accuracy on HeLa-like planes** (`--conditions hela_like,hela_mt200,hela_mt260,
hela_mt340,hela_curved,hela_curved_snr3,hela_curved_snr3_mt260`, seeds 6000-6007). R is the 95th
percentile miss of the motion linker's own prediction; the crowding trigger counts same-frame
neighbours within min(gate, 2R) and withholds above 0.293.

| Movies | Detections/frame | R px | Competitor fraction | Error |
|---|---|---|---|---|
| simulated, 140-340 microtubules | 77-166 | 2.7-3.5 | 0.03-0.25 | −4.4% to +0.8%, all usable |
| simulated, curved, SNR 3, 260 microtubules | 88-91 | 4.2-5.9 | 0.15-0.28 | −8.3% to −3.2% |
| real HeLa planes 15, 25, 32 | 63-102 | 5.2-5.9 | 0.30-0.45 | unknown |

**Orientation by net displacement** (SCIENCE §2.3) against the sign of the
first resolvable block (`first_phase`): each neuron's tracks at defaults,
segmented under both rules.

| Neuron | Tracks | Flipped | Mostly backward, first block → net | Growth median µm/min, first block → net | Away from cell body, first block → net |
|---|---|---|---|---|---|
| DMSO 0004 (control) | 1,353 | 81 | 84 → 32 | 19.59 → 19.78 | 85.3% → 85.3% (708 → 744 segments) |
| Taxol 0000 | 553 | 32 | 39 → 18 | 15.57 → 15.84 | 92.3% → 92.6% (351 → 366) |

**Every demo movie at defaults** (`scripts/demo_movie_status.py` prints each row; statuses
under trust rules revision 9):

| Movie | det/frame | Growth rate µm/min | Status | Stated error | Reason if withheld |
|---|---|---|---|---|---|
| DMSO 0003 | 176.2 | 21.92 | caveats | ±4% |  |
| DMSO 0004 | 314.0 | 19.78 | usable | ±4% |  |
| DMSO 0005 | 198.7 | 20.25 | usable | ±4% |  |
| Taxol 0000 | 125.8 | 15.84 | caveats | ±4% |  |
| Taxol 0001 | 106.0 | 18.48 | usable | ±4% |  |
| Taxol 0002 | 222.3 | 17.23 | usable | ±4% |  |
| DMSO 0007 | 263.8 | 22.21 | usable | ±4% |  |
| DMSO 0008 | 254.3 | 18.66 | caveats | ±4% |  |
| DMSO 0010 | 231.5 | 21.20 | usable | ±4% |  |
| Taxol 0003 | 132.5 | 18.47 | caveats | ±4% |  |
| Taxol 0004 | 194.9 | 16.95 | usable | ±4% |  |
| Taxol 0007 | 216.3 | 16.59 | usable | ±4% |  |
| HeLa plane 15 | 62.6 | 18.25 | withheld | - | Comets are too close to follow and leave this plane between frames; image faster. |
| HeLa plane 25 | 101.8 | 21.06 | withheld | - | Comets move too far between frames to follow, and leave this plane; image faster. |
| HeLa plane 32 | 100.3 | 16.23 | withheld | - | Comets are too close to follow and leave this plane between frames; image faster. |
| HeLa max projection | 229.4 | 23.36 | withheld | - | Comets move too far between frames to follow without joining neighbours; image faster. |
| HeLa mean projection | 88.0 | 20.63 | withheld | - | Comets move too far between frames to follow without joining neighbours; image faster. |
| CIL 40366 | 470.0 | - | withheld | - | Pixel size unknown; supply it to get µm/min. |
| EB3 nocodazole | 662.7 | 4.61 | withheld | - | Comets move too far between frames to follow without joining neighbours; image faster. |
| LLC-PK1 live | 612.7 | - | withheld | - | Pixel size unknown; supply it to get µm/min. |

The six `mtrack.synth` presets at their default seeds, tracked at defaults (error against the
movie's all-episode true median):

| Preset | det/frame | Growth rate µm/min | Error | Status | Stated error |
|---|---|---|---|---|---|
| bleaching | 8.6 | 14.93 | −4.0% | usable | ±7% |
| crowded | 60.8 | 14.34 | −5.9% | usable | ±7% |
| drifting | 13.4 | 14.16 | −3.7% | usable | ±7% |
| easy | 4.9 | 14.87 | −1.0% | caveats (20 segments) | ±7% |
| low_snr | 7.1 | 15.04 | −1.5% | caveats | ±7% |
| realistic_tirf | 14.4 | 14.30 | −4.5% | usable | ±7% |

On the neurons 8 of 12 are usable. The four caveats are measured: no other
linking distance gave a rate (DMSO 0003, Taxol 0000), or the median moves
4.5-4.7% without the zigzag tracks, beyond ±4% (DMSO 0008, Taxol 0003). Under
the current trust rules, DMSO 0003 and the easy preset also carry "drift could
not be checked" and state no error. The HeLa planes and projections are
withheld (SCIENCE §5.7 gives the evidence). CIL and LLC-PK1 carry no
calibration in the file; the noise-floor threshold finds 470 and 613
detections per frame there. On the overlays the marks lie mostly on comets; in
CIL's bright centre about half lie on grain. The nocodazole movie (10 s frames,
0.267 µm/px) gets threshold 5.3; with sparse gap closing the call finishes in
133 s at 1.2 GB and withholds the rate. LLC-PK1 needs 3.1-4.6 GB.

**DMSO against taxol, twelve neurons** (`mtrack table` on the per-movie results above, six movies
per group): taxol 17.26 against DMSO 20.67 µm/min, the mean of the movie medians; −3.41 µm/min
(−16.5%), 95% CI −4.99 to −1.84. All twelve cells were imaged in one session (2022-04-12), so the
movies are the n and the difference is not yet replicated across experiments; `mtrack table`
prints the interval without a p-value for that reason.

### 5.11 Noise marks by brightness, and three thresholds

The threshold is one noise floor per frame (SCIENCE §5.5), and camera noise
grows with brightness. `scripts/detection_noise_by_brightness.py` measures the
cost and two alternatives on CIL:40366, HeLa plane 32, DMSO cell 4, taxol cell 0
and the nocodazole movie (frames 62-90, after the transition): 12 frame pairs
per movie, the run's own threshold, filter, separation and edge margin.

- **Strata.** Temporal median of the loaded movie, smoothed 5 px. Otsu's
  threshold separates background (dark) from cell; the cell splits at its
  median into dim and bright.
- **Thresholds.** (a) present: `T × MAD` of the frame's response. (b) local:
  `T × max(frame MAD, MAD of the 64 px tile)`, bilinear between tiles. (c)
  camera-noise transform: noise variance `= g × mean + b` fitted from
  consecutive-frame differences binned by brightness (CIL g 0.42, r² 0.95;
  HeLa 2.2, 0.87; DMSO 69, 0.98; taxol 37, 0.84; nocodazole 6.8, 0.99), the
  generalised Anscombe transform, then the present chain and one floor.
- **Injected comets.** mtrack.synth's comet (exponential tail of
  `comet_length_um` behind the tip, PSF sigma `sigma_px × √1.6`) with shot
  noise from the fitted gain, added to the raw frame at random places in each
  stratum: 252 placements per frame pair, 288 per stratum at the median
  amplitude. Amplitudes are multiples of the median amplitude of real marks in
  tracks of 5 or more frames (raw units above local background: CIL 17.5,
  HeLa 34.5, DMSO 772, taxol 374). Found means a mark within 2 px; chance hits
  at the same spots on the uninjected frame are removed. The same comets
  score all three thresholds.
- **False marks.** Negated-image null: maxima of the negated response above
  each threshold, farther than `3 × 1.6 × sigma` from any mark of any
  threshold, per 1000 px of that area. Shuffle bound: as in SCIENCE §5.5,
  at the linking distance; it bounds frame-independent noise only, so on the
  nocodazole frames, where every mark is false, it reads at most 87%.

**Bright cytoplasm, present threshold.**

| movie | marks /1000 px | noise /1000 px (share), negated null | noise share, shuffle bound |
|---|---|---|---|
| CIL:40366 | 2.62 | 0.52 (20%) | ≤ 28% |
| HeLa plane 32 | 4.15 | 0.82 (20%) | ≤ 39% |
| DMSO cell 4 | 10.59 | 4.91 (46%) | ≤ 42% |
| taxol cell 0 | 8.93 | 1.30 (15%) | ≤ 65% |
| nocodazole, frames 62-90 | 12.14 | 11.07 (91%) | ≤ 87% |

Dim cytoplasm: 3-51% by the negated null (44% DMSO, 51% nocodazole).
Background: 0-8.5%. The negated null counts the side lobes of undetected
structure (DMSO's neurites put it over the bound); the shuffle bound is loose
where marks are dense (taxol: `p0` 0.78).

**Recall of injected comets at the real median amplitude** (a / b / c), and
noise marks in bright cytoplasm per 1000 px:

| movie | dark | dim | bright | bright noise a / b / c |
|---|---|---|---|---|
| CIL:40366 | 0.88 / 0.87 / 0.88 | 0.76 / 0.65 / 0.68 | 0.77 / 0.51 / 0.57 | 0.52 / 0.02 / 0.05 |
| HeLa plane 32 | 0.92 / 0.92 / 0.89 | 0.83 / 0.82 / 0.55 | 0.68 / 0.46 / 0.29 | 0.82 / 0.00 / 0.03 |
| DMSO cell 4 | 0.95 / 0.95 / 0.95 | 0.60 / 0.60 / 0.61 | 0.54 / 0.47 / 0.49 | 4.91 / 0.16 / 0.00 |
| taxol cell 0 | 0.94 / 0.94 / 0.91 | 0.80 / 0.76 / 0.69 | 0.67 / 0.65 / 0.53 | 1.30 / 0.09 / 0.06 |

**Rule, set before the measurement.** Adopt a candidate only if, on every
movie, noise marks in bright cytoplasm fall by at least half and recall at the
median amplitude stays within 3 points of (a) in every stratum. Both halve the
noise everywhere. Both fail recall on all four comet movies: (b) loses 26.5,
21.9, 6.4 and 2.6 points in bright cytoplasm (3.8 in taxol's dim); (c) 19.7,
39.1, 4.5 and 14.3 in bright and up to 27.9 in dim. Fitting the gain to
relative residuals (`DN_FIT=rel`), (c) passes on DMSO cell 4 (+1.4, +0.9,
-0.9) and still fails the other three by 14-32 points. The nocodazole movie
has no comets left to measure recall on (its "median" of 42.9 comes from tracks
of noise). The present threshold is kept.

Two biases, both toward the candidates. The median amplitude is taken from
marks the present threshold kept in tracks, so dim comets it missed are absent
and noise raises the measured peaks: the true median is lower, and the
candidates lose most at low amplitude (at 0.7 of the median, bright recall
0.47-0.58 for (a), 0.13-0.34 for (b), 0.10-0.21 for (c)). The gain fit for (c)
underfits HeLa's dark bins (6.37 measured against 3.19 fitted at 100.55), which
raises its floor; the relative fit repairs that, and it also sets the injected
shot noise, so it moves (a)'s recall slightly too (DMSO bright 0.537 to 0.549). On
CIL, (b) removes 1.25 marks per 1000 px in bright cytoplasm where the null
counts 0.52 noise marks: it removes comets with the grain.

**Tracks.** With every setting frozen from the run (threshold, filter,
separation, edge margin, linking distance), tracks of 5 or more frames on DMSO cell 4: 1373 / 1157 / 1087
for (a) / (b) / (c), growth rate 19.78 / 20.25 / 20.31 µm/min (inside ±4%).
Shuffled frame order gives 1500 / 1218 / 1140 tracks of 5 or more frames and
979 / 778 / 668 growth segments, against 1224 / 1036 / 972 in time order.
CIL: 3056 / 2190 / 2228, shuffled 3494 / 2220 / 2338 (no rate: no pixel
size). Shuffled order makes at least as many kept tracks as time order under
every threshold, so the count cannot say which kept tracks hold a noise mark.
Neither movie has padding, so the transformed movie of (c) marks none.

**At defaults, per run** (`params.detect.noise_by_brightness`): bright
stratum at most 31% on CIL, 42% on HeLa plane 32, 41% on DMSO cell 4, 36% on
DMSO cell 3 and 70% on taxol cell 0. Rates and statuses do not move.

### Curved paths

The printed ±N% assumes near-straight paths. The growth rate fits each track
along one straight axis; a comet on a curve covers more path than that axis
shows, so the rate reads low and the line still prints its ±N%. On 2 µm curves
the rate reads 8-11.5% low: 8.0% in the table below, and 11.5% on a simulated
movie of comets growing at 6.42 µm/min on circles of 2.14 µm radius, which read
5.68 µm/min and printed "usable, ±4%".

**Known-truth table.** Each case simulates 1373 tracks with the control
neuron's track lengths, 1 s frames, 0.147 µm pixels and 0.122 µm position
error, on a straight path or a circle of the given radius. Each simulated comet
grows at 19.8 µm/min. The points go through `segment_tracks` with the neuron's
recorded settings; each median is the mean of three seeds, which agree within
0.1 µm/min. Every case prints ±4%.

| Path | Measured median, µm/min | Error |
| --- | --- | --- |
| straight | 19.81 | +0.1% |
| 8 µm radius | 19.57 | −1.2% |
| 4 µm radius | 19.15 | −3.3% |
| 2 µm radius | 18.22 | −8.0% |
| 1 µm radius | 17.05 | −13.9% |

Straight comets whose centroids wobble sideways by 0.37 µm with a 10 s period
read 19.8 µm/min, the truth; `test_growth_straight_wobble.py` keeps that case
at ±4%.

### 5.12 Microscope file readers

`python/tests/test_microscope_samples.py` opens 19 public microscope files. For
14 of them it compares what mtrack reads with what Bio-Formats 8.5.0 reads
from the same file; the other 5 test three refusals, a legacy `.nd2` that
gives no calibration, and an `.nd2` whose rows are padded to 4 bytes, compared
with the `nd2` package. Each file is fetched at test time into a cache, never
into the repository, and checked against a pinned SHA-256.

| format | files | images compared with Bio-Formats |
|---|---|---|
| `.nd2` | 8 | 6 |
| `.czi` | 4 | 4 |
| `.lif` | 2 | 2 |
| `.lsm` | 3 | 3 |
| `.oib` | 2 | 2 |

For every compared image the pixels equal Bio-Formats' (SHA-256 of the whole
image, or of its first time point above 40 million pixels), and the pixel size
equals Bio-Formats' to one part in a million, or neither reader gives one. An
interval taken from the time stamps equals Bio-Formats' mean step to within
0.1% of a step, or to 2 ms summed over the whole movie, whichever is larger.
The frame-clock tests withhold two intervals: an `.nd2` series taken by hand
at 5.5 to 12.2 s, and a `.czi` FRAP series whose interval changes part-way.
A real line scan (`.czi`) and a real tile scan (`.lif`) are refused with a
message that names the layout; a colour image is refused in a test with a
simulated `.nd2` reader. The `.oif` reader is tested on a file set oiffile
writes from one of the `.oib` files at test time, not on one written by a
microscope; it gives that `.oib`'s pixels and pixel size.

```bash
MTRACK_SAMPLE_CACHE=~/.cache/mtrack/samples MTRACK_FETCH_SAMPLES=1 \
  python -m pytest python/tests/test_microscope_samples.py
```

## 6. Choosing parameters with a recorded sweep

`validate.sweep(param_grid, preset, pipeline, seeds)` runs the Cartesian product
of a grid over one or more simulated movies and returns one tidy row per
(seed × cell) with every scalar metric. Multiple seeds mean a difference between
two cells can be compared against the seed-to-seed spread instead of read off a
single run.

```bash
.venv/bin/python scripts/benchmark.py --pipeline baseline --update-snapshot
```

Sweeping the baseline's two parameters over `realistic_tirf`, seeds 0 and 1
(20 cells × 2 seeds), the best cell by mean F1 is
**`threshold_sigma=6.0`, `max_link_px=8.0` → F1 0.949, MOTA +0.864, IDF1 0.788**.
Compared within the same sweep — same movies, so the comparison is
apples-to-apples — the module's default cell (`4.0 / 8.0`) scores
F1 0.885, MOTA +0.670, IDF1 0.590. **Raising `threshold_sigma` from 4 to 6 is
worth +0.064 F1 and +0.197 IDF1**, and the next-best cell (`6.0 / 12.0`,
F1 0.949) is indistinguishable, so the result is not a knife-edge. That is the
measured basis for changing the default; the grid and seeds record how the
choice was made.

Full grid in `examples/benchmark_sweep_baseline.csv`, heat maps in
`examples/benchmark_sweep_baseline.png`.

The same mechanism applies to the real pipeline; pass its parameter names in the
grid.

---

## 7. Limits of the validation suite

A passing benchmark supports only the quantities and data represented in its
tests.

**Limits, each with its number.**

- HeLa single planes are withheld: comets are crowded and may leave the plane between frames. On planes 15, 25 and 32
  the linker's own prediction misses by 5.2-5.9 px (2.7-3.5 px on HeLa-like simulations) and 30-45%
  of comets have a competing neighbour (simulations at most 28%) (§5.10).
- Nocodazole: 663 detections per frame at 10 s frames; the growth rate is withheld (comets move too
  far between frames). By the negated-image null, 91% of its marks in bright cytoplasm are noise.
- Noise marks: on CIL 40366 the negated-image null, counted away from detections and scaled to the
  field, gives 33 noise marks per frame of 471 (about 7%). By brightness
  (`scripts/detection_noise_by_brightness.py`, same null): 0-8.5% in background, 3-51% in
  dim cell regions, 15-46% in bright cytoplasm.
- Stated growth-rate error: 4 of 132 validation runs fell outside it, the worst −17.6% at 7.7 px per
  frame. No error is stated outside 1.5-9.2 px per frame; all 24 runs at 10 s frames were withheld,
  7-21% low. ±N% is the error seen on simulated movies with comets this fast; it assumes correct
  calibration and near-straight paths. Comets on 2 µm curves read 8-11.5% low at "usable ±4%";
  no check flags curved paths (§5, "Curved paths").
- Comet disappearance rate: 12-19% high from tracker-made endings at a constant hazard, 20-82% high
  for gamma-3 lifetimes; `excluding_border_terminations` +8% to +314% (§5.3).
- Comets that leave the picture: the comet disappearance rate counts a comet that crosses the image
  edge as one that disappears. On the six demo movies this moves the rate by 2% or less, inside its
  95% interval. In a simulated field where comets leave the picture, the printed rate read 94% high
  (2.46 per min against a true 1.27). The figure without edge endings is not a correction: it read
  32% high in the same simulation, and it leaves out those tracks' growth time as well as their
  endings. A region that touches the image edge inherits this. On the control neuron, the answer
  that comets disappear most often far from the cell body (1.3 times the rest) rests on such a
  region: without endings within 5 px of the edge the ratio is 1.19, with a 95% interval of 0.96
  to 1.46.
- Kymograph streaks found without a track: 68% at 0.3% false on held-out simulations.
  On four real movies a tracked comet's piece passes on 59-87% of paths and covers a median 29-56%
  of their rows.
- CIL 40366 and LLC-PK1 carry no pixel size, so no µm/min rate; LLC-PK1 needs 3.1-4.6 GB.

### Not implemented: Cell Tracking Challenge DET / TRA

Deliberately absent rather than approximated. The CTC measures are AOGM-based
(Matula et al., *PLoS ONE* **10**, e0144959, 2015) and their **detection test is
defined on segmentation masks**: a predicted node matches a reference node when
it covers more than 50 % of the reference's pixel area. `mtrack` produces
sub-pixel *points*, not masks, so there is no exact point-based equivalent.
Substituting a distance gate for the area-overlap test changes the measure while
keeping the name, which would be worse than omitting it. If segmentation masks
are ever produced, DET/TRA can be implemented properly then.

### Approximations inside the metrics that *are* implemented

- `motp_px` is the distance form of MOTP. It is not comparable to papers quoting
  the normalised form; `motp_normalised` is provided for those.
- `fragmentations` (FM) is a well-defined count but the CLEAR-MOT literature is
  not unanimous on whether to count interruptions or resumptions. This
  implementation counts **resumptions** over frames in which the target exists.
- `track_purity` charges unmatched predicted points against purity. Some authors
  compute purity only over matched points, which yields systematically higher
  numbers.
- The KS statistic compares the estimated growth-rate sample against the true
  one. The two samples have different sizes and are not independent (they
  describe the same movie), so the p-value has no valid null and is withheld:
  `growth_rate_ks_pvalue` is NaN and `growth_rate_ks_pvalue_status` says why.
  Use the statistic as a distance between two distributions, not as a test.

### What the simulator does not model

- **Photophysics**: no blinking, no fluorophore saturation, no triplet-state
  dynamics. Bleaching is a smooth exponential, not stochastic single-molecule
  bleaching.
- **Optics**: the PSF is a single isotropic 2-D Gaussian. No astigmatism, coma,
  field-dependent aberration, chromatic aberration, or depth-dependent PSF.
- **3-D**: strictly 2-D. Microtubules never leave the focal plane, so
  out-of-focus disappearance — a major real cause of track ends — is absent.
  Comet loss to defocus must currently be mimicked crudely via SNR or bleaching.
- **Camera detail**: no fixed-pattern noise, no per-pixel gain variation, no hot
  pixels, no EMCCD excess-noise factor, no sCMOS row noise, no clipping artefacts
  beyond dtype saturation.
- **Biology**: microtubules do not interact. No bundling, no zippering, no
  crossover, no catastrophe induced by collision with another microtubule or the
  cell cortex — the `boundary_catastrophe` option is a rectangular field edge,
  not a cell membrane. No treadmilling or minus-end dynamics: the seed is fixed.
  No nucleation or complete depolymerisation of a microtubule; a fully
  depolymerised one immediately regrows from its seed.
- **Comet shape**: the profile is a pure exponential decay behind a sharp step.
  Real comets have a measurable rise at the front and a length that varies with
  growth rate; here `comet_length_um` is constant and independent of growth rate.
- **Cellular context**: no cytoplasmic autofluorescence texture, no organelles,
  no non-microtubule EB puncta, no cell boundary, no free-diffusing EB
  background. Background is flat or a smooth vignette.
- **Motion**: stage drift is global and rigid. No sample deformation, no cell
  movement, no non-rigid warping.

The practical consequence: **good scores on this suite are necessary, not
sufficient.** They demonstrate that the algorithm handles the geometry,
kinematics, sampling and photon statistics of comet tracking correctly. They do
not demonstrate that it handles a real cell. Validation against real annotated
movies remains required, and this suite's job is to make sure that when a real
movie fails, the cause is not something that could have been caught here.

## Segmentation membership bridge validation

The model-neutral region sidecar is checked against explicit label and point
ground truth, independently of the detector/linker benchmarks:

```bash
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests/test_regions.py -q
```

The exact fixtures include two labelled cells and stable, crossing, mixed,
outside and gap-only tracks. They verify every sampled point label, observed
versus gap counts, informational boundary flags, and the exclusion of entire
cross-region tracks from regional path-speed and growth summaries. Further
checks cover source-QC path-speed exclusions, rejected curation tracks, unknown
calibration, TYX stable-identity assertions, moving object masks, binary
SAM-style adapters, two-/three-mask overlap ambiguity, empty masks/results,
invalid dimensions/dtypes/IDs/coordinates, nearest-pixel ties and image edges,
NPY/TIFF loading, deterministic identities and strict-JSON round trips. Input
result tables, summaries, runtime identity and label pixels remain unchanged.

This suite validates the grouping contract and aggregation denominators. It
contains no learned segmentation inference and does not establish cell-mask
accuracy on native movies, registration quality, cell-identity continuity,
tracking accuracy within cells or biological differences between cells.
Existing detection/linking/dynamics release benchmarks retain their original
meaning because this sidecar does not change those stages.

### Offline cell workbench and publication examples

```bash
PYTHONPATH=python/src .venv/bin/python -m pytest \
  python/tests/test_regions.py python/tests/test_region_viewer.py \
  python/tests/test_ai_cell_context_demo.py python/tests/test_package.py -q
node viewer/region-smoke.mjs out/ai-cell-context/cell-context.html
node viewer/region-smoke.mjs out/ai-cell-context/compartments.html
```

The focused suite and each real-data workbench's 19 browser checks cover native
mask selection, observed-point
counts, track filtering, layer toggles, movie playback, increasing-downward
kymograph time, report export identity, a 390 px viewport, and zero external
requests or browser errors. Source QC remains visible beside fitted quantities.
The two reports and two workbenches are byte-identical on a repeated rebuild.

The optional SAM2.1 video recipe runs locally on all 37 frames of SSBD:11740
with two prompted cells; its source and checkpoint revisions, prompts,
preprocessing, object IDs, and label hashes are in the generated manifest. The
junction channel of that movie repeats one static reference in all 37 frames,
so this run does not validate moving cell boundaries. The result contains 421 tracks: 107 wholly assigned, 8 crossing
between cells, 19 partly outside, and 287 wholly outside the prompted cells.
These are reproducible output counts, not tracking-accuracy estimates. The
separate lattice example samples a published iSCAT movie and preserves its
unknown acquisition cadence as frame units. Both workflows are documented in
`docs/AI_CELL_CONTEXT.md`.

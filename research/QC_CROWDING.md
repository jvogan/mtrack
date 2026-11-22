# Calibrating the same-frame crowding warning

Does a detection's proximity to a same-frame neighbor predict ambiguous links?
With detections held fixed, widening an already permissive linking gate
increases crowding and reduces identity scores. The warning boundary is
`max_in_gate_competitor_fraction = 1 - 1/sqrt(2) = 0.292893`.

## Method

Let `p` be the fraction of detections with a same-frame neighbor inside the
linking radius. Under an endpoint-independence approximation,
`1 - (1 - p)^2` is the probability that at least one end of a link has a
nearby competitor. The warning begins where that probability reaches one half.

The experiment scores six `mtrack.synth` presets with `mtrack.cli.track` and
`mtrack.validate.score`. A gate sweep relinks the same `realistic_tirf`
detections at each radius. A separate density sweep holds the detector
settings and 11.626 px gate fixed while changing `n_microtubules` at seed 2.

This command runs the calculation with the current automatic detector settings.

```bash
PYTHONPATH=python/src .venv/bin/python scripts/qc_crowding_calibration.py \
  --out out/qc-crowding
```

The tables record the run with the listed parameters, and the current command repeats the experiment with today's parameter selection, so its figures can differ.

## Six product-workflow presets

| Preset | Competitors | Warn | IDF1 | MOTA | ID switches | Purity | Target effectiveness |
|---|---:|:---:|---:|---:|---:|---:|---:|
| `easy` | 10.92% | No | 0.859 | 0.761 | 4 | 0.857 | 0.883 |
| `realistic_tirf` | 29.09% | No | 0.914 | 0.872 | 5 | 0.948 | 0.901 |
| `bleaching` | 19.42% | No | 0.690 | 0.555 | 5 | 0.971 | 0.547 |
| `drifting` | 18.04% | No | 0.970 | 0.950 | 0 | 0.983 | 0.962 |
| `crowded` | 37.30% | Yes | 0.853 | 0.805 | 63 | 0.873 | 0.874 |
| `low_snr` | 11.45% | No | 0.612 | 0.518 | 16 | 0.864 | 0.508 |

Across six different imaging conditions, the competitor fraction has
Spearman ρ = 0.086 with IDF1 (two-sided p = 0.87) and ρ = +0.429 with
purity (p = 0.40). Bleaching and low SNR can degrade identities while
detections remain sparse.

## Controlled gate sweep

Each selected result uses the same 1,674 detections at `threshold_snr=5.0`.

| Gate (px) | Competitors | Warn | IDF1 | Purity | Target effectiveness | ID switches |
|---:|---:|:---:|---:|---:|---:|---:|
| 7 | 10.27% | No | 0.849 | 0.938 | 0.817 | 12 |
| 9 | 23.48% | No | 0.921 | 0.954 | 0.905 | 5 |
| 11.626 | 29.09% | No | 0.914 | 0.948 | 0.901 | 5 |
| 12 | 29.57% | Yes | 0.913 | 0.946 | 0.901 | 5 |
| 14 | 32.68% | Yes | 0.901 | 0.930 | 0.896 | 6 |
| 16 | 34.35% | Yes | 0.897 | 0.924 | 0.896 | 7 |
| 20 | 41.34% | Yes | 0.897 | 0.913 | 0.901 | 6 |

The canonical gate puts 487 of 1,674 detections in crowded neighborhoods
(29.092%). At 12 px, the first setting above the boundary, IDF1 and purity
decline slightly. Across the nine gates from 9–20 px, the competitor
fraction has Spearman ρ = −0.828 with both metrics (two-sided p = 0.006).
At 4 px, excluding real motion also reduces IDF1 (0.430) and target
effectiveness (0.299).

Relinking five full-length seeds at 9, 11.626, 12, 14 and 16 px gives the same
direction of change within each seed. From 9 to 16 px, seed 0 goes from
16.08% to 26.75% with IDF1 falling from 0.916 to 0.892 and purity from 0.953
to 0.924. Seed 1 goes from 17.10% to 27.88% with IDF1 falling from 0.917
to 0.898 and purity from 0.951 to 0.919. Seed 2 alone crosses the boundary
at 12 px. Seeds 2 and 4 cross it at 16 px.

## Controlled density sweep

At seed 2 with the detector and gate fixed, crowding increases from 22.33%
at 5 simulated microtubules to 40.00% at 120. Across ten density points, the
competitor fraction correlates with IDF1 (ρ = −0.891), purity (ρ = −0.770),
target effectiveness (ρ = −0.794) and identity switches (ρ = +0.912).

## Limits

The warning is a geometric boundary for ambiguity. Identity quality changes
gradually across it. On the canonical movie, the measured fraction is only
0.197 percentage points below the boundary. A 10,000-draw frame bootstrap
puts 55.12% of draws below it (95% percentile interval 26.21%–31.96%).
So do 31 of 91 contiguous 30-frame windows and 10 of 61 contiguous 60-frame
windows. A value near the boundary is sensitive to the frames sampled.

The correlations describe six named presets, a fixed-detection gate sweep
and a density sweep at one seed. Missing detections, bleaching and low SNR
need their own checks.

# Temporal sampling of the Zenodo EB3 movie

Does a 10 s interval support trajectory-derived growth measurements on this
movie? Median growth is sensitive to the linking radius, and shuffling
frames preserves long tracks. Together with the short comet lifetimes
measured in a separate preparation, these results limit what the movie can
establish about comet identities and dynamics.

## Method

Zenodo 4501412 supplies 127 frames at 512 × 512 px, with TIFF calibration of
0.26666673777779676 µm/px and 10.000061988830566 s/frame. The experiment
estimates detector settings on the complete acquisition, then uses frames
0–58 before the count drop around frame 70 measured by
[`scripts/negative_control.py`](../scripts/negative_control.py).

The recorded experiment uses DoG with `sigma_px=1.369`, `threshold_snr=20.0`,
and 2.7 px separation and edge margin. The linker uses motion prediction,
up to two missing frames per gap and a five-frame minimum track length.
The shuffle and position controls hold the 9.111263 px baseline gate fixed.
The shuffle also holds the detector settings fixed and reorders background-
subtracted frames.

The tables record the run with the listed parameters, and the current command repeats the experiment with today's parameter selection, so its figures can differ.

```bash
PYTHONPATH=python/src .venv/bin/python -u scripts/sampling_check.py \
  --output out/sampling/results.json
```

## Ordered baseline

| metric | exact result |
|---|---:|
| detections | 15,277 (258.932/frame) |
| automatically selected gate | 9.111263 px |
| tracks before five-frame filter | 1,912 |
| tracks retained | 1,219 |
| track length | median 10 frames (IQR 7–17) |
| duration | median 90.0006 s (IQR 60.0004–160.0010) |
| growth segments | 1,299 |
| growth rate | median 5.3810 µm/min (IQR 4.0337–6.6805) |
| interpolated points | 2,503 / 16,083 = 15.5630% |

## Frame-order shuffle

The 15,277 detections and gate are the same in each run. The ordered
baseline has 1,219 retained tracks, with median length 10 frames. The
shuffled runs retain 1,436–1,543 tracks, with median lengths of 10–11
frames. Growth and interpolation increase under shuffling.

| seed | retained / pre-filter tracks | median length (frames) | median duration | growth median (IQR), µm/min | gap fraction |
|---:|---:|---:|---:|---:|---:|
| 101 | 1,436 / 2,368 | 11 | 100.0006 s | 7.5036 (5.0187–10.3107) | 34.0944% |
| 202 | 1,482 / 2,362 | 11 | 100.0006 s | 7.5266 (4.8933–10.5227) | 34.5664% |
| 303 | 1,473 / 2,466 | 11 | 100.0006 s | 7.4984 (4.8712–10.7471) | 33.9111% |
| 404 | 1,456 / 2,372 | 11 | 100.0006 s | 7.4182 (4.8239–10.5600) | 34.4093% |
| 505 | 1,543 / 2,433 | 10 | 90.0006 s | 7.6619 (5.1370–10.7207) | 33.4467% |

## Uniform-position control

Replace each detection's coordinates with independent uniform positions
over the 512 × 512 px field. Preserve each frame's count and use
`max_gap_frames=0` to measure what direct links can produce without
gap closing. The 8–12 retained tracks have median lengths at the
five-frame cutoff.

| seed | retained / pre-filter tracks | median length (frames) | median duration | growth median (n), µm/min |
|---:|---:|---:|---:|---:|
| 101 | 11 / 12,226 | 5 | 40.0002 s | 11.3013 (11) |
| 202 | 12 / 12,347 | 5 | 40.0002 s | 14.7510 (12) |
| 303 | 11 / 12,237 | 5 | 40.0002 s | 11.8953 (11) |
| 404 | 8 / 12,373 | 5 | 40.0002 s | 11.3753 (8) |
| 505 | 12 / 12,428 | 5 | 40.0002 s | 15.3624 (12) |

## Linking-radius sweep

With detections fixed, the 9.111263 px gate is 98.3% of the 9.2700 px
median same-frame nearest-neighbor distance. 48.1246% of detections have a
neighbor inside the gate, above the [29.29% crowding boundary](QC_CROWDING.md).
Of 10,651 emitted steps between consecutive real detections, 1.5022% exceed
1.001 × the residual gate used in this experiment. Their median and 95th
percentile are 3.3114 px and 6.5917 px.

| gate, px | retained tracks | median length, frames | growth median (IQR), µm/min | gap fraction |
|---:|---:|---:|---:|---:|
| 5.000 | 1,349 | 9 | 4.7527 (3.5233–5.7887) | 18.0579% |
| 7.000 | 1,305 | 10 | 5.0953 (3.7321–6.2860) | 16.4296% |
| 9.100 | 1,220 | 10 | 5.3704 (4.0307–6.6750) | 15.5506% |
| 9.111263 (auto) | 1,219 | 10 | 5.3810 (4.0337–6.6805) | 15.5630% |
| 12.000 | 1,137 | 11 | 6.0582 (4.5104–7.9903) | 13.1263% |
| 15.000 | 1,107 | 11 | 6.6369 (5.0680–9.4308) | 10.6871% |
| 20.000 | 1,001 | 12 | 7.7341 (5.6408–12.1543) | 6.8543% |
| 25.000 | 931 | 13 | 9.3206 (6.1909–14.3794) | 3.8548% |
| 30.000 | 874 | 14 | **11.5671** (7.6751–17.8906) | 2.2406% |

At 30 px the estimated growth median is 11.5671 µm/min, the gate is 3.24×
the median same-frame spacing, the retained count falls by 28.3%, and
median length increases by 40%. The sweep cannot identify biologically
correct links.

## Decimation with known identities

Simulate 80 frames at 1 s/frame, 384 × 384 px, with 50 microtubules at SNR 15
and constant growth of 15 µm/min. The simulation omits catastrophe, pause,
field-boundary catastrophe, drift and bleaching. Detect at full rate, thin
the detections and rescale the frame interval by the same factor before
relinking.

| factor | interval | retained tracks | auto gate | growth (µm/min) | bias vs. 15 µm/min | IDF1 |
|---:|---:|---:|---:|---:|---:|---:|
| 1× | 1 s | 75 | 5.664 px | 14.9927 | −0.0490% | 0.9076 |
| 2× | 2 s | 65 | 12.199 px | 14.9922 | −0.0517% | 0.9298 |
| 3× | 3 s | 60 | 17.633 px | 14.9941 | −0.0396% | 0.9097 |
| 5× | 5 s | 49 | 28.796 px | 14.9997 | −0.0019% | 0.9202 |
| 10× | 10 s | 42 | 57.355 px | 14.9983 | −0.0113% | 0.7535 |

The median remains within 0.052% of the simulated rate across the ladder.
At 10× decimation, IDF1 falls to 0.7535 and purity to 0.7692. Accurate
ensemble growth in this simulation can coexist with identity errors.

## Limits

Meka et al. report stage means of 11.124–14.976 µm/min and
comet-duration half-lives of 2.835–3.796 s in a separate preparation.
At the Zenodo calibration, those means imply 6.9525–9.3601 px per frame
using `step_px = speed_um_min * interval_s / (60 * pixel_size_um)`.
An exponential duration model gives one-interval survival of
8.67–16.11%. Survival across the four intervals required by the five-frame
filter is 0.00566–0.06728%. Survival to the ordered track median of 90 s
is 2.78×10⁻¹⁰ to 7.29×10⁻⁸.
[Meka et al. (2022)](https://doi.org/10.1016/j.celrep.2022.110686)

The lifetime probabilities depend on a preparation-specific prior, and the
observed median comes from retained tracks. This movie has no annotated
comet identities. The shuffle tests whether long tracks can occur without
chronological order. It cannot determine the accuracy of the original links.
The uniform control tests direct links only. The decimation simulation
isolates sampling interval in a clean population with persistent comets.

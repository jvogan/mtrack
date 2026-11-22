# Controlled real-background injection benchmark

The `mtrack.hybrid.v2` benchmark (2026-08-11) measures synthetic comets
in transformed backgrounds from two fluorescence acquisitions. One acquisition
supplies the development cases and the other supplies the holdout cases.
The files contain numerical measurements.

This is stronger than a fully synthetic benchmark because the background
statistics come from real acquisitions, and weaker than human annotation of
native comets. It supports detection, localisation, identity, and selected-track
growth-rate claims only for injected comets at the exact audited operating
points. It does not establish native-comet precision, biological event rates,
catastrophe/rescue accuracy, or broad biological generalisation.

## Data split and selection

- Development: *Example data from timelapse fluorescence imaging experiments*
  by E.K. Mahlandt, J.J.G. Arts, and J. Goedhart,
  [DOI 10.5281/zenodo.4501412](https://doi.org/10.5281/zenodo.4501412),
  CC BY 4.0. Frames 91–126 of the EB3-GFP nocodazole movie, all after the
  nocodazole addition, were cropped. Seeds 11, 29 and 47.
- Holdout: *Live-cell imaging of LLC-PK1 cells microtubule dynamics* by
  Alejandro Linares,
  [DOI 10.5281/zenodo.6850280](https://doi.org/10.5281/zenodo.6850280),
  CC BY 4.0. Frames 65–100 of the healthy mEmerald-EB3 acquisition were
  cropped. Seeds 101, 131 and 167.

Each seed draws one 256 × 256 crop position uniformly at random and also sets
the injected tracks and the phase scramble. The protocol records the frame
windows, seeds, scenarios, source, runtime and scoring policy.

For the controlled rows, a real low-frequency background was combined with a
seeded Fourier-phase-scrambled high-frequency residual, scaled to the recorded
DoG-response noise and quantised to the source dtype. Deterministic synthetic
comets were then injected. The source creators do not endorse these numerical
derivatives.

## Results files

| file | SHA-256 |
|---|---|
| `development.json` | `127ac37a8db6eee714bd623dc11142756e404a1050869785770099c3e99ccb31` |
| `holdout.json` | `68eaaa475ad17730bfdf98a55e7a0cbf02f38c7553d1b45048f6a754d7a51eec` |
| `protocol.json` | `ad606ec22ba6ae408da25e765052bec416948c5de207023f12e543f74d2acfdd` |

The JSON files hold null values directly and carry the complete protocol and
receipt block.

Protocol fingerprint:
`17867c4b48d67be2ae421776eb42b1a34ff738613c3c889ff334aaa2f7a9fc10`.
The protocol receipts pin 24 executable source files, nine runtime versions,
both input-file hashes, frame windows, seeds, scenarios, and scoring policy.
Because they pin the source that produced these results, the protocol does not
validate against a later source tree.

Each phase contains 63 rows: three coupled crop/truth/phase seeds, seven
scenarios, one raw-background automatic run, and two controlled
phase-scrambled operating points. All 42 controlled rows per phase passed a
36-frame, zero-candidate background audit at their exact resolved parameters.
All 21 raw rows are retained only as qualitative background-assisted upper
bounds; their prediction-denominator and growth fields are null.

## Interpreting the results

Two columns, `growth_growth_rate_est_mean` and `growth_growth_rate_true_mean`,
are null in every controlled row. The scorer supplies the reported relative
mean and median errors, KS statistic and path-length inflation.

Development transformed backgrounds clipped 3.60–5.75% of pixels low, and one
seed achieved only 13.7–14.7 SNR for nominal 18–24 strata. Holdout transform
clipping was 0–0.0301% and achieved SNR matched its targets. Compare rows using
the recorded achieved SNR and clipping receipts, not scenario labels alone.

The transformed background has real low-frequency structure but deliberately
destroyed high-frequency morphology and temporal correlations. Injected signal
is a deterministic mean signal with no separately calibrated photon shot noise.
The three seeds are coupled technical realisations, not biological replicates;
the two movies are separate acquisitions, not independent laboratories.

See [`docs/VALIDATION.md`](../../docs/VALIDATION.md) for the results and what
they support. A new protocol goes to a new path and needs a new, unviewed
holdout for any claim of independent confirmation.

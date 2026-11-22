# Review-gallery demo (simulated)

This directory holds a tiled review page built only from simulated data. Open
[`review-gallery.html`](review-gallery.html) in a browser. The page is one self-contained file
of 2.6 MB: it makes no network requests and needs no install.

## What it shows

Nine tiles. Six are EB-comet movies from the `mtrack.synth` presets with their
fixed seeds; three are the planes of one simulated z stack. Every movie was
tracked with the explicit DoG parameters in [`manifest.json`](manifest.json).

| Tile | Case | Tracks | QC verdict | Warning flags |
|---|---|---|---|---|
| easy | sparse, bright comets | 21 | warn | many_short_tracks, drift_not_estimable, few_tracks, catastrophe_near_sampling_ceiling |
| realistic TIRF, 1 s frames | a 1 s frame interval where the others use 2 s | 36 | warn | many_short_tracks, noise_dominated_tracking, catastrophe_near_sampling_ceiling |
| crowded | 90 comets in 256 x 256 px; 120 frames, so the preview keeps every 2nd frame | 507 | warn | many_short_tracks, noise_dominated_tracking, catastrophe_near_sampling_ceiling |
| low SNR | SNR 2.5, where detection loses comets | 35 | warn | many_short_tracks, many_interpolated_points, linking_too_permissive, drift_not_estimable, noise_dominated_tracking, catastrophe_near_sampling_ceiling |
| drifting, 45 frames | stage drift; shorter than the others, so it reads ended first | 40 | warn | many_short_tracks, catastrophe_near_sampling_ceiling |
| bleaching, no calibration | photobleaching, loaded without calibration, so rates are in px/frame | 48 | warn | no_calibration, many_short_tracks, drift_not_estimable, dynamics_skipped_no_calibration |
| z plane 0 of 3 | z plane 0: 0.55 of the in-focus signal, blurred by 1.6 px | 13 | warn | many_short_tracks, drift_not_estimable, few_tracks, catastrophe_near_sampling_ceiling, z_plane_2d |
| z plane 1 of 3 | z plane 1: in focus | 13 | warn | many_short_tracks, drift_not_estimable, few_tracks, catastrophe_near_sampling_ceiling, z_plane_2d |
| z plane 2 of 3 | z plane 2: 0.7 of the in-focus signal, blurred by 1.1 px | 13 | warn | many_short_tracks, drift_not_estimable, few_tracks, catastrophe_near_sampling_ceiling, z_plane_2d |

On the page you can:

- play all tiles together, step frame by frame, and type a frame to go to;
- switch from frame sync to time sync once the uncalibrated tile is hidden
  (time sync needs a known frame interval on every shown tile);
- take one tile out of sync to scrub it alone, then put it back;
- click a tile to open that movie large in the page, with its numbers, flags,
  tracks and identity under **Details** and **Copy for chat** to ask for it in
  the tracks viewer.
- sort and filter by label, group, QC verdict, flag or review mark;
- mark each movie keep, needs fix or exclude, add a note, and export the
  marks as CSV or JSON.

## What it does not show

- The movies are simulated. Rates on the page describe simulator settings,
  not a biological condition.
- Every simulated movie carries at least one QC warning, so no tile reads
  pass. The tiles differ in which warnings they carry.
- The z stack is one simulated movie rendered at three focus settings. Each
  plane was tracked on its own; nothing links tracks across planes, and the
  page says so.
- The previews are downsampled to at most 144 px and
  60 frames. They are for triage; the full tracking viewer
  (`mtrack.viewer.write_html`) shows every frame at full size.

## Make your own

```python
from mtrack import gallery
# results: name -> mtrack.track(movie, method="dog", keep_movie=True)
items = [gallery.from_result(r, label=name, group="control") for name, r in results.items()]
items += gallery.z_planes("stack.tif", axes="TZYX", track={"method": "dog"})
gallery.write_html(items, "review.html", title="EB3, 12 cells")
```

## Rebuild

```bash
PYTHONPATH=python/src .venv/bin/python scripts/demo_review_gallery.py
```

`python/tests/test_gallery.py` checks this directory against its manifest.

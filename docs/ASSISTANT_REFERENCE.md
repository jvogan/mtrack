# mtrack assistant reference

The skill (`skills/microtubule-tracking/SKILL.md`) is what an assistant loads:
it routes each request to a tool. This page holds the detail behind it: the
strategy at each stage, the full flag table, curating with the person, the
gallery, kymograph review and fixes for failures. No host loads this page.

## Route details

- "Track this movie": pass `assay` only when the person named the
  preparation. A long or unfamiliar movie: `max_frames=30` first. A folder
  the connector cannot read: ask the person to copy the movie into one it can
  (§7).
- "How many comets per frame?": the result's
  `qc.detections_per_frame_at_threshold`, at its threshold. If
  `detection_count_threshold_dependent` fired, the count depends on the
  threshold, and `qc.detection_count_log_slope_bracket_detections_per_frame`
  holds its range.
- "Can I trust this?": each `mt_check` call adds its sweep to the check file
  beside the result. Do not re-track to explain a spread.

## No label named: the validation behind the bounds

Call `mt_track` without `marker_mode`. mtrack measures how many bright pixels
are still bright 3 frames later (comets move on; filaments stay). The
validation behind the bounds (`scripts/marker_guess_validation.py`):
17 real comet movies 0.17 to 0.53, the one real filament movie 0.73,
simulated filaments 0.81 to 0.85, drifting or not; comets need 0.035 to 0.55
(noise sits at 0.02), filaments 0.68 or more.

## Custom analysis on a result

Work in a cell with pandas and matplotlib, from the run's files. Write every
output to the session workspace.

- `<prefix>_segments.csv`, one row per phase: `kind` (`growth`, `pause`,
  `shrink`), `start_frame`, `end_frame`, `duration_s`, `length_um`,
  `speed_um_min` (the growth rate on `growth` rows), `r2`. A `backward` row is
  not shrinkage.
- `<prefix>_tracks.csv`, one row per track. `mean_path_speed_um_min` is path
  speed, not a growth rate.
- `<prefix>_points.csv`: `track_id, frame, t_s, y_px, x_px, y_um, x_um, gap`.
- Filter on the two status columns: drop rows whose `track_review_status` is
  `rejected`, and use rates only where `growth_rate_status` is `usable` or
  `usable_with_caveats`. A blank physical cell is unknown, never zero.
- No CSVs in the run: read its `result.json`. `tracks[]` holds `points`,
  `segments` and, after curation, `status`; the growth status is
  `qc.trust.growth_rate.status`. Or pass `csv_prefix` in the run's folder on
  the next `mt_track` or `mt_apply_curation`.

## Results and figures: biology first

`mt_track` (with no `output_path`) opens its reply with a table of
biological measurements: growth speed, tracked growth lifetime and length
per growth, comet density, new comets per area and minute, comet disappearance,
growth direction, and, when the cell has processes, the share of growth
segments in processes that head away from the cell body and the speed in the
cell body against the processes.
Each row carries its n and spread or 95% interval; a row the movie cannot
support is listed under "Not measurable" with the reason.

- Results: that table's rows, in plain words, follow the growth-rate status
  line. Tool settings and checks fit one sentence ("stable within 2.6% across
  detection thresholds"); they are not rows.
- Asked for a figure: plot the biology. In a cell:

  ```python
  from mtrack import biology
  doc = biology.measure("<result.json>", "<movie path>")  # the movie outlines the cell
  print(biology.format_table(doc))
  biology.summary_figure(doc, "<workspace>/growth_summary.png")
  ```

  It draws growth speed, lifetime, length, direction, density over time and
  the away-from-cell-body share; each title states the measurement and its
  number. Custom panels follow the same rule: a title is a plain statement of
  the measurement with its number ("Growth speed 20.3 µm/min, median of 1540
  growths"), axes carry units.
- Panels and rows are titled with the measurement; the settings (linking
  distance, detection threshold, segment length) are in the result file.
- Tracked growth lifetime and length end when comets cross or blur (30%
  short at neuron density): they are tracked lifetimes and lengths, not the
  microtubule's growth lifetime, and crossing rates differ between conditions.
- A withheld growth rate withholds the speed, lifetime, length and direction
  rows too; the table prints "withheld" with the reason.
- When links are unreliable (comets too close or too far apart to follow, or
  tracks that zigzag), new comets and comet disappearance are withheld as
  well: broken tracks add starts and endings. The row prints the reason.
- A group table does not compare comet density when a movie's noise bound
  passes 50% or the groups' bounds differ by over 5 points; its "not
  compared" reason says which, and a difference computed by hand has the
  same noise.
- The cell outline is checked against the comets. When it fails, density, new
  comets, the share heading away from the cell body and the body-against-processes speed say "not
  measured" with the reason.
- Comet density counts detections, not kept tracks; it reads 7-9% low at
  neuron density on simulation.
- Definitions: `doc["measurements"][name]["definition"]`.
## Strategy guide: defaults first

Use the default at every stage. Switch only when the user asks for an
alternative or a named QC flag points to one; the result records every setting
that ran, and `mt_methods` writes them into the methods paragraph. Each alternative below states the evidence this repository has for it
and what that evidence does not cover. Figures are from `docs/VALIDATION.md`;
they are simulator results unless a line says otherwise.

**1. Route by marker.** A named marker wins. Otherwise mtrack judges comets
from the image and asks only when it sees filaments or cannot tell (No label
named).
- EB1, EB3 or another +TIP comet: `mt_track(..., marker_mode="comet")`.
- Persistent labelled tip: `marker_mode="labelled_tip"` with a reviewed
  `growth_direction_yx`; without it directional dynamics are withheld.
- Lattice label, single filaments resolvable: `mt_kymograph(...,
  marker_mode="lattice")`, then human review.
- Dense lattice, no single filament resolvable:
  `mtrack.filaments.detect_filaments` in a cell, geometry only.

**2. Detector.** Default `method="dog"` for every marker mode; omit `method`.
DoG found more comets than steerable in each of these comparisons
(DoG / steerable):
- detection F1, `realistic_tirf`: 0.946 / 0.660 (0.621 scored tip to tip)
- detection F1, `crowded`: 0.913 / 0.730
- detection F1, ISBI microtubule challenge, SNR 7, low density: 0.971 / 0.379
- recall on a real EB1 movie against a TrackMate reference (a tool output,
  not human ground truth): 0.926 / 0.623

Caveat on the default: on a movie with structured background (`cil-40366-eb1`)
DoG's automatic threshold is the noise floor, which keeps background texture. On
all 93 frames of `cil-40366-eb1` it is 5.3 and keeps 43,707 detections (470 per
frame); with a pixel size supplied, the run withholds the growth rate because the
comets are too close together to follow. The "30–40 comets" a person counted come
from one 200×200 px crop of one frame, and the full frame is 8.4 times that
area. In the one crop with a recorded position, the visual count is 25–35 per
frame; threshold 10 finds 25–30 detections there, 8 finds 33–41, 12 finds
15–19 and 27.5 finds none. That is face validity on one unblinded crop, not
ground truth. At the automatic threshold the count's log-log slope is 1.20, so
the result carries no `detection_count_threshold_dependent` flag: check the
overlay before a count.

- When `detection_count_threshold_dependent` appears, do not switch detector
  as a reflex; steerable is not the remedy. The tracking call has already
  re-detected at two other thresholds, and the growth line states what that
  did to the rate (a routine note when it moved less than the expected
  error). Ask the person to count comets in one crop only
  when the count itself is the quantity, or the line says no other threshold
  gave a rate; then set `threshold_snr` to the value whose detections match.
  A picture a tool returns shows one crop or frame; mtrack's counts cover
  every frame. For a result whose sweep found no plateau (a `static_background`
  threshold source, which this version reads and does not write), the connector's
  reply carries a `THRESHOLD CAVEAT` line with the `threshold_snr` the run used,
  and the sweep's suggestion beside it when they differ. Every summary carries a
  `Detection threshold: threshold_snr=<value> (<who chose it>)` line: that
  value, not the sweep's suggestion, is the threshold the run used.
- `"steerable"` when the plus-end position, comet length or orientation is the
  measured quantity, always with `coordinate_source="tip"`. Evidence: its tip
  RMSE was 0.52–0.80 px on five presets, while the DoG centroid sits about
  1.9 px behind the tip; its recall was 0.59–0.66 of DoG's. Not covered:
  real-movie tip accuracy.
- `"log"` only as an isotropic cross-check on detection counts. No accuracy
  figure exists for it here.

**3. Linker.** Default `link_method="lap_motion"`, the linker behind every
validation figure.
- `"lap_brownian"` only for diffusive objects, never growing plus ends. No
  comet comparison exists for it.
- `"trackpy"` needs the optional `trackpy` extra installed in an environment
  the user chooses, never Claude Science's own. No comet comparison exists.
- `linking_too_permissive` withholds the growth rate when detections crowd
  inside the gate or tracks merge; a gate that is only wide is a caveat.
  The tracking call follows that advice itself: it re-links at the distance
  the rule names until the checks pass (the line then says which distance it
  set and why) or no tested distance passes (the line names the need for a shorter
  frame interval, and only detection counts are reliable). Do not re-run it at another
  distance by hand.

**4. Coordinate.** Default `coordinate_source="centroid"`. `"tip"` needs
`method="steerable"`; DoG and LoG refuse it. `"auto"` uses the tip only when
the detector supplied one. Evidence: plus-end growth-rate median bias averaged
−0.7 % for the steerable tip and −3.4 % for the DoG centroid over six presets.

**5. Cell or compartment context.** Default: none; the field is one
population. When the user has masks or asks to compare cells, produce an
integer label image outside mtrack, then call `mt_regions`. mtrack runs no
segmentation model. micro-SAM, InstanSeg, Cellpose and SAM 2.1 are examples,
none validated here. Evidence: membership is exact for the masks given
(`python/tests/test_regions.py`). Not covered: mask accuracy. The October
examples ran Cellpose-SAM v2, Cellpose-DINO and SAM 2.1 on one field whose
junction image does not move (`docs/AI_CELL_CONTEXT.md`).

```python
# Visible cell, in the environment where the user's segmentation tool lives.
# Do not install a model into Claude Science's mt-track environment.
import numpy as np, tifffile
labels = ...   # integer YX array: 0 outside, one positive ID per cell,
               # same H x W pixel grid as the tracked movie
tifffile.imwrite("/absolute/path/cells.tif", np.asarray(labels, dtype=np.uint16))
```

```text
mt_regions(result_path="/absolute/path/run.mtrack.json",
           labels_path="/absolute/path/cells.tif",
           movie_path="/absolute/path/movie.ome.tif",
           output_path="/absolute/path/cells.regions.json",
           model="Cellpose-SAM", checkpoint="<revision>",
           input_channel="<channel the masks came from>",
           review_status="unreviewed")
```

- Cellpose models are trained on CC-BY-NC data. Cellpose's `_seg.npy` is a
  pickled dict that mtrack refuses: save its `masks` array with
  `tifffile.imwrite`.
- SAM-style overlapping binary masks: one label image cannot keep their
  overlap. Use `regions.labels_from_masks` in Python (AI cell and compartment
  context, below).
- A TYX stack needs one plane per analysed frame and
  `temporal_identity_confirmed=true`, and only when a video segmenter or cell
  tracker kept each cell's ID.
- Resize masks to the movie's pixel grid with nearest-neighbour sampling first.
- `review_status` appears on the page under **Details › Notes & help**. The page is light by
  default; `theme="dark"` or `"auto"` changes it. The imagery stays on black.

**6. External point detector.** Default: mtrack's own detector; omit
`detections`. When the user has detections from another tool, link them in
Python: `mtrack.track(movie, detections=table, detector={"name": "spotiflow",
"version": "0.6.0", "checkpoint": "general@0.6.0"})`, or
`mt_track(..., detections_path="/abs/spots.csv", detector_name="spotiflow",
detector_version="0.6.0", detector_checkpoint="general@0.6.0")`. The table
needs `frame` (0-based source-file frame), `y_px` and `x_px` (0-based pixels,
row then column); `t`, `y` and `x` are read as those. A table with `X`, `Y` and
one `Slice` or `Frame` column is Fiji Results when its header holds only those
three, starts with Fiji's blank row-number column, or holds a Fiji measurement
such as `Mean`: it is read with frames from 1 and needs `fiji_results_units`.
Convert µm, 1-based frames or (x, y) order in any other table first; mtrack
refuses rather than guesses. `mt_track` refuses `method`, `sigma_px`,
`threshold_snr` and `correct_drift` with `detections_path`, and refuses
`detector_name` values `dog`, `log` and `steerable`. The reply opens with an
`EXTERNAL DETECTOR:` line naming the tool and the file's SHA-256; it applies
to every number that follows. Evidence: fed mtrack's own detections, this path
reproduces the built-in run exactly. Not covered: the external detector's
accuracy. Every such result carries `detection_quality_unassessed`.
`examples/spotiflow_detector.py` writes this table from Spotiflow
(`docs/INTEROP.md`, "A worked example: Spotiflow").

**7. All of the field, or part of it.** Default: the whole field; omit `roi`.
- A corner or one cell: `roi`. Work the rectangle out from the frame size,
  which every result summary line gives as `<width>×<height> px` (the 30-frame
  preview reply has it). `roi` takes rows from the top first, then columns
  from the left: `[y0, x0, y1, x1]`.
- An area drawn in Fiji: `roi_file` (a `.roi` or `RoiSet.zip`) in place of
  `roi`.
- Named tracks: track the whole field, have the person mark them (⌘-click or
  Ctrl-click a track), turn on Only marked in Layers to show only those, and
  in the File menu, under More, set Tables hold to Marked.

Pass the region in source pixels:
`mtrack.track(movie, roi=(y0, x0, y1, x1))` for a rectangle, or a polygon
`roi=[(y, x), (y, x), (y, x), ...]`; or `mt_track(..., roi=[[y0, x0, y1,
x1]])` for a rectangle and `roi=[[[y, x], [y, x], [y, x]]]` for a polygon
(up to 64 non-overlapping shapes). Detections outside are dropped before
linking. `roi` together with `correct_drift=True` is refused, because the
region is in source pixels and drift correction moves every detection; for a
drifting movie, track the whole field with `correct_drift=True`. The reply opens with an `ANALYSIS REGION:` line giving the fraction of
the field, the area and the detections dropped; the result carries
`roi_restricted`. Counts are the region's, its share of the field is
`summary.analysis_region.fraction_of_field`, and per-area values divide by
the region's area. For membership in segmented cells after tracking the whole
field, use `mt_regions` (stage 5) instead. Evidence: growth-rate medians match
the whole field, and catastrophe estimates read 0.85 to 0.95 of in-region
truth, never inflated by the boundary (`docs/SCIENCE.md` §2.7).

## Real-data catalog and selected demos

Use the catalog when the user asks what published material is available, or
names a movie by what it shows ("the EB3 time lapse with nocodazole"):

```
mt_dataset_catalog(tags=["microtubule", "real-optics"], limit=20)
mt_dataset_catalog(query="nocodazole")
```

The catalog returns registry metadata only. It does not download a movie or run
an analysis. Read each entry's licence tier, calibration completeness, reference
status, checksum, frame count, and stated workflow limit before choosing it.
A tool-generated reference is not human ground truth. To answer a
question about a named movie, run it: `mt_demo(dataset_id=…)` for one of the
four demo ids below. In Claude Science, where the checkout is read-only, `mt_demo` saves a download and its result in
`/tmp/operon-sandbox/mtrack/demo`. Any other entry is not a
file until someone downloads it:
for an entry whose `access.movieKind` is `file`, ask the person to run
`.venv/bin/python -m mtrack.datasets fetch DATASET_ID` in a terminal in the
checkout, which verifies the download and writes `data/<access.filename>`; if
setup's `✓ Python` line named a different interpreter, the command is
`PYTHONPATH=python/src /that/interpreter -m mtrack.datasets fetch DATASET_ID`;
then call `mt_track` on that path with the entry's calibration. A figure in
the entry's notes or in a repository document is not this run's number.

For a general **"show me a demo"**, start with the simulated movie, whose
answer is known:

```
mt_synth()
```

It simulates an EB-comet movie, tracks it with the shipped pipeline and scores
the result against the truth in a few seconds, with no download. At the default
seed its growth rate is usable with caveats, about 5% below the known answer.
Then, if the person wants real imagery, show the real-data choices:

```
mt_demo_menu()
```

This is immediate and read-only. Its first line offers `mt_synth`
(`startWith` in structured content); then it lists the four selected
direct-demo dataset ids, the default, calibration, licence tier, what each
movie can show, and why its demo run gives no growth rate. All four are
examples of movies that cannot give a rate: on their first 60 frames each demo
run withholds it. Present them that way. The direct-demo menu is a subset of
the full registry and is not a benchmark set. Then call
`mt_demo(dataset_id=...)` for the user's choice. If the user explicitly asks to
run the default, call `mt_demo()`.

The registered demos ran the steerable detector; `mt_track` defaults to DoG.
Every demo figure below comes from that steerable run. Compare a demo number
with an `mt_track` result on the same movie only after telling the person the
two runs found comets with different spot detectors.

Do not fetch test data in a shell first. `mt_demo` resolves the registered
dataset, applies its licence gate, verifies the movie bytes, tracks at most 60
frames by default, caches the result and viewer bundle, and requests the
viewer.

Each dataset supports different uses:

- `zenodo-4501412-eb3-timelapse` is the default, with verified 0.2667 µm/px and
  10 s/frame calibration. Its demo run withholds the growth rate: a comet
  growing at 20 µm/min moves about 12.5 px per frame, farther than the linking
  distance, so the fastest comets are cut off, and the spots are too crowded
  for a longer distance. Use it to demonstrate loading, tracking, overlays, QC,
  and review. The source provides no reference rate for this movie and does not
  state its cell type.
- `cil-40366-eb1` has 2 s/frame temporal sampling and an unknown pixel size. Its
  result keeps `calibration.pixelSizeUm` null and withholds the growth rate
  (the pixel size is unknown, and the spots are too crowded to link), so the
  demo reports no speed; a speed from another run of it can only be in px/min. It is also
  a difficult widefield/background case where automatic detections are highly
  threshold-sensitive and must be checked against the overlay. On its first 60
  frames the automatic DoG threshold is 5.3 and keeps about 500 detections per
  frame, many on faint background texture (strategy guide, stage 2).
- `ssbd-11740-venus-eb1` records 0.04 µm/px and 3 s/frame; the
  Venus-EB1 comets are channel 1 of its TCYX movie. Its upstream licence
  statements conflict, so the registry conservatively tiers it non-commercial.
  It is an exploratory calibrated workflow example, with no human tracking
  ground truth. Its demo run withholds the growth rate: at 3 s/frame a comet
  growing at 20 µm/min moves 25 px per frame, farther than the linking
  distance. Its output is not an accuracy result. Local personal
  use requires one explicit argument:

  ```
  mt_demo(dataset_id="ssbd-11740-venus-eb1", allow_noncommercial=true)
  ```

  Require the argument explicitly. Keep these movie bytes gitignored and never
  commit or redistribute them.
- `zenodo-6850280-llcpk1-apoptotic` records 0.043 µm/px and 2 s/frame from the
  deposit prose, with `TYX` axes fixed by the registry. Use it for calibrated
  overlay review, parameter-sensitivity checks, and manual curation. Its
  verified 60-frame demo run (steerable detector) withholds the growth rate (a
  comet growing at 20 µm/min moves 15.5 px per frame, farther than the linking
  distance) and also raises `many_short_tracks` (a routine note), `low_snr` and
  `noise_dominated_tracking` (caveats). Its demo numbers are not an accuracy
  result, and this single apoptotic-cell movie shows no apoptosis effect.

The `mt_demo` reply opens with the run's two trust lines. Read them and
`capability.primarySummary` before quoting any number, then `reportedSpeed`
(null, with a note, when the growth rate is withheld), `cache.movie`,
`cache.result`, `calibration`, and `status`.
`offline` means the dataset is unavailable locally and includes the exact fetch
command. `ready` carries `visibleMountConfirmed: false`: no panel is
confirmed visible. `mt_export_viewer` on the returned viewer bundle writes the
page. A second identical call should say
`cache.result: "verified-hit"` and must not track the movie again.

## AI cell and compartment context

When the user supplies an integer label image, `mt_regions` (strategy guide,
stage 5) is the one-call route. Use `mtrack.regions` in a visible Python cell
instead when the masks are overlapping binary masks, when regions need names,
or when several layers (cells, nuclei, a peripheral band) are compared. Keep
tracking in mtrack; use the segmentation for spatial context. Read
`docs/AI_CELL_CONTEXT.md` for the working real-publication example and
optional SAM2 video recipe.

```python
from mtrack import regions, region_viewer
cells = regions.load_region_labels("/absolute/path/cell-labels.tif")
groups = regions.assign_regions(result, cells, provenance={
    "model": "exact checkpoint supplied by the segmentation workflow",
    "review_status": "AI proposals",
})
region_viewer.write_html(result, cells, "/absolute/path/cell-context.html",
                         movie=raw_movie, title="EB1 by cell")
```

`result` is the existing tracking result and `raw_movie` is the same loaded
source movie. Import SAM binary masks with `regions.labels_from_masks(records)`
and preserve that wrapper so overlap ambiguity is retained. Integer labels use
YX or TYX source-pixel coordinates; TYX requires
`temporal_identity_confirmed=True` only when a video segmenter or cell tracker
has preserved cell identities. Record model revision, source/channel/frame
mapping, prompts, transforms, and review in provenance. A static YX mask is a
fixed spatial partition, not a measured moving cell boundary.

The sidecar reports point membership, gaps, overlaps, and mixed/crossing
tracks. Only wholly assigned, non-rejected tracks contribute whole-track
regional rates. Read its source QC alongside the regional summaries. For
nuclei or other compartments, use a separately identified label layer; a
geometric peripheral band must state its width and boundary definition. Show
the exported HTML artifact, with masks, source movie, cell filtering, track
selection, and proposed kymograph previews. The `mt_regions` reply carries the
same artifact when `movie_path` is given, and states four limits in every
reply that apply to any per-cell number.

## Other tools' tracks, points and masks

`docs/INTEROP.md` has one recipe per tool.

- "Use my Cellpose masks": the label-image route above (`mt_regions` or
  `python -m mtrack.regions`) with an integer TIFF on the movie's pixel grid.
  Masks group comets; they never change a rate.
- "Use my Spotiflow spots": `mt_track` with `detections_path` and
  `detector_name`.
- "I already tracked this in TrackMate", "compare with TrackMate":
  `mt_import_tracks` with the movie, the XML (GEFF or a `track_id, frame,
  y_px, x_px` CSV also work) and `tracker_name`; `compare: true` adds mtrack's
  run. Its first line is the comparison, and matches come with their rule.
  Tracks go in `tracks_path`, not `detections_path`.
- "Export for napari" (or TrackMate, GEFF, CTC): `mt_export`; give its path
  and open line. Pass `movie_path` when the movie is not beside the result, so
  the napari line opens it with the tracks.
- "Open this in Fiji", or the viewer's pasted "Open … in Fiji" request:
  `mt_export` with `to: "imagej"`; its reply gives the open line. For pasted marks,
  call `mt_marks` on the paste with `result_path`, then pass the file on its
  "Marks file:" line as `marks_path`. Kymograph records go in
  `kymograph_paths`.
- Fiji files: a `.roi` or `RoiSet.zip` goes in `roi_file`, areas on `mt_track`
  (track inside them) or `mt_regions`, lines on `mt_kymograph` in line mode,
  where the line's width sets the strip width. A Fiji Results table of points
  goes in `detections_path` with `detector_name`; ask whether its X and Y are
  pixels or µm and pass `fiji_results_units`, never a guess. The viewer's
  "Bring my Fiji selections" request asks for viewer marks: call `mt_marks`
  with `roi_file` and `result_path`. It skips the selections mtrack exported
  (tracks, comets, analysis regions, kymograph lines) and says how many. A
  selection keeps a short plain Fiji name (a letter, then up to 15 letters,
  digits, `_` or `-`); others become `fiji1`, `fiji2` with the note
  `Fiji: <name>`. A Fiji file does not record its movie, so the reply names the
  movie it used. It gives a mark block for Marks › Clipboard › Paste marks and an
  `mt_export_viewer` call with `marks_path`, which opens the tracks viewer with
  those marks.
- "Track with Trackastra": Trackastra links masks. Run it in its own
  environment on mtrack's comet discs (`mtrack export result.json --to ctc -o
  discs/`) or inside TrackMate, then import its GEFF or napari tracks. Never
  install a model into mtrack's environment.

mtrack refuses supplied positions that sit on background, fit better with x
and y swapped, or fit better one frame off; the refusal names the fix. mtrack
cannot check another tool's accuracy; the review page shows its positions on
the movie. Frames are 0-based source frames on import and export.

## 0. Environment

The Python cell route, for a person who asks to see or edit the code, uses the
**`mt-track`** conda environment. Confirm once per session before using it:

```python
import mtrack, numpy, pandas
print(mtrack.__file__)
print([n for n in dir(mtrack) if not n.startswith("_")])
```

If that import fails, the `mt_*` tools still work; tracking code written in
a cell has none of mtrack's checks. `mt_track` and `mt_kymograph`
do not need this import. For editable Python,
finish the explicit Python setup in `docs/INSTALL.md` after fully quitting
Claude Science. If the top-level helpers below are missing from `dir(mtrack)`,
use what the second line printed.

**Formats.** Read directly: `.tif`, `.tiff`, `.ome.tif`, `.ome.tiff`, `.stk`
(MetaMorph — common for published EB3 data, so reach for it rather than asking
for a conversion), `.npy`, and `.mp4`/`.avi`/`.mov`/`.mkv`/`.m4v`/`.wmv`. A video
container also needs a codec imageio does not ship; if a load fails saying so,
ask for a TIFF of the original acquisition rather than installing a codec —
video compression has already destroyed the 16-bit intensities every SNR
number depends on, so treat any figure from a video as qualitative. The
microscope files `.lsm`, `.nd2`, `.czi`, `.lif`, `.oib` and `.oif` are read
directly, with the pixel size and frame interval from the file's own metadata;
`params.load.metadata_fields` names the fields read. A file that holds several
images asks which image to open and lists up to 40, with the zero-based
mtrack index and the one-based Fiji series number for each. Pass the
mtrack index as a number in `series`, or give the Fiji or Bio-Formats title
as text, for example `file.czi #2`, `file.nd2 (series 2)` or `Series 2`
for index 1. A string is read as the image's name, digits included,
unless it has the form `index:N` or `name:TEXT`, which is read as the command
line reads it; the list can shorten or escape a name. Without its reader
package, the error gives the install command; pass it on rather than
converting the file.

Two loader rules change what a TIFF yields. A colour TIFF (RGB or RGBA) is
refused, even when its samples are equal, because a colour export holds 8-bit
display values; the error says to analyse the original grey-scale acquisition,
or to choose one sample with `axes` (`S` replaced by `C`, for example
`axes="TYXC"`) and `channel`. ImageJ's `fps` field is the animation
playback speed, not the acquisition rate, so mtrack never reads it as a frame
interval: a file with `fps` and no `finterval` loads with the time axis
uncalibrated. Ask for the frame interval instead of deriving it from `fps`.

## 1. Decide what you are measuring

**Ask what is labelled before choosing a method.** The marker determines which
quantities the movie records.

Answer these two, in order, before running anything:

1. **What is labelled?** Comets, or a continuous lattice? Not from the file
   name or from what the user wants to measure: from the person, or from
   mtrack's image judgement (No label named).
2. **If it is a lattice: can you resolve a single filament along its length?**
   Open the projection and look. If filaments cross, bundle, or form a dense
   array with no isolated one to sample, **the answer is filament geometry, not
   a kymograph** — take the third row of the table below.

Nothing refuses a run that gets the second question wrong. `mode="auto"`
proposes ROIs on a dense network; the ridge it follows hops between filaments,
and the strip samples several microtubules. It does not check the marker
either: run it on the `zenodo-4501412-eb3-timelapse` comet movie, where a
kymograph is the wrong tool entirely, and it returns five ROIs whose first two
travel 3.4× and 2.1× their own end-to-end distance.

What the record does do is mark the path as unchecked. Every proposal comes
back `review_status: "proposed"` with `growth_direction: "unknown"`, and the QC
flags include `roi_requires_review`; §3 gives the two checks to make against
the projection. The streaks on it are still measured (next paragraph).

**Every kymograph comes back measured.** mtrack finds the streaks in each
kymograph itself and stores them in `auto_measurements`: per segment a speed
with its SE, status `auto`, and a quality score; per path a median or
`no_streak` with the reason; a pooled median, IQR and count; and, for
track-mode paths, the tracker's speed for the same comet beside the streak's.
These measurements are automatic and unreviewed until a person accepts,
rejects or redraws streaks in the page. The two methods meet only on the
comets both measured; the pooled median against the tracker's compares
different comets. Under three such comets, too few were measured both ways for a
difference. The automatic streaks give a number before anyone marks one. On a track-mode
path the tracked comet's own streak (segment `auto-<roi>-0`) is measured from
the image: the track picks the comet and frames, the image ridge gives the
speed. Both read the same pixels, so agreement is a consistency check, not
two independent measurements. When that path's `reason` says no ridge, a
kink, a drift or a ridge leaving the corridor, the track may have joined two
comets. A segment failed
by "streaks repeat every ..." had a slope that could be aliased, so its
rate is unreliable.
`summary.status` and `measurements` describe hand-marked segments only.

| Marker in the movie | Method | Measurable | Unavailable from this input |
|---|---|---|---|
| EB1 / EB3 / EB3-GFP / other +TIP comets | **comet tracking** — `mtrack.track(...)` (DoG detector by default) | growth rate, observed comet-track duration and displacement, comet-disappearance rate, % time with a comet present | shrinkage rate, rescue frequency, true catastrophe frequency, MT length |
| Tubulin-GFP, SiR-tubulin, mCherry-tubulin, or another continuous lattice label; single filaments resolvable | **sampled-intensity kymograph** — `mtrack.build_kymograph_document(...)` | Automatic streak speeds (unclassified), plus reviewer-labelled growth, pause, shrink, or unclassified segments and their rates | Reliable phase measurements where another filament crosses or enters the sampled strip; catastrophe and rescue event objects or frequencies |
| Lattice label, dense network, no resolvable single filaments | **filament geometry** — `mtrack.filaments.detect_filaments(...)` | Connected ridge-component count, orientation, pixel mask and approximate component geometry for QC | Per-filament dynamics, turnover rate, or separate lengths at crossings and bundles |
| In-vitro reconstitution, single MTs on a coverslip | **sampled-intensity kymograph** | Reviewer-labelled segments for each resolvable, continuously labelled filament | Automatically traced or classified phases |

Rules of thumb:

- Catastrophe or rescue measurements require a marker that remains visible
  through shrinkage and a reviewed kymograph trace, then a separate count of
  transitions (§6).
- For **growth rate** only, use comet tracking; it is faster.
- Comets that overlap produce linking errors. A kymograph helps only when its
  sampled strip contains one resolvable filament; crossings and bundles can
  create ambiguous intensity traces.
- `method="dog"` is the default for every marker. `"steerable"` is for when the
  plus-end position, comet length or orientation is the measured quantity;
  `"log"` is an isotropic cross-check. The strategy guide gives the evidence.
- `link_method="lap_motion"` (the default) assumes directed motion, which is
  what a growing plus end does. Use `"lap_brownian"` only for diffusive objects.

## 2. Check calibration

Physical distances and rates require calibration. A rate in µm/min requires
`pixel_size_um` (µm per pixel) and `frame_interval_s` (seconds per frame).

```python
mv = mtrack.io.load_movie("/abs/path/movie.tif")
print(mv.meta.n_frames, mv.shape_yx, mv.calib.pixel_size_um,
      mv.calib.frame_interval_s, mv.calib.source,
      mv.calib.pixel_size_source, mv.calib.frame_interval_source)
```

Each axis source is `metadata`, `user`, or `assumed`. The aggregate
`mv.calib.source == "assumed"` means **at least one** axis is missing; it does
not mean both are missing.

- **`metadata`** — read from the file. Use it.
- **`assumed` on one axis** — ask only for that missing axis. For pixel size,
  ask for the objective magnification, camera pixel size, and any extra
  tube-lens or C-mount factor. For time, ask for the frame interval. Keep the
  known axis as read.
- If a calibration axis remains unknown, run with partial units. Known time
  supports seconds, and known space supports micrometres. Rates in µm/min
  require both. Unavailable physical fields remain null or blank, and dynamics
  is skipped. `qc` then holds `no_calibration` and, when dynamics was
  skipped, `dynamics_skipped_no_calibration`.

With incomplete calibration, use `max_distance_px`. `max_speed_um_min` is
rejected because converting it would require both axes; the automatic linker
uses its data-driven pixel gate without a physical clamp.

`pixel_size_um = camera_pixel_um / (objective_mag × extra_mag)`. A 6.5 µm sCMOS
pixel behind a 100× objective is 0.065 µm/px; behind 60× it is 0.108 µm/px.
Calculate it from the optical configuration.

**Sanity anchor.** Only when both axes are known, an EB comet in a mammalian
interphase cell grows at about 12–25 µm/min (other preparations are slower;
the `assay` bands in §3 give each one's range). At `pixel_size_um` and
`frame_interval_s` that is

```python
lo = 12/60 * mv.calib.frame_interval_s / mv.calib.pixel_size_um
hi = 25/60 * mv.calib.frame_interval_s / mv.calib.pixel_size_um
print(f"expect {lo:.1f}-{hi:.1f} px per frame")
```

If the observed median step is far outside that window, the calibration is
probably wrong — check it before touching detection parameters. `qc` reports the
same anchor as `expected_step_px_at_20um_min`.

## 3. Run it

When the person asks to see or edit the code, one visible cell writes the
scientific record, the viewer bundle and the CSVs. `mt_track` (below) runs the
same pipeline and stays the default.

```python
import mtrack

res = mtrack.track(
    "/abs/path/eb3_tirf_01.tif",
    pixel_size_um=0.107,
    frame_interval_s=2.0,
    # a z-stack also takes z="max", axes="TZYX"
    # method defaults to "dog"; pass "steerable" when the tip position matters
    max_speed_um_min=30,       # linking gate as a speed, not a pixel count
    keep_movie=True,           # needed for the viewer bundle below
)

mtrack.io.write_result(res, "/abs/path/eb3_tirf_01.mtrack.json")
mtrack.viewer.write_bundle(res, "/abs/path/eb3_tirf_01.viewer.json")
mtrack.io.write_csv(res, "/abs/path/eb3_tirf_01")   # tracks / points / segments CSV
```

Keep the result JSON beside the CSVs. Each CSV opens with three comment lines
giving the pixel size, the frame interval and the source of each; read it with
`pd.read_csv(path, skiprows=3)`. Physical cells whose required axis is unknown
are blank. TrackMate export is refused without complete calibration.

`keep_movie=True` keeps the frames in memory so `write_bundle` can encode them.
Without it `res.movie` is `None` and the bundle has no image layer. `movie=` takes
a `Movie` or an array, **not a path** — to add imagery to a result you loaded from
disk:

```python
res = mtrack.io.read_result("/abs/path/eb3_tirf_01.mtrack.json")
mv = mtrack.io.load_movie("/abs/path/eb3_tirf_01.tif",
                          pixel_size_um=0.107, frame_interval_s=2.0)
mtrack.viewer.write_bundle(res, "/abs/path/eb3_tirf_01.viewer.json", movie=mv)
```

`max_speed_um_min` is usually the better gate to set: it is the same physical
statement as `max_distance_px` but survives a change of magnification or frame
rate. 30 µm/min is a generous ceiling for a plus end.

**Measure the movie before tracking it.** `mt_suggest` reads the selected
frames and reports a `threshold_snr`, the spot size, a plausible threshold
range, the noise floor and the detections per frame across thresholds
(`detections_per_frame_by_snr`). It takes seconds and is the cheapest way to
find out that a movie will not support the question. Pass `mt_track` the same
`axes`, `z`, `channel`, `first_frame`, `last_frame` and `max_frames`: frame
numbers are 0-based source frames, both ends are inclusive, and the cap starts
at `first_frame`. Its reply gives a plausible range and noise floor. A suggestion is a
starting point; inspect the detection overlay before accepting it. When the
detection count is set by the threshold rather than the data
(`detection_count_threshold_dependent`), the suggestion follows the
threshold, not the data: the strategy guide, stage 2, covers that case. On real widefield data the suggestion has been
badly wrong in both directions (`docs/REAL_DATA_RESULTS.md` §4). In a cell the
same check is `mtrack.suggest_params(movie)`; print its `note`, not the whole
dict.

**Then size it.** On anything unfamiliar or long, track 30 frames first
(`max_frames=30`) and read both trust lines before the full run.

**Then check linking and detection.** Before a rate goes into a figure or
Methods, call `mt_check` with the movie selection, the settings the run
used and `result_path`, so the check is written beside the result. It tracks at 0.75, 1 and 1.5 times the linking distance (adding 0.9 and
1.1 when only the 1× run gives a rate), keeps each run's
trust status, and reports the spread of the usable medians and a sentence for
Methods. Then call it again with `vary="threshold"`: it repeats detection at the
low and high ends of the plausible threshold range with the linking distance
fixed, in a call of its own because it takes longer. Each call adds its sweep to
the same check file. Each spread comes with the distances or thresholds it covers. When a trust line names
another linking distance, run `mt_check` at that distance. In a cell the same
check is `mtrack.check.gate_sweep(movie, **track_kwargs)`; on the command line,
`mtrack check MOVIE`.

**Write the methods.** `mt_methods(result_path, curation_path)` returns a
pasteable paragraph built only from recorded settings. For the same uncurated
run it reads the check file beside the result, or the file given by `check_path`,
and includes a sentence for each sweep in it. A sweep run on a different movie,
selection or setting is left out and named.

**Several movies, one sheet.** Compare groups at one detection threshold: an
automatic threshold is set per movie, from its frame size and fitted spot size,
so it can differ by group, which moves the counts and rates. Call `mt_suggest` on each movie, pick one `threshold_snr` inside every
movie's plausible range, and pass it to every `mt_track`; if no value lies in
all of them, each movie keeps its own threshold, a caveat on the comparison.
Leave `min_track_length_frames` at its default for all, and set a linking gate,
if at all, as one `max_speed_um_min` for all. Then call `mt_stats_table` with
the `result.json` paths and `groups` (one name per result). Its stats CSV has a
`threshold_snr` column: check that it is one value. Its text reply is one
aligned line per movie, then the group table; the CSVs open in Prism or
Excel. To plot, pass `plot_path` (a new absolute `.png` or `.svg` path): it
draws a point per movie and the group mean as a line, no SEM. A movie whose rate is withheld or not measured has no number
and counts in no group; its status column says why.

Comparing conditions. Each cell is one measurement; tracks within a cell are
not independent. The comparison line gives the difference, its 95% CI
and its unit, then a sentence on what the data support. mtrack computes no
SEM, and gives a p-value only across independent experiments, because movies
(cells) from one day or one preparation are not independent replicates
(docs/SCIENCE.md §5.4). Three cells per group imaged on one date give an
estimate for these cells, not a replicated result. When the line says
experiments were not recorded, each movie's date or experiment goes in
`replicates` (one per result) on `mt_stats_table`. The line names any frame
interval, pixel size or other setting that differs between groups, and says
when the difference is not shown to be biology.
In a cell, run `mtrack table RESULT.json... -o PREFIX --group NAME
--replicate DATE`, with one `--group` and one `--replicate` per result.

**Kymograph route:**

Kymograph line coordinates use `[y, x]` in source-image pixels, with `[0, 0]`
at the centre of the top-left pixel. Choose the centreline and width before building the
record. The artifact can review that geometry but cannot move vertices, change
the width, or resample the movie. Regenerate the JSON and HTML after a geometry
change.

```python
mv = mtrack.load_movie("/abs/path/tubulin.tif", pixel_size_um=0.107, frame_interval_s=2.0)
record = mtrack.build_kymograph_document(
    mv, mode="line",
    lines_yx=[[(y0, x0), (y1, x1)]],
    width_px=5, marker_mode="lattice",
)
mtrack.write_kymograph_document(record, "/abs/path/tubulin.kymograph.json")
mtrack.write_kymograph_html(record, "/abs/path/tubulin.kymograph.html")
```

`mode="track"` accepts a matching result and one to eight explicit `track_ids`.
Its `z` and `axes` must exactly match the result source; legacy results missing
either field are rejected. Track mode also rejects drift-corrected results.
`mode="auto"` creates one to eight ridge proposals. Review both ROI types.
The connector starts a person's named line mark as accepted. Lines supplied
as coordinates alone start as proposed.

**Before reaching for `mode="auto"`, apply the §1 gate again**: auto mode does
not check that the movie has resolvable single filaments, and on a dense array
its ROIs wander across several (§1). Two checks before you read anything off an
auto record:

- Look at the ROI drawn over the projection in the artifact. A path that turns
  repeatedly is following a ridge network, not one microtubule. Reject it.
- Compare the ROI's `length_px` with the straight-line distance between its
  first and last `vertices_yx`. Much longer means it wandered.

`auto_straight=true` (`--straight` on the CLI) replaces each proposal with a
straight two-vertex line between its endpoints. That is the right setting for a
straight filament the ridge tracer over-fitted; it is **not** a fix for a dense
network, where the straight chord simply samples off the filament instead of
along several. When no single filament is resolvable, route to
`mtrack.filaments.detect_filaments`, which gives geometry only.

The connector provides manual, track-derived, and automatic ROI routes:

```text
mt_kymograph(movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/line.kymograph.json", mode="line",
  lines_yx=[[[y0, x0], [y1, x1]]], marker_mode="lattice")
mt_kymograph(movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/track.kymograph.json", mode="track",
  result_path="/abs/path/tubulin.mtrack.json", track_ids=[4, 11],
  curved=false, marker_mode="labelled_tip")
mt_kymograph(movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/auto.kymograph.json", mode="auto",
  n_lines=5, auto_straight=false, marker_mode="lattice")
```

The connector reloads `movie_path` and exposes a bounded subset of the Python
builder. Use Python for a sliced or strided in-memory `Movie`; connector
`max_frames=N` samples the first `N` frames. Its HTML return limit defaults to
24 MiB, and `MTRACK_MAX_ARTIFACT_BYTES` accepts 1–64 MiB. A size refusal leaves
the JSON record usable, and Python can write the HTML to disk.

Save and open the returned HTML as a Claude Science artifact. The reply carries
`visibleMountConfirmed: false`, so confirm that the artifact is visible. Review
the source projection and width, accept or reject each ROI, set its biological
direction, draw time-ordered streaks with the Streak tool, and save
**File › Marks file** (the review JSON). A pause requires a
note with its displacement or rate criterion.

The automatic streaks need no review to be reported. Apply a review to
record the person's verdicts and any hand-marked segments:
`mt_apply_kymograph_review(record_path, review_path, output_path, csv_path)`.
A rejected automatic streak leaves the pooled rate; an accepted one stays.
If the person pasted the review JSON, save it unchanged with a cell beside the
record first. The Python equivalent:

```python
source = mtrack.read_kymograph_document("/abs/path/tubulin.kymograph.json")
reviewed = mtrack.apply_kymograph_review(
    source, "/abs/path/tubulin.kymograph.review.json")
mtrack.write_kymograph_document(
    reviewed, "/abs/path/tubulin.reviewed.kymograph.json")
mtrack.write_kymograph_measurements_csv(
    reviewed, "/abs/path/tubulin.measurements.csv")
```

Where the host blocks downloads, **File › Marks file** shows the text on the
page and copies it; assign the pasted text to `copied_review_json` in a visible cell:

```python
import json
review = json.loads(copied_review_json)
reviewed = mtrack.apply_kymograph_review(source, review)
```

Python verifies the record identity and hashes the decoded embedded projection
PNG and little-endian float32 intensity bytes. It compares review
`source_sha256` with the stored value, which may be null for an in-memory
source. It does not reopen the movie. It verifies review digests and rules,
recomputes every measurement, and assigns the reviewed record a new
`kymograph_id`.

Lattice and labelled-tip records allow growth, pause, shrink, and unclassified
segments. Comet records allow growth and unclassified segments. Unknown marker
mode permits only unclassified segments. §6 covers transition counts.
Incomplete calibration yields
µm/frame, px/min, or px/frame when the available axes support those units.

See `docs/KYMOGRAPH.md` for the complete workflow and parameter limits.

**The default call:** `mt_track` runs the same pipeline in one call and takes
the same parameters; its schema lists them. Omit `output_path` and the
connector writes `result.json` and a movie-bearing `viewer.json` into its own
run folder and names it in the reply. Give explicit paths only when the person
names a folder; the folder beside a movie is often outside the connector's
write grant. An existing `output_path`, `viewer_bundle_path` or derived
`csv_prefix` target is refused unless you pass `overwrite: true`. Pass
`csv_prefix` (an absolute prefix) when the person will want tables.

Omitting `method` uses `dog` for both marker modes; pass `method="steerable"`
only for the cases in the strategy guide. For a labelled tip, mtrack leaves
orientation unresolved and skips dynamics unless it gets a reviewed
minus-to-plus `growth_direction_yx` or `orientation_source="first_phase"`,
which assumes every track starts by growing and swaps growth and shrinkage on
a track that does not. Ask the person for the vector. Pass `first_phase` only
when the person confirms that tracks start growing. Without the vector or
`first_phase`, directional dynamics are withheld. After a one-line receipt, the reply leads with the result's two trust
lines; read them and the returned `measurementContract` before quoting a rate
(§5).

With explicit paths, pass `viewer_bundle_path` when the person will look at the
movie; the bundle keeps the frames:

```
mt_track(movie_path="/abs/path/eb3_tirf_01.tif",
         output_path="/abs/path/eb3_tirf_01.mtrack.json",
         viewer_bundle_path="/abs/path/eb3_tirf_01.viewer.json",
         csv_prefix="/abs/path/eb3_tirf_01")
```

Read `viewerStatus` in the reply before you claim anything about a viewer:
`ready` means the bundle was written and the viewer was requested,
`not_requested` means no viewer bundle was requested or retained, and
`missing`, `stale`, `malformed`, or `unavailable` mean tracking succeeded but
there is no trustworthy mounted viewer to claim — the numbers still stand in
every case. Follow the returned status note for recovery. With explicit paths,
omit `viewer_bundle_path` when only the numbers are wanted; it makes the run
cheaper.

## 4. Show it

Two display paths, and they fail independently. **The exported HTML artifact
does not depend on the host.** A mounted panel may not appear at all.

### Step 1 — export the artifact

```
mt_export_viewer(result_path="/abs/path/eb3_tirf_01.viewer.json",
                 title="EB3 TIRF 01")
```

Prefer the `.viewer.json` bundle over the `.mtrack.json` record: the bundle
carries the movie frames, the record has no image layer. The connector writes
one self-contained HTML file and lists its path in the reply. Save it as a Claude Science artifact
and open it; do not extract or re-hash it in a cell first. This route does not require the host to mount an MCP App and makes
no network request.

It is interactive but **immutable** — it cannot fetch more data, so re-export
after re-running the analysis. §7 has the fix when the export is refused for
size.

`mt_kymograph`, `mt_regions` (given `movie_path`) and `mt_review_gallery` need
none of this: each writes its page as an `.html` file and names it under Files
in its reply; open or save that file. For `mt_kymograph` and
`mt_review_gallery`, the structured result's `artifact` gives the file's size
and SHA-256. The gallery id in that reply names the set of tiles; it is not the
digest of any file.

### Step 2 — the live app, if you also want a panel

```
mt_view(result_path="/abs/path/eb3_tirf_01.viewer.json")   # bundle: frames + overlay
mt_view(result_path="/abs/path/eb3_tirf_01.mtrack.json")   # record: no image layer
```

If you ran `mt_track` with `viewer_bundle_path` and it came back
`viewerStatus: "ready"`, the viewer has already been requested for that bundle —
do not call `mt_view` on it again.

A successful `mt_view` call means the document parsed and the app was
**requested**. The result still says `visibleMountConfirmed: false`, because the
connector cannot see the host's UI. A missing panel is not a failed tool:
the mount is a host capability this connector cannot compel. The page from
step 1 shows the same tracks.

- A host message such as *"viewer unavailable — showing as text"* is a generic
  host fallback, not an mtrack parse error, and the analysis in the same reply
  is unaffected.
- Current Claude Science local-connector builds may not register mtrack as an
  artifact viewer. Use the viewer chooser when it lists mtrack.

### Either way

The exported page is the place to look.

Use **`mt_summarize`** instead of either when you need the numbers to reason about
and nobody needs to look at anything — same figures and flags, no imagery.

**Without connector registration:** call
`mtrack.viewer.write_html(res, "tracking.html")` in a cell to write the
self-contained page.

### Applying the person's edits

In the exported page the person edits tracks directly: picking a track shows
Join (j), Split (s) and Reject (x) in the status line, v verifies it and a
adds a point. After an edit, Results shows the earlier growth rate marked
"Before edits" and offers **Copy request**, which copies a request to
recompute with the edits,
followed by the curation log as JSON. The File menu, under More, holds the
same log in the Curation log row: Save downloads the file or shows its text,
Copy copies it. When they paste the request or the log:

1. Save the log unchanged (from a request, only the JSON block) with a cell as
   `curation.json` in the result's folder.
2. Call `mt_apply_curation` with `result_path`, `curation_path`,
   `output_path` (`<result stem>.curated.json`) and `viewer_bundle_path`
   (`<result stem>.curated.viewer.json`). The log must come from that result;
   a mismatch is refused.
3. Call `mt_export_viewer` on the curated bundle and open the card.

Applying the log recomputes the rates: edited tracks are re-segmented with the
recorded settings and untouched tracks keep theirs. The new growth rate comes
with its status and the `human_curated` caveat that N edited tracks (and their
hand-placed points) contribute. If the result still withholds them
(`dynamics_stale_after_curation`, for example when the result lacks a
recorded setting), the reply gives the reason; rates rebuilt in a cell skip mtrack's
checks.

The curated bundle reuses the recorded axes, Z, channel, frame window,
preprocessing and saved drift correction. If the result's source path is
redacted, the connector uses a source known from this session or a matching
movie beside the result. An unreadable source or changed checksum is refused;
re-run `mt_track` on the original source in this session first. Segment counts
exclude rejected tracks; spread after a mean is sample SD.

### Curating with the assistant

When a person asks you to change tracks ("reject 3 and 7", "merge 4 into 9",
"drop everything shorter than 5 frames"), write the change as curation
operations; never edit the result. Use `mt_curation_add_ops`, or
`mtrack.curation.add_operations` in a visible python cell with
`author={"kind": "assistant", "name": "Claude"}`. The connector tool records
every operation as yours and has no way to record a person as the author:

```text
mt_curation_add_ops(result_path="/abs/run.mtrack.json",
                    curation_path="/abs/run.curation.json",   # omit to start a log
                    output_path="/abs/run.curation.2.json",
                    author_name="Claude",
                    operations=[{"op": "reject_track", "track_id": 3},
                                {"op": "merge_tracks", "track_id": 9, "from_track_id": 4}])
```

Preview a stated rule with the read-only `mt_curation_select` before applying
it:

```text
mt_curation_select(result_path="/abs/run.mtrack.json",
                   curation_path="/abs/run.curation.json",   # omit for the tracks as tracked
                   criterion="frame_span_below", parameters={"frames": 5})
```

It returns the matched ids with the value that met the criterion, the tracks
it could not evaluate and why, and a `select` object. Pass that object
unchanged as one operation, `{"op": "reject_track", "select": <select>}`.
Criteria are `frame_span_below` (`frames`), `n_points_below` (`points`),
`qc_track_list` (`check`) and `region_membership` (`membership`, optional
`region_ids`, with `regions_path` from `mt_regions`). Give `curator` only when
starting a new log. `mt_curation_review(result_path, curation_path)` lists, read-only,
which tracks still await a person.

You cannot see the movie. "That track" needs its id from the table. You can
reject, restore, propose a verification, split at a frame, merge two ids or
delete a point. Your call is refused when it would restore or verify a track a
person rejected, unverify or reject a track a person verified, merge a track a
person rejected with one no person rejected, or delete a track's last point.
Only the person can make that change, in the viewer.
Moving or placing a point needs pixel coordinates, so ask the person to drag
the point, or to pick the track, press Add (`a`) and click. A comet the
tracker missed is added with the same key: with no track picked, the person
presses `a` and clicks the comet; each later click adds the next frame, and
Esc ends the track.

Pass `move_point`, `add_point` or `{"op": "new_track", "frame": F, "y_px": Y,
"x_px": X}` with the point's source-pixel coordinates. Positions from the
person, a mark or a reply are measured; a position read off a crop is an
estimate. Give `new_track_id` to extend the track with
`add_point` in the same call. On a result restricted to a region, a point
outside the region is refused (its boundary counts as inside). Your track
stays a proposal until the person verifies it.

1. **Select, then apply.** For a criterion, `mt_curation_select` (or
   `curation.select_tracks` in a cell) returns the matched ids and the value
   that met the criterion; its `select` object, passed back, changes exactly
   those tracks. A merge returns its warnings (missing frames, implied speed,
   heading turn).
2. **Apply to a new log file.** First ask the person to save their log (File,
   More, Curation log, Save) and
   pass that file as `curation_path`, so your operations go on top of theirs.
   In the exported page, Save downloads the file or shows its text, so ask
   where it went; in a mounted panel it writes `<name>.curation.json` beside
   the file the panel loaded (`t1.viewer.json` gives `t1.viewer.curation.json`). The call
   appends all operations or none, and leaves the earlier operations
   unchanged. A refusal names the operation and the reason.
3. **What your edits mean.** Your rejections take tracks out of the
   measurements now, but they stay "assistant rejections, unconfirmed". Your
   verifications are proposals, not verifications. A track you created, split,
   merged, or moved a point in is unreviewed until the person verifies it. None of it
   is ground truth, and coverage counts none of it as reviewed.
4. **Ask the person to confirm in the viewer.** Open the new log there and list
   the ids the reply names ("… awaiting a person in the viewer: …"), or
   those from `curation.needs_review(result, log)`. Then `mt_apply_curation`
   recomputes the numbers and writes how many operations an assistant wrote and
   how many tracks await a person to the summary file it lists. The person verifies,
   rejects again to confirm, restores or declines each one. Until then, call any
   number from that result assistant-curated. The result carries the
   `assistant_edits_unreviewed` flag while any rejection, proposal or change of
   yours awaits a person. Withdrawing your own rejection or proposal leaves
   nothing to confirm: the track is unreviewed again, and the flag clears if
   nothing else awaits a person. Only the person's confirmation in the
   viewer makes a track verified or an edit reviewed. In the viewer, the person opens
   the new log with Open log… (File, More). Opening a log replaces the
   edits in the viewer session, which is why step 2 starts from their saved
   log. The page says how many operations you wrote and how many tracks wait for them, and marks each
   waiting track in the review column: ✓? for a verification you proposed, ✕?
   for your unconfirmed rejection, ✎? for a track whose points you changed. In
   the review row, Next to review (n) selects the next waiting track at its
   first frame and Shift+N the previous one; Confirm (y) verifies a proposal or a changed
   track, or rejects again to confirm your rejection; Decline (d) restores a
   rejected track or withdraws a proposal. A change to points cannot be
   declined in one step: the person corrects the points and verifies, or
   rejects the track. Ground truth exported from the viewer leaves out
   anything not yet confirmed and lists the pending ids in
   provenance.curation.authorship. If mt_apply_curation refuses a log because
   tracks "were verified only by an assistant-authored verify_track", the page
   that saved it predates this viewer; reopen the result in a current viewer.

### Following a drawing from the viewer

Pass the pasted text that holds `mtrack mark` blocks to `mt_marks` as `text`,
adding `result_path` or `movie_path` when its reply asks for them. Make each
inspection call it returns. A point goes to `mt_look`, which shows the source
frame around the point, names the tracks within 3 px and gives the nearest
one's measurements beside the movie's medians (frames observed and filled,
straightness, MSD slope, signal-to-noise, review status, quality flags, growth
rate); for a point drawn on all frames, ask the person which frame. A line goes
to `mt_kymograph` with the result's calibration, channel and plane. An area
goes to `mt_regions`, counted over all tracked frames; the reply names the
frame it was drawn on. For a mark it cannot route, the reply says where to
redraw it; for a paste it cannot read, it says "Copy the mark again from the
viewer and paste it unchanged."

`mt_look(result_path, track_id)` alone looks up one track: one picture of up to
six close-ups in one fixed window that follow the track, the given `frame`
among them, and the same measurements beside the movie's medians.
`mt_look` takes the `result_id` that `mt_marks` returns and refuses a result
that has changed since; a new paste of the mark carries the new id. A result
that records no checksum still gets a picture, and the first line says the
source could not be verified.

A note is the person's comment about the image. Track edits follow the
curation steps above.

`mt_export_viewer` with `marks_path` writes the tracks viewer with those marks.
Marks saved from an earlier run of the same movie are accepted when the movie
checksums agree, and the page finds their tracks again. It refuses, before
writing a page, a marks file from another movie, a mark past the movie's last
frame or outside the image, a note over 2,000 characters, and track numbers
that are not a list.

### Reviewing many movies: the gallery

Build the review gallery after tracking more than about three movies, for a z
stack or a channel set, or when the person asks which movies tracked well.

1. Track each movie with `mt_track` (it writes a viewer bundle). For a
   comparison, pass every movie one `threshold_snr` (§3, "Several movies, one
   sheet").
   For a channel set, track each with `channel=<index>`. The gallery never
   tracks.
2. Call `mt_review_gallery` with one item per bundle (`{"bundle": "/abs/cell1.viewer.json",
   "label": "cell 1", "group": "control"}`); a result plus its movie also
   works. A bare movie, a `z_planes` item and a `channels` item make untracked
   tiles. Save the returned HTML as an artifact and open it. A click on a tile
   opens that movie large in the page, with **Open in tracks viewer** when the
   item gave `viewer_html`, or **Copy for chat**, which copies "Open <file> in
   the tracks viewer.". To open one tile in full, call `mt_export_viewer` on
   its bundle.
   - For a z stack, ask whether it is a time lapse only when the tracking
     reply says it cannot tell. To look through planes, pass one `z_planes`
     item. To track every plane and see them side by side, call
     `mt_track_planes`; for chosen planes by hand, track each with
     `z=<index>` and pass each bundle as its own `bundle` item, sharing a
     `group`.
3. The reply states three limits: tiles are downsampled
   previews; each z plane is tracked on its own and nothing is linked across
   planes; review marks are notes, not measurements. A tile prints its growth
   rate only when its result's trust status is usable or usable with caveats,
   and names the status otherwise.
4. Each tile opens with mtrack's proposed mark from its trust status (growth
   rate usable and event rates not withheld: keep; growth rate withheld or not
   measured: needs fix; anything else: no proposal). The person overrides any of
   them and presses Export marks. `mt_read_review_sheet` labels a row
   mtrack proposed and nobody changed as "proposed by mtrack". Read that file with `mt_read_review_sheet(path)`. Act on each row by
   its result id and `sourceSha256`, never by its label: re-track or curate
   "needs fix" movies, and leave "exclude" movies out of a comparison. For a tile built from a strided display bundle, `resultId` is the
   bundle's own id and `analysisResultId` is the analysis result it was built
   from (null for any other tile); the reply prints that row as "result
   <analysis id> (display bundle <bundle id>, ...)". Curate the analysis
   result, not the bundle.

### Getting numbers out of the viewer

The viewer's **File** menu, in the title row, writes tables: **Save** or
**Copy** on Track table, Points, Segments, Summary or Current frame (Save
only). **More** holds **Tables hold**, which sets the scope to All tracks,
Not rejected or Marked, and the Curation log and Ground truth rows.

In the exported page, Save downloads the file or shows its text to copy; ask
where it went or have the person paste it. In a mounted panel, Save writes a
table as `<stem>.<table>.<scope>.csv` beside the file the panel loaded and
shows the path. If the person only wants a table, use `csv_prefix`.

- Check the last column, `export_scope`, before treating a file as the whole
  result: `marked` and `non_rejected` files are subsets.
- A blank physical cell means that calibration axis is unknown. It is never
  zero.
- Summary rows with `source` `python_run` are the run's own summary. They
  appear only in the `all` file, and only before any curation edit.

## 5. Read the QC before reporting anything

Read the trust lines first, then the flags.

Every result this mtrack writes carries `qc.trust`, which says for each
reported number whether it can be used. `growth_rate` covers the growth rate
(and the shrink rate, fitted from the same tracks); `event_rates` covers the
catastrophe, rescue and comet-disappearance estimates. The results page and
the summary CSV apply the growth-rate status to dynamicity, and the event-rate
status to percent time and the transition table. In the summary CSV, read the
`growth_rate_trust_status` and `event_rates_trust_status` rows first: a blank
value means the result withholds that number, not that it is zero. The tracks
CSV's path speed is `mean_path_speed_um_min` (`mean_speed_um_min` in a file
from an earlier mtrack); it is not a growth rate. Each has a `status`
(`usable`, `usable_with_caveats`, `withheld` or `not_measured`), the reasons
that block it (`blocking`) or qualify it (`caveats`), and one plain sentence,
`line`. mtrack decides this once; no tool and no assistant decides it again.

Every tool reply that reports a tracking result opens with the growth line as
`mt_track` prints it, after at most a one-line receipt (`mt_regions` prints it
as `Whole field: …`).
Structured content carries the block as `qc.trust` (`trust` in `mt_synth`,
`sourceTrust` in `mt_regions`). On the command line, `mtrack track --verbose`
prints both lines whole.

What the trust lines mean:

1. **Both trust lines come before any number.** Each holds the number and its
   status, or, for a withheld rate, the status and the reason.
2. **A number stands only when its line says usable or usable with caveats**,
   with the caveats beside it. The replies print a rate, and carry it in
   structured content, only then. A printed growth rate states its expected error (the
   95th-percentile error on simulated movies at that step per frame) and the
   range the median took when the call varied the linking distance, left out
   zigzag tracks, or re-detected at other thresholds. "Usable"
   means every varied setting kept the median inside that error.
3. **A number the trust line withholds is not a measurement.** The reply leaves it out.
   When either quantity is withheld or not measured, the reply also prints
   every flag as its opening sentence only (`[level] code: opening sentence`),
   in text and structured content, and says the full messages are in the
   result file; when both are usable, and for a result without `qc.trust`,
   flags are verbatim. The result file keeps the number in `summary`, and a
   full flag message there can name it (`implausible_speed` names the median
   it found); that number failed the checks. The line gives the reason. A calibration outside the light-microscope range
   (pixel size 0.005–10 µm/px, frame interval 0.005–600 s) withholds both
   quantities, and the line names the likely unit slip ("did you mean 0.107
   µm/px?"); the person knows the acquisition's value. More than 30%
   zigzagging comet tracks (`tracks_not_directed`) withhold both too: check
   the frame order and the detection threshold.
4. **A withheld line names its remedy.** When it names a linking distance,
   one run at that distance, or `mt_check` at that distance (§3), gives the
   new trust line. If that run is withheld too, or the line says to shorten
   the frame interval, the movie cannot give a rate at this frame interval;
   settings tuned until a flag clears measure the settings, not the movie. A linking distance cuts real comet steps off, and the rate
   is withheld, when the 95th-percentile step reaches 80% of it and the 99th
   reaches 95%, so narrowing it to clear `linking_too_permissive` can give no
   usable number. When at least half the tracks move with the measured image
   drift (`motion_explained_by_drift`), both rates are withheld whatever the
   track count: re-run with drift correction on.
5. **Routine notes are not problems to fix.** `qc.trust.routine_notes`, printed
   as "Routine notes, which change no reported number" in replies and as codes
   on the command line's `notes` row, lists flags such as
   `many_short_tracks`, which fires on most movies.

When a result has no `qc.trust` key, the pages and the connector add one
sentence saying it predates the trust status. Read
its flags as below; in a cell, `mtrack.trust.trust_for_result`
gives such a result its status by the current rule.

The connector's long summary, printed only when `mt_track` falls back (a failed
run, or no short reply from Python), carries a short label, `QC verdict: PASS`,
`WARN` or `FAIL`; other replies leave it to `document.qc.verdict`. With
`qc.trust` it follows the growth-rate status: pass when usable, warn when
usable with caveats, fail when withheld or not measured, as in `QC verdict:
WARN (growth rate usable with caveats)`. Without `qc.trust` it comes from the
flag levels and says `(from the flag levels)`. It is not the `qc.verdict`
field of the result file, a paragraph that opens with the two trust lines.

`result["qc"]["flags"]` — codes are stable. Each message opens with one plain sentence that says what is
wrong and what it means for the numbers; the rest of the message is the
detail. The second column
is the flag's effect on the two trust quantities (`mtrack.trust.FLAG_EFFECTS`).

| code | Effect (growth rate; event rates) | Meaning | What to do |
|---|---|---|---|
| `no_calibration` | withholds both | `calibration_source == "assumed"` | Get the missing axis. Until then use pixel/frame outputs; physical summaries are withheld and dynamics is skipped. |
| `dynamics_skipped_no_calibration` | withholds both | dynamics requested with an unknown axis | Supply both axes before classifying growth/pause states or reporting transition rates. |
| `orientation_unresolved` | withholds both | labelled-tip polarity was not established | Supply a reviewed minus-to-plus `growth_direction_yx`; otherwise directional dynamics remain withheld. |
| `many_short_tracks` | routine note | >25% of tracks below the length filter; short tracks are removed before any fit | A routine note: it changes no reported number. Raise `threshold_snr` only if the detection overlay shows noise detections. |
| `linking_too_permissive` | withholds both when detections crowd inside the gate or many tracks reverse at an outlier step; caveat on both when only the gate is wide | the linking gate is wide relative to observed steps or to any microtubule speed, detections are crowded inside the gate, or many tracks reverse at an outlier step; the message names which | The growth-rate trust line names a linking distance to try when one exists: one run with that `max_distance_px` gives the new trust line. A gate narrowed below the observed steps cuts comets off: a run whose 95th-percentile step reaches 80% of the gate is withheld for cutting comets off. Compare narrower and wider gates and a frame-shuffle control (`mt_check` runs the gate comparison, §3); if the numbers move, or the line says to image faster (shorter frame interval), only detection counts are reliable at this frame interval. The line says to image faster only when detections crowd inside the gate. When the rate is withheld without crowding and no narrower distance is left, the line says that narrowing would miss a fast comet's step, or that no narrower distance is advised given the step-size floor: review the spots and tracks in the overlay, and compare detection thresholds with the frame interval and region fixed. |
| `detection_count_threshold_dependent` | caveat on both | the detection count changes sharply with the auto-chosen threshold (`qc.detection_count_log_slope` > 2.5), or the result records a no-plateau selection (`qc.detection_threshold_source` is `static_background` or `static_background_unresolved`, sources this version reads and does not write), so the frame window can move the chosen threshold | Inspect the overlay and count comets. Sweep `threshold_snr` and set the value whose detections match the visible comets; the suggested range may contain no workable value. Do not switch detector as the remedy (strategy guide, stage 2). |
| `no_detections` | withholds both | the detector produced zero detections, so downstream nulls are missing data rather than measured zeros | Read the full flag message in the result file, because the reply prints only its opening sentence: it records whether a supplied threshold overrode the movie-derived suggestion, the suggestion itself found nothing, or no suggestion was recorded. Fix that upstream case before linking or pooling fields. |
| `low_snr` | caveat on both | mean SNR < 3 | Detection is unreliable; parameters tuned to force more tracks out of it do not raise the SNR. |
| `drift_uncorrected` | withholds growth (caveat with fewer than 20 tracks); caveat on events | drift **reliably estimated**, >0.5 px/frame, correction off | Re-run with `correct_drift=True`. Uncorrected stage drift adds a common velocity to every track. `correct_drift` is refused together with `roi`, so on a region run the re-run covers the whole field, without `roi`. |
| `drift_not_estimable` | caveat on the growth rate | drift estimate failed its confidence/plausibility bounds | No drift estimate is reliable, so correction cannot run. The movie lacks a reliable correlation signal for drift estimation. |
| `padding_excluded` | routine note | pixels holding one value in every frame, touching the border (deskew or registration padding), were left out of detection and noise | A routine note: no number changes. The rates describe the recorded field; `qc.padding_excluded` gives the pixel count. |
| `linking_external` | caveat on both | another tool linked the tracks (`mt_import_tracks`); mtrack kept its links and cannot check them | Another tool linked the tracks. `qc.movie_comets` gives how many of mtrack's own comets the tracks cover and how many points sit on no comet. |
| `z_plane_2d` | caveat on both | one focal plane of a Z stack was tracked | Read speeds as in-plane and endings as possible exits from the plane, not catastrophes. |
| `z_scan_time` | caveat on both | a projection's volume scan exceeds 10% of the frame interval | Step times, and so the rate, are uncertain by up to the scan time. |
| `pixels_resampled` | routine note | non-square pixels were resampled to square on load | A routine note: distances are right in every direction; pixel coordinates refer to the resampled movie. |
| `pixel_y_assumed` | routine note | the file gave an X pixel size only, so Y was assumed equal | A routine note: confirm square pixels if the microscope may not have them. |
| `few_tracks` | withholds growth under 12 growth segments, caveat otherwise; caveat on events | fewer than 20 analysed tracks, or fewer than 30 growth segments behind the median | More cells or fields raise the segment and track counts a comparison needs. Under 12 segments the median can miss by more than 25%, so the rate is withheld. |
| `implausible_speed` | withholds growth outside 0.2–40 µm/min, caveat inside it; caveat on events | median speed outside the plausible band for the assay | Outside 0.2–40 µm/min, treat this as a calibration or tracking failure. Inside it, the speed only disagrees with the named assay's band. Check calibration first, then the linking gate. A 68 µm/min median comet speed indicates a tracking failure. By default the band is 0.2–40 µm/min, so its absence does not mean a rate is typical; `assay="in_cell_comet"` (`mt_track(..., assay="in_cell_comet")`, `mtrack track --assay in_cell_comet`) applies 8–30 µm/min. With any assay but `unknown`, the reply's `Speed band:` line names the band. Never change `assay` to clear the flag: pass the one the person named. |
| `noise_dominated_tracking` | caveat on growth | tracks zigzag more than they advance: summed path length is large against net displacement | Speeds computed from path length read too high. Localisation jitter, real curvature or backtracking, and mislinking can each cause it, so inspect the tracks and the linking overlay before naming a cause or changing the acquisition. |
| `many_interpolated_points` | caveat on events | more than the reporting threshold of plotted positions are gap-fill interpolations | Gap points are not measured comet locations. They show distinctly; reduce gap closing or improve detection if the result depends on them. |
| `segments_from_comets` | caveat on events | segmentation came from comets | See §6. Shrinkage and rescue are not measured. |
| `labelled_tip_mode_asserted` | caveat on events | labelled-tip modality was declared with `--marker-mode labelled_tip` | The modality is operator-declared and unverifiable. Dynamics hold only for a persistent labelled tip; on an EB comet movie, shrinkage, rescue, catastrophe and dynamicity are not measured. |
| `marker_mode_unrecorded` | withholds events | dynamics exist but the imaged marker modality was not recorded | Growth and track counts remain usable; shrinkage, rescue, dynamicity and percent-time-shrink depend on the marker mode, which is unknown. |
| `dynamics_below_phase_resolution` | withholds events | no directional phase met the duration/displacement criteria while unresolved motion remained | Percent-time and dynamicity stay null, not zero. Inspect the trajectory or kymograph; acquire faster instead of weakening the phase criteria without justification. |
| `catastrophe_near_sampling_ceiling` | caveat on events | the message leads with the share of lifetimes the rate leaves out ("leaves out about 13% of lifetimes, those under 8 s"); the upper estimate is a stated share of the analysis ceiling, or raw reversals collapsed before the event numerator was formed. For comets it is a track-length ceiling, `f_cat_max_observable_per_min = 60 / (frame_interval_s × min_track_intervals)` with `f_cat_max_observable_basis` `comet_track_minimum`: 7.5 per minute at 2 s per frame with the default five-detection minimum, and the message speaks of comet tracks too short to count. For labelled tips it is the phase-sampling ceiling, and the message gives the shortest resolved phase. Either way it gives the expected share lost | If collapse is reported (labelled-tip runs), the event rates are withheld: a zero or null rate is not evidence of a low biological rate; inspect for mislinks and acquire faster. |
| `border_censoring_informative` | caveat on events | tracks end at the field edge | The line gives the estimate with and without edge endings and how many tracks ended there. The field edge is an imaging boundary; the edge population is catastrophe-enriched only where the edge is the cell cortex. |
| `catastrophe_bracket_inverted` | caveat on events | comet `lower` exceeds `upper` | The two values are separate named estimates. Re-run with a smaller `max_gap_frames`; gap closing probably joined separate growth episodes. |
| `detection_quality_unassessed` | caveat on both | the detections came from another tool, so mtrack's detection checks could not run | The EXTERNAL DETECTOR line names the detector. Validate it on ground truth or count comets in the overlay. Changing mtrack's threshold does not apply. |
| `roi_restricted` | caveat on both | the analysis covers a region of interest, not the whole field | Every count is the region's, with its fraction of the field; per-field counts differ from a whole-field run's. If the region follows a cell edge, catastrophe estimates describe the interior. |
| `z_projection_2d` | caveat on both | a `max` or `mean` Z projection was tracked | Call the speeds 2-D estimates that can understate motion through z; to compare, track one plane with `z`. |
| `human_curated` | caveat on both | a manual curation log was replayed and track statistics were recomputed | The curation log belongs with the result; the output is not unmodified tracker output. |
| `assistant_edits_unreviewed` | caveat on both | a track carries an assistant decision no person has confirmed: a rejection (already out of the measurements), a verification proposal, or a change to its points or identity | The result is assistant-curated until a person confirms or undoes each decision in the viewer (§4, "Curating with the assistant"). Track ids are in `params.curation.authorship`. |
| `dynamics_stale_after_curation` | withholds both | one or more geometry edits invalidated the original phase boundaries and rates, which were withheld | Applying the log normally recomputes the rates; this flag means it could not (an older result or a missing recorded setting). Phase, transition, frequency and dynamicity measurements stay withheld for the reason the flag names; do not rebuild them in a cell. |
| `curation_log_inconsistent` | withholds both | one or more curation operations could not be applied and were skipped | The curated tracks are not faithful to the log. Resolve the named stale/invalid operations and replay the complete log. |

## 6. What each marker supports

These facts apply to a number whose trust line says usable or usable with
caveats (§5).

**EB comets record observed growth.** A comet disappears at catastrophe, pause,
loss of focus, bleaching, or a drop below the detection threshold. For a comet
movie:

- The trust line names it the **comet disappearance rate**: comets that
  stop being tracked, per minute of growth after a comet's fifth detection
  (the track minimum); the reply names the detection and the endings counted.
  It rises with catastrophe
  frequency and also counts comets that leave the focal plane or dim. The
  back-gap reappearance rate is a second, separately named estimate; the line
  gives the edge-excluded rate and the movie's ceiling when they exist.
- A comet movie records no shrinkage rate, rescue frequency or percent time
  shrinking.
- Catastrophe and rescue observations need a lattice marker and a reviewed
  kymograph.

**Transition measurements come from a separate reviewed analysis.** Current
kymograph output contains segment labels and rates. It does not create
catastrophe or rescue event records or frequency summaries. A transition
count from a lattice-marker trace comes with its event count, observed phase
time or length, frame interval and censoring rule. Catastrophe frequency is
events per minute of observed growth or per micrometre of growth.

**Biological replicates carry inference.** Each cell is one measurement: tracks
within a cell share that cell's expression level, drug exposure and focal
plane, and cells within a dish share the preparation. Statistics run on
replicates, after aggregating per cell and then per biological replicate.

**Filters shape each distribution.** `min_track_length_frames`
drops short tracks, which are disproportionately dim and fast. The linking
distance sets a ceiling on measurable speed, and the detection threshold sets
which comets count. Keep all three identical across compared conditions: pass
one `threshold_snr`, leave `min_track_length_frames` at its default, and give
any linking gate as one `max_speed_um_min` (§3, "Several movies, one sheet").

**Segments and tracks are separate counts.** `growth_rate_um_min.n` counts
segments; `n_tracks_analysed` counts tracks.

**Overlap merges comets.** Bundled or crossing microtubules can merge signals
from multiple plus ends; `linking_too_permissive` names a crowded field.

## 7. Failure modes and the fix

| Symptom | Likely cause | Fix |
|---|---|---|
| Almost no tracks | threshold too high, or SNR low | Lower `threshold_snr` one step and re-check `mean_snr`. Below SNR 3, detection is unreliable. |
| Thousands of 2–3 frame tracks | threshold too low, or linking too tight | Look at the detection overlay. Raise `threshold_snr` only if it marks noise as comets; `many_short_tracks` alone is a routine note. |
| Implausibly fast tracks (≫25 µm/min) | wrong calibration, or linking distance too large | Read the growth-rate trust line: a calibration outside the microscope range is named as a likely unit slip. Check calibration first, then the linking gate against `expected_step_px_at_20um_min`. |
| The growth rate is withheld | a reason the trust line names | The line names its remedy; one run with it gives the new line (§5). |
| Every track drifts the same way | uncorrected stage drift | Re-run with `correct_drift=True` (whole field: it is refused together with `roi`); check `drift_px_per_frame`. |
| Speeds in px/frame in the output | one or both calibration axes are unknown | Supply the missing calibration axis; until then rates are in pixels and frames. |
| `mt_view` returned ok but no viewer panel appeared | the host did not mount the MCP App | Call `mt_export_viewer` with the same path and open the page file it names. Keep the existing analysis result. |
| Host says "viewer unavailable — showing as text" | generic host fallback | Export and open the HTML artifact. The successful connector response confirms that the document parsed. |
| `mt_export_viewer` refuses on size | the bundle is too big to travel in a reply | Run `mt_track` again with `omit_detections: true` or a smaller `max_frames`, or write the page from a cell with `mtrack.viewer.write_html(res, path)`. |
| A reader refuses a result over its size or value limit | the JSON is over `MTRACK_MAX_INPUT_BYTES` (default 256 MiB) or `MTRACK_MAX_JSON_VALUES` (default 25,000,000) | Run `mt_track` again with `omit_detections: true` or a smaller `max_frames`. The connector owner can raise either variable where the connector is launched; the connector passes both to Python. |
| The app or a tool refuses the movie's folder ("could not be accessed"), or `mt_view` errors about a path | not absolute, or outside the folders Claude Science can read, for example an external drive | Use an absolute path. Quickest: ask the person to copy the movie into a folder the app already reads. Otherwise the folder must be in `[sandbox] user_read_paths` **and** covered by a host-folder mount, which you request with `request_host_access` (mode `"rw"`); then Claude Science must be fully relaunched. Neither grant replaces the other; the mtrack terminal commands read only the `config.toml` entry. |
| `mt_track` reports "No module named mtrack" | interpreter cannot see the package | Check `MTRACK_PYTHON` and `MTRACK_PYTHONPATH` in the connector registration. |

## 8. Reproducibility

`result["params"]` records every parameter used, and is sufficient to re-run
exactly. Keep the `mtrack.result.v1` JSON — it is the scientific record, it is
small, and it is what belongs next to the figure. The viewer bundle and the HTML
are derived artifacts; regenerate them, do not archive them.

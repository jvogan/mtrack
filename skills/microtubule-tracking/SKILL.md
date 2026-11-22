---
name: microtubule-tracking
description: >-
  Use for any microtubule request: tracking EB1, EB3 or other comets, growth
  rate, comet disappearance or catastrophe, kymographs, z-stacks and channels,
  comparing cells, drugs or conditions, another detector's spots or another
  tool's tracks, ImageJ and Fiji files, track edits pasted from the viewer, a
  methods paragraph, and changing mtrack itself. Use it whenever a .tif, .stk,
  .nd2, .czi, .lif or video of microtubules is named, and for the pixel size,
  frame interval or images a microscope file (Leica, Nikon, Zeiss, Olympus)
  holds. Load it before AGENTS.md, a README or docs/.
---

# Microtubule tracking with mtrack

mtrack measures microtubule growth and dynamics in fluorescence time-lapse
movies. It tracks EB comets (EB1 or EB3 at growing ends) and reports growth and
comet disappearance rates, each with a trust status. The `mt_*` tools run it. Each route below names its tools: load them once, in one
step. AGENTS.md, README and docs/ are for changing mtrack.

## Routes

| The person says | Call |
|---|---|
| "Run the demo" | `mt_synth()`, then `mt_export_viewer`. Real movies: `mt_demo_menu()`, then `mt_demo(dataset_id)`. |
| "Track this movie" (a path) | `mt_track(movie_path)`; `marker_mode` names the label (No label named, below). |
| A movie named by what it shows ("the EB3 movie with nocodazole") | `mt_dataset_catalog(query="nocodazole")`; a demo id goes to `mt_demo`, another entry's calibration to `mt_track` on the person's file. |
| "Pixel size of this Leica file", "what is in this .nd2" | `mt_open_movie(path)`: frames, planes, channels, calibration and the images a multi-image file holds (`series` picks one). |
| "Show me the tracks", "open the viewer", "colour them by direction" | `mt_export_viewer(result_path=<the run's viewer bundle>)`; colours are in the page's Colour menu. The docked panel: `mt_view(result_path)`. |
| "Can I trust this?" | `mt_check(movie_path, result_path)` with the run's settings, then again with `vary="threshold"`. It reruns mtrack's own detection on the whole frame, so it checks no supplied spots and no `roi`. If only two linking distances give a rate, the spread is over those two. |
| "What threshold should I use?" | `mt_suggest(movie_path)`. |
| "Compare these movies", "track this folder", "control against drug" | `mt_track_many(movies=[…] or folder=…, groups, experiments, marker_mode)`. Its reply's `movies` (`resultPath`, `path`) give `mt_review_gallery(items=[{result, movie}])` a tile per movie; the sheet exported from that page: `mt_read_review_sheet(path)`. |
| "Compare the groups" (tracked movies) | `mt_stats_table(result_paths, groups, replicates, plot_path)` replies with the difference, 95% CI and no p-value. |
| A z-stack or a movie with several channels | `mt_track` with `z` (one plane) or `channel`. Compare planes or find the best: `mt_track_planes(movie_path)`; every plane: `planes="all"`. The gallery page `mt_track_planes` writes has a 3D view of the stack: all planes drawn as the brightest point along each line of sight, turned by dragging; its Comets button draws the tracked comets at their plane's depth. Tracking is 2-D: speeds are the in-plane part of the motion. A 3-D TIFF that is a time series takes `axes="TYX"`. |
| "Before and after the drug" in one movie | Two `mt_track` calls, `first_frame` and `last_frame` on either side of the addition, with one `threshold_snr` from `mt_suggest`. |
| "Kymograph along a long track" | `mt_kymograph(movie_path, mode="track", result_path)`. |
| "Kymograph along the longest process", "a line where most comets travel" | `mt_kymograph(movie_path, mode="auto", result_path, n_lines=8)`; `n_lines=1` draws only the busiest line. "Longest first" in the summary file ranks the lines drawn: the first letter's panel, already drawn, is the longest line, not necessarily the longest process. |
| "Kymograph along this line", "move line A" | `mt_kymograph(movie_path, mode="line", lines_yx=[[[y0, x0], [y1, x1]]])`, first point at the cell-body end. A line that reaches the picture's edge ends there, not where its process ends. Its .html page, saved as an artifact, lets the person move a line. |
| "Where do comets disappear?", "this area against the rest", "use my Cellpose masks" | `mt_regions(result_path, movie_path)` with `parts`, `polygons` or `labels_path` (and `model`, `review_status`). Tracking inside one area only: `roi` on `mt_track`. |
| "Shrinkage and rescue", labelled microtubules | `mt_track(movie_path, marker_mode="labelled_tip", link_method="lap_brownian", growth_direction_yx=[dy, dx])` (y down, one per field) measures shrinkage, catastrophe and rescue; `mt_regions` maps them. These numbers are not validated. |
| "Which detector is better?", "does my detector agree?" | `mt_compare(result_a=<mtrack's run>, result_b=<the other>, movie_path)` on one movie measures overlap, not which is right. To rank them: `mt_synth(track=false)`, track its movie both ways, then `mt_compare` with `truth_path`. |
| "Use my Spotiflow spots" (another detector) | `mt_track(movie_path, detections_path, detector_name)`; a Fiji Results table also needs `fiji_results_units`. |
| "I tracked this in TrackMate" | `mt_import_tracks(movie_path, tracks_path, tracker_name)`. |
| "Open in Fiji", "export for napari", "give me a CSV" | `mt_export(result_path, to="imagej")`, with `movie_path`, `kymograph_paths` and `marks_path` (the "Marks file:" `mt_marks` names). |
| A Fiji `.roi` or `RoiSet.zip` | `roi_file` on `mt_track` (tracks inside it), `mt_regions`, or `mt_kymograph` in line mode. To viewer marks: `mt_marks(roi_file,result_path)`. |
| Pastes `mtrack mark` | `mt_marks(text)` (`movie_path` also works with recorded axes), then `mt_look` on a mark. |
| "Is this a real comet?", "what is at this spot", "this track" | `mt_look(result_path, frame, x, y)` for spots. `mt_look(result_path, track_id)` follows the track, including any requested `frame`. |
| "Reject 3 and 7", "drop tracks under 5 frames" (the page's IDs button shows track numbers) | Preview a rule: `mt_curation_select(result_path, criterion, parameters)`. Record edits: `mt_curation_add_ops(result_path, output_path, operations, author_name)`. Apply: `mt_apply_curation(result_path, curation_path, output_path)`. Who made each edit: `mt_curation_review(result_path, curation_path)`. |
| Pastes a log from the viewer ("apply my edits") | Save the text unchanged as `curation.json` beside the result, then `mt_apply_curation(result_path, curation_path, output_path, viewer_bundle_path, movie_path)`. A kymograph review: save it unchanged, then `mt_apply_kymograph_review(record_path, review_path, output_path)`. |
| "Faster far from the cell body?" | `mt_regions(result_path, movie_path)` gives growth rate by distance ("Divided into quarters": no distance estimate). A finer profile: PREFIX_segments.csv (`csv_prefix` on `mt_track`) holds each segment's speed and `distance_from_body_um` (blank: no cell body); its medians by distance are segment speeds, not the growth rate, with no error bound. |
| "Plot speed against time", any custom analysis | Compute in a cell from the CSVs `csv_prefix` writes; `mt_columns` names their columns. |
| "What did it measure?", "make a figure" | `mt_summarize(result_path)`. A figure, in a cell: `from mtrack import biology; biology.summary_figure(biology.measure(result_json, movie_path), png_path)`. |
| "Write the methods" | `mt_methods(result_path)`; after edits, the original `result_path` and `curation_path`. It covers one movie; a group comparison's line comes from `mt_track_many` or `mt_stats_table`. |

## No label named

`mt_track` without `marker_mode` judges the label from the image, and the
statuses rest on that judgement; `marker_mode` names the label and skips it. A
stop on suspected tubulin, or an assumed EB label, leaves the label unknown;
the rate holds only for EB comets. The label decides the method: EB comets
(moving dots at growing tips) give growth rates with `mt_track`; tubulin along
whole filaments gives kymographs; a labelled tip takes
`marker_mode="labelled_tip"`.

## Facts

- **The `mt_*` tools run the trust checks.** mtrack computes no SEM or
  p-value, and a rate computed from its CSVs has not passed the trust checks,
  nor has detection or linking written in a cell.
- **A cell that loops over movies or `mt_*` calls stops at 60 s** and returns
  no values; many movies take one `mt_track_many`. If the `mt_*` tools do not
  load, a cell calls each as `host.mcp("mtrack-local", "<tool>", {…})`, which
  returns only the reply's text.
- **A comet disappearance is not a catastrophe**: comets also vanish out of
  focus or dim.
- **A kymograph median is descriptive**: it comes with its streak count and no
  error bound.
- **Experiments default to file-name dates**: without `experiments`
  (`replicates` on `mt_stats_table`), an interval is over imaging
  dates, not cultures or animals.
- **Formats.** mtrack reads `.tif`, `.tiff`, `.ome.tif`, `.ome.tiff`, `.stk`, `.npy`, the microscope files `.lsm`, `.nd2`, `.czi`, `.lif`, `.oib` and `.oif`, and the videos `.mp4`, `.avi`, `.mov`, `.mkv`, `.m4v` and `.wmv` (a video's numbers are qualitative).

## Statuses

- **usable**: the number stands, with any printed ±% (simulated-comet error
  at that speed), assuming correct calibration and near-straight paths.
- **usable with caveats**: the number stands under the printed caveat.
- **withheld**: mtrack measured the movie and does not trust the number; the
  reply gives the reason and a next step.
- **not measured**: the movie cannot give it; the reply says why.

Routine notes change no number.

## Changing mtrack

- Code: `python/src/mtrack/` (the analysis and the `mtrack` command),
  `connector/src/` (the `mt_*` tools), `viewer/` and `kymograph-viewer/` (the
  pages), `skills/` (this file); `docs/CONTRACT.md` gives the result and CSV
  formats, `AGENTS.md` the change recipes and checks.
- Test: `PYTHONPATH=python/src .venv/bin/python -m pytest python/tests`.
  Rebuild the pages and tools: `node viewer/build.mjs`,
  `node kymograph-viewer/build.mjs`, then `npm --prefix connector run build`;
  their tests: `node connector/scripts/regression-tests.mjs`.
- Claude Science runs the change after `node scripts/setup_claude_science.mjs`
  and an app restart. Its `mt-track` environment belongs to the app; extra
  packages go in the checkout's `.venv`.

## More

Everything else: the mtrack repository's `docs/ASSISTANT_REFERENCE.md`.

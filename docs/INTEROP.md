# Other segmentation and tracking tools

## Bring your own detector

mtrack bundles no AI model. SAM3, Spotiflow or any other detector runs outside
mtrack and hands over a CSV of spots, or a label mask for `--roi-mask`.

### Compare a detector with mtrack's in three commands

Your detector writes `spots.csv`, one row per spot: `frame` (0-based frame of
the movie file), `y_px` (row) and `x_px` (column), in pixels, with (0, 0) the
centre of the top-left pixel. `y_px` runs from 0 to the movie's height minus
0.5, and `x_px` from 0 to its width minus 0.5. A row outside, such as 255.6 in a
256-pixel movie, stops the import; nothing is clamped. `t`, `y` and `x` are read as
`frame`, `y_px` and `x_px`, and `track` as `track_id`, in any letter case.
A table with `X`, `Y` and one `Slice` or `Frame` column is read as Fiji
Results, with frames from 1, when its header holds only those three, starts
with Fiji's blank row-number column, or holds a Fiji measurement such as `Mean`
or `Area` ([Fiji Results](#bring-fiji-selections-and-points-into-mtrack)). For a
table from another tool, use `frame`, `y_px`, `x_px`. An optional `score`
keeps the detector's confidence on each point. Then run:

```bash
mtrack track movie.tif --axes TYX --detections spots.csv --detector-name mytool -o mine.json
mtrack track movie.tif --axes TYX -o mtrack.json
mtrack compare mtrack.json mine.json --movie movie.tif
```

`--axes TYX` says the images are time points, which a plain TIFF does not
record; leave it out when the file records its axes.

A plain TIFF also records no pixel size and no frame interval. Without them,
`compare` prints "Growth rate: mtrack withheld, mytool withheld." Add
both values to both `track` commands, here 0.1 µm per pixel and 2 s per frame.
Use your movie's values:

```bash
mtrack track movie.tif --axes TYX --pixel-size-um 0.1 --frame-interval-s 2 \
    --detections spots.csv --detector-name mytool -o mine.json
mtrack track movie.tif --axes TYX --pixel-size-um 0.1 --frame-interval-s 2 \
    -o mtrack.json
```

Leave both flags out when the file records the values. `compare` takes no
calibration flags; run it as shown above.

- `--detector-name` takes lowercase letters, digits, `_`, `.` and `-`. `dog`,
  `log` and `steerable` are mtrack's own detectors and are refused.
  `--detector-version 1.0` records the version.
- Give both `track` commands the same options for plane, frames and
  calibration (`--z`, `--frames`, `--pixel-size-um`, `--frame-interval-s`).
  `compare` refuses results of another movie, plane or calibration.
- On 61 frames of 512 x 512 px the three commands take about three minutes.
- Before it measures anything, mtrack checks the CSV against the movie. It
  refuses swapped `y_px` and `x_px`, frames counted from 1, positions in
  micrometres and a `track_id` column, and each message names the fix.
- To try a stricter threshold, keep the rows with a higher score and run the
  first command again.

`mtrack compare` matches spots one to one in each frame within 3 px
(`--match-px`), the rule mtrack's validation scores with. It prints how many of
mtrack's spots the other detector finds and how many it adds, and both growth
rates. It counts the tracks on each side that have a partner, and it draws
`compare.png`. `compare_tracks.csv` names the tracks without one (`not_followed`).
Agreement on a real movie does not say which detector is right. On the six
demo neurons, a plain Laplacian-of-Gaussian filter (scikit-image) found 87% to
over 99% of mtrack's spots, added 2% to 16%, and gave growth rates within
0.6 µm/min of mtrack's.

### A stand-in detector to try it with

No detector yet? `examples/external_detector.py` is in the repository and not in
the pip install, so run it from a clone. It needs numpy, pandas, tifffile and
scipy, and reads one channel and one plane (frames x rows x columns):

```bash
python examples/external_detector.py movie.tif spots.csv
```

Its `detect(frame)` returns `(y, x, score)` rows from a band-pass filter, and
one comment marks where a model call goes. Run your own detector in its own
environment, and read the movie with tifffile, not mtrack. On the demo neuron
movie the first line of `compare` reads `mydetector finds 82% of mtrack's spots
and adds 259 more, 1% of mtrack's 19,153. Of these, 91 lie within 6 px of
mydetector's matched spots. Growth rate: mtrack 19.8 µm/min (usable),
mydetector 19.7 µm/min (usable with caveats).`

On a simulated movie with known truth, both detectors get a score:

```bash
mtrack synth --no-track -o sim
python examples/external_detector.py sim/movie.tif sim/spots.csv
mtrack track sim/movie.tif --detections sim/spots.csv --detector-name mydetector -o sim/mine.json
mtrack track sim/movie.tif -o sim/mtrack.json
mtrack compare sim/mtrack.json sim/mine.json --truth sim/groundtruth.json --movie sim/movie.tif
```

On the default simulated movie the stand-in filter prints `F1 against the
truth: mtrack 0.90, mydetector 0.96; growth-rate error -4.5% and -4.3%.`
One movie is one sample: score several `--seed` and `--preset` values before
choosing a detector.

### A worked example: Spotiflow

`examples/spotiflow_detector.py` runs Spotiflow 0.6.5 (model "general") in its
own environment, 2.5 CPU-seconds per 512 x 512 frame. Its `score` is the
model's probability. On the demo neuron, compare printed `spotiflow finds 90%
of mtrack's spots and adds 5,534 more, 29% of mtrack's 19,153. Of these,
4,766 lie within 6 px of spotiflow's matched spots.` Spotiflow often marks one
comet two or three times along its tail. The extra spots crowd linking, so mtrack
withheld Spotiflow's growth rate.

`--merge-spots-px N` merges spots closer than N px in a frame, keeping the highest score.
Merging can join two real comets closer than N px. Off by default.
Simulated movie: 6 px was the smallest distance with a usable rate (F1 0.82, error -1.1%).
At 6 px, merging left 62 of the 1,506 true comet positions with no spot.
For 6 of them the kept spot sat on another true comet; for 56, on no comet.
Demo neuron: at 2, 3 and 4 px Spotiflow found 90%, 90% and 89% of mtrack's spots.
The rate stayed withheld at all three. At 6 px it read 20.6 against 19.8 µm/min, usable with caveats.

Spots scoring 0.7 or more gave 61% and
8%, and 20.1 against mtrack's 19.8 µm/min. On two simulated movies (default,
`--seed 7`), F1 against the truth was 0.90 and 0.91 for mtrack. Spotiflow
scored 0.69 on both, 0.78 at 0.7. SAM3 returns masks and needs approved access
to its weights; `examples/masks_to_spots.py` turns masks into this CSV.

## How mtrack checks what another tool supplies

mtrack can measure what another tool found. The other tool supplies one stage:
points (a detector such as Spotiflow), links (a tracker such as TrackMate or
Trackastra) or masks (a segmenter such as Cellpose-SAM). mtrack then computes
the growth rate, QC, trust rating, review page and kymographs as it does for its
own tracks, and the result names the tool that made each supplied stage.

Before it reports a number, mtrack checks every supplied position against the
movie:

| Check | Refused when | What the message tells you |
| --- | --- | --- |
| Signal at the points | median signal under 1 noise unit (comets on the low-SNR synthetic movie measure 2) | the points sit on background: wrong movie, µm instead of px, or y and x swapped |
| x and y swapped | the swapped reading gives 1.25 times more signal | swap the two columns |
| Frame numbering | one frame earlier or later gives 1.25 times more signal | subtract or add 1 to `frame` |
| Image size and frames | a point outside the image, or on a frame the run does not read | convert or renumber first |
| Pixel size (TrackMate, GEFF) | the file's pixel size differs from the movie's by more than 1% | re-export from this movie |
| A track table passed as detections | the table has `track_id`, `TRACK_ID`, `particle` or `gap` | use `mtrack import-tracks` |
| A label image saved transposed | 10% more comets fall inside the masks with x and y swapped | transpose the array |

Frames are 0-based frames of the source file on import and export, also after
`--frames`. Positions are 0-based pixel centres, `y` the row and `x` the column.
On the act-2 neuron movie, mtrack's own detections measure 8.2 noise units at
the points; the same table with x and y swapped measures 0.1 and is refused.

Passing these checks shows the positions fit this movie. It does not rate the
detector: how well it chose the spots stays unassessed, and every
external-detection run carries `detection_quality_unassessed`. The growth rate
line says so: `positions match the movie, but the detector's spot choices are
unchecked`. `compare` prints each rate with its status, so a supplied-spots
rate reads `usable with caveats` there too. A status both rates share comes
first: `Growth rate usable with caveats: mtrack 12.0, mytool 12.0 µm/min.` The
caveat's words stay in each run's own growth line.

## In Claude Science

Say it in one sentence: "I tracked this movie in TrackMate, here is the XML,
what does mtrack make of it?" The assistant calls `mt_import_tracks` (movie,
tracks file, the tool's name; `compare: true` also runs mtrack) and answers:

- the growth rate from the imported tracks and its status;
- mtrack's own rate, the difference, and how many imported tracks match an
  mtrack track (paired one to one by the ISBI 2012 track rule, within 5 px);
- how many of the comets mtrack finds the imported points cover, and how many
  imported points sit on no comet (paired within 2 px per frame);
- crowding judged on mtrack's comets at the imported tracks' longest step,
  so a tool that exported only its linked spots cannot make a crowded movie
  look sparse. On the crowded preset, mtrack's own tracks imported back are
  withheld, as mtrack's own run is: 37% of the movie's comets are crowded.
  Judged on the supplied points alone (27% crowded), they would read usable
  with caveats.

"Export these tracks for napari" calls `mt_export` (napari, imagej,
trackmate-csv, geff, ctc or tracks-csv), which returns the paths and how to
open them. The napari line opens the movie only when its checksum matches the
result's; pass `movie_path` when the movie is not beside the result. Fiji has
its own section below.

## Tracks from TrackMate (Fiji)

TrackMate 8 runs Cellpose-SAM, StarDist and Spotiflow as detectors and
Trackastra as a tracker, so this one route covers those models.

1. In TrackMate, finish tracking, then save the session: **File > Save** (or the
   save button on the last panel) writes `session.xml`.
2. Run:

   ```bash
   mtrack import-tracks movie.tif session.xml --tracker-name trackmate \
       --tracker-version 8.0.0 -o result.json --html review.html
   ```

You get a normal mtrack result. The short reply gives the growth rate and its
status; with `--verbose` the output opens with `EXTERNAL TRACKS: trackmate
<sha256>` and the signal measured at the points. The result carries the
`linking_external` and `detection_quality_unassessed` flags. mtrack reads the
filtered tracks, converts micrometres with the session's own pixel size, and
cuts each split or merge into separate tracks (comets do not divide; the counts
are in `params.link.tracks_read`). Positions are divided by the session's
`pixelwidth`, because TrackMate stores them in the image's calibrated units;
a headless save that leaves the model's unit label at "pixels" is read the
same way. The simplified **Export tracks to XML file**
action also works; its positions are converted with the movie's pixel size.
A script that never calls `model.setPhysicalUnits` labels micrometres as pixels,
and this export carries no pixel width. When the movie's pixel size is known and
under 0.5 µm, and the positions reach over half of the movie's field in
micrometres without passing its edge, mtrack reads them as micrometres
(`params.link.tracks_read.coordinates` says `calibrated_units`). Any other
pixel-labelled export stays in pixels.

Checked on a real session. TrackMate 8.1.6 ran from a script on the 61-frame
control neuron: LoG detector (radius 0.42 µm, quality 30 or higher), simple LAP
tracker (links and gaps up to 0.6 µm, gaps up to 2 frames). mtrack read the
session and the export alike. It found 1,600 tracks of 5 spots or more, the
count TrackMate gives. 99% of mtrack's own comet spots lie within 3 px of a
TrackMate spot.

The growth rate is withheld for that run, because 30% of the tracks zigzag.
The median of its segments is 16.1 µm/min; mtrack's own is 19.8. With quality 80
or higher it reads 17.0 µm/min, usable with caveats. The rate follows
TrackMate's linking distance: 12.3 µm/min at 0.4 µm and 17.2 at 1.0 µm, and
both are withheld (zigzag at 0.4, crowded spots at 1.0). Quote a TrackMate rate
with its quality threshold and linking distance.

## Tracks from Trackastra, btrack or any Python tracker

Save the napari tracks array as a CSV with the columns `track_id, frame, y_px,
x_px`:

```python
import pandas as pd
# Trackastra: tracks, graph, _ = graph_to_napari_tracks(track_graph)
# btrack:     tracks, properties, graph = btrack.utils.tracks_to_napari(tracks, ndim=2)
pd.DataFrame(tracks[:, :4], columns=["track_id", "frame", "y_px", "x_px"]).to_csv(
    "tracks.csv", index=False)
```

```bash
mtrack import-tracks movie.tif tracks.csv --tracker-name trackastra -o result.json
```

A 2-D napari tracks array is `[track_id, t, y, x]`; a 3-D one has a `z` column
before `y`, and mtrack reads 2-D tracks only. Rows with `gap` true are dropped,
because they are interpolations. btrack fills unobserved frames with predicted
"dummy" points (`Tracklet.dummy`); drop them before saving, or mtrack counts
them as observations.

Trackastra links masks, not points. To link mtrack's comets with Trackastra,
give it mtrack's comet discs: `mtrack export result.json --to ctc -o
comets_ctc/` writes one uint16 mask per frame. Run Trackastra in its own Python
environment, not in the one mtrack uses.

## Tracks as GEFF (Trackastra, ultrack, laptrack, napari-geff, motile-tracker)

Trackastra writes GEFF with `trackastra.tracking.write_to_geff(track_graph,
masks_tracked, outdir="tracked_geff.zarr")`.

```bash
pip install geff
mtrack import-tracks movie.tif tracks.geff --tracker-name ultrack -o result.json
```

mtrack reads the time axis and two space axes named `y` and `x`. Time must be
in frames, or in a time unit together with a confirmed frame interval. Space in
pixels is read as is; a scale with a length unit on pixel axes is the file's
pixel size and must match the movie's within 1%. Space in micrometres is
converted with the movie's pixel size. An axis offset is refused.

## Points from Spotiflow, trackpy or TrackMate spots

For Spotiflow, start from the worked example above. Points go through
`--detections`, and mtrack links them:

```bash
mtrack track movie.tif --detections spots.csv --detector-name spotiflow \
    --detector-version 0.6.5 -o result.json
```

The CSV needs `frame, y_px, x_px` (or `t, y, x`). Spotiflow returns `(y, x)` in pixels; trackpy
calls the columns `frame, y, x`; TrackMate's spot table is in micrometres
(`POSITION_X`, `POSITION_Y`) and must be divided by the pixel size first. A
table with a `track_id` column is refused here: import it as tracks.

## Masks from Cellpose-SAM, micro-SAM or StarDist

Masks group comets by cell; they do not change a rate. Save an integer label
image on the movie's pixel grid (uint16 TIFF, `y` the row), then:

```bash
python -m mtrack.regions --result result.json --labels cells.tif \
    --model cellpose-sam --review-status unreviewed -o regions.json \
    --movie movie.tif --html-output cells.html
```

A Cellpose `_seg.npy` file is a pickled dictionary, which mtrack never loads:
save `masks` from it with `tifffile.imwrite("cells.tif", masks)` first.
Overlapping SAM masks go through `mtrack.regions.labels_from_masks` in Python.

## Exports

```bash
mtrack export result.json --to tracks-csv -o tracks.csv     # what import-tracks reads
mtrack export result.json --to napari -o napari_tracks.csv  # track_id,t,y,x
mtrack export result.json --to trackmate-csv -o spots.csv   # TrackMate-style spot table in µm and s
mtrack export result.json --to geff -o tracks.geff          # needs pip install geff
mtrack export result.json --to ctc -o ctc_folder/           # masks + res_track.txt + labels.csv
mtrack export result.json --to imagej -o fiji/              # overlay TIFF, ROIs and TrackMate XML
```

In napari: `viewer.add_tracks(numpy.loadtxt("napari_tracks.csv", delimiter=",",
skiprows=1))` over the raw movie. All exports use source frames and leave out
gap-filled points. A CTC track with unobserved frames is split there into labels
joined by a parent link; `labels.csv` maps each label back to `track_id`.

Exported track tables and the bundle's TrackMate XML read back in with
`mtrack import-tracks MOVIE FILE --tracker-name NAME`, as does the points table
of `mtrack track --csv`
(its `#` calibration lines are skipped). A TrackMate spot table in µm is
divided by the movie's pixel size, also when TrackMate itself exported it with
its extra header rows. A CTC folder is read from its masks: each label's
position is the centroid of its pixels. GEFF reads back when the geff package
is installed.

Beside each CSV set mtrack writes a column guide: `--csv PREFIX` writes
`PREFIX_columns.txt`, and `--to tracks-csv -o tracks.csv` writes
`tracks_columns.txt`. It gives each column's unit and meaning, including the
zero and sense of `direction_rad`, the lags behind `msd_alpha`, and how
`intensity` and `snr` are measured.

## ImageJ and Fiji

mtrack hands its tracks, comets, marks and kymograph lines to Fiji as one
folder, and reads back the areas, lines, point tables and TrackMate files you
save in Fiji.

### Open mtrack tracks in Fiji

```bash
mtrack export result.json --to imagej -o fiji/ --movie movie.tif \
    --marks marks.json --kymograph line.kymograph.json
```

Omit `--movie` if the movie is beside the result or in the working folder.
Marks and kymograph records are optional. `marks.json` is a marks document, such as
the file `mt_marks` saves for pasted marks and names on its "Marks file:" line. Repeat
`--kymograph` to bring several records from the same image. mtrack refuses a
record from another movie, and marks from another movie or tracking result.
In the connector, use `mt_export` with `to: "imagej"`, and pass `movie_path`,
`marks_path` or `kymograph_paths` as needed.

The folder holds these files, named after the movie:

| File | Contents |
|---|---|
| `<movie>_tracks.tif` | the calibrated tracking view, which the TrackMate session uses |
| `<movie>_stack.tif` | for a Z stack, all planes, time points and channels in an ImageJ hyperstack |
| `<movie>_RoiSet.zip` | when there is at least one selection, the same selections for the ROI Manager: `track N` paths, `comets frame F` points (F counted from 0), `analysis region N`, `mark m1`, `kymograph 1` lines |
| `kymo_<line>.tif` | one 32-bit TIFF per kymograph line (see Kymographs in Fiji) |
| `<movie>_tracks.xml` | the tracks as a TrackMate file |
| `<movie>_tracks.csv` | one row per tracked point, with a column guide beside it |
| `open_in_fiji.ijm` | a macro that opens the movie and kymographs in Fiji |
| `Rotate the stack in 3D.ijm` | for a Z stack, makes a brightest-point rotation about the vertical axis and saves `3D rotation.tif` |

In a movie with one Z plane:

- Track paths, the analysis region, kymograph lines and marks drawn on all
  frames show on every slice.
- Comet points and a mark drawn on one frame show on that frame's slice only:
  mtrack's frame 30 is Fiji's slice 31.
- An area covers exactly the pixels mtrack's tracking counts inside it; Fiji's
  Measure counts the same pixels.
- The movie keeps its 8-bit or 16-bit type when every analysed pixel is a
  whole number within that type's range. Otherwise it opens as 32-bit, as a
  mean projection with fractional averages does.
- Each mark keeps its note and track numbers as ROI properties, and each
  kymograph line carries its sampling width as its line width.

For a Z stack, `open_in_fiji.ijm` opens the full stack on the tracked channel
and plane. Comets and the path segment leading to each detection appear on
that plane at the detection's time point. The analysis area and kymograph
lines stay on the tracked plane. Marks with a saved Z position appear on
that plane. A mark drawn in mtrack on the tracked plane goes back to that
plane. The separate tracks TIFF gives TrackMate the same one-plane movie.

If mtrack tracked a maximum or mean projection, the macro opens the stack
and brings the merged movie with its tracks to the front. Marks drawn on
the merged movie stay with it. Marks saved on a slice go on the stack and,
when present, are also saved in `<movie>_stack_selections.zip`.

The stack TIFF carries pixel size, voxel depth and time between volumes
when those values are known. It opens by itself for **Orthogonal Views**,
**3D Viewer** and **Image › Stacks › 3D Project**. Run
**Rotate the stack in 3D.ijm** to turn the first time point of the tracked
channel, using its slice spacing. The macro writes the rotation next to
the movie and starts it in desktop Fiji.

To work with the folder:

- **See the tracks.** Run `open_in_fiji.ijm` from **Plugins › Macros › Run**.
  The TIFF opens with track paths, frame-specific comet points, the analysis
  region, and any marks and kymograph lines you included.
- **Edit selections.** If the bundle contains an ROI ZIP, open it in **ROI Manager › More › Open**.
- **Edit tracks.** Open the XML with **Plugins › Tracking › Load a TrackMate
  file**. To bring tracks back, run
  `mtrack import-tracks movie.tif movie_tracks.xml --tracker-name trackmate`
  with the XML path from the bundle. For the original Z stack, use the same
  `--z` and `--channel` as the first tracking run. Each spot carries its mtrack track number
  (`MTRACK_TRACK_ID`). While every spot keeps one and no track was split or
  joined, the tracks come back under their mtrack numbers; otherwise mtrack
  numbers them anew.
- **Open the table.** Open the bundle's tracks CSV in Fiji's Results window.
  This CSV starts at the column headings. The regular `mtrack track --csv`
  tables contain calibration comments that Fiji's Results reader cannot read.

Use `--no-movie` or `no_movie: true` to leave out the movie TIFF. Run this
macro in desktop Fiji. It opens the original time series if you pass its path
as `--movie` or put it in the folder; otherwise it asks you to choose it. It
selects the recorded channel and Z plane or projection, applies the TrackMate
pixel size and frame interval, and loads the selections. Use the full bundle
when the macro cannot replay an axis override. With `--movie`, mtrack refuses
a file that is not the exact movie the result came from; a result that
records no checksum cannot confirm this. A `--no-movie` export refuses a movie
whose file name contains a line break or another hidden character: rename the
file.

For a Z stack, use the full folder to browse its planes, turn the volume,
or show selections saved on any other plane. The `--no-movie` macro opens
the tracking view in desktop Fiji.

The full export keeps 8-bit and 16-bit movie data when the analysis pixels fit
the source type. File names in the folder replace hidden characters and path
separators in the movie's name. ImageJ export uses source pixels and requires
square pixels and tracks made without drift correction.

### From the viewer page

The **Fiji** button in the viewer's tool strip holds three items. Each one
copies text: the page cannot start Fiji or save a file.

- **Copy for ImageJ** copies a macro that adds the picked mark, or every mark,
  to the ROI Manager. Open the movie in Fiji, then **Plugins › New › Macro**,
  paste, and **Run**. The macro stops on an image of another size or with too
  few frames. It ties a mark drawn on one frame to that frame. A mark drawn on
  all frames is tied to none, so Fiji shows it on every frame; save it again
  from the ROI Manager to keep it so, since the ROI Manager's **Add** ties a
  shape to the frame on screen. For marks with a Z plane, open the full
  hyperstack and the macro places the marks on their planes. The kymograph page's Fiji menu is in
  [KYMOGRAPH.md](KYMOGRAPH.md#review-the-artifact).
- **Copy request: open in Fiji** copies a request, with your marks, to paste in
  the chat. The assistant writes the folder above with `mt_export` and says how
  to open it.
- **Copy request: bring from Fiji** copies a request to paste in the chat. Then
  give the assistant the `.roi` or `RoiSet.zip` you saved from the ROI Manager.
  `mt_marks` (`roi_file`) brings back up to 500 selections you drew. It skips
  the tracks, comets, analysis regions and kymograph lines mtrack exported and
  says how many. Your own selections come back whatever their names. Save
  from the full stack to keep the frame and Z position. A
  selection keeps its Fiji name when that name starts with a letter and has
  at most 16 letters, digits, `_` or `-`; any other becomes `fiji1`, `fiji2`
  and so on, with the note `Fiji: <name>`. The reply offers `mt_export_viewer`
  with the returned marks file as `marks_path`: the tracks viewer opens on the
  frame of the first brought mark that has a rate (otherwise the first), with that mark picked and its card open, and the
  status line names what came in. You can also paste the returned text under
  **Marks › Paste marks** and press **Load**. The reply names the movie it used
  because Fiji selections carry no movie identity.

The reply names the Fiji Z plane when the saved selection records it.
A mark on the tracked plane appears on the image and can give a growth rate
when tracking quality permits. Marks from other planes stay in the Marks
list with their plane and frame. The reply names the tracked plane and gives
no growth rate for those marks. For a projection, a mark from an individual
slice is kept as a slice mark. A mark with no Z position follows the tracking
view, as when drawn on the merged movie.

### Bring Fiji selections and points into mtrack

Save an area or line as a `.roi` file, or save several of the same kind from
ROI Manager as a ZIP. Pass either file with `--roi-file`, or as `roi_file`
on the matching connector tool.

```bash
mtrack track movie.tif --roi-file area.roi -o result.json
python -m mtrack.regions --result result.json --roi-file areas.zip --output regions.json
mtrack kymograph movie.tif --mode line --roi-file lines.zip -o lines.kymograph.json
```

Tracking and regions use rectangles, polygons, freehand and traced areas,
ovals, ellipses and rotated rectangles. mtrack approximates oval outlines with
polygons and reads the saved outlines of ellipses and rotated rectangles.
Regions also reads straight-edged composites, including separate parts and
holes. For a curved composite or a rounded rectangle, use Fiji's
**Edit › Selection › Create Mask** and save a TIFF.
Pass `--roi-mask MASK.tif:255` to track or
`--labels MASK.tif --model "ImageJ ROI Manager" --review-status manual` to regions.
The tracking mask route uses the outer outline. The regions label route
preserves any holes in the mask.
Kymographs use straight, segmented or freehand lines.
These commands apply the saved geometry to every frame, and imported areas
select the pixels Fiji counts. If an ROI records a channel, use the
corresponding mtrack channel, which counts from zero.

Use a Fiji point Results CSV with `X`, `Y` and either `Slice` or `Frame` as
`--detections FILE.csv --detector-name fiji`, with or without row numbers.
Pass `--fiji-results-units px` for uncalibrated coordinates or
`--fiji-results-units um` for micrometres. In `mt_track`, use
`fiji_results_units`. For micrometres use a movie with confirmed calibration
or supply `--pixel-size-um`. mtrack applies a readable ImageJ origin from the
movie for µm tables and checks any recorded `Ch` against the selected channel.
If mtrack cannot read a shifted origin, reset it in Fiji under
**Image › Properties** and measure again. Save from the same time series as
comma-separated CSV with decimal points. mtrack reports the conversion. With
`px`, on a movie of 0.25 µm pixels or finer, mtrack warns when every point
would also fit inside the field read as µm, a sign the table is in µm. With `um`, points
outside the calibrated field are refused.

The bundle's tracking areas hold the pixels tracking counts, and its polygon
marks hold the pixels the regions command counts. To send the regions
command's own areas to Fiji, add `--imagej-rois FILE.zip` to the
`python -m mtrack.regions` run. The two edge rules can count different pixels along
an area's edge; for each, Fiji counts the same pixels as mtrack.

### Coordinates and frames

Fiji draws area outlines on pixel corners and counts frames from 1. mtrack
places every position on a pixel centre, (0, 0) at the centre of the top-left
pixel, and counts frames from 0. Export and import convert both ways:

| Fiji item | On export from mtrack | On import to mtrack |
|---|---|---|
| Point, straight line, segmented line | Swap y,x to x,y. | Swap x,y to y,x. |
| Area | Trace the included pixels along their edges at whole-number Fiji corners. | Swap the axes and subtract 0.5. |
| ROI position, `Stack.setFrame`, Results frame | Add 1 to the source frame; a mark on all frames gets position 0. | Subtract 1 from the Fiji frame; position 0 means all frames. |
| Hyperstack Z position | Add 1 to the source Z index. | Subtract 1 from the Fiji Z plane. An unset Z position follows the tracking view. |
| Results X and Y | Fiji measures in µm on a movie calibrated in µm. | With `um`, divide by µm per pixel. Add the recorded origin in pixels with either unit. |
| TrackMate XML and bundle tracks CSV | Use 0-based source frames. | Keep the frame number. |

### Kymographs in Fiji

The bundle writes each supplied kymograph as a 32-bit TIFF. With calibration,
x is distance in µm and y is time in seconds. Use Fiji's **Avoid
interpolation** option in Reslice to keep one output row per frame.
For a segmented line, mtrack and Reslice can differ by one column per
interior vertex, with the offset accumulating along the line.
KymographBuilder's image carries no time calibration. To measure a Fiji
line with mtrack, bring the line ROI and sample it on the source movie.
A Fiji line's width sets the kymograph's sampling width unless you pass
`--width-px` (`width_px` in `mt_kymograph`), and the reply names the width
used. If Fiji saved no width, mtrack samples 3 px wide and tells you how to
request 1 px. For lines of different widths, import them separately or pass one
shared width.

### Limits

- Export needs square pixels and tracks made without drift correction.
- The `--no-movie` macro loads the selections through the ROI Manager, which
  headless Fiji cannot open: run it in desktop Fiji, or export with the movie.
- Open the ROI set on the TIFF it came with. A set exported for a 2D tracking
  view uses frame positions for that view. The set for a full Z stack uses the
  source channel, Z and time positions.
- An exported area whose pixels touch only at a corner, or enclose a hole, is
  saved as a composite selection. Fiji shows and measures it. Tracking with
  `--roi-file` refuses it, so track through a mask, as above;
  `python -m mtrack.regions --roi-file` counts it with its holes.
- A Results table does not record its units, and a table read with the wrong
  `--fiji-results-units` can still pass mtrack's position checks.
- Only the connector's `mt_marks` turns Fiji selections into viewer marks. The
  commands take them as areas for tracking and regions, and as lines for
  kymographs. A selection saved on a hyperstack is placed by its channel,
  slice and frame. Selections on a different channel are skipped. Areas
  brought into the viewer follow the outside edges of the pixels Fiji counts.
- The folder's file names replace hidden characters and slashes in the
  movie's name. A `--no-movie` export refuses a movie whose file name contains
  a line break or another hidden character: rename the file.

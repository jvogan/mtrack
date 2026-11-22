# Kymograph workflow

`mtrack` samples movie intensity along a line or polyline for each selected
frame. The resulting kymograph places distance on the horizontal axis and time
on the vertical axis. The HTML page shows the kymograph, the measured streaks
and a close-up of the movie around the line, which plays in step with the
kymograph's time cursor.

The workflow has two records:

- `mtrack.kymograph.v1` contains the source and sampling provenance, sampled
  intensities encoded as little-endian float32, ROI decisions, and
  Python-computed measurements.
- `mtrack.kymograph.review.v1` contains browser-entered ROI decisions,
  directions, and segment endpoints. Python verifies this record against the
  source kymograph and recomputes every measurement.

Every newly sampled record carries automatic streak measurements
(`auto_measurements`): mtrack finds the streaks in each kymograph, fits each
one, and reports its speed with an uncertainty, a pooled rate, and, for paths
drawn from tracks, the tracker's speed for the same comet. They start with
status `auto` (measured by mtrack, not yet reviewed). Hand-marked
`measurements` start empty; numbers shown while drawing a segment in the
browser are previews.

## Automatic streak measurement

On a kymograph, a moving EB comet draws an oblique streak; its slope is the
comet's speed along the path. `mtrack.kymograph.auto_measure` (run by
`build_document` unless `auto_measure_streaks=False`) measures every streak
from the sampled image, never from tracker points
(`mtrack.kymo_auto`, method `ridge_trace_theil_sen.v3+track_seeded_consensus`):

Distances in the cut-offs and link bounds are source pixels, whatever the
sampling step.

1. **Background.** Subtract each column's temporal median (lattice, cell
   body, fixed spots), then each row's median (frame-wide changes, bleaching).
2. **Ridge points.** Smooth along distance only (Gaussian, 1 px). In each row a
   local maximum above 2.5 noise SDs is a ridge point; a three-point parabola
   gives its sub-pixel column. The noise SD is the smaller of 1.4826 × MAD of
   the image and of the differences between neighbouring rows over √2 (rows
   are separate frames, so their noise is independent); on a crowded
   kymograph the whole-image MAD counts the streaks as noise.
3. **Linking.** The structure tensor of the image gives the local streak
   direction at each pixel. A streak's first link must land within 1.5 px of
   the position that direction predicts (at most 12 px away); later links within
   1.5 px of the position its recent slope predicts. Links are assigned
   greedily by cost; a streak may skip one row.
4. **Splitting.** A linked streak is split where its slope changes: one line
   against the best two-line split, by BIC (split when it improves by more
   than 6), recursively.
5. **Fit.** Theil–Sen slope, inliers within max(3 robust SD, 0.75 px), then
   least squares on the inliers in (frame, distance). Ridge positions in
   neighbouring rows share errors, so the standard error assumes AR(1)
   residuals and uses the exact finite-sample variance for the actual frames:
   ρ is the residuals' lag-1 autocorrelation plus `(2 + 4 max(ρ, 0)) / n`,
   clipped to 0–0.95; σ² = RSS / tr(M R) (M the residual maker, R_ij =
   ρ^|i−j|); Var(slope) = σ² wᵀ R w with w = (f − f̄) / Sxx; then the SE is
   scaled by t(0.975, n_eff − 2) / 1.96 so that slope ± 1.96 SE is a 95%
   interval on short traces too. A 0.05 px floor on σ stops a noiseless fit
   claiming SE 0. An error at the streak's ends that the residuals cannot
   show (a comet on a microtubule under 1 µm long peaks behind its tip) adds
   √2 × 0.25 columns / frames spanned in quadrature (`se_end_columns`): large
   on a 6-row streak, negligible on 30. That SE alone covered 84–89% per
   stratum in simulation, so every fitted SE is then multiplied by a stated
   1.25 (`se_widening`). It
   covers scatter in the ridge positions, not calibration error, linking
   errors or the choice of split.
6. **Units.** Slope in px/frame is `column slope × step_px`, using the loaded
   frame numbers of each row, so strided or uneven frames are handled. With
   both axes calibrated, speed in µm/min is `|slope| × pixel_size_um × 60 /
   frame_interval_s`; with one axis assumed the rate is µm/frame, px/min or
   px/frame, as for hand-marked segments.

**What counts as a growth streak.** For an EB comet, motion is growth, so a
streak's speed is `|slope|` whichever way it runs along the path; the
classification is `growth` only when `marker_mode="comet"`, and `unclassified`
otherwise. A segment counts when it passes every cut-off:

| Cut-off | Value | Why |
|---|---|---|
| rows | at least 6 | shorter runs are dominated by localisation scatter |
| displacement | at least 3 px | a fixed spot is not a growth streak |
| residual RMS | at most 1.0 px (1.5 px for the tracked comet's seeded segment, on its inliers) | a curved or mislinked trace is not one comet |
| contrast (median ridge height / noise SD) | at least 3 | dim traces are mostly noise |
| slope significance, `|slope| / SE` | at least 5 | the streak must clearly move |

The `quality.score` (0–1; mean of length, contrast and scatter terms) ranks
and dims segments; `quality.passes` decides. A comet that crosses the 3 px
sampling band at an angle stays inside it for only a few frames, so the
6-row cut-off removes most off-axis streaks whose projected speed would be
too low.

**Pooled rate.** Median, quartiles, mean and SD over segments that pass and
are not rejected, in the record's best unit. Segments, not comets, are the
unit: one comet that slows makes two segments.

**The tracked comet's own streak.** On a track-mode path the track says
where to look and the image says how fast. Ridge points are every local
maximum of the filtered kymograph in each row the track spans, above 2.0
noise SDs (`seed_peak_threshold_sd`), at sub-pixel precision, so the streak
keeps its point in a row where a crossing comet is brighter. Pairs of points
within 4.5 px of the track (`seed_corridor_px` plus `seed_inlier_px`), at
least 5 rows apart, propose lines with a slope within half the track's
(`seed_slope_window_fraction`, at least 1 px/frame). Each line scores the
longest run of rows holding a ridge point within 1.5 px (`seed_inlier_px`),
with gaps of at most 2 rows (`seed_max_gap_rows`); rows of that run where
the line stays near the track count once more, so a comet that only crosses
the track loses to the comet the track follows. The winning line's nearest
point per row is fitted with the same fit and SE as every segment and
re-selected around the fitted line until the slope settles; once the line
is the image's own it may run on across gaps of 4 rows. Scatter and t are
judged on these inliers, and at least 60% of the rows the segment spans must
hold one (`seed_min_inlier_share`: `n_points` over `end.row − start.row + 1`,
rechecked by the validator). The tracker's coordinates are never fitted, and
the slope window is wide enough that a track 30% off in slope still gives
the image's slope. Comets change speed, so the streak is measured in
consecutive straight pieces: the fitted line is split where its slope changes
(by at least 0.3 px/frame, a quarter of the speed and 3 standard errors), a
piece that fails only its t is cut at its best break, and the same consensus
runs again on the track's rows before and after what is covered, until no
piece is found. A piece found there must lie along the track. No two pieces
share a row. A corridor fit (the brightest point within 3 px of the track,
re-centred on its own line) adds pieces of 10 rows or more where
they cover more rows, but only when it gives the same slope from the track
tilted 30% either way.
Each piece is a segment `auto-<roi>-0`, `auto-<roi>-1`, ..., status `auto`,
judged on its own by the same cut-offs except a 1.5 px scatter limit, with
its own rate and SE; `params.seeded_segment_ids` lists them, and the
validator refuses a list naming a missing segment or two pieces that share a
row. The cross-check pairs each piece with the tracker over that piece's
frames and weights both sides by the frames each piece spans. Unseeded
streaks that retrace a piece are dropped, so the comet counts once.

When there is no number, or the image disagrees with the track, the path's
`reason` gives one cause in plain words: no clear streak along this track;
crossing comets hide this streak; this comet barely moves; the streak runs
straight for too few frames to time; the streak is too faint to measure; the
streak is too ragged to fit; the streak changes speed (the track runs on off
the measured line, as a linking error does); or the streak covers only part
of the track. The detail (rows on the line, drift from the track, the
cut-off) is in `params.seed_details`, keyed by ROI id. A failing path has no kymograph rate and
adds nothing to the pooled rate. Crossing comets, a change of speed or partial cover point at the
track (two comets joined, or noise); faint, barely moving or too few frames point at the image.

**Streaks the tracer missed.** The same consensus runs without a track:
ridge points that no passing traced streak explains propose lines (pairs 5
to 15 rows apart, step within the comet cap), the longest run within 1.0 px
(`consensus_inlier_px`) wins, is fitted, judged with the unseeded cut-offs
and kept only when 75% of its rows hold a point (`consensus_min_share`); its
points are removed and the search repeats. On dense parallel streaks the
tracer jumps between neighbours; a line through the image's own points does
not. The aliasing guard below applies to every one. A streak found without a track must also
stand out from its brighter flank by 9.25 noise SDs × √rows and, under 16 rows, have a ridge SNR of
6.75; otherwise it is "faint streak: not measured" (the validator recomputes both from the pixels).
On blind real crops this cut the streaks a reader saw nothing under from 24% to 5% and kept 73% of
the clear ones; most faint streaks are dropped.

**What the two measurements share, and what they do not.** They share the
comet's identity and the frames: the track picks which ridge, where it
starts and for how long. They do not share positions or the slope: the
kymograph side is the ridge of the intensity profile along the path, from
the sampled pixels, on a line chosen by the image's own ridge points; the
tracker side is the 2-D detector's centroids, linked frame to
frame and projected onto the path. Both read the same movie pixels, so a
shared bias in the comet's apparent position (its shape, a neighbour's
blur) moves both. A large difference, or a track that runs on off the
measured line, is the information: the track probably joined two comets or
followed noise.

**Cross-check.** `kymograph_rate` is the seeded segment's speed;
`tracker_rate` is the same estimator (Theil–Sen, inliers, least squares)
applied to the tracker's projected points inside that segment's frames;
`difference` is kymograph minus tracker. With no usable seeded segment,
`tracker_rate` is the whole track's speed, `kymograph_rate` is null and the
reason says why. Rejecting the seeded segment in review withdraws the pair
(the record holds no track points to refit).

**Aliasing guard.** When parallel streaks are closer than twice a comet's
step per row, the tracer can join comet A in one row to comet B in the next
and draw a straight line whose step is the true step minus the spacing: a
confident, wrong, often backward slope. Each kymograph's streak spacing is
the first peak of its autocorrelation along distance (averaged over rows;
none when the peak is under 0.15). An unseeded segment fails, with the
reason in `quality.reason`, when its step per row exceeds half the spacing,
or when its trace is broken (step wider than the ridge) and a step one
spacing away would still be a plausible comet step (40 µm/min,
`max_comet_speed_um_min`, when both axes are calibrated; else 12 px per
frame, `max_comet_step_px`). In a repeating field the sampled image cannot
tell a step `v` from `v ± spacing`, so this cap is what keeps dense, slow,
continuous streaks: at 0.147 µm/px and 1 s the cap is 4.5 px/frame. The
spacing is measured around each streak (its own rows; columns within reach
of it), so a field of parallel comets elsewhere on the path does not fail
an isolated streak, and a weak first repeat (dim comets between bright
ones) does not hide a strong later one. The guard only downgrades, and the
validator recomputes it from the stored pixels before accepting a
downgrade.

**Faint streaks are not measured.** Judged by eye, about one unseeded
passing streak in four sat on nothing a person can see: real kymographs
carry a background that persists from frame to frame, and the noise SD,
measured between rows, does not see it. An unseeded segment fails with
"faint streak: not measured" unless its line stands out: the mean excess
over the brighter flank (3-5 columns out), in noise SDs, times the square
root of its rows, reaches 9.25 (`faint_min_flank_z`), and, for lines under
16 rows (`faint_long_rows`), the median ridge height along it reaches 6.75
noise SDs (`faint_min_ridge_snr`). On 150 judged streaks from four movies
(cut chosen on half, checked on the other half) the share on nothing among
passing fell from 21% to 3% and 75% of clear streaks were kept; most faint
ones are dropped too. The tracked comet's pieces are not affected. Like the
aliasing guard, the cut only downgrades and the validator recomputes it.

**Direction filtering.** `StreakParams(direction_filter=True)` splits the
image into forward- and backward-moving parts by Fourier direction filtering
before ridge finding. It is off by default: its hard spectral masks ring
around bright streaks and add false ones.

**When nothing is found.** A path with no passing streak has
`status: "no_streak"` and a reason (too few frames, no ridge above the noise,
no streak of 6 rows, or the cut-off most candidates failed). The rest are
still reported.

**Review.** The review page can accept, reject or redraw any automatic
segment. A review's optional `auto_segment_reviews` list sets
`status` to `accepted` or `rejected`; `apply_review` recomputes the per-path
and pooled summaries. Rejecting a segment removes it from the pooled rate;
nothing waits on review for a number to exist. **Redraw** rejects the
automatic segment and adds the hand-marked one drawn in its place.

**Few streaks.** Under 5 measured streaks, the reply, the summary, the page and
the kymograph picture give the speeds and no median. Comets in one cell differ: SD 5.7 at
19.8 µm/min on the control neuron. So a line's median of 5 to 9 streaks lies
within 25% of the true median about 9 times in 10. It lies within 15% only from
about 12 to 20 streaks (`docs/VALIDATION.md`).

**Limits.** On held-out simulations at SNR 6 and 15, the tracked comet's
pieces find 88-89% of episodes at 0.2% false, with 95-99% interval coverage;
streaks without a track are found at 68% with 0.3% false (64% and 0.0% on
background texture matched to real movies). On 40 paths in each of four real
movies, a piece passes on 82-87% of DMSO paths and 59-61% of taxol paths,
covering a median 50-56% and 29-30% of their rows. On the control neuron's
40 paths: 173 streaks, median 18.2 µm/min. Aliasing is guarded only where the streaks around
a segment repeat; two comets whose traces the linker joins on a sparse
kymograph can still give a confident wrong slope. In simulation the measured streaks read about 5% fast,
because faint and slow streaks are left out more often.

## Choose the ROI source

| Mode | Input | Use |
|---|---|---|
| `line` | One to eight reviewer-supplied lines or polylines | The filament path is already known from the image |
| `track` | One to eight explicit IDs from a matching `mtrack.result.v1` | A point track supplies a proposed straight axis or curved path |
| `auto` | Ridge-detection parameters and a requested proposal count | The image contains separated filament-like ridges and the reviewer wants starting ROIs |

**Automatic lines.** With a tracking result, lines follow the routes tracked
comets take. Lines are ranked by the tracked comets running along each,
whatever their speed. A track that moves under 2 px counts as a still spot.
At 1.8 px position error, a few fast comets can outrank many slow ones.
A line ends where the comet traffic it follows thins out. It may stop short
of a lone comet beyond that point. In one simulation it stopped 39 px short of a
single distal comet. On simulated processes where comets ran to the tip, lines
ended within 0.5 µm of the furthest comet.
The summary file lists the automatic lines longest first. It says which reach
the picture edge (within 3 µm), where the process may go on, and which end
where their comets stop. For the longest process, ask for eight lines; the
first letter listed is the longest, and its panel is in the kymograph picture.
The picture draws a line as two rails along the sampled strip, so the process
shows between them. Where two strips overlap, each line's centre is dashed in
its own colour. Dim processes are brightened for display only;
measurements read the movie. On a straight line, a comet that crosses at an angle makes a streak that
reads too slow. Only its motion along the line shows. The option
`--leave-out-crossing` compares the tracked comet's motion along the line with
its whole motion, over the streak's own frames only. Under 95% along, the
streak would read over 5% slow, so it is left out whole. A comet that turns
away after its streak keeps it. The record gives both distances, such as 2.8 px
across and 7.0 px along. The option is off by default. On the control neuron
it leaves out none of track 276's 10 streaks. In simulations it left out comets
crossing at 26 to 35 degrees and kept one at 10. On a curved line it left out a
crossing comet's slow streaks but kept one that read too fast: 8.76 µm/min
against a true 7.32 in a simulation. The rule leaves out slow streaks only.

**Track paths.** A track whose points stray over 3 px RMS from a fitted
quadratic gets no path and one sentence. A path bends with the track when a
straight line would read over 5% slow. Twelve neurons, 2,633 tracks with 15+
detections: 2,292 straight, 227 bent, 114 refused. Simulated arcs: straight
lines 1.5-10.8% slow, bent paths within 0.2%.

New lines start as proposed in Python, the CLI, and the Claude Science
connector. In the connector, a person's named line mark starts as accepted.
Python's `line_review_status="accepted"` and the CLI's
`--line-review-status accepted` record a completed reviewer decision. Track and
automatic ROIs begin proposed. Automatic mode returns an error when no ridge
meets the selected criteria.

Coordinates use `[y, x]` order in source-image pixels, with `[0, 0]` at the
centre of the top-left pixel; the sampler interpolates at pixel centres, and the
artifact's projection and its pointer readout use the same convention. Choose
the centreline and sampling width before building the
record. The page shows that geometry on the movie and its **Line** tool can
move it, but the page cannot resample the movie: it copies the new path for
the chat, and the record and page are rebuilt from it.

## Build the record and HTML in Python

Load the movie first when calibration is supplied by the user. This keeps the
calibration values and their provenance in the record.

```python
import mtrack

movie = mtrack.load_movie(
    "/abs/path/tubulin.tif",
    pixel_size_um=0.107,
    frame_interval_s=2.0,
    z="max",
)

record = mtrack.build_kymograph_document(
    movie,
    mode="line",
    lines_yx=[
        [(42, 18), (44, 57), (49, 102)],
        [(91, 12), (87, 68), (80, 119)],
    ],
    marker_mode="lattice",
    observed_end="plus",
    width_px=5,
    step_px=1,
    interpolation="linear",
    reduce="mean",
)

mtrack.write_kymograph_document(record, "/abs/path/tubulin.kymograph.json")
mtrack.write_kymograph_html(record, "/abs/path/tubulin.kymograph.html")
```

`z` is `max`, `mean`, `middle`, or a nonnegative slice index. Pass `axes`
only when the file's axis metadata needs an explicit override, for example
`axes="TYX"`. An axes override contains one to 64 uppercase ASCII letters with
exactly one `Y` and one `X`. Only `Q`, which denotes an unknown axis, may
repeat. A nonzero channel requires `C`, and a nondefault Z choice requires `Z`.
The record stores both load choices.

For selected point tracks:

```python
record = mtrack.build_kymograph_document(
    movie,
    mode="track",
    result="/abs/path/tubulin.mtrack.json",
    track_ids=[4, 11],
    curved=False,
    marker_mode="labelled_tip",
    observed_end="plus",
)
```

`curved=False` uses each track's principal axis. `curved=True` follows its
smoothed path. The record identifies the source tracking result and the exact
track IDs. For a comet track (`marker_mode="comet"`), track mode proposes
start-to-end as the growth direction from observed track motion; confirm or
change that proposal before classifying a segment. For a lattice, labelled-tip
or unknown marker the direction starts unknown, because a speckle or a tip
moves with growth and shrinkage alike and net motion does not show which end
is the plus end. Set it before classifying a segment.

Track coordinates must use the same source file, channel, image dimensions,
Z reduction, axes override, and unregistered pixel coordinate system as the
movie being sampled. A result that tracks a defined frame subset can provide
the spatial ROI for a longer view of that movie. Track mode rejects legacy
results that omit either load-provenance source field. A result made with
applied drift correction is rejected because its coordinates refer to
registered frames while this schema samples loaded source pixels. Reload the
source movie for kymographs; `Result.movie` and other preprocessed `Movie`
objects are rejected.

For ridge proposals:

```python
record = mtrack.build_kymograph_document(
    movie,
    mode="auto",
    n_lines=5,
    marker_mode="lattice",
    auto_method="sato",
    auto_sigmas_px=(1, 2, 3),
    auto_min_length_px=15,
)
```

Use `frame_cap=30` for an initial review of a long movie. The source dimensions
remain in the record. Each line records which frames it sampled from the
loaded movie, and the record maps those frames to the original movie. The
source projection and kymograph use the same sampled frames. When the
kymograph shows only part of the movie or skips frames, its time axis starts
at the first frame shown and its endpoint fields refer to the frames shown.
The results table and copied streaks use the original movie's frames and time.

## Build an artifact with the connector

`mt_kymograph` provides the bounded one-call route after the ROI and sampling
parameters are known. It writes the JSON record, a summary file, the page, and
two pictures it also returns: where each line runs (`NAME.lines.png`) and each
line's kymograph (`NAME.png`). The kymograph picture has time down and distance
left to right, at the page's contrast. Each measured streak is drawn as a thin
line with its speed beside it: green left to right, dashed red right to left.
It shows up to eight lines, in two columns from four lines up. With the
CLI, `--picture-output` writes it.

Manual line or polyline:

```text
mt_kymograph(
  movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/tubulin.kymograph.json",
  mode="line",
  lines_yx=[
    [[42, 18], [44, 57], [49, 102]],
    [[91, 12], [87, 68], [80, 119]]
  ],
  marker_mode="lattice",
  end="plus",
  pixel_size_um=0.107,
  frame_interval_s=2.0,
  z="max",
  axes="TYX",
  width_px=5
)
```

Selected tracks:

```text
mt_kymograph(
  movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/tubulin.track-kymograph.json",
  mode="track",
  result_path="/abs/path/tubulin.mtrack.json",
  track_ids=[4, 11],
  curved=false,
  marker_mode="labelled_tip",
  z="max",
  axes="TYX"
)
```

Automatic ridge proposals:

```text
mt_kymograph(
  movie_path="/abs/path/tubulin.tif",
  output_path="/abs/path/tubulin.auto-kymograph.json",
  mode="auto",
  n_lines=5,
  auto_straight=false,
  marker_mode="lattice"
)
```

Save the page file the reply lists (NAME.html) as a Claude Science artifact
and open it. The kymograph
artifact is separate from the MCP App used by the point-tracking viewer.
In track mode, omit `channel` to use the result's recorded channel. An explicit
different channel is rejected.

The connector reloads `movie_path`. It cannot receive a sliced or strided
in-memory `Movie`; use the Python route when exact frame selection matters.
Connector parameter `max_frames=N` samples the first `N` loaded frames.
Omit `axes` to use the file's axis metadata. In track mode, `z` and `axes`
must match the values used by `mt_track` to create the tracking result.

## Review the artifact

The page is one panel. The title row names the movie and the shown line's
median rate, and holds **File** and **?** (the page's keys). The tool strip
holds **Pick**, **Streak**, **Line**, **Undo** and **Play**, then **Layers**,
**Fiji** and **Copy for chat**. The status line answers the last action, reads
the time, distance and intensity under the pointer, and holds a chip per line
when there are several. Lines are named A, B, C; a line made from a viewer
mark keeps the mark's name, such as **Line m2**, and is drawn in white. The
drawer's tabs are **Streaks** (the table and the drawn streaks), **Lines**
(direction, **Accept line**, **Reject line**, **Exact ends**) and **Info**
(**How rates are computed**, then **Details**).

**Play** (`Space`) plays the movie close-up, and a cursor on the kymograph
marks the frame shown. With **Pick**, a click on the kymograph moves the movie
to that row's frame, and Left and Right step one frame. To stay under 2 MiB, a
long movie's close-up keeps evenly spaced frames, the first and last among
them, and says how many it shows. A record without a close-up shows the line
on the movie's projection.

For each line:

1. Compare the line and its band with the movie close-up; **Enlarge** shows
   it larger.
2. Accept or reject it: its chip, **Line A (proposed)**, holds **Accept** and
   **Reject** (`y`, `x`). Only you can accept a line: drawing on a proposed line
   stops with "Line A is proposed: Accept (y) or Reject (x)". A line made from
   your own mark opens accepted; **Lines** can still reject it. While a moved
   or new line is shown, neither the chip nor **Lines** offers Accept or
   Reject; Undo, or Esc on a new line, brings them back.
3. Set the growth direction under **Lines**, or leave it unknown.
4. With **Pick**, click a measured streak. The status line gives its rate and
   phase with **Accept** (`y`), **Reject** (`x`) or **Restore**, and **Redraw**
   (`r`). Redraw keeps the original faint until the new streak is added, then
   rejects it; Esc keeps it.
5. With **Streak**, drag from an earlier row to a later row. A card takes the
   phase and a note: **Add streak** (Enter) or **Discard** (Esc). A pause needs
   a note stating the displacement or rate criterion. **Exact ends** takes typed
   endpoints. A picked drawn streak offers **Edit** and **Delete**.
6. Choose **File › Marks file**: `<movie stem>.kymograph-<id>.review.json`,
   where `<id>` is the first eight hexadecimal characters of `kymograph_id`.
   **Streaks table** saves a preview CSV (`.streaks.csv`); **Picture**, a PNG.

**Undo** and Cmd+Z step back through every streak and line action; Shift+Cmd+Z
steps forward. Rejecting a line removes its drawn streaks; the page asks first,
on the page itself, since a host can block browser dialogs.

**Copy for chat** (`c`) copies one sentence and a block headed "For the
assistant" with the line as mark text; with a streak picked, they add its rate,
phase and ends. With **Line**, drag the line's points, or press **New line** and
click both ends; the copy then asks for a kymograph along the new path.
**Fiji › Copy for ImageJ** copies a macro that adds the line on screen, moved
or new, to Fiji's ROI Manager, at the sampling width and named by its letter;
it stops on an image of another size or with rectangular pixels. **Copy request: a line from Fiji** asks the assistant for a
kymograph along a line you saved in the ROI Manager: attach the `.roi` or
`RoiSet.zip`, and it goes to `mt_kymograph` as `roi_file`.

The interface blocks a growth or shrink row when its label conflicts with the
signed growth-axis slope. Python repeats the same check. An unknown growth
direction or unknown marker mode permits only `unclassified`.

Marker mode controls the available phase labels:

| Marker | Available labels |
|---|---|
| `lattice` | growth, pause, shrink, unclassified |
| `labelled_tip` | growth, pause, shrink, unclassified |
| `comet` | growth, unclassified |
| `unknown` | unclassified |

An EB comet supports visible growth segments. Its disappearance does not
identify shrinkage, rescue, or catastrophe.

## Apply the review

From Claude Science, use the typed connector tool:

```text
mt_apply_kymograph_review(
  record_path="/abs/path/tubulin.kymograph.json",
  review_path="/abs/path/tubulin.kymograph.review.json",
  output_path="/abs/path/tubulin.reviewed.kymograph.json",
  csv_path="/abs/path/tubulin.measurements.csv",
  html_output_path="/abs/path/tubulin.reviewed.kymograph.html"
)
```

It applies the digest and endpoint checks described below and refuses an
output path that is also an input.

Every rate the artifact shows before this step is a browser preview: a drawn
streak's rate is labelled **Preview**. Report a rate only after
`mt_apply_kymograph_review`, the Python call below, or the
`kymograph-apply-review` command has applied the review.

In a visible Python cell:

```python
import mtrack

source = mtrack.read_kymograph_document(
    "/abs/path/tubulin.kymograph.json"
)
reviewed = mtrack.apply_kymograph_review(
    source,
    "/abs/path/tubulin.kymograph.review.json",
)

mtrack.write_kymograph_document(
    reviewed,
    "/abs/path/tubulin.reviewed.kymograph.json",
)
mtrack.write_kymograph_measurements_csv(
    reviewed,
    "/abs/path/tubulin.measurements.csv",
)
mtrack.write_kymograph_html(
    reviewed,
    "/abs/path/tubulin.reviewed.kymograph.html",
)
```

Where the host blocks downloads, **File › Marks file** shows the text on the
page and copies it. Assign the pasted text to `copied_review_json` in a visible
cell and apply it without a file path:

```python
import json

review = json.loads(copied_review_json)
reviewed = mtrack.apply_kymograph_review(source, review)
```

Python verifies the record identity and hashes the decoded embedded projection
PNG and little-endian float32 intensity bytes. It compares the review's
`source_sha256` with the value stored in the record; that value may be null for
an in-memory source. It does not reopen and hash the movie. It also verifies the
review's projection and intensity digests, ROI IDs, endpoint positions, marker
rules, and direction-aware phase sign.

Applying a review recomputes frame, distance, duration, displacement, slope,
and rate from the recorded axes and assigns the reviewed record a new
`kymograph_id`. The source record keeps its original identity. Reopening the
reviewed HTML shows the Python-computed values; new browser edits remain
previews until they are applied again.
The authoritative CSV contains each endpoint's frame number within the loaded
movie and its interpolated frame number in the original movie.
CSV export prefixes reviewer text that begins with `=`, `+`, `-`, `@`, a tab,
or a carriage return with an apostrophe so spreadsheet programs treat it as
text. JSON retains the original text.

With a measurements CSV, the tool and the command also write every automatic
segment, passing or not, to `NAME.auto_segments.csv` in the same folder: one
row per segment with its review status, cut-off verdict and reason, endpoints,
slope, and rate. The two rate columns name the record's unit, for example
`rate_um_per_min` and `rate_se_um_per_min`. In Python, call
`mtrack.write_kymograph_auto_segments_csv(reviewed, path)`.

The equivalent command-line handoff is:

```bash
python -m mtrack kymograph-apply-review \
  /abs/path/tubulin.kymograph.json \
  /abs/path/tubulin.kymograph.review.json \
  --output /abs/path/tubulin.reviewed.kymograph.json \
  --csv /abs/path/tubulin.measurements.csv \
  --html-output /abs/path/tubulin.reviewed.kymograph.html
```

## Units and sign

Each axis retains its own calibration state.

| Spatial calibration | Temporal calibration | Distance | Time | Rate |
|---|---|---|---|---|
| known | known | µm | s | µm/min |
| known | unknown | µm | frame | µm/frame |
| unknown | known | px | s | px/min |
| unknown | unknown | px | frame | px/frame |

`rate` is signed along the ROI from its first vertex to its last.
`growth_axis_rate` applies the reviewed biological direction, so a growth
segment is positive and a shrink segment is negative. When direction is
unknown, `growth_axis_rate` is null.

The contrast, preset and invert controls under **Layers** affect display
only. They do not change sampled intensities, measurements, or identity.
Building the record with `invert=True` changes the encoded projection, its
digest, and the `kymograph_id`.

## Real-data example and derived-artifact policy

The committed
`examples/demo/eb3-kymograph/eb3-growth-review.kymograph.html` is built from
source frames 0–58 of the registered
`zenodo-4501412-eb3-timelapse` movie. Its one predefined line crosses visible
diagonal EB3-comet streaks and has calibrated distance and time axes. It is a
face-validity and review example, not a hand annotation or a benchmark target:
the record has no measurement and leaves biological direction unknown.
It is also deliberately **not a publishable rate example**: its ~10 s cadence
is five times slower than the 2 s upper edge of the documented +TIP tested
regime, and 0.267 µm/px exceeds the ~0.250 µm/px quantitative error threshold
in `docs/SCIENCE.md`. Calibration makes the unit conversion honest; it does
not undo temporal or spatial undersampling.
`examples/demo/eb3-kymograph/manifest.json` records the input digest, source
licence and attribution, modifications, fixed ROI, output hashes, and exact
rebuild command.

A kymograph JSON is not merely metadata. It carries the sampled float32
intensities, and the HTML also carries a source projection. Both are
pixel-derived artifacts governed by the input movie's terms:

- Commit or redistribute them only when
  `mtrack.datasets.may_redistribute(entry)` is true.
- For CC-BY input, keep attribution, a source link, the input digest, and a
  description of modifications beside every distributed artifact.
- For `policy`, `noncommercial`, or `unknown` registry tiers, write kymograph
  JSON/HTML only under gitignored `out/`; do not commit or redistribute them.
- A review JSON containing only decisions and coordinates does not grant new
  rights over the source pixels. Curated annotations inherit the source
  dataset's licence constraints, as described in `docs/DATA_WORKFLOW.md`.

Rebuild the real example without installing into the Claude Science
application environment:

```bash
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
  zenodo-4501412-eb3-timelapse
PYTHONPATH=python/src .venv/bin/python scripts/demo_eb3_kymograph.py
```

## Bounds and current scope

- A record contains one to eight ROIs and at most 12,000,000 float32 intensity
  cells in total.
- The connector's HTML artifact limit defaults to 24 MiB.
  `MTRACK_MAX_ARTIFACT_BYTES` accepts values from 1 MiB through 64 MiB. Python
  can write a larger artifact directly to disk within the record bounds.
- The page reviews lines and measured streaks and takes drawn ones. It does
  not trace streaks, infer transitions, or classify phases itself.
- Reviewed records contain segment labels and rates. They do not create
  catastrophe or rescue event records or frequency summaries. A later analysis
  must count reviewed transitions and state the event denominator, frame
  interval, and censoring rule.
- Ridge detection proposes line geometry. It does not follow a complete
  filament through crossings or dense bundles.
- A comet crossing a track's path at an angle can still be measured and
  pooled with the path's own streaks.
- A path can run into the dark margin at the edge of the demo neuron movies.
  The margin is not zero padding, so the padding check does not clip it; no
  streak is found there.
- Kymograph measurements assume that the ROI continues to follow the same
  filament. Bending, translocation, crossings, and multiple filaments within
  the sampling width can change the measured trace.

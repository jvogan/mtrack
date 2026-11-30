# Claude Science quick start

This guide installs mtrack in Claude Science and takes you to a growth rate
from your own movie. After setup you type short sentences and the assistant
picks the `mt_*` tools. Replace every example path and calibration value with
your own.

## What you need

- macOS, Node.js 22.12 or newer, and Python 3.10 or newer; `.czi`, `.lif`,
  `.oib` and `.oif` files need Python 3.12 or newer
- Claude Science
- This repository, cloned into a folder under your home folder
- Your movie as `.tif`, `.ome.tif`, `.stk`, `.npy` or a microscope file
  (`.lsm`, `.nd2`, `.czi`, `.lif`, `.oib`, `.oif`), and its pixel size and
  frame interval when the file does not record them

## Set up once

1. In a terminal, from the repository root:

   ```bash
   node scripts/setup_claude_science.mjs
   ```

   It ends with two prompts to paste in the app, under **NOT VERIFIED** and
   **REQUIRED IN APP**. Steps 3 and 5 paste them.

2. Decide where your movies live. The app reads only folders you grant. The
   checkout is granted in step 3, so the simplest place for a movie is the
   checkout's `data/` folder, which git ignores. To use another folder under
   your home folder, add it to `user_read_paths` under `[sandbox]` in
   `~/.claude-science/config.toml`, merging into the existing list:

   ```toml
   [sandbox]
   user_read_paths = ["/abs/path/to/mtrack", "/abs/path/to/lab-movies"]
   ```

3. In Claude Science, paste the prompt from **NOT VERIFIED**. It reads like
   this, with your checkout's path:

   ```text
   Call request_host_access on ~/path/to/mtrack with mode "rw", then list_host_grants.
   ```

   Approve the permission prompt. Ask the same for each extra folder from
   step 2.

   Later, Claude Science asks for approval the first time the assistant calls
   each mtrack tool in a project, and the run waits until you answer. Choose
   **Allow for this project** so that tool runs without asking again in this
   project.

4. Fully quit Claude Science with Cmd-Q and reopen it. One restart covers
   steps 2 and 3.

5. Install the skill: paste the prompt that setup printed under
   **REQUIRED IN APP**. The skill tells the assistant which `mt_*` tool to
   call. To confirm, ask: *Use the Customize skill to list my skills. Is
   microtubule-tracking among them?* It should be listed as personal.

   Paste the prompt again after you update the checkout. The assistant then
   shows the difference from the installed copy and waits for your approval.

## How you know it worked

Type:

```text
Run the synthetic demo.
```

The simulated movie's answer is known: the reply gives a growth rate that is
usable with caveats, about 5% below the known answer, and ends with a viewer
card. Open the card to play the movie and pick a track. The reply takes 75 to
90 s, not counting the first-time tool approvals.

Then, in the terminal:

```bash
node scripts/setup_claude_science.mjs --check
```

A working install prints:

```text
✓ PASS: Claude Science connected to mtrack-local in its current session.
```

## The first thing to ask

Name the movie by its absolute path, the marker, what you imaged, and any
calibration the file does not record:

```text
Track /absolute/path/movie.ome.tif as EB3 comets in mammalian cells, at 0.107 µm/px and 2 s/frame, and show it to me.
```

The reply opens with two lines: the growth rate and the comet disappearance
rate, each with a status. A rate holds when its status is usable, or usable
with caveats under its caveat. Leave an unknown calibration value out: mtrack then
reports pixels and frames, raises `no_calibration`, and withholds the
physical rate. Comet movies need seconds per frame, not tens of seconds. To
see what the file records first, ask:

```text
What pixel size and frame interval does /absolute/path/movie.ome.tif record?
```

Before you quote the rate, ask:

```text
Does the growth rate hold when the linking distance changes?
```

`mt_check` tracks the movie at 0.75, 1 and 1.5 times the linking distance and
reports how far the median moves. Its last line is a sentence for your
Methods.

To check mtrack against a known answer, fetch the control neuron movie and the
z-stack in a terminal (about 155 MB):

```bash
.venv/bin/python scripts/fetch_demo_movies.py \
  --movie DMSO_220412_cell0004_after.ome.tif \
  --movie hela_eb3_lattice_lightsheet.ome.tif
```

Without `--movie`, the script fetches all twelve neuron movies and the z-stack
(625 MB); sizes and times are in [the install guide](INSTALL.md#demo-movies).

Here and below, `.venv/bin/python` is the interpreter setup creates. If
setup's `✓ Python` line names another, run that one with
`PYTHONPATH=python/src` in front.

Then ask to track the EB3 comets in
`<checkout>/data/demo/neurons/DMSO_220412_cell0004_after.ome.tif`: expect
19.8 µm/min ±4%, usable. Ask which plane of
`<checkout>/data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif` is in focus:
by default mtrack tracks three of the 51 planes, and plane 29 has the most
comets of those, 94.2 per frame. Ask it to track all 51 and plane 23 leads,
with 102.9 comets per frame.

### Movie formats

mtrack reads `.tif`, `.ome.tif`, `.stk` and `.npy` with one grey-scale value
per pixel, and the microscope files `.lsm`, `.nd2`, `.czi`, `.lif`, `.oib` and
`.oif`. Setup installs their readers into the checkout's `.venv` (on Python
3.10 and 3.11, the `.nd2` reader only); for another Python it prints the
install command. Ask about one image of a file that holds several (a `.lif`
project, a multi-scene `.czi`): the first reply lists them.

A compressed video (`.mp4`, `.avi`, `.mov`) needs the `video` extra
([optional extras](INSTALL.md#optional-extras)). Install it into the
checkout's `.venv`, run setup again, and restart the app:

```bash
python3.12 -m venv .venv    # skip if .venv exists
.venv/bin/python -m pip install -e 'python[video]'
node scripts/setup_claude_science.mjs
```

### Channels and z-stacks

Channel and plane numbers count from 0. A z-stack is collapsed by maximum
projection unless you name a plane, `mean` or `middle`:

```text
Track channel 1, the second channel, of /absolute/path/movie.ome.tif as EB3 comets.
```

```text
Which plane of /absolute/path/stack.ome.tif has the most comets? Track the best ones.
```

`mt_track_planes` surveys every plane, ranks them by the comets found, tracks
three of the best, and shows them side by side. On one plane the comet
disappearance rate is withheld, because a comet that leaves the plane looks
like an ending. Say whether the stack is a time lapse (`TZYX`).

### Real-data demos

`Show me the real-data demos.` lists four real movies to inspect detections,
track overlays and curation on. Each demo withholds the growth rate and says
why. A movie fetched in a terminal stays in `data/`, where `mt_demo` finds it:

```bash
.venv/bin/python -m mtrack.datasets fetch zenodo-4501412-eb3-timelapse   # writes data/eb3_timelapse.tif
```

`mt_demo` saves its own downloads and results in
`/private/tmp/operon-sandbox/mtrack/demo`, which a restart of the computer
empties.

## What else to ask

Name the movie by its absolute path in the first sentence; later sentences can
say "this movie".

| Ask | What you get |
|---|---|
| *Is the threshold right for /absolute/path/movie.ome.tif?* | `mt_suggest`: spot size and a starting threshold |
| *Track the first 30 frames of /absolute/path/movie.ome.tif as EB3 comets, and show them to me.* | a quick preview to check detections and links on the overlay |
| *Track the whole movie with those settings and show it to me.* | the full run with the preview's settings |
| *Track frames 0 to 29 and frames 30 to 59 of /absolute/path/movie.ome.tif separately as EB3 comets with the same settings, then put both in one table, labelled before and after.* | before and after a drug in one movie |
| *Write the methods paragraph.* | `mt_methods`: a paragraph from the settings the result records |
| *Where do comets disappear in this movie? Compare the lower left with the rest.* | `mt_regions`: each region's comet disappearance rate and a picture of every ending |
| *Draw a kymograph line where most comets travel in /absolute/path/movie.tif and measure it.* | `mt_kymograph`: lines along comet traffic and a measurement of each streak |
| *Make a kymograph preview of the first 30 frames of /absolute/path/tubulin.ome.tif: lattice marker, five automatic lines, 0.107 µm/px and 2 s/frame. Show it to me.* | `mt_kymograph` for a lattice label on single filaments. Every automatic line arrives `proposed`: check each against the projection, since a line can cross to another filament. |
| *Put these 12 tracked movies on one review page, labelled cell 1 to cell 12, in the groups control and treated. Show it to me.* | `mt_review_gallery`: one page to mark each movie keep, needs fix or exclude |
| *Track /absolute/path/movie.ome.tif as EB3 comets, only in the rectangle [40, 60, 220, 300].* | a run on one region, given row first: `[y0, x0, y1, x1]`. Fiji shows `x, y`, so swap them. |
| *Group the tracks of this movie by the cells in /absolute/path/cells.tif.* | `mt_regions` with your own integer label image; mtrack runs no segmentation model |
| *Compare the two results of this movie.* | `mt_compare`: two detectors or settings side by side |

The comet disappearance rate counts comets that stop being tracked, per minute
of growth. It rises with catastrophe frequency and also counts comets that
leave the focal plane or dim, so do not report it as catastrophe frequency.

### Correct the tracks

Pick a track in the viewer: Join, Split and Reject appear in the status line,
`v` verifies and `a` adds a point ([curation](CURATION.md)). The numbers on the
page wait for the assistant: press **Copy request** in Results and paste it
into the chat; `mt_apply_curation` replays your edits on the result and writes
a new result beside it. A curation log names one result, so curate the full
run, not the preview. Claude can also write edits you describe, such as
*Reject tracks 3 and 7 and join track 4 to track 9*; you confirm each one in
the viewer. The tables (Track table, Points, Segments, Summary) are in the
viewer's **File** menu, each with **Save** and **Copy**.

### Point something out

In the viewer, choose **Point**, **Line** or **Area** in the tool strip and
draw on the image. A card opens beside the mark: type a note, press **Copy for
chat** (or `c`), and paste into the chat. An area's card gives its comets on
that frame (or the tracks touching it, for an area on all frames), its size,
and the median growth rate over the whole movie from tracks that stayed inside
it, the rate `mt_regions` gives. The pasted text starts `mtrack mark` and gives
the movie, the frame, the shape in pixels and the tracks the mark touches. The
assistant reads it with `mt_marks` and looks: a point gets a close-up of that
frame with the nearby tracks named and the nearest one's measurements beside
the movie's medians (`mt_look`), a line a kymograph, an area the comets and
rates inside it (`mt_regions`). On a line's card, **Kymograph** copies a
request for a kymograph along that line over every frame; the kymograph line
keeps the mark's name and opens accepted.

Use **Marks** to jump back to a mark's frame. Claude Science opens the viewer
in a panel that blocks downloads, so **Save marks…** shows the marks as text
to copy. To bring them back on the same movie, paste that text under
**Marks › Clipboard › Paste marks** and press **Load**. When a run withholds a
growth rate, open **Results → Why?** to see the QC evidence.

Selections you save in Fiji's ROI Manager come back the same way: **Fiji ›
Copy request: bring from Fiji**, attach the file, and the assistant returns a
viewer page that opens on a selection's frame with its card open, or
mark text to paste under **Marks › Clipboard › Paste marks**
([ImageJ and Fiji](INTEROP.md#from-the-viewer-page)). mtrack skips the tracks,
comets and other selections it exported itself.
A line saved in Fiji becomes a kymograph from the kymograph page's **Fiji**
menu ([kymograph review](KYMOGRAPH.md#review-the-artifact)).

## Compare conditions

Name the folder, what is labelled, the groups, and which movies come from
independent cultures, preparations or animals:

```text
Track the EB3 comets in every movie in /absolute/path/my-movies and compare
DMSO with taxol in one table and a plot. The independent cultures are c1, c2
and c3 in the file names, as in DMSO_c1_cell01.tif.
```

`mt_track_many` tracks every movie at one shared threshold and writes the
table and the plot. When no one threshold fits every movie, the reply says
"No shared threshold: detection differs between movies."; check for that line
before you compare the groups. Claude Science stops any tool call at 60 s, so
a longer batch replies with what is done and what is left, and the assistant
sends the same call again until every movie is in. One call takes up to 24
movies and 6,000 frames. Ask the assistant not to loop the tools from a
code cell: a cell returns no values and stops at 60 s.

Without culture names in the file names, the table treats each imaging date as
an experiment. Movies you already tracked go straight into a table:
*Compare the two groups in one table and plot them.* (`mt_stats_table`).

## Where results are saved

Claude Science lets mtrack read the granted folders but not write them, so
results go to `/private/tmp/operon-sandbox/mtrack`, one folder per run. The
first reply that saves there names the folder, and each reply lists its files
under **Files**. A restart of the computer empties that folder. Copy the runs
you want to keep into the checkout, where Claude can read them again:

```bash
mkdir -p ~/path/to/mtrack/out/kept
cp -R /private/tmp/operon-sandbox/mtrack/track-AbC123 ~/path/to/mtrack/out/kept/
```

Replace `track-AbC123` with the run folder the reply lists. To curate or check
a kept run, copy it back into a results folder that only you can open:

```bash
mkdir -m 700 -p /private/tmp/operon-sandbox/mtrack
cp -R ~/path/to/mtrack/out/kept/track-AbC123 /private/tmp/operon-sandbox/mtrack/
```

A Python cell cannot write a granted folder either. Write a file a step needs,
such as a label image, to `/tmp/operon-sandbox/`, or run that code in a
terminal. For a cell to import mtrack, run this first in each kernel session:

```python
import sys

CHECKOUT = "/absolute/path/to/your/mtrack/checkout"
sys.path.insert(0, f"{CHECKOUT}/python/src")
```

Keep the source movie, the result JSON, the viewer page, the CSV exports and
any curation log together, with the mtrack version.

## When it fails

- **Every `mt_*` call fails, while the connector shows as enabled.** The
  folder permission from step 3 is missing. Check Claude Science's log:

  ```bash
  grep -n -e mtrack-local -e run-mtrack-mcp.sh ~/.claude-science/logs/server-*.log ~/.claude-science/logs/spawn.log | tail -20
  ```

  `Operation not permitted` on a line that names `run-mtrack-mcp.sh` means the
  permission is missing. Repeat step 3, then fully quit and reopen Claude
  Science ([INSTALL.md](INSTALL.md) §2.4).
- **The growth rate is withheld.** The first line gives the reason and, when
  one exists, the setting to try. `no_calibration` means the file records no
  pixel size or frame interval: give both. `linking_too_permissive` means the
  detections are too crowded for the linker to tell neighbours apart. Compare
  a narrower and a wider linking distance; if the rate moves, report detection
  counts only, or image faster or with sparser labelling.
- **A demo cannot download its movie.** Run the command the reply gives in a
  terminal. It writes the movie to `data/`, where `mt_demo` reads it
  ([Real-data demos](#real-data-demos)).
- **"Directory could not be accessed".** The app refuses any folder under
  `/Volumes`. Keep the checkout and your movies under your home folder.
- **mtrack refuses an RGB TIFF.** An RGB TIFF holds display values, not the
  recorded intensities. Export the movie from the original acquisition.

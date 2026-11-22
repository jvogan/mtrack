![mtrack: microtubule tracking for AI agents](docs/images/mtrack-banner.png)

# mtrack

mtrack measures microtubule growth and dynamics in time-lapse movies. It
tracks growing microtubule ends from frame to frame, such as EB1 or EB3
comets, and reports the growth rate with a verdict on whether you can quote
it. Ask your AI agent in plain words or run one command, then check the tracks
on your movie in the page that comes with the result.

https://github.com/user-attachments/assets/8920fe2b-9b25-49db-add0-715359193487

*The demo, 2 min 28 s, in Claude Science: one neuron tracked, a comet checked,
growth rates in a box, along a line and inside a Fiji region, where comets
disappear, taxol against DMSO, a z-stack in 3D and the twelve-cell gallery.
[Full-resolution film](docs/media/mtrack-demo.mp4).*

```text
You:     Track the EB3 comets in DMSO cell 4 and show me the growth rate.
Claude:  The EB3 comets in DMSO cell 4 grow at 19.8 µm/min ±4%, and mtrack
         rates that number usable.
```

![Claude Science: the reply with the growth rate beside the tracks viewer on DMSO cell 4](docs/images/claude-science-viewer.png)

*mtrack in Claude Science: the reply, and the tracks drawn on the movie beside it.*

## What you can do

**Get a growth rate you can quote.** mtrack finds comets in each frame,
links them into tracks, splits each track into growth segments, the stretches
where the comet moves steadily forward, and reports their median speed with a
verdict: usable, usable with caveats, or withheld. Checks
for calibration, crowding, drift, zigzag tracks and linking set the verdict,
and a withheld rate prints the reason and the setting to try instead of a
number. The comet disappearance rate comes beside it: in DMSO cell 4, comets
disappear 7.2 times per minute of tracked growth.

![Movie, comets, tracks cut into growth segments, and the growth rate with its verdict](docs/images/how-it-works.svg)

**Check any track on the movie.** The viewer page plays the movie with the
tracks drawn on it, offline in your browser. Pick a track to see its growth
rate. Point at a comet, draw a box or a line, press **Copy for chat** and
paste it to your agent, which answers about that spot: *Inside box m1, comets
grow at 20.0 µm/min (104 segments).*

**Make a kymograph along a line you choose.** Draw a line in the viewer or
name a track, and mtrack measures each streak of the kymograph along it:
along track 276, 10 streaks with a median of 17.3 µm/min. Kymographs also
measure growth when fluorescent tubulin labels the whole microtubule.

![A kymograph along track 276: 10 streaks, median 17.3 µm/min](docs/images/kymograph-track-276.png)

**Compare regions of a cell.** Ask where comets disappear, and mtrack divides
the cell by distance from the cell body and gives each region its growth rate
and disappearance rate. In DMSO cell 4, comets disappear most often far from
the cell body, 1.3 times as often as in the rest of the cell. Regions can
also come from your own drawing or label image.

![The regions page for DMSO cell 4, with each region's rates](docs/images/regions-cell-body.png)

**Compare conditions.** Name a folder of movies and the groups. mtrack tracks
every movie at one shared threshold, counts each movie once, and writes a table
and a plot with a 95% confidence interval. For three DMSO and three taxol
neurons, growth is 3.5 µm/min slower with taxol (−16.9%), 95% CI −6.3 to −0.7.
The tables open in Prism or Excel.

![Growth speed per movie: 17% slower with taxol than with DMSO](docs/images/taxol-against-dmso.png)

**Choose the plane of a z-stack, and turn the stack in 3D.** Ask which plane
has the most comets: mtrack surveys every plane, ranks them, tracks three of
the best, or every plane when you ask, and shows them side by side. With all 51
planes of a lattice light-sheet stack of HeLa cells tracked, the reply was
*Most comets of 51 tracked: plane 23 (102.9 comets per frame).* From the plane
gallery, turn the whole stack in 3D.

![The plane gallery's 3D view of a lattice light-sheet z-stack, with the best plane outlined](docs/images/claude-science-zstack-3d.png)

*Stack: u-track 3D example data by P. Roudot, K. Dean and W. Legant, [Zenodo 6881276](https://zenodo.org/records/6881276), CC BY 4.0.*

**Open microscope files as they are.** `.nd2`, `.czi`, `.lif` and other
microscope files open directly, with the pixel size and frame interval read
from their metadata.

**Work in ImageJ and Fiji.** From the viewer's **Fiji** menu, your agent writes
a folder that opens in ImageJ or Fiji with the movie, the tracks and your
marks, plus a TrackMate file; a z-stack comes with a macro that turns it in 3D.
Selections you save in Fiji come back for your agent to measure: *Comets in the
region you drew in Fiji grow at 20.0 µm/min, from 128 growth segments.*

**Correct tracks in the viewer.** Join, split or reject tracks, then press
**Copy request** and paste it to your agent: mtrack replays your edits and
recomputes the numbers. Or describe an edit, such as *Reject tracks 3 and 7*,
and confirm it in the viewer.

**Paste a methods paragraph.** mtrack writes it from the settings the run
recorded: the detector and its threshold, the linking distance, the
calibration and where it came from, and how the growth rate was computed.
From DMSO cell 4: *The movie was calibrated at 0.147 µm/px and 1 s per frame
(file metadata).*

## Where it runs

![You ask; your agent calls mtrack's tools; you get numbers with a verdict and a viewer page](docs/images/ask-your-assistant.svg)

mtrack gives an agent its `mt_*` tools over MCP, the Model Context Protocol,
with a skill that describes them. The demo shows Claude Science. Claude Code,
Codex (the command line and the desktop app) and any other agent that speaks
MCP call the same tools and get the same numbers. mtrack runs on your own
computer, on the CPU with no GPU: it reads the movie there and returns numbers,
tables and file paths to your agent, with a picture for a kymograph, regions,
a comparison or a close look at a spot. Without an agent, the `mtrack` command
line and the Python package run the same pipeline:

```bash
mtrack track movie.tif -o movie.result.json --csv movie --html movie.html
```

```python
import mtrack
result = mtrack.track("movie.tif", pixel_size_um=0.107, frame_interval_s=2.0)
print(result.summary["growth_rate_um_min"]["median"])
```

## Install

You need macOS or Linux and Python 3.10 to 3.14; an agent also needs
Node.js 22.12 or newer. The commands use `python3.12`; any supported version
works in its place.

```bash
git clone https://github.com/jvogan/mtrack.git
cd mtrack
```

**Claude Science.** Keep the checkout under your home folder and run
`node scripts/setup_claude_science.mjs`. It builds and registers mtrack, then
prints two prompts to paste into the app: one grants the folder, one installs
the skill ([Claude Science quickstart](docs/CLAUDE_SCIENCE_QUICKSTART.md)).

**Claude Code, Codex and other agents.** Build once, then register mtrack:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e 'python[microscope]'
node viewer/build.mjs
npm --prefix connector ci
npm --prefix connector run build
```

- **Claude Code:** start it with the server entry in
  [MCP hosts](docs/MCP_HOSTS.md#claude-code), or install the
  [plugin](docs/INSTALL.md#20-build-and-install-the-claude-code-plugin).
- **Codex:** `node scripts/setup_codex.mjs --codex-home "$HOME/.codex"` prints
  the entry it would add to Codex's `config.toml`, and `--install` writes it.
  The command line, the desktop app and the IDE extension share that file
  ([Codex quickstart](docs/CODEX_QUICKSTART.md)).
- **Any other MCP agent:** add one JSON entry ([MCP hosts](docs/MCP_HOSTS.md)).

**Without an agent.** The first two lines of the build are the whole install;
`source .venv/bin/activate` then puts `mtrack` on your `PATH`.

## First run

Start with a simulated movie whose answer is known. Ask your agent *Run the
synthetic demo*, or in a terminal:

```bash
mtrack synth --preset easy -o synth-easy --html synth-easy.html
```

It simulates 60 frames of EB comets, tracks them, and prints the true median
growth rate, 15.01 µm/min, beside the measured 14.87 µm/min. To fetch the
neuron movie used below into `data/demo` (a 45 MB download, about a minute):

```bash
.venv/bin/python scripts/fetch_demo_movies.py \
  --movie DMSO_220412_cell0004_after.ome.tif
```

Without `--movie`, the script fetches all twelve neuron movies and the z-stack
shown here (625 MB).

Then ask your agent to track the EB3 comets in
`data/demo/neurons/DMSO_220412_cell0004_after.ome.tif`, giving the full path,
or run the line below: expect 19.8 µm/min ±4%, usable.

```bash
mtrack track data/demo/neurons/DMSO_220412_cell0004_after.ome.tif
```

## Your own movie

Give your agent the movie's full path, the marker, and the pixel size and
frame interval when the file does not record them:

```text
Track /path/to/movie.nd2 as EB3 comets in mammalian cells,
at 0.107 µm/px and 2 s/frame, and show it to me.
```

If either is missing, mtrack reports pixels and frames and withholds the rate
in µm/min rather than guess. Comet movies need frames seconds apart, not tens
of seconds.

**Input formats.** mtrack reads `.tif`, `.tiff`, `.ome.tif`, `.ome.tiff`,
`.stk`, `.lsm` and `.npy` directly, and the microscope files `.nd2`, `.czi`,
`.lif`, `.oib` and `.oif` with the readers the `[microscope]` install adds;
`.czi`, `.lif`, `.oib` and `.oif` need Python 3.12 or newer. A TIFF stack or
`.npy` file that does not record its axes needs `--axes TYX` for a time series.
Videos (`.mp4`, `.avi`, `.mov`, `.mkv`, `.m4v`, `.wmv`) open with the `video`
extra ([optional extras](docs/INSTALL.md#optional-extras)); their compression
changes intensities, so use them to look, not to measure.

## Accuracy

On the end-to-end check's simulated movie (60 frames of the `realistic_tirf`
preset, shown below), mtrack scores against the known tracks as follows. The
±4% beside a growth rate is the error measured on simulated comets moving 1.5
to 3 px per frame ([validation](docs/VALIDATION.md)). Results on published
movies are in [real-data results](docs/REAL_DATA_RESULTS.md).

| Check | Result |
|---|---|
| End-to-end (`scripts/e2e_smoke.py`) | **7 / 7 stages** |
| Detection recall / precision | **0.932 / 0.938** |
| Track purity | **0.938** |
| Localisation RMSE | **0.789 px = 84 nm** at 107 nm/px, **0.432 px = 46 nm** debiased |
| Growth rate recovered | **14.73 µm/min** against a realised true median of **14.87**, **0.9% low** (configured 15.00) |

![The viewer playing the simulated movie](examples/demo/synthetic-tour/tour-hero.gif)

## Guides

- Setup and troubleshooting: [Claude Science](docs/CLAUDE_SCIENCE_QUICKSTART.md),
  [Codex](docs/CODEX_QUICKSTART.md), [other MCP hosts](docs/MCP_HOSTS.md),
  [install](docs/INSTALL.md).
- Using mtrack: [assistant reference](docs/ASSISTANT_REFERENCE.md),
  [kymographs](docs/KYMOGRAPH.md), [curation](docs/CURATION.md),
  [cell regions](docs/AI_CELL_CONTEXT.md), [ImageJ, Fiji and other tools](docs/INTEROP.md),
  [data contracts](docs/CONTRACT.md).
- How it measures: [science](docs/SCIENCE.md), [validation](docs/VALIDATION.md).
- Working on mtrack: [contributing](CONTRIBUTING.md).

## Licence and data

The code is MIT ([`LICENSE`](LICENSE)). Movies are not in the repository: the
fetch scripts download them from their sources, and
[third-party data](THIRD_PARTY_DATA.md) records each source and licence. The
neuron movies are from Schelski and Bradke,
[Zenodo 7114108](https://zenodo.org/records/7114108), CC0.

## Cite

[`CITATION.cff`](CITATION.cff) asks you to cite the commit you used, the
`source_tree_sha256` recorded in the result, and the biological methods behind
your analysis. mtrack is not MTrack, the Fiji plugin by Kapoor et al. (Sci Rep 2019).

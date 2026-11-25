# Codex quick start

This guide connects mtrack's `mt_*` tools to Codex. The Codex CLI, desktop app
and IDE extension read the same `config.toml`, so one setup serves all three.
Started in this repository, Codex reads `AGENTS.md`, which tells it to call
the `mt_*` tools and to read `skills/microtubule-tracking/SKILL.md`.

## What you need

- macOS or Linux
- Python 3.10 or newer
- Node.js 22.12 or newer
- Codex, and the `config.toml` it reads: `~/.codex/config.toml` unless you set
  `CODEX_HOME`

## Build once

From the repository root:

```bash
python3.12 -m venv .venv    # or the python3.X of any Python 3.10 or newer
.venv/bin/python -m pip install -e 'python[microscope]'
node viewer/build.mjs
npm --prefix connector ci
npm --prefix connector run build
```

## Register mtrack with Codex

From the repository root, print the plan. It writes nothing:

```bash
ROOT="$(pwd -P)"
node scripts/setup_codex.mjs --config "$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python"
```

It prints the TOML block it would add, with `status:  missing (no write)` the
first time. Write the block:

```bash
node scripts/setup_codex.mjs --config "$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --install
```

It prints `status:  installed`. It adds or replaces only `[mcp_servers.mtrack]`
and its nested tables, and leaves every other setting as it was.

Two options apply to the plan, the install and the check alike: for a Codex
home other than `~/.codex`, pass `--codex-home DIR` in place of `--config`; to
keep results outside the checkout, add `--data-home /absolute/folder`.

## How you know it worked

Run the check from the repository root:

```bash
node scripts/setup_codex.mjs --config "$HOME/.codex/config.toml" --root "$ROOT" --python "$ROOT/.venv/bin/python" --check
```

The check prints `status:  current` and exits 0 when `config.toml` holds the
block the plan shows and the server it registers starts. Then list the servers
Codex knows:

```bash
codex mcp list
```

The list shows `mtrack` (put `CODEX_HOME=DIR` in front of it for another Codex
home).

Start Codex from the repository root and ask:

```text
Call mt_dataset_catalog.
```

The reply begins `18 of 18 datasets match; showing 1–8.` That reply proves
Codex started the server and reached its tools.

## The first thing to ask

Fetch the control neuron movie and the z-stack into `data/demo` (about
155 MB):

```bash
.venv/bin/python scripts/fetch_demo_movies.py \
  --movie DMSO_220412_cell0004_after.ome.tif \
  --movie hela_eb3_lattice_lightsheet.ome.tif
```

Without `--movie`, the script fetches all twelve neuron movies and the z-stack
(625 MB); sizes and times are in [the install guide](INSTALL.md#demo-movies).

Then ask Codex:

```text
Track the EB3 comets in data/demo/neurons/DMSO_220412_cell0004_after.ome.tif and tell me the growth rate.
```

Expect 19.8 µm/min ±4%, usable. For the z-stack:

```text
Which plane of data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif is in focus?
```

By default mtrack tracks three of the 51 planes; expect plane 29, with 94.2
comets per frame, the most of those three. Ask it to track all 51 and plane 23
leads, with 102.9 comets per frame.

For your own movie, give its absolute path, the marker and any calibration
the file does not record:

```text
Track the EB3 comets in /absolute/path/movie.tif at 0.107 µm per pixel and 2 s per frame, and tell me the growth rate.
```

## Where results are saved

Each run writes a folder under `out/mtrack-results/` in the checkout, or under
`results/` in the `--data-home` folder. Every reply lists its files. To see the
tracks, ask for the viewer: `mt_export_viewer` writes one self-contained
`.html` page and names it. Open it in a browser; it makes no network request.

## Point something out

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

Use **Marks** to jump back to a mark's frame. **Save marks…** keeps a JSON
file, and **Open marks…** restores it on the same movie. When a run withholds
a growth rate, open **Results → Why?** to see the QC evidence.

Selections you save in Fiji's ROI Manager come back the same way: **Fiji ›
Copy request: bring from Fiji**, attach the file, and the assistant returns a
viewer page that opens on a selection's frame with its card open, or
mark text to paste under **Marks › Clipboard › Paste marks**
([ImageJ and Fiji](INTEROP.md#from-the-viewer-page)). mtrack skips the tracks,
comets and other selections it exported itself.
A line saved in Fiji becomes a kymograph from the kymograph page's **Fiji**
menu ([kymograph review](KYMOGRAPH.md#review-the-artifact)).

## When it fails

- **Codex answers without calling an `mt_*` tool**, for example from its own
  Python or numpy code. Start Codex from the repository root so it reads
  `AGENTS.md`, and ask again with "Use the mt_* tools." Started elsewhere,
  Codex needs the skill pasted in, as
  [MCP_HOSTS.md](MCP_HOSTS.md#give-the-assistant-the-skill) describes.
- **`/mcp` shows mtrack failing to start.** The launcher prints
  `[mtrack] Missing or unsafe built file: …` when a build step was skipped.
  Run the commands under "Build once" again, then start a new session.
  `--check` starts the same command before Codex does and waits up to
  20 seconds, the `startup_timeout_sec` in the block, for its answer to the
  MCP `initialize` request. It exits with `the connector is not built: …` when
  a built file is missing, and with `the registered server …` and the
  launcher's last lines when the server stops or stays silent.
- **`--check` exits with `mtrack is not current in …`.** The install has not
  run, or ran with other paths. Run the plan, then `--install`, with the same
  `--root` and `--python`.

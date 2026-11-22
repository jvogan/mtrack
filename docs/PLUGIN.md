<!--
  scripts/build_plugin.py copies this file into the plugin ZIP as its README.md.
  The ZIP holds no repository README.md or docs/INSTALL.md, so link only to
  the docs/ files build_plugin.py stages.
-->

# mtrack Claude plugin

This plugin gives Claude Code mtrack's `mt_*` tools and its
`microtubule-tracking` skill. mtrack measures microtubule growth and dynamics
in time-lapse movies: it tracks EB1 and EB3 comets and labelled microtubule
tips and reports the growth rate with a status that says whether the number
can be used. The plugin holds the MCP
server, the offline viewers, the Python analysis source and the skill. It holds
no movies and no model weights.

## What you need

- Claude Code 2.1.325 or newer
- macOS or Linux with `/bin/bash`
- Node.js 22.12 or newer
- Python 3.10 or newer with the dependencies in `python/pyproject.toml`, for
  every tool that runs the analysis (`mt_track`, `mt_kymograph`, `mt_demo` and
  the rest). `mt_view`, `mt_summarize` and the viewer need no Python.

## Install

From the folder that holds the ZIP:

```bash
claude --plugin-dir mtrack-0.1.1.claude-plugin.zip
```

The plugin option `python_path` names the interpreter. Its default, `auto`,
picks a Python 3.10 or newer that imports mtrack and its dependencies,
starting with the active virtual or conda environment. An absolute path you
set is used as given, with no fallback.

## How you know it worked

Ask Claude:

```text
Call mt_dataset_catalog.
```

The reply begins `18 of 18 datasets match; showing 1–8.`

## The first thing to ask

```text
Run the synthetic demo.
```

The reply gives the growth rate of a simulated movie whose answer is known,
says whether it is usable, and names an HTML viewer page. For your own movie,
give its absolute path, the marker, and the calibration the file does not
record:

```text
Track the EB3 comets in /absolute/path/movie.tif at 0.107 µm per pixel and 2 s per frame, and tell me the growth rate.
```

The skill `/mtrack:microtubule-tracking` carries the workflow and the
reporting rules; invoke it when a request does not load it.

### What to supply

**Calibration.** A rate in µm/min needs micrometres per pixel and seconds per
frame. mtrack reads both from the movie when the file records them. When it
does not, mtrack raises `no_calibration` and reports px/frame. Supply a
missing value if you know it; never guess one. Pixel size is
`camera_pixel_um / (objective_mag × extra_mag)`.

**Sampling.** A plus end growing at 20 µm/min moves 3.3 µm between frames at
10 s/frame. At that step the linking gate, not the biology, sets the answer.
Comet movies need seconds per frame, not tens of seconds.

**The marker chooses the tool:**

| What is labelled | Tool | What it gives |
|---|---|---|
| EB1, EB3 or another +TIP comet | `mt_track` | growth rate, track durations and displacements, comet disappearance rate |
| a lattice label with resolvable single filaments | `mt_kymograph` | growth, pause and shrink segments that you label, and their rates |
| a lattice label with no resolvable single filament, such as a dense array or a bundle | `mtrack.filaments.detect_filaments` in Python | ridge count, orientation, masks |

`mt_kymograph` runs on a dense network too and returns lines that cross from
one filament to another. Every automatic line arrives as
`review_status: "proposed"`; check each one against the projection before you
measure it.

### Reading a result

Every tracking reply opens with two trust lines, one for the growth rate and
one for the event rates. A rate holds when its line says usable, or usable
with caveats under its caveat. A QC flag's message opens with one sentence that
says what the flag means for the numbers. The codes in
`result["qc"]["flags"]` are stable, and `docs/CONTRACT.md` ("Trust per
quantity") lists which flags withhold a rate. An EB-comet disappearance does
not distinguish catastrophe from tracking loss.

Paste a viewer mark, or attach selections saved in Fiji's ROI Manager, to
inspect a point, line or region. The `mt_marks` reply includes the exact
arguments to its inspection tool. When a marked line uses
the tracking result's calibration, keep `calibration_result_path` in the call
so the kymograph records where the values came from.

## Where results are saved

Results and demo movies go to the plugin's data folder, which upgrades keep.
Every reply lists the files it wrote. `mt_export_viewer` writes the tracking
viewer as one self-contained `.html` page and names it; open it in a browser.
The pages make no network request. `mt_kymograph` writes its own page beside
its record.

## When it fails

- **`automatic discovery found no Python 3.10+ interpreter that imports …`.**
  No interpreter on this machine has mtrack's dependencies. Create a Python
  3.10+ environment with the dependencies in `python/pyproject.toml` and set
  the plugin option `python_path` to its interpreter's absolute path.
- **The growth rate comes back in px/frame with `no_calibration`.** The file
  records no pixel size or frame interval. Give both in the request.
- **No viewer panel after `mt_view`.** A host may decline to mount the panel.
  Ask for `mt_export_viewer` and open the page it names; the numbers in the
  reply stand either way.

## References in this plugin

- `docs/CONTRACT.md`: data contracts and the trust rules
- `docs/SCIENCE.md`: definitions, units and biological limits
- `docs/KYMOGRAPH.md`: kymograph lines, review and measurement
- `docs/CURATION.md`: curation and replay
- `docs/VALIDATION.md`: accuracy on simulated movies
- `docs/ASSISTANT_REFERENCE.md`: every QC flag and what to do about it
- `LICENSE`, `NOTICE` and `THIRD_PARTY_DATA.md`: software and data terms
- `connector/dist/THIRD_PARTY_NOTICES.txt`: bundled JavaScript notices

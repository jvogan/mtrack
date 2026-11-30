# Install

mtrack has two parts. The Python core tracks a movie from a terminal or a
Python session. The connector gives an assistant the `mt_*` tools, the skill
and the viewer, in Claude Code, Claude Science or another MCP host.

| You want | Install |
|---|---|
| Growth rates, CSV files and the HTML results page from a terminal | §1 |
| mtrack in Claude Code as a plugin | §1 and §2.0 |
| mtrack in Claude Science | the one-command path below |
| mtrack in Codex or another MCP host | §1, then [MCP_HOSTS.md](MCP_HOSTS.md) or [CODEX_QUICKSTART.md](CODEX_QUICKSTART.md) |

What to ask once it is installed is in the README's
[Work with your agent](../README.md#work-with-your-agent) and in the [Claude Science quick start](CLAUDE_SCIENCE_QUICKSTART.md#the-first-thing-to-ask).

## Requirements

- macOS or Linux, with `/bin/bash`. Claude Science setup targets macOS.
  Windows is not currently supported.
- Python **3.10 or newer**, with `venv` and pip. Tested: 3.10 to 3.14 on
  Linux, 3.10 and 3.12 on macOS. Name the interpreter when you create the
  environment (`python3.12`), because a bare `python3` may be a newer release.
- Node.js **22.12 or newer**, to build the viewer and the connector.
- A browser for the HTML pages: Safari 15.4 or newer, Firefox 121 or newer,
  or a current Chromium-based browser. Curation with snapping is supported in
  Chromium.
- Claude Code **2.1.325 or newer** for the plugin ZIP.
- Network access to PyPI and the npm registry for the first install.
- For Claude Science, a fixed folder for the checkout under your home folder.
  The registration, the `config.toml` entry and the folder permission all
  record its path. If you move it, run `node scripts/setup_claude_science.mjs`
  again, grant the new folder and restart the app.

## Get the code

Clone the repository:

```bash
git clone https://github.com/jvogan/mtrack.git
cd mtrack
```

Run every command in this guide from the repository root. In a downloaded
archive, the root is the unpacked folder that holds `README.md` and `python/`.

## Claude Science: the one-command path

1. From the repository root, run:

   ```bash
   node scripts/setup_claude_science.mjs
   ```

   It prepares Python, builds the viewer and the connector, tests the
   connector offline, registers it as `mtrack-local`, and adds the checkout to
   `[sandbox] user_read_paths` in Claude Science's `config.toml`. It ends with
   two prompts to paste in the app: under **NOT VERIFIED**, the one that
   requests the folder permission; under **REQUIRED IN APP**, the one that
   installs the skill.

2. Follow steps 2 to 5 of "Set up once" in
   [CLAUDE_SCIENCE_QUICKSTART.md](CLAUDE_SCIENCE_QUICKSTART.md#set-up-once):
   choose where movies live, grant the checkout's folder, restart the app and
   install the skill.

3. After your first `mt_*` call in Claude Science, check the installation.
   This command writes nothing:

   ```bash
   node scripts/setup_claude_science.mjs --check
   ```

   A working install prints:

   ```text
   ✓ PASS: Claude Science connected to mtrack-local in its current session.
   ```

Setup builds `.venv` in the checkout when no usable interpreter exists, from
the first of `python3.12`, `python3.10`, `python3.11`, `python3.13`,
`python3.14` and `python3` on `PATH` that reports 3.10 or newer. Set
`MTRACK_BOOTSTRAP_PYTHON` to an absolute interpreter path to choose another.
A later run reuses `.venv`. When setup uses `.venv`, it installs the
microscope readers missing from it; for any other interpreter, including one
that `MTRACK_PYTHON` names, it prints the install command instead. Setup
never installs into Claude Science's own `mt-track` environment.

---

## 1. The Python core

### In a terminal

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e 'python[microscope]'
```

`python3.10` to `python3.14` work in place of `python3.12`. This is the whole
install for tracking, CSV files and the HTML results page. `[microscope]` adds
the readers for `.nd2`, `.czi`, `.lif`, `.oib` and `.oif`; on Python 3.10 and
3.11 it adds the `.nd2` reader only. Run
`source .venv/bin/activate` in each new terminal so that `mtrack` is on
`PATH`. A clone holds no movies; see [Demo movies](#demo-movies).

For the repository's test suite, install the development extra, which adds
pytest and trackpy:

```bash
python -m pip install -e 'python[dev]'
```

### Demo movies

`python scripts/fetch_demo_movies.py` fetches the neuron movies and the
z-stack the README's examples use (625 MB, checked against pinned checksums).
The twelve neuron movies alone (`--only neurons`) are 515 MB and take roughly
12 minutes to download; `--only zstack` fetches the z-stack alone.
`--movie NAME` fetches one movie, named as `--list` prints it:
`--movie DMSO_220412_cell0004_after.ome.tif`, the control neuron, is 45 MB and
takes about a minute.

### Inside Claude Science

Claude Science runs `python` cells in its own conda environments. Do not
install into its `mt-track` environment. A cell can import mtrack from the
source tree when that environment already has mtrack's dependencies (numpy,
scipy, pandas, scikit-image, tifffile, imageio, pillow and matplotlib):

```python
import sys
from pathlib import Path
MTRACK_ROOT = Path("/absolute/path/to/mtrack")
sys.path.insert(0, str(MTRACK_ROOT / "python" / "src"))
import mtrack
```

When one is missing, use the `mt_*` tools, which run the interpreter setup
registered.

### Optional extras

Without extras, mtrack reads TIFF, OME-TIFF, STK, `.npy` and `.lsm` stacks.
Four extras add more; the install above includes `microscope`. Without an
extra, the call that needs it raises an error that names the install command.

| Extra | What it adds | Install |
|---|---|---|
| `microscope` | Reading `.nd2` (with nd2 0.12), `.czi`, `.lif`, `.oib` and `.oif` (Python 3.12 or newer for all but `.nd2`) with BSD-3-Clause readers, imported only when such a file is opened. | `python -m pip install -e 'python[microscope]'` |
| `video` | Reading `.mp4`, `.avi`, `.mov`, `.mkv`, `.m4v` and `.wmv`. Compression discards the 16-bit intensities the detector works from, so convert the acquisition to TIFF when you can. | `python -m pip install -e 'python[video]'` |
| `trackpy` | `link(..., method="trackpy")`, an independent linker for cross-checks. Included in `[dev]`. | `python -m pip install -e 'python[trackpy]'` |
| `synthmt-validation` | Reading the Parquet fixture of the optional SynthMT filament benchmark. | `python -m pip install -e 'python[synthmt-validation]'` |

The `video` extra installs `imageio-ffmpeg`, whose wheel bundles an FFmpeg
program licensed GPL-2.0-or-later. mtrack runs it as a separate process and
does not link it.

The `microscope` extra installs nd2, czifile, liffile and oiffile, each
BSD-3-Clause, and the packages they need; mtrack does not bundle any of them.
imagecodecs, also BSD-3-Clause, decodes compressed `.czi` images and legacy
`.nd2` files: czifile brings it on Python 3.12 and newer, and the extra
installs it itself on 3.10 and 3.11. Its wheels bundle compression libraries
under permissive licences. Its Linux wheel also bundles libgomp, the GCC
OpenMP runtime, licensed GPL-3.0-or-later with the GCC Runtime Library
Exception, which permits its use from programs under other licences.

### Verify

```bash
python -c "import mtrack; print(mtrack.__file__, mtrack.__version__)"
```

It prints the path of `mtrack/__init__.py` and the version. `None` in place of
the path means Python found a folder named `mtrack` but not the package:
`pip install -e` did not run in this environment.

---

## 2. Claude Code plugin and Claude Science connector

### 2.0 Build and install the Claude Code plugin

The plugin carries the connector, the skill, the viewer and the Python source.
Build it from the repository root:

```bash
python -m pip install -r .github/python-release-tools.txt
npm --prefix .github/release-tools ci
npm --prefix connector ci
python scripts/build_plugin.py
```

The build writes the plugin folder, the ZIP and its checksum:

```text
dist/mtrack-plugin/
dist/mtrack-0.1.1.claude-plugin.zip
dist/mtrack-0.1.1.claude-plugin.zip.sha256
```

The first two commands install the pinned Python build tools and the Claude
Code plugin validator, both inside the repository, not globally. The build
validates the manifests, rebuilds the viewer and the connector, starts the
packaged server, calls a tool, and installs the plugin once in an isolated
Claude Code configuration.

Load the ZIP for one session:

```bash
claude --plugin-dir dist/mtrack-0.1.1.claude-plugin.zip
```

Or install it through its local marketplace:

```bash
claude plugin marketplace add "$(pwd)/dist/mtrack-plugin" --scope local
claude plugin install mtrack@mtrack-tools --scope local --config python_path=auto
```

After a newer build, run `claude plugin update mtrack@mtrack-tools --scope local`
and restart Claude Code. Results and demo movies live in the plugin's data
folder, which an update keeps.

`python_path=auto` picks a Python 3.10 or newer that imports mtrack's source
and every runtime dependency, starting with the active virtual or conda
environment. When it finds none, give an absolute path with
`/plugin configure mtrack@mtrack-tools`, or with
`--config python_path=/abs/path/python` at install. A path you set is used as
given, with no fallback. `mt_view` and `mt_summarize` need no Python.

To use mtrack in Claude Code from the checkout without building the plugin,
see [MCP_HOSTS.md](MCP_HOSTS.md#claude-code).

### 2.1 Build the viewer, then the connector

From the repository root:

```bash
node viewer/build.mjs
cd connector
npm ci
npm run build
```

`npm run build` writes `connector/dist/mtrack-mcp-server.mjs` and
`connector/dist/mtrack-mcp-app.html`.

The viewer build also regenerates a tracked Python file. In an unchanged
clone this command prints nothing and exits 0:

```bash
git -C .. diff --exit-code -- python/src/mtrack/_viewer_assets.py
```

A diff means the checkout's viewer source and its Python copy disagree; use a
clean checkout.

### 2.2 Check before registering

From `connector/`:

```bash
npm run doctor:unregistered
```

It starts the built server, calls the tools on bundled synthetic fixtures and
prints a table of **PASS**, **WARN**, **SKIP** and **FAIL** rows. It changes no
registration and downloads nothing. The registration stores `/bin/bash` and
`connector/scripts/run-mtrack-mcp.sh`, not a versioned `node` path; the
launcher finds Node 22.12 or newer itself. The doctor
actually spawns `/bin/bash` with the launcher, as the app will.

To test the real demo downloads too, which need the network:

```bash
npm run doctor:unregistered -- --live-demos
```

When a demo movie cannot be fetched, its rows are **SKIP** and this command
exits 3. To accept only those network gaps:

```bash
npm run doctor -- --skip-config --live-demos --allow-offline
```

**FAIL** means a connector defect. **WARN** means the connector ran but a
later piece is not ready. `npm run doctor -- --help` lists the flags.

### 2.3 Register with Claude Science

From `connector/`:

```bash
npm run install-local
```

It adds one server named `mtrack-local` to
`~/.claude-science/mcp/local-mcp.json` and adds the checkout's path to
`[sandbox] user_read_paths` in `~/.claude-science/config.toml`. Other
connectors and paths stay. It backs up both files first and prints the before
and after. A second run writes nothing. To preview without writing:

```bash
npm run install-local -- --dry-run
```

#### Two grants

Claude Science needs two grants before the connector can run:

1. the checkout in `[sandbox] user_read_paths`, which `install-local` writes;
2. a folder permission for the checkout, which only the app can grant
   (§2.4).

To write the first grant yourself, run `npm run install-local -- --no-sandbox`
and merge the path into the existing array in `config.toml`:

```toml
[sandbox]
user_read_paths = ["/abs/path/to/mtrack"]
```

Add every folder that holds your movies to the same array. Keep the checkout
and your movies under your home folder; a movie in the checkout's `data/`
folder needs no extra grant.

#### Where results go

Claude Science lets the connector read the granted folders but not write them.
mtrack therefore saves results in `/tmp/operon-sandbox/mtrack` (shown as
`/private/tmp/operon-sandbox/mtrack` on macOS), which the assistant can read,
and names that folder in the first reply that saves there. A restart of the
computer empties it. Copy the run folders you want to keep into the
checkout:

```bash
mkdir -p ~/path/to/mtrack/out/kept
cp -R /private/tmp/operon-sandbox/mtrack/track-AbC123 ~/path/to/mtrack/out/kept/
```

Replace `track-AbC123` with the run folder the reply lists under **Files**.
If `/tmp/operon-sandbox` cannot be used, mtrack uses `mtrack-results` in the
system temporary folder. With `MTRACK_DATA_HOME` or `MTRACK_OUTPUT_ROOTS` set
in the registration, mtrack never falls back: when that folder cannot be
written, every call that saves fails.

`mt_demo` keeps its demos in `out/mt-demo` in the checkout, which the app
does not let it write. A complete demo already in `out/mt-demo` is used as it
is, and a demo movie already in `out/mt-demo/data` or `data/` is read where it
is. A download and a new result go to `demo` in the same fallback folder
(`/private/tmp/operon-sandbox/mtrack/demo` on macOS), which a restart of the
computer empties. A movie fetched in a terminal stays in `data/`
([Real-data demos](CLAUDE_SCIENCE_QUICKSTART.md#real-data-demos)).
`MTRACK_DEMO_CACHE` names another demo folder, and `MTRACK_DATA_HOME` puts it
in its `demo` subfolder. With either, or with `MTRACK_OUTPUT_ROOTS`, set in the
registration, `mt_demo` never falls back: when its folder cannot be written,
the demo fails.

### 2.4 Grant the folder and restart Claude Science

In Claude Science, ask:

```text
Call request_host_access on ~/path/to/mtrack with mode "rw", then list_host_grants.
```

Setup prints this prompt with your checkout's path. Approve the permission
prompt; the grant then appears under **Customize → Permissions**.

**Fully quit Claude Science with Cmd-Q and reopen it.** The app reads its
connectors and permissions at startup; reloading a window or pressing
Reconnect is not enough.

Open **Customize → Connectors → mtrack-local**. It lists these tools:

```
mt_export_viewer   the viewer as one self-contained HTML page, written to a file the reply names
mt_view            ask a host that shows MCP Apps to mount the same viewer
mt_summarize       the same numbers as text, no imagery
mt_dataset_catalog search the packaged dataset registry without fetching data
mt_synth           simulate known truth, track it, and report recovery error
mt_track           run the pipeline (writes files)
mt_suggest         suggest threshold and scale on the selected movie frames
mt_check           check growth-rate sensitivity across linking distances and detection thresholds
mt_methods         write the methods recorded in a result and its curation
mt_kymograph       make a reviewer-driven sampled-intensity kymograph
mt_apply_kymograph_review
                    verify one exported review and recompute its measurements
mt_regions         group tracks by an external cell or compartment label image
mt_review_gallery  tile many tracked movies on one offline review page
mt_read_review_sheet
                   read the keep / needs fix / exclude sheet exported from that page
mt_marks           read viewer marks or Fiji selections and prepare their next calls
mt_look            close-ups of a spot or one track, beside the movie's medians
mt_stats_table     one statistics table for many tracked movies, with spreadsheet CSVs
mt_track_many      track and compare 2 to 24 movies in one call (writes files)
mt_track_planes    rank the planes of a z-stack and track the best ones (writes files)
mt_import_tracks   measure another tool's tracks (TrackMate, GEFF, CSV) and compare with mtrack
mt_compare         two results of one movie side by side: spots, tracks, growth rates, truth scores
mt_export          write a result's tracks for napari, TrackMate, GEFF or CTC
mt_columns         the field dictionary for your own analysis: result.json and the three CSVs
mt_curation_add_ops
                   append assistant-written curation operations to a new log
mt_curation_review list the tracks whose assistant decisions await a person
mt_curation_select preview which tracks a stated criterion matches
mt_apply_curation  replay a validated point-track curation log
mt_demo_menu       list the selected demos and their limitations
mt_demo            fetch/cache and open the dedicated demo fixture
mt_open_movie      the viewer binding for movie and result artifacts
mt_save_curation   save one validated viewer export beside its source bundle
mt_viewer_chunk    app-only transport for the viewer bundle
```

`mt_viewer_chunk` serves the viewer panel only, so the assistant's tool list
may leave it out.

#### Installed, enabled, and every tool still fails

The connector shows a checkmark, `npm run check-local` passes, and every
`mt_*` call fails: the folder permission is missing. `check-local` and the
doctor's `config.toml sandbox grant` row read only `config.toml`, so they pass
without it. Claude Science's log shows the cause:

```bash
grep -n -e mtrack-local -e run-mtrack-mcp.sh ~/.claude-science/logs/server-*.log ~/.claude-science/logs/spawn.log | tail -20
```

A working start logs:

```text
[MCP] server 'mtrack-local' connected via stdio (7.648s)
```

A missing permission logs, on every attempt, `Operation not permitted` on a
line that names `run-mtrack-mcp.sh`. Ask for the grant as above, then fully
quit and reopen Claude Science. `node scripts/setup_claude_science.mjs --check`
reads the same log and prints PASS or FAIL. With no such line and tools still
failing, read the error the tool returned: it names the path it could not
read.

### 2.5 Verify end to end

From `connector/`:

```bash
npm run check-local   # registration + config.toml read path; not the folder permission
npm run doctor        # full protocol session against the built server
```

Then, in Claude Science:

```text
Call mtrack-local's mt_summarize with result_path set to
<abs path>/connector/fixtures/minimal-result.v1.json, and report the growth
rate.
```

The reply opens with:

```text
Growth rate: 15.0 µm/min; this result predates the usability checks, so read its quality flags before quoting it.
```

A result you track yourself opens with two lines that say whether the growth
rate and the event rates are usable.

Then check the viewer:

```text
Call mtrack-local's mt_export_viewer with result_path set to
<abs path>/connector/fixtures/minimal-bundle.v1.json and title "mtrack install
check", and show it to me.
```

Expected: a card that opens a viewer with an 8-frame player, 3 tracks in the
table and comet overlays on the image. The fixture is synthetic.

`mt_export_viewer` writes the viewer as one self-contained HTML file, and the
assistant shows it as a card that opens in a side panel. The panel blocks
downloads, so **Save** in the **File** menu shows the text to copy;
paste it into the chat. In Claude Science, `mt_view` writes the same page to a
file and reports `delivery: "file"`.

---

## 3. The skill

`skills/microtubule-tracking/SKILL.md` tells the assistant which `mt_*` tool
to call and which numbers it may quote. Without it the assistant works around
the tools by hand and does not check that a rate is usable. Setup prints, under
**REQUIRED IN APP**, a prompt that publishes this file as a Claude Science
skill. Paste it after the restart, and again after you update the checkout.
To confirm, ask: *Use the Customize skill to list my skills. Is
microtubule-tracking among them?* Do not copy the file into a Claude Science
folder by hand. The Claude Code plugin carries the skill itself.

---

## 4. Run the tests

These commands start at the repository root after installing
`'python[dev]'` into `.venv` and completing §2.1; with another environment,
set `MTRACK_PYTHON` to its interpreter and use it in place of
`.venv/bin/python`:

```bash
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests -q -p no:warnings
PYTHONPATH=python/src .venv/bin/python scripts/e2e_smoke.py --snapshot "${TMPDIR:-/tmp}/e2e_scores.json"
export MTRACK_PYTHON="${MTRACK_PYTHON:-$PWD/.venv/bin/python}"   # the regression runner needs it
npm --prefix connector run test:regressions
npm --prefix connector run doctor:unregistered
```

The dataset tests skip licence-gated movies a clone does not hold.
`npm --prefix connector run doctor` also needs this checkout registered (§2.3).

The browser checks need Playwright's pinned Chromium (about 565 MB):

```bash
npm --prefix connector exec -- playwright install chromium
npm --prefix connector run smoke:app -- fixtures/float-bundle.v1.json
MTRACK_PYTHON="${MTRACK_PYTHON:-$PWD/.venv/bin/python}" \
  npm --prefix connector run smoke:python-compat
node viewer/integrity-check.mjs
node viewer/smoke.mjs
node viewer/seam.mjs connector/fixtures/minimal-bundle.v1.json connector/fixtures/float-bundle.v1.json
node viewer/save-seam.mjs examples/viewer-demo.html
node viewer/assistant-review-check.mjs out/e2e/e2e_viewer.html
node viewer/new-track-check.mjs --python "$PWD/.venv/bin/python" out/e2e/e2e_viewer.html
node viewer/pixel-centre-check.mjs --python "$PWD/.venv/bin/python"
node viewer/comet-key-check.mjs --python "$PWD/.venv/bin/python"
node viewer/gallery-smoke.mjs
node viewer/region-smoke.mjs examples/demo/region-context/region-context.html
```

The assistant-review and new-track checks read the viewer that
`scripts/e2e_smoke.py` wrote above. A missing browser fails these checks.
[RELEASE.md](RELEASE.md) lists every check that CI runs.

---

## 5. Uninstall

The Claude Code plugin:

```bash
claude plugin uninstall mtrack@mtrack-tools --scope local --keep-data
claude plugin marketplace remove mtrack-tools --scope local
```

`--keep-data` keeps the plugin's demo movies and results; omit it to delete
them.

The Claude Science connector:

```bash
cd connector
npm run remove-local
```

This removes the `mtrack-local` entry and the checkout's `user_read_paths`
entry, backs up both files first, and leaves other connectors and paths as
they were. It leaves the app's folder permission in place. Then quit and
reopen Claude Science. The timestamped backups stay in
`~/.claude-science/` until you delete them.

The rest:

```bash
pip uninstall mtrack
rm -rf connector/node_modules connector/dist viewer/dist
```

---

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `pip install` fails with `env: python: No such file or directory` | on Python 3.15, pip builds scikit-image from source, and that build runs a program named `python` | Activate the environment (`source .venv/bin/activate`), then run `pip install` again. |
| `could not create 'src/mtrack.egg-info': Permission denied` | the checkout is read-only; the install writes `python/src/mtrack.egg-info` into it | Copy `python/` somewhere writable and install from the copy: `cp -R python ~/mtrack-python`, then `python -m pip install -e "$HOME/mtrack-python[microscope]"`. Keep the copy: the installed `mtrack` reads its code from there. |
| Setup fails again after a failed install | a later run reuses the checkout's `.venv` | Move `.venv` aside, then run `node scripts/setup_claude_science.mjs` again. |
| `npm ci` warns `2 packages have install scripts not yet covered by allowScripts` | npm 11.20 lists `esbuild` and `fsevents` | None needed: the build passes without approving them. |
| `--check` prints `CHECK INCOMPLETE` and exits 2 | no `mt_*` call has run in Claude Science yet | Call an `mt_*` tool in the app, then run `--check` again. |
| `Directory could not be accessed` | the folder is under `/Volumes`, which Claude Science refuses | Keep the checkout and your movies under your home folder. |
| `mtrack-local` absent from Connectors | Claude Science was not fully restarted | Cmd-Q, reopen. Confirm with `npm run check-local`. |
| Connector enabled with a checkmark, but every tool call fails | the folder permission is missing; `check-local` cannot see it | Run the `grep` in §2.4. `Operation not permitted` on a line that names `run-mtrack-mcp.sh` means the permission is missing: request it with `request_host_access` as in §2.4, then Cmd-Q and reopen. The same words inside a tool reply mean the app refused a results folder (§2.3, "Where results go"). |
| No viewer card at the end of a reply | the assistant skipped the export | Ask: *Show it to me.* Or call `mt_export_viewer` on the same path. |
| `A required built connector file is missing` | `connector/dist/` is stale or was cleaned | `cd connector && npm run build`, then Reconnect. |
| `must be an absolute path` | a relative path was passed | Pass absolute paths. |
| `is N MiB, over the 256 MiB limit` | a result or viewer bundle is larger than the connector reads | Run `mt_track` again with `omit_detections: true` or a smaller `max_frames`, or write the page from Python with `mtrack.viewer.write_html`. To accept larger files, raise `MTRACK_MAX_INPUT_BYTES` (at most 512 MiB) in the registration's `env`. |
| `contains more than 25,000,000 JSON values` or `JSON contains more than 25,000,000 values` | a result holds more values than one document may | Write the result without its detections table (`omit_detections: true` in `mt_track`, `--no-detections` on the command line). Or raise `MTRACK_MAX_JSON_VALUES` in the registration's `env`, or in the shell that runs `python -m mtrack`. |
| `loading this movie needs N bytes … The decode budget is …` | the decoded movie exceeds this machine's memory, or `MTRACK_MAX_DECODE_BYTES` | Load fewer frames (`--max-frames`, `--frames`, `max_frames` in `mt_track`, `frame_range` in Python), or crop or bin the movie. On a machine with more memory, raise `MTRACK_MAX_DECODE_BYTES`. |
| `declares N bytes, more than the …-byte download ceiling` | a registry entry is larger than the 4 GiB download ceiling | Set `MTRACK_MAX_DOWNLOAD_BYTES` to at least that size where the fetch runs. |
| `does not match the registry entry … so mtrack left it as it is` | a file at the dataset's path fails verification: an interrupted download, or another file | Move the file away and fetch again, or run `python -m mtrack.datasets fetch --force <id>`. |
| `mt_track`: `No module named mtrack` | the interpreter cannot see the package | Check `MTRACK_PYTHON` and `MTRACK_PYTHONPATH` in `~/.claude-science/mcp/local-mcp.json`. |
| `mt_track`: `unrecognized arguments` | the connector and the `mtrack` command line disagree on a flag | `npm run doctor` compares the two and names the flag. |
| Viewer panel says "viewer bundle not built" | `viewer/dist/` was empty at build time | Build the viewer, then `cd connector && npm run build`, then Reconnect. |
| `config.toml defines … more than once` | the installer will not rewrite this `config.toml` | Run `npm run install-local -- --no-sandbox`, then edit `user_read_paths` by hand as in §2.3. |
| `npm run doctor` reports `mismatched: env.MTRACK_PYTHON` | the registration names another interpreter | Run `node scripts/setup_claude_science.mjs` again, then restart the app. |

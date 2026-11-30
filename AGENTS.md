# Agent guide

Working notes for an AI assistant, or a person, using or changing this
repository. The product is `mtrack`: a CPU-first, pip-installable tool that
measures microtubule growth and dynamics in time-lapse movies (EB1 and EB3
comets mark growing ends), with `mt_*` tools for an AI assistant (Claude
Science, Claude Code, Codex or another MCP host) and an offline interactive
viewer. Read sections 1 to 5 before the first edit; the rest is reference.

Every command below runs from the repository root with these set:

```bash
export PY=${MTRACK_PYTHON:-.venv/bin/python} PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
```

The repository's own `.venv` is the development interpreter (`CONTRIBUTING.md`
creates it). Claude Science ships its own `mt-track` conda env, and that one is
**owned by the running application**: do not `pip install` or `conda install`
into it. A `.venv` may borrow its interpreter while keeping development-only
packages in its own site-packages.

## 1. Map

| Path | What | Rebuilt or checked by |
|---|---|---|
| `python/src/mtrack/` | the analysis core: `cli.py` is the `mtrack` command, `io.py` writes the result JSON and CSVs, `qc.py` raises the flags, `types.py` holds the object model and column lists | `python/tests/` |
| `python/src/mtrack/_viewer_assets.py`, `_kymograph_assets.py` | **generated**, never edited by hand | `node viewer/build.mjs`, `node kymograph-viewer/build.mjs` |
| `viewer/src/` | the tracking viewer, no npm dependencies; `viewer/README.md` has its build, demo and browser checks | `node viewer/build.mjs --check` |
| `kymograph-viewer/` | the kymograph review page | `node kymograph-viewer/build.mjs --check` |
| `python/src/mtrack/_gallery.html`, `_gallery_3d.html`, `_region_viewer.html` | the page templates of `mtrack.gallery` (`_gallery_3d.html` is the 3D view a plane gallery adds) and `mtrack.region_viewer`; package source, so an edit stales the demos (trap 2) | regenerate the demos, then `node viewer/gallery-smoke.mjs --out DIR`, `node viewer/region-smoke.mjs examples/demo/region-context/region-context.html`, `node viewer/palette-check.mjs`, `node viewer/words-check.mjs` |
| `connector/` | Claude Science MCP server; `src/server.ts` refuses a saved CSV whose header differs from its own copy | `npm --prefix connector run build`, `test:regressions` |
| `examples/` | committed fixtures and **generated demos**, held to their generators byte for byte | trap 2 in section 5 |
| `scripts/release_files.py` | hand-kept release manifests, including every file in `python/tests` | `scripts/build_python_release.py` |
| `docs/CONTRACT.md` | the JSON schemas and CSV columns | none: keep it in step by hand |
| `docs/RELEASE.md` | the complete pre-release gate list | `scripts/check_release_doc.py` |
| `skills/`, `research/` | the skill that teaches an assistant to use mtrack; the literature and data surveys behind the methods | |
| `data/`, `out/` | git-ignored: local movies (`data/MANIFEST.md` gives source and calibration) and scratch output | |

## 2. Run mtrack for a user

Answer with mtrack's own tools and quote their replies; write no analysis of a
movie yourself. When your host lists the `mt_*` tools, read
`skills/microtubule-tracking/SKILL.md` and call them: `mt_track` for one
movie, `mt_track_many` for several, `mt_track_planes` for which plane of a
z-stack to measure. Without them, run the `mtrack` command line below, and
`mtrack planes STACK` for a z-stack.

A clone holds no movies; `data/` is git-ignored. Fetch the EB3 timelapse that
the commands below use with `$PY -m mtrack.datasets fetch zenodo-4501412-eb3-timelapse`
(33 MB, written to `data/eb3_timelapse.tif`). The README's neuron movies and
z-stack come from `$PY scripts/fetch_demo_movies.py` (625 MB, each file checked
against pinned checksums; `--only neurons` or `--only zstack` fetches one set,
`--movie NAME` one movie).

```bash
$PY -m mtrack track data/eb3_timelapse.tif -o out/eb3.result.json \
  --viewer-bundle out/eb3.viewer.json --csv out/eb3 --html out/eb3.html
```

That takes 20 to 40 s on the 127-frame EB3 movie. It prints the growth
rate with its status or the reason QC withholds it, the comet disappearance
rate, the marker, and a `Next:` line holding the command that adds
`--verbose`, which adds the calibration source, every QC flag in full and the
`verdict:` paragraph. `--html` writes the offline review page. The result JSON holds the rate in
`summary.growth_rate_um_min` (median, IQR, `n` growth segments,
`n_tracks_contributing`). `summary.median_path_speed_um_min` (alias
`median_speed_um_min`) and the CSV's `mean_path_speed_um_min` are path speeds, not
growth rates.

From Python, for example in a visible Claude Science cell,
`mtrack.track(path, keep_movie=True)` runs the same pipeline;
`result.summary` and `result.qc` are dicts, and `mtrack.io.write_result` and
`mtrack.viewer.write_html` write the result and the page.

Report a rate as the median with its IQR and `n`, the calibration source, and
each warning flag by code. On `eb3_timelapse.tif` the result JSON holds a
median of 4.61 µm/min (IQR 3.28 to 5.96, 4206 segments from 3842 tracks), and
`linking_too_permissive` fires, so the command line prints the growth rate as
not reported: at 10 s per frame the comets move about as far between frames as
they are apart, and `docs/REAL_DATA_RESULTS.md` explains why this movie cannot
give a trustworthy comet speed. If you quote the number, quote the withheld
status and that caveat with it. For an unfamiliar
movie, run `mtrack suggest MOVIE` first, then track 30 frames and look at the
detection overlay in the page.

Two results of one movie (two detectors, or mtrack against imported tracks):
`mtrack compare A.json B.json [--truth groundtruth.json]`. Quote its first
line; `compare.png` shows where they disagree. Agreement on a real movie is not
correctness: only `--truth` scores. The column meanings of every CSV mtrack
writes are in the `*_columns.txt` beside it.

**To set up mtrack inside Claude Science**, and only when the person asks for
it, run `node scripts/setup_claude_science.mjs`. It rewrites the app's
registration under `$HOME`. Then hand these steps to the person, because only
they can do them in the app:

1. Say where their movies must sit. The app reads only granted folders; the
   checkout's `data/` folder is covered. Another folder under their home folder
   goes in `[sandbox] user_read_paths` in `~/.claude-science/config.toml`. A
   movie on an external drive is refused ("Directory could not be accessed"),
   so they copy it.
2. Request the host-folder mount: in Claude Science, ask *Call
   request_host_access on ~/path/to/mtrack with mode "rw", then
   list_host_grants*, and approve the prompt. Repeat for each extra folder.
3. Fully quit Claude Science (Cmd-Q) and reopen it, once.
4. Install the skill: paste the skill-publication prompt that setup prints
   under `REQUIRED IN APP`. Copy it from the setup output for them; do not send
   it yourself. Without the skill the assistant works around the `mt_*` tools.

[`docs/INSTALL.md`](docs/INSTALL.md) §2.4 covers a missing mount.

## 3. Change recipes

Each change carries a test that fails before it and passes after it.

**Python only** (an option, a default, a message). Command-line options live in
`python/src/mtrack/cli.py`: the `track` parser, then the `track(...)` call in
`_main`. Put the test in an existing file where one fits (`test_cli.py` for the
command line). A **new** test file also needs its name in `PYTHON_TEST_FILES`
in `scripts/release_files.py`. Run the module's tests, then section 4. A
default that moves a published number also needs `docs/SCIENCE.md` and a
before-and-after score against `mtrack.synth`.

**A new result field, QC flag or CSV column.** One test,
`test_csv_headers_agree_across_components.py`, compares the CSV column lists
in Python, the viewer and the connector. Nothing finds the other sites for
you: a field or flag added in Python alone passes the Python suite,
`npm --prefix connector run build` and `test:regressions`. Find the sites by
searching for a sibling that already exists, and change every hit:

```bash
git grep -l path_speed_qc_status    # a tracks-CSV column made at export (about 17 files; counts drift)
git grep -l speed_sd_um_min         # a per-track statistic (about 30 files)
git grep -l many_short_tracks       # a QC flag (about 37 files)
```

For a tracks-CSV column those sites are `io.py` (`TRACKS_CSV_COLUMNS`) and
`types.py`; `docs/CONTRACT.md` (the `*_tracks.csv` list and the save-table
row); `viewer/src/table.js`, `exports.js` and `curate.js`, which write their
own copy of the table; `connector/src/server.ts` (`TRACKS_TABLE_HEADER`,
`CURATED_TRACKS_HEADER`); the literal headers in `connector/scripts/doctor.mjs`
and `regression-tests.mjs`; then the viewer build and the committed demos.

A per-track statistic, one computed in `link.track_statistics`, also needs
every site that lists `speed_sd_um_min`. A miss in the JSON writer's list or
in `qc.reportable_track_stats` passes every gate and ships a wrong column:

- five key lists in `io.py`: the JSON writer, the reader's `stat_fields`, the
  `read_result` table and two calibration masks. Without the writer entry, a
  fresh `mtrack track --csv` writes the column, and every reloaded result
  (`read_result`, curation, the viewer) writes it blank;
- `qc.reportable_track_stats`, if the statistic is a speed. It masks speeds
  that QC withholds, and no test covers a missing entry;
- `viewer/src/model.js` (`STAT_KEYS`, the calibration masks,
  `deriveMissingStats`) and `viewer/src/panels.js` for the detail panel;
- the track validator in `connector/src/document.ts`;
- `viewer/make_demo.py`, which has its own copy of the statistics maths;
- `viewer/curation-stats-check.mjs` (`KEYS`, `DERIVABLE`).

Append a new tracks-CSV column at the end of the list: `docs/CONTRACT.md`
promises that earlier columns keep their positions. The curated copies
(`CURATED_TRACKS_HEADER`, `CURATION_TRACKS_CSV_COLUMNS`) put `status` before
`path_speed_qc_status`, as `_with_status_before_last` in the header test
expects.

The header test reads the File menu's column descriptions (`EXPORT_COLUMNS` in
`exports.js`), the table's display columns (`COLUMNS` in `table.js`) and the
lists the two writers build their headers from (`TRACKS_TABLE_CSV_COLUMNS` in
`table.js`, `CURATION_TRACKS_CSV_COLUMNS` and `CURATION_POINTS_CSV_COLUMNS` in
`curate.js`). After a header change, add the outgoing header to
`PREVIOUS_TRACKS_TABLE_HEADERS` in `server.ts`: `isOutputArtifact` recognises
mtrack's CSVs by their first line, and without the entry `mt_track` with
`overwrite: true` refuses to replace a `PREFIX_tracks.csv` an older version
wrote.

**A `mtrack table` column** (`python/src/mtrack/table.py`, `mt_stats_table`).
This is the one recipe where Python alone fails late. The connector validates
the table with a strict schema, so a field it does not list makes every
`mt_stats_table` call fail, while the Python suite and
`npm --prefix connector run build` stay green. `test:regressions` fails with a
raw zod `unrecognized_keys: <field>` dump that names no file. Change all four:

- append the field to `_GROWTH_COLUMNS` in `table.py`, at the end.
  `_stored_stats` slices `_GROWTH_COLUMNS[1:6]` by position, so a new column
  after `n_segments` shifts the stored values (`test_table.py` catches it);
- add it to `TABLE_GROWTH_FIELDS` or `TABLE_EVENT_FIELDS` in
  `connector/src/contracts.ts`. The list also decides which trust status nulls
  the field;
- add it to the column list in `docs/CONTRACT.md` §10;
- run `$PY scripts/document_keys.py --write`, then regenerate the demos (trap 2
  and 8).

**Viewer or page** (`viewer/src/`, `kymograph-viewer/src/`). Rebuild, which
rewrites `python/src/mtrack/_viewer_assets.py` (or `_kymograph_assets.py`):

```bash
node viewer/build.mjs
node viewer/build.mjs --check       # red until rebuilt: "stale python/src/mtrack/_viewer_assets.py"
```

The rebuilt module is package source, so the committed demos go stale (trap
2). The browser checks in `viewer/README.md` use Playwright and read
`out/e2e/e2e_viewer.html`, which `scripts/e2e_smoke.py` writes. That list
leaves out `integrity-check`, `palette-check`, `precision-check` and
`fmtsig-twins-check`; `docs/RELEASE.md` §2 lists every browser gate.

The gates find controls by their visible text or accessible name. After
renaming a label or an `aria-label`, search every gate for the old text and
run all of the viewer gates, not only the one you expect to change:

```bash
git grep -n "Turn manual track curation" -- viewer kymograph-viewer connector scripts python/tests
```

A gate that looks a control up inside `if (found)` skips its checks and prints
PASS when the name no longer matches. Make a gate fail when it cannot find its
control.

**A connector tool input** (`connector/src/`). `assay` on `mt_track` is the
worked example.
The sites: the input's schema entry and description in `server.ts`, where the
tool is registered; the invocation type and the argument list in `python.ts`
(`buildTrackArgv` turns each field into a command-line flag, and the doctor
checks every flag against `mtrack track --help`); the check after the run
that the result records what the call asked for (`interpretationComplaint` in
`server.ts`); `contracts.ts` and `document.ts` if the reply should carry a new
field from the result, and `text.ts` for the sentence the person reads; a
group in `connector/scripts/regression-tests.mjs` that runs a stub interpreter
(the flag is sent, an unlisted value is refused before Python starts) and the
real one; `connector/README.md`, `docs/PLUGIN.md`, `docs/CONTRACT.md` and the
skill, which tells the assistant when to pass the input; and a line under the
unreleased version in `CHANGELOG.md`, as in the worked example. No check
compares a tool's schema with those documents, so update them by hand. A reply
is held to 60 words above its list of files: `connector/scripts/lib/reply-budget.mjs`
holds the limit, the counter and the exempt list, and `reply-words.mjs` fails a
longer reply. Put the rest in the summary file the reply lists. When
the allowed values copy a table in Python, add a test that reads the
TypeScript as text and compares the two (`test_connector_assays_match_qc.py`).
Then, in a fresh clone, install and build the pieces the connector bundles
first (it refuses with "no viewer bundle found" otherwise):

```bash
node viewer/build.mjs
npm --prefix connector ci
npm --prefix connector run build
MTRACK_PYTHON=$PWD/.venv/bin/python npm --prefix connector run test:regressions
```

**Docs only.** Run `$PY scripts/check_release_doc.py`,
`$PY scripts/check_structured_files.py`, `$PY scripts/check_release_metadata.py`,
`git diff --check`, and
`$PY -m pytest python/tests -q -p no:cacheprovider -k "doc or release or agents or contributing or readme"`.

## 4. Before you say "done"

```bash
$PY -m pip install -e 'python[dev]' -r .github/python-release-tools.txt   # once: test and build tools
node viewer/build.mjs && node kymograph-viewer/build.mjs   # once in a fresh clone (trap 4)
node viewer/build.mjs --check
$PY -m pytest python/tests/test_release_manifest_lists_every_test_file.py python/tests/test_viewer_demo.py -q -p no:cacheprovider
$PY scripts/build_python_release.py
$PY scripts/document_keys.py --check
$PY connector/fixtures/make-curated-unknown-count-fixture.py --check
git diff --check
```

`document_keys.py --check` also reports field names that `docs/CONTRACT.md`
gained since the last `--write`; `test_repeated_key_names.py` checks only the
committed documents. Without them, a refusal of a repeated key says "a key"
instead of naming it. The fixture records `source_tree_sha256`, so its check
fails after any edit under `python/src/mtrack/`, like the demos in trap 2. It
also records the Python, numpy and pandas versions that wrote it, so it fails on
other versions with no code edit. Regenerate the fixture there and read the
diff before you commit it.

Add the tests of every module you touched. Before a commit, run the whole
suite (about 6 minutes on one core; `-p no:cacheprovider` keeps
`.pytest_cache` out of the tree):

```bash
$PY -m pytest python/tests -q -p no:cacheprovider
```

When `connector/`, `docs/CONTRACT.md` or a CSV header changed, also run
`npm --prefix connector ci` (once), `npm --prefix connector run build`,
`npm --prefix connector run test:regressions` and
`npm --prefix connector run doctor:unregistered`. `docs/RELEASE.md` is the
full pre-release list; `CONTRIBUTING.md` "Before review" names the archive
gates.

## 5. Traps

Each item starts with what you will see.

1. **`scripts/build_python_release.py` prints `python release source differs
   from the reviewed input manifest: ... unexpected=['tests/test_new.py']`**,
   even when the suite passes. A new test file is missing from
   `PYTHON_TEST_FILES` in `scripts/release_files.py`. Add its name there.
   `test_release_manifest_lists_every_test_file.py` reports the same thing
   inside the suite.
2. **After any edit under `python/src/mtrack/`, five tests fail with
   `... was generated from another source or parameter profile; runtime
   provenance cannot excuse stale identity: source_tree_sha256: ...`** (in
   `test_gallery`, `test_region_context_demo`, `test_real_kymograph_demo`,
   `test_e2e_determinism`) **or `examples/viewer-demo.html embeds viewer bundle
   ... but the source builds ...`** (in `test_viewer_demo`).
   `source_tree_sha256` hashes every `.py` and `.json` file in the package, so
   the committed demos record the source that built them. Regenerate them in
   the same commit as the change:

   ```bash
   $PY viewer/make_demo.py
   $PY scripts/demo_review_gallery.py
   $PY scripts/demo_region_context.py
   $PY scripts/demo_eb3_kymograph.py       # needs data/eb3_timelapse.tif
   $PY scripts/demo_lattice_kymograph.py   # needs data/elife-51992-video1.mp4
   $PY connector/fixtures/make-curated-unknown-count-fixture.py
   ```

   The last command regenerates
   `connector/fixtures/curated-unknown-count.v1.json`, which records the same
   hash. No test checks that it is current, so only its `--check` (section 4)
   or the release workflow finds it stale.

   `test_the_tour_manifest_pin_is_verifiable` passes again only after
   `examples/demo/synthetic-tour/manifest.json` records the new source page,
   and no script writes that file. Run the commands in its `reproduce` and
   `animation.reproduce` fields; `viewer/record-demo.mjs` records into
   `out/demo/` and needs Playwright (`docs/RELEASE.md` §2). Copy the five
   listed stills from `out/demo/synthetic-tour/stills/`, then edit the
   manifest's pins: the source page's bytes and hash, its
   `source_tree_sha256`, and the bytes and hash of each still and of the GIF
   that changed, with the GIF's observed frames.
3. **`node viewer/build.mjs --check` prints `stale
   python/src/mtrack/_viewer_assets.py`.** The viewer source changed without a
   rebuild. Run `node viewer/build.mjs`.
4. **`--check` prints `missing kymograph-viewer/dist/mtrack-kymograph.js` on a
   fresh clone, or `stale viewer/dist/mtrack-viewer.js` after you reverted a
   viewer edit with `git checkout`.** Both checks also compare the `dist/`
   folder, which git ignores, so a clone lacks it and a checkout does not
   restore it. Run the build once (`node viewer/build.mjs`,
   `node kymograph-viewer/build.mjs`); after that `--check` reports real
   staleness, and `git status` shows whether the committed asset module
   changed.
5. **`git status` shows `examples/e2e_scores.json` modified after
   `scripts/e2e_smoke.py`**, even on unchanged source (the `platform` line
   changes). A run without `--out` or `--snapshot` refreshes that committed
   file on purpose (`docs/RELEASE.md` §1). For a check, run
   `$PY scripts/e2e_smoke.py --snapshot "$TMPDIR/e2e_scores.json"`, which
   leaves the tree clean, and undo an accidental refresh with
   `git checkout -- examples/e2e_scores.json`.
6. **The person's Claude Science connector changes after a setup, doctor or
   install run.** `scripts/setup_claude_science.mjs`, `npm --prefix connector
   run doctor` and `install-local` write the app's registration under `$HOME`.
   For testing, set `HOME` to a scratch folder; `doctor:unregistered` skips the
   app config and writes only npm logs there.
7. **`scripts/detector_evidence.py` fails its byte comparison on unchanged
   source.** Capping the numerical libraries' thread counts at 1 moves a few
   steerable rows in the sixth decimal. Run it with default thread counts
   (`docs/RELEASE.md` §1); capping them is fine for the pytest suite.
8. **`test_repeated_key_names.py` fails with `keys of committed documents a
   refusal could not name: [...]`.** A committed example now holds a field name
   that `python/src/mtrack/_data/document_keys.json` does not list, usually
   after you added a field and regenerated the demos. Run
   `$PY scripts/document_keys.py --write`. The list is package source, so the
   demos go stale again (trap 2): regenerate them once more. The second pass
   adds no key, so it ends there.
9. **`test_curation.py::test_a_log_written_by_the_viewer_replays_here` fails
   with `curation.source_result does not match the tracking result: result_id
   is ... in the log and ... for the result content`** after you added a
   result field. Every new field changes every `result_id`, and `VIEWER_LOG`
   in `python/tests/test_curation.py` pins one. Update
   `source_result.result_id` there to the id the message gives for the result
   content.

## Read before changing anything

- `docs/CONTRACT.md` — the JSON schemas and CSV columns. Change the contract in
  the same commit as the code. The components also repeat some of it as
  literal strings (CSV headers in the viewer and the connector), so search for
  them as section 3 shows.
- `python/src/mtrack/types.py` — the Python object model. Same rule.
- `docs/SCIENCE.md` — what the numbers mean, with citations. Defaults that
  affect a published quantity must be justified there.
- `docs/VALIDATION.md` — how we know it works.

## The rules that matter

**Ground truth or it didn't happen.** `mtrack.synth` generates movies with
known tracks, known growth rates, and known catastrophe times. Any change to
detection, linking, or segmentation is scored against it before and after. A
change that improves nothing measurable does not land. "It looks better" is not
a result.

**Physical units at every surface a human reads.** µm/min, not px/frame. When
calibration is unknown the result carries the `no_calibration` flag and the
viewer shows it — we do not launder pixels into science.

**State the limits in the output, not just the docs.** EB comets mark growth
only; a comet vanishing is catastrophe *or* a tracking failure, and the two are
not separable from comet data alone. Anything reporting a catastrophe frequency
carries the `segments_from_comets` flag.

**No hidden analysis.** The default run is one `mt_track` call that lists every
parameter and records them in the result. When the user asks to see or edit
the code, the same run is written as a Claude Science `python` cell. The
connector shows results; it is not a place to bury the science.

**The viewer never phones home.** Self-contained HTML, empty CSP allowlist, no
external fonts or scripts, no `innerHTML` from data, no `eval`. It has to
survive running sandboxed inside another application.

**Determinism.** Same input + same params + same seed = the same result
document, byte for byte, apart from `generated_at`.

## Licence hygiene

mtrack is MIT-licensed. MIT is GPL-compatible, so MIT code may be taken into a
GPL work. The copyleft exclusion below is a **project policy choice**, and the
reason is practical rather than legal: pulling GPL code into this distribution
would make the combined work GPL, and a CPU-first tool meant to drop into other
people's pipelines should not impose that on them. Keep the rule; do not cite
licence incompatibility as the reason for it. Do not add a dependency on MATLAB
or a Fiji runtime. Deep-learning backends, if any, go behind an optional extra
and must never be required for a default run.

Before using any model, check the licence of its code and the licence of its
checkpoint separately. Use gated weights only after accepting the gate's terms.
Running a model locally does not permit redistributing its weights or
committing its outputs.

### Copyleft: not vendored, not a dependency

`u-track`, `u-track3D`, `TrackMate`, `MTrack` (Kapoor), `kymotools` and
`deepd3` are GPL-3.0; plusTipTracker ships inside u-track under GPL-3.0. Do not
copy their code into mtrack or add them as dependencies. They may run as
separate programs that write reference CSVs for mtrack to read; do not import
them in-process (TrackMate through pyimagej, for example).

### Non-commercial or restricted: not a dependency, no output shipped

- **Cellpose models**: the code is BSD-3-Clause, but its README states that
  all Cellpose models are trained on data licensed **CC-BY-NC**.
- **`gurobipy`**: commercial, and a required dependency of `ultrack`, so
  installing ultrack installs Gurobi.
- **`pystackreg`**: its PyPI classifier is `Free To Use But Restricted`. Use
  `skimage.registration.phase_cross_correlation`.
- **SAM 3**: the SAM License is not OSI-approved and the weights are gated; it
  carries redistribute-under-same-terms, no-reverse-engineering and
  trade-control clauses. mtrack does not use SAM 3, does not depend on it, and
  ships no SAM 3 output.
- **`tinevez/msdanalyzer`**: no licence, so all rights are reserved. Do not
  port from it.
- **CoTracker / CoTracker3**: CC-BY-NC 4.0. TAP-Vid and LocoTrack are
  Apache-2.0.
- **Omnipose weights**: the code is MIT; the licence of the weights' training
  data is unresolved, so treat the weights as restricted.

### Licence checks

A 404 on a licence file means _unresolved_, never _absent_. Check filename
variants (`LICENSE`, `LICENSE.md`, `LICENSE.txt`, `COPYING`). When a repository
declares mixed terms, record the term that governs the part you would use.

### Permissive: may be dependencies

trackpy, laptrack, btrack, Trackastra, motile, ilpy, StarDist, micro-sam (MIT,
installs headless without napari/PyQt6), TARDIS **code** (MIT; the TIRF V2
checkpoint's terms are unresolved), SOAX, InstanSeg, napari, Viv,
vizarr, **geff**, **traccuracy**, scikit-image, pytrackmate, Spotiflow,
DeepTrack2/MAGIK, TAPIR/LocoTrack, MSP-tracker **code**
(`MariiaVision/msp_tracker`), **SAM 2.1** (Apache-2.0 for both code and
weights, ungated).

### Data licences

Test movies carry their own terms, independent of code. Anything CC-BY-NC-SA
(the JCB deposits) belongs in a **gitignored** fixture directory, never
committed. The MSP-tracker dataset (`10.17863/CAM.114338.2`) is CC-BY-4.0
and holds vesicle tracks, not EB comets. See `research/DATA.md`.

## Reporting

Report each command you ran and the summary line it printed.

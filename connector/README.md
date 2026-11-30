# mtrack connector for Claude Science

This directory contains the local MCP server and the MCP App used by the
point-tracking viewer in Claude Science.

```
connector/
  src/          the MCP server (TypeScript, ESM, bundled to one .mjs)
  app/          the MCP App page: a shell + the MCP bridge
  scripts/      build, install, doctor, launcher
  fixtures/     a hand-written mtrack.result.v1 and a real viewer bundle
  dist/         build output (gitignored): server .mjs + app .html
```

Install instructions live in [`../docs/INSTALL.md`](../docs/INSTALL.md). This
file describes the connector architecture and behavior.

## Quick start

Run these from the repository root, in this order:

```bash
node viewer/build.mjs            # once; the connector build needs viewer/dist/
cd connector
npm ci
npm run build                    # typecheck + bundle the server + build the app page
npm run doctor:unregistered      # speaks real MCP to the built server; prints a table
npm run install-local            # registers mtrack-local, merges the sandbox grant
```

Run `doctor:unregistered` before `install-local`. `npm run doctor` also
requires the registration and the sandbox grant, so it fails on a connector that
`install-local` has not yet registered.

Then **fully quit and reopen Claude Science** — a new connector and a new
sandbox grant are both read at startup. The connector also needs a host-folder
mount that only the app can grant; [`../docs/INSTALL.md`](../docs/INSTALL.md)
§2.4 shows how to request it. From the repository root,
`node scripts/setup_claude_science.mjs` runs the build, check and registration
steps and prints the steps that only the app can do.

## Tools

For multi-image files, a numeric `series` value is the zero-based mtrack
index. A string may be a file metadata name, `index:N`, `name:TEXT`, or a
Fiji or Bio-Formats title such as `file.czi #2`, `file.nd2 (series 2)` or
`Series 2`. The titles select mtrack index 1 and the replies give both
numbers. Omitting `series` on a single-movie call lists up to 40 choices.

| Tool | Writes? | What it is for |
|---|---|---|
| `mt_view` | **yes**, without MCP Apps | Takes a path to a `mtrack.result.v1` or `mtrack.viewer.v1` document, returns the growth line as text and the trust lines, summary and QC verdict in `structuredContent`, and requests the viewer app. A host that does not show MCP Apps (Claude Science) gets the page written to a new file instead, named in the reply. |
| `mt_export_viewer` | yes | The same viewer as **one self-contained HTML file**, written to disk and named in the reply. Does not need the host to mount anything. With `marks_path` (such as areas brought from Fiji) the page opens on the frame of the first mark that has a rate (otherwise the first mark), with that mark picked and its card open. Marks from an earlier run of the same movie are accepted when the movie checksums agree, and the page finds their tracks again; a marks file from another movie, or a mark outside the image or past the last frame, is refused before a page is written. |
| `mt_summarize` | no | The same numbers as bounded text, with no imagery and no UI. For when the model needs figures to reason about and imagery would only cost context. |
| `mt_dataset_catalog` | no | Searches the packaged dataset registry by text, tags, licence tier, or status. It reports recorded calibration, reference, access, and workflow-limit metadata without fetching or analysing data; catalog entries are not automatically demos. |
| `mt_demo_menu` | no | Offers `mt_synth` first (a simulated movie with a known answer), then lists the four real-data demos with their licence/calibration status, what each can show, and why its demo run withholds the growth rate. |
| `mt_demo` | cache only | Fetches a selected licence-gated demo when needed, verifies it, tracks it with the steerable detector, and keeps its result in the demo cache. In a source checkout that cache is `out/mt-demo`. When the checkout refuses writes, as under Claude Science, a complete demo found there is used as it is, a movie verified there is read in place, and a download or a new result goes to `demo` in the managed results folder (see managed outputs below). `MTRACK_DEMO_CACHE` or `MTRACK_DATA_HOME` names another cache folder. The registered demos were measured with steerable; `mt_track`'s default is DoG. `DEMO_DETECTOR` in `src/server.ts` holds the choice, and a cached pair recording another detector is recomputed. |
| `mt_synth` | **yes** | The zero-setup first run: simulates an EB-comet movie whose growth rates and catastrophe times are known exactly, tracks it, and reports truth against recovery with the standard error on each mean. No data, no download, no licence decision. Writes the `.tif` so the same movie can be handed straight to `mt_track` or `mt_kymograph`. `strip_calibration` additionally tracks the identical pixels uncalibrated, correctly calibrated, and with a doubled pixel size — the third returns twice the answer and raises exactly the same QC flags as the second. |
| `mt_suggest` | no | Suggests threshold and spot size on the same axes, Z, channel and source-frame window as tracking; returns the plausible range and noise floor. |
| `mt_check` | **yes** | Tracks the selected movie at 0.75, 1 and 1.5 times the linking distance (adding 0.9 and 1.1 when only the 1× run gives a rate), with per-run trust, growth-rate spread and the check's conclusion. Writes `check.json` beside `result_path` when one is given, else in a new managed folder; beside a result in a granted folder, Claude Science refuses the write. |
| `mt_methods` | no | Returns a methods paragraph from the recorded result and optional `curation_path`; names missing settings rather than guessing them. Pass the matching `mt_check` report as `linking_check` to include its conclusion. |
| `mt_track` | **yes** | `first_frame` and `last_frame` select inclusive, 0-based source frames; `max_frames` caps that window. `series` picks one image of a file that holds several (a `.lif` project, a multi-scene `.czi`, a multipoint `.nd2`). Runs the Python pipeline with explicit `comet` or `labelled_tip` biology. Omit `output_path` for a private managed run that automatically writes both the result and a movie-bearing viewer bundle; explicit paths retain the existing behavior. `viewerStatus` reports delivery separately from tracking success. `csv_prefix` writes the tracks, points and (with both calibration axes) segments tables, and the reply names each file written; growth rates are in the segments table. `detections_path` with `detector_name` links a CSV of detections from another tool instead of running mtrack's detector, and `roi` restricts the run to rectangles or polygons; the reply states both before any count, and the result's detections digest and shape count are checked against the call. `assay` (`--assay`) sets the growth-speed band `implausible_speed` checks, for example `in_cell_comet` for 8 to 30 µm/min; pass it only when the person has said what was imaged. The reply names the band, and a result whose `qc.assay` differs from the call is rejected. |
| `mt_kymograph` | **yes** | Samples movie intensity along one to eight manual lines, selected track axes, or automatic ridge proposals. Omit `output_path` for a private managed record. It writes a self-contained offline page beside the record, with a close-up of the movie that plays in step with the kymograph, ROI overlays, sampled intensity, axes, and segment controls, names it in the reply and returns a picture of the lines. A line made from a person's mark keeps the mark's name and opens accepted. |
| `mt_apply_kymograph_review` | **yes** | Verifies a browser-exported review against its source record, invokes Python to recompute endpoint rates, and writes a reviewed record plus optional authoritative CSV and reviewed HTML. The reply is a bounded receipt, not the intensity matrices. |
| `mt_regions` | **yes** | Joins an integer label image made outside mtrack (micro-SAM, InstanSeg, Cellpose, SAM 2.1, manual) to an existing result through `python -m mtrack.regions`, writes `mtrack.regions.v1`, and with `movie_path` returns the offline cell-context HTML. Runs no segmentation model; records model, checkpoint, input channel and review status (shown on the page under Details › Notes & help); `theme` sets the page theme; binds the record to both input files by SHA-256; `structuredContent.limits` holds four limits, and the text reply states the replicates limit, plus the TYX one for a label stack. |
| `mt_open_movie` | no | Declares the viewer binding: which viewer opens for a clicked result `.json` or movie artifact. Bound to every format the analysis core reads — `.tif`, `.tiff` (which is how `.ome.tif` / `.ome.tiff` match, since a host compares the trailing suffix), `.stk`, `.npy`, `.mp4`, `.avi`, `.mov`, `.mkv`, `.m4v`, `.wmv`, and the microscope files `.lsm`, `.nd2`, `.czi`, `.lif`, `.oib` and `.oif`. For a movie path, `series` picks the image to describe in a file that holds several, as in `mt_track`. |
| `mt_review_gallery` | **yes** | Tiles up to 200 movies (bundles, results with their movies, bare movies, z planes, channels) on one offline review page through `python -m mtrack.gallery`, written to a file the reply names (not attached). A click on a tile opens that movie large in the page, with **Open in tracks viewer** when the item gives `viewer_html`, or **Copy for chat**. Never tracks. `structuredContent.limits` holds three limits: previews are downsampled, z planes are not linked, review marks are notes. The page states the first and last; the text reply adds the z-plane limit only when an item sets `z_planes`. |
| `mt_stats_table` | **yes** | Combines 1 to 50 tracking results into one table through `python -m mtrack table`: Python's printed table (one movie per line, then the group table when `groups` is given), the `mtrack.table.v1` rows as `structuredContent`, and CSVs ready for a sheet or Prism: two, or four with `groups`. A withheld or unmeasured number is in no line and no file. The SD and the 95% CI exist only across movies, in the group table. |
| `mt_track_many` | **yes** | Tracks 2 to 24 movies (a list or a folder, at most 6,000 frames) with shared settings: `mt_suggest` on each, one `threshold_snr` inside every movie's plausible range (when the ranges do not overlap, each movie keeps its own suggestion; a given `threshold_snr` replaces both), `mt_track` on each through that tool's own handler, up to four movies at once, then `mt_stats_table` with groups and a plot. A failed movie is listed with its reason. Claude Science stops every tool call at 60 s, so a call waits until 55 s after it arrived (`MTRACK_BATCH_WAIT_MS` overrides) and returns what is done and what is left; the job keeps running, and the same call sent again collects it or, after a restart, resumes from `batch.json` without redoing finished movies. Without `output_dir`, a stored batch answers only when this same code tracked the same movie files with the same settings; otherwise the call tracks afresh in a new folder and leaves the old one as it was. A call that finds a finished batch in an `output_dir` says when its movies were tracked and whether by this code (the Python source digest and the connector bundle's), draws the table again when other code drew it, and `fresh: true` tracks every movie again. |
| `mt_import_tracks` | **yes** | Measures another tool's tracks (TrackMate XML, GEFF, or a `track_id, frame, y_px, x_px` CSV) on their movie: growth rate and status, how many of the comets mtrack's own detector finds the tracks cover, crowding judged on those comets, and a review page. `compare: true` (or `mtrack_result_path`) adds mtrack's rate, the difference and how many tracks match (ISBI 2012 pairing, 5 px). Runs as a job past the 45 s wait. |
| `mt_export` | **yes** | Writes a finished result's tracks as tracks-csv, napari, trackmate-csv, geff or ctc in source frames, never over an existing file, and says how to open them. The napari line opens the movie only from a path whose checksum matches the result's: one found beside the result, one this connector tracked, or `movie_path`. |
| `mt_read_review_sheet` | no | Reads the `mtrack.gallery.triage.v1` sheet a person exported from that page and returns its rows (mark, note, file name) in bounded form; the source hash and result id of each row are in `structuredContent`. |
| `mt_marks` | no | Reads pasted viewer marks, a marks file, or Fiji selections (`roi_file`): it skips the selections mtrack exported and says how many, and keeps a short plain Fiji name (otherwise `fiji1`, `fiji2`). The text gives each drawing, its quoted note and its inspection arguments or redraw advice. Give known result and movie paths to fill in missing paths. Line calls carry `calibration_result_path` when their calibration comes from a tracking result. |
| `mt_look` | yes | Crops a zero-based source frame around `x`, `y` and returns a PNG with nearby tracks. With `track_id` (`x`, `y` and `frame` optional), the PNG follows the track for up to six frames in one fixed window, including the requested frame. The reply gives the track's measurements beside the movie's medians. Pass the `result_id` supplied by `mt_marks` to check that the result still matches. The reply leads with a warning if the result lacks a source checksum. |
| `mt_compare` | **yes** | Two results of one movie side by side through `python -m mtrack compare` (another detector's spots, or imported tracks, against mtrack's run): spots both sides found or one found, tracks on the same comet, both growth rates, and with `mt_synth`'s `groundtruth.json` each side's precision, recall and F1. Leads with the line the command prints, returns its picture as an image, and `structuredContent` is `compare.json`. |
| `mt_columns` | no | Returns the field dictionary for custom analysis (result.json and the three CSVs: units, exclusions, gaps, censoring), the same text as the `mtrack://reading-result-files` resource, for an assistant given tools only. |
| `mt_curation_add_ops` | **yes** | Appends assistant-authored operations (explicit or by stated selection) to a new `mtrack.curation.v1` log through `python -m mtrack.curation add-ops`. `--author-kind assistant` is a literal; no input can claim a human author. Returns merge warnings and the tracks a person must confirm. |
| `mt_curation_review` | no | Lists who wrote a log's operations and which tracks still carry an assistant decision no person confirmed. |
| `mt_curation_select` | no | Previews which tracks a stated criterion matches through `python -m mtrack.curation select`: matched ids with the observed value, tracks not evaluated and why, and the `select` object to pass to `mt_curation_add_ops`. |
| `mt_apply_curation` | **yes** | Optional `viewer_bundle_path` rebuilds a movie-bearing curated bundle for `mt_export_viewer` using the recorded selection and corrections; unreadable or changed sources are refused.  Replays a validated curation log against its exact source result, recomputes statistics/dynamics, and writes a corrected result. Writes how many operations an assistant wrote and how many tracks await a person to `<output>.summary.txt` beside the result; the reply states them only when that file could not be written, and otherwise, while an assistant's decisions await a person, says to call the numbers assistant-curated. |
| `mt_save_curation` | **yes** | Called by the mounted viewer panel when a person presses Save for a table, the curation log or ground truth in the File menu, or Save marks… in the Marks tab; the model should not call it. Saves one closed, validated viewer export to the destination derived from the retained on-disk bundle; callers cannot supply an arbitrary path. |
| `mt_viewer_chunk` | no | App-visible only. Bulk transport for a viewer bundle. |

What an assistant is handed when it connects (`src/tool-list.ts`): server
instructions of at most 220 words (what mtrack does, which tool answers which
request, what "Still running" means, how to speak to the person) and a tool
list under 100 KB. Each tool lists the top level of its output schema only;
`checkReplies` validates every reply against the full schema in
`src/contracts.ts`, with the error the SDK itself raises.

Demo result paths and `params.demo.analysis_revision` carry the current
scientific pipeline revision (`v2-calibration-honesty`). A change to linking,
unit gating, or another quantity-affecting default bumps that revision, so
`mt_demo` marks older result/viewer pairs invalid and recomputes them instead of
quietly accepting stale cached science.

Resource: `ui://mtrack/viewer.html`, served with `RESOURCE_MIME_TYPE` and a CSP
whose `connect`, `resource`, `frame`, and `base-uri` allowlists are all **empty**.
The page is fully self-contained; `npm run build` fails if any external `src` or
`href` survives into it, because under that CSP such a reference is a silently
blocked request rather than an error anyone would notice.

The default flow, set by the skill, calls `mt_track` without an
`output_path`, so the result and viewer bundle go into the connector's own run
folder, which the reply names; then `mt_export_viewer` on the bundle. Explicit
paths, and `csv_prefix` for tables, are for a folder the person names. Claude
Science shares every granted folder read-only with the connector, so an explicit
path there is refused; a bare `csv_prefix` name writes beside the
result, in the run folder or at an explicit result path. Every parameter is visible in the call and recorded in the result. A
visible `python` cell runs the same pipeline when the person asks to see or edit
the code. A kymograph measures its own streaks; a person accepts, rejects or
redraws each on its page, and `mt_apply_kymograph_review` recomputes the rates.

`mt_synth` sits before all of that. It is the answer to "does this thing work?"
asked by someone who has not yet decided to hand over their data: one call, a few
seconds, and a growth rate measured against a truth that is on the same screen.
Read `agreement.withheldBecause` before quoting any rate from it — when that
array is non-empty the run produced no defensible number and every rate field is
null, which is the finding rather than a gap.

## Point-tracking viewer delivery paths

The tracking viewer can use the MCP App or a self-contained HTML export. The
HTML route remains available when Claude Science does not mount the MCP App.

| | `mt_view` → `ui://mtrack/viewer.html` | `mt_export_viewer` → HTML file |
|---|---|---|
| Needs the host to mount an MCP App | **yes** | no |
| Needs a follow-up tool call (`mt_viewer_chunk`) | yes | no |
| Data transport | bundle stays in the connector, pulled in chunks | whole bundle inlined in the page |
| Live vs. snapshot | live; `update()` on each new result | immutable snapshot; re-export to refresh |
| Size ceiling | 256 MiB input, chunked | 24 MiB of HTML in one file (`MTRACK_MAX_ARTIFACT_BYTES`) |
| **Rendering verified** | not yet — see below | **yes**, in a real browser |

Both are the *same viewer code*, driven two ways. The App page calls
`window.mtrackViewer.update(bundle)`; the artifact page inlines the bundle into
`<script type="application/json" id="mtrack-bundle">` and lets the viewer self-boot
— exactly the contract `mtrack.viewer.write_html` uses, so the Python and connector
routes produce the same artifact.

Neither result claims a visible frame. `mt_view` carries `visibleMountConfirmed: false`
and reports `delivery: "live-app-request"`, or writes the page to a file and reports
`delivery: "file"` when the host does not show MCP Apps (Claude Science);
`mt_export_viewer` writes the page to a file and reports `delivery: "file"`, and `mt_view`'s notes tell the caller to fall
back to `mt_export_viewer` if no panel appeared. A host message like *"viewer
unavailable — showing as text"* is a host fallback, not a parse error, and the
skill says so.

## Size discipline: why the bundle never travels in a tool result

A `mtrack.viewer.v1` bundle for a 300-frame movie is tens of megabytes of base64
JPEG. Putting that in a tool result would be a category error twice over: the
model cannot use pixels, and most hosts would either truncate the result or spend
the whole context window carrying it.

So the connector splits the two audiences:

```
                          ┌──────────────────────────────────────┐
  mt_view(result_path) ──▶│ read (≤256 MiB) → validate → project  │
                          └───────┬──────────────────────┬───────┘
                                  │                      │
             bounded structuredContent            full bundle, retained
             + text summary + QC flags            in-process, keyed by
             + a bundle HANDLE                    SHA-256 of its bytes
                                  │                      │
                                  ▼                      ▼
                          the model's context     mt_viewer_chunk(id, i)
                          (a few KB, always)      ──▶ the app, ≤1 MiB
                                                      base64 per call
```

- **`structuredContent` is a projection, not the document.** Scalars are copied,
  one level of nested objects is flattened (`growth_rate_um_min.mean`), and
  everything else — `points`, `detections`, `sheets` — is dropped. The allowlist
  is in `src/document.ts`; a schema change upstream cannot widen what a model
  sees.
- **The bundle stays in the connector**, in a small LRU keyed by the SHA-256 of
  its own serialized bytes. Content addressing makes re-viewing the same file
  free and lets two callers share one buffer. Defaults: 4 bundles, 192 MiB, a
  30-minute idle TTL. When identical bytes came from conflicting source files,
  save is refused and its diagnostic retains at most eight source-path samples.
- **The app pulls it with `mt_viewer_chunk`**, declared `visibility: ["app"]` so
  it is not offered to the model. Each chunk is base64 of a contiguous byte slice
  and decodes independently, so the app decodes per chunk and concatenates
  *bytes* — not base64 strings, which would break on padding. The handle carries
  the expected total length and SHA-256, and the bridge verifies both before
  handing anything to the viewer. The encoded character count is bound to the
  declared source bytes before `atob`, so an oversized hostile response is
  rejected without a second large decode allocation.

The base64 payload rides in `structuredContent.data` rather than a text block, so
that the human-readable content of the reply stays one short sentence. The
tradeoff is explicit: a host that ignored `visibility` and inlined
`structuredContent` would put imagery in context. `visibility: ["app"]` is the
mechanism the protocol provides for exactly this, and `npm run doctor` asserts
the tool still declares it.

Configurable, all validated at startup with a clear error on a bad value:

| Variable | Default | Meaning |
|---|---|---|
| `MTRACK_MAX_INPUT_BYTES` | 256 MiB | Largest JSON document read from disk, at most 512 MiB (the connector refuses to start above that; below 1 MiB it starts with a warning). Digits only, as Python requires. Python reads the same variable with the same default, and the connector passes it on. A 105 MB result (2,000 frames, 150 comets per frame) reads in about 7 s at 1.2 GB peak memory; a read needs about 9.5 bytes of heap per file byte, so above about 400 MiB also raise Node's heap (`NODE_OPTIONS=--max-old-space-size=...`) |
| `MTRACK_MAX_JSON_VALUES` | 25,000,000 | Most JSON values one document may hold. Digits only, as Python requires. Python reads the same variable with the same default, and the connector passes it on; above 1,000,000,000 the connector uses 1,000,000,000 itself, with a warning, and passes the value as set to Python |
| `MTRACK_MAX_CONTENT_BYTES` | 8 MiB | Largest inline `content` string accepted |
| `MTRACK_MAX_SAVE_BYTES` | 16 MiB | Largest UTF-8 viewer export accepted by `mt_save_curation` |
| `MTRACK_MAX_ARTIFACT_BYTES` | 24 MiB | Largest self-contained HTML page made by `mt_export_viewer`, `mt_kymograph`, `mt_regions`, or `mt_review_gallery` |
| `MTRACK_VIEWER_MAX_BYTES` | artifact limit − page template − 8 KiB | Set by the connector for Python, not read from the launch environment. A viewer bundle over it is written with a smaller movie (smaller frames, then lower JPEG quality; never fewer frames) so the `mt_export_viewer` page fits, and the reply says what the page shows. A movie that would need frames skipped is not reduced; its page is refused as before. A bundle under it is written as before |
| `MTRACK_CHUNK_BYTES` | 1 MiB | Source bytes per `mt_viewer_chunk` reply |
| `MTRACK_MAX_RETAINED_BYTES` | 192 MiB | Total retained bundle bytes |
| `MTRACK_TRACK_TIMEOUT_MS` | 600000 | Ceiling for `mt_track`, `mt_kymograph`, `mt_regions`, and the other Python-backed tools |
| `MTRACK_BATCH_WAIT_MS` | 45000; 55 s from arrival for `mt_track_many` | How long `mt_track`, `mt_track_many`, `mt_suggest`, `mt_check`, `mt_stats_table`, `mt_review_gallery`, `mt_apply_curation`, `mt_synth`, `mt_import_tracks` and `mt_export` wait before replying "still running"; the same call again collects the result. Keep it under the host's call limit (60 s in Claude Science) |
| `MTRACK_BATCH_WORKERS` | half the cores, at most 4 | How many movies `mt_track_many` suggests and tracks at once, 1 to 4. Each movie's result is the same either way |
| `MTRACK_MAX_DECODE_BYTES` | physical memory | The most bytes one movie load may use for its decoded pixels plus the float32 copy. Passed to Python, which validates it on each run rather than at startup. A Python run started while others run gets this budget divided by the number running; a run alone gets all of it. Runs already started keep their share, so the total can exceed the budget (1.5 times it for two runs, 1.83 times for three), and every Python child counts, including calls that decode no movie |
| `MTRACK_MAX_DOWNLOAD_BYTES` | 4 GiB | The most bytes one dataset download may bring, whatever the registry entry declares. Passed to Python, which validates it on each fetch |
| `MTRACK_PYTHON` | `auto` | Interpreter the analysis tools spawn; auto probes active envs, Claude Science, stable prefixes, then absolute `PATH` entries |
| `MTRACK_PYTHONPATH` | `<repo>/python/src` | So `import mtrack` works before pip install |
| `MTRACK_MCP_TRACE` | unset | `1` writes metadata-only trace lines to stderr |
| `MTRACK_OUTPUT_ROOTS` | unset | Optional output confinement: existing absolute folders separated by the platform path separator (`:` on macOS/Linux, `;` on Windows). Parents and roots are resolved canonically, including symlinked folders. Destinations outside these folders are refused. Set it in the connector's launch environment; tools cannot change it. |

`mt_track` holds a `detections_path` table to 1.6 GB, the ceiling
`python -m mtrack track` reads, rather than to `MTRACK_MAX_INPUT_BYTES`: five
million detections, the most mtrack links, take 116 MiB to 1.37 GB as CSV. Every
other caller-chosen JSON input, including review files, curation results and
each gallery bundle or result, is held to `MTRACK_MAX_INPUT_BYTES` before Python
starts. Detection tables, label stacks and written outputs are hashed in 1 MiB
blocks with other requests served in between, and hashing stops when the call
is cancelled or its time limit passes. JSON readers refuse a key repeated
inside one object, and their refusals never quote the file: a refusal names
the key only when it is a field name mtrack's own documents use (the list in
`python/src/mtrack/_data/document_keys.json`, which Python reads too), and
calls any other key "a key".

`timeout_s` is one deadline for the whole call, fixed when the tool starts, and
`MTRACK_TRACK_TIMEOUT_MS` caps it. In `mt_track` it covers hashing
`detections_path` and the run. In `mt_regions`, `mt_apply_kymograph_review` and
`mt_curation_add_ops` it covers the run and the hashes taken after it. The
other tools wait only on their run. One exception keeps a finished run from
being reported as failed: the hash that receipts an output Python has already
written gets at least 30 s, even past the deadline, so one of those three tools
can take up to `timeout_s` plus 30 s.

When `MTRACK_OUTPUT_ROOTS` is unset, destinations remain unrestricted by folder.
In either mode, an existing file is replaced only when its bounded content prefix
identifies the same mtrack JSON schema or CSV header, or an mtrack HTML page or
synthetic TIFF marker. `overwrite: true` does not permit replacing unrelated files.
An unmarked file needs a different output name. With confinement enabled, configure
`MTRACK_DATA_HOME` and `MTRACK_DEMO_CACHE` inside the allowed folders for managed
outputs and demos; private temporary tool files use the first configured folder.

## A handle a caller must act on goes in `content`, not only `structuredContent`

Inside Claude Science a tool here is reachable two ways: the normal tool call, and
`host.mcp("mtrack-local", "<tool>", {...})` from a `python` cell. The second one
returns **only the joined text content** of the result and discards
`structuredContent` entirely. (The adjacent `host.app` bridge does return it; the
asymmetry is the app's and we cannot change it.)

So a path, id, or next call that a caller has to act on has to appear in a text
block. `mt_demo` names both `outputPath` and `viewerBundlePath` and the
`mt_export_viewer` follow-up in its primary text, as `mt_track` and
`mt_open_movie` do; `mt_save_curation` names its saved path there. The doctor asserts it, by reading the
path back out of the demo's text and calling `mt_view` with it.

Keep payloads in content resources. `mt_viewer_chunk` keeps base64 out of text
and includes the identifiers needed to request those resources again.

`mt_export_viewer`, `mt_kymograph`, `mt_regions` and `mt_review_gallery` write
their pages to files and name them; no tool attaches HTML to its reply.

## The viewer seam

The viewer itself is built elsewhere in this repository. The connector inlines its
bundle and talks to it through exactly one global:

```js
window.mtrackViewer = {
  mount(rootEl, bundle),   // called once at load; bundle may be null
  update(bundle),          // called per tool result with an mtrack.viewer.v1
  setStatus?(text),        // optional
  destroy?(),              // optional, called on host teardown
};
```

`scripts/build-app.mjs` looks for `viewer/dist/mtrack-viewer.js` (then
`mtrack-viewer.iife.js`, then `viewer.js`; paired `MTRACK_VIEWER_BUNDLE` and
`MTRACK_VIEWER_CSS` values override the search) and inlines it as a classic
script. Setting only one override is refused rather than mixing reviewed local
output with half of an external build. Release and one-command setup builds
strip all three viewer diagnostic variables before launching these builders.

Production accepts only the first outcome:

- **present** — the bundle defines `window.mtrackViewer` and is inlined.
- **incompatible** — a bundle exists but does not define the global. It is
  deliberately **not** inlined, because a viewer that boots from an inline data
  element would render its own error into the mount point and mask this one. The
  page explains the missing seam instead.
- **missing** — no bundle found; the page says what to run.

An ordinary production build fails on `incompatible` or `missing`. Setting
`MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER=1` deliberately builds the explanatory
placeholder for diagnosis; it is never a release artifact. `npm run doctor`
reports which state is present.

The artifact template (`scripts/build-artifact-template.mjs` →
`dist/mtrack-viewer-artifact.html`) needs **only** the self-boot contract, which
the viewer already implements, so `mt_export_viewer` works even while the App seam
is missing. It checks the bundle references `#mtrack-bundle` and `#mtrack-root`
before inlining it, and carries a `<meta name="mtrack-artifact-build">` with the
SHA-256 of the template's canonical placeholder form. Before every export the
runtime restores that placeholder, recomputes the digest, and refuses a body or
meta value that no longer matches.

### One deliberate relaxation of the contract

`docs/CONTRACT.md` §2 requires `movie` in a `mtrack.viewer.v1` document. When
`mt_view` is given a `mtrack.result.v1` — the JSON scientific record, which
carries no imagery — the connector wraps it as
`{schema: "mtrack.viewer.v1", result, movie: null}` and the viewer renders tracks,
plots, and tables over an empty image layer. That is the common case, because the
result document is what gets version-controlled and attached to a paper. The tool
result says so in its `notes`, and points at
`mtrack.viewer.write_bundle(res, path)` for the version with frames.

## Guardrails

- **No shell, ever.** `mt_track`, `mt_kymograph`, and
  `mt_apply_kymograph_review` spawn a pre-verified absolute
  interpreter path with an argument array (`shell: false`). Every flag either
  tool can emit is a literal in its argument builder; a caller supplies values,
  never argument names, and never the
  executable. Adding a parameter is a code change a reviewer sees. `--` ends
  option parsing before the movie path, and the path must already be absolute, so
  it cannot be read as a flag. The child runs through an isolated `-c`
  bootstrap (cwd off `sys.path`, explicit normalized source roots) and a
  constructed environment, not an inherited one. Credential environment
  variables do not cross that boundary: `HOME` is an isolated writable
  directory whose leaf is opened without following symlinks and secured mode
  0700 before each spawn, and only `MTRACK_DATA_HOME`, `MTRACK_DATA_DIR`, and
  `MTRACK_DEMO_CACHE` are forwarded as data paths. The import path depends only
  on `MTRACK_PYTHONPATH`.
- **Auto means verified discovery.** An unset `MTRACK_PYTHON` or the literal
  `auto` checks a deterministic candidate order and accepts only Python 3.10+
  that imports every unconditional runtime dependency from
  `python/pyproject.toml` (including `PIL` for the `pillow` distribution), plus
  mtrack from the configured source tree. The distribution-to-import mapping is
  explicit; an added dependency without a mapping makes discovery fail closed
  instead of silently accepting an incomplete environment. Each argument-array
  probe has bounded time and output and receives the same isolated, allowlisted
  environment as an analysis child. MCP-request probes are asynchronous and
  cancellation terminates their process group, so a slow candidate cannot freeze
  unrelated connector tools. An explicit absolute path is authoritative and
  never falls back.
- **`mt_track`'s parameters are the CLI's parameters.** Each optional argument
  maps 1:1 to a flag of `python -m mtrack track`, and each one corresponds to
  something a QC flag actually tells you to change (`threshold_snr`,
  `max_distance_px`, `max_speed_um_min`, `correct_drift`, …). No invented
  vocabulary: a parameter the CLI does not have would fail at call time instead
  of at review time. The doctor reads `--help` and names any drift.
  An omitted detector resolves to `dog` for both `comet` and `labelled_tip`;
  the connector always passes `--method` explicitly, so the run does not
  depend on the CLI's own default. `steerable` remains an explicit choice for
  tip position or comet orientation. Labelled-tip dynamics default to
  `orientation_source="unresolved"` and are withheld until a reviewed
  `growth_direction_yx` is supplied (or `first_phase` is explicitly accepted).
  The resolved choices are returned as `measurementContract`.
- **Managed outputs are private and explicit in the receipt.** When an output
  path is omitted, the connector creates a mode-0700 unique directory under
  `MTRACK_DATA_HOME/results` (or `out/mtrack-results` in a source checkout).
  When that checkout folder cannot be written and neither `MTRACK_DATA_HOME`
  nor `MTRACK_OUTPUT_ROOTS` is set, it uses `/tmp/operon-sandbox/mtrack`, else
  `mtrack-results` in the system temporary folder (`docs/MCP_HOSTS.md`). A
  restart of the computer empties `/tmp/operon-sandbox`; `docs/INSTALL.md` §2.3
  shows how to copy a run out.
  Explicit destinations canonicalise parent folders and refuse leaf symbolic links and pre-existing hard links,
  including every fixed file written by `mt_synth`, before Python can truncate
  another name for the same inode. Input and output freshness uses device,
  inode, size, and nanosecond mtime/ctime rather than a millisecond timestamp.
- **Kymograph bytes are verified before display.** The connector checks the
  record schema, calibration provenance, ROI bounds, frame indices, matrix
  shapes, decoded byte counts, and SHA-256 digests of every float32 intensity
  matrix and the projection PNG. Those base64 payloads never enter
  `structuredContent`; the model receives scalar provenance and artifact
  identity only.
- **No `eval`, no `innerHTML` from data.** Every dynamic string in the app goes
  through `textContent`.
- **No generic bridge.** There is no filesystem, DOM, or exec tool. A path arrives
  as an explicit argument or the tool fails; nothing scans the user's disk.
- **Absolute paths only.** The connector is sandboxed and its working directory is
  not something a caller can reason about, so a relative path would be a guess
  dressed up as an argument.
- **Bounded everything.** Input bytes, inline content bytes, JSON node count and
  depth, retained bundle bytes, child stdout/stderr, flag count, summary entries,
  text length. Every limit is in `src/limits.ts`.
- **Delivery status.** `mt_view` reports `delivery: "live-app-request"` and
  `visibleMountConfirmed: false` where the host shows MCP Apps, and
  `delivery: "file"` where it does not (Claude Science) — a successful app request means the document parsed and
  the app was requested, not that a frame became visible. `mt_track` is annotated
  `readOnlyHint: false, idempotentHint: false` because it writes files, refuses to
  overwrite without `overwrite: true`, and reports a zero exit with a missing
  output file as a failure.
- **Scientific safeguards.** Every reply that reports a tracking result leads with the
  result's two trust lines (`qc.trust`), after at most a one-line receipt, and prints a growth or event rate only when
  its line says usable or usable with caveats; a withheld rate is left out of the
  structured content too. The connector decides nothing about trust itself. The short
  QC label follows the growth-rate status (pass, warn, fail); for a result written
  before `qc.trust` it is derived from the flag levels, and the reply says the file
  predates the trust status. Flags are reproduced verbatim while both rates are usable.
  When either rate is withheld or not measured, each flag is its opening sentence, as
  the command line prints it, because a full message can state the withheld number
  (`implausible_speed` states the growth-rate median it judged); one sentence says the
  full messages are in the result file. A catastrophe frequency never appears without
  its caveat, and an assumed calibration never appears without saying the numbers
  are placeholders. See `src/text.ts`.
- **Metadata-only diagnostics.** Trace lines carry tool names, durations, and byte
  counts. `npm run doctor` asserts against real stderr that no path or filename
  appears in them.

## Installer behaviour

`scripts/install-local.mjs` touches two files that belong to the user and are
shared with other projects:

- `~/.claude-science/mcp/local-mcp.json` — adds one server named `mtrack-local`.
  Every other entry is preserved byte for byte.
- `~/.claude-science/config.toml` — merges this checkout into
  `[sandbox] user_read_paths`.

A path under `~/.claude-science` is written only inside `~/.claude-science`
(`--config` and `--toml` paths elsewhere are written where they name). A
symbolic link at `~/.claude-science` itself is followed, so the folder can live
on another volume; a link below it that resolves outside it is refused before
either file changes, and the check is repeated before the backup, the temporary
file and the rename.

Both are backed up (mode 0600, timestamped sibling) before any change, written to
a temporary file, and `rename`d into place; the file's device, inode, size, and
nanosecond mtime/ctime are re-checked immediately before the rename so a
same-size concurrent editor is detected rather than clobbered. `--check`, `--remove`, `--dry-run`, and
`--no-sandbox` all work, and installing twice writes nothing the second time.
Each shared configuration file is capped at 8 MiB while being read and backed
up; these files are metadata rather than payload transport, so an oversized one
is refused before parsing or an unbounded allocation.

There is no TOML parser in Node's standard library, and adding a dependency to the
trust path of a file that grants filesystem access is not a good trade for one
array. So the installer edits exactly one key and **refuses**, with an instruction
to edit by hand, on anything it cannot round-trip: a duplicated `[sandbox]` table,
a top-level scalar or dotted-key definition of `sandbox`, a duplicated or
quoted `user_read_paths`, quoted table/key syntax (including escaped spellings),
a non-string element, any multi-line string, invalid UTF-8, or an unterminated array.
`install --remove` restores both files byte-identically
when the original array was a single line.

## Fixtures

- `fixtures/minimal-result.v1.json` — a hand-written `mtrack.result.v1`: 8 frames,
  3 tracks, 3 dynamic-instability segments, one `warn` and one `info` QC flag. The
  numbers are internally consistent but synthetic; it is a transport and rendering
  fixture, not sample data. It exercises the `many_short_tracks` warning, the
  `segments_from_comets` caveat path, and a nested summary statistic.

  Because it carries `segments_from_comets`, it must keep the **shape** comet
  output really has: `catastrophe_freq_per_min` as an `{upper, lower, point: null}`
  bracket, and null for the quantities a comet marker cannot see — shrink rate,
  rescue frequency, dynamicity. It once carried a scalar catastrophe frequency and
  a non-null dynamicity alongside that flag, a combination the pipeline cannot
  produce, and that is exactly how a real defect stayed hidden: the text summary
  had stopped rendering the bracket, and no fixture-based check could tell, because
  the fixture was the wrong shape. A stale fixture has stopped checking the
  intended behavior.
- `fixtures/minimal-bundle.v1.json` — the same result wrapped in a
  `mtrack.viewer.v1` with a real 128×64 greyscale PNG sprite sheet, laid out by
  the row-major rule in `docs/CONTRACT.md` §2, with a blob drawn at every
  detection. Regenerate deterministically with
  `node fixtures/make-bundle-fixture.mjs`.
- `fixtures/make-regions-fixture.py` — writes the 64×64 two-quadrant label
  image the `mt_regions` regression tests join to `minimal-result.v1.json`.
  Its documented answer is track 0 mixed, tracks 1 and 2 stable. The
  repository ignores `*.npy`, so the generator is the committed fixture and
  the tests write the array to their scratch directory.

## Doctor

`npm run doctor` starts the built server through the registered launcher, speaks
MCP to it, and checks what actually breaks: a stale build, a tool surface that has
drifted from what was reviewed, an app page that will not load, an interpreter
that cannot import the package, a missing sandbox grant, a viewer bundle without
the seam.

Severities are distinct on purpose. **FAIL** means the connector is broken.
**WARN** means the connector works but something downstream is not ready — the
viewer bundle, or the Python package. `--strict` promotes every WARN to FAIL;
`--skip-config` checks the build and protocol without requiring registration.
The default doctor is offline-safe: it performs no real-demo fetch or persistent
cache write, and it never opts into non-commercial data. It checks the menu and
licence refusal, then uses packaged and temporary synthetic fixtures. Pass
`--live-demos` only when you deliberately want the permissive real-demo
fetch/cache paths exercised. If a requested live demo is positively unavailable,
ready-only checks are **SKIP**, never PASS or FAIL; the doctor names the
unverified properties and exits 3. `--allow-offline` accepts those named network
gaps and exits 0. Strict coverage cannot be combined with `--allow-offline`.

The doctor reads `python -m mtrack track --help` and checks that every flag the
connector emits appears there. The expected flags are parsed out of
`buildTrackArgv` itself rather than kept in a second list beside it: a
hand-maintained list only catches a flag someone remembered to add in both
places, while the failure that actually happens is a typo in `python.ts`.

It also runs `mt_track` twice, on a movie it simulates into a temporary directory
and deletes afterwards. That is a deliberate change from an earlier no-writes
rule, because the claim worth testing — a movie becomes a viewer bundle with
frames in it, and that bundle reassembles through `mt_viewer_chunk` — cannot be
tested from a fixture that already contains tracks. The second run omits
`viewer_bundle_path` and asserts the tool says so instead of requesting a viewer
it cannot fill. Both runs write only inside the temporary directory.

`node connector/app-smoke.mjs` covers the remaining side of that seam: it loads
the built MCP App under a fake host, pushes a tool result in, and serves
`mt_viewer_chunk` back out, so `connector/app/bridge.ts` is executed rather than
assumed.

Playwright is a pinned development-only connector dependency and is not shipped
in the plugin. The smoke first resolves a normal local `playwright` package,
then the module file in `MTRACK_PLAYWRIGHT`, and finally the connector's own
declared dependency. The environment override is strict when reached: a missing
file is reported instead of falling through. If no browser can be loaded, the
smoke prints the connector installation command and exits 3. This is a coverage
gap, not a pass; `--allow-skip` is the explicit opt-in that changes the skip to
exit 0. On a real run, the first status line names the Playwright source used.

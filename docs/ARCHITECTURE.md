# Architecture

## Scope

Claude Science runs the Python analysis and displays the resulting files.
`mtrack` supports two analysis paths: point tracking for EB comets and labelled
tips, and sampled-intensity kymographs for line ROIs. Each path produces a
versioned JSON record and an offline HTML view.

## Claude Science integration

| Surface | What it is | Why it matters here |
|---|---|---|
| `python` cells | Jupyter-style kernels bound to a conda env | Where our analysis runs. This project targets an `mt-track` env holding numpy, scipy, pandas, matplotlib, scikit-image, tifffile, **trackpy**, numba, pims, networkx, scikit-learn — see `docs/INSTALL.md` |
| Artifacts | Files the app stores and renders | Claude Science can display the self-contained tracking and kymograph HTML files |
| Connectors | Local MCP servers listed in `~/.claude-science/mcp/local-mcp.json` | How we add first-class tools; other MCP hosts: [MCP_HOSTS.md](MCP_HOSTS.md) |
| MCP Apps | `@modelcontextprotocol/ext-apps` — the server registers a `ui://…` resource with `RESOURCE_MIME_TYPE`; tools carry `_meta.ui.resourceUri`; the HTML runs sandboxed in-app and receives tool results through the `App` bridge | The connector uses this interface for the point-tracking viewer |
| Viewer bindings | A tool can declare `opensMimeTypes` / `opensExtensions` | A clicked movie can invoke the connector; the bound extensions are listed below |
| Sandbox | Connector processes are sandboxed; readable paths come from `[sandbox] user_read_paths` in `~/.claude-science/config.toml` | The repo path must be granted before the connector can read anything |
| Skills | `host.skills.edit()` + `host.skills.publish()` via the `repl` tool, or shipped in a plugin | How Claude Science learns *when* and *how* to use the tools |

The connector process and the Python kernel are **separate processes**. They do
not share memory. The contract between them is files on disk plus the JSON
schemas in `CONTRACT.md`.

## Analysis and display paths

```
                          ┌─────────────────────────────┐
   movie file ───────────▶│ load movie and calibration  │
   .tif .stk .npy …       └──────────────┬──────────────┘
                                         │
                         ┌───────────────┴────────────────┐
                         ▼                                ▼
             point-marker analysis             line-ROI analysis
             preprocess → detect →              projection → choose ROI →
             link → dynamics → QC               sample intensity
                         │                                │
                         ▼                                ▼
              mtrack.result.v1                 mtrack.kymograph.v1
                         │                                │
              ┌──────────┴──────────┐                     ▼
              ▼                     ▼           kymograph review HTML
       mtrack.viewer.v1       CSV / interop                │
              │                                             ▼
              ▼                                mtrack.kymograph.review.v1
       tracking viewer HTML                                │
                                                            ▼
                                                Python verifies identity and
                                                recomputes measurements
                                                            │
                                 ┌──────────────────────────┼─────────────────────┐
                                 ▼                          ▼                     ▼
                     reviewed kymograph JSON      measurements CSV      reviewed HTML

   connector tools: mt_track, mt_view, mt_kymograph, mt_summarize, …
   MCP App resource: ui://mtrack/viewer.html (point-tracking viewer only)
```

### Visible Python workflow

Claude Science runs `python` cells in the `mt-track` env:

```python
import mtrack
movie, _ = mtrack.synth.simulate_preset("easy", n_frames=20)
res = mtrack.track(movie, keep_movie=True)       # or pass your calibrated movie path
mtrack.viewer.write_html(res, "tracking.html")   # ← artifact, renders in-app
```

The tracking HTML contains the frame images and track data. The kymograph HTML
uses a separate contract because it contains the sampled float32 intensity
matrices, ROI review state and reviewer-entered segment endpoints.

The kymograph artifact exports `mtrack.kymograph.review.v1`. Python verifies
that review against the source identity and intensity digests, recomputes the
endpoint measurements, and writes a reviewed `mtrack.kymograph.v1`, an
authoritative measurements CSV, and optionally a reviewed HTML artifact.

### Connector workflow

A Node MCP server that:

- registers `ui://mtrack/viewer.html` for point-tracking results,
- exposes thirty-two narrow, typed tools with bounded inputs and outputs. Result
  tools return projections of `mtrack.result.v1` as `structuredContent` plus
  resource handles — never the whole document, per-point arrays or imagery.
  Eleven are read-only. `mt_dataset_catalog` filters the packaged registry
  without fetching data or treating every entry as a demo. `mt_demo_menu`
  lists the four selected real-data demo datasets together
  with their stated limitations, so a caller need not know their ids in
  advance. `mt_track` writes user-selected paths or a private managed
  result/viewer pair; `mt_demo`
  may populate a dedicated cache (`${CLAUDE_PLUGIN_DATA}/demo` for a native
  plugin, `out/mt-demo` for a source-checkout connector); and
  `mt_save_curation` writes one of eight fixed, validated exports beside the
  source bundle. `mt_kymograph` validates a generated
  `mtrack.kymograph.v1` record, writes its self-contained page beside the record
  and names the file. `mt_apply_kymograph_review` invokes Python to verify a browser
  review and write a reviewed record, CSV, and optional HTML with a bounded
  receipt; neither path depends on the point-tracking MCP App mounting.
  `mt_regions` passes a tracking result and an externally produced integer
  label image to `python -m mtrack.regions`, writes `mtrack.regions.v1`, and,
  given the source movie, returns the offline cell-context HTML. It runs no
  segmentation model. `mt_track` also links a CSV of detections made by
  another tool (`detections_path` with `detector_name`) and restricts a run to
  rectangles or polygons (`roi`); every text reply then states the region and
  the external detector before any count. `mt_curation_add_ops` writes a new
  `mtrack.curation.v1` log through `python -m mtrack.curation add-ops` with
  every operation authored by the assistant, and the read-only
  `mt_curation_review` lists the tracks that still await a person; the
  read-only `mt_curation_select` previews which tracks a stated criterion
  matches and returns the `select` object to apply.
  `mt_review_gallery` writes the tiled review page through
  `python -m mtrack.gallery` and names the page file in its reply; it never
  tracks. The read-only `mt_read_review_sheet` returns the rows of the
  `mtrack.gallery.triage.v1` sheet a person exports from that page.
  `mt_marks` reads pasted drawings, a marks file or Fiji selections and returns
  tool calls.
  `mt_look` writes a close-up of a source frame with nearby tracks, or up to six
  close-ups that follow one track, and gives a track's measurements beside the
  movie's medians.
  `mt_stats_table` runs `mtrack table` and returns its printed table and the
  `mtrack.table.v1` rows; it reads no source result itself, so it can report
  only what the table holds. `mt_track_many` runs `mt_suggest`, `mt_track`
  and `mt_stats_table` through their own registered handlers for 2 to 24
  movies; it keeps a `batch.json` manifest so a call cut off by the host's
  60 s limit resumes without redoing finished movies,
- declares a viewer binding for the formats the analysis core actually reads
  (`.tif`, `.tiff`, `.ome.tif`, `.ome.tiff`, `.stk`, `.npy`, `.mp4`, `.avi`,
  `.mov`, `.mkv`, `.m4v`, `.wmv`, and the microscope files `.lsm`, `.nd2`,
  `.czi`, `.lif`, `.oib`, `.oif`). `mtrack.io.load_movie` reads a microscope
  file through `mtrack._microscope` and an optional reader package, then on
  the TIFF path,
- **never** executes shell strings. Heavy analysis is invoked, if at all, by
  argument-array spawn of a pinned interpreter path with bounded I/O.

Use a Python cell while choosing calibration, detection, ROI or sampling
parameters so the user can inspect and edit the analysis. The connector offers
bounded one-call forms after those inputs are known.

Bounded connector projections preserve threshold-selection provenance. When a
result records that auto-selection found no plateau (a `static_background`
threshold source, which this version reads and does not write), the connector
presents that caveat before the counts or dynamics instead of making a
starting threshold read like a clean measurement.

## Component map

| Path | Owner | Contract |
|---|---|---|
| `python/src/mtrack/io.py` | movie loading, calibration, result/CSV writing | `mtrack.result.v1` |
| `python/src/mtrack/preprocess.py` | background, bleach, drift | — |
| `python/src/mtrack/detect.py` | comet/spot detection, sub-pixel localisation | detections table |
| `python/src/mtrack/link.py` | frame-to-frame linking + gap closing | `tracks` |
| `python/src/mtrack/filaments.py` | ridge detection, kymographs | kymograph arrays |
| `python/src/mtrack/kymograph.py` | kymograph record, review import, authoritative endpoint arithmetic, HTML emission | `mtrack.kymograph.v1`, `mtrack.kymograph.review.v1` |
| `python/src/mtrack/dynamics.py` | growth/pause/shrink, catastrophe, rescue | `segments`, `summary` |
| `python/src/mtrack/qc.py` | flags, histograms, sanity anchors | `qc` |
| `python/src/mtrack/synth.py` | synthetic movies **with ground truth** | `mtrack.groundtruth.v1` |
| `python/src/mtrack/validate.py` | scoring vs ground truth | `docs/VALIDATION.md` |
| `python/src/mtrack/viewer.py` | sprite-sheet encoding, HTML emission | `mtrack.viewer.v1` |
| `viewer/` | the browser viewer (canvas player, overlays, tables, plots) | consumes `mtrack.viewer.v1` |
| `kymograph-viewer/` | source-ROI and sampled-intensity review artifact | consumes `mtrack.kymograph.v1`, exports `mtrack.kymograph.review.v1` and CSV |
| `connector/` | Node MCP server + MCP App wrapper + installer | MCP |
| `skills/microtubule-tracking/` | teaches Claude Science the workflow | — |

## Design rules

1. **Measure changes against ground truth.** `synth.py` provides known tracks,
   growth rates and catastrophe times. The release workflow compares algorithm
   changes against absolute metric floors and per-preset reference tolerances.
2. **Label every human-readable quantity with its available units.** A
   kymograph can use µm or px for distance and s or frame for time. A rate uses
   µm/min only when both calibrations are known.
3. **Record biological limits in each output.** EB comets mark growth only.
   Comet disappearance does not distinguish catastrophe from tracking loss.
4. **CPU-first and pip-installable.** Dependencies must use licences compatible
   with MIT. MATLAB and Fiji runtimes are not dependencies. No
   deep-learning backend currently ships; any future backend must be an
   optional extra behind the detector/linker interfaces.
5. **The viewers make no network requests.** The HTML is self-contained and
   does not use external hosts, `innerHTML` with record data or `eval`. A
   sandboxed frame may discard a file download without reporting an error, so
   the tracking viewer also provides a copy-out route
   (`viewer/src/util.js` `downloadSupport`, `docs/CURATION.md` §3).
6. **Determinism.** Same input plus same params plus same seed gives the same
   result document, byte for byte, apart from `generated_at`.

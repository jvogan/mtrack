# `viewer/` — the in-app tracking viewer

The browser half of the point-tracking workflow: a canvas movie player with a
registered track overlay, a sortable track table, per-track position
projections, distribution plots and the QC surface. It consumes
`mtrack.viewer.v1` (see `docs/CONTRACT.md` §2) and nothing else. Sampled
intensity kymographs use the separate `kymograph-viewer/` artifact and
`mtrack.kymograph.v1` contract.

The tracking viewer has two delivery paths:

| Path | How it loads | Produced by |
|---|---|---|
| **Standalone HTML artifact** (Tier 1) | CSS, JS and the bundle all inlined in one file | `mtrack.viewer.write_html()` |
| **MCP App** (Tier 2) | the connector serves `dist/mtrack-viewer.js`; the bundle arrives as tool output | `mtrack.viewer.write_bundle()` |

## Quick look

```bash
open examples/viewer-demo.html          # 120 frames, 46 tracks, no network access
```

## Host integration interface

The standalone artifact boots itself from the inlined `#mtrack-bundle` element.
The MCP App page cannot: it is served before any tracking result exists, and
bundles arrive later over MCP. So the built bundle also exposes:

```js
window.mtrackViewer = {
  mount(rootEl, bundle, title, options), // bundle may be null — renders idle state
  update(bundle, title, options), // same-result refreshes preserve dirty curation
  hasUnsavedCuration(),           // true when the operation log differs from its saved baseline
  serializeCuration(),            // complete mtrack.curation.v1 recovery text
  curationState(),                // dirty/count/result-id/text snapshot for a host prompt
  markCurationSaved(),             // host confirms it durably wrote the serialized log
  setStatus(text),                // bridge status line; survives a re-mount
  destroy(options),               // release handlers, observers and images
};
```

`mount` and `update` use the same implementation as the standalone page. Both
release the previous instance first when no unsaved work blocks replacement.
A refresh carrying the same `result_id` replays dirty curation into the new
instance. Replacing it with a different result requires confirmation at top
level; an embedded host keeps the current result mounted, receives the
`mtrack:unsaved-curation` event, and can retry with
`{discardUnsavedCuration: true}` only after its own confirmation. A refresh
of the same movie keeps the active set of marks, including unsaved deletions.
Replacing the movie asks before discarding unsaved mark changes. Standalone
navigation uses `beforeunload`. Each mount registers a document-level
`keydown` handler, two `ResizeObserver`s and decoded `ImageBitmap`s. The bridge
calls `update()` once per tool result. `viewer/seam.mjs` checks that four
alternating updates leave one live handler and that `destroy()` leaves none.

Self-boot only fires when `#mtrack-bundle` exists, so the App page does not trip
it, and a page with no bundle shows the quiet idle panel rather than an error.

## Return to a mark

Open **Marks** and choose the row for your mark. **Go to frame** seeks to the
source frame and selects the mark. **All frames** on a line or area keeps the
shape visible as you scrub.

Use **Save marks…** to keep a JSON file and **Open marks…** to add its marks
back to the movie. If the viewer cannot confirm delivery, copy the text it
shows, save it as JSON, and use **Open marks…** or **Clipboard → Paste marks**
later. The Marks tab reports whether the active set is backed up. **Ask in chat** on
an area copies a chat request to measure it and reopen the same area on a rerun.

## Build

```bash
node viewer/build.mjs          # → dist/ and python/src/mtrack/_viewer_assets.py
node viewer/build.mjs --check  # build in memory, write nothing
node viewer/build.mjs --no-min # keep comments and indentation
```

`build.mjs` has **no dependencies** — the repo has no `node_modules` and the
viewer must not acquire one. It walks the ES-module import graph itself, orders
modules dependencies-first, strips `import`/`export`, and concatenates the
definitions in one IIFE scope. Two guards make that safe:

- **Name collisions fail the build.** Flattening removes module boundaries, so a
  top-level name declared in two files would silently shadow.
- **Raw-text breakouts fail the build.** `</script>` in JavaScript and
  `</style>` in CSS are rejected, as are `<!--` and `<![CDATA[`. HTML parsing
  does not honour JavaScript/CSS string boundaries, so a literal closing tag
  inside a *string* truncates the inlined element.

The build writes three things: `dist/mtrack-viewer.js`, `dist/mtrack-viewer.css`
(for the connector) and `python/src/mtrack/_viewer_assets.py` (for `write_html`).
The Python asset is a generated **module**, not package data, so inlining works
regardless of how the package was installed. **Rebuild after every source edit** —
`write_html` reads the generated module, not `src/`.

## Test

```bash
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests/test_viewer.py -q   # encoder + emitter
node viewer/smoke.mjs                                    # loads the artifact over file://
node viewer/save-seam.mjs out/e2e/e2e_viewer.html       # host saves, kinds and scopes
node viewer/curation-stats-check.mjs out/e2e/e2e_viewer.html  # derived-value marks across edits
node viewer/seam.mjs out/seam-a.json out/seam-b.json     # the MCP App seam; two distinct result ids required
node viewer/assistant-review-check.mjs out/e2e/e2e_viewer.html  # confirm/decline an assistant's edits in the page
node viewer/new-track-check.mjs out/e2e/e2e_viewer.html  # trace a missed comet with New track; Python replays the saved log
node viewer/pixel-centre-check.mjs                       # marks sit on their pixel at three zooms; a drag saves the pixel's centre
node viewer/comet-key-check.mjs                          # a ring on each short-lived comet, Direction colours, CSV calibration lines
node viewer/trust-check.mjs usable:examples/viewer-demo.html withheld:WITHHELD.html old:out/e2e/e2e_viewer.html unreadable:UNREADABLE.html eventswithheld:EVENTSWITHHELD.html  # the answer first; a withheld rate is never printed
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests/test_viewer_authorship.py -q  # viewer replay vs Python
```

`smoke.mjs`, `save-seam.mjs`, and `record-demo.mjs` resolve Playwright in this
order:

1. a normal `playwright` package visible beside the calling script;
2. the module file named by `MTRACK_PLAYWRIGHT`; then
3. the connector's pinned development dependency in `connector/node_modules`.

`MTRACK_PLAYWRIGHT` is a strict override: if it is set but the file does not
exist, the connector fallback is not used. This makes configuration mistakes
visible. A browser-requiring command with no Playwright prints the connector
installation command and exits 3, because no coverage is not a passing gate.
Pass `--allow-skip` to explicitly accept the gap and exit 0.
`record-demo.mjs --list` and `--help` do not require a browser. Playwright is a
pinned development-only connector dependency and is not shipped in the plugin.

`seam.mjs` uses the same resolver and no-browser policy while exercising the
lower-level mount/update/destroy host lifecycle.

The browser tests exist because a string check over the HTML cannot catch the
failure that actually happened: one `</script>` inside a JavaScript string
literal closed the inlined script element, so every emitted file loaded, greped
clean, and ran nothing. `smoke.mjs` asserts the app really mounted — canvases
present, the movie canvas actually painted, no page errors, **zero non-`file://`
requests**, no fatal panel, and at 420 px no unlabelled blank buttons and no
horizontal overflow.

## Develop

```bash
python3 -m http.server 8000     # from the repo root; ES modules need a server
open http://localhost:8000/viewer/
```

`index.html` loads `src/*.js` directly, so edits appear on reload without a
build. It reads `viewer/dev-bundle.json` if present, otherwise offers a file
picker:

```bash
python viewer/make_demo.py --no-movie --json-out viewer/dev-bundle.json --out /tmp/x.html
```

## Regenerate the demo

`make_demo.py` synthesises a movie of moving Gaussian comets with numpy and
builds a `Result` by hand — it does **not** import `synth.py`, `detect.py` or
`link.py`, so the viewer stays reviewable while those are in flight. Every
statistic is computed from the generated coordinates, not invented.

```bash
# the committed demo — every setting is an argparse default
python viewer/make_demo.py

# comet-mode variant: reports only what EB-comet data supports
python viewer/make_demo.py --comet-mode --out /tmp/comet.html
```

`examples/viewer-demo.html` is that bare run: 120 frames of a 384 px movie, 46
tracks, seed 20260724, and `--max-side 1024`, which is larger than the movie so
no downscaling happens. Re-running it reproduces the committed file byte for
byte apart from `generated_at`.

The default demo is a **tip-tracking** run, where the shrinking end is directly
observed, so growth, pause, shrink, rescue and dynamicity are all legitimate and
the whole UI is exercised. `--comet-mode` switches to EB-comet semantics: growth
rate and apparent comet-disappearance rates, with shrinkage, rescue and
dynamicity omitted. The demo raises `segments_from_comets` with `mtrack.qc`'s
exact wording.

## Module map

| File | Responsibility |
|---|---|
| `app.js` | shell, title row, tool strip, status line, frame slider, drawer, keyboard map, selection wiring, bootstrap |
| `model.js` | validate + normalise the bundle; typed arrays, per-frame index, derived speeds |
| `sheets.js` | sprite-sheet decoding to `ImageBitmap` |
| `stage.js` | movie canvas, overlay canvas, pointer interaction, hover label, overlay key |
| `view.js` | the source-px → image-px → css-px transform |
| `overlay.js` | comet markers, tails, IDs, ghost layer, colour modes, hit testing |
| `player.js` | playback clock |
| `table.js` | virtualised sortable track table, Shift-click range marking, the `rev` marks for pending assistant decisions |
| `curate.js` | curation operations, replay with authorship, the log, coverage and ground-truth documents |
| `exports.js` | the File menu's scoped tables: track selection, column units, summary |
| `tools.js` | the drawing tools, the note card, the Marks tab and the Fiji menu |
| `marks.js` | marks: the marks document, the copied text, the ImageJ macro |
| `kymo.js` | per-track signed position projection |
| `plots.js` | growth-rate dot plot, speed / length / segment-rate histograms |
| `expand.js` | not imported: the Expand button it built is gone from the panel |
| `chart.js` | axes, ticks, plot frame, theme colours for canvas |
| `panels.js` | the Results tab (descriptive-statistics, Events and Run tables, copy buttons, grouped flags, QC verdict), selected-track report |
| `result.js` | the result block and header chip, read from `qc.trust`; flag grouping |
| `colors.js` | categorical + sequential palettes |
| `util.js` | DOM helpers, formatting, no-`innerHTML` element builder |

## Things worth knowing before you change something

- **The page reads `qc.trust` and decides nothing.** Python writes, per
  reported number, whether it can be used (`docs/CONTRACT.md`, "Trust per
  quantity"). The result block, the growth rate in the title row, the Results tables (the Path
  speed column follows the growth rate, `pathSpeedSummaryShown`), both copy
  buttons and the Plots captions print a number only when its status is
  `usable` or `usable_with_caveats`; otherwise they print the status word (and
  the result block Python's sentence), and the dot plot draws no median line or
  whiskers. A withheld number stays in the file. A file without `qc.trust`
  renders as it did before and says, in one sentence, that it predates the
  status. A `qc.trust` block of the wrong shape (`parseTrust`) prints no
  number and says "status unreadable". `trust-check.mjs` holds all of this on
  real pages: build one from a withheld run (`mtrack track
  data/eb3_timelapse.tif --html PAGE.html` is withheld at its automatic
  linking distance), one from an old file, and two edited copies of a usable
  run with `scripts/write_trust_variant_page.py` (`unreadable`,
  `eventswithheld`).

**Coordinates.** `result.tracks[].points[]` are in **source pixels** and are
never pre-scaled. The viewer multiplies by a per-axis scale at draw time —
`tile_h_px / source_h_px` on y, `tile_w_px / source_w_px` on x. `display_scale`
is nominal only, and is exact on the longer axis alone.
Coordinates name pixel centres: `(y, x) = (16, 10)` is the centre of source
pixel (16, 10), so the viewer draws coordinate `c` at `(c + 0.5) × scale` from
the image edge, and a click on a pixel's centre reads back its integer
coordinate (`viewer/src/view.js`). Viewers built before 2026-11-16 drew every
mark at its pixel's top-left corner and saved a point placed by hand or
dragged without snapping (`point_source: manual_raw`) 0.5 px down and right
of where it was put, 0.71 px in all; logs saved then still load, and those
points keep that offset.
The committed demo carries `display_scale = 1.0`, because its 384 px movie is
smaller than the 1024 px `--max-side` and nothing is downscaled, so it does not
exercise that multiply. The non-unity path is covered elsewhere:
`connector/fixtures/minimal-bundle.v1.json` is a committed bundle at 0.5, and
`test_downscaling_sets_display_scale_and_keeps_tracks_in_source_pixels` asserts
that a downscaled bundle sets the scale and leaves the coordinates in source
pixels.

**Time.** Playback runs at a viewing rate, 12 shown frames per second at the
default speed, not at real time. The speed box names each choice by how much
faster than acquisition it plays: "12× real time" at 1 s per frame, "24× real
time" at 2 s per frame. Without a known frame interval it shows frames per
second. The frame counter carries the experiment time in seconds. When
`params.viewer.frame_stride > 1` the displayed timeline is decimated and the
per-frame interval is multiplied by the stride. The same adaptation is mirrored
under identity-covered `qc.viewer_adaptation`; a missing or contradictory mirror
is refused, and a valid strided display is view-only because several source
points can map to one displayed frame.

**Identity.** Standalone HTML recomputes `result_id` from the exact inline JSON
number tokens before enabling curation or exports. A movie-bearing legacy bundle
without an identity is refused. In an opaque sandbox where WebCrypto cannot run,
the artifact remains view-only unless the connector explicitly marks the bundle
as one it already validated.

**Units.** The viewer trusts the identity-covered
`source.pixel_size_calibration_source` and
`source.frame_interval_calibration_source` fields independently and
cross-checks legacy QC provenance when both are present. An assumed spatial
axis gives px/min when time is known; an assumed temporal axis gives µm/frame
when space is known; two unknown axes give px/frame. It never promotes fallback
values to µm/min merely because the aggregate label is ambiguous.

**"Full track" tails** show the whole history of tracks that are *alive* at the
current frame. Finished tracks are the ghost layer's job — that is the "All
tracks" toggle.

**The track-projection panel's position axis** is the signed projection onto
each track's principal axis, not cumulative path length and not image
intensity. Path length only increases, so it cannot show a return toward the
track origin. Segment overlay lines use the reported rate and the median
residual to place the line on the projected positions. Physical fit lines,
their µm/min labels and the categorical segment ribbon are withheld unless both
spatial and temporal calibration axes are known. Segment classification itself
uses a physical speed threshold, so preserving only its labels would still
expose a fallback-derived scientific claim.

**Markers get a dark rim** because a saturated comet head is white, and a bright
marker on white loses the centroid. The categorical palette contains no neutral
grey for the same reason.

**Visual hierarchy tracks reliability, not convention.** The median is the
headline for every rate, with IQR or MAD beside it; the mean and sd are rendered
subordinate and never as `median ± sd`, which pairs a robust centre with a
non-robust spread. Measured against ground truth the mean of a rate distribution
carries ~61 % error where the median carries ~5 %, because a few mislinked tracks
contribute enormous spurious velocities. In comet mode, the catastrophe fields
render as two operational comet-disappearance estimates. Neither is a guaranteed
bound on catastrophe frequency.

**When `track_stats` is missing the geometry is derived from the points** — but
speed comes from net displacement over duration, never from summed path length.
`qc.path_length_inflation` reports the ratio of path length to straight-line extent.

**The panel and QC flag use the same comet-disappearance interpretation.** The
panel names the displayed fields. The flag explains why they do not identify or
bound catastrophe frequency.

**Flags are de-duplicated by `code`**, keeping the most severe and, within a
severity, the more specific message. Two producers emitting one code with
different wording has happened; a reader counting findings must not see one issue
twice.

**Units are never uppercased.** `text-transform: uppercase` turns `µm/min` into
`ΜM/MIN` (capital Greek Mu). The legend title deliberately opts out.

## Security rules

This HTML runs inside Claude Science, so:

- No `innerHTML`, ever — `textContent` and `createElement` only.
- No `eval`, no `new Function`, no `fetch`, no `XMLHttpRequest`, no external
  stylesheet, font or image. Sprite sheets are decoded from `Blob`s via
  `createImageBitmap`, which needs no `img-src data:` CSP allowance.
- The bundle is untrusted input: the schema string is checked, sheet geometry is
  bounds-checked against the canvas limit, array indices are clamped, and every
  number goes through a finite-check. Failures render a readable error panel,
  not a console stack trace.
- `write_html` escapes `<` inside the inlined JSON (it can only occur inside a
  JSON string) so the payload cannot close its own element, and escapes the
  title into both an attribute and text.

## Layout

The viewer is one panel that does not scroll. Its rows, top to bottom:

- **Title row:** the file name, whose tooltip holds the facts (frames, size,
  calibration, tracks); the growth rate with its verdict, which opens Results;
  **File**; and **?** for help and keys. A warning, when there is one, is one
  line under it.
- **Tool strip:** Pick, Point, Line and Area, then Undo; at the right
  **Layers**, **Fiji** and **Copy for chat**, the one filled button. Layers
  holds the display switches (Comets, Tails, IDs, All tracks, Detections, Only
  marked), colour and tail length, contrast (Black, White, Invert, Reset) and
  the theme button. Under 620 px wide the right group shows icons with
  tooltips.
- **Status line:** x and y in image pixels, the pixel value, the zoom and the
  active tool's hint. A picked track shows `Track 581 · 18–49 · 20.0 µm/min`
  with Join, Split and Reject (`docs/CURATION.md` §2). A reply to an action
  takes the readout's place for 6 s.
- **Image:** the movie on the black matte, the scale bar at the bottom right,
  the colour key at the bottom left.
- **Frame slider:** Play, the slider and the counter `19 / 119 · 38.0 s`,
  frames counted from 0. A click on the counter takes a frame number or a time
  such as `38s`; a right-click on Play sets speed and Loop.
- **Drawer tabs:** Tracks, Marks, Results and, with a track picked, Track. The
  drawer is closed when the page opens.

Under 560 px high the tool strip becomes a 44 px rail at the image's left, the
drawer opens as a sheet over the image's right side, and help moves into File.
The host draws its own button over the panel's top-right corner, so the page
puts nothing there.

When an assistant wrote curation operations, a review row under the status
line counts the decisions awaiting a person (`docs/CURATION.md` §2). File
saves or copies the four tables, the current frame, the curation log and
ground truth; `docs/CONTRACT.md` §3, *Viewer exports and saves*, defines them.
Light by default: `write_html(theme="dark")` pins the dark theme,
`theme="auto"` follows `prefers-color-scheme`, and the **Dark theme** /
**Light theme** button in Layers toggles either way. Every page carries its
theme as `data-theme` on `<html>`; a page without one renders light.

Recorded stills and an animation of all of this:
`examples/demo/synthetic-tour/`, whose `manifest.json` carries the command that
reproduces it, the sha256 of the artifact it was recorded from, and the capture
settings.

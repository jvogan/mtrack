# Manual curation

How a human corrects tracks in the viewer, and how those corrections become
ground truth that `mtrack.validate.score` can score against.

Marks keep a point, line or area and its note in a separate file.
Curation edits record changes to tracks that can be replayed on the result.

This exists because **no public annotated EB-comet dataset surfaced** (see
`research/DATA.md`, "The negative result"). The quantitative point-tracking
release gates in `docs/VALIDATION.md` use synthetic truth. The separate real-IRM
benchmark measures static filament proposals against human masks; it does not
validate comet tracking or dynamics. Curation provides the project's real-video
validation path.

---

## 1. The one rule

**An edit is a logged operation, never a silent mutation.**

The curated tracks are recomputed on demand:

```
pristine mtrack.result.v1  +  ordered mtrack.curation.v1 log  →  curated tracks
```

`mtrack.curation.apply_curation` performs this replay in Python, and
`viewer/src/curate.js` implements the same replay in the viewer. Coordinates
change only through recorded curation operations.

A reviewer must be able to inspect how a curated dataset used as ground truth
was produced:

- Did a human move this point 0.3 px, or 8 px? (0.3 px is refinement; 8 px is
  re-drawing the data, and a tracker scored against it is being scored against
  the human.)
- Was this point measured from the image, or placed by eye? (`snapped` vs raw.)
- Was this track affirmed, or merely not looked at? (`verified` vs `unreviewed`.)
- Did a person make this edit, or an assistant acting on a person's request?
  (`author`.)

None of those questions can be answered by edited coordinates. All of them are
answered by the log.

Two consequences fall out for free: curation is fully reversible, and it is
reproducible. Regenerate the curated tracks from the two files and you get the
same tracks exactly. Only the saved file's timestamp, `generated_at`, is new.

---

## 2. Using it

Edit a track by picking it: click it on the movie or on its row in Tracks. The status line shows the track, its frames and growth rate, for
example `Track 581 · 18–49 · 20.0 µm/min`, and three buttons: **Join** (`j`),
**Split** (`s`) and **Reject** (`x`). Verify is the key `v` and Add the key
`a`. **Undo** is in the tool strip.

![A picked track and its actions](images/curation-mode-on.png)

The review column is pinned at the front of the track table: empty for not
reviewed, `✓` verified, `✕` rejected, with a `✎` prefix on any track the log has touched.
Rejected rows are struck through and dimmed rather than removed, and their
markers carry a slash on the movie — you can always see what you threw out, and
take it back. An assistant's decision that waits for a person shows instead as
`✓?` (a verification it proposed), `✕?` (a rejection nobody has confirmed) or
`✎?` (a track whose points it changed), in amber, with the meaning in the
cell's accessible name and the row's title. Sorting by the review column puts
those rows first. The next column, **growth rate** (µm/min), is the number the
status line gives a picked track, or a dash when the track has no growth
segment; path speed is on the **Track** tab.

A `†` on a numeric cell means the viewer computed that value from the track's
points because the result document did not carry it. The column header is also
marked when measured and viewer-derived values are mixed, so sorting does not
hide the distinction. The mark is per cell: one statistic on a track may be
derived while another was measured by the analysis core.

### Keyboard

Curation is repetitive, so everything is on the home row. Press `?`, or **?**
in the title row, for the full list.

| key | what |
|---|---|
| `j` | join: with a track picked press `j`, pick the later track, press `j` again. The prompt suggests the nearest track that starts 1 to 3 frames later; a second `j` joins it |
| `s` | split the picked track at the current frame |
| `x` | reject the picked track, or restore it |
| `v` | verify the picked track, or unverify it |
| `a` | add a point to the picked track at this frame: click where the comet is, or point at it and press `Enter`. With no track picked, start a new track (below) |
| drag | drag a point handle to correct its position |
| `Alt` + arrows | nudge the picked track's point at this frame by 1 px (with Shift, 5 px) |
| `Delete` | delete the picked track's point at this frame |
| `n` / `⇧N` | pick the next / previous track awaiting your review, at its first frame |
| `y` / `d` | confirm / decline the assistant's decision on the picked track |
| `←` `→` `,` `.` | step one frame (hold Shift for ten); `<` `>` step one |
| `Space` | play or pause |
| `Home` `End` | first or last frame |
| `f` `+` `−` | fit the movie, zoom in, zoom out |
| `[` `]` | the picked track's first or last frame |
| ⌘/Ctrl-click | mark or unmark one track, on the movie or in the table |
| Shift-click | in the table, mark every row from the last row clicked to this one |
| `Esc` | cancel placement, then a pending join, then return to Pick |
| `⌘Z` / `Ctrl+Z` | undo |
| `⇧⌘Z` / `⇧Ctrl+Z` | redo |

A marked track is a view, not a verdict: **Only marked**, in Layers, hides
every unmarked track on the movie and in the table, and nothing about marking
enters the curation log. A click on the frame counter takes a frame number, or
a time such as `38s` or `1:20` when the frame interval is known. Resting the
pointer on a comet names its track beside the pointer.

While placement is armed, the movie takes keyboard focus and shows a crosshair
at the pointer, or at the picked track's point nearest in time. `Enter`
places the point there through the same snap as a click; Left and Right still
step frames. `Alt` + arrows move an existing point one source pixel (five with
Shift); the preview follows each press, and the log receives one `move_point` when `Alt`
is released, another key is pressed, the frame or selection changes, or the
keys rest for 1.2 s. Ten one-pixel presses are therefore one edit and one undo.
`Enter` places the point, unless you last clicked a button, slider, menu, tab,
text box or track row: that control keeps its own use of `Enter`. A
⌘/Ctrl-click marks a track without placing a point, and **Add** stays pressed.

The letter keys work after a click on a button or the frame slider, so clicking
**Split** and then pressing `x` rejects. The control you last clicked keeps only
the keys it uses itself: `Space` and `Enter` on every control, and the arrows,
`Home` and `End` on the slider, the menus and the tab strip.

![Shortcut help](images/curation-help.png)

### Why point placement is armed rather than implicit

`a` arms placement; the *next* click on the movie inserts the point, and the
stage grows a green border while it is waiting. One extra keystroke, on
purpose. Letting any click on empty canvas insert a point means a mis-click
writes to the scientific record and appears in the log as a deliberate edit.
Undo makes that recoverable, not harmless — a curator who does not
notice never undoes it.

### Adding a comet the tracker missed

With no track picked, press `a`. The status line reads *Click the comet on
each frame · Esc ends*, **Add** shows there pressed, and the stage shows the
placement border.

1. Click the comet on the current frame, or point at it and press `Enter`. The viewer creates the track with that one point,
   selects it, and moves to the next frame.
2. Click the same comet again. Each click adds the point at the current frame
   and steps one frame, so tracing a comet is click, click, click. The status
   line names the track and the frame the next click goes to.
3. Press `Esc`, `a` or the pressed **Add** in the status line to stop. The
   status line says how many points the track has. Tracing also stops at the
   last frame and when you pick another track.

A frame where the comet is not visible needs no point: move the frame slider
past it and click on the next frame. A click on a frame that already has a
point is refused, and **Add** stays pressed. Each point snaps to a local
intensity maximum exactly as an added point does (below). Undo while tracing
removes the last point and returns to that point's frame, so the next click
places it again; undoing the creation removes the track and ends the trace.
Undoing a delete or a move while tracing puts the point back and leaves the
frame where it is.
Redo of a traced point steps on to the next frame, as a click does.

The new id is one above every id the result and this session have used, the
rule a split follows. The row's title says *created in curation for a missed
comet*. The track starts unreviewed:
press `v` when it is right. Every other operation applies to it as to any
tracked comet.

### Points on a region-restricted result

When the result was tracked inside an analysis region (`params.roi`), the
viewer refuses a point outside that region, whether you add it, place it on a
new track, drag it or nudge it with `Alt` + arrows. The outline counts as
inside. The viewer tests the position the log will record, after snapping,
and the status line says why the point was refused. Python's
`add_operations` applies the same test to the same recorded coordinates
(§5a), so a log written by either one passes the other's check. When the
result records a region whose outline cannot be read, both refuse every
placement. Replay applies neither check: a log that already holds such a point
loads in both.

### Display-pixel snapping, and why it is not source-resolution truth

A placed point can snap to the nearest local intensity maximum within 3 px — about
one PSF sigma at typical TIRF sampling: far enough to catch a click that missed
the comet head, short enough that it cannot jump to a neighbouring comet. The
snap takes the argmax of the patch and refines it to sub-pixel with a
background-subtracted 3×3 centroid.

It refuses to snap, and says so, when the patch is flat (no maximum stands
above the local spread — snapping to the argmax of noise would invent a
localisation), when the refined position falls outside the radius, or when
there is no imagery at all. The point is then placed exactly where you clicked
and the log records `"snapped": false`.

The current self-contained viewer samples its decoded sprite sheet, not the
source acquisition array. That sprite is contrast-mapped to 8-bit and may be
JPEG-compressed or spatially downsampled. A snapped position is therefore
recorded as `manual_snapped_to_display_pixels`; an unsnapped placement is
`manual_raw`. Both are useful, auditable review annotations, but neither is
source-resolution localisation ground truth. The curation log remains
exportable. Ground-truth export fails closed after either kind of point
placement until a future trusted path relocalises it from full-resolution,
lossless source-intensity pixels and records
`manual_snapped_to_source_pixels`. The rule holds across passes: a curated
result reopened as the base keeps each placed point's record in
`params.curation.point_provenance`, and `to_groundtruth` refuses a later log
on that base while any of those points remains. mtrack 0.1.0 did not write
these records. A result it curated still counts its added and moved points in
`qc.curation` but cannot say which points they are, so `to_groundtruth`
refuses any log on it, and on any result curated from it, when that count is
above zero. Export ground truth from a pass over the tracker's own result
instead. A 0.1.0 result curated without placing a point still exports.

The viewer's **Ground truth** export applies only the first of these checks:
it refuses when the log it is saving holds a display-pixel placement, but it
does not read a reopened result's `params.curation.point_provenance` or its
`qc.curation` counts. On a reopened curated result whose placed points came
from an earlier pass, the viewer still writes the file and Python's
`to_groundtruth` refuses it. When the base is a curated result, export ground
truth with `to_groundtruth`, which applies all three checks.

Hand-placed points carry `det_id = -1` and `gap = false`, and their `intensity`
and `snr` are blank in the curated points CSV. Every point of a created track
is one. They have no detection behind
them; joining a neighbour's photometry onto them would be a fabricated
measurement. `gap = false` is deliberate too — `gap` means "the linker
interpolated this", which is a different claim from "a human put this here".

For detected points, the CSV's `intensity` and `snr` columns are **auxiliary,
unbound detection photometry**. They are joined from the optional detections
table by `det_id`; that table is deliberately excluded from `result_id`, so
those two values are not affirmed by a track's verified status and are not
cryptographically covered by the curation provenance. Track verdicts, frames,
and coordinates are identity-covered. The `mtrack.groundtruth.v1` export omits
photometry entirely. A separate detections-table digest is post-v1 schema work.

Moving an existing point makes it hand-placed too: after the move it carries
`det_id = -1` and `gap = false`, even if the source point was a linker gap.
Keeping `gap = true` would mislabel the curator's coordinate as interpolation;
keeping the detector id would join photometry measured at the old coordinate.
The immutable move operation records `point_source: "manual_raw"`; dragging is
not a photometric localisation.

### Joining

Temporal compatibility is a **hard gate**: two tracks with a point at the same
frame cannot be joined, because a comet cannot be in two places at once. The
viewer refuses and says which frames clash.

![A refused merge](images/curation-merge-refused.png)

Everything else is a **warning**, not a refusal — a curator watching the movie
knows things the geometry does not. But the warnings are the same three
physical gates the linker applies to a closed gap (`link.py: _close_gaps`), so a
join the linker itself would have rejected is never made silently:

| gate | threshold | why |
|---|---|---|
| missing frames | > 5 | the comet was unobserved for that long |
| implied speed | > 60 µm/min | `MAX_PLAUSIBLE_SPEED_UM_MIN`, ~3× the fastest credible mammalian plus-end growth |
| heading turn | > 30° | `GAP_MAX_ANGLE_RAD`; a microtubule is stiff over the second or two a join spans, so a large apparent turn nearly always means two different comets |

The heading check compares both the two tracks' own headings *and* the
predecessor's heading against the join displacement, because a head-on pair
defeats the second test alone.

### Verification lapses when you edit

Splitting, joining, adding, moving or deleting a point returns the affected
track to **unreviewed** if it was verified. A created track starts unreviewed. "Verified" means a human affirmed
*this* trajectory; after an edit it is a different trajectory, and neither half
of a split is the thing anybody affirmed. Rejection survives an edit — rejecting
a track and then fixing part of it does not un-reject it.

An assistant's edit lapses verification the same way, and only a person's
verification restores it. The curated result lists every such track until a
person verifies or rejects it.

In practice this is the natural workflow: fix the point, press `v`.

### Confirming the assistant's edits

Opening a log the assistant wrote to (**Open log…**, under **More** in File)
reports how many of its operations the assistant wrote and how many tracks
await a person, for example *The assistant (Claude) wrote 6 of them; 7 tracks
await your review.* A review row under the status line repeats the count and
holds four buttons; Help explains the three review marks:

| button | key | what it does |
|---|---|---|
| **Next to review ›** / **‹ Previous** | `n` / `⇧N` | picks the next or previous waiting track, in id order, and moves the movie to its first frame |
| **Confirm** | `y` | a proposal or a changed track: writes your `verify_track`. An unconfirmed rejection: writes your `reject_track` |
| **Decline** | `d` | an unconfirmed rejection: writes your `restore_track`. A proposal: writes your `unverify_track` |

Each button writes one ordinary operation without `author`, so it belongs to
the curator. **Decline** cannot take back a change to a track's points; correct
the points and press `v`, or reject the track. `x` and `v` settle a waiting
decision too: `x` on an unconfirmed rejection restores the track, and `v` on a
proposal verifies it. Undo walks back across a confirmation like any other
operation.

The row also appears for a curated result reopened as the base when it still
carries pending assistant decisions in `params.curation.authorship`.

With **Tables hold** set to **Not rejected**, the tables leave out an
unconfirmed assistant rejection, as Python's measurements do, and File says
how many tracks that removes. The ground-truth row says how many assistant
decisions it leaves out.

### Undo

**Undo** in the tool strip, or ⌘Z, undoes the last change, a drawn mark's or a
track edit's, whichever came last.

Undo pops the last operation and replays what remains from the pristine base —
literally the same code path as loading a saved log, which is why it restores
state exactly rather than approximately. There is no incremental inverse to get
wrong. Depth is bounded at 200 operations; the *log* is never truncated.

An undone operation is **removed** from the log, because the log records what
was done, not what was attempted. The count of undos survives as
`summary.n_operations_undone`, so a reader can see the session was iterative
rather than assume the curator was infallible.

### After an edit

An edit changes the tracks on the page at once; the numbers wait for the
assistant. The title row keeps the growth rate with the words *before edits*,
and Results says *Your edits are not in these numbers yet.* **Copy request** in
Results copies one sentence and the edit log. Paste it into the chat: the
assistant replays the edits on the result (`mt_apply_curation`) and reports
the new numbers.

---

## 3. Saving, resuming, exporting

Every file the viewer writes is in the **File** menu in the title row, whether
or not you edited anything. Each row names the file, counts its rows for the
chosen scope, and has **Save** and, for a text file, **Copy**. The viewer writes these files
itself and never uses the network.

The scope switch under **More**, **Tables hold**, chooses between **All
tracks** (`all`: every track in the current state, splits and joins included),
**Not rejected** (`non_rejected`), and **Marked** (`marked`: the tracks marked
with ⌘/Ctrl-click or Shift-click). It applies to the four tables. The scope
token ends the file name and fills the last column, `export_scope`, of every
row, so a subset read on its own still says it is one.

| row | file | what |
|---|---|---|
| **Track table** | `*_tracks_<scope>.csv` | contract `*_tracks.csv` columns, then `status`, `path_speed_qc_status`, `export_scope` |
| **Points** | `*_points_<scope>.csv` | contract `*_points.csv` columns, then `status`, `export_scope` |
| **Segments** | `*_segments_<scope>.csv` | contract `*_segments.csv` columns, then `status`, `export_scope`; only with both calibration axes and phases present |
| **Summary** | `*_summary_<scope>.csv` | one quantity per row: `quantity, value, unit, n_tracks, source, export_scope` |
| **Curation log** | `*_curation.json` | the `mtrack.curation.v1` provenance record; always the whole session |
| **Ground truth** | `*_groundtruth.json` | `mtrack.groundtruth.v1`, verified tracks only |
| **Current frame** | `*_frame0042.png` | the frame and overlay as drawn; `_marked` is added while **Only marked** is on |

The `*` is the movie's file name without its extension. **Curation log**,
**Ground truth** and **Open log…** sit under **More** in File.

A physical column is blank when its calibration axis is unknown: `duration_s`
and `t_s` need the frame interval, `displacement_um`, `path_length_um`,
`y_um` and `x_um` need the pixel size, and every speed needs both. Its row
in File names the blank columns for the open result. The Summary rows
marked `source = viewer` are computed over the tracks in scope; rows marked
`python_run` copy the result's own run summary, so they appear only in the
`all` file and only before this session has curation edits.

**Open log…** loads a downloaded log back in and resumes the session, restoring the
curator name along with the operations. Curating a whole field is not a
one-sitting job, and a session that cannot be resumed is one that gets abandoned
half-done. Because the log *is* the session, loading it is all that resuming
requires — it replays from the pristine result exactly as every other edit does.

![Resuming from a saved log](images/curation-resume.png)

A file that is not an `mtrack.curation.v1` document, or that contains an
operation this viewer cannot replay, is refused rather than partially applied.
The viewer warns when a log names a different `result_id`, source SHA,
timestamp, or track count. Python is the enforcement boundary:
`apply_curation(strict=True)` requires `source_result.result_id`, recomputes the
identity from the current result, and refuses an identity, source SHA, or track
count mismatch. A timestamp difference does not block replay when the content
identity matches.

`result_id` is deterministic and covers the result's source metadata,
analysis parameters, tracks, summary, and QC. It excludes `generated_at`, the
optional detections table, and transport-only `params.viewer`. The same
scientific result therefore keeps its identity when written with or without
detections or packaged for display. Timeline-changing viewer adaptation is
mirrored under identity-covered `qc.viewer_adaptation`; strided displays have
their own display identity, retain the original as
`params.viewer.source_result_id`, and cannot be curated or exported. A changed
coordinate or analysis parameter produces a different identity.

Because detections are excluded, a verified verdict never means that auxiliary
`intensity` or `snr` values were verified. Those fields appear only in the
curated points CSV with the limitation above; they do not appear in the
curation log or ground-truth document.

Source SHA remains a supplementary check. `generated_at` is retained for audit
history and viewer warnings, but it is not an enforcement key: the SHA
identifies the movie rather than its analysis, and the timestamp has one-second
resolution. A source SHA or track count that contradicts a matching `result_id`
is still refused because the log's own provenance fields are inconsistent.
Legacy logs without `result_id` can be inspected with `strict=False`; strict
mode does not fall back to those weaker fields.

The optional **curator** field is free text recorded in the log. It is a label,
not an identity claim; nothing verifies it.

Each operation may also carry an `author`. The viewer writes none, so its
operations belong to the curator. Code and the assistant write one on every
operation they append (§5a). Like `curator`, `author.name` is a label, not a
verified identity; `author.kind` decides how replay counts the edit (§4).

### Saving from inside Claude Science

**A download is not observable from inside a sandboxed frame, and the viewer runs
sandboxed in Claude Science.** A sandboxed iframe without `allow-downloads`
discards an `<a download>` click *silently*: nothing throws, no event fires, and
`window.frameElement` is `null` — measured identical whether downloads are
permitted or not (`viewer/src/util.js` `downloadSupport`, table in the
docstring). So the page genuinely cannot know, and until this was fixed it
announced "Curation log downloaded" over work the browser had thrown away.

What the viewer does now, per outcome:

| where it is running | what happens |
|---|---|
| a downloaded `.html`, opened from disk | file saved, says so by name |
| sandboxed, downloads permitted | file saved; unconfirmable, so it says so |
| sandboxed, downloads blocked | download refused, text offered for copying |

Inside Claude Science the connector answers the save instead: the page names a
kind and, for a table, a scope, and `mt_save_curation` writes the file beside
the result it loaded and reports the path (see `docs/CONTRACT.md` §3,
*Viewer saves*). A scoped table is named `<stem>.<table>.<scope>.csv`, for
example `run.viewer.tracks.marked.csv`, so a subset never replaces
`run.viewer.tracks.all.csv`. When the connector refuses or does not answer in
20 s, the page falls back to the routes below.

For the two unconfirmed cases a panel opens at the bottom of the viewer holding
the exact file contents, with **Copy**. Without the connector, that is the
reliable route:

1. In **File**, open **More** and press **Copy** on the **Curation log** row.
2. Paste into a Python cell and write it where the connector can read it:

```python
from pathlib import Path
Path("~/work/eb3_curation.json").expanduser().write_text(r'''<paste>''')
```

3. Replay it against the same result — §5 — and the session is durable.

Check the byte count in the panel header against the file you wrote. Copying a
4 kB log through a chat window is not something to assume worked either.

`out/e2e` artifacts opened from the filesystem take the first row and download
normally; this only bites inside the app.

---

## 4. `mtrack.curation.v1`

```jsonc
{
  "schema": "mtrack.curation.v1",
  "mtrack_version": "0.1.1",
  "created_at": "2026-07-24T20:27:22Z",     // UTC ISO-8601, seconds
  "curator": "playwright",                   // optional free string, or null

  // Which result was curated. A log is meaningless without it.
  "source_result": {
    "filename": "eb3_tirf_01.tif",
    "sha256": "…",                           // of the source movie, or null
    "result_id": "sha256:…",                  // identifies the result content
    "generated_at": "2026-07-24T20:19:00Z",  // supplementary timestamp
    "n_tracks": 53
  },

  // The record. Ordered; replay is order-dependent and deterministic.
  // Every entry carries `op` and `at`, and every entry but `new_track` carries
  // `track_id`, the track it acts on.
  "operations": [
    { "op": "reject_track",  "track_id": 0, "at": "…" },
    { "op": "restore_track", "track_id": 0, "at": "…" },
    { "op": "verify_track",  "track_id": 2, "at": "…" },
    { "op": "unverify_track","track_id": 2, "at": "…" },

    { "op": "split_track", "track_id": 1, "at_frame": 19,
      "new_track_id": 53, "at": "…" },       // points at/after at_frame move out

    { "op": "merge_tracks", "track_id": 1,
      "from_track_id": 53, "at": "…" },      // from_ is absorbed and disappears

    { "op": "delete_point", "track_id": 7, "frame": 11,
      "y_px": 89.5, "x_px": 48.0, "at": "…" },   // coordinates BEFORE deletion

    { "op": "add_point", "track_id": 9, "frame": 1,
      "y_px": 86.5319, "x_px": 30.9824,          // where the point ended up
      "raw_y_px": 84.488, "raw_x_px": 32.615,    // where the human clicked
      "snapped": true, "snap_distance_px": 2.6159,
      "point_source": "manual_snapped_to_display_pixels",
      "at": "…" },

    { "op": "move_point", "track_id": 0, "frame": 4,
      "from_y_px": 16.086, "from_x_px": 81.0215,
      "y_px": 18.0396,    "x_px": 83.9519,
      "moved_px": 3.5219, "point_source": "manual_raw", "at": "…" },

    { "op": "new_track", "new_track_id": 54, "frame": 7,  // no track_id: it
      "y_px": 40.1172, "x_px": 61.0381,                // names the track it makes
      "raw_y_px": 39.5, "raw_x_px": 60.75,
      "snapped": true, "snap_distance_px": 0.6811,
      "point_source": "manual_snapped_to_display_pixels",
      "at": "…" },

    { "op": "reject_track", "track_id": 12, "at": "…",
      "author": { "kind": "assistant", "name": "Claude" },  // optional; absent = curator, human
      "selection": { "batch": 1, "criterion": "frame_span_below",
                     "parameters": { "frames": 5 },
                     "observed": { "frame_span": 3 } } }   // optional; see below
  ],

  // Materialised view of the verdicts the operations produce. Convenience only
  // — `apply_curation` recomputes it and RAISES if the two disagree, because a
  // hand-set "verified" with no operation behind it is exactly the silent edit
  // the log exists to catch. Unreviewed tracks are omitted.
  "track_status": { "0": "rejected", "2": "verified" },

  // Derived by the viewer, never trusted by replay. Python recomputes from the
  // operations every count the operations determine.
  "summary": {
    "n_operations": 12, "n_operations_undone": 13,
    "n_tracks_before": 53, "n_tracks_after": 53,
    "n_verified": 3, "n_rejected": 1, "n_unreviewed": 49,
    "n_points_added": 1, "n_points_added_snapped": 1, "n_points_added_raw": 0,
    "n_points_moved": 1, "n_points_deleted": 1,
    "n_splits": 1, "n_merges": 1, "n_tracks_created": 1,
    "source_resolution_groundtruth_eligible": false
  }
}
```

`new_track` creates a track with one point at `frame` and names it
`new_track_id`. It carries no `track_id`; a log that gives it one is refused.
The id follows the split rule: the viewer and `add_operations` choose one above
every id the result and the log have used, and `add_operations` refuses a
requested id that the result or any earlier operation has named. Replay skips
a `new_track` whose id names a live track and records the problem. The point
carries the same fields as an `add_point` and the same bounds: `frame` inside
the movie, `y_px` and `x_px` inside the image. `n_tracks_created` counts these
operations; their points are not in `n_points_added`.

The viewer records the before/after track counts in this summary. Python's
`curation_summary()` additionally derives `point_move_px_median` and `_max`
from the operations; those are the numbers a reviewer actually wants, and the
reason before/after coordinates are in the log at all.

### Who wrote an operation

`author` is optional: `{"kind": "human" | "assistant", "name": "…"}` with
exactly those two keys. An operation without one belongs to the document
`curator`, as a human; every log written before the field existed reads that
way. Replay reads `author.kind`, because an assistant's edit is never a
person's review:

| assistant operation | effect |
|---|---|
| `verify_track` | proposal: the track stays `unreviewed` and is listed as assistant-proposed. It never becomes `verified`, and a person's verification already there stays |
| `reject_track` | the track is rejected and leaves the measurements, but stays an unconfirmed assistant rejection until a person rejects it (confirms) or restores it |
| split, merge, `add_point`, `move_point`, `delete_point` | the affected tracks are unreviewed, as after any edit, and listed as assistant-changed until a person verifies or rejects them |
| `new_track` | the created track is unreviewed and listed as assistant-changed, marked `✎?` and counted in the review strip, until a person verifies or rejects it. A person adding points to it does not confirm it |

A person's `verify_track` on a proposal verifies the track; a person's
`unverify_track` declines the proposal.

An assistant may not reverse a person's verdict. `add_operations` refuses an
assistant's `restore_track` or `verify_track` on a track a person rejected,
and an assistant's `unverify_track` or `reject_track` on a track a person
verified, whether the verdict was set earlier in the log or carried by a
reopened curated result. The assistant asks the person to make that change in
the viewer. An assistant may still withdraw its own rejection or proposal.
`add_operations` also refuses an assistant's `delete_point` on a track's last
point, because removing the track would leave nothing for a person to review;
the assistant uses `reject_track` instead.

The same rule covers two-step routes. Replay gives a merged track's rejection
to the assistant when an assistant merges a track a person rejected with one
no person rejected, or when either input carries an assistant's rejection. So
`add_operations` refuses an assistant's merge of a person-rejected track with
any track a person has not rejected. When a person makes such a merge
themselves, `add_operations` still treats the merged rejection as the
person's, and a split of the merged track keeps it on both halves. That record
lives only in the log being extended: on a curated result reopened as the
base, the merged rejection reads as the assistant's, which the assistant may
withdraw. An assistant's geometry edit or merge on a track a person verified
is accepted: the edit drops the verification, as any edit does, and the track
stays listed for a person until a person verifies or rejects it, including
after a later assistant rejection or restore. Replay does not apply any of
these checks, so a hand-written log that breaks them still loads.

`viewer/src/curate.js` replays these rules the same way, and seeds the same
pending state from a reopened curated result's `params.curation.authorship`.
`python/tests/test_viewer_authorship.py` runs the viewer's replay on logs that
`add_operations` wrote, saves them from the viewer, and requires Python's
strict `apply_curation` to accept the saved file with the same verdicts,
pending lists, summary counts, coverage block and ground truth.

`selection` records the criterion that generated a batch of verdict
operations: `batch` (1, 2, … in the log), `criterion`, `parameters`, and
`observed`, the value that met the criterion. Each generated operation is an
ordinary operation; replay does not read `selection`.

### Rejected operations

`validate_curation` rejects any schema name other than exactly
`mtrack.curation.v1`, an unknown `op`, a missing required field, and any
operation without an `at` timestamp — an undateable operation is not an audit
trail. These are hard errors: a log that was half-understood produces curated
tracks that are not the tracks the curator approved, and nothing downstream
could tell. It also refuses an `author` that is not exactly `{kind, name}` with
a known kind and a non-empty name of at most 200 characters, and a `selection`
that is not a flat object of finite JSON values. The viewer refuses the same
`author` and `selection` values when it opens a log.

Operations that are *well-formed but inapplicable* (naming a track that no
longer exists at that point in the log, splitting into an empty half, merging
overlapping tracks, creating a track under an id a live track holds) are
skipped, counted in `state.problems`, and raise the
`curation_log_inconsistent` warning flag. The viewer cannot produce these; a
hand-edited file can.

Strict replay also refuses a `track_status` map that disagrees with the
verdicts the operations produce. `strict=False` (`mtrack apply-curation
--permissive`) replays such a log, raises
`curation_log_inconsistent` naming the disagreeing tracks, and takes every
status and verdict count from the operations, never from the map.

---

## 5. Python

```python
from mtrack import io, curation
from mtrack.validate import score

result = io.read_result("tracking.json")
log    = curation.read_curation("tracking_curation.json")

curated = curation.apply_curation(result, log)      # replay
gt      = curation.to_groundtruth(result, log)      # verified tracks only
report  = score(result, gt, match_radius_px=3.0)    # score against the human
```

| function | what |
|---|---|
| `apply_curation(result, curation, drop_rejected=False, strict=True)` | replay the log; returns a new `Result` |
| `replay(result, curation)` | the working state, including `problems` |
| `read_curation` / `write_curation` | validated I/O |
| `validate_curation(doc)` | raise on anything unreplayable |
| `curation_summary(doc)` | counts, derived from the operations |
| `to_groundtruth(result, curation)` | verified tracks as a `GroundTruth` |
| `read_groundtruth` / `write_groundtruth` / `groundtruth_to_dict` | curated ground-truth I/O |
| `coverage(curated, n_frames=None)` | how much of the movie got a verdict — read before quoting precision (§6) |
| `agreement(result, curation_a, curation_b, match_radius_px=3.0)` | two curators against each other: kappa on verdicts, distance on positions (§7) |
| `add_operations(result, curation, operations, author=, at=, regions=)` | append checked operations; returns a `CurationEdit` with the new document, warnings, skipped matches and what awaits review (§5a) |
| `reject_tracks` / `verify_tracks` / `restore_tracks` / `unverify_tracks` / `split_track` / `merge_tracks` / `delete_point` / `add_point` / `move_point` / `new_track` | one-line wrappers around `add_operations` |
| `select_tracks(result, curation, criterion, regions=, **parameters)` | preview the tracks a stated criterion matches |
| `needs_review(result, curation)` | track ids whose assistant decisions await a person |

The curated `Result`:

- preserves source statistic rows for every geometry-untouched track, so a
  Verify/Reject operation cannot silently migrate a legacy or imported result
  to the current estimator. It recomputes only geometry-touched tracks, whose
  source numbers describe trajectories that no longer exist;
- preserves all declared tip/comet point measurements for unchanged points.
  Added and moved points carry null detector-derived measurements plus structured
  invalidation/source provenance in `params.curation.point_provenance`;
- lists in `params.curation.created_track_ids` every track that `new_track`
  created and that still has no tracker proposal behind it: the tail of a
  split stays in the list, and a merge with a tracked track leaves it. The key
  is present whenever the log has a `new_track`. A curated result reopened for
  another pass reads the list back;
- gains a `status` column on `track_stats`;
- serializes that status on every track, so reopening a curated result and
  beginning another pass preserves existing verified/rejected verdicts;
- carries the summary in `qc["curation"]` and the log's identity in
  `params["curation"]`;
- recomputes the complete QC block and QC-owned flags from the curated
  population rather than carrying diagnostics from trajectories that no longer
  exist;
- raises the `human_curated` info flag, so nothing downstream can quote these
  numbers without the provenance travelling with them.

The tables and the scientific aggregates deliberately have different scopes.
All proposals, including rejected tracks, stay in the tables for audit. The
default scientific `summary` and QC describe `non_rejected` tracks only
(`unreviewed + verified`). Counts for `all_proposals`, `non_rejected`, and
`verified_only` travel in both `summary.curation_scopes` and
`qc.curation_scopes`; rejected outliers cannot alter a curated headline while
remaining inspectable.

Dynamics reuses the recorded fit settings. A status-only operation preserves the
original segment table and its fitting metadata exactly because the trajectory
did not change. After a split, merge, add, delete, move, or new track, Python
reruns segmentation and replaces only the changed tracks' segments. It uses
the recorded method, marker mode, coordinate convention, penalties, thresholds,
minimum lengths, noise value, and calibration. Unchanged tracks keep their
stored segments exactly, including after inverse operations restore the
original observations. A population replay refreshes pooled diagnostics;
the summary and QC then use non-rejected tracks.

`params.curation.dynamics_provenance` lists the recomputed and preserved track
IDs and counts surviving hand-placed points on the recomputed tracks. When
one of those tracks contributes a phase measurement, the growth and event
quantities carry one curation caveat giving the track and point counts.

An older result may lack a required setting, and a manually placed point may
lack the tip coordinate used by the original fit. If replay cannot reproduce
the fitting convention, Python withholds segments and phase quantities, records
`dynamics.status = "stale_after_geometry_curation"`, sets
`params.measurement_contract.dynamics_status` to `withheld`, and raises
`dynamics_stale_after_curation` with one sentence naming what is missing.
Python never refits the old phase bounds as if they were changepoints in the
edited trajectory.

`drop_rejected=False` is the default: a rejected track stays in the result
carrying `status == "rejected"`. Deleting it by default would make the rejection
unauditable, which is the one thing this module exists to prevent.

---

## 5a. Writing operations from code

The viewer is not the only writer. `add_operations` appends operations from a
Python cell or from the assistant, and `python -m mtrack.curation add-ops`
(`docs/CONTRACT.md` §4.1) does the same from the command line. Each operation
is checked against the log replayed up to that point, with the viewer's rules.
The call appends every operation or none, and never changes an earlier
operation.

```python
from mtrack import curation, io

result = io.read_result("tracking.json")
log = curation.read_curation("tracking_curation.json")
# or: log = curation.new_curation(result, curator="Jane Doe")
edit = curation.add_operations(result, log, [
    {"op": "reject_track", "track_id": 3},
    {"op": "reject_track", "track_id": 7},
    {"op": "merge_tracks", "track_id": 9, "from_track_id": 4},
], author={"kind": "assistant", "name": "Claude"})
edit.warnings        # the viewer's merge plausibility warnings
edit.review          # tracks a person still has to confirm
curation.write_curation(edit.document, "tracking_curation_2.json")
```

The API writes the fields a person never types: coordinates before a move or
deletion, `point_source: "manual_raw"`, `at` and `author`. A request that sets
them is refused. An assistant-placed point is therefore recorded as unsnapped
(`manual_raw`), and ground-truth export refuses it as it refuses any raw
placement.

On a region-restricted result (`params.roi`), `add_operations` refuses a
`new_track`, `add_point` or `move_point` whose coordinate lies outside the
region, for either author kind; the region's boundary counts as inside. The
result describes only the region, so a point outside it would add what the
analysis excluded. The viewer refuses the same points (§2, "Points on a
region-restricted result").

A missed comet is created with `new_track` and extended with `add_point`:

```python
edit = curation.add_operations(result, log, [
    {"op": "new_track", "new_track_id": 54, "frame": 7, "y_px": 40.1, "x_px": 61.0},
    {"op": "add_point", "track_id": 54, "frame": 8, "y_px": 40.6, "x_px": 62.9},
])
# or curation.new_track(result, log, 7, 40.1, 61.0); omit new_track_id to take the next free id
```

The assistant passes `new_track` only with pixel coordinates a person gave it.
Its track stays a proposal that a person verifies or rejects in the viewer.

Selections turn a stated criterion into explicit operations. `select_tracks`
previews; passing its `select` object back applies exactly the previewed
tracks, and the call is refused if the log has changed what they match:

```python
preview = curation.select_tracks(result, log, "frame_span_below", frames=5)
edit = curation.add_operations(
    result, log, [{"op": "reject_track", "select": preview["select"]}],
    author={"kind": "assistant", "name": "Claude"},
)
```

Criteria: `frame_span_below` (`frames`), `n_points_below` (`points`, gap
points included), `qc_track_list` (`check`: `path_speed_unreliable_track_ids`
or `high_path_inflation_track_ids`), and `region_membership` (`membership`:
`inside`, `outside` or `crossing_or_mixed`, optional `region_ids`, with the
`mtrack.regions.v1` report as `regions=`). The QC and region criteria describe
tracks as the tracker produced them, so they skip a track whose geometry the
log changed. An assistant's selection also skips a track a person already
judged (section 4 lists the explicit requests refused for the same
reason). A person cannot verify by selection: a criterion does not review a
track.

---

## 6. Ground truth from curation

`to_groundtruth` keeps **verified tracks only**. Including unreviewed tracks
would score a tracker against a subset of its own untouched output and inflate
the reported performance.

Verified means verified by a person. An assistant's proposal, and a track an
assistant changed that no person has verified since, stay out; `to_groundtruth`
reports how many it left out (`n_assistant_proposed_excluded`,
`n_assistant_changed_excluded`), and the exported `provenance.curation.authorship`
lists their ids. The coverage block then counts human verdicts only
(`verdict_population: "human_verdicts"`).

It also refuses a log containing display-derived added or moved points,
including the points of a created track. Save
that log as an audit artifact; it becomes source-resolution ground truth only
after relocalisation against lossless, full-resolution source-intensity pixels.
Status review, rejection, splitting, merging and deletion do not create a new
display-derived coordinate and remain exportable.

The emitted document is `mtrack.groundtruth.v1` in the minimal shape of
`docs/CONTRACT.md` §4, plus:

- `gt_position: "as_recorded"` — the curated **observable** comet position,
  which is the convention `validate.score` scores against by default;
- `provenance: { kind: "manual_curation", curation: {…} }`;
- `seed`: the viewer emits `null`; Python's producer emits `-1`, and
  `read_groundtruth` normalises either to `GroundTruth.seed == -1` — there is no
  seed behind a human's judgement;
- an optional `"gap": true` on any point the linker interpolated rather than
  detected, since a human affirmed the trajectory, not the measurement;
- a `source` block with the result's own `pixel_size_um` and
  `frame_interval_s`. `calibration_source` is `assumed` unless both axes are
  known, and `pixel_size_calibration_source` and
  `frame_interval_calibration_source` are copied when the result records them.

### Coverage — read this before quoting precision

Every curated ground truth carries a `coverage` block, because the difference
between a ground truth and a spot check changes what the scores mean:

```jsonc
"coverage": {
  "complete": false,                     // does every track carry a verdict?
  "n_tracks_curated": 53,
  "n_verified": 3, "n_rejected": 1, "n_unreviewed": 49,
  "movie_frame_range": [0, 59],
  "fully_reviewed_frames": [[0, 11]],    // ranges where NO track is unreviewed
  "fully_reviewed_frame_count": 12,
  "note": "…"                            // generated, not hand-written
}
```

**Partial curation supports recall but not precision.** Every truth point is a
reviewed observation, so recall and target effectiveness remain valid. An
unmatched prediction may be a false positive or an unreviewed comet. The score
cannot distinguish them, so precision from a partially curated movie includes
curation coverage error.

`fully_reviewed_frames` lists the frame ranges in which *every* surviving track
carries a verdict. That is exactly the region over which precision is an error
rate. Restrict scoring to it, or decline to quote precision without it. A frame
with no tracks at all counts as reviewed — vacuously, and correctly: there are
no unjudged predictions there either.

This is computed, not written by hand, in both `mtrack.curation.coverage()` and
`viewer/src/curate.js`.
`test_viewer_groundtruth_provenance_survives_python_round_trip` pins the
viewer's exact nested curation provenance against Python's reader/writer round
trip. `python/tests/test_viewer_authorship.py` compares the two coverage blocks
for the same log, including `verdict_population` and the note's last sentence;
`test_coverage_survives_the_json_round_trip` covers only Python's own
producer/reader round trip. A file with no `coverage` block predates it and
reads back as `None` — **unknown coverage, not a clean bill of health.**

**The `peak_*` / `centroid_* `/ `tip_*` columns the simulator emits are
deliberately absent.** A human clicking a comet head has not measured a plus
end. Copying the same coordinate into `tip_*` would manufacture a claim about a
quantity no diffraction-limited measurement can reach — and the offset is real,
a stable −0.75 px along the growth axis (`docs/CONTRACT.md` §1). Scoring a
curated file with `position="tip"` therefore raises, which is the correct
outcome rather than a silently wrong number.

### Reading it back

Use `mtrack.curation.read_groundtruth`, **not** `mtrack.synth.read_groundtruth`.
The synth reader is stricter than the contract documents: it requires the
simulator's extra position columns, which no human curator can supply. See
§8.

### The round trip

`python/tests/test_curation.py::test_curated_groundtruth_scores_the_original_result`
is the acceptance test for this whole feature. A human verifies three tracks,
rejects one, and corrects a single point by a known 2.0 px; the exported ground
truth is then scored against the *original, uncurated* result. It recovers
exactly the correction that was made — one point off by 2.0 px, the other 35
exact — and charges the tracker for the rejected track in both precision and
track purity.

That last part is worth understanding before you read a real report: **scoring
against a partially curated movie is not scoring against a complete ground
truth.** Verify 3 of 53 tracks and 50 unverified predictions have nothing to
match, so precision and MOTA collapse. Recall and target effectiveness stay
meaningful. For a headline number, curate every track in the field.

---

## 7. What the curated numbers are not

- **Independent of the tracker proposal.** Curation starts from the tracker's
  output. A curator can add a comet the tracker missed with `a`
  (`new_track`), but a reviewed proposal set is still not a frame-exhaustive
  annotation unless the curator traced every visible comet, and nothing in the
  log shows whether they did. A created track's points come from display
  pixels, so ground-truth export refuses a log that has one (§6). Curated
  truth therefore measures correctable proposal error, not frame-exhaustive
  recall.
- **Complete because every proposal has a verdict.** Proposal-complete review
  says that every proposed track was reviewed. It does not say that every
  visible comet was annotated.
- **A substitute for independent review.** Keep each curator's log separate and
  report review coverage and disagreement. The `human_curated` flag records the
  origin; it does not establish completeness or agreement.

### Inter-curator agreement

```python
r = curation.agreement(result, log_alice, log_bob)
r["verdicts"]["cohen_kappa"]           # do they agree about which tracks are real
r["positions"]["median_distance_px"]   # how far apart are the points they kept
```

Two questions, answered separately because they fail independently.

**Verdicts.** The full label matrix, plus **Cohen's kappa** over the tracks both
curators rated. Kappa rather than raw agreement, because raw agreement is
inflated by whatever both find easy: two people who accept 95% of tracks agree
90% of the time by luck. `unreviewed` stays in the matrix and out of the kappa —
it is the absence of a verdict, not a third verdict, and folding it in would mix
*we disagree* with *one of us stopped early*.

Two readings look like bugs and are not, so the report explains itself in
`kappa_note`:

| you see | it means |
|---|---|
| kappa `NaN`, raw agreement 1.000 | both used one label throughout. Expected agreement is 1, so kappa is 0/0 and does not measure discrimination. |
| kappa 0.000, raw agreement 0.750 | one curator never rejected anything. With no marginal variance on one side, expected agreement is as high as observed. |

Neither is a reason to quote raw agreement instead. They are reasons to curate
some of the other verdict before quoting anything.

**Positions.** Points matched frame by frame within `match_radius_px`, **not by
track id** — a split invents an id and a merge consumes one, and two curators
who split different tracks can both mint id 20 for different objects
(`n_tracks_structurally_changed` reports how many ids that excluded from the
verdict comparison). Points only one curator kept are counted in
`n_points_only_a` / `n_points_only_b`, never averaged into the distance: a point
the other never placed is a disagreement about *existence*, and folding it into a
median would hide it.

Restricted to the frames **both** curators finished — the intersection of the two
`fully_reviewed_frames` ranges, in `scope_frame_ranges`. Outside it, an unmatched
point may simply be a comet one of them had not reached, and scoring that as
disagreement measures pace rather than judgement. If they finished no frame in
common the report says so and compares nothing, which is the correct answer.

The number that matters: a ground truth two curators place 2 px apart cannot
support a 100 nm accuracy claim, however well a tracker scores against it.

---

## 8. Known friction

1. **Curated ground truth carries no per-point uncertainty.** Every verified
   point is treated as exact. A curator's own localisation error is real and
   differs between a snapped point and a raw one; `snap_distance_px` in the log
   is the only trace of it, and the ground-truth document does not carry it.

2. **Standalone HTML may need copy-out when downloads are blocked.** Inside
   Claude Science, the viewer sends a typed save event to the MCP App bridge.
   The bridge calls `mt_save_curation`, which validates the payload and writes
   a fixed sibling file beside the source bundle: curation JSON, ground-truth
   JSON, or one of the four Export-tab tables named by its scope, such as
   `run.viewer.points.non_rejected.csv`. The original unscoped names remain for
   older pages.

   A standalone exported HTML file has no connector host. It first attempts a
   normal browser download and keeps the complete text available for copying
   when the embedding sandbox blocks that download.

### Fixed

These corrected defects remain listed because their regression tests define
parts of the supported workflow.

- **The viewer did not read `author`.** It showed an assistant's proposal as
  verified, saved it in `track_status` as verified, and Python's strict replay
  refused the re-saved log. The viewer now replays authorship as Python does
  (§4); `python/tests/test_viewer_authorship.py` and
  `viewer/assistant-review-check.mjs` hold the two together.

- **`validate_curation` accepted logs that could not be replayed.** A
  `reject_track` with `"track_id": "not-an-int"` now fails validation with the
  whole-number error before replay starts; ids and frames must be JavaScript-safe
  whole numbers (absolute value ≤ 2^53−1), coordinates must be finite numbers,
  and every operation must be dateable. The viewer also rejects unsafe JSON
  keys, custom prototypes, lone Unicode surrogates, and documents over its
  depth/entry/string budgets before replay.
- **`mtrack.synth.read_groundtruth` could not read a curated ground truth**, the
  obvious call after following this document to the end. It raised `KeyError:
  ['peak_y_px', …] not in index`, because a simulator writes per-point
  `peak_*`/`centroid_*`/`tip_*`/`length_um`/`speed_um_min` and a human curator
  cannot. It now dispatches on which keys the file actually carries.
- **`import mtrack; mtrack.curation` raised `AttributeError`** — two modules were
  missing from `_SUBMODULES`, `curation` and `datasets`. `from mtrack import
  curation` worked — and that is the form every doc and test happened to use, so
  nothing noticed; nothing tested the package surface at all.
  `python/tests/test_package.py` now enumerates the directory, and on its first
  run it found `datasets`, the registry behind `docs/DATA_WORKFLOW.md` §1.
- **`viewer/build.mjs` silently mis-handled a wrapped `import`.** The regex is
  per-line, so a multi-line statement was neither stripped nor followed: the
  build reported success and the page died at load. It is now rejected by file
  and line number.
- **Inter-curator agreement was not computed.** `curation.agreement` now does it
  (§7). The pieces existed; what was missing was the two things easy to get
  wrong — comparing verdicts by track id across logs that split or merged, and
  counting a curator's unfinished frames as disagreement.

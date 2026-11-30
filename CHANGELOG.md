# Changelog

All notable changes are recorded here. The project follows semantic versioning.

## 0.1.1

The first public release. mtrack:

- Saves marks for named and unnamed results, and opens new saved marks in the
  live viewer with protection for unsaved edits and concurrent saves.
- Measures microtubule growth and dynamics in time-lapse movies. It detects
  comets frame by frame, links them into tracks, splits each track into growth
  segments, the stretches where the comet moves steadily forward, and reports
  their median speed with a verdict on whether you can quote it.
- Reports the comet disappearance rate, compares conditions with a 95%
  confidence interval, and divides a cell into regions with a rate for each.
- Surveys every plane of a z-stack, tracks the planes with the most comets
  side by side, and turns the whole stack in 3D.
- Measures kymographs along a line you draw or a track you name, including in
  movies of fluorescent tubulin.
- Opens an offline viewer for each result: play the movie, check a track, and
  join, split or reject tracks; the numbers and the methods paragraph follow
  your edits. **Copy for chat** sends a point, box or line you mark to your
  assistant, and `mt_look` shows close-ups of a spot or a track. Save marks
  to reopen them on the same movie. In Results, **Why?** opens the QC
  evidence when a run withholds its growth rate.
- Puts many movies on one gallery page, with every track coloured on one
  growth-speed scale.
- Writes a folder that opens in ImageJ or Fiji with the movie, the tracks and a
  TrackMate file, and a macro that turns a z-stack in 3D. Selections saved in
  Fiji come back as marks.
- Writes a methods paragraph, CSV tables and a JSON record of the run.
- Runs from an assistant through its `mt_*` tools (Claude Science, Claude
  Code, Codex or another MCP host), or from the `mtrack` command line and the
  Python package, on the CPU. `node scripts/setup_codex.mjs --check` checks
  that a registered Codex server answers.
- Reads TIFF, OME-TIFF, `.stk`, `.lsm` and `.npy` stacks, and `.nd2`, `.czi`,
  `.lif`, `.oib` and `.oif` files with the readers that
  `python -m pip install -e 'python[microscope]'` adds; `.czi`, `.lif`, `.oib`
  and `.oif` need Python 3.12 or newer. A file of several images needs `series`.
- Reads the pixel size and frame interval from the file, and takes a frame
  interval from per-frame time stamps only when they keep a steady clock.

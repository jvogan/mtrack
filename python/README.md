# mtrack

`mtrack` measures microtubule growth and dynamics in time-lapse movies. It
runs on the CPU and tracks point markers, such as the EB1 and EB3 comets at
growing ends. It also gives sampled-intensity kymographs, deterministic JSON
records, explicit calibration provenance, synthetic ground truth, and
self-contained tracking and kymograph viewers.

Supported platforms are macOS and Linux on Python 3.10 or later. Windows is not
currently supported.

From the root of a checkout of the repository, install the source (the steps
are in [docs/INSTALL.md](https://github.com/jvogan/mtrack/blob/main/docs/INSTALL.md)):

```bash
python -m pip install -e 'python[microscope]'
```

`[microscope]` adds the readers for `.nd2`, `.czi`, `.lif`, `.oib` and `.oif`.
Once a release is on PyPI, this installs it instead:

```bash
python -m pip install mtrack
```

Then run the quick start:

```bash
mtrack synth --preset easy --output-dir mtrack-example
```

That zero-data quick start writes a synthetic movie, its known ground truth,
the tracking result, a viewer bundle, and a machine-readable round-trip report
under `mtrack-example/`. To analyse an acquisition instead:

```bash
mtrack track /path/to/movie.tif --output movie.mtrack.json
```

Create a manual-line kymograph record and its offline review page:

```bash
mtrack kymograph movie.tif \
  --mode line --line-yx '20,10;20,80' --marker-mode lattice \
  --pixel-size-um 0.107 --frame-interval-s 2 \
  --output kymograph.json --html-output kymograph.html
```

Open `kymograph.html`, review the ROI, enter segment endpoints, and export the
review JSON. Apply that review in Python before using its measurements:

```bash
mtrack kymograph-apply-review kymograph.json kymograph.review.json \
  --output kymograph.reviewed.json --csv kymograph.measurements.csv \
  --html-output kymograph.reviewed.html
```

The browser shows previews. Python checks the source and intensity identities
and recomputes the authoritative endpoint rates. Comet-labelled kymographs
support growth or unclassified segments; they do not establish pause or
shrinkage. The corresponding Python entry points are
`build_kymograph_document`, `write_kymograph_html`,
`apply_kymograph_review`, and `write_kymograph_measurements_csv`.

## Optional extras

The default install reads TIFF and `.npy` stacks and links with the built-in LAP
linkers. Four capabilities are deliberately left out of it, because none is
needed for that path and each adds a dependency:

| Extra | What it unlocks | Install |
|---|---|---|
| `microscope` | Reading the microscope files `.nd2`, `.czi`, `.lif`, `.oib`, `.oif` and `.lsm` with BSD-3-Clause readers, imported only when such a file is opened. `.lsm` needs none: tifffile reads it. Without the reader, `load_movie()` raises a `ValueError` that gives the reader's own install line. | `python -m pip install -e './python[microscope]'` |
| `video` | Reading a compressed video container — `.mp4`, `.avi`, `.mov`, `.mkv`, `.m4v`, `.wmv`. `imageio` ships no video codec of its own, so `load_movie()` raises a `RuntimeError` on those suffixes until a backend is present. | `python -m pip install -e './python[video]'` |
| `trackpy` | The `method="trackpy"` linking backend, an independent cross-check on the default linkers. `link(..., method="trackpy")` raises `ImportError` without it. | `python -m pip install -e './python[trackpy]'` |
| `synthmt-validation` | Decoding the 29 MB Parquet real-IRM validation fixture for the optional SynthMT filament benchmark. Normal tracking and kymographs do not need `pyarrow`. | `python -m pip install -e './python[synthmt-validation]'` |

Video and trackpy together:
`python -m pip install -e './python[video,trackpy]'`.

When the acquisition software can export TIFF, use that instead of video:
compression discards the 16-bit intensities the detector works from.

The `imageio-ffmpeg` wrapper that the `video` extra installs is BSD-2-Clause,
but its wheel bundles a prebuilt FFmpeg binary built `--enable-gpl`, which makes
that binary **GPL-2.0-or-later**. It is separately licensed and is not covered
by mtrack's own licence. mtrack does not link it: imageio-ffmpeg runs it as a
separate process.

Physical quantities are emitted only when their required positive, finite
calibration axes are available: time for durations, space for distances, and
both for rates. Unavailable result fields are JSON `null` / DataFrame `NaN`,
never fallback-derived numbers under physical-unit names, and the result
carries `no_calibration`. In the point-tracking workflow, EB-comet
disappearance is not equivalent to a directly observed catastrophe:
comet-derived results carry an explicit `segments_from_comets` limitation and
report two operational estimates of catastrophe frequency (`upper` and `lower`),
not a point estimate or a bound. Comet kymographs do not emit them.

The full scientific definitions, validation results, viewer, Claude plugin, and
worked examples are maintained in
[the project repository](https://github.com/jvogan/mtrack). The Python
distribution ships the analysis core and its verified metadata registry but
downloads no microscopy movies during installation. Dataset licence gates
remain active when data is fetched.

Licensed under MIT. Dataset and figure licences are independent of the
software licence.

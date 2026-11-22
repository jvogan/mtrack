# Test data manifest

> **The machine-readable catalogue is `data/registry.json`**, and it is the
> source of truth: URLs, observed byte counts, SHA-256s, licence tiers,
> calibration and ground-truth locations, validated by
> `python/tests/test_datasets.py`. `scripts/fetch_test_data.sh` reads it, and
> `docs/DATA_WORKFLOW.md` explains how to add a dataset, what each licence tier
> permits, and the curation → ground-truth → benchmark loop.
>
> This file describes the most important entries. Where the two disagree, the
> registry holds — it is tested. The registry also carries the ISBI 2012
> MICROTUBULE scenario with its annotation, which this file does not describe.

Movies are not committed — they are large, and several carry non-commercial
terms. This file records **where to fetch them and what you get**, so the fixture
set is reproducible without bloating the repository.

Each entry quotes the HTTP status and byte count observed when its URL was
fetched or range-probed, and says so when the file was not downloaded in full.
Full provenance and licences: `research/DATA.md`.

Fetch the standard permissive fixtures with:

```bash
bash scripts/fetch_test_data.sh --all-permissive
```

---

## Licence tiers — check before you commit anything

| Tier | Files | Rule |
|---|---|---|
| **Public Domain / CC0 / CC-BY** | `cil_40366_eb1.tif`, `1a_MTs.tif`, `eb3_timelapse.tif`, LLC-PK1 stacks | safe to vendor; credit CIL as a courtesy and attribute CC-BY data |
| **CC-BY-NC-SA / CC-BY-NC / publisher non-commercial** | the two JCB deposits, `ssbd_11740_eb1.tif`, `REAL.zip` (its EB1 movie) | **gitignored only** — never commit, non-commercial |
| **not stated** | `FakeTracks.tif`, Cell Tracking Challenge | do not assume; treat as all-rights-reserved |

`.gitignore` already excludes `data/*` and every `*.tif`/`*.stk`, so the default
is safe. Do not add exceptions without checking the tier above.

---

## 1. Real EB-comet data with reference tracks

**`REAL.zip`** holds EB1-GFP images from Movie 2 of Mimori-Kiyosue et al.,
Curr Biol 2000 (doi:10.1016/S0960-9822(00)00600-X), under the publisher's
non-commercial user licence. The TrackMate output in Zenodo 14043236 is
CC BY 4.0. The archive is **12,137,710 bytes** (HTTP 200). Fetch the EB1
entries with `--allow-noncommercial` and keep the movie in ignored data folders.

```bash
curl -L -o data/REAL.zip \
  'https://zenodo.org/api/records/14043236/files/REAL.zip/content'
```

68 TIFFs (34 train / 34 test), 288×352, 8-bit, plus `_Tracks.xml` per split —
**419 tracks / 1675 detections** (train), **399 / 1477** (test). Track lengths
median 3 frames, so this is a hard short-track dataset.

Carries **no calibration metadata at all** (its ImageDescription is a bare
tifffile JSON shape tag), which makes it the natural exercise for the
`calibration_source: "assumed"` path.

Use these TrackMate outputs for agreement checks. The simulator provides
known tracks for scoring accuracy.

## 2. Static microtubules in TIRF

**`1a_MTs.tif`** — 640 nm microtubule channel of a single-molecule TIRF assay. **CC0**, DOI
`10.6019/S-BIAD2078`. Verified `HTTP 302 → 200`, **530,222 bytes**.

```bash
curl -L -o data/1a_MTs.tif \
  'https://www.ebi.ac.uk/biostudies/files/S-BIAD2078/1a_MTs.tif'
```

One 512 × 512 px, 16-bit frame with a MetaMorph `<MetaData>` XML description.
It records a 50 ms exposure. The companion 488 nm channel records single
molecules on static microtubules.

## 3. Headline real-data demo and negative control

**`eb3_timelapse.tif`** — EB3-GFP with nocodazole added midway. **The cell type
is not stated at source**, and neither is the nocodazole dose; the deposit names
a cell type for its other files and not for this one, so any cell-type label
here would be assumed rather than sourced. **CC-BY-4.0**, DOI
`10.5281/zenodo.4501412`. The deposit is titled
“Example data from timelapse fluorescence imaging experiments”; its file key is
`EB3-timelapse.tif`, while the local registered filename uses underscores.
Verified **33,396,000 bytes**, with matching Zenodo/local MD5
`702fe9cb9d35a99550d4fa4a730fc98c` and local SHA-256
`4bd3f89107c9687d4584af1fb64ba726ffe6d3e9ff8f0f102626ef84adaeae82`.

```bash
curl -L -o data/eb3_timelapse.tif \
  'https://zenodo.org/api/records/4501412/files/EB3-timelapse.tif/content'
```

`mtrack.io.load_movie` reads **127 × 512 × 512**, 8-bit, and recovers both
calibration values from embedded metadata: **0.26666673777779676 µm/px** and
**10.000061988830566 s/frame**. The authoritative machine-readable entry is
`zenodo-4501412-eb3-timelapse` in `data/registry.json`. At about 32 MiB it is
not tagged `heavy`, so the normal all-permissive fetch includes the headline
demo.

**`cil_40366_eb1.tif`** — GFP-EB1 in LLC-PK1 pig kidney epithelial cells,
recorded by spinning-disk confocal microscopy. **Public Domain**, DOI
`10.7295/W9CIL40366`; CIL requests credit as a scientific courtesy, not as a
condition of reuse. **Downloaded in full** through `datasets.fetch` and
hash-verified: **62,400,000 bytes**, SHA-256
`3694d9feaaa611aa12669eab50a125745742b248247e67ea702f8db252cdac04`.
`test_cil_40366_matches_its_registered_bytes_and_sha256` checks a local copy
against both and skips when the file is absent.

```bash
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch cil-40366-eb1
```

The big-endian, uncompressed OME-TIFF contains **93 × 515 × 650** `uint16`
pixels with correctly declared `TYX` axes. Its calibration is deliberately
asymmetric: the CIL record states **2 s/frame**, but its Pixel Size field is
present and empty and the file supplies neither spatial nor temporal
calibration. The registry therefore records `frame_interval_s: 2.0` and
`pixel_size_um: null`. The verified interval supports temporal-only descriptors
such as durations and pixel-per-second speeds. Physical speeds are null and
dynamics are skipped because the spatial scale is unknown. It is not tagged
`heavy`, so the normal all-permissive fetch includes this best-licensed real
comet movie.

## 4. Loader traps — fetch when hardening `io.py`

**LLC-PK1 mEmerald-EB3** — CC-BY-4.0, DOI `10.5281/zenodo.6850280`. Verified
`HTTP 200`, **70,590,287 bytes** (apoptotic). The separate healthy-cell
acquisition is 220,472,787 bytes; both carry the same calibration traps.

```bash
curl -L -o data/llcpk1_apoptotic.tif \
  'https://zenodo.org/api/records/6850280/files/Apoptotic%20LLC-PK1%20cell%20expressing%20mEmerald-EB3.tif/content'

curl -L -o data/llcpk1_live.tif \
  'https://zenodo.org/api/records/6850280/files/Live%20LLC-PK1%20cells%20expressing%20mEmerald-EB3.tif/content'
```

**Three traps in one file**: 167 timepoints declared as `slices` (Z) not
`frames` (T); spatial `unit=inch`; and no frame-interval field. The true 43 nm
pixel size and 2 s interval exist **only in the deposit prose**. A loader
trusting the header gets the scale wrong by ~2000×, so mtrack treats
`unit=inch` as uncalibrated and bounds-checks parsed pixel sizes. The healthy
file is 167 × 1100 × 1200 `uint8`, with the same ImageJ Z/slices, inch-unit,
and missing-frame-interval traps. It is not the same acquisition as the
167 × 650 × 650 apoptotic file.

**`ssbd_11740_eb1.tif`** — Venus-EB1 in Eph4 mouse epithelial cells, alongside
mCherry-ZO-1. Range-verified `HTTP 206`, **155,203,007 bytes**. A complete
copy has that byte count and SHA-256
`5318adec997973beafc6159c7fa50d1c8f4d33b458bdf50a5add2663f483aa47`, pinned on
2026-11-13 from that one copy: trust on first use.

**Licence: conflicting, tiered to the restrictive reading.** SSBD states two
different licences for this one deposit — the database project page says
`CC BY`, and the repository page for the same title and data says
`CC BY-NC 4.0`. The site-wide notice defers to per-page terms. Both readings
permit non-commercial research use, so `noncommercial` is the floor they agree
on and that is the registered tier: **gitignored only, no commercial use**, and
it needs `--allow-noncommercial` to fetch at all.

```bash
PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch \
  ssbd-11740-venus-eb1 --allow-noncommercial
```

This file also stores time as `slices=`, across two channels:
74 uncompressed 1024×1024 `uint16` IFDs declare `channels=2 slices=37` and no
`frames=` key, meaning **37 timepoints × 2 channels**. The registered analysis
channel is zero-based channel 1, source channel 2, which carries Venus-EB1;
source channel 1 carries mCherry-ZO-1. Spatial calibration is **0.04 µm/px**
in-file and the dataset page states **3 s/frame**. With no ground truth and a
size of about 148 MiB, it is tagged `heavy`, so bulk permissive fetching
requires `--heavy`; fetching it by ID still works directly.

**MetaMorph single-IFD** — CC-BY-**NC**-SA, so **gitignored only**:

```bash
curl -L -o data/jcb_fig1e.zip \
  'https://www.ebi.ac.uk/biostudies/files/S-JCBD-201412075/u/jcb/S-JCBD-201412075/Figure%201%20-%20E-628573.zip'
```

EB3-mCherry, 250×250, ~25 planes **all in a single IFD**. A loader walking the
IFD chain reports 1 frame and silently discards the movie.
`test_frame_count_comes_from_the_series_not_the_page_count` guards this.

## Two fetching gotchas

**BioStudies**: the path must repeat `u/jcb/<ACCESSION>/` after
`/files/<ACCESSION>/`. Omit it and you get **HTTP 200** whose body is a
14,750-byte HTML error page. **Sniff content, don't trust the status code.**

**figshare**: `curl -I` returns **403** because the S3 presigned redirect
rejects HEAD. Use `curl -r 0-99` and expect **206**. That 403 is not a dead link.

## Dead — do not retry

`bioimageanalysis.org/track` (the ISBI Particle Tracking Challenge host) is
**404**; the working re-host is Zenodo record `14043236`. **Dryad is entirely
browser-only** — its API returns 401 for both HEAD and ranged GET, which blocks
two otherwise-useful CC0 microtubule datasets.

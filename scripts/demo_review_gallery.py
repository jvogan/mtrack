#!/usr/bin/env python
"""Build the committed review-gallery demo from simulated data only.

The script simulates six EB-comet movies from the ``mtrack.synth`` presets
(fixed seeds) and one small three-plane z stack, tracks each with explicit
parameters, and writes the tiled review page, a manifest and a README into
``examples/demo/review-gallery/``. Nothing is downloaded and no model runs.

    PYTHONPATH=python/src .venv/bin/python scripts/demo_review_gallery.py

``python/tests/test_gallery.py`` checks the committed directory against the
manifest and, on the recording stack, against a fresh build.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

import numpy as np
from scipy import ndimage as ndi

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "python" / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "python" / "src"))

import mtrack  # noqa: E402
from mtrack import gallery, synth  # noqa: E402
from mtrack._provenance import execution_receipt  # noqa: E402

DEFAULT_OUT = REPO / "examples" / "demo" / "review-gallery"
HTML_NAME = "review-gallery.html"
README_NAME = "README.md"
MANIFEST_NAME = "manifest.json"
REPRODUCE = "PYTHONPATH=python/src .venv/bin/python scripts/demo_review_gallery.py"
TITLE = "Simulated EB comets: six presets and one z stack"
THEME = "light"
PAGE = {"max_tile_px": 144, "max_frames": 60, "quality": 60, "max_bytes_mb": 3.2}

# Every detector choice is explicit, so a change to mtrack's defaults does not
# silently change this demo. The linking distance is the exception: it is left
# to mtrack's automatic rule, as in a user's run. A fixed 5 px was shorter than
# one frame's travel of the faster comets at 2 s per frame, so it cut their
# tracks and the growth rate of most movies here was withheld for that reason.
TRACKING: dict[str, Any] = {
    "method": "dog", "auto_params": False, "sigma_px": 1.3, "threshold_snr": 5.0,
    "min_separation_px": 2.4, "edge_margin_px": 2.4, "background": "gaussian",
    "background_radius_px": 15.0, "bleach": "none", "correct_drift": False,
    "link_method": "lap_motion", "max_gap_frames": 2,
    "min_track_length_frames": 5, "comet_mode": True, "coordinate_source": "centroid",
}

# One movie per preset. Overrides keep the page small and give the tiles the
# cases a reviewer has to handle: a different frame interval, a shorter movie,
# a movie longer than the preview keeps (so the tile shows every 2nd frame),
# and a movie whose calibration is unknown.
MOVIES: list[dict[str, Any]] = [
    {"label": "easy", "preset": "easy", "overrides": {"n_frames": 60},
     "case": "sparse, bright comets"},
    {"label": "realistic TIRF, 1 s frames", "preset": "realistic_tirf",
     "overrides": {"n_frames": 60, "frame_interval_s": 1.0},
     "case": "a 1 s frame interval where the others use 2 s"},
    {"label": "crowded", "preset": "crowded", "overrides": {},
     "case": "90 comets in 256 x 256 px; 120 frames, so the preview keeps every 2nd frame"},
    {"label": "low SNR", "preset": "low_snr", "overrides": {"n_frames": 60},
     "case": "SNR 2.5, where detection loses comets"},
    {"label": "drifting, 45 frames", "preset": "drifting", "overrides": {"n_frames": 45},
     "case": "stage drift; shorter than the others, so it reads ended first"},
    {"label": "bleaching, no calibration", "preset": "bleaching",
     "overrides": {"n_frames": 60}, "drop_calibration": True,
     "case": "photobleaching, loaded without calibration, so rates are in px/frame"},
]
GROUP = "Six synth presets"

ZSTACK: dict[str, Any] = {
    "label": "Simulated z stack",
    "preset": "easy",
    "overrides": {"n_frames": 40, "height_px": 128, "width_px": 128, "seed": 7},
    # Plane 1 is in focus; planes 0 and 2 are dimmer and blurred, as a defocused
    # plane would be. Each plane gets its own Poisson noise.
    "plane_gain": [0.55, 1.0, 0.7],
    "plane_blur_px": [1.6, 0.0, 1.1],
    "noise_seed": 17,
    "pixel_size_um": 0.107,
    "frame_interval_s": 2.0,
}


def simulated_zstack() -> np.ndarray:
    """A TZYX float32 stack: three defocus planes of one simulated movie."""
    params = synth.preset_params(ZSTACK["preset"])
    _movie, _truth, clean = synth.simulate_with_clean(params, **ZSTACK["overrides"])
    background = float(params.background_photons)
    signal = np.clip(clean - background, 0.0, None)
    rng = np.random.default_rng(ZSTACK["noise_seed"])
    planes = []
    for gain, blur in zip(ZSTACK["plane_gain"], ZSTACK["plane_blur_px"]):
        layer = signal if blur == 0 else ndi.gaussian_filter(signal, (0, blur, blur))
        photons = rng.poisson(background + gain * layer).astype(np.float64)
        planes.append(photons * float(params.gain_adu_per_e) + float(params.offset_adu))
    return np.stack(planes, axis=1).astype(np.float32)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _payload(html: str) -> dict[str, Any]:
    match = re.search(r'<script id="mtrack-gallery-data" type="application/json">(.*?)</script>', html, re.S)
    if match is None:
        raise RuntimeError("the written page carries no gallery data")
    return json.loads(match.group(1))


def _readme(entries: list[dict[str, Any]], size: int) -> str:
    rows = "\n".join(
        f"| {e['label']} | {e['case']} | {e['n_tracks']} | {e['verdict']} | "
        f"{', '.join(e['warn_flags']) or 'none'} |"
        for e in entries
    )
    return f"""# Review-gallery demo (simulated)

This directory holds a tiled review page built only from simulated data. Open
[`{HTML_NAME}`]({HTML_NAME}) in a browser. The page is one self-contained file
of {size / 1e6:.1f} MB: it makes no network requests and needs no install.

## What it shows

Nine tiles. Six are EB-comet movies from the `mtrack.synth` presets with their
fixed seeds; three are the planes of one simulated z stack. Every movie was
tracked with the explicit DoG parameters in [`{MANIFEST_NAME}`]({MANIFEST_NAME}).

| Tile | Case | Tracks | QC verdict | Warning flags |
|---|---|---|---|---|
{rows}

On the page you can:

- play all tiles together, step frame by frame, and type a frame to go to;
- switch from frame sync to time sync once the uncalibrated tile is hidden
  (time sync needs a known frame interval on every shown tile);
- take one tile out of sync to scrub it alone, then put it back;
- click a tile to open that movie large in the page, with its numbers, flags,
  tracks and identity under **Details** and **Copy for chat** to ask for it in
  the tracks viewer.
- sort and filter by label, group, QC verdict, flag or review mark;
- mark each movie keep, needs fix or exclude, add a note, and export the
  marks as CSV or JSON.

## What it does not show

- The movies are simulated. Rates on the page describe simulator settings,
  not a biological condition.
- Every simulated movie carries at least one QC warning, so no tile reads
  pass. The tiles differ in which warnings they carry.
- The z stack is one simulated movie rendered at three focus settings. Each
  plane was tracked on its own; nothing links tracks across planes, and the
  page says so.
- The previews are downsampled to at most {PAGE['max_tile_px']} px and
  {PAGE['max_frames']} frames. They are for triage; the full tracking viewer
  (`mtrack.viewer.write_html`) shows every frame at full size.

## Make your own

```python
from mtrack import gallery
# results: name -> mtrack.track(movie, method="dog", keep_movie=True)
items = [gallery.from_result(r, label=name, group="control") for name, r in results.items()]
items += gallery.z_planes("stack.tif", axes="TZYX", track={{"method": "dog"}})
gallery.write_html(items, "review.html", title="EB3, 12 cells")
```

## Rebuild

```bash
{REPRODUCE}
```

`python/tests/test_gallery.py` checks this directory against its manifest.
"""


def build_demo(out_dir: Path = DEFAULT_OUT) -> dict[str, Any]:
    """Write the demo files into ``out_dir`` and return the manifest."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    items: list[gallery.GalleryItem] = []
    sources: list[dict[str, Any]] = []
    for spec in MOVIES:
        movie, _truth = synth.simulate_preset(spec["preset"], **spec["overrides"])
        if spec.get("drop_calibration"):
            # The same pixels with no calibration: what a TIFF with no
            # metadata looks like to the loader.
            movie = mtrack.load_movie(movie.frames, axes="TYX")
        result = mtrack.track(movie, keep_movie=True, **TRACKING)
        items.append(gallery.from_result(result, label=spec["label"], group=GROUP))
        params = synth.preset_params(spec["preset"])
        sources.append({
            "label": spec["label"], "preset": spec["preset"], "seed": int(params.seed),
            "overrides": spec["overrides"], "calibration_dropped": bool(spec.get("drop_calibration")),
        })
    stack = simulated_zstack()
    items += gallery.z_planes(
        stack, axes="TZYX", label=ZSTACK["label"], track=TRACKING,
        pixel_size_um=ZSTACK["pixel_size_um"], frame_interval_s=ZSTACK["frame_interval_s"],
    )
    path, size = gallery.write_html(items, out_dir / HTML_NAME, title=TITLE, theme=THEME, **PAGE)
    payload = _payload(path.read_text(encoding="utf-8"))
    cases = [m["case"] for m in MOVIES] + [
        f"z plane {i}: in focus" if b == 0 else
        f"z plane {i}: {g:g} of the in-focus signal, blurred by {b:g} px" for i, (g, b) in
        enumerate(zip(ZSTACK["plane_gain"], ZSTACK["plane_blur_px"]))
    ]
    entries = []
    for item, case in zip(payload["items"], cases):
        entries.append({
            "id": item["id"], "label": item["label"], "group": item["group"], "case": case,
            "result_id": item["identity"]["result_id"],
            "frames_sha256": item["identity"]["frames_sha256"],
            "n_tracks": item["tracks"]["n"], "verdict": item["qc"]["verdict"],
            "warn_flags": [f["code"] for f in item["qc"]["flags"] if f["level"] != "info"],
            "units": item["timeline"]["units"],
            "n_frames": item["timeline"]["n_frames"], "preview_step": item["preview"]["step"],
        })
    (out_dir / README_NAME).write_text(_readme(entries, size), encoding="utf-8")
    files = [HTML_NAME, README_NAME]
    profile = {"movies": MOVIES, "zstack": ZSTACK, "tracking": TRACKING, "page": PAGE,
               "title": TITLE, "theme": THEME, "group": GROUP}
    manifest = {
        "note": ("A tiled review page built only from simulated data, so a fresh clone can "
                 "open one. Every input is generated by the script named in 'generator'; no "
                 "third-party data, model or checkpoint is involved."),
        "what_it_shows": (
            "Nine tiles with shared playback: six simulated EB-comet movies covering the synth "
            "presets (sparse, realistic TIRF at a different frame interval, crowded and longer "
            "than the preview keeps, low SNR, drifting and shorter, bleaching without "
            "calibration) and the three planes of one simulated z stack, each tracked on its "
            "own. Each tile carries its QC verdict, flags, track count and calibration; the "
            "page supports sorting, filtering, a focus view and a CSV/JSON review sheet."),
        "what_this_does_not_establish": [
            "The movies are simulated; rates describe simulator settings, not biology.",
            "No tile passes QC; this demo does not show what a clean real movie looks like.",
            "The z stack is one simulated movie rendered at three focus settings, not a "
            "three-dimensional simulation; tracks are 2-D and are not linked across planes.",
            "Previews are downsampled in space and time; they support triage, not measurement.",
            "Review marks made on the page are a reviewer's notes, not measurements.",
        ],
        "generator": "scripts/demo_review_gallery.py",
        "reproduce": REPRODUCE,
        "source": {"kind": "simulated", "simulator": "mtrack.synth", "movies": sources,
                   "zstack": ZSTACK,
                   "licence": "generated by this project; no third-party data"},
        "tracking": {"function": "mtrack.track", "parameters": TRACKING},
        "gallery": {"function": "mtrack.gallery.write_html", "parameters": PAGE,
                    "title": TITLE, "theme": THEME,
                    "gallery_id": payload["gallery_id"],
                    "template_sha256": gallery.template_sha256(),
                    "generated_at": payload["generated_at"],
                    "items": entries},
        "execution": execution_receipt(profile),
        "files": {name: (out_dir / name).stat().st_size for name in files},
        "file_sha256": {name: _sha256(out_dir / name) for name in files},
    }
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"output directory (default: {DEFAULT_OUT.relative_to(REPO)})")
    args = parser.parse_args(argv)
    manifest = build_demo(args.out)
    print(f"wrote {args.out} ({manifest['files'][HTML_NAME] / 1e6:.2f} MB page, "
          f"{len(manifest['gallery']['items'])} tiles, gallery {manifest['gallery']['gallery_id'][:19]}…)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

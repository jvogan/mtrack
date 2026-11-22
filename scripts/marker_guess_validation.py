"""Measure the comet-or-filament and time-or-depth guesses on real and simulated movies.

Usage: python scripts/marker_guess_validation.py [REPO_ROOT]

Prints one row per movie: the two statistics, the guess and the label it
should have. Real movies: every file under data/demo, plus the repository's
other comet and filament movies that are present. Simulated: comets and
filaments (lattice brighter than the tip) at SNR 2, 4, 8 and 16, two seeds
each. The last lines give each statistic's range per class and the margin to
the bounds in mtrack.marker_guess. Then mtrack.axis_guess on the same movies
read as plain stacks (want T), on each time point of the demo z stack and on
simulated z stacks (want Z).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from mtrack.io import load_movie
from mtrack.marker_guess import COMET_PERSISTENCE_MAX, LATTICE_BOUNDS, guess_marker
from mtrack.axis_guess import guess_stack_axis
from mtrack.synth import simulate

root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
rows = []
axis_rows = []
real = sorted((root / "data/demo").rglob("*.tif"))
known = {
    "eb3_timelapse.tif": "comet", "cil_40366_eb1.tif": "comet",
    "llcpk1_apoptotic.tif": "comet", "llcpk1_live.tif": "comet",
    "ssbd_11740_eb1.tif": "comet", "cortical_mt_pavement.tif": "lattice",
}
for name in known:
    if (root / "data" / name).exists():
        real.append(root / "data" / name)
for path in real:
    label = known.get(path.name, "comet")  # every demo movie is EB3
    extra = {"z": 25} if "zstack" in str(path) else {}
    try:
        movie = load_movie(path, frame_range=(0, 20), compute_hash=False, **extra)
    except Exception:  # noqa: BLE001  ImageJ stacks with ambiguous planes: time
        try:
            movie = load_movie(path, frame_range=(0, 20), compute_hash=False, axes="TYX")
        except Exception as exc:  # noqa: BLE001
            print(f"{path.name:44s} not read: {str(exc)[:60]}")
            continue
    rows.append((path.name + ("@z25" if "zstack" in str(path) else ""), label, guess_marker(movie.frames)))
    axis_rows.append((path.name, "T", guess_stack_axis(movie.frames)))
for snr in (2.0, 4.0, 8.0, 16.0):
    for seed in (1, 2):
        m, _ = simulate(snr=snr, seed=seed, n_frames=20, n_microtubules=20)
        rows.append((f"sim comets snr {snr:g} seed {seed}", "comet", guess_marker(m.frames)))
        m, _ = simulate(snr=snr, seed=seed, n_frames=20, n_microtubules=20, lattice_frac=4.0,
                        growth_rate_um_min=6.0, curvature_rad_per_um=0.05)
        rows.append((f"sim filaments snr {snr:g} seed {seed}", "lattice", guess_marker(m.frames)))
        drift = np.stack([np.roll(f, (t, t), axis=(0, 1)) for t, f in enumerate(m.frames)])
        rows.append((f"sim filaments drifting 1 px/frame snr {snr:g} seed {seed}", "lattice", guess_marker(drift)))
        # Fast frames move comets least, the worst case for persistence.
        m, _ = simulate(snr=snr, seed=seed, n_frames=20, n_microtubules=20, frame_interval_s=0.5,
                        growth_rate_um_min=10.0)
        rows.append((f"sim comets 0.5 s, 10 um/min, snr {snr:g} seed {seed}", "comet", guess_marker(m.frames)))

# The run goes on only on a comet guess; a filament guess stops it with the
# label question, so the one harmful error is a filament movie read as comets.
wrong = 0
for name, label, g in rows:
    ok = "ok" if g["guess"] == label else (
        "WRONG (tracked as comets)" if g["guess"] == "comet" else "ASKS")
    wrong += ok.startswith("WRONG")
    print(f"{name:44s} {label:8s} persistence {g['persistence']!s:6s} elongation {g['elongation']!s:6s} -> {g['guess']!s:8s} {ok}")
for label in ("comet", "lattice"):
    p = [g["persistence"] for _, lab, g in rows if lab == label]
    e = [g["elongation"] for _, lab, g in rows if lab == label and g["elongation"] is not None]
    print(f"{label}: persistence {min(p):.2f}-{max(p):.2f}, elongation {min(e):.2f}-{max(e):.2f} (n={len(p)})")
print(f"bounds: comet persistence <= {COMET_PERSISTENCE_MAX}; "
      f"filament persistence >= {LATTICE_BOUNDS[0]}, elongation >= {LATTICE_BOUNDS[1]}")
print(f"filament movies tracked as comets: {wrong} of {len(rows)}; "
      f"movies that stop to ask: {sum(g['guess'] != lab and g['guess'] != 'comet' for _, lab, g in rows)}")

import tifffile  # noqa: E402
from scipy import ndimage as ndi  # noqa: E402

for zpath in sorted((root / "data/demo/zstack").glob("*.tif")):
    stack = tifffile.imread(zpath)  # TZYX
    for t in range(0, stack.shape[0], max(1, stack.shape[0] // 6)):
        axis_rows.append((f"{zpath.name} t={t} as ZYX", "Z", guess_stack_axis(stack[t])))
for seed in (1, 2, 3):
    m, _ = simulate(snr=8.0, seed=seed, n_frames=1, n_microtubules=20)
    sharp = m.frames[0].astype(np.float32)
    for n_z in (15, 41):
        z0 = n_z // 2 + seed - 2
        zs = np.stack([ndi.gaussian_filter(sharp, 0.3 + 0.6 * abs(z - z0)) for z in range(n_z)])
        axis_rows.append((f"sim z stack {n_z} planes seed {seed}", "Z", guess_stack_axis(zs)))
        axis_rows.append((f"sim z stack {n_z} planes from focus seed {seed}", "Z", guess_stack_axis(zs[z0:])))
    axis_rows.append((f"sim flat sample 15 planes seed {seed}", "Z", guess_stack_axis(np.stack([sharp] * 15))))
axis_wrong = 0
for name, want, g in axis_rows:
    ok = "ok" if g["axis"] == want else ("ASK" if g["axis"] is None else "WRONG")
    axis_wrong += ok == "WRONG"
    print(f"axes {name:48s} want {want}  min {g.get('min_ratio')!s:6s} ends {g.get('end_ratios')!s:14s} -> {g['axis']!s:5s} {ok}  ({g['basis']})")
print(f"axis guesses wrong: {axis_wrong} of {len(axis_rows)}; asked: {sum(g['axis'] is None for _, _, g in axis_rows)}")
sys.exit(1 if wrong or axis_wrong else 0)

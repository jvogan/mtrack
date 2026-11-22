"""One row per movie: detections per frame, growth rate, status, stated error, reason if withheld.

Runs ``mtrack.track`` at its defaults (the linking search and sensitivity
re-runs included) on each movie and prints the row ``docs/VALIDATION.md``
tabulates for the demo set::

    python scripts/demo_movie_status.py cell0004=data/demo/neurons/DMSO_220412_cell0004_after.ome.tif \\
        z32=data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif@32 \\
        zmax=data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif@max \\
        llcpk1=data/llcpk1_live.tif%TYX

``@z`` picks a plane (or ``max``/``mean``), ``%AXES`` names the axes. ``--json``
writes one JSON row per movie instead of the table.
"""

from __future__ import annotations

import argparse
import json
import sys


def _parse(spec: str) -> tuple[str, str, dict]:
    name, _, path = spec.partition("=")
    kw: dict = {}
    if "%" in path:
        path, kw["axes"] = path.rsplit("%", 1)
    if "@" in path:
        path, z = path.rsplit("@", 1)
        kw["z"] = int(z) if z.lstrip("-").isdigit() else z
    return name, path, kw


def row_for(name: str, path: str, kw: dict) -> dict:
    from mtrack.cli import track
    from mtrack.trust import expected_error_percent, median_step_px, trust_for_result

    r = track(path, compute_hash=False, **kw)
    s = r.summary or {}
    g = s.get("growth_rate_um_min") or {}
    t = trust_for_result(r)["growth_rate"]
    n_frames = int(r.source.n_frames or 0)
    return {
        "movie": name,
        "detections_per_frame": round(len(r.detections) / n_frames, 1) if n_frames else None,
        "growth_rate_um_min": None if g.get("median") is None else round(float(g["median"]), 2),
        "segments": g.get("n"),
        "status": t.get("status"),
        "stated_error_percent": expected_error_percent(r.qc, s),
        "step_px": None if median_step_px(r.qc, s) is None else round(median_step_px(r.qc, s), 2),
        "reason": t.get("line") if t.get("status") == "withheld" else None,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("movies", nargs="+", help="name=path[@z][%%AXES]")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    for spec in a.movies:
        row = row_for(*_parse(spec))
        if a.json:
            print(json.dumps(row))
            continue
        err = "" if row["stated_error_percent"] is None else f"±{row['stated_error_percent']:g}%"
        rate = "-" if row["growth_rate_um_min"] is None else f"{row['growth_rate_um_min']:.2f}"
        print(f"{row['movie']:<14} {row['detections_per_frame']!s:>6} {rate:>7} {row['status']:<20} {err:>5}"
              + (f"  {row['reason']}" if row["reason"] else ""))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

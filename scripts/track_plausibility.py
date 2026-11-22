#!/usr/bin/env python
"""Ask whether linked tracks could physically be growing microtubule ends.

An EB comet marks a polymerising tip. It travels persistently in one direction
at a few tens of micrometres per minute; it does not stop, and it does not
reverse between consecutive frames. So a track's *shape* is checkable against
biology without any reference tracker, any simulator, or any annotation — which
is the whole point, because this project has neither for real movies.

The check earns its place: on cil-40366-eb1 it found tracks locked onto the two
brightest puncta in the frame, moving about three pixels in four frames while
reversing direction seven and twelve times, and reported as moving at 7.9 and
5.1 um/min. Detection was fine and every existing detection metric said so. The
defect was only visible in the shape of what the linker produced.

Run:
    PYTHONPATH=python/src python scripts/track_plausibility.py out/a.result.json
    PYTHONPATH=python/src python scripts/track_plausibility.py before.json after.json
    PYTHONPATH=python/src python scripts/track_plausibility.py x.json --observed-only

Pass several results to compare them side by side; that is the intended use when
judging whether a change to filtering or linking actually improved anything.
Reads only JSON, touches no movie pixels, and never reaches the network.

Four caveats that bound the numbers:

* Short tracks are trivially straight. A three-point track has almost no room to
  wander, so a high median straightness in a population of short tracks means
  little. Read straightness next to the point-count column.
* A large turn angle does not prove mislinking. For a near-stationary object it
  means sub-pixel localisation noise is dominating real motion — which is a real
  defect, but a different one from two comets being stitched together. This tool
  finds implausible shapes; it does not attribute them to a cause.
* Interpolated points are collinear by construction, so gap fills DEFLATE turn
  angles and inflate straightness. --observed-only drops them, and the gap
  fraction is always reported so the reader knows how much of the shape was
  invented rather than observed.
* Straightness cannot detect a mislink between two collinear comets. A track can
  be perfectly straight and still be two objects. This bounds plausibility from
  one side only: it catches impossible tracks, never proves a track correct.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

#: A turn beyond this is treated as a reversal. 120 degrees is well past any
#: plausible tip trajectory, so it is a statement about impossibility rather
#: than a tuning knob: a growing end that turns this far has changed identity or
#: is not translating at all.
REVERSAL_DEG = 120.0

#: Straightness below WANDERING is "going nowhere"; at or above DIRECTED is
#: "credibly directed". The band between them is reported but not judged.
WANDERING = 0.3
DIRECTED = 0.7


def track_shape(points: list[dict], observed_only: bool) -> dict | None:
    """Turn angles and straightness for one track, or None if too short."""
    pts = [p for p in points if not (observed_only and p.get("gap"))]
    if len(pts) < 3:
        return None
    xy = np.array([[p["y_px"], p["x_px"]] for p in pts], dtype=float)
    steps = np.diff(xy, axis=0)
    lengths = np.hypot(steps[:, 0], steps[:, 1])
    moving = lengths > 1e-9
    steps, lengths = steps[moving], lengths[moving]
    if len(steps) < 2:
        return None
    unit = steps / lengths[:, None]
    cosines = np.clip((unit[:-1] * unit[1:]).sum(axis=1), -1.0, 1.0)
    turns = np.degrees(np.arccos(cosines))
    path = float(lengths.sum())
    net = float(np.hypot(*(xy[-1] - xy[0])))
    return {
        "n_used": len(pts),
        "turns": turns,
        "straightness_px": (net / path) if path > 0 else np.nan,
        "reversals": int(np.sum(turns > REVERSAL_DEG)),
    }


def summarise(path: Path, observed_only: bool) -> dict:
    doc = json.loads(path.read_text())
    tracks = doc.get("tracks") or []
    if not tracks:
        raise SystemExit(f"{path}: no tracks in this result")

    plotted = gaps = 0
    turns_all: list[np.ndarray] = []
    reversal_tracks = 0
    shaped = 0
    straight_px: list[float] = []
    for t in tracks:
        pts = t.get("points") or []
        plotted += len(pts)
        gaps += sum(1 for p in pts if p.get("gap"))
        shape = track_shape(pts, observed_only)
        if shape is None:
            continue
        shaped += 1
        turns_all.append(shape["turns"])
        straight_px.append(shape["straightness_px"])
        if shape["reversals"]:
            reversal_tracks += 1

    turns = np.concatenate(turns_all) if turns_all else np.zeros(0)
    reported = np.array([t.get("mean_speed_um_min", np.nan) for t in tracks], dtype=float)
    duration = np.array([t.get("duration_s", np.nan) for t in tracks], dtype=float)
    net_um = np.array([t.get("displacement_um", np.nan) for t in tracks], dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        net_speed = net_um / duration * 60.0
    straightness = np.array([t.get("straightness", np.nan) for t in tracks], dtype=float)
    n_points = np.array([t.get("n_points", 0) for t in tracks], dtype=float)

    groups = {}
    for name, sel in (("wandering", straightness < WANDERING),
                      ("middle", (straightness >= WANDERING) & (straightness < DIRECTED)),
                      ("directed", straightness >= DIRECTED)):
        if not np.any(sel):
            groups[name] = {"n": 0}
            continue
        # A null mean_speed_um_min is a deliberate refusal to state a speed the
        # geometry cannot support, not missing data — so it is counted, and the
        # median is taken over the speeds that remain rather than silently
        # becoming NaN. A group where every speed is nulled has no median, and
        # saying so is the correct output.
        nulled = int(np.sum(np.isnan(reported[sel])))
        stated = reported[sel][~np.isnan(reported[sel])]
        rep = float(np.median(stated)) if stated.size else None
        net = float(np.nanmedian(net_speed[sel]))
        groups[name] = {
            "n": int(np.sum(sel)),
            "fraction": round(float(np.mean(sel)), 3),
            "median_points": float(np.median(n_points[sel])),
            "speed_nulled": nulled,
            "speed_stated": int(stated.size),
            "reported_um_min": (round(rep, 2) if rep is not None else None),
            "net_um_min": round(net, 2),
            "inflation": (round(rep / net, 1) if rep is not None and net > 0 else None),
            "median_net_displacement_um": round(float(np.nanmedian(net_um[sel])), 2),
            "median_duration_s": round(float(np.nanmedian(duration[sel])), 1),
        }

    return {
        "file": str(path),
        "tracks": len(tracks),
        "tracks_shaped": shaped,
        "plotted_points": plotted,
        "gap_filled_points": gaps,
        "gap_fraction": round(gaps / plotted, 3) if plotted else None,
        "turn_median_deg": round(float(np.median(turns)), 1) if turns.size else None,
        "turn_p90_deg": round(float(np.percentile(turns, 90)), 1) if turns.size else None,
        "steps_over_reversal_pct": round(float(np.mean(turns > REVERSAL_DEG) * 100), 1)
        if turns.size else None,
        "tracks_with_reversal": reversal_tracks,
        "tracks_with_reversal_pct": round(reversal_tracks / shaped * 100, 1) if shaped else None,
        "straightness_median": round(float(np.nanmedian(straightness)), 3),
        "groups": groups,
    }


def report(rec: dict, observed_only: bool) -> None:
    print(f"== {rec['file']}")
    print(f"   {rec['tracks']} tracks ({rec['tracks_shaped']} with >=3 usable points), "
          f"straightness median {rec['straightness_median']:.2f}")
    print(f"   gap-filled points: {rec['gap_filled_points']}/{rec['plotted_points']} "
          f"= {(rec['gap_fraction'] or 0) * 100:.1f}% of what the viewer plots is interpolated")
    print(f"   turn angle: median {rec['turn_median_deg']}deg  p90 {rec['turn_p90_deg']}deg  "
          f"steps >{REVERSAL_DEG:g}deg: {rec['steps_over_reversal_pct']}%"
          + ("   [observed points only]" if observed_only else ""))
    print(f"   tracks containing a reversal: {rec['tracks_with_reversal']} "
          f"({rec['tracks_with_reversal_pct']}%)")
    print(f"   {'group':<10} {'n':>5} {'pts':>5} {'nulled':>7} {'reported':>9} {'net':>7} "
          f"{'infl':>6} {'net disp':>9} {'dur':>6}")
    for name in ("wandering", "middle", "directed"):
        g = rec["groups"][name]
        if not g.get("n"):
            print(f"   {name:<10} {0:>5}")
            continue
        nulled = f"{g['speed_nulled']}/{g['n']}"
        reported = f"{g['reported_um_min']:9.2f}" if g["reported_um_min"] is not None \
            else f"{'none':>9}"
        print(f"   {name:<10} {g['n']:>5} {g['median_points']:>5.0f} {nulled:>7} "
              f"{reported} {g['net_um_min']:>7.2f} "
              f"{(str(g['inflation']) + 'x') if g['inflation'] else '     -':>6} "
              f"{g['median_net_displacement_um']:>9.2f} {g['median_duration_s']:>6.0f}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Check whether linked tracks have physically plausible shapes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"'wandering' is straightness < {WANDERING}, 'directed' is >= {DIRECTED}. "
               "'reported' is mean_speed_um_min from the result; 'net' is net displacement "
               "over duration. A large inflation means path length is accumulating jitter. "
               "Read the module docstring for the four caveats.",
    )
    ap.add_argument("results", nargs="+", type=Path, help="one or more mtrack result JSON files")
    ap.add_argument("--observed-only", action="store_true",
                    help="ignore gap-filled points when measuring shape; they are collinear by "
                         "construction and so flatter both turn angle and straightness")
    ap.add_argument("--json-out", type=Path, help="also write the records here")
    args = ap.parse_args()

    records = []
    for path in args.results:
        if not path.exists():
            raise SystemExit(f"{path} does not exist")
        rec = summarise(path, args.observed_only)
        records.append(rec)
        report(rec, args.observed_only)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({
            "reversal_deg": REVERSAL_DEG,
            "wandering_below": WANDERING,
            "directed_at_or_above": DIRECTED,
            "observed_only": args.observed_only,
            "results": records,
        }, indent=2) + "\n")
        print(f"\nwrote {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

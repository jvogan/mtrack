#!/usr/bin/env python3
"""Differential test: ``mtrack.isbi`` against the ISBI'2012 organizers' evaluator.

This is the evidence behind :data:`mtrack.isbi.PARITY`. It is **not** part of the
test suite and never runs in CI, because it needs a third-party binary that this
project may not vendor.

What you need
-------------
``trackingPerformanceEvaluation.jar`` — Main-Class ``PerformanceEvalution``,
authored by Nicolas Chenouard and dated 5 Feb 2012, the evaluation software the
challenge organizers shipped to participants. A copy is available from the MoTT repository::

    curl -sLo /tmp/isbi/eval.jar \\
      https://raw.githubusercontent.com/imzhangyd/MoTT/main/trackingPerformanceEvaluation.jar
    # sha256 ada2a58973d0326d7dfebd18ffa4bce8806bbc5a2f451c2f992bbe9eeb2785a8

Run the evaluator as a separate process. Its archive is a third-party dependency
with no redistribution licence in the MoTT repository.

Usage
-----
    python scripts/isbi_parity.py --jar /tmp/isbi/eval.jar [--random 400]
                                  [--adversarial 600] [--java /path/to/java]

What it reports
---------------
The evaluator prints eleven of the fourteen measures; RMSE and the min/max/sd of
the error are not among them, so those stay unrefereed. Where the two disagree,
the script enumerates every injective pairing to decide which of three things
happened:

``non-unique optimum``
    Several pairings achieve the same optimal cost and the specification does
    not say which to take. Both answers are defensible; neither is a bug.
``mtrack suboptimal``
    A real defect here. Should never appear.
``evaluator suboptimal``
    The 2012 matcher clusters tracks before matching, and on contested clusters
    it can miss the global optimum that ``mtrack.isbi`` finds. Confirmed by
    exhaustive enumeration when it appears.
"""
from __future__ import annotations

import argparse
import itertools
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python" / "src"))
from mtrack import isbi  # noqa: E402

EPS = isbi.EPSILON_PX

#: The evaluator's stdout labels, mapped onto our keys. It writes
#: ``value \t : label``, and the two "missed" labels carry a varying
#: ``(out of N)`` suffix.
JAR_KEYS = {
    "pairing distance": "d_x_y",
    "normalized pairing score (alpha)": "alpha",
    "full normalized score (beta)": "beta",
    "Similarity between tracks (Jaccard)": "jsc_theta",
    "number of paired tracks": "tp_theta",
    "number of missed tracks": "fn_theta",
    "number of spurious tracks": "fp_theta",
    "Similarity between detections (Jaccard)": "jsc",
    "number of paired detections": "tp",
    "number of missed detections": "fn",
    "number of spurious detections": "fp",
}
REFEREED = ["alpha", "beta", "d_x_y", "jsc", "tp", "fn", "fp",
            "jsc_theta", "tp_theta", "fn_theta", "fp_theta"]

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|NaN|Infinity"


def parse_jar(text: str) -> dict[str, float]:
    got: dict[str, float] = {}
    for line in text.splitlines():
        m = re.match(rf"\s*({_NUM})\s*:\s*(.+?)\s*$", line)
        if not m:
            continue
        label = re.sub(r"\s*\(out of \d+\)", "", m.group(2)).strip()
        # Exact match first. Only then strip a trailing paren, because the
        # evaluator prints one label with a stray one ('number of spurious
        # tracks)') and four whose closing paren is real -- '(alpha)', '(beta)'
        # and two '(Jaccard)'. Stripping unconditionally silently drops exactly
        # those four, which are the only non-integer measures, so the run still
        # looks like it compared everything.
        key = JAR_KEYS.get(label)
        if key is None:
            key = JAR_KEYS.get(label.rstrip(")"))
        if key is not None:
            try:
                got[key] = float(m.group(1))
            except ValueError:
                got[key] = float("nan")
    return got


def write_xml(path: Path, tracks) -> None:
    root = ET.Element("root")
    node = ET.SubElement(root, "TrackContestISBI2012",
                         {"SNR": "7", "density": "low", "scenario": "MICROTUBULE"})
    for tr in tracks:
        p = ET.SubElement(node, "particle")
        for (t, x, y) in tr:
            ET.SubElement(p, "detection", {"t": str(int(t)), "x": f"{x:.6f}",
                                           "y": f"{y:.6f}", "z": "0"})
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)


def to_points(tracks) -> pd.DataFrame:
    rows = [{"track_id": i, "frame": int(t), "x_px": float(x), "y_px": float(y)}
            for i, tr in enumerate(tracks) for (t, x, y) in tr]
    return pd.DataFrame(rows, columns=["track_id", "frame", "x_px", "y_px"])


def run_jar(java: str, jar: Path, work: Path, gt, pred) -> dict[str, float]:
    write_xml(work / "ref.xml", gt)
    write_xml(work / "can.xml", pred)
    proc = subprocess.run(
        [java, "-jar", str(jar), "-r", str(work / "ref.xml"),
         "-c", str(work / "can.xml"), "-d", str(EPS)],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"evaluator failed (rc={proc.returncode})\n{proc.stderr}")
    return parse_jar(proc.stdout)


# --------------------------------------------------------------------------- #
# scenes
# --------------------------------------------------------------------------- #


def _c(frames, x, y=0.0):
    return [(t, x, y) for t in frames]


NAMED = {
    "perfect": ([_c(range(5), 10.0), _c(range(5), 40.0)],
                [_c(range(5), 10.0), _c(range(5), 40.0)]),
    "empty_prediction": ([_c(range(5), 10.0)], []),
    "mixed_hand_calc": ([[(0, 0.0, 0.0), (1, 0.0, 0.0), (2, 0.0, 0.0)]],
                        [[(0, 1.0, 0.0), (1, 1.0, 0.0), (2, 10.0, 0.0)]]),
    "missing_position": ([_c(range(3), 0.0)], [_c(range(2), 0.0)]),
    "internal_gap": ([_c(range(3), 0.0)], [[(0, 0.0, 0.0), (2, 0.0, 0.0)]]),
    "overhang_tail": ([_c(range(3), 0.0)], [_c(range(5), 0.0)]),
    "split_track": ([_c(range(10), 0.0)],
                    [_c(range(0, 5), 0.0), _c(range(5, 10), 0.0)]),
    "merge_track": ([_c(range(5), 0.0), _c(range(5, 10), 100.0)],
                    [[(t, 0.0 if t < 5 else 100.0, 0.0) for t in range(10)]]),
    "greedy_trap": ([[(0, 0.0, 0.0)], [(0, 3.0, 0.0)]],
                    [[(0, 1.0, 0.0)], [(0, -2.0, 0.0)]]),
    "no_reuse": ([[(0, 0.0, 0.0)], [(0, 1.0, 0.0)]], [[(0, 0.0, 0.0)]]),
    "long_overhang_loses": ([[(2, 0.0, 0.0)]], [_c(range(3), 0.0)]),
    "gate_exactly_epsilon": ([[(0, 0.0, 0.0)]], [[(0, 5.0, 0.0)]]),
    "gate_just_inside": ([[(0, 0.0, 0.0)]], [[(0, 4.999, 0.0)]]),
    "disjoint_in_time": ([_c(range(5), 0.0)], [_c(range(20, 25), 0.0)]),
    "spurious_extra_track": ([_c(range(5), 0.0)],
                             [_c(range(5), 0.0), _c(range(5), 300.0)]),
    "nonmatching_subset": ([_c(range(3), 0.0)], [_c(range(3), 6.0)]),
    "exact_tie_five_and_five": ([_c(range(5), 0.0)], [_c(range(10), 0.0)]),
    "duplicated_tracks": ([_c(range(6), 0.0), _c(range(6), 40.0)],
                          [_c(range(6), 0.0), _c(range(6), 40.0),
                           _c(range(6), 0.0), _c(range(6), 40.0)]),
}


def random_scene(seed: int):
    """Well-separated tracks: exercises the ordinary path."""
    rng = np.random.default_rng(seed)

    def mk(lo, hi):
        out = []
        for _ in range(int(rng.integers(lo, hi))):
            t0, n = int(rng.integers(0, 6)), int(rng.integers(1, 9))
            x0, y0 = rng.uniform(0, 30), rng.uniform(0, 30)
            vx, vy = rng.normal(0, 1.5), rng.normal(0, 1.5)
            out.append([(t0 + k, x0 + vx * k, y0 + vy * k) for k in range(n)])
        return out
    return mk(1, 6), mk(1, 7)


def adversarial_scene(seed: int):
    """Tracks packed tightly so the assignment is contested, offsets parked
    exactly on the gate, and candidates carrying holes. Deliberately manufactures
    cost ties, so the non-unique-optimum rate here is far above anything real
    data would produce."""
    rng = np.random.default_rng(seed)
    gt = []
    for _ in range(int(rng.integers(2, 9))):
        t0, n = int(rng.integers(0, 4)), int(rng.integers(2, 10))
        x0, y0 = rng.uniform(0, 12), rng.uniform(0, 12)
        vx, vy = rng.normal(0, 0.8), rng.normal(0, 0.8)
        gt.append([(t0 + k, x0 + vx * k, y0 + vy * k) for k in range(n)])

    pred = []
    for _ in range(int(rng.integers(1, 11))):
        mode = int(rng.integers(0, 4))
        src = gt[int(rng.integers(0, len(gt)))]
        if mode == 0:
            off = float(rng.choice([0.0, 1.0, 4.999, 5.0, 5.001, 7.0]))
            tr = [(t, x + off, y) for (t, x, y) in src]
        elif mode == 1:
            tr = [p for p in src if rng.random() > 0.35]
        elif mode == 2:
            last = src[-1][0]
            tr = list(src) + [(last + 1 + k, rng.uniform(0, 12), rng.uniform(0, 12))
                              for k in range(int(rng.integers(0, 5)))]
        else:
            t0, n = int(rng.integers(0, 8)), int(rng.integers(1, 6))
            tr = [(t0 + k, rng.uniform(0, 12), rng.uniform(0, 12)) for k in range(n)]
        if tr:
            pred.append(tr)
    return gt, pred


def enumerate_optima(gt, pred, limit=4_000_000):
    """(best cost, number of pairings achieving it), or None if too large."""
    G = isbi._tracks(to_points(gt), label="gt")
    C = isbi._tracks(to_points(pred), label="pred")
    if (len(C) + 1) ** len(G) > limit:
        return None
    best, count = None, 0
    for combo in itertools.product([None, *range(len(C))], repeat=len(G)):
        used = [c for c in combo if c is not None]
        if len(set(used)) != len(used):
            continue  # a candidate may be selected at most once
        total = sum(EPS * a["span"] if c is None
                    else isbi._pair_distance(a, C[c], EPS)
                    for a, c in zip(G, combo))
        if best is None or total < best - 1e-9:
            best, count = total, 1
        elif abs(total - best) <= 1e-9:
            count += 1
    return best, count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jar", required=True, type=Path)
    ap.add_argument("--java", default="java")
    ap.add_argument("--random", type=int, default=400)
    ap.add_argument("--adversarial", type=int, default=600)
    ap.add_argument("--work", type=Path, default=Path("/tmp/isbi-parity"))
    args = ap.parse_args()

    if not args.jar.is_file():
        print(f"no evaluator at {args.jar}; see this file's docstring", file=sys.stderr)
        return 2
    args.work.mkdir(parents=True, exist_ok=True)

    scenes = dict(NAMED)
    scenes.update({f"random_{i:04d}": random_scene(2000 + i)
                   for i in range(args.random)})
    scenes.update({f"adversarial_{i:04d}": adversarial_scene(9000 + i)
                   for i in range(args.adversarial)})

    agree = 0
    non_unique, mtrack_bad, jar_bad, unknown = [], [], [], []
    for name, (gt, pred) in scenes.items():
        theirs = run_jar(args.java, args.jar, args.work, gt, pred)
        # A measure this script fails to parse must never be scored as a
        # disagreement -- that reads as "mtrack is wrong" when the truth is
        # "we did not look". Refuse to run rather than report a false defect.
        absent = [k for k in REFEREED if k not in theirs]
        if absent:
            print(f"cannot parse {absent} out of the evaluator's output on "
                  f"scene {name!r}; the label mapping is stale", file=sys.stderr)
            return 2
        mine = isbi.score_isbi(to_points(pred), to_points(gt))
        mine = {**mine, **mine["config"]}
        differs = [
            k for k in REFEREED
            if abs(theirs[k] - float(mine[k])) > 1e-6 * max(1.0, abs(theirs[k]))
        ]
        if not differs:
            agree += 1
            continue
        # Classify: is this a tie the spec never resolved, or a real defect?
        enum = enumerate_optima(gt, pred)
        if enum is None:
            unknown.append(name)
        elif enum[1] > 1:
            non_unique.append(name)
        elif abs(mine["d_x_y"] - enum[0]) > 1e-6:
            mtrack_bad.append((name, mine["d_x_y"], enum[0]))
        elif abs(theirs.get("d_x_y", enum[0]) - enum[0]) > 1e-6:
            jar_bad.append((name, theirs["d_x_y"], enum[0]))
        else:
            mtrack_bad.append((name, "counts differ at a unique optimum", differs))

    n = len(scenes)
    print(f"\n{'=' * 72}")
    print(f"scenes                                     {n:>6}")
    print(f"agree on all {len(REFEREED)} refereed measures       {agree:>6}")
    print(f"differ, optimum not unique (spec silent)   {len(non_unique):>6}")
    print(f"differ, evaluator missed the optimum       {len(jar_bad):>6}")
    print(f"differ, too large to adjudicate            {len(unknown):>6}")
    print(f"DEFECTS IN mtrack.isbi                     {len(mtrack_bad):>6}")
    print("\nRMSE / min / max / sd are not printed by the evaluator and are "
          "not refereed here.")
    for name, got, want in jar_bad:
        print(f"  evaluator suboptimal on {name}: it found {got:.6f}, "
              f"exhaustive enumeration says {want:.6f}")
    for row in mtrack_bad:
        print(f"  DEFECT {row}")
    return 1 if mtrack_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

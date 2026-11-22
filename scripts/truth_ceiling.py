#!/usr/bin/env python
"""Score every preset's ground truth against itself: the ceiling table in §5.1.

A tracker's score is only readable against the score a *perfect* tracker would
get. Detection and tracking reach exactly 1.0 here, as they must, but the
biology metrics do not: the comet-based estimators have a ceiling imposed by the
method rather than by the tracker. `docs/VALIDATION.md` §5.1 records that
ceiling, and this script is the command that produces its table.

Nothing here is a pipeline. The prediction *is* the ground truth:

    validate.score(gt.points, gt)

so every number is a property of the scorer, the estimators and the simulated
truth, with no detector or linker in the path. Two consequences worth stating,
because they are the reason the table exists:

* `growth_termination_rel_err` is not zero. The comet-disappearance estimator
  counts track ends over the risk set, the growth time after the track minimum
  (SCIENCE §2.8), so it reads above the true termination rate even on flawless
  input.
* `catastrophe_freq_rel_err_if_reported_as_such` is large and positive by
  construction. Most growth episodes end for reasons that are not spontaneous
  catastrophe, and no tracking improvement can close that gap. It is the
  overclaim the `segments_from_comets` flag exists to prevent.

Two modes, and the distinction is the point:

* Without ``--check`` this prints the table and exits 0. It is a **report**. It
  cannot fail, and nothing should read a green run of it as coverage.
* With ``--check`` it is a **gate**: it parses the §5.1 table back out of
  ``docs/VALIDATION.md`` and fails when any cell disagrees with what this run
  computed, so a change to the simulator or the estimators that moves a cell
  fails until the table is regenerated. A missing heading, a missing table, a
  missing preset row and an unexpected extra row are all failures, because a
  check that matches nothing would pass without checking anything.

Run:
    PYTHONPATH=python/src python scripts/truth_ceiling.py
    PYTHONPATH=python/src python scripts/truth_ceiling.py --presets easy crowded
    PYTHONPATH=python/src python scripts/truth_ceiling.py --check
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

from mtrack import synth, validate                             # noqa: E402

#: Easiest first, the order §5.1 and §5.4 both read in.
PRESET_ORDER = ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr")

#: The document ``--check`` holds this table to.
VALIDATION = REPO / "docs" / "VALIDATION.md"

#: Anchor the check on the §5.1 heading. A missing or renamed heading fails the check.
SECTION_ANCHOR = "### 5.1 The ceiling: ground truth scored against itself"

#: The header row of the table under that heading, used to find it and to
#: assert the columns still mean what the formatter below thinks they mean.
TABLE_HEADER = (
    "preset", "F1", "MOTA", "IDF1", "RMSE nm", "growth est / true (µm/min)",
    "Δgrowth", "KS", "f_disappear est / true term", "Δterm",
    "overclaim if called f_cat",
)

#: The claims elsewhere in docs/VALIDATION.md that are ranges over this table.
#: Printed as ranges so a sentence quoting one can be checked without arithmetic.
RANGE_CLAIMS = (
    ("Δgrowth (§5.6 stage table)", "biology_growth_rate_mean_rel_err", "{:+.1%}"),
    ("KS (§5.1 note, §5.6)", "biology_growth_rate_ks_stat", "{:.3f}"),
    ("Δterm (§4.3, §5.6)", "biology_growth_termination_rel_err", "{:+.1%}"),
    ("overclaim (§4.3)", "biology_catastrophe_freq_rel_err_if_reported_as_such", "{:+.0%}"),
    ("path_length_inflation (§4.3)", "biology_path_length_inflation", "{:.4f}"),
)


def ceiling_row(preset: str) -> dict:
    """Simulate ``preset`` and score its ground truth against itself."""
    _movie, gt = synth.simulate_preset(preset)
    return validate.flatten(validate.score(gt.points, gt))


def row_cells(preset: str, r: dict) -> list[str]:
    """The one definition of a row, shared by the printer and by ``--check``.

    Printing and checking must not be able to drift apart: if they had separate
    formatters, a change to one would leave the other verifying a shape nothing
    emits any more.
    """
    return [
        preset,
        f"{r['detection_f1']:.3f}",
        f"{r['tracking_mota']:.3f}",
        f"{r['tracking_idf1']:.3f}",
        f"{r['detection_rmse_nm']:.1f}",
        f"{r['biology_growth_rate_est_mean']:.2f} / "
        f"{r['biology_growth_rate_true_mean']:.2f}",
        f"{r['biology_growth_rate_mean_rel_err']:+.1%}",
        f"{r['biology_growth_rate_ks_stat']:.3f}",
        f"{r['biology_comet_disappearance_freq_per_min_est']:.2f} / "
        f"{r['biology_growth_termination_freq_per_min_true']:.2f}",
        f"{r['biology_growth_termination_rel_err']:+.1%}",
        f"**{r['biology_catastrophe_freq_rel_err_if_reported_as_such']:+.0%}**",
    ]


def normalise(cell: str) -> str:
    """Compare on meaning, not on typography.

    The document is written for a reader: it bolds the overclaim column, spaces
    its percent signs, and uses a typographic minus. None of that is a number
    changing, so none of it may fail this check — and equally, none of it may
    be allowed to mask a number that did change.
    """
    text = cell.strip().strip("*").strip()
    text = text.replace("−", "-").replace("–", "-")
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"\s+%", "%", text)


def parse_table(text: str) -> list[list[str]]:
    """Return the §5.1 table's rows, header included, or raise."""
    anchor = text.find(SECTION_ANCHOR)
    if anchor < 0:
        raise LookupError(
            f"{VALIDATION.name} has no heading {SECTION_ANCHOR!r}. Either the "
            "section was renamed and this check must be repointed at it, or "
            "the table it verifies is gone."
        )
    lines = text[anchor:].splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.lstrip().startswith("| preset |")),
        None,
    )
    if start is None:
        raise LookupError(
            f"no table beginning '| preset |' follows {SECTION_ANCHOR!r} in "
            f"{VALIDATION.name}."
        )
    rows = []
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            break
        if set(stripped) <= set("|-: "):
            continue  # the header underline
        rows.append([cell.strip() for cell in stripped.strip("|").split("|")])
    return rows


def check(rows: dict[str, dict]) -> int:
    """Fail when the committed §5.1 table no longer states what we just measured."""
    problems: list[str] = []
    try:
        table = parse_table(VALIDATION.read_text(encoding="utf8"))
    except LookupError as exc:
        print(f"\nFAIL  {exc}")
        return 1

    header, *documented_rows = table
    if [normalise(c) for c in header] != [normalise(c) for c in TABLE_HEADER]:
        problems.append(
            f"header is {header!r}, expected {list(TABLE_HEADER)!r}; the columns "
            "moved, so every comparison below would be against the wrong one"
        )
        documented_rows = []

    by_preset = {}
    for row in documented_rows:
        if row[0] in by_preset:
            problems.append(f"{VALIDATION.name} lists preset {row[0]!r} twice")
        by_preset[row[0]] = row

    for preset, r in rows.items():
        expected = row_cells(preset, r)
        documented = by_preset.pop(preset, None)
        if documented is None:
            problems.append(
                f"{preset}: no row in §5.1; measured "
                + " | ".join(normalise(c) for c in expected)
            )
            continue
        if len(documented) != len(expected):
            problems.append(
                f"{preset}: row has {len(documented)} cells, expected "
                f"{len(expected)}"
            )
            continue
        for column, want, got in zip(TABLE_HEADER, expected, documented):
            if normalise(want) != normalise(got):
                problems.append(
                    f"{preset} / {column}: §5.1 says {normalise(got)!r}, "
                    f"this run measured {normalise(want)!r}"
                )
    for leftover in by_preset:
        problems.append(
            f"§5.1 has a row for {leftover!r}, which this run did not score"
        )

    print()
    if problems:
        print(f"FAIL  docs/VALIDATION.md §5.1 disagrees with this run "
              f"({len(problems)} problem{'s' if len(problems) > 1 else ''}):")
        for problem in problems:
            print(f"  - {problem}")
        print("\nRegenerate the table from the run above and commit it.")
        return 1
    cells = len(rows) * len(TABLE_HEADER)
    print(f"OK    docs/VALIDATION.md §5.1 matches this run: "
          f"{len(rows)} presets, {cells} cells.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presets", nargs="*", default=list(PRESET_ORDER))
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when docs/VALIDATION.md §5.1 disagrees with this run",
    )
    args = parser.parse_args()

    unknown = [name for name in args.presets if name not in PRESET_ORDER]
    if unknown:
        parser.error(f"unknown preset(s): {', '.join(unknown)}")
    # A narrowed --check would report success having verified a fraction of the
    # table and left the rest unread, which is the failure mode this whole gate
    # exists to prevent.
    if args.check and set(args.presets) != set(PRESET_ORDER):
        parser.error("--check scores every preset; drop --presets")

    rows = {name: ceiling_row(name) for name in args.presets}

    print()
    print("| " + " | ".join(TABLE_HEADER) + " |")
    print("|" + "---|" * len(TABLE_HEADER))
    for name, r in rows.items():
        print("| " + " | ".join(row_cells(name, r)) + " |")

    print()
    print("ranges over the presets scored, for the sentences that quote them:")
    for label, key, fmt in RANGE_CLAIMS:
        values = [r[key] for r in rows.values()]
        lo, hi = min(values), max(values)
        print(f"  {label:32.32s} {fmt.format(lo)} to {fmt.format(hi)}")

    sources = {r["biology_growth_rate_source"] for r in rows.values()}
    print()
    print(f"growth-rate source: {', '.join(sorted(sources))} "
          f"(no segments table on a points-only prediction)")

    if args.check:
        return check(rows)
    # Deliberately 0, and deliberately not a verdict. Without --check nothing
    # above was compared against anything, so this exit code carries no claim.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

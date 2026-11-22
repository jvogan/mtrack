#!/usr/bin/env python3
"""Check that every published download size matches what the fetcher selects.

The fetcher selects entries by licence tier, benchmark flag and heavy tag.
Several entries can share one ZIP, so count the archive only once.

The selection is not reimplemented here. This script extracts the embedded
Python out of ``fetch_test_data.sh`` and runs it, so the set being measured is
by construction the set the command fetches. A second implementation could
disagree with the first, and then this gate would confidently pin the wrong
number -- which is the failure it exists to prevent.

A claim whose pattern no longer matches is a hard error, not a skip. A gate
that quietly measures nothing after someone rewords a sentence is worse than no
gate, because it goes on reporting green.

    python scripts/check_dataset_sizes.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FETCHER = ROOT / "scripts" / "fetch_test_data.sh"
REGISTRY = ROOT / "python" / "src" / "mtrack" / "_data" / "registry.json"
DATA_WORKFLOW = ROOT / "docs" / "DATA_WORKFLOW.md"

MB = 1_000_000
GB = 1_000_000_000


@dataclass(frozen=True)
class Claim:
    """One published figure, and the quantity it is claiming."""

    path: Path
    pattern: str
    quantity: str  # a key of the computed totals, or "heavy_delta"
    unit: int


CLAIMS = (
    Claim(FETCHER, r"# the benchmark set, ([\d.]+) MB", "default", MB),
    Claim(DATA_WORKFLOW, r"# the benchmark set, ([\d.]+) MB", "default", MB),
    Claim(FETCHER, r"# \+ loader traps, ([\d.]+) MB total", "permissive", MB),
    Claim(FETCHER, r"--heavy   # ([\d.]+) GB total", "heavy", GB),
    Claim(FETCHER, r"--heavy   \+ ([\d.]+) GB of bulk", "heavy_delta", GB),
    Claim(FETCHER, r"are together ([\d.]+) GB", "heavy_delta", GB),
    Claim(
        DATA_WORKFLOW,
        r"# \+ loader traps, about ([\d.]+) MB total",
        "permissive",
        MB,
    ),
    Claim(DATA_WORKFLOW, r"# \+ ([\d.]+) GB of bulk", "heavy_delta", GB),
)


def selection_source() -> str:
    """The fetcher's own dataset-selection program, lifted verbatim."""
    text = FETCHER.read_text(encoding="utf-8")
    found = re.search(r"<<'PYEOF'\n(.*?)\nPYEOF", text, re.S)
    if not found:
        raise SystemExit(
            f"{FETCHER}: no <<'PYEOF' heredoc to read the selection from. This "
            "gate runs the fetcher's own selection rather than a copy of it; "
            "if that block moved, point this script at its new home instead of "
            "reimplementing the filter here."
        )
    return found.group(1)


def selected_ids(source: str, mode: str, heavy: str) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-"],
        input=source,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "MTRACK_FETCH_MODE": mode,
            "MTRACK_FETCH_HEAVY": heavy,
            "PYTHONPATH": str(ROOT / "python" / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"the fetcher's selection failed for mode={mode!r} heavy={heavy!r}:\n"
            f"{result.stderr.strip()}"
        )
    return [line for line in result.stdout.split("\n") if line.strip()]


def download_bytes(ids: list[str], registry: dict[str, dict]) -> int:
    """Total bytes actually transferred, counting a shared archive once.

    Keyed the same way the fetcher dedupes, so an archive serving four datasets
    is one download here too.
    """
    seen: set[tuple[str, str | None]] = set()
    total = 0
    for dataset_id in ids:
        entry = registry.get(dataset_id)
        if entry is None:
            raise SystemExit(
                f"the fetcher selects {dataset_id!r}, which is not in {REGISTRY}"
            )
        key = (entry["filename"], (entry.get("archive") or {}).get("extract_dir"))
        if key in seen:
            continue
        seen.add(key)
        size = entry.get("bytes")
        if not size:
            raise SystemExit(
                f"{dataset_id!r} records no `bytes`, so no total that includes "
                "it can be trusted. Add the download size to the registry."
            )
        total += size
    return total


def main() -> None:
    registry = {
        entry["id"]: entry
        for entry in json.loads(REGISTRY.read_text(encoding="utf-8"))["datasets"]
    }
    source = selection_source()

    totals = {
        "default": download_bytes(selected_ids(source, "", "0"), registry),
        "permissive": download_bytes(selected_ids(source, "permissive", "0"), registry),
        "heavy": download_bytes(selected_ids(source, "permissive", "1"), registry),
    }
    totals["heavy_delta"] = totals["heavy"] - totals["permissive"]

    failures: list[str] = []
    for claim in CLAIMS:
        text = claim.path.read_text(encoding="utf-8")
        found = re.search(claim.pattern, text)
        if not found:
            failures.append(
                f"{claim.path.relative_to(ROOT)}: nothing matches "
                f"/{claim.pattern}/ any more, so the {claim.quantity} figure "
                "there is no longer being checked. Restore the wording or "
                "update the pattern in CLAIMS -- do not delete the claim."
            )
            continue
        documented = float(found.group(1))
        computed = totals[claim.quantity] / claim.unit
        # The published figure is rounded, so accept anything that rounds to it
        # at the precision it was written with.
        decimals = len(found.group(1).partition(".")[2])
        tolerance = 0.5 * (10**-decimals) + 1e-9
        if abs(documented - computed) > tolerance:
            failures.append(
                f"{claim.path.relative_to(ROOT)}: says {found.group(1)} for "
                f"{claim.quantity}, but the fetcher selects "
                f"{computed:.3f} (tolerance +/-{tolerance:g})"
            )

    if failures:
        raise SystemExit(
            "published download sizes disagree with what the fetcher selects:\n  "
            + "\n  ".join(failures)
            + "\n\nSizes are downloads, not extracted bytes, and one archive can "
            "serve several datasets -- they do not sum from `--list`."
        )

    print(
        "dataset sizes agree with the fetcher's own selection: "
        f"default {totals['default'] / MB:.0f} MB, "
        f"permissive {totals['permissive'] / MB:.0f} MB, "
        f"heavy {totals['heavy'] / GB:.2f} GB "
        f"(+{totals['heavy_delta'] / GB:.2f} GB), "
        f"{len(CLAIMS)} published figures checked."
    )


if __name__ == "__main__":
    main()

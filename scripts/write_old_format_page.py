#!/usr/bin/env python3
"""Write a tracking page from a result that has no ``qc.trust``.

``viewer/trust-check.mjs`` needs one page of each kind. Results written before
mtrack recorded whether each number can be used carry no ``qc.trust``, and the
page must still open them and say so. ``connector/fixtures/minimal-result.v1.json``
is such a result and is kept in that form for this purpose.

Usage: python scripts/write_old_format_page.py PAGE.html
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mtrack import viewer

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "connector" / "fixtures" / "minimal-result.v1.json"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if "trust" in document.get("qc", {}):
        print(
            f"{FIXTURE.relative_to(ROOT)} now carries qc.trust, so it is no "
            "longer an old-format result; this page would not test what the "
            "gate needs.",
            file=sys.stderr,
        )
        return 1
    path, size = viewer.write_html(document, argv[0])
    print(f"wrote {path} ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Write a tracking page whose ``qc.trust`` is edited into one gate page kind.

``viewer/trust-check.mjs`` needs pages that no tracking run writes on purpose:

- ``unreadable``: a ``qc.trust`` block of the wrong shape (the event-rate
  status is not one of the four). The page must print no growth rate and no
  event rate, although the summary still stores both.
- ``eventswithheld``: the growth rate as the run left it, and the event rates
  withheld for a reason whose sentence holds HTML markup. The page must print
  no event rate, and must show the markup as text.

RESULT is the ``result.json`` that ``mtrack synth -o DIR`` writes; the movie
beside it (``DIR/movie.tif``) is embedded when it is there. Use a run whose
growth rate is usable (``--preset easy``), so that ``eventswithheld`` has a
growth rate to show.

Usage: python scripts/write_trust_variant_page.py KIND RESULT.json PAGE.html
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mtrack import viewer
from mtrack.io import load_movie

#: Markup the page must render as text. The gate looks for an element with
#: this id and fails if it finds one.
MARKUP = '<b id="mtrack-markup-probe">bold</b><img src=x onerror="window.__mtrackMarkup=1">'

DRIFT = {"code": "drift_uncorrected", "source": "flag",
         "reason": "Stage drift was measured but not removed; re-run with --correct-drift."}
MARKER = {"code": "marker_mode_unrecorded", "source": "flag",
          "reason": "The marker mode was not recorded " + MARKUP + "; re-run with --marker-mode."}


def unreadable(trust: dict) -> None:
    trust["growth_rate"] = {"status": "withheld", "blocking": [DRIFT], "caveats": [],
                            "line": "Growth rate withheld: stage drift was measured but not removed."}
    trust["event_rates"] = {"status": "provisional", "blocking": [DRIFT], "caveats": [],
                            "line": "Event rates withheld: stage drift was measured but not removed."}


def events_withheld(trust: dict) -> None:
    trust["event_rates"] = {
        "status": "withheld", "blocking": [MARKER], "caveats": [],
        "line": "Event rates withheld: the marker mode was not recorded " + MARKUP
                + "; re-run with --marker-mode.",
    }


KINDS = {"unreadable": unreadable, "eventswithheld": events_withheld}


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in KINDS:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        print("KIND is one of: " + ", ".join(KINDS), file=sys.stderr)
        return 2
    kind, result_path, page = argv[0], Path(argv[1]), argv[2]
    document = json.loads(result_path.read_text(encoding="utf-8"))
    trust = document.get("qc", {}).get("trust")
    if not isinstance(trust, dict):
        print(f"{result_path} carries no qc.trust to edit.", file=sys.stderr)
        return 1
    if kind == "eventswithheld" and trust["growth_rate"]["status"] not in ("usable", "usable_with_caveats"):
        print(f"{result_path} has a growth rate that is {trust['growth_rate']['status']}; "
              "eventswithheld needs a usable one (use mtrack synth --preset easy).", file=sys.stderr)
        return 1
    KINDS[kind](trust)
    # The run's verdict quotes the rates as the run judged them; it is
    # rewritten from the edited lines so the page has no stale copy of a
    # number the edit withholds.
    document["qc"]["verdict"] = " ".join(trust[q]["line"] for q in ("growth_rate", "event_rates"))
    # The content changed, so the identity is recomputed when the page is built.
    document.pop("result_id", None)
    movie_path = result_path.with_name("movie.tif")
    movie = None
    if movie_path.exists():
        source = document.get("source", {})
        movie = load_movie(movie_path, pixel_size_um=source.get("pixel_size_um"),
                           frame_interval_s=source.get("frame_interval_s"))
    path, size = viewer.write_html(document, page, movie=movie)
    print(f"wrote {path} ({size} bytes, {kind})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

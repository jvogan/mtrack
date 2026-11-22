"""Write the label image used by the ``mt_regions`` regression tests.

A 64 x 64 little-endian uint16 label image in the pixel coordinates of
``minimal-result.v1.json``: region 1 is the top-left quadrant, region 2 the
bottom-right, everything else 0. Against that result's three tracks it gives a
known answer: track 1 is stable in region 1, track 2 is stable in region 2, and
track 0 is mixed (its last point, x = 33.5, leaves region 1).

The repository ignores ``*.npy`` (movie data must never be committed), so this
generator is the committed fixture and the tests write the array to scratch::

    python connector/fixtures/make-regions-fixture.py --output /tmp/labels.npy
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

#: The documented answer for ``minimal-result.v1.json``.
EXPECTED_TRACK_STATUS = {0: "mixed", 1: "stable", 2: "stable"}


def labels() -> np.ndarray:
    array = np.zeros((64, 64), dtype="<u2")
    array[:32, :32] = 1
    array[32:, 32:] = 2
    return array


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path,
                        help="where to write the .npy label image")
    args = parser.parse_args(argv)
    if args.output.suffix != ".npy":
        parser.error("--output must end in .npy")
    np.save(args.output, labels(), allow_pickle=False)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

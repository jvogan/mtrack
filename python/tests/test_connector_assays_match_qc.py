"""The assays the connector's ``mt_track`` offers are the bands QC has.

``mtrack track --assay`` accepts the keys of ``qc.PLAUSIBLE_SPEED_UM_MIN``.
The connector keeps two copies of that table: the allowed values in
``TRACK_ASSAYS`` (``connector/src/python.ts``), and each value's growth band
in the ``assay`` input's description (``connector/src/server.ts``),
which is what an assistant reads to choose a value. Nothing else compares the
copies with the table. A band added to ``qc.py`` would be refused by the
connector's schema, and a moved band would be described with its old range,
while every other check passed. This test reads the TypeScript sources as
text, so it needs no Node.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mtrack import qc

REPO_ROOT = Path(__file__).resolve().parents[2]
PYTHON_TS = REPO_ROOT / "connector" / "src" / "python.ts"
SERVER_TS = REPO_ROOT / "connector" / "src" / "server.ts"

pytestmark = pytest.mark.skipif(
    not (PYTHON_TS.is_file() and SERVER_TS.is_file()),
    reason="the connector sources are not in this checkout",
)

HINT = (
    "mt_track's assay values (TRACK_ASSAYS in connector/src/python.ts) and the "
    "bands in its assay description (connector/src/server.ts) copy "
    "PLAUSIBLE_SPEED_UM_MIN in python/src/mtrack/qc.py. Change them together, "
    "then rebuild the connector."
)


def _connector_assays() -> list[str]:
    """The strings of ``export const TRACK_ASSAYS = [ ... ] as const;``."""
    text = PYTHON_TS.read_text(encoding="utf-8")
    found = re.search(
        r"export const TRACK_ASSAYS = \[(.*?)\] as const;", text, flags=re.DOTALL
    )
    assert found, "connector/src/python.ts no longer defines TRACK_ASSAYS"
    return re.findall(r"'([^']+)'", found.group(1))


def _assay_description() -> str:
    """The single-quoted ``.describe(...)`` text of ``mt_track``'s ``assay`` input."""
    text = SERVER_TS.read_text(encoding="utf-8")
    found = re.search(
        r"assay: z\.enum\(TRACK_ASSAYS\)\.optional\(\)\s*\.describe\('((?:[^'\\]|\\.)*)'\)",
        text,
    )
    assert found, "connector/src/server.ts no longer describes assay: z.enum(TRACK_ASSAYS)"
    return found.group(1)


def test_the_connector_offers_exactly_the_assays_qc_has_bands_for() -> None:
    assays = _connector_assays()
    assert len(assays) == len(set(assays)), assays
    assert sorted(assays) == sorted(qc.PLAUSIBLE_SPEED_UM_MIN), HINT


def test_the_assay_description_gives_each_band_from_the_table() -> None:
    described = {
        key: (low, high)
        for key, low, high in re.findall(r"([a-z_]+) ([0-9]+(?:\.[0-9]+)?)–([0-9]+(?:\.[0-9]+)?)", _assay_description())
    }
    expected = {
        key: (f"{band['growth'][0]:g}", f"{band['growth'][1]:g}")
        for key, band in qc.PLAUSIBLE_SPEED_UM_MIN.items()
    }
    assert described == expected, HINT

"""The CSV column lists are written out in Python, the viewer and the connector.

Python writes ``*_tracks.csv``, ``*_points.csv`` and ``*_segments.csv``. The
viewer writes the same files after curation and adds ``status`` and
``export_scope``. The connector checks the header of every table it saves.
Each side holds its own copy of the column list, and nothing else compares
them: a column added in one place passes every other check while the three
disagree. This test reads the JavaScript and TypeScript sources as text, so it
needs no Node.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mtrack import io as mio
from mtrack.types import TRACK_STAT_COLUMNS

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_TS = REPO_ROOT / "connector" / "src" / "server.ts"
EXPORTS_JS = REPO_ROOT / "viewer" / "src" / "exports.js"
TABLE_JS = REPO_ROOT / "viewer" / "src" / "table.js"
CURATE_JS = REPO_ROOT / "viewer" / "src" / "curate.js"

pytestmark = pytest.mark.skipif(
    not (
        SERVER_TS.is_file()
        and EXPORTS_JS.is_file()
        and TABLE_JS.is_file()
        and CURATE_JS.is_file()
    ),
    reason="the viewer and connector sources are not in this checkout",
)

HINT = (
    "The CSV header is repeated in Python (mtrack.io, mtrack.types), the viewer "
    "(viewer/src/exports.js, viewer/src/table.js, viewer/src/curate.js) and the connector "
    "(connector/src/server.ts). Change every copy together, then rebuild the "
    "viewer and the connector (AGENTS.md, the recipe for a field, flag or column)."
)


def _connector_header(name: str) -> list[str]:
    """The strings of ``const NAME = [ ... ].join(',')`` in ``server.ts``."""
    text = SERVER_TS.read_text(encoding="utf-8")
    found = re.search(
        rf"const {name} = \[(.*?)\]\.join\(','\);", text, flags=re.DOTALL
    )
    assert found, f"connector/src/server.ts no longer defines {name} as a joined list"
    return re.findall(r"'([^']+)'", found.group(1))


def _viewer_export_columns(table: str) -> list[str]:
    """The column keys of ``EXPORT_COLUMNS.<table>`` in ``exports.js``."""
    text = EXPORTS_JS.read_text(encoding="utf-8")
    start = text.index("export const EXPORT_COLUMNS = {")
    found = re.search(rf"\n  {table}: \[(.*?)\n  \],", text[start:], flags=re.DOTALL)
    assert found, f"viewer/src/exports.js no longer defines EXPORT_COLUMNS.{table}"
    keys: list[str] = []
    for line in found.group(1).splitlines():
        line = line.strip()
        if line.startswith("SCOPE_COLUMN"):
            keys.append("export_scope")
        elif line.startswith("['"):
            keys.append(line[2 : line.index("'", 2)])
    return keys


def _viewer_table_keys() -> list[str]:
    """The ``key`` of each entry of ``COLUMNS`` in ``table.js``."""
    text = TABLE_JS.read_text(encoding="utf-8")
    found = re.search(r"export const COLUMNS = \[(.*?)\n\];", text, flags=re.DOTALL)
    assert found, "viewer/src/table.js no longer defines COLUMNS"
    return re.findall(r"\{ key: '([^']+)'", found.group(1))


def _viewer_writer_columns(path: Path, name: str) -> list[str]:
    """The strings of ``export const NAME = [ ... ];`` in a viewer source.

    These are the lists the two viewer CSV writers build their header from
    (``tracksCsv`` in ``table.js``, ``curationTracksCsv`` and
    ``curationPointsCsv`` in ``curate.js``), not the Export tab's description.
    """
    text = path.read_text(encoding="utf-8")
    found = re.search(rf"export const {name} = \[(.*?)\];", text, flags=re.DOTALL)
    assert found, f"{path.relative_to(REPO_ROOT)} no longer exports {name} as a list"
    return re.findall(r"'([^']+)'", found.group(1))


def _with_status_before_last(columns: list[str]) -> list[str]:
    # New export qualifiers append after the historical path-speed column.
    position = columns.index("path_speed_qc_status")
    return [*columns[:position], "status", *columns[position:]]


def test_the_tracks_header_is_the_same_everywhere() -> None:
    python = list(mio.TRACKS_CSV_HEADER)
    assert _connector_header("TRACKS_TABLE_HEADER") == python, HINT
    curated = _with_status_before_last(python)
    assert _connector_header("CURATED_TRACKS_HEADER") == curated, HINT
    assert _viewer_export_columns("tracks") == [*curated, "export_scope"], HINT
    assert _viewer_writer_columns(TABLE_JS, "TRACKS_TABLE_CSV_COLUMNS") == python, HINT
    assert _viewer_writer_columns(CURATE_JS, "CURATION_TRACKS_CSV_COLUMNS") == curated, HINT


def test_the_viewer_table_shows_the_track_statistics_python_writes() -> None:
    assert _viewer_table_keys() == list(TRACK_STAT_COLUMNS), HINT


def test_the_points_header_is_the_same_everywhere() -> None:
    curated = [*mio.POINTS_CSV_COLUMNS, "status"]
    assert _connector_header("CURATED_POINTS_HEADER") == curated, HINT
    assert _viewer_export_columns("points") == [*curated, "export_scope"], HINT
    assert _viewer_writer_columns(CURATE_JS, "CURATION_POINTS_CSV_COLUMNS") == curated, HINT


def test_the_viewer_writers_build_their_headers_from_the_compared_lists() -> None:
    """A writer that stopped reading its list would escape the comparison."""
    table = TABLE_JS.read_text(encoding="utf-8")
    body = table[table.index("export function tracksCsv("):]
    assert "TRACKS_TABLE_CSV_COLUMNS.join(',')" in body.split("\n}\n", 1)[0], HINT
    curate = CURATE_JS.read_text(encoding="utf-8")
    for writer, name in (
        ("curationTracksCsv", "CURATION_TRACKS_CSV_COLUMNS"),
        ("curationPointsCsv", "CURATION_POINTS_CSV_COLUMNS"),
    ):
        body = curate[curate.index(f"export function {writer}("):].split("\n}\n", 1)[0]
        assert f"const header = {name}.slice();" in body, HINT


def test_the_detections_size_limit_is_the_same_in_python_and_the_connector() -> None:
    """The connector refuses a detections file before Python sees it.

    A connector limit below Python's refuses tables Python accepts; one above
    it hashes a file Python then refuses.
    """
    from mtrack import cli

    limits = (REPO_ROOT / "connector" / "src" / "limits.ts").read_text(encoding="utf-8")
    found = re.search(r"maxDetectionsBytes: ([0-9_]+),", limits)
    assert found, "connector/src/limits.ts no longer defines maxDetectionsBytes as a number"
    assert int(found.group(1).replace("_", "")) == cli.MAX_EXTERNAL_DETECTIONS_BYTES, (
        "connector/src/limits.ts maxDetectionsBytes and "
        "mtrack.cli.MAX_EXTERNAL_DETECTIONS_BYTES must be equal. Change both, "
        "then rebuild the connector."
    )


def test_the_connector_knows_the_segment_position_columns() -> None:
    """mt_track replaces a segments file only when it knows the header, and
    mt_columns names every column an assistant may need."""
    assert _connector_header("PIPELINE_SEGMENTS_HEADER") == mio.SEGMENTS_CSV_POSITION_COLUMNS, HINT
    text = SERVER_TS.read_text(encoding="utf-8")
    dictionary = text[text.index("const READING_RESULT_FILES"):text.index("'reading-result-files', 'mtrack://")]
    for name in mio.SEGMENTS_CSV_POSITION_COLUMNS:
        assert name in dictionary, f"mt_columns does not name {name}"


def test_the_segments_header_is_the_same_everywhere() -> None:
    curated = [*mio.SEGMENTS_CSV_COLUMNS, "status", "export_scope"]
    assert _connector_header("SEGMENTS_HEADER") == curated, HINT
    assert _viewer_export_columns("segments") == curated, HINT


def test_the_tracks_header_renames_only_the_two_path_speed_columns() -> None:
    """The CSV says "path speed"; the result document keeps its field names."""
    renamed = {
        old: new
        for old, new in zip(mio.TRACKS_CSV_COLUMNS, mio.TRACKS_CSV_HEADER)
        if old != new
    }
    assert renamed == {
        "mean_speed_um_min": "mean_path_speed_um_min",
        "speed_sd_um_min": "path_speed_sd_um_min",
    }
    assert {"mean_speed_um_min", "speed_sd_um_min"} <= set(TRACK_STAT_COLUMNS)
    server = SERVER_TS.read_text(encoding="utf-8")
    for old, new in renamed.items():
        assert f"['{old}', '{new}']" in server, (
            "connector/src/server.ts TRACKS_CSV_PREVIOUS_NAMES must map every "
            "renamed tracks-CSV column, so a save from an older page is accepted"
        )

"""Printed track counts say which tracks: "1224 segments in 1147 of 1373 tracks".

"Tracks" meant 2483 linked, 1373 analysed or 1147 with a growth segment
depending on where it was printed (the tracks CSV has 1373 rows). The tool's
structured reply counted 1373 beside 1224 segments, where its text said 1147.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from test_short_track_reply import _result  # noqa: E402

from mtrack import app_tools, cli, trust  # noqa: E402


def _control_counts():
    result = _result()
    result.summary["growth_rate_um_min"].update(n=1224, n_tracks_contributing=1147)
    result.summary["n_tracks_analysed"] = 1373
    return result


def test_line_one_and_the_trust_line_name_the_analysed_total() -> None:
    result = _control_counts()
    first = cli._short_reply(result).splitlines()[0]
    assert "(1224 segments in 1147 of 1373 tracks)" in first, first
    assert "1224 segments in 1147 of 1373 tracks" in trust.trust_for_result(result)["growth_rate"]["line"]


def test_a_rate_that_uses_every_analysed_track_keeps_the_short_form() -> None:
    assert trust.segment_counts_phrase(110, 109, 109) == "110 segments in 109 tracks"
    assert "(110 segments, 109 tracks)" in cli._short_reply(_result()).splitlines()[0]


def test_the_rate_view_counts_the_tracks_the_rate_uses() -> None:
    result = _control_counts()
    view = app_tools._rate_view(SimpleNamespace(
        summary=result.summary, qc=result.qc, flags=result.flags, calib=result.calib,
        source=None, params=result.params, n_tracks=1373))
    assert (view["n_segments"], view["n_tracks"], view["n_tracks_imported"]) == (1224, 1147, 1373)

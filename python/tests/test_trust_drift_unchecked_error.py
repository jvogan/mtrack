"""A growth rate whose drift could not be checked states no expected error.

On a simulated drifting stage with no fixed features, 16 comets at +1 and 8 at
-5 px/frame read +2 and -4: true growth 6.0 µm/min read 12.0, printed with
"expected error about ±4%". The simulation behind that figure never drifted,
so a drift nobody measured voids it. A run whose drift was measured keeps it.
"""

from __future__ import annotations

from mtrack import trust
from mtrack.types import Flag

from test_trust_drift_cancel import UNCHECKED, _measured, _points
from test_trust_expected_error import _qc, _summary

FEW = Flag("warn", "few_tracks", "Few tracks contribute to the rates. Detail.")


def test_the_reviewers_drifting_stage_prints_no_expected_error() -> None:
    points = _points([(0.0, 1.0)] * 16 + [(0.0, -5.0)] * 8, drift=(0.0, 1.0))
    qc, summary = _measured(points), _summary()
    assert trust.expected_error_percent(qc, summary) == 4.0
    growth = trust.assess_trust(qc, summary, [UNCHECKED])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "±" not in growth["line"]
    assert "error not estimated; drift could not be checked: no fixed features" in growth["line"]
    assert trust.stated_error_percent(qc, summary, growth["caveats"]) is None


def test_the_line_says_why_when_another_caveat_comes_first() -> None:
    growth = trust.assess_trust(_qc(2.0), _summary(), [UNCHECKED, FEW])["growth_rate"]
    assert [c["code"] for c in growth["caveats"]] == ["few_tracks", "drift_not_estimable"]
    assert "±" not in growth["line"]
    assert "; error not estimated: drift could not be checked; few tracks" in growth["line"]


def test_a_measured_drift_keeps_the_expected_error() -> None:
    qc = _qc(2.0, drift_attempted=True, drift_estimable=True, drift_corrected=True,
             drift_magnitude_px_per_frame=0.4)
    growth = trust.assess_trust(qc, _summary(), [])["growth_rate"]
    assert growth["line"].endswith("; expected error about ±4%.")
    assert trust.stated_error_percent(qc, _summary(), growth["caveats"]) == 4.0

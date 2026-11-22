"""The curated verdict reads the warnings curation adds.

``assess`` runs before curation adds ``assistant_edits_unreviewed``,
``curation_log_inconsistent`` and ``dynamics_stale_after_curation``, so
``apply_curation`` writes the verdict again after adding them. Kept from
``assess``, the verdict would close with "No implemented quality-check
threshold was triggered" beside a warning on the same result.
"""

from __future__ import annotations

import copy

from mtrack import curation
from mtrack import qc as Q

from test_qc import make_points, make_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
SAFE = (
    "No implemented quality-check threshold was triggered for these numbers. "
    "That is not a validation against ground truth."
)


def _clean_base():
    """40 well-separated straight tracks whose own verdict is clean."""
    pts = make_points(40, 12)
    pts["det_id"] = range(len(pts))
    for tid, g in pts.groupby("track_id"):
        pts.loc[g.index, "y_px"] += 40 + 70 * (tid // 6) - g.y_px.iloc[0]
        pts.loc[g.index, "x_px"] += 40 + 70 * (tid % 6) - g.x_px.iloc[0]
    base = make_result(pts, linking_distance_px=5.0, n_tracks_before_filter=40)
    base.qc = Q.assess(base)
    assert base.qc["verdict"].endswith(SAFE)
    return base


def _warns(curated):
    return [f.code for f in curated.flags if f.level == "warn"]


def test_a_persons_status_only_curation_keeps_the_clean_verdict():
    base = _clean_base()
    log = curation.new_curation(base, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        base, log, [{"op": "reject_track", "track_id": 0}], author=PERSON, at=T0
    )
    curated = curation.apply_curation(base, edit.document)
    assert _warns(curated) == []
    assert curated.qc["verdict"].endswith(SAFE)


def test_an_unreviewed_assistant_edit_is_named_in_the_verdict():
    base = _clean_base()
    log = curation.new_curation(base, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        base,
        log,
        [{"op": "reject_track", "track_id": t} for t in (0, 1, 2)],
        author=ASSISTANT,
        at=T0,
    )
    curated = curation.apply_curation(base, edit.document)
    assert _warns(curated) == [curation.ASSISTANT_REVIEW_FLAG]
    assert SAFE not in curated.qc["verdict"]
    assert "assistant-curated" in curated.qc["verdict"]
    # The verdict rebuilt qc.trust from the curation flags as well. This
    # fixture has no dynamics, so both rates are "not measured" and carry no
    # reasons; the flag is still classified as one that affects numbers.
    assert curated.qc["trust"]["growth_rate"]["status"] == "not_measured"
    assert "assistant_edits_unreviewed" not in curated.qc["trust"]["routine_notes"]


def test_a_skipped_operation_is_named_in_the_verdict():
    base = _clean_base()
    log = copy.deepcopy(curation.new_curation(base, curator="A Curator", created_at=T0))
    log["operations"] = [{"op": "reject_track", "track_id": 999, "at": T0}]
    curated = curation.apply_curation(base, log, strict=False)
    assert _warns(curated) == ["curation_log_inconsistent"]
    assert SAFE not in curated.qc["verdict"]
    assert "some curation steps failed" in curated.qc["verdict"]
    # The clean base holds no growth rate (its phase fit kept no segment), so
    # the rate is not measured (rd-trust S6) and the line still names the
    # curation reason.
    growth = curated.qc["trust"]["growth_rate"]
    assert growth["status"] == "not_measured"
    assert "some curation steps failed" in growth["line"]

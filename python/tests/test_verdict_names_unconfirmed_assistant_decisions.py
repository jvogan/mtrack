"""The ``assistant_edits_unreviewed`` caveat directs the reader to review the decisions
in the viewer. If a blocking flag also applies, its reason leads through the trust
line and the review sentence remains.
"""

from __future__ import annotations

import copy

from mtrack import curation

from test_curation_verdict_sees_curation_flags import _clean_base  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
GENERAL = "because each one changes the values"


def _warns(curated):
    return sorted(f.code for f in curated.flags if f.level == "warn")


def test_only_unconfirmed_assistant_decisions_ask_for_a_person() -> None:
    base = _clean_base()
    log = curation.new_curation(base, curator="A Curator", created_at=T0)
    # Four operations on three tracks; a person confirms one rejection, so two
    # tracks still carry an unconfirmed assistant decision.
    edit = curation.add_operations(
        base,
        log,
        [{"op": "reject_track", "track_id": t} for t in (0, 1, 2)],
        author=ASSISTANT,
        at=T0,
    )
    edit = curation.add_operations(
        base, edit.document, [{"op": "reject_track", "track_id": 2}], author=PERSON, at=T0
    )
    curated = curation.apply_curation(base, edit.document)
    assert _warns(curated) == [curation.ASSISTANT_REVIEW_FLAG]
    assert curated.qc["curation"]["n_needs_human_review"] == 2
    text = curated.qc["verdict"]
    assert (
        "2 track(s) carry an assistant decision that awaits a person. "
        "This result is assistant-curated until a person confirms or undoes each "
        "decision in the viewer."
    ) in text
    flag = next(f for f in curated.flags if f.code == curation.ASSISTANT_REVIEW_FLAG)
    assert (
        "A person confirms or undoes each in the viewer. "
        "Until then, this result is assistant-curated."
    ) in flag.message
    assert "quality check failed" not in text
    assert GENERAL not in text
    assert "fix it" not in text


def test_a_blocking_flag_beside_it_leads_and_the_person_remedy_stays() -> None:
    base = _clean_base()
    log = copy.deepcopy(curation.new_curation(base, curator="A Curator", created_at=T0))
    log["operations"] = [
        {"op": "reject_track", "track_id": 0, "at": T0, "author": ASSISTANT},
        {"op": "reject_track", "track_id": 999, "at": T0},
    ]
    curated = curation.apply_curation(base, log, strict=False)
    assert _warns(curated) == [
        curation.ASSISTANT_REVIEW_FLAG,
        "curation_log_inconsistent",
    ]
    text = curated.qc["verdict"]
    # The clean base holds no growth rate, so it is not measured (rd-trust
    # S6); the curation reason still leads the explanation.
    assert text.startswith("Growth rate not measured: ")
    assert "also, some curation steps failed" in text
    assert "awaits a person" in text
    assert "quality checks failed" not in text
    assert GENERAL not in text

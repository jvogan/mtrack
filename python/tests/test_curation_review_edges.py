"""Edge cases of three curation rules that the main tests reach only one way.

- Non-strict replay counts verdicts from the operations even when the log's
  ``track_status`` map claims a verification no operation made at all, not
  only when it records an assistant's proposal as verified.
- A geometry edit marks dynamics ``withheld`` only when the run measured
  dynamics; a run with dynamics disabled stays ``disabled``.
- The refusal of an assistant's last-point delete suggests ``reject_track``
  only when the track is not already rejected.
"""

from __future__ import annotations

import pytest

from mtrack import curation

from test_curation import _straight_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"


def _add(result, log, ops, author):
    return curation.add_operations(result, log, ops, author=author, at=T0).document


def test_a_verification_the_map_invents_is_not_counted():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(result, log, [{"op": "reject_track", "track_id": 1}], PERSON)
    # No operation touches track 3, and no assistant proposed anything.
    log = dict(log, track_status={"1": "rejected", "3": "verified"})
    curated = curation.apply_curation(result, log, strict=False)
    assert curated.qc["curation"]["n_verified"] == 0
    assert curated.qc["curation"]["n_rejected"] == 1
    status = curated.track_stats.set_index("track_id")["status"]
    assert status[3] == "unreviewed"
    assert [f.code for f in curated.flags].count("curation_log_inconsistent") == 1


def test_a_geometry_edit_on_a_run_without_dynamics_keeps_disabled():
    result = _straight_result()
    result.params = dict(
        result.params,
        measurement_contract={"marker_mode": "comet", "dynamics_status": "disabled"},
    )
    result.params.pop("dynamics", None)
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(
        result,
        log,
        [{"op": "move_point", "track_id": 1, "frame": 5, "y_px": 39.0, "x_px": 30.0}],
        PERSON,
    )
    curated = curation.apply_curation(result, log)
    assert curated.params["measurement_contract"]["dynamics_status"] == "disabled"


@pytest.mark.parametrize("rejected", [False, True])
def test_the_last_point_refusal_suggests_reject_only_when_it_would_work(rejected):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(
        result,
        log,
        [{"op": "delete_point", "track_id": 1, "frame": f} for f in range(11)],
        PERSON,
    )
    if rejected:
        log = _add(result, log, [{"op": "reject_track", "track_id": 1}], ASSISTANT)
    with pytest.raises(curation.CurationEditError) as caught:
        _add(result, log, [{"op": "delete_point", "track_id": 1, "frame": 11}], ASSISTANT)
    message = str(caught.value)
    assert message.startswith(
        "operations[0] (delete_point track 1): frame 11 is the last point of "
        "track 1, and deleting it would remove the track with nothing left for "
        "a person to review. "
    )
    if rejected:
        assert message.endswith(
            "It is already rejected, which keeps it out of the measurements."
        )
        assert "reject_track" not in message
    else:
        assert message.endswith("Use reject_track instead.")

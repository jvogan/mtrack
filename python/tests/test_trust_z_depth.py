"""One plane of a z-stack withholds the comet disappearance rate; both 2-D cases say speeds are in-plane.

In simulation (comets at 15 µm/min, 9 planes 0.3 µm apart) the rate on one
plane read 4.4, 12.2 and 22.6 per min at tilts of 0, 30 and 60 degrees for the
same comets, and the tracked median equalled the in-plane speed.
"""

from __future__ import annotations

from mtrack import biology, trust
from mtrack.types import Flag

from test_biology import _neuron_mask, _process_tracks, _result
from test_trust_expected_error import _qc, _summary

PLANE = Flag("warn", "z_plane_2d", "One focal plane of a Z stack; read speeds as in-plane, endings as "
             "possible exits. Detail.")
MERGED = Flag("warn", "z_projection_2d", "The focal planes were merged into one image; treat speeds as "
              "2-D estimates. Detail.")


def _plane(n_planes: int = 9) -> dict:
    return {"load": {"source_z_index": 4, "source_n_z_planes": n_planes}}


def _comets() -> dict:
    return {**_summary(), "dynamics": {"comet_mode": True}}


def test_one_plane_of_a_stack_withholds_the_disappearance_rate_with_a_short_reason() -> None:
    block = trust.assess_trust(_qc(2.0), _comets(), [PLANE], params=_plane())
    events = block["event_rates"]
    assert events["status"] == "withheld"
    assert events["blocking"][0]["code"] == "z_plane_endings"
    assert len(trust.Z_PLANE_ENDINGS_REASON.split()) <= 20
    assert "leave this z plane end their tracks" in events["line"]
    assert "merged stack" in events["next_step"]
    growth = block["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "speeds are in-plane only" in growth["line"]


def test_a_plane_without_a_recorded_stack_depth_keeps_the_caveat() -> None:
    for params in ({"load": {"source_z_index": 0, "source_n_z_planes": 1}}, {"load": {"source_z_index": 4}}):
        events = trust.assess_trust(_qc(2.0), _comets(), [PLANE], params=params)["event_rates"]
        assert events["status"] == "usable_with_caveats", (params, events)


def test_the_merged_image_keeps_its_caveat_and_says_comets_leave_the_depth() -> None:
    block = trust.assess_trust(_qc(2.0), _comets(), [MERGED], params={"load": {"source_n_z_planes": 9}})
    assert block["event_rates"]["status"] == "usable_with_caveats"
    assert "comets also leave the imaged depth" in block["event_rates"]["line"]
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    assert "speeds are in-plane only" in block["growth_rate"]["line"]


def test_the_growth_caveat_is_at_most_fourteen_words() -> None:
    assert trust.Z_GROWTH_CAVEAT.lower().startswith("speeds are in-plane only")
    assert len(trust.Z_GROWTH_CAVEAT.split()) <= 14
    assert len(trust.Z_PROJECTION_EVENT_CAVEAT.split()) <= 14


def test_one_plane_withholds_tracked_lifetime_and_length() -> None:
    result = _result(_process_tracks())
    result.params = _plane()
    m = biology.measure(result, cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    for key in ("growth_lifetime", "growth_length", "comet_disappearance"):
        why = m[key].get("withheld")
        assert why and "leave this z plane" in why, (key, m[key])
        assert len(why.split()) <= 20
    flat = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    assert flat["growth_lifetime"].get("withheld") is None


def test_a_revision_13_plane_block_is_reassessed() -> None:
    """Revision 13 called a plane's disappearance rate usable with caveats; it is reassessed."""
    from types import SimpleNamespace

    qc = _qc(2.0)
    stored = trust.assess_trust(qc, _comets(), [PLANE], params=None)
    assert stored["event_rates"]["status"] == "usable_with_caveats"
    result = SimpleNamespace(qc={**qc, "trust": stored, "trust_rules_revision": 13},
                             summary=_comets(), flags=[PLANE], calib=None, source=None, params=_plane())
    assert trust.TRUST_RULES_REVISION > 13
    assert trust.current_trust_block(result.qc) is None
    assert trust.trust_for_result(result)["event_rates"]["status"] == "withheld"

"""Check trust rules and their boundaries on constructed QC blocks.
``test_trust_on_simulated_movies.py`` runs the rules on movies.
"""

from __future__ import annotations

import pytest

from mtrack import qc as qcmod, trust
from mtrack.types import Flag

CALIBRATED = {
    "n_tracks_analysed": 40,
    "pixel_size_calibration": "metadata",
    "frame_interval_calibration": "metadata",
    "physical_rate_calibrated": True,
    # A recorded step per frame (14 µm/min -> 2.1 px), so "usable" can state
    # its expected error (without one, usable carries a caveat).
    "expected_step_px_at_20um_min": 3.0,
}
GROWTH = {"growth_rate_um_min": {"median": 14.0, "iqr": [12.0, 16.0], "n": 50,
                                 "n_tracks_contributing": 40},
          "catastrophe_freq_per_min": {"unexplained_termination_rate": 2.3,
                                       "backgap_linked_reappearance_rate": 0.02}}


def _gate_qc(**overrides):
    qc = {
        **CALIBRATED,
        "linking_distance_px": 5.98,
        "linking_gate_type": "displacement_and_prediction_residual",
        "expected_step_px_at_20um_min": 12.5,
        "reference_speed_um_min": 20.0,
        "assay": "unknown",
        "plausible_growth_um_min": [0.2, 40.0],
        "p95_step_px": 5.19,
        "max_step_px": 5.98,
        "fraction_steps_over_gate": 0.0,
    }
    qc.update(overrides)
    return qc


# --------------------------------------------------------------------------- #
# Gate truncation reads the steps, not an assumed speed (B2, B3, S2)
# --------------------------------------------------------------------------- #


def test_steps_piled_against_the_gate_truncate_whatever_the_assay() -> None:
    # EB3 0:59 at 5.98 px: the 95th-percentile step is 8.3 µm/min, 5.19 px.
    for assay, band in (("unknown", [0.2, 40.0]), ("in_vitro_tubulin", [0.5, 6.0]),
                        ("plant_cortical", [2.0, 6.0])):
        facts = trust.gate_truncation(_gate_qc(assay=assay, plausible_growth_um_min=band))
        assert facts is not None, assay
        assert facts["rerun_px"] == pytest.approx(9.0)


def test_slow_steps_far_inside_a_small_gate_do_not_truncate() -> None:
    # 2 µm/min comets at 2 s under the 2 px floor gate: one jitter step reached
    # 1.91 px, which the old largest-step rule read as truncation.
    qc = _gate_qc(linking_distance_px=2.0, p95_step_px=1.2, max_step_px=1.91,
                  expected_step_px_at_20um_min=6.23)
    assert trust.gate_truncation(qc) is None


def test_the_bound_is_the_documented_fraction_of_the_gate() -> None:
    gate = 10.0
    just_below = trust.GATE_CLIP_FRACTION * gate - 0.01
    assert trust.gate_truncation(_gate_qc(linking_distance_px=gate, p95_step_px=just_below)) is None
    assert trust.gate_truncation(
        _gate_qc(linking_distance_px=gate, p95_step_px=trust.GATE_CLIP_FRACTION * gate)
    ) is not None


def test_a_prediction_residual_gate_has_no_raw_step_limit_to_test() -> None:
    assert trust.gate_truncation(_gate_qc(linking_gate_type="prediction_residual")) is None


def test_the_truncation_reason_blocks_both_quantities_and_states_its_evidence() -> None:
    block = trust.assess_trust(_gate_qc(), GROWTH, [])
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "withheld"
        first = block[quantity]["blocking"][0]
        assert (first["code"], first["source"]) == ("linking_gate_truncates_growth", "linking_gate")
    line = block["growth_rate"]["line"]
    assert "14.00" not in line
    assert "≥ 9.0 px" in line, line
    assert "bound 80%" in line, line
    # The assumed speed appears only as a labelled hint.
    assert len(line.split(": ", 1)[1].split()) <= 22, line
    # The reason fits both quantities: it does not say a rate "reads low".
    assert "reads low" not in line
    assert trust.advised_linking_px(_gate_qc(), block) == pytest.approx(9.0)


def test_truncation_with_crowding_is_terminal() -> None:
    qc = _gate_qc(
        fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
        thresholds={"max_in_gate_competitor_fraction": 0.293},
    )
    block = trust.assess_trust(qc, GROWTH, [])
    line = block["growth_rate"]["line"]
    assert line == "Growth rate withheld: comets move too far between frames to follow without joining neighbours; image faster (shorter frame interval)."
    assert trust.advised_linking_px(qc, block) is None


# --------------------------------------------------------------------------- #
# Tracks that do not move like comets (B1)
# --------------------------------------------------------------------------- #


def _comet_qc(**overrides):
    qc = {**CALIBRATED, "comet_mode": True, "fraction_tracks_path_speed_unreliable": 0.05,
          "n_tracks_path_speed_unreliable": 2}
    qc.update(overrides)
    return qc


def test_zigzag_tracks_withhold_both_quantities_with_the_bound_stated() -> None:
    qc = _comet_qc(fraction_tracks_path_speed_unreliable=0.55, n_tracks_path_speed_unreliable=22)
    block = trust.assess_trust(qc, GROWTH, [])
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "withheld"
        first = block[quantity]["blocking"][0]
        assert (first["code"], first["source"]) == ("tracks_not_directed", "measurement")
    line = block["growth_rate"]["line"]
    assert "55% of tracks (22)" in line and "bound 30%" in line, line
    assert "check the frame order" in line, line
    assert trust.advised_linking_px(qc, block) is None


def test_straight_tracks_and_labelled_tips_are_not_called_undirected() -> None:
    assert trust.undirected_tracks(_comet_qc(), True) is None
    edge = _comet_qc(fraction_tracks_path_speed_unreliable=trust.UNDIRECTED_TRACK_FRACTION)
    assert trust.undirected_tracks(edge, True) is None
    # A labelled tip that grows and shrinks retraces its path by design.
    assert trust.undirected_tracks(
        _comet_qc(fraction_tracks_path_speed_unreliable=0.8), False
    ) is None


def test_zigzag_under_a_truncating_gate_points_at_the_gate_first() -> None:
    qc = {**_gate_qc(), "comet_mode": True, "fraction_tracks_path_speed_unreliable": 0.4,
          "n_tracks_path_speed_unreliable": 16}
    block = trust.assess_trust(qc, GROWTH, [])
    codes = [r["code"] for r in block["growth_rate"]["blocking"]]
    assert codes[:2] == ["linking_gate_truncates_growth", "tracks_not_directed"]
    second = block["growth_rate"]["blocking"][1]["reason"]
    assert "try the wider linking distance first" in second
    assert "try the wider linking distance first" in second


def test_zigzag_beside_crowding_points_at_the_narrower_distance() -> None:
    # Threshold 3.5 on realistic_tirf: noise detections linked across a wide,
    # crowded gate zigzag; at the advised narrower distance they stop.
    qc = {**_link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.56),
          "comet_mode": True, "fraction_tracks_path_speed_unreliable": 0.39,
          "n_tracks_path_speed_unreliable": 86}
    block = trust.assess_trust(qc, GROWTH, [_LINK])
    codes = [r["code"] for r in block["growth_rate"]["blocking"]]
    assert codes == ["linking_too_permissive", "tracks_not_directed"]
    assert "try the narrower linking distance" in block["growth_rate"]["blocking"][1]["reason"]
    assert trust.advised_linking_px(qc, block) == trust.linking_rerun_px(qc)


# --------------------------------------------------------------------------- #
# linking_too_permissive, by trigger (S3, S4)
# --------------------------------------------------------------------------- #

_LINK = Flag("warn", "linking_too_permissive", "The linking distance is wide; narrow it. Detail.")


def _link_qc(**overrides):
    qc = {
        **CALIBRATED,
        "linking_distance_px": 17.7,
        "p95_step_px": 7.8,
        "linking_gate_vs_p95_step": 17.7 / 7.8,
        "linking_gate_vs_expected_step": 2.8,
        "fraction_detections_with_same_frame_neighbour_inside_gate": 0.11,
        "fraction_tracks_suspect_merge": 0.02,
        "thresholds": {"linking_permissive_factor": 2.0, "max_gate_speed_factor": 3.0,
                       "max_in_gate_competitor_fraction": 0.293,
                       "suspect_merge_fraction": 0.15},
    }
    qc.update(overrides)
    return qc


def test_a_gate_wide_against_the_steps_alone_is_a_caveat() -> None:
    qc = _link_qc()
    assert trust.linking_triggers(qc) == {"gate_wide"}
    block = trust.assess_trust(qc, GROWTH, [_LINK])
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    assert block["growth_rate"]["caveats"][0]["code"] == "linking_too_permissive"


@pytest.mark.parametrize("override, trigger", [
    ({"fraction_detections_with_same_frame_neighbour_inside_gate": 0.4}, "crowding"),
    ({"fraction_tracks_suspect_merge": 0.3}, "merge"),
])
def test_crowding_or_merged_tracks_withhold(override, trigger) -> None:
    qc = _link_qc(**override)
    assert trigger in trust.linking_triggers(qc)
    block = trust.assess_trust(qc, GROWTH, [_LINK])
    assert block["growth_rate"]["status"] == "withheld"


def test_a_block_without_the_trigger_numbers_keeps_the_table_row() -> None:
    block = trust.assess_trust(CALIBRATED, GROWTH, [_LINK])
    assert block["growth_rate"]["status"] == "withheld"


def test_the_narrower_distance_never_piles_the_steps_up() -> None:
    qc = _link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4)
    low = trust.linking_rerun_px(qc)
    assert low == pytest.approx(13.3)  # 0.75 x 17.7, above the 9.8 px floor
    narrow = _link_qc(linking_distance_px=10.0, p95_step_px=7.8,
                      fraction_detections_with_same_frame_neighbour_inside_gate=0.4)
    assert trust.truncation_floor_px(narrow) == pytest.approx(9.8)
    assert trust.linking_rerun_px(narrow) == pytest.approx(9.8)
    # At the floor the truncation rule is silent.
    assert trust.gate_truncation(_gate_qc(linking_distance_px=9.8, p95_step_px=7.8)) is None
    # When the floor reaches the gate the advice is terminal, not a loop.
    tight = _link_qc(linking_distance_px=9.0, p95_step_px=7.8,
                     fraction_detections_with_same_frame_neighbour_inside_gate=0.4)
    assert trust.linking_rerun_px(tight) is None
    line = trust.assess_trust(tight, GROWTH, [_LINK])["growth_rate"]["line"]
    assert line == "Growth rate withheld: comets are too close together to follow from frame to frame; image faster (shorter frame interval)."


# The opening QC writes when the gate is over twice the 95th-percentile step.
_WIDE = Flag("warn", "linking_too_permissive",
             "The linking distance far exceeds the observed steps; compare results at a "
             "narrower distance. Detail.")


def _no_narrower_qc(**overrides):
    # A 20 µm/min comet steps 18 px, past the 17.7 px distance, so no narrower
    # distance meets the step-size floor.
    return _link_qc(expected_step_px_at_20um_min=18.0,
                    linking_gate_vs_expected_step=17.7 / 18.0, **overrides)


def test_a_wide_gate_caveat_advises_narrowing_only_when_a_narrower_distance_exists() -> None:
    qc = _no_narrower_qc()
    assert trust.linking_triggers(qc) == {"gate_wide"}
    assert trust.linking_rerun_px(qc) is None
    block = trust.assess_trust(qc, GROWTH, [_WIDE])
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert entry["status"] == "usable_with_caveats"
        assert [r["code"] for r in entry["blocking"]] == []
        reason = entry["caveats"][0]
        assert reason["code"] == "linking_too_permissive"
        # A caveat keeps the cause alone, so the line stays within its word budget.
        assert reason["reason"] == "The linking distance far exceeds the observed steps."
        assert len(entry["line"].split()) <= trust.LINE_MAX_WORDS, entry["line"]
        for text in (reason["reason"], entry["line"], entry["next_step"]):
            assert "narrower distance" not in text and "tighter" not in text, text
    # With a narrower distance above the floor, the flag's advice stands.
    wide = _link_qc()
    assert trust.linking_rerun_px(wide) == pytest.approx(13.3)
    caveat = trust.assess_trust(wide, GROWTH, [_WIDE])["growth_rate"]["caveats"][0]
    assert caveat["reason"] == (
        "The linking distance far exceeds the observed steps; compare results at a "
        "narrower distance.")


def test_a_withheld_rate_gives_no_tighter_distance_than_the_floor_allows() -> None:
    qc = _no_narrower_qc(fraction_tracks_suspect_merge=0.3)
    assert trust.linking_rerun_px(qc) is None
    block = trust.assess_trust(qc, GROWTH, [_MERGE])
    clause = ("some tracks look like two joined spots, inflating speeds; narrowing would "
              "miss a 20 µm/min comet stepping 18.0 px per frame")
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert entry["status"] == "withheld"
        assert [r["code"] for r in entry["blocking"]] == ["linking_too_permissive"]
        assert entry["blocking"][0]["reason"] == clause[:1].upper() + clause[1:] + "."
        assert entry["line"].endswith(f" withheld: {clause}.")
    # A narrower distance above the floor keeps the flag's advice in the reason.
    narrower = trust.assess_trust(_link_qc(fraction_tracks_suspect_merge=0.3), GROWTH, [_MERGE])
    assert narrower["growth_rate"]["blocking"][0]["reason"] == (
        "Some tracks look like two joined spots, inflating speeds; re-run with a "
        "tighter linking distance.")


# --------------------------------------------------------------------------- #
# Drift (S1)
# --------------------------------------------------------------------------- #

_DRIFT = Flag("warn", "drift_uncorrected",
              "The image drifts during the movie, adding false motion to every track; "
              "re-run with drift correction on. Detail.")


def test_drift_on_a_sparse_movie_is_a_caveat_that_does_not_ask_for_correction() -> None:
    qc = {**CALIBRATED, "n_tracks_analysed": 8, "drift_magnitude_px_per_frame": 0.61}
    block = trust.assess_trust(qc, GROWTH, [_DRIFT])
    growth = block["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    reason = growth["caveats"][0]
    assert reason["code"] == "drift_uncorrected"
    assert "8 tracks" in reason["reason"] and "drift correction on" not in reason["reason"]


def test_drift_on_a_well_populated_movie_withholds() -> None:
    qc = {**CALIBRATED, "n_tracks_analysed": 90, "drift_magnitude_px_per_frame": 0.72}
    block = trust.assess_trust(qc, GROWTH, [_DRIFT])
    assert block["growth_rate"]["status"] == "withheld"
    assert block["event_rates"]["status"] == "usable_with_caveats"


# --------------------------------------------------------------------------- #
# A named assay's band is a prior, not a measurement
# --------------------------------------------------------------------------- #

_SPEED_FLAG = Flag("warn", "implausible_speed",
                   "The speed is outside the usual range; check calibration and tracking. Detail.")


def _speed_summary(median: float) -> dict:
    return {
        "growth_rate_um_min": {"median": median, "iqr": [median - 0.5, median + 0.5],
                               "n": 30, "n_tracks_contributing": 30},
        "dynamics": {"n_segments": 30},
    }


@pytest.mark.parametrize(
    ("assay", "median", "status"),
    [
        # 3 µm/min under the 8-30 comet band: a drug can do this, so a caveat.
        ("in_cell_comet", 3.0, "usable_with_caveats"),
        # Inside the comet band's neighbourhood but over the physical band.
        ("in_cell_comet", 68.0, "withheld"),
        # No assay named: the flag fires only outside the physical band.
        ("unknown", 68.0, "withheld"),
        (None, 0.05, "withheld"),
        # In-vitro tubulin at 9 µm/min is over its 0.5-6 band, inside 0.2-40.
        ("in_vitro_tubulin", 9.0, "usable_with_caveats"),
    ],
)
def test_implausible_speed_withholds_only_outside_the_physical_band(assay, median, status) -> None:
    qc = {**CALIBRATED, "comet_mode": True, "n_tracks_analysed": 30,
          # 2 px per frame at this median, inside the simulated range.
          "expected_step_px_at_20um_min": 40.0 / median}
    if assay is not None:
        qc["assay"] = assay
    block = trust.assess_trust(qc, _speed_summary(median), [_SPEED_FLAG])
    growth = block["growth_rate"]
    assert growth["status"] == status, growth
    codes = [reason["code"] for reason in growth["blocking" if status == "withheld" else "caveats"]]
    assert codes == ["implausible_speed"], growth
    if status == "withheld":
        assert f"{median:.2f}" not in growth["line"]


def test_implausible_speed_with_no_readable_speed_keeps_the_block() -> None:
    qc = {**CALIBRATED, "comet_mode": True, "n_tracks_analysed": 30, "assay": "in_cell_comet"}
    summary = _speed_summary(3.0)
    summary["growth_rate_um_min"]["median"] = float("nan")
    assert not trust.implausible_speed_blocks(qc, _speed_summary(3.0))
    assert trust.implausible_speed_blocks(qc, summary)
    assert trust.implausible_speed_blocks({**qc, "assay": "unknown"}, _speed_summary(3.0))


# --------------------------------------------------------------------------- #
# Statuses mean what they say (S6)
# --------------------------------------------------------------------------- #


def test_a_blocking_reason_with_no_stored_value_is_not_measured() -> None:
    flag = Flag("warn", "implausible_speed",
                "The measured speed is outside the usual range; check the calibration. Detail.")
    block = trust.assess_trust({**CALIBRATED, "comet_mode": True},
                               {"dynamics": {"n_segments": 4}}, [flag])
    growth = block["growth_rate"]
    assert growth["status"] == "not_measured"
    assert growth["blocking"] == [] and growth["caveats"] == []
    assert "the measured speed is outside the usual range" in growth["line"]


def test_a_calibration_fault_withholds_even_with_no_stored_value() -> None:
    qc = {"n_tracks_analysed": 40, "pixel_size_calibration": "assumed",
          "frame_interval_calibration": "metadata"}
    block = trust.assess_trust(qc, {}, [])
    assert block["growth_rate"]["status"] == "withheld"


def test_no_analysed_track_is_not_measured_even_with_unknown_calibration() -> None:
    # cx-trust S3: neither value exists, so neither is withheld; the line
    # still says what to supply.
    qc = {"n_tracks_analysed": 0, "pixel_size_calibration": "assumed",
          "frame_interval_calibration": "metadata"}
    block = trust.assess_trust(qc, {}, [])
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert entry["status"] == "not_measured", entry
        assert entry["blocking"] == [] and entry["caveats"] == []
        assert "pixel size" in entry["line"].lower(), entry["line"]


# --------------------------------------------------------------------------- #
# Guards the reader removed with every test still green
# --------------------------------------------------------------------------- #


def test_lost_reversals_withhold_labelled_tip_event_rates_only() -> None:
    summary = {**GROWTH, "catastrophe_freq_per_min": {"point": 0.0, "upper": 0.0},
               "rescue_freq_per_min": 0.2}
    qc = {**CALIBRATED, "comet_mode": False, "catastrophe_sampling_collapse_suspected": True}
    block = trust.assess_trust(qc, summary, [])
    events = block["event_rates"]
    assert events["status"] == "withheld"
    assert events["blocking"][0]["code"] == "catastrophe_sampling_collapse"
    # Summary-only legacy reassessment cannot certify the missing diagnostic.
    assert block["growth_rate"]["status"] == "withheld"
    summary["dynamics"] = {"phase_sampling_resolution": {
        "growth_rate_contains_unresolved_reversals": False,
        "n_growth_segments_with_unresolved_reversals": 0, "n_growth_segments": 50}}
    # Labelled tips are at most usable with caveats: no simulation validates them.
    assert trust.assess_trust(qc, summary, [])["growth_rate"]["status"] == "usable_with_caveats"
    comet = trust.assess_trust({**qc, "comet_mode": True}, summary, [])
    assert "catastrophe_sampling_collapse" not in [
        r["code"] for r in comet["event_rates"]["blocking"]]


@pytest.mark.parametrize("comet", [False, True])
@pytest.mark.parametrize("affected,total,status", [
    (0, 19, "usable"),
    (1, 19, "withheld"),
    (1, 20, "withheld"),
    (1, 21, "usable_with_caveats"),
    (4, 100, "usable_with_caveats"),
    (5, 100, "withheld"),
    (6, 100, "withheld"),
    (49, 1540, "usable_with_caveats"),
])
def test_growth_reversal_share_and_small_population_rule(comet, affected, total, status):
    summary = {**GROWTH, "dynamics": {"phase_sampling_resolution": {
        "growth_rate_contains_unresolved_reversals": affected > 0,
        "n_growth_segments_with_unresolved_reversals": affected,
        "n_growth_segments": total}}}
    qc = {**CALIBRATED, "comet_mode": comet, "catastrophe_sampling_collapse_suspected": True}
    block = trust.assess_trust(qc, summary, [])
    growth = block["growth_rate"]
    # Labelled tips are at most usable with caveats: no simulation validates them.
    assert growth["status"] == ("usable_with_caveats" if status == "usable" and not comet else status)
    assert ("catastrophe_sampling_collapse" in [
        reason["code"] for reason in block["event_rates"]["blocking"]]) is (not comet)
    caveats = [reason for reason in growth["caveats"] if reason["code"] != "labelled_tip_unvalidated"]
    if status == "usable_with_caveats":
        assert growth["blocking"] == []
        assert len(caveats) == 1
        # The fact, with no instruction to check by eye.
        assert caveats[0]["reason"] == (
            f"{affected:,} of {total:,} growth fits contain a direction change "
            "the segmentation did not resolve.")
    elif status == "withheld":
        assert [reason["code"] for reason in growth["blocking"]] == [
            "catastrophe_sampling_collapse"]
    else:
        assert growth["blocking"] == caveats == []


@pytest.mark.parametrize("counts", [{},
    {"n_growth_segments_with_unresolved_reversals": 1},
    {"n_growth_segments_with_unresolved_reversals": 1, "n_growth_segments": None},
    {"n_growth_segments_with_unresolved_reversals": True, "n_growth_segments": 100},
    {"n_growth_segments_with_unresolved_reversals": -1, "n_growth_segments": 100},
    {"n_growth_segments_with_unresolved_reversals": 2, "n_growth_segments": 1},
])
def test_summary_only_collapse_with_unavailable_counts_stays_withheld(counts):
    summary = {**GROWTH, "dynamics": {"phase_sampling_resolution": {
        "growth_rate_contains_unresolved_reversals": True, **counts}}}
    qc = {**CALIBRATED, "comet_mode": True, "catastrophe_sampling_collapse_suspected": True}
    block = trust.assess_trust(qc, summary, [])
    assert block["growth_rate"]["status"] == "withheld"
    assert "could not be reconstructed" in block["growth_rate"]["blocking"][0]["reason"]


def test_the_verdict_states_no_shrinkage_rate_when_the_growth_rate_is_withheld() -> None:
    qc = dict(CALIBRATED)
    summary = {**GROWTH, "shrink_rate_um_min": {"median": 23.4, "n": 6}}
    flag = Flag("warn", "curation_log_inconsistent", "Steps were skipped; replay. More.")
    text = qcmod.verdict(qc, summary, [flag])
    assert qc["trust"]["growth_rate"]["status"] == "withheld"
    assert "23.4" not in text and "shrinkage rate" not in text.lower()
    assert "23.4" in qcmod.verdict(dict(CALIBRATED), summary, [])


def test_the_verdict_states_no_comet_estimate_when_the_event_rates_are_withheld() -> None:
    summary = {
        **GROWTH,
        "catastrophe_freq_per_min": {"upper": 2.71, "lower": 0.0123,
                                     "unexplained_termination_rate": 2.71,
                                     "backgap_linked_reappearance_rate": 0.0123,
                                     "convention": "per minute of growth"},
        "dynamics": {"comet_mode": True, "n_segments": 50},
    }
    qc = {**CALIBRATED, "comet_mode": True}
    flag = Flag("warn", "marker_mode_unrecorded", "The marker mode is unrecorded; record it. More.")
    text = qcmod.verdict(qc, summary, [flag])
    assert qc["trust"]["event_rates"]["status"] == "withheld"
    assert "2.71" not in text and "0.0123" not in text
    assert "2.71" in qcmod.verdict({**CALIBRATED, "comet_mode": True}, summary, [])


def test_a_zero_labelled_tip_rate_is_stated_as_a_bound() -> None:
    summary = {**GROWTH, "catastrophe_freq_per_min": {"point": 0.0, "upper": 0.0},
               "dynamics": {"comet_mode": False, "n_segments": 20, "time_growth_min": 6.0}}
    line = trust.assess_trust({**CALIBRATED, "comet_mode": False}, summary, [])[
        "event_rates"]["line"]
    assert "no catastrophe in 6.0 min of growth" in line, line
    assert "below 0.499 per minute, 95% bound" in line, line
    assert "catastrophe 0 per minute" not in line


# --------------------------------------------------------------------------- #
# cx-trust review (fx-trust4): QC not run, drift-explained motion, the gate
# tail, the reference speed, the rules revision and three mutation survivors
# --------------------------------------------------------------------------- #


def test_partial_qc_withholds_both_quantities_with_one_reason() -> None:
    block = trust.assess_trust({**CALIBRATED, "partial": True}, GROWTH, [])
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert entry["status"] == "withheld", entry["line"]
        assert entry["blocking"] == [{
            "code": "qc_not_run", "source": "measurement",
            "reason": "QC did not run, so no check could pass; re-run with QC on.",
        }]
        assert "14" not in entry["line"]


def test_partial_qc_with_no_value_is_still_not_measured() -> None:
    block = trust.assess_trust({**CALIBRATED, "n_tracks_analysed": 0, "partial": True}, {}, [])
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "not_measured"


def test_motion_matching_the_drift_withholds_both_whatever_the_track_count() -> None:
    for n in (5, 19, 200):
        qc = {**CALIBRATED, "n_tracks_analysed": n, "drift_magnitude_px_per_frame": 0.71,
              "fraction_tracks_moving_with_drift": trust.DRIFT_EXPLAINED_FRACTION}
        block = trust.assess_trust(qc, GROWTH, [])
        for quantity in trust.QUANTITIES:
            assert block[quantity]["status"] == "withheld", (n, quantity)
            first = block[quantity]["blocking"][0]
            assert (first["code"], first["source"]) == ("motion_explained_by_drift",
                                                        "measurement")
            # Comets growing in parallel move the frames the same way, so the
            # reason names both causes and advises no correction by itself.
            assert first["reason"] == ("50% of tracks move with the whole image "
                                       "(0.71 px/frame): stage drift or comets growing in parallel.")
    below = {**CALIBRATED, "drift_magnitude_px_per_frame": 0.71,
             "fraction_tracks_moving_with_drift": 0.49}
    assert trust.assess_trust(below, GROWTH, [])["growth_rate"]["status"] == "usable"


def test_the_drift_fraction_measures_velocity_against_the_drift() -> None:
    import pandas as pd

    rows = []
    # Two tracks moving with a 0.7 px/frame x drift, one within 25%, one
    # comet moving in y at 1.5 px/frame, and one 2-frame track below min.
    for tid, (vy, vx) in enumerate([(0.0, 0.7), (0.1, 0.8), (1.5, 0.0)]):
        for frame in range(10):
            rows.append({"track_id": tid, "frame": frame, "y_px": 50 + vy * frame,
                         "x_px": 50 + vx * frame})
    points = pd.DataFrame(rows)
    fraction = qcmod.fraction_tracks_moving_with_drift(points, (0.0, 0.7), False, 5)
    assert fraction == pytest.approx(2 / 3)
    # |v - d| = 0.25 * |d| exactly is a match; just beyond it is not.
    edge = pd.DataFrame([{"track_id": 0, "frame": f, "y_px": 0.175 * f, "x_px": 0.7 * f}
                         for f in range(10)])
    assert qcmod.fraction_tracks_moving_with_drift(edge, (0.0, 0.7), False, 5) == 1.0
    past = edge.assign(y_px=0.18 * edge["frame"])
    assert qcmod.fraction_tracks_moving_with_drift(past, (0.0, 0.7), False, 5) == 0.0
    assert qcmod.fraction_tracks_moving_with_drift(points, (0.0, 0.7), True, 5) is None
    assert qcmod.fraction_tracks_moving_with_drift(points, (0.0, 0.09), False, 5) is None
    assert qcmod.fraction_tracks_moving_with_drift(points, None, False, 5) is None


def test_a_narrow_speed_distribution_near_the_gate_is_not_truncation() -> None:
    # Uniform 15 µm/min at 6 px: p95 5.16, p99 5.40 (90% of the gate).
    qc = _gate_qc(linking_distance_px=6.0, p95_step_px=5.16, p99_step_px=5.40)
    assert trust.gate_truncation(qc) is None
    assert trust.gate_truncation({**qc, "p99_step_px": 0.95 * 6.0}) is not None
    # An absent tail measurement does not pass the check.
    assert trust.gate_truncation({k: v for k, v in qc.items() if k != "p99_step_px"})


def test_the_speed_hints_use_the_recorded_reference_speed() -> None:
    # 0.107 µm/px, 2 s: a 10 µm/min step is 3.1153 px.
    qc = {"expected_step_px_at_20um_min": 3.1153, "reference_speed_um_min": 10.0}
    speed, step = trust.required_step_px(qc)
    assert speed == pytest.approx(10.0) and step == pytest.approx(3.1153)
    px, um_min = trust.speed_limit_px(qc)
    assert px == pytest.approx(9.3459) and um_min == pytest.approx(30.0)
    old = {"expected_step_px_at_20um_min": 6.2305}
    assert trust.speed_limit_px(old)[1] == pytest.approx(60.0)


def test_is_trust_block_requires_blocking_exactly_when_withheld() -> None:
    good = trust.assess_trust({**CALIBRATED, "partial": True}, GROWTH, [])
    assert trust.is_trust_block(good)
    bad = {**good, "growth_rate": {**good["growth_rate"], "blocking": []}}
    assert not trust.is_trust_block(bad)
    usable = trust.assess_trust(CALIBRATED, GROWTH, [])
    assert usable["growth_rate"]["status"] == "usable"
    reason = {"code": "x", "source": "flag", "reason": "x"}
    assert not trust.is_trust_block(
        {**usable, "growth_rate": {**usable["growth_rate"], "blocking": [reason]}})
    missing = {k: v for k, v in usable["growth_rate"].items() if k != "caveats"}
    assert not trust.is_trust_block({**usable, "growth_rate": missing})


def test_a_stored_block_from_other_rules_is_reassessed() -> None:
    from types import SimpleNamespace

    old = trust.assess_trust(CALIBRATED, GROWTH, [])
    assert old["growth_rate"]["status"] == "usable"
    qc = {**CALIBRATED, "partial": True, "trust": old}
    result = SimpleNamespace(qc=qc, summary=GROWTH, flags=[], calib=None,
                             source=None, params=None)
    assert trust.trust_for_result(result)["growth_rate"]["status"] == "withheld"
    qc["trust_rules_revision"] = trust.TRUST_RULES_REVISION - 1
    assert trust.trust_for_result(result)["growth_rate"]["status"] == "withheld"
    qc["trust_rules_revision"] = trust.TRUST_RULES_REVISION
    assert trust.trust_for_result(result)["growth_rate"]["status"] == "usable"


def test_drift_withholds_from_exactly_twenty_tracks() -> None:
    for n, status in ((20, "withheld"), (19, "usable_with_caveats")):
        qc = {**CALIBRATED, "n_tracks_analysed": n, "drift_magnitude_px_per_frame": 0.72}
        assert trust.assess_trust(qc, GROWTH, [_DRIFT])["growth_rate"]["status"] == status, n


def test_a_gate_the_steps_overrun_by_more_than_one_percent_is_not_read_as_raw() -> None:
    piled = _gate_qc(p95_step_px=5.9, p99_step_px=5.98)
    assert trust.gate_truncation({**piled, "fraction_steps_over_gate": 0.01}) is not None
    assert trust.gate_truncation({**piled, "fraction_steps_over_gate": 0.011}) is None


def test_the_undirected_bound_is_thirty_percent_exactly() -> None:
    assert trust.UNDIRECTED_TRACK_FRACTION == 0.30
    assert trust.undirected_tracks(_comet_qc(fraction_tracks_path_speed_unreliable=0.302),
                                   True) is not None


# Check each linking-distance message against the case it describes and the corresponding
# QC flag.

_CROWD = Flag("warn", "linking_too_permissive",
              "Crowded spots make speeds and rates unreliable. Detail.")
_MERGE = Flag("warn", "linking_too_permissive",
              "Some tracks look like two joined spots, inflating speeds; re-run with a "
              "tighter linking distance. Detail.")


def _nocodazole_qc(**overrides):
    # The EB3 nocodazole movie at 10 s per frame: a 9.14 px distance, a
    # 12.5 px step for a 20 µm/min comet, 47% of spots with a neighbour inside.
    qc = _link_qc(
        linking_distance_px=9.14,
        p95_step_px=6.1,
        linking_gate_vs_p95_step=9.14 / 6.1,
        linking_gate_vs_expected_step=9.14 / 12.5,
        expected_step_px_at_20um_min=12.5,
        reference_speed_um_min=20.0,
        fraction_detections_with_same_frame_neighbour_inside_gate=0.47,
    )
    qc.update(overrides)
    return qc


_LINKING_LINES = {
    "terminal_crowded": (
        lambda: (_nocodazole_qc(), [_CROWD]),
        "Growth rate withheld: comets are too close together to follow from frame to frame; image faster (shorter frame interval).",
    ),
    "terminal_merged": (
        lambda: (_nocodazole_qc(
            fraction_detections_with_same_frame_neighbour_inside_gate=0.1,
            fraction_tracks_suspect_merge=0.3), [_MERGE]),
        "Growth rate withheld: some tracks look like two joined spots, inflating speeds; "
        "narrowing would miss a 20 µm/min comet stepping 12.5 px per frame.",
    ),
    "terminal_observed": (
        lambda: (_link_qc(linking_distance_px=9.0, p95_step_px=7.8,
                          fraction_detections_with_same_frame_neighbour_inside_gate=0.4),
                 [_CROWD]),
        "Growth rate withheld: comets are too close together to follow from frame to frame; image faster (shorter frame interval).",
    ),
    "rerun_hint": (
        lambda: (_link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                          expected_step_px_at_20um_min=12.5, reference_speed_um_min=20.0,
                          linking_gate_vs_expected_step=17.7 / 12.5), [_CROWD]),
        "Growth rate withheld: crowded spots make speeds and rates unreliable; re-run with "
        "linking distance 13.3 px (longest step a track may take between frames), enough "
        "for a 20 µm/min comet.",
    ),
    "rerun_observed": (
        lambda: (_link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4),
                 [_CROWD]),
        "Growth rate withheld: crowded spots make speeds and rates unreliable; re-run with "
        "linking distance 13.3 px (longest step a track may take between frames).",
    ),
    "rerun_motion_allowance": (
        lambda: (_link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                          linking_gate_type="prediction_residual",
                          expected_step_px_at_20um_min=12.5, reference_speed_um_min=20.0,
                          linking_gate_vs_expected_step=17.7 / 12.5), [_CROWD]),
        "Growth rate withheld: crowded spots make speeds and rates unreliable; re-run with "
        "linking distance 13.3 px (largest allowed distance from the predicted position).",
    ),
    "terminal_rounded_step": (
        # A 9.11 px step rounds up to a 9.2 px floor above the 9.14 px distance:
        # the step itself does not reach the distance, so no comparison is claimed.
        lambda: (_nocodazole_qc(expected_step_px_at_20um_min=9.11, p95_step_px=5.0,
                                linking_gate_vs_p95_step=9.14 / 5.0,
                                linking_gate_vs_expected_step=9.14 / 9.11), [_CROWD]),
        "Growth rate withheld: comets are too close together to follow from frame to frame; image faster (shorter frame interval).",
    ),
    "truncation": (
        lambda: (_gate_qc(), []),
        "Growth rate withheld: steps between frames reach the 5.98 px linking distance: "
        "95th percentile at 87% of it (bound 80%); re-run with ≥ 9.0 px.",
    ),
    "truncation_crowded": (
        lambda: (_gate_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                          thresholds={"max_in_gate_competitor_fraction": 0.293}), []),
        "Growth rate withheld: comets move too far between frames to follow without joining neighbours; image faster (shorter frame interval).",
    ),
    "truncation_at_speed_limit": (
        lambda: (_gate_qc(expected_step_px_at_20um_min=1.9), []),
        "Growth rate withheld: steps between frames reach the 5.98 px linking distance, "
        "which allows 60 µm/min, 3 times the 20 µm/min reference speed; no "
        "distance gives a rate from this movie.",
    ),
    "truncation_at_a_lower_reference_speed": (
        lambda: (_gate_qc(expected_step_px_at_20um_min=1.9, reference_speed_um_min=10.0), []),
        "Growth rate withheld: steps between frames reach the 5.98 px linking distance, "
        "which allows 30 µm/min, 3 times the 10 µm/min reference speed; no "
        "distance gives a rate from this movie.",
    ),
}


@pytest.mark.parametrize("branch", sorted(_LINKING_LINES))
def test_each_linking_branch_reads_as_a_plain_sentence(branch: str) -> None:
    make, expected = _LINKING_LINES[branch]
    qc, flags = make()
    block = trust.assess_trust(qc, GROWTH, flags)
    assert block["growth_rate"]["status"] == "withheld"
    assert block["growth_rate"]["line"] == expected
    # "Growth rate withheld: " plus one sentence of at most 28 words; the
    # crowded cases at most 20.
    assert len(expected.split(": ", 1)[1].split()) <= 28, branch
    if "comets" in expected:
        assert len(expected.split(": ", 1)[1].split()) <= 20, branch


def test_the_crowded_terminal_case_tells_the_user_to_shorten_the_frame_interval() -> None:
    block = trust.assess_trust(_nocodazole_qc(), GROWTH, [_CROWD])
    assert trust.advised_linking_px(_nocodazole_qc(), block) is None
    for quantity in trust.QUANTITIES:
        assert block[quantity]["next_step"] == (
            "image faster (shorter frame interval): the current detections leave "
            "no narrower linking distance to recommend."
        )  # words, not the flag name
    # Merge-like geometry without a crowding failure warrants reviewing the
    # detections before recommending different acquisition settings.
    merged = _nocodazole_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.1,
                            fraction_tracks_suspect_merge=0.3)
    entry = trust.assess_trust(merged, GROWTH, [_MERGE])["growth_rate"]
    assert "narrowing would miss" in entry["line"]
    assert entry["next_step"].startswith("review the spots and tracks in the overlay; compare detection thresholds")
    assert "if real motion is too large between frames" in entry["next_step"]
    crowded = _gate_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                       thresholds={"max_in_gate_competitor_fraction": 0.293})
    assert trust.assess_trust(crowded, GROWTH, [])["growth_rate"]["next_step"] == (
        "shorten the frame interval."
    )


def test_a_withheld_line_names_the_decisive_reason_and_never_counts_the_rest() -> None:
    """A crowded z-stack named the gate first and hid the crowding behind "(+1 more reason)"."""
    assert trust._more_tail(2, "caveat") == " (+2 more caveats)"
    crowded = _gate_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                       thresholds={"max_in_gate_competitor_fraction": 0.293})
    block = trust.assess_trust(crowded, GROWTH, [_CROWD])
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert [r["code"] for r in entry["blocking"]][:2] == [
            "linking_too_permissive", "linking_gate_truncates_growth"], entry["blocking"]
        assert "too close together" in entry["line"] and "(+" not in entry["line"], entry["line"]
    # Two reasons that fit in 25 words are both named.
    reasons = [{"reason": "The pixel size is unknown."},
               {"reason": "The frame interval is unknown; pass it."}]
    both = trust._also("Growth rate withheld: the pixel size is unknown", reasons) + "."
    assert both == "Growth rate withheld: the pixel size is unknown; also, the frame interval is unknown."
    long = [reasons[0], {"reason": " ".join(["word"] * 20) + "."}]
    assert trust._also("Growth rate withheld: the pixel size is unknown", long) == (
        "Growth rate withheld: the pixel size is unknown")
    extra = Flag("warn", "an_extension_code", "Something else is off; look at it. Detail.")
    line = trust.assess_trust(_link_qc(), GROWTH, [_LINK, extra])["growth_rate"]["line"]
    assert line.startswith("Growth rate usable with caveats:"), line
    assert line.endswith(" (+1 more caveat)."), line


def test_no_user_facing_linking_line_uses_the_retired_wording() -> None:
    import re  # noqa: PLC0415

    bare_narrower = re.compile(r"\bnarrower\b(?!\s+(?:linking\s+)?distance)", re.IGNORECASE)
    texts = []
    for make, _expected in _LINKING_LINES.values():
        qc, flags = make()
        block = trust.assess_trust(qc, GROWTH, flags)
        for quantity in trust.QUANTITIES:
            entry = block[quantity]
            texts.append(entry["line"])
            texts.append(entry["next_step"])
            texts.extend(reason["reason"] for reason in entry["blocking"] + entry["caveats"])
    assert len(texts) >= 4 * len(_LINKING_LINES)
    for text in texts:
        assert "passes both checks" not in text, text
        assert "withhold speeds/rates" not in text.lower(), text
        assert "(admits" not in text and "would cut" not in text, text
        assert not bare_narrower.search(text), text
        assert not re.search(r"\(\+\d+ more\)", text), text


def test_linking_distances_give_micrometres_when_the_pixel_size_is_known() -> None:
    # The nocodazole movie: 0.2667 µm/px, so QC records the 9.14 px distance
    # as 2.44 µm. Pixels stay in brackets: --max-distance-px takes pixels.
    scale = 0.266667
    qc = _nocodazole_qc(linking_distance_um=9.14 * scale)
    line = trust.assess_trust(qc, GROWTH, [_CROWD])["growth_rate"]["line"]
    assert line == "Growth rate withheld: comets are too close together to follow from frame to frame; image faster (shorter frame interval)."
    rerun = _link_qc(fraction_detections_with_same_frame_neighbour_inside_gate=0.4,
                     linking_distance_um=17.7 * scale)
    assert "re-run with linking distance 3.5 µm (13.3 px) (longest step" in (
        trust.assess_trust(rerun, GROWTH, [_CROWD])["growth_rate"]["line"])
    gate = trust.assess_trust(_gate_qc(linking_distance_um=5.98 * scale), GROWTH, [])
    assert gate["growth_rate"]["line"] == (
        "Growth rate withheld: steps between frames reach the 1.6 µm (5.98 px) linking "
        "distance: 95th percentile at 87% of it (bound 80%); re-run with ≥ 2.4 µm (9.0 px)."
    )
    # A calibration reason doubts the pixel size: the reason keeps pixels alone.
    doubted = trust.assess_trust(
        _gate_qc(linking_distance_um=5.98 * scale, pixel_size_calibration="unknown"), GROWTH, [])
    truncation = [r for r in doubted["growth_rate"]["blocking"]
                  if r["code"] == "linking_gate_truncates_growth"]
    assert truncation and "µm" not in truncation[0]["reason"], truncation


def test_an_older_crowding_opening_in_a_stored_flag_does_not_reach_the_line() -> None:
    # Older results stored this warning; a reassessment repeated it as the
    # head of the trust line ("withhold speeds/rates; re-run at ...").
    old = Flag("warn", "linking_too_permissive",
               "Withhold speeds/rates; sweep wider gates against shuffled-frame/known-truth "
               "controls. Median spacing 4.0000 px.")
    block = trust.assess_trust(_nocodazole_qc(), GROWTH, [old])
    for quantity in trust.QUANTITIES:
        entry = block[quantity]
        assert entry["line"].split(": ", 1)[1].startswith(
            "comets are too close together to follow from frame to frame; image faster"), entry["line"]
        assert entry["blocking"][0]["reason"] == trust.CROWDING_OPENING
        assert "withhold speeds/rates" not in entry["line"].lower()
    # The opening the line quotes is the one QC writes today.
    import inspect  # noqa: PLC0415

    assert f'_lead("{trust.CROWDING_OPENING}",' in inspect.getsource(qcmod)

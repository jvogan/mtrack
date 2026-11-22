"""A printed growth rate states its expected error, and a measured caveat lowers it only past that error.

Without these rules no real run read plain "usable", "usable" stated no
error, and every run asked for a by-eye check. These tests fix the rules on hand-built
QC blocks; ``scripts/trust_calibration.py`` measures the figures on movies.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mtrack import qc as qcmod, trust
from mtrack.types import Flag

BASE_QC = {
    "n_tracks_analysed": 40,
    "pixel_size_calibration": "metadata",
    "frame_interval_calibration": "metadata",
    "physical_rate_calibrated": True,
    "linking_distance_px": 6.0,
    "linking_distance_um": 0.6,
    "linking_gate_type": "displacement_and_prediction_residual",
    "reference_speed_um_min": 20.0,
    "assay": "unknown",
    "plausible_growth_um_min": [0.2, 40.0],
    "p95_step_px": 3.0,
    "fraction_steps_over_gate": 0.0,
}


def _summary(median: float = 20.0) -> dict:
    return {"growth_rate_um_min": {"median": median, "iqr": [16.0, 24.0], "n": 200,
                                   "n_tracks_contributing": 150},
            "catastrophe_freq_per_min": {"unexplained_termination_rate": 2.3,
                                         "backgap_linked_reappearance_rate": 0.02}}


def _qc(step_at_20: float = 2.0, **extra) -> dict:
    return {**BASE_QC, "expected_step_px_at_20um_min": step_at_20, **extra}


ZIGZAG = Flag("warn", "noise_dominated_tracking",
              "Some tracks zigzag, so the growth rate is given with its range across settings. Detail.")
THRESHOLD = Flag("warn", "detection_count_threshold_dependent",
                 "The detection threshold is not settled; set it by counting comets in the detection overlay. Detail.")


@pytest.mark.parametrize(
    ("step_at_20", "median", "error"),
    # Expected error by step per frame: ±4% up to 3 px, ±7% to 6, ±12% to 9.1.
    [(2.0, 20.0, 4.0), (3.0, 20.0, 4.0), (3.1, 20.0, 7.0), (5.0, 20.0, 7.0),
     (6.0, 20.0, 7.0), (6.5, 20.0, 12.0), (4.0, 40.0, 12.0)],
)
def test_the_expected_error_follows_the_step_per_frame(step_at_20, median, error) -> None:
    qc = _qc(step_at_20)
    assert trust.expected_error_percent(qc, _summary(median)) == error
    block = trust.assess_trust(qc, _summary(median), [])
    growth = block["growth_rate"]
    assert growth["status"] == "usable"
    step = median * step_at_20 / 20.0
    assert f"expected error about ±{error:g}%" in growth["line"]
    # The step chose the figure; the line does not print it.
    assert "simulated at" not in growth["line"] and step > 0


def test_no_expected_error_without_both_calibration_axes() -> None:
    qc = _qc(None)
    assert trust.expected_error_percent(qc, _summary()) is None


def test_zigzag_tracks_that_move_the_rate_little_are_a_routine_note() -> None:
    qc = _qc(2.0, growth_without_flagged_tracks={"ratio": 1.02, "n_tracks_left_out": 40})
    block = trust.assess_trust(qc, _summary(20.0), [ZIGZAG])
    growth = block["growth_rate"]
    assert growth["status"] == "usable"
    assert "noise_dominated_tracking" in block["routine_notes"]
    assert "20.0 to 20.4 µm/min without the zigzag tracks" in growth["line"]
    assert "by eye" not in growth["next_step"] and "inspect" not in growth["line"]


def test_zigzag_tracks_that_move_the_rate_past_the_error_stay_a_caveat_with_the_shift() -> None:
    qc = _qc(2.0, growth_without_flagged_tracks={"ratio": 1.12, "n_tracks_left_out": 40})
    block = trust.assess_trust(qc, _summary(20.0), [ZIGZAG])
    growth = block["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["caveats"][0]["code"] == "noise_dominated_tracking"
    assert "moves 12.0% without the zigzag tracks, more than the ±4% expected error" in growth["line"]
    assert "noise_dominated_tracking" not in block["routine_notes"]


def test_a_shift_within_the_wider_error_of_fast_steps_is_routine() -> None:
    # 12% clears the 13% figure at 8 px per frame but not the 5% at 2 px.
    qc = _qc(8.0, growth_without_flagged_tracks={"ratio": 0.88})
    assert trust.assess_trust(qc, _summary(20.0), [ZIGZAG])["growth_rate"]["status"] == "usable"


def test_linking_sensitivity_past_the_error_adds_a_caveat_without_any_flag() -> None:
    qc = _qc(2.0, growth_sensitivity={"linking": {"medians_um_min": [18.0, 20.5]}, "threshold": None})
    growth = trust.assess_trust(qc, _summary(20.0), [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["caveats"][0]["code"] == "growth_rate_setting_sensitive"
    assert "18.0 to 20.5 µm/min across linking distances" in growth["line"]


def test_no_rate_at_any_other_linking_distance_is_not_read_as_no_effect() -> None:
    qc = _qc(2.0, growth_sensitivity={"linking": {"medians_um_min": []}, "threshold": None})
    growth = trust.assess_trust(qc, _summary(20.0), [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["caveats"][0]["code"] == "growth_rate_linking_unmeasured"


def test_a_threshold_sweep_with_no_rate_replaces_the_hand_count() -> None:
    qc = _qc(2.0, growth_sensitivity={
        "linking": {"medians_um_min": [20.1]},
        "threshold": {"tried_snr": [3.76, 7.1], "reference_snr": 4.7, "medians_um_min": []},
    })
    growth = trust.assess_trust(qc, _summary(20.0), [THRESHOLD])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "counting" not in growth["line"]
    assert "untested: thresholds 3.8 and 7.1 gave no rate, so its effect is unknown" in growth["caveats"][0]["reason"]


def test_a_threshold_sweep_within_the_error_clears_the_growth_caveat_only() -> None:
    qc = _qc(2.0, growth_sensitivity={
        "linking": {"medians_um_min": [20.1]},
        "threshold": {"tried_snr": [3.8, 7.1], "reference_snr": 4.7, "medians_um_min": [19.8, 20.3]},
    })
    block = trust.assess_trust({**qc, "comet_mode": True}, _summary(20.0), [THRESHOLD])
    assert block["growth_rate"]["status"] == "usable"
    # Comet disappearance still depends on recall, so the flag stays a caveat there.
    assert "detection_count_threshold_dependent" not in block["routine_notes"]
    assert any(r["code"] == "detection_count_threshold_dependent" for r in block["event_rates"]["caveats"])


def test_an_uncalibrated_input_prints_no_simulated_error() -> None:
    flag = Flag("warn", "z_projection_2d", "The focal planes were merged into one image; treat speeds as 2-D estimates. Detail.")
    growth = trust.assess_trust(_qc(2.0), _summary(), [flag])["growth_rate"]
    assert "no simulated error covers this input" in growth["line"]
    assert "expected error about" not in growth["line"]


@pytest.mark.parametrize("code", trust.UNCALIBRATED_GROWTH_CAVEATS)
def test_the_stated_error_is_none_for_every_input_the_simulation_does_not_cover(code) -> None:
    """The ``mtrack track`` reply reads this function, so it withholds the error with the trust line."""
    qc, summary = _qc(2.0), _summary()
    assert trust.expected_error_percent(qc, summary) == 4.0
    caveat = {"code": code, "source": "flag", "reason": "Detail."}
    assert trust.stated_error_percent(qc, summary, [caveat]) is None
    assert trust.stated_error_percent(qc, summary, []) == 4.0
    other = {"code": "few_tracks", "source": "flag", "reason": "Detail."}
    assert trust.stated_error_percent(qc, summary, [other]) == 4.0


def test_the_line_says_which_distance_the_search_chose_and_why() -> None:
    qc = _qc(2.0, linking_search={"tried_px": [12.07, 9.1], "chosen_px": 9.1,
                                  "first_reason": "linking_too_permissive", "outcome": "passed"},
             linking_distance_px=9.1, linking_distance_um=0.91)
    growth = trust.assess_trust(qc, _summary(), [])["growth_rate"]
    assert "linking distance 0.91 µm (9.1 px), set because 12.1 px joined neighbouring spots" in growth["line"]


def test_a_search_that_found_no_distance_lists_what_it_tested() -> None:
    qc = _qc(2.0, linking_search={"tried_px": [10.0, 9.5, 9.3], "chosen_px": 9.3,
                                  "first_reason": "linking_too_permissive", "outcome": "no_distance"},
             fraction_detections_with_same_frame_neighbour_inside_gate=0.6)
    flag = Flag("warn", "linking_too_permissive", trust.CROWDING_OPENING + " Detail.")
    growth = trust.assess_trust(qc, _summary(), [flag])["growth_rate"]
    assert growth["status"] == "withheld"
    assert growth["line"] == (
        "Growth rate withheld: comets are too close together to follow from frame to frame; "
        "image faster (shorter frame interval)."
    )
    assert growth["next_step"] == (
        "image faster (shorter frame interval): no linking distance from 9.3 to 10.0 px gave a rate."
    )


def test_usable_next_step_hands_nothing_back() -> None:
    for flags in ([], [ZIGZAG]):
        block = trust.assess_trust(_qc(2.0), _summary(), flags)
        assert "by eye" not in block["growth_rate"]["next_step"]
        assert "by eye" not in block["event_rates"]["next_step"]


def test_tolerated_unresolved_reversals_are_a_fact_not_a_by_eye_check() -> None:
    # A small share can still move a bimodal median far, and
    # the affected fits are not recorded, so it stays a caveat.
    summary = {**_summary(), "dynamics": {"phase_sampling_resolution": {
        "n_growth_segments_with_unresolved_reversals": 2, "n_growth_segments": 200,
        "growth_rate_contains_unresolved_reversals": True}}}
    qc = _qc(2.0, catastrophe_sampling_collapse_suspected=True, comet_mode=True)
    growth = trust.assess_trust(qc, summary, [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "check" not in growth["line"].lower()


def test_a_step_outside_the_calibrated_range_claims_no_error() -> None:
    # 2 µm/min at 0.7 px per frame: simulated medians ran 11% high there.
    qc = _qc(7.0)  # 2 µm/min -> 0.7 px per frame
    summary = _summary(2.0)
    assert trust.expected_error_percent(qc, summary) is None
    growth = trust.assess_trust(qc, summary, [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["caveats"][0]["code"] == "growth_rate_error_uncalibrated"
    # At 40 words the clause that restates the caveat gives way.
    assert "no simulated movie covers 0.7 px per frame" in growth["line"]
    assert "±" not in growth["line"]


def test_the_search_start_is_in_the_range_but_is_not_another_setting() -> None:
    # A withheld automatic run must not stand in for a re-run.
    qc = _qc(2.0, growth_sensitivity={"linking": {
        "medians_um_min": [], "search_start": {"distance_px": 8.0, "median_um_min": 20.6}},
        "threshold": None})
    growth = trust.assess_trust(qc, _summary(20.0), [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["caveats"][0]["code"] == "growth_rate_linking_unmeasured"
    assert "20.0 to 20.6 µm/min across linking distances" in growth["line"]


# --------------------------------------------------------------------------- #
# The crowding radius of the motion linker
# --------------------------------------------------------------------------- #


def _straight_tracks(n_tracks: int, jitter: float, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for track in range(n_tracks):
        for frame in range(10):
            rows.append({"track_id": track, "frame": frame,
                         "y_px": 20.0 * track + 3.0 * frame + rng.normal(0, jitter),
                         "x_px": 5.0 + rng.normal(0, jitter), "gap": False})
    return pd.DataFrame(rows)


def test_the_crowding_radius_is_twice_the_motion_miss_capped_at_the_gate() -> None:
    radius, source, p95 = qcmod._crowding_radius(_straight_tracks(5, 0.2), 10.0, {"method": "lap_motion"})
    assert source == "prediction_residual"
    assert radius == pytest.approx(2.0 * p95)
    assert radius < 10.0
    capped, _source, wide = qcmod._crowding_radius(_straight_tracks(5, 3.0), 4.0, {"method": "lap_motion"})
    assert wide * 2.0 > 4.0 and capped == 4.0


def test_other_linkers_and_short_tracks_keep_the_gate() -> None:
    assert qcmod._crowding_radius(_straight_tracks(5, 0.2), 10.0, {"method": "lap_brownian"})[:2] == (10.0, "linking_distance")
    few = _straight_tracks(2, 0.2).query("frame < 4")
    assert qcmod._crowding_radius(few, 10.0, {"method": "lap_motion"})[:2] == (10.0, "linking_distance")


def test_crowding_fired_reads_the_motion_radius_when_recorded() -> None:
    qc = {"crowding_radius_source": "prediction_residual",
          "fraction_detections_with_competitor_inside_crowding_radius": 0.05,
          "fraction_detections_with_same_frame_neighbour_inside_gate": 0.6}
    assert trust.crowding_fired(qc) is False
    qc["fraction_detections_with_competitor_inside_crowding_radius"] = 0.4
    assert trust.crowding_fired(qc) is True
    del qc["crowding_radius_source"]
    qc["fraction_detections_with_competitor_inside_crowding_radius"] = 0.05
    assert trust.crowding_fired(qc) is True


def test_growth_without_flagged_tracks_drops_only_the_named_tracks() -> None:
    segments = pd.DataFrame({
        "track_id": [1, 1, 2, 3, 4],
        "kind": ["growth", "growth", "growth", "growth", "pause"],
        "speed_um_min": [10.0, 12.0, 30.0, 14.0, 0.0],
    })
    out = qcmod.growth_without_flagged_tracks(segments, {"path_speed_unreliable_track_ids": [2]})
    assert out["median_all_segments_um_min"] == pytest.approx(13.0)
    assert out["median_without_um_min"] == pytest.approx(12.0)
    assert out["ratio"] == pytest.approx(12.0 / 13.0)
    assert out["n_segments_left_out"] == 1
    assert qcmod.growth_without_flagged_tracks(segments, {}) is None


def test_a_floor_set_gate_is_not_labelled_clamped_to_biology() -> None:
    # a1-math F7: at 0.1 s frames 60 µm/min is 0.93 px, under the 2 px floor.
    from mtrack.link import speed_to_px_per_frame, suggest_max_distance_px
    from mtrack.types import Calibration

    rows = [{"frame": frame, "det_id": 4 * frame + k,
             "y_px": 20.0 + 60 * k + 30.0 * frame, "x_px": 20.0 + 25.0 * frame}
            for frame in range(6) for k in range(4)]
    fast = Calibration(pixel_size_um=0.107, frame_interval_s=0.1, source="user")
    gate, diag = suggest_max_distance_px(pd.DataFrame(rows), calib=fast, max_speed_um_min=60.0)
    assert speed_to_px_per_frame(60.0, fast) < 2.0
    assert gate == pytest.approx(2.0)
    assert diag["source"] == "floor_exceeds_biology"
    assert "localisation floor" in diag["clamp_reason"]


def test_reversal_fits_that_move_a_bimodal_median_stay_a_caveat() -> None:
    # 48 fits at 10, 52 at 30, four of the 30s reversed; the
    # median falls from 30 to 20 without them.
    segments = pd.DataFrame({
        "track_id": list(range(100)), "segment_index": [0] * 100,
        "kind": ["growth"] * 100, "speed_um_min": [10.0] * 48 + [30.0] * 52,
    })
    summary = {"growth_rate_um_min": {"median": 30.0, "n": 100, "n_tracks_contributing": 100},
               "dynamics": {"phase_sampling_resolution": {
                   "n_growth_segments_with_unresolved_reversals": 4, "n_growth_segments": 100,
                   "growth_rate_contains_unresolved_reversals": True,
                   "growth_segments_with_unresolved_reversals": [[96, 0], [97, 0], [98, 0], [99, 0]]}}}
    measured = qcmod.growth_without_reversal_fits(segments, summary)
    assert measured["median_without_um_min"] == pytest.approx(20.0)
    qc = _qc(2.0 * 20.0 / 30.0, catastrophe_sampling_collapse_suspected=True,
             growth_without_reversal_fits=measured)
    growth = trust.assess_trust(qc, summary, [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "moves 33.3% without the fits with an unresolved direction change" in growth["line"]


# --------------------------------------------------------------------------- #
# A stated error or a caveat; plain withheld lines; a line budget
# --------------------------------------------------------------------------- #


def test_a_rate_with_no_recorded_step_is_not_plain_usable() -> None:
    # A QC block without the step anchor must not print "usable" with no
    # error at all.
    qc = {k: v for k, v in _qc(2.0).items() if k != "expected_step_px_at_20um_min"}
    assert trust.expected_error_percent(qc, _summary()) is None
    growth = trust.assess_trust(qc, _summary(), [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert [c["code"] for c in growth["caveats"]] == ["growth_rate_error_uncalibrated"]
    assert growth["line"].endswith("no step per frame is recorded, so the expected error is unknown.")


def test_the_linking_caveat_names_the_doubt_and_what_to_do_in_fourteen_words() -> None:
    qc = _qc(2.0, growth_sensitivity={"linking": {"medians_um_min": []}, "threshold": None},
             linking_distance_px=6.0, linking_distance_um=0.6)
    growth = trust.assess_trust(qc, _summary(), [])["growth_rate"]
    clause = growth["line"].rsplit("; ", 1)[1]
    assert clause == "linking distance 0.60 µm unchecked: re-run at another distance to compare."
    assert len(clause.split()) <= 14


# The taxol cell 0 record: four re-links around 5.5 px, none printed a rate.
TAXOL_CELL0_RECORD = {
    "growth_sensitivity": {"linking": {"factors": [0.8, 1.25, 0.9, 1.1], "distances_px": [],
                                       "medians_um_min": [],
                                       "search_start": {"distance_px": 5.7836, "median_um_min": 15.86}},
                           "threshold": None},
    "linking_search": {"tried_px": [5.7836, 5.5], "chosen_px": 5.5,
                       "first_reason": "linking_too_permissive", "outcome": "passed"},
}


@pytest.mark.parametrize("record", [
    TAXOL_CELL0_RECORD,
    # A search that tried two distances, with no re-link factors recorded.
    {"growth_sensitivity": {"linking": {"medians_um_min": []}, "threshold": None},
     "linking_search": {"tried_px": [6.5, 6.0], "chosen_px": 6.0,
                        "first_reason": "linking_too_permissive", "outcome": "passed"}},
])
def test_the_linking_caveat_gives_no_re_run_advice_when_the_call_re_ran(record) -> None:
    qc = _qc(2.0, linking_distance_px=6.0, linking_distance_um=0.6, **record)
    growth = trust.assess_trust(qc, _summary(), [])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    reason, = [c["reason"] for c in growth["caveats"] if c["code"] == "growth_rate_linking_unmeasured"]
    assert reason == "The rate was not confirmed at other linking distances."
    assert "re-run" not in growth["line"]


def test_a_revision_11_block_with_the_old_linking_sentence_is_reassessed() -> None:
    """Revision 11 stored "re-run at another distance" for a call that had re-run."""
    from types import SimpleNamespace

    old_sentence = "Linking distance 0.60 µm unchecked: re-run at another distance to compare."
    new_sentence = "The rate was not confirmed at other linking distances."
    qc = _qc(2.0, linking_distance_px=6.0, linking_distance_um=0.6, **TAXOL_CELL0_RECORD)
    stored = trust.assess_trust(qc, _summary(), [])
    for caveat in stored["growth_rate"]["caveats"]:
        caveat["reason"] = caveat["reason"].replace(new_sentence, old_sentence)
    assert old_sentence in [c["reason"] for c in stored["growth_rate"]["caveats"]]
    result = SimpleNamespace(qc={**qc, "trust": stored, "trust_rules_revision": 11},
                             summary=_summary(), flags=[], calib=None, source=None, params=None)
    assert trust.TRUST_RULES_REVISION > 11
    reassessed = trust.trust_for_result(result)["growth_rate"]
    reason, = [c["reason"] for c in reassessed["caveats"] if c["code"] == "growth_rate_linking_unmeasured"]
    assert reason == new_sentence
    assert "re-run" not in reassessed["line"]


def test_the_next_step_asks_for_no_error_the_line_does_not_state() -> None:
    region = Flag("info", "roi_restricted",
                  "Region of interest only; divide per-area values by its area. Detail.")
    growth = trust.assess_trust(_qc(2.0), _summary(), [region])["growth_rate"]
    assert "no simulated error covers this input" in growth["line"]
    assert growth["next_step"] == "compare cells and experiments with mtrack table; the median's expected error is unknown."
    covered = trust.assess_trust(_qc(2.0), _summary(), [ZIGZAG])["growth_rate"]
    assert covered["next_step"] == "compare cells and experiments with mtrack table."
    plain = trust.assess_trust(_qc(2.0), _summary(), [])["growth_rate"]
    assert plain["next_step"] == "compare cells and experiments with mtrack table."


def test_every_status_line_stays_under_45_words() -> None:
    # Search clause + zigzag range + linking caveat: the longest neuron case.
    qc = _qc(2.0, growth_sensitivity={"linking": {"medians_um_min": []}, "threshold": None},
             linking_search={"tried_px": [12.07, 9.1], "chosen_px": 9.1,
                             "first_reason": "linking_too_permissive", "outcome": "passed"},
             linking_distance_px=9.1, linking_distance_um=0.91,
             growth_without_flagged_tracks={"ratio": 1.02})
    growth = trust.assess_trust(qc, _summary(), [ZIGZAG])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert len(growth["line"].split()) <= trust.LINE_MAX_WORDS, growth["line"]
    assert "expected error about ±4%" in growth["line"]
    assert "not confirmed at other linking distances" in growth["line"]


def test_a_crowded_single_plane_says_comets_may_leave_the_plane() -> None:
    """Nothing in one plane shows z motion, so the line says comets may leave it."""
    qc = _qc(2.0, linking_search={"tried_px": [10.0, 9.5, 9.3], "chosen_px": 9.3,
                                  "first_reason": "linking_too_permissive", "outcome": "no_distance"},
             fraction_detections_with_same_frame_neighbour_inside_gate=0.6)
    flag = Flag("warn", "linking_too_permissive", trust.CROWDING_OPENING + " Detail.")
    plane = trust.assess_trust(qc, _summary(), [flag], params={"load": {"source_z_index": 32}})
    line = plane["growth_rate"]["line"]
    assert line == ("Growth rate withheld: comets are too close to follow and may leave "
                    "this plane between frames; image faster (shorter frame interval).")
    assert len(line.split(": ", 1)[1].split()) <= 20
    # The growth search was exhausted; the event rates still have a re-run
    # distance to name, so their line and next step agree on it.
    events = plane["event_rates"]
    if events["status"] == "withheld" and "re-run" in events["next_step"]:
        assert "image faster" not in events["line"], events


def test_a_crowded_plane_with_more_reasons_stays_within_twenty_words() -> None:
    qc = _qc(2.0, linking_search={"tried_px": [10.0, 9.5, 9.3], "chosen_px": 9.3,
                                  "first_reason": "linking_too_permissive", "outcome": "no_distance"},
             fraction_detections_with_same_frame_neighbour_inside_gate=0.6)
    flags = [Flag("warn", "linking_too_permissive", trust.CROWDING_OPENING + " Detail."),
             Flag("warn", "an_extension_code", "Something else is off; look at it. Detail.")]
    line = trust.assess_trust(qc, _summary(), flags, params={"load": {"source_z_index": 15}})[
        "growth_rate"]["line"]
    if "(+" in line:
        assert len(line.split(": ", 1)[1].split()) <= 20, line

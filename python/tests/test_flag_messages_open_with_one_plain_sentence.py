"""Each QC flag opens with a sentence of at most 15 words that identifies the finding and
its consequence. The measured detail follows. These tests check the Python messages
and the sentences carried through replies.
"""

from __future__ import annotations

import copy
import re

import numpy as np
import pandas as pd
import pytest

from mtrack import cli, curation, qc, synth
from mtrack.io import _physical_prose_axes
from mtrack.preprocess import estimate_drift_with_report
from mtrack.types import (
    DETECTION_COLUMNS,
    POINT_COLUMNS,
    QC_FLAG_LEVELS,
    SEGMENT_COLUMNS,
    Calibration,
    Flag,
    Movie,
    Result,
    SourceMeta,
    empty_frame,
)

from test_curation import _straight_result  # noqa: E402 - shared fixture, same directory

CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
ASSUMED = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="assumed")
MAX_WORDS = 15
#: A whole flag message, opening included.
MAX_MESSAGE_WORDS = 60
#: Terms that the opening sentence expresses in plain language.
BANNED = re.compile(r"\b(please|simply|just|easy|easily)\b", re.IGNORECASE)
#: A code identifier (``threshold_snr``, ``qc.median_speed_um_min``,
#: ``Calibration.source``) is jargon no opening has defined yet.
IDENTIFIER = re.compile(r"\w_\w|\w\.\w*[A-Za-z]")
REGION = {
    "n_polygons": 1,
    "area_px2": 6400.0,
    "area_um2": 73.3,
    "fraction_of_field": 0.25,
    "n_detections_before_roi": 40,
    "n_detections_outside_roi": 10,
    "n_tracks_ending_at_region_boundary": 2,
    "boundary_px": 3.0,
    "exit_extrapolation_frames": 1,
}
POPULATION = {"n_detections": 400, "n_tracks": 30, "n_tracks_analysed": 30}


def opening(message: str) -> tuple[str, str]:
    """The first sentence, and the explanation after it."""
    head, sep, rest = message.partition(". ")
    assert sep, f"no explanation follows the first sentence: {message!r}"
    return head + ".", rest


#: An opening whose cause clause starts with one of these is an instruction,
#: not a cause, and the trust line would quote it as the reason.
IMPERATIVE = re.compile(
    r"^(withhold|validate|check|count|divide|raise|do|don't|never|sweep|re-run|"
    r"rerun|run|use|set|improve|leave|inspect|report|quote|establish|verify|"
    r"keep|treat|supply|compare|measure|re-measure|analyse|analyze|omit|"
    r"lower|narrow|widen|acquire|reduce|review|restore|correct|try)\b",
    re.IGNORECASE,
)
#: Openings that describe the finding without giving advice. Pin the sentence
#: as well as the code so a different branch of the same flag is still checked.
FINDING_OPENINGS = {
    ("many_interpolated_points", "Many plotted positions were filled in across gaps without a detected spot."),
    ("linking_too_permissive", "Crowded spots make speeds and rates unreliable."),
    ("noise_dominated_tracking", "Some tracks zigzag, so the growth rate is given with its range across settings."),
    ("border_censoring_informative", "The disappearance rate is given with and without tracks ending at the image edge."),
    ("marker_mode_unrecorded", "The marker type is unrecorded, so shrinkage, rescue and dynamicity are unverified."),
    ("labelled_tip_mode_asserted", "The labelled-tip declaration is unchecked, and EB comets cannot establish shrinkage, rescue or catastrophe."),
    ("assistant_edits_unreviewed", "Unconfirmed assistant track decisions make this result assistant-curated."),
}


def assert_cause_then_action(flag: Flag, first: str) -> None:
    """The opening reads ``cause; action``, as ``mtrack.trust`` splits it."""
    if (flag.code, first) in FINDING_OPENINGS:
        return
    where = f"{flag.code}: {first!r}"
    cause, separator, action = first.partition("; ")
    assert separator, f"the opening needs 'cause; action' for the trust line: {where}"
    assert cause.strip() and action.strip(), where
    assert not IMPERATIVE.match(cause.strip()), f"the cause clause is an instruction: {where}"
    assert "withhold" not in cause.lower(), where


def assert_plain_opening(flag: Flag) -> str:
    first, rest = opening(flag.message)
    where = f"{flag.code}: {first!r}"
    assert_cause_then_action(flag, first)
    assert len(first.split()) <= MAX_WORDS, f"{len(first.split())} words, {where}"
    assert not BANNED.search(first), where
    assert not IDENTIFIER.search(first), where
    # The writer withholds a whole message that names a unit whose calibration
    # is unknown; an opening must not be the reason a message is withheld.
    assert _physical_prose_axes(first) == (False, False), where
    assert rest and not rest[0].islower(), f"the explanation must start a sentence: {where}"
    return first


def build(qc_block: dict, **kwargs) -> list[Flag]:
    options = dict(
        calib=CAL,
        short_track_fraction=0.25,
        linking_permissive_factor=2.0,
        min_mean_snr=3.0,
        max_drift_px_per_frame=0.5,
        min_analysed_tracks=20,
    )
    options.update(kwargs)
    return qc._build_flags(qc_block, **options)


def _with(**fields) -> dict:
    return {**POPULATION, **fields}


SLOPE = {
    "detection_count_log_slope": 3.4,
    "detection_count_log_slope_bracket_snr": [4.0, 6.0],
    "detection_count_log_slope_bracket_detections_per_frame": [80.0, 20.0],
    "detection_threshold_snr": 5.0,
    "detections_per_frame_at_threshold": 40.0,
}
SHORT = {
    "fraction_tracks_below_filter": 0.5,
    "n_tracks_removed_by_filter": 30,
    "n_tracks_before_filter": 60,
    "min_track_length_frames": 5,
    "p95_step_px": 3.0,
}
CEILING = {
    "catastrophe_sampling_ceiling_per_min": 2.0,
    "dynamics_min_phase_intervals": 3,
    "catastrophe_freq_upper_per_min": 1.5,
}
COLLAPSE = {
    **CEILING,
    "catastrophe_sampling_collapse_suspected": True,
    "dynamics_raw_axis_reversals_above_floor": 6,
    "dynamics_resolved_direction_reversals": 1,
    "dynamics_raw_step_displacement_floor_um": 0.1,
}
EXTERNAL = {"source": "external", "detector": "spotiflow", "detector_version": None,
            "threshold_sensitivity": "not_assessable"}

#: (label, qc block, keyword arguments). One entry per branch of every flag.
SCENARIOS = [
    ("no_calibration: pixel size assumed", _with(pixel_size_calibration="assumed",
     frame_interval_calibration="user"), {"calib": ASSUMED}),
    ("no_calibration: frame interval assumed", _with(pixel_size_calibration="user",
     frame_interval_calibration="assumed"), {"calib": ASSUMED}),
    ("no_calibration: axis unknown", _with(), {"calib": ASSUMED}),
    ("no_detections: region, supplied threshold", {"n_detections": 0,
     "analysis_region": REGION, "detection_threshold_snr": 7.0},
     {"threshold_suggestion": {"threshold_snr": 5.0, "was_used": False}}),
    ("no_detections: region, unmeasured threshold", {"n_detections": 0,
     "analysis_region": REGION, "detection_threshold_snr": 7.0},
     {"threshold_snr_source": "user"}),
    ("no_detections: region, measured threshold", {"n_detections": 0,
     "analysis_region": REGION, "detection_threshold_snr": 5.0},
     {"threshold_suggestion": {"threshold_snr": 5.0, "was_used": True}}),
    ("no_detections: external table empty", {"n_detections": 0,
     "detection_checks": {**EXTERNAL, "mean_snr": "not_assessable"}}, {}),
    ("no_detections: supplied threshold", {"n_detections": 0,
     "detection_threshold_snr": 100.0},
     {"threshold_suggestion": {"threshold_snr": 5.0, "was_used": False}}),
    ("no_detections: measured threshold", {"n_detections": 0,
     "detection_threshold_snr": 5.0},
     {"threshold_suggestion": {"threshold_snr": 5.0, "was_used": True}}),
    ("no_detections: nothing measured", {"n_detections": 0,
     "detection_threshold_snr": 100.0}, {}),
    ("few_tracks: unknown detection count", {"n_detections": None},
     {"detections_known": False}),
    ("few_tracks: linking made nothing", {"n_detections": 50}, {}),
    ("few_tracks: all below the length filter", {"n_detections": 50, "n_tracks": 8,
     "min_track_length_frames": 5}, {}),
    ("few_tracks: a few", _with(n_tracks_analysed=3), {}),
    ("few_tracks: growth segments under the floor", _with(), {"n_growth_segments": 8}),
    ("few_tracks: one growth segment", _with(), {"n_growth_segments": 1}),
    ("few_tracks: growth segments under the caveat bound", _with(), {"n_growth_segments": 29}),
    ("detection_count_threshold_dependent: slope", _with(**SLOPE), {}),
    ("detection_count_threshold_dependent: slope, region",
     _with(**SLOPE, analysis_region=REGION), {}),
    ("detection_count_threshold_dependent: no plateau", _with(
     detection_threshold_source="static_background", detection_threshold_snr=9.0,
     detections_per_frame_at_threshold=30.0), {}),
    ("detection_count_threshold_dependent: no plateau, unresolved", _with(
     detection_threshold_source="static_background_unresolved",
     detection_count_log_slope=1.2, detection_threshold_snr=12.0,
     detections_per_frame_at_threshold=30.0), {}),
    ("many_short_tracks: length filter", _with(**SHORT), {}),
    ("many_short_tracks: displacement filter", _with(**SHORT, min_displacement_px=2.0), {}),
    ("many_short_tracks: points include short tracks", _with(
     **SHORT, track_filter_count_source="points_include_below-filter_tracks"), {}),
    ("many_interpolated_points", _with(fraction_gap_points=0.4, n_gap_points=40,
     n_track_points=100), {}),
    ("linking_too_permissive: crowding", _with(
     fraction_detections_with_same_frame_neighbour_inside_gate=0.5,
     within_frame_nn_median_px=4.0, linking_gate_vs_within_frame_nn_median=2.0,
     linking_distance_px=8.0, n_detections_with_same_frame_neighbour_inside_gate=200,
     n_detections_evaluated_for_within_frame_nn=400,
     linking_gate_vs_expected_step=4.0, linking_gate_vs_p95_step=3.0), {}),
    ("linking_too_permissive: gate beyond any speed", _with(
     linking_gate_vs_p95_step=1.5, linking_gate_vs_expected_step=4.0,
     linking_distance_px=10.0, linking_distance_um_min=32.0,
     expected_step_px_at_20um_min=2.5), {}),
    ("linking_too_permissive: residual allowance beyond any speed", _with(
     linking_gate_type="prediction_residual", linking_gate_vs_p95_step=1.5,
     linking_gate_vs_expected_step=4.0, linking_distance_px=10.0,
     linking_distance_um_min=32.0, expected_step_px_at_20um_min=2.5), {}),
    ("linking_too_permissive: gate wide against steps", _with(
     linking_gate_vs_p95_step=3.0, linking_distance_px=9.0, p95_step_px=3.0), {}),
    ("linking_too_permissive: merged tracks", _with(
     fraction_tracks_suspect_merge=0.3, confinement_ratio_median=0.8), {}),
    ("low_snr", _with(mean_snr=2.0), {}),
    ("drift_not_estimable", _with(drift_attempted=True, drift_estimable=False,
     drift_reject_reason="no coherent registration"), {}),
    ("drift_uncorrected", _with(drift_magnitude_px_per_frame=1.0,
     drift_px_per_frame=[1.0, 0.0], physical_rate_calibrated=True), {}),
    ("drift_uncorrected: region", _with(drift_magnitude_px_per_frame=1.0,
     drift_px_per_frame=[1.0, 0.0], analysis_region=REGION), {}),
    ("drift_uncorrected: no track", {"n_detections": 50, "n_tracks": 0,
     "drift_magnitude_px_per_frame": 1.0, "drift_px_per_frame": [1.0, 0.0]}, {}),
    ("implausible_speed", _with(), {"plausibility_speed": 60.0,
     "plausibility_speed_source": "fitted_growth_rate",
     "band": qc.PLAUSIBLE_SPEED_UM_MIN["in_cell_comet"]}),
    ("noise_dominated_tracking: excluded tracks", _with(
     n_tracks_path_speed_unreliable=3, n_tracks_high_path_inflation=5,
     path_length_inflation=1.5), {}),
    ("noise_dominated_tracking: population", _with(path_length_inflation=2.0), {}),
    ("catastrophe_bracket_inverted", _with(catastrophe_bracket_inverted=True,
     catastrophe_n_events_lower=9, catastrophe_n_events_upper=3), {}),
    ("dynamics_below_phase_resolution", _with(dynamics_phase_quantities_observable=False,
     dynamics_max_raw_axis_excursion_um=0.4, dynamics_raw_excursion_floor_um=0.2), {}),
    ("catastrophe_near_sampling_ceiling: collapse", _with(**COLLAPSE), {}),
    ("catastrophe_near_sampling_ceiling: collapse, circular noise", _with(
     **COLLAPSE, dynamics_reversal_floor_basis=(
         "phase_displacement_floor_estimated_noise_conflict"),
     dynamics_raw_step_noise_floor_um=0.3), {}),
    ("catastrophe_near_sampling_ceiling: near", _with(
     **CEILING, catastrophe_near_sampling_ceiling=True), {}),
    ("catastrophe_near_sampling_ceiling: above", _with(
     **CEILING, catastrophe_near_sampling_ceiling=True,
     catastrophe_exceeds_sampling_ceiling=True), {}),
    ("catastrophe_near_sampling_ceiling: near, comets", _with(
     **CEILING, catastrophe_near_sampling_ceiling=True, comet_mode=True),
     {"n_segments": 12}),
    ("catastrophe_near_sampling_ceiling: collapse, comets", _with(
     **COLLAPSE, comet_mode=True), {"n_segments": 12}),
    ("border_censoring_informative", _with(comet_mode=True, border_terminations=4,
     border_px=5.0), {"n_segments": 12}),
    ("marker_mode_unrecorded", _with(comet_mode=None), {"n_segments": 12}),
    ("segments_from_comets: measured", _with(comet_mode=True), {"n_segments": 12}),
    ("segments_from_comets: withheld", _with(comet_mode=True),
     {"n_segments": 0, "dynamics_withheld_after_geometry_edit": True}),
    ("segments_from_comets: none", _with(comet_mode=True), {"n_segments": 0}),
    ("labelled_tip_mode_asserted: measured", _with(comet_mode=False),
     {"n_segments": 12, "labelled_tip_mode_asserted": True}),
    ("labelled_tip_mode_asserted: withheld", _with(comet_mode=False),
     {"n_segments": 0, "labelled_tip_mode_asserted": True,
      "dynamics_withheld_after_geometry_edit": True}),
    ("labelled_tip_mode_asserted: none", _with(comet_mode=False),
     {"n_segments": 0, "labelled_tip_mode_asserted": True}),
    ("detection_quality_unassessed: snr supplied", _with(
     detection_checks={**EXTERNAL, "mean_snr": "computed_from_supplied_snr"}), {}),
    ("detection_quality_unassessed: snr empty", _with(
     detection_checks={**EXTERNAL, "mean_snr": "no_finite_values"}), {}),
    ("roi_restricted: comets", _with(analysis_region=REGION, comet_mode=True),
     {"n_segments": 12, "roi_shapes": ["rectangle"]}),
    ("padding_excluded", _with(padding_excluded={"n_pixels": 1365, "fraction": 0.0202}), {}),
]


@pytest.mark.parametrize(
    ("qc_block", "kwargs"),
    [pytest.param(block, kwargs, id=label) for label, block, kwargs in SCENARIOS],
)
def test_each_qc_branch_opens_with_one_plain_sentence(qc_block, kwargs) -> None:
    flags = build(copy.deepcopy(qc_block), **kwargs)
    assert flags
    for flag in flags:
        assert_plain_opening(flag)


@pytest.mark.parametrize(
    ("qc_block", "kwargs"),
    [pytest.param(block, kwargs, id=label) for label, block, kwargs in SCENARIOS],
)
def test_each_qc_branch_fits_sixty_words(qc_block, kwargs) -> None:
    for flag in build(copy.deepcopy(qc_block), **kwargs):
        assert len(flag.message.split()) <= MAX_MESSAGE_WORDS, (flag.code, flag.message)
        assert not re.search(r"\([^)]*\(", flag.message), flag.message


def test_region_and_circular_noise_detail_also_fit_sixty_words() -> None:
    for block, kwargs in (
        (_with(**SLOPE, analysis_region=REGION, comet_mode=True),
         {"n_segments": 12, "roi_shapes": ["rectangle"]}),
        (_with(**COLLAPSE, comet_mode=True,
               catastrophe_sampling_ceiling_basis="comet_track_minimum",
               dynamics_min_track_intervals=4,
               dynamics_reversal_floor_basis="phase_displacement_floor_estimated_noise_conflict",
               dynamics_raw_step_noise_floor_um=0.3), {"n_segments": 12}),
    ):
        for flag in build(copy.deepcopy(block), **kwargs):
            assert len(flag.message.split()) <= MAX_MESSAGE_WORDS, (flag.code, flag.message)


@pytest.mark.parametrize("gate_type", ["displacement", "prediction_residual"])
def test_all_linking_triggers_fit_without_repeating_the_primary(gate_type) -> None:
    block, kwargs = next((b, k) for label, b, k in SCENARIOS
                         if label == "linking_too_permissive: crowding")
    flags = build({**block, "linking_gate_type": gate_type,
                   "fraction_tracks_suspect_merge": 0.3}, **kwargs)
    flag, = (f for f in flags if f.code == "linking_too_permissive")
    assert len(flag.message.split()) <= MAX_MESSAGE_WORDS, flag.message
    # The crowding trigger gives the main text, so the tail must not repeat it.
    assert flag.message.count("50%") == 1, flag.message
    for evidence in ("200 of 400", "distance 4.0x a 20 µm/min step",
                     "distance 3.0x the 95th-percentile step",
                     "30% of tracks look merged"):
        assert evidence in flag.message, flag.message


#: Flags whose supporting detail must read as a sentence.
DETAIL_CODES = {
    "linking_too_permissive",
    "noise_dominated_tracking",
    "catastrophe_near_sampling_ceiling",
    "roi_restricted",
    "detection_count_threshold_dependent",
}
#: Shorthand a biologist cannot read: a unit as an exponent, a comparison glued
#: to a number, a fraction of two counts, and the code's own names for ratios.
TELEGRAPHIC = re.compile(r"min\^-1|\d%?[x>]>|>=|\d/\d|\bp95\b|peaks/frame|\bgate/|\banchor \d")


def test_the_detail_of_five_flags_reads_as_sentences_with_numbers() -> None:
    """The text after the opening gives the measured numbers in sentences."""
    block, kwargs = next((b, k) for label, b, k in SCENARIOS
                         if label == "linking_too_permissive: crowding")
    everything = [(label, qc_block, kw) for label, qc_block, kw in SCENARIOS]
    everything.append(("all linking triggers", {**block, "fraction_tracks_suspect_merge": 0.3}, kwargs))
    seen: set[str] = set()
    for label, qc_block, kw in everything:
        for flag in build(copy.deepcopy(qc_block), **kw):
            if flag.code not in DETAIL_CODES:
                continue
            seen.add(flag.code)
            first, detail = opening(flag.message)
            where = f"{label}: {detail!r}"
            assert not TELEGRAPHIC.search(detail), where
            assert re.search(r"\d", detail), f"the detail gives no number: {where}"
            # Every semicolon-separated piece reads as words, not a bare operand list.
            assert not re.search(r"(?:^|; )[a-z_/]+ \d[\d.]*x?(?:;|\.$)", detail), where
    assert seen == DETAIL_CODES, DETAIL_CODES - seen


@pytest.mark.parametrize("preset", synth.PRESETS)
def test_simulator_flag_messages_fit_sixty_words(preset) -> None:
    """Exercise the complete default pipeline, including drift rejection detail."""
    movie, _truth = synth.simulate_preset(preset)
    result = cli.track(movie, compute_hash=False)
    assert result.flags, preset
    for flag in result.flags:
        words = len(flag.message.split())
        assert words <= 60, f"{preset}/{flag.code}: {words} words: {flag.message}"


@pytest.mark.parametrize("cause", ["featureless_previous", "featureless_first",
                                   "cumulative", "incoherent"])
def test_drift_failure_details_also_fit_sixty_words(monkeypatch, cause) -> None:
    n_frames = 10 if cause.startswith("featureless") else 4
    frame = (np.ones((32, 32)) if cause.startswith("featureless")
             else np.indices((32, 32)).sum(axis=0))
    movie = Movie(frames=np.stack([frame] * n_frames).astype(np.float32), calib=CAL,
                  meta=SourceMeta(filename="drift.npy", n_frames=n_frames,
                                  height_px=32, width_px=32, dtype="float32"))
    options = {"reference": "first"} if cause.endswith("first") or cause == "incoherent" else {}
    if cause == "cumulative":
        options["max_drift_px_per_frame"] = 10.0
    monkeypatch.setattr("skimage.registration.phase_cross_correlation",
                        lambda *args, **kwargs: (np.array([9.0, 0.0]) if cause == "cumulative"
                                                else np.zeros(2), 0.0,
                                                np.pi if cause == "incoherent" else 0.0))
    _shifts, report = estimate_drift_with_report(movie, **options)
    assert report["estimable"] is False
    flags = build(_with(drift_attempted=True, drift_estimable=False,
                        drift_reject_reason=report["reason"]))
    flag, = (f for f in flags if f.code == "drift_not_estimable")
    assert len(flag.message.split()) <= MAX_MESSAGE_WORDS, flag.message
    assert "reference_movie, fiducials or tracks" in flag.message[:399]


def test_the_walk_reaches_every_flag_qc_raises_and_every_distinct_opening() -> None:
    """The scenarios above are the whole of ``_build_flags``: every code it can
    raise appears, so a new flag without an opening fails here."""
    openings: dict[str, set[str]] = {}
    for _label, block, kwargs in SCENARIOS:
        for flag in build(copy.deepcopy(block), **kwargs):
            openings.setdefault(flag.code, set()).add(assert_plain_opening(flag))
    raised_elsewhere = {
        # The command line and curation raise these; see the tests below.
        "dynamics_skipped_no_calibration",
        "orientation_unresolved",
        "human_curated",
        "assistant_edits_unreviewed",
        "dynamics_stale_after_curation",
        "curation_log_inconsistent",
        "z_projection_2d",
        "z_plane_2d",
        "z_scan_time",
        "pixels_resampled",
        "pixel_y_assumed",
        # cli.track raises it for supplied tracks; tests/test_interop.py.
        "linking_external",
    }
    assert set(openings) == set(QC_FLAG_LEVELS) - raised_elsewhere
    for code, sentence in FINDING_OPENINGS:
        if code in openings:
            assert sentence in openings[code]
    # Causes that need different advice get different openings.
    assert len(openings["no_detections"]) == 7
    assert len(openings["linking_too_permissive"]) == 5
    assert len(openings["few_tracks"]) == 9


def _messages(label: str) -> dict[str, str]:
    block, kwargs = next((b, k) for name, b, k in SCENARIOS if name == label)
    return {f.code: f.message for f in build(copy.deepcopy(block), **kwargs)}


@pytest.mark.parametrize(("label", "actions"), [
    ("no_detections: region, supplied threshold",
     ("use the measured threshold", "re-run at 5 or omit threshold_snr", "(y,x) vertices")),
    ("no_detections: region, unmeasured threshold",
     ("mtrack suggest", "auto_params on without threshold_snr", "(y,x) vertices")),
    ("no_detections: region, measured threshold",
     ("analyse the whole field", "The detector is not what to change", "(y,x) vertices")),
    ("no_detections: external table empty",
     ("no rows for these frames; check it belongs to this movie",)),
    ("no_detections: supplied threshold",
     ("re-run at the one mtrack measured", "Re-run at measured threshold_snr=5",
      "or omit threshold_snr")),
    ("no_detections: measured threshold",
     ("even at the measured threshold", "check the channel, z-plane and background",
      "lower values risk noise")),
    ("no_detections: nothing measured",
     ("run `mtrack suggest`", "omitting threshold_snr")),
])
def test_all_seven_empty_run_remedies_fit_first_399_characters(label, actions) -> None:
    message = _messages(label)["no_detections"]
    for action in actions:
        assert action in message[:399], (label, action, message)
    assert "pooling cells/fields cannot help" in message.lower(), message


def test_openings_say_only_what_their_branch_supports() -> None:
    flags = _messages("no_detections: region, measured threshold")
    # The measured threshold was used, so the region, not the threshold, is the cause.
    assert "threshold" not in opening(flags["no_detections"])[0]
    crowded = _messages("linking_too_permissive: crowding")
    assert opening(crowded["linking_too_permissive"])[0] == (
        "Crowded spots make speeds and rates unreliable."
    )
    # The explanation preserves the measured crowding evidence.
    assert opening(crowded["linking_too_permissive"])[1].startswith(
        "50% of detections (200 of 400) have same-frame neighbours within the 8.0 px "
        "linking distance."
    )


def test_comet_event_rates_have_one_name() -> None:
    """In comet mode the trust line calls the event rates comet disappearance
    rates; the flags that open on them use the same name, and labelled-tip
    runs keep "catastrophe". Codes and levels do not change."""
    for label, code in (
        ("catastrophe_near_sampling_ceiling: near, comets", "catastrophe_near_sampling_ceiling"),
        ("catastrophe_near_sampling_ceiling: collapse, comets", "catastrophe_near_sampling_ceiling"),
        ("catastrophe_bracket_inverted", "catastrophe_bracket_inverted"),
    ):
        block, kwargs = next((b, k) for name, b, k in SCENARIOS if name == label)
        flag = next(f for f in build(copy.deepcopy(block), **kwargs) if f.code == code)
        assert flag.level == "warn"
        first = opening(flag.message)[0]
        assert "comet disappearance" in first, (label, first)
        assert "comet-disappearance" not in flag.message, (label, flag.message)
        assert "catastrophe rate" not in flag.message, (label, flag.message)
        assert "catastrophe estimate" not in flag.message, (label, flag.message)
    near = _messages("catastrophe_near_sampling_ceiling: near, comets")
    assert "The upper estimate, from unexplained track endings, is 1.5 per min" in near[
        "catastrophe_near_sampling_ceiling"
    ]
    labelled = _messages("catastrophe_near_sampling_ceiling: near")
    assert opening(labelled["catastrophe_near_sampling_ceiling"])[0].startswith(
        "The catastrophe rate is near the highest resolvable rate"
    )


def _fallback_result(**params) -> Result:
    return Result(
        source=SourceMeta(filename="synthetic.npy", n_frames=10, height_px=64, width_px=64),
        calib=params.pop("calib", CAL),
        params={
            "link": {"max_distance_px": 7.0, "min_track_length_frames": 5},
            "preprocess": params.pop("preprocess", {}),
            "detect": {"threshold_snr": 100.0},
            **params,
        },
        detections=empty_frame(DETECTION_COLUMNS),
        points=empty_frame(POINT_COLUMNS),
    )


@pytest.mark.parametrize(
    "params",
    [
        {"detect_suggestion": {"threshold_snr": 5.0}},
        {},
        {"roi": {"n_detections_before_roi": 12}},
        {"detect": {"source": "external", "detector": {"name": "spotiflow"}}},
        {"calib": ASSUMED, "preprocess": {"drift_estimable": False}},
        {"preprocess": {"drift_px_per_frame": [1.0, 0.0], "drift_estimable": True}},
    ],
)
def test_the_fallback_qc_flags_open_with_one_plain_sentence(params) -> None:
    result = _fallback_result(**copy.deepcopy(params))
    cli._fallback_qc(result, empty_frame(POINT_COLUMNS))
    assert result.flags
    for flag in result.flags:
        assert_plain_opening(flag)


@pytest.mark.parametrize("region", [False, True])
def test_the_fallback_flags_for_a_small_population_open_plainly(region) -> None:
    result = _straight_result(n_tracks=3)
    result.detections = result.detections.assign(snr=2.0)
    result.params = dict(
        result.params,
        preprocess={"drift_px_per_frame": [1.0, 0.0], "drift_estimable": True},
        **({"roi": {"n_detections_before_roi": 36}} if region else {}),
    )
    # Two of the three linked tracks are shorter than the length filter.
    unfiltered = result.points[
        (result.points["track_id"] == 2) | (result.points["frame"] < 2)
    ]
    cli._fallback_qc(result, unfiltered)
    codes = {flag.code for flag in result.flags}
    assert {"few_tracks", "low_snr", "many_short_tracks", "drift_uncorrected"} <= codes, codes
    for flag in result.flags:
        assert_plain_opening(flag)


@pytest.fixture(scope="module")
def easy_movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    return movie


def test_the_skipped_dynamics_flags_open_with_one_plain_sentence(easy_movie) -> None:
    uncalibrated = cli.track(easy_movie.frames, axes="TYX", frame_interval_s=2.0,
                             compute_hash=False)
    unresolved = cli.track(easy_movie, comet_mode=False, method="dog",
                           pixel_size_um=0.1, frame_interval_s=2.0, compute_hash=False)
    skipped = {
        f.code: f for result in (uncalibrated, unresolved) for f in result.flags
        if f.code in {"dynamics_skipped_no_calibration", "orientation_unresolved"}
    }
    assert set(skipped) == {"dynamics_skipped_no_calibration", "orientation_unresolved"}
    for flag in skipped.values():
        first, rest = opening(flag.message)
        assert_plain_opening(flag)
        assert rest.startswith("Dynamic-instability segmentation was not run")
    # The recorded reason is unchanged: only the flag gains the opening.
    assert uncalibrated.qc["dynamics_skipped_reason"].startswith(
        "Dynamic-instability segmentation was not run"
    )


PERSON = {"kind": "human", "name": "A Curator"}
ASSISTANT = {"kind": "assistant", "name": "Claude"}
T0 = "2026-11-13T09:00:00Z"


def _measured(result: Result) -> Result:
    result.segments = pd.DataFrame(
        [
            {
                "track_id": tid, "segment_index": 0, "kind": "growth",
                "start_frame": 0, "end_frame": 11, "duration_s": 22.0,
                "length_um": 3.6, "speed_um_min": 9.8, "r2": 0.99,
            }
            for tid in range(4)
        ],
        columns=list(SEGMENT_COLUMNS),
    )
    result.params = dict(
        result.params,
        measurement_contract={"marker_mode": "comet", "dynamics_status": "measured"},
        dynamics={"status": "ok", "comet_mode": True},
    )
    return result


def test_the_curation_flags_open_with_one_plain_sentence() -> None:
    result = _measured(_straight_result())
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result,
        log,
        [{"op": "move_point", "track_id": 1, "frame": 5, "y_px": 39.0, "x_px": 30.0}],
        author=PERSON,
        at=T0,
    )
    edit = curation.add_operations(
        result, edit.document, [{"op": "reject_track", "track_id": 2}],
        author=ASSISTANT, at=T0,
    )
    curated = curation.apply_curation(result, edit.document)
    # A log whose status map disagrees with its operations, replayed leniently.
    doc = copy.deepcopy(edit.document)
    doc["track_status"] = {"3": "verified"}
    lenient = curation.apply_curation(result, doc, strict=False)
    # The same log with an operation that cannot be applied.
    broken = copy.deepcopy(edit.document)
    stray = dict(broken["operations"][0], op="delete_point", track_id=99, frame=0)
    stray.pop("y_px", None)
    stray.pop("x_px", None)
    broken["operations"].append(stray)
    skipped = curation.apply_curation(result, broken, strict=False)
    uncalibrated = _measured(_straight_result())
    uncalibrated.calib = ASSUMED
    status_only = curation.apply_curation(
        uncalibrated,
        curation.add_operations(
            uncalibrated,
            curation.new_curation(uncalibrated, curator="A Curator", created_at=T0),
            [{"op": "verify_track", "track_id": 0}],
            author=PERSON,
            at=T0,
        ).document,
    )
    seen: dict[str, set[str]] = {}
    for run in (curated, lenient, skipped, status_only):
        for flag in run.flags:
            if flag.code in {
                "human_curated",
                "assistant_edits_unreviewed",
                "dynamics_stale_after_curation",
                "curation_log_inconsistent",
                "dynamics_skipped_no_calibration",
            }:
                if flag.code == "dynamics_stale_after_curation":
                    # A failed curation replay gives its reason once, in one
                    # sentence, instead of repeating it as analyst detail.
                    assert flag.message.count(". ") == 0
                    assert "because" in flag.message
                    seen.setdefault(flag.code, set()).add(flag.message)
                else:
                    seen.setdefault(flag.code, set()).add(assert_plain_opening(flag))
    assert set(seen) == {
        "human_curated",
        "assistant_edits_unreviewed",
        "dynamics_stale_after_curation",
        "curation_log_inconsistent",
        "dynamics_skipped_no_calibration",
    }, sorted(seen)
    for code, sentence in FINDING_OPENINGS:
        if code in seen:
            assert sentence in seen[code]
    assert len(seen["curation_log_inconsistent"]) == 2


def test_an_uncalibrated_file_keeps_the_opening_and_withholds_the_detail():
    """Keep a flag's opening sentence when only its detail quotes an uncalibrated
    physical value.
    """
    from mtrack import io

    opening = (
        "The pixel size is unknown, so distances and speeds are placeholders; "
        "supply it."
    )
    written = io._sanitised_flag_message(
        "no_calibration",
        opening + " Calibration fell back to 0.1 µm/px, so speeds in µm/min are not measurements.",
        spatial_known=False,
        temporal_known=True,
    )
    assert written.startswith(opening + " Original QC detail withheld")
    assert "0.1" not in written and "µm" not in written

    # A flag that is itself a claim about a physical speed keeps nothing.
    speed = io._sanitised_flag_message(
        "implausible_speed",
        "The measured speed is outside the usual range; check it. Median 99 µm/min.",
        spatial_known=False,
        temporal_known=True,
    )
    assert speed.startswith("Original QC detail withheld")

    # An older message whose first sentence quotes the value is withheld whole.
    legacy = io._sanitised_flag_message(
        "no_calibration",
        "Pixel size fell back to 0.1 µm/px. Supply it.",
        spatial_known=False,
        temporal_known=True,
    )
    assert legacy.startswith("Original QC detail withheld")


def test_a_blocking_linking_flag_gives_the_trust_line_its_cause() -> None:
    """The trust line quotes the opening's cause after ``withheld:``.

    f7 rewrote this opening as "Withhold speeds/rates; sweep wider gates ...",
    so a real neuron movie read "Growth rate withheld: withhold speeds/rates;
    re-run at linking distance 7.3 px." and nobody was told why.
    """
    from mtrack import trust

    block, kwargs = next((b, k) for name, b, k in SCENARIOS
                         if name == "linking_too_permissive: crowding")
    qc_block = {**copy.deepcopy(block), "physical_rate_calibrated": True,
                "pixel_size_calibration": "user", "frame_interval_calibration": "user"}
    flags = build(copy.deepcopy(qc_block), **kwargs)
    summary = {"growth_rate_um_min": {"median": 14.0, "iqr": [12.0, 16.0], "n": 50,
                                      "n_tracks_contributing": 30}}
    growth = trust.assess_trust(qc_block, summary, flags, calib=CAL)["growth_rate"]
    assert growth["status"] == "withheld"
    assert growth["blocking"][0]["code"] == "linking_too_permissive"
    line = growth["line"]
    cause = line.partition("withheld: ")[2]
    assert cause.startswith("crowded spots make speeds and rates unreliable"), line
    assert not IMPERATIVE.match(cause), line
    assert "withhold" not in cause.lower(), line


def test_comets_under_the_track_minimum_lead_with_the_share_left_out() -> None:
    """A rate at 14% of the ceiling was called "near the highest resolvable rate"."""
    block = _with(**CEILING, catastrophe_near_sampling_ceiling=True, comet_mode=True,
                  catastrophe_sampling_ceiling_basis="comet_track_minimum",
                  dynamics_min_track_intervals=4)
    message = next(f.message for f in build(block, n_segments=12) if f.code == "catastrophe_near_sampling_ceiling")
    first = opening(message)[0]
    assert first.startswith("The comet disappearance rate leaves out about "), first
    assert "% of lifetimes, those under " in first and "near the highest" not in message, message
    assert "report that limit beside it" in message, message

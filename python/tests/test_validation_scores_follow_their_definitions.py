"""Scores in mtrack.validate follow their published definitions.

Each fixture is small enough to work out by hand, and each one separates the
definition from a plausible near miss: IDF1 from CLEAR-MOT pairs, an empty
growth sample from a whole-track fit, a withheld score from one that counts
unreviewed tracks as errors, a missing spread from a spread of zero, and a
distance from a p-value with no valid null.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

from mtrack import dynamics, synth, types as mtypes, validate


def _points(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px"])
    df["det_id"] = -1
    df["gap"] = False
    return df


def _calib() -> mtypes.Calibration:
    return mtypes.Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"
    )


def _truth(points: pd.DataFrame, n_frames: int, **params) -> mtypes.GroundTruth:
    return mtypes.GroundTruth(
        source=mtypes.SourceMeta(n_frames=n_frames, height_px=64, width_px=64),
        calib=_calib(),
        seed=0,
        points=points,
        segments=mtypes.empty_frame(mtypes.SEGMENT_COLUMNS),
        params=params,
    )


# --------------------------------------------------------------------------- #
# IDF1 overlap
# --------------------------------------------------------------------------- #


def test_idf1_counts_every_in_gate_frame_not_only_the_clear_mot_pairs():
    """Ristani et al. 2016 match whole trajectories on all in-gate frames.

    Truth 0 sits at x = 0 and truth 1 at x = 2 for two frames. Prediction A is
    at x = 0.9 then 2; B is at 1.1 then 0. Gate 1.2 px.

    Frame 0: all four pairs are in gate (0.9, 1.1, 1.1, 0.9). CLEAR-MOT takes
    the cheaper 0-A and 1-B. Frame 1: 0-B and 1-A are at distance 0; the other
    two are 2 px apart.

    In-gate overlap a = [[1, 2], [2, 1]] (rows truth, columns A, B). The global
    match 0-B, 1-A gives IDTP = 4, IDFP = IDFN = 0, IDF1 = 1. Counting only the
    CLEAR-MOT pairs gives m = [[1, 1], [1, 1]], IDTP = 2 and IDF1 = 0.5.
    MOTA counts the two switches: 1 - 2/4 = 0.5.
    """
    gt = _points([(0, 0, 0.0, 0.0), (0, 1, 0.0, 0.0),
                  (1, 0, 0.0, 2.0), (1, 1, 0.0, 2.0)])
    pred = _points([("A", 0, 0.0, 0.9), ("B", 0, 0.0, 1.1),
                    ("A", 1, 0.0, 2.0), ("B", 1, 0.0, 0.0)])
    t = validate.score(pred, _truth(gt, 2), match_radius_px=1.2)["tracking"]

    assert (t["idtp"], t["idfp"], t["idfn"]) == (4, 0, 0)
    assert t["idf1"] == 1.0 and t["idp"] == 1.0 and t["idr"] == 1.0
    assert t["mota"] == 0.5 and t["id_switches"] == 2
    # Purity and target effectiveness keep the CLEAR-MOT counts: each
    # predicted track spent one frame on each truth object.
    assert t["track_purity"] == 0.5 and t["target_effectiveness"] == 0.5


def test_idf1_still_ignores_pairs_outside_the_gate():
    """The wider overlap adds in-gate frames only, never out-of-gate ones."""
    gt = _points([(0, f, 10.0, 10.0) for f in range(3)])
    pred = _points([(7, f, 10.0, 10.0 + 2.0 * f) for f in range(3)])
    # Distances 0, 2, 4 at gate 3: two in-gate frames out of three.
    t = validate.score(pred, _truth(gt, 3), match_radius_px=3.0)["tracking"]
    assert (t["idtp"], t["idfp"], t["idfn"]) == (2, 1, 1)
    assert math.isclose(t["idf1"], 2 / 3)


# --------------------------------------------------------------------------- #
# Growth rate when segmentation found no growth
# --------------------------------------------------------------------------- #


def _slow_track() -> pd.DataFrame:
    # 0.1 px/frame at 0.1 um/px and 2 s/frame: 0.3 um/min, 0.09 um in total.
    return _points([(0, f, 10.0, 10.0 + 0.1 * f) for f in range(10)])


def test_a_segmentation_with_no_growth_phase_gives_an_empty_growth_sample():
    points = _slow_track()
    segments = dynamics.segment_tracks(points, _calib())
    assert list(segments["kind"]) == ["pause"]
    result = mtypes.Result(points=points, segments=segments, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=10))
    gt = _truth(points.copy(), 10, truth_dynamics={"growth_rates_um_min": [0.3]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    assert b["growth_rate_est"]["n"] == 0
    assert math.isnan(b["growth_rate_est"]["mean"])
    assert math.isnan(b["growth_rate_est"]["median"])
    assert math.isnan(b["growth_rate_mean_rel_err"])


def test_a_run_that_segmented_and_found_nothing_gives_an_empty_growth_sample():
    points = _slow_track()
    result = mtypes.Result(points=points, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=10))
    result.params["measurement_contract"] = {
        "dynamics_status": "completed_no_segments"
    }
    gt = _truth(points.copy(), 10, truth_dynamics={"growth_rates_um_min": [0.3]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    assert b["growth_rate_est"]["n"] == 0


def test_an_empty_table_from_segment_tracks_gives_an_empty_growth_sample():
    """Four points 10 px apart at 0.1 µm/px and 2 s/frame describe 30 µm/min. A ten-point
    phase minimum excludes the track. The empty segment table still withholds the rate
    when read through ``Result``.
    """
    points = _points([(0, f, 20.0, 10.0 * f) for f in range(4)])
    segments = dynamics.segment_tracks(
        points, _calib(), min_segment_frames=10, noise_sigma_um=0.01
    )
    assert segments.empty
    meta = dynamics.dynamics_metadata(segments)
    assert meta["n_tracks_excluded_below_min_segment_frames"] == 1
    summary = dynamics.compute_summary(points, pd.DataFrame(), segments, _calib(),
                                       n_frames=5)
    assert summary["growth_rate_um_min"] is None
    result = mtypes.Result(points=points, segments=segments, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=5))
    gt = _truth(points.copy(), 5, truth_dynamics={"growth_rates_um_min": [30.0]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    assert b["growth_rate_est"]["n"] == 0
    assert math.isnan(b["growth_rate_est"]["median"])


def test_the_durable_dynamics_record_also_marks_a_completed_segmentation():
    # The same empty table after a boundary that drops pandas attrs, with the
    # block kept in params.dynamics, as mtrack.io and the CLI keep it.
    points = _points([(0, f, 20.0, 10.0 * f) for f in range(4)])
    segments = dynamics.segment_tracks(
        points, _calib(), min_segment_frames=10, noise_sigma_um=0.01
    )
    result = mtypes.Result(points=points, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=5),
                           params={"dynamics": dynamics.dynamics_metadata(segments)})
    gt = _truth(points.copy(), 5, truth_dynamics={"growth_rates_um_min": [30.0]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    assert b["growth_rate_est"]["n"] == 0


def test_a_curated_population_with_no_segmented_track_gives_an_empty_sample():
    # The run measured segments; curation then removed every segmented track.
    points = _slow_track()
    result = mtypes.Result(points=points, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=10))
    result.params["measurement_contract"] = {"dynamics_status": "measured"}
    gt = _truth(points.copy(), 10, truth_dynamics={"growth_rates_um_min": [0.3]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    assert b["growth_rate_est"]["n"] == 0


def test_withheld_or_stale_dynamics_is_not_a_completed_segmentation():
    # Controls: a withheld run, and the stale block curation keeps after it
    # withheld the dynamics, still fall back to the point fit, as before.
    points = _slow_track()
    gt = _truth(points.copy(), 10, truth_dynamics={"growth_rates_um_min": [0.3]})
    withheld = mtypes.Result(points=points, calib=_calib(),
                             source=mtypes.SourceMeta(n_frames=10))
    withheld.params["measurement_contract"] = {"dynamics_status": "withheld"}
    withheld.params["dynamics"] = {"comet_mode": False, "n_tracks_segmented": 1}
    stale_segments = mtypes.empty_frame(mtypes.SEGMENT_COLUMNS)
    stale_segments.attrs["mtrack_dynamics"] = {
        "comet_mode": False, "n_tracks_segmented": 1, "status": "skipped",
    }
    stale = mtypes.Result(points=points, segments=stale_segments, calib=_calib(),
                          source=mtypes.SourceMeta(n_frames=10))
    for result in (withheld, stale):
        b = validate.score(result, gt)["biology"]
        assert b["growth_rate_source"] == "points.linear_fit"
        assert b["growth_rate_est"]["n"] == 1


def test_a_result_that_was_never_segmented_is_fitted_from_its_points():
    points = _slow_track()
    result = mtypes.Result(points=points, calib=_calib(),
                           source=mtypes.SourceMeta(n_frames=10))
    gt = _truth(points.copy(), 10, truth_dynamics={"growth_rates_um_min": [0.3]})

    b = validate.score(result, gt)["biology"]
    assert b["growth_rate_source"] == "points.linear_fit"
    assert b["growth_rate_est"]["n"] == 1
    assert math.isclose(b["growth_rate_est"]["mean"], 0.3)


# --------------------------------------------------------------------------- #
# Tracking scores against a truth with unreviewed tracks
# --------------------------------------------------------------------------- #


def _incomplete_coverage(fully_reviewed):
    return {
        "complete": False, "n_tracks_curated": 2, "n_verified": 1,
        "n_rejected": 0, "n_unreviewed": 1, "movie_frame_range": [0, 2],
        "fully_reviewed_frames": fully_reviewed,
        "fully_reviewed_frame_count": sum(b - a + 1 for a, b in fully_reviewed),
    }


def test_unreviewed_tracks_withhold_mota_idf1_and_purity():
    """One reviewed truth track; the prediction finds it and a second real one.

    With the second track missing from the truth, MOTA = 1 - 3/3 = 0 and
    IDF1 = 2*3 / (3 + 6) = 2/3 would be read as tracker errors. Against the
    complete truth both are 1. The incomplete truth cannot tell the two cases
    apart, so the scores are withheld; recall-side measures stay.
    """
    reviewed = [(0, f, 10.0, 10.0 + f) for f in range(3)]
    unreviewed = [(1, f, 40.0, 40.0 + f) for f in range(3)]
    pred = _points(reviewed + unreviewed)

    complete = validate.score(pred, _truth(_points(reviewed + unreviewed), 3))
    assert complete["mota"] == 1.0 and complete["idf1"] == 1.0
    assert complete["tracking_scope"] == "whole_movie"

    for ranges in ([], [[0, 2]]):
        s = validate.score(
            pred,
            _truth(_points(reviewed), 3, coverage=_incomplete_coverage(ranges)),
        )
        t = s["tracking"]
        assert t["tracking_scope"] == "withheld_incomplete_truth"
        assert s["tracking_scope"] == "withheld_incomplete_truth"
        for key in ("mota", "idf1", "idp", "track_purity", "track_purity_median"):
            assert math.isnan(t[key]), key
        assert t["false_positive_tracks"] is None
        assert math.isnan(s["mota"]) and math.isnan(s["idf1"])
        assert t["idr"] == 1.0 and t["target_effectiveness"] == 1.0
        assert t["id_switches"] == 0 and t["mostly_tracked"] == 1
        assert s["recall"] == 1.0


def test_a_truth_without_coverage_keeps_whole_movie_tracking_scores():
    gt = _points([(0, f, 10.0, 10.0 + f) for f in range(3)])
    s = validate.score(gt, _truth(gt, 3))
    assert s["tracking_scope"] == "whole_movie"
    assert s["mota"] == 1.0 and s["idf1"] == 1.0


# --------------------------------------------------------------------------- #
# Sample standard deviations
# --------------------------------------------------------------------------- #


def test_one_growth_rate_has_no_sample_sd():
    # 0.5 px/frame for six frames: 1.5 um/min estimated, one track.
    points = _points([(0, f, 10.0, 10.0 + 0.5 * f) for f in range(6)])
    gt = _truth(points.copy(), 6, truth_dynamics={"growth_rates_um_min": [3.0]})
    b = validate.score(points, gt)["biology"]
    assert b["growth_rate_est"]["n"] == 1 and b["growth_rate_true"]["n"] == 1
    assert math.isclose(b["growth_rate_est"]["mean"], 1.5)
    assert math.isnan(b["growth_rate_est"]["sd"])
    assert math.isnan(b["growth_rate_true"]["sd"])
    assert math.isnan(b["growth_rate_sd_rel_err"])


def test_two_growth_rates_give_the_sample_sd():
    gt = _truth(_points([(0, f, 10.0, 10.0 + f) for f in range(4)]), 4,
                truth_dynamics={"growth_rates_um_min": [10.0, 20.0]})
    b = validate.score(gt.points, gt)["biology"]
    assert math.isclose(b["growth_rate_true"]["sd"], 7.0710678118654755)


def test_one_simulated_growth_episode_has_no_truth_sd():
    params = synth.SimParams(n_frames=11, frame_interval_s=2.0)
    mt = synth._MT(
        track_id=0, y0_px=32.0, x0_px=32.0, theta0=0.0, kappa_rad_per_um=0.0,
        cap_um=100.0, cap_cause="max_length",
        episodes=[
            synth._Episode("growth", 0.0, 10.0, 1.0, 3.0, 12.0, "catastrophe"),
            synth._Episode("shrink", 10.0, 20.0, 3.0, 1.0, 12.0, "rescue"),
        ],
    )
    truth = synth._dynamics_truth([mt], params)
    growth = truth["growth_rate_um_min"]
    assert growth["n"] == 1 and math.isclose(growth["mean"], 12.0)
    assert math.isnan(growth["sd"])


def test_calibration_ratio_from_one_seed_has_no_sd():
    # Seed 1, not 0: at 20 frames seed 0 has no true catastrophe, so its ratio
    # is undefined and the means were over no seed at all.
    out = validate.catastrophe_calibration_ratio(
        preset="easy",
        pipeline=validate.baseline_pipeline,
        seeds=(1,),
        sim_overrides={"n_frames": 20},
    )
    assert out["n_seeds"] == 1
    assert math.isfinite(out["calibration_ratio"])
    assert math.isfinite(out["ideal_ratio"])
    assert math.isnan(out["calibration_ratio_sd"])
    assert math.isnan(out["ideal_ratio_sd"])


# --------------------------------------------------------------------------- #
# Kolmogorov-Smirnov p-value
# --------------------------------------------------------------------------- #


def test_the_ks_distance_is_reported_and_its_p_value_withheld():
    """The distance is a description; the p-value would need independence.

    Repeating each value of [1, 2, 3, 4] and [2, 3, 4, 5] 100 times leaves
    D = 0.25 but moves the nominal p-value from 1.0 to about 2e-11, with no new
    independent evidence. Validation samples share that structure: segments
    from one microtubule, both sides from one movie.
    """
    small = stats.ks_2samp([1, 2, 3, 4], [2, 3, 4, 5])
    repeated = stats.ks_2samp(np.repeat([1, 2, 3, 4], 100),
                              np.repeat([2, 3, 4, 5], 100))
    assert small.statistic == repeated.statistic == 0.25
    assert small.pvalue == 1.0 and repeated.pvalue < 1e-10

    gt = _truth(_points([(0, f, 0.0, 0.0) for f in range(3)]), 3,
                truth_dynamics={"growth_rates_um_min": [1.0, 2.0, 3.0, 4.0]})
    pred = mtypes.Result(points=gt.points.copy(), calib=gt.calib, source=gt.source)
    pred.segments = pd.DataFrame(
        [{"track_id": i, "segment_index": 0, "kind": "growth", "start_frame": 0,
          "end_frame": 2, "duration_s": 4.0, "length_um": 1.0,
          "speed_um_min": v, "r2": 1.0}
         for i, v in enumerate([2.0, 3.0, 4.0, 5.0])]
    )
    b = validate.score(pred, gt)["biology"]
    assert b["growth_rate_ks_stat"] == 0.25
    assert math.isnan(b["growth_rate_ks_pvalue"])
    assert b["growth_rate_ks_pvalue_status"] == "withheld_samples_not_independent"

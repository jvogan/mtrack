"""Validation of mtrack.qc.

Results are assembled by hand from types.py so these tests never import
detect.py or link.py. Every flag in the contract's table is driven both above
and below its threshold, the sanity anchor is checked against hand arithmetic,
and the verdict is checked for the specific numbers it must contain.

pytest is not installed in the analysis env, so each test is a plain function
and ``python test_qc.py`` runs them all.
"""

from __future__ import annotations

import math
import pathlib
import re
import sys
from copy import deepcopy

import numpy as np
import pandas as pd

from mtrack import dynamics as dyn
from mtrack import qc as qcmod
from mtrack import types as mtypes

Calibration = mtypes.Calibration
Result = mtypes.Result
SourceMeta = mtypes.SourceMeta

CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")

REPORT: list[str] = []


def note(msg: str) -> None:
    REPORT.append(msg)
    print("    " + msg)


# --------------------------------------------------------------------------- #
# builders
# --------------------------------------------------------------------------- #


def make_points(
    n_tracks: int,
    length: int | list[int],
    step_px: float = 3.0,
    calib: Calibration = CAL,
    rng: np.random.Generator | None = None,
) -> pd.DataFrame:
    """Straight tracks moving ``step_px`` per frame in random directions."""
    rng = rng or np.random.default_rng(0)
    lengths = [length] * n_tracks if isinstance(length, int) else list(length)
    parts = []
    for i, L in enumerate(lengths):
        th = rng.uniform(0, 2 * math.pi)
        d = np.arange(L, dtype=float) * step_px
        # Tracks in generic QC fixtures represent sparse, independent objects.
        # Keep them far apart so a test for speed, filtering or drift does not
        # accidentally become a test of the separate crowding diagnostic.
        base_y = 200.0 + 1000.0 * i
        parts.append(
            pd.DataFrame(
                {
                    "track_id": np.full(L, i, dtype=np.int64),
                    "frame": np.arange(L, dtype=np.int64),
                    "y_px": base_y + d * math.sin(th),
                    "x_px": 200.0 + d * math.cos(th),
                    "det_id": np.arange(L, dtype=np.int64),
                    "gap": np.zeros(L, dtype=bool),
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


def make_result(
    points: pd.DataFrame,
    *,
    calib: Calibration = CAL,
    linking_distance_px: float | None = 7.0,
    link_method: str = "lap_brownian",
    n_tracks_before_filter: int | None = None,
    min_displacement_px: float = 0.0,
    gap_max_speed_px_per_frame: float | None = None,
    snr: float | None = 6.4,
    drift: list[float] | None = None,
    drift_applied: bool = False,
    n_frames: int = 300,
    min_track_length_frames: int = 5,
    segments: pd.DataFrame | None = None,
    summary: dict | None = None,
    detect_suggestion: dict | None = None,
    detect_threshold_snr: float | None = None,
) -> Result:
    params: dict = {
        "link": {
            "method": link_method,
            "min_track_length_frames": int(min_track_length_frames),
            "min_displacement_px": float(min_displacement_px),
        },
        "preprocess": {},
        "detect": {},
    }
    # `cli.track` records the auto-parameter suggestion beside the realised
    # detection parameters. Both are needed, and separately: QC only reads the
    # suggestion's threshold sensitivity when that suggestion is what the
    # detector actually ran with.
    if detect_suggestion is not None:
        params["detect_suggestion"] = dict(detect_suggestion)
        params["detect"]["threshold_snr"] = float(
            detect_suggestion["threshold_snr"]
            if detect_threshold_snr is None
            else detect_threshold_snr
        )
    elif detect_threshold_snr is not None:
        params["detect"]["threshold_snr"] = float(detect_threshold_snr)
    if linking_distance_px is not None:
        params["link"]["linking_distance_px"] = float(linking_distance_px)
    if n_tracks_before_filter is not None:
        params["link"]["n_tracks_before_filter"] = int(n_tracks_before_filter)
    if gap_max_speed_px_per_frame is not None:
        params["link"]["gap_max_speed_px_per_frame"] = float(
            gap_max_speed_px_per_frame
        )
    params["preprocess"]["drift_px_per_frame"] = drift
    params["preprocess"]["drift"] = {"applied": drift_applied}

    dets = mtypes.empty_frame(mtypes.DETECTION_COLUMNS)
    if snr is not None and len(points):
        n = len(points)
        dets = pd.DataFrame(
            {
                "frame": points["frame"].to_numpy(),
                "det_id": np.arange(n),
                "y_px": points["y_px"].to_numpy(),
                "x_px": points["x_px"].to_numpy(),
                "intensity": np.full(n, 1000.0),
                "snr": np.full(n, float(snr)),
                "sigma_px": np.full(n, 1.8),
                "angle_rad": np.full(n, np.nan),
                "elongation": np.full(n, np.nan),
            }
        )

    lengths = points.groupby("track_id").size() if len(points) else pd.Series(dtype=int)
    keep = lengths[lengths >= min_track_length_frames].index if len(points) else []
    # speed derived from the actual points, so the fixture cannot disagree with
    # the data QC measures
    speeds = {}
    if len(points):
        for tid, g in points.sort_values(["track_id", "frame"]).groupby("track_id"):
            y = g["y_px"].to_numpy(float)
            x = g["x_px"].to_numpy(float)
            step = np.hypot(np.diff(y), np.diff(x))
            dur = float((g["frame"].iloc[-1] - g["frame"].iloc[0]) * calib.frame_interval_s)
            speeds[tid] = (
                float(step.sum()) * calib.pixel_size_um / dur * 60.0 if dur > 0 else np.nan
            )
    ts = pd.DataFrame(
        {
            "track_id": list(keep),
            "duration_s": [
                float((lengths[k] - 1) * calib.frame_interval_s) for k in keep
            ],
            "mean_speed_um_min": [speeds.get(k, np.nan) for k in keep],
        }
    )

    r = Result(
        source=SourceMeta(filename="synthetic.tif", n_frames=n_frames, height_px=512, width_px=512),
        calib=calib,
        params=params,
        detections=dets,
        points=points,
        track_stats=ts,
        segments=segments if segments is not None else mtypes.empty_frame(mtypes.SEGMENT_COLUMNS),
        summary=summary or {"min_track_length_frames": min_track_length_frames},
    )
    return r


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #


def test_expected_step_hand_computed():
    """20 µm/min * (2 s / 60) / 0.107 µm/px = 6.230 px/frame — the contract's
    example says 6.2."""
    r = make_result(make_points(30, 12))
    qc = qcmod.assess(r)
    got = qc["expected_step_px_at_20um_min"]
    hand = 20.0 * (2.0 / 60.0) / 0.107
    assert abs(got - hand) < 1e-12
    assert abs(got - 6.2305) < 1e-3, got
    note(f"expected_step_px_at_20um_min = {got:.4f} px (hand-computed {hand:.4f}, contract example 6.2)")

    # a different calibration, also by hand: 0.065 µm/px, 0.5 s -> 2.564 px
    r2 = make_result(
        make_points(30, 12),
        calib=Calibration(pixel_size_um=0.065, frame_interval_s=0.5, source="metadata"),
    )
    q2 = qcmod.assess(r2)
    hand2 = 20.0 * (0.5 / 60.0) / 0.065
    assert abs(q2["expected_step_px_at_20um_min"] - hand2) < 1e-12
    note(f"at 0.065 µm/px and 0.5 s/frame: {q2['expected_step_px_at_20um_min']:.4f} px (hand-computed {hand2:.4f})")

    assert abs(qc["linking_distance_um"] - 7.0 * 0.107) < 1e-12
    note(f"linking_distance_um = {qc['linking_distance_um']:.4f} (7.0 px * 0.107 µm/px = 0.749)")


def test_step_percentiles_exclude_gaps():
    """A step spanning a closed gap covers several frames and must not enter the
    distribution the linking gate is judged against."""
    pts = make_points(1, 10, step_px=3.0)
    pts = pts[~pts["frame"].isin([5, 6])].reset_index(drop=True)  # 9 px jump 4->7
    s = qcmod.step_lengths_px(pts)
    assert s.size == 6, s
    assert np.allclose(s, 3.0), s
    note(f"gap-spanning step excluded: {s.size} steps, all {s[0]:.1f} px (the 9 px jump across the gap is not counted)")

    # Gap closing usually *interpolates* onto the missing frames, so the long
    # jump reappears as consecutive-frame steps the linker never evaluated.
    # Those must be excluded too, or they hide a too-wide gate.
    pts2 = make_points(1, 12, step_px=3.0)
    pts2.loc[5:7, "y_px"] = pts2.loc[5:7, "y_px"] + 40.0  # a fake interpolated run
    pts2.loc[5:7, "gap"] = True
    with_gaps = qcmod.step_lengths_px(pts2, exclude_gaps=False)
    without = qcmod.step_lengths_px(pts2, exclude_gaps=True)
    assert without.size == 7, without.size
    assert np.allclose(without, 3.0), without
    assert with_gaps.max() > 30.0
    note(
        f"gap-INTERPOLATED points excluded too: p95 step {np.percentile(with_gaps, 95):.1f} px "
        f"including them vs {np.percentile(without, 95):.1f} px between real detections only"
    )


def test_within_frame_neighbour_ambiguity_fields_and_flag():
    """The gate is judged against detections present in the same frame.

    Frame 0 has nearest-neighbour spacings [3, 3, 7] px and frame 1 has
    [4, 4] px. The pooled median is therefore exactly 4 px, while a 3 px gate
    gives two in-gate competitors among five detections (40%). This is above the
    geometry-derived 1 - 1/sqrt(2) = 29.29% ambiguity boundary.
    """
    detections = pd.DataFrame(
        {
            "frame": np.array([0, 0, 0, 1, 1], dtype=np.int64),
            "det_id": np.arange(5, dtype=np.int64),
            "y_px": np.zeros(5),
            "x_px": np.array([0.0, 3.0, 10.0, 0.0, 4.0]),
            "intensity": np.full(5, 1000.0),
            "snr": np.full(5, 8.0),
            "sigma_px": np.full(5, 1.5),
            "angle_rad": np.full(5, np.nan),
            "elongation": np.full(5, np.nan),
        }
    )
    result = make_result(
        make_points(40, 12, step_px=2.0),
        linking_distance_px=3.0,
    )
    result.detections = detections
    block = qcmod.assess(result)

    assert block["within_frame_nn_spacing_px"]["n"] == 5
    assert block["within_frame_nn_median_px"] == 4.0
    assert block["linking_gate_vs_within_frame_nn_median"] == 0.75
    assert block[
        "n_detections_with_same_frame_neighbour_inside_gate"
    ] == 2
    assert block[
        "fraction_detections_with_same_frame_neighbour_inside_gate"
    ] == 0.4
    by_frame = block["within_frame_nn_spacing_by_frame"]
    assert [row["frame"] for row in by_frame] == [0, 1]
    assert [row["nn_median_px"] for row in by_frame] == [3.0, 4.0]
    assert set(by_frame[0]) == {
        "frame",
        "n_detections",
        "nn_median_px",
        "fraction_detections_with_in_gate_competitor",
    }
    assert [
        row["fraction_detections_with_in_gate_competitor"] for row in by_frame
    ] == [2 / 3, 0.0]
    assert block["in_gate_competitor_fraction_by_frame"]["median"] == 1 / 3
    assert math.isclose(
        block["thresholds"]["max_in_gate_competitor_fraction"],
        1.0 - 1.0 / math.sqrt(2.0),
        rel_tol=0.0,
        abs_tol=1e-15,
    )

    flags = [
        flag for flag in block["flags"]
        if flag["code"] == "linking_too_permissive"
    ]
    assert len(flags) == 1, flags
    message = flags[0]["message"]
    assert "40% of detections (2 of 5) have same-frame neighbours within the 3.0 px" in message, message
    assert "Compare wider distances" in message
    assert "shuffled-frame" in message

    sparse = result
    sparse.detections = detections.copy()
    sparse.detections["x_px"] = np.array([0.0, 20.0, 40.0, 0.0, 20.0])
    sparse_block = qcmod.assess(sparse)
    assert sparse_block["within_frame_nn_median_px"] == 20.0
    assert sparse_block[
        "fraction_detections_with_same_frame_neighbour_inside_gate"
    ] == 0.0
    assert "linking_too_permissive" not in [
        flag["code"] for flag in sparse_block["flags"]
    ], sparse_block["flags"]
    note(
        "per-frame NN [3,3,7] and [4,4] -> pooled median 4.0000 px; "
        "3.0000 px gate gives 2/5 (40.00%) competitors and warns, while "
        "20 px spacing gives 0/5 and stays clean"
    )


def test_within_frame_neighbour_empty_input_has_explicit_denominator_semantics():
    empty = mtypes.empty_frame(mtypes.DETECTION_COLUMNS)

    known_gate = qcmod.within_frame_nearest_neighbour_diagnostics(empty, 3.0)
    assert known_gate["n_detections_evaluated"] == 0
    assert known_gate["n_detections_with_in_gate_competitor"] == 0
    assert known_gate["fraction_detections_with_in_gate_competitor"] is None

    no_gate = qcmod.within_frame_nearest_neighbour_diagnostics(empty)
    assert no_gate["n_detections_with_in_gate_competitor"] is None
    assert no_gate["fraction_detections_with_in_gate_competitor"] is None

    invalid_gate = qcmod.within_frame_nearest_neighbour_diagnostics(empty, math.inf)
    assert invalid_gate["n_detections_with_in_gate_competitor"] is None
    assert invalid_gate["fraction_detections_with_in_gate_competitor"] is None


def test_realistic_tirf_ground_truth_calibrates_crowding_boundary():
    """The canonical near-boundary preset stays on the intended side of the
    geometric threshold, and its known identities remain acceptably intact.

    This deliberately exercises the product workflow rather than reconstructing
    a hand fixture: the exact 487/1674 fraction is the empirical calibration
    point documented in research/QC_CROWDING.md.
    """
    from mtrack import cli, synth, validate

    movie, truth = synth.simulate_preset("realistic_tirf")
    # Pin the measured calibration setting. The automatic noise-floor
    # threshold is 4.8, which gives 1724 detections and a fraction of 0.316
    # (docs/VALIDATION.md §5.9).
    result = cli.track(movie, run_dynamics=False, run_qc=True, threshold_snr=5.0)
    metrics = validate.score(result, truth)
    fraction = result.qc[
        "fraction_detections_with_same_frame_neighbour_inside_gate"
    ]
    threshold = qcmod.DEFAULT_THRESHOLDS["max_in_gate_competitor_fraction"]

    assert len(result.detections) == 1674
    assert fraction == 487 / 1674
    assert fraction < threshold
    assert "linking_too_permissive" not in [flag.code for flag in result.flags]
    assert metrics["tracking"]["id_switches"] == 5
    assert metrics["tracking"]["idf1"] > 0.89
    assert metrics["tracking"]["track_purity"] > 0.91
    assert metrics["tracking"]["target_effectiveness"] > 0.90
    note(
        "realistic_tirf: 487/1674 (29.092%) in-gate competitors stays below "
        "29.289%; IDF1 0.898, purity 0.915, target effectiveness 0.901, "
        "5 identity switches"
    )


def test_linking_too_permissive_physical_anchor():
    """The contract's observed-step criterion can be defeated by the failure it
    looks for. The physical anchor cannot.

    This is the real case from a synthetic EB-comet movie: a gate of 51 px, which
    allows 165 µm/min, against 3 px real steps. If the observed distribution is
    inflated so that gate/p95 falls under 2, the flag must still fire.
    """
    pts = make_points(40, 20, step_px=30.0)  # gate/p95 = 51/30 = 1.7, under the bar
    r = make_result(pts, linking_distance_px=51.0)
    qc = qcmod.assess(r)
    assert qc["linking_gate_vs_p95_step"] < 2.0, qc["linking_gate_vs_p95_step"]
    assert qc["linking_gate_vs_expected_step"] > 3.0
    codes = [f["code"] for f in qc["flags"]]
    assert "linking_too_permissive" in codes, qc
    msg = [f["message"] for f in qc["flags"] if f["code"] == "linking_too_permissive"][0]
    assert "µm/min" in msg and "fastest expected speed" in msg
    note(
        f"gate 51 px = {qc['linking_distance_um_min']:.0f} µm/min: gate/p95 = "
        f"{qc['linking_gate_vs_p95_step']:.2f} (under the contract's 2x bar) but "
        f"{qc['linking_gate_vs_expected_step']:.1f}x the physical anchor -> flag still fires"
    )
    note("  " + msg)

    # a gate consistent with the biology must not fire either trigger
    ok = qcmod.assess(make_result(make_points(40, 20, step_px=3.0), linking_distance_px=5.5))
    assert "linking_too_permissive" not in [f["code"] for f in ok["flags"]], ok["flags"]
    note(
        f"a 5.5 px gate ({ok['linking_distance_um_min']:.0f} µm/min, "
        f"{ok['linking_gate_vs_p95_step']:.2f}x the p95 step and "
        f"{ok['linking_gate_vs_expected_step']:.1f}x the anchor) stays clean on both triggers"
    )

    motion = qcmod.assess(
        make_result(pts, linking_distance_px=51.0, link_method="lap_motion")
    )
    motion_msg = [
        f["message"] for f in motion["flags"] if f["code"] == "linking_too_permissive"
    ][0]
    assert "Gate:" in motion_msg
    assert "permits" in motion_msg
    assert "ON TOP OF predicted motion" not in motion_msg


def test_histogram_matches_contract_shape():
    lengths = [1, 1, 2, 3, 4, 5, 6, 7, 9, 12, 15, 30]
    pts = make_points(len(lengths), lengths)
    qc = qcmod.assess(make_result(pts))
    h = qc["track_length_histogram"]
    assert h["bins"] == [1, 2, 3, 5, 8, 13, 21]
    assert len(h["counts"]) == len(h["bins"])
    assert sum(h["counts"]) == len(lengths), h
    # [1,2)=2  [2,3)=1  [3,5)=2  [5,8)=3  [8,13)=2  [13,21)=1  [21,inf)=1
    assert h["counts"] == [2, 1, 2, 3, 2, 1, 1], h["counts"]
    note(f"histogram bins {h['bins']} counts {h['counts']} sum {sum(h['counts'])} == n_tracks {len(lengths)}")


def test_no_calibration_flag():
    r = make_result(make_points(30, 12), calib=Calibration())  # source="assumed"
    qc = qcmod.assess(r)
    codes = [f["code"] for f in qc["flags"]]
    assert "no_calibration" in codes
    assert [f.code for f in r.flags].count("no_calibration") == 1
    # calling twice must not duplicate
    qcmod.assess(r)
    assert [f.code for f in r.flags].count("no_calibration") == 1
    note("no_calibration raised for source='assumed' and not duplicated on a second assess()")

    ok = qcmod.assess(make_result(make_points(30, 12)))
    assert "no_calibration" not in [f["code"] for f in ok["flags"]]


def test_no_calibration_distinguishes_the_unknown_axis():
    """CIL:40366 supplies time but not space; only spatial quantities are
    uncalibrated even though Calibration.source has only one aggregate value."""
    cil_calib = Calibration(
        pixel_size_um=0.1,
        frame_interval_s=2.0,
        source="assumed",
        pixel_size_source="assumed",
        frame_interval_source="user",
    )
    qc = qcmod.assess(make_result(make_points(30, 12), calib=cil_calib))
    flag = [f for f in qc["flags"] if f["code"] == "no_calibration"]
    assert len(flag) == 1
    msg = flag[0]["message"]
    assert qc["pixel_size_calibration"] == "assumed"
    assert qc["frame_interval_calibration"] == "user"
    assert "pixel size is unknown" in msg
    assert "0.1 µm/px" in msg
    assert "Supplied interval: 2.0 s/frame" in msg
    assert "durations and per-minute frequencies remain calibrated" in msg
    assert "frame interval was assumed" not in msg

    temporal_unknown = Calibration(
        pixel_size_um=0.107,
        frame_interval_s=1.0,
        source="assumed",
        pixel_size_source="user",
        frame_interval_source="assumed",
    )
    tqc = qcmod.assess(make_result(make_points(30, 12), calib=temporal_unknown))
    tmsg = [f["message"] for f in tqc["flags"] if f["code"] == "no_calibration"][0]
    assert tqc["pixel_size_calibration"] == "user"
    assert tqc["frame_interval_calibration"] == "assumed"
    assert "frame interval is unknown" in tmsg
    assert "distances remain calibrated" in tmsg
    note("no_calibration names the unknown axis instead of invalidating both")


def test_legacy_assumed_calibration_never_infers_provenance_from_values():
    """A non-default number may be a transformed fallback, not a measurement."""
    for pixel_size_um, frame_interval_s in (
        (0.1, 2.0),
        (0.107, 1.0),
        (0.107, 2.0),
    ):
        legacy = Calibration(
            pixel_size_um=pixel_size_um,
            frame_interval_s=frame_interval_s,
            source="assumed",
        )
        assert legacy.pixel_size_source is None
        assert legacy.frame_interval_source is None
        assert qcmod._calibration_axis_status(legacy) == ("unknown", "unknown")


def test_assumed_calibration_never_drives_physical_qc_or_verdict():
    pts = make_points(40, 20, step_px=30.0)
    fake_summary = {
        "growth_rate_um_min": {
            "median": 999.0,
            "iqr": [998.0, 1000.0],
            "n": 40,
            "n_tracks_contributing": 20,
        },
        "catastrophe_freq_per_min": {"lower": 9.0, "upper": 10.0},
    }
    result = make_result(
        pts,
        calib=Calibration(),
        linking_distance_px=51.0,
        drift=[0.5, -0.4],
        drift_applied=False,
        n_frames=60,
        summary=fake_summary,
    )
    qc = qcmod.assess(result, assay="in_cell_comet")
    for field in (
        "linking_distance_um",
        "gap_closing_max_speed_px_per_frame",
        "gap_closing_max_speed_um_min",
        "expected_step_px_at_20um_min",
        "linking_gate_vs_expected_step",
        "linking_distance_um_min",
        "observed_p95_speed_um_min",
        "median_speed_um_min",
        "reference_speed_um_min",
        "plausible_growth_um_min",
    ):
        assert qc[field] is None, (field, qc[field])

    codes = [f["code"] for f in qc["flags"]]
    assert "implausible_speed" not in codes
    assert "linking_too_permissive" not in codes, (
        "the physical-anchor trigger must be disabled; gate/p95 is below its "
        "pixel-only threshold in this fixture"
    )
    drift_message = [
        f["message"] for f in qc["flags"] if f["code"] == "drift_uncorrected"
    ][0]
    assert "µm/min" not in drift_message
    assert "physical speed is unavailable" in drift_message
    assert "Median growth rate" not in qc["verdict"]
    assert "Catastrophe frequency" not in qc["verdict"]
    assert "999" not in qc["verdict"]


def test_many_short_tracks_flag():
    lengths = [2] * 40 + [12] * 60  # 40% below the 5-frame filter
    r = make_result(make_points(100, lengths))
    qc = qcmod.assess(r)
    codes = [f["code"] for f in qc["flags"]]
    assert "many_short_tracks" in codes
    assert abs(qc["fraction_tracks_below_filter"] - 0.40) < 1e-9
    assert abs(qc["fraction_tracks_lt_5_frames"] - 0.40) < 1e-9
    msg = [f["message"] for f in qc["flags"] if f["code"] == "many_short_tracks"][0]
    assert "40.0%" in msg
    note(f"many_short_tracks at 40% short: raised; message = {msg[:90]}...")

    ok = qcmod.assess(make_result(make_points(100, [2] * 10 + [12] * 90)))
    assert "many_short_tracks" not in [f["code"] for f in ok["flags"]]
    note("...and not raised at 10% short (threshold 25%)")


def test_many_short_tracks_uses_the_recorded_prefilter_population():
    """The real pipeline stores only survivors in points, so the pre-filter
    count must drive the discard warning."""
    survivors = make_points(27, 8)
    qc = qcmod.assess(
        make_result(survivors, n_tracks_before_filter=125)
    )
    codes = [f["code"] for f in qc["flags"]]
    assert "many_short_tracks" in codes
    assert qc["n_tracks_before_filter"] == 125
    assert qc["n_tracks_removed_by_filter"] == 98
    assert qc["n_tracks_removed_by_length_filter"] == 98
    assert qc["n_tracks_analysed"] == 27
    assert abs(qc["fraction_tracks_removed_by_filter"] - 98 / 125) < 1e-12
    msg = [f["message"] for f in qc["flags"] if f["code"] == "many_short_tracks"][0]
    assert "98 of 125" in msg
    assert "78.4%" in msg
    assert "5-frame minimum" in msg
    assert "27 remain" in msg
    assert "27 of 125 linked tracks survived" in qc["verdict"]
    note(f"post-filter points still report the real discard population: {msg}")


def test_unknown_prefilter_count_is_reported_as_unknown():
    qc = qcmod.assess(make_result(make_points(30, 8)))
    assert qc["tracks_before_filter_known"] is False
    assert qc["n_tracks_before_filter"] is None
    assert qc["n_tracks_removed_by_filter"] is None
    assert qc["fraction_tracks_removed_by_filter"] is None
    assert "pre-filter track count was not recorded" in qc["verdict"]
    assert "30 of 30" not in qc["verdict"]
    note("manual results without filter provenance say the discard count is unknown")


def test_qc_honours_explicit_zero_analysed_tracks_in_summary():
    """A known empty statistics stage must not be rebuilt from point rows."""
    points = make_points(1, 12)
    result = make_result(
        points,
        summary={
            "n_tracks": 1,
            "n_tracks_analysed": 0,
            "min_track_length_frames": 5,
        },
    )
    result.track_stats = mtypes.empty_frame(mtypes.TRACK_STAT_COLUMNS)

    block = qcmod.assess(result, append_flags=False)
    assert block["n_tracks"] == 1
    assert block["n_tracks_in_points"] == 1
    assert block["n_tracks_analysed"] == 0


def test_qc_uses_the_current_population_for_an_inconsistent_analysed_count():
    """A stale summary must not name analysed tracks absent from the tables."""
    result = make_result(
        make_points(2, 12),
        n_tracks_before_filter=10,
        summary={
            "n_tracks": 10,
            "n_tracks_analysed": 8,
            "min_track_length_frames": 5,
        },
    )

    block = qcmod.assess(result, append_flags=False)

    assert block["n_tracks"] == 10
    assert block["n_tracks_in_points"] == 2
    assert block["n_tracks_analysed"] == 2
    assert "2 of 10 linked tracks survived" in block["verdict"]
    assert "8 of 10 linked tracks survived" not in block["verdict"]


def test_optional_count_rejects_unsafe_metadata_but_preserves_zero():
    """Counts must survive JSON's integer boundary without lossy coercion."""
    cases = (
        (0, 0),
        (5, 5),
        (5.0, 5),
        (np.int64(5), 5),
        (np.float64(5.0), 5),
        (2.5, None),
        (-1, None),
        (True, None),
        (np.bool_(True), None),
        (2**53 - 1, 2**53 - 1),
        (2**53, None),
        (float("nan"), None),
        (float("inf"), None),
        ("5", None),
        (None, None),
    )
    for value, expected in cases:
        assert qcmod._optional_count(value) == expected, (value, expected)


def test_qc_ignores_invalid_optional_population_metadata():
    """Bad count metadata becomes unknown instead of a truncated population."""
    for value in (2.5, -1, True, 2**53):
        result = make_result(make_points(2, 12), n_tracks_before_filter=10)
        result.params["link"]["n_tracks_before_filter"] = value
        block = qcmod.assess(result, append_flags=False)
        assert block["tracks_before_filter_known"] is False, value
        assert block["n_tracks_before_filter"] is None, value
        assert block["n_tracks_analysed"] == 2, value


def test_linking_too_permissive_flag():
    """3 px steps with a 20 px gate is the classic silent-mislinking setup."""
    pts = make_points(40, 15, step_px=3.0)
    loose = qcmod.assess(make_result(pts, linking_distance_px=20.0))
    tight = qcmod.assess(make_result(pts, linking_distance_px=5.0))
    assert "linking_too_permissive" in [f["code"] for f in loose["flags"]]
    assert "linking_too_permissive" not in [f["code"] for f in tight["flags"]]
    note(
        f"3.0 px steps (p95 {loose['p95_step_px']:.2f}): 20 px gate -> ratio "
        f"{loose['linking_gate_vs_p95_step']:.2f} -> flagged; 5 px gate -> ratio "
        f"{tight['linking_gate_vs_p95_step']:.2f} -> clean"
    )

    missing = qcmod.assess(make_result(pts, linking_distance_px=None))
    assert missing["linking_distance_px"] is None
    assert "linking_too_permissive" not in [f["code"] for f in missing["flags"]]
    assert "not recorded" in missing["verdict"]
    note("unknown linking distance -> field is None, flag not evaluated, verdict says so")


def test_link_distance_key_aliases():
    pts = make_points(40, 15, step_px=3.0)
    for key in ("max_distance_px", "search_range_px", "distance_px"):
        r = make_result(pts, linking_distance_px=None)
        r.params["link"][key] = 20.0
        qc = qcmod.assess(r)
        assert qc["linking_distance_px"] == 20.0, key
        assert "linking_too_permissive" in [f["code"] for f in qc["flags"]], key
    r = make_result(pts, linking_distance_px=None)
    qc = qcmod.assess(r, linking_distance_px=20.0)
    assert qc["linking_distance_px"] == 20.0
    note("linking distance found under any of the link.py key aliases, or via the explicit kwarg")


def test_motion_linker_reports_both_effective_gates_and_detects_contradiction():
    """lap_motion now gates both prediction residual and raw displacement."""
    qc = qcmod.assess(
        make_result(
            make_points(30, 12, step_px=8.0),
            linking_distance_px=5.0,
            link_method="lap_motion",
            gap_max_speed_px_per_frame=18.0,
        )
    )
    assert qc["fraction_steps_over_gate"] > 0.9
    assert qc["linking_gate_type"] == "displacement_and_prediction_residual"
    assert qc["effective_linking_distance_px"] == 5.0
    assert qc["gap_closing_max_speed_px_per_frame"] == 18.0
    assert "raw-displacement limit" in qc["effective_linking_gate"]
    assert "prediction-residual cost gate" in qc["effective_linking_gate"]
    assert "cannot happen" in qc["verdict"]
    assert "do not contradict" not in qc["verdict"]
    note("lap_motion reports both gates and rejects a result that exceeds its raw ceiling")


def test_low_snr_flag():
    pts = make_points(40, 12)
    low = qcmod.assess(make_result(pts, snr=2.1))
    ok = qcmod.assess(make_result(pts, snr=6.4))
    assert "low_snr" in [f["code"] for f in low["flags"]]
    assert "low_snr" not in [f["code"] for f in ok["flags"]]
    assert abs(low["mean_snr"] - 2.1) < 1e-9
    note(f"low_snr: mean SNR {low['mean_snr']:.1f} -> flagged; {ok['mean_snr']:.1f} -> clean (threshold 3.0)")


def _suggestion(
    threshold_snr: float,
    detections_per_frame: float,
    slope: float | None,
    bracket: tuple[float, float] | None,
    bracket_counts: tuple[float, float] | None,
) -> dict:
    """The threshold-sensitivity part of a `detect.suggest_params` document."""
    return {
        "threshold_snr": threshold_snr,
        "detections_per_frame_at_threshold": detections_per_frame,
        "detection_count_log_slope": slope,
        "detection_count_log_slope_bracket_snr": (
            None if bracket is None else list(bracket)
        ),
        "detection_count_log_slope_bracket_detections_per_frame": (
            None if bracket_counts is None else list(bracket_counts)
        ),
    }


#: A count that the threshold decides: 41.0 detections per sampled frame at SNR
#: 18.3 and 2.5 at 27.5, a log-log slope of 6.87.
_THRESHOLD_DOMINATED = _suggestion(27.5, 2.5, 6.868, (18.3, 27.5), (41.0, 2.5))
#: Measured on the `realistic_tirf` preset, whose detection recall is 0.919.
_THRESHOLD_INDEPENDENT = _suggestion(5.0, 14.0, 1.355, (3.3, 7.5), (36.5, 12.0))


def test_detection_count_threshold_dependence_flag():
    """A count decided by the threshold rather than by the movie.

    The two suggestions are real measurements, one from the movie where this
    failure was found and one from the preset that recovers 92% of its comets.
    """
    pts = make_points(40, 12)
    steep = qcmod.assess(make_result(pts, detect_suggestion=_THRESHOLD_DOMINATED))
    flat = qcmod.assess(make_result(pts, detect_suggestion=_THRESHOLD_INDEPENDENT))
    codes_steep = [f["code"] for f in steep["flags"]]
    codes_flat = [f["code"] for f in flat["flags"]]

    assert "detection_count_threshold_dependent" in codes_steep
    assert "detection_count_threshold_dependent" not in codes_flat
    # The number is in the block as well as in the message, so a consumer can
    # read it without parsing prose.
    assert abs(steep["detection_count_log_slope"] - 6.868) < 1e-9
    assert abs(steep["detections_per_frame_at_threshold"] - 2.5) < 1e-9
    assert steep["detection_threshold_snr"] == 27.5
    assert steep["detection_count_log_slope_bracket_snr"] == [18.3, 27.5]
    assert steep["thresholds"]["max_detection_count_log_slope"] == 2.5

    msg = [
        f["message"]
        for f in steep["flags"]
        if f["code"] == "detection_count_threshold_dependent"
    ][0]
    # Both counts, so the size of the effect is visible, and the instruction to
    # look at the overlay before believing anything derived from it.
    assert "to 2.5 at the chosen 27.5" in msg, msg
    assert "41.0" in msg and "18.3" in msg, msg
    assert "overlay" in msg, msg

    # Exactly at the bound is not over it: the comparison is strict, so a
    # threshold moved to the measured value cannot flip the flag on its own.
    at_bound = qcmod.assess(
        make_result(
            pts,
            detect_suggestion=_suggestion(20.0, 5.0, 2.5, (13.3, 30.0), (30.0, 5.0)),
        )
    )
    assert "detection_count_threshold_dependent" not in [
        f["code"] for f in at_bound["flags"]
    ]
    note(
        "detection_count_threshold_dependent: log-log slope 6.87 (real EB1 movie, "
        "2.5 detections/frame at SNR 27.5 against 41.0 at 18.3) -> flagged; "
        "1.36 (realistic_tirf, recall 0.919) -> clean; 2.50 exactly -> clean "
        "(bound 2.50)"
    )


def _sourced(suggestion: dict, threshold_source: str) -> dict:
    """A suggestion that also records which `suggest_params` branch chose it."""
    return {**suggestion, "threshold_source": threshold_source}


def test_a_sweep_without_a_plateau_is_flagged_even_when_its_slope_is_gentle():
    """The no-plateau branch of the threshold sweep is threshold-decided.

    Three suggestions are real measurements. On the first 60 frames of
    CIL:40366 EB1 the sweep never plateaus, the static-background proxy picks
    10.0, and the local slope of 1.68 stays under the 2.5 bound; a window
    shifted by 5 frames picks 28.5 with 3.1 instead of 261 detections per
    frame. On a development raw-background row of the hybrid benchmark the
    proxy picks 20.0, where the sampled count is zero, so no slope exists. The
    knee on the first 60 frames of the Zenodo 4501412 EB3 movie is the control:
    a plateau with a gentle slope stays silent. The fourth suggestion is
    constructed to cover the `static_background_unresolved` label.
    """
    pts = make_points(40, 12)
    gentle = qcmod.assess(
        make_result(
            pts,
            detect_suggestion=_sourced(
                _suggestion(10.0, 269.0, 1.678, (6.7, 15.0), (410.0, 106.0)),
                "static_background",
            ),
        )
    )
    unmeasured = qcmod.assess(
        make_result(
            pts,
            detect_suggestion=_sourced(
                _suggestion(20.0, 0.0, None, None, None), "static_background"
            ),
        )
    )
    unresolved = qcmod.assess(
        make_result(
            pts,
            detect_suggestion=_sourced(
                _suggestion(30.0, 3.0, 1.2, (20.0, 30.0), (4.9, 3.0)),
                "static_background_unresolved",
            ),
        )
    )
    knee = qcmod.assess(
        make_result(
            pts,
            detect_suggestion=_sourced(
                _suggestion(16.5, 288.5, 0.778, (11.0, 24.8), (384.0, 204.0)), "knee"
            ),
        )
    )

    def message(block: dict) -> str | None:
        found = [
            f["message"]
            for f in block["flags"]
            if f["code"] == "detection_count_threshold_dependent"
        ]
        assert len(found) <= 1, found
        return found[0] if found else None

    assert gentle["detection_threshold_source"] == "static_background"
    assert knee["detection_threshold_source"] == "knee"
    assert gentle["detection_count_log_slope"] < 2.5

    gentle_msg = message(gentle)
    assert gentle_msg is not None
    assert "No count plateau" in gentle_msg, gentle_msg
    assert "proxy chose threshold_snr 10.0" in gentle_msg, gentle_msg
    assert "269.0 detections per frame" in gentle_msg, gentle_msg
    assert "1.68" in gentle_msg and "overlay" in gentle_msg, gentle_msg

    unmeasured_msg = message(unmeasured)
    assert unmeasured["detection_count_log_slope"] is None
    assert unmeasured_msg is not None
    assert "Slope unavailable: a neighbouring threshold gives zero detections" in unmeasured_msg, unmeasured_msg

    assert message(unresolved) is not None
    assert message(knee) is None
    note(
        "detection_count_threshold_dependent without a plateau: static_background "
        "at 10.0 with slope 1.68 (CIL first 60 frames) -> flagged; "
        "static_background at 20.0 with no measurable slope -> flagged; "
        "static_background_unresolved -> flagged; knee at 16.5 with slope 0.78 "
        "(EB3 first 60 frames) -> clean"
    )


def test_threshold_sensitivity_is_absent_rather_than_wrong():
    """Three ways there is no honest slope to report, and none of them may
    produce a number or a flag."""
    pts = make_points(40, 12)

    # 1. auto_params was never used, so nothing measured it.
    none_at_all = qcmod.assess(make_result(pts))
    assert none_at_all["detection_count_log_slope"] is None
    assert none_at_all["detections_per_frame_at_threshold"] is None
    assert none_at_all["detection_threshold_snr"] is None

    # 2. The suggestion exists but the detector ran at a different threshold, so
    # the slope describes a run that did not happen. The realised threshold is
    # still reported, because that one is a fact about this run.
    overridden = qcmod.assess(
        make_result(
            pts, detect_suggestion=_THRESHOLD_DOMINATED, detect_threshold_snr=12.0
        )
    )
    assert overridden["detection_threshold_snr"] == 12.0
    assert overridden["detection_count_log_slope"] is None
    assert overridden["detection_count_log_slope_bracket_snr"] is None
    assert "detection_count_threshold_dependent" not in [
        f["code"] for f in overridden["flags"]
    ]

    # 3. The threshold was used, but the count at it was zero, so the suggestion
    # itself reports no slope. Null must not read as "fine".
    empty = qcmod.assess(
        make_result(pts, detect_suggestion=_suggestion(31.5, 0.0, None, None, None))
    )
    assert empty["detection_threshold_snr"] == 31.5
    assert empty["detections_per_frame_at_threshold"] == 0.0
    assert empty["detection_count_log_slope"] is None
    assert "detection_count_threshold_dependent" not in [
        f["code"] for f in empty["flags"]
    ]
    note(
        "threshold sensitivity is null, never 0.0 or an infinity, when "
        "auto_params was unused, when its threshold was overridden, and when the "
        "count at the chosen threshold is zero"
    )


def test_drift_uncorrected_flag():
    pts = make_points(40, 12)
    big = qcmod.assess(make_result(pts, drift=[0.5, -0.4], drift_applied=False))
    fixed = qcmod.assess(make_result(pts, drift=[0.5, -0.4], drift_applied=True))
    small = qcmod.assess(make_result(pts, drift=[0.02, -0.11], drift_applied=False))
    assert "drift_uncorrected" in [f["code"] for f in big["flags"]]
    assert "drift_uncorrected" not in [f["code"] for f in fixed["flags"]]
    assert "drift_uncorrected" not in [f["code"] for f in small["flags"]]
    mag = math.hypot(0.5, 0.4)
    assert abs(big["drift_magnitude_px_per_frame"] - mag) < 1e-9
    msg = [f["message"] for f in big["flags"] if f["code"] == "drift_uncorrected"][0]
    # 0.640 px/frame * 0.107 µm/px * 60/2 = 2.055 µm/min of apparent motion
    assert "2.1 µm/min" in msg, msg
    note(
        f"drift_uncorrected: |drift| {mag:.3f} px/frame uncorrected -> flagged, message quantifies it as "
        "2.1 µm/min of apparent directed motion; corrected -> clean; 0.11 px/frame -> clean"
    )


def test_few_tracks_flag():
    few = qcmod.assess(make_result(make_points(8, 12)))
    many = qcmod.assess(make_result(make_points(40, 12)))
    assert "few_tracks" in [f["code"] for f in few["flags"]]
    assert "few_tracks" not in [f["code"] for f in many["flags"]]
    note(f"few_tracks: {few['n_tracks_analysed']} analysed -> flagged; {many['n_tracks_analysed']} -> clean (threshold 20)")


# --------------------------------------------------------------------------- #
# A run that measured nothing must not report as one that measured something
#
# `mt_track` with threshold_snr=100 returned status ok, a ready viewer, a WARN
# verdict and "Counts: 0 tracks, 0 analysed, 0 detections" — and the only two
# things it said were `few_tracks` ("Pool more cells or more fields of view",
# which cannot help when the detector never fired) and `segments_from_comets`
# ("Dynamics were measured from EB-comet tracks", asserted when nothing was
# measured). Nothing anywhere said the threshold was too high.
# --------------------------------------------------------------------------- #


#: The suggestion `cli.track` records for a movie whose auto-selection found a
#: knee. Values are the ones a real 256x256 synthetic EB movie produced; what
#: matters to these tests is that they are present and differ from the threshold
#: the run was told to use.
KNEE_SUGGESTION = {
    "method": "dog",
    "sigma_px": 1.36,
    "threshold_snr": 5.0,
    "min_separation_px": 2.7,
    "edge_margin_px": 2.7,
    "null_peak_snr": 4.215,
    "threshold_source": "knee",
    "threshold_floor": 4.8,
    "knee_found": True,
    "plausible_range": [5.0, 7.5],
}


def empty_points() -> pd.DataFrame:
    """What `link` returns when the detector produced nothing to link."""
    return mtypes.empty_frame(mtypes.POINT_COLUMNS)


def zero_detection_result(**kwargs):
    """A run whose detector fired zero times, as `threshold_snr=100` produces."""
    kwargs.setdefault("detect_suggestion", KNEE_SUGGESTION)
    kwargs.setdefault("detect_threshold_snr", 100.0)
    kwargs.setdefault("n_tracks_before_filter", 0)
    kwargs.setdefault("summary", {"min_track_length_frames": 5, "dynamics": {"comet_mode": True}})
    return make_result(empty_points(), **kwargs)


def messages(qc) -> dict:
    return {f["code"]: f["message"] for f in qc["flags"]}


def explanation(message: str) -> str:
    """A flag message after its plain opening sentence (``qc._lead``)."""
    return message.split(". ", 1)[1]


def test_zero_detections_is_flagged_and_names_the_threshold_that_caused_it():
    qc = qcmod.assess(zero_detection_result())
    msg = messages(qc)
    assert "no_detections" in msg, sorted(msg)
    level = [f["level"] for f in qc["flags"] if f["code"] == "no_detections"][0]
    assert level == "warn", level
    # The threshold that produced the zero, and the range this movie's own data
    # supports. Quoting the suggestion is a measurement, not a guess: the run
    # computed it before the supplied threshold overrode it.
    assert "threshold_snr=100" in msg["no_detections"]
    assert "threshold_snr=5" in msg["no_detections"]
    assert "5-7.5" in msg["no_detections"]
    assert "4.215" in msg["no_detections"]
    assert "measured nothing" in msg["no_detections"]
    # And the advice that cannot help is refused in as many words.
    assert "cannot help" in msg["no_detections"]

    clean = qcmod.assess(make_result(make_points(40, 12)))
    assert "no_detections" not in [f["code"] for f in clean["flags"]]
    note(
        "no_detections fires at 0 detections, quotes the 100 that caused it and "
        "the 5 (range 5-7.5, noise floor 4.215) this movie supports; a run with "
        "detections stays clean"
    )


def test_no_flag_advises_pooling_when_there_is_nothing_to_pool():
    """The defect in one assertion: 'Pool more cells or more fields of view' was
    the only advice a zero-detection run offered."""
    qc = qcmod.assess(zero_detection_result())
    for code, message in messages(qc).items():
        assert "Pool more cells" not in message, (code, message)
    # ...and it is still the right advice for a genuinely small population.
    small = qcmod.assess(make_result(make_points(8, 12)))
    assert "pool more cells" in messages(small)["few_tracks"]
    note(
        "'Pool more cells or more fields of view' is absent from every flag on a "
        "zero-detection run and still present on an 8-track one"
    )


def test_few_tracks_names_the_stage_that_emptied_the_run():
    """Which stage produced the zero decides both what is true and what would
    help. One message for four different situations named none of them."""
    no_detections = messages(qcmod.assess(zero_detection_result()))["few_tracks"]
    assert "no detections to link" in no_detections, no_detections
    assert "no-detections flag" in no_detections

    # Detections exist; linking produced no track from them. `make_result` builds
    # the detection table from the points, so detections are supplied directly.
    linked_nothing = make_result(empty_points(), n_tracks_before_filter=0)
    # One detection per frame: enough that the linker, not the detector, is the
    # stage that emptied the run. Fewer than one per frame is "almost nothing
    # was detected" (test_trust_per_quantity.py).
    linked_nothing.source.n_frames = 30
    linked_nothing.detections = pd.DataFrame(
        {
            "frame": np.arange(30, dtype=np.int64),
            "det_id": np.arange(30, dtype=np.int64),
            "y_px": np.linspace(10.0, 200.0, 30),
            "x_px": np.linspace(10.0, 200.0, 30),
            "intensity": np.full(30, 1000.0),
            "snr": np.full(30, 6.4),
            "sigma_px": np.full(30, 1.8),
            "angle_rad": np.full(30, np.nan),
            "elongation": np.full(30, np.nan),
        }
    )
    unlinked = messages(qcmod.assess(linked_nothing))["few_tracks"]
    assert "Linking produced no tracks from 30 detections" in unlinked, unlinked
    assert "no_detections" not in [
        f["code"] for f in qcmod.assess(linked_nothing)["flags"]
    ]

    # Tracks exist; every one of them is shorter than the filter. Three frames
    # per track, so the movie is given three frames: 18 detections is then six
    # per frame, and the length filter, not the detector, emptied the run.
    too_short_result = make_result(make_points(6, 3), n_tracks_before_filter=6)
    too_short_result.source.n_frames = 3
    all_too_short = qcmod.assess(too_short_result)
    short = messages(all_too_short)["few_tracks"]
    assert "All 6 linked tracks were shorter than 5 frames" in short, short

    # And a real, merely small population keeps the original wording.
    small = messages(qcmod.assess(make_result(make_points(8, 12))))["few_tracks"]
    assert explanation(small).startswith("Only 8 tracks passed the 5-frame filter"), small
    note(
        "few_tracks names the emptying stage: no detections / no links from 30 "
        "detections / all 6 tracks below the filter / 8 tracks is merely small"
    )


def test_segments_from_comets_does_not_assert_a_measurement_that_did_not_happen():
    empty = messages(qcmod.assess(zero_detection_result()))["segments_from_comets"]
    assert "Dynamics were measured" not in empty, empty
    assert explanation(empty).startswith("No segments; dynamics unmeasured"), empty
    assert "not zero" in empty
    # The half that is true regardless of what was measured survives.
    assert "cannot bound catastrophe frequency" in empty

    # A run that did measure segments still says so, and says how many.
    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)
    measured = messages(
        qcmod.assess(make_result(pts, segments=seg, summary=summary))
    )["segments_from_comets"]
    assert explanation(measured).startswith("Measured "), measured
    assert f"Measured {len(seg)} segments" in measured, measured

    # The segments table is the authority, not the summary's count: a result
    # carrying segments but no summary must still report them as measured.
    # Reading only the summary would call this run empty.
    from_table = messages(
        qcmod.assess(make_result(pts, segments=seg, summary={}))
    )["segments_from_comets"]
    assert f"Measured {len(seg)} segments" in from_table, from_table
    note(
        f"segments_from_comets: 0 segments -> 'No dynamics were measured'; "
        f"{len(seg)} segments -> 'Dynamics were measured from {len(seg)} segments', "
        "counted from the segments table even with no summary"
    )


def test_labelled_tip_declaration_does_not_report_rates_it_never_measured():
    """The sibling of the same shape: the labelled-tip branch said 'The reported
    shrinkage rate ... rest on that declaration' on a run reporting none."""
    declared = {
        "comet_mode": False,
        "marker_mode_source": "cli_argument",
    }
    empty = make_result(
        empty_points(),
        n_tracks_before_filter=0,
        summary={"min_track_length_frames": 5, "dynamics": {"comet_mode": False}},
    )
    empty.params["dynamics"] = declared
    message = messages(qcmod.assess(empty))["labelled_tip_mode_asserted"]
    assert "The reported shrinkage rate" not in message, message
    assert "no shrinkage/rescue/catastrophe/dynamicity measured" in message, message
    assert "No segments" in message, message

    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=False)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)
    measured_result = make_result(pts, segments=seg, summary=summary)
    measured_result.params["dynamics"] = declared
    measured = messages(qcmod.assess(measured_result))["labelled_tip_mode_asserted"]
    assert "Reported shrinkage/rescue/catastrophe/dynamicity depend" in measured, measured
    note(
        "labelled_tip_mode_asserted claims 'the reported shrinkage rate ... rests "
        "on that declaration' only when segments exist"
    )


def test_drift_uncorrected_does_not_claim_it_biased_tracks_that_do_not_exist():
    """Drift is measured from the frames, so the figure stands on an empty run —
    but 'adds apparent directed motion to every track' describes an empty set,
    and 'Re-run with correct_drift=True' fixes nothing on its own."""
    empty = messages(
        qcmod.assess(zero_detection_result(drift=[0.5, -0.4]))
    )["drift_uncorrected"]
    assert "biases growth rates" not in empty, empty
    assert "No track survived to carry it" in empty, empty
    assert "0.64 px/frame" in empty, empty  # the measured figure still stands

    tracked = messages(
        qcmod.assess(make_result(make_points(40, 12), drift=[0.5, -0.4]))
    )["drift_uncorrected"]
    assert "biases growth rates" in tracked, tracked
    note(
        "drift_uncorrected keeps its measured figure on an empty run but drops "
        "the claim that it biased tracks, and keeps the claim when tracks exist"
    )


def test_the_verdict_on_an_empty_run_claims_nothing_it_did_not_measure():
    qc = qcmod.assess(zero_detection_result())
    v = qc["verdict"]
    assert "growth is measured directly" not in v, v
    assert "safe to report" not in v, v
    # The 0.0 px linking gate was never applied to anything, so the verdict must
    # not analyse it as though it had been.
    assert "prediction-residual gate" not in v, v
    assert "measured nothing at all" in v, v
    assert "threshold_snr=100" in v, v
    assert "no_detections" in v, v
    # Calibration is read from the movie, not from the tracks, so it survives.
    assert "Calibration came from user and still stands" in v, v
    note(f"empty-run verdict: {v}")


def test_the_verdict_does_not_grade_numbers_that_were_never_produced():
    """'fix them before publishing these numbers' and 'these numbers are safe to
    report' both name a result. With no analysed track there is none, in all
    three closing branches."""
    # Warns present, nothing analysed.
    warned = qcmod.assess(zero_detection_result())["verdict"]
    assert "before publishing these numbers" not in warned, warned
    assert "no numbers here to publish or to correct" in warned or (
        "measured nothing at all" in warned
    ), warned

    # No warns and nothing analysed. `few_tracks` normally guarantees a warn at
    # zero, so this branch is reached the way the docstring says a threshold may
    # be moved: a caller who has deliberately disabled the minimum. Detections
    # exist, so `no_detections` stays quiet too.
    detections = pd.DataFrame(
        {
            "frame": np.arange(30, dtype=np.int64),
            "det_id": np.arange(30, dtype=np.int64),
            "y_px": np.linspace(10.0, 200.0, 30),
            "x_px": np.linspace(10.0, 200.0, 30),
            "intensity": np.full(30, 1000.0),
            "snr": np.full(30, 6.4),
            "sigma_px": np.full(30, 1.8),
            "angle_rad": np.full(30, np.nan),
            "elongation": np.full(30, np.nan),
        }
    )
    clean_empty = make_result(empty_points(), n_tracks_before_filter=0)
    clean_empty.detections = detections
    clean = qcmod.assess(clean_empty, min_analysed_tracks=0)
    assert [f["code"] for f in clean["flags"]] == []
    v = clean["verdict"]
    assert "safe to report" not in v, v
    assert "no numbers to report" in v, v

    # And a real result is still graded: the verdict opens with its trust lines.
    good = qcmod.assess(make_result(make_points(40, 12)))["verdict"]
    assert good.startswith("Growth rate "), good
    assert "no numbers to report" not in good, good
    note("the closing verdict grades numbers only when analysed tracks exist")


def test_the_verdict_does_not_claim_growth_was_measured_without_a_segment():
    """Detections and tracks, but nothing segmented. The empty-run early return
    does not cover this — there ARE detections here — and the closing EB-comet
    sentence is a claim about this run, so it needs a segment behind it."""
    pts = make_points(40, 12)
    unsegmented = qcmod.assess(
        make_result(
            pts,
            summary={
                "min_track_length_frames": 5,
                "dynamics": {"comet_mode": True, "n_segments": 0},
            },
        )
    )
    assert unsegmented["n_detections"] > 0
    assert unsegmented["comet_mode"] is True
    v = unsegmented["verdict"]
    assert "growth is measured directly" not in v, v
    assert "no segments were produced, so no growth rate was measured here" in v, v
    # The half that is about the modality rather than this run survives.
    assert "not bounds on catastrophe frequency" in v, v

    segmented_points = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(segmented_points, CAL, comet_mode=True)
    measured = qcmod.assess(
        make_result(
            segmented_points,
            segments=seg,
            summary=dyn.compute_summary(segmented_points, None, seg, CAL, n_frames=300),
        )
    )["verdict"]
    assert "growth is measured directly" in measured, measured
    note(
        "the closing EB-comet verdict sentence claims growth was measured only "
        f"when segments exist: 0 segments -> withheld, {len(seg)} -> claimed"
    )


def test_no_flag_or_verdict_on_an_empty_run_asserts_a_measurement():
    """The sibling sweep. Any phrase asserting that something WAS measured is a
    defect on a run where nothing was, whichever flag it appears in — so this
    test does not name the flags, only the claims."""
    qc = qcmod.assess(zero_detection_result(drift=[0.5, -0.4]))
    forbidden = (
        "Dynamics were measured",
        "Pool more cells",
        "wide confidence intervals",
        "growth is measured directly",
        "safe to report",
        "The reported shrinkage rate",
        "biases growth rates",
    )
    haystack = [("verdict", qc["verdict"])] + [
        (f["code"], f["message"]) for f in qc["flags"]
    ]
    for where, text in haystack:
        for phrase in forbidden:
            assert phrase not in text, f"{where} asserts {phrase!r}: {text}"
    note(
        f"{len(haystack)} strings on an empty run checked against "
        f"{len(forbidden)} measurement-asserting phrases; none present"
    )


def test_an_omitted_detection_table_is_not_read_as_a_run_that_detected_nothing():
    """`--no-detections` omits the table from the document, and `io.read_result`
    materialises an empty frame for it — so "we looked and found none" and "we
    never saved what we found" arrive identical. Re-assessing a re-read result
    must not turn 167 detections into a run that measured nothing. The recorded
    count is what survives the round trip and settles it."""
    pts = make_points(30, 12)
    omitted = make_result(pts, n_tracks_before_filter=34)
    omitted.detections = mtypes.empty_frame(mtypes.DETECTION_COLUMNS)
    omitted.summary = {"min_track_length_frames": 5, "n_detections": 167}
    qc = qcmod.assess(omitted)
    assert "no_detections" not in [f["code"] for f in qc["flags"]], qc["flags"]
    # The count is republished as the one that was recorded, not as the zero the
    # empty table would imply.
    assert qc["n_detections"] == 167
    assert "measured nothing" not in qc["verdict"], qc["verdict"]

    # An explicit null is the third state: `curation` writes it when an imported
    # result omitted the table, because "a historical count cannot be
    # reconstructed and must become null, not stale". Unknown is not zero.
    unknown = make_result(empty_points(), n_tracks_before_filter=0)
    unknown.summary = {"min_track_length_frames": 5, "n_detections": None}
    unknown_qc = qcmod.assess(unknown)
    assert "no_detections" not in [f["code"] for f in unknown_qc["flags"]]
    assert "measured nothing" not in unknown_qc["verdict"], unknown_qc["verdict"]
    few = messages(unknown_qc)["few_tracks"]
    assert "which stage emptied the run cannot be said" in few, few
    assert "no detections to link" not in few, few

    # And an empty table whose recorded count really is zero still fires.
    genuinely_empty = make_result(empty_points(), n_tracks_before_filter=0)
    genuinely_empty.summary = {"min_track_length_frames": 5, "n_detections": 0}
    assert "no_detections" in [
        f["code"] for f in qcmod.assess(genuinely_empty)["flags"]
    ]
    note(
        "an omitted detection table keeps its recorded count (167, no flag); an "
        "explicitly null count reports the stage as unknown; a recorded 0 still fires"
    )


def test_tracks_prove_detection_ran_whatever_the_detections_field_says():
    """A result with `detections: null` and three real tracks was reported as
    having detected nothing and tracked nothing.

    `io.read_result` collapses `detections: null` and `detections: []` into one
    empty frame, so the table cannot answer "did detection run?" after a round
    trip. A track is built out of detections, so any track proves it did. That
    signal survives the read; the table does not.

    The direction of this failure is what makes it worse than the defect it came
    from: a false "we found nothing" on a movie that does contain tracks makes a
    user discard good data.
    """
    tracked = make_points(3, [4, 8, 9])

    def with_summary(summary):
        r = make_result(tracked, n_tracks_before_filter=3, summary=summary)
        # Exactly what the reader produces for `detections: null`.
        r.detections = mtypes.empty_frame(mtypes.DETECTION_COLUMNS)
        return qcmod.assess(r)

    # Three ways the count can arrive beside a null table, all with real tracks.
    for label, summary in (
        ("count preserved", {"min_track_length_frames": 5, "n_detections": 16}),
        ("count says zero", {"min_track_length_frames": 5, "n_detections": 0}),
        ("count absent", {"min_track_length_frames": 5}),
        ("count explicitly unknown", {"min_track_length_frames": 5, "n_detections": None}),
    ):
        qc = with_summary(summary)
        codes = [f["code"] for f in qc["flags"]]
        assert "no_detections" not in codes, f"{label}: {codes}"
        assert "measured nothing" not in qc["verdict"], f"{label}: {qc['verdict']}"
        assert "nothing was tracked" not in qc["verdict"], f"{label}: {qc['verdict']}"

    # The control the false claim must be distinguishable from: a genuinely
    # empty run, where the table is empty AND nothing downstream exists. This
    # must still fire, or the fix above has simply disabled the flag.
    empty = qcmod.assess(zero_detection_result())
    assert "no_detections" in [f["code"] for f in empty["flags"]]
    assert "measured nothing" in empty["verdict"]
    note(
        "three tracks with a null detections table: no_detections stays silent "
        "under all four summary shapes; a run with no tracks still fires it"
    )


def test_no_detections_says_something_different_when_the_suggestion_was_used():
    """A movie that detects nothing at its own measured threshold is a different
    problem, and 'run it at the suggested value' would be a tautology there."""
    used = qcmod.assess(
        zero_detection_result(detect_threshold_snr=KNEE_SUGGESTION["threshold_snr"])
    )
    message = messages(used)["no_detections"]
    assert "even at the measured threshold" in message, message
    assert "channel, z-plane" in message, message

    # And with no suggestion recorded at all, no range is invented.
    none = qcmod.assess(
        zero_detection_result(detect_suggestion=None, detect_threshold_snr=100.0)
    )
    bare = messages(none)["no_detections"]
    assert "No automatic threshold range recorded" in bare, bare
    assert "mtrack suggest" in bare, bare
    assert "5-7.5" not in bare, bare
    note(
        "no_detections has three branches: suggestion not used (quote it), "
        "suggestion used (check channel/z/background), none recorded (measure one)"
    )


def connector_visible_flag_chars() -> int:
    """Read the connector's flag-message cap and subtract the space it uses to point to
    the full text. Check that the retained span contains the scientific advice.
    """
    limits = (
        pathlib.Path(__file__).resolve().parents[2] / "connector" / "src" / "limits.ts"
    ).read_text(encoding="utf-8")
    cap = int(re.search(r"maxFlagMessageChars:\s*(\d+)", limits).group(1))
    max_flags = int(re.search(r"maxFlags:\s*(\d+)", limits).group(1))
    # The longest pointer: the last flag the connector carries.
    pointer = (
        f" … [message cut at {cap} characters; the full text is "
        f"qc.flags[{max_flags - 1}].message in the result document]"
    )
    return cap - len(pointer)


_CONNECTOR_VISIBLE_FLAG_CHARS = min(399, connector_visible_flag_chars())



def test_no_detections_advice_survives_the_connector_truncation():
    """Each branch's *action* has to fit inside the connector's budget.

    Leading with the remedy is not enough on its own; it has to lead within the
    budget. The auto-selected branch put 219 characters of measured range between
    "the threshold used was already the one auto-selection measured for this
    movie" and its conclusion, so the connector's copy stopped on "4.215 as the
    noise-only floor" and never reached "lowering it further has little room
    before it admits noise" or "check the channel, the z-plane and the
    background". The last number left on screen was the floor at which every
    detection is noise, in the one branch that exists to say the threshold is not
    what to change. `connector/scripts/no-detections-caveat-check.mjs` holds the
    other half of this seam.
    """
    branches = {
        "suggestion not used": (
            {"detect_threshold_snr": 100.0},
            "Re-run at measured threshold_snr=5",
        ),
        "suggestion used": (
            {"detect_threshold_snr": KNEE_SUGGESTION["threshold_snr"]},
            "check the channel, z-plane and background",
        ),
        "no suggestion recorded": (
            {"detect_suggestion": None, "detect_threshold_snr": 100.0},
            "run `mtrack suggest`",
        ),
    }
    widths = []
    for label, (kwargs, action) in branches.items():
        message = messages(qcmod.assess(zero_detection_result(**kwargs)))["no_detections"]
        visible = message[:_CONNECTOR_VISIBLE_FLAG_CHARS]
        assert action in visible, (
            f"{label}: {action!r} falls past character "
            f"{_CONNECTOR_VISIBLE_FLAG_CHARS} of a {len(message)}-character "
            f"message, so the connector drops it: {visible}"
        )
        widths.append(f"{label} {visible.index(action) + len(action)}")
    note(
        "every no_detections branch keeps its action inside the "
        f"{_CONNECTOR_VISIBLE_FLAG_CHARS} characters the connector shows "
        f"(ends at {', '.join(widths)})"
    )


def test_a_never_written_detections_table_is_unknown_not_zero():
    """Zero and unknown are different claims, over all four ways they arrive.

    The tables here are never ``None``, so ``"detections": null`` and
    ``"detections": []`` read back byte-identical and only
    ``Result.detections_present`` separates them. Without consulting it,
    ``write_result(include_detections=False)`` then ``read_result`` produced
    "The detector produced 0 detections, so this run measured nothing" for a
    detector run whose output was simply never saved.

    Both unknown-signals are checked, not just that one. ``detections_present``
    on its own returns the curated case — an imported result whose historical
    count "cannot be reconstructed and must become null, not stale" — to a
    claimed zero, so it trades one false claim for another. The count is known
    only when neither signal denies it.

    The verdict is asserted beside the flag deliberately. ``assess`` and
    ``verdict`` each decided this independently, so fixing only the count block
    left the flag correctly silent while the verdict still opened "The detector
    found 0 spots … this run measured nothing at all".
    """
    def assess_with(detections_present, summary):
        result = make_result(
            empty_points(), n_tracks_before_filter=0, summary=dict(summary)
        )
        result.detections_present = detections_present
        return qcmod.assess(result)

    absent = {"min_track_length_frames": 5}
    explicit_none = {"min_track_length_frames": 5, "n_detections": None}
    cases = (
        # label, detections_present, summary, the count is known
        ("table written and empty; no summary count", True, absent, True),
        ("table never written; no summary count", False, absent, False),
        ("table written; summary count explicit None", True, explicit_none, False),
        ("table never written; summary count explicit None", False, explicit_none, False),
    )
    for label, present, summary, known in cases:
        qc = assess_with(present, summary)
        codes = [f["code"] for f in qc["flags"]]
        # The flag firing *is* the claim "the count is known and it is zero".
        assert ("no_detections" in codes) is known, (label, codes)
        # …and the verdict must be making the same claim, not the opposite one.
        claims_measured_zero = (
            "found 0 spots" in qc["verdict"] or "measured nothing" in qc["verdict"]
        )
        assert claims_measured_zero is known, (label, qc["verdict"])
        # The block itself must not report a zero the flags and verdict refuse
        # to claim: `summary.n_detections: null` beside `qc.n_detections: 0` is
        # one document making two different claims about the same quantity.
        assert (qc["n_detections"] == 0) is known, (label, qc["n_detections"])
        assert (qc["n_detections"] is None) is not known, (label, qc["n_detections"])
        if not known:
            # An unknown count cannot name the stage that emptied the run.
            assert "cannot be said" in messages(qc)["few_tracks"], (
                label,
                messages(qc)["few_tracks"],
            )
    # The verdict's earliest return — no analysed tracks and no pre-filter count
    # — quotes the detection count and sits *before* the zero-detection branch,
    # so it is the one place a count reaches a reader unvetted. None of the
    # cases above reach it: they all record a pre-filter count. It announced
    # "The detection step found 0 spots" for a never-written table.
    def unfiltered(detections_present):
        result = make_result(empty_points(), summary={"min_track_length_frames": 5})
        result.detections_present = detections_present
        return qcmod.assess(result)

    unrecorded = unfiltered(False)
    assert unrecorded["tracks_before_filter_known"] is False, unrecorded["verdict"]
    assert "spots" not in unrecorded["verdict"], unrecorded["verdict"]
    assert "not recorded either" in unrecorded["verdict"], unrecorded["verdict"]
    # …while a measured zero still gets named, or the fix has simply gone silent.
    measured = unfiltered(True)
    assert measured["tracks_before_filter_known"] is False, measured["verdict"]
    assert "found 0 spots" in measured["verdict"], measured["verdict"]

    # `verdict` is module-level and `assess` is its only caller, so the
    # summary-only fallback that serves a hand-assembled qc block is a branch no
    # assertion above reaches. Exercise it directly, or it rots unnoticed.
    written = assess_with(True, absent)
    flags = [
        mtypes.Flag(f["level"], f["code"], f["message"]) for f in written["flags"]
    ]
    inferred = qcmod.verdict(written, absent, flags)
    assert "found 0 spots" in inferred, inferred
    inferred_unknown = qcmod.verdict(written, explicit_none, flags)
    assert "found 0 spots" not in inferred_unknown, inferred_unknown
    # And an explicit argument overrides whatever the summary would have implied.
    assert "found 0 spots" not in qcmod.verdict(
        written, absent, flags, detections_known=False
    )

    note(
        "detection count over four provenance states: only a written, empty "
        "table with no contradicting summary count is a measured zero; flag and "
        "verdict agree in all four, and verdict's summary-only fallback still "
        "reads an explicit null"
    )


def test_segments_from_comets_flag():
    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)
    r = make_result(pts, segments=seg, summary=summary)
    qc = qcmod.assess(r)
    codes = [f["code"] for f in qc["flags"]]
    assert "segments_from_comets" in codes
    lvl = [f["level"] for f in qc["flags"] if f["code"] == "segments_from_comets"][0]
    assert lvl == "info"
    assert qc["comet_mode"] is True
    flag_message = next(
        f["message"] for f in qc["flags"] if f["code"] == "segments_from_comets"
    )
    assert "Apparent comet disappearance rates" in flag_message
    assert "cannot bound catastrophe frequency" in flag_message
    assert "not bounds on catastrophe frequency" in qc["verdict"]
    note(
        f"segments_from_comets raised at level '{lvl}' from "
        "summary['dynamics']['comet_mode']; flag and verdict identify apparent "
        "comet-disappearance rates without claiming a bound"
    )


def test_an_unrecorded_marker_mode_is_unknown_not_labelled_tip():
    """`comet_mode` decides whether four quantities exist, so it may not default.

    ``False`` here is not a neutral fallback: it asserts *not comet mode*, which
    is the claim that shrinkage, rescue, dynamicity and percent-time-shrink are
    observable. A result whose marker mode reached none of its carriers came back
    declaring itself labelled-tip, and every flag that would have said otherwise
    went quiet — silence a reader reads as "ordinary data, quote away".

    Three carriers are checked, most durable first, and the third is one `assess`
    never consulted: ``params['dynamics']``. That is the dict
    ``io.read_result`` rehydrates the segment ``attrs`` *from*, so it is what
    actually survives a document round trip; reading it directly also covers an
    in-memory table rebuilt from records, where the attrs are gone but params are
    intact.
    """
    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)

    def assess_with(drop_summary=False, drop_params=False, drop_attrs=False,
                    params_dynamics=None):
        r = make_result(pts, segments=seg.copy(), summary=dict(summary))
        if params_dynamics is not None:
            r.params["dynamics"] = dict(params_dynamics)
        if drop_summary:
            r.summary.pop("dynamics", None)
        if drop_params:
            r.params.pop("dynamics", None)
        if drop_attrs:
            r.segments.attrs.pop("mtrack_dynamics", None)
        return qcmod.assess(r)

    # Each carrier alone is enough, including the params one.
    for label, qc in (
        ("summary only", assess_with(drop_params=True, drop_attrs=True)),
        ("params only", assess_with(drop_summary=True, drop_attrs=True,
                                    params_dynamics={"comet_mode": True})),
        ("attrs only", assess_with(drop_summary=True, drop_params=True)),
    ):
        assert qc["comet_mode"] is True, (label, qc["comet_mode"])
        assert "segments_from_comets" in [f["code"] for f in qc["flags"]], label

    # No carrier: unknown, and it must not read as False anywhere.
    blind = assess_with(drop_summary=True, drop_params=True, drop_attrs=True)
    assert blind["comet_mode"] is None, blind["comet_mode"]
    assert blind["comet_mode"] is not False
    # The two modality flags key off a truthy comet_mode, so they stay silent…
    assert "segments_from_comets" not in [f["code"] for f in blind["flags"]]
    assert "labelled_tip_mode_asserted" not in [f["code"] for f in blind["flags"]]
    # …and a flag of its own carries the state instead. The verdict alone is not
    # enough: the connector reproduces flags but derives its own verdict from
    # flag levels, so a verdict-only caveat reaches nobody using it.
    unrecorded = messages(blind)["marker_mode_unrecorded"]
    level = [
        f["level"] for f in blind["flags"] if f["code"] == "marker_mode_unrecorded"
    ][0]
    assert level == "warn", level
    for needle in ("shrinkage", "rescue", "dynamicity",
                   "percent-time-shrink", "missing data", "are unverified"):
        assert needle in unrecorded, (needle, unrecorded)
    # The advice has to be an action the reader can take, and it has to survive
    # the connector's window like every other flag's does.
    visible = unrecorded[:_CONNECTOR_VISIBLE_FLAG_CHARS]
    for action in ("re-run dynamics with explicit marker mode",
                   "restore original params.dynamics"):
        assert action in visible, (action, len(unrecorded), visible)
    # It must not assert a modality it does not know.
    for forbidden in ("EB-comet data", "plus-end comets", "labelled tip"):
        assert forbidden not in unrecorded, (forbidden, unrecorded)
    for needle in ("marker mode was not recorded", "params.dynamics",
                   "not observable", "Those four are unverified"):
        assert needle in blind["verdict"], (needle, blind["verdict"])
    # And it must not simultaneously make the positive claim.
    assert "This is EB-comet data" not in blind["verdict"], blind["verdict"]

    # A run with no dynamics at all has nothing to be unsure about: the question
    # does not arise, so the historical False stands rather than spreading nulls.
    plain = qcmod.assess(make_result(make_points(40, 12)))
    assert plain["comet_mode"] is False, plain["comet_mode"]
    assert "marker mode was not recorded" not in plain["verdict"]

    note(
        "comet_mode is tri-state: any one of summary/params/attrs establishes "
        "it, none leaves it null with the verdict saying so, and a run without "
        "dynamics stays False"
    )

    # also detectable straight off segments.attrs when no summary was built
    r2 = make_result(pts, segments=seg, summary={})
    assert "segments_from_comets" in [f["code"] for f in qcmod.assess(r2)["flags"]]
    note("...and also from segments.attrs when compute_summary was not run")

    non = dyn.segment_tracks(pts, CAL, comet_mode=False)
    r3 = make_result(pts, segments=non, summary=dyn.compute_summary(pts, None, non, CAL))
    assert "segments_from_comets" not in [f["code"] for f in qcmod.assess(r3)["flags"]]


def test_recorded_marker_mode_rejects_truthy_non_booleans_and_conflicts():
    """Malformed or disagreeing carriers must stay unknown, never truthy."""
    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)

    for bad in ("false", 0, 1, [], None):
        case_summary = dict(summary)
        case_summary["dynamics"] = dict(summary["dynamics"])
        case_summary["dynamics"]["comet_mode"] = bad
        result = make_result(pts, segments=seg.copy(), summary=case_summary)
        result.segments.attrs.pop("mtrack_dynamics", None)
        block = qcmod.assess(result, append_flags=False)
        assert block["comet_mode"] is None, (bad, block["comet_mode"])
        assert "marker_mode_unrecorded" in [f["code"] for f in block["flags"]], bad

    # Even valid carriers cannot be resolved if they disagree. This mirrors the
    # viewer's fail-closed marker-mode contract without making QC raise and lose
    # its other warnings through cli._guarded.
    result = make_result(pts, segments=seg.copy(), summary=summary)
    result.params["dynamics"] = {"comet_mode": False}
    result.segments.attrs.pop("mtrack_dynamics", None)
    block = qcmod.assess(result, append_flags=False)
    assert block["comet_mode"] is None
    assert "marker_mode_unrecorded" in [f["code"] for f in block["flags"]]


def test_recorded_segment_count_stays_fail_closed_when_malformed():
    """An explicit invalid segment count is unknown, never a measured zero."""
    points = make_points(2, 6)
    invalid = (True, 2.5, -1, 2**53, None)
    for value in invalid:
        result = make_result(
            points,
            summary={
                "min_track_length_frames": 5,
                "dynamics": {"n_segments": value},
            },
        )
        block = qcmod.assess(result, append_flags=False)
        assert block["comet_mode"] is None, value

    known_positive = make_result(
        points,
        summary={
            "min_track_length_frames": 5,
            "dynamics": {"n_segments": 2},
        },
    )
    assert qcmod.assess(known_positive, append_flags=False)["comet_mode"] is None

    known_zero = make_result(
        points,
        summary={
            "min_track_length_frames": 5,
            "dynamics": {"n_segments": 0},
        },
    )
    assert qcmod.assess(known_zero, append_flags=False)["comet_mode"] is False

    missing = make_result(points)
    assert qcmod.assess(missing, append_flags=False)["comet_mode"] is False


def test_unordered_catastrophe_estimates_are_reported_not_hidden():
    """``lower`` above ``upper`` must reach the reader as a flag.

    The two estimates count different populations, so the pair is not ordered by
    construction. Reordering or clamping them would hide a real signal — a
    backward-gap count above the termination count is evidence that gap closing
    joined separate growth episodes — and emitting the pair unmarked invites a
    reader to quote a negative-width bracket.
    """
    qc = qcmod.assess(_inverted_bracket_result())
    codes = [f["code"] for f in qc["flags"]]
    assert "catastrophe_bracket_inverted" in codes, codes
    flag = next(f for f in qc["flags"] if f["code"] == "catastrophe_bracket_inverted")
    assert flag["level"] == "warn"
    assert "3 backward gaps" in flag["message"]
    assert "1 unexplained disappearances" in flag["message"]
    assert "not a range" in flag["message"]
    # The trust block records the flag only as a caveat on the event rates.
    event_reasons = qc["trust"]["event_rates"]["caveats"] + qc["trust"]["event_rates"]["blocking"]
    assert "catastrophe_bracket_inverted" in [r["code"] for r in event_reasons]
    growth_reasons = qc["trust"]["growth_rate"]["caveats"] + qc["trust"]["growth_rate"]["blocking"]
    assert "catastrophe_bracket_inverted" not in [r["code"] for r in growth_reasons]
    note(
        "an inverted comet bracket raises catastrophe_bracket_inverted (warn) "
        "naming both counts, and the verdict lists it"
    )

    # An ordered pair must stay quiet, or the flag says nothing.
    ordered = make_points(30, 12, step_px=3.0)
    seg = dyn.segment_tracks(ordered, CAL, comet_mode=True)
    quiet = make_result(
        ordered,
        segments=seg,
        summary=dyn.compute_summary(
            ordered, None, seg, CAL, comet_mode=True, n_frames=40
        ),
    )
    assert "catastrophe_bracket_inverted" not in [
        f["code"] for f in qcmod.assess(quiet)["flags"]
    ]

    # Preserve a null ordering determination when the backward-gap counter is absent.
    unknown_summary = dict(quiet.summary)
    unknown_dynamics = dict(unknown_summary["dynamics"])
    unknown_catastrophe = dict(unknown_dynamics["catastrophe"])
    unknown_catastrophe["n_events_lower"] = None
    unknown_catastrophe["bracket_inverted"] = None
    unknown_dynamics["catastrophe"] = unknown_catastrophe
    unknown_summary["dynamics"] = unknown_dynamics
    quiet.summary = unknown_summary
    declined = qcmod.assess(quiet)
    assert declined["catastrophe_bracket_inverted"] is None


def _unresolved_all_pause_result() -> Result:
    """One-frame half-period motion that the three-point phase rule cannot fit."""
    slow = Calibration(pixel_size_um=0.1, frame_interval_s=10.0, source="user")
    x_um = np.array([0.0, 1.0, 0.0, 1.0, 0.0])
    points = pd.DataFrame(
        {
            "track_id": np.zeros(x_um.size, dtype=np.int64),
            "frame": np.arange(x_um.size, dtype=np.int64),
            "y_px": np.zeros(x_um.size),
            "x_px": x_um / slow.pixel_size_um,
            "det_id": np.arange(x_um.size, dtype=np.int64),
            "gap": np.zeros(x_um.size, dtype=bool),
        }
    )
    segments = dyn.segment_tracks(points, slow)
    summary = dyn.compute_summary(
        points,
        None,
        segments,
        slow,
        comet_mode=False,
        n_frames=len(points),
    )
    return make_result(
        points,
        calib=slow,
        segments=segments,
        summary=summary,
        n_frames=len(points),
    )


def test_unresolved_all_pause_result_warns_and_cannot_receive_pass_verdict():
    result = _unresolved_all_pause_result()
    assert result.summary["percent_time"] is None
    assert result.summary["dynamicity_um_min"] is None

    qc = qcmod.assess(result, min_analysed_tracks=1)
    flag = next(
        f for f in qc["flags"] if f["code"] == "dynamics_below_phase_resolution"
    )
    assert flag["level"] == "warn"
    for needle in ("percent time", "dynamicity", "unknown", "not zero", "1 µm"):
        assert needle in flag["message"], (needle, flag["message"])
    for needle in ("Percent time and dynamicity were withheld", "unresolved motion"):
        assert needle in qc["verdict"], (needle, qc["verdict"])
    assert "safe to report" not in qc["verdict"]

    # An actually stationary/noise-bounded trace retains the explicitly
    # operational zero and must not inherit the unresolved-motion warning.
    stationary = result.points.copy()
    stationary["x_px"] = [0.0, 1.0, 0.0, 1.0, 0.0]  # 0.1 µm, below the 0.5 µm floor
    segments = dyn.segment_tracks(stationary, result.calib)
    summary = dyn.compute_summary(
        stationary,
        None,
        segments,
        result.calib,
        comet_mode=False,
        n_frames=len(stationary),
    )
    assert summary["dynamicity_um_min"] == 0.0
    assert math.isclose(summary["percent_time"]["pause"], 100.0)
    quiet = qcmod.assess(
        make_result(
            stationary,
            calib=result.calib,
            segments=segments,
            summary=summary,
            n_frames=len(stationary),
        ),
        min_analysed_tracks=1,
    )
    assert "dynamics_below_phase_resolution" not in {
        f["code"] for f in quiet["flags"]
    }


def test_catastrophe_estimate_near_phase_sampling_ceiling_warns_with_operands():
    result = _inverted_bracket_result()
    # This test exercises QC's recorded-summary boundary. Dynamics owns the
    # comparison itself; move the internally consistent upper value above one
    # tenth of the recorded ceiling without exceeding it. In comet mode the
    # ceiling follows the track minimum: four detections, three intervals,
    # 10/min at 2 s (the phase minimum alone would give 15/min).
    result.summary["catastrophe_freq_per_min"]["upper"] = 1.6
    catastrophe = result.summary["dynamics"]["catastrophe"]
    catastrophe["freq_per_min"]["upper"] = 1.6
    catastrophe["near_observable_ceiling"] = True
    catastrophe["exceeds_observable_ceiling"] = False

    qc = qcmod.assess(result, min_analysed_tracks=1)
    flag = next(
        f
        for f in qc["flags"]
        if f["code"] == "catastrophe_near_sampling_ceiling"
    )
    assert flag["level"] == "warn"
    assert "1.6 per min" in flag["message"]
    assert "10 per min" in flag["message"]
    # Comet mode quotes the track minimum, not the two-interval phase minimum.
    assert "Tracks under 3 intervals" in flag["message"], flag["message"]
    assert "per phase" not in flag["message"]
    # The flag states the expected loss, 1 - exp(-upper/ceiling)
    # (15% at 1.6 against 10 per minute), instead of calling the estimate
    # dominated by sampling. Computed from the recorded ceiling, so the check
    # follows whatever ceiling dynamics records.
    ceiling = qc["catastrophe_sampling_ceiling_per_min"]
    loss = 1.0 - math.exp(-1.6 / ceiling)
    assert f"about {loss * 100:.0f}% of exponential lifetimes are shorter" in flag["message"], flag["message"]
    assert f"({60.0 / ceiling:.3g} s) are not counted" in flag["message"], (
        flag["message"]
    )
    assert "dominated" not in flag["message"]
    # Linking withholds the event rates in this fixture, so the verdict must
    # not quote the estimate it withheld.
    assert qc["trust"]["event_rates"]["status"] == "withheld"
    assert "1.6 per-minute" not in qc["verdict"]
    assert "safe to report" not in qc["verdict"]


def test_computed_catastrophe_estimate_reaches_ceiling_qc_without_injection():
    """Exercise dynamics -> summary -> QC with measured points, not a dict stub."""
    points = make_points(4, 5, step_px=2.0)
    segments = dyn.segment_tracks(points, CAL, comet_mode=True)
    summary = dyn.compute_summary(
        points,
        None,
        segments,
        CAL,
        comet_mode=True,
        n_frames=10,
    )
    catastrophe = summary["dynamics"]["catastrophe"]
    assert catastrophe["near_observable_ceiling"] is True
    result = make_result(
        points,
        segments=segments,
        summary=summary,
        n_frames=10,
        min_track_length_frames=1,
    )
    assessed = qcmod.assess(result, min_analysed_tracks=1)
    flag = next(
        f
        for f in assessed["flags"]
        if f["code"] == "catastrophe_near_sampling_ceiling"
    )
    # Four 5-point tracks, each at risk from its 4th detection: one survived
    # interval and the ending one, h = 4/8, so 30 ln 2 = 20.8 per min (the old
    # events-over-growth-time figure was 7.5).
    assert "20.8 per min" in flag["message"], flag["message"]
    # Comet ceiling from the four-detection track minimum, not the phase one.
    assert "10 per min" in flag["message"], flag["message"]
    assert summary["dynamics"]["f_cat_max_observable_basis"] == (
        "comet_track_minimum"
    )


def test_sampling_collapse_warns_even_when_the_rate_numerator_is_empty():
    dt_s = 15.0
    times = np.arange(0.0, 401.0, dt_s)
    cycle = np.floor(times / 40.0)
    within = times % 40.0
    x_um = cycle * -5.0 + np.where(
        within <= 20.0,
        15.0 * within / 60.0,
        5.0 - 30.0 * (within - 20.0) / 60.0,
    )
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=dt_s, source="user")
    n = len(times)
    points = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": np.zeros(n),
            "x_px": x_um / calib.pixel_size_um,
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    segments = dyn.segment_tracks(
        points,
        calib,
        orient="none",
    )
    summary = dyn.compute_summary(
        points,
        None,
        segments,
        calib,
        comet_mode=False,
        n_frames=n,
    )
    assert summary["catastrophe_freq_per_min"]["point"] is None
    evidence = summary["dynamics"]["phase_sampling_resolution"]
    assert evidence["sampling_collapse_suspected"] is True, evidence

    assessed = qcmod.assess(
        make_result(
            points,
            calib=calib,
            segments=segments,
            summary=summary,
            n_frames=n,
            min_track_length_frames=1,
        ),
        min_analysed_tracks=1,
    )
    flag = next(
        f
        for f in assessed["flags"]
        if f["code"] == "catastrophe_near_sampling_ceiling"
    )
    assert "raw reversals" in flag["message"] and "survived" in flag["message"]
    assert "is not evidence of rarity" in flag["message"]
    assert flag["message"].startswith("Direction changes were lost")
    assert "track-derived" in flag["message"] and "noise floor" in flag["message"]
    assert "aliasing, localisation error and mislinking" in flag["message"]


def test_comet_sampling_collapse_names_the_phase_minimum_for_retention():
    """In comet mode the collapse message cites each minimum for its own effect.

    Which reversals segmentation retains depends on the phase minimum; the
    comet ceiling comes from the track minimum. The message cited only the
    track minimum, for an effect it does not control.
    """
    dt_s = 15.0
    times = np.arange(0.0, 401.0, dt_s)
    cycle = np.floor(times / 40.0)
    within = times % 40.0
    x_um = cycle * -5.0 + np.where(
        within <= 20.0,
        15.0 * within / 60.0,
        5.0 - 30.0 * (within - 20.0) / 60.0,
    )
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=dt_s, source="user")
    n = len(times)
    points = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": np.zeros(n),
            "x_px": x_um / calib.pixel_size_um,
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    segments = dyn.segment_tracks(points, calib, comet_mode=True)
    summary = dyn.compute_summary(
        points, None, segments, calib, comet_mode=True, n_frames=n,
        min_track_length_frames=5,
    )
    dynamics = summary["dynamics"]
    assert dynamics["phase_sampling_resolution"]["sampling_collapse_suspected"] is True
    assert dynamics["f_cat_max_observable_basis"] == "comet_track_minimum"
    assessed = qcmod.assess(
        make_result(
            points, calib=calib, segments=segments, summary=summary,
            n_frames=n, min_track_length_frames=5,
        ),
        min_analysed_tracks=1,
    )
    message = next(
        f["message"]
        for f in assessed["flags"]
        if f["code"] == "catastrophe_near_sampling_ceiling"
    )
    phase = dynamics["min_phase_intervals"]
    track = dynamics["min_track_intervals"]
    assert f"Comet tracks need {track} intervals (phases {phase})," in message
    assert "raw reversals" in message and "survived" in message


def _comet(tid, n=20, step=5.0, theta=None, noise=0.9, start=None, f0=0, rng=None):
    rng = rng or np.random.default_rng(0)
    theta = rng.uniform(0, 2 * math.pi) if theta is None else theta
    start = (200.0 + 1000.0 * tid, 200.0) if start is None else start
    d = np.arange(n) * step
    return pd.DataFrame(
        {
            "track_id": tid,
            "frame": np.arange(f0, f0 + n),
            "y_px": start[0] + d * math.sin(theta) + rng.normal(0, noise, n),
            "x_px": start[1] + d * math.cos(theta) + rng.normal(0, noise, n),
            "det_id": np.arange(n),
            "gap": False,
        }
    )


def _inverted_bracket_result() -> Result:
    """A comet result whose ``lower`` catastrophe estimate exceeds its ``upper``.

    One track stops growing in the interior, which is the only event ``upper``
    counts. Another survives to the last frame — so it is censored and adds
    nothing to ``upper`` — while disappearing three times and resuming behind
    where it vanished, which is three events for ``lower``. The two estimates
    count different populations, so the pair comes out unordered.
    """
    px = CAL.pixel_size_um
    rows = [(0, f, 100.0, 20.0 + 5.0 * f) for f in range(9)]
    x, f = 160.0, 0
    for burst in range(4):
        for _ in range(6):
            rows.append((1, f, 30.0, x))
            x += 5.0
            f += 1
        if burst < 3:
            f += 2
            x -= 4.0 / px  # reappears 4 µm behind: a backward gap
    pts = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px"])
    pts["det_id"] = np.arange(len(pts), dtype=np.int64)
    pts["gap"] = np.zeros(len(pts), dtype=bool)
    n_frames = int(pts["frame"].max()) + 1
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(
        pts, None, seg, CAL, comet_mode=True, n_frames=n_frames, shape_yx=(256, 256)
    )
    return make_result(
        pts, segments=seg, summary=summary, n_frames=n_frames, min_track_length_frames=5
    )


def _merged(tid, n=10, rng=None):
    """Two unrelated comets stitched into one track."""
    rng = rng or np.random.default_rng(0)
    base = (200.0 + 1000.0 * tid, 200.0)
    a = _comet(tid, n, start=base, f0=0, rng=rng)
    b = _comet(
        tid, n,
        start=(base[0] + rng.uniform(-40, 40), base[1] + rng.uniform(-40, 40)),
        f0=n, rng=rng,
    )
    return pd.concat([a, b], ignore_index=True)


def test_over_merging_detector():
    """Over-merging is the linking failure that moves the headline number.

    Unlike fragmentation it makes the output look better — fewer, longer,
    cleaner tracks — so it has to be caught from track geometry.
    """
    rng = np.random.default_rng(0)
    clean = pd.concat([_comet(i, rng=rng) for i in range(200)], ignore_index=True)
    merged = pd.concat([_merged(i, rng=rng) for i in range(200)], ignore_index=True)
    slow = pd.concat(
        [_comet(i, n=20, step=0.4, noise=0.9, rng=rng) for i in range(200)],
        ignore_index=True,
    )

    rates = {}
    for label, pts in (("clean", clean), ("merged", merged), ("slow/jittery", slow)):
        g = qcmod.track_geometry(pts)
        rates[label] = (
            float(g["suspect_merge"].mean()),
            float((g["max_turn_deg"] > 90).mean()),
            float(g["straightness"].median()),
        )
        note(
            f"{label:13}: suspect_merge {rates[label][0]*100:5.1f}%  turn>90 "
            f"{rates[label][1]*100:5.1f}%  median confinement ratio {rates[label][2]:.3f}"
        )
    # sensitivity and specificity of the conjunction
    assert rates["merged"][0] > 0.85, rates
    assert rates["clean"][0] < 0.05, rates
    assert rates["slow/jittery"][0] < 0.15, rates
    # the turn criterion ALONE is unusable: it fires on every slow track
    assert rates["slow/jittery"][1] > 0.9, rates
    note(
        "the >90 degree turn criterion alone fires on "
        f"{rates['slow/jittery'][1]*100:.0f}% of slow tracks containing no merge, which "
        "is why it is reported but never used as a trigger on its own"
    )

    assert "linking_too_permissive" in [
        f["code"] for f in qcmod.assess(make_result(merged, linking_distance_px=6.0))["flags"]
    ]
    clean_flags = [
        f["code"] for f in qcmod.assess(make_result(clean, linking_distance_px=6.0))["flags"]
    ]
    assert "linking_too_permissive" not in clean_flags, clean_flags
    note("merged population raises linking_too_permissive from geometry alone; clean does not")


def test_gap_fills_cannot_hide_a_suspect_merge_jump():
    # The real detections move steadily, jump 10 px across a four-frame gap,
    # then reverse. Linear gap fills divide that one linker decision into five
    # innocuous 2 px display steps unless geometry explicitly ignores them.
    real = pd.DataFrame(
        {
            "track_id": 0,
            "frame": [0, 1, 2, 3, 4, 9, 10, 11, 12],
            "y_px": 0.0,
            "x_px": [0.0, 1.0, 2.0, 3.0, 4.0, 14.0, 13.0, 12.0, 11.0],
            "det_id": np.arange(9),
            "gap": False,
        }
    )
    filled = pd.DataFrame(
        {
            "track_id": 0,
            "frame": np.arange(13),
            "y_px": 0.0,
            "x_px": [
                0.0, 1.0, 2.0, 3.0, 4.0, 6.0, 8.0, 10.0, 12.0,
                14.0, 13.0, 12.0, 11.0,
            ],
            "det_id": [0, 1, 2, 3, 4, -1, -1, -1, -1, 5, 6, 7, 8],
            "gap": [False] * 5 + [True] * 4 + [False] * 4,
        }
    )
    real_geom = qcmod.track_geometry(real).iloc[0]
    filled_geom = qcmod.track_geometry(filled).iloc[0]
    assert bool(real_geom["suspect_merge"]) is True
    assert bool(filled_geom["suspect_merge"]) is True
    assert filled_geom["n_steps"] == real_geom["n_steps"] == 8
    assert filled_geom["max_step_px"] == real_geom["max_step_px"] == 10.0


def test_linking_flag_keeps_independent_evidence_without_duplicate_codes():
    """One stable flag code must not make independent failure evidence vanish."""
    rng = np.random.default_rng(0)
    merged = pd.concat([_merged(i, rng=rng) for i in range(200)], ignore_index=True)
    result = make_result(merged, linking_distance_px=51.0)
    result.detections = pd.DataFrame(
        {
            "frame": np.array([0, 0, 0, 1, 1], dtype=np.int64),
            "det_id": np.arange(5, dtype=np.int64),
            "y_px": np.zeros(5),
            "x_px": np.array([0.0, 3.0, 10.0, 0.0, 4.0]),
            "intensity": np.full(5, 1000.0),
            "snr": np.full(5, 8.0),
            "sigma_px": np.full(5, 1.5),
            "angle_rad": np.full(5, np.nan),
            "elongation": np.full(5, np.nan),
        }
    )

    block = qcmod.assess(result, append_flags=False)
    findings = [
        flag for flag in block["flags"]
        if flag["code"] == "linking_too_permissive"
    ]
    assert len(findings) == 1, findings
    message = findings[0]["message"]
    crowded = block["fraction_detections_with_same_frame_neighbour_inside_gate"]
    assert explanation(message).startswith(f"{crowded * 100:.0f}% of detections"), message
    for evidence in (
        "Also:",
        f"distance {block['linking_gate_vs_expected_step']:.1f}x a 20 µm/min step",
        f"distance {block['linking_gate_vs_p95_step']:.1f}x the 95th-percentile step",
        f"{block['fraction_tracks_suspect_merge'] * 100:.0f}% of tracks look merged",
    ):
        assert evidence in message, message


def test_population_accounting_is_consistent():
    """The short-track flag and the verdict must never quote different
    populations. A reader who sees '27% of 33 tracks are short' next to '33 of 33
    passed' rightly stops trusting the whole block."""
    # a linker that did NOT apply the filter, so short tracks survive into points
    pts = make_points(42, [3] * 14 + [12] * 28)  # 33% short, over the 25% bar
    r = make_result(pts, min_track_length_frames=5)
    qc = qcmod.assess(r)
    assert qc["n_tracks"] == 42
    assert qc["n_tracks_below_filter"] == 14
    assert qc["n_tracks_analysed"] == 28
    assert abs(qc["fraction_tracks_below_filter"] - 14 / 42) < 1e-12
    # derivable: below + analysed == total, in the flag text and the verdict alike
    assert qc["n_tracks_below_filter"] + qc["n_tracks_analysed"] == qc["n_tracks"]
    msg = [f["message"] for f in qc["flags"] if f["code"] == "many_short_tracks"]
    assert msg and "14 of 42" in msg[0] and "28 meet" in msg[0], msg
    assert "28 of 42 tracks meet" in qc["verdict"], qc["verdict"]
    note(f"flag says: {msg[0][:78]}...")
    note(f"verdict says: {qc['verdict'][:78]}...")
    note("14 + 28 = 42 in both strings; neither can contradict the other")


def test_drift_not_estimable_vs_uncorrected():
    """A drift figure that failed its checks must not be quoted, and must not be
    used to recommend a correction that would shift every frame."""
    pts = make_points(40, 12)
    # attempted and physically implausible -> rejected, null, flagged
    bad = qcmod.assess(make_result(pts, drift=[9.5, 0.3], drift_applied=False))
    assert bad["drift_estimable"] is False
    assert bad["drift_px_per_frame"] is None, "a rejected estimate must not be quoted"
    assert bad["drift_reject_reason"]
    codes = [f["code"] for f in bad["flags"]]
    assert "drift_not_estimable" in codes
    assert "drift_uncorrected" not in codes, "must not recommend correcting a bad estimate"
    note(f"9.5 px/frame estimate rejected: drift_px_per_frame={bad['drift_px_per_frame']}, reason '{bad['drift_reject_reason'][:60]}...'")

    # attempted, plausible, uncorrected -> quoted and flagged the other way
    good = qcmod.assess(make_result(pts, drift=[0.5, -0.4], drift_applied=False))
    assert good["drift_estimable"] is True
    assert good["drift_px_per_frame"] == [0.5, -0.4]
    gcodes = [f["code"] for f in good["flags"]]
    assert "drift_uncorrected" in gcodes and "drift_not_estimable" not in gcodes
    note("0.64 px/frame estimate accepted and quoted, raising drift_uncorrected instead")

    # never attempted -> not flagged; absence of an estimate is not a failure
    none = qcmod.assess(make_result(pts, drift=None))
    assert "drift_not_estimable" not in [f["code"] for f in none["flags"]]
    note("drift never estimated -> no flag (not the same as attempted and rejected)")


def test_implausible_speed_is_gated_on_assay():
    """14 µm/min is normal for EB3 in cells and 5-9x too fast for pure tubulin.
    One band cannot cover both."""
    pts = make_points(40, 12, step_px=3.0)  # 9.63 µm/min
    for assay, expect in (("in_cell_comet", False), ("in_vitro_tubulin", True)):
        qc = qcmod.assess(make_result(pts), assay=assay)
        fired = "implausible_speed" in [f["code"] for f in qc["flags"]]
        assert fired is expect, (assay, fired, qc["median_speed_um_min"])
        note(
            f"{qc['median_speed_um_min']:.1f} µm/min vs {qc['assay_label']} band "
            f"{qc['plausible_growth_um_min']}: flag={'raised' if fired else 'clean'}"
        )
    fast = make_points(40, 12, step_px=21.0)  # ~67 µm/min, outside the assay band
    qc = qcmod.assess(make_result(fast, linking_distance_px=40.0), assay="in_cell_comet")
    assert "implausible_speed" in [f["code"] for f in qc["flags"]]
    msg = [f["message"] for f in qc["flags"] if f["code"] == "implausible_speed"][0]
    assert "Unusual biology remains possible" in msg
    note(f"{qc['median_speed_um_min']:.0f} µm/min in cells -> flagged for source inspection without excluding the tracks")
    # frequencies have no verified reference range for these assays
    assert qcmod.assess(make_result(pts), assay="in_cell_comet")["frequency_reference_available"] is False
    assert qcmod.assess(make_result(pts), assay="s_pombe")["frequency_reference_available"] is True
    note("f_cat/f_res reference ranges: unavailable for in-cell comets, available for S. pombe")


def test_path_length_inflation_and_noise_flag():
    """Path-length inflation estimates localisation noise relative to
    displacement without needing ground truth."""
    rng = np.random.default_rng(3)
    clean = pd.concat(
        [_comet(i, n=25, step=6.0, noise=0.05, rng=rng) for i in range(40)],
        ignore_index=True,
    )
    noisy = pd.concat(
        [_comet(i, n=25, step=0.6, noise=1.2, rng=rng) for i in range(40)],
        ignore_index=True,
    )
    qc_clean = qcmod.assess(make_result(clean, linking_distance_px=9.0))
    qc_noisy = qcmod.assess(make_result(noisy, linking_distance_px=9.0))
    note(
        f"path_length_inflation: clean {qc_clean['path_length_inflation']:.3f}, "
        f"noise-dominated {qc_noisy['path_length_inflation']:.3f} "
        f"(1.0 = noiseless; the contract cites ~1.9 as heavily noise-dominated)"
    )
    assert qc_clean["path_length_inflation"] < 1.05
    assert qc_noisy["path_length_inflation"] > 1.5
    assert "noise_dominated_tracking" not in [f["code"] for f in qc_clean["flags"]]
    assert "noise_dominated_tracking" in [f["code"] for f in qc_noisy["flags"]]
    assert qc_clean["confinement_ratio_median"] > 0.95
    note(
        f"confinement_ratio_median: clean {qc_clean['confinement_ratio_median']:.3f}, "
        f"noisy {qc_noisy['confinement_ratio_median']:.3f}"
    )


def test_path_inflation_flag_does_not_diagnose_noise_from_geometry_alone():
    flags = qcmod._build_flags(
        {
            "n_detections": 20,
            "n_tracks": 2,
            "n_tracks_analysed": 2,
            "path_length_inflation": 2.0,
            "n_tracks_high_path_inflation": 0,
            "n_tracks_path_speed_unreliable": 0,
        },
        calib=CAL,
        short_track_fraction=0.25,
        linking_permissive_factor=2.0,
        min_mean_snr=3.0,
        max_drift_px_per_frame=0.5,
        min_analysed_tracks=1,
    )
    flag = next(f for f in flags if f.code == "noise_dominated_tracking")
    message = flag.message.lower()
    assert "does not say which" in message
    assert "curved or backtracking" in message
    assert "mislinking" in message
    assert "underlying data is noise-dominated" not in message


def test_unreliable_path_rates_are_null_without_dropping_geometry():
    """An individually noise-dominated path must not report path kinematics.

    The directed controls keep the population median inflation below the
    existing 1.35 threshold.  That reproduces the real blind spot: a minority of
    stationary jitterers is hidden by a clean population median.
    """
    jitter_y = np.array([0.0, 2.5, -2.5, 2.5, -2.5, 2.5, -2.5, 0.0])
    jitter = pd.DataFrame(
        {
            "track_id": np.zeros(jitter_y.size, dtype=np.int64),
            "frame": np.arange(jitter_y.size, dtype=np.int64),
            "y_px": 200.0 + jitter_y,
            "x_px": np.full(jitter_y.size, 200.0),
            "det_id": np.arange(jitter_y.size, dtype=np.int64),
            "gap": np.zeros(jitter_y.size, dtype=bool),
        }
    )
    moving = make_points(4, jitter_y.size, step_px=3.0)
    moving["track_id"] += 1
    # A directed track can exceed the inflation threshold while still retaining
    # most of its path as net motion. It is the control for the straightness
    # guard: x advances 12.6 px over a 17.4 px path (straightness 0.724), so its
    # speed must remain numeric.
    directed_x = np.array([0.0, 3.0, 6.0, 4.8, 7.8, 10.8, 9.6, 12.6])
    directed = pd.DataFrame(
        {
            "track_id": np.full(directed_x.size, 5, dtype=np.int64),
            "frame": np.arange(directed_x.size, dtype=np.int64),
            "y_px": np.full(directed_x.size, 300.0),
            "x_px": 300.0 + directed_x,
            "det_id": np.arange(directed_x.size, dtype=np.int64),
            "gap": np.zeros(directed_x.size, dtype=bool),
        }
    )
    points = pd.concat([jitter, moving, directed], ignore_index=True)
    result = make_result(points, n_tracks_before_filter=6)

    # Populate the rest of the per-track geometry/kinematics schema. make_result
    # intentionally carries only the columns most QC tests need, but this
    # regression has to distinguish raw geometry that survives from the two
    # path-derived rates that are withheld together.
    geometry: dict[int, dict[str, float]] = {}
    for track_id, group in points.sort_values("frame").groupby("track_id"):
        y = group["y_px"].to_numpy(dtype=float)
        x = group["x_px"].to_numpy(dtype=float)
        frames = group["frame"].to_numpy(dtype=float)
        steps_um = np.hypot(np.diff(y), np.diff(x)) * CAL.pixel_size_um
        path_length_um = float(steps_um.sum())
        displacement_um = float(
            math.hypot(y[-1] - y[0], x[-1] - x[0]) * CAL.pixel_size_um
        )
        step_dt_s = np.diff(frames) * CAL.frame_interval_s
        step_speeds = steps_um / step_dt_s * 60.0
        geometry[int(track_id)] = {
            "displacement_um": displacement_um,
            "path_length_um": path_length_um,
            "straightness": displacement_um / path_length_um,
            "speed_sd_um_min": float(np.std(step_speeds, ddof=1)),
        }
    for column in (
        "displacement_um",
        "path_length_um",
        "straightness",
        "speed_sd_um_min",
    ):
        result.track_stats[column] = result.track_stats["track_id"].map(
            {track_id: values[column] for track_id, values in geometry.items()}
        )

    pristine = deepcopy(result)
    before = result.track_stats.set_index("track_id").copy(deep=True)
    result.summary.update(
        {
            "median_path_speed_um_min": float(before["mean_speed_um_min"].median()),
            "median_speed_um_min": float(before["mean_speed_um_min"].median()),
        }
    )
    summary_before = dict(result.summary)
    assert before.loc[0, "mean_speed_um_min"] > 10.0, before.loc[0]
    assert before.loc[0, "speed_sd_um_min"] > 1.0, before.loc[0]
    qc = qcmod.assess(result)
    after = result.track_stats.set_index("track_id")

    assert qc["path_length_inflation"] < 1.35, qc["path_length_inflation"]
    assert qc["n_tracks_high_path_inflation"] == 2, (
        f"expected 2 high-inflation tracks, got "
        f"{qc['n_tracks_high_path_inflation']}"
    )
    assert qc["n_tracks_path_speed_unreliable"] == 1, (
        f"expected 1 unreliable path speed, got "
        f"{qc['n_tracks_path_speed_unreliable']}"
    )
    assert qc["path_speed_unreliable_track_ids"] == [0]
    # QC keeps raw measurements in the Result. The reportable copy is where
    # unreliable path-derived fields are withheld.
    assert after.loc[0, "mean_speed_um_min"] == before.loc[0, "mean_speed_um_min"]
    assert after.loc[0, "speed_sd_um_min"] == before.loc[0, "speed_sd_um_min"]
    assert np.allclose(
        after.loc[1:, ["mean_speed_um_min", "speed_sd_um_min"]].to_numpy(),
        before.loc[1:, ["mean_speed_um_min", "speed_sd_um_min"]].to_numpy(),
    )
    for column in ("displacement_um", "path_length_um", "straightness"):
        assert np.allclose(after[column].to_numpy(), before[column].to_numpy())
    assert result.points["track_id"].nunique() == 6
    assert len(result.points[result.points["track_id"] == 0]) == jitter_y.size
    assert result.summary == summary_before
    report = qc["path_speed_report"]
    assert report == {
        "raw_median_um_min": float(before["mean_speed_um_min"].median()),
        "reportable_median_um_min": float(
            np.median(before.loc[1:, "mean_speed_um_min"])
        ),
        "n_tracks_considered": 6,
        "n_tracks_eligible": 5,
        "n_tracks_excluded": 1,
        "n_tracks_unavailable": 0,
        "population_scope": "all_tracks",
        "exclusion_reason": "path_speed_unreliable",
    }
    reportable = qcmod.reportable_track_stats(result, qc)
    reportable_by_id = reportable.set_index("track_id")
    assert math.isnan(reportable_by_id.loc[0, "mean_speed_um_min"])
    assert math.isnan(reportable_by_id.loc[0, "speed_sd_um_min"])
    assert reportable_by_id.loc[1, "mean_speed_um_min"] == before.loc[
        1, "mean_speed_um_min"
    ]
    reportable_summary = qcmod.reportable_summary(result, qc)
    assert reportable_summary["median_path_speed_um_min"] == report[
        "reportable_median_um_min"
    ]
    assert reportable_summary["median_speed_um_min"] == report[
        "reportable_median_um_min"
    ]
    assert result.summary == summary_before

    # Reassessing strict, relaxed and strict must preserve raw speeds. Each assessment
    # applies its own mask.
    strict_a = qcmod.assess(
        pristine, min_reliable_path_speed_straightness=0.5, append_flags=False
    )
    relaxed = qcmod.assess(
        pristine, min_reliable_path_speed_straightness=0.0, append_flags=False
    )
    strict_b = qcmod.assess(
        pristine, min_reliable_path_speed_straightness=0.5, append_flags=False
    )
    relaxed_pristine = qcmod.assess(
        deepcopy(result), min_reliable_path_speed_straightness=0.0, append_flags=False
    )
    assert strict_a == strict_b
    assert relaxed == relaxed_pristine
    assert relaxed["path_speed_report"]["n_tracks_excluded"] == 0
    flags = [f for f in qc["flags"] if f["code"] == "noise_dominated_tracking"]
    assert len(flags) == 1, qc["flags"]
    assert "1 of 6 tracks is excluded: it has a path over" in flags[0]["message"]
    assert "Per-track speeds remain" in flags[0]["message"]
    assert "are null" not in flags[0]["message"]
    note(
        f"stationary jitter mean {before.loc[0, 'mean_speed_um_min']:.2f} and "
        f"SD {before.loc[0, 'speed_sd_um_min']:.2f} µm/min -> both withheld in "
        "the derived view; "
        f"all {len(before) - 1} directed controls and raw geometry unchanged"
    )


def test_many_interpolated_points_flag_above_one_quarter():
    """Gap burden is reported without changing gap closing itself."""
    points = make_points(2, 10)
    high_gap_rows = (
        ((points["track_id"] == 0) & points["frame"].isin([2, 3, 4]))
        | ((points["track_id"] == 1) & points["frame"].isin([5, 6, 7]))
    )
    points.loc[high_gap_rows, "gap"] = True
    points.loc[high_gap_rows, "det_id"] = -1
    qc = qcmod.assess(make_result(points, n_tracks_before_filter=2))

    assert qc["n_gap_points"] == 6
    assert qc["n_track_points"] == 20
    assert qc["fraction_gap_points"] == 0.3
    flags = [f for f in qc["flags"] if f["code"] == "many_interpolated_points"]
    assert len(flags) == 1, qc["flags"]
    assert "6 of 20 plotted positions (30.0%)" in flags[0]["message"]
    assert "25%" in flags[0]["message"]

    boundary = points.copy()
    boundary.loc[:, "gap"] = False
    boundary.loc[:, "det_id"] = np.arange(len(boundary))
    boundary.loc[:4, "gap"] = True
    boundary.loc[:4, "det_id"] = -1
    qc_boundary = qcmod.assess(make_result(boundary, n_tracks_before_filter=2))
    assert qc_boundary["fraction_gap_points"] == 0.25
    assert "many_interpolated_points" not in [
        f["code"] for f in qc_boundary["flags"]
    ]
    note(
        "interpolated-position burden: 6/20 (30%) warns; "
        "5/20 (the 25% boundary) does not"
    )


def test_reportable_views_preserve_legacy_results_and_curation_scope():
    """Derived views mask or scope copies while raw tables remain auditable."""
    points = make_points(3, 10)
    result = make_result(points, n_tracks_before_filter=3)
    result.track_stats["status"] = ["unreviewed", "rejected", "verified"]
    result.params["curation"] = {"qc_scope": "non_rejected"}
    result.segments.attrs["mtrack_dynamics"] = {"comet_mode": False}
    raw_stats = result.track_stats.copy(deep=True)
    raw_summary = deepcopy(result.summary)
    raw_attrs = deepcopy(result.segments.attrs)

    qc = qcmod.assess(result, append_flags=False)
    report = qc["path_speed_report"]
    assert report["population_scope"] == "non_rejected"
    assert report["n_tracks_considered"] == 2
    assert report["n_tracks_eligible"] == 2
    assert report["n_tracks_excluded"] == 0
    assert report["n_tracks_unavailable"] == 0
    assert qc["n_tracks_in_points"] == 2

    scoped = qcmod.reportable_track_stats(result, qc)
    assert set(scoped["track_id"]) == {0, 2}
    pd.testing.assert_frame_equal(result.track_stats, raw_stats)
    assert result.summary == raw_summary
    assert result.segments.attrs == raw_attrs

    # A legacy QC block has no report. Existing QC median and exclusion IDs are
    # the compatibility fallback; a result with no QC is copied unchanged.
    legacy = make_result(make_points(2, 10))
    legacy.qc = {
        "median_speed_um_min": 42.0,
        "path_speed_unreliable_track_ids": [0],
    }
    legacy_view = qcmod.reportable_summary(legacy)
    assert legacy_view["median_path_speed_um_min"] == 42.0
    assert legacy_view["median_speed_um_min"] == 42.0
    legacy_stats = qcmod.reportable_track_stats(legacy)
    assert math.isnan(
        legacy_stats.set_index("track_id").loc[0, "mean_speed_um_min"]
    )
    plain = make_result(make_points(2, 10))
    plain_stats = qcmod.reportable_track_stats(plain)
    pd.testing.assert_frame_equal(plain_stats, plain.track_stats)


def test_border_censoring_flag():
    pts = make_points(30, 20, step_px=2.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(
        pts, None, seg, CAL, n_frames=300, shape_yx=(512, 512), border_px=5.0
    )
    # force a border termination count so the flag has something to describe
    summary["dynamics"]["catastrophe"]["terminations"]["border"] = 7
    qc = qcmod.assess(make_result(pts, segments=seg, summary=summary))
    codes = [f["code"] for f in qc["flags"]]
    assert "border_censoring_informative" in codes
    msg = [f["message"] for f in qc["flags"] if f["code"] == "border_censoring_informative"][0]
    assert "edge-excluded rate" in msg
    assert "imaging boundary" in msg
    # The edge-excluded rate drops edge tracks' growth time as well as their
    # endings; the note must not say they keep it.
    assert "leaves out those tracks' growth time as well as their endings" in msg
    assert "keep their growth time" not in msg
    assert "catastrophe-enriched" not in msg and "DOWN" not in msg
    note(f"border_censoring_informative: {msg[:110]}...")


def test_flags_are_never_duplicated():
    """qc.assess is the sole author of flag wording.

    A finding that appears twice under two different texts costs a reader more
    trust than the finding itself is worth, and the wording is the part a
    scientist acts on.
    """
    from collections import Counter

    pts = make_points(40, 20, step_px=1.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(pts, None, seg, CAL, n_frames=300)
    r = make_result(pts, segments=seg, summary=summary)

    # simulate a pipeline that also asked dynamics for flags, with older wording
    r.flags.append(
        mtypes.Flag("info", "segments_from_comets", "Segments come from EB-comet tracks...")
    )
    qc = qcmod.assess(r)

    codes = [f.code for f in r.flags]
    qcodes = [f["code"] for f in qc["flags"]]
    assert len(codes) == len(set(codes)), Counter(codes)
    assert len(qcodes) == len(set(qcodes)), Counter(qcodes)
    # the two carriers must agree exactly, so merging them cannot duplicate
    assert sorted(codes) == sorted(qcodes), (codes, qcodes)
    merged = codes + qcodes
    assert len(set(merged)) == len(set(codes))
    # and QC's wording wins over the one that was already there
    msg = [f.message for f in r.flags if f.code == "segments_from_comets"][0]
    assert explanation(msg).startswith("Measured "), msg
    assert msg == [f["message"] for f in qc["flags"] if f["code"] == "segments_from_comets"][0]
    note(
        f"result.flags {codes} == qc['flags'] {qcodes}, no duplicates, and a "
        "pre-existing flag with the same code was replaced by QC's wording"
    )

    # assessing twice must be idempotent
    before = [(f.code, f.message) for f in r.flags]
    qcmod.assess(r)
    assert [(f.code, f.message) for f in r.flags] == before
    note("a second assess() is idempotent")

    # a flag QC does not own is preserved
    r.flags.append(mtypes.Flag("warn", "some_other_code", "from another layer"))
    qcmod.assess(r)
    assert "some_other_code" in [f.code for f in r.flags]
    note("flags with codes QC does not produce are left untouched")

    # A finding that disappears after a threshold override must be removed from
    # the mutable flag carrier as well as from the returned QC block.
    relaxed = make_result(make_points(40, 20), snr=2.1)
    strict_qc = qcmod.assess(relaxed, min_mean_snr=3.0)
    assert "low_snr" in [f["code"] for f in strict_qc["flags"]]
    assert "low_snr" in [f.code for f in relaxed.flags]
    loose_qc = qcmod.assess(relaxed, min_mean_snr=1.0)
    assert "low_snr" not in [f["code"] for f in loose_qc["flags"]]
    assert "low_snr" not in [f.code for f in relaxed.flags]
    note("relaxed reassessment removes stale QC warnings while preserving other-layer flags")


def test_drift_cumulative_bound():
    """QC rejects a drift estimate that would have carried the sample out of
    the field of view, on its own authority.

    This is the failure that produced a confident, well-written, completely
    false warning: phase correlation on a sparse comet channel returns a random
    peak per frame, and cumulative summing turns that random walk into a large
    fake drift.
    """
    pts = make_points(40, 12)
    # 9.5 px/frame over 60 frames on a 512 px field = 560 px, larger than the image
    bad = qcmod.assess(make_result(pts, drift=[0.3, 9.5], drift_applied=False, n_frames=60))
    assert bad["drift_estimable"] is False
    assert bad["drift_px_per_frame"] is None
    assert "field of view" in bad["drift_reject_reason"]
    codes = [f["code"] for f in bad["flags"]]
    assert "drift_not_estimable" in codes and "drift_uncorrected" not in codes
    note(
        f"cumulative {bad['drift_cumulative_px']:.0f} px = "
        f"{bad['drift_cumulative_fraction_of_fov']:.1f}x the field of view -> rejected: "
        f"{bad['drift_reject_reason'][:80]}..."
    )

    # a per-frame value under the 5 px bar can still be rejected on cumulative
    # grounds: 1.5 px/frame is individually plausible, 300 frames of it is not
    creep = qcmod.assess(make_result(pts, drift=[1.5, 0.0], drift_applied=False, n_frames=300))
    assert creep["drift_estimable"] is False, creep["drift_cumulative_px"]
    note(
        f"1.5 px/frame is plausible alone but {creep['drift_cumulative_px']:.0f} px over 300 "
        f"frames is {creep['drift_cumulative_fraction_of_fov']:.1f}x the field -> also rejected"
    )

    # a genuinely modest drift survives both checks and is quoted
    ok = qcmod.assess(make_result(pts, drift=[0.5, -0.4], drift_applied=False, n_frames=60))
    assert ok["drift_estimable"] is True
    assert ok["drift_px_per_frame"] == [0.5, -0.4]
    note(
        f"0.64 px/frame over 60 frames = {ok['drift_cumulative_px']:.0f} px "
        f"({ok['drift_cumulative_fraction_of_fov']*100:.0f}% of the field) -> quoted"
    )


def _contract_flag_levels() -> dict[str, str]:
    """Read each flag's code and level from the contract table. The assertion compares
    the published contract directly with the registry.
    """
    text = CONTRACT_MD.read_text(encoding="utf-8")
    start = text.index("### Flag codes")
    end = text.index("\n#", start + 1)
    rows = re.findall(
        r"^\|\s*`([a-z0-9_]+)`\s*\|\s*`([a-z]+)`\s*\|", text[start:end], flags=re.M
    )
    assert len(rows) > 10, (
        f"only {len(rows)} flag rows parsed out of CONTRACT.md; the table's "
        "shape or its heading changed and this check is now vacuous"
    )
    return dict(rows)


def test_only_contract_codes_are_used(monkeypatch):
    """The viewer keys off these strings; QC must never invent one."""
    contract_levels = _contract_flag_levels()
    allowed = set(contract_levels)

    # Record the level of every flag any fixture below raises, so the table can
    # be held to the levels actually emitted and not merely to the code names.
    # Wrapping `assess` rather than editing the nine accumulation sites keeps
    # the coverage total: a fixture added later is recorded without anyone
    # remembering to record it.
    emitted_levels: dict[str, str] = {}
    _real_assess = qcmod.assess

    def _recording_assess(*args, **kwargs):
        out = _real_assess(*args, **kwargs)
        for flag in out["flags"]:
            emitted_levels.setdefault(flag["code"], flag["level"])
        return out

    monkeypatch.setattr(qcmod, "assess", _recording_assess)

    pts = make_points(8, [2] * 4 + [12] * 4)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    r = make_result(
        pts,
        calib=Calibration(),
        linking_distance_px=40.0,
        snr=1.5,
        # 0.64 px/frame over 60 frames = 38 px on a 512 px field: over the
        # 0.5 px/frame bar but well inside the field of view, so it is a REAL
        # uncorrected drift rather than a rejected estimate
        drift=[0.5, -0.4],
        drift_applied=False,
        n_frames=60,
        segments=seg,
        summary=dyn.compute_summary(pts, None, seg, CAL),
    )
    qc = qcmod.assess(r)
    codes = {f["code"] for f in qc["flags"]}
    assert codes <= allowed, codes - allowed
    note(f"worst-case result raises {len(codes)} contract codes and nothing outside the table: {sorted(codes)}")
    # every code in the table must be reachable
    reachable = set(codes)
    rejected_drift = qcmod.assess(
        make_result(make_points(40, 12), drift=[9.5, 0.3], drift_applied=False)
    )
    reachable |= {f["code"] for f in rejected_drift["flags"]}
    ok = qcmod.assess(
        make_result(make_points(40, 12, step_px=3.0)), assay="in_vitro_tubulin"
    )
    reachable |= {f["code"] for f in ok["flags"]}
    rng = np.random.default_rng(3)
    noisy = pd.concat(
        [_comet(i, n=25, step=0.6, noise=1.2, rng=rng) for i in range(40)],
        ignore_index=True,
    )
    reachable |= {f["code"] for f in qcmod.assess(make_result(noisy))["flags"]}
    gappy = make_points(2, 10)
    gappy.loc[:5, "gap"] = True
    gappy.loc[:5, "det_id"] = -1
    reachable |= {
        f["code"] for f in qcmod.assess(make_result(gappy))["flags"]
    }
    reachable |= {f["code"] for f in qcmod.assess(_inverted_bracket_result())["flags"]}
    reachable |= {
        f["code"] for f in qcmod.assess(_unresolved_all_pause_result())["flags"]
    }
    ceiling_limited = _inverted_bracket_result()
    ceiling_limited.summary["catastrophe_freq_per_min"]["upper"] = 1.6
    ceiling_cat = ceiling_limited.summary["dynamics"]["catastrophe"]
    ceiling_cat["freq_per_min"]["upper"] = 1.6
    ceiling_cat["near_observable_ceiling"] = True
    ceiling_cat["exceeds_observable_ceiling"] = False
    reachable |= {
        f["code"] for f in qcmod.assess(ceiling_limited)["flags"]
    }
    reachable |= {
        f["code"]
        for f in qcmod.assess(
            make_result(make_points(40, 12), detect_suggestion=_THRESHOLD_DOMINATED)
        )["flags"]
    }
    labelled_points = make_points(40, 20, step_px=1.0)
    labelled_segments = dyn.segment_tracks(labelled_points, CAL, comet_mode=False)
    labelled = make_result(
        labelled_points,
        segments=labelled_segments,
        summary=dyn.compute_summary(
            labelled_points, None, labelled_segments, CAL, comet_mode=False
        ),
    )
    labelled.params["dynamics"] = {
        "method": "changepoint",
        "comet_mode": False,
        "marker_mode_source": "cli_argument",
    }
    reachable |= {f["code"] for f in qcmod.assess(labelled)["flags"]}
    reachable |= {f["code"] for f in qcmod.assess(zero_detection_result())["flags"]}
    # Segments present, marker mode recorded by no carrier.
    blind = make_result(labelled_points, segments=labelled_segments.copy())
    blind.segments.attrs.pop("mtrack_dynamics", None)
    reachable |= {f["code"] for f in qcmod.assess(blind)["flags"]}
    # These two are raised by the pipeline integration rather than by assess() on
    # a bare fixture: border censoring comes from dynamics, and
    # calibration-skipped dynamics is emitted by cli.track before there are
    # segments for assess to inspect.
    missing = allowed - reachable - {
        "border_censoring_informative",
            "dynamics_skipped_no_calibration",
            "orientation_unresolved",
            "human_curated",
        "dynamics_stale_after_curation",
        "curation_log_inconsistent",
        # Raised by apply_curation when an assistant-authored decision awaits a
        # person; covered by test_curation_authoring.py.
        "assistant_edits_unreviewed",
        # Raised by cli.track for a max or mean Z projection; covered by
        # test_stack_selection_regressions.py.
        "z_projection_2d",
        # Raised by cli.track from params.load; covered by
        # test_calibration_geometry.py.
        "z_plane_2d",
        "z_scan_time",
        "pixels_resampled",
        "pixel_y_assumed",
        # Raised by assess() from params.roi and params.detect.source, which
        # only cli.track(roi=..., detections=...) writes; covered by
        # test_analysis_inputs.py.
        "roi_restricted",
        "detection_quality_unassessed",
        # Raised by assess() from params.preprocess.padding, which only
        # preprocess() writes on a padded movie; covered by
        # test_padding_is_outside_the_image.py.
        "padding_excluded",
        # Raised by cli.track(tracks=...); covered by test_interop.py.
        "linking_external",
    }
    assert not missing, missing
    assert allowed == set(qcmod.QC_FLAG_CODES)
    assert contract_levels == qcmod.QC_FLAG_LEVELS

    # Membership is not enough. The connector maps flag *levels* onto its
    # verdict, so a table row demoted to `info` would silently stop a real
    # warning reaching a connector user while every code still matched.
    disagreed = {
        code: {"emitted": level, "contract": contract_levels[code]}
        for code, level in sorted(emitted_levels.items())
        if code in contract_levels and level != contract_levels[code]
    }
    assert not disagreed, (
        "docs/CONTRACT.md gives a different level from the one QC actually "
        f"emits: {disagreed}"
    )
    note(
        f"all {len(allowed)} contract codes are reachable from these fixtures, "
        f"and the {len(emitted_levels)} observed levels match the table"
    )


def test_known_flag_levels_are_guarded_but_extension_codes_remain_available():
    """A stable code at the wrong level changes connector verdict semantics."""
    try:
        mtypes.Flag("info", "marker_mode_unrecorded", "silently demoted")
    except ValueError as error:
        assert re.search(r"marker_mode_unrecorded.*requires 'warn'", str(error))
    else:
        raise AssertionError("a built-in warning was silently demoted")

    try:
        mtypes.Flag("warn", "human_curated", "silently promoted")
    except ValueError as error:
        assert re.search(r"human_curated.*requires 'info'", str(error))
    else:
        raise AssertionError("a built-in info flag was silently promoted")

    extension = mtypes.Flag("warn", "laboratory_specific_review", "local extension")
    assert extension.code == "laboratory_specific_review"


def test_verdict_is_specific_and_names_the_numbers():
    pts = make_points(60, 20, step_px=3.0)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=False)
    summary = dyn.compute_summary(pts, None, seg, CAL)
    r = make_result(
        pts,
        segments=seg,
        summary=summary,
        linking_distance_px=5.0,
        n_tracks_before_filter=60,
    )
    qc = qcmod.assess(r)
    v = qc["verdict"]
    assert "60 of 60 linked tracks survived" in v, v
    assert "6.2 px per frame" in v, v
    assert "No implemented quality-check threshold was triggered" in v, v
    assert "safe to report" not in v, v
    assert " may " not in v and "possibly" not in v and "consider whether" not in v
    # the verdict must never contradict itself
    assert not ("lower bound" in v and "threshold was triggered" in v), v
    note("GOOD RESULT verdict:")
    note("  " + v)

    # A genuinely clipped step distribution: 5.65 px steps against a 5.8 px
    # gate, which is itself below the 6.23 px a 20 µm/min comet needs. The
    # 99th percentile reaches 95% of the gate (fx-trust4: at 5.5 px it sat at
    # 94.8%, a narrow distribution near the gate, not evidence of clipping).
    # It carries a fitted rate, so the rate is withheld rather than not measured.
    clipped_pts = make_points(60, 20, step_px=5.65)
    clipped_seg = dyn.segment_tracks(clipped_pts, CAL, comet_mode=False)
    clipped = make_result(
        clipped_pts,
        segments=clipped_seg,
        summary=dyn.compute_summary(clipped_pts, None, clipped_seg, CAL),
        linking_distance_px=5.8,
    )
    clipped_qc = qcmod.assess(clipped)
    cv = clipped_qc["verdict"]
    # A truncating gate blocks the growth rate. Its reason has its own source because it is
    # not a QC flag.
    assert "cut off" in cv and "lower bound" not in cv, cv
    assert cv.startswith("Growth rate withheld:"), cv
    assert [r["source"] for r in clipped_qc["trust"]["growth_rate"]["blocking"]] == [
        "linking_gate"
    ]
    assert "safe to report" not in cv, cv
    note("CLIPPED-GATE verdict (no contract flag exists for this, so it reaches the judgement directly):")
    note("  " + cv)

    bad_pts = make_points(30, [2] * 20 + [12] * 10, step_px=3.0)
    bad = make_result(
        bad_pts, linking_distance_px=25.0, snr=2.0, drift=[0.9, 0.3], drift_applied=False
    )
    bv = qcmod.assess(bad)["verdict"]
    # No dynamics ran on this hand-built result, so it holds no rate: not
    # measured (rd-trust S6), with the checks that fired named after it.
    assert bv.startswith("Growth rate not measured:"), bv
    # "N quality checks failed ... each one changes the values" is gone: it
    # closed every run, the easiest simulated movie included.
    assert "quality checks failed" not in bv and "changes the values" not in bv
    note("BAD RESULT verdict:")
    note("  " + bv)

    # A gate smaller than the steps it supposedly produced is impossible, and
    # means the recorded parameters do not describe the run. The test is on the
    # FRACTION of steps over the gate, not on the maximum: on real pipeline data
    # 0.2% of steps exceeded the gate, and accusing the parameters of being wrong
    # on the strength of three outliers is not acceptable.
    impossible = make_result(make_points(60, 20, step_px=8.0), linking_distance_px=5.0)
    iq = qcmod.assess(impossible)
    iv = iq["verdict"]
    assert iq["fraction_steps_over_gate"] > 0.9
    assert "cannot happen" in iv, iv
    assert "safe to report" not in iv, iv
    note("IMPOSSIBLE-GATE verdict (every 8.0 px step against a recorded 5.0 px gate):")
    note("  " + iv)

    # one outlier must NOT trigger the accusation
    few = make_points(60, 20, step_px=3.0)
    few.loc[5, "y_px"] = few.loc[5, "y_px"] + 40.0
    fq = qcmod.assess(make_result(few, linking_distance_px=9.0))
    assert 0 < fq["fraction_steps_over_gate"] < 0.01, fq["fraction_steps_over_gate"]
    assert "cannot happen" not in fq["verdict"]
    note(
        f"a single outlier step ({fq['fraction_steps_over_gate']*100:.2f}% of steps) does not "
        "trigger the accusation"
    )

    empty = qcmod.assess(make_result(mtypes.empty_frame(mtypes.POINT_COLUMNS), snr=None))
    assert "No analysed tracks are present" in empty["verdict"]
    assert "pre-filter track count was not recorded" in empty["verdict"]
    note("EMPTY RESULT verdict:")
    note("  " + empty["verdict"])


def test_contract_block_keys_present():
    r = make_result(make_points(40, 12))
    qc = qcmod.assess(r)
    required = {
        "linking_distance_px",
        "linking_distance_um",
        "expected_step_px_at_20um_min",
        "track_length_histogram",
        "fraction_tracks_lt_5_frames",
        "drift_px_per_frame",
        "mean_snr",
        "flags",
    }
    assert required <= set(qc), required - set(qc)
    import json

    json.dumps(qc)  # the whole block must be JSON-serialisable
    note(f"qc block carries all {len(required)} contract keys plus {len(set(qc) - required)} extra diagnostics, and is JSON-serialisable")


def test_thresholds_are_overridable():
    pts = make_points(40, 12)
    r = make_result(pts, snr=2.1)
    strict = qcmod.assess(r, min_mean_snr=3.0, append_flags=False)
    loose = qcmod.assess(r, min_mean_snr=1.0, append_flags=False)
    assert "low_snr" in [f["code"] for f in strict["flags"]]
    assert "low_snr" not in [f["code"] for f in loose["flags"]]
    assert loose["thresholds"]["min_mean_snr"] == 1.0
    assert len(r.flags) == 0, "append_flags=False must not touch the Result"
    note("thresholds overridable and recorded in qc['thresholds']; append_flags=False leaves the Result untouched")


def test_invalid_qc_controls_cannot_suppress_flags_or_poison_json():
    pts = make_points(40, 12)
    invalid = [
        ({"min_mean_snr": float("nan")}, "min_mean_snr"),
        ({"min_mean_snr": -0.1}, "min_mean_snr"),
        ({"short_track_fraction": float("inf")}, "short_track_fraction"),
        ({"short_track_fraction": 1.1}, "short_track_fraction"),
        ({"min_analysed_tracks": True}, "min_analysed_tracks"),
        ({"min_analysed_tracks": 2.5}, "min_analysed_tracks"),
        ({"max_path_length_inflation": 0.5}, "max_path_length_inflation"),
        ({"reference_speed_um_min": float("inf")}, "reference_speed_um_min"),
        ({"histogram_bins": [1, 2, float("nan")]}, "histogram_bins"),
        ({"histogram_bins": [1, 2, 2]}, "histogram_bins"),
        ({"max_gap_fraction": -0.1}, "max_gap_fraction"),
        ({"max_in_gate_competitor_fraction": 1.1}, "max_in_gate_competitor_fraction"),
        ({"drift_px_per_frame": [0.0, float("nan")]}, "drift_px_per_frame"),
        ({"append_flags": "false"}, "append_flags"),
    ]
    for kwargs, field in invalid:
        result = make_result(pts, snr=2.1)
        original_stats = result.track_stats.copy(deep=True)
        try:
            qcmod.assess(result, **kwargs)
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"assess accepted invalid {field}: {kwargs}")
        assert result.flags == []
        assert result.track_stats.equals(original_stats)


def test_qc_zero_boundaries_and_numpy_scalars_remain_valid():
    import json

    result = make_result(make_points(40, 12), snr=2.1)
    block = qcmod.assess(
        result,
        linking_distance_px=np.float64(0.0),
        drift_px_per_frame=np.array([0.0, 0.0]),
        drift_estimable=np.bool_(True),
        drift_corrected=np.bool_(False),
        path_length_inflation=np.float64(0.0),
        border_px=np.float64(0.0),
        short_track_fraction=np.float64(0.0),
        linking_permissive_factor=np.float64(0.0),
        min_mean_snr=np.float64(0.0),
        max_detection_count_log_slope=np.float64(0.0),
        max_drift_px_per_frame=np.float64(0.0),
        min_analysed_tracks=np.int64(0),
        reference_speed_um_min=np.float64(0.0),
        max_gate_speed_factor=np.float64(0.0),
        # One lower edge is a useful single open-ended bucket, not a malformed
        # histogram: the public contract defines the final bucket as [edge, inf).
        histogram_bins=(np.int64(0),),
        max_path_length_inflation=np.float64(1.0),
        min_reliable_path_speed_straightness=np.float64(0.0),
        max_gap_fraction=np.float64(0.0),
        suspect_merge_fraction=np.float64(0.0),
        max_in_gate_competitor_fraction=np.float64(0.0),
        append_flags=np.bool_(False),
    )
    assert block["thresholds"]["min_analysed_tracks"] == 0
    assert block["thresholds"]["max_drift_px_per_frame"] == 0.0
    assert block["track_length_histogram"]["bins"] == [0]
    assert block["track_length_histogram"]["counts"] == [40]
    assert result.flags == []
    json.dumps(block, allow_nan=False)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


if __name__ == "__main__":
    failed = []
    for fn in TESTS:
        print(f"\n{fn.__name__}")
        try:
            fn()
            print("  PASS")
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            failed.append((fn.__name__, exc))
            print("  FAIL")
    print("\n" + "=" * 72)
    print(f"{len(TESTS) - len(failed)}/{len(TESTS)} passed")
    for name, exc in failed:
        print(f"  FAILED {name}: {exc}")
    sys.exit(1 if failed else 0)


# --------------------------------------------------------------------------- #
# The contract has to keep up with what QC actually emits
# --------------------------------------------------------------------------- #

CONTRACT_MD = pathlib.Path(__file__).resolve().parents[2] / "docs" / "CONTRACT.md"

#: Keys `assess` emits that `docs/CONTRACT.md` does not mention. This list is a
#: recorded debt, not a permission slip: it may only ever get shorter. It exists
#: because the contract documented 46 of the 111 keys in the block and nothing
#: noticed — a "contract" that silently covers 41% of its output is worse than
#: one that admits the gap, because a consumer reads absence as "not emitted".
#:
#: To retire an entry: document the field in CONTRACT.md and delete the line.
#: Do not add entries to make a failure go away; a newly emitted field belongs
#: in the contract, which is the whole point of the file.
#:
#: The list has grown exactly once, and not because anything regressed. It was
#: matched against the whole of ``docs/CONTRACT.md``, so a qc field whose name
#: appeared anywhere else in the file — in the summary block, in the kymograph
#: document's own ``qc``, inside a nested array — was exempted without anyone
#: being told. Anchoring the match to the qc block (:func:`_documents_qc_field`)
#: revealed eight such fields. They were never documented; the debt was already
#: there and simply could not be seen, which is worse than a long list.
UNDOCUMENTED_QC_KEYS = {
    # thresholds sub-block: the block itself is described in the contract; its
    # individual bounds, echoed for provenance, are not
    "linking_permissive_factor", "max_drift_px_per_frame",
    "max_gap_fraction", "max_gate_speed_factor", "max_in_gate_competitor_fraction",
    "max_path_length_inflation", "min_analysed_tracks", "min_mean_snr",
    "min_reliable_path_speed_straightness",
    "suspect_merge_fraction", "min_displacement_px",
    # step distribution
    "median_step_px", "p95_step_px", "p99_step_px", "max_step_px",
    "median_max_step_ratio", "observed_p95_speed_um_min",
    # track population and the length filter
    "n_track_points", "n_tracks_in_points", "n_tracks_linked",
    "n_tracks_before_filter", "tracks_before_filter_known",
    "n_tracks_below_filter", "fraction_tracks_below_filter",
    "n_tracks_removed_by_filter", "fraction_tracks_removed_by_filter",
    "n_tracks_removed_by_length_filter", "short_track_fraction",
    "track_filter_count_note", "track_filter_count_source",
    "track_length_histogram_population",
    # gaps, merges, reversals, path-speed reliability
    "n_tracks_with_gaps", "fraction_tracks_suspect_merge",
    "fraction_tracks_with_reversal", "n_tracks_high_path_inflation",
    "high_path_inflation_track_ids", "n_tracks_path_speed_unreliable",
    # drift, beyond the three fields the contract does describe
    "drift_attempted", "drift_corrected", "drift_magnitude_px_per_frame",
    "drift_cumulative_px", "drift_cumulative_fraction_of_fov",
    # gap closing
    "gap_closing_max_speed_px_per_frame", "gap_closing_max_speed_um_min",
    # Revealed by anchoring the match to the qc block. Four are qc-block echoes
    # of fields the contract documents only under `summary`, which is a
    # different block with a different meaning — `qc.n_tracks` is the
    # pre-filter count, `summary.n_tracks` is not necessarily.
    "min_track_length_frames", "n_tracks",
    "n_tracks_analysed",
    # …and three the contract does not describe anywhere: the border-termination
    # count that `border_censoring_informative` quotes, and two population counts.
    "border_terminations", "n_gap_points", "n_steps",
    # calibration provenance
    "border_px",
    "frequency_reference_available",
}


def _qc_keys(obj) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            out |= _qc_keys(v)
    elif isinstance(obj, list) and obj:
        out |= _qc_keys(obj[0])
    return out


def _representative_qc() -> dict:
    """A block exercising the optional branches, so the diff is not narrower
    than reality: gaps, a merge-suspect track, drift, and a length filter that
    actually removes something."""
    lengths = [1, 1, 2, 3, 4, 5, 6, 7, 9, 12, 15, 30]
    pts = make_points(len(lengths), lengths)
    return qcmod.assess(
        make_result(
            pts,
            n_tracks_before_filter=len(lengths) + 4,
            gap_max_speed_px_per_frame=6.0,
            drift=[0.02, -0.11],
        )
    )


def _contract_qc_region() -> str:
    """The part of ``docs/CONTRACT.md`` that documents the result document's
    ``qc`` block.

    Searching the whole file exempted any qc key whose name also appeared
    somewhere unrelated, and nothing revealed which keys those were.
    ``n_detections`` is the case that exposed it: it passed for as long as this
    gate has existed, on ``summary.n_detections`` in section 1 and on the
    ``n_detections`` inside the per-frame crowding array — so the gate had never
    once looked at the qc-block field of that name, and could not have reported
    it as undocumented if it tried.

    The region runs from the ``"qc": {`` example to the flag-code table, which is
    where every documented qc field and all the prose describing them live. The
    *kymograph* document has its own ``qc`` block further down the file, and it
    is deliberately outside this slice: a field documented there is not
    documented here.
    """
    text = CONTRACT_MD.read_text()
    start = text.index('\n  "qc": {')
    end = text.index("\n### Flag codes", start)
    region = text[start:end]
    # A restructured contract has to fail loudly. A truncated slice would exempt
    # nothing (noisy, recoverable) or — if the landmarks ever cross — everything
    # (silent, which is the failure this whole function exists to end).
    assert len(region) > 5_000, (
        f"the qc region of CONTRACT.md sliced to {len(region)} characters; the "
        "landmarks this gate keys off have moved and it is no longer reading the "
        "qc block. Fix the slice — do not delete the assertion."
    )
    return region


def _documents_qc_field(region: str, key: str) -> bool:
    """Is ``key`` documented as a field of the result document's ``qc`` block?

    Two anchored forms count: the jsonc example listing it at the block's own
    indent (``    "key":``), and prose naming it in backticks. A bare substring
    does not, which is the whole point — an ``n_detections`` nested inside the
    per-frame crowding array is not documentation of the top-level count, and
    ```summary.n_detections``` in prose is documentation of a different
    block's field.
    """
    return (
        f'\n    "{key}":' in region
        or f"`{key}`" in region
        or f"`qc.{key}`" in region
    )


def _undocumented_qc_keys() -> set[str]:
    """Emitted qc keys the contract does not document, by the anchored rule.

    Top-level fields are held to :func:`_documents_qc_field`. Nested ones only
    have to appear in the region at all: the example abbreviates its sub-blocks,
    so demanding an anchored line for every sub-key would report the contract as
    silent about fields it plainly describes.
    """
    qc = _representative_qc()
    region = _contract_qc_region()
    nested = _qc_keys(qc) - set(qc)
    return (
        {k for k in qc if not _documents_qc_field(region, k)}
        | {k for k in nested if k not in region}
    )


def test_no_qc_field_is_undocumented_without_being_recorded_as_such():
    new = sorted(_undocumented_qc_keys() - UNDOCUMENTED_QC_KEYS)
    assert not new, (
        f"{len(new)} QC field(s) are not documented as fields of the result "
        f"document's qc block, and are not recorded as known gaps: {new}. "
        "Document them in CONTRACT.md — a consumer reads absence from the "
        "contract as 'not emitted'. Note that a mention elsewhere in the file "
        "(the summary block, the kymograph qc block, a nested array) does not "
        "count and no longer silences this."
    )


def test_the_undocumented_list_may_only_shrink():
    """A stale entry means someone documented a field and left the debt list
    claiming otherwise, which would let a real regression hide behind it."""
    emitted = _qc_keys(_representative_qc())
    undocumented = _undocumented_qc_keys()
    stale = sorted(
        k for k in UNDOCUMENTED_QC_KEYS if k not in undocumented or k not in emitted
    )
    assert not stale, (
        f"UNDOCUMENTED_QC_KEYS lists {len(stale)} key(s) that are now documented "
        f"or no longer emitted: {stale}. Delete them from the list."
    )


def test_the_linking_gate_type_distinction_is_in_the_contract():
    """The default linker records both constraints that use the nominal gate."""
    doc = CONTRACT_MD.read_text()
    for phrase in ("linking_gate_type", "displacement_and_prediction_residual",
                   "effective_linking_distance_px"):
        assert phrase in doc, f"{phrase!r} missing from docs/CONTRACT.md"

    motion = qcmod.assess(make_result(make_points(30, 12), link_method="lap_motion"))
    brownian = qcmod.assess(make_result(make_points(30, 12), link_method="lap_brownian"))
    assert motion["linking_gate_type"] == "displacement_and_prediction_residual"
    assert motion["effective_linking_distance_px"] == 7.0
    assert brownian["linking_gate_type"] == "displacement"
    assert brownian["effective_linking_distance_px"] == 7.0

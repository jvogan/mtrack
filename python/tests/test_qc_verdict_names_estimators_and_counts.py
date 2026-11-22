"""Each comet-disappearance estimate is named separately, even when the rates coincide.
Keep a small positive rate visible, report the relevant denominators and describe
segment and track counts as counts.
"""

from __future__ import annotations

import pandas as pd

from mtrack import dynamics as dynmod, qc as qcmod
from mtrack.types import Calibration

from test_qc import make_points, make_result  # noqa: E402


def _summary(fc: dict, comet: bool | None, strict: bool = True) -> dict:
    return {
        "growth_rate_um_min": {
            "median": 12.0, "iqr": [10.0, 14.0], "n": 300,
            "n_tracks_contributing": 100,
        },
        "catastrophe_freq_per_min": fc,
        "dynamics": {"comet_mode": comet, "strict_transitions": strict},
    }


def _verdict(summary: dict) -> str:
    result = make_result(make_points(40, 12), summary=summary)
    return qcmod.verdict(qcmod.assess(result), summary, [])


def test_equal_comet_estimates_are_not_called_a_catastrophe_frequency():
    fc = {
        "upper": 1.0, "lower": 1.0,
        "unexplained_termination_rate": 1.0,
        "backgap_linked_reappearance_rate": 1.0,
        "point": None, "convention": "per minute of growth",
    }
    v = _verdict(_summary(fc, comet=True))
    assert "Catastrophe frequency is" not in v
    assert "unexplained growth terminations 1.00" in v
    assert "back-gap-linked reappearances 1.00 per minute of growth" in v
    assert "not bounds" in v


def test_labelled_tip_rate_keeps_small_values_visible():
    fc = {"upper": 0.004, "lower": 0.004, "point": 0.004,
          "convention": "per minute of growth"}
    v = _verdict(_summary(fc, comet=False))
    assert "Catastrophe frequency is 0.00400 per minute of growth." in v


def test_unknown_marker_mode_is_not_identified_as_catastrophe():
    fc = {"upper": 0.5, "lower": 0.5, "point": 0.5,
          "convention": "per minute of growth"}
    v = _verdict(_summary(fc, comet=None))
    assert "Catastrophe frequency is" not in v
    assert "growth-termination rate is 0.500 per minute of growth" in v


def test_counts_are_descriptive_not_the_statistical_n():
    fc = {"upper": 0.5, "lower": 0.5, "point": 0.5,
          "convention": "per minute of growth"}
    v = _verdict(_summary(fc, comet=False))
    # The counts arrive in the growth-rate trust line, track count first.
    assert "300 segments in 100 tracks" in v
    assert "quote n as" not in v
    assert "independent experiments and cells" in v


def test_a_null_unexplained_estimate_does_not_hide_the_backgap_estimate():
    # The 08_09_qc_upper_null case.
    fc = {"upper": None, "lower": 1.0, "point": None,
          "convention": "per minute of growth"}
    v = _verdict(_summary(fc, comet=True))
    assert "back-gap-linked reappearances 1.00 per minute of growth" in v
    assert "unexplained-termination estimate is not available" in v
    assert "not a bound on the catastrophe frequency" in v


def test_a_null_backgap_estimate_does_not_hide_the_unexplained_estimate():
    fc = {"upper": 1.0, "lower": None, "point": None,
          "convention": "per minute of growth"}
    v = _verdict(_summary(fc, comet=True))
    assert "unexplained growth terminations 1.00 per minute of growth" in v
    assert "back-gap-linked reappearance estimate is not available" in v
    assert "unavailable" not in v


def test_a_comet_summary_without_the_movie_length_reports_the_backgap_rate():
    # The real composition: compute_summary in comet mode without n_frames
    # cannot separate endings at the last frame from disappearances, so
    # `upper` is null; two backward gaps over 1 min of growth give `lower`
    # 2 per minute of growth.
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    seg = pd.DataFrame([dict(
        track_id=0, segment_index=0, kind="growth", start_frame=0,
        end_frame=30, duration_s=60.0, length_um=10.0, speed_um_min=10.0,
        r2=1.0, backward=False,
    )])
    seg.attrs["mtrack_dynamics"] = {
        "comet_mode": True, "min_segment_frames": 3, "n_backward_gaps": 2,
        "n_forward_gaps": 0,
    }
    points = pd.DataFrame({"track_id": [0, 0], "frame": [0, 30],
                           "y_px": [20.0, 20.0], "x_px": [20.0, 120.0],
                           "det_id": [0, 1], "gap": [False, False]})
    # No statistics table: the analysed count is then the linked count, 1.
    summary = dynmod.compute_summary(points, None, seg, calib)
    assert summary["catastrophe_freq_per_min"]["upper"] is None
    assert summary["catastrophe_freq_per_min"]["lower"] == 2.0
    v = _verdict(summary)
    assert "back-gap-linked reappearances 2.00 per minute of growth" in v
    assert "movie length was not supplied" in v


def test_a_permissive_labelled_tip_rate_is_not_called_the_catastrophe_frequency():
    fc = {"upper": 0.2, "lower": 0.2, "point": 0.2,
          "convention": "per minute of growth or pause"}
    v = _verdict(_summary(fc, comet=False, strict=False))
    assert "Catastrophe frequency is" not in v
    assert ("Entries into shrinkage from growth or pause occur at 0.200 per "
            "minute of growth or pause") in v

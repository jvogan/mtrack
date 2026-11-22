"""One growth estimator, one orientation, one risk set, one stated error.

docs/SCIENCE.md §2.8 states each definition and the script behind each table.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mtrack import dynamics, trust
from mtrack.types import Calibration

CAL = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")


def test_one_function_gives_the_growth_rate_values_to_every_surface():
    """The summary, biology and validate read segment speeds through one function."""
    import inspect

    from mtrack import biology, validate

    g = pd.DataFrame({"track_id": [0, 1], "start_frame": [0, 0], "end_frame": [9, 9],
                      "speed_um_min": [12.0, 18.0]})
    assert list(dynamics.growth_segment_speeds(g, None, CAL, comet_mode=True)) == [12.0, 18.0]
    assert dynamics.GROWTH_SPEED_BASIS == "linear_fit_along_axis"
    for module in (dynamics, biology, validate):
        assert "growth_segment_speeds(" in inspect.getsource(module)


def test_comet_orientation_is_the_whole_track_net_displacement():
    """Four points at -3 px/frame, then 16 frames at +3 px/frame (§2.3's case)."""
    xs = [60.0 - 3 * f for f in range(4)] + [51.0 + 3 * (f - 3) for f in range(4, 20)]
    pts = pd.DataFrame({"track_id": 0, "frame": np.arange(20), "y_px": 50.0,
                        "x_px": xs, "gap": False})
    kw = dict(comet_mode=True, noise_sigma_um=0.01)
    old = dynamics.segment_tracks(pts, CAL, orient="first_phase", **kw)
    new = dynamics.segment_tracks(pts, CAL, orient="net", **kw)

    def growth_frames(seg):
        g = seg[(seg["kind"] == "growth") & ~seg["backward"].fillna(False).astype(bool)]
        return int((g["end_frame"] - g["start_frame"]).sum())

    assert growth_frames(old) <= 3  # the mislink is called growth
    assert growth_frames(new) >= 15  # the comet is


def test_the_pipeline_records_net_displacement_as_the_comet_default():
    import inspect

    from mtrack import cli

    src = inspect.getsource(cli.track)
    assert '"net_displacement" if comet_mode else "unresolved"' in src
    assert 'if orientation_source == "net_displacement"' in src


def test_ending_rate_interval_uses_the_rate_transform_over_the_risk_set():
    risk = {"n_events_upper": 10, "intervals_at_risk_upper": 200}
    lo, hi = dynamics.ending_rate_interval(risk, 2.0)
    rate = -math.log1p(-10 / 200) / 2.0 * 60.0
    assert lo < rate < hi
    from scipy.stats import beta

    # Exact binomial (Clopper-Pearson) bound on the chance that an interval at risk ends.
    assert hi == pytest.approx(-math.log1p(-beta.ppf(0.975, 11, 190)) / 2.0 * 60.0)
    assert dynamics.ending_rate_interval({"n_events_upper": 0, "intervals_at_risk_upper": 50}, 1.0)[0] == 0.0
    assert dynamics.ending_rate_interval({}, 1.0) is None


def test_a_zero_comet_ending_count_is_bounded_over_tracked_growth():
    summary = {
        "catastrophe_freq_per_min": {"upper": 0.0, "lower": 0.0},
        "dynamics": {"comet_mode": True, "time_growth_for_fcat_min": 30.0,
                     "catastrophe": {"risk_set": {"exposure_at_risk_min": 12.0}}},
    }
    value = trust._event_value(summary)
    assert value["tracked_growth_min"] == 12.0
    text = trust._event_phrase(value, True)
    assert "no comet stopped being tracked in 12.0 min of tracked growth" in text
    assert "0.25" in text  # 3.0 / 12, not 3.0 / 30
    nonzero = trust._event_phrase({"unexplained": 2.5, "backgap": 0.4}, True)
    assert nonzero == (
        "2.50 comets stop being tracked per minute of tracked growth, "
        "0.400 back-gap reappearances per minute of tracked growth"
    )
    assert "catastrophe" not in nonzero
    # With the risk set's track minimum the zero count names its exposure.
    summary["dynamics"]["catastrophe"]["risk_set"].update(qualifying_detections=5, n_events_upper=0)
    text = trust._event_phrase(trust._event_value(summary), True)
    assert "no comet stopped being tracked in 12.0 min of growth after a comet's fifth detection" in text


def test_the_stated_error_table_is_the_recalibrated_one():
    assert trust.GROWTH_EXPECTED_ERROR_PERCENT == ((3.0, 4.0), (6.0, 7.0), (math.inf, 12.0))
    assert trust.GROWTH_CALIBRATED_STEP_PX == (1.5, 9.2)
    qc = {"expected_step_px_at_20um_min": 2.0}  # step = median / 10
    for median, expected in ((20.0, 4.0), (30.0, 4.0), (31.0, 7.0), (60.0, 7.0), (61.0, 12.0),
                             (92.0, 12.0), (93.0, None), (14.0, None)):
        assert trust.expected_error_percent(qc, {"growth_rate_um_min": {"median": median, "n": 50}}) == expected


def test_net_displacement_refuses_a_direction_vector():
    from mtrack.cli import track
    from mtrack.types import Movie

    movie = Movie(np.zeros((8, 32, 32), np.float32), calib=CAL)
    with pytest.raises(ValueError, match="explicit_vector"):
        track(movie, orientation_source="net_displacement", growth_direction_yx=(0.0, 1.0))


def test_an_ending_rate_interval_has_both_ends_while_an_interval_at_risk_did_not_end():
    """Every qualified comet ends at once: h = 20/21. The Poisson bound on the count passed
    every interval and left no interval; the binomial one keeps both ends."""
    from mtrack import biology
    from mtrack.link import track_statistics
    from mtrack.types import Result, SourceMeta

    pts = pd.DataFrame([
        dict(track_id=t, frame=f, y_px=20.0 + 5 * t, x_px=20.0 + 2 * f, det_id=t * 10 + f, gap=False)
        for t in range(20) for f in range(6 if t == 0 else 5)])
    seg = dynamics.segment_tracks(pts, CAL, comet_mode=True, orient="net", noise_sigma_um=0.01)
    s = dynamics.compute_summary(pts, track_statistics(pts, CAL), seg, CAL, comet_mode=True,
                                 n_frames=20, shape_yx=(200, 200), min_track_length_frames=5,
                                 max_gap_frames=2)
    r = Result(source=SourceMeta(n_frames=20, height_px=200, width_px=200), calib=CAL,
               points=pts, segments=seg, summary=s)
    risk = s["dynamics"]["catastrophe"]["risk_set"]
    assert (risk["n_events_upper"], risk["intervals_at_risk_upper"]) == (20, 21)
    lo, hi = dynamics.ending_rate_interval(risk, 1.0)
    assert lo < -math.log1p(-20 / 21) * 60.0 < hi
    e = biology.measure(r, n_boot=20)["measurements"]["comet_disappearance"]
    assert e["value"] is not None and e["ci95"] is not None
    assert dynamics.ending_rate_interval({"n_events_upper": 21, "intervals_at_risk_upper": 21}, 1.0) is None


def test_biology_reads_the_summary_population_speed_and_risk_set():
    from mtrack import synth
    from mtrack.biology import measure
    from mtrack.cli import track

    movie, _ = synth.simulate(synth.preset_params("easy"))
    r = track(movie, compute_hash=False)
    m = measure(r)["measurements"]
    g = r.summary["growth_rate_um_min"]
    assert m["growth_speed"]["value"] == pytest.approx(g["median"])
    assert m["growth_speed"]["n"]["segments"] == g["n"]
    cat = r.summary["dynamics"]["catastrophe"]
    risk = cat["risk_set"]
    e = m["comet_disappearance"]
    assert e["value"] == pytest.approx(r.summary["catastrophe_freq_per_min"]["upper"])
    assert e["n"]["endings"] == risk["n_events_upper"]
    assert e["n"]["growth_time_min"] == pytest.approx(risk["exposure_at_risk_min"], abs=1e-3)
    lo, hi = dynamics.ending_rate_interval(risk, r.calib.frame_interval_s)
    assert e["ci95"] == [pytest.approx(lo), pytest.approx(hi)]
    assert lo <= e["value"] <= hi
    ordinal = dynamics.detection_ordinal(risk["qualifying_detections"])
    assert e["definition"].startswith(
        f"Comets that stop being tracked, per minute of growth after a comet's {ordinal} detection"
    )
    assert e["unit"] == f"per min of growth after a comet's {ordinal} detection"
    assert "20-82% high if the ending rate rises with comet age and 22-34% low if it falls" in e["definition"]
    assert r.params["measurement_contract"]["orientation_source"] == "net_displacement"
    assert r.params["dynamics"]["orient"] == "net"

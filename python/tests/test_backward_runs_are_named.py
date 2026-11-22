"""A comet that runs backward for five frames is named, not called a pause.

A comet marks a growing end, so a sustained backward run almost always joins
two comets the linker took for one. The segment table calls it ``backward``,
the column guide says what ``pause`` means and its limits, and the comet flag
says how many tracks hold such a run. No number moves.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mtrack import dynamics, io, link, qc
from mtrack.types import Calibration, Result, SourceMeta

CAL = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")


def _segment(track_id, kind, start, end, speed, backward):
    duration = float(end - start)
    return dict(track_id=track_id, segment_index=0, kind=kind, start_frame=start,
                end_frame=end, duration_s=duration, length_um=speed * duration / 60.0,
                speed_um_min=speed, r2=0.9, backward=backward)


def test_only_long_fast_backward_runs_count():
    seg = pd.DataFrame([
        _segment(0, "pause", 0, 13, -20.3, True),   # track 0 of the control neuron
        _segment(0, "growth", 13, 27, 23.7, False),
        _segment(1, "pause", 0, 4, -20.0, True),    # too short
        _segment(2, "pause", 0, 8, -5.0, True),     # too slow
        _segment(3, "pause", 0, 6, -12.0, False),   # a pause, not backward
        _segment(4, "pause", 2, 7, -9.0, True),     # five frames, just fast enough
    ])
    assert dynamics.backward_run_tracks(seg) == [0, 4]
    assert dynamics.backward_run_tracks(None) == []
    assert dynamics.backward_run_tracks(seg.drop(columns=["backward"])) == []


def _points(signal, track_id):
    n = len(signal)
    return pd.DataFrame({
        "track_id": np.full(n, track_id, dtype=int),
        "frame": np.arange(n),
        "y_px": np.full(n, 40.0 + 20 * track_id),
        "x_px": 60.0 + np.asarray(signal) / CAL.pixel_size_um,
        "gap": np.zeros(n, dtype=bool),
        "det_id": np.arange(n) + 1000 * track_id,
    })


def _result(points):
    segments = dynamics.segment_tracks(points, CAL, comet_mode=True, orient="net")
    stats = link.track_statistics(points, CAL)
    source = SourceMeta(n_frames=int(points.frame.max()) + 5, height_px=256, width_px=1024)
    result = Result(
        source=source, calib=CAL, points=points, track_stats=stats, segments=segments,
        summary=dynamics.compute_summary(points, stats, segments, CAL, n_frames=source.n_frames),
        params={"dynamics": dynamics.dynamics_metadata(segments),
                "link": {"max_distance_px": 20, "min_track_length_frames": 4}},
    )
    result.detections = points.drop(columns=["gap", "track_id"]).assign(snr=20.0, intensity=200.0)
    return result


def _comet_flag(result):
    flags = qc.assess(result, drift_corrected=True, comet_mode=True)["flags"]
    return next(f for f in flags if f["code"] == "segments_from_comets")["message"]


def test_comet_flag_counts_tracks_that_run_backward_and_numbers_stay():
    rng = np.random.default_rng(3)
    step = 1.0 / 60.0  # µm per frame at 1 µm/min
    joined = np.r_[np.arange(14) * -20.0 * step,
                   -13 * 20.0 * step + np.arange(1, 15) * 24.0 * step]
    tracks = [_points(joined + rng.normal(0, 0.02, joined.size), 0)]
    for k in range(1, 6):
        grow = np.arange(20) * 20.0 * step
        tracks.append(_points(grow + rng.normal(0, 0.02, grow.size), k))
    result = _result(pd.concat(tracks, ignore_index=True))
    assert dynamics.backward_run_tracks(result.segments) == [0]
    back = result.segments[result.segments["backward"]]
    assert len(back) == 1 and back["speed_um_min"].iloc[0] < -15

    message = _comet_flag(result)
    assert "1 track runs backward for 5+ frames, likely two comets joined" in message
    assert len(message.split()) <= 60
    assert message.startswith("EB comets mark growing ends only")

    # Without the joined track the flag says nothing about backward runs, and
    # the growth segments the rate rests on are the same rows either way.
    clean = _result(pd.concat(tracks[1:], ignore_index=True))
    assert "backward" not in _comet_flag(clean)
    grown = result.segments[(result.segments["kind"] == "growth") & (result.segments["track_id"] > 0)]
    assert np.allclose(grown["speed_um_min"].to_numpy(),
                       clean.segments.loc[clean.segments["kind"] == "growth", "speed_um_min"].to_numpy())


def test_column_guide_says_what_pause_and_backward_mean():
    kind = dict((c, m) for c, _u, m in io.COLUMN_GUIDE["segments"])["kind"]
    assert "pause: moved under 0.5 µm" in kind
    assert "within twice its fit error of zero" in kind
    assert "backward: a comet moving back, often two comets joined" in kind


def test_column_guide_states_the_pause_speed_floor():
    """A perfect 0.4 µm/min fit over 0.8 µm reads pause; the guide names the floor that makes it so."""
    floor = dynamics.DEFAULT_PARAMS["pause_speed_um_min"]
    distance = dynamics.DEFAULT_PARAMS["min_displacement_um"]
    assert dynamics._classify(0.4, 0.8, floor, distance, True, se_speed_um_min=0.0)[0] == "pause"
    kind = dict((c, m) for c, _u, m in io.COLUMN_GUIDE["segments"])["kind"]
    assert f"pause: moved under {distance:g} µm or slower than {floor:g} µm/min (defaults)" in kind

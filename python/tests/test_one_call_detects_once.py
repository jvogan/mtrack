"""One tracking call detects once, however many linking distances it tries.

Run separately, the linking-distance search and the sensitivity re-links
made one neuron call three to four times slower. They share the first run's
loaded movie, preprocessing and detections, and the crowding check shares its
nearest-neighbour distances across runs. These tests count the calls, so a
change that makes a re-run detect again fails here rather than in a timing.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

import mtrack.cli as cli
import mtrack.qc as qc
from mtrack import synth


@pytest.fixture(scope="module")
def coarse_movie():
    # The movie test_settle_track uses: the automatic distance joins
    # neighbouring spots, so the search re-links, then the sensitivity
    # re-links at two more distances.
    params = replace(synth.preset_params("realistic_tirf"), seed=3007, frame_interval_s=4.0)
    return synth.simulate(params)[0]


def _counting(monkeypatch, module, name, counts):
    original = getattr(module, name)

    def wrapper(*args, **kwargs):
        counts[name] = counts.get(name, 0) + 1
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapper)


def test_the_search_and_the_sensitivity_runs_reuse_one_detection(coarse_movie, monkeypatch):
    counts: dict[str, int] = {}
    for name in ("_detect_spots", "_suggest_params", "_preprocess_movie", "_link_detections"):
        _counting(monkeypatch, cli, name, counts)
    result = cli.track(coarse_movie)
    search = result.qc["linking_search"]
    linking = result.qc["growth_sensitivity"]["linking"]
    assert len(search["tried_px"]) >= 2, search
    assert linking["distances_px"], linking
    # Every distance tried was a link, and only the first run detected.
    assert counts["_link_detections"] >= len(search["tried_px"]) + len(linking["factors"])
    assert counts["_detect_spots"] == 1, counts
    assert counts["_suggest_params"] == 1, counts
    assert counts["_preprocess_movie"] == 1, counts


def test_the_crowding_check_measures_the_spacing_once_per_call(coarse_movie, monkeypatch):
    qc._NN_CACHE.clear()
    counts: dict[str, int] = {}
    _counting(monkeypatch, qc, "_measure_frame_nearest_neighbours", counts)
    _counting(monkeypatch, qc, "within_frame_nearest_neighbour_diagnostics", counts)
    result = cli.track(coarse_movie)
    runs = len(result.qc["linking_search"]["tried_px"]) + len(
        result.qc["growth_sensitivity"]["linking"]["factors"]
    )
    assert runs >= 3
    # Each run asks at least once (gate, and crowding radius); the spacing is
    # measured once for the call's one detection table.
    assert counts["within_frame_nearest_neighbour_diagnostics"] >= runs, counts
    assert counts["_measure_frame_nearest_neighbours"] == 1, counts


def test_the_spacing_cache_measures_a_changed_table_afresh():
    import numpy as np

    qc._NN_CACHE.clear()
    frame = np.array([0.0, 0.0, 0.0, 1.0, 1.0])
    y = np.array([0.0, 3.0, 10.0, 0.0, 4.0])
    x = np.zeros(5)
    first = qc._frame_nearest_neighbours(frame, y, x)
    assert [list(nn) for _f, _n, nn in first] == [[3.0, 3.0, 7.0], [4.0, 4.0]]
    moved = y.copy()
    moved[4] = 6.0
    second = qc._frame_nearest_neighbours(frame, moved, x)
    assert [list(nn) for _f, _n, nn in second] == [[3.0, 3.0, 7.0], [6.0, 6.0]]
    assert qc._frame_nearest_neighbours(frame, y, x) is first
    with pytest.raises(ValueError):
        first[0][2][0] = 1.0


def test_categorical_track_ids_keep_their_own_order():
    # The slice loops sorted ids by value, but a
    # categorical keeps its category order through groupby. Such ids keep
    # the groupby.
    import pandas as pd

    from mtrack import dynamics
    from mtrack.link import track_statistics
    from mtrack.types import Calibration

    calib = Calibration(1.0, 1.0, source="user")
    points = pd.DataFrame({
        "track_id": pd.Categorical([1, 0, 1, 0], categories=[1, 0], ordered=True),
        "frame": [0, 0, 1, 1],
        "y_px": [0.0, 0.0, 1.0, 2.0],
        "x_px": [0.0, 0.0, 0.0, 0.0],
    })
    assert track_statistics(points, calib)["track_id"].tolist() == [1, 0]
    segments = pd.DataFrame({
        "track_id": [0, 0, 0],
        "segment_index": pd.Categorical([0, 1, 2], categories=[2, 0, 1], ordered=True),
        "kind": ["growth", "pause", "pause"],
        "backward": [False, False, True],
    })
    counts = dynamics._comet_motion_class_transitions(segments)
    assert (counts["backward"]["forward"], counts["slow"]["backward"]) == (1, 0)


def test_the_frame_linking_solve_keeps_the_whole_frame_tie_break():
    # Solving components separately picks a different optimum
    # when two assignments tie (integer coordinates do this). Frame linking
    # keeps the one whole-frame solve.
    import numpy as np

    import mtrack.link as link

    assert not hasattr(link, "_solve_lap_split")
    cost = np.full((128, 128), np.inf)
    cost[:2, :4] = [[0, np.inf, 1, 1], [1, 2, 2, 2]]
    i = np.arange(4, 128)
    cost[i, i] = 0
    assert link._solve_lap(cost, 2.4)[:4].tolist() == [2, 0, -1, -1]


def test_the_spacing_cache_survives_concurrent_calls():
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor

    qc._NN_CACHE.clear()

    def measure(d):
        frame = np.array([0.0, 0.0])
        return qc._frame_nearest_neighbours(frame, np.array([0.0, float(d)]), np.zeros(2))

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(measure, range(1, 41)))
    assert [float(r[0][2][0]) for r in results] == [float(d) for d in range(1, 41)]
    assert len(qc._NN_CACHE) <= qc._NN_CACHE_SIZE

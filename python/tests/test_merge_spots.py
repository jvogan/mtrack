"""Supplied spots that mark one comet twice merge into one (--merge-spots-px).

A pretrained Spotiflow model marked each comet of the control neuron two or
three times along its tail; half its spots had a neighbour inside the linking
radius, and the growth rate was withheld on a movie whose own run is usable.
Merging spots closer than N pixels in a frame, keeping the most confident,
gives back one spot per comet.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

from mtrack import cli, synth
from mtrack.interop import merge_close_spots


def test_the_best_spot_of_each_cluster_survives():
    frames = np.array([0, 0, 0, 0, 1])
    y = np.array([10.0, 10.0, 10.0, 30.0, 10.0])
    x = np.array([10.0, 11.5, 13.0, 30.0, 11.0])
    score = np.array([0.5, 0.9, 0.6, 0.1, 0.2])
    # The 0.9 spot takes both neighbours within 2 px; the lone spot and the
    # spot on another frame stay.
    assert merge_close_spots(frames, y, x, score, 2.0).tolist() == [
        False, True, False, True, True,
    ]
    # Closer than N, not N itself: spots exactly 1.5 px apart stay at 1.5.
    assert merge_close_spots(frames, y, x, score, 1.5).tolist() == [True] * 5
    # A missing score counts as the lowest.
    score_nan = np.array([np.nan, 0.1, np.nan, 0.1, 0.2])
    assert merge_close_spots(frames, y, x, score_nan, 2.0).tolist() == [
        False, True, False, True, True,
    ]


def _bind(table: pd.DataFrame, **kwargs):
    return cli._bind_external_detections(
        table,
        shape_yx=(64, 64),
        source_n_frames=2,
        analysed_source_frames=[0, 1],
        **kwargs,
    )


def test_binding_merges_by_score_then_intensity_then_brightness():
    table = pd.DataFrame({
        "frame": [0, 0, 1],
        "y_px": [20.0, 20.0, 20.0],
        "x_px": [20.0, 21.0, 20.0],
        "score": [0.3, 0.8, 0.5],
        "intensity": [9.0, 1.0, 5.0],
    })
    bound, record = _bind(table, merge_spots_px=2.0)
    assert bound["x_px"].tolist() == [21.0, 20.0]
    assert bound["det_id"].tolist() == [1, 2]
    assert record["merge_spots"] == {
        "within_px": 2.0, "n_supplied": 3, "n_merged": 1, "n_kept": 2,
        "kept_by": "highest score",
        "caution": "merging can join two real comets closer than 2 px",
    }
    assert "score" in record["columns_used"]
    assert "score" not in record["ignored_columns"]

    bound, record = _bind(table.drop(columns="score"), merge_spots_px=2.0)
    assert bound["x_px"].tolist() == [20.0, 20.0]
    assert record["merge_spots"]["kept_by"] == "highest intensity"

    movie = np.zeros((2, 64, 64))
    movie[0, 20, 21] = 7.0
    bare = table.drop(columns=["score", "intensity"])
    bound, record = _bind(bare, merge_spots_px=2.0, frames=movie)
    assert bound["x_px"].tolist() == [21.0, 20.0]
    assert record["merge_spots"]["kept_by"] == "brightest pixel"

    # Off by default: nothing merged, nothing recorded.
    bound, record = _bind(table)
    assert len(bound) == 3 and "merge_spots" not in record


@pytest.fixture(scope="module")
def easy_movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    return movie


def test_doubled_spots_merge_back_to_one_per_comet(easy_movie):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        own = cli.track(easy_movie, run_qc=False, run_dynamics=False)
        spots = own.detections[["frame", "y_px", "x_px"]].copy()
        spots["score"] = 0.9
        # A second, weaker mark one pixel down each comet's tail.
        tail = spots.copy()
        tail["x_px"] = np.clip(tail["x_px"] + 1.0, 0, easy_movie.shape_yx[1] - 0.5)
        tail["score"] = 0.4
        doubled = pd.concat([spots, tail], ignore_index=True)
        detector = {"name": "doubler"}
        merged = cli.track(
            easy_movie, detections=doubled, detector=detector,
            merge_spots_px=2.0, run_qc=False, run_dynamics=False,
        )
        single = cli.track(
            easy_movie, detections=spots, detector=detector,
            run_qc=False, run_dynamics=False,
        )
    record = merged.params["detect"]["merge_spots"]
    assert record["n_merged"] == len(tail)
    assert record["n_kept"] == len(spots)
    kept = merged.detections[["frame", "y_px", "x_px"]].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        kept, single.detections[["frame", "y_px", "x_px"]].reset_index(drop=True)
    )
    assert len(merged.track_stats) == len(single.track_stats)


def test_merging_needs_supplied_spots_and_a_sensible_distance(easy_movie):
    with pytest.raises(ValueError, match="merge_spots_px= merges supplied spots"):
        cli.track(easy_movie, merge_spots_px=2.0)
    spots = pd.DataFrame({"frame": [0], "y_px": [5.0], "x_px": [5.0]})
    for bad in (0, -1.0, float("nan"), 50.0, True):
        with pytest.raises(ValueError, match="merge_spots_px must be"):
            cli.track(
                easy_movie, detections=spots, detector={"name": "one"},
                merge_spots_px=bad,
            )
    parser = cli._build_parser()
    args = parser.parse_args(["track", "movie.npy", "--merge-spots-px", "3"])
    with pytest.raises(ValueError, match="--merge-spots-px describes --detections"):
        cli._track_arguments(args)
    args = parser.parse_args([
        "track", "movie.npy", "--detections", "spots.csv", "--detector-name",
        "spotiflow", "--merge-spots-px", "3",
    ])
    assert cli._track_arguments(args)["merge_spots_px"] == 3.0


def test_spots_outside_the_roi_do_not_merge_away_spots_inside_it():
    # Each slow comet just inside the region has a more
    # confident twin 2.5 px away just outside it. Merging first kept the
    # twin, the region step then dropped it, and 16 slow tracks vanished:
    # a true 10.8 µm/min read 18.0.
    n, height, width = 10, 118, 705
    rng = np.random.default_rng(902)
    movie = (30 + rng.normal(0, 0.4, (n, height, width))).astype("float32")
    rows = []
    for t in range(n):
        for k in range(16):
            x = 36 + 41 * k + (1 if k < 8 else -1) * 1.8 * t
            rows.extend([(t, 21, x, 0.3), (t, 18.5, x, 0.9)])
        for k in range(14):
            x = 62 + 93 * (k % 7) + (1 if k % 2 == 0 else -1) * 3 * t
            rows.append((t, 53 + 35 * (k // 7), x, 0.7))
    for t, y, x, _ in rows:
        iy, ix = round(y), round(x)
        gy, gx = np.ogrid[iy - 4:iy + 5, ix - 4:ix + 5]
        movie[t, iy - 4:iy + 5, ix - 4:ix + 5] += 35 * np.exp(
            -((gy - y) ** 2 + (gx - x) ** 2) / 1.1
        )
    table = pd.DataFrame(rows, columns=["frame", "y_px", "x_px", "score"])
    results = []
    for extra in ({}, {"merge_spots_px": 3.0}):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            results.append(cli.track(
                movie, axes="TYX", pixel_size_um=0.1, frame_interval_s=1,
                detections=table, detector={"name": "reviewer"},
                background="none", max_distance_px=4.0, roi=(20, 1, 113, 704),
                min_displacement_um=0.1, _settings_search=False, **extra,
            ))
    plain, merged = results
    assert merged.n_tracks == plain.n_tracks == 30
    assert merged.summary["growth_rate_um_min"]["median"] == pytest.approx(10.8, abs=0.2)
    record = merged.params["detect"]["merge_spots"]
    assert record["n_merged"] == 0
    assert record["n_outside_roi_not_merged"] == 160


def test_two_spots_at_one_position_merge_when_merging_is_on():
    # A detector that marks one comet twice at the same
    # position was refused before the merge could join the two.
    duplicate = pd.DataFrame({
        "frame": [0, 0], "y_px": [14.0, 14.0], "x_px": [9.0, 9.0], "score": [0.3, 0.9],
    })
    with pytest.raises(ValueError, match="row 1 repeats the frame, y_px and x_px of row 0"):
        _bind(duplicate)
    bound, record = _bind(duplicate, merge_spots_px=2.0)
    assert bound["det_id"].tolist() == [1]
    assert bound["score"].tolist() == [0.9]
    assert record["merge_spots"]["n_merged"] == 1

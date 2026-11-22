"""Use ``counts_for_growth_rate`` to select the same population in summaries, plots,
tables and exports. Control cell 4 has a reported 19.8 µm/min from 1,224 growth
segments.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mtrack import table as table_mod
from mtrack.dynamics import compute_summary, segment_tracks
from mtrack.link import track_statistics
from mtrack.types import SEGMENT_COLUMNS

from test_curation import _straight_result  # noqa: E402 - shared fixture, same directory

N_TRACKS = 40
COUNTS_FOR_GROWTH_RATE = "counts_for_growth_rate"


def _result_with_a_short_fast_piece():
    result = _straight_result(n_tracks=N_TRACKS, n_frames=12)
    attrs = segment_tracks(result.points, result.calib, comet_mode=True).attrs
    rows = []
    for tid in range(N_TRACKS):
        speed = 9.0 + 0.05 * tid
        if tid == N_TRACKS - 1:
            # Frames 1, 2 and 4 interpolated: the first piece has 3 real
            # detections and the fast speed of a gap bridged across.
            rows.append([tid, 0, "growth", 0, 5, 10.0, 5.2, 31.0, 0.99])
            rows.append([tid, 1, "growth", 6, 11, 10.0, 1.6, speed, 0.99])
        else:
            rows.append([tid, 0, "growth", 0, 11, 22.0, 3.3, speed, 0.99])
    segments = pd.DataFrame(rows, columns=list(SEGMENT_COLUMNS))
    segments.attrs = dict(attrs)
    gap = (result.points["track_id"] == N_TRACKS - 1) & result.points["frame"].isin([1, 2, 4])
    result.points.loc[gap, "gap"] = True
    result.points.loc[gap, "det_id"] = -1
    result.track_stats = track_statistics(result.points, result.calib)
    result.segments = segments
    result.summary.update(
        compute_summary(result.points, result.track_stats, segments, result.calib,
                        comet_mode=True, n_frames=12)
    )
    return result


def test_summary_writes_the_population_it_counts():
    result = _result_with_a_short_fast_piece()
    rate = result.summary["growth_rate_um_min"]
    assert COUNTS_FOR_GROWTH_RATE in result.segments.columns
    counted = result.segments[result.segments[COUNTS_FOR_GROWTH_RATE].astype(bool)]
    assert len(counted) == rate["n"] == N_TRACKS
    assert float(np.median(counted["speed_um_min"])) == rate["median"]
    # The short piece stays in the result, marked as not counting.
    short = result.segments[result.segments["speed_um_min"] == 31.0]
    assert len(short) == 1 and not bool(short[COUNTS_FOR_GROWTH_RATE].iloc[0])


def test_table_states_the_summary_rate_and_count(monkeypatch):
    result = _result_with_a_short_fast_piece()
    usable = {"status": "usable", "blocking": [], "caveats": []}
    monkeypatch.setattr(table_mod, "trust_for_result",
                        lambda _r: {"growth_rate": usable, "event_rates": usable})
    movie = table_mod.stats_table([result])["movies"][0]
    rate = result.summary["growth_rate_um_min"]
    assert movie["n_segments"] == rate["n"]
    assert movie["growth_median_um_min"] == round(rate["median"], 6)


def test_table_flags_a_result_saved_before_the_flag(monkeypatch):
    result = _result_with_a_short_fast_piece()
    rate = result.summary["growth_rate_um_min"]
    result.segments = result.segments.drop(columns=[COUNTS_FOR_GROWTH_RATE])
    usable = {"status": "usable", "blocking": [], "caveats": []}
    monkeypatch.setattr(table_mod, "trust_for_result",
                        lambda _r: {"growth_rate": usable, "event_rates": usable})
    movie = table_mod.stats_table([result])["movies"][0]
    assert movie["n_segments"] == rate["n"]


def test_the_flag_survives_a_save_and_the_segments_csv(tmp_path):
    from mtrack.io import read_result, write_csv, write_result

    result = _result_with_a_short_fast_piece()
    path = tmp_path / "r.json"
    write_result(result, path)
    back = read_result(path)
    assert COUNTS_FOR_GROWTH_RATE in back.segments.columns
    assert int(back.segments[COUNTS_FOR_GROWTH_RATE].sum()) == result.summary["growth_rate_um_min"]["n"]
    write_csv(back, tmp_path / "t")
    lines = [l for l in (tmp_path / "t_segments.csv").read_text().splitlines() if not l.startswith("#")]
    header = lines[0].split(",")
    flags = [row.split(",")[header.index(COUNTS_FOR_GROWTH_RATE)] for row in lines[1:]]
    assert flags.count("True") == result.summary["growth_rate_um_min"]["n"]
    assert flags.count("False") == 1


def _with_recorded_dynamics():
    result = _result_with_a_short_fast_piece()
    result.params["dynamics"] = dict(result.segments.attrs["mtrack_dynamics"])
    return result


def test_a_region_over_the_whole_field_states_the_summary_rate():
    from mtrack.regions import assign_regions

    result = _with_recorded_dynamics()
    labels = np.ones((result.source.height_px, result.source.width_px), dtype=np.int32)
    region = assign_regions(result, labels)["regions"][0]
    rate = result.summary["growth_rate_um_min"]
    assert region["growth_rate_um_min"]["n"] == rate["n"]
    assert region["growth_rate_um_min"]["median"] == rate["median"]


def test_curation_returns_the_flags_of_its_own_summary():
    from mtrack import curation
    from test_curation import _log

    result = _with_recorded_dynamics()
    curated = curation.apply_curation(result, _log({"op": "reject_track", "track_id": 0}, result=result))
    rate = curated.summary["growth_rate_um_min"]
    flags = curated.segments[COUNTS_FOR_GROWTH_RATE].astype(bool)
    assert int(flags.sum()) == rate["n"] == N_TRACKS - 1
    assert not flags[curated.segments["track_id"] == 0].any()


def test_a_document_saved_before_the_flag_gets_the_summary_population(tmp_path, monkeypatch):
    import json

    from mtrack.io import write_result

    result = _result_with_a_short_fast_piece()
    path = tmp_path / "r.json"
    write_result(result, path)
    doc = json.loads(path.read_text())
    for track in doc["tracks"]:
        for segment in track.get("segments") or []:
            segment.pop(COUNTS_FOR_GROWTH_RATE, None)
    usable = {"status": "usable", "blocking": [], "caveats": []}
    monkeypatch.setattr(table_mod, "trust_for_result",
                        lambda _r: {"growth_rate": usable, "event_rates": usable})
    movie = table_mod.stats_table([doc])["movies"][0]
    assert movie["n_segments"] == result.summary["growth_rate_um_min"]["n"]

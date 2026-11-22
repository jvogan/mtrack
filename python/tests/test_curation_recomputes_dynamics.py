"""Curation completes dynamics without changing untouched stored fits."""

from __future__ import annotations

import copy
import inspect
import json

import numpy as np
import pandas as pd
import pytest

from mtrack import cli, curation, dynamics, synth
from mtrack.io import read_result, result_to_dict, write_result
from mtrack.link import track_statistics
from mtrack.types import POINT_COLUMNS, Result


def _fit(points, source, calib, **settings):
    segments = dynamics.segment_tracks(points, calib, **settings)
    result = Result(
        source=source, calib=calib, points=points,
        track_stats=track_statistics(points, calib), segments=segments,
        params={"dynamics": copy.deepcopy(segments.attrs["mtrack_dynamics"]),
                "link": {"max_gap_frames": 2, "min_track_length_frames": 4},
                "measurement_contract": {"dynamics_status": "measured"}},
        detections_present=False,
    )
    result.summary = _summary(result, segments)
    return result


def _summary(result, segments):
    return dynamics.compute_summary(
        result.points, result.track_stats, segments, result.calib,
        n_frames=result.source.n_frames,
        shape_yx=(result.source.height_px, result.source.width_px),
        n_detections=None, min_track_length_frames=4, max_gap_frames=2,
    )


def _fresh(result):
    # Independent oracle: replay every recorded argument, including the realised
    # pooled noise, rather than relying on today's defaults or curation helpers.
    record = result.params["dynamics"]
    keys = set(inspect.signature(dynamics.segment_tracks).parameters) - {"points", "calib"}
    settings = {key: record[key] for key in keys}
    segments = dynamics.segment_tracks(result.points, result.calib, **settings)
    segments.attrs["mtrack_dynamics"]["noise_sigma_source"] = record["noise_sigma_source"]
    if "counts_for_growth_rate" in result.segments.columns:
        # The result carries the summary's growth-rate flag; the oracle
        # adds it by the summary's own rule, so the comparison stays exact.
        dynamics.mark_growth_rate_segments(segments, result.points, result.summary)
    return segments


def _edit(result, operations):
    log = curation.new_curation(result, curator="Reviewer")
    return curation.add_operations(result, log, operations).document if operations else log


@pytest.mark.parametrize("preset", list(synth.PRESETS))
@pytest.mark.parametrize("comet_mode", [True, False])
def test_presets_keep_untouched_segments_and_recompute_the_edited_population(preset, comet_mode):
    truth = synth.simulate_tracks_only(synth.preset_params(preset), n_frames=40)
    points = truth.points[list(POINT_COLUMNS)].copy()
    points = points[
        points.y_px.between(0, truth.source.height_px - 1)
        & points.x_px.between(0, truth.source.width_px - 1)
    ].reset_index(drop=True)
    points["det_id"] = np.arange(len(points))
    base = _fit(points, truth.source, truth.calib, comet_mode=comet_mode,
                noise_sigma_um=0.037, penalty_scale=3.1, min_segment_frames=4,
                min_displacement_um=0.23, smooth_window_frames=7,
                n_sigma_pause=2.7, max_internal_gap_frames=2)
    original = result_to_dict(base)
    empty = curation.apply_curation(base, _edit(base, []))
    pd.testing.assert_frame_equal(empty.segments, base.segments, check_exact=True)
    tid, group = next((int(tid), g) for tid, g in points.groupby("track_id") if len(g) >= 12)
    new_id = int(points.track_id.max()) + 1
    split = curation.apply_curation(base, _edit(base, [{
        "op": "split_track", "track_id": tid,
        "at_frame": int(group.frame.iloc[len(group) // 2]), "new_track_id": new_id,
    }]))
    untouched = base.segments[base.segments.track_id != tid].reset_index(drop=True)
    actual = split.segments[~split.segments.track_id.isin([tid, new_id])].reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, untouched, check_exact=True)
    fresh = _fresh(split)
    pd.testing.assert_frame_equal(
        split.segments.sort_values(["track_id", "segment_index"]).reset_index(drop=True),
        fresh, check_exact=True,
    )
    expected = _summary(split, fresh)
    for key, value in expected.items():
        assert split.summary[key] == value, key
    provenance = split.params["curation"]["dynamics_provenance"]
    assert provenance["recomputed_track_ids"] == [tid, new_id]
    assert provenance["n_hand_placed_points"] == 0
    assert result_to_dict(base) == original
    assert split.summary["growth_rate_um_min"] is not None
    assert split.qc["trust"]["growth_rate"]["status"] != "not_measured"
    assert "not measured" not in split.qc["trust"]["growth_rate"]["line"]
    assert "re-run dynamics" not in split.qc["verdict"]
    for quantity in ("growth_rate", "event_rates"):
        reasons = split.qc["trust"][quantity]["caveats"]
        note = [r for r in reasons if r["code"] == "human_curated"]
        assert len(note) == 1
        assert "2 edited tracks" in note[0]["reason"]
        assert "0 hand-placed points" in note[0]["reason"]


def _population():
    truth = synth.simulate_tracks_only(
        n_frames=24, n_microtubules=40, burn_in_s=60, seed=91,
        catastrophe_freq_per_min=0, pause_freq_per_min=0,
        growth_rate_um_min=12, growth_rate_sd_um_min=0,
        max_length_um=1000, boundary_catastrophe=False, gt_position="tip",
        height_px=4096, width_px=4096, seed_margin_px=1000,
    )
    points = truth.points[list(POINT_COLUMNS)].copy()
    points["det_id"] = np.arange(len(points))
    return truth, points


def test_splitting_false_links_at_real_reversals_recovers_known_growth_and_events():
    truth, points = _population()
    # Two growing populations: 12 µm/min before frame 12, 30 µm/min in
    # the opposite direction afterwards. Incorrect identity joins turn their
    # meeting into a growth-to-shrink event on every track.
    for _, group in points.groupby("track_id"):
        start = group[["y_px", "x_px"]].iloc[0].to_numpy()
        step = group[["y_px", "x_px"]].iloc[1].to_numpy() - start
        frames = group.frame.to_numpy()
        distance = np.where(frames < 12, frames, 11 - 2.5 * (frames - 11))
        points.loc[group.index, ["y_px", "x_px"]] = start + distance[:, None] * step
    base = _fit(points, truth.source, truth.calib, comet_mode=False, noise_sigma_um=0.02)
    operations = [{"op": "split_track", "track_id": tid, "at_frame": 12,
                   "new_track_id": tid + 40} for tid in range(40)]
    curated = curation.apply_curation(base, _edit(base, operations))
    assert base.summary["catastrophe_freq_per_min"]["point"] > 0
    assert curated.summary["catastrophe_freq_per_min"]["point"] == 0
    assert base.summary["growth_rate_um_min"]["mean"] < 21
    assert curated.summary["growth_rate_um_min"]["mean"] == pytest.approx(21)


def test_merging_fragments_removes_false_comet_disappearances():
    truth, points = _population()
    # Each true comet grows to the last movie frame. Artificial fragments
    # halfway through the movie invent 40 disappearances.
    points.loc[points.frame >= 12, "track_id"] += 40
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    operations = [{"op": "merge_tracks", "track_id": tid, "from_track_id": tid + 40}
                  for tid in range(40)]
    curated = curation.apply_curation(base, _edit(base, operations))
    assert base.summary["catastrophe_freq_per_min"]["upper"] > 0
    assert curated.summary["catastrophe_freq_per_min"]["upper"] == 0
    assert curated.summary["growth_rate_um_min"]["median"] == pytest.approx(12)
    assert curated.summary["growth_rate_um_min"]["n_tracks_contributing"] == 40


@pytest.mark.parametrize("operation", [
    {"op": "move_point", "track_id": 0, "frame": 5, "y_px": 20, "x_px": 30},
    {"op": "delete_point", "track_id": 0, "frame": 5},
    {"op": "new_track", "new_track_id": 40, "frame": 5, "y_px": 20, "x_px": 30},
])
def test_point_edits_recompute_and_count_surviving_manual_points(operation):
    truth, points = _population()
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    if operation["op"] == "new_track":
        operations = [operation] + [{"op": "add_point", "track_id": 40, "frame": f,
                                    "y_px": 20, "x_px": 30 + 2 * (f - 5)} for f in range(6, 12)]
        expected_hand = 7
    else:
        operations = [operation]
        expected_hand = int(operation["op"] == "move_point")
    curated = curation.apply_curation(base, _edit(base, operations))
    fresh = _fresh(curated)
    assert curated.summary["growth_rate_um_min"] == _summary(curated, fresh)["growth_rate_um_min"]
    assert curated.params["curation"]["dynamics_provenance"]["n_hand_placed_points"] == expected_hand


@pytest.mark.parametrize("missing", ["method", "penalty_scale", "noise_sigma_um", "min_segment_frames", "comet_mode"])
def test_missing_recorded_setting_withholds_with_one_explanation(missing, tmp_path, capsys):
    truth, points = _population()
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    del base.params["dynamics"][missing]
    base.segments.attrs = {}
    source = write_result(base, tmp_path / "source.json")
    base = read_result(source)
    log = _edit(base, [{"op": "split_track", "track_id": 0, "at_frame": 12}])
    log_path = curation.write_curation(log, tmp_path / "edit.json")
    curated = curation.apply_curation(base, log)
    assert curated.segments.empty
    assert curated.summary["growth_rate_um_min"] is None
    reason = curated.summary["dynamics"]["reason"]
    assert missing in curated.params["curation"]["dynamics_provenance"]["reason"]
    assert cli.main(["apply-curation", str(source), str(log_path)]) == 0
    printed = " ".join(capsys.readouterr().out.split())
    assert printed.count(reason[0].lower() + reason[1:].rstrip(".")) == 1


def test_cli_geometry_edit_writes_the_measured_result(tmp_path, capsys):
    movie, _ = synth.simulate_preset("realistic_tirf")
    base = cli.track(movie, compute_hash=False)
    source = write_result(base, tmp_path / "source.json")
    base = read_result(source)
    log = _edit(base, [{"op": "reject_track", "track_id": 5},
                       {"op": "split_track", "track_id": 3, "at_frame": 4}])
    log_path = curation.write_curation(log, tmp_path / "edit.json")
    target = tmp_path / "curated.json"
    assert cli.main(["apply-curation", str(source), str(log_path), "-o", str(target)]) == 0
    printed = capsys.readouterr().out
    result = json.loads(target.read_text())
    assert result["summary"]["growth_rate_um_min"] is not None
    # The CLI writes what an in-process replay of the same log measures. The
    # rejected track's growth segment leaves the median (it moved 14.298 ->
    # 14.277 on this movie once rates counted segments of the track minimum).
    replayed = curation.apply_curation(base, log)
    assert result["summary"]["growth_rate_um_min"]["median"] == pytest.approx(
        replayed.summary["growth_rate_um_min"]["median"], rel=1e-6
    )
    assert result["summary"]["growth_rate_um_min"]["n"] == (
        replayed.summary["growth_rate_um_min"]["n"]
    )
    assert result["params"]["measurement_contract"]["dynamics_status"] == "measured"
    assert "not measured" not in printed.lower()
    assert "re-run dynamics" not in printed


@pytest.mark.parametrize("drop_rejected", [False, True])
def test_recomputed_summary_and_diagnostics_use_only_accepted_tracks(drop_rejected):
    truth, points = _population()
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    log = _edit(base, [
        {"op": "split_track", "track_id": 0, "at_frame": 12},
        {"op": "reject_track", "track_id": 1},
    ])
    curated = curation.apply_curation(base, log, drop_rejected=drop_rejected)
    accepted = copy.deepcopy(curated)
    accepted.points = accepted.points[accepted.points.track_id != 1]
    accepted.track_stats = accepted.track_stats[accepted.track_stats.track_id != 1]
    expected = _summary(accepted, _fresh(accepted))
    for key, value in expected.items():
        assert curated.summary[key] == value, key


@pytest.mark.parametrize("method", ["changepoint", "velocity"])
def test_nondefault_settings_and_trajectory_noise_replay_exactly(method):
    truth, points = _population()
    base = _fit(
        points, truth.source, truth.calib, method=method, comet_mode=False,
        projection="net", orient="max_excursion", growth_direction_yx=[1.0, 0.3],
        pause_speed_um_min=0.8, n_sigma_pause=1.4, min_displacement_um=0.2,
        min_segment_frames=5, min_track_frames=6, max_internal_gap_frames=1,
        penalty_scale=4.3, max_segments=2, smooth_window_frames=3,
        merge_slope_tol_um_min=0.17, exclude_gap_points=False, refine_breakpoints=False,
    )
    curated = curation.apply_curation(base, _edit(base, [{
        "op": "split_track", "track_id": 0, "at_frame": 12,
    }]))
    assert curated.params["dynamics"]["noise_sigma_source"] == "estimated_from_trajectory"
    pd.testing.assert_frame_equal(curated.segments, _fresh(curated), check_exact=True)


def test_add_then_delete_a_manual_point_counts_surviving_points():
    truth, points = _population()
    points = points[~((points.track_id == 0) & (points.frame == 5))]
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    log = _edit(base, [
        {"op": "add_point", "track_id": 0, "frame": 5, "y_px": 1000, "x_px": 1000},
        {"op": "delete_point", "track_id": 0, "frame": 5},
    ])
    curated = curation.apply_curation(base, log)
    # The final observations equal the source, so the inverse operations need
    # no dynamics replay and keep its stored fit, even with an incomplete record.
    pd.testing.assert_frame_equal(curated.segments, base.segments, check_exact=True)
    assert "dynamics_provenance" not in curated.params["curation"]
    assert curated.summary["growth_rate_um_min"] is not None


def test_split_then_merge_keeps_even_a_legacy_stored_fit_exactly():
    truth, points = _population()
    base = _fit(points, truth.source, truth.calib, comet_mode=True, noise_sigma_um=0.02)
    base.segments.loc[base.segments.track_id == 0, "speed_um_min"] = 12.123456789
    del base.params["dynamics"]["penalty_scale"]
    base.segments.attrs["mtrack_dynamics"].pop("penalty_scale")
    log = _edit(base, [
        {"op": "split_track", "track_id": 0, "at_frame": 12, "new_track_id": 40},
        {"op": "merge_tracks", "track_id": 0, "from_track_id": 40},
    ])
    curated = curation.apply_curation(base, log)
    pd.testing.assert_frame_equal(curated.segments, base.segments, check_exact=True)

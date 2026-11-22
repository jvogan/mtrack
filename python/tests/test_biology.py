"""mtrack.biology on inputs whose answers are known by construction."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from mtrack import biology
from mtrack.types import Calibration, Result, SourceMeta

H, W, N = 128, 256, 30
PX, DT = 0.1, 2.0
BODY = (64, 40)


def _neuron_mask() -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    soma = np.hypot(yy - BODY[0], xx - BODY[1]) <= 20
    process = (np.abs(yy - 64) <= 3) & (xx >= 40) & (xx <= 250)
    return soma | process


def _result(tracks: list[dict], summary: dict | None = None) -> Result:
    """Each track: id, y0, x0, vy, vx (px/frame), start, end, kind segments."""
    pts, segs = [], []
    for t in tracks:
        for f in range(t["start"], t["end"] + 1):
            k = f - t["start"]
            pts.append({"track_id": t["id"], "frame": f, "y_px": t["y0"] + t["vy"] * k,
                        "x_px": t["x0"] + t["vx"] * k, "det_id": len(pts), "gap": False})
        frames = t["end"] - t["start"]
        dist_um = float(np.hypot(t["vy"], t["vx"])) * frames * PX
        segs.append({"track_id": t["id"], "segment_index": 0, "kind": "growth",
                     "start_frame": t["start"], "end_frame": t["end"],
                     "duration_s": frames * DT, "length_um": dist_um,
                     "speed_um_min": t.get("speed", dist_um / (frames * DT) * 60.0), "r2": 1.0})
    src = SourceMeta(filename="planted.tif", n_frames=N, height_px=H, width_px=W)
    cal = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user")
    # Every tracked point was a detection, as in a stored result.
    det = pd.DataFrame([{"frame": p["frame"], "id": p["det_id"], "y_px": p["y_px"], "x_px": p["x_px"]}
                        for p in pts])
    return Result(source=src, calib=cal, points=pd.DataFrame(pts), segments=pd.DataFrame(segs),
                  detections=det,
                  summary=summary or {"min_track_length_frames": 5, "dynamics": {"comet_mode": True}})


def _process_tracks() -> list[dict]:
    # Six comets grow away from the cell body along the process, two towards it,
    # one runs across it; all start after frame 0 and end before the last frame.
    tracks = []
    for i in range(6):
        tracks.append({"id": i, "y0": 64.0, "x0": 90.0 + 20 * i, "vy": 0.0, "vx": 2.0, "start": 2 + i, "end": 12 + i})
    for i in range(2):
        tracks.append({"id": 6 + i, "y0": 64.0, "x0": 220.0 - 10 * i, "vy": 0.0, "vx": -2.0, "start": 3, "end": 10})
    tracks.append({"id": 8, "y0": 62.0, "x0": 150.0, "vy": 0.5, "vx": 0.0, "start": 4, "end": 9})
    return tracks


def test_direction_lifetime_length_density_and_appearance_on_a_planted_neuron():
    mask = _neuron_mask()
    doc = biology.measure(_result(_process_tracks()), cell_mask=mask, n_boot=200)
    m = doc["measurements"]
    away = m["growth_away_from_body"]
    assert doc["cell_body"]["found"] and doc["cell_body"]["has_processes"]
    assert abs(doc["cell_body"]["centre_yx"][0] - BODY[0]) <= 1 and abs(doc["cell_body"]["centre_yx"][1] - BODY[1]) <= 1
    assert (away["n_away"], away["n_towards"], away["n_across"]) == (6, 2, 1)
    assert away["value"] == pytest.approx(75.0)
    # Lifetime and length: 6 segments of 10 intervals, 2 of 7, 1 of 5 -> median 10 intervals.
    assert m["growth_lifetime"]["value"] == pytest.approx(10 * DT)
    assert m["growth_lifetime"]["n"]["censored"] == 0
    assert m["growth_length"]["value"] == pytest.approx(10 * 2.0 * PX)
    # Density: the per-frame count of detections over the cell area, in comets per
    # 100 µm², over every frame.
    area = mask.sum() * PX * PX
    counts = np.zeros(N)
    for t in _process_tracks():
        counts[t["start"]:t["end"] + 1] += 1
    expected = np.median(counts) / area * 100
    assert m["comet_density"]["value"] == pytest.approx(expected)
    # Appearance: all nine tracks start in frames 1..25, inside the outline.
    # New comets start after the lifetimes' censoring window, as the lifetimes do.
    gap = m["growth_lifetime"]["censoring_window_frames"]
    window_min = (N - 5 - gap) * DT / 60
    new = sum(1 for t in _process_tracks() if t["start"] > gap)
    assert m["appearance_rate"]["n"]["new_tracks"] == new
    assert m["appearance_rate"]["value"] == pytest.approx(new / (area * window_min) * 100)
    lo, hi = m["appearance_rate"]["ci95"]
    assert lo < m["appearance_rate"]["value"] < hi


def test_segments_touching_the_movie_ends_are_censored():
    tracks = _process_tracks()
    tracks.append({"id": 20, "y0": 64.0, "x0": 100.0, "vy": 0.0, "vx": 1.0, "start": 0, "end": 20})
    tracks.append({"id": 21, "y0": 64.0, "x0": 100.0, "vy": 0.0, "vx": 1.0, "start": 15, "end": N - 1})
    m = biology.measure(_result(tracks), cell_mask=_neuron_mask(), n_boot=200)["measurements"]
    assert m["growth_lifetime"]["n"]["censored"] == 2
    assert m["growth_lifetime"]["n"]["segments"] == 9
    assert m["growth_speed"]["n"]["segments"] == 11


def test_growth_speed_reads_the_stored_segments_and_resamples_tracks():
    tracks = _process_tracks()
    speeds = [10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 30.0, 40.0, 50.0]
    for t, v in zip(tracks, speeds):
        t["speed"] = v
    m = biology.measure(_result(tracks), n_boot=300)["measurements"]
    assert m["growth_speed"]["value"] == pytest.approx(18.0)
    assert m["growth_speed"]["n"] == {"segments": 9, "tracks": 9, "fields": 1}
    lo, hi = m["growth_speed"]["ci95"]
    assert lo <= 18.0 <= hi and lo >= 10.0 and hi <= 50.0


def test_body_against_processes_needs_enough_segments_on_both_sides():
    """A median from a handful of segments is not printed as a speed."""
    from mtrack.trust import GROWTH_MIN_SEGMENTS

    mask = _neuron_mask()
    # Nine segments in the process, none in the cell body: no comparison.
    doc = biology.measure(_result(_process_tracks()), cell_mask=mask, n_boot=50)
    entry = doc["measurements"]["speed_by_region"]
    assert entry["value"] is None
    assert entry["not_measurable"] == (
        f"under {GROWTH_MIN_SEGMENTS} growth segments in the cell body or in the processes")
    assert entry["n"] == {"segments_body": 0, "segments_processes": 9}
    text = biology.format_table(doc)
    assert not any(line.startswith("Speed in cell body vs processes") for line in text.splitlines())
    assert f"speed in cell body vs processes, because under {GROWTH_MIN_SEGMENTS} growth segments" in text
    # Enough on both sides: the row prints both medians.
    tracks = []
    for i in range(GROWTH_MIN_SEGMENTS):
        tracks.append({"id": i, "y0": 64.0, "x0": 90.0 + 8 * i, "vy": 0.0, "vx": 2.0,
                       "start": 2, "end": 12})
        tracks.append({"id": 100 + i, "y0": BODY[0] - 10.0 + 1.5 * i, "x0": BODY[1] - 5.0,
                       "vy": 0.0, "vx": 1.0, "start": 2, "end": 10})
    doc = biology.measure(_result(tracks), cell_mask=mask, n_boot=50)
    entry = doc["measurements"]["speed_by_region"]
    assert entry["n"] == {"segments_body": GROWTH_MIN_SEGMENTS,
                          "segments_processes": GROWTH_MIN_SEGMENTS}
    assert entry["value"] is not None and entry["not_measurable"] is None
    assert any(line.startswith("Speed in cell body vs processes")
               for line in biology.format_table(doc).splitlines())


def test_without_a_movie_per_area_and_cell_body_values_say_why():
    doc = biology.measure(_result(_process_tracks()), n_boot=50)
    m = doc["measurements"]
    for key in ("comet_density", "appearance_rate", "growth_away_from_body"):
        assert m[key]["value"] is None
        assert "movie" in m[key]["not_measurable"]
    text = biology.format_table(doc)
    first_row = text.splitlines()[2]
    assert first_row.startswith("Growth speed")
    assert "Not measurable:" in text and "because the cell outline needs the movie" in text


def test_compact_cell_has_no_processes_and_a_field_filling_cell_has_no_body():
    yy, xx = np.mgrid[0:H, 0:W]
    disk = np.hypot(yy - 64, xx - 128) <= 40
    body = biology.find_cell_body(disk, PX)
    assert body["found"] and not body["has_processes"]
    full = biology.find_cell_body(np.ones((H, W), bool), PX)
    assert not full["found"] and "fills" in full["reason"]


def test_cell_mask_from_movie_outlines_a_planted_cell():
    from scipy import ndimage as ndi

    rng = np.random.default_rng(1)
    mask = _neuron_mask()
    frames = 100 + 60 * mask[None].astype(float) + rng.normal(0, 5, (8, H, W))
    frames = np.stack([ndi.gaussian_filter(f, 0.5) for f in frames])
    found, info = biology.cell_mask_from_movie(frames, 0.5)
    overlap = (found & mask).sum() / (found | mask).sum()
    assert overlap > 0.75, info
    assert 0.9 < found.sum() / mask.sum() < 1.3


def test_poisson_interval_matches_known_values():
    lo, hi = biology._poisson_ci(10)
    assert lo == pytest.approx(4.795, abs=1e-3) and hi == pytest.approx(18.390, abs=1e-3)
    assert biology._poisson_ci(0)[0] == 0.0


def test_disappearance_is_the_stored_estimate_with_a_poisson_interval():
    summary = {"min_track_length_frames": 5, "dynamics": {"comet_mode": True, "catastrophe": {
        "n_events_upper": 40, "growth_time_min": 20.0, "n_events_lower": 5, "growth_time_lower_min": 21.0,
        "freq_per_min": {"upper": 2.0, "lower": 5 / 21.0, "excluding_border_terminations": 1.9}}}}
    m = biology.measure(_result(_process_tracks(), summary), n_boot=50)["measurements"]
    e = m["comet_disappearance"]
    assert e["value"] == 2.0
    lo, hi = biology._poisson_ci(40)
    assert e["ci95"] == pytest.approx([lo / 20.0, hi / 20.0])
    # The stored count includes endings at the image edge; the definition says so.
    assert e["excluding_image_edge_endings"] == 1.9
    assert "endings at the image edge are counted" in e["definition"]


def test_summary_figure_has_biology_titles_only(tmp_path):
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    titles: list[str] = []
    real_savefig = plt.Figure.savefig

    def spy(fig, *args, **kwargs):
        titles.extend(ax.get_title(loc="left") for ax in fig.axes)
        return real_savefig(fig, *args, **kwargs)

    plt.Figure.savefig = spy
    try:
        out = biology.summary_figure(doc, tmp_path / "fig.png")
    finally:
        plt.Figure.savefig = real_savefig
    assert out.stat().st_size > 10_000
    assert len({t for t in titles if t}) == 6  # PNG and SVG draw the same six titles
    joined = " ".join(titles).lower()
    for word in ("threshold", "linking", " px", "setting", "usable"):
        assert word not in joined
    assert "75% grow away from the cell body" in joined


def test_robustness_is_one_sentence():
    line = biology.robustness_line({"threshold_spread": {"percent_of_reference": 2.6},
                                    "spread": {"percent_of_reference": None}})
    assert line == "Growth speed stable within 2.6% across detection thresholds (details on request)."
    assert biology.robustness_line(None) is None


def test_tracked_movie_keeps_the_stored_growth_rate_and_disappearance_rate():
    from mtrack import synth
    from mtrack.cli import track

    movie, _gt = synth.simulate(n_frames=40, height_px=128, width_px=128, n_microtubules=10, seed=2)
    res = track(movie)
    m = biology.measure(res, cell_mask=np.ones((128, 128), bool), n_boot=100)["measurements"]
    stored = res.summary["growth_rate_um_min"]
    assert m["growth_speed"]["n"]["segments"] == stored["n"]
    assert m["growth_speed"]["n"]["tracks"] == stored["n_tracks_contributing"]
    assert m["growth_speed"]["value"] == pytest.approx(stored["median"], rel=1e-9)
    upper = res.summary["dynamics"]["catastrophe"]["freq_per_min"]["upper"]
    assert m["comet_disappearance"]["value"] == pytest.approx(upper, rel=1e-12)


def test_a_withheld_growth_rate_withholds_every_growth_row(monkeypatch):
    monkeypatch.setattr(biology, "_trust_status", lambda result: {"growth_rate": "withheld", "event_rates": "usable"})
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)
    text = biology.format_table(doc)
    for label in ("Growth speed", "Tracked growth lifetime", "Tracked growth length", "Growth direction",
                  "Share of growth segments in processes heading away from the cell body"):
        row = next(line for line in text.splitlines() if line.startswith(label + " "))
        assert "withheld" in row and "µm/min" not in row.split("withheld")[0], row
    assert "Comet density" in text and doc["measurements"]["comet_density"].get("withheld") is None


def test_bootstrap_median_matches_numpy_median_of_the_expanded_sample():
    rng = np.random.default_rng(4)
    values = np.sort(rng.normal(size=9))
    weights = rng.integers(0, 3, size=(50, 9)).astype(float)
    weights[:, 0] += 1
    got = biology._weighted_medians(values, weights)
    want = [np.median(np.repeat(values, w.astype(int))) for w in weights]
    assert got == pytest.approx(want)


def test_direction_test_counts_tracks_not_segments():
    # Two tracks, one growing right and one up, each split into ten segments:
    # two independent directions are no evidence of a preferred direction.
    pts, segs = [], []
    for tid, (vy, vx) in enumerate([(0.0, 2.0), (-2.0, 0.0)]):
        for f in range(1, 23):
            pts.append({"track_id": tid, "frame": f, "y_px": 64 + vy * f, "x_px": 60 + vx * f, "det_id": len(pts), "gap": False})
        for k in range(10):
            segs.append({"track_id": tid, "segment_index": k, "kind": "growth", "start_frame": 1 + 2 * k,
                         "end_frame": 3 + 2 * k, "duration_s": 2 * DT, "length_um": 0.4, "speed_um_min": 6.0, "r2": 1.0})
    res = Result(source=SourceMeta(filename="two.tif", n_frames=N, height_px=H, width_px=W),
                 calib=Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user"),
                 points=pd.DataFrame(pts), segments=pd.DataFrame(segs),
                 summary={"min_track_length_frames": 5, "dynamics": {"comet_mode": True}})
    e = biology.measure(res, n_boot=20)["measurements"]["orientation"]
    assert e["n"] == {"segments": 20, "tracks": 2}
    assert e["rayleigh_p"] > 0.2


def test_a_comet_outside_the_outline_is_not_given_a_direction_relative_to_the_body():
    tracks = _process_tracks()
    tracks.append({"id": 30, "y0": 110.0, "x0": 150.0, "vy": 0.0, "vx": 2.0, "start": 3, "end": 12})
    m = biology.measure(_result(tracks), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    away = m["growth_away_from_body"]
    assert (away["n_away"], away["n_towards"]) == (6, 2)


def test_a_region_limited_result_has_no_per_area_values_from_the_whole_cell():
    from scipy import ndimage as ndi

    summary = {"min_track_length_frames": 5, "dynamics": {"comet_mode": True},
               "analysis_region": {"area_um2": 1.0}}
    rng = np.random.default_rng(3)
    frames = 100 + 60 * _neuron_mask()[None].astype(float) + rng.normal(0, 5, (6, H, W))
    frames = np.stack([ndi.gaussian_filter(f, 0.5) for f in frames])
    m = biology.measure(_result(_process_tracks(), summary), frames, n_boot=20)["measurements"]
    for key in ("comet_density", "appearance_rate"):
        assert m[key]["value"] is None and "part of the field" in m[key]["not_measurable"]


def test_track_prints_the_comet_ending_rate_once_under_the_biology_name(tmp_path, capsys):
    """With --biology-json the table's "Comet disappearance" row gives the
    comet-ending rate; the "event rates" row, which printed the same number as
    a catastrophe bracket, is left out of that reply (one number, one name)."""
    from mtrack import cli, synth

    movie, _gt = synth.simulate(n_frames=40, height_px=128, width_px=128, n_microtubules=10, seed=2)
    path = tmp_path / "movie.npy"
    np.save(path, np.asarray(movie.frames))
    common = ["track", str(path), "--axes", "TYX", "--pixel-size-um", "0.1", "--frame-interval-s", "1", "--marker-mode", "comet"]
    # The default reply names the rate once, on one line.
    assert cli.main([*common, "--biology-json", str(tmp_path / "bio.json")]) == 0
    short = capsys.readouterr().out
    assert sum("disappearance" in line.lower() for line in short.splitlines()) <= 1, short
    # The full report, behind --verbose, keeps the table and the rows.
    assert cli.main([*common, "--verbose"]) == 0
    plain = capsys.readouterr().out
    assert "\nevent rates " in plain
    assert cli.main([*common, "--biology-json", str(tmp_path / "bio.json"), "--verbose"]) == 0
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.startswith("Comet disappearance"))
    # The connector finds this row by the same pattern (server.ts summaryText).
    assert re.match(r"^Comet disappearance\s+\d", row), row
    rate = row.split()[2]
    events = next(line for line in out.splitlines() if line.startswith("event rates "))
    assert rate not in events and "usable" in events, events
    assert "\ngrowth rate " in out
    assert cli.main([*common, "--biology-json", str(tmp_path / "bio.json"), "--verbose"]) == 0
    verbose = capsys.readouterr().out
    # The detail block drops the event-rate trust line too; the stored QC
    # verdict, printed verbatim on request, still opens with it.
    assert not any(line.startswith("  Catastrophe frequency from comet endings") for line in verbose.splitlines())


def test_an_assumed_calibration_gives_no_row_in_physical_units():
    """With no pixel size or frame interval the result holds placeholder
    values (0.1 µm/px, 1 s); the table must not print µm or per-minute rows
    from them, and its header names both axes as unknown."""
    tracks = _process_tracks()
    res = _result(tracks)
    res.calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="assumed")
    doc = biology.measure(res, cell_mask=_neuron_mask(), n_boot=50)
    for key in ("comet_density", "appearance_rate", "growth_speed"):
        entry = doc["measurements"][key]
        assert entry.get("withheld") or entry.get("value") is None, (key, entry)
    text = biology.format_table(doc)
    assert "frame interval unknown, pixel size unknown" in text.splitlines()[0]
    assert "µm/px" not in text.splitlines()[0]
    assert not any(line.startswith("Comet density") and line.split()[2][0].isdigit() for line in text.splitlines())


# ---- noise-only marks in bright regions ------------------------------------ #
def _noise_record(share, marks):
    return {"detect": {"method": "dog", "threshold_snr": 5.0, "noise_by_brightness": {
        "method": "persistence_against_time_shuffled_pairs", "radius_px": 6.0,
        "strata": {"background": None, "dim": None,
                   "bright": {"n_marks": marks, "noise_share_at_most": share}}}}}


def _noisy_doc(params, monkeypatch):
    # A relative threshold is stored, so the floor is estimated; none expected here.
    monkeypatch.setattr(biology, "_false_detections_per_px", lambda result, shape: 0.0)
    res = _result(_process_tracks())
    res.params = params
    return biology.measure(res, cell_mask=_neuron_mask(), n_boot=20)


def test_density_row_states_the_noise_share_of_bright_marks(monkeypatch):
    doc = _noisy_doc(_noise_record(0.4062, 900), monkeypatch)
    m = doc["measurements"]
    e = m["comet_density"]
    assert e["value"] is not None
    assert e["status"] == "usable_with_caveats" and e["noise_share_pct"] == 41
    assert e["caveats"] == ["up to 41% of marks in bright regions are noise"]
    assert len(e["caveats"][0].split()) <= 10
    # Rows from kept tracks or from speeds carry no such note.
    for key, entry in m.items():
        if key != "comet_density":
            assert "caveats" not in entry and "status" not in entry, key
    text = biology.format_table(doc)
    assert text.count("noise") == 1
    assert "Comet density usable with caveats: up to 41% of marks in bright regions are noise." in text.splitlines()


@pytest.mark.parametrize("params", [
    {},                                        # no key: a result stored before noise_by_brightness existed
    {"detect": {"method": "dog", "threshold_snr": 5.0, "noise_by_brightness": {"error": "ValueError: x"}}},
    _noise_record(0.0999, 900),                # share under 10%
    _noise_record(0.41, 49),                   # under 50 marks
    # Drift correction: the run records no share (radius and strata are None).
    {"detect": {"method": "dog", "threshold_snr": 5.0, "noise_by_brightness": {
        "method": "persistence_against_time_shuffled_pairs", "radius_px": None,
        "strata": {"background": None, "dim": None, "bright": None}}}},
])
def test_no_noise_note_without_the_key_or_under_its_limits(params, monkeypatch):
    doc = _noisy_doc(params, monkeypatch)
    e = doc["measurements"]["comet_density"]
    assert e["value"] is not None and "caveats" not in e and "status" not in e
    assert "usable with caveats" not in biology.format_table(doc)


def test_noise_note_at_its_limits_and_never_on_a_density_with_no_value(monkeypatch):
    e = _noisy_doc(_noise_record(0.10, 50), monkeypatch)["measurements"]["comet_density"]
    assert e["caveats"] == ["up to 10% of marks in bright regions are noise"]
    res = _result(_process_tracks())
    res.params = _noise_record(0.41, 900)
    res.calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="assumed")
    doc = biology.measure(res, cell_mask=_neuron_mask(), n_boot=20)
    assert doc["measurements"]["comet_density"].get("withheld") and "caveats" not in doc["measurements"]["comet_density"]
    assert "usable with caveats" not in biology.format_table(doc)


# ---- rows built from tracks follow the linking status ---------------------- #
def _trust_block(code, source="flag"):
    reason = {"code": code, "source": source, "reason": "x."}
    entry = {"status": "withheld", "blocking": [reason], "caveats": []}
    return {"growth_rate": dict(entry), "event_rates": dict(entry), "routine_notes": []}


def _linked_doc(monkeypatch, block, qc=None):
    from mtrack import trust

    monkeypatch.setattr(trust, "trust_for_result", lambda result: block)
    res = _result(_process_tracks())
    res.qc = qc or {}
    return biology.measure(res, cell_mask=_neuron_mask(), n_boot=20)


@pytest.mark.parametrize("code, source, words", [
    ("linking_gate_truncates_growth", "linking_gate", "comets move too far between frames"),
    ("linking_too_permissive", "flag", "comets too close to follow"),
    ("tracks_not_directed", "measurement", "tracks zigzag"),
])
def test_unreliable_links_withhold_new_comets_with_a_short_reason(monkeypatch, code, source, words):
    # Acceptance finding 2: HeLa planes printed New comets 107-110 per 100 µm²/min with a CI
    # while the growth rate was withheld because comets were too close to follow.
    doc = _linked_doc(monkeypatch, _trust_block(code, source))
    m = doc["measurements"]
    why = m["appearance_rate"]["withheld"]
    assert why and why.startswith(words) and len(why.split()) <= 12, why
    assert "image faster" in why or "check" in why or "re-run" in why
    # Every row built from tracks or their links is withheld; density counts detections.
    for key in biology.TRACK_ROWS:
        assert m[key].get("withheld"), key
    assert not m["comet_density"].get("withheld")
    row = next(line for line in biology.format_table(doc).splitlines() if line.startswith("New comets"))
    assert "per 100 µm²/min" not in row and "CI" not in row and why in row
    # No note about tracked lifetimes under a table that prints none.
    assert biology.TRACKED_NOTE not in biology.format_table(doc)


def test_a_gate_with_a_wider_distance_to_try_says_so(monkeypatch):
    from mtrack import trust

    monkeypatch.setattr(trust, "gate_truncation", lambda qc: {"crowded": False, "at_speed_limit": False,
                                                              "rerun_px": 9.0})
    doc = _linked_doc(monkeypatch, _trust_block("linking_gate_truncates_growth", "linking_gate"))
    why = doc["measurements"]["appearance_rate"]["withheld"]
    assert why == "linking distance too short, so tracks break; re-run with a wider one"


@pytest.mark.parametrize("code", ["drift_uncorrected", "few_tracks", "implausible_speed"])
def test_a_growth_rate_withheld_for_another_reason_keeps_new_comets(monkeypatch, code):
    doc = _linked_doc(monkeypatch, _trust_block(code))
    m = doc["measurements"]
    assert m["growth_speed"]["withheld"] == "QC withheld the growth rate for this movie"
    assert m["appearance_rate"]["value"] is not None and not m["appearance_rate"].get("withheld")


def test_the_table_states_the_withheld_growth_rate_once(monkeypatch):
    doc = _linked_doc(monkeypatch, _trust_block("few_tracks"))
    keys = [k for k, e in doc["measurements"].items() if e.get("withheld") == biology.GROWTH_WITHHELD]
    assert len(keys) >= 4 and keys[0] == "growth_speed"  # each JSON row keeps its reason
    text = biology.format_table(doc)
    assert text.count(biology.GROWTH_WITHHELD) == 1
    rows = {line.split("  ")[0]: line for line in text.splitlines()}
    assert re.search(r"withheld +" + biology.GROWTH_WITHHELD + "$", rows["Growth speed"])
    for key in keys[1:]:
        label = doc["measurements"][key]["label"]
        assert re.search(r"withheld +with the growth rate$", rows[label]), rows[label]


def test_usable_links_keep_every_track_row(monkeypatch):
    usable = {"status": "usable", "blocking": [], "caveats": []}
    doc = _linked_doc(monkeypatch, {"growth_rate": usable, "event_rates": usable, "routine_notes": []})
    assert not any(e.get("withheld") for e in doc["measurements"].values())


def test_links_checked_from_qc_when_trust_did_not_measure_the_rate():
    # Trust lists no blocking reason for a quantity it did not
    # measure, yet new comets counts track starts, which need no growth rate.
    from mtrack import trust
    from mtrack.types import Flag

    res = _result(_process_tracks())
    res.flags = [Flag("warn", "linking_too_permissive", "Links are unreliable.")]
    res.qc = {"fraction_detections_with_same_frame_neighbour_inside_gate": 0.9}
    assert trust.trust_for_result(res)["growth_rate"]["status"] == "not_measured"
    doc = biology.measure(res, cell_mask=_neuron_mask(), n_boot=20)
    why = doc["measurements"]["appearance_rate"]["withheld"]
    assert why == "comets too close to follow, so tracks break and merge; image faster"


def test_a_link_reason_on_the_event_rates_alone_leaves_the_growth_rows_to_trust(monkeypatch):
    usable = {"status": "usable", "blocking": [], "caveats": []}
    block = _trust_block("linking_too_permissive")
    block["growth_rate"] = usable
    m = _linked_doc(monkeypatch, block)["measurements"]
    # The growth line says usable, so no growth row contradicts it.
    for key in ("growth_speed", "growth_lifetime", "growth_length", "orientation",
                "growth_away_from_body", "speed_by_region"):
        assert not m[key].get("withheld"), key
    assert m["appearance_rate"]["withheld"] and m["comet_disappearance"]["withheld"]


def test_the_count_interval_is_named_for_what_it_is():
    """The Garwood interval on a count is conservative (97.95% coverage in sX b5), not "exact"."""
    import json

    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)
    text = json.dumps(doc, ensure_ascii=False)
    assert "Exact Poisson" not in text and "exact Poisson" not in text
    assert "Garwood Poisson interval on the count, conservative" in json.dumps(
        doc["measurements"]["appearance_rate"], ensure_ascii=False)
    # The planted result holds no disappearance estimate; its definition is in the source.
    import inspect

    assert "xact Poisson" not in inspect.getsource(biology)


def test_a_segment_that_starts_at_the_field_edge_is_censored():
    """It may have grown outside the field before it was seen; xF's F6 covered only those ending there."""
    base = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    tracks = _process_tracks() + [{"id": 30, "y0": 64.0, "x0": 1.0, "vy": 0.0, "vx": 2.0, "start": 5, "end": 15}]
    m = biology.measure(_result(tracks), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    assert m["growth_speed"]["n"]["segments"] == base["growth_speed"]["n"]["segments"] + 1
    assert m["growth_lifetime"]["n"]["censored"] == base["growth_lifetime"]["n"]["censored"] + 1
    assert m["growth_lifetime"]["n"]["segments"] == base["growth_lifetime"]["n"]["segments"]
    assert "entering or leaving the field at its edge" in m["growth_lifetime"]["note"]


def test_a_track_first_seen_inside_the_gap_window_is_not_a_new_comet():
    """Tracks starting in frames 1 and 2 may have begun before the movie (xB OPEN)."""
    def gapped(tracks):
        result = _result(tracks)
        result.params = {"link": {"max_gap_frames": 2}}
        return result

    m0 = biology.measure(gapped(_process_tracks()), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    gap = m0["growth_lifetime"]["censoring_window_frames"]
    assert gap == 2
    early = _process_tracks() + [{"id": 40, "y0": 64.0, "x0": 100.0, "vy": 0.0, "vx": 1.0,
                                  "start": gap, "end": gap + 10}]
    m = biology.measure(gapped(early), cell_mask=_neuron_mask(), n_boot=50)["measurements"]
    assert m["appearance_rate"]["n"]["new_tracks"] == m0["appearance_rate"]["n"]["new_tracks"]
    assert f"between frame {gap + 1}" in m["appearance_rate"]["definition"]


def _direction_doc(directions: list[tuple[float, float]]) -> dict:
    pts, segs = [], []
    for tid, (vy, vx) in enumerate(directions):
        for f in range(1, 23):
            pts.append({"track_id": tid, "frame": f, "y_px": 64 + vy * f, "x_px": 60 + vx * f, "det_id": len(pts), "gap": False})
        segs.append({"track_id": tid, "segment_index": 0, "kind": "growth", "start_frame": 1, "end_frame": 21,
                     "duration_s": 20 * DT, "length_um": 4.0, "speed_um_min": 6.0, "r2": 1.0})
    res = Result(source=SourceMeta(filename="dirs.tif", n_frames=N, height_px=H, width_px=W),
                 calib=Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user"),
                 points=pd.DataFrame(pts), segments=pd.DataFrame(segs),
                 summary={"min_track_length_frames": 5, "dynamics": {"comet_mode": True}})
    return biology.measure(res, n_boot=20)


def test_the_direction_row_names_the_zero_of_its_angle() -> None:
    """A fresh assistant read "mean 107.3°" with no reference, beside a tracks CSV whose angles run downward."""
    row = next(line for line in biology.format_table(_direction_doc([(-2.0, 0.2)] * 6 + [(-2.0, -0.2)] * 6)).splitlines()
               if line.startswith("Growth direction"))
    assert "mean 90.0° (0° right, 90° up)" in row, row


def test_the_direction_row_names_no_angle_when_tracks_share_none() -> None:
    doc = _direction_doc([(0.0, 2.0), (-2.0, 0.0), (0.0, -2.0), (2.0, 0.0)])
    assert doc["measurements"]["orientation"]["value"] < 0.1
    row = next(line for line in biology.format_table(doc).splitlines() if line.startswith("Growth direction"))
    assert "°" not in row and "Rayleigh p" in row, row

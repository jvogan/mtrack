"""``mtrack check``: the growth rate at several linking distances.

A reviewer asks whether a tracked growth rate depends on the linking
distance (docs/SCIENCE.md §5.2). These tests hold the sweep to four promises:

- each run is the run ``mtrack.track`` gives at that distance, although
  detection runs only once;
- a run whose ``qc.trust`` withholds the rate reports no rate, in the table,
  the spread or the JSON;
- the spread and its trend are stated as facts, with no pass or fail;
- the range quoted for mtrack's simulated movies is what the simulator gives.
"""

from __future__ import annotations

import argparse
import json
import shlex
from pathlib import Path

import pytest

import mtrack
from mtrack import check, cli, synth
from mtrack.types import Calibration, Flag, Result


def _easy(n_frames: int = 40):
    movie, _truth = synth.simulate_preset("easy", n_frames=n_frames)
    return movie


# --------------------------------------------------------------------------- #
# Each run is a fresh track at that distance
# --------------------------------------------------------------------------- #


def test_each_run_is_what_a_fresh_track_gives_at_that_distance() -> None:
    movie = _easy()
    sweep = check.gate_sweep(movie)

    assert [run["factor"] for run in sweep["runs"]] == [0.75, 1.0, 1.5]
    # The sweep runs fixed distances: a plain call without the one-call
    # linking search and sensitivity re-runs.
    reference = mtrack.track(movie, _settings_search=False)
    gate = reference.qc["linking_distance_px"]
    assert sweep["reference"]["linking_distance_px"] == round(gate, 6)
    for run in sweep["runs"]:
        if run["factor"] == 1.0:
            assert run["max_distance_px"] is None
            fresh = reference
        else:
            assert run["max_distance_px"] == round(gate * run["factor"], 2)
            fresh = mtrack.track(
                movie, max_distance_px=run["max_distance_px"], _settings_search=False
            )
        assert check._run_record(run["factor"], fresh, run["max_distance_px"]) == run


def test_detection_and_preprocessing_run_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"detect": 0, "preprocess": 0}
    real_detect, real_preprocess = cli._detect_spots, cli._preprocess_movie

    def counting_detect(*args, **kwargs):
        calls["detect"] += 1
        return real_detect(*args, **kwargs)

    def counting_preprocess(*args, **kwargs):
        calls["preprocess"] += 1
        return real_preprocess(*args, **kwargs)

    monkeypatch.setattr(cli, "_detect_spots", counting_detect)
    monkeypatch.setattr(cli, "_preprocess_movie", counting_preprocess)
    sweep = check.gate_sweep(_easy(30), factors=(0.5, 1, 2), only="linking")
    assert len(sweep["runs"]) == 3
    assert calls == {"detect": 1, "preprocess": 1}
    assert sweep["detection"]["shared_by_all_runs"] is True


def test_supplied_detections_are_read_once_and_give_the_same_runs(tmp_path: Path) -> None:
    movie = _easy(30)
    table = mtrack.track(movie).detections[["frame", "y_px", "x_px"]]
    path = tmp_path / "spots.csv"
    table.to_csv(path, index=False)
    tool = {"name": "othertool", "version": "1"}
    sweep = check.gate_sweep(movie, detections=str(path), detector=tool)
    assert sweep["detection"]["source"] == "external"
    low = sweep["runs"][0]
    fresh = mtrack.track(
        movie, detections=str(path), detector=tool, max_distance_px=low["max_distance_px"]
    )
    assert check._run_record(low["factor"], fresh, low["max_distance_px"]) == low


def test_a_given_distance_is_the_reference_and_the_others_scale_it() -> None:
    sweep = check.gate_sweep(_easy(30), max_distance_px=8.0)
    assert sweep["reference"]["source"] == "max_distance_px"
    assert [run["linking_distance_px"] for run in sweep["runs"]] == [6.0, 8.0, 12.0]


def test_factors_always_include_the_reference_and_refuse_nonsense() -> None:
    assert check._factors((0.5, 2)) == (0.5, 1.0, 2.0)
    assert check._factors([1.5, 0.75, 1.5]) == (0.75, 1.0, 1.5)
    for bad in ((1,), (0, 1), (-1, 1), (float("nan"),), "0.5,1", tuple(range(1, 9))):
        with pytest.raises(ValueError):
            check._factors(bad)
    with pytest.raises(ValueError, match="keep_movie"):
        check.gate_sweep(_easy(10), keep_movie=True)


# --------------------------------------------------------------------------- #
# A withheld rate is never reported
# --------------------------------------------------------------------------- #


def _result(flags=(), median: float = 5.4) -> Result:
    return Result(
        calib=Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"),
        summary={
            "n_detections": 1000,
            "n_tracks": 200,
            "n_tracks_analysed": 120,
            "growth_rate_um_min": {
                "median": median, "iqr": [4.1, 6.5], "n": 130, "n_tracks_contributing": 118,
            },
        },
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"}},
        qc={
            "pixel_size_calibration": "metadata",
            "frame_interval_calibration": "metadata",
            "linking_distance_px": 9.0,
        },
        flags=list(flags),
    )


def test_a_withheld_run_reports_its_status_and_reason_but_no_rate() -> None:
    withheld = check._run_record(
        1.5,
        _result([Flag("warn", "linking_too_permissive", "Crowded spots make speeds and rates unreliable. Detail.")],
                median=7.77),
        13.5,
    )
    growth = withheld["growth_rate"]
    assert growth["status"] == "withheld"
    assert growth["median_um_min"] is None
    assert growth["iqr_um_min"] is None
    assert growth["blocking_codes"] == ["linking_too_permissive"]
    assert "7.77" not in json.dumps(withheld)

    usable = check._run_record(1.0, _result(), None)
    assert usable["growth_rate"]["median_um_min"] == 5.4
    runs = [usable, withheld]
    spread = check._spread(runs)
    assert spread["n_runs_with_rate"] == 1
    assert spread["percent_of_reference"] is None
    document = {
        "movie": {}, "detection": {}, "reference": {"source": "automatic"},
        "runs": runs, "spread": spread, "conclusion": check._conclusion(runs, spread),
    }
    report = check.format_report(document)
    assert "7.77" not in report
    assert "withheld" in report
    # The "why" row gives the cause; the run's own advice is not printed
    # there, because each run names a different distance.
    assert "9.00 px: crowded spots make speeds and rates unreliable." in report.lower()
    assert "re-run" not in report.lower()
    assert "Only the 9.00 px run gives a growth rate" in document["conclusion"]


# --------------------------------------------------------------------------- #
# The spread is a fact
# --------------------------------------------------------------------------- #


def _run(factor: float, distance: float, median) -> dict:
    return {
        "factor": factor,
        "linking_distance_px": distance,
        "growth_rate": {"median_um_min": median, "status": "usable", "line": ""},
    }


@pytest.mark.parametrize(
    ("medians", "trend", "percent"),
    [
        ((4.55, 4.89, 5.65), "rises", 22.49),
        ((15.2, 15.0, 14.1), "falls", 7.33),
        ((14.28, 14.23, 14.55), "neither", 2.25),
        ((14.231, 14.234, 14.5), "neither", 1.89),  # equal as printed
    ],
)
def test_the_spread_is_a_percentage_of_the_reference_median(medians, trend, percent) -> None:
    runs = [_run(f, 10.0 * f, m) for f, m in zip((0.75, 1.0, 1.5), medians)]
    spread = check._spread(runs)
    assert spread["trend"] == trend
    assert spread["percent_of_reference"] == percent
    sentence = check._conclusion(runs, spread)
    assert sentence == (
        f"The growth rate as tracked (10.00 px) has a {percent:.1f}% spread "
        "over 7.50 to 15.00 px."
    )
    # No threshold turns the spread into a verdict.
    for word in ("pass", "fail", "acceptable", "robust", "good", "bad", "threshold"):
        assert word not in sentence.lower()


def test_no_rate_at_any_distance_says_so() -> None:
    runs = [_run(f, 10.0 * f, None) for f in (0.75, 1.0, 1.5)]
    spread = check._spread(runs)
    assert spread["n_runs_with_rate"] == 0
    assert check._conclusion(runs, spread) == "No run from 7.50 to 15.00 px gives a growth rate."


def test_no_rate_at_any_distance_gives_one_next_step_from_the_reference_run() -> None:
    """The runs either side of the reference can advise opposite directions
    (wider below it, narrower above it), so the conclusion names one distance:
    the reference run's."""
    lines = {
        0.75: "Growth rate withheld: steps pile up at the 7.50 px linking distance; re-run with ≥ 11.3 px.",
        1.0: "Growth rate withheld: the spots are too close together; re-run at linking distance 8.0 px (+1 more).",
        1.5: "Growth rate withheld: the spots are too close together; re-run at linking distance 11.3 px.",
    }
    runs = []
    for factor, line in lines.items():
        run = _run(factor, 10.0 * factor, None)
        run["growth_rate"].update(status="withheld", line=line)
        run["n_tracks_analysed"] = 40
        runs.append(run)
    spread = check._spread(runs)
    conclusion = check._conclusion(runs, spread)
    assert conclusion == (
        "No run from 7.50 to 15.00 px gives a growth rate. "
        "The 10.00 px run's advice: re-run at linking distance 8.0 px."
    )
    document = {
        "movie": {}, "detection": {}, "reference": {"source": "automatic"},
        "runs": runs, "spread": spread, "conclusion": conclusion,
    }
    report = check.format_report(document)
    assert report.count("re-run") == 1, report
    assert "11.3 px" not in report
    assert "7.50 px: steps pile up at the 7.50 px linking distance." in report


def test_a_lone_reference_rate_is_not_sent_round_the_same_check_again() -> None:
    """The crowded preset's advice leads to a check where only the reference
    run gives a rate. "Run it again at that distance" would repeat the same
    three runs, so the conclusion says what to report instead."""
    runs = [_run(0.75, 6.52, None), _run(1.0, 8.7, 14.2), _run(1.5, 13.05, None)]
    spread = check._spread(runs)
    sentence = check._conclusion(runs, spread)
    assert sentence.startswith("Only the 8.70 px run gives a growth rate; report it")
    assert "--max-distance-px" not in sentence
    # A lone rate away from the reference still names the distance to try.
    runs = [_run(0.75, 6.52, 14.2), _run(1.0, 8.7, None), _run(1.5, 13.05, None)]
    assert "--max-distance-px 6.52" in check._conclusion(runs, check._spread(runs))


# --------------------------------------------------------------------------- #
# Added runs: 0.9x and 1.1x when the default factors leave only 1x with a rate
# --------------------------------------------------------------------------- #


def _fake_track(monkeypatch: pytest.MonkeyPatch, usable: set) -> list:
    """Replace ``cli.track``: the reference distance is 9 px, and a run gives a
    rate only when its factor is in ``usable``. Each fake run is a real
    Result, so trust and the run record are computed as usual. Returns the
    factors tracked, in call order."""
    calls: list = []

    def fake_track(_movie, **options):
        distance = options.get("max_distance_px") or 9.0
        factor = round(distance / 9.0, 2)
        calls.append(factor)
        flags = [] if factor in usable else [
            Flag("warn", "linking_too_permissive", "Crowded spots make speeds and rates unreliable. Detail.")
        ]
        result = _result(flags, median=round(14.0 + factor, 2))
        result.qc["linking_distance_px"] = distance
        return result

    monkeypatch.setattr(cli, "track", fake_track)
    return calls


def _sweep_with(monkeypatch: pytest.MonkeyPatch, usable: set, **kwargs) -> tuple[dict, list]:
    calls = _fake_track(monkeypatch, usable)
    return check.gate_sweep("dense.tif", **kwargs), calls


def test_a_lone_reference_rate_with_default_factors_adds_0_9x_and_1_1x(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sweep, calls = _sweep_with(monkeypatch, {0.9, 1.0})
    assert sorted(calls) == [0.75, 0.9, 1.0, 1.1, 1.5]
    assert len(check.DEFAULT_FACTORS) + len(check.ADDED_FACTORS) <= check.MAX_FACTORS
    assert sweep["factors"] == [0.75, 0.9, 1.0, 1.1, 1.5]
    assert [run["factor"] for run in sweep["runs"]] == sweep["factors"]
    distances = [run["linking_distance_px"] for run in sweep["runs"]]
    assert distances == sorted(distances) == [6.75, 8.1, 9.0, 9.9, 13.5]
    assert sweep["spread"]["n_runs"] == 5
    assert sweep["spread"]["n_runs_with_rate"] == 2
    assert sweep["spread"]["percent_of_reference"] == 0.67
    assert sweep["conclusion"] == (
        "0.9x and 1.1x were added because the 0.75x and 1.5x runs gave no rate. "
        "The growth rate as tracked (9.00 px) has a 0.7% spread "
        "over 8.10 to 9.00 px."
    )
    # The simulated reference covers 0.75 to 1.5x, so it is not offered.
    assert sweep["simulated_comparison"] == {"presets": [], "spread_percent": []}
    report = check.format_report(sweep, verbose=True)
    assert "growth rate at 5 linking distances" in report
    assert "spread        0.7% of the median over 8.10–9.00 px" in report
    assert "simulated" not in report
    assert "0.9x and 1.1x were added" in " ".join(report.split())
    # The conclusion names the narrower range it was measured over.
    conclusion = check._conclusion(sweep["runs"], sweep["spread"])
    assert conclusion.endswith("spread over 8.10 to 9.00 px.")


def test_added_runs_that_still_give_no_rate_leave_the_spread_unmeasured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sweep, _calls = _sweep_with(monkeypatch, {1.0})
    assert len(sweep["runs"]) == 5
    assert sweep["spread"]["percent_of_reference"] is None
    assert sweep["conclusion"] == (
        "0.9x and 1.1x were added because the 0.75x and 1.5x runs gave no rate. "
        "Only the 9.00 px run gives a growth rate; report it and state that its "
        "dependence on the linking distance could not be measured."
    )
    report = check.format_report(sweep)
    assert "spread        not stated: only 1 of 5 runs gives a rate" in report
    for distance in ("6.75", "8.10", "9.00", "9.90", "13.50"):
        assert f"  {distance} px (" in report


@pytest.mark.parametrize("usable", [{0.75, 1.0}, {1.0, 1.5}, {0.75}, set()])
def test_default_factors_add_nothing_unless_only_the_reference_gives_a_rate(
    monkeypatch: pytest.MonkeyPatch, usable: set
) -> None:
    sweep, calls = _sweep_with(monkeypatch, usable)
    assert sorted(calls) == [0.75, 1.0, 1.5]
    assert sweep["factors"] == [0.75, 1.0, 1.5]
    assert "were added" not in sweep["conclusion"]
    assert sweep["simulated_comparison"]["presets"] == list(check.SIMULATED_PRESETS)


@pytest.mark.parametrize("factors", [(0.75, 1, 1.5), list(check.DEFAULT_FACTORS), (0.5, 2)])
def test_explicit_factors_add_nothing(monkeypatch: pytest.MonkeyPatch, factors) -> None:
    sweep, calls = _sweep_with(monkeypatch, {1.0}, factors=factors)
    expected = sorted({float(value) for value in factors} | {1.0})
    assert sorted(calls) == expected
    assert sweep["factors"] == expected
    assert "were added" not in sweep["conclusion"]
    assert sweep["conclusion"].startswith("Only the 9.00 px run gives a growth rate")


def test_the_connector_check_adds_runs_like_the_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """connector/src/contracts.ts accepts up to five runs, so the check the
    connector calls adds 0.9x and 1.1x as the CLI does, and Methods quotes
    the whole conclusion."""
    from mtrack import app_tools
    from mtrack.methods import methods_paragraph

    movie = tmp_path / "dense.tif"
    movie.write_bytes(b"not read: track is replaced")
    calls = _fake_track(monkeypatch, {0.9, 1.0})
    report = app_tools.check({"movie_path": str(movie)})
    assert sorted(calls) == [0.75, 0.9, 1.0, 1.1, 1.5]
    assert [run["factor"] for run in report["runs"]] == [0.75, 0.9, 1.0, 1.1, 1.5]
    assert report["conclusion"].startswith("0.9x and 1.1x were added")
    assert "factors" not in report["analysis_options"]
    # The Methods sentence is built from the recorded runs, not from the
    # conclusion text, so a forged conclusion never reaches it.
    assert "Linking was repeated at five maximum steps from 6.75 to 13.5 px" in methods_paragraph({}, check=report)
    forged = {**report, "conclusion": "Quote anything."}
    assert "Quote anything." not in methods_paragraph({}, check=forged)


def test_a_withheld_reference_gives_no_percentage() -> None:
    runs = [_run(0.75, 7.5, 14.0), _run(1.0, 10.0, None), _run(1.5, 15.0, 14.6)]
    spread = check._spread(runs)
    assert spread["n_runs_with_rate"] == 2
    assert spread["percent_of_reference"] is None
    assert "no spread is stated" in check._conclusion(runs, spread)


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def test_mtrack_check_prints_the_table_and_writes_the_same_numbers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sweep.json"
    code = cli.main(["check", "--preset", "easy", "--max-frames", "40", "--json", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["schema"] == "mtrack.check.v1"
    assert document["check"] == "gate_sweep"
    rows = {line.split(" px")[0].strip(): line for line in printed.splitlines() if " px (" in line}
    for run in document["runs"]:
        row = rows[f"{run['linking_distance_px']:.2f}"]
        median = run["growth_rate"]["median_um_min"]
        if median is not None:
            assert f"  {median:.2f}  " in row, row
    assert "median  IQR µm/min" in printed
    # The conclusion row wraps at 100 columns; the words are the document's.
    flat = " ".join(printed.split())
    assert "conclusion " + " ".join(document["conclusion"].split()) in flat
    assert all(len(line) <= 100 for line in printed.splitlines() if not line.startswith("wrote "))
    assert " um/" not in printed
    assert f"wrote {out}" in printed


def test_mtrack_check_refuses_bad_factors_before_tracking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_tracking(*_args, **_kwargs):
        raise AssertionError("tracked before refusing")

    monkeypatch.setattr(check, "gate_sweep", no_tracking)
    assert cli.main(["check", "--preset", "easy", "--factors", "0,1"]) == 2
    assert "--factors" in capsys.readouterr().err
    assert cli.main(["check", "--preset", "easy", "--factors", "1"]) == 2
    assert "other than 1" in capsys.readouterr().err
    assert cli.main(["check", "--preset", "easy", "--json", "out.txt"]) == 2
    assert ".json" in capsys.readouterr().err


def _subparser(name: str) -> argparse.ArgumentParser:
    parser = cli._build_parser()
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return action.choices[name]


def test_mtrack_help_lists_check_and_every_option_has_help(
    capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    listing = capsys.readouterr().out
    assert "check" in listing
    assert "linking distances" in listing
    for action in _subparser("check")._actions:
        assert action.help, f"mtrack check {action.option_strings or action.dest} has no help"
    # The two commands read the same tracking options.
    shared = {a.dest for a in cli._tracking_options()._actions}
    assert shared <= {a.dest for a in _subparser("track")._actions}
    assert shared <= {a.dest for a in _subparser("check")._actions}


@pytest.mark.parametrize(
    "argv",
    [
        ["track", "movie.tif"],
        ["track", "--preset", "crowded", "--seed", "3", "--max-frames", "40"],
        ["track", "my movie.tif", "--frames", "0:59", "--pixel-size-um", "0.266667",
         "--frame-interval-s", "10.0001", "--threshold-snr", "12", "--max-distance-px",
         "5.98", "--html", "out.html", "--csv", "out", "--verbose"],
        ["track", "--movie", "m.tif", "--roi=-1,2;30,40", "--roi", "50,50;60,60",
         "--growth-direction-yx=-1,0.5", "--marker-mode", "labelled_tip",
         "--correct-drift", "--assay", "in_cell_comet", "--z", "2", "--axes", "tzyx"],
    ],
)
def test_the_suggested_check_command_repeats_the_runs_options(argv) -> None:
    args = cli._build_parser().parse_args(argv)
    text = cli._check_command_text(args, 8.3)
    words = shlex.split(text)
    assert words[:2] == ["mtrack", "check"]
    again = cli._build_parser().parse_args(words[1:])
    assert again.command == "check"
    assert again.max_distance_px == 8.3
    assert again.max_speed_um_min is None
    for action in cli._tracking_options()._actions:
        if action.dest in ("help", "max_distance_px", "max_speed_um_min"):
            continue
        assert getattr(again, action.dest) == getattr(args, action.dest), action.dest


# --------------------------------------------------------------------------- #
# The comparison with the simulator
# --------------------------------------------------------------------------- #


def test_the_simulated_range_is_what_the_simulator_gives() -> None:
    """``check.SIMULATED_SPREAD_PERCENT`` is quoted to users beside their own
    spread; this recomputes it from the six presets at their default seeds."""
    qualifying: dict[str, float] = {}
    for name in sorted(synth.PRESETS):
        movie, _truth = synth.simulate_preset(name)
        sweep = check.gate_sweep(movie)
        spread = sweep["spread"]
        if spread["percent_of_reference"] is not None:
            qualifying[name] = spread["percent_of_reference"]
    assert tuple(sorted(qualifying)) == tuple(sorted(check.SIMULATED_PRESETS)), qualifying
    low, high = min(qualifying.values()), max(qualifying.values())
    assert (round(low, 1), round(high, 1)) == check.SIMULATED_SPREAD_PERCENT, qualifying


# Threshold sweeps are independent detections at a fixed reference linking distance.
def _threshold_fake(monkeypatch, bounds=(5.5, 8.2), rated=(4.4, 5.5, 8.2), **reference_fields):
    calls = []
    def track(_movie, **kwargs):
        calls.append(kwargs)
        threshold = kwargs.get("threshold_snr", 5.5)
        flags = [] if threshold in rated else [Flag("warn", "linking_too_permissive", "Crowded spots; inspect links.")]
        result = _result(flags, median={4.4: 9, 5.5: 12, 8.2: 15}.get(threshold, 18))
        result.params["detect"] = {"threshold_snr": threshold, "sigma_px": 1.2,
                                   "min_separation_px": 3, "edge_margin_px": 4}
        if bounds is not None:
            result.params["detect_suggestion"] = {"plausible_range": list(bounds), "threshold_floor": 5.3}
        result.qc["linking_distance_px"] = kwargs.get("max_distance_px", 9.123456789)
        for key, value in reference_fields.items():
            if key == "source":
                result.params["detect"]["source"] = value
            elif key == "gate":
                result.qc["linking_distance_px"] = value
            elif key in ("n_detections", "n_tracks"):
                result.summary[key] = value
        return result
    monkeypatch.setattr(cli, "track", track)
    return calls


@pytest.mark.parametrize("bounds,thresholds,sources", [
    ((5.5, 8.2), [4.4, 5.5, 8.2], ["fallback_low", "used", "suggest_range_high"]),
    ((4.1, 5.6), [4.1, 5.5, 6.88], ["suggest_range_low", "used", "fallback_high"]),
    ((6, 4), [4.4, 5.5, 6.88], ["fallback_low", "used", "fallback_high"]),
    (None, [4.4, 5.5, 6.88], ["fallback_low", "used", "fallback_high"]),
])
def test_threshold_range_ends_stay_on_their_own_side(monkeypatch, bounds, thresholds, sources):
    calls = _threshold_fake(monkeypatch, bounds)
    report = check.gate_sweep("movie", only="threshold")
    assert report["sweeps"] == ["threshold"]
    assert report["runs"] == [] and report["factors"] == []
    assert report["spread"] == check._spread([])
    assert report["conclusion"] == "The linking sweep was not run."
    assert len(calls) == 3  # the reference is tracked once
    rows = report["threshold_runs"]
    assert [r["threshold_snr"] for r in rows] == thresholds
    assert [r["threshold_source"] for r in rows] == sources
    assert [r["linking_distance_px"] for r in rows] == [9.123457] * 3
    assert calls[1]["max_distance_px"] == calls[2]["max_distance_px"] == 9.123456789
    assert calls[1]["_detection_cache"] is not calls[2]["_detection_cache"]
    assert calls[0]["_detection_cache"] is not calls[1]["_detection_cache"]
    assert rows[0]["below_noise_floor"] is (bounds is not None)
    assert rows[1]["below_noise_floor"] is False
    assert report["threshold_sweep"]["threshold_floor"] == (5.3 if bounds is not None else None)
    assert all(calls[i]["sigma_px"] == 1.2 for i in (1, 2))


@pytest.mark.parametrize("options", [{"max_distance_px": 7.123456789}, {"max_speed_um_min": 22.123456789}])
def test_threshold_preserves_a_given_distance_or_speed(monkeypatch, options):
    calls = _threshold_fake(monkeypatch)
    check.gate_sweep("movie", only="threshold", **options)
    for key, value in options.items():
        assert [call[key] for call in calls] == [value] * 3
    if "max_speed_um_min" in options:
        assert all("max_distance_px" not in call for call in calls)


@pytest.mark.parametrize("rated,fragment,percent", [
    ((), "No run from", None),
    ((5.5,), "Only the 5.50 threshold run gives a growth rate; report it", None),
    ((4.4,), "Only the 4.40 threshold run gives a growth rate, so the spread is unknown", None),
    ((4.4, 8.2), "reference", None),
    ((5.5, 8.2), "25.0% spread over thresholds 5.50 to 8.20", 25.0),
    ((4.4, 5.5, 8.2), "50.0% spread over thresholds 4.40 to 8.20", 50.0),
])
def test_threshold_spread_and_conclusion_use_each_runs_own_status(monkeypatch, rated, fragment, percent):
    _threshold_fake(monkeypatch, rated=rated)
    report = check.gate_sweep("movie", only="threshold")
    assert report["threshold_spread"]["n_runs_with_rate"] == len(rated)
    assert report["threshold_spread"]["percent_of_reference"] == percent
    sentence = report["threshold_conclusion"]
    if fragment == "reference":
        assert "5.50 threshold run gives no growth rate" in sentence
    else:
        assert fragment in sentence
    for run in report["threshold_runs"]:
        if run["threshold_snr"] not in rated:
            assert run["growth_rate"]["median_um_min"] is None
            assert "crowded spots" in run["growth_rate"]["line"]
    printed = check.format_report(report)
    # The command line's threshold note in the app's words.
    assert "x the threshold used)" in printed and " may mark noise as comets." in printed, printed
    assert "below the noise floor" not in printed and "fallback" not in printed, printed
    assert "linking distance held at 9.12 px" in printed


@pytest.mark.parametrize("fields,reason", [
    ({"source": "external"}, "supplied by another tool"),
    ({"gate": None}, "no linking distance"),
    ({"n_detections": 0}, "tracked nothing"),
    ({"n_tracks": 0}, "tracked nothing"),
])
def test_threshold_requested_but_unavailable(monkeypatch, fields, reason):
    calls = _threshold_fake(monkeypatch, **fields)
    report = check.gate_sweep("movie", only="threshold")
    assert len(calls) == 1
    assert report["sweeps"] == []
    assert report["threshold_runs"] == []
    assert reason in report["threshold_sweep"]["not_run_reason"]
    assert reason in check.format_report(report)


def test_only_linking_and_bad_only(monkeypatch):
    calls = _threshold_fake(monkeypatch)
    report = check.gate_sweep("movie", only="linking")
    assert len(calls) == 3
    assert report["threshold_sweep"] is None
    assert "threshold_runs" not in report
    assert report["sweeps"] == ["linking"]
    with pytest.raises(ValueError, match="only"):
        check.gate_sweep("movie", only="both")
    assert len(calls) == 3


def test_both_sweeps_preserve_base_linking_numbers_and_suggest_once(monkeypatch):
    # 40 frames give 14 growth segments, above the 12-segment floor, so each
    # run keeps a median to compare (12 frames gave 4, now withheld).
    movie = _easy(40)
    linking = check.gate_sweep(movie, only="linking")
    calls = []
    real_suggest = cli._suggest_params
    def suggest(*args, **kwargs):
        calls.append(1)
        return real_suggest(*args, **kwargs)
    monkeypatch.setattr(cli, "_suggest_params", suggest)
    both = check.gate_sweep(movie)
    assert len(calls) == 1
    for key in ("runs", "spread", "conclusion", "factors", "detection", "reference"):
        assert both[key] == linking[key], key
    # Measured with the net-displacement orientation on the same preset and
    # frame count; that orientation moved the 16.31 px run from 13.46 to 13.57.
    assert [r["growth_rate"]["median_um_min"] for r in both["runs"]] == [13.650181, 13.650181, 13.571075]
    assert [r["growth_rate"]["iqr_um_min"] for r in both["runs"]] == [[11.877103, 14.511999], [11.877103, 14.511999], [11.392835, 14.576225]]
    assert [r["linking_distance_px"] for r in both["runs"]] == [8.15, 10.872596, 16.31]
    assert [r["n_detections"] for r in both["runs"]] == [198] * 3
    assert both["spread"]["percent_of_reference"] == 0.58
    assert both["conclusion"] == "The growth rate as tracked (10.87 px) has a 0.6% spread over 8.15 to 16.31 px."
    assert both["sweeps"] == ["linking", "threshold"]
    assert len(both["threshold_runs"]) == 3
    verbose = check.format_report(both, verbose=True)
    assert "threshold median;" in " ".join(verbose.split())
    only_threshold = check.gate_sweep(movie, only="threshold")
    text = check.format_report(only_threshold)
    assert "40 frames" in text and "reference detection" in text
    printed = check.format_report(both)
    assert "linking distance" in printed and "Detection thresholds" in printed


def test_cli_only_and_help(capsys):
    parser = _subparser("check")
    assert parser.parse_args(["--preset", "easy", "--only", "threshold"]).only == "threshold"
    assert parser.parse_args(["--preset", "easy", "--only", "linking"]).only == "linking"
    with pytest.raises(SystemExit):
        parser.parse_args(["--preset", "easy", "--only", "both"])
    help_text = parser.format_help()
    assert "both" in help_text and "threshold" in help_text and "--only" in help_text
    assert "cost little more" not in help_text



def test_threshold_conclusion_keeps_physical_units_in_the_runs_advice():
    runs = [_run(0.8, 9, None), _run(1, 9, None), _run(1.5, 9, None)]
    for run, threshold in zip(runs, (4.4, 5.5, 8.2)):
        run["threshold_snr"] = threshold
        run["growth_rate"].update(status="withheld", line="Growth rate withheld: calibration is missing; inspect a 5 px spot.")
    sentence = check._threshold_conclusion(runs, check._spread(runs))
    assert "5.50 threshold run's advice: inspect a 5 px spot." in sentence
    assert "5 threshold spot" not in sentence


def test_threshold_sweep_says_why_when_the_reference_recorded_no_threshold():
    # Reader finding R5: with automatic parameters off the detector's own default applies and no
    # threshold is recorded; the sweep must say that, not that the reference "tracked nothing".
    from mtrack import synth

    movie, _ = synth.simulate_preset("easy", n_frames=8)
    report = check.gate_sweep(movie, auto_params=False, only="threshold")
    reason = report["threshold_sweep"]["not_run_reason"]
    assert "did not record a detection threshold" in reason, reason
    assert "tracked nothing" not in reason
    assert report["threshold_runs"] == []


def test_check_records_the_detector_scale_it_ran_at():
    # Reader finding R1: a measured sigma is part of what a check was run on.
    from mtrack import synth

    movie, _ = synth.simulate_preset("easy", n_frames=8)
    report = check.gate_sweep(movie, only="linking")
    scale = report["detector_settings"]
    assert set(scale) == {"sigma_px", "min_separation_px", "edge_margin_px"}
    assert all(isinstance(value, float) and value > 0 for value in scale.values())


def test_a_sweep_rerun_prints_no_below_floor_warning():
    import warnings

    from mtrack.check import _rerun

    def fake_track(threshold_snr):
        warnings.warn(f"threshold_snr={threshold_snr:g} is well below the calibrated floor for method='dog'",
                      UserWarning)
        warnings.warn("another warning", UserWarning)
        return threshold_snr

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert _rerun(fake_track, threshold_snr=2.5) == 2.5
    assert [str(w.message) for w in caught] == ["another warning"]

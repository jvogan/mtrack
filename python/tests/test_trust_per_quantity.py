"""Each reported number says whether it can be used, the same way everywhere.

Before ``qc.trust``, every run ended "N quality checks failed — fix them
before publishing these numbers, because each one changes the values", the
easiest simulated movie at 1% from truth included, so the verdict could not
separate good runs from bad. The rule that withheld the growth rate lived only
in the command line, so the review page showed a rate the terminal refused.
And a user could tune the linking distance until the one blocking flag
cleared: on the real EB3 movie a 5.98 px gate printed 4.54 µm/min although a
comet there moves about 12.5 px per frame.

These tests hold the shared rule (``mtrack.trust``) to the design: one table
classifies every flag code; calibration, a truncating gate and a lost-reversal
measurement block with their own source; withholding governs what is printed,
not what is stored.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, qc as qcmod, roundtrip, synth, trust
from mtrack.types import QC_FLAG_CODES, Calibration, Flag, Result


# --------------------------------------------------------------------------- #
# The table
# --------------------------------------------------------------------------- #


def test_every_flag_code_is_classified_for_both_quantities() -> None:
    missing = sorted(set(QC_FLAG_CODES) - set(trust.FLAG_EFFECTS))
    assert not missing, f"unclassified flag codes: {missing}"
    assert set(trust.FLAG_EFFECTS) <= set(QC_FLAG_CODES), "a row names no flag code"
    for code, effects in trust.FLAG_EFFECTS.items():
        assert set(effects) == set(trust.QUANTITIES), code
        for effect in effects.values():
            assert effect in (trust.BLOCKS, trust.CAVEAT, None), (code, effect)


def test_the_contract_table_matches_the_code_table() -> None:
    text = (Path(__file__).resolve().parents[2] / "docs" / "CONTRACT.md").read_text()
    section = text[text.index("### Trust per quantity") : text.index("### Flag codes")]
    word = {trust.BLOCKS: "blocks", trust.CAVEAT: "caveat", None: "—"}
    for code, effects in trust.FLAG_EFFECTS.items():
        row = re.search(rf"^\| `{code}` \| ([^|]+) \| ([^|]+) \|$", section, re.M)
        assert row, f"{code} has no row in CONTRACT.md's trust table"
        documented = [cell.strip().split(" ")[0] for cell in row.groups()]
        assert documented == [word[effects["growth_rate"]], word[effects["event_rates"]]], code


# --------------------------------------------------------------------------- #
# Calibration
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "pixel_size_um",
    # 100x/150x on 6.5 µm sCMOS, 60x/100x EMCCD, the EB3 and CIL movies, a 10x
    # and a 4x objective: every one a real acquisition.
    [0.043, 0.065, 0.107, 0.133, 0.16, 0.266667, 0.65, 1.625],
)
def test_a_real_pixel_size_is_never_refused(pixel_size_um: float) -> None:
    assert not trust.calibration_reasons(
        pixel_size_source="user",
        frame_interval_source="metadata",
        pixel_size_um=pixel_size_um,
        frame_interval_s=2.0,
    )


@pytest.mark.parametrize("frame_interval_s", [0.01, 0.05, 0.5, 2.0, 10.0001, 60.0, 300.0])
def test_a_real_frame_interval_is_never_refused(frame_interval_s: float) -> None:
    assert not trust.calibration_reasons(
        pixel_size_source="metadata",
        frame_interval_source="user",
        pixel_size_um=0.107,
        frame_interval_s=frame_interval_s,
    )


@pytest.fixture(scope="module")
def easy_movie():
    movie, truth = synth.simulate_preset("easy")
    return movie, truth


@pytest.mark.parametrize(
    "override, code, slip, meant",
    [
        ({"pixel_size_um": 107.0}, "pixel_size_out_of_range",
         "if it is nanometres", "use 0.107"),
        ({"frame_interval_s": 2000.0}, "frame_interval_out_of_range",
         "if it is milliseconds", "use 2"),
        ({"frame_interval_s": 0.002}, "frame_interval_out_of_range",
         "if it was divided by 1000", "use 2"),
    ],
)
def test_a_unit_slip_withholds_the_rate_and_names_the_slip(
    easy_movie, override, code, slip, meant
) -> None:
    movie, _truth = easy_movie
    result = cli.track(movie, **override)
    block = result.qc["trust"]
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "withheld"
        first = block[quantity]["blocking"][0]
        assert (first["code"], first["source"]) == (code, "calibration")
        assert " is outside " in first["reason"]
        assert slip in first["reason"] and meant in first["reason"], first["reason"]
    assert slip in block["growth_rate"]["line"]
    # The CLI's next step spells the likely value as the option to pass.
    report = cli._summarise(result)
    assert "next: re-run with --" in report


def test_unknown_calibration_withholds_with_a_calibration_reason() -> None:
    reasons = trust.calibration_reasons(
        pixel_size_source="assumed", frame_interval_source="metadata"
    )
    assert [r["code"] for r in reasons] == ["pixel_size_unknown"]
    assert reasons[0]["source"] == "calibration"


# --------------------------------------------------------------------------- #
# The linking gate
# --------------------------------------------------------------------------- #


def _gate_qc(**overrides):
    qc = {
        "linking_distance_px": 5.98,
        "linking_gate_type": "displacement_and_prediction_residual",
        "expected_step_px_at_20um_min": 12.5,
        "reference_speed_um_min": 20.0,
        "assay": "unknown",
        "plausible_growth_um_min": [0.2, 40.0],
        "max_step_px": 5.98,
        "p95_step_px": 5.2,
        "fraction_steps_over_gate": 0.0,
    }
    qc.update(overrides)
    return qc


def test_steps_that_pile_up_against_the_gate_truncate() -> None:
    # The EB3 numbers: 0.2667 µm/px at 10 s, so 20 µm/min is 12.5 px per frame;
    # that speed appears only as a hint, never in the rule.
    facts = trust.gate_truncation(_gate_qc())
    assert facts is not None
    assert facts["p95_step_px"] == pytest.approx(5.2)
    assert facts["rerun_px"] == pytest.approx(9.0)
    assert facts["hint_step_px"] == pytest.approx(12.5)


def test_naming_an_assay_cannot_clear_a_truncating_gate() -> None:
    qc = _gate_qc(
        linking_distance_px=8.0,
        p95_step_px=7.0,
        expected_step_px_at_20um_min=6.23,
        assay="in_vitro_tubulin",
        plausible_growth_um_min=[0.5, 5.0],
    )
    assert trust.gate_truncation(qc) is not None
    # A gate whose 95th-percentile step sits well inside it clears.
    assert trust.gate_truncation({**qc, "linking_distance_px": 11.06}) is None


def test_a_slow_preparation_whose_steps_stay_short_is_not_truncated() -> None:
    assert trust.gate_truncation(_gate_qc(linking_distance_px=5.0, p95_step_px=3.0)) is None


def test_a_prediction_residual_gate_has_no_raw_step_limit_to_test() -> None:
    assert trust.gate_truncation(_gate_qc(linking_gate_type="prediction_residual")) is None


def test_the_truncation_reason_blocks_both_quantities_with_its_own_source() -> None:
    qc = _gate_qc(n_tracks_analysed=40, pixel_size_calibration="metadata",
                  frame_interval_calibration="metadata")
    summary = {"growth_rate_um_min": {"median": 4.54, "iqr": [3.39, 5.61], "n": 9,
                                      "n_tracks_contributing": 9}}
    block = trust.assess_trust(qc, summary, [])
    assert block["growth_rate"]["status"] == "withheld"
    assert block["growth_rate"]["blocking"][0]["source"] == "linking_gate"
    # No event rate is stored, so it is not measured, and the line still names
    # the gate.
    assert block["event_rates"]["status"] == "not_measured"
    assert "linking distance" in block["event_rates"]["line"]
    line = block["growth_rate"]["line"]
    assert "4.54" not in line
    assert "≥ 9.0 px" in line, line


# --------------------------------------------------------------------------- #
# Runs
# --------------------------------------------------------------------------- #


def test_the_easy_preset_is_usable_and_nothing_says_a_check_failed(easy_movie) -> None:
    movie, _truth = easy_movie
    result = cli.track(movie)
    block = result.qc["trust"]
    # 20 growth segments of at least five detections, under
    # trust.GROWTH_CAVEAT_SEGMENTS, and drift that could not be measured
    # (always a caveat): nothing withholds the rate.
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    assert [r["code"] for r in block["growth_rate"]["caveats"]] == ["few_tracks", "drift_not_estimable"]
    assert "only 20 growth segments, under 30" in block["growth_rate"]["line"]
    median = result.summary["growth_rate_um_min"]["median"]
    assert f"{median:.1f} µm/min" in block["growth_rate"]["line"]
    assert block["event_rates"]["status"] == "usable_with_caveats"
    assert "many_short_tracks" in block["routine_notes"]
    assert "drift_not_estimable" not in block["routine_notes"]
    verdict = result.qc["verdict"]
    assert verdict.startswith(block["growth_rate"]["line"] + " " + block["event_rates"]["line"])
    for text in (verdict, cli._summarise(result), cli._summarise(result, verbose=True)):
        assert "failed" not in text
        assert "changes the values" not in text
    # The honest statements stay.
    assert "not a validation against ground truth" in verdict
    assert "independent experiments and cells" in verdict
    # The near-ceiling sentence states the expected loss. This
    # is comet data, so the ceiling follows the linker's five-detection track
    # minimum (7.5 per minute at 2 s) and the sentence speaks of comet tracks.
    assert re.search(r"about \d+% of them at this rate are that short", verdict), verdict
    assert "7.5 per-minute track-length ceiling" in verdict, verdict


def test_a_clean_simulated_run_prints_well_under_400_words(easy_movie) -> None:
    movie, _truth = easy_movie
    report = cli._summarise(cli.track(movie))
    assert len(report.split()) < 400, len(report.split())
    lines = report.splitlines()
    # One row per quantity: the value and the status, each number once.
    assert lines[2].startswith("growth rate   "), lines[2]
    # 20 growth segments: usable with the count as its caveat, printed under it.
    assert lines[2].endswith(" · usable with caveats"), lines[2]
    assert any("[WARN] few_tracks: Only 20 growth segments" in line for line in lines[3:7]), lines
    assert any(line.startswith("event rates   ") for line in lines[4:9]), lines
    # The next step, on the last line or wrapped onto two.
    assert any(line.startswith("next: ") for line in lines[-2:]), lines
    assert any(line.startswith("notes         ") for line in lines), lines
    assert all(len(line) <= 100 for line in lines), lines


def test_the_status_invariants_hold() -> None:
    qc = {"n_tracks_analysed": 30, "pixel_size_calibration": "metadata",
          "frame_interval_calibration": "metadata"}
    summary = {"growth_rate_um_min": {"median": 12.0, "iqr": [10.0, 14.0], "n": 40,
                                      "n_tracks_contributing": 30}}
    for flags in (
        [],
        [Flag("warn", "few_tracks", "Too few. Detail.")],
        [Flag("warn", "linking_too_permissive", "Crowded; stop. Detail.")],
        [Flag("warn", "many_short_tracks", "Short. Detail.")],
    ):
        block = trust.assess_trust(qc, summary, flags)
        for quantity in trust.QUANTITIES:
            entry = block[quantity]
            assert bool(entry["blocking"]) == (entry["status"] == "withheld")
            if entry["status"] in ("usable", "not_measured"):
                assert entry["caveats"] == []
            if entry["status"] == "withheld":
                assert "12.00" not in entry["line"]
    assert trust.assess_trust(qc, summary, [Flag("warn", "many_short_tracks", "x")])[
        "routine_notes"
    ] == ["many_short_tracks"]


def test_tightening_the_gate_below_a_fast_comet_step_withholds_the_rate(easy_movie) -> None:
    """The EB3 loophole on a simulated movie: a gate tuned below the comets'
    steps piles them up against it, is caught, and the rate it produced stays
    in the summary, unprinted. The advice widens the gate 1.5 times."""
    movie, _truth = easy_movie
    result = cli.track(movie, max_distance_px=5.0)
    block = result.qc["trust"]["growth_rate"]
    assert block["status"] == "withheld"
    assert block["blocking"][0]["code"] == "linking_gate_truncates_growth"
    median = result.summary["growth_rate_um_min"]["median"]
    assert median is not None
    assert f"{median:.2f}" not in block["line"]
    report = cli._summarise(result)
    assert f"{median:.2f}" not in report
    # The next step is the linking-distance sweep at the distance the reason
    # names.
    next_line = next(line for line in report.splitlines() if line.startswith("next: "))
    assert next_line.startswith("next: mtrack check on the movie with --max-distance-px 7.5"), next_line


def _noise_movie(tmp_path: Path) -> Path:
    rng = np.random.default_rng(0)
    frames = (
        100 + rng.poisson(20, size=(30, 96, 96)) + rng.normal(0, 3, size=(30, 96, 96))
    ).clip(0, 65535).astype(np.uint16)
    path = tmp_path / "noise.tif"
    tifffile.imwrite(
        path, frames, imagej=True, resolution=(1 / 0.107, 1 / 0.107),
        metadata={"unit": "um", "finterval": 2.0, "axes": "TYX"},
    )
    return path


def test_a_movie_with_almost_no_detections_is_not_measured(tmp_path: Path) -> None:
    result = cli.track(str(_noise_movie(tmp_path)))
    n_detections = result.summary["n_detections"]
    assert n_detections < result.source.n_frames, "the fixture detects too much"
    block = result.qc["trust"]
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "not_measured"
        assert "nothing was detected" in block[quantity]["line"], block[quantity]["line"]
    report = cli._summarise(result, verbose=True)
    everything = " ".join(
        [report, result.qc["verdict"]] + [f.message for f in result.flags]
    )
    assert "unknown px" not in everything
    # No advice that presupposes comets were found.
    for phrase in ("simply slower", "too close together", "broken tracks"):
        assert phrase not in everything, phrase


def test_a_one_frame_movie_is_refused_before_tracking(tmp_path: Path) -> None:
    path = tmp_path / "still.tif"
    tifffile.imwrite(path, np.zeros((32, 32), np.uint16))
    with pytest.raises(ValueError, match="tracking needs a time series"):
        cli.track(str(path))


# --------------------------------------------------------------------------- #
# One rule, every caller
# --------------------------------------------------------------------------- #


def test_curation_flags_reach_the_trust_block_through_the_verdict() -> None:
    qc = {"n_tracks_analysed": 30, "pixel_size_calibration": "metadata",
          "frame_interval_calibration": "metadata",
          "expected_step_px_at_20um_min": 3.0}
    summary = {"growth_rate_um_min": {"median": 12.0, "iqr": [10.0, 14.0], "n": 40,
                                      "n_tracks_contributing": 30}}
    qcmod.verdict(qc, summary, [])
    assert qc["trust"]["growth_rate"]["status"] == "usable"
    flags = [Flag("warn", "curation_log_inconsistent", "Steps were skipped; replay. More.")]
    text = qcmod.verdict(qc, summary, flags)
    assert qc["trust"]["growth_rate"]["status"] == "withheld"
    assert text.startswith(qc["trust"]["growth_rate"]["line"])


def test_a_later_reassessment_without_the_calibration_keeps_the_range_finding() -> None:
    qc = {"n_tracks_analysed": 30, "pixel_size_calibration": "user",
          "frame_interval_calibration": "metadata"}
    summary = {"growth_rate_um_min": {"median": 4458.0, "n": 40, "n_tracks_contributing": 30}}
    calib = Calibration(pixel_size_um=107.0, frame_interval_s=2.0, source="user")
    qcmod.verdict(qc, summary, [], calib=calib)
    qcmod.verdict(qc, summary, [Flag("info", "human_curated", "Curated. Detail.")])
    assert qc["trust"]["growth_rate"]["blocking"][0]["code"] == "pixel_size_out_of_range"


def test_a_result_without_a_trust_block_gets_one_from_the_same_rule() -> None:
    result = Result(
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="metadata"),
        summary={"n_tracks_analysed": 30,
                 "growth_rate_um_min": {"median": 12.0, "n": 40, "n_tracks_contributing": 30}},
        qc={"pixel_size_calibration": "metadata", "frame_interval_calibration": "metadata"},
        flags=[Flag("warn", "linking_too_permissive", "Crowded. Detail.")],
    )
    block = trust.trust_for_result(result)
    assert block["growth_rate"]["status"] == "withheld"
    assert trust.withheld_sentences(block["growth_rate"]) == [
        "Crowded. (linking_too_permissive)"
    ]


def test_roundtrip_withholds_from_the_blocking_reasons(tmp_path: Path) -> None:
    # easy at seed 0 trips linking_too_permissive through its gate-width
    # trigger alone, which is a caveat: nothing is withheld, and the document
    # says so with an empty list.
    document = roundtrip.run("easy", tmp_path / "seed0", seed=0, viewer_bundle=False)
    result_path = next(e["path"] for e in document["files"] if e["key"] == "result")
    written = json.loads(Path(result_path).read_text())["qc"]["trust"]
    assert written["growth_rate"]["status"] == "usable_with_caveats"
    assert document["agreement"]["withheld_because"] == trust.withheld_sentences(
        written["growth_rate"]
    )
    assert all(len(s) <= 600 for s in document["agreement"]["withheld_because"])


def test_the_synth_receipt_holds_no_absolute_path(tmp_path: Path, capsys) -> None:
    out = tmp_path / "receipt"
    assert cli.main([
        "synth", "--preset", "easy", "--no-viewer-bundle", "--output-dir", str(out),
    ]) == 0
    printed = capsys.readouterr().out
    receipt = json.loads((out / "synth.json").read_text())
    for entry in receipt["files"]:
        assert not Path(entry["path"]).is_absolute(), entry["path"]
        assert (out / entry["path"]).is_file(), entry["path"]
    assert str(tmp_path) not in (out / "synth.json").read_text()
    # The report leads with medians and says how to see the tracks.
    assert "GROWTH RATE µm/min" in printed and "median" in printed
    assert "next: mtrack track " in printed and "--html review.html" in printed


def test_synth_writes_a_review_page_on_request(tmp_path: Path, capsys) -> None:
    page = tmp_path / "synth.html"
    assert cli.main([
        "synth", "--preset", "easy", "--no-viewer-bundle",
        "--output-dir", str(tmp_path / "s"), "--html", str(page),
    ]) == 0
    assert page.is_file() and page.stat().st_size > 10_000
    assert f"wrote {page}" in capsys.readouterr().out


def test_track_says_when_it_replaces_an_output(easy_movie, tmp_path: Path, capsys) -> None:
    out = tmp_path / "r.json"
    args = ["track", "--preset", "easy", "-o", str(out)]
    assert cli.main(args) == 0
    assert f"wrote {out}" in capsys.readouterr().out
    assert cli.main(args) == 0
    assert f"replaced {out}" in capsys.readouterr().out


def test_a_mistyped_command_gets_a_suggestion(capsys) -> None:
    assert cli.main(["trak"]) == 2
    assert "did you mean 'track'?" in capsys.readouterr().err


def test_a_non_positive_calibration_names_the_option(capsys) -> None:
    assert cli.main(["track", "--preset", "easy", "--pixel-size-um", "0"]) == 2
    err = capsys.readouterr().err
    assert "--pixel-size-um must be a positive number" in err
    assert "--pixel-size-um 0.107" in err


def test_the_written_result_carries_the_trust_block(easy_movie, tmp_path: Path) -> None:
    from mtrack import io

    movie, _truth = easy_movie
    result = cli.track(movie)
    path = io.write_result(result, tmp_path / "r.json")
    written = json.loads(path.read_text())["qc"]["trust"]
    assert written == result.qc["trust"]
    reread = io.read_result(path)
    assert trust.trust_for_result(reread) == written


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #


def test_both_assumed_axes_do_not_say_the_result_cannot_tell_which() -> None:
    from test_qc import make_points, make_result  # noqa: PLC0415

    result = make_result(make_points(30, 10))
    result.calib = Calibration(
        pixel_size_um=0.1, frame_interval_s=1.0, source="assumed",
        pixel_size_source="assumed", frame_interval_source="assumed",
    )
    flags = qcmod.assess(result)["flags"]
    message = next(f["message"] for f in flags if f["code"] == "no_calibration")
    assert "cannot say which" not in message
    assert message.startswith("Pixel size and frame interval are both unknown")


def test_the_near_ceiling_sentence_states_the_expected_loss() -> None:
    shortest, share, loss = qcmod._sampling_loss(1.5, 15.0)
    assert shortest == pytest.approx(4.0)
    assert share == pytest.approx(0.1)
    assert loss == pytest.approx(1 - math.exp(-0.1))
    sentence = qcmod._sampling_loss_sentence(1.5, 15.0)
    assert "about 10% of phases" in sentence and "dominated" not in sentence


def test_kymograph_prints_what_it_sampled_and_the_next_step() -> None:
    document = {
        "source": {"n_frames": 59},
        "rois": [{"review_status": "proposed"}, {"review_status": "accepted"}],
        "summary": {"status": "image_only", "n_rois": 2, "n_measurements": 0},
    }
    text = cli._kymograph_status(document, "kymo.html", "kymo.json")
    assert text.splitlines()[0] == (
        "kymograph: 2 lines sampled over 59 frames; 0 measurements recorded"
    )
    assert "image_only" not in text  # a code, not a cell biologist's word
    assert "1 line still proposed" in text
    assert "mtrack kymograph-apply-review kymo.json REVIEW.json" in text
    assert "--html-output" in cli._kymograph_status(document, None)


def test_every_track_option_has_help(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["track", "--help"])
    out = capsys.readouterr().out
    assert "background subtraction applied before detection" in out
    assert "--verbose" in out


def test_an_uncalibrated_comet_run_still_names_comet_rates() -> None:
    qc = {"n_tracks_analysed": 30, "comet_mode": False,
          "pixel_size_calibration": "assumed", "frame_interval_calibration": "assumed"}
    params = {"measurement_contract": {"marker_mode": "comet"}}
    block = trust.assess_trust(qc, {}, [], params=params)
    assert block["event_rates"]["line"].startswith("Comet disappearance rate withheld:")

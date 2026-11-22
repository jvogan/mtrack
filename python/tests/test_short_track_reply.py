"""The default ``mtrack track`` reply answers first, in at most 60 words."""

from __future__ import annotations

import re

import pytest

from mtrack import cli
from mtrack.types import Calibration, Result


def _words(text: str) -> int:
    """Count whitespace-delimited tokens containing a letter."""
    return sum(1 for token in text.split() if re.search(r"[A-Za-z]", token))


def _result(calibrated: bool = True) -> Result:
    source = "metadata" if calibrated else "assumed"
    return Result(
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source=source),
        summary={
            "n_detections": 1674,
            "n_tracks": 251,
            "n_tracks_analysed": 109,
            "min_track_length_frames": 5,
            "growth_rate_um_min": {
                "median": 14.2312, "iqr": [11.4011, 17.5243], "n": 110,
                "n_tracks_contributing": 109,
            } if calibrated else None,
            "track_speed_px_per_frame": {"median": 1.7012, "iqr": [1.24, 2.31], "n_tracks": 459},
            "catastrophe_freq_per_min": {
                "unexplained_termination_rate": 2.3241,
                "backgap_linked_reappearance_rate": 0.023241,
            },
        },
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"}},
        qc={
            "pixel_size_calibration": source if calibrated else "unknown",
            "frame_interval_calibration": source if calibrated else "unknown",
            "comet_mode": True,
            "linking_distance_px": 11.63,
            "expected_step_px_at_20um_min": 6.23,
        },
        flags=[],
    )


def test_the_reply_opens_on_the_growth_rate_with_its_status() -> None:
    text = cli._short_reply(_result())
    first = text.splitlines()[0]
    assert first.startswith("Growth rate: 14.2 µm/min")
    assert "usable" in first and "110 segments, 109 tracks" in first
    assert "14.23" not in text  # one decimal everywhere
    assert _words(text) <= 60
    assert sum(line.startswith("Next:") for line in text.splitlines()) == 1


def test_a_movie_without_calibration_opens_on_px_per_frame_and_what_is_missing() -> None:
    text = cli._short_reply(_result(calibrated=False))
    first = text.splitlines()[0]
    assert first.startswith("Track speed: 1.7 px/frame")
    assert "pixel size and frame interval unknown" in first
    assert "--pixel-size-um" in first
    assert "0.107" not in text and "for example" not in text
    assert _words(text) <= 60


def test_an_uncalibrated_run_is_sent_to_calibrate_first() -> None:
    """The old step, the run with --verbose alone, withheld every rate again when pasted."""
    args = cli._build_parser().parse_args(["track", "movie.tif", "--max-frames=40"])
    text = cli._short_reply(_result(calibrated=False), args=args)
    assert text.splitlines()[-1] == (
        "Next: For µm/min, replace UM_PER_PIXEL and SECONDS_PER_FRAME with your microscope's values "
        "and run mtrack track movie.tif --max-frames=40 "
        "--pixel-size-um=UM_PER_PIXEL --frame-interval-s=SECONDS_PER_FRAME --verbose"
    ), text
    # The blanks may be pasted as they are. Line 1 names what is unknown; the command alone carries the flags.
    assert text.splitlines()[0].endswith("; pixel size and frame interval unknown."), text
    assert "--pixel-size-um" not in text.splitlines()[0], text
    assert _words(text) <= 60, text
    calibrated = cli._short_reply(_result(), args=args).splitlines()[-1]
    assert calibrated.endswith("--max-frames=40 --verbose") and "UM_PER_PIXEL" not in calibrated, calibrated


def test_the_calibration_step_names_no_value_the_file_did_not_give() -> None:
    from mtrack import trust

    block = trust.assess_trust(
        _result(calibrated=False).qc, _result(calibrated=False).summary, [],
        calib=_result(calibrated=False).calib,
    )
    for quantity in ("growth_rate", "event_rates"):
        step = block[quantity].get("next_step", "")
        assert "0.107" not in step and "for example" not in step


def test_no_next_step_points_at_caveats_printed_elsewhere() -> None:
    from mtrack import qc as qc_module

    assert "caveats above" not in open(cli.__file__.replace("cli.py", "trust.py")).read()
    assert "growth line states" not in open(qc_module.__file__).read()


def test_a_trust_line_of_an_unexpected_shape_gives_the_status_alone() -> None:
    """A line this code cannot read may name the
    number its status withholds, so the short reply prints the status only."""
    from mtrack.trust import TRUST_RULES_REVISION

    from mtrack.types import Flag

    result = _result()
    result.flags = [Flag("warn", "linking_too_permissive", "Crowded. Detail.")]
    cli._summarise(result)  # fills qc.trust
    trust = result.qc.get("trust") or cli._result_trust(result, result.qc)
    trust = {key: dict(value) if isinstance(value, dict) else value for key, value in trust.items()}
    assert trust["growth_rate"]["status"] == "withheld"
    trust["growth_rate"]["line"] = "Growth rate withheld 5.40 µm/min"
    result.qc["trust"] = trust
    result.qc["trust_rules_revision"] = TRUST_RULES_REVISION
    text = cli._short_reply(result)
    assert "5.40" not in text, text
    assert text.splitlines()[0] == "Growth rate withheld (110 segments, 109 tracks).", text


def test_event_rates_without_a_table_print_one_decimal() -> None:
    text = cli._short_reply(_result())
    line = next(line for line in text.splitlines() if line.startswith("Comet disappearance rate"))
    assert line.startswith("Comet disappearance rate: 2.3 per min of tracked growth"), line
    assert "2.32" not in text and "0.0232" not in text


def test_a_withheld_rate_keeps_its_counts_and_an_unknown_error_is_said() -> None:
    from mtrack.types import Flag

    result = _result()
    result.flags = [Flag("warn", "linking_too_permissive", "Crowded. Detail.")]
    first = cli._short_reply(result).splitlines()[0]
    assert first.startswith("Growth rate withheld (110 segments, 109 tracks)"), first
    assert "14.2" not in first
    slow = _result()
    slow.qc["expected_step_px_at_20um_min"] = 1.0
    first = cli._short_reply(slow).splitlines()[0]
    assert "error" in first, first


#: A flag per input the simulation does not cover, with the opening its
#: real message has (``qc._roi_restricted_flag``, ``cli`` for a z-stack,
#: ``curation`` for a curated result).
UNCOVERED_FLAGS = {
    "roi_restricted": "Region of interest only; divide per-area values by its area.",
    "z_projection_2d": "The focal planes were merged into one image; treat speeds as 2-D estimates.",
    "human_curated": "This result was curated after tracking; cite the curation log with its numbers.",
}


@pytest.mark.parametrize("code", sorted(UNCOVERED_FLAGS))
def test_an_input_the_simulation_does_not_cover_states_no_error_on_line_1(code) -> None:
    """The trust line withholds the simulated error on these runs, so line 1 does too."""
    from mtrack.types import QC_FLAG_LEVELS, Flag

    assert "±" in cli._short_reply(_result()).splitlines()[0]
    result = _result()
    result.flags = [Flag(QC_FLAG_LEVELS[code], code, f"{UNCOVERED_FLAGS[code]} Detail.")]
    first = cli._short_reply(result).splitlines()[0]
    assert first.startswith("Growth rate: 14.2 µm/min, usable with caveats (110 segments, 109 tracks)"), first
    assert "±" not in first, first
    assert first.endswith("; expected error unknown."), first
    row = cli._growth_value_with_error(
        "median 14.23 µm/min", result.qc, result.summary, [{"code": code, "reason": "Detail."}]
    )
    assert row == "median 14.23 µm/min", row


@pytest.mark.parametrize("code", sorted(UNCOVERED_FLAGS))
def test_line_1_gives_the_first_part_of_a_two_part_caveat(code) -> None:
    """The first part is the caveat; the advice after "; " stays in --verbose."""
    from mtrack.types import QC_FLAG_LEVELS, Flag

    result = _result()
    result.flags = [Flag(QC_FLAG_LEVELS[code], code, f"{UNCOVERED_FLAGS[code]} Detail.")]
    caveat, advice = UNCOVERED_FLAGS[code].rstrip(".").split("; ")
    if code == "z_projection_2d":
        # The growth line says what 2-D does to a speed, not how the image was made.
        from mtrack import trust

        caveat = trust.Z_GROWTH_CAVEAT.rstrip(".").split("; ")[0]
    first = cli._short_reply(result).splitlines()[0]
    assert first == (
        "Growth rate: 14.2 µm/min, usable with caveats (110 segments, 109 tracks); "
        f"{caveat[0].lower()}{caveat[1:]}; expected error unknown."
    ), first
    assert advice not in first


def test_line_1_gives_a_one_part_caveat_whole() -> None:
    from mtrack.types import QC_FLAG_LEVELS, Flag

    result = _result()
    result.flags = [Flag(QC_FLAG_LEVELS["low_snr"], "low_snr", "Detections are faint against the background. Detail.")]
    first = cli._short_reply(result).splitlines()[0]
    assert first == (
        "Growth rate: 14.2 µm/min ±7%, usable with caveats (110 segments, 109 tracks); "
        "detections are faint against the background."
    ), first


def test_a_line_whose_caveat_is_not_the_blocks_first_gives_its_last_clause() -> None:
    from mtrack.trust import TRUST_RULES_REVISION
    from mtrack.types import QC_FLAG_LEVELS, Flag

    result = _result()
    result.flags = [Flag(QC_FLAG_LEVELS["low_snr"], "low_snr", "Detections are faint. Detail.")]
    cli._summarise(result)  # fills qc.trust
    trust = {key: dict(value) if isinstance(value, dict) else value
             for key, value in cli._result_trust(result, result.qc).items()}
    line = trust["growth_rate"]["line"]
    assert line.endswith("; detections are faint."), line
    trust["growth_rate"]["line"] = line.replace("detections are faint", "the stored caveat; its advice")
    result.qc["trust"] = trust
    result.qc["trust_rules_revision"] = TRUST_RULES_REVISION
    first = cli._short_reply(result).splitlines()[0]
    assert first.endswith("(110 segments, 109 tracks); its advice."), first


def test_the_inference_notes_shorten_to_keep_the_budget() -> None:
    result = _result()
    result.params["axes_inference"] = {"axis": "T", "basis": " ".join(["word"] * 120)}
    text = cli._short_reply(result)
    assert _words(text) <= 60, text
    assert "Axes: planes read as time; pass --axes ZYX" in text


#: The control neuron's biology rows (DMSO_220412_cell0004), as mtrack.biology wrote them.
CONTROL_BIOLOGY = {
    "measurements": {
        "growth_lifetime": {"value": 8.0, "status": "usable"},
        "growth_length": {"value": 2.8, "status": "usable"},
        "comet_density": {"value": 33.5, "status": "usable_with_caveats",
                          "caveats": ["up to 41% of marks in bright regions are noise"]},
        "appearance_rate": {"value": 137.8},
        "comet_disappearance": {"value": 7.156779, "n": {"endings": 1062}},
        "growth_away_from_body": {"value": 86.0},
        "orientation": {"value": 0.071},
        "speed_by_region": {"value": 19.8, "cell_body": {"median": 19.8}, "processes": {"median": 19.9}},
    },
}


def test_the_reply_on_every_biology_row_keeps_to_sixty_words() -> None:
    """Check the word budget for the control-neuron reply above its output paths."""
    result = _result()
    result.params["marker_inference"] = {"guess": "comet", "applied": "comet"}
    text = cli._short_reply(result, CONTROL_BIOLOGY)
    lines = text.splitlines()
    assert len(text.split()) <= 60, text
    assert lines[1].startswith("Comet disappearance rate: 7.2 per min of "), text
    assert lines[2:] == [
        "86.0% of growth segments in processes head away from the cell body.",
        "Marker: EB comets, judged from the image.",
        "Next: --verbose prints every measurement with its spread.",
    ], text
    for gone in ("Tracked growth", "Comet density", "New comets", "Growth direction", "Speed in cell body"):
        assert gone not in text, gone


def test_a_marker_the_caller_named_is_said_and_an_unmeasured_direction_prints_no_line() -> None:
    """With --marker-mode comet named, the reply must say what it tracked."""
    rows = {key: value for key, value in CONTROL_BIOLOGY["measurements"].items() if key != "growth_away_from_body"}
    rows["growth_away_from_body"] = {"value": None}
    args = cli._build_parser().parse_args(["track", "movie.tif", "--marker-mode=comet"])
    text = cli._short_reply(_result(), {"measurements": rows}, args=args)
    assert "Marker: EB comets, as you named it." in text.splitlines(), text
    assert "cell body" not in text and "Not measured" not in text and _words(text) <= 60, text
    assert "Marker" not in cli._short_reply(_result(), {"measurements": rows})


def test_an_uncalibrated_run_withholds_in_one_short_sentence() -> None:
    """Check that the withheld-growth reply names the decisive reason concisely."""
    rows = {key: {"value": None, "withheld": "no calibration"} for key in CONTROL_BIOLOGY["measurements"]}
    text = cli._short_reply(_result(calibrated=False), {"measurements": rows})
    assert "Pixels and frames only; µm and seconds need calibration." in text.splitlines(), text
    assert "lifetime" not in text, text

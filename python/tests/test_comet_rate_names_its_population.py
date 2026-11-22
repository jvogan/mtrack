"""The comet disappearance rate names the growth it divides by and the endings it counts.

The rate is a constant hazard over growth after each kept comet's n-th
detection, n being the track minimum (``dynamics.catastrophe.risk_set``). It
was printed "per min of tracked growth", which is the denominator of the other
stored figure, endings over all tracked growth time: on the control neuron
1,062 endings over 222 min is 4.8, not the 7.2 printed. The unit is built from
the result's own risk set each time it is printed, so a saved result prints it
too.
"""

from __future__ import annotations

import json

import pytest

from mtrack import cli, dynamics, io, trust
from mtrack.types import Calibration, Flag, Result

COMETS = Flag(
    "info", "segments_from_comets",
    "EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe.",
)


def _result(qualifying: int, endings: int, rate: float) -> Result:
    """The control neuron's event numbers (1 s frames), as its result file holds them."""
    return Result(
        calib=Calibration(pixel_size_um=0.147, frame_interval_s=1.0, source="metadata"),
        summary={
            "n_detections": 20000,
            "n_tracks": 1373,
            "n_tracks_analysed": 1147,
            "min_track_length_frames": qualifying,
            "growth_rate_um_min": {"median": 19.8, "iqr": [16.3, 23.3], "n": 1224,
                                   "n_tracks_contributing": 1147},
            "catastrophe_freq_per_min": {
                "upper": rate, "unexplained_termination_rate": rate,
                "lower": 0.593102, "backgap_linked_reappearance_rate": 0.593102,
                "excluding_border_terminations": 7.067778,
                "convention": "per minute of growth",
            },
            "dynamics": {
                "comet_mode": True,
                "time_growth_for_fcat_min": 221.98,
                "catastrophe": {
                    "n_events_upper": endings,
                    "events_over_all_growth_time": {"upper_per_min": 4.784143},
                    "risk_set": {
                        "estimator": "left_truncated_discrete_constant_hazard",
                        "qualifying_detections": qualifying,
                        "n_events_upper": endings,
                        "intervals_at_risk_upper": 9445,
                        "exposure_at_risk_min": 157.416667,
                    },
                },
            },
        },
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"}},
        qc={
            "pixel_size_calibration": "metadata",
            "frame_interval_calibration": "metadata",
            "comet_mode": True,
            "linking_distance_px": 11.63,
            "expected_step_px_at_20um_min": 2.2,
        },
        flags=[COMETS],
    )


def _disappearance_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("Comet disappearance rate"))


def test_the_control_neuron_line_names_the_detection_and_the_endings() -> None:
    line = _disappearance_line(cli._short_reply(_result(5, 1062, 7.156779)))
    assert line == (
        "Comet disappearance rate: 7.2 per min of growth after a comet's fifth detection "
        "(1,062 endings); usable with caveats."
    ), line
    assert "tracked growth" not in line


def test_a_track_minimum_of_eight_is_named_eighth() -> None:
    line = _disappearance_line(cli._short_reply(_result(8, 699, 7.110163)))
    assert line.startswith(
        "Comet disappearance rate: 7.1 per min of growth after a comet's eighth detection (699 endings);"
    ), line


def test_the_biology_row_gives_the_same_line_in_at_most_twenty_words() -> None:
    """The caveat clause would run the sentence to 25 words; it stays in --verbose."""
    result = _result(5, 1062, 7.156779)
    biology_doc = {"measurements": {"comet_disappearance": {"value": 7.156779, "n": {"endings": 1062}}}}
    line = _disappearance_line(cli._short_reply(result, biology_doc))
    assert line == (
        "Comet disappearance rate: 7.2 per min of growth after a comet's fifth detection "
        "(1,062 endings); usable with caveats."
    ), line


def test_the_trust_line_and_the_verbose_row_name_both_exposures() -> None:
    result = _result(5, 1062, 7.156779)
    line = trust.trust_for_result(result)["event_rates"]["line"]
    assert line.startswith(
        "Comet disappearance rate usable with caveats: 7.16 comets stop being tracked per minute "
        "of growth after a comet's fifth detection (1,062 endings), 7.07 without edge endings, "
        "0.593 back-gap reappearances per minute of tracked growth"
    ), line
    # The CLI and the connector split the line at its first "; ".
    name, _words, phrase, reason = cli._split_trust_line(trust.trust_for_result(result)["event_rates"])
    assert phrase.endswith("per minute of tracked growth") and reason.startswith("EB comets")
    report = cli._summarise(result, verbose=True)
    assert "7.16 stop being tracked per min of growth after a comet's fifth detection (1,062 endings)" in (
        " ".join(report.split())
    ), report


@pytest.mark.parametrize(
    ("n", "word"),
    [(1, "first"), (5, "fifth"), (8, "eighth"), (12, "twelfth"), (13, "13th"),
     (21, "21st"), (22, "22nd"), (23, "23rd"), (111, "111th"), (112, "112th")],
)
def test_ordinals_are_words_to_twelfth_then_digits(n: int, word: str) -> None:
    assert dynamics.detection_ordinal(n) == word


def test_without_a_risk_set_the_unit_stays_tracked_growth() -> None:
    assert dynamics.ending_rate_unit(None, 40) == "per min of tracked growth"
    assert dynamics.ending_rate_unit(5, 1) == "per min of growth after a comet's fifth detection (1 ending)"
    assert dynamics.ending_rate_unit(5.0, None, minute="minute") == (
        "per minute of growth after a comet's fifth detection"
    )
    assert dynamics.ending_rate_unit(True, 3) == "per min of tracked growth"


def test_the_relation_says_a_falling_rate_reads_low() -> None:
    relation = dynamics.ENDING_RATE_RELATION
    assert "20-82% high if the ending rate rises with comet age" in relation
    assert "22-34% low if it falls" in relation


def test_a_result_saved_with_the_old_phrase_prints_the_new_one(tmp_path) -> None:
    """A file written under trust revision 12 stored "per minute of tracked growth"."""
    from mtrack import synth

    movie, _ = synth.simulate_preset("easy", n_frames=30)
    path = io.write_result(cli.track(movie, compute_hash=False), tmp_path / "old.json")
    doc = json.loads(path.read_text())
    stored = doc["qc"]["trust"]["event_rates"]
    risk = doc["summary"]["dynamics"]["catastrophe"]["risk_set"]
    assert "comets stop being tracked per minute of growth after a comet's fifth detection" in stored["line"]
    rate = trust._fmt_rate(doc["summary"]["catastrophe_freq_per_min"]["upper"])
    old_line = stored["line"].replace(
        f"{rate} comets stop being tracked per minute of growth after a comet's fifth detection "
        f"({risk['n_events_upper']:,} endings)",
        f"{rate} comets stop being tracked per minute of tracked growth",
    )
    assert old_line != stored["line"]
    stored["line"] = old_line
    doc["qc"]["trust_rules_revision"] = 12
    doc["result_id"] = io._document_result_identity(doc)  # as the old build wrote it
    path.write_text(json.dumps(doc))

    old = io.read_result(path)
    line = trust.trust_for_result(old)["event_rates"]["line"]
    assert f"{rate} comets stop being tracked per minute of growth after a comet's fifth detection" in line
    reply = _disappearance_line(cli._short_reply(old))
    assert reply.startswith(
        "Comet disappearance rate: "
        f"{doc['summary']['catastrophe_freq_per_min']['upper']:.1f} per min of growth after a "
        f"comet's fifth detection ({risk['n_events_upper']:,} endings)"
    ), reply


def test_the_endings_helper_returns_the_rate_s_numerator() -> None:
    """mtrack.dynamics.comet_disappearance_endings gives the endings the risk set counts."""
    from mtrack import synth

    movie, _ = synth.simulate_preset("easy", n_frames=40)
    result = cli.track(movie, compute_hash=False)
    risk = result.summary["dynamics"]["catastrophe"]["risk_set"]
    endings = dynamics.comet_disappearance_endings(
        result.points, result.segments, result.summary,
        n_frames=result.source.n_frames, shape_yx=(result.source.height_px, result.source.width_px),
    )
    assert list(endings.columns) == ["track_id", "frame", "y_px", "x_px", "at_field_edge"]
    assert len(endings) == risk["n_events_upper"] > 0
    assert int((~endings["at_field_edge"]).sum()) == risk["n_events_excluding_border"]
    window = result.summary["dynamics"]["catastrophe"]["movie_end_window_frames"]
    assert endings["frame"].max() < result.source.n_frames - 1 - window

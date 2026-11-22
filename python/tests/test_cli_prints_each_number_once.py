"""Check that each command-line rate has one value, unit spelling and status on one row.
Print a shared reason once. ``mtrack synth`` prints the opening sentence of
growth-rate flags and the codes of the other flags. ``--verbose`` prints the complete
messages.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mtrack import cli
from mtrack import roundtrip
from mtrack.types import Calibration, Flag, Result


def _result(flags=(), **qc) -> Result:
    return Result(
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="metadata"),
        summary={
            "n_detections": 1674,
            "n_tracks": 251,
            "n_tracks_analysed": 109,
            "min_track_length_frames": 5,
            "mean_track_duration_s": 24.6,
            "growth_rate_um_min": {
                "median": 14.2312, "iqr": [11.4011, 17.5243], "n": 110,
                "n_tracks_contributing": 109,
            },
            "catastrophe_freq_per_min": {
                "unexplained_termination_rate": 2.3241,
                "backgap_linked_reappearance_rate": 0.023241,
                "convention": "per minute of growth",
            },
        },
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"}},
        qc={
            "pixel_size_calibration": "metadata",
            "frame_interval_calibration": "metadata",
            "comet_mode": True,
            "linking_distance_px": 11.63,
            "linking_distance_um": 1.244,
            "expected_step_px_at_20um_min": 6.23,
            **qc,
        },
        flags=list(flags),
    )


ZIGZAG = Flag(
    "warn", "noise_dominated_tracking",
    "Some tracks zigzag, so the growth rate is given with its range across settings. More.",
)
COMETS = Flag(
    "info", "segments_from_comets",
    "EB comets mark only growing ends, so shrinkage and rescue cannot be measured. More.",
)


def _answer_block(report: str) -> str:
    """The lines from the growth rate to ``next:``, where the numbers are."""
    lines = report.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("growth rate"))
    end = next(i for i, line in enumerate(lines) if line.startswith("next: "))
    return "\n".join(lines[start:end])


def test_the_growth_rate_and_event_rates_print_each_number_once() -> None:
    report = cli._summarise(_result([ZIGZAG, COMETS]))
    block = _answer_block(report)
    for number in ("14.23", "11.40", "17.52", "109 tracks", "110 segments", "2.32", "0.0232"):
        assert block.count(number) == 1, (number, block)
    lines = block.splitlines()
    assert lines[0] == (
        "growth rate   14.23 µm/min ±7% · IQR 11.40–17.52 · 110 segments in 109 tracks "
        "· usable with caveats"
    ), lines[0]
    # The flag opening that qualifies the growth rate is beneath its row.
    assert " ".join(" ".join(lines[1:3]).split()) == (
        "[WARN] noise_dominated_tracking: Some tracks zigzag, so the growth rate "
        "is given with its range across settings."
    ), lines[1:3]
    assert lines[3] == (
        "event rates   2.32 stop being tracked · 0.0232 back-gap reappearances /min "
        "· usable with caveats"
    ), lines[3]
    # A flag that affects only the event rates prints its code.
    assert "event flags   segments_from_comets" in block


def test_the_output_spells_the_micrometre_one_way() -> None:
    report = cli._summarise(_result([ZIGZAG, COMETS]))
    assert "µm/px" in report and "µm/min" in report
    assert not re.search(r"\bum\b|\bum/", report), report


def test_a_reason_shared_by_both_quantities_is_printed_once() -> None:
    crowded = Flag(
        "warn", "linking_too_permissive",
        "Crowded spots make speeds and rates unreliable. More.",
    )
    report = cli._summarise(
        _result(
            [crowded],
            fraction_detections_with_same_frame_neighbour_inside_gate=0.5,
        )
    )
    block = _answer_block(report)
    assert block.lower().count("crowded spots") == 1, block
    assert "event rates   withheld: same reason" in block
    assert "14.23" not in report


def test_the_next_line_points_a_linking_reason_to_mtrack_check() -> None:
    crowded = Flag(
        "warn", "linking_too_permissive",
        "Crowded spots make speeds and rates unreliable. More.",
    )
    result = _result(
        [crowded], fraction_detections_with_same_frame_neighbour_inside_gate=0.5
    )
    args = cli._build_parser().parse_args(
        ["track", "eb3.tif", "--frames", "0:59", "--html", "out.html"]
    )
    report = cli._summarise(
        result, check_command=lambda distance: cli._check_command_text(args, distance)
    )
    next_line = next(line for line in report.splitlines() if line.startswith("next: "))
    # With the command line, the next row is the command with this run's
    # options, on one line to paste, and no second row repeats it.
    assert next_line == "next: mtrack check eb3.tif --frames=0:59 --max-distance-px=8.8", next_line
    assert "check: " not in report
    # Without the command line (Python, apply-curation) it still names the check.
    plain = cli._summarise(result)
    assert "mtrack check on the movie with --max-distance-px 8.8" in plain


def test_a_trust_line_of_another_shape_prints_the_status_alone() -> None:
    """A line of another shape cannot be checked for the number it must not
    print, so it is not printed."""
    entry = {"status": "withheld", "line": "Something unexpected, 14.87 µm/min"}
    assert cli._split_trust_line(entry) is None
    assert cli._quantity_rows("growth rate", entry, None) == ["growth rate   withheld"]


# --------------------------------------------------------------------------- #
# mtrack synth
# --------------------------------------------------------------------------- #


def test_mtrack_synth_groups_its_flags_and_verbose_prints_them_in_full(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "synth"
    assert cli.main(["synth", "--preset", "easy", "-o", str(out), "--no-viewer-bundle"]) == 0
    short = capsys.readouterr().out
    document = json.loads((out / "synth.json").read_text(encoding="utf-8"))
    flags = document["qc_flags"]
    assert flags
    assert cli._SYNTH_FLAGS_HEADING not in short
    assert "--verbose prints every flag in full" in short
    from mtrack.trust import FLAG_EFFECTS

    flat = " ".join(short.split())
    for flag in flags:
        # Every code is printed; only a flag that affects the growth rate
        # prints its opening sentence, and no flag prints in full.
        assert flag["code"] in short
        effects = FLAG_EFFECTS.get(flag["code"]) or {}
        if effects.get("growth_rate") is not None:
            opening = flag["message"].partition(". ")[0]
            assert f"{flag['code']}: {opening}" in flat
        if ". " in flag["message"]:
            assert " ".join(flag["message"].split()) not in flat
    # Lines that carry a path are as long as the path; the rest fit 100 columns.
    assert all(
        len(line) <= 100 for line in short.splitlines()
        if not line.startswith(("next: ", "wrote "))
    )

    # --verbose prints the summary's own full list. The document is the one
    # just written, so the run is not repeated.
    def written(*_args, **_kwargs):
        return document, out / "synth.json"

    monkeypatch.setattr(roundtrip, "_run_and_write_document", written)
    assert cli.main(
        ["synth", "--preset", "easy", "-o", str(out), "--no-viewer-bundle", "--verbose"]
    ) == 0
    full = capsys.readouterr().out
    assert cli._SYNTH_FLAGS_HEADING in full
    for flag in flags:
        assert f"{flag['code']}: {flag['message']}" in full

    # Beside a withheld rate the verbose report prints each flag's opening
    # sentence: a full message can quote the number the status hides.
    from mtrack.trust import flag_opening

    hidden = json.loads(json.dumps(document))
    hidden["agreement"]["withheld_because"] = ["Crowded."]
    report = roundtrip.summarise(hidden)
    assert cli._SYNTH_FLAGS_HEADING not in report
    for flag in flags:
        opening = flag_opening(flag["message"])
        assert f"{flag['code']}: {opening}" in report
        if opening != flag["message"].strip():
            assert flag["message"] not in report
    assert len(short.split()) < len(full.split())

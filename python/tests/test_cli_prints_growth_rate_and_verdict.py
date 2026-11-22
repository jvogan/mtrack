"""The printed summary answers "what is my growth rate, and can I trust it".

Before these lines existed, ``mtrack track`` on the Zenodo EB3 movie printed
"track path speed (noise-sensitive): not reported", and the fitted rate and
the QC verdict were only in the JSON. Every value printed here is read from
the result; these tests build results by hand so each branch is checked
against numbers the test chose.

The layout puts the answer first: one line for the movie and its
calibration, a blank line, the growth-rate row (index 2) with its value and
status, the event-rate row in the same form, the tracking counts, the flag
codes, then what to do next. Each number is printed once; ``--verbose`` adds
the detail lines, every flag in full and the verdict.
"""

from __future__ import annotations

from typing import Any

from mtrack import cli
from mtrack.types import Calibration, Flag, Result

VERDICT = (
    "Median growth rate is 5.4 um/min (IQR 4.1-6.5) from 1297 segments across "
    "1156 tracks; quote n as the 1156 tracks."
)


def _result(**overrides: Any) -> Result:
    summary = {
        "n_detections": 16204,
        "n_tracks": 2106,
        "n_tracks_analysed": 1188,
        "min_track_length_frames": 5,
        "mean_track_duration_s": 129.0,
        "growth_rate_um_min": {
            "median": 5.404563,
            "iqr": [4.127132, 6.54903],
            "n": 1297,
            "n_tracks_contributing": 1156,
        },
    }
    summary.update(overrides.pop("summary", {}))
    params = {"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"}}
    params.update(overrides.pop("params", {}))
    return Result(
        calib=Calibration(pixel_size_um=0.266667, frame_interval_s=10.0001, source="metadata"),
        summary=summary,
        params=params,
        qc={
            "pixel_size_calibration": "metadata",
            "frame_interval_calibration": "metadata",
            "verdict": VERDICT,
            **overrides.pop("qc", {}),
        },
        flags=overrides.pop("flags", []),
    )


def test_the_growth_rate_follows_the_calibration_with_its_spread_and_both_counts() -> None:
    lines = cli._summarise(_result()).splitlines()

    assert lines[0].endswith("0.266667 µm/px · 10.0001 s/frame (metadata)"), lines[0]
    assert lines[2] == (
        "growth rate   5.40 µm/min · IQR 4.13–6.55 · 1297 segments in 1156 tracks "
        "· usable with caveats"
    ), lines[2]
    # A result with no recorded step per frame has no expected error, so
    # its growth rate carries that caveat.
    next_line = next(line for line in lines if line.startswith("next: "))
    assert next_line.startswith("next: compare cells and experiments"), next_line
    counts = next(line for line in lines if line.startswith("tracking "))
    assert counts.endswith("16204 detections · 2106 linked tracks, 1188 analysed"), counts
    assert all(len(line) <= 100 for line in lines), lines
    # The detail lines moved to --verbose.
    assert "mean track duration" not in "\n".join(lines)
    assert "mean track duration: 129.0 s" in cli._summarise(_result(), verbose=True)


def test_a_labelled_tip_run_names_its_own_feature() -> None:
    result = _result(params={"measurement_contract": {"marker_mode": "labelled_tip"}})
    lines = cli._summarise(result).splitlines()
    assert lines[2].startswith("growth rate   5.40 µm/min"), lines[2]
    assert next(line for line in lines if line.startswith("tracking ")).startswith(
        "tracking      labelled tips · "
    )
    assert "  growth rate (fitted labelled-tip growth segments)" in cli._summarise(
        result, verbose=True
    ).splitlines()


def test_the_verdict_is_printed_after_the_flags_with_verbose() -> None:
    flags = [
        Flag("warn", "many_short_tracks", "918 of 2106 linked tracks were removed."),
        Flag("info", "segments_from_comets", "EB comets mark growing ends only."),
    ]
    lines = cli._summarise(_result(flags=flags), verbose=True).splitlines()

    last_flag = max(i for i, line in enumerate(lines) if line.startswith("  ["))
    assert lines[last_flag + 1] == f"verdict: {VERDICT}"
    # Without --verbose the verdict, which opens with the trust lines already
    # printed at the top, is left out and the report says how to get it.
    short = cli._summarise(_result(flags=flags))
    assert "verdict:" not in short
    assert "--verbose" in short


def test_a_withheld_rate_says_why_instead_of_a_number() -> None:
    flags = [Flag("warn", "linking_too_permissive", "Crowded. Detail.")]
    report = cli._summarise(_result(flags=flags))
    lines = report.splitlines()

    # The status, the code and the reason, from the flag's opening sentence.
    assert lines[2].startswith("growth rate   withheld (linking_too_permissive): crowded"), lines[2]
    # The result holds no event estimate, so the event rates are not measured
    # (a status of their own), not withheld.
    assert lines[3].startswith("event rates   not measured: "), lines[3]
    assert "5.40" not in report
    assert lines[-1].startswith("next: ")
    # The path speed rests on the same tracks, so it is not offered instead.
    assert "path speed" not in report


def test_verbose_prints_no_full_flag_message_beside_a_withheld_number() -> None:
    """A full flag message can quote the number its status withholds: a review
    found the event rate in the sampling-ceiling flag and the median in
    implausible_speed. Beside a withheld quantity --verbose prints each flag's
    opening sentence and says where the full messages are."""
    flags = [
        Flag("warn", "linking_too_permissive", "Crowded. The median is 5.40 µm/min."),
        Flag("info", "segments_from_comets", "Comets only. An apparent 1.84 per minute."),
    ]
    report = cli._summarise(_result(flags=flags), verbose=True)
    assert "5.40" not in report, report
    assert "1.84" not in report, report
    assert "[WARN] linking_too_permissive: Crowded." in report
    assert "full flag messages: qc.flags in the result file" in report
    default = cli._summarise(_result(flags=flags))
    assert "(--verbose prints each flag's opening sentence and the QC verdict)" in default


def test_verbose_prints_full_flag_messages_when_no_number_is_withheld() -> None:
    flags = [Flag("info", "segments_from_comets", "Comets only. The detail a reader asked for.")]
    report = cli._summarise(_result(flags=flags), verbose=True)
    assert "Comets only. The detail a reader asked for." in report
    assert "full flag messages" not in report
    assert "(--verbose prints every flag in full and the QC verdict)" in cli._summarise(
        _result(flags=flags)
    )


def test_a_trust_line_of_an_unexpected_shape_prints_the_status_alone() -> None:
    """A stored line this code cannot read cannot be checked for the number
    it must not print, so the row gives the status and nothing else."""
    result = _result(flags=[Flag("warn", "linking_too_permissive", "Crowded. Detail.")])
    cli._summarise(result)  # fills qc.trust
    trust = result.qc.get("trust") or cli._result_trust(result, result.qc)
    trust = {key: dict(value) if isinstance(value, dict) else value for key, value in trust.items()}
    trust["growth_rate"]["line"] = "Growth rate withheld 5.40 µm/min"
    result.qc["trust"] = trust
    result.qc["trust_rules_revision"] = cli_trust_revision()
    for verbose in (False, True):
        report = cli._summarise(result, verbose=verbose)
        assert "5.40" not in report, report
        assert any(line == "growth rate   withheld" for line in report.splitlines()), report


def cli_trust_revision() -> int:
    from mtrack.trust import TRUST_RULES_REVISION

    return TRUST_RULES_REVISION


def test_a_skipped_dynamics_stage_is_quoted_from_the_result() -> None:
    reason = (
        "Dynamic-instability segmentation was not run because labelled-tip "
        "polarity is unresolved."
    )
    result = _result(
        summary={"growth_rate_um_min": None, "dynamics": {"status": "skipped", "reason": reason}},
        params={"measurement_contract": {"marker_mode": "labelled_tip", "dynamics_status": "withheld"}},
    )
    lines = cli._summarise(result).splitlines()
    row = " ".join(" ".join(lines[2:4]).split())
    assert row == (
        "growth rate not measured: dynamic-instability segmentation was not run "
        "because labelled-tip polarity is unresolved."
    ), row


def test_a_fit_with_no_segment_says_so() -> None:
    result = _result(
        summary={"growth_rate_um_min": None},
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "completed_no_segments"}},
    )
    lines = cli._summarise(result).splitlines()
    assert lines[2] == (
        "growth rate   not measured: the phase fit kept no segment from any track."
    ), lines[2]


def test_a_flag_that_names_the_overlay_says_where_it_is() -> None:
    message = "OPEN THE DETECTION OVERLAY AND COUNT COMETS BY EYE."
    flags = [Flag("warn", "detection_count_threshold_dependent", message)]
    result = _result(flags=flags)

    # The default output wraps at 100 columns, so compare the words.
    without_page = " ".join(cli._summarise(result).split())
    assert (
        f"{message} (The detection overlay is the Detections layer of the review "
        "page that mtrack track --html PAGE.html writes.)"
    ) in without_page

    with_page = " ".join(cli._summarise(result, html_path="out/eb3.html").split())
    assert f"{message} (The detection overlay is the Detections layer of out/eb3.html.)" in with_page
    # Only the printed copy changes; the stored message is QC's.
    assert result.flags[0].message == message


def test_a_flag_without_the_overlay_is_printed_as_stored() -> None:
    flags = [Flag("warn", "many_short_tracks", "918 of 2106 linked tracks were removed.")]
    # A routine note prints its code by default and its message with --verbose.
    assert "notes         many_short_tracks" in cli._summarise(_result(flags=flags))
    report = cli._summarise(_result(flags=flags), verbose=True)
    assert "  [WARN] many_short_tracks: 918 of 2106 linked tracks were removed.\n" in report + "\n"
    assert "Detections layer" not in report


def test_a_curated_summary_counts_kept_rejected_and_analysed() -> None:
    result = _result(
        summary={"n_tracks": 1187, "n_tracks_analysed": 1187},
        qc={"curation": {"n_rejected": 1, "n_tracks_before": 1188, "n_tracks_after": 1188}},
    )
    curated = cli._summarise(result, curated=True)
    assert "1187 analysed tracks kept, 1 rejected of 1188 analysed before curation" in " ".join(
        curated.split()
    )
    # A tracking run counts the linked tracks and the analysed ones.
    assert "1187 linked tracks, 1187 analysed" in cli._summarise(result)


def test_the_printed_verdict_is_the_one_the_writer_emits() -> None:
    """On a run with an unknown axis the writer replaces the verdict, so the
    terminal must show the replacement, not the in-memory text."""
    from mtrack import io

    result = _result(
        qc={"pixel_size_calibration": "assumed", "frame_interval_calibration": "metadata"},
    )
    result.calib = Calibration(pixel_size_um=0.1, frame_interval_s=10.0, source="assumed")
    replacement = io._calibration_only_verdict(False, True)
    report = cli._summarise(result, verbose=True)

    assert replacement != VERDICT
    assert f"verdict: {replacement}" in report
    assert "5.4 um/min" not in report


def test_the_printed_flags_are_the_ones_the_writer_emits() -> None:
    """On a run with an unknown axis the writer drops the dynamics flags and
    withholds prose that quotes the fallback calibration, so the terminal must
    print those written flags, not the in-memory ones."""
    from mtrack import io

    stated = (
        "The pixel size is unknown, so distances and speeds are placeholders; "
        "supply it. Pixel size is "
        "unknown and uses the 0.1 µm/px fallback."
    )
    flags = [
        Flag("warn", "no_calibration", stated),
        Flag("info", "segments_from_comets", "EB comets mark only growing ends."),
        Flag("warn", "few_tracks", "Too few tracks were kept. Only 3 tracks passed."),
    ]
    result = _result(
        qc={"pixel_size_calibration": "assumed", "frame_interval_calibration": "metadata"},
        flags=flags,
    )
    result.calib = Calibration(pixel_size_um=0.1, frame_interval_s=10.0, source="assumed")
    # The projection `io.result_to_dict` applies to the flags it writes.
    _summary, written_qc = io._sanitised_summary_and_qc(
        result, {**result.qc, "flags": [flag.to_dict() for flag in result.flags]}
    )
    written = written_qc["flags"]
    printed = [
        line.strip() for line in cli._summarise(result, verbose=True).splitlines()
        if line.startswith(("  [WARN] ", "  [INFO] "))
    ]

    # The rate is withheld here (the pixel size is unknown), so each written
    # flag is printed as its opening sentence.
    from mtrack.trust import flag_opening

    assert printed == [
        f"[{flag['level'].upper()}] {flag['code']}: {flag_opening(flag['message'])}"
        for flag in written
    ]
    codes = [line.split(":", 1)[0] for line in printed]
    assert codes == ["[WARN] no_calibration", "[WARN] few_tracks"]
    assert "0.1 µm/px" not in "\n".join(printed)
    # The in-memory flags are unchanged; only what is printed follows the file.
    assert [flag.code for flag in result.flags] == [
        "no_calibration", "segments_from_comets", "few_tracks",
    ]


def test_a_curated_result_prints_plain_sentences_and_why_the_error_is_unknown() -> None:
    # An assistant's rejection printed "[INFO] human_curated: ..." under the rate, and the
    # next step said "its expected error is unknown." with no reason.
    flags = [
        Flag("info", "human_curated", "This result was curated after tracking; cite the curation log with its numbers."),
        Flag("warn", "assistant_edits_unreviewed",
             "Unconfirmed assistant track decisions make this result assistant-curated."),
    ]
    printed = cli._summarise(_result(flags=flags), curated=True)
    words = " ".join(printed.split())
    assert "[INFO]" not in printed and "[WARN]" not in printed
    assert "human_curated" not in printed and "assistant_edits_unreviewed" not in printed
    assert "This result was curated after tracking" in words
    step = words.split("next: ", 1)[1]
    assert step.startswith("compare cells and experiments with mtrack table; the median's expected error is "
                           "unknown because an assistant's edits await review.")
    assert len(step.split(".")[0].split()) <= 20


def test_every_unknown_error_reason_keeps_the_step_within_20_words() -> None:
    from mtrack import trust

    for code in trust.UNCALIBRATED_GROWTH_CAVEATS:
        for start in ("compare cells and experiments", "compare cells and experiments with mtrack table"):
            step = trust.step_with_reason(f"{start}; the median's expected error is unknown.", [{"code": code}])
            assert "because" in step and len(step.split()) <= 20, step
    # A step that states its error, or a caveat with no listed reason, is printed as stored.
    assert trust.step_with_reason("compare cells and experiments.", [{"code": "human_curated"}]) == "compare cells and experiments."
    # True whoever edited the tracks, a person or an assistant.
    edited = trust.step_with_reason("compare cells and experiments; the median's expected error is unknown.", [{"code": "human_curated"}])
    assert edited == ("compare cells and experiments; the median's expected error is unknown "
                      "because tracks were edited after tracking.")
    plain = "compare cells and experiments; the median's expected error is unknown."
    assert trust.step_with_reason(plain, [{"code": "few_tracks"}]) == plain

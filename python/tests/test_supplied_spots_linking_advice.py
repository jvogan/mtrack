"""A linking check that fails on spots another tool made names the spots.

On the control neuron, a spot list made from mtrack's own detections with 20%
dropped and 10% random false spots added failed the joined-spots check (17.8%
of tracks against a 15% limit; mtrack's own spots 10.1%). The reply said
"shorten the frame interval" and "Next: Image faster", and a re-run at the
advised 6.2 px advised 6.1 px. mtrack's own detector gives a usable 19.8 µm/min
on that movie at the same frame interval, so the frame interval was not the cause.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_prints_each_number_once import _result  # noqa: E402

from mtrack import cli, trust  # noqa: E402
from mtrack.types import Flag  # noqa: E402

JOINED = Flag(
    "warn", "linking_too_permissive",
    "Some tracks look like two joined spots, inflating speeds; re-run with a tighter linking distance. More.",
)
SUPPLIED = {"source": "external", "detector": "nn-spots", "detector_version": None,
            "mean_snr": "not_assessable", "threshold_sensitivity": "not_assessable"}
SEARCHED = {"tried_px": [6.802721, 6.5, 6.3], "chosen_px": 6.3, "outcome": "no_distance",
            "blocking_reason_by_run": ["linking_too_permissive"] * 3}


def _supplied(**qc):
    return _result([JOINED], detection_checks=SUPPLIED, linking_distance_px=6.3, **qc)


def test_the_withheld_line_names_the_supplied_spots_not_the_frame_interval() -> None:
    block = trust.trust_for_result(_supplied(linking_search=SEARCHED))
    growth, events = block["growth_rate"], block["event_rates"]
    assert growth["status"] == "withheld"
    assert growth["line"] == (
        "Growth rate withheld: some tracks look like two joined spots, inflating speeds at 6.3 px, "
        "and no linking distance from 6.3 to 6.8 px gave a rate; supplied spots from nn-spots crowd: "
        "doubled or false spots can cause this; merging nearby spots fixes doubles only."
    ), growth["line"]
    # A line an assistant relays to a person names no input of a tool.
    assert "_px" not in growth["line"], growth["line"]
    for entry in (growth, events):
        assert "frame interval" not in entry["line"] and "image faster" not in entry["line"]
        assert "re-run with linking distance" not in entry["line"]
        # Faster imaging only after mtrack's own spots fail too; no distance to chase.
        assert entry["next_step"] == trust.SUPPLIED_SPOTS_NEXT_STEP
        assert "--max-distance-px" not in entry["next_step"]
    assert "nn-spots" in events["line"]


def test_the_reply_sends_the_person_to_the_spots() -> None:
    text = cli._short_reply(_supplied(linking_search=SEARCHED))
    assert "shorten the frame interval" not in text and "Next: Image faster" not in text
    next_line = next(line for line in text.splitlines() if line.startswith("Next:"))
    # The reply an assistant reads names no flag, page file or command.
    assert next_line.startswith("Next: Track this movie with mtrack's own detector to test these spots"), next_line
    for word in ("PAGE.html", "mtrack compare", "image faster"):
        assert word not in next_line, next_line
    # No distance to chase on the verbose page either.
    report = cli._summarise(_supplied(linking_search=SEARCHED), check_command=lambda d: f"mtrack check X --max-distance-px {d}")
    assert "check: mtrack check" not in report


def test_mtrack_s_own_spots_keep_the_distance_advice() -> None:
    """Without supplied spots the rules are unchanged: a distance to re-run with."""
    block = trust.trust_for_result(_result([JOINED], linking_distance_px=6.3))
    assert "nn-spots" not in block["growth_rate"]["line"]
    assert block["growth_rate"]["next_step"] != trust.SUPPLIED_SPOTS_NEXT_STEP


def test_a_run_that_already_merged_spots_is_not_told_to_merge_them() -> None:
    """Base the merge advice on the recorded ``params.detect.merge_spots`` field."""
    result = _supplied(linking_search=SEARCHED)
    result.params = {**result.params, "detect": {"source": "external", "merge_spots": {
        "within_px": 6.0, "n_supplied": 900, "n_merged": 40, "n_kept": 860, "kept_by": "highest intensity"}}}
    line = trust.trust_for_result(result)["growth_rate"]["line"]
    assert line.startswith("Growth rate withheld"), line
    assert "merge_spots_px" not in line, line
    assert "nn-spots" in line, line


def test_the_withheld_reply_keeps_the_cause_and_the_spots_and_leaves_the_distances_to_the_file() -> None:
    """One reply ran to 97 words; the distances tried stay in qc.trust, not the reply."""
    import re

    result = _supplied(linking_search=SEARCHED)
    result.params = {**result.params, "detect": {"source": "external", "detector": {"name": "nn-spots"},
                                                 "columns_read_as": {"x": "x_px", "y": "y_px"}}}
    text = cli._short_reply(result)
    lines = text.splitlines()
    assert lines[0] == ("Growth rate withheld (110 segments, 109 tracks): some tracks look like two joined "
                        "spots, inflating speeds."), lines[0]
    assert lines[1] == "Doubled or false spots from nn-spots can cause this."
    assert "linking distance" not in text and "6.3 px" not in text and "merge_spots_px" not in text
    above = text.split("; --verbose")[0]
    assert len(above.split()) <= 60, above
    for sentence in re.split(r"(?<=[.;])\s+(?=[A-Z])", above):
        assert len(sentence.split()) <= 20, sentence
    # The result file keeps every word the reply leaves out.
    growth = trust.trust_for_result(result)["growth_rate"]
    assert "inflating speeds at 6.3 px, and no linking distance from 6.3 to 6.8 px gave a rate" in growth["line"]
    assert growth["next_step"] == trust.SUPPLIED_SPOTS_NEXT_STEP

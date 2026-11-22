"""``apply-curation --permissive`` help says what non-strict replay does.

Without the option, replay refuses a log whose ``track_status`` map disagrees
with the verdicts its operations produce, or whose ``source_result`` does not
name the result. With it, every verdict comes from the operations and a
disagreeing map raises ``curation_log_inconsistent``. A viewer is not the only
writer, so the help must not say the two can disagree only after an edit
outside the viewer.
"""

from __future__ import annotations

import re

import pytest

from mtrack import cli


def test_permissive_help_states_where_verdicts_come_from(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["apply-curation", "--help"])
    assert caught.value.code == 0
    text = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert (
        "replay a document that the default replay refuses: one whose "
        "track_status map disagrees with the verdicts its operations produce, or "
        "whose source_result does not name this result."
    ) in text
    assert (
        "Every verdict then comes from the operations, and a disagreeing map "
        "raises curation_log_inconsistent in the curated result."
    ) in text
    assert "outside the viewer" not in text

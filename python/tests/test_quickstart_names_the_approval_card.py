"""The quickstart says each mtrack tool asks for approval once per project.

In an app session the run stopped at 10.5 s and 11.9 s on approval cards for
two tools, and the person had not been told that a run waits for them.
"""

from __future__ import annotations

from pathlib import Path

QUICKSTART = Path(__file__).resolve().parents[2] / "docs" / "CLAUDE_SCIENCE_QUICKSTART.md"


def test_the_quickstart_says_a_run_waits_for_the_approval_card() -> None:
    text = " ".join(QUICKSTART.read_text(encoding="utf-8").split())
    assert "asks for approval the first time the assistant calls each mtrack tool" in text
    assert "the run waits until you answer" in text
    assert "**Allow for this project**" in text

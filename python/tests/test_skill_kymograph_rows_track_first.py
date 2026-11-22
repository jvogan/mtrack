"""Check that the skill names the kymograph tool, points it to the current tracking
result, and distinguishes an existing preview from a new measurement.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills" / "microtubule-tracking" / "SKILL.md"


def _row(label: str) -> str:
    text = SKILL.read_text(encoding="utf-8")
    (row,) = [line for line in text.splitlines() if line.startswith(f"| {label}")]
    return row


def test_the_longest_process_route_needs_no_rerun() -> None:
    row = _row('"Kymograph along the longest process"')
    assert '`mt_kymograph(movie_path, mode="auto", result_path, n_lines=8)`' in row, row
    # A fact, not an order about where to look.
    assert "search no folder" not in row, row
    # The first panel is already drawn: no line needs a second run.
    assert "the first letter's panel, already drawn, is the longest line" in row, row


def test_a_line_at_the_picture_edge_is_not_the_process_end() -> None:
    row = _row('"Kymograph along this line"')
    assert "A line that reaches the picture's edge ends there, not where its process ends." in row, row


def test_the_opening_loads_the_route_s_tools_once() -> None:
    text = SKILL.read_text(encoding="utf-8")
    opening = " ".join(text.split("# Microtubule tracking with mtrack", 1)[1].split("## Route", 1)[0].split())
    assert "load them once, in one step" in opening, opening

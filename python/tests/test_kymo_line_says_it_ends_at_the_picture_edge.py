"""A line that stops at the picture's edge says so in its description.

Asked to "stop the line where the process ends", an assistant spent two
minutes profiling brightness along a line that ended 7 px above the bottom
of a 512 px picture. The line's description now says it ends at the
picture's edge, so the assistant can ask where to cut instead.
"""

from __future__ import annotations

from mtrack import kymo_lines as kl

BODY = {"centre_yx": [100.0, 100.0], "radius_px": 15.0, "radius_um": 1.5, "source": "test"}
SHAPE = (512, 512)


def _where(end_yx: list[float], px_um: float | None) -> str:
    roi = {"id": 1, "vertices_yx": [[100.0, 120.0], end_yx]}
    (place,) = kl.placements([roi], method="given", shape=SHAPE, px_um=px_um,
                             body=BODY, tracks=None)
    return place["where"]


def test_a_line_ending_seven_pixels_above_the_bottom_says_it_ends_at_that_edge() -> None:
    where = _where([504.0, 300.0], 0.147)
    assert "it ends at the picture's bottom edge" in where, where


def test_a_line_ending_inside_the_picture_says_nothing_about_an_edge() -> None:
    where = _where([300.0, 300.0], 0.147)
    assert "picture's" not in where, where


def test_without_a_pixel_size_the_edge_is_twenty_pixels() -> None:
    assert "the picture's right edge" in _where([200.0, 495.0], None)
    assert "picture's" not in _where([200.0, 480.0], None)

"""``--roi`` help says how to pass a region whose first coordinate is negative.

argparse reads ``--roi '-0.5,0;100,100'`` as an option and exits 2 with
"expected one argument"; only ``--roi=-0.5,0;100,100`` works. The help has to
say so, and the equals form has to keep working.
"""

from __future__ import annotations

import re

import pytest

from mtrack import cli


def _help(capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as caught:
        cli.main(["track", "--help"])
    assert caught.value.code == 0
    # argparse wraps lines, also inside a long option name, so compare without
    # whitespace.
    return re.sub(r"\s+", "", capsys.readouterr().out)


def test_help_names_the_equals_form_for_negative_coordinates(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _help(capsys)
    assert "Write--roi=Y,X;...whenthefirstcoordinateisnegative" in text
    assert "Write--growth-direction-yx=DY,DXwhenDYisnegative" in text
    assert "Refusedtogetherwith--correct-drift" in text


def test_the_equals_form_parses_a_negative_first_coordinate() -> None:
    args = cli._build_parser().parse_args(["track", "movie.tif", "--roi=-0.5,0;100,100"])
    assert args.roi == ["-0.5,0;100,100"]

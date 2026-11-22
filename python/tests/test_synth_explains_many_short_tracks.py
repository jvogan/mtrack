"""``mtrack synth`` says why its own known-answer movie raises ``many_short_tracks``.

On the default preset 142 of 251 linked tracks fall below the 5-frame minimum
while only 127 true comet tracks exist: missed detections split real tracks
and unmatched detections form brief ones. The flag is real, and the growth
rate is still recovered within 5 %, so the printed explanation says the flag
is expected rather than leaving a newcomer to suspect a broken demo.
"""

from __future__ import annotations

from typing import Any

from mtrack import roundtrip


def _document(flags: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "seed": 2,
        "qc_flags": flags,
        "recovered": {"n_tracks": 251, "n_tracks_analysed": 109},
        "truth": {"n_comet_tracks": 127},
    }


def _what_this_is(document: dict[str, Any]) -> list[str]:
    # The section is assembled by summarise(); call only the helper path that
    # writes it, through a document that carries what the section reads.
    lines: list[str] = []
    roundtrip._append_what_this_is(lines, document)
    return lines


def test_the_flag_is_explained_with_the_measured_share() -> None:
    text = "\n".join(_what_this_is(_document([{"code": "many_short_tracks", "level": "warn"}])))
    assert (
        "many_short_tracks is expected on this movie and does not mean the demo is "
        "misconfigured: 142 of 251 linked tracks (56.6%) fell below the minimum "
        "track length."
    ) in text
    assert "The run links 251 tracks where the truth has 127" in text
    assert "the growth rate above comes from the 109 tracks that remain." in text


def test_no_flag_no_explanation() -> None:
    text = "\n".join(_what_this_is(_document([{"code": "few_tracks", "level": "warn"}])))
    assert "many_short_tracks" not in text
    assert text.startswith("WHAT THIS IS")

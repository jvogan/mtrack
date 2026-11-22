"""Check that the advertised formats match the movie loader. Read the CLI help,
``load_movie`` docstring, skill, architecture document and both READMEs. Check that
each recognized extension routes to the appropriate loader and that optional
dependencies are described where needed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli
from mtrack._microscope import FORMATS, Format
from mtrack.io import (
    _MICROSCOPE_SUFFIXES,
    _READABLE_SUFFIXES,
    _TIFF_SUFFIXES,
    _VIDEO_SUFFIXES,
    load_movie,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

#: A file extension as any of these surfaces writes one. The optional ``ome.``
#: has to be matched first or ``.ome.tif`` reads as the two tokens ``.ome`` and
#: ``.tif``, and the check would then pass on a surface that never said
#: OME-TIFF at all.
_SUFFIX = re.compile(r"\.(?:ome\.)?[a-z0-9]{2,4}\b")

#: Every prose surface that gives a format list, and the line that introduces it.
#: An anchor rather than a line number so that editing the file above it does not
#: silently move the test onto different text.
PROSE_SURFACES = {
    "README.md": "**Input formats.**",
    "docs/ARCHITECTURE.md": "declares a viewer binding for the formats",
    "connector/README.md": "Declares the viewer binding",
    "skills/microtubule-tracking/SKILL.md": "**Formats.**",
}


def _suffixes_in(text: str) -> set[str]:
    return set(_SUFFIX.findall(text))


#: Words that call a format refused or unread. A sentence that names a
#: microscope suffix next to one of them is the old claim, made stale when
#: mtrack began reading these files.
_REFUSAL = re.compile(r"refus|convert|conversion|not read|does not read|cannot read", re.IGNORECASE)


def _sentences_refusing_microscope_files(block: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z`(])", " ".join(block.split()))
    return [
        sentence for sentence in sentences
        if _suffixes_in(sentence) & _MICROSCOPE_SUFFIXES and _REFUSAL.search(sentence)
    ]


def _track_parser() -> argparse.ArgumentParser:
    """The ``track`` subparser, which is where the format list is written.

    Reached through ``_actions`` because argparse offers no public way back to a
    subparser, and the top-level ``--help`` does not reproduce a subcommand's
    argument help.
    """
    parser = cli._build_parser()
    subparsers = next(
        action for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    return subparsers.choices["track"]


def _input_help() -> str:
    action = next(a for a in _track_parser()._actions if a.dest == "input")
    assert action.help, "the movie argument lost its help text"
    return action.help


def _block_containing(path: Path, anchor: str) -> str:
    """The markdown block the anchor sits in: a paragraph, or one table row."""
    lines = path.read_text(encoding="utf-8").splitlines()
    matches = [i for i, line in enumerate(lines) if anchor in line]
    assert len(matches) == 1, (
        f"{path.name}: {anchor!r} matched {len(matches)} lines, so the test is "
        "no longer reading the format list it was written for"
    )
    start = matches[0]
    if lines[start].lstrip().startswith("|"):
        return lines[start]
    end = start
    while end + 1 < len(lines) and lines[end + 1].strip():
        end += 1
    return "\n".join(lines[start:end + 1])


def _write_loadable(directory: Path, suffix: str) -> Path:
    """A file that at least reaches the reader ``suffix`` dispatches to.

    Only the TIFF family and ``.npy`` get real pixels; the video containers and
    microscope files get bytes, because what is under test is which reader the
    suffix selects, and a real encode would need the codec or the optional
    reader that is the point of the exceptions tolerated below.
    """
    path = directory / f"movie{suffix}"
    frames = np.linspace(0, 255, 4 * 16 * 16, dtype=np.float32).reshape(4, 16, 16)
    if suffix == ".npy":
        np.save(path, frames.astype(np.uint16))
        return path
    if suffix in _TIFF_SUFFIXES:
        # minisblack: without it tifffile stores a leading axis of 3 or 4 as
        # planar RGB(A) samples, and these four frames once loaded as one frame
        # of mixed "colour".
        tifffile.imwrite(path, frames.astype(np.uint16), photometric="minisblack")
        return path
    path.write_bytes(b"\0" * 4096)
    return path


def test_the_help_names_every_format_the_loader_reads():
    advertised = _suffixes_in(_input_help())
    missing = _READABLE_SUFFIXES - advertised
    assert not missing, (
        "mtrack track --help does not mention "
        f"{', '.join(sorted(missing))}, which mtrack.io reads"
    )


def test_the_help_claims_nothing_the_loader_cannot_read():
    """The other direction, which is the one that misleads rather than hides.

    A format named in ``--help`` and refused by the loader sends a user looking
    for a bug in their file.
    """
    advertised = _suffixes_in(_input_help())
    unreadable = advertised - _READABLE_SUFFIXES
    assert not unreadable, (
        f"mtrack track --help names {', '.join(sorted(unreadable))}, which the "
        "loader does not read"
    )


def test_the_help_names_the_install_for_the_microscope_readers():
    """A format behind an optional package is advertised with its install."""
    assert "python -m pip install -e 'python[microscope]'" in _input_help()


def test_the_format_list_reaches_the_help_a_user_actually_prints():
    """A help string is only a surface if argparse renders it."""
    rendered = " ".join(_track_parser().format_help().split())
    assert " ".join(_input_help().split()) in rendered


@pytest.mark.parametrize("relative", sorted(PROSE_SURFACES))
def test_every_prose_surface_names_the_same_formats(relative: str):
    path = REPO_ROOT / relative
    if not path.exists():
        pytest.skip(f"{relative} is not in this checkout")
    block = _block_containing(path, PROSE_SURFACES[relative])
    named = _suffixes_in(block)

    missing = _READABLE_SUFFIXES - named
    assert not missing, f"{relative} omits readable format(s) {', '.join(sorted(missing))}"
    stale = _sentences_refusing_microscope_files(block)
    assert not stale, (
        f"{relative} still calls a microscope format refused or in need of "
        f"conversion, which mtrack now reads: {stale[0]!r}"
    )


@pytest.mark.parametrize("suffix", sorted(_READABLE_SUFFIXES))
def test_every_advertised_suffix_reaches_a_reader(suffix: str, tmp_path: Path):
    """So the set cannot become a list of formats that route nowhere.

    ``.ome.tif`` and ``.ome.tiff`` are in the set but never match it: dispatch is
    on ``Path.suffix``, which sees ``.tif`` and ``.tiff``. That is why they are
    readable and why they belong in the set — but it is also why this is asserted
    against the dispatch rather than against the set's own membership.
    """
    path = _write_loadable(tmp_path, suffix)
    try:
        movie = load_movie(
            path,
            # Neither a plain multi-page TIFF nor a .npy labels its leading axis
            # as time; video takes no axes override.
            axes=None if suffix in _VIDEO_SUFFIXES else "TYX",
            compute_hash=False,
        )
    except Exception as exc:  # noqa: BLE001 - the message is what is under test
        assert "Unsupported movie format" not in str(exc), (
            f"{suffix} is advertised as readable and falls through to the "
            "unsupported-format branch"
        )
        # A codec imageio does not ship, or an optional microscope reader, is a
        # missing optional dependency, not a refusal of the container; a reader
        # that ran and found these bytes unreadable was reached. Nothing else
        # may fail here.
        if suffix in _MICROSCOPE_SUFFIXES:
            fmt = FORMATS[suffix]
            assert (
                f"is not a readable {fmt.name} file" in str(exc)
                or fmt.install_command() in str(exc)
            ), f"{suffix} failed for another reason: {exc}"
        else:
            assert suffix in _VIDEO_SUFFIXES, f"{suffix} failed for another reason: {exc}"
    else:
        assert movie.n_frames == 4


@pytest.mark.parametrize(
    "suffix", sorted(s for s in _MICROSCOPE_SUFFIXES if FORMATS[s].package is not None)
)
def test_every_microscope_suffix_without_its_reader_says_how_to_install_it(
    suffix: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The refusal names the format and the one install, and never says convert."""
    fmt = FORMATS[suffix]
    monkeypatch.setitem(sys.modules, fmt.package, None)
    monkeypatch.setitem(FORMATS, suffix, Format(fmt.name, fmt.package, fmt.min_version))
    path = tmp_path / f"acquisition{suffix}"
    path.write_bytes(b"\0" * 64)
    with pytest.raises(ValueError) as raised:
        load_movie(path)
    message = str(raised.value)
    assert message.startswith(f"acquisition{suffix} is a {fmt.name} file.")
    assert f"the {fmt.package} package" in message
    assert f'python -m pip install "{fmt.package}>={fmt.min_version}"' in message
    assert "mtrack[microscope]" not in message
    assert "convert" not in message.lower() and "OME-TIFF" not in message


def test_the_architecture_diagram_draws_only_formats_mtrack_reads():
    """The diagram fed ``.nd2`` straight into mtrack while mtrack refused it.

    A diagram is read before the prose under it, so it is the claim that lands.
    """
    path = REPO_ROOT / "docs/ARCHITECTURE.md"
    if not path.exists():
        pytest.skip("docs/ARCHITECTURE.md is not in this checkout")
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if "movie file" in line)
    # The input arrow and the format list drawn under it.
    drawn = _suffixes_in("\n".join(lines[start:start + 2])) - _READABLE_SUFFIXES
    assert not drawn, (
        f"the delivery diagram draws {', '.join(sorted(drawn))} as an input to "
        "mtrack, which does not read it"
    )


def test_every_microscope_format_is_readable():
    assert set(FORMATS) == _MICROSCOPE_SUFFIXES
    assert _MICROSCOPE_SUFFIXES <= _READABLE_SUFFIXES


def test_an_unknown_suffix_is_refused_with_the_generated_list(tmp_path: Path):
    """The one format list that cannot go stale, because nobody types it.

    ``load_movie`` builds this message out of the suffix sets, and it is also the
    list a user meets at the moment they need one — so it is worth pinning that
    it stays assembled rather than becoming another hand-written copy.
    """
    path = tmp_path / "frames.jpeg"
    path.write_bytes(b"\0" * 64)
    with pytest.raises(ValueError) as raised:
        load_movie(path)
    assert _suffixes_in(str(raised.value)) - {".jpeg"} == _READABLE_SUFFIXES

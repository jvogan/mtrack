"""Find the movie a result was measured on.

A shared result names its movie (``source.filename``) and holds its checksum
(``source.sha256``), but never the folder: a home-folder path in a shared file
gives away a user name and a directory layout. So a command that needs the
pixels again looks in three places, in this order: the path the person gives,
the folder of each result (or other input file), and the folder the command
runs from. A file of the recorded name counts only when its checksum matches.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional


def search_folders(near: Iterable[str | os.PathLike[str] | None]) -> list[Path]:
    """The folders of ``near`` (files), then the working folder, each once."""
    folders: list[Path] = []
    for item in [*near, None]:
        try:
            folder = Path.cwd() if item is None else Path(item).expanduser().resolve().parent
        except OSError:
            continue
        if folder not in folders:
            folders.append(folder)
    return folders


def find_movie(
    filename: Optional[str],
    sha256: Optional[str],
    near: Iterable[str | os.PathLike[str] | None],
) -> Optional[Path]:
    """The movie named ``filename`` beside a file in ``near`` or in the working folder.

    Returns ``None`` when no file of that name is there or none has the
    recorded checksum (a different movie of the same name).
    """
    if not filename:
        return None
    from .io import movie_sha256  # noqa: PLC0415

    name = Path(filename).name
    for folder in search_folders(near):
        candidate = folder / name
        if not candidate.is_file():
            continue
        try:
            if sha256 and movie_sha256(candidate) != sha256:
                continue
        except (OSError, ValueError):
            # An .oif whose plane folder is missing or holds links is not the movie.
            continue
        return candidate
    return None


def missing_movie_line(filename: Optional[str], *, results: int = 1,
                       how: str = "pass --movie with its path") -> str:
    """One plain line: which movie is missing, where it was looked for, how to name it."""
    what = Path(filename).name if filename else "The movie"
    where = "the result" if results == 1 else "the results"
    return f"{what} is not beside {where} or in the working folder; {how}."

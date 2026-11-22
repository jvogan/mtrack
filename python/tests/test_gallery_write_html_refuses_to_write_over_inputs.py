"""The Python API refuses to write the page over a file it was given.

The command line already refuses ``python -m mtrack.gallery a.tif b.tif``
(the connector runs the same command line with a spec). ``write_html`` shares
that check for every file its items still name: a path given as an item, or
the file a kept movie was read from.
"""

from __future__ import annotations

import hashlib

import pytest

import mtrack
from mtrack import gallery, synth


def _movie_file(path, seed):
    movie, _truth = synth.simulate_preset("easy", n_frames=6, height_px=40, width_px=48, seed=seed)
    return synth.write_movie(movie, path)


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("as_item", [str, lambda p: p, mtrack.load_movie, gallery.from_file],
                         ids=["str", "path", "load_movie", "from_file"])
def test_write_html_will_not_write_over_an_item_file(tmp_path, as_item):
    movie = tmp_path / "a.tif"
    _movie_file(movie, 1)
    before = _digest(movie)
    with pytest.raises(ValueError, match="also an input"):
        gallery.write_html([as_item(movie)], movie)
    assert _digest(movie) == before


def test_write_html_will_not_write_over_an_item_file_through_a_hard_link(tmp_path):
    movie = tmp_path / "a.tif"
    _movie_file(movie, 2)
    link = tmp_path / "page.html"
    link.hardlink_to(movie)
    before = _digest(movie)
    with pytest.raises(ValueError, match="also an input"):
        gallery.write_html([str(movie)], link)
    assert _digest(movie) == before


def test_write_html_still_writes_a_new_page_from_a_generator(tmp_path):
    movie = tmp_path / "a.tif"
    _movie_file(movie, 3)
    page = tmp_path / "out.html"
    written, size = gallery.write_html((item for item in [str(movie)]), page)
    assert written == page and size == page.stat().st_size > 0

"""Refuse gallery commands whose output resolves to a movie input. Check that the movie's
bytes survive the refusal.
"""

from __future__ import annotations

import hashlib
import json

from mtrack import gallery, synth


def _movie_file(path, seed):
    movie, _truth = synth.simulate_preset("easy", n_frames=6, height_px=40, width_px=48, seed=seed)
    return synth.write_movie(movie, path)


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_forgotten_output_name_leaves_the_first_movie_alone(tmp_path, capsys):
    a = _movie_file(tmp_path / "a.tif", 1)
    b = _movie_file(tmp_path / "b.tif", 2)
    before = _digest(a)
    assert gallery.main([str(a), str(b)]) == 2
    err = capsys.readouterr().err
    assert "must end in .html" in err and "OUT.html INPUT" in err
    assert _digest(a) == before


def test_an_html_input_named_as_the_output_is_refused(tmp_path, capsys):
    movie = _movie_file(tmp_path / "m.tif", 3)
    page = tmp_path / "page.html"
    assert gallery.main([str(page), str(movie)]) == 0
    before = _digest(page)
    capsys.readouterr()
    assert gallery.main([str(page), str(movie), str(page)]) == 2
    assert "is also an input" in capsys.readouterr().err
    assert _digest(page) == before


def test_a_spec_path_named_as_the_output_is_refused(tmp_path, capsys):
    movie = _movie_file(tmp_path / "m.tif", 4)
    page = tmp_path / "page.html"
    assert gallery.main([str(page), str(movie)]) == 0
    before = _digest(page)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps([{"movie": "m.tif"}, {"bundle": "page.html"}]))
    capsys.readouterr()
    assert gallery.main([str(page), "--spec", str(spec)]) == 2
    assert "is also an input" in capsys.readouterr().err
    assert _digest(page) == before


def test_a_new_html_output_is_still_written(tmp_path):
    movie = _movie_file(tmp_path / "m.tif", 5)
    assert gallery.main([str(tmp_path / "new.htm"), str(movie)]) == 0
    assert (tmp_path / "new.htm").read_text(encoding="utf-8").lower().startswith("<!doctype html")

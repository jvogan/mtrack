"""The gallery command refuses options it would otherwise drop without a word.

A spec item ``{"movie": ..., "planes": [0, 1]}`` or ``{"movie": ...,
"viewer_html": ...}`` was accepted with the key ignored, and ``--max-mb 0``
became the 12 MB default.
"""

from __future__ import annotations

import json

from mtrack import gallery, synth


def _movie_file(path):
    movie, _truth = synth.simulate_preset("easy", n_frames=6, height_px=40, width_px=48, seed=1)
    return synth.write_movie(movie, path)


def test_planes_on_a_movie_item_is_refused(tmp_path, capsys):
    _movie_file(tmp_path / "m.tif")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps([{"movie": "m.tif", "planes": [0, 1]}]))
    assert gallery.main([str(tmp_path / "g.html"), "--spec", str(spec)]) == 2
    assert "'planes' applies to 'z_planes' or 'channels'" in capsys.readouterr().err
    assert not (tmp_path / "g.html").exists()


def test_viewer_html_on_a_movie_item_is_refused(tmp_path, capsys):
    _movie_file(tmp_path / "m.tif")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps([{"movie": "m.tif", "viewer_html": "x.viewer.html"}]))
    assert gallery.main([str(tmp_path / "g.html"), "--spec", str(spec)]) == 2
    assert "'viewer_html' applies to 'bundle' or 'result' items" in capsys.readouterr().err


def test_max_mb_zero_is_checked_not_replaced_by_the_default(tmp_path, capsys):
    movie = _movie_file(tmp_path / "m.tif")
    assert gallery.main([str(tmp_path / "g.html"), str(movie), "--max-mb", "0"]) == 2
    assert capsys.readouterr().err.startswith("mtrack.gallery: ")
    assert not (tmp_path / "g.html").exists()

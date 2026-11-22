"""A result tracked on a frame window pairs with the movie it came from.

The gallery reloaded the whole movie and refused the pair ("n_frames 120 != 20
declared by the result; pass the movie that was tracked") although that was the
movie that was tracked. The tile also gave no sign that its frames are a window.
"""

from __future__ import annotations

import mtrack
from mtrack import gallery, synth
from mtrack.io import write_result


def test_from_file_reloads_the_tracked_window_and_names_it(tmp_path):
    movie, _truth = synth.simulate_preset("easy", n_frames=30, height_px=64, width_px=72, seed=3)
    movie_path = synth.write_movie(movie, tmp_path / "m.tif")
    result = mtrack.track(str(movie_path), frame_range=(4, 28, 2), run_dynamics=False)
    result_path = tmp_path / "w.result.json"
    write_result(result, result_path)
    item = gallery.from_file(result_path, movie=movie_path)
    entry = gallery.build_payload([item])["items"][0]
    window = result.params["load"]["source_frame_indices"]
    assert entry["timeline"]["n_frames"] == len(window) == 12
    note = [n for n in entry["notes"] if "window of the source movie" in n]
    assert note == [f"The result covers a window of the source movie: frame 0 here is source frame {window[0]}, "
                    f"and frame {len(window) - 1} is source frame {window[-1]}."]


def test_a_different_movie_is_still_refused(tmp_path):
    movie, _truth = synth.simulate_preset("easy", n_frames=30, height_px=64, width_px=72, seed=3)
    movie_path = synth.write_movie(movie, tmp_path / "m.tif")
    other, _truth = synth.simulate_preset("easy", n_frames=30, height_px=64, width_px=72, seed=4)
    other_path = synth.write_movie(other, tmp_path / "other.tif")
    result = mtrack.track(str(movie_path), frame_range=(4, 28, 2), run_dynamics=False)
    result_path = tmp_path / "w.result.json"
    write_result(result, result_path)
    try:
        gallery.from_file(result_path, movie=other_path)
    except ValueError as exc:
        assert "does not match the result" in str(exc)
    else:
        raise AssertionError("a movie with other pixels paired with the result")

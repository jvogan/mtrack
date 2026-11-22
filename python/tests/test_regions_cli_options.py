"""``python -m mtrack.regions --theme``, and the review status the page shows.

The connector's ``mt_regions`` passes ``--theme`` and ``--review-status`` on
every call that asks for a workbench, so both must reach the HTML the command
writes: the theme as the page's ``data-theme``, and the review status in the
embedded record the page reads for its "review status" line.
"""
from __future__ import annotations

import json
import re

import numpy as np
import pytest
import tifffile

import mtrack
from mtrack.regions import main

from _synthetic import moving_spots_movie


@pytest.fixture()
def run(tmp_path):
    frames, _ = moving_spots_movie(n_frames=8, shape=(64, 96), seed=3)
    movie = tmp_path / "movie.tif"
    tifffile.imwrite(
        movie, frames.astype(np.float32), imagej=True,
        resolution=(10.0, 10.0), metadata={"axes": "TYX", "unit": "um", "finterval": 2.0},
    )
    result = mtrack.track(movie, keep_movie=True)
    result_path = tmp_path / "run.mtrack.json"
    mtrack.write_result(result, result_path)
    labels = np.zeros((64, 96), dtype=np.uint16)
    labels[:, :48] = 1
    labels[:, 48:] = 2
    labels_path = tmp_path / "halves.tif"
    tifffile.imwrite(labels_path, labels)
    return {"dir": tmp_path, "movie": movie, "result": result_path, "labels": labels_path}


def _page(run, *extra, name="cells", status="reviewed"):
    html = run["dir"] / f"{name}.html"
    code = main([
        "--result", str(run["result"]), "--labels", str(run["labels"]),
        "--output", str(run["dir"] / f"{name}.regions.json"),
        "--movie", str(run["movie"]), "--html-output", str(html),
        "--model", "halves", "--review-status", status, *extra,
    ])
    assert code == 0
    return html.read_text(encoding="utf-8")


@pytest.mark.parametrize("theme", ["light", "dark", "auto"])
def test_theme_reaches_the_page(run, theme):
    page = _page(run, "--theme", theme, name=f"cells-{theme}")
    assert re.search(r'<html lang="en" data-theme="([a-z]+)">', page).group(1) == theme


def test_theme_defaults_to_light_and_refuses_other_values(run, capsys):
    assert '<html lang="en" data-theme="light">' in _page(run, name="default")
    with pytest.raises(SystemExit):
        main(["--result", str(run["result"]), "--labels", str(run["labels"]),
              "--output", str(run["dir"] / "x.json"), "--model", "m",
              "--review-status", "manual", "--theme", "sepia"])
    assert "--theme" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["unreviewed", "reviewed", "corrected", "manual"])
def test_review_status_is_embedded_for_the_page(run, status):
    page = _page(run, name=f"cells-{status}", status=status)
    # The page reads provenance.review_status from the embedded record; an
    # absent value renders "review status: not recorded".
    assert f'"review_status":"{status}"' in page
    record = json.loads((run["dir"] / f"cells-{status}.regions.json").read_text())
    assert record["provenance"]["review_status"] == status

"""A region of interest together with drift correction is refused.

``roi`` is in source pixels, while ``correct_drift=True`` moves every frame onto
the first analysed frame before detection. Applying the region to the shifted
positions kept detections that lie outside it on the source frames, while
``params.roi`` said the region was in source pixels. The release refuses the
combination, the way supplied detections with drift correction are refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import mtrack
from mtrack import cli, synth


@pytest.fixture(scope="module")
def easy_movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    return Path(synth.write_movie(movie, tmp_path_factory.mktemp("roi_drift") / "easy.tif"))


def test_track_refuses_roi_with_correct_drift() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    with pytest.raises(ValueError, match=r"roi= is in source pixels, but correct_drift=True"):
        mtrack.track(movie, roi=(20, 20, 140, 140), correct_drift=True,
                     run_dynamics=False, compute_hash=False)


def test_track_still_accepts_each_option_alone() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    with_roi = mtrack.track(movie, roi=(20, 20, 140, 140), run_dynamics=False,
                            compute_hash=False)
    assert with_roi.params["roi"]["shapes"] == ["rectangle"]
    with_drift = mtrack.track(movie, correct_drift=True, run_dynamics=False,
                              compute_hash=False)
    assert with_drift.params.get("roi") is None


def test_cli_refuses_roi_with_correct_drift_and_writes_nothing(
    easy_movie_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "result.json"
    code = cli.main([
        "track", str(easy_movie_path), "--roi", "20,20;140,140", "--correct-drift",
        "-o", str(out),
    ])
    error = capsys.readouterr().err
    assert code == 2
    assert "--roi is in source pixels, but --correct-drift" in error
    assert "Drop --roi or --correct-drift." in error
    assert "Traceback" not in error
    assert not out.exists()

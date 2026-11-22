"""examples/masks_to_spots.py: one spot per mask, in the CSV that --detections reads."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from mtrack import cli

SPEC = importlib.util.spec_from_file_location(
    "mtrack_masks_to_spots", Path(__file__).resolve().parents[2] / "examples/masks_to_spots.py")
MASKS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MASKS)


def _comet_stack() -> tuple[np.ndarray, np.ndarray]:
    """Two frames: a 3 x 9 comet mask whose intensity peaks at its right end, and a square."""
    labels = np.zeros((2, 20, 30), dtype=np.uint16)
    movie = np.zeros((2, 20, 30))
    labels[0, 5:8, 10:19] = 7                      # centroid (6, 14)
    labels[0, 12:16, 2:6] = 3                      # centroid (13.5, 3.5)
    labels[1, 5:8, 12:21] = 7                      # the comet moved 2 px right
    yy, xx = np.mgrid[:20, :30]
    for t, tip_x in ((0, 18), (1, 20)):            # a bright tip and a dimmer tail behind it
        tail = 0.2 * ((xx <= tip_x) & (xx >= tip_x - 8))
        movie[t] = np.exp(-((yy - 6) ** 2) / 2) * (tail + np.exp(-((xx - tip_x) ** 2) / 2))
    return labels, movie


def test_centroid_per_mask_without_a_movie():
    labels, _ = _comet_stack()
    table = MASKS.masks_to_spots(labels)
    assert table.frame.tolist() == [0, 0, 1]
    assert table.mask_label.tolist() == [3, 7, 7]
    assert table[["y_px", "x_px"]].values.tolist() == [[13.5, 3.5], [6.0, 14.0], [6.0, 16.0]]


def test_brightest_pixel_lies_at_the_comet_tip_not_the_centroid():
    labels, movie = _comet_stack()
    comet = MASKS.masks_to_spots(labels, movie).query("mask_label == 7")
    assert comet[["y_px", "x_px"]].values.tolist() == [[6.0, 18.0], [6.0, 20.0]]


def test_empty_frames_give_no_rows_and_a_wrong_movie_is_refused():
    labels = np.zeros((3, 8, 8), dtype=np.uint8)
    labels[2, 1:3, 1:3] = 1
    assert MASKS.masks_to_spots(labels).frame.tolist() == [2]
    with pytest.raises(ValueError, match="frames x rows x columns"):
        MASKS.masks_to_spots(labels, np.zeros((2, 8, 8)))
    with pytest.raises(ValueError, match="frames x rows x columns"):
        MASKS.masks_to_spots(labels[0])


def test_mtrack_binds_the_spots_to_the_movie(tmp_path):
    labels, _ = _comet_stack()
    path = tmp_path / "spots.csv"
    MASKS.masks_to_spots(labels).to_csv(path, index=False)
    table, _ = cli._read_external_detections(path)
    bound, _ = cli._bind_external_detections(
        table, shape_yx=(20, 30), source_n_frames=2, analysed_source_frames=[0, 1])
    assert bound["frame"].tolist() == [0, 0, 1]
    assert bound[["y_px", "x_px"]].values.tolist() == [[13.5, 3.5], [6.0, 14.0], [6.0, 16.0]]

"""Reject oversized and out-of-bounds line ROIs before sampling. Bounds refusals name the
image size.
"""

from __future__ import annotations

import numpy as np
import pytest

from mtrack import kymograph


@pytest.fixture
def movie() -> np.ndarray:
    rng = np.random.default_rng(0)
    return rng.normal(100.0, 5.0, size=(6, 40, 50)).astype(np.float32)


@pytest.fixture
def no_sampling(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("line_kymograph ran before the line was checked")

    monkeypatch.setattr(kymograph, "line_kymograph", refuse)


@pytest.mark.parametrize(
    "line",
    [
        [[0.0, 0.0], [1_000_000.0, 1_000_000.0]],
        [[10.0, 10.0], [10.0, 50.0]],
        [[-1.0, 5.0], [20.0, 5.0]],
    ],
    ids=["far_off_frame", "x_one_past_the_edge", "negative_y"],
)
def test_off_frame_line_is_refused_before_sampling(
    movie: np.ndarray, no_sampling: None, line: list
) -> None:
    with pytest.raises(
        ValueError,
        match=r"ROI 1 vertices_yx leaves the source image bounds: the movie is "
        r"40 x 50 px, so every vertex needs y from 0 to 39 and x from 0 to 49",
    ):
        kymograph.build_document(movie, axes="TYX", mode="line", line_yx=line)


def test_oversized_lines_are_refused_before_sampling(
    movie: np.ndarray, no_sampling: None
) -> None:
    lines = [[[0.0, 0.0], [0.0, 49.0]], [[5.0, 0.0], [5.0, 49.0]]]
    # 6 frames x 50 samples per line = 300 cells each, 600 in total.
    with pytest.raises(ValueError, match=r"kymographs contain 600 float cells; limit is 599"):
        kymograph.build_document(
            movie, axes="TYX", mode="line", lines_yx=lines, max_total_cells=599
        )


def test_an_in_bounds_line_is_still_sampled(movie: np.ndarray) -> None:
    doc = kymograph.build_document(
        movie, axes="TYX", mode="line", line_yx=[[0.0, 0.0], [39.0, 49.0]]
    )
    assert len(doc["rois"]) == 1

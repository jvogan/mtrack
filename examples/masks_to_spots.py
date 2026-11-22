"""Masks from SAM3, Cellpose or any segmenter become mtrack's spots CSV: one row per mask.

    python examples/masks_to_spots.py LABELS.tif spots.csv [MOVIE.tif]

LABELS.tif holds one label image per movie frame (0 is background; each other
value is one object). Without a movie, a spot is the mask's centroid. With the
movie, it is the brightest pixel inside the mask after light smoothing, which
lies nearer a comet's growing tip than the centroid does. SAM3 returns one
binary mask per object; number them 1, 2, 3 ... in one label image per frame.
"""

import sys

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage


def masks_to_spots(labels: np.ndarray, movie: np.ndarray | None = None,
                   smooth_px: float = 1.0) -> pd.DataFrame:
    """frame, y_px, x_px and mask_label of each mask in a frames x rows x columns label stack."""
    labels = np.asarray(labels)
    if labels.ndim != 3 or (movie is not None and np.shape(movie) != labels.shape):
        raise ValueError(f"labels {labels.shape} must be frames x rows x columns, the movie's shape")
    rows = []
    for t, frame_labels in enumerate(labels):
        ids = np.unique(frame_labels[frame_labels > 0])
        if movie is None:
            points = ndimage.center_of_mass(np.ones(frame_labels.shape), frame_labels, ids)
        else:
            image = ndimage.gaussian_filter(np.asarray(movie[t], dtype=float), smooth_px)
            points = ndimage.maximum_position(image, frame_labels, ids)
        rows += [(t, float(y), float(x), int(i)) for (y, x), i in zip(points, ids)]
    return pd.DataFrame(rows, columns=["frame", "y_px", "x_px", "mask_label"])


if __name__ == "__main__":
    labels = np.squeeze(tifffile.imread(sys.argv[1]))
    movie = np.squeeze(tifffile.imread(sys.argv[3])) if len(sys.argv) > 3 else None
    table = masks_to_spots(labels, movie)
    table.to_csv(sys.argv[2], index=False, float_format="%.3f")
    print(f"{len(table)} spots from {len(labels)} frames of masks; wrote {sys.argv[2]}")

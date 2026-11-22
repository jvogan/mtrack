"""A stand-in detector: write its spots as a CSV that mtrack tracks and compares.

    python examples/external_detector.py MOVIE.tif spots.csv

MOVIE.tif is one channel and one plane, frames x rows x columns. Then, with
mtrack's own detector as the reference (add --truth groundtruth.json on a movie
from `mtrack synth --no-track -o sim`):

    mtrack track MOVIE.tif --detections spots.csv --detector-name mydetector -o mine.json
    mtrack track MOVIE.tif -o mtrack.json
    mtrack compare mtrack.json mine.json --movie MOVIE.tif

The CSV holds one row per spot: frame (0-based), y_px (row) and x_px (column)
in pixels, (0, 0) being the centre of the top-left pixel. The score column
(higher is more confident) stays on each point. To try a stricter threshold,
keep the rows with a higher score and run the first mtrack command again.

Replace detect() with your detector and run it in its own environment: this
file reads the movie with tifffile, not mtrack. It needs numpy, pandas,
tifffile and scipy.
"""

import sys

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage


def read_movie(path: str) -> np.ndarray:
    """The movie as frames x rows x columns; refuses channels and z-stacks."""
    movie = np.squeeze(tifffile.imread(path))
    if movie.ndim != 3:
        sys.exit(f"{path} has shape {movie.shape}; save one channel as frames x rows x columns.")
    return movie


def detect(frame: np.ndarray, sigma: float = 1.5, k: float = 6.0) -> np.ndarray:
    """(y, x, score) rows of the bright spots in one frame.

    The stand-in: a band-pass filter, local maxima above k noise units, and a
    3 x 3 weighted centroid for the sub-pixel position.
    """
    img = frame.astype(float)
    # A model such as SAM3 would be called here, returning points or mask centroids.
    band = ndimage.gaussian_filter(img, sigma) - ndimage.gaussian_filter(img, 4 * sigma)
    noise = 1.4826 * np.median(np.abs(band - np.median(band)))
    peaks = (band == ndimage.maximum_filter(band, size=5)) & (band > k * noise)
    peaks[:3, :] = peaks[-3:, :] = peaks[:, :3] = peaks[:, -3:] = False
    rows = []
    for y, x in zip(*np.nonzero(peaks)):
        w = np.clip(band[y - 1:y + 2, x - 1:x + 2], 0, None)
        dy, dx = np.mgrid[-1:2, -1:2]
        rows.append((y + (w * dy).sum() / w.sum(), x + (w * dx).sum() / w.sum(), band[y, x] / noise))
    return np.array(rows, dtype=float).reshape(-1, 3)


def main(movie_path: str, out_csv: str) -> None:
    frames = read_movie(movie_path)
    tables = []
    for t, frame in enumerate(frames):
        spots = detect(frame)
        tables.append(pd.DataFrame({"frame": t, "y_px": spots[:, 0], "x_px": spots[:, 1],
                                    "score": spots[:, 2]}))
    table = pd.concat(tables, ignore_index=True)
    table.to_csv(out_csv, index=False, float_format="%.3f")
    print(f"{len(table)} spots in {len(frames)} frames; wrote {out_csv}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python examples/external_detector.py MOVIE.tif spots.csv")
    main(*sys.argv[1:3])

"""Spotiflow's pretrained "general" model as mtrack's detector: one CSV row per spot.

Spotiflow runs in its own environment and this script does not import mtrack:

    uv venv sf --python 3.12
    uv pip install --python sf/bin/python spotiflow tifffile pandas
    sf/bin/python examples/spotiflow_detector.py MOVIE.tif spots.csv [MIN_PROB]

The score column is Spotiflow's probability. MIN_PROB (default: the model's own
threshold, 0.5) keeps only spots at or above it. The script prints the mtrack
command that tracks these spots. A 512 x 512 frame takes about 2.5 CPU-seconds.
The model (88 MB) downloads on the first run to ~/.spotiflow, or $SPOTIFLOW_CACHE_DIR.
"""

import sys

import numpy as np
import pandas as pd
import spotiflow
import tifffile
from spotiflow.model import Spotiflow

CHECKPOINT = "general"


def read_movie(path: str) -> np.ndarray:
    """The movie as frames x rows x columns; refuses channels and z-stacks."""
    movie = np.squeeze(tifffile.imread(path))
    if movie.ndim != 3:
        sys.exit(f"{path} has shape {movie.shape}; save one channel as frames x rows x columns.")
    return movie.astype(np.float32)


def main(movie_path: str, out_csv: str, min_prob: str | None = None) -> None:
    movie = read_movie(movie_path)
    model = Spotiflow.from_pretrained(CHECKPOINT, map_location="cpu", verbose=False)
    threshold = None if min_prob is None else float(min_prob)
    tables = []
    for t, frame in enumerate(movie):
        # THE MODEL CALL. Another detector replaces it: (row, column) per spot, and a score.
        points, details = model.predict(frame, prob_thresh=threshold, device="cpu", verbose=False)
        tables.append(pd.DataFrame({"frame": t, "y_px": points[:, 0], "x_px": points[:, 1],
                                    "score": details.prob}))
    table = pd.concat(tables, ignore_index=True)
    table.to_csv(out_csv, index=False, float_format="%.3f")
    print(f"{len(table)} spots in {len(movie)} frames; wrote {out_csv}")
    print(f"mtrack track {movie_path} --detections {out_csv} --detector-name spotiflow"
          f" --detector-version {spotiflow.__version__} --detector-checkpoint {CHECKPOINT}"
          " -o spotiflow.json")


if __name__ == "__main__":
    main(*sys.argv[1:4])

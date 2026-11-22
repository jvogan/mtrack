"""Tell a time lapse from a z stack in a plain 3-D TIFF, from the data.

A plain TIFF of N planes names no axes. Sharpness answers it. In a z stack
the focus passes through the sample: band-pass energy peaks on an inner plane
and falls off on both sides. In a time lapse every frame is in focus: the
energy stays level, or declines steadily from the start as the dye bleaches.

``guess_stack_axis`` measures the band-pass standard deviation of each plane
(Gaussian 1 px minus Gaussian 4 px), smooths it over 3 planes and returns:

``"Z"``
    the peak lies in the inner 80% of planes and both end planes fall to
    0.6 of the peak or less;
``"T"``
    every plane keeps 0.75 of the peak or more and ``mtrack.marker_guess``
    calls the planes moving comets (noise and static samples do not pass);
``None``
    anything else, and fewer than 5 planes. The caller asks. A flat sample
    imaged in depth keeps every plane sharp, but its spots do not move, so it
    is asked about rather than read as time; so is a bleaching time lapse whose
    sharpness falls below 0.75, because a z stack that starts in focus fades
    the same way.

``scripts/marker_guess_validation.py`` measures it on the demo movies read
as plain stacks and on the demo z stack's time points read as plain stacks.
"""

from __future__ import annotations

from typing import Any

import numpy as np

__all__ = ["guess_stack_axis"]

MAX_PLANES = 120


def guess_stack_axis(array: np.ndarray) -> dict[str, Any]:
    """Return ``{"axis": "T" | "Z" | None, "basis": str, ...}`` for a 3-D stack."""
    from scipy import ndimage as ndi  # noqa: PLC0415

    out: dict[str, Any] = {"axis": None, "basis": None, "n_planes": int(array.shape[0])}
    if array.ndim != 3 or array.shape[0] < 5:
        out["basis"] = "fewer than 5 planes"
        return out
    planes = np.asarray(array[:MAX_PLANES], dtype=np.float32)
    energy = np.array(
        [float(np.std(ndi.gaussian_filter(p, 1.0) - ndi.gaussian_filter(p, 4.0))) for p in planes]
    )
    smooth = np.convolve(np.pad(energy, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    peak = float(smooth.max())
    if not np.isfinite(peak) or peak <= 0:
        out["basis"] = "blank planes"
        return out
    rel = smooth / peak
    n = len(rel)
    k = int(np.argmax(rel))
    out.update(
        peak_plane=k,
        end_ratios=[round(float(rel[0]), 3), round(float(rel[-1]), 3)],
        min_ratio=round(float(rel.min()), 3),
    )
    inner = 0.1 * n <= k <= 0.9 * n
    if inner and rel[0] <= 0.6 and rel[-1] <= 0.6:
        out["axis"] = "Z"
        out["basis"] = f"focus peaks on plane {k} and falls off on both sides"
    elif rel.min() >= 0.75:
        from .marker_guess import COMET_PERSISTENCE_MAX, guess_marker  # noqa: PLC0415

        judged = guess_marker(planes)
        persistence = judged["persistence"]
        out["persistence"] = persistence
        if judged["guess"] == "comet":
            out["axis"] = "T"
            out["basis"] = "every plane is in focus and spots move between planes"
        elif persistence is not None and persistence > COMET_PERSISTENCE_MAX:
            out["basis"] = "every plane is in focus but nothing moves between planes"
        else:
            # Persistence under the noise floor is noise, or spots that move
            # farther than their width in 3 planes; too few spots says nothing.
            out["basis"] = "every plane is in focus"
    else:
        out["basis"] = "the focus profile fits neither a time lapse nor a z stack"
    return out

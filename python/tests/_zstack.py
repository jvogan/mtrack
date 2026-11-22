"""A z-stack of EB-like comets moving in 3-D, with known truth.

Independent of ``mtrack.synth``, like ``_synthetic``: a few lines of numpy.
Each comet is a 3-D Gaussian (sigma ``sigma_xy_px`` across, ``sigma_z_um``
along z) that moves in a straight line at ``speed_um_min`` and lives for a
random number of frames. ``elevation_deg`` tilts every comet out of the image
plane by that angle (up or down at random); ``isotropic=True`` draws
directions uniformly over the sphere instead. The in-plane speed of a comet
is ``speed_um_min * cos(elevation)``.
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np


def comet_stack(
    *,
    n_t: int = 24,
    n_z: int = 7,
    size: int = 96,
    px_um: float = 0.1,
    dz_um: float = 0.3,
    dt_s: float = 1.0,
    n_comets: int = 20,
    speed_um_min: float = 15.0,
    elevation_deg: float = 0.0,
    isotropic: bool = False,
    lifetime_frames: tuple[int, int] = (10, 20),
    z_centre_plane: Optional[float] = None,
    z_spread_planes: Optional[float] = None,
    sigma_xy_px: float = 1.2,
    sigma_z_um: float = 0.4,
    amplitude: float = 300.0,
    background: float = 100.0,
    noise: float = 8.0,
    seed: int = 0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """A ``(T, Z, Y, X)`` uint16 stack and its truth.

    ``n_comets`` comets are alive at any time; one that dies is replaced by a
    new one elsewhere. Comet depths are uniform over the stack, or normal
    around ``z_centre_plane`` with ``z_spread_planes`` when both are given.
    """
    rng = np.random.default_rng(seed)
    v_um_s = speed_um_min / 60.0
    depth_um = (n_z - 1) * dz_um
    margin_um = 4 * sigma_xy_px * px_um
    extent_um = size * px_um

    def new_comet(t0: int) -> dict[str, Any]:
        if isotropic:
            sin_el = rng.uniform(-1.0, 1.0)
        else:
            sin_el = np.sin(np.radians(elevation_deg)) * rng.choice([-1.0, 1.0])
        cos_el = float(np.sqrt(max(0.0, 1.0 - sin_el ** 2)))
        azimuth = rng.uniform(0.0, 2 * np.pi)
        if z_centre_plane is not None and z_spread_planes is not None:
            z0 = float(rng.normal(z_centre_plane, z_spread_planes)) * dz_um
        else:
            z0 = rng.uniform(0.0, depth_um)
        return {
            "t0": t0,
            "life": int(rng.integers(lifetime_frames[0], lifetime_frames[1] + 1)),
            "p0": np.array([rng.uniform(margin_um, extent_um - margin_um),
                            rng.uniform(margin_um, extent_um - margin_um), z0]),
            "dir": np.array([cos_el * np.sin(azimuth), cos_el * np.cos(azimuth), sin_el]),
            "cos_el": cos_el,
        }

    comets = [new_comet(-int(rng.integers(0, lifetime_frames[1]))) for _ in range(n_comets)]
    born = list(comets)
    stack = np.full((n_t, n_z, size, size), background, dtype=np.float64)
    half = int(np.ceil(4 * sigma_xy_px))
    zs = np.arange(n_z) * dz_um
    for t in range(n_t):
        for k, comet in enumerate(comets):
            if t - comet["t0"] >= comet["life"]:
                comets[k] = comet = new_comet(t)
                born.append(comet)
            pos = comet["p0"] + comet["dir"] * v_um_s * (t - comet["t0"]) * dt_s
            y, x, z = pos[0] / px_um, pos[1] / px_um, pos[2]
            iy, ix = int(round(y)), int(round(x))
            y0, y1 = max(0, iy - half), min(size, iy + half + 1)
            x0, x1 = max(0, ix - half), min(size, ix + half + 1)
            if y0 >= y1 or x0 >= x1:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            spot = np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * sigma_xy_px ** 2))
            weight = np.exp(-((zs - z) ** 2) / (2 * sigma_z_um ** 2))
            stack[t, :, y0:y1, x0:x1] += amplitude * weight[:, None, None] * spot[None]
    stack += rng.normal(0.0, noise, stack.shape)
    truth = {
        "speed_um_min": speed_um_min,
        "in_plane_speed_um_min": [speed_um_min * c["cos_el"] for c in born],
        "n_comets_born": len(born),
        "px_um": px_um, "dz_um": dz_um, "dt_s": dt_s,
    }
    return np.clip(stack, 0, 65535).astype(np.uint16), truth


def write_ome(path: Any, stack: np.ndarray, *, px_um: float = 0.1, dz_um: float = 0.3,
              dt_s: float = 1.0) -> None:
    """Save a ``(T, Z, Y, X)`` stack as OME-TIFF with its calibration."""
    import tifffile

    tifffile.imwrite(
        str(path), stack, ome=True, photometric="minisblack",
        metadata={"axes": "TZYX", "PhysicalSizeX": px_um, "PhysicalSizeY": px_um,
                  "PhysicalSizeZ": dz_um, "TimeIncrement": dt_s, "TimeIncrementUnit": "s"},
    )

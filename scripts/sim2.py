"""An independent EB-comet simulator (numpy + scipy only; shares no code or design with mtrack.synth).

Model
-----
* n_mt plus ends are active at any time. Each growth episode starts at a uniform random position
  with a uniform random heading and a speed v ~ Normal(v_mean, v_sd) truncated at 0.25 v_mean.
* Paths curve: heading changes by kappa*ds + wander*sqrt(ds)*N(0,1); kappa ~ N(0, curv_sd) per
  episode (rad/um).
* Pauses: per frame with probability 1-exp(-pause_rate*dt) the end pauses for a geometric
  number of frames (mean pause_mean_s); the comet is invisible while paused (EB dissociates),
  then resumes at the same place, heading and speed under the SAME track id.
* Catastrophe: per frame with probability 1-exp(-cat_rate*dt) the episode ends (comet gone).
  A new episode is nucleated elsewhere, keeping density constant. Ends leaving the field end too.
* Comet image: an exponential tail (decay length L = tail_um_per_um_min * v) behind the tip,
  convolved with a Gaussian PSF (sigma psf_px), closed form via erfc; per-comet brightness
  lognormal (sd 0.3). Straight tail along the current heading.
* Camera: photons = bg*(1 + 0.2*smooth field) + signal; Poisson; + Normal(0, read_e); gain 1,
  offset 100 ADU. SNR = peak photons / sqrt(bg + read_e^2).
* Truth position: the intensity PEAK of the noiseless comet (tip minus the analytic peak offset
  along the heading), the same convention as mtrack.synth's default gt_position="peak".
  Truth speed: the episode speed v (um/min).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.special import erfc
from scipy.ndimage import gaussian_filter


def _profile_along(a, sig, L):
    # tail behind tip: g(a) = int_0^inf exp(-u/L) exp(-(a+u)^2/(2 sig^2)) du
    z = (a + sig * sig / L) / (sig * np.sqrt(2.0))
    # stable evaluation: exp(a/L + sig^2/2L^2) * erfc(z); use erfcx when z large
    from scipy.special import erfcx
    out = np.where(z < 5,
                   np.exp(np.clip(a / L + sig * sig / (2 * L * L), -700, 700)) * erfc(z),
                   erfcx(np.maximum(z, 5)) * np.exp(np.clip(a / L + sig * sig / (2 * L * L) - np.maximum(z, 5) ** 2, -700, 700)))
    return out


def _peak_offset(sig, L):
    a = np.linspace(-6 * L - 4 * sig, 4 * sig, 4001)
    g = _profile_along(a, sig, L)
    return float(a[np.argmax(g)]), float(g.max())


def simulate2(seed=0, n_frames=100, H=256, W=256, px_um=0.107, dt_s=2.0, n_mt=20,
              v_mean=15.0, v_sd=4.0, snr=6.0, bg=100.0, read_e=3.0, psf_px=1.3,
              tail_um_per_um_min=0.04, curv_sd=0.08, wander=0.05,
              pause_rate_per_min=0.4, pause_mean_s=4.0, cat_rate_per_min=0.6, margin_px=3.0):
    rng = np.random.default_rng(seed)
    dt_min = dt_s / 60.0
    p_pause = 1 - np.exp(-pause_rate_per_min * dt_min)
    p_cat = 1 - np.exp(-cat_rate_per_min * dt_min)
    p_resume = min(1.0, dt_s / pause_mean_s)
    noise_sd = np.sqrt(bg + read_e ** 2)
    peak_photons = snr * noise_sd
    ends = []
    next_id = [0]

    def new_end(t0):
        v = max(0.25 * v_mean, rng.normal(v_mean, v_sd))
        e = dict(id=next_id[0], y=rng.uniform(margin_px, H - margin_px), x=rng.uniform(margin_px, W - margin_px),
                 th=rng.uniform(0, 2 * np.pi), v=v, kappa=rng.normal(0, curv_sd), bright=np.exp(rng.normal(0, 0.3)),
                 paused=False, t0=t0)
        next_id[0] += 1
        return e

    ends = [new_end(0) for _ in range(n_mt)]
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    field = gaussian_filter(rng.normal(size=(H, W)), 25)
    field = field / (np.abs(field).max() + 1e-9)
    frames = np.zeros((n_frames, H, W), np.float32)
    rows = []
    for t in range(n_frames):
        clean = np.zeros((H, W), np.float64)
        for e in ends:
            if e["paused"]:
                continue
            L_px = tail_um_per_um_min * e["v"] / px_um
            off, gmax = _peak_offset(psf_px, L_px)
            hy, hx = np.sin(e["th"]), np.cos(e["th"])
            # truth = intensity peak
            py, px_ = e["y"] + off * hy, e["x"] + off * hx
            if margin_px <= py < H - margin_px and margin_px <= px_ < W - margin_px:
                rows.append((e["id"], t, py, px_, e["v"]))
            r = int(np.ceil(6 * L_px + 5 * psf_px))
            y0, y1 = max(0, int(e["y"]) - r), min(H, int(e["y"]) + r + 1)
            x0, x1 = max(0, int(e["x"]) - r), min(W, int(e["x"]) + r + 1)
            if y0 >= y1 or x0 >= x1:
                continue
            dy = yy[y0:y1, x0:x1] - e["y"]
            dx = xx[y0:y1, x0:x1] - e["x"]
            a = dy * hy + dx * hx
            c = -dy * hx + dx * hy
            img = np.exp(-c * c / (2 * psf_px ** 2)) * _profile_along(a, psf_px, L_px) / gmax
            clean[y0:y1, x0:x1] += peak_photons * e["bright"] * img
        photons = bg * (1 + 0.2 * field) + clean
        frames[t] = rng.poisson(photons).astype(np.float32) + rng.normal(0, read_e, (H, W)).astype(np.float32) + 100.0
        # advance dynamics to t+1
        new = []
        for e in ends:
            if e["paused"]:
                if rng.random() < p_resume:
                    e["paused"] = False
                new.append(e)
                continue
            if rng.random() < p_cat:
                new.append(new_end(t + 1))
                continue
            ds_um = e["v"] * dt_min
            nsub = 4
            for _ in range(nsub):
                d = ds_um / nsub
                e["th"] += e["kappa"] * d + wander * np.sqrt(d) * rng.normal()
                e["y"] += np.sin(e["th"]) * d / px_um
                e["x"] += np.cos(e["th"]) * d / px_um
            if not (0 <= e["y"] < H and 0 <= e["x"] < W):
                new.append(new_end(t + 1))
                continue
            if rng.random() < p_pause:
                e["paused"] = True
            new.append(e)
        ends = new
    gt = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "speed_um_min"])
    return frames, gt

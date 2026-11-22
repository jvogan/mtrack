"""Linking detections into tracks: two-step Linear Assignment Problem tracking.

The algorithm is the one from Jaqaman et al. (2008) *Nature Methods* 5:695, as
used by u-track and plusTipTracker:

1. **Frame-to-frame linking.** For each pair of consecutive frames, solve a
   Linear Assignment Problem over the squared distances between the particles,
   augmented with birth and death alternatives so that particles are allowed to
   appear and disappear. Solving the assignment *globally* per frame pair is what
   separates this from greedy nearest-neighbour: when two comets cross, the
   greedy choice commits to whichever pairing it evaluates first, while the LAP
   minimises total cost and therefore keeps both tracks straight.

2. **Gap closing.** The output of step 1 is a set of track *segments*, broken
   wherever a detection was missed. A second LAP links segment ends to later
   segment starts, gated on both distance and elapsed time, and the missing
   positions are filled by interpolation.

Motion model
------------
``method="lap_motion"`` (the default) is the reason this module exists. EB comets
move persistently and nearly ballistically at 10-25 µm/min, so a Brownian
nearest-neighbour cost — which assumes the best guess for where a particle will
be next is *where it is now* — systematically mislinks crossing comets. The
motion model instead predicts each track's next position from its recent
velocity and measures cost against that prediction, with an optional penalty for
direction reversals. ``method="lap_brownian"`` is the same machinery with
prediction disabled, and exists to make the difference measurable rather than
asserted.
"""

from __future__ import annotations

import math
from typing import Any, Literal, Optional, Sequence

import numpy as np
import pandas as pd

from .types import (
    POINT_COLUMNS,
    TRACK_STAT_COLUMNS,
    Calibration,
    _safe_finite_number,
    _safe_whole_number,
    _validate_point_table,
    empty_frame,
)

__all__ = [
    "link",
    "filter_tracks",
    "track_statistics",
    "suggest_max_distance_px",
    "speed_to_px_per_frame",
]

LinkMethod = Literal["lap_motion", "lap_brownian", "trackpy"]

#: Widest turn a comet may make across a closed gap, in radians.
#:
#: 30 degrees, chosen by sweeping against ground truth rather than by taste. A
#: microtubule is stiff over the second or two a closed gap spans, so a large
#: apparent turn nearly always means two different comets have been stitched
#: together. Mean over 2 seeds, 40 frames, at ``max_gap_frames=3`` where the
#: gate matters most:
#:
#: ============  ======  ========  ==================
#: preset         angle   IDF1      track purity
#: ============  ======  ========  ==================
#: low_snr        30      **0.666**  **0.800**
#: low_snr        60      0.616      0.725
#: low_snr        90      0.603      0.710
#: ============  ======  ========  ==================
#:
#: 30 degrees is never worse than 60 on any preset tested and is materially
#: better on the hard ones, so the tighter gate is free.
GAP_MAX_ANGLE_RAD = math.pi / 6.0

#: Exponent applied to the elapsed-frame count in the gap-closing cost. 1.5 makes
#: a 3-frame gap cost ~5.2x a 1-frame gap at equal distance, so the assignment
#: prefers the shortest explanation without forbidding longer ones outright.
GAP_COST_POWER = 1.5

#: Below this per-frame displacement (px) a direction is noise rather than
#: motion, so the angular gates are not applied.
_MIN_DIRECTED_SPEED_PX = 0.5


# --------------------------------------------------------------------------
# unit conversion
# --------------------------------------------------------------------------


def _has_physical_calibration(calib: Optional[Calibration]) -> bool:
    """Return whether both axes are measured well enough for physical gates.

    ``Calibration`` retains positive fallback values so pixel-only analysis can
    continue, but ``source == "assumed"`` means at least one axis is not a
    measurement. Those fallback numbers must never choose a linking gate.
    """
    return calib is not None and calib.source != "assumed"


def _positive_finite(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(
            f"{label} must be a {qualifier} finite number; got {value!r}"
        )
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"{label} must be a positive finite number; got {value!r}"
        ) from exc
    if not math.isfinite(out) or out < 0 or (not allow_zero and out == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(
            f"{label} must be a {qualifier} finite number; got {value!r}"
        )
    return out


def speed_to_px_per_frame(speed_um_min: float, calib: Calibration) -> float:
    """Convert a speed in µm/min into a per-frame displacement in pixels.

    This is the arithmetic that connects the biologist-facing number to the
    tracker's gate::

        px_per_frame = V [µm/min]
                     * (1/60) [min/s]
                     * frame_interval_s [s/frame]
                     / pixel_size_um [µm/px]

    Worked example: an EB3 comet growing at 20 µm/min, imaged at 2 s per frame
    with a 107 nm pixel, moves ``20 * 2 / 60 / 0.107 = 6.23`` px between
    successive frames. That number is the sanity anchor reported as
    ``qc.expected_step_px_at_20um_min``.
    """
    if calib.source == "assumed":
        raise ValueError(
            "speed conversion requires calibrated pixel size and frame interval; "
            "calibration source is assumed"
        )
    speed = _positive_finite(speed_um_min, "speed_um_min")
    if calib.pixel_size_um <= 0:
        raise ValueError(f"pixel_size_um must be positive; got {calib.pixel_size_um}")
    return speed * float(calib.frame_interval_s) / 60.0 / float(calib.pixel_size_um)


#: Fastest plus-end motion to allow when clamping an automatically chosen gate,
#: in µm/min. Growing EB3 comets run 10-25 µm/min and the fastest reported
#: plus-end *shrinkage* is around 40-50, so 60 is a ceiling no real microtubule
#: exceeds while still leaving headroom for an unusual preparation. It exists to
#: bound a statistical estimate with a physical fact.
MAX_PLAUSIBLE_SPEED_UM_MIN = 60.0


def _validate_detection_geometry(detections: pd.DataFrame) -> None:
    """Validate the fields used by the public gate-suggestion API."""
    if not isinstance(detections, pd.DataFrame):
        raise ValueError("detections must be a pandas DataFrame")
    required = ("frame", "y_px", "x_px")
    missing = [field for field in required if field not in detections]
    if missing:
        raise ValueError(f"detections is missing required columns: {missing}")
    for row_index, value in detections["frame"].items():
        frame = _safe_whole_number(value, f"detections[{row_index}].frame")
        if frame < 0:
            raise ValueError(
                f"detections[{row_index}].frame must be non-negative; got {value!r}"
            )
    for coordinate in ("y_px", "x_px"):
        for row_index, value in detections[coordinate].items():
            _safe_finite_number(
                value, f"detections[{row_index}].{coordinate}"
            )


def suggest_max_distance_px(
    detections: pd.DataFrame,
    calib: Optional[Calibration] = None,
    percentile: float = 50.0,
    safety: float = 2.5,
    floor_px: float = 2.0,
    max_speed_um_min: float = MAX_PLAUSIBLE_SPEED_UM_MIN,
) -> tuple[float, dict[str, Any]]:
    """Choose a linking distance from the observed frame-to-frame displacements.

    The heuristic, stated plainly:

    1. For every pair of consecutive frames, find each detection's *nearest*
       neighbour in the next frame and record that distance.
    2. Take the **median** of the pooled distribution and multiply by ``safety``.
    3. Floor at ``floor_px``; a gate below ~2 px is smaller than the localisation
       scatter of a real detection.
    4. **Clamp to what biology permits**, when a non-assumed ``calib`` is
       available: a gate may not exceed the displacement of a microtubule
       travelling at ``max_speed_um_min``. Assumed fallback values are never
       allowed to set this physical gate.

    Why the *median* and not a high percentile
    ------------------------------------------
    The nearest-neighbour distribution is a mixture. Detections that really do
    have a partner in the next frame contribute the true displacement; the many
    that do not — a comet that just vanished, a false positive, one that left the
    field — contribute the distance to some unrelated particle, which is large
    and unbounded. High percentiles therefore measure the *contamination*, not
    the motion. Measured against ground truth on the synthetic presets (true
    median step versus the estimator, px):

    ==============  ======  ======  ======  ======
    preset           true    p50     p90     p95
    ==============  ======  ======  ======  ======
    realistic_tirf   4.62    4.69   12.98   34.09
    easy             3.75    4.11   21.97   27.99
    drifting         4.53    4.57   12.70   29.51
    low_snr          4.50    6.61   73.01   86.34
    ==============  ======  ======  ======  ======

    The median is close to the true step for these presets. The 95th percentile
    can exceed the true step by a factor of 19.

    Why the clamp
    -------------
    A statistic can be wrong; a physical bound cannot. Even a badly contaminated
    estimate is capped at something a microtubule could actually do, so the
    failure mode becomes "slightly too tight" rather than "silently fabricates
    speed". When the clamp binds, ``gate_source`` is ``"clamped_to_biology"``.

    Prefer passing ``max_speed_um_min`` to :func:`link` outright whenever the
    expected biology is known — a gate derived from "comets grow at up to
    25 µm/min" is a statement about microtubules, whereas this one is a statement
    about the data.
    """
    _validate_detection_geometry(detections)
    if isinstance(percentile, (bool, np.bool_)) or not isinstance(
        percentile, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"percentile must be finite and in [0, 100]; got {percentile!r}"
        )
    try:
        percentile = float(percentile)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"percentile must be finite and in [0, 100]; got {percentile!r}"
        ) from exc
    if not math.isfinite(percentile) or not 0 <= percentile <= 100:
        raise ValueError(
            f"percentile must be finite and in [0, 100]; got {percentile!r}"
        )
    safety = _positive_finite(safety, "safety")
    floor_px = _positive_finite(floor_px, "floor_px")
    max_speed_um_min = _positive_finite(
        max_speed_um_min, "max_speed_um_min"
    )
    from scipy.spatial import cKDTree

    frames = np.sort(detections["frame"].unique())
    nn_between: list[np.ndarray] = []
    nn_within: list[np.ndarray] = []
    by_frame = {
        int(f): grp[["y_px", "x_px"]].to_numpy(dtype=float)
        for f, grp in detections.groupby("frame")
    }
    for f in frames:
        cur = by_frame.get(int(f))
        if cur is None or cur.shape[0] == 0:
            continue
        if cur.shape[0] > 1:
            d_within, _ = cKDTree(cur).query(cur, k=2)
            nn_within.append(d_within[:, 1])
        nxt = by_frame.get(int(f) + 1)
        if nxt is None or nxt.shape[0] == 0:
            continue
        d, _ = cKDTree(nxt).query(cur, k=1)
        nn_between.append(np.atleast_1d(d))

    diag: dict[str, Any] = {"source": "nearest_neighbour_percentile", "percentile": percentile,
                            "safety": safety}
    if not nn_between:
        diag["reason"] = "no consecutive frame pairs with detections"
        diag["value_px"] = float(floor_px)
        return float(floor_px), diag

    pooled = np.concatenate(nn_between)
    raw = float(np.percentile(pooled, percentile))
    gate = max(float(floor_px), raw * float(safety))
    unclamped = gate
    spacing = float(np.median(np.concatenate(nn_within))) if nn_within else float("nan")

    physical_calib = calib if _has_physical_calibration(calib) else None
    physical_limit = None
    if physical_calib is not None:
        physical_limit = speed_to_px_per_frame(
            float(max_speed_um_min), physical_calib
        )
        if gate > physical_limit and physical_limit < float(floor_px):
            # The localisation floor, not biology, sets the gate: at fast
            # frame rates 60 µm/min is under the floor, and the gate admits
            # faster motion than the clamp names (a1-math F7).
            gate = float(floor_px)
            diag["source"] = "floor_exceeds_biology"
            diag["clamp_reason"] = (
                f"{max_speed_um_min:g} um/min is {physical_limit:.2f} px per frame, under "
                f"the {float(floor_px):g} px localisation floor, so the gate is the floor "
                f"and admits up to "
                f"{float(floor_px) * physical_calib.pixel_size_um * 60.0 / physical_calib.frame_interval_s:.0f} "
                "um/min."
            )
        elif gate > physical_limit:
            gate = max(float(floor_px), physical_limit)
            diag["source"] = "clamped_to_biology"
            diag["clamp_reason"] = (
                f"the nearest-neighbour estimate suggested {unclamped:.1f} px, which "
                f"at {physical_calib.pixel_size_um:g} um/px and "
                f"{physical_calib.frame_interval_s:g} s frames permits "
                f"{unclamped * physical_calib.pixel_size_um * 60.0 / physical_calib.frame_interval_s:.0f} "
                f"um/min. No microtubule plus end moves that fast, so the gate was "
                f"clamped to {gate:.1f} px ({max_speed_um_min:g} um/min)."
            )

    diag.update(
        {
            "nn_displacement_p50_px": float(np.percentile(pooled, 50)),
            "nn_displacement_p95_px": float(np.percentile(pooled, 95)),
            "median_within_frame_spacing_px": spacing,
            "unclamped_px": unclamped,
            "physical_limit_px": physical_limit,
            "max_speed_um_min": (
                float(max_speed_um_min) if physical_calib is not None else None
            ),
            "physical_calibration_available": physical_calib is not None,
            "value_px": gate,
            "n_samples": int(pooled.size),
        }
    )
    if calib is not None and physical_calib is None:
        diag["physical_clamp_skipped_reason"] = (
            "calibration source is assumed; fallback physical units cannot set "
            "a linking gate"
        )
    if physical_calib is not None:
        diag["implied_max_speed_um_min"] = float(
            gate
            * physical_calib.pixel_size_um
            * 60.0
            / physical_calib.frame_interval_s
        )
    # Density ambiguity is recorded but deliberately NOT used to clamp: on a
    # genuinely dense field half the particle spacing can be smaller than the
    # real per-frame step, and clamping to it would fragment every track. It is
    # surfaced instead as a diagnostic that the QC layer turns into the
    # contract's `linking_too_permissive` flag, where a reviewer can see it.
    if np.isfinite(spacing) and gate > 0.5 * spacing:
        diag["density_warning"] = (
            f"Gate {gate:.1f} px exceeds half the median particle spacing "
            f"({spacing:.1f} px): the field is dense enough that distance alone "
            "cannot fully disambiguate links. Set max_speed_um_min from the "
            "expected biology to tighten it."
        )
    return gate, diag


# --------------------------------------------------------------------------
# the LAP core
# --------------------------------------------------------------------------


def _solve_lap(cost: np.ndarray, alt_cost: float) -> np.ndarray:
    """Solve one gated assignment with births and deaths allowed.

    ``cost`` is ``(n, m)``; entries that are ``inf`` are forbidden links.
    Returns an array of length ``n`` giving, for each row, the matched column or
    ``-1`` for "no link" (a death).

    The augmented matrix is the standard Jaqaman block topology, ``(n+m)`` square::

        +-----------------------+-----------------------+
        |  link costs  (n x m)  |  death  (n x n) diag  |
        +-----------------------+-----------------------+
        |  birth  (m x m) diag  |  dummy  (m x n) zeros |
        +-----------------------+-----------------------+

    The lower-right block is **zeros**, not a copy of the transposed link block.
    This matters and is easy to get wrong. When row ``i`` links to column ``j``,
    the assignment must also place birth-row ``n+j`` and fill death-column
    ``m+i``, and it does so with the single dummy entry ``[n+j, m+i]``. If that
    block carried the transposed link cost, every link would be charged
    **twice** while a birth-plus-death is charged once, silently doubling the
    price of linking. With zeros, the 1x1 case reduces to ``[[c, d], [b, 0]]``,
    where linking is chosen exactly when ``c < d + b`` — the intended criterion.

    ``alt_cost`` is the price of one birth or one death. Any value at or above
    half the squared gate makes a link inside the gate always preferable to a
    birth/death pair, which is the standard gate-dominant configuration: the gate
    decides what is *possible* and the LAP decides which possibility is globally
    cheapest.
    """
    from scipy.optimize import linear_sum_assignment

    n, m = cost.shape
    if n == 0 or m == 0:
        return np.full(n, -1, dtype=np.int64)

    finite = np.isfinite(cost)
    max_finite = float(cost[finite].max()) if finite.any() else 0.0
    # A forbidden entry must be finite (scipy rejects an infeasible matrix) but
    # large enough that it can never be part of an optimal solution. The
    # all-birth/death assignment always exists and costs (n+m)*alt_cost, so any
    # solution containing an entry above that bound is provably suboptimal.
    big = (n + m + 1) * (abs(alt_cost) + max_finite + 1.0)

    total = n + m
    aug = np.full((total, total), big, dtype=np.float64)
    aug[:n, :m] = np.where(finite, cost, big)
    death = aug[:n, m:]
    death[:] = big
    np.fill_diagonal(death, alt_cost)
    birth = aug[n:, :m]
    birth[:] = big
    np.fill_diagonal(birth, alt_cost)
    aug[n:, m:] = 0.0

    rows, cols = linear_sum_assignment(aug)
    out = np.full(n, -1, dtype=np.int64)
    for r, c in zip(rows, cols):
        if r < n and c < m and finite[r, c]:
            out[r] = c
    return out


def _pairwise_sq_distance(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Squared Euclidean distances between two ``(k, 2)`` coordinate sets."""
    diff = a[:, None, :] - b[None, :, :]
    return np.einsum("ijk,ijk->ij", diff, diff)


# --------------------------------------------------------------------------
# step 1: frame to frame
# --------------------------------------------------------------------------


class _Segment:
    """A run of consecutive-frame detections, built during step 1."""

    __slots__ = ("det_ids", "frames", "ys", "xs", "vy", "vx")

    def __init__(self, det_id: int, frame: int, y: float, x: float):
        self.det_ids = [int(det_id)]
        self.frames = [int(frame)]
        self.ys = [float(y)]
        self.xs = [float(x)]
        self.vy = 0.0
        self.vx = 0.0

    def extend(self, det_id: int, frame: int, y: float, x: float, alpha: float) -> None:
        step_y = y - self.ys[-1]
        step_x = x - self.xs[-1]
        if len(self.frames) == 1:
            # First observed step *is* the velocity estimate; there is nothing to
            # blend it with, and seeding from zero would halve the first
            # prediction and lose fast comets on their second link.
            self.vy, self.vx = step_y, step_x
        else:
            self.vy = alpha * step_y + (1.0 - alpha) * self.vy
            self.vx = alpha * step_x + (1.0 - alpha) * self.vx
        self.det_ids.append(int(det_id))
        self.frames.append(int(frame))
        self.ys.append(float(y))
        self.xs.append(float(x))

    def predict(self, n_frames: int = 1) -> tuple[float, float]:
        return self.ys[-1] + self.vy * n_frames, self.xs[-1] + self.vx * n_frames

    @property
    def n_points(self) -> int:
        return len(self.frames)


def _angular_cost_factor(
    vy: np.ndarray,
    vx: np.ndarray,
    step_y: np.ndarray,
    step_x: np.ndarray,
    penalty: float,
    min_speed_px: float,
) -> np.ndarray:
    """Multiplier penalising a proposed step that reverses the track's direction.

    ``1 + penalty * (1 - cos(delta)) / 2`` — unity for a step continuing straight
    ahead, ``1 + penalty`` for a full reversal. Applied only where both the
    existing velocity and the proposed step exceed ``min_speed_px``, because the
    direction of a sub-pixel step is noise and penalising it would be penalising
    the noise rather than the motion.
    """
    v_mag = np.hypot(vy, vx)
    s_mag = np.hypot(step_y, step_x)
    active = (v_mag >= min_speed_px) & (s_mag >= min_speed_px)
    with np.errstate(divide="ignore", invalid="ignore"):
        cos_delta = (vy * step_y + vx * step_x) / (v_mag * s_mag)
    cos_delta = np.clip(np.where(np.isfinite(cos_delta), cos_delta, 1.0), -1.0, 1.0)
    factor = 1.0 + penalty * (1.0 - cos_delta) / 2.0
    return np.where(active, factor, 1.0)


def _link_frames(
    detections: pd.DataFrame,
    max_distance_px: float,
    use_motion: bool,
    velocity_alpha: float,
    angle_penalty: float,
    alt_cost_factor: float,
) -> list[_Segment]:
    """Step 1. Returns the track segments produced by consecutive-frame linking."""
    gate_sq = float(max_distance_px) ** 2
    alt_cost = float(alt_cost_factor) * gate_sq
    min_speed_px = 0.5

    cols = detections[["frame", "det_id", "y_px", "x_px"]].to_numpy(dtype=float)
    frame_vals = cols[:, 0].astype(np.int64)
    order = np.argsort(frame_vals, kind="stable")
    cols = cols[order]
    frame_vals = frame_vals[order]

    unique_frames, starts = np.unique(frame_vals, return_index=True)
    bounds = list(starts) + [len(frame_vals)]
    per_frame = {
        int(unique_frames[i]): cols[bounds[i] : bounds[i + 1]]
        for i in range(len(unique_frames))
    }

    segments: list[_Segment] = []
    # active[k] is the index into `segments` of the track currently ending at
    # row k of the previous frame's detection block.
    active: list[int] = []
    prev_frame: Optional[int] = None

    for frame in unique_frames.tolist():
        block = per_frame[frame]
        n_det = block.shape[0]
        positions = block[:, 2:4]

        if prev_frame is None or frame != prev_frame + 1 or not active:
            # No consecutive predecessor: every detection starts a new segment.
            # Reconnection across the hole is gap closing's job (step 2).
            active = [
                len(segments) + i
                for i in range(n_det)
            ]
            for i in range(n_det):
                segments.append(
                    _Segment(int(block[i, 1]), frame, block[i, 2], block[i, 3])
                )
            prev_frame = frame
            continue

        n_active = len(active)
        pred = np.empty((n_active, 2))
        vel = np.zeros((n_active, 2))
        for k, seg_idx in enumerate(active):
            seg = segments[seg_idx]
            if use_motion and seg.n_points >= 2:
                pred[k] = seg.predict(1)
                vel[k] = (seg.vy, seg.vx)
            else:
                pred[k] = (seg.ys[-1], seg.xs[-1])

        cost = _pairwise_sq_distance(pred, positions)
        last = np.array(
            [[segments[i].ys[-1], segments[i].xs[-1]] for i in active], dtype=float
        )
        # Actual last-position-to-detection displacement, which is what the
        # biological speed limit constrains. Identical to `cost` whenever there
        # is no prediction, so this costs Brownian linking nothing.
        step = positions[None, :, :] - last[:, None, :]
        step_sq = np.einsum("ijk,ijk->ij", step, step)
        if use_motion and angle_penalty > 0:
            factor = _angular_cost_factor(
                np.broadcast_to(vel[:, 0:1], cost.shape),
                np.broadcast_to(vel[:, 1:2], cost.shape),
                step[:, :, 0],
                step[:, :, 1],
                angle_penalty,
                min_speed_px,
            )
            cost = cost * factor
        # Two separate jobs, so two separate tests. The prediction residual
        # chooses among plausible assignments; `max_distance_px` states what is
        # physically possible in one frame and must hold regardless of how well
        # a candidate agrees with the motion model. Gating only the residual
        # lets an accelerating object outrun its own declared speed limit by an
        # unbounded margin, because extrapolation moves the window with it.
        # This mirrors gap closing's gate 4, which already checks the actual
        # displacement rather than the prediction residual.
        cost = np.where((cost <= gate_sq) & (step_sq <= gate_sq), cost, np.inf)

        assignment = _solve_lap(cost, alt_cost)

        matched_cols = set()
        new_active: list[int] = [-1] * n_det
        for k, col in enumerate(assignment):
            if col >= 0:
                seg_idx = active[k]
                segments[seg_idx].extend(
                    int(block[col, 1]), frame, block[col, 2], block[col, 3],
                    velocity_alpha,
                )
                new_active[col] = seg_idx
                matched_cols.add(int(col))
        for i in range(n_det):
            if i not in matched_cols:
                new_active[i] = len(segments)
                segments.append(
                    _Segment(int(block[i, 1]), frame, block[i, 2], block[i, 3])
                )
        active = new_active
        prev_frame = frame

    return segments


# --------------------------------------------------------------------------
# step 2: gap closing
# --------------------------------------------------------------------------


#: Largest component (rows + cols) solved with the dense augmented matrix.
#: Larger ones go to :func:`_solve_sparse_lap`. At this size the dense matrix
#: is (2 x 1500)^2 doubles, 72 MB; components this large appear only in dense
#: movies with long gap-closing reach.
DENSE_LAP_MAX_SIZE = 3000

#: Most candidate gap-closing links one call evaluates. Above it the movie has
#: too many spots for its linking distance to be linked in bounded time and
#: memory, and :func:`link` refuses with :class:`TooManySpotsToLink`.
GAP_CLOSING_MAX_EDGES = 4_000_000


class TooManySpotsToLink(ValueError):
    """The movie has too many spots inside the linking distance to link."""


def _solve_sparse_lap(
    n_rows: int,
    n_cols: int,
    rows: np.ndarray,
    cols: np.ndarray,
    costs: np.ndarray,
    alt_cost: float,
) -> np.ndarray:
    """:func:`_solve_lap` on an edge list, without the dense matrix.

    The augmented graph keeps :func:`_solve_lap`'s block topology with only the
    entries that can be used: link ``r -> c`` (its cost), death ``r -> r'`` and
    birth ``c' -> c`` (``alt_cost`` each), and the dummy ``c' -> r'`` (zero) for
    every link edge. A link set ``L`` completes to a perfect matching by pairing
    ``c'`` with ``r'`` for each ``(r, c)`` in ``L``, so every link set the dense
    form can price is priced the same here, and every perfect matching here is
    one the dense form also has: the optimum is the same. Every perfect
    matching has ``n_rows + n_cols`` edges, so adding 1 to each weight (a
    stored zero would read as a missing edge) does not move it.
    """
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import min_weight_full_bipartite_matching

    out = np.full(int(n_rows), -1, dtype=np.int64)
    if n_rows == 0 or n_cols == 0 or len(costs) == 0:
        return out
    r = np.asarray(rows, dtype=np.int64)
    c = np.asarray(cols, dtype=np.int64)
    w = np.asarray(costs, dtype=np.float64)
    # One edge per pair, the cheapest, as np.minimum.at gives the dense form.
    order = np.lexsort((w, c, r))
    r, c, w = r[order], c[order], w[order]
    first = np.r_[True, (np.diff(r) != 0) | (np.diff(c) != 0)]
    r, c, w = r[first], c[first], w[first]
    ar = np.arange(n_rows, dtype=np.int64)
    ac = np.arange(n_cols, dtype=np.int64)
    alt = float(alt_cost)
    edge_r = np.concatenate([r, ar, n_rows + ac, n_rows + c])
    edge_c = np.concatenate([c, n_cols + ar, ac, n_cols + r])
    weight = np.concatenate([
        w, np.full(n_rows, alt), np.full(n_cols, alt), np.zeros(len(r)),
    ])
    # Shift every weight to be positive by no more than the smallest positive
    # gap, so distinct tiny costs stay distinct after the shift (adding 1
    # would round 1e-17 and 2e-17 to the same weight).
    positive = np.abs(weight[weight != 0])
    shift = min(1.0, float(positive.min())) if positive.size else 1.0
    weight = weight - min(0.0, float(weight.min())) + shift
    size = n_rows + n_cols
    graph = csr_matrix((weight, (edge_r, edge_c)), shape=(size, size))
    row_ind, col_ind = min_weight_full_bipartite_matching(graph)
    real = (row_ind < n_rows) & (col_ind < n_cols)
    out[row_ind[real]] = col_ind[real]
    return out


def _solve_sparse_lap_components(
    n_rows: int,
    n_cols: int,
    row_indices: np.ndarray,
    col_indices: np.ndarray,
    edge_costs: np.ndarray,
    alt_cost: float,
) -> np.ndarray:
    """Solve a gated LAP by independent components of its finite-edge graph.

    ``row_indices[k] -> col_indices[k]`` is one allowed link with cost
    ``edge_costs[k]``. Vertices absent from those arrays have no possible link
    and therefore remain unmatched.

    This is an exact factorisation, not a greedy approximation. Projecting the
    augmented Jaqaman assignment used by :func:`_solve_lap` onto its real link
    decisions gives the objective

    ``sum(link costs) + alt_cost * (unmatched rows + unmatched columns)``.

    Both the link sum and the unmatched-vertex terms are additive over connected
    components of the allowed bipartite graph. The dense zero-valued dummy block
    in :func:`_solve_lap` only completes an augmented permutation; it adds no
    coupling cost between components. Consequently, concatenating an optimum
    from every component is a global optimum, and restricting any global optimum
    to one component is optimal for that component.

    Each component is passed to the existing :func:`_solve_lap`, preserving its
    documented birth/death diagonals and, critically, its **zero** lower-right
    dummy block. Only impossible pairs between components are omitted.
    """
    out = np.full(int(n_rows), -1, dtype=np.int64)
    if n_rows == 0 or n_cols == 0 or len(edge_costs) == 0:
        return out

    rows = np.asarray(row_indices, dtype=np.int64)
    cols = np.asarray(col_indices, dtype=np.int64)
    costs = np.asarray(edge_costs, dtype=np.float64)
    if not (rows.ndim == cols.ndim == costs.ndim == 1):
        raise ValueError("sparse LAP edge arrays must be one-dimensional")
    if not (len(rows) == len(cols) == len(costs)):
        raise ValueError("sparse LAP edge arrays must have equal lengths")
    if (
        np.any(rows < 0)
        or np.any(rows >= n_rows)
        or np.any(cols < 0)
        or np.any(cols >= n_cols)
    ):
        raise ValueError("sparse LAP edge index out of bounds")
    if not np.isfinite(costs).all():
        raise ValueError("sparse LAP edge costs must be finite")

    # Union-find over distinct row and column vertex copies. A segment may have
    # both an incoming and an outgoing gap link, so its row/end and column/start
    # copies must remain separate exactly as they are in the bipartite LAP.
    parent = np.arange(n_rows + n_cols, dtype=np.int64)
    rank = np.zeros(n_rows + n_cols, dtype=np.int8)

    def find(vertex: int) -> int:
        root = int(vertex)
        while parent[root] != root:
            root = int(parent[root])
        while parent[vertex] != vertex:
            nxt = int(parent[vertex])
            parent[vertex] = root
            vertex = nxt
        return root

    def union(left: int, right: int) -> None:
        root_left = find(left)
        root_right = find(right)
        if root_left == root_right:
            return
        if rank[root_left] < rank[root_right]:
            root_left, root_right = root_right, root_left
        parent[root_right] = root_left
        if rank[root_left] == rank[root_right]:
            rank[root_left] += 1

    for row, col in zip(rows, cols):
        union(int(row), n_rows + int(col))

    edge_roots = np.fromiter(
        (find(int(row)) for row in rows), dtype=np.int64, count=len(rows)
    )
    order = np.argsort(edge_roots, kind="stable")
    ordered_roots = edge_roots[order]
    boundaries = np.flatnonzero(np.diff(ordered_roots)) + 1

    for edge_positions in np.split(order, boundaries):
        component_rows = np.unique(rows[edge_positions])
        component_cols = np.unique(cols[edge_positions])
        local_rows = np.searchsorted(component_rows, rows[edge_positions])
        local_cols = np.searchsorted(component_cols, cols[edge_positions])
        if len(component_rows) + len(component_cols) > DENSE_LAP_MAX_SIZE:
            # A dense augmented matrix for this component would hold
            # (rows + cols)^2 numbers: 4.6 GB and a cubic solve on the
            # nocodazole movie at 10 s per frame. The sparse solver
            # optimises the same objective over the same edges.
            assignment = _solve_sparse_lap(
                len(component_rows), len(component_cols),
                local_rows, local_cols, costs[edge_positions], alt_cost,
            )
            matched = np.flatnonzero(assignment >= 0)
            if matched.size:
                out[component_rows[matched]] = component_cols[assignment[matched]]
            continue
        local = np.full(
            (len(component_rows), len(component_cols)), np.inf, dtype=np.float64
        )
        # Duplicate edges are not generated by gap closing, but minimum.at
        # makes the helper's meaning unambiguous if a caller supplies them.
        np.minimum.at(local, (local_rows, local_cols), costs[edge_positions])

        assignment = _solve_lap(local, alt_cost)
        matched = np.flatnonzero(assignment >= 0)
        if matched.size:
            out[component_rows[matched]] = component_cols[assignment[matched]]

    return out


def _gap_closing_edges(
    segments: list[_Segment],
    max_distance_px: float,
    max_gap_frames: int,
    use_motion: bool,
    alt_cost_factor: float,
    max_angle_rad: float,
    max_speed_px_per_frame: Optional[float],
    cost_power: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Build only finite candidate edges for the gap-closing LAP.

    Temporal eligibility is enumerated frame-block by frame-block. A block
    contains ends at frame ``e`` and starts at ``e + dt`` for one allowed
    ``dt``; arrays over all segment pairs are never materialised.
    """
    n = len(segments)
    empty_indices = np.empty(0, dtype=np.int64)
    empty_costs = np.empty(0, dtype=np.float64)
    if n < 2 or max_gap_frames < 1:
        return empty_indices, empty_indices.copy(), empty_costs, 0.0

    end_frame = np.array([s.frames[-1] for s in segments], dtype=np.int64)
    start_frame = np.array([s.frames[0] for s in segments], dtype=np.int64)
    end_pos = np.array([[s.ys[-1], s.xs[-1]] for s in segments], dtype=float)
    start_pos = np.array([[s.ys[0], s.xs[0]] for s in segments], dtype=float)
    vel = np.array([[s.vy, s.vx] for s in segments], dtype=float)
    has_vel = np.array([s.n_points >= 2 for s in segments], dtype=bool)

    ends_by_frame: dict[int, list[int]] = {}
    starts_by_frame: dict[int, list[int]] = {}
    for index, frame in enumerate(end_frame):
        ends_by_frame.setdefault(int(frame), []).append(index)
    for index, frame in enumerate(start_frame):
        starts_by_frame.setdefault(int(frame), []).append(index)

    edge_rows: list[np.ndarray] = []
    edge_cols: list[np.ndarray] = []
    edge_costs: list[np.ndarray] = []
    worst_scaled_gate = 0.0
    n_edges = 0

    for elapsed in range(2, max_gap_frames + 2):
        dt_f = np.float64(elapsed)
        dt_cost_factor = np.power(np.maximum(dt_f, 1.0), float(cost_power))
        for end_value, row_list in ends_by_frame.items():
            col_list = starts_by_frame.get(end_value + elapsed)
            if col_list is None:
                continue

            row_ids = np.asarray(row_list, dtype=np.int64)
            col_ids = np.asarray(col_list, dtype=np.int64)
            row_end = end_pos[row_ids]
            col_start = start_pos[col_ids]
            row_vel = vel[row_ids]
            row_has_vel = has_vel[row_ids]

            if use_motion:
                predicted = (
                    row_end[:, None, :]
                    + row_vel[:, None, :]
                    * np.where(row_has_vel, 1.0, 0.0)[:, None, None]
                    * dt_f
                )
                gate = float(max_distance_px) * dt_f
            else:
                predicted = np.broadcast_to(
                    row_end[:, None, :], (len(row_ids), len(col_ids), 2)
                )
                gate = float(max_distance_px) * np.sqrt(np.maximum(dt_f, 1.0))

            diff = predicted - col_start[None, :, :]
            dist_sq = np.einsum("ijk,ijk->ij", diff, diff)
            allowed = dist_sq <= gate ** 2

            # Gate 4: implied speed across the gap. Actual straight-line
            # displacement (not prediction residual) over elapsed frames.
            step = col_start[None, :, :] - row_end[:, None, :]
            step_sq = np.einsum("ijk,ijk->ij", step, step)
            step_mag: Optional[np.ndarray] = None
            if max_speed_px_per_frame is not None and max_speed_px_per_frame > 0:
                step_mag = np.sqrt(step_sq)
                implied = step_mag / np.maximum(dt_f, 1.0)
                allowed &= implied <= float(max_speed_px_per_frame)

            # Gate 3: agreement of the predecessor heading with both the
            # displacement and the successor heading.
            if max_angle_rad is not None and max_angle_rad < math.pi:
                if step_mag is None:
                    step_mag = np.sqrt(step_sq)
                row_vel_mag = np.hypot(row_vel[:, 0], row_vel[:, 1])[:, None]
                with np.errstate(divide="ignore", invalid="ignore"):
                    cos_delta = (
                        row_vel[:, None, 0] * step[:, :, 0]
                        + row_vel[:, None, 1] * step[:, :, 1]
                    ) / (row_vel_mag * step_mag)
                cos_delta = np.where(np.isfinite(cos_delta), cos_delta, 1.0)
                testable = (
                    row_has_vel[:, None]
                    & (row_vel_mag > _MIN_DIRECTED_SPEED_PX)
                    & (step_mag > _MIN_DIRECTED_SPEED_PX)
                )
                angle_limit = math.cos(max_angle_rad)
                allowed &= ~testable | (cos_delta >= angle_limit)

                col_vel = vel[col_ids]
                col_has_vel = has_vel[col_ids]
                col_vel_mag = np.hypot(col_vel[:, 0], col_vel[:, 1])[None, :]
                with np.errstate(divide="ignore", invalid="ignore"):
                    cos_head = (
                        row_vel[:, None, 0] * col_vel[None, :, 0]
                        + row_vel[:, None, 1] * col_vel[None, :, 1]
                    ) / (row_vel_mag * col_vel_mag)
                cos_head = np.where(np.isfinite(cos_head), cos_head, 1.0)
                both_directed = (
                    row_has_vel[:, None]
                    & col_has_vel[None, :]
                    & (row_vel_mag > _MIN_DIRECTED_SPEED_PX)
                    & (col_vel_mag > _MIN_DIRECTED_SPEED_PX)
                )
                allowed &= ~both_directed | (cos_head >= angle_limit)

            if not allowed.any():
                continue

            local_rows, local_cols = np.nonzero(allowed)
            n_edges += int(local_rows.size)
            if n_edges > GAP_CLOSING_MAX_EDGES:
                # Refuse while counting, before the rest are built (second
                # reader: a check after concatenation bounds nothing).
                raise TooManySpotsToLink(
                    f"Too many spots to link: over {GAP_CLOSING_MAX_EDGES:,} possible "
                    f"gap-closing links among {n:,} track pieces; image faster or set a "
                    "shorter linking distance (--max-distance-px)."
                )
            scaled = dist_sq * dt_cost_factor
            edge_rows.append(row_ids[local_rows])
            edge_cols.append(col_ids[local_cols])
            edge_costs.append(scaled[local_rows, local_cols])
            worst_scaled_gate = max(
                worst_scaled_gate, float((gate ** 2) * dt_cost_factor)
            )

    if not edge_costs:
        return empty_indices, empty_indices.copy(), empty_costs, 0.0

    rows = np.concatenate(edge_rows)
    cols = np.concatenate(edge_cols)
    costs = np.concatenate(edge_costs)
    alt_cost = float(alt_cost_factor) * worst_scaled_gate
    return rows, cols, costs, alt_cost


def _close_gaps(
    segments: list[_Segment],
    max_distance_px: float,
    max_gap_frames: int,
    use_motion: bool,
    alt_cost_factor: float,
    max_angle_rad: float = GAP_MAX_ANGLE_RAD,
    max_speed_px_per_frame: Optional[float] = None,
    cost_power: float = GAP_COST_POWER,
) -> np.ndarray:
    """Step 2. Returns ``successor[i]`` = index of the segment following ``i``, or -1.

    Candidate links run from a segment's last frame ``e`` to another's first
    frame ``s`` with ``2 <= s - e <= max_gap_frames + 1``: a gap of ``s - e - 1``
    missing frames, at least one (``s - e == 1`` was already considered and
    rejected in step 1).

    Four independent gates, because distance alone over-merges
    -----------------------------------------------------------
    A gap-closing gate that only looks at distance and elapsed time will happily
    join two *different* comets that happen to end and begin near each other, and
    the resulting track contains one large spurious displacement that inflates
    the apparent growth rate. Measured on ``realistic_tirf``, a distance-only
    gate recovered 33 tracks where ground truth has 52 and reported growth 11%
    high. So a candidate must pass all of:

    1. **Time** — the gap is between 1 and ``max_gap_frames`` missing frames.
    2. **Distance** — the gate scales with the gap because the particle had
       longer to move: **linearly** in elapsed frames under the motion model (a
       comet at constant velocity covers proportionally more ground) and as
       ``sqrt`` of elapsed frames without it (a Brownian walker's displacement
       grows as the square root of time).
    3. **Direction** — the implied displacement must lie within
       ``max_angle_rad`` of the ending segment's own heading. Comets are
       persistent; a comet that reverses or turns 90 degrees across a two-frame
       gap is essentially never the same comet. This is the gate that
       distance cannot substitute for, because a wrong-direction neighbour can
       be closer than the right continuation.
    4. **Implied speed** — ``distance / elapsed_time`` must stay under a
       physically plausible plus-end speed. A three-frame gap otherwise admits
       three times the per-frame distance budget, which is far too generous.

    Cost is additionally multiplied by ``dt ** cost_power`` so that a long gap
    must be *more* compelling than a short one rather than merely as compelling,
    which biases the assignment toward the shortest explanation.

    Only temporally eligible frame blocks are evaluated. The resulting sparse
    bipartite graph is split into connected components, and each component is
    solved by the unchanged Jaqaman birth/death LAP. See
    :func:`_solve_sparse_lap_components` for the separability proof.
    """
    n = len(segments)
    if n < 2 or max_gap_frames < 1:
        return np.full(n, -1, dtype=np.int64)

    rows, cols, costs, alt_cost = _gap_closing_edges(
        segments,
        max_distance_px=max_distance_px,
        max_gap_frames=max_gap_frames,
        use_motion=use_motion,
        alt_cost_factor=alt_cost_factor,
        max_angle_rad=max_angle_rad,
        max_speed_px_per_frame=max_speed_px_per_frame,
        cost_power=cost_power,
    )
    if len(costs) == 0:
        return np.full(n, -1, dtype=np.int64)
    return _solve_sparse_lap_components(n, n, rows, cols, costs, alt_cost)


def _chain_segments(segments: list[_Segment], successor: np.ndarray) -> list[list[int]]:
    """Follow the successor links into chains, each becoming one output track."""
    n = len(segments)
    has_pred = np.zeros(n, dtype=bool)
    for i, nxt in enumerate(successor):
        if nxt >= 0:
            has_pred[int(nxt)] = True

    chains: list[list[int]] = []
    for i in range(n):
        if has_pred[i]:
            continue
        chain = [i]
        guard = 0
        cur = int(successor[i])
        while cur >= 0:
            chain.append(cur)
            cur = int(successor[cur])
            guard += 1
            if guard > n:  # cycle guard; LAP cannot produce one, but never loop forever
                break
        chains.append(chain)
    return chains


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------


def _points_from_chains(
    segments: list[_Segment], chains: list[list[int]]
) -> pd.DataFrame:
    """Build the :data:`~mtrack.types.POINT_COLUMNS` table, filling gap points.

    Gap points are linearly interpolated between the bracketing real detections
    and carry ``det_id == -1`` and ``gap == True``, so no downstream consumer can
    mistake an interpolated position for a measurement.
    """
    track_ids: list[int] = []
    frames: list[int] = []
    ys: list[float] = []
    xs: list[float] = []
    det_ids: list[int] = []
    gaps: list[bool] = []

    for track_id, chain in enumerate(sorted(chains, key=lambda c: segments[c[0]].frames[0])):
        prev_frame: Optional[int] = None
        prev_y = prev_x = 0.0
        for seg_idx in chain:
            seg = segments[seg_idx]
            if prev_frame is not None and seg.frames[0] > prev_frame + 1:
                n_missing = seg.frames[0] - prev_frame - 1
                for step in range(1, n_missing + 1):
                    frac = step / (n_missing + 1)
                    track_ids.append(track_id)
                    frames.append(prev_frame + step)
                    ys.append(prev_y + frac * (seg.ys[0] - prev_y))
                    xs.append(prev_x + frac * (seg.xs[0] - prev_x))
                    det_ids.append(-1)
                    gaps.append(True)
            for k in range(seg.n_points):
                track_ids.append(track_id)
                frames.append(seg.frames[k])
                ys.append(seg.ys[k])
                xs.append(seg.xs[k])
                det_ids.append(seg.det_ids[k])
                gaps.append(False)
            prev_frame = seg.frames[-1]
            prev_y, prev_x = seg.ys[-1], seg.xs[-1]

    if not track_ids:
        out = empty_frame(POINT_COLUMNS)
        return _coerce_point_dtypes(out)

    out = pd.DataFrame(
        {
            "track_id": np.asarray(track_ids, dtype=np.int64),
            "frame": np.asarray(frames, dtype=np.int64),
            "y_px": np.asarray(ys, dtype=np.float64),
            "x_px": np.asarray(xs, dtype=np.float64),
            "det_id": np.asarray(det_ids, dtype=np.int64),
            "gap": np.asarray(gaps, dtype=bool),
        }
    )
    return out.sort_values(["track_id", "frame"], kind="stable").reset_index(drop=True)


def _coerce_point_dtypes(points: pd.DataFrame) -> pd.DataFrame:
    """Force the POINT_COLUMNS dtypes, including on an empty frame.

    ``empty_frame`` makes every column float64. Downstream code groups by
    ``track_id`` and indexes movies by ``frame``, both of which need integers,
    and ``gap`` must be a real bool so ``~gap`` means what it looks like.

    Columns beyond :data:`~mtrack.types.POINT_COLUMNS` are preserved and ordered
    after them, so a caller can carry per-detection measurements through linking.
    """
    out = points.copy()
    for col, dtype in (
        ("track_id", "int64"), ("frame", "int64"), ("det_id", "int64"),
        ("y_px", "float64"), ("x_px", "float64"), ("gap", "bool"),
    ):
        if col in out.columns:
            out[col] = out[col].astype(dtype)
    extra = [c for c in out.columns if c not in POINT_COLUMNS]
    return out[list(POINT_COLUMNS) + extra]


def _carry_detection_columns(
    points: pd.DataFrame, detections: pd.DataFrame, columns: Sequence[str]
) -> pd.DataFrame:
    """Join named per-detection columns onto the linked points table.

    Gap-filled points keep ``NaN``: they have no detection behind them, so any
    value there would be fabricated. That is the same rule the CSV writer
    applies to ``intensity``/``snr``.

    This is what makes a measurement like the plus-end estimate usable
    downstream — without it ``tip_y_px`` exists on ``detections`` but cannot be
    reached from ``Result.points``, which is what dynamics and scoring read.
    """
    wanted = [c for c in columns if c in detections.columns and c != "det_id"]
    missing = [c for c in columns if c not in detections.columns]
    if missing:
        raise ValueError(
            f"carry_columns not present on detections: {sorted(missing)}. "
            f"Available: {sorted(c for c in detections.columns if c != 'det_id')}"
        )
    if not wanted or points.empty:
        return points
    lookup = detections[["det_id"] + wanted].drop_duplicates("det_id")
    out = points.merge(lookup, on="det_id", how="left")
    if "gap" in out.columns:
        out.loc[out["gap"].to_numpy().astype(bool), wanted] = np.nan
    return out


def link(
    detections: pd.DataFrame,
    calib: Optional[Calibration] = None,
    max_distance_px: Optional[float] = None,
    max_speed_um_min: Optional[float] = None,
    max_gap_frames: int = 2,
    method: LinkMethod = "lap_motion",
    velocity_alpha: float = 0.5,
    angle_penalty: float = 1.0,
    alt_cost_factor: float = 0.6,
    gap_max_angle_rad: float = GAP_MAX_ANGLE_RAD,
    gap_max_speed_um_min: float = MAX_PLAUSIBLE_SPEED_UM_MIN,
    gap_cost_power: float = GAP_COST_POWER,
    carry_columns: Optional[Sequence[str]] = None,
    return_params: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    """Link a detections table into tracks.

    Parameters
    ----------
    detections
        A table with at least ``frame``, ``det_id``, ``y_px``, ``x_px``, as
        produced by :func:`mtrack.detect.detect_spots`. ``frame`` may be any
        numeric dtype but every value must be a finite whole number; a
        non-integral or non-finite frame raises rather than being truncated.
    calib
        Calibration, required only when ``max_speed_um_min`` is used.
    max_distance_px
        Hard gate on the frame-to-frame displacement. ``None`` (default)
        auto-selects it with :func:`suggest_max_distance_px`; read that
        docstring for the heuristic and its bias.
    max_speed_um_min
        The biologist-facing way to set the gate: the fastest motion to allow,
        in µm/min. Converted with :func:`speed_to_px_per_frame`. Takes
        precedence over ``max_distance_px`` when both are given, because a bound
        from the biology is better evidence than one from the data's ambiguity.
        It bounds every link, including one that closes a gap: the straight
        displacement across a gap divided by the elapsed frames must not exceed
        it.
    max_gap_frames
        Number of consecutive *missing* frames a track may bridge. **2 by
        default, and this is a genuine trade-off rather than a free parameter** —
        set it deliberately.

        A gap has two possible causes and they want opposite treatment. A
        **dropout** (the comet dimmed below threshold for a frame or two) should
        be bridged; refusing fragments one real growth event into three. A
        **catastrophe** should *not* be bridged: the comet is gone, and the next
        growth phase of that microtubule is a genuinely new comet somewhere else
        with no observable continuity (``docs/VALIDATION.md`` — a ground-truth
        track is one growth *episode*, not one microtubule). Bridging those
        merges two episodes and inflates the apparent growth rate.

        Which cause dominates depends on the data, so the best value does too.
        Swept against ground truth (2 seeds, 40 frames, IDF1 / track purity);
        regenerate with ``scripts/method_snapshots.py`` and inspect
        ``examples/gap_closing_sweep.csv``:

        ================  =============  =============
        ``max_gap_frames``  realistic_tirf   low_snr
        ================  =============  =============
        0                  0.912 / 0.886  0.337 / 0.916
        2 (default)        0.894 / 0.853  0.574 / 0.836
        3                  0.880 / 0.828  0.666 / 0.800
        ================  =============  =============

        On clean data almost every gap is a catastrophe, so 0 is best and 2 costs
        ~0.02 IDF1. On noisy data most gaps are dropouts, so 2 buys +0.24 IDF1
        over 0. The default splits the difference; **use 0 for high-SNR data
        where you care about not merging episodes**, and 3 for dim data where
        recovering fragmented tracks matters more than purity.
    method
        ``"lap_motion"`` (default), ``"lap_brownian"`` or ``"trackpy"``. See the
        module docstring; ``"trackpy"`` delegates to :func:`trackpy.link` as an
        independently-tested baseline.
    velocity_alpha
        Weight of the newest step in the exponentially-weighted velocity
        estimate, in ``(0, 1]``. 0.5 gives an effective memory of ~2 steps:
        responsive enough to follow a comet that changes speed, smooth enough
        that one noisy localisation does not throw the prediction off.
    angle_penalty
        Cost multiplier for a direction reversal, ``0`` to disable. 1.0 doubles
        the cost of a fully reversed step, which is enough to break the tie in
        favour of the straight continuation when two comets cross, without
        forbidding the genuine direction change of a catastrophe.
    gap_max_speed_um_min
        Ceiling, in µm/min, on the implied speed of a gap-closing link: the
        straight displacement from the end of one segment to the start of the
        next, divided by the elapsed frames. Applied only with physical
        calibration; ``0`` disables it. When ``max_speed_um_min`` is also given,
        the applied cap is the smaller of the two. ``params`` records the
        applied cap as ``gap_speed_cap_um_min`` and
        ``gap_speed_cap_px_per_frame``, and which argument set it as
        ``gap_speed_cap_source``.
    alt_cost_factor
        Birth/death cost as a multiple of the squared gate. Any value ``>= 0.5``
        makes a link inside the gate always cheaper than a birth-plus-death
        pair, so the gate alone decides feasibility and the LAP decides the
        globally cheapest arrangement; 0.6 sits safely above that boundary.
    carry_columns
        Per-detection columns to join onto the output, e.g.
        ``["tip_y_px", "tip_x_px", "comet_length_px"]``. Gap-filled points get
        ``NaN`` for them, since there is no detection behind an interpolated
        position. Off by default so the points table keeps exactly
        :data:`~mtrack.types.POINT_COLUMNS`; switch it on when a per-detection
        measurement has to survive into ``Result.points``, which is what the
        dynamics and scoring layers read.
    return_params
        Also return the parameter record for ``Result.params["link"]``.

    Returns
    -------
    pandas.DataFrame
        Exactly :data:`~mtrack.types.POINT_COLUMNS`, sorted by
        ``(track_id, frame)``. Gap-filled points have ``det_id == -1`` and
        ``gap == True``. When ``return_params`` is set, a
        ``(points, params)`` tuple.
    """
    required = {"frame", "det_id", "y_px", "x_px"}
    missing = required - set(detections.columns)
    if missing:
        raise ValueError(f"detections is missing required columns: {sorted(missing)}")
    # Frames index the acquisition, so they are whole numbers or they are wrong.
    # The linker casts them to int64, which turns 0.9 and 1.1 into 0 and 1 and
    # links two detections 0.2 frames apart as one two-frame track — every
    # elapsed time and every speed downstream of that is then computed from a
    # frame separation that was invented by the cast. NaN is worse: it casts to
    # the int64 minimum. Reject both here rather than truncate silently.
    if len(detections):
        raw_frames = detections["frame"].to_numpy()
        bad_frame_type = np.fromiter(
            (
                isinstance(value, (bool, np.bool_))
                or not isinstance(value, (int, float, np.integer, np.floating))
                for value in raw_frames
            ),
            dtype=bool,
            count=len(raw_frames),
        )
        try:
            f = pd.to_numeric(
                detections["frame"], errors="coerce"
            ).to_numpy(dtype=float)
        except (TypeError, ValueError, OverflowError):
            f = np.full(len(detections), np.nan)
        bad = (
            bad_frame_type
            | ~np.isfinite(f)
            | (f != np.floor(f))
            | (f < 0)
            | (np.abs(f) > 2**53 - 1)
        )
        if bad.any():
            offender = detections["frame"].to_numpy()[bad][0]
            offender = offender.item() if hasattr(offender, "item") else offender
            raise ValueError(
                "detections['frame'] must hold whole frame numbers; "
                f"{int(bad.sum())} of {len(detections)} rows are not, the first "
                f"being {offender!r}. Truncating it to an integer would move the "
                "detection to another frame and change every duration and speed "
                "derived from it."
            )
        raw_ids = detections["det_id"].to_numpy()
        bad_id_type = np.fromiter(
            (
                isinstance(value, (bool, np.bool_))
                or not isinstance(value, (int, float, np.integer, np.floating))
                for value in raw_ids
            ),
            dtype=bool,
            count=len(raw_ids),
        )
        try:
            det_id = pd.to_numeric(
                detections["det_id"], errors="coerce"
            ).to_numpy(dtype=float)
        except (TypeError, ValueError, OverflowError):
            det_id = np.full(len(detections), np.nan)
        bad_id = (
            bad_id_type
            | ~np.isfinite(det_id)
            | (det_id != np.floor(det_id))
            | (det_id < 0)
            | (np.abs(det_id) > 2**53 - 1)
        )
        if bad_id.any():
            offender = detections["det_id"].to_numpy()[bad_id][0]
            offender = offender.item() if hasattr(offender, "item") else offender
            raise ValueError(
                "detections['det_id'] must hold finite whole identifiers; "
                f"{int(bad_id.sum())} of {len(detections)} rows do not, the first "
                f"being {offender!r}."
            )
        duplicate_id = pd.Series(det_id.astype(np.int64)).duplicated(keep=False)
        if duplicate_id.any():
            offender = int(det_id[np.flatnonzero(duplicate_id.to_numpy())[0]])
            raise ValueError(
                "detections['det_id'] must be unique across the movie; "
                f"identifier {offender} occurs more than once. Duplicate identifiers "
                "make per-detection measurements ambiguous when they are carried "
                "onto linked points."
            )
        for coordinate in ("y_px", "x_px"):
            raw_coordinates = detections[coordinate].to_numpy()
            bad_coordinate_type = np.fromiter(
                (
                    isinstance(value, (bool, np.bool_))
                    or not isinstance(
                        value, (int, float, np.integer, np.floating)
                    )
                    for value in raw_coordinates
                ),
                dtype=bool,
                count=len(raw_coordinates),
            )
            try:
                values = pd.to_numeric(
                    detections[coordinate], errors="coerce"
                ).to_numpy(dtype=float)
            except (TypeError, ValueError, OverflowError):
                values = np.full(len(detections), np.nan)
            bad_coordinate = bad_coordinate_type | ~np.isfinite(values)
            if bad_coordinate.any():
                offender = detections[coordinate].to_numpy()[bad_coordinate][0]
                offender = offender.item() if hasattr(offender, "item") else offender
                raise ValueError(
                    f"detections[{coordinate!r}] must contain finite coordinates; "
                    f"{int(bad_coordinate.sum())} of {len(detections)} rows do not, "
                    f"the first being {offender!r}."
                )
    velocity_alpha = _positive_finite(velocity_alpha, "velocity_alpha")
    if velocity_alpha > 1:
        raise ValueError(f"velocity_alpha must be in (0, 1]; got {velocity_alpha}")
    if method not in ("lap_motion", "lap_brownian", "trackpy"):
        raise ValueError(
            f"Unknown link method {method!r}; expected 'lap_motion', "
            "'lap_brownian' or 'trackpy'"
        )
    if max_distance_px is not None:
        max_distance_px = _positive_finite(
            max_distance_px, "max_distance_px"
        )
    if max_speed_um_min is not None:
        max_speed_um_min = _positive_finite(
            max_speed_um_min, "max_speed_um_min"
        )
    if isinstance(max_gap_frames, (bool, np.bool_)) or not isinstance(
        max_gap_frames, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"max_gap_frames must be a non-negative integer; got {max_gap_frames!r}"
        )
    try:
        max_gap_value = float(max_gap_frames)
        max_gap_int = int(max_gap_frames)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"max_gap_frames must be a non-negative integer; got {max_gap_frames!r}"
        ) from exc
    if (
        not math.isfinite(max_gap_value)
        or max_gap_value != max_gap_int
        or max_gap_int < 0
    ):
        raise ValueError(
            f"max_gap_frames must be a non-negative integer; got {max_gap_frames!r}"
        )
    max_gap_frames = max_gap_int
    angle_penalty = _positive_finite(
        angle_penalty, "angle_penalty", allow_zero=True
    )
    alt_cost_factor = _positive_finite(alt_cost_factor, "alt_cost_factor")
    gap_max_angle_rad = _positive_finite(
        gap_max_angle_rad, "gap_max_angle_rad", allow_zero=True
    )
    gap_cost_power = _positive_finite(gap_cost_power, "gap_cost_power")
    if gap_max_speed_um_min is not None:
        gap_max_speed_um_min = _positive_finite(
            gap_max_speed_um_min,
            "gap_max_speed_um_min",
            allow_zero=True,
        )

    params: dict[str, Any] = {
        "method": method,
        "max_gap_frames": int(max_gap_frames),
        "velocity_alpha": float(velocity_alpha),
        "angle_penalty": float(angle_penalty),
        "alt_cost_factor": float(alt_cost_factor),
    }

    physical_calib = calib if _has_physical_calibration(calib) else None
    if max_speed_um_min is not None and physical_calib is None:
        source = "missing" if calib is None else str(calib.source)
        raise ValueError(
            "max_speed_um_min requires calibrated pixel size and frame interval; "
            f"calibration source is {source}. Pass pixel_size_um and "
            "frame_interval_s, or use max_distance_px for a pixel-unit gate."
        )

    if detections.empty:
        if max_speed_um_min is not None:
            assert physical_calib is not None
            params["gate_source"] = "max_speed_um_min"
            params["max_speed_um_min"] = float(max_speed_um_min)
            params["max_distance_px"] = speed_to_px_per_frame(
                max_speed_um_min, physical_calib
            )
        else:
            params["max_distance_px"] = float(max_distance_px or 0.0)
        params["n_tracks"] = 0
        out = _coerce_point_dtypes(empty_frame(POINT_COLUMNS))
        return (out, params) if return_params else out

    # Resolve the gate.
    if max_speed_um_min is not None:
        assert physical_calib is not None
        gate = speed_to_px_per_frame(max_speed_um_min, physical_calib)
        params["gate_source"] = "max_speed_um_min"
        params["max_speed_um_min"] = float(max_speed_um_min)
    elif max_distance_px is not None:
        gate = float(max_distance_px)
        params["gate_source"] = "user"
    else:
        gate, diag = suggest_max_distance_px(detections, calib=calib)
        params["gate_source"] = diag.get("source", "auto")
        params["gate_diagnostics"] = diag
    if gate <= 0:
        raise ValueError(f"linking distance must be positive; got {gate}")
    params["max_distance_px"] = float(gate)
    # `linking_distance_px` is the name the contract uses for `qc.linking_distance_px`
    # and is what mtrack.qc.assess() looks for first. Both keys are written so the
    # QC layer never has to guess and older readers keep working.
    params["linking_distance_px"] = float(gate)
    params["physical_calibration_available"] = physical_calib is not None
    if calib is not None and physical_calib is None:
        params["physical_gate_skipped_reason"] = (
            "calibration source is assumed; linking used pixel-unit gates only"
        )
    if physical_calib is not None:
        params["max_distance_um"] = float(gate * physical_calib.pixel_size_um)
        params["linking_distance_um"] = float(
            gate * physical_calib.pixel_size_um
        )
        params["implied_max_speed_um_min"] = float(
            gate
            * physical_calib.pixel_size_um
            * 60.0
            / physical_calib.frame_interval_s
        )

    if method == "trackpy":
        points = _link_trackpy(detections, gate, max_gap_frames)
    else:
        use_motion = method == "lap_motion"
        segments = _link_frames(
            detections,
            max_distance_px=gate,
            use_motion=use_motion,
            velocity_alpha=velocity_alpha,
            angle_penalty=angle_penalty if use_motion else 0.0,
            alt_cost_factor=alt_cost_factor,
        )
        params["n_segments_before_gap_closing"] = len(segments)
        gap_speed_px = None
        if physical_calib is not None and gap_max_speed_um_min:
            gap_speed_px = speed_to_px_per_frame(
                float(gap_max_speed_um_min), physical_calib
            )
            params["gap_max_speed_um_min"] = float(gap_max_speed_um_min)
            params["gap_max_speed_px_per_frame"] = float(gap_speed_px)
        elif calib is not None and gap_max_speed_um_min:
            params["gap_speed_gate_skipped_reason"] = (
                "calibration source is assumed; gap closing used pixel distance "
                "and angle gates only"
            )
        # max_speed_um_min is the fastest motion the caller allows on any link,
        # so it also caps the implied speed across a gap. gap_max_speed_um_min
        # can tighten that cap but never relax it. The applied cap is recorded
        # separately from the gap-specific argument.
        gap_cap_px = gap_speed_px
        gap_cap_um_min = (
            float(gap_max_speed_um_min) if gap_speed_px is not None else None
        )
        gap_cap_source = (
            "gap_max_speed_um_min" if gap_speed_px is not None else None
        )
        if max_speed_um_min is not None and (
            gap_cap_px is None or gate < gap_cap_px
        ):
            gap_cap_px = gate
            gap_cap_um_min = float(max_speed_um_min)
            gap_cap_source = "max_speed_um_min"
        if gap_cap_px is not None:
            params["gap_speed_cap_px_per_frame"] = float(gap_cap_px)
            params["gap_speed_cap_um_min"] = gap_cap_um_min
            params["gap_speed_cap_source"] = gap_cap_source
        params["gap_max_angle_rad"] = float(gap_max_angle_rad)
        params["gap_cost_power"] = float(gap_cost_power)
        successor = _close_gaps(
            segments,
            max_distance_px=gate,
            max_gap_frames=int(max_gap_frames),
            use_motion=use_motion,
            alt_cost_factor=alt_cost_factor,
            max_angle_rad=gap_max_angle_rad,
            max_speed_px_per_frame=gap_cap_px,
            cost_power=gap_cost_power,
        )
        params["n_gaps_closed"] = int((successor >= 0).sum())
        chains = _chain_segments(segments, successor)
        points = _points_from_chains(segments, chains)

    if carry_columns:
        points = _carry_detection_columns(points, detections, carry_columns)
        params["carry_columns"] = list(carry_columns)
    points = _coerce_point_dtypes(points)
    params["n_tracks"] = int(points["track_id"].nunique()) if not points.empty else 0
    params["n_gap_points"] = int(points["gap"].sum()) if not points.empty else 0
    return (points, params) if return_params else points


def _link_trackpy(
    detections: pd.DataFrame, max_distance_px: float, max_gap_frames: int
) -> pd.DataFrame:
    """Delegate to :func:`trackpy.link` as an independent cross-check.

    trackpy's ``memory`` is the number of frames a particle may vanish for, which
    is exactly ``max_gap_frames``. trackpy does *not* interpolate the missing
    positions — it only permits the reconnection — so the gap points are filled
    here, by the same interpolation the LAP path uses, to keep the two methods'
    output tables directly comparable.

    Note that trackpy names its coordinate columns ``x``/``y``; ``pos_columns``
    is passed explicitly so mtrack's ``x_px``/``y_px`` are used without renaming
    (trackpy's ``x`` corresponds to mtrack's ``x_px``).
    """
    try:
        import trackpy
    except ImportError as exc:
        raise ImportError(
            "method='trackpy' needs trackpy. "
            "From the checkout, run python -m pip install -e 'python[trackpy]'."
        ) from exc

    # trackpy logs one INFO line per frame by default, which buries any real
    # output on a 300-frame movie. quiet() has existed since trackpy 0.3; the
    # AttributeError guard covers a build old enough to lack it, where the only
    # consequence is noisier logs.
    if hasattr(trackpy, "quiet"):
        trackpy.quiet()

    frame = detections[["frame", "det_id", "y_px", "x_px"]].copy()
    try:
        linked = trackpy.link(
            frame,
            search_range=float(max_distance_px),
            pos_columns=["y_px", "x_px"],
            t_column="frame",
            memory=int(max_gap_frames),
        )
    except Exception as exc:
        # trackpy refuses to solve a sub-network above a fixed size, raising
        # SubnetOversizeException. It is the one failure mode that reliably
        # appears on dense comet data, and its own message does not say what to
        # change, so translate it. Matched by name rather than by import because
        # the exception lives at different paths across trackpy versions.
        if type(exc).__name__ == "SubnetOversizeException":
            raise RuntimeError(
                f"trackpy could not link this movie at search_range="
                f"{max_distance_px:.2f} px: too many detections fall within one "
                "mutually-ambiguous group for its sub-network solver "
                f"({exc}).\nEither lower the gate (pass max_distance_px or "
                "max_speed_um_min explicitly), raise the detection threshold to "
                "thin the field, or use method='lap_motion', whose LAP solver has "
                "no sub-network size limit and handles dense fields directly."
            ) from exc
        raise

    # Rebuild via the shared segment machinery so gap filling, track ordering and
    # dtypes are identical to the LAP path.
    segments: list[_Segment] = []
    chains: list[list[int]] = []
    for _, grp in linked.sort_values(["particle", "frame"]).groupby("particle", sort=True):
        rows = grp[["frame", "det_id", "y_px", "x_px"]].to_numpy(dtype=float)
        chain: list[int] = []
        seg: Optional[_Segment] = None
        for r in rows:
            f, did, y, x = int(r[0]), int(r[1]), float(r[2]), float(r[3])
            if seg is not None and f == seg.frames[-1] + 1:
                seg.extend(did, f, y, x, 0.5)
            else:
                seg = _Segment(did, f, y, x)
                chain.append(len(segments))
                segments.append(seg)
        chains.append(chain)
    return _points_from_chains(segments, chains)


# --------------------------------------------------------------------------
# filtering and per-track statistics
# --------------------------------------------------------------------------


def filter_tracks(
    points: pd.DataFrame,
    min_length_frames: int = 5,
    min_displacement_px: float = 0.0,
    renumber: bool = True,
) -> pd.DataFrame:
    """Drop tracks that are too short or too stationary to be worth analysing.

    Parameters
    ----------
    min_length_frames
        Minimum number of real detections, excluding linearly interpolated gap
        points. 5 by default: fewer than about five observations cannot
        distinguish directed motion from a diffusing background particle, and
        an interpolated coordinate adds no evidence. The threshold is reported in
        ``summary.min_track_length_frames`` and the fraction removed drives the
        ``many_short_tracks`` QC flag, so raising it silently is not possible.
    min_displacement_px
        Minimum straight-line start-to-end displacement. 0 by default (keep
        everything), since a stationary track is meaningful for a pausing
        microtubule; raise it to isolate motile particles.
    renumber
        Renumber the surviving tracks 0..N-1. On by default so that
        ``track_id`` stays dense; set ``False`` to keep ids comparable with the
        unfiltered table.

    Returns
    -------
    pandas.DataFrame
        The same columns, containing only surviving tracks.
    """
    if isinstance(min_length_frames, (bool, np.bool_)) or not isinstance(
        min_length_frames, (int, np.integer)
    ):
        raise ValueError(
            "min_length_frames must be a positive integer; "
            f"got {min_length_frames!r}"
        )
    min_length_frames = int(min_length_frames)
    if min_length_frames < 1:
        raise ValueError(
            "min_length_frames must be a positive integer; "
            f"got {min_length_frames!r}"
        )
    if isinstance(min_displacement_px, (bool, np.bool_)) or not isinstance(
        min_displacement_px, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            "min_displacement_px must be a non-negative finite number; "
            f"got {min_displacement_px!r}"
        )
    min_displacement_px = float(min_displacement_px)
    if not math.isfinite(min_displacement_px) or min_displacement_px < 0:
        raise ValueError(
            "min_displacement_px must be a non-negative finite number; "
            f"got {min_displacement_px!r}"
        )
    if not isinstance(renumber, (bool, np.bool_)):
        raise ValueError(f"renumber must be boolean; got {renumber!r}")
    renumber = bool(renumber)

    if points.empty:
        return _coerce_point_dtypes(points)

    _validate_point_table(points)

    ordered = points.sort_values(["track_id", "frame"], kind="stable")
    grouped = ordered.groupby("track_id")
    if "gap" in points.columns:
        real = ~ordered["gap"].astype(bool)
        lengths = real.groupby(ordered["track_id"], sort=True).sum()
    else:
        lengths = grouped.size()
    keep = set(lengths[lengths >= min_length_frames].index)

    if min_displacement_px > 0:
        first = grouped[["frame", "y_px", "x_px"]].first()
        last = grouped[["frame", "y_px", "x_px"]].last()
        disp = np.hypot(
            last["y_px"].to_numpy() - first["y_px"].to_numpy(),
            last["x_px"].to_numpy() - first["x_px"].to_numpy(),
        )
        moving = set(np.asarray(first.index)[disp >= min_displacement_px])
        keep &= moving

    out = points[points["track_id"].isin(keep)].copy()
    if renumber and not out.empty:
        codes = {tid: i for i, tid in enumerate(sorted(out["track_id"].unique()))}
        out["track_id"] = out["track_id"].map(codes)
    return _coerce_point_dtypes(out.sort_values(["track_id", "frame"], kind="stable")
                                .reset_index(drop=True))


def _points_by_track(points: pd.DataFrame) -> Any:
    """``(track_id, frames, y, x, gap)`` per track, tracks by id, points by frame.

    The order a groupby on the frame-sorted table visits. For plain numeric
    ids each track is a slice of one sorted table (a pandas group per track
    cost more than the statistics); other id dtypes, such as categorical
    ones with their own order, keep the groupby.
    """
    by_frame = points.sort_values("frame", kind="stable")
    ids = by_frame["track_id"]
    if not (isinstance(ids.dtype, np.dtype) and ids.dtype.kind in "iuf"):
        for track_id, grp in by_frame.groupby("track_id", sort=True):
            yield (
                track_id,
                grp["frame"].to_numpy(dtype=float),
                grp["y_px"].to_numpy(dtype=float),
                grp["x_px"].to_numpy(dtype=float),
                grp["gap"].to_numpy().astype(bool) if "gap" in grp else np.zeros(len(grp), bool),
            )
        return
    by_frame = by_frame.loc[ids.notna()]
    order = np.argsort(by_frame["track_id"].to_numpy(), kind="stable")
    track_all = by_frame["track_id"].to_numpy()[order]
    frame_all = by_frame["frame"].to_numpy(dtype=float)[order]
    y_all = by_frame["y_px"].to_numpy(dtype=float)[order]
    x_all = by_frame["x_px"].to_numpy(dtype=float)[order]
    gap_all = (
        by_frame["gap"].to_numpy()[order].astype(bool)
        if "gap" in by_frame
        else np.zeros(len(by_frame), bool)
    )
    cuts = (np.flatnonzero(track_all[1:] != track_all[:-1]) + 1).tolist()
    for lo, hi in zip([0, *cuts], [*cuts, len(track_all)]):
        if hi > lo:
            yield (track_all[lo], frame_all[lo:hi], y_all[lo:hi], x_all[lo:hi],
                   gap_all[lo:hi])


def track_statistics(points: pd.DataFrame, calib: Calibration) -> pd.DataFrame:
    """Per-track geometry and kinematics.

    Produces exactly :data:`~mtrack.types.TRACK_STAT_COLUMNS`:

    ``duration_s``
        ``(end_frame - start_frame) * frame_interval_s``. The *elapsed* time, so
        a 2-point track spanning one interval has one interval of duration, not
        two frames' worth.
    ``displacement_um``
        Straight-line start-to-end distance.
    ``path_length_um``
        Summed step lengths. Always ``>= displacement_um``.
    ``straightness``
        ``displacement / path_length`` in ``(0, 1]``. 1 is perfectly straight;
        a growing microtubule tip should be close to 1, and a value near 0.5
        usually means the linker is jumping between different particles.
    ``mean_speed_um_min``
        ``path_length / duration``, i.e. speed along the path. Note this is not
        the mean of the per-step speeds, which is the same number only when the
        steps are evenly spaced in time — across a closed gap they are not.
    ``speed_sd_um_min``
        Standard deviation of the per-step speeds, taken between successive
        *real* detections only and each divided by the frames that interval
        actually spans. Interpolated gap points would otherwise repeat one
        invented velocity once per missing frame and shrink the scatter.
        Reported with ``ddof=1``, so it is NaN for a track with fewer than two
        observed intervals rather than a misleading zero.
    ``direction_rad``
        ``atan2(dy, dx)`` of the net displacement, in ``(-pi, pi]``.
    ``msd_alpha``
        Anomalous-diffusion exponent from a log-log fit of mean squared
        displacement against lag: ``MSD ~ t**alpha``. ~1 is diffusive, ~2 is
        ballistic (what a growing comet should give), <1 is confined. Computed
        from real detections only, for the same reason as ``speed_sd_um_min``:
        interpolated points are exactly ballistic by construction. NaN when the
        track has fewer than 5 real points (the reported ``n_points``), per the
        contract, because a two-decade-free fit to three lags is not a
        measurement.

    Physical fields are available only when their calibration axes are known:
    time is required for ``duration_s``, space for the two distance fields, and
    both for the two speed fields. The dimensionless geometry fields remain
    measurable in pixel/frame coordinates. Positive fallback calibration
    values are never exposed under physical-unit column names.
    """
    if points.empty:
        out = empty_frame(TRACK_STAT_COLUMNS)
        return out

    _validate_point_table(points)

    # The provenance helper owns the legacy aggregate-source compatibility
    # rule. Import lazily so the hot linking module does not take on QC's import
    # cost merely to link detections.
    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, dt_status = _calibration_axis_status(calib)
    known = {"metadata", "user", "provided"}
    spatial_known = px_status in known
    temporal_known = dt_status in known
    px_um = float(calib.pixel_size_um)
    dt_s = float(calib.frame_interval_s)
    rows: list[dict[str, Any]] = []

    for track_id, frames, y_px, x_px, gap in _points_by_track(points):

        n_real = int((~gap).sum())
        elapsed_frames = float(frames[-1] - frames[0])
        duration_s = elapsed_frames * dt_s if temporal_known else np.nan
        displacement_px = float(
            math.hypot(y_px[-1] - y_px[0], x_px[-1] - x_px[0])
        )
        steps_px = np.hypot(np.diff(y_px), np.diff(x_px))
        path_length_px = float(steps_px.sum())
        displacement = displacement_px * px_um if spatial_known else np.nan
        path_length = path_length_px * px_um if spatial_known else np.nan
        straightness = (
            displacement_px / path_length_px if path_length_px > 0 else np.nan
        )
        mean_speed = (
            path_length / duration_s * 60.0
            if spatial_known
            and temporal_known
            and duration_s > 0
            else np.nan
        )

        if spatial_known and temporal_known:
            # Variability of *observed* speed, so only intervals bounded by two
            # real detections count. Interpolated gap points repeat one invented
            # constant velocity once per missing frame; including them would
            # overweight that single fabricated value and shrink the reported
            # scatter, making the estimate look more confident precisely where
            # the evidence is thinnest. Each surviving interval is divided by
            # the frames it actually spans, which may be more than one.
            real = ~gap
            real_steps_px = np.hypot(np.diff(y_px[real]), np.diff(x_px[real]))
            step_dt = np.diff(frames[real]) * dt_s
            with np.errstate(divide="ignore", invalid="ignore"):
                step_speeds = np.where(
                    step_dt > 0,
                    real_steps_px * px_um / step_dt * 60.0,
                    np.nan,
                )
            speed_sd = (
                float(np.nanstd(step_speeds, ddof=1))
                if step_speeds.size >= 2
                else np.nan
            )
        else:
            speed_sd = np.nan
        direction = float(
            math.atan2(y_px[-1] - y_px[0], x_px[-1] - x_px[0])
        )

        rows.append(
            {
                "track_id": int(track_id),
                "start_frame": int(frames[0]),
                "end_frame": int(frames[-1]),
                "n_points": int((~gap).sum()),
                "n_gaps": int(gap.sum()),
                "duration_s": duration_s,
                "displacement_um": displacement,
                "path_length_um": path_length,
                "straightness": straightness,
                "mean_speed_um_min": mean_speed,
                "speed_sd_um_min": speed_sd,
                "direction_rad": direction,
                # Constant spatial and temporal scale factors cancel from the
                # log-log slope, so this remains a valid dimensionless result
                # when one or both physical axes are unknown.
                # Real detections only, for the reason speed_sd uses them: a
                # linear fill is exactly ballistic, so it would manufacture the
                # very conclusion this exponent exists to test. `_msd_alpha`
                # pairs frames by number, so the real subset simply omits the
                # invented displacements, and the count gate becomes the
                # emitted `n_points` — the contract's "n" for this field.
                "msd_alpha": (
                    _msd_alpha(frames[~gap], y_px[~gap], x_px[~gap], 1.0)
                    if n_real >= 5
                    else np.nan
                ),
            }
        )

    out = pd.DataFrame(rows, columns=list(TRACK_STAT_COLUMNS))
    for col in ("track_id", "start_frame", "end_frame", "n_points", "n_gaps"):
        out[col] = out[col].astype("int64")
    return out


def _msd_alpha(
    frames: np.ndarray, y_um: np.ndarray, x_um: np.ndarray, dt_s: float
) -> float:
    """Slope of log(MSD) against log(lag): the anomalous diffusion exponent.

    This is the ``track_stats.msd_alpha`` field. Lags are taken in *frames*, up
    to ``max(3, n // 4)`` where ``n`` is the number of points passed, because
    the MSD at long lags averages over very few independent displacements and
    its scatter would otherwise dominate the fit. The floor of three lags
    governs tracks shorter than 16 points: a 5-point track fits lags 1 to 3. A
    lag enters the fit only with at least two displacement pairs, and fewer
    than three such lags give NaN. :func:`mtrack.dynamics.per_track_msd_alpha`
    returns this estimator; :func:`mtrack.dynamics.msd` fits a different set
    of lags and reports its exponent as ``msd_fit_alpha``.
    """
    n = frames.size
    # Five contiguous points are the public minimum and provide three lags with
    # at least two displacement pairs each (1, 2 and 3).  Keeping the historical
    # floor at two made every 5--11 point track fail the three-lag fit despite
    # satisfying that contract.
    max_lag = max(3, n // 4)
    lags: list[float] = []
    msd: list[float] = []
    frame_to_i = {int(f): i for i, f in enumerate(frames)}
    for lag in range(1, max_lag + 1):
        vals: list[float] = []
        for f in frames:
            j = frame_to_i.get(int(f) + lag)
            if j is None:
                continue
            i = frame_to_i[int(f)]
            vals.append((y_um[j] - y_um[i]) ** 2 + (x_um[j] - x_um[i]) ** 2)
        if len(vals) >= 2:
            lags.append(lag * dt_s)
            msd.append(float(np.mean(vals)))
    if len(lags) < 3:
        return float("nan")
    # A stationary track has zero MSD. It has no log-log exponent, but that is
    # an ordinary unmeasurable result rather than a runtime warning.
    with np.errstate(divide="ignore", invalid="ignore"):
        lg = np.log(np.asarray(lags))
        lm = np.log(np.asarray(msd))
    ok = np.isfinite(lg) & np.isfinite(lm)
    if ok.sum() < 3:
        return float("nan")
    slope = np.polyfit(lg[ok], lm[ok], 1)[0]
    return float(slope)

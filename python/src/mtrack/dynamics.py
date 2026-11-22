"""Dynamic instability: turning tracks into growth / pause / shrink numbers.

This module converts a table of tracked positions into the quantities a cell
biologist actually publishes — growth rate, shrinkage rate, catastrophe and
rescue frequency, percent time in each phase, and dynamicity — plus a
mean-squared-displacement analysis.

Read this before quoting anything it produces.

1. What "distance" means here
-----------------------------
A microtubule tip moves along an essentially straight path. To segment its
behaviour we first collapse each 2-D track to a **1-D signal: signed distance
along the track's own principal axis**, not cumulative path length.

That choice is not cosmetic. Cumulative path length is a sum of ``|step|``
terms, and ``|step|`` is a *positively biased* estimate of the true step: with
isotropic localisation noise of s.d. ``sigma`` per axis, a stationary particle
still accumulates ``~sigma * sqrt(pi)`` of "path" per frame. Over a 100-frame
track (99 intervals) at 0.1 µm precision and 2 s frames that is 17.5 µm of pure
fiction, i.e. an apparent 5.3 µm/min "growth rate" from a particle that never
moved. Path
length also cannot go down, so it can never represent shrinkage at all.

Projection onto the principal axis removes the path-length inflation — noise
perpendicular to the axis is discarded, and noise along it is symmetric about
the fitted line. A signed least-squares slope on a fixed axis known
independently of the data has zero-mean localisation error under independent,
identically distributed noise. Here the axis is estimated from the same noisy
positions and usually oriented by the observed motion, so the reported speed is
not exactly unbiased: at zero true motion its mean is positive, and at low
signal it carries a smaller magnitude bias of the same kind. That residual
bias falls with phase length and signal, and it is far smaller than the
path-length bias above. The axis is obtained by PCA of the track's positions
(equivalently, total least squares). ``projection="net"`` (project onto the start→end vector)
and ``projection="path"`` (the biased cumulative path length, provided only so
the difference can be measured) are also available.

``docs/SCIENCE.md`` §3.5 states the rule as never sum, always fit. On the
committed product benchmark
(``examples/product_benchmark/benchmark_results_product.csv``, column
``biology_path_length_inflation``) the summed path length runs 1.01 to 1.16
times the linear-fit rate on the same tracks, highest on ``low_snr``. The
inflation grows with ``sigma / (v * dt)``, so slow tips, short frame intervals
and poor localisation make it larger. That is why the projection is the
default and why this reasoning is written down here rather than left to be
rediscovered.

1a. Which way is "out"?
-----------------------
PCA gives an axis, not a direction, and the direction decides which phases are
growth and which are shrinkage. A single track does not say where the minus end
is, so a convention is needed, and the obvious ones are wrong:

* *"the furthest point from the start is positive"* inverts a tip that grows
  1 µm and then depolymerises 5 µm past where it started — a completely
  ordinary event. Measured on 300 synthetic tracks with exponentially
  distributed growth times, this rule flipped 52 of them and biased the
  catastrophe frequency 13% low.
* *"net displacement is positive"* inverts the same tracks, and is undefined for
  a tip that returns to its starting point.

The default here is ``orient="first_phase"``: the axis points along the **first
resolvable phase** of the track (the first segment that passes the same rate and
displacement criteria used for classification). For tip labels it is correct
whenever tracking begins during growth, which is the normal case since that is
when a tip becomes distinguishable. For EB comets it is correct whenever the
first resolvable block is the comet itself. A comet exists only while the tip
grows, but a track can open with a few mislinked points. If those points form
a resolvable block moving the other way, the whole track is reversed: the
mislink is reported as growth, the real comet becomes a backward ``pause``, and
the track adds no termination. ``dynamics.n_tracks_ending_backward_comet``
counts tracks that end that way. The pipeline (``mtrack.track``) therefore
orients comet tracks with ``orient="net"`` (``orientation_source=
"net_displacement"``): a comet is visible only while its tip grows, so the
whole track's start-to-end displacement is its growth direction, and a short
mislinked first piece cannot reverse it. This function's own default stays
``"first_phase"`` for labelled tips; ``docs/SCIENCE.md`` §2.3 gives the
measured cost of each.

It is *not* correct if a tip is first picked up mid-depolymerisation; that track
will have its phases inverted and no local rule can save it. Pass
``growth_direction_yx=(dy, dx)`` — pointing from the minus end outward, e.g.
from a seed or centrosome position — whenever it is known, and the ambiguity
disappears. ``orient="net"`` and ``orient="max_excursion"`` are available for
comparison.

2. Segmenting the 1-D signal
----------------------------
Two methods, both exposed, because they disagree in interesting ways:

``method="changepoint"`` (default)
    Optimal partitioning by dynamic programming with an L2 cost on a **linear**
    (not constant) model per segment, and a penalty per change point. This is
    the same objective as ``ruptures``' ``Dynp``/``Pelt`` with ``CostLinear``,
    implemented here because ``ruptures`` is not a dependency. Cost of a
    candidate segment is the residual sum of squares of its least-squares line,
    computed in O(1) from prefix sums, so the whole thing is O(n^2) per track
    with a vectorised inner loop. The penalty is
    ``penalty_scale * sigma^2 * log(n)`` — a BIC-shaped penalty, where ``sigma``
    is a robust estimate of localisation noise pooled over the whole movie. It
    uses adjacent-slope residuals normalised by their exact irregular frame
    gaps, which annihilate local linear motion and remain in position units.
    On regularly sampled data this reduces to the usual second difference
    divided by ``sqrt(6)``.

``method="velocity"``
    Smooth the signal, differentiate, threshold the instantaneous velocity
    frame by frame, and group runs. This is what many published pipelines
    actually do. It is faster and has no free penalty, but it cannot place a
    transition more precisely than the smoothing window and it fragments badly
    under noise.

Both methods then go through the same finishing stage: segments shorter than
``min_segment_frames`` are absorbed into the neighbour with the closest slope,
each segment is refitted by least squares, classified, and adjacent segments of
the same class are merged and refitted, until nothing changes.

Labelled tips with ``method="changepoint"`` get two more steps, because a
transition that falls between two frames puts the shared sample on only one of
the two lines. A rate is fitted without a boundary sample shared with a
neighbour while at least ``min_segment_frames`` observations remain. A pause
between growth and shrink is replaced by the crossing of its two neighbouring
lines when that hinge fits the pause's samples within one change-point
penalty; the search inserts such a three-point pause when a reversal falls
between two frames. The penalty is the one the search starts with: a
``max_segments`` cap raises the search's own penalty and leaves this test
alone. Comet mode and ``method="velocity"`` take neither step.

3. Classification convention
----------------------------
A segment is ``growth`` / ``shrink`` only if it satisfies **both**

* a rate criterion — ``|speed| >= pause_threshold``, and
* a displacement criterion — ``|length| >= min_displacement_um`` (default
  0.5 µm).

Everything else is ``pause``. Both criteria are exposed; set
``min_displacement_um=0.0`` to use the rate criterion alone.

**The pause threshold adapts to the data, and it has to.** There is no canonical
number in µm/min. ``docs/SCIENCE.md`` §1.4 collects the evidence and quotes
Gierke, Kumar & Wittmann (Methods Cell Biol 2010;97:15-33,
doi:10.1016/S0091-679X(10)97002-7) saying so directly: the threshold for a pause
"is relatively arbitrary and largely depends on the imaging conditions". Any
fixed value chosen for one acquisition can be unsuitable for
the next, because the smallest measurable rate scales with the frame interval::

    v_min [µm/min] = localisation_error_px * pixel_size_um * 60 / frame_interval_s

At 0.107 µm/px with 1 px of error that is 3.2 µm/min at Δt = 2 s but
**10.3 µm/min at Δt = 0.625 s**. A fixed 0.5 µm/min cut would sit 6-20x *below*
the frame-to-frame noise floor and never fire, so jitter would be scored as real
growth.

That floor applies to differencing consecutive frames. This module does not
difference frames — it fits a line over the whole phase, so the relevant
quantity is the **standard error of the fitted slope**::

    SE_slope [µm/frame] = sigma / sqrt(sum((t - t_mean)^2))

which for evenly spaced samples is ``sigma * sqrt(12 / (N(N^2-1)))``. At
sigma = 100 nm and Δt = 2 s that is 0.33 µm/min over 10 frames but 1.34 µm/min
over 4 frames. So the effective threshold is::

    pause_threshold = max(pause_speed_um_min, n_sigma_pause * SE_slope)

evaluated **per segment**, with ``n_sigma_pause = 2.0`` by default: a phase is a
pause unless its rate differs from zero by at least 2 standard errors. This
adapts automatically to phase length, pixel size, frame interval and
localisation precision, which is the only way the classification is comparable
across acquisitions. ``pause_speed_um_min`` (default 0.5) survives as a
**floor**, so the module never claims a precision the optics cannot support.
Set ``n_sigma_pause=0`` to use the fixed floor alone.

Why 0.5 µm/min as the floor: it is 8 nm/s, i.e. a 17 nm displacement per 2 s
frame, an order of magnitude below single-molecule localisation precision, and
3-5% of a typical in-cell growth rate.

Why 0.5 µm of displacement: it is about **twice the optical resolution limit**.
The Rayleigh criterion ``d = 0.61 lambda / NA`` gives 222 nm at
lambda_em = 510 nm and NA 1.4 (~250 nm in practice), so 0.5 µm is ~2x that and
~5 px at 0.107 µm/px — comfortably above localisation error. The displacement floor is an optical convention of mtrack.

**Which way the criteria err.** Requiring *both* biases toward calling things
pause: a slow-but-long phase (0.3 µm/min for 100 s = 0.5 µm) passes the
displacement test and fails the rate test, so it is scored as a pause. That is
the conservative direction, and it is the direction ``docs/SCIENCE.md`` §1.4
warns about, so ``percent_time["pause"]`` is the output most sensitive to these
two numbers and should be read as an upper estimate. If every segment is pause,
the summary reports 0/100/0 and zero dynamicity only when the point trace is
stationary or bounded by the recorded noise/displacement floor. Coherent fitted
motion or a larger raw excursion makes both quantities ``None``: no directional
phase was resolved, which is not the same measurement as zero exchange.

**Sign convention.** ``speed_um_min`` and ``length_um`` in the segment table are
*signed* along the growth axis: shrinkage is negative. The ``summary`` block
reports ``shrink_rate_um_min`` as a positive magnitude, which is how shrinkage
rates are conventionally quoted.

**Frame counts versus intervals.** A segment spanning frames ``a..b`` inclusive
contains ``b - a + 1`` frames but only ``b - a`` *intervals*, and elapsed time is
carried by the intervals::

    duration_s = (end_frame - start_frame) * frame_interval_s

Using the frame count instead would inflate every duration by one interval —
2-5% at typical segment lengths, small enough to look plausible and large enough
to move a p-value. The same convention governs the ``percent_time``
denominators and every per-minute frequency in this module. Adjacent segments
**share their boundary frame**, so the durations tile the track exactly and sum
to ``(last_frame - first_frame) * frame_interval_s``.

**Report the median, not the mean.** ``growth_rate_um_min`` carries mean, sd,
median and n, but the median is the headline. Mislinking puts a fat right tail on
the rate distribution and the mean follows it. In an early measurement against a
synthetic truth the mean was 61% high and the median 4.6% high. No committed
file reproduces that pair or the run behind it, and on the
current product benchmark mean and median agree within a few percent, so treat
it as the direction of the effect, not its size. The mean is reported because
the contract asks for it, not because it is the number to quote.

**The first and last segment of every track are censored.** They are truncated by
the start and end of the track rather than by a real transition, so their
*durations* are lower bounds. Their *rates* are unaffected — a partial phase
still has the right slope — so rate statistics are safe while phase-duration
statistics and anything derived from them are not.
``summary["dynamics"]["n_segments_censored"]`` counts them.

4. The honesty requirement: EB comets (``comet_mode=True``)
-----------------------------------------------------------
EB1/EB3/GFP-EB comets report a nucleotide-dependent structural region at the
growing end, not the extreme polymer endpoint and not a shrinking end. When
that growing-end signal disappears, the microtubule's subsequent state is not
observed. Therefore, from comet data:

* Shrinkage rate is **not observable**. This module emits no ``shrink``
  segments in comet mode, ever.
* Rescue frequency is **not observable**. Reported as ``None``, never 0.
* Dynamicity is **not computable** (it needs the shrinkage term). ``None``.
* ``percent_time.shrink`` is ``None``; the growth/``pause`` percentages are
  percentages of *observed comet lifetime*, not of the microtubule's life. The
  v1 enum name ``pause`` means a slow-or-ambiguous visible comet state here,
  not a proven paused microtubule.
* Comet disappearance gives an **apparent** rate: track endings per minute of
  growth at risk, the left-truncated constant-hazard estimate of
  ``docs/SCIENCE.md`` §2.8 (``dynamics.catastrophe.risk_set``). It does not
  identify the cause of each termination. Catastrophe, pause, focal-plane loss, photobleaching, threshold
  loss, comet crossings and tracking failure can all end a track.
* The result reports two operational estimates under the legacy ``upper`` and
  ``lower`` field names. ``upper`` counts every unexplained disappearance.
  ``lower`` counts only disappearances linked to a later reappearance. Neither
  is a guaranteed bound on catastrophe frequency. Tracks alive at the last
  frame and terminal shortenings without a later comet can lower the observed
  rate; non-catastrophe track losses can raise it.
* **The pair is not ordered by construction.** ``upper`` counts track
  *terminations*; ``lower`` counts *backward gaps*, which are mid-track events in
  tracks that may survive to the last frame and never terminate at all. So
  ``lower`` is not a subset of ``upper`` and can exceed it — heavily gapped
  linking is the usual cause. ``summary.dynamics.catastrophe.bracket_inverted``
  reports whenever the reported ``lower`` rate exceeds ``upper`` in either unit
  (``bracket_inverted_per_min``, ``bracket_inverted_per_um`` give each) and :mod:`mtrack.qc` raises
  ``catastrophe_bracket_inverted``. When that flag is present the two numbers are
  two estimates and not an interval, and the width between them is meaningless.
* ``excluding_border_terminations`` classifies a border exit from the last
  detected point. A comet that drops below threshold before reaching the edge
  will not be classified as a border termination. The separate
  ``border_censoring_informative`` flag explains when excluding edge tracks
  can remove an informative population: only where the field edge coincides
  with a biological boundary, which the image does not establish.
* ``point`` remains ``None`` in comet mode. Use
  ``summary.dynamics.catastrophe.terminations`` to inspect event counts and
  ``validate.score`` fields such as ``bracket_covers_truth`` and
  ``bracket_width_ratio`` to measure performance on matching synthetic data.
  Use ``calibration_ratio`` only when it was produced with matching acquisition
  and tracker settings. See ``docs/SCIENCE.md`` §2.3–2.4.
* A segment with a genuinely negative slope cannot be shrinkage of a comet, so
  in comet mode it is reported as ``pause`` and counted in
  ``summary["dynamics"]["n_backward_segments"]``. A nonzero count almost always
  means mislinking.

The ``segments_from_comets`` info flag must accompany any comet-mode result;
:func:`dynamics_flags` produces it and :mod:`mtrack.qc` attaches it.

4a. Which coordinate the rate is measured on
--------------------------------------------
An EB comet is asymmetric: intensity rises sharply at the growing plus end and
decays behind it, so the *centroid* (``y_px``/``x_px``) sits behind the plus end
by a fraction of the comet length. :mod:`mtrack.detect`'s steerable method
estimates the plus end separately as ``tip_y_px``/``tip_x_px``, and
:func:`mtrack.link.link` carries those onto the point table when asked.

**This module measures the centroid by default**, and ``coordinate_source``
selects otherwise. That default is a compatibility choice, not a claim that the
centroid is the better quantity — every number this package has published was
measured on it, and switching silently would move all of them with no record of
why. What is actually recorded is which convention produced each result:
``segments.attrs["mtrack_dynamics"]["coordinate_source_used"]``.

A **constant** centroid-to-tip offset cancels out of a slope, so on a comet of
fixed length and intensity profile the two conventions give the same rate. They
diverge exactly when the offset changes — a comet lengthening as it accelerates,
or dimming as it bleaches — and comet length changing *is* the biology. So a
fixture built from constant comets cannot tell the two apart, and the difference
it fails to show is not a small one: a track whose centroid is stationary while
its plus end advances one pixel per frame is classified ``pause`` at 0.0 µm/min
on the centroid and ``growth`` at the full rate on the tip.

Whichever is chosen, scoring must use the same convention on both sides:
``validate.score``'s ``pred_position``/``gt_position`` pairing exists for the
same reason, and a tip-measured segment table scored against centroid ground
truth is charged for a definitional offset of about one comet length.

5. Catastrophe and rescue frequency
-----------------------------------
**Definitions are strict by default.** A catastrophe is a transition from growth
to shrinkage and a rescue is a transition from shrinkage to growth, and nothing
else. ``docs/SCIENCE.md`` §1.3 gives both canonical definitions in those terms,
citing Gardner, Zanic & Howard (Curr Opin Cell Biol 2013;25:14-22,
doi:10.1016/j.ceb.2012.09.006) and Gierke/Kumar/Wittmann; strictness is what
makes a number comparable with published ones. ``strict_transitions=False``
counts any entry into or exit from the shrinking state on the raw phase
sequence, with pause as a state of its own, which is what a heavily pausing
system needs. Its catastrophe events come from growth or pause, so their rate
divides by growth plus pause time and is labelled "per minute of growth or
pause"; its rescue events all leave shrinkage, for growth or pause, so their
rate keeps shrink time as the denominator — SCIENCE.md records Rusan et al. 2001 (Mol Biol Cell
12:971-80, doi:10.1091/mbc.12.4.971) measuring 73.5% of time paused in interphase
LLC-PK1 cells, where strict-only counting misses most transitions into
shrinkage. Because neither convention is universal, the **full 3x3 transition
count matrix** is reported for labelled tips, so either can be recovered without
re-running, alongside the pause fraction so a reader can see how much strict
mode excludes. In comet mode ``transition_counts`` is ``None``: comets cannot
show a transition into or out of shrinkage, and their ``pause`` is a visible
motion class, not a phase. ``dynamics.comet_motion_class_transitions`` counts
the changes between forward, slow and backward comet motion instead.

**A pause inside a growth run does not end the growth run.** ``docs/SCIENCE.md``
§1.1 quotes the rule directly: growth phases preceding a catastrophe are allowed
to be interrupted by apparent pauses. This matters more than it looks. Without it,
growth→pause→shrink is not a catastrophe under strict counting, so ``f_cat``
becomes a function of the pause threshold — and since the pause threshold is
partly arbitrary (§3), the catastrophe frequency would inherit that arbitrariness.
So with ``bridge_pauses=True`` (default) a pause segment is relabelled, *for
strict transition counting only*, as whichever of growth or shrink preceded it.
It remains pause exposure and is not added to the canonical growth-only
denominator. ``time_growth_for_fcat_min`` therefore equals ``time_growth_min``
for labelled tips (in comet mode it leaves out growth inside the movie-end gap
window and a region's boundary band, where no ending could be counted);
``time_bridged_pause_min`` is reported separately so the event-count convention
remains auditable. The permissive convention does not bridge: there pause is a
source state whose time is in the catastrophe denominator, and bridging would
turn shrink→pause→shrink into one shrink run, dropping one exit from shrink
and one entry from pause, and would report growth→pause→shrink as an entry
from growth. Under that convention, moving a segment between growth and pause
changes the source labels but neither the entry count nor its growth-plus-pause
exposure; moving one between pause and shrink changes the counts, so they still
depend on where the pause threshold separates the two.

**There is a ceiling on what can be observed.** Acquisition cannot resolve a
transition faster than the frame rate (``docs/SCIENCE.md`` §1.5), but this
segmenter also requires a phase to span ``min_segment_frames - 1`` intervals.
It therefore records the acquisition ceiling separately and reports
``f_cat_max_observable_per_min``. For labelled tips it is
``60 / (frame_interval_s * min_phase_intervals)``: at the default
three-point/two-interval minimum, 15/min at Δt = 2 s and 6/min at Δt = 5 s.
In comet mode the counted event is a track ending, and a track is counted only
if it reaches the track minimum (``min_track_frames`` real detections, or the
linker's ``min_track_length_frames`` when the caller supplies it). The ceiling
there is ``60 / (frame_interval_s * min_track_intervals)``: 10/min at Δt = 2 s
with the segmentation default of four detections, 7.5/min with the five that
:func:`mtrack.cli.track` passes from its linker.
``f_cat_max_observable_basis`` says which minimum applied. If lifetimes are
exponential at rate f, the share shorter than the minimum is
``1 - exp(-f / ceiling)``. ``near_observable_ceiling`` is set above one tenth
of the ceiling (``catastrophe.near_ceiling_fraction``), where that share is
9.5% (``catastrophe.expected_loss_at_near_ceiling_fraction``); the share at the
reported rate is ``catastrophe.expected_loss_at_upper``. In comet mode the
rate leaves each track's minimum duration out of its exposure (left
truncation, ``docs/SCIENCE.md`` §2.8), so the ceiling is a minimum-duration
scale rather than a bound and the share describes which comets are never
counted, not a shortfall of the rate.
The summary also compares raw, above-floor direction reversals with the
reversals retained by segmentation: this denominator-side check remains live
when undersampling collapses the event numerator to zero. Independently
supplied localisation noise participates in that floor. A noise estimate made
from the same trajectory cannot veto repeated phase-scale reversals, because
frequent transitions can inflate the estimator; that conflict is recorded as
an unresolved sampling/noise state rather than assigned a biological cause.
``exceeds_observable_ceiling`` is principally a consistency diagnostic: under
the default strict convention every counted event needs an admissible growth
phase, and under ``strict_transitions=False`` an admissible growth or pause
phase whose time is in the denominator, so the rate is bounded by construction.

Both normalisations are computed and both are reported:

* **per unit time** — ``n_catastrophes / (total time spent growing, in min)``,
  units ``min^-1``. This is the classical definition and it is the one that
  scales with temperature, drug concentration, and tubulin concentration.
* **per unit length** — ``n_catastrophes / (total length grown, in µm)``, units
  ``µm^-1``. This normalises away the growth rate, which matters when comparing
  conditions whose growth rates differ: a perturbation that halves the growth
  rate while leaving catastrophe probability per unit length unchanged halves
  the per-time frequency while leaving the per-length frequency unchanged.

Converting between them requires the growth rate and is only exact for a
single-rate population when ``v_growth`` is a per-segment summary:
``f_cat_time = v_growth * f_cat_length``. The reported median is descriptive
context, not an exact pooled conversion factor. For pooled segments the exact
factor is ``length_grown_um / time_growth_min``; both operands are reported.

Everything is reported with its ``n``, and ``n`` is the number of **segments**,
which is not the number of cells or even the number of tracks. The number of
contributing tracks is carried alongside every statistic so that nobody
pseudoreplicates by accident.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from .types import (
    SEGMENT_COLUMNS,
    AnalysisRegion,
    Calibration,
    Flag,
    _validate_point_table,
    empty_frame,
)

__all__ = [
    "SEGMENT_KINDS",
    "DEFAULT_PARAMS",
    "COORDINATE_SOURCES",
    "TIP_COLUMNS",
    "segment_tracks",
    "compute_summary",
    "msd",
    "per_track_msd_alpha",
    "dynamics_flags",
    "comet_mode_of",
    "dynamics_metadata",
    "attach_dynamics_metadata",
    "segments_to_nested",
    "project_track",
]

#: The only values ``segments.kind`` may take (matches ``types.SegmentKind``).
SEGMENT_KINDS = ("growth", "pause", "shrink")

#: Which coordinate :func:`segment_tracks` fits. See §4a of the module docstring.
COORDINATE_SOURCES = ("centroid", "tip", "auto")

#: The plus-end estimate ``mtrack.detect`` (steerable) emits and
#: ``mtrack.link.link(..., carry_columns=...)`` carries onto the point table.
TIP_COLUMNS = ("tip_y_px", "tip_x_px")

#: Defaults for :func:`segment_tracks`, exposed so that callers can record them
#: verbatim in ``result.params["dynamics"]``.
DEFAULT_PARAMS: dict[str, Any] = {
    "method": "changepoint",
    "comet_mode": False,
    "coordinate_source": "centroid",
    "projection": "pca",
    "orient": "first_phase",
    "growth_direction_yx": None,
    "pause_speed_um_min": 0.5,
    "n_sigma_pause": 2.0,
    "min_displacement_um": 0.5,
    "min_segment_frames": 3,
    "min_track_frames": 4,
    "max_internal_gap_frames": 3,
    "penalty_scale": 2.0,
    "max_segments": None,
    "smooth_window_frames": 5,
    "merge_slope_tol_um_min": None,
    "noise_sigma_um": None,
    "exclude_gap_points": True,
    "refine_breakpoints": True,
}

_EPS = 1e-12
#: Localisation precision can never be better than this, and a zero noise
#: estimate would make the change-point penalty zero. Numerical guard only.
_SIGMA_FLOOR_PX = 0.02
#: ``near_observable_ceiling`` is set when the reported rate exceeds this
#: fraction of the observable ceiling. With exponential lifetimes, a rate at
#: this fraction loses ``1 - exp(-0.1)`` = 9.5% of its episodes as too short.
_NEAR_CEILING_FRACTION = 0.1
#: A ``percent_time`` share this close to 0 or 100 is a rounding residue and
#: is reported as the bound. Summing 10,000 durations in two orders leaves at
#: most about 100 * 1e4 * 2.2e-16 = 2.2e-10 percentage points.
_PERCENT_ROUNDING_POINTS = 1e-9


def _finite_control(
    value: Any,
    label: str,
    *,
    allow_zero: bool,
) -> float:
    """Canonicalise a finite numeric control without accepting bool or text."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0 or (number == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(
            f"{label} must be a finite {qualifier} number; got {value!r}"
        )
    return number


def _integer_control(value: Any, label: str, *, minimum: int) -> int:
    """Canonicalise an integer control without truncating fractional input."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, np.integer)
    ):
        raise ValueError(f"{label} must be an integer >= {minimum}; got {value!r}")
    integer = int(value)
    if integer < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}; got {value!r}")
    return integer


def _boolean_control(value: Any, label: str) -> bool:
    """Reject truthy non-booleans that would change analysis semantics."""
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{label} must be boolean; got {value!r}")
    return bool(value)


# --------------------------------------------------------------------------- #
# 1-D projection
# --------------------------------------------------------------------------- #


def project_track(
    y_px: np.ndarray,
    x_px: np.ndarray,
    method: str = "pca",
    orient: str = "canonical",
) -> tuple[np.ndarray, Optional[np.ndarray]]:
    """Collapse a 2-D trajectory to signed distance along one axis, in pixels.

    Parameters
    ----------
    y_px, x_px
        Positions in pixels, row then column, ordered by frame.
    method
        ``"pca"``
            Principal axis of the positions (total least squares). No
            path-length inflation, and works for a tip that grows and then
            shrinks back along itself. The axis comes from the same noisy
            positions, so a speed magnitude on it keeps a small positive bias
            at low signal.
        ``"net"``
            Project onto the straight line from the first to the last position.
            Equivalent to PCA for a straight track; degrades when the track
            returns to its start, where the net vector is ill-defined.
        ``"path"``
            Cumulative path length, ``sum |step|``. **Positively biased by
            noise and monotonically increasing, so it can neither represent
            shrinkage nor a stationary tip.** Provided so the bias can be
            measured, not recommended.
    orient
        Which way along the axis counts as positive. ``"canonical"`` (default)
        picks a deterministic but physically meaningless sign — the pipeline
        then re-orients after segmentation, see :func:`segment_tracks`.
        ``"net"`` makes the net displacement positive, ``"max_excursion"``
        makes the point furthest from the start positive. Ignored for
        ``method="path"``, which is monotone by construction.

    Returns
    -------
    signal_px
        Signed distance from the first position, in pixels.
    axis_yx
        Unit vector ``(dy, dx)`` of the projection axis, or ``None`` for
        ``method="path"``.
    """
    if method not in ("pca", "net", "path"):
        raise ValueError(f"method must be 'pca', 'net' or 'path', got {method!r}")
    if orient not in ("canonical", "net", "max_excursion"):
        raise ValueError(
            "orient must be 'canonical', 'net' or 'max_excursion', "
            f"got {orient!r}"
        )
    P = np.column_stack([np.asarray(y_px, float), np.asarray(x_px, float)])
    n = P.shape[0]
    if n == 0:
        return np.zeros(0), None
    if method == "path":
        step = np.hypot(np.diff(P[:, 0]), np.diff(P[:, 1]))
        return np.concatenate([[0.0], np.cumsum(step)]), None

    axis: Optional[np.ndarray] = None
    if method == "net" and n >= 2:
        v = P[-1] - P[0]
        nv = float(np.linalg.norm(v))
        if nv > _EPS:
            axis = v / nv
    if axis is None:
        if n < 2:
            axis = np.array([0.0, 1.0])
        else:
            C = P - P.mean(axis=0)
            # SVD is the numerically stable route to the principal axis and
            # avoids forming the covariance matrix.
            _, s, Vt = np.linalg.svd(C, full_matrices=False)
            if s[0] <= _EPS:
                axis = np.array([0.0, 1.0])
            else:
                axis = Vt[0]

    # Deterministic sign, so the same track always projects the same way.
    if abs(axis[0]) > _EPS:
        if axis[0] < 0:
            axis = -axis
    elif axis[1] < 0:
        axis = -axis

    signal = (P - P[0]) @ axis
    if orient == "net" and signal.size and signal[-1] < 0:
        signal, axis = -signal, -axis
    elif orient == "max_excursion" and signal.size:
        k = int(np.argmax(np.abs(signal)))
        if signal[k] < 0:
            signal, axis = -signal, -axis
    return signal, axis


def _orientation_sign(
    frames: np.ndarray,
    sig: np.ndarray,
    bounds: list[int],
    *,
    dt_s: float,
    pause_speed_um_min: float,
    min_displacement_um: float,
    min_segment_frames: int,
    noise_sigma_um: float,
    n_sigma_pause: float,
    real_observations: Optional[np.ndarray] = None,
    policy: str,
) -> float:
    """Decide which direction along the projection axis is "growth".

    ``policy="first_phase"`` (the default) walks the candidate blocks in time
    order and takes the sign of the first one that would classify as a real
    phase — same rate and displacement criteria as
    :func:`_classify`. The block boundaries are unaffected by the choice
    (residual sum of squares is invariant under a sign flip, and so are the
    label-change points of the velocity method), so this can be decided after
    segmentation without redoing it.

    **This rule defines the first resolvable phase to be growth, so it cannot
    detect a track that begins with shrinkage — it inverts one.** A tip picked up
    mid-depolymerisation comes back with every phase relabelled, which turns each
    of its rescues into a catastrophe and each catastrophe into a rescue. No local
    rule can do better: a single track carries no evidence of where its minus end
    is. It is a precondition on the data, recorded in §1a of the module docstring,
    and the cure is to pass ``growth_direction_yx`` — which is why that parameter
    overrides this function entirely rather than merely biasing it. In comet mode
    a comet exists only while the tip grows, but a track whose first resolvable
    block is a mislink moving backward is still reversed; §1a and
    ``docs/SCIENCE.md`` §2.3 give the measured cost.

    ``policy="net"`` and ``policy="max_excursion"`` both take the sign of the
    net displacement first; ``max_excursion`` differs only when the net
    displacement is zero.

    Falls back to net displacement, then to the largest excursion, then to +1.
    """
    if policy == "none":
        return 1.0
    x = frames.astype(float)
    real = (
        np.ones(sig.size, dtype=bool)
        if real_observations is None
        else np.asarray(real_observations, dtype=bool)
    )
    if policy == "first_phase":
        starts = [0] + list(bounds[1:-1])
        ends = list(bounds[1:-1]) + [sig.size - 1]
        for lo, hi in zip(starts, ends):
            if hi <= lo:
                continue
            observed = np.flatnonzero(real[lo : hi + 1]) + lo
            if observed.size < min_segment_frames:
                continue
            ox = x[observed]
            oy = sig[observed]
            slope, _, _, _ = _fit(ox, oy, 0, observed.size - 1)
            speed = slope * (60.0 / dt_s)
            length = slope * (ox[-1] - ox[0])
            sxx = float(((ox - ox.mean()) ** 2).sum())
            se_speed = (
                (noise_sigma_um / math.sqrt(sxx)) * (60.0 / dt_s)
                if sxx > _EPS
                else float("inf")
            )
            kind, _backward, _threshold = _classify(
                speed,
                length,
                pause_speed_um_min,
                min_displacement_um,
                False,
                se_speed,
                n_sigma_pause,
            )
            if kind != "pause":
                return -1.0 if speed < 0 else 1.0
    if sig.size and abs(sig[-1]) > _EPS:
        return -1.0 if sig[-1] < 0 else 1.0
    if sig.size:
        k = int(np.argmax(np.abs(sig)))
        if sig[k] < 0:
            return -1.0
    return 1.0


# --------------------------------------------------------------------------- #
# noise estimation
# --------------------------------------------------------------------------- #


def _mad_sigma(v: np.ndarray) -> float:
    """Robust s.d. of ``v`` via the median absolute deviation."""
    if v.size == 0:
        return 0.0
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med)))
    return 1.4826 * mad


def _count_backward_gaps(
    frames: np.ndarray,
    sig_um: np.ndarray,
    real: np.ndarray,
    min_displacement_um: float,
) -> tuple[int, int]:
    """Count backward and forward gaps in one track's projected signal.

    A **backward gap** is a disappearance followed by a reappearance *behind*
    where the comet vanished, along the growth axis: the displacement across the
    gap is negative by more than ``_EPS`` µm and at least
    ``min_displacement_um`` in magnitude. It is a geometric candidate for a
    catastrophe, conditional on correct identity across the gap, the assigned
    growth polarity and the localisations; a mislink across the gap produces
    the same geometry. ``docs/SCIENCE.md`` §2.3 records that plusTipTracker
    names these bgaps and uses them the same way; Applegate et al. 2011 describe
    inferring shrinkage "by linking collinear, sequential growth tracks", which
    is the same idea.

    A **forward gap** is every other gap, one not classified as backward: the
    comet reappears level with or ahead of where it vanished, or behind it by
    less than ``min_displacement_um`` (at a 0.5 µm floor, a gap of -0.1 µm is
    forward). A forward net displacement does not exclude a catastrophe,
    because shrinkage followed by more regrowth inside the gap can end ahead of
    the start.

    Only real detections are used; interpolated gap-fill points are skipped, so a
    gap is visible as a jump of more than one frame. Returns
    ``(n_backward, n_forward)``.
    """
    f = frames[real]
    s = sig_um[real]
    if f.size < 2:
        return 0, 0
    jump = np.diff(f) > 1
    if not np.any(jump):
        return 0, 0
    delta = np.diff(s)[jump]
    # Strictly negative as well as past the floor: with min_displacement_um=0 a
    # reappearance at the same position is not behind the vanishing point.
    backward = (delta < -_EPS) & (np.abs(delta) >= abs(min_displacement_um))
    n_back = int(np.sum(backward))
    n_fwd = int(delta.size - n_back)
    return n_back, n_fwd


def _pooled_noise_sigma(
    signals: Sequence[tuple[np.ndarray, np.ndarray]],
) -> float:
    """Localisation noise s.d. of the projected signal, pooled over tracks.

    Uses the difference between the two adjacent slopes for each three-point
    window.  This annihilates locally linear motion even when the two frame gaps
    differ.  Dividing by the exact coefficient norm transforms every residual
    back into position units with variance ``sigma^2`` under i.i.d. localisation
    noise.  Taking the MAD rather than the s.d. makes the estimate insensitive
    to the handful of triples that straddle a genuine change point.

    Tracks too short to supply a triple fall back to raw position differences,
    divided only by ``sqrt(2)``.  Motion can inflate that conservative fallback,
    but a long frame gap must never divide a position-noise estimate down and
    then let the result masquerade as localisation precision.

    ``signals`` is a sequence of ``(frames, signal)`` pairs in the same units as
    the returned sigma.
    """
    residuals: list[np.ndarray] = []
    for frames, sig in signals:
        if sig.size < 3:
            continue
        gaps = np.diff(np.asarray(frames, dtype=float))
        valid = (gaps[:-1] > 0) & (gaps[1:] > 0)
        if not np.any(valid):
            continue
        h1 = gaps[:-1][valid]
        h2 = gaps[1:][valid]
        y0 = sig[:-2][valid]
        y1 = sig[1:-1][valid]
        y2 = sig[2:][valid]
        # (y2-y1)/h2 - (y1-y0)/h1.  The three noise coefficients
        # are [1/h1, -(1/h1 + 1/h2), 1/h2].
        delta_slope = (y2 - y1) / h2 - (y1 - y0) / h1
        coefficient_norm = np.sqrt(
            (1.0 / h1) ** 2
            + (1.0 / h1 + 1.0 / h2) ** 2
            + (1.0 / h2) ** 2
        )
        residuals.append(delta_slope / coefficient_norm)
    if residuals:
        allv = np.concatenate(residuals)
        if allv.size >= 3:
            # Zero residual spread is valid evidence of an exact trace. Motion
            # in first differences must not replace it with localisation noise.
            return float(_mad_sigma(allv))

    d1: list[np.ndarray] = []
    for frames, sig in signals:
        if sig.size < 2:
            continue
        d1.append(np.diff(sig))
    if d1:
        allv = np.concatenate(d1)
        if allv.size >= 3:
            s = _mad_sigma(allv) / math.sqrt(2.0)
            if s > 0:
                return float(s)
    return 0.0


# --------------------------------------------------------------------------- #
# segment fitting
# --------------------------------------------------------------------------- #


def _fit(
    x: np.ndarray, y: np.ndarray, lo: int, hi: int
) -> tuple[float, float, float, float]:
    """Least-squares line over the inclusive index range ``[lo, hi]``.

    Returns ``(slope, intercept, r2, rss)`` with the line expressed in the given
    ``x`` (frame) coordinate. ``r2`` is 1.0 for a perfect or degenerate (fewer
    than 3 points, or zero variance in y) fit, which is why segments shorter
    than ``min_segment_frames`` are never reported.
    """
    xs = x[lo : hi + 1]
    ys = y[lo : hi + 1]
    n = xs.size
    if n < 2:
        return 0.0, float(ys[0]) if n else 0.0, 1.0, 0.0
    xm, ym = xs.mean(), ys.mean()
    xc = xs - xm
    yc = ys - ym
    sxx = float(xc @ xc)
    if sxx <= _EPS:
        return 0.0, float(ym), 0.0, float(yc @ yc)
    slope = float((xc @ yc) / sxx)
    resid = yc - slope * xc
    rss = float(resid @ resid)
    tss = float(yc @ yc)
    r2 = 1.0 if tss <= _EPS else 1.0 - rss / tss
    return slope, float(ym - slope * xm), float(np.clip(r2, -np.inf, 1.0)), rss


def _refine_breakpoints(
    x: np.ndarray,
    y: np.ndarray,
    ranges: list[tuple[int, int]],
    min_segment_frames: int,
    real_observations: Optional[np.ndarray] = None,
) -> tuple[list[tuple[int, int]], bool]:
    """Move each internal breakpoint to where the two fitted lines cross.

    The dynamic program can only place a change point *between* two samples, and
    for a noiseless piecewise-linear signal the sample at the apex fits both
    neighbouring lines exactly — so the discrete optimum is genuinely tied and
    the recovered phase durations wobble by one frame. Solving
    ``a1 + b1 x = a2 + b2 x`` for the crossing and snapping to the nearest frame
    removes the tie deterministically, and on noisy data it is a better
    estimator than the discrete argmin because it uses every point of both
    segments rather than the local residual.

    Returns the (possibly updated) ranges and whether anything moved.
    """
    if len(ranges) < 2:
        return ranges, False
    real = (
        np.ones(x.size, dtype=bool)
        if real_observations is None
        else np.asarray(real_observations, dtype=bool)
    )
    real_prefix = np.concatenate(([0], np.cumsum(real, dtype=np.int64)))

    def n_real(lo: int, hi: int) -> int:
        return int(real_prefix[hi + 1] - real_prefix[lo])

    out = list(ranges)
    moved = False
    for i in range(len(out) - 1):
        la, ha = out[i]
        lb, hb = out[i + 1]
        s1, b1, _, _ = _fit(x, y, la, ha)
        s2, b2, _, _ = _fit(x, y, lb, hb)
        if abs(s1 - s2) <= _EPS:
            continue
        xstar = (b2 - b1) / (s1 - s2)
        # Candidate boundary points that leave both sides with enough measured
        # observations.  ``x`` contains frame numbers after gap observations
        # have been removed, so an elapsed span is not a sample count: two
        # observations at frames 0 and 4 span five nominal frame numbers but
        # still determine a line exactly and carry no evidence of linearity.
        cand = [
            k
            for k in range(la + 1, hb)
            if n_real(la, k) >= min_segment_frames
            and n_real(k, hb) >= min_segment_frames
        ]
        if not cand:
            continue
        k = min(cand, key=lambda j: abs(x[j] - xstar))
        if k != ha:
            out[i] = (la, k)
            out[i + 1] = (k, hb)
            moved = True
    return out, moved


# --------------------------------------------------------------------------- #
# change-point segmentation (optimal partitioning, linear cost)
# --------------------------------------------------------------------------- #


def _prefix_sums(x: np.ndarray, y: np.ndarray) -> dict[str, np.ndarray]:
    # The partition depends on elapsed time, not the absolute frame origin.
    # Centring avoids cancellation in sxx - sx*sx/n at large frame offsets.
    if x.size:
        x = x - x[0]
    z = np.zeros(1)
    return {
        "n": np.arange(x.size + 1, dtype=float),
        "x": np.concatenate([z, np.cumsum(x)]),
        "y": np.concatenate([z, np.cumsum(y)]),
        "xx": np.concatenate([z, np.cumsum(x * x)]),
        "xy": np.concatenate([z, np.cumsum(x * y)]),
        "yy": np.concatenate([z, np.cumsum(y * y)]),
    }


def _block_rss(P: dict[str, np.ndarray], i: np.ndarray, j: int) -> np.ndarray:
    """RSS of the least-squares line over half-open blocks ``[i, j)``, vectorised
    over the array ``i``. O(1) per block from prefix sums."""
    n = (j - i).astype(float)
    sx = P["x"][j] - P["x"][i]
    sy = P["y"][j] - P["y"][i]
    sxx = P["xx"][j] - P["xx"][i]
    sxy = P["xy"][j] - P["xy"][i]
    syy = P["yy"][j] - P["yy"][i]
    sxx_c = sxx - sx * sx / n
    sxy_c = sxy - sx * sy / n
    syy_c = syy - sy * sy / n
    with np.errstate(divide="ignore", invalid="ignore"):
        expl = np.where(sxx_c > _EPS, (sxy_c * sxy_c) / np.where(sxx_c > _EPS, sxx_c, 1.0), 0.0)
    return np.maximum(syy_c - expl, 0.0)


def _optimal_partition(
    x: np.ndarray, y: np.ndarray, penalty: float, min_len: int
) -> list[int]:
    """Optimal partitioning into lines which share their transition sample.

    Minimises ``sum_blocks RSS(block) + penalty * (n_blocks - 1)`` subject to
    every inclusive block having at least ``min_len`` points. If ``i`` is a
    change point, the phase ending at ``i`` and the phase starting at ``i`` both
    contain that observation, matching the final segment representation::

        F[j] = min(
            RSS(0, j + 1),
            min_i F[i] + RSS(i, j + 1) + penalty,
        )

    where ``i <= j - min_len + 1`` and both RSS ranges above are half-open only
    at their final Python slice boundary. Returns ``[0, b1, ..., n]`` in the
    format consumed by :func:`_finish_segments`; a cut ``b1`` becomes inclusive
    ranges ``[0, b1]`` and ``[b1, ...]`` there too.

    The lines are fitted independently rather than constrained to cross exactly
    at the shared sample. Each candidate nevertheless has ``min_len`` actual
    observations in its residual cost. Using disjoint half-open blocks here and
    adding the shared point only after optimisation either rejected a valid pair
    of three-point phases (with ``min_len=3``), or, when compensated with
    ``min_len=2``, gave every two-point candidate zero RSS and over-segmented
    noise.
    """
    n = y.size
    if n < 2 * min_len - 1:
        return [0, n]
    P = _prefix_sums(x, y)
    # F[j] is the optimum through endpoint j, inclusive. `back[j] == -1`
    # denotes one phase starting at zero; a nonnegative value is the shared
    # start/end sample of the final phase.
    F = np.full(n, np.inf)
    back = np.full(n, -2, dtype=int)
    for j in range(min_len - 1, n):
        first = float(_block_rss(P, np.array([0]), j + 1)[0])
        F[j] = first
        back[j] = -1

        starts = np.arange(min_len - 1, j - min_len + 2)
        if starts.size:
            ok = np.isfinite(F[starts])
            if np.any(ok):
                valid = starts[ok]
                costs = F[valid] + _block_rss(P, valid, j + 1) + penalty
                k = int(np.argmin(costs))
                # Keep the one-phase solution on an exact tie: adding a change
                # point with no lower cost is not evidence for another phase.
                if float(costs[k]) < F[j] - _EPS:
                    F[j] = float(costs[k])
                    back[j] = int(valid[k])

    if not np.isfinite(F[n - 1]):
        return [0, n]
    cuts: list[int] = []
    j = n - 1
    guard = 0
    while back[j] >= 0 and guard <= n + 1:
        j = int(back[j])
        cuts.append(j)
        guard += 1
    cuts.reverse()
    return [0, *cuts, n]


def _velocity_partition(
    frames: np.ndarray,
    sig: np.ndarray,
    dt_s: float,
    pause_speed_um_min: float,
    window: int,
) -> list[int]:
    """Threshold a smoothed instantaneous velocity and group runs of like sign.

    The signal is smoothed with a centred moving average of ``window`` frames
    (edges handled by shrinking the window), differentiated with
    ``np.gradient`` against the frame index, converted to µm/min, and each point
    labelled growth / pause / shrink. Returns half-open block boundaries at the
    label changes.
    """
    n = sig.size
    if n < 3:
        return [0, n]
    w = max(1, int(window))
    if w % 2 == 0:
        w += 1
    if w > 1:
        k = w // 2
        smooth = np.empty_like(sig)
        for i in range(n):
            a, b = max(0, i - k), min(n, i + k + 1)
            smooth[i] = sig[a:b].mean()
    else:
        smooth = sig.astype(float)
    fx = frames.astype(float)
    if np.all(np.diff(fx) > 0):
        v_per_frame = np.gradient(smooth, fx)
    else:
        v_per_frame = np.gradient(smooth)
    v_um_min = v_per_frame * (60.0 / dt_s)  # sig is already in µm
    lab = np.zeros(n, dtype=int)
    lab[v_um_min >= pause_speed_um_min] = 1
    lab[v_um_min <= -pause_speed_um_min] = -1
    bounds = [0]
    for i in range(1, n):
        if lab[i] != lab[i - 1]:
            bounds.append(i)
    bounds.append(n)
    return bounds


# --------------------------------------------------------------------------- #
# finishing: absorb short segments, classify, merge
# --------------------------------------------------------------------------- #


def _classify(
    speed_um_min: float,
    length_um: float,
    pause_speed_um_min: float,
    min_displacement_um: float,
    comet_mode: bool,
    se_speed_um_min: Optional[float] = None,
    n_sigma_pause: float = 2.0,
) -> tuple[str, bool, float]:
    """Return ``(kind, was_backward, threshold_used_um_min)``.

    Both the rate and the displacement criterion must be met for a segment to
    be growth or shrink. The rate threshold is
    ``max(pause_speed_um_min, n_sigma_pause * se_speed_um_min)`` — a fixed floor
    from the optics, raised to a significance test on the fitted slope whenever
    the segment is too short or too noisy for the floor to be meaningful. See §3
    of the module docstring for why a fixed threshold is not defensible.

    In comet mode a negative-slope segment cannot be shrinkage (a comet marks
    growing ends only), so it is reported as ``pause`` and flagged as backward.
    """
    thr = float(pause_speed_um_min)
    if se_speed_um_min is not None and n_sigma_pause > 0:
        thr = max(thr, float(n_sigma_pause) * float(se_speed_um_min))
    if speed_um_min == 0:
        return "pause", False, thr
    fast = abs(speed_um_min) >= thr
    far = abs(length_um) >= min_displacement_um
    if not (fast and far):
        return "pause", False, thr
    if speed_um_min > 0:
        return "growth", False, thr
    if comet_mode:
        return "pause", True, thr
    return "shrink", False, thr


def _finish_segments(
    frames: np.ndarray,
    sig_um: np.ndarray,
    bounds: list[int],
    *,
    dt_s: float,
    pause_speed_um_min: float,
    min_displacement_um: float,
    min_segment_frames: int,
    merge_slope_tol_um_min: Optional[float],
    comet_mode: bool,
    refine_breakpoints: bool = True,
    noise_sigma_um: float = 0.0,
    n_sigma_pause: float = 2.0,
    real_observations: Optional[np.ndarray] = None,
    changepoint_penalty: Optional[float] = None,
) -> tuple[list[dict[str, Any]], int]:
    """Turn half-open block boundaries into final, classified segments.

    Adjacent segments **share their boundary point**, so the segment durations
    tile the track exactly and sum to the track duration. The transition frame
    therefore belongs to both the phase that ends and the phase that begins,
    which is how phases are read off a kymograph by hand. For labelled tips
    with ``changepoint_penalty`` given, the rate is fitted without the boundary
    samples a segment shares with its neighbours, because the transition
    usually falls between two samples and the shared one then lies on only one
    of the two lines. A segment leaves out all of its shared samples or none:
    none when fewer than ``min_segment_frames`` observations would remain.
    Comet mode and the velocity method fit every sample.

    Order of operations, repeated until nothing changes or the refinement
    budget is spent:
      1. refit every segment,
      2. absorb any segment containing fewer than ``min_segment_frames`` actual
         observations into whichever neighbour has the closer slope,
      3. classify,
      4. merge adjacent segments of the same class (and, if
         ``merge_slope_tol_um_min`` is set, adjacent segments whose slopes agree
         to within that tolerance),
      4b. for labelled tips with ``changepoint_penalty`` (the change-point
         method's noise-scale penalty, before any ``max_segments`` raise),
         replace a pause between growth and shrink by the two neighbouring
         lines when they cross inside it and fit its samples within that
         penalty,
      5. once nothing else changes, refine each surviving breakpoint to the
         crossing of its two fitted lines (see :func:`_refine_breakpoints`).

    Steps 2, 4 and 4b each remove one segment and step 5 runs at most three
    times, so the loop ends well inside its iteration bound. The result need
    not be a fixed point of step 5: refinement can move one breakpoint back and
    forth between two frames, and the three-pass budget is what ends that.
    """
    n = sig_um.size
    # Refinement and slope errors need the same origin-free working time as
    # the partition prefix sums, including on an uneven frame grid.
    x = frames.astype(float) - frames[0]
    real = (
        np.ones(n, dtype=bool)
        if real_observations is None
        else np.asarray(real_observations, dtype=bool)
    )
    # inclusive index ranges sharing endpoints
    cuts = [b for b in bounds[1:-1]]
    ranges: list[tuple[int, int]] = []
    starts = [0] + cuts
    ends = cuts + [n - 1]
    for a, b in zip(starts, ends):
        if b <= a:
            b = min(n - 1, a + 1)
        ranges.append((a, b))
    ranges = [r for r in ranges if r[1] > r[0]] or [(0, n - 1)]

    to_um_min = 60.0 / dt_s
    n_backward = 0
    # The two reversal steps (fitting without a shared boundary sample, and
    # step 4b) apply to labelled tips under the change-point method only.
    # Comet mode and the velocity method are left exactly as they were.
    tip_changepoint = changepoint_penalty is not None and not comet_mode

    def describe(rng: tuple[int, int]) -> dict[str, Any]:
        lo, hi = rng
        # A boundary sample shared with a neighbour lies on both phases only
        # when the transition falls exactly on it; otherwise it belongs to one
        # of them. Fit the slope without it while enough samples remain, and
        # keep the full shared span for duration and length.
        flo, fhi = lo, hi
        if tip_changepoint:
            flo = lo + 1 if lo > 0 else lo
            fhi = hi - 1 if hi < n - 1 else hi
            if fhi < flo or int(real[flo : fhi + 1].sum()) < min_segment_frames:
                flo, fhi = lo, hi
        slope, _, r2, _ = _fit(x, sig_um, flo, fhi)  # µm per frame
        d_frames = float(x[hi] - x[lo])
        # Standard error of the fitted slope: sigma / sqrt(sum (t - t_mean)^2),
        # in µm per frame, then converted to µm/min. Uses the movie-wide pooled
        # noise rather than the per-segment residual, which is unstable for the
        # 3-4 point segments where this matters most.
        xs = x[flo : fhi + 1]
        sxx = float(((xs - xs.mean()) ** 2).sum())
        se_um_min = (
            (noise_sigma_um / math.sqrt(sxx)) * to_um_min if sxx > _EPS else float("inf")
        )
        return {
            "lo": lo,
            "hi": hi,
            "slope_um_frame": slope,
            "speed_um_min": slope * to_um_min,
            "se_speed_um_min": se_um_min,
            "length_um": slope * d_frames,
            "duration_s": d_frames * dt_s,
            # Keep elapsed frame span distinct from evidential sample count.
            # Missing/gap frames were removed upstream and cannot make a
            # two-observation line pass a three-observation minimum.
            "n_observations": int(real[lo : hi + 1].sum()),
            "elapsed_frame_span": int(round(d_frames)) + 1,
            "r2": r2,
        }

    refine_budget = 3 if refine_breakpoints else 0
    for _ in range(6 * len(ranges) + 12):
        segs = [describe(r) for r in ranges]

        # 2. absorb segments supported by too few measured observations
        if len(segs) > 1:
            short = [
                i
                for i, s in enumerate(segs)
                if s["n_observations"] < min_segment_frames
            ]
            if short:
                i = min(short, key=lambda k: segs[k]["n_observations"])
                if i == 0:
                    j = 1
                elif i == len(segs) - 1:
                    j = len(segs) - 2
                else:
                    dl = abs(segs[i]["speed_um_min"] - segs[i - 1]["speed_um_min"])
                    dr = abs(segs[i]["speed_um_min"] - segs[i + 1]["speed_um_min"])
                    j = i - 1 if dl <= dr else i + 1
                a, b = min(i, j), max(i, j)
                ranges = (
                    ranges[:a]
                    + [(ranges[a][0], ranges[b][1])]
                    + ranges[b + 1 :]
                )
                continue

        # 3. classify
        kinds = []
        for s in segs:
            k, back, thr = _classify(
                s["speed_um_min"],
                s["length_um"],
                pause_speed_um_min,
                min_displacement_um,
                comet_mode,
                s.get("se_speed_um_min"),
                n_sigma_pause,
            )
            kinds.append(k)
            s["kind"] = k
            s["backward"] = back
            s["pause_threshold_um_min"] = thr

        # 4. merge
        merged = False
        for i in range(len(segs) - 1):
            same = kinds[i] == kinds[i + 1]
            close = (
                merge_slope_tol_um_min is not None
                and abs(segs[i]["speed_um_min"] - segs[i + 1]["speed_um_min"])
                < merge_slope_tol_um_min
            )
            if same or close:
                ranges = (
                    ranges[:i] + [(ranges[i][0], ranges[i + 1][1])] + ranges[i + 2 :]
                )
                merged = True
                break
        if merged:
            continue

        # 4b. A pause between growth and shrink whose samples are explained by
        # the two neighbouring lines meeting inside it is the transition, not
        # a phase: compare the hinge with the pause line plus one change-point
        # penalty, the noise-scale price of an extra phase. This runs after
        # merging, so each neighbour is a whole phase and not a fragment whose
        # line happens to cross inside a real pause.
        absorbed = False
        if tip_changepoint:
            for i in range(1, len(segs) - 1):
                if kinds[i] != "pause" or {kinds[i - 1], kinds[i + 1]} != {"growth", "shrink"}:
                    continue
                la, ha = ranges[i - 1]
                lo, hi = ranges[i]
                lb, hb = ranges[i + 1]
                # Measured samples only, in the two neighbouring lines and in
                # both residuals: a row the linker filled in is not evidence
                # for or against a pause.
                aa = np.arange(la, ha + 1)[real[la : ha + 1]]
                bb = np.arange(lb, hb + 1)[real[lb : hb + 1]]
                idx = np.arange(lo, hi + 1)[real[lo : hi + 1]]
                if min(aa.size, bb.size, idx.size) < 2:
                    continue
                s1, b1, _, _ = _fit(x[aa], sig_um[aa], 0, aa.size - 1)
                s2, b2, _, _ = _fit(x[bb], sig_um[bb], 0, bb.size - 1)
                if abs(s1 - s2) <= _EPS:
                    continue
                xstar = (b2 - b1) / (s1 - s2)
                if not (x[lo] <= xstar <= x[hi]):
                    continue
                hinge = np.where(x[idx] <= xstar, b1 + s1 * x[idx], b2 + s2 * x[idx])
                rss_hinge = float(((sig_um[idx] - hinge) ** 2).sum())
                rss_pause = _fit(x[idx], sig_um[idx], 0, idx.size - 1)[3]
                if rss_hinge > rss_pause + changepoint_penalty:
                    continue
                # Step 2 has left both neighbours with enough observations, so
                # any split inside the pause keeps that minimum on each side.
                k = min(range(lo, hi + 1), key=lambda j: abs(x[j] - xstar))
                ranges = ranges[: i - 1] + [(la, k), (k, hb)] + ranges[i + 2 :]
                absorbed = True
                break
        if absorbed:
            continue

        # 5. refine breakpoints, then let the loop re-check 2-4b
        if refine_budget > 0:
            refine_budget -= 1
            new_ranges, moved = _refine_breakpoints(
                x,
                sig_um,
                ranges,
                min_segment_frames,
                real_observations=real,
            )
            if moved:
                ranges = new_ranges
                continue

        n_backward = sum(1 for s in segs if s.get("backward"))
        return segs, n_backward

    segs = [describe(r) for r in ranges]
    for s in segs:
        k, back, thr = _classify(
            s["speed_um_min"],
            s["length_um"],
            pause_speed_um_min,
            min_displacement_um,
            comet_mode,
            s.get("se_speed_um_min"),
            n_sigma_pause,
        )
        s["kind"] = k
        s["backward"] = back
        s["pause_threshold_um_min"] = thr
    return segs, sum(1 for s in segs if s.get("backward"))


# --------------------------------------------------------------------------- #
# public: segment_tracks
# --------------------------------------------------------------------------- #


def _resolve_coordinate_source(
    df: pd.DataFrame, coordinate_source: str, comet_mode: bool
) -> tuple[pd.DataFrame, str, str, str, int]:
    """Choose the coordinate columns to fit, and name the convention chosen.

    Returns ``(df, y_col, x_col, source_used, n_points_without_tip)``.
    ``source_used`` is always a resolved ``"centroid"`` or ``"tip"``; ``"auto"``
    is a request and never an answer.

    A point whose tip estimate is not finite carries no plus-end measurement —
    gap-filled points always have one, because :mod:`mtrack.link` refuses to
    fabricate a detection-derived value for an interpolated position — so such
    points are dropped rather than filled in from the centroid. Mixing the two
    would inject the centroid-to-tip offset at exactly the points where it is
    unmeasured, which is a step in the fitted signal and therefore a change in
    the fitted rate.
    """
    if coordinate_source == "centroid":
        return df, "y_px", "x_px", "centroid", 0
    if coordinate_source == "auto" and not comet_mode:
        # The centroid-to-tip offset is a property of the EB comet's asymmetric
        # intensity profile. Outside comet mode there is no comet to be behind.
        return df, "y_px", "x_px", "centroid", 0

    y_col, x_col = TIP_COLUMNS
    if not set(TIP_COLUMNS) <= set(df.columns):
        if coordinate_source == "auto":
            return df, "y_px", "x_px", "centroid", 0
        raise ValueError(
            f"coordinate_source='tip' needs {list(TIP_COLUMNS)} on the point "
            f"table; got {sorted(df.columns)}. mtrack.detect emits them for "
            "method='steerable', and mtrack.link.link carries them onto points "
            "only when asked: link(..., carry_columns=['tip_y_px', "
            "'tip_x_px']). Falling back to the centroid here would report a "
            "different measured quantity under the name that was requested."
        )

    finite = np.isfinite(df[y_col].to_numpy(dtype=float)) & np.isfinite(
        df[x_col].to_numpy(dtype=float)
    )
    n_points_without_tip = int((~finite).sum())
    if not bool(finite.any()):
        if coordinate_source == "auto":
            return df, "y_px", "x_px", "centroid", 0
        raise ValueError(
            f"coordinate_source='tip' found {list(TIP_COLUMNS)} on the point "
            f"table but not one finite value in {n_points_without_tip} points. "
            "The columns exist without a plus-end estimate behind them, which "
            "is what a non-steerable detector or a carry of gap-filled points "
            "alone looks like."
        )
    return df[finite], y_col, x_col, "tip", n_points_without_tip


def segment_tracks(
    points: pd.DataFrame,
    calib: Calibration,
    *,
    method: str = "changepoint",
    comet_mode: bool = False,
    coordinate_source: str = "centroid",
    projection: str = "pca",
    orient: str = "first_phase",
    growth_direction_yx: Optional[tuple[float, float]] = None,
    pause_speed_um_min: float = 0.5,
    n_sigma_pause: float = 2.0,
    min_displacement_um: float = 0.5,
    min_segment_frames: int = 3,
    min_track_frames: int = 4,
    max_internal_gap_frames: int = 3,
    penalty_scale: float = 2.0,
    max_segments: Optional[int] = None,
    smooth_window_frames: int = 5,
    merge_slope_tol_um_min: Optional[float] = None,
    noise_sigma_um: Optional[float] = None,
    exclude_gap_points: bool = True,
    refine_breakpoints: bool = True,
) -> pd.DataFrame:
    """Partition every track into growth / pause / shrink phases.

    Parameters
    ----------
    points
        Long-format point table with at least ``track_id``, ``frame``, ``y_px``,
        ``x_px`` (``types.POINT_COLUMNS``). ``gap`` is honoured when
        ``exclude_gap_points`` is set.
    calib
        Pixel size and frame interval. Every reported rate is in µm/min and
        every length in µm; nothing leaves this function in pixels.
    method
        ``"changepoint"`` (dynamic-programming piecewise-linear fit, default) or
        ``"velocity"`` (thresholded smoothed derivative). See the module
        docstring.
    comet_mode
        Set for EB-comet data. No ``shrink`` segment is ever emitted. See §4 of
        the module docstring — this materially changes what may be claimed.
    coordinate_source
        Which coordinate the rate is fitted on. See §4a of the module docstring.

        * ``"centroid"`` (default) fits ``y_px``/``x_px``, the detected
          intensity centroid. This is what every number this package has
          published was measured on, so it stays the default: changing the
          measured quantity is a decision to take deliberately, not a side
          effect of an upgrade.
        * ``"tip"`` fits ``tip_y_px``/``tip_x_px``, the plus-end estimate from
          ``mtrack.detect(method="steerable")`` carried through
          ``mtrack.link.link(..., carry_columns=["tip_y_px", "tip_x_px"])``.
          Raises if those columns are absent or hold no finite value — an
          explicit request must not silently degrade to the other convention.
          Points with a non-finite tip (gap-filled points always have one, by
          design) carry no plus-end measurement and are dropped;
          ``n_points_without_tip`` in the metadata counts them.
        * ``"auto"`` uses the tip in comet mode when the detector actually
          produced usable tip columns, and the centroid otherwise. It never
          raises for a missing tip.

        Whichever is used ends up in
        ``attrs["mtrack_dynamics"]["coordinate_source_used"]`` as a plain
        ``"centroid"``/``"tip"``, so a reader never has to re-derive it — and
        ``validate.score`` must be given a matching ``pred_position`` or it
        charges the result for a definitional offset of one comet length.
    projection
        ``"pca"`` (default), ``"net"``, or ``"path"``. See :func:`project_track`.
    orient
        Which direction along the projection axis is growth. ``"first_phase"``
        (default) takes the direction of the track's first resolvable phase;
        ``"net"`` uses the net displacement; ``"max_excursion"`` uses the point
        furthest from the start; ``"none"`` keeps an arbitrary deterministic
        sign. See §1a of the module docstring — the wrong choice here silently
        swaps growth and shrink.
    growth_direction_yx
        Explicit outward direction ``(dy, dx)``, e.g. from a seed or centrosome
        toward the tip. When given it overrides ``orient`` and removes the
        ambiguity entirely. Need not be normalised, but must be finite with a
        nonzero norm — a degenerate direction raises rather than falling back to
        the canonical sign. A direction exactly perpendicular to some track's own
        axis carries no information about *that* track, which keeps the canonical
        sign; one outward direction per field cannot orient a radial array.
    pause_speed_um_min
        **Floor** on the rate below which a segment is a pause, µm/min. Default
        0.5 (~2x the optical resolution limit per 2 s frame). The effective
        threshold is the larger of this and ``n_sigma_pause * SE_slope``.
    n_sigma_pause
        Significance level for the pause test, in standard errors of the fitted
        slope. Default 2.0: a phase counts as growth or shrink only if its rate
        differs from zero by 2 SE. Set to 0 for a fixed threshold at
        ``pause_speed_um_min``. See §3 of the module docstring — a fixed
        threshold is not comparable across frame intervals.
    min_displacement_um
        Minimum net displacement for a segment to be growth or shrink, µm.
        Default 0.5, which is ~2x the Rayleigh resolution limit (222 nm at
        510 nm emission and NA 1.4) and ~5 px at 0.107 µm/px. A tool convention
        with an optical justification, not a criterion from any single paper. Set
        to 0 to disable.
    min_segment_frames
        Minimum number of actual observations supporting a segment; segments
        with fewer are absorbed into a neighbour. The historical parameter
        name is retained for compatibility. Default 3 — two points always give
        r2 = 1, so a slope from fewer than 3 measured positions carries no
        evidence of linearity. Elapsed frame span is not a substitute when
        observations are missing.
    min_track_frames
        Tracks with fewer real observations than this produce no segments at
        all. A track also needs at least ``min_segment_frames`` real
        observations, because its sole phase must meet that minimum too; such
        tracks are counted in ``n_tracks_excluded_below_min_segment_frames``.
    max_internal_gap_frames
        Maximum number of missing acquisition frames between adjacent measured
        observations in a track used for dynamics. Default 3. A track with a
        larger internal hole is withheld from dynamics rather than fitting a
        phase across an unobserved interval. This is independent of
        ``min_segment_frames``: sample count establishes evidential support,
        while this bound limits how much missing time those samples may straddle.
    penalty_scale
        Multiplier on the change-point penalty ``penalty_scale * sigma^2 *
        log(n)``. Larger means fewer change points. The default 2.0 is the
        Bayesian information criterion for the two free parameters (slope and
        intercept) that each additional segment introduces, so it is not a tuned
        constant. Measured over 60 replicates per condition, varying it from
        0.25 to 10 moves the correct-phase-call rate by at most 7 percentage
        points and never changes a recovered rate by more than 0.02 µm/min,
        because breakpoint refinement and same-class merging absorb both
        over- and under-segmentation. Only used by ``method="changepoint"``.
    max_segments
        Hard cap on segments per track; enforced by raising the penalty until
        the cap is met.
    smooth_window_frames
        Moving-average window for ``method="velocity"``.
    merge_slope_tol_um_min
        If set, adjacent segments whose fitted rates differ by less than this
        are merged even when they classify differently. Default ``None`` (off).
    noise_sigma_um
        Override the pooled localisation-noise estimate used for the penalty.
    exclude_gap_points
        Drop gap-filled (interpolated) points before segmenting (default true).
        They lie exactly on the interpolating line and so inflate r2. Even when
        explicitly disabled, ``min_track_frames`` counts real detections only:
        interpolation cannot make an otherwise ineligible track publishable.
    refine_breakpoints
        Snap each transition to where the two fitted lines cross, instead of
        leaving it at the dynamic program's discrete optimum. On by default;
        without it the recovered phase durations wobble by one frame because the
        sample at a transition fits both neighbouring lines equally well.

    Returns
    -------
    pandas.DataFrame
        The core ``types.SEGMENT_COLUMNS`` plus the boolean ``backward``
        diagnostic. ``speed_um_min`` and ``length_um`` are signed (negative =
        shrinkage). Adjacent segments of a track share their boundary frame, so
        ``duration_s`` sums to the track duration. ``.attrs["mtrack_dynamics"]``
        carries the parameters actually used, the pooled noise estimate,
        ``comet_mode``, and the backward-segment count.

        pandas ``attrs`` are **ephemeral**: any tabular reconstruction of this
        frame keeps every value and drops the block. ``comet_mode`` is the one
        thing in it that the values cannot re-derive, so
        :func:`compute_summary` raises rather than assume it. Use
        :func:`dynamics_metadata` and :func:`attach_dynamics_metadata` to move
        the block across a boundary deliberately.
    """
    if method not in ("changepoint", "velocity"):
        raise ValueError(f"method must be 'changepoint' or 'velocity', got {method!r}")
    if projection not in ("pca", "net", "path"):
        raise ValueError(f"projection must be 'pca', 'net' or 'path', got {projection!r}")
    if coordinate_source not in COORDINATE_SOURCES:
        raise ValueError(
            f"coordinate_source must be one of {COORDINATE_SOURCES}, got "
            f"{coordinate_source!r}"
        )
    if orient not in ("first_phase", "net", "max_excursion", "none"):
        raise ValueError(
            "orient must be 'first_phase', 'net', 'max_excursion' or 'none', "
            f"got {orient!r}"
        )
    comet_mode = _boolean_control(comet_mode, "comet_mode")
    exclude_gap_points = _boolean_control(exclude_gap_points, "exclude_gap_points")
    refine_breakpoints = _boolean_control(refine_breakpoints, "refine_breakpoints")
    pause_speed_um_min = _finite_control(
        pause_speed_um_min, "pause_speed_um_min", allow_zero=True
    )
    n_sigma_pause = _finite_control(
        n_sigma_pause, "n_sigma_pause", allow_zero=True
    )
    min_displacement_um = _finite_control(
        min_displacement_um, "min_displacement_um", allow_zero=True
    )
    min_segment_frames = _integer_control(
        min_segment_frames, "min_segment_frames", minimum=2
    )
    min_track_frames = _integer_control(
        min_track_frames, "min_track_frames", minimum=2
    )
    max_internal_gap_frames = _integer_control(
        max_internal_gap_frames, "max_internal_gap_frames", minimum=0
    )
    penalty_scale = _finite_control(
        penalty_scale, "penalty_scale", allow_zero=False
    )
    if max_segments is not None:
        max_segments = _integer_control(max_segments, "max_segments", minimum=1)
    smooth_window_frames = _integer_control(
        smooth_window_frames, "smooth_window_frames", minimum=1
    )
    if merge_slope_tol_um_min is not None:
        merge_slope_tol_um_min = _finite_control(
            merge_slope_tol_um_min,
            "merge_slope_tol_um_min",
            allow_zero=True,
        )
    if noise_sigma_um is not None:
        noise_sigma_um = _finite_control(
            noise_sigma_um, "noise_sigma_um", allow_zero=False
        )
    if growth_direction_yx is not None:
        try:
            direction = np.asarray(growth_direction_yx, dtype=float).reshape(-1)
        except (TypeError, ValueError):
            direction = np.zeros(0)
        if (
            direction.size != 2
            or not np.all(np.isfinite(direction))
            or math.hypot(*direction) <= _EPS
        ):
            raise ValueError(
                "growth_direction_yx must be a finite (dy, dx) with a nonzero "
                f"norm; got {growth_direction_yx!r}. A zero or non-finite "
                "direction cannot orient the projection axis, so the arbitrary "
                "canonical sign would stay in place and growth and shrink would "
                "be labelled by track geometry while params claimed a direction "
                "was supplied."
            )
    if calib.source == "assumed":
        raise ValueError(
            "segment_tracks requires calibrated pixel size and frame interval; "
            "calibration source is assumed. Supply both calibration axes before "
            "classifying growth/pause dynamics."
        )

    used = {
        "method": method,
        "comet_mode": comet_mode,
        "coordinate_source": coordinate_source,
        # Overwritten below once the point table is in hand. Present here so the
        # early-return branches record a resolved convention too: "auto" is a
        # request, not an answer, and a reader must never have to guess which
        # coordinate a number was measured on.
        "coordinate_source_used": "centroid",
        "n_points_without_tip": 0,
        "projection": projection,
        "orient": orient,
        "growth_direction_yx": (
            None if growth_direction_yx is None else list(growth_direction_yx)
        ),
        "pause_speed_um_min": pause_speed_um_min,
        "n_sigma_pause": n_sigma_pause,
        "min_displacement_um": min_displacement_um,
        "min_segment_frames": min_segment_frames,
        # Final segments share their boundary sample, so an admissible
        # ``min_segment_frames``-point phase spans one fewer frame interval.
        # Record that operational resolution explicitly: it is the quantity
        # that limits transition-frequency observability downstream.
        "min_phase_intervals": max(1, min_segment_frames - 1),
        "min_track_frames": min_track_frames,
        "max_internal_gap_frames": max_internal_gap_frames,
        "penalty_scale": penalty_scale,
        "max_segments": max_segments,
        "smooth_window_frames": smooth_window_frames,
        "merge_slope_tol_um_min": merge_slope_tol_um_min,
        "exclude_gap_points": exclude_gap_points,
        "refine_breakpoints": refine_breakpoints,
        # Filled once the pooled estimate is available.  A supplied localisation
        # precision is independent of this trajectory; the default estimate is
        # computed from the trajectory itself and cannot independently veto a
        # reversal diagnostic made from those same points.
        "noise_sigma_source": None,
    }

    if points is None or len(points) == 0:
        # Nothing was fitted, so resolve the request as far as it can go without
        # a table to look at. "auto" resolves to centroid: no rate was measured
        # on a tip here, and the recorded convention has to stay true of the
        # numbers actually present, which is none of them.
        used["coordinate_source_used"] = (
            "tip" if coordinate_source == "tip" else "centroid"
        )
        out = empty_frame(SEGMENT_COLUMNS)
        out.attrs["mtrack_dynamics"] = {
            **used,
            "noise_sigma_um": None,
            "n_backward_segments": 0,
            "n_tracks_segmented": 0,
        }
        return out

    _validate_point_table(points)
    df = points
    n_points_without_tip_all = 0
    if (
        set(TIP_COLUMNS) <= set(df.columns)
        and (coordinate_source == "tip" or (coordinate_source == "auto" and comet_mode))
    ):
        tip_finite = np.isfinite(df[TIP_COLUMNS[0]].to_numpy(dtype=float)) & np.isfinite(
            df[TIP_COLUMNS[1]].to_numpy(dtype=float)
        )
        n_points_without_tip_all = int((~tip_finite).sum())
    if exclude_gap_points and "gap" in df.columns:
        df = df[~df["gap"].astype(bool)]
    df, y_col, x_col, source_used, n_points_without_tip = _resolve_coordinate_source(
        df, coordinate_source, comet_mode
    )
    if source_used == "tip":
        n_points_without_tip = n_points_without_tip_all
    used["coordinate_source_used"] = source_used
    used["n_points_without_tip"] = n_points_without_tip
    df = df.sort_values(["track_id", "frame"], kind="stable")

    px_um = float(calib.pixel_size_um)
    dt_s = float(calib.frame_interval_s)
    if dt_s <= 0:
        raise ValueError("Calibration.frame_interval_s must be > 0")

    # ---- pass 1: project every track, so noise can be pooled over the movie.
    # The sign is canonical here; the physical orientation is decided in pass 2,
    # after segmentation, because the block boundaries do not depend on it.
    prepared: list[tuple[int, np.ndarray, np.ndarray, np.ndarray]] = []
    n_tracks_excluded_internal_gap = 0
    n_tracks_excluded_below_min_segment = 0
    for tid, g in df.groupby("track_id", sort=True):
        frames = g["frame"].to_numpy(dtype=float)
        sig_px, axis = project_track(
            g[y_col].to_numpy(dtype=float),
            g[x_col].to_numpy(dtype=float),
            projection,
            orient="canonical",
        )
        if growth_direction_yx is not None and axis is not None:
            d = np.asarray(growth_direction_yx, dtype=float)
            if float(axis @ d) < 0:
                sig_px = -sig_px
        real = (
            ~g["gap"].to_numpy(dtype=bool)
            if "gap" in g.columns
            else np.ones(frames.size, dtype=bool)
        )
        if int(real.sum()) < max(2, min_track_frames):
            continue
        # A track's smallest possible phase is the whole track. With fewer real
        # observations than min_segment_frames, even that phase lacks the
        # support the minimum requires, and absorption cannot help because
        # there is no neighbour. Withhold the track and count it.
        if int(real.sum()) < min_segment_frames:
            n_tracks_excluded_below_min_segment += 1
            continue
        measured_frames = frames[real]
        if (
            measured_frames.size > 1
            and int(np.max(np.diff(measured_frames) - 1))
            > max_internal_gap_frames
        ):
            n_tracks_excluded_internal_gap += 1
            continue
        prepared.append((int(tid), frames, sig_px * px_um, real))

    if not prepared:
        out = empty_frame(SEGMENT_COLUMNS)
        out.attrs["mtrack_dynamics"] = {
            **used,
            "noise_sigma_um": None,
            "n_backward_segments": 0,
            "n_tracks_segmented": 0,
            "n_tracks_excluded_internal_gap": n_tracks_excluded_internal_gap,
            "n_tracks_excluded_below_min_segment_frames": (
                n_tracks_excluded_below_min_segment
            ),
        }
        return out

    if noise_sigma_um is not None:
        sigma_um = float(noise_sigma_um)
        used["noise_sigma_source"] = "supplied"
    else:
        sigma_um = _pooled_noise_sigma([(f, s) for _, f, s, _ in prepared])
        used["noise_sigma_source"] = "estimated_from_trajectory"
    sigma_um = max(sigma_um, _SIGMA_FLOOR_PX * px_um)
    used["noise_sigma_um"] = sigma_um

    # ---- pass 2: segment
    rows: list[dict[str, Any]] = []
    n_backward_total = 0
    thresholds_used: list[float] = []
    n_bgap_total = 0
    n_fgap_total = 0
    for tid, frames, sig_um, real in prepared:
        n = sig_um.size
        if method == "changepoint":
            penalty = penalty_scale * sigma_um * sigma_um * math.log(max(n, 2))
            # The reversal test in the finishing stage keeps this noise-scale
            # penalty. A cap on segments raises the partition's penalty only:
            # with the raised one the test would also delete real pauses.
            reversal_penalty: Optional[float] = penalty
            bounds = _optimal_partition(
                frames, sig_um, penalty, max(2, min_segment_frames)
            )
            if max_segments is not None and max_segments >= 1:
                tries = 0
                while len(bounds) - 1 > max_segments and tries < 40:
                    penalty *= 2.0
                    bounds = _optimal_partition(
                        frames, sig_um, penalty, max(2, min_segment_frames)
                    )
                    tries += 1
        else:
            reversal_penalty = None
            bounds = _velocity_partition(
                frames, sig_um, dt_s, pause_speed_um_min, smooth_window_frames
            )

        # Orient now that the blocks are known. "path" is monotone by
        # construction and an explicit growth direction was applied in pass 1.
        if projection != "path" and growth_direction_yx is None:
            sign = _orientation_sign(
                frames,
                sig_um,
                bounds,
                dt_s=dt_s,
                pause_speed_um_min=pause_speed_um_min,
                min_displacement_um=min_displacement_um,
                min_segment_frames=min_segment_frames,
                noise_sigma_um=sigma_um,
                n_sigma_pause=n_sigma_pause,
                real_observations=real,
                policy=orient,
            )
            if sign < 0:
                sig_um = -sig_um

        nb, nf = _count_backward_gaps(frames, sig_um, real, min_displacement_um)
        n_bgap_total += nb
        n_fgap_total += nf

        segs, n_back = _finish_segments(
            frames,
            sig_um,
            bounds,
            dt_s=dt_s,
            pause_speed_um_min=pause_speed_um_min,
            min_displacement_um=min_displacement_um,
            min_segment_frames=min_segment_frames,
            merge_slope_tol_um_min=merge_slope_tol_um_min,
            comet_mode=comet_mode,
            refine_breakpoints=refine_breakpoints,
            noise_sigma_um=sigma_um,
            n_sigma_pause=n_sigma_pause,
            real_observations=real,
            changepoint_penalty=reversal_penalty,
        )
        n_backward_total += n_back
        for s in segs:
            t = s.get("pause_threshold_um_min")
            if t is not None and math.isfinite(t):
                thresholds_used.append(float(t))
        for k, s in enumerate(segs):
            rows.append(
                {
                    "track_id": tid,
                    "segment_index": k,
                    "kind": s["kind"],
                    "start_frame": int(frames[s["lo"]]),
                    "end_frame": int(frames[s["hi"]]),
                    "duration_s": float(s["duration_s"]),
                    "length_um": float(s["length_um"]),
                    "speed_um_min": float(s["speed_um_min"]),
                    "r2": float(s["r2"]),
                    "backward": bool(s.get("backward", False)),
                }
            )

    if not rows:
        out = empty_frame(SEGMENT_COLUMNS)
    else:
        out = pd.DataFrame(rows)[list(SEGMENT_COLUMNS) + ["backward"]]
        out = out.astype(
            {
                "track_id": "int64",
                "segment_index": "int64",
                "start_frame": "int64",
                "end_frame": "int64",
            }
        )
    # What the adaptive pause threshold actually came out as, and how often the
    # significance test rather than the fixed floor decided the classification.
    if thresholds_used:
        arr = np.array(thresholds_used, dtype=float)
        med = float(np.median(arr))
        frac = float(np.mean(arr > float(pause_speed_um_min) + 1e-12))
    else:
        med, frac = None, None
    out.attrs["mtrack_dynamics"] = {
        **used,
        "n_backward_segments": int(n_backward_total),
        "n_tracks_segmented": int(len(prepared)),
        "n_tracks_excluded_internal_gap": int(n_tracks_excluded_internal_gap),
        "n_tracks_excluded_below_min_segment_frames": int(
            n_tracks_excluded_below_min_segment
        ),
        # Gap direction: a backward gap reappears behind where the comet
        # vanished, a geometric catastrophe candidate that assumes the link
        # across the gap is the same microtubule. A forward gap is any gap not
        # classified as backward: level with or ahead of it, or behind it by
        # less than the displacement floor. That does not exclude shrinkage
        # and regrowth.
        "n_backward_gaps": int(n_bgap_total),
        "n_forward_gaps": int(n_fgap_total),
        "pause_threshold_median_um_min": med,
        "pause_threshold_from_significance_fraction": frac,
        # The frame-to-frame detection floor, for reference. This module does not
        # difference frames (it fits the phase), so it is NOT the threshold used --
        # but it is the number a fixed threshold would have to beat.
        "frame_to_frame_floor_um_min": px_um * 60.0 / dt_s,
    }
    return out


# --------------------------------------------------------------------------- #
# public: summary
# --------------------------------------------------------------------------- #


def _stat_block(values: np.ndarray, n_tracks: int) -> Optional[dict[str, Any]]:
    """The contract's rate block, or ``None`` when there is nothing to report.

    ``median`` first because it is the headline: a handful of mislinked tracks
    can contribute large spurious velocities, and the mean has no defence
    against them. The size of that effect depends on the linking; the module
    docstring gives the one early measurement and why it is not a current
    figure.

    Spread is reported as ``iqr`` (the 25th and 75th percentiles) and ``mad``
    (median absolute deviation, scaled by 1.4826 so it estimates the same
    quantity as a standard deviation for Gaussian data). ``mean`` and ``sd`` are
    included because the contract asks for them; ``median ± sd`` is
    statistically incoherent and must not be quoted.

    ``n`` is the number of segments; ``n_tracks_contributing`` is the number of
    tracks behind them. Both are descriptive counts. Neither is the number of
    independent experiments or cells that a statistical test needs, and no
    function of track IDs can recover that number.
    """
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return None
    med = float(np.median(v))
    return {
        "median": med,
        "iqr": [float(np.percentile(v, 25)), float(np.percentile(v, 75))],
        "mad": float(1.4826 * np.median(np.abs(v - med))),
        "mean": float(v.mean()),
        "sd": float(v.std(ddof=1)) if v.size > 1 else None,
        "n": int(v.size),
        "n_tracks_contributing": int(n_tracks),
    }


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> Optional[float]:
    """Median of ``values`` with each value weighted by ``weights``.

    The smallest value at which the cumulative weight reaches half the total;
    when it lands exactly on half, the mean of that value and the next. With
    durations as weights this is the speed above which half of all growth
    time is spent.
    """
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    ok = np.isfinite(v) & np.isfinite(w) & (w > 0)
    v, w = v[ok], w[ok]
    if v.size == 0:
        return None
    order = np.argsort(v, kind="stable")
    v, w = v[order], w[order]
    cum = np.cumsum(w)
    half = 0.5 * float(cum[-1])
    k = int(np.searchsorted(cum, half, side="left"))
    k = min(k, v.size - 1)
    if math.isclose(float(cum[k]), half, rel_tol=1e-12, abs_tol=0.0) and k + 1 < v.size:
        return float(0.5 * (v[k] + v[k + 1]))
    return float(v[k])


def _real_frames_by_track(points: Optional[pd.DataFrame]) -> dict[int, np.ndarray]:
    """Sorted frames of the real (not gap-filled) detections of every track."""
    out: dict[int, np.ndarray] = {}
    if points is None or len(points) == 0 or "track_id" not in points.columns:
        return out
    p = points
    if "gap" in p.columns:
        p = p[~p["gap"].fillna(False).astype(bool)]
    for tid, g in p.groupby("track_id", sort=True):
        out[int(tid)] = np.sort(g["frame"].to_numpy(dtype=np.int64))
    return out


def segment_observations(
    segments: pd.DataFrame, points: Optional[pd.DataFrame]
) -> np.ndarray:
    """Real detections inside each segment's frame range, in row order.

    A segment spans ``start_frame..end_frame`` inclusive of its track. Without
    a point table the count falls back to the frame span, which equals it for
    a track with no gaps.
    """
    if segments is None or len(segments) == 0:
        return np.zeros(0, dtype=np.int64)
    starts = segments["start_frame"].to_numpy(dtype=np.int64)
    ends = segments["end_frame"].to_numpy(dtype=np.int64)
    tids = segments["track_id"].to_numpy(dtype=np.int64)
    frames = _real_frames_by_track(points)
    if not frames:
        return ends - starts + 1
    out = np.empty(len(segments), dtype=np.int64)
    for i, (tid, a, b) in enumerate(zip(tids, starts, ends)):
        f = frames.get(int(tid))
        if f is None:
            out[i] = int(b - a + 1)
            continue
        out[i] = int(np.searchsorted(f, b, side="right") - np.searchsorted(f, a, side="left"))
    return out


#: How a growth segment's speed enters the growth rate: the speed of
#: its straight-line fit along the track's axis. A per-segment median
#: frame-to-frame speed follows a curved path better (within 1% on curved true
#: tracks, where the fit reads 3-6% short) but localisation noise adds length
#: to every short step: on mtrack's own tracks at 0.6 px per frame it read
#: 24-29% high against the fit's 1-4% (``scripts/growth_estimator_study.py``).
GROWTH_SPEED_BASIS = "linear_fit_along_axis"


def growth_segment_speeds(
    growth: pd.DataFrame,
    points: Optional[pd.DataFrame],
    calib: Calibration,
    *,
    comet_mode: bool,
) -> np.ndarray:
    """The speed each growth segment contributes to the growth rate, µm/min.

    The segment's fitted ``speed_um_min``, in both marker modes. The summary,
    ``mtrack.biology`` and ``mtrack.validate`` read the growth rate's values
    through this one function, so a change of estimator reaches all three.
    ``points``, ``calib`` and ``comet_mode`` are accepted so the signature can
    carry a point-based estimator without changing its callers.
    """
    del points, calib, comet_mode
    if len(growth) and "speed_um_min" in growth.columns:
        return growth["speed_um_min"].to_numpy(dtype=float)
    return np.full(len(growth), np.nan)


#: The segment column that says whether a segment enters the movie's growth
#: rate. :func:`compute_summary` writes it beside the rate it states,
#: so the table, viewer, pages and connector read one population instead of
#: re-deriving it. Segments that do not count stay in the result with False.
COUNTS_FOR_GROWTH_RATE = "counts_for_growth_rate"


def growth_rate_segment_mask(
    segments: pd.DataFrame,
    points: Optional[pd.DataFrame],
    min_observations: Optional[int],
) -> np.ndarray:
    """True for each row that is a growth segment the growth rate counts.

    The rule :func:`compute_summary` applies: a growth segment with at least
    ``min_observations`` real detections. Row order follows ``segments``.
    """
    if segments is None or len(segments) == 0:
        return np.zeros(0, dtype=bool)
    is_growth = segments["kind"].astype(str).to_numpy() == "growth"
    out = np.zeros(len(segments), dtype=bool)
    if is_growth.any() and min_observations is not None:
        out[is_growth] = (
            segment_observations(segments[is_growth], points) >= int(min_observations)
        )
    return out


def mark_growth_rate_segments(
    segments: pd.DataFrame,
    points: Optional[pd.DataFrame],
    summary: Mapping[str, Any],
) -> bool:
    """Add :data:`COUNTS_FOR_GROWTH_RATE` to a result saved before it existed.

    The minimum comes from the stored ``summary.dynamics.growth_rate``, so the
    population is the one that summary's rate was computed from. Returns False
    and leaves ``segments`` unchanged when the summary records no minimum.
    """
    if segments is None or COUNTS_FOR_GROWTH_RATE in segments.columns:
        return segments is not None
    dyn = summary.get("dynamics") if isinstance(summary, Mapping) else None
    block = dyn.get("growth_rate") if isinstance(dyn, Mapping) else None
    n_min = block.get("min_observations") if isinstance(block, Mapping) else None
    if isinstance(n_min, bool) or not isinstance(n_min, (int, np.integer)):
        return False
    segments[COUNTS_FOR_GROWTH_RATE] = growth_rate_segment_mask(
        segments, points, int(n_min)
    )
    return True


#: What the comet-mode ending rate is, and how it relates to catastrophe
#: frequency. A surface that prints the rate names its unit with
#: :func:`ending_rate_unit`, which spells out the track minimum in force.
ENDING_RATE_NAME = (
    "comets that stop being tracked, per minute of growth after a comet's "
    "track-minimum detection"
)
ENDING_RATE_RELATION = (
    "It counts every way a comet track ends (catastrophe, pause, fading, "
    "leaving the focal plane, a tracking break), so it is not a catastrophe "
    "frequency: on simulations it reads 12-19% above the true growth-ending "
    "rate from tracker-made endings. When growth lifetimes are not "
    "exponential it reads 20-82% high if the ending rate rises with comet age "
    "and 22-34% low if it falls (2-10 s frames)."
)

#: Ordinals the rate's unit spells out; above the twelfth it uses digits.
_ORDINAL_WORDS = (
    "first", "second", "third", "fourth", "fifth", "sixth",
    "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth",
)


def detection_ordinal(n: int) -> str:
    """``fifth`` for 5: words up to twelfth, then ``13th``, ``21st``, ``22nd``."""
    n = int(n)
    if 1 <= n <= len(_ORDINAL_WORDS):
        return _ORDINAL_WORDS[n - 1]
    suffix = "th"
    if not 10 <= n % 100 <= 20:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _whole_count(v: Any) -> Optional[int]:
    """A recorded count as an int; None for a missing, boolean or fractional one."""
    if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, np.integer, float)):
        return None
    if isinstance(v, float) and not (math.isfinite(v) and v == int(v)):
        return None
    return int(v)


def ending_rate_exposure(qualifying_detections: Any = None) -> str:
    """The growth the comet ending rate divides by, in words.

    ``growth after a comet's fifth detection``: the risk set's growth after
    each kept track's ``risk_set.qualifying_detections``-th detection, the
    track minimum in force for that result (``docs/SCIENCE.md`` §2.8). A
    result without a risk set, written before the left-truncated estimate,
    reported endings over all tracked growth time: ``tracked growth``.
    """
    n = _whole_count(qualifying_detections)
    if n is None or n < 1:
        return "tracked growth"
    return f"growth after a comet's {detection_ordinal(n)} detection"


def ending_rate_unit(
    qualifying_detections: Any = None, endings: Any = None, *, minute: str = "min"
) -> str:
    """The comet ending rate's unit, from the result's own risk set.

    ``per min of growth after a comet's fifth detection (1,062 endings)``
    (:func:`ending_rate_exposure`). ``endings`` is the hazard's numerator,
    ``risk_set.n_events_upper``, given in brackets when the risk set is
    known; without one the unit is ``per min of tracked growth``.
    """
    exposure = ending_rate_exposure(qualifying_detections)
    text = f"per {minute} of {exposure}"
    k = _whole_count(endings)
    if exposure != "tracked growth" and k is not None and k >= 0:
        text += f" ({k:,} ending{'' if k == 1 else 's'})"
    return text


def comet_disappearance_endings(
    points: pd.DataFrame,
    segments: pd.DataFrame,
    summary: Mapping[str, Any],
    *,
    n_frames: int,
    shape_yx: Optional[tuple[int, int]] = None,
    border_px: float = 5.0,
) -> pd.DataFrame:
    """The track endings the comet disappearance rate counts, one row each.

    Columns ``track_id``, ``frame``, ``y_px``, ``x_px`` (the track's last
    point) and ``at_field_edge``. The rule is :func:`compute_summary`'s for a
    run without a region: the track's last phase, with pauses bridged into
    growth as the result recorded (:func:`_transitions`), is growth; its last
    point lies before the movie-end window (frame <
    ``n_frames - 1 - catastrophe.movie_end_window_frames``); and it has at
    least ``risk_set.qualifying_detections`` real detections. Rows with
    ``at_field_edge`` (last point within ``border_px`` of the image edge) are
    in ``upper`` and out of ``excluding_border_terminations``. The row count
    is ``risk_set.n_events_upper``. A region adds one more rule this does not
    apply: an ending whose last point is a region exit is censored.
    """
    dyn = summary.get("dynamics") if isinstance(summary, Mapping) else None
    cat = dyn.get("catastrophe") if isinstance(dyn, Mapping) else None
    risk = cat.get("risk_set") if isinstance(cat, Mapping) else None
    columns = ["track_id", "frame", "y_px", "x_px", "at_field_edge"]
    if not isinstance(risk, Mapping) or segments is None or points is None or not len(points):
        return pd.DataFrame(columns=columns)
    qualifying = int(risk["qualifying_detections"])
    window = int(cat.get("movie_end_window_frames") or 0)
    cutoff = int(n_frames) - 1 - window
    ended = _transitions(
        segments,
        strict=bool(dyn.get("strict_transitions", True)),
        bridge_pauses=bool(dyn.get("bridge_pauses", True)),
        count_raw=False,
    )["end_growth"]
    real = _real_frames_by_track(points)
    last = points.sort_values(["track_id", "frame"], kind="stable").groupby("track_id").tail(1)
    last = last.set_index(last["track_id"].astype(int))
    rows = []
    for tid in ended:
        if tid not in last.index or real.get(tid, np.empty(0)).size < qualifying:
            continue
        frame = int(last.at[tid, "frame"])
        if frame >= cutoff:
            continue
        y, x = float(last.at[tid, "y_px"]), float(last.at[tid, "x_px"])
        edge = False
        if shape_yx is not None:
            h, w = shape_yx
            edge = bool(y <= border_px or x <= border_px
                        or y >= h - 1 - border_px or x >= w - 1 - border_px)
        rows.append((int(tid), frame, y, x, edge))
    return pd.DataFrame(rows, columns=columns)


def ending_rate_interval(
    risk_set: Mapping[str, Any], dt_s: float, *, excluding_border: bool = False
) -> Optional[tuple[float, float]]:
    """Exact binomial 95% interval of the comet ending rate, per minute.

    k endings in n intervals at risk: the ending probability per interval has
    the Clopper-Pearson interval, mapped through the rate's own transform,
    ``-ln(1 - p) / dt``. Its upper end is below 1 whenever an interval at
    risk did not end, so the rate has both ends whenever it exists.
    Known-truth runs gave 95 to 98% coverage in every tested condition
    (scripts/rate_interval_coverage.py).
    None without a risk set, or when every interval at risk ended.
    """
    from scipy.stats import beta  # noqa: PLC0415

    key = "excluding_border" if excluding_border else "upper"
    k = risk_set.get(f"n_events_{key}") if isinstance(risk_set, Mapping) else None
    n = risk_set.get(f"intervals_at_risk_{key}") if isinstance(risk_set, Mapping) else None
    if not isinstance(k, (int, np.integer)) or not isinstance(n, (int, np.integer)):
        return None
    if n <= 0 or not (dt_s and dt_s > 0):
        return None
    k, n = int(k), int(n)
    if k < 0 or k >= n:
        return None
    lo_p = 0.0 if k == 0 else float(beta.ppf(0.025, k, n - k + 1))
    hi_p = float(beta.ppf(0.975, k + 1, n - k))
    rate = lambda q: -math.log1p(-q) / dt_s * 60.0  # noqa: E731
    return rate(lo_p), rate(hi_p)


def _resolve_rate_min_observations(
    attrs: dict[str, Any],
    min_track_length_frames: Optional[int],
    override: Optional[int],
) -> tuple[int, str]:
    """The fewest real detections a segment needs to enter a rate.

    It is the track minimum: the linker's ``min_track_length_frames`` when the
    caller supplies it, else the segmentation's ``min_track_frames``, and never
    fewer than ``min_segment_frames``. A shorter growth piece can only exist
    inside a longer track, and the 0.5 µm displacement floor admits it only when
    it is fast, so counting it would add a truncated, fast sample.
    """

    def _int(v: Any) -> Optional[int]:
        if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, np.integer)):
            return None
        return int(v)

    seg_min = _int(attrs.get("min_segment_frames")) or 0
    if override is not None:
        return max(int(override), 1), "argument"
    if _int(min_track_length_frames) is not None:
        return max(int(min_track_length_frames), seg_min, 1), "linker_min_track_length_frames"
    if _int(attrs.get("min_track_frames")) is not None:
        return max(int(attrs["min_track_frames"]), seg_min, 1), "segment_min_track_frames"
    return max(seg_min, 1), "segment_min_segment_frames"


def _metadata_nonnegative_count(attrs: dict[str, Any], key: str) -> Optional[int]:
    """Return a recorded counter without turning missing provenance into zero."""
    if key not in attrs or attrs[key] is None or isinstance(
        attrs[key], (bool, np.bool_)
    ):
        return None
    try:
        numeric = float(attrs[key])
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric) or numeric < 0 or not numeric.is_integer():
        return None
    return int(numeric)


def _pause_only_observability(
    points: Optional[pd.DataFrame],
    pause: pd.DataFrame,
    calib: Calibration,
    attrs: dict[str, Any],
    backward: Optional[pd.DataFrame] = None,
) -> dict[str, Any]:
    """Decide whether an all-pause result supports an operational zero.

    A phase classified as ``pause`` need not be stationary: it may contain a
    slow but coherent fitted displacement, or rapid forward/backward excursions
    that the minimum phase duration cannot resolve.  In either case reporting
    zero dynamicity and 0/100/0 percent time launders unresolved motion into an
    exact measurement.  Conversely, an actually stationary or noise-bounded
    trace does support the operational statement "no motion was resolved".

    This is deliberately conservative and local to the all-pause case.  Once a
    growth or shrink phase is resolved, percent time is the classifier's stated
    operational partition and dynamicity follows its conventional definition.

    ``backward`` holds comet-mode backward intervals.  Their motion was
    resolved, so a track's excursion is measured separately on each stretch
    between them.
    """
    noise = attrs.get("noise_sigma_um")
    try:
        noise_um = float(noise)
    except (TypeError, ValueError, OverflowError):
        noise_um = float("nan")
    if not math.isfinite(noise_um) or noise_um < 0:
        noise_um = float("nan")
    try:
        n_sigma = float(attrs.get("n_sigma_pause"))
    except (TypeError, ValueError, OverflowError):
        n_sigma = float("nan")
    if not math.isfinite(n_sigma) or n_sigma < 0:
        n_sigma = 0.0

    fitted = np.abs(pd.to_numeric(pause["length_um"], errors="coerce").to_numpy())
    fitted = fitted[np.isfinite(fitted)]
    max_fitted_um = float(fitted.max()) if fitted.size else None
    # Endpoint displacement under independent localisation noise has sigma
    # sqrt(2)*noise.  A coherent fitted displacement beyond the configured
    # significance multiple is evidence of real but sub-threshold motion.
    fitted_noise_floor_um = (
        max(_EPS, n_sigma * math.sqrt(2.0) * noise_um)
        if math.isfinite(noise_um)
        else _EPS
    )
    fitted_motion = bool(
        max_fitted_um is not None and max_fitted_um > fitted_noise_floor_um
    )

    max_excursion_um: Optional[float] = None
    point_evidence_known = points is not None and len(points) > 0
    if point_evidence_known:
        real = points
        if "gap" in real.columns:
            real = real[~real["gap"].astype(bool)]
        spans: dict[int, list[tuple[int, int]]] = {}
        if backward is not None:
            for row in backward.itertuples(index=False):
                spans.setdefault(int(row.track_id), []).append(
                    (int(row.start_frame), int(row.end_frame))
                )
        excursions: list[float] = []
        for tid, g in real.groupby("track_id", sort=True):
            pieces = [g]
            if spans.get(int(tid)):
                frames = g["frame"].to_numpy()
                pieces, after = [], -np.inf
                for start, end in sorted(spans[int(tid)]):
                    pieces.append(g[(frames >= after) & (frames <= start)])
                    after = end
                pieces.append(g[frames >= after])
            for piece in pieces:
                if len(piece) < 2:
                    continue
                signal_px, _ = project_track(
                    piece["y_px"].to_numpy(dtype=float),
                    piece["x_px"].to_numpy(dtype=float),
                    "pca",
                    orient="canonical",
                )
                if signal_px.size:
                    excursions.append(
                        float(np.ptp(signal_px)) * float(calib.pixel_size_um)
                    )
        if excursions:
            max_excursion_um = max(excursions)
        else:
            point_evidence_known = False

    try:
        min_displacement_um = float(attrs.get("min_displacement_um"))
    except (TypeError, ValueError, OverflowError):
        min_displacement_um = float("nan")
    if not math.isfinite(min_displacement_um) or min_displacement_um < 0:
        min_displacement_um = 0.0
    # ``min_displacement_um=0`` deliberately disables the configured optical
    # displacement gate; it does not claim infinite measurement precision. In
    # that mode use the independently estimated localisation-noise floor, just
    # as the fitted-displacement branch above does.
    excursion_floor_um = max(
        _EPS,
        min_displacement_um if min_displacement_um > 0 else fitted_noise_floor_um,
    )
    unresolved_excursion = bool(
        max_excursion_um is not None and max_excursion_um > excursion_floor_um
    )

    unresolved = fitted_motion or unresolved_excursion or not point_evidence_known
    if unresolved:
        if not point_evidence_known:
            reason = "point_table_unavailable_for_all_pause_observability"
        elif unresolved_excursion:
            reason = "raw_excursion_exceeds_phase_displacement_floor"
        else:
            reason = "coherent_pause_displacement_exceeds_noise_floor"
        status = "unresolved_motion_below_phase_resolution"
    else:
        reason = "no_motion_resolved_above_noise_or_displacement_floor"
        status = "stationary_within_measurement_floor"
    return {
        "status": status,
        "reason": reason,
        "quantities_observable": not unresolved,
        "max_pause_fitted_displacement_um": max_fitted_um,
        "fitted_displacement_noise_floor_um": fitted_noise_floor_um,
        "max_raw_axis_excursion_um": max_excursion_um,
        "raw_excursion_floor_um": excursion_floor_um,
        "note": (
            "This is an operational observability decision, not proof of "
            "biological stasis. A pause label means the configured rate and "
            "displacement criteria did not resolve a directional phase."
        ),
    }


def _plain_numeric(column: Any) -> bool:
    """A numpy integer or float column, whose sort order is its value order.

    The per-track loops below read such columns as slices of one sorted
    table; any other dtype (categorical, nullable, object) keeps the groupby,
    whose order can differ from the values'.
    """
    dtype = getattr(column, "dtype", None)
    return isinstance(dtype, np.dtype) and dtype.kind in "iuf"


def _phase_sampling_resolution(
    points: Optional[pd.DataFrame],
    segments: pd.DataFrame,
    calib: Calibration,
    attrs: dict[str, Any],
    min_phase_intervals: int,
) -> dict[str, Any]:
    """Compare raw direction changes with the phases segmentation retained.

    A numerator-only ceiling check fails in the most important undersampling
    case: rapid growth/shrink cycles alias into a slowly moving trace, no
    catastrophe is retained, and the reported rate is therefore zero or null.
    The observed point table still contains a denominator-side signal when
    consecutive, independently above-floor steps reverse more often than the
    final directional phases do.

    This is evidence of unresolved trajectory structure, not proof that every
    reversal is biological. Mislinking can produce the same geometry, so QC
    tells the reader to inspect the trajectory as well as acquire faster.
    """
    unknown = {
        "status": "unknown",
        "sampling_collapse_suspected": None,
        "raw_axis_reversals_above_floor": None,
        "raw_axis_reversals_above_phase_floor": None,
        "raw_axis_reversals_above_noise_floor": None,
        "resolved_direction_reversals": None,
        "unresolved_direction_reversals": None,
        "growth_rate_contains_unresolved_reversals": None,
        "n_growth_segments_with_unresolved_reversals": None,
        "n_growth_segments": None,
        "raw_step_displacement_floor_um": None,
        "raw_step_phase_displacement_floor_um": None,
        "raw_step_noise_floor_um": None,
        "reversal_floor_basis": None,
        "noise_sigma_source": None,
        "n_tracks_evaluated": 0,
    }
    if points is None or len(points) == 0 or min_phase_intervals < 1:
        return unknown

    try:
        min_displacement_um = float(attrs.get("min_displacement_um"))
    except (TypeError, ValueError, OverflowError):
        min_displacement_um = float("nan")
    try:
        noise_um = float(attrs.get("noise_sigma_um"))
    except (TypeError, ValueError, OverflowError):
        noise_um = float("nan")
    try:
        n_sigma = float(attrs.get("n_sigma_pause"))
    except (TypeError, ValueError, OverflowError):
        n_sigma = float("nan")
    if not math.isfinite(min_displacement_um) or min_displacement_um < 0:
        return unknown
    if not math.isfinite(noise_um) or noise_um < 0:
        return unknown
    if not math.isfinite(n_sigma) or n_sigma < 0:
        return unknown

    # A one-interval move normally has to clear both localisation noise and its
    # share of the phase-level displacement criterion.  There is one crucial
    # distinction: the default noise estimate is derived from second
    # differences of this same trajectory.  When transitions are frequent,
    # real direction changes inflate that estimate, so using it as an
    # independent veto makes the diagnostic circular: the motion being tested
    # can raise its own floor until no motion is visible.
    #
    # Keep both screens.  Independently supplied noise gets the combined floor.
    # For a same-trajectory estimate, a disagreement -- repeated phase-scale
    # reversals but fewer than two noise-qualified reversals -- is itself an
    # unresolved resolution state.  It does not prove the reversals biological;
    # localisation failure and mislinking remain alternative explanations, but
    # all three invalidate unconstrained phase fractions and transition rates.
    phase_floor_um = max(_EPS, min_displacement_um / min_phase_intervals)
    noise_floor_um = max(_EPS, n_sigma * math.sqrt(2.0) * noise_um)
    combined_floor_um = max(phase_floor_um, noise_floor_um)
    noise_sigma_source = attrs.get("noise_sigma_source")
    coordinate_source = attrs.get("coordinate_source_used")
    y_col, x_col = (
        TIP_COLUMNS
        if coordinate_source == "tip" and all(c in points for c in TIP_COLUMNS)
        else ("y_px", "x_px")
    )
    projection = attrs.get("projection")
    if projection not in ("pca", "net", "path"):
        projection = "pca"

    phase_reversals_by_track: dict[int, int] = {}
    noise_reversals_by_track: dict[int, int] = {}
    reversal_frames_by_track: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    tracks_evaluated = 0

    def _real_points_by_track() -> Any:
        """``(track_id, frames, y, x)`` of each track's real points, by frame."""
        numeric = _plain_numeric(points["track_id"]) and _plain_numeric(points["frame"])
        if not numeric:
            for key, group in points.groupby("track_id", sort=True):
                g = group.sort_values("frame", kind="stable")
                if "gap" in g:
                    g = g[~g["gap"].astype(bool)]
                yield (
                    key,
                    pd.to_numeric(g["frame"], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(g[y_col], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(g[x_col], errors="coerce").to_numpy(dtype=float),
                )
            return
        # One stable sort by (track, frame) visits each track's points in the
        # order the per-track stable sort does; a pandas group, sort and
        # filter per track cost more than the reversal count.
        keyed = points.loc[points["track_id"].notna()]
        order = np.lexsort((keyed["frame"].to_numpy(), keyed["track_id"].to_numpy()))
        ordered = keyed.iloc[order]
        if "gap" in ordered:
            ordered = ordered[~ordered["gap"].astype(bool)]
        key_all = ordered["track_id"].to_numpy()
        frame_all = pd.to_numeric(ordered["frame"], errors="coerce").to_numpy(dtype=float)
        y_all = pd.to_numeric(ordered[y_col], errors="coerce").to_numpy(dtype=float)
        x_all = pd.to_numeric(ordered[x_col], errors="coerce").to_numpy(dtype=float)
        cuts = (np.flatnonzero(key_all[1:] != key_all[:-1]) + 1).tolist()
        for lo, hi in zip([0, *cuts], [*cuts, len(key_all)]):
            if hi > lo:
                yield key_all[lo], frame_all[lo:hi], y_all[lo:hi], x_all[lo:hi]

    for track_id, frames, y, x in _real_points_by_track():
        if len(frames) < 3:
            continue
        if not (
            np.isfinite(frames).all()
            and np.isfinite(y).all()
            and np.isfinite(x).all()
        ):
            continue
        signal_px, _ = project_track(y, x, projection, orient="canonical")
        delta_um = np.diff(signal_px) * float(calib.pixel_size_um)
        consecutive = np.diff(frames) == 1
        def _reversal_frames(floor_um: float) -> np.ndarray:
            signs = np.zeros(delta_um.size, dtype=np.int8)
            strong = consecutive & (np.abs(delta_um) > floor_um)
            signs[strong] = np.sign(delta_um[strong]).astype(np.int8)
            return frames[1:-1][signs[:-1] * signs[1:] < 0]

        phase_frames = _reversal_frames(phase_floor_um)
        noise_frames = _reversal_frames(combined_floor_um)
        reversal_frames_by_track[int(track_id)] = (phase_frames, noise_frames)
        phase_reversals_by_track[int(track_id)] = int(phase_frames.size)
        noise_reversals_by_track[int(track_id)] = int(noise_frames.size)
        tracks_evaluated += 1

    if tracks_evaluated == 0:
        return unknown

    resolved_reversals_by_track: dict[int, int] = {}

    def _kinds_by_track() -> Any:
        """``(track_id, kinds by segment_index)`` for each track, in id order."""
        if (
            "track_id" not in segments
            or "segment_index" not in segments
            or not _plain_numeric(segments["track_id"])
            or not _plain_numeric(segments["segment_index"])
        ):
            for key, group in segments.groupby("track_id", sort=True):
                yield key, list(group.sort_values("segment_index", kind="stable")["kind"])
            return
        keyed = segments.loc[segments["track_id"].notna()]
        order = np.lexsort(
            (keyed["segment_index"].to_numpy(), keyed["track_id"].to_numpy())
        )
        key_all = keyed["track_id"].to_numpy()[order]
        kind_all = keyed["kind"].to_numpy()[order]
        cuts = (np.flatnonzero(key_all[1:] != key_all[:-1]) + 1).tolist()
        for lo, hi in zip([0, *cuts], [*cuts, len(key_all)]):
            if hi > lo:
                yield key_all[lo], list(kind_all[lo:hi])

    for track_id, track_kinds in _kinds_by_track():
        kinds = [
            str(kind)
            for kind in track_kinds
            if str(kind) in ("growth", "shrink")
        ]
        collapsed = _collapse(kinds)
        resolved_reversals_by_track[int(track_id)] = sum(
            a != b for a, b in zip(collapsed[:-1], collapsed[1:])
        )

    phase_reversals = sum(phase_reversals_by_track.values())
    noise_reversals = sum(noise_reversals_by_track.values())
    resolved_reversals = sum(resolved_reversals_by_track.values())
    # Compare like with like per track. A well-resolved oscillatory track must
    # not cancel missing phase structure in a different, undersampled track.
    phase_unresolved = sum(
        max(0, raw - resolved_reversals_by_track.get(track_id, 0))
        for track_id, raw in phase_reversals_by_track.items()
    )
    noise_unresolved = sum(
        max(0, raw - resolved_reversals_by_track.get(track_id, 0))
        for track_id, raw in noise_reversals_by_track.items()
    )
    estimated_noise_conflict = bool(
        noise_sigma_source == "estimated_from_trajectory"
        and phase_reversals >= 2
        and phase_unresolved >= 2
        and (noise_reversals < 2 or noise_unresolved < 2)
    )
    if estimated_noise_conflict:
        raw_reversals = phase_reversals
        unresolved = phase_unresolved
        step_floor_um = phase_floor_um
        floor_basis = "phase_displacement_floor_estimated_noise_conflict"
    else:
        raw_reversals = noise_reversals
        unresolved = noise_unresolved
        step_floor_um = combined_floor_um
        floor_basis = "phase_and_noise_floor"
    # One disagreement can arise at a noisy boundary. Two above-screen
    # reversals absent from the fitted phases are the conservative trigger.
    suspected = raw_reversals >= 2 and unresolved >= 2
    growth_segments = segments.loc[segments["kind"] == "growth"]
    n_growth_with_reversals = 0
    # Which fits, so QC can measure what they do to the median.
    growth_with_reversals: list[list[int]] = []
    if suspected:
        for row in growth_segments.itertuples():
            pair = reversal_frames_by_track.get(int(row.track_id))
            if pair is None:
                continue
            reversal_frames = pair[0 if estimated_noise_conflict else 1]
            if reversal_frames.size <= resolved_reversals_by_track.get(int(row.track_id), 0):
                continue
            fit_start, fit_end = row.start_frame, row.end_frame
            if attrs.get("method") == "changepoint" and attrs.get("comet_mode") is False:
                # Match _finish_segments: labelled-tip slopes omit shared
                # boundary samples if enough measured observations remain.
                same_track = segments[segments["track_id"] == row.track_id]
                samples = points.loc[
                    (points["track_id"] == row.track_id)
                    & points["frame"].between(row.start_frame, row.end_frame)
                ].sort_values("frame", kind="stable")
                if attrs.get("exclude_gap_points") is not False and "gap" in samples:
                    samples = samples[~samples["gap"].astype(bool)]
                shared_start = (same_track["end_frame"] == row.start_frame).any()
                shared_end = (same_track["start_frame"] == row.end_frame).any()
                interior = samples.iloc[int(shared_start):len(samples) - int(shared_end)]
                n_real = (int((~interior["gap"].astype(bool)).sum())
                          if "gap" in interior else len(interior))
                if n_real >= attrs.get("min_segment_frames", 3) and not interior.empty:
                    fit_start, fit_end = interior["frame"].iloc[[0, -1]]
            # A reversal at a shared phase boundary is resolved. A reversal
            # strictly inside a growth fit mixes directions in that rate.
            if np.any(
                (reversal_frames > fit_start)
                & (reversal_frames < fit_end)
            ):
                n_growth_with_reversals += 1
                growth_with_reversals.append(
                    [int(row.track_id), int(getattr(row, "segment_index", -1))]
                )
    return {
        "status": (
            "estimated_noise_conflicts_with_phase_scale_reversals"
            if estimated_noise_conflict
            else (
                "unresolved_raw_direction_changes"
                if suspected
                else "raw_and_segmented_direction_changes_consistent"
            )
        ),
        "sampling_collapse_suspected": suspected,
        "raw_axis_reversals_above_floor": raw_reversals,
        "raw_axis_reversals_above_phase_floor": phase_reversals,
        "raw_axis_reversals_above_noise_floor": noise_reversals,
        "resolved_direction_reversals": resolved_reversals,
        "unresolved_direction_reversals": unresolved,
        "growth_rate_contains_unresolved_reversals": n_growth_with_reversals > 0,
        "n_growth_segments_with_unresolved_reversals": n_growth_with_reversals,
        "growth_segments_with_unresolved_reversals": growth_with_reversals,
        "n_growth_segments": len(growth_segments),
        "raw_step_displacement_floor_um": step_floor_um,
        "raw_step_phase_displacement_floor_um": phase_floor_um,
        "raw_step_noise_floor_um": noise_floor_um,
        "reversal_floor_basis": floor_basis,
        "noise_sigma_source": noise_sigma_source,
        "n_tracks_evaluated": tracks_evaluated,
    }


def _summary_with_rebuilt_growth_reversals(result: Any) -> dict[str, Any]:
    """Reconstruct a legacy collapse diagnostic without changing saved claims.

    Trust's summary-only entry point cannot recover missing point evidence;
    the Result entry point can. Unknown reconstruction stays unknown so the
    growth blocker can withhold it rather than silently clearing a collapse.
    """
    summary = result.summary if isinstance(getattr(result, "summary", None), dict) else {}
    dyn = summary.get("dynamics")
    if not isinstance(dyn, dict):
        return summary
    resolution = dyn.get("phase_sampling_resolution")
    if isinstance(resolution, dict):
        affected = resolution.get("n_growth_segments_with_unresolved_reversals")
        total = resolution.get("n_growth_segments")
        if (
            type(affected) is int and type(total) is int
            and 0 <= affected <= total
            and resolution.get("growth_rate_contains_unresolved_reversals") is (affected > 0)
        ):
            return summary
    try:
        segments = result.segments
        points = result.points
        if points.empty or segments.empty:
            return summary
        stats = getattr(result, "track_stats", None)
        if stats is not None and "status" in stats:
            ids = stats.loc[stats["status"] != "rejected", "track_id"]
            points = points[points["track_id"].isin(ids)]
            segments = segments[segments["track_id"].isin(ids)]
        if not set(segments["track_id"]).issubset(set(points["track_id"])):
            return summary
        attrs = dynamics_metadata(segments) or result.params.get("dynamics", {})
        rebuilt = _phase_sampling_resolution(
            points, segments, result.calib, attrs, dyn["min_phase_intervals"]
        )
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return summary
    return {**summary, "dynamics": {**dyn, "phase_sampling_resolution": rebuilt}}


def _bridge(kinds: list[str]) -> list[str]:
    """Relabel each ``pause`` as the preceding non-pause phase, for strict
    transition counting only.

    ``docs/SCIENCE.md`` §1.1: growth phases preceding a catastrophe may be
    interrupted by apparent pauses. Applied symmetrically here, so that neither
    strict ``f_cat`` nor strict ``f_res`` inherits the arbitrariness of the
    pause threshold. The permissive convention counts the raw sequence instead
    (see :func:`_transitions`)::

        growth pause shrink  ->  growth growth shrink  ->  one catastrophe
        growth pause growth  ->  growth growth growth  ->  no transition
        shrink pause growth  ->  shrink shrink growth  ->  one rescue

    A leading pause has nothing before it and stays a pause.
    """
    out: list[str] = []
    prev: Optional[str] = None
    for k in kinds:
        if k == "pause" and prev in ("growth", "shrink"):
            out.append(prev)
        else:
            out.append(k)
            # Any other label, the comet-mode "backward" sentinel included,
            # ends the run: a pause after a likely mislink is not bridged
            # into the growth before it.
            prev = k
    return out


def _collapse(kinds: list[str]) -> list[str]:
    """Drop runs of the same label, leaving one entry per phase."""
    out: list[str] = []
    for k in kinds:
        if not out or out[-1] != k:
            out.append(k)
    return out


def _transitions(
    segments: pd.DataFrame,
    *,
    strict: bool = True,
    bridge_pauses: bool = True,
    count_raw: Optional[bool] = None,
) -> dict[str, Any]:
    """Count phase transitions across all tracks.

    With ``strict`` (default), a **catastrophe** is a ``growth -> shrink``
    transition and a **rescue** is ``shrink -> growth``, matching the canonical
    definitions and therefore the published numbers. Without it, a catastrophe is
    an entry into ``shrink`` from growth or pause and a rescue an exit from
    ``shrink`` to growth or pause, which is what a heavily pausing system needs.

    With ``bridge_pauses`` (default), pauses are folded into the preceding phase
    first — see :func:`_bridge`. This is what makes strict counting work at all
    on real data, where ``growth -> pause -> shrink`` is common.

    ``count_raw`` (default: ``not strict``) counts the events and the terminal
    phases on the raw phase sequence instead. The permissive convention treats
    pause as a state of its own, with its own exposure, so it must not bridge:
    bridging turns ``shrink -> pause -> shrink`` into one shrink run and drops
    an exit from shrink and an entry from pause whose pause time is still in
    the permissive denominator, and it reports ``growth -> pause -> shrink`` as
    an entry from growth. The bridged matrix and ``bridged_pause_s`` are
    computed from the bridged sequence either way, for comparison.

    A track that simply ends while growing is censored, not a catastrophe; one
    that ends while shrinking is censored, not a rescue.

    Returns a dict with the counts, the raw and bridged 3x3 matrices, and the
    per-track terminal phases.
    """
    if count_raw is None:
        count_raw = not strict
    kinds_all = ("growth", "pause", "shrink")
    matrix = {a: {b: 0 for b in kinds_all} for a in kinds_all}
    matrix_bridged = {a: {b: 0 for b in kinds_all} for a in kinds_all}
    pairs: dict[str, int] = {}
    n_cat = 0
    n_res = 0
    # Source state of each counted catastrophe, so a permissive count can be
    # divided by the exposure of the states its events came from.
    n_cat_from: dict[str, int] = {}
    end_growth: list[int] = []
    end_shrink: list[int] = []
    end_backward: list[int] = []
    bridged_pause_s: float = 0.0
    backward_pause_s: float = 0.0

    for tid, g in segments.groupby("track_id", sort=True):
        g = g.sort_values("segment_index")
        kinds = [str(k) for k in g["kind"]]
        if not kinds:
            continue
        # raw matrix, always, so either convention is recoverable downstream
        for a, b in zip(kinds[:-1], kinds[1:]):
            if a in matrix and b in matrix[a]:
                matrix[a][b] += 1
            pairs[f"{a}->{b}"] = pairs.get(f"{a}->{b}", 0) + 1

        dur = g["duration_s"].to_numpy(dtype=float)
        backward = (
            g["backward"].fillna(False).to_numpy(dtype=bool)
            if "backward" in g.columns
            else np.zeros(len(g), dtype=bool)
        )
        backward_pause_s += float(
            sum(
                d
                for k, d, is_backward in zip(kinds, dur, backward)
                if k == "pause" and is_backward
            )
        )
        # A negative comet interval is stored as ``kind="pause",
        # backward=true`` for v1 schema compatibility, but it is not an
        # ordinary pause.  Treat it as a hard-invalid sentinel for biological
        # transition counting: bridging it into growth can turn a track that
        # ends in known backward motion into an unexplained growth termination,
        # and can join phases across an interval already diagnosed as a likely
        # mislink.
        transition_kinds = [
            "backward" if is_backward else kind
            for kind, is_backward in zip(kinds, backward)
        ]
        seq = _bridge(transition_kinds) if bridge_pauses else transition_kinds
        if bridge_pauses:
            for k, nk, d, is_backward in zip(kinds, seq, dur, backward):
                if k == "pause" and nk == "growth" and not is_backward:
                    bridged_pause_s += float(d)
        for a, b in zip(seq[:-1], seq[1:]):
            if a in matrix_bridged and b in matrix_bridged[a]:
                matrix_bridged[a][b] += 1

        phases = _collapse(transition_kinds if count_raw else seq)
        for a, b in zip(phases[:-1], phases[1:]):
            if strict:
                is_cat = a == "growth" and b == "shrink"
                n_res += int(a == "shrink" and b == "growth")
            else:
                # The backward sentinel is neither growth nor pause, so it is
                # no source of an entry and no target of an exit.
                is_cat = b == "shrink" and a in ("growth", "pause")
                n_res += int(a == "shrink" and b in ("growth", "pause"))
            if is_cat:
                n_cat += 1
                n_cat_from[a] = n_cat_from.get(a, 0) + 1
        if phases[-1] == "growth":
            end_growth.append(int(tid))
        elif phases[-1] == "shrink":
            end_shrink.append(int(tid))
        elif phases[-1] == "backward":
            end_backward.append(int(tid))

    return {
        "n_catastrophe": n_cat,
        "n_catastrophe_from": n_cat_from,
        "n_rescue": n_res,
        "pairs": pairs,
        "matrix": matrix,
        "matrix_bridged": matrix_bridged,
        "end_growth": end_growth,
        "end_shrink": end_shrink,
        "end_backward": end_backward,
        "bridged_pause_s": bridged_pause_s,
        "backward_pause_s": backward_pause_s,
        "strict": bool(strict),
        "bridge_pauses": bool(bridge_pauses),
        "counted_on": "raw" if count_raw or not bridge_pauses else "bridged",
    }


#: Motion classes of a comet-mode segment. They describe how the visible comet
#: moved, not which phase the microtubule was in.
COMET_MOTION_CLASSES = ("forward", "slow", "backward")


def _comet_motion_class_transitions(segments: pd.DataFrame) -> dict[str, Any]:
    """Count changes between comet motion classes, on the raw segment sequence.

    A comet-mode ``growth`` segment is ``forward``; a ``pause`` segment is
    ``backward`` when its fitted slope is negative (``backward`` is true, a
    likely mislink) and ``slow`` otherwise. Rows are the FROM class. These are
    operational motion classes: none of them is a catastrophe or a rescue.
    """
    counts = {a: {b: 0 for b in COMET_MOTION_CLASSES} for a in COMET_MOTION_CLASSES}
    plain = _plain_numeric(segments["track_id"]) and _plain_numeric(segments["segment_index"])
    if plain:
        keyed = segments.loc[segments["track_id"].notna()]
        track = keyed["track_id"].to_numpy()
        index = keyed["segment_index"].to_numpy()
        order = np.lexsort((index, track))
        track, index = track[order], index[order]
    if plain and not np.any((track[1:] == track[:-1]) & (index[1:] == index[:-1])):
        # Each (track, segment_index) is unique, so one sort of the whole
        # table visits every track's segments in the order the per-track
        # sort below does; a pandas group and sort per track cost more than
        # the counting. Counts are sums, so the visiting order of tracks
        # does not matter.
        ordered = keyed.iloc[order]
        backward = (
            ordered["backward"].fillna(False).to_numpy(dtype=bool)
            if "backward" in ordered.columns
            else np.zeros(len(ordered), dtype=bool)
        )
        classes = [
            "forward" if str(k) == "growth" else "backward" if b else "slow"
            for k, b in zip(ordered["kind"], backward)
        ]
        same_track = (track[1:] == track[:-1]).tolist()
        for a, b, same in zip(classes[:-1], classes[1:], same_track):
            if same and a != b:
                counts[a][b] += 1
        return counts
    for _tid, g in segments.groupby("track_id", sort=True):
        g = g.sort_values("segment_index")
        backward = (
            g["backward"].fillna(False).to_numpy(dtype=bool)
            if "backward" in g.columns
            else np.zeros(len(g), dtype=bool)
        )
        classes = [
            "forward" if str(k) == "growth" else "backward" if b else "slow"
            for k, b in zip(g["kind"], backward)
        ]
        for a, b in zip(classes[:-1], classes[1:]):
            if a != b:
                counts[a][b] += 1
    return counts


def compute_summary(
    points: pd.DataFrame,
    track_stats: pd.DataFrame,
    segments: pd.DataFrame,
    calib: Calibration,
    *,
    comet_mode: Optional[bool] = None,
    n_frames: Optional[int] = None,
    shape_yx: Optional[tuple[int, int]] = None,
    border_px: float = 5.0,
    min_track_length_frames: Optional[int] = None,
    n_detections: Optional[int] = None,
    strict_transitions: bool = True,
    bridge_pauses: bool = True,
    calibration_ratio: Optional[float] = None,
    analysis_region: Optional[Any] = None,
    max_gap_frames: Optional[int] = None,
    min_rate_observations: Optional[int] = None,
) -> dict[str, Any]:
    """Assemble the ``summary`` block of ``mtrack.result.v1``.

    Parameters
    ----------
    points, track_stats, segments
        As produced by linking and by :func:`segment_tracks`. Any of them may be
        empty.
    calib
        Used only for unit sanity; the tables are already in physical units.
    comet_mode
        ``None`` (default) reads it from ``segments.attrs["mtrack_dynamics"]``
        and **raises** if that metadata is not there. It is not defaulted to
        ``False``: pandas ``attrs`` do not survive a tabular reconstruction, and
        a lost mode would silently turn four unobservable quantities into
        measured zeros. Pass it explicitly whenever the segment table has
        crossed a boundary — see :func:`dynamics_metadata`.
    n_frames
        Number of frames in the movie. Used to identify tracks that are still
        alive at the end of the acquisition; those are **censored** and are
        excluded from the comet-mode catastrophe numerator. When omitted in
        comet mode, termination-based estimates are ``None`` rather than
        treating every track ending as an interior event. The independent
        backward-gap estimate remains available only when its metadata counter
        is present.
    max_gap_frames
        The gap-closing window, in missing frames. A track last seen at frame
        ``n_frames - 1 - max_gap_frames`` or later could have reappeared after
        the last frame and still been linked, so its ending is not an observed
        disappearance: it is counted under ``terminations.movie_end`` and
        censored. In comet mode the growth time and length after that frame
        also leave the denominators of the termination estimates
        (``dynamics.time_growth_movie_end_window_min``), because no ending
        there could have been counted. :func:`mtrack.cli.track` and curation
        replay pass the linker's ``max_gap_frames`` (``params.link``).
        ``None`` (default) reads ``max_internal_gap_frames`` from the segment
        metadata instead, the largest hole a track used for dynamics may
        contain: 3 when :func:`segment_tracks` ran with its own default,
        although the linker's default is 2, so a direct call should pass the
        linker's value. With neither, the window is 0. ``0`` censors only
        tracks seen in the last frame. The value used is reported as
        ``dynamics.catastrophe.movie_end_window_frames`` and its origin as
        ``movie_end_window_source``.
    shape_yx, border_px
        If given, comet tracks whose final point is within ``border_px`` of the
        image edge are also treated as censored — they most likely left the
        field of view rather than catastrophing.
    min_track_length_frames
        Recorded verbatim in the summary; the filter itself lives in linking.
    n_detections
        Filled in by the caller (``mtrack.io``/the pipeline) since it is not
        derivable from a point table.
    strict_transitions
        ``True`` (default) counts only ``growth -> shrink`` as a catastrophe and
        ``shrink -> growth`` as a rescue, which is what published numbers mean.
        ``False`` counts any entry into or exit from shrinkage on the raw phase
        sequence, which a heavily pausing system needs. Then the catastrophe
        rate is entries into shrink from growth or pause per minute of growth
        or pause (its ``convention`` says so, and ``dynamics.catastrophe``
        splits the entries by source), the per-length catastrophe rate is null,
        and the rescue rate is exits from shrink to growth or pause per minute
        of shrink. Either way the full 3x3 transition matrix is reported under
        ``dynamics.transition_matrix`` so both are recoverable, except in comet
        mode, where every transition matrix is ``None``.
    bridge_pauses
        ``True`` (default) folds a pause into the preceding growth or shrink run
        before strict transition counting, so ``growth -> pause -> shrink`` is
        one catastrophe. Without this, ``f_cat`` depends on the pause threshold.
        See §5 of the module docstring. This changes event classification only:
        paused duration remains excluded from the growth-time denominator. With
        ``strict_transitions=False`` the events are counted on the raw sequence
        whatever this is; it still sets ``dynamics.transition_matrix_bridged``
        and ``time_bridged_pause_min``, which are reported for comparison.
    calibration_ratio
        Ratio of apparent to true catastrophe frequency, measured on synthetic
        ground truth for **this** acquisition, and recorded verbatim in
        ``catastrophe_freq_per_min["calibration_ratio"]``. There is no universal
        value — it depends on detector, linker, SNR and comet density — so it is
        never defaulted and never applied as a correction.
    analysis_region
        The region of interest the tracks were restricted to, as a
        :class:`~mtrack.types.AnalysisRegion` or the ``params.roi`` record of a
        result. A comet that leaves the region is still growing, so a comet
        track ending at the region boundary (``AnalysisRegion.left_region``) is
        counted under ``terminations.region_boundary`` and treated as censored,
        like a track alive at the last frame: it is excluded from **both**
        catastrophe estimates. It is not added to ``upper`` the way a field-edge
        exit is, because that would charge every region crossing as an event and
        inflate the rate as the region shrinks. In comet mode the growth time
        and length spent where an ending would have been read as a region exit
        leave the denominators of the termination estimates (``upper``,
        ``excluding_border_terminations`` and their aliases) as well
        (``dynamics.time_growth_region_boundary_band_min``), so
        ``time_growth_for_fcat_min`` is then smaller than ``time_growth_min``:
        censoring the endings without their exposure would bias those rates
        down by the region's perimeter-to-area ratio. ``lower`` counts backward
        gaps, mid-track events with no ending to censor, so it keeps all growth
        time and length (``catastrophe.growth_time_lower_min``,
        ``catastrophe.growth_length_lower_um``). ``catastrophe.bracket_inverted``
        then compares the reported rates, not the counts. Also emits ``summary.analysis_region`` (area
        and fraction of the field; needs ``shape_yx``). ``None`` (default)
        leaves the output unchanged.
    min_rate_observations
        Fewest real detections a growth (or shrink) segment needs to enter the
        rate statistics. ``None`` (default) uses the track minimum:
        ``min_track_length_frames`` when given, else the segmentation's
        ``min_track_frames``, never below ``min_segment_frames``. Shorter
        pieces stay in classification, percent time and exposure; their count
        and median are in ``dynamics.growth_rate``. See ``docs/SCIENCE.md``
        §2.8 for why the minimum is in detections and not in displacement.

    Returns
    -------
    dict
        The contract's ``summary`` keys, plus a ``"dynamics"`` sub-block that
        carries every count and denominator behind the headline numbers.

    Nothing that cannot be estimated is reported as zero. Unobservable
    quantities are ``None`` — in comet mode that means ``shrink_rate_um_min``,
    ``rescue_freq_per_min``, ``percent_time["shrink"]``,
    ``dynamicity_um_min`` and ``transition_counts``.

    The median is the headline rate. The contract also includes the mean,
    which follows the right tail and can overstate growth when tracks are mislinked.
    """
    if calib.source == "assumed":
        raise ValueError(
            "compute_summary requires calibrated pixel size and frame interval; "
            "calibration source is assumed. Physical dynamics summaries cannot "
            "be computed from fallback units."
        )

    # These controls change the scientific interpretation of the same segment
    # table. Do not let Python's truthiness or ``int()`` silently turn a value
    # such as ``"False"`` or ``4.5`` into a different analysis. In particular,
    # a truthy string here changes comet data from "unobservable" to an apparent
    # measurement (or vice versa), while a fractional movie length changes
    # which terminal tracks are treated as right-censored.
    strict_transitions = _boolean_control(strict_transitions, "strict_transitions")
    bridge_pauses = _boolean_control(bridge_pauses, "bridge_pauses")
    if n_frames is not None:
        n_frames = _integer_control(n_frames, "n_frames", minimum=1)
    border_px = _finite_control(border_px, "border_px", allow_zero=True)
    if shape_yx is not None:
        if (
            isinstance(shape_yx, (str, bytes))
            or not isinstance(shape_yx, (list, tuple, np.ndarray))
            or len(shape_yx) != 2
        ):
            raise ValueError(
                "shape_yx must contain exactly two positive integer dimensions; "
                f"got {shape_yx!r}"
            )
        shape_yx = (
            _integer_control(shape_yx[0], "shape_yx[0]", minimum=1),
            _integer_control(shape_yx[1], "shape_yx[1]", minimum=1),
        )
    if min_track_length_frames is not None:
        min_track_length_frames = _integer_control(
            min_track_length_frames, "min_track_length_frames", minimum=1
        )
    if n_detections is not None:
        n_detections = _integer_control(n_detections, "n_detections", minimum=0)
    if calibration_ratio is not None:
        calibration_ratio = _finite_control(
            calibration_ratio, "calibration_ratio", allow_zero=True
        )
    if max_gap_frames is not None:
        max_gap_frames = _integer_control(max_gap_frames, "max_gap_frames", minimum=0)
    if min_rate_observations is not None:
        min_rate_observations = _integer_control(
            min_rate_observations, "min_rate_observations", minimum=2
        )
    region = (
        None
        if analysis_region is None
        else AnalysisRegion.from_spec(analysis_region)
    )

    attrs = dynamics_metadata(segments)
    if comet_mode is None:
        # Fail closed. `comet_mode` rides in pandas `attrs`, which do not survive
        # `pd.DataFrame(seg.to_dict(orient="records"))`, `to_csv`/`read_csv`,
        # `to_json`/`read_json`, `concat`, or a JSON document round-trip. Every
        # segment *value* survives all of those, so a lost mode is invisible:
        # the same comet data would come back with catastrophe `point` = 0.0,
        # `dynamicity_um_min` = a real number, `percent_time["shrink"]` = 0.0 and
        # `time_shrink_min` = 0.0, where the honest answer to all four is None
        # because they are not observable from EB comets at all. Defaulting to
        # False turns "we could not measure this" into "we measured this and got
        # zero", which is the one thing §4 of the module docstring forbids.
        if "comet_mode" not in attrs:
            raise ValueError(
                "compute_summary could not determine comet_mode: the segment "
                "table carries no 'mtrack_dynamics' metadata. pandas .attrs are "
                "dropped by any tabular reconstruction (records/CSV/JSON/concat), "
                "so this usually means the table crossed a boundary after "
                "segment_tracks returned it. Pass comet_mode=True/False "
                "explicitly, or restore the metadata with "
                "dynamics.attach_dynamics_metadata(segments, meta) — for a "
                "result read back from disk, result.params['dynamics'] holds it "
                "verbatim. It is not defaulted, because guessing False reports "
                "shrink rate, rescue frequency, percent-time-shrink and "
                "dynamicity as zeros for data in which none of them is "
                "observable."
            )
        comet_mode = _boolean_control(attrs["comet_mode"], "comet_mode")
    else:
        comet_mode = _boolean_control(comet_mode, "comet_mode")
    dt_s = float(calib.frame_interval_s)

    out: dict[str, Any] = {}
    if n_detections is not None:
        out["n_detections"] = int(n_detections)
    if region is not None and shape_yx is not None:
        # The function requires calibration above, so the pixel size is trusted.
        out["analysis_region"] = region.summary_block(
            shape_yx, float(calib.pixel_size_um)
        )

    n_tracks = (
        int(points["track_id"].nunique()) if points is not None and len(points) else 0
    )
    out["n_tracks"] = n_tracks
    # An explicitly empty statistics table means that no tracks passed the
    # analysis/filter stage.  Do not replace that known zero with ``n_tracks``:
    # the old ``n_analysed or n_tracks`` fallback made a run with linked tracks
    # but no analysed tracks report every linked track as analysed.  ``None``
    # remains the compatibility spelling for callers that did not provide a
    # statistics table at all, where the linked-track count is the only
    # available estimate.
    out["n_tracks_analysed"] = (
        n_tracks if track_stats is None else int(len(track_stats))
    )
    out["min_track_length_frames"] = (
        int(min_track_length_frames) if min_track_length_frames is not None else None
    )

    if track_stats is not None and len(track_stats):
        if "mean_speed_um_min" in track_stats.columns:
            v = pd.to_numeric(track_stats["mean_speed_um_min"], errors="coerce").to_numpy()
            v = v[np.isfinite(v)]
            median_path_speed = float(np.median(v)) if v.size else None
            # Canonical name: this is accumulated path length / elapsed time,
            # not a fitted microtubule growth rate.  Keep the historical alias
            # throughout result.v1 so older readers do not break.
            out["median_path_speed_um_min"] = median_path_speed
            out["median_speed_um_min"] = median_path_speed
        else:
            out["median_path_speed_um_min"] = None
            out["median_speed_um_min"] = None
        if "duration_s" in track_stats.columns:
            d = pd.to_numeric(track_stats["duration_s"], errors="coerce").to_numpy()
            d = d[np.isfinite(d)]
            out["mean_track_duration_s"] = float(d.mean()) if d.size else None
        else:
            out["mean_track_duration_s"] = None
    else:
        out["median_path_speed_um_min"] = None
        out["median_speed_um_min"] = None
        out["mean_track_duration_s"] = None

    dyn: dict[str, Any] = {
        "comet_mode": bool(comet_mode),
        # Which coordinate every rate below was fitted on -- "centroid", "tip",
        # or None when the segment table arrived without its metadata. This
        # rides in the summary dict, which survives JSON, because a rate is not
        # interpretable without it: the centroid of an EB comet sits behind the
        # plus end by a fraction of the comet length, and validate.score has to
        # be given the matching pred_position or it charges the result for that
        # offset. See §4a of the module docstring.
        "coordinate_source_used": attrs.get("coordinate_source_used"),
        "method": attrs.get("method"),
        "pause_speed_um_min": attrs.get("pause_speed_um_min"),
        "n_sigma_pause": attrs.get("n_sigma_pause"),
        "min_displacement_um": attrs.get("min_displacement_um"),
        "noise_sigma_um": attrs.get("noise_sigma_um"),
        "noise_sigma_source": attrs.get("noise_sigma_source"),
        "pause_threshold_median_um_min": attrs.get("pause_threshold_median_um_min"),
        "pause_threshold_from_significance_fraction": attrs.get(
            "pause_threshold_from_significance_fraction"
        ),
        "n_backward_segments": attrs.get("n_backward_segments"),
        "n_tracks_segmented": attrs.get("n_tracks_segmented"),
        "min_phase_intervals": attrs.get("min_phase_intervals"),
    }

    if segments is None or len(segments) == 0:
        out["growth_rate_um_min"] = None
        out["shrink_rate_um_min"] = None
        out["catastrophe_freq_per_min"] = None
        out["catastrophe_freq_per_um"] = None
        out["rescue_freq_per_min"] = None
        # Comets cannot show a growth-to-shrink or shrink-to-growth
        # transition, so the matrix is null for them rather than zeros.
        out["transition_counts"] = (
            None
            if comet_mode
            else {a: {b: 0 for b in SEGMENT_KINDS} for a in SEGMENT_KINDS}
        )
        out["percent_time"] = None
        out["dynamicity_um_min"] = None
        dyn["n_segments"] = 0
        out["dynamics"] = dyn
        return out

    seg = segments.copy()
    # The metadata was read into ``attrs`` above. pandas deep-copies a
    # table's attrs into every column, group and slice taken from it, which
    # cost more than the summary itself on a neuron movie; nothing below
    # reads seg.attrs.
    seg.attrs = {}
    seg["kind"] = seg["kind"].astype(str)
    dyn["n_segments"] = int(len(seg))
    # The first and last segment of every track are truncated by the track, not
    # by a transition, so their durations are lower bounds. Rates are unaffected.
    first = seg.groupby("track_id")["segment_index"].transform("min")
    last = seg.groupby("track_id")["segment_index"].transform("max")
    dyn["n_segments_censored"] = int(
        ((seg["segment_index"] == first) | (seg["segment_index"] == last)).sum()
    )
    dyn["n_segments_complete"] = int(len(seg)) - dyn["n_segments_censored"]

    growth = seg[seg["kind"] == "growth"]
    shrink = seg[seg["kind"] == "shrink"]
    pause = seg[seg["kind"] == "pause"]

    # Rates come from segments with at least the track minimum of real
    # detections. A shorter piece exists only inside a longer track, and the
    # displacement floor lets it be growth only when it is fast (0.5 µm over
    # two intervals is 15 µm/min at 1 s frames), so counting it adds a
    # truncated, fast sample. The pieces stay in classification, percent time
    # and exposure. docs/SCIENCE.md §2.8 gives the measurement.
    n_min_rate, n_min_rate_source = _resolve_rate_min_observations(
        attrs, min_track_length_frames, min_rate_observations
    )
    g_obs = segment_observations(growth, points)
    g_ok = g_obs >= n_min_rate
    # The population goes into the caller's segment table, one
    # true/false per segment, so no surface re-derives it.
    counts = np.zeros(len(segments), dtype=bool)
    counts[np.flatnonzero(seg["kind"].to_numpy() == "growth")] = g_ok
    segments[COUNTS_FOR_GROWTH_RATE] = counts
    comet_speed = bool(comet_mode)
    g_speed = growth_segment_speeds(growth, points, calib, comet_mode=comet_speed)
    g_dur = growth["duration_s"].to_numpy(dtype=float)
    g_len = np.abs(growth["length_um"].to_numpy(dtype=float))
    counted = growth[g_ok]
    out["growth_rate_um_min"] = _stat_block(
        g_speed[g_ok],
        int(counted["track_id"].nunique()) if len(counted) else 0,
    )
    short_v = g_speed[~g_ok]
    short_v = short_v[np.isfinite(short_v)]
    ok_t = float(np.nansum(g_dur[g_ok]))
    dyn["growth_rate"] = {
        "basis": "per_growth_episode",
        "headline": "median over growth segments with at least min_observations real detections",
        "segment_speed": GROWTH_SPEED_BASIS,
        "min_observations": int(n_min_rate),
        "min_observations_source": n_min_rate_source,
        "n_segments_counted": int(g_ok.sum()),
        "n_short_segments_excluded": int((~g_ok).sum()),
        "short_segments_median_um_min": (
            float(np.median(short_v)) if short_v.size else None
        ),
        "all_segments_median_um_min": (
            float(np.median(g_speed[np.isfinite(g_speed)]))
            if np.isfinite(g_speed).any()
            else None
        ),
        # Per unit of growth time, beside the per-episode headline. They differ
        # when speed changes with episode length, which real comets show.
        "time_weighted_median_um_min": _weighted_median(g_speed[g_ok], g_dur[g_ok]),
        "pooled_um_min": (
            float(np.nansum(g_len[g_ok])) / (ok_t / 60.0) if ok_t > 0 else None
        ),
    }
    if comet_mode:
        out["shrink_rate_um_min"] = None
    else:
        s_ok = segment_observations(shrink, points) >= n_min_rate
        s_counted = shrink[s_ok]
        out["shrink_rate_um_min"] = _stat_block(
            np.abs(shrink["speed_um_min"].to_numpy(dtype=float))[s_ok],
            int(s_counted["track_id"].nunique()) if len(s_counted) else 0,
        )
        dyn["growth_rate"]["n_short_shrink_segments_excluded"] = int((~s_ok).sum())

    t_growth_min = float(growth["duration_s"].sum()) / 60.0
    t_shrink_min = float(shrink["duration_s"].sum()) / 60.0
    t_pause_min = float(pause["duration_s"].sum()) / 60.0
    t_total_min = t_growth_min + t_shrink_min + t_pause_min
    len_growth_um = float(np.abs(growth["length_um"].to_numpy(dtype=float)).sum())
    len_shrink_um = float(np.abs(shrink["length_um"].to_numpy(dtype=float)).sum())

    all_pause = bool(len(pause) and not len(growth) and not len(shrink))
    if all_pause:
        # In comet mode a fitted backward interval is stored as a pause, but
        # the classifier resolved its motion and percent_time leaves it out as
        # a likely mislink. The gate judges the pauses percent_time reports, so
        # it sees forward pauses only, and not the motion of backward
        # intervals. With no forward pause there is nothing it reports; the
        # gate then reads every pause, as before.
        if comet_mode and "backward" in pause.columns:
            is_backward = pause["backward"].fillna(False).to_numpy(dtype=bool)
        else:
            is_backward = np.zeros(len(pause), dtype=bool)
        if is_backward.any() and not is_backward.all():
            phase_observability = _pause_only_observability(
                points, pause[~is_backward], calib, attrs, backward=pause[is_backward]
            )
        else:
            phase_observability = _pause_only_observability(
                points, pause, calib, attrs
            )
    else:
        phase_observability = {
            "status": "directional_phase_resolved",
            "reason": "at_least_one_growth_or_shrink_phase",
            "quantities_observable": True,
            "note": (
                "Percent time is the operational segmentation partition; it "
                "does not prove the absence of sub-threshold motion inside "
                "segments classified as pause."
            ),
        }
    dyn["phase_observability"] = phase_observability

    dyn["time_growth_min"] = t_growth_min
    dyn["time_pause_min"] = t_pause_min
    dyn["time_shrink_min"] = None if comet_mode else t_shrink_min
    dyn["time_total_min"] = t_total_min
    dyn["length_grown_um"] = len_growth_um
    dyn["length_shrunk_um"] = None if comet_mode else len_shrink_um

    # The permissive convention counts the raw phase sequence (see
    # _transitions). Comet mode reads only the terminal phases from this call,
    # and it keeps the reading it had whatever the convention.
    tr = _transitions(
        seg,
        strict=strict_transitions,
        bridge_pauses=bridge_pauses,
        count_raw=not strict_transitions and not comet_mode,
    )
    n_cat, n_res = tr["n_catastrophe"], tr["n_rescue"]
    end_growth, end_shrink = tr["end_growth"], tr["end_shrink"]
    end_backward = tr["end_backward"]
    if comet_mode:
        # The matrix names biological states. A comet emits no shrink segment
        # and its `pause` is a slow, ambiguous or backward visible state, so
        # the shrink row and column would be zeros for quantities that cannot
        # be observed, and a backward (likely mislinked) interval would be
        # counted as growth->pause. Unobservable means null, never 0. The
        # motion-class changes stay available under a non-biological name.
        out["transition_counts"] = None
        dyn["transition_pairs"] = None
        dyn["transition_matrix"] = None
        dyn["transition_matrix_bridged"] = None
        dyn["comet_motion_class_transitions"] = _comet_motion_class_transitions(
            seg
        )
    else:
        out["transition_counts"] = tr["matrix"]  # contract: top level, rows = FROM
        dyn["transition_pairs"] = tr["pairs"]
        dyn["transition_matrix"] = tr["matrix"]
        dyn["transition_matrix_bridged"] = tr["matrix_bridged"]
    dyn["strict_transitions"] = tr["strict"]
    dyn["bridge_pauses"] = tr["bridge_pauses"]
    dyn["transition_convention"] = (
        "not observable from comets: transition_counts is null; "
        "comet_motion_class_transitions counts changes between forward, slow "
        "and backward comet motion, which are not biological phases"
        if comet_mode
        else "catastrophe = growth->shrink, rescue = shrink->growth"
        if strict_transitions
        else (
            "catastrophe = any entry into shrink from growth or pause, per "
            "minute of growth or pause; rescue = any exit from shrink to growth "
            "or pause, per minute of shrink; both counted on the "
            + (
                "raw phase sequence, without pause bridging"
                if tr["counted_on"] == "raw"
                else "bridged phase sequence"
            )
        )
    )

    # Pause bridging changes transition classification only. The canonical
    # denominator is time classified as growth, never growth + pause; otherwise
    # the value labelled "per minute of growth" would depend on pause exposure.
    # Report bridged and backward pause time separately so the counting
    # convention remains auditable without diluting the growth-only exposure.
    t_bridged_min = float(tr["bridged_pause_s"]) / 60.0
    t_backward_min = float(tr["backward_pause_s"]) / 60.0
    t_growth_fcat_min = t_growth_min
    dyn["time_bridged_pause_min"] = t_bridged_min
    dyn["time_backward_comet_min"] = t_backward_min
    dyn["n_tracks_ending_backward_comet"] = len(end_backward)
    dyn["time_growth_for_fcat_min"] = t_growth_fcat_min

    # Acquisition can sample one interval per frame, but this segmenter requires
    # a phase to span `min_phase_intervals` before its slope is admissible.  The
    # latter is therefore the honest ceiling for frequencies reported by this
    # analysis. Keep the acquisition ceiling separately so the two limits are
    # not conflated.
    acquisition_ceiling = 60.0 / dt_s if dt_s > 0 else None
    raw_min_intervals = attrs.get("min_phase_intervals")
    if raw_min_intervals is None and attrs.get("min_segment_frames") is not None:
        try:
            raw_min_intervals = int(attrs["min_segment_frames"]) - 1
        except (TypeError, ValueError, OverflowError):
            raw_min_intervals = None
    try:
        min_phase_intervals = (
            0
            if isinstance(raw_min_intervals, (bool, np.bool_))
            else int(raw_min_intervals)
        )
    except (TypeError, ValueError, OverflowError):
        min_phase_intervals = 0
    if min_phase_intervals < 1 or min_phase_intervals != raw_min_intervals:
        min_phase_intervals = 0
    dyn["min_phase_intervals"] = min_phase_intervals or None
    f_phase_max = (
        60.0 / (dt_s * min_phase_intervals)
        if dt_s > 0 and min_phase_intervals
        else None
    )
    # In comet mode the event is a track ending, and a track is counted only
    # if it reaches the track minimum: `min_track_frames` real detections in
    # segmentation, and the linker's `min_track_length_frames` when the caller
    # supplies it. That minimum is longer than the phase minimum, so it is
    # the one that caps the observable ending rate.
    min_track_intervals: Optional[int] = None
    if comet_mode:
        track_minima = [
            v
            for v in (
                attrs.get("min_track_frames"),
                attrs.get("min_segment_frames"),
                min_track_length_frames,
            )
            if isinstance(v, (int, np.integer)) and not isinstance(v, (bool, np.bool_))
        ]
        if track_minima and max(int(v) for v in track_minima) >= 2:
            min_track_intervals = max(int(v) for v in track_minima) - 1
        if min_phase_intervals and (
            min_track_intervals is None or min_track_intervals < min_phase_intervals
        ):
            min_track_intervals = min_phase_intervals
    if comet_mode and min_track_intervals and dt_s > 0:
        f_max: Optional[float] = 60.0 / (dt_s * min_track_intervals)
        f_max_basis = "comet_track_minimum"
    else:
        f_max = f_phase_max
        f_max_basis = "phase_minimum" if f_phase_max is not None else None
    dyn["min_track_intervals"] = min_track_intervals
    dyn["f_cat_acquisition_ceiling_per_min"] = acquisition_ceiling
    dyn["f_cat_phase_ceiling_per_min"] = f_phase_max
    dyn["f_cat_max_observable_per_min"] = f_max
    dyn["f_cat_max_observable_basis"] = f_max_basis
    dyn["phase_sampling_resolution"] = _phase_sampling_resolution(
        points,
        seg,
        calib,
        attrs,
        min_phase_intervals,
    )

    # ---- censoring, needed by comet mode and reported always
    last_frame: dict[int, int] = {}
    last_pos: dict[int, tuple[float, float]] = {}
    # Per track and per point: would the track, had it ended at this point, be
    # read as leaving the region? Velocity is the displacement per frame from
    # the previous point (a gap fill lies on the straight line between its
    # detections, so it does not change that velocity).
    region_exit: dict[
        int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]
    ] = {}
    if points is not None and len(points):
        p = points.sort_values(["track_id", "frame"], kind="stable")
        region_tracks: list[tuple[int, np.ndarray, np.ndarray, np.ndarray]] = []
        for tid, g in p.groupby("track_id", sort=True):
            last_frame[int(tid)] = int(g["frame"].iloc[-1])
            last_pos[int(tid)] = (
                float(g["y_px"].iloc[-1]),
                float(g["x_px"].iloc[-1]),
            )
            if region is not None:
                region_tracks.append(
                    (
                        int(tid),
                        g["frame"].to_numpy(dtype=np.int64),
                        g["y_px"].to_numpy(dtype=float),
                        g["x_px"].to_numpy(dtype=float),
                    )
                )
        if region_tracks:
            ys = np.concatenate([t[2] for t in region_tracks])
            xs = np.concatenate([t[3] for t in region_tracks])
            vys, vxs = [], []
            for _tid, frames_t, y_t, x_t in region_tracks:
                step = np.diff(frames_t).astype(float)
                with np.errstate(divide="ignore", invalid="ignore"):
                    vys.append(np.concatenate(([np.nan], np.diff(y_t) / step)))
                    vxs.append(np.concatenate(([np.nan], np.diff(x_t) / step)))
            exits = region.left_region_mask(
                ys, xs, np.concatenate(vys), np.concatenate(vxs)
            )
            start = 0
            for tid, frames_t, y_t, x_t in region_tracks:
                region_exit[tid] = (
                    frames_t,
                    exits[start:start + len(frames_t)],
                    y_t,
                    x_t,
                )
                start += len(frames_t)

    # A track last seen inside the gap-closing window before the last frame
    # could have reappeared after the movie ended and still been linked, so
    # its ending was not observed. Censor it like a track seen in the last
    # frame. The window comes from the caller, else from the segmentation's
    # own internal-gap bound, else it is 0 (the last frame only).
    if max_gap_frames is not None:
        end_window_frames = int(max_gap_frames)
        end_window_source = "argument"
    else:
        raw_gap = attrs.get("max_internal_gap_frames")
        if (
            isinstance(raw_gap, (int, float, np.integer, np.floating))
            and not isinstance(raw_gap, (bool, np.bool_))
            and math.isfinite(float(raw_gap))
            and float(raw_gap) >= 0
            and float(raw_gap) == int(raw_gap)
        ):
            end_window_frames = int(raw_gap)
            end_window_source = "segment_metadata_max_internal_gap_frames"
        else:
            end_window_frames = 0
            end_window_source = "unknown_last_frame_only"
    end_cutoff = (
        None if n_frames is None else int(n_frames) - 1 - end_window_frames
    )

    def _at_movie_end(tid: int) -> bool:
        return end_cutoff is not None and last_frame.get(tid, -1) >= end_cutoff

    def _at_border(tid: int) -> bool:
        if shape_yx is None or tid not in last_pos:
            return False
        y, x = last_pos[tid]
        h, w = shape_yx
        return bool(
            y <= border_px
            or x <= border_px
            or y >= h - 1 - border_px
            or x >= w - 1 - border_px
        )

    def _at_region_boundary(tid: int) -> bool:
        # A comet that leaves the analysed region is still growing; its track
        # ends because the analysis stopped looking, not because it vanished.
        if region is None or tid not in region_exit:
            return False
        return bool(region_exit[tid][1][-1])

    # Termination breakdown for interpreting the apparent rate.
    censoring_known = n_frames is not None
    if censoring_known:
        term: dict[str, Optional[int]] = {
            "movie_end": sum(1 for t in end_growth if _at_movie_end(t)),
            "border": sum(
                1 for t in end_growth if not _at_movie_end(t) and _at_border(t)
            ),
        }
        if region is not None:
            # Precedence: movie end, then field edge, then region boundary.
            term["region_boundary"] = sum(
                1
                for t in end_growth
                if not _at_movie_end(t)
                and not _at_border(t)
                and _at_region_boundary(t)
            )
        term["interior_cause_unknown"] = sum(
            1
            for t in end_growth
            if not _at_movie_end(t)
            and not _at_border(t)
            and not _at_region_boundary(t)
        )
    else:
        # Without the movie length a terminal observed point cannot be separated
        # from an unexplained early disappearance. Counting every ending as an
        # event silently treats right-censored tracks as catastrophes.
        term = {
            "movie_end": None,
            "border": None,
            "interior_cause_unknown": None,
        }
        if region is not None:
            term = {
                "movie_end": None,
                "border": None,
                "region_boundary": None,
                "interior_cause_unknown": None,
            }

    # Censoring the endings near the region boundary is half of the rule. A
    # comet growing through that band could not have produced a counted event
    # there, so the growth time and length it spends there are not exposure
    # either: they leave the denominators of the comet termination rates. This
    # is the risk set of survival analysis. Without it, every true catastrophe
    # in the band is removed from the numerator while its growth time stays in
    # the denominator, and the estimate falls with the region's
    # perimeter-to-area ratio, so differently sized regions disagree.
    #
    # The same risk-set rule applies at the end of the movie: an ending after
    # the cutoff is censored, so growth after the cutoff is not exposure for
    # the termination estimates either. Without this, censoring those endings
    # would bias `upper` down by the window's share of the growth time.
    #
    # Both are counted per growth segment in whole frame intervals. Band
    # intervals are clipped at the cutoff, so no interval leaves twice, and the
    # kept exposure is summed from the kept intervals rather than subtracted,
    # so a fully censored segment leaves exactly zero.
    len_growth_fcat_um = len_growth_um
    band_time_min: Optional[float] = None
    band_length_um: Optional[float] = None
    trim_end_window = bool(
        comet_mode and end_cutoff is not None and end_window_frames > 0
    )
    band_active = bool(region is not None and comet_mode and region_exit)
    window_time_min = 0.0
    window_length_um = 0.0
    if band_active or trim_end_window:
        band_t = band_l = kept_t = kept_l = 0.0
        for row in growth.itertuples(index=False):
            first, last = int(row.start_frame), int(row.end_frame)
            span = last - first
            duration = float(row.duration_s)
            length = abs(float(row.length_um))
            duration_ok = math.isfinite(duration)
            length_ok = math.isfinite(length)
            if span <= 0:
                kept_t += duration / 60.0 if duration_ok else 0.0
                kept_l += length if length_ok else 0.0
                continue
            window_frames = (
                max(0, last - max(first, int(end_cutoff))) if trim_end_window else 0
            )
            band_frames = 0
            entry = region_exit.get(int(row.track_id)) if band_active else None
            if entry is not None:
                frames_t, exits_t, ys, xs = entry
                # Interval (k-1, k) is censored exposure when an ending at k
                # would have been read as a region exit and not as a field-edge
                # ending, which the field-edge rule counts in `upper` instead.
                idx = np.flatnonzero((frames_t >= first) & (frames_t <= last))
                for k in idx[1:] if idx.size >= 2 else ():
                    if not exits_t[k]:
                        continue
                    if shape_yx is not None and (
                        ys[k] <= border_px
                        or xs[k] <= border_px
                        or ys[k] >= shape_yx[0] - 1 - border_px
                        or xs[k] >= shape_yx[1] - 1 - border_px
                    ):
                        continue
                    hi = int(frames_t[k])
                    if trim_end_window:
                        hi = min(hi, int(end_cutoff))
                    band_frames += max(0, hi - int(frames_t[k - 1]))
            band_frames = min(band_frames, span)
            window_frames = min(window_frames, span - band_frames)
            kept_frames = span - band_frames - window_frames
            if duration_ok:
                band_t += duration * band_frames / span / 60.0
                window_time_min += duration * window_frames / span / 60.0
                kept_t += duration * kept_frames / span / 60.0
            if length_ok:
                band_l += length * band_frames / span
                window_length_um += length * window_frames / span
                kept_l += length * kept_frames / span
        t_growth_fcat_min = kept_t
        len_growth_fcat_um = kept_l
        dyn["time_growth_for_fcat_min"] = t_growth_fcat_min
        if band_active:
            band_time_min = band_t
            band_length_um = band_l
            dyn["time_growth_region_boundary_band_min"] = band_time_min
            dyn["length_grown_region_boundary_band_um"] = band_length_um
    if comet_mode and end_cutoff is not None:
        dyn["time_growth_movie_end_window_min"] = window_time_min
        dyn["length_grown_movie_end_window_um"] = window_length_um

    # ---- comet event rate: the risk set (docs/SCIENCE.md §2.8).
    # A comet is kept only once its track reaches the track minimum, so the
    # intervals before its n-th detection are time in which it could not have
    # ended and been counted. Counting them as exposure biases a constant
    # hazard low (12% at 2 s frames, 41% at 10 s). The at-risk intervals are
    # the growth intervals after that detection (growth only, as the rate is
    # per minute of growth), outside the movie-end window and the region band;
    # for the estimate that censors field-edge endings, also outside the
    # field-edge band. Each counted ending adds the interval in which it
    # ended. Under a constant hazard each at-risk interval ends the comet with
    # probability h, so h = endings / intervals and the rate is -ln(1-h)/dt.
    risk: Optional[dict[str, Any]] = None
    if comet_mode and censoring_known:
        n_min_event = (
            int(min_track_intervals) + 1 if min_track_intervals else int(n_min_rate)
        )
        real_by_track = _real_frames_by_track(points)
        qual = {
            tid: int(f[n_min_event - 1])
            for tid, f in real_by_track.items()
            if f.size >= n_min_event
        }
        # Positions and region exits at real detections only. An interval
        # starting inside a gap is judged at the latest real detection before
        # it, the point an ending there would be classified by, so the result
        # does not depend on whether interpolated rows are present.
        real_pos: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
        if points is not None and len(points):
            p_real = points
            if "gap" in p_real.columns:
                p_real = p_real[~p_real["gap"].fillna(False).astype(bool)]
            for tid, g in p_real.groupby("track_id", sort=True):
                g = g.sort_values("frame", kind="stable")
                f_t = g["frame"].to_numpy(dtype=np.int64)
                exit_t = np.zeros(f_t.size, dtype=bool)
                if band_active and int(tid) in region_exit:
                    frames_all, exits_all, _ys, _xs = region_exit[int(tid)]
                    lookup = {int(f): bool(e) for f, e in zip(frames_all, exits_all)}
                    exit_t = np.array([lookup.get(int(f), False) for f in f_t], dtype=bool)
                real_pos[int(tid)] = (
                    f_t,
                    g["y_px"].to_numpy(dtype=float),
                    g["x_px"].to_numpy(dtype=float),
                    exit_t,
                )

        def _latest_real(tid: int, frame: int) -> Optional[int]:
            entry = real_pos.get(tid)
            if entry is None:
                return None
            i = int(np.searchsorted(entry[0], frame, side="right")) - 1
            return i if i >= 0 else None

        def _region_exit_at(tid: int, frame: int) -> bool:
            i = _latest_real(tid, frame)
            return bool(real_pos[tid][3][i]) if i is not None else False

        def _edge_point(tid: int, frame: int) -> bool:
            if shape_yx is None:
                return False
            i = _latest_real(tid, frame)
            if i is None:
                return False
            y, x = float(real_pos[tid][1][i]), float(real_pos[tid][2][i])
            h_px, w_px = shape_yx
            return bool(
                y <= border_px
                or x <= border_px
                or y >= h_px - 1 - border_px
                or x >= w_px - 1 - border_px
            )

        forward_rows: list[tuple[int, int, int, float]] = []
        # The rows a per-track walk visits (tracks in id order, rows in table
        # order), read from whole columns for plain numeric ids: one
        # itertuples per track built a namedtuple class per track and
        # dominated the summary's time. Other id dtypes keep the groupby.
        if _plain_numeric(seg["track_id"]):
            keyed = seg.loc[seg["track_id"].notna()]
            order = np.argsort(keyed["track_id"].to_numpy(), kind="stable")
            walk = zip(
                keyed["track_id"].to_numpy()[order],
                keyed["kind"].to_numpy()[order],
                keyed["start_frame"].to_numpy()[order],
                keyed["end_frame"].to_numpy()[order],
                keyed["length_um"].to_numpy()[order],
            )
        else:
            walk = (
                (tid, row.kind, row.start_frame, row.end_frame, row.length_um)
                for tid, g in seg.groupby("track_id", sort=True)
                for row in g.itertuples(index=False)
            )
        for tid, kind, start, end, length in walk:
            if str(kind) == "growth":
                forward_rows.append(
                    (
                        int(tid),
                        int(start),
                        int(end),
                        abs(float(length)) if math.isfinite(float(length)) else 0.0,
                    )
                )
        i_up = i_ex = 0
        l_up = l_ex = 0.0
        for tid, a, b, length in forward_rows:
            span = b - a
            q = qual.get(tid)
            if span <= 0 or q is None:
                continue
            per_interval = length / span
            for k in range(max(a, q), b):
                if trim_end_window and k >= int(end_cutoff):
                    break
                # Interval (k, k+1) is the trial for an ending after frame k,
                # so it is classified by the point at k, the last place the
                # comet would have been seen: an ending there is censored when
                # k is a region exit (and, for the estimate that censors them,
                # when k lies in the field-edge band).
                edge = _edge_point(tid, k)
                if band_active and _region_exit_at(tid, k) and not edge:
                    continue
                i_up += 1
                l_up += per_interval
                if edge:
                    continue
                i_ex += 1
                l_ex += per_interval
        ev_ex = [
            t
            for t in end_growth
            if not _at_movie_end(t)
            and not _at_border(t)
            and not _at_region_boundary(t)
        ]
        ev_border = [t for t in end_growth if not _at_movie_end(t) and _at_border(t)]
        n_ev_ex = sum(1 for t in ev_ex if t in qual)
        n_ev_up = n_ev_ex + sum(1 for t in ev_border if t in qual)
        risk = {
            "estimator": "left_truncated_discrete_constant_hazard",
            "qualifying_detections": int(n_min_event),
            "n_tracks_qualified": int(len(qual)),
            "n_events_upper": int(n_ev_up),
            "n_events_excluding_border": int(n_ev_ex),
            "n_events_before_qualifying": int(
                len(ev_ex) + len(ev_border) - n_ev_up
            ),
            "intervals_at_risk_upper": int(i_up + n_ev_up),
            "intervals_at_risk_excluding_border": int(i_ex + n_ev_ex),
            "exposure_at_risk_min": (i_up + n_ev_up) * dt_s / 60.0,
            "exposure_at_risk_excluding_border_min": (i_ex + n_ev_ex) * dt_s / 60.0,
            "length_at_risk_um": l_up,
            "length_at_risk_excluding_border_um": l_ex,
            "_survived_upper": i_up,
            "_survived_excluding_border": i_ex,
        }

    def _hazard_per_min(n: Optional[int], intervals: int) -> Optional[float]:
        if n is None or intervals <= 0 or dt_s <= 0:
            return None
        h = float(n) / float(intervals)
        if h >= 1.0:
            return None
        return -math.log1p(-h) / dt_s * 60.0

    if comet_mode:
        # Two operational estimates are reported instead of a point estimate.
        #
        #   upper = every unexplained disappearance
        #   lower = disappearances followed by a reappearance behind the
        #           vanishing point
        #
        # The field names are retained by the v1 contract, but neither estimate
        # is a guaranteed bound. Their errors depend on acquisition and tracking
        # conditions, so `point` stays null.
        n_upper = (
            int(term["interior_cause_unknown"]) + int(term["border"])
            if censoring_known
            else None
        )
        n_lower = _metadata_nonnegative_count(attrs, "n_backward_gaps")
        n_forward = _metadata_nonnegative_count(attrs, "n_forward_gaps")
        n_events = int(term["interior_cause_unknown"]) if censoring_known else None
        n_events_incl_border = n_upper
        dyn["catastrophe"] = {
            "basis": "comet_track_termination",
            "n_events": n_events,
            "n_events_upper": n_upper,
            "n_events_lower": n_lower,
            "n_unexplained_terminations": n_upper,
            "n_backgap_linked_reappearances": n_lower,
            "n_events_incl_border": n_events_incl_border,
            "n_backward_gaps": n_lower,
            "n_forward_gaps": n_forward,
            "n_tracks_ending_in_growth": len(end_growth),
            "n_tracks_ending_in_backward_comet_motion": len(end_backward),
            "n_censored": (
                len(end_growth) - int(n_events) if n_events is not None else None
            ),
            "movie_end_censoring_known": censoring_known,
            "movie_end_window_frames": end_window_frames,
            "movie_end_window_source": end_window_source,
            "terminations": term,
            "growth_time_min": t_growth_fcat_min,
            "growth_length_um": len_growth_fcat_um,
            # `lower` counts backward gaps, mid-track events in tracks that go
            # on, so no ending is censored and its exposure is all growth.
            "growth_time_lower_min": t_growth_min,
            "growth_length_lower_um": len_growth_um,
            "note": (
                "Apparent comet-disappearance rate, not a bound on catastrophe "
                "frequency. A track can end at catastrophe or pause, on focal-plane "
                "loss, photobleaching, threshold loss, a comet crossing, or tracking "
                "failure. Tracks alive at the last frame contribute growth time but "
                "no event. A track last seen within movie_end_window_frames of the "
                "last frame is censored too, because a reappearance after the end "
                "could still have been linked, and growth after that point leaves "
                "the termination denominators. Terminal shortening without a later "
                "comet is not observed. A track ending in a fitted backward comet interval is "
                "diagnosed as likely mislinked and excluded rather than relabelled "
                "as a growth termination. The upper and lower names are retained by "
                "the v1 contract "
                "for two operational estimates; neither guarantees coverage. Inspect "
                "n_events_upper, n_events_lower and terminations here. Use "
                "bracket_covers_truth and bracket_width_ratio from validate.score on "
                "matching synthetic data, and use calibration_ratio only when it was "
                "measured with matching acquisition and tracker settings. If "
                "movie_end_censoring_known is false, termination-based estimates "
                "are null because n_frames was not supplied."
            ),
        }
        dyn["rescue"] = {
            "basis": "not_observable_from_comets",
            "n_events": None,
            "shrink_time_min": None,
        }
    else:
        n_events = n_cat
        n_events_incl_border = n_cat
        n_upper = n_cat
        n_lower = n_cat
        dyn["catastrophe"] = {
            "basis": (
                "growth_to_shrink_transition"
                if strict_transitions
                else "any_entry_into_shrink"
            ),
            "n_events": n_cat,
            "n_events_incl_border": n_cat,
            "n_tracks_ending_in_growth_censored": len(end_growth),
            "movie_end_window_frames": end_window_frames,
            "movie_end_window_source": end_window_source,
            "terminations": term,
            "growth_time_min": t_growth_fcat_min,
            "growth_length_um": len_growth_um,
            "note": (
                (
                    "A track still growing when it ends contributes its "
                    "observed growth time to the denominator and no event to "
                    "the numerator. "
                    if strict_transitions
                    else "A track still growing or paused when it ends "
                    "contributes that observed time to the denominator and no "
                    "event to the numerator. "
                )
                + "Keeping that censored exposure is required. Under a "
                "constant hazard with censoring independent of the event, "
                "events over exposure is the usual maximum-likelihood "
                "estimator and is consistent, and censoring does not imply a "
                "downward bias. It is not unbiased in a small sample: n >= 2 "
                "fully observed episodes give n/(n-1) times the rate on average. "
                "Informative censoring, or a hazard that depends on phase age, "
                "can bias it in either direction."
            ),
        }
        if not strict_transitions:
            # Permissive events enter shrinkage from growth or from pause, so
            # their exposure is growth plus pause time. Dividing them by
            # growth time alone mixes two source states and can exceed the
            # analysis ceiling. They are counted on the raw phase sequence, so
            # every pause minute in the denominator could be the source of a
            # counted entry, and each source label names the phase the track
            # was in just before shrinking.
            n_from = tr["n_catastrophe_from"]
            dyn["catastrophe"]["n_events_from_growth"] = int(n_from.get("growth", 0))
            dyn["catastrophe"]["n_events_from_pause"] = int(n_from.get("pause", 0))
            dyn["catastrophe"]["pause_time_min"] = t_pause_min
            dyn["catastrophe"]["exposure_time_min"] = t_growth_fcat_min + t_pause_min
        dyn["rescue"] = {
            "basis": (
                "shrink_to_growth_transition"
                if strict_transitions
                else "any_exit_from_shrink"
            ),
            "n_events": n_res,
            "n_tracks_ending_in_shrink_censored": len(end_shrink),
            "shrink_time_min": t_shrink_min,
            "convention": (
                "shrink->growth transitions per minute of shrink"
                if strict_transitions
                else (
                    "exits from shrink (to growth or pause) per minute of "
                    "shrink, counted on the raw phase sequence"
                )
            ),
        }

    if region is not None:
        dyn["catastrophe"]["region_boundary_rule"] = (
            "Analysis was restricted to a region of interest. A growth-ending "
            f"track whose last point lies within {region.boundary_px:g} px of the "
            "region boundary, or whose final observed velocity carries it out of "
            f"the region within {region.exit_extrapolation_frames} frame(s), is "
            "counted under terminations.region_boundary and treated as censored: "
            "it is in neither catastrophe estimate, because the comet was still "
            "growing when it left the analysed area. In comet mode the growth "
            "time and length spent where an ending would have been censored "
            "(time_growth_region_boundary_band_min) are removed from the "
            "denominators of the termination estimates too, so they describe "
            "the region's interior at the same exposure their numerator could "
            "observe. The lower estimate counts backward gaps, mid-track events "
            "in tracks that go on, so it keeps all growth time and length "
            "(growth_time_lower_min, growth_length_lower_um). If the boundary "
            "follows a cell edge, catastrophes there are cortex-enriched: the "
            "termination estimates leave them out with the band and describe "
            "the interior, while the lower estimate counts backward gaps in the "
            "band and describes the whole region."
        )

    def _per_min(n: Optional[int]) -> Optional[float]:
        if n is None or t_growth_fcat_min <= 0:
            return None
        return float(n) / t_growth_fcat_min

    def _per_um(n: Optional[int]) -> Optional[float]:
        if n is None or len_growth_fcat_um <= 0:
            return None
        return float(n) / len_growth_fcat_um

    # Backward gaps are mid-track events: the track goes on, so the reason for
    # censoring endings near a region boundary does not apply to them, and
    # their exposure is all growth. Without a region the two denominators are
    # the same.
    def _lower_per_min(n: Optional[int]) -> Optional[float]:
        if n is None or t_growth_min <= 0:
            return None
        return float(n) / t_growth_min

    def _lower_per_um(n: Optional[int]) -> Optional[float]:
        if n is None or len_growth_um <= 0:
            return None
        return float(n) / len_growth_um

    # The contract's two-estimate form. `point` is null in comet mode because
    # neither operational estimate identifies catastrophe specifically and their
    # errors depend on acquisition and tracking conditions.
    out["catastrophe_freq_per_min"] = {
        "upper": _per_min(n_upper),
        "lower": _lower_per_min(n_lower) if comet_mode else _per_min(n_lower),
        # Canonical operational names for comet data. ``upper``/``lower`` are
        # retained as v1 aliases, but are not mathematical bounds and can be
        # inverted because the two estimators count different populations.
        **(
            {
                "unexplained_termination_rate": _per_min(n_upper),
                "backgap_linked_reappearance_rate": _lower_per_min(n_lower),
            }
            if comet_mode
            else {}
        ),
        "point": None if comet_mode else _per_min(n_cat),
        "excluding_border_terminations": _per_min(term["interior_cause_unknown"])
        if comet_mode
        else _per_min(n_cat),
        "calibration_ratio": calibration_ratio,
        "convention": "per minute of growth",
    }
    out["catastrophe_freq_per_um"] = {
        "upper": _per_um(n_upper),
        "lower": _lower_per_um(n_lower) if comet_mode else _per_um(n_lower),
        **(
            {
                "unexplained_termination_rate": _per_um(n_upper),
                "backgap_linked_reappearance_rate": _lower_per_um(n_lower),
            }
            if comet_mode
            else {}
        ),
    }
    if comet_mode:
        # The legacy events-over-all-growth-time figures, kept for comparison.
        dyn["catastrophe"]["events_over_all_growth_time"] = {
            "upper_per_min": out["catastrophe_freq_per_min"]["upper"],
            "excluding_border_per_min": out["catastrophe_freq_per_min"][
                "excluding_border_terminations"
            ],
            "growth_time_min": t_growth_fcat_min,
            "note": (
                "Counts the intervals before a track reached the track minimum "
                "as exposure, in which no counted ending was possible; low by "
                "about 12% at 2 s frames and 41% at 10 s under a constant "
                "hazard. Not the reported rate."
            ),
        }
    if comet_mode and risk is not None:
        i_up_total = int(risk["intervals_at_risk_upper"])
        i_ex_total = int(risk["intervals_at_risk_excluding_border"])
        up_rate = _hazard_per_min(risk["n_events_upper"], i_up_total)
        ex_rate = _hazard_per_min(risk["n_events_excluding_border"], i_ex_total)
        surv_up = int(risk.pop("_survived_upper"))
        surv_ex = int(risk.pop("_survived_excluding_border"))

        def _to_per_um(rate: Optional[float], survived: int, length: float) -> Optional[float]:
            # Per length grown: the per-minute rate over the pooled speed of
            # the same at-risk intervals.
            if rate is None or survived <= 0 or length <= 0:
                return None
            return rate * (survived * dt_s / 60.0) / length

        up_um = _to_per_um(up_rate, surv_up, float(risk["length_at_risk_um"]))
        ex_um = _to_per_um(
            ex_rate, surv_ex, float(risk["length_at_risk_excluding_border_um"])
        )
        risk["hazard_per_interval_upper"] = (
            risk["n_events_upper"] / i_up_total if i_up_total > 0 else None
        )
        risk["hazard_per_interval_excluding_border"] = (
            risk["n_events_excluding_border"] / i_ex_total if i_ex_total > 0 else None
        )
        risk["note"] = (
            "Exposure is the growth intervals after each track's "
            "qualifying_detections-th detection, outside the movie-end window "
            "and region band, plus one interval per counted ending; the "
            "field-edge band also leaves the estimate that censors field-edge "
            "endings. Rate = -ln(1 - endings / intervals) / frame interval. "
            "Consistent for a constant hazard; a hazard that rises with comet age "
            "reads high, one that falls reads low."
        )
        out["catastrophe_freq_per_min"]["upper"] = up_rate
        out["catastrophe_freq_per_min"]["unexplained_termination_rate"] = up_rate
        out["catastrophe_freq_per_min"]["excluding_border_terminations"] = ex_rate
        out["catastrophe_freq_per_um"]["upper"] = up_um
        out["catastrophe_freq_per_um"]["unexplained_termination_rate"] = up_um
        # growth_time_min, growth_length_um and time_growth_for_fcat_min keep
        # their meaning (growth time outside the movie-end window and region
        # band); the exposure behind the reported rates is risk_set's.
        dyn["catastrophe"]["risk_set"] = risk
    if not comet_mode and not strict_transitions:
        # Permissive convention: entries into shrinkage from growth or pause
        # over growth plus pause time. The per-length form is withheld: a
        # pause-origin event has no growth length behind it, so dividing by
        # length grown would mix exposures again.
        t_exposure_min = t_growth_fcat_min + t_pause_min
        permissive_rate = (
            float(n_cat) / t_exposure_min if t_exposure_min > 0 else None
        )
        out["catastrophe_freq_per_min"].update(
            {
                "upper": permissive_rate,
                "lower": permissive_rate,
                "point": permissive_rate,
                "excluding_border_terminations": permissive_rate,
                "convention": "per minute of growth or pause",
            }
        )
        out["catastrophe_freq_per_um"] = {"upper": None, "lower": None}
        dyn["catastrophe"]["freq_per_um_withheld_reason"] = (
            "strict_transitions is false: entries into shrink from pause have "
            "no growth length as exposure"
        )
    dyn["catastrophe"]["freq_per_min"] = out["catastrophe_freq_per_min"]
    dyn["catastrophe"]["freq_per_um"] = out["catastrophe_freq_per_um"]
    dyn["catastrophe"]["n_tracks"] = int(seg["track_id"].nunique())
    # `upper` counts track terminations and `lower` counts backward gaps, which can occur
    # in tracks that never terminate. With a region in comet mode, the upper rate excludes
    # boundary-band growth from its denominator and the lower rate includes it. Compare the
    # reported rates in each unit. The overall flag is true when either pair is inverted,
    # false when at least one pair can be compared and neither is inverted, and null when
    # neither pair is comparable. `mtrack.qc` uses this to emit
    # `catastrophe_bracket_inverted`.
    def _rate_inverted(block: dict[str, Any]) -> Optional[bool]:
        lo, hi = block.get("lower"), block.get("upper")
        if lo is None or hi is None:
            return None
        return bool(lo > hi)

    inverted_per_min = _rate_inverted(out["catastrophe_freq_per_min"])
    inverted_per_um = _rate_inverted(out["catastrophe_freq_per_um"])
    # With the risk set the comet termination rates have their own exposure,
    # so the pair is compared as reported rates.
    same_denominators = not comet_mode or (
        risk is None
        and t_growth_min == t_growth_fcat_min
        and len_growth_um == len_growth_fcat_um
    )
    if n_lower is None or n_upper is None:
        bracket_inverted: Optional[bool] = None
    elif same_denominators:
        bracket_inverted = bool(n_lower > n_upper)
    elif inverted_per_min or inverted_per_um:
        bracket_inverted = True
    elif inverted_per_min is None and inverted_per_um is None:
        bracket_inverted = None
    else:
        bracket_inverted = False
    dyn["catastrophe"]["bracket_inverted"] = bracket_inverted
    dyn["catastrophe"]["bracket_inverted_per_min"] = inverted_per_min
    dyn["catastrophe"]["bracket_inverted_per_um"] = inverted_per_um
    # Keep the median adjacent as descriptive context. It is not the exact pooled
    # conversion factor for heterogeneous segments; that is
    # length_grown_um / time_growth_min, whose operands are reported above.
    g_block = out.get("growth_rate_um_min") or {}
    dyn["catastrophe"]["growth_rate_median_um_min"] = g_block.get("median")
    _upper = out["catastrophe_freq_per_min"]["upper"]
    # With exponentially distributed phase (or comet) lifetimes at rate f, the
    # share shorter than the minimum duration 1/f_max is 1 - exp(-f/f_max).
    # At the trigger fraction that is 1 - exp(-0.1) = 9.5%: a bias of about a
    # tenth, worth reporting beside the rate, not a rate dominated by sampling.
    dyn["catastrophe"]["near_ceiling_fraction"] = _NEAR_CEILING_FRACTION
    dyn["catastrophe"]["near_ceiling_threshold_per_min"] = (
        _NEAR_CEILING_FRACTION * f_max if f_max is not None else None
    )
    dyn["catastrophe"]["expected_loss_at_near_ceiling_fraction"] = (
        1.0 - math.exp(-_NEAR_CEILING_FRACTION)
    )
    dyn["catastrophe"]["expected_loss_at_upper"] = (
        1.0 - math.exp(-float(_upper) / f_max)
        if f_max is not None and f_max > 0 and _upper is not None
        else None
    )
    dyn["catastrophe"]["near_observable_ceiling"] = (
        bool(_upper > _NEAR_CEILING_FRACTION * f_max)
        if f_max is not None and _upper is not None
        else None
    )
    dyn["catastrophe"]["exceeds_observable_ceiling"] = (
        bool(_upper > f_max)
        if f_max is not None and _upper is not None
        else None
    )

    if comet_mode:
        out["rescue_freq_per_min"] = None
    else:
        out["rescue_freq_per_min"] = (n_res / t_shrink_min) if t_shrink_min > 0 else None
    dyn["rescue"]["freq_per_min"] = out["rescue_freq_per_min"]

    phase_quantities_observable = bool(
        phase_observability["quantities_observable"]
    )
    # A fitted backward comet interval is a likely mislink, not a slow comet
    # state; it is already withheld from transition counting, so withhold it
    # from the phase split too. Its time stays in time_backward_comet_min.
    t_visible_min = t_total_min - t_backward_min if comet_mode else t_total_min

    def _percent(part_min: float, whole_min: float) -> float:
        # Where the part and the whole were summed in different orders (pause
        # minus backward, for one), a share of all or nothing can come out a
        # few ulps either side of 0 or 100. Snap a share within
        # _PERCENT_ROUNDING_POINTS of 0 or 100 to the bound; every other share
        # is 100 * part / whole as computed. A share further outside 0..100,
        # or NaN, comes from impossible durations (negative or infinite) in a
        # hand-edited segment table: it stays in the output, as before, so the
        # reader sees that the input is wrong.
        value = 100.0 * part_min / whole_min
        if abs(value) <= _PERCENT_ROUNDING_POINTS:
            return 0.0
        if abs(value - 100.0) <= _PERCENT_ROUNDING_POINTS:
            return 100.0
        return value

    if t_visible_min > 1e-12 and phase_quantities_observable:
        if comet_mode:
            out["percent_time"] = {
                "growth": _percent(t_growth_min, t_visible_min),
                "pause": _percent(t_pause_min - t_backward_min, t_visible_min),
                "shrink": None,
                "basis": "observed_comet_lifetime",
                "note": (
                    "The denominator is observed comet-lifetime time. EB comets are "
                    "visible during growth, so pauses and shrinkage without a "
                    "detectable comet are absent from the denominator. Report these "
                    "values only as the growth/slow-or-ambiguous-state split "
                    "within tracked comet lifetimes. The v1 key remains `pause` "
                    "for compatibility; it does not prove a paused microtubule. "
                    "They do not measure the fraction of each "
                    "microtubule's lifetime spent in each state. Fitted "
                    "backward comet intervals (likely mislinks) are left out "
                    "of both; see dynamics.time_backward_comet_min."
                ),
            }
        else:
            percent_time = {
                "growth": _percent(t_growth_min, t_total_min),
                "pause": _percent(t_pause_min, t_total_min),
                "shrink": _percent(t_shrink_min, t_total_min),
                "basis": "segmented_track_time",
            }
            if all_pause:
                percent_time["note"] = (
                    "Operational phase fractions under the recorded rate, "
                    "displacement and noise criteria; 100% pause means no "
                    "directional phase was resolved, not proof of biological "
                    "stasis."
                )
            out["percent_time"] = percent_time
    else:
        out["percent_time"] = None

    if comet_mode or t_total_min <= 0 or not phase_quantities_observable:
        out["dynamicity_um_min"] = None
        dyn["dynamicity"] = {
            "value": None,
            "n_tracks": int(seg["track_id"].nunique()),
            "note": (
                "Dynamicity is total tubulin exchange (gained + lost) per unit "
                "time. The lost term is unobservable from EB comets, so it is "
                "not reported."
            )
            if comet_mode
            else (
                "All segments were classified as pause, but the point table or "
                "fitted pause displacement contains motion outside the recorded "
                "noise/displacement floor. Directional phases and exchange are "
                "unresolved, so an exact zero is not reported."
                if not phase_quantities_observable
                else "No segmented time."
            ),
        }
    else:
        val = (len_growth_um + len_shrink_um) / t_total_min
        out["dynamicity_um_min"] = val
        dyn["dynamicity"] = {
            "value": val,
            "n_segments": int(len(seg)),
            "n_tracks": int(seg["track_id"].nunique()),
        }

    out["dynamics"] = dyn
    return out


#: A sustained backward run: a comet interval with negative fitted motion
#: (``backward`` True) spanning at least this many frame intervals ...
BACKWARD_RUN_MIN_FRAMES = 5
#: ... and moving backward faster than this. A comet marks a growing end, so a
#: run like this almost always joins two comets the linker took for one.
BACKWARD_RUN_MIN_SPEED_UM_MIN = 8.0


def backward_run_tracks(segments: Optional[pd.DataFrame]) -> list[int]:
    """Track ids holding a sustained backward run, sorted.

    A run counts when its segment is flagged ``backward`` (comet mode, fitted
    motion significantly negative and at least the minimum displacement), spans
    at least :data:`BACKWARD_RUN_MIN_FRAMES` frame intervals and moves backward
    faster than :data:`BACKWARD_RUN_MIN_SPEED_UM_MIN`. The table labels each
    such segment ``backward``; the result file stores it as ``kind="pause"``
    with ``backward=True``. Nothing is re-measured here: the growth rate, the
    segment counts and the disappearance rate do not read this list.
    """
    if segments is None or len(segments) == 0:
        return []
    needed = {"track_id", "start_frame", "end_frame", "speed_um_min", "backward"}
    if not needed.issubset(segments.columns):
        return []
    backward = segments["backward"].fillna(False).astype(bool)
    speed = pd.to_numeric(segments["speed_um_min"], errors="coerce")
    frames = pd.to_numeric(segments["end_frame"], errors="coerce") - pd.to_numeric(
        segments["start_frame"], errors="coerce"
    )
    hit = (
        backward
        & (speed < -BACKWARD_RUN_MIN_SPEED_UM_MIN)
        & (frames >= BACKWARD_RUN_MIN_FRAMES)
    )
    return sorted({int(t) for t in segments.loc[hit, "track_id"]})


def dynamics_flags(
    segments: pd.DataFrame, summary: Optional[dict[str, Any]] = None
) -> list[Flag]:
    """Deprecated compatibility entry point. Always returns an empty list.

    :func:`mtrack.qc.assess` emits ``segments_from_comets`` using the comet-mode
    setting from ``segment_tracks`` and ``compute_summary``. Use :func:`comet_mode_of`
    to read that setting directly.
    """
    return []


def dynamics_metadata(segments: Optional[pd.DataFrame]) -> dict[str, Any]:
    """The ``mtrack_dynamics`` block :func:`segment_tracks` recorded, as a copy.

    Returns an empty dict when the block is absent — which is not the same as
    "this run used the defaults". pandas ``attrs`` are ephemeral: they are
    dropped by ``pd.DataFrame(seg.to_dict(orient="records"))``, by
    ``to_csv``/``read_csv``, by ``to_json``/``read_json``, by ``concat``, and by
    a document round-trip through :mod:`mtrack.io`, while every segment *value*
    survives. An empty block therefore means "unknown", and callers must treat
    it that way rather than filling in a default — see :func:`compute_summary`,
    which raises instead of guessing ``comet_mode``.
    """
    block = getattr(segments, "attrs", {}) or {}
    return dict(block.get("mtrack_dynamics", {}) or {})


def attach_dynamics_metadata(
    segments: pd.DataFrame, metadata: dict[str, Any]
) -> pd.DataFrame:
    """Re-attach a dynamics metadata block to a segment table, in place.

    The documented way to carry the block across a boundary that drops
    ``attrs``. The durable copy is usually ``result.params["dynamics"]``, which
    :mod:`mtrack.io` writes to and reads back from the v1 document verbatim::

        segments = attach_dynamics_metadata(result.segments,
                                            result.params["dynamics"])

    Raises when ``metadata`` carries no ``comet_mode``, because a block without
    it cannot answer the one question the segment values do not encode.
    """
    if not isinstance(metadata, dict) or "comet_mode" not in metadata:
        raise ValueError(
            "attach_dynamics_metadata needs a metadata dict carrying "
            "'comet_mode'; got "
            f"{sorted(metadata) if isinstance(metadata, dict) else type(metadata).__name__}. "
            "Without it the block cannot restore what was lost, and "
            "compute_summary would still have to raise."
        )
    segments.attrs["mtrack_dynamics"] = dict(metadata)
    return segments


def comet_mode_of(
    segments: pd.DataFrame, summary: Optional[dict[str, Any]] = None
) -> bool:
    """Whether this result came from EB-comet data, read from either carrier.

    ``False`` here means "neither carrier says comet mode", which includes the
    case where both were lost. The trustworthy carrier is
    ``summary["dynamics"]["comet_mode"]``: it is a plain dict, it survives JSON,
    and :func:`compute_summary` now refuses to populate it by guessing. Prefer
    passing ``summary``.
    """
    comet = False
    attrs = getattr(segments, "attrs", {}) or {}
    if attrs.get("mtrack_dynamics", {}).get("comet_mode"):
        comet = True
    if summary and summary.get("dynamics", {}).get("comet_mode"):
        comet = True
    return bool(comet)


def segments_to_nested(segments: pd.DataFrame) -> dict[int, list[dict[str, Any]]]:
    """Regroup the flat segment table into the per-track lists that
    ``mtrack.result.v1`` nests under ``tracks[].segments``."""
    out: dict[int, list[dict[str, Any]]] = {}
    if segments is None or len(segments) == 0:
        return out
    for tid, g in segments.groupby("track_id", sort=True):
        rows = []
        for _, r in g.sort_values("segment_index").iterrows():
            rows.append(
                {
                    "kind": str(r["kind"]),
                    "start_frame": int(r["start_frame"]),
                    "end_frame": int(r["end_frame"]),
                    "speed_um_min": float(r["speed_um_min"]),
                    "length_um": float(r["length_um"]),
                    "duration_s": float(r["duration_s"]),
                    "r2": float(r["r2"]),
                }
            )
        out[int(tid)] = rows
    return out


# --------------------------------------------------------------------------- #
# public: MSD
# --------------------------------------------------------------------------- #


def _track_msd(
    frames: np.ndarray, y_um: np.ndarray, x_um: np.ndarray, max_lag: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Time-averaged MSD of one track, by frame lag.

    All pairs of points separated by ``lag`` frames contribute, so gaps are
    handled without interpolation. Returns ``(lags, msd, counts, sum_sq)`` for
    the lags that actually have data, where ``sum_sq`` is the sum of the
    *squares* of the individual squared displacements. That fourth value exists
    so an ensemble average can recover the spread across pairs: a caller holding
    only the per-track mean has already thrown the within-track variance away,
    and a one-track ensemble would report a spread of exactly zero.
    """
    n = frames.size
    sums = np.zeros(max_lag + 1)
    sq_sums = np.zeros(max_lag + 1)
    cnts = np.zeros(max_lag + 1, dtype=np.int64)
    for i in range(n - 1):
        d = frames[i + 1 :] - frames[i]
        m = d <= max_lag
        if not np.any(m):
            continue
        dl = d[m].astype(np.int64)
        dy = y_um[i + 1 :][m] - y_um[i]
        dx = x_um[i + 1 :][m] - x_um[i]
        sq = dy * dy + dx * dx
        np.add.at(sums, dl, sq)
        np.add.at(sq_sums, dl, sq * sq)
        np.add.at(cnts, dl, 1)
    lags = np.nonzero(cnts[1:])[0] + 1
    if lags.size == 0:
        return (
            lags.astype(float),
            np.zeros(0),
            np.zeros(0, dtype=np.int64),
            np.zeros(0),
        )
    return lags.astype(float), sums[lags] / cnts[lags], cnts[lags], sq_sums[lags]


def _powerlaw_fit(
    lag_s: np.ndarray, msd_um2: np.ndarray
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Fit ``MSD = A * tau^alpha`` by least squares in log-log space.

    Returns ``(alpha, msd_at_1s_um2, r2)``, or ``(None, None, None)`` when fewer
    than three usable lags survive. ``alpha ~ 1`` is diffusive, ``alpha ~ 2``
    ballistic (directed), ``alpha < 1`` sub-diffusive/confined.
    """
    ok = (lag_s > 0) & (msd_um2 > 0) & np.isfinite(msd_um2)
    if int(ok.sum()) < 3:
        return None, None, None
    lx = np.log(lag_s[ok])
    ly = np.log(msd_um2[ok])
    xc = lx - lx.mean()
    yc = ly - ly.mean()
    sxx = float(xc @ xc)
    if sxx <= _EPS:
        return None, None, None
    alpha = float((xc @ yc) / sxx)
    intercept = float(ly.mean() - alpha * lx.mean())
    resid = yc - alpha * xc
    tss = float(yc @ yc)
    r2 = 1.0 - float(resid @ resid) / tss if tss > _EPS else 1.0
    return alpha, float(np.exp(intercept)), r2


def msd(
    points: pd.DataFrame,
    calib: Calibration,
    *,
    max_lag_fraction: float = 0.25,
    max_lag_frames: Optional[int] = None,
    min_points: int = 5,
    exclude_gaps: bool = True,
) -> dict[str, Any]:
    """Mean squared displacement, per track and ensemble-averaged.

    MSD(tau) = < |r(t + tau) - r(t)|^2 >. Physical columns are populated only
    for calibration axes whose provenance is trusted: spatial calibration is
    required for ``msd_um2``/``pair_sd_um2``, temporal calibration for ``lag_s``,
    and both for ``msd_at_1s_um2``. Unknown physical fields are NaN, never values
    computed from :class:`Calibration`'s positive fallbacks. Dimensionless
    exponents and fit quality remain valid in pixel/frame coordinates. The time
    average uses every pair of points separated by the given number of frames,
    so gap-closed tracks need no interpolation.

    A power law ``MSD = A tau^alpha`` is fitted in log-log space. The fitted
    exponent is ``msd_fit_alpha``: about 1 for a random walk, about 2 for
    ballistic (directed) motion. **EB comets move ballistically, so a
    per-track exponent well below ~1.6 is evidence of mislinking or of a
    stationary blob being tracked**, and is the cheapest available check on the
    linking step.

    ``msd_fit_alpha`` is not the ``track_stats.msd_alpha`` contract field.
    That field comes from :func:`mtrack.link.track_statistics`, which fits lags
    up to ``max(3, n_points // 4)`` and needs two displacement pairs per lag;
    :func:`per_track_msd_alpha` returns it. The two agree on a noiseless
    ballistic track (2.0) and can differ by a few tenths on noisy, gapped
    tracks, because they fit different lags.

    Parameters
    ----------
    max_lag_fraction
        Longest lag fitted, as a fraction of the track's frame span, with a
        floor of 3 frames (capped at the span) so every track has three lags to
        fit. Long lags have very few independent pairs and their variance
        dominates the fit. The floor dominates short tracks: a 5-point
        contiguous track fits lags 1 to 3 of its 4-frame span, 75% of it.
    max_lag_frames
        Absolute cap on the lag, applied after ``max_lag_fraction``.
    min_points
        Tracks with fewer real points get ``msd_fit_alpha`` = NaN, matching
        the contract's null below 5 for ``msd_alpha``.
    exclude_gaps
        Drop interpolated points. They lie exactly on a straight line between
        real detections and so bias alpha upward toward 2.

    Returns
    -------
    dict with keys
        ``per_track``
            DataFrame ``track_id, n_points, msd_fit_alpha, msd_at_1s_um2,
            msd_fit_r2, max_lag_frames``.
        ``ensemble``
            DataFrame ``lag_frames, lag_s, msd_um2, pair_sd_um2, n_pairs,
            n_tracks`` — the pair-weighted ensemble average. ``pair_sd_um2`` is
            the sample s.d. (``ddof=1``) of the individual squared displacements
            over the ``n_pairs`` contributing pairs, NaN below two pairs. It
            describes the spread of displacements and is not a standard error:
            pairs within one track overlap in time, so lengthening a track adds
            pairs without adding an independent track. No inferential error bar
            is reported; one needs independent units (tracks at least, and
            cells or experiments for a biological claim) resampled as wholes.
        ``ensemble_alpha``, ``ensemble_msd_at_1s_um2``, ``ensemble_fit_r2``
            Power-law fit of the ensemble curve, or ``None``.
    """
    max_lag_fraction = _finite_control(
        max_lag_fraction, "max_lag_fraction", allow_zero=False
    )
    if max_lag_fraction > 1:
        raise ValueError(
            "max_lag_fraction must be in (0, 1]; "
            f"got {max_lag_fraction!r}"
        )
    if max_lag_frames is not None:
        max_lag_frames = _integer_control(
            max_lag_frames, "max_lag_frames", minimum=1
        )
    min_points = _integer_control(min_points, "min_points", minimum=1)
    exclude_gaps = _boolean_control(exclude_gaps, "exclude_gaps")

    # Match the package-wide per-axis provenance rule. Scale factors cancel
    # from alpha and R^2, so use neutral pixel/frame units internally when an
    # axis is unknown and mask only the physical outputs that require it.
    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, dt_status = _calibration_axis_status(calib)
    known = {"metadata", "user", "provided"}
    spatial_known = px_status in known
    temporal_known = dt_status in known
    px_um = float(calib.pixel_size_um) if spatial_known else 1.0
    dt_s = float(calib.frame_interval_s) if temporal_known else 1.0
    empty_pt = pd.DataFrame(
        {
            "track_id": pd.Series(dtype="int64"),
            "n_points": pd.Series(dtype="int64"),
            "msd_fit_alpha": pd.Series(dtype="float64"),
            "msd_at_1s_um2": pd.Series(dtype="float64"),
            "msd_fit_r2": pd.Series(dtype="float64"),
            "max_lag_frames": pd.Series(dtype="int64"),
        }
    )
    empty_ens = pd.DataFrame(
        {
            "lag_frames": pd.Series(dtype="int64"),
            "lag_s": pd.Series(dtype="float64"),
            "msd_um2": pd.Series(dtype="float64"),
            "pair_sd_um2": pd.Series(dtype="float64"),
            "n_pairs": pd.Series(dtype="int64"),
            "n_tracks": pd.Series(dtype="int64"),
        }
    )
    if points is None or len(points) == 0:
        return {
            "per_track": empty_pt,
            "ensemble": empty_ens,
            "ensemble_alpha": None,
            "ensemble_msd_at_1s_um2": None,
            "ensemble_fit_r2": None,
        }

    _validate_point_table(points)
    df = points
    if exclude_gaps and "gap" in df.columns:
        df = df[~df["gap"].astype(bool)]
    df = df.sort_values(["track_id", "frame"], kind="stable")

    rows: list[dict[str, Any]] = []
    ens_sum: dict[int, float] = {}
    ens_sq: dict[int, float] = {}
    ens_cnt: dict[int, int] = {}
    ens_tracks: dict[int, set[int]] = {}

    for tid, g in df.groupby("track_id", sort=True):
        frames = g["frame"].to_numpy(dtype=np.int64)
        n = frames.size
        y_um = g["y_px"].to_numpy(dtype=float) * px_um
        x_um = g["x_px"].to_numpy(dtype=float) * px_um
        span = int(frames[-1] - frames[0]) if n > 1 else 0
        ml = int(max(3, round(max_lag_fraction * max(span, 1))))
        ml = min(ml, max(1, span))
        if max_lag_frames is not None:
            ml = min(ml, int(max_lag_frames))
        lags, m, c, s2 = _track_msd(frames, y_um, x_um, ml)
        for L, mv, cv, sv in zip(lags.astype(int), m, c, s2):
            ens_sum[L] = ens_sum.get(L, 0.0) + mv * cv
            # The second moment comes from the individual squared displacements,
            # not from the track's mean of them. Accumulating `mv * mv * cv`
            # instead measures only the scatter *between* track means, so it
            # returns zero whenever the tracks agree on average — including the
            # single-track case, where it is always zero however variable the
            # displacements were.
            ens_sq[L] = ens_sq.get(L, 0.0) + sv
            ens_cnt[L] = ens_cnt.get(L, 0) + int(cv)
            ens_tracks.setdefault(L, set()).add(int(tid))
        if n >= min_points and lags.size >= 3:
            alpha, a1, r2 = _powerlaw_fit(lags * dt_s, m)
        else:
            alpha, a1, r2 = None, None, None
        rows.append(
            {
                "track_id": int(tid),
                "n_points": int(n),
                "msd_fit_alpha": alpha if alpha is not None else np.nan,
                "msd_at_1s_um2": (
                    a1
                    if a1 is not None and spatial_known and temporal_known
                    else np.nan
                ),
                "msd_fit_r2": r2 if r2 is not None else np.nan,
                "max_lag_frames": int(ml),
            }
        )

    per_track = pd.DataFrame(rows) if rows else empty_pt
    if len(per_track):
        per_track = per_track.astype(
            {"track_id": "int64", "n_points": "int64", "max_lag_frames": "int64"}
        )

    if ens_cnt:
        L = np.array(sorted(ens_cnt), dtype=np.int64)
        cnt = np.array([ens_cnt[i] for i in L], dtype=np.int64)
        mean = np.array([ens_sum[i] / ens_cnt[i] for i in L])
        # Sample variance of the individual squared displacements; undefined
        # for a single pair.
        var = np.array(
            [
                max(ens_sq[i] - ens_cnt[i] * (ens_sum[i] / ens_cnt[i]) ** 2, 0.0)
                / (ens_cnt[i] - 1)
                if ens_cnt[i] > 1
                else np.nan
                for i in L
            ]
        )
        pair_sd = np.sqrt(var)
        ensemble = pd.DataFrame(
            {
                "lag_frames": L,
                "lag_s": L * dt_s if temporal_known else np.full(L.size, np.nan),
                "msd_um2": mean if spatial_known else np.full(L.size, np.nan),
                "pair_sd_um2": (
                    pair_sd if spatial_known else np.full(L.size, np.nan)
                ),
                "n_pairs": cnt,
                "n_tracks": np.array([len(ens_tracks[i]) for i in L], dtype=np.int64),
            }
        )
        # Fit in whichever positive constant units are available. Alpha and R^2
        # are invariant to those constants; the amplitude at one physical
        # second is publishable only when both axes are calibrated.
        e_alpha, e_a1, e_r2 = _powerlaw_fit(L * dt_s, mean)
        if not (spatial_known and temporal_known):
            e_a1 = None
    else:
        ensemble = empty_ens
        e_alpha = e_a1 = e_r2 = None

    return {
        "per_track": per_track,
        "ensemble": ensemble,
        "ensemble_alpha": e_alpha,
        "ensemble_msd_at_1s_um2": e_a1,
        "ensemble_fit_r2": e_r2,
    }


def per_track_msd_alpha(points: pd.DataFrame, calib: Calibration, **kw: Any) -> pd.Series:
    """``msd_alpha`` indexed by ``track_id``: the value ``track_stats`` holds.

    It calls the same estimator as :func:`mtrack.link.track_statistics`, on
    real detections only: lags up to ``max(3, n_points // 4)`` frames, each
    with at least two displacement pairs. NaN where a track has fewer than
    five real points (the contract's "null if n < 5") or fewer than three
    usable lags. The exponent does not depend on the units, so ``calib`` only
    validates the call. This is not :func:`msd`'s ``msd_fit_alpha``, which
    fits different lags.
    """
    if kw:
        raise ValueError(
            "per_track_msd_alpha takes no options; it returns the track_stats "
            "estimator. Use msd() for a configurable fit; got "
            f"{sorted(kw)!r}"
        )
    from .link import _msd_alpha  # noqa: PLC0415 - link is the field's owner

    if points is None or len(points) == 0:
        return pd.Series(dtype="float64", name="msd_alpha")
    _validate_point_table(points)
    df = points
    if "gap" in df.columns:
        df = df[~df["gap"].astype(bool)]
    df = df.sort_values(["track_id", "frame"], kind="stable")
    ids: list[int] = []
    values: list[float] = []
    for tid, g in df.groupby("track_id", sort=True):
        frames = g["frame"].to_numpy(dtype=np.int64)
        ids.append(int(tid))
        values.append(
            _msd_alpha(
                frames,
                g["y_px"].to_numpy(dtype=float),
                g["x_px"].to_numpy(dtype=float),
                1.0,
            )
            if frames.size >= 5
            else float("nan")
        )
    s = pd.Series(values, index=ids, name="msd_alpha", dtype="float64")
    s.index.name = "track_id"
    return s

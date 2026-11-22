"""Quality control: everything a reviewer needs to decide whether to trust the
numbers.

This module answers one question — *are these results real?* — and answers it in
two forms: a machine-readable ``qc`` block with the diagnostics laid out in
``docs/CONTRACT.md``, and a short ``verdict`` string written to be read aloud.

The flag codes are fixed by the contract's table and this module must never
invent a new one. Codes raised here:

====================================== ====== ==========================================
code                                   level  raised when
====================================== ====== ==========================================
``no_calibration``                     warn   ``calibration_source == "assumed"``
``dynamics_skipped_no_calibration``    warn   dynamics requested without both
                                              calibration axes
``many_short_tracks``                  warn   > 25% of tracks below the min-length filter
``linking_too_permissive``             warn   in-gate competitors make assignment
                                              ambiguous, gate > 2x p95 step, gate > 3x
                                              the anchor, or geometry shows over-merging
``detection_count_threshold_dependent`` warn  the detection count moves faster than
                                              the threshold that produced it, or a
                                              saved result records
                                              a static-background threshold
``no_detections``                      warn   the detector fired zero times, so nothing
                                              downstream was measured
``low_snr``                            warn   mean SNR < 3
``drift_uncorrected``                  warn   drift reliably estimated, > 0.5 px/frame,
                                              correction off
``drift_not_estimable``                warn   drift estimate failed its bounds; no figure
                                              quoted and no correction recommended
``few_tracks``                         warn   fewer than 20 analysed tracks, or fewer
                                              than 30 growth segments behind the
                                              median growth rate
``implausible_speed``                  warn   median speed outside the assay's band
``noise_dominated_tracking``           warn   ``path_length_inflation`` high
``many_interpolated_points``           warn   > 25% of plotted positions are gap fills
``segments_from_comets``               info   comet-mode dynamics
``labelled_tip_mode_asserted``          info   labelled-tip modality declared by the
                                              CLI operator, not verified from data
``marker_mode_unrecorded``             warn   dynamics ran but no carrier recorded the
                                              marker mode, so four quantities cannot be
                                              known to be observable
``orientation_unresolved``             warn   labelled-tip polarity was not established,
                                              so directional dynamics were withheld
``dynamics_below_phase_resolution``    warn   unresolved sub-phase motion means percent
                                              time and dynamicity were withheld
``catastrophe_near_sampling_ceiling``  warn   the reported transition estimate approaches
                                              the phase-duration sampling ceiling, or
                                              unresolved raw reversals were lost before
                                              the event numerator was formed
``border_censoring_informative``       info   tracks end at the field edge; the estimates
                                              with and without counting their endings
                                              can differ
``catastrophe_bracket_inverted``       warn   the comet ``lower`` estimate exceeds
                                              ``upper``; they count different
                                              populations and are not an interval
``detection_quality_unassessed``       warn   detections were supplied by another tool,
                                              so mtrack's detection-stage checks could
                                              not run on them
``roi_restricted``                     info   the analysis covers a region of interest,
                                              not the whole field
``z_projection_2d``                    warn   a ``max`` or ``mean`` Z projection was
                                              tracked (raised by ``cli.track``)
``z_plane_2d``                         warn   one focal plane of a Z stack was tracked
``z_scan_time``                        warn   a projection's volume scan exceeds 10% of
                                              the frame interval
``pixels_resampled``                   info   non-square pixels were resampled to square
``pixel_y_assumed``                    info   the file gave X only; Y assumed equal
====================================== ====== ==========================================

Drift estimates must pass a physical bound before they are quoted. Rejected
estimates produce ``drift_not_estimable`` and a null value.

``implausible_speed`` asks the reader to check calibration, assay and tracking.
A flagged speed remains part of the result.

Population checks use the detection, track and segment counts to identify
where an analysis ran out of observations. The ``no_detections`` flag supplies
the action for the recorded threshold case. Each flag leads with its finding
and leaves the measured details after it.

The sanity anchor
-----------------
``expected_step_px_at_20um_min`` is the single most useful number in the block::

    step_px = speed_um_min * (frame_interval_s / 60) / pixel_size_um

At 0.107 µm/px and a 2 s frame interval, a 20 µm/min comet — a fast but entirely
ordinary EB3 comet in a cell — moves 6.2 px between frames. Everything about a
tracking run has to be consistent with that number:

* If the **linking gate is not small relative to within-frame detection
  spacing**, candidate identities are ambiguous before motion history is even
  considered. QC measures every detection's nearest same-frame neighbour,
  separately in each frame, and reports a pooled distribution plus compact
  per-frame summaries. The warning uses the empirical fraction ``p`` whose neighbour
  lies inside the gate. A two-endpoint link has probability
  ``1 - (1 - p)**2`` of touching at least one such crowded neighbourhood under
  the explicit endpoint-independence approximation. The boundary where that
  probability reaches one half is therefore ``p = 1 - 1/sqrt(2) = 29.29%``.
  This is a geometry-derived boundary, not a value fitted to one movie.
* If the **linking gate is much larger** than the observed steps, the assignment
  problem is under-constrained and the linker will happily connect unrelated
  particles. The tracks look longer and the speed distribution grows a fat right
  tail, which is the classic silent failure: nothing errors, the numbers are
  just wrong. That is ``linking_too_permissive``, and it has **two** triggers.
  The contract's criterion compares the gate to the observed 95th-percentile
  step, because real data is the better reference when it exists. But that
  criterion can be defeated by the very failure it looks for: mislinked tracks
  contain large steps, so a gate wide enough to cause mislinking can make itself
  look justified. Measured on one 120-frame synthetic EB-comet movie, an
  auto-chosen 51.3 px gate was 4.0x the real-detection step p95 and 8.2x the
  physical anchor, yet only 1.3x the gap-inflated p95 — and the recovered growth
  rate was 33 µm/min against a ground truth of 15. So the same flag also fires
  when the gate permits more than ``max_gate_speed_factor`` (default 3) times
  the anchor speed, i.e. more than 60 µm/min: no microtubule moves that fast, so
  no observed step distribution can justify it. The anchor cannot be gamed.
* If the **linking gate is smaller** than one frame's step of a comet at the
  top of the plausible growth band, and the observed steps reach the gate,
  genuinely fast comets cannot be linked at all, so they are silently dropped
  and the measured growth rate is biased *down* by truncation. There is no
  contract code for this and none may be invented, so it is a blocking reason
  with source ``linking_gate`` in ``qc.trust`` (``mtrack.trust.gate_truncation``),
  and ``linking_gate_vs_expected_step`` records the ratio to the anchor.
* If the anchor is far from the observed steps in either direction, the
  calibration is probably wrong.
"""

from __future__ import annotations

import math
import threading
from copy import copy, deepcopy
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from .trust import (
    TRUST_RULES_REVISION,
    assess_trust,
    gate_truncation,
    required_step_px,
)
from .trust import (
    GROWTH_CAVEAT_SEGMENTS,
    GROWTH_MIN_SEGMENTS,
    growth_segment_count,
    too_few_growth_segments,
)
from .types import Calibration, Flag, QC_FLAG_CODES, QC_FLAG_LEVELS, Result

__all__ = [
    "DEFAULT_THRESHOLDS",
    "PLAUSIBLE_SPEED_UM_MIN",
    "QC_FLAG_CODES",
    "QC_FLAG_LEVELS",
    "assess",
    "reportable_summary",
    "reportable_track_stats",
    "step_lengths_px",
    "track_geometry",
    "within_frame_nearest_neighbour_diagnostics",
]

_EPS = 1e-12

#: Plausible median growth-rate bands, µm/min, keyed by assay. **These gate the
#: ``implausible_speed`` flag, which describes the analysis and its uncertainty,
#: not the biology: a 68 µm/min median comet speed needs source inspection and
#: does not by itself exclude unusual biology.**
#:
#: The bands must be gated on assay type because in-vitro pure tubulin grows
#: ~10x slower than an in-cell comet — XMAP215/ch-TOG accelerate polymerisation
#: in cells — so a single "plausible" range cannot cover both. 14 µm/min is
#: normal for EB3 in a mammalian cell and 5-9x too fast for pure tubulin.
#:
#: **Sources.** The bands are taken from ``docs/SCIENCE.md`` §1.8, which carries
#: the primary citations and the derivations; that document is the reference,
#: not this comment, and the numbers here must be changed only by changing it
#: first. Two things worth repeating at the point of use:
#:
#: * The in-vitro shrink window is deliberately wide and **must not be assumed
#:   unimodal** — shrinkage is strongly Mg2+-dependent and individual
#:   microtubules span a large range within one preparation.
#: * *S. cerevisiae* shortens at velocities *similar* to its growth velocities,
#:   so a validator must never assert shrink > growth as a general rule.
#:
#: One cross-check is reproduced here because it is arithmetic this module can
#: verify rather than a claim it has to trust. Walker et al. 1988 (J Cell Biol
#: 107:1437-48, doi:10.1083/jcb.107.4.1437) report, in their abstract, plus-end
#: association 8.9 µM^-1 s^-1, dissociation 44 s^-1, and rapid shortening
#: 733 s^-1. At 1625 dimers per µm those give growth (8.9*10 - 44)/1625 =
#: 1.66 µm/min at 10 µM tubulin and shortening 733*60/1625 = 27.1 µm/min, both
#: inside the in-vitro bands below.
PLAUSIBLE_SPEED_UM_MIN: dict[str, dict[str, Any]] = {
    "in_cell_comet": {
        "growth": (8.0, 30.0),
        "shrink": (10.0, 40.0),
        "label": "mammalian interphase EB comets",
    },
    "in_vitro_tubulin": {
        "growth": (0.5, 6.0),
        "shrink": (10.0, 60.0),
        "label": "in vitro, pure tubulin",
    },
    "s_pombe": {"growth": (1.0, 6.0), "shrink": (2.0, 9.0), "label": "S. pombe interphase"},
    "s_cerevisiae": {
        "growth": (0.1, 3.0),
        "shrink": (0.1, 3.0),
        "label": "S. cerevisiae astral",
    },
    "plant_cortical": {
        "growth": (1.5, 6.0),
        "shrink": (4.0, 15.0),
        "label": "plant cortical array",
    },
    #: Deliberately permissive: use when the assay is unknown so the flag only
    #: fires on physically impossible values rather than on unfamiliar biology.
    "unknown": {"growth": (0.2, 40.0), "shrink": (0.2, 80.0), "label": "unspecified assay"},
}

#: Catastrophe and rescue frequencies have **no verified reference range** for
#: in-vitro or mammalian in-cell preparations, so QC reports "no established
#: reference range" rather than quoting a band. Inventing one is exactly the
#: failure that put a wrong citation in this codebase once already.
#:
#: The reason is specific, not a shrug. Walker et al. 1988 report only the
#: *trend* — their abstract states that as tubulin concentration increased,
#: "catastrophe frequency decreased at both ends, and rescue frequency increased
#: dramatically at the minus end" — without an absolute value this module could
#: quote. Rusan et al. 2001 publish fold-changes rather than absolutes. Usable
#: absolutes exist for fission yeast and the plant cortical array; see
#: ``docs/SCIENCE.md`` §1.8 for those and for the citations behind them.
FREQUENCY_REFERENCE_AVAILABLE = ("s_pombe", "plant_cortical")

#: Threshold defaults. Every one of these comes straight from the contract's
#: flag table, so changing one here changes what the table means — don't, unless
#: the table changes too.
DEFAULT_THRESHOLDS: dict[str, Any] = {
    "short_track_fraction": 0.25,
    "max_path_length_inflation": 1.35,
    # A path-speed value is suppressed only when high inflation is accompanied
    # by <50% endpoint/path confinement. At that point most accumulated travel
    # was undone, so reporting the sum as directed comet motion is indefensible.
    "min_reliable_path_speed_straightness": 0.5,
    # Reporting convention, not a biological cutoff: beyond one position in
    # four, interpolation is a substantial part of what a viewer draws rather
    # than an occasional bridge over a missed detection.
    "max_gap_fraction": 0.25,
    "suspect_merge_fraction": 0.15,
    # If p is the empirical fraction of detections with a same-frame neighbour
    # inside the gate, 1 - (1 - p)^2 is the probability that at least one end of
    # a two-frame association touches such a crowded neighbourhood (under the
    # explicit endpoint-independence approximation). Solving for a one-half
    # probability gives p = 1 - 1/sqrt(2), so this threshold comes from the
    # geometry of a two-endpoint link rather than from any particular movie.
    # On fixed realistic_tirf detections at threshold_snr=5.0, IDF1 and purity
    # declined as wider gates moved p above 29.29% (research/QC_CROWDING.md).
    "max_in_gate_competitor_fraction": 1.0 - 1.0 / math.sqrt(2.0),
    "linking_permissive_factor": 2.0,
    "min_mean_snr": 3.0,
    # Largest |d log N / d log T| at the chosen detection threshold that still
    # describes a count set by the movie rather than by the threshold. See
    # `mtrack.detect._count_log_slope` for why the measure is log-log (it is
    # scale-free, so one bound covers a field of 8 comets and a field of 800).
    #
    # Chosen from measurement: the slope on each `mtrack.synth` preset through
    # `mtrack.track` at defaults, beside that preset's track-point recall, is
    # the table in docs/SCIENCE.md §5.5 ("The bound is `2.5`"), tied to the code
    # by python/tests/test_threshold_is_the_noise_floor.py. 2.5 is just below
    # the geometric midpoint, 2.55, of the highest working preset (`easy`,
    # 1.81) and the lowest failing one (`bleaching`, 3.58). `bleaching` and
    # `low_snr` are the two presets whose recall falls to 0.56-0.57 while the
    # other four hold 0.91-0.96, so the flag fires there because the count is
    # decided by the threshold at SNR 2.5 and after a 45-frame bleach.
    "max_detection_count_log_slope": 2.5,
    "max_drift_px_per_frame": 0.5,
    "min_analysed_tracks": 20,
    "reference_speed_um_min": 20.0,
    "max_gate_speed_factor": 3.0,
    "min_track_length_frames": 5,
    "histogram_bins": (1, 2, 3, 5, 8, 13, 21),
}

#: Parameter names ``link.py`` might have used for the gate, most-specific
#: first. The contract calls the QC field ``linking_distance_px``.
_LINK_DISTANCE_KEYS = (
    "linking_distance_px",
    "max_distance_px",
    "search_range_px",
    "max_link_distance_px",
    "link_distance_px",
    "distance_px",
    "search_range",
    "max_distance",
)


def _fmt_rate(value: Any) -> str:
    """A rate to three significant figures, so a small positive rate stays visible.

    Fixed two-decimal formatting printed 0.004 per minute as 0.00.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "unavailable"
    if not math.isfinite(float(value)):
        return "unavailable"
    if value == 0:
        return "0"
    text = f"{float(value):#.3g}"
    return text[:-1] if text.endswith(".") else text


def _sampling_loss(upper: float, ceiling: float) -> tuple[float, float, float]:
    """``(shortest phase s, share of ceiling, expected loss)`` at a rate.

    ``ceiling`` is ``dynamics.f_cat_max_observable_per_min``, whatever minimum
    ``dynamics`` derived it from, so the shortest resolvable phase is
    ``60 / ceiling`` seconds. If phase durations are exponential at rate
    ``upper``, the share of phases shorter than that is
    ``1 - exp(-upper / ceiling)`` (9.5% at one tenth of the
    ceiling). That share is the expected loss; it is not a claim that sampling
    dominates the estimate.
    """
    upper = float(upper)
    ceiling = float(ceiling)
    return 60.0 / ceiling, upper / ceiling, 1.0 - math.exp(-upper / ceiling)


def _sampling_loss_sentence(
    upper: float, ceiling: float, track_minimum: bool = False
) -> str:
    """The verdict's sentence on an estimate near the sampling ceiling.

    In comet mode the ceiling comes from the track minimum
    (``dynamics.f_cat_max_observable_basis == "comet_track_minimum"``): the
    counted event is a track ending, and a comet track shorter than the minimum
    is never counted, so the sentence speaks of comet tracks, not phases.
    """
    shortest, share, loss = _sampling_loss(upper, ceiling)
    if track_minimum:
        return (
            f"The {upper:.3g} per-minute upper catastrophe/disappearance estimate "
            f"is {share * 100:.0f}% of the {ceiling:.3g} per-minute track-length "
            f"ceiling: no comet track shorter than {shortest:.3g} s is counted, "
            "and if comet lifetimes are exponential, about "
            f"{loss * 100:.0f}% of them at this rate are that short and go "
            "uncounted."
        )
    return (
        f"The {upper:.3g} per-minute upper catastrophe/disappearance estimate is "
        f"{share * 100:.0f}% of the {ceiling:.3g} per-minute phase-sampling "
        f"ceiling: no phase shorter than {shortest:.3g} s is resolved, and if "
        f"phase durations are exponential, about {loss * 100:.0f}% of phases at "
        "this rate are that short and go uncounted."
    )


def _rate_available(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _comet_estimates_sentence(fc: Mapping[str, Any], dyn_block: Any) -> Optional[str]:
    """The verdict's sentence on whichever comet estimates the result reports.

    The two estimates are null for different reasons, so each is assessed on
    its own. ``upper`` (unexplained terminations) is null when the movie length
    was not supplied, because an ending at the last frame cannot then be told
    from a disappearance, and when a region-boundary band removes all of its
    growth exposure. ``lower`` (back-gap-linked reappearances) keeps all growth
    time, and is null when the segmentation recorded no backward-gap count.
    """
    convention = fc.get("convention") or "per minute of growth"
    unexplained = fc.get("unexplained_termination_rate", fc.get("upper"))
    backgap = fc.get("backgap_linked_reappearance_rate", fc.get("lower"))
    has_unexplained = _rate_available(unexplained)
    has_backgap = _rate_available(backgap)
    if has_unexplained and has_backgap:
        return (
            "The result reports operational comet-disappearance estimates, not "
            "a measured catastrophe frequency: unexplained growth terminations "
            f"{_fmt_rate(unexplained)} and back-gap-linked reappearances "
            f"{_fmt_rate(backgap)} {convention}. They count different events "
            "and are not bounds on the catastrophe frequency; how close either "
            "comes depends on this acquisition's detector, linker and comet "
            "density."
        )
    if not has_unexplained and not has_backgap:
        return None
    catastrophe = dyn_block.get("catastrophe") if isinstance(dyn_block, Mapping) else None
    catastrophe = catastrophe if isinstance(catastrophe, Mapping) else {}
    closing = (
        "It is not a bound on the catastrophe frequency; how close it comes "
        "depends on this acquisition's detector, linker and comet density."
    )
    if has_backgap:
        if catastrophe.get("movie_end_censoring_known") is False:
            reason = (
                " because the movie length was not supplied, so a track ending "
                "at the last frame cannot be told from a disappearance"
            )
        elif catastrophe.get("growth_time_min") == 0:
            reason = (
                " because the region-boundary band left it no growth time"
            )
        else:
            reason = ""
        return (
            "The result reports one operational comet-disappearance estimate, "
            "not a measured catastrophe frequency: back-gap-linked "
            f"reappearances {_fmt_rate(backgap)} {convention}, counting "
            "disappearances followed by a reappearance behind the vanishing "
            "point over all growth time. The unexplained-termination estimate "
            f"is not available{reason}. A back-gap-linked reappearance needs an "
            "observed reappearance, so terminal shortening is not counted. "
            + closing
        )
    reason = (
        " because the segmentation recorded no backward-gap count"
        if "n_events_lower" in catastrophe and catastrophe["n_events_lower"] is None
        else ""
    )
    return (
        "The result reports one operational comet-disappearance estimate, not "
        "a measured catastrophe frequency: unexplained growth terminations "
        f"{_fmt_rate(unexplained)} {convention}. The back-gap-linked "
        f"reappearance estimate is not available{reason}. Unexplained "
        "terminations include tracking failure, focal-plane loss and "
        "bleaching. " + closing
    )


def _first_key(d: Any, keys: Sequence[str]) -> Optional[float]:
    if not isinstance(d, dict):
        return None
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            return float(v)
    return None


def _recorded_comet_mode(
    summary: Any, params_dynamics: Any, segments: Any
) -> Optional[bool]:
    """The marker mode as *recorded*, or ``None`` when nothing recorded it.

    Three carriers, consulted most-durable first:

    ``summary["dynamics"]["comet_mode"]``
        Written by :func:`dynamics.compute_summary` and read back verbatim.
    ``params["dynamics"]["comet_mode"]``
        What ``cli.track`` recorded beside the realised dynamics parameters.
        This is the carrier :func:`io.read_result` rehydrates the segment
        ``attrs`` *from*, so a document that has it can never lose the mode —
        and one that lacks it loses the attrs too. Reading it here as well
        covers the in-memory case where a caller rebuilt the segment table
        (``pd.DataFrame(seg.to_dict(orient="records"))``, ``concat``, a CSV
        round trip) and dropped the attrs while ``params`` stayed intact.
    ``segments.attrs["mtrack_dynamics"]["comet_mode"]``
        The in-memory carrier :func:`dynamics.segment_tracks` attaches.

    ``None`` is returned when dynamics produced something and no carrier says
    how, or when a carrier is malformed or disagrees with another carrier. With
    no segments and no carrier there is nothing to caveat, so ``False`` stands.

    Why this is not ``bool(...get("comet_mode", False))``: ``False`` means "not
    comet mode", which is the assertion that shrinkage, rescue, dynamicity and
    percent-time-shrink are *observable*. Defaulting to it turns "we could not
    tell" into "we measured this and got zero" — the one thing rule 3 at the top
    of this module forbids.
    """
    attrs = getattr(segments, "attrs", None) or {}
    recorded = attrs.get("mtrack_dynamics") if isinstance(attrs, dict) else None

    # The contract is deliberately tri-state: ``None`` means the mode was not
    # recorded, while ``False`` is a positive labelled-tip assertion. Do not
    # use ``bool(value)`` here. Strings such as ``"false"`` and numbers such
    # as ``1`` are malformed metadata, and coercing either one would turn an
    # untrusted record into a modality claim. All carriers must agree; a
    # conflict is just as unknowable as a malformed carrier and therefore
    # remains fail-closed.
    carriers: list[Optional[bool]] = []
    malformed = False
    for source in (
        summary.get("dynamics") if isinstance(summary, dict) else None,
        params_dynamics,
        recorded,
    ):
        if not isinstance(source, dict) or "comet_mode" not in source:
            continue
        value = source["comet_mode"]
        if value is None:
            carriers.append(None)
        elif isinstance(value, (bool, np.bool_)):
            carriers.append(bool(value))
        else:
            malformed = True

    if malformed or carriers:
        if malformed or any(value != carriers[0] for value in carriers[1:]):
            return None
        return carriers[0]

    n_segments = 0 if segments is None else int(len(segments))
    if n_segments == 0:
        dynamics = summary.get("dynamics") if isinstance(summary, dict) else None
        if isinstance(dynamics, dict):
            if "n_segments" in dynamics:
                recorded_n_segments = _optional_count(dynamics["n_segments"])
                # An explicit but malformed/null count is unknown, not a
                # measured zero. Keep marker-mode inference fail-closed when
                # the segment table is empty and no mode carrier exists.
                if recorded_n_segments is None:
                    return None
                n_segments = recorded_n_segments
    return None if n_segments > 0 else False


def _optional_count(value: Any) -> Optional[int]:
    """A count that may honestly be unknown.

    ``int(value or 0)`` is the idiom this replaces, and it maps ``None`` and a
    genuine ``0`` onto the same number — so "we never recorded what the detector
    did" and "the detector found nothing" become one claim. Returning ``None``
    keeps them apart: ``None == 0`` is ``False``, so a test for an empty stage
    does not fire on an unrecorded one, and a message interpolating the value
    can check for ``None`` rather than printing a zero nobody measured.

    Fractional, negative, boolean, non-finite and JavaScript-unsafe values are
    malformed metadata and return ``None``. Integral floats remain compatible
    with JSON writers, and zero remains a measured count rather than becoming
    unknown through an ``or 0`` fallback.
    """
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        return None
    if isinstance(value, (int, np.integer)):
        count = int(value)
    else:
        number = float(value)
        if not math.isfinite(number) or not number.is_integer():
            return None
        count = int(number)
    # JSON numbers are IEEE-754 doubles in the browser and JavaScript's safe
    # integer range ends at 2**53 - 1. Keeping a larger count would allow two
    # readers to reconstruct different populations after a round trip.
    if count < 0 or count > 2**53 - 1:
        return None
    return count


def _finite_pair(value: Any) -> Optional[list[float]]:
    """A two-element numeric pair, or ``None`` if it is not exactly that."""
    if not isinstance(value, (list, tuple, np.ndarray)) or len(value) != 2:
        return None
    out: list[float] = []
    for v in value:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        out.append(float(v))
    return out


def _qc_number(
    value: Any,
    label: str,
    *,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
) -> float:
    """Canonicalise a public QC control without accepting bool or text."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    if minimum is not None and number < minimum:
        raise ValueError(f"{label} must be >= {minimum:g}; got {value!r}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label} must be <= {maximum:g}; got {value!r}")
    return number


def _qc_integer(value: Any, label: str, *, minimum: int) -> int:
    """Canonicalise an integer QC control without truncating a fraction."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, np.integer)
    ):
        raise ValueError(f"{label} must be an integer >= {minimum}; got {value!r}")
    integer = int(value)
    if integer < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}; got {value!r}")
    return integer


def _qc_boolean(value: Any, label: str) -> bool:
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{label} must be boolean; got {value!r}")
    return bool(value)


def _qc_histogram_bins(values: Any) -> tuple[int, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError("histogram_bins must be a non-empty sequence of integers")
    bins = tuple(_qc_integer(value, "histogram_bins", minimum=0) for value in values)
    if not bins or any(right <= left for left, right in zip(bins, bins[1:])):
        raise ValueError(
            "histogram_bins must be a non-empty, strictly increasing sequence "
            f"of non-negative integers; got {values!r}"
        )
    return bins


def step_lengths_px(points: pd.DataFrame, exclude_gaps: bool = True) -> np.ndarray:
    """Frame-to-frame step lengths in pixels, over every track.

    This distribution is the reference the linking gate is judged against, so it
    has to contain only steps the linker actually decided on:

    * Only steps between **consecutive** frames count. A step spanning several
      frames is a different decision at a different scale.
    * Steps touching a **gap-filled** point are excluded when ``exclude_gaps``.
      Gap closing interpolates positions onto the intervening frames, so a long
      multi-frame jump reappears as a run of consecutive-frame steps that the
      frame-to-frame linker never evaluated. Including them badly distorts the
      reference: on one 120-frame synthetic EB-comet movie the 95th-percentile
      step is 39.9 px with gap points included and 12.9 px between real
      detections only — enough to hide a linking gate that was four times too
      wide, because the inflated distribution made the gate look justified.
    """
    if points is None or len(points) == 0:
        return np.zeros(0)
    df = points.sort_values(["track_id", "frame"], kind="stable")
    tid = df["track_id"].to_numpy()
    fr = df["frame"].to_numpy(dtype=float)
    y = df["y_px"].to_numpy(dtype=float)
    x = df["x_px"].to_numpy(dtype=float)
    same = tid[1:] == tid[:-1]
    adj = (fr[1:] - fr[:-1]) == 1
    m = same & adj
    if exclude_gaps and "gap" in df.columns:
        g = df["gap"].to_numpy(dtype=bool)
        m = m & ~(g[1:] | g[:-1])
    if not np.any(m):
        return np.zeros(0)
    return np.hypot(y[1:][m] - y[:-1][m], x[1:][m] - x[:-1][m])


def _distribution(values: np.ndarray) -> dict[str, Any]:
    """JSON-safe distribution used by the nearest-neighbour diagnostics."""
    a = np.asarray(values, dtype=float)
    a = a[np.isfinite(a)]
    out: dict[str, Any] = {"n": int(a.size)}
    for name, quantile in (
        ("min", 0.0),
        ("p05", 0.05),
        ("q1", 0.25),
        ("median", 0.5),
        ("q3", 0.75),
        ("p95", 0.95),
        ("max", 1.0),
    ):
        out[name] = (
            float(np.quantile(a, quantile)) if a.size else None
        )
    return out


#: Fewer constant-velocity residuals than this leave the motion linker's miss
#: unmeasured, and the crowding check keeps the linking distance as its radius.
CROWDING_MIN_RESIDUALS = 20


def _crowding_radius(
    points: Optional[pd.DataFrame],
    link_px: Optional[float],
    link_params: Any,
) -> tuple[Optional[float], str, Optional[float]]:
    """``(radius px, source, p95 miss px)`` for the crowding trigger.

    For ``lap_motion`` the radius is ``min(gate, 2R)``, R the p95 miss between
    each measured point and the position the linker predicted for it: its own
    velocity update (``link._Segment``: the first step, then an exponential
    blend with ``velocity_alpha``), replayed over runs of consecutive frames
    with gap fills excluded. A neighbour farther than 2R from the target is
    farther from the prediction than the target in about 95% of steps. The cap
    keeps the check never stricter than the gate measure it replaces: on the
    demo neuron movies the miss is large, and an uncapped radius withheld all
    eight movies tried, which the gate measure passes. A track's first link
    has no prediction and is not covered. Any other linker, or too few
    misses, keeps the gate.
    """
    method = link_params.get("method") if isinstance(link_params, Mapping) else None
    if link_px is None or method != "lap_motion" or points is None or len(points) == 0:
        return link_px, "linking_distance", None
    if not {"track_id", "frame", "y_px", "x_px"} <= set(points.columns):
        return link_px, "linking_distance", None
    alpha = link_params.get("velocity_alpha", 0.5)
    alpha = float(alpha) if isinstance(alpha, (int, float)) and 0 < alpha <= 1 else 0.5
    table = points
    if "gap" in table.columns:
        table = table.loc[~table["gap"].astype(bool)]
    misses: list[float] = []
    # One sort and three column reads, then each track as a slice: a pandas
    # group per track cost more than the replay itself on dense movies.
    ordered = table.sort_values(["track_id", "frame"], kind="stable")
    ordered = ordered.loc[ordered["track_id"].notna()]
    track_all = ordered["track_id"].to_numpy()
    frame_all = pd.to_numeric(ordered["frame"], errors="coerce").to_numpy(dtype=float)
    y_all = pd.to_numeric(ordered["y_px"], errors="coerce").to_numpy(dtype=float)
    x_all = pd.to_numeric(ordered["x_px"], errors="coerce").to_numpy(dtype=float)
    cuts = (np.flatnonzero(track_all[1:] != track_all[:-1]) + 1).tolist()
    for lo, hi in zip([0, *cuts], [*cuts, len(track_all)]):
        frame, y, x = frame_all[lo:hi], y_all[lo:hi], x_all[lo:hi]
        vy = vx = None
        for i in range(1, len(frame)):
            if frame[i] - frame[i - 1] != 1 or not (np.isfinite(y[i]) and np.isfinite(x[i])):
                vy = vx = None  # the linker starts a new segment across a hole
                continue
            step_y, step_x = y[i] - y[i - 1], x[i] - x[i - 1]
            if vy is None:
                vy, vx = step_y, step_x
                continue
            misses.append(float(np.hypot(step_y - vy, step_x - vx)))
            vy = alpha * step_y + (1.0 - alpha) * vy
            vx = alpha * step_x + (1.0 - alpha) * vx
    miss = np.asarray(misses, dtype=float)
    miss = miss[np.isfinite(miss)]
    if miss.size < CROWDING_MIN_RESIDUALS:
        return link_px, "linking_distance", None
    p95 = float(np.percentile(miss, 95))
    return min(float(link_px), 2.0 * p95), "prediction_residual", p95


#: Per-frame nearest-neighbour distances of recent detection tables, keyed by
#: a digest of their frame and position columns. One tracking call measures
#: the same detections at every linking distance it tries, and twice per run
#: (gate and crowding radius); only the counts depend on the radius.
_NN_CACHE: "dict[bytes, list[tuple[Any, int, np.ndarray]]]" = {}
_NN_CACHE_SIZE = 4
_NN_CACHE_LOCK = threading.Lock()


def _frame_nearest_neighbours(
    frame: np.ndarray, y: np.ndarray, x: np.ndarray
) -> list[tuple[Any, int, np.ndarray]]:
    """``(frame value, spots in frame, nearest same-frame distances)`` per frame.

    The arrays are finite and aligned. Results are cached by content, so a
    different table, or the same table with one position moved, is measured
    afresh. The returned distance arrays are read-only.
    """
    import hashlib

    frame = np.ascontiguousarray(frame, dtype=float)
    y = np.ascontiguousarray(y, dtype=float)
    x = np.ascontiguousarray(x, dtype=float)
    digest = hashlib.blake2b(digest_size=20)
    for part in (frame, y, x):
        digest.update(part.tobytes())
    key = digest.digest() + len(frame).to_bytes(8, "little")
    with _NN_CACHE_LOCK:
        hit = _NN_CACHE.get(key)
    if hit is not None:
        return hit
    out = _measure_frame_nearest_neighbours(frame, y, x)
    with _NN_CACHE_LOCK:
        while len(_NN_CACHE) >= _NN_CACHE_SIZE:
            _NN_CACHE.pop(next(iter(_NN_CACHE)))
        _NN_CACHE[key] = out
    return out


def _measure_frame_nearest_neighbours(
    frame: np.ndarray, y: np.ndarray, x: np.ndarray
) -> list[tuple[Any, int, np.ndarray]]:
    """The uncached measurement behind :func:`_frame_nearest_neighbours`."""
    # scipy is already a core dependency of detection and linking. Import it
    # lazily so importing mtrack.qc remains cheap.
    from scipy.spatial import cKDTree

    work = pd.DataFrame({"frame": frame, "y_px": y, "x_px": x})
    out: list[tuple[Any, int, np.ndarray]] = []
    for frame_value, group in work.groupby("frame", sort=True):
        positions = group[["y_px", "x_px"]].to_numpy(dtype=float)
        n_frame = int(len(positions))
        if n_frame >= 2:
            distance, _ = cKDTree(positions).query(positions, k=2)
            nn = np.asarray(distance[:, 1], dtype=float)
        else:
            nn = np.zeros(0, dtype=float)
        nn.flags.writeable = False
        out.append((frame_value, n_frame, nn))
    return out


def within_frame_nearest_neighbour_diagnostics(
    detections: pd.DataFrame,
    linking_distance_px: Optional[float] = None,
) -> dict[str, Any]:
    """Nearest-detection spacing in each frame, then pooled across frames.

    The linker assigns identities between frames, but the density of plausible
    alternatives is already present within each frame. For every finite
    detection this computes the distance to its nearest *same-frame* neighbour.
    Frames are kept separate while distances are measured; only those measured
    distances are then pooled. This avoids the nonsensical shortcut of treating
    detections from different times as simultaneous spatial competitors.

    A singleton frame contributes no spacing value and contributes one
    non-competitor to the in-gate fraction. The returned ``by_frame`` rows are
    intentionally retained even though the pooled fields are convenient: a
    crowded interval must not disappear inside a run-wide median.
    """
    gate = None
    if linking_distance_px is not None:
        try:
            candidate_gate = float(linking_distance_px)
        except (TypeError, ValueError):
            pass
        else:
            if math.isfinite(candidate_gate) and candidate_gate >= 0.0:
                gate = candidate_gate

    empty = {
        "spacing_px": _distribution(np.zeros(0, dtype=float)),
        "by_frame": [],
        "n_detections_evaluated": 0,
        "n_detections_with_in_gate_competitor": (
            0 if gate is not None else None
        ),
        # No detections means a known-gate competitor count is exactly zero,
        # but the fraction has a zero denominator and is therefore undefined.
        "fraction_detections_with_in_gate_competitor": None,
        "in_gate_competitor_fraction_by_frame": _distribution(
            np.zeros(0, dtype=float)
        ),
    }
    required = {"frame", "y_px", "x_px"}
    if (
        detections is None
        or len(detections) == 0
        or not required.issubset(detections.columns)
    ):
        return empty

    frame = pd.to_numeric(detections["frame"], errors="coerce").to_numpy(dtype=float)
    y = pd.to_numeric(detections["y_px"], errors="coerce").to_numpy(dtype=float)
    x = pd.to_numeric(detections["x_px"], errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(frame) & np.isfinite(y) & np.isfinite(x)
    if not np.any(finite):
        return empty

    pooled: list[np.ndarray] = []
    rows: list[dict[str, Any]] = []
    per_frame_competitor_fractions: list[float] = []
    n_evaluated = 0
    n_competitors = 0
    for frame_value, n_frame, nn in _frame_nearest_neighbours(
        frame[finite], y[finite], x[finite]
    ):
        n_evaluated += n_frame
        if n_frame >= 2:
            pooled.append(nn)

        frame_competitors: Optional[int]
        frame_fraction: Optional[float]
        if gate is None:
            frame_competitors = None
            frame_fraction = None
        else:
            frame_competitors = int(np.sum(nn <= gate)) if nn.size else 0
            frame_fraction = frame_competitors / n_frame if n_frame else None
            n_competitors += frame_competitors
            if frame_fraction is not None:
                per_frame_competitor_fractions.append(float(frame_fraction))
        rows.append(
            {
                "frame": int(frame_value),
                "n_detections": n_frame,
                "nn_median_px": (
                    float(np.median(nn)) if nn.size else None
                ),
                "fraction_detections_with_in_gate_competitor": frame_fraction,
            }
        )

    pooled_values = (
        np.concatenate(pooled) if pooled else np.zeros(0, dtype=float)
    )
    pooled_fraction = (
        n_competitors / n_evaluated
        if gate is not None and n_evaluated
        else None
    )
    return {
        "spacing_px": _distribution(pooled_values),
        "by_frame": rows,
        "n_detections_evaluated": n_evaluated,
        "n_detections_with_in_gate_competitor": (
            n_competitors if gate is not None else None
        ),
        "fraction_detections_with_in_gate_competitor": pooled_fraction,
        "in_gate_competitor_fraction_by_frame": _distribution(
            np.asarray(per_frame_competitor_fractions, dtype=float)
        ),
    }


def _track_lengths(points: pd.DataFrame) -> np.ndarray:
    if points is None or len(points) == 0:
        return np.zeros(0, dtype=int)
    if "gap" in points.columns:
        real = ~points["gap"].astype(bool)
        return (
            real.groupby(points["track_id"], sort=True)
            .sum()
            .to_numpy(dtype=int)
        )
    return points.groupby("track_id", sort=True).size().to_numpy()


#: The drift a track must match, as a fraction of the drift's magnitude.
DRIFT_MATCH_TOLERANCE = 0.25
#: Below this drift (px/frame) the agreement is not measured.
DRIFT_MATCH_MIN_PX_PER_FRAME = 0.1


def fraction_tracks_moving_with_drift(
    points: Optional[pd.DataFrame],
    drift_yx: Optional[Sequence[float]],
    drift_corrected: bool,
    min_frames: int = 2,
) -> Optional[float]:
    """The share of tracks whose mean velocity matches the image drift, or None.

    The drift comes from the frames, so it is independent of the tracks. A
    track's mean velocity ``v`` is its net displacement over the frames it
    spans (px/frame); it matches the drift ``d`` when ``|v - d| <=
    DRIFT_MATCH_TOLERANCE * |d|``. None when no drift was measured, when it was
    corrected, when it is under ``DRIFT_MATCH_MIN_PX_PER_FRAME``, or when no
    track spans ``min_frames`` frames.
    """
    if drift_yx is None or drift_corrected or points is None or len(points) == 0:
        return None
    dy, dx = float(drift_yx[0]), float(drift_yx[1])
    magnitude = math.hypot(dy, dx)
    if not math.isfinite(magnitude) or magnitude < DRIFT_MATCH_MIN_PX_PER_FRAME:
        return None
    needed = {"track_id", "frame", "y_px", "x_px"}
    if not needed <= set(points.columns):
        return None
    df = points.sort_values(["track_id", "frame"], kind="stable")
    grouped = df.groupby("track_id", sort=True)
    first = grouped.first()
    last = grouped.last()
    size = grouped.size()
    span = (last["frame"] - first["frame"]).to_numpy(dtype=float)
    keep = (size.to_numpy() >= max(2, int(min_frames))) & (span > 0)
    if not keep.any():
        return None
    vy = (last["y_px"] - first["y_px"]).to_numpy(dtype=float)[keep] / span[keep]
    vx = (last["x_px"] - first["x_px"]).to_numpy(dtype=float)[keep] / span[keep]
    miss = np.hypot(vy - dy, vx - dx)
    return float(np.mean(miss <= DRIFT_MATCH_TOLERANCE * magnitude))


def common_track_motion_fraction(
    points: Optional[pd.DataFrame], min_frames: int = 2
) -> Optional[float]:
    """How far the tracks move together: |mean velocity| / median speed, or None.

    A stage drift ``d`` adds ``d`` to every track's mean velocity, so the
    mean over tracks is at least about ``|d|`` unless the comets' own mean
    cancels it. When comets grow in many directions a small fraction (a common
    motion under a fifth of the median track speed) rules out a drift large
    enough to move the median speed; comets growing in parallel give near 1
    and rule nothing out. Velocities are net displacement over each track's
    frame span (px/frame), from tracks of at least ``min_frames`` frames.
    """
    if points is None or len(points) == 0:
        return None
    if not {"track_id", "frame", "y_px", "x_px"} <= set(points.columns):
        return None
    # Plain numbers: a categorical column's own ordering must not decide which point is first.
    df = pd.DataFrame({c: pd.to_numeric(np.asarray(points[c]), errors="coerce")
                       for c in ("track_id", "frame", "y_px", "x_px")})
    df = df.sort_values(["track_id", "frame"], kind="stable")
    grouped = df.groupby("track_id", sort=True)
    first, last, size = grouped.first(), grouped.last(), grouped.size()
    span = (last["frame"] - first["frame"]).to_numpy(dtype=float)
    keep = (size.to_numpy() >= max(2, int(min_frames))) & (span > 0)
    if keep.sum() < 2:
        return None
    vy = (last["y_px"] - first["y_px"]).to_numpy(dtype=float)[keep] / span[keep]
    vx = (last["x_px"] - first["x_px"]).to_numpy(dtype=float)[keep] / span[keep]
    speed = float(np.median(np.hypot(vy, vx)))
    if not math.isfinite(speed) or speed <= 0:
        return None
    return float(math.hypot(float(np.mean(vy)), float(np.mean(vx))) / speed)


def direction_speed_drift_fraction(
    points: Optional[pd.DataFrame], min_frames: int = 2
) -> Optional[float]:
    """How much faster tracks move one way than the other: |a| / median speed, or None.

    A stage drift ``d`` adds ``d`` to every comet's velocity, so a comet moving
    with it reads faster and one moving against it slower: the speed rises by
    about ``d`` cos(angle) along the drift. The fit ``speed = s0 + a·direction``
    (least squares over unit direction vectors) gives ``a``, about ``d``. The
    mean velocity can cancel a drift when more comets grow one way
    (``common_track_motion_fraction``: 16 comets at +2 and 8 at -4 px/frame
    give a mean of zero); this measure does not cancel, because the speed
    difference survives any count. A drift perpendicular to every comet does
    not change speeds but does not cancel in the mean either. Velocities are
    as in :func:`common_track_motion_fraction`.
    """
    if points is None or len(points) == 0:
        return None
    if not {"track_id", "frame", "y_px", "x_px"} <= set(points.columns):
        return None
    df = pd.DataFrame({c: pd.to_numeric(np.asarray(points[c]), errors="coerce")
                       for c in ("track_id", "frame", "y_px", "x_px")})
    df = df.sort_values(["track_id", "frame"], kind="stable")
    grouped = df.groupby("track_id", sort=True)
    first, last, size = grouped.first(), grouped.last(), grouped.size()
    span = (last["frame"] - first["frame"]).to_numpy(dtype=float)
    keep = (size.to_numpy() >= max(2, int(min_frames))) & (span > 0)
    vy = (last["y_px"] - first["y_px"]).to_numpy(dtype=float)[keep] / span[keep]
    vx = (last["x_px"] - first["x_px"]).to_numpy(dtype=float)[keep] / span[keep]
    speed = np.hypot(vy, vx)
    ok = np.isfinite(speed) & (speed > 0)
    if ok.sum() < 3:
        return None
    vy, vx, speed = vy[ok], vx[ok], speed[ok]
    median = float(np.median(speed))
    if median <= 0:
        return None
    design = np.column_stack([np.ones_like(speed), vy / speed, vx / speed])
    coef, *_ = np.linalg.lstsq(design, speed, rcond=None)
    return float(math.hypot(float(coef[1]), float(coef[2])) / median)


def track_geometry(points: pd.DataFrame) -> pd.DataFrame:
    """Per-track geometry that betrays over-merging.

    Joining two different comets into one track can inflate the fitted
    growth rate. The geometry check measures three features of tracks that
    may contain such joins:

    ``max_turn_deg``
        The sharpest direction change between consecutive steps. A comet is
        persistent (its MSD exponent is near 2), so a near-reversal is almost
        certainly two comets joined. Turns are only measured where **both** steps
        are long enough to have a meaningful direction — below that the direction
        is pure localisation noise and a stationary particle shows uniformly
        distributed turns, half of them beyond 90 degrees.

        **Reported, but deliberately not used as a trigger on its own.** Measured
        over 200 tracks per condition: a >90 degree turn appears in 1.5% of clean
        comet tracks, 99% of deliberately merged pairs — and **100% of slow,
        jittery tracks containing no merge at all**, because the length gate
        cannot save a track whose every step is near the noise floor. A
        turn-fraction trigger would therefore fire on any preparation with
        substantial pausing, which is most of interphase.
    ``max_step_ratio``
        The longest step divided by the track's own median step. A stitch appears
        as one outlier step, not as elevated noise throughout, so this is more
        specific than any global step statistic.
    ``straightness``
        Displacement over path length. TrackMate emits the same quantity under
        the name ``CONFINEMENT_RATIO``, so reporting it is a free
        interoperability win for anyone already reading TrackMate features. An
        over-merged track's straightness collapses relative to the population:
        0.97 median for clean comets against 0.38 for merged pairs.

    ``suspect_merge`` is the conjunction — a >90 degree turn **at** an outlier
    step — and it is the only one of the three used to raise a flag, because it
    is the only one that separates the failure from ordinary slow biology:
    93% of merged pairs, 0% of clean comet tracks, 7% of slow jittery tracks.

    Returns one row per track with those three columns plus ``n_steps``,
    ``median_step_px`` and ``suspect_merge`` (a sharp turn *at* an outlier step,
    which is the conjunction that specifically indicates stitching).
    """
    cols = [
        "track_id", "n_steps", "median_step_px", "max_step_px",
        "max_step_ratio", "max_turn_deg", "straightness", "suspect_merge",
    ]
    if points is None or len(points) == 0:
        return pd.DataFrame({c: [] for c in cols})

    df = points
    if "gap" in df.columns:
        # Interpolated rows are display geometry, not observations. Including
        # them subdivides the large gap-closing jump into several small linear
        # steps and can erase exactly the outlier-step/reversal conjunction this
        # diagnostic is meant to catch. Compare consecutive real detections;
        # the jump across a gap remains visible as the linker's actual choice.
        df = df[~df["gap"].astype(bool)]
    df = df.sort_values(["track_id", "frame"], kind="stable")
    df = df.loc[df["track_id"].notna()]
    rows = []
    # Each track as a slice of the sorted table, in groupby order.
    tid_all = df["track_id"].to_numpy()
    y_all = df["y_px"].to_numpy(dtype=float)
    x_all = df["x_px"].to_numpy(dtype=float)
    cuts = (np.flatnonzero(tid_all[1:] != tid_all[:-1]) + 1).tolist()
    for lo, hi in zip([0, *cuts], [*cuts, len(tid_all)]):
        if hi <= lo:
            continue
        tid = tid_all[lo]
        y = y_all[lo:hi]
        x = x_all[lo:hi]
        dy, dx = np.diff(y), np.diff(x)
        step = np.hypot(dy, dx)
        n = step.size
        if n == 0:
            continue
        med = float(np.median(step))
        path = float(step.sum())
        disp = float(math.hypot(y[-1] - y[0], x[-1] - x[0]))
        ratio = float(step.max() / med) if med > _EPS else float("inf")

        # Direction is only meaningful for steps well above localisation noise.
        gate = max(1.0, 0.5 * med)
        long_enough = step >= gate
        turn = np.zeros(0)
        if n >= 2:
            pair = long_enough[:-1] & long_enough[1:]
            if np.any(pair):
                a = np.stack([dy[:-1], dx[:-1]])[:, pair]
                b = np.stack([dy[1:], dx[1:]])[:, pair]
                na = np.hypot(a[0], a[1])
                nb = np.hypot(b[0], b[1])
                cos = (a[0] * b[0] + a[1] * b[1]) / np.maximum(na * nb, _EPS)
                turn = np.degrees(np.arccos(np.clip(cos, -1.0, 1.0)))
        max_turn = float(turn.max()) if turn.size else 0.0

        # A stitch is a sharp turn AT a long step, not either alone.
        suspect = False
        if n >= 2 and med > _EPS:
            big = step > 3.0 * med
            for i in range(n - 1):
                if (big[i] or big[i + 1]) and long_enough[i] and long_enough[i + 1]:
                    va = np.array([dy[i], dx[i]])
                    vb = np.array([dy[i + 1], dx[i + 1]])
                    c = float(va @ vb) / max(
                        float(np.linalg.norm(va) * np.linalg.norm(vb)), _EPS
                    )
                    if math.degrees(math.acos(max(-1.0, min(1.0, c)))) > 90.0:
                        suspect = True
                        break
        rows.append(
            {
                "track_id": int(tid),
                "n_steps": int(n),
                "median_step_px": med,
                "max_step_px": float(step.max()),
                "max_step_ratio": ratio,
                "max_turn_deg": max_turn,
                "straightness": (disp / path) if path > _EPS else np.nan,
                "suspect_merge": bool(suspect),
            }
        )
    return pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame({c: [] for c in cols})


def _histogram(lengths: np.ndarray, bins: Sequence[int]) -> dict[str, list]:
    """Counts per length bucket. ``bins`` are lower edges; the last bucket is
    open-ended, so ``len(counts) == len(bins)`` and the counts sum to the number
    of tracks (matching the example in ``docs/CONTRACT.md``)."""
    b = [int(v) for v in bins]
    counts = []
    for i, lo in enumerate(b):
        hi = b[i + 1] if i + 1 < len(b) else None
        if hi is None:
            counts.append(int(np.sum(lengths >= lo)))
        else:
            counts.append(int(np.sum((lengths >= lo) & (lengths < hi))))
    return {"bins": b, "counts": counts}


#: Beyond this, a phase-correlation drift estimate is not believable for a
#: light-microscopy time lapse: it would move the field of view by its own width
#: within a few hundred frames. A rejected estimate is reported as null, never
#: quoted, and never used to recommend a correction.
_MAX_PLAUSIBLE_DRIFT_PX_PER_FRAME = 5.0

#: A cumulative drift larger than this fraction of the smaller image dimension
#: would have carried the sample out of the field of view during the
#: acquisition. Phase cross-correlation between frames with almost nothing
#: correlatable returns a random peak, and cumulative summing turns that random
#: walk into a large fake drift — measured on a `low_snr` synthetic preset with
#: no injected drift, the estimator produced a cumulative shift of [-202, -90] px
#: on a 256x256 image, a mean of 66 px/frame. QC rejects such an estimate on its
#: own authority rather than trusting the upstream confidence signal.
_MAX_CUMULATIVE_DRIFT_FRACTION_OF_FOV = 0.5


def _per_track_path_length_inflation(points: pd.DataFrame) -> pd.Series:
    """Total path divided by principal-axis range for every measurable track.

    Cumulative path length sums ``|step|``, and ``|step|`` is positively biased by
    localisation noise: a stationary particle accumulates ``sigma * sqrt(pi)`` of
    "path" per frame. Principal-axis range does not accumulate that noise, so the
    ratio is near 1.0 for monotonic directed motion and rises for localisation
    jitter, curvature/backtracking, or mislinking. In every one of those cases a
    path-length-derived speed is not a defensible growth measurement.

    Computed here rather than imported from :mod:`mtrack.dynamics` so the QC layer
    has no dependency on the dynamics layer having run.
    """
    if points is None or len(points) == 0:
        return pd.Series(dtype=float, name="path_length_inflation")
    df = points.sort_values(["track_id", "frame"], kind="stable")
    df = df.loc[df["track_id"].notna()]
    ratios: dict[int, float] = {}
    # Each track as a slice of the sorted table; a pandas group per track
    # cost more than the fit.
    track_all = df["track_id"].to_numpy()
    y_all = df["y_px"].to_numpy(dtype=float)
    x_all = df["x_px"].to_numpy(dtype=float)
    cuts = (np.flatnonzero(track_all[1:] != track_all[:-1]) + 1).tolist()
    for lo, hi in zip([0, *cuts], [*cuts, len(track_all)]):
        if hi <= lo:
            continue
        track_id = track_all[lo]
        y = y_all[lo:hi]
        x = x_all[lo:hi]
        if y.size < 3:
            continue
        path = float(np.hypot(np.diff(y), np.diff(x)).sum())
        if path <= _EPS:
            continue
        # displacement along the track's own principal axis, by total least squares
        P = np.column_stack([y, x])
        C = P - P.mean(axis=0)
        _, sv, Vt = np.linalg.svd(C, full_matrices=False)
        if sv[0] <= _EPS:
            continue
        proj = C @ Vt[0]
        axial = float(proj.max() - proj.min())
        if axial <= _EPS:
            continue
        ratios[int(track_id)] = path / axial
    return pd.Series(ratios, dtype=float, name="path_length_inflation")


def _path_length_inflation(
    points: pd.DataFrame, calib: Calibration
) -> Optional[float]:
    """Median path/principal-axis-range ratio across measurable tracks.

    ``calib`` remains in the signature for compatibility and to make the unit
    cancellation explicit; the ratio itself is dimensionless.
    """
    del calib
    ratios = _per_track_path_length_inflation(points)
    if ratios.empty:
        return None
    return float(np.median(ratios.to_numpy(dtype=float)))


def _expected_step(qc: dict[str, Any]) -> Optional[float]:
    v = qc.get("expected_step_px_at_20um_min")
    return float(v) if isinstance(v, (int, float)) else None


def _fmt(v: Optional[float], nd: int = 1, unit: str = "") -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "unknown"
    return f"{v:.{nd}f}{unit}"


def _fmt_threshold(v: Optional[float]) -> str:
    """A detection threshold, printed at the precision it was given.

    ``_fmt`` pads to a fixed number of decimals, which turns a plainly supplied
    ``threshold_snr=100`` into ``100.0000`` and reads as a measured quantity
    rather than a value someone typed. ``%g`` keeps 100 as ``100`` and 4.215 as
    ``4.215``.
    """
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "unknown"
    return f"{float(v):g}"


def _calibration_axis_status(calib: Calibration) -> tuple[str, str]:
    """Return the most precise per-axis provenance the v1 model permits.

    New objects carry structural per-axis sources. A legacy bare
    ``Calibration(source="assumed")`` does not: numeric values cannot reveal
    their origin, even when one differs from today's fallback. A transformed
    fallback (for example after frame striding) is still a fallback. Legacy
    result documents can recover an axis only from their explicit QC provenance,
    at the result/reader layer rather than here.
    """
    if calib.pixel_size_source is not None or calib.frame_interval_source is not None:
        return (
            str(calib.pixel_size_source or "unknown"),
            str(calib.frame_interval_source or "unknown"),
        )

    if calib.source != "assumed":
        return str(calib.source), str(calib.source)

    return "unknown", "unknown"


def _catastrophe_bracket(summary: dict[str, Any]) -> dict[str, Any]:
    """The comet catastrophe event counts and whether they came out ordered.

    ``summary.dynamics.catastrophe`` owns the arithmetic; this only lifts the
    three fields the flag needs so that ``_build_flags`` keeps reading a flat
    ``qc`` dict. Absent in non-comet mode, where the two counts are the same
    number by construction and cannot disagree.
    """
    dynamics = summary.get("dynamics") if isinstance(summary, dict) else None
    cat = (dynamics or {}).get("catastrophe") if isinstance(dynamics, dict) else None
    if not isinstance(cat, dict) or "n_events_lower" not in cat:
        return {}
    inverted = cat.get("bracket_inverted")
    return {
        "catastrophe_n_events_upper": cat.get("n_events_upper"),
        "catastrophe_n_events_lower": cat.get("n_events_lower"),
        "catastrophe_bracket_inverted": (
            bool(inverted) if isinstance(inverted, (bool, np.bool_)) else None
        ),
    }


def _dynamics_resolution(summary: dict[str, Any]) -> dict[str, Any]:
    """Lift validated phase-resolution evidence into the flat QC block.

    Dynamics owns the observability arithmetic. QC does not rederive it from a
    rounded headline rate; it mirrors the recorded operands so a flag can state
    which quantities were withheld and which finite ceiling a reported
    catastrophe estimate approaches. Malformed legacy values remain unknown
    rather than becoming truthy warnings or numbers quoted in prose.
    """
    dynamics = summary.get("dynamics") if isinstance(summary, dict) else None
    if not isinstance(dynamics, dict):
        return {}

    out: dict[str, Any] = {}
    observability = dynamics.get("phase_observability")
    if isinstance(observability, dict):
        observable = observability.get("quantities_observable")
        if isinstance(observable, (bool, np.bool_)):
            out["dynamics_phase_quantities_observable"] = bool(observable)
        for source, target in (
            ("status", "dynamics_phase_observability_status"),
            ("reason", "dynamics_phase_observability_reason"),
        ):
            value = observability.get(source)
            if isinstance(value, str):
                out[target] = value
        for source, target in (
            (
                "max_pause_fitted_displacement_um",
                "dynamics_max_pause_fitted_displacement_um",
            ),
            (
                "fitted_displacement_noise_floor_um",
                "dynamics_fitted_displacement_noise_floor_um",
            ),
            ("max_raw_axis_excursion_um", "dynamics_max_raw_axis_excursion_um"),
            ("raw_excursion_floor_um", "dynamics_raw_excursion_floor_um"),
        ):
            value = _first_key(observability, (source,))
            if value is not None and value >= 0:
                out[target] = value

    min_intervals = _optional_count(dynamics.get("min_phase_intervals"))
    if min_intervals is not None and min_intervals >= 1:
        out["dynamics_min_phase_intervals"] = min_intervals
    track_intervals = _optional_count(dynamics.get("min_track_intervals"))
    if track_intervals is not None and track_intervals >= 1:
        out["dynamics_min_track_intervals"] = track_intervals
    ceiling = _first_key(dynamics, ("f_cat_max_observable_per_min",))
    if ceiling is not None and ceiling > 0:
        out["catastrophe_sampling_ceiling_per_min"] = ceiling
        basis = dynamics.get("f_cat_max_observable_basis")
        if basis in ("phase_minimum", "comet_track_minimum"):
            out["catastrophe_sampling_ceiling_basis"] = basis

    catastrophe = dynamics.get("catastrophe")
    if isinstance(catastrophe, dict):
        near = catastrophe.get("near_observable_ceiling")
        exceeds = catastrophe.get("exceeds_observable_ceiling")
        if isinstance(near, (bool, np.bool_)):
            out["catastrophe_near_sampling_ceiling"] = bool(near)
        if isinstance(exceeds, (bool, np.bool_)):
            out["catastrophe_exceeds_sampling_ceiling"] = bool(exceeds)
    phase_sampling = dynamics.get("phase_sampling_resolution")
    if isinstance(phase_sampling, dict):
        suspected = phase_sampling.get("sampling_collapse_suspected")
        if isinstance(suspected, (bool, np.bool_)):
            out["catastrophe_sampling_collapse_suspected"] = bool(suspected)
        for source, target in (
            (
                "raw_axis_reversals_above_floor",
                "dynamics_raw_axis_reversals_above_floor",
            ),
            (
                "resolved_direction_reversals",
                "dynamics_resolved_direction_reversals",
            ),
            (
                "unresolved_direction_reversals",
                "dynamics_unresolved_direction_reversals",
            ),
        ):
            value = _optional_count(phase_sampling.get(source))
            if value is not None:
                out[target] = value
        step_floor = _first_key(
            phase_sampling, ("raw_step_displacement_floor_um",)
        )
        if step_floor is not None and step_floor >= 0:
            out["dynamics_raw_step_displacement_floor_um"] = step_floor
        noise_floor = _first_key(phase_sampling, ("raw_step_noise_floor_um",))
        if noise_floor is not None and noise_floor >= 0:
            out["dynamics_raw_step_noise_floor_um"] = noise_floor
        floor_basis = phase_sampling.get("reversal_floor_basis")
        if isinstance(floor_basis, str):
            out["dynamics_reversal_floor_basis"] = floor_basis
    frequency = summary.get("catastrophe_freq_per_min")
    if isinstance(frequency, dict):
        upper = _first_key(frequency, ("upper",))
        if upper is not None and upper >= 0:
            out["catastrophe_freq_upper_per_min"] = upper
    return out


def _qc_scope(result: Result) -> tuple[Result, str]:
    """Return a read-only table view for the declared QC population.

    Curation keeps rejected tracks in the result so a reviewer can inspect and
    undo them. Its ``params.curation.qc_scope`` declaration says whether those
    audit rows belong in scientific QC. Filtering a shallow Result copy here
    keeps every source table and its attrs unchanged while making a reassessment
    of a read-back curated file agree with the curation-time assessment.
    """
    params = result.params if isinstance(result.params, dict) else {}
    curation = params.get("curation") if isinstance(params, dict) else None
    scope = (
        "non_rejected"
        if isinstance(curation, dict) and curation.get("qc_scope") == "non_rejected"
        else "all_tracks"
    )
    if scope != "non_rejected":
        return result, scope

    rejected_ids: set[int] = set()
    stats = result.track_stats
    if (
        stats is not None
        and not stats.empty
        and "track_id" in stats.columns
        and "status" in stats.columns
    ):
        for track_id, status in zip(
            stats["track_id"].to_numpy(),
            stats["status"].to_numpy(),
            strict=True,
        ):
            if isinstance(status, str) and status == "rejected":
                try:
                    rejected_ids.add(int(track_id))
                except (TypeError, ValueError, OverflowError):
                    continue
    if isinstance(curation, dict) and isinstance(curation.get("track_status"), dict):
        for track_id, status in curation["track_status"].items():
            if status != "rejected":
                continue
            try:
                rejected_ids.add(int(track_id))
            except (TypeError, ValueError, OverflowError):
                continue
    if not rejected_ids:
        return result, scope

    scoped = copy(result)
    if scoped.points is not None and "track_id" in scoped.points.columns:
        scoped.points = scoped.points.loc[
            ~scoped.points["track_id"].isin(rejected_ids)
        ].copy(deep=True)
    if scoped.track_stats is not None and "track_id" in scoped.track_stats.columns:
        scoped.track_stats = scoped.track_stats.loc[
            ~scoped.track_stats["track_id"].isin(rejected_ids)
        ].copy(deep=True)
    if scoped.segments is not None and "track_id" in scoped.segments.columns:
        scoped.segments = scoped.segments.loc[
            ~scoped.segments["track_id"].isin(rejected_ids)
        ].copy(deep=True)
        scoped.segments.attrs = deepcopy(getattr(result.segments, "attrs", {}) or {})
    return scoped, scope


def _analysis_region_block(
    params: Mapping[str, Any], summary: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """``qc.analysis_region``: what a region-restricted run covered.

    Read from ``params.roi`` (geometry, detection counts) and
    ``summary.analysis_region`` (area), so a result read back from JSON is
    assessed exactly as the run that wrote it. ``None`` for a whole-field run.
    """
    roi = params.get("roi") if isinstance(params, Mapping) else None
    area = summary.get("analysis_region") if isinstance(summary, Mapping) else None
    if not isinstance(roi, Mapping) and not isinstance(area, Mapping):
        return None
    roi = roi if isinstance(roi, Mapping) else {}
    area = area if isinstance(area, Mapping) else {}
    polygons = roi.get("polygons_yx")
    dynamics_summary = summary.get("dynamics") if isinstance(summary, Mapping) else None
    terminations = (
        ((dynamics_summary or {}).get("catastrophe") or {}).get("terminations") or {}
        if isinstance(dynamics_summary, Mapping)
        else {}
    )
    return {
        "n_polygons": (
            area.get("n_polygons")
            if area.get("n_polygons") is not None
            else (len(polygons) if isinstance(polygons, list) else None)
        ),
        "area_px2": _first_key(area, ("area_px2",)),
        "area_um2": _first_key(area, ("area_um2",)),
        "field_area_px2": _first_key(area, ("field_area_px2",)),
        "fraction_of_field": _first_key(area, ("fraction_of_field",)),
        "n_detections_before_roi": _optional_count(roi.get("n_detections_before_roi")),
        "n_detections_outside_roi": _optional_count(roi.get("n_detections_outside_roi")),
        "boundary_px": _first_key(roi, ("boundary_px",)),
        "exit_extrapolation_frames": _optional_count(roi.get("exit_extrapolation_frames")),
        "n_tracks_ending_at_region_boundary": (
            _optional_count(terminations.get("region_boundary"))
            if isinstance(terminations, Mapping)
            else None
        ),
    }


def _detection_checks_block(
    detect_params: Any, mean_snr: Optional[float]
) -> Optional[dict[str, Any]]:
    """``qc.detection_checks``: which detector checks could run on supplied detections.

    mtrack's detector checks read its own detector's response. Threshold
    sensitivity needs the count-versus-threshold sweep that only mtrack's
    auto-parameter step measures, so it can never be assessed from a table.
    Mean SNR can, when the table carried an ``snr`` column. ``None`` for
    detections mtrack made itself.
    """
    if not isinstance(detect_params, Mapping) or detect_params.get("source") != "external":
        return None
    detector = detect_params.get("detector")
    detector = detector if isinstance(detector, Mapping) else {}
    name = detector.get("name") or detect_params.get("method")
    # A table can carry an snr column and still give no mean: the region may
    # leave no row, every value may be empty, or the table may have no rows.
    columns_used = detect_params.get("columns_used")
    has_snr_column = isinstance(columns_used, (list, tuple)) and "snr" in columns_used
    if mean_snr is not None:
        mean_snr_state = "computed_from_supplied_snr"
    elif has_snr_column:
        mean_snr_state = "no_finite_values"
    else:
        mean_snr_state = "not_assessable"
    position_check = detect_params.get("position_check")
    positions_passed = isinstance(position_check, Mapping) and position_check.get("status") == "passed"
    return {
        "source": "external",
        "detector": name if isinstance(name, str) else None,
        "detector_version": (
            detector.get("version") if isinstance(detector.get("version"), str) else None
        ),
        "mean_snr": mean_snr_state,
        "threshold_sensitivity": "not_assessable",
        # interop.check_positions_on_image: the supplied points lie on this
        # movie's signal, and not on it with x and y swapped or a frame off.
        **({"positions_on_movie": "passed"} if positions_passed else {}),
    }


def _lead(opening: str, explanation: str) -> str:
    """A flag message: one plain sentence first, then the explanation unchanged.

    A first-time reader reads the first sentence and stops, so it says in a
    biologist's words what was found and what it means for the numbers,
    in at most 15 words and with no term the explanation has not defined yet.
    It must be true on every path that raises the flag, so a flag with several
    causes gets one opening per cause.
    ``python/tests/test_flag_messages_open_with_one_plain_sentence.py`` walks
    every flag and holds each opening to that.
    """
    return f"{opening} {explanation}"


# Covers threshold-dependent counts and saved results that record a sweep without a
# plateau.
_THRESHOLD_DEPENDENT_OPENING = (
    "The detection threshold is not settled; set it by counting comets in the detection overlay."
)
_DRIFT_NOT_ESTIMABLE_OPENING = (
    "Stage drift could not be measured reliably; leave drift correction off."
)


def _detection_quality_flag(checks: Mapping[str, Any]) -> Flag:
    name = checks.get("detector") or "an external detector"
    version = checks.get("detector_version")
    label = f"{name} {version}" if version else str(name)
    if checks.get("mean_snr") == "computed_from_supplied_snr":
        snr_text = (
            "Supplied SNR must mean peak over local background noise"
        )
    elif checks.get("mean_snr") == "no_finite_values":
        snr_text = (
            "SNR unavailable: no finite analysed snr values"
        )
    else:
        snr_text = (
            "SNR unavailable: no snr column"
        )
    return Flag(
        "warn",
        "detection_quality_unassessed",
        _lead(
            # The clause before "; " is the growth line's caveat: it carries both halves.
            "Positions match the movie, but the detector's spot choices are unchecked; review the overlay."
            if checks.get("positions_on_movie") == "passed" else
            "Another tool made these detections, which mtrack cannot check; count comets in the detection overlay.",
            f"Supplier: {label}; recall/precision unchecked. Threshold sensitivity needs "
            f"the detector's own sweep; a table cannot establish it. {snr_text}.",
        ),
    )


def _percent_half_up(value: float) -> str:
    """One-decimal percentage rounded as the connector rounds it.

    The connector prints ``Math.round(value * 10) / 10``. For a non-negative
    value, ``math.floor(value * 10 + 0.5) / 10`` performs the same double
    operations, so both print 12.4 for 12.35, whose double lies just below
    12.35 and which the exact decimal value would round to 12.3. Unlike the
    connector, this keeps the ".0" of a whole percentage."""
    return f"{math.floor(value * 10 + 0.5) / 10:.1f}"


def _shape_text(shapes: Any, n_polygons: Any) -> str:
    """Name the region's shapes as recorded in ``params.roi.shapes``."""
    if isinstance(shapes, (list, tuple)) and shapes and all(
        shape in ("rectangle", "polygon") for shape in shapes
    ):
        parts = []
        for kind in ("rectangle", "polygon"):
            count = sum(1 for shape in shapes if shape == kind)
            if count:
                parts.append(f"{count} {kind}{'s' if count != 1 else ''}")
        return " and ".join(parts)
    if isinstance(n_polygons, int):
        return f"{n_polygons} polygon{'s' if n_polygons != 1 else ''}"
    return "a region"


def _roi_restricted_flag(
    region: Mapping[str, Any],
    *,
    comet_mode: Any,
    n_segments: int,
    shapes: Optional[Sequence[str]] = None,
    sweep_counts_quoted: bool = False,
) -> Flag:
    fraction = region.get("fraction_of_field")
    area_px2 = region.get("area_px2")
    area_um2 = region.get("area_um2")
    n_polygons = region.get("n_polygons")
    coverage = (
        f"{_percent_half_up(fraction * 100)}%"
        if isinstance(fraction, (int, float)) and math.isfinite(fraction)
        else "unknown fraction"
    )
    area_text = ""
    if isinstance(area_px2, (int, float)) and math.isfinite(area_px2):
        area_text = f" ({area_px2:.0f} px²"
        if isinstance(area_um2, (int, float)) and math.isfinite(area_um2):
            area_text += f", {area_um2:.1f} µm²"
        area_text += ")"
    shape_text = _shape_text(shapes, n_polygons)
    outside = region.get("n_detections_outside_roi")
    before = region.get("n_detections_before_roi")
    dropped = (
        f" {outside} of {before} detections lay outside."
        if isinstance(outside, int) and isinstance(before, int)
        else ""
    )
    message = (
        f"{shape_text.capitalize()}, covering {coverage} of the field{area_text}.{dropped}"
        + (
            " Threshold-sweep counts cover the whole field."
            if sweep_counts_quoted
            else ""
        )
    )
    if comet_mode and n_segments > 0:
        n_boundary = region.get("n_tracks_ending_at_region_boundary")
        message += (
            f" {n_boundary} endings near the boundary are censored; "
            if isinstance(n_boundary, int)
            else " Endings near the boundary are censored; "
        ) + (
            "the termination estimates lose that band's growth time, the lower keeps it. "
            "Cortex exclusion underestimates catastrophe."
        )
    return Flag(
        "info",
        "roi_restricted",
        _lead(
            "Region of interest only; divide per-area values by its area.",
            message,
        ),
    )


def _floor_segment_count(summary: Mapping[str, Any]) -> Optional[int]:
    """The growth-segment count ``few_tracks`` reads.

    A finite median whose recorded count is zero or not a whole number reads as
    zero, so the flag fires and :mod:`mtrack.trust` withholds the rate; before,
    such a count became None and a run with 20 or more tracks stayed usable.
    """
    n = growth_segment_count(summary)
    if n is None and too_few_growth_segments(summary):
        return 0
    return n


def assess(
    result: Result,
    *,
    linking_distance_px: Optional[float] = None,
    min_track_length_frames: Optional[int] = None,
    drift_px_per_frame: Optional[Sequence[float]] = None,
    drift_corrected: Optional[bool] = None,
    mean_snr: Optional[float] = None,
    comet_mode: Optional[bool] = None,
    assay: str = "unknown",
    drift_estimable: Optional[bool] = None,
    drift_reject_reason: Optional[str] = None,
    path_length_inflation: Optional[float] = None,
    border_px: float = 5.0,
    short_track_fraction: float = DEFAULT_THRESHOLDS["short_track_fraction"],
    linking_permissive_factor: float = DEFAULT_THRESHOLDS["linking_permissive_factor"],
    min_mean_snr: float = DEFAULT_THRESHOLDS["min_mean_snr"],
    max_detection_count_log_slope: float = DEFAULT_THRESHOLDS[
        "max_detection_count_log_slope"
    ],
    max_drift_px_per_frame: float = DEFAULT_THRESHOLDS["max_drift_px_per_frame"],
    min_analysed_tracks: int = DEFAULT_THRESHOLDS["min_analysed_tracks"],
    reference_speed_um_min: float = DEFAULT_THRESHOLDS["reference_speed_um_min"],
    max_gate_speed_factor: float = DEFAULT_THRESHOLDS["max_gate_speed_factor"],
    histogram_bins: Sequence[int] = DEFAULT_THRESHOLDS["histogram_bins"],
    max_path_length_inflation: float = DEFAULT_THRESHOLDS["max_path_length_inflation"],
    min_reliable_path_speed_straightness: float = DEFAULT_THRESHOLDS[
        "min_reliable_path_speed_straightness"
    ],
    max_gap_fraction: float = DEFAULT_THRESHOLDS["max_gap_fraction"],
    suspect_merge_fraction: float = DEFAULT_THRESHOLDS["suspect_merge_fraction"],
    max_in_gate_competitor_fraction: float = DEFAULT_THRESHOLDS[
        "max_in_gate_competitor_fraction"
    ],
    append_flags: bool = True,
) -> dict[str, Any]:
    """Build the ``qc`` block and optionally attach its flags to ``result``.

    Everything is read off ``result`` — ``points``, ``detections``,
    ``track_stats``, ``segments``, ``summary``, ``params``, ``calib``,
    ``source`` — so a caller normally passes nothing else. The keyword arguments
    exist for two cases: overriding a value the pipeline did not record (the
    linking distance in particular, see ``_LINK_DISTANCE_KEYS``), and moving a
    threshold for a deliberately unusual dataset.

    Parameters
    ----------
    linking_distance_px
        The gate the linker actually used, in source pixels. Looked up in
        ``result.params["link"]`` when omitted; when it cannot be found, the
        field is ``None`` and ``linking_too_permissive`` is not evaluated —
        never guessed.
    min_track_length_frames
        The min-length filter that produced ``n_tracks_analysed``. Read from
        ``result.summary`` or ``result.params["link"]`` when omitted, else 5.
    drift_px_per_frame, drift_corrected
        Override ``result.params["preprocess"]["drift_px_per_frame"]`` and
        ``["drift"]["applied"]``.
    mean_snr
        Override the mean of ``result.detections["snr"]``.
    comet_mode
        Override the comet-mode detection used for ``segments_from_comets``;
        normally read from ``result.summary["dynamics"]`` or from
        ``result.segments.attrs``.
    append_flags
        Replace the QC-owned flags in ``result.flags`` (de-duplicated by code).
        The returned dict always contains them under ``"flags"`` regardless.
        With the default ``True``, this is the only mutation ``assess`` makes;
        ``False`` leaves the input result untouched.

    Mutations
    ---------
    QC never changes measurement tables or summaries. It computes a
    ``path_speed_report`` containing the raw and QC-qualified medians and the
    counts behind each population. Use :func:`reportable_track_stats` and
    :func:`reportable_summary` when a consumer needs a derived view with the
    unreliable path-speed fields withheld. This keeps the measured source
    values available for audit and makes reassessment with different thresholds
    order-independent.

    Returns
    -------
    dict
        The contract's ``qc`` keys, plus the extra diagnostics named in this
        module's docstring and a ``verdict`` string.
    """
    flag_target = result
    result, population_scope = _qc_scope(result)

    # These controls decide whether warnings are emitted. NaN makes every
    # comparison false, while bool/string coercion can silently move a boundary;
    # both failure modes produce a confident-looking but scientifically weaker
    # QC block. Validate the entire request before mutating track statistics or
    # appending flags.
    append_flags = _qc_boolean(append_flags, "append_flags")
    if linking_distance_px is not None:
        linking_distance_px = _qc_number(
            linking_distance_px, "linking_distance_px", minimum=0.0
        )
    if min_track_length_frames is not None:
        min_track_length_frames = _qc_integer(
            min_track_length_frames, "min_track_length_frames", minimum=1
        )
    if mean_snr is not None:
        mean_snr = _qc_number(mean_snr, "mean_snr")
    if comet_mode is not None:
        comet_mode = _qc_boolean(comet_mode, "comet_mode")
    if drift_estimable is not None:
        drift_estimable = _qc_boolean(drift_estimable, "drift_estimable")
    if drift_corrected is not None:
        drift_corrected = _qc_boolean(drift_corrected, "drift_corrected")
    if drift_px_per_frame is not None:
        finite_drift = _finite_pair(drift_px_per_frame)
        if finite_drift is None:
            raise ValueError(
                "drift_px_per_frame must be a finite two-element numeric sequence"
            )
        drift_px_per_frame = finite_drift
    if path_length_inflation is not None:
        path_length_inflation = _qc_number(
            path_length_inflation, "path_length_inflation", minimum=0.0
        )
    border_px = _qc_number(border_px, "border_px", minimum=0.0)
    short_track_fraction = _qc_number(
        short_track_fraction, "short_track_fraction", minimum=0.0, maximum=1.0
    )
    linking_permissive_factor = _qc_number(
        linking_permissive_factor, "linking_permissive_factor", minimum=0.0
    )
    min_mean_snr = _qc_number(min_mean_snr, "min_mean_snr", minimum=0.0)
    max_detection_count_log_slope = _qc_number(
        max_detection_count_log_slope,
        "max_detection_count_log_slope",
        minimum=0.0,
    )
    max_drift_px_per_frame = _qc_number(
        max_drift_px_per_frame, "max_drift_px_per_frame", minimum=0.0
    )
    min_analysed_tracks = _qc_integer(
        min_analysed_tracks, "min_analysed_tracks", minimum=0
    )
    reference_speed_um_min = _qc_number(
        reference_speed_um_min, "reference_speed_um_min", minimum=0.0
    )
    max_gate_speed_factor = _qc_number(
        max_gate_speed_factor, "max_gate_speed_factor", minimum=0.0
    )
    histogram_bins = _qc_histogram_bins(histogram_bins)
    max_path_length_inflation = _qc_number(
        max_path_length_inflation, "max_path_length_inflation", minimum=1.0
    )
    min_reliable_path_speed_straightness = _qc_number(
        min_reliable_path_speed_straightness,
        "min_reliable_path_speed_straightness",
        minimum=0.0,
        maximum=1.0,
    )
    max_gap_fraction = _qc_number(
        max_gap_fraction, "max_gap_fraction", minimum=0.0, maximum=1.0
    )
    suspect_merge_fraction = _qc_number(
        suspect_merge_fraction,
        "suspect_merge_fraction",
        minimum=0.0,
        maximum=1.0,
    )
    max_in_gate_competitor_fraction = _qc_number(
        max_in_gate_competitor_fraction,
        "max_in_gate_competitor_fraction",
        minimum=0.0,
        maximum=1.0,
    )

    calib: Calibration = result.calib
    px_um = float(calib.pixel_size_um)
    dt_s = float(calib.frame_interval_s)
    px_calibration, dt_calibration = _calibration_axis_status(calib)
    spatial_calibrated = px_calibration in {"metadata", "user", "provided"}
    temporal_calibrated = dt_calibration in {"metadata", "user", "provided"}
    physical_rate_calibrated = spatial_calibrated and temporal_calibrated
    params = result.params if isinstance(result.params, dict) else {}
    link_params = params.get("link", {}) if isinstance(params, dict) else {}
    curation_params = params.get("curation", {}) if isinstance(params, dict) else {}
    pre_params = params.get("preprocess", {}) if isinstance(params, dict) else {}
    detect_params = params.get("detect", {}) if isinstance(params, dict) else {}
    suggestion = params.get("detect_suggestion") if isinstance(params, dict) else None
    summary = result.summary if isinstance(result.summary, dict) else {}
    dynamics_params = params.get("dynamics", {}) if isinstance(params, dict) else {}

    # ---- counts
    lengths = _track_lengths(result.points)
    n_tracks_in_points = int(lengths.size)
    if result.points is not None and "track_id" in result.points.columns:
        point_ids = pd.to_numeric(result.points["track_id"], errors="coerce").to_numpy(
            dtype=float
        )
        scope_track_ids = {
            int(track_id) for track_id in point_ids if math.isfinite(track_id)
        }
    else:
        scope_track_ids = set()
    # How many detections this run made, and — separately — whether that is
    # known at all. Four states, and conflating any two of them produces a
    # false claim:
    #
    # * The table has rows. Direct evidence; use it.
    # * The table is empty and the summary records a count. An empty table means
    #   two different things and `io.read_result` cannot tell them apart:
    #   `--no-detections` omits the table from the document and the reader
    #   materialises an empty frame for it, so "we looked and found none" and
    #   "we never saved what we found" arrive identical. The recorded count is
    #   what survives that round trip, and it is the discriminator. Without this,
    #   re-assessing a re-read `--no-detections` result reports a run with 167
    #   detections and 11 analysed tracks as having measured nothing.
    # * The table is empty and the summary's count is an explicit ``None``.
    #   ``curation`` writes that on purpose when an imported result omitted the
    #   table — "a historical count cannot be reconstructed and must become
    #   null, not stale". That is genuinely unknown, and `no_detections` must
    #   not claim zero there.
    # * The table was never written and nothing else recorded a count.
    #   ``Result.detections_present`` is the only witness to this: the tables
    #   here are never ``None``, so a document with ``"detections": null`` reads
    #   back byte-identical to one with ``"detections": []``. Absent that check,
    #   `write_result(include_detections=False)` -> `read_result` produced a
    #   `no_detections` flag reading "The detector produced 0 detections, so this
    #   run measured nothing" for a detector run whose output was simply never
    #   saved — asserting a measurement that did not happen, which is the third
    #   rule at the top of this module.
    #
    # Both unknowns are checked, not just the newer one. `detections_present`
    # alone would restore the curation case above to a claimed zero: the two
    # signals are independent, so the count is known only when neither denies it.
    n_detections = int(len(result.detections)) if result.detections is not None else 0
    recorded_n_detections = _optional_count(summary.get("n_detections"))
    if n_detections:
        detections_known = True
    elif recorded_n_detections is not None:
        n_detections = int(recorded_n_detections)
        detections_known = True
    else:
        detections_known = bool(result.detections_present) and "n_detections" not in summary
    n_track_points = int(len(result.points)) if result.points is not None else 0
    if n_track_points and "gap" in result.points.columns:
        gap_mask = result.points["gap"].to_numpy(dtype=bool)
        n_gap_points = int(gap_mask.sum())
        n_tracks_with_gaps = int(
            result.points.loc[gap_mask, "track_id"].nunique()
        )
    else:
        n_gap_points = 0
        n_tracks_with_gaps = 0
    fraction_gap_points = (
        n_gap_points / n_track_points if n_track_points else None
    )

    if min_track_length_frames is None:
        min_track_length_frames = summary.get("min_track_length_frames")
    if min_track_length_frames is None:
        min_track_length_frames = _first_key(
            link_params, ("min_track_length_frames", "min_track_length", "min_frames")
        )
    if min_track_length_frames is None:
        min_track_length_frames = DEFAULT_THRESHOLDS["min_track_length_frames"]
    min_len = int(min_track_length_frames)

    # The pipeline stores only survivors in Result.points.  Its additive
    # n_tracks_before_filter record is therefore the only way QC can see the
    # discarded population.  Older and manually-built Results may omit it; a
    # summary count is a valid fallback, but the current point count is NOT.
    # Treating survivors as the original population is the blind spot that made
    # 27/125 look like "27 of 27 passed".
    recorded_before = _optional_count(
        link_params.get("n_tracks_before_filter")
        if isinstance(link_params, dict)
        else None
    )
    count_source = (
        "params.link.n_tracks_before_filter" if recorded_before is not None else "unknown"
    )
    if recorded_before is None:
        summary_before = _optional_count(summary.get("n_tracks"))
        # A larger summary count proves a discarded population existed.  An
        # equal count does not prove zero removals: dynamics builds summaries
        # from whatever points it receives and therefore writes the post-filter
        # count into n_tracks on manually assembled Results.
        if summary_before is not None and int(summary_before) > n_tracks_in_points:
            recorded_before = summary_before
            count_source = "summary.n_tracks"

    curated_before = _optional_count(
        curation_params.get("n_tracks_before")
        if isinstance(curation_params, dict)
        else None
    )
    curated_after = _optional_count(
        curation_params.get("n_tracks_after")
        if isinstance(curation_params, dict)
        else None
    )
    has_curation_counts = (
        curated_before is not None
        and curated_after is not None
        and int(curated_after) == n_tracks_in_points
    )

    n_short_in_points = (
        int(np.sum(lengths < min_len)) if n_tracks_in_points else 0
    )
    min_displacement_px = _first_key(link_params, ("min_displacement_px",))
    min_displacement_px = (
        float(min_displacement_px) if min_displacement_px is not None else 0.0
    )

    table_is_prefilter = False
    count_note: Optional[str] = None
    n_before: Optional[int]
    n_removed: Optional[int]
    if recorded_before is not None:
        candidate = int(recorded_before)
        comparison_count = (
            int(curated_before) if has_curation_counts else n_tracks_in_points
        )
        if candidate < comparison_count:
            # Contradictory provenance is not repaired by silently choosing a
            # denominator.  Keep the count unknown and say why.
            n_before = None
            n_removed = None
            count_source = "inconsistent"
            count_note = (
                f"recorded pre-filter count {candidate} is smaller than the "
                f"{comparison_count} tracks present before curation"
            )
        elif (
            candidate == comparison_count
            and n_short_in_points
            and not has_curation_counts
        ):
            # A caller handed QC the unfiltered table.  The short population is
            # directly visible, so no metadata is needed to count it.
            table_is_prefilter = True
            n_before = n_tracks_in_points
            n_removed = n_short_in_points
            count_source = "points_include_below-filter_tracks"
        else:
            n_before = candidate
            n_removed = candidate - comparison_count
    elif n_short_in_points:
        # Manually constructed, explicitly unfiltered results remain useful:
        # the point table itself contains both populations.
        table_is_prefilter = True
        n_before = n_tracks_in_points
        n_removed = n_short_in_points
        count_source = "points_include_below-filter_tracks"
    else:
        n_before = None
        n_removed = None

    # A persisted summary can carry an explicit zero even when the linked
    # point table is still present (for example, a dynamics/statistics stage
    # filtered every track).  Do not reconstruct that denominator from point
    # rows and turn a known empty analysis population into "all tracks
    # analysed".  Only accept a finite whole count inside the known track
    # population; malformed in-memory summaries fall back to the table-derived
    # compatibility path below.
    recorded_analysed = _optional_count(summary.get("n_tracks_analysed"))
    # `n_before` is the linked population, which can be larger than the
    # filtered points table. An analysed count is the population represented by
    # the current points/statistics tables, so accepting a larger summary value
    # would make QC quote tracks that are not present in the result.
    analysed_upper = n_tracks_in_points
    if (
        recorded_analysed is not None
        and 0 <= recorded_analysed <= analysed_upper
    ):
        n_analysed = int(recorded_analysed)
    elif has_curation_counts:
        n_analysed = n_tracks_in_points
    elif table_is_prefilter:
        n_analysed = n_tracks_in_points - n_short_in_points
    else:
        n_analysed = n_tracks_in_points
    tracks_before_known = n_before is not None
    frac_removed = (
        (n_removed / n_before)
        if n_removed is not None and n_before is not None and n_before > 0
        else None
    )
    # With no displacement filter, every removed track failed length and the
    # reason count is exact.  When both filters were active the aggregate count
    # cannot be split after the rows are gone.
    n_removed_by_length = (
        n_removed
        if n_removed is not None and min_displacement_px <= 0
        else (n_short_in_points if table_is_prefilter else None)
    )
    n_tracks = n_before if n_before is not None else n_tracks_in_points

    # ---- steps and the sanity anchor
    steps = step_lengths_px(result.points)
    p95 = float(np.percentile(steps, 95)) if steps.size else None
    p50 = float(np.median(steps)) if steps.size else None
    p99 = float(np.percentile(steps, 99)) if steps.size else None
    smax = float(steps.max()) if steps.size else None
    expected_step = (
        reference_speed_um_min * (dt_s / 60.0) / px_um
        if physical_rate_calibrated
        else None
    )

    if linking_distance_px is None:
        linking_distance_px = _first_key(link_params, _LINK_DISTANCE_KEYS)
    link_px = None if linking_distance_px is None else float(linking_distance_px)
    link_method = link_params.get("method") if isinstance(link_params, dict) else None
    link_method = str(link_method) if isinstance(link_method, str) else None
    if link_method == "lap_motion":
        linking_gate_type = "displacement_and_prediction_residual"
        effective_linking_distance_px = link_px
        effective_linking_gate = (
            f"fixed {_fmt(link_px, 1)} px raw-displacement limit plus a prediction-"
            "residual cost gate of the same nominal radius; the angular cost can "
            "tighten the residual allowance"
        )
    elif link_px is not None and link_method in ("lap_brownian", "trackpy"):
        linking_gate_type = "displacement"
        effective_linking_distance_px = link_px
        effective_linking_gate = f"fixed {_fmt(link_px, 1)} px raw-displacement limit"
    else:
        linking_gate_type = "unknown"
        effective_linking_distance_px = None
        effective_linking_gate = (
            "unknown because the linker method or nominal distance was not recorded"
        )
    # The applied cap is the smaller of gap_max_speed_um_min and the caller's
    # max_speed_um_min. Documents written before the linker recorded it carry
    # only the gap-specific value, which was then the only cap applied.
    gap_speed_px = _first_key(
        link_params,
        ("gap_speed_cap_px_per_frame", "gap_max_speed_px_per_frame"),
    )
    if not physical_rate_calibrated:
        # This parameter is derived from a physical speed in the linker. Older
        # result documents may contain a value converted through fallback axes;
        # do not repeat it as an apparently independent pixel diagnostic.
        gap_speed_px = None
    elif gap_speed_px is None:
        gap_speed_um = _first_key(link_params, ("gap_max_speed_um_min",))
        if gap_speed_um is not None and px_um > 0 and dt_s > 0:
            gap_speed_px = gap_speed_um * (dt_s / 60.0) / px_um
    gap_speed_um_min = (
        None if gap_speed_px is None else gap_speed_px * px_um * 60.0 / dt_s
    )

    # ---- within-frame assignment ambiguity
    # Distances are measured independently in each frame, then pooled. Retain
    # every per-frame row because a crowded interval is more informative than a
    # run-wide aggregate and must not be averaged into silence.
    nn = within_frame_nearest_neighbour_diagnostics(
        result.detections, linking_distance_px=link_px
    )
    # The crowding trigger asks whether a same-frame neighbour could take a
    # comet's place. The motion linker scores a candidate by its distance from
    # the predicted position, so a neighbour farther than twice the p95
    # prediction residual from the true target lies farther from the
    # prediction than the target in about 95% of steps (triangle inequality)
    # and cannot win the assignment. On 24 simulated movies the gate-radius
    # measure withheld runs whose median was within 1% of truth; this radius
    # fired on none, and at 100 microtubules, where identities swap, the
    # median stayed within 6% of truth (docs/SCIENCE.md §5.7).
    crowding_radius_px, crowding_radius_source, residual_p95_px = (
        _crowding_radius(result.points, link_px, link_params)
    )
    crowding = (
        within_frame_nearest_neighbour_diagnostics(
            result.detections, linking_distance_px=crowding_radius_px
        )
        if crowding_radius_source == "prediction_residual"
        else nn
    )
    nn_spacing = nn["spacing_px"]
    nn_median = nn_spacing.get("median")
    gate_vs_nn_median = (
        link_px / nn_median
        if link_px is not None
        and nn_median is not None
        and float(nn_median) > _EPS
        else None
    )

    # ---- how much of the detection count the threshold decided
    #
    # `cli.track` records the whole suggestion at params["detect_suggestion"]
    # whenever ANY detection parameter was left to auto_params, so its threshold
    # is not necessarily the threshold the detector ran at: a caller can take the
    # suggested sigma and pass an explicit threshold_snr. A slope measured at a
    # threshold that was not used describes a run that did not happen, so every
    # field here stays null unless the two agree. They are also all null when
    # auto_params was off, which is the honest answer: nothing measured it.
    detection_threshold_snr = _first_key(detect_params, ("threshold_snr",))
    suggested_threshold = (
        _first_key(suggestion, ("threshold_snr",))
        if isinstance(suggestion, dict)
        else None
    )
    suggestion_was_used = (
        isinstance(suggestion, dict)
        and suggested_threshold is not None
        and detection_threshold_snr is not None
        and abs(suggested_threshold - detection_threshold_snr) <= 1e-9
    )
    if suggestion_was_used:
        detections_per_frame_at_threshold = _first_key(
            suggestion, ("detections_per_frame_at_threshold",)
        )
        detection_count_log_slope = _first_key(
            suggestion, ("detection_count_log_slope",)
        )
        slope_bracket_snr = _finite_pair(
            suggestion.get("detection_count_log_slope_bracket_snr")
        )
        slope_bracket_counts = _finite_pair(
            suggestion.get("detection_count_log_slope_bracket_detections_per_frame")
        )
        # `suggest_params` records `null_floor`. The `static_background*` values identify a
        # static-background estimate used when the count sweep has no plateau.
        source_value = suggestion.get("threshold_source")
        detection_threshold_source = (
            source_value if isinstance(source_value, str) else None
        )
    else:
        detections_per_frame_at_threshold = None
        detection_count_log_slope = None
        slope_bracket_snr = None
        slope_bracket_counts = None
        detection_threshold_source = None

    # ---- SNR
    if mean_snr is None and result.detections is not None and len(result.detections):
        if "snr" in result.detections.columns:
            v = pd.to_numeric(result.detections["snr"], errors="coerce").to_numpy()
            v = v[np.isfinite(v)]
            mean_snr = float(v.mean()) if v.size else None
    if mean_snr is None:
        mean_snr = _first_key(summary, ("mean_snr",))

    # ---- drift
    if drift_px_per_frame is None:
        d = pre_params.get("drift_px_per_frame") if isinstance(pre_params, dict) else None
        if isinstance(d, (list, tuple)) and len(d) == 2:
            drift_px_per_frame = [float(d[0]), float(d[1])]
    if drift_estimable is None:
        dd = pre_params.get("drift") if isinstance(pre_params, dict) else None
        if isinstance(dd, dict) and "estimable" in dd:
            drift_estimable = bool(dd["estimable"])
        elif isinstance(pre_params, dict) and "drift_estimable" in pre_params:
            drift_estimable = bool(pre_params["drift_estimable"])
    if drift_reject_reason is None and isinstance(pre_params, dict):
        drift_reject_reason = pre_params.get("drift_reject_reason")
    # A drift figure that failed its own checks must not be quoted: the remedy it
    # implies (shifting every frame) destroys the data. Absent an explicit
    # verdict from preprocess, a physically impossible magnitude is rejected here.
    drift_attempted = drift_px_per_frame is not None or drift_estimable is not None
    # QC validates the estimate against physical bounds itself, so it catches an
    # implausible input even when the upstream confidence signal is missing or
    # wrong. Two independent checks: per-frame magnitude, and the cumulative
    # shift against the size of the image it is supposed to have moved within.
    n_frames_src = int(getattr(result.source, "n_frames", 0) or 0)
    h_src = int(getattr(result.source, "height_px", 0) or 0)
    w_src = int(getattr(result.source, "width_px", 0) or 0)
    cum = pre_params.get("drift_total_px") if isinstance(pre_params, dict) else None
    cum_mag = None
    if isinstance(cum, (list, tuple)) and len(cum) == 2:
        cum_mag = float(math.hypot(float(cum[0]), float(cum[1])))
    elif drift_px_per_frame is not None and n_frames_src > 1:
        cum_mag = (
            math.hypot(float(drift_px_per_frame[0]), float(drift_px_per_frame[1]))
            * (n_frames_src - 1)
        )
    fov = float(min(h_src, w_src)) if h_src and w_src else None
    if (
        drift_estimable is not False
        and cum_mag is not None
        and fov
        and cum_mag > _MAX_CUMULATIVE_DRIFT_FRACTION_OF_FOV * fov
    ):
        drift_estimable = False
        drift_reject_reason = (
            f"cumulative shift of {cum_mag:.0f} px over {n_frames_src} frames is "
            f"{cum_mag / fov:.1f}x the {fov:.0f} px field of view; a stage that moved "
            "that far would have carried the sample out of frame, so the estimate is "
            "a random-walk artefact of phase correlation on sparse structure"
        )
        drift_px_per_frame = None

    if drift_estimable is None:
        if drift_px_per_frame is None:
            # Never attempted. Not the same thing as attempted and rejected: the
            # flag is for an estimate that failed its own checks, and firing it
            # because nobody asked for drift estimation is noise.
            drift_estimable = False
            drift_reject_reason = drift_reject_reason or "drift was not estimated"
        else:
            mag = math.hypot(float(drift_px_per_frame[0]), float(drift_px_per_frame[1]))
            if mag > _MAX_PLAUSIBLE_DRIFT_PX_PER_FRAME:
                drift_estimable = False
                drift_reject_reason = (
                    f"estimate of {mag:.1f} px/frame exceeds the "
                    f"{_MAX_PLAUSIBLE_DRIFT_PX_PER_FRAME:.0f} px/frame plausibility "
                    "bound; phase correlation on sparse comets has nothing to lock on"
                )
            else:
                drift_estimable = True
    if not drift_estimable:
        drift_px_per_frame = None
        if not drift_reject_reason:
            # Upstream rejected it without saying why. The reader still needs a
            # reason, and for this pipeline there is almost always the same one.
            drift_reject_reason = (
                "the drift estimator did not meet its confidence bound; phase "
                "cross-correlation needs extended texture to lock onto, and a comet "
                "channel is a handful of PSF-sized spots on noise, so there is often "
                "nothing correlatable between frames"
            )
    drift_list = (
        [float(drift_px_per_frame[0]), float(drift_px_per_frame[1])]
        if drift_px_per_frame is not None
        else None
    )
    drift_mag = float(math.hypot(*drift_list)) if drift_list is not None else None
    if drift_corrected is None:
        dd = pre_params.get("drift") if isinstance(pre_params, dict) else None
        if isinstance(dd, dict) and "applied" in dd:
            drift_corrected = bool(dd["applied"])
    if drift_corrected is None:
        drift_corrected = False

    # ---- comet mode
    #
    # Tri-state, and the third state is the whole point: this flag decides
    # whether shrinkage, rescue and dynamicity are observable at all, so a
    # guessed ``False`` does not mislabel a run — it presents unobservable
    # quantities as measured zeros.
    #
    # NOT fail-closed-by-raising, unlike `dynamics.compute_summary`, and the
    # asymmetry is deliberate. `cli._guarded` catches everything `assess` raises
    # and falls back to `cli._fallback_qc`, which emits a deliberately smaller
    # flag set — so raising here would leave a reader with FEWER warnings than
    # the wrong answer gives them. Raising is safe in `compute_summary` because
    # a skipped summary emits no numbers; a skipped QC emits no caveats, which is
    # the opposite polarity. The honest answer is recorded and propagated
    # instead, and `verdict` says so in as many words.
    if comet_mode is None:
        comet_mode = _recorded_comet_mode(summary, dynamics_params, result.segments)

    # The contract field is fixed at five frames.  It is exactly recoverable
    # from an unfiltered table, or from the pipeline's aggregate removed count
    # when the sole active filter was the five-frame minimum.  Otherwise null is
    # more honest than a histogram/fraction over survivors.
    if table_is_prefilter:
        frac_short_contract = (
            float(np.mean(lengths < 5)) if n_tracks_in_points else None
        )
    elif (
        frac_removed is not None
        and min_len == 5
        and min_displacement_px <= 0
    ):
        frac_short_contract = frac_removed
    else:
        frac_short_contract = None
    n_below_filter = n_removed
    frac_below_filter = frac_removed

    # --- geometry, for the over-merging detector
    geom = track_geometry(result.points)
    if len(geom):
        frac_suspect = float(geom["suspect_merge"].mean())
        frac_reversal = float((geom["max_turn_deg"] > 90.0).mean())
        med_straight = float(np.nanmedian(geom["straightness"].to_numpy(dtype=float)))
        med_step_ratio = float(np.nanmedian(geom["max_step_ratio"].to_numpy(dtype=float)))
    else:
        frac_suspect = frac_reversal = None
        med_straight = med_step_ratio = None

    # --- path-length inflation. The result-level diagnostic is the population
    # median, but a minority of stationary jitterers can sit above the threshold
    # while that median remains clean. Record the affected IDs; the reportable
    # view helper withholds their path-derived speed statistics on a copy.
    per_track_inflation = _per_track_path_length_inflation(result.points)
    if path_length_inflation is None:
        path_length_inflation = (
            float(np.median(per_track_inflation.to_numpy(dtype=float)))
            if not per_track_inflation.empty
            else None
        )
    high_inflation_candidates = set(
        per_track_inflation[
            per_track_inflation > float(max_path_length_inflation)
        ].index.astype(int)
    )
    straightness_by_id = (
        geom.set_index("track_id")["straightness"].to_dict() if len(geom) else {}
    )
    unreliable_candidates = {
        track_id
        for track_id in high_inflation_candidates
        if (
            math.isfinite(float(straightness_by_id.get(track_id, np.nan)))
            and float(straightness_by_id[track_id])
            < float(min_reliable_path_speed_straightness)
        )
    }
    high_inflation_track_ids: list[int] = []
    unreliable_track_ids: list[int] = []
    n_track_speeds = 0
    stats_id_values = np.zeros(0, dtype=float)
    speed_values = np.zeros(0, dtype=float)
    if result.track_stats is not None and len(result.track_stats):
        if "track_id" in result.track_stats.columns:
            stats_ids = pd.to_numeric(
                result.track_stats["track_id"], errors="coerce"
            )
            stats_id_values = stats_ids.to_numpy(dtype=float)
            finite_ids = {
                int(v) for v in stats_id_values if math.isfinite(v)
            }
            if len(finite_ids) != sum(math.isfinite(v) for v in stats_id_values):
                raise ValueError(
                    "result.track_stats track_id values must be unique for QC"
                )
            high_inflation_track_ids = sorted(
                high_inflation_candidates & finite_ids
            )
            unreliable_track_ids = sorted(unreliable_candidates & finite_ids)
            n_track_speeds = len(finite_ids)
            speed_values = np.full(stats_id_values.shape, np.nan, dtype=float)
            if "mean_speed_um_min" in result.track_stats.columns:
                speed_values = pd.to_numeric(
                    result.track_stats["mean_speed_um_min"], errors="coerce"
                ).to_numpy(dtype=float)
    n_unreliable_speeds = len(unreliable_track_ids)
    n_high_inflation = len(high_inflation_track_ids)
    fraction_unreliable_speeds = (
        n_unreliable_speeds / n_track_speeds if n_track_speeds else None
    )

    # --- accumulated path-speed descriptor and fitted biological headline
    # The source table is a measurement, so QC must never null cells in it. The
    # report is computed from a boolean mask and the two derived view helpers
    # apply that mask to a copy only when a caller explicitly requests one.
    finite_id_mask = np.isfinite(stats_id_values)
    finite_speed_mask = np.isfinite(speed_values)
    calibrated_speed_mask = (
        finite_id_mask
        & finite_speed_mask
        & np.array(
            [
                math.isfinite(track_id) and int(track_id) in scope_track_ids
                for track_id in stats_id_values
            ],
            dtype=bool,
        )
        if physical_rate_calibrated
        else np.zeros(speed_values.shape, dtype=bool)
    )
    considered_ids = {
        int(track_id)
        for track_id in stats_id_values[calibrated_speed_mask]
    }
    unreliable_set = set(unreliable_track_ids)
    excluded_ids = sorted(considered_ids & unreliable_set)
    eligible_ids = sorted(considered_ids - unreliable_set)
    n_tracks_unavailable = len(scope_track_ids - considered_ids)
    raw_speed_values = speed_values[calibrated_speed_mask]
    reportable_speed_mask = calibrated_speed_mask & np.array(
        [
            math.isfinite(track_id)
            and int(track_id) not in unreliable_set
            and int(track_id) in scope_track_ids
            for track_id in stats_id_values
        ],
        dtype=bool,
    )
    reportable_speed_values = speed_values[reportable_speed_mask]
    raw_median_speed = (
        float(np.median(raw_speed_values)) if raw_speed_values.size else None
    )
    median_path_speed = (
        float(np.median(reportable_speed_values))
        if reportable_speed_values.size
        else None
    )
    path_speed_report = {
        "raw_median_um_min": raw_median_speed,
        "reportable_median_um_min": median_path_speed,
        "n_tracks_considered": int(len(considered_ids)),
        "n_tracks_eligible": int(len(eligible_ids)),
        "n_tracks_excluded": int(len(excluded_ids)),
        "n_tracks_unavailable": int(n_tracks_unavailable),
        "exclusion_reason": "path_speed_unreliable",
        "population_scope": population_scope,
    }
    growth_rate = summary.get("growth_rate_um_min") if physical_rate_calibrated else None
    median_growth_rate = growth_rate.get("median") if isinstance(growth_rate, dict) else None
    plausibility_speed = (
        median_growth_rate if median_growth_rate is not None else median_path_speed
    )
    plausibility_speed_source = (
        "fitted_growth_rate"
        if median_growth_rate is not None
        else "noise_sensitive_track_path_speed"
        if median_path_speed is not None
        else None
    )
    band = PLAUSIBLE_SPEED_UM_MIN.get(assay, PLAUSIBLE_SPEED_UM_MIN["unknown"])

    qc: dict[str, Any] = {
        "linking_distance_px": link_px,
        "linking_distance_um": (
            link_px * px_um
            if link_px is not None and spatial_calibrated
            else None
        ),
        "linking_method": link_method,
        "linking_gate_type": linking_gate_type,
        "effective_linking_distance_px": effective_linking_distance_px,
        "effective_linking_gate": effective_linking_gate,
        "gap_closing_max_speed_px_per_frame": gap_speed_px,
        "gap_closing_max_speed_um_min": gap_speed_um_min,
        "expected_step_px_at_20um_min": expected_step,
        "track_length_histogram": _histogram(lengths, histogram_bins),
        "track_length_histogram_population": (
            "pre_filter"
            if table_is_prefilter
            else "post_filter_survivors"
        ),
        "fraction_tracks_lt_5_frames": frac_short_contract,
        "drift_estimable": bool(drift_estimable),
        "drift_attempted": bool(drift_attempted),
        "drift_cumulative_px": cum_mag,
        "drift_cumulative_fraction_of_fov": (
            (cum_mag / fov) if (cum_mag is not None and fov) else None
        ),
        "drift_px_per_frame": drift_list,
        "drift_reject_reason": drift_reject_reason if not drift_estimable else None,
        "path_length_inflation": path_length_inflation,
        "confinement_ratio_median": med_straight,
        "mean_snr": mean_snr,
        # Detection abundance is the base every derived rate is computed from, so
        # how much of it the threshold decided is reported as a number and not
        # only inside a flag message.
        "detection_threshold_snr": detection_threshold_snr,
        "detections_per_frame_at_threshold": detections_per_frame_at_threshold,
        "detection_count_log_slope": detection_count_log_slope,
        "detection_count_log_slope_bracket_snr": slope_bracket_snr,
        "detection_count_log_slope_bracket_detections_per_frame": slope_bracket_counts,
        "detection_threshold_source": detection_threshold_source,
        # --- diagnostics beyond the contract's minimum
        # ``None`` when the count is unknown, never 0. The four states above
        # decide this; collapsing the last of them to zero here would put
        # ``qc.n_detections: 0`` in the same document as ``summary.n_detections:
        # null``, and a reader would reasonably believe the more specific one.
        "n_detections": n_detections if detections_known else None,
        "n_tracks": n_tracks,
        "n_tracks_in_points": n_tracks_in_points,
        "n_tracks_linked": n_before,
        "n_tracks_before_filter": n_before,
        "tracks_before_filter_known": tracks_before_known,
        "track_filter_count_source": count_source,
        "track_filter_count_note": count_note,
        "n_tracks_analysed": n_analysed,
        "n_track_points": n_track_points,
        "n_gap_points": n_gap_points,
        "n_tracks_with_gaps": n_tracks_with_gaps,
        "fraction_gap_points": fraction_gap_points,
        "n_tracks_below_filter": n_below_filter,
        "n_tracks_removed_by_filter": n_removed,
        "n_tracks_removed_by_length_filter": n_removed_by_length,
        "min_track_length_frames": min_len,
        "min_displacement_px": min_displacement_px,
        "fraction_tracks_below_filter": frac_below_filter,
        "fraction_tracks_removed_by_filter": frac_removed,
        # Historical QC key: this is accumulated path speed, retained as a
        # linking/geometry diagnostic. The canonical human-facing result key is
        # summary.median_path_speed_um_min.
        "median_speed_um_min": median_path_speed,
        "path_speed_report": path_speed_report,
        "n_tracks_high_path_inflation": n_high_inflation,
        "high_path_inflation_track_ids": high_inflation_track_ids,
        "n_tracks_path_speed_unreliable": n_unreliable_speeds,
        "fraction_tracks_path_speed_unreliable": fraction_unreliable_speeds,
        "path_speed_unreliable_track_ids": unreliable_track_ids,
        "assay": assay,
        "plausible_growth_um_min": (
            list(band["growth"]) if physical_rate_calibrated else None
        ),
        "assay_label": band["label"],
        "frequency_reference_available": assay in FREQUENCY_REFERENCE_AVAILABLE,
        "border_terminations": (
            (summary.get("dynamics", {}) or {})
            .get("catastrophe", {})
            .get("terminations", {})
            .get("border")
            if isinstance(summary.get("dynamics"), dict)
            else None
        ),
        **_catastrophe_bracket(summary),
        **_dynamics_resolution(summary),
        "border_px": border_px,
        "fraction_tracks_suspect_merge": frac_suspect,
        "fraction_tracks_with_reversal": frac_reversal,
        "median_max_step_ratio": med_step_ratio,
        "median_step_px": p50,
        "p95_step_px": p95,
        "p99_step_px": p99,
        "max_step_px": smax,
        "n_steps": int(steps.size),
        "linking_gate_vs_p95_step": (
            None if (link_px is None or not p95) else link_px / p95
        ),
        "linking_gate_vs_expected_step": (
            None if (link_px is None or not expected_step) else link_px / expected_step
        ),
        "linking_distance_um_min": (
            link_px * px_um * 60.0 / dt_s
            if link_px is not None and physical_rate_calibrated
            else None
        ),
        "fraction_steps_over_gate": (
            None
            if (link_px is None or steps.size == 0)
            else float(np.mean(steps > link_px * 1.001))
        ),
        "within_frame_nn_spacing_px": nn_spacing,
        "within_frame_nn_spacing_by_frame": nn["by_frame"],
        "within_frame_nn_median_px": nn_median,
        "linking_gate_vs_within_frame_nn_median": gate_vs_nn_median,
        "n_detections_evaluated_for_within_frame_nn": nn[
            "n_detections_evaluated"
        ],
        "n_detections_with_same_frame_neighbour_inside_gate": nn[
            "n_detections_with_in_gate_competitor"
        ],
        "fraction_detections_with_same_frame_neighbour_inside_gate": nn[
            "fraction_detections_with_in_gate_competitor"
        ],
        "in_gate_competitor_fraction_by_frame": nn[
            "in_gate_competitor_fraction_by_frame"
        ],
        "crowding_radius_px": crowding_radius_px,
        "crowding_radius_source": crowding_radius_source,
        "prediction_residual_p95_px": residual_p95_px,
        "n_detections_with_competitor_inside_crowding_radius": crowding[
            "n_detections_with_in_gate_competitor"
        ],
        "fraction_detections_with_competitor_inside_crowding_radius": crowding[
            "fraction_detections_with_in_gate_competitor"
        ],
        "observed_p95_speed_um_min": (
            p95 * px_um * 60.0 / dt_s
            if p95 is not None and physical_rate_calibrated
            else None
        ),
        "reference_speed_um_min": (
            float(reference_speed_um_min) if physical_rate_calibrated else None
        ),
        "drift_magnitude_px_per_frame": drift_mag,
        "drift_corrected": bool(drift_corrected),
        "fraction_tracks_moving_with_drift": fraction_tracks_moving_with_drift(
            result.points, drift_list, bool(drift_corrected), min_len
        ),
        "common_track_motion_fraction": common_track_motion_fraction(result.points, min_len),
        "direction_speed_drift_fraction": direction_speed_drift_fraction(result.points, min_len),
        "calibration_source": calib.source,
        "pixel_size_calibration": px_calibration,
        "frame_interval_calibration": dt_calibration,
        "physical_rate_calibrated": physical_rate_calibrated,
        # `None` when no carrier recorded the marker mode and dynamics ran; see
        # `_recorded_comet_mode`. Not coerced with `bool()`, which would put the
        # guess back into the block the flags and verdict read.
        "comet_mode": comet_mode,
        "thresholds": {
            "short_track_fraction": float(short_track_fraction),
            "linking_permissive_factor": float(linking_permissive_factor),
            "min_mean_snr": float(min_mean_snr),
            "max_detection_count_log_slope": float(max_detection_count_log_slope),
            "max_drift_px_per_frame": float(max_drift_px_per_frame),
            "min_analysed_tracks": int(min_analysed_tracks),
            "max_gate_speed_factor": float(max_gate_speed_factor),
            "max_path_length_inflation": float(max_path_length_inflation),
            "min_reliable_path_speed_straightness": float(
                min_reliable_path_speed_straightness
            ),
            "max_gap_fraction": float(max_gap_fraction),
            "suspect_merge_fraction": float(suspect_merge_fraction),
            "max_in_gate_competitor_fraction": float(
                max_in_gate_competitor_fraction
            ),
        },
    }

    # Whether any dynamics were measured at all. The segments table is the
    # authority — it is what the rates were computed from — and the summary's own
    # count is the fallback for a result carrying a summary but no table. A flag
    # that says dynamics "were measured" has to consult one of the two, and
    # before this it consulted neither.
    n_backward_run_tracks: Optional[int] = None
    if result.segments is not None:
        n_segments_measured = int(len(result.segments))
        from .dynamics import backward_run_tracks  # noqa: PLC0415

        n_backward_run_tracks = len(backward_run_tracks(result.segments))
    else:
        dynamics_summary = summary.get("dynamics")
        n_segments_measured = (
            int(dynamics_summary.get("n_segments") or 0)
            if isinstance(dynamics_summary, dict)
            else 0
        )

    # Analysis inputs supplied from outside: a region of interest and detections
    # made by another tool. Both blocks appear only when the run used them, so a
    # whole-field run with mtrack's own detector is assessed exactly as before.
    region_block = _analysis_region_block(params, summary)
    if region_block is not None:
        qc["analysis_region"] = region_block
    checks_block = _detection_checks_block(detect_params, mean_snr)
    if checks_block is not None:
        qc["detection_checks"] = checks_block
    # Padding treated as outside the image (mtrack.detect.padding_mask). The
    # key appears only when there was some, so other runs are unchanged.
    padding_block = pre_params.get("padding") if isinstance(pre_params, dict) else None
    if isinstance(padding_block, dict) and (padding_block.get("n_pixels") or 0) > 0:
        qc["padding_excluded"] = {
            "n_pixels": int(padding_block["n_pixels"]),
            "fraction": padding_block.get("fraction"),
        }

    # The detector threshold this movie's own data supports, carried to the flag
    # layer so a zero-detection run can say what to use instead without inventing
    # a number. `suggestion_was_used` is already computed above and decides
    # whether "re-run at the suggested value" is advice or a tautology.
    threshold_suggestion: Optional[dict[str, Any]] = None
    if isinstance(suggestion, dict) and suggested_threshold is not None:
        threshold_suggestion = {
            "threshold_snr": suggested_threshold,
            "plausible_range": _finite_pair(suggestion.get("plausible_range")),
            "null_peak_snr": _first_key(suggestion, ("null_peak_snr",)),
            "was_used": suggestion_was_used,
        }

    flags = _build_flags(
        qc,
        calib=calib,
        short_track_fraction=short_track_fraction,
        linking_permissive_factor=linking_permissive_factor,
        min_mean_snr=min_mean_snr,
        max_detection_count_log_slope=max_detection_count_log_slope,
        max_drift_px_per_frame=max_drift_px_per_frame,
        min_analysed_tracks=min_analysed_tracks,
        max_gate_speed_factor=max_gate_speed_factor,
        reference_speed_um_min=reference_speed_um_min,
        max_path_length_inflation=max_path_length_inflation,
        min_reliable_path_speed_straightness=min_reliable_path_speed_straightness,
        max_gap_fraction=max_gap_fraction,
        suspect_merge_fraction=suspect_merge_fraction,
        max_in_gate_competitor_fraction=max_in_gate_competitor_fraction,
        band=band,
        plausibility_speed=plausibility_speed,
        plausibility_speed_source=plausibility_speed_source,
        labelled_tip_mode_asserted=(
            not comet_mode
            and isinstance(dynamics_params, dict)
            and dynamics_params.get("comet_mode") is False
            and dynamics_params.get("marker_mode_source") == "cli_argument"
        ),
        n_segments=n_segments_measured,
        n_backward_run_tracks=n_backward_run_tracks,
        threshold_suggestion=threshold_suggestion,
        detections_known=detections_known,
        dynamics_withheld_after_geometry_edit=_dynamics_withheld_after_geometry_edit(
            summary, params
        ),
        roi_shapes=(params.get("roi") or {}).get("shapes")
        if isinstance(params.get("roi"), Mapping)
        else None,
        threshold_snr_source=(params.get("detect") or {}).get("threshold_snr_source")
        if isinstance(params.get("detect"), Mapping)
        else None,
        n_frames=getattr(result.source, "n_frames", None),
        n_growth_segments=_floor_segment_count(summary),
    )
    qc["growth_without_flagged_tracks"] = growth_without_flagged_tracks(
        result.segments, qc
    )
    qc["growth_without_reversal_fits"] = growth_without_reversal_fits(
        result.segments, summary
    )
    qc["flags"] = [f.to_dict() for f in flags]
    # `verdict` also writes `qc["trust"]`, from these same flags.
    qc["verdict"] = verdict(
        qc,
        summary,
        flags,
        detections_known=detections_known,
        calib=calib,
        n_frames=getattr(result.source, "n_frames", None),
        params=params,
    )

    if append_flags:
        # This function is the sole author of flag wording. Any flag already on
        # the Result whose code belongs to the QC registry is REPLACED, not
        # skipped, so that `result.flags` and `qc["flags"]` carry identical text
        # and a consumer merging the two cannot show the same finding twice
        # under two different messages. Flags from other layers are preserved.
        # ``QC_FLAG_CODES`` is the ownership registry for the complete QC flag
        # surface. Remove every old QC-owned code before adding this assessment,
        # including a finding that disappeared after a threshold override. If
        # only ``mine`` were removed, a strict A -> relaxed B reassessment would
        # leave stale warnings on the Result while B's returned block was clean.
        kept = [f for f in flag_target.flags if f.code not in QC_FLAG_CODES]
        seen: set[str] = set()
        deduped = []
        for f in kept + flags:
            if f.code in seen:
                continue
            seen.add(f.code)
            deduped.append(f)
        flag_target.flags[:] = deduped
    return qc


def _assessment_for_view(
    result: Result, assessment: Optional[Mapping[str, Any]]
) -> Mapping[str, Any]:
    """Resolve the assessment used by a derived reportable-table view."""
    if assessment is not None:
        return assessment
    if isinstance(result.qc, dict) and result.qc:
        return result.qc
    # A missing QC block is meaningful (for example, ``--no-qc``). Do not run a
    # new assessment as a hidden side effect of asking for a reportable view.
    return {}


def reportable_summary(
    result: Result, assessment: Optional[Mapping[str, Any]] = None
) -> dict[str, Any]:
    """Return a copy of ``result.summary`` with the QC-qualified path median.

    The raw summary in ``result`` is deliberately preserved. Both the canonical
    ``median_path_speed_um_min`` field and its deprecated ``median_speed_um_min``
    alias are replaced in the returned view when an assessment is available.
    Legacy assessments without ``path_speed_report`` fall back to their existing
    ``qc.median_speed_um_min`` value; a Result with no QC remains unchanged.
    """
    summary = deepcopy(result.summary) if isinstance(result.summary, dict) else {}
    qc = _assessment_for_view(result, assessment)
    report = qc.get("path_speed_report")
    if isinstance(report, Mapping) and "reportable_median_um_min" in report:
        median = report.get("reportable_median_um_min")
    elif "median_speed_um_min" in qc:
        median = qc.get("median_speed_um_min")
    else:
        return summary
    # Always emit both aliases in a derived assessed view. The wire contract
    # expects them together, and changing only one would make legacy readers
    # choose a different value through their fallback order.
    summary["median_path_speed_um_min"] = median
    summary["median_speed_um_min"] = median
    return summary


def reportable_track_stats(
    result: Result, assessment: Optional[Mapping[str, Any]] = None
) -> pd.DataFrame:
    """Return a copy of track statistics with QC-withheld speeds masked.

    ``result.track_stats`` remains the raw measurement table. The returned copy
    masks ``mean_speed_um_min`` and ``speed_sd_um_min`` for IDs in
    ``path_speed_unreliable_track_ids``. When the assessment declares the
    ``non_rejected`` curation scope, rejected status rows are omitted from the
    returned view while the source audit table is retained. Legacy assessments
    without the path-speed exclusion list return all rows with their existing
    values.
    """
    if result.track_stats is None:
        return pd.DataFrame()
    stats = result.track_stats.copy(deep=True)
    stats.attrs = deepcopy(getattr(result.track_stats, "attrs", {}) or {})
    qc = _assessment_for_view(result, assessment)

    report = qc.get("path_speed_report")
    population_scope = (
        report.get("population_scope")
        if isinstance(report, Mapping)
        else qc.get("population_scope")
    )
    if population_scope == "non_rejected":
        if "status" in stats.columns:
            rejected = stats["status"].eq("rejected").fillna(False)
            stats = stats.loc[~rejected].copy(deep=True)
            stats.attrs = deepcopy(getattr(result.track_stats, "attrs", {}) or {})

    speed_columns = [
        column
        for column in ("mean_speed_um_min", "speed_sd_um_min")
        if column in stats.columns
    ]
    if qc.get("physical_rate_calibrated") is False and speed_columns:
        stats.loc[:, speed_columns] = np.nan

    excluded_raw = qc.get("path_speed_unreliable_track_ids")
    if (
        "track_id" not in stats.columns
        or not isinstance(excluded_raw, (list, tuple, set, frozenset, np.ndarray))
    ):
        return stats
    excluded_ids: set[int] = set()
    for value in excluded_raw:
        if isinstance(value, (bool, np.bool_)):
            continue
        try:
            integer = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if isinstance(value, (float, np.floating)) and not float(value).is_integer():
            continue
        excluded_ids.add(integer)
    if not excluded_ids:
        return stats
    stats_ids = pd.to_numeric(stats["track_id"], errors="coerce")
    mask = stats_ids.isin(excluded_ids)
    if speed_columns:
        stats.loc[mask, speed_columns] = np.nan
    return stats


def _dynamics_withheld_after_geometry_edit(summary: Any, params: Any) -> bool:
    """True when curation withheld dynamics because an edit changed geometry.

    ``curation.apply_curation`` records this in ``summary.dynamics.status`` and
    in ``params.dynamics.stale_after_geometry_curation``. Such a run has no
    segments because they were withheld, not because segmentation found none.
    """
    dynamics = summary.get("dynamics") if isinstance(summary, Mapping) else None
    if (
        isinstance(dynamics, Mapping)
        and dynamics.get("status") == "stale_after_geometry_curation"
    ):
        return True
    dynamics_params = params.get("dynamics") if isinstance(params, Mapping) else None
    return (
        isinstance(dynamics_params, Mapping)
        and dynamics_params.get("stale_after_geometry_curation") is True
    )


def _build_flags(
    qc: dict[str, Any],
    *,
    calib: Calibration,
    short_track_fraction: float,
    linking_permissive_factor: float,
    min_mean_snr: float,
    max_drift_px_per_frame: float,
    min_analysed_tracks: int,
    max_detection_count_log_slope: float = DEFAULT_THRESHOLDS[
        "max_detection_count_log_slope"
    ],
    max_gate_speed_factor: float = 3.0,
    reference_speed_um_min: float = 20.0,
    max_path_length_inflation: float = 1.35,
    min_reliable_path_speed_straightness: float = 0.5,
    max_gap_fraction: float = 0.25,
    suspect_merge_fraction: float = 0.15,
    max_in_gate_competitor_fraction: float = 1.0 - 1.0 / math.sqrt(2.0),
    band: Optional[dict[str, Any]] = None,
    plausibility_speed: Optional[float] = None,
    plausibility_speed_source: Optional[str] = None,
    labelled_tip_mode_asserted: bool = False,
    n_segments: Optional[int] = None,
    threshold_suggestion: Optional[dict[str, Any]] = None,
    detections_known: bool = True,
    dynamics_withheld_after_geometry_edit: bool = False,
    n_backward_run_tracks: Optional[int] = None,
    roi_shapes: Optional[Sequence[str]] = None,
    threshold_snr_source: Optional[str] = None,
    n_frames: Optional[int] = None,
    n_growth_segments: Optional[int] = None,
) -> list[Flag]:
    """Build the contract's QC flags. ``n_segments`` determines whether the result
    contains dynamics measurements. ``threshold_suggestion`` supplies the movie's
    measured detector threshold when the flag can recommend it.
    """
    flags: list[Flag] = []

    # How far down the pipeline anything survived. Every message below that
    # presupposes a population consults these first: a count of zero at any
    # stage makes every claim about a later stage false, and makes advice aimed
    # at a later stage useless.
    # ``or 0`` deliberately NOT used for the detection count. It maps both
    # ``None`` and a real 0 onto 0, which is the conflation this whole block
    # exists to prevent: every ``n_detections == 0`` test below would then read
    # "unknown" as "the detector found nothing", and the one message that
    # interpolates the number would print a zero nobody measured. ``None``
    # compares unequal to 0, so an unknown count fails those tests instead.
    n_detections = _optional_count(qc.get("n_detections"))
    n_tracks = int(qc.get("n_tracks") or 0)
    n_analysed = int(qc.get("n_tracks_analysed") or 0)
    n_segments_measured = 0 if n_segments is None else int(n_segments)

    # Did detection run at all? A track is built out of detections, so ANY track
    # proves it did — whatever the detections field says. That is the point of
    # deriving it here rather than from the table: `io.read_result` collapses
    # `detections: null` and `detections: []` into the same empty frame, so the
    # table cannot answer the question after a round trip. The track counts can,
    # and they survive it. Without this, a result carrying three real tracks and
    # no detection table reported that the detector fired zero times and nothing
    # was tracked — a false "we found nothing" that would have a user discard a
    # good movie, which is a worse error than the one this flag exists to fix.
    tracks_exist = (
        n_tracks > 0
        or n_analysed > 0
        or int(qc.get("n_tracks_in_points") or 0) > 0
        or int(qc.get("n_track_points") or 0) > 0
    )

    if calib.source == "assumed":
        px_status = qc.get("pixel_size_calibration")
        dt_status = qc.get("frame_interval_calibration")
        known = {"metadata", "user", "provided"}
        if px_status == "assumed" and dt_status in known:
            opening = (
                "The pixel size is unknown, so distances and speeds are placeholders; supply it."
            )
            message = (
                f"Fallback: {calib.pixel_size_um} µm/px; per-length frequencies also "
                f"unavailable. Supplied interval: {calib.frame_interval_s} s/frame; "
                "durations and per-minute frequencies remain calibrated. "
                "Calibration.source combines both axes."
            )
        elif px_status in known and dt_status == "assumed":
            opening = (
                "The frame interval is unknown, so durations, speeds and rates are placeholders; "
                "supply it."
            )
            message = (
                f"Fallback: {calib.frame_interval_s} s/frame; per-minute frequencies "
                f"also unavailable. Supplied pixel size: {calib.pixel_size_um} µm/px; "
                "distances remain calibrated. Calibration.source combines both axes."
            )
        elif px_status == "assumed" and dt_status == "assumed":
            # Both axes are known to be fallbacks. "Cannot say which" would
            # contradict the calibration line printed above this message.
            opening = (
                "Pixel size and frame interval are both unknown, so physical numbers are "
                "placeholders; supply both."
            )
            message = (
                f"Pixel size and frame interval both use fallbacks "
                f"({calib.pixel_size_um} µm/px and {calib.frame_interval_s} s/frame), "
                "so distances in µm, durations, speeds in µm/min and every "
                "frequency are placeholders."
            )
        else:
            opening = (
                "Pixel size or frame interval was assumed, so physical numbers are placeholders; "
                "supply both."
            )
            message = (
                f"Fallbacks: {calib.pixel_size_um} µm/px, {calib.frame_interval_s} "
                "s/frame. Calibration.source cannot distinguish which axis was "
                "assumed, or supplied values matching fallbacks. Record per-axis "
                "provenance before quoting physical quantities."
            )
        flags.append(
            Flag(
                "warn",
                "no_calibration",
                _lead(opening, message),
            )
        )

    # Zero detections. The most upstream finding there is: nothing after the
    # detector ran on anything, so every count, rate and frequency below is the
    # absence of data rather than a measurement of zero. This flag exists
    # because the run that produced it looked exactly like a normal one — status
    # ok, a viewer ready, a WARN verdict — and the only advice offered was to
    # pool more fields of view, which cannot help: no sample size fixes a
    # threshold that no spot in this movie reaches.
    region_info = qc.get("analysis_region")
    region_info = region_info if isinstance(region_info, dict) else None
    checks_info = qc.get("detection_checks")
    checks_info = checks_info if isinstance(checks_info, dict) else None
    # Detections existed and the region excluded every one of them: the stage
    # that emptied the run is the region, not the detector.
    roi_emptied = bool(
        region_info is not None
        and (region_info.get("n_detections_before_roi") or 0) > 0
    )

    if n_detections == 0 and detections_known and not tracks_exist and roi_emptied:
        # A supplied threshold above the measured one can leave a few bright
        # spots in the field and none in a region full of comets, so the
        # detector is ruled out only when the measured threshold was used.
        region_suggestion = (
            threshold_suggestion if isinstance(threshold_suggestion, dict) else {}
        )
        region_suggested = region_suggestion.get("threshold_snr")
        region_used = qc.get("detection_threshold_snr")
        if (
            region_suggested is not None
            and region_used is not None
            and not region_suggestion.get("was_used")
        ):
            region_opening = (
                "Nothing detected in the region; use the measured threshold and check the region "
                "covers comets."
            )
            region_remedy = (
                f"The supplied threshold_snr={_fmt_threshold(region_used)} is not the "
                f"measured {_fmt_threshold(region_suggested)} and can empty a region that "
                f"holds comets: re-run at {_fmt_threshold(region_suggested)} or omit "
                "threshold_snr. Check the region's source-pixel (y,x) vertices."
            )
        elif region_suggested is None and threshold_snr_source in (
            "user",
            "detector_default",
        ):
            # Nothing measured the threshold on this movie, so it cannot be
            # ruled out as the cause.
            chosen = (
                f"The supplied threshold_snr={_fmt_threshold(region_used)}"
                if threshold_snr_source == "user" and region_used is not None
                else "The supplied threshold_snr"
                if threshold_snr_source == "user"
                else "The detector's default threshold"
            )
            region_opening = (
                "Nothing detected in the region; measure the threshold and check the region "
                "covers comets."
            )
            region_remedy = (
                f"{chosen} was not measured on this movie: run `mtrack suggest` and "
                "re-run at its value, or turn auto_params on without threshold_snr. "
                "Check the region's source-pixel (y,x) vertices."
            )
        else:
            # No word about the threshold here: the measured one was used, so it
            # is ruled out as the cause.
            region_opening = (
                "Nothing detected in the region; check it covers the comets, or analyse the whole"
                " field."
            )
            region_remedy = (
                "The detector is not what to change: check that the region's "
                "source-pixel (y,x) vertices enclose the comets, or analyse the whole field."
            )
        flags.append(
            Flag(
                "warn",
                "no_detections",
                _lead(
                    region_opening,
                    f"None of the {region_info['n_detections_before_roi']} detections lay "
                    f"inside the region; nothing was measured. {region_remedy} Pooling "
                    "cells/fields cannot help.",
                ),
            )
        )
    elif n_detections == 0 and detections_known and not tracks_exist and checks_info:
        flags.append(
            Flag(
                "warn",
                "no_detections",
                _lead(
                    "The detection table has no rows for these frames; check it belongs to this movie.",
                    f"Supplier: {checks_info.get('detector') or 'the external detector'}; "
                    "0 rows on analysed frames. Nothing measured; mtrack's threshold "
                    "does not apply. Pooling cells/fields cannot help.",
                ),
            )
        )
    elif n_detections == 0 and detections_known and not tracks_exist:
        used = qc.get("detection_threshold_snr")
        threshold_text = (
            f" at threshold_snr={_fmt_threshold(used)}" if used is not None else ""
        )
        suggestion = threshold_suggestion if isinstance(threshold_suggestion, dict) else {}
        suggested = suggestion.get("threshold_snr")
        plausible = suggestion.get("plausible_range")
        floor = suggestion.get("null_peak_snr")
        # Measured on THIS movie by this same run, before the supplied threshold
        # overrode it, so quoting it is a measurement and not a guess. Absent
        # only when every detection parameter was supplied explicitly.
        measured_range = (
            f"threshold_snr={_fmt_threshold(suggested)}"
            + (
                f", supported range {_fmt_threshold(plausible[0])}-{_fmt_threshold(plausible[1])}"
                if isinstance(plausible, (list, tuple)) and len(plausible) == 2
                else ""
            )
            + (
                f", noise-only at/below {_fmt_threshold(floor)}"
                if floor is not None
                else ""
            )
        )
        # Put the action before the measured threshold range. The connector
        # caps the flag text it prints, and the advice must survive that cap.
        if suggested is not None and not suggestion.get("was_used"):
            opening = (
                "Nothing detected at this threshold; re-run at the one mtrack measured for this movie."
            )
            remedy = (
                f"Re-run at measured {measured_range}, or omit threshold_snr."
            )
            tail = ""
        elif suggested is not None:
            opening = (
                "Nothing detected even at the measured threshold; check the channel, z-plane and background."
            )
            remedy = (
                f"Auto-selection measured {measured_range}; lower values risk noise."
            )
            tail = ""
        else:
            # No suggestion was recorded, so there is no measured range to quote
            # and inventing one would be worse than saying where to get it.
            opening = (
                "Nothing detected; run `mtrack suggest` to measure a threshold that fits this movie."
            )
            remedy = (
                "No automatic threshold range recorded; omitting threshold_snr "
                "lets the pipeline measure one."
            )
            tail = ""
        flags.append(
            Flag(
                "warn",
                "no_detections",
                _lead(
                    opening,
                    f"Detected 0{threshold_text}; measured nothing. {remedy} "
                    "Pooling cells/fields cannot help." + tail,
                ),
            )
        )

    # Detection abundance is the base of every derived number, and an
    # auto-chosen threshold that lands in the middle of a steep count curve is
    # the pipeline's quietest failure: the run succeeds, a growth rate comes
    # back, and nothing says that the detector found a fraction of the comets.
    #
    # `warn` and not `error`, deliberately. In this module `warn` already means
    # "this changes the values, not just the error bars" — the verdict says so
    # in as many words and counts warns to say it — and that is exactly the
    # seriousness here. `error` has no producer anywhere in mtrack, the
    # connector maps it to a `fail` verdict, and `verdict()` counts only warns,
    # so an error-level flag would sit beside a verdict claiming nothing failed.
    # It would also rank this above `implausible_speed`, which flags an
    # out-of-band rate for source inspection and is a warn.
    count_slope = qc.get("detection_count_log_slope")
    slope_bracket = qc.get("detection_count_log_slope_bracket_snr")
    slope_bracket_counts = qc.get(
        "detection_count_log_slope_bracket_detections_per_frame"
    )
    # `suggest_params` sweeps the whole processed field before the region filter
    # runs, so on a region run the sweep's counts describe the field, while
    # `roi_restricted` says every other count describes the region.
    sweep_scope = (
        " across the whole field" if region_info is not None else ""
    )
    if (
        count_slope is not None
        and count_slope > max_detection_count_log_slope
        # Only numbers this flag actually has are quoted. detect.py emits the
        # slope and its two measurement points together or not at all, so a
        # missing bracket means hand-assembled params rather than a real run.
        and isinstance(slope_bracket, (list, tuple))
        and len(slope_bracket) == 2
        and isinstance(slope_bracket_counts, (list, tuple))
        and len(slope_bracket_counts) == 2
    ):
        flags.append(
            Flag(
                "warn",
                "detection_count_threshold_dependent",
                _lead(_THRESHOLD_DEPENDENT_OPENING,
                    f"Median detections per frame{sweep_scope} fall from "
                    f"{slope_bracket_counts[0]:.1f} at threshold_snr {slope_bracket[0]:g} to "
                    f"{_fmt(qc.get('detections_per_frame_at_threshold'), 1)} at the chosen "
                    f"{_fmt(qc.get('detection_threshold_snr'), 1)} "
                    f"(log-log slope {count_slope:.2f}; limit {max_detection_count_log_slope:.2f}). "
                    "Counts, and everything derived from them, depend on the threshold: compare movies only at one shared value."),
            )
        )
    elif str(qc.get("detection_threshold_source") or "").startswith(
        "static_background"
    ):
        # The static-background selector found no plateau. Its local slope
        # can stay under the bound or be unavailable when a sampled count is
        # zero. On CIL:40366 the selected threshold was sensitive to the frame
        # window (research/DETECTION_CONSISTENCY.md). Report a missing plateau
        # under the same code as a steep slope.
        at = qc.get("detections_per_frame_at_threshold")
        slope_text = (
            f" Log-log slope {count_slope:.2f}." if count_slope is not None else " Slope unavailable: a neighbouring threshold gives zero detections."
        )
        chosen = _fmt(qc.get("detection_threshold_snr"), 1)
        # `static_background_unresolved` means no rung met the static criterion
        # and the run used the top of the sweep, so that source must not be
        # described as the proxy's pick.
        if qc.get("detection_threshold_source") == "static_background_unresolved":
            selection_text = (
                f"Static background persisted up to the sweep maximum, so the run used threshold_snr {chosen}"
            )
        else:
            selection_text = (
                f"No count plateau: a static-background proxy chose threshold_snr {chosen}"
            )
        flags.append(
            Flag(
                "warn",
                "detection_count_threshold_dependent",
                _lead(_THRESHOLD_DEPENDENT_OPENING,
                    f"{selection_text} ({_fmt(at, 1)} detections per frame{sweep_scope})."
                    + slope_text + " On CIL:40366 EB1, a 5-frame window shift "
                    "moved the choice from 8-12 to 26.5-29, cutting counts 25- to 250-fold."),
            )
        )

    frac = qc.get("fraction_tracks_below_filter")
    min_len = qc.get("min_track_length_frames")
    if frac is not None and frac > short_track_fraction:
        # State the population explicitly. Quoting a percentage of one population
        # next to a count from another is how a QC block loses a reader's trust.
        n_removed = qc["n_tracks_removed_by_filter"]
        n_before = qc["n_tracks_before_filter"]
        n_remain = qc["n_tracks_analysed"]
        if qc.get("track_filter_count_source") == "points_include_below-filter_tracks":
            removal_text = (
                f"{n_removed} of {n_before} tracks ({frac * 100:.1f}%) fall below "
                f"the {min_len}-frame minimum; {n_remain} meet it"
            )
        elif (qc.get("min_displacement_px") or 0) > 0:
            removal_text = (
                f"{n_removed}/{n_before} tracks ({frac * 100:.1f}%) removed: "
                f"{min_len}-frame/{qc['min_displacement_px']:.1f}-px displacement "
                f"filters, reasons unseparated; {n_remain} remain"
            )
        else:
            removal_text = (
                f"{n_removed} of {n_before} linked tracks ({frac * 100:.1f}%) were "
                f"removed by the {min_len}-frame minimum; {n_remain} remain"
            )
        flags.append(
            Flag(
                "warn",
                "many_short_tracks",
                _lead("Many tracks are too short; raise the detection threshold or check the linking distance.",
                    removal_text + f"; warning above {short_track_fraction * 100:.0f}%. Compare gate "
                    + (f"against the {_fmt(qc.get('p95_step_px'), 1)} px 95th-percentile step."
                       if qc.get('p95_step_px') is not None else "against spot spacing.")),
            )
        )

    gap_fraction = qc.get("fraction_gap_points")
    if gap_fraction is not None and gap_fraction > max_gap_fraction:
        flags.append(
            Flag(
                "warn",
                "many_interpolated_points",
                _lead("Many plotted positions were filled in across gaps without a detected spot.",
                    f"{qc['n_gap_points']} of {qc['n_track_points']} plotted positions "
                    f"({gap_fraction * 100:.1f}%) are linearly interpolated gap fills, "
                    f"above the {max_gap_fraction * 100:.0f}% reporting threshold. "
                    "They remain visible but have no detection behind them; gap closing is unchanged."),
            )
        )

    competitor_fraction = qc.get(
        "fraction_detections_with_same_frame_neighbour_inside_gate"
    )
    motion_radius = qc.get("crowding_radius_source") == "prediction_residual"
    if motion_radius:
        # The motion linker's own ambiguity radius (`_crowding_radius`).
        competitor_fraction = qc.get(
            "fraction_detections_with_competitor_inside_crowding_radius"
        )
    if (
        competitor_fraction is not None
        and competitor_fraction >= max_in_gate_competitor_fraction
        and motion_radius
    ):
        flags.append(
            Flag(
                "warn",
                "linking_too_permissive",
                _lead("Crowded spots make speeds and rates unreliable.",
                    f"{competitor_fraction * 100:.0f}% of detections "
                    f"({qc.get('n_detections_with_competitor_inside_crowding_radius')} of "
                    f"{qc.get('n_detections_evaluated_for_within_frame_nn')}) have same-frame neighbours within "
                    f"{_fmt(qc.get('crowding_radius_px'), 1)} px, twice the 95th-percentile miss "
                    "from each track's predicted position, so the linker can swap them. "
                    "A shorter frame interval separates them."),
            )
        )
    elif (
        competitor_fraction is not None
        and competitor_fraction >= max_in_gate_competitor_fraction
    ):
        gate_name = (
            "motion allowance"
            if qc.get("linking_gate_type") == "prediction_residual"
            else "linking distance"
        )
        flags.append(
            Flag(
                "warn",
                "linking_too_permissive",
                _lead("Crowded spots make speeds and rates unreliable.",
                    f"{competitor_fraction * 100:.0f}% of detections "
                    f"({qc.get('n_detections_with_same_frame_neighbour_inside_gate')} of "
                    f"{qc.get('n_detections_evaluated_for_within_frame_nn')}) have same-frame neighbours within the "
                    f"{_fmt(qc.get('linking_distance_px'), 1)} px {gate_name}. "
                    "Compare wider distances and a shuffled-frame control. "
                    "If results move, only detection counts are reliable."),
            )
        )

    ratio = qc.get("linking_gate_vs_p95_step")
    speed_ratio = qc.get("linking_gate_vs_expected_step")
    # Multiple independent triggers map to one stable contract code. A code is a
    # finding identity for viewers and for result/qc flag merging, so each code
    # must occur at most once. The first active trigger supplies the main action
    # text; after the geometry trigger below, a compact evidence summary is
    # appended when other triggers are also active so de-duplication cannot hide
    # a distinct physical-anchor or observed-track failure.
    #
    # The contract's criterion compares
    # the gate to the observed steps, but mislinked tracks HAVE large steps, so a
    # gate wide enough to cause mislinking can make itself look justified. On one
    # synthetic movie the gate was 4x the real-detection step p95 and 8x the
    # physical expectation, yet only 1.3x the gap-inflated p95. The physical
    # anchor cannot be gamed that way, so it gets its own trigger with the same
    # contract code -- no new code is invented.
    if (
        not any(flag.code == "linking_too_permissive" for flag in flags)
        and ratio is not None
        and ratio <= linking_permissive_factor
        and speed_ratio is not None
        and speed_ratio > max_gate_speed_factor
    ):
        if qc.get("linking_gate_type") == "prediction_residual":
            link_opening = (
                "The motion allowance permits implausibly large jumps; set it from position and acceleration error."
            )
            link_message = (
                f"Residual allowance: {_fmt(qc['linking_distance_px'], 1)} px, "
                f"{_fmt(qc.get('linking_distance_um_min'), 0)} µm/min beyond predicted motion; "
                f"{speed_ratio:.2f}x the {_fmt(qc.get('expected_step_px_at_20um_min'), 1)} "
                f"px/frame anchor at {reference_speed_um_min:.0f} µm/min. "
                f"Bound: {max_gate_speed_factor:.2f}x. "
                "Set the separate biological speed ceiling with gap_max_speed_um_min."
            )
        else:
            link_opening = (
                "The linking distance allows implausibly fast motion; set it from the fastest expected speed."
            )
            link_message = (
                f"Gate: {_fmt(qc['linking_distance_px'], 1)} px permits "
                f"{_fmt(qc.get('linking_distance_um_min'), 0)} µm/min; {speed_ratio:.2f}x "
                f"the {_fmt(qc.get('expected_step_px_at_20um_min'), 1)} px/frame anchor "
                f"at {reference_speed_um_min:.0f} µm/min. Bound: {max_gate_speed_factor:.2f}x. "
                "Use max_speed_um_min; "
                f"about {_fmt((_expected_step(qc) or 0) * 2, 1)} px here."
            )
        flags.append(
            Flag(
                "warn",
                "linking_too_permissive",
                _lead(link_opening, link_message),
            )
        )
    elif (
        not any(flag.code == "linking_too_permissive" for flag in flags)
        and ratio is not None
        and ratio > linking_permissive_factor
    ):
        gate_name = (
            "motion prediction-residual allowance"
            if qc.get("linking_gate_type") == "prediction_residual"
            else "linking gate"
        )
        flags.append(
            Flag(
                "warn",
                "linking_too_permissive",
                _lead("The linking distance far exceeds the observed steps; compare results at a narrower distance.",
                    f"The {gate_name}: {_fmt(qc['linking_distance_px'], 1)} px; "
                    f"95th-percentile step {_fmt(qc.get('p95_step_px'), 1)} px. "
                    f"Ratio {ratio:.2f}x exceeds {linking_permissive_factor:.2f}x; "
                    "unrelated particles may join. Try "
                    f"{_fmt((qc.get('p95_step_px') or 0) * 1.5, 1)} px."),
            )
        )

    snr = qc.get("mean_snr")
    if snr is not None and snr < min_mean_snr:
        flags.append(
            Flag(
                "warn",
                "low_snr",
                _lead("Faint spots give unreliable positions; improve the signal rather than tuning settings.",
                    f"Mean detection SNR is {snr:.1f}, below {min_mean_snr:.0f}. "
                    "Position error scales as 1/SNR; noise occupies a substantial "
                    "fraction of a pixel, making short segments unreliable."),
            )
        )

    # Track geometry can reveal joined comets even when the linking gate
    # passes its spacing check. Both findings use the same QC flag.
    fs = qc.get("fraction_tracks_suspect_merge")
    if (
        fs is not None
        and fs > suspect_merge_fraction
        and not any(flag.code == "linking_too_permissive" for flag in flags)
    ):
        flags.append(
            Flag(
                "warn",
                "linking_too_permissive",
                _lead("Some tracks look like two joined spots, inflating speeds; re-run with a tighter linking distance.",
                    f"Outlier-step reversals >90°: {fs * 100:.1f}% of tracks, "
                    f"threshold {suspect_merge_fraction * 100:.1f}%. Confinement "
                    f"{_fmt(qc.get('confinement_ratio_median'), 2)} versus ~0.97 clean. "
                    "Merging once inflated growth 11%; fragmentation barely changed it."),
            )
        )

    linking_findings = [
        flag for flag in flags if flag.code == "linking_too_permissive"
    ]
    if linking_findings:
        active_evidence: list[str] = []
        if (
            competitor_fraction is not None
            and competitor_fraction >= max_in_gate_competitor_fraction
        ):
            active_evidence.append(
                (f"{competitor_fraction * 100:.0f}% of detections have a rival inside it")
            )
        if (
            speed_ratio is not None
            and speed_ratio > max_gate_speed_factor
        ):
            active_evidence.append(
                (f"distance {speed_ratio:.1f}x a {reference_speed_um_min:.0f} µm/min step")
            )
        if ratio is not None and ratio > linking_permissive_factor:
            active_evidence.append(
                (f"distance {ratio:.1f}x the 95th-percentile step")
            )
        if fs is not None and fs > suspect_merge_fraction:
            active_evidence.append(
                (f"{fs * 100:.0f}% of tracks look merged")
            )
        if len(active_evidence) > 1:
            # The main message already gives its trigger's numbers. Append only
            # the other triggers; the speed anchor precedes the main trigger
            # only when the observed-step or geometry branch supplied the text.
            primary = (
                1
                if not (
                    competitor_fraction is not None
                    and competitor_fraction >= max_in_gate_competitor_fraction
                )
                and speed_ratio is not None
                and speed_ratio > max_gate_speed_factor
                and (ratio is None or ratio > linking_permissive_factor)
                else 0
            )
            linking_findings[0].message += (
                " Also: "
                + "; ".join(active_evidence[:primary] + active_evidence[primary + 1:])
                + "."
            )

    # A rejected drift estimate must never be quoted, and must never be used to
    # recommend a correction that would shift every frame.
    if qc.get("drift_attempted") and not qc.get("drift_estimable", True):
        flags.append(
            Flag(
                "warn",
                "drift_not_estimable",
                _lead(_DRIFT_NOT_ESTIMABLE_OPENING,
                    (f"Reason: {str(qc.get('drift_reject_reason')).rstrip('. ')}. " if qc.get('drift_reject_reason') else "")
                    + "Comets lack texture; estimate drift from a "
                    "structural channel via reference_movie, fiducials or tracks."),
            )
        )

    dm = qc.get("drift_magnitude_px_per_frame")
    if dm is not None and dm > max_drift_px_per_frame and not qc.get("drift_corrected"):
        d = qc.get("drift_px_per_frame") or [0.0, 0.0]
        if qc.get("physical_rate_calibrated"):
            consequence = (
                f"Apparent motion {dm * calib.pixel_size_um * 60.0 / calib.frame_interval_s:.1f} "
                "µm/min biases growth rates and can mimic growth"
            )
        else:
            consequence = (
                "Its physical speed is unavailable without both calibrations; "
                "directed pixel displacement still biases tracks"
            )
        # The drift figure comes from the frames, not from the tracks, so it
        # stands even on a run that tracked nothing. Its CONSEQUENCE does not:
        # "adds apparent directed motion to every track" describes an empty set
        # here, and "re-run with correct_drift=True" would fix nothing on its own.
        # Drift correction is refused together with a region of interest, so
        # on a region run the re-run that corrects drift is a whole-field one.
        rerun = (
            "re-run the whole field without roi, with correct_drift=True" if region_info is not None else "re-run with correct_drift=True"
        )
        if n_analysed == 0:
            drift_opening = (
                "The image drifts, but no track survived; fix what emptied the run first."
            )
            effect = (
                f"No track survived to carry it; then {rerun}"
            )
        else:
            drift_opening = (
                "The image drifts, adding false motion; "
                + (
                    "re-run the whole field with drift correction on."
                    if region_info is not None
                    else "re-run with drift correction on."
                )
            )
            effect = (
                f"{consequence}. "
                + (
                    "Re-run the whole field, without roi, with correct_drift=True "
                    "(drift correction is refused together with a region of interest)"
                    if region_info is not None
                    else "Re-run with correct_drift=True"
                )
            )
        flags.append(
            Flag(
                "warn",
                "drift_uncorrected",
                _lead(drift_opening,
                    f"Uncorrected drift {dm:.2f} px/frame: dy={d[0]:.2f}, dx={d[1]:.2f} px/frame. "
                    f"{effect}."),
            )
        )

    n_an = n_analysed
    # The median growth rate is taken over growth segments, so a run with
    # enough tracks can still rest its rate on too few of them; and a labelled
    # tip that grows many times gives many segments from few tracks.
    few_growth = (
        n_growth_segments is not None
        and n_growth_segments < GROWTH_CAVEAT_SEGMENTS
    )
    if n_an < min_analysed_tracks or few_growth:
        # "Pool more cells or more fields of view" is the right advice for a
        # small population and useless for an empty one — it was the only advice
        # a zero-detection run offered. Which stage emptied decides both what is
        # true and what would help, so the message names that stage.
        # Ordered most-informative first. Linked tracks name the stage on their
        # own — the length filter is the only thing that can have removed them —
        # so that case is settled before the detection count is consulted at all,
        # and it stays settled when the count is missing or untrustworthy.
        almost_nothing = (
            n_an == 0
            and n_detections is not None
            and n_detections > 0
            and isinstance(n_frames, int)
            and n_frames > 0
            and n_detections < n_frames
        )
        if almost_nothing:
            # Fewer than one detection per frame. "Fix the broken tracks" would
            # send a reader to the linker when the detector found almost
            # nothing; a noise-only movie gave exactly that advice.
            few_opening = (
                "Almost nothing was detected; check the movie holds comets and the threshold is "
                "below them."
            )
            message = (
                f"Detected {n_detections} spots in {n_frames} frames, fewer than one/frame; "
                f"no track reached {min_len} frames. No population; pooling fields cannot "
                "help. Inspect the detection overlay for missed comets."
            )
        elif n_an == 0 and n_tracks > 0:
            few_opening = (
                "All tracks are shorter than the minimum; fix the broken tracks rather than "
                "pooling movies."
            )
            message = (
                f"All {n_tracks} linked tracks were shorter than {min_len} frames. "
                "No population; pooling fields cannot help. Lower min_track_length_frames "
                "only if defensible for this assay; otherwise fix fragmentation."
            )
        elif n_an == 0 and not detections_known:
            # A curated result that dropped every track and imported no detection
            # table. Naming a stage would require knowing the detection count,
            # and this one is recorded as unknown rather than as zero.
            few_opening = (
                "No track survived; no number here can be quoted, compared or pooled."
            )
            message = (
                f"No tracks passed the {min_len}-frame filter. No detection count "
                "recorded: which stage emptied the run cannot be said; detection, "
                "linking and filtering remain possible causes."
            )
        elif n_an == 0 and n_detections == 0 and roi_emptied:
            few_opening = (
                "Nothing detected inside the region; there are no tracks and no number to quote."
            )
            message = (
                f"No tracks passed the {min_len}-frame filter: no detection inside "
                "the region. Nothing to compare or pool. The no-detections flag says what to change."
            )
        elif n_an == 0 and n_detections == 0:
            few_opening = (
                "The detector found nothing; there are no tracks and no number to quote."
            )
            message = (
                f"No tracks passed the {min_len}-frame filter: no detections to link. "
                "Nothing to compare or pool. The no-detections flag says what to change; more cells or fields cannot help."
            )
        elif n_an == 0:
            # Detections exist and linking made nothing of them. `n_tracks > 0`
            # was settled above, so this is the only remaining shape.
            few_opening = (
                "Linking made no tracks from the detections; check the linking distance against "
                "spot spacing."
            )
            message = (
                f"Linking produced no tracks from {n_detections} detections; none "
                f"passed the {min_len}-frame filter. Check persistence across frames "
                "rather than flickering. No population; pooling fields cannot help."
            )
        elif few_growth and n_growth_segments == 0:
            # A finite median whose recorded count is zero or not a whole
            # number (see _floor_segment_count): nothing shows enough segments.
            few_opening = (
                "No usable growth-segment count is recorded; track the movie again before "
                "quoting the rate."
            )
            message = (
                "The growth rate is withheld: its median has no positive whole "
                f"segment count. {n_an} tracks analysed."
            )
        elif few_growth and n_growth_segments < GROWTH_MIN_SEGMENTS:
            # mtrack.trust withholds the growth rate on this count. The figures
            # are docs/VALIDATION.md §5.8: n segments resampled from 18 real
            # EB movies, the median movie's 95% range.
            few_opening = (
                f"Only {n_growth_segments} growth segment"
                f"{'' if n_growth_segments == 1 else 's'}, under {GROWTH_MIN_SEGMENTS}; "
                "pool more cells or fields of view first."
            )
            message = (
                "The growth rate is withheld. On the median real EB movie a median "
                "of 11 segments missed the whole movie's median by more than 25% in "
                f"1 draw of 20. {n_an} tracks analysed."
            )
        elif few_growth:
            few_opening = (
                f"Only {n_growth_segments} growth segments, under {GROWTH_CAVEAT_SEGMENTS}; "
                "pool more fields of view before comparing conditions."
            )
            message = (
                "On the median real EB movie a median of 12 segments missed the whole "
                "movie's median by up to 24%, and one of 30 by up to 15%, in 19 draws "
                f"of 20; single movies ranged wider. {n_an} tracks analysed."
            )
        else:
            few_opening = (
                "Too few tracks for reliable statistics; pool more cells or fields of view first."
            )
            message = (
                f"Only {n_an} tracks passed the {min_len}-frame filter, fewer than "
                f"{min_analysed_tracks}. Confidence intervals are wide; do not compare conditions yet."
            )
        flags.append(Flag("warn", "few_tracks", _lead(few_opening, message)))

    # Speed outside the plausible band for the declared assay. This describes a
    # mismatch worth investigating, not proof that the biology is impossible.
    ms = plausibility_speed
    if ms is not None and band is not None:
        lo, hi = band["growth"]
        if ms < lo or ms > hi:
            metric = (
                "Median fitted growth rate" if plausibility_speed_source == "fitted_growth_rate" else "Median path speed, noise-sensitive, not growth"
            )
            flags.append(
                Flag(
                    "warn",
                    "implausible_speed",
                    _lead("The speed is outside the usual range; check calibration and tracking before quoting it.",
                        f"{metric}: {ms:.1f} µm/min; expected {lo:g}-{hi:g} µm/min "
                        f"for {band['label']}. Set --assay/assay= if different; "
                        "in-vitro tubulin grows ~10x slower. Unusual biology remains "
                        "possible; tracks are retained."),
                )
            )

    pli = qc.get("path_length_inflation")
    n_high_inflation = int(qc.get("n_tracks_high_path_inflation") or 0)
    n_unreliable = int(qc.get("n_tracks_path_speed_unreliable") or 0)
    if n_unreliable:
        n_speeds = int(qc.get("n_tracks_analysed") or 0)
        n_others = n_high_inflation - n_unreliable
        retained_note = (
            f"{n_others} {'other exceeds' if n_others == 1 else 'others exceed'} "
            f"{max_path_length_inflation:.2f}x but {'advances' if n_others == 1 else 'advance'} enough to stay. "
            if n_others > 0 else ""
        )
        flags.append(
            Flag(
                "warn",
                "noise_dominated_tracking",
                _lead("Some tracks zigzag, so the growth rate is given with its range across settings.",
                f"{n_unreliable} of {n_speeds} tracks {'is' if n_unreliable == 1 else 'are'} excluded: "
                f"{'it has' if n_unreliable == 1 else 'each has'} a path over "
                f"{max_path_length_inflation:.2f}x its straight-line extent and advances under "
                f"{min_reliable_path_speed_straightness * 100:.0f}% of that path. "
                + retained_note + "Per-track speeds remain; the raw median keeps every track. "
                "Causes: jitter, curvature, backtracking, mislinking."),
            )
        )
    elif pli is not None and pli > max_path_length_inflation:
        flags.append(
            Flag(
                "warn",
                "noise_dominated_tracking",
                _lead("The tracks zigzag more than they advance, so path speeds read high; quote fitted rates.",
                f"The median track's path is {pli:.2f}x its straight-line extent (limit {max_path_length_inflation:.2f}x), "
                "so path speeds read roughly that much too high; fitted-axis rates less so. "
                "Jitter, curved or backtracking paths, and mislinking can each cause this; "
                "the ratio does not say which."),
            )
        )

    if qc.get("catastrophe_bracket_inverted"):
        n_lo = qc.get("catastrophe_n_events_lower")
        n_hi = qc.get("catastrophe_n_events_upper")
        flags.append(
            Flag(
                "warn",
                "catastrophe_bracket_inverted",
                _lead("The two comet disappearance estimates are not a range; report them as separate numbers.",
                f"The lower estimate counts {n_lo} backward gaps, where a comet reappears "
                f"mid-track; the upper counts {n_hi} unexplained disappearances, where a track "
                "ends. Reduce max_gap_frames and check whether lower still exceeds upper."),
            )
        )

    if qc.get("dynamics_phase_quantities_observable") is False:
        max_excursion = qc.get("dynamics_max_raw_axis_excursion_um")
        excursion_floor = qc.get("dynamics_raw_excursion_floor_um")
        evidence = (
            f" Raw axis excursion {max_excursion:.3g} µm; floor {excursion_floor:.3g} µm." if max_excursion is not None and excursion_floor is not None else ""
        )
        flags.append(
            Flag(
                "warn",
                "dynamics_below_phase_resolution",
                _lead("No phase was resolved; report percent time and dynamicity as unknown, not zero.",
                "No directional phase cleared duration/displacement criteria."
                + evidence + " Acquire faster for shorter phases; lowering minimum "
                "duration weakens each fitted rate's evidence."),
            )
        )

    if (
        qc.get("catastrophe_near_sampling_ceiling") is True
        or qc.get("catastrophe_sampling_collapse_suspected") is True
    ):
        upper = qc.get("catastrophe_freq_upper_per_min")
        ceiling = qc.get("catastrophe_sampling_ceiling_per_min")
        # In comet mode the ceiling follows the track minimum, so quote the
        # interval count per comet track, not the phase minimum.
        track_minimum = (
            qc.get("catastrophe_sampling_ceiling_basis") == "comet_track_minimum"
            and qc.get("dynamics_min_track_intervals") is not None
        )
        n_intervals = (
            qc.get("dynamics_min_track_intervals")
            if track_minimum
            else qc.get("dynamics_min_phase_intervals")
        )
        minimum_unit = "track" if track_minimum else "phase"
        collapsed = qc.get("catastrophe_sampling_collapse_suspected") is True
        # One name for one thing: in comet mode the trust line calls these
        # numbers comet disappearance rates, so the flag does too.
        rate_name = (
            "comet disappearance rate" if qc.get("comet_mode") else "catastrophe rate"
        )
        estimate_name = (
            "comet disappearance estimate"
            if qc.get("comet_mode")
            else "catastrophe estimate"
        )
        if collapsed and ceiling is not None:
            raw_reversals = qc.get("dynamics_raw_axis_reversals_above_floor")
            resolved_reversals = qc.get("dynamics_resolved_direction_reversals")
            step_floor = qc.get("dynamics_raw_step_displacement_floor_um")
            noise_floor = qc.get("dynamics_raw_step_noise_floor_um")
            estimated_noise_conflict = (
                qc.get("dynamics_reversal_floor_basis")
                == "phase_displacement_floor_estimated_noise_conflict"
                and isinstance(noise_floor, (int, float, np.integer, np.floating))
            )
            if estimated_noise_conflict:
                evidence_text = (
                    f"{raw_reversals} raw reversals exceed {step_floor:.3g} µm; "
                    f"{resolved_reversals} survived. The track-derived {noise_floor:.3g} µm noise floor "
                    "cannot separate aliasing, localisation error and mislinking. "
                )
            else:
                evidence_text = (
                    f"{raw_reversals} raw reversals exceed the independent {step_floor:.3g} µm "
                    f"floor; {resolved_reversals} survived. "
                )
            flags.append(
                Flag(
                    "warn",
                    "catastrophe_near_sampling_ceiling",
                    _lead(f"Direction changes were lost; zero or missing {rate_name} is not evidence of rarity.",
                    evidence_text
                    + (f"Comet tracks need {n_intervals} intervals (phases {qc.get('dynamics_min_phase_intervals')}), "
                       if track_minimum and qc.get('dynamics_min_phase_intervals') is not None
                       else f"A {minimum_unit} needs {n_intervals} intervals, ")
                    + f"so rates above {ceiling:.3g} per min are unresolved. If the reversals are real, image faster, preserving signal."),
                )
            )
        elif upper is not None and ceiling is not None:
            exceeds = bool(qc.get("catastrophe_exceeds_sampling_ceiling"))
            shortest, share, loss = _sampling_loss(upper, ceiling)
            relationship = (
                "exceeds"
                if exceeds
                else f"is {share * 100:.0f}% of"
            )
            if track_minimum:
                ceiling_text = (
                    f"Tracks under {n_intervals} intervals ({shortest:.3g} s) are not counted; "
                    f"at that rate, about {loss * 100:.0f}% of exponential lifetimes are shorter"
                )
            else:
                interval_text = (
                    f" ({n_intervals} intervals)" if n_intervals is not None else ""
                )
                ceiling_text = (
                    f"The shortest resolved phase is {shortest:.3g} s{interval_text}; "
                    f"at that rate, about {loss * 100:.0f}% of exponential durations are shorter and go unresolved"
                )
            flags.append(
                Flag(
                    "warn",
                    "catastrophe_near_sampling_ceiling",
                    # Comets under the track minimum: lead with the share lost, since
                    # "near the ceiling" misreads a rate at 14% of it.
                    _lead(f"The {rate_name} leaves out about {loss * 100:.0f}% of lifetimes, those under {shortest:.3g} s.",
                    ("The upper estimate, from unexplained track endings, is " if qc.get('comet_mode') else "The upper catastrophe estimate is ")
                    + f"{upper:.3g} per min, which {relationship} the {ceiling:.3g} per min ceiling; report that limit beside it. "
                    + ceiling_text + ".")
                    if track_minimum and not exceeds else
                    _lead(f"The {rate_name} is {'above' if exceeds else 'near'} the highest resolvable rate; report that limit beside it.",
                    ("The upper estimate, from unexplained track endings, is " if qc.get('comet_mode') else "The upper catastrophe estimate is ")
                    + f"{upper:.3g} per min, which {relationship} the {ceiling:.3g} per min ceiling. "
                    + ceiling_text + "."),
                )
            )

    if qc.get("comet_mode") and qc.get("border_terminations"):
        flags.append(
            Flag(
                "info",
                "border_censoring_informative",
                _lead("The disappearance rate is given with and without tracks ending at the image edge.",
                f"{qc['border_terminations']} tracks end within {_fmt(qc.get('border_px'), 0)} px "
                "of the imaging boundary. The upper estimate counts these endings; "
                "the edge-excluded rate leaves out those tracks' growth time as well as their endings. "
                "Censoring may depend on cortex location or catastrophe risk."),
            )
        )

    # Modality flags. Both of these describe what the *marker* can support, which
    # is true whether or not anything was measured — so the flag still fires. What
    # is not true on an empty run is the opening claim that dynamics WERE measured,
    # or that a shrinkage rate IS reported. A run that detected nothing carried
    # "Dynamics were measured from EB-comet tracks" as its only substantive
    # statement, which is the defect these two branches exist to prevent.
    measured_dynamics = n_segments_measured > 0
    # The mode was not recorded anywhere. Both modality flags below key off a
    # truthy `comet_mode`, so without this branch an unrecorded mode produces no
    # flag at all — and the connector reproduces flags but derives its own
    # verdict from flag *levels*, never carrying this module's verdict prose. So
    # the sentence `verdict` writes for this state reaches nobody using the
    # connector, and silence there reads as ordinary labelled-tip data.
    #
    # `get(..., False)` distinguishes a recorded `null` from an absent key; only
    # the first means `assess` looked and could not tell.
    if qc.get("comet_mode", False) is None and measured_dynamics:
        flags.append(
            Flag(
                "warn",
                "marker_mode_unrecorded",
                _lead("The marker type is unrecorded, so shrinkage, rescue and dynamicity are unverified.",
                "No mode in summary.dynamics, params.dynamics or segment table. "
                "Shrinkage, rescue, dynamicity and percent-time-shrink are missing data; re-run dynamics with explicit "
                "marker mode or restore original params.dynamics. Growth, track statistics "
                "and counts are unaffected."),
            )
        )
    if qc.get("comet_mode"):
        if measured_dynamics:
            opening = (
                f"Measured {n_segments_measured} segments. Shrinkage, rescue and dynamicity are not measured. "
            )
            if n_backward_run_tracks:
                # A comet marks a growing end; five frames backward is two comets
                # joined. The whole message stays within 60 words.
                opening += (
                    f"{n_backward_run_tracks} {'track runs' if n_backward_run_tracks == 1 else 'tracks run'} "
                    "backward for 5+ frames, likely two comets joined; view them. "
                )
        elif dynamics_withheld_after_geometry_edit:
            opening = (
                "Geometry edits withheld dynamics, not zero, until remeasured. "
                "Shrinkage, rescue and dynamicity are not measured. "
            )
        else:
            opening = (
                "No segments; dynamics unmeasured, not zero. Shrinkage, rescue and dynamicity are not measured. "
            )
        flags.append(
            Flag(
                "info",
                "segments_from_comets",
                _lead("EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe.",
                    opening + "Apparent comet disappearance rates include catastrophe, pause, "
                    "focal-plane loss, photobleaching, threshold loss or tracking failure, "
                    "so they cannot bound catastrophe frequency."),
            )
        )
    elif labelled_tip_mode_asserted:
        rests_on = (
            "Reported shrinkage/rescue/catastrophe/dynamicity depend on that declaration." if measured_dynamics else "Geometry edits withheld segments/rates, not zero; after remeasurement they depend on the declaration." if dynamics_withheld_after_geometry_edit else "No segments; no shrinkage/rescue/catastrophe/dynamicity measured. The declaration changes nothing until measurement."
        )
        flags.append(
            Flag(
                "info",
                "labelled_tip_mode_asserted",
                _lead("The labelled-tip declaration is unchecked, and EB comets cannot establish shrinkage, rescue or catastrophe.",
                "Operator used --marker-mode labelled_tip; imaging modality is unchecked. "
                f"{rests_on}"),
            )
        )

    # Supplied analysis inputs. The detection-stage finding is a warn so that an
    # unassessed detector never grades better than an assessed one that passed;
    # the region finding is information about scope, true whatever was measured.
    if checks_info is not None:
        flags.append(_detection_quality_flag(checks_info))
    if region_info is not None:
        flags.append(
            _roi_restricted_flag(
                region_info,
                comet_mode=qc.get("comet_mode"),
                n_segments=n_segments_measured,
                shapes=roi_shapes,
                sweep_counts_quoted=any(
                    flag.code == "detection_count_threshold_dependent"
                    for flag in flags
                ),
            )
        )
    padding_info = qc.get("padding_excluded")
    if isinstance(padding_info, dict) and (padding_info.get("n_pixels") or 0) > 0:
        n_padding = int(padding_info["n_pixels"])
        fraction = padding_info.get("fraction")
        share = (
            f"They are {fraction * 100:.1f}% of the field, hold"
            if isinstance(fraction, (int, float)) and math.isfinite(fraction)
            else "They hold"
        )
        flags.append(
            Flag(
                "info",
                "padding_excluded",
                _lead(
                    f"{n_padding} px of edge padding lie outside the image; no number is withheld.",
                    f"{share} one value in every frame and touch the border, "
                    "so they gave no detections and no noise samples.",
                ),
            )
        )
    return flags


def growth_without_flagged_tracks(
    segments: Optional[pd.DataFrame], qc: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """How far the tracks ``noise_dominated_tracking`` names move the growth rate.

    The median growth-segment speed with every segment, and without the
    segments of the tracks whose path zigzags (``path_speed_unreliable_track_ids``
    and ``high_path_inflation_track_ids``). ``ratio`` is the second over the
    first; ``mtrack.trust`` applies it to the headline median, so the measure
    holds whatever estimator produced that median. None when no growth
    segment exists or no track is named.
    """
    if segments is None or len(segments) == 0:
        return None
    if not {"track_id", "kind", "speed_um_min"} <= set(segments.columns):
        return None
    named: set[int] = set()
    for key in ("path_speed_unreliable_track_ids", "high_path_inflation_track_ids"):
        for value in qc.get(key) or []:
            try:
                named.add(int(value))
            except (TypeError, ValueError):
                continue
    growth = segments.loc[segments["kind"] == "growth"]
    speeds = pd.to_numeric(growth["speed_um_min"], errors="coerce").to_numpy(dtype=float)
    ids = pd.to_numeric(growth["track_id"], errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(speeds) & np.isfinite(ids)
    speeds, ids = speeds[finite], ids[finite]
    if not named or speeds.size == 0:
        return None
    left_out = np.isin(ids.astype(np.int64), np.fromiter(named, dtype=np.int64))
    kept = speeds[~left_out]
    median_all = float(np.median(speeds))
    median_kept = float(np.median(kept)) if kept.size else None
    return {
        "n_tracks_left_out": int(len(named)),
        "n_segments_left_out": int(left_out.sum()),
        "n_segments": int(speeds.size),
        "median_all_segments_um_min": median_all,
        "median_without_um_min": median_kept,
        "ratio": (
            median_kept / median_all
            if median_kept is not None and median_all > _EPS
            else None
        ),
    }


def growth_without_reversal_fits(
    segments: Optional[pd.DataFrame], summary: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """How far the growth fits with an unresolved direction change move the rate.

    The median growth-segment speed with every segment, and without the fits
    ``dynamics`` lists in ``phase_sampling_resolution.growth_segments_with_unresolved_reversals``.
    ``ratio`` is the second over the first, applied to the headline by
    ``mtrack.trust``. None when nothing is listed.
    """
    dynamics = summary.get("dynamics") if isinstance(summary, Mapping) else None
    resolution = dynamics.get("phase_sampling_resolution") if isinstance(dynamics, Mapping) else None
    listed = resolution.get("growth_segments_with_unresolved_reversals") if isinstance(resolution, Mapping) else None
    if not listed or segments is None or len(segments) == 0:
        return None
    if not {"track_id", "segment_index", "kind", "speed_um_min"} <= set(segments.columns):
        return None
    pairs = {(int(pair[0]), int(pair[1])) for pair in listed if isinstance(pair, (list, tuple)) and len(pair) == 2}
    growth = segments.loc[segments["kind"] == "growth"]
    speeds = pd.to_numeric(growth["speed_um_min"], errors="coerce").to_numpy(dtype=float)
    keys = list(zip(growth["track_id"].astype(int), growth["segment_index"].astype(int)))
    affected = np.array([key in pairs for key in keys], dtype=bool)
    finite = np.isfinite(speeds)
    speeds, affected = speeds[finite], affected[finite]
    if speeds.size == 0 or not affected.any():
        return None
    kept = speeds[~affected]
    median_all = float(np.median(speeds))
    median_kept = float(np.median(kept)) if kept.size else None
    return {
        "n_segments_left_out": int(affected.sum()),
        "n_segments": int(speeds.size),
        "median_all_segments_um_min": median_all,
        "median_without_um_min": median_kept,
        "ratio": (
            median_kept / median_all
            if median_kept is not None and median_all > _EPS
            else None
        ),
    }


def verdict(
    qc: dict[str, Any],
    summary: dict[str, Any],
    flags: Sequence[Flag],
    *,
    detections_known: Optional[bool] = None,
    calib: Optional[Calibration] = None,
    n_frames: Optional[int] = None,
    params: Optional[Mapping[str, Any]] = None,
) -> str:
    """A specific, non-hedging assessment, meant to be read aloud.

    Built deterministically from the numbers in ``qc`` and ``summary`` so the
    same result always produces the same sentence. It opens with the two trust
    lines of ``qc.trust`` (growth rate, then event rates), then states what was
    measured, then the routine notes. No "may", no "possibly", no "consider
    whether". A usable number is not a validation against ground truth, and
    the verdict says so.

    This is the last step of every QC assessment: :func:`assess` calls it, and
    so does curation after it adds its own flags. So it also rebuilds
    ``qc["trust"]`` from the ``flags`` it is given, and the two can never
    disagree. ``calib`` and ``n_frames`` feed :func:`mtrack.trust.assess_trust`;
    a caller that has no calibration keeps the range findings of the trust
    block already in ``qc``.
    """
    previous = qc.get("trust") if isinstance(qc, Mapping) else None
    trust = assess_trust(
        qc,
        summary,
        flags,
        calib=calib,
        n_frames=n_frames,
        params=params,
        previous=previous,
    )
    if isinstance(qc, dict):
        qc["trust"] = trust
        qc["trust_rules_revision"] = TRUST_RULES_REVISION
    trust_lines = [trust["growth_rate"]["line"], trust["event_rates"]["line"]]
    growth_status = trust["growth_rate"]["status"]
    event_status = trust["event_rates"]["status"]
    growth_reportable = growth_status in ("usable", "usable_with_caveats")
    events_reportable = event_status in ("usable", "usable_with_caveats")
    parts: list[str] = list(trust_lines)
    n_tracks = qc.get("n_tracks") or 0
    n_an = qc.get("n_tracks_analysed") or 0
    # Optional, not ``or 0`` — see the matching note in `_build_flags`.
    n_detections = _optional_count(qc.get("n_detections"))
    # Whether the detection count is known at all. Zero and unknown are
    # different claims, and only the first of them licenses "this run measured
    # nothing".
    #
    # `assess` decides this from four states and passes its answer in. Deriving
    # it here a second time is what let the flag and the verdict disagree: with
    # the detections table never written, `assess` correctly withheld
    # `no_detections` while this function — which sees only the flattened `qc`
    # block and the summary, neither of which carries `detections_present` —
    # still opened with "The detector found 0 spots, so nothing was tracked …
    # and this run measured nothing at all". The caller's answer wins.
    #
    # The fallback covers a `qc` block assembled by hand rather than by
    # `assess`. It reads the one signal that survives into the summary: an
    # explicit ``None`` count is `curation`'s way of saying the detection total
    # could not be reconstructed from an imported result. It cannot see a
    # never-written table, which is precisely why `assess` passes its own.
    if detections_known is None:
        detections_known = not (
            isinstance(summary, dict)
            and "n_detections" in summary
            and summary["n_detections"] is None
        )
    # A track is built out of detections, so any track proves detection ran —
    # whatever the detections field says. This is the signal that survives
    # `io.read_result` collapsing `detections: null` into an empty frame; the
    # table is not.
    tracks_exist = (
        n_tracks > 0
        or n_an > 0
        or int(qc.get("n_tracks_in_points") or 0) > 0
        or int(qc.get("n_track_points") or 0) > 0
    )
    min_len = qc.get("min_track_length_frames")
    count_source = qc.get("track_filter_count_source")

    if n_an == 0 and not qc.get("tracks_before_filter_known"):
        # This return precedes the zero-detection branch below, so it is the one
        # place a count reaches the reader without that branch having vetted it.
        # It read `qc.get('n_detections', 0)` and so announced "The detection
        # step found 0 spots" for a result whose detections table was never
        # written — a fabricated zero inside a sentence whose whole point is
        # that QC cannot tell what happened.
        return " ".join(trust_lines) + " " + (
            "No analysed tracks are present, and the pre-filter track count was not "
            "recorded, so QC cannot tell whether linking produced none or filtering "
            "discarded all of them. "
            + (
                f"The detection step found {n_detections} spots."
                if n_detections is not None
                else "The detection count was not recorded either, so the detector "
                "cannot be ruled in or out."
            )
        )

    # Nothing was detected, so the rest of this function has nothing to describe.
    # Running it anyway is how this verdict came to close with "This is EB-comet
    # data: growth is measured directly" on a run that measured nothing, and to
    # analyse a 0.0 px linking gate that never gated anything. Calibration
    # provenance is the one thing still worth stating: it is read from the movie,
    # not from the tracks, so it survives an empty run and is what the re-run will
    # use.
    region_info = qc.get("analysis_region")
    region_info = region_info if isinstance(region_info, dict) else None
    checks_info = qc.get("detection_checks")
    checks_info = checks_info if isinstance(checks_info, dict) else None
    if n_detections == 0 and detections_known and not tracks_exist:
        threshold = qc.get("detection_threshold_snr")
        codes = ", ".join(f.code for f in flags if f.level == "warn")
        roi_before = (region_info or {}).get("n_detections_before_roi")
        if isinstance(roi_before, int) and roi_before > 0:
            opener = (
                f"None of the {roi_before} detections lay inside the region of interest"
            )
        elif checks_info is not None:
            opener = (
                f"The detections supplied by {checks_info.get('detector') or 'the external detector'} "
                "contain no row for the analysed frames"
            )
        else:
            opener = "The detector found 0 spots" + (
                f" at threshold_snr={_fmt_threshold(threshold)}"
                if threshold is not None
                else ""
            )
        stage = (
            "region"
            if isinstance(roi_before, int) and roi_before > 0
            else "detection step"
        )
        return " ".join(trust_lines) + " " + (
            opener
            + ", so nothing was tracked, nothing was segmented, and this run measured "
            "nothing at all. Every number in the summary is null because there was no "
            "data behind it, not because a measurement returned zero: none of them may "
            "be quoted, compared or pooled. "
            + (
                "Calibration came from "
                f"{qc.get('calibration_source')} and still stands — it is read from the "
                "movie, not from the tracks"
                if qc.get("calibration_source") not in (None, "assumed")
                else "Calibration is assumed, so it would need supplying too"
            )
            + ". "
            + (
                f"Fix the {stage} first ({codes}), then re-run; until the "
                "detector fires there is nothing downstream to assess."
                if codes and stage == "detection step"
                else f"Fix the {stage} first ({codes}), then re-run; until a detection "
                "lies inside it there is nothing downstream to assess."
                if codes
                else "Fix the detection step first, then re-run; until the detector "
                "fires there is nothing downstream to assess."
            )
        )

    step_text = (
        f", with a median frame-to-frame step of "
        f"{_fmt(qc.get('median_step_px'), 1)} px"
        if qc.get("median_step_px") is not None
        else ""
    )
    if qc.get("tracks_before_filter_known"):
        if count_source == "points_include_below-filter_tracks":
            parts.append(
                f"{n_an} of {n_tracks} tracks meet the {min_len}-frame filter"
                + step_text
                + "."
            )
        else:
            parts.append(
                f"{n_an} of {n_tracks} linked tracks survived the {min_len}-frame "
                "filter"
                + step_text
                + "."
            )
    else:
        parts.append(
            f"{n_an} analysed tracks are present and meet the {min_len}-frame filter"
            + step_text
            + ", but the pre-filter track count was not recorded, so how many tracks "
            "were discarded is unknown."
        )

    if region_info is not None:
        fraction = region_info.get("fraction_of_field")
        parts.append(
            "The analysis was restricted to a region of interest"
            + (
                f" covering {fraction * 100:.1f}% of the field"
                if isinstance(fraction, (int, float)) and math.isfinite(fraction)
                else ""
            )
            + ", so these counts describe that region, not the field."
        )
    if checks_info is not None:
        parts.append(
            f"Detections were supplied by {checks_info.get('detector') or 'an external detector'}, "
            "not made by mtrack, so the detection stage itself was not assessed: "
            "nothing here vouches for detection recall or precision."
        )

    if qc.get("calibration_source") == "assumed":
        known = {"metadata", "user", "provided"}
        if (
            qc.get("pixel_size_calibration") == "assumed"
            and qc.get("frame_interval_calibration") in known
        ):
            parts.append(
                "Pixel size is assumed, so distances and spatial rates are "
                "placeholders; the frame interval was supplied, so durations and "
                "per-minute frequencies remain calibrated."
            )
        elif (
            qc.get("pixel_size_calibration") in known
            and qc.get("frame_interval_calibration") == "assumed"
        ):
            parts.append(
                "Frame interval is assumed, so durations and per-minute rates are "
                "placeholders; pixel size was supplied, so distances in µm remain "
                "calibrated."
            )
        else:
            parts.append(
                "Calibration provenance is aggregate and cannot identify which axis "
                "was assumed, so both spatial and temporal physical quantities must be "
                "treated as uncalibrated."
            )
    else:
        parts.append(
            f"Calibration came from {qc.get('calibration_source')}: a 20 µm/min comet "
            f"moves {_fmt(qc.get('expected_step_px_at_20um_min'), 1)} px per frame at "
            "this scale"
            + (
                f", and the observed 95th-percentile step of "
                f"{_fmt(qc.get('p95_step_px'), 1)} px corresponds to "
                f"{_fmt(qc.get('observed_p95_speed_um_min'), 1)} µm/min."
                if qc.get("p95_step_px") is not None
                else "."
            )
        )

    gate = qc.get("linking_distance_px")
    if gate is None:
        parts.append(
            "The linking distance was not recorded in the run parameters, so the "
            "single most informative check on mislinking could not be made."
        )
    elif qc.get("linking_gate_type") == "prediction_residual":
        over = qc.get("fraction_steps_over_gate")
        gap_speed = qc.get("gap_closing_max_speed_px_per_frame")
        parts.append(
            f"The recorded {gate:.1f} px value is a motion prediction-residual gate, "
            "not a raw-displacement ceiling. Its effective raw-step limit is "
            "state-dependent: predicted motion plus the residual allowance, with the "
            "angular cost able to tighten it."
            + (
                f" Gap closing separately caps implied speed at "
                f"{gap_speed:.1f} px/frame."
                if gap_speed is not None
                else " The gap-closing implied-speed cap was not recorded."
            )
            + (
                f" Therefore the {over * 100:.1f}% of raw real-detection steps beyond "
                f"{gate:.1f} px do not contradict the recorded parameters."
                if over is not None and over > 0
                else ""
            )
        )
    elif qc.get("linking_gate_type") == "unknown":
        parts.append(
            f"The nominal linking distance is {gate:.1f} px, but the linker method was "
            "not recorded, so QC cannot tell whether that number bounded raw "
            "displacement or motion-prediction residual."
        )
    else:
        r_p95 = qc.get("linking_gate_vs_p95_step")
        r_exp = qc.get("linking_gate_vs_expected_step")
        smax = qc.get("max_step_px")
        # The same rule `qc.trust` applies (``mtrack.trust.gate_truncation``), so
        # this sentence and the trust line can never disagree.
        truncation = gate_truncation(qc)
        plausible = required_step_px(qc)
        # Only single-frame steps are counted, so no step can legitimately be
        # longer than the gate. If one is, the recorded gate is not the gate that
        # produced these tracks and every gate-based check below is meaningless.
        over = qc.get("fraction_steps_over_gate")
        if over is not None and over > 0.01:
            parts.append(
                f"{over * 100:.0f}% of single-frame steps between real detections are "
                f"longer than the recorded {gate:.1f} px linking gate, which cannot "
                "happen — the recorded parameters do not describe the run that "
                "produced these tracks, so no mislinking check could be made."
            )
        elif truncation is not None:
            parts.append(
                f"The 95th-percentile step ({truncation['p95_step_px']:.1f} px) "
                f"reaches {truncation['fraction'] * 100:.0f}% of the {gate:.1f} px "
                "linking gate, so the fastest comets were cut off and the fitted "
                "rate reads low by an amount this run cannot measure."
            )
        elif (
            plausible is not None
            and gate < plausible[1]
            and qc.get("p95_step_px") is not None
        ):
            parts.append(
                f"The {gate:.1f} px linking gate is shorter than the "
                f"{plausible[1]:.1f} px a {plausible[0]:g} µm/min comet would need, "
                f"but the 95th-percentile step is {_fmt(qc.get('p95_step_px'), 1)} px, "
                "so the steps do not pile up against the gate."
            )
        elif (
            r_exp is not None
            and r_exp < 1.0
            and plausible is not None
            and gate >= plausible[1]
        ):
            parts.append(
                f"The {gate:.1f} px linking gate is below the "
                f"{_fmt(qc.get('expected_step_px_at_20um_min'), 1)} px a 20 µm/min comet "
                f"travels per frame, and above the {plausible[1]:.1f} px of the "
                f"fastest plausible growth for {qc.get('assay_label') or 'this assay'} "
                f"({plausible[0]:g} µm/min)."
            )
        elif r_p95 is not None and r_p95 <= 2.0:
            parts.append(
                f"The {gate:.1f} px linking gate is {r_p95:.1f}x the observed "
                "95th-percentile step, which is a well-conditioned assignment problem."
            )

    snr = qc.get("mean_snr")
    if snr is not None:
        parts.append(f"Mean detection SNR is {snr:.1f}.")

    physical_rates_available = bool(qc.get("physical_rate_calibrated"))
    g = (
        summary.get("growth_rate_um_min")
        if isinstance(summary, dict) and physical_rates_available
        else None
    )
    # The trust line already carries the value, so this sentence keeps only
    # what a reader needs beside it. It is left out when the rate is withheld,
    # because the verdict must not hand back a number the trust line refused.
    if growth_reportable and isinstance(g, dict) and g.get("median") is not None:
        parts.append(
            "The rate is the median, not the mean. Segment and track counts are "
            "descriptive: a statistical comparison needs the number of independent "
            "experiments and cells, which this result does not record."
        )
    sh = (
        summary.get("shrink_rate_um_min")
        if isinstance(summary, dict) and physical_rates_available
        else None
    )
    # A shrinkage rate is a fitted speed from the same tracks as the growth
    # rate, so the growth rate's trust governs whether it is stated.
    if growth_reportable and isinstance(sh, dict) and sh.get("median") is not None:
        parts.append(
            f"Median shrinkage rate is {sh['median']:.1f} µm/min from {sh['n']} segments."
        )
    fc = (
        summary.get("catastrophe_freq_per_min")
        if isinstance(summary, dict) and physical_rates_available and events_reportable
        else None
    )
    # Name the estimator from the recorded marker mode, never from whether two
    # numbers happen to be equal: equal comet estimates are still two
    # operational estimates, not a measured catastrophe frequency.
    dyn_block = summary.get("dynamics") if isinstance(summary, dict) else None
    comet = dyn_block.get("comet_mode") if isinstance(dyn_block, dict) else None
    if isinstance(fc, dict) and comet is True:
        # Each comet estimate is assessed on its own: `upper` is null without
        # the movie length, or when a region band removes all of its exposure,
        # while `lower` can still stand, and the reverse when the segmentation
        # recorded no backward-gap count.
        sentence = _comet_estimates_sentence(fc, dyn_block)
        if sentence:
            parts.append(sentence)
    elif isinstance(fc, dict) and fc.get("upper") is not None:
        convention = fc.get("convention") or "per minute of growth"
        if comet is False:
            point = fc.get("point")
            rate = _fmt_rate(point if point is not None else fc.get("upper"))
            if dyn_block.get("strict_transitions") is True:
                parts.append(f"Catastrophe frequency is {rate} {convention}.")
            else:
                # strict_transitions=False counts every entry into shrink, from
                # growth or from pause. The only build that did not record the
                # flag counted that way too.
                parts.append(
                    f"Entries into shrinkage from growth or pause occur at {rate} "
                    f"{convention}. This is the permissive transition convention "
                    "(strict_transitions = false), not the growth-to-shrink "
                    "catastrophe frequency."
                )
        else:
            parts.append(
                f"The growth-termination rate is {_fmt_rate(fc.get('upper'))} "
                f"{convention}. The marker mode was not recorded, so this rate is "
                "not identified as a catastrophe frequency."
            )

    if qc.get("dynamics_phase_quantities_observable") is False:
        parts.append(
            "Percent time and dynamicity were withheld, not measured as zero, "
            "because no directional phase met the recorded duration and "
            "displacement resolution while unresolved motion remained."
        )
    if qc.get("catastrophe_near_sampling_ceiling") is True and events_reportable:
        upper = qc.get("catastrophe_freq_upper_per_min")
        ceiling = qc.get("catastrophe_sampling_ceiling_per_min")
        if upper is not None and ceiling is not None:
            parts.append(
                _sampling_loss_sentence(
                    upper,
                    ceiling,
                    track_minimum=(
                        qc.get("catastrophe_sampling_ceiling_basis")
                        == "comet_track_minimum"
                    ),
                )
            )

    # The closing names routine QC notes. The preceding trust lines identify the flags that
    # affect reported quantities.
    unassessed = any(f.code == "detection_quality_unassessed" for f in flags)
    warns = [f for f in flags if f.level == "warn"]
    routine = set(trust.get("routine_notes") or [])
    routine_warns = [f.code for f in warns if f.code in routine]
    nothing_analysed = n_an == 0
    if nothing_analysed:
        parts.append(
            "No analysed tracks were produced, so there are no numbers to report."
        )
    else:
        if any(f.code == "assistant_edits_unreviewed" for f in warns):
            # A person settles it in the viewer; a re-run cannot.
            curation_qc = (
                qc.get("curation") if isinstance(qc.get("curation"), dict) else {}
            )
            n_review = curation_qc.get("n_needs_human_review")
            parts.append(
                (
                    f"{n_review} track(s) carry an assistant decision that awaits"
                    if isinstance(n_review, int) and n_review > 0
                    else "At least one track carries an assistant decision that awaits"
                )
                + " a person. This result is assistant-curated until a "
                "person confirms or undoes each decision in the viewer."
            )
        if unassessed:
            parts.append(
                "The detection stage was not assessed "
                "(detection_quality_unassessed): validate the external detector "
                "before publishing these numbers."
            )
        if routine_warns:
            parts.append(
                "Routine notes, which change no reported number: "
                + ", ".join(routine_warns)
                + "."
            )
        withheld_any = "withheld" in (growth_status, event_status)
        if not warns and not withheld_any:
            parts.append(
                "No implemented quality-check threshold was triggered for these "
                "numbers. That is not a validation against ground truth."
            )
        elif growth_reportable or events_reportable:
            parts.append(
                "A usable number is one that no implemented check withholds; that "
                "is not a validation against ground truth."
            )

    # `get(..., False)` rather than `get(...)`: an absent key and a recorded
    # `null` both come back `None` from a plain `get`, and only the second means
    # "assess looked and could not tell". A hand-assembled block with no
    # `comet_mode` at all is not making that claim.
    if qc.get("comet_mode", False) is None:
        # Every flag that depends on the marker mode keys off a truthy
        # `comet_mode`, so an unrecorded mode makes all of them silent — and
        # silence here reads as "ordinary labelled-tip data", which is the
        # reading that licenses quoting shrinkage and rescue. Say it instead.
        parts.append(
            "The marker mode was not recorded anywhere in this result — not in "
            "the dynamics summary, not in params.dynamics, not on the segment "
            "table — so whether this is EB-comet data cannot be determined from "
            "the file. If it is, shrinkage, rescue, dynamicity and "
            "percent-time-shrink are not observable and any value reported for "
            "them is missing data rather than a measurement. Those four are "
            "unverified until a dynamics re-run with an explicit mode or the "
            "original params.dynamics establishes the mode."
        )
    elif qc.get("comet_mode"):
        # "growth is measured directly" is a claim about this run, not about the
        # modality, so it needs a segment behind it. Detections without segments
        # is a real state — tracks too short or too few to segment — and saying
        # growth was measured there is the same defect as saying it on a run that
        # detected nothing.
        dynamics_summary = summary.get("dynamics") if isinstance(summary, dict) else None
        n_segments = (
            int(dynamics_summary.get("n_segments") or 0)
            if isinstance(dynamics_summary, dict)
            else 0
        )
        parts.append(
            (
                "This is EB-comet data: growth is measured directly; shrinkage and "
                "rescue are not observed."
                if n_segments > 0
                else "This is EB-comet data, but a curation edit changed track "
                "geometry after dynamics ran, so the growth rate was withheld, not "
                "measured; shrinkage and rescue are not observable from comets at all."
                if _dynamics_withheld_after_geometry_edit(summary, None)
                else "This is EB-comet data, but no segments were produced, so no "
                "growth rate was measured here; shrinkage and rescue are not "
                "observable from comets at all."
            )
            + " The catastrophe-frequency fields report apparent "
            "comet disappearance rates and are not bounds on catastrophe frequency."
        )
    return " ".join(parts)

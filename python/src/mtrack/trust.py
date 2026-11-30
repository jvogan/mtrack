"""Whether each number mtrack reports can be used: trust per quantity.

QC computes this once, in :func:`assess_trust`, and writes it into the result
as ``qc.trust``. Every surface (the command line, the review page, the
connector reply) prints what this block says and recomputes nothing::

    qc.trust = {
        "growth_rate": QuantityTrust,
        "event_rates": QuantityTrust,   # catastrophe, rescue, comet disappearance
        "routine_notes": [flag code, ...],
    }
    QuantityTrust = {
        "status": "usable" | "usable_with_caveats" | "withheld" | "not_measured",
        "blocking": [Reason, ...],   # non-empty exactly when status is "withheld"
        "caveats": [Reason, ...],    # only for "usable_with_caveats" and "withheld"
        "line": "one plain sentence",  # the value when usable, never when withheld
        "next_step": "one short instruction",  # also printed by the CLI
    }
    Reason = {"code": str, "source": "flag" | "calibration" | "linking_gate"
              | "measurement", "reason": "one sentence"}

Withholding governs what a surface prints, not what the result stores: a
withheld growth rate stays in ``summary.growth_rate_um_min``.

A quantity is withheld only when something measured in this movie shows the
number is unreliable; a setting that merely could cause trouble is a caveat.
The status is decided in this order:

1. ``withheld`` when the calibration gives a blocking reason. It comes first
   because it explains an empty run too: the automatic linking distance is
   derived from µm/min, so a pixel size typed in nanometres can leave every
   track too short to fit. It is the one case where ``withheld`` can stand
   for a quantity that holds no value, because the fault is what kept it from
   being computed and the remedy is the same.
2. ``not_measured`` when no analysed track exists, whatever else fired: there
   is nothing to withhold, and advice about the tracks would be advice about an
   empty set.
3. ``not_measured`` when the result holds no value for the quantity. A
   blocking reason that would have withheld a value is named in the line.
4. ``withheld`` when any other blocking reason applies.
5. ``usable_with_caveats`` when any caveat applies.
6. ``usable`` otherwise.

A printed growth rate states its expected error, the figure in
:data:`GROWTH_EXPECTED_ERROR_PERCENT` for its status, measured on simulated
movies against their known truth (:data:`EXPECTED_ERROR_MEANING`), and the
range its median takes over the settings the tool varied (:func:`growth_sensitivity`: the median without the
zigzag tracks, at other linking distances, at other detection thresholds). A
caveat whose effect is one of those measurements (:data:`MEASURED_GROWTH_CAVEATS`)
stays a caveat only when the measured shift exceeds the ``usable`` error;
otherwise it is a routine note. A shift over that error with no such caveat
adds the caveat ``growth_rate_setting_sensitive``.

Three kinds of reason are not QC flags, and are deliberately not new flag
codes, because the flag table and its levels are a fixed contract:

* **calibration** (:func:`calibration_reasons`): an axis is unknown, or a
  supplied value lies outside the range a light microscope produces, which is
  how a unit slip shows (107 µm/px is 107 nm typed as micrometres).
* **linking_gate** (:func:`gate_truncation`): the observed single-frame steps
  pile up against the linking distance, so the tracker refused real comet
  steps; ``linking_gate_unverified`` (a caveat) when the steps exceed it.
* **measurement**: the tracks do not move like comets
  (:func:`undirected_tracks`, code ``tracks_not_directed``); or the dynamics
  record says raw direction changes were lost before labelled-tip event rates
  were counted (comet estimates count endings, so for them the flag's caveat
  stands alone).

Two flags block or caveat by what fired: ``linking_too_permissive`` blocks
when its crowding or merged-track trigger holds and is a caveat when only the
gate-width triggers do (:func:`linking_triggers`), and ``drift_uncorrected``
blocks only when enough tracks corroborate the estimate
(:func:`drift_corroborated`). ``few_tracks`` blocks the growth rate only when
its median rests on fewer than ``GROWTH_MIN_SEGMENTS`` growth segments
(:func:`too_few_growth_segments`).
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional, Sequence

from .types import QC_FLAG_CODES

__all__ = [
    "DRIFT_MIN_TRACKS",
    "FLAG_EFFECTS",
    "FRAME_INTERVAL_S_RANGE",
    "GATE_CLIP_FRACTION",
    "GATE_WIDEN_FACTOR",
    "GROWTH_CAVEAT_SEGMENTS",
    "GROWTH_EXPECTED_ERROR_PERCENT",
    "GROWTH_MIN_SEGMENTS",
    "MEASURED_GROWTH_CAVEATS",
    "PIXEL_SIZE_UM_RANGE",
    "QUANTITIES",
    "REASON_SOURCES",
    "TRUST_STATUSES",
    "UNDIRECTED_TRACK_FRACTION",
    "advised_linking_px",
    "assess_trust",
    "calibration_reasons",
    "calibration_suggestion",
    "crowding_fired",
    "drift_corroborated",
    "flag_opening",
    "gate_sweep_px",
    "gate_truncation",
    "growth_segment_count",
    "growth_sensitivity",
    "expected_error_percent",
    "is_trust_block",
    "linking_rerun_px",
    "linking_triggers",
    "required_step_px",
    "stated_error_percent",
    "trust_for_result",
    "too_few_growth_segments",
    "truncation_floor_px",
    "undirected_tracks",
    "withheld_sentences",
]

QUANTITIES = ("growth_rate", "event_rates")
TRUST_STATUSES = ("usable", "usable_with_caveats", "withheld", "not_measured")
REASON_SOURCES = ("flag", "calibration", "linking_gate", "measurement")

BLOCKS = "blocks"
CAVEAT = "caveat"

#: Every built-in QC flag code, classified per quantity. ``BLOCKS`` withholds
#: the quantity, ``CAVEAT`` keeps it usable with that caveat, ``None`` means
#: the flag changes nothing about it. A code that is ``None`` for both
#: quantities is a routine note. The order is the priority in which a trust
#: line names its first reason. The reasoning for each row is in the comment
#: beside it; ``docs/CONTRACT.md`` carries the same table.
#:
#: Evidence quoted below comes from the six simulator presets at their default
#: seeds (``mtrack.synth.simulate_preset``), tracked with ``mtrack.track`` as
#: of 2026-11-14 and scored with ``mtrack.validate.score``: growth-rate median
#: error against truth, and the comet-disappearance estimate against the true
#: growth-termination rate.
FLAG_EFFECTS: dict[str, dict[str, Optional[str]]] = {
    # Its message: every distance, speed and rate is a placeholder. The
    # per-axis calibration reason states the same thing more precisely and
    # replaces this flag's reason when both are present.
    "no_calibration": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Dynamics did not run because an axis is unknown; nothing was measured
    # that a calibration would not change.
    "dynamics_skipped_no_calibration": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Blocks through its crowding and merged-track triggers, which are
    # measured in this movie's tracks. Through its gate-width triggers alone it
    # is a caveat (`_linking_blocks`): a wide gate is a setting, and on the
    # presets at hand-set gates of 14 to 30 px the rate stayed within 6% of
    # truth (rd-trust S3). Following its narrower-distance advice did not
    # change the one low_snr seed that is 11.6% low.
    "linking_too_permissive": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Its message: check calibration and tracking before quoting the speed. A
    # unit slip raises it (4458 µm/min at --pixel-size-um 107). Event rates
    # are per minute, not per µm, so only a caveat applies to them.
    "implausible_speed": {"growth_rate": BLOCKS, "event_rates": CAVEAT},
    # Its message: the drift adds a stated µm/min of directed motion to every
    # track. That is a bias in the fitted rate. Stationary spots read as
    # growth too, which moves the growth-time denominator of the event rates.
    # Blocks only when corroborated by enough tracks (`drift_corroborated`):
    # on sparse movies with no drift simulated the estimate read 0.54 to 0.74
    # px/frame, and the advised correction moved an exact rate to -18%
    # (rd-trust S1).
    "drift_uncorrected": {"growth_rate": BLOCKS, "event_rates": CAVEAT},
    # Labelled-tip polarity is unknown, so growth and shrink labels can invert;
    # dynamics did not run.
    "orientation_unresolved": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Curation changed track points; the earlier rates were withheld and need
    # a fresh dynamics run.
    "dynamics_stale_after_curation": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # The curated tracks differ from what the log describes, so a number cited
    # with that log does not belong to it.
    "curation_log_inconsistent": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Nothing was detected. Status is not_measured by the first rule above; the
    # row says what the flag would do on a result with a stray track.
    "no_detections": {"growth_rate": BLOCKS, "event_rates": BLOCKS},
    # Its message: the four quantities whose observability depends on the
    # marker must not be quoted; growth rate is unaffected. Rescue and the
    # catastrophe estimates are among them.
    "marker_mode_unrecorded": {"growth_rate": None, "event_rates": BLOCKS},
    # No phase was resolved, so a zero or missing transition rate is not a low
    # rate. The growth rate is absent, which not_measured already says.
    "dynamics_below_phase_resolution": {"growth_rate": None, "event_rates": BLOCKS},
    # Detection recall changes how many comets are measured, not how fast each
    # grows: bleaching (recall 0.57) is -4.8% and low_snr (0.56) is -1.5% on
    # growth. Comets fading below threshold end early, so disappearance
    # estimates run +20% over true terminations on both presets, against -5%
    # to +12% on the four presets where it does not fire.
    "detection_count_threshold_dependent": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Same reasoning: nothing vouches for the external detector's recall.
    "detection_quality_unassessed": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Same reasoning for supplied links: the step-size, crowding and null
    # checks still run on them, but nothing vouches for the tracker itself.
    "linking_external": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Its message: positions are unreliable and short segments cannot be
    # classified reliably. No preset fires it.
    "low_snr": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Its message is about precision ("wide confidence intervals"), not about
    # the values. It blocks the growth rate only when the
    # median rests on fewer than GROWTH_MIN_SEGMENTS growth segments
    # (`too_few_growth_segments`); otherwise it is a caveat. The event rates
    # are counts over growth time, not a median, so it stays a caveat there.
    "few_tracks": {"growth_rate": BLOCKS, "event_rates": CAVEAT},
    # Zigzag tracks qualify the fitted growth rate. If the share exceeds
    # UNDIRECTED_TRACK_FRACTION, tracks_not_directed withholds growth and event
    # rates.
    "noise_dominated_tracking": {"growth_rate": CAVEAT, "event_rates": None},
    # Cites the curation log; the numbers follow from the replayed edits.
    "human_curated": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # The numbers are assistant-curated while the edits await confirmation.
    "assistant_edits_unreviewed": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # The numbers describe the region, not the field.
    "roi_restricted": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # A max or mean Z projection measures in-plane motion and overlaps
    # comets from different planes, qualifying growth and event rates.
    "z_projection_2d": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # One plane of a Z stack: speeds are in-plane, and comets leaving the plane
    # end tracks that a catastrophe count would include. When the result
    # records the plane and the stack's depth, the measurement reason
    # `z_plane_endings` withholds the event rates (plane_of_stack).
    "z_plane_2d": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Step times between volumes are uncertain by the scan time.
    "z_scan_time": {"growth_rate": CAVEAT, "event_rates": CAVEAT},
    # Resampling makes distances right; an assumed-square Y is the usual
    # convention for a file that gives X only. Neither changes a number's use.
    "pixels_resampled": {"growth_rate": None, "event_rates": None},
    "pixel_y_assumed": {"growth_rate": None, "event_rates": None},
    # A vanished comet is not necessarily a catastrophe. Growth is measured
    # directly from comets.
    "segments_from_comets": {"growth_rate": None, "event_rates": CAVEAT},
    # The catastrophe and rescue fields rest on an unverified declaration.
    "labelled_tip_mode_asserted": {"growth_rate": None, "event_rates": CAVEAT},
    # The estimate is resolution-limited by a stated amount. Raw reversals lost
    # before counting are a separate blocking reason (source "measurement").
    "catastrophe_near_sampling_ceiling": {"growth_rate": None, "event_rates": CAVEAT},
    # The disappearance rate is given with and without the edge endings.
    "border_censoring_informative": {"growth_rate": None, "event_rates": CAVEAT},
    # Two estimates, not a range; each still stands on its own.
    "catastrophe_bracket_inverted": {"growth_rate": None, "event_rates": CAVEAT},
    # Gap fills carry no detection. low_snr (28% gap points) is -1.5% on
    # growth; its back-gap estimate is 0.91 per minute against 0 to 0.15 on
    # the other presets, because bridged gaps become back-gap reappearances.
    "many_interpolated_points": {"growth_rate": None, "event_rates": CAVEAT},
    # The segment fit excludes short tracks. The flag leaves both rates
    # reportable.
    "many_short_tracks": {"growth_rate": None, "event_rates": None},
    # Unmeasured drift can bias the fitted speed, so qualify the growth rate.
    "drift_not_estimable": {"growth_rate": CAVEAT, "event_rates": None},
    # Padding was left out of detection and noise; the numbers describe the
    # recorded field, so nothing is withheld.
    "padding_excluded": {"growth_rate": None, "event_rates": None},
}

_FLAG_PRIORITY = {code: index for index, code in enumerate(FLAG_EFFECTS)}

#: The range of pixel sizes a light microscope produces, in µm per pixel. The
#: lower end is finer than a STED or SIM pixel (15-40 nm). The upper end is a
#: 1.25x objective on a 12.5 µm camera pixel; no objective that resolves a
#: microtubule comes within a factor of ten of it. A value outside is almost
#: always a unit slip: 107 is 107 nm typed as micrometres.
PIXEL_SIZE_UM_RANGE = (0.005, 10.0)

#: The range of frame intervals a microtubule time-lapse uses, in seconds per
#: frame. 5 ms is 200 frames per second, faster than any published comet or
#: tip time-lapse; 600 s is ten minutes, over which a comet at the slowest
#: plausible in-cell speed moves 80 µm. 2000 is 2000 ms typed as seconds.
FRAME_INTERVAL_S_RANGE = (0.005, 600.0)

#: The observed steps pile up against the linking distance, so the tracker
#: refused real comet steps, when the 95th-percentile single-frame step
#: reaches this fraction of the distance. Chosen from data: at the presets'
#: automatic distances the 95th percentile sits at 0.5 to 0.65 of the gate.
GATE_CLIP_FRACTION = 0.80

#: The factor by which the truncation advice widens the linking distance. The
#: true steps lie beyond the gate by an amount this run cannot see, so the
#: advice is one geometric step, and ``mtrack check`` at that distance covers
#: 0.75 to 1.5 times it.
GATE_WIDEN_FACTOR = 1.5

#: The tracks do not move like comets when more than this fraction of them
#: zigzag more than they advance (QC's ``fraction_tracks_path_speed_unreliable``:
#: path over 1.35 times the net range and under half of it kept as net
#: displacement). Chosen from data: simulated comets in time order stay at a
#: few percent; shuffled frames and noise go well above it.
UNDIRECTED_TRACK_FRACTION = 0.30

#: A drift estimate from fewer analysed tracks than this is not corroborated:
#: on a sparse movie a few comets moving the same way read as stage drift.
DRIFT_MIN_TRACKS = 20

#: A median growth rate from fewer growth segments than this is withheld
#: (``few_tracks`` blocks); from fewer than ``GROWTH_CAVEAT_SEGMENTS`` it is
#: usable with caveats, and ``few_tracks`` names the count. The unit is the
#: value the median is taken over, the segment (``summary.growth_rate_um_min.n``),
#: so a labelled tip that grows many times counts every growth phase. Chosen
#: from data: n segments resampled from real EB movies (docs/VALIDATION.md §5.8).
GROWTH_MIN_SEGMENTS = 12
GROWTH_CAVEAT_SEGMENTS = 30

#: Track motion is stage drift when at least this share of tracks moves with
#: the image drift (QC's ``fraction_tracks_moving_with_drift``). Static spots
#: on a drifting stage give 1.0; the presets record no measurable drift.
DRIFT_EXPLAINED_FRACTION = 0.5

#: The p99 step must also reach this fraction of the gate before a pile-up
#: counts as truncation: a narrow speed distribution near the gate is not.
GATE_TAIL_FRACTION = 0.95

#: Reassess stored trust blocks whose rule revision differs from the current revision.
#: Reassessment uses the recorded result inputs.
TRUST_RULES_REVISION = 16

#: ``mark_noise_clause`` names the noise share of marks in bright regions when
#: its measured upper bound reaches this share and rests on at least
#: ``MARK_NOISE_MIN_MARKS`` marks (``mtrack.detect.mark_noise_by_brightness``).
#: On five real movies the bound in bright cytoplasm was 0.28-0.87.
MARK_NOISE_MIN_SHARE = 0.10
MARK_NOISE_MIN_MARKS = 50

#: The speed the module's sanity anchor ``expected_step_px_at_20um_min`` uses.
_ANCHOR_SPEED_UM_MIN = 20.0

_SOURCE_RANK = {"calibration": 0, "linking_gate": 1, "flag": 2, "measurement": 3}


# --------------------------------------------------------------------------- #
# Small readers
# --------------------------------------------------------------------------- #


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            import numpy as np  # noqa: PLC0415

            if isinstance(value, (np.integer, np.floating)):
                value = float(value)
            else:
                return None
        except ImportError:  # pragma: no cover - numpy is a hard dependency
            return None
    number = float(value)
    return number if math.isfinite(number) else None


def _count(value: Any) -> Optional[int]:
    number = _finite(value)
    if number is None or number < 0 or number != int(number):
        return None
    return int(number)


def _flag_parts(flag: Any) -> tuple[str, str, str]:
    """``(level, code, message)`` of a :class:`Flag` or a written flag dict."""
    if isinstance(flag, Mapping):
        return (
            str(flag.get("level", "")),
            str(flag.get("code", "")),
            str(flag.get("message", "")),
        )
    return (
        str(getattr(flag, "level", "")),
        str(getattr(flag, "code", "")),
        str(getattr(flag, "message", "")),
    )


def flag_opening(message: str) -> str:
    """A flag message's first sentence, which summarizes the finding.

    Every QC message opens with one plain sentence followed by ". " and the
    explanation (``mtrack.qc._lead``); the test
    ``test_flag_messages_open_with_one_plain_sentence.py`` holds every flag to
    that. A message with no explanation is returned whole.
    """
    text = " ".join(str(message).split())
    head, separator, _rest = text.partition(". ")
    if not separator:
        return text
    return head + "."


def _clause(sentence: str) -> str:
    """A sentence as a clause to follow a colon: no closing full stop."""
    text = sentence.strip()
    while text.endswith("."):
        text = text[:-1]
    return text


def _lower_first(text: str) -> str:
    if len(text) > 1 and text[0].isupper() and not text[1].isupper():
        return text[0].lower() + text[1:]
    return text


def _fmt_number(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}"


def _fmt_rate(value: float) -> str:
    """A rate to three significant figures, as ``qc._fmt_rate`` prints it."""
    if value == 0:
        return "0"
    text = f"{float(value):#.3g}"
    return text[:-1] if text.endswith(".") else text


def _fmt_value(value: float) -> str:
    """A calibration value as typed, without trailing zeros."""
    return f"{value:g}"


def _reason(code: str, source: str, reason: str) -> dict[str, str]:
    return {"code": code, "source": source, "reason": " ".join(reason.split())}


def _roi_few_endings(qc: Mapping[str, Any], summary: Mapping[str, Any]) -> Optional[str]:
    """Give the reason a region's disappearance rate is withheld, or None. An ROI needs
    at least ``mtrack.events.MIN_ENDINGS`` observed endings, like a labelled region.
    """
    if not (isinstance(summary.get("analysis_region"), Mapping)
            or isinstance(qc.get("analysis_region"), Mapping)):
        return None
    dynamics = summary.get("dynamics") if isinstance(summary.get("dynamics"), Mapping) else {}
    cat = dynamics.get("catastrophe") if isinstance(dynamics.get("catastrophe"), Mapping) else {}
    risk = cat.get("risk_set") if isinstance(cat.get("risk_set"), Mapping) else {}
    endings = _count(risk.get("n_events_upper"))
    intervals = _count(risk.get("intervals_at_risk_upper"))
    from .events import MIN_ENDINGS  # noqa: PLC0415

    if endings is None:
        return None
    if endings < MIN_ENDINGS:
        return (f"Only {endings} ending{'' if endings == 1 else 's'} inside the region of interest; "
                f"a rate needs at least {MIN_ENDINGS}, as in a labelled region.")
    if intervals is not None and endings >= intervals:
        # The labelled regions' gate: the rate's 95% interval needs an upper end.
        return (f"All {endings} intervals at risk inside the region of interest ended, so the rate "
                "has no upper end.")
    return None


# --------------------------------------------------------------------------- #
# Calibration
# --------------------------------------------------------------------------- #

_KNOWN = frozenset({"metadata", "user", "provided"})


def _pixel_slip(value: float) -> str:
    low, high = PIXEL_SIZE_UM_RANGE
    if value > high:
        candidate = value / 1000.0
        nm = low <= candidate <= high
        camera = value <= 30.0
        if nm and camera:
            return (
                f"use {_fmt_value(candidate)} if it is nanometres, or divide a "
                "camera pixel by the magnification"
            )
        if nm:
            return f"use {_fmt_value(candidate)} if it is nanometres"
        if camera:
            return "divide the camera pixel by the magnification"
        return "the unit is micrometres per pixel"
    candidate = value * 1000.0
    if low <= candidate <= high:
        return f"use {_fmt_value(candidate)} if it is millimetres"
    return "the unit is micrometres per pixel"


def _interval_slip(value: float) -> str:
    low, high = FRAME_INTERVAL_S_RANGE
    if value > high:
        candidate = value / 1000.0
        if low <= candidate <= high:
            return f"use {_fmt_value(candidate)} if it is milliseconds"
        return "the unit is seconds per frame"
    candidate = value * 1000.0
    if low <= candidate <= high:
        return f"use {_fmt_value(candidate)} if it was divided by 1000"
    return "the unit is seconds per frame"


def calibration_suggestion(code: str, value: Any) -> Optional[float]:
    """The value a unit slip most likely meant, or None when none fits.

    A value above the range divided by 1000, or one below it multiplied by
    1000, when that lands inside the range: 107 µm/px gives 0.107, 2000 s
    gives 2.
    """
    number = _finite(value)
    if number is None or number <= 0:
        return None
    if code == "pixel_size_out_of_range":
        low, high = PIXEL_SIZE_UM_RANGE
    elif code == "frame_interval_out_of_range":
        low, high = FRAME_INTERVAL_S_RANGE
    else:
        return None
    if low <= number <= high:
        return None
    candidate = number / 1000.0 if number > high else number * 1000.0
    return candidate if low <= candidate <= high else None


def calibration_reasons(
    *,
    pixel_size_source: Any,
    frame_interval_source: Any,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
) -> list[dict[str, str]]:
    """Blocking reasons from the calibration: an unknown axis, or a slip.

    Both quantities need both axes: a growth rate is µm per minute, and the
    dynamics segmentation behind the event rates classifies phases with speed
    cut-offs (``docs/CONTRACT.md``, "Dynamic-instability segmentation is
    different").
    """
    reasons: list[dict[str, str]] = []
    px_known = pixel_size_source in _KNOWN
    dt_known = frame_interval_source in _KNOWN
    if not px_known:
        reasons.append(
            _reason(
                "pixel_size_unknown",
                "calibration",
                "Pixel size unknown; supply it to get µm/min.",
            )
        )
    if not dt_known:
        reasons.append(
            _reason(
                "frame_interval_unknown",
                "calibration",
                "Frame interval unknown; supply it to get per-minute rates.",
            )
        )
    px = _finite(pixel_size_um)
    if px_known and px is not None and px > 0:
        low, high = PIXEL_SIZE_UM_RANGE
        if not low <= px <= high:
            reasons.append(
                _reason(
                    "pixel_size_out_of_range",
                    "calibration",
                    f"Pixel size {_fmt_value(px)} µm/px is outside "
                    f"{_fmt_value(low)}–{_fmt_value(high)} µm/px; {_pixel_slip(px)}",
                )
            )
    dt = _finite(frame_interval_s)
    if dt_known and dt is not None and dt > 0:
        low, high = FRAME_INTERVAL_S_RANGE
        if not low <= dt <= high:
            reasons.append(
                _reason(
                    "frame_interval_out_of_range",
                    "calibration",
                    f"Frame interval {_fmt_value(dt)} s is outside "
                    f"{_fmt_value(low)}–{_fmt_value(high)} s; {_interval_slip(dt)}",
                )
            )
    for reason in reasons:
        # One sentence each, closed once.
        text = reason["reason"]
        if not text.endswith((".", "?")):
            reason["reason"] = text + "."
    return reasons


def _calibration_from_qc(
    qc: Mapping[str, Any],
    calib: Any,
    previous: Optional[Mapping[str, Any]],
) -> list[dict[str, str]]:
    px_source = qc.get("pixel_size_calibration")
    dt_source = qc.get("frame_interval_calibration")
    if px_source is None and calib is not None:
        px_source = getattr(calib, "pixel_size_source", None) or (
            "assumed" if getattr(calib, "source", None) == "assumed" else
            getattr(calib, "source", None)
        )
    if dt_source is None and calib is not None:
        dt_source = getattr(calib, "frame_interval_source", None) or (
            "assumed" if getattr(calib, "source", None) == "assumed" else
            getattr(calib, "source", None)
        )
    if px_source is None and dt_source is None and calib is None:
        # A hand-assembled block that records no calibration at all says
        # nothing either way; only an explicit unknown is a reason.
        px_source = dt_source = "metadata"
    reasons = calibration_reasons(
        pixel_size_source=px_source,
        frame_interval_source=dt_source,
        pixel_size_um=getattr(calib, "pixel_size_um", None) if calib is not None else None,
        frame_interval_s=(
            getattr(calib, "frame_interval_s", None) if calib is not None else None
        ),
    )
    if calib is None and isinstance(previous, Mapping):
        # A later reassessment (curation) that is not handed the calibration
        # keeps the range findings the first assessment made from it: the
        # calibration does not change between the two.
        seen = {reason["code"] for reason in reasons}
        for quantity in QUANTITIES:
            block = previous.get(quantity)
            if not isinstance(block, Mapping):
                continue
            for reason in block.get("blocking") or []:
                if (
                    isinstance(reason, Mapping)
                    and reason.get("source") == "calibration"
                    and str(reason.get("code", "")).endswith("_out_of_range")
                    and reason.get("code") not in seen
                ):
                    seen.add(str(reason["code"]))
                    reasons.append(
                        _reason(
                            str(reason["code"]),
                            "calibration",
                            str(reason.get("reason", "")),
                        )
                    )
    return reasons


# --------------------------------------------------------------------------- #
# Linking gate
# --------------------------------------------------------------------------- #


def required_step_px(qc: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    """``(speed µm/min, step px)``: a fast comet and its step, as a hint only.

    The speed is the top of the assay's plausible growth band, or 20 µm/min
    for an unnamed assay. No rule withholds a number on this assumed speed: it
    appears in advice text, labelled as an assumption, beside the distance the
    observed steps call for. None without both calibration axes, because a
    step in pixels needs both.
    """
    expected = _finite(qc.get("expected_step_px_at_20um_min"))
    if expected is None or expected <= 0:
        return None
    assay = qc.get("assay")
    band = qc.get("plausible_growth_um_min")
    top: Optional[float] = None
    if (
        assay not in (None, "unknown")
        and isinstance(band, (list, tuple))
        and len(band) == 2
    ):
        top = _finite(band[1])
    if top is None:
        top = _finite(qc.get("reference_speed_um_min")) or _ANCHOR_SPEED_UM_MIN
    return top, expected * top / _anchor_speed(qc)


def _anchor_speed(qc: Mapping[str, Any]) -> float:
    """The speed ``expected_step_px_at_20um_min`` was computed for."""
    anchor = _finite(qc.get("reference_speed_um_min"))
    return anchor if anchor is not None and anchor > 0 else _ANCHOR_SPEED_UM_MIN


def _raw_gate(qc: Mapping[str, Any]) -> Optional[float]:
    """The linking distance when it bounds raw single-frame displacement."""
    gate = _finite(qc.get("linking_distance_px"))
    gate_type = qc.get("linking_gate_type")
    if gate is None or gate <= 0 or gate_type in (None, "prediction_residual", "unknown"):
        return None
    over = _finite(qc.get("fraction_steps_over_gate"))
    if over is not None and over > 0.01:
        return None
    return gate


def gate_truncation(qc: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The facts of a linking distance that refused real comet steps, or None.

    The rule reads the observed steps, not an assumed speed: the
    95th-percentile single-frame step reaches ``GATE_CLIP_FRACTION`` of the
    linking distance. A gate that admits the comets leaves a tail of steps
    that thins out well inside it (the presets' automatic distances put the
    95th percentile at about 0.5 to 0.65 of the gate); a gate that refuses
    them leaves the steps that remain piled up against it. Because nothing
    here depends on the assay, naming a slow assay cannot clear a truncating
    gate, and a slow preparation whose steps stay short is not withheld
    however small the gate.

    Applies to a gate that bounds raw displacement. A pure motion
    prediction-residual gate has no fixed raw-step limit, and a gate the
    observed steps contradict is reported by ``linking_gate_unverified``.
    """
    gate = _raw_gate(qc)
    if gate is None:
        return None
    p95 = _finite(qc.get("p95_step_px"))
    if p95 is None or p95 < GATE_CLIP_FRACTION * gate:
        return None
    p99 = _finite(qc.get("p99_step_px"))
    if p99 is not None and p99 < GATE_TAIL_FRACTION * gate:
        # The tail thins out before the gate: a narrow speed distribution
        # sits near it, and nothing was cut off.
        return None
    facts: dict[str, Any] = {
        "gate_px": gate,
        "p95_step_px": p95,
        "fraction": p95 / gate,
        "bound": GATE_CLIP_FRACTION,
        "rerun_px": _round_up(GATE_WIDEN_FACTOR * gate),
        "crowded": crowding_fired(qc),
        "at_speed_limit": False,
    }
    hint = required_step_px(qc)
    if hint is not None:
        facts["hint_speed_um_min"], facts["hint_step_px"] = hint
    limit = speed_limit_px(qc)
    if limit is not None:
        facts["speed_limit_px"], facts["speed_limit_um_min"] = limit
        facts["speed_limit_factor"] = limit[1] / _anchor_speed(qc)
        facts["rerun_px"] = min(facts["rerun_px"], math.floor(limit[0] * 10) / 10)
        if facts["rerun_px"] <= gate:
            # The gate already admits motion faster than any microtubule
            # makes; steps that fill it are not comet steps, and a wider gate
            # would only admit more of them.
            facts["at_speed_limit"] = True
    return facts


def speed_limit_px(qc: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    """``(px, µm/min)``: the widest gate before QC calls it faster than biology.

    ``linking_too_permissive``'s speed-anchor trigger fires above
    ``max_gate_speed_factor`` (3) times the 20 µm/min step, 60 µm/min. Advice
    never sends the user past it. None without both calibration axes.
    """
    expected = _finite(qc.get("expected_step_px_at_20um_min"))
    if expected is None or expected <= 0:
        return None
    thresholds = qc.get("thresholds") if isinstance(qc.get("thresholds"), Mapping) else {}
    factor = _finite(thresholds.get("max_gate_speed_factor")) or 3.0
    return expected * factor, _anchor_speed(qc) * factor


def _um_per_px(qc: Mapping[str, Any]) -> Optional[float]:
    """Micrometres per pixel, from the linking distance QC records in both units.

    QC writes ``linking_distance_um`` only when the pixel size is calibrated,
    so None means the sentence gives pixels alone.
    """
    px = _finite(qc.get("linking_distance_px"))
    um = _finite(qc.get("linking_distance_um"))
    if px is None or um is None or px <= 0 or um <= 0:
        return None
    return um / px


def _distance(px: float, scale: Optional[float], digits: int = 1) -> str:
    """"3.3 µm (12.5 px)" with a known pixel size, else "12.5 px"."""
    pixels = f"{px:.{digits}f} px"
    if scale is None:
        return pixels
    um = px * scale
    return f"{um:.1f} µm ({pixels})" if um >= 1 else f"{um:.2f} µm ({pixels})"


def _gate_reason(facts: Mapping[str, Any], scale: Optional[float] = None) -> dict[str, str]:
    gate = _distance(facts["gate_px"], scale, 2)
    # "Steps between frames reach the linking distance" defines the distance
    # by use: how far a spot may move between frames and stay on its track.
    if facts.get("at_speed_limit"):
        # The limit is max_gate_speed_factor times the reference speed, both
        # settings, so the sentence names them rather than a biological maximum.
        anchor = facts["speed_limit_um_min"] / facts.get("speed_limit_factor", 3.0)
        text = (
            f"Steps between frames reach the {gate} linking distance, which "
            f"allows {_fmt_value(facts['speed_limit_um_min'])} µm/min, "
            f"{_fmt_value(facts.get('speed_limit_factor', 3.0))} times the "
            f"{_fmt_value(anchor)} µm/min reference speed; no distance gives a "
            "rate from this movie"
        )
    elif facts.get("crowded"):
        text = (
            f"Steps between frames reach the {gate} linking distance, and a "
            "longer one would join neighbouring spots; shorten the frame interval"
        )
    else:
        text = (
            f"Steps between frames reach the {gate} linking distance: 95th "
            f"percentile at {facts['fraction'] * 100:.0f}% of it "
            f"(bound {facts['bound'] * 100:.0f}%); re-run with ≥ "
            f"{_distance(facts['rerun_px'], scale)}"
        )
    return _reason("linking_gate_truncates_growth", "linking_gate", text + ".")


def undirected_tracks(
    qc: Mapping[str, Any], comet: Optional[bool]
) -> Optional[dict[str, Any]]:
    """The facts of tracks that do not move like comets, or None.

    Comet tracks are straight: on simulated movies in time order, at most a
    few percent of tracks zigzag more than they advance. When the frames are
    shuffled or the spots are noise, the linker still builds tracks, but they
    zigzag, and a fitted "growth rate" is then a property of the linking
    distance. Applies to comet data only: a labelled tip that grows and then
    shrinks retraces its path, which is what this measure counts.
    """
    if comet is not True:
        return None
    fraction = _finite(qc.get("fraction_tracks_path_speed_unreliable"))
    if fraction is None or fraction <= UNDIRECTED_TRACK_FRACTION:
        return None
    return {
        "fraction": fraction,
        "bound": UNDIRECTED_TRACK_FRACTION,
        "n": _count(qc.get("n_tracks_path_speed_unreliable")),
    }


def advised_after_truncation(facts: Mapping[str, Any]) -> Optional[float]:
    """The wider distance a truncation reason advises, or None when it is terminal."""
    if facts.get("crowded") or facts.get("at_speed_limit"):
        return None
    return facts.get("rerun_px")


def _undirected_reason(facts: Mapping[str, Any], other_distance: Optional[str]) -> dict[str, str]:
    """The ``tracks_not_directed`` reason.

    ``other_distance`` is "wider" or "narrower" when another blocking reason
    names a linking distance to try: a gate that refuses comet steps, or one
    that joins crowded spots, also makes tracks zigzag, so that distance comes
    first, and the advice ends if the tracks still zigzag there.
    """
    share = f"{facts['fraction'] * 100:.0f}% of tracks"
    if facts.get("n") is not None:
        share += f" ({facts['n']})"
    text = (
        f"{share} zigzag instead of advancing (bound "
        f"{facts['bound'] * 100:.0f}%)"
    )
    if other_distance is not None:
        text += (
            f"; try the {other_distance} linking distance first, then check the "
            "frame order"
        )
    else:
        text += "; check the frame order and the detection threshold"
    return _reason("tracks_not_directed", "measurement", text + ".")


def linking_triggers(qc: Mapping[str, Any]) -> set[str]:
    """Which of ``linking_too_permissive``'s triggers hold, read from the QC block.

    ``crowding`` (same-frame neighbours inside the gate) and ``merge`` (tracks
    that reverse at an outlier step) are measured in this movie's tracks and
    show that track identities are wrong. ``gate_wide`` (the gate over twice the
    95th-percentile step) and ``speed_anchor`` (the gate over three times a
    20 µm/min step) describe the setting, a risk factor only. An empty set means
    the block does not hold the numbers to tell.
    """
    out: set[str] = set()
    thresholds = qc.get("thresholds") if isinstance(qc.get("thresholds"), Mapping) else {}
    if crowding_fired(qc):
        out.add("crowding")
    merge = _finite(qc.get("fraction_tracks_suspect_merge"))
    merge_bound = _finite(thresholds.get("suspect_merge_fraction"))
    if merge is not None and merge > (merge_bound if merge_bound is not None else 0.15):
        out.add("merge")
    ratio = _finite(qc.get("linking_gate_vs_p95_step"))
    factor = _finite(thresholds.get("linking_permissive_factor")) or 2.0
    if ratio is not None and ratio > factor:
        out.add("gate_wide")
    speed_ratio = _finite(qc.get("linking_gate_vs_expected_step"))
    speed_factor = _finite(thresholds.get("max_gate_speed_factor")) or 3.0
    if speed_ratio is not None and speed_ratio > speed_factor:
        out.add("speed_anchor")
    return out


def _linking_blocks(qc: Mapping[str, Any]) -> bool:
    """Whether ``linking_too_permissive`` withholds: crowding or merged tracks.

    A block whose numbers name no trigger keeps the table's ``blocks``.
    """
    triggers = linking_triggers(qc)
    return not triggers or bool(triggers & {"crowding", "merge"})


def implausible_speed_blocks(qc: Mapping[str, Any], summary: Mapping[str, Any]) -> bool:
    """Whether ``implausible_speed`` is evidence against the growth rate.

    Outside the band for an unspecified assay (0.2 to 40 µm/min) the speed is
    physically implausible, and the flag withholds. Inside it, the speed only
    disagrees with the band of the assay the user named. That band is a prior
    about the sample, not a measurement of this movie (a drug can halve a
    comet's speed), so the flag is a caveat. A speed that cannot be read
    keeps the block.
    """
    from .qc import PLAUSIBLE_SPEED_UM_MIN  # noqa: PLC0415

    if qc.get("assay") in (None, "unknown"):
        return True
    growth = summary.get("growth_rate_um_min")
    speed = _finite(growth.get("median")) if isinstance(growth, Mapping) else None
    if speed is None:
        report = qc.get("path_speed_report")
        if isinstance(report, Mapping):
            speed = _finite(report.get("reportable_median_um_min"))
    if speed is None:
        speed = _finite(summary.get("median_path_speed_um_min"))
    if speed is None:
        return True
    low, high = PLAUSIBLE_SPEED_UM_MIN["unknown"]["growth"]
    return not low <= speed <= high


def drift_corroborated(qc: Mapping[str, Any]) -> bool:
    """Whether a drift estimate rests on enough tracks to act on.

    On a sparse movie a handful of comets moving the same way reads as stage
    drift: the easy preset with no drift simulated gave 0.54 to 0.74 px/frame
    on 3 of 24 movies, and correcting it moved an exact rate to -18%.
    """
    n = _count(qc.get("n_tracks_analysed"))
    return n is not None and n >= DRIFT_MIN_TRACKS


def growth_segment_count(summary: Mapping[str, Any]) -> Optional[int]:
    """How many growth segments the median growth rate is taken over, or None."""
    growth = summary.get("growth_rate_um_min") if isinstance(summary, Mapping) else None
    if not isinstance(growth, Mapping) or _finite(growth.get("median")) is None:
        return None
    return _count(growth.get("n"))


def too_few_growth_segments(summary: Mapping[str, Any]) -> bool:
    """Whether the median growth rate rests on fewer than ``GROWTH_MIN_SEGMENTS``.

    On the median real EB movie, a median of 11 segments missed the whole
    movie's median by more than 25% in one draw of twenty, and one of 12 by up
    to 24%; ``few_tracks`` then withholds the growth rate instead of
    qualifying it.
    """
    growth = summary.get("growth_rate_um_min") if isinstance(summary, Mapping) else None
    if not isinstance(growth, Mapping) or _finite(growth.get("median")) is None:
        return False
    if growth.get("n") is None:
        # Nothing records the count, so nothing licenses withholding on it.
        return False
    # A recorded count that is not a positive whole number (zero, a fraction,
    # text) cannot show that the median rests on enough segments.
    n = _count(growth.get("n"))
    return n is None or n < GROWTH_MIN_SEGMENTS


def _drift_caveat(qc: Mapping[str, Any]) -> dict[str, str]:
    magnitude = _finite(qc.get("drift_magnitude_px_per_frame"))
    n = _count(qc.get("n_tracks_analysed"))
    amount = f" of {magnitude:.2f} px/frame" if magnitude is not None else ""
    count = f"{n} tracks" if n is not None else "few tracks"
    return _reason(
        "drift_uncorrected",
        "flag",
        f"Drift{amount} rests on {count}, under {DRIFT_MIN_TRACKS}; confirm "
        "it on fixed marks before correcting.",
    )


def drift_explains_motion(qc: Mapping[str, Any]) -> Optional[dict[str, str]]:
    """The ``motion_explained_by_drift`` reason, or None.

    Fires when at least ``DRIFT_EXPLAINED_FRACTION`` of tracks move with the
    drift measured from the frames, whatever the track count: the fitted
    motion is then the stage's, not the comets'.
    """
    fraction = _finite(qc.get("fraction_tracks_moving_with_drift"))
    if fraction is None or fraction < DRIFT_EXPLAINED_FRACTION:
        return None
    magnitude = _finite(qc.get("drift_magnitude_px_per_frame"))
    amount = f" ({magnitude:.2f} px/frame)" if magnitude is not None else ""
    # The shift is measured from the frames, and comets growing in parallel
    # move the frames' content the same way as a drifting stage: the tracks
    # alone cannot tell the two apart, so no correction is advised here.
    return _reason(
        "motion_explained_by_drift",
        "measurement",
        f"{fraction * 100:.0f}% of tracks move with the whole image{amount}: "
        "stage drift or comets growing in parallel.",
    )


#: The caveat when drift could not be measured (``drift_not_estimable``).
DRIFT_UNCHECKED_REASON = "Drift could not be checked: no fixed features."

#: The next step when every track moves with the whole image.
DRIFT_OR_PARALLEL_NEXT_STEP = (
    "if a fixed mark (cell edge, debris) moves with the comets, re-run with --correct-drift."
)


def _gate_unverified(qc: Mapping[str, Any]) -> Optional[dict[str, str]]:
    over = _finite(qc.get("fraction_steps_over_gate"))
    gate = _finite(qc.get("linking_distance_px"))
    if over is None or gate is None or over <= 0.01:
        return None
    if qc.get("linking_gate_type") in ("prediction_residual", "unknown"):
        return None
    return _reason(
        "linking_gate_unverified",
        "linking_gate",
        f"{over * 100:.0f}% of steps exceed the recorded {gate:.1f} px linking "
        "distance, so the mislinking checks could not run.",
    )


#: The opening QC writes for ``linking_too_permissive`` when crowding fires
#: (``mtrack.qc``); the trust line takes its cause from it.
CROWDING_OPENING = "Crowded spots make speeds and rates unreliable."


def crowding_fired(qc: Mapping[str, Any]) -> bool:
    """Whether the same-frame crowding trigger of linking_too_permissive holds.

    QC measures it within the motion linker's own ambiguity radius when it
    recorded one (``crowding_radius_source``), else within the gate; a block
    stored before that radius existed keeps the gate measure.
    """
    key = (
        "fraction_detections_with_competitor_inside_crowding_radius"
        if qc.get("crowding_radius_source") == "prediction_residual"
        else "fraction_detections_with_same_frame_neighbour_inside_gate"
    )
    fraction = _finite(qc.get(key))
    thresholds = qc.get("thresholds") if isinstance(qc.get("thresholds"), Mapping) else {}
    bound = _finite(thresholds.get("max_in_gate_competitor_fraction"))
    if bound is None:
        bound = 1.0 - 1.0 / math.sqrt(2.0)
    return fraction is not None and fraction >= bound


def _round_up(value: float) -> float:
    return math.ceil(value * 10 - 1e-6) / 10


def truncation_floor_px(qc: Mapping[str, Any]) -> Optional[float]:
    """The narrowest linking distance at which these steps would not pile up.

    The observed 95th-percentile step divided by ``GATE_CLIP_FRACTION``,
    rounded up to 0.1 px. A narrower re-run keeps a subset of these steps, so
    its 95th percentile is no larger, and the truncation rule cannot fire on
    it at or above this distance. None when the block records no steps.
    """
    p95 = _finite(qc.get("p95_step_px"))
    if p95 is None or p95 <= 0:
        return None
    return _round_up(p95 / GATE_CLIP_FRACTION + 0.05)


def _narrowing_floor(qc: Mapping[str, Any]) -> tuple[Optional[float], bool]:
    """``(px, set by the hint)``: the narrowest distance a narrowing advice names.

    The larger of :func:`truncation_floor_px` and the one-frame step of the
    fast comet :func:`required_step_px` names. The second keeps the advice
    from walking a linking distance down until the crowding clears: on the
    real EB3 movie, where the observed steps fill whatever distance is set,
    four or five narrowings each cleared the truncation rule and ended at
    7 px, a third of a 20 µm/min step. The status never depends on that
    assumed speed; only the advice stops there, and says so.
    """
    floor = truncation_floor_px(qc)
    hint = required_step_px(qc)
    if hint is not None:
        step = _round_up(hint[1])
        if floor is None or step > floor:
            return step, True
    return floor, False


def linking_rerun_px(qc: Mapping[str, Any]) -> Optional[float]:
    """A narrower linking distance to re-run at after ``linking_too_permissive``.

    0.75x the gate, never below :func:`_narrowing_floor`, so the re-run
    neither piles the observed steps up against the gate nor refuses a fast
    comet's step. None when that floor leaves no narrower distance: then no
    narrower distance meets the floor for the current inputs.
    """
    gate = _finite(qc.get("linking_distance_px"))
    if gate is None or gate <= 0:
        return None
    low = 0.75 * gate
    floor, _hint = _narrowing_floor(qc)
    if floor is not None:
        low = max(low, floor)
    low = _round_up(low)
    return low if low < gate else None


def _linking_line(text: str, qc: Mapping[str, Any]) -> str:
    """The trust-line clause for ``linking_too_permissive``, with a distance."""
    head = text.partition("; ")[0]
    gate = _finite(qc.get("linking_distance_px"))
    if gate is None or gate <= 0:
        # No recorded distance to narrow from: the flag's own words stand.
        return text
    low = linking_rerun_px(qc)
    _floor, by_hint = _narrowing_floor(qc)
    hint = required_step_px(qc)
    scale = _um_per_px(qc)
    if low is not None:
        if qc.get("linking_gate_type") == "prediction_residual":
            # A motion allowance bounds the miss from the predicted position,
            # not the raw step, so it neither defines as a step nor "admits" one.
            return (
                f"{head}; re-run with linking distance {_distance(low, scale)} "
                "(largest allowed distance from the predicted position)"
            )
        enough = (
            f", enough for a {_fmt_value(hint[0])} µm/min comet"
            if by_hint and hint is not None
            else ""
        )
        return (
            f"{head}; re-run with linking distance {_distance(low, scale)} "
            f"(longest step a track may take between frames){enough}"
        )
    # No shorter distance is advised: the one-frame step of a fast comet (or
    # the observed steps, with the truncation margin) already reaches the
    # current distance. This bounds the linking advice for the current inputs.
    if by_hint and hint is not None:
        step = (
            f"a {_fmt_value(hint[0])} µm/min comet moves {_distance(hint[1], scale)} "
            "between frames"
        )
        if hint[1] >= gate:
            # Only when the unrounded step reaches the distance: the floor is
            # rounded up to 0.1 px, which can exceed a step just below it.
            if crowding_fired(qc):
                return f"{head}; shorten the frame interval: {step}, farther than many neighbouring spots are apart"
            return (
                f"{head}; narrowing would miss a {_fmt_value(hint[0])} µm/min comet stepping "
                f"{_distance(hint[1], scale)} per frame"
            )
        evidence = step
    else:
        p95 = _finite(qc.get("p95_step_px"))
        evidence = (
            f"the 95th-percentile step between frames is {_distance(p95, scale)}"
            if p95 is not None
            else "steps between frames reach the linking distance"
        )
    return (
        f"{head}; no narrower distance is advised given the step-size floor ({evidence})"
    )


def _linking_reason(opening: str, qc: Mapping[str, Any], blocks: bool) -> str:
    """The ``linking_too_permissive`` reason, advising narrowing only when it is possible.

    The flag's opening names its cause, then advice that narrows the linking
    distance ("compare results at a narrower distance", "re-run with a tighter
    linking distance"). When a distance is recorded and :func:`linking_rerun_px`
    finds no narrower one, a withheld quantity's reason takes the clause
    :func:`_linking_line` gives its line instead, so the two agree, and a
    caveat keeps the cause alone. An opening with no advice clause, or a
    narrower distance that exists, leaves the opening as it is.
    """
    head, separator, _advice = opening.partition("; ")
    gate = _finite(qc.get("linking_distance_px"))
    if not separator or gate is None or gate <= 0 or linking_rerun_px(qc) is not None:
        return opening
    if not blocks:
        return head + "."
    return _linking_line(_clause(opening), qc) + "."


def advised_linking_px(
    qc: Mapping[str, Any], block: Optional[Mapping[str, Any]] = None
) -> Optional[float]:
    """The linking distance the growth-rate advice names, or None.

    None when the growth rate is not withheld, when its first reason is not
    about the linking distance, or when the advice is terminal (no distance
    passes both checks, or the tracks show no directed motion).
    """
    block = block if isinstance(block, Mapping) else qc.get("trust")
    growth = block.get("growth_rate") if isinstance(block, Mapping) else None
    if not isinstance(growth, Mapping) or growth.get("status") != "withheld":
        return None
    reasons = growth.get("blocking") or []
    if not reasons:
        return None
    first = reasons[0].get("code") if isinstance(reasons[0], Mapping) else None
    if first == "linking_gate_truncates_growth":
        facts = gate_truncation(qc)
        return advised_after_truncation(facts) if facts is not None else None
    if first == "linking_too_permissive":
        return linking_rerun_px(qc)
    return None


def gate_sweep_px(qc: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    """A narrower and a wider linking distance around the current one.

    0.75x and 1.5x the gate, the range a linking-distance sweep used. The narrower one
    is never below :func:`truncation_floor_px`, so the sweep cannot itself
    pile the steps up against the gate.
    """
    gate = _finite(qc.get("linking_distance_px"))
    if gate is None or gate <= 0:
        return None
    low = 0.75 * gate
    floor, _hint = _narrowing_floor(qc)
    if floor is not None:
        low = max(low, floor)
    high = max(1.5 * gate, low * 1.5)
    return (_round_up(low), _round_up(high))


# --------------------------------------------------------------------------- #
# Values
# --------------------------------------------------------------------------- #


def _growth_value(summary: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    growth = summary.get("growth_rate_um_min") if isinstance(summary, Mapping) else None
    if not isinstance(growth, Mapping):
        return None
    median = _finite(growth.get("median"))
    if median is None:
        return None
    iqr = growth.get("iqr")
    pair = None
    if isinstance(iqr, (list, tuple)) and len(iqr) == 2:
        low, high = _finite(iqr[0]), _finite(iqr[1])
        if low is not None and high is not None:
            pair = (low, high)
    return {
        "median": median,
        "iqr": pair,
        "n_tracks": _count(growth.get("n_tracks_contributing")),
        "n_segments": _count(growth.get("n")),
        "n_tracks_analysed": _count(summary.get("n_tracks_analysed")),
    }


def segment_counts_phrase(
    n_segments: Optional[int], n_tracks: Optional[int], n_analysed: Optional[int] = None
) -> str:
    """``1224 segments in 1147 of 1373 tracks``: which tracks the rate uses.

    "Tracks" alone meant 2483 linked, 1373 analysed or 1147 with a growth
    segment depending on where it was printed; the analysed total is named
    whenever the rate uses fewer of them.
    """
    of = f" of {n_analysed}" if n_analysed is not None and n_tracks is not None and n_analysed > n_tracks else ""
    if n_segments is not None and n_tracks is not None:
        return f"{n_segments} segments in {n_tracks}{of} tracks"
    if n_tracks is not None:
        return f"in {n_tracks}{of} tracks"
    return f"{n_segments} segments" if n_segments is not None else ""


def _growth_phrase(value: Mapping[str, Any]) -> str:
    text = f"median {_fmt_number(value['median'], 1)} µm/min"
    if value.get("iqr") is not None:
        low, high = value["iqr"]
        text += f" (IQR {_fmt_number(low, 1)}–{_fmt_number(high, 1)})"
    counts = segment_counts_phrase(
        value.get("n_segments"), value.get("n_tracks"), value.get("n_tracks_analysed")
    )
    if counts:
        text += f", {counts}"
    return text


def _event_value(summary: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    if not isinstance(summary, Mapping):
        return None
    fc = summary.get("catastrophe_freq_per_min")
    out: dict[str, Any] = {}
    if isinstance(fc, Mapping):
        unexplained = _finite(fc.get("unexplained_termination_rate", fc.get("upper")))
        backgap = _finite(fc.get("backgap_linked_reappearance_rate", fc.get("lower")))
        point = _finite(fc.get("point"))
        if unexplained is not None:
            out["unexplained"] = unexplained
        if backgap is not None:
            out["backgap"] = backgap
        if point is not None:
            out["point"] = point
        interior = _finite(fc.get("excluding_border_terminations"))
        if interior is not None:
            out["interior"] = interior
        out["convention"] = fc.get("convention") or "per minute of growth"
    elif _finite(fc) is not None:
        out["point"] = _finite(fc)
        out["convention"] = "per minute of growth"
    rescue = summary.get("rescue_freq_per_min")
    if isinstance(rescue, Mapping):
        value = _finite(rescue.get("point", rescue.get("value", rescue.get("upper"))))
    else:
        value = _finite(rescue)
    if value is not None:
        out["rescue"] = value
    if not any(key in out for key in ("unexplained", "backgap", "point", "rescue")):
        return None
    dynamics = summary.get("dynamics")
    if isinstance(dynamics, Mapping):
        growth_time = _finite(
            dynamics.get("time_growth_for_fcat_min", dynamics.get("time_growth_min"))
        )
        shrink_time = _finite(dynamics.get("time_shrink_min"))
        if growth_time is not None and growth_time > 0:
            out["growth_time_min"] = growth_time
        if shrink_time is not None and shrink_time > 0:
            out["shrink_time_min"] = shrink_time
        # Comet mode: the exposure behind the reported ending rate is the risk
        # set's (growth after each track reached the track minimum), so a zero
        # count is bounded over that time, not over all growth.
        cat = dynamics.get("catastrophe")
        risk = cat.get("risk_set") if isinstance(cat, Mapping) else None
        exposure = (
            _finite(risk.get("exposure_at_risk_min")) if isinstance(risk, Mapping) else None
        )
        if exposure is not None and exposure > 0:
            out["tracked_growth_min"] = exposure
        # The rate's unit names the detection after which growth counts and
        # the endings the rate divides (mtrack.dynamics.ending_rate_unit).
        if isinstance(risk, Mapping):
            for key, name in (
                ("qualifying_detections", "qualifying_detections"),
                ("n_events_upper", "endings"),
            ):
                count = risk.get(key)
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                    out[name] = count
    return out


def ending_rate_unit(value: Mapping[str, Any], *, minute: str = "min") -> str:
    """``per min of growth after a comet's fifth detection (1,062 endings)``.

    ``value`` is :func:`_event_value`'s; without a risk set the unit is
    ``per min of tracked growth`` (:func:`mtrack.dynamics.ending_rate_unit`).
    """
    from .dynamics import ending_rate_unit as _unit  # noqa: PLC0415

    return _unit(value.get("qualifying_detections"), value.get("endings"), minute=minute)


#: With no event in T minutes, a Poisson rate above 3.0/T would have given at
#: least one event 95% of the time (-ln 0.05 = 3.0).
_ZERO_EVENT_FACTOR = -math.log(0.05)


def _zero_rate(event: str, time_min: Optional[float], per: str) -> str:
    """A zero count stated as what it is: a bound, not a measured rate."""
    if time_min is None:
        return f"no {event} observed (a bound, not a rate)"
    return (
        f"no {event} in {time_min:.1f} min of {per} (below "
        f"{_fmt_rate(_ZERO_EVENT_FACTOR / time_min)} per minute, 95% bound)"
    )


def _comet_mode(
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    params: Optional[Mapping[str, Any]] = None,
) -> Optional[bool]:
    """The marker mode, for naming the event rates.

    ``qc.comet_mode`` is False on a run whose dynamics did not run, whatever
    was imaged, so the run's declared marker (``params.measurement_contract``)
    names the rates there: an uncalibrated EB1 movie still has comet rates.
    """
    contract = params.get("measurement_contract") if isinstance(params, Mapping) else None
    declared = contract.get("marker_mode") if isinstance(contract, Mapping) else None
    if "comet_mode" in qc:
        value = qc.get("comet_mode")
        if value is False and declared == "comet":
            return True
        return value if isinstance(value, bool) else None
    dynamics = summary.get("dynamics") if isinstance(summary, Mapping) else None
    if isinstance(dynamics, Mapping) and isinstance(dynamics.get("comet_mode"), bool):
        return bool(dynamics["comet_mode"])
    return None


def _event_name(comet: Optional[bool]) -> str:
    if comet is True:
        # One name everywhere a person reads it: comets that stop
        # being tracked are not all catastrophes (_comet_catastrophe_phrase).
        return "Comet disappearance rate"
    if comet is False:
        return "Catastrophe and rescue rates"
    return "Event rates"


def _event_phrase(value: Mapping[str, Any], comet: Optional[bool]) -> str:
    convention = str(value.get("convention") or "per minute of growth")
    parts: list[str] = []
    if comet is True:
        return _comet_catastrophe_phrase(value, convention)
    if "point" in value:
        if value["point"] == 0 and convention == "per minute of growth":
            parts.append(_zero_rate("catastrophe", value.get("growth_time_min"), "growth"))
        else:
            parts.append(f"catastrophe {_fmt_rate(value['point'])} {convention}")
    elif "unexplained" in value:
        parts.append(f"growth terminations {_fmt_rate(value['unexplained'])} {convention}")
    if "rescue" in value:
        if value["rescue"] == 0:
            parts.append(_zero_rate("rescue", value.get("shrink_time_min"), "shrinkage"))
        else:
            parts.append(f"rescue {_fmt_rate(value['rescue'])} per minute of shrinkage")
    return " and ".join(parts)


def _comet_catastrophe_phrase(value: Mapping[str, Any], convention: str) -> str:
    """``7.16 comets stop being tracked per minute of growth after a comet's fifth detection (1,062 endings), ...``.

    Comets that stop being tracked, per minute of growth after the detection
    that made each track count (the track minimum): not a catastrophe
    frequency (mtrack.dynamics.ENDING_RATE_RELATION). The edge-excluded rate
    has the same exposure less the field-edge band. The back-gap count is a
    second, separately named estimate over all tracked growth, not a bracket.
    The sampling ceiling follows when the result holds it.
    """
    from .dynamics import ending_rate_exposure  # noqa: PLC0415

    del convention  # the exposure is the risk set's, whatever the label
    if value.get("unexplained") == 0:
        return (
            "no comet stopped being tracked in "
            f"{value['tracked_growth_min']:.1f} min of "
            f"{ending_rate_exposure(value.get('qualifying_detections'))} (below "
            f"{_fmt_rate(_ZERO_EVENT_FACTOR / value['tracked_growth_min'])} per "
            "minute, 95% bound)"
            if value.get("tracked_growth_min")
            else "no comet stopped being tracked (a bound, not a rate)"
        )
    parts: list[str] = []
    if "unexplained" in value:
        parts.append(
            f"{_fmt_rate(value['unexplained'])} comets stop being tracked "
            + ending_rate_unit(value, minute="minute")
        )
        if value.get("interior") is not None:
            parts.append(f"{_fmt_rate(value['interior'])} without edge endings")
    if "backgap" in value:
        parts.append(
            f"{_fmt_rate(value['backgap'])} back-gap reappearances per minute of tracked growth"
        )
    if not parts:
        return ""
    text = ", ".join(parts)
    if value.get("ceiling") is not None:
        text += f", and this movie resolves up to {_fmt_rate(value['ceiling'])} per minute"
    return text


# --------------------------------------------------------------------------- #
# Expected error, measured sensitivity and the linking search
# --------------------------------------------------------------------------- #

#: The error a printed growth-rate median carries, in percent of the value,
#: by how far the median comet moves per frame: ``(largest step px, percent)``
#: rows. Each figure is the smallest whole percent at or above the 97.5th
#: percentile of |median - truth| / truth over the runs that printed a rate in
#: that step range on the development seeds (4000-4011, 13 conditions with
#: neuron-like sparse, dense and taxol-speed fields and a HeLa-like plane),
#: where truth is the movie's own true growth-episode median: 3.6% up to 3 px
#: per frame (60 runs), 6.3% at 3-6 px (60), 11.4% at 6-9.1 px (24). The validation seeds (5000-5011),
#: never used to choose it, give the share of usable runs inside it
#: (``docs/VALIDATION.md`` §5.10; ``scripts/trust_calibration.py``). The
#: median reads low by about 1% at up to 3 px per frame and 5-6% beyond 6 px.
#: A run is ``usable`` only when every measured setting keeps the median
#: within it.
GROWTH_EXPECTED_ERROR_PERCENT = ((3.0, 4.0), (6.0, 7.0), (math.inf, 12.0))

#: What the printed ±N% is and what it assumes, in one sentence for any
#: surface that explains it. Outside those assumptions it does not hold:
#: comets on 2 µm curves read 11.5% low at "±4%", and a frame interval wrong
#: by 2x read 91% high at "±7%" (docs/SCIENCE.md, "Expected error").
EXPECTED_ERROR_MEANING = (
    "±N% is the error seen on simulated movies with comets this fast; "
    "it assumes correct calibration and near-straight paths."
)

#: The steps per frame the development runs that printed a rate covered (1.60
#: to 9.104 px), rounded outward to 0.1 px. Outside it no figure is claimed: at
#: 0.6 px per frame (2 µm/min) simulated medians ran 1-4% high on mtrack's
#: tracks, and at 20 px (10 s frames) 14% low.
GROWTH_CALIBRATED_STEP_PX = (1.5, 9.2)

#: Labelled-tip tracking has no simulation behind its figures: on a rendered
#: labelled-tip movie growth read 18% high and shrinkage 33% low, while the
#: ±4% the comet presets earned would have been printed beside the growth.
TIP_UNVALIDATED_REASON = "Tip tracking is not validated against simulation."

#: Caveats a line names first, whatever their source: the status rests on them.
LEADING_CAVEATS = ("labelled_tip_unvalidated",)

#: Inputs the simulation does not cover, so no simulated error is printed.
#: Drift that could not be measured is one: a drift can double the speed the
#: tracks show (true 6.0 µm/min read 12.0 beside a ±4% the simulation never
#: tested on a drifting stage).
UNCALIBRATED_GROWTH_CAVEATS = (
    "labelled_tip_unvalidated",
    "drift_not_estimable",
    "z_projection_2d",
    "detection_quality_unassessed",
    "human_curated",
    "assistant_edits_unreviewed",
    "roi_restricted",
)


def median_step_px(qc: Mapping[str, Any], summary: Mapping[str, Any]) -> Optional[float]:
    """How far the median growing comet moves per frame, in pixels, or None."""
    value = _growth_value(summary)
    expected = _finite(qc.get("expected_step_px_at_20um_min"))
    if value is None or expected is None or expected <= 0:
        return None
    return value["median"] * expected / _anchor_speed(qc)


def expected_error_percent(
    qc: Mapping[str, Any], summary: Mapping[str, Any]
) -> Optional[float]:
    """The simulated error for this run's step size, or None without calibration."""
    step = median_step_px(qc, summary)
    if step is None:
        return None
    low, high = GROWTH_CALIBRATED_STEP_PX
    if not low <= step <= high:
        return None
    for largest, percent in GROWTH_EXPECTED_ERROR_PERCENT:
        if step <= largest:
            return percent
    return None


#: Why no expected error is stated: the reason the printed next step gives.
UNKNOWN_ERROR_REASONS = {
    "labelled_tip_unvalidated": "tip tracking is unvalidated",
    "drift_not_estimable": "drift could not be checked",
    "z_projection_2d": "z planes were merged",
    "detection_quality_unassessed": "detection quality was not checked",
    "assistant_edits_unreviewed": "an assistant's edits await review",
    "human_curated": "tracks were edited after tracking",
    "roi_restricted": "only one region was tracked",
}
_UNKNOWN_ERROR_TAIL = "; the median's expected error is unknown."

#: A usable quantity's next step: one result records no independent cells or
#: experiments, so the comparison across them is what is left to do.
USABLE_NEXT_STEP = "compare cells and experiments with mtrack table"


def step_with_reason(step: str, caveats: Sequence[Any]) -> str:
    """The next step, saying why the expected error is unknown when it says it is.

    The stored step keeps its words; the CLI prints this one.
    """
    if not step.endswith(_UNKNOWN_ERROR_TAIL):
        return step
    codes = {str(c.get("code")) for c in caveats if isinstance(c, Mapping)}
    reason = next((words for code, words in UNKNOWN_ERROR_REASONS.items() if code in codes), None)
    return step if reason is None else f"{step[:-1]} because {reason}."


def _uncovered_input(caveats: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a caveat names an input in `UNCALIBRATED_GROWTH_CAVEATS`."""
    codes = {str(reason.get("code")) for reason in caveats if isinstance(reason, Mapping)}
    return any(code in codes for code in UNCALIBRATED_GROWTH_CAVEATS)


def stated_error_percent(
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    caveats: Sequence[Mapping[str, Any]],
) -> Optional[float]:
    """The expected error a printed growth rate may state, or None.

    None when a growth caveat names an input the simulation does not cover (a
    region of interest, a z-projection, a curated result, drift that could
    not be checked); otherwise
    :func:`expected_error_percent`. The trust line and the ``mtrack track``
    reply both read the error here, so neither prints a figure the other
    withholds.
    """
    if _uncovered_input(caveats):
        return None
    return expected_error_percent(qc, summary)

#: Caveat flags whose effect on the growth rate the tool measures, and the
#: measurement (`growth_sensitivity`) that answers each. Such a flag lowers the
#: status only when its measured shift exceeds the ``usable`` error.
MEASURED_GROWTH_CAVEATS = {
    "noise_dominated_tracking": "flagged",
    "catastrophe_sampling_collapse": "reversals",
    "detection_count_threshold_dependent": "threshold",
    "linking_too_permissive": "linking",
    "linking_gate_unverified": "linking",
}

_SENSITIVITY_WORDS = {
    "flagged": "without the zigzag tracks",
    "reversals": "without the fits with an unresolved direction change",
    "linking": "across linking distances",
    "threshold": "across detection thresholds",
}


def growth_sensitivity(
    qc: Mapping[str, Any], summary: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """How far the headline median moves under each setting the tool varied.

    Sources: ``flagged`` (QC's ``growth_without_flagged_tracks`` ratio applied
    to the headline), ``linking`` and ``threshold`` (medians of the re-runs
    :func:`mtrack.check.settle_track` records in ``qc.growth_sensitivity``).
    Returns the headline, the low and high over all of them, and the largest
    shift per source in percent of the headline. None when nothing was varied.
    """
    value = _growth_value(summary)
    if value is None or value["median"] <= 0:
        return None
    headline = value["median"]
    medians: dict[str, list[float]] = {}
    for source, key in (("flagged", "growth_without_flagged_tracks"),
                        ("reversals", "growth_without_reversal_fits")):
        measured = qc.get(key)
        if isinstance(measured, Mapping):
            ratio = _finite(measured.get("ratio"))
            if ratio is not None and ratio > 0:
                medians[source] = [headline * ratio]
    record = qc.get("growth_sensitivity")
    if isinstance(record, Mapping):
        for source in ("linking", "threshold"):
            entry = record.get(source)
            runs = entry.get("medians_um_min") if isinstance(entry, Mapping) else None
            values = [
                number
                for number in (_finite(item) for item in (runs or []))
                if number is not None and number > 0
            ]
            start = entry.get("search_start") if isinstance(entry, Mapping) else None
            carried = _finite(start.get("median_um_min")) if isinstance(start, Mapping) else None
            if carried is not None and carried > 0:
                values.append(carried)
            if values:
                medians[source] = values
    if not medians:
        return None
    every = [headline] + [number for values in medians.values() for number in values]
    shifts = {
        source: max(abs(number - headline) for number in values) / headline * 100.0
        for source, values in medians.items()
    }
    return {
        "headline": headline,
        "low": min(every),
        "high": max(every),
        "shifts_percent": shifts,
        "shift_percent": max(shifts.values()),
    }


def _error_clause(
    qc: Mapping[str, Any], summary: Mapping[str, Any], caveats: Sequence[Mapping[str, Any]]
) -> str:
    """"; expected error about ±9%; 15.3 to 15.5 µm/min across settings".

    The step the error was simulated at chose the figure; the line does not
    print it (a person cannot act on it).
    """
    error = stated_error_percent(qc, summary, caveats)
    step = median_step_px(qc, summary)
    codes = [r.get("code") for r in caveats if isinstance(r, Mapping)]
    if "drift_not_estimable" in codes:
        # The line's own caveat says why when it is the drift caveat.
        text = "; error not estimated" + ("" if codes[0] == "drift_not_estimable"
                                          else ": drift could not be checked")
    elif _uncovered_input(caveats):
        # A leading caveat already says no simulation covers the input.
        leading = any(isinstance(r, Mapping) and r.get("code") in LEADING_CAVEATS for r in caveats)
        text = "" if leading else "; no simulated error covers this input"
    elif step is None:
        text = ""
    elif error is None:
        text = f"; no simulated error covers {step:.1f} px per frame"
    else:
        text = f"; expected error about ±{error:g}%"
    span = _range_clause(growth_sensitivity(qc, summary))
    if span:
        text += ("; " if text else "; ") + span
    return text


def _range_clause(sensitivity: Optional[Mapping[str, Any]]) -> str:
    if sensitivity is None:
        return ""
    low, high = sensitivity["low"], sensitivity["high"]
    sources = [_SENSITIVITY_WORDS[s] for s in ("flagged", "reversals", "linking", "threshold")
               if s in sensitivity["shifts_percent"]]
    where = sources[0] if len(sources) == 1 else "across settings"
    return f"{low:.1f} to {high:.1f} µm/min {where}"


def _shift_reason(
    reason: Mapping[str, str], source: str, sensitivity: Mapping[str, Any],
    bound: float,
) -> dict[str, str]:
    """A measured caveat restated as its measured effect."""
    shift = sensitivity["shifts_percent"][source]
    return _reason(
        str(reason.get("code")),
        str(reason.get("source", "flag")),
        f"The rate moves {shift:.1f}% {_SENSITIVITY_WORDS[source]}, more than "
        f"the ±{bound:g}% expected error.",
    )


def _unmeasured_reason(
    reason: dict[str, str], source: Optional[str], qc: Mapping[str, Any]
) -> dict[str, str]:
    """A measured caveat whose re-runs gave no rate, restated as that fact.

    The threshold flag's own text asks for a hand count; the call has already
    re-detected at two thresholds, so the reason says what they gave.
    """
    record = qc.get("growth_sensitivity")
    entry = record.get(source) if isinstance(record, Mapping) and source else None
    if source != "threshold" or not isinstance(entry, Mapping):
        return reason
    tried = [number for number in (_finite(v) for v in entry.get("tried_snr") or []) if number is not None]
    if not tried:
        return reason
    used = _finite(entry.get("reference_snr"))
    listed = " and ".join(f"{number:.1f}" for number in tried)
    # One clause, at most 16 words: the doubt and its size.
    which = f"Detection threshold {used:.1f}" if used is not None else "Detection threshold"
    return _reason(
        str(reason.get("code")),
        str(reason.get("source", "flag")),
        f"{which} untested: thresholds {listed} gave no rate, so its effect is unknown.",
    )


def _linking_unmeasured(qc: Mapping[str, Any]) -> Optional[dict[str, str]]:
    """A caveat when the call tried other linking distances and none gave a rate.

    An unmeasured dependence is not a small one, so a run whose re-links all
    failed their own checks cannot be ``usable``.
    """
    record = qc.get("growth_sensitivity")
    entry = record.get("linking") if isinstance(record, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("medians_um_min"):
        return None
    # One clause, at most 14 words: the doubt (this distance was never
    # compared with another) and what to do about it. A call that already
    # re-linked at other distances (the sensitivity factors, or a search that
    # tried more than one distance) gets no advice to re-run: the clause says
    # what those runs gave.
    search = qc.get("linking_search")
    searched = search.get("tried_px") if isinstance(search, Mapping) else None
    searched = [px for px in searched if _finite(px) is not None] if isinstance(searched, list) else []
    tried = bool(entry.get("factors")) or len(searched) > 1
    if tried:
        # The person cannot act on which distances were tried, only on the doubt.
        text = "The rate was not confirmed at other linking distances."
        return _reason("growth_rate_linking_unmeasured", "measurement", text)
    tail = "re-run at another distance to compare."
    gate = _finite(qc.get("linking_distance_px"))
    scale = _um_per_px(qc)
    if gate is not None and gate > 0:
        distance = f"{gate * scale:.2f} µm" if scale is not None else f"{gate:.1f} px"
        text = f"Linking distance {distance} unchecked: {tail}"
    else:
        text = f"Linking distance unchecked: {tail}"
    return _reason("growth_rate_linking_unmeasured", "measurement", text)


def _search_clause(qc: Mapping[str, Any]) -> str:
    """"linking distance 9.1 px, set because 12.1 px joined neighbouring spots"."""
    search = qc.get("linking_search")
    if not isinstance(search, Mapping):
        return ""
    tried = [
        number for number in (_finite(item) for item in search.get("tried_px") or [])
        if number is not None
    ]
    chosen = _finite(search.get("chosen_px"))
    if len(tried) < 2 or chosen is None:
        return ""
    before = [f"{number:.1f}" for number in tried if number != chosen]
    if not before:
        return ""
    why = {
        "linking_too_permissive": "joined neighbouring spots",
        "linking_gate_truncates_growth": "cut off comet steps",
    }.get(str(search.get("first_reason")), "failed the linking checks")
    joined = " and ".join(before) if len(before) <= 2 else ", ".join(before[:-1]) + " and " + before[-1]
    scale = _um_per_px(qc)
    return (
        f"linking distance {_distance(chosen, scale)}, set because "
        f"{joined} px {why}"
    )


# --------------------------------------------------------------------------- #
# Not measured
# --------------------------------------------------------------------------- #


def _recorded(qc: Mapping[str, Any], summary: Mapping[str, Any], key: str) -> Any:
    """A count from the QC block, or from the summary when QC does not hold it."""
    if key in qc:
        return qc.get(key)
    return summary.get(key) if isinstance(summary, Mapping) else None


def _nothing_analysed(
    qc: Mapping[str, Any], summary: Mapping[str, Any], n_frames: Optional[int]
) -> Optional[str]:
    """Why no analysed track exists, or None when one does or none is recorded."""
    recorded = _recorded(qc, summary, "n_tracks_analysed")
    if recorded is None:
        # Nothing records the count, so nothing licenses "not measured".
        return None
    n_analysed = _count(recorded) or 0
    if n_analysed > 0:
        return None
    n_tracks = _count(_recorded(qc, summary, "n_tracks")) or 0
    n_detections = _count(_recorded(qc, summary, "n_detections"))
    region = qc.get("analysis_region") if isinstance(qc.get("analysis_region"), Mapping) else None
    before_roi = _count((region or {}).get("n_detections_before_roi"))
    external = isinstance(qc.get("detection_checks"), Mapping)
    min_len = _count(qc.get("min_track_length_frames"))
    if n_detections == 0 and before_roi:
        return (
            f"none of the {before_roi} detections lay inside the region of "
            "interest, so no track could be built"
        )
    if n_detections == 0 and external:
        return (
            "the supplied detection table has no rows for these frames, so no "
            "track could be built"
        )
    if n_detections == 0:
        return "nothing was detected, so no track could be built"
    if (
        n_detections is not None
        and n_frames is not None
        and n_frames > 0
        and n_detections < n_frames
    ):
        # Fewer than one detection per frame: the detection stage emptied the
        # run, whatever the linker then made of the few spots it had.
        return (
            f"almost nothing was detected ({n_detections} detection"
            f"{'' if n_detections == 1 else 's'} in {n_frames} frames), so no "
            "track long enough to fit could be built"
        )
    if n_tracks > 0:
        minimum = f"{min_len}-frame" if min_len is not None else "minimum"
        return (
            f"the {n_tracks} linked track{'' if n_tracks == 1 else 's'} "
            f"{'was' if n_tracks == 1 else 'were all'} shorter than the "
            f"{minimum} minimum, so no track was long enough to fit"
        )
    if n_detections is not None:
        return (
            f"linking made no track from the {n_detections} detections, so there "
            "was nothing to fit"
        )
    return "no analysed track survived, so there was nothing to fit"


def _absent_growth_reason(
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    params: Optional[Mapping[str, Any]] = None,
) -> str:
    dynamics = summary.get("dynamics") if isinstance(summary, Mapping) else None
    reason = dynamics.get("reason") if isinstance(dynamics, Mapping) else None
    if not isinstance(reason, str) or not reason.strip():
        reason = qc.get("dynamics_skipped_reason")
    if isinstance(reason, str) and reason.strip():
        return _lower_first(_clause(flag_opening(reason)))
    params = params if isinstance(params, Mapping) else {}
    contract = params.get("measurement_contract")
    status = contract.get("dynamics_status") if isinstance(contract, Mapping) else None
    if status == "disabled":
        return "dynamics was turned off for this run"
    if status == "completed_no_segments":
        return "the phase fit kept no segment from any track"
    if status == "measured":
        return "the phase fit kept segments but classified none of them as growth"
    for detail in params.get("stages_skipped_detail") or []:
        if isinstance(detail, Mapping) and detail.get("stage") == "dynamics":
            return "the dynamics stage did not complete"
    if isinstance(dynamics, Mapping):
        n_segments = _count(dynamics.get("n_segments"))
        if n_segments == 0:
            return "the phase fit kept no segment from any track"
        return "the phase fit classified no segment as growth"
    return "this result records no dynamics run"


def _absent_event_reason(
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    comet: Optional[bool],
    params: Optional[Mapping[str, Any]] = None,
) -> str:
    dynamics = summary.get("dynamics") if isinstance(summary, Mapping) else None
    if not isinstance(dynamics, Mapping) or _count(dynamics.get("n_segments")) == 0:
        return _absent_growth_reason(qc, summary, params)
    if comet is True:
        return "the result holds no comet-disappearance estimate"
    return "the result holds no catastrophe or rescue estimate"


# --------------------------------------------------------------------------- #
# The block
# --------------------------------------------------------------------------- #


def _sorted(reasons: list[dict[str, str]]) -> list[dict[str, str]]:
    def key(reason: Mapping[str, str]) -> tuple[int, int]:
        return (
            _SOURCE_RANK.get(reason.get("source", ""), 9),
            _FLAG_PRIORITY.get(reason.get("code", ""), len(_FLAG_PRIORITY)),
        )

    return sorted(reasons, key=key)


def _more_tail(more: int, noun: str) -> str:
    """The count of caveats a line does not name, as "(+2 more caveats)"."""
    if more <= 0:
        return ""
    return f" (+{more} more {noun}{'' if more == 1 else 's'})"


#: Most words a withheld line may spend to name its second reason too.
WITHHELD_TWO_REASONS_WORDS = 25


def _also(core: str, reasons: Sequence[Mapping[str, str]]) -> str:
    """``core`` and the second reason's first clause, when both fit in 25 words.

    A withheld line never counts the reasons it leaves out: "(+1 more reason)"
    hid the decisive reason on a z-stack, and a count gives nothing to act on.
    """
    if len(reasons) < 2:
        return core
    second = _lower_first(_clause(str(reasons[1].get("reason", ""))).partition("; ")[0])
    if not second or second in core:
        return core
    both = f"{core}; also, {second}"
    return both if _words(both) <= WITHHELD_TWO_REASONS_WORDS else core


def _decisive_first(blocking: list[dict[str, str]], qc: Mapping[str, Any]) -> list[dict[str, str]]:
    """Crowded spots lead the linking reasons: no linking distance or frame interval separates them.

    On a crowded field the gate reason ("steps reach the linking distance, and
    a longer one would join neighbours") follows from the crowding, so the
    crowding reason is the one a person must read. Calibration reasons stay first.
    """
    if not crowding_fired(qc):
        return blocking
    codes = [reason.get("code") for reason in blocking]
    if "linking_too_permissive" not in codes or "linking_gate_truncates_growth" not in codes:
        return blocking
    crowded = codes.index("linking_too_permissive")
    gate = codes.index("linking_gate_truncates_growth")
    if crowded < gate:
        return blocking
    out = list(blocking)
    out.insert(gate, out.pop(crowded))
    return out


def _search_exhausted(qc: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    """``(low, high)`` px when the call's search tried several distances and none passed."""
    search = qc.get("linking_search")
    if not isinstance(search, Mapping) or search.get("outcome") == "passed":
        return None
    tried = [
        number for number in (_finite(item) for item in search.get("tried_px") or [])
        if number is not None
    ]
    if len(tried) < 2:
        return None
    return min(tried), max(tried)


#: Blocking reasons read from how tracks link: with spots another tool made,
#: their evidence is the spot list's as much as the movie's.
LINKING_EVIDENCE_CODES = ("linking_too_permissive", "linking_gate_truncates_growth")


def supplied_detector(qc: Mapping[str, Any]) -> Optional[str]:
    """The name of the tool that made the spots, when they came from outside mtrack.

    ``qc.detection_checks`` exists only for a run given ``--detections``
    (:func:`mtrack.qc._detection_checks_block`). None for mtrack's own spots.
    """
    checks = qc.get("detection_checks") if isinstance(qc, Mapping) else None
    if not isinstance(checks, Mapping) or checks.get("source") != "external":
        return None
    name = checks.get("detector")
    return name if isinstance(name, str) and name.strip() else "another detector"


def _supplied_spots_line(
    name: str,
    blocking: Sequence[Mapping[str, str]],
    qc: Mapping[str, Any],
    growth: bool,
    params: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """The withheld line when the linking checks fail on spots another tool made.

    The checks read tracks built from the supplied spots, so false or missing
    spots fail them as readily as fast or crowded comets: the line names the
    spots and gives no frame interval or distance to chase. None for mtrack's
    own spots or another reason.
    """
    detector = supplied_detector(qc)
    if detector is None or not blocking or blocking[0].get("code") not in LINKING_EVIDENCE_CODES:
        return None
    cause = _lower_first(_clause(str(blocking[0].get("reason", ""))).partition("; ")[0])
    cause = cause.partition(": ")[0]
    current = _finite(qc.get("linking_distance_px"))
    where = f" at {current:.1f} px" if current is not None else ""
    span = _search_exhausted(qc) if growth else None
    tried = (
        f", and no linking distance from {span[0]:.1f} to {span[1]:.1f} px gave a rate"
        if span is not None else ""
    )
    # Spots that crowd linking come from a detector marking one comet twice or from false
    # spots; missing spots do not crowd. Merging nearby spots fixes doubles only: with
    # 10% false spots a merged run was withheld again, so the line says both causes.
    detect = (params or {}).get("detect") if isinstance((params or {}).get("detect"), Mapping) else {}
    # A merged run records params.detect.merge_spots (cli._bind_external_detections).
    if blocking[0].get("code") == "linking_too_permissive" and not detect.get("merge_spots"):
        return _also(
            f"{name} withheld: {cause}{where}{tried}; supplied spots from {detector} crowd: doubled or false "
            "spots can cause this; merging nearby spots fixes doubles only", blocking,
        ) + "."
    kinds = "doubled or false" if blocking[0].get("code") == "linking_too_permissive" else "false or missing"
    return _also(
        f"{name} withheld: {cause}{where}{tried}; spots from {detector}: "
        f"{kinds} spots can cause this", blocking,
    ) + "."



#: The next step for a linking check that failed on supplied spots.
SUPPLIED_SPOTS_NEXT_STEP = (
    "compare the supplied spots with mtrack's own on this movie; if mtrack's spots "
    "give a rate, the supplied spots are the cause."
)


def _with_tried(line: str, qc: Mapping[str, Any], reasons: Sequence[Mapping[str, str]]) -> str:
    """A withheld line whose search found no distance: the cause, the range tried, the fix.

    The search already followed the narrowing or widening advice, so the line
    names no further distance to try.
    """
    span = _search_exhausted(qc)
    if span is None or not reasons or reasons[0].get("code") not in (
        "linking_too_permissive", "linking_gate_truncates_growth"
    ):
        return line
    cause = _lower_first(_clause(str(reasons[0].get("reason", ""))).partition("; ")[0])
    cause = cause.partition(": ")[0]
    current = _finite(qc.get("linking_distance_px"))
    where = f" at {current:.1f} px" if current is not None else ""
    return _also(
        f"Growth rate withheld: {cause}{where}, and no linking distance from "
        f"{span[0]:.1f} to {span[1]:.1f} px gave a rate; shorten the frame interval", reasons,
    ) + "."



def _blocking_line(
    name: str, reasons: list[dict[str, str]], qc: Mapping[str, Any]
) -> str:
    first = reasons[0]
    text = _clause(first["reason"])
    if first["code"] == "linking_too_permissive":
        text = _linking_line(text, qc)
    return _also(f"{name} withheld: {_lower_first(text)}", reasons) + "."


def _quantity(
    quantity: str,
    *,
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    blocking: list[dict[str, str]],
    caveats: list[dict[str, str]],
    nothing: Optional[str],
    comet: Optional[bool],
    params: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    if quantity == "growth_rate":
        name = "Growth rate"
        value = _growth_value(summary)
    else:
        name = _event_name(comet)
        value = _event_value(summary)
        if value is not None and comet is True and not (
            "unexplained" in value or "backgap" in value
        ):
            value = None
        ceiling = _finite(qc.get("catastrophe_sampling_ceiling_per_min"))
        if value is not None and comet is True and ceiling is not None:
            value["ceiling"] = ceiling

    if nothing is not None:
        return {
            "status": "not_measured",
            "blocking": [],
            "caveats": [],
            "line": f"{name} not measured: {nothing}.",
        }
    blocking = _decisive_first(_sorted(blocking), qc)
    caveats = _sorted(caveats)
    caveats = [r for r in caveats if r.get("code") in LEADING_CAVEATS] + [
        r for r in caveats if r.get("code") not in LEADING_CAVEATS
    ]
    calibration_fault = any(reason.get("source") == "calibration" for reason in blocking)
    if value is None and not calibration_fault:
        # Nothing is stored, so nothing is withheld. A blocking reason that
        # would have withheld a value explains the gap instead, in the line.
        reason = (
            _absent_growth_reason(qc, summary, params)
            if quantity == "growth_rate"
            else _absent_event_reason(qc, summary, comet, params)
        )
        also = ""
        if blocking:
            first = _lower_first(_clause(blocking[0]["reason"]))
            also = f"; also, {first}"
        return {
            "status": "not_measured",
            "blocking": [],
            "caveats": [],
            "line": f"{name} not measured: {reason}{also}.",
        }
    if blocking:
        line = _blocking_line(name, blocking, qc)
        if quantity == "growth_rate":
            line = _with_tried(line, qc, blocking)
        plain = _plain_linking_line(name, blocking, qc, params, quantity == "growth_rate")
        if plain is not None:
            line = plain
        supplied = _supplied_spots_line(name, blocking, qc, quantity == "growth_rate", params)
        if supplied is not None:
            line = supplied
        return {
            "status": "withheld",
            "blocking": blocking,
            "caveats": caveats,
            "line": line,
        }
    phrase = _growth_phrase(value) if quantity == "growth_rate" else _event_phrase(value, comet)
    if quantity == "growth_rate":
        phrase += _error_clause(qc, summary, caveats)
        search = _search_clause(qc)
        if search:
            phrase += f"; {search}"
    if caveats:
        first = _lower_first(_clause(caveats[0]["reason"]))
        tail = _more_tail(len(caveats) - 1, "caveat")
        return {
            "status": "usable_with_caveats",
            "blocking": [],
            "caveats": caveats,
            "line": _within_budget(
                lambda p: f"{name} usable with caveats: {p}; {first}{tail}.", phrase
            ),
        }
    return {
        "status": "usable",
        "blocking": [],
        "caveats": [],
        "line": _within_budget(lambda p: f"{name} usable: {p}.", phrase),
    }


#: Most words a status line may carry.
LINE_MAX_WORDS = 40


def mark_noise_clause(params: Optional[Mapping[str, Any]]) -> str:
    """"up to N% of bright-region marks are noise", or "" when not measured.

    One noise floor serves the whole frame (``mtrack.detect.detect_spots``) and
    camera noise grows with brightness, so the bright cytoplasm keeps
    noise-only marks a person sees on the overlay. Tracks of five or more
    frames carry the rate; the clause is about the marks, so the growth line
    leaves it out (the rate moves 2.5% without them) and the comet
    density row uses it.
    """
    detect = params.get("detect") if isinstance(params, Mapping) else None
    record = detect.get("noise_by_brightness") if isinstance(detect, Mapping) else None
    strata = record.get("strata") if isinstance(record, Mapping) else None
    bright = strata.get("bright") if isinstance(strata, Mapping) else None
    if not isinstance(bright, Mapping):
        return ""
    share = _finite(bright.get("noise_share_at_most"))
    marks = _count(bright.get("n_marks"))
    if share is None or marks is None or marks < MARK_NOISE_MIN_MARKS or share < MARK_NOISE_MIN_SHARE:
        return ""
    return f"up to {round(100 * share):d}% of bright-region marks are noise"


def _words(text: str) -> int:
    return len(text.split())


def _within_budget(build: Any, phrase: str) -> str:
    """``build(phrase)``, shortened to ``LINE_MAX_WORDS`` by dropping detail.

    In order: the step the expected error was simulated at, then the clause
    naming how the linking distance was set, then the range over settings.
    The value, its error and the caveat are never dropped.
    """
    line = build(phrase)
    if _words(line) <= LINE_MAX_WORDS:
        return line
    parts = phrase.split("; ")
    parts = [re.sub(r" \(simulated at [^)]*\)", "", part) for part in parts]
    line = build("; ".join(parts))
    # "no simulated error covers 0.7 px per frame" only restates the caveat
    # that says why the error is unknown, so it goes first.
    for droppable in (r"^no simulated error covers ", r"^linking distance ", r"^-?[0-9.]+ to -?[0-9.]+ µm/min "):
        if _words(line) <= LINE_MAX_WORDS:
            break
        parts = [parts[0]] + [part for part in parts[1:] if not re.match(droppable, part)]
        line = build("; ".join(parts))
    return line


def _single_plane(params: Optional[Mapping[str, Any]]) -> bool:
    """Whether the movie is one focal plane taken from a z-stack."""
    load = params.get("load") if isinstance(params, Mapping) else None
    index = load.get("source_z_index") if isinstance(load, Mapping) else None
    return isinstance(index, int) and not isinstance(index, bool)


def plane_of_stack(params: Optional[Mapping[str, Any]]) -> bool:
    """Whether the result records one plane of a stack of several.

    ``params.load.source_z_index`` names the plane and
    ``params.load.source_n_z_planes`` (over 1) the stack's depth.
    """
    if not _single_plane(params):
        return False
    planes = _count(params["load"].get("source_n_z_planes"))
    return planes is not None and planes > 1


#: Why one plane of a z-stack gives no comet disappearance rate. Comets
#: at 15 µm/min, 9 planes 0.3 µm apart, tracked on one plane: the rate read
#: 4.4, 12.2 and 22.6 per min at tilts of 0, 30 and 60 degrees for the same
#: comets (the merged image: 5.1, 7.3 and 10.0). Nothing in one plane says how
#: many endings are exits.
Z_PLANE_ENDINGS_REASON = (
    "Comets that leave this z plane end their tracks; a 30° tilt nearly tripled the rate."
)

#: Why one plane gives no tracked lifetime or length: in the same simulation
#: the mean track on one plane fell from 15.0 s flat to 8.6 s at a 30° tilt.
Z_PLANE_TRACKS_REASON = "comets that leave this z plane end their tracks, so tracks run short"

#: What two dimensions do to a growth rate, for one plane and the merged
#: image alike: the tracked median equals the in-plane part of the motion
#: (15.0, 13.0 and 7.5 µm/min at tilts of 0, 30 and 60 degrees).
Z_GROWTH_CAVEAT = "Speeds are in-plane only; a comet tilted 60° from the plane reads half speed."

#: What the merged image does to the event rates.
Z_PROJECTION_EVENT_CAVEAT = "Comets also leave the imaged depth, so some endings are exits."


def _depth_texts(code: str) -> dict[str, str]:
    """The caveat text per quantity for a z flag; empty for any other code."""
    if code == "z_projection_2d":
        return {"growth_rate": Z_GROWTH_CAVEAT, "event_rates": Z_PROJECTION_EVENT_CAVEAT}
    if code == "z_plane_2d":
        return {"growth_rate": Z_GROWTH_CAVEAT}
    return {}


def _plain_linking_line(
    name: str,
    blocking: Sequence[Mapping[str, str]],
    qc: Mapping[str, Any],
    params: Optional[Mapping[str, Any]],
    growth: bool = True,
) -> Optional[str]:
    """The withheld line when crowding leaves no linking distance to try.

    One sentence of at most 20 words in a cell biologist's terms: what is
    wrong (comets crowd, or move farther than the linker can follow without
    joining neighbours; a single plane also loses comets that leave it) and
    what to do (image faster). None when the line still names a distance to
    re-run with, or the cause is not crowding.
    """
    first = blocking[0]
    code = first.get("code")
    plane = _single_plane(params)
    if code == "linking_too_permissive":
        if not crowding_fired(qc):
            return None
        # The growth rate's own search may have exhausted the advice; the
        # event rates' next step still names the re-run distance, so their
        # line keeps naming it too.
        exhausted = growth and _search_exhausted(qc) is not None
        if linking_rerun_px(qc) is not None and not exhausted:
            return None
        sentence = (
            "comets are too close to follow and may leave this plane between frames"
            if plane else "comets are too close together to follow from frame to frame"
        )
    elif code == "linking_gate_truncates_growth":
        facts = gate_truncation(qc)
        if not isinstance(facts, Mapping) or not facts.get("crowded") or facts.get("at_speed_limit"):
            return None
        sentence = (
            "comets move too far between frames to follow, and may leave this plane"
            if plane else "comets move too far between frames to follow without joining neighbours"
        )
    else:
        return None
    return _also(f"{name} withheld: {sentence}; image faster (shorter frame interval)", blocking) + "."


def _next_step(
    quantity: str,
    entry: Mapping[str, Any],
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    calib: Any,
) -> str:
    """One instruction shared by the stored result and its reporting surfaces."""
    status = entry.get("status")
    blocking = [r for r in entry.get("blocking") or [] if isinstance(r, Mapping)]
    look = "check the tracks by eye with --html PAGE.html"

    def remedy(reason: str) -> str:
        text = reason.strip().rstrip(".")
        head, separator, tail = text.partition("; ")
        clause = tail if separator else head
        return clause[:1].lower() + clause[1:]

    if status == "withheld" and blocking:
        codes = [str(r.get("code")) for r in blocking]
        first = codes[0]
        if first in ("pixel_size_unknown", "frame_interval_unknown"):
            parts = []
            if "pixel_size_unknown" in codes:
                parts.append("--pixel-size-um")
            if "frame_interval_unknown" in codes:
                parts.append("--frame-interval-s")
            # No example value: the file and the user gave none.
            return "re-run with " + " and ".join(parts) + " from your acquisition."
        if first == "pixel_size_out_of_range":
            value = calibration_suggestion(first, getattr(calib, "pixel_size_um", None))
            return (
                f"re-run with --pixel-size-um {value:g} if that is the "
                "pixel size in micrometres; the value is micrometres per pixel."
                if value is not None
                else "re-run with --pixel-size-um in micrometres per pixel."
            )
        if first == "frame_interval_out_of_range":
            value = calibration_suggestion(first, getattr(calib, "frame_interval_s", None))
            return (
                f"re-run with --frame-interval-s {value:g} if that is "
                "the interval in seconds; the value is seconds per frame."
                if value is not None
                else "re-run with --frame-interval-s in seconds per frame."
            )
        if first in LINKING_EVIDENCE_CODES and supplied_detector(qc) is not None:
            # The evidence is the supplied spots' as much as the movie's: no
            # frame interval or distance to chase until the spots are checked.
            return SUPPLIED_SPOTS_NEXT_STEP
        if first in ("linking_gate_truncates_growth", "linking_too_permissive"):
            span = _search_exhausted(qc) if quantity == "growth_rate" else None
            if span is not None:
                return (
                    f"image faster (shorter frame interval): no linking distance from "
                    f"{span[0]:.1f} to {span[1]:.1f} px gave a rate."
                )
            if first == "linking_gate_truncates_growth":
                facts = gate_truncation(qc)
                distance = advised_after_truncation(facts) if facts is not None else None
            else:
                distance = linking_rerun_px(qc)
            if distance is not None:
                return f"mtrack check on the movie with --max-distance-px {distance:.1f}"
            gate = _finite(qc.get("linking_distance_px"))
            if first == "linking_too_permissive" and (
                crowding_fired(qc) or (gate is not None and gate > 0)
            ):
                if crowding_fired(qc):
                    return (
                        "image faster (shorter frame interval): the current detections "
                        "leave no narrower linking distance to recommend."
                    )
                return (
                    "review the spots and tracks in the overlay; compare detection thresholds "
                    "with the frame interval and region fixed. A shorter frame interval may "
                    "help if real motion is too large between frames."
                )
            suffix = " (--max-distance-px or --max-speed-um-min)" if first == "linking_too_permissive" else ""
            return remedy(str(blocking[0].get("reason", ""))) + suffix + "."
        if first == "implausible_speed":
            return (
                "check --pixel-size-um and --frame-interval-s against the "
                "acquisition, and pass --assay if the sample is not what the "
                "default band covers (for example --assay in_vitro_tubulin)."
            )
        if first == "drift_uncorrected":
            return "re-run with --correct-drift."
        if first == "motion_explained_by_drift":
            return DRIFT_OR_PARALLEL_NEXT_STEP
        if first == "orientation_unresolved":
            return (
                "re-run with --growth-direction-yx DY,DX from a reviewed "
                "minus-to-plus direction, or with --orientation-source first_phase."
            )
        if first == "z_plane_endings":
            return "track the merged stack (leave out z) for a disappearance rate with a caveat."
        if first == "catastrophe_sampling_collapse" and quantity == "event_rates":
            return "inspect the trajectory, and acquire faster for event rates."
        return remedy(str(blocking[0].get("reason", ""))) + "."
    if status == "not_measured":
        line = str(entry.get("line", ""))
        if "detect" in line:
            return (
                "run mtrack suggest on the movie to measure a detection threshold; "
                "see what was detected in the Detections layer of --html PAGE.html"
            )
        if "track" in line:
            return (
                "compare the tracks with the comets on the review page "
                "(--html PAGE.html); the flags above name what to change"
            )
        return "review the flags and measurement limits."
    if status in ("usable", "usable_with_caveats"):
        # The line already holds the value, its error, what the varied
        # settings did to it and its counts, so nothing is left to check by
        # eye: the step is the comparison a result cannot make alone, never
        # how to word the number. When the line states no error
        # (stated_error_percent gives None), the step says so.
        if quantity == "growth_rate":
            caveats = [r for r in entry.get("caveats") or [] if isinstance(r, Mapping)]
            if stated_error_percent(qc, summary, caveats) is None:
                return USABLE_NEXT_STEP + _UNKNOWN_ERROR_TAIL
        return USABLE_NEXT_STEP + "."
    return look + "."


def assess_trust(
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    flags: Sequence[Any],
    *,
    calib: Any = None,
    n_frames: Optional[int] = None,
    params: Optional[Mapping[str, Any]] = None,
    previous: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Build ``qc.trust`` from the QC block, the summary and every flag.

    ``calib`` (a :class:`~mtrack.types.Calibration`) enables the range check on
    supplied calibration values; without it, range findings already recorded in
    ``previous`` (an earlier ``qc.trust``) are kept. ``n_frames`` lets an empty
    run say "almost nothing was detected (2 detections in 60 frames)", and
    ``params`` (``result.params``) lets a rate that was not measured say which
    stage stopped. Deterministic: the same inputs give the same block.
    """
    qc = qc if isinstance(qc, Mapping) else {}
    summary = summary if isinstance(summary, Mapping) else {}
    comet = _comet_mode(qc, summary, params)

    reasons: dict[str, dict[str, list[dict[str, str]]]] = {
        quantity: {"blocking": [], "caveats": []} for quantity in QUANTITIES
    }

    calibration = _calibration_from_qc(qc, calib, previous)
    for quantity in QUANTITIES:
        reasons[quantity]["blocking"].extend(dict(reason) for reason in calibration)
    calibration_unknown = any(
        reason["code"] in ("pixel_size_unknown", "frame_interval_unknown")
        for reason in calibration
    )

    if qc.get("partial") is True:
        for quantity in QUANTITIES:
            reasons[quantity]["blocking"].append(
                _reason(
                    "qc_not_run",
                    "measurement",
                    "QC did not run, so no check could pass; re-run with QC on.",
                )
            )

    drift_motion = drift_explains_motion(qc)
    if drift_motion is not None:
        for quantity in QUANTITIES:
            reasons[quantity]["blocking"].append(dict(drift_motion))

    facts = gate_truncation(qc)
    if facts is not None:
        # Micrometres only when no calibration reason doubts the pixel size.
        scale = None if calibration else _um_per_px(qc)
        for quantity in QUANTITIES:
            reasons[quantity]["blocking"].append(_gate_reason(facts, scale))
    unverified = _gate_unverified(qc)
    if unverified is not None:
        for quantity in QUANTITIES:
            reasons[quantity]["caveats"].append(dict(unverified))

    if qc.get("catastrophe_sampling_collapse_suspected") is True and comet is not True:
        # Labelled-tip catastrophes are counted from direction changes, so
        # changes lost before counting make the estimate low by an unknown
        # amount. Comet estimates count track endings and back-gaps instead;
        # for them the flag's caveat stands alone.
        reasons["event_rates"]["blocking"].append(
            _reason(
                "catastrophe_sampling_collapse",
                "measurement",
                "Direction changes were lost before counting; a zero or missing "
                "catastrophe rate does not mean catastrophes are rare.",
            )
        )
    if qc.get("catastrophe_sampling_collapse_suspected") is True:
        dynamics = summary.get("dynamics")
        resolution = (
            dynamics.get("phase_sampling_resolution")
            if isinstance(dynamics, Mapping)
            else None
        )
        affected = (resolution.get("n_growth_segments_with_unresolved_reversals")
                    if isinstance(resolution, Mapping) else None)
        total = (resolution.get("n_growth_segments")
                 if isinstance(resolution, Mapping) else None)
        counts_known = (
            type(affected) is int and type(total) is int
            and 0 <= affected <= total
            and resolution.get("growth_rate_contains_unresolved_reversals") is (affected > 0)
        )
        # The median tolerates a small contaminated share. For small
        # populations, any affected fit is enough to withhold the estimate.
        if not counts_known or (affected > 0 and (total < 20 or 20 * affected >= total)):
            reasons["growth_rate"]["blocking"].append(
                _reason(
                    "catastrophe_sampling_collapse",
                    "measurement",
                    "Unresolved direction changes inside fitted growth "
                    "segments mix growth and backward motion; inspect the "
                    "trajectory and re-run phase segmentation."
                    if counts_known
                    else "Unresolved direction changes were recorded, but their "
                    "effect on fitted growth could not be reconstructed; re-run "
                    "phase segmentation.",
                )
            )
        elif affected > 0:
            # A small share can still move the median far when the rates are
            # bimodal, so the effect is measured (QC's
            # growth_without_reversal_fits) and judged with the other
            # sensitivities below; unmeasured, it stays a caveat.
            reasons["growth_rate"]["caveats"].append(
                _reason(
                    "catastrophe_sampling_collapse",
                    "measurement",
                    f"{affected:,} of {total:,} growth fits contain a direction "
                    "change the segmentation did not resolve.",
                )
            )

    routine: list[str] = []
    seen: set[str] = set()
    linking_blocked = False
    for flag in flags or []:
        level, code, message = _flag_parts(flag)
        if not code or code in seen:
            continue
        seen.add(code)
        effects = FLAG_EFFECTS.get(code)
        if effects is None:
            # An extension code this table does not know: a warning is a
            # caveat on both quantities, information is a routine note.
            effect = CAVEAT if level in ("warn", "error") else None
            effects = {quantity: effect for quantity in QUANTITIES}
        if all(effects.get(quantity) is None for quantity in QUANTITIES):
            routine.append(code)
            continue
        if code in ("no_calibration", "dynamics_skipped_no_calibration") and calibration_unknown:
            # The per-axis calibration reason already says this, more exactly.
            continue
        reason = _reason(code, "flag", flag_opening(message) or code)
        if code == "linking_too_permissive" and not _linking_blocks(qc):
            # Only the gate-width triggers fired: a wide gate is a risk, and the
            # crowding and merge measures, which would show mislinking, are
            # clear.
            effects = {quantity: CAVEAT for quantity in QUANTITIES}
            reason = _reason(code, "flag", _linking_reason(reason["reason"], qc, False))
        elif code == "linking_too_permissive":
            linking_blocked = True
            if crowding_fired(qc):
                # QC opens this flag with the crowding sentence whenever
                # crowding fires; a result stored by an older build carries an
                # older opening ("Withhold speeds/rates; sweep wider gates"),
                # which a reassessment would otherwise repeat.
                reason = _reason(code, "flag", CROWDING_OPENING)
            else:
                reason = _reason(code, "flag", _linking_reason(reason["reason"], qc, True))
        elif code == "drift_uncorrected" and drift_explains_motion(qc) is not None:
            # Every track moves with the measured shift: the reason that says
            # so (motion_explained_by_drift) names both causes and advises no
            # correction on that evidence alone.
            effects = {quantity: None for quantity in QUANTITIES}
        elif code == "drift_uncorrected" and not drift_corroborated(qc):
            effects = {quantity: CAVEAT for quantity in QUANTITIES}
            reason = _drift_caveat(qc)
        elif code == "drift_not_estimable":
            # Drift that cannot be measured can still be there: 36 parallel
            # comets on a featureless field drifting 1.5 px/frame read 75%
            # high as "usable". Always a caveat: the tracks' own motion cannot
            # rule a drift out, since comets of equal speed in balanced
            # directions hide a drift across them (21.6 µm/min read 12).
            reason = _reason(code, "flag", DRIFT_UNCHECKED_REASON)
        elif code == "implausible_speed" and not implausible_speed_blocks(qc, summary):
            # Inside the physical band, outside the named assay's: a prior
            # about the sample disagrees, which no measurement here confirms.
            effects = {quantity: CAVEAT for quantity in QUANTITIES}
        elif code == "few_tracks" and not too_few_growth_segments(summary):
            # Enough growth segments for a median: a small population widens
            # the interval, and the flag names the count.
            effects = {quantity: CAVEAT for quantity in QUANTITIES}
        texts = _depth_texts(code)
        for quantity in QUANTITIES:
            effect = effects.get(quantity)
            item = _reason(code, "flag", texts[quantity]) if quantity in texts else dict(reason)
            if effect == BLOCKS:
                reasons[quantity]["blocking"].append(item)
            elif effect == CAVEAT:
                reasons[quantity]["caveats"].append(item)

    if comet is not False and plane_of_stack(params):
        reasons["event_rates"]["blocking"].append(
            _reason("z_plane_endings", "measurement", Z_PLANE_ENDINGS_REASON)
        )
    roi_few = _roi_few_endings(qc, summary) if comet is not False else None
    if roi_few is not None:
        reasons["event_rates"]["blocking"].append(_reason("roi_few_endings", "measurement", roi_few))

    # A caveat whose effect on the growth rate was measured stays a caveat
    # only when that effect exceeds the usable error; otherwise the measured
    # shift is within what the status already states, and it is a routine note.
    sensitivity = growth_sensitivity(qc, summary)
    # A threshold for this rule, not a printed error: it reads the simulated
    # figure even when a caveat names an input the simulation does not cover.
    bound = expected_error_percent(qc, summary)
    if sensitivity is not None and bound is not None:
        kept: list[dict[str, str]] = []
        sources_named: set[str] = set()
        for reason in reasons["growth_rate"]["caveats"]:
            source = MEASURED_GROWTH_CAVEATS.get(str(reason.get("code")))
            shift = sensitivity["shifts_percent"].get(source) if source else None
            if shift is None:
                kept.append(_unmeasured_reason(reason, source, qc))
                continue
            if shift <= bound:
                code = str(reason.get("code"))
                if code not in QC_FLAG_CODES:
                    # A measurement reason within the error: nothing to say.
                    continue
                in_events = any(
                    other.get("code") == code
                    for other in reasons["event_rates"]["caveats"]
                    + reasons["event_rates"]["blocking"]
                )
                if not in_events and code not in routine:
                    routine.append(code)
                continue
            if source not in sources_named:
                kept.append(_shift_reason(reason, source, sensitivity, bound))
                sources_named.add(source)
        if sensitivity["shift_percent"] > bound and not sources_named:
            worst = max(sensitivity["shifts_percent"], key=sensitivity["shifts_percent"].get)
            kept.append(
                _shift_reason(
                    {"code": "growth_rate_setting_sensitive", "source": "measurement"},
                    worst, sensitivity, bound,
                )
            )
        reasons["growth_rate"]["caveats"] = kept
    unmeasured = _linking_unmeasured(qc)
    if unmeasured is not None:
        reasons["growth_rate"]["caveats"].append(unmeasured)
    if comet is False:
        # Labelled tips: no simulation checks the rates, so none is plain usable.
        for quantity in QUANTITIES:
            reasons[quantity]["caveats"].append(
                _reason("labelled_tip_unvalidated", "measurement", TIP_UNVALIDATED_REASON)
            )
    step = median_step_px(qc, summary)
    if step is not None and bound is None:
        reasons["growth_rate"]["caveats"].append(
            _reason(
                "growth_rate_error_uncalibrated",
                "measurement",
                f"No simulated movie covers {step:.1f} px per frame "
                f"({GROWTH_CALIBRATED_STEP_PX[0]:g} to {GROWTH_CALIBRATED_STEP_PX[1]:g} "
                "were), so the expected error is unknown.",
            )
        )
    elif step is None and _growth_value(summary) is not None:
        # "usable" promises a stated error. A result that records no step per
        # frame (an older build, or a QC block without the anchor speed) has
        # none to state, so it cannot be plain "usable".
        reasons["growth_rate"]["caveats"].append(
            _reason(
                "growth_rate_error_uncalibrated",
                "measurement",
                "No step per frame is recorded, so the expected error is unknown.",
            )
        )

    undirected = undirected_tracks(qc, comet)
    if undirected is not None:
        other: Optional[str] = None
        if facts is not None and advised_after_truncation(facts) is not None:
            other = "wider"
        elif linking_blocked and linking_rerun_px(qc) is not None:
            other = "narrower"
        for quantity in QUANTITIES:
            reasons[quantity]["blocking"].append(_undirected_reason(undirected, other))

    # No analysed track means no value, so nothing is withheld. A calibration
    # reason still names what to supply: the automatic linking distance is
    # derived from µm/min, so a unit slip can leave every track too short.
    nothing = _nothing_analysed(qc, summary, _count(n_frames))
    if nothing is not None and calibration:
        nothing += f"; also, {_lower_first(_clause(calibration[0]['reason']))}"
    block: dict[str, Any] = {}
    for quantity in QUANTITIES:
        block[quantity] = _quantity(
            quantity,
            qc=qc,
            summary=summary,
            blocking=reasons[quantity]["blocking"],
            caveats=reasons[quantity]["caveats"],
            nothing=nothing,
            comet=comet,
            params=params,
        )
        block[quantity]["next_step"] = _next_step(quantity, block[quantity], qc, summary, calib)
    if comet is False:
        block["shrinkage_rate"] = _shrinkage_entry(summary, block["growth_rate"],
                                                   reasons["growth_rate"]["blocking"])
    block["routine_notes"] = routine
    return block


def _shrinkage_entry(summary: Mapping[str, Any], growth: Mapping[str, Any],
                     blocking: Sequence[Mapping[str, str]] = ()) -> dict[str, Any]:
    """The labelled-tip shrinkage rate's status, which follows the growth rate's.

    Shrinkage is a speed fitted from the same tracks, so whatever withholds the
    growth rate withholds it too; otherwise it is at most usable with caveats.
    When no growth was fitted, the growth status says nothing about shrinkage:
    the reasons that would withhold growth (``blocking``) are checked on their own.
    """
    stats = summary.get("shrink_rate_um_min") if isinstance(summary, Mapping) else None
    median = _finite(stats.get("median")) if isinstance(stats, Mapping) else None
    status = str(growth.get("status"))
    if status == "not_measured" and median is not None:
        if blocking:
            first = _lower_first(_clause(str(blocking[0].get("reason", ""))))
            return {"status": "withheld", "blocking": [dict(r) for r in blocking], "caveats": [],
                    "line": f"Shrinkage rate withheld: {first}.",
                    "next_step": "review the flags and measurement limits."}
        status = "usable_with_caveats"
    if status == "withheld":
        line = "Shrinkage rate withheld for the same reason as the growth rate."
        return {"status": "withheld", "blocking": list(growth.get("blocking") or []),
                "caveats": [], "line": line, "next_step": str(growth.get("next_step") or "")}
    if median is None or status == "not_measured":
        return {"status": "not_measured", "blocking": [], "caveats": [],
                "line": "Shrinkage rate not measured: no shrinkage segment was fitted.",
                "next_step": "review the flags and measurement limits."}
    counts = segment_counts_phrase(_count(stats.get("n")), _count(stats.get("n_tracks_contributing")))
    phrase = f"median {_fmt_number(median, 1)} µm/min" + (f", {counts}" if counts else "")
    caveat = _reason("labelled_tip_unvalidated", "measurement", TIP_UNVALIDATED_REASON)
    return {
        "status": "usable_with_caveats",
        "blocking": [],
        "caveats": [caveat],
        "line": f"Shrinkage rate usable with caveats: {phrase}; {_lower_first(_clause(TIP_UNVALIDATED_REASON))}.",
        "next_step": USABLE_NEXT_STEP + _UNKNOWN_ERROR_TAIL,
    }


def is_trust_block(block: Any) -> bool:
    """Whether ``block`` has the shape of ``qc.trust``.

    Both reason lists must be present; ``blocking`` is non-empty exactly when
    the status is ``withheld``. ``next_step`` may be absent, as in every block
    written before it existed, but when present it is a string.
    """
    if not isinstance(block, Mapping):
        return False
    for quantity in QUANTITIES:
        entry = block.get(quantity)
        if not isinstance(entry, Mapping) or entry.get("status") not in TRUST_STATUSES:
            return False
        if not isinstance(entry.get("line"), str):
            return False
        if "next_step" in entry and not isinstance(entry["next_step"], str):
            return False
        blocking = entry.get("blocking")
        if not isinstance(blocking, list) or not isinstance(entry.get("caveats"), list):
            return False
        if bool(blocking) != (entry["status"] == "withheld"):
            return False
    return isinstance(block.get("routine_notes"), list)


def current_trust_block(qc: Any) -> Optional[dict[str, Any]]:
    """``qc["trust"]`` when it is valid and written by these rules, else None.

    These rules store a ``next_step`` for each quantity; a block without one is
    reassessed, so callers can print it unguarded.
    """
    if not isinstance(qc, Mapping):
        return None
    stored = qc.get("trust")
    if (
        is_trust_block(stored)
        and qc.get("trust_rules_revision") == TRUST_RULES_REVISION
        and all(isinstance(stored[quantity].get("next_step"), str) for quantity in QUANTITIES)
    ):
        return dict(stored)
    return None


def trust_for_result(result: Any) -> dict[str, Any]:
    """``result.qc["trust"]`` when these rules wrote it; otherwise the rule, run now.

    A result written before ``qc.trust`` existed, one written under an earlier
    ``TRUST_RULES_REVISION``, or a ``Result`` assembled by hand, gets the block
    from the same function QC uses, so no surface needs a rule of its own.
    """
    qc = result.qc if isinstance(getattr(result, "qc", None), Mapping) else {}
    current = current_trust_block(qc)
    if current is not None:
        return current
    stored = qc.get("trust")
    source = getattr(result, "source", None)
    summary = result.summary if isinstance(getattr(result, "summary", None), Mapping) else {}
    if qc.get("catastrophe_sampling_collapse_suspected") is True:
        from .dynamics import _summary_with_rebuilt_growth_reversals
        summary = _summary_with_rebuilt_growth_reversals(result)
    segments = getattr(result, "segments", None)
    points = getattr(result, "points", None)
    if "growth_without_flagged_tracks" not in qc and segments is not None:
        # A result stored before this measure existed still holds its
        # segments and the zigzag track ids, so the effect is measured now.
        from .qc import growth_without_flagged_tracks  # noqa: PLC0415

        qc = {**qc, "growth_without_flagged_tracks": growth_without_flagged_tracks(segments, qc)}
    if "growth_without_reversal_fits" not in qc and segments is not None:
        from .qc import growth_without_reversal_fits  # noqa: PLC0415

        qc = {**qc, "growth_without_reversal_fits": growth_without_reversal_fits(segments, summary)}
    return assess_trust(
        qc,
        summary,
        list(getattr(result, "flags", []) or []),
        calib=getattr(result, "calib", None),
        n_frames=getattr(source, "n_frames", None),
        params=getattr(result, "params", None),
        previous=stored if isinstance(stored, Mapping) else None,
    )


def withheld_sentences(quantity_trust: Mapping[str, Any]) -> list[str]:
    """The blocking reasons as sentences, for ``roundtrip``'s ``withheld_because``.

    The connector reads that list (at most 8 entries of at most 600
    characters, ``connector/src/roundtrip-document.ts``).
    """
    out: list[str] = []
    for reason in quantity_trust.get("blocking") or []:
        if not isinstance(reason, Mapping):
            continue
        text = str(reason.get("reason") or reason.get("code") or "").strip()
        if not text:
            continue
        if reason.get("source") == "flag" and reason.get("code"):
            text = f"{text} ({reason['code']})"
        out.append(text[:600])
    return out[:8]


def all_flag_codes_classified() -> bool:
    """Whether every built-in flag code has a row in :data:`FLAG_EFFECTS`."""
    return set(QC_FLAG_CODES) <= set(FLAG_EFFECTS)

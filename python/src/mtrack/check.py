"""Checks on one movie: linking-distance and detection-threshold sweeps.

A growth rate from tracking depends on the linking distance: how far a comet
may move between frames and still be joined to its track. ``docs/SCIENCE.md``
§5.2 calls the sweep over that distance the analysis a competent reviewer will
demand. :func:`gate_sweep` runs it::

    import mtrack
    sweep = mtrack.check.gate_sweep("eb3.tif", pixel_size_um=0.107, frame_interval_s=2.0)
    print(mtrack.check.format_report(sweep))

It tracks the movie at 0.75, 1 and 1.5 times the linking distance (the
automatic one, or the one passed) and returns a plain dict,
``mtrack.check.v1`` (``docs/CONTRACT.md`` §9). Each run is the run
:func:`mtrack.track` gives with ``max_distance_px`` set to that run's distance:
detection runs once and its output is shared, which changes the cost and not
the numbers. By default detection is also repeated at two thresholds, with
the reference linking distance fixed; ``only="linking"`` or ``only="threshold"``
runs one sweep.

Whether a run's growth rate is given at all is that run's own
``qc.trust.growth_rate`` status. A withheld rate is not in the document, and
the spread is taken only over runs that give a rate. The spread is stated as a
fact; no threshold turns it into a pass or a fail.
"""

from __future__ import annotations

import math
import re
import time
import warnings
from typing import Any, Mapping, Optional, Sequence

__all__ = [
    "DEFAULT_FACTORS",
    "SCHEMA",
    "SIMULATED_PRESETS",
    "SIMULATED_SPREAD_PERCENT",
    "format_report",
    "gate_sweep",
    "settle_track",
]

SCHEMA = "mtrack.check.v1"

#: The multiples of the linking distance the sweep tracks at by default: the
#: range the reviewer's hand-run sweep used.
DEFAULT_FACTORS = (0.75, 1.0, 1.5)

#: At most this many runs, so a typing slip cannot start an hour of tracking.
MAX_FACTORS = 7

#: Run as well when the default factors leave only the 1x run with a rate:
#: on dense movies the distances that give a rate are narrower than
#: 0.75 to 1.5x. Explicit factors never get them.
ADDED_FACTORS = (0.9, 1.1)

_ADDED_SENTENCE = "0.9x and 1.1x were added because the 0.75x and 1.5x runs gave no rate."

#: The statuses under which a run's growth rate is printed.
_PRINTABLE = ("usable", "usable_with_caveats")

#: What this check gives on mtrack's simulated movies, where the true rate is
#: known: the presets (default seeds, default factors) on which a spread is
#: stated, because the run at the automatic distance and at least one other
#: give a rate, and the smallest and largest of those spreads, in percent of
#: the median at the automatic distance, to one decimal.
#: ``test_check_gate_sweep.py`` recomputes both from the simulator and fails
#: when they drift. Since the crowding check counts neighbours within the
#: motion linker's own prediction miss, all six presets give a rate at
#: 0.75x and 1x; low_snr's merge trigger still withholds its 1.5x run.
SIMULATED_PRESETS = ("bleaching", "crowded", "drifting", "easy", "low_snr", "realistic_tirf")
SIMULATED_SPREAD_PERCENT = (0.7, 2.2)

_STATUS_WORDS = {
    "usable": "usable",
    "usable_with_caveats": "usable with caveats",
    "withheld": "withheld",
    "not_measured": "not measured",
}


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def _factors(factors: Sequence[Any]) -> tuple[float, ...]:
    """Positive, finite, distinct, sorted, with 1 (the reference) always in."""
    if isinstance(factors, (str, bytes)) or not isinstance(factors, Sequence):
        raise ValueError(
            "factors must be a list of positive numbers, for example (0.75, 1, 1.5)"
        )
    values: list[float] = []
    for value in factors:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"factors must be positive numbers; got {value!r}")
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f"factors must be positive and finite; got {value!r}")
        values.append(number)
    out = sorted(set(values) | {1.0})
    if len(out) < 2:
        raise ValueError(
            "factors needs at least one value other than 1, because 1 is the "
            "reference run and a sweep compares it with another distance"
        )
    if len(out) > MAX_FACTORS:
        raise ValueError(
            f"factors allows at most {MAX_FACTORS} runs including 1; got {len(out)}"
        )
    return tuple(out)


def _finite(value: Any) -> Optional[float]:
    """A finite number rounded to six decimals for the document, or None."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 6) if math.isfinite(number) else None


def _count(value: Any) -> Optional[int]:
    number = _finite(value)
    if number is None or number < 0 or number != int(number):
        return None
    return int(number)


# --------------------------------------------------------------------------- #
# One run
# --------------------------------------------------------------------------- #


def _run_record(factor: float, result: Any, max_distance_px: Optional[float]) -> dict[str, Any]:
    from .trust import trust_for_result  # noqa: PLC0415

    trust = trust_for_result(result)
    growth_trust = trust.get("growth_rate") or {}
    status = str(growth_trust.get("status"))
    summary = result.summary if isinstance(result.summary, Mapping) else {}
    growth = summary.get("growth_rate_um_min")
    growth = growth if isinstance(growth, Mapping) else {}
    median = _finite(growth.get("median"))
    printed = status in _PRINTABLE and median is not None
    iqr = growth.get("iqr")
    iqr_pair = None
    if printed and isinstance(iqr, (list, tuple)) and len(iqr) == 2:
        low, high = _finite(iqr[0]), _finite(iqr[1])
        if low is not None and high is not None:
            iqr_pair = [low, high]
    qc = result.qc if isinstance(result.qc, Mapping) else {}
    return {
        "factor": factor,
        "max_distance_px": max_distance_px,
        "linking_distance_px": _finite(qc.get("linking_distance_px")),
        "linking_distance_um": _finite(qc.get("linking_distance_um")),
        "n_detections": _count(summary.get("n_detections")),
        "n_tracks": _count(summary.get("n_tracks")),
        "n_tracks_analysed": _count(summary.get("n_tracks_analysed")),
        "growth_rate": {
            "status": status,
            "median_um_min": median if printed else None,
            "iqr_um_min": iqr_pair,
            "n_tracks_contributing": (
                _count(growth.get("n_tracks_contributing")) if printed else None
            ),
            "n_segments": _count(growth.get("n")) if printed else None,
            "blocking_codes": [
                str(reason.get("code"))
                for reason in growth_trust.get("blocking") or []
                if isinstance(reason, Mapping)
            ],
            "line": str(growth_trust.get("line", "")),
        },
        "event_rates_status": str((trust.get("event_rates") or {}).get("status")),
        "flag_codes": [str(getattr(flag, "code", "")) for flag in result.flags],
    }


# --------------------------------------------------------------------------- #
# The spread and the sentence
# --------------------------------------------------------------------------- #


def _added_runs_needed(runs: Sequence[Mapping[str, Any]]) -> bool:
    """True when the 1x run is the only run that gives a rate."""
    with_rate = [run for run in runs if run["growth_rate"]["median_um_min"] is not None]
    return len(with_rate) == 1 and with_rate[0]["factor"] == 1.0


def _spread(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    with_rate = [run for run in runs if run["growth_rate"]["median_um_min"] is not None]
    reference = next((run for run in runs if run["factor"] == 1.0), None)
    out: dict[str, Any] = {
        "n_runs": len(runs),
        "n_runs_with_rate": len(with_rate),
        "reference_factor": 1.0,
        "median_low_um_min": None,
        "median_high_um_min": None,
        "percent_of_reference": None,
        "trend": None,
    }
    if len(with_rate) < 2:
        return out
    medians = [run["growth_rate"]["median_um_min"] for run in with_rate]
    out["median_low_um_min"] = min(medians)
    out["median_high_um_min"] = max(medians)
    reference_median = (
        reference["growth_rate"]["median_um_min"] if reference is not None else None
    )
    if reference_median:
        out["percent_of_reference"] = round(
            (max(medians) - min(medians)) / reference_median * 100.0, 2
        )
    # Judged on the medians as printed (two decimals), so the words match
    # the table: equal printed neighbours are not a rise.
    shown = [round(value, 2) for value in medians]
    steps = [later - earlier for earlier, later in zip(shown, shown[1:])]
    if all(step > 0 for step in steps):
        out["trend"] = "rises"
    elif all(step < 0 for step in steps):
        out["trend"] = "falls"
    else:
        out["trend"] = "neither"
    return out


def _px(value: Optional[float]) -> str:
    return "?" if value is None else f"{value:.2f}"


def _factor_text(value: float) -> str:
    return f"{value:g}"


def _trend_words(trend: Optional[str], n_with_rate: int) -> str:
    if n_with_rate < 3:
        if trend == "rises":
            return "it is higher at the wider distance"
        if trend == "falls":
            return "it is lower at the wider distance"
        return "the two runs give the same median"
    if trend == "rises":
        return "it rises steadily as the distance widens"
    if trend == "falls":
        return "it falls steadily as the distance widens"
    return "it does not move steadily with the distance"


def _conclusion(runs: Sequence[Mapping[str, Any]], spread: Mapping[str, Any]) -> str:
    """Summarize what the sweep found about the growth rate."""
    reference = next((run for run in runs if run["factor"] == 1.0), None)
    with_rate = [run for run in runs if run["growth_rate"]["median_um_min"] is not None]
    low = _px(runs[0]["linking_distance_px"])
    high = _px(runs[-1]["linking_distance_px"])
    ref_px = _px(reference["linking_distance_px"]) if reference else "?"
    if not with_rate:
        sentence = f"No run from {low} to {high} px gives a growth rate."
        if reference is not None:
            growth = reference["growth_rate"]
            linking_codes = {"linking_too_permissive", "linking_gate_truncates_growth"}
            blocking = growth.get("blocking_codes") or []
            if blocking and blocking[0] in linking_codes:
                return (
                    sentence + " Changing the linking distance did not resolve the tracking "
                    "limits in this sweep; inspect detections and links on the review "
                    "page before reporting a growth rate."
                )
            _cause, fix = _cause_and_fix(
                _reason_text(str(growth.get("line", "")), str(growth.get("status")))
            )
            if fix:
                # One next step, from the run at the reference distance: the
                # runs either side of it can advise opposite directions.
                sentence += f" The {ref_px} px run's advice: {fix}."
        return sentence
    if len(with_rate) == 1:
        only = _px(with_rate[0]["linking_distance_px"])
        if with_rate[0] is reference:
            # Checking again around the same distance would repeat this
            # result, so the sentence says what can be reported instead.
            return (
                f"Only the {only} px run gives a growth rate; report it and state "
                "that its dependence on the linking distance could not be measured."
            )
        return (
            f"Only the {only} px run gives a growth rate, so the spread is unknown; "
            f"run mtrack check with --max-distance-px {only} to vary the distance around it."
        )
    percent = spread.get("percent_of_reference")
    if percent is None:
        return (
            f"The {ref_px} px run gives no growth rate, so no spread is stated; "
            "run mtrack check around a distance that gives one before reporting a rate."
        )
    first = _px(with_rate[0]["linking_distance_px"])
    last = _px(with_rate[-1]["linking_distance_px"])
    return (
        f"The growth rate as tracked ({ref_px} px) has a "
        f"{percent:.1f}% spread over {first} to {last} px."
    )


# --------------------------------------------------------------------------- #
# The sweep
# --------------------------------------------------------------------------- #


def gate_sweep(
    path_or_movie: Any,
    *,
    factors: Sequence[float] = DEFAULT_FACTORS,
    only: Optional[str] = None,
    **track_kwargs: Any,
) -> dict[str, Any]:
    """Compare growth rates across linking distances and detection thresholds.

    By default both sweeps run; only="linking" or only="threshold" runs one.
    Threshold runs repeat detection with the reference linking distance fixed.

    Parameters
    ----------
    path_or_movie
        What :func:`mtrack.track` takes: a path, an array or a ``Movie``.
    factors
        Multiples of the reference linking distance (default 0.75, 1 and
        1.5). 1 is always run: it is the reference, the run
        :func:`mtrack.track` gives with the same arguments and its settings
        search off (each run is at a fixed distance). With the default,
        0.9 and 1.1 are run as well when only the 1x run gives a rate, and the
        conclusion says so.
    **track_kwargs
        Any :func:`mtrack.track` argument. The reference distance is the
        automatic one, ``max_distance_px`` when given, or the distance
        ``max_speed_um_min`` gives; the other runs multiply that speed or
        distance. ``keep_movie`` is refused: the sweep keeps no frames.

    Returns
    -------
    dict
        ``mtrack.check.v1``: one entry per run in ``runs``, ordered by
        linking distance, then ``spread`` and ``conclusion``. A run's growth
        rate is given only when its ``qc.trust.growth_rate`` status is usable
        or usable with caveats; otherwise its status and trust line say why.
        ``elapsed_s`` is the wall time of the whole sweep.
    """
    from . import __version__  # noqa: PLC0415
    from .cli import track  # noqa: PLC0415

    for refused in ("keep_movie", "_detection_cache"):
        if refused in track_kwargs:
            raise ValueError(f"gate_sweep does not take {refused}=")
    if only not in (None, "linking", "threshold"):
        raise ValueError("only must be linking or threshold, or None for both sweeps")
    values = _factors(factors) if only != "threshold" else (1.0,)
    started = time.perf_counter()
    speed = track_kwargs.get("max_speed_um_min")
    given_px = track_kwargs.get("max_distance_px")
    reference_source = (
        "max_speed_um_min" if speed is not None
        else "max_distance_px" if given_px is not None
        else "automatic"
    )

    cache: dict[str, Any] = {}
    reference = track(path_or_movie, **track_kwargs, _detection_cache=cache)
    raw_gate = (reference.qc or {}).get("linking_distance_px")
    gate = _finite(raw_gate)
    results: dict[float, tuple[Any, Optional[float]]] = {
        1.0: (reference, _finite(given_px)),
    }

    def run_at(factor: float) -> None:
        kwargs = dict(track_kwargs)
        if speed is not None:
            kwargs["max_speed_um_min"] = round(float(speed) * factor, 4)
            passed = None
        else:
            kwargs["max_speed_um_min"] = None
            passed = round(float(raw_gate) * factor, 2)
            kwargs["max_distance_px"] = passed
        results[factor] = (
            track(path_or_movie, **kwargs, _detection_cache=cache),
            passed,
        )

    if gate is not None and gate > 0:
        for factor in values:
            if factor != 1.0:
                run_at(factor)
    runs = [
        _run_record(factor, *results[factor])
        for factor in values
        if factor in results
    ]
    added = (
        only != "threshold"
        and factors is DEFAULT_FACTORS
        and gate is not None
        and gate > 0
        and _added_runs_needed(runs)
    )
    if added:
        for factor in ADDED_FACTORS:
            run_at(factor)
        values = tuple(sorted(values + ADDED_FACTORS))
        runs = [_run_record(factor, *results[factor]) for factor in values]
    spread = _spread(runs)
    conclusion = _conclusion(runs, spread) if gate else (
        "The reference run recorded no linking distance, so there is no "
        "distance to vary; its trust line says why."
    )
    if added:
        conclusion = f"{_ADDED_SENTENCE} {conclusion}"
    qc = reference.qc if isinstance(reference.qc, Mapping) else {}
    source = reference.source
    detect = reference.params.get("detect") or {}
    load = reference.params.get("load") or {}
    series = load.get("series")
    document: dict[str, Any] = {
        "schema": SCHEMA,
        "check": "gate_sweep",
        "mtrack_version": __version__,
        "movie": {
            "filename": getattr(source, "filename", None),
            "n_frames": _count(getattr(source, "n_frames", None)),
            "height_px": _count(getattr(source, "height_px", None)),
            "width_px": _count(getattr(source, "width_px", None)),
            "channel": _count(getattr(source, "channel", None)),
            "frame_range": load.get("frame_range"),
            **({"series": series} if series and series["count"] > 1 else {}),
            "pixel_size_um": _finite(getattr(reference.calib, "pixel_size_um", None)),
            "frame_interval_s": _finite(getattr(reference.calib, "frame_interval_s", None)),
            "pixel_size_calibration": qc.get("pixel_size_calibration"),
            "frame_interval_calibration": qc.get("frame_interval_calibration"),
        },
        "detection": {
            "shared_by_all_runs": True,
            "source": detect.get("source", "mtrack"),
            "method": detect.get("method"),
            "threshold_snr": _finite(detect.get("threshold_snr")),
            "threshold_snr_source": detect.get("threshold_snr_source"),
            "n_detections": _count(detect.get("n_detections")),
        },
        # The scale the detector ran at, measured or given: a check run on another scale is another check.
        "detector_settings": {
            key: _finite(detect.get(key)) for key in ("sigma_px", "min_separation_px", "edge_margin_px")
        },
        "reference": {
            "factor": 1.0,
            "source": reference_source,
            "linking_distance_px": gate,
            "max_speed_um_min": _finite(speed),
        },
        "factors": list(values),
        "runs": runs,
        "spread": spread,
        "conclusion": conclusion,
        # Measured over the default 0.75 to 1.5x runs, so not comparable with
        # a spread over the narrower added runs: left empty then.
        "simulated_comparison": {
            "presets": [] if added else list(SIMULATED_PRESETS),
            "spread_percent": [] if added else list(SIMULATED_SPREAD_PERCENT),
        },
        "elapsed_s": round(time.perf_counter() - started, 2),
    }
    document["sweeps"] = ["linking"] if only != "threshold" else []
    if only == "threshold":
        document.update(runs=[], spread=_spread([]), factors=[],
                        conclusion="The linking sweep was not run.")
    if only == "linking":
        document["threshold_sweep"] = None
    else:
        _add_threshold_sweep(document, path_or_movie, reference, track_kwargs, raw_gate)
    document["elapsed_s"] = round(time.perf_counter() - started, 2)
    return document


# --------------------------------------------------------------------------- #
# The printed report
# --------------------------------------------------------------------------- #


def _reason_text(line: str, status: str) -> str:
    """A run's trust line without its "Growth rate withheld: " head."""
    words = _STATUS_WORDS.get(status, status)
    _head, separator, rest = line.partition(f" {words}: ")
    text = rest if separator else line
    return text.strip()


def _cause_and_fix(reason: str) -> tuple[str, str]:
    """A trust reason split at its semicolon: the cause, and the fix it names.

    ``mtrack.trust`` writes each reason as "cause; fix." and may end it with a
    count of further reasons, "(+1 more reason)", which belongs to neither part.
    """
    text = reason.strip()
    text = text[:-1] if text.endswith(".") else text
    text = re.sub(r"\s*\(\+\d+ more(?: (?:reason|caveat)s?)?\)$", "", text)
    cause, _separator, fix = text.partition("; ")
    return cause.strip(), fix.strip()


def _format_linking_report(document: Mapping[str, Any], *, verbose: bool = False) -> str:
    """The text ``mtrack check`` prints for a :func:`gate_sweep` document.

    ``verbose`` adds the medians' range, how the rate moves with the distance,
    and the simulated movies the reference spread comes from.
    """
    import textwrap  # noqa: PLC0415

    def row(label: str, text: str) -> list[str]:
        return textwrap.wrap(
            text,
            width=100,
            initial_indent=label.ljust(14),
            subsequent_indent=" " * 14,
            break_long_words=False,
            break_on_hyphens=False,
        )

    movie = document.get("movie") or {}
    runs = list(document.get("runs") or [])
    spread = document.get("spread") or {}
    lines: list[str] = []
    # A simulated preset or an array passed from Python has no file name.
    name = movie.get("filename") or "this movie"
    lines.append(f"mtrack check · {name} · growth rate at {len(runs)} linking distances")
    if not runs and document.get("threshold_runs"):
        lines[-1] = f"mtrack check · {name} · growth rate at {len(document['threshold_runs'])} detection thresholds"
    px, dt = movie.get("pixel_size_um"), movie.get("frame_interval_s")
    px_source = movie.get("pixel_size_calibration")
    dt_source = movie.get("frame_interval_calibration")
    known = ("metadata", "user", "provided")
    px_value = f"{px:g} µm/px" if px is not None and px_source in known else "pixel size unknown"
    dt_value = (
        f"{dt:g} s/frame" if dt is not None and dt_source in known else "frame interval unknown"
    )
    calibration = (
        f"{px_value} · {dt_value} ({px_source})"
        if px_source == dt_source
        else f"{px_value} ({px_source}) · {dt_value} ({dt_source})"
    )
    lines.append(
        f"{movie.get('n_frames')} frames · {movie.get('height_px')}x"
        f"{movie.get('width_px')} px · {calibration}"
    )
    detection = document.get("detection") or {}
    threshold = detection.get("threshold_snr")
    detail = (
        f", threshold {threshold:g} ({detection.get('threshold_snr_source')})"
        if threshold is not None
        else ""
    )
    lines.append(
        f"detection (run once, shared by all runs): "
        f"{detection.get('n_detections')} detections{detail}"
    )
    lines.append("")
    if not runs:
        lines.extend(row("conclusion", str(document.get("conclusion", ""))))
        return "\n".join(lines)

    reference = document.get("reference") or {}
    rows: list[tuple[str, str, str, str, str]] = []
    notes: list[str] = []
    for run in runs:
        factor = run.get("factor")
        tag = f"{_factor_text(factor)}x"
        if factor == 1.0:
            tag += ", auto" if reference.get("source") == "automatic" else ", given"
        distance = f"{_px(run.get('linking_distance_px'))} px ({tag})"
        tracks = str(run.get("n_tracks_analysed"))
        growth = run.get("growth_rate") or {}
        status = str(growth.get("status"))
        words = _STATUS_WORDS.get(status, status)
        median = growth.get("median_um_min")
        if median is not None:
            iqr = growth.get("iqr_um_min")
            iqr_text = f"{iqr[0]:.2f}–{iqr[1]:.2f}" if iqr else ""
            rows.append((distance, tracks, f"{median:.2f}", iqr_text, words))
        else:
            rows.append((distance, tracks, "", "", words))
            # The cause only: each run's own advice names a different
            # distance, and the conclusion gives the one next step. --verbose
            # prints each run's reason whole.
            reason = _reason_text(str(growth.get("line", "")), status)
            cause, _fix = _cause_and_fix(reason)
            shown = cause + "."
            if verbose and reason:
                shown = reason if reason.endswith((".", "?", "!")) else reason + "."
            notes.extend(
                row("why" if not notes else "", f"{_px(run.get('linking_distance_px'))} px: {shown}")
            )
    header = ("linking distance", "tracks", "median", "IQR µm/min", "")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) for i in range(4)]

    def table_line(cells: Sequence[str]) -> str:
        return (
            f"  {cells[0]:<{widths[0]}}  {cells[1]:>{widths[1]}}  "
            f"{cells[2]:>{widths[2]}}  {cells[3]:<{widths[3]}}  {cells[4]}"
        ).rstrip()

    lines.append(table_line(header))
    lines.extend(table_line(r) for r in rows)
    if notes:
        lines.append("")
        lines.extend(notes)
    lines.append("")

    n_with_rate = spread.get("n_runs_with_rate") or 0
    percent = spread.get("percent_of_reference")
    comparison = document.get("simulated_comparison") or {}
    presets = comparison.get("presets") or []
    range_ = comparison.get("spread_percent") or []
    if percent is not None:
        with_rate = [
            run for run in runs if (run.get("growth_rate") or {}).get("median_um_min") is not None
        ]
        over = (
            f" over {_px(with_rate[0].get('linking_distance_px'))}–"
            f"{_px(with_rate[-1].get('linking_distance_px'))} px"
            if with_rate
            else ""
        )
        text = f"{percent:.1f}% of the median{over}"
        if presets and len(range_) == 2:
            text += f" (simulated reference: {range_[0]:.1f}–{range_[1]:.1f}%)"
        lines.extend(row("spread", text))
        if verbose:
            lines.extend(
                row(
                    "",
                    f"medians {spread['median_low_um_min']:.2f} to "
                    f"{spread['median_high_um_min']:.2f} µm/min over the "
                    f"{n_with_rate} runs that give a rate, against the "
                    f"{_px(reference.get('linking_distance_px'))} px median; "
                    f"{_trend_words(spread.get('trend'), n_with_rate)}",
                )
            )
            if presets:
                lines.extend(row("", f"simulated reference movies: {', '.join(presets)}"))
    else:
        if n_with_rate == 0:
            why = "no run gives a rate"
        elif n_with_rate == 1:
            why = f"only 1 of {len(runs)} runs gives a rate"
        else:
            why = (
                f"the {_px(reference.get('linking_distance_px'))} px reference "
                "gives no rate"
            )
        lines.extend(row("spread", f"not stated: {why}"))
    lines.extend(row("conclusion", str(document.get("conclusion", ""))))
    return "\n".join(lines)


# Detection changes independently of the linking sweep and never shares its cache.
def _add_threshold_sweep(document, movie, reference, options, raw_gate):
    from .cli import track

    detect = reference.params.get("detect") or {}
    suggestion = reference.params.get("detect_suggestion") or {}
    used = _finite(detect.get("threshold_snr"))
    floor = _finite(suggestion.get("threshold_floor"))
    info = {"linking_distance_px": raw_gate, "reference_threshold_snr": used,
            "threshold_floor": floor, "range": None, "not_run_reason": None}
    document.update(threshold_sweep=info, threshold_runs=[], threshold_spread=_spread([]),
                    threshold_conclusion="The detection-threshold sweep was not run.")
    reason = None
    if detect.get("source") == "external" or options.get("detections") is not None:
        reason = "The threshold sweep was not run because detections were supplied by another tool."
    elif _finite(raw_gate) is None or raw_gate <= 0:
        reason = "The threshold sweep was not run because the reference recorded no linking distance."
    elif used is None or used <= 0:
        reason = ("The threshold sweep was not run because the reference run did not record a detection "
                  "threshold; pass threshold_snr or leave automatic parameters on.")
    elif not reference.summary.get("n_detections") or not reference.summary.get("n_tracks"):
        reason = "The threshold sweep was not run because the reference tracked nothing."
    if reason:
        info["not_run_reason"] = reason
        document["threshold_conclusion"] = reason
        return
    bounds = suggestion.get("plausible_range")
    bounds = bounds if isinstance(bounds, (list, tuple)) and len(bounds) == 2 else [None, None]
    choices = []
    for index, multiplier, side in ((0, 0.8, "low"), (1, 1.25, "high")):
        end = _finite(bounds[index])
        valid = end is not None and end > 0 and (end <= used * 0.95 if index == 0 else end >= used * 1.05)
        value = end if valid else round(used * multiplier, 2)
        choices.append((value, "suggest_range_" + side if valid else "fallback_" + side))
    info["range"] = [choice[0] for choice in choices]
    runs = []
    fixed = dict(options)
    if options.get("max_speed_um_min") is None and options.get("max_distance_px") is None:
        fixed["max_distance_px"] = raw_gate
    # Fix the reference detector's scale too; only its threshold is varied.
    for key in ("sigma_px", "min_separation_px", "edge_margin_px"):
        if fixed.get(key) is None and detect.get(key) is not None:
            fixed[key] = detect[key]
    for threshold, origin in [choices[0], (used, "used"), choices[1]]:
        result = reference if origin == "used" else _rerun(track, movie, **{**fixed, "threshold_snr": threshold}, _detection_cache={})
        passed = options.get("max_distance_px") if origin == "used" else fixed.get("max_distance_px")
        run = _run_record(1.0 if origin == "used" else threshold / used, result, passed)
        run.update(threshold_snr=threshold, threshold_source=origin,
                   below_noise_floor=floor is not None and threshold < floor)
        runs.append(run)
    document["sweeps"].append("threshold")
    document["threshold_runs"] = runs
    document["threshold_spread"] = _spread(runs)
    document["threshold_conclusion"] = _threshold_conclusion(runs, document["threshold_spread"])


def _threshold_conclusion(runs, spread):
    # Keep the linking sweep's cases and criterion, substituting the varied setting.
    converted = [{**run, "linking_distance_px": run["threshold_snr"]} for run in runs]
    text, separator, advice = _conclusion(converted, spread).partition("advice: ")
    text = text.replace("linking distance", "detection threshold").replace(" px", " threshold")
    text = re.sub(r"spread over ([\d.]+) to ([\d.]+) threshold", r"spread over thresholds \1 to \2", text)
    text = text.replace("--max-distance-px", "--threshold-snr")
    text = text.replace("vary the distance", "vary the threshold").replace("around a distance", "around a threshold")
    return text + separator + advice


def format_report(document: Mapping[str, Any], *, verbose: bool = False) -> str:
    """Print both sweeps by default; --only selects linking or threshold."""
    import textwrap

    text = _format_linking_report(document, verbose=verbose)
    if document.get("threshold_runs"):
        text = text.replace("shared by all runs", "shared by linking runs")
        if not document.get("runs"):
            text = text.replace("detection (run once, shared by linking runs)", "reference detection")
    info = document.get("threshold_sweep")
    if not info:
        return text
    if info.get("not_run_reason"):
        return text + "\n\n" + info["not_run_reason"]
    runs = document.get("threshold_runs") or []
    lines = [text, "", f"Detection thresholds · linking distance held at {_px(info['linking_distance_px'])} px"]
    rows = [("threshold", "tracks", "median", "IQR µm/min", "")]
    reasons = []
    noisy = []
    for run in runs:
        source = run["threshold_source"]
        # The app's words for the same note (connector mt_check), so both read alike.
        # The noise note goes under the table, which stays within 100 columns.
        tag = ("as tracked" if source == "used" else "plausible range" if source.startswith("suggest_range")
               else f"{run['factor']:g}x the threshold used")
        if run["below_noise_floor"]:
            noisy.append(f"{run['threshold_snr']:g}")
        threshold = f"{run['threshold_snr']:g} ({tag})"
        growth = run["growth_rate"]
        median, iqr = growth["median_um_min"], growth["iqr_um_min"]
        rows.append((threshold, str(run["n_tracks_analysed"]), "" if median is None else f"{median:.2f}",
                     "" if not iqr else f"{iqr[0]:.2f}–{iqr[1]:.2f}", _STATUS_WORDS[growth["status"]]))
        if median is None:
            reason = _reason_text(growth["line"], growth["status"])
            shown = reason if verbose else _cause_and_fix(reason)[0]
            reasons.append(f"{run['threshold_snr']:g} threshold: {shown.rstrip('.')}.")
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        lines.append(f"  {r[0]:<{widths[0]}}  {r[1]:>{widths[1]}}  {r[2]:>{widths[2]}}  {r[3]:<{widths[3]}}  {r[4]}".rstrip())
    def row(label, value):
        lines.extend(textwrap.wrap(value, width=100, initial_indent=label.ljust(14), subsequent_indent=" " * 14,
                                   break_long_words=False, break_on_hyphens=False))
    for i, reason in enumerate(reasons):
        row("why" if i == 0 else "", reason)
    if noisy:
        row("note", f"Threshold {' and '.join(noisy)} may mark noise as comets.")
    spread = document["threshold_spread"]
    percent, count = spread["percent_of_reference"], spread["n_runs_with_rate"]
    if percent is None:
        why = "no run gives a rate" if count == 0 else f"only 1 of {len(runs)} runs gives a rate" if count == 1 else "the reference gives no rate"
        row("spread", "not stated: " + why)
    else:
        rated = [r for r in runs if r["growth_rate"]["median_um_min"] is not None]
        row("spread", f"{percent:.1f}% of the median over {rated[0]['threshold_snr']:g}–{rated[-1]['threshold_snr']:g} threshold")
        if verbose:
            trend = _trend_words(spread.get("trend"), count)
            trend = trend.replace("wider distance", "higher threshold").replace("distance widens", "threshold increases").replace("with the distance", "with the threshold")
            row("", f"medians {spread['median_low_um_min']:.2f} to {spread['median_high_um_min']:.2f} µm/min over the {count} runs that give a rate, against the {info['reference_threshold_snr']:g} threshold median; {trend}")
    row("conclusion", document["threshold_conclusion"])
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# One call: the linking search and the growth rate's sensitivity
# --------------------------------------------------------------------------- #

#: At most this many linking distances in one call's search, the automatic
#: one included. The existing advice narrows by 0.75x down to a floor, or
#: widens by 1.5x up to 60 µm/min, so six runs reach either end from any
#: automatic distance a microscope gives.
SEARCH_MAX_RUNS = 6

#: The search stops when the advice moves the distance by less than this
#: fraction of the last one tried.
SEARCH_MIN_STEP = 0.03

#: The linking distances the sensitivity re-links at, as multiples of the
#: distance the call settled on.
SENSITIVITY_LINKING_FACTORS = (0.8, 1.25)

#: Run as well when neither of those gives a rate, as :func:`gate_sweep` adds
#: 0.9x and 1.1x: on dense movies the distances that give a rate are close
#: together (on the demo neuron movies 0.8x cuts the steps and 1.25x joins
#: neighbours).
SENSITIVITY_ADDED_FACTORS = (0.9, 1.1)

_LINKING_CODES = ("linking_too_permissive", "linking_gate_truncates_growth")

_SEARCH_CRITERION = (
    "the linking distance nearest the automatic one at which the tracker's own "
    "linking checks (crowding, merged tracks, truncated steps) pass; the growth "
    "value is not read"
)


def _growth_trust(result: Any) -> Mapping[str, Any]:
    from .trust import trust_for_result  # noqa: PLC0415

    return trust_for_result(result).get("growth_rate") or {}


def _linking_block(result: Any) -> Optional[str]:
    """The linking code that withholds the growth rate first, or None."""
    growth = _growth_trust(result)
    if growth.get("status") != "withheld":
        return None
    reasons = [r for r in growth.get("blocking") or [] if isinstance(r, Mapping)]
    if reasons and reasons[0].get("code") in _LINKING_CODES:
        return str(reasons[0].get("code"))
    return None


def _printed_median(result: Any) -> Optional[float]:
    """The run's growth median when its own status prints it, else None."""
    growth = _growth_trust(result)
    if growth.get("status") not in _PRINTABLE:
        return None
    summary = result.summary if isinstance(result.summary, Mapping) else {}
    value = summary.get("growth_rate_um_min")
    return _finite(value.get("median")) if isinstance(value, Mapping) else None


def _threshold_choices(reference: Any) -> list[float]:
    """The two thresholds :func:`gate_sweep`'s threshold sweep uses."""
    detect = reference.params.get("detect") or {}
    suggestion = reference.params.get("detect_suggestion") or {}
    used = _finite(detect.get("threshold_snr"))
    if used is None or used <= 0:
        return []
    bounds = suggestion.get("plausible_range")
    bounds = bounds if isinstance(bounds, (list, tuple)) and len(bounds) == 2 else [None, None]
    out = []
    for index, multiplier in ((0, 0.8), (1, 1.25)):
        end = _finite(bounds[index])
        valid = end is not None and end > 0 and (
            end <= used * 0.95 if index == 0 else end >= used * 1.05
        )
        out.append(end if valid else round(used * multiplier, 2))
    return out


def _rerun(track: Any, *args: Any, **kwargs: Any) -> Any:
    """A threshold-sweep rerun. The sweep tries thresholds below the detector's floor on purpose,
    so detect's below-floor warning is silenced here; the report says which ran below it."""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r"threshold_snr=.* is well below the calibrated floor")
        return track(*args, **kwargs)


def settle_track(path_or_movie: Any, **track_kwargs: Any) -> Any:
    """:func:`mtrack.track` that settles its linking distance and measures the rate.

    1. Track once. When the linking distance is automatic and the growth rate
       is withheld because of the linking distance, re-link at the distance the
       trust rules advise (:func:`mtrack.trust.advised_linking_px`) until the
       linking checks pass, the advice ends, or ``SEARCH_MAX_RUNS`` distances
       were tried. Detection runs once. A distance the user set is kept.
    2. When the settled run prints a growth rate, re-link at
       ``SENSITIVITY_LINKING_FACTORS`` times its distance and, when
       ``detection_count_threshold_dependent`` fired, re-detect at the two
       thresholds :func:`gate_sweep` uses. A re-run counts only when its own
       status prints a rate.
    3. Record both in ``qc.linking_search`` and ``qc.growth_sensitivity`` and
       rebuild ``qc.trust``, which states the expected error and the range.
    """
    from .cli import _refresh_trust, track  # noqa: PLC0415
    from .trust import advised_linking_px  # noqa: PLC0415

    kwargs = dict(track_kwargs)
    automatic = kwargs.get("max_distance_px") is None and kwargs.get("max_speed_um_min") is None
    cache: dict[str, Any] = {}

    def run(**changes: Any) -> Any:
        return track(path_or_movie, **{**kwargs, **changes}, _settings_search=False,
                     _detection_cache=cache)

    result = run()
    qc = result.qc if isinstance(result.qc, dict) else None
    if qc is None:
        return result
    first = result
    first_gate = _finite(qc.get("linking_distance_px"))
    tried: list[float] = [first_gate] if first_gate is not None else []
    reasons: list[Optional[str]] = [_linking_block(result)]
    outcome = "not_needed"
    if automatic and reasons[0] is not None and first_gate is not None:
        outcome = "limit"
        while len(tried) < SEARCH_MAX_RUNS:
            advised = advised_linking_px(result.qc)
            if (
                advised is None
                or any(abs(advised - done) < 0.05 for done in tried)
                or (len(tried) > 1 and abs(advised - tried[-1]) < SEARCH_MIN_STEP * tried[-1])
            ):
                # No advice, a distance already tried, or advice creeping by
                # under SEARCH_MIN_STEP: the floor follows the steps the gate
                # itself cut, so further runs walk down without passing.
                outcome = "no_distance"
                break
            candidate = run(max_distance_px=float(advised), max_speed_um_min=None)
            tried.append(float(advised))
            reasons.append(_linking_block(candidate))
            if reasons[-1] is None:
                # Passing the linking checks is not enough: a distance that
                # leaves no printable rate keeps the last linking verdict.
                if _printed_median(candidate) is not None:
                    result = candidate
                    outcome = "passed"
                else:
                    outcome = "no_rate"
                break
            result = candidate
    qc = result.qc
    chosen = _finite(qc.get("linking_distance_px"))
    if automatic:
        qc["linking_search"] = {
            "criterion": _SEARCH_CRITERION,
            "max_runs": SEARCH_MAX_RUNS,
            "tried_px": tried,
            "blocking_reason_by_run": reasons,
            "first_reason": reasons[0],
            "chosen_px": chosen,
            "outcome": outcome,
        }
        if isinstance(result.params.get("link"), dict):
            result.params["link"]["settled_by_search"] = outcome == "passed" and len(tried) > 1

    sensitivity: dict[str, Any] = {"linking": None, "threshold": None}
    if chosen is not None and chosen > 0 and _printed_median(result) is not None:
        distances, medians = [], []
        search_start = None
        if first is not result:
            # The distance the search moved away from: narrowing can drop a
            # fast population and leave slow comets that pass every check, so
            # the rate there stays in the range whatever its status. It is
            # kept apart: it is not another setting that gives a rate.
            summary = first.summary if isinstance(first.summary, Mapping) else {}
            value = summary.get("growth_rate_um_min")
            median = _finite(value.get("median")) if isinstance(value, Mapping) else None
            if median is not None and first_gate is not None:
                search_start = {"distance_px": first_gate, "median_um_min": median}
        factors = list(SENSITIVITY_LINKING_FACTORS)

        def relink(factor: float) -> None:
            distance = round(chosen * factor, 2)
            try:
                median = _printed_median(run(max_distance_px=distance, max_speed_um_min=None))
            except (ValueError, RuntimeError, MemoryError):
                # A re-run that cannot complete measures nothing; the
                # dependence stays unmeasured, never zero.
                median = None
            if median is not None:
                distances.append(distance)
                medians.append(median)

        for factor in SENSITIVITY_LINKING_FACTORS:
            relink(factor)
        if not medians:
            factors.extend(SENSITIVITY_ADDED_FACTORS)
            for factor in SENSITIVITY_ADDED_FACTORS:
                relink(factor)
        sensitivity["linking"] = {
            "factors": factors,
            "distances_px": distances,
            "medians_um_min": medians,
            "search_start": search_start,
        }
        external = kwargs.get("detections") is not None
        fired = any(
            getattr(flag, "code", None) == "detection_count_threshold_dependent"
            for flag in result.flags
        )
        if fired and not external:
            detect = result.params.get("detect") or {}
            fixed = {**kwargs, "max_distance_px": chosen, "max_speed_um_min": None}
            for key in ("sigma_px", "min_separation_px", "edge_margin_px"):
                if fixed.get(key) is None and detect.get(key) is not None:
                    fixed[key] = detect[key]
            thresholds, medians, tried = [], [], []
            for threshold in _threshold_choices(result):
                tried.append(threshold)
                try:
                    rerun = _rerun(track, path_or_movie, **{**fixed, "threshold_snr": threshold},
                                  _settings_search=False, _detection_cache={})
                    median = _printed_median(rerun)
                except (ValueError, RuntimeError, MemoryError):
                    median = None
                if median is not None:
                    thresholds.append(threshold)
                    medians.append(median)
            sensitivity["threshold"] = {
                "tried_snr": tried,
                "reference_snr": _finite(detect.get("threshold_snr")),
                "thresholds_snr": thresholds,
                "linking_distance_px": chosen,
                "medians_um_min": medians,
            }
    qc["growth_sensitivity"] = sensitivity
    _refresh_trust(result)
    return result

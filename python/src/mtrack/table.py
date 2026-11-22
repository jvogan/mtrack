"""Trust-qualified movie statistics and Prism/Excel column tables.

Segments describe each movie; group uncertainty uses one median per movie.
No per-segment SEM or confidence interval is computed. A comparison of groups
states its unit: movies, or experiments when each movie's experiment (date) is
given or read from its file name (docs/SCIENCE.md §5.4). Every figure the table
computes is rounded to six decimals, the precision of a saved result.
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import math
import os
import re
import textwrap
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
from scipy.stats import t

from .io import (_MAX_JSON_NODES, _atomic_write_bytes, _document_result_identity,
                 _output_transaction, read_result, result_to_dict)
from .dynamics import mark_growth_rate_segments
from .trust import trust_for_result
from .types import MAX_ROI_VERTICES, Calibration, Result, SourceMeta

__all__ = ["stats_table", "write_table", "write_plot", "format_table"]

SCHEMA = "mtrack.table.v1"
_PRINTABLE = {"usable", "usable_with_caveats"}
_GROWTH_COLUMNS = (
    "n_segments", "growth_median_um_min", "growth_q1_um_min", "growth_q3_um_min",
    "growth_mean_um_min", "growth_sd_um_min", "growth_min_um_min", "growth_max_um_min",
)
_BASE_COLUMNS = (
    "label", "source_file", "marker_mode", "pixel_size_um", "frame_interval_s",
    "n_tracks", "growth_rate_status", "growth_rate_reason", *_GROWTH_COLUMNS,
    "event_rates_status", "event_rates_reason",
)
# No SEM column: a comparison states its interval at its own unit (docs/SCIENCE.md §5.4).
_GROUP_COLUMNS = ("group", "n", "n_movies", "mean_um_min", "sd_um_min",
                  "ci95_low_um_min", "ci95_high_um_min")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_LABEL_WIDTH = 24
_ANALYSIS_COLUMNS = (
    "detector_method", "threshold_snr", "threshold_snr_source", "linking_distance_px",
    "min_track_length_frames", "n_frames", "frames_analysed", "z_reduction", "channel",
    "fraction_of_field", "curation_n_operations", "n_tracks_unreviewed",
    "n_tracks_verified", "n_tracks_rejected", "linking_distance_source", "max_speed_um_min",
)
_SETTING_COLUMNS = ("detector_method", "min_track_length_frames")


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, (bool, np.bool_)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _six(value: Any) -> float | None:
    """Round to six decimals, so no figure carries float noise."""
    return None if value is None else round(float(value), 6)


def _names(values: Sequence[str] | None, n: int, option: str) -> list[str] | None:
    if values is None:
        return None
    if isinstance(values, (str, bytes)) or len(values) != n:
        raise ValueError(f"{option} must be given once per result ({n})")
    if any(not isinstance(value, str) or not value.strip() or
           any(ord(char) < 32 or ord(char) == 127 for char in value) for value in values):
        raise ValueError(f"{option} names must be nonempty text without control characters")
    return list(values)


def _read(value: Any) -> tuple[Any, dict[str, Any], list[dict[str, Any]], str | None]:
    path = Path(value).expanduser() if isinstance(value, (str, os.PathLike)) else None
    result = read_result(path) if path is not None else value
    if isinstance(result, Result):
        segments = result.segments
        # If the result lacks per-segment flags, derive them with
        # the summary's own rule, never a copy of it.
        if segments is not None and "counts_for_growth_rate" not in segments.columns:
            segments = segments.copy()
            mark_growth_rate_segments(segments, result.points, result.summary)
        if "status" in result.track_stats:
            rejected = result.track_stats.loc[result.track_stats["status"] == "rejected", "track_id"]
            segments = segments[~segments["track_id"].isin(rejected)]
        return (result, result.source.to_dict(result.calib),
                segments.to_dict(orient="records"), str(path) if path else None)
    if not isinstance(result, Mapping):
        raise ValueError("each result must be a Result, result document, or result path")
    source = dict(result.get("source") or {})
    qc = result.get("qc") or {}
    # trust_for_result is object-based. Preserve the document's recorded inputs
    # to that helper, including both calibration axes, without recomputing trust.
    calib = SimpleNamespace(
        pixel_size_um=source.get("pixel_size_um"),
        frame_interval_s=source.get("frame_interval_s"),
        source=source.get("calibration_source", "assumed"),
        pixel_size_source=source.get("pixel_size_calibration_source"),
        frame_interval_source=source.get("frame_interval_calibration_source"),
    )
    adapted = SimpleNamespace(qc=qc, summary=result.get("summary") or {},
                              flags=qc.get("flags") or [], calib=calib,
                              source=SimpleNamespace(**source), params=result.get("params") or {})
    segments = result.get("segments")
    if segments is None:
        segments = [segment for track in result.get("tracks") or [] if track.get("status") != "rejected"
                    for segment in track.get("segments") or []]
        # A document without per-segment flags gets them from
        # the summary's own rule, applied to its tracks' real detections.
        if any(segment.get("kind") == "growth" and "counts_for_growth_rate" not in segment
               for segment in segments):
            import pandas as pd  # noqa: PLC0415 - only for documents that predate the flag

            kept = [track for track in result.get("tracks") or [] if track.get("status") != "rejected"]
            frame = pd.DataFrame([dict(segment, track_id=track.get("id")) for track in kept
                                  for segment in track.get("segments") or []])
            points = pd.DataFrame([{"track_id": track.get("id"), "frame": point.get("frame"),
                                    "gap": bool(point.get("gap", False))}
                                   for track in kept for point in track.get("points") or []])
            framed = {"kind", "start_frame", "end_frame"} <= set(frame.columns) and not (
                frame[["start_frame", "end_frame"]].isna().any().any())
            if framed and mark_growth_rate_segments(frame, points, result.get("summary") or {}):
                segments = frame.drop(columns=["track_id"]).to_dict(orient="records")
    return adapted, source, list(segments), None


def _stored_stats(stored: Any, n: int) -> dict[str, float | None] | None:
    """The stored summary's five statistics, when it describes these ``n`` segments."""
    if not isinstance(stored, Mapping) or isinstance(stored.get("n"), bool) or stored.get("n") != n:
        return None
    iqr = stored.get("iqr")
    if not isinstance(iqr, (list, tuple)) or len(iqr) != 2:
        return None
    values = [_finite(stored.get("median")), _finite(iqr[0]), _finite(iqr[1]),
              _finite(stored.get("mean")), _finite(stored.get("sd"))]
    if any(value is None for value in values[:4]) or (n > 1 and values[4] is None):
        return None
    return dict(zip(_GROWTH_COLUMNS[1:6], values))


def _growth_stats(rates: list[float], stored: Any = None) -> dict[str, Any]:
    """Statistics of the kept growth segments.

    A saved result rounds its segments to six decimals after its summary was
    computed, so a median or quartile recomputed from them can land one digit
    from the summary. The stored summary is therefore used whenever it counts
    the same segments the table keeps; otherwise the figures are computed and
    rounded to six decimals. Minimum and maximum are always the data's own
    values, rounded the same way.
    """
    if not rates:
        return dict.fromkeys(_GROWTH_COLUMNS, None) | {"n_segments": 0}
    v = np.asarray(rates, dtype=float)
    stats = dict(zip(_GROWTH_COLUMNS, (
        len(rates), *map(_six, (np.median(v), np.percentile(v, 25), np.percentile(v, 75), v.mean(),
                                v.std(ddof=1) if len(v) > 1 else None, v.min(), v.max())),
    )))
    stats.update(_stored_stats(stored, len(rates)) or {})
    return stats


def _estimates(summary: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """Operational names keep comet disappearances distinct from catastrophes."""
    per_min = summary.get("catastrophe_freq_per_min") or {}
    per_um = summary.get("catastrophe_freq_per_um") or {}
    out: dict[str, Any] = {}
    if mode == "comet":
        for unit, block in (("per_min", per_min), ("per_um", per_um)):
            if block:
                out[f"comet_disappearance_{unit}"] = _finite(
                    block.get("unexplained_termination_rate", block.get("upper")))
                out[f"comet_backgap_reappearance_{unit}"] = _finite(
                    block.get("backgap_linked_reappearance_rate", block.get("lower")))
        if per_min:
            out["comet_disappearance_excluding_border_per_min"] = _finite(
                per_min.get("excluding_border_terminations"))
    elif mode == "labelled_tip":
        if per_min:
            out["catastrophe_per_min"] = _finite(per_min.get("point"))
        if per_um:
            out["catastrophe_per_um"] = _finite(per_um.get("upper"))
        if "rescue_freq_per_min" in summary:
            out["rescue_per_min"] = _finite(summary["rescue_freq_per_min"])
    return out


def _reasons(quantity: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    """The trust block's reason entries; anything that is not a mapping is dropped."""
    entries = quantity.get(key)
    if not isinstance(entries, (list, tuple)):
        return []
    return [entry for entry in entries if isinstance(entry, Mapping)]


def _codes(quantity: Mapping[str, Any], key: str) -> list[str]:
    return [entry["code"] for entry in _reasons(quantity, key) if isinstance(entry.get("code"), str)]


def _default_label(source_file: Any, path: str | None) -> str:
    """Source filename stem; else the result path's stem, or its folder for ``result.json``."""
    if source_file:
        return Path(str(source_file)).stem or "movie"
    if path:
        stem = Path(path).stem
        if stem == "result":
            return Path(os.path.abspath(path)).parent.name or stem
        return stem or "movie"
    return "movie"


def _frame_count(value: Any, name: str) -> int:
    """A recorded frame count, refused above what an explicit index list can hold."""
    count = int(value or 0)
    if count > _MAX_JSON_NODES:
        raise ValueError(f"{name} is {count}, above the {_MAX_JSON_NODES} frames a result can record.")
    return count


def _canonical_frames(indices: tuple[int, ...]) -> range | tuple[int, ...]:
    """Regular selections share range equality and hashing, including legacy ones."""
    if not indices:
        return range(0)
    step = indices[1] - indices[0] if len(indices) > 1 else 1
    if step and all(value == indices[0] + step * i for i, value in enumerate(indices)):
        return range(indices[0], indices[-1] + step, step)
    return indices


def _source_frames(source: Mapping[str, Any], params: Mapping[str, Any]) -> range | tuple[int, ...]:
    """Canonical source indices, including legacy windows without explicit indices."""
    load = params.get("load") or {}
    indices = load.get("source_frame_indices")
    if indices is not None:
        return _canonical_frames(tuple(int(index) for index in indices))
    n = _frame_count(source.get("n_frames"), "source.n_frames")
    window = load.get("frame_range")
    if window is None:
        return range(n)
    start, stop, step = [*window, *([None] * (3 - len(window)))]
    step = 1 if step is None else int(step)
    # A selected result's n_frames is not the source movie's frame count.
    total = load.get("source_n_frames")
    if total is not None:
        return range(_frame_count(total, "params.load.source_n_frames"))[slice(start, stop, step)]
    start = 0 if start is None else int(start)
    return range(start, start + step * n, step)


def _content_identity(result: Any, value: Any) -> str:
    """Apply the reader's optional source defaults to every input representation."""
    document = (result_to_dict(result, include_detections=False) if isinstance(result, Result)
                else dict(value))
    source = document["source"]
    calib = Calibration(
        pixel_size_um=source.get("pixel_size_um", 0.1),
        frame_interval_s=source.get("frame_interval_s", 1.0),
        source=source.get("calibration_source", "assumed"),
        pixel_size_source=source.get("pixel_size_calibration_source"),
        frame_interval_source=source.get("frame_interval_calibration_source"),
    )
    defaults = SourceMeta().to_dict(calib)
    document["source"] = defaults | source | {
        "path": None,
        "pixel_size_calibration_source": calib.pixel_size_source,
        "frame_interval_calibration_source": calib.frame_interval_source,
    }
    return _document_result_identity(document)


def _region_identity(params: Mapping[str, Any]) -> tuple:
    """Region geometry only: detector counts and boundary-QC settings are not selections."""
    polygons = (params.get("roi") or {}).get("polygons_yx") or []
    canonical = []
    for polygon in polygons:
        points = tuple(tuple(float(coordinate) for coordinate in point) for point in polygon)
        if len(points) > 1 and points[0] == points[-1]:
            points = points[:-1]
        if len(points) > MAX_ROI_VERTICES:
            raise ValueError(f"A recorded region has {len(points)} vertices; tracking accepts at most {MAX_ROI_VERTICES}.")
        # A point on the straight segment between its neighbours adds no area.
        # Exact collinearity preserves real bends, however small they are.
        while len(points) > 3:
            kept = []
            for i, b in enumerate(points):
                a, c = points[i - 1], points[(i + 1) % len(points)]
                cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
                between = (b[0] - a[0]) * (b[0] - c[0]) + (b[1] - a[1]) * (b[1] - c[1])
                if cross != 0 or between > 0:
                    kept.append(b)
            if len(kept) == len(points):
                break
            points = tuple(kept)
        # Vertex starting point and winding do not change the selected pixels.
        # A generator: only one rotation is held at a time.
        rotations = (order[i:] + order[:i] for order in (points, points[::-1])
                     for i in range(len(order)))
        canonical.append(min(rotations, default=()))
    return tuple(sorted(canonical))


def _acquisition_identity(source: Mapping[str, Any], params: Mapping[str, Any]) -> tuple | None:
    checksum = source.get("sha256")
    if not checksum:
        return None  # Legacy results still get the content-identity check below.
    load = params.get("load") or {}
    z = source.get("z_reduction")
    if z is None:
        z = load.get("z_reduction")
    if load.get("source_z_index") is not None:
        z = int(load["source_z_index"])
    # Every image of a multi-image microscope file shares the file's sha256.
    image = (load.get("series") or {}).get("index") if isinstance(load.get("series"), Mapping) else None
    return (str(checksum).lower(), z,
            source.get("channel", load.get("channel", 0)), _source_frames(source, params),
            _region_identity(params), image)


def _analysis_settings(result: Any, source: Mapping[str, Any], value: Any) -> dict[str, Any]:
    params = result.params
    detect, link = params.get("detect") or {}, params.get("link") or {}
    origin = detect.get("threshold_snr_source")
    origin = {"suggested": "measured", "detector_default": "default"}.get(origin, origin)
    if origin not in {"measured", "user", "default"}:
        origin = None  # Older results do not establish who selected a threshold.
    gate_source = link.get("gate_source")
    gate_origin = ({"user": "user", "max_speed_um_min": "user", "auto": "measured",
                    "nearest_neighbour_percentile": "measured", "clamped_to_biology": "measured", "floor_exceeds_biology": "measured"}
                   .get(gate_source))
    if gate_origin == "measured" and (link.get("gate_diagnostics") or {}).get("reason"):
        gate_origin = "default"  # No consecutive detections: the automatic floor, not a measurement.
    # mtrack's own linking search reruns the movie at the distance it advises,
    # which stores gate_source "user" although no user chose it. The search
    # runs only when the user gave no distance and no speed limit.
    searched = (getattr(result, "qc", None) or {}).get("linking_search")
    if gate_source == "user" and (link.get("settled_by_search") or isinstance(searched, Mapping)):
        gate_origin = "measured"
    indices = _source_frames(source, params)
    step = indices[1] - indices[0] if len(indices) > 1 else 1
    regular = bool(indices) and (isinstance(indices, range) or
                                 all(b - a == step for a, b in zip(indices, indices[1:])))
    frames = (f"{indices[0]}:{indices[-1] + step}:{step}" if regular else
              json.dumps([] if not indices else indices, separators=(",", ":")))
    tracks = (result.track_stats.to_dict("records") if isinstance(result, Result)
              else value.get("tracks") or [])
    statuses = [track.get("status") or "unreviewed" for track in tracks]
    region = result.summary.get("analysis_region") or {}
    fraction = region.get("fraction_of_field")
    if fraction is None and not params.get("roi"):
        fraction = 1.0
    return dict(zip(_ANALYSIS_COLUMNS, (
        detect.get("method", (params.get("measurement_contract") or {}).get("detector_method")),
        detect.get("threshold_snr"), origin,
        link.get("linking_distance_px", link.get("max_distance_px")),
        link.get("min_track_length_frames", result.summary.get("min_track_length_frames")),
        source.get("n_frames"), frames,
        source.get("z_reduction") if source.get("z_reduction") is not None
        else (params.get("load") or {}).get("z_reduction"), source.get("channel"),
        fraction, (params.get("curation") or {}).get("n_operations", 0),
        statuses.count("unreviewed"), statuses.count("verified"), statuses.count("rejected"),
        gate_origin, link.get("max_speed_um_min") if gate_source == "max_speed_um_min" else None,
    )))


def stats_table(results: Sequence[Any], labels: Sequence[str] | None = None,
                groups: Sequence[str] | None = None,
                replicates: Sequence[str] | Mapping[str, str] | None = None,
                read: list[Any] | None = None) -> dict[str, Any]:
    """Build a JSON-safe table from Results, document dicts, or result paths.

    ``read``, a list, receives each result as read, so a caller need not read the files again.

    Missing/blocked measurements are null and have no raw-value column. Names
    are unique in input order (``_2``, ``_3``, ...); ``label_changes`` records
    renames. Group SD is sample SD; SEM and Student's t interval need n >= 2.
    A group reports ``n_movies`` given and ``n`` used. Giving one movie twice
    raises ``ValueError``. ``replicates`` names each movie's experiment (for
    example its imaging date), as a list in input order or a mapping from movie
    name to experiment (:func:`read_experiments_csv`); without it a date in
    every file name is used.
    With two or more groups, ``comparisons`` sets each group against the first.
    """
    if isinstance(results, (str, bytes, Mapping)) or not results:
        raise ValueError("results must be a nonempty list of tracking results")
    labels = _names(labels, len(results), "--label")
    groups = _names(groups, len(results), "--group")
    by_name = dict(replicates) if isinstance(replicates, Mapping) else None
    replicates = None if by_name is not None else _names(replicates, len(results), "--replicate")
    names_of: list[set[str]] = []
    movies: list[dict[str, Any]] = []
    columns: dict[str, list[float]] = {}
    changes: list[dict[str, Any]] = []
    used: set[str] = set()
    identities: dict[Any, tuple[int, str | None]] = {}
    acquisitions: dict[Any, tuple[int, str | None]] = {}
    for index, value in enumerate(results):
        result, source, segments, path = _read(value)
        if read is not None:
            read.append(result)
        identity = _content_identity(result, value)
        acquisition = _acquisition_identity(source, result.params)
        for key, seen in ((identity, identities), (acquisition, acquisitions)):
            if key is None:
                continue
            if key in seen:
                first, first_path = seen[key]
                named = [f"{number + 1}" + (f" ({where})" if where else "")
                         for number, where in ((first, first_path), (index, path))]
                raise ValueError(f"Inputs {named[0]} and {named[1]} are the same movie. "
                                 "Remove one of them.")
            seen[key] = (index, path)
        source_file = source.get("filename") or source.get("path")
        names_of.append(_movie_names(source_file, path, value))
        original = labels[index] if labels else _default_label(source_file, path)
        label, suffix = original, 2
        while label in used:
            label = f"{original}_{suffix}"
            suffix += 1
        used.add(label)
        if label != original:
            changes.append({"input_index": index, "original": original, "label": label})
        trust = trust_for_result(result)
        growth, events = trust["growth_rate"], trust["event_rates"]
        summary, params = result.summary, result.params
        mode = (params.get("measurement_contract") or {}).get("marker_mode")
        if mode is None:
            comet = (params.get("dynamics") or summary.get("dynamics") or {}).get("comet_mode")
            mode = "comet" if comet is True else "labelled_tip" if comet is False else "unknown"
        growth_codes, event_codes = _codes(growth, "blocking"), _codes(events, "blocking")
        movie = {
            "label": label, "source_file": source_file, "marker_mode": mode,
            "pixel_size_um": _finite(source.get("pixel_size_um")),
            "frame_interval_s": _finite(source.get("frame_interval_s")),
            "n_tracks": summary.get("n_tracks_analysed", summary.get("n_tracks")),
            "growth_rate_status": growth["status"],
            "growth_rate_reason": growth_codes[0] if growth_codes else None,
            **dict.fromkeys(_GROWTH_COLUMNS), "event_rates_status": events["status"],
            "event_rates_reason": event_codes[0] if event_codes else None,
        }
        if movie["n_tracks"] is not None:
            movie["n_tracks"] = int(movie["n_tracks"])
        if growth["status"] in _PRINTABLE:
            rates = [number for segment in segments if segment.get("kind") == "growth"
                     # The summary's population, read from its flag.
                     if segment.get("counts_for_growth_rate", True) not in (False, 0)
                     if (number := _finite(segment.get("speed_um_min"))) is not None]
            movie.update(_growth_stats(rates, summary.get("growth_rate_um_min")))
            # Tracks holding the counted segments, from the segments
            # when they carry track ids, else from the summary that counted them.
            stored = summary.get("growth_rate_um_min")
            stored = stored if isinstance(stored, Mapping) else {}
            holders = {segment.get("track_id") for segment in segments if segment.get("kind") == "growth"
                       and segment.get("counts_for_growth_rate", True) not in (False, 0)
                       and _finite(segment.get("speed_um_min")) is not None}
            movie["n_growth_tracks"] = (len(holders) if None not in holders else
                                        stored.get("n_tracks_contributing")
                                        if stored.get("n") == len(rates) else None)
            columns[label] = rates
        estimates = _estimates(summary, mode)
        movie.update(estimates if events["status"] in _PRINTABLE else dict.fromkeys(estimates))
        if "dynamicity_um_min" in summary:
            movie["dynamicity_um_min"] = (_finite(summary["dynamicity_um_min"])
                                         if growth["status"] in _PRINTABLE else None)
        percent = summary.get("percent_time") or {}
        for phase in ("growth", "pause", "shrink"):
            if phase in percent:
                movie[f"percent_time_{phase}_pct"] = (_finite(percent[phase])
                                                     if events["status"] in _PRINTABLE else None)
        for start, row in (summary.get("transition_counts") or {}).items():
            for end, count in row.items():
                movie[f"transitions_{start}_to_{end}"] = (int(count)
                                                        if events["status"] in _PRINTABLE else None)
        movie["caveats"] = ";".join(dict.fromkeys(
            code for quantity in (growth, events) for code in _codes(quantity, "caveats")))
        movie["flags"] = ";".join(dict.fromkeys(
            code for flag in result.flags
            if isinstance(code := flag.get("code") if isinstance(flag, Mapping)
                          else getattr(flag, "code", None), str)))
        if groups is not None:
            movie["group"] = groups[index]
        movie.update(_analysis_settings(result, source, value))
        movies.append(movie)
    if by_name is not None:  # checked with or without groups
        replicates = _experiments_by_name(by_name, movies, names_of)
    document = {"schema": SCHEMA, "movies": movies, "growth_rate_columns": columns,
                "label_changes": changes}
    if groups is not None:
        document["groups"] = []
        for name in dict.fromkeys(groups):
            members = [movie for movie in movies if movie["group"] == name]
            included = [movie for movie in members if movie["growth_median_um_min"] is not None]
            medians = [movie["growth_median_um_min"] for movie in included]
            n = len(medians)
            mean = float(np.mean(medians)) if n else None
            sd = float(np.std(medians, ddof=1)) if n >= 2 else None
            sem = sd / math.sqrt(n) if n >= 2 else None
            half = float(t.ppf(0.975, n - 1)) * sem if n >= 2 else None
            document["groups"].append({
                "group": name, "movie_labels": [movie["label"] for movie in included],
                "medians_um_min": medians, "n": n, "n_movies": len(members),
                "mean_um_min": _six(mean), "sd_um_min": _six(sd), "sem_um_min": _six(sem),
                "ci95_um_min": [_six(mean - half), _six(mean + half)] if n >= 2 else None,
            })
        document.update(_comparisons(movies, document["groups"], replicates))
    return document


# Bias of a movie's growth median against its per-frame step (speed × frame interval /
# pixel size), from 160 simulated movies (2026-11-16): −0.89% per px of step, SE 0.09, over
# 2.0 to 9.3 px per frame.
_STEP_BIAS_PCT_PER_PX = -0.89
_STEP_BIAS_SE_PCT_PER_PX = 0.09
_STEP_BIAS_RANGE_PX = (2.0, 9.3)
#: Settings that change what the estimator reads, with the name a reply uses.
_ACQUISITION_SETTINGS = (
    ("frame_interval_s", "frame interval", " s"), ("pixel_size_um", "pixel size", " µm"),
    ("z_reduction", "z reduction", ""), ("marker_mode", "marker mode", ""),
    ("detector_method", "detector", ""), ("min_track_length_frames", "minimum track length", " frames"),
)
#: User-chosen settings, compared only when every movie's value was chosen by the user;
#: measured values differ per movie by design and are listed in the table's notices.
_CHOSEN_SETTINGS = (("threshold_snr", "threshold_snr_source", "detection threshold", ""),
                    ("linking_distance_px", "linking_distance_source", "linking distance", " px"))
_DATE_TOKEN = re.compile(r"(?<!\d)(\d{8}|\d{6})(?!\d)")
#: Experiments each group needs before a p-value. At 2, a paired t has 1 df and a Welch t
#: about 2, and dates in file names cannot show that two days are two cultures.
_MIN_EXPERIMENTS_FOR_P = 3
_FROM_FILE_NAMES = "Experiments taken from the dates in the file names."
_FROM_GIVEN = "Experiments as given, one per movie."


def _name_date(name: Any) -> str | None:
    """The one imaging date (YYMMDD or YYYYMMDD, 2005 or later) in a file name, as YYYY-MM-DD."""
    found = set()
    for token in _DATE_TOKEN.findall(Path(str(name or "")).name):
        text = token if len(token) == 8 else f"20{token}"
        try:
            day = datetime.date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            continue
        if 2005 <= day.year <= datetime.date.today().year:
            found.add(day.isoformat())
    return found.pop() if len(found) == 1 else None


def _experiment_names(names: Iterable[str]) -> list[str]:
    """Experiment names as one culture each: spaces trimmed and collapsed, case ignored.

    "culture A", "culture A " and "Culture A" are one experiment, spelled as
    it was first given; counted as three, they would bring back a p-value.
    """
    first: dict[str, str] = {}
    return [first.setdefault(text.lower(), text) for text in (" ".join(str(name).split()) for name in names)]


def _movie_names(source_file: Any, path: str | None, value: Any) -> set[str]:
    """The names a movie goes by in an experiments CSV: file names with and without extensions."""
    names: set[str] = set()
    for item in (source_file, path, value if isinstance(value, (str, os.PathLike)) else None):
        if item is None:
            continue
        text = os.fspath(item)
        base = Path(text).name
        names.update({text, base, base.split(".")[0]})
    return {name for name in names if name}


def read_experiments_csv(path: str | os.PathLike[str]) -> dict[str, str]:
    """Movie name to experiment, from a CSV with the columns ``movie`` and ``experiment``.

    A movie is its file name, with or without extensions, or its label. The
    experiment is the independent culture or animal it came from.
    """
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = {(name or "").strip().lower(): name for name in reader.fieldnames or []}
        if "movie" not in columns or "experiment" not in columns:
            raise ValueError(f"{path}: the experiments CSV needs the columns movie and experiment.")
        mapping: dict[str, str] = {}
        for line, row in enumerate(reader, start=2):
            movie = (row.get(columns["movie"]) or "").strip()
            experiment = " ".join((row.get(columns["experiment"]) or "").split())
            if not movie and not experiment:
                continue
            if not movie or not experiment or any(ord(c) < 32 or ord(c) == 127 for c in movie + experiment):
                raise ValueError(f"{path} line {line}: give a movie and its experiment, as plain text.")
            if mapping.get(movie, experiment).lower() != experiment.lower():
                raise ValueError(f"{path}: {movie} is given two experiments, {mapping[movie]} and {experiment}.")
            mapping.setdefault(movie, experiment)
    if not mapping:
        raise ValueError(f"{path}: the experiments CSV names no movie.")
    return mapping


def _experiments_by_name(by_name: Mapping[str, str], movies: list[dict[str, Any]],
                         names_of: list[set[str]]) -> list[str]:
    """Each movie's experiment from a name mapping; every movie must match one experiment.

    A name that matches more than one movie (two movies called control.tif in
    different folders) is refused: it would give both movies one experiment.
    """
    if not by_name or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip()
                          for k, v in by_name.items()):
        raise ValueError("experiments must map each movie name to a nonempty experiment name")
    experiment_of = dict(zip(by_name, _experiment_names(by_name.values())))
    known = [names | {movie["label"]} for movie, names in zip(movies, names_of)]
    for name in by_name:
        holders = [movie["label"] for movie, names in zip(movies, known) if name in names]
        if len(holders) > 1:
            raise ValueError(f"{name} names more than one movie ({', '.join(holders)}): "
                             "name each movie by its path.")
    out, missing = [], []
    for movie, names in zip(movies, known):
        found = {experiment_of[name] for name in names if name in by_name}
        if len(found) > 1:
            raise ValueError(f"{movie['label']} matches more than one experiment ({', '.join(sorted(found))}).")
        if not found:
            missing.append(movie["label"])
        else:
            out.append(found.pop())
    if missing:
        raise ValueError(f"No experiment given for {', '.join(missing)}: add a row for each movie.")
    return out


def _replicate_labels(movies: list[dict[str, Any]], given: list[str] | None) -> tuple[list[str | None], str | None]:
    """Each movie's experiment: given, else a date read from every file name, else unknown."""
    if given is not None:
        return _experiment_names(given), "given"
    dates = [_name_date(movie.get("source_file") or movie["label"]) for movie in movies]
    return (dates, "file_name_date") if all(dates) else ([None] * len(movies), None)


def _interval(estimate: float, se: float, df: float) -> list[float]:
    half = float(t.ppf(0.975, df)) * se
    return [estimate - half, estimate + half]


def _welch(reference: list[float], other: list[float]) -> tuple[float, float, float]:
    """Difference of means (other - reference), its Welch SE and Satterthwaite df."""
    va = float(np.var(reference, ddof=1)) / len(reference)
    vb = float(np.var(other, ddof=1)) / len(other)
    se = math.sqrt(va + vb)
    df = ((va + vb) ** 2 / (va ** 2 / (len(reference) - 1) + vb ** 2 / (len(other) - 1))
          if va + vb > 0 else len(reference) + len(other) - 2)
    return float(np.mean(other) - np.mean(reference)), se, df


def _setting_values(members: list[dict[str, Any]], key: str) -> list[Any]:
    return sorted({movie.get(key) for movie in members}, key=lambda value: (value is None, str(value)))


def _shown(values: list[Any], unit: str) -> str:
    return " and ".join("unknown" if value is None else f"{value:g}{unit}" if isinstance(value, float)
                        else f"{value}{unit}" for value in values)


def _steps(members: list[dict[str, Any]], speed: float) -> list[float] | None:
    """Per-frame step in px of each movie at one common speed, or None if uncalibrated."""
    steps = []
    for movie in members:
        dt, px = _finite(movie.get("frame_interval_s")), _finite(movie.get("pixel_size_um"))
        if not dt or not px:
            return None
        steps.append(speed * dt / 60.0 / px)
    return steps


def _weighted_step(members: list[dict[str, Any]], speed: float, replicates: list[Any] | None) -> float | None:
    """Mean step of the group as the comparison weighs it: per movie, or per experiment mean."""
    steps = _steps(members, speed)
    if not steps:
        return None
    if replicates is None:
        return float(np.mean(steps))
    means = [np.mean([step for step, rep in zip(steps, replicates) if rep == key]) for key in sorted(set(replicates))]
    return float(np.mean(means))


def _acquisition(reference: list[dict[str, Any]], other: list[dict[str, Any]], names: tuple[str, str],
                 speed: float | None, replicates: tuple[list[Any], list[Any]] | None = None) -> dict[str, Any]:
    """Settings that differ between or within the two groups, and the step-bias artefact."""
    between, within, unmeasured = [], [], []
    for key, words, unit in _ACQUISITION_SETTINGS:
        a, b = _setting_values(reference, key), _setting_values(other, key)
        if a != b:
            between.append({"setting": key, "reference": a, "group": b,
                            "clause": f"{words} differs between groups ({_shown(b, unit)} against {_shown(a, unit)})"})
        for name, values in zip(names, (a, b)):
            if len(values) > 1:
                within.append({"setting": key, "group": name, "values": values,
                               "clause": f"{words} differs within {name} ({_shown(values, unit)})"})
    for key, origin, words, unit in _CHOSEN_SETTINGS:
        if not all(movie.get(origin) == "user" for movie in reference + other):
            continue
        a, b = _setting_values(reference, key), _setting_values(other, key)
        if a != b:
            between.append({"setting": key, "reference": a, "group": b,
                            "clause": f"{words} differs between groups ({_shown(b, unit)} against {_shown(a, unit)})"})
        for name, values in zip(names, (a, b)):
            if len(values) > 1:
                within.append({"setting": key, "group": name, "values": values,
                               "clause": f"{words} differs within {name} ({_shown(values, unit)})"})
    timing = {"frame_interval_s", "pixel_size_um"}
    for entry in between + within:
        if entry["setting"] not in timing and entry["setting"] not in unmeasured:
            unmeasured.append(entry["setting"])
    artefact = None
    if speed is not None and any(entry["setting"] in timing for entry in between + within):
        steps_a, steps_b = _steps(reference, speed), _steps(other, speed)
        if steps_a and steps_b:
            weights = replicates or (None, None)
            mean_a = _weighted_step(reference, speed, weights[0])
            mean_b = _weighted_step(other, speed, weights[1])
            delta = float(mean_b - mean_a)
            low, high = min(steps_a + steps_b), max(steps_a + steps_b)
            measured = _STEP_BIAS_RANGE_PX[0] - 0.25 <= low and high <= _STEP_BIAS_RANGE_PX[1] + 0.25
            expected = _STEP_BIAS_PCT_PER_PX * delta
            bound = -math.copysign(abs(_STEP_BIAS_PCT_PER_PX) + 2 * _STEP_BIAS_SE_PCT_PER_PX, delta) * abs(delta)
            artefact = {
                "step_px": [_six(mean_a), _six(mean_b)],
                "step_range_px": [_six(low), _six(high)],
                "measured_range": measured,
                "expected_pct": _six(expected) if measured else None,
                "bound_pct": _six(bound) if measured else None,
                "expected_um_min": _six(speed * expected / 100) if measured else None,
                "bound_um_min": _six(speed * bound / 100) if measured else None,
                "within_group_spread_pct": _six((abs(_STEP_BIAS_PCT_PER_PX) + 2 * _STEP_BIAS_SE_PCT_PER_PX)
                                                * (high - low)) if measured and within else None,
            }
            if not measured:
                unmeasured.append("step_px")
    return {"between": between, "within": within, "unmeasured": unmeasured, "step_bias": artefact}


def _counts(n_a: int, n_b: int, unit: str) -> str:
    if n_a == n_b:
        return f"{n_a} {unit[:-1] if n_a == 1 else unit} per group"
    return f"{n_a} and {n_b} {unit}"


def _compare(reference: dict[str, Any], other: dict[str, Any], by_label: dict[str, dict[str, Any]],
             replicate_of: dict[str, str | None], source: str | None) -> dict[str, Any]:
    """One group against the reference: difference, interval at the honest level, and its words."""
    ref_movies = [by_label[label] for label in reference["movie_labels"]]
    grp_movies = [by_label[label] for label in other["movie_labels"]]
    a, b = list(reference["medians_um_min"]), list(other["medians_um_min"])
    reps_a = [replicate_of[label] for label in reference["movie_labels"]]
    reps_b = [replicate_of[label] for label in other["movie_labels"]]
    known = None not in reps_a + reps_b and bool(a) and bool(b)  # no_data below when a group is empty
    set_a, set_b = set(reps_a), set(reps_b)
    if not a or not b:
        design = "no_data"
    elif not known:
        design = "unknown"
    elif len(set_a & set_b) >= 2:
        design = "paired"  # on the experiments that hold both groups
    elif len(set_a) >= 2 and len(set_b) >= 2 and not set_a & set_b:
        design = "independent"
    elif len(set_a | set_b) == 1:
        design = "one_replicate"
    elif len(set_a) == 1 and len(set_b) == 1:
        design = "confounded"
    else:
        design = "too_few_replicates"
    out: dict[str, Any] = {
        "reference": reference["group"], "group": other["group"], "design": design,
        "replicate_source": source, "n_movies": [len(a), len(b)],
        "n_replicates": [len(set_a), len(set_b)] if known else None,
        "unit": "experiments" if design in {"paired", "independent"} else "movies",
        "means_um_min": None, "difference_um_min": None, "difference_pct": None,
        "ci95_um_min": None,
        "df": None, "p_value": None,
    }
    estimate = se = df = base = None
    if design in {"paired", "independent"}:
        means_a = {rep: float(np.mean([v for v, r in zip(a, reps_a) if r == rep])) for rep in sorted(set_a)}
        means_b = {rep: float(np.mean([v for v, r in zip(b, reps_b) if r == rep])) for rep in sorted(set_b)}
        base = float(np.mean(list(means_a.values())))
        if design == "paired":
            shared = sorted(set_a & set_b)
            out["n_replicates"] = [len(shared), len(shared)]
            out["experiments_left_out"] = sorted((set_a | set_b) - set(shared))
            base = float(np.mean([means_a[rep] for rep in shared]))
            diffs = [means_b[rep] - means_a[rep] for rep in shared]
            estimate, df = float(np.mean(diffs)), len(diffs) - 1
            se = float(np.std(diffs, ddof=1)) / math.sqrt(len(diffs))
        else:
            estimate, se, df = _welch(list(means_a.values()), list(means_b.values()))
        out["experiment_means_um_min"] = [{rep: _six(v) for rep, v in means.items()} for means in (means_a, means_b)]
        if se > 0 and min(out["n_replicates"]) >= _MIN_EXPERIMENTS_FOR_P:
            out["p_value"] = _six(2 * float(t.sf(abs(estimate) / se, df)))
    elif len(a) >= 2 and len(b) >= 2:
        estimate, se, df = _welch(a, b)
        base = float(np.mean(a))
    elif a and b:
        estimate, base = float(np.mean(b) - np.mean(a)), float(np.mean(a))
    if estimate is not None:
        out["means_um_min"] = [_six(base), _six(base + estimate)]
        out["difference_um_min"] = _six(estimate)
        out["difference_pct"] = _six(100 * estimate / base) if base else None
    if se is not None:
        low, high = _interval(estimate, se, df)
        out["ci95_um_min"] = [_six(low), _six(high)]
        out["df"] = _six(df)
    # One common speed for both groups, so only acquisition moves the step.
    speed = (float(np.mean(a)) + float(np.mean(b))) / 2 if a and b else None
    by_experiment = (reps_a, reps_b) if design in {"paired", "independent"} else None
    acquisition = (_acquisition(ref_movies, grp_movies, (reference["group"], other["group"]), speed, by_experiment)
                   if a and b else {"between": [], "within": [], "unmeasured": [], "step_bias": None})
    out["acquisition"] = acquisition
    artefact = acquisition["step_bias"]
    interval = out["ci95_um_min"]
    if interval is None:
        verdict = "no_interval"
    elif interval[0] <= 0 <= interval[1]:
        verdict = "includes_zero"
    elif artefact and artefact["bound_um_min"] is not None and (
            interval[0] <= max(0.0, artefact["bound_um_min"]) and interval[1] >= min(0.0, artefact["bound_um_min"])):
        verdict = "within_artefact"
    elif acquisition["unmeasured"]:
        verdict = "settings_differ"
    else:
        verdict = "excludes_zero"
    out["verdict"] = verdict
    out.update(_comparison_words(out, reps_a, reps_b))
    return out


def _comparison_words(row: dict[str, Any], reps_a: list[Any], reps_b: list[Any]) -> dict[str, Any]:
    """Headline (result and interval first), one sentence on what it supports, then cautions."""
    name, reference, (n_a, n_b) = row["group"], row["reference"], row["n_movies"]
    difference, interval, unit = row["difference_um_min"], row["ci95_um_min"], row["unit"]
    if difference is None:
        # No estimate is not "no difference": a reader must not take the groups as equal.
        headline = f"{name} against {reference}: no estimate, since a group has no usable growth rate."
    else:
        pct = f" ({row['difference_pct']:+.1f}%)" if row["difference_pct"] is not None else ""
        if interval is None:
            span = ", no interval from one movie in a group"
        else:
            n_units = row["n_replicates"] if unit == "experiments" else row["n_movies"]
            # Label only: dates read from file names are named as such, so the interval is not
            # read as one over independent experiments. The statistic is the same.
            label = ("imaging dates" if unit == "experiments" and row["replicate_source"] == "file_name_date"
                     else unit)
            named = " from file names" if label == "imaging dates" else ""
            paired = f", paired by {label[:-1]}" if row["design"] == "paired" else ""
            span = (f", 95% CI {interval[0]:+.2f} to {interval[1]:+.2f} µm/min"
                    f" over {_counts(n_units[1], n_units[0], label)}{named}{paired}")
        means = row["means_um_min"]
        headline = (f"{name} {means[1]:.2f} against {reference} {means[0]:.2f} µm/min: "
                    f"{difference:+.2f} µm/min{pct}{span}.")
    # Every count and date names the group first, as the headline does: "taxol ... against DMSO".
    design, movies = row["design"], _counts(n_b, n_a, "movies")
    k_a, k_b = row["n_replicates"] or (0, 0)
    what = "imaging date" if row["replicate_source"] == "file_name_date" else "experiment"
    if design == "one_replicate":
        support = (f"{movies} from one {what} ({reps_a[0]}): an estimate for these movies, "
                   "not yet a replicated result.")
    elif design == "confounded":
        support = (f"{movies}, each group from a different single {what} ({reps_b[0]}, {reps_a[0]}): "
                   "day and condition cannot be separated, so this is not a replicated result.")
    elif design == "too_few_replicates":
        support = (f"{movies} from {k_b} and {k_a} {what}s, too few for an interval over {what}s: "
                   "an estimate for these movies, not yet a replicated result.")
    elif design == "no_data":
        support = "Both groups need a movie with a usable growth rate."
    elif design in {"paired", "independent"} and min(k_a, k_b) < _MIN_EXPERIMENTS_FOR_P:
        support = f"{_counts(k_b, k_a, what + 's')} ({movies}): too few for a test, so no p-value."
    elif design in {"paired", "independent"}:
        support = (f"{_counts(k_b, k_a, what + 's')} ({movies}): the interval is over "
                   f"{what}s, so it speaks for the condition at that n.")
    else:
        support = (f"{movies}, experiments not recorded: an estimate for these movies, not yet a "
                   "replicated result.")
    source_words = {"file_name_date": _FROM_FILE_NAMES, "given": _FROM_GIVEN}.get(row["replicate_source"])
    cautions = [source_words] if source_words and design != "no_data" else []
    if row.get("experiments_left_out"):
        cautions.append(f"{what.capitalize()}s holding only one group ({', '.join(row['experiments_left_out'])}) "
                        "are left out of the paired interval.")
    acquisition, artefact = row["acquisition"], row["acquisition"]["step_bias"]
    for entry in acquisition["between"] + acquisition["within"]:
        clause = entry["clause"]
        if entry["setting"] in {"frame_interval_s", "pixel_size_um"} and artefact:
            if artefact["expected_pct"] is None:
                clause += (f"; the step bias was measured only from {_STEP_BIAS_RANGE_PX[0]:g} to "
                           f"{_STEP_BIAS_RANGE_PX[1]:g} px per frame, so its size here is unknown")
            elif entry in acquisition["between"]:
                clause += (f"; that alone moves the {name} rate about {artefact['expected_pct']:+.1f}% on average "
                           f"({artefact['expected_um_min']:+.2f} µm/min; {artefact['bound_pct']:+.1f}% at the fit's 95% limit)")
            elif artefact["within_group_spread_pct"] is not None:
                clause += f"; its movies' bias differs by up to {artefact['within_group_spread_pct']:.1f}%"
        elif entry["setting"] not in {"frame_interval_s", "pixel_size_um"}:
            clause += "; its effect on the rate was not measured"
        cautions.append(clause[0].upper() + clause[1:] + ".")
    verdict = row["verdict"]
    if verdict == "includes_zero":
        cautions.append("The interval includes no difference.")
    elif verdict == "within_artefact":
        cautions.append("The difference is within the expected acquisition artefact, so it is not shown to be biology.")
    elif verdict == "settings_differ":
        cautions.append("The groups were acquired or analysed differently, so part of the difference may not be biology.")
    text = " ".join([headline, support, *dict.fromkeys(cautions)])
    return {"headline": headline, "support": support, "cautions": list(dict.fromkeys(cautions)), "text": text}


def _comparisons(movies: list[dict[str, Any]], groups: list[dict[str, Any]],
                 given: list[str] | None) -> dict[str, Any]:
    """Each group against the first: the document's ``replicates`` and ``comparisons`` blocks."""
    labels, source = _replicate_labels(movies, given)
    replicate_of = {movie["label"]: replicate for movie, replicate in zip(movies, labels)}
    out: dict[str, Any] = {"replicates": {"source": source, "by_movie": replicate_of if source else {}}}
    if len(groups) >= 2:
        by_label = {movie["label"]: movie for movie in movies}
        out["comparisons"] = [_compare(groups[0], group, by_label, replicate_of, source) for group in groups[1:]]
    return out


def _table_paths(prefix: str | os.PathLike[str], grouped: bool,
                 growth_rates: bool = True) -> list[Path]:
    """CSV paths: ``PREFIX_stats.csv`` and so on, or ``stats.csv`` inside a folder.

    A prefix that ends in a separator, or is ``.`` or ``..``, names a folder.
    """
    text = os.fspath(prefix)
    path = Path(text).expanduser()
    names = ["stats", *(["growth_rates"] if growth_rates else []),
             *(["group_medians", "group_stats"] if grouped else [])]
    if text.endswith(tuple(sep for sep in ("/", os.sep, os.altsep) if sep)) or path.name in {"", ".."}:
        return [path / f"{name}.csv" for name in names]
    return [path.with_name(f"{path.name}_{name}.csv") for name in names]


def _cell(value: Any) -> Any:
    """Keep label text from becoming a spreadsheet formula (as kymograph.py does)."""
    return "'" + value if isinstance(value, str) and value.startswith(_FORMULA_START) else value


def _csv_bytes(rows: Any) -> bytes:
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows([_cell(value) for value in row] for row in rows)
    return stream.getvalue().encode("utf-8")


def _column_bytes(columns: Mapping[str, list[float]]) -> bytes:
    return _csv_bytes([[f"{name} (µm/min)" for name in columns],
                       *zip_longest(*columns.values(), fillvalue="")])


def write_table(document: dict[str, Any], prefix: str | os.PathLike[str], *,
                plot: str | os.PathLike[str] | None = None) -> list[Path]:
    """Atomically write the movie CSVs, and two group CSVs when grouped.

    ``growth_rates`` is skipped when no movie has a usable growth rate.
    """
    movies = document["movies"]
    extras = dict.fromkeys(key for movie in movies for key in movie
                           if key not in {*_BASE_COLUMNS, *_ANALYSIS_COLUMNS, "caveats", "flags", "group"})
    fields = [*_BASE_COLUMNS, *extras, "caveats", "flags",
              *(["group"] if "groups" in document else []), *_ANALYSIS_COLUMNS]
    rates = bool(document["growth_rate_columns"])
    payloads = [_csv_bytes([fields, *([movie.get(key) for key in fields] for movie in movies)])]
    if rates:
        payloads.append(_column_bytes(document["growth_rate_columns"]))
    if "groups" in document:
        groups = document["groups"]
        payloads.append(_column_bytes({group["group"]: group["medians_um_min"] for group in groups}))
        rows = [[group.get(key) for key in _GROUP_COLUMNS[:-2]] + (group["ci95_um_min"] or [None, None])
                for group in groups]
        payloads.append(_csv_bytes([_GROUP_COLUMNS, *rows]))
    paths = _table_paths(prefix, "groups" in document, rates)
    if document.get("biology") is not None:
        paths.append(biology_csv_path(prefix, "groups" in document))
        payloads.append(_biology_csv_bytes(document["biology"]))
    if plot is not None:
        for path, payload in _figure_payloads(document, _plot_path(plot)):
            paths.append(path)
            payloads.append(payload)
    with _output_transaction(paths):
        for path, payload in zip(paths, payloads):
            _atomic_write_bytes(path, payload)
    return paths


def _plot_path(path: str | os.PathLike[str]) -> Path:
    path = Path(path).expanduser()
    if path.suffix.lower() not in {".png", ".svg"}:
        raise ValueError("--plot must end in .png or .svg. Nothing was written.")
    return path


def _plot_bytes(document: dict[str, Any], extension: str) -> bytes:
    """The comparison figure (mtrack.batch_biology): a point per movie, group means as lines."""
    from .batch_biology import comparison_figure

    return comparison_figure(document, extension)[0]


def _figure_payloads(document: dict[str, Any], path: Path) -> list[tuple[Path, bytes]]:
    from .batch_biology import figure_payloads

    return figure_payloads(document, path)


def biology_csv_path(prefix: str | os.PathLike[str], grouped: bool) -> Path:
    """``PREFIX_biology.csv`` (or ``biology.csv`` in a folder), beside ``PREFIX_stats.csv``."""
    stats = _table_paths(prefix, grouped)[0]
    return stats.with_name(stats.name[:-len("stats.csv")] + "biology.csv")


def _biology_csv_bytes(block: dict[str, Any]) -> bytes:
    """One row per measurement: each group's mean and n, then each difference with its 95% CI."""
    rows = block["rows"]
    groups = [g["group"] for g in rows[0]["groups"]]
    pairs = [(c["group"], c["reference"]) for c in rows[0]["comparisons"]]
    header = ["measurement", "unit"]
    for name in groups:
        header += [f"{name} mean of movies", f"{name} movies"]
    for name, reference in pairs:
        header += [f"{name} - {reference} difference", f"{name} - {reference} 95% CI low",
                   f"{name} - {reference} 95% CI high", f"{name} - {reference} p", f"{name} - {reference} not compared"]
    lines = [header]
    for row in rows:
        cells = [row["label"], row["unit"]]
        for group in row["groups"]:
            cells += [_six(group["mean"]), group["n"]]
        for c in row["comparisons"]:
            ci = c.get("ci95") or [None, None]
            cells += [_six(c.get("difference")), _six(ci[0]), _six(ci[1]), c.get("p_value"), c.get("not_compared")]
        lines.append(cells)
    return _csv_bytes(lines)


def write_plot(document: dict[str, Any], path: str | os.PathLike[str]) -> Path:
    """Write one dot per movie median and the group mean as a line; the summary names excluded movies.

    The named PNG or SVG, its SVG or PNG twin, and a CSV of the plotted values
    (:func:`mtrack.batch_biology.figure_paths`). Matplotlib is optional (``mtrack[dev]``).
    Ungrouped movies share one group named ``All movies``.
    """
    path = _plot_path(path)
    payloads = _figure_payloads(document, path)
    with _output_transaction([target for target, _ in payloads]):
        for target, payload in payloads:
            _atomic_write_bytes(target, payload)
    return path


def _count(value: Any) -> str:
    return "—" if value is None else str(int(value))


def _rate(value: Any) -> str:
    """Two decimals, the precision ``mtrack track`` prints."""
    return "—" if value is None else f"{value:.2f}"


#: The connector's bound on a table label; longer labels come only from file names.
_MAX_LABEL_CHARS = 400
#: Footer lines under the plot; each adds 0.12 in of figure height.
_MAX_FOOTER_LINES = 40


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_LABEL_CHARS else text[:_MAX_LABEL_CHARS - 1] + "…"


def _short(text: str) -> str:
    return text if len(text) <= _LABEL_WIDTH else text[:_LABEL_WIDTH - 1] + "…"


def _aligned(rows: list[list[str]]) -> str:
    widths = [max(map(len, column)) for column in zip(*rows)]
    return "\n".join(" ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip()
                     for row in rows)


def _parameter_notice(movies: list[dict[str, Any]], setting: str) -> str | None:
    """One readable line for measurements and labelled user choices."""
    origin_key = "threshold_snr_source" if setting == "threshold_snr" else "linking_distance_source"
    unit = " px" if setting == "linking_distance_px" else ""
    measured = [movie for movie in movies if movie.get(origin_key) == "measured"
                and _finite(movie.get(setting)) is not None]

    def choice(movie: dict[str, Any]) -> tuple:
        speed = movie.get("max_speed_um_min") if setting == "linking_distance_px" else None
        return ("speed", speed) if speed is not None else (setting, movie.get(setting))

    differs = (any(movie.get(origin_key) == "user" for movie in movies)
               and len({choice(movie) for movie in movies}) > 1)
    if not differs and not measured:
        return None
    parts = []
    if measured:
        values = [float(movie[setting]) for movie in measured]
        # Name only the movies that differ; the measured ones are
        # "the other N", and all of them when every movie was measured.
        others = "" if len(measured) == len(movies) else f" in the other {len(measured)}"
        parts.append(f"measured per movie: {min(values):.2f}–{max(values):.2f}{unit}{others}")
    for movie in movies:
        if movie in measured:
            continue
        origin = movie.get(origin_key) or "unknown"
        kind, value = choice(movie)
        number = "unknown" if value is None else f"{value:.2f}"
        suffix = " µm/min (user speed limit)" if kind == "speed" else f"{unit} ({origin})"
        parts.append(f"{movie['label']}={number}{suffix}")
    prefix = f"{setting} differs: " if differs else f"{setting} "
    notice = prefix + "; ".join(parts) + "."
    if setting == "threshold_snr":
        notice += " Inspect detection overlays."
    return notice


def format_table(document: dict[str, Any]) -> str:
    """Dense aligned output: counts as integers, rates to two decimals as ``mtrack track``
    prints them, labels shortened to 24 characters, and no raw leaks."""
    rows = [["movie", "growth µm/min", "IQR", "segs", "tracks", "status"]]
    for movie in document["movies"]:
        status = movie["growth_rate_status"]
        printable = status in _PRINTABLE
        reason = movie["growth_rate_reason"]
        status = status.replace("_", " ")
        if reason:
            status += f": {reason}"
        rows.append([
            _short(movie["label"]), _rate(movie["growth_median_um_min"]) if printable else "—",
            f"{_rate(movie['growth_q1_um_min'])}–{_rate(movie['growth_q3_um_min'])}" if printable else "—",
            _count(movie["n_segments"]) if printable else "—",
            # The tracks that hold the counted segments, beside them.
            _count(movie.get("n_growth_tracks")) if printable else "—", status,
        ])
    text = _aligned(rows)
    if "groups" in document:
        rows = [["group", "movies", "mean of movie medians (µm/min)", "SD", "95% CI over movies"]]
        for group in document["groups"]:
            interval = group["ci95_um_min"]
            rows.append([_short(group["group"]), f"{group['n']} of {group['n_movies']}",
                         _rate(group["mean_um_min"]), _rate(group["sd_um_min"]),
                         "–".join(map(_rate, interval)) if interval else "—"])
        text += "\n\n" + _aligned(rows)
        for comparison in document.get("comparisons") or []:
            text += "\n" + comparison["text"]
    if len(document["movies"]) > 1:
        for setting in ("threshold_snr", "linking_distance_px"):
            notice = _parameter_notice(document["movies"], setting)
            if notice:
                text += "\n" + notice
    for setting in (*_SETTING_COLUMNS, "frame_interval_s", "pixel_size_um", "z_reduction", "marker_mode"):
        values = list(dict.fromkeys(movie.get(setting) for movie in document["movies"]))
        if len(values) > 1:
            text += f"\n{setting} differs: " + "; ".join(
                f"{movie['label']}={movie.get(setting) if movie.get(setting) is not None else 'unknown'}"
                for movie in document["movies"])
            if setting in {"frame_interval_s", "pixel_size_um"}:
                text += (". The rate reads about 0.9% lower per extra px of step per frame "
                         "(docs/SCIENCE.md §5.4).")
    return text

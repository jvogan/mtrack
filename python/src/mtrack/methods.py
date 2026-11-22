"""Methods prose from recorded analysis settings; never fills in today's defaults."""

from __future__ import annotations

import re
from math import floor, isfinite, log10
from typing import Any, Mapping, Sequence

# Every stored value maps to words; a value not listed here is quoted as recorded.
_MARKERS = {
    "comet": "EB comets",
    "labelled_tip": "Labelled microtubule tips",
    "lattice": "Lattice-labelled microtubules",
    "unknown": "Features",
}
_DETECTORS = {
    "dog": "a difference-of-Gaussians filter",
    "log": "a Laplacian-of-Gaussian filter",
    "steerable": "a steerable elongated filter",
}
_LINKERS = {
    "lap_motion": "by linear assignment with motion prediction",
    "lap_brownian": "by linear assignment without motion prediction",
    "trackpy": "with trackpy",
}
_THRESHOLD_SOURCES = {
    "suggested": "set from the movie",
    "user": "set by the user",
    "detector_default": "the detector default",
}
_CALIBRATION_SOURCES = {"metadata": "file metadata", "user": "supplied by the user"}
_Z = {
    "max": "as a maximum-intensity projection in z",
    "mean": "as a mean-intensity projection in z",
    "middle": "at the middle z plane",
}
_PROJECTIONS = {
    "pca": "projected onto each track's principal axis",
    "net": "projected onto each track's start-to-end direction",
    "path": "measured along each track's path",
}
# Each size is the one the filter uses: a Gaussian's sigma and a rolling ball's
# radius are the recorded radius_px; a top-hat's square window is its own record.
_BACKGROUNDS = {
    "gaussian": ("the background was subtracted with a Gaussian filter", " of sigma {} px"),
    "tophat": ("the background was removed with a top-hat filter", None),
    "rolling_ball": ("the background was subtracted with a rolling ball", " of {} px radius"),
    "temporal_median": ("the median image over time was subtracted as the background", None),
}
_BLEACH_REFERENCES = {
    "first": " to the first frame's mean intensity",
    "mean": " to the mean intensity of all frames",
}
_PHASE_METHODS = {
    "changepoint": "by changepoint fitting",
    "velocity": "by thresholding the smoothed velocity",
}
_COORDINATES = {"centroid": "Centroid", "tip": "Plus-end tip"}
# Supplied detections: "centroid" fits the table's y_px and x_px, the other tool's
# own positions, and "tip" its tip_y_px and tip_x_px.
_SUPPLIED_COORDINATES = {"centroid": "Supplied spot", "tip": "Supplied plus-end tip"}
_ORIENTATIONS = {
    "net_displacement": "each track's net displacement",
    "first_phase": "each track's first phase",
    "explicit_vector": "a direction set by the user",
}
_TRUST = {
    "usable": "usable",
    "usable_with_caveats": "usable with caveats",
    "withheld": "withheld",
    "not_measured": "not measured",
}


def _quoted(value: Any) -> str:
    return f'"{" ".join(str(value).split())}"'


def _word(table: Mapping[str, str], value: Any) -> str:
    return table.get(value, _quoted(value)) if isinstance(value, str) else _quoted(value)


def _num(value: Any) -> str:
    """At most three significant figures; thousands separators for large values."""
    number = float(value)
    if abs(number) >= 1000:
        return f"{number:,.0f}"
    return f"{number:.3g}"


def _count(value: Any) -> str:
    return f"{int(value):,}"


def _px(value: Any, pixel_size_um: Any) -> str:
    text = f"{_num(value)} px"
    if isinstance(pixel_size_um, (int, float)) and pixel_size_um > 0:
        text += f" ({_num(float(value) * float(pixel_size_um))} µm)"
    return text


def _series(items: Sequence[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _places(value: Any) -> str:
    """Two decimals, or two significant figures below 1, without trailing zeros.

    1.338 gives "1.34", 15.0 gives "15", 0.126 gives "0.13" and 0.001 gives
    "0.001": a setting that is not zero never prints as zero.
    """
    number = float(value)
    if number == 0:
        return "0"
    decimals = max(2, 1 - floor(log10(abs(number)))) if abs(number) < 1 else 2
    return f"{number:.{decimals}f}".rstrip("0").rstrip(".")


def _record(value: Any) -> Mapping[str, Any]:
    """A recorded block, or nothing when the result holds some other shape there."""
    return value if isinstance(value, Mapping) else {}


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


_BLEACH_METHODS = {"ratio": "by scaling each frame", "exponential": "with an exponential fit"}
_SQUARE = re.compile(r"square\((\d+)\)")


def _bleach(bleach: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The bleach step that ran, for the preparation series, or a sentence of its own.

    ``method_used`` and ``applied`` say what ran; ``method`` alone is a request.
    """
    requested = bleach.get("method")
    if requested in (None, "none"):
        return None, None
    used, applied = bleach.get("method_used"), bleach.get("applied")
    if applied is False:
        return None, "Photobleaching correction was requested but not applied."
    if applied is not True or used is None:
        words = (_BLEACH_METHODS.get(requested) if isinstance(requested, str) else None) \
            or f"by {_quoted(requested)}"
        if requested == "ratio":
            words = "by scaling each frame to a common mean intensity"
        return None, f"Photobleaching correction {words} was requested."
    if used == "ratio":
        reference = bleach.get("reference")
        to = _BLEACH_REFERENCES.get(reference) if isinstance(reference, str) else None
        step = "photobleaching was corrected by scaling each frame" + (to or " to a common mean intensity")
        if requested == "exponential":
            step += " (the requested exponential fit could not be used)"
        return step, None
    if used == "exponential":
        return "photobleaching was corrected with an exponential fit to the frames' mean intensities", None
    return f"photobleaching was corrected with {_quoted(used)}", None


def _preparation(preprocess: Mapping[str, Any]) -> list[str]:
    """The bleaching, background and smoothing steps run before detection, as recorded."""
    steps = []
    step, apart = _bleach(_record(preprocess.get("bleach")))
    if step:
        steps.append(step)
    background = _record(preprocess.get("background"))
    method = background.get("method")
    if method not in (None, "none"):
        phrase, size = (_BACKGROUNDS.get(method) if isinstance(method, str) else None) or (
            f"the background was removed with {_quoted(method)}", None)
        radius = background.get("radius_px")
        if size is not None and _finite(radius) and radius > 0:
            phrase += size.format(_places(radius))
        footprint = background.get("footprint")
        if method == "tophat" and isinstance(footprint, str):
            square = _SQUARE.fullmatch(footprint.strip())
            phrase += (f" over a {square[1]} × {square[1]} px square window" if square
                       else f" (footprint {_quoted(footprint)})")
        steps.append(phrase)
    denoise = _record(preprocess.get("denoise"))
    method = denoise.get("method")
    if method not in (None, "none"):
        sigma = denoise.get("sigma_px")
        phrase = ("the movie was smoothed with a Gaussian filter" if method == "gaussian"
                  else f"the movie was denoised with {_quoted(method)}")
        if _finite(sigma) and sigma > 0:
            phrase += f" of sigma {_places(sigma)} px"
        steps.append(phrase)
    sentences = [f"Before detection, {_series(steps)}."] if steps else []
    return sentences + ([apart] if apart else [])


def _detector_settings(detect: Mapping[str, Any]) -> str:
    """The detector's own settings, each as recorded: ``(sigma 1.34 px, ...)`` or ``""``."""
    parts = []
    for key, label in (("sigma_px", "sigma"), ("min_separation_px", "minimum separation"),
                       ("edge_margin_px", "edge margin")):
        if _finite(detect.get(key)):
            parts.append(f"{label} {_places(detect[key])} px")
    if detect.get("method") == "steerable":
        if _finite(detect.get("elongation")):
            parts.append(f"elongation {_places(detect['elongation'])}")
        orientations = detect.get("n_orientations")
        if isinstance(orientations, int) and not isinstance(orientations, bool):
            parts.append(f"{_count(orientations)} orientations")
    return f" ({', '.join(parts)})" if parts else ""


def _phase_calls(dynamics: Mapping[str, Any], link: Mapping[str, Any], *, shrinks: bool) -> tuple[str, str]:
    """What the phase fit and the phase classification were set to, each as recorded.

    Returns the parenthetical that follows the fitting method and the clause that
    says what made a phase a growth phase; either may be empty.
    """
    fit = []
    if dynamics.get("method") == "changepoint" and _finite(dynamics.get("penalty_scale")):
        fit.append(f"penalty scale {_places(dynamics['penalty_scale'])}")
    observations = dynamics.get("min_segment_frames")
    if isinstance(observations, int) and not isinstance(observations, bool) and observations > 0:
        fit.append(f"at least {_count(observations)} observations per phase")
    criteria = []
    displacement = dynamics.get("min_displacement_um")
    moved = _finite(displacement) and displacement > 0
    if moved:
        criteria.append(f"moved at least {_places(displacement)} µm")
    speed, sigmas = dynamics.get("pause_speed_um_min"), dynamics.get("n_sigma_pause")
    floors = []
    if _finite(speed) and speed > 0:
        floors.append(f"{_places(speed)} µm/min")
    if _finite(sigmas) and sigmas > 0:
        floors.append(f"{_places(sigmas)} standard error{'' if _places(sigmas) == '1' else 's'} from zero")
    if floors:
        criteria.append(("" if moved else "ran ") + "at a speed of at least " + " and at least ".join(floors))
    clause = ""
    if criteria:
        kind = "growth and shrinkage" if shrinks else "growth"
        clause = f"{kind} phases {' '.join(criteria)}"
    hole, bridged = dynamics.get("max_internal_gap_frames"), link.get("max_gap_frames")
    # Tracks cannot hold a hole longer than the gaps linking bridged, so the bound
    # matters only when it is shorter.
    if (isinstance(hole, int) and not isinstance(hole, bool)
            and not (isinstance(bridged, int) and hole >= bridged)):
        left_out = f"tracks with more than {_plural(hole, 'missing frame')} in a row were left out"
        clause = f"{clause}; {left_out}" if clause else left_out
    return (f" ({', '.join(fit)})" if fit else ""), clause


def _origins(source: Mapping[str, Any]) -> dict[str, Any]:
    """Where each calibration axis came from; a null per-axis field falls back to the shared one."""
    shared = source.get("calibration_source")
    return {"pixel": source.get("pixel_size_calibration_source") or shared,
            "interval": source.get("frame_interval_calibration_source") or shared}


def _calibration(source: Mapping[str, Any]) -> str:
    pixel = source.get("pixel_size_um")
    interval = source.get("frame_interval_s")
    origins = _origins(source)

    def axis(value: Any, unit: str, origin: Any) -> str:
        if value is None:
            return f"{unit} not recorded"
        if origin == "assumed":
            return f"an assumed {_num(value)} {unit}"
        if origin not in _CALIBRATION_SOURCES:
            return f"{_num(value)} {unit} (source {_quoted(origin)})"
        return f"{_num(value)} {unit}"

    parts = [axis(pixel, "µm/px", origins["pixel"]),
             axis(interval, "s per frame", origins["interval"])]
    known = [origin for origin in origins.values() if origin in _CALIBRATION_SOURCES]
    if len(known) == 2 and known[0] == known[1]:
        where = f" ({_CALIBRATION_SOURCES[known[0]]})"
    else:
        phrases = {"user": "was supplied by the user", "metadata": "came from file metadata"}
        named = [f"the {name} {phrases[origin]}"
                 for name, origin in (("pixel size", origins["pixel"]),
                                      ("frame interval", origins["interval"]))
                 if origin in phrases]
        where = f"; {' and '.join(named)}" if named else ""
    if pixel is None and interval is None:
        return "Spatial and temporal calibration were not recorded."
    recorded = [part for part, value in zip(parts, (pixel, interval)) if value is not None]
    missing = ["pixel size", "frame interval"][0 if pixel is None else 1]
    if len(recorded) == 1:
        return (f"The movie was calibrated at {recorded[0]}{where}; "
                f"the {missing} was not recorded.")
    return f"The movie was calibrated at {parts[0]} and {parts[1]}{where}."


def _frames(source: Mapping[str, Any], load: Mapping[str, Any]) -> str | None:
    indices = load.get("source_frame_indices") or []
    total = load.get("source_n_frames")
    channel = source.get("channel")
    of_channel = f" of channel {channel}" if channel is not None else ""
    if indices:
        step = indices[1] - indices[0] if len(indices) > 1 else 1
        if total is not None and len(indices) == total:
            text = f"All {_count(total)} frames{of_channel} were analysed"
        else:
            text = (f"The analysis used {_count(len(indices))} frames{of_channel}: source "
                    f"frames {indices[0]} to {indices[-1]} (numbered from 0)"
                    + (f" of {_count(total)}" if total is not None else "")
                    + (f", one in every {step}" if step != 1 else ""))
    elif source.get("n_frames") is not None:
        text = f"The analysis used {_count(source['n_frames'])} frames{of_channel}"
    else:
        return None
    # A z clause only when the axes the movie was read with hold a z axis of
    # more than one plane.
    axes = str(source.get("effective_axes") or load.get("effective_axes")
               or source.get("raw_axes") or "").upper()
    z = source.get("z_reduction")
    z = load.get("z_reduction") if z is None else z
    depth = load.get("source_n_z_planes")
    if "Z" in axes and z is not None and depth != 1:
        index = load.get("source_z_index")
        if isinstance(z, int) and not isinstance(z, bool):
            text += f" at z plane {z} (numbered from 0)"
        elif z == "middle" and isinstance(index, int) and not isinstance(index, bool):
            text += f" at the middle z plane (plane {index}, numbered from 0)"
        else:
            text += f" {_word(_Z, z)}"
    return text + "." + _image(load)


def _image(load: Mapping[str, Any]) -> str:
    """Which image of a file that holds several was analysed, as recorded."""
    series = _record(load.get("series"))
    index, count, name = series.get("index"), series.get("count"), series.get("name")
    if not (isinstance(index, int) and not isinstance(index, bool)):
        return ""
    of = f" of the {_count(count)} in the file" if isinstance(count, int) and count > 1 else ""
    # The name is the file's own text: printed only when it is short, printable plain text.
    plain = isinstance(name, str) and name.strip() and len(name) <= 40 and name.isprintable() \
        and '"' not in name
    named = f", named {_quoted(name)}" if plain else ""
    return f" The analysis used image {index} (numbered from 0){of}{named}."


def _growth_status(trust: Mapping[str, Any]) -> tuple[str | None, str | None]:
    entry = trust.get("growth_rate") or {}
    status = entry.get("status")
    if status is None:
        return None, None
    reasons = [item.get("reason") for item in entry.get("blocking") or []
               if isinstance(item, Mapping) and item.get("reason")]
    reason = reasons[0] if reasons else None
    if reason is None and status in ("withheld", "not_measured"):
        line = str(entry.get("line") or "")
        reason = line.split(":", 1)[1].strip() if ":" in line else None
    return status, reason


def _plural(count: int, noun: str) -> str:
    return f"{_count(count)} {noun}{'s' if count != 1 else ''}"


def _curation(curation: Mapping[str, Any] | None) -> str | None:
    """Who edited the tracks, what they changed, and whether a person checked it."""
    if not curation:
        return None
    if curation.get("n_operations") == 0:
        return "No track was edited after tracking."

    def count(key: str) -> int:
        value = curation.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    edits = []
    rejected, before = count("n_rejected"), curation.get("n_tracks_before")
    if rejected:
        of = (f"{_count(rejected)} of {_plural(before, 'track')}"
              if isinstance(before, int) and before >= rejected else _plural(rejected, "track"))
        edits.append(f"removed {of} from the analysis")
    if count("n_splits"):
        edits.append(f"split {_plural(count('n_splits'), 'track')}")
    if count("n_merges"):
        edits.append(f"merged {_plural(count('n_merges'), 'pair')} of tracks")
    if count("n_tracks_created"):
        edits.append(f"added {_plural(count('n_tracks_created'), 'track')}")
    for key, verb in (("n_points_moved", "moved"), ("n_points_deleted", "deleted"),
                      ("n_points_added", "added")):
        if count(key):
            edits.append(f"{verb} {_plural(count(key), 'point')}")
    if count("n_verified"):
        edits.append(f"verified {_plural(count('n_verified'), 'track')}")
    human = curation.get("n_operations_human")
    by_assistant = bool(count("n_operations_assistant"))
    by_person = not by_assistant or bool(count("n_operations_human"))
    actor = ("A person and an AI assistant" if by_assistant and by_person
             else "An AI assistant" if by_assistant else "A person")
    sentence = f"{actor} {_series(edits) if edits else 'edited the tracks'}."
    if by_assistant and human == 0:
        return sentence + " No person reviewed these edits."
    pending = count("n_needs_human_review")
    if by_assistant and pending:
        return sentence + f" No person has reviewed the assistant's edits to {_plural(pending, 'track')}."
    return sentence


_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}


def _check_sentence(check: Mapping[str, Any]) -> str:
    """What the linking check recorded: its runs, which gave a rate, and their spread.

    Each run's status comes from ``runs[i].growth_rate.status``, never from the
    check's conclusion string.
    """
    runs = [run for run in check.get("runs") or [] if run.get("linking_distance_px") is not None]
    if not runs:
        return "A linking-distance check recorded no runs."
    distances = [_num(run["linking_distance_px"]) for run in runs]
    rated = [run for run in runs
             if (run.get("growth_rate") or {}).get("status") in ("usable", "usable_with_caveats")]
    percent = (check.get("spread") or {}).get("percent_of_reference")
    count = _NUMBER_WORDS.get(len(runs), _count(len(runs)))
    if len(rated) == len(runs) > 1:
        tail = (f"the median growth rate varied by {percent:.1f}% across these runs"
                if percent is not None else "every run gave a growth rate")
        return f"Linking was repeated with maximum steps of {_series(distances)} px; {tail}."
    opening = (f"Linking was repeated at {count} maximum steps from {distances[0]} to "
               f"{distances[-1]} px")
    if len(runs) == 1:
        opening = f"Linking was run at one maximum step of {distances[0]} px"
    if not rated:
        return f"{opening}; none of the runs gave a growth rate."
    if len(rated) == 1:
        only = _num(rated[0]["linking_distance_px"])
        return (f"{opening}; only the {only} px run gave a growth rate, so the rate's "
                "dependence on the linking distance could not be measured.")
    where = _series([_num(run["linking_distance_px"]) for run in rated])
    which = f"the {_NUMBER_WORDS.get(len(rated), _count(len(rated)))} runs that gave a growth rate"
    if percent is None:
        return f"{opening}; {which} were at {where} px."
    return f"{opening}; {which} ({where} px) differed by {percent:.1f}%."


def _threshold_sentence(check: Mapping[str, Any]) -> str:
    from math import isfinite

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)

    runs = [r for r in check.get("threshold_runs") or [] if number(r.get("threshold_snr"))]
    if not runs:
        return ""
    thresholds = [_num(r["threshold_snr"]) for r in runs]
    rated = [r for r in runs if (r.get("growth_rate") or {}).get("status") in ("usable", "usable_with_caveats")
             and number((r.get("growth_rate") or {}).get("median_um_min"))]
    distance = (check.get("threshold_sweep") or {}).get("linking_distance_px")
    fixed = f" with the linking distance held at {_num(distance)} px" if number(distance) else ""
    percent = (check.get("threshold_spread") or {}).get("percent_of_reference")
    percent = percent if number(percent) and len(rated) >= 2 else None
    if len(rated) == len(runs) > 1:
        opening = f"Detection was repeated at signal-to-noise thresholds of {_series(thresholds)}{fixed}"
        tail = f"the median growth rate varied by {percent:.1f}% across these runs" if percent is not None else "every run gave a growth rate"
        return f"{opening}; {tail}."
    opening = (f"Detection was repeated at {_NUMBER_WORDS.get(len(runs), _count(len(runs)))} thresholds "
               f"from {thresholds[0]} to {thresholds[-1]}{fixed}")
    if not rated:
        return f"{opening}; none of the runs gave a growth rate."
    if len(rated) == 1:
        return (f"{opening}; only the {_num(rated[0]['threshold_snr'])} run gave a growth rate, "
                "so the rate's dependence on the detection threshold could not be measured.")
    where = _series([_num(r['threshold_snr']) for r in rated])
    which = f"the {_NUMBER_WORDS.get(len(rated), _count(len(rated)))} runs that gave a growth rate"
    tail = f"{which} ({where}) differed by {percent:.1f}%" if percent is not None else f"{which} were at {where}"
    return f"{opening}; {tail}."


_TRACK_FILES = {
    "csv": "a CSV table",
    "trackmate-csv": "a TrackMate CSV table",
    "trackmate-xml": "a TrackMate XML file",
    "geff": "a GEFF graph",
    "ctc": "Cell Tracking Challenge label images",
}
_OF_MARKERS = {"comet": "EB comets", "labelled_tip": "labelled microtubule tips"}


def _imported(link: Mapping[str, Any], detect: Mapping[str, Any], marker: Any, software: str) -> str:
    """Tracks made by another tool: who made them, what file held them, and that mtrack analysed them."""
    tool = _record(link.get("tracker")) or _record(detect.get("detector"))
    name = " ".join(str(tool.get(key)) for key in ("name", "version") if tool.get(key))
    of = f" of {_OF_MARKERS[marker]}" if marker in _OF_MARKERS else ""
    made = f" made with {name}" if name else " made with another tool"
    read = _record(link.get("tracks_read"))
    fmt = read.get("format")
    counts = [_plural(read[key], noun) for key, noun in (("n_tracks_supplied", "track"), ("n_points", "point"))
              if isinstance(read.get(key), int) and not isinstance(read.get(key), bool)]
    held = f" from {_TRACK_FILES[fmt]}" if fmt in _TRACK_FILES else ""
    held += f" ({', '.join(counts)})" if counts else ""
    return f"Tracks{of}{made} were imported{held} and analysed with {software}."


def _threshold(detect: Mapping[str, Any]) -> tuple[str, str]:
    """The signal-to-noise threshold in force, and a sentence for the frames it was not applied on.

    Both come from the record: the threshold from the detection settings, else
    from the detector's own provenance, and the frames from that provenance.
    """
    provenance = _record(detect.get("threshold_provenance"))
    value = detect.get("threshold_snr")
    if value is None:
        value = provenance.get("threshold_snr")
    if not _finite(value):
        return "", ""
    text = f" at a signal-to-noise threshold of {_num(value)}"
    if detect.get("threshold_snr_source") is not None:
        text += f" ({_word(_THRESHOLD_SOURCES, detect['threshold_snr_source'])})"
    missing, frames = provenance.get("n_frames_without_measurable_noise"), provenance.get("n_frames")
    if not (isinstance(missing, int) and not isinstance(missing, bool) and missing > 0):
        return text, ""
    counted = isinstance(frames, int) and not isinstance(frames, bool)
    where = (f"any of the {_plural(frames, 'frame')}" if counted and missing == frames
             else f"{_count(missing)} of the {_plural(frames, 'frame')}" if counted
             else _plural(missing, "frame"))
    return text, (f"The threshold could not be applied on {where}, because the filter "
                  "response noise could not be measured on them.")


def _region(roi: Mapping[str, Any]) -> str:
    shapes = roi.get("shapes")
    shapes = [shapes] if isinstance(shapes, str) else shapes
    if not isinstance(shapes, list):
        shapes = [roi.get("shape")]
    words = {"rectangle": "rectangular", "polygon": "polygonal"}
    if len(shapes) == 1:
        return f"a {words[shapes[0]]} region of interest" if shapes[0] in words else "a region of interest"
    if shapes and all(shape in words for shape in shapes):
        return f"a region of interest made of {_series([f'a {shape}' for shape in shapes])}"
    return "a region of interest"


def _tracks_fitted(tracks: Any) -> tuple[int | None, int]:
    """How many of the result's tracks hold at least one phase, and how many there are."""
    if not isinstance(tracks, list) or not tracks:
        return None, 0
    fitted = sum(1 for track in tracks if isinstance(track, Mapping) and track.get("segments"))
    return fitted, len(tracks)


def methods_paragraph(
    result: Mapping[str, Any], *, check: Mapping[str, Any] | None = None
) -> str:
    """Describe a validated result in plain past-tense Methods prose.

    Every clause comes from a recorded field; a clause whose field is absent is
    left out, except calibration, which is stated as not recorded. An optional
    ``mtrack.check.v1`` adds a sentence per sweep from its recorded runs and spread.
    """
    params = result.get("params") or {}
    source = result.get("source") or {}
    detect = params.get("detect") or {}
    link = params.get("link") or {}
    load = params.get("load") or {}
    contract = params.get("measurement_contract") or {}
    dynamics = params.get("dynamics") or {}
    execution = params.get("execution") or {}
    qc = result.get("qc") or {}
    summary = result.get("summary") or {}
    version = result.get("mtrack_version")
    pixel_size = source.get("pixel_size_um")

    marker = contract.get("marker_mode")
    subject = _word(_MARKERS, marker) if marker is not None else "Microtubule ends"
    software = [f"mtrack {version}" if version else "mtrack"]
    if execution.get("source_revision"):
        software.append(f"revision {execution['source_revision']}")
    if execution.get("source_tree_sha256"):
        software.append(f"source tree {str(execution['source_tree_sha256'])[:12]}")
    named_software = software[0] + (f" ({', '.join(software[1:])})" if software[1:] else "")
    # Pixel lengths are converted to micrometres only on a measured pixel size.
    if _origins(source)["pixel"] not in _CALIBRATION_SOURCES:
        pixel_size = None
    imported = link.get("source") == "external" or detect.get("supplied_as") == "tracks"
    if imported:
        sentences = [_imported(link, detect, marker, named_software)]
    else:
        sentences = [f"{subject} were tracked with {named_software}."]

    # Detection and linking.
    unapplied = ""
    if imported:
        detection = ""
    elif detect.get("source") == "external":
        tool = detect.get("detector") or {}
        name = " ".join(str(tool.get(key)) for key in ("name", "version") if tool.get(key))
        detection = f"Detections were supplied by {name or 'another tool'}"
        merged = _record(detect.get("merge_spots")).get("within_px")
        merging = f"after merging spots within {_places(merged)} px in one frame" \
            if _finite(merged) and merged > 0 else ""
        if detect.get("n_detections") is not None:
            detection += f" ({_count(detect['n_detections'])} detections" \
                         + (f", {merging}" if merging else "") + ")"
        elif merging:
            detection += f" ({merging})"
        detection += " and linked"
    else:
        detection = {"comet": "Comets", "labelled_tip": "Tips"}.get(marker, "They")
        detection += " were detected"
        if detect.get("method") is not None:
            detection += f" with {_word(_DETECTORS, detect['method'])}"
        detection += _detector_settings(detect)
        threshold, unapplied = _threshold(detect)
        detection += threshold + " and linked"
    if not imported:
        gate = qc.get("linking_distance_px", link.get("max_distance_px"))
        if gate is not None:
            detection += f" with a maximum step of {_px(gate, pixel_size)}"
        if link.get("method") is not None:
            detection += f" {_word(_LINKERS, link['method'])}"
        gap = link.get("max_gap_frames")
        if isinstance(gap, int) and gap > 0:
            detection += f", bridging gaps of up to {gap} frame{'s' if gap != 1 else ''}"
    minimum = link.get("min_track_length_frames", summary.get("min_track_length_frames"))
    moved = link.get("min_displacement_px")
    moved = moved if _finite(moved) and moved > 0 else None
    if minimum is not None or moved is not None:
        reasons = ([f"fewer than {_count(minimum)} detections"] if minimum is not None else []) + \
                  ([f"a start-to-end displacement under {_places(moved)} px"] if moved is not None else [])
        discarded = f"tracks with {' or '.join(reasons)} were discarded"
        detection = f"{detection}; {discarded}" if detection else discarded[0].upper() + discarded[1:]
    if detection:
        sentences.append(detection + ".")
    if unapplied:
        sentences.append(unapplied)

    roi = params.get("roi")
    if roi:
        clause = f"Only detections inside {_region(roi)} were analysed"
        before, outside = roi.get("n_detections_before_roi"), roi.get("n_detections_outside_roi")
        if isinstance(before, int) and isinstance(outside, int):
            clause += f" ({_count(outside)} of {_count(before)} detections lay outside it)"
        sentences.append(clause + ".")

    sentences.append(_calibration(source))
    frames = _frames(source, load)
    if frames:
        sentences.append(frames)
    drift = (params.get("preprocess") or {}).get("drift") or {}
    # Supplied detections were not measured on the drift-corrected image.
    if drift.get("applied") is True and detect.get("source") != "external":
        sentences.append("Stage drift was corrected before detection.")
    if detect.get("source") != "external":
        sentences.extend(_preparation(_record(params.get("preprocess"))))

    # What was measured; a growth rate that was never measured gets no definition.
    status, reason = _growth_status(qc.get("trust") or {})
    growth = summary.get("growth_rate_um_min") or {}
    projection = contract.get("projection", dynamics.get("projection"))
    # A skipped or disabled phase fit projected and split nothing.
    ran = dynamics.get("status") != "skipped" and contract.get("dynamics_status") not in (
        "withheld", "disabled")
    fitted, n_tracks_all = _tracks_fitted(result.get("tracks"))
    if (dynamics or projection) and status != "not_measured" and ran and fitted != 0:
        phase_method = dynamics.get("method")
        how = (_PHASE_METHODS.get(phase_method) if isinstance(phase_method, str) else None) or (
            f"by the {_quoted(phase_method)} method" if phase_method is not None else "")
        coordinate = dynamics.get("coordinate_source_used", contract.get("coordinate_source_used"))
        shrinks = marker == "labelled_tip" or dynamics.get("comet_mode") is False
        # Imported tracks hold the gaps their file holds, not the linking window.
        bridged = ({**link, "max_gap_frames": link.get("max_gap_frames_in_file")}
                   if imported else link)
        fit, growth_phases = _phase_calls(dynamics, bridged, shrinks=shrinks)
        # Supplied detections carry another tool's positions, not mtrack's centroids.
        names = _SUPPLIED_COORDINATES if detect.get("source") == "external" else _COORDINATES
        positions = (f"{_word(names, coordinate)} positions" if isinstance(coordinate, str)
                     else "Positions")
        # Tracks without a phase were not split; the count says how many were.
        some = (f" of {_count(fitted)} of the {_plural(n_tracks_all, 'track')}"
                if fitted is not None and fitted < n_tracks_all else "")
        if projection is not None:
            measured = f"{positions}{some} were {_word(_PROJECTIONS, projection)} and "
        elif some:
            measured = f"Of the {_plural(n_tracks_all, 'track')}, {_count(fitted)} were "
        else:
            measured = "Each track was "
        measured = f"{measured}split into phases" + (f" {how}" if how else "") + fit
        if growth_phases:
            measured += f"; {growth_phases}"
        # The rate counts only growth phases with the recorded minimum of real
        # detections; the others stay classified but do not enter the median.
        rule = _record(_record(summary.get("dynamics")).get("growth_rate"))
        least, counted, short = (rule.get(key) for key in (
            "min_observations", "n_segments_counted", "n_short_segments_excluded"))
        counts = isinstance(least, int) and not isinstance(least, bool)
        measured += ("; the growth rate is the median fitted speed of the growth phases with at "
                     f"least {_count(least)} detections" if counts
                     else "; the growth rate is the median fitted speed of growth phases")
        n_phases, n_tracks = growth.get("n"), growth.get("n_tracks_contributing")
        if isinstance(n_phases, int) and isinstance(n_tracks, int):
            of = (f"{_count(n_phases)} of {_plural(n_phases + short, 'phase')}"
                  if counts and counted == n_phases and isinstance(short, int) and short > 0
                  else _plural(n_phases, "phase"))
            measured += f" ({of}, {_plural(n_tracks, 'track')})"
        sentences.append(measured + ".")
        # A recorded vector sets the direction in segmentation whatever rule is also recorded.
        vector = dynamics.get("growth_direction_yx", contract.get("growth_direction_yx"))
        orientation = dynamics.get("orientation_source", contract.get("orientation_source"))
        if (isinstance(vector, (list, tuple)) and len(vector) == 2
                and all(_finite(component) for component in vector)):
            # A vector too short for the saved precision is stored as zeros; its
            # components are then unknown, not zero.
            sentences.append(
                f"The growth direction was set by the supplied vector ({_places(vector[0])}, "
                f"{_places(vector[1])}), given as (y, x)." if any(vector)
                else "The growth direction was set by a supplied vector.")
        elif orientation is not None and orientation != "unresolved":
            sentences.append(f"The growth direction was taken from {_word(_ORIENTATIONS, orientation)}.")

    if status in ("withheld", "not_measured"):
        verb = "withheld the growth rate" if status == "withheld" else "did not measure a growth rate"
        sentences.append(f"mtrack {verb}" + (f": {reason.rstrip('.')}." if reason else "."))
    elif status is not None:
        sentences.append(f"mtrack rated the growth rate {_word(_TRUST, status)}.")

    curation = qc.get("curation")
    curated = _curation(curation)
    if curated:
        sentences.append(curated)
    if check is not None:
        sweeps = check.get("sweeps", ["linking"])
        checks = []
        if "linking" in sweeps and check.get("runs"):
            checks.append(_check_sentence(check))
        threshold_sentence = _threshold_sentence(check) if "threshold" in sweeps else ""
        if threshold_sentence:
            checks.append(threshold_sentence)
        if checks and isinstance(curation, Mapping) and curation.get("n_operations"):
            # A check reruns detection and linking, so it describes the tracks before review.
            checks[0] = "Before review, " + checks[0][0].lower() + checks[0][1:]
        sentences.extend(checks)
    return " ".join(sentences)

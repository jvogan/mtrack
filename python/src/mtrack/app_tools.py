"""Closed JSON bridge for the Claude Science analysis tools."""

from __future__ import annotations

import argparse
import inspect
import json
from pathlib import Path
from typing import Any


def frame_range(request: dict[str, Any]) -> tuple[int, int | None] | None:
    first = request.get("first_frame", 0)
    last = request.get("last_frame")
    maximum = request.get("max_frames")
    if last is not None and last < first:
        raise ValueError("last_frame must be at least first_frame (0-based source frames)")
    stop = None if last is None else last + 1
    if maximum is not None:
        stop = first + maximum if stop is None else min(stop, first + maximum)
    return None if first == 0 and stop is None else (first, stop)


def suggest(request: dict[str, Any]) -> dict[str, Any]:
    from .cli import track
    from .detect import suggest_params
    from .io import load_movie
    from .preprocess import preprocess

    options = {k: request[k] for k in ("axes", "z", "channel", "series", "pixel_size_um", "frame_interval_s") if k in request}
    try:
        movie = load_movie(request["movie_path"], frame_range=frame_range(request), compute_hash=False, **options)
    except ValueError as refusal:
        # A plain stack mt_track reads as time is read the same way here.
        from .cli import _plain_stack_axis
        _plain_stack_axis(request["movie_path"],
                          argparse.Namespace(axes=request.get("axes"), series=options.get("series")), refusal)
        movie = load_movie(request["movie_path"], frame_range=frame_range(request), compute_hash=False,
                           **{**options, "axes": "TYX"})
    defaults = inspect.signature(track).parameters
    processed, _ = preprocess(movie, background=request.get("background", "gaussian"),
                              background_radius_px=defaults["background_radius_px"].default,
                              bleach=defaults["bleach"].default, correct_drift=False,
                              denoise_method=defaults["denoise"].default,
                              denoise_sigma=defaults["denoise_sigma"].default)
    suggestion = suggest_params(processed, method=request.get("method", "dog"))
    series = getattr(movie.meta, "_series", None)
    return {"schema": "mtrack.mcp.suggest.v1", "suggestion": suggestion,
            **({"series": series} if series and series["count"] > 1 else {}),
            "sourceFrameIndices": list(getattr(movie.meta, "_source_frame_indices", range(movie.n_frames))),
            "sourceNFrames": int(getattr(movie.meta, "_source_n_frames", movie.n_frames))}


#: The fields of a check report that say what it was run on.
CHECK_IDENTITY_KEYS = ("source_sha256", "selection", "analysis_options", "source_tree_sha256",
                       "movie", "detection", "detector_settings", "reference")


def check(request: dict[str, Any]) -> dict[str, Any]:
    from ._provenance import source_tree_sha256
    from .check import gate_sweep
    from .io import _normalise_series, movie_sha256

    options = {k: v for k, v in request.items()
               if k not in {"movie_path", "first_frame", "last_frame", "max_frames", "timeout_s"}}
    result_path = options.pop("result_path", None)
    if options.get("series") is not None:
        options["series"] = _normalise_series(options["series"])
    if "marker_mode" in options:
        options["comet_mode"] = options.pop("marker_mode") == "comet"
        options["_marker_mode_asserted_by_cli"] = not options["comet_mode"]
    # A result names the image it measured: the sweep runs on that image.
    replayed = _series_for_result(request, options, result_path) if result_path else None
    if options.get("series") is not None and not isinstance(options["series"], int):
        # The report records the image the loader chose, never the caller's text:
        # a .lif bare name or an alias must match the result's recorded index.
        options["series"] = _resolved_index(request, options, options["series"])
    sweep_options = options if replayed is None else {**options, "series": replayed}
    try:
        report = gate_sweep(request["movie_path"], frame_range=frame_range(request), **sweep_options)
    except ValueError as refusal:
        # A plain stack mt_track reads as time is read the same way here.
        from .cli import _plain_stack_axis
        inferred = _plain_stack_axis(request["movie_path"],
                                     argparse.Namespace(axes=request.get("axes"), series=sweep_options.get("series")),
                                     refusal)
        options.update(axes="TYX", _axes_inference=inferred)
        sweep_options.update(axes="TYX", _axes_inference=inferred)
        report = gate_sweep(request["movie_path"], frame_range=frame_range(request), **sweep_options)
    if result_path:
        # A result that records no image, whatever the series: the sweep's image
        # must be the size the result measured.
        from .io import read_result, refuse_other_replayed_size

        measured = read_result(result_path)
        swept = report.get("movie") or {}
        refuse_other_replayed_size((swept.get("height_px"), swept.get("width_px")), measured.source,
                                   (measured.params or {}).get("load"), request["movie_path"])
    # hashlib.file_digest needs Python 3.11; the package supports 3.10.
    report["source_sha256"] = movie_sha256(request["movie_path"])
    report["selection"] = {"axes_override": (options.get("axes") or "").upper() or None,
                           "z_reduction": request.get("z", "max")}
    if options.get("series") is not None:
        # The image of a multi-image microscope file; its sha256 is the file's.
        report["selection"]["series"] = options["series"]
    report["analysis_options"] = {key: value for key, value in options.items() if not key.startswith("_")}
    report["source_tree_sha256"] = source_tree_sha256()
    # What each sweep was run on, so a file that holds both sweeps from two calls
    # can be matched to a result one sweep at a time.
    identity = {key: report.get(key) for key in CHECK_IDENTITY_KEYS}
    report["identities"] = {name: json.loads(json.dumps(identity)) for name in report.get("sweeps") or []}
    return report


def _series_for_result(request: dict[str, Any], options: dict[str, Any], result_path: str) -> Any:
    """The image a check with a result runs on, or a refusal of another image.

    Without a series the check takes the result's recorded image, recorded in
    ``options`` as a request's series is; a result that records none, or
    records the only image of its file, gives the replay value, which stays
    out of the report, as a check without the result leaves it out. An
    explicit series must resolve to the result's image: a name is resolved by
    opening the file.
    """
    from .io import MovieAnswer, _series_value, image_index, read_result, recorded_series, replay_series

    load = (read_result(result_path).params or {}).get("load")
    measured = image_index(load)
    chosen = options.get("series")
    if chosen is None:
        record = load.get("series") if isinstance(load, dict) else None
        only_image = isinstance(record, dict) and record.get("count") == 1
        if recorded_series(load) is not None and not only_image:
            options["series"] = recorded_series(load)
            return None
        return replay_series(load)
    resolved = chosen if isinstance(chosen, int) else _resolved_index(request, options, chosen)
    if resolved != measured:
        raise MovieAnswer(
            f"the result measured image {measured} of the file and series {_series_value(chosen)} "
            f"is image {resolved}; leave series out to check the result's image",
            kind="no_such_series",
        )
    options["series"] = resolved
    return None


def _resolved_index(request: dict[str, Any], options: dict[str, Any], series: Any) -> int:
    """The index of the image a series name chooses.

    A TIFF's images are chosen from its header, as the loader chooses them, so
    a plain stack whose axes the image must judge resolves before that
    judgement; any other file is read for one frame.
    """
    import warnings

    from .io import _normalise_series, _open_tiff, _tiff_series, load_movie, movie_image_index

    path = Path(request["movie_path"]).expanduser()
    if path.suffix.lower() in (".tif", ".tiff") and path.is_file():
        with _open_tiff(path) as handle:
            _chosen, record = _tiff_series(handle, path, _normalise_series(series))
        return 0 if record is None else int(record["index"])

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        probe = load_movie(request["movie_path"], series=series, frame_range=(0, 1),
                           compute_hash=False,
                           **{k: options[k] for k in ("channel", "z", "axes") if k in options})
    return movie_image_index(probe)


def _check_same(document: dict[str, Any], sweep: dict[str, Any]) -> bool:
    """True when the check was run on this result's movie, selection and recorded settings."""
    source = document["source"]
    load = document["params"].get("load") or {}
    detection = document["params"].get("detect") or {}
    movie = sweep.get("movie") or {}
    same = source.get("sha256") is not None and sweep.get("source_sha256") == source["sha256"]
    same = same and movie.get("n_frames") == source.get("n_frames")
    same = same and movie.get("frame_range") == load.get("frame_range")
    for key in ("axes_override", "z_reduction"):
        same = same and (sweep.get("selection") or {}).get(key) == load.get(key)
    # Two images of one microscope file share its sha256, so the image must match too.
    chosen = (sweep.get("selection") or {}).get("series")
    recorded = load.get("series") or {}
    if chosen is None:
        same = same and recorded.get("index", 0) == 0
    else:
        same = same and chosen in (recorded.get("index", 0), recorded.get("name"))
    for key in ("channel", "pixel_size_um", "frame_interval_s"):
        same = same and movie.get(key) == source.get(key)
    for key in ("method", "threshold_snr"):
        same = same and (sweep.get("detection") or {}).get(key) == detection.get(key)
    options = sweep.get("analysis_options") or {}
    same = same and sweep.get("source_tree_sha256") == (document["params"].get("execution") or {}).get("source_tree_sha256")
    pre = document["params"].get("preprocess") or {}
    same = same and options.get("background", "gaussian") == (pre.get("background") or {}).get("method")
    same = same and (not (pre.get("drift") or {}).get("applied") or options.get("correct_drift", False))
    link = document["params"].get("link") or {}
    for option, recorded, default in (("link_method", "method", "lap_motion"),
                                       ("max_gap_frames", "max_gap_frames", 2),
                                       ("min_track_length_frames", "min_track_length_frames", 5)):
        same = same and options.get(option, default) == link.get(recorded)
    if options.get("sigma_px") is not None:
        same = same and options["sigma_px"] == detection.get("sigma_px")
    # The scale the check's detector ran at, including a measured one, against the result's.
    for key, value in (sweep.get("detector_settings") or {}).items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            recorded = detection.get(key)
            same = same and isinstance(recorded, (int, float)) and abs(recorded - value) < 1e-5
    contract = document["params"].get("measurement_contract") or {}
    comet = options.get("comet_mode", True)
    orientation = options.get("orientation_source") or (
        "explicit_vector" if options.get("growth_direction_yx") else "net_displacement" if comet else "unresolved"
    )
    for key, value in {"marker_mode": "comet" if comet else "labelled_tip",
                       "coordinate_source": options.get("coordinate_source", "centroid"),
                       "projection": options.get("projection", "pca"),
                       "orientation_source": orientation,
                       "growth_direction_yx": options.get("growth_direction_yx")}.items():
        same = same and contract.get(key) == value
    dynamics = document["params"].get("dynamics") or {}
    for key, default in {"pause_speed_um_min": 0.5, "n_sigma_pause": 2,
                         "min_displacement_um": 0.5, "min_segment_frames": 3,
                         "max_internal_gap_frames": options.get("max_gap_frames", 2),
                         "penalty_scale": 2}.items():
        same = same and dynamics.get(key) == options.get(key, default)
    same = same and document["qc"].get("assay") == options.get("assay", "unknown")
    same = same and (sweep.get("reference") or {}).get("linking_distance_px") == document["qc"].get("linking_distance_px")
    return same


def _sweep_view(sweep: dict[str, Any], name: str) -> dict[str, Any]:
    """The check as ``name`` ran: its own recorded identity over the report's top-level fields."""
    own = (sweep.get("identities") or {}).get(name)
    return {**sweep, **own} if isinstance(own, dict) else sweep


def _check_for_result(document: dict[str, Any], sweep: dict[str, Any]):
    """The check with only the sweeps that match the result, and the names of those left out.

    Raises a plain sentence when no sweep matches. A reviewed result keeps its matching sweeps: the
    methods paragraph quotes them as run before review.
    """
    names = [name for name in (sweep.get("sweeps") or ["linking"]) if name in ("linking", "threshold")]
    kept: list[str] = []
    first_difference = None
    for name in names:
        view = _sweep_view(sweep, name)
        if _check_same(document, view):
            kept.append(name)
        elif first_difference is None:
            first_difference = _check_mismatch_sentence(document, view)
    if names and not kept:
        raise ValueError(first_difference or _check_mismatch_sentence(document, sweep))
    return {**sweep, "sweeps": kept}, kept, [name for name in names if name not in kept]


def methods(request: dict[str, Any]) -> dict[str, Any]:
    from .curation import apply_curation, read_curation
    from .io import _load_json_file, read_result, result_to_dict
    from .methods import methods_paragraph

    result = read_result(request["result_path"])
    document = _load_json_file(request["result_path"], label="result")
    if document.get("schema") == "mtrack.viewer.v1":
        document = document["result"]
    if request.get("curation_path"):
        curated = apply_curation(result, read_curation(request["curation_path"]))
        updated = result_to_dict(curated)
        # Describe the recorded original software/settings, plus the replayed review.
        document = {**document, "qc": updated["qc"], "tracks": updated["tracks"], "summary": updated["summary"]}
    sweep = request.get("linking_check")
    quoted = left_out = None
    if sweep is not None:
        sweep, quoted, left_out = _check_for_result(document, sweep)
    out = {"schema": "mtrack.mcp.methods.v1", "paragraph": methods_paragraph(document, check=sweep),
           "trust": document.get("qc", {}).get("trust")}
    if quoted is not None:
        out["check_sweeps"], out["check_left_out"] = quoted, left_out
    return out


def _check_mismatch_sentence(document, sweep):
    """Name the differing selection or setting without exposing hashes or field names."""
    params, source = document["params"], document["source"]
    load, detect = params.get("load") or {}, params.get("detect") or {}
    movie, options = sweep.get("movie") or {}, sweep.get("analysis_options") or {}
    selection = sweep.get("selection") or {}
    checks = [
        ("movie", sweep.get("source_sha256"), source.get("sha256")),
        ("image", selection.get("series", 0) in ((load.get("series") or {}).get("index", 0),
                                                  (load.get("series") or {}).get("name")), True),
        ("frame window", movie.get("n_frames"), source.get("n_frames")),
        ("frame window", movie.get("frame_range"), load.get("frame_range")),
        ("analysis settings", selection.get("axes_override"), load.get("axes_override")),
        ("z plane", selection.get("z_reduction"), load.get("z_reduction")),
        ("channel", movie.get("channel"), source.get("channel")),
        ("pixel size", movie.get("pixel_size_um"), source.get("pixel_size_um")),
        ("frame interval", movie.get("frame_interval_s"), source.get("frame_interval_s")),
        ("detector settings", (sweep.get("detection") or {}).get("method"), detect.get("method")),
        ("detection threshold", (sweep.get("detection") or {}).get("threshold_snr"), detect.get("threshold_snr")),
        ("software version", sweep.get("source_tree_sha256"), (params.get("execution") or {}).get("source_tree_sha256")),
    ]
    pre, link = params.get("preprocess") or {}, params.get("link") or {}
    checks.append(("analysis settings", options.get("background", "gaussian"), (pre.get("background") or {}).get("method")))
    if (pre.get("drift") or {}).get("applied") and not options.get("correct_drift", False):
        checks.append(("analysis settings", False, True))
    for option, recorded, default in (("link_method", "method", "lap_motion"), ("max_gap_frames", "max_gap_frames", 2),
                                       ("min_track_length_frames", "min_track_length_frames", 5)):
        checks.append(("linking settings", options.get(option, default), link.get(recorded)))
    if options.get("sigma_px") is not None:
        checks.append(("detector settings", options["sigma_px"], detect.get("sigma_px")))
    for key, value in (sweep.get("detector_settings") or {}).items():
        recorded = detect.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and isinstance(recorded, (int, float)):
            checks.append(("detector settings", value, value if abs(recorded - value) < 1e-5 else recorded))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            checks.append(("detector settings", value, recorded))
    contract = params.get("measurement_contract") or {}
    comet = options.get("comet_mode", True)
    orientation = options.get("orientation_source") or ("explicit_vector" if options.get("growth_direction_yx") else "net_displacement" if comet else "unresolved")
    for key, value in {"marker_mode": "comet" if comet else "labelled_tip", "coordinate_source": options.get("coordinate_source", "centroid"),
                       "projection": options.get("projection", "pca"), "orientation_source": orientation,
                       "growth_direction_yx": options.get("growth_direction_yx")}.items():
        checks.append(("analysis settings", value, contract.get(key)))
    dynamics = params.get("dynamics") or {}
    for key, default in {"pause_speed_um_min": 0.5, "n_sigma_pause": 2, "min_displacement_um": 0.5,
                         "min_segment_frames": 3, "max_internal_gap_frames": options.get("max_gap_frames", 2), "penalty_scale": 2}.items():
        checks.append(("analysis settings", options.get(key, default), dynamics.get(key)))
    checks.extend([("analysis settings", options.get("assay", "unknown"), document["qc"].get("assay")),
                   ("linking settings", (sweep.get("reference") or {}).get("linking_distance_px"), document["qc"].get("linking_distance_px"))])
    for label, checked, recorded in checks:
        if checked != recorded or (label == "movie" and recorded is None):
            detail = f" ({checked:g} against {recorded:g})" if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (checked, recorded)) else ""
            return f"This check was made with a different {label}{detail} than the result. Run mt_check again with the result's settings."
    return "This check describes the uncurated run. Use it with the original result."


def curated_movie(result: Any, source_path: str) -> Any:
    """Replay the recorded selection and corrections, including the saved drift transform."""
    import numpy as np
    from .io import load_movie, movie_sha256, refuse_other_replayed_image, replay_series
    from .preprocess import apply_drift, correct_bleach, denoise, subtract_background

    path = Path(source_path)
    if not path.is_file():
        raise ValueError("The recorded source movie cannot be read; no curated viewer was written.")
    if result.source.sha256:
        digest = movie_sha256(path)
        if digest != result.source.sha256:
            raise ValueError("The source movie SHA-256 disagrees with the recorded source; no curated viewer was written.")
    load = result.params.get("load") or {}
    pre = result.params.get("preprocess") or {}
    frames = load.get("frame_range")
    selection = slice(*frames) if frames else None
    z = load.get("source_z_index")
    if z is None:
        z = load.get("z_reduction", result.source.z_reduction)
    movie = load_movie(path, channel=load.get("channel", result.source.channel),
                       z="max" if z is None else z,
                       axes=load.get("axes_override", result.source.axes_override),
                       frame_range=selection, compute_hash=False,
                       series=replay_series(load))
    refuse_other_replayed_image(movie, result.source, load)
    expected = load.get("source_frame_indices")
    actual = list(getattr(movie.meta, "_source_frame_indices", range(movie.n_frames)))
    if movie.frames.shape != (result.source.n_frames, result.source.height_px, result.source.width_px) or (expected is not None and actual != expected):
        raise ValueError("The source movie selection disagrees with the recorded frames or image size.")
    drift = pre.get("drift") or {}
    if drift.get("applied"):
        shifts = drift.get("cumulative_shift_yx_px")
        if shifts is None:
            raise ValueError("The result records drift correction without its transform; a matching viewer cannot be reconstructed.")
        movie, _ = apply_drift(movie, np.asarray(shifts), order=drift.get("order", 1), mode=drift.get("mode", "nearest"))
    for key, function, kwargs in (
        ("bleach", correct_bleach, {}),
        ("background", subtract_background, {"radius_px": (pre.get("background") or {}).get("radius_px", 15)}),
        ("denoise", denoise, {"sigma": (pre.get("denoise") or {}).get("sigma_px", 1)}),
    ):
        record = pre.get(key)
        if not isinstance(record, dict) or "method" not in record:
            raise ValueError(f"The result does not record {key} preprocessing; a matching viewer cannot be reconstructed.")
        movie, _ = function(movie, method=record["method"], **kwargs)
    return movie


def apply(request: dict[str, Any]) -> dict[str, Any]:
    from .curation import apply_curation, read_curation
    from .io import read_result, write_csv, write_result
    from .viewer import write_bundle

    result = read_result(request["result_path"])
    movie = curated_movie(result, request["movie_path"]) if request.get("viewer_bundle_path") else None
    curated = apply_curation(result, read_curation(request["curation_path"]), drop_rejected=request.get("drop_rejected", False))
    include = not request.get("omit_detections", False)
    write_result(curated, request["output_path"], include_detections=include)
    if request.get("csv_prefix"):
        write_csv(curated, request["csv_prefix"])
    if request.get("viewer_bundle_path"):
        write_bundle(curated, request["viewer_bundle_path"], movie=movie, include_detections=include)
    return {"schema": "mtrack.mcp.curated-viewer.v1"}


#: Request keys that choose the movie's frames and calibration, shared by an
#: import and the mtrack run it is compared with.
_MOVIE_KEYS = ("axes", "z", "channel", "series", "pixel_size_um", "frame_interval_s")


def _rate_view(result: Any) -> dict[str, Any]:
    from .trust import trust_for_result

    growth = (result.summary or {}).get("growth_rate_um_min") or {}
    trust = trust_for_result(result).get("growth_rate") or {}
    # n_tracks counts the tracks the rate uses, as the reply's "1224 segments,
    # 1147 tracks" does; every imported track is n_tracks_imported.
    contributing = growth.get("n_tracks_contributing")
    return {"median_um_min": growth.get("median"), "iqr_um_min": growth.get("iqr"),
            "n_segments": growth.get("n"),
            "n_tracks": int(contributing) if isinstance(contributing, int) else None,
            "n_tracks_imported": int(result.n_tracks),
            "status": trust.get("status"), "line": trust.get("line"),
            "blocking": [item.get("code") for item in trust.get("blocking") or []],
            "caveats": [item.get("code") for item in trust.get("caveats") or []]}


def import_tracks(request: dict[str, Any]) -> dict[str, Any]:
    """Another tool's tracks measured by mtrack, checked against the movie's comets.

    Writes the result, its viewer bundle and review page. With
    ``mtrack_result_path``, or ``compare`` true (which runs mtrack on the same
    frames), the reply adds both growth rates and the tracks that match.
    """
    from .cli import track
    from .interop import compare_with_mtrack
    from .io import MovieAnswer, image_index, read_result, refuse_other_replayed_image, write_result
    from .viewer import write_bundle, write_html

    movie_options = {k: request[k] for k in _MOVIE_KEYS if k in request}
    window = frame_range(request)
    result = track(request["movie_path"], tracks=request["tracks_path"],
                   tracks_format=request.get("tracks_format", "auto"),
                   tracker={"name": request["tracker_name"], "version": request.get("tracker_version")},
                   frame_range=window, keep_movie=True, **movie_options)
    own = None
    own_path = request.get("mtrack_result_path")
    if own_path:
        own = read_result(own_path)
    elif request.get("compare"):
        own = track(request["movie_path"], frame_range=window, **movie_options)
        own_path = request["own_result_path"]
    comparison = None
    if own is not None:
        # Two images of one file share its hash: another image is the person's choice to make.
        imported_image = image_index((result.params or {}).get("load"))
        own_image = image_index((own.params or {}).get("load"))
        if result.source.sha256 and result.source.sha256 == own.source.sha256 and imported_image != own_image:
            raise MovieAnswer(
                f"mtrack's result measured image {own_image} of the file and these tracks are on "
                f"image {imported_image}; run both on the same image.",
                kind="no_such_series",
            )
        if result.source.sha256 and result.source.sha256 == own.source.sha256:
            # A result that records no image must have measured an image of this size.
            refuse_other_replayed_image(result.movie, own.source, (own.params or {}).get("load"))
        # Every refusal of the comparison comes before the first file is written.
        comparison = compare_with_mtrack(result, own)
    write_result(result, request["result_path"])
    write_bundle(result, request["viewer_bundle_path"], movie=result.movie)
    write_html(result, request["html_path"], movie=result.movie)
    if own is not None and not request.get("mtrack_result_path"):
        write_result(own, own_path)
    read = (result.params.get("link") or {}).get("tracks_read") or {}
    detect = result.params.get("detect") or {}
    series = (result.params.get("load") or {}).get("series")
    return {
        "schema": "mtrack.mcp.import-tracks.v1",
        "tracker": {"name": request["tracker_name"], "version": request.get("tracker_version")},
        "tracks_format": read.get("format") or request.get("tracks_format", "auto"),
        **({"series": series} if series and series["count"] > 1 else {}),
        "columns_read_as": read.get("columns_read_as"),
        "calibration": {"pixel_size_um": result.calib.pixel_size_um,
                        "frame_interval_s": result.calib.frame_interval_s,
                        "source": {"pixel_size": getattr(result.calib, "pixel_size_source", None),
                                   "frame_interval": getattr(result.calib, "frame_interval_source", None)}},
        "growth_rate": _rate_view(result),
        "signal_at_points": (detect.get("position_check") or {}).get("signal_as_given"),
        "movie_comets": (result.qc or {}).get("movie_comets"),
        "n_splits_cut": read.get("n_splits_cut", 0), "n_merges_cut": read.get("n_merges_cut", 0),
        "n_tracks_supplied": read.get("n_tracks_supplied"),
        "min_track_length_frames": (result.params.get("link") or {}).get("min_track_length_frames"),
        "comparison": comparison,
        "mtrack_result_path": own_path,
        "result_path": request["result_path"], "viewer_bundle_path": request["viewer_bundle_path"],
        "html_path": request["html_path"],
    }


def export(request: dict[str, Any]) -> dict[str, Any]:
    """A finished result written for another tool."""
    from .interop import export_tracks
    from .io import read_result

    result = read_result(request["result_path"])
    imagej = request["to"] == "imagej"
    path = export_tracks(
        result, request["to"], request["output_path"], result_path=request["result_path"],
        movie_path=request.get("movie_path"), no_movie=request.get("no_movie", False),
        marks=request.get("marks_path"), kymographs=request.get("kymograph_paths", ()),
    )
    files = sorted(str(p) for p in Path(path).iterdir()) if Path(path).is_dir() else [str(path)]
    pts = result.points
    observed = 0 if pts is None or pts.empty else int((~pts["gap"].astype(bool)).sum()) if "gap" in pts else int(len(pts))
    src = result.source
    # Positions are in the image as mtrack read it: a chosen channel, z plane
    # or axis order must be applied to the raw movie before overlaying them.
    # Channel 0 and a z projection count only where the movie has that axis;
    # an older result without its raw axes names only what differs from the default.
    channel = int(getattr(src, "channel", 0) or 0)
    z = getattr(src, "z_reduction", None)
    raw = str(getattr(src, "raw_axes", None) or "").upper()
    has_c, has_z = ("C" in raw, "Z" in raw) if raw else (channel != 0, z not in (None, "max"))
    selection = {"channel": channel if has_c else None, "z": z if has_z else None,
                 "axes": getattr(src, "axes_override", None)}
    recorded = ((result.params or {}).get("load") or {}).get("series")
    if isinstance(recorded, dict) and recorded.get("count", 1) > 1:
        selection["series"] = recorded.get("index")
    # The result names its movie but not the folder: look beside the result
    # and in the working folder, so a viewer can open the movie with the tracks.
    from .movie_find import find_movie, missing_movie_line

    near = [request["result_path"]]
    movie = None if imagej else find_movie(getattr(src, "filename", None), getattr(src, "sha256", None), near)
    return {"schema": "mtrack.mcp.export.v1", "to": request["to"], "path": str(path),
            "files": files[:12], "n_files": len(files), "n_tracks": int(result.n_tracks),
            "n_points": observed, "selection": selection,
            "movie_path": None if movie is None else str(movie),
            "movie_missing": None if imagej or movie is not None or not getattr(src, "filename", None)
            else missing_movie_line(src.filename, how="open it in the same viewer")}


def _check_series_text(request: dict[str, Any]) -> None:
    """Answer a malformed series, as ``index:-1``, in the command line's words."""
    from .io import MovieAnswer, _normalise_series

    if request.get("series") is None:
        return
    try:
        _normalise_series(request["series"])
    except ValueError as malformed:
        raise MovieAnswer(str(malformed), kind="no_such_series") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("suggest", "check", "methods", "apply", "import_tracks", "export"))
    parser.add_argument("--request")
    parser.add_argument("--result", dest="result_path")
    parser.add_argument("--curation", dest="curation_path")
    parser.add_argument("--output", dest="output_path")
    parser.add_argument("--viewer-bundle", dest="viewer_bundle_path")
    parser.add_argument("--movie", dest="movie_path")
    parser.add_argument("--csv", dest="csv_prefix")
    parser.add_argument("--drop-rejected", action="store_true")
    parser.add_argument("--no-detections", action="store_true", dest="omit_detections")
    args = parser.parse_args()
    from .io import _load_json_file

    if args.action == "apply":
        required = ("result_path", "curation_path", "output_path", "viewer_bundle_path", "movie_path")
        if not all(getattr(args, key) for key in required):
            parser.error("apply requires --result, --curation, --output, --viewer-bundle and --movie")
        request = {key: value for key, value in vars(args).items() if key not in {"action", "request"} and value is not None}
    else:
        if not args.request:
            parser.error("--request is required")
        request = _load_json_file(args.request, label="connector request")
    from .io import MovieAnswer, _AmbiguousAxes

    try:
        _check_series_text(request)
        value = {"suggest": suggest, "check": check, "methods": methods, "apply": apply,
                 "import_tracks": import_tracks, "export": export}[args.action](request)
    except (MovieAnswer, _AmbiguousAxes) as answer:
        from .cli import print_answer

        raise SystemExit(print_answer(answer)) from None
    print(json.dumps(value, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

"""Measure microtubule growth and dynamics in time-lapse movies.

Quick start::

    import mtrack
    res = mtrack.track("eb3_tirf.tif", pixel_size_um=0.107, frame_interval_s=2.0)
    mtrack.write_result(res, "tracking.json")
    mtrack.write_csv(res, "tracking")

Public names are resolved lazily through :pep:`562` module ``__getattr__``.
Importing ``mtrack`` loads only the modules a caller uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.1.1"

#: Public name -> (submodule, attribute). Kept explicit rather than star-imported
#: so ``dir(mtrack)`` is accurate before anything has been loaded.
_EXPORTS: dict[str, tuple[str, str]] = {
    # types
    "AnalysisRegion": ("types", "AnalysisRegion"),
    "Calibration": ("types", "Calibration"),
    "Movie": ("types", "Movie"),
    "Result": ("types", "Result"),
    "SourceMeta": ("types", "SourceMeta"),
    "Flag": ("types", "Flag"),
    "GroundTruth": ("types", "GroundTruth"),
    "Kymograph": ("types", "Kymograph"),
    "DETECTION_COLUMNS": ("types", "DETECTION_COLUMNS"),
    "POINT_COLUMNS": ("types", "POINT_COLUMNS"),
    "TRACK_STAT_COLUMNS": ("types", "TRACK_STAT_COLUMNS"),
    "SEGMENT_COLUMNS": ("types", "SEGMENT_COLUMNS"),
    "SCHEMA_KYMOGRAPH": ("types", "SCHEMA_KYMOGRAPH"),
    "SCHEMA_KYMOGRAPH_REVIEW": ("types", "SCHEMA_KYMOGRAPH_REVIEW"),
    "SCHEMA_ROUNDTRIP": ("types", "SCHEMA_ROUNDTRIP"),
    "SCHEMA_REGIONS": ("types", "SCHEMA_REGIONS"),
    # registered segmentation membership (no model inference)
    "RegionLabels": ("regions", "RegionLabels"),
    "assign_regions": ("regions", "assign_regions"),
    "labels_from_masks": ("regions", "labels_from_masks"),
    "load_region_labels": ("regions", "load_region_labels"),
    # io
    "load_movie": ("io", "load_movie"),
    "write_result": ("io", "write_result"),
    "read_result": ("io", "read_result"),
    "write_csv": ("io", "write_csv"),
    "to_napari": ("io", "to_napari"),
    "to_ctc": ("io", "to_ctc"),
    "to_trackmate_csv": ("io", "to_trackmate_csv"),
    # preprocess
    "subtract_background": ("preprocess", "subtract_background"),
    "correct_bleach": ("preprocess", "correct_bleach"),
    "estimate_drift": ("preprocess", "estimate_drift"),
    "estimate_drift_with_report": ("preprocess", "estimate_drift_with_report"),
    "apply_drift": ("preprocess", "apply_drift"),
    "denoise": ("preprocess", "denoise"),
    # detect
    "detect_spots": ("detect", "detect_spots"),
    "suggest_params": ("detect", "suggest_params"),
    "find_threshold_knee": ("detect", "find_threshold_knee"),
    # link. NOTE: the *function* ``link`` is deliberately NOT re-exported at
    # package level, because ``mtrack.link`` is already the submodule and one
    # name cannot be both. Letting the function win would make
    # ``from mtrack import link`` return a different object depending on whether
    # anything had imported ``mtrack.link`` first — an import-order-dependent API
    # is worse than a slightly longer one. Use ``mtrack.link.link(...)`` or
    # ``from mtrack.link import link``. The pipeline entry point most users
    # actually want is ``mtrack.track()``.
    "link_detections": ("link", "link"),
    "filter_tracks": ("link", "filter_tracks"),
    "track_statistics": ("link", "track_statistics"),
    "speed_to_px_per_frame": ("link", "speed_to_px_per_frame"),
    # pipeline
    "track": ("cli", "track"),
    "main": ("cli", "main"),
    # kymographs
    "line_kymograph": ("filaments", "line_kymograph"),
    "track_kymograph": ("filaments", "track_kymograph"),
    "auto_kymograph_lines": ("filaments", "auto_kymograph_lines"),
    "MAX_FLOAT_CELLS_PER_ROI": ("kymograph", "MAX_FLOAT_CELLS_PER_ROI"),
    "build_kymograph_document": ("kymograph", "build_document"),
    "read_kymograph_document": ("kymograph", "read_document"),
    "validate_kymograph_document": ("kymograph", "validate_document"),
    "write_kymograph_document": ("kymograph", "write_document"),
    "write_kymograph_html": ("kymograph", "write_html"),
    "write_gallery_html": ("gallery", "write_html"),
    "write_kymograph_measurements_csv": (
        "kymograph",
        "write_measurements_csv",
    ),
    "write_kymograph_auto_segments_csv": (
        "kymograph",
        "write_auto_segments_csv",
    ),
    "apply_kymograph_review": ("kymograph", "apply_review"),
    "recompute_kymograph_measurements": ("kymograph", "recompute_measurements"),
}

#: Submodules reachable as ``mtrack.<name>``. The ones after ``cli`` are owned by
#: other parts of the project and may legitimately not exist yet; accessing one
#: that is absent raises AttributeError naming it, which is a far better failure
#: than a broken package import.
_SUBMODULES = (
    "types", "io", "preprocess", "detect", "link", "cli",
    "synth", "validate", "dynamics", "qc", "trust", "check", "filaments", "kymograph", "viewer",
    "curation", "datasets", "isbi", "roundtrip", "hybrid", "regions", "region_viewer",
    "gallery", "table", "app_tools", "methods",
    "biology", "marker_guess", "axis_guess",
    "kymo_auto", "batch_biology", "interop",
    "compare", "events", "kymo_lines", "planes", "volume", "movie_find",
    "imagej", "look", "marks",
)

__all__ = sorted(set(_EXPORTS) | set(_SUBMODULES) | {"__version__"})


def __getattr__(name: str) -> Any:
    import importlib

    # Submodules are checked first: a submodule name must always resolve to the
    # module, or ``from . import link`` inside the package would hand a caller the
    # re-exported function instead.
    if name in _EXPORTS and name not in _SUBMODULES:
        module_name, attr = _EXPORTS[name]
        module = importlib.import_module(f".{module_name}", __name__)
        value = getattr(module, attr)
        globals()[name] = value  # cache, so the lookup happens once
        return value

    if name in _SUBMODULES:
        try:
            module = importlib.import_module(f".{name}", __name__)
        except ModuleNotFoundError as exc:
            # Only translate absence of the requested module.  A missing
            # dependency *inside* a real mtrack module is a broken installation
            # and must retain its original traceback/name instead of being
            # disguised as an optional feature.
            if exc.name != f"{__name__}.{name}":
                raise
            raise AttributeError(
                f"mtrack.{name} is unavailable: {exc}. "
                f"(Optional submodules: "
                f"{', '.join(_SUBMODULES[_SUBMODULES.index('cli') + 1:])})"
            ) from exc
        globals()[name] = module
        return module

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return __all__


if TYPE_CHECKING:  # pragma: no cover - import-time cost avoided at runtime
    from .cli import main, track  # noqa: F401
    from .detect import detect_spots, suggest_params  # noqa: F401
    from .io import (  # noqa: F401
        load_movie,
        read_result,
        to_ctc,
        to_napari,
        to_trackmate_csv,
        write_csv,
        write_result,
    )
    from .link import (  # noqa: F401
        filter_tracks,
        link,
        speed_to_px_per_frame,
        track_statistics,
    )
    from .preprocess import (  # noqa: F401
        apply_drift,
        correct_bleach,
        denoise,
        estimate_drift,
        subtract_background,
    )
    from .regions import (  # noqa: F401
        RegionLabels,
        assign_regions,
        labels_from_masks,
        load_region_labels,
    )
    from .types import (  # noqa: F401
        DETECTION_COLUMNS,
        POINT_COLUMNS,
        SEGMENT_COLUMNS,
        TRACK_STAT_COLUMNS,
        AnalysisRegion,
        Calibration,
        Flag,
        GroundTruth,
        Kymograph,
        Movie,
        Result,
        SCHEMA_KYMOGRAPH,
        SCHEMA_KYMOGRAPH_REVIEW,
        SCHEMA_REGIONS,
        SourceMeta,
    )

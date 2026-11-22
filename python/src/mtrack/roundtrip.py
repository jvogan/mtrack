"""The offline round trip: simulate a movie, track it, score it against truth.

Why this module exists
----------------------
``AGENTS.md``: *ground truth or it didn't happen*. Every other entry point in
this package answers "what does this movie contain?", and none of them can
answer "and was that right?" — real data has no key. :mod:`mtrack.synth`
manufactures a movie whose answer is known exactly and :mod:`mtrack.validate`
scores a result against it; this module is the one call that does both and
prints the comparison, so someone with a fresh clone and no data can see the
tool measure something whose true value is already on the screen.

It needs no network, no files and no licence decision. That is the point: the
smallest permissive real EB movie this project knows of is 12 MB and carries no
calibration, so without this a first run costs a download, a licence read and a
cache.

What it will not do
-------------------
Report an agreement the tracking run does not support. If the run's own QC
withholds a speed — ``linking_too_permissive`` fires, or an axis of the
calibration is unknown — the agreement is withheld too, with the same reasons.
A demo that prints a confident number where the product prints a refusal
teaches the opposite of the truth.

Nor will it present one movie as an accuracy. The difference between truth and
recovery is printed beside the standard error of each mean, so a reader can see
whether the agreement is resolvable at all from a single field of view. On the
``realistic_tirf`` preset that resolution is around 0.4 µm/min, i.e. ~3%, which
is the same size as the difference itself at most seeds.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .qc import reportable_summary
from .types import SCHEMA_ROUNDTRIP

__all__ = [
    "DEFAULT_PRESET",
    "WRONG_PIXEL_SIZE_FACTOR",
    "run",
    "write_document",
    "summarise",
]

#: The preset a caller gets when they name none.
#:
#: Not ``easy``, despite the name. ``easy`` is a *detector* sanity floor — 6
#: comets at SNR 15 — and at that sparsity the linker's automatic gate comes out
#: at 12.4 px against a 95th-percentile observed step of 6.2 px, so
#: ``linking_too_permissive`` fires and the run correctly reports no speed at
#: all. That is the right behaviour and the worst possible first impression: a
#: preset called "easy" that returns nothing. ``realistic_tirf`` is the working
#: reference and it produces a rate.
DEFAULT_PRESET = "realistic_tirf"

#: How wrong the deliberately-wrong calibration is, in the third state of
#: ``strip_calibration``. Exactly 2x, because a doubled pixel size doubles every
#: rate and the arithmetic is then visible without doing any: whatever the
#: correct answer was, this one is twice it.
WRONG_PIXEL_SIZE_FACTOR = 2.0


def _preflight_output_leaves(
    directory: Path,
    planned: list[str],
    *,
    overwrite: bool,
) -> None:
    """Reject unsafe fixed output leaves before any simulation work starts."""
    existing: list[Path] = []
    for name in planned:
        destination = directory / name
        try:
            info = os.lstat(destination)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise FileExistsError(
                f"refusing unsafe output symlink: {destination}. Remove the "
                "link or choose another output directory."
            )
        if not stat.S_ISREG(info.st_mode):
            raise FileExistsError(
                f"refusing non-regular output leaf: {destination}. Remove it "
                "or choose another output directory."
            )
        if info.st_nlink > 1:
            raise FileExistsError(
                f"refusing multiply-linked output file: {destination}. "
                "Replacing it could modify an unrelated hardlink target."
            )
        existing.append(destination)
    if existing and not overwrite:
        raise FileExistsError(
            "output exists: "
            + ", ".join(os.fspath(path) for path in existing)
            + ". Re-run with --overwrite (overwrite=True in Python) to replace "
            "it, or choose another output directory."
        )


_ALL_OUTPUT_NAMES = (
    "movie.tif",
    "groundtruth.json",
    "synth.json",
    "result.json",
    "result.viewer.json",
    "movie_uncalibrated.tif",
    "result_no_calibration.json",
    "result_correct_calibration.json",
    "result_wrong_pixel_size.json",
)


def _planned_output_names(
    *,
    do_track: bool,
    viewer_bundle: bool,
    strip_calibration: bool,
    receipt: bool,
) -> list[str]:
    """Fixed leaves produced by one requested round-trip generation."""
    planned = ["movie.tif", "groundtruth.json"]
    if receipt:
        planned.append("synth.json")
    if do_track:
        planned.append("result.json")
        if viewer_bundle:
            planned.append("result.viewer.json")
    if strip_calibration:
        planned += [
            "movie_uncalibrated.tif",
            "result_no_calibration.json",
            "result_correct_calibration.json",
            "result_wrong_pixel_size.json",
        ]
    return planned

#: The four simulator fields this surface exposes. The other ~49 stay in
#: :class:`mtrack.synth.SimParams`, reachable from Python. Two of them are the
#: calibration axes, which are here because they are what the whole calibration
#: lesson is about; the other two move the difficulty along the axes a reader
#: will ask about first — how bright, and how crowded.
OVERRIDES = ("snr", "n_microtubules", "pixel_size_um", "frame_interval_s")


def _stats(values: np.ndarray) -> dict[str, Any]:
    """Mean, sd, median, n and the standard error of the mean.

    ``sem`` is the field that keeps this honest. A single movie is one sample of
    a growth-rate distribution whose spread is several µm/min, so its mean is
    known to roughly ``sd / sqrt(n)`` and no better. Reporting a difference
    without it invites reading a 0.4% agreement as 0.4% accuracy.
    """
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return {"mean": None, "sd": None, "median": None, "n": 0, "sem": None}
    sd = float(finite.std(ddof=1)) if finite.size > 1 else 0.0
    return {
        "mean": float(finite.mean()),
        "sd": sd,
        "median": float(np.median(finite)),
        "n": int(finite.size),
        "sem": float(sd / math.sqrt(finite.size)) if finite.size > 1 else None,
    }


def _truth_growth_rates(gt: Any) -> tuple[np.ndarray, str]:
    """The true growth rates of one simulated movie, and where they came from.

    **Not** ``params["growth_rate_um_min"]``. That is the mean of the
    distribution episodes are *drawn from*, not the mean of the episodes this
    seed actually produced, and the two differ by several percent on a movie
    with ~100 episodes. Nor is it the speed of every segment: ``gt.segments``
    holds growth, pause and shrink alike, and a filter that lets the ~30 µm/min
    shrink rows through doubles the answer.

    ``truth_dynamics`` is preferred because it is computed in continuous time
    over every episode inside the observed interval, including episodes that
    begin and end between two frames. ``gt.segments`` deliberately drops those
    — nothing invisible to a tracker should be demanded of one — which removes
    an episode while removing almost no exposure time. The two agree to about
    0.03% on ``realistic_tirf``; the segments table is the documented fallback
    for a ground truth that carries no ``truth_dynamics`` block, such as one
    read back from a curated file.
    """
    truth = gt.params.get("truth_dynamics") or {}
    rates = np.asarray(truth.get("growth_rates_um_min", []), dtype=float)
    if rates.size:
        return rates, "simulator continuous-time growth episodes"
    if gt.segments is not None and not gt.segments.empty:
        growth = gt.segments[gt.segments["kind"] == "growth"]
        return (
            growth["speed_um_min"].to_numpy(dtype=float),
            "ground-truth segments with kind == 'growth'",
        )
    return np.zeros(0), "no growth episodes in this ground truth"


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_record(
    path: Path, key: str, role: str, schema: Optional[str] = None
) -> dict[str, Any]:
    """One written file, named twice.

    ``key`` is a stable identifier a program matches on; ``role`` is the
    sentence a person reads. They are separate fields because a consumer that
    had to recognise the movie by its prose would break the first time the
    prose was improved.
    """
    return {
        "key": key,
        "role": role,
        "path": os.fspath(path),
        "bytes": int(path.stat().st_size),
        "sha256": _sha256(path),
        **({"schema": schema} if schema else {}),
    }


def _agreement(result: Any, gt: Any) -> dict[str, Any]:
    """Truth against recovery, scored by :func:`mtrack.validate.score`.

    The scorer is the same one ``scripts/benchmark.py`` and
    ``docs/VALIDATION.md`` use, deliberately: a demo that scored itself with its
    own private arithmetic would be measuring a second implementation, and any
    disagreement between the two would be invisible in exactly the place a
    reader is deciding whether to trust the first.
    """
    from . import validate as _validate
    from .trust import trust_for_result, withheld_sentences

    scored = _validate.score(result, gt)
    biology = scored["biology"]
    truth_rates, truth_source = _truth_growth_rates(gt)

    recovered_rates = np.zeros(0)
    if result.segments is not None and not result.segments.empty:
        growth = result.segments[result.segments["kind"] == "growth"]
        if "counts_for_growth_rate" in growth.columns:
            # The segments the summary's growth rate counts.
            growth = growth[growth["counts_for_growth_rate"].fillna(False).astype(bool)]
        recovered_rates = growth["speed_um_min"].to_numpy(dtype=float)

    truth_stats = _stats(truth_rates)
    recovered_stats = _stats(recovered_rates)
    # `qc.trust` decides, through the one rule every surface shares
    # (`mtrack.trust`); this list is its blocking reasons as sentences.
    trust = trust_for_result(result)
    withheld = withheld_sentences(trust["growth_rate"])
    # The event rates have their own trust; a withheld growth rate withholds
    # them too, because its reasons are reasons about the tracks.
    events_withheld = bool(withheld) or trust["event_rates"]["status"] == "withheld"
    if withheld:
        # Every *rate* the run produced is suppressed, not only the one the
        # command line prints, because the reasons are reasons about rates:
        # an unknown pixel size or unestablished correspondences invalidate the
        # comet-disappearance frequency exactly as they invalidate the speed.
        # The counts survive — how many segments there were is a fact about the
        # run, not a quantity in physical units.
        for key in ("mean", "sd", "median", "sem"):
            recovered_stats[key] = None

    difference = None
    relative = None
    resolvable = None
    if not withheld and truth_stats["mean"] and recovered_stats["mean"]:
        difference = recovered_stats["mean"] - truth_stats["mean"]
        relative = difference / truth_stats["mean"]
        # Whether the difference is bigger than what one field of view can
        # resolve. Both means are sample means of spread-out distributions, so
        # the comparison has to clear the combined standard error before it says
        # anything about the method rather than about this seed.
        sems = [s for s in (truth_stats["sem"], recovered_stats["sem"]) if s]
        if sems:
            resolvable = bool(abs(difference) > math.hypot(*sems) if len(sems) == 2
                              else abs(difference) > sems[0])

    return {
        "growth_rate_um_min": {
            "truth": {**truth_stats, "source": truth_source},
            "recovered": {
                **recovered_stats,
                "source": biology.get("growth_rate_source"),
            },
            "difference_um_min": difference,
            "relative_error": relative,
            "difference_exceeds_standard_error": resolvable,
            # Also suppressed when the rate is withheld: the KS statistic
            # compares the shape of the very distribution the flags have just
            # disowned, so quoting it would smuggle the disowned measurement
            # back in as a goodness-of-fit.
            "ks_statistic": (
                None if withheld else _finite(biology.get("growth_rate_ks_stat"))
            ),
            "ks_pvalue": (
                None if withheld else _finite(biology.get("growth_rate_ks_pvalue"))
            ),
        },
        # The limitation this whole package is built around, with a number on it.
        # Every field here is `mtrack.validate`'s, because the denominators are
        # the easy thing to get wrong: a catastrophe frequency is events over
        # *growth* time, terminations include ends forced by the field edge, and
        # a comet vanishing is neither of those.
        "catastrophe_per_min": {
            "true_spontaneous": _finite(biology.get("catastrophe_freq_per_min_true")),
            "true_growth_terminations": _finite(
                biology.get("growth_termination_freq_per_min_true")
            ),
            "recovered_comet_disappearances": (
                None if events_withheld
                else _finite(biology.get("comet_disappearance_freq_per_min_est"))
            ),
            # What a reader's own number would be wrong by if they wrote the
            # measured disappearance rate down as a catastrophe frequency.
            "recovered_over_true_catastrophe": (
                None if events_withheld else _ratio(
                    biology.get("comet_disappearance_freq_per_min_est"),
                    biology.get("catastrophe_freq_per_min_true"),
                )
            ),
            # How much of that gap is biology and geometry rather than tracking:
            # growth episodes that ended at the field edge or the length cap are
            # terminations, and no tracker turns them into catastrophes.
            "termination_over_catastrophe_ratio_true": _finite(
                biology.get("termination_over_catastrophe_ratio_true")
            ),
        },
        "detection": {
            "recall": _finite(scored.get("recall")),
            "precision": _finite(scored.get("precision")),
            "f1": _finite(scored.get("f1")),
            "localisation_rmse_px": _finite(scored.get("localisation_rmse_px")),
            "match_radius_px": _finite(scored["config"]["match_radius_px"]),
        },
        "tracking": {
            "track_purity": _finite(scored.get("track_purity")),
            "target_effectiveness": _finite(scored.get("target_effectiveness")),
            "mota": _finite(scored.get("mota")),
            "idf1": _finite(scored.get("idf1")),
        },
        "withheld_because": withheld,
    }


def _finite(value: Any) -> Optional[float]:
    """Numbers only, and only real ones. NaN is absence, and says so as null."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _ratio(numerator: Any, denominator: Any) -> Optional[float]:
    """``numerator / denominator``, or null when either is missing or zero."""
    top, bottom = _finite(numerator), _finite(denominator)
    if top is None or not bottom:
        return None
    return top / bottom


def _reported_path_speed(result: Any, withheld: list[str]) -> Optional[float]:
    """Return the QC-qualified path-speed headline, or an explicit refusal."""
    if withheld:
        return None
    summary = reportable_summary(result)
    return _finite(
        summary.get("median_path_speed_um_min", summary.get("median_speed_um_min"))
    )


def _qc_flags(result: Any) -> list[dict[str, str]]:
    return [
        {"level": flag.level, "code": flag.code, "message": flag.message}
        for flag in result.flags
    ]


def _track_synthetic(movie: Any, keep_movie: bool) -> Any:
    """Run the shipped pipeline exactly as ``mtrack track`` would.

    No parameters are passed. A demo that tuned the tracker for its own movie
    would be showing what the tracker can be made to do, not what it does — and
    the numbers below are the whole product here.
    """
    from .cli import track as _track

    return _track(movie, keep_movie=keep_movie)


def _write_result_files(
    result: Any, directory: Path, stem: str, viewer_bundle: bool
) -> list[dict[str, Any]]:
    from .io import write_result as _write_result

    written = [
        _file_record(
            _write_result(result, directory / f"{stem}.json"),
            stem,
            "what mtrack measured, in the shipped result format",
            "mtrack.result.v1",
        )
    ]
    if viewer_bundle:
        from .viewer import write_bundle as _write_bundle

        path, _bytes = _write_bundle(
            result, directory / f"{stem}.viewer.json", movie=result.movie
        )
        written.append(
            _file_record(
                path,
                f"{stem}_viewer",
                "the same result with the frames in it, for the viewer",
                "mtrack.viewer.v1",
            )
        )
    return written


def _uncalibrated_copy(movie: Any, path: Path) -> Path:
    """The same pixels, written with no scale of any kind attached.

    Deliberately byte-for-byte identical in its image data to the calibrated
    file beside it, so the only thing that differs between the two runs is the
    metadata — which is the entire lesson.
    """
    import tifffile

    path.parent.mkdir(parents=True, exist_ok=True)
    frames = np.clip(np.rint(movie.frames), 0, np.iinfo(np.uint16).max)
    tifffile.imwrite(str(path), frames.astype(np.uint16), software="mtrack.synth")
    return path


def _calibration_experiment(
    movie: Any,
    directory: Path,
    truth_pixel_size_um: float,
    truth_frame_interval_s: float,
) -> dict[str, Any]:
    """Track one movie three times, changing only what it claims a pixel is.

    The three states are not a demonstration that mtrack is careful. Two of them
    are, and the third is the opposite: with a pixel size that is simply wrong,
    every rate is wrong by the same factor and nothing in the movie can say so,
    because no measurement inside an image carries a length scale. That state
    exists here so a reader meets it on data whose right answer they already
    know, rather than on their own.
    """
    from .cli import track as _track
    from .trust import trust_for_result, withheld_sentences
    from .io import load_movie as _load_movie, write_result as _write_result

    stripped = _uncalibrated_copy(movie, directory / "movie_uncalibrated.tif")
    files = [
        _file_record(
            stripped,
            "movie_uncalibrated",
            "the same pixels as movie.tif, with the calibration removed",
        )
    ]
    states: list[dict[str, Any]] = []

    plans = (
        ("no_calibration", None, None, "movie_uncalibrated.tif as written, no metadata"),
        (
            "correct_calibration",
            truth_pixel_size_um,
            truth_frame_interval_s,
            "the values the simulator used",
        ),
        (
            "wrong_pixel_size",
            truth_pixel_size_um * WRONG_PIXEL_SIZE_FACTOR,
            truth_frame_interval_s,
            f"{WRONG_PIXEL_SIZE_FACTOR:g}x the true pixel size, supplied by hand",
        ),
    )
    for name, pixel_size_um, frame_interval_s, note in plans:
        loaded = _load_movie(
            stripped,
            # This file is written by this function from a known synthetic
            # time series.  Its deliberately calibration-free TIFF metadata
            # reports the leading dimension as an unknown Q axis, so declare
            # the interpretation instead of relying on the loader to invent
            # time from shape.
            axes="TYX",
            pixel_size_um=pixel_size_um,
            frame_interval_s=frame_interval_s,
            compute_hash=False,
        )
        result = _track(loaded)
        withheld = withheld_sentences(trust_for_result(result)["growth_rate"])
        files.append(
            _file_record(
                _write_result(result, directory / f"result_{name}.json"),
                f"result_{name}",
                f"result for the {name} state",
                "mtrack.result.v1",
            )
        )
        states.append(
            {
                "state": name,
                "note": note,
                "pixel_size_um": result.calib.pixel_size_um if not withheld else None,
                "frame_interval_s": (
                    result.calib.frame_interval_s if not withheld else None
                ),
                "pixel_size_calibration": result.qc.get("pixel_size_calibration"),
                "frame_interval_calibration": result.qc.get(
                    "frame_interval_calibration"
                ),
                "median_speed_um_min": _reported_path_speed(result, withheld),
                "withheld_because": withheld,
                "qc_flag_codes": [flag.code for flag in result.flags],
            }
        )

    correct = states[1]["median_speed_um_min"]
    wrong = states[2]["median_speed_um_min"]
    return {
        "states": states,
        "files": files,
        "wrong_over_correct": (
            wrong / correct if correct and wrong else None
        ),
        # Whether the wrong run is distinguishable from the right one by
        # anything the tool emits. Computed rather than asserted, because if a
        # future QC flag ever does catch this, the text below must stop claiming
        # it cannot.
        "flags_identical_to_correct": (
            sorted(states[1]["qc_flag_codes"]) == sorted(states[2]["qc_flag_codes"])
        ),
    }


def _run_into_directory(
    preset: str = DEFAULT_PRESET,
    output_dir: str | os.PathLike[str] = ".",
    *,
    seed: Optional[int] = None,
    snr: Optional[float] = None,
    n_microtubules: Optional[int] = None,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    do_track: bool = True,
    viewer_bundle: bool = True,
    strip_calibration: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Simulate a movie with known truth, track it, and score the result.

    Parameters
    ----------
    preset
        A name from :data:`mtrack.synth.PRESETS`. Defaults to
        :data:`DEFAULT_PRESET`.
    output_dir
        Directory for every file written. Created if absent.
    seed
        Simulator seed. Omitted, the preset's own seed is used and reported.
        One seed is one movie, not one measurement of a fixed movie: changing it
        changes both the truth and the recovery.
    snr, n_microtubules, pixel_size_um, frame_interval_s
        The four simulator overrides this surface exposes; see :data:`OVERRIDES`.
    do_track
        Run the tracker and score it. On by default — the round trip is the
        point, and a movie nobody tracked demonstrates nothing.
    viewer_bundle
        Also write an ``mtrack.viewer.v1`` bundle carrying the frames, so the
        run can be looked at as well as read.
    strip_calibration
        Additionally write the identical movie with its calibration metadata
        removed and track it three ways: uncalibrated, correctly calibrated, and
        with a deliberately wrong pixel size. Costs two further tracking runs.
    overwrite
        Replace files already in ``output_dir``.

    Returns
    -------
    dict
        An ``mtrack.synth.v1`` document. Pass it to :func:`summarise` for the
        human report or to :func:`write_document` to put it on disk.
    """
    from . import synth as _synth

    if preset not in _synth.PRESETS:
        raise ValueError(
            f"unknown preset {preset!r}; available: {', '.join(sorted(_synth.PRESETS))}"
        )
    if strip_calibration and not do_track:
        # The calibration experiment *is* three tracking runs. Silently running
        # them under a flag that says not to track would be the surprise.
        raise ValueError(
            "strip_calibration compares what three calibrations do to a "
            "reported rate, which takes three tracking runs; it cannot be "
            "combined with do_track=False (--no-track)."
        )
    overrides = {
        "seed": seed,
        "snr": snr,
        "n_microtubules": n_microtubules,
        "pixel_size_um": pixel_size_um,
        "frame_interval_s": frame_interval_s,
    }
    supplied = {k: v for k, v in overrides.items() if v is not None}

    # Resolved, because every path this run prints is meant to be pasted into
    # another tool. A relative one is only usable from the directory the command
    # happened to be run in, which is not stated anywhere in the output.
    directory = Path(output_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    # This private worker writes a complete generation into a caller-owned
    # staging directory.  It does not write the CLI receipt; the outer
    # transaction adds that only after every scientific artifact exists.
    planned = _planned_output_names(
        do_track=do_track,
        viewer_bundle=viewer_bundle,
        strip_calibration=strip_calibration,
        receipt=False,
    )
    _preflight_output_leaves(directory, planned, overwrite=overwrite)

    params = _synth.preset_params(preset)
    movie, gt, clean = _synth.simulate_with_clean(params, **supplied)
    realised_snr = _synth.measured_snr(movie, clean, gt)
    del clean

    movie_record = _file_record(
        _synth.write_movie(movie, directory / "movie.tif"),
        "movie",
        "the movie, with its calibration in the TIFF",
    )
    # The truth names the bytes of the movie written beside it, so a result of
    # another movie of the same size and length is refused against it.
    from dataclasses import replace as _replace  # noqa: PLC0415

    gt = _replace(gt, source=_replace(gt.source, sha256=movie_record["sha256"]))
    files = [
        movie_record,
        _file_record(
            _synth.write_groundtruth(gt, directory / "groundtruth.json"),
            "groundtruth",
            "every true comet position and growth episode",
            "mtrack.groundtruth.v1",
        ),
    ]

    truth_rates, truth_source = _truth_growth_rates(gt)
    truth_dynamics = gt.params.get("truth_dynamics") or {}
    document: dict[str, Any] = {
        "schema": SCHEMA_ROUNDTRIP,
        "mtrack_version": _mtrack_version(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "preset": preset,
        "seed": int(gt.seed),
        "seed_source": "supplied" if seed is not None else f"preset {preset!r} default",
        "overrides": {key: supplied.get(key) for key in OVERRIDES},
        "movie": {
            "n_frames": int(movie.n_frames),
            "height_px": int(movie.shape_yx[0]),
            "width_px": int(movie.shape_yx[1]),
            "pixel_size_um": float(movie.calib.pixel_size_um),
            "frame_interval_s": float(movie.calib.frame_interval_s),
            "requested_snr": float(params.snr if snr is None else snr),
            "realised_peak_snr": {
                "mean": _finite(realised_snr.get("mean")),
                "median": _finite(realised_snr.get("median")),
                "n": int(realised_snr.get("n", 0)),
            },
        },
        "truth": {
            "growth_rate_um_min": {**_stats(truth_rates), "source": truth_source},
            "n_comet_tracks": int(gt.points["track_id"].nunique())
            if not gt.points.empty
            else 0,
            "n_microtubules": int(params.n_microtubules
                                  if n_microtubules is None else n_microtubules),
            "catastrophe_freq_per_min": _finite(
                truth_dynamics.get("catastrophe_freq_per_min")
            ),
            "growth_time_min": _finite(truth_dynamics.get("growth_time_min")),
        },
        "files": files,
        "tracked": bool(do_track),
    }

    if do_track:
        result = _track_synthetic(movie, keep_movie=viewer_bundle)
        files.extend(
            _write_result_files(result, directory, "result", viewer_bundle)
        )
        agreement = _agreement(result, gt)
        document["recovered"] = {
            # Set by `write_result` above: the deterministic hash of every
            # scientific field, excluding generated_at. Two runs of the same
            # command produce different result *bytes* — the timestamp is in
            # them — and the same result_id. This is the field to compare.
            "result_id": result.result_id,
            "n_detections": int(result.summary.get("n_detections", 0)),
            "n_tracks": int(result.summary.get("n_tracks", 0)),
            "n_tracks_analysed": int(result.summary.get("n_tracks_analysed", 0)),
            # Null whenever the run withholds it, so this field and the printed
            # report can never disagree about whether a rate exists. The summary
            # block can still carry a number the QC layer has disowned.
            "median_speed_um_min": _reported_path_speed(
                result, agreement["withheld_because"]
            ),
        }
        document["agreement"] = agreement
        document["qc_flags"] = _qc_flags(result)

    if strip_calibration:
        experiment = _calibration_experiment(
            movie,
            directory,
            float(movie.calib.pixel_size_um),
            float(movie.calib.frame_interval_s),
        )
        files.extend(experiment.pop("files"))
        document["calibration_experiment"] = experiment

    return document


def _run_transaction(
    preset: str = DEFAULT_PRESET,
    output_dir: str | os.PathLike[str] = ".",
    *,
    seed: Optional[int] = None,
    snr: Optional[float] = None,
    n_microtubules: Optional[int] = None,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    do_track: bool = True,
    viewer_bundle: bool = True,
    strip_calibration: bool = False,
    overwrite: bool = False,
    receipt: bool = False,
) -> tuple[dict[str, Any], Optional[Path]]:
    """Stage and publish one complete API or CLI artifact generation."""
    from . import synth as _synth

    # Preserve the public validation order: bad requests fail before any output
    # directory or staging tree is created, while existing output leaves are
    # still rejected before the expensive simulation starts.
    if preset not in _synth.PRESETS:
        raise ValueError(
            f"unknown preset {preset!r}; available: "
            f"{', '.join(sorted(_synth.PRESETS))}"
        )
    if strip_calibration and not do_track:
        raise ValueError(
            "strip_calibration compares what three calibrations do to a "
            "reported rate, which takes three tracking runs; it cannot be "
            "combined with do_track=False (--no-track)."
        )

    directory = Path(output_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    reserved = [
        name for name in _ALL_OUTPUT_NAMES if receipt or name != "synth.json"
    ]
    _preflight_output_leaves(directory, reserved, overwrite=overwrite)
    staging = Path(
        tempfile.mkdtemp(prefix=".mtrack-synth-stage-", dir=directory)
    )
    try:
        document = _run_into_directory(
            preset,
            staging,
            seed=seed,
            snr=snr,
            n_microtubules=n_microtubules,
            pixel_size_um=pixel_size_um,
            frame_interval_s=frame_interval_s,
            do_track=do_track,
            viewer_bundle=viewer_bundle,
            strip_calibration=strip_calibration,
            overwrite=False,
        )
        for record in document.get("files", []):
            staged_path = Path(record["path"])
            if staged_path.parent != staging:
                raise RuntimeError(
                    f"roundtrip staged an unexpected artifact path: {staged_path}"
                )
            record["path"] = os.fspath(directory / staged_path.name)

        planned = _planned_output_names(
            do_track=do_track,
            viewer_bundle=viewer_bundle,
            strip_calibration=strip_calibration,
            receipt=receipt,
        )
        if receipt:
            # Relative to the published folder, not to the staging folder the
            # receipt is written in before the move.
            write_document(
                _relative_file_paths(document, directory),
                staging / "synth.json",
                overwrite=False,
            )
        for name in planned:
            staged_path = staging / name
            try:
                info = os.lstat(staged_path)
            except FileNotFoundError as exc:
                raise RuntimeError(
                    f"roundtrip did not stage its declared artifact {name}"
                ) from exc
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError(
                    f"roundtrip staged an unsafe artifact leaf: {staged_path}"
                )

        from .io import _output_transaction  # noqa: PLC0415

        with _output_transaction(
            [directory / name for name in reserved],
            require_absent=not overwrite,
        ):
            for name in planned:
                os.replace(staging / name, directory / name)
        receipt_path = directory / "synth.json" if receipt else None
        return document, receipt_path
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def run(
    preset: str = DEFAULT_PRESET,
    output_dir: str | os.PathLike[str] = ".",
    *,
    seed: Optional[int] = None,
    snr: Optional[float] = None,
    n_microtubules: Optional[int] = None,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    do_track: bool = True,
    viewer_bundle: bool = True,
    strip_calibration: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Run a complete simulate-track-score generation transactionally."""
    document, _receipt = _run_transaction(
        preset,
        output_dir,
        seed=seed,
        snr=snr,
        n_microtubules=n_microtubules,
        pixel_size_um=pixel_size_um,
        frame_interval_s=frame_interval_s,
        do_track=do_track,
        viewer_bundle=viewer_bundle,
        strip_calibration=strip_calibration,
        overwrite=overwrite,
        receipt=False,
    )
    return document


def _run_and_write_document(
    preset: str = DEFAULT_PRESET,
    output_dir: str | os.PathLike[str] = ".",
    **kwargs: Any,
) -> tuple[dict[str, Any], Path]:
    """CLI transaction including its machine-readable ``synth.json``."""
    document, receipt_path = _run_transaction(
        preset,
        output_dir,
        receipt=True,
        **kwargs,
    )
    if receipt_path is None:  # pragma: no cover - fixed by receipt=True above
        raise RuntimeError("roundtrip receipt was not published")
    return document, receipt_path


# Keep the extensive public API documentation on the implementation adjacent
# to the scientific construction, while the public wrapper owns publication.
run.__doc__ = _run_into_directory.__doc__


def _mtrack_version() -> str:
    from . import __version__

    return str(__version__)


def _relative_file_paths(document: dict[str, Any], folder: Path) -> dict[str, Any]:
    """A copy of ``document`` whose ``files[].path`` are relative to ``folder``."""
    files = document.get("files")
    if not isinstance(files, list):
        return document
    base = Path(os.path.abspath(folder))
    copied = dict(document)
    copied["files"] = []
    for record in files:
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("path"), str)
            or not Path(record["path"]).expanduser().is_absolute()
        ):
            # Already relative: it was written against its own folder.
            copied["files"].append(record)
            continue
        entry = dict(record)
        target = Path(os.path.abspath(Path(record["path"]).expanduser()))
        try:
            entry["path"] = Path(os.path.relpath(target, base)).as_posix()
        except ValueError:  # another drive on Windows: keep the name only
            entry["path"] = target.name
        copied["files"].append(entry)
    return copied


def write_document(
    document: dict[str, Any],
    path: str | os.PathLike[str],
    overwrite: bool = False,
) -> Path:
    """Write an ``mtrack.synth.v1`` document.

    Exactly what is reproducible, stated precisely because a vaguer claim would
    be wrong. Every *measurement* here follows from the preset, the overrides
    and the seed, so two runs of the same command agree on all of them, and the
    ``movie.tif`` they describe is byte-identical.

    Two fields legitimately differ between runs: ``generated_at``, and
    ``files[].sha256`` for the result document, because ``mtrack.result.v1``
    embeds its own ``generated_at``. The result's stable scientific identity is
    recorded separately as ``result_id`` — that is the field to compare when
    asking whether two runs produced the same science.

    ``files[].path`` is written relative to the folder that holds the written
    document, so the receipt carries no absolute path and no user name, and it
    still names every file when the folder moves. The document passed in keeps
    whatever paths it had; only the written copy changes.
    """
    from .io import _atomic_write_bytes

    destination = Path(path).expanduser()
    if destination.exists() and not overwrite:
        raise FileExistsError(
            f"output exists: {destination}. Re-run with --overwrite "
            "(overwrite=True in Python) to replace it."
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    document = _relative_file_paths(document, destination.parent)
    text = json.dumps(document, indent=1, sort_keys=False, allow_nan=False)
    return _atomic_write_bytes(destination, text.encode("utf-8"))


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #
#
# This is the first text anyone sees from this package, and it is read by
# someone deciding whether the tool is honest. Every number carries its unit and
# where it came from; nothing is rounded to look better than it is.


def _um(value: Optional[float], digits: int = 2) -> str:
    return "not reported" if value is None else f"{value:.{digits}f}"


def _bytes(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1e6:.1f} MB"
    if n >= 1_000:
        return f"{n / 1e3:.0f} kB"
    return f"{n} B"


def _append_what_this_is(lines: list[str], document: dict[str, Any]) -> None:
    """The plain statement of what a synthetic round trip is, and is not."""
    lines.append("WHAT THIS IS")
    lines.append(
        f"  One simulated movie at seed {document['seed']}. Another seed is a "
        "different movie with a different truth, not a repeat measurement of "
        "this one; run it and watch both numbers move. This is a check that the "
        "pipeline recovers what was put in, not a measurement of any real cell."
    )
    lines.append(
        "  The comets here mark growth only, exactly as EB1/EB3 does, so there "
        "is no shrink rate to recover and no rescue frequency: both come back "
        "null rather than zero. See the flags below."
    )
    short_flag = any(
        isinstance(flag, dict) and flag.get("code") == "many_short_tracks"
        for flag in document.get("qc_flags") or []
    )
    recovered = document.get("recovered") or {}
    n_linked = recovered.get("n_tracks")
    n_kept = recovered.get("n_tracks_analysed")
    n_true = (document.get("truth") or {}).get("n_comet_tracks")
    if (
        short_flag
        and isinstance(n_linked, int)
        and isinstance(n_kept, int)
        and isinstance(n_true, int)
        and n_linked > 0
    ):
        n_short = n_linked - n_kept
        lines.append(
            "  many_short_tracks is expected on this movie and does not mean the "
            f"demo is misconfigured: {n_short} of {n_linked} linked tracks "
            f"({100.0 * n_short / n_linked:.1f}%) fell below the minimum track "
            f"length. The run links {n_linked} tracks where the truth has "
            f"{n_true}, because missed detections split real tracks and unmatched "
            "detections form brief ones; the growth rate above comes from the "
            f"{n_kept} tracks that remain."
        )


def summarise(document: dict[str, Any]) -> str:
    """The human report for one round trip."""
    movie = document["movie"]
    truth = document["truth"]["growth_rate_um_min"]
    lines: list[str] = []

    lines.append(
        f"mtrack synth — preset {document['preset']}, seed {document['seed']} "
        f"({document['seed_source']})"
    )
    lines.append(
        f"{movie['n_frames']} frames of {movie['width_px']}x{movie['height_px']} px "
        f"at {movie['pixel_size_um']:g} µm/px and {movie['frame_interval_s']:g} s/frame; "
        f"peak SNR {_um(movie['realised_peak_snr']['median'], 1)} median as rendered "
        f"(requested {movie['requested_snr']:g})"
    )
    supplied = {k: v for k, v in document["overrides"].items() if v is not None}
    if supplied:
        lines.append(
            "overrides: " + ", ".join(f"{k}={v:g}" for k, v in supplied.items())
        )
    lines.append("")

    for record in document["files"]:
        lines.append(
            f"  wrote {record['path']}  ({_bytes(record['bytes'])})  {record['role']}"
        )
    lines.append("")

    if not document.get("tracked"):
        lines.append(
            f"TRUTH  median growth rate {_um(truth['median'])} µm/min over "
            f"{truth['n']} growth episodes ({truth['source']})."
        )
        lines.append(
            "Nothing was tracked, so nothing was checked. Run the tracker on "
            "movie.tif and score it against groundtruth.json, or re-run without "
            "--no-track."
        )
        return "\n".join(lines)

    agreement = document["agreement"]
    growth = agreement["growth_rate_um_min"]
    recovered = growth["recovered"]
    counts = document["recovered"]

    # Medians, because every other mtrack surface reports the median growth
    # rate and tells the reader to quote it. The means stay in the document
    # with their standard errors, and the paragraph after this uses them.
    lines.append("GROWTH RATE — the number this movie exists to check")
    lines.append(
        f"  truth      {_um(truth['median'])} µm/min   "
        f"(median of {truth['n']} true growth episodes; {truth['source']})"
    )
    if agreement["withheld_because"]:
        lines.append(
            "  recovered  not reported: " + " ".join(agreement["withheld_because"])
        )
        lines.append(
            "  No agreement is quoted, because the run itself withholds the rate. "
            "That refusal is the result: this movie, at this seed, does not "
            "support a growth rate from this pipeline."
        )
    else:
        lines.append(
            f"  recovered  {_um(recovered['median'])} µm/min   "
            f"(median of {recovered['n']} growth segments mtrack measured, "
            f"from {recovered['source']})"
        )
        truth_median = truth.get("median")
        recovered_median = recovered.get("median")
        if truth_median and recovered_median is not None:
            median_difference = recovered_median - truth_median
            lines.append(
                f"  difference {median_difference:+.2f} µm/min   "
                f"({median_difference / truth_median * 100:+.2f}%) between the medians"
            )
        lines.append("")
        # The two standard errors are what stops a single lucky seed from
        # reading as an accuracy claim. They are quoted rather than turned into
        # a test statistic: the two means describe the same movie's episodes and
        # are not independent samples, so this bounds precision, it does not
        # decide significance.
        difference = growth["difference_um_min"]
        lines.append(
            f"  What one field of view resolves: the truth mean is "
            f"{_um(truth['mean'])} +/- {_um(truth['sem'])} µm/min (sd "
            f"{_um(truth['sd'])} over {truth['n']} episodes), the recovered mean "
            f"{_um(recovered['mean'])} +/- {_um(recovered['sem'])} µm/min (sd "
            f"{_um(recovered['sd'])} over {recovered['n']} segments)."
        )
        if difference is not None:
            lines.append(
                f"  The difference of the means, {difference:+.2f} µm/min, is "
                + ("larger" if growth["difference_exceeds_standard_error"] else "smaller")
                + " than their combined standard error. One movie cannot separate "
                "a bias in the pipeline from this particular seed, so do not read "
                "it as the method's accuracy: re-run with another --seed and "
                "compare."
            )
        # No p-value: `mtrack.validate` withholds it, because segments from one
        # movie are not independent samples (`growth_rate_ks_pvalue_status`).
        lines.append(
            f"  Distribution shape: KS statistic {_um(growth['ks_statistic'], 3)}. "
            "A tracker can match the mean and still distort the spread."
        )
    lines.append("")

    detection = agreement["detection"]
    tracking = agreement["tracking"]
    lines.append("AGAINST THE SAME TRUTH, POINT BY POINT")
    lines.append(
        # validate.score of a result scores its track points; mtrack compare scores every detected spot.
        f"  tracked spots: recall {_um(detection['recall'], 3)}, "
        f"precision {_um(detection['precision'], 3)}, F1 {_um(detection['f1'], 3)}, "
        f"localisation RMSE {_um(detection['localisation_rmse_px'])} px "
        f"({_um(detection['localisation_rmse_px'] * movie['pixel_size_um'] * 1000, 0) if detection['localisation_rmse_px'] else 'n/a'} nm), "
        f"matched within {_um(detection['match_radius_px'], 1)} px"
    )
    lines.append(
        f"  tracking:  purity {_um(tracking['track_purity'], 3)}, "
        f"target effectiveness {_um(tracking['target_effectiveness'], 3)}, "
        f"MOTA {_um(tracking['mota'], 3)}, IDF1 {_um(tracking['idf1'], 3)}"
    )
    lines.append(
        f"  counts:    {counts['n_detections']} detections, {counts['n_tracks']} tracks, "
        f"{counts['n_tracks_analysed']} analysed against "
        f"{document['truth']['n_comet_tracks']} true comet tracks from "
        f"{document['truth']['n_microtubules']} microtubules"
    )
    lines.append("")

    catastrophe = agreement["catastrophe_per_min"]
    if catastrophe["true_spontaneous"] is not None:
        lines.append("CATASTROPHE — the limit a comet cannot see, with a number on it")
        lines.append(
            f"  true spontaneous catastrophe   "
            f"{_um(catastrophe['true_spontaneous'])} /min   "
            "(the biological parameter, per minute of growth)"
        )
        lines.append(
            f"  true growth terminations       "
            f"{_um(catastrophe['true_growth_terminations'])} /min   "
            "(every growth episode that ended, including at the field edge)"
        )
        if catastrophe["recovered_comet_disappearances"] is None:
            lines.append(
                "  mtrack's comet disappearances  not reported, for the same "
                "reason as the rate above: a frequency counted from tracks is "
                "only as good as the tracks."
            )
        else:
            lines.append(
                f"  mtrack's comet disappearances  "
                f"{_um(catastrophe['recovered_comet_disappearances'])} /min   "
                "(all a comet tracker can measure: it also counts pauses, "
                "bleaching and lost tracks)"
            )
        overstatement = catastrophe["recovered_over_true_catastrophe"]
        true_ratio = catastrophe["termination_over_catastrophe_ratio_true"]
        if overstatement:
            lines.append(
                f"  Quoting the last line as a catastrophe frequency would "
                f"overstate the first by {overstatement:.2f}x."
            )
        if true_ratio:
            lines.append(
                "  Perfect tracking would not close the gap between the first "
                f"two lines: of the growth episodes that truly ended, only 1 in "
                f"{true_ratio:.2f} ended in a spontaneous catastrophe, and the "
                "rest ran into the edge of the field or the length cap. This "
                "movie's factor is not a correction for anyone else's data."
            )
        lines.append("")

    _append_what_this_is(lines, document)

    experiment = document.get("calibration_experiment")
    if experiment:
        lines.append("")
        lines.append("CALIBRATION — THE SAME PIXELS, THREE ANSWERS")
        lines.append(
            "  movie_uncalibrated.tif holds image data identical to movie.tif. "
            "Only the metadata differs, and only the calibration changed between "
            "these three runs."
        )
        for index, state in enumerate(experiment["states"], start=1):
            lines.append("")
            lines.append(f"  {index}. {state['state']} — {state['note']}")
            if state["withheld_because"]:
                lines.append(
                    "     growth rate: not reported, because "
                    + " ".join(state["withheld_because"])
                )
            else:
                lines.append(
                    f"     pixel size {state['pixel_size_um']:g} µm/px "
                    f"({state['pixel_size_calibration']}), frame interval "
                    f"{state['frame_interval_s']:g} s "
                    f"({state['frame_interval_calibration']})"
                )
                lines.append(
                    "     median track speed: "
                    f"{_um(state['median_speed_um_min'])} µm/min"
                )
        ratio = experiment["wrong_over_correct"]
        if ratio:
            lines.append("")
            lines.append(
                f"  The wrong pixel size returns {ratio:.2f}x the correct answer."
            )
            if experiment["flags_identical_to_correct"]:
                lines.append(
                    "  Its QC flags are identical to the correct run's. Nothing "
                    "fired, and nothing could: no measurement inside an image "
                    "carries a length scale, so a pixel size cannot be checked "
                    "against the pixels. Calibration is an input, and it is "
                    "yours to get right."
                )
            else:
                lines.append(
                    "  Its QC flags differ from the correct run's — read them "
                    "below. That is luck rather than detection: the flags that "
                    "fire are about linking, not about calibration, and a "
                    "smaller error would pass silently."
                )

    flags = document.get("qc_flags") or []
    # A full message can quote the number a withheld status hides (the
    # sampling-ceiling flag quotes the disappearance rate), so beside a rate
    # this report does not print, each flag is its opening sentence.
    hidden = bool(agreement["withheld_because"]) or (
        agreement["catastrophe_per_min"]["recovered_comet_disappearances"] is None
    )
    lines.append("")
    if flags and hidden:
        from .trust import flag_opening  # noqa: PLC0415

        lines.append(
            "QC FLAGS FROM THE TRACKED RUN (opening sentences; "
            "the full messages are in qc.flags of result.json)"
        )
        for flag in flags:
            lines.append(
                f"  [{flag['level'].upper()}] {flag['code']}: "
                f"{flag_opening(str(flag['message']))}"
            )
    elif flags:
        lines.append("QC FLAGS FROM THE TRACKED RUN (verbatim)")
        for flag in flags:
            lines.append(f"  [{flag['level'].upper()}] {flag['code']}: {flag['message']}")
    else:
        lines.append("QC FLAGS FROM THE TRACKED RUN: none.")
    return "\n".join(lines)

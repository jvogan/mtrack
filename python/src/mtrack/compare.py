"""Two results of the same movie, side by side: ``mtrack compare``.

The usual pair is mtrack's own detector against another detector's spots
(``mtrack track --detections FILE.csv``), or mtrack's tracks against tracks
imported from another tool (``mtrack import-tracks``). With the ground truth
``mtrack synth`` writes, each side is also scored against the truth.

Spots are matched by the detection matcher of :mod:`mtrack.validate` (one to
one inside each frame, minimum total distance, gated at ``match_px``), so a
comparison and a score against truth use the same rule. Side A is the
reference: the first printed line reads "B finds N% of A's spots".
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Optional

import numpy as np
import pandas as pd

from .types import Result

SCHEMA = "mtrack.compare.v1"
DEFAULT_MATCH_PX = 3.0
MAX_MATCH_PX = 20.0
#: A track of one side is followed by a track of the other when at least this
#: fraction of its measured points is matched to points of that one track.
FOLLOW_FRACTION = 0.5
#: A followed pair whose matched points lie further apart than this (median)
#: is reported as shifted.
SHIFT_PX = 1.0
#: The median offset between matched spots is printed from this size up.
OFFSET_PRINT_PX = 0.5
#: A spot only one side found counts as near a shared spot within this many
#: pixels of one in the same frame: often a second mark on the same comet.
NEAR_SHARED_PX = 6.0
#: The reply names shifted partner pairs when at least this share of A's
#: partnered tracks are shifted.
SHIFT_PRINT_SHARE = 0.05
#: Relative difference in pixel size or frame interval that counts as another
#: calibration.
CALIBRATION_TOLERANCE = 1e-3
MAX_SHIFTED_IDS = 50
_BUILTIN_DETECTORS = frozenset({"dog", "log", "steerable"})
_USABLE = ("usable", "usable_with_caveats")

MATCHING_RULE = (
    "Spots: matched one to one inside each frame, minimum total distance "
    "(Hungarian assignment, the detection matcher of mtrack.validate), pairs "
    "further apart than match_px dropped. Tracks: the measured track points "
    "(gap-filled points left out) are matched the same way; a track is followed "
    "by the other side's track that holds most of its matched points when that "
    "is at least half of its points; a followed pair is shifted when the median "
    "distance between its matched points exceeds 1 px."
)

# Colours readable with red-green colour blindness (Okabe and Ito 2008).
_ORANGE = "#E69F00"
_BLUE = "#56B4E9"
_GREY = "#7F7F7F"
_GREEN = "#009E73"


# --------------------------------------------------------------------------
# reading the two sides
# --------------------------------------------------------------------------


def _read(path: str | os.PathLike[str]) -> Result:
    from .io import read_result  # noqa: PLC0415

    p = Path(os.fspath(path)).expanduser()
    if not p.is_file():
        raise ValueError(
            f"{p} is not an mtrack result file; `mtrack track MOVIE -o result.json` writes one."
        )
    try:
        return read_result(p)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise ValueError(
            f"{p} is not an mtrack result file; `mtrack track MOVIE -o result.json` "
            f"writes one ({str(exc).splitlines()[0][:160] if str(exc) else type(exc).__name__})."
        ) from None


#: Tools whose own spelling differs from the lower-case name a result records.
_TOOL_NAMES = {"trackmate": "TrackMate", "trackpy": "trackpy", "trackastra": "Trackastra"}


def side_name(result: Result) -> tuple[str, str, str, Optional[str]]:
    """``(label, name_source, detector, tracker)`` recorded in a result."""
    params = result.params or {}
    contract = params.get("measurement_contract") or {}
    detector = str(contract.get("detector_method") or (params.get("detect") or {}).get("method") or "dog")
    tracker = ((params.get("link") or {}).get("tracker") or {}).get("name")
    if tracker:
        shown = _TOOL_NAMES.get(str(tracker).lower(), str(tracker))
        return shown, "tracker", detector, str(tracker)
    if detector not in _BUILTIN_DETECTORS:
        return detector, "detector", detector, None
    return "mtrack", "mtrack", detector, None


def _source_frames(result: Result, frames: np.ndarray) -> np.ndarray:
    from .interop import _source_frames as source_frames  # noqa: PLC0415

    return np.asarray(source_frames(result, np.asarray(frames)), dtype=np.int64)


def spots_of(result: Result) -> tuple[pd.DataFrame, str]:
    """Each side's spots: its detections, else its measured track points."""
    det = result.detections
    if det is not None and not det.empty:
        table, source = det, "detections"
    else:
        pts = result.points
        if pts is not None and not pts.empty and "gap" in pts:
            pts = pts[~pts["gap"].to_numpy(dtype=bool)]
        table, source = pts, "track points"
    if table is None or table.empty:
        return pd.DataFrame({"frame": pd.Series(dtype="int64"), "y_px": pd.Series(dtype=float),
                             "x_px": pd.Series(dtype=float)}), source
    out = pd.DataFrame({
        "frame": _source_frames(result, table["frame"].to_numpy()),
        "y_px": table["y_px"].to_numpy(dtype=float),
        "x_px": table["x_px"].to_numpy(dtype=float),
    })
    return out.reset_index(drop=True), source


def track_points(result: Result) -> pd.DataFrame:
    """Measured track points (gap-filled ones left out): source frames, and
    the analysed image's pixels, as the spots."""
    pts = result.points
    if pts is None or pts.empty:
        return pd.DataFrame(columns=["track_id", "frame", "y_px", "x_px"])
    if "gap" in pts:
        pts = pts[~pts["gap"].to_numpy(dtype=bool)]
    return pd.DataFrame({
        "track_id": pts["track_id"].to_numpy(dtype=np.int64),
        "frame": _source_frames(result, pts["frame"].to_numpy()),
        "y_px": pts["y_px"].to_numpy(dtype=float),
        "x_px": pts["x_px"].to_numpy(dtype=float),
    })


def _close(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) <= CALIBRATION_TOLERANCE * max(abs(float(a)), abs(float(b)), 1e-12)


def _frames_analysed(result: Result) -> Optional[list[int]]:
    load = (result.params or {}).get("load") or {}
    frames = load.get("source_frame_indices")
    return [int(f) for f in frames] if isinstance(frames, (list, tuple)) else None


def _load_of(r: Result) -> Mapping[str, Any]:
    load = r.params.get("load") if isinstance(r.params, dict) else None
    return load if isinstance(load, dict) else {}


def _count(value: Any) -> Optional[int]:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _axes(src: Any, load: Mapping[str, Any]) -> Optional[str]:
    """The axes a side read its file as, when it records them."""
    axes = src.effective_axes or load.get("effective_axes")
    return str(axes).upper() if axes else None


def _letters(src: Any, load: Mapping[str, Any]) -> str:
    """Every axis letter a side records, read or raw, for asking whether it had a z axis."""
    return f"{src.raw_axes or ''}{_axes(src, load) or ''}".upper()


def _depths(r: Result) -> dict[str, int]:
    """The z planes and channels the result's file holds, where it records them."""
    load = _load_of(r)
    found = {"Z": _count(load.get("source_n_z_planes")), "C": _count(load.get("source_n_channels"))}
    return {letter: depth for letter, depth in found.items() if depth is not None}


def _axes_differ(mine: Optional[str], theirs: Optional[str], my_depths: Mapping[str, int],
                 their_depths: Mapping[str, int]) -> bool:
    """Whether two readings of one file's axes give different images.

    A z or channel axis of depth one holds one image whatever it is called, so
    two letters at one position read the same pixels when either side records
    its own letter there as depth one. Unknown axes are not a difference.
    """
    if not mine or not theirs or mine == theirs:
        return False
    if len(mine) != len(theirs):
        return True
    return any(a != b and not (my_depths.get(a) == 1 or their_depths.get(b) == 1)
               for a, b in zip(mine, theirs))


def _plane(z: Any, index: Any, depth: Optional[int]) -> Optional[tuple[str, Any]]:
    """``("plane", i)``, ``("projection", name)``, ``("plane", None)`` for a middle
    plane whose depth is unknown, or None when the selection is not recorded.

    Every selection of a one-plane stack is plane 0.
    """
    if depth == 1:
        return "plane", 0
    for value in (index, z):
        if _count(value) is not None:
            return "plane", int(value)
    if z == "middle":
        return "plane", (depth // 2 if depth else None)
    return ("projection", z) if z in ("max", "mean") else None


def _result_plane(r: Result) -> Optional[tuple[str, Any]]:
    load = _load_of(r)
    z = load.get("z_reduction", r.source.z_reduction)
    return _plane(z, load.get("source_z_index"), _depths(r).get("Z"))


def _has_z(letters: str, r: Optional[Result] = None) -> bool:
    return "Z" in letters or (r is not None and "Z" in _depths(r))


def _image_words(r: Result) -> tuple[Optional[str], Optional[str]]:
    """Which z plane (or z merging) and which channel of the file a result analysed.

    Read from ``params.load`` (z_reduction, source_z_index, channel), else from
    the source record; ``None`` where the result does not say, and for z when
    the movie has one z plane.
    """
    load = _load_of(r)
    z_word = None
    selection = _result_plane(r)
    if _has_z(_letters(r.source, load), r) and _depths(r).get("Z") != 1 and selection:
        z_word = _z_word(selection)
    channel = load.get("channel", r.source.channel)
    return z_word, (None if channel is None else f"channel {int(channel)}")


def check_same_movie(a: Result, b: Result, file_a: str, file_b: str) -> None:
    """Refuse two results of different movies or calibrations, in one sentence."""
    sa, sb = a.source, b.source
    different = (
        (sa.sha256 and sb.sha256 and sa.sha256 != sb.sha256)
        or (sa.n_frames and sb.n_frames and sa.n_frames != sb.n_frames)
        or (sa.height_px, sa.width_px) != (sb.height_px, sb.width_px)
        or int(sa.channel or 0) != int(sb.channel or 0)
        or (_frames_analysed(a) is not None and _frames_analysed(b) is not None
            and _frames_analysed(a) != _frames_analysed(b))
    )
    if different:
        name_a = sa.filename or Path(file_a).name
        name_b = sb.filename or Path(file_b).name
        raise ValueError(
            f"these two results come from different movies (A: {name_a}, B: {name_b}); "
            "compare two results of the same movie."
        )
    # Two images of one file share its SHA-256; the image index tells them apart.
    from .io import image_index  # noqa: PLC0415

    image_a = image_index((a.params or {}).get("load"))
    image_b = image_index((b.params or {}).get("load"))
    if image_a != image_b:
        raise ValueError(
            f"these two results measured different images of one file (A: image {image_a}, "
            f"B: image {image_b}); compare two results of the same image."
        )
    # One array read with its axes in another order is another image.
    axes_a, axes_b = _axes(sa, _load_of(a)), _axes(sb, _load_of(b))
    if _axes_differ(axes_a, axes_b, _depths(a), _depths(b)):
        raise ValueError(
            f"A reads the file's axes as {axes_a}, B as {axes_b}: these are different "
            "images; compare two results read with the same axes."
        )
    # Two z planes or channels of one file share no comet: refuse, naming both.
    differ = [(wa, wb) for wa, wb in zip(_image_words(a), _image_words(b))
              if wa and wb and wa != wb]
    if differ:
        raise ValueError(
            f"A is {' and '.join(wa for wa, _ in differ)}, B is "
            f"{' and '.join(wb for _, wb in differ)}: these are different images; "
            "compare two results of the same z plane and channel."
        )
    ca, cb = a.calib, b.calib
    if not (_close(ca.pixel_size_um, cb.pixel_size_um) and _close(ca.frame_interval_s, cb.frame_interval_s)):
        raise ValueError(
            f"these two results use different calibrations (A: {ca.pixel_size_um:g} µm/px, "
            f"{ca.frame_interval_s:g} s per frame; B: {cb.pixel_size_um:g} µm/px, "
            f"{cb.frame_interval_s:g} s per frame); track both with the same "
            "--pixel-size-um and --frame-interval-s."
        )


def _z_word(selection: tuple[Any, Any]) -> str:
    kind, value = selection
    if kind == "plane":
        return "the middle z plane" if value is None else f"z plane {int(value)}"
    return {"max": "the brightest of its z planes",
            "mean": "the mean of its z planes"}.get(value, "an unrecorded z selection")


def _other_image(truth: str, result: str) -> str:
    return (f"the truth file is {truth} and this result is {result}: these are different "
            f"images; pass the truth written for {result}.")


def _truth_image(recorded: Mapping[str, Any], src: Any, r: Result,
                 same_file: bool) -> tuple[Optional[str], list[str]]:
    """How the truth's image compares with the result's.

    Returns the refusal when they differ, and what could not be compared. The truth names its file's channel, axes and z selection; the
    stack depth and the image index come from the result, and the depth counts
    for the truth only when the two checksums match and the axes agree.
    """
    from .io import recorded_series  # noqa: PLC0415

    load = _load_of(r)
    channel = load.get("channel", r.source.channel)
    if recorded.get("channel") is not None and channel is not None and int(src.channel) != int(channel):
        return _other_image(f"channel {int(src.channel)}", f"channel {int(channel)}"), []
    truth_axes, axes = _axes(src, {}), _axes(r.source, load)
    depths = _depths(r)
    if _axes_differ(truth_axes, axes, {}, depths):
        return (f"the truth file reads the movie's axes as {truth_axes} and this result as {axes}: "
                f"these are different images; pass the truth written for axes {axes}."), []
    unchecked = []
    image, truth_image = recorded_series(load), recorded_series(recorded)
    if truth_image is not None and truth_image != (image or 0):
        return _other_image(f"image {truth_image} of the file", f"image {image or 0} of the file"), []
    if truth_image is None and image is not None:
        unchecked.append("image")
    # A one-plane stack is one image whatever either side selected.
    depth_r = depths.get("Z")
    if not _has_z(_letters(r.source, load), r) or depth_r == 1:
        return None, unchecked
    letters = _letters(src, {})
    planes = isinstance(depth_r, int) and depth_r > 1
    # A truth that records no axes names this file's z axis only when it is this file.
    if "Z" not in letters and (letters or not same_file):
        return None, unchecked + (["truth z unrecorded"] if planes else [])
    depth = depth_r if same_file and truth_axes and axes else None
    mine, theirs = _plane(src.z_reduction, None, depth), _result_plane(r)
    if mine is None or theirs is None:
        missing = "truth z unrecorded" if mine is None else "result z unrecorded"
        return None, unchecked + ([missing] if planes else [])
    if (mine[0] != theirs[0] or None not in (mine[1], theirs[1])) and mine != theirs:
        return _other_image(_z_word(mine), _z_word(theirs)), unchecked
    if mine[0] == theirs[0] == "plane" and None in (mine[1], theirs[1]):
        unchecked.append("truth z" if mine[1] is None else "result z")
    return None, unchecked


def _read_truth(path: str | os.PathLike[str], ref: Result,
                other: Optional[Result] = None) -> tuple[Any, Optional[str]]:
    """The truth, and why its movie checksum could not be compared (None when it was)."""
    from .synth import read_groundtruth  # noqa: PLC0415

    p = Path(os.fspath(path)).expanduser()
    try:
        gt = read_groundtruth(p)
    except Exception:  # noqa: BLE001 - any failure means the same thing here
        raise ValueError(
            f"{p} is not a ground-truth file; mtrack synth writes groundtruth.json beside movie.tif."
        ) from None
    src, calib = gt.source, gt.calib
    # The checksum names the movie's bytes; a truth file written for other
    # bytes can still match in size and frame count. Each result is checked on
    # its own, and the record names each side that had nothing to compare.
    sides = [(name, res) for name, res in (("A", ref), ("B", other)) if res is not None]
    for _name, res in sides:
        if src.sha256 and res.source.sha256 and src.sha256 != res.source.sha256:
            raise ValueError(
                f"the truth file is for another movie (its checksum is {src.sha256}, this "
                f"movie's is {res.source.sha256}); pass the truth written for this movie."
            )
    # One file can hold several images, channels or z planes, so a matching
    # checksum names the file, not the image.
    from .io import _load_json_file  # noqa: PLC0415

    recorded = _load_json_file(p, label="ground truth", reject_nonfinite=False).get("source") or {}
    unchecked: dict[str, list[str]] = {}
    for name, res in sides:
        same_file = bool(src.sha256 and res.source.sha256)
        differs, missing = _truth_image(recorded, src, res, same_file)
        if differs:
            raise ValueError(differs)
        for item in missing + ([] if res.source.sha256 else ["checksum"]):
            unchecked.setdefault(item, []).append(name)
    if (
        int(src.n_frames) != int(ref.source.n_frames)
        or (int(src.height_px), int(src.width_px)) != (int(ref.source.height_px), int(ref.source.width_px))
        or not _close(calib.pixel_size_um, ref.calib.pixel_size_um)
        or not _close(calib.frame_interval_s, ref.calib.frame_interval_s)
    ):
        raise ValueError(
            f"the truth file describes another movie ({src.n_frames} frames of "
            f"{src.height_px}x{src.width_px} px at {calib.pixel_size_um:g} µm/px, "
            f"{calib.frame_interval_s:g} s per frame); pass the groundtruth.json that "
            "mtrack synth wrote beside this movie."
        )
    return gt, _unchecked_note(unchecked, bool(src.sha256), len(sides))


def _unchecked_note(unchecked: Mapping[str, list[str]], truth_has_checksum: bool,
                    n_sides: int) -> Optional[str]:
    """One sentence per part of the truth's identity that could not be compared."""
    def whose(names: list[str]) -> str:
        return ("either result" if len(names) == n_sides > 1 else f"result {names[0]}")

    sentences = []
    matched = "frame count, image size, calibration, channel and z selection only."
    if not truth_has_checksum:
        sentences.append(f"The truth file records no movie checksum, so the truth was matched to "
                         f"the movie by {matched}")
    elif unchecked.get("checksum"):
        names = unchecked["checksum"]
        if len(names) == n_sides > 1:
            sentences.append(f"Neither result records a movie checksum, so the truth was matched to "
                             f"the movie by {matched}")
        else:
            sentences.append(f"Result {names[0]} records no movie checksum, so the truth was matched "
                             f"to it by {matched}")
    if unchecked.get("image"):
        sentences.append("The truth file does not say which image of the file it marks, so its "
                         f"image was not compared with {whose(unchecked['image'])}'s.")
    if unchecked.get("truth z"):
        sentences.append("The truth file names the middle z plane without the number of planes, "
                         f"so its z plane was not compared with {whose(unchecked['truth z'])}'s.")
    if unchecked.get("truth z unrecorded"):
        sentences.append("The truth file records no z selection, so its z plane was not compared "
                         f"with {whose(unchecked['truth z unrecorded'])}'s.")
    if unchecked.get("result z"):
        sentences.append(f"The middle z plane of {whose(unchecked['result z'])} is not recorded as "
                         "a plane number, so the truth's z plane was not compared with it.")
    if unchecked.get("result z unrecorded"):
        names = unchecked["result z unrecorded"]
        who = ("Neither result records a" if len(names) == n_sides > 1
               else f"Result {names[0]} records no")
        sentences.append(f"{who} z selection, so the truth's z plane was not compared with it.")
    return " ".join(sentences) or None


# --------------------------------------------------------------------------
# matching
# --------------------------------------------------------------------------


def _gate(match_px: float) -> float:
    """The match radius with room for float rounding: a pair exactly ``match_px`` apart
    (3.0 px in x, or 1.8 and 2.4 px in x and y) can measure 3.0000000000000004."""
    return float(match_px) * (1 + 1e-9)


def match_spots(a: pd.DataFrame, b: pd.DataFrame, match_px: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """``(frame, a_row, b_row, distance)`` of every matched pair.

    The detection matcher of :mod:`mtrack.validate`, called without track
    identities: one to one inside each frame, minimum total distance, pairs
    further apart than ``match_px`` dropped.
    """
    from .validate import _match  # noqa: PLC0415

    cols = ["frame", "y_px", "x_px"]
    m = _match(a[cols], b[cols], _gate(match_px))
    if not m.matches:
        empty_i = np.zeros(0, dtype=np.int64)
        return empty_i, empty_i, empty_i, np.zeros(0)
    arr = np.asarray(m.matches, dtype=float)
    return (arr[:, 0].astype(np.int64), arr[:, 1].astype(np.int64),
            arr[:, 2].astype(np.int64), arr[:, 3])


def near_shared(spots: pd.DataFrame, matched_rows: np.ndarray, radius: float = NEAR_SHARED_PX) -> int:
    """How many unmatched spots lie within ``radius`` px of a matched spot of the same frame."""
    from scipy.spatial import cKDTree  # noqa: PLC0415

    frame = spots["frame"].to_numpy(dtype=np.int64)
    yx = spots[["y_px", "x_px"]].to_numpy(dtype=float)
    matched = np.zeros(len(spots), dtype=bool)
    matched[np.asarray(matched_rows, dtype=np.int64)] = True
    count = 0
    for f in np.unique(frame[~matched]):
        shared = np.flatnonzero((frame == f) & matched)
        alone = np.flatnonzero((frame == f) & ~matched)
        if shared.size == 0:
            continue
        dist, _ = cKDTree(yx[shared]).query(yx[alone], k=1)
        count += int((dist <= radius).sum())
    return count


def per_frame_table(a: pd.DataFrame, b: pd.DataFrame, frames_m: np.ndarray, dist: np.ndarray,
                    n_frames: Optional[int] = None) -> pd.DataFrame:
    """One row per frame: spots on each side, matched, only A, only B."""
    na = a.groupby("frame").size() if len(a) else pd.Series(dtype=int)
    nb = b.groupby("frame").size() if len(b) else pd.Series(dtype=int)
    frames = sorted(set(na.index) | set(nb.index) | (set(range(n_frames)) if n_frames else set()))
    m = pd.DataFrame({"frame": frames_m, "d": dist})
    nm = m.groupby("frame").size() if len(m) else pd.Series(dtype=int)
    med = m.groupby("frame")["d"].median() if len(m) else pd.Series(dtype=float)
    out = pd.DataFrame({"frame": np.asarray(frames, dtype=np.int64)})
    out["a_spots"] = out["frame"].map(na).fillna(0).astype(int)
    out["b_spots"] = out["frame"].map(nb).fillna(0).astype(int)
    out["matched"] = out["frame"].map(nm).fillna(0).astype(int)
    out["only_a"] = out["a_spots"] - out["matched"]
    out["only_b"] = out["b_spots"] - out["matched"]
    out["median_distance_px"] = out["frame"].map(med)
    return out


def _follow(own: pd.DataFrame, own_rows: np.ndarray, other: pd.DataFrame, other_rows: np.ndarray,
            dist: np.ndarray) -> pd.DataFrame:
    """For each track of ``own``: its partner on the other side and how close."""
    sizes = own.groupby("track_id").size()
    rows = []
    if len(own_rows):
        pairs = pd.DataFrame({
            "tid": own["track_id"].to_numpy()[own_rows],
            "partner": other["track_id"].to_numpy()[other_rows],
            "d": dist,
        })
        counts = pairs.groupby(["tid", "partner"])["d"].agg(["size", "median"]).reset_index()
        counts = counts.sort_values(["tid", "size", "median"], ascending=[True, False, True])
        best = counts.drop_duplicates("tid").set_index("tid")
    else:
        best = pd.DataFrame(columns=["partner", "size", "median"])
    for tid, n in sizes.items():
        if tid in best.index:
            partner, k, med = best.loc[tid, "partner"], int(best.loc[tid, "size"]), float(best.loc[tid, "median"])
        else:
            partner, k, med = None, 0, float("nan")
        followed = k >= FOLLOW_FRACTION * int(n) and k > 0
        status = ("shifted" if med > SHIFT_PX else "followed") if followed else "not_followed"
        rows.append({
            "track_id": int(tid), "n_points": int(n),
            "partner_track_id": int(partner) if partner is not None and followed else None,
            "n_matched": k if followed else (k if partner is not None else 0),
            "fraction_matched": (k / int(n)) if n else float("nan"),
            "median_distance_px": med, "status": status,
        })
    return pd.DataFrame(rows, columns=["track_id", "n_points", "partner_track_id", "n_matched",
                                       "fraction_matched", "median_distance_px", "status"])


# --------------------------------------------------------------------------
# growth and truth
# --------------------------------------------------------------------------


def growth_of(result: Result) -> dict[str, Any]:
    """The growth line ``mtrack track`` prints, with its median and status."""
    from . import cli  # noqa: PLC0415

    try:
        line = cli._short_reply(result).splitlines()[0]
    except Exception as exc:  # noqa: BLE001 - the comparison goes on without the line
        line = f"Growth rate not read ({type(exc).__name__})."
    try:
        summary, qc = cli._written_summary_and_qc(result)
        trust = cli._result_trust(result, qc)
    except Exception:  # noqa: BLE001
        from .trust import trust_for_result  # noqa: PLC0415

        summary, trust = dict(result.summary), trust_for_result(result)
    status = str((trust.get("growth_rate") or {}).get("status") or "not_measured")
    record = summary.get("growth_rate_um_min")
    median = record.get("median") if isinstance(record, Mapping) else None
    usable = status in _USABLE and isinstance(median, (int, float)) and math.isfinite(median)
    return {
        "line": line,
        "median_um_min": float(median) if usable else None,
        "status": status,
        "n_segments": record.get("n") if isinstance(record, Mapping) else None,
        "n_tracks": record.get("n_tracks_contributing") if isinstance(record, Mapping) else None,
    }


def _finite(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def truth_of(result: Result, spots: pd.DataFrame, gt: Any, match_px: float) -> dict[str, Any]:
    """Precision, recall, F1 of the spots and the growth-rate error against truth."""
    from .validate import score  # noqa: PLC0415

    # Ground truth is in source frames, and so are the spots.
    det = score(spots[["frame", "y_px", "x_px"]], gt, match_radius_px=_gate(match_px))["detection"]
    out: dict[str, Any] = {
        "precision": _finite(det.get("precision")), "recall": _finite(det.get("recall")),
        "f1": _finite(det.get("f1")), "n_true_spots": int(det.get("tp", 0) + det.get("fn", 0)),
        "matched": int(det.get("tp", 0)), "median_growth_um_min": None,
        "true_median_growth_um_min": None, "growth_error_pct": None,
    }
    try:
        bio = score(result, gt, match_radius_px=_gate(match_px)).get("biology") or {}
    except Exception:  # noqa: BLE001 - a track-less result has no rate to score
        bio = {}
    est = (bio.get("growth_rate_est") or {}).get("median")
    true = (bio.get("growth_rate_true") or {}).get("median")
    rel = bio.get("growth_rate_median_rel_err")
    out["median_growth_um_min"] = _finite(est)
    out["true_median_growth_um_min"] = _finite(true)
    out["growth_error_pct"] = None if _finite(rel) is None else 100.0 * float(rel)
    return out


# --------------------------------------------------------------------------
# the picture
# --------------------------------------------------------------------------


def _find_movie(results: list[tuple[Result, str]], given: Optional[str],
                near: tuple[Optional[str], ...] = ()) -> tuple[Optional[Any], Optional[str]]:
    """Load the movie for the picture: --movie, else the named file whose checksum fits
    beside a result, beside ``near`` (the truth file) or in the working folder."""
    from .io import load_movie, movie_sha256, replay_series  # noqa: PLC0415
    from .movie_find import find_movie  # noqa: PLC0415

    ref = results[0][0]
    want = ref.source.sha256 or results[1][0].source.sha256
    candidates: list[Path] = []
    if given:
        candidates.append(Path(given).expanduser())
    else:
        for res, _file in results:
            if res.source.path:
                candidates.append(Path(res.source.path))
        files = [file for _res, file in results] + list(near)
        for res, _file in results:
            found = find_movie(res.source.filename, want, files)
            if found is not None:
                candidates.append(found)
                break
    for cand in candidates:
        if not cand.is_file():
            if given:
                raise ValueError(f"{cand} is not a file; pass the movie or leave --movie out.")
            continue
        try:
            # A damaged file found by search is skipped; a given one is refused.
            matches = not want or movie_sha256(cand) == want
        except (ValueError, OSError):
            if given:
                raise
            continue
        if not matches:
            if given:
                raise ValueError(
                    f"{cand} is not the movie these results were measured on; pass that "
                    "movie or leave --movie out."
                )
            continue
        z = ref.source.z_reduction if ref.source.z_reduction is not None else "max"
        try:
            movie = load_movie(cand, channel=int(ref.source.channel or 0), z=z,
                               axes=ref.source.axes_override,
                               pixel_size_um=ref.calib.pixel_size_um,
                               frame_interval_s=ref.calib.frame_interval_s, compute_hash=False,
                               series=replay_series((ref.params or {}).get("load")))
        except ValueError:
            if given:
                raise
            continue
        if tuple(movie.frames.shape[1:]) != (int(ref.source.height_px), int(ref.source.width_px)):
            if given:
                raise ValueError(
                    f"{cand} is not the movie these results were measured on; pass that "
                    "movie or leave --movie out."
                )
            continue
        return movie, str(cand)
    return None, None


def draw_picture(path: Path, frame: int, frame_img: Optional[np.ndarray], shape: tuple[int, int],
                 a: pd.DataFrame, b: pd.DataFrame, a_rows: np.ndarray, b_rows: np.ndarray,
                 frames_m: np.ndarray, per_frame: pd.DataFrame, label_a: str, label_b: str,
                 totals: Mapping[str, int], truth_spots: Optional[pd.DataFrame] = None) -> None:
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415
    from matplotlib.lines import Line2D  # noqa: PLC0415

    in_frame = frames_m == frame
    ma, mb = set(a_rows[in_frame].tolist()), set(b_rows[in_frame].tolist())
    fa = np.flatnonzero(a["frame"].to_numpy() == frame)
    fb = np.flatnonzero(b["frame"].to_numpy() == frame)
    both = [i for i in fa if i in ma]
    only_a = [i for i in fa if i not in ma]
    only_b = [i for i in fb if i not in mb]

    # 1485 x 726 px: every text stays 13 px or more when shown 800 px wide.
    plt.rcParams.update({"font.size": 17})
    if frame_img is None:
        # No movie: no empty frame, only the spot counts (the reply says why).
        fig = plt.figure(figsize=(9.0, 6.6), dpi=110)
        fig.legend(handles=[
            Line2D([], [], color=_ORANGE, lw=2.6, label=f"{label_a}: {totals['matched'] + totals['only_a']:,} spots"),
            Line2D([], [], color=_BLUE, lw=2.6, label=f"{label_b}: {totals['matched'] + totals['only_b']:,} spots"),
            Line2D([], [], color=_GREY, lw=2.0, ls="--", label=f"in both: {totals['matched']:,} spots"),
        ], loc="upper left", bbox_to_anchor=(0.02, 0.98), frameon=False, fontsize=19)
        bx2 = fig.add_axes((0.12, 0.13, 0.84, 0.52))
    else:
        fig = plt.figure(figsize=(13.5, 6.6), dpi=110)
        bx2 = None
    h, w = shape
    if frame_img is not None:
        ax = fig.add_axes((0.01, 0.03, 0.48, 0.86))
        img = np.asarray(frame_img, dtype=float)
        lo, hi = np.percentile(img, [1, 99.7])
        ax.imshow(np.clip((img - lo) / max(hi - lo, 1e-9), 0, 1), cmap="gray", interpolation="nearest")
        # Disagreements are what the picture is for: they are drawn larger and
        # last; agreed spots are small and thin so the comets stay visible.
        size = 10 if max(h, w) >= 400 else 14
        ay, ax_ = a["y_px"].to_numpy(), a["x_px"].to_numpy()
        by, bx = b["y_px"].to_numpy(), b["x_px"].to_numpy()
        ax.plot(ax_[both], ay[both], "o", ms=size * 0.7, mfc="none", mec="white", mew=1.1, alpha=0.75)
        ax.plot(ax_[only_a], ay[only_a], "s", ms=size, mfc="none", mec=_ORANGE, mew=2.4)
        ax.plot(bx[only_b], by[only_b], "D", ms=size * 0.9, mfc="none", mec=_BLUE, mew=2.4)
        if truth_spots is not None:
            ax.plot(truth_spots["x_px"].to_numpy(), truth_spots["y_px"].to_numpy(), "+",
                    ms=size * 0.8, mec=_GREEN, mew=2.0)
        ax.set_xlim(-0.5, w - 0.5)
        ax.set_ylim(h - 0.5, -0.5)
        ax.set_axis_off()
        # The legend names both sides; a title with the names ran into it.
        ax.set_title(f"Frame {frame}", fontsize=22, loc="left")

        handles = [
            Line2D([], [], ls="", marker="o", ms=11, mfc="white", mec="black", mew=1.4,
                   label=f"both: {len(both)} here, {totals['matched']:,} in all"),
            Line2D([], [], ls="", marker="s", ms=14, mfc="none", mec=_ORANGE, mew=2.6,
                   label=f"only {label_a}: {len(only_a)} here, {totals['only_a']:,} in all"),
            Line2D([], [], ls="", marker="D", ms=13, mfc="none", mec=_BLUE, mew=2.6,
                   label=f"only {label_b}: {len(only_b)} here, {totals['only_b']:,} in all"),
        ]
        if truth_spots is not None:
            handles.append(Line2D([], [], ls="", marker="+", ms=14, mec=_GREEN, mew=2.6,
                                  label=f"true comets: {len(truth_spots)} here"))
        fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.52, 0.95), frameon=False,
                   fontsize=19, handletextpad=0.4)

    if bx2 is None:
        bx2 = fig.add_axes((0.6, 0.12, 0.38, 0.48))
    pf = per_frame
    bx2.plot(pf["frame"], pf["a_spots"], color=_ORANGE, lw=2.6, label=label_a)
    bx2.plot(pf["frame"], pf["b_spots"], color=_BLUE, lw=2.6, label=label_b)
    bx2.plot(pf["frame"], pf["matched"], color=_GREY, lw=2.0, ls="--", label="both")
    if frame_img is not None:
        bx2.axvline(frame, color="black", lw=1, alpha=0.5)
    bx2.set_xlabel("frame")
    bx2.set_ylabel("spots per frame")
    bx2.set_ylim(bottom=0)
    from matplotlib.ticker import MaxNLocator  # noqa: PLC0415

    bx2.yaxis.set_major_locator(MaxNLocator(integer=True))
    bx2.spines[["top", "right"]].set_visible(False)
    if frame_img is not None:
        bx2.legend(frameon=False, fontsize=16, loc="lower left", ncol=3, bbox_to_anchor=(-0.02, 1.0),
                   handlelength=1.0, handletextpad=0.4, columnspacing=0.8)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=110)
    plt.close(fig)


# --------------------------------------------------------------------------
# the comparison
# --------------------------------------------------------------------------


def _pct(num: float, den: float) -> float:
    return 100.0 * num / den if den else float("nan")


def _whole(p: float) -> str:
    """A percentage as a whole number; 0 and 100 are printed only when exact."""
    if not math.isfinite(p):
        return "n/a"
    if 0 < p < 1:
        return "under 1"
    if 99.5 <= p < 100:
        return "over 99"
    return f"{p:.0f}"


def _rate(g: Mapping[str, Any]) -> str:
    v = g.get("median_um_min")
    if v is not None:
        return f"{v:.1f}"
    return "not measured" if g.get("status") == "not_measured" else "withheld"


def _signed(v: Optional[float], unit: str = "%") -> str:
    return "not measured" if v is None else f"{v:+.1f}{unit}"


def compare(
    file_a: str | os.PathLike[str], file_b: str | os.PathLike[str], *,
    truth: Optional[str | os.PathLike[str]] = None, match_px: float = DEFAULT_MATCH_PX,
    movie: Optional[str] = None, out_dir: Optional[str | os.PathLike[str]] = None,
    label_a: Optional[str] = None, label_b: Optional[str] = None,
) -> dict[str, Any]:
    """Compare two results of the same movie; write the files; return compare.json."""
    if not isinstance(match_px, (int, float)) or not math.isfinite(match_px) or not 0 < match_px <= MAX_MATCH_PX:
        raise ValueError("--match-px must be a number of pixels above 0 and at most 20.")
    file_a, file_b = os.fspath(file_a), os.fspath(file_b)
    ra, rb = _read(file_a), _read(file_b)
    check_same_movie(ra, rb, file_a, file_b)
    gt, unchecked = _read_truth(truth, ra, rb) if truth else (None, None)

    names = []
    for res, given in ((ra, label_a), (rb, label_b)):
        label, source, detector, tracker = side_name(res)
        if given:
            label, source = given, "option"
        names.append({"label": label, "name_source": source, "detector": detector, "tracker": tracker})
    if names[0]["label"] == names[1]["label"]:
        # Two runs of one tool: name each by its detector when they differ.
        dets = [nm["detector"] for nm in names]
        tags = [f" ({d})" for d in dets] if dets[0] != dets[1] else [" (A)", " (B)"]
        names[0]["label"] += tags[0]
        names[1]["label"] += tags[1]
    la, lb = names[0]["label"], names[1]["label"]

    spots_a, src_a = spots_of(ra)
    spots_b, src_b = spots_of(rb)
    for spots, file in ((spots_a, file_a), (spots_b, file_b)):
        if spots.empty:
            raise ValueError(f"{file} holds no spots: no detections and no track points.")

    # Every refusal comes before anything is written, the movie check too.
    movie_obj, movie_path = _find_movie([(ra, file_a), (rb, file_b)], movie,
                                        (os.fspath(truth),) if truth else ())
    out = Path(out_dir).expanduser() if out_dir else (
        Path(file_b).expanduser().resolve().parent
        / f"compare_{Path(file_a).name.removesuffix('.json')}_{Path(file_b).name.removesuffix('.json')}"
    )
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"cannot write to {out}: {exc.strerror or exc}.") from None
    if not os.access(out, os.W_OK):
        raise ValueError(f"cannot write to {out}: permission denied.")

    fm, ia, ib, dist = match_spots(spots_a, spots_b, match_px)
    n_a, n_b, n_m = len(spots_a), len(spots_b), len(fm)
    dy = spots_b["y_px"].to_numpy()[ib] - spots_a["y_px"].to_numpy()[ia]
    dx = spots_b["x_px"].to_numpy()[ib] - spots_a["x_px"].to_numpy()[ia]
    spots_block = {
        "matched": n_m, "only_a": n_a - n_m, "only_b": n_b - n_m,
        "found_pct": _pct(n_m, n_a), "added_pct": _pct(n_b - n_m, n_a),
        "only_b_pct_of_b": _pct(n_b - n_m, n_b),
        "near_shared_px": NEAR_SHARED_PX,
        "only_b_near_shared": near_shared(spots_b, ib),
        "only_a_near_shared": near_shared(spots_a, ia),
        "median_distance_px": float(np.median(dist)) if n_m else None,
        "median_offset_px": {"dy": float(np.median(dy)) if n_m else None,
                             "dx": float(np.median(dx)) if n_m else None},
    }
    per_frame = per_frame_table(spots_a, spots_b, fm, dist)

    # Tracks
    pa, pb = track_points(ra), track_points(rb)
    tracks_block: Optional[dict[str, Any]] = None
    not_compared: Optional[str] = None
    track_rows = []
    if pa.empty or pb.empty:
        not_compared = f"{la if pa.empty else lb} has no tracks"
    else:
        tfm, tia, tib, tdist = match_spots(pa, pb, match_px)
        fa = _follow(pa, tia, pb, tib, tdist)
        fb = _follow(pb, tib, pa, tia, tdist)
        shifted = fa[fa["status"] == "shifted"]["track_id"].tolist()
        tracks_block = {
            "rule": "a track is followed by the other side's track holding most of its matched "
                    "points, when that is at least half of its points; shifted when their median "
                    "distance exceeds 1 px",
            "a_total": int(len(fa)), "a_followed": int((fa["status"] != "not_followed").sum()),
            "b_total": int(len(fb)), "b_followed": int((fb["status"] != "not_followed").sum()),
            "shifted": int(len(shifted)), "shifted_threshold_px": SHIFT_PX,
            "shifted_a_track_ids": [int(t) for t in shifted[:MAX_SHIFTED_IDS]],
        }
        for side, label, table in (("A", la, fa), ("B", lb, fb)):
            t = table.copy()
            t.insert(0, "name", label)
            t.insert(0, "side", side)
            track_rows.append(t)

    ga, gb = growth_of(ra), growth_of(rb)
    if ga["median_um_min"] is not None and gb["median_um_min"] is not None:
        growth_block = {"difference_um_min": gb["median_um_min"] - ga["median_um_min"], "not_computed_reason": None}
    else:
        which = la if ga["median_um_min"] is None else lb
        growth_block = {"difference_um_min": None,
                        "not_computed_reason": f"{which}'s growth rate is {_rate(ga if which == la else gb)}"}

    ta = truth_of(ra, spots_a, gt, match_px) if gt is not None else None
    tb = truth_of(rb, spots_b, gt, match_px) if gt is not None else None

    # The picture
    pick = per_frame.assign(total=per_frame["a_spots"] + per_frame["b_spots"])
    frame = int(pick.sort_values(["total", "frame"], ascending=[False, True])["frame"].iloc[0])
    frame_img = None
    if movie_obj is not None:
        frames = np.asarray(movie_obj.frames)
        if 0 <= frame < frames.shape[0]:
            frame_img = frames[frame]
    _check_leaves(out)
    picture = out / "compare.png"
    truth_spots = None
    if gt is not None:
        tp = gt.points
        if "gap" in tp:
            tp = tp[~tp["gap"].astype(bool)]
        truth_spots = tp[tp["frame"].to_numpy() == frame][["y_px", "x_px"]]
    draw_picture(picture, frame, frame_img, (int(ra.source.height_px), int(ra.source.width_px)),
                 spots_a, spots_b, ia, ib, fm, per_frame, la, lb, spots_block,
                 truth_spots=truth_spots)

    # The lines
    if gt is None:
        # Each rate keeps its status: without it two rates with caveats read
        # like two clean ones. A withheld rate's status is its value.
        from .cli import _STATUS_WORDS  # noqa: PLC0415

        def status(g: Mapping[str, Any]) -> str:
            return _STATUS_WORDS.get(g["status"], g["status"].replace("_", " "))

        # A shared status leads, so the line stays within the 60-word budget.
        if ga["status"] == gb["status"] and ga["median_um_min"] is not None and gb["median_um_min"] is not None:
            rates = f"Growth rate {status(ga)}: {la} {_rate(ga)}, {lb} {_rate(gb)} µm/min"
        else:
            unit = lambda g: f" µm/min ({status(g)})" if g["median_um_min"] is not None else ""  # noqa: E731
            rates = f"Growth rate: {la} {_rate(ga)}{unit(ga)}, {lb} {_rate(gb)}{unit(gb)}"
        # The count, and the share of A's spots it is; nearness is measured
        # from B's position of each matched pair (the picture rings A's).
        only_b = spots_block["only_b"]
        near = spots_block["only_b_near_shared"]
        added = (f"adds {only_b:,} more, {f'{near:,}' if near else 'none'} within "
                 f"{NEAR_SHARED_PX:g} px of shared spots"
                 if only_b else "adds none of its own")
        first = (f"{lb} finds {_whole(spots_block['found_pct'])}% of {la}'s {n_a:,} spots and "
                 f"{added}. {rates}.")
    else:
        def f1(t: Mapping[str, Any]) -> str:
            return "n/a" if t["f1"] is None else f"{t['f1']:.2f}"
        def error(t: Mapping[str, Any], g: Mapping[str, Any]) -> str:
            # An error is quoted for a rate the reply withholds only with that word beside it.
            held = " (withheld)" if g["median_um_min"] is None and t["growth_error_pct"] is not None else ""
            return _signed(t["growth_error_pct"]) + held
        # Every detected spot, tracked or not; mt_synth scores tracked spots only.
        # A file saved without detections is scored on its tracked spots: say so.
        if src_a == src_b:
            scope = {"detections": "all detected spots", "track points": "tracked spots"}[src_a]
            first = (f"F1 against the truth, {scope}: {la} {f1(ta)}, {lb} {f1(tb)}; growth-rate error "
                     f"{error(ta, ga)} and {error(tb, gb)}.")
        else:
            # Within 60 words: an error measured on neither side is left to compare.json.
            scope = {"detections": "all its spots", "track points": "its tracked spots"}
            errors = (error(ta, ga), error(tb, gb))
            growth = "" if errors == ("not measured",) * 2 else f"; growth-rate error {errors[0]} and {errors[1]}"
            first = (f"F1 against the truth: {la} {f1(ta)} on {scope[src_a]}, {lb} {f1(tb)} on "
                     f"{scope[src_b]}{growth}.")
    lines = [first]
    if gt is not None:
        lines.append("One movie is one sample: repeat with other --seed values.")
    # At most 60 words above the file lines (each side's full growth line
    # is in compare.json, a.growth.line and b.growth.line). Spots of unlike
    # kinds (all against tracked) are not counted against each other here.
    if gt is None or src_a == src_b:
        lines.append(f"Spots within {match_px:g} px: {n_m} in both, {n_a - n_m} only {la}, "
                     f"{n_b - n_m} only {lb}.")
    off = spots_block["median_offset_px"]
    if n_m and math.hypot(off["dy"], off["dx"]) >= OFFSET_PRINT_PX:
        lines.append(f"{lb}'s spots sit {off['dy']:.1f} px down, {off['dx']:.1f} px right of "
                     f"{la}'s: check the CSV's pixel origin.")
    if tracks_block is not None:
        lines.append(f"Tracks with a partner: {la} {tracks_block['a_followed']} of "
                     f"{tracks_block['a_total']}, {lb} {tracks_block['b_followed']} of "
                     f"{tracks_block['b_total']}.")
        # A few shifted pairs are noise; many say the CSV's origin is off by a
        # pixel. The ids of every shifted pair stay in compare.json.
        if tracks_block["shifted"] >= max(1, SHIFT_PRINT_SHARE * tracks_block["a_followed"]):
            ids = ", ".join(str(t) for t in tracks_block["shifted_a_track_ids"][:5])
            more = " ..." if tracks_block["shifted"] > 5 else ""
            n_shift = tracks_block["shifted"]
            lines.append(f"{n_shift} partner {'pair' if n_shift == 1 else 'pairs'} over {SHIFT_PX:g} px apart: "
                         f"{la} {'track' if n_shift == 1 else 'tracks'} {ids}{more}.")
    else:
        lines.append(f"Tracks: not compared, {not_compared}.")
    # The difference of the rates and each side's rate against the true one
    # are in compare.json (growth, a.truth, b.truth); line 1 carries both.
    # Scored on unlike spots, precision and recall stay there too: with a
    # growth error and no movie the reply would pass 60 words.
    if ta is not None and tb is not None and src_a == src_b:
        p = lambda v: "n/a" if v is None else f"{v:.2f}"  # noqa: E731
        lines.append(f"Precision {p(ta['precision'])} and {p(tb['precision'])}; "
                     f"recall {p(ta['recall'])} and {p(tb['recall'])}.")
    if frame_img is not None:
        lines.append(f"Picture: {picture} (frame {frame}).")
    else:
        # No movie, no frame: the picture holds the spot counts per frame only.
        name = Path(ra.source.filename).name if ra.source.filename else "the movie"
        lines.append(f"Picture: {picture} ({name} not found; pass --movie).")
    # The folder is resolved, never the file: a link in its place was refused above.
    folder = out.resolve()
    files = {
        "json": str(folder / "compare.json"), "picture": str(folder / "compare.png"),
        "frames_csv": str(folder / "compare_frames.csv"),
        "tracks_csv": str(folder / "compare_tracks.csv"),
        "columns": str(folder / "compare_columns.txt"),
    }
    lines.append(f"Files: {out}/compare.json, compare_frames.csv, compare_tracks.csv, compare_columns.txt.")

    # Files
    from . import __version__  # noqa: PLC0415
    from .io import COLUMN_GUIDE, _atomic_write_bytes, columns_guide_text  # noqa: PLC0415

    per_frame.to_csv(files["frames_csv"], index=False, float_format="%.4g")
    tracks_csv = (pd.concat(track_rows, ignore_index=True) if track_rows
                  else pd.DataFrame(columns=[c for c, _u, _m in COLUMN_GUIDE["compare_tracks"]]))
    if len(tracks_csv):
        tracks_csv["partner_track_id"] = tracks_csv["partner_track_id"].astype("Int64")
    tracks_csv.to_csv(files["tracks_csv"], index=False, float_format="%.4g")
    _atomic_write_bytes(files["columns"], columns_guide_text(
        {"compare_frames.csv": "compare_frames", "compare_tracks.csv": "compare_tracks"},
        title=f"Columns of the comparison of {la} (A) and {lb} (B)",
    ).encode("utf-8"))

    sides = []
    for nm, res, file, spots, src, g, t in ((names[0], ra, file_a, spots_a, src_a, ga, ta),
                                            (names[1], rb, file_b, spots_b, src_b, gb, tb)):
        sides.append({**nm, "file": str(Path(file).expanduser().resolve()), "spots_source": src,
                      "n_spots": int(len(spots)), "n_tracks": int(res.n_tracks), "growth": g, "truth": t})
    doc = {
        "schema": SCHEMA, "mtrack_version": __version__,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "answer": first, "lines": lines,
        "movie": {"filename": ra.source.filename, "sha256": ra.source.sha256,
                  "n_frames": int(ra.source.n_frames), "height_px": int(ra.source.height_px),
                  "width_px": int(ra.source.width_px), "pixel_size_um": float(ra.calib.pixel_size_um),
                  "frame_interval_s": float(ra.calib.frame_interval_s)},
        "match_px": float(match_px), "matching_rule": MATCHING_RULE,
        "a": sides[0], "b": sides[1], "spots": spots_block, "tracks": tracks_block,
        "tracks_not_compared": not_compared, "growth": growth_block,
        "picture_frame": frame, "picture_movie": movie_path, "files": files,
        "ground_truth_note": unchecked,
    }
    text = json.dumps(_json_safe(doc), indent=1, ensure_ascii=False, allow_nan=False)
    _atomic_write_bytes(files["json"], (text + "\n").encode("utf-8"))
    return doc


#: The files compare() writes in its folder, and how an earlier comparison's copy begins.
_LEAVES = {
    "compare.json": b'"schema": "' + SCHEMA.encode() + b'"',
    "compare.png": b"\x89PNG",
    "compare_frames.csv": b"frame,a_spots,b_spots",
    "compare_tracks.csv": b"side,name,track_id",
    "compare_columns.txt": b"Columns of ",
}


def _check_leaves(out: Path) -> None:
    """Refuse symlinks and unrelated files at comparison output paths. Replace recognized
    comparison outputs.
    """
    for name, marker in _LEAVES.items():
        path = out / name
        if path.is_symlink():
            raise ValueError(f"{path} is a symbolic link; choose another output folder.")
        if not path.exists():
            continue
        if not path.is_file():
            raise ValueError(f"{path} is not a file; choose another output folder.")
        with path.open("rb") as handle:
            head = handle.read(4096)
        earlier = marker in head if name == "compare.json" else head.startswith(marker)
        if not earlier:
            raise ValueError(f"{path} is not from an earlier comparison; choose another output folder.")


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if math.isfinite(v) else None
    return obj


def add_parser(sub: Any) -> None:
    """The ``mtrack compare`` parser."""
    p = sub.add_parser(
        "compare",
        help="compare two results of one movie: another detector or tool against mtrack",
        description="Match the spots and tracks of two results of the same movie (mtrack's "
                    "detector against another detector's spots, or mtrack's tracks against "
                    "imported ones), print who finds what and both growth rates, and draw "
                    "compare.png. With --truth (mtrack synth's groundtruth.json) each side is "
                    "scored against the truth.",
    )
    p.add_argument("result_a", metavar="RESULT_A", help="the reference result JSON (usually mtrack's own)")
    p.add_argument("result_b", metavar="RESULT_B", help="the other result JSON of the same movie")
    p.add_argument("--truth", metavar="GROUNDTRUTH.json", default=None,
                   help="ground truth written by mtrack synth: adds precision, recall, F1 and "
                        "growth-rate error for each side")
    p.add_argument("--match-px", type=float, default=DEFAULT_MATCH_PX, metavar="PX",
                   help="two spots in the same frame match when at most PX pixels apart (default 3)")
    p.add_argument("--movie", metavar="MOVIE", default=None,
                   help="the movie, for the picture's background (default: the movie named in "
                        "the result, beside it, when its checksum fits)")
    p.add_argument("--out-dir", metavar="DIR", default=None,
                   help="folder for compare.json, compare.png and the CSVs (default: "
                        "compare_<A>_<B> beside RESULT_B)")
    p.add_argument("--label-a", metavar="NAME", default=None, help="name shown for A")
    p.add_argument("--label-b", metavar="NAME", default=None, help="name shown for B")


def run_cli(args: Any) -> int:
    doc = compare(args.result_a, args.result_b, truth=args.truth, match_px=args.match_px,
                  movie=args.movie, out_dir=args.out_dir, label_a=args.label_a, label_b=args.label_b)
    print("\n".join(doc["lines"]))
    return 0

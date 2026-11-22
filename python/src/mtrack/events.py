"""Where events happen: comet endings, catastrophes and rescues, by region.

``comet_endings`` lists, one row per event, exactly the events the result's
own rate counts. For EB comets those are the endings in the numerator of the
disappearance rate (``summary.dynamics.catastrophe.risk_set.n_events_upper``),
found by the rule :func:`mtrack.dynamics.compute_summary` applies. For
labelled microtubule tips they are the catastrophes and rescues of the
result's own transition counts.

``region_rates`` splits the same estimate between regions of the image without
tracking again. Each growth interval belongs to the region where the comet was
at its start, the point an ending in that interval would have been seen; each
ending belongs to the region where the comet was last seen. A comet that
crosses a region's edge moves from one region's risk set to the other's and
is no ending in either. So the regions and the rest of the field add up to the
whole field exactly, in endings and in intervals at risk, and the whole field
is the result's own estimate.

The rule is copied from ``dynamics.compute_summary`` (the comet risk-set walk);
``tests/test_events_endings.py`` pins that the copy and the summary agree on
real and simulated movies.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from itertools import chain
import math
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

__all__ = [
    "COLUMNS",
    "MIN_ENDINGS",
    "comet_endings",
    "events_record",
    "region_rates",
    "part_labels",
    "PART_NAMES",
    "picture",
]

#: Columns of :func:`comet_endings`, in order.
COLUMNS = ("track_id", "frame", "time_s", "y_px", "x_px", "kind", "at_field_edge")

#: The field-edge band of the estimator, in pixels (``compute_summary``'s
#: ``border_px`` default, which every caller in this package uses).
BORDER_PX = 5.0

#: Largest relative distance from a rate to the upper end of its 95% interval
#: that a reported rate may have.
MAX_UPPER_EXCESS = 0.5


def _min_endings(excess: float = MAX_UPPER_EXCESS) -> int:
    """Fewest endings whose exact Poisson 95% upper bound is within ``excess``.

    With k endings the count's upper bound is chi2(0.975, 2k + 2) / 2. Below
    the returned k it lies more than ``excess`` above k, so the rate could not
    be told from one 1 + ``excess`` times larger.
    """
    from scipy.stats import chi2  # noqa: PLC0415

    k = 1
    while chi2.ppf(0.975, 2 * (k + 1)) / 2.0 > (1.0 + excess) * k:
        k += 1
    return k


#: Fewest endings a region's rate is reported on: 24, where the 95% interval
#: of the count first reaches no more than 50% above it. The rate's interval
#: goes through the hazard transform, so at a high ending chance per frame it
#: reaches further (61% above at 24 endings in a high-hazard check); the rule
#: and the sentences that state it name the count.
MIN_ENDINGS = _min_endings()


# --------------------------------------------------------------------------- #
# Reading a result
# --------------------------------------------------------------------------- #


def _as_result(result: Any):
    from .types import Result  # noqa: PLC0415

    if isinstance(result, Result):
        return result
    if isinstance(result, (str, Path)):
        from .regions import _read_tracking_result  # noqa: PLC0415

        return _read_tracking_result(Path(result).expanduser())[0]
    raise ValueError("result must be an mtrack Result or the path of a result or viewer file")


def _analysed(result):
    """The result as its own rates read it, without the tracks a review rejected.

    A reviewed result keeps rejected tracks for audit, marked
    ``status == "rejected"``; the summary's growth and disappearance rates
    leave them out, so the endings and region rates here leave them out too.
    """
    import dataclasses  # noqa: PLC0415

    stats = getattr(result, "track_stats", None)
    if stats is None or stats.empty or not {"status", "track_id"} <= set(stats.columns):
        return result
    drop = {int(t) for t in stats.loc[stats["status"] == "rejected", "track_id"]}
    if not drop:
        return result
    return dataclasses.replace(
        result,
        points=result.points[~result.points["track_id"].isin(drop)],
        segments=result.segments[~result.segments["track_id"].isin(drop)],
    )


def _summary_dynamics(result) -> dict[str, Any]:
    summary = result.summary if isinstance(result.summary, Mapping) else {}
    dyn = summary.get("dynamics")
    return dict(dyn) if isinstance(dyn, Mapping) else {}


def _comet_mode(result) -> bool:
    dyn = _summary_dynamics(result)
    if "comet_mode" in dyn:
        return bool(dyn["comet_mode"])
    params = result.params.get("dynamics") if isinstance(result.params, Mapping) else None
    if isinstance(params, Mapping) and "comet_mode" in params:
        return bool(params["comet_mode"])
    attrs = getattr(result.segments, "attrs", {}).get("mtrack_dynamics") or {}
    return bool(attrs.get("comet_mode", True))


def _real_points(result) -> dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Frames, y and x of every track's real (not gap-filled) detections."""
    p = result.points
    out: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    if p is None or len(p) == 0:
        return out
    if "gap" in p.columns:
        p = p[~p["gap"].fillna(False).astype(bool)]
    p = p.sort_values(["track_id", "frame"], kind="stable")
    for tid, g in p.groupby("track_id", sort=True):
        out[int(tid)] = (
            g["frame"].to_numpy(dtype=np.int64),
            g["y_px"].to_numpy(dtype=float),
            g["x_px"].to_numpy(dtype=float),
        )
    return out


def _last_points(result) -> dict[int, tuple[int, float, float]]:
    """Each track's last point (any row), as compute_summary reads it."""
    p = result.points
    out: dict[int, tuple[int, float, float]] = {}
    if p is None or len(p) == 0:
        return out
    p = p.sort_values(["track_id", "frame"], kind="stable")
    last = p.groupby("track_id", sort=True).tail(1)
    for row in last.itertuples(index=False):
        out[int(row.track_id)] = (int(row.frame), float(row.y_px), float(row.x_px))
    return out


def _at_edge(y: float, x: float, shape: Optional[tuple[int, int]]) -> bool:
    if shape is None:
        return False
    h, w = shape
    return bool(
        y <= BORDER_PX or x <= BORDER_PX or y >= h - 1 - BORDER_PX or x >= w - 1 - BORDER_PX
    )


def _shape(result) -> Optional[tuple[int, int]]:
    h, w = result.source.height_px, result.source.width_px
    return (int(h), int(w)) if h and w else None


def _transitions(result):
    from .dynamics import _transitions as _tr  # noqa: PLC0415

    dyn = _summary_dynamics(result)
    strict = bool(dyn.get("strict_transitions", True))
    bridge = bool(dyn.get("bridge_pauses", True))
    seg = result.segments.copy()
    seg.attrs = {}
    seg["kind"] = seg["kind"].astype(str)
    return _tr(seg, strict=strict, bridge_pauses=bridge, count_raw=not strict)


def _roi_record(result) -> Optional[Mapping[str, Any]]:
    roi = result.params.get("roi") if isinstance(result.params, Mapping) else None
    return roi if isinstance(roi, Mapping) else None


# --------------------------------------------------------------------------- #
# The comet risk set, interval by interval
# --------------------------------------------------------------------------- #


class _RiskSet:
    """The comet ending rate's intervals at risk and endings, with positions.

    ``intervals`` holds one row per growth interval in which a counted ending
    was possible and did not happen: track, start frame k, and the comet's
    position at k (its latest real detection at or before k). ``endings``
    holds one row per counted ending. The estimator's ``intervals_at_risk``
    is ``len(intervals) + len(endings)``: each ending adds the interval in
    which it happened.
    """

    def __init__(self, result) -> None:
        result = _analysed(result)
        dyn = _summary_dynamics(result)
        cat = dyn.get("catastrophe") if isinstance(dyn.get("catastrophe"), Mapping) else {}
        risk = cat.get("risk_set") if isinstance(cat.get("risk_set"), Mapping) else None
        if risk is None:
            raise ValueError(
                "this result holds no comet disappearance estimate (it was saved by an older "
                "mtrack, or the movie length was unknown); track the movie again"
            )
        if _roi_record(result) is not None:
            raise ValueError(
                "this result was tracked inside a region of interest, so comets leaving it were "
                "censored at its edge; track the whole field to compare parts of it"
            )
        self.stored = dict(risk)
        self.dt_s = float(result.calib.frame_interval_s)
        self.n_min = int(risk["qualifying_detections"])
        n_frames = int(result.source.n_frames)
        window = int(cat.get("movie_end_window_frames") or 0)
        self.end_cutoff = n_frames - 1 - window
        self.shape = _shape(result)
        real = _real_points(result)
        last = _last_points(result)
        qual = {tid: int(f[self.n_min - 1]) for tid, (f, _y, _x) in real.items()
                if f.size >= self.n_min}
        tr = _transitions(result)

        # Endings: last phase growth, qualified, before the movie-end window.
        rows = []
        for tid in tr["end_growth"]:
            if tid not in last or tid not in qual:
                continue
            frame, y, x = last[tid]
            if frame >= self.end_cutoff:
                continue
            rows.append((tid, frame, y, x, _at_edge(y, x, self.shape)))
        self.endings = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "at_field_edge"])

        # Intervals: growth segments after the qualifying detection.
        seg = result.segments
        growth = seg[seg["kind"].astype(str) == "growth"]
        tids, ks, ys, xs = [], [], [], []
        trim = window > 0
        for tid, a, b in zip(
            growth["track_id"].to_numpy(), growth["start_frame"].to_numpy(),
            growth["end_frame"].to_numpy(),
        ):
            tid, a, b = int(tid), int(a), int(b)
            q = qual.get(tid)
            if b - a <= 0 or q is None:
                continue
            k = np.arange(max(a, q), b, dtype=np.int64)
            if trim:
                k = k[k < self.end_cutoff]
            if k.size == 0:
                continue
            f, y, x = real[tid]
            i = np.searchsorted(f, k, side="right") - 1
            keep = i >= 0
            k, i = k[keep], i[keep]
            tids.append(np.full(k.size, tid, dtype=np.int64))
            ks.append(k)
            ys.append(y[i])
            xs.append(x[i])
        self.intervals = pd.DataFrame({
            "track_id": np.concatenate(tids) if tids else np.zeros(0, np.int64),
            "frame": np.concatenate(ks) if ks else np.zeros(0, np.int64),
            "y_px": np.concatenate(ys) if ys else np.zeros(0),
            "x_px": np.concatenate(xs) if xs else np.zeros(0),
        })

    def totals(self) -> tuple[int, int]:
        n = int(len(self.endings))
        return n, int(len(self.intervals)) + n


def hazard_rate(endings: int, intervals: int, dt_s: float) -> Optional[float]:
    """``-ln(1 - endings / intervals) / dt`` per minute, as the summary computes it."""
    if intervals <= 0 or dt_s <= 0:
        return None
    h = endings / intervals
    if h >= 1.0:
        return None
    return -math.log1p(-h) / dt_s * 60.0


def _rate_interval(endings: int, intervals: int, dt_s: float) -> Optional[list[float]]:
    from .dynamics import ending_rate_interval  # noqa: PLC0415

    ci = ending_rate_interval(
        {"n_events_upper": int(endings), "intervals_at_risk_upper": int(intervals)}, dt_s
    )
    return None if ci is None else [float(ci[0]), float(ci[1])]


# --------------------------------------------------------------------------- #
# Labelled tips: catastrophes and rescues from the segment table
# --------------------------------------------------------------------------- #


def _tip_events(result) -> pd.DataFrame:
    """Catastrophes and rescues by the result's own convention, with positions.

    The same phase sequence ``dynamics._transitions`` counts: pauses folded into
    the preceding phase (bridged, the default) and consecutive equal phases
    collapsed. The event frame is the first frame of the new phase.
    """
    from .dynamics import _bridge  # noqa: PLC0415

    result = _analysed(result)
    dyn = _summary_dynamics(result)
    strict = bool(dyn.get("strict_transitions", True))
    bridge = bool(dyn.get("bridge_pauses", True))
    real = _real_points(result)
    seg = result.segments.sort_values(["track_id", "segment_index"], kind="stable")
    rows = []
    for tid, g in seg.groupby("track_id", sort=True):
        kinds = [str(k) for k in g["kind"]]
        backward = (g["backward"].fillna(False).to_numpy(dtype=bool)
                    if "backward" in g.columns else np.zeros(len(g), bool))
        kinds = ["backward" if b else k for k, b in zip(kinds, backward)]
        seq = _bridge(kinds) if (bridge and strict) else kinds
        starts = g["start_frame"].to_numpy(dtype=np.int64)
        prev = None
        for kind, start in zip(seq, starts):
            if prev is not None and kind != prev:
                if strict:
                    event = ("catastrophe" if (prev, kind) == ("growth", "shrink") else
                             "rescue" if (prev, kind) == ("shrink", "growth") else None)
                else:
                    event = ("catastrophe" if kind == "shrink" and prev in ("growth", "pause") else
                             "rescue" if prev == "shrink" and kind in ("growth", "pause") else None)
                if event is not None:
                    rows.append((int(tid), int(start), event))
            prev = kind
    out = []
    for tid, frame, kind in rows:
        f, y, x = real.get(tid, (np.zeros(0, np.int64), np.zeros(0), np.zeros(0)))
        if f.size == 0:
            continue
        i = max(int(np.searchsorted(f, frame, side="right")) - 1, 0)
        out.append((tid, frame, float(y[i]), float(x[i]), kind))
    return pd.DataFrame(out, columns=["track_id", "frame", "y_px", "x_px", "kind"])


# --------------------------------------------------------------------------- #
# Public: the rows
# --------------------------------------------------------------------------- #


def comet_endings(result: Any) -> pd.DataFrame:
    """One row per event the result's own rate counts (see the module docstring).

    Columns, in order: track_id, frame, time_s, y_px, x_px, kind, at_field_edge.
    For a comet result ``kind`` is ``"ending"`` and the rows are the numerator of
    the disappearance rate, including the endings within 5 px of the image
    edge, which that rate counts (``at_field_edge`` true; drop them for the
    estimate that censors them). Tracks seen inside the movie-end window,
    tracks that never reached the track minimum and tracks ending in backward
    motion give no row. For a labelled-tip result ``kind`` is ``"catastrophe"``
    or ``"rescue"``.
    """
    res = _as_result(result)
    dt = float(res.calib.frame_interval_s or 0.0)
    shape = _shape(res)
    if _comet_mode(res):
        table = _RiskSet(res).endings.copy()
        table["kind"] = "ending"
    else:
        table = _tip_events(res)
        table["at_field_edge"] = [_at_edge(y, x, shape) for y, x in
                                  zip(table["y_px"], table["x_px"])]
    table["time_s"] = table["frame"].astype(float) * dt
    table = table.sort_values(["frame", "track_id"], kind="stable").reset_index(drop=True)
    table["track_id"] = table["track_id"].astype(np.int64)
    table["frame"] = table["frame"].astype(np.int64)
    table["at_field_edge"] = table["at_field_edge"].astype(bool)
    return table[list(COLUMNS)]


def events_record(result: Any) -> dict[str, Any]:
    """The rows of :func:`comet_endings` as JSON for pages and the viewer."""
    res = _as_result(result)
    comet = _comet_mode(res)
    table = comet_endings(res)
    rows = [
        [int(r.track_id), int(r.frame), round(float(r.time_s), 4), round(float(r.y_px), 4),
         round(float(r.x_px), 4), str(r.kind), bool(r.at_field_edge)]
        for r in table.itertuples(index=False)
    ]
    if comet:
        counts = {"ending": len(rows)}
        rule = ("Each row is a comet ending the disappearance rate counts: the comet's last "
                "point, once its track reached the track minimum and before the movie's last "
                "frames; endings within 5 px of the image edge are counted and flagged.")
    else:
        counts = {"catastrophe": int((table["kind"] == "catastrophe").sum()),
                  "rescue": int((table["kind"] == "rescue").sum())}
        rule = ("Each row is a catastrophe (growth to shrinkage) or a rescue (shrinkage to "
                "growth) the result counts, at the first frame of the new phase.")
    return {"schema": "mtrack.events.v1", "marker": "comet" if comet else "labelled_tip",
            "n_rows": len(rows), "counts": counts, "columns": list(COLUMNS), "rows": rows,
            "rule": rule}


# --------------------------------------------------------------------------- #
# Named parts of the image
# --------------------------------------------------------------------------- #

#: Plain names for parts of the field, and their spellings.
PART_NAMES = {
    "left": ("left", "left half"),
    "right": ("right", "right half"),
    "top": ("top", "top half", "upper half"),
    "bottom": ("bottom", "bottom half", "lower half"),
    "upper left": ("upper left", "upper-left", "top left", "top-left", "upper left quarter"),
    "upper right": ("upper right", "upper-right", "top right", "top-right", "upper right quarter"),
    "lower left": ("lower left", "lower-left", "bottom left", "bottom-left", "lower left quarter"),
    "lower right": ("lower right", "lower-right", "bottom right", "bottom-right", "lower right quarter"),
    "centre": ("centre", "center", "middle", "central"),
    "cell body": ("cell body", "body", "soma"),
    "near the cell body": ("near the cell body", "near cell body", "near the body", "close to the cell body"),
    "middle of the processes": ("middle of the processes", "middle distance", "midway"),
    "far from the cell body": ("far from the cell body", "far from cell body", "far from the body",
                               "process tips", "tips of the processes", "periphery"),
}
QUARTERS = ("upper left", "upper right", "lower left", "lower right")
BODY_PARTS = ("cell body", "near the cell body", "middle of the processes", "far from the cell body")


def canonical_part(name: str) -> str:
    key = " ".join(str(name).strip().lower().replace("_", " ").split())
    if key.startswith("the "):
        key = key[4:]
    for canonical, spellings in PART_NAMES.items():
        if key in spellings:
            return canonical
    choices = ", ".join(PART_NAMES)
    raise ValueError(f"unknown part {name!r}; name one of: {choices}, or give a polygon")


def _rect_part(name: str, h: int, w: int) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    top, left = yy < h / 2.0, xx < w / 2.0
    masks = {
        "left": left, "right": ~left, "top": top, "bottom": ~top,
        "upper left": top & left, "upper right": top & ~left,
        "lower left": ~top & left, "lower right": ~top & ~left,
        "centre": (yy >= h / 4.0) & (yy < 3 * h / 4.0) & (xx >= w / 4.0) & (xx < 3 * w / 4.0),
    }
    return masks[name]


def cell_body_zones(movie_frames: np.ndarray, pixel_size_um: float) -> dict[str, Any]:
    """Cell body and three distance bands along the processes, from the movie.

    The cell outline and body are :func:`mtrack.biology.cell_mask_from_movie` and
    :func:`mtrack.biology.find_cell_body` (the body zone is 1.5 body radii).
    The rest of the cell is split into thirds of the distance from the body
    centre measured along paths inside the cell, between the body zone's edge
    and the farthest cell pixel. Pixels outside the cell, or that no path inside
    the cell reaches, belong to no zone.
    """
    from .biology import _geodesic_distance, cell_mask_from_movie, find_cell_body  # noqa: PLC0415

    mask, _info = cell_mask_from_movie(movie_frames, pixel_size_um)
    body = find_cell_body(mask, pixel_size_um)
    out: dict[str, Any] = {"found": bool(body.get("found")), "reason": body.get("reason"),
                           "centre_yx": body.get("centre_yx"), "radius_um": body.get("radius_um"),
                           "zones": {}, "cell_mask": mask}
    if not body.get("found"):
        return out
    # Distance along processes means nothing for a cell without processes, or
    # for a field with no cell at all, where the outline is noise.
    if not body.get("has_processes"):
        out["found"] = False
        out["reason"] = body.get("reason") or "the cell has no elongated processes"
        return out
    zone = np.asarray(body["_body"], bool)
    geo = _geodesic_distance(mask, body["centre_yx"])
    # The segments CSV's distance_from_body_um samples this same map.
    out["distance_px"] = np.where(mask, geo, np.inf)
    outside = mask & ~zone & np.isfinite(geo)
    if not outside.any():
        out["zones"] = {"cell body": zone}
        return out
    d = geo[outside]
    lo, hi = float(d.min()), float(d.max())
    step = (hi - lo) / 3.0
    near = outside & (geo <= lo + step)
    far = outside & (geo > lo + 2 * step)
    middle = outside & ~near & ~far
    out["zones"] = {"cell body": zone, "near the cell body": near,
                    "middle of the processes": middle, "far from the cell body": far}
    out["band_edges_um"] = [lo * pixel_size_um, (lo + step) * pixel_size_um,
                            (lo + 2 * step) * pixel_size_um, hi * pixel_size_um]
    return out


def polygon_mask(vertices: Sequence[Sequence[float]], h: int, w: int) -> np.ndarray:
    """Pixels whose centres lie inside a (y, x) polygon."""
    from matplotlib.path import Path as MplPath  # noqa: PLC0415

    verts = np.asarray(vertices, dtype=float)
    if verts.ndim != 2 or verts.shape[1] != 2 or len(verts) < 3:
        raise ValueError("a polygon needs at least three (y, x) vertices")
    yy, xx = np.mgrid[0:h, 0:w]
    # A centre on an edge falls in or out by vertex order: orient the polygon so every order counts alike.
    xy = verts[:, ::-1]
    if np.sum(xy[:, 0] * np.roll(xy[:, 1], -1) - np.roll(xy[:, 0], -1) * xy[:, 1]) < 0:
        xy = xy[::-1]
    path = MplPath(xy)
    inside = path.contains_points(np.column_stack([xx.ravel(), yy.ravel()]))
    return inside.reshape(h, w)


def part_labels(
    shape: tuple[int, int], parts: Sequence[str] = (),
    polygons: Sequence[tuple[str, Sequence[Sequence[float]]]] = (),
    body_zones: Optional[Mapping[str, np.ndarray]] = None,
    *, area_masks: Iterable[tuple[str, np.ndarray]] = (),
) -> tuple[np.ndarray, dict[int, str]]:
    """A YX label image from named parts and polygons, and the region names.

    Regions must not overlap: a comet interval belongs to one region, so the
    regions and the rest of the field add up to the whole field.
    """
    h, w = shape
    labels = np.zeros((h, w), dtype=np.int32)
    names: dict[int, str] = {}
    masks: list[tuple[str, np.ndarray]] = []
    for raw in parts:
        name = canonical_part(raw)
        if name in BODY_PARTS:
            if not body_zones or name not in body_zones:
                raise ValueError(
                    f"'{name}' needs the cell body, which was not found: pass the movie so the cell "
                    "can be outlined, or name parts of the image (left, lower left, centre) instead")
            masks.append((name, np.asarray(body_zones[name], bool)))
        else:
            masks.append((name, _rect_part(name, h, w)))
    for name, verts in polygons:
        masks.append((name, polygon_mask(verts, h, w)))
    for index, (name, mask) in enumerate(chain(masks, area_masks), start=1):
        if not mask.any():
            raise ValueError(f"region '{name}' covers no pixel of the image")
        clash = labels[mask]
        if np.any(clash > 0):
            other = names[int(clash[clash > 0][0])]
            raise ValueError(
                f"'{name}' overlaps '{other}'; regions must not overlap so that they and the rest "
                "add up to the whole field. Compare them in separate calls")
        labels[mask] = index
        names[index] = name
    return labels, names


# --------------------------------------------------------------------------- #
# Rates by region
# --------------------------------------------------------------------------- #


def _sample(labels: np.ndarray, frames: np.ndarray, ys: np.ndarray, xs: np.ndarray,
            ambiguous: Optional[np.ndarray] = None) -> np.ndarray:
    """Region id at each point (0 = none), sampled as assign_regions samples."""
    h, w = labels.shape[-2:]
    yi = np.clip(np.floor(np.asarray(ys, float) + 0.5).astype(np.int64), 0, h - 1)
    xi = np.clip(np.floor(np.asarray(xs, float) + 0.5).astype(np.int64), 0, w - 1)
    if labels.ndim == 3:
        out = labels[np.asarray(frames, np.int64), yi, xi].astype(np.int64)
        amb = ambiguous[np.asarray(frames, np.int64), yi, xi] if ambiguous is not None else None
    else:
        out = labels[yi, xi].astype(np.int64)
        amb = ambiguous[yi, xi] if ambiguous is not None else None
    if amb is not None:
        out = np.where(amb, 0, out)
    return out


def _trust(result) -> tuple[str, Optional[str], list[str]]:
    """The source result's event-rate status, its blocking reason and caveats.

    Assessed under the current trust rules, as every other surface does: a
    result stored by an older build, or with no trust block, is reassessed, so
    a rate the source now withholds is withheld in every region too.
    """
    from .trust import trust_for_result  # noqa: PLC0415

    trust = trust_for_result(result)
    entry = trust.get("event_rates") if isinstance(trust, Mapping) and isinstance(trust.get("event_rates"), Mapping) else None
    if entry is None:
        return "usable_with_caveats", None, ["the result predates trust checks"]
    status = str(entry.get("status") or "usable_with_caveats")
    blocking = [str(r.get("reason")) for r in entry.get("blocking") or [] if isinstance(r, Mapping)]
    caveats = [str(r.get("reason")) for r in entry.get("caveats") or [] if isinstance(r, Mapping)]
    return status, (blocking[0] if blocking else None), caveats


def _rate_block(name: str, endings: int, intervals: int, dt_s: float, source_status: str,
                source_block: Optional[str]) -> dict[str, Any]:
    rate = hazard_rate(endings, intervals, dt_s)
    ci = _rate_interval(endings, intervals, dt_s)
    status, reason = source_status, None
    if source_status == "withheld":
        reason = source_block or "the whole field's disappearance rate is withheld"
    elif source_status == "not_measured" or rate is None:
        status = "withheld"
        reason = "no comet growth was tracked here" if intervals == 0 else (
            f"all {endings} intervals at risk ended, so the rate has no upper end"
            if 0 < endings == intervals else source_block or "the rate could not be computed")
    bound = None
    if status != "withheld" and endings < MIN_ENDINGS:
        status = "withheld"
        bound = upper_bound_rate(endings, intervals, dt_s)
        below = f"below {_fmt_rate(bound)} per min (95% bound); " if bound is not None else ""
        reason = (f"only {endings} ending{'' if endings == 1 else 's'}: the rate is {below}a rate needs at least "
                  f"{MIN_ENDINGS} endings; with fewer, the count's 95% interval reaches over 50% above the count")
    elif status != "withheld" and ci is None:
        # Kept as a guard: with the binomial interval this cannot happen while a rate exists.
        status = "withheld"
        reason = (f"{endings} endings in {intervals * dt_s / 60.0:.1f} min of growth leave the rate's "
                  "95% interval with no upper end")
    return {
        "name": name, "endings": int(endings), "intervals_at_risk": int(intervals),
        "growth_time_at_risk_min": round(intervals * dt_s / 60.0, 6),
        "rate_per_min": None if status == "withheld" or rate is None else round(rate, 6),
        "ci95_per_min": None if status == "withheld" or ci is None else [round(ci[0], 6), round(ci[1], 6)],
        "upper_bound_per_min": None if bound is None else round(bound, 6),
        "status": status, "reason": reason,
    }


def upper_bound_rate(endings: int, intervals: int, dt_s: float) -> Optional[float]:
    """One-sided 95% upper bound of the ending rate, per minute.

    The exact binomial bound on the ending probability per interval at risk,
    beta(0.95, k + 1, n - k), through the rate's own transform; as
    ``mtrack.dynamics.ending_rate_interval``.
    """
    from scipy.stats import beta  # noqa: PLC0415

    if intervals <= 0 or dt_s <= 0 or endings >= intervals:
        return None
    hi = float(beta.ppf(0.95, int(endings) + 1, int(intervals) - int(endings)))
    return -math.log1p(-hi) / dt_s * 60.0


def _ratio(e1: int, i1: int, e2: int, i2: int, dt_s: float) -> tuple[Optional[float], Optional[list[float]]]:
    """Ratio of two ending rates and its 95% interval.

    The interval is the exact conditional one for two Poisson counts: given
    e1 + e2 endings, e1 is binomial with p = r1 i1 / (r1 i1 + r2 i2)
    (Clopper-Pearson), mapped to the per-interval hazard ratio and scaled by
    the ratio of the hazard transform at the point estimate.
    """
    from scipy.stats import beta  # noqa: PLC0415

    r1, r2 = hazard_rate(e1, i1, dt_s), hazard_rate(e2, i2, dt_s)
    if r1 is None or r2 is None or r2 <= 0 or i1 <= 0 or i2 <= 0:
        return None, None
    ratio = r1 / r2
    n = e1 + e2
    if n == 0 or e1 == 0 or e2 == 0:
        return ratio, None
    lo_p = float(beta.ppf(0.025, e1, n - e1 + 1))
    hi_p = float(beta.ppf(0.975, e1 + 1, n - e1))
    to_ratio = lambda p: (p / (1.0 - p)) * (i2 / i1)  # noqa: E731
    simple = (e1 / i1) / (e2 / i2)
    scale = ratio / simple
    return ratio, [to_ratio(lo_p) * scale, to_ratio(hi_p) * scale]


def _fmt_rate(v: Optional[float]) -> str:
    return "n/a" if v is None else (f"{v:.1f}" if v < 100 else f"{v:.0f}")


def _status_words(status: str) -> str:
    return {"usable": "usable", "usable_with_caveats": "usable with caveats",
            "withheld": "withheld", "not_measured": "not measured"}.get(status, status)


def _where(name: str) -> str:
    n = name.strip()
    if n.lower().startswith(("near ", "far ", "inside ", "outside ")):
        return n
    if n.lower() in ("rest of the field", "the rest", "everything outside it"):
        return "in the rest"
    if n.lower() in PART_NAMES or n.lower() in ("cell body",):
        return f"in the {n}"
    return f"in {n}"


def region_rates(result: Any, labels: np.ndarray, names: Mapping[int, str],
                 ambiguous: Optional[np.ndarray] = None, *,
                 rest_name: str = "rest of the field",
                 compare_within_regions: bool = False) -> dict[str, Any]:
    """Disappearance rate (comets) in every region, in the rest and in the whole field.

    Returns the ``disappearance`` block of the regions record: whole_field,
    rest, regions, comparison and first_line. Each region is compared with everything outside
    it, or, with ``compare_within_regions`` (distance bands of a cell, whose
    rest is outside the cell outline), with the other regions only.
    """
    res = _as_result(result)
    if not _comet_mode(res):
        return _tip_region_rates(res, labels, names, ambiguous)
    risk = _RiskSet(res)
    dt = risk.dt_s
    labels = np.asarray(labels)
    ids = sorted(int(i) for i in names)
    iv_region = _sample(labels, risk.intervals["frame"].to_numpy(), risk.intervals["y_px"].to_numpy(),
                        risk.intervals["x_px"].to_numpy(), ambiguous)
    en_region = _sample(labels, risk.endings["frame"].to_numpy(), risk.endings["y_px"].to_numpy(),
                        risk.endings["x_px"].to_numpy(), ambiguous)
    status, block, caveats = _trust(res)
    total_e, total_i = risk.totals()
    whole = _rate_block("whole field", total_e, total_i, dt, status, block)

    def counts(mask_iv: np.ndarray, mask_en: np.ndarray) -> tuple[int, int]:
        e = int(mask_en.sum())
        return e, int(mask_iv.sum()) + e

    regions = []
    for rid in ids:
        e, i = counts(iv_region == rid, en_region == rid)
        block_r = _rate_block(names[rid], e, i, dt, status, block)
        block_r["region_id"] = rid
        regions.append(block_r)
    e_rest, i_rest = counts(iv_region == 0, en_region == 0)
    rest = _rate_block(rest_name, e_rest, i_rest, dt, status, block)

    comparison = []
    pool_e, pool_i = (total_e - e_rest, total_i - i_rest) if compare_within_regions else (total_e, total_i)
    for r in regions:
        e_out, i_out = pool_e - r["endings"], pool_i - r["intervals_at_risk"]
        ratio, ci = _ratio(r["endings"], r["intervals_at_risk"], e_out, i_out, dt)
        # Both sides pass the same rate gate as a region before a rate or a ratio is shown.
        outside = _rate_block("outside", e_out, i_out, dt, status, block)
        usable = r["status"] != "withheld" and outside["status"] != "withheld" and ratio is not None
        comparison.append({
            "region_id": r["region_id"], "name": r["name"],
            "outside": {"endings": e_out, "intervals_at_risk": i_out,
                        "rate_per_min": outside["rate_per_min"], "status": outside["status"]},
            "ratio": round(ratio, 4) if usable else None,
            "ratio_ci95": [round(ci[0], 4), round(ci[1], 4)] if usable and ci else None,
            "within_error": bool(ci[0] <= 1.0 <= ci[1]) if usable and ci else None,
        })
    reply = _reply_lines(regions, rest, comparison, whole,
                         other="the rest of the cell" if compare_within_regions else "outside it",
                         unit=_ending_rate_unit(risk.n_min), source_status=status)
    return {
        "compared_with": ("the other regions" if compare_within_regions
                          else "everything outside the region"),
        "estimator": risk.stored.get("estimator", "left_truncated_discrete_constant_hazard"),
        "marker": "comet",
        "frame_interval_s": dt,
        "qualifying_detections": risk.n_min,
        "min_endings": MIN_ENDINGS,
        "rule": ("Each growth interval counts in the region where the comet was at its start and "
                 "each ending where the comet was last seen; a comet crossing a region's edge moves "
                 "to the other side's count and is no ending. Regions and the rest add up to the "
                 "whole field, whose rate is the result's own."),
        "min_endings_rule": (f"A rate needs at least {MIN_ENDINGS} endings: with fewer, the 95% interval "
                             "of its count reaches more than 50% above the count. The rate's interval "
                             "reaches further when comets end within a few frames: 61% above at 24 "
                             "endings in one check."),
        "caveats": caveats,
        "whole_field": whole, "rest": rest, "regions": regions, "comparison": comparison,
        "first_line": reply[0], "lines": reply[1:],
    }


def _short_name(name: str) -> str:
    """A region's name inside the per-region list: the distance bands shortened."""
    return {"near the cell body": "near", "middle of the processes": "middle",
            "far from the cell body": "far", "outside the traced cell outline": "outside the outline",
            "rest of the field": "rest"}.get(name, name)


def _ending_rate_unit(qualifying_detections) -> str:
    from .dynamics import ending_rate_unit  # noqa: PLC0415

    return ending_rate_unit(qualifying_detections)


def _reply_lines(regions, rest, comparison, whole, *, other: str = "outside it",
                 unit: str = "per min of tracked growth",
                 source_status: Optional[str] = None) -> list[str]:
    """The reply's answer: one sentence, then the interval and status, then the per-region list.

    Sentences stay at or under 20 words; numbers carry the detail.
    A comparison between two regions rests on their own counts: a whole field
    withheld only by its own rate gate still lets a valid comparison speak.
    """
    status = _status_words(source_status or whole["status"])
    if whole["status"] == "withheld" and not any(c["ratio"] is not None for c in comparison):
        return [f"Comet disappearance rate withheld for this movie: {str(whole['reason']).rstrip('.')}."]
    listed = [*regions, *([rest] if rest.get("intervals_at_risk") else [])]

    def item(block):
        value = _fmt_rate(block["rate_per_min"]) if block["rate_per_min"] is not None else "withheld"
        return f"{_short_name(block['name'])} {value} ({block['endings']:,})"

    # The full unit once per reply; every other number says "per min".
    per_region = f"{unit[0].upper()}{unit[1:]} (endings): " + "; ".join(item(b) for b in listed) + "."
    whole_line = (f"Whole field: {_fmt_rate(whole['rate_per_min'])} per min, "
                  f"{whole['endings']:,} endings; {status}.")
    usable = [(r, c) for r, c in zip(regions, comparison) if c["ratio"] is not None]
    if not usable:
        # The side that failed the rate gate speaks: a region, or what it is compared with.
        failed = []
        for r, c in zip(regions, comparison):
            out = dict(c["outside"], name=f"outside {r['name']}" if other == "outside it" else other)
            if r.get("intervals_at_risk") and r.get("growth_time_at_risk_min") is not None:
                out["growth_time_at_risk_min"] = (r["growth_time_at_risk_min"] * out["intervals_at_risk"]
                                                  / r["intervals_at_risk"])
            failed += [b for b in (r, out) if b["status"] == "withheld"]
        few = min(failed or regions, key=lambda b: b["endings"]) if regions else None
        if few is None:
            return [whole_line]
        if few["endings"] >= MIN_ENDINGS and few["status"] == "withheld":
            # Enough endings, but in so few intervals at risk that the rate has no upper end.
            spent = few.get("growth_time_at_risk_min")
            spent = f" in {spent:.1f} min of growth" if spent is not None else ""
            return [f"No rate {_where(few['name'])}: its 95% interval has no upper end ({few['endings']:,} "
                    f"endings{spent}).", per_region, whole_line]
        bound = few.get("upper_bound_per_min")
        below = f"; below {_fmt_rate(bound)} per min" if bound is not None else ""
        return [f"Too few comet endings to compare: {few['endings']} {_where(few['name'])} "
                f"(a rate needs {MIN_ENDINGS}){below}.", per_region, whole_line]
    single = len(regions) == 1
    r, c = usable[0] if single else max(usable, key=lambda rc: rc[0]["rate_per_min"])
    # The lowest region speaks instead when it stands out below the rest and
    # the highest does not stand out as far above it.
    low_r, low_c = min(usable, key=lambda rc: rc[0]["rate_per_min"])
    least = (not single and not low_c["within_error"] and 0 < low_c["ratio"] < 1
             and (c["within_error"] or abs(math.log(low_c["ratio"])) > abs(math.log(c["ratio"]))))
    if least:
        r, c = low_r, low_c
    where = _where(r["name"])
    lo, hi = c["ratio_ci95"] if c["ratio_ci95"] else (None, None)
    ratio = c["ratio"]
    rates = f"{_fmt_rate(r['rate_per_min'])} against {_fmt_rate(c['outside']['rate_per_min'])} per min"
    other_txt = "the rest" if single else ("outside it" if other == "outside it" else other)
    if c["within_error"]:
        head = (f"Comets disappear about as often {where} as in the rest ({rates}): within the error." if single else
                f"No part stands out: comets disappear most {where}, within the error of {other_txt}.")
    elif single and ratio < 1:
        head = f"Comets disappear less often {where} than in the rest ({rates})."
    elif single:
        head = f"Comets disappear {ratio:.1f} times as often {where} as in the rest ({rates})."
    else:
        times = "the rate outside it" if other_txt == "outside it" else other_txt
        head = (f"Comets disappear least often {where}: {ratio:.2f} times {times} ({rates})." if least
                else f"Comets disappear most often {where}: {ratio:.1f} times {times} ({rates}).")
    # A head that already gives the ratio ("1.3 times") is not repeated as "Ratio 1.30".
    if not c["within_error"] and not (single and ratio < 1):
        interval = (f"95% interval {lo:.2f} to {hi:.2f}; {status}." if lo is not None
                    else f"{status[:1].upper()}{status[1:]}.")
    else:
        interval = (f"Ratio {ratio:.2f}, 95% interval {lo:.2f} to {hi:.2f}; {status}." if lo is not None
                    else f"Ratio {ratio:.2f}; {status}.")
    return [head, interval, per_region]


def _tip_region_rates(res, labels, names, ambiguous) -> dict[str, Any]:
    """Catastrophe and rescue frequencies by region for labelled tips.

    A growth (shrink) interval counts where the tip was at its start; an event
    where the tip was when the new phase began. Frequencies are events per
    minute of growth (catastrophe) or of shrinkage (rescue), as the summary
    computes them for labelled tips.
    """
    dt = float(res.calib.frame_interval_s)
    real = _real_points(res)
    labels = np.asarray(labels)
    ids = sorted(int(i) for i in names)
    events = _tip_events(res)
    ev_region = _sample(labels, events["frame"].to_numpy(), events["y_px"].to_numpy(),
                        events["x_px"].to_numpy(), ambiguous)
    time = {"growth": {}, "shrink": {}}
    seg = res.segments
    for kind in ("growth", "shrink"):
        part = seg[seg["kind"].astype(str) == kind]
        frames, ys, xs, durs = [], [], [], []
        for tid, a, b, d in zip(part["track_id"], part["start_frame"], part["end_frame"],
                                part["duration_s"]):
            a, b = int(a), int(b)
            if b <= a or int(tid) not in real:
                continue
            f, y, x = real[int(tid)]
            k = np.arange(a, b)
            i = np.clip(np.searchsorted(f, k, side="right") - 1, 0, None)
            frames.append(k); ys.append(y[i]); xs.append(x[i])
            durs.append(np.full(k.size, float(d) / (b - a)))
        if frames:
            reg = _sample(labels, np.concatenate(frames), np.concatenate(ys), np.concatenate(xs), ambiguous)
            dur = np.concatenate(durs)
            for rid in [0] + ids:
                time[kind][rid] = float(dur[reg == rid].sum()) / 60.0
    status, block, caveats = _trust(res)

    def tip_block(name, mask_ev, rid):
        n_cat = int(((events["kind"] == "catastrophe").to_numpy() & mask_ev).sum())
        n_res = int(((events["kind"] == "rescue").to_numpy() & mask_ev).sum())
        tg = sum(time["growth"].values()) if rid is None else time["growth"].get(rid, 0.0)
        ts = sum(time["shrink"].values()) if rid is None else time["shrink"].get(rid, 0.0)
        out = {"name": name, "catastrophes": n_cat, "rescues": n_res,
               "growth_time_min": round(tg, 6), "shrink_time_min": round(ts, 6),
               "catastrophe_per_min": round(n_cat / tg, 6) if tg > 0 else None,
               "rescue_per_min": round(n_res / ts, 6) if ts > 0 else None,
               "status": status, "reason": block}
        if status != "withheld" and n_cat < MIN_ENDINGS:
            out["status"] = "withheld"
            out["reason"] = (f"only {n_cat} catastrophes; a frequency needs at least {MIN_ENDINGS}")
        if out["status"] == "withheld":
            # A withheld block prints no frequency anywhere: the result, the
            # lines and the page all read these two keys.
            out["catastrophe_per_min"] = out["rescue_per_min"] = None
        return out

    whole = tip_block("whole field", np.ones(len(events), bool), None)
    regions = []
    for rid in ids:
        b = tip_block(names[rid], ev_region == rid, rid)
        b["region_id"] = rid
        regions.append(b)
    rest = tip_block("rest of the field", ev_region == 0, 0)
    listed = [*regions, *([rest] if rest["growth_time_min"] or rest["shrink_time_min"] else []), whole]

    def per(key: str, count: str) -> str:
        return "; ".join(f"{_short_name(b['name'])} "
                         f"{'withheld' if b['status'] == 'withheld' else _fmt_rate(b[key])} ({b[count]})"
                         for b in listed)

    first = (f"Labelled tips: {whole['catastrophes']} catastrophes and {whole['rescues']} rescues; "
             f"{_status_words(whole['status'])}.")
    lines = [f"Catastrophes per minute of growth (count): {per('catastrophe_per_min', 'catastrophes')}.",
             f"Rescues per minute of shrinkage (count): {per('rescue_per_min', 'rescues')}."]
    return {"marker": "labelled_tip", "frame_interval_s": dt, "min_endings": MIN_ENDINGS,
            "rule": ("Each growth or shrinkage interval counts where the tip was at its start, and "
                     "each catastrophe or rescue where the tip was when the new phase began."),
            "caveats": caveats, "whole_field": whole, "rest": rest, "regions": regions,
            "comparison": [], "first_line": first, "lines": lines}


# --------------------------------------------------------------------------- #
# The picture
# --------------------------------------------------------------------------- #

#: Okabe-Ito colours: distinct for red-green colour-blind readers.
ORANGE = "#E69F00"
SKY = "#56B4E9"
YELLOW = "#F0E442"
VERMILLION = "#D55E00"
BLUE = "#0072B2"
#: Region outlines on a dark image, in order: yellow, sky blue, pink, white,
#: vermillion, bluish green. Neighbours differ in lightness as well as hue.
REGION_COLOURS = (YELLOW, SKY, "#CC79A7", "#FFFFFF", VERMILLION, "#009E73")


def _background(result, movie_frames: Optional[np.ndarray]) -> tuple[np.ndarray, str]:
    h, w = _shape(result)
    if movie_frames is not None:
        img = np.asarray(movie_frames, dtype=np.float32).max(axis=0)
        label = "maximum projection"
    else:
        img = np.zeros((h, w), np.float32)
        det = result.detections if result.detections is not None and len(result.detections) else result.points
        if det is not None and len(det):
            yi = np.clip(np.floor(det["y_px"].to_numpy() + .5).astype(int), 0, h - 1)
            xi = np.clip(np.floor(det["x_px"].to_numpy() + .5).astype(int), 0, w - 1)
            np.add.at(img, (yi, xi), 1.0)
            from scipy.ndimage import gaussian_filter  # noqa: PLC0415
            img = gaussian_filter(img, 1.5)
        label = "comet detections (no movie given)"
    lo, hi = np.percentile(img, [1, 99.7])
    img = np.clip((img - lo) / max(hi - lo, 1e-9), 0, 1)
    return img, label


def picture(result: Any, labels: np.ndarray, names: Mapping[int, str], rates: Mapping[str, Any],
            path: Any, *, movie_frames: Optional[np.ndarray] = None, max_bytes: int = 300_000) -> Path:
    """Write the regions picture (PNG under ``max_bytes``) and return its path.

    The maximum projection, a mark at every counted event (a smoothed density
    when there are too many to see), each region outlined and labelled with its
    rate and count, and a scale bar.
    """
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415
    from matplotlib import patheffects  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    res = _as_result(result)
    h, w = _shape(res)
    img, bg_label = _background(res, movie_frames)
    table = comet_endings(res)
    comet = _comet_mode(res)
    # Caption lines under the image: the marks, one per region, the rest, the field.
    blocks = {int(r["region_id"]): r for r in rates.get("regions", [])}
    ids = sorted(int(i) for i in names)
    whole = rates.get("whole_field", {})
    rest = rates.get("rest", {})

    def describe(block: Mapping[str, Any]) -> str:
        if not comet:
            return (f"{block.get('catastrophes', 0)} catastrophes, "
                    f"{block.get('rescues', 0)} rescues")
        if block.get("rate_per_min") is None:
            return f"withheld, {block.get('endings', 0):,} endings"
        return f"{_fmt_rate(block.get('rate_per_min'))} per min, {block.get('endings', 0):,} endings"

    legend = []
    for n, rid in enumerate(ids):
        legend.append((REGION_COLOURS[n % len(REGION_COLOURS)],
                       f"{n + 1}  {names[rid]}: {describe(blocks.get(rid, {}))}"))
    rest_has = rest.get("intervals_at_risk") or rest.get("catastrophes") or rest.get("growth_time_min")
    if rest_has:
        legend.append((None, f"{rest.get('name', 'rest of the field')}: {describe(rest)}"))
    whole_text = describe(whole)
    if comet and whole.get("rate_per_min") is not None:
        # The full unit once in the legend; the other lines say "per min".
        unit = _ending_rate_unit(rates.get("qualifying_detections"))
        whole_text = whole_text.replace(" per min,", f" {unit},", 1)
    legend.append((None, f"whole field: {whole_text}"))
    line_in = 0.36
    caption_in = 0.5 + line_in * (len(legend) + 1)
    width_in = 9.0
    fig_h = width_in * (h / w) + caption_in
    fig = plt.figure(figsize=(width_in, fig_h), dpi=100)
    ax = fig.add_axes([0.0, caption_in / fig_h, 1.0, 1.0 - caption_in / fig_h])
    ax.imshow(img, cmap="gray", interpolation="nearest", vmin=0, vmax=1)
    ax.set_xlim(-0.5, w - 0.5)
    ax.set_ylim(h - 0.5, -0.5)
    ax.axis("off")
    halo = [patheffects.withStroke(linewidth=3.5, foreground="black")]
    n_marks = len(table)
    density = n_marks > 2500
    if comet:
        if density and n_marks:
            from scipy.ndimage import gaussian_filter  # noqa: PLC0415
            dens = np.zeros((h, w), np.float32)
            yi = np.clip(table["y_px"].round().astype(int), 0, h - 1)
            xi = np.clip(table["x_px"].round().astype(int), 0, w - 1)
            np.add.at(dens, (yi, xi), 1.0)
            dens = gaussian_filter(dens, 6)
            ax.imshow(np.ma.masked_less(dens, dens.max() * 0.08), cmap="magma", alpha=0.6)
        else:
            ax.scatter(table["x_px"], table["y_px"], s=9, c=ORANGE, edgecolors="black",
                       linewidths=0.4, zorder=3)
    else:
        cat = table[table["kind"] == "catastrophe"]
        resc = table[table["kind"] == "rescue"]
        ax.scatter(cat["x_px"], cat["y_px"], s=60, marker="x", c=ORANGE, linewidths=2.2, zorder=4)
        ax.scatter(resc["x_px"], resc["y_px"], s=60, marker="o", facecolors="none",
                   edgecolors=SKY, linewidths=2.2, zorder=4)
    # Regions: an outline in the region's colour and its number at its widest point.
    from scipy.ndimage import distance_transform_edt  # noqa: PLC0415
    from skimage import measure as skm  # noqa: PLC0415
    plane = labels if labels.ndim == 2 else labels[0]
    for n, rid in enumerate(ids):
        colour = REGION_COLOURS[n % len(REGION_COLOURS)]
        mask = plane == int(rid)
        # Padded so a region that reaches the image edge gets a closed outline.
        for contour in skm.find_contours(np.pad(mask, 1).astype(float), 0.5):
            contour = np.clip(contour - 1.0, -0.5, np.array([h, w]) - 0.5)
            ax.plot(contour[:, 1], contour[:, 0], color=colour, linewidth=2.2, zorder=5,
                    path_effects=[patheffects.withStroke(linewidth=4, foreground="black")])
        if not mask.any():
            continue
        depth = distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
        cy, cx = np.unravel_index(int(np.argmax(depth)), depth.shape)
        ax.text(cx, cy, str(n + 1), color=colour, fontsize=22, ha="center", va="center",
                zorder=6, fontweight="bold", path_effects=halo)
    # Scale bar: 10 µm, or 5 µm on a small field.
    px_um = float(res.calib.pixel_size_um or 0)
    if px_um > 0:
        bar_um = 10.0 if w * px_um >= 40 else 5.0
        bar_px = bar_um / px_um
        x0, y0 = w - 0.04 * w - bar_px, h - 0.05 * h
        ax.plot([x0, x0 + bar_px], [y0, y0], color="white", linewidth=6, solid_capstyle="butt",
                zorder=7, path_effects=[patheffects.withStroke(linewidth=9, foreground="black")])
        ax.text(x0 + bar_px / 2, y0 - 0.025 * h, f"{bar_um:g} µm", color="white", fontsize=15,
                ha="center", va="bottom", zorder=7, fontweight="bold", path_effects=halo)
    # Caption under the image: what the marks are, then one line per region.
    if comet:
        head = ("shaded: density of comet endings" if density else
                "orange dot: a comet ending")
    else:
        head = "orange x: catastrophe     blue circle: rescue"
    y = caption_in - 0.45
    fig.text(0.02, y / fig_h, head, fontsize=15, ha="left", va="center", color="black")
    for colour, text in legend:
        y -= line_in
        if colour is not None:
            fig.patches.append(plt.Rectangle((0.02, (y - 0.12) / fig_h), 0.022, 0.24 / fig_h,
                                             transform=fig.transFigure, facecolor=colour,
                                             edgecolor="black", linewidth=1.2))
        fig.text(0.055, y / fig_h, text, fontsize=15, ha="left", va="center", color="black")
    out = Path(path)
    import io  # noqa: PLC0415
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor="white")
    plt.close(fig)
    buf.seek(0)
    image = Image.open(buf).convert("RGB")
    colours = 128
    while True:
        quant = image.quantize(colors=colours, method=Image.Quantize.MEDIANCUT)
        tmp = io.BytesIO()
        quant.save(tmp, format="PNG", optimize=True)
        if tmp.tell() <= max_bytes or colours <= 16:
            break
        colours //= 2
    if tmp.tell() > max_bytes:
        image = image.resize((image.width * 3 // 4, image.height * 3 // 4))
        tmp = io.BytesIO()
        image.quantize(colors=32).save(tmp, format="PNG", optimize=True)
    from .io import _atomic_write_bytes  # noqa: PLC0415
    _atomic_write_bytes(out, tmp.getvalue())
    del bg_label
    return out

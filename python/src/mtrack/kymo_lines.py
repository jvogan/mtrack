"""Where kymograph lines run, and lines that follow the comets.

A biologist draws a kymograph line along one process, from the cell body
outward, where the comets travel. This module does that from a tracking
result, says where every line runs in words a person can check against the
picture, picks a track worth a kymograph, and draws the overview picture.

* :func:`cell_body` finds the cell body: the one ``mt_track`` stored beside the
  result (``biology.json``), else the thickest part of the cell outline.
* :func:`traffic_lines` builds lines from the tracks: a map of how many
  tracked comets crossed each pixel, its centre lines outside the cell body,
  and from each the path from the cell-body end out to a tip. Lines are
  ranked by the number of tracked comets that run along them, whatever
  their speed.
* :func:`split_at_body` cuts a line that crosses the cell body into pieces
  that each start at the body and run outward (for lines found in the
  picture when there is no tracking result).
* :func:`placements` describes every line: letter, ends, length, comets along
  it and which way they go, and one sentence of where it lies.
* :func:`choose_track` picks a long, straight, moving track.
* :func:`write_overview` draws the projection with every line (two rails along
  its sampled strip, so the process shows between them; a dashed centre in its
  own colour where strips overlap), its letter, an arrow
  for the kymograph's left-to-right direction, and the cell body.
"""

from __future__ import annotations

import base64
import io
import json
import math
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np

LETTERS = "ABCDEFGH"

#: Traffic map: Gaussian blur of the per-pixel track count, in pixels.
TRAFFIC_SIGMA_PX = 1.5
#: A pixel is on a comet route when its blurred count reaches this value,
#: about two tracks running side by side.
TRAFFIC_THRESHOLD = 0.5
#: A track enters the traffic map when it moves this far (net, pixels),
#: whatever its speed: further than a still spot jitters. Every such track
#: counts once, so 30 slow comets outweigh 5 fast ones.
MIN_NET_PX = 2.0
#: A track runs along a line when this share of its points lie within
#: ALONG_DISTANCE_PX of the line and it moves along it at least ALONG_MIN_PX.
ALONG_SHARE = 0.6
ALONG_DISTANCE_PX = 3.0
ALONG_MIN_PX = 2.0
#: The cell body disc the lines stay out of, in body radii plus a margin.
BODY_CLEAR_RADII = 1.15
BODY_CLEAR_PX = 2.0
#: A line that starts within this distance of the body edge starts "at" it.
AT_BODY_UM = 3.0
#: A far end this close to the picture's edge (or this many pixels without a
#: pixel size) ends "at" it: the process may run on past the picture. The
#: connector's reply uses the same distances.
AT_PICTURE_EDGE_UM = 3.0
AT_PICTURE_EDGE_PX = 20.0
#: Shortest line worth a kymograph.
MIN_LINE_PX = 25.0
#: A further line must have at least this share of its length away from the
#: lines already chosen, so two proposals are two routes, not one twice.
NEW_SHARE = 0.5
NEW_DISTANCE_PX = 5.0
#: Skeleton points this far beyond the cleared disc count as a route's body end.
BAND_PX = 6.0
#: A line found in the picture that comes this much closer to the body in its
#: middle than at both ends turns at the body and is cut there.
U_TURN_PX = 10.0
#: How far a line's start may be carried straight back to the body edge.
REACH_PX = 15.0

#: Track choice: moving, straight and long.
PICK_MIN_POINTS = 10
PICK_MIN_NET_UM = 3.0
PICK_MIN_NET_PX = 20.0
PICK_MIN_STRAIGHTNESS = 0.7
PICK_RULE = (
    f"at least {PICK_MIN_POINTS} points, a net move of {PICK_MIN_NET_UM:g} µm or "
    f"more, and a path under {1 / PICK_MIN_STRAIGHTNESS:.2f} times its straight length"
)


# ----------------------------------------------------------------- cell body


def _body_record(centre: Sequence[float], radius_px: float, px_um: Optional[float],
                 source: str) -> dict[str, Any]:
    return {
        "centre_yx": [round(float(centre[0]), 2), round(float(centre[1]), 2)],
        "radius_px": round(float(radius_px), 2),
        "radius_um": None if not px_um else round(float(radius_px) * float(px_um), 3),
        "source": source,
    }


def body_from_result(result_path: Any, px_um: Optional[float]) -> Optional[dict[str, Any]]:
    """The cell body ``mt_track`` stored in ``biology.json`` beside the result."""
    if result_path is None or not px_um:
        return None
    path = Path(result_path).with_name("biology.json")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    body = doc.get("cell_body") if isinstance(doc, Mapping) else None
    if not isinstance(body, Mapping) or body.get("found") is not True:
        return None
    centre = body.get("centre_yx")
    radius_um = body.get("radius_um")
    if not (isinstance(centre, (list, tuple)) and len(centre) == 2 and radius_um):
        return None
    return _body_record(centre, float(radius_um) / float(px_um), px_um,
                        "found by mt_track (thickest part of the cell outline)")


def body_from_movie(frames: np.ndarray, px_um: Optional[float]) -> Optional[dict[str, Any]]:
    """The thickest part of the cell outline drawn from the movie's average."""
    try:
        from .biology import cell_mask_from_movie, find_cell_body

        scale = float(px_um) if px_um else 0.1
        mask, _info = cell_mask_from_movie(np.asarray(frames), scale)
        body = find_cell_body(mask, scale)
    except Exception:  # noqa: BLE001 - a cell body is a convenience, never required
        return None
    if body.get("found") is not True or not body.get("centre_yx"):
        return None
    return _body_record(body["centre_yx"], float(body["radius_um"]) / scale, px_um,
                        "thickest part of the cell outline")


def cell_body(frames: np.ndarray, px_um: Optional[float],
              result_path: Any = None) -> Optional[dict[str, Any]]:
    """The cell body from the tracking result if it has one, else the movie."""
    return body_from_result(result_path, px_um) or body_from_movie(frames, px_um)


def _clear_radius(body: Mapping[str, Any]) -> float:
    return float(body["radius_px"]) * BODY_CLEAR_RADII + BODY_CLEAR_PX


# -------------------------------------------------------------------- tracks


def track_table(points: Any) -> list[dict[str, Any]]:
    """One row per track: points (y, x), frames, net and path length in px."""
    if points is None or len(points) == 0:
        return []
    table = points
    if "gap" in table:
        table = table[~table["gap"].astype(bool)]
    rows: list[dict[str, Any]] = []
    for track_id, group in table.sort_values(["track_id", "frame"]).groupby("track_id"):
        yx = group[["y_px", "x_px"]].to_numpy(dtype=float)
        frames = group["frame"].to_numpy(dtype=float)
        if len(yx) < 2:
            continue
        steps = np.hypot(*np.diff(yx, axis=0).T)
        path = float(steps.sum())
        net = float(np.hypot(*(yx[-1] - yx[0])))
        rows.append({
            "track_id": int(track_id), "yx": yx, "frames": frames,
            "n_points": int(len(yx)), "net_px": net, "path_px": path,
            "straightness": net / path if path > 0 else 0.0,
        })
    return rows


def traffic_map(tracks: Sequence[Mapping[str, Any]], shape: tuple[int, int]) -> np.ndarray:
    """How many moving tracks crossed each pixel (each track counts once)."""
    h, w = shape
    count = np.zeros(h * w, dtype=np.float32)
    for track in tracks:
        if track["n_points"] < 4 or track["net_px"] < MIN_NET_PX:
            continue
        yx = track["yx"]
        pieces = []
        for a, b in zip(yx[:-1], yx[1:]):
            n = int(math.ceil(float(np.hypot(*(b - a))) / 0.5)) + 1
            pieces.append(np.linspace(a, b, n))
        pts = np.rint(np.vstack(pieces)).astype(int)
        pts[:, 0] = np.clip(pts[:, 0], 0, h - 1)
        pts[:, 1] = np.clip(pts[:, 1], 0, w - 1)
        count[np.unique(pts[:, 0] * w + pts[:, 1])] += 1.0
    return count.reshape(h, w)


def _dense(vertices: np.ndarray, step: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Points every ``step`` px along a polyline, and their arc length."""
    v = np.asarray(vertices, dtype=float)
    seg = np.hypot(*np.diff(v, axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(s[-1])
    if total <= 0:
        return v[:1], np.zeros(1)
    t = np.linspace(0.0, total, max(2, int(math.ceil(total / step)) + 1))
    return np.column_stack([np.interp(t, s, v[:, 0]), np.interp(t, s, v[:, 1])]), t


def along_counts(vertices: np.ndarray, tracks: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Tracked comets that run along a line, and which way they go."""
    from scipy.spatial import cKDTree

    coords, arc = _dense(vertices)
    tree = cKDTree(coords)
    n_fwd = n_back = 0
    for track in tracks:
        if track["n_points"] < 3 or track["net_px"] < ALONG_MIN_PX:
            continue
        dist, idx = tree.query(track["yx"])
        near = dist <= ALONG_DISTANCE_PX
        if near.mean() < ALONG_SHARE:
            continue
        s = arc[idx[near]]
        moved = float(s[-1] - s[0])
        if abs(moved) < ALONG_MIN_PX:
            continue
        if moved > 0:
            n_fwd += 1
        else:
            n_back += 1
    return {"along": n_fwd + n_back, "start_to_end": n_fwd, "end_to_start": n_back}


# ------------------------------------------------------------- traffic lines


def _simplify(path: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    from scipy.ndimage import gaussian_filter1d

    from .filaments import _rdp

    smooth = path.astype(float)
    if len(smooth) >= 5:
        smooth = np.column_stack([
            gaussian_filter1d(smooth[:, 0], 2.0, mode="nearest"),
            gaussian_filter1d(smooth[:, 1], 2.0, mode="nearest"),
        ])
    out = _rdp(smooth, 0.75)
    out[:, 0] = np.clip(out[:, 0], 0, shape[0] - 1)
    out[:, 1] = np.clip(out[:, 1], 0, shape[1] - 1)
    return out


def _trim_start(path: np.ndarray, body: Optional[Mapping[str, Any]]) -> np.ndarray:
    """Drop a start that runs around the body edge instead of away from it."""
    if body is None or len(path) < 4:
        return path
    cy, cx = body["centre_yx"]
    d = np.hypot(path[:, 0] - cy, path[:, 1] - cx)
    limit = max(2, int(0.4 * len(path)))
    close = np.nonzero(d[:limit] <= d[0] + 2.0)[0]
    return path[int(close[-1]):] if close.size else path


def _reach_body(path: np.ndarray, body: Optional[Mapping[str, Any]],
                shape: tuple[int, int]) -> np.ndarray:
    """Carry a line's start straight back to the body edge, up to REACH_PX.

    A skeleton stops short of the end of a route, so a line found from the
    tracks can begin a few pixels out on the process; a biologist starts it
    at the cell body.
    """
    if body is None or len(path) < 3:
        return path
    cy, cx = body["centre_yx"]
    clear = _clear_radius(body)
    head = path[min(5, len(path) - 1)]
    direction = path[0] - head
    norm = float(np.hypot(*direction))
    if norm <= 0:
        return path
    direction = direction / norm
    best = None
    for step in np.arange(1.0, REACH_PX + 0.5, 1.0):
        point = path[0] + direction * step
        if not (0 <= point[0] <= shape[0] - 1 and 0 <= point[1] <= shape[1] - 1):
            break
        d = float(np.hypot(point[0] - cy, point[1] - cx))
        if d < clear:
            break
        best = point
    if best is None:
        return path
    return np.vstack([best, path])


def _skeleton_candidates(route: np.ndarray, weight: np.ndarray,
                         body: Optional[Mapping[str, Any]]) -> list[np.ndarray]:
    """From each route's skeleton, the path from its body end to every tip."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components, dijkstra
    from skimage.morphology import skeletonize

    skel = skeletonize(route)
    ys, xs = np.nonzero(skel)
    n = len(ys)
    if n < 2:
        return []
    index = -np.ones(skel.shape, dtype=int)
    index[ys, xs] = np.arange(n)
    rows, cols, vals = [], [], []
    h, w = skel.shape
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        y2, x2 = ys + dy, xs + dx
        ok = (y2 >= 0) & (y2 < h) & (x2 >= 0) & (x2 < w)
        j = np.full(n, -1)
        j[ok] = index[y2[ok], x2[ok]]
        has = j >= 0
        rows += list(np.nonzero(has)[0])
        cols += list(j[has])
        vals += [math.hypot(dy, dx)] * int(has.sum())
    graph = coo_matrix((vals + vals, (rows + cols, cols + rows)), shape=(n, n)).tocsr()
    degree = np.diff(graph.indptr)
    n_comp, labels = connected_components(graph, directed=False)
    # The body end of every route: skeleton points just outside the cleared
    # disc. Each tip's line runs from the nearest of them along the skeleton,
    # so two processes that meet near the body get two body ends.
    band = np.zeros(n, dtype=bool)
    if body is not None:
        cy, cx = body["centre_yx"]
        band = np.hypot(ys - cy, xs - cx) <= _clear_radius(body) + BAND_PX
    sources: list[int] = []
    for comp in range(n_comp):
        nodes = np.nonzero(labels == comp)[0]
        if len(nodes) < MIN_LINE_PX * 0.6:
            continue
        mine = nodes[band[nodes]]
        if mine.size:
            sources += [int(v) for v in mine]
        elif body is not None:
            cy, cx = body["centre_yx"]
            sources.append(int(nodes[np.argmin(np.hypot(ys[nodes] - cy, xs[nodes] - cx))]))
        else:
            ends = nodes[degree[nodes] <= 1]
            first = int(ends[0] if ends.size else nodes[0])
            dist0 = dijkstra(graph, indices=first)
            sources.append(int(nodes[np.argmax(np.where(np.isfinite(dist0[nodes]), dist0[nodes], -1))]))
    if not sources:
        return []
    dist, pred, _src = dijkstra(graph, indices=sources, min_only=True,
                                return_predecessors=True)
    source_set = set(sources)
    out: list[np.ndarray] = []
    for tip in np.nonzero((degree <= 1) & np.isfinite(dist))[0]:
        tip = int(tip)
        if tip in source_set or dist[tip] < MIN_LINE_PX:
            continue
        chain = [tip]
        while chain[-1] not in source_set and pred[chain[-1]] >= 0:
            chain.append(int(pred[chain[-1]]))
        chain.reverse()
        out.append(np.column_stack([ys[chain], xs[chain]]).astype(float))
    return out


def traffic_lines(tracks: Sequence[Mapping[str, Any]], shape: tuple[int, int],
                  body: Optional[Mapping[str, Any]], n_lines: int) -> list[dict[str, Any]]:
    """Lines along the routes most tracked comets take, best first.

    Each line follows one route from its cell-body end outward and never
    enters the cell body. Ranked by the tracked comets that run along it.
    """
    from scipy import ndimage as ndi
    from scipy.spatial import cKDTree

    count = traffic_map(tracks, shape)
    smooth = ndi.gaussian_filter(count, TRAFFIC_SIGMA_PX)
    route = smooth >= TRAFFIC_THRESHOLD
    if body is not None:
        yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
        cy, cx = body["centre_yx"]
        route &= np.hypot(yy - cy, xx - cx) > _clear_radius(body)
    labels, n = ndi.label(route, structure=np.ones((3, 3)))
    if n:
        sizes = ndi.sum(route, labels, index=np.arange(1, n + 1))
        route = np.isin(labels, 1 + np.nonzero(sizes >= 30)[0])
    candidates = []
    for path in _skeleton_candidates(route, smooth, body):
        path = _trim_start(path, body)
        if len(path) < 2:
            continue
        path = _reach_body(path, body, shape)
        verts = _simplify(path, shape)
        coords, arc = _dense(verts)
        if arc[-1] < MIN_LINE_PX:
            continue
        counts = along_counts(verts, tracks)
        candidates.append({"vertices_yx": verts, "coords": coords, "counts": counts})
    candidates.sort(key=lambda c: (-c["counts"]["along"], -len(c["coords"])))
    chosen: list[dict[str, Any]] = []
    for cand in candidates:
        if cand["counts"]["along"] == 0:
            continue
        if chosen:
            tree = cKDTree(np.vstack([c["coords"] for c in chosen]))
            dist, _ = tree.query(cand["coords"])
            if (dist > NEW_DISTANCE_PX).mean() < NEW_SHARE:
                continue
        if body is None and cand["counts"]["end_to_start"] > cand["counts"]["start_to_end"]:
            # No cell body: start where most comets start, so they run left to right.
            cand["vertices_yx"] = cand["vertices_yx"][::-1].copy()
            cand["coords"] = cand["coords"][::-1].copy()
            c = cand["counts"]
            cand["counts"] = {"along": c["along"], "start_to_end": c["end_to_start"],
                              "end_to_start": c["start_to_end"]}
        chosen.append(cand)
        if len(chosen) >= n_lines:
            break
    return chosen


def split_at_body(vertices: np.ndarray, body: Optional[Mapping[str, Any]],
                  shape: tuple[int, int]) -> list[np.ndarray]:
    """Cut a line where it crosses the cell body; each piece runs outward."""
    v = np.asarray(vertices, dtype=float)
    if body is None:
        return [v]
    coords, _arc = _dense(v)
    cy, cx = body["centre_yx"]
    d = np.hypot(coords[:, 0] - cy, coords[:, 1] - cx)
    outside = d > _clear_radius(body)
    pieces: list[np.ndarray] = []
    start = None
    for i, ok in enumerate(list(outside) + [False]):
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            run, rd = coords[start:i], d[start:i]
            # A ridge that comes in to the body and goes out again joins two
            # processes beside the body: cut it where it comes closest.
            k = int(np.argmin(rd))
            parts = [(run, rd)]
            if 0 < k < len(rd) - 1 and min(rd[0], rd[-1]) - rd[k] >= U_TURN_PX:
                parts = [(run[: k + 1], rd[: k + 1]), (run[k:], rd[k:])]
            for part, pd in parts:
                if len(part) >= MIN_LINE_PX:
                    if pd[-1] < pd[0]:
                        part = part[::-1]
                    pieces.append(_simplify(part, shape))
            start = None
    return pieces


def follow_route(points_yx: Sequence[Sequence[float]], shape: tuple[int, int], *,
                 tracks: Optional[Sequence[Mapping[str, Any]]] = None,
                 projection: Optional[np.ndarray] = None) -> np.ndarray:
    """Bend a line through its given points along the process between them.

    Between each pair of points the line takes the cheapest path through a
    cost that is low where many tracked comets ran (with tracks) or where
    the projection is bright (without). A start and an end are enough.
    """
    from scipy import ndimage as ndi
    from skimage.graph import route_through_array

    if tracks:
        weight = ndi.gaussian_filter(traffic_map(tracks, shape), TRAFFIC_SIGMA_PX)
        weight = weight / max(float(weight.max()), 1e-9)
    else:
        image = ndi.gaussian_filter(np.asarray(projection, dtype=float), 1.5)
        lo, hi = np.percentile(image, [5.0, 99.5])
        weight = np.clip((image - lo) / max(hi - lo, 1e-9), 0.0, 1.0)
    cost = 1.0 / (weight + 0.02)
    h, w = shape
    pts = [(int(round(min(max(p[0], 0), h - 1))), int(round(min(max(p[1], 0), w - 1))))
           for p in points_yx]
    path: list[tuple[int, int]] = []
    for a, b in zip(pts[:-1], pts[1:]):
        piece, _total = route_through_array(cost, a, b, fully_connected=True, geometric=True)
        path.extend(piece if not path else piece[1:])
    route = np.asarray(path, dtype=float)
    if len(route) < 2:
        return np.asarray(points_yx, dtype=float)
    out = _simplify(route, shape)
    # Keep the given ends exactly where the caller put them.
    out[0] = np.asarray(points_yx[0], dtype=float)
    out[-1] = np.asarray(points_yx[-1], dtype=float)
    return out


# ------------------------------------------------------------------- choice


def choose_track(tracks: Sequence[Mapping[str, Any]], px_um: Optional[float],
                 dt_s: Optional[float]) -> list[dict[str, Any]]:
    """Tracks worth a kymograph, best first (see :data:`PICK_RULE`)."""
    rows = []
    for t in tracks:
        net_um = t["net_px"] * px_um if px_um else None
        moving = (net_um >= PICK_MIN_NET_UM) if net_um is not None else t["net_px"] >= PICK_MIN_NET_PX
        if t["n_points"] < PICK_MIN_POINTS or not moving or t["straightness"] < PICK_MIN_STRAIGHTNESS:
            continue
        span = float(t["frames"][-1] - t["frames"][0])
        rows.append({
            "track_id": t["track_id"],
            "length_um": None if net_um is None else round(net_um, 1),
            "length_px": round(t["net_px"], 1),
            "duration_s": None if not dt_s else round(span * float(dt_s), 1),
            "n_points": t["n_points"],
            "straightness": round(t["straightness"], 2),
            "_score": t["net_px"] * t["straightness"],
        })
    rows.sort(key=lambda r: -r["_score"])
    for r in rows:
        r.pop("_score")
    return rows


# --------------------------------------------------------------- placements

_COMPASS = ("to the right", "to the lower right", "down", "to the lower left",
            "to the left", "to the upper left", "up", "to the upper right")


def heading_words(start: Sequence[float], end: Sequence[float]) -> str:
    """'to the upper right' etc. for the direction from start to end (y down)."""
    dy, dx = float(end[0]) - float(start[0]), float(end[1]) - float(start[1])
    angle = math.degrees(math.atan2(dy, dx)) % 360.0
    return _COMPASS[int(((angle + 22.5) % 360.0) // 45.0)]


def area_words(point: Sequence[float], shape: tuple[int, int]) -> str:
    """Where a point lies in the picture, in thirds ('upper left', 'centre')."""
    h, w = shape
    row = ("upper", "middle", "lower")[min(2, int(3 * float(point[0]) / max(h, 1)))]
    col = ("left", "centre", "right")[min(2, int(3 * float(point[1]) / max(w, 1)))]
    if row == "middle" and col == "centre":
        return "the centre of the picture"
    if row == "middle":
        return f"the {col} edge of the picture" if col != "centre" else "the centre"
    if col == "centre":
        return f"the {'top' if row == 'upper' else 'bottom'} middle of the picture"
    return f"the {row} {col} of the picture"


def picture_edge_words(point: Sequence[float], shape: tuple[int, int],
                       px_um: Optional[float]) -> Optional[str]:
    """'the picture's bottom edge' when a point lies at an edge, else None."""
    h, w = shape
    y, x = float(point[0]), float(point[1])
    gaps = {"top": y, "bottom": h - 1 - y, "left": x, "right": w - 1 - x}
    side = min(gaps, key=gaps.get)
    limit = AT_PICTURE_EDGE_UM / float(px_um) if px_um else AT_PICTURE_EDGE_PX
    return f"the picture's {side} edge" if gaps[side] <= limit else None


def _um(px: float, px_um: Optional[float]) -> str:
    return f"{px * px_um:.0f} µm" if px_um else f"{px:.0f} px"


#: A line runs away from the body when its distance from the body rises over
#: this share of the distance it changes; below 1 - share it runs toward it.
COURSE_SHARE = 0.8
#: An end aims at the cell body when its last stretch (AIM_PX long) points
#: within AIM_DEG of the body centre.
AIM_PX = 6.0
AIM_DEG = 30.0


def _aims_at_body(coords: np.ndarray, arc: np.ndarray, centre: np.ndarray, end: int) -> bool:
    """Whether the line's start (end=0) or end (end=-1) points at the body."""
    if end == 0:
        tip, inner = coords[0], coords[int(np.searchsorted(arc, min(AIM_PX, arc[-1])))]
    else:
        tip = coords[-1]
        inner = coords[int(np.searchsorted(arc, max(arc[-1] - AIM_PX, 0.0)))]
    ray, to_body = tip - inner, centre - tip
    norms = float(np.hypot(*ray)) * float(np.hypot(*to_body))
    if norms <= 0:
        return False
    return float(np.dot(ray, to_body)) / norms >= math.cos(math.radians(AIM_DEG))


def runs_outward(vertices: np.ndarray, body: Mapping[str, Any],
                 px_um: Optional[float] = None) -> bool:
    """Whether a line runs away from the cell body, judged along the line.

    A line with one end at the body's edge (within AIM_PX, or AT_BODY_UM
    when that is fewer pixels) runs away from that end, however it bends. Else
    the straight distance from the body is followed along the line: a line
    whose distance mostly rises runs outward, mostly falls runs inward. A
    line that bends back has its body end where the process meets the body:
    the end that points at it. Only when neither or both ends point at the
    body does the nearer end decide.
    """
    coords, arc = _dense(vertices)
    centre = np.asarray(body["centre_yx"], dtype=float)
    d = np.hypot(coords[:, 0] - centre[0], coords[:, 1] - centre[1])
    reach = min(AIM_PX, AT_BODY_UM / float(px_um)) if px_um else AIM_PX
    edge = float(body.get("radius_px") or 0.0)
    start_at, end_at = d[0] - edge <= reach, d[-1] - edge <= reach
    if start_at != end_at:
        return bool(start_at)
    step = np.diff(d)
    rise, fall = float(step[step > 0].sum()), float(-step[step < 0].sum())
    if rise + fall > 0 and rise >= COURSE_SHARE * (rise + fall):
        return True
    if rise + fall > 0 and fall >= COURSE_SHARE * (rise + fall):
        return False
    start_aims = _aims_at_body(coords, arc, centre, 0)
    end_aims = _aims_at_body(coords, arc, centre, -1)
    if start_aims != end_aims:
        return start_aims
    return bool(d[0] < d[-1])


def placements(rois: Sequence[Mapping[str, Any]], *, method: str, shape: tuple[int, int],
               px_um: Optional[float], body: Optional[Mapping[str, Any]],
               tracks: Optional[Sequence[Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """One description per ROI: the record's ``auto_measurements.lines``."""
    out = []
    for index, roi in enumerate(rois):
        verts = np.asarray(roi["vertices_yx"], dtype=float)
        start, end = verts[0], verts[-1]
        length_px = float(roi.get("length_px") or np.hypot(*np.diff(verts, axis=0).T).sum())
        start_edge = end_edge = None
        outward = at_body = False
        if body is not None:
            cy, cx = body["centre_yx"]
            r = float(body["radius_px"])
            start_edge = max(0.0, float(np.hypot(start[0] - cy, start[1] - cx)) - r)
            end_edge = max(0.0, float(np.hypot(end[0] - cy, end[1] - cx)) - r)
            outward = runs_outward(verts, body, px_um)
            at_body = bool(px_um) and start_edge * float(px_um) <= AT_BODY_UM
        counts = along_counts(verts, tracks) if tracks else None
        heading = heading_words(start, end)
        length_text = _um(length_px, px_um)
        if body is not None and at_body:
            where = f"starts at the cell-body edge and runs {length_text} {heading}"
        elif body is not None:
            where = (f"starts {_um(start_edge, px_um)} from the cell-body edge and runs "
                     f"{length_text} {heading}")
        else:
            where = f"starts near {area_words(start, shape)} and runs {length_text} {heading}"
        where += f", ending near {area_words(end, shape)}"
        edge = picture_edge_words(end, shape, px_um)
        if edge is not None:
            where += f"; it ends at {edge}, and the process may go on past it"
        if body is not None and not outward:
            where += "; it runs toward the cell body"
        out.append({
            "roi_id": int(roi["id"]),
            "letter": roi.get("mark_name") or (LETTERS[index] if index < len(LETTERS) else str(index + 1)),
            "method": method,
            "start_yx": [round(float(start[0]), 1), round(float(start[1]), 1)],
            "end_yx": [round(float(end[0]), 1), round(float(end[1]), 1)],
            "length_px": round(length_px, 1),
            "length_um": None if not px_um else round(length_px * float(px_um), 2),
            "heading": heading,
            "start_at_cell_body": bool(at_body),
            "outward": bool(outward),
            "start_from_cell_body_um": (None if start_edge is None or not px_um
                                        else round(start_edge * float(px_um), 1)),
            "end_from_cell_body_um": (None if end_edge is None or not px_um
                                      else round(end_edge * float(px_um), 1)),
            "tracks_along": None if counts is None else counts["along"],
            "tracks_start_to_end": None if counts is None else counts["start_to_end"],
            "tracks_end_to_start": None if counts is None else counts["end_to_start"],
            "where": where,
        })
    return out


# ------------------------------------------------------------------ picture

_COLOURS = ((255, 214, 0), (0, 229, 255), (255, 79, 216), (125, 255, 79),
            (255, 140, 0), (160, 120, 255), (255, 255, 255), (255, 90, 90))
_MARK_INK = (255, 255, 255)


def _font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


#: The rails sit this many image pixels outside the sampled strip's edges:
#: at 1 px they covered most of a 2 px process at 800 px wide.
RAIL_GAP_PX = 2.0
#: A strip at least this wide (image pixels) also gets a thin centre line:
#: its rails sit too far apart to show where the line runs.
CENTRE_LINE_MIN_WIDTH_PX = 12.0
#: How the overview shows its background, one rule for the whole picture and
#: for display only: values at or below the black percentile show black, the
#: white percentile and above white, and a gamma below 1 lifts a dim, thin
#: process (a tip far from the bright cell body) out of the dark.
OVERVIEW_BLACK_PERCENTILE = 25.0
OVERVIEW_WHITE_PERCENTILE = 99.9
OVERVIEW_GAMMA = 0.6


def _display_levels(grey: Any) -> list[int]:
    """The overview's display table for an 8-bit picture (see OVERVIEW_GAMMA)."""
    values = np.asarray(grey, dtype=float)
    lo = float(np.percentile(values, OVERVIEW_BLACK_PERCENTILE))
    hi = max(float(np.percentile(values, OVERVIEW_WHITE_PERCENTILE)), lo + 1.0)
    return [round(255 * min(max((v - lo) / (hi - lo), 0.0), 1.0) ** OVERVIEW_GAMMA) for v in range(256)]


def _rails(vertices: np.ndarray, xy: Any, half: float) -> list[list[tuple[float, float]]]:
    """The two edges of a line's strip, ``half`` picture pixels either side."""
    coords, _arc = _dense(vertices, 1.0)
    pts = np.asarray([xy(p) for p in coords], dtype=float)
    if len(pts) < 2:
        return []
    tangent = np.gradient(pts, axis=0)
    norm = np.hypot(tangent[:, 0], tangent[:, 1])
    norm[norm == 0] = 1.0
    normal = np.column_stack([-tangent[:, 1], tangent[:, 0]]) / norm[:, None]
    return [[tuple(p) for p in pts + side * half * normal] for side in (-1.0, 1.0)]


#: Dashes of a centre line inside another line's strip: image pixels on, then off.
DASH_ON_PX, DASH_OFF_PX = 3, 2


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Index pairs (first, last) of the runs of two or more True points."""
    runs, k = [], 0
    while k < len(mask) - 1:
        if mask[k] and mask[k + 1]:
            start = k
            while k < len(mask) - 1 and mask[k + 1]:
                k += 1
            runs.append((start, k))
        k += 1
    return runs


def _overlap_dashes(rois: Sequence[Mapping[str, Any]]) -> list[tuple[int, np.ndarray, list[tuple[int, int]], list[tuple[int, int]]]]:
    """For each line whose centre runs inside another line's strip: its centre
    points (1 px apart), the overlap and the dashes along it, as index pairs."""
    centres = [_dense(np.asarray(roi["vertices_yx"], dtype=float), 1.0)[0] for roi in rois]
    halves = [float(roi.get("width_px") or 3.0) / 2.0 + RAIL_GAP_PX for roi in rois]
    out = []
    for i, centre in enumerate(centres):
        if len(centre) < 2:
            continue
        inside = np.zeros(len(centre), dtype=bool)
        for j, other in enumerate(centres):
            if j == i or len(other) == 0:
                continue
            gap = np.hypot(centre[:, None, 0] - other[None, :, 0], centre[:, None, 1] - other[None, :, 1]).min(axis=1)
            inside |= gap <= halves[j] + 1.0
        on = inside & (np.arange(len(centre)) % (DASH_ON_PX + DASH_OFF_PX) < DASH_ON_PX)
        dashes = _runs(on)
        if dashes:
            out.append((i, centre, _runs(inside), dashes))
    return out


def _label_box(x: float, y: float, width: float, height: float,
               bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    left, top, right, bottom = bounds
    x = max(left, min(x - width / 2, right - width))
    y = max(top, min(y - height / 2, bottom - height))
    return x, y, x + width, y + height


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def write_overview(document: Mapping[str, Any], path: Any, *, long_side: int = 1000,
                   max_bytes: int = 300_000) -> dict[str, Any]:
    """Draw the projection with every line, its letter and direction, and the cell body.

    The arrow points the way the kymograph's distance axis runs (left to
    right); the letter sits at the line's start. Returns the file's path,
    size and pixel dimensions.
    """
    from PIL import Image, ImageDraw, ImageFilter

    data_url = document["projection"]["data_url"]
    raw = base64.b64decode(data_url.split(",", 1)[1])
    # A 3x3 median takes the pixel noise out of the background, which would
    # otherwise cost most of the file; the cell's shape is unchanged.
    base = Image.open(io.BytesIO(raw)).convert("L").filter(ImageFilter.MedianFilter(3))
    base = base.point(_display_levels(base))
    w0, h0 = base.size
    scale = long_side / float(max(w0, h0))
    size = (max(1, round(w0 * scale)), max(1, round(h0 * scale)))
    img = base.resize(size, Image.Resampling.BILINEAR).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    auto = document.get("auto_measurements") or {}
    lines = {int(line["roi_id"]): line for line in auto.get("lines") or []}
    body = auto.get("cell_body")
    big = _font(max(18, round(long_side * 0.036)))
    small = _font(max(14, round(long_side * 0.022)))
    line_width = max(2, math.ceil(3 * long_side / 1000))

    def xy(p: Sequence[float]) -> tuple[float, float]:
        return (float(p[1]) + 0.5) * scale, (float(p[0]) + 0.5) * scale

    if body:
        cx, cy = xy(body["centre_yx"])
        r = float(body["radius_px"]) * scale
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 255, 255), width=3)
        label = "cell body"
        tw = draw.textlength(label, font=small)
        # Inside the circle: lines start at its edge, so the middle is free.
        top = cy - (small.size + 8) / 2
        draw.rectangle((cx - tw / 2 - 4, top, cx + tw / 2 + 4, top + small.size + 8),
                       fill=(0, 0, 0))
        draw.text((cx - tw / 2, top + 2), label, fill=(255, 255, 255), font=small)
    rois = list(document["rois"])
    for index, roi in enumerate(rois):
        if roi.get("mark_name"):
            centre = [xy(p) for p in roi["vertices_yx"]]
            draw.line(centre, fill=(0, 0, 0), width=line_width + 2, joint="curve")
            draw.line(centre, fill=_MARK_INK, width=line_width, joint="curve")
            continue
        colour = _COLOURS[index % len(_COLOURS)]
        # Two rails along the sampled strip, not one thick stroke: a stroke
        # wider than a thin process hid it, so the line looked as if it ran
        # through background. Between the rails the process stays visible.
        half = (float(roi.get("width_px") or 3.0) / 2.0 + RAIL_GAP_PX) * scale
        for rail in _rails(np.asarray(roi["vertices_yx"], dtype=float), xy, half):
            draw.line(rail, fill=(0, 0, 0), width=line_width + 2, joint="curve")
            draw.line(rail, fill=colour, width=line_width, joint="curve")
        # A wide strip's rails can both fall outside a crop of the picture, so
        # the line's own path is drawn too, thin.
        if float(roi.get("width_px") or 3.0) >= CENTRE_LINE_MIN_WIDTH_PX:
            centre_path = [xy(p) for p in _dense(np.asarray(roi["vertices_yx"], dtype=float), 1.0)[0]]
            if len(centre_path) >= 2:
                draw.line(centre_path, fill=colour, width=line_width, joint="curve")
    # Where one line's centre runs inside another's strip, another line's rail
    # lies on it and showed the wrong colour there; a dashed centre line in
    # the line's own colour says which line is which.
    for index, centre, overlap, dashes in _overlap_dashes(rois):
        colour = _MARK_INK if rois[index].get("mark_name") else _COLOURS[index % len(_COLOURS)]
        for a, b in overlap:
            draw.line([xy(p) for p in centre[a:b + 1]], fill=(0, 0, 0), width=line_width + 2, joint="curve")
        for a, b in dashes:
            draw.line([xy(p) for p in centre[a:b + 1]], fill=colour, width=line_width, joint="curve")
    placed: list[tuple[float, float, float, float]] = []
    for index, roi in enumerate(rois):
        mark_name = roi.get("mark_name")
        colour = _MARK_INK if mark_name else _COLOURS[index % len(_COLOURS)]
        verts = [xy(p) for p in roi["vertices_yx"]]
        # Arrowhead at the end: the direction the kymograph's x axis runs.
        # Drawn open, so the process under the line's end shows through it.
        (x1, y1), (x2, y2) = verts[-2], verts[-1]
        k = len(verts) - 2
        while k > 0 and math.hypot(x2 - x1, y2 - y1) < 6:
            k -= 1
            x1, y1 = verts[k]
        ang = math.atan2(y2 - y1, x2 - x1)
        head = 22.0
        tip = (x2 + 6 * math.cos(ang), y2 + 6 * math.sin(ang))
        left = (tip[0] - head * math.cos(ang - 0.45), tip[1] - head * math.sin(ang - 0.45))
        right = (tip[0] - head * math.cos(ang + 0.45), tip[1] - head * math.sin(ang + 0.45))
        draw.line([left, tip, right], fill=(0, 0, 0), width=6, joint="curve")
        draw.line([left, tip, right], fill=colour, width=3, joint="curve")
        line = lines.get(int(roi["id"]))
        letter = mark_name or (line["letter"] if line else LETTERS[index % len(LETTERS)])
        # Put the label at the start. If lines share a start, move the label
        # down its own line and leave a dot at the start.
        tw, th = draw.textlength(letter, font=big) + 10, big.size + 8
        bounds = (1, 1, size[0] - 1, size[1] - 1)
        dense = [xy(p) for p in _dense(np.asarray(roi["vertices_yx"], dtype=float), 4.0)[0]]
        boxes = (_label_box(x, y, tw, th, bounds) for x, y in dense)
        box = next((box for box in boxes if not any(_boxes_overlap(box, other) for other in placed)),
                   _label_box(*verts[0], tw, th, bounds))
        sx, sy = verts[0]
        if not (box[0] <= sx <= box[2] and box[1] <= sy <= box[3]):
            draw.ellipse((sx - 6, sy - 6, sx + 6, sy + 6), fill=colour, outline=(0, 0, 0))
        placed.append(box)
        draw.rectangle(box, fill=(0, 0, 0, 190))
        draw.text((box[0] + 5, box[1] + 2), letter, fill=colour, font=big)
    out = Path(path)
    # A fixed palette: grey levels for the picture, the exact line colours,
    # black and white. No dithering, so lines and letters keep their colour.
    for greys in (48, 32, 20, 12):
        levels = [round(255 * i / (greys - 1)) for i in range(greys)]
        colours = [(v, v, v) for v in levels] + list(_COLOURS) + [(0, 0, 0), (255, 255, 255)]
        palette = Image.new("P", (1, 1))
        palette.putpalette([c for rgb in colours for c in rgb] + [0, 0, 0] * (256 - len(colours)))
        buffer = io.BytesIO()
        img.quantize(palette=palette, dither=Image.Dither.NONE).save(
            buffer, format="PNG", optimize=True)
        if buffer.tell() <= max_bytes:
            break
    out.write_bytes(buffer.getvalue())
    return {"path": str(out), "bytes": out.stat().st_size, "width_px": size[0], "height_px": size[1]}


# ------------------------------------------------------- kymograph picture

#: The page's streak colours (kymograph-viewer DIRECTION_PALETTES.standard):
#: a streak that runs left to right is green and solid, right to left red and dashed.
STREAK_COLOURS = {"ab": (91, 216, 143), "ba": (213, 51, 58)}
#: Panels: at most this many, two columns from four lines up.
PICTURE_MAX_PANELS = 8
PICTURE_WIDTH_PX = 1000
#: Fewer measured streaks than this give no median. Comets in one cell differ
#: (SD 5.7 at 19.8 µm/min on the control neuron), so a median of 5 or more is
#: within 25% of the truth about 9 times in 10 (docs/VALIDATION.md).
MIN_STREAKS_FOR_RATE = 5


def _text_font(size: int):
    """DejaVu Sans from matplotlib (it has the micro sign); Pillow's own font otherwise."""
    from PIL import ImageFont

    try:
        import matplotlib

        return ImageFont.truetype(str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"), size)
    except Exception:  # pragma: no cover - matplotlib is a dependency
        return _font(size)


def _nice_step(span: float, most: int = 6) -> float:
    """A 1-2-5 tick step that puts at most ``most`` ticks over ``span``."""
    if span <= 0:
        return 1.0
    raw = span / most
    power = 10.0 ** math.floor(math.log10(raw))
    for factor in (1.0, 2.0, 5.0, 10.0):
        if factor * power >= raw:
            return factor * power
    return 10.0 * power


def _tick_text(value: float, step: float) -> str:
    return f"{value:.0f}" if step >= 1 else f"{value:.1f}"


def sig3(value: float) -> str:
    """Three significant figures, spelled as the kymograph page's ``fmtSig`` spells them (0.0678, 1.23)."""
    from decimal import ROUND_HALF_UP, Decimal, localcontext

    number = float(value)
    if number == 0:
        return "0"
    sign = "-" if number < 0 else ""
    magnitude = Decimal(abs(number))
    if abs(number) < 1e-3 or abs(number) >= 1e6:
        with localcontext() as context:
            context.rounding = ROUND_HALF_UP
            return sign + format(magnitude, ".2e")
    digits = min(max(0, 2 - magnitude.adjusted()), 6)
    return sign + str(magnitude.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def _speed_text(value: float, unit: str) -> str:
    """A streak speed: per minute to one decimal, per frame to three significant figures (the page's rule)."""
    return f"{float(value):.1f}" if str(unit).endswith("/min") else sig3(value)


def counted_streaks(document: Mapping[str, Any], roi_id: int) -> list[Mapping[str, Any]]:
    """The streaks the record measured on one line: passed, not rejected, and none on a path rejected in review.

    The record's rule (kymograph._auto_summaries): a rejected path counts no streak.
    """
    if any(int(roi["id"]) == roi_id and roi.get("review_status") == "rejected" for roi in document.get("rois") or []):
        return []
    auto = document.get("auto_measurements") or {}
    return [seg for seg in auto.get("segments") or []
            if int(seg["roi_id"]) == roi_id and seg["quality"]["passes"] and seg.get("status") != "rejected"]


def _dashed(draw: Any, a: tuple[float, float], b: tuple[float, float], fill: Any, width: int,
            on: float = 10.0, off: float = 6.0) -> None:
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length == 0:
        return
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    t = 0.0
    while t < length:
        u = min(t + on, length)
        draw.line([(a[0] + ux * t, a[1] + uy * t), (a[0] + ux * u, a[1] + uy * u)], fill=fill, width=width)
        t = u + off


def _crosses(box: tuple[float, float, float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
    """Whether the segment a-b passes through the box (sampled every 2 px)."""
    steps = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / 2))
    return any(box[0] - 2 <= a[0] + (b[0] - a[0]) * k / steps <= box[2] + 2
               and box[1] - 2 <= a[1] + (b[1] - a[1]) * k / steps <= box[3] + 2 for k in range(steps + 1))


def write_kymograph_picture(document: Mapping[str, Any], path: Any, *, width: int = PICTURE_WIDTH_PX,
                            max_bytes: int = 500_000) -> dict[str, Any]:
    """Draw each line's kymograph with every measured streak and its speed.

    Time runs down and distance left to right, at the page's contrast. Each
    panel is headed by its line's letter in the lines picture's colour. Up to
    PICTURE_MAX_PANELS lines; returns the path, size, pixel dimensions and
    the letters drawn.
    """
    from PIL import Image, ImageDraw

    rois = list(document["rois"])[:PICTURE_MAX_PANELS]
    auto = document.get("auto_measurements") or {}
    letters = {int(line["roi_id"]): line["letter"] for line in auto.get("lines") or []}
    rows_by_roi = {int(row["roi_id"]): row for row in auto.get("rois") or []}
    n = len(rois)
    cols = 1 if n <= 3 else 2
    grid_rows = math.ceil(n / cols) if n else 1
    panel_w = width // cols
    font = _text_font(20)
    head = _text_font(24)
    left, right, top, bottom = 76, 18, 46, 36
    plot_w = panel_w - left - right
    frames = max((int(roi["sampling"]["shape"][0]) for roi in rois), default=1)
    plot_h = int(min(max(frames * (5 if n == 1 else 3), 240 if n == 1 else 150), 520 if n == 1 else 260))
    panel_h = top + plot_h + bottom
    both_ways = any(float(seg.get("slope_px_per_frame") or 0.0) < 0
                    for roi in rois for seg in counted_streaks(document, int(roi["id"])))
    legend_h = 40 if both_ways else 0
    img = Image.new("RGB", (width, grid_rows * panel_h + legend_h + 6), (255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    ink = (20, 20, 20)
    for index, roi in enumerate(rois):
        ox = (index % cols) * panel_w
        oy = (index // cols) * panel_h
        sampling = roi["sampling"]
        n_rows, n_cols = (int(v) for v in sampling["shape"])
        values = np.frombuffer(base64.b64decode(sampling["data_base64"]), dtype="<f4").reshape(n_rows, n_cols)
        lo, hi = float(sampling["display"]["lo"]), float(sampling["display"]["hi"])
        grey = np.clip((values.astype(float) - lo) / max(hi - lo, 1e-12), 0.0, 1.0)
        if sampling["display"].get("invert"):
            grey = 1.0 - grey
        x0, y0 = ox + left, oy + top
        # Rows may run shorter than the tallest line's: each keeps its own time scale.
        own_h = max(1, round(plot_h * n_rows / frames))
        kymo = Image.fromarray(np.rint(grey * 255).astype(np.uint8), mode="L").resize(
            (plot_w, own_h), Image.Resampling.NEAREST)
        img.paste(kymo.convert("RGB"), (x0, y0))
        sx, sy = plot_w / n_cols, own_h / n_rows

        def at(point: Mapping[str, Any]) -> tuple[float, float]:
            return x0 + (float(point["column"]) + 0.5) * sx, y0 + (float(point["row"]) + 0.5) * sy

        # Header: the letter in its line's colour, then the line's median;
        # under five streaks the count and "too few for a rate", as the reply says.
        letter = roi.get("mark_name") or letters.get(int(roi["id"]), LETTERS[index % len(LETTERS)])
        colour = _MARK_INK if roi.get("mark_name") else _COLOURS[index % len(_COLOURS)]
        tw = draw.textlength(letter, font=head)
        draw.rectangle((x0, oy + 8, x0 + tw + 12, oy + 8 + 30), fill=(20, 20, 20))
        draw.text((x0 + 6, oy + 10), letter, fill=colour, font=head)
        row = rows_by_roi.get(int(roi["id"])) or {}
        unit = (auto.get("pooled") or {}).get("unit") or ""
        streaks = counted_streaks(document, int(roi["id"]))
        count = f"{len(streaks)} streak{'s' if len(streaks) != 1 else ''}"
        if streaks and len(streaks) < MIN_STREAKS_FOR_RATE:
            words = f"{count}, too few for a rate"
        elif row.get("median_rate") is not None and streaks:
            words = f"median {_speed_text(row['median_rate'], unit)} {unit}, {count}"
        else:
            words = "no streak measured"
        draw.text((x0 + tw + 22, oy + 12), words, fill=ink, font=font)
        # Axes: distance under the panel, time beside it; the unit on the last tick.
        dist = roi["axes"]["distance"]
        tim = roi["axes"]["time"]
        d_step_val = (float(dist["values"][1]) - float(dist["values"][0])) if len(dist["values"]) > 1 else 1.0
        d_span = d_step_val * (n_cols - 1)
        step = _nice_step(d_span, 6 if cols == 1 else 4)
        ticks = [v for v in np.arange(0.0, d_span + 1e-9, step)]
        for k, v in enumerate(ticks):
            x = x0 + (v / d_step_val + 0.5) * sx if d_step_val else x0
            draw.line([(x, y0 + own_h), (x, y0 + own_h + 6)], fill=ink, width=2)
            text = _tick_text(v, step) + (f" {dist['unit']}" if k == len(ticks) - 1 else "")
            w = draw.textlength(text, font=font)
            tx = min(max(x - (draw.textlength(_tick_text(v, step), font=font) / 2), ox + 4), ox + panel_w - w - 4)
            draw.text((tx, y0 + own_h + 8), text, fill=ink, font=font)
        # Time ticks read the recorded frame (or second) of each row, not the
        # row number: sampled frames 3, 4, 7 and 11 get 4, 6, 8 and 10, each
        # at its place between the rows.
        times = [float(v) for v in tim["values"]] or [0.0]
        step = _nice_step(times[-1] - times[0], 5)
        first = math.ceil(times[0] / step - 1e-9) * step
        ticks = [v for v in np.arange(first, times[-1] + 1e-9, step)]
        for k, v in enumerate(ticks):
            y = y0 + (float(np.interp(v, times, np.arange(len(times)))) + 0.5) * sy
            draw.line([(x0 - 6, y), (x0, y)], fill=ink, width=2)
            text = _tick_text(v, step)
            if k == len(ticks) - 1:
                # The unit on the last tick, under the number when both do not fit the margin.
                unit_w = draw.textlength(tim["unit"], font=font)
                if draw.textlength(f"{text} {tim['unit']}", font=font) > left - 14:
                    draw.text((x0 - 10 - unit_w, y + 10), tim["unit"], fill=ink, font=font)
                else:
                    text += f" {tim['unit']}"
            w = draw.textlength(text, font=font)
            draw.text((x0 - 10 - w, y - 12), text, fill=ink, font=font)
        # Streaks and the speed labels along them.
        placed: list[tuple[float, float, float, float]] = []
        ends = []
        for seg in streaks:
            a, b = at(seg["start"]), at(seg["end"])
            way = "ab" if float(seg.get("slope_px_per_frame") or 0.0) >= 0 else "ba"
            for fill, w in (((0, 0, 0), 5), (STREAK_COLOURS[way], 3)):
                if way == "ab":
                    draw.line([a, b], fill=fill, width=w)
                else:
                    _dashed(draw, a, b, fill, w)
            ends.append((a, b, seg))
        bounds = (x0, y0, x0 + plot_w - 1, y0 + own_h - 1)
        for a, b, seg in ends:
            text = _speed_text(seg["rate"]["value"], seg["rate"].get("unit") or unit)
            tw2 = draw.textlength(text, font=font) + 10
            th = 26
            boxes = [_label_box(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, tw2, th, bounds)
                     for t in (0.5, 0.25, 0.75, 0.1, 0.9)]
            boxes = [box for box in boxes if not any(_boxes_overlap(box, other) for other in placed)]
            # A box that covers no other streak's line, else the first that fits.
            best = next((box for box in boxes if not any(_crosses(box, a2, b2) for a2, b2, s2 in ends if s2 is not seg)),
                        boxes[0] if boxes else None)
            if best is None:
                continue
            placed.append(best)
            draw.rectangle(best, fill=(0, 0, 0, 153))
            draw.text((best[0] + 5, best[1] + 2), text, fill=(255, 255, 255), font=font)
    if both_ways:
        y = grid_rows * panel_h + 10
        x = left
        for way, words in (("ab", "left to right"), ("ba", "right to left")):
            for fill, w in (((0, 0, 0), 4), (STREAK_COLOURS[way], 2)):
                if way == "ab":
                    draw.line([(x, y + 12), (x + 40, y + 12)], fill=fill, width=w)
                else:
                    _dashed(draw, (x, y + 12), (x + 40, y + 12), fill, w)
            draw.text((x + 50, y), words, fill=ink, font=font)
            x += 50 + draw.textlength(words, font=font) + 40
    out = Path(path)
    # Fewer grey levels first; a picture still over the limit is scaled down to fit.
    for greys in (64, 48, 32, 20, 20, 20, 20):
        levels = [round(255 * i / (greys - 1)) for i in range(greys)]
        colours = [(v, v, v) for v in levels] + list(_COLOURS) + list(STREAK_COLOURS.values()) + [ink]
        palette = Image.new("P", (1, 1))
        palette.putpalette([c for rgb in colours for c in rgb] + [0, 0, 0] * (256 - len(colours)))
        buffer = io.BytesIO()
        img.quantize(palette=palette, dither=Image.Dither.NONE).save(buffer, format="PNG", optimize=True)
        if buffer.tell() <= max_bytes:
            break
        if greys == 20:
            img = img.resize((round(img.size[0] * 0.8), round(img.size[1] * 0.8)), Image.Resampling.LANCZOS)
    out.write_bytes(buffer.getvalue())
    drawn = [
        roi.get("mark_name") or letters.get(int(roi["id"]), LETTERS[i % len(LETTERS)])
        for i, roi in enumerate(rois)
    ]
    return {"path": str(out), "bytes": out.stat().st_size, "width_px": img.size[0],
            "height_px": img.size[1], "letters": drawn}

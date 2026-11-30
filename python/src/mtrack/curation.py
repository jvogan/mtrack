"""Replay, audit and export manual track curation.

The viewer lets a human reject, split, merge and re-point tracks, and create a
track for a comet the tracker missed (``new_track``). This module
is the other half of that: it takes the ``mtrack.curation.v1`` log the viewer
writes, replays it onto the original ``mtrack.result.v1``, and turns the
verified subset into ``mtrack.groundtruth.v1`` that
:func:`mtrack.validate.score` can score against directly.

Why a log and not edited tracks
-------------------------------
A curated dataset is only useful as ground truth if a reviewer can tell what a
human changed. Shipping edited coordinates answers "what do you claim the truth
is" but not "how did you get there", and those are different questions: a
tracker scored against points a human nudged by 8 px is being scored against
the human, not against the microtubule. So the curated result is never stored.
It is *derived*, every time, from

    pristine result + ordered operation log -> curated result

which makes the derivation reproducible, the human's contribution explicit, and
the whole thing reversible. :func:`apply_curation` is that arrow, and it is the
only way coordinates change.

The replay is deliberately the same algorithm the viewer runs in
``viewer/src/curate.js``. ``python/tests/test_curation.py`` pins the two
against each other on a shared fixture; if they drift, that test fails.

Who wrote each operation
------------------------
The viewer writes a log while a person curates. :func:`add_operations` and the
named helpers after it append operations from code, for a script or for an
assistant acting on a person's request, and ``python -m mtrack.curation
add-ops`` does the same from the command line. Every operation may carry an
``author`` with a ``kind`` of ``"human"`` or ``"assistant"``; an operation
without one is attributed to the document's ``curator`` as a human operation.

An assistant's operation is recorded and replayed, but it never counts as human
review. An assistant ``verify_track`` proposes a verification and leaves the
track unreviewed. An assistant ``reject_track`` removes the track from the
curated measurements, and the curated result counts it as an unconfirmed
assistant rejection until a person rejects or restores it. A track whose points
or identity an assistant changed is unreviewed until a person verifies it.
:func:`to_groundtruth`, :func:`coverage` and :func:`agreement` therefore read
human verdicts only.
"""

from __future__ import annotations

import copy
import json
import math
import numbers
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

from .io import (
    _atomic_write_bytes,
    _document_result_identity,
    _load_json_file,
    describe_document_schema,
    describe_schema_value,
    result_identity,
    result_to_dict,
)
from .types import (
    COMET_MEASUREMENT_COLUMNS,
    POINT_COLUMNS,
    SEGMENT_COLUMNS,
    Calibration,
    GroundTruth,
    Result,
    SourceMeta,
    TRACK_STATUSES,
    _safe_whole_number,
    empty_frame,
)

__all__ = [
    "SCHEMA_CURATION",
    "STATUS_UNREVIEWED",
    "STATUS_VERIFIED",
    "STATUS_REJECTED",
    "CURATION_OPS",
    "new_curation",
    "read_curation",
    "write_curation",
    "validate_curation",
    "replay",
    "apply_curation",
    "curation_summary",
    "to_groundtruth",
    "groundtruth_to_dict",
    "write_groundtruth",
    "read_groundtruth",
    "coverage",
    "agreement",
    "AUTHOR_HUMAN",
    "AUTHOR_ASSISTANT",
    "AUTHOR_KINDS",
    "SELECTION_CRITERIA",
    "CurationEdit",
    "CurationEditError",
    "add_operations",
    "add_operation",
    "reject_tracks",
    "verify_tracks",
    "restore_tracks",
    "unverify_tracks",
    "split_track",
    "merge_tracks",
    "delete_point",
    "add_point",
    "move_point",
    "new_track",
    "select_tracks",
    "needs_review",
    "main",
]

SCHEMA_CURATION = "mtrack.curation.v1"
SCHEMA_GROUNDTRUTH = "mtrack.groundtruth.v1"
#: Schema of the JSON summary ``python -m mtrack.curation`` prints on stdout.
SCHEMA_ADD_OPS_REPORT = "mtrack.curation.add_ops.v1"
SCHEMA_REVIEW_REPORT = "mtrack.curation.review.v1"

STATUS_UNREVIEWED = "unreviewed"
STATUS_VERIFIED = "verified"
STATUS_REJECTED = "rejected"

#: ``author.kind`` values. An operation with no ``author`` is ``human`` and
#: belongs to the document-level ``curator``.
AUTHOR_HUMAN = "human"
AUTHOR_ASSISTANT = "assistant"
AUTHOR_KINDS = (AUTHOR_HUMAN, AUTHOR_ASSISTANT)

#: Warning flag raised on a curated result while any assistant decision still
#: awaits a person. Not a QC-owned code, so :func:`apply_curation` removes a
#: stale copy itself before recomputing it.
ASSISTANT_REVIEW_FLAG = "assistant_edits_unreviewed"

#: The rule an ``authorship`` block in ``params.curation`` states.
ASSISTANT_REVIEW_RULE = (
    "assistant-authored operations are replayed but never count as human "
    "review: an assistant verify_track leaves the track unreviewed as a "
    "proposal; an assistant reject_track removes the track from the "
    "measurements and stays unconfirmed until a person rejects or restores it; "
    "a track whose points or identity an assistant changed is unreviewed until "
    "a person verifies it"
)

#: Criteria :func:`select_tracks` can turn into a batch of explicit operations.
SELECTION_CRITERIA = (
    "frame_span_below",
    "n_points_below",
    "region_membership",
    "qc_track_list",
)

#: Every operation the log may contain. An unknown op is a hard error, not a
#: skipped line: a log this reader silently ignored half of would produce
#: curated tracks that are not the tracks the curator saw.
CURATION_OPS = (
    "reject_track",
    "restore_track",
    "verify_track",
    "unverify_track",
    "split_track",
    "merge_tracks",
    "delete_point",
    "add_point",
    "move_point",
    "new_track",
)

#: Operations that change geometry rather than only the review verdict. These
#: are the ones that invalidate a prior "verified".
_GEOMETRY_OPS = frozenset(
    {
        "split_track",
        "merge_tracks",
        "delete_point",
        "add_point",
        "move_point",
        "new_track",
    }
)

#: Operations that place a point from display pixels, so a log containing one
#: cannot export source-resolution ground truth (see :func:`to_groundtruth`).
_PLACING_OPS = frozenset({"add_point", "move_point", "new_track"})

#: Required keys per operation, beyond ``op`` and ``track_id``. ``new_track``
#: names the track it creates in ``new_track_id`` and carries no ``track_id``.
_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "split_track": ("at_frame", "new_track_id"),
    "merge_tracks": ("from_track_id",),
    "delete_point": ("frame",),
    "add_point": ("frame", "y_px", "x_px"),
    "move_point": ("frame", "y_px", "x_px"),
    "new_track": ("new_track_id", "frame", "y_px", "x_px"),
}

#: Fields :func:`_apply_op` reads through ``int()``, beyond ``track_id``, which
#: every operation except ``new_track`` carries.
_INTEGER_FIELDS: dict[str, tuple[str, ...]] = {
    "split_track": ("at_frame", "new_track_id"),
    "merge_tracks": ("from_track_id",),
    "delete_point": ("frame",),
    "add_point": ("frame",),
    "move_point": ("frame",),
    "new_track": ("new_track_id", "frame"),
}

#: Fields read through ``float()``. ``y_px``/``x_px`` become curated
#: coordinates; the ``from_*`` pair is what :func:`curation_summary` measures
#: the move against, so a wrong value there misreports how far a human moved
#: the data rather than where it ended up. Both are checked; the ``from_*``
#: pair only when present, since the viewer writes it and nothing replays it.
_COORDINATE_FIELDS: dict[str, tuple[str, ...]] = {
    "add_point": ("y_px", "x_px"),
    "move_point": ("y_px", "x_px", "from_y_px", "from_x_px"),
    "new_track": ("y_px", "x_px"),
}

# Curation logs cross the Python/JavaScript boundary. Integers outside this
# range cannot be represented exactly by the viewer's Number type.
_MAX_SAFE_INTEGER = 2**53 - 1

# Point provenance written by current viewer logs.  Existing v1 logs predate
# this optional field, so replay derives the conservative display-pixel source
# from their ``snapped`` Boolean instead of pretending that a sprite-sheet
# localisation came from the source acquisition pixels.
_POINT_SOURCES = frozenset(
    {
        "detected",
        "linker_interpolation",
        "manual_raw",
        "manual_snapped_to_source_pixels",
        "manual_snapped_to_display_pixels",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_UTC_SECOND = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _checked_timestamp(value: Any) -> str:
    """A caller-supplied timestamp, in the exact form :func:`_utc_now` writes."""
    if not isinstance(value, str) or _UTC_SECOND.fullmatch(value) is None:
        raise ValueError(
            f"timestamp {value!r} is not UTC ISO-8601 to the second, for "
            "example 2026-11-11T09:30:00Z"
        )
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(f"timestamp {value!r} is not a real date and time") from exc
    return value


def _as_int(value: Any) -> Optional[int]:
    """The integer ``value`` names, or ``None`` if it names no integer.

    ``bool`` is excluded first and deliberately: it is a subclass of ``int``, so
    ``isinstance(True, int)`` is true and ``int(True)`` is 1. A log reading
    "reject track true" is not a log about track 1.

    An exactly integral float *is* accepted — ``int(6.0)`` is 6 and 6 is what
    the log says, so refusing it would refuse a document this reader replays
    faithfully. ``1.7`` is refused because there is no track 1.7 for it to mean,
    and truncating it to 1 would edit a track the log does not name. Values
    outside JavaScript's safe-integer range are refused so Python and the
    browser cannot replay the same log against different ids or frames.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, numbers.Integral):
        integer = int(value)
        return integer if abs(integer) <= _MAX_SAFE_INTEGER else None
    if isinstance(value, numbers.Real):
        as_float = float(value)
        if math.isfinite(as_float) and as_float.is_integer():
            integer = int(as_float)
            return integer if abs(integer) <= _MAX_SAFE_INTEGER else None
    return None


def _as_coordinate(value: Any) -> Optional[float]:
    """The finite pixel coordinate ``value`` names, or ``None``.

    ``bool`` first again, for the same reason: ``float(True)`` is 1.0, which is
    a position no curator clicked. Non-finite is the case that actually matters,
    because it is the one nothing downstream would report: ``float("nan")``
    raises nowhere, so a NaN coordinate reaches the curated points as a
    position, every statistic derived from that track silently becomes NaN, and
    the log still reads as a record of a careful correction.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    as_float = float(value)
    return as_float if math.isfinite(as_float) else None


def _as_track_key(key: Any) -> Optional[int]:
    """The track id a ``track_status`` key names, or ``None``.

    JSON object keys are always strings, so ``"4"`` is the shape the viewer
    writes; an in-memory document may carry the integer itself.
    :func:`apply_curation` reads these with ``int()`` to cross-check the map
    against the verdicts the operations produce, and that cross-check is the
    thing standing between a hand-set "verified" and a silent edit. It must not
    be the thing that raises.
    """
    if isinstance(key, str):
        try:
            integer = int(key.strip())
            return integer if abs(integer) <= _MAX_SAFE_INTEGER else None
        except ValueError:
            return None
    return _as_int(key)


_AUTHOR_KEYS = frozenset({"kind", "name"})
_MAX_AUTHOR_NAME_CHARS = 200
_SELECTION_KEYS = frozenset({"batch", "criterion", "parameters", "observed"})
_MAX_SELECTION_TEXT_CHARS = 200
_MAX_SELECTION_LIST_ITEMS = 10_000


def _op_author_kind(op: dict[str, Any]) -> str:
    """``assistant`` only when the operation says so; otherwise ``human``.

    An operation without ``author`` belongs to the document's ``curator``.
    Every log written before the field existed came from the viewer, where a
    person made each edit, so reading the absence as human is the record.
    """
    author = op.get("author")
    if isinstance(author, dict) and author.get("kind") == AUTHOR_ASSISTANT:
        return AUTHOR_ASSISTANT
    return AUTHOR_HUMAN


def _author_problem(author: Any) -> Optional[str]:
    """Why ``author`` is not a valid operation author, or ``None``.

    Unknown keys are refused. A reader that skipped a key it did not
    understand could attribute an edit to the wrong party, and attribution is
    the field's whole purpose.
    """
    if not isinstance(author, dict):
        return (
            "author must be an object with 'kind' and 'name'; got "
            f"{type(author).__name__}"
        )
    extra = sorted(str(key) for key in set(author) - _AUTHOR_KEYS)
    if extra:
        return (
            f"author has unknown key(s) {', '.join(extra)}; an author has "
            "exactly 'kind' and 'name'"
        )
    kind = author.get("kind")
    if kind not in AUTHOR_KINDS:
        return f"author.kind is {kind!r}; expected 'human' or 'assistant'"
    name = author.get("name")
    if not isinstance(name, str) or not name.strip():
        return f"author.name is {name!r}; expected a non-empty string"
    if len(name) > _MAX_AUTHOR_NAME_CHARS:
        return (
            f"author.name has {len(name)} characters; the limit is "
            f"{_MAX_AUTHOR_NAME_CHARS}"
        )
    return None


def _selection_value_ok(value: Any) -> bool:
    """A JSON scalar, or a bounded list of them, with finite numbers only."""
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, str):
        return len(value) <= _MAX_SELECTION_TEXT_CHARS
    if isinstance(value, numbers.Integral):
        return abs(int(value)) <= _MAX_SAFE_INTEGER
    if isinstance(value, numbers.Real):
        return math.isfinite(float(value))
    if isinstance(value, list):
        return len(value) <= _MAX_SELECTION_LIST_ITEMS and all(
            not isinstance(item, list) and _selection_value_ok(item)
            for item in value
        )
    return False


def _selection_problem(selection: Any) -> Optional[str]:
    """Why ``selection`` is not a valid selection record, or ``None``.

    The record describes which stated criterion generated an operation. Replay
    does not read it, so an unfamiliar ``criterion`` name is accepted; its
    shape is checked so that the description stays a small, flat, finite JSON
    object a person can read.
    """
    if not isinstance(selection, dict):
        return (
            "selection must be an object with 'batch', 'criterion' and "
            f"'parameters'; got {type(selection).__name__}"
        )
    extra = sorted(str(key) for key in set(selection) - _SELECTION_KEYS)
    if extra:
        return (
            f"selection has unknown key(s) {', '.join(extra)}; expected "
            "'batch', 'criterion', 'parameters' and optionally 'observed'"
        )
    batch = _as_int(selection.get("batch"))
    if batch is None or batch < 1:
        return f"selection.batch is {selection.get('batch')!r}; expected a whole number >= 1"
    criterion = selection.get("criterion")
    if (
        not isinstance(criterion, str)
        or not criterion.strip()
        or len(criterion) > _MAX_SELECTION_TEXT_CHARS
    ):
        return f"selection.criterion is {criterion!r}; expected a non-empty string"
    for key in ("parameters", "observed"):
        if key not in selection:
            if key == "parameters":
                return "selection has no 'parameters' object"
            continue
        block = selection[key]
        if not isinstance(block, dict):
            return f"selection.{key} must be an object"
        for name, value in block.items():
            if not isinstance(name, str) or not _selection_value_ok(value):
                return (
                    f"selection.{key}[{name!r}] must be a string, finite number, "
                    "boolean, null, or a flat list of those"
                )
    return None


def _result_identity_candidates(result: Result) -> tuple[str, set[str]]:
    """Recompute current and pre-provenance-v1 identities for strict replay.

    New shared documents redact ``source.path`` and carry three axis-provenance
    fields. Earlier v1 documents did the opposite: their identity included the
    absolute path and had no such fields. Reading one intentionally sanitises it,
    but an already-saved curation log still names the old, content-derived id.

    Every candidate here is recomputed from the result's *current* tables and
    parameters. The stored ``result.result_id`` is never trusted, so changing a
    coordinate still invalidates both current and legacy ids. The variants cover
    only the two documented serialization migrations, not arbitrary omissions.
    """
    document = result_to_dict(result, include_detections=False)
    current = str(document["result_id"])
    candidates = {current}
    legacy_path = result.source.path
    for omit_axis_provenance in (False, True):
        source = dict(document["source"])
        if omit_axis_provenance:
            for field in (
                "raw_axes",
                "effective_axes",
                "axis_interpretation_source",
            ):
                source.pop(field, None)
        sources = [source]
        if legacy_path is not None:
            with_path = dict(source)
            with_path["path"] = str(legacy_path)
            sources.append(with_path)
        for candidate_source in sources:
            candidate = dict(document)
            candidate["source"] = candidate_source
            candidates.add(_document_result_identity(candidate))
    return current, candidates


# --------------------------------------------------------------------------
# working state
# --------------------------------------------------------------------------


@dataclass
class _Work:
    """One track mid-replay. Parallel lists, kept frame-sorted."""

    frames: list[int] = field(default_factory=list)
    ys: list[float] = field(default_factory=list)
    xs: list[float] = field(default_factory=list)
    gaps: list[bool] = field(default_factory=list)
    det_ids: list[int] = field(default_factory=list)
    measurements: dict[str, list[Any]] = field(default_factory=dict)
    point_sources: list[Optional[str]] = field(default_factory=list)
    invalidated_measurements: list[tuple[str, ...]] = field(default_factory=list)
    segments: list[dict[str, Any]] = field(default_factory=list)

    def copy(self) -> "_Work":
        return _Work(
            frames=list(self.frames),
            ys=list(self.ys),
            xs=list(self.xs),
            gaps=list(self.gaps),
            det_ids=list(self.det_ids),
            measurements={key: list(values) for key, values in self.measurements.items()},
            point_sources=list(self.point_sources),
            invalidated_measurements=list(self.invalidated_measurements),
            segments=list(self.segments),
        )

    def index_of(self, frame: int) -> int:
        at = self.insertion_index(frame)
        return at if at < len(self.frames) and self.frames[at] == frame else -1

    def insertion_index(self, frame: int) -> int:
        lo, hi = 0, len(self.frames)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.frames[mid] < frame:
                lo = mid + 1
            else:
                hi = mid
        return lo


@dataclass
class CurationState:
    """The outcome of replaying a log: the curated tracks and their verdicts."""

    tracks: dict[int, _Work] = field(default_factory=dict)
    status: dict[int, str] = field(default_factory=dict)
    #: Non-fatal inconsistencies — an operation naming a track that no longer
    #: exists, a duplicated frame, and so on. Empty for any log the viewer
    #: produced; non-empty means the file was edited by something else.
    problems: list[str] = field(default_factory=list)
    geometry_touched: set[int] = field(default_factory=set)
    #: Author kind of the operation that set each track's current verified or
    #: rejected verdict. Absent for unreviewed tracks and for a verdict the
    #: base result already carried.
    verdict_author: dict[int, str] = field(default_factory=dict)
    #: Tracks an assistant ``verify_track`` proposed that no person has since
    #: verified, rejected or declined.
    assistant_proposed: set[int] = field(default_factory=set)
    #: Tracks whose points or identity an assistant operation changed that no
    #: person has since verified or rejected.
    assistant_changed: set[int] = field(default_factory=set)
    #: Tracks a ``new_track`` operation created, with no tracker proposal
    #: behind any of their points: the tail of a split of such a track, and a
    #: merge of two of them, stay in it; a merge with a tracked track leaves it.
    created: set[int] = field(default_factory=set)
    #: Rejected tracks whose rejection replay gives to the assistant although
    #: a merge folded a person's rejection into them. Authoring treats them as
    #: rejected by a person; replay's verdicts do not read this set.
    person_rejection_merged: set[int] = field(default_factory=set)
    #: Detector-derived point columns the result declares. A created track
    #: carries them as null, the way an added point does.
    measurement_columns: tuple[str, ...] = ()

    def status_of(self, track_id: int) -> str:
        return self.status.get(track_id, STATUS_UNREVIEWED)

    def human_status_of(self, track_id: int) -> str:
        """The verdict a person gave: an unconfirmed assistant rejection is
        ``unreviewed`` here, because no person judged that track."""
        status = self.status_of(track_id)
        if (
            status == STATUS_REJECTED
            and self.verdict_author.get(track_id) == AUTHOR_ASSISTANT
        ):
            return STATUS_UNREVIEWED
        return status

    def review_sets(self) -> dict[str, list[int]]:
        """Track ids holding an assistant decision that awaits a person."""
        live = set(self.tracks)
        proposed = sorted(t for t in self.assistant_proposed if t in live)
        rejected = sorted(
            t
            for t in live
            if self.status.get(t) == STATUS_REJECTED
            and self.verdict_author.get(t) == AUTHOR_ASSISTANT
        )
        changed = sorted(t for t in self.assistant_changed if t in live)
        return {
            "assistant_proposed_track_ids": proposed,
            "assistant_rejected_unconfirmed_track_ids": rejected,
            "assistant_changed_unreviewed_track_ids": changed,
            "needs_human_review_track_ids": sorted(
                set(proposed) | set(rejected) | set(changed)
            ),
        }


def _base_state(result: Result) -> CurationState:
    """The pristine tracks, before any operation."""
    state = CurationState()
    state.measurement_columns = tuple(
        column
        for column in COMET_MEASUREMENT_COLUMNS
        if column in result.points.columns
    )
    if result.points.empty:
        return state

    pts = result.points.sort_values(["track_id", "frame"], kind="stable")
    segs_by_id: dict[int, list[dict[str, Any]]] = {}
    if result.segments is not None and not result.segments.empty:
        for row in result.segments.sort_values(
            ["track_id", "segment_index"], kind="stable"
        ).to_dict(orient="records"):
            segs_by_id.setdefault(int(row["track_id"]), []).append(row)

    for track_id, grp in pts.groupby("track_id", sort=True):
        tid = int(track_id)
        det = (
            grp["det_id"].to_numpy(dtype=float)
            if "det_id" in grp
            else np.full(len(grp), -1.0)
        )
        gap = (
            grp["gap"].to_numpy().astype(bool)
            if "gap" in grp
            else np.zeros(len(grp), bool)
        )
        state.tracks[tid] = _Work(
            frames=[int(f) for f in grp["frame"].to_numpy()],
            ys=[float(v) for v in grp["y_px"].to_numpy()],
            xs=[float(v) for v in grp["x_px"].to_numpy()],
            gaps=[bool(v) for v in gap],
            det_ids=[int(v) if np.isfinite(v) else -1 for v in det],
            measurements={
                column: list(grp[column].to_numpy(copy=True))
                for column in COMET_MEASUREMENT_COLUMNS
                if column in grp.columns
            },
            point_sources=[None] * len(grp),
            invalidated_measurements=[tuple()] * len(grp),
            segments=segs_by_id.get(tid, []),
        )
    if "status" in result.track_stats.columns:
        for row in result.track_stats[["track_id", "status"]].to_dict(
            orient="records"
        ):
            status = row.get("status")
            tid = int(row["track_id"])
            if tid in state.tracks and status in TRACK_STATUSES:
                state.status[tid] = str(status)
    _seed_authorship(state, result)
    _seed_created(state, result)
    _seed_point_provenance(state, result)
    return state


def _seed_point_provenance(state: CurationState, result: Result) -> None:
    """Carry ``params.curation.point_provenance`` through a reopened result.

    A point an earlier pass added or moved comes back as an ordinary point
    with ``det_id = -1``. Without its record the next curated result would
    drop the provenance, and ground-truth export would accept a coordinate
    placed from display pixels that it refused in the earlier pass.
    """
    params = result.params if isinstance(result.params, dict) else {}
    curation_params = params.get("curation")
    records = (
        curation_params.get("point_provenance")
        if isinstance(curation_params, dict)
        else None
    )
    if not isinstance(records, list):
        return
    for record in records:
        if not isinstance(record, dict):
            continue
        tid = _as_int(record.get("track_id"))
        frame = _as_int(record.get("frame"))
        work = state.tracks.get(tid) if tid is not None else None
        if work is None or frame is None:
            continue
        i = work.index_of(frame)
        if i < 0:
            continue
        source = record.get("point_source")
        # An unknown spelling is still a placed point; record it as the
        # least-trusted kind rather than as an unchanged detection.
        work.point_sources[i] = (
            str(source) if source in _POINT_SOURCES else "manual_raw"
        )
        invalidated = record.get("invalidated_measurements")
        if isinstance(invalidated, list):
            work.invalidated_measurements[i] = tuple(
                str(column) for column in invalidated
            )


def _placed_points_without_provenance(result: Result) -> int:
    """Count placed points in a reopened base whose placement cannot be attributed to
    individual points. When a result records only aggregate curation counts, its
    unidentified points keep subsequent curations ineligible for ground truth.
    """
    params = result.params if isinstance(result.params, dict) else {}
    curation_params = params.get("curation")
    record = result.qc.get("curation") if isinstance(result.qc, dict) else None
    if not isinstance(curation_params, dict) or not isinstance(record, dict):
        return 0
    placed = sum(
        _as_int(record.get(key)) or 0
        for key in ("n_points_added", "n_points_moved", "n_tracks_created")
    )
    records = curation_params.get("point_provenance")
    if not isinstance(records, list):
        records = []
        if "scientific_summary_scope" not in curation_params:
            return placed
    identified = any(
        isinstance(item, dict) and not item.get("source_resolution_groundtruth_eligible")
        for item in records
    )
    if (
        placed == 0
        and not identified
        and record.get("source_resolution_groundtruth_eligible") is False
    ):
        return 1
    return 0


def _seed_created(state: CurationState, result: Result) -> None:
    """Carry ``params.curation.created_track_ids`` through a reopened result. These IDs
    identify manually created tracks whose points carry ``det_id = -1``.
    """
    params = result.params if isinstance(result.params, dict) else {}
    curation_params = params.get("curation")
    values = (
        curation_params.get("created_track_ids")
        if isinstance(curation_params, dict)
        else None
    )
    if not isinstance(values, list):
        return
    for value in values:
        tid = _as_int(value)
        if tid is not None and tid in state.tracks:
            state.created.add(tid)


def _seed_authorship(state: CurationState, result: Result) -> None:
    """Carry assistant decisions through a curated result used as a new base.

    A curated result serialises each track's verdict in ``track_stats.status``
    and its pending assistant decisions in ``params.curation.authorship``.
    Reopening that result for another pass reads the verdicts back as the base;
    without this, an assistant rejection would come back as a rejection with no
    author, indistinguishable from a person's. ``params`` is covered by the
    result identity the next log binds to, so the lists cannot change without
    changing that identity.
    """
    params = result.params if isinstance(result.params, dict) else {}
    curation_params = params.get("curation")
    authorship = (
        curation_params.get("authorship")
        if isinstance(curation_params, dict)
        else None
    )
    if not isinstance(authorship, dict):
        return

    def ids(key: str) -> set[int]:
        values = authorship.get(key)
        if not isinstance(values, list):
            return set()
        found = {_as_int(value) for value in values}
        return {tid for tid in found if tid is not None and tid in state.tracks}

    for tid in ids("assistant_rejected_unconfirmed_track_ids"):
        if state.status.get(tid) == STATUS_REJECTED:
            state.verdict_author[tid] = AUTHOR_ASSISTANT
    for tid in ids("assistant_proposed_track_ids"):
        if state.status_of(tid) == STATUS_UNREVIEWED:
            state.assistant_proposed.add(tid)
    for tid in ids("assistant_changed_unreviewed_track_ids"):
        if state.status_of(tid) != STATUS_VERIFIED:
            state.assistant_changed.add(tid)


def _apply_op(state: CurationState, op: dict[str, Any]) -> None:
    """Apply one operation in place. Mirrors ``applyOp`` in ``curate.js``."""
    kind = op.get("op")
    # ``new_track`` names the track it creates; every other operation names the
    # track it acts on.
    tid = int(op["new_track_id"] if kind == "new_track" else op["track_id"])
    by = _op_author_kind(op)
    tracks, status, problems = state.tracks, state.status, state.problems
    verdict_author = state.verdict_author
    proposed = state.assistant_proposed
    changed = state.assistant_changed
    created = state.created

    def need(track_id: int) -> Optional[_Work]:
        w = tracks.get(track_id)
        if w is None:
            problems.append(
                f"{kind}: track {track_id} does not exist at this point in the log"
            )
        return w

    def invalidate_verification(track_id: int) -> None:
        # A geometry edit makes the track unverified. A rejected track retains its
        # rejection.
        if status.get(track_id) == STATUS_VERIFIED:
            status[track_id] = STATUS_UNREVIEWED
            verdict_author.pop(track_id, None)

    def geometry_changed(track_id: int) -> None:
        # A proposal described the trajectory before this edit. An assistant's
        # edit leaves the track awaiting a person whoever made the edit before.
        proposed.discard(track_id)
        if by == AUTHOR_ASSISTANT:
            changed.add(track_id)

    if kind in _STATUS_OPS and not (
        kind == "reject_track" and by == AUTHOR_ASSISTANT
    ):
        # A person's verdict replaces the merged one, and any lifted
        # rejection leaves nothing to protect.
        state.person_rejection_merged.discard(tid)

    if kind == "reject_track":
        if need(tid) is not None:
            status[tid] = STATUS_REJECTED
            verdict_author[tid] = by
            proposed.discard(tid)
            if by == AUTHOR_HUMAN:
                # A person who rejects a track has reviewed it.
                changed.discard(tid)
        return

    if kind in ("restore_track", "unverify_track"):
        if need(tid) is not None:
            status[tid] = STATUS_UNREVIEWED
            verdict_author.pop(tid, None)
            proposed.discard(tid)
        return

    if kind == "verify_track":
        if need(tid) is None:
            return
        if by == AUTHOR_ASSISTANT:
            # An assistant's verification is a proposal for a person to
            # confirm. It never produces "verified", and it does not downgrade
            # a verification a person already gave.
            if status.get(tid) != STATUS_VERIFIED:
                status[tid] = STATUS_UNREVIEWED
                verdict_author.pop(tid, None)
                proposed.add(tid)
            return
        status[tid] = STATUS_VERIFIED
        verdict_author[tid] = AUTHOR_HUMAN
        proposed.discard(tid)
        changed.discard(tid)
        return

    if kind == "split_track":
        w = need(tid)
        if w is None:
            return
        at = int(op["at_frame"])
        new_id = int(op["new_track_id"])
        cut = w.insertion_index(at)
        if cut <= 0 or cut >= len(w.frames):
            problems.append(
                f"split_track: frame {at} leaves track {tid} with an empty half"
            )
            return
        if new_id in tracks:
            problems.append(f"split_track: new track id {new_id} is already taken")
            return
        tail = _Work(
            frames=w.frames[cut:],
            ys=w.ys[cut:],
            xs=w.xs[cut:],
            gaps=w.gaps[cut:],
            det_ids=w.det_ids[cut:],
            measurements={key: values[cut:] for key, values in w.measurements.items()},
            point_sources=w.point_sources[cut:],
            invalidated_measurements=w.invalidated_measurements[cut:],
            segments=list(w.segments),
        )
        del w.frames[cut:]
        del w.ys[cut:]
        del w.xs[cut:]
        del w.gaps[cut:]
        del w.det_ids[cut:]
        for values in w.measurements.values():
            del values[cut:]
        del w.point_sources[cut:]
        del w.invalidated_measurements[cut:]
        tracks[new_id] = tail
        state.geometry_touched.update((tid, new_id))
        if tid in created:
            created.add(new_id)
        # Neither half is the trajectory anybody affirmed, so a prior
        # "verified" carries over to neither.
        inherited = (
            STATUS_REJECTED
            if status.get(tid) == STATUS_REJECTED
            else STATUS_UNREVIEWED
        )
        status[tid] = inherited
        status[new_id] = inherited
        if inherited == STATUS_REJECTED and tid in verdict_author:
            verdict_author[new_id] = verdict_author[tid]
        if inherited == STATUS_REJECTED and tid in state.person_rejection_merged:
            state.person_rejection_merged.add(new_id)
        elif inherited != STATUS_REJECTED:
            verdict_author.pop(tid, None)
        proposed.discard(tid)
        if by == AUTHOR_ASSISTANT or tid in changed:
            changed.update((tid, new_id))
        return

    if kind == "merge_tracks":
        from_id = int(op["from_track_id"])
        into = need(tid)
        if into is None:
            return
        src = tracks.get(from_id)
        if src is None:
            problems.append(
                f"merge_tracks: track {from_id} does not exist at this point in the log"
            )
            return
        if from_id == tid:
            problems.append(f"merge_tracks: cannot merge track {tid} into itself")
            return
        clash = set(into.frames) & set(src.frames)
        if clash:
            problems.append(
                f"merge_tracks: tracks {tid} and {from_id} both have a point at frame "
                f"{min(clash)}; a track cannot be in two places at once"
            )
            return
        into_status = status.get(tid, STATUS_UNREVIEWED)
        from_status = status.get(from_id, STATUS_UNREVIEWED)
        rejected_by = [
            verdict_author.get(track_id)
            for track_id, track_status in ((tid, into_status), (from_id, from_status))
            if track_status == STATUS_REJECTED
        ]
        holds_person_rejection = any(
            track_status == STATUS_REJECTED
            and (
                verdict_author.get(track_id) != AUTHOR_ASSISTANT
                or track_id in state.person_rejection_merged
            )
            for track_id, track_status in ((tid, into_status), (from_id, from_status))
        )
        inherited_change = tid in changed or from_id in changed
        rows = [(frame, into, i) for i, frame in enumerate(into.frames)]
        rows += [(frame, src, i) for i, frame in enumerate(src.frames)]
        rows.sort(key=lambda row: row[0])
        measurement_columns = tuple(
            column
            for column in COMET_MEASUREMENT_COLUMNS
            if column in into.measurements or column in src.measurements
        )
        into.frames = [row[0] for row in rows]
        into.ys = [row[1].ys[row[2]] for row in rows]
        into.xs = [row[1].xs[row[2]] for row in rows]
        into.gaps = [row[1].gaps[row[2]] for row in rows]
        into.det_ids = [row[1].det_ids[row[2]] for row in rows]
        into.measurements = {
            column: [
                row[1].measurements.get(column, [np.nan] * len(row[1].frames))[row[2]]
                for row in rows
            ]
            for column in measurement_columns
        }
        into.point_sources = [row[1].point_sources[row[2]] for row in rows]
        into.invalidated_measurements = [
            row[1].invalidated_measurements[row[2]] for row in rows
        ]
        into.segments = list(into.segments) + list(src.segments)
        del tracks[from_id]
        state.geometry_touched.update((tid, from_id))
        # The union has a tracker proposal behind it unless both inputs were
        # created in curation.
        if from_id not in created:
            created.discard(tid)
        created.discard(from_id)
        status.pop(from_id, None)
        # A merge creates one trajectory containing both curators' inputs. A
        # prior verification cannot survive that geometry change, but an
        # explicit rejection of either input applies to points that remain in
        # the union. Letting rejection disappear merely because its id was the
        # consumed ``from_track_id`` would silently reverse a human decision.
        status[tid] = (
            STATUS_REJECTED
            if STATUS_REJECTED in (into_status, from_status)
            else STATUS_UNREVIEWED
        )
        verdict_author.pop(from_id, None)
        if status[tid] != STATUS_REJECTED:
            verdict_author.pop(tid, None)
        elif AUTHOR_ASSISTANT in rejected_by or (
            # An assistant merge of a rejected and an unrejected track rejects
            # points no person rejected.
            by == AUTHOR_ASSISTANT and len(rejected_by) < 2
        ):
            verdict_author[tid] = AUTHOR_ASSISTANT
        elif AUTHOR_HUMAN in rejected_by:
            verdict_author[tid] = AUTHOR_HUMAN
        else:
            verdict_author.pop(tid, None)
        state.person_rejection_merged.discard(from_id)
        if verdict_author.get(tid) == AUTHOR_ASSISTANT and holds_person_rejection:
            state.person_rejection_merged.add(tid)
        else:
            state.person_rejection_merged.discard(tid)
        proposed.discard(tid)
        proposed.discard(from_id)
        changed.discard(from_id)
        if by == AUTHOR_ASSISTANT or inherited_change:
            changed.add(tid)
        return

    if kind == "delete_point":
        w = need(tid)
        if w is None:
            return
        i = w.index_of(int(op["frame"]))
        if i < 0:
            problems.append(
                f"delete_point: track {tid} has no point at frame {op['frame']}"
            )
            return
        for seq in (
            w.frames,
            w.ys,
            w.xs,
            w.gaps,
            w.det_ids,
            w.point_sources,
            w.invalidated_measurements,
        ):
            del seq[i]
        for values in w.measurements.values():
            del values[i]
        # Deleting a point is a geometry edit even when it removes the final
        # point and therefore the whole working track.  Record this before the
        # early return so apply_curation withholds phase-derived values from
        # the source result in that case as it does for every other deletion.
        state.geometry_touched.add(tid)
        if not w.frames:
            del tracks[tid]
            status.pop(tid, None)
            verdict_author.pop(tid, None)
            proposed.discard(tid)
            changed.discard(tid)
            created.discard(tid)
            return
        invalidate_verification(tid)
        geometry_changed(tid)
        return

    if kind == "add_point":
        w = need(tid)
        if w is None:
            return
        frame = int(op["frame"])
        if w.index_of(frame) >= 0:
            problems.append(
                f"add_point: track {tid} already has a point at frame {frame}"
            )
            return
        at = w.insertion_index(frame)
        w.frames.insert(at, frame)
        w.ys.insert(at, float(op["y_px"]))
        w.xs.insert(at, float(op["x_px"]))
        # A hand-placed point is not a detection, so it carries no det_id and
        # therefore no photometry. Marking it a gap point would be a different
        # and false claim: gap means "the linker interpolated this".
        w.gaps.insert(at, False)
        w.det_ids.insert(at, -1)
        invalidated = tuple(w.measurements)
        for values in w.measurements.values():
            values.insert(at, np.nan)
        point_source = op.get("point_source")
        if point_source not in _POINT_SOURCES:
            point_source = (
                "manual_snapped_to_display_pixels"
                if op.get("snapped") is True
                else "manual_raw"
            )
        w.point_sources.insert(at, str(point_source))
        w.invalidated_measurements.insert(at, invalidated)
        invalidate_verification(tid)
        geometry_changed(tid)
        state.geometry_touched.add(tid)
        return

    if kind == "move_point":
        w = need(tid)
        if w is None:
            return
        i = w.index_of(int(op["frame"]))
        if i < 0:
            problems.append(
                f"move_point: track {tid} has no point at frame {op['frame']}"
            )
            return
        w.ys[i] = float(op["y_px"])
        w.xs[i] = float(op["x_px"])
        # Once a human moves a point, the stored coordinate is no longer either
        # the detector observation named by ``det_id`` or a linker interpolation.
        # The v1 point contract spells a manual observation as ``det_id=-1,
        # gap=false``; whether it was image-snapped or placed raw remains in the
        # immutable curation operation.  Keeping ``gap=true`` here would call a
        # reviewed coordinate invented interpolation, and keeping the detector id
        # would join unrelated photometry onto the new location.
        w.gaps[i] = False
        w.det_ids[i] = -1
        invalidated = tuple(w.measurements)
        for values in w.measurements.values():
            values[i] = np.nan
        point_source = op.get("point_source")
        if point_source not in _POINT_SOURCES:
            point_source = "manual_raw"
        w.point_sources[i] = str(point_source)
        w.invalidated_measurements[i] = invalidated
        invalidate_verification(tid)
        geometry_changed(tid)
        state.geometry_touched.add(tid)
        return

    if kind == "new_track":
        if tid in tracks:
            problems.append(f"new_track: track id {tid} is already taken")
            return
        # The point is placed the way add_point places one: no detection, so
        # no det_id and no photometry, and not a linker gap.
        point_source = op.get("point_source")
        if point_source not in _POINT_SOURCES:
            point_source = (
                "manual_snapped_to_display_pixels"
                if op.get("snapped") is True
                else "manual_raw"
            )
        columns = state.measurement_columns
        tracks[tid] = _Work(
            frames=[int(op["frame"])],
            ys=[float(op["y_px"])],
            xs=[float(op["x_px"])],
            gaps=[False],
            det_ids=[-1],
            measurements={column: [np.nan] for column in columns},
            point_sources=[str(point_source)],
            invalidated_measurements=[tuple(columns)],
            segments=[],
        )
        state.geometry_touched.add(tid)
        created.add(tid)
        # Nobody has judged the new track. Made by an assistant, it waits for a
        # person like any other track an assistant changed.
        status.pop(tid, None)
        verdict_author.pop(tid, None)
        proposed.discard(tid)
        changed.discard(tid)
        if by == AUTHOR_ASSISTANT:
            changed.add(tid)
        return

    problems.append(f'unknown operation "{kind}" was skipped')


def replay(
    result: Result,
    curation: dict[str, Any],
    *,
    check_source: bool = True,
) -> CurationState:
    """Replay a curation log onto ``result`` and return the working state.

    Pure and deterministic: the same result and the same log always give the
    same state, which is what lets a curated dataset be regenerated from the
    two files it was derived from rather than stored.
    """
    validate_curation(curation)
    if check_source:
        source_result = curation.get("source_result")
        if isinstance(source_result, dict):
            mismatches: list[str] = []
            declared_result_id = source_result.get("result_id")
            actual_result_id, compatible_result_ids = _result_identity_candidates(
                result
            )
            if (
                declared_result_id is not None
                and declared_result_id not in compatible_result_ids
            ):
                mismatches.append(
                    f"result_id is {declared_result_id!r} in the log and "
                    f"{actual_result_id!r} for the result content"
                )
            declared_generated_at = source_result.get("generated_at")
            if declared_result_id is None and declared_generated_at is not None and (
                result.generated_at is None
                or declared_generated_at != result.generated_at
            ):
                mismatches.append(
                    f"generated_at is {declared_generated_at!r} in the log and "
                    f"{result.generated_at!r} in the result"
                )
            declared_sha = source_result.get("sha256")
            if declared_sha is not None and (
                result.source.sha256 is None or declared_sha != result.source.sha256
            ):
                mismatches.append(
                    f"source sha256 is {declared_sha!r} in the log and "
                    f"{result.source.sha256!r} in the result"
                )
            declared_n_tracks = source_result.get("n_tracks")
            if (
                declared_n_tracks is not None
                and (
                    isinstance(declared_n_tracks, bool)
                    or not isinstance(declared_n_tracks, numbers.Integral)
                    or int(declared_n_tracks) != result.n_tracks
                )
            ):
                mismatches.append(
                    f"n_tracks is {declared_n_tracks!r} in the log and "
                    f"{result.n_tracks} in the result"
                )
            if mismatches:
                raise ValueError(
                    "curation.source_result does not match the tracking result: "
                    + "; ".join(mismatches)
                    + ". Replay is refused because applying edits to a different "
                    "run can silently edit unrelated tracks with the same numeric ids."
                )
    state = _base_state(result)
    for op in curation.get("operations") or []:
        _apply_op(state, dict(op))
    return state


# --------------------------------------------------------------------------
# documents
# --------------------------------------------------------------------------


def new_curation(
    result: Optional[Result] = None,
    curator: Optional[str] = None,
    *,
    created_at: Optional[str] = None,
) -> dict[str, Any]:
    """An empty ``mtrack.curation.v1`` document for ``result``.

    The top-level keys and their order match the document the viewer writes,
    including ``mtrack_version``, which the connector's save validator
    requires. ``created_at`` defaults to now; pass a fixed UTC timestamp to make
    the document byte-reproducible.

    ``track_status`` starts with the verdicts ``result`` already carries, as
    the viewer's does: a curated result reopened for another pass replays
    those verdicts, and strict replay requires the map to state them.
    """
    from . import __version__  # noqa: PLC0415 - the package imports lazily

    src = result.source if result is not None else SourceMeta()
    n_tracks = 0
    track_status: dict[str, str] = {}
    if result is not None and not result.points.empty:
        n_tracks = int(result.points["track_id"].nunique())
        track_status = {
            str(tid): value
            for tid, value in sorted(_base_state(result).status.items())
            if value != STATUS_UNREVIEWED
        }
    return {
        "schema": SCHEMA_CURATION,
        "mtrack_version": __version__,
        "created_at": _utc_now() if created_at is None else _checked_timestamp(created_at),
        "curator": curator,
        "source_result": {
            "filename": src.filename,
            "sha256": src.sha256,
            "result_id": result_identity(result) if result is not None else None,
            "generated_at": result.generated_at if result is not None else None,
            "n_tracks": n_tracks,
        },
        "operations": [],
        "track_status": track_status,
        "summary": {},
    }


def validate_curation(curation: Any) -> None:
    """Reject unknown versions, operations and field types before replay. Integer fields
    must describe exact integers because ``int(1.7)`` and ``int(True)`` both return 1.
    Coordinates must be finite. Replay handles out-of-range values and records
    problems such as ``track -1 does not exist``.
    """
    if not isinstance(curation, dict):
        raise ValueError(
            f"a curation document must be a JSON object; got {type(curation).__name__}"
        )
    schema = curation.get("schema")
    if not isinstance(schema, str) or not schema.startswith("mtrack.curation."):
        raise ValueError(
            "not an mtrack curation document: its schema is "
            f"{describe_document_schema(curation)}"
        )
    if schema != SCHEMA_CURATION:
        raise ValueError(
            f"unsupported curation schema {describe_schema_value(schema)}: this build reads "
            f"{SCHEMA_CURATION} only. Refusing to guess at an unknown version."
        )
    ops = curation.get("operations")
    if ops is None:
        ops = []
    if not isinstance(ops, list):
        raise ValueError("curation.operations must be a list")
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"curation.operations[{i}] is not an object")
        kind = op.get("op")
        if kind not in CURATION_OPS:
            raise ValueError(
                f"curation.operations[{i}] has unknown op {kind!r}. Known ops: "
                f"{', '.join(CURATION_OPS)}"
            )
        if kind == "new_track":
            if "track_id" in op:
                raise ValueError(
                    f"curation.operations[{i}] (new_track) has a track_id. A "
                    "new_track names the track it creates in new_track_id; a "
                    "second id would leave the log ambiguous about which track "
                    "it made."
                )
        elif "track_id" not in op:
            raise ValueError(f"curation.operations[{i}] ({kind}) has no track_id")
        for key in _REQUIRED_FIELDS.get(kind, ()):
            if op.get(key) is None:
                raise ValueError(
                    f"curation.operations[{i}] ({kind}) is missing required field {key!r}"
                )
        id_fields = () if kind == "new_track" else ("track_id",)
        for key in id_fields + _INTEGER_FIELDS.get(kind, ()):
            if _as_int(op.get(key)) is None:
                raise ValueError(
                    f"curation.operations[{i}] ({kind}) has {key}={op.get(key)!r}, "
                    "which is not a whole number. Replay reads it with int(), "
                    "which would either raise far from this operation or, worse, "
                    "quietly succeed and mean something else: int(1.7) and "
                    "int(True) are both 1, so this log would edit a track it "
                    "does not name."
                )
        for key in _COORDINATE_FIELDS.get(kind, ()):
            if key in op and _as_coordinate(op[key]) is None:
                raise ValueError(
                    f"curation.operations[{i}] ({kind}) has {key}={op[key]!r}, "
                    "which is not a finite pixel coordinate. Replay reads it with "
                    "float(): a bool or a string is a position no curator "
                    "clicked, and NaN or inf raises nowhere at all — it becomes a "
                    "curated point at an undefined position and every statistic "
                    "derived from that track inherits it."
                )
        if "point_source" in op and op["point_source"] not in _POINT_SOURCES:
            raise ValueError(
                f"curation.operations[{i}] ({kind}) has unknown point_source "
                f"{op['point_source']!r}; expected one of "
                f"{', '.join(sorted(_POINT_SOURCES))}"
            )
        if "author" in op:
            problem = _author_problem(op["author"])
            if problem is not None:
                raise ValueError(
                    f"curation.operations[{i}] ({kind}): {problem}. Replay reads "
                    "the author to decide whether a verdict counts as human "
                    "review, so an author it cannot read is refused rather than "
                    "guessed."
                )
        if "selection" in op:
            problem = _selection_problem(op["selection"])
            if problem is not None:
                raise ValueError(f"curation.operations[{i}] ({kind}): {problem}")
        if "at" not in op:
            raise ValueError(
                f"curation.operations[{i}] ({kind}) has no 'at' timestamp. Every "
                "operation must be dateable or the log is not an audit trail."
            )
    status = curation.get("track_status")
    if status is not None and not isinstance(status, dict):
        raise ValueError("curation.track_status must be an object")
    if isinstance(status, dict):
        for key, value in status.items():
            if _as_track_key(key) is None:
                raise ValueError(
                    f"curation.track_status has key {key!r}, which does not name a "
                    "track. apply_curation reads these with int() to cross-check "
                    "the map against the verdicts the operations produce; a key it "
                    "cannot read turns that check into an error that never "
                    "mentions the map."
                )
            if value not in (STATUS_VERIFIED, STATUS_REJECTED, STATUS_UNREVIEWED):
                raise ValueError(
                    f"curation.track_status[{key!r}] is {value!r}; expected one of "
                    f"{STATUS_UNREVIEWED}, {STATUS_VERIFIED}, {STATUS_REJECTED}"
                )


def read_curation(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read and validate an ``mtrack.curation.v1`` document."""
    doc = _load_json_file(path, label="curation", reject_nonfinite=False)
    validate_curation(doc)
    return doc


def write_curation(
    curation: dict[str, Any], path: str | os.PathLike[str], indent: int = 1
) -> Path:
    """Write an ``mtrack.curation.v1`` document."""
    validate_curation(curation)
    text = json.dumps(
        curation, indent=indent, allow_nan=False, sort_keys=False
    ) + "\n"
    return _atomic_write_bytes(path, text.encode("utf-8"))


# --------------------------------------------------------------------------
# applying
# --------------------------------------------------------------------------


def _points_frame(
    state: CurationState,
    measurement_columns: tuple[str, ...] = (),
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for tid in sorted(state.tracks):
        w = state.tracks[tid]
        for i, (f, y, x, g, d) in enumerate(
            zip(w.frames, w.ys, w.xs, w.gaps, w.det_ids, strict=True)
        ):
            row = {
                "track_id": tid,
                "frame": int(f),
                "y_px": float(y),
                "x_px": float(x),
                "det_id": int(d),
                "gap": bool(g),
            }
            for column in measurement_columns:
                values = w.measurements.get(column)
                row[column] = values[i] if values is not None else np.nan
            rows.append(row)
    if not rows:
        return empty_frame(tuple(POINT_COLUMNS) + tuple(measurement_columns))
    out = pd.DataFrame(
        rows,
        columns=list(POINT_COLUMNS) + list(measurement_columns),
    )
    for col in ("track_id", "frame", "det_id"):
        out[col] = out[col].astype("int64")
    out["gap"] = out["gap"].astype(bool)
    for column in measurement_columns:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    return out


def _point_provenance(state: CurationState) -> list[dict[str, Any]]:
    """Structured provenance for points whose coordinates came from curation."""
    records: list[dict[str, Any]] = []
    for tid in sorted(state.tracks):
        work = state.tracks[tid]
        for i, source in enumerate(work.point_sources):
            if source is None:
                continue
            records.append(
                {
                    "track_id": int(tid),
                    "frame": int(work.frames[i]),
                    "point_source": source,
                    "invalidated_measurements": list(
                        work.invalidated_measurements[i]
                    ),
                    "source_resolution_groundtruth_eligible": (
                        source == "manual_snapped_to_source_pixels"
                    ),
                }
            )
    return records


def _statistics_frame(
    result: Result,
    points: pd.DataFrame,
    state: CurationState,
) -> pd.DataFrame:
    """Preserve untouched source statistics; recompute geometry-touched rows.

    A verdict changes population membership, not the trajectory estimator.  In
    particular, verifying a legacy or imported result must not silently migrate
    its statistics to the current code.  Geometry-touched tracks are the
    opposite case: their source row is stale and is recomputed from their new
    coordinates.
    """
    from .link import track_statistics  # noqa: PLC0415 - keeps import cost lazy

    final_ids = set(state.tracks)
    source = result.track_stats.copy(deep=True)
    source_ids = (
        set(int(value) for value in source["track_id"].to_numpy())
        if not source.empty and "track_id" in source
        else set()
    )
    preserve_ids = final_ids & source_ids - state.geometry_touched
    recompute_ids = final_ids - preserve_ids

    pieces: list[pd.DataFrame] = []
    if preserve_ids:
        pieces.append(source[source["track_id"].isin(preserve_ids)].copy())
    if recompute_ids:
        recomputed_points = points[points["track_id"].isin(recompute_ids)]
        pieces.append(track_statistics(recomputed_points, result.calib))
    if not pieces:
        return track_statistics(points.iloc[0:0], result.calib)

    stats = pd.concat(pieces, ignore_index=True, sort=False)
    stats = stats[stats["track_id"].isin(final_ids)].copy()
    stats = stats.sort_values("track_id", kind="stable").reset_index(drop=True)
    stats["status"] = [
        state.status_of(int(track_id))
        for track_id in stats["track_id"].to_numpy()
    ]
    return stats


def _copy_segments(segments: Optional[pd.DataFrame]) -> pd.DataFrame:
    """Copy a segment table without losing its dynamics metadata."""
    if segments is None:
        return empty_frame(SEGMENT_COLUMNS)
    out = segments.copy(deep=True)
    out.attrs = dict(getattr(segments, "attrs", {}) or {})
    return out


def _resegment_curated(
    result: Result,
    points: pd.DataFrame,
    changed_ids: set[int],
    recorded: dict[str, Any],
) -> pd.DataFrame:
    """Replay recorded dynamics, replacing only geometry-changed segment rows.

    The pooled diagnostic counters have no per-track decomposition on disk.
    Replay the population for those counters, but keep every untouched stored
    fit. Freeze the realised noise: estimating it again from a changed
    population would silently change the estimator for the untouched tracks.
    """
    from .dynamics import segment_tracks  # noqa: PLC0415

    keys = (
        "method", "comet_mode", "coordinate_source", "projection", "orient",
        "growth_direction_yx", "pause_speed_um_min", "n_sigma_pause",
        "min_displacement_um", "min_segment_frames", "min_track_frames",
        "max_internal_gap_frames", "penalty_scale", "max_segments",
        "smooth_window_frames", "merge_slope_tol_um_min", "noise_sigma_um",
        "exclude_gap_points", "refine_breakpoints",
    )
    missing = [key for key in keys if key not in recorded]
    if missing:
        raise ValueError("the result lacks recorded dynamics settings: " + ", ".join(missing))
    noise = recorded["noise_sigma_um"]
    if (
        isinstance(noise, bool)
        or not isinstance(noise, numbers.Real)
        or not math.isfinite(float(noise))
        or noise <= 0
    ):
        raise ValueError("the result lacks a finite positive recorded noise_sigma_um")
    settings = {key: recorded[key] for key in keys}
    # Resolve 'auto' as the original run did. A manual coordinate cannot acquire
    # a detector-derived tip by silently falling back to its centroid.
    source = recorded.get("coordinate_source_used")
    if source not in {"centroid", "tip"}:
        raise ValueError("the result lacks a recorded coordinate_source_used")
    if source == "tip":
        tip_columns = ["tip_y_px", "tip_x_px"]
        manually_placed = points["det_id"].eq(-1) & ~points["gap"].astype(bool)
        if not set(tip_columns) <= set(points.columns) or not np.isfinite(
            points.loc[
                points["track_id"].isin(changed_ids) & manually_placed, tip_columns
            ].to_numpy(dtype=float)
        ).all():
            raise ValueError("edited points lack the tip coordinates used by the original fit")
    settings["coordinate_source"] = source
    replayed = segment_tracks(points, result.calib, **settings)
    metadata = dict(replayed.attrs["mtrack_dynamics"])
    # Supplying a saved trajectory estimate does not turn it into independent
    # localisation evidence for reversal screening.
    metadata["noise_sigma_source"] = recorded.get("noise_sigma_source")
    for key in ("marker_mode_source", "orientation_source"):
        if key in recorded:
            metadata[key] = recorded[key]
    metadata["coordinate_source"] = recorded["coordinate_source"]
    stored = _copy_segments(result.segments)
    stored = stored[
        stored["track_id"].isin(points["track_id"].unique())
        & ~stored["track_id"].isin(changed_ids)
    ].copy()
    edited = replayed[replayed["track_id"].isin(changed_ids)].copy()
    # Avoid dtype coercion by concatenating only nonempty tables.
    pieces = [table for table in (stored, edited) if not table.empty]
    segments = pd.concat(pieces, ignore_index=True, sort=False) if pieces else replayed.iloc[0:0].copy()
    segments = segments.sort_values(["track_id", "segment_index"], kind="stable").reset_index(drop=True)
    segments.attrs = {"mtrack_dynamics": metadata}
    return segments


def _changed_dynamics_tracks(
    result: Result, points: pd.DataFrame, candidates: set[int]
) -> set[int]:
    """Compare final observations, so a split followed by its inverse is a no-op."""
    columns = list(POINT_COLUMNS[1:])
    columns.extend(column for column in COMET_MEASUREMENT_COLUMNS if column in result.points)
    changed: set[int] = set()
    for tid in candidates:
        before = result.points.loc[result.points["track_id"] == tid].sort_values("frame")
        after = points.loc[points["track_id"] == tid].sort_values("frame")
        if not np.array_equal(
            before[columns].to_numpy(dtype=float),
            after[columns].to_numpy(dtype=float), equal_nan=True,
        ):
            changed.add(tid)
    return changed


def _scope_tables(
    points: pd.DataFrame,
    stats: pd.DataFrame,
    segments: pd.DataFrame,
    *,
    statuses: frozenset[str],
    source_track_ids: set[int],
    dynamics_params: dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return table copies for one explicit curation verdict scope.

    The public result keeps every proposal for audit.  Scientific aggregates do
    not: their population is selected here from the status carried beside each
    track statistic, and segment metadata is copied explicitly because pandas
    may otherwise drop the modality and fitting convention at a table seam.
    """
    if stats.empty or "status" not in stats:
        ids: set[int] = set()
    else:
        ids = {
            int(tid)
            for tid, status in zip(
                stats["track_id"].to_numpy(),
                stats["status"].astype(str).to_numpy(),
                strict=True,
            )
            if status in statuses
        }
    scoped_points = points[points["track_id"].isin(ids)].copy()
    scoped_stats = stats[stats["track_id"].isin(ids)].copy()
    scoped_segments = segments[segments["track_id"].isin(ids)].copy()
    attrs = dict(getattr(segments, "attrs", {}) or {})
    metadata = dict(attrs.get("mtrack_dynamics", {}) or dynamics_params)
    if ids != source_track_ids and metadata:
        # These counters were pooled across the source result.  The segment rows
        # can be filtered by track id; global gap/threshold diagnostics cannot. A
        # filtered scientific population must not inherit counts that may have
        # come solely from a rejected proposal.
        for key in (
            "n_backward_gaps",
            "n_forward_gaps",
            "pause_threshold_median_um_min",
            "pause_threshold_from_significance_fraction",
        ):
            if key in metadata:
                metadata[key] = None
        # The retained slopes were fitted with this noise parameter. Keep it
        # for reversal screening of those unchanged fits, even when it was
        # originally estimated from the larger population.
        metadata["n_tracks_segmented"] = (
            int(scoped_segments["track_id"].nunique())
            if not scoped_segments.empty
            else 0
        )
        metadata["n_backward_segments"] = (
            int(scoped_segments["backward"].astype(bool).sum())
            if "backward" in scoped_segments
            else 0
        )
    if metadata:
        attrs["mtrack_dynamics"] = metadata
    scoped_segments.attrs = attrs
    return scoped_points, scoped_stats, scoped_segments


def _scope_counts(
    points: pd.DataFrame,
    stats: pd.DataFrame,
    segments: pd.DataFrame,
) -> dict[str, int]:
    """The population counts that make a curated aggregate interpretable."""
    return {
        "n_tracks": (
            int(points["track_id"].nunique()) if not points.empty else 0
        ),
        "n_tracks_analysed": int(len(stats)),
        "n_points": int(len(points)),
        "n_segments": int(len(segments)),
    }


def _withhold_stale_dynamics(summary: dict[str, Any], reason: str) -> None:
    """Remove phase claims after geometry changes without deleting audit rows."""
    for key in (
        "growth_rate_um_min",
        "shrink_rate_um_min",
        "catastrophe_freq_per_min",
        "catastrophe_freq_per_um",
        "rescue_freq_per_min",
        "transition_counts",
        "percent_time",
        "dynamicity_um_min",
    ):
        summary[key] = None
    summary["dynamics"] = {
        "status": "stale_after_geometry_curation",
        "reason": reason,
        "n_segments": 0,
    }


def _recorded_link_max_gap(params: Any) -> Optional[int]:
    """``params["link"]["max_gap_frames"]`` as a non-negative int, else ``None``.

    ``None`` lets :func:`mtrack.dynamics.compute_summary` fall back to the
    segmentation's recorded internal-gap bound, which is what a document
    written without the linker's settings can still supply.
    """
    link = (params or {}).get("link") if isinstance(params, dict) else None
    raw = link.get("max_gap_frames") if isinstance(link, dict) else None
    if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
        return None
    value = float(raw)
    if not math.isfinite(value) or value < 0 or value != int(value):
        return None
    return int(value)


def _aggregate_summary(
    result: Result,
    points: pd.DataFrame,
    stats: pd.DataFrame,
    segments: pd.DataFrame,
) -> dict[str, Any]:
    """Recompute every scientific summary field the curated tables determine."""
    prior = result.summary if isinstance(result.summary, dict) else {}
    prior_dynamics = prior.get("dynamics")
    if not isinstance(prior_dynamics, dict):
        prior_dynamics = {}
    attrs = dict(
        getattr(segments, "attrs", {}).get("mtrack_dynamics", {}) or {}
    )

    link_params = result.params.get("link", {})
    min_track_length = (
        link_params.get("min_track_length_frames")
        if isinstance(link_params, dict)
        else None
    )
    if min_track_length is None:
        min_track_length = prior.get("min_track_length_frames")

    # Detections are not changed by track curation. Count the retained table
    # when it is present; if an imported Result omitted that optional table, a
    # historical count cannot be reconstructed and must become null, not stale.
    #
    # An empty table is two different states, and `detections_present` is the
    # field that tells them apart -- asking `prior` instead reports a measured
    # zero as "unknown" whenever the imported summary carried no count of its
    # own, which is every programmatically built or third-party v1 document.
    n_detections: Optional[int]
    if result.detections is not None and len(result.detections):
        n_detections = int(len(result.detections))
    elif result.detections_present:
        n_detections = 0
    elif prior.get("n_detections") == 0:
        n_detections = 0
    else:
        n_detections = None

    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, dt_status = _calibration_axis_status(result.calib)
    known = {"metadata", "user", "provided"}
    if px_status not in known or dt_status not in known:
        # Curation changes geometry, so pre-curation physical summaries are
        # stale. With incomplete calibration they also cannot be recomputed
        # honestly. Preserve extension keys as null and publish counts only.
        summary = {key: None for key in prior}
        summary.update(
            {
                "n_detections": n_detections,
                "n_tracks": (
                    int(points["track_id"].nunique()) if len(points) else 0
                ),
                "n_tracks_analysed": int(len(stats)) if len(stats) else 0,
                "min_track_length_frames": (
                    int(min_track_length)
                    if min_track_length is not None
                    else None
                ),
                "median_path_speed_um_min": None,
                "median_speed_um_min": None,
                "mean_track_duration_s": (
                    float(
                        pd.to_numeric(
                            stats["duration_s"], errors="coerce"
                        ).dropna().mean()
                    )
                    if dt_status in known
                    and len(stats)
                    and "duration_s" in stats
                    else None
                ),
                "growth_rate_um_min": None,
                "shrink_rate_um_min": None,
                "catastrophe_freq_per_min": None,
                "catastrophe_freq_per_um": None,
                "rescue_freq_per_min": None,
                "percent_time": None,
                "dynamicity_um_min": None,
                "dynamics": {
                    "status": "skipped",
                    "reason": (
                        "curated dynamics were not recomputed because pixel size "
                        "and frame interval are not both calibrated"
                    ),
                },
            }
        )
        return summary

    from .dynamics import compute_summary  # noqa: PLC0415 - keeps import cost lazy

    summary = compute_summary(
        points,
        stats,
        segments,
        result.calib,
        comet_mode=bool(
            attrs.get(
                "comet_mode",
                prior_dynamics.get("comet_mode", False),
            )
        ),
        n_frames=result.source.n_frames or None,
        # See the note at the cli.py call site: omitting this silently turns
        # every field-edge exit into a catastrophe. Recuration has no Movie in
        # hand, so the frame size comes from the recorded source metadata.
        shape_yx=(
            (int(result.source.height_px), int(result.source.width_px))
            if result.source.height_px and result.source.width_px
            else None
        ),
        min_track_length_frames=(
            int(min_track_length) if min_track_length is not None else None
        ),
        n_detections=n_detections,
        strict_transitions=bool(
            prior_dynamics.get("strict_transitions", True)
        ),
        bridge_pauses=bool(prior_dynamics.get("bridge_pauses", True)),
        # This calibration is for the uncurated tracker configuration. Manual
        # geometry changes invalidate applying it to the curated trajectories.
        calibration_ratio=None,
        # A region-restricted run must keep its region: without it every comet
        # that left the region is recounted as a catastrophe.
        analysis_region=(result.params or {}).get("roi"),
        # The movie-end window is the linker's gap limit, as at the cli.py
        # call site, so a curated result censors the same endings.
        max_gap_frames=_recorded_link_max_gap(result.params),
    )
    if n_detections is None:
        summary["n_detections"] = None

    # Unknown extension fields cannot be derived by the canonical function.
    # Keep their keys for consumers but null their values instead of copying a
    # plausible-looking number from the pre-curation run.
    for key in prior:
        summary.setdefault(key, None)
    return summary


def curation_summary(curation: dict[str, Any]) -> dict[str, Any]:
    """Counts for the QC block, derived from the operations themselves.

    Derived, never read from ``curation.summary`` — a summary that disagreed
    with the log it summarises would be the exact failure the log exists to
    prevent, and trusting the stored copy would hide it.
    """
    validate_curation(curation)
    ops = curation.get("operations") or []
    counts = {
        "n_operations": len(ops),
        "n_operations_undone": int(
            (curation.get("summary") or {}).get("n_operations_undone", 0) or 0
        ),
        "n_points_added": 0,
        "n_points_added_snapped": 0,
        "n_points_added_raw": 0,
        "n_points_moved": 0,
        "n_points_deleted": 0,
        "n_splits": 0,
        "n_merges": 0,
        "n_tracks_created": 0,
    }
    moves: list[float] = []
    for op in ops:
        kind = op.get("op")
        if kind == "new_track":
            # Its one point is counted here, not in n_points_added.
            counts["n_tracks_created"] += 1
        elif kind == "add_point":
            counts["n_points_added"] += 1
            if op.get("snapped"):
                counts["n_points_added_snapped"] += 1
            else:
                counts["n_points_added_raw"] += 1
        elif kind == "move_point":
            counts["n_points_moved"] += 1
            dy = float(op["y_px"]) - float(op.get("from_y_px", op["y_px"]))
            dx = float(op["x_px"]) - float(op.get("from_x_px", op["x_px"]))
            moves.append(math.hypot(dy, dx))
        elif kind == "delete_point":
            counts["n_points_deleted"] += 1
        elif kind == "split_track":
            counts["n_splits"] += 1
        elif kind == "merge_tracks":
            counts["n_merges"] += 1
    n_assistant = sum(1 for op in ops if _op_author_kind(op) == AUTHOR_ASSISTANT)
    counts["n_operations_human"] = len(ops) - n_assistant
    counts["n_operations_assistant"] = n_assistant

    # How far a human actually moved things. This is the number a reviewer
    # wants and the reason before/after coordinates are in the log at all: a
    # median of 0.3 px is refinement, a median of 8 px is re-drawing the data.
    if moves:
        arr = np.asarray(moves, dtype=float)
        counts["point_move_px_median"] = float(np.median(arr))
        counts["point_move_px_max"] = float(arr.max())
    else:
        counts["point_move_px_median"] = None
        counts["point_move_px_max"] = None

    status = curation.get("track_status") or {}
    counts["n_verified"] = sum(1 for v in status.values() if v == STATUS_VERIFIED)
    counts["n_rejected"] = sum(1 for v in status.values() if v == STATUS_REJECTED)
    counts["source_resolution_groundtruth_eligible"] = not any(
        op.get("op") in _PLACING_OPS
        and op.get("point_source") != "manual_snapped_to_source_pixels"
        for op in ops
    )
    counts["curator"] = curation.get("curator")
    counts["created_at"] = curation.get("created_at")
    return counts


def _require_matching_source(result: Result, curation: dict[str, Any]) -> None:
    """Refuse a log that cannot prove it was written against ``result``."""
    source_result = curation.get("source_result")
    if not isinstance(source_result, dict):
        raise ValueError(
            "curation.source_result is missing, so this log cannot prove which "
            "tracking run it was written against."
        )
    declared_result_id = source_result.get("result_id")
    declared_sha = source_result.get("sha256")
    if not declared_result_id:
        raise ValueError(
            "curation.source_result has no result_id, so strict replay cannot "
            "match this log to the result's scientific content. Source SHA "
            "and generated_at do not identify a result: the SHA is shared by "
            "every analysis of a movie, and generated_at has one-second "
            "resolution. Pass strict=False only to inspect a legacy log."
        )
    mismatches: list[str] = []
    actual_result_id, compatible_result_ids = _result_identity_candidates(result)
    if declared_result_id not in compatible_result_ids:
        mismatches.append(
            f"result_id is {declared_result_id!r} in the log and "
            f"{actual_result_id!r} for the result content"
        )
    if declared_sha is not None:
        if result.source.sha256 is None:
            mismatches.append(
                f"source sha256 is {declared_sha!r} in the log but absent "
                "from the result"
            )
        elif declared_sha != result.source.sha256:
            mismatches.append(
                f"source sha256 is {declared_sha!r} in the log and "
                f"{result.source.sha256!r} in the result"
            )
    declared_n_tracks = source_result.get("n_tracks")
    actual_n_tracks = result.n_tracks
    if declared_n_tracks is not None and (
        isinstance(declared_n_tracks, bool)
        or not isinstance(declared_n_tracks, numbers.Integral)
        or int(declared_n_tracks) != actual_n_tracks
    ):
        mismatches.append(
            f"n_tracks is {declared_n_tracks!r} in the log and "
            f"{actual_n_tracks} in the result"
        )
    if mismatches:
        raise ValueError(
            "curation.source_result does not match the tracking result: "
            + "; ".join(mismatches)
            + ". Replay is refused because applying edits to a different run "
            "can silently edit unrelated tracks with the same numeric ids."
        )


def _require_consistent_status_map(
    curation: dict[str, Any], state: CurationState
) -> None:
    """Refuse a ``track_status`` map that disagrees with the replayed verdicts."""
    declared = {int(k): v for k, v in (curation.get("track_status") or {}).items()}
    actual = {
        tid: s for tid, s in state.status.items() if s != STATUS_UNREVIEWED
    }
    if declared == actual:
        return
    only_declared = {k: v for k, v in declared.items() if actual.get(k) != v}
    only_actual = {k: v for k, v in actual.items() if declared.get(k) != v}
    proposals = sorted(
        tid
        for tid, value in only_declared.items()
        if value == STATUS_VERIFIED and tid in state.assistant_proposed
    )
    explanation = ""
    if proposals:
        # The likeliest writer of this file is a viewer that replays an
        # assistant verify_track as a human verification.
        explanation = (
            f" Track(s) {proposals} were verified only by an assistant-authored "
            "verify_track, which proposes a verification and leaves the track "
            "unreviewed; a writer that ignores the operation's author records "
            "them as verified. A person must verify them."
        )
    raise ValueError(
        "curation.track_status does not match the verdicts its operations "
        "produce, so the log and the summary disagree about what a human "
        f"decided. Declared but not replayed: {only_declared or '{}'}; "
        f"replayed but not declared: {only_actual or '{}'}. The operations "
        "are the record; fix or regenerate the file rather than trusting "
        "the status map. Pass strict=False to inspect it anyway."
        + explanation
    )


def _authors(curation: dict[str, Any]) -> list[dict[str, Any]]:
    """Operation counts per author, with implicit authors named as the curator."""
    tally: dict[tuple[str, Optional[str]], int] = {}
    curator = curation.get("curator")
    for op in curation.get("operations") or []:
        author = op.get("author")
        key = (
            (str(author["kind"]), str(author["name"]))
            if isinstance(author, dict)
            else (AUTHOR_HUMAN, curator if isinstance(curator, str) else None)
        )
        tally[key] = tally.get(key, 0) + 1
    return [
        {"kind": kind, "name": name, "n_operations": n}
        for (kind, name), n in sorted(
            tally.items(), key=lambda item: (item[0][0], item[0][1] or "")
        )
    ]


def apply_curation(
    result: Result,
    curation: dict[str, Any],
    drop_rejected: bool = False,
    strict: bool = True,
) -> Result:
    """Replay a curation log onto ``result`` and return the curated result.

    Parameters
    ----------
    drop_rejected
        Remove rejected tracks entirely. Default ``False``: a rejected track
        stays in the result carrying ``status == "rejected"``, so downstream
        code can exclude it *and* a reviewer can still see what was thrown out.
        Deleting by default would make the rejection unauditable, which is the
        one thing this module exists to prevent.
    strict
        Require a matching content-derived ``source_result.result_id`` and
        cross-check the document's ``track_status`` map against the verdicts
        produced by its operations. Turn it off only to inspect a legacy or
        inconsistent file.

    Returns
    -------
    Result
        A new :class:`~mtrack.types.Result`. Per-track statistics are preserved
        for geometry-untouched tracks and recomputed only for tracks whose
        points changed. A verdict must not silently migrate a source result to
        today's estimator; a geometry edit must not keep numbers for a
        trajectory that no longer exists.

        ``track_stats`` gains a ``status`` column, and ``qc["curation"]``
        carries the summary. The ``human_curated`` flag is raised so that
        nothing downstream can quote these numbers without the provenance
        travelling with them.

        Rejected tracks remain in the point/statistic/segment tables for audit,
        but the top-level scientific summary and QC use the explicitly recorded
        ``non_rejected`` scope. Status-only operations preserve the source
        segment table exactly. Geometry edits rerun the recorded dynamics and
        replace only changed tracks' segments. Missing fitting settings or
        required point measurements leave phase quantities withheld.
    """
    validate_curation(curation)
    if strict:
        _require_matching_source(result, curation)

    state = replay(result, curation, check_source=False)

    status_map_problem: Optional[str] = None
    try:
        _require_consistent_status_map(curation, state)
    except ValueError as exc:
        if strict:
            raise
        status_map_problem = str(exc)
    # Verdict counts come from the replay, before rejected tracks are dropped.
    # The log's track_status map is a stored copy, and non-strict replay keeps
    # the replay where the two disagree.
    replayed_statuses = [state.status_of(tid) for tid in state.tracks]
    # A placed point a reopened base carries is as display-derived as one this
    # log places; the rule is global, like the rule on this log's operations.
    carried_display_points = any(
        not record["source_resolution_groundtruth_eligible"]
        for record in _point_provenance(state)
    )

    # Read before rejected tracks are dropped: a dropped assistant rejection is
    # still an assistant decision the provenance must report.
    review = state.review_sets()

    source_track_ids = set(state.tracks)
    if drop_rejected:
        for tid in [t for t in state.tracks if state.status_of(t) == STATUS_REJECTED]:
            del state.tracks[tid]

    geometry_edited = bool(state.geometry_touched)
    measurement_columns = tuple(
        column
        for column in COMET_MEASUREMENT_COLUMNS
        if column in result.points.columns
    )
    if geometry_edited:
        points = _points_frame(state, measurement_columns)
    else:
        # A verdict-only log changes no point. Keep column order, dtypes, null
        # spellings, extension metadata and row order exactly as supplied rather
        # than rebuilding a lossy fixed-column approximation of the table.
        points = result.points[
            result.points["track_id"].isin(state.tracks)
        ].copy(deep=True)
    dynamics_params: dict[str, Any] = {}
    if result.segments is not None:
        dynamics_params = dict(
            getattr(result.segments, "attrs", {}).get("mtrack_dynamics", {}) or {}
        )
    if not dynamics_params:
        recorded = result.params.get("dynamics", {})
        if isinstance(recorded, dict):
            dynamics_params = dict(recorded)
    if not dynamics_params:
        prior_summary = result.summary if isinstance(result.summary, dict) else {}
        recorded = prior_summary.get("dynamics", {})
        if isinstance(recorded, dict):
            dynamics_params = dict(recorded)
    prior_summary = result.summary if isinstance(result.summary, dict) else {}
    prior_summary_dynamics = prior_summary.get("dynamics", {})
    if not isinstance(prior_summary_dynamics, dict):
        prior_summary_dynamics = {}
    source_dynamics_stale = bool(
        dynamics_params.get("stale_after_geometry_curation")
        or prior_summary_dynamics.get("status")
        == "stale_after_geometry_curation"
    )
    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, dt_status = _calibration_axis_status(result.calib)
    calibration_complete = (
        px_status in {"metadata", "user", "provided"}
        and dt_status in {"metadata", "user", "provided"}
    )
    had_dynamics = bool(
        (result.segments is not None and not result.segments.empty)
        or source_dynamics_stale
        or (
            dynamics_params
            and dynamics_params.get("status") != "skipped"
        )
    )
    changed_dynamics_ids = (
        _changed_dynamics_tracks(result, points, state.geometry_touched & set(state.tracks))
        if geometry_edited else set()
    )
    dynamics_invalidated = bool(changed_dynamics_ids) or source_dynamics_stale
    resegmented_ids: set[int] = set()
    replay_failure: Optional[str] = None
    if changed_dynamics_ids and had_dynamics and not source_dynamics_stale:
        try:
            if not calibration_complete:
                raise ValueError("pixel size and frame interval are not both calibrated")
            segments = _resegment_curated(
                result, points, changed_dynamics_ids, dynamics_params
            )
        except ValueError as exc:
            replay_failure = str(exc).rstrip(".")
        else:
            resegmented_ids = changed_dynamics_ids
            dynamics_invalidated = False
            dynamics_params = dict(segments.attrs["mtrack_dynamics"])
    # A verdict changes the population, not the trajectory. A result already
    # withheld by an earlier pass cannot recover its discarded untouched fits.
    segments = (
        segments if resegmented_ids else
        empty_frame(SEGMENT_COLUMNS) if dynamics_invalidated else
        _copy_segments(result.segments)
    )
    if not segments.empty and "track_id" in segments:
        # Dropping rejected tracks changes the public audit population too.
        # Keeping their phase rows would create orphan scientific records that
        # the nested result schema cannot represent without silently discarding
        # them during serialisation.
        segments = segments[segments["track_id"].isin(state.tracks)].copy()

    stats = _statistics_frame(result, points, state)
    dynamics_population_ids = set(points["track_id"]) if resegmented_ids else source_track_ids
    accepted_points, accepted_stats, accepted_segments = _scope_tables(
        points,
        stats,
        segments,
        statuses=frozenset({STATUS_UNREVIEWED, STATUS_VERIFIED}),
        source_track_ids=dynamics_population_ids,
        dynamics_params=dynamics_params,
    )
    if resegmented_ids and set(accepted_points["track_id"]) != set(points["track_id"]):
        # Unlike a verdict-only replay, this pass has all settings required to
        # rebuild diagnostics for the accepted population instead of nulling
        # counters pooled over rejected proposals.
        accepted_segments = _resegment_curated(
            result, accepted_points, resegmented_ids, dynamics_params
        )
    verified_points, verified_stats, verified_segments = _scope_tables(
        points,
        stats,
        segments,
        statuses=frozenset({STATUS_VERIFIED}),
        source_track_ids=dynamics_population_ids,
        dynamics_params=dynamics_params,
    )
    aggregate_summary = _aggregate_summary(
        result, accepted_points, accepted_stats, accepted_segments
    )
    # The curated summary flagged its population on accepted_segments.
    # The returned audit table carries the same flags; a segment the summary
    # did not see (a rejected track's) is False, and with no recomputed summary
    # an inherited flag is dropped rather than left stale. A result that never
    # carried the flag keeps its segments exactly as they were.
    carried = result.segments is not None and "counts_for_growth_rate" in result.segments.columns
    if carried and not segments.empty and "counts_for_growth_rate" in accepted_segments.columns:
        def _keys(frame: pd.DataFrame) -> pd.MultiIndex:
            return pd.MultiIndex.from_arrays([
                frame["track_id"].to_numpy(dtype=np.int64),
                frame["segment_index"].to_numpy(dtype=np.int64),
            ])
        flags = pd.Series(
            accepted_segments["counts_for_growth_rate"].to_numpy(dtype=bool),
            index=_keys(accepted_segments),
        )
        flags = flags[~flags.index.duplicated()]
        segments = segments.copy()
        segments["counts_for_growth_rate"] = (
            flags.reindex(_keys(segments)).fillna(False).to_numpy(dtype=bool)
        )
    elif "counts_for_growth_rate" in segments.columns and not (
        carried and "counts_for_growth_rate" in accepted_segments.columns
    ):
        segments = segments.drop(columns=["counts_for_growth_rate"])
    failure_explanation = replay_failure
    if replay_failure and replay_failure.startswith("the result lacks recorded dynamics settings:"):
        failure_explanation = "the result lacks the original fitting settings"
    stale_reason = str(
        (
            prior_summary_dynamics.get("reason")
            if source_dynamics_stale and not geometry_edited
            else None
        )
        or (
            f"Dynamics remain withheld after geometry edits because {failure_explanation or 'the source result already discarded its phase fits'}."
        )
    )
    if had_dynamics and dynamics_invalidated:
        _withhold_stale_dynamics(aggregate_summary, stale_reason)

    aggregate_summary["curation_scopes"] = {
        "default_scientific_scope": "non_rejected",
        "default_qc_scope": "non_rejected",
        "all_proposals": _scope_counts(points, stats, segments),
        "non_rejected": _scope_counts(
            accepted_points, accepted_stats, accepted_segments
        ),
        "verified_only": _scope_counts(
            verified_points, verified_stats, verified_segments
        ),
    }

    summary = curation_summary(curation)
    summary["n_verified"] = replayed_statuses.count(STATUS_VERIFIED)
    summary["n_rejected"] = replayed_statuses.count(STATUS_REJECTED)
    if carried_display_points or _placed_points_without_provenance(result):
        summary["source_resolution_groundtruth_eligible"] = False
    # Present whenever an assistant wrote an operation or a reopened base still
    # carries an unconfirmed assistant decision. Human-only logs keep the
    # provenance shape they always had.
    assistant_involved = summary["n_operations_assistant"] > 0 or bool(
        review["needs_human_review_track_ids"]
    )
    if assistant_involved:
        # The population an assistant removed from non_rejected, so a reader
        # can see how much of the change in a headline it accounts for.
        removed = set(review["assistant_rejected_unconfirmed_track_ids"])
        aggregate_summary["curation_scopes"]["rejected_by_assistant_unconfirmed"] = (
            _scope_counts(
                points[points["track_id"].isin(removed)],
                stats[stats["track_id"].isin(removed)],
                segments[segments["track_id"].isin(removed)],
            )
        )
    summary["n_tracks_before"] = (
        int(result.points["track_id"].nunique()) if not result.points.empty else 0
    )
    summary["n_tracks_after"] = len(state.tracks)
    summary["n_unreviewed"] = sum(
        1 for tid in state.tracks if state.status_of(tid) == STATUS_UNREVIEWED
    )
    summary["rejected_dropped"] = bool(drop_rejected)
    summary["n_assistant_proposed"] = len(review["assistant_proposed_track_ids"])
    summary["n_rejected_by_assistant_unconfirmed"] = len(
        review["assistant_rejected_unconfirmed_track_ids"]
    )
    summary["n_assistant_changed_unreviewed"] = len(
        review["assistant_changed_unreviewed_track_ids"]
    )
    summary["n_needs_human_review"] = len(review["needs_human_review_track_ids"])
    if state.problems:
        summary["problems"] = list(state.problems)

    curated = Result(
        generated_at=_utc_now(),
        source=result.source,
        calib=result.calib,
        params=dict(result.params),
        detections=result.detections,
        # Curation edits tracks, never detections. Carrying the table without
        # this flag would default it to True and silently upgrade an imported
        # "detections": null -- we never wrote them -- into "detections": []
        # on the next write, i.e. "the detector ran and found nothing".
        detections_present=result.detections_present,
        points=points,
        track_stats=stats,
        segments=segments,
        summary=aggregate_summary,
        qc={},
        flags=[],
        movie=result.movie,
    )
    if drop_rejected and had_dynamics and not dynamics_invalidated:
        # These audit rows now have the accepted population too. Persist its
        # scoped metadata so reopening cannot revive events from dropped rows.
        curated.segments.attrs = dict(accepted_segments.attrs)
        curated.params["dynamics"] = dict(
            accepted_segments.attrs.get("mtrack_dynamics", {})
        )
    source_stat_ids = (
        set(int(value) for value in result.track_stats["track_id"].to_numpy())
        if not result.track_stats.empty and "track_id" in result.track_stats
        else set()
    )
    preserved_stat_ids = set(state.tracks) & source_stat_ids - state.geometry_touched
    curated.params["curation"] = {
        "schema": curation.get("schema"),
        "curator": curation.get("curator"),
        "created_at": curation.get("created_at"),
        "n_operations": summary["n_operations"],
        "source_result": curation.get("source_result"),
        "n_tracks_before": summary["n_tracks_before"],
        "n_tracks_after": summary["n_tracks_after"],
        "rejected_dropped": summary["rejected_dropped"],
        "scientific_summary_scope": "non_rejected",
        "qc_scope": "non_rejected",
        "statistics_provenance": {
            "preserved_source_track_ids": sorted(
                int(track_id) for track_id in preserved_stat_ids
            ),
            "recomputed_track_ids": sorted(
                int(track_id)
                for track_id in set(state.tracks) - preserved_stat_ids
            ),
        },
    }
    if resegmented_ids:
        curated.params["dynamics"] = dict(curated.segments.attrs["mtrack_dynamics"])
        hand_placed = sum(
            record["track_id"] in resegmented_ids for record in _point_provenance(state)
        )
        curated.params["curation"]["dynamics_provenance"] = {
            "recomputed_track_ids": sorted(resegmented_ids),
            "preserved_source_track_ids": sorted(set(state.tracks) - resegmented_ids),
            "n_hand_placed_points": hand_placed,
            "diagnostics_scope": "non_rejected" if drop_rejected else "all_proposals",
            "noise_rule": "reuse_recorded_value_and_source",
        }
        contract = curated.params.get("measurement_contract")
        if isinstance(contract, dict):
            curated.params["measurement_contract"] = dict(
                contract, dynamics_status="measured" if not segments.empty else "completed_no_segments"
            )
    elif had_dynamics and dynamics_invalidated:
        curated.params["curation"]["dynamics_provenance"] = {
            "recomputed_track_ids": [],
            "preserved_source_track_ids": [],
            "n_hand_placed_points": sum(
                record["track_id"] in state.geometry_touched
                for record in _point_provenance(state)
            ),
            "reason": replay_failure or stale_reason,
        }
    created_ids = sorted(int(tid) for tid in state.created if tid in state.tracks)
    if created_ids or summary["n_tracks_created"]:
        # Tracks with no tracker proposal behind them. Their points are also
        # listed in point_provenance, each with det_id = -1 in the point table.
        curated.params["curation"]["created_track_ids"] = created_ids
    point_provenance = _point_provenance(state)
    if point_provenance:
        curated.params["curation"].update(
            {
                "point_provenance": point_provenance,
                "point_measurement_columns": list(measurement_columns),
                "point_measurement_invalidation_rule": (
                    "unchanged source points retain declared measurements; "
                    "manually added or moved coordinates set every declared "
                    "detector-derived point measurement to null"
                ),
            }
        )
    if assistant_involved:
        curated.params["curation"]["authorship"] = {
            "rule": ASSISTANT_REVIEW_RULE,
            "n_operations_human": summary["n_operations_human"],
            "n_operations_assistant": summary["n_operations_assistant"],
            "authors": _authors(curation),
            **review,
        }
    if had_dynamics and dynamics_invalidated:
        stale_params = dict(dynamics_params)
        stale_params.update({
            "status": "skipped",
            "reason": stale_reason,
            "stale_after_geometry_curation": True,
        })
        curated.params["dynamics"] = stale_params
        contract = curated.params.get("measurement_contract")
        if isinstance(contract, dict):
            # The run measured rates, but this result withholds them. Copy
            # first: params is a shallow copy of the source result's.
            curated.params["measurement_contract"] = dict(
                contract, dynamics_status="withheld"
            )
    elif had_dynamics and not calibration_complete:
        # Status-only review preserves the source segment table. It is the new
        # aggregate, not that historical fit, that cannot be recomputed in
        # physical units. Keep params.dynamics truthful about the run that made
        # those rows and record the withholding under curation instead.
        curated.params["curation"].update(
            {
                "scientific_summary_status": "skipped_no_calibration",
                "scientific_summary_reason": (
                    "the accepted-population physical summary could not be "
                    "recomputed because pixel size and frame interval are not "
                    "both calibrated"
                ),
                "pixel_size_calibration": px_status,
                "frame_interval_calibration": dt_status,
            }
        )
    # Diagnostics and verdicts describe the non-rejected population, while the
    # public tables above retain rejected proposals for audit.  Use a separate
    # Result view so QC cannot silently fold those proposals back into counts,
    # medians, gap fractions, or dynamics warnings.
    from .qc import (  # noqa: PLC0415 - avoids import cycle
        PLAUSIBLE_SPEED_UM_MIN,
        QC_FLAG_CODES,
        assess,
    )

    # Re-assess against the plausible-speed band the run declared, so curation
    # does not quietly swap an in-cell band for the permissive default.
    recorded_assay = result.qc.get("assay") if isinstance(result.qc, dict) else None
    assay = (
        recorded_assay
        if isinstance(recorded_assay, str) and recorded_assay in PLAUSIBLE_SPEED_UM_MIN
        else "unknown"
    )

    preserved_flags = [
        flag
        for flag in result.flags
        if flag.code
        not in QC_FLAG_CODES
        # Recomputed below from this replay, which seeds the base result's
        # pending assistant decisions; a copy from the base would be stale.
        and flag.code != ASSISTANT_REVIEW_FLAG
        and flag.code not in {"human_curated", "dynamics_stale_after_curation"}
    ]
    accepted_params = dict(curated.params)
    if resegmented_ids:
        accepted_params["dynamics"] = dict(accepted_segments.attrs["mtrack_dynamics"])
    accepted_params["curation"] = dict(curated.params["curation"])
    accepted_params["curation"]["n_tracks_after"] = int(
        accepted_points["track_id"].nunique()
    ) if not accepted_points.empty else 0
    accepted_result = Result(
        generated_at=curated.generated_at,
        source=curated.source,
        calib=curated.calib,
        params=accepted_params,
        detections=curated.detections,
        detections_present=curated.detections_present,
        points=accepted_points,
        track_stats=accepted_stats,
        segments=accepted_segments,
        summary=curated.summary,
        qc={},
        flags=list(preserved_flags),
        movie=curated.movie,
    )
    curated.qc = assess(accepted_result, assay=assay)
    curated.flags = accepted_result.flags
    # QC is a derived decision over the non-rejected population.  Keep the raw
    # scientific summary and the complete audit table assembled above; the
    # report records which measured path speeds are eligible without rewriting
    # their source cells.
    path_speed_report = curated.qc.get("path_speed_report")
    if isinstance(path_speed_report, dict):
        path_speed_report["population_scope"] = "non_rejected"
    curated.qc["curation"] = summary
    curated.qc["curation_scopes"] = curated.summary["curation_scopes"]
    if had_dynamics and dynamics_invalidated:
        curated.add_flag(
            "warn",
            "dynamics_stale_after_curation",
            stale_reason,
        )
    elif had_dynamics and not calibration_complete:
        curated.add_flag(
            "warn",
            "dynamics_skipped_no_calibration",
            "Dynamics were not recomputed after curation; complete the calibration and "
            "re-run them. "
            "Dynamic-instability segmentation was not recomputed after curation "
            "because pixel size and frame interval are not both calibrated. "
            "Curated segment rates and state-transition claims are unavailable.",
        )
    provenance = curated.params["curation"]["statistics_provenance"]
    n_recomputed = len(provenance["recomputed_track_ids"])
    n_preserved = len(provenance["preserved_source_track_ids"])
    curation_scope_note = (
        (
            f"Per-track statistics were recomputed for the {n_recomputed} "
            "track(s) whose points changed or that had none in the source "
            f"result, and kept from the source result for the other "
            f"{n_preserved}; the "
            if n_recomputed
            else "Per-track statistics are the source result's for every track "
            "in this table; the "
        )
        + "scientific summary and QC exclude rejected tracks while retaining them "
        "in the audit tables. These are not unmodified tracker output; cite the "
        "curation log alongside them."
    )
    # Both human_curated messages open with this plain sentence (see `qc._lead`).
    curated_opening = (
        "This result was curated after tracking; cite the curation log with its "
        "numbers. "
    )
    if resegmented_ids & set(accepted_segments["track_id"]):
        curated_opening = (
            f"Curation recomputed {len(resegmented_ids)} edited "
            f"track{'s' if len(resegmented_ids) != 1 else ''} with {hand_placed} "
            f"hand-placed point{'s' if hand_placed != 1 else ''}; cite the log. "
        )
    if assistant_involved:
        curated.add_flag(
            "info",
            "human_curated",
            curated_opening
            + f"{summary['n_operations']} curation operation(s) were replayed onto "
            f"this result: {summary['n_operations_human']} by a person and "
            f"{summary['n_operations_assistant']} by an assistant. "
            f"{summary['n_verified']} track(s) are verified by a person and "
            f"{summary['n_rejected']} are rejected, "
            f"{summary['n_rejected_by_assistant_unconfirmed']} of them by an "
            "assistant without a person's confirmation. " + curation_scope_note,
        )
    else:
        curated.add_flag(
            "info",
            "human_curated",
            curated_opening
            + f"{summary['n_operations']} manual curation operation(s) were replayed "
            f"onto this result ({summary['n_verified']} track(s) verified, "
            f"{summary['n_rejected']} rejected). " + curation_scope_note,
        )
    if review["needs_human_review_track_ids"]:
        curated.add_flag(
            "warn",
            ASSISTANT_REVIEW_FLAG,
            "Unconfirmed assistant track decisions make this result assistant-curated. "
            f"{summary['n_needs_human_review']} track(s) carry an assistant "
            "decision no person has confirmed: "
            f"{summary['n_rejected_by_assistant_unconfirmed']} rejection(s), "
            "already excluded from the measurements; "
            f"{summary['n_assistant_proposed']} verification proposal(s), "
            "counted as unreviewed; and "
            f"{summary['n_assistant_changed_unreviewed']} track(s) whose points "
            "or identity an assistant changed, unreviewed until a person "
            "verifies them. A person confirms or undoes each in the viewer. "
            "Until then, this result is assistant-curated. Track ids "
            "are in params.curation.authorship.",
        )
    inconsistencies: list[str] = []
    if state.problems:
        inconsistencies.append(
            f"{len(state.problems)} operation(s) in the curation log could not be "
            f"applied and were skipped: {state.problems[0]}"
            + (" (and others)" if len(state.problems) > 1 else "")
            + ". The curated tracks are therefore not what the log describes."
        )
    if status_map_problem is not None:
        declared = {
            int(k): v for k, v in (curation.get("track_status") or {}).items()
        }
        replayed = {
            tid: s for tid, s in state.status.items() if s != STATUS_UNREVIEWED
        }
        inconsistencies.append(
            "The log's track_status map disagrees with the verdicts its "
            "operations produce (declared but not replayed: "
            f"{ {k: v for k, v in declared.items() if replayed.get(k) != v} }; "
            "replayed but not declared: "
            f"{ {k: v for k, v in replayed.items() if declared.get(k) != v} }). "
            "The statuses and verdict counts here come from the operations."
        )
    if inconsistencies:
        # One plain sentence first (see `qc._lead`), for the cause listed first.
        inconsistent_opening = (
            "Some curation steps failed, so tracks differ from the log; fix them and "
            "replay it."
            if state.problems
            else "The log's track verdicts disagree with its steps; check the log "
            "before using them."
        )
        curated.add_flag(
            "warn",
            "curation_log_inconsistent",
            " ".join([inconsistent_opening, *inconsistencies]),
        )
    # assess() wrote the verdict from QC's own flags, before the curation
    # warnings above existed. Write it again from every flag on the result, so
    # it never calls these numbers safe to report beside a curation warning.
    # assess() records n_detections as None exactly when the count is unknown.
    from .qc import verdict as qc_verdict  # noqa: PLC0415 - avoids import cycle

    curated.qc["verdict"] = qc_verdict(
        curated.qc,
        curated.summary,
        curated.flags,
        detections_known=curated.qc.get("n_detections") is not None,
        calib=curated.calib,
        n_frames=curated.source.n_frames,
        params=accepted_params,
    )
    if had_dynamics and dynamics_invalidated:
        # The normal trust path names an absent measurement and its blocking
        # flag separately. Here both carry the same one-sentence explanation.
        clause = stale_reason[0].lower() + stale_reason[1:].rstrip(".")
        duplicate = f"; also, {clause}"
        for quantity in ("growth_rate", "event_rates"):
            block = curated.qc["trust"][quantity]
            old = block["line"]
            block["line"] = old.replace(duplicate, "")
            curated.qc["verdict"] = curated.qc["verdict"].replace(old, block["line"])
    return curated


# --------------------------------------------------------------------------
# ground truth
# --------------------------------------------------------------------------


def coverage(curated: Result, n_frames: Optional[int] = None) -> dict[str, Any]:
    """How much of the movie actually got a verdict.

    This is the difference between a ground truth and a spot check, and without
    it a benchmark number is uninterpretable in a specific and dangerous way.
    Recall over a partial curation is fine: every truth point is a real one.
    **Precision is not.** A prediction matching nothing might be a false
    positive, or might be a perfectly good comet nobody got round to reviewing,
    and the score cannot tell the difference — so a partially curated movie
    reports a precision that looks like a tracker failure and is actually a
    curation gap.

    The fix is not a warning in a document nobody reads.
    ``fully_reviewed_frames`` lists the frame ranges in which *every* surviving
    track carries a verdict, which is exactly the region over which precision
    is an error rate. A consumer can restrict scoring to it, or refuse to quote
    precision without it, and neither depends on a human having remembered to
    write a note.

    Mirrors ``coverageBlock`` in ``viewer/src/curate.js``; the two are pinned
    against each other in ``test_curation.py``.

    When ``curated`` was produced from a log with assistant-authored operations
    (``params.curation.authorship`` is present), the counts describe human
    verdicts only and the block says so in ``verdict_population``. An
    assistant rejection no person confirmed counts as unreviewed here, although
    the curated measurements exclude that track: the measurements follow the
    request, and coverage reports what a person judged. Assistant proposals are
    already unreviewed. Pass a result curated with ``drop_rejected=False``: a
    dropped track has no frames left to count.
    """
    stats = curated.track_stats
    status = (
        dict(zip(stats["track_id"].astype(int), stats["status"]))
        if "status" in stats and not stats.empty
        else {}
    )
    authorship = _authorship_of(curated)
    assistant_rejected: set[int] = set()
    assistant_proposed: set[int] = set()
    if authorship is not None:
        assistant_rejected = {
            tid
            for tid in _id_list(authorship, "assistant_rejected_unconfirmed_track_ids")
            if status.get(tid) == STATUS_REJECTED
        }
        assistant_proposed = {
            tid
            for tid in _id_list(authorship, "assistant_proposed_track_ids")
            if tid in status
        }
        status = {
            tid: (STATUS_UNREVIEWED if tid in assistant_rejected else value)
            for tid, value in status.items()
        }
    n_tracks = len(status) if status else int(
        curated.points["track_id"].nunique() if not curated.points.empty else 0
    )
    if n_frames is None:
        n_frames = curated.source.n_frames or (
            int(curated.points["frame"].max()) + 1 if not curated.points.empty else 0
        )
    n_frames = int(max(0, n_frames))

    verified = sum(1 for s in status.values() if s == STATUS_VERIFIED)
    rejected = sum(1 for s in status.values() if s == STATUS_REJECTED)
    unreviewed = sum(1 for s in status.values() if s == STATUS_UNREVIEWED)

    unjudged = np.zeros(max(n_frames, 1), dtype=np.int64)
    if not curated.points.empty and status:
        open_ids = [t for t, s in status.items() if s == STATUS_UNREVIEWED]
        if open_ids:
            frames = curated.points.loc[
                curated.points["track_id"].isin(open_ids), "frame"
            ].to_numpy(dtype=np.int64)
            frames = frames[(frames >= 0) & (frames < n_frames)]
            if frames.size:
                np.add.at(unjudged, frames, 1)

    # A frame with no unreviewed track on it is fully reviewed — including a
    # frame with no tracks at all, which is vacuously true and correct: there
    # are no unjudged predictions there either.
    ranges: list[list[int]] = []
    start = -1
    for f in range(n_frames):
        if unjudged[f] == 0:
            if start < 0:
                start = f
        elif start >= 0:
            ranges.append([start, f - 1])
            start = -1
    if start >= 0:
        ranges.append([start, n_frames - 1])

    complete = unreviewed == 0
    reviewed_frames = sum(b - a + 1 for a, b in ranges)
    block = {
        "complete": complete,
        "n_tracks_curated": n_tracks,
        "n_verified": verified,
        "n_rejected": rejected,
        "n_unreviewed": unreviewed,
        "movie_frame_range": [0, n_frames - 1] if n_frames else None,
        "fully_reviewed_frames": ranges,
        "fully_reviewed_frame_count": reviewed_frames,
        # Tracing can add missed tracks, but giving each proposal a verdict establishes
        # precision only. Recall against curated truth is not an unbiased error rate
        # because coverage of all visible tracks has not been established.
        "note": (
            "Every track in this result carries a verdict, so PRECISION is an "
            "error rate over the whole movie. RECALL is not: curation starts "
            "from what the tracker proposed, and a comet the detector never "
            "found is in this reference only if a curator traced it as a new "
            "track. A verdict on every proposal does not show that every "
            "visible comet was traced, so recall here measures correctable "
            "error, not missed detections — see docs/CURATION.md §7. Synthetic "
            "validation remains the only unbiased recall."
            if complete
            else (
                f"{unreviewed} of {n_tracks} track(s) were never reviewed, so "
                "PRECISION is only meaningful inside fully_reviewed_frames "
                f"({reviewed_frames} of {n_frames} frames) — elsewhere an "
                "unmatched prediction may simply be a comet nobody looked at. "
                "RECALL is not an unbiased error rate anywhere in this "
                "reference, reviewed or not, because a comet the detector "
                "never proposed is in it only if a curator traced it. See "
                "docs/CURATION.md §7."
            )
        ),
    }
    if authorship is not None:
        assistant_changed = {
            tid
            for tid in _id_list(authorship, "assistant_changed_unreviewed_track_ids")
            if status.get(tid) == STATUS_UNREVIEWED
        }
        block["verdict_population"] = "human_verdicts"
        block["n_rejected_by_assistant_unconfirmed"] = len(assistant_rejected)
        block["n_assistant_proposed"] = len(assistant_proposed)
        block["n_assistant_changed_unreviewed"] = len(assistant_changed)
        pending = assistant_rejected | assistant_proposed | assistant_changed
        block["note"] += (
            f" Counts are human verdicts: {len(assistant_rejected)} assistant "
            f"rejection(s) and {len(assistant_proposed)} assistant verification "
            "proposal(s) without a person's confirmation count as unreviewed, "
            f"as do {len(assistant_changed)} track(s) an assistant changed and "
            "no person has verified since."
            if pending
            else " Counts are human verdicts; no assistant decision on these "
            "tracks awaits a person."
        )
    return block


def _authorship_of(curated: Result) -> Optional[dict[str, Any]]:
    """``params.curation.authorship`` of a curated result, or ``None``."""
    params = curated.params if isinstance(curated.params, dict) else {}
    curation_params = params.get("curation")
    if not isinstance(curation_params, dict):
        return None
    authorship = curation_params.get("authorship")
    return authorship if isinstance(authorship, dict) else None


def _id_list(block: dict[str, Any], key: str) -> list[int]:
    values = block.get(key)
    if not isinstance(values, list):
        return []
    return [tid for tid in (_as_int(value) for value in values) if tid is not None]


def _structurally_changed_ids(curation: dict[str, Any]) -> set[int]:
    """Track ids whose *identity* an operation altered.

    A split invents a new id and a merge consumes one, so after either, an id no
    longer denotes the object it denoted in the pristine result. Two curators
    who split different tracks can easily both mint id 20 — the viewer picks
    ``max + 1`` — for two entirely different objects. Comparing verdicts by id
    across such logs compares labels that happen to collide. A ``new_track``
    mints an id the same way.
    """
    changed: set[int] = set()
    for op in curation.get("operations") or []:
        kind = op.get("op")
        if kind == "new_track":
            changed.add(int(op["new_track_id"]))
        elif kind == "split_track":
            changed.add(int(op["track_id"]))
            if op.get("new_track_id") is not None:
                changed.add(int(op["new_track_id"]))
        elif kind == "merge_tracks":
            changed.add(int(op["track_id"]))
            if op.get("from_track_id") is not None:
                changed.add(int(op["from_track_id"]))
    return changed


def _cohen_kappa(matrix: dict[tuple[str, str], int], labels: tuple[str, ...]) -> float:
    """Chance-corrected agreement. NaN when it is undefined.

    Two curators who both verify everything and reject nothing agree perfectly
    and carry no information about their agreement: with one category occupied,
    expected agreement is 1 and kappa is 0/0. Returning 1.0 there would report
    the strongest possible evidence from a dataset containing none, and 0.0
    would report a disagreement that did not happen. So it is NaN, and callers
    are told which case they are in by ``kappa_note``.
    """
    n = sum(matrix.values())
    if n == 0:
        return float("nan")
    observed = sum(matrix.get((lab, lab), 0) for lab in labels) / n
    expected = 0.0
    for lab in labels:
        row = sum(v for (a, _b), v in matrix.items() if a == lab)
        col = sum(v for (_a, b), v in matrix.items() if b == lab)
        expected += (row / n) * (col / n)
    if abs(1.0 - expected) < 1e-12:
        return float("nan")
    return float((observed - expected) / (1.0 - expected))


def _intersect_ranges(a: list[list[int]], b: list[list[int]]) -> list[list[int]]:
    """Overlap of two sorted, non-overlapping inclusive frame-range lists."""
    out: list[list[int]] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if lo <= hi:
            out.append([lo, hi])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def agreement(
    result: Result,
    curation_a: dict[str, Any],
    curation_b: dict[str, Any],
    match_radius_px: float = 3.0,
    strict: bool = True,
) -> dict[str, Any]:
    """How much two curators of the same movie agree.

    This is the error bar on a curated dataset. Everything else in this module
    measures a tracker against one human; nothing measures the human, and a
    ground truth two experts disagree about by 2 px cannot support a claim of
    100 nm accuracy. §7 says so; this computes it.

    Two questions, deliberately answered separately because they fail
    independently:

    **Verdicts** — do they agree about which tracks are real? Reported as the
    full label matrix, plus Cohen's kappa over the tracks *both* rated. Kappa is
    the chance-corrected figure because raw agreement is inflated by whatever
    both curators find easy: two people who accept 95% of tracks agree 90% of
    the time by luck alone. ``unreviewed`` is excluded from kappa and kept in the
    matrix — it is the absence of a verdict, not a third verdict, and folding it
    in would mix "we disagree" with "one of us stopped early".

    **Positions** — on the frames both finished, how far apart are the points
    they kept? Matched frame by frame within ``match_radius_px`` rather than by
    track id, because ids do not survive a split or a merge (see
    :func:`_structurally_changed_ids`). Points only one curator kept are
    reported as counts, not folded into the distance: a point the other never
    placed is a disagreement about existence, and averaging it into a distance
    would hide it inside a plausible-looking median.

    The frame restriction is the same one :func:`coverage` exists for. Outside
    the frames *both* curators finished, an unmatched point may simply be a
    comet one of them had not reached, and counting that as disagreement
    measures pace rather than judgement.

    Both logs must be replays of the same ``result``; nothing here can detect
    two logs written against different movies beyond what
    :func:`validate_curation` already checks.

    Only human verdicts are compared. An assistant rejection no person
    confirmed counts as unreviewed, and an assistant proposal never was a
    verification; agreeing with an assistant is not inter-curator agreement.
    When either log has assistant-authored operations, ``verdicts`` carries
    ``verdict_population: "human_verdicts"`` and the number of assistant
    verdicts excluded from each side.
    """
    from scipy.optimize import linear_sum_assignment

    state_a = replay(result, curation_a)
    state_b = replay(result, curation_b)
    assisted = any(
        _op_author_kind(op) == AUTHOR_ASSISTANT
        for log in (curation_a, curation_b)
        for op in (log.get("operations") or [])
    ) or any(
        state.review_sets()["needs_human_review_track_ids"]
        for state in (state_a, state_b)
    )

    # ── verdicts ──────────────────────────────────────────────────────────
    changed = _structurally_changed_ids(curation_a) | _structurally_changed_ids(
        curation_b
    )
    base_ids = sorted(_base_state(result).tracks)
    comparable = [t for t in base_ids if t not in changed]

    matrix: dict[tuple[str, str], int] = {}
    for tid in comparable:
        key = (state_a.human_status_of(tid), state_b.human_status_of(tid))
        matrix[key] = matrix.get(key, 0) + 1

    rated = {
        k: v
        for k, v in matrix.items()
        if k[0] != STATUS_UNREVIEWED and k[1] != STATUS_UNREVIEWED
    }
    n_rated = sum(rated.values())
    n_agreed = sum(v for (a, b), v in rated.items() if a == b)
    kappa = _cohen_kappa(rated, (STATUS_VERIFIED, STATUS_REJECTED))
    if n_rated == 0:
        kappa_note = (
            "No track carries a verdict from both curators, so there is nothing "
            "to chance-correct."
        )
    elif math.isnan(kappa):
        kappa_note = (
            f"Both curators used a single label across all {n_rated} tracks they "
            "both rated. Expected agreement is 1, so kappa is undefined — this is "
            "unanimity, not evidence of skill."
        )
    else:
        kappa_note = (
            f"Chance-corrected over the {n_rated} track(s) both curators rated. "
            f"Raw agreement was {n_agreed / n_rated:.3f}."
        )
        # A rater who used one label everywhere has no marginal variance, and
        # kappa collapses toward 0 however high raw agreement is. That looks
        # like a broken statistic and is not one: it is the correct reading that
        # unanimity from one side carries no information about agreement. Say
        # which side, because the fix is to curate some of the other verdict.
        lone = [
            (name, next(iter(used)))
            for name, used in (
                ("a", {k[0] for k in rated}),
                ("b", {k[1] for k in rated}),
            )
            if len(used) == 1
        ]
        if lone:
            who = " and ".join(f"curator {n} marked every track {lab}" for n, lab in lone)
            kappa_note += (
                f" Kappa is near zero because {who}: with no marginal variance on"
                " one side, expected agreement is as high as observed agreement,"
                " however high that is. Compare raw_agreement, and read the kappa"
                " once both curators have used both verdicts."
            )

    # ── positions ─────────────────────────────────────────────────────────
    cov_a = coverage(apply_curation(result, curation_a, strict=strict))
    cov_b = coverage(apply_curation(result, curation_b, strict=strict))
    both_reviewed = _intersect_ranges(
        cov_a["fully_reviewed_frames"], cov_b["fully_reviewed_frames"]
    )
    in_scope = np.zeros(0, dtype=bool)
    n_frames = result.source.n_frames or 0
    if n_frames:
        in_scope = np.zeros(n_frames, dtype=bool)
        for lo, hi in both_reviewed:
            in_scope[max(0, lo) : min(n_frames, hi + 1)] = True

    def verified_points(state: CurationState) -> dict[int, list[tuple[float, float]]]:
        by_frame: dict[int, list[tuple[float, float]]] = {}
        for tid, work in state.tracks.items():
            if state.status_of(tid) != STATUS_VERIFIED:
                continue
            for f, y, x in zip(work.frames, work.ys, work.xs):
                if in_scope.size and not (0 <= f < in_scope.size and in_scope[f]):
                    continue
                by_frame.setdefault(int(f), []).append((float(y), float(x)))
        return by_frame

    pts_a = verified_points(state_a)
    pts_b = verified_points(state_b)

    dists: list[float] = []
    only_a = only_b = 0
    for frame in sorted(set(pts_a) | set(pts_b)):
        va = pts_a.get(frame, [])
        vb = pts_b.get(frame, [])
        if not va or not vb:
            only_a += len(va)
            only_b += len(vb)
            continue
        arr_a = np.asarray(va, dtype=float)
        arr_b = np.asarray(vb, dtype=float)
        cost = np.linalg.norm(arr_a[:, None, :] - arr_b[None, :, :], axis=2)
        rows, cols = linear_sum_assignment(cost)
        matched_a: set[int] = set()
        matched_b: set[int] = set()
        for r, c in zip(rows, cols):
            if cost[r, c] <= match_radius_px:
                dists.append(float(cost[r, c]))
                matched_a.add(int(r))
                matched_b.add(int(c))
        only_a += len(va) - len(matched_a)
        only_b += len(vb) - len(matched_b)

    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, _ = _calibration_axis_status(result.calib)
    spatial_calibrated = px_status in {"metadata", "user", "provided"}
    nm = result.calib.pixel_size_um * 1000.0 if spatial_calibrated else None
    arr = np.asarray(dists, dtype=float)
    positions: dict[str, Any] = {
        "n_points_matched": int(arr.size),
        "n_points_only_a": int(only_a),
        "n_points_only_b": int(only_b),
        "median_distance_px": float(np.median(arr)) if arr.size else float("nan"),
        "p95_distance_px": float(np.percentile(arr, 95)) if arr.size else float("nan"),
        "max_distance_px": float(arr.max()) if arr.size else float("nan"),
        "match_radius_px": float(match_radius_px),
        "scope": "frames_both_curators_finished",
        "scope_frame_ranges": both_reviewed,
        "scope_frame_count": sum(b - a + 1 for a, b in both_reviewed),
    }
    for key in ("median_distance", "p95_distance", "max_distance"):
        positions[f"{key}_nm"] = (
            positions[f"{key}_px"] * nm if nm is not None else None
        )
    positions["pixel_size_calibration"] = px_status

    note_parts = []
    if not comparable:
        note_parts.append(
            "No track id is comparable: every one was split or merged by one of "
            "the logs, so ids no longer denote the same objects."
        )
    if not both_reviewed:
        note_parts.append(
            "The curators finished no frame in common, so no position comparison "
            "was possible. This measures how far each got, not whether they agree."
        )
    elif not arr.size:
        note_parts.append(
            "No point pair fell within the match radius, so the two curators "
            "either kept disjoint sets of tracks or disagree by more than "
            f"{match_radius_px:g} px."
        )
    if not spatial_calibrated:
        note_parts.append(
            "Physical inter-curator distances are unavailable because pixel size "
            "is not calibrated; pixel distances remain valid."
        )
    if arr.size and (only_a or only_b):
        note_parts.append(
            f"{only_a + only_b} point(s) were kept by only one curator and are "
            "counted, not averaged into the distance."
        )
    report = {
        "curator_a": curation_a.get("curator"),
        "curator_b": curation_b.get("curator"),
        "verdicts": {
            "n_tracks_in_result": len(base_ids),
            "n_tracks_comparable": len(comparable),
            "n_tracks_structurally_changed": len(changed),
            "n_rated_by_both": n_rated,
            "n_agreed": n_agreed,
            "raw_agreement": (n_agreed / n_rated) if n_rated else float("nan"),
            "cohen_kappa": kappa,
            "kappa_scope": "tracks_rated_by_both",
            "kappa_note": kappa_note,
            "matrix": {f"{a}/{b}": v for (a, b), v in sorted(matrix.items())},
        },
        "positions": positions,
        "coverage_a": {
            "complete": cov_a["complete"],
            "fully_reviewed_frame_count": cov_a["fully_reviewed_frame_count"],
        },
        "coverage_b": {
            "complete": cov_b["complete"],
            "fully_reviewed_frame_count": cov_b["fully_reviewed_frame_count"],
        },
        "note": " ".join(note_parts) if note_parts else (
            f"Kappa {kappa:.3f} over {n_rated} track(s) rated by both; positions "
            f"agree to {positions['median_distance_px']:.2f} px median over "
            f"{positions['scope_frame_count']} frame(s) both finished."
        ),
    }
    if assisted:
        excluded: dict[str, int] = {}
        for name, state in (("a", state_a), ("b", state_b)):
            review = state.review_sets()
            excluded[name] = len(
                set(review["assistant_proposed_track_ids"])
                | set(review["assistant_rejected_unconfirmed_track_ids"])
            )
        report["verdicts"]["verdict_population"] = "human_verdicts"
        report["verdicts"]["n_assistant_verdicts_excluded"] = excluded
        report["note"] += (
            " Only human verdicts are compared: assistant verification "
            "proposals and unconfirmed assistant rejections count as unreviewed "
            f"({excluded['a']} in log a, {excluded['b']} in log b)."
        )
    return report


def to_groundtruth(
    result: Result,
    curation: dict[str, Any],
    strict: bool = True,
) -> GroundTruth:
    """The verified tracks, as ``mtrack.groundtruth.v1``.

    Verified only, and that is the point. "Not yet reviewed" is not evidence of
    anything; a ground-truth set that quietly included unreviewed tracks would
    score a tracker against a subset of its own untouched output and report a
    flattering number for it.

    Positions are the curated **observable** comet position, which is the
    ``as_recorded`` convention :func:`mtrack.validate.score` scores against by
    default. The ``peak_*`` / ``centroid_*`` / ``tip_*`` columns the simulator
    emits are deliberately absent: a human clicking a comet head has not
    measured a plus end, and copying the same coordinate into ``tip_*`` would
    manufacture a claim about a quantity no diffraction-limited measurement can
    reach. Scoring this with ``position="tip"`` therefore raises, which is the
    correct outcome rather than a silently wrong number.

    A coordinate added or moved from the self-contained viewer is derived from
    contrast-mapped display pixels, which may also be JPEG-compressed and
    spatially downsampled. Such a log remains a valid, auditable curation log,
    but it is not source-resolution localisation ground truth. Export therefore
    fails closed unless every added/moved point explicitly records the future
    ``manual_snapped_to_source_pixels`` provenance.

    Verified means verified by a person. Replay never sets ``verified`` from an
    assistant's ``verify_track``, and any split, merge or point deletion
    returns a track to unreviewed, so a track an assistant proposed or changed
    enters the ground truth only after a person verifies it. When the log has
    assistant-authored operations, ``params`` reports how many tracks this left
    out (``n_assistant_proposed_excluded``, ``n_assistant_changed_excluded``),
    and the exported document carries the same track ids in
    ``provenance.curation.authorship`` and the counts in ``coverage``.
    """
    display_derived = [
        op
        for op in (curation.get("operations") or [])
        if op.get("op") in _PLACING_OPS
        and op.get("point_source") != "manual_snapped_to_source_pixels"
    ]
    if display_derived:
        raise ValueError(
            "source-resolution ground-truth export is unavailable: one or more "
            "points were added or moved, or a track was created, from display "
            "pixels. Keep the curation "
            "log as an audit artifact, or relocalise those points from lossless "
            "full-resolution source-intensity patches."
        )
    curated = apply_curation(result, curation, drop_rejected=False, strict=strict)
    # A reopened base carries the points an earlier pass placed in its
    # point_provenance; this log's operations do not show them.
    carried = [
        record
        for record in curated.params.get("curation", {}).get("point_provenance") or []
        if not record.get("source_resolution_groundtruth_eligible")
    ]
    if carried:
        first = carried[0]
        raise ValueError(
            "source-resolution ground-truth export is unavailable: "
            f"{len(carried)} point(s) were added or moved, or belong to a "
            "created track, from display pixels in an earlier curation pass "
            f"(first: track {first.get('track_id')}, frame {first.get('frame')}, "
            f"{first.get('point_source')}). Keep the curation log as an audit "
            "artifact, or relocalise those points from lossless "
            "full-resolution source-intensity patches."
        )
    lost = _placed_points_without_provenance(result)
    if lost:
        raise ValueError(
            "source-resolution ground-truth export is unavailable: this result "
            "was curated before mtrack recorded which points a person placed. "
            "Its curation record counts points added or moved, or tracks "
            "created, but not which ones, so any of its points may come from "
            "display pixels. Export ground truth from a pass over the tracker's "
            "own result, or relocalise the placed points from lossless "
            "full-resolution source-intensity patches."
        )
    status = (
        dict(zip(curated.track_stats["track_id"], curated.track_stats["status"]))
        if "status" in curated.track_stats
        else {}
    )
    keep = {int(t) for t, s in status.items() if s == STATUS_VERIFIED}

    points = curated.points[curated.points["track_id"].isin(keep)].copy()
    if not points.empty:
        points = points.sort_values(
            ["track_id", "frame"], kind="stable"
        ).reset_index(drop=True)
        # Ground truth is a reference position, not a detection of the thing
        # being scored. Carrying the predictor's own ``det_id`` into the truth
        # would let a scorer match by identity instead of by geometry, which is
        # the one shortcut that would make every score meaningless.
        points["det_id"] = -1
    else:
        points = empty_frame(POINT_COLUMNS)
    segments = curated.segments
    segments = (
        segments[segments["track_id"].isin(keep)].reset_index(drop=True)
        if segments is not None and not segments.empty
        else empty_frame(SEGMENT_COLUMNS)
    )

    params = {
        "gt_position": "as_recorded",
        "provenance": "manual_curation",
        "curation": curated.params.get("curation", {}),
        "n_verified_tracks": len(keep),
        # Travels with the truth, not in a note beside it. See `coverage()`.
        "coverage": coverage(curated, n_frames=result.source.n_frames),
    }
    authorship = _authorship_of(curated)
    if authorship is not None:
        params["n_assistant_proposed_excluded"] = len(
            set(_id_list(authorship, "assistant_proposed_track_ids")) - keep
        )
        params["n_assistant_changed_excluded"] = len(
            set(_id_list(authorship, "assistant_changed_unreviewed_track_ids"))
            - keep
        )
    return GroundTruth(
        source=result.source,
        calib=result.calib,
        # Not simulated: there is no seed behind a human's judgement. -1 says
        # so rather than implying a reproducible generator.
        seed=-1,
        points=points,
        segments=segments,
        params=params,
    )


def groundtruth_to_dict(gt: GroundTruth) -> dict[str, Any]:
    """A curated :class:`GroundTruth` as the ``mtrack.groundtruth.v1`` document
    that ``docs/CONTRACT.md`` §4 documents — the minimal shape, which is what
    the viewer emits.

    Note this is *not* interchangeable with :func:`mtrack.synth.write_groundtruth`.
    That writer additionally emits the simulator's ``peak_*``/``centroid_*``/
    ``tip_*`` position conventions and a per-microtubule ``microtubules`` block,
    neither of which a human curator can supply. Use :func:`read_groundtruth`
    below to read curated files.
    """
    tracks: list[dict[str, Any]] = []
    if not gt.points.empty:
        segs_by_id: dict[int, list[dict[str, Any]]] = {}
        if gt.segments is not None and not gt.segments.empty:
            for row in gt.segments.to_dict(orient="records"):
                segment_track_id = _groundtruth_integer(
                    row["track_id"], "segments.track_id"
                )
                segs_by_id.setdefault(segment_track_id, []).append(
                    {
                        "kind": row.get("kind", ""),
                        "start_frame": _groundtruth_integer(
                            row["start_frame"], "segments.start_frame"
                        ),
                        "end_frame": _groundtruth_integer(
                            row["end_frame"], "segments.end_frame"
                        ),
                        "speed_um_min": _groundtruth_number(
                            row.get("speed_um_min"),
                            "segments.speed_um_min",
                            nullable=True,
                        ),
                    }
                )
        has_gap = "gap" in gt.points
        for tid, grp in gt.points.groupby("track_id", sort=True):
            track_id = _groundtruth_integer(tid, "points.track_id")
            grp = grp.sort_values("frame")
            gaps = (
                grp["gap"].to_numpy()
                if has_gap
                else np.zeros(len(grp), bool)
            )
            pts: list[dict[str, Any]] = []
            for f, y, x, g in zip(
                grp["frame"].to_numpy(),
                grp["y_px"].to_numpy(),
                grp["x_px"].to_numpy(),
                gaps,
            ):
                if not isinstance(g, (bool, np.bool_)):
                    raise ValueError(
                        f"ground truth point gap must be boolean; got {g!r}"
                    )
                pt = {
                    "frame": _groundtruth_integer(f, "points.frame"),
                    "y_px": round(
                        _groundtruth_number(y, "points.y_px") or 0.0, 4
                    ),
                    "x_px": round(
                        _groundtruth_number(x, "points.x_px") or 0.0, 4
                    ),
                }
                # Written only when true, and an addition to the minimal shape
                # in CONTRACT.md §4. A verified track may contain points the
                # linker interpolated rather than detected; the human affirmed
                # the trajectory, not the measurement, and a reader scoring
                # localisation against this file deserves to know which is
                # which. Readers that ignore the key are unaffected.
                if g:
                    pt["gap"] = True
                pts.append(pt)
            tracks.append(
                {
                    "id": track_id,
                    "points": pts,
                    "segments": segs_by_id.get(track_id, []),
                }
            )
    doc = {
        "schema": SCHEMA_GROUNDTRUTH,
        "source": gt.source.to_dict(gt.calib),
        "seed": _groundtruth_integer(gt.seed, "seed"),
        "gt_position": gt.params.get("gt_position", "as_recorded"),
        "coverage": gt.params.get("coverage"),
        "provenance": {
            "kind": gt.params.get("provenance", "manual_curation"),
            "curation": gt.params.get("curation"),
        },
        "tracks": tracks,
    }
    _validate_groundtruth_document(doc)
    return doc


def _groundtruth_integer(value: Any, field: str) -> int:
    """Validate an integer at the JSON trust boundary without coercion."""
    return _safe_whole_number(value, f"ground truth {field}")


def _groundtruth_number(
    value: Any,
    field: str,
    *,
    nullable: bool = False,
) -> Optional[float]:
    """Validate an exact JSON number, rejecting bool, string, NaN and infinity."""
    if value is None and nullable:
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise ValueError(
            f"ground truth {field} must be a finite number; got {value!r}"
        )
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"ground truth {field} must be a finite number; got {value!r}"
        ) from exc
    if not math.isfinite(numeric):
        raise ValueError(
            f"ground truth {field} must be a finite number; got {value!r}"
        )
    return numeric


def _groundtruth_object(
    value: Any,
    required: tuple[str, ...],
    field: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"ground truth {field} must be an object")
    missing = [key for key in required if key not in value]
    if missing:
        raise ValueError(
            f"ground truth {field} is missing required field {missing[0]!r}"
        )
    return value


def _validate_groundtruth_document(doc: Any) -> None:
    """Validate the shared curated/simulated ground-truth document envelope.

    Ground truth is an input to published validation metrics, so silently
    rounding a fractional frame or accepting a NaN coordinate is worse than a
    parse failure: it changes the claimed answer. Simulator-only extra fields
    remain the simulator reader's responsibility; this checks the common
    contract both document shapes share.
    """
    root = _groundtruth_object(doc, ("schema",), "document")
    if root["schema"] != SCHEMA_GROUNDTRUTH:
        raise ValueError(
            f"expected schema {SCHEMA_GROUNDTRUTH!r}, got "
            f"{describe_schema_value(root['schema'])}. "
            "Refusing to guess at an unknown version."
        )
    root = _groundtruth_object(
        root, ("schema", "source", "seed", "tracks"), "document"
    )

    source = _groundtruth_object(
        root["source"],
        (
            "filename",
            "path",
            "sha256",
            "n_frames",
            "height_px",
            "width_px",
            "dtype",
            "channel",
            "pixel_size_um",
            "frame_interval_s",
            "calibration_source",
        ),
        "source",
    )
    dimensions: dict[str, int] = {}
    for key in ("n_frames", "height_px", "width_px"):
        dimensions[key] = _groundtruth_integer(source[key], f"source.{key}")
        if dimensions[key] < 1:
            raise ValueError(f"ground truth source.{key} must be greater than zero")
    channel = _groundtruth_integer(source["channel"], "source.channel")
    if channel < 0:
        raise ValueError("ground truth source.channel must be nonnegative")
    for key in ("filename", "path"):
        value = source[key]
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"ground truth source.{key} must be a string or null")
    sha256 = source["sha256"]
    if sha256 is not None and (
        not isinstance(sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
    ):
        raise ValueError(
            "ground truth source.sha256 must be null or 64 lowercase hexadecimal "
            "characters"
        )
    if not isinstance(source["dtype"], str) or not source["dtype"]:
        raise ValueError("ground truth source.dtype must be a non-empty string")
    for key in ("pixel_size_um", "frame_interval_s"):
        numeric = _groundtruth_number(source[key], f"source.{key}")
        if numeric is None or numeric <= 0:
            raise ValueError(f"ground truth source.{key} must be greater than zero")
    calibration_source = source["calibration_source"]
    if calibration_source not in {"metadata", "user", "assumed"}:
        raise ValueError("ground truth source.calibration_source is unknown")
    for key in (
        "pixel_size_calibration_source",
        "frame_interval_calibration_source",
    ):
        value = source.get(key)
        if value is not None and value not in {"metadata", "user", "assumed"}:
            raise ValueError(f"ground truth source.{key} is unknown")

    seed = root["seed"]
    if seed is not None:
        _groundtruth_integer(seed, "seed")
    if "gt_position" in root and root["gt_position"] not in {
        "peak",
        "centroid",
        "tip",
        "as_recorded",
    }:
        raise ValueError("ground truth gt_position is unknown")

    tracks = root["tracks"]
    if not isinstance(tracks, list):
        raise ValueError("ground truth tracks must be a list")
    seen_track_ids: set[int] = set()
    for track_index, raw_track in enumerate(tracks):
        field = f"tracks[{track_index}]"
        track = _groundtruth_object(raw_track, ("id", "points", "segments"), field)
        track_id = _groundtruth_integer(track["id"], f"{field}.id")
        if track_id < 0:
            raise ValueError(f"ground truth {field}.id must be nonnegative")
        if track_id in seen_track_ids:
            raise ValueError(f"ground truth track id {track_id} is duplicated")
        seen_track_ids.add(track_id)

        points = track["points"]
        if not isinstance(points, list):
            raise ValueError(f"ground truth {field}.points must be a list")
        previous_frame = -1
        for point_index, raw_point in enumerate(points):
            point_field = f"{field}.points[{point_index}]"
            point = _groundtruth_object(
                raw_point, ("frame", "y_px", "x_px"), point_field
            )
            frame = _groundtruth_integer(point["frame"], f"{point_field}.frame")
            if frame < 0 or frame >= dimensions["n_frames"]:
                raise ValueError(
                    f"ground truth {point_field}.frame must be within the source movie"
                )
            if frame <= previous_frame:
                raise ValueError(
                    f"ground truth {field}.point frames must be strictly increasing"
                )
            previous_frame = frame
            y_px = _groundtruth_number(point["y_px"], f"{point_field}.y_px")
            x_px = _groundtruth_number(point["x_px"], f"{point_field}.x_px")
            if y_px is None or not 0 <= y_px < dimensions["height_px"]:
                raise ValueError(
                    f"ground truth {point_field}.y_px must be within the source image"
                )
            if x_px is None or not 0 <= x_px < dimensions["width_px"]:
                raise ValueError(
                    f"ground truth {point_field}.x_px must be within the source image"
                )
            if "gap" in point and not isinstance(point["gap"], (bool, np.bool_)):
                raise ValueError(f"ground truth {point_field}.gap must be boolean")

        segments = track["segments"]
        if not isinstance(segments, list):
            raise ValueError(f"ground truth {field}.segments must be a list")
        for segment_index, raw_segment in enumerate(segments):
            segment_field = f"{field}.segments[{segment_index}]"
            segment = _groundtruth_object(
                raw_segment,
                ("kind", "start_frame", "end_frame", "speed_um_min"),
                segment_field,
            )
            if segment["kind"] not in {"growth", "pause", "shrink"}:
                raise ValueError(f"ground truth {segment_field}.kind is unknown")
            start = _groundtruth_integer(
                segment["start_frame"], f"{segment_field}.start_frame"
            )
            end = _groundtruth_integer(
                segment["end_frame"], f"{segment_field}.end_frame"
            )
            if start < 0 or end < start or end >= dimensions["n_frames"]:
                raise ValueError(
                    f"ground truth {segment_field} frame bounds are invalid"
                )
            _groundtruth_number(
                segment["speed_um_min"],
                f"{segment_field}.speed_um_min",
                nullable=True,
            )

    coverage = root.get("coverage")
    if coverage is not None:
        cov = _groundtruth_object(
            coverage,
            ("complete", "fully_reviewed_frames", "fully_reviewed_frame_count"),
            "coverage",
        )
        if not isinstance(cov["complete"], (bool, np.bool_)):
            raise ValueError("ground truth coverage.complete must be boolean")
        ranges = cov["fully_reviewed_frames"]
        if not isinstance(ranges, list):
            raise ValueError(
                "ground truth coverage.fully_reviewed_frames must be a list"
            )
        covered_count = 0
        previous_end = -1
        for index, pair in enumerate(ranges):
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(
                    "ground truth coverage frame ranges must be two-item lists"
                )
            start = _groundtruth_integer(pair[0], f"coverage.ranges[{index}][0]")
            end = _groundtruth_integer(pair[1], f"coverage.ranges[{index}][1]")
            if start < 0 or end < start or end >= dimensions["n_frames"]:
                raise ValueError("ground truth coverage frame range is invalid")
            if start <= previous_end:
                raise ValueError(
                    "ground truth coverage frame ranges must be ordered and disjoint"
                )
            previous_end = end
            covered_count += end - start + 1
        declared_count = _groundtruth_integer(
            cov["fully_reviewed_frame_count"], "coverage.fully_reviewed_frame_count"
        )
        if declared_count != covered_count:
            raise ValueError(
                "ground truth coverage.fully_reviewed_frame_count disagrees with "
                "fully_reviewed_frames"
            )


def write_groundtruth(gt: GroundTruth, path: str | os.PathLike[str]) -> Path:
    """Write a curated ground truth as ``mtrack.groundtruth.v1``."""
    text = json.dumps(
        groundtruth_to_dict(gt), indent=1, allow_nan=False
    ) + "\n"
    return _atomic_write_bytes(path, text.encode("utf-8"))


def read_groundtruth(path_or_doc: Any) -> GroundTruth:
    """Read a ``mtrack.groundtruth.v1`` document from a path or a parsed dict.

    Taking an already-parsed dict lets the JSON the viewer saves be passed in
    directly. The document must pass the checks both shapes share
    (:func:`_validate_groundtruth_document`). The reader keeps one position
    per point (``y_px``, ``x_px``); a simulated document's ``peak_*``,
    ``centroid_*`` and ``tip_*`` columns and ``microtubules`` block are not
    read. :func:`mtrack.synth.read_groundtruth` takes a path only and reads
    both shapes: it passes a document with no simulator point columns,
    ``params`` or ``microtubules`` to this reader, so that result has none of
    the simulator's columns, and it keeps them for a simulated document.
    """
    if isinstance(path_or_doc, dict):
        doc = path_or_doc
    else:
        doc = _load_json_file(
            path_or_doc, label="ground truth", reject_nonfinite=False
        )

    _validate_groundtruth_document(doc)
    src = doc["source"]
    calib = Calibration(
        pixel_size_um=src.get("pixel_size_um", 0.1),
        frame_interval_s=src.get("frame_interval_s", 1.0),
        source=src.get("calibration_source", "assumed"),
        pixel_size_source=src.get("pixel_size_calibration_source"),
        frame_interval_source=src.get("frame_interval_calibration_source"),
    )
    meta = SourceMeta(
        filename=src.get("filename"),
        path=src.get("path"),
        sha256=src.get("sha256"),
        n_frames=int(src.get("n_frames", 0) or 0),
        height_px=int(src.get("height_px", 0) or 0),
        width_px=int(src.get("width_px", 0) or 0),
        dtype=src.get("dtype", "float32"),
        channel=int(src.get("channel", 0) or 0),
        z_reduction=src.get("z_reduction"),
        axes_override=src.get("axes_override"),
        raw_axes=src.get("raw_axes"),
        effective_axes=src.get("effective_axes"),
        axis_interpretation_source=src.get("axis_interpretation_source"),
    )

    prows: list[dict[str, Any]] = []
    srows: list[dict[str, Any]] = []
    for tr in doc.get("tracks") or []:
        tid = int(tr["id"])
        for pt in tr.get("points") or []:
            prows.append(
                {
                    "track_id": tid,
                    "frame": int(pt["frame"]),
                    "y_px": float(pt["y_px"]),
                    "x_px": float(pt["x_px"]),
                    "det_id": -1,
                    "gap": bool(pt.get("gap", False)),
                }
            )
        for i, sg in enumerate(tr.get("segments") or []):
            srows.append(
                {
                    "track_id": tid,
                    "segment_index": i,
                    "kind": sg.get("kind", ""),
                    "start_frame": int(sg["start_frame"]),
                    "end_frame": int(sg["end_frame"]),
                    "duration_s": np.nan,
                    "length_um": np.nan,
                    "speed_um_min": (
                        np.nan
                        if sg.get("speed_um_min") is None
                        else float(sg["speed_um_min"])
                    ),
                    "r2": np.nan,
                }
            )

    points = empty_frame(POINT_COLUMNS)
    if prows:
        points = pd.DataFrame(prows, columns=list(POINT_COLUMNS))
        for col in ("track_id", "frame", "det_id"):
            points[col] = points[col].astype("int64")
        points["gap"] = points["gap"].astype(bool)
    segments = empty_frame(SEGMENT_COLUMNS)
    if srows:
        segments = pd.DataFrame(srows, columns=list(SEGMENT_COLUMNS))

    provenance = doc.get("provenance") or {}
    return GroundTruth(
        source=meta,
        calib=calib,
        seed=int(doc.get("seed") if doc.get("seed") is not None else -1),
        points=points,
        segments=segments,
        params={
            "gt_position": doc.get("gt_position", "as_recorded"),
            "provenance": provenance.get("kind", "manual_curation"),
            "curation": provenance.get("curation"),
            # None when the file predates the coverage block. A consumer must
            # treat that as "unknown coverage", not as "fully reviewed".
            "coverage": doc.get("coverage"),
        },
    )


# --------------------------------------------------------------------------
# authoring
# --------------------------------------------------------------------------

_STATUS_OPS = ("reject_track", "restore_track", "verify_track", "unverify_track")

#: Keys a caller supplies per operation kind. The rest of a written operation
#: (the coordinates before a move or deletion, point provenance, ``at``,
#: ``author``, ``selection``) is derived here, so an author cannot claim, for
#: example, a source-pixel localisation nobody made.
_INPUT_KEYS: dict[str, frozenset[str]] = {
    **{kind: frozenset({"op", "track_id"}) for kind in _STATUS_OPS},
    "split_track": frozenset({"op", "track_id", "at_frame", "new_track_id"}),
    "merge_tracks": frozenset({"op", "track_id", "from_track_id"}),
    "delete_point": frozenset({"op", "track_id", "frame"}),
    "add_point": frozenset({"op", "track_id", "frame", "y_px", "x_px"}),
    "move_point": frozenset({"op", "track_id", "frame", "y_px", "x_px"}),
    "new_track": frozenset({"op", "new_track_id", "frame", "y_px", "x_px"}),
}
_DERIVED_KEYS = frozenset(
    {
        "at",
        "author",
        "selection",
        "from_y_px",
        "from_x_px",
        "moved_px",
        "raw_y_px",
        "raw_x_px",
        "snapped",
        "snap_distance_px",
        "point_source",
    }
)
_SELECT_KEYS = frozenset({"criterion", "parameters", "expect_track_ids"})
_REGION_MEMBERSHIPS = ("inside", "outside", "crossing_or_mixed")
_QC_TRACK_LISTS = ("path_speed_unreliable_track_ids", "high_path_inflation_track_ids")

# The viewer's merge gates (``checkMerge`` in viewer/src/curate.js), which are
# the linker's gap-closing gates (``link.py: _close_gaps``).
_MERGE_WARN_GAP_FRAMES = 5
_MERGE_MAX_SPEED_UM_MIN = 60.0
_MERGE_MAX_ANGLE_RAD = math.pi / 6
_MIN_DIRECTED_STEP_PX = 0.5
#: The viewer refuses a move shorter than this as "the point did not move".
_MIN_MOVE_PX = 1e-4
_REPORT_LIST_LIMIT = 100


class CurationEditError(ValueError):
    """An authoring request was refused, and nothing was appended.

    ``index`` is the position, in the request, of the operation that was
    refused, or ``None`` when the request as a whole was. The message names the
    operation, the track and the reason, and says what would be accepted.
    """

    def __init__(self, message: str, *, index: Optional[int] = None) -> None:
        super().__init__(message)
        self.index = index


@dataclass(frozen=True)
class CurationEdit:
    """The outcome of one authoring call.

    ``document`` is a new ``mtrack.curation.v1`` log: the input's operations,
    unchanged, followed by ``added``. The input document is never modified.
    ``warnings`` repeats the viewer's plausibility warnings for a merge, which
    are reported rather than refused. ``skipped`` lists tracks a selection
    matched but left alone because the operation would not change them.
    ``review`` lists the tracks whose assistant decisions await a person,
    across the whole resulting log.
    """

    document: dict[str, Any]
    added: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    skipped: tuple[str, ...]
    affected_track_ids: tuple[int, ...]
    review: dict[str, list[int]]

    def report(self, limit: int = _REPORT_LIST_LIMIT) -> dict[str, Any]:
        """A JSON summary with every list cut to ``limit`` entries.

        This is what ``python -m mtrack.curation add-ops`` prints. ``truncated``
        is true when any list was cut; the ``n_*`` counts are always complete.
        """
        lists = {
            "operations_added": [_compact_operation(op) for op in self.added],
            "tracks_affected": list(self.affected_track_ids),
            "warnings": list(self.warnings),
            "skipped": list(self.skipped),
        }
        review = {key: list(value) for key, value in self.review.items()}
        truncated = any(len(v) > limit for v in lists.values()) or any(
            len(v) > limit for v in review.values()
        )
        summary = self.document.get("summary") or {}
        n_after = len(self.document.get("operations") or [])
        return {
            "result_id": (self.document.get("source_result") or {}).get("result_id"),
            "curator": self.document.get("curator"),
            "n_operations_before": n_after - len(self.added),
            "n_operations_added": len(self.added),
            "n_operations_after": n_after,
            "operations_added": lists["operations_added"][:limit],
            "n_tracks_affected": len(self.affected_track_ids),
            "tracks_affected": lists["tracks_affected"][:limit],
            "warnings": lists["warnings"][:limit],
            "n_skipped": len(self.skipped),
            "skipped": lists["skipped"][:limit],
            "track_status_counts": {
                STATUS_VERIFIED: summary.get("n_verified"),
                STATUS_REJECTED: summary.get("n_rejected"),
                STATUS_UNREVIEWED: summary.get("n_unreviewed"),
            },
            "needs_human_review": {
                "n_tracks": len(review["needs_human_review_track_ids"]),
                **{key: value[:limit] for key, value in review.items()},
            },
            "truncated": truncated,
        }


def _compact_operation(op: dict[str, Any]) -> dict[str, Any]:
    """An operation without its timestamp and author, for a bounded report."""
    out = {
        key: value
        for key, value in op.items()
        if key not in ("at", "author", "selection")
    }
    out["author_kind"] = _op_author_kind(op)
    if isinstance(op.get("selection"), dict):
        out["selection_batch"] = op["selection"].get("batch")
    return out


def _round4(value: float) -> float:
    """Four decimal places, the precision the viewer writes and result.v1 keeps."""
    return round(float(value), 4)


def _describe_ids(ids: Any) -> str:
    ordered = sorted(int(tid) for tid in ids)
    if not ordered:
        return "none"
    if len(ordered) <= 20:
        return ", ".join(str(tid) for tid in ordered)
    head = ", ".join(str(tid) for tid in ordered[:10])
    tail = ", ".join(str(tid) for tid in ordered[-5:])
    return f"{head}, ..., {tail} ({len(ordered)} tracks)"


def _named_ids(op: dict[str, Any]) -> set[int]:
    ids: set[int] = set()
    for key in ("track_id", "new_track_id", "from_track_id"):
        value = _as_int(op.get(key))
        if value is not None:
            ids.add(value)
    return ids


def _authoring_state(result: Result, curation: Any) -> CurationState:
    """Replay ``curation`` for authoring, refusing a log unsafe to extend."""
    try:
        validate_curation(curation)
        _require_matching_source(result, curation)
    except ValueError as exc:
        raise CurationEditError(f"the curation log cannot be extended: {exc}") from exc
    state = replay(result, curation, check_source=False)
    if state.problems:
        raise CurationEditError(
            "the curation log cannot be extended: "
            f"{len(state.problems)} of its operations do not apply "
            f"({state.problems[0]}). New operations appended to a log that "
            "does not replay cleanly would hide that inconsistency; repair "
            "the log first."
        )
    try:
        _require_consistent_status_map(curation, state)
    except ValueError as exc:
        raise CurationEditError(f"the curation log cannot be extended: {exc}") from exc
    return state


def _need_int(
    entry: dict[str, Any], key: str, where: str, index: int
) -> int:
    if entry.get(key) is None:
        raise CurationEditError(f"{where} is missing {key!r}", index=index)
    value = _as_int(entry[key])
    if value is None:
        raise CurationEditError(
            f"{where} has {key}={entry[key]!r}, which is not a whole number",
            index=index,
        )
    return value


def _need_track(
    state: CurationState, tid: int, where: str, index: int
) -> _Work:
    work = state.tracks.get(tid)
    if work is None:
        raise CurationEditError(
            f"{where}: track {tid} does not exist at this point in the log. "
            f"Current track ids: {_describe_ids(state.tracks)}.",
            index=index,
        )
    return work


def _need_coordinates(
    entry: dict[str, Any], result: Result, where: str, index: int
) -> tuple[float, float]:
    """The requested (y, x), rounded as written and inside the image.

    The bounds are the viewer's: a coordinate below 0 or above ``size - 1`` is
    refused when a log is loaded, so it is refused here before it is written.
    """
    height = int(result.source.height_px or 0)
    width = int(result.source.width_px or 0)
    if height <= 0 or width <= 0:
        raise CurationEditError(
            f"{where}: the result does not record the image size, so a placed "
            "coordinate cannot be checked against the image",
            index=index,
        )
    out: list[float] = []
    for key, size in (("y_px", height), ("x_px", width)):
        if key not in entry:
            raise CurationEditError(f"{where} is missing {key!r}", index=index)
        value = _as_coordinate(entry[key])
        if value is None:
            raise CurationEditError(
                f"{where} has {key}={entry[key]!r}, which is not a finite pixel "
                "coordinate",
                index=index,
            )
        value = _round4(value)
        if not 0 <= value <= size - 1:
            raise CurationEditError(
                f"{where} has {key}={value}, outside the image (0 to {size - 1} px)",
                index=index,
            )
        out.append(value)
    return out[0], out[1]


def _need_inside_region(
    result: Result, y_px: float, x_px: float, where: str, index: int
) -> None:
    """Refuse a placed point outside the result's analysis region.

    A region-restricted result describes the region only: its tracks, counts
    and statistics leave out everything outside it. A point placed outside
    would add to a region result what the analysis excluded. The boundary
    counts as inside, as it does for the analysis.
    """
    record = (result.params or {}).get("roi")
    if record is None:
        return
    from .types import AnalysisRegion  # noqa: PLC0415

    try:
        region = AnalysisRegion.from_record(record)
    except (TypeError, ValueError) as exc:
        raise CurationEditError(
            f"{where}: the result's params.roi cannot be read ({exc}), so a "
            "placed point cannot be checked against the analysis region",
            index=index,
        ) from exc
    if not bool(region.contains(y_px, x_px)[0]):
        raise CurationEditError(
            f"{where}: ({y_px}, {x_px}) lies outside the analysis region in "
            "params.roi, and this result describes only that region. Place "
            "the point inside the region (its boundary counts as inside).",
            index=index,
        )


def _need_frame_in_movie(
    result: Result, frame: int, where: str, index: int
) -> None:
    """Refuse a placed point's frame outside the movie, as the viewer does."""
    n_frames = int(result.source.n_frames or 0)
    if n_frames <= 0:
        raise CurationEditError(
            f"{where}: the result does not record how many frames the movie "
            "has, so the frame of a placed point cannot be checked",
            index=index,
        )
    if not 0 <= frame < n_frames:
        raise CurationEditError(
            f"{where}: frame {frame} is outside the movie (frames 0–"
            f"{n_frames - 1})",
            index=index,
        )


def _new_track_id(
    entry: dict[str, Any], used_ids: set[int], where: str, index: int
) -> int:
    """The id a split or a new track mints.

    Omitted, it is one above every id the result or the log has used. Given,
    it must be non-negative and must never have named a track in this result
    or log, so one id cannot denote two objects.
    """
    next_free = max(used_ids | {-1}) + 1
    if entry.get("new_track_id") is None:
        return next_free
    new_id = _need_int(entry, "new_track_id", where, index)
    if new_id < 0:
        raise CurationEditError(
            f"{where}: new_track_id {new_id} is negative; ground truth "
            "requires non-negative track ids",
            index=index,
        )
    if new_id in used_ids:
        raise CurationEditError(
            f"{where}: new_track_id {new_id} names a track that exists, "
            "or existed earlier in this result or log, so the id would "
            f"denote two objects. Omit new_track_id to take {next_free}.",
            index=index,
        )
    return new_id


def _status_refusal(
    state: CurationState, kind: str, tid: int, by: str
) -> Optional[str]:
    """Why a verdict operation would change nothing, or ``None``.

    The viewer never writes an operation that leaves a verdict as it was. The
    one repeat that does change something is a person's ``reject_track`` on an
    assistant's rejection: it confirms it.
    """
    status = state.status_of(tid)
    decided_by = state.verdict_author.get(tid)
    proposed = tid in state.assistant_proposed
    if kind == "reject_track":
        if status != STATUS_REJECTED:
            return None
        if decided_by == AUTHOR_ASSISTANT and by == AUTHOR_HUMAN:
            return None
        if decided_by == AUTHOR_ASSISTANT:
            return (
                f"track {tid} is already rejected by an assistant; only a "
                "person's reject_track confirms it"
            )
        return f"track {tid} is already rejected"
    if kind == "verify_track":
        if status == STATUS_VERIFIED:
            return (
                f"track {tid} is already verified"
                if by == AUTHOR_HUMAN
                else f"track {tid} is already verified by a person; an "
                "assistant verification would add nothing"
            )
        if proposed and by == AUTHOR_ASSISTANT:
            return f"track {tid} is already proposed for verification"
        return None
    if kind == "restore_track":
        if status == STATUS_REJECTED:
            return None
        hint = (
            "; unverify_track withdraws a verification or a proposal"
            if status == STATUS_VERIFIED or proposed
            else ""
        )
        return (
            f"track {tid} is not rejected (it is {status}); restore_track only "
            f"lifts a rejection{hint}"
        )
    if kind == "unverify_track":
        if status == STATUS_VERIFIED or proposed:
            return None
        hint = "; restore_track lifts a rejection" if status == STATUS_REJECTED else ""
        return (
            f"track {tid} is neither verified nor proposed for verification "
            f"(it is {status}){hint}"
        )
    return None


def _override_refusal(
    state: CurationState, kind: str, tid: int, by: str
) -> Optional[str]:
    """Why an assistant's verdict operation would reverse a person's verdict.

    A person's verdict is a verified or rejected status that no assistant set:
    one a person's operation set in this log, or one the base result already
    carried. An assistant may reject, verify or restore a track no person has
    judged, and may withdraw its own rejection or proposal, but it may not
    lift, withdraw or reverse a person's verdict. The selection path skips the
    same tracks for the same reason.
    """
    if by != AUTHOR_ASSISTANT:
        return None
    status = state.status_of(tid)
    if status == STATUS_UNREVIEWED or (
        state.verdict_author.get(tid) == AUTHOR_ASSISTANT
        and tid not in state.person_rejection_merged
    ):
        return None
    reverses = (
        (kind in ("restore_track", "verify_track") and status == STATUS_REJECTED)
        or (kind in ("unverify_track", "reject_track") and status == STATUS_VERIFIED)
    )
    if not reverses:
        return None
    return (
        f"track {tid} is {status} by a person, and an assistant may not reverse "
        f"a person's verdict. Ask the person to make this change in the viewer."
    )


def _merge_override_refusal(
    state: CurationState, tid: int, from_id: int, by: str
) -> Optional[str]:
    """Why an assistant's merge would hand a person's rejection to the assistant.

    Replay makes a merged track's rejection the assistant's when an assistant
    merges a rejected track with one that is not rejected, or when either
    input carries an assistant's rejection. The assistant could then restore
    or verify the merged track, which lifts the person's rejection in two
    steps. A merge of two tracks a person rejected keeps the person's
    rejection, and is allowed.
    """
    if by != AUTHOR_ASSISTANT:
        return None

    def rejected_by_person(track_id: int) -> bool:
        return state.status_of(track_id) == STATUS_REJECTED and (
            state.verdict_author.get(track_id) != AUTHOR_ASSISTANT
            or track_id in state.person_rejection_merged
        )

    by_person = [t for t in (tid, from_id) if rejected_by_person(t)]
    if not by_person or len(by_person) == 2:
        return None
    other = from_id if by_person[0] == tid else tid
    return (
        f"track {by_person[0]} is rejected by a person and track {other} is "
        f"not, so the merged track's rejection would become an assistant's, "
        f"and an assistant may not take over a person's verdict. Ask the "
        f"person to make this merge in the viewer."
    )


def _heading_at_end(work: _Work, k: int = 3) -> Optional[tuple[float, float]]:
    n = len(work.frames)
    if n < 2:
        return None
    i0 = max(0, n - 1 - k)
    df = work.frames[n - 1] - work.frames[i0]
    if df <= 0:
        return None
    return ((work.ys[n - 1] - work.ys[i0]) / df, (work.xs[n - 1] - work.xs[i0]) / df)


def _heading_at_start(work: _Work, k: int = 3) -> Optional[tuple[float, float]]:
    n = len(work.frames)
    if n < 2:
        return None
    i1 = min(n - 1, k)
    df = work.frames[i1] - work.frames[0]
    if df <= 0:
        return None
    return ((work.ys[i1] - work.ys[0]) / df, (work.xs[i1] - work.xs[0]) / df)


def _angle_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    ma = math.hypot(*a)
    mb = math.hypot(*b)
    if not (ma > 0) or not (mb > 0):
        return 0.0
    cosine = (a[0] * b[0] + a[1] * b[1]) / (ma * mb)
    return math.acos(min(1.0, max(-1.0, cosine)))


def _merge_warnings(
    result: Result, first_id: int, first: _Work, second_id: int, second: _Work
) -> list[str]:
    """The viewer's three plausibility gates for a join, as warnings."""
    from .qc import _calibration_axis_status  # noqa: PLC0415

    px_status, dt_status = _calibration_axis_status(result.calib)
    known = {"metadata", "user", "provided"}
    temporal = dt_status in known
    physical = temporal and px_status in known
    found: list[str] = []
    d_frames = second.frames[0] - first.frames[-1]
    missing = d_frames - 1
    if missing > _MERGE_WARN_GAP_FRAMES:
        found.append(
            f"{missing} frames are missing across the join (over "
            f"{_MERGE_WARN_GAP_FRAMES})"
            + (
                f"; the comet was unobserved for "
                f"{missing * float(result.calib.frame_interval_s):.1f} s"
                if temporal
                else "; elapsed time is unknown because the frame interval is "
                "uncalibrated"
            )
        )
    dy = second.ys[0] - first.ys[-1]
    dx = second.xs[0] - first.xs[-1]
    jump_px = math.hypot(dy, dx)
    if physical:
        speed = (
            jump_px
            * float(result.calib.pixel_size_um)
            / (d_frames * float(result.calib.frame_interval_s))
            * 60.0
        )
        if speed > _MERGE_MAX_SPEED_UM_MIN:
            found.append(
                f"the join implies {speed:.1f} µm/min over {jump_px:.1f} px, above "
                f"the {_MERGE_MAX_SPEED_UM_MIN:g} µm/min plausibility ceiling"
            )
    h1 = _heading_at_end(first)
    h2 = _heading_at_start(second)
    if (
        h1 is not None
        and h2 is not None
        and math.hypot(*h1) > _MIN_DIRECTED_STEP_PX
        and math.hypot(*h2) > _MIN_DIRECTED_STEP_PX
    ):
        turn = _angle_between(h1, h2)
        if turn > _MERGE_MAX_ANGLE_RAD:
            found.append(
                f"the two tracks head {math.degrees(turn):.0f}° apart"
                + (" — that is a direction reversal" if turn > math.pi / 2 else "")
                + "; a microtubule does not turn that far across a join"
            )
    if (
        h1 is not None
        and jump_px > _MIN_DIRECTED_STEP_PX
        and math.hypot(*h1) > _MIN_DIRECTED_STEP_PX
    ):
        step_turn = _angle_between(h1, (dy / d_frames, dx / d_frames))
        if step_turn > _MERGE_MAX_ANGLE_RAD:
            found.append(
                f"the join displacement is {math.degrees(step_turn):.0f}° off "
                f"track {first_id}'s heading"
            )
    return [f"merge of tracks {first_id} and {second_id}: {text}" for text in found]


def _build_operation(
    state: CurationState,
    result: Result,
    entry: dict[str, Any],
    index: int,
    by: str,
    used_ids: set[int],
) -> tuple[dict[str, Any], list[str]]:
    """Check one explicit request against ``state`` and write its operation.

    The checks are the viewer's. Anything the viewer would refuse to record,
    or refuse to load, is refused here with the reason.
    """
    kind = entry.get("op")
    if kind not in CURATION_OPS:
        raise CurationEditError(
            f"operations[{index}] has unknown op {kind!r}. Known ops: "
            f"{', '.join(CURATION_OPS)}",
            index=index,
        )
    where = f"operations[{index}] ({kind})"
    derived = sorted(str(key) for key in set(entry) & _DERIVED_KEYS)
    if derived:
        raise CurationEditError(
            f"{where} sets {', '.join(derived)}, which the authoring API writes "
            "itself: 'at' is the time of the call, 'author' comes from the "
            "author argument, and the coordinates before an edit and the point "
            "provenance are read from the replayed track. Remove them.",
            index=index,
        )
    allowed = _INPUT_KEYS[kind]
    unknown = sorted(str(key) for key in set(entry) - allowed)
    if unknown:
        raise CurationEditError(
            f"{where} has unknown key(s) {', '.join(unknown)}; {kind} takes "
            f"{', '.join(sorted(allowed - {'op'}))}",
            index=index,
        )

    if kind == "new_track":
        new_id = _new_track_id(entry, used_ids, where, index)
        where = f"operations[{index}] (new_track {new_id})"
        frame = _need_int(entry, "frame", where, index)
        _need_frame_in_movie(result, frame, where, index)
        y_px, x_px = _need_coordinates(entry, result, where, index)
        _need_inside_region(result, y_px, x_px, where, index)
        return {
            "op": kind,
            "new_track_id": new_id,
            "frame": frame,
            "y_px": y_px,
            "x_px": x_px,
            "raw_y_px": y_px,
            "raw_x_px": x_px,
            "snapped": False,
            "snap_distance_px": 0.0,
            # As for add_point: not snapped to any image, and not a detection.
            "point_source": "manual_raw",
        }, []

    tid = _need_int(entry, "track_id", where, index)
    where = f"operations[{index}] ({kind} track {tid})"
    work = _need_track(state, tid, where, index)

    if kind in _STATUS_OPS:
        reason = _status_refusal(state, kind, tid, by) or _override_refusal(
            state, kind, tid, by
        )
        if reason is not None:
            raise CurationEditError(f"{where}: {reason}", index=index)
        return {"op": kind, "track_id": tid}, []

    if kind == "split_track":
        at_frame = _need_int(entry, "at_frame", where, index)
        if len(work.frames) < 2:
            raise CurationEditError(
                f"{where}: track {tid} has one point, so there is nothing to split",
                index=index,
            )
        if at_frame <= work.frames[0]:
            raise CurationEditError(
                f"{where}: at_frame {at_frame} is at or before the track's first "
                f"frame ({work.frames[0]}). A split moves every point at or after "
                "at_frame into a new track, so both halves must keep a point.",
                index=index,
            )
        if at_frame > work.frames[-1]:
            raise CurationEditError(
                f"{where}: at_frame {at_frame} is after the track's last frame "
                f"({work.frames[-1]})",
                index=index,
            )
        new_id = _new_track_id(entry, used_ids, where, index)
        return {
            "op": kind,
            "track_id": tid,
            "at_frame": at_frame,
            "new_track_id": new_id,
        }, []

    if kind == "merge_tracks":
        from_id = _need_int(entry, "from_track_id", where, index)
        if from_id == tid:
            raise CurationEditError(
                f"{where}: a track cannot be merged with itself", index=index
            )
        other = _need_track(state, from_id, where, index)
        if work.frames[0] <= other.frames[0]:
            first_id, first, second_id, second = tid, work, from_id, other
        else:
            first_id, first, second_id, second = from_id, other, tid, work
        if first.frames[-1] >= second.frames[0]:
            raise CurationEditError(
                f"{where}: tracks {tid} and {from_id} overlap in time (frames "
                f"{second.frames[0]}–{min(first.frames[-1], second.frames[-1])}); "
                "a comet cannot be in two places at once",
                index=index,
            )
        reason = _merge_override_refusal(state, tid, from_id, by)
        if reason is not None:
            raise CurationEditError(f"{where}: {reason}", index=index)
        return (
            {"op": kind, "track_id": tid, "from_track_id": from_id},
            _merge_warnings(result, first_id, first, second_id, second),
        )

    frame = _need_int(entry, "frame", where, index)
    position = work.index_of(frame)

    if kind == "delete_point":
        if position < 0:
            raise CurationEditError(
                f"{where}: track {tid} has no point at frame {frame}; its frames "
                f"are {work.frames[0]}–{work.frames[-1]}",
                index=index,
            )
        if by == AUTHOR_ASSISTANT and len(work.frames) == 1:
            # Removing the last point removes the track and every trace that
            # it awaits a person; a rejection removes it and stays pending.
            instead = (
                "It is already rejected, which keeps it out of the measurements."
                if state.status_of(tid) == STATUS_REJECTED
                else "Use reject_track instead."
            )
            raise CurationEditError(
                f"{where}: frame {frame} is the last point of track {tid}, and "
                "deleting it would remove the track with nothing left for a "
                f"person to review. {instead}",
                index=index,
            )
        return {
            "op": kind,
            "track_id": tid,
            "frame": frame,
            "y_px": _round4(work.ys[position]),
            "x_px": _round4(work.xs[position]),
        }, []

    if kind == "add_point":
        _need_frame_in_movie(result, frame, where, index)
        if position >= 0:
            raise CurationEditError(
                f"{where}: track {tid} already has a point at frame {frame}; "
                "move_point changes an existing point",
                index=index,
            )
        y_px, x_px = _need_coordinates(entry, result, where, index)
        _need_inside_region(result, y_px, x_px, where, index)
        return {
            "op": kind,
            "track_id": tid,
            "frame": frame,
            "y_px": y_px,
            "x_px": x_px,
            "raw_y_px": y_px,
            "raw_x_px": x_px,
            "snapped": False,
            "snap_distance_px": 0.0,
            # Not snapped to any image, and not a detection.
            "point_source": "manual_raw",
        }, []

    # move_point
    if position < 0:
        raise CurationEditError(
            f"{where}: track {tid} has no point at frame {frame}; add_point "
            "places a new one",
            index=index,
        )
    y_px, x_px = _need_coordinates(entry, result, where, index)
    _need_inside_region(result, y_px, x_px, where, index)
    from_y, from_x = _round4(work.ys[position]), _round4(work.xs[position])
    for key, value, size in (
        ("from_y_px", from_y, int(result.source.height_px)),
        ("from_x_px", from_x, int(result.source.width_px)),
    ):
        if not 0 <= value <= size - 1:
            raise CurationEditError(
                f"{where}: the point's current position {key}={value} lies "
                f"outside 0 to {size - 1} px, and the viewer refuses to load a "
                "move recorded from there. Delete the point and add a new one.",
                index=index,
            )
    moved = math.hypot(y_px - work.ys[position], x_px - work.xs[position])
    if moved < _MIN_MOVE_PX:
        raise CurationEditError(
            f"{where}: the point is already at ({y_px}, {x_px}); the move would "
            "not change it",
            index=index,
        )
    return {
        "op": kind,
        "track_id": tid,
        "frame": frame,
        "from_y_px": from_y,
        "from_x_px": from_x,
        "y_px": y_px,
        "x_px": x_px,
        "moved_px": _round4(moved),
        "point_source": "manual_raw",
    }, []


def _checked_regions(
    regions: Any, result: Result
) -> dict[str, Any]:
    from .types import SCHEMA_REGIONS  # noqa: PLC0415

    if regions is None:
        raise ValueError(
            "the region_membership criterion needs the mtrack.regions.v1 report "
            "for this result: pass regions= (or --regions on the command line)"
        )
    if not isinstance(regions, dict) or regions.get("schema") != SCHEMA_REGIONS:
        raise ValueError(f"regions is not an {SCHEMA_REGIONS} report")
    actual, candidates = _result_identity_candidates(result)
    declared = regions.get("source_result_id")
    if declared not in candidates:
        raise ValueError(
            f"the regions report was computed from result {declared!r}, not "
            f"from this result ({actual!r}); its track ids would name other tracks"
        )
    if not isinstance(regions.get("tracks"), list) or not isinstance(
        regions.get("labels"), dict
    ):
        raise ValueError("the regions report has no tracks list or labels block")
    return regions


def _select(
    state: CurationState,
    result: Result,
    criterion: Any,
    parameters: Any,
    regions: Any,
) -> tuple[dict[str, Any], list[tuple[int, dict[str, Any]]], list[int]]:
    """Evaluate a stated criterion on the replayed tracks.

    Returns the parameters as they will be recorded, the matches in ascending
    track id with the value that met the criterion, and the ids the criterion
    could not judge. Criteria that read the source result's QC or region
    report describe tracks as the tracker produced them, so a track whose
    geometry the log changed is not judged by them.
    """
    if criterion not in SELECTION_CRITERIA:
        raise ValueError(
            f"unknown criterion {criterion!r}; known criteria: "
            f"{', '.join(SELECTION_CRITERIA)}"
        )
    if not isinstance(parameters, dict):
        raise ValueError("parameters must be an object")

    def keys(required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
        missing = [key for key in required if key not in parameters]
        extra = sorted(
            str(key) for key in set(parameters) - set(required) - set(optional)
        )
        if missing or extra:
            raise ValueError(
                f"{criterion} takes parameters {', '.join(required + optional)}; "
                + (f"missing {', '.join(missing)}" if missing else "")
                + ("; " if missing and extra else "")
                + (f"unknown {', '.join(extra)}" if extra else "")
            )

    ids = sorted(state.tracks)
    if criterion in ("frame_span_below", "n_points_below"):
        name, observed_key = (
            ("frames", "frame_span")
            if criterion == "frame_span_below"
            else ("points", "n_points")
        )
        keys((name,))
        limit = _as_int(parameters[name])
        if limit is None or limit < 1:
            raise ValueError(
                f"{criterion}: {name}={parameters[name]!r} must be a whole number >= 1"
            )
        matches = []
        for tid in ids:
            work = state.tracks[tid]
            value = (
                work.frames[-1] - work.frames[0] + 1
                if criterion == "frame_span_below"
                else len(work.frames)
            )
            if value < limit:
                matches.append((tid, {observed_key: int(value)}))
        return {name: limit}, matches, []

    unchanged = [tid for tid in ids if tid not in state.geometry_touched]
    not_evaluated = [tid for tid in ids if tid in state.geometry_touched]

    if criterion == "qc_track_list":
        keys(("check",))
        check = parameters["check"]
        if check not in _QC_TRACK_LISTS:
            raise ValueError(
                f"qc_track_list: check {check!r} is not a per-track QC list; "
                f"available checks: {', '.join(_QC_TRACK_LISTS)}"
            )
        listed = result.qc.get(check) if isinstance(result.qc, dict) else None
        if not isinstance(listed, list):
            raise ValueError(
                f"qc_track_list: this result's QC block has no {check} list"
            )
        listed_ids = {_as_int(value) for value in listed}
        matches = [(tid, {}) for tid in unchanged if tid in listed_ids]
        return {"check": check}, matches, not_evaluated

    # region_membership
    keys(("membership",), ("region_ids", "regions_report_id", "labels_sha256"))
    membership = parameters["membership"]
    if membership not in _REGION_MEMBERSHIPS:
        raise ValueError(
            f"region_membership: membership {membership!r} must be one of "
            f"{', '.join(_REGION_MEMBERSHIPS)}"
        )
    report = _checked_regions(regions, result)
    labels = report["labels"]
    for key, declared in (
        ("regions_report_id", report.get("report_id")),
        ("labels_sha256", labels.get("sha256")),
    ):
        if key in parameters and parameters[key] != declared:
            raise ValueError(
                f"region_membership: {key} {parameters[key]!r} does not match the "
                f"regions report supplied ({declared!r})"
            )
    available = {_as_int(value) for value in labels.get("region_ids") or []}
    available.discard(None)
    if "region_ids" in parameters:
        requested = parameters["region_ids"]
        if not isinstance(requested, list) or any(
            _as_int(value) is None for value in requested
        ):
            raise ValueError("region_membership: region_ids must be a list of whole numbers")
        chosen = {_as_int(value) for value in requested}
        unknown = sorted(chosen - available)
        if unknown or not chosen:
            raise ValueError(
                f"region_membership: region_ids {sorted(chosen)} must be a "
                f"non-empty subset of the report's regions {sorted(available)}"
            )
    else:
        chosen = set(available)
    by_track = {}
    for record in report["tracks"]:
        if isinstance(record, dict) and _as_int(record.get("track_id")) is not None:
            by_track[_as_int(record["track_id"])] = record
    matches = []
    for tid in unchanged:
        record = by_track.get(tid)
        if record is None:
            not_evaluated.append(tid)
            continue
        status = record.get("status")
        touched = {
            value
            for value in (_as_int(v) for v in record.get("region_ids") or [])
            if value is not None
        }
        if membership == "inside":
            hit = status == "stable" and _as_int(record.get("stable_region_id")) in chosen
        elif membership == "outside":
            hit = status != "no_observations" and not (touched & chosen)
        else:
            hit = status in ("crossing", "mixed") and bool(touched & chosen)
        if hit:
            matches.append(
                (tid, {"region_status": status, "region_ids": sorted(touched)})
            )
    recorded = {
        "membership": membership,
        "region_ids": sorted(chosen),
        "regions_report_id": report.get("report_id"),
        "labels_sha256": labels.get("sha256"),
    }
    return recorded, matches, sorted(not_evaluated)


def _expand_selection(
    state: CurationState,
    result: Result,
    entry: dict[str, Any],
    index: int,
    by: str,
    regions: Any,
    batch: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn one selection request into explicit verdict operations."""
    where = f"operations[{index}] (selection)"
    unknown = sorted(str(key) for key in set(entry) - {"op", "select"})
    if unknown:
        raise CurationEditError(
            f"{where} has unknown key(s) {', '.join(unknown)}; a selection entry "
            "has exactly 'op' and 'select'",
            index=index,
        )
    kind = entry.get("op")
    if kind not in _STATUS_OPS:
        raise CurationEditError(
            f"{where}: op {kind!r} cannot be applied by selection; a selection "
            f"writes one of {', '.join(_STATUS_OPS)}",
            index=index,
        )
    if kind == "verify_track" and by == AUTHOR_HUMAN:
        raise CurationEditError(
            f"{where}: a person's verify_track records that a person reviewed "
            "that track, and a criterion does not review tracks. Verify tracks "
            "one at a time, or author the batch as an assistant so it is "
            "recorded as proposals for a person to confirm.",
            index=index,
        )
    spec = entry.get("select")
    if not isinstance(spec, dict):
        raise CurationEditError(
            f"{where}: select must be an object with 'criterion' and 'parameters'",
            index=index,
        )
    extra = sorted(str(key) for key in set(spec) - _SELECT_KEYS)
    if extra:
        raise CurationEditError(
            f"{where}: select has unknown key(s) {', '.join(extra)}; expected "
            "'criterion', 'parameters' and optionally 'expect_track_ids'",
            index=index,
        )
    criterion = spec.get("criterion")
    try:
        recorded, matches, _ = _select(
            state, result, criterion, spec.get("parameters", {}), regions
        )
    except ValueError as exc:
        raise CurationEditError(f"{where}: {exc}", index=index) from exc
    matched = [tid for tid, _ in matches]
    expected = spec.get("expect_track_ids")
    if expected is not None:
        if not isinstance(expected, list) or any(
            _as_int(value) is None for value in expected
        ):
            raise CurationEditError(
                f"{where}: expect_track_ids must be a list of whole numbers",
                index=index,
            )
        if sorted({_as_int(value) for value in expected}) != matched:
            raise CurationEditError(
                f"{where}: {criterion} now matches tracks {_describe_ids(matched)}, "
                f"not the expected {_describe_ids(_as_int(v) for v in expected)}. "
                "The log or the request changed since the preview; preview "
                "again with select_tracks.",
                index=index,
            )
    written: list[dict[str, Any]] = []
    skipped: list[str] = []
    for tid, observed in matches:
        reason = _status_refusal(state, kind, tid, by)
        status = state.status_of(tid)
        if reason is None and kind == "verify_track" and status == STATUS_REJECTED:
            reason = f"track {tid} is rejected, and a selection does not lift a rejection"
        if (
            reason is None
            and by == AUTHOR_ASSISTANT
            and status != STATUS_UNREVIEWED
            and state.verdict_author.get(tid) != AUTHOR_ASSISTANT
        ):
            # A criterion is coarser than the person's look at this track.
            reason = (
                f"track {tid} carries a person's verdict ({status}), and an "
                "assistant's selection does not override it"
            )
        if reason is not None:
            skipped.append(f"{kind} track {tid} (selection batch {batch}): {reason}")
            continue
        selection: dict[str, Any] = {
            "batch": batch,
            "criterion": criterion,
            "parameters": copy.deepcopy(recorded),
        }
        if observed:
            selection["observed"] = observed
        written.append({"op": kind, "track_id": tid, "selection": selection})
    if not matches:
        skipped.append(
            f"selection batch {batch}: {criterion} {recorded} matched no track"
        )
    return written, skipped


def _document_summary(
    document: dict[str, Any], state: CurationState, n_tracks_before: int
) -> dict[str, Any]:
    """The viewer's summary keys plus the authorship counts, numbers only.

    Numbers only because the connector's save validator accepts nothing else
    in ``summary``. Replay never reads this block; :func:`curation_summary`
    derives every count again from the operations.
    """
    counts = curation_summary(document)
    statuses = [state.status_of(tid) for tid in state.tracks]
    review = state.review_sets()
    return {
        "n_operations": counts["n_operations"],
        "n_operations_undone": counts["n_operations_undone"],
        "n_tracks_before": int(n_tracks_before),
        "n_tracks_after": len(state.tracks),
        "n_verified": statuses.count(STATUS_VERIFIED),
        "n_rejected": statuses.count(STATUS_REJECTED),
        "n_unreviewed": statuses.count(STATUS_UNREVIEWED),
        "n_points_added": counts["n_points_added"],
        "n_points_added_snapped": counts["n_points_added_snapped"],
        "n_points_added_raw": counts["n_points_added_raw"],
        "n_points_moved": counts["n_points_moved"],
        "n_points_deleted": counts["n_points_deleted"],
        "n_splits": counts["n_splits"],
        "n_merges": counts["n_merges"],
        "n_tracks_created": counts["n_tracks_created"],
        "n_operations_human": counts["n_operations_human"],
        "n_operations_assistant": counts["n_operations_assistant"],
        "n_assistant_proposed": len(review["assistant_proposed_track_ids"]),
        "n_rejected_by_assistant_unconfirmed": len(
            review["assistant_rejected_unconfirmed_track_ids"]
        ),
        "n_assistant_changed_unreviewed": len(
            review["assistant_changed_unreviewed_track_ids"]
        ),
        "n_needs_human_review": len(review["needs_human_review_track_ids"]),
    }


def add_operations(
    result: Result,
    curation: dict[str, Any],
    operations: Any,
    *,
    author: Optional[dict[str, str]] = None,
    at: Optional[str] = None,
    regions: Optional[dict[str, Any]] = None,
) -> CurationEdit:
    """Append operations to a curation log, each checked as it is added.

    ``operations`` is a list. Each entry is either an explicit request, which
    is an operation without the fields this function derives::

        {"op": "reject_track", "track_id": 3}
        {"op": "split_track", "track_id": 4, "at_frame": 9}       # new id chosen
        {"op": "merge_tracks", "track_id": 9, "from_track_id": 4}
        {"op": "delete_point", "track_id": 2, "frame": 11}
        {"op": "add_point", "track_id": 2, "frame": 12, "y_px": 40.2, "x_px": 18.5}
        {"op": "move_point", "track_id": 2, "frame": 3, "y_px": 61.9, "x_px": 24.2}
        {"op": "new_track", "frame": 7, "y_px": 33.0, "x_px": 51.5}  # new id chosen

    or a selection, which becomes one ordinary verdict operation per matched
    track, each carrying a ``selection`` record of the criterion, its
    parameters and the value that met it::

        {"op": "reject_track",
         "select": {"criterion": "frame_span_below", "parameters": {"frames": 5},
                    "expect_track_ids": [3, 8]}}

    :func:`select_tracks` previews a selection and returns the ``select``
    object to pass back. ``expect_track_ids`` makes the call refuse if the
    criterion no longer matches exactly the previewed tracks.

    Entries apply in order, each checked against the log replayed up to that
    point with the checks the viewer applies: the track exists, the frame is in
    the movie, a coordinate lies inside the image (and inside ``params.roi``
    on a region result), a split leaves both halves a
    point, merged tracks do not overlap in time, a verdict operation changes
    the verdict, and the id a split or ``new_track`` mints has never named a
    track in the result or the log. The viewer's merge plausibility gates (more than 5
    missing frames, an implied speed over 60 µm/min, a turn over 30°) are
    returned in ``warnings`` and do not refuse the merge.

    ``author`` is ``{"kind": "human" | "assistant", "name": ...}`` and is
    written on every appended operation. ``None`` writes no author, which
    attributes the operations to the document's ``curator`` as a human; pass
    an explicit author whenever the operations come from anyone else. ``at``
    is the UTC timestamp written on every appended operation, default now.
    ``regions`` is the ``mtrack.regions.v1`` report a ``region_membership``
    selection reads.

    The call is all or nothing: any refusal raises :class:`CurationEditError`
    naming the entry, and nothing is appended. ``curation`` is never modified;
    the returned :class:`CurationEdit` holds the new document. Its earlier
    operations are copies equal to the input's, and ``track_status`` and
    ``summary`` are recomputed from the replay.
    """
    state = _authoring_state(result, curation)
    if author is not None:
        problem = _author_problem(author)
        if problem is not None:
            raise CurationEditError(problem)
        author = {"kind": author["kind"], "name": author["name"]}
    by = author["kind"] if author is not None else AUTHOR_HUMAN
    try:
        stamp = _utc_now() if at is None else _checked_timestamp(at)
    except ValueError as exc:
        raise CurationEditError(str(exc)) from exc
    if not isinstance(operations, (list, tuple)):
        raise CurationEditError(
            "operations must be a list of operation objects; got "
            f"{type(operations).__name__}"
        )
    if not operations:
        raise CurationEditError("operations is empty, so there is nothing to append")

    existing = list(curation.get("operations") or [])
    base_ids = (
        {int(tid) for tid in result.points["track_id"].unique()}
        if not result.points.empty
        else set()
    )
    used_ids = set(base_ids)
    next_batch = 1
    for op in existing:
        used_ids |= _named_ids(op)
        selection = op.get("selection")
        if isinstance(selection, dict):
            batch = _as_int(selection.get("batch"))
            if batch is not None:
                next_batch = max(next_batch, batch + 1)

    added: list[dict[str, Any]] = []
    warnings: list[str] = []
    skipped: list[str] = []
    affected: set[int] = set()
    for index, entry in enumerate(operations):
        if not isinstance(entry, dict):
            raise CurationEditError(
                f"operations[{index}] is not an object", index=index
            )
        if "select" in entry:
            built, notes = _expand_selection(
                state, result, entry, index, by, regions, next_batch
            )
            next_batch += 1
            skipped.extend(notes)
        else:
            op, notes = _build_operation(state, result, entry, index, by, used_ids)
            built = [op]
            warnings.extend(notes)
        for op in built:
            selection = op.pop("selection", None)
            op["at"] = stamp
            if author is not None:
                op["author"] = dict(author)
            if selection is not None:
                op["selection"] = selection
            n_problems = len(state.problems)
            _apply_op(state, op)
            if len(state.problems) != n_problems:  # pragma: no cover - guard
                raise RuntimeError(
                    f"internal error: operations[{index}] passed the authoring "
                    f"checks but did not apply: {state.problems[-1]}"
                )
            added.append(op)
            affected |= _named_ids(op)
            used_ids |= _named_ids(op)
    if not added:
        raise CurationEditError(
            "nothing to append: "
            + ("; ".join(skipped) if skipped else "no operation was produced")
        )

    document = copy.deepcopy(curation)
    document["operations"] = copy.deepcopy(existing) + copy.deepcopy(added)
    document["track_status"] = {
        str(tid): value
        for tid, value in sorted(state.status.items())
        if value != STATUS_UNREVIEWED
    }
    document["summary"] = _document_summary(document, state, len(base_ids))
    validate_curation(document)
    # The written log must replay to the state the checks above saw.
    check = replay(result, document, check_source=False)
    if (
        check.problems
        or check.review_sets() != state.review_sets()
        or {k: v for k, v in check.status.items() if v != STATUS_UNREVIEWED}
        != {k: v for k, v in state.status.items() if v != STATUS_UNREVIEWED}
    ):  # pragma: no cover - guard
        raise RuntimeError("internal error: the authored log does not replay as checked")
    return CurationEdit(
        document=document,
        added=tuple(copy.deepcopy(added)),
        warnings=tuple(warnings),
        skipped=tuple(skipped),
        affected_track_ids=tuple(sorted(affected)),
        review=state.review_sets(),
    )


def add_operation(
    result: Result,
    curation: dict[str, Any],
    operation: dict[str, Any],
    *,
    author: Optional[dict[str, str]] = None,
    at: Optional[str] = None,
    regions: Optional[dict[str, Any]] = None,
) -> CurationEdit:
    """:func:`add_operations` with one entry."""
    return add_operations(
        result, curation, [operation], author=author, at=at, regions=regions
    )


def _id_sequence(track_ids: Any) -> list[Any]:
    if isinstance(track_ids, (str, bytes, dict)):
        raise CurationEditError("track_ids must be a track id or a list of them")
    if isinstance(track_ids, numbers.Real):
        return [track_ids]
    return list(track_ids)


def _verdicts(
    kind: str,
    result: Result,
    curation: dict[str, Any],
    track_ids: Any,
    author: Optional[dict[str, str]],
    at: Optional[str],
) -> CurationEdit:
    return add_operations(
        result,
        curation,
        [{"op": kind, "track_id": tid} for tid in _id_sequence(track_ids)],
        author=author,
        at=at,
    )


def reject_tracks(result, curation, track_ids, *, author=None, at=None) -> CurationEdit:
    """Reject each track in ``track_ids``. A person's rejection of an
    assistant-rejected track confirms it."""
    return _verdicts("reject_track", result, curation, track_ids, author, at)


def verify_tracks(result, curation, track_ids, *, author=None, at=None) -> CurationEdit:
    """Verify each track. Authored by an assistant, this records proposals."""
    return _verdicts("verify_track", result, curation, track_ids, author, at)


def restore_tracks(result, curation, track_ids, *, author=None, at=None) -> CurationEdit:
    """Lift the rejection of each track."""
    return _verdicts("restore_track", result, curation, track_ids, author, at)


def unverify_tracks(result, curation, track_ids, *, author=None, at=None) -> CurationEdit:
    """Withdraw the verification, or the assistant proposal, of each track."""
    return _verdicts("unverify_track", result, curation, track_ids, author, at)


def split_track(
    result, curation, track_id, at_frame, *, new_track_id=None, author=None, at=None
) -> CurationEdit:
    """Move every point of ``track_id`` at or after ``at_frame`` into a new track.

    ``new_track_id`` defaults to one above every id the result or the log has
    used.
    """
    entry: dict[str, Any] = {"op": "split_track", "track_id": track_id, "at_frame": at_frame}
    if new_track_id is not None:
        entry["new_track_id"] = new_track_id
    return add_operations(result, curation, [entry], author=author, at=at)


def merge_tracks(result, curation, track_a, track_b, *, author=None, at=None) -> CurationEdit:
    """Join two tracks, keeping the id of the one that starts first.

    That is the viewer's choice of which id survives. To keep a specific id,
    pass ``{"op": "merge_tracks", "track_id": KEEP, "from_track_id": OTHER}``
    to :func:`add_operations`.
    """
    state = _authoring_state(result, curation)
    a, b = _as_int(track_a), _as_int(track_b)
    into, other = track_a, track_b
    if a is not None and b is not None and a in state.tracks and b in state.tracks:
        if state.tracks[b].frames[0] < state.tracks[a].frames[0]:
            into, other = track_b, track_a
    return add_operations(
        result,
        curation,
        [{"op": "merge_tracks", "track_id": into, "from_track_id": other}],
        author=author,
        at=at,
    )


def delete_point(result, curation, track_id, frame, *, author=None, at=None) -> CurationEdit:
    """Delete the point ``track_id`` has at ``frame``."""
    return add_operations(
        result,
        curation,
        [{"op": "delete_point", "track_id": track_id, "frame": frame}],
        author=author,
        at=at,
    )


def add_point(
    result, curation, track_id, frame, y_px, x_px, *, author=None, at=None
) -> CurationEdit:
    """Place a point on ``track_id`` at ``frame``.

    Recorded as ``manual_raw``: no image snapping is applied, so the log stays
    an audit record and :func:`to_groundtruth` refuses to export it as
    source-resolution truth.
    """
    return add_operations(
        result,
        curation,
        [{"op": "add_point", "track_id": track_id, "frame": frame, "y_px": y_px, "x_px": x_px}],
        author=author,
        at=at,
    )


def move_point(
    result, curation, track_id, frame, y_px, x_px, *, author=None, at=None
) -> CurationEdit:
    """Move the point ``track_id`` has at ``frame``; recorded as ``manual_raw``."""
    return add_operations(
        result,
        curation,
        [{"op": "move_point", "track_id": track_id, "frame": frame, "y_px": y_px, "x_px": x_px}],
        author=author,
        at=at,
    )


def new_track(
    result, curation, frame, y_px, x_px, *, new_track_id=None, author=None, at=None
) -> CurationEdit:
    """Create a track for a comet the tracker missed, with one point at ``frame``.

    ``new_track_id`` defaults to one above every id the result or the log has
    used, the rule :func:`split_track` follows. The point is recorded as
    ``manual_raw``, like :func:`add_point`; extend the track with
    :func:`add_point`. Authored by an assistant, the track waits for a person
    to verify or reject it. The id is in ``edit.added[0]["new_track_id"]``.
    """
    entry: dict[str, Any] = {"op": "new_track", "frame": frame, "y_px": y_px, "x_px": x_px}
    if new_track_id is not None:
        entry["new_track_id"] = new_track_id
    return add_operations(result, curation, [entry], author=author, at=at)


def select_tracks(
    result: Result,
    curation: dict[str, Any],
    criterion: str,
    *,
    regions: Optional[dict[str, Any]] = None,
    **parameters: Any,
) -> dict[str, Any]:
    """Preview which tracks a stated criterion matches, without writing.

    Criteria, evaluated on the tracks as the log leaves them:

    ``frame_span_below`` (``frames``)
        last frame - first frame + 1 is below ``frames``.
    ``n_points_below`` (``points``)
        the track has fewer than ``points`` points, interpolated gap points
        included.
    ``qc_track_list`` (``check``)
        the source result's QC lists the track in ``check``:
        ``path_speed_unreliable_track_ids`` or ``high_path_inflation_track_ids``.
    ``region_membership`` (``membership``, optional ``region_ids``)
        from the ``mtrack.regions.v1`` report passed as ``regions``:
        ``inside`` is a track whose observed points all lie in one of the
        regions; ``outside`` is a track with observed points and none in them;
        ``crossing_or_mixed`` is a track that crosses regions or leaves one.

    The QC and region criteria describe tracks as the tracker produced them,
    so a track whose geometry the log changed is listed in
    ``not_evaluated_track_ids`` and never matched. The return value's
    ``select`` entry, passed as ``{"op": ..., "select": ...}`` to
    :func:`add_operations`, applies exactly the previewed tracks.
    """
    state = _authoring_state(result, curation)
    try:
        recorded, matches, not_evaluated = _select(
            state, result, criterion, parameters, regions
        )
    except ValueError as exc:
        raise CurationEditError(str(exc)) from exc
    track_ids = [tid for tid, _ in matches]
    return {
        "criterion": criterion,
        "parameters": recorded,
        "track_ids": track_ids,
        "observed": {str(tid): observed for tid, observed in matches},
        "not_evaluated_track_ids": not_evaluated,
        "n_tracks_considered": len(state.tracks),
        "select": {
            "criterion": criterion,
            "parameters": copy.deepcopy(recorded),
            "expect_track_ids": list(track_ids),
        },
    }


def needs_review(result: Result, curation: dict[str, Any]) -> dict[str, Any]:
    """Tracks whose assistant decisions a person has not yet confirmed.

    ``assistant_proposed_track_ids``: an assistant proposed verification.
    ``assistant_rejected_unconfirmed_track_ids``: an assistant rejected the
    track and no person has rejected or restored it since.
    ``assistant_changed_unreviewed_track_ids``: an assistant changed the
    track's points or identity and no person has verified or rejected it since.
    """
    state = _authoring_state(result, curation)
    review = state.review_sets()
    counts = curation_summary(curation)
    return {
        "n_operations": counts["n_operations"],
        "n_operations_human": counts["n_operations_human"],
        "n_operations_assistant": counts["n_operations_assistant"],
        "n_tracks": len(review["needs_human_review_track_ids"]),
        **review,
    }


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


def _build_parser():
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(
        prog="python -m mtrack.curation",
        description=(
            "Append curation operations to an mtrack.curation.v1 log with the "
            "author recorded on each, preview which tracks a stated criterion "
            "matches, or list what awaits human review."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser(
        "add-ops",
        help="validate operations, append them to a log, and write a new log",
        description=(
            "Check each operation against the log replayed so far, append them "
            "with the given author, and write the result to --output. Earlier "
            "operations are copied unchanged. Prints one JSON object on stdout."
        ),
    )
    add.add_argument("--result", required=True, help="the mtrack.result.v1 the log curates")
    add.add_argument("--log", help="existing mtrack.curation.v1 log to extend; omit to start one")
    add.add_argument(
        "--ops",
        required=True,
        help="JSON array of operations, as add_operations() takes them",
    )
    add.add_argument("--author-name", required=True, help="who wrote these operations")
    add.add_argument("--author-kind", required=True, choices=AUTHOR_KINDS)
    add.add_argument("--output", required=True, help="write the new log here (.json)")
    add.add_argument(
        "--curator",
        help="document-level curator for a new log; with --log it must match the log's",
    )
    add.add_argument(
        "--regions", help="mtrack.regions.v1 report for region_membership selections"
    )
    add.add_argument(
        "--at",
        help="UTC timestamp (YYYY-MM-DDTHH:MM:SSZ) for the new operations, and "
        "created_at of a new log; default now",
    )
    add.add_argument(
        "--overwrite",
        action="store_true",
        help="replace an existing --output; an input file is never replaced",
    )
    review = commands.add_parser(
        "review",
        help="list tracks whose assistant decisions await a person",
        description="Replay a log and print, as JSON, what awaits human review.",
    )
    review.add_argument("--result", required=True)
    review.add_argument("--log", required=True)
    select = commands.add_parser(
        "select",
        help="preview which tracks a stated criterion matches, without writing",
        description=(
            "Evaluate a criterion on the tracks as the log leaves them and print, "
            "as JSON, the matched tracks with the value that met it, the tracks "
            "it could not evaluate, and the select object that add-ops applies "
            "to exactly these tracks. Nothing is written."
        ),
    )
    select.add_argument("--result", required=True, help="the mtrack.result.v1 the log curates")
    select.add_argument(
        "--log", help="mtrack.curation.v1 log to evaluate after; omit for the tracks as tracked"
    )
    select.add_argument(
        "--criterion", required=True, help=f"one of {', '.join(SELECTION_CRITERIA)}"
    )
    select.add_argument(
        "--parameters",
        default="{}",
        help='JSON object of the criterion\'s parameters, e.g. \'{"frames": 5}\'',
    )
    select.add_argument(
        "--regions", help="mtrack.regions.v1 report for region_membership"
    )
    return parser


#: Printed by ``select``; built from :func:`select_tracks`'s return value.
SCHEMA_SELECT_REPORT = "mtrack.curation.select.v1"
_NOT_EVALUATED_REASON = (
    "the log changed this track's points or identity, and the criterion reads "
    "the tracker's own QC or region record, which no longer describes it"
)
_APPLY_SKIP_NOTE = (
    "add-ops may still skip a matched track: one the operation would not "
    "change, or, for an assistant's selection, one a person already judged. "
    "It lists those under skipped."
)
# Keyword names select_tracks takes itself; a parameter with one of these
# names would collide with them rather than reach the criterion.
_SELECT_RESERVED = frozenset({"result", "curation", "criterion", "regions"})


def _refuse_overwriting_inputs(output: Path, inputs: dict[str, Optional[str]]) -> None:
    resolved = os.path.realpath(output)
    for label, raw in inputs.items():
        if raw is None:
            continue
        path = Path(raw).expanduser()
        same = os.path.realpath(path) == resolved
        if not same and output.exists() and path.exists():
            same = os.path.samefile(output, path)
        if same:
            raise CurationEditError(
                f"--output is the same file as {label} ({path}); add-ops never "
                "writes over its inputs. Choose a new output path."
            )


def _cli_add_ops(args: Any) -> int:
    from .io import read_result  # noqa: PLC0415

    output = Path(args.output).expanduser()
    if output.suffix.lower() != ".json":
        raise CurationEditError(f"--output must end in .json; got {output}")
    _refuse_overwriting_inputs(
        output,
        {"--result": args.result, "--log": args.log, "--ops": args.ops, "--regions": args.regions},
    )
    if output.exists() and not args.overwrite:
        raise CurationEditError(
            f"--output {output} already exists; pass --overwrite to replace it"
        )
    author = {"kind": args.author_kind, "name": args.author_name}
    problem = _author_problem(author)
    if problem is not None:
        raise CurationEditError(problem)
    try:
        stamp = _utc_now() if args.at is None else _checked_timestamp(args.at)
    except ValueError as exc:
        raise CurationEditError(str(exc)) from exc

    result = read_result(Path(args.result).expanduser())
    if args.log is not None:
        log = read_curation(Path(args.log).expanduser())
        if args.curator is not None and args.curator != log.get("curator"):
            raise CurationEditError(
                f"--curator {args.curator!r} differs from the log's curator "
                f"{log.get('curator')!r}; appending does not change the "
                "document-level curator"
            )
    else:
        log = new_curation(result, curator=args.curator, created_at=stamp)
    operations = _load_json_file(Path(args.ops).expanduser(), label="operations")
    if not isinstance(operations, list):
        raise CurationEditError("--ops must hold a JSON array of operation objects")
    regions = (
        _load_json_file(Path(args.regions).expanduser(), label="regions")
        if args.regions is not None
        else None
    )
    edit = add_operations(
        result, log, operations, author=author, at=stamp, regions=regions
    )
    earlier = list(log.get("operations") or [])
    if edit.document["operations"][: len(earlier)] != earlier:  # pragma: no cover
        raise RuntimeError("internal error: an earlier operation changed")
    write_curation(edit.document, output)
    if read_curation(output) != edit.document:  # pragma: no cover - guard
        raise RuntimeError(f"{output} does not read back as the log that was written")
    print(
        json.dumps(
            {
                "schema": SCHEMA_ADD_OPS_REPORT,
                "status": "written",
                "output": str(output),
                "author": author,
                **edit.report(),
            },
            allow_nan=False,
            separators=(",", ":"),
        )
    )
    return 0


def _cli_review(args: Any) -> int:
    from .io import read_result  # noqa: PLC0415

    result = read_result(Path(args.result).expanduser())
    log = read_curation(Path(args.log).expanduser())
    review = needs_review(result, log)
    limit = _REPORT_LIST_LIMIT
    lists = [key for key, value in review.items() if isinstance(value, list)]
    print(
        json.dumps(
            {
                "schema": SCHEMA_REVIEW_REPORT,
                "status": "ok",
                "result_id": (log.get("source_result") or {}).get("result_id"),
                "curator": log.get("curator"),
                **{
                    key: (value[:limit] if key in lists else value)
                    for key, value in review.items()
                },
                "truncated": any(len(review[key]) > limit for key in lists),
            },
            allow_nan=False,
            separators=(",", ":"),
        )
    )
    return 0


def _cli_select(args: Any) -> int:
    from .io import read_result  # noqa: PLC0415

    try:
        parameters = json.loads(args.parameters)
    except json.JSONDecodeError as exc:
        raise CurationEditError(f"--parameters is not JSON: {exc}") from exc
    if not isinstance(parameters, dict):
        raise CurationEditError(
            '--parameters must be a JSON object, for example {"frames": 5}'
        )
    reserved = sorted(_SELECT_RESERVED & set(parameters))
    if reserved:
        raise CurationEditError(
            f"--parameters names {', '.join(reserved)}, which no criterion takes"
        )
    result = read_result(Path(args.result).expanduser())
    log = (
        read_curation(Path(args.log).expanduser())
        if args.log is not None
        else new_curation(result)
    )
    regions = (
        _load_json_file(Path(args.regions).expanduser(), label="regions")
        if args.regions is not None
        else None
    )
    preview = select_tracks(result, log, args.criterion, regions=regions, **parameters)
    limit = _REPORT_LIST_LIMIT
    matched = list(preview["track_ids"])
    not_evaluated = list(preview["not_evaluated_track_ids"])
    print(
        json.dumps(
            {
                "schema": SCHEMA_SELECT_REPORT,
                "status": "ok",
                "result_id": (log.get("source_result") or {}).get("result_id"),
                "criterion": preview["criterion"],
                "parameters": preview["parameters"],
                "n_tracks_considered": preview["n_tracks_considered"],
                "n_matched": len(matched),
                "matched": [
                    {"track_id": tid, "observed": preview["observed"][str(tid)]}
                    for tid in matched[:limit]
                ],
                "n_not_evaluated": len(not_evaluated),
                "not_evaluated": [
                    {"track_id": tid, "reason": _NOT_EVALUATED_REASON}
                    for tid in not_evaluated[:limit]
                ],
                # Complete, never cut: it is what add-ops is given back.
                "select": preview["select"],
                "note": _APPLY_SKIP_NOTE,
                "truncated": len(matched) > limit or len(not_evaluated) > limit,
            },
            allow_nan=False,
            separators=(",", ":"),
        )
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """Entry point for ``python -m mtrack.curation``. Returns an exit code.

    On a refusal it prints ``{"status": "refused", "error": ...,
    "operation_index": ...}`` on stdout, the message on stderr, and returns 2.
    Nothing is written.
    """
    import sys  # noqa: PLC0415

    args = _build_parser().parse_args(argv)
    schema = {
        "add-ops": SCHEMA_ADD_OPS_REPORT,
        "review": SCHEMA_REVIEW_REPORT,
        "select": SCHEMA_SELECT_REPORT,
    }[args.command]
    run = {"add-ops": _cli_add_ops, "review": _cli_review, "select": _cli_select}[args.command]
    try:
        return run(args)
    except (CurationEditError, ValueError, OSError) as exc:
        message = str(exc)
        print(
            json.dumps(
                {
                    "schema": schema,
                    "status": "refused",
                    "error": message,
                    "operation_index": getattr(exc, "index", None),
                },
                separators=(",", ":"),
            )
        )
        print(f"error: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # Run the canonical module rather than this ``__main__`` copy, so the
    # classes raised and returned keep one identity (as mtrack.regions does).
    import sys as _sys

    from mtrack.curation import main as _canonical_main

    _sys.exit(_canonical_main())

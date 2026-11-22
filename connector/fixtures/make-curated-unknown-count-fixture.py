#!/usr/bin/env python3
"""Regenerate `curated-unknown-count.v1.json`.

A curated `mtrack.result.v1` whose detection count could not be reconstructed,
so `summary.n_detections` is **null**. The connector rejected exactly this
document — `requiredInteger` with no `nullable` on `summary.n_detections`
(`connector/src/document.ts`) — which meant `mt_summarize`, `mt_view` and every
other tool refused a result Python deliberately writes.

Written in Python, unlike its sibling generators, and that is the point. The
null is not a shape anyone here invented: `mtrack.curation.apply_curation`
produces it at `curation.py:1032-1040`, in the branch where an imported Result
carried no optional detections table and a historical count therefore cannot be
reconstructed. Hand-authoring the JSON would have pinned somebody's idea of the
document rather than the document. The one fixture the suite had was immune to
this bug by construction, which is why it survived — the same lesson as
`float-bundle.v1.json`, whose absence of `X.0` tokens made it the one bundle
that could not detect a serializer dropping them.

Deterministic: the simulator is seeded and `generated_at` is pinned, so the
identity `mtrack.io.write_result` computes is stable.

    PYTHONPATH=python/src python connector/fixtures/make-curated-unknown-count-fixture.py
    PYTHONPATH=python/src python connector/fixtures/make-curated-unknown-count-fixture.py --check
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import mtrack
from mtrack import curation
from mtrack import io as mio

HERE = Path(__file__).resolve().parent
OUT = HERE / "curated-unknown-count.v1.json"
GENERATED_AT = "2026-08-02T00:00:00Z"


def build() -> str:
    movie, _gt = mtrack.synth.simulate_preset("easy", n_frames=12, seed=0)
    tracked = mtrack.track(movie)
    # Three clocks reach the written bytes and all three must be pinned, or the
    # fixture is deterministic in its science and different every run in its
    # identity: the tracked result's own timestamp, the snapshot of it the
    # curation record keeps, and the curation's `created_at`. `result_id` covers
    # them, so an unpinned one moves the digest on every regeneration and
    # `--check` can never pass.
    tracked.generated_at = GENERATED_AT

    with tempfile.TemporaryDirectory() as scratch:
        # Round-tripped WITHOUT the optional detections table, which is how a
        # result reaches a curator in practice and is the only way to reach the
        # branch that nulls the count.
        staged = Path(scratch) / "tracked-no-detections.json"
        mio.write_result(tracked, staged, include_detections=False)
        imported = mio.read_result(staged)
        assert imported.detections_present is False, (
            "the staged result still claims a detector ran; the null-count "
            "branch would not be reached"
        )

        record = curation.new_curation(imported)
        record["created_at"] = GENERATED_AT
        curated = curation.apply_curation(imported, record)
        curated.generated_at = GENERATED_AT
        written = Path(scratch) / "curated.json"
        mio.write_result(curated, written, include_detections=False)
        text = written.read_text(encoding="utf-8")

    document = json.loads(text)
    if document["summary"]["n_detections"] is not None:
        raise SystemExit(
            "mtrack.curation no longer writes a null n_detections here, so this "
            "fixture no longer covers the case it exists for."
        )
    if document.get("detections") is not None:
        raise SystemExit("the fixture unexpectedly carries a detections table.")
    return text


def _without_execution(text: str) -> dict:
    """The fixture minus params.execution, which records this machine's
    Python, numpy and pandas versions and is left out of result_id too."""
    document = json.loads(text)
    if isinstance(document.get("params"), dict):
        document["params"].pop("execution", None)
    return document


def main(argv: list[str]) -> int:
    unknown = [flag for flag in argv if flag != "--check"]
    if unknown:
        sys.stderr.write(
            f"make-curated-unknown-count-fixture: unknown option {unknown[0]}\n"
        )
        return 2
    text = build()
    if "--check" in argv:
        if not OUT.is_file():
            sys.stderr.write(f"FAIL {OUT} does not exist.\n")
            return 1
        if _without_execution(OUT.read_text(encoding="utf-8")) == _without_execution(text):
            sys.stdout.write(f"ok  {OUT} is what this generator produces\n")
            return 0
        sys.stderr.write(
            f"FAIL {OUT} is not what this generator produces.\n"
            "  Regenerate it: PYTHONPATH=python/src python "
            "connector/fixtures/make-curated-unknown-count-fixture.py\n"
        )
        return 1
    OUT.write_text(text, encoding="utf-8")
    document = json.loads(text)
    sys.stdout.write(f"Wrote {OUT}\n")
    sys.stdout.write(f"  summary.n_detections: {document['summary']['n_detections']}\n")
    sys.stdout.write(f"  n_tracks: {document['summary']['n_tracks']}\n")
    sys.stdout.write(f"  result_id: {document['result_id']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

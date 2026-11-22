"""``mtrack apply-curation`` prints the corrected answer and counts tracks plainly.

After curation every stored track is an analysed one, so the tracking run's
"N found, M analysed" read "1187 found, 1187 analysed" where the run had said
"2106 found, 1188 analysed". The curated line says kept, rejected, and how
many tracks the curation started from.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, curation, io, synth


@pytest.fixture(scope="module")
def tracked(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, int]:
    folder = tmp_path_factory.mktemp("curate")
    movie, _truth = synth.simulate(
        n_frames=10, height_px=96, width_px=96, n_microtubules=5, seed=11,
        pixel_size_um=0.107, frame_interval_s=2.0,
    )
    movie_path = folder / "comets.ome.tif"
    tifffile.imwrite(
        movie_path, np.asarray(getattr(movie, "frames", movie), dtype=np.float32),
        ome=True, metadata={"axes": "TYX"},
    )
    result_path = folder / "run.json"
    assert cli.main([
        "track", str(movie_path), "--pixel-size-um", "0.107", "--frame-interval-s", "2",
        "-o", str(result_path),
    ]) == 0

    result = io.read_result(result_path)
    rejected = int(result.track_stats["track_id"].tolist()[0])
    document = curation.new_curation(result)
    document["operations"].append(
        {"op": "reject_track", "track_id": rejected, "at": "2026-11-13T00:00:00Z"}
    )
    state = curation.replay(result, document)
    document["track_status"] = {str(rejected): state.status_of(rejected)}
    log_path = folder / "log.json"
    log_path.write_text(json.dumps(document), encoding="utf-8")
    return result_path, log_path, int(len(result.track_stats))


def test_apply_curation_counts_kept_rejected_and_analysed(
    tracked: tuple[Path, Path, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result_path, log_path, n_before = tracked
    capsys.readouterr()
    out_path = tmp_path / "curated.json"
    assert cli.main(["apply-curation", str(result_path), str(log_path), "-o", str(out_path)]) == 0
    out = capsys.readouterr().out

    curated = json.loads(out_path.read_text(encoding="utf-8"))
    kept = curated["summary"]["n_tracks_analysed"]
    assert kept == n_before - 1
    # The tracking row and the lines it wraps onto.
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("tracking "))
    end = start + 1
    while end < len(lines) and lines[end].startswith(" " * 14) and lines[end][14:15].isalnum():
        end += 1
    count_line = " ".join(" ".join(lines[start:end]).split())
    assert f"{kept} analysed tracks kept, 1 rejected of {n_before} analysed before curation" in count_line
    assert " found, " not in count_line


def test_apply_curation_prints_the_growth_line_and_the_verdict(
    tracked: tuple[Path, Path, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result_path, log_path, _n = tracked
    capsys.readouterr()
    out_path = tmp_path / "curated.json"
    assert cli.main([
        "apply-curation", str(result_path), str(log_path), "-o", str(out_path), "--verbose",
    ]) == 0
    out = capsys.readouterr().out
    curated = json.loads(out_path.read_text(encoding="utf-8"))

    assert f"verdict: {curated['qc']['verdict'].strip()}" in out
    # The growth-rate row is the written result's: its status words from
    # qc.trust, and (verbose) its trust line whole.
    trust = curated["qc"]["trust"]["growth_rate"]
    written = cli._split_trust_line(trust)
    assert written is not None
    _name, words, _phrase, _reason = written
    lines = out.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("growth rate   "))
    assert words in " ".join(" ".join(lines[index : index + 3]).split()), lines[index]
    assert f"  {trust['line']}" in lines

"""``--assay`` picks the plausible-speed band QC's ``implausible_speed`` uses.

``qc.assess`` has had per-assay bands all along, but ``mtrack.track`` never
passed one, so every run used the permissive 0.2-40 um/min band and a 5.4
um/min median passed without comment. The choice is recorded where the band
already was (``qc.assay``, ``qc.plausible_growth_um_min``), and curation keeps
it when it re-runs QC.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, curation, synth


@pytest.fixture(scope="module")
def movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    movie, _truth = synth.simulate(
        n_frames=10, height_px=96, width_px=96, n_microtubules=5, seed=11,
        pixel_size_um=0.107, frame_interval_s=2.0,
    )
    path = tmp_path_factory.mktemp("assay") / "comets.ome.tif"
    tifffile.imwrite(
        path, np.asarray(getattr(movie, "frames", movie), dtype=np.float32),
        ome=True, metadata={"axes": "TYX"},
    )
    return path


def test_the_default_band_is_unchanged(movie_path: Path) -> None:
    result = cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0, compute_hash=False)
    assert result.qc["assay"] == "unknown"
    assert list(result.qc["plausible_growth_um_min"]) == [0.2, 40.0]


def test_the_command_line_assay_reaches_the_result(movie_path: Path, tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    assert cli.main(["track", str(movie_path), "--pixel-size-um", "0.107", "--frame-interval-s", "2",
                     "--assay", "in_cell_comet", "-o", str(out)]) == 0
    qc = json.loads(out.read_text(encoding="utf-8"))["qc"]
    assert qc["assay"] == "in_cell_comet"
    assert qc["plausible_growth_um_min"] == [8.0, 30.0]
    assert qc["assay_label"] == "mammalian interphase EB comets"


def test_an_unknown_assay_name_is_refused(movie_path: Path) -> None:
    with pytest.raises(ValueError, match="assay must be one of unknown, "):
        cli.track(str(movie_path), assay="hela")


def test_curation_keeps_the_declared_band(movie_path: Path) -> None:
    result = cli.track(
        str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0,
        assay="in_cell_comet", compute_hash=False,
    )
    track_id = int(result.track_stats["track_id"].tolist()[0])
    document = curation.new_curation(result)
    document["operations"].append(
        {"op": "reject_track", "track_id": track_id, "at": "2026-11-13T00:00:00Z"}
    )
    state = curation.replay(result, document)
    document["track_status"] = {str(track_id): state.status_of(track_id)}

    curated = curation.apply_curation(result, document)
    assert curated.qc["assay"] == "in_cell_comet"
    assert list(curated.qc["plausible_growth_um_min"]) == [8.0, 30.0]

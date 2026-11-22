"""``python -m mtrack.regions``: external label images joined to a tracked run.

The command runs no segmentation model. These tests hold it to the contract the
connector's ``mt_regions`` relies on: the record names the exact tracking
result, the workbench embeds that record, the movie must be the one that was
tracked, and the stated refusals happen before anything is written.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import tifffile

import mtrack
from mtrack import regions
from mtrack.regions import CLI_LIMITS, REVIEW_STATUSES, main

from _synthetic import moving_spots_movie

PIXEL_UM = 0.1071234567  # more decimals than the result contract keeps
FRAME_S = 2.0


def write_movie(path: Path, *, seed: int = 0) -> Path:
    frames, _ = moving_spots_movie(n_frames=12, shape=(96, 128), seed=seed)
    tifffile.imwrite(
        path, frames.astype(np.float32), imagej=True,
        resolution=(1 / PIXEL_UM, 1 / PIXEL_UM),
        metadata={"axes": "TYX", "unit": "um", "finterval": FRAME_S},
    )
    return path


@pytest.fixture()
def run(tmp_path):
    movie = write_movie(tmp_path / "movie.tif")
    result = mtrack.track(movie, frame_range=(0, 10), keep_movie=True)
    result_path = tmp_path / "run.mtrack.json"
    bundle_path = tmp_path / "run.viewer.json"
    mtrack.write_result(result, result_path)
    mtrack.viewer.write_bundle(result, bundle_path)
    labels = np.zeros((96, 128), dtype=np.uint16)
    labels[:, :64] = 1
    labels[:, 64:] = 2
    labels_path = tmp_path / "cells.tif"
    tifffile.imwrite(labels_path, labels)
    return {
        "dir": tmp_path, "movie": movie, "result": result_path, "bundle": bundle_path,
        "labels": labels_path, "labels_array": labels,
        "result_id": json.loads(result_path.read_text())["result_id"],
    }


def argv(run, *extra, output="cells.regions.json", result=None, labels=None):
    return [
        "--result", str(result or run["result"]),
        "--labels", str(labels or run["labels"]),
        "--output", str(run["dir"] / output),
        "--model", "test partition", "--review-status", "manual",
        *extra,
    ]


def test_record_and_workbench_bind_to_the_tracked_result(run, capsys):
    html = run["dir"] / "cells.html"
    code = main(argv(run, "--movie", str(run["movie"]), "--html-output", str(html),
                     "--checkpoint", "v1", "--input-channel", "membrane", "--note", "frame 0"))
    assert code == 0, capsys.readouterr().err
    record = json.loads((run["dir"] / "cells.regions.json").read_text())
    assert record["schema"] == "mtrack.regions.v1"
    assert record["source_result_id"] == run["result_id"]
    assert record["labels"]["axes"] == "YX" and record["labels"]["region_ids"] == [1, 2]
    provenance = record["provenance"]
    assert provenance["model"] == "test partition" and provenance["review_status"] == "manual"
    assert provenance["checkpoint"] == "v1" and provenance["input_channel"] == "membrane"
    assert provenance["label_file"]["filename"] == "cells.tif"
    assert provenance["label_file"]["sha256"].startswith("sha256:")
    assert provenance["tracking_input"]["schema"] == "mtrack.result.v1"
    # No workstation path enters the shared record.
    assert str(run["dir"]) not in json.dumps(record)
    text = html.read_text(encoding="utf-8")
    assert f'"report_id":"{record["report_id"]}"' in text
    assert f'"source_result_id":"{run["result_id"]}"' in text
    receipt = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert receipt["report_id"] == record["report_id"]


def test_rerun_is_byte_identical(run):
    assert main(argv(run)) == 0
    first = (run["dir"] / "cells.regions.json").read_bytes()
    assert main(argv(run, "--overwrite")) == 0
    assert (run["dir"] / "cells.regions.json").read_bytes() == first


def test_viewer_bundle_names_the_same_result(run):
    assert main(argv(run, result=run["bundle"])) == 0
    record = json.loads((run["dir"] / "cells.regions.json").read_text())
    assert record["source_result_id"] == run["result_id"]
    assert record["provenance"]["tracking_input"]["schema"] == "mtrack.viewer.v1"


def test_strided_display_bundle_is_refused(run, capsys):
    bundle = json.loads(run["bundle"].read_text())
    bundle["result"]["params"]["viewer"]["frame_stride"] = 2
    strided = run["dir"] / "strided.viewer.json"
    strided.write_text(json.dumps(bundle))
    assert main(argv(run, result=strided)) == 2
    assert "every 2th frame" in capsys.readouterr().err
    assert not (run["dir"] / "cells.regions.json").exists()


def test_tyx_labels_need_confirmed_identity(run, capsys):
    stack = np.repeat(run["labels_array"][None], 10, axis=0)
    path = run["dir"] / "cells-tyx.tif"
    tifffile.imwrite(path, stack)
    assert main(argv(run, labels=path)) == 2
    assert "--temporal-identity-confirmed" in capsys.readouterr().err
    assert main(argv(run, "--temporal-identity-confirmed", labels=path)) == 0
    record = json.loads((run["dir"] / "cells.regions.json").read_text())
    assert record["labels"]["axes"] == "TYX"
    assert record["labels"]["temporal_identity_confirmed"] is True


def test_tyx_planes_follow_analysed_frames_not_source_frames(run, capsys):
    path = run["dir"] / "cells-12.tif"
    tifffile.imwrite(path, np.repeat(run["labels_array"][None], 12, axis=0))
    assert main(argv(run, "--temporal-identity-confirmed", labels=path)) == 2
    assert "one plane per analysed frame" in capsys.readouterr().err


@pytest.mark.parametrize("shape", [(96, 127), (48, 64)])
def test_wrong_label_shape_is_refused_without_resampling(run, capsys, shape):
    path = run["dir"] / "small.tif"
    tifffile.imwrite(path, np.ones(shape, dtype=np.uint16))
    assert main(argv(run, labels=path)) == 2
    assert "nearest-neighbour" in capsys.readouterr().err


def test_pickled_cellpose_style_npy_is_refused_with_export_recipe(run, capsys):
    path = run["dir"] / "cells_seg.npy"
    np.save(path, np.array({"masks": run["labels_array"]}, dtype=object), allow_pickle=True)
    assert main(argv(run, labels=path)) == 2
    message = capsys.readouterr().err
    assert "pickled" in message and "tifffile.imwrite" in message


def test_html_needs_the_movie_and_the_movie_must_match(run, tmp_path, capsys):
    html = run["dir"] / "cells.html"
    assert main(argv(run, "--html-output", str(html))) == 2
    assert "--html-output needs --movie" in capsys.readouterr().err
    other = write_movie(tmp_path / "other.tif", seed=7)
    assert main(argv(run, "--movie", str(other), "--html-output", str(html))) == 2
    assert "SHA-256" in capsys.readouterr().err
    assert not html.exists()
    assert not (run["dir"] / "cells.regions.json").exists()


def test_existing_output_and_input_aliases_are_refused(run, capsys):
    assert main(argv(run)) == 0
    assert main(argv(run)) == 2
    assert "--overwrite" in capsys.readouterr().err
    clobber = [
        "--result", str(run["result"]), "--labels", str(run["labels"]),
        "--output", str(run["result"]), "--model", "m", "--review-status", "manual",
        "--overwrite",
    ]
    assert main(clobber) == 2
    assert "same file as --result" in capsys.readouterr().err


def test_drift_corrected_result_is_refused(run, capsys):
    document = json.loads(run["result"].read_text())
    document["params"]["preprocess"]["drift"] = {"applied": True}
    document.pop("result_id")
    drifted = run["dir"] / "drifted.mtrack.json"
    drifted.write_text(json.dumps(document))
    assert main(argv(run, result=drifted)) == 2
    assert "drift-corrected" in capsys.readouterr().err


def test_review_status_vocabulary_and_limits_are_stable():
    assert REVIEW_STATUSES == ("unreviewed", "reviewed", "corrected", "manual")
    assert len(CLI_LIMITS) == 4
    joined = " ".join(CLI_LIMITS)
    for phrase in ("never replace comet coordinates", "not biological replicates",
                   "preserved identities", "ambiguous"):
        assert phrase in joined
    with pytest.raises(SystemExit):
        main(["--result", "r", "--labels", "l", "--output", "o.json",
              "--model", "m", "--review-status", "approved"])


def test_module_entry_point_runs_as_a_subprocess(run):
    src = Path(regions.__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "mtrack.regions", *argv(run, "--movie", str(run["movie"]),
                                                      "--html-output", str(run["dir"] / "c.html"))],
        capture_output=True, text=True, env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"},
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    assert "RuntimeWarning" not in completed.stderr
    assert (run["dir"] / "c.html").is_file()

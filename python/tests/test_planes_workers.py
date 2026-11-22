"""Planes run side by side give the one-worker answer, to the printed digit."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mtrack import planes

from _zstack import comet_stack, write_ome


@pytest.fixture(scope="module")
def stack_file(tmp_path_factory) -> Path:
    stack, _ = comet_stack(n_t=12, n_z=5, size=64, n_comets=9, seed=11,
                           z_centre_plane=2, z_spread_planes=0.6)
    path = tmp_path_factory.mktemp("zstack-workers") / "cells.ome.tif"
    write_ome(path, stack)
    return path


def _without_timing(report: dict, out: Path) -> str:
    """The report with clock times dropped and this run's folder written as OUT."""
    doc = {key: value for key, value in report.items() if key != "seconds"}
    doc["planes"] = [{k: v for k, v in row.items() if k != "seconds"} for row in report["planes"]]
    return json.dumps(doc, sort_keys=True).replace(str(out), "OUT")


def test_three_workers_give_the_one_worker_table_answer_and_files(stack_file, tmp_path):
    one = planes.run(stack_file, tmp_path / "one", planes="all", survey_frames=4, workers=1)
    three = planes.run(stack_file, tmp_path / "three", planes="all", survey_frames=4, workers=3)
    assert (tmp_path / "one" / "planes.csv").read_bytes() == (tmp_path / "three" / "planes.csv").read_bytes()
    assert one["best_plane"] == three["best_plane"] and one["ranked"] == three["ranked"]
    assert one["reply"] == three["reply"]
    assert _without_timing(one, tmp_path / "one") == _without_timing(three, tmp_path / "three")
    # The page is the same, bar the time it was written.
    pages = [re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "TIME",
                    Path(report["gallery_html"]).read_text(encoding="utf-8").replace(str(tmp_path / name), "OUT"))
             for report, name in ((one, "one"), (three, "three"))]
    assert pages[0] == pages[1]
    assert f"5 planes of {stack_file.name}" in pages[0]
    for row in one["planes"]:
        # Each plane's tracked result is the same file, bar the time it was made.
        mine = json.loads(Path(row["result"]).read_text(encoding="utf-8"))
        other = json.loads(Path(row["result"].replace(str(tmp_path / "one"), str(tmp_path / "three")))
                           .read_text(encoding="utf-8"))
        assert mine["summary"] == other["summary"] and mine["tracks"] == other["tracks"]
    progress = json.loads((tmp_path / "three" / "planes.json").read_text(encoding="utf-8"))
    assert progress["done"] and progress["surveyed"] == 5 and progress["tracked"] == 5


def test_the_survey_alone_gives_the_same_rows_with_three_workers(stack_file):
    assert planes.survey(stack_file, n_frames=4, workers=3) == planes.survey(stack_file, n_frames=4)


def test_the_default_is_half_the_cores_at_most_four(monkeypatch):
    for cores, expected in ((1, 1), (2, 1), (3, 1), (4, 2), (10, 4), (64, 4)):
        monkeypatch.setattr(planes.os, "cpu_count", lambda c=cores: c)
        if hasattr(planes.os, "sched_getaffinity"):
            monkeypatch.setattr(planes.os, "sched_getaffinity", lambda _pid, c=cores: set(range(c)))
        assert planes.default_workers() == expected

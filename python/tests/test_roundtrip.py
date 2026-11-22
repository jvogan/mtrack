"""Tests for ``mtrack.roundtrip`` and ``python -m mtrack synth``.

This is the first thing a new user runs, so what it *prints* is as load-bearing
as what it computes. The tests below therefore assert on the report text as well
as on the document, and they concentrate on the three ways this surface could
lie:

* comparing against the wrong truth — the ``growth_rate_um_min`` input parameter
  rather than the episodes this seed produced, or a segment filter that lets
  30 µm/min shrink rows into a growth mean;
* reporting an agreement the tracking run does not support, which is what would
  happen on the ``easy`` preset if nothing checked the QC verdict first;
* presenting one movie's agreement as the method's accuracy, with no seed and no
  spread anywhere in sight.

Kept small on purpose: every test here simulates and most also track, and the
suite has to stay runnable.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mtrack import cli, roundtrip, synth
from mtrack.types import SCHEMA_ROUNDTRIP, Result

#: Fewer microtubules than the preset, so a full round trip costs about a second
#: while still producing enough growth episodes for a mean to mean anything.
FEWER_MTS = 8


@pytest.fixture(scope="module")
def default_run(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """One full round trip on the default preset, shared by several tests."""
    directory = tmp_path_factory.mktemp("synth") / "run"
    return roundtrip.run(
        roundtrip.DEFAULT_PRESET,
        directory,
        seed=0,
        n_microtubules=FEWER_MTS,
        viewer_bundle=False,
    )


def test_the_default_preset_is_one_that_returns_a_rate() -> None:
    """``easy`` is the trap: it is sparse enough that the linker gate trips.

    A preset whose name promises the simplest case and which then reports no
    speed at all is the worst possible first impression, so the default must not
    be it. This asserts the reason rather than the name, so the day ``easy``
    stops tripping its gate the test stops objecting.
    """
    assert roundtrip.DEFAULT_PRESET in synth.PRESETS
    assert roundtrip.DEFAULT_PRESET != "easy"


def test_truth_is_the_episodes_this_seed_made_not_the_input_parameter() -> None:
    """The distribution's mean is not the mean of the draws from it."""
    params = synth.preset_params(roundtrip.DEFAULT_PRESET)
    _movie, gt = synth.simulate_preset(
        roundtrip.DEFAULT_PRESET, seed=0, n_microtubules=FEWER_MTS
    )
    rates, source = roundtrip._truth_growth_rates(gt)

    assert rates.size > 5, "too few growth episodes to test against"
    assert "episodes" in source or "growth" in source
    assert not math.isclose(
        float(rates.mean()), params.growth_rate_um_min, rel_tol=1e-9
    ), "truth came back as the input parameter, not as the realised episodes"

    # And it is the growth episodes only. Shrinkage runs 2-4x faster here, so a
    # filter that let those rows through would land far above the growth mean.
    growth = gt.segments[gt.segments["kind"] == "growth"]["speed_um_min"]
    everything = gt.segments["speed_um_min"]
    assert everything.mean() > growth.mean() + 1.0, "the fixture has no shrink rows to confuse"
    assert abs(float(rates.mean()) - float(growth.mean())) < 0.5


def test_the_round_trip_recovers_the_growth_rate(default_run: dict) -> None:
    growth = default_run["agreement"]["growth_rate_um_min"]
    assert not default_run["agreement"]["withheld_because"]
    assert growth["truth"]["mean"] == pytest.approx(15.0, abs=3.0)
    assert growth["recovered"]["mean"] == pytest.approx(growth["truth"]["mean"], rel=0.15)
    assert default_run["agreement"]["detection"]["recall"] > 0.7
    assert default_run["agreement"]["detection"]["precision"] > 0.7


def test_every_mean_carries_the_spread_it_was_measured_over(default_run: dict) -> None:
    """No agreement without an uncertainty beside it.

    A relative error of a fraction of a percent from a single movie reads as
    precision, and it is not: ``sem`` is what says so, and it has to be present
    on both sides or a reader can only check one of them.
    """
    growth = default_run["agreement"]["growth_rate_um_min"]
    for side in ("truth", "recovered"):
        stats = growth[side]
        assert stats["n"] > 1
        assert stats["sd"] > 0
        assert stats["sem"] == pytest.approx(stats["sd"] / math.sqrt(stats["n"]))
    assert isinstance(growth["difference_exceeds_standard_error"], bool)


def test_the_report_names_the_seed_and_refuses_to_generalise(default_run: dict) -> None:
    text = roundtrip.summarise(default_run)
    assert f"seed {default_run['seed']}" in text
    assert "µm/min" in text and "um/min" not in text
    # The two claims that keep a single run from being read as an accuracy.
    assert "One simulated movie" in text
    assert "resolves" in text
    # The KS p-value is always withheld, so the line names no p at all.
    shape = next(line for line in text.splitlines() if "Distribution shape" in line)
    assert default_run["agreement"]["growth_rate_um_min"]["ks_pvalue"] is None
    assert "p=" not in shape and "not reported" not in shape, shape
    assert shape.startswith("  Distribution shape: KS statistic 0."), shape


def test_a_withheld_rate_withholds_the_agreement_too() -> None:
    """When the pipeline refuses a speed, the demo must refuse the comparison.

    Since QC measures crowding within the motion linker's own prediction miss,
    ``crowded`` gives a rate (within 6% of truth), so the withheld case is a
    10 s frame interval: comets move about 20 px per frame, every simulated
    run there is withheld, and the product prints no speed. A demo
    that printed a confident agreement over that refusal would teach the
    opposite of what the tool does.
    """
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        document = roundtrip.run(
            "realistic_tirf", directory, seed=0, frame_interval_s=10.0, viewer_bundle=False
        )
    agreement = document["agreement"]
    assert agreement["withheld_because"], "a 10 s frame interval no longer withholds the rate"
    growth = agreement["growth_rate_um_min"]
    # Truth survives — it is not a measurement and nothing disowned it.
    assert growth["truth"]["mean"] > 0
    # Every recovered *rate* is null; the counts are facts about the run and stay.
    for key in ("mean", "sd", "median", "sem"):
        assert growth["recovered"][key] is None, f"recovered {key} survived the refusal"
    assert growth["recovered"]["n"] > 0
    assert growth["difference_um_min"] is None
    assert growth["ks_statistic"] is None
    assert document["recovered"]["median_speed_um_min"] is None
    assert agreement["catastrophe_per_min"]["recovered_comet_disappearances"] is None
    # The truth catastrophe frequency is truth, so it is still reported.
    assert agreement["catastrophe_per_min"]["true_spontaneous"] > 0

    text = roundtrip.summarise(document)
    assert "not reported" in text
    assert "linking_too_permissive" in text


def test_recovered_path_speed_uses_the_qc_reportable_view() -> None:
    result = Result(
        summary={
            "median_path_speed_um_min": 90.0,
            "median_speed_um_min": 90.0,
        },
        qc={
            "path_speed_report": {
                "raw_median_um_min": 90.0,
                "reportable_median_um_min": 9.0,
                "n_tracks_considered": 2,
                "n_tracks_eligible": 1,
                "n_tracks_excluded": 1,
                "n_tracks_unavailable": 0,
                "exclusion_reason": "path_speed_unreliable",
                "population_scope": "all_tracks",
            }
        },
    )

    assert roundtrip._reported_path_speed(result, []) == pytest.approx(9.0)
    assert roundtrip._reported_path_speed(result, ["withheld"]) is None


def test_the_files_are_named_by_key_not_by_prose(default_run: dict) -> None:
    """The connector matches on ``key``; ``role`` is prose and may be reworded."""
    keys = {entry["key"] for entry in default_run["files"]}
    assert {"movie", "groundtruth", "result"} <= keys
    for entry in default_run["files"]:
        assert Path(entry["path"]).is_absolute()
        assert Path(entry["path"]).exists()
        assert entry["bytes"] == Path(entry["path"]).stat().st_size


def test_the_movie_on_disk_carries_its_calibration(default_run: dict) -> None:
    """The written TIFF has to be re-feedable, which means readable calibration."""
    from mtrack.io import load_movie

    movie_path = next(e["path"] for e in default_run["files"] if e["key"] == "movie")
    reloaded = load_movie(movie_path, compute_hash=False)
    assert reloaded.calib.source == "metadata"
    assert reloaded.calib.pixel_size_um == pytest.approx(
        default_run["movie"]["pixel_size_um"]
    )
    assert reloaded.calib.frame_interval_s == pytest.approx(
        default_run["movie"]["frame_interval_s"]
    )


def test_strip_calibration_gives_three_states_from_one_set_of_pixels(
    tmp_path: Path,
) -> None:
    """Refusal, the right answer, and a wrong one nothing can flag.

    The third state is the point. It is checked for two things: that the rate
    scales with the pixel size exactly as the arithmetic says it must, and that
    the QC flags are the same ones the correct run raised — because if a future
    flag ever did catch a wrong calibration, this text would have to stop saying
    nothing can.
    """
    document = roundtrip.run(
        "realistic_tirf",
        tmp_path / "cal",
        seed=0,
        n_microtubules=8,
        viewer_bundle=False,
        strip_calibration=True,
    )
    experiment = document["calibration_experiment"]
    states = {state["state"]: state for state in experiment["states"]}
    assert set(states) == {
        "no_calibration", "correct_calibration", "wrong_pixel_size"
    }

    assert states["no_calibration"]["withheld_because"]
    assert states["no_calibration"]["median_speed_um_min"] is None

    correct = states["correct_calibration"]["median_speed_um_min"]
    wrong = states["wrong_pixel_size"]["median_speed_um_min"]
    assert correct is not None and wrong is not None
    assert experiment["wrong_over_correct"] == pytest.approx(
        roundtrip.WRONG_PIXEL_SIZE_FACTOR, rel=0.1
    )
    assert experiment["flags_identical_to_correct"] is True

    # Same pixels in both movies: only the metadata differs.
    import tifffile

    calibrated = next(e["path"] for e in document["files"] if e["key"] == "movie")
    stripped = next(
        e["path"] for e in document["files"] if e["key"] == "movie_uncalibrated"
    )
    assert np.array_equal(tifffile.imread(calibrated), tifffile.imread(stripped))

    text = roundtrip.summarise(document)
    assert "THREE ANSWERS" in text
    assert "Calibration is an input" in text


def test_strip_calibration_refuses_to_run_without_tracking(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="three tracking runs"):
        roundtrip.run(
            "easy", tmp_path / "no", do_track=False, strip_calibration=True
        )


def test_the_document_is_strict_json_and_round_trips(
    default_run: dict, tmp_path: Path
) -> None:
    path = roundtrip.write_document(default_run, tmp_path / "synth.json")
    reloaded = json.loads(path.read_text())
    assert reloaded["schema"] == SCHEMA_ROUNDTRIP
    assert reloaded["seed"] == default_run["seed"]
    # `allow_nan=False` in the writer means a NaN anywhere would have raised, so
    # a document that got here is parseable by a strict JSON reader.
    assert "NaN" not in path.read_text()
    with pytest.raises(FileExistsError):
        roundtrip.write_document(default_run, path)


def test_two_runs_of_one_command_agree_on_every_measurement(tmp_path: Path) -> None:
    """The determinism rule, checked at exactly the granularity it holds.

    ``movie.tif`` is byte-identical and every measurement matches. Three things
    legitimately differ and are excluded here rather than glossed over: the
    receipt's own timestamp, the directory each run was given, and the result
    document's digest — ``mtrack.result.v1`` embeds its own ``generated_at``, so
    its bytes vary while its ``result_id`` does not. That identity is what the
    test compares, because it is the one that means "the same science".
    """
    import hashlib

    runs = [
        roundtrip.run("easy", tmp_path / f"run{index}", seed=5, viewer_bundle=False)
        for index in (0, 1)
    ]
    digests = [
        hashlib.sha256(
            Path(next(e["path"] for e in run["files"] if e["key"] == "movie")).read_bytes()
        ).hexdigest()
        for run in runs
    ]
    assert digests[0] == digests[1], "the same seed rendered different pixels"
    assert runs[0]["recovered"]["result_id"] == runs[1]["recovered"]["result_id"]

    for run in runs:
        run.pop("generated_at")
        for entry in run["files"]:
            entry["path"] = Path(entry["path"]).name
            if entry["key"] == "result":
                entry.pop("sha256")
    assert runs[0] == runs[1]


@pytest.mark.parametrize("inside_cwd", [False, True], ids=["absolute", "relative"])
def test_the_cli_writes_the_receipt_and_prints_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, inside_cwd: bool,
) -> None:
    output = tmp_path / "cli"
    cwd = tmp_path if inside_cwd else tmp_path / "working"
    cwd.mkdir(exist_ok=True)
    monkeypatch.chdir(cwd)
    displayed = Path("cli") if inside_cwd else output
    code = cli.main([
        "synth", "--preset", "easy", "--seed", "3",
        "--no-viewer-bundle", "--output-dir", str(output),
    ])
    assert code == 0
    receipt = output / "synth.json"
    assert receipt.exists()
    document = json.loads(receipt.read_text())
    assert document["schema"] == SCHEMA_ROUNDTRIP
    assert document["preset"] == "easy"
    assert document["seed"] == 3
    assert document["seed_source"] == "supplied"

    printed = capsys.readouterr().out
    assert "mtrack synth" in printed
    # The folder once, then the file names; the next step names the movie.
    assert f"wrote {displayed}{os.sep}\n" in printed
    assert "movie.tif (" in printed and "· synth.json" in printed
    assert f"next: mtrack track {displayed / 'movie.tif'} --html review.html\n" in printed


def test_the_cli_refuses_to_overwrite_a_previous_run(tmp_path: Path) -> None:
    directory = str(tmp_path / "twice")
    assert cli.main([
        "synth", "--preset", "easy", "--seed", "3", "--no-track",
        "--output-dir", directory,
    ]) == 0
    assert cli.main([
        "synth", "--preset", "easy", "--seed", "3", "--no-track",
        "--output-dir", directory,
    ]) == 2
    assert cli.main([
        "synth", "--preset", "easy", "--seed", "3", "--no-track", "--overwrite",
        "--output-dir", directory,
    ]) == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock regression")
def test_concurrent_public_runs_honour_no_overwrite_after_locked_preflight(
    tmp_path: Path,
) -> None:
    script = """
import sys
import time
from pathlib import Path
import mtrack.roundtrip as roundtrip

root = Path(sys.argv[1])
writer = sys.argv[2]

def stage(_preset, directory, **_kwargs):
    files = []
    for name in ("movie.tif", "groundtruth.json"):
        path = directory / name
        path.write_text(writer, encoding="utf-8")
        files.append({"path": str(path)})
    (root / f"ready-{writer}").write_text("1", encoding="utf-8")
    while not all((root / f"ready-{name}").exists() for name in ("A", "B")):
        time.sleep(0.005)
    return {"files": files}

roundtrip._run_into_directory = stage
try:
    roundtrip.run(
        "easy", root, do_track=False, viewer_bundle=False, overwrite=False
    )
except FileExistsError:
    print("CONFLICT")
else:
    print("COMMITTED")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.fspath(Path(roundtrip.__file__).resolve().parents[1])
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, os.fspath(tmp_path), writer],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for writer in ("A", "B")
    ]
    outcomes = [process.communicate(timeout=20) for process in processes]

    assert all(process.returncode == 0 for process in processes), outcomes
    assert sorted(stdout.strip() for stdout, _stderr in outcomes) == [
        "COMMITTED",
        "CONFLICT",
    ]
    assert all(stderr == "" for _stdout, stderr in outcomes)
    movie = (tmp_path / "movie.tif").read_text(encoding="utf-8")
    truth = (tmp_path / "groundtruth.json").read_text(encoding="utf-8")
    assert movie == truth
    assert movie in {"A", "B"}


def test_public_run_preserves_every_prior_artifact_when_staging_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "run"
    directory.mkdir()
    old = {
        directory / "movie.tif": b"previous movie\n",
        directory / "groundtruth.json": b"previous truth\n",
        directory / "result.json": b"previous result\n",
    }
    for path, payload in old.items():
        path.write_bytes(payload)

    monkeypatch.setattr(
        synth,
        "write_groundtruth",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("injected ground-truth write failure")
        ),
    )
    with pytest.raises(OSError, match="injected ground-truth"):
        roundtrip.run(
            "easy", directory, seed=3, do_track=False, overwrite=True
        )

    assert {path: path.read_bytes() for path in old} == old
    assert not list(directory.glob(".mtrack-synth-stage-*"))
    assert not list(directory.glob(".*.rollback"))


def test_synth_cli_rolls_back_when_its_receipt_cannot_be_serialised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    directory = tmp_path / "cli"
    directory.mkdir()
    old = {
        directory / "movie.tif": b"previous movie\n",
        directory / "groundtruth.json": b"previous truth\n",
        directory / "synth.json": b"previous receipt\n",
    }
    for path, payload in old.items():
        path.write_bytes(payload)
    monkeypatch.setattr(
        roundtrip,
        "write_document",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("injected receipt write failure")
        ),
    )

    assert cli.main(
        [
            "synth",
            "--preset",
            "easy",
            "--seed",
            "3",
            "--no-track",
            "--overwrite",
            "--output-dir",
            str(directory),
        ]
    ) == 2
    captured = capsys.readouterr()
    assert "error: injected receipt write failure" in captured.err
    assert "wrote " not in captured.out
    assert {path: path.read_bytes() for path in old} == old
    assert not list(directory.glob(".mtrack-synth-stage-*"))


def test_no_track_overwrite_retires_stale_optional_artifacts(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "cli"
    directory.mkdir()
    stale = [
        name
        for name in roundtrip._ALL_OUTPUT_NAMES
        if name not in {"movie.tif", "groundtruth.json", "synth.json"}
    ]
    for name in stale:
        (directory / name).write_bytes(b"stale prior-run artifact\n")

    assert cli.main(
        [
            "synth",
            "--preset",
            "easy",
            "--seed",
            "3",
            "--no-track",
            "--overwrite",
            "--output-dir",
            str(directory),
        ]
    ) == 0

    assert (directory / "movie.tif").is_file()
    assert (directory / "groundtruth.json").is_file()
    assert (directory / "synth.json").is_file()
    assert not any((directory / name).exists() for name in stale)
    assert not list(directory.glob(".mtrack-synth-stage-*"))


def test_run_refuses_a_hardlinked_output_even_with_overwrite(tmp_path: Path) -> None:
    victim = tmp_path / "unrelated.tif"
    victim.write_bytes(b"unrelated microscope data")
    directory = tmp_path / "run"
    directory.mkdir()
    output = directory / "movie.tif"
    os.link(victim, output)

    with pytest.raises(FileExistsError, match="multiply-linked"):
        roundtrip.run(
            "easy", directory, seed=3, do_track=False, overwrite=True
        )

    assert victim.read_bytes() == b"unrelated microscope data"
    assert output.samefile(victim)


def test_run_refuses_a_dangling_output_symlink(tmp_path: Path) -> None:
    directory = tmp_path / "run"
    directory.mkdir()
    victim = tmp_path / "unrelated-target.tif"
    output = directory / "movie.tif"
    output.symlink_to(victim)

    with pytest.raises(FileExistsError, match="symlink"):
        roundtrip.run(
            "easy", directory, seed=3, do_track=False, overwrite=True
        )

    assert output.is_symlink()
    assert not victim.exists()


@pytest.mark.parametrize("leaf_kind", ["hardlink", "dangling_symlink"])
def test_synth_cli_refuses_unsafe_output_leaves(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    leaf_kind: str,
) -> None:
    directory = tmp_path / "cli"
    directory.mkdir()
    victim = tmp_path / "unrelated-target.tif"
    output = directory / "movie.tif"
    if leaf_kind == "hardlink":
        victim.write_bytes(b"unrelated microscope data")
        os.link(victim, output)
    else:
        output.symlink_to(victim)

    code = cli.main(
        [
            "synth",
            "--preset",
            "easy",
            "--seed",
            "3",
            "--no-track",
            "--overwrite",
            "--output-dir",
            str(directory),
        ]
    )

    assert code == 2
    assert "refusing" in capsys.readouterr().err
    if leaf_kind == "hardlink":
        assert victim.read_bytes() == b"unrelated microscope data"
        assert output.samefile(victim)
    else:
        assert output.is_symlink()
        assert not victim.exists()


def test_the_parser_default_matches_the_module_that_owns_it() -> None:
    """The help text and the constant must not drift apart."""
    parser = cli._build_parser()
    action = next(
        a for a in parser._subparsers._group_actions[0].choices["synth"]._actions
        if a.dest == "preset"
    )
    assert action.default == roundtrip.DEFAULT_PRESET


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))

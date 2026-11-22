"""Tests for ``python -m mtrack track``.

Exercise the command the connector runs, including bundle writes and detection
omission. General CLI fixtures use OME-TIFF with explicit ``TYX`` metadata.
Dedicated tests specify axes for NumPy arrays.
"""

from __future__ import annotations

import json
import re
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import tifffile

from mtrack import cli, synth
from mtrack.types import (
    COMET_MEASUREMENT_COLUMNS,
    Calibration,
    Flag,
    Movie,
    Result,
    SourceMeta,
)

N_FRAMES = 10


@pytest.fixture(scope="module")
def movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A tiny movie with explicit time-axis metadata for general CLI tests."""
    movie, _truth = synth.simulate(
        n_frames=N_FRAMES,
        height_px=96,
        width_px=96,
        n_microtubules=5,
        seed=11,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
    )
    frames = np.asarray(getattr(movie, "frames", movie), dtype=np.float32)
    assert frames.shape[0] == N_FRAMES
    path = tmp_path_factory.mktemp("cli") / "comets.ome.tif"
    tifffile.imwrite(path, frames, ome=True, metadata={"axes": "TYX"})
    return path


def run(*argv: str) -> int:
    return cli.main(["track", *argv])


@pytest.mark.parametrize("frame_args", [[], ["--frames", "0:3"]])
def test_video_without_extra_prints_one_install_line(tmp_path, monkeypatch, capsys, frame_args):
    import sys

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)
    monkeypatch.setitem(sys.modules, "av", None)
    path = tmp_path / "movie.mp4"
    path.write_bytes(b"\x00" * 512)
    output = tmp_path / "result.json"
    assert run(str(path), "-o", str(output), *frame_args) == 3
    assert capsys.readouterr().err.splitlines() == [
        "error: Reading movie.mp4 needs a video backend. "
        "From the checkout, run python -m pip install -e 'python[video]'."
    ]
    assert not output.exists()


def test_top_level_help_describes_tracking_and_kymographs(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    help_text = capsys.readouterr().out
    assert "Analyze microtubule and EB-comet microscopy movies." in help_text
    assert "kymograph" in help_text
    assert "kymograph-apply-review" in help_text


def test_track_cli_parses_and_bounds_stack_interpretation(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = cli._build_parser().parse_args(
        ["track", "movie.npy", "--z", "2", "--axes", "tzyx"]
    )
    assert parsed.z == 2
    assert parsed.axes == "TZYX"

    for flag, value in (("--z", "-1"), ("--axes", "TZYYX")):
        with pytest.raises(SystemExit) as stopped:
            cli._build_parser().parse_args(["track", "movie.npy", flag, value])
        assert stopped.value.code == 2
    error_text = capsys.readouterr().err
    assert "nonnegative integer" in error_text
    assert "exactly one Y and one X" in error_text

    captured: dict[str, Any] = {}
    class StopAfterCapture(Exception):
        pass

    def capture_track(source: Any, **kwargs: Any) -> Any:
        captured["source"] = source
        captured.update(kwargs)
        raise StopAfterCapture

    monkeypatch.setattr(cli, "track", capture_track)
    with pytest.raises(StopAfterCapture):
        cli.main(
            [
                "track",
                "movie.npy",
                "--z",
                "2",
                "--axes",
                "tzyx",
                "--marker-mode",
                "labelled_tip",
            ]
        )
    assert captured["source"] == "movie.npy"
    assert captured["z"] == 2
    assert captured["axes"] == "TZYX"
    assert captured["comet_mode"] is False
    assert captured["method"] == "dog"
    assert captured["_marker_mode_asserted_by_cli"] is True

    # Omitted, the marker is judged from the image, so the parser leaves
    # it unset rather than assuming comets.
    parsed_default = cli._build_parser().parse_args(["track", "movie.npy"])
    assert parsed_default.marker_mode is None
    assert parsed_default.method == "dog"


def test_every_entry_point_defaults_to_the_same_detector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check that Python and both CLI marker modes use the same default detector and
    honor an explicit method.
    """
    import inspect

    assert cli.DEFAULT_METHOD == "dog"
    assert (
        inspect.signature(cli.track).parameters["method"].default
        == cli.DEFAULT_METHOD
    )

    captured: list[str] = []

    class StopAfterCapture(Exception):
        pass

    def capture_track(_source: Any, **kwargs: Any) -> Any:
        captured.append(kwargs["method"])
        raise StopAfterCapture

    monkeypatch.setattr(cli, "track", capture_track)
    for argv in (
        ["track", "movie.npy"],
        ["track", "movie.npy", "--marker-mode", "comet"],
        ["track", "movie.npy", "--marker-mode", "labelled_tip"],
        ["track", "movie.npy", "--method", "steerable"],
    ):
        with pytest.raises(StopAfterCapture):
            cli.main(argv)
    assert captured == ["dog", "dog", "dog", "steerable"]


def test_tip_coordinates_are_refused_without_the_steerable_detector(
    movie_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """DoG reports no plus end, so a tip fit is refused before detection runs.

    Left to dynamics, the same request failed only after detection and linking,
    inside the optional-stage guard, which reported it as a warning.
    """
    detected: list[bool] = []

    def spy_detect(*args: Any, **kwargs: Any) -> Any:
        detected.append(True)
        raise AssertionError("detection ran before the request was refused")

    monkeypatch.setattr(cli, "_detect_spots", spy_detect)
    with pytest.raises(ValueError, match="only method='steerable' produces"):
        cli.track(str(movie_path), coordinate_source="tip", compute_hash=False)
    assert run(str(movie_path), "--coordinate-source", "tip") == 2
    error = capsys.readouterr().err
    assert error.startswith("error: coordinate_source='tip' needs a plus-end")
    assert "--method steerable" in error
    assert "Traceback" not in error
    assert detected == []


def test_steerable_tip_coordinates_reach_dynamics_through_track() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    result = cli.track(
        movie, method="steerable", coordinate_source="tip", compute_hash=False
    )
    contract = result.params["measurement_contract"]
    assert contract["detector_method"] == "steerable"
    assert contract["coordinate_source"] == "tip"
    assert contract["coordinate_source_used"] == "tip"
    assert not any(
        entry.startswith("dynamics") for entry in result.params["stages_skipped"]
    )

    auto = cli.track(movie, coordinate_source="auto", compute_hash=False)
    assert auto.params["measurement_contract"]["detector_method"] == "dog"
    assert auto.params["measurement_contract"]["coordinate_source_used"] == (
        "centroid"
    )


@pytest.mark.parametrize("bad", ["0", "-1", "1.5", "many"])
@pytest.mark.parametrize(
    "argv",
    [
        ["track", "movie.npy"],
        ["kymograph", "movie.npy", "--mode", "line"],
    ],
)
def test_max_frames_is_a_positive_integer_count(argv, bad, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli._build_parser().parse_args([*argv, "--max-frames", bad])
    assert stopped.value.code == 2
    assert "positive integer" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["track", "movie.npy"],
        ["kymograph", "movie.npy", "--mode", "line"],
    ],
)
def test_max_frames_accepts_the_single_frame_boundary(argv):
    parsed = cli._build_parser().parse_args([*argv, "--max-frames", "1"])
    assert parsed.max_frames == 1


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_marker_mode_changes_reported_dynamics_and_records_cli_assertion() -> None:
    """The same reversible tip path must expose the modality trust boundary."""
    height = width = 96
    yy, xx = np.mgrid[:height, :width]
    tip_x = np.r_[
        np.linspace(20.0, 60.0, 15),
        np.linspace(57.0, 25.0, 15),
    ]
    movie = np.stack(
        [
            1.0
            + 50.0
            * np.exp(-((xx - x_pos) ** 2 + (yy - 48.0) ** 2) / (2.0 * 1.5**2))
            for x_pos in tip_x
        ]
    ).astype(np.float32)
    common = {
        "pixel_size_um": 0.1,
        "frame_interval_s": 2.0,
        "method": "dog",
        "sigma_px": 1.5,
        "threshold_snr": 8.0,
        "min_separation_px": 2.0,
        "edge_margin_px": 2.0,
        "auto_params": False,
        "link_method": "lap_brownian",
        "max_distance_px": 6.0,
        "max_gap_frames": 4,
        "min_track_length_frames": 4,
        "compute_hash": False,
        "axes": "TYX",
    }

    comet = cli.track(movie, comet_mode=True, **common)
    labelled = cli.track(
        movie,
        comet_mode=False,
        orientation_source="first_phase",
        _marker_mode_asserted_by_cli=True,
        **common,
    )

    for field in (
        "shrink_rate_um_min",
        "rescue_freq_per_min",
        "dynamicity_um_min",
    ):
        assert comet.summary[field] is None
        assert labelled.summary[field] is not None
    assert comet.summary["catastrophe_freq_per_min"]["point"] is None
    assert isinstance(labelled.summary["catastrophe_freq_per_min"]["point"], float)
    assert (
        comet.summary["median_path_speed_um_min"]
        == comet.summary["median_speed_um_min"]
    )
    # Exercise the formatter independently of whether this reversible fixture's
    # phase classifier happens to resolve a growth segment.
    comet.summary["growth_rate_um_min"] = {"median": 12.3}
    comet.flags = [
        flag for flag in comet.flags if flag.code != "linking_too_permissive"
    ]
    # A reversible tip retraces its path, which the comet-mode zigzag measure
    # counts as undirected; clear it so only the formatter is under test.
    comet.qc["fraction_tracks_path_speed_unreliable"] = 0.0
    # The printed status comes from qc.trust, built from the flags QC saw;
    # flags edited by hand need the block rebuilt from them.
    comet.qc.pop("trust", None)
    report = cli._summarise(comet)
    assert "growth rate   12.30 µm/min" in report
    assert "median speed:" not in report
    assert "path speed" not in report, (
        "the noise-sensitive path descriptor displaced the fitted growth headline"
    )

    comet_codes = {flag.code for flag in comet.flags}
    labelled_codes = {flag.code for flag in labelled.flags}
    assert "segments_from_comets" in comet_codes
    assert "labelled_tip_mode_asserted" not in comet_codes
    assert "segments_from_comets" not in labelled_codes
    assert "labelled_tip_mode_asserted" in labelled_codes
    assert labelled.params["dynamics"]["marker_mode_source"] == "cli_argument"
    assert comet.params["dynamics"]["max_internal_gap_frames"] == 4
    assertion_message = next(
        flag.message
        for flag in labelled.flags
        if flag.code == "labelled_tip_mode_asserted"
    )
    assert "imaging modality is unchecked" in assertion_message
    assert "EB comets cannot establish shrinkage, rescue or catastrophe" in assertion_message

    library = cli.track(
        movie, comet_mode=False, orientation_source="first_phase", **common
    )
    assert "labelled_tip_mode_asserted" not in {flag.code for flag in library.flags}
    assert "marker_mode_source" not in library.params["dynamics"]


def test_labelled_tip_defaults_to_withheld_dynamics_without_polarity() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    result = cli.track(
        movie,
        comet_mode=False,
        method="dog",
        pixel_size_um=0.1,
        frame_interval_s=2.0,
        compute_hash=False,
    )
    assert result.segments.empty
    assert result.params["dynamics"]["status"] == "skipped"
    assert result.params["dynamics"]["orientation_source"] == "unresolved"
    assert result.params["measurement_contract"]["dynamics_status"] == "withheld"
    assert "orientation_unresolved" in {flag.code for flag in result.flags}


def test_track_cli_forwards_explicit_dynamics_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class StopAfterCapture(Exception):
        pass

    def capture_track(source: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        raise StopAfterCapture

    monkeypatch.setattr(cli, "track", capture_track)
    with pytest.raises(StopAfterCapture):
        cli.main(
            [
                "track", "movie.npy",
                "--marker-mode", "labelled_tip",
                "--coordinate-source", "tip",
                "--dynamics-projection", "net",
                "--orientation-source", "explicit_vector",
                "--growth-direction-yx", "1,-2",
                "--pause-speed-um-min", "0.7",
                "--n-sigma-pause", "3",
                "--min-displacement-um", "0.2",
                "--min-segment-frames", "4",
                "--max-internal-gap-frames", "1",
                "--penalty-scale", "4",
            ]
        )
    assert captured["method"] == "dog"
    assert captured["coordinate_source"] == "tip"
    assert captured["projection"] == "net"
    assert captured["orientation_source"] == "explicit_vector"
    assert captured["growth_direction_yx"] == (1.0, -2.0)
    assert captured["pause_speed_um_min"] == 0.7
    assert captured["n_sigma_pause"] == 3.0
    assert captured["min_displacement_um"] == 0.2
    assert captured["min_segment_frames"] == 4
    assert captured["max_internal_gap_frames"] == 1
    assert captured["penalty_scale"] == 4.0


def test_a_result_alone_carries_no_imagery(movie_path: Path, tmp_path: Path) -> None:
    """Which is the whole reason ``--viewer-bundle`` has to be asked for.

    A viewer given only this document draws its overlay over an empty layer, and
    that looks enough like a working render to be quoted from.
    """
    result_path = tmp_path / "r.json"
    assert run("--output", str(result_path), "--", str(movie_path)) == 0
    document = read(result_path)
    assert document["schema"] == "mtrack.result.v1"
    assert "movie" not in document
    assert not (tmp_path / "r.viewer.json").exists()


def test_the_viewer_bundle_carries_the_frames(movie_path: Path, tmp_path: Path) -> None:
    result_path = tmp_path / "r.json"
    bundle_path = tmp_path / "r.viewer.json"
    assert run(
        "--output", str(result_path),
        "--viewer-bundle", str(bundle_path),
        "--", str(movie_path),
    ) == 0

    bundle = read(bundle_path)
    assert bundle["schema"] == "mtrack.viewer.v1"
    # The flag's real job: it is what sets ``keep_movie``, so this is the
    # assertion that the frames survived the run.
    assert bundle["movie"] is not None
    assert bundle["movie"]["n_frames"] == N_FRAMES
    assert len(bundle["movie"]["sheets"]) >= 1
    assert bundle["movie"]["bytes"] > 0
    assert bundle["result"]["schema"] == "mtrack.result.v1"
    # Both documents describe one run.
    assert bundle["result"]["source"] == read(result_path)["source"]


def test_the_bundle_can_be_written_without_a_result(movie_path: Path, tmp_path: Path) -> None:
    bundle_path = tmp_path / "only.viewer.json"
    assert run("--viewer-bundle", str(bundle_path), "--", str(movie_path)) == 0
    assert read(bundle_path)["movie"]["n_frames"] == N_FRAMES


def test_no_detections_reaches_the_bundle_too(movie_path: Path, tmp_path: Path) -> None:
    """``--no-detections`` is a size control, and the bundle is the larger file.

    Honouring it for the result alone produced the surprising pair of a small
    result beside a bundle carrying every detection — and it is the bundle the
    viewer loads, so the flag did nothing for the thing it was reached for.
    """
    kept_result, kept_bundle = tmp_path / "kept.json", tmp_path / "kept.viewer.json"
    assert run(
        "--output", str(kept_result),
        "--viewer-bundle", str(kept_bundle),
        "--", str(movie_path),
    ) == 0
    assert read(kept_result)["detections"], "the run detected nothing, so this proves nothing"
    assert read(kept_bundle)["result"]["detections"]

    bare_result, bare_bundle = tmp_path / "bare.json", tmp_path / "bare.viewer.json"
    assert run(
        "--output", str(bare_result),
        "--viewer-bundle", str(bare_bundle),
        "--no-detections",
        "--", str(movie_path),
    ) == 0
    # Both surfaces share the canonical result serializer: null means the
    # optional table was deliberately omitted, rather than measured as empty.
    assert read(bare_result).get("detections") is None
    assert read(bare_bundle)["result"].get("detections") is None
    # The imagery is unaffected: this drops a table, not the frames.
    assert read(bare_bundle)["movie"]["n_frames"] == N_FRAMES
    assert bare_bundle.stat().st_size < kept_bundle.stat().st_size


def test_a_frame_range_limits_what_is_read(movie_path: Path, tmp_path: Path) -> None:
    bundle_path = tmp_path / "short.viewer.json"
    assert run(
        "--viewer-bundle", str(bundle_path),
        "--frames", "0:4",
        "--", str(movie_path),
    ) == 0
    assert read(bundle_path)["movie"]["n_frames"] == 4


def test_calibration_comes_from_the_arguments_when_given(movie_path: Path, tmp_path: Path) -> None:
    """A ``.npy`` carries no metadata, so this is the uncalibrated path.

    Passing the two numbers must move the recorded calibration off ``assumed``;
    omitting them must leave the flag standing rather than quietly inventing a
    scale.
    """
    assumed = tmp_path / "assumed.json"
    assert run("--output", str(assumed), "--", str(movie_path)) == 0
    document = read(assumed)
    assert document["source"]["calibration_source"] == "assumed"
    assert any(flag["code"] == "no_calibration" for flag in document["qc"]["flags"])

    stated = tmp_path / "stated.json"
    assert run(
        "--output", str(stated),
        "--pixel-size-um", "0.107",
        "--frame-interval-s", "2.0",
        "--", str(movie_path),
    ) == 0
    document = read(stated)
    assert document["source"]["pixel_size_um"] == pytest.approx(0.107)
    assert document["source"]["frame_interval_s"] == pytest.approx(2.0)
    assert document["source"]["calibration_source"] != "assumed"
    assert not any(flag["code"] == "no_calibration" for flag in document["qc"]["flags"])


def test_dynamics_is_explicitly_skipped_without_both_calibration_axes(
    movie_path: Path,
) -> None:
    result = cli.track(
        str(movie_path),
        pixel_size_um=None,
        frame_interval_s=2.0,
        compute_hash=False,
    )

    assert result.segments.empty
    assert result.params["dynamics"]["status"] == "skipped"
    assert result.params["dynamics"]["pixel_size_calibration"] == "assumed"
    assert result.params["dynamics"]["frame_interval_calibration"] == "user"
    assert result.summary["median_speed_um_min"] is None
    assert result.summary["mean_track_duration_s"] is not None
    assert any(
        "dynamics (calibration incomplete" in reason
        for reason in result.params["stages_skipped"]
    )
    assert "pixel size" in result.qc["dynamics_skipped_reason"]
    assert any(
        flag.code == "dynamics_skipped_no_calibration"
        for flag in result.flags
    )


def test_unknown_time_axis_nulls_both_human_facing_time_aggregates(
    movie_path: Path,
) -> None:
    result = cli.track(
        str(movie_path),
        pixel_size_um=0.107,
        frame_interval_s=None,
        run_dynamics=False,
        compute_hash=False,
    )

    assert result.qc["pixel_size_calibration"] == "user"
    assert result.qc["frame_interval_calibration"] == "assumed"
    assert result.summary["median_speed_um_min"] is None
    assert result.summary["mean_track_duration_s"] is None


@pytest.mark.parametrize(
    ("pixel_size_um", "frame_interval_s", "missing"),
    [
        (None, 2.0, "pixel size"),
        (0.107, None, "frame interval"),
        (None, None, "pixel size and frame interval"),
    ],
)
def test_physical_speed_gate_requires_both_calibration_axes(
    movie_path: Path,
    pixel_size_um: float | None,
    frame_interval_s: float | None,
    missing: str,
) -> None:
    with pytest.raises(
        ValueError,
        match=missing,
    ):
        cli.track(
            str(movie_path),
            pixel_size_um=pixel_size_um,
            frame_interval_s=frame_interval_s,
            max_speed_um_min=20.0,
            compute_hash=False,
        )


def test_steerable_tip_survives_product_write_read_and_score(tmp_path: Path) -> None:
    """Exercise the actual CLI pipeline, not a linker assembled by the test."""
    from mtrack import io, validate

    movie, truth = synth.simulate_preset("easy", n_frames=12)
    result = cli.track(
        movie,
        method="steerable",
        threshold_snr=8.0,
        auto_params=False,
        run_dynamics=False,
        run_qc=False,
        compute_hash=False,
    )
    expected = {
        "tip_y_px",
        "tip_x_px",
        "comet_halfmax_extent_px",
        "comet_front_halfwidth_px",
        "comet_rear_halfwidth_px",
        "tip_direction_asymmetry",
        "comet_length_px",
    }
    assert expected <= set(result.detections.columns)
    assert expected <= set(result.points.columns)
    # Every comet measurement but score, which only another detector supplies.
    assert result.params["link"]["carry_columns"] == [
        c for c in COMET_MEASUREMENT_COLUMNS if c != "score"
    ]

    path = io.write_result(result, tmp_path / "steerable-result.json")
    reopened = io.read_result(path)
    assert expected <= set(reopened.detections.columns)
    assert expected <= set(reopened.points.columns)
    score = validate.score(reopened, truth, position="tip")
    assert score["config"]["pred_position_used"] == "tip"
    assert np.isfinite(score["detection"]["rmse_px"])


def test_an_unreadable_microscope_file_is_refused_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without its reader, or with bytes the reader rejects, one line names the format.

    It is an answer about the file, so it exits with the answer status.
    """
    fake = tmp_path / "acquisition.nd2"
    fake.write_bytes(b"\0" * 64)
    assert run("--output", str(tmp_path / "out.json"), "--", str(fake)) == 3
    error = capsys.readouterr().err
    assert error.startswith("error: acquisition.nd2 ")
    assert "Nikon ND2" in error
    assert "Traceback" not in error


def test_a_missing_movie_reports_the_path_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.tif"
    assert run("--", str(missing)) == 2
    error = capsys.readouterr().err
    assert error == f"error: No such movie: {missing}\n"
    assert "Traceback" not in error


def _curation_log(
    result_path: Path,
    n_reject: int = 2,
    track_ids: list[int] | None = None,
) -> tuple[dict[str, Any], list[int]]:
    """Build a curation log rejecting the first tracks of a written result.

    Built through ``curation`` rather than hand-written so the fixture cannot
    drift away from the document the viewer actually exports; ``apply-curation``
    refuses a log whose declared verdicts disagree with its operations, and a
    hand-written one is exactly the file that trips it.
    """
    from mtrack import curation, io

    result = io.read_result(result_path)
    ids = [int(t) for t in result.track_stats["track_id"].tolist()]
    rejected = list(track_ids) if track_ids is not None else ids[:n_reject]
    document = curation.new_curation(result)
    for track_id in rejected:
        document["operations"].append(
            {"op": "reject_track", "track_id": track_id, "at": "2026-07-27T00:00:00Z"}
        )
    state = curation.replay(result, document)
    document["track_status"] = {str(k): state.status_of(k) for k in rejected}
    return document, rejected


def test_apply_curation_recomputes_the_numbers(movie_path: Path, tmp_path: Path) -> None:
    """Replay an exported curation log through the CLI. Confirm that the drop-rejected
    output reports the curated population.
    """
    from mtrack import curation

    result_path = tmp_path / "run.json"
    assert run(
        str(movie_path),
        "--pixel-size-um", "0.107",
        "--frame-interval-s", "2.0",
        "-o", str(result_path),
    ) == 0
    # Reject the fastest track. Rejecting an arbitrary pair can leave the median
    # where it was (with DoG on this movie, tracks 0 and 1 straddle track 2's
    # speed exactly), and then the last assertion would test the fixture rather
    # than the command.
    speeds = {
        int(track["id"]): float(track["mean_speed_um_min"])
        for track in read(result_path)["tracks"]
    }
    assert len(speeds) >= 2
    fastest = max(speeds, key=lambda track_id: speeds[track_id])
    document, rejected = _curation_log(result_path, track_ids=[fastest])
    log_path = tmp_path / "edits.json"
    curation.write_curation(document, log_path)

    kept_path = tmp_path / "kept.json"
    assert cli.main(
        ["apply-curation", str(result_path), str(log_path), "-o", str(kept_path)]
    ) == 0
    kept = read(kept_path)
    original = read(result_path)
    # Kept by default, so the count holds and the rejection stays visible.
    assert len(kept["tracks"]) == len(original["tracks"])
    statuses = {t["id"]: t.get("status") for t in kept["tracks"]}
    for track_id in rejected:
        assert statuses[track_id] == "rejected"

    dropped_path = tmp_path / "dropped.json"
    assert cli.main([
        "apply-curation", str(result_path), str(log_path),
        "--drop-rejected", "-o", str(dropped_path),
    ]) == 0
    dropped = read(dropped_path)
    assert len(dropped["tracks"]) == len(original["tracks"]) - len(rejected)
    assert all(t["id"] not in rejected for t in dropped["tracks"])
    # The point of the whole command: excluding tracks changes what is reported.
    assert (dropped["summary"]["median_speed_um_min"]
            != original["summary"]["median_speed_um_min"])


def test_apply_curation_refuses_a_log_that_disagrees_with_itself(
    movie_path: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A hand-edited log is the one thing a provenance record exists to catch."""
    result_path = tmp_path / "run.json"
    assert run(str(movie_path), "-o", str(result_path)) == 0
    document, rejected = _curation_log(result_path)
    # A verdict nothing in the operations produces, which is what an edit outside
    # the viewer looks like.
    document["track_status"][str(rejected[0])] = "verified"
    log_path = tmp_path / "tampered.json"
    log_path.write_text(json.dumps(document), encoding="utf-8")

    assert cli.main([
        "apply-curation", str(result_path), str(log_path),
        "-o", str(tmp_path / "out.json"),
    ]) == 2
    assert "track_status does not match" in capsys.readouterr().err


def _summary_line(result: Any) -> str:
    """The growth-rate and event-rate rows, up to the tracking row, with the
    wrapping undone."""
    lines = cli._summarise(result).splitlines()
    for index, line in enumerate(lines):
        if line.startswith("growth rate "):
            end = next(i for i in range(index, len(lines)) if lines[i].startswith("tracking "))
            return " ".join(" ".join(lines[index:end]).split())
    raise AssertionError("no speed line in the report")


def test_speed_is_withheld_when_the_pixel_size_is_a_placeholder(
    movie_path: Path, tmp_path: Path
) -> None:
    """A speed in um/min is a claim about micrometres, and a fallback pixel size
    cannot support it.

    This is not hypothetical. `cil_40366_eb1.tif` carries no pixel size, and the
    run printed 16.48 um/min off the 0.1 um/px fallback — inside the 12-25
    um/min band published for mammalian interphase comets, purely because of
    what the placeholder happens to be.
    """
    result = cli.track(str(movie_path), pixel_size_um=None, frame_interval_s=2.0)
    line = _summary_line(result)
    # The detail lines (track duration, linking distance) print with --verbose.
    report = cli._summarise(result, verbose=True)

    assert "growth rate withheld" in line
    assert "pixel size unknown" in line
    # The duration survives, because seconds do not depend on the pixel size.
    assert "mean track duration" in report
    assert "pixel size unknown" in report
    assert "2 s/frame (user)" in report
    assert "0.1 µm/px" not in report
    assert "linking distance:" in report
    assert "20 µm/min" not in report


def test_summary_withholds_placeholder_time_but_keeps_real_distance(
    movie_path: Path,
) -> None:
    result = cli.track(
        str(movie_path), pixel_size_um=0.107, frame_interval_s=None
    )

    report = cli._summarise(result, verbose=True)
    line = _summary_line(result)

    assert "0.107 µm/px (user)" in report
    assert "frame interval unknown" in report
    assert "1 s/frame" not in report
    assert "linking distance:" in report and " µm)" in report
    assert "20 µm/min" not in report
    assert "frame interval unknown" in line.lower()
    assert "mean track duration" not in report


def test_summary_treats_no_calibration_flag_as_conservative_contradiction(
    movie_path: Path,
) -> None:
    result = cli.track(
        str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0
    )
    result.qc.pop("pixel_size_calibration", None)
    result.qc.pop("frame_interval_calibration", None)
    result.flags = [
        Flag(
            level="warn",
            code="no_calibration",
            message="Calibration provenance is contradictory.",
        )
    ]
    # The printed status comes from qc.trust, built from the flags QC saw;
    # flags edited by hand need the block rebuilt from them. Kept, the block
    # from the calibrated run still quotes "a comet growing at 20 µm/min".
    result.qc.pop("trust", None)

    report = cli._summarise(result)

    assert "pixel size unknown" in report
    assert "frame interval unknown" in report
    assert "0.107 µm/px" not in report
    assert "2 s/frame" not in report
    assert "20 µm/min" not in report


def test_speed_is_reported_when_the_calibration_is_real(movie_path: Path) -> None:
    """The guard must not swallow the runs the simulator can check against truth.

    The flags are cleared rather than asserted empty: this 96x96 fixture is
    crowded enough to raise `linking_too_permissive` itself, which is the very
    condition the other tests here exercise.
    """
    result = cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0)
    result.flags = []
    # The printed status comes from qc.trust, built from the flags QC saw;
    # flags edited by hand need the block rebuilt from them.
    result.qc.pop("trust", None)

    report = cli._summarise(result)
    assert re.search(r"^growth rate   \d+\.\d\d µm/min", report, re.MULTILINE), report
    assert "path speed" not in report


def test_a_per_track_noise_flag_does_not_withhold_the_population_speed(
    movie_path: Path,
) -> None:
    """`noise_dominated_tracking` names individual tracks in the derived view.

    The reportable median is taken over the tracks it did not name while their
    raw measurements remain available for reassessment. On the `realistic_tirf`
    preset the flag fires on 2 of 103 tracks; withholding the whole population
    speed for that would hide a figure the simulator can check.
    """
    result = cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0)
    result.flags = [
        Flag(level="warn", code="noise_dominated_tracking", message="2 of 103 tracks"),
    ]
    # The printed status comes from qc.trust, built from the flags QC saw;
    # flags edited by hand need the block rebuilt from them.
    result.qc.pop("trust", None)
    report = cli._summarise(result)
    assert re.search(r"^growth rate   \d+\.\d\d µm/min", report, re.MULTILINE), report
    assert "path speed" not in report


def test_path_speed_summary_uses_qc_report_and_names_its_denominator() -> None:
    """The human report must never quote an excluded raw path-speed median."""
    result = Result(
        calib=Calibration(
            pixel_size_um=0.1,
            frame_interval_s=2.0,
            source="user",
        ),
        summary={
            "n_detections": 30,
            "n_tracks": 4,
            "n_tracks_analysed": 4,
            "min_track_length_frames": 5,
            "median_path_speed_um_min": 999.0,
            "median_speed_um_min": 999.0,
            "growth_rate_um_min": None,
        },
        qc={
            "pixel_size_calibration": "user",
            "frame_interval_calibration": "user",
            "path_speed_report": {
                "raw_median_um_min": 999.0,
                "reportable_median_um_min": 7.5,
                "n_tracks_considered": 3,
                "n_tracks_eligible": 2,
                "n_tracks_excluded": 1,
                "n_tracks_unavailable": 1,
                "exclusion_reason": "path_speed_unreliable",
                "population_scope": "all_tracks",
            },
        },
    )

    report = cli._summarise(result)

    assert "median 7.50 µm/min" in report
    assert "2/3 tracks QC-eligible; 1 excluded, 1 unavailable" in report
    assert "999" not in report

    result.qc.pop("path_speed_report")
    unassessed = cli._summarise(result)
    assert "median 999.00 µm/min (raw; QC not assessed)" in unassessed


def test_speed_is_withheld_when_linking_is_untrustworthy(movie_path: Path) -> None:
    """`linking_too_permissive` says track identities are not established, and a
    speed is computed from exactly those identities."""
    result = cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0)
    result.flags = [
        Flag(level="warn", code="linking_too_permissive", message="Stored crowding wording. Detail."),
    ]
    # Only the crowding or merge trigger withholds; the gate-width trigger
    # alone is a caveat. Record crowding so the flag is the crowding one.
    result.qc["fraction_detections_with_same_frame_neighbour_inside_gate"] = 0.5
    # QC measures crowding within the motion linker's own radius
    # when it recorded one; set that measure too.
    result.qc["fraction_detections_with_competitor_inside_crowding_radius"] = 0.5
    # The printed status comes from qc.trust, built from the flags QC saw;
    # flags edited by hand need the block rebuilt from them.
    result.qc.pop("trust", None)
    line = _summary_line(result)

    # The reason is QC's current crowding sentence (trust revision 7), not the
    # opening of the flag message stored on the result.
    assert (
        "growth rate withheld (linking_too_permissive): crowded spots make speeds "
        "and rates unreliable" in line
    )
    assert "stored crowding wording" not in line.lower()


def test_the_pipeline_tells_dynamics_how_big_the_frame_is(
    movie_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_at_border`` answers False for every track when ``shape_yx`` is None.

    The termination breakdown then reports ``"border": 0`` whether or not a
    comet left through the field edge, and each of those exits lands in the
    catastrophe numerator instead. Nothing raises and no flag fires, so
    ``excluding_border_terminations`` came out identical to ``upper`` on every
    run this package had ever produced. The one test covering ``_at_border``
    called ``compute_summary`` directly and passed a ``shape_yx`` itself, so it
    stayed green while the pipeline supplied none.
    """
    from mtrack import dynamics

    seen: dict[str, Any] = {}
    real = dynamics.compute_summary

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(dynamics, "compute_summary", spy)
    result_path = tmp_path / "r.json"
    assert run(
        "--output",
        str(result_path),
        "--pixel-size-um",
        "0.107",
        "--frame-interval-s",
        "2.0",
        "--",
        str(movie_path),
    ) == 0

    assert seen["shape_yx"] == (96, 96)
    assert seen["n_frames"] == N_FRAMES


def test_curating_a_result_will_not_write_over_that_result(tmp_path: Path) -> None:
    """Refuse a curated output that resolves to the source result, so the log remains
    replayable against its original input.
    """
    result_path = tmp_path / "r.json"
    result_path.write_text('{"schema": "mtrack.result.v1"}', encoding="utf-8")
    log_path = tmp_path / "log.json"
    log_path.write_text('{"schema": "mtrack.curation.v1"}', encoding="utf-8")
    before = result_path.read_text(encoding="utf-8")

    assert cli.main([
        "apply-curation", str(result_path), str(log_path),
        "--output", str(result_path),
    ]) == 2
    assert result_path.read_text(encoding="utf-8") == before


def test_the_alias_check_sees_through_a_different_spelling(tmp_path: Path) -> None:
    """``./r.json`` and ``r.json`` are one file and compare unequal as strings."""
    result_path = tmp_path / "r.json"
    result_path.write_text('{"schema": "mtrack.result.v1"}', encoding="utf-8")
    log_path = tmp_path / "log.json"
    log_path.write_text('{"schema": "mtrack.curation.v1"}', encoding="utf-8")
    # Built as a string: pathlib normalises a "." component away on its own.
    spelled = f"{tmp_path}{os.sep}.{os.sep}r.json"
    assert spelled != str(result_path)

    assert cli.main([
        "apply-curation", str(result_path), str(log_path), "--output", spelled,
    ]) == 2
    assert result_path.read_text(encoding="utf-8") != ""


def test_the_result_and_the_viewer_bundle_may_not_be_one_file(
    movie_path: Path, tmp_path: Path
) -> None:
    """The bundle is written second, so an alias leaves a bundle under the
    result's name and nothing says the result was lost."""
    both = tmp_path / "same.json"
    assert run("--output", str(both), "--viewer-bundle", str(both),
               "--", str(movie_path)) == 2
    assert not both.exists()


def test_tracking_restores_prior_outputs_when_a_later_export_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "result.json"
    output.write_bytes(b"previous result\n")
    prefix = tmp_path / "tables"
    tracks = tmp_path / "tables_tracks.csv"
    tracks.write_bytes(b"previous tracks\n")
    result = Result(
        source=SourceMeta(n_frames=1, height_px=1, width_px=1)
    )
    monkeypatch.setattr(cli, "track", lambda *_args, **_kwargs: result)
    monkeypatch.setattr(
        cli,
        "_write_csv",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("injected CSV export failure")
        ),
    )

    assert run(
        "--output",
        str(output),
        "--csv",
        str(prefix),
        "--",
        "movie.npy",
    ) == 2
    captured = capsys.readouterr()
    assert "error: injected CSV export failure" in captured.err
    assert "wrote " not in captured.out
    assert output.read_bytes() == b"previous result\n"
    assert tracks.read_bytes() == b"previous tracks\n"
    assert not (tmp_path / "tables_points.csv").exists()
    assert not (tmp_path / "tables_segments.csv").exists()
    assert not list(tmp_path.glob(".*.rollback"))


def test_kymograph_cli_restores_the_record_when_html_export_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from mtrack import kymograph

    output = tmp_path / "kymograph.json"
    html = tmp_path / "kymograph.html"
    output.write_bytes(b"previous record\n")
    html.write_bytes(b"previous html\n")
    document = {
        "source": {"n_frames": 2},
        "qc": {"flags": []},
    }
    monkeypatch.setattr(cli, "_load_movie", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        kymograph, "build_document", lambda *_args, **_kwargs: document
    )

    def write_record(_document, path, **_kwargs):
        destination = Path(path)
        destination.write_bytes(b"new record\n")
        return destination

    monkeypatch.setattr(kymograph, "write_document", write_record)
    monkeypatch.setattr(
        kymograph,
        "write_html",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("injected HTML export failure")
        ),
    )

    assert cli.main(
        [
            "kymograph",
            "movie.npy",
            "--mode",
            "line",
            "--line-yx",
            "0,0;1,1",
            "--output",
            str(output),
            "--html-output",
            str(html),
            "--overwrite",
        ]
    ) == 2
    captured = capsys.readouterr()
    assert "error: injected HTML export failure" in captured.err
    assert "wrote " not in captured.out
    assert output.read_bytes() == b"previous record\n"
    assert html.read_bytes() == b"previous html\n"


def test_a_strided_frame_range_is_recorded(movie_path: Path, tmp_path: Path) -> None:
    """Record a slice or range as the frame selection, including its stride. The strided
    run's frame interval is 4 s.
    """
    from mtrack import cli as _cli

    out = tmp_path / "strided.json"
    result = _cli.track(str(movie_path), frame_range=range(0, 6, 2),
                        pixel_size_um=0.107, frame_interval_s=2.0)
    assert result.params["load"]["frame_range"] == [0, 6, 2]
    assert result.params["load"]["frame_interval_s"] == pytest.approx(4.0)

    whole = _cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0)
    assert whole.params["load"]["frame_range"] is None
    assert out.exists() is False


def test_a_slice_frame_range_is_recorded(movie_path: Path) -> None:
    from mtrack import cli as _cli

    result = _cli.track(str(movie_path), frame_range=slice(0, 6),
                        pixel_size_um=0.107, frame_interval_s=2.0)
    assert result.params["load"]["frame_range"] == [0, 6, None]


@pytest.mark.parametrize("destination", ("output", "viewer", "csv_tracks", "csv_segments"))
def test_tracking_refuses_every_destination_that_aliases_the_movie(
    tmp_path: Path, destination: str
) -> None:
    if destination.startswith("csv_"):
        suffix = destination.removeprefix("csv_")
        movie = tmp_path / f"export_{suffix}.csv"
        argv = ["--csv", str(tmp_path / "export")]
    else:
        movie = tmp_path / "movie.npy"
        option = "--output" if destination == "output" else "--viewer-bundle"
        argv = [option, str(movie)]
    original = b"input movie"
    movie.write_bytes(original)

    assert run(*argv, "--", str(movie)) == 2
    assert movie.read_bytes() == original


def test_tracking_refuses_an_output_hard_linked_to_the_movie(tmp_path: Path) -> None:
    movie = tmp_path / "movie.npy"
    output = tmp_path / "result.json"
    movie.write_bytes(b"input movie")
    os.link(movie, output)

    assert run("--output", str(output), "--", str(movie)) == 2
    assert movie.read_bytes() == b"input movie"
    assert output.read_bytes() == b"input movie"


def test_tracking_refuses_an_output_symlinked_to_the_movie(tmp_path: Path) -> None:
    movie = tmp_path / "movie.npy"
    output = tmp_path / "result.json"
    movie.write_bytes(b"input movie")
    output.symlink_to(movie)

    assert run("--output", str(output), "--", str(movie)) == 2
    assert output.is_symlink()
    assert movie.read_bytes() == b"input movie"


def test_tracking_refuses_differently_spelled_movie_and_output_paths(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "data"
    directory.mkdir()
    movie = directory / "movie.npy"
    movie.write_bytes(b"input movie")
    output = directory / ".." / "data" / "movie.npy"

    assert str(output) != str(movie)
    assert run("--output", str(output), "--", str(movie)) == 2
    assert movie.read_bytes() == b"input movie"


def test_tracking_refuses_outputs_that_alias_each_other_through_a_dangling_symlink(
    tmp_path: Path,
) -> None:
    movie = tmp_path / "movie.npy"
    movie.write_bytes(b"input movie")
    target = tmp_path / "future.json"
    output = tmp_path / "result-link.json"
    output.symlink_to(target)

    assert run(
        "--output", str(output),
        "--viewer-bundle", str(target),
        "--", str(movie),
    ) == 2
    assert output.is_symlink()
    assert not target.exists()


@pytest.mark.parametrize(
    ("first_option", "first_suffix", "second_option", "second_suffix"),
    (
        ("--output", "", "--csv", "_tracks.csv"),
        ("--viewer-bundle", "", "--csv", "_points.csv"),
        ("--output", "", "--csv", "_segments.csv"),
    ),
)
def test_tracking_reserves_all_csv_leaf_names_before_running(
    tmp_path: Path,
    first_option: str,
    first_suffix: str,
    second_option: str,
    second_suffix: str,
) -> None:
    movie = tmp_path / "movie.npy"
    movie.write_bytes(b"input movie")
    prefix = tmp_path / "export"
    shared = Path(str(prefix) + second_suffix)

    assert run(
        first_option, str(shared) + first_suffix,
        second_option, str(prefix),
        "--", str(movie),
    ) == 2
    assert not shared.exists()


def test_csv_preflight_matches_a_prefix_with_a_trailing_separator(
    tmp_path: Path,
) -> None:
    movie = tmp_path / "export_tracks.csv"
    movie.write_bytes(b"input movie")
    prefix = str(tmp_path / "export") + os.sep

    assert run("--csv", prefix, "--", str(movie)) == 2
    assert movie.read_bytes() == b"input movie"


def test_apply_curation_refuses_outputs_that_alias_either_input(tmp_path: Path) -> None:
    result = tmp_path / "result.json"
    curation = tmp_path / "curation.json"
    result.write_bytes(b"result input")
    curation.write_bytes(b"curation input")

    assert cli.main([
        "apply-curation", str(result), str(curation),
        "--output", str(curation),
    ]) == 2
    assert result.read_bytes() == b"result input"
    assert curation.read_bytes() == b"curation input"

    result_csv = tmp_path / "result_points.csv"
    result.rename(result_csv)
    assert cli.main([
        "apply-curation", str(result_csv), str(curation),
        "--csv", str(tmp_path / "result"),
    ]) == 2
    assert result_csv.read_bytes() == b"result input"


def test_apply_curation_refuses_hard_linked_and_future_csv_aliases(
    tmp_path: Path,
) -> None:
    result = tmp_path / "result.json"
    curation = tmp_path / "curation.json"
    output = tmp_path / "output.json"
    result.write_bytes(b"result input")
    curation.write_bytes(b"curation input")
    os.link(result, output)

    assert cli.main([
        "apply-curation", str(result), str(curation),
        "--output", str(output),
    ]) == 2
    assert output.read_bytes() == b"result input"

    prefix = tmp_path / "curated"
    future_segments = Path(str(prefix) + "_segments.csv")
    assert cli.main([
        "apply-curation", str(result), str(curation),
        "--output", str(future_segments),
        "--csv", str(prefix),
    ]) == 2
    assert not future_segments.exists()


def _in_memory_movie() -> Movie:
    frames = np.arange(8 * 12 * 10, dtype=np.float32).reshape(8, 12, 10)
    return Movie(
        frames=frames,
        calib=Calibration(
            pixel_size_um=0.125,
            frame_interval_s=1.5,
            source="metadata",
        ),
        meta=SourceMeta(
            filename="memory-stack",
            path="/data/original.tif",
            sha256="abc123",
            channel=2,
        ),
    )


def test_frame_range_slices_an_in_memory_movie_and_updates_provenance() -> None:
    movie = _in_memory_movie()
    movie.meta.z_reduction = "mean"
    movie.meta.axes_override = "TYX"
    original_frames = movie.frames.copy()

    result = cli.track(
        movie,
        frame_range=slice(1, 8, 3),
        z=0,
        axes="TZYX",
        background="none",
        auto_params=False,
        sigma_px=1.0,
        threshold_snr=1e9,
        min_separation_px=1.0,
        edge_margin_px=0.0,
        min_track_length_frames=1,
        run_dynamics=False,
        run_qc=False,
        keep_movie=True,
    )

    assert result.source.filename == "memory-stack"
    assert result.source.path == "/data/original.tif"
    assert result.source.sha256 == "abc123"
    assert result.source.channel == 2
    assert result.source.n_frames == 3
    assert result.source.height_px == 12
    assert result.source.width_px == 10
    assert result.calib.pixel_size_um == pytest.approx(0.125)
    assert result.calib.frame_interval_s == pytest.approx(4.5)
    assert result.params["load"] == {
        "source": "in-memory Movie",
        "channel": 2,
        "frame_range": [1, 8, 3],
        "source_n_frames": 8,
        "source_frame_indices": [1, 4, 7],
        "z_reduction": "mean",
        "axes_override": "TYX",
        "pixel_size_um": pytest.approx(0.125),
        "frame_interval_s": pytest.approx(4.5),
        "calibration_source": "metadata",
        "frame_interval_verification": None,
    }
    assert result.movie is not None
    np.testing.assert_array_equal(result.movie.frames, original_frames[[1, 4, 7]])
    assert movie.n_frames == 8
    assert movie.calib.frame_interval_s == pytest.approx(1.5)
    np.testing.assert_array_equal(movie.frames, original_frames)


def test_track_path_applies_and_records_stack_interpretation(tmp_path: Path) -> None:
    path = tmp_path / "volume.npy"
    volume = np.empty((4, 2, 12, 10), dtype=np.float32)
    volume[:, 0] = 1.0
    volume[:, 1] = 7.0
    np.save(path, volume)

    result = cli.track(
        path,
        z=1,
        axes="tzyx",
        background="none",
        auto_params=False,
        sigma_px=1.0,
        threshold_snr=1e9,
        min_separation_px=1.0,
        edge_margin_px=0.0,
        min_track_length_frames=1,
        run_dynamics=False,
        run_qc=False,
        keep_movie=True,
        compute_hash=False,
    )

    assert result.source.z_reduction == 1
    assert result.source.axes_override == "TZYX"
    assert result.params["load"]["z_reduction"] == 1
    assert result.params["load"]["axes_override"] == "TZYX"
    assert result.movie is not None
    np.testing.assert_array_equal(result.movie.frames, volume[:, 1])


@pytest.mark.parametrize(
    "frame_range",
    (
        slice(None, None, -1),
        (0, 8, 0),
        (4, 4),
        (20, 30),
    ),
)
def test_in_memory_frame_range_rejects_reverse_or_empty_selections(
    frame_range: Any,
) -> None:
    with pytest.raises(ValueError, match="step|selected zero frames"):
        cli.track(_in_memory_movie(), frame_range=frame_range)


# --------------------------------------------------------------------------- #
# The auto-parameter path has to say when it decided the answer
#
# `cli.track` calls `detect.suggest_params` for any detection parameter left as
# None, which is the documented default: `mtrack.track(path)` reaches it. A count
# that collapses as the threshold rises was decided by the threshold, not by the
# movie. These tests pin the two sides of the check that raises
# `detection_count_threshold_dependent` for it.
# --------------------------------------------------------------------------- #

#: Seed of the structured-background fixture below, pinned so the movie is the
#: same on every run.
THRESHOLD_DOMINATED_SEED = 20260728


def _threshold_dominated_movie(
    seed: int = THRESHOLD_DOMINATED_SEED, n_frames: int = 12, size: int = 200
) -> Movie:
    """A movie whose detection count is decided by the detection threshold.

    Structured background — 400 static puncta at the comet spatial scale, with
    gamma-distributed brightness so the population is a continuum from dim to
    bright and no threshold clears it — plus eight moving comets that are dimmer
    than the median punctum. Both populations therefore overlap in intensity,
    which is the regime the real EB1 movie shows and the reason a threshold
    chosen from a noise model lands nowhere useful: the count keeps climbing all
    the way down and collapses to almost nothing just above the chosen value.

    `mtrack.synth`'s own clutter knobs (`n_static_puncta`, `background_texture`)
    reproduce the *symptom* but top out around a slope of 2.4, just under the
    flagging bound, because dense clutter keeps the count high at high
    thresholds and so flattens the curve. Measured across 20 configurations up to
    1500 puncta; see the constant comment in `mtrack.qc.DEFAULT_THRESHOLDS`.
    """
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size]
    clutter = np.zeros((size, size), dtype=np.float64)
    for _ in range(400):
        y0 = rng.uniform(0, size)
        x0 = rng.uniform(0, size)
        amplitude = rng.gamma(1.2, 90.0)
        sigma = rng.uniform(1.2, 2.6)
        clutter += amplitude * np.exp(
            -((yy - y0) ** 2 + (xx - x0) ** 2) / (2 * sigma**2)
        )
    frames = np.empty((n_frames, size, size), dtype=np.float32)
    for t in range(n_frames):
        image = 300.0 + clutter
        for k in range(8):
            y0 = 20.0 + 20.0 * k
            x0 = 15.0 + 4.0 * t
            image = image + 120.0 * np.exp(
                -((yy - y0) ** 2 + (xx - x0) ** 2) / (2 * 1.5**2)
            )
        frames[t] = image + rng.normal(0.0, 12.0, (size, size))
    return Movie(
        frames=frames,
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
    )


def _codes(result: Any) -> set[str]:
    return {flag.code for flag in result.flags}


def test_a_working_synthetic_preset_is_not_flagged_as_threshold_dependent() -> None:
    """The bound has to leave alone the movies whose detection is known good.

    `easy` is the sanity floor: sparse, high SNR, flat field. Ground truth says
    how many comets are actually present, so "detection works here" is measured
    rather than assumed — and the same preset family carries the end-to-end
    numbers, so a flag here would be a false alarm on the reference run.
    """
    movie, truth = synth.simulate_preset("easy", n_frames=16)
    result = cli.track(movie, pixel_size_um=0.107, frame_interval_s=2.0)

    true_per_frame = float(truth.points.groupby("frame").size().median())
    found_per_frame = result.qc["detections_per_frame_at_threshold"]
    slope = result.qc["detection_count_log_slope"]
    bound = result.qc["thresholds"]["max_detection_count_log_slope"]

    assert found_per_frame >= 0.6 * true_per_frame, (
        f"the premise failed before the assertion: {found_per_frame} detections "
        f"per frame against {true_per_frame} true comets"
    )
    assert slope is not None
    assert slope < bound, f"slope {slope} must stay under the {bound} bound"
    assert "detection_count_threshold_dependent" not in _codes(result)


def test_a_threshold_dominated_movie_is_flagged_before_its_rates_are_read() -> None:
    """On the ``low_snr`` preset (SNR 2.5), the noise-floor threshold gives about 7.5
    detections per sampled frame. Reducing it by a factor of 1.5 gives 45. The check
    flags the resulting threshold dependence.
    """
    movie, _truth = synth.simulate_preset("low_snr")
    result = cli.track(movie, pixel_size_um=0.107, frame_interval_s=2.0)
    qc = result.qc
    slope = qc["detection_count_log_slope"]
    bound = qc["thresholds"]["max_detection_count_log_slope"]
    lower_threshold, upper_threshold = qc["detection_count_log_slope_bracket_snr"]
    lower_count, _upper_count = qc[
        "detection_count_log_slope_bracket_detections_per_frame"
    ]

    assert slope is not None and slope > bound, f"slope {slope} vs bound {bound}"
    assert lower_threshold < qc["detection_threshold_snr"]
    assert qc["detections_per_frame_at_threshold"] < 0.5 * lower_count
    assert "detection_count_threshold_dependent" in _codes(result)

    message = next(
        flag.message
        for flag in result.flags
        if flag.code == "detection_count_threshold_dependent"
    )
    # The message has to carry the size of the effect and where to look, because
    # the number it is warning about looks perfectly ordinary on its own.
    assert f"{slope:.2f}" in message
    assert f"{lower_threshold:g}" in message
    assert f"{lower_count:.1f}" in message
    assert "overlay" in message
    assert "threshold_snr" in message


def test_threshold_sensitivity_is_null_when_the_suggestion_was_not_used() -> None:
    """A slope measured at a threshold the detector did not use describes a run
    that did not happen.

    `params["detect_suggestion"]` is recorded whenever ANY detection parameter
    was left to `auto_params`, so accepting the suggested sigma while passing an
    explicit threshold leaves a suggestion whose threshold is not the one that
    ran. Absent is the only correct answer there, and with `auto_params=False`
    nothing measured it at all.
    """
    movie = _threshold_dominated_movie()

    explicit = cli.track(
        movie, pixel_size_um=0.107, frame_interval_s=2.0, threshold_snr=6.0
    )
    assert explicit.params["detect_suggestion"]["detection_count_log_slope"] is not None
    assert explicit.qc["detection_threshold_snr"] == pytest.approx(6.0)
    assert explicit.qc["detection_count_log_slope"] is None
    assert explicit.qc["detections_per_frame_at_threshold"] is None
    assert explicit.qc["detection_count_log_slope_bracket_snr"] is None
    assert "detection_count_threshold_dependent" not in _codes(explicit)

    manual = cli.track(
        movie,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
        auto_params=False,
        sigma_px=1.5,
        threshold_snr=6.0,
        min_separation_px=3.0,
        edge_margin_px=3.0,
    )
    assert "detect_suggestion" not in manual.params
    assert manual.qc["detection_count_log_slope"] is None
    assert "detection_count_threshold_dependent" not in _codes(manual)


def test_a_threshold_nothing_reaches_reports_as_a_run_that_measured_nothing(
    movie_path: Path,
) -> None:
    """`mt_track` with threshold_snr=100 came back status ok, viewer ready, WARN
    verdict, "0 tracks, 0 analysed, 0 detections" — and its only advice was to
    pool more cells and a claim that dynamics had been measured. Neither is true
    of a run whose detector never fired."""
    result = cli.track(
        str(movie_path),
        pixel_size_um=0.107,
        frame_interval_s=2.0,
        threshold_snr=100.0,
    )
    assert len(result.detections) == 0
    assert result.n_tracks == 0

    flags = {flag.code: flag.message for flag in result.flags}
    assert "no_detections" in flags, sorted(flags)
    assert "threshold_snr=100" in flags["no_detections"]
    # The threshold this movie's own data supports, measured by the same run.
    suggested = result.params["detect_suggestion"]["threshold_snr"]
    assert f"threshold_snr={suggested:g}" in flags["no_detections"]

    # No string anywhere in the result may assert a measurement that did not
    # happen, or offer advice that cannot help.
    surfaces = [("verdict", result.qc["verdict"])] + list(flags.items())
    for where, text in surfaces:
        for phrase in (
            "Pool more cells",
            "Dynamics were measured",
            "growth is measured directly",
            "safe to report",
            "wide confidence intervals",
        ):
            assert phrase not in text, f"{where} asserts {phrase!r}: {text}"

    # ...and the same movie at a threshold it can reach is unaffected.
    ok = cli.track(str(movie_path), pixel_size_um=0.107, frame_interval_s=2.0)
    assert len(ok.detections) > 0
    assert "no_detections" not in _codes(ok)


def test_the_fallback_qc_path_is_honest_about_an_empty_run() -> None:
    """`_fallback_qc` runs when the qc module is unavailable or raises. It is a
    degraded path, not a licence to make claims the full one refuses: it said
    "population statistics from this movie are underpowered" about a run with no
    detections at all, and never mentioned the detector."""
    import pandas as pd

    from mtrack.types import Result, empty_frame, DETECTION_COLUMNS, POINT_COLUMNS

    empty = Result(
        source=SourceMeta(filename="synthetic.npy", n_frames=10, height_px=64, width_px=64),
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
        params={
            "link": {"max_distance_px": 7.0, "min_track_length_frames": 5},
            "preprocess": {},
            "detect": {"threshold_snr": 100.0},
            "detect_suggestion": {"threshold_snr": 5.0},
        },
        detections=empty_frame(DETECTION_COLUMNS),
        points=empty_frame(POINT_COLUMNS),
    )
    cli._fallback_qc(empty, empty_frame(POINT_COLUMNS))
    flags = {flag.code: flag.message for flag in empty.flags}
    assert "no_detections" in flags, sorted(flags)
    assert "threshold_snr=100" in flags["no_detections"]
    assert "threshold_snr=5" in flags["no_detections"]
    assert "More cells or more fields of view cannot help" in flags["no_detections"]
    assert "underpowered" not in flags["few_tracks"], flags["few_tracks"]
    assert "no population here to describe" in flags["few_tracks"]

    # A genuinely small population keeps the original wording.
    points = pd.DataFrame(
        {
            "track_id": np.repeat(np.arange(3), 6),
            "frame": np.tile(np.arange(6), 3),
            "y_px": np.tile(np.arange(6, dtype=float), 3),
            "x_px": np.tile(np.arange(6, dtype=float), 3),
            "det_id": np.arange(18),
            "gap": np.zeros(18, dtype=bool),
        }
    )
    small = Result(
        source=SourceMeta(filename="synthetic.npy", n_frames=10, height_px=64, width_px=64),
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
        params={"link": {"max_distance_px": 7.0, "min_track_length_frames": 5}, "preprocess": {}},
        detections=pd.DataFrame(
            {
                "frame": points["frame"].to_numpy(),
                "det_id": np.arange(18),
                "y_px": points["y_px"].to_numpy(),
                "x_px": points["x_px"].to_numpy(),
                "intensity": np.full(18, 900.0),
                "snr": np.full(18, 7.0),
                "sigma_px": np.full(18, 1.5),
                "angle_rad": np.full(18, np.nan),
                "elongation": np.full(18, np.nan),
            }
        ),
        points=points,
    )
    cli._fallback_qc(small, points)
    small_flags = {flag.code: flag.message for flag in small.flags}
    assert "no_detections" not in small_flags
    assert "underpowered" in small_flags["few_tracks"]


def test_a_null_detection_table_survives_a_real_write_and_read(tmp_path: Path) -> None:
    """The seam end to end, through the real writer and reader rather than a
    hand-built Result.

    `--no-detections` writes `detections: null`; `io.read_result` materialises an
    empty frame for it, so after the round trip nothing in the table
    distinguishes "we looked and found none" from "we never saved what we
    found". Re-assessing must not turn a run with real tracks into one that
    measured nothing.
    """
    from mtrack import io as mio, qc as qcmod

    movie, _truth = synth.simulate(
        n_frames=N_FRAMES,
        height_px=96,
        width_px=96,
        n_microtubules=5,
        seed=11,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
    )
    frames = np.asarray(getattr(movie, "frames", movie), dtype=np.float32)
    path = tmp_path / "comets.npy"
    np.save(path, frames)

    result = cli.track(
        str(path), axes="TYX", pixel_size_um=0.107, frame_interval_s=2.0
    )
    assert len(result.detections) > 0
    assert result.n_tracks > 0

    out = tmp_path / "no-detections.json"
    mio.write_result(result, out, include_detections=False)
    doc = json.loads(out.read_text())
    assert doc["detections"] is None, "fixture must exercise the null shape"
    assert doc["summary"]["n_tracks"] > 0

    back = mio.read_result(out)
    # The reader cannot distinguish null from empty; this is the seam.
    assert len(back.detections) == 0
    assert back.n_tracks > 0

    reassessed = qcmod.assess(back)
    codes = [flag["code"] for flag in reassessed["flags"]]
    assert "no_detections" not in codes, codes
    for phrase in ("measured nothing", "nothing was tracked", "found 0 spots"):
        assert phrase not in reassessed["verdict"], reassessed["verdict"]


def test_the_fallback_qc_path_lets_tracks_prove_detection_ran() -> None:
    """The fallback has the same seam as the real QC layer: with `detections:
    null` collapsed to an empty frame on read, the detection table cannot say
    whether detection ran, and the tracks have to."""
    import pandas as pd

    from mtrack.types import (
        Calibration,
        DETECTION_COLUMNS,
        POINT_COLUMNS,
        Result,
        SourceMeta,
        empty_frame,
    )

    points = pd.DataFrame(
        {
            "track_id": np.repeat(np.arange(3), 8),
            "frame": np.tile(np.arange(8), 3),
            "y_px": np.tile(np.arange(8, dtype=float), 3),
            "x_px": np.tile(np.arange(8, dtype=float), 3),
            "det_id": np.arange(24),
            "gap": np.zeros(24, dtype=bool),
        }
    )
    tracked = Result(
        source=SourceMeta(filename="s.npy", n_frames=10, height_px=64, width_px=64),
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
        params={
            "link": {"max_distance_px": 7.0, "min_track_length_frames": 5},
            "preprocess": {},
            "detect": {"threshold_snr": 5.0},
        },
        # Exactly what the reader produces for `detections: null`.
        detections=empty_frame(DETECTION_COLUMNS),
        points=points,
    )
    cli._fallback_qc(tracked, points)
    codes = {flag.code for flag in tracked.flags}
    assert "no_detections" not in codes, codes
    messages = {flag.code: flag.message for flag in tracked.flags}
    assert "no population here to describe" not in messages.get("few_tracks", "")

    # The control: no detections AND no tracks still fires.
    empty = Result(
        source=SourceMeta(filename="s.npy", n_frames=10, height_px=64, width_px=64),
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
        params={
            "link": {"max_distance_px": 7.0, "min_track_length_frames": 5},
            "preprocess": {},
            "detect": {"threshold_snr": 100.0},
        },
        detections=empty_frame(DETECTION_COLUMNS),
        points=empty_frame(POINT_COLUMNS),
    )
    cli._fallback_qc(empty, empty_frame(POINT_COLUMNS))
    assert "no_detections" in {flag.code for flag in empty.flags}


def test_a_crashed_optional_stage_is_structured_and_loud(
    movie_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A QC bug keeps the primary result but cannot look like a benign skip."""
    from mtrack import qc as qcmod

    def broken_assess(_result: Any) -> dict[str, Any]:
        raise NameError("_optional_count")

    monkeypatch.setattr(qcmod, "assess", broken_assess)
    with pytest.warns(RuntimeWarning, match=r"qc stage raised NameError"):
        result = cli.track(
            str(movie_path),
            pixel_size_um=0.107,
            frame_interval_s=2.0,
            compute_hash=False,
        )

    assert result.n_tracks >= 0
    assert result.params["stages_skipped"][-1] == (
        "qc (raised NameError: _optional_count)"
    )
    assert result.params["stages_skipped_detail"][-1] == {
        "stage": "qc",
        "reason": "raised",
        "exception_type": "NameError",
    }
    assert result.qc, "the survive-the-crash fallback still supplies a QC block"

    report = cli._summarise(result)
    assert "optional stages failed: qc (raised NameError)" in report
    assert "stages skipped: qc (raised NameError: _optional_count)" in report


def test_optional_import_metadata_distinguishes_absent_from_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The structured reason must not collapse missing modules and import bugs."""
    absent_reasons: list[str] = []
    absent_details: list[dict[str, Any]] = []

    def absent_import(_name: str, _package: str) -> Any:
        raise ModuleNotFoundError(
            "No module named 'mtrack.absent_stage'",
            name="mtrack.absent_stage",
        )

    monkeypatch.setattr(cli.importlib, "import_module", absent_import)
    assert (
        cli._optional(
            "absent_stage",
            "run",
            absent_reasons,
            absent_details,
        )
        is None
    )
    assert absent_reasons == [
        "absent_stage (not installed: No module named 'mtrack.absent_stage')"
    ]
    assert absent_details == [
        {
            "stage": "absent_stage",
            "reason": "not_installed",
            "exception_type": "ModuleNotFoundError",
        }
    ]

    broken_reasons: list[str] = []
    broken_details: list[dict[str, Any]] = []

    def broken_import(_name: str, _package: str) -> Any:
        raise RuntimeError("broken optional module")

    monkeypatch.setattr(cli.importlib, "import_module", broken_import)
    with pytest.warns(RuntimeWarning, match=r"failed to import.*RuntimeError"):
        assert (
            cli._optional(
                "broken_stage",
                "run",
                broken_reasons,
                broken_details,
            )
            is None
        )
    assert broken_reasons == [
        "broken_stage (import failed: RuntimeError: broken optional module)"
    ]
    assert broken_details == [
        {
            "stage": "broken_stage",
            "reason": "import_failed",
            "exception_type": "RuntimeError",
        }
    ]


def test_the_fallback_qc_note_says_which_of_the_three_things_happened(
    movie_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Distinguish disabled QC, a missing QC module and an exception during assessment in
    the note.
    """
    from mtrack import qc as qcmod

    def track(**kwargs: Any) -> Any:
        return cli.track(
            str(movie_path),
            pixel_size_um=0.107,
            frame_interval_s=2.0,
            compute_hash=False,
            **kwargs,
        )

    disabled = track(run_qc=False)
    assert disabled.qc["partial"] is True
    assert disabled.qc["note"].startswith("qc was disabled for this run")

    def broken_assess(_result: Any) -> dict[str, Any]:
        raise ValueError("deliberate")

    monkeypatch.setattr(qcmod, "assess", broken_assess)
    with pytest.warns(RuntimeWarning, match=r"qc stage raised ValueError"):
        crashed = track()
    assert crashed.qc["partial"] is True
    assert crashed.qc["note"].startswith("qc module failed")

    # The whole point: the two notes distinguish the two events.
    assert disabled.qc["note"] != crashed.qc["note"]


# --------------------------------------------------------------------------
# calibration overrides on an already-loaded Movie, and --version
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def calibrated_movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small ImageJ TIFF whose metadata carries 0.107 um/px and 2.0 s/frame."""
    movie, _truth = synth.simulate(
        n_frames=12,
        height_px=96,
        width_px=96,
        n_microtubules=5,
        seed=11,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
    )
    return synth.write_movie(
        movie, tmp_path_factory.mktemp("calibrated") / "calibrated.tif"
    )


def _calibration_record(result: Result) -> dict[str, Any]:
    load = result.params["load"]
    return {
        "pixel_size_um": result.calib.pixel_size_um,
        "frame_interval_s": result.calib.frame_interval_s,
        "source": result.calib.source,
        "pixel_size_source": result.calib.pixel_size_source,
        "frame_interval_source": result.calib.frame_interval_source,
        "load": (
            load["pixel_size_um"],
            load["frame_interval_s"],
            load["calibration_source"],
        ),
    }


def test_calibration_override_on_a_loaded_movie_matches_the_path_route(
    calibrated_movie_path: Path,
) -> None:
    """A calibration override on an existing Movie must emit a warning and a flag."""
    import pandas as pd

    from mtrack import io

    loaded = io.load_movie(calibrated_movie_path)
    assert loaded.calib.source == "metadata"
    assert loaded.calib.pixel_size_um == pytest.approx(0.107)
    assert loaded.calib.frame_interval_s == pytest.approx(2.0)

    kwargs = {"pixel_size_um": 0.2, "frame_interval_s": 1.0, "compute_hash": False}
    from_path = cli.track(str(calibrated_movie_path), **kwargs)
    from_movie = cli.track(loaded, **kwargs)
    unchanged = cli.track(loaded, compute_hash=False)

    assert _calibration_record(from_movie) == _calibration_record(from_path)
    assert from_movie.calib.source == "user"
    assert from_movie.calib.pixel_size_source == "user"
    assert from_movie.calib.frame_interval_source == "user"
    pd.testing.assert_frame_equal(from_movie.track_stats, from_path.track_stats)
    assert (
        from_movie.summary["median_path_speed_um_min"]
        == from_path.summary["median_path_speed_um_min"]
    )
    # The override changed the physical numbers: speed scales with
    # pixel size / frame interval, so (0.2 / 0.107) * (2.0 / 1.0).
    assert from_movie.summary["median_path_speed_um_min"] == pytest.approx(
        unchanged.summary["median_path_speed_um_min"] * (0.2 / 0.107) * 2.0
    )
    # The caller's Movie keeps its own calibration.
    assert loaded.calib.source == "metadata"
    assert loaded.calib.pixel_size_um == pytest.approx(0.107)

    # One axis overridden: the other keeps its metadata provenance, as it does
    # when load_movie resolves a path.
    px_path = cli.track(
        str(calibrated_movie_path), pixel_size_um=0.2, compute_hash=False
    )
    px_movie = cli.track(loaded, pixel_size_um=0.2, compute_hash=False)
    assert _calibration_record(px_movie) == _calibration_record(px_path)
    assert px_movie.calib.pixel_size_source == "user"
    assert px_movie.calib.frame_interval_source == "metadata"
    assert px_movie.calib.frame_interval_s == pytest.approx(2.0)


def test_calibration_override_on_an_assumed_array_movie() -> None:
    """A Movie built from a bare array carries fallback numbers, not a calibration."""
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    frames = np.asarray(movie.frames, dtype=np.float32)
    bare = Movie(frames=frames.copy())
    assert bare.calib.source == "assumed"

    common = {"compute_hash": False, "run_dynamics": False}
    px_only = cli.track(bare, pixel_size_um=0.2, **common)
    px_only_array = cli.track(frames.copy(), pixel_size_um=0.2, axes="TYX", **common)
    assert _calibration_record(px_only) == _calibration_record(px_only_array)
    assert px_only.calib.pixel_size_source == "user"
    assert px_only.calib.frame_interval_source == "assumed"
    assert px_only.calib.source == "assumed"
    assert "no_calibration" in {flag.code for flag in px_only.flags}

    both = cli.track(bare, pixel_size_um=0.2, frame_interval_s=1.5, **common)
    both_array = cli.track(
        frames.copy(), pixel_size_um=0.2, frame_interval_s=1.5, axes="TYX", **common
    )
    assert _calibration_record(both) == _calibration_record(both_array)
    assert both.calib.source == "user"
    assert both.calib.frame_interval_s == pytest.approx(1.5)
    assert "no_calibration" not in {flag.code for flag in both.flags}
    assert bare.calib.source == "assumed"


def test_frame_interval_override_on_a_strided_movie_is_refused(
    calibrated_movie_path: Path,
) -> None:
    """The stride is already in the interval, so the override is ambiguous."""
    from mtrack import io

    strided = io.load_movie(calibrated_movie_path, frame_range=(0, 12, 2))
    assert strided.calib.frame_interval_s == pytest.approx(4.0)
    with pytest.raises(ValueError, match="cannot be applied to this Movie"):
        cli.track(strided, frame_interval_s=1.0, compute_hash=False)

    # A pixel size does not depend on which frames were kept.
    px_only = cli.track(strided, pixel_size_um=0.2, compute_hash=False)
    assert px_only.calib.pixel_size_um == pytest.approx(0.2)
    assert px_only.calib.frame_interval_s == pytest.approx(4.0)

    # Striding inside track() applies the override first, as the path route does.
    from_path = cli.track(
        str(calibrated_movie_path),
        frame_range=(0, 12, 2),
        frame_interval_s=1.0,
        compute_hash=False,
    )
    from_movie = cli.track(
        io.load_movie(calibrated_movie_path),
        frame_range=(0, 12, 2),
        frame_interval_s=1.0,
        compute_hash=False,
    )
    assert from_movie.calib.frame_interval_s == pytest.approx(2.0)
    assert _calibration_record(from_movie) == _calibration_record(from_path)


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), True, "0.2"])
def test_invalid_calibration_override_on_a_movie_is_refused(bad: Any) -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=6)
    with pytest.raises(ValueError, match="pixel_size_um must be a positive finite"):
        cli.track(movie, pixel_size_um=bad, compute_hash=False)
    with pytest.raises(ValueError, match="frame_interval_s must be a positive finite"):
        cli.track(movie, frame_interval_s=bad, compute_hash=False)


def test_version_flag_prints_the_package_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import mtrack

    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.strip() == f"mtrack {mtrack.__version__}"


def _window(result: Result) -> tuple[Any, Any]:
    catastrophe = result.summary["dynamics"]["catastrophe"]
    return (
        catastrophe["movie_end_window_frames"],
        catastrophe["movie_end_window_source"],
    )


@pytest.mark.parametrize("internal_gap", [0, 5])
def test_movie_end_window_follows_the_linker_gap_not_the_internal_gap(
    internal_gap: int,
) -> None:
    # A track last seen within the linker's gap window of the last frame could
    # have reappeared after it and still been linked. With the window taken
    # from --max-internal-gap-frames instead, 0 restored the old last-frame
    # rule and 5 censored endings the linker could not have bridged.
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    result = cli.track(
        movie, max_internal_gap_frames=internal_gap, compute_hash=False
    )
    assert result.params["link"]["max_gap_frames"] == 2
    assert result.params["dynamics"]["max_internal_gap_frames"] == internal_gap
    assert _window(result) == (2, "argument")


def test_curation_replay_keeps_the_linker_movie_end_window(
    tmp_path: Path,
) -> None:
    from mtrack import curation, io

    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    tracked = cli.track(
        movie, max_gap_frames=3, max_internal_gap_frames=0, compute_hash=False
    )
    assert _window(tracked) == (3, "argument")
    path = tmp_path / "gap.result.json"
    io.write_result(tracked, path)
    result = io.read_result(path)
    track_id = int(result.track_stats["track_id"].iloc[0])
    log = curation.new_curation(
        result, curator="A Curator", created_at="2026-11-14T09:00:00Z"
    )
    log = curation.add_operations(
        result,
        log,
        [{"op": "reject_track", "track_id": track_id}],
        author={"kind": "human", "name": "A Curator"},
        at="2026-11-14T09:00:00Z",
    ).document
    curated = curation.apply_curation(result, log)
    # Without params.link the replay read the segmentation's 0.
    assert _window(curated) == (3, "argument")

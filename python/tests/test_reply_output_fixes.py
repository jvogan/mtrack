"""Replies keep rate definitions, next steps, permissions and sweep limits clear."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from mtrack import check, cli, io, roundtrip, synth, trust, viewer
from mtrack.types import Calibration, Flag, Result


def test_synth_names_the_two_disappearance_denominators(tmp_path, monkeypatch, capsys):
    document, receipt = roundtrip._run_and_write_document(
        output_dir=tmp_path / "run", viewer_bundle=False,
    )
    result = io.read_result(receipt.parent / "result.json")
    segmented = result.summary["catastrophe_freq_per_min"]["unexplained_termination_rate"]
    whole_track = document["agreement"]["catastrophe_per_min"]["recovered_comet_disappearances"]
    assert round(segmented, 2) != round(whole_track, 2)
    line = trust.trust_for_result(result)["event_rates"]["line"]
    assert line.startswith("Comet disappearance rate")
    risk = result.summary["dynamics"]["catastrophe"]["risk_set"]
    assert (
        f"{segmented:.2f} comets stop being tracked per minute of growth after a comet's "
        f"fifth detection ({risk['n_events_upper']:,} endings)"
    ) in line, line
    assert risk["qualifying_detections"] == 5
    monkeypatch.setattr(roundtrip, "_run_and_write_document", lambda *a, **k: (document, receipt))
    for verbose in ([], ["--verbose"]):
        assert cli.main(["synth", "-o", str(receipt.parent), *verbose]) == 0
        text = " ".join(capsys.readouterr().out.split())
        assert f"{whole_track:.2f}" in text
        assert "whole-track time (at least 3 detections)" in text
        assert "ending rates use tracked growth after the track minimum" in text
        if not verbose:
            assert text.index("Quoting the last line") < text.index("rate bases")


def test_each_quantity_stores_its_next_step_and_the_cli_reads_it(tmp_path):
    movie, _ = synth.simulate_preset("easy", n_frames=30)
    for index, options in enumerate(({}, {"pixel_size_um": 107.0})):
        result = cli.track(movie, **options)
        block = result.qc["trust"]
        for quantity in trust.QUANTITIES:
            assert isinstance(block[quantity]["next_step"], str)
            assert block[quantity]["next_step"].strip()
        assert not block["event_rates"]["next_step"].startswith("quote")
        path = tmp_path / f"result-{index}.json"
        io.write_result(result, path)
        written = json.loads(path.read_text())["qc"]["trust"]
        assert written == block
        reopened = io.read_result(path)
        assert trust.trust_for_result(reopened) == block
        text = " ".join(cli._summarise(result).split())
        assert "next: " + block["growth_rate"]["next_step"] in text
        # A current stored instruction is the source of the printed words.
        block["growth_rate"]["next_step"] = "inspect the acquisition notes."
        assert "next: inspect the acquisition notes." in cli._summarise(result)
    block = trust.assess_trust(
        {"pixel_size_calibration": "metadata", "frame_interval_calibration": "metadata",
         "n_tracks_analysed": 40, "comet_mode": False,
         "catastrophe_sampling_collapse_suspected": True,
         # A recorded step per frame (2.1 px here) gives the growth rate
         # its expected error; without one it reads usable with caveats.
         "expected_step_px_at_20um_min": 3.0},
        # The recorded reversals sit outside all 40 growth fits, so only the
        # event rates are withheld (assess_trust withholds growth too when
        # the affected share is unknown or material).
        {"growth_rate_um_min": {"median": 14.2}, "catastrophe_freq_per_min": {"point": 1.7},
         "dynamics": {"phase_sampling_resolution": {
             "growth_rate_contains_unresolved_reversals": False,
             "n_growth_segments_with_unresolved_reversals": 0,
             "n_growth_segments": 40}}},
        [],
    )
    # comet_mode False is a labelled-tip run: its growth rate is not validated
    # against simulation, so the best it reads is usable with caveats.
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    assert [c["code"] for c in block["growth_rate"]["caveats"]] == ["labelled_tip_unvalidated"]
    assert block["event_rates"]["status"] == "withheld"
    assert "acquire faster" in block["event_rates"]["next_step"]
    assert block["growth_rate"]["next_step"] != block["event_rates"]["next_step"]


def test_atomic_outputs_use_normal_creation_permissions(tmp_path):
    movie, _ = synth.simulate_preset("easy", n_frames=20)
    result = cli.track(movie, keep_movie=True)
    for mask in (0o002, 0o027, 0o077):
        folder = tmp_path / oct(mask)
        folder.mkdir()
        previous = os.umask(mask)
        try:
            ordinary = folder / "ordinary.txt"
            ordinary.write_text("normal open")
            expected = stat.S_IMODE(ordinary.stat().st_mode)
            destination = folder / "result.json"
            destination.write_bytes(b"old result")
            destination.chmod(0o600)
            paths = [io.write_result(result, destination)]
            paths.extend(io.write_csv(result, folder / "tracks"))
            paths.append(viewer.write_html(result, folder / "review.html")[0])
            paths.append(synth.write_movie(movie, folder / "movie.tif"))
        finally:
            os.umask(previous)
        for path in paths:
            assert stat.S_IMODE(Path(path).stat().st_mode) == expected, path.name
        assert not list(folder.glob(".*.tmp"))
        assert not list(folder.glob(".movie.tif.*.tif"))


def test_an_unsuccessful_linking_sweep_stops_proposing_new_distances():
    for reference in (10.0, 9.5):
        runs = []
        for factor, p95, p99, crowded in (
            (0.75, 6.2, 7.3, 0.1), (1.0, 7.5, 8.4, 0.5), (1.5, 8.1, 10.2, 0.8),
        ):
            result = Result(
                calib=Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="metadata"),
                summary={"n_tracks_analysed": 14,
                         "growth_rate_um_min": {"median": 11.7}},
                qc={"pixel_size_calibration": "metadata", "frame_interval_calibration": "metadata",
                    "linking_distance_px": reference * factor,
                    "linking_gate_type": "displacement_and_prediction_residual",
                    "p95_step_px": p95, "p99_step_px": p99,
                    "fraction_detections_with_same_frame_neighbour_inside_gate": crowded},
                flags=([Flag("warn", "linking_too_permissive",
                             "Spots are too close together; narrow the linking distance.")]
                       if crowded > 0.3 else []),
            )
            runs.append(check._run_record(factor, result, reference * factor))
        spread = check._spread(runs)
        assert spread["n_runs_with_rate"] == 0
        conclusion = check._conclusion(runs, spread)
        assert "Changing the linking distance did not resolve" in conclusion
        assert "inspect detections and links" in conclusion
        assert "re-run" not in conclusion
        assert "run mtrack check" not in conclusion
        # A higher-priority acquisition fault still gets its specific remedy,
        # even if linking also failed somewhere in the sweep.
        reference_growth = runs[1]["growth_rate"]
        reference_growth["blocking_codes"].insert(0, "pixel_size_unknown")
        reference_growth["line"] = (
            "Growth rate withheld: pixel size is unknown; re-run with --pixel-size-um."
        )
        assert "re-run with --pixel-size-um" in check._conclusion(runs, spread)

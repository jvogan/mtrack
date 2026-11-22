"""``mtrack gallery`` is ``python -m mtrack.gallery``, and ``--csv`` help names its files.

The gallery command existed only as a module entry point that no help text
named. The subcommand hands its arguments to that entry point unchanged, so
there is one parser and one implementation.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, gallery, synth


def test_gallery_hands_every_argument_to_the_module_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], str]] = []

    def recording(argv: list[str], *, prog: str) -> int:
        seen.append((list(argv), prog))
        return 7

    monkeypatch.setattr(gallery, "main", recording)
    argv = ["out.html", "a.viewer.json", "--spec", "s.json", "--title", "EB3", "--max-mb", "5"]
    assert cli.main(["gallery", *argv]) == 7
    assert seen == [(argv, "mtrack gallery")]


def test_top_level_help_names_the_gallery(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert "gallery" in out
    assert "runs no tracking" in out


def test_gallery_help_is_the_module_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["gallery", "--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert "--spec" in out and "--max-tile-px" in out
    # It names the command the user typed; the module entry keeps its own name.
    assert out.startswith("usage: mtrack gallery ")
    assert "python -m mtrack.gallery" not in out
    with pytest.raises(SystemExit):
        gallery.main(["--help"])
    assert capsys.readouterr().out.startswith("usage: python -m mtrack.gallery ")


def test_every_gallery_option_has_help(capsys: pytest.CaptureFixture[str]) -> None:
    """--title, --max-tile-px, --max-frames and --quality had none; --spec cited a docstring."""
    import argparse

    with pytest.raises(SystemExit):
        cli.main(["gallery", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--title TITLE page title (default 'Review gallery')" in out
    assert "--max-tile-px PX longest side of a tile preview in pixels, 32 to 1024 (default 144)" in out
    assert "--max-frames N frames kept per tile, 1 to 2000" in out
    assert "--quality Q JPEG quality of tile frames, 30 to 95 (default 60)" in out
    assert "--max-mb MB ceiling for the whole page in MB (default 12)" in out
    assert "python -m pydoc mtrack.gallery" in out
    assert "module docstring" not in out

    seen: list[argparse.Action] = []
    original = argparse.ArgumentParser.parse_args

    def capture(parser, *args, **kwargs):
        seen.extend(parser._actions)
        return original(parser, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(argparse.ArgumentParser, "parse_args", capture)
        with pytest.raises(SystemExit):
            gallery.main(["--help"])
    capsys.readouterr()
    assert [action.dest for action in seen if not action.help] == []


def test_gallery_writes_a_page_from_a_tracked_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    movie, _truth = synth.simulate(
        n_frames=8, height_px=64, width_px=64, n_microtubules=4, seed=3,
        pixel_size_um=0.107, frame_interval_s=2.0,
    )
    path = tmp_path / "cell.ome.tif"
    tifffile.imwrite(
        path, np.asarray(getattr(movie, "frames", movie), dtype=np.float32),
        ome=True, metadata={"axes": "TYX"},
    )
    bundle = tmp_path / "cell.viewer.json"
    assert cli.main(["track", str(path), "--viewer-bundle", str(bundle)]) == 0
    capsys.readouterr()

    page = tmp_path / "review.html"
    assert cli.main(["gallery", str(page), str(bundle)]) == 0
    assert "1 movies, 1 tracked" in capsys.readouterr().out
    assert page.read_text(encoding="utf-8").lstrip().lower().startswith("<!doctype html")


def test_gallery_refusals_come_from_the_module(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["gallery", str(tmp_path / "review.json"), "x.viewer.json"]) == 2
    err = capsys.readouterr().err
    assert "must end in .html" in err
    assert "Usage: mtrack gallery OUT.html INPUT..." in err


@pytest.mark.parametrize("command", ["track", "apply-curation"])
def test_csv_help_names_all_three_files(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "also write PREFIX_tracks.csv, PREFIX_points.csv and PREFIX_segments.csv" in help_text

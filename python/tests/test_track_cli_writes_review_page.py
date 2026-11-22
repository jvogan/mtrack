"""``mtrack track --html`` writes the detection overlay that the flags reference. Apply
the same destination checks as for the other outputs.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, synth


@pytest.fixture(scope="module")
def movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    movie, _truth = synth.simulate(
        n_frames=10,
        height_px=96,
        width_px=96,
        n_microtubules=5,
        seed=11,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
    )
    frames = np.asarray(getattr(movie, "frames", movie), dtype=np.float32)
    path = tmp_path_factory.mktemp("page") / "comets.ome.tif"
    tifffile.imwrite(path, frames, ome=True, metadata={"axes": "TYX"})
    return path


def test_track_writes_the_review_page(
    movie_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    page = tmp_path / "comets.html"
    result_path = tmp_path / "comets.result.json"

    assert cli.main(["track", str(movie_path), "-o", str(result_path), "--html", str(page)]) == 0

    html = page.read_text(encoding="utf-8")
    assert html.lstrip().lower().startswith("<!doctype html")
    assert 'id="mtrack-bundle"' in html
    out = capsys.readouterr().out
    assert f"wrote {page} (" in out
    assert result_path.exists()


def test_the_page_alone_counts_as_an_output(
    movie_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    page = tmp_path / "only.html"
    assert cli.main(["track", str(movie_path), "--html", str(page)]) == 0
    assert page.exists()
    assert "nothing was written" not in capsys.readouterr().err


@pytest.mark.parametrize("name", ["comets.htm", "comets.json", "comets"])
def test_a_page_name_without_html_is_refused(
    movie_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    target = tmp_path / name
    assert cli.main(["track", str(movie_path), "--html", str(target)]) == 2
    assert "--html names the review page to write and must end in .html" in capsys.readouterr().err
    assert not target.exists()


def test_the_page_may_not_replace_another_output(
    movie_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    same = tmp_path / "same.html"
    assert cli.main(["track", str(movie_path), "-o", str(same), "--html", str(same)]) == 2
    err = capsys.readouterr().err
    assert "aliases" in err and "--html" in err and "nothing was written" in err
    assert not same.exists()


def test_the_page_may_not_replace_the_movie(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A movie whose own name ends in .html is the only way the suffix check
    # lets the page point at the input; the alias check must still refuse it.
    movie = tmp_path / "movie.html"
    movie.write_bytes(b"not a movie")
    assert cli.main(["track", str(movie), "--html", str(movie)]) == 2
    assert "aliases movie input" in capsys.readouterr().err
    assert movie.read_bytes() == b"not a movie"


def test_the_summary_is_told_which_page_this_run_wrote(
    movie_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag pointer can name the page only if the command passes it on."""
    seen: list[object] = []
    real = cli._summarise

    def recording(result: object, **kwargs: object) -> str:
        seen.append(kwargs.get("html_path"))
        return real(result, **kwargs)

    monkeypatch.setattr(cli, "_summarise", recording)
    page = tmp_path / "pointer.html"
    # The flags, and so the pointer, are in the --verbose report.
    assert cli.main(["track", str(movie_path), "--html", str(page), "--verbose"]) == 0
    assert seen == [str(page)]

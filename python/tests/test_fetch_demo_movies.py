"""`scripts/fetch_demo_movies.py --movie NAME` fetches named movies and nothing else.

No test touches the real archives. A small archive is served from this machine
with HTTP range support, or its members sit in a folder for `--from-dir`.
"""
from __future__ import annotations

import io
import re
import socket
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
import tifffile

from scripts import fetch_demo_movies as fetch

REAL_NAME = "DMSO_220412_cell0004_after.ome.tif"
PAD = 3 << 20


def _movie(seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 4000, size=(122, 6, 8), dtype=np.uint16)


def _tif_bytes(movie: np.ndarray) -> bytes:
    out = io.BytesIO()
    tifffile.imwrite(out, movie)
    return out.getvalue()


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Two small neuron movies and a 3 MB filler member, as an archive, as loose members and as catalogue rows."""
    members = {}
    rows = []
    for seed, (folder, name) in enumerate((("neurons", "DMSO_unit_a_after.ome.tif"),
                                           ("neurons-more", "Tax_unit_b_after.ome.tif"))):
        movie = _movie(seed)
        data = _tif_bytes(movie)
        member = f"unit/{folder}/{seed}.tif"
        members[member] = data
        rows.append((folder, name, member, fetch._sha256(data), fetch._pixels_sha256(movie[61:122])))
    zip_path = tmp_path / "unit.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as z:
        z.writestr("unit/filler.bin", np.random.default_rng(9).bytes(PAD))
        for member, data in members.items():
            z.writestr(member, data)
    loose = tmp_path / "members"
    loose.mkdir()
    for member, data in members.items():
        (loose / Path(member).name).write_bytes(data)
    monkeypatch.setattr(fetch, "NEURONS", tuple(rows))
    return SimpleArchive(zip_path, loose, rows)


class SimpleArchive:
    def __init__(self, zip_path: Path, loose: Path, rows: list) -> None:
        self.zip_path = zip_path
        self.loose = loose
        self.rows = rows
        self.size = zip_path.stat().st_size
        with zipfile.ZipFile(zip_path) as z:
            info = z.getinfo("unit/filler.bin")
        self.filler = (info.header_offset, info.header_offset + info.compress_size)

    def path(self, index: int) -> str:
        folder, name, *_ = self.rows[index]
        return f"{folder}/{name}"


@pytest.fixture
def server(archive, monkeypatch):
    """Serve the archive with HTTP range support and record every range asked for."""
    body = archive.zip_path.read_bytes()
    asked: list[tuple[int, int]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
            last = min(last, len(body) - 1)
            asked.append((first, last + 1))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(body)}")
            self.send_header("Content-Length", str(last + 1 - first))
            self.end_headers()
            self.wfile.write(body[first:last + 1])

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    for var in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(fetch, "NEURON_ARCHIVE", f"http://127.0.0.1:{httpd.server_port}/unit.zip")
    monkeypatch.setattr(fetch.RangeReader, "BLOCK", 64 << 10)
    yield asked
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def _memory_source(monkeypatch, members: dict[str, bytes], block: int):
    """A Source over a stored archive of `members`, served from memory; requests are recorded."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    body = out.getvalue()
    asked: list[tuple[int, int]] = []

    def get(self, start, stop, whole=False):
        self.bytes_read += stop - start
        if whole:
            return len(body)
        asked.append((start, stop))
        return body[start:stop]

    monkeypatch.setattr(fetch.RangeReader, "_get", get)
    monkeypatch.setattr(fetch.RangeReader, "BLOCK", block)
    directory = zipfile.ZipFile(io.BytesIO(body))
    infos = {info.filename: info for info in directory.infolist()}
    return fetch.Source("memory", None), body, asked, infos, directory.start_dir


def _read_member(source, members, asked, start_dir, name):
    """Read one member through Source; return the requests made before the central directory."""
    assert source.member(name, fetch._sha256(members[name])) == members[name]
    return [(a, b) for a, b in asked if a < start_dir]


def test_a_small_member_costs_one_request_and_reads_little_past_it(monkeypatch):
    rng = np.random.default_rng(1)
    members = {"a.bin": rng.bytes(20_000), "small.bin": rng.bytes(10_000), "b.bin": rng.bytes(300_000)}
    source, body, asked, infos, start_dir = _memory_source(monkeypatch, members, 64 << 10)
    (request,) = _read_member(source, members, asked, start_dir, "small.bin")
    info = infos["small.bin"]
    data_end = info.header_offset + 30 + len("small.bin") + info.compress_size
    assert request[0] == info.header_offset
    assert data_end <= request[1] <= data_end + fetch.LOCAL_EXTRA_SLACK


def test_a_large_member_is_read_in_pieces_of_at_most_one_block(monkeypatch):
    rng = np.random.default_rng(2)
    members = {"large.bin": rng.bytes(300_000), "after.bin": rng.bytes(200_000)}
    block = 64 << 10
    source, body, asked, infos, start_dir = _memory_source(monkeypatch, members, block)
    requests = _read_member(source, members, asked, start_dir, "large.bin")
    start, stop = fetch.member_span(infos["large.bin"], len(body))
    assert requests[0][0] == start and requests[-1][1] == stop
    assert all(b - a <= block for a, b in requests)
    assert all(left[1] == right[0] for left, right in zip(requests, requests[1:]))
    assert len(requests) == -(-(stop - start) // block)


def test_the_last_member_reads_nothing_past_the_end_of_the_archive(monkeypatch):
    rng = np.random.default_rng(3)
    members = {"a.bin": rng.bytes(50_000), "last.bin": rng.bytes(5_000)}
    source, body, asked, infos, _ = _memory_source(monkeypatch, members, 64 << 10)
    assert fetch.member_span(infos["last.bin"], len(body))[1] == len(body)
    assert source.member("last.bin", fetch._sha256(members["last.bin"])) == members["last.bin"]
    assert max(b for a, b in asked) <= len(body)


def test_catalogue_names_are_unique_without_their_folder():
    names = [path.split("/", 1)[1] for path in fetch.catalogue()]
    assert len(names) == len(set(names)) == 13
    assert f"neurons/{REAL_NAME}" in fetch.catalogue()


@pytest.mark.parametrize("given", [REAL_NAME, f"neurons/{REAL_NAME}"])
def test_a_name_resolves_with_or_without_its_folder(given):
    assert fetch.resolve_movies([given]) == {f"neurons/{REAL_NAME}"}


def test_movie_repeats_and_ignores_a_name_given_twice():
    chosen = fetch.resolve_movies([REAL_NAME, f"neurons/{REAL_NAME}", fetch.ZSTACK_NAME])
    assert chosen == {f"neurons/{REAL_NAME}", f"zstack/{fetch.ZSTACK_NAME}"}


def test_an_unknown_name_gets_a_one_line_error_naming_the_close_matches():
    with pytest.raises(SystemExit) as error:
        fetch.resolve_movies(["DMSO_220412_cell0006_after.ome.tif"])
    message = str(error.value)
    assert "\n" not in message
    assert message == (
        "unknown movie 'DMSO_220412_cell0006_after.ome.tif'; close matches: "
        "DMSO_220412_cell0003_after.ome.tif, DMSO_220412_cell0004_after.ome.tif, "
        "DMSO_220412_cell0005_after.ome.tif, DMSO_220412_cell0007_after.ome.tif, "
        "DMSO_220412_cell0008_after.ome.tif")


def test_a_wrong_folder_names_the_right_one_in_the_close_matches():
    with pytest.raises(SystemExit) as error:
        fetch.resolve_movies([f"neurons-more/{REAL_NAME}"])
    assert str(error.value).startswith(f"unknown movie 'neurons-more/{REAL_NAME}'; close matches: neurons/{REAL_NAME}")


def test_an_unknown_name_with_nothing_close_points_to_list():
    with pytest.raises(SystemExit) as error:
        fetch.resolve_movies(["zzz"])
    assert str(error.value) == "unknown movie 'zzz'; --list prints every name"


def test_a_movie_outside_the_chosen_set_is_refused():
    with pytest.raises(SystemExit, match=r"neurons/DMSO_220412_cell0004_after.ome.tif belongs to the neurons set, not the zstack set"):
        fetch.main(["--only", "zstack", "--movie", REAL_NAME])
    assert fetch.resolve_movies([REAL_NAME], only="neurons") == {f"neurons/{REAL_NAME}"}


def test_list_with_movie_prints_only_the_named_movies(tmp_path, capsys):
    assert fetch.main(["--list", "--movie", REAL_NAME, "--movie", fetch.ZSTACK_NAME, "--dest", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[1] for line in lines] == [f"neurons/{REAL_NAME}", f"zstack/{fetch.ZSTACK_NAME}"]
    assert lines[0].endswith("53e467366dd5c987ee3c31300d9c8908d932dcedfaa92dc39789d808ab5576f2")
    assert all(line.startswith("need  ") for line in lines)


def test_list_without_movie_still_prints_every_movie_and_honours_only(tmp_path, capsys):
    fetch.main(["--list", "--dest", str(tmp_path)])
    assert len(capsys.readouterr().out.splitlines()) == 13
    fetch.main(["--list", "--only", "zstack", "--dest", str(tmp_path)])
    assert capsys.readouterr().out.count("\n") == 1


def test_help_shows_the_movie_example_and_opens_no_connection(monkeypatch, capsys):
    def no_network(*args, **kwargs):
        raise AssertionError("--help opened a network connection")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    with pytest.raises(SystemExit) as stop:
        fetch.main(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert f"--movie {REAL_NAME}" in out
    assert "about 45 MB" in out


def test_movie_routes_a_neuron_name_to_the_neuron_archive_only(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fetch, "fetch_neurons", lambda dest, from_dir, chosen=None: calls.append(("neurons", chosen)) or 0)
    monkeypatch.setattr(fetch, "fetch_zstack", lambda dest, from_dir: calls.append(("zstack", None)) or 0)
    fetch.main(["--movie", REAL_NAME, "--dest", str(tmp_path)])
    assert calls == [("neurons", {f"neurons/{REAL_NAME}"})]


def test_movie_routes_the_z_stack_name_to_the_z_stack_archive_only(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fetch, "fetch_neurons", lambda dest, from_dir, chosen=None: calls.append("neurons") or 0)
    monkeypatch.setattr(fetch, "fetch_zstack", lambda dest, from_dir: calls.append("zstack") or 0)
    fetch.main(["--movie", f"zstack/{fetch.ZSTACK_NAME}", "--dest", str(tmp_path)])
    assert calls == ["zstack"]


def test_without_movie_both_sets_are_fetched_as_before(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fetch, "fetch_neurons", lambda dest, from_dir, chosen=None: calls.append(("neurons", len(chosen))) or 0)
    monkeypatch.setattr(fetch, "fetch_zstack", lambda dest, from_dir: calls.append(("zstack", 1)) or 0)
    fetch.main(["--dest", str(tmp_path)])
    assert calls == [("neurons", 13), ("zstack", 1)]
    calls.clear()
    fetch.main(["--only", "zstack", "--dest", str(tmp_path)])
    assert calls == [("zstack", 1)]


def test_from_dir_writes_only_the_named_movie(archive, tmp_path, capsys):
    dest = tmp_path / "out"
    assert fetch.main(["--movie", "Tax_unit_b_after.ome.tif", "--from-dir", str(archive.loose), "--dest", str(dest)]) == 0
    assert capsys.readouterr().out == "wrote neurons-more/Tax_unit_b_after.ome.tif\n"
    assert not (dest / "neurons").exists()
    written = tifffile.imread(dest / "neurons-more" / "Tax_unit_b_after.ome.tif")
    assert fetch._pixels_sha256(written) == archive.rows[1][4]


def test_from_dir_without_movie_writes_every_movie(archive, tmp_path):
    dest = tmp_path / "out"
    fetch.main(["--only", "neurons", "--from-dir", str(archive.loose), "--dest", str(dest)])
    assert sorted(p.name for p in dest.glob("*/*.tif")) == ["DMSO_unit_a_after.ome.tif", "Tax_unit_b_after.ome.tif"]


def test_a_member_that_differs_from_its_checksum_writes_nothing(archive, tmp_path):
    (archive.loose / "0.tif").write_bytes(b"not the published file")
    with pytest.raises(SystemExit, match="0.tif: SHA-256 differs from the published file; nothing was written."):
        fetch.main(["--movie", "DMSO_unit_a_after.ome.tif", "--from-dir", str(archive.loose), "--dest", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


def test_one_movie_reads_one_member_over_http(archive, server, tmp_path, capsys):
    dest = tmp_path / "out"
    assert fetch.main(["--movie", "DMSO_unit_a_after.ome.tif", "--dest", str(dest)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "wrote neurons/DMSO_unit_a_after.ome.tif"
    assert re.fullmatch(r"read 0\.\d MB over the network", out[1])
    assert [p.name for p in dest.glob("*/*.tif")] == ["DMSO_unit_a_after.ome.tif"]
    assert fetch._pixels_sha256(tifffile.imread(dest / archive.path(0))) == archive.rows[0][4]
    first, last = archive.filler
    assert not any(a < last and first < b for a, b in server if (a, b) != (0, 1))
    assert sum(b - a for a, b in server) < archive.size // 5


def test_a_second_run_finds_the_movie_and_reads_nothing(archive, server, tmp_path, capsys):
    argv = ["--movie", "neurons-more/Tax_unit_b_after.ome.tif", "--dest", str(tmp_path / "out")]
    fetch.main(argv)
    capsys.readouterr()
    server.clear()
    fetch.main(argv)
    assert capsys.readouterr().out == "have  neurons-more/Tax_unit_b_after.ome.tif\n"
    assert server == []

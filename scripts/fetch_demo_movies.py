"""Fetch the real movies behind the README's neuron and z-stack examples into data/demo.

The twelve EB3 neuron movies (Schelski and Bradke 2022, CC0) and the HeLa
lattice light-sheet z-stack (Roudot, Dean and Legant, u-track 3D example data,
CC BY 4.0) sit inside two large Zenodo archives. This script reads only the
members it needs, by HTTP range requests, checks each member's SHA-256, makes
the movies as THIRD_PARTY_DATA.md describes, and checks their pixels against
the SHA-256s below.

    python scripts/fetch_demo_movies.py                  # both sets
    python scripts/fetch_demo_movies.py --only neurons   # the neuron movies only
    python scripts/fetch_demo_movies.py --list           # every movie name, with its checksum
    python scripts/fetch_demo_movies.py --movie DMSO_220412_cell0004_after.ome.tif   # one movie
    python scripts/fetch_demo_movies.py --from-dir DIR   # members already on disk

`--movie NAME` takes a name as `--list` prints it, with or without its folder, and
can be repeated. A neuron movie then costs one archive member (about 45 MB) instead
of the whole set.

Neurons: each source movie holds two 61-frame acquisitions, before and after
treatment; data/demo keeps frames 61 to 121 (after) with 0.147 µm per pixel and
1 s per frame written into the OME metadata. Z-stack: the first 40 EB3 volumes
(channel 1) stacked as TZYX, with 0.1 µm per pixel, a 0.216 µm z step and 1 s
per volume written in.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import io
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import tifffile

NEURON_ARCHIVE = "https://zenodo.org/records/7114108/files/figS15_raw_data.zip?download=1"
ZSTACK_ARCHIVE = "https://zenodo.org/records/6881276/files/prometaphase.zip?download=1"

#: (folder, file written, archive member, member SHA-256, pixel SHA-256 of the file written)
NEURONS = (
    ("neurons", "DMSO_220412_cell0003_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0003/cell/220412_cell0003__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "65ff8e9519348e63609fa18a33cffc8bb86cf53d1935d79e50cd45116fa2aacc",
     "404036d3db94aa49182cd1cd44c067926710b93af01b6b643ec8320491739371"),
    ("neurons", "DMSO_220412_cell0004_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0004/cell/220412_cell0004__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "781209e25dd845bd4c3ba8f9103ff83b1b93629a0a94c57b7d7d31ec7c166e50",
     "53e467366dd5c987ee3c31300d9c8908d932dcedfaa92dc39789d808ab5576f2"),
    ("neurons", "DMSO_220412_cell0005_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0005/cell/220412_cell0005__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "056e1946480716b872054f3c7fb22f3340ff86cb5bd4b07db628c53d8e398cc8",
     "8ef8e07264c086559ffd265ca58b5ce48e05b2bc93b77c0ce86e94c7ef0fcaae"),
    ("neurons", "Tax_220412_cell0000_after.ome.tif",
     "figS15/Tax-EB/220412/cell0000/cell/220412_cell0000__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "fa044fef3d9784194bab2d2698eaacd8b7996cebbba25018fd5ec4b8636843e4",
     "ce33eb3a1ff6545ff3265435a2571368652e2e2b4bcdc161623ef534e3101ed2"),
    ("neurons", "Tax_220412_cell0001_after.ome.tif",
     "figS15/Tax-EB/220412/cell0001/cell/220412_cell0001__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "5235d68cd3ea871ed4c02d3541c1bee64df61169e211937ebf7c7e11932abdd2",
     "10c9a552830d07c454cf6d0924cb3676209d0c1c1e9b248bac7535c1b4a92e93"),
    ("neurons", "Tax_220412_cell0002_after.ome.tif",
     "figS15/Tax-EB/220412/cell0002/cell/220412_cell0002__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "88d4962800ae603a55add4094a7e4198aba853f29c01b8b2def5bef855b23daf",
     "416841933d4b20a254932e7eaadb0338fec4cb4a28505bd2bf888eb7fec9095b"),
    ("neurons-more", "DMSO_220412_cell0007_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0007/cell/220412_cell0007__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "e86b14ac3cd35569dfe483e28b3a7f642fc935f992def1a4e318719e70f2f073",
     "5fe899508907450c7c16bdd038e607e00f0470496fc7b4f32bab4ad94ada3eeb"),
    ("neurons-more", "DMSO_220412_cell0008_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0008/cell/220412_cell0008__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "b761ce7848fbf6d8e71c787c2f2c203faf9648dd174cc5834fc88bf14faaf2d2",
     "833ba58e35367a7a831751f77356e12fa44eee74f3d79303f2da65d12886fa4f"),
    ("neurons-more", "DMSO_220412_cell0010_after.ome.tif",
     "figS15/DMSO-EB/220412/cell0010/cell/220412_cell0010__03d_DMSO-EB_MT-RF_treatment_hstack_registered.tif",
     "83f617911875d43cd05f66b3d7f39e4cd0f2fe878ba7a3cfb3299d43877b907c",
     "5883d80f96fcccf149192361e75dd84ef3db8ad25b1ed2be44fa5df9a79ee09f"),
    ("neurons-more", "Tax_220412_cell0003_after.ome.tif",
     "figS15/Tax-EB/220412/cell0003/cell/220412_cell0003__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "0123aeff65c54a576c032d2768e37cd23537cb74487915949828d8616062c43d",
     "3b587919d5c521798669d3f6bb77097f27ad0a05bf9a46858170f9724f17087d"),
    ("neurons-more", "Tax_220412_cell0004_after.ome.tif",
     "figS15/Tax-EB/220412/cell0004/cell/220412_cell0004__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "d2ff53eb54c3ab0f102c4b2c15f1edf788258717e0010df205aea419b5b3ee86",
     "1a663853f93fd3c6f09fc5d1bf5b1cbf8dec1d75c004a9d93bc7c3e0531ccee9"),
    ("neurons-more", "Tax_220412_cell0007_after.ome.tif",
     "figS15/Tax-EB/220412/cell0007/cell/220412_cell0007__03a_Tax-EB_MT-RF_treatment_hstack_registered.tif",
     "b52d00d556f2d91023e572dcdd0ec024263cabbe51b982cab0c0446ceb8446a2",
     "419ebe548df72d869b7fdd667f94863acc1b5b4568052cf31eac169e83e26250"),
)

ZSTACK_NAME = "hela_eb3_lattice_lightsheet.ome.tif"
ZSTACK_PIXELS_SHA256 = "14f7d2d1cd7022349c777023272d427cf4e01abedbce46b4bd74894b2b067a5c"
#: (volume number, member SHA-256) for prometaphase/ch1/subvol-ch-1-frame-NNNN.tif
ZSTACK_MEMBERS = (
    ("0001", "c00510e62706c1452fea8bc954c4e2dd6f3c52799f74e0a4496c1d408df016ec"),
    ("0002", "ab62382b0494ab57a2516d6c6ff7f2fcdaaf8c3b32e49e74d9aed3d2991d54dd"),
    ("0003", "0772022b07e908228d738243e242ee40d2b92d27e773b2450867b1b4bdbaa878"),
    ("0004", "64aa5673beffd78980afa5a6578e6cca8ff35796430e76f985526b913663cc53"),
    ("0005", "cc88f449ed2326691a534cdf58ba2003a1b7c74f0fb64b3eafd7caed85688ae2"),
    ("0006", "f2b22de9d1ae670341e5ed0c25666a41b4f694e55db44b9843fe12e27dd832f0"),
    ("0007", "2281f74843d947ce14aec632cf092bf8d1e84a68c1d347abc5279a1f9ac07275"),
    ("0008", "5471288af62060d8e4d204160d3927cb4dc454baf60a406ea937b48842a49b09"),
    ("0009", "d2d0d6bd15a44a1e34768981b4527d73980158cb064bbe0b11f92f66967dd318"),
    ("0010", "b24f9b6e744fc97fd8e9a9887fab95a22b2e6960a0ef963ed512bf770b1fd1f1"),
    ("0011", "21756d50a2a5a86ff928ad32494bcc33834bacb0457192347b785ee307e4d332"),
    ("0012", "ced0023451d6ac4307120616b3c9296b93e2b740c4d07016e1a80345f8db1d72"),
    ("0013", "c5d91690c68f592ac1b9c2285b5f9ae7617f33901736056a68e5f05618e05205"),
    ("0014", "2bd034cd490a954d593a7cb6cecf3067acacf8617bf6e90d379a955ccbb69ed0"),
    ("0015", "efa66db14f485782fcaeacb619d6fc34991fd63e158f7b304b3901385a478390"),
    ("0016", "66e6a9fe1f009ef377e522f5691063f8e453d44c221761e12966940027106caf"),
    ("0017", "efba38660ff6ffaacdd3277af40fda9485d83355b6f3432fcbfcc08372c92466"),
    ("0018", "278ad1c8892739869573a36e922d98eab5be626ea256db46d2de4f2d2a012ed7"),
    ("0019", "98f6c1c29af36c9c1e24a453a59581ea791bc6e73363b46e67732bef2b098bd9"),
    ("0020", "6acd5394aab478521f142780e8c3318392313e80ee4b2b0e030ca4d98e53e337"),
    ("0021", "420fd36d55eb47dbc7c1a9ed38ee08d7fde25337d55dbd84184500a06ea62a22"),
    ("0022", "cc908880d26a7c810fe9a55577e2dd0d07711504e864b8578830a7b0a9d6793e"),
    ("0023", "169eb7c54ad93cdda597496b0a432bafd5095dfe9a6d9604ed1761a7551cb6c9"),
    ("0024", "b1f545784f3458a0ca8902fec555a100c26eca108941050c611b82f292c1738b"),
    ("0025", "45879acc53b0b01413a5d1cba71f8f2077a2bc98db8a42e92af86f90221f3806"),
    ("0026", "ef2b7e737225347d08ad3b8bda8071b212788c2cfde9cb9224d16fb0e71c6f89"),
    ("0027", "e98345fd18414f843b1de3c3545725545ca6b242c7d4d832102d81c2b9125b21"),
    ("0028", "1f44c8fe6c305296dfa34598e24d6dbb3fb2d1745b8df596716accdb5d8521c9"),
    ("0029", "ad2f031424c139179ced5a6048fe27acbe70d22233e434444ee95eb1ba7c9ab0"),
    ("0030", "e4de8ac8cb8b763e2effd2038ac80deda575f5aa16cb74bce79b6468d29a34c6"),
    ("0031", "a9f9442decf6db60a8c1ded1757f5ccbeaa0168bf0a19a187a44c817687836cf"),
    ("0032", "682dc8cd55d2ca934999e622b35abd247e5cf19ab8c2c2db5b4740db7833941c"),
    ("0033", "c67d0717ae6ea1bee41b0a50ea62d76bf75c15eeb19a23b2f8a127c85786a8ee"),
    ("0034", "611348d8b2c86b10f065100db790a7b0a59499e83e950406e5ad755c1453ac9c"),
    ("0035", "7a96cce70000f03a552da77d1be55ed5b457dcb0b5dd6b4202aa4ed8f0364790"),
    ("0036", "f3af0e618c9d8d5ebf44ce06068d61e0a4aefa3be3e87df5869cbf0a782324fa"),
    ("0037", "371c67113966c9ceeae5f14d5e9ca6c7b445bd4e12af3ecf1d68ceb9484fc5c1"),
    ("0038", "18b0cec34217c8e36fc2957425b0d8e8b2da61e0b4c42914aea0ae743d5254c6"),
    ("0039", "6f122de4f4419291dcc4a8f502aeb6dd5e12a2e0d9818f3ac2f6214d45081401"),
    ("0040", "3d59dae125ad5015990f64c9cb35280dd3966dc812913e3fe060396c67731f52"),
)


#: Bytes allowed for a member's local extra field, whose length only the local header records.
LOCAL_EXTRA_SLACK = 1024


def member_span(info: zipfile.ZipInfo, size: int) -> tuple[int, int]:
    """The archive bytes zipfile reads for one member: local header, name, extra field and data."""
    name = info.orig_filename.encode("utf-8" if info.flag_bits & 0x800 else "cp437")
    stop = info.header_offset + 30 + len(name) + LOCAL_EXTRA_SLACK + info.compress_size
    return info.header_offset, min(size, stop)


class RangeReader(io.RawIOBase):
    """A remote file read by HTTP range requests of at most BLOCK bytes, for zipfile.

    A read fetches the bytes it asks for. A read that starts inside the span set
    by `expect` fetches the rest of that span instead, so one archive member
    costs one request per BLOCK and at most LOCAL_EXTRA_SLACK bytes past its data.
    """

    BLOCK = 8 << 20

    def __init__(self, url: str) -> None:
        self.url = url
        self.pos = 0
        self._start = 0
        self._buffer = b""
        self._span = (0, 0)
        self.bytes_read = 0
        self.size = self._get(0, 1, whole=True)

    def expect(self, start: int, stop: int) -> None:
        """Fetch [start, stop) for the reads that follow: one archive member."""
        self._span = (start, stop)

    def fetch_stop(self, n: int) -> int:
        """Where the request for a read of `n` bytes at the current position ends."""
        start, stop = self._span
        end = stop if start <= self.pos < stop else self.pos + n
        return min(self.size, end, self.pos + self.BLOCK)

    def _get(self, start: int, stop: int, whole: bool = False):
        headers = {"Range": f"bytes={start}-{stop - 1}", "User-Agent": "mtrack-fetch-demo-movies"}
        for attempt in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(self.url, headers=headers), timeout=120) as reply:
                    if reply.status != 206:
                        raise OSError(f"the server ignored the range request (HTTP {reply.status})")
                    data = reply.read()
                    self.bytes_read += len(data)
                    if whole:
                        return int(reply.headers["Content-Range"].rsplit("/", 1)[1])
                if len(data) != stop - start:
                    raise OSError(f"got {len(data)} of {stop - start} bytes")
                return data
            except (OSError, urllib.error.URLError):
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        raise AssertionError("unreachable")

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = (offset, self.pos + offset, self.size + offset)[whence]
        return self.pos

    def read(self, n: int = -1) -> bytes:
        n = self.size - self.pos if n is None or n < 0 else min(n, self.size - self.pos)
        out = bytearray()
        while n > 0:
            if not self._start <= self.pos < self._start + len(self._buffer):
                self._buffer, self._start = self._get(self.pos, self.fetch_stop(n)), self.pos
            chunk = self._buffer[self.pos - self._start:self.pos - self._start + n]
            out += chunk
            self.pos += len(chunk)
            n -= len(chunk)
        return bytes(out)

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pixels_sha256(array: np.ndarray) -> str:
    return _sha256(np.ascontiguousarray(array).astype("<u2").tobytes())


class Source:
    """Archive members, read from the archive over HTTP or from a folder of members."""

    def __init__(self, url: str, from_dir: Path | None) -> None:
        self.url = url
        self.from_dir = from_dir
        self._zip: zipfile.ZipFile | None = None
        self._reader: RangeReader | None = None

    @property
    def bytes_read(self) -> int:
        """Bytes received over the network so far."""
        return 0 if self._reader is None else self._reader.bytes_read

    def member(self, name: str, sha256: str) -> bytes:
        if self.from_dir is not None:
            data = (self.from_dir / Path(name).name).read_bytes()
        else:
            if self._zip is None:
                self._reader = RangeReader(self.url)
                self._zip = zipfile.ZipFile(self._reader)
            self._reader.expect(*member_span(self._zip.getinfo(name), self._reader.size))
            data = self._zip.read(name)
        if _sha256(data) != sha256:
            raise SystemExit(f"{Path(name).name}: SHA-256 differs from the published file; nothing was written.")
        return data


def _write(path: Path, array: np.ndarray, pixels_sha256: str, metadata: dict) -> None:
    if _pixels_sha256(array) != pixels_sha256:
        raise SystemExit(f"{path.name}: the pixels differ from the expected movie; nothing was written.")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    tifffile.imwrite(part, array, ome=True, compression="zlib", metadata=metadata)
    part.replace(path)


def _done(path: Path, pixels_sha256: str) -> bool:
    return path.is_file() and _pixels_sha256(tifffile.imread(path)) == pixels_sha256


def catalogue() -> dict[str, str]:
    """Every movie the script writes, as `--list` prints it: path under the folder, then its set."""
    rows = {f"{folder}/{name}": "neurons" for folder, name, *_ in NEURONS}
    rows[f"zstack/{ZSTACK_NAME}"] = "zstack"
    return rows


def _close_matches(name: str, by_name: dict[str, str]) -> list[str]:
    """Up to five catalogue names that read like `name`, with their folder if `name` had one."""
    bare = name.rsplit("/", 1)[-1]
    scored = sorted((-difflib.SequenceMatcher(None, bare, other).ratio(), other) for other in by_name)
    near = [other for score, other in scored if -score >= 0.8][:5]
    return [by_name[other] if "/" in name else other for other in near]


def resolve_movies(names: list[str], only: str | None = None) -> set[str]:
    """Turn `--movie` names, with or without their folder, into catalogue paths."""
    rows = catalogue()
    by_name = {path.split("/", 1)[1]: path for path in rows}
    chosen: set[str] = set()
    for name in names:
        path = name if name in rows else by_name.get(name)
        if path is None:
            near = _close_matches(name, by_name)
            hint = f"close matches: {', '.join(near)}" if near else "--list prints every name"
            raise SystemExit(f"unknown movie {name!r}; {hint}")
        if only not in (None, rows[path]):
            raise SystemExit(f"{path} belongs to the {rows[path]} set, not the {only} set")
        chosen.add(path)
    return chosen


def fetch_neurons(dest: Path, from_dir: Path | None, chosen: set[str] | None = None) -> int:
    """Write the neuron movies (all, or those in `chosen`); return the bytes read over the network."""
    source = Source(NEURON_ARCHIVE, from_dir)
    for folder, name, member, member_sha256, pixels_sha256 in NEURONS:
        if chosen is not None and f"{folder}/{name}" not in chosen:
            continue
        out = dest / folder / name
        if _done(out, pixels_sha256):
            print(f"have  {folder}/{name}")
            continue
        movie = tifffile.imread(io.BytesIO(source.member(member, member_sha256)))
        _write(out, movie[61:122], pixels_sha256, {
            "axes": "TYX", "PhysicalSizeX": 0.147, "PhysicalSizeY": 0.147,
            "PhysicalSizeXUnit": "µm", "PhysicalSizeYUnit": "µm",
            "TimeIncrement": 1.0, "TimeIncrementUnit": "s"})
        print(f"wrote {folder}/{name}")
    return source.bytes_read


def fetch_zstack(dest: Path, from_dir: Path | None) -> int:
    """Write the z-stack; return the bytes read over the network."""
    out = dest / "zstack" / ZSTACK_NAME
    if _done(out, ZSTACK_PIXELS_SHA256):
        print(f"have  zstack/{ZSTACK_NAME}")
        return 0
    source = Source(ZSTACK_ARCHIVE, from_dir)
    volumes = [
        tifffile.imread(io.BytesIO(source.member(f"prometaphase/ch1/subvol-ch-1-frame-{n}.tif", sha256)))
        for n, sha256 in ZSTACK_MEMBERS
    ]
    _write(out, np.stack(volumes), ZSTACK_PIXELS_SHA256, {
        "axes": "TZYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1, "PhysicalSizeZ": 0.216,
        "PhysicalSizeXUnit": "µm", "PhysicalSizeYUnit": "µm", "PhysicalSizeZUnit": "µm",
        "TimeIncrement": 1.0, "TimeIncrementUnit": "s"})
    print(f"wrote zstack/{ZSTACK_NAME}")
    return source.bytes_read


def main(argv: list[str] | None = None) -> int:
    paragraphs = __doc__.split("\n\n")
    parser = argparse.ArgumentParser(
        description=paragraphs[0], epilog="\n\n".join(paragraphs[2:4]),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", type=Path, default=Path("data/demo"), help="folder to write into (default data/demo)")
    parser.add_argument("--only", choices=("neurons", "zstack"), help="fetch one set only")
    parser.add_argument("--movie", action="append", default=[], metavar="NAME",
                        help="fetch one movie, named as --list prints it (repeatable)")
    parser.add_argument("--from-dir", type=Path, help="read archive members from this folder instead of the network")
    parser.add_argument("--list", action="store_true", help="print each file it would write with its pixel checksum; fetch nothing")
    args = parser.parse_args(argv)
    rows = catalogue()
    chosen = resolve_movies(args.movie, args.only) if args.movie else set(rows)
    pixels_of = {f"{folder}/{name}": pixels for folder, name, _, _, pixels in NEURONS}
    pixels_of[f"zstack/{ZSTACK_NAME}"] = ZSTACK_PIXELS_SHA256
    if args.list:
        for path, group in rows.items():
            if path in chosen and args.only in (None, group):
                state = "have" if _done(args.dest / path, pixels_of[path]) else "need"
                print(f"{state}  {path}  pixels sha256 {pixels_of[path]}")
        return 0
    received = 0
    if args.only in (None, "neurons") and any(rows[path] == "neurons" for path in chosen):
        received += fetch_neurons(args.dest, args.from_dir, chosen)
    if args.only in (None, "zstack") and f"zstack/{ZSTACK_NAME}" in chosen:
        received += fetch_zstack(args.dest, args.from_dir)
    if received:
        print(f"read {received / 1e6:.1f} MB over the network")
    return 0


if __name__ == "__main__":
    sys.exit(main())

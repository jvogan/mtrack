#!/usr/bin/env python3
"""Install the built wheel in isolation and exercise its public dataset API."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import venv
import zipfile
from pathlib import Path, PurePosixPath

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 release job
    import tomli as tomllib  # type: ignore[no-redef]

from release_files import (
    PYTHON_PACKAGE_FILES,
    RELEASE_MANIFEST_HINT,
    WHEEL_DIST_INFO_FILES,
)


ROOT = Path(__file__).resolve().parents[1]

# Every third-party top-level module the package imports, and the distribution
# that provides it. ``pip install mtrack`` must pull each of these in on its
# own: a module that arrives only because some other dependency happens to
# require it is undeclared, and a resolver is free to stop supplying it.
# ``pillow`` was exactly that — reachable only through scikit-image.
IMPORT_PROVIDERS = {
    "PIL": "pillow",
    "imageio": "imageio",
    "matplotlib": "matplotlib",
    "numpy": "numpy",
    "pandas": "pandas",
    "scipy": "scipy",
    "skimage": "scikit-image",
    "tifffile": "tifffile",
}

# Imports that are allowed to be absent from a default install because the code
# guards them: ``mtrack.io`` and ``mtrack.datasets`` fall back to a hardened
# stdlib XML parser or raise with an install hint when ``defusedxml`` is
# missing; ``imageio_ffmpeg`` backs compressed-video frame counting/decoding
# behind ``mtrack[video]``; and ``trackpy`` backs the opt-in
# ``method="trackpy"`` linker behind ``mtrack[trackpy]``;
# ``geff`` and ``networkx`` read and write GEFF tracks in ``mtrack.interop``
# and raise with an install hint when missing.
# Anything else that is neither here nor in IMPORT_PROVIDERS is an
# unclassified import and fails the gate.
OPTIONAL_THIRD_PARTY_IMPORTS = frozenset(
    {"defusedxml", "geff", "imageio_ffmpeg", "networkx", "trackpy"}
)


def normalized_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def imported_top_level_modules(archive: zipfile.ZipFile) -> set[str]:
    """Top-level module names imported by the wheel's own Python sources."""
    modules: set[str] = set()
    for name in sorted(archive.namelist()):
        if not name.startswith("mtrack/") or not name.endswith(".py"):
            continue
        tree = ast.parse(archive.read(name).decode("utf-8"), filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".", 1)[0])
    return {
        module
        for module in modules
        if module != "mtrack" and module not in sys.stdlib_module_names
    }


def validate_declared_dependencies(archive: zipfile.ZipFile, metadata: str) -> None:
    imported = imported_top_level_modules(archive)
    unclassified = sorted(
        imported - set(IMPORT_PROVIDERS) - OPTIONAL_THIRD_PARTY_IMPORTS
    )
    if unclassified:
        raise SystemExit(
            f"the package imports unclassified third-party modules: {unclassified}; "
            "add each to IMPORT_PROVIDERS with the distribution that ships it, or "
            "to OPTIONAL_THIRD_PARTY_IMPORTS if the import is guarded"
        )
    required = {
        IMPORT_PROVIDERS[module] for module in imported if module in IMPORT_PROVIDERS
    }
    declared: set[str] = set()
    for line in metadata.splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        requirement = line.split(":", 1)[1].strip()
        specifier, _, marker = requirement.partition(";")
        if "extra ==" in marker:
            continue
        match = re.match(r"[A-Za-z0-9._-]+", specifier)
        if not match:
            raise SystemExit(f"wheel metadata has an unparsable requirement: {line}")
        declared.add(normalized_distribution(match.group(0)))
    undeclared = sorted(
        provider
        for provider in required
        if normalized_distribution(provider) not in declared
    )
    if undeclared:
        raise SystemExit(
            f"the package imports {undeclared} but the wheel does not require it "
            "unconditionally; add it to [project.dependencies] rather than relying "
            "on another dependency to supply it"
        )


def project_version() -> str:
    project = tomllib.loads((ROOT / "python" / "pyproject.toml").read_text())
    return project["project"]["version"]


def validate_wheel_archive(archive: zipfile.ZipFile, version: str) -> set[str]:
    names: set[str] = set()
    for info in archive.infolist():
        path = PurePosixPath(info.filename)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in info.filename
            or info.filename in names
        ):
            raise SystemExit(f"wheel contains an unsafe or duplicate path: {info.filename}")
        names.add(info.filename)
        if info.is_dir():
            continue
        if info.create_system == 3:
            kind = stat.S_IFMT(info.external_attr >> 16)
            if kind not in {0, stat.S_IFREG}:
                raise SystemExit(f"wheel contains a non-regular entry: {info.filename}")

    expected_package = {f"mtrack/{relative}" for relative in PYTHON_PACKAGE_FILES}
    actual_package = {
        name for name in names if name.startswith("mtrack/") and not name.endswith("/")
    }
    missing = sorted(expected_package - actual_package)
    unexpected = sorted(actual_package - expected_package)
    if missing or unexpected:
        raise SystemExit(
            "wheel package files differ from the reviewed release manifest: "
            f"missing={missing}, unexpected={unexpected}"
        )

    dist_info_root = f"mtrack-{version}.dist-info"
    expected_regular = expected_package | {
        f"{dist_info_root}/{relative}" for relative in WHEEL_DIST_INFO_FILES
    }
    actual_regular = {name for name in names if not name.endswith("/")}
    if actual_regular != expected_regular:
        raise SystemExit(
            "wheel regular files differ from the reviewed release manifest: "
            f"missing={sorted(expected_regular - actual_regular)}, "
            f"unexpected={sorted(actual_regular - expected_regular)}"
            f"\n{RELEASE_MANIFEST_HINT}"
        )
    validate_declared_dependencies(
        archive, archive.read(f"{dist_info_root}/METADATA").decode("utf-8")
    )
    return names


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", nargs="?")
    args = parser.parse_args()
    version = project_version()
    wheels = (
        [Path(args.wheel)]
        if args.wheel
        else sorted((ROOT / "python" / "dist").glob(f"mtrack-{version}-*.whl"))
    )
    if len(wheels) != 1 or not wheels[0].is_file():
        raise SystemExit(
            f"expected exactly one built mtrack {version} wheel, found "
            f"{[str(path) for path in wheels]}"
        )
    wheel = wheels[0].resolve()

    with zipfile.ZipFile(wheel) as archive:
        names = validate_wheel_archive(archive, version)
        if "mtrack/_data/registry.json" not in names:
            raise SystemExit("wheel omits mtrack/_data/registry.json")
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8")
        if "\nLicense-Expression: MIT\n" not in metadata:
            raise SystemExit("wheel metadata omits the MIT licence expression")
        if not any(name.endswith(".dist-info/licenses/LICENSE") for name in names):
            raise SystemExit("wheel omits its MIT licence text")
        if not any(name.endswith(".dist-info/licenses/NOTICE") for name in names):
            raise SystemExit("wheel omits its NOTICE")
        if "\n\n# mtrack\n" not in metadata:
            raise SystemExit("wheel long description is empty or not the package README")

    with tempfile.TemporaryDirectory(prefix="mtrack-wheel-smoke-") as raw:
        scratch = Path(raw)
        environment = scratch / "venv"
        venv.EnvBuilder(with_pip=True, system_site_packages=False).create(environment)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        # Without PYTHONPATH for pip as well as for the probe: a source tree on
        # it that holds ``mtrack.egg-info`` (an editable install leaves one in
        # ``python/src``) makes pip report the wheel as already installed and
        # skip it, and the isolated probe then finds no ``mtrack`` at all.
        clean_env = dict(os.environ)
        clean_env.pop("PYTHONPATH", None)
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                str(wheel),
            ],
            cwd=scratch,
            env=clean_env,
            check=True,
        )
        subprocess.run(
            [str(python), "-m", "pip", "check"],
            cwd=scratch,
            env=clean_env,
            check=True,
        )
        probe = """
import json
from pathlib import Path
import mtrack
from mtrack import cli, datasets, synth
entries = datasets.load_registry()
registry = datasets.registry_path()
data = datasets.data_dir()
assert entries
assert registry.is_file()
assert "site-packages" in str(registry)
assert "site-packages" not in str(data)
movie, _ = synth.simulate_preset(
    "easy",
    n_frames=8,
    height_px=64,
    width_px=64,
    n_microtubules=2,
    seed_margin_px=8.0,
    max_length_um=4.0,
    burn_in_s=0.0,
)
result = cli.track(
    movie,
    auto_params=False,
    sigma_px=1.5,
    threshold_snr=5.0,
    min_separation_px=2.0,
    edge_margin_px=3.0,
    max_distance_px=8.0,
    min_track_length_frames=2,
    run_dynamics=False,
)
assert result.source.n_frames == 8
kymograph = mtrack.build_kymograph_document(
    movie,
    mode="line",
    line_yx=[(16, 8), (16, 48)],
    marker_mode="lattice",
)
kymograph_html = Path("installed-kymograph.html")
mtrack.write_kymograph_html(kymograph, kymograph_html)
kymograph_text = kymograph_html.read_text(encoding="utf-8")
assert "connect-src 'none'" in kymograph_text
assert "MTrackKymograph.mount" in kymograph_text
assert kymograph["kymograph_id"] in kymograph_text
print(json.dumps({
    "mtrack": mtrack.__version__,
    "entries": len(entries),
    "registry": str(registry),
    "data_dir": str(data),
    "tracks": result.n_tracks,
    "kymograph_rois": len(kymograph["rois"]),
    "kymograph_html_bytes": kymograph_html.stat().st_size,
}))
"""
        # The probe resolves the default data folder below a scratch home, so
        # the "writable cache" it reports is never the real home's folder.
        probe_home = scratch / "home"
        probe_home.mkdir()
        probe_env = dict(clean_env, HOME=str(probe_home), USERPROFILE=str(probe_home))
        for name in ("XDG_DATA_HOME", "LOCALAPPDATA", "APPDATA"):
            probe_env.pop(name, None)
        completed = subprocess.run(
            [str(python), "-I", "-c", probe],
            cwd=scratch,
            env=probe_env,
            text=True,
            capture_output=True,
            check=True,
        )
        report = json.loads(completed.stdout)
        print(
            f"wheel smoke passed: mtrack {report['mtrack']}, "
            f"{report['entries']} registry entries, installed pipeline "
            f"{report['tracks']} tracks, {report['kymograph_rois']} kymograph ROI, "
            f"{report['kymograph_html_bytes']} byte offline HTML, "
            f"writable cache {report['data_dir']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

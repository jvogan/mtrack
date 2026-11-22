"""Regressions for release-procedure/workflow parity."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from mtrack import __version__ as MTRACK_VERSION

from scripts import check_release_doc
from scripts.python_safe_path import (
    PYTHON_SAFE_PATH_MAX_CHARS,
    python_module_argv,
)
from scripts.check_structured_files import load_yaml_documents


ROOT = Path(__file__).resolve().parents[2]


def test_release_python_source_roots_are_explicit_existing_directories(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    root.mkdir()
    link = tmp_path / "source-link"
    link.symlink_to(root, target_is_directory=True)
    argv = python_module_argv("mtrack", source_roots=[link])
    assert str(root.resolve()) in argv
    for bad in (Path(""), Path("relative"), Path("~/source"), tmp_path / "missing"):
        with pytest.raises((ValueError, FileNotFoundError)):
            python_module_argv("mtrack", source_roots=[bad])
    with pytest.raises(ValueError, match="NUL bytes"):
        python_module_argv("mtrack", source_roots=[Path("bad\0root")])
    with pytest.raises(ValueError, match="at most 4096 characters"):
        python_module_argv(
            "mtrack",
            source_roots=[Path("/" + "a" * PYTHON_SAFE_PATH_MAX_CHARS)],
        )


def test_python_safe_path_launchers_share_one_contract(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    python_argv = python_module_argv(
        "mtrack", ["--help"], source_roots=[source]
    )[1:]
    node_script = (
        "import { isolatedPythonModuleArgv } from "
        "'./connector/scripts/lib/python-safe-path.mjs'; "
        "console.log(JSON.stringify(isolatedPythonModuleArgv("
        "[process.argv[1]], 'mtrack', ['--help'])));"
    )
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", node_script, str(source)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(completed.stdout) == python_argv


def test_environment_preserving_launcher_rejects_relative_pythonpath_cwd(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "hostile-loaded"
    hostile = (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('loaded')\n"
        "raise RuntimeError('hostile cwd loaded')\n"
    )
    (tmp_path / "sitecustomize.py").write_text(hostile, encoding="utf-8")
    (tmp_path / "runpy.py").write_text(hostile, encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = "."
    completed = subprocess.run(
        python_module_argv("json.tool", ["--help"], isolated=False),
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert not marker.exists()


def test_normalise_preserves_static_gates_and_plugin_determinism() -> None:
    assert check_release_doc._normalise(
        'test "$("$STATIC_ENV/bin/zizmor" --version)" = "zizmor 1.28.0"'
    ) == 'test "$(zizmor --version)" = "zizmor 1.28.0"'
    assert check_release_doc._normalise(
        '"$STATIC_ENV/bin/cffconvert" --validate'
    ) == "cffconvert --validate"
    assert check_release_doc._normalise(
        "python scripts/build_plugin.py --skip-build --verify-determinism"
    ) == "python scripts/build_plugin.py --verify-determinism"
    assert check_release_doc._normalise(
        'git diff --check "${BASE_SHA}" HEAD'
    ) == "git diff --check"
    assert check_release_doc._normalise(
        'MTRACK_PYTHON="$(python -c \'import sys; print(sys.executable)\')" '
        "npm --prefix connector run smoke:python-compat"
    ) == (
        "MTRACK_PYTHON=<python> "
        "npm --prefix connector run smoke:python-compat"
    )


def test_meaningful_workflow_gate_cannot_be_exempted_as_static_plumbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = tmp_path / "release-gates.yml"
    workflow.write_text(
        "jobs:\n"
        "  release:\n"
        "    steps:\n"
        "      - run: python scripts/release_safety_smoke.py\n",
        encoding="utf-8",
    )
    release_doc = tmp_path / "RELEASE.md"
    release_doc.write_text("# Release\n", encoding="utf-8")
    install_doc = tmp_path / "INSTALL.md"
    install_doc.write_text(
        "```bash\n"
        + "\n".join(check_release_doc.PORTABLE_INSTALL_GATES)
        + "\n```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(check_release_doc, "WORKFLOW", workflow)
    monkeypatch.setattr(check_release_doc, "RELEASE_DOC", release_doc)
    monkeypatch.setattr(check_release_doc, "INSTALL_DOC", install_doc)

    with pytest.raises(SystemExit, match="release_safety_smoke"):
        check_release_doc.main()

    release_doc.write_text(
        "```bash\npython scripts/release_safety_smoke.py\n```\n",
        encoding="utf-8",
    )
    assert check_release_doc.main() == 0


def test_install_portable_gate_block_cannot_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = tmp_path / "release-gates.yml"
    workflow.write_text("jobs: {}\n", encoding="utf-8")
    release_doc = tmp_path / "RELEASE.md"
    release_doc.write_text("# Release\n", encoding="utf-8")
    install_doc = tmp_path / "INSTALL.md"
    commands = list(check_release_doc.PORTABLE_INSTALL_GATES)
    install_doc.write_text(
        "```bash\n" + "\n".join(commands[:-1]) + "\n```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(check_release_doc, "WORKFLOW", workflow)
    monkeypatch.setattr(check_release_doc, "RELEASE_DOC", release_doc)
    monkeypatch.setattr(check_release_doc, "INSTALL_DOC", install_doc)

    with pytest.raises(SystemExit, match="viewer/save-seam"):
        check_release_doc.main()

    install_doc.write_text(
        "```bash\n" + "\n".join(commands) + "\n```\n",
        encoding="utf-8",
    )
    assert check_release_doc.main() == 0


def test_workflow_step_environment_is_part_of_documented_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = tmp_path / "release-gates.yml"
    workflow.write_text(
        "jobs:\n"
        "  compat:\n"
        "    steps:\n"
        "      - env:\n"
        "          MTRACK_PYTHON: /opt/python/bin/python\n"
        "        run: npm --prefix connector run smoke:python-compat\n",
        encoding="utf-8",
    )
    release_doc = tmp_path / "RELEASE.md"
    release_doc.write_text(
        "```bash\n"
        + "npm --prefix connector run smoke:python-compat\n"
        + "```\n",
        encoding="utf-8",
    )
    install_doc = tmp_path / "INSTALL.md"
    install_doc.write_text(
        "```bash\n"
        + "\n".join(check_release_doc.PORTABLE_INSTALL_GATES)
        + "\n```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(check_release_doc, "WORKFLOW", workflow)
    monkeypatch.setattr(check_release_doc, "RELEASE_DOC", release_doc)
    monkeypatch.setattr(check_release_doc, "INSTALL_DOC", install_doc)

    with pytest.raises(SystemExit, match="MTRACK_PYTHON"):
        check_release_doc.main()

    release_doc.write_text(
        "```bash\n"
        "MTRACK_PYTHON=/opt/python/bin/python "
        "npm --prefix connector run smoke:python-compat\n"
        "```\n",
        encoding="utf-8",
    )
    assert check_release_doc.main() == 0


def test_install_examples_do_not_combine_strict_doctor_with_offline_mode() -> None:
    package = json.loads((ROOT / "connector" / "package.json").read_text())
    assert "--strict" in package["scripts"]["doctor:unregistered"]
    install = (ROOT / "docs" / "INSTALL.md").read_text()
    assert "npm run doctor -- --skip-config --live-demos --allow-offline" in install
    assert "doctor:unregistered -- --live-demos --allow-offline" not in install
    assert 'Path.cwd() / "python" / "src"' not in install
    assert 'MTRACK_ROOT = Path("/absolute/path/to/mtrack")' in install
    assert 'mode "rw"' in install
    assert 'mode "ro"' not in install
    assert "MTRACK_DATA_HOME" in install
    clone = "git clone https://github.com/jvogan/mtrack.git"
    assert "Clone the repository" in install
    assert install.index("Clone the repository") < install.index(clone)
    assert 'marketplace add "$(pwd)/dist/mtrack-plugin" --scope local' in install
    assert (
        "plugin install mtrack@mtrack-tools --scope local --config python_path=auto"
        in install
    )


def test_contributing_builds_kymograph_assets_before_checking_tracked_freshness() -> None:
    contributing = (ROOT / "CONTRIBUTING.md").read_text()
    build = "node kymograph-viewer/build.mjs\n"
    check = "git diff --exit-code -- python/src/mtrack/_kymograph_assets.py\n"
    assert build in contributing
    assert check in contributing
    assert contributing.index(build) < contributing.index(check)
    # Running --check immediately after a write only verifies the bytes the
    # preceding command just produced. The git comparison is against the
    # committed evidence and is the freshness claim the release gate needs.
    assert "node kymograph-viewer/build.mjs --check" not in contributing
    readme = (ROOT / "README.md").read_text()
    assert "[`CITATION.cff`](CITATION.cff)" in readme


def test_pypi_long_description_guard_rejects_prepublication_prose() -> None:
    from scripts import check_release_metadata

    valid = (
        "python -m pip install mtrack\n"
        "mtrack synth --preset easy\n"
        "Supported platforms are macOS and Linux on Python 3.10 or later.\n"
    )
    check_release_metadata.validate_pypi_long_description(valid)
    with pytest.raises(SystemExit, match="pre-publication"):
        check_release_metadata.validate_pypi_long_description(
            valid + "No public PyPI installation is claimed.\n"
        )
    with pytest.raises(SystemExit, match="pre-publication"):
        check_release_metadata.validate_pypi_long_description(
            valid + "No PyPI release is uploaded yet.\n"
        )
    with pytest.raises(SystemExit, match="synthetic input"):
        check_release_metadata.validate_pypi_long_description(
            valid.replace("mtrack synth --preset easy\n", "")
        )


def test_documentation_derivative_attribution_guard_covers_docs_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import check_release_metadata

    relative = "docs/images/reviewed-cc-by-derivative.png"
    source_record = "https://doi.org/10.5281/zenodo.14043236"
    monkeypatch.setattr(
        check_release_metadata,
        "ATTRIBUTED_DOCUMENTATION_DERIVATIVES",
        {relative: source_record},
    )
    artifact = tmp_path / relative
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"reviewed derivative")
    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    complete = f"{relative}\n{source_record}\n"
    check_release_metadata.validate_documentation_derivative_attribution(complete)
    with pytest.raises(SystemExit, match="documentation derivative"):
        check_release_metadata.validate_documentation_derivative_attribution(
            source_record
        )
    with pytest.raises(SystemExit, match="source record"):
        check_release_metadata.validate_documentation_derivative_attribution(relative)


def test_readme_film_size_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import check_release_metadata

    film = tmp_path / "docs/media/mtrack-demo.mp4"
    film.parent.mkdir(parents=True)
    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    with film.open("wb") as handle:
        handle.truncate(50_000_000)
        check_release_metadata.validate_demo_film_size()
        handle.truncate(50_000_001)
        with pytest.raises(SystemExit, match=r"mtrack-demo\.mp4 exceeds 50 MB"):
            check_release_metadata.validate_demo_film_size()


def test_restricted_model_outputs_cannot_ship_as_documentation_media(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import check_release_metadata

    policy = (
        "no SAM 3-produced mask is distributed; custom non-OSI SAM License; "
        "not for shipped generated media; "
        "https://github.com/facebookresearch/sam3/blob/main/LICENSE"
    )
    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    check_release_metadata.validate_restricted_model_output_policy(policy)

    artifact = tmp_path / "docs" / "images" / "comparison-sam3-output.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"model output")
    with pytest.raises(SystemExit, match="restricted-model"):
        check_release_metadata.validate_restricted_model_output_policy(policy)


def test_runtime_version_sources_are_single_source_and_mutation_guarded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import check_release_metadata

    relatives = (
        "connector/src/version.ts",
        "connector/src/stdio-server.ts",
        "connector/app/bridge.ts",
        "python/src/mtrack/io.py",
        "python/src/mtrack/_provenance.py",
        "python/src/mtrack/viewer.py",
    )
    for relative in relatives:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / relative).read_text(), encoding="utf-8")
    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    check_release_metadata.validate_runtime_version_sources(MTRACK_VERSION)

    bridge = tmp_path / "connector" / "app" / "bridge.ts"
    bridge.write_text(
        bridge.read_text().replace(
            "version: MTRACK_VERSION", "version: '9.9.9'"
        ),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="independent runtime version"):
        check_release_metadata.validate_runtime_version_sources(MTRACK_VERSION)


def test_execution_receipt_uses_a_stable_source_build_identifier() -> None:
    from scripts import check_release_metadata

    receipt = {
        "source_revision": None,
        "source_dirty": None,
        "source_tree_sha256": "b" * 64,
        "parameter_profile_sha256": "c" * 64,
    }
    check_release_metadata.validate_source_receipt(receipt)

    for mutation, message in (
        ({"source_revision": "d" * 40}, "must not stamp Git HEAD"),
        ({"source_dirty": True}, "must not stamp Git dirty state"),
        ({"source_tree_sha256": "short"}, "source_tree_sha256"),
        ({"parameter_profile_sha256": None}, "parameter_profile_sha256"),
    ):
        changed = {**receipt, **mutation}
        with pytest.raises(SystemExit, match=message):
            check_release_metadata.validate_source_receipt(changed)


def test_skill_qc_table_is_complete_and_mutation_guarded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import check_release_metadata

    for relative in (
        "python/src/mtrack/types.py",
        "docs/ASSISTANT_REFERENCE.md",
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((ROOT / relative).read_text(), encoding="utf-8")
    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    check_release_metadata.validate_skill_qc_table()

    skill = tmp_path / "docs" / "ASSISTANT_REFERENCE.md"
    skill.write_text(
        "\n".join(
            line
            for line in skill.read_text().splitlines()
            if not line.startswith("| `no_calibration` |")
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="not complete"):
        check_release_metadata.validate_skill_qc_table()


def test_registration_delegates_node_resolution_to_real_launcher() -> None:
    config = (
        ROOT / "connector" / "scripts" / "lib" / "claude-science-config.mjs"
    ).read_text()
    launcher = (ROOT / "connector" / "scripts" / "run-mtrack-mcp.sh").read_text()
    doctor = (ROOT / "connector" / "scripts" / "doctor.mjs").read_text()
    install = (ROOT / "docs" / "INSTALL.md").read_text()
    assert "command: '/bin/bash'" in config
    assert "args: [paths.launcher]" in config
    assert "Node.js 22.12 or newer is required" in launcher
    assert "spawn('/bin/bash', [paths.launcher]" in doctor
    assert "not a versioned `node` path" in install
    assert "actually spawns `/bin/bash` with the launcher" in install


def test_release_workflow_keeps_history_timeouts_and_orphan_gates_wired() -> None:
    workflow_text = (ROOT / ".github" / "workflows" / "release-gates.yml").read_text()
    [workflow] = load_yaml_documents(workflow_text)
    jobs = workflow["jobs"]
    assert workflow["concurrency"]["cancel-in-progress"] == (
        "${{ github.ref != 'refs/heads/main' }}"
    )
    for job in jobs.values():
        assert isinstance(job.get("timeout-minutes"), int)
    for job_name in ("python", "macos"):
        checkout = jobs[job_name]["steps"][0]
        assert checkout["with"]["fetch-depth"] == 0
    assert jobs["python-minimum"]["steps"][0]["with"]["fetch-depth"] == 0

    required = (
        "node viewer/build-check.mjs",
        "python connector/fixtures/make-curated-unknown-count-fixture.py --check",
        "node viewer/seam.mjs connector/fixtures/minimal-bundle.v1.json connector/fixtures/float-bundle.v1.json",
        "python -m pip install --upgrade -r .github/python-release-tools.txt",
        "--snapshot <scratch>",
        "-c .github/python-minimum-constraints.txt",
        "-r .github/python-minimum-tools.txt",
        "npm --prefix connector run smoke:app -- fixtures/float-bundle.v1.json",
    )
    run_commands = check_release_doc.workflow_commands()
    for command in required:
        assert any(command in run_command for run_command in run_commands)
    minimum_install = jobs["python-minimum"]["steps"][3]["run"]
    assert minimum_install.index("npm --prefix connector ci") < (
        minimum_install.index("npm --prefix connector run notices")
    ) < minimum_install.index("python scripts/check_release_metadata.py")
    release_tools = (ROOT / ".github" / "python-release-tools.txt").read_text()
    assert "PyYAML==6.0.3" in release_tools.splitlines()


def test_minimum_constraints_are_derived_from_pyproject_floors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github = tmp_path / ".github"
    github.mkdir()
    constraints = github / "python-minimum-constraints.txt"
    constraints.write_text("numpy==1.24.0\npytest==7.4.0\n", encoding="utf-8")
    (github / "python-release-tools.txt").write_text(
        "build==1.4.0\npip-audit==2.10.0\n", encoding="utf-8"
    )
    (github / "python-minimum-tools.txt").write_text(
        "build==1.4.0\n", encoding="utf-8"
    )
    project = {
        "project": {
            "dependencies": ["numpy>=1.24"],
            "optional-dependencies": {
                "dev": ["pytest>=7.4"],
                "video": ["imageio-ffmpeg>=0.4.9"],
            },
        }
    }
    constraints.write_text(
        "numpy==1.24.0\npytest==7.4.0\nimageio-ffmpeg==0.4.9\n",
        encoding="utf-8",
    )
    from scripts import check_release_metadata

    monkeypatch.setattr(check_release_metadata, "ROOT", tmp_path)
    check_release_metadata.validate_minimum_dependency_constraints(project)
    constraints.write_text("numpy==1.25.0\npytest==7.4.0\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="disagree"):
        check_release_metadata.validate_minimum_dependency_constraints(project)

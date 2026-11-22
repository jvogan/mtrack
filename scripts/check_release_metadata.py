#!/usr/bin/env python3
"""Cross-check release metadata, licences, registries, and data attribution."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 release job
    import tomli as tomllib  # type: ignore[no-redef]

try:
    # The wheel smoke is the canonical import-provider audit: it derives the
    # package's top-level imports AST-wise and maps them to distributions.
    from wheel_smoke import IMPORT_PROVIDERS
except ModuleNotFoundError:  # ``python -m scripts.check_release_metadata``
    script_directory = str(Path(__file__).resolve().parent)
    if script_directory not in sys.path:
        sys.path.insert(0, script_directory)
    from wheel_smoke import IMPORT_PROVIDERS

try:
    from check_structured_files import load_yaml_documents
except ModuleNotFoundError:  # ``python -m scripts.check_release_metadata``
    script_directory = str(Path(__file__).resolve().parent)
    if script_directory not in sys.path:
        sys.path.insert(0, script_directory)
    from check_structured_files import load_yaml_documents


ROOT = Path(__file__).resolve().parents[1]
DEMO_FILM = "docs/media/mtrack-demo.mp4"
DEMO_FILM_MAX_BYTES = 50_000_000
ATTRIBUTED_DOCUMENTATION_DERIVATIVES = {
}
RESTRICTED_MODEL_OUTPUT_GLOBS = (
    "docs/images/*sam3*",
    # Historical generators used this neutral name for a three-panel figure
    # whose third panel is a SAM 3 mask overlay.
    "docs/images/segbench-tirf-crossing-zoom.png",
)


def normalized_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def normalized_floor(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+(?:\.\d+)*", value):
        raise SystemExit(f"minimum dependency floor is not numeric: {value!r}")
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def validate_pypi_long_description(contents: str) -> None:
    """Reject immutable package-page prose that is stale before upload."""
    if not re.search(r"python\s+-m\s+pip\s+install\s+mtrack(?:\s|$)", contents):
        raise SystemExit(
            "python/README.md must advertise the immutable PyPI install command: "
            "python -m pip install mtrack"
        )
    if "mtrack synth" not in contents:
        raise SystemExit(
            "python/README.md quick start must create its own synthetic input"
        )
    for stale_publication_claim in (
        "no public PyPI installation",
        "install from a reviewed source checkout",
        "unreleased release candidate",
        "No PyPI release",
        "uploaded yet",
    ):
        if stale_publication_claim.lower() in contents.lower():
            raise SystemExit(
                "python/README.md is immutable PyPI metadata and still carries a "
                f"pre-publication claim: {stale_publication_claim!r}"
            )
    if not re.search(r"Python\s+3\.10\s+or\s+later", contents):
        raise SystemExit(
            "python/README.md must describe requires-python='>=3.10' without "
            "inventing an upper Python bound"
        )


def validate_documentation_derivative_attribution(contents: str) -> None:
    """Keep redistributed documentation figures in the attribution inventory."""
    for relative, source_record in ATTRIBUTED_DOCUMENTATION_DERIVATIVES.items():
        artifact = ROOT / relative
        if not artifact.is_file():
            raise SystemExit(f"attributed documentation derivative is missing: {relative}")
        if relative not in contents:
            raise SystemExit(
                f"THIRD_PARTY_DATA.md omits documentation derivative {relative}"
            )
        if source_record not in contents:
            raise SystemExit(
                f"THIRD_PARTY_DATA.md omits the source record for {relative}"
            )


def validate_demo_film_size() -> None:
    film = ROOT / DEMO_FILM
    if film.is_file() and film.stat().st_size > DEMO_FILM_MAX_BYTES:
        raise SystemExit(f"{DEMO_FILM} exceeds 50 MB")


def validate_restricted_model_output_policy(contents: str) -> None:
    """Keep non-OSI/gated model-generated media out of release documentation."""
    shipped = sorted(
        path.relative_to(ROOT).as_posix()
        for pattern in RESTRICTED_MODEL_OUTPUT_GLOBS
        for path in ROOT.glob(pattern)
        if path.is_file()
    )
    if shipped:
        raise SystemExit(
            "restricted-model generated media is present in the release tree: "
            + ", ".join(shipped)
        )
    prose = " ".join(contents.split())
    required = (
        "no SAM 3-produced",
        "non-OSI SAM License",
        "https://github.com/facebookresearch/sam3/blob/main/LICENSE",
        "not for shipped generated media",
    )
    missing = [token for token in required if token not in prose]
    if missing:
        raise SystemExit(
            "THIRD_PARTY_DATA.md does not record the restricted-model output "
            "policy completely; missing: " + ", ".join(missing)
        )


def validate_runtime_version_sources(declared_version: str) -> None:
    """Keep document identity and both connector surfaces on one version source."""
    version_source = (ROOT / "connector" / "src" / "version.ts").read_text()
    match = re.fullmatch(
        r"/\*\* Canonical connector runtime version, gated against release metadata\. \*/\n"
        r"export const MTRACK_VERSION = ['\"]([^'\"]+)['\"];\n",
        version_source,
    )
    if match is None or match.group(1) != declared_version:
        raise SystemExit(
            "connector/src/version.ts must be the canonical connector runtime "
            f"version {declared_version!r}"
        )

    connector_consumers = {
        "connector/src/stdio-server.ts": "./version.js",
        "connector/app/bridge.ts": "../src/version.js",
    }
    for relative, module_path in connector_consumers.items():
        contents = (ROOT / relative).read_text()
        import_pattern = re.compile(
            rf"import\s+\{{\s*MTRACK_VERSION\s*\}}\s+from\s+"
            rf"['\"]{re.escape(module_path)}['\"]"
        )
        if not import_pattern.search(contents):
            raise SystemExit(
                f"{relative} does not import the canonical MTRACK_VERSION"
            )
        if re.search(r"\bversion\s*:\s*['\"]\d+\.\d+\.\d+", contents):
            raise SystemExit(f"{relative} carries an independent runtime version")
        if "version: MTRACK_VERSION" not in contents:
            raise SystemExit(f"{relative} does not use MTRACK_VERSION at runtime")

    io_tree = ast.parse((ROOT / "python" / "src" / "mtrack" / "io.py").read_text())
    imports_python_version = any(
        isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module is None
        and any(alias.name == "__version__" for alias in node.names)
        for node in io_tree.body
    )
    aliases_python_version = any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "MTRACK_VERSION"
            for target in node.targets
        )
        and isinstance(node.value, ast.Name)
        and node.value.id == "__version__"
        for node in io_tree.body
    )
    if not imports_python_version or not aliases_python_version:
        raise SystemExit(
            "python/src/mtrack/io.py must derive every result-document version "
            "from mtrack.__version__"
        )

    provenance_tree = ast.parse(
        (ROOT / "python" / "src" / "mtrack" / "_provenance.py").read_text()
    )
    provenance_imports_version = any(
        isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module is None
        and any(alias.name == "__version__" for alias in node.names)
        for node in provenance_tree.body
    )
    if not provenance_imports_version:
        raise SystemExit(
            "python/src/mtrack/_provenance.py must derive its semantic version "
            "from mtrack.__version__"
        )

    viewer_tree = ast.parse(
        (ROOT / "python" / "src" / "mtrack" / "viewer.py").read_text()
    )
    result_writer = next(
        (
            node
            for node in viewer_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "result_to_dict"
        ),
        None,
    )
    if result_writer is None:
        raise SystemExit("python/src/mtrack/viewer.py has no result_to_dict")
    parameters = {
        arg.arg
        for arg in (
            result_writer.args.posonlyargs
            + result_writer.args.args
            + result_writer.args.kwonlyargs
        )
    }
    if "mtrack_version" in parameters:
        raise SystemExit(
            "viewer.result_to_dict must not accept a second version that can "
            "rewrite mtrack_version and result_id"
        )


def validate_source_receipt(receipt: object) -> None:
    """Require a deterministic, content-addressed execution receipt."""
    if not isinstance(receipt, dict):
        raise SystemExit("execution receipt is not a JSON object")
    if receipt.get("source_revision") is not None:
        raise SystemExit("deterministic execution receipt must not stamp Git HEAD")
    if receipt.get("source_dirty") is not None:
        raise SystemExit("deterministic execution receipt must not stamp Git dirty state")
    for key, length in (
        ("source_tree_sha256", 64),
        ("parameter_profile_sha256", 64),
    ):
        value = receipt.get(key)
        if not isinstance(value, str) or not re.fullmatch(
            rf"[0-9a-f]{{{length}}}", value
        ):
            raise SystemExit(f"execution receipt has no valid {key}")


def validate_clean_source_checkout() -> str:
    """Fail unless Git is clean and its source can emit a stable receipt."""
    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, text=True
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=ROOT,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("release source is not a readable Git checkout") from exc
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise SystemExit("release source has no canonical 40-character Git HEAD")
    if status.strip():
        raise SystemExit(
            "release source checkout is dirty; commit or remove every tracked and "
            "untracked non-ignored file before building"
        )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "python" / "src")
    code = (
        "import json; from mtrack._provenance import execution_receipt; "
        "print(json.dumps(execution_receipt({}), sort_keys=True))"
    )
    try:
        raw = subprocess.check_output(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=environment,
            text=True,
        )
        receipt = json.loads(raw)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise SystemExit("release source could not emit an execution receipt") from exc
    validate_source_receipt(receipt)
    return revision


def validate_skill_qc_table() -> None:
    """Require the assistant reference's full flag table to list every built-in code.

    The table moved from SKILL.md to docs/ASSISTANT_REFERENCE.md, which the
    skill names on its last line.
    """
    types_tree = ast.parse(
        (ROOT / "python" / "src" / "mtrack" / "types.py").read_text()
    )
    levels: dict[str, str] | None = None
    for node in types_tree.body:
        if not isinstance(node, ast.AnnAssign):
            continue
        if isinstance(node.target, ast.Name) and node.target.id == "QC_FLAG_LEVELS":
            value = ast.literal_eval(node.value)
            if isinstance(value, dict):
                levels = value
            break
    if levels is None or not levels:
        raise SystemExit("python/src/mtrack/types.py has no readable QC_FLAG_LEVELS")

    skill = (ROOT / "docs" / "ASSISTANT_REFERENCE.md").read_text()
    match = re.search(
        r"^## 5\. Read the QC before reporting anything\n(?P<section>[\s\S]*?)"
        r"^## 6\.",
        skill,
        flags=re.MULTILINE,
    )
    if match is None:
        raise SystemExit("ASSISTANT_REFERENCE.md has no bounded §5 QC table")
    documented = set(
        re.findall(r"^\| `([^`]+)` \|", match.group("section"), flags=re.MULTILINE)
    )
    expected = set(levels)
    if documented != expected:
        raise SystemExit(
            "ASSISTANT_REFERENCE.md §5 QC table is not complete: "
            f"missing={sorted(expected - documented)}, "
            f"unexpected={sorted(documented - expected)}"
        )


def validate_minimum_dependency_constraints(pyproject: dict) -> None:
    """Hold the Python 3.10 floor lane to every direct dependency floor."""
    requirements = list(pyproject["project"].get("dependencies", []))
    for extra_requirements in pyproject["project"].get(
        "optional-dependencies", {}
    ).values():
        requirements.extend(extra_requirements)
    expected: dict[str, tuple[int, ...]] = {}
    for requirement in requirements:
        match = re.fullmatch(
            r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*>=\s*"
            r"(\d+(?:\.\d+)*)(?:\s*,\s*<\s*\d+(?:\.\d+)*)?(?:\s*;.*)?\s*",
            requirement,
        )
        if not match:
            raise SystemExit(
                "minimum-dependency CI requires one readable >= floor for each "
                f"default/optional requirement; found {requirement!r}"
            )
        name = normalized_distribution(match.group(1))
        floor = normalized_floor(match.group(2))
        previous = expected.get(name)
        if previous is not None and previous != floor:
            raise SystemExit(f"Python dependency {name} declares conflicting floors")
        expected[name] = floor

    constraints_path = ROOT / ".github" / "python-minimum-constraints.txt"
    constrained: dict[str, tuple[int, ...]] = {}
    for raw_line in constraints_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(
            r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\d+(?:\.\d+)*)", line
        )
        if not match:
            raise SystemExit(f"invalid minimum-dependency constraint: {line!r}")
        name = normalized_distribution(match.group(1))
        if name in constrained:
            raise SystemExit(f"duplicate minimum-dependency constraint: {name}")
        constrained[name] = normalized_floor(match.group(2))
    if constrained != expected:
        raise SystemExit(
            "Python minimum-dependency constraints disagree with pyproject floors: "
            f"constraints={constrained}, expected={expected}"
        )

    def pinned_tools(path: Path) -> dict[str, str]:
        pins: dict[str, str] = {}
        for raw_line in path.read_text().splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(
                r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9._+-]*)",
                line,
            )
            if not match:
                raise SystemExit(f"invalid pinned Python tool requirement: {line!r}")
            name = normalized_distribution(match.group(1))
            if name in pins:
                raise SystemExit(f"duplicate pinned Python tool requirement: {name}")
            pins[name] = match.group(2)
        return pins

    release_tools = pinned_tools(ROOT / ".github" / "python-release-tools.txt")
    minimum_tools = pinned_tools(ROOT / ".github" / "python-minimum-tools.txt")
    expected_tools = {
        name: version
        for name, version in release_tools.items()
        if name != "pip-audit"
    }
    if minimum_tools != expected_tools:
        raise SystemExit(
            "Python minimum-lane tool pins disagree with the canonical release "
            f"tools after the documented pip-audit exclusion: {minimum_tools} "
            f"!= {expected_tools}"
        )


def javascript_import_providers() -> dict[str, str]:
    """Read the connector's explicit distribution-to-import translation."""
    source = (ROOT / "connector" / "scripts" / "lib" / "python-env.mjs").read_text()
    block = re.search(
        r"export const RUNTIME_IMPORT_PROVIDERS = Object\.freeze\(\{\n"
        r"(?P<body>[\s\S]*?)\n\}\);",
        source,
    )
    if not block:
        raise SystemExit(
            "connector/scripts/lib/python-env.mjs has no readable "
            "RUNTIME_IMPORT_PROVIDERS map"
        )
    providers: dict[str, str] = {}
    for line in block.group("body").splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(
            r"\s*(?:['\"](?P<quoted>[^'\"]+)['\"]|(?P<bare>[A-Za-z0-9_-]+))"
            r"\s*:\s*['\"](?P<module>[^'\"]+)['\"]\s*,?\s*",
            line,
        )
        if not match:
            raise SystemExit(
                "connector/scripts/lib/python-env.mjs has an unparseable "
                f"runtime import-provider line: {line.strip()!r}"
            )
        distribution = match.group("quoted") or match.group("bare")
        providers[normalized_distribution(distribution)] = match.group("module")
    if not providers:
        raise SystemExit(
            "connector/scripts/lib/python-env.mjs has an empty "
            "RUNTIME_IMPORT_PROVIDERS map"
        )
    return providers


def validate_runtime_dependency_probe(pyproject: dict) -> None:
    """Ensure every unconditional dependency is covered by the probe audit."""
    canonical = {
        normalized_distribution(distribution): module
        for module, distribution in IMPORT_PROVIDERS.items()
    }
    connector_map = javascript_import_providers()
    if connector_map != canonical:
        raise SystemExit(
            "connector interpreter-probe mappings disagree with the canonical "
            f"wheel import-provider map: {connector_map} != {canonical}"
        )
    declared: set[str] = set()
    for requirement in pyproject["project"].get("dependencies", []):
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        if not match:
            raise SystemExit(
                f"python [project.dependencies] has an unparsable requirement: {requirement!r}"
            )
        declared.add(normalized_distribution(match.group(0)))
    providers = set(canonical)
    missing = sorted(declared - providers)
    stale = sorted(providers - declared)
    if missing or stale:
        details = []
        if missing:
            details.append(f"unmapped declared dependencies: {missing}")
        if stale:
            details.append(f"stale import-provider mappings: {stale}")
        raise SystemExit(
            "Python runtime dependency probe is incoherent with "
            f"python/pyproject.toml; {'; '.join(details)}. "
            "Update the explicit import-to-distribution map before release."
        )


def parse_node_version(value: str, label: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", value.strip())
    if not match:
        raise SystemExit(f"{label} has no exact Node version: {value!r}")
    return tuple(int(part) for part in match.groups())


def parse_node_engine(value: str, label: str) -> tuple[int, int, int]:
    match = re.fullmatch(r">=(\d+)\.(\d+)\.(\d+)", value.strip())
    if not match:
        raise SystemExit(f"{label} has no exact Node minimum engine: {value!r}")
    return tuple(int(part) for part in match.groups())


def validate_node_floor(
    requirements: dict,
    connector: dict,
    lock: dict,
) -> tuple[int, int, int]:
    """Compare Node floors and require Actions to track their latest major."""
    release_value = requirements.get("node", {}).get("minimum_version")
    if not isinstance(release_value, str):
        raise SystemExit("RELEASE_REQUIREMENTS.json has no node.minimum_version")
    node_versions = {
        "RELEASE_REQUIREMENTS.json": parse_node_version(
            release_value, "RELEASE_REQUIREMENTS.json node.minimum_version"
        ),
        "connector/package.json": parse_node_engine(
            connector.get("engines", {}).get("node", ""),
            "connector/package.json engines.node",
        ),
        "connector/package-lock.json": parse_node_engine(
            lock["packages"][""]["engines"]["node"],
            "connector/package-lock.json packages[''].engines.node",
        ),
    }

    launcher = (ROOT / "connector" / "scripts" / "run-mtrack-mcp.sh").read_text()
    launcher_match = re.search(r"Node\.js (\d+\.\d+) or newer is required", launcher)
    if not launcher_match:
        raise SystemExit("connector/scripts/run-mtrack-mcp.sh has no readable Node floor")
    node_versions["connector/scripts/run-mtrack-mcp.sh"] = parse_node_version(
        f"{launcher_match.group(1)}.0", "connector/scripts/run-mtrack-mcp.sh"
    )
    launcher_condition = re.search(
        r"a\s*===\s*(\d+)\s*&&\s*b\s*>=\s*(\d+)", launcher
    )
    if not launcher_condition:
        raise SystemExit(
            "connector/scripts/run-mtrack-mcp.sh has no readable Node condition"
        )
    node_versions["connector/scripts/run-mtrack-mcp.sh condition"] = (
        int(launcher_condition.group(1)),
        int(launcher_condition.group(2)),
        0,
    )

    setup = (ROOT / "scripts" / "setup_claude_science.mjs").read_text()
    setup_match = re.search(
        r"^const MINIMUM_NODE = \[(\d+),\s*(\d+),\s*(\d+)\];$",
        setup,
        flags=re.MULTILINE,
    )
    if not setup_match:
        raise SystemExit("scripts/setup_claude_science.mjs has no readable MINIMUM_NODE")
    node_versions["scripts/setup_claude_science.mjs"] = tuple(
        int(part) for part in setup_match.groups()
    )

    doctor = (ROOT / "connector" / "scripts" / "doctor.mjs").read_text()
    doctor_match = re.search(r"required v(\d+)\.(\d+)", doctor)
    if not doctor_match:
        raise SystemExit("connector/scripts/doctor.mjs has no readable Node floor")
    node_versions["connector/scripts/doctor.mjs"] = (
        int(doctor_match.group(1)),
        int(doctor_match.group(2)),
        0,
    )
    doctor_condition = re.search(
        r"major\s*===\s*(\d+)\s*&&\s*minor\s*>=\s*(\d+)", doctor
    )
    if not doctor_condition:
        raise SystemExit("connector/scripts/doctor.mjs has no readable Node condition")
    node_versions["connector/scripts/doctor.mjs condition"] = (
        int(doctor_condition.group(1)),
        int(doctor_condition.group(2)),
        0,
    )

    if len(set(node_versions.values())) != 1:
        raise SystemExit(f"Node minimum versions disagree: {node_versions}")
    node_floor = next(iter(node_versions.values()))

    workflow = (ROOT / ".github" / "workflows" / "release-gates.yml").read_text()
    workflow_values = re.findall(
        r"^\s*node-version:\s*[\"']?([^\"'\s]+)[\"']?\s*$",
        workflow,
        flags=re.MULTILINE,
    )
    expected_major = str(node_floor[0])
    if not workflow_values or any(value != expected_major for value in workflow_values):
        raise SystemExit(
            ".github/workflows/release-gates.yml must use the current Node "
            f"release line {expected_major!r}: {workflow_values}"
        )
    check_latest_values = re.findall(
        r"^\s*check-latest:\s*(true|false)\s*$",
        workflow,
        flags=re.MULTILINE,
    )
    if len(check_latest_values) != len(workflow_values) or any(
        value != "true" for value in check_latest_values
    ):
        raise SystemExit(
            ".github/workflows/release-gates.yml must set check-latest: true "
            "for every Node setup"
        )
    return node_floor


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Cross-check local release metadata, licences, registries, and "
            "data attribution."
        )
    )
    parser.add_argument(
        "--require-publication-urls",
        action="store_true",
        help=(
            "require complete, mutually consistent project and citation URLs; "
            "use immediately before a public release"
        ),
    )
    parser.add_argument(
        "--require-clean-source",
        action="store_true",
        help=(
            "require a clean Git checkout and a valid content-addressed "
            "execution receipt; release CI must use this"
        ),
    )
    return parser.parse_args()


def read_json(path: str):
    return json.loads((ROOT / path).read_text())


def main() -> int:
    args = parse_args()
    if args.require_clean_source:
        validate_clean_source_checkout()
    plugin = read_json(".claude-plugin/plugin.json")
    marketplace = read_json(".claude-plugin/marketplace.json")
    connector = read_json("connector/package.json")
    lock = read_json("connector/package-lock.json")
    requirements = read_json("RELEASE_REQUIREMENTS.json")
    release_tools = read_json(".github/release-tools/package.json")
    release_tools_lock = read_json(".github/release-tools/package-lock.json")
    pyproject = tomllib.loads((ROOT / "python" / "pyproject.toml").read_text())
    validate_runtime_dependency_probe(pyproject)
    validate_minimum_dependency_constraints(pyproject)
    node_floor = validate_node_floor(requirements, connector, lock)
    classifiers = set(pyproject["project"].get("classifiers", []))
    expected_platform_classifiers = {
        "Operating System :: MacOS",
        "Operating System :: POSIX :: Linux",
    }
    if not expected_platform_classifiers <= classifiers:
        raise SystemExit(
            "python project metadata omits supported platform classifiers: "
            f"{sorted(expected_platform_classifiers - classifiers)}"
        )
    if any("Windows" in item or item.endswith("OS Independent") for item in classifiers):
        raise SystemExit(
            "python project metadata claims a platform the install contract does not support"
        )
    python_readme = (ROOT / "python" / "README.md").read_text()
    for platform_claim, pattern in (
        (
            "Supported platforms are macOS and Linux",
            r"Supported\s+platforms\s+are\s+macOS\s+and\s+Linux",
        ),
        (
            "Windows is not currently supported",
            r"Windows\s+is\s+not\s+currently\s+supported",
        ),
    ):
        if not re.search(pattern, python_readme):
            raise SystemExit(
                "python/README.md omits the supported-platform contract: "
                f"{platform_claim!r}"
            )
    validate_pypi_long_description(python_readme)
    documented_extras = {
        "docs/INSTALL.md": (ROOT / "docs" / "INSTALL.md").read_text(),
        "python/README.md": python_readme,
    }
    public_extras = set(pyproject["project"].get("optional-dependencies", {})) - {"dev"}
    for document, contents in documented_extras.items():
        missing_extras = sorted(
            extra for extra in public_extras if f"`{extra}`" not in contents
        )
        if missing_extras:
            raise SystemExit(f"{document} omits optional extras: {missing_extras}")

    init_text = (ROOT / "python" / "src" / "mtrack" / "__init__.py").read_text()
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', init_text, flags=re.MULTILINE)
    if not match:
        raise SystemExit("mtrack.__version__ could not be read")
    python_runtime_version = match.group(1)
    citation_text = (ROOT / "CITATION.cff").read_text()
    citation_documents = load_yaml_documents(citation_text)
    if len(citation_documents) != 1 or not isinstance(citation_documents[0], dict):
        raise SystemExit("CITATION.cff must be exactly one top-level mapping")
    citation = citation_documents[0]
    citation_version = citation.get("version")
    if not isinstance(citation_version, str) or not citation_version:
        raise SystemExit("CITATION.cff has no readable top-level version")
    marketplace_plugin = next(
        item for item in marketplace["plugins"] if item["name"] == plugin["name"]
    )
    versions = {
        "plugin": plugin["version"],
        "marketplace catalog": marketplace["version"],
        "marketplace": marketplace_plugin["version"],
        "python project": pyproject["project"]["version"],
        "python runtime": python_runtime_version,
        "connector": connector["version"],
        "connector lock": lock["packages"][""]["version"],
        "citation": citation_version,
    }
    if len(set(versions.values())) != 1:
        raise SystemExit(f"release versions disagree: {versions}")
    validate_runtime_version_sources(plugin["version"])
    validate_skill_qc_table()

    # Six files agreeing on a version still leaves a release with no release
    # notes. The changelog is the only one of them a reader consults to find out
    # what a version contains, so the declared version must have a section.
    changelog = (ROOT / "CHANGELOG.md").read_text()
    declared_version = plugin["version"]
    changelog_heading = re.compile(
        rf'^##\s+\[?{re.escape(declared_version)}\]?(\s|$)', flags=re.MULTILINE
    )
    if not changelog_heading.search(changelog):
        raise SystemExit(
            f"CHANGELOG.md has no '## {declared_version}' section; "
            "a release with no release notes is not releasable"
        )

    claude_versions = {
        "minimum": requirements["claude_code"]["minimum_version"],
        "validation": requirements["claude_code"]["validation_version"],
        "release tool": release_tools["dependencies"]["@anthropic-ai/claude-code"],
        "release lock": release_tools_lock["packages"][
            "node_modules/@anthropic-ai/claude-code"
        ]["version"],
    }
    if len(set(claude_versions.values())) != 1:
        raise SystemExit(f"Claude Code release requirements disagree: {claude_versions}")

    # This project now declares its URLs, so the branch below that tolerates
    # their absence no longer fires for it; it is kept because the absent case
    # is still legitimate for a fork or an unpublished checkout, and because
    # deleting it would silently turn a missing-URL state into a crash rather
    # than a diagnosis. Partial sets are rejected:
    # once a destination exists, Source is canonical and the other URLs must
    # agree with it. The explicit publication gate below requires the complete
    # set without inventing a future repository or documentation host.
    urls = pyproject["project"].get("urls") or {}
    citation_urls: dict[str, str] = {}
    for field in ("repository-code", "url"):
        value = citation.get(field)
        if value is not None:
            if not isinstance(value, str) or not value:
                raise SystemExit(f"CITATION.cff top-level {field} is not a readable URL")
            citation_urls[field] = value
    publication_status = "publication URLs omitted"
    if not urls:
        if citation_urls:
            raise SystemExit(
                "CITATION.cff has publication URLs while python "
                "[project.urls] is absent"
            )
        if args.require_publication_urls:
            raise SystemExit(
                "public release requires python [project.urls] and matching "
                "CITATION.cff repository-code/url fields"
            )
    else:
        required_urls = {"Homepage", "Documentation", "Source", "Issues"}
        missing_urls = sorted(required_urls - set(urls))
        if missing_urls:
            raise SystemExit(f"python [project.urls] omits {missing_urls}")
        source_url = urls["Source"]
        repository = re.fullmatch(
            r"https://github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)",
            source_url,
        )
        if not repository:
            raise SystemExit(
                f"[project.urls] Source is not a GitHub repository URL: {source_url}"
            )
        owner, repository_name = repository.groups()
        # Documentation may be either a GitHub Pages site or the repository
        # README, and which one is right depends on whether Pages is published.
        # Requiring the Pages URL unconditionally was worse than permissive:
        # a project without Pages had to advertise a URL that 404s, and PyPI
        # renders that dead link on the project page. Both forms are derived
        # from Source, so neither can name an unrelated host.
        pages_url = f"https://{owner.lower()}.github.io/{repository_name}"
        readme_url = f"{source_url}#readme"
        documentation_url = urls["Documentation"]
        if documentation_url not in (pages_url, readme_url):
            raise SystemExit(
                f"[project.urls] Documentation is neither the {source_url} "
                f"README nor its GitHub Pages site: {documentation_url} is not "
                f"{readme_url} or {pages_url}"
            )
        expected_urls = {
            "Homepage": source_url,
            "Documentation": documentation_url,
            "Source": source_url,
            "Issues": f"{source_url}/issues",
        }
        if urls != expected_urls:
            raise SystemExit(
                f"[project.urls] disagrees with the {source_url} repository: "
                f"{urls} != {expected_urls}"
            )
        # The plugin manifests were read only for version and licence, so a URL
        # added to one and not the other could never be detected. That matters
        # more than it sounds: the `/plugin` browser is the only surface a
        # plugin-only user ever sees, and they never open pyproject.toml or
        # CITATION.cff, so these fields are their single route back to the
        # source.
        manifest_urls = {
            ".claude-plugin/plugin.json homepage": plugin.get("homepage"),
            ".claude-plugin/plugin.json repository": plugin.get("repository"),
            ".claude-plugin/marketplace.json owner.url": (
                marketplace.get("owner") or {}
            ).get("url"),
        }
        disagreeing = {
            field: value
            for field, value in manifest_urls.items()
            if value != source_url
        }
        if disagreeing:
            raise SystemExit(
                f"plugin manifests disagree with [project.urls] Source "
                f"({source_url}): {disagreeing}"
            )

        expected_citation_urls = {
            "repository-code": source_url,
            "url": expected_urls["Documentation"],
        }
        if citation_urls != expected_citation_urls:
            raise SystemExit(
                "CITATION.cff URLs disagree with [project.urls]: "
                f"{citation_urls} != {expected_citation_urls}"
            )
        publication_status = f"configured project URL fields agree on {source_url}"

    licences = {
        "plugin": plugin["license"],
        "python": pyproject["project"]["license"],
        "connector": connector["license"],
        "connector lock": lock["packages"][""]["license"],
        "release tools": release_tools["license"],
        "release tools lock": release_tools_lock["packages"][""]["license"],
    }
    if set(licences.values()) != {"MIT"}:
        raise SystemExit(f"release licences disagree: {licences}")
    # Equality alone is not a check: two empty files are byte-identical, and the
    # relicence to MIT would have passed this gate with both LICENSE files still
    # holding the Apache text, because nothing read them. Assert the content.
    root_licence = (ROOT / "LICENSE").read_text()
    if (ROOT / "LICENSE").read_bytes() != (ROOT / "python" / "LICENSE").read_bytes():
        raise SystemExit("python/LICENSE is not byte-identical to the root MIT licence")
    if not root_licence.startswith("MIT License") or "Copyright (c) 2026 Jacob Vogan" not in root_licence:
        raise SystemExit("LICENSE is not the MIT text with the project copyright")
    for required in ("NOTICE", "THIRD_PARTY_DATA.md", "SECURITY.md", "CITATION.cff"):
        if not (ROOT / required).is_file():
            raise SystemExit(f"release metadata is missing {required}")
    if citation.get("license") != "MIT":
        raise SystemExit("CITATION.cff top-level license is not MIT")
    # A NOTICE naming the wrong licence is worse than no NOTICE: it is the file a
    # redistributor reads. Checking only for the project name let it drift.
    for name in ("NOTICE", "python/NOTICE"):
        notice = (ROOT / name).read_text()
        if "mtrack" not in notice or "Copyright 2026 Jacob Vogan" not in notice:
            raise SystemExit(f"{name} omits the project attribution")
        if "Apache" in notice:
            raise SystemExit(f"{name} still names Apache; the project is MIT")
        if "MIT" not in notice:
            raise SystemExit(f"{name} does not state the MIT licence")
    notices = ROOT / "connector" / "dist" / "THIRD_PARTY_NOTICES.txt"
    if not notices.is_file() or notices.stat().st_size < 1_000:
        raise SystemExit(
            "connector/dist/THIRD_PARTY_NOTICES.txt is missing or incomplete; "
            "run the connector production build"
        )

    source_registry = ROOT / "data" / "registry.json"
    packaged_registry = ROOT / "python" / "src" / "mtrack" / "_data" / "registry.json"
    if source_registry.read_bytes() != packaged_registry.read_bytes():
        raise SystemExit("packaged registry differs from data/registry.json")
    registry = json.loads(source_registry.read_text())
    by_id = {entry["id"]: entry for entry in registry["datasets"]}
    for dataset_id in (
        "zenodo-4501412-eb3-timelapse",
        "zenodo-14043236-eb1-test",
    ):
        attribution = by_id[dataset_id].get("attribution")
        if not isinstance(attribution, str) or "CC BY 4.0" not in attribution:
            raise SystemExit(f"{dataset_id} has no complete CC BY attribution")

    third_party_data = (ROOT / "THIRD_PARTY_DATA.md").read_text()
    attributed_demo_manifests = (
        "examples/demo/eb3-nocodazole/manifest.json",
        "examples/demo/eb1-reference/manifest.json",
        "examples/demo/eb3-kymograph/manifest.json",
        "examples/demo/lattice-kymograph/manifest.json",
    )
    for relative in attributed_demo_manifests:
        manifest = read_json(relative)
        source = manifest["source"]
        for field in ("creators", "source_record", "attribution", "modifications"):
            if not source.get(field):
                raise SystemExit(f"{relative} omits source.{field}")
        if relative not in third_party_data:
            raise SystemExit(
                f"THIRD_PARTY_DATA.md omits the derivative documented by {relative}"
            )
        if source["source_record"] not in third_party_data:
            raise SystemExit(
                f"THIRD_PARTY_DATA.md omits the source record for {relative}"
            )
        declared_sizes = manifest.get("files")
        declared_hashes = manifest.get("file_sha256")
        if (
            not isinstance(declared_sizes, dict)
            or not isinstance(declared_hashes, dict)
            or set(declared_sizes) != set(declared_hashes)
        ):
            raise SystemExit(f"{relative} has inconsistent files/file_sha256 maps")
        directory = (ROOT / relative).parent
        for name, expected_size in declared_sizes.items():
            artifact = directory / name
            if not artifact.is_file():
                raise SystemExit(f"{relative} names a missing derived artifact: {name}")
            if artifact.stat().st_size != expected_size:
                raise SystemExit(
                    f"{relative} has a stale size for {name}: "
                    f"{expected_size} != {artifact.stat().st_size}"
                )
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            if digest != declared_hashes[name]:
                raise SystemExit(
                    f"{relative} has a stale SHA-256 for {name}: "
                    f"{declared_hashes[name]} != {digest}"
                )

    # Not every redistributed derivative is a demo with a sidecar manifest.
    # Keep documentation figures in the same inventory so a new output
    # directory cannot repeat the omission this guard caught under demo/.
    validate_documentation_derivative_attribution(third_party_data)
    validate_restricted_model_output_policy(third_party_data)
    validate_demo_film_size()

    tracked = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
    ).decode().split("\0")
    reviewed_media = {
        DEMO_FILM,
        "examples/demo/eb3-nocodazole/drugresponse.mp4",
    }
    forbidden = [
        path
        for path in tracked
        if path
        and path not in reviewed_media
        and Path(path).suffix.lower()
        in {
            ".avi",
            ".czi",
            ".lif",
            ".lsm",
            ".m4v",
            ".mkv",
            ".mov",
            ".mp4",
            ".nd2",
            ".npy",
            ".npz",
            ".oib",
            ".oif",
            ".stk",
            ".tif",
            ".tiff",
            ".wmv",
        }
    ]
    if forbidden:
        raise SystemExit(
            "unreviewed microscopy/media bytes are tracked: "
            f"{forbidden}; add no raw or unpublished data to the repository"
        )

    print(
        f"release metadata passed: version {plugin['version']} with a changelog "
        f"section, MIT, "
        f"Claude Code >= {claude_versions['minimum']}, "
        f"Node >= {'.'.join(str(part) for part in node_floor)}, "
        f"{len(registry['datasets'])} registry entries, complete demo attribution, "
        f"{publication_status}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

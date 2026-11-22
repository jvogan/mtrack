#!/usr/bin/env python3
"""Hold the release and installation docs to the gates CI actually runs.

Every gate in .github/workflows/release-gates.yml must appear in
docs/RELEASE.md. The release guide can also list manual steps. The check
exempts CI setup commands by exact prefix and checks that docs/INSTALL.md
includes the portable gate commands.
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    from check_structured_files import load_yaml_documents
except ModuleNotFoundError:  # imported as ``scripts.check_release_doc``
    from scripts.check_structured_files import load_yaml_documents


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release-gates.yml"
RELEASE_DOC = ROOT / "docs" / "RELEASE.md"
INSTALL_DOC = ROOT / "docs" / "INSTALL.md"

# INSTALL.md lists this subset of checks for a fresh clone.
PORTABLE_INSTALL_GATES = (
    "npm --prefix connector run test:regressions",
    "npm --prefix connector run doctor:unregistered",
    "npm --prefix connector run smoke:app -- fixtures/float-bundle.v1.json",
    'MTRACK_PYTHON="$PWD/.venv/bin/python" npm --prefix connector run smoke:python-compat',
    "node viewer/integrity-check.mjs",
    "node viewer/smoke.mjs",
    "node viewer/seam.mjs connector/fixtures/minimal-bundle.v1.json connector/fixtures/float-bundle.v1.json",
    "node viewer/save-seam.mjs examples/viewer-demo.html",
)

#: Command prefixes that are CI plumbing rather than release gates, each with
#: the reason it cannot appear in a human release procedure. Matched against the
#: normalised command's start, so a family is exempted by its leading tokens.
EXEMPT: dict[str, str] = {
    'test "$(uname': "runner-platform assertions, meaningless off CI",
    'python -c "import platform;': "runner-platform assertion",
    "mkdir": "runner scratch setup",
    "curl": "downloads pinned static tools onto the runner",
    "printf": "checksum verification and PATH plumbing",
    "tar ": "unpacks the downloaded static tools",
    "cp ": "places the downloaded static tools on PATH",
    "chmod": "makes the downloaded static tools executable",
    "python -m venv": "builds the runner's throwaway static-analysis venv",
    '"${STATIC_VENV}': "installs pinned static tools into the runner's venv",
    "STATIC_BIN=": "shell variable assignment",
    "STATIC_VENV=": "shell variable assignment",
    "GITLEAKS_ARCHIVE=": "shell variable assignment",
    "SHELLCHECK_ARCHIVE=": "shell variable assignment",
    "echo ": "PATH plumbing",
    "cat >": "writes a runner-side fixture; the gate is what then reads it",
    "CHECK_LOCAL_DIR=": "shell variable assignment",
    "git cat-file": "part of the base-revision guard around git diff --check",
    "if git": "part of the base-revision guard around git diff --check",
    "elif git": "part of the parent guard around git diff --check",
    "else": "shell control flow",
    "fi": "shell control flow",
    "npm --prefix connector exec -- playwright install":
        "installs browsers onto the runner",
    "npm --prefix connector run notices":
        "materializes the deterministic notice consumed by the metadata gate",
    "python -m pip install": "environment setup, already described in prose",
}

#: A line continues when it ends in a backslash; commands are joined before
#: comparison so a wrapped command matches an unwrapped one.
_CONTINUATION = re.compile(r"\\\s*$")


#: CI and local commands can use different scratch destinations.
_SCRATCH = re.compile(
    r'"?\$\{RUNNER_TEMP\}(?:/[^"\s]*)?"?'
    r'|"?\$RUNNER_TEMP(?:/\S*)?"?'
    r'|"?\$\{CHECK_LOCAL_DIR\}(?:/[^"\s]*)?"?'
    r'|/tmp/[^\s"]*'
)

#: A trailing `|| { echo ...; exit 1; }` is the failure message, not the check.
_OR_BLOCK = re.compile(r"\s*\|\|\s*\{.*\}\s*$")


#: Ignore fixture data between a heredoc opener and its delimiter.
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)\1")
_LEADING_ENV = re.compile(
    r"^(?P<name>[A-Z_][A-Z0-9_]*)="
    r"(?P<value>\"[^\"]*\"|'[^']*'|\S+)\s+"
)
_MTRACK_PYTHON_MARKER = "MTRACK_PYTHON=<python> "


def _normalise(command: str) -> str:
    """Reduce a command to the gate it runs, dropping incidental spelling."""
    text = " ".join(command.split())
    # Most leading assignments are incidental runner configuration. An
    # explicit MTRACK_PYTHON is part of the python-compat gate's contract,
    # however: without it a clean macOS checkout commonly has no `python` on
    # PATH and the command exits before testing anything. Preserve presence,
    # while normalising the machine-specific interpreter value.
    has_mtrack_python = False
    while match := _LEADING_ENV.match(text):
        has_mtrack_python |= match.group("name") == "MTRACK_PYTHON"
        text = text[match.end():]
    text = _OR_BLOCK.sub("", text)
    # `"$STATIC_ENV/bin/python" x.py` and `python x.py` run the same gate; which
    # interpreter invokes it is an environment detail, not part of the check.
    text = re.sub(r'^"?[^\s"]*/bin/python3?"?\s+', "python ", text)
    # The static-tool virtualenv is an installation detail. Unlike a blanket
    # exemption for these commands, normalising its executable path still
    # requires the human procedure to name the actual gate and arguments.
    text = re.sub(
        r'"?\$\{?STATIC_ENV\}?/bin/(zizmor|cffconvert)"?', r"\1", text
    )
    # CI has already built the connector before packaging, while the manual
    # release command builds it itself. Both must still prove determinism.
    text = text.replace(
        "python scripts/build_plugin.py --skip-build --verify-determinism",
        "python scripts/build_plugin.py --verify-determinism",
    )
    if text.startswith("git diff --check "):
        text = "git diff --check"
    text = _SCRATCH.sub("<scratch>", text)
    if has_mtrack_python:
        text = _MTRACK_PYTHON_MARKER + text
    return text


def _join_continuations(lines: list[str]) -> list[str]:
    joined: list[str] = []
    buffer = ""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _CONTINUATION.search(stripped):
            buffer += _CONTINUATION.sub("", stripped) + " "
            continue
        joined.append(buffer + stripped)
        buffer = ""
    if buffer:
        joined.append(buffer.strip())
    return joined


def workflow_commands() -> list[str]:
    """Every shell command in a `run:` block of the release-gates workflow."""
    commands: list[str] = []
    in_run = False
    indent = 0
    heredoc: str | None = None
    for raw in WORKFLOW.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if heredoc is not None:
            # Accept the delimiter for both << and the indented <<- form.
            if stripped == heredoc:
                heredoc = None
            continue
        if re.match(r"^-?\s*run:\s*\|", stripped) or stripped == "run: |":
            in_run = True
            indent = len(raw) - len(raw.lstrip()) + 2
            continue
        if in_run:
            if stripped and (len(raw) - len(raw.lstrip())) < indent:
                in_run = False
            else:
                commands.append(raw)
                opener = _HEREDOC.search(stripped)
                if opener:
                    heredoc = opener.group("tag")
                continue
        match = re.match(r"^-?\s*run:\s+(\S.*)$", stripped)
        if match:
            commands.append(match.group(1))
    normalised = [_normalise(c) for c in _join_continuations(commands)]

    # A workflow may supply MTRACK_PYTHON through a step/job `env:` mapping
    # instead of spelling it on the run line. The shell-text reader above
    # intentionally ignores YAML structure, so annotate those commands from a
    # structured parse. This keeps moving an assignment into `env:` from
    # silently weakening the doc-parity gate.
    [workflow] = load_yaml_documents(WORKFLOW.read_text(encoding="utf-8"))
    environment_commands: set[str] = set()
    workflow_env = workflow.get("env") or {}
    for job in (workflow.get("jobs") or {}).values():
        job_env = {**workflow_env, **(job.get("env") or {})}
        for step in job.get("steps") or []:
            step_env = {**job_env, **(step.get("env") or {})}
            if not step_env.get("MTRACK_PYTHON") or not isinstance(step.get("run"), str):
                continue
            for command in _join_continuations(step["run"].splitlines()):
                base = _normalise(command)
                if (
                    any(
                        consumer in base
                        for consumer in (
                            "smoke:python-compat",
                            "kymograph-viewer/smoke.mjs",
                        )
                    )
                    and not base.startswith(_MTRACK_PYTHON_MARKER)
                ):
                    environment_commands.add(base)
    return [
        _MTRACK_PYTHON_MARKER + command
        if command in environment_commands
        and not command.startswith(_MTRACK_PYTHON_MARKER)
        else command
        for command in normalised
    ]


def documented_commands(path: Path | None = None) -> list[str]:
    """Every command inside a fenced bash/sh block in one document."""
    if path is None:
        path = RELEASE_DOC
    lines: list[str] = []
    fenced = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            fenced = stripped.startswith("```bash") or stripped.startswith("```sh")
            continue
        if fenced:
            lines.append(raw)
    return [_normalise(c) for c in _join_continuations(lines)]


def main() -> int:
    if not WORKFLOW.is_file():
        raise SystemExit(f"no workflow at {WORKFLOW}")
    if not RELEASE_DOC.is_file():
        raise SystemExit(f"no release document at {RELEASE_DOC}")
    if not INSTALL_DOC.is_file():
        raise SystemExit(f"no install document at {INSTALL_DOC}")

    documented = set(documented_commands())
    missing: list[str] = []
    exempted = 0
    checked = 0
    for command in workflow_commands():
        reason = next(
            (why for prefix, why in EXEMPT.items() if command.startswith(prefix)),
            None,
        )
        if reason is not None:
            exempted += 1
            continue
        checked += 1
        if command not in documented:
            missing.append(command)

    if missing:
        raise SystemExit(
            "docs/RELEASE.md is missing gates that "
            ".github/workflows/release-gates.yml runs:\n  - "
            + "\n  - ".join(sorted(missing))
            + "\n\nAdd each gate to the matching section of docs/RELEASE.md. "
            "For CI setup commands, record the exemption reason in "
            "EXEMPT in scripts/check_release_doc.py."
        )
    install_commands = set(documented_commands(INSTALL_DOC))
    install_missing = [
        _normalise(command)
        for command in PORTABLE_INSTALL_GATES
        if _normalise(command) not in install_commands
    ]
    if install_missing:
        raise SystemExit(
            "docs/INSTALL.md is missing portable fresh-clone gates:\n  - "
            + "\n  - ".join(install_missing)
            + "\n\nKeep the install guide's portable gate block aligned with CI and "
            "docs/RELEASE.md; stale invocations are setup failures, not skips."
        )
    print(
        f"docs/RELEASE.md covers every gate CI runs: {checked} commands "
        f"checked, {exempted} exempt as CI plumbing; docs/INSTALL.md covers "
        f"{len(PORTABLE_INSTALL_GATES)} portable gates."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

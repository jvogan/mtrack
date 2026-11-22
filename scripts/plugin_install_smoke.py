#!/usr/bin/env python3
"""Install the assembled plugin with the locked release Claude CLI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path


def run(
    command: list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        detail = "\n".join(
            part.strip()[-8_000:]
            for part in (completed.stdout, completed.stderr)
            if part.strip()
        )
        raise SystemExit(
            f"isolated plugin installation failed: {' '.join(command)}\n{detail}"
        )
    return completed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("plugin_root", type=Path)
    parser.add_argument("claude", type=Path)
    args = parser.parse_args()
    if args.plugin_root.is_symlink():
        raise SystemExit(f"assembled plugin root is symlinked: {args.plugin_root}")
    plugin_root = args.plugin_root.resolve(strict=True)
    claude = args.claude.resolve(strict=True)
    if not plugin_root.is_dir():
        raise SystemExit(f"assembled plugin root is not a directory: {plugin_root}")
    if not claude.is_file() or not os.access(claude, os.X_OK):
        raise SystemExit(f"release Claude CLI is not executable: {claude}")

    requirements = json.loads(
        (plugin_root / "RELEASE_REQUIREMENTS.json").read_text()
    )
    expected_claude = requirements["claude_code"]["minimum_version"]
    if expected_claude != requirements["claude_code"]["validation_version"]:
        raise SystemExit("assembled plugin has inconsistent Claude Code requirements")
    base_environment = {
        key: os.environ[key]
        for key in ("LANG", "LC_ALL", "PATH", "TMPDIR")
        if key in os.environ
    }
    base_environment.update(
        {
            "CI": "1",
            "NO_COLOR": "1",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
    )

    with tempfile.TemporaryDirectory(prefix="mtrack-plugin-install-") as raw:
        scratch = Path(raw)
        work = scratch / "work"
        home = scratch / "home"
        config = scratch / "config"
        work.mkdir()
        home.mkdir()
        config.mkdir()
        environment = {
            **base_environment,
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(config),
        }

        version = run([str(claude), "--version"], cwd=work, environment=environment)
        reported = version.stdout.strip().split(maxsplit=1)[0]
        if reported != expected_claude:
            raise SystemExit(
                f"isolated install requires Claude {expected_claude}; "
                f"found {reported or 'no version'}"
            )
        run(
            [
                str(claude),
                "plugin",
                "marketplace",
                "add",
                str(plugin_root),
                "--scope",
                "local",
            ],
            cwd=work,
            environment=environment,
        )
        run(
            [
                str(claude),
                "plugin",
                "install",
                "mtrack@mtrack-tools",
                "--scope",
                "local",
                "--config",
                "python_path=auto",
            ],
            cwd=work,
            environment=environment,
        )
        listing = run(
            [str(claude), "plugin", "list", "--json"],
            cwd=work,
            environment=environment,
        )
        plugins = json.loads(listing.stdout)
        matches = [
            plugin
            for plugin in plugins
            if plugin.get("id") == "mtrack@mtrack-tools"
        ]
        if len(matches) != 1 or not matches[0].get("enabled"):
            raise SystemExit(
                "isolated install did not enable exactly one mtrack@mtrack-tools plugin"
            )
        server = matches[0].get("mcpServers", {}).get("mtrack", {})
        if server.get("env", {}).get("MTRACK_PYTHON") != "${user_config.python_path}":
            raise SystemExit("installed plugin lost its Python userConfig binding")

        install_value = matches[0].get("installPath")
        if not isinstance(install_value, str) or not install_value:
            raise SystemExit("installed plugin has no cache path")
        install_path = Path(install_value).resolve(strict=True)
        try:
            install_path.relative_to(config.resolve())
        except ValueError as error:
            raise SystemExit(
                f"installed plugin escaped its isolated config root: {install_path}"
            ) from error
        installed_manifest = json.loads(
            (install_path / ".claude-plugin" / "plugin.json").read_text()
        )
        python_config = installed_manifest.get("userConfig", {}).get(
            "python_path", {}
        )
        if python_config.get("default") != "auto":
            raise SystemExit("installed plugin lost python_path.default=auto")

        settings = json.loads((config / "settings.json").read_text())
        configured = (
            settings.get("pluginConfigs", {})
            .get("mtrack@mtrack-tools", {})
            .get("options", {})
            .get("python_path")
        )
        if configured != "auto":
            raise SystemExit(
                f"isolated plugin install did not persist python_path=auto: {configured!r}"
            )
        local_settings = json.loads(
            (work / ".claude" / "settings.local.json").read_text()
        )
        if local_settings.get("enabledPlugins", {}).get("mtrack@mtrack-tools") is not True:
            raise SystemExit("isolated local settings do not enable mtrack@mtrack-tools")

        run(
            [
                str(claude),
                "plugin",
                "uninstall",
                "mtrack@mtrack-tools",
                "--scope",
                "local",
                "--keep-data",
            ],
            cwd=work,
            environment=environment,
        )
        after_uninstall = json.loads(
            run(
                [str(claude), "plugin", "list", "--json"],
                cwd=work,
                environment=environment,
            ).stdout
        )
        if any(plugin.get("id") == "mtrack@mtrack-tools" for plugin in after_uninstall):
            raise SystemExit("isolated plugin uninstall left mtrack@mtrack-tools installed")
        run(
            [
                str(claude),
                "plugin",
                "marketplace",
                "remove",
                "mtrack-tools",
                "--scope",
                "local",
            ],
            cwd=work,
            environment=environment,
        )

    print(
        f"plugin install smoke passed: Claude {expected_claude}, isolated local "
        "marketplace, enabled mtrack, python_path=auto, clean uninstall"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

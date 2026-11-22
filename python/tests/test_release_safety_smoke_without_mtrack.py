"""The integrity job runs the release smoke with static tools. Block imports of mtrack
and numpy and use the test's scratch folder.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]

BLOCKED_RUN = (
    "import runpy, sys\n"
    "sys.modules['mtrack'] = None\n"
    "sys.modules['numpy'] = None\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "runpy.run_path(sys.argv[2], run_name='__main__')\n"
)


def test_the_smoke_passes_with_mtrack_and_numpy_blocked(tmp_path):
    scripts = REPO_ROOT / "scripts"
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TMPDIR"] = str(tmp_path)
    completed = subprocess.run(
        [sys.executable, "-c", BLOCKED_RUN, str(scripts),
         str(scripts / "release_safety_smoke.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    assert completed.stdout.startswith("release safety smoke passed"), completed.stdout

"""Check the README's accuracy table against the committed end-to-end scores."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts import check_readme_numbers as check
from scripts import e2e_smoke

REPO_ROOT = Path(__file__).resolve().parents[2]


def _readme() -> str:
    if not check.README.is_file():
        pytest.skip("README.md is not in this checkout")
    return check.README.read_text()


def _snapshot() -> dict:
    if not check.SNAPSHOT.is_file():
        pytest.skip("examples/e2e_scores.json is not in this checkout")
    return json.loads(check.SNAPSHOT.read_text())


def _rows() -> list[tuple[str, str]]:
    return check.release_gate_rows(_readme())


def test_the_committed_table_traces_to_the_committed_snapshot():
    """The gate itself, run over what is actually checked in."""
    snapshot = _snapshot()
    assert check.check_snapshot(snapshot) == []
    assert check.check_readme(_rows(), snapshot) == []


def test_the_snapshot_records_the_environment_it_was_measured_in():
    """A number without its environment is not reproducible by anyone else."""
    environment = _snapshot()["environment"]
    for field in ("measured_on", "python_version", "platform", "machine"):
        assert environment.get(field), f"environment.{field} is missing"
    assert check._ISO_DATE.match(environment["measured_on"])
    assert environment["python_version"].split(".")[0] == "3"
    # A regex on a date is not a check on a date. This asserted only that
    # `measured_on` was well-formed, so a snapshot measured months ago passed
    # exactly as a fresh one did — while reading, in a grep, like coverage of
    # the one thing the field exists to say. The generator pins the date now;
    # `test_e2e_determinism.py` holds the pin to the numbers it describes.
    assert environment["measured_on"] == e2e_smoke.MEASURED_ON, (
        f"the snapshot says {environment['measured_on']!r} but "
        f"scripts/e2e_smoke.py pins {e2e_smoke.MEASURED_ON!r}"
    )


def test_the_snapshot_is_the_committed_extract_of_a_whole_passing_run():
    """A partial run's numbers are not the ones the README describes."""
    run = _snapshot()["run"]
    assert run["stages_passed"] == run["stages_total"]
    assert run["preset"] == "realistic_tirf"
    assert run["n_frames"] == 60


def test_a_moved_number_is_caught_with_both_values_in_the_message():
    rows = [
        (label, value.replace("0.932", "0.942"))
        for label, value in _rows()
    ]
    failures = check.check_readme(rows, _snapshot())
    joined = "\n".join(failures)
    # The README states recall 0.932 (0.933 before the noise-floor threshold).
    assert "0.942" in joined and "0.932" in joined
    assert "Detection recall / precision" in joined


def test_a_row_with_no_committed_source_is_caught():
    rows = _rows() + [("Catastrophe frequency", "**0.42 / min**")]
    failures = check.check_readme(rows, _snapshot())
    assert any("Catastrophe frequency" in failure for failure in failures)
    assert any("checked by nothing" in failure for failure in failures)


def test_a_renamed_row_stops_silently_being_unverified():
    """Dropping a checked row must fail, not quietly reduce the coverage."""
    rows = [
        (label, value)
        for label, value in _rows()
        if "purity" not in label.lower()
    ]
    failures = check.check_readme(rows, _snapshot())
    assert any("track purity" in failure for failure in failures)


def test_the_growth_row_must_compare_against_realised_truth():
    """The defect this row carried was a wrong comparison, not a wrong number.

    ``14.47 µm/min from a movie built at 15.00`` sets the recovered median
    against the parameter the simulator was handed. The truth the movie realised
    on this seed has median 14.87, so that phrasing reports an error that is
    partly the gap between a request and a draw. Restoring it must fail even
    though every digit in it is real.
    """
    rows = [
        (label, "**14.47 µm/min** from a movie built at **15.00**")
        if "growth rate" in label.lower()
        else (label, value)
        for label, value in _rows()
    ]
    failures = check.check_readme(rows, _snapshot())
    joined = "\n".join(failures)
    assert "realised" in joined
    assert "configured" in joined


def test_a_snapshot_edited_to_agree_with_the_readme_is_caught():
    """The snapshot has to be measured, not typed.

    Recomputing the nanometre figures from the pixel figures and the relative
    error from the two medians means a number invented to make the README pass
    has to be invented consistently in several places at once.
    """
    snapshot = copy.deepcopy(_snapshot())
    snapshot["biology"]["growth_rate_true_median_um_min"] = 15.0
    failures = check.check_snapshot(snapshot)
    assert any("growth_rate_median_rel_err" in failure for failure in failures)

    snapshot = copy.deepcopy(_snapshot())
    snapshot["detection"]["rmse_nm"] = 80.0
    failures = check.check_snapshot(snapshot)
    assert any("rmse_nm" in failure for failure in failures)


def test_the_snapshot_is_committable():
    """The whole point is that a reader with a clone has this file.

    ``.gitignore`` excludes ``out/`` and ``*_result.json``, which is why the
    scores had no committed home in the first place. A rule that starts matching
    this path would silently undo the fix.
    """
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    import subprocess

    completed = subprocess.run(
        ["git", "check-ignore", "-v", "--", "examples/e2e_scores.json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 1, (
        "examples/e2e_scores.json is gitignored, so the README's accuracy table "
        f"has no committed source again: {completed.stdout.strip()}"
    )

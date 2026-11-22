#!/usr/bin/env python3
"""Check the README's release-gate figures against the committed score snapshot.

Each row must match a check or have a documented source outside the snapshot.
The check compares figures in order at the precision shown in the README.
Pass ``--against out/e2e/scores.json`` to verify the snapshot against a fresh
``scripts/e2e_smoke.py`` run.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import e2e_smoke  # noqa: E402


README = ROOT / "README.md"
SNAPSHOT = ROOT / "examples" / "e2e_scores.json"
SNAPSHOT_SCHEMA = "mtrack.e2e-scores.v1"

#: The table lives under this heading. Anchored on the heading rather than on a
#: line number so that editing the prose above it cannot move the check onto a
#: different table.
SECTION_ANCHOR = "## Accuracy"

#: A signed decimal as any row writes one. Thousands separators are matched so
#: that a row saying "1,367" yields one number and not two.
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")

#: An ISO date, which is the only form the snapshot's ``measured_on`` may take.
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _numbers(text: str) -> list[str]:
    return [match.group(0) for match in _NUMBER.finditer(text)]


class Row:
    """One release-gate row and the snapshot fields it must agree with."""

    def __init__(
        self,
        name: str,
        label: re.Pattern[str],
        expected: Callable[[dict], list[str]],
        requires: tuple[tuple[str, ...], ...] = (),
    ) -> None:
        self.name = name
        self.label = label
        self.expected = expected
        self.requires = requires


def _stages(snapshot: dict) -> list[str]:
    run = snapshot["run"]
    return [str(run["stages_passed"]), str(run["stages_total"])]


def _detection(snapshot: dict) -> list[str]:
    detection = snapshot["detection"]
    return [f"{detection['recall']:.3f}", f"{detection['precision']:.3f}"]


def _purity(snapshot: dict) -> list[str]:
    return [f"{snapshot['tracking']['track_purity']:.3f}"]


def _rmse(snapshot: dict) -> list[str]:
    detection = snapshot["detection"]
    nm_per_px = snapshot["run"]["pixel_size_um"] * 1000.0
    return [
        f"{detection['rmse_px']:.3f}",
        f"{detection['rmse_nm']:.0f}",
        f"{nm_per_px:.0f}",
        f"{detection['rmse_debiased_px']:.3f}",
        f"{detection['rmse_debiased_nm']:.0f}",
    ]


def _growth(snapshot: dict) -> list[str]:
    biology = snapshot["biology"]
    return [
        f"{biology['growth_rate_est_median_um_min']:.2f}",
        f"{biology['growth_rate_true_median_um_min']:.2f}",
        f"{abs(biology['growth_rate_median_rel_err']) * 100:.1f}",
        f"{biology['growth_rate_configured_um_min']:.2f}",
    ]


CHECKED_ROWS: tuple[Row, ...] = (
    Row("end-to-end stages", re.compile(r"e2e_smoke\.py"), _stages),
    Row(
        "detection recall / precision",
        re.compile(r"recall.*precision", re.IGNORECASE),
        _detection,
    ),
    Row("track purity", re.compile(r"track purity", re.IGNORECASE), _purity),
    Row("localisation RMSE", re.compile(r"RMSE"), _rmse),
    Row(
        "growth rate",
        re.compile(r"growth rate", re.IGNORECASE),
        _growth,
        # The row distinguishes realised ground truth from the configured rate.
        requires=(
            ("realised", "realized"),
            ("configured",),
            ("low", "below", "under", "short of"),
        ),
    ),
)

#: Rows no e2e run measures, with the command that does. Present so that the
#: table is enumerated exhaustively: an unlisted row is a failure, not a pass.
UNCHECKED_ROWS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"suite", re.IGNORECASE),
        "measured by python -m pytest python/tests -q, not by e2e_smoke.py",
    ),
    (
        re.compile(r"doctor", re.IGNORECASE),
        "measured by npm --prefix connector run doctor:unregistered",
    ),
    (
        re.compile(r"cold run", re.IGNORECASE),
        "a timing measurement on a real movie this repo does not redistribute",
    ),
)


#: Every science number the committed extract publishes, paired with where it
#: comes from in the full scoring document ``e2e_smoke.py`` writes. This is the
#: same mapping ``e2e_smoke._write_snapshot`` applies when it builds the
#: extract, restated here because this is the side that has to detect the two
#: drifting apart — importing it from there would make the extract verify
#: itself, which is the failure this check exists to end.
EXTRACTED_FIELDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("run", "n_frames"), ("config", "n_frames")),
    (("run", "pixel_size_um"), ("config", "pixel_size_um")),
    (("run", "frame_interval_s"), ("config", "frame_interval_s")),
    (("run", "n_gt_tracks"), ("counts", "n_gt_tracks")),
    (("run", "n_pred_tracks"), ("counts", "n_pred_tracks")),
    (("run", "match_radius_px"), ("config", "match_radius_px")),
    (("detection", "recall"), ("detection", "recall")),
    (("detection", "precision"), ("detection", "precision")),
    (("detection", "precision_scope"), ("detection", "precision_scope")),
    (("detection", "rmse_px"), ("detection", "rmse_px")),
    (("detection", "rmse_nm"), ("detection", "rmse_nm")),
    (("detection", "rmse_debiased_px"), ("detection", "rmse_debiased_px")),
    (("detection", "rmse_debiased_nm"), ("detection", "rmse_debiased_nm")),
    (("detection", "along_axis_median_px"), ("detection", "along_axis_median_px")),
    (("detection", "across_axis_median_px"), ("detection", "across_axis_median_px")),
    (("tracking", "track_purity"), ("tracking", "track_purity")),
    (
        ("biology", "growth_rate_est_median_um_min"),
        ("biology", "growth_rate_est", "median"),
    ),
    (
        ("biology", "growth_rate_est_mean_um_min"),
        ("biology", "growth_rate_est", "mean"),
    ),
    (
        ("biology", "growth_rate_true_median_um_min"),
        ("biology", "growth_rate_true", "median"),
    ),
    (
        ("biology", "growth_rate_true_mean_um_min"),
        ("biology", "growth_rate_true", "mean"),
    ),
    (
        ("biology", "growth_rate_median_rel_err"),
        ("biology", "growth_rate_median_rel_err"),
    ),
    (("biology", "growth_rate_mean_rel_err"), ("biology", "growth_rate_mean_rel_err")),
)

#: Snapshot fields a scoring document cannot speak to, with the reason. Present
#: so the coverage claim is exhaustive rather than approximate: any *other*
#: field added to the snapshot is a failure until it is either mapped above or
#: exempted here, on the same principle this file already applies to README
#: rows. Without this, a new unverified number could be added to the extract
#: and ``--against`` would report success having never looked at it.
UNCOMPARABLE_FIELDS: dict[tuple[str, ...], str] = {
    ("run", "preset"): "not recorded in the scoring document; e2e_smoke.py "
    "refuses to write the snapshot for a non-canonical preset",
    ("run", "seed"): "a generator constant, not a scored quantity",
    ("run", "stages_passed"): "a property of the run's stage list, not of the "
    "scores; e2e_smoke.py refuses to write the snapshot unless every stage passed",
    ("run", "stages_total"): "as stages_passed",
    ("biology", "growth_rate_configured_um_min"): "the parameter the simulator "
    "was asked for, checked against e2e_smoke.CONFIGURED_GROWTH_UM_MIN instead",
}

#: Allow numerical variation between supported library stacks.
RELATIVE_TOLERANCE = 1e-6


def _dig(document: dict, path: tuple[str, ...]) -> Any:
    """Follow ``path`` into ``document``, or return ``_MISSING``."""
    node: Any = document
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


_MISSING = object()


def _numeric_leaves(document: dict, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Every path in ``document`` that ends at a number or a scope string."""
    leaves: list[tuple[str, ...]] = []
    for key, value in document.items():
        path = prefix + (key,)
        if isinstance(value, dict):
            leaves.extend(_numeric_leaves(value, path))
        elif isinstance(value, bool):
            continue
        elif isinstance(value, (int, float)) or key.endswith("_scope"):
            leaves.append(path)
    return leaves


def check_against_run(snapshot: dict, scores: dict, where: str) -> list[str]:
    """Every number the snapshot publishes is the number this run produced."""
    failures: list[str] = []

    for snapshot_path, scores_path in EXTRACTED_FIELDS:
        published = _dig(snapshot, snapshot_path)
        measured = _dig(scores, scores_path)
        dotted = ".".join(snapshot_path)
        if published is _MISSING:
            failures.append(f"{dotted}: absent from the snapshot")
            continue
        if measured is _MISSING:
            failures.append(
                f"{dotted}: {where} has no {'.'.join(scores_path)}. The scoring "
                "document changed shape, so this mapping is stale and the field "
                "is no longer verified"
            )
            continue
        if isinstance(published, str) or isinstance(measured, str):
            if published != measured:
                failures.append(
                    f"{dotted}: snapshot says {published!r}, this run produced "
                    f"{measured!r}"
                )
            continue
        scale = max(abs(published), abs(measured), 1e-30)
        relative = abs(published - measured) / scale
        if relative > RELATIVE_TOLERANCE:
            failures.append(
                f"{dotted}: snapshot says {published!r}, this run produced "
                f"{measured!r} (relative difference {relative:.2e})"
            )

    configured = _dig(snapshot, ("biology", "growth_rate_configured_um_min"))
    if configured is not _MISSING and configured != e2e_smoke.CONFIGURED_GROWTH_UM_MIN:
        failures.append(
            "biology.growth_rate_configured_um_min: snapshot says "
            f"{configured!r}, but scripts/e2e_smoke.py sets "
            f"CONFIGURED_GROWTH_UM_MIN = {e2e_smoke.CONFIGURED_GROWTH_UM_MIN!r}"
        )

    mapped = {snapshot_path for snapshot_path, _ in EXTRACTED_FIELDS}
    for path in _numeric_leaves(snapshot):
        if path[0] == "environment":
            # Deliberately not compared: the snapshot records the machine it was
            # measured on, which is legitimately not the machine checking it.
            # Staleness of the environment block is caught by measured_on
            # against the pinned e2e_smoke.MEASURED_ON, in check_snapshot.
            continue
        if path in mapped or path in UNCOMPARABLE_FIELDS:
            continue
        failures.append(
            f"{'.'.join(path)}: published by the snapshot and compared against "
            "nothing. Map it in EXTRACTED_FIELDS, or record in "
            "UNCOMPARABLE_FIELDS why a scoring document cannot speak to it"
        )
    return failures


def release_gate_rows(readme: str) -> list[tuple[str, str]]:
    """The label/value cells of the first table under ``SECTION_ANCHOR``."""
    lines = readme.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(SECTION_ANCHOR)),
        None,
    )
    if start is None:
        raise SystemExit(
            f"README.md has no {SECTION_ANCHOR!r} heading, so the release-gate "
            "table cannot be located; update SECTION_ANCHOR in "
            "scripts/check_readme_numbers.py alongside the heading"
        )
    rows: list[tuple[str, str]] = []
    in_body = False
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            if in_body:
                break
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(cell and set(cell) <= set("-:") for cell in cells):
            in_body = True
            continue
        if not in_body:
            continue
        if len(cells) != 2:
            raise SystemExit(
                "the release-gate table row is not two cells wide: "
                f"{stripped!r}"
            )
        rows.append((cells[0], cells[1]))
    if not rows:
        raise SystemExit(
            f"no table rows found under {SECTION_ANCHOR!r} in README.md"
        )
    return rows


def check_snapshot(snapshot: dict) -> list[str]:
    """Internal consistency of the snapshot, so a hand edit cannot pass.

    The nanometre figures are the pixel figures times the calibration, and the
    relative error is the estimate over the realised truth. Recomputing them
    here means a number typed into the snapshot to make the README pass has to
    be typed consistently into three places at once.
    """
    failures: list[str] = []
    if snapshot.get("schema") != SNAPSHOT_SCHEMA:
        failures.append(
            f"snapshot schema is {snapshot.get('schema')!r}, "
            f"expected {SNAPSHOT_SCHEMA!r}"
        )
        return failures

    environment = snapshot.get("environment") or {}
    for field in ("measured_on", "python_version", "platform", "machine"):
        if not environment.get(field):
            failures.append(f"snapshot environment omits {field}")
    measured_on = environment.get("measured_on", "")
    if measured_on and not _ISO_DATE.match(measured_on):
        failures.append(
            f"snapshot environment.measured_on is not an ISO date: {measured_on!r}"
        )
    # Verification runs use the measurement date pinned by the generator.
    elif measured_on and measured_on != e2e_smoke.MEASURED_ON:
        failures.append(
            f"snapshot environment.measured_on is {measured_on!r}, but "
            f"scripts/e2e_smoke.py pins MEASURED_ON = {e2e_smoke.MEASURED_ON!r}. "
            "The snapshot was written by a different checkout, or the date is "
            "being stamped from the wall clock again"
        )

    detection = snapshot["detection"]
    nm_per_px = snapshot["run"]["pixel_size_um"] * 1000.0
    for px_field, nm_field in (
        ("rmse_px", "rmse_nm"),
        ("rmse_debiased_px", "rmse_debiased_nm"),
    ):
        expected = detection[px_field] * nm_per_px
        if abs(detection[nm_field] - expected) > 1e-6:
            failures.append(
                f"snapshot detection.{nm_field} is {detection[nm_field]!r}, but "
                f"{px_field} x {nm_per_px:g} nm/px is {expected!r}"
            )

    biology = snapshot["biology"]
    expected_err = (
        biology["growth_rate_est_median_um_min"]
        / biology["growth_rate_true_median_um_min"]
        - 1.0
    )
    if abs(biology["growth_rate_median_rel_err"] - expected_err) > 1e-9:
        failures.append(
            "snapshot biology.growth_rate_median_rel_err is "
            f"{biology['growth_rate_median_rel_err']!r}, but the estimated "
            "median over the realised median is "
            f"{expected_err!r}; the relative error must be against realised "
            "truth, not against the configured parameter"
        )
    return failures


def check_readme(rows: list[tuple[str, str]], snapshot: dict) -> list[str]:
    """Compare every release-gate row with the snapshot."""
    failures: list[str] = []
    matched: dict[str, tuple[str, str]] = {}
    for label, value in rows:
        hits = [row for row in CHECKED_ROWS if row.label.search(label)]
        if len(hits) > 1:
            failures.append(
                f"release-gate row {label!r} matches more than one check "
                f"({', '.join(row.name for row in hits)})"
            )
            continue
        if hits:
            row = hits[0]
            if row.name in matched:
                failures.append(
                    f"two release-gate rows match the {row.name} check: "
                    f"{matched[row.name][0]!r} and {label!r}"
                )
                continue
            matched[row.name] = (label, value)
            continue
        if not any(pattern.search(label) for pattern, _ in UNCHECKED_ROWS):
            failures.append(
                f"release-gate row {label!r} is checked by nothing. Either add "
                "the measurement to examples/e2e_scores.json and a Row to "
                "CHECKED_ROWS, or record in UNCHECKED_ROWS which command does "
                "measure it. A published number with no source is the defect "
                "this script exists to prevent"
            )

    for row in CHECKED_ROWS:
        if row.name not in matched:
            failures.append(
                f"no release-gate row matches the {row.name} check "
                f"(/{row.label.pattern}/); the row was renamed or removed, so "
                "its numbers are no longer verified"
            )
            continue
        label, value = matched[row.name]
        expected = row.expected(snapshot)
        found = _numbers(value)
        if found != expected:
            failures.append(
                f"release-gate row {label!r} disagrees with "
                f"examples/e2e_scores.json\n"
                f"      README:   {' '.join(found) or '(no numbers)'}\n"
                f"      snapshot: {' '.join(expected)}\n"
                f"      row text: {value}"
            )
        for alternatives in row.requires:
            if not any(word in value.lower() for word in alternatives):
                failures.append(
                    f"release-gate row {label!r} must say one of "
                    f"{', '.join(repr(word) for word in alternatives)}: {value}"
                )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--against",
        metavar="SCORES_JSON",
        help=(
            "also verify examples/e2e_scores.json against a full scoring "
            "document from a fresh scripts/e2e_smoke.py run, normally "
            "out/e2e/scores.json. Without this the README and the snapshot are "
            "only checked against each other, and both go stale together"
        ),
    )
    args = parser.parse_args()

    if not SNAPSHOT.is_file():
        raise SystemExit(
            f"{SNAPSHOT.relative_to(ROOT)} does not exist; run "
            "PYTHONPATH=python/src python scripts/e2e_smoke.py"
        )
    snapshot = json.loads(SNAPSHOT.read_text())
    rows = release_gate_rows(README.read_text())
    failures = check_snapshot(snapshot) + check_readme(rows, snapshot)

    against = None
    if args.against is not None:
        against = Path(args.against)
        if not against.is_file():
            raise SystemExit(
                f"--against {against} does not exist. Run "
                "scripts/e2e_smoke.py first, in this same job — out/ is "
                "gitignored, so the scoring document lives only inside the run "
                "that produced it"
            )
        failures += check_against_run(snapshot, json.loads(against.read_text()),
                                      str(args.against))

    if failures:
        raise SystemExit(
            "README release-gate numbers do not trace to "
            f"{SNAPSHOT.relative_to(ROOT)}:\n  - " + "\n  - ".join(failures)
        )
    environment = snapshot["environment"]
    print(
        f"README release-gate numbers passed: {len(CHECKED_ROWS)} rows checked "
        f"and {len(rows) - len(CHECKED_ROWS)} exempt, against "
        f"{SNAPSHOT.relative_to(ROOT)} measured on {environment['measured_on']} "
        f"with Python {environment['python_version']} on "
        f"{environment['platform']}"
    )
    if against is not None:
        print(
            f"Snapshot verified against {args.against}: "
            f"{len(EXTRACTED_FIELDS)} fields recomputed by this checkout, "
            f"{len(UNCOMPARABLE_FIELDS)} exempt with a recorded reason."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

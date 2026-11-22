#!/usr/bin/env python
"""End-to-end proof: synthesise → track → score → segment → view.

This is the script that decides whether the project works. It builds a movie
whose answer we know, runs the real pipeline over it, and checks that the
numbers that come back are the numbers that went in. Every stage is optional
and reports its own absence, so this stays runnable while the package is still
being assembled — but a stage that is present and wrong fails loudly.

A canonical run also rewrites ``examples/e2e_scores.json``, the committed
extract of its scores. That file is what makes the README's accuracy table
checkable from a clone — ``out/`` is gitignored, so the full scoring document
cannot be — and ``scripts/check_readme_numbers.py`` holds the table to it.

Every artifact of a canonical run is byte-reproducible: two runs over identical
inputs produce identical bytes, including ``out/e2e/e2e_viewer.html``. That is
what lets a hash be pinned and then checked — see ``GENERATED_AT`` and
``MEASURED_ON``, which are the two clocks this script would otherwise stamp.

Run:
    PYTHONPATH=python/src python scripts/e2e_smoke.py [--out DIR] [--preset NAME]

Exit code is 0 only if every stage that ran also passed.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# The page guard. A viewer page is one offline file, so nothing in it may name
# an address to fetch from. The guard is a text check; the page's own
# Content-Security-Policy (connect-src 'none') is what stops a request.
#
# Two `http://` strings are not addresses. An XML namespace name is an
# identifier a script passes to createElementNS; the browser never requests it.
# The guard lets exactly these two through, and only as a whole quoted string
# literal inside a <script> element: not unquoted, not with anything added to
# it, and not in an attribute such as src or href.
XML_NAMESPACE_NAMES = (
    "http://www.w3.org/2000/svg",
    "http://www.w3.org/1999/xlink",
)
_NAMESPACE_LITERAL = re.compile(
    r"""(['"`])(?:%s)\1""" % "|".join(re.escape(name) for name in XML_NAMESPACE_NAMES)
)
_SCRIPT_ELEMENT = re.compile(r"(<script\b[^>]*>)(.*?)(</script\s*>)", re.DOTALL | re.IGNORECASE)
PAGE_FORBIDDEN = (
    ("http://", "external request"),
    ("https://cdn", "external CDN"),
    ("<script src=", "external script tag"),
)


def without_namespace_literals(page: str) -> str:
    """The page with the two XML namespace names removed from its scripts.

    Only a quoted literal that is exactly one of ``XML_NAMESPACE_NAMES`` goes,
    and only inside a ``<script>`` element. What is left is what the guard reads.
    """

    def clean(match: re.Match) -> str:
        return match.group(1) + _NAMESPACE_LITERAL.sub("", match.group(2)) + match.group(3)

    return _SCRIPT_ELEMENT.sub(clean, page)


def outside_references(page: str) -> list[tuple[str, str]]:
    """Each way the page names an address outside itself, as (text, why)."""
    text = without_namespace_literals(page)
    return [(needle, why) for needle, why in PAGE_FORBIDDEN if needle in text]


def _use_source_tree() -> None:
    """Put ``python/src`` ahead of anything installed, for a run of this script.

    Deliberately not done at import time. ``scripts/check_readme_numbers.py``
    and the tests import this module for its pinned constants, and a module that
    rearranges ``sys.path`` on import would silently point every later
    ``import mtrack`` in that process at the source tree — including in a job
    whose whole purpose is to exercise an installed build. Both release-gate
    jobs install editable today, so nothing is shadowed either way; the point is
    that nothing *can* be.
    """
    source = str(REPO / "python" / "src")
    if source not in sys.path:
        sys.path.insert(0, source)


# Ground truth we plant and then try to recover. These are deliberately
# unremarkable values for a mammalian interphase EB3 movie.
#
# CONFIGURED_GROWTH_UM_MIN is the parameter the simulator is *asked* for, not
# the truth it produces: sampling per-track rates around that mean leaves a
# realised ground-truth median and mean of its own, and those are what a
# recovered rate should be scored against. Both are recorded in the snapshot.
CONFIGURED_GROWTH_UM_MIN = 15.0
PIXEL_SIZE_UM = 0.107
FRAME_INTERVAL_S = 2.0
N_FRAMES = 60
PRESET = "realistic_tirf"
SEED = 20260724

#: Pinned, so a canonical run's artifacts are byte-reproducible.
#:
#: ``Result.generated_at`` defaults to the wall clock and this script never
#: overrode it, so two runs over identical inputs differed at exactly this one
#: field — and only this one. The CSVs and ``scores.json`` already hashed
#: identically; ``e2e_result.json`` and ``e2e_viewer.html`` did not, solely
#: because they carry it. That is why
#: ``examples/demo/synthetic-tour/manifest.json`` can pin a sha256 for
#: ``out/e2e/e2e_viewer.html`` that nothing verifies: the pin was unverifiable
#: by construction.
#:
#: Same device as ``scripts/demo_eb3_kymograph.py`` and ``viewer/make_demo.py``,
#: both of which have byte guards because they pin their clocks. The date is
#: when the run was pinned, not when it is re-run; bump it only alongside a
#: deliberate refresh of the artifacts a manifest pins.
GENERATED_AT = "2026-08-02T00:00:00Z"

#: The date ``examples/e2e_scores.json`` reports as ``environment.measured_on``.
#:
#: Deliberately not ``date.today()``. A wall clock advanced on every run,
#: including the overwhelmingly common run that re-confirms numbers established
#: weeks earlier — so the committed snapshot differed from a fresh one at
#: exactly this line, "unchanged after a re-run" could never be a determinism
#: signal, and the field's only guard was an ISO-date regex that a months-old
#: date passes as happily as today's.
#:
#: Pinned, the field says something stronger and truer than a clock could: the
#: date these numbers were last *established*. Bump it in the same commit as any
#: change that moves them — ``python/tests/test_e2e_determinism.py`` fails if you
#: move the numbers and leave the date behind, and fails if you regenerate the
#: snapshot from a checkout whose pin disagrees with the committed file.
MEASURED_ON = "2026-11-16"

#: The committed extract of a canonical run. ``out/`` is gitignored, so the full
#: ``scores.json`` cannot be the artifact a reader checks the README's
#: release-gate table against — this small file is, and every canonical run
#: rewrites it, so ``scripts/check_readme_numbers.py`` catches any drift between
#: the table and the code that produced it.
SNAPSHOT_PATH = REPO / "examples" / "e2e_scores.json"

# How far off we tolerate before calling it a failure. Loose enough that noise
# and segmentation choices don't cause spurious red, tight enough that a real
# regression (a units bug, a mislinking blow-up) cannot hide.
GROWTH_TOLERANCE_FRAC = 0.20
MIN_RECALL = 0.70
MIN_TRACK_PURITY = 0.70


class Stage:
    """One checkable step. Records skip/pass/fail plus a human line."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.status = "skipped"
        self.detail = ""
        self.seconds = 0.0

    def __repr__(self) -> str:
        return f"<Stage {self.name} {self.status}>"


def _fmt(value: object, digits: int = 3) -> str:
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def main(argv: list[str] | None = None) -> int:
    _use_source_tree()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(REPO / "out" / "e2e"))
    parser.add_argument("--preset", default=PRESET)
    parser.add_argument("--frames", type=int, default=N_FRAMES)
    parser.add_argument("--keep", action="store_true", help="keep intermediate files")
    parser.add_argument(
        "--snapshot",
        default=None,
        help=(
            "where to write the score extract. Defaults to "
            "examples/e2e_scores.json for a canonical run, and to "
            "<--out>/e2e_scores.json for a run that redirected --out. Pass a "
            "path to force it somewhere specific — this is what the "
            "byte-reproduction test does."
        ),
    )
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # When `--out` redirects a run, place the default score snapshot there too. An explicit
    # `--snapshot` chooses its own path.
    args.snapshot = args.snapshot or (
        str(SNAPSHOT_PATH)
        if args.out == parser.get_default("out")
        else str(out / "e2e_scores.json")
    )

    stages: list[Stage] = []
    movie = truth = result = bundle_path = None

    def run(name: str, fn):
        stage = Stage(name)
        stages.append(stage)
        started = time.perf_counter()
        try:
            value = fn()
        except ImportError as exc:
            stage.status = "skipped"
            stage.detail = f"module not available yet ({exc})"
            return None
        except Exception:
            stage.status = "FAILED"
            stage.detail = traceback.format_exc(limit=6).strip().splitlines()[-1]
            print(f"\n--- traceback for {name} ---", file=sys.stderr)
            traceback.print_exc()
            return None
        finally:
            stage.seconds = time.perf_counter() - started
        stage.status = "passed"
        return value

    # ---------------------------------------------------------------- 1. data
    def _simulate():
        from mtrack import synth

        made = synth.simulate_preset(
            args.preset,
            n_frames=args.frames,
            pixel_size_um=PIXEL_SIZE_UM,
            frame_interval_s=FRAME_INTERVAL_S,
            growth_rate_um_min=CONFIGURED_GROWTH_UM_MIN,
            seed=SEED,
        )
        mv, gt = made
        stages[-1].detail = (
            f"{mv.n_frames} frames {mv.shape_yx[0]}x{mv.shape_yx[1]}, "
            f"{gt.n_tracks} true tracks"
        )
        return mv, gt

    pair = run("simulate", _simulate)
    if pair is not None:
        movie, truth = pair

    if movie is None:
        _report(stages)
        print("\nNo movie: everything downstream is untestable. Stopping.")
        return 1

    # ------------------------------------------------------------- 2. tracking
    def _track():
        import mtrack

        # Use the simulator's calibration from `_simulate`. Passing `PIXEL_SIZE_UM` and
        # `FRAME_INTERVAL_S` here would record them as user-supplied overrides.
        res = mtrack.track(movie)
        # The clock, pinned. `generated_at` is the only field that made two
        # runs of this script differ, and so the only reason its artifacts
        # could not be byte-compared. See GENERATED_AT.
        #
        # Overwritten after the fact rather than passed in, because `track()`
        # has no `generated_at` parameter: it builds the `Result` itself
        # (`mtrack/cli.py`), omitting the field, so the `_generated_at_now`
        # default_factory does fire and this line discards what it produced.
        # That is enough because `Result` is a plain, non-frozen dataclass —
        # which is the whole reason pinning the clock needs no library change.
        res.generated_at = GENERATED_AT
        stages[-1].detail = (
            f"{len(res.detections)} detections, {res.n_tracks} tracks"
        )
        if res.n_tracks == 0:
            raise AssertionError("tracking produced zero tracks")
        return res

    result = run("track", _track)
    if result is None:
        _report(stages)
        return 1

    # -------------------------------------------------------------- 3. scoring
    def _score():
        from mtrack import validate

        scores = validate.score(result, truth)

        # score() exposes flat top-level aliases over nested detection/tracking/
        # biology blocks. Prefer the flat names, fall back to the nested ones,
        # so this keeps working whichever shape a future version settles on.
        detection = scores.get("detection", {})
        tracking = scores.get("tracking", {})

        def pick(*names, default=0.0):
            for source in (scores, detection, tracking):
                for name in names:
                    value = source.get(name)
                    if value is not None:
                        return value
            return default

        recall = float(pick("recall"))
        precision = float(pick("precision"))
        purity = float(pick("track_purity", "target_effectiveness"))
        rmse = pick("localisation_rmse_px", "rmse_px", default=None)

        # The along/across decomposition is far more diagnostic than a scalar
        # RMSE: a systematic offset along each comet's own axis cancels in x/y
        # and is invisible to any un-projected metric. A large along with a
        # near-zero across means a convention mismatch, not a bad detector.
        along = pick("along_axis_median_px", default=None)
        across = pick("across_axis_median_px", default=None)
        axis = ""
        if along is not None and across is not None:
            axis = f" | along={_fmt(along, 2)}px across={_fmt(across, 2)}px"

        stages[-1].detail = (
            f"recall={_fmt(recall)} precision={_fmt(precision)} "
            f"purity={_fmt(purity)} rmse={_fmt(rmse)}px{axis}"
        )
        problems = []
        if recall < MIN_RECALL:
            problems.append(f"recall {recall:.3f} < {MIN_RECALL}")
        if purity and purity < MIN_TRACK_PURITY:
            problems.append(f"track purity {purity:.3f} < {MIN_TRACK_PURITY}")
        if problems:
            raise AssertionError("; ".join(problems))
        (out / "scores.json").write_text(json.dumps(scores, indent=2, default=str))
        return scores

    scores = run("score vs ground truth", _score)

    # ------------------------------------------------------------- 4. dynamics
    def _dynamics():
        from mtrack import dynamics

        segments = dynamics.segment_tracks(result.points, result.calib, comet_mode=True)
        summary = dynamics.compute_summary(
            result.points,
            result.track_stats,
            segments,
            result.calib,
            # This canonical run knows the complete acquisition window and
            # image geometry.  Omitting them makes movie-end censoring
            # unknowable and withholds the termination-based comet estimate,
            # leaving the flagship summary to display only the lower member of
            # the operational pair even though the missing provenance is
            # already present on ``result.source``.
            n_frames=result.source.n_frames or None,
            shape_yx=(result.source.height_px, result.source.width_px),
        )
        growth = summary.get("growth_rate_um_min") or {}
        measured = growth.get("median") or growth.get("mean")
        # The realised median is what a recovered rate is scored against; the
        # configured parameter is only what the simulator was asked for. Print
        # both so this line cannot be read as an error against the wrong one.
        realised = ((scores or {}).get("biology", {}).get("growth_rate_true", {})
                    .get("median"))
        against = (
            f"configured {CONFIGURED_GROWTH_UM_MIN}, "
            f"realised median {_fmt(realised, 2)}"
            if realised is not None
            else f"configured {CONFIGURED_GROWTH_UM_MIN}"
        )
        stages[-1].detail = (
            f"{len(segments)} segments, growth={_fmt(measured, 2)} µm/min "
            f"({against})"
        )
        if measured is None:
            raise AssertionError("no growth rate estimated")
        # Gated against the configured parameter deliberately: it is a fixed
        # constant, so this bound does not move when the scorer's segmentation
        # does, which is what makes it a regression gate for unit and
        # segmentation bugs rather than an accuracy claim.
        error = abs(measured - CONFIGURED_GROWTH_UM_MIN) / CONFIGURED_GROWTH_UM_MIN
        if error > GROWTH_TOLERANCE_FRAC:
            raise AssertionError(
                f"growth rate off by {error:.1%} "
                f"({measured:.2f} vs the configured "
                f"{CONFIGURED_GROWTH_UM_MIN} µm/min) — "
                "suspect a unit conversion or a segmentation bug"
            )
        # The honesty check: comet data cannot yield shrinkage.
        kinds = set(segments["kind"]) if len(segments) else set()
        if "shrink" in kinds:
            raise AssertionError(
                "comet_mode emitted shrink segments; EB comets mark growth only"
            )
        result.segments = segments
        result.summary.update(summary)
        return summary

    run("dynamics", _dynamics)

    # -------------------------------------------------------------------- 5. QC
    def _qc():
        from mtrack import qc

        block = qc.assess(result)
        codes = [f.code for f in result.flags]
        stages[-1].detail = f"flags: {', '.join(codes) if codes else 'none'}"
        result.qc.update(block)
        return block

    run("qc", _qc)

    # ---------------------------------------------------------------- 6. output
    def _write():
        from mtrack import io as mio

        path = out / "e2e_result.json"
        mio.write_result(result, path)
        reloaded = json.loads(path.read_text())
        if reloaded.get("schema") != "mtrack.result.v1":
            raise AssertionError(f"bad schema string: {reloaded.get('schema')!r}")
        mio.write_csv(result, str(out / "e2e"))
        stages[-1].detail = f"{path.name} ({path.stat().st_size / 1024:.0f} KB) + CSVs"
        return path

    run("write result + csv", _write)

    # ---------------------------------------------------------------- 7. viewer
    def _viewer():
        from mtrack import viewer

        path = out / "e2e_viewer.html"
        viewer.write_html(result, path, movie=movie, title="Simulated comets with a known answer")
        size_mb = path.stat().st_size / 1e6
        stages[-1].detail = f"{path.name} ({size_mb:.1f} MB)"
        text = path.read_text(errors="ignore")
        for forbidden, why in outside_references(text):
            raise AssertionError(f"viewer HTML contains {why}: {forbidden!r}")
        if "mtrack.viewer.v1" not in text:
            raise AssertionError("viewer HTML has no embedded bundle")
        return path

    bundle_path = run("viewer html", _viewer)

    ok = _report(stages)
    snapshot = _write_snapshot(stages, scores, args)
    if snapshot is not None:
        # --snapshot may point outside the repository, which is how the
        # byte-reproduction test regenerates without touching the committed
        # file, so relative_to() is not safe here.
        try:
            shown = snapshot.relative_to(REPO)
        except ValueError:
            shown = snapshot
        if snapshot.resolve() == SNAPSHOT_PATH.resolve():
            # Loud, because this is the one write that modifies a tracked file.
            print(f"\nWROTE TRACKED FILE: {shown}")
            print("  This is a canonical run, so the committed score extract was")
            print("  refreshed in place, and a moved number leaves the working tree")
            print("  dirty. To keep the committed copy, run")
            print("  `git restore examples/e2e_scores.json`; pass --snapshot <path>")
            print("  to write elsewhere next time. To record a new release")
            print("  measurement instead, commit it with the README edit that")
            print("  reports it and bump e2e_smoke.MEASURED_ON (docs/RELEASE.md §1).")
            print("  scripts/check_readme_numbers.py holds README.md to this file.")
        else:
            print(f"\nScore snapshot: {shown}")
            print("  examples/e2e_scores.json was NOT touched: this run redirected")
            print("  its output, so the snapshot followed it.")
    if bundle_path:
        print(f"\nOpen the viewer:  open {bundle_path}")
    return 0 if ok else 1


def _write_snapshot(
    stages: list[Stage], scores: dict | None, args: argparse.Namespace
) -> Path | None:
    """Write the committed extract of this run to ``args.snapshot``.

    Only a canonical run may write it. A different preset or frame count is a
    different truth population, so its numbers are not the ones the README
    describes and must not overwrite them; neither may a run with a failed or
    skipped stage, whose scores are incomplete by construction.
    """
    if scores is None:
        print("\nNo scores this run: the committed snapshot is left alone.")
        return None
    if any(stage.status != "passed" for stage in stages):
        print("\nNot every stage passed: the committed snapshot is left alone.")
        return None
    if args.preset != PRESET or args.frames != N_FRAMES:
        print(
            f"\n--preset {args.preset} --frames {args.frames} is a different movie "
            f"from the one the README reports ({PRESET}, {N_FRAMES} frames): "
            "the committed snapshot is left alone."
        )
        return None

    import numpy
    import PIL
    import scipy
    import skimage
    import tifffile

    import mtrack

    detection = scores["detection"]
    tracking = scores["tracking"]
    biology = scores["biology"]
    estimated = biology["growth_rate_est"]
    realised = biology["growth_rate_true"]

    payload = {
        "schema": "mtrack.e2e-scores.v1",
        "what": "Detection, tracking and growth-rate scores against simulated ground truth.",
        "generator": "scripts/e2e_smoke.py",
        "checked_by": "scripts/check_readme_numbers.py",
        "reproduce": "PYTHONPATH=python/src python scripts/e2e_smoke.py",
        "full_scores": "out/e2e/scores.json contains all scores from the run.",
        "environment": {
            "note": (
                "Measurement date, platform and software versions for these scores. "
                "Floating-point results can vary across library versions."
            ),
            "measured_on": MEASURED_ON,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "system": platform.system(),
            "machine": platform.machine(),
            "mtrack_version": mtrack.__version__,
            "numpy_version": numpy.__version__,
            "scipy_version": scipy.__version__,
            "scikit_image_version": skimage.__version__,
            # Recorded because out/e2e/e2e_viewer.html embeds PIL-encoded PNG
            # sprite sheets, so Pillow is the library its bytes depend on most
            # — and it was the one the environment block did not name. Without
            # it, a machine differing only in Pillow reads as the recording
            # stack, and the tour manifest's sha256 pin cannot be gated
            # honestly. See python/tests/test_e2e_determinism.py.
            "pillow_version": PIL.__version__,
            "tifffile_version": tifffile.__version__,
        },
        "run": {
            "preset": args.preset,
            "n_frames": args.frames,
            "seed": SEED,
            "pixel_size_um": PIXEL_SIZE_UM,
            "frame_interval_s": FRAME_INTERVAL_S,
            "stages_passed": sum(1 for s in stages if s.status == "passed"),
            "stages_total": len(stages),
            "n_gt_tracks": scores["counts"]["n_gt_tracks"],
            "n_pred_tracks": scores["counts"]["n_pred_tracks"],
            "match_radius_px": scores["config"]["match_radius_px"],
        },
        "detection": {
            "recall": detection["recall"],
            "precision": detection["precision"],
            "precision_scope": detection["precision_scope"],
            "rmse_px": detection["rmse_px"],
            "rmse_nm": detection["rmse_nm"],
            "rmse_debiased_px": detection["rmse_debiased_px"],
            "rmse_debiased_nm": detection["rmse_debiased_nm"],
            "along_axis_median_px": detection["along_axis_median_px"],
            "across_axis_median_px": detection["across_axis_median_px"],
        },
        "tracking": {
            "track_purity": tracking["track_purity"],
        },
        "biology": {
            "note": (
                "growth_rate_configured_um_min is the parameter the simulator "
                "was asked for. The realised truth on this seed is what a "
                "recovered rate is scored against, and the relative error is "
                "computed against the realised median."
            ),
            "growth_rate_configured_um_min": CONFIGURED_GROWTH_UM_MIN,
            "growth_rate_est_median_um_min": estimated["median"],
            "growth_rate_est_mean_um_min": estimated["mean"],
            "growth_rate_true_median_um_min": realised["median"],
            "growth_rate_true_mean_um_min": realised["mean"],
            "growth_rate_median_rel_err": biology["growth_rate_median_rel_err"],
            "growth_rate_mean_rel_err": biology["growth_rate_mean_rel_err"],
        },
    }
    destination = Path(args.snapshot)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2) + "\n")
    return destination


def _report(stages: list[Stage]) -> bool:
    width = max((len(s.name) for s in stages), default=10) + 2
    print("\n" + "=" * (width + 46))
    print("mtrack end-to-end smoke")
    print("=" * (width + 46))
    ok = True
    for stage in stages:
        mark = {"passed": "PASS", "FAILED": "FAIL", "skipped": "skip"}[stage.status]
        if stage.status == "FAILED":
            ok = False
        print(f"  {mark}  {stage.name:<{width}} {stage.seconds:6.2f}s  {stage.detail}")
    print("=" * (width + 46))
    passed = sum(1 for s in stages if s.status == "passed")
    failed = sum(1 for s in stages if s.status == "FAILED")
    skipped = sum(1 for s in stages if s.status == "skipped")
    print(f"{passed} passed / {failed} failed / {skipped} skipped")
    return ok


if __name__ == "__main__":
    raise SystemExit(main())

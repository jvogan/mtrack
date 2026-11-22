#!/usr/bin/env python
"""Run every mtrack.synth preset through the tracking pipeline and score it.

Usage
-----
    PYTHONPATH=python/src python scripts/benchmark.py
    PYTHONPATH=python/src python scripts/benchmark.py --pipeline product
    PYTHONPATH=python/src python scripts/benchmark.py --pipeline product --gate
    PYTHONPATH=python/src python scripts/benchmark.py --pipeline mtrack --update-snapshot
    PYTHONPATH=python/src python scripts/benchmark.py --pipeline baseline --quick
    PYTHONPATH=python/src python scripts/benchmark.py --sweep

Outputs are written to ``--out``. Without that option, ordinary runs use a
pipeline-specific directory below gitignored ``out/``. Updating the tracked
reference artifacts requires ``--update-snapshot`` and an explicit pipeline:

* ``benchmark_results.csv``  one tidy row per preset, every scalar metric
* ``benchmark_summary.png``  detection / tracking / biology / recall-vs-time
* ``benchmark_sweep.csv``    only with ``--sweep``
* ``benchmark_sweep.png``    only with ``--sweep``

The pipeline is chosen with ``--pipeline``:

``auto``      use ``mtrack.detect`` + ``mtrack.link`` if importable, else fall
              back to ``mtrack.validate.baseline_pipeline`` and say so.
``mtrack``    insist on the real modules; fail loudly if they are not usable.
``product``   run the shipped ``mtrack.cli.track`` workflow with every default,
              including automatic parameter selection, its realised
              linking-parameter record and the dynamics segments it produced.
              That is the same call ``mtrack track MOVIE`` makes, and the
              connector makes when no detector is named: DoG detection
              (``mtrack.cli.DEFAULT_METHOD``) in comet mode.
``baseline``  always use the built-in difference-of-Gaussians baseline.

The fallback exists so this harness is runnable and testable *now*, while
``detect.py`` and ``link.py`` are still being written. The baseline numbers are
also useful in their own right: they are the floor the real tracker has to beat.

The historical ``auto``/``mtrack`` adapter remains available for reproducibility.
Tracked snapshots cannot be overwritten accidentally: ``--update-snapshot``
selects their exact output directory and filename tag, while an ordinary
``--out`` that resolves to a canonical reference is rejected.
"""

from __future__ import annotations

import argparse
import json
import sys
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")  # no GUI, no display, works over ssh and in CI
import matplotlib.pyplot as plt  # noqa: E402


def _import_mtrack():
    """Import the repository package from ``python/src``.

    ``mtrack.__init__`` resolves public names lazily, so importing the real
    package has no heavy dependency cost. Using a synthetic package stub here
    would mask package-surface failures and contaminate callers' ``sys.modules``.
    """
    root = Path(__file__).resolve().parents[1]
    src = root / "python" / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack import synth, validate  # noqa: PLC0415

    return synth, validate, root


synth, validate, REPO_ROOT = _import_mtrack()

PRODUCT_PIPELINE_LABEL = "product:mtrack.cli.track(auto_params=True)"

# The release gate has two layers.  Absolute floors prevent a deliberately or
# accidentally weakened reference CSV from blessing an unusable tracker.
# Snapshot tolerances then catch preset-specific regressions that a single
# across-preset floor could hide.  Runtime columns are intentionally excluded:
# scientific outputs are deterministic, wall-clock timing is not.
# Catastrophe and transition columns are diagnostic rather than gated: comet
# disappearance does not identify catastrophe, and comet mode cannot observe
# shrinkage transitions. A passing gate supports detection, linking, and growth.
BENCHMARK_ABSOLUTE_GATES = {
    "mtrack": {
        "detection_f1": ("min", 0.72),
        "detection_rmse_nm": ("max", 130.0),
        "tracking_mota": ("min", 0.55),
        "tracking_idf1": ("min", 0.68),
        "tracking_track_purity": ("min", 0.80),
        "biology_growth_rate_mean_rel_err": ("abs_max", 0.10),
        "biology_growth_rate_ks_stat": ("max", 0.20),
        "biology_path_length_inflation": ("max", 1.20),
    },
    "product": {
        "detection_f1": ("min", 0.68),
        "detection_rmse_nm": ("max", 125.0),
        "tracking_mota": ("min", 0.48),
        "tracking_idf1": ("min", 0.58),
        "tracking_track_purity": ("min", 0.82),
        "biology_growth_rate_mean_rel_err": ("abs_max", 0.10),
        "biology_growth_rate_ks_stat": ("max", 0.20),
        "biology_path_length_inflation": ("max", 1.20),
    },
    "baseline": {
        "detection_f1": ("min", 0.70),
        "detection_rmse_nm": ("max", 150.0),
        "tracking_mota": ("min", 0.45),
        "tracking_idf1": ("min", 0.48),
        "tracking_track_purity": ("min", 0.78),
        "biology_growth_rate_mean_rel_err": ("abs_max", 0.20),
        "biology_growth_rate_ks_stat": ("max", 0.30),
        "biology_path_length_inflation": ("max", 1.35),
    },
}

BENCHMARK_SNAPSHOT_TOLERANCES = {
    "detection_f1": ("min", 0.02),
    "detection_rmse_nm": ("max", 10.0),
    "tracking_mota": ("min", 0.03),
    "tracking_idf1": ("min", 0.03),
    "tracking_track_purity": ("min", 0.03),
    "biology_growth_rate_mean_rel_err": ("abs_max", 0.03),
    "biology_growth_rate_ks_stat": ("max", 0.05),
    "biology_path_length_inflation": ("max", 0.05),
}

BENCHMARK_REFERENCE_PATHS = {
    "mtrack": REPO_ROOT / "examples" / "benchmark_results.csv",
    "product": (
        REPO_ROOT
        / "examples"
        / "product_benchmark"
        / "benchmark_results_product.csv"
    ),
    "baseline": REPO_ROOT / "examples" / "benchmark_results_baseline.csv",
}

BENCHMARK_SNAPSHOT_OUTPUTS = {
    "mtrack": (REPO_ROOT / "examples", ""),
    "product": (REPO_ROOT / "examples" / "product_benchmark", "product"),
    "baseline": (REPO_ROOT / "examples", "baseline"),
}


def resolve_benchmark_destination(
    *,
    pipeline: str,
    out: Path | None,
    tag: str,
    update_snapshot: bool,
) -> tuple[Path, str]:
    """Resolve a safe output directory/tag pair for one benchmark run.

    Canonical tracked snapshots are a separate, explicit operation. This keeps
    the contributor smoke command from dirtying the checkout and prevents an
    explicit ``--out examples`` from bypassing that protection.
    """
    if update_snapshot:
        if pipeline not in BENCHMARK_SNAPSHOT_OUTPUTS:
            raise ValueError(
                "--update-snapshot requires an explicit --pipeline of "
                "mtrack, product, or baseline"
            )
        if out is not None:
            raise ValueError("--update-snapshot cannot be combined with --out")
        snapshot_out, snapshot_tag = BENCHMARK_SNAPSHOT_OUTPUTS[pipeline]
        if tag and tag != snapshot_tag:
            raise ValueError(
                f"--update-snapshot for {pipeline} uses tag "
                f"{snapshot_tag!r}, not {tag!r}"
            )
        return snapshot_out, snapshot_tag

    destination = (
        Path(out)
        if out is not None
        else REPO_ROOT / "out" / f"benchmark_{pipeline}"
    )
    candidate = destination / f"benchmark_results{'_' + tag if tag else ''}.csv"
    canonical = {path.resolve() for path in BENCHMARK_REFERENCE_PATHS.values()}
    if candidate.resolve() in canonical:
        raise ValueError(
            f"refusing to overwrite tracked benchmark snapshot {candidate}; "
            "use --update-snapshot with its explicit --pipeline"
        )
    return destination, tag


def _load_product_pipeline():
    """Return the shipped one-call workflow without copying any of its policy."""
    from mtrack.cli import track  # noqa: PLC0415 - opt-in, deliberately lazy

    return track, PRODUCT_PIPELINE_LABEL


def _gate_profile(label: str) -> str:
    if label == PRODUCT_PIPELINE_LABEL:
        return "product"
    if label in ("mtrack", "baseline"):
        return label
    raise ValueError(f"no benchmark gate profile for pipeline label {label!r}")


def evaluate_benchmark_gate(
    current: pd.DataFrame,
    reference: pd.DataFrame,
    *,
    profile: str,
) -> list[str]:
    """Return human-readable release-gate failures.

    The comparison is keyed by preset, never row order.  Every reference preset
    must be present and no unreviewed preset may silently replace one.  Counts
    that define the truth population are exact; scientific quality metrics get
    the small, declared tolerances above.
    """
    if profile not in BENCHMARK_ABSOLUTE_GATES:
        return [f"unknown benchmark gate profile {profile!r}"]
    non_scientific = {"sim_seconds", "track_seconds"}
    current_columns = set(current.columns) - non_scientific
    reference_columns = set(reference.columns) - non_scientific
    if current_columns != reference_columns:
        added = sorted(current_columns - reference_columns)
        removed = sorted(reference_columns - current_columns)
        details = []
        if added:
            details.append("added: " + ", ".join(added))
        if removed:
            details.append("removed: " + ", ".join(removed))
        return [
            "benchmark scientific/provenance column schema changed ("
            + "; ".join(details)
            + "); review it and refresh the canonical snapshot"
        ]
    required = {"preset", "error", "dynamics"}
    missing_columns = sorted(required - set(current.columns))
    if missing_columns:
        return [f"current results missing columns: {', '.join(missing_columns)}"]
    missing_reference_columns = sorted(required - set(reference.columns))
    if missing_reference_columns:
        return [
            "reference results missing columns: "
            + ", ".join(missing_reference_columns)
        ]

    failures: list[str] = []
    current_presets = set(current["preset"].astype(str))
    reference_presets = set(reference["preset"].astype(str))
    if current_presets != reference_presets:
        missing = sorted(reference_presets - current_presets)
        extra = sorted(current_presets - reference_presets)
        if missing:
            failures.append(f"missing reference presets: {', '.join(missing)}")
        if extra:
            failures.append(f"unreviewed extra presets: {', '.join(extra)}")
        return failures

    cur = current.set_index("preset", drop=False)
    ref = reference.set_index("preset", drop=False)
    exact_columns = ("n_frames", "counts_n_gt_points", "counts_n_gt_tracks")
    absolute = BENCHMARK_ABSOLUTE_GATES[profile]

    def number(row: pd.Series, column: str, where: str) -> float | None:
        if column not in row:
            failures.append(f"{where}: missing {column}")
            return None
        try:
            value = float(row[column])
        except (TypeError, ValueError):
            failures.append(f"{where}: {column} is not numeric")
            return None
        if not np.isfinite(value):
            failures.append(f"{where}: {column} is not finite")
            return None
        return value

    for preset in sorted(reference_presets):
        c = cur.loc[preset]
        r = ref.loc[preset]
        if isinstance(c, pd.DataFrame) or isinstance(r, pd.DataFrame):
            failures.append(f"{preset}: duplicate preset row")
            continue
        error = c.get("error")
        if pd.notna(error) and str(error).strip():
            failures.append(f"{preset}: pipeline error: {error}")
        if str(c.get("dynamics")) != "ok":
            failures.append(
                f"{preset}: dynamics status is {c.get('dynamics')!r}, expected 'ok'"
            )
        if str(c.get("biology_growth_rate_source", "")) != "segments":
            failures.append(
                f"{preset}: biology_growth_rate_source must be 'segments'"
            )

        for column in exact_columns:
            cv = number(c, column, preset)
            rv = number(r, column, f"{preset} reference")
            if cv is not None and rv is not None and cv != rv:
                failures.append(
                    f"{preset}: {column} changed from {rv:g} to {cv:g}; "
                    "review and rebaseline the truth population explicitly"
                )

        for column, (direction, limit) in absolute.items():
            value = number(c, column, preset)
            if value is None:
                continue
            failed = (
                (direction == "min" and value < limit)
                or (direction == "max" and value > limit)
                or (direction == "abs_max" and abs(value) > limit)
            )
            if failed:
                comparator = {"min": ">=", "max": "<=", "abs_max": "abs <="}[direction]
                failures.append(
                    f"{preset}: {column}={value:.6g} fails absolute "
                    f"{comparator} {limit:g}"
                )

        for column, (direction, tolerance) in BENCHMARK_SNAPSHOT_TOLERANCES.items():
            cv = number(c, column, preset)
            rv = number(r, column, f"{preset} reference")
            if cv is None or rv is None:
                continue
            failed = (
                (direction == "min" and cv < rv - tolerance)
                or (direction == "max" and cv > rv + tolerance)
                or (
                    direction == "abs_max"
                    and abs(cv) > abs(rv) + tolerance
                )
            )
            if failed:
                failures.append(
                    f"{preset}: {column} regressed from {rv:.6g} to "
                    f"{cv:.6g} (tolerance {tolerance:g}, {direction})"
                )
    return failures


#: Presets in the order they should be read: easiest first, so a regression in
#: the easy case is the first thing you see.
PRESET_ORDER = ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr")

#: Columns printed in the terminal table, with their headings.
TABLE_COLUMNS = (
    ("preset", "preset", "{:<16s}"),
    ("counts_n_gt_points", "gt pts", "{:>7.0f}"),
    ("detection_precision", "prec", "{:>6.3f}"),
    ("detection_recall", "recall", "{:>6.3f}"),
    ("detection_f1", "F1", "{:>6.3f}"),
    ("detection_rmse_nm", "RMSE nm", "{:>8.1f}"),
    ("tracking_mota", "MOTA", "{:>7.3f}"),
    ("tracking_idf1", "IDF1", "{:>6.3f}"),
    ("tracking_id_switches", "IDSW", "{:>5.0f}"),
    ("tracking_track_purity", "purity", "{:>6.3f}"),
    ("biology_growth_rate_mean_rel_err", "d_growth", "{:>+8.1%}"),
    ("biology_growth_termination_rel_err", "d_fterm", "{:>+8.1%}"),
)


def add_segments(result, quiet: bool = False) -> str:
    """Run ``mtrack.dynamics`` on a result, in place, if it is available.

    Imported lazily and guarded, like everything else that reaches outside this
    file: ``dynamics.py`` is owned by another author. When it works, the biology
    metrics score the real product path — a growth-rate distribution read off a
    segmented track — instead of ``validate``'s coordinate-derived fallback.
    Returns a short status string for the results table.
    """
    if result is None or result.points.empty:
        return "no_points"
    try:
        from mtrack import dynamics  # noqa: PLC0415

        segs = dynamics.segment_tracks(result.points, result.calib, comet_mode=True)
        if segs is None or len(segs) == 0:
            return "empty"
        result.segments = segs
        return "ok"
    except Exception as exc:  # noqa: BLE001
        if not quiet:
            print(f"     (dynamics unavailable: {type(exc).__name__}: {exc})")
        return f"failed:{type(exc).__name__}"


def keep_product_segments(result, with_dynamics: bool = True) -> str:
    """Score the segments ``mtrack.cli.track`` produced, not a harness re-run.

    The product path must score what a default CLI or connector call reports.
    ``track()`` segments with the linker's own gap limit and the calibration it
    resolved; re-segmenting here with :func:`add_segments` would apply
    ``segment_tracks``'s defaults instead (``max_internal_gap_frames=3`` where
    the product uses 2). With ``with_dynamics=False`` the segments are dropped,
    so the biology is scored from coordinates, as ``--no-dynamics`` promises.
    """
    if result is None or result.points.empty:
        return "no_points"
    if not with_dynamics:
        result.segments = result.segments.iloc[0:0]
        # The scorer treats "completed_no_segments" as an evaluated, empty
        # growth sample. Dropping the table here is a harness choice, not a
        # segmentation outcome, so say so before scoring.
        contract = result.params.get("measurement_contract")
        if isinstance(contract, dict):
            contract["dynamics_status"] = "disabled"
        return "skipped"
    status = (result.params.get("measurement_contract") or {}).get(
        "dynamics_status"
    )
    return {"measured": "ok", "completed_no_segments": "empty"}.get(
        status, f"product:{status}"
    )


def run_presets(
    pipeline, label: str, presets=PRESET_ORDER, quick: bool = False,
    match_radius_px: float = 3.0, pipeline_params: dict | None = None,
    with_dynamics: bool = True,
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Simulate, track and score every preset. Returns (summary, per-frame)."""
    rows: list[dict] = []
    frames: dict[str, pd.DataFrame] = {}
    params = dict(pipeline_params or {})

    for name in presets:
        overrides = {"n_frames": 30} if quick else {}
        t0 = time.time()
        movie, gt = synth.simulate_preset(name, **overrides)
        t_sim = time.time() - t0

        t0 = time.time()
        seg_status = "skipped"
        try:
            result = pipeline(movie, **params)
            if label == PRODUCT_PIPELINE_LABEL:
                seg_status = keep_product_segments(result, with_dynamics)
            elif with_dynamics:
                seg_status = add_segments(result)
            t_track = time.time() - t0
            metrics = validate.score(result, gt, match_radius_px=match_radius_px)
            frames[name] = validate.score_frames(
                result, gt, match_radius_px=match_radius_px
            )
            err = None
        except Exception as exc:  # noqa: BLE001 - a benchmark must survive one bad cell
            t_track = time.time() - t0
            metrics, err = {}, f"{type(exc).__name__}: {exc}"
            print(f"  !! {name}: {err}", file=sys.stderr)

        row = {
            "preset": name,
            "pipeline": label,
            "note": synth.PRESET_NOTES.get(name, ""),
            "n_frames": movie.n_frames,
            "height_px": movie.shape_yx[0],
            "width_px": movie.shape_yx[1],
            "snr_requested": synth.PRESETS[name].snr,
            "sim_seconds": round(t_sim, 3),
            "track_seconds": round(t_track, 3),
            "dynamics": seg_status,
            "error": err,
        }
        row.update(validate.flatten(metrics))
        rows.append(row)
        if err is None:
            d, t = metrics["detection"], metrics["tracking"]
            print(
                f"  {name:<16s} F1 {d['f1']:.3f}  MOTA {t['mota']:+.3f}  "
                f"IDF1 {t['idf1']:.3f}  RMSE {d['rmse_nm']:.0f} nm  "
                f"({t_sim:.1f}s sim, {t_track:.1f}s track)"
            )
    return pd.DataFrame(rows), frames


def print_table(df: pd.DataFrame) -> None:
    cols = [(k, h, f) for k, h, f in TABLE_COLUMNS if k in df.columns]
    head = "  ".join(
        h.rjust(len(f.format(0 if "s" not in f else "").strip()) or len(h))
        if "s" not in f else h.ljust(16)
        for _k, h, f in cols
    )
    print("\n" + head)
    print("-" * len(head))
    for _i, r in df.iterrows():
        cells = []
        for k, _h, fmt in cols:
            v = r.get(k)
            if v is None or (isinstance(v, float) and not np.isfinite(v)):
                cells.append("     n/a" if "s" not in fmt else "n/a".ljust(16))
            else:
                cells.append(fmt.format(v))
        print("  ".join(cells))
    print()


def make_summary_figure(
    df: pd.DataFrame, frames: dict[str, pd.DataFrame], out: Path, label: str,
    tag: str = "",
) -> Path:
    ok = df[df["error"].isna()].copy()
    fig, axes = plt.subplots(2, 2, figsize=(13, 9))
    fig.suptitle(
        f"mtrack benchmark — pipeline: {label}", fontsize=14, fontweight="bold"
    )
    x = np.arange(len(ok))
    names = ok["preset"].tolist()

    # 1. Detection quality.
    ax = axes[0, 0]
    for key, lab, c in (
        ("detection_precision", "precision", "#2b6cb0"),
        ("detection_recall", "recall", "#c05621"),
        ("detection_f1", "F1", "#276749"),
    ):
        if key in ok:
            ax.plot(x, ok[key], "o-", label=lab, color=c)
    ax.set_xticks(x)
    ax.set_xticklabels(names, rotation=30, ha="right", fontsize=8)
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("fraction")
    ax.set_title("Detection")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)

    # 2. Tracking quality and localisation error.
    ax = axes[0, 1]
    for key, lab, c in (
        ("tracking_mota", "MOTA", "#2b6cb0"),
        ("tracking_idf1", "IDF1", "#c05621"),
        ("tracking_track_purity", "track purity", "#805ad5"),
    ):
        if key in ok:
            ax.plot(x, ok[key], "o-", label=lab, color=c)
    ax.axhline(0.0, color="k", lw=0.8, ls=":")
    ax.set_xticks(x)
    ax.set_xticklabels(names, rotation=30, ha="right", fontsize=8)
    ax.set_ylabel("score (MOTA is unbounded below)")
    ax.set_title("Tracking")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, loc="lower left")
    if "detection_rmse_nm" in ok:
        ax2 = ax.twinx()
        ax2.bar(x, ok["detection_rmse_nm"], alpha=0.15, color="#276749")
        ax2.set_ylabel("localisation RMSE (nm)", color="#276749")

    # 3. Biology: the numbers that would go in a paper.
    ax = axes[1, 0]
    w = 0.38
    have = []
    if "biology_growth_rate_est_mean" in ok:
        ax.bar(x - w / 2, ok["biology_growth_rate_est_mean"], w,
               label="estimated", color="#c05621")
        have.append(1)
    if "biology_growth_rate_true_mean" in ok:
        ax.bar(x + w / 2, ok["biology_growth_rate_true_mean"], w,
               label="true", color="#2b6cb0")
        have.append(1)
    ax.set_xticks(x)
    ax.set_xticklabels(names, rotation=30, ha="right", fontsize=8)
    ax.set_ylabel("growth rate (µm/min)")
    ax.set_title("Biology: growth rate, estimated vs true")
    ax.grid(alpha=0.3, axis="y")
    if have:
        ax.legend(fontsize=8)
    if "biology_growth_rate_ks_stat" in ok:
        for xi, ks in zip(x, ok["biology_growth_rate_ks_stat"]):
            if np.isfinite(ks):
                ax.annotate(f"KS {ks:.2f}", (xi, 0.5), ha="center", fontsize=7,
                            color="#444444")

    # 4. Recall against time: the only way to see bleaching for what it is.
    ax = axes[1, 1]
    for name in names:
        f = frames.get(name)
        if f is None or f.empty:
            continue
        r = f["recall"].rolling(7, min_periods=1, center=True).mean()
        ax.plot(f["frame"], r, lw=1.4, label=name)
    ax.set_xlabel("frame")
    ax.set_ylabel("recall (7-frame rolling mean)")
    ax.set_ylim(-0.02, 1.05)
    ax.set_title("Recall over time")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7, ncol=2)

    fig.tight_layout(rect=(0, 0, 1, 0.96))
    path = out / f"benchmark_summary{tag}.png"
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


#: Colour per dynamic-instability state, used across every figure here.
STATE_COLOURS = {"growth": "#276749", "pause": "#b7791f", "shrink": "#9b2c2c"}


def _plot_length_traces(ax, gt, n_mts: int = 5, swap_axes: bool = False) -> None:
    """Draw the true length-versus-time sawtooth for the first ``n_mts``.

    Growth limbs are drawn thick because they are the only part a comet tracker
    can see; pause and shrink limbs are drawn thin, so the figure makes the
    method's blind spot visible rather than describing it in a caption.
    """
    dt = gt.calib.frame_interval_s
    ids = sorted(gt.segments["track_id"].unique())[:n_mts]
    seen: set[str] = set()
    for mt_id in ids:
        segs = gt.segments[gt.segments["track_id"] == mt_id].sort_values("t0_s")
        for s in segs.itertuples():
            kind = str(s.kind)
            t = [s.t0_s / dt, s.t1_s / dt]
            ln = [float(s.start_length_um), float(s.end_length_um)]
            lab = kind if kind not in seen else None
            seen.add(kind)
            a, b = (ln, t) if swap_axes else (t, ln)
            ax.plot(a, b, "-", color=STATE_COLOURS[kind],
                    lw=2.4 if kind == "growth" else 1.0,
                    alpha=1.0 if kind == "growth" else 0.6, label=lab)
    ax.grid(alpha=0.3)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(handles, labels, fontsize=7, title="true state",
                  title_fontsize=7, loc="upper left")


def make_example_figures(out: Path) -> list[Path]:
    """Render the two figures a human should look at before trusting any number.

    ``synthetic_frame.png``     what the simulated data actually looks like, with
                                the ground truth drawn on top, at three SNRs, plus
                                the comet's intensity profile along its own axis.
    ``synthetic_kymograph.png`` intensity along each microtubule's path versus
                                time. Growth is a sloping streak; catastrophe
                                ends it; shrinkage is *blank*. This is the figure
                                that shows why a comet tracker cannot measure
                                depolymerisation.
    """
    written: list[Path] = []

    # ---------------------------------------------------------------- frames
    p = synth.preset_params("realistic_tirf")
    p.n_frames, p.n_microtubules, p.seed = 40, 18, 11
    movie, gt, clean = synth.simulate_with_clean(p)
    frame = movie.n_frames // 2
    pts = gt.points[gt.points["frame"] == frame]

    fig = plt.figure(figsize=(13.5, 9))
    gs = fig.add_gridspec(2, 3, height_ratios=[1.0, 0.85])
    fig.suptitle(
        "mtrack.synth — simulated EB-comet TIRF data with ground truth",
        fontsize=14, fontweight="bold",
    )

    def _show(ax, img, title, gtpts=None):
        lo, hi = np.percentile(img, (1.0, 99.8))
        ax.imshow(img, cmap="gray", vmin=lo, vmax=hi, interpolation="nearest")
        if gtpts is not None:
            ax.plot(gtpts["x_px"], gtpts["y_px"], "o", mfc="none", mec="#38bdf8",
                    ms=13, mew=1.3, label="ground-truth comet")
            ax.legend(fontsize=7, loc="upper right", framealpha=0.85)
        ax.set_title(title, fontsize=10)
        ax.set_xticks([])
        ax.set_yticks([])

    _show(fig.add_subplot(gs[0, 0]), clean[frame],
          f"noise-free photons (frame {frame})\n"
          f"{len(pts)} growing comets of {p.n_microtubules} microtubules", pts)
    _show(fig.add_subplot(gs[0, 1]), movie.frames[frame],
          f"as acquired: Poisson + read noise + offset\nSNR = {p.snr:g}", pts)

    lo_p = synth.preset_params("low_snr")
    lo_p.n_frames, lo_p.n_microtubules, lo_p.seed = 40, 18, 11
    lo_mv, lo_gt = synth.simulate(lo_p)
    _show(fig.add_subplot(gs[0, 2]), lo_mv.frames[frame],
          f"the 'low_snr' preset\nSNR = {lo_p.snr:g}",
          lo_gt.points[lo_gt.points["frame"] == frame])

    # Zoom on the longest comet in this frame, with all three GT conventions.
    ax = fig.add_subplot(gs[1, 0])
    if not pts.empty:
        r = pts.loc[pts["length_um"].idxmax()]
        cy, cx = int(round(r["y_px"])), int(round(r["x_px"]))
        h, w = movie.shape_yx
        y0, y1 = max(0, cy - 16), min(h, cy + 17)
        x0, x1 = max(0, cx - 16), min(w, cx + 17)
        sub = movie.frames[frame, y0:y1, x0:x1]
        lo, hi = np.percentile(sub, (1, 99.8))
        ax.imshow(sub, cmap="gray", vmin=lo, vmax=hi, interpolation="nearest",
                  extent=(x0 - 0.5, x1 - 0.5, y1 - 0.5, y0 - 0.5))
        for key, lab, c, mk in (
            ("tip", "true plus end", "#f87171", "^"),
            ("peak", "profile peak = y_px/x_px", "#38bdf8", "o"),
            ("centroid", "whole-comet centroid", "#fbbf24", "s"),
        ):
            ax.plot(r[f"{key}_x_px"], r[f"{key}_y_px"], mk, mfc="none", mec=c,
                    ms=11, mew=1.8, label=lab)
        ax.legend(fontsize=7, loc="lower left", framealpha=0.85)
        ax.set_title(
            f"one comet, {r['length_um']:.1f} µm polymer\n"
            f"comet decay length {p.comet_length_um} µm, "
            f"PSF sigma {p.resolved_psf_sigma_px():.2f} px",
            fontsize=10,
        )
        ax.set_xticks([])
        ax.set_yticks([])

    # Intensity profile along the comet axis: exponential decay behind a step.
    ax = fig.add_subplot(gs[1, 1])
    if not pts.empty:
        px = gt.calib.pixel_size_um
        n = 120
        d_um = np.linspace(-1.0, 4.0, n)  # positive = behind the tip
        ty, tx = float(r["tip_y_px"]), float(r["tip_x_px"])
        sy, sx = float(r["centroid_y_px"]), float(r["centroid_x_px"])
        norm = math.hypot(ty - sy, tx - sx) or 1.0
        uy, ux = (ty - sy) / norm, (tx - sx) / norm  # unit vector toward the tip
        ys = ty - uy * d_um / px
        xs = tx - ux * d_um / px
        from scipy import ndimage as _nd

        prof_clean = _nd.map_coordinates(clean[frame], np.vstack([ys, xs]), order=1)
        prof_noisy = _nd.map_coordinates(
            movie.frames[frame], np.vstack([ys, xs]), order=1
        )
        bgp = p.background_photons
        ax.plot(d_um, prof_noisy - p.offset_adu - bgp, color="#94a3b8", lw=1.0,
                label="as acquired")
        ax.plot(d_um, prof_clean - bgp, color="#2b6cb0", lw=2.0, label="noise-free")
        ax.plot(d_um, (prof_clean - bgp).max() * np.exp(-np.clip(d_um, 0, None)
                                                        / p.comet_length_um),
                "--", color="#c05621", lw=1.4,
                label=f"exp(-d / {p.comet_length_um} µm)")
        ax.axvline(0.0, color="#f87171", lw=1.2, label="plus end")
        ax.set_xlabel("distance behind the plus end (µm)")
        ax.set_ylabel("signal above background (photons)")
        ax.set_title("Comet profile along the lattice", fontsize=10)
        ax.grid(alpha=0.3)
        ax.legend(fontsize=7)

    # Ground-truth length traces, coloured by state: the sawtooth of dynamic
    # instability, with the observable up-strokes drawn heavily.
    ax = fig.add_subplot(gs[1, 2])
    _plot_length_traces(ax, gt, n_mts=5)
    ax.set_xlabel("frame")
    ax.set_ylabel("polymer length (µm)")
    ax.set_title("Ground truth: length vs time\n"
                 "only the growth limbs are ever visible", fontsize=10)

    fig.tight_layout(rect=(0, 0, 1, 0.95))
    path = out / "synthetic_frame.png"
    fig.savefig(path, dpi=130)
    plt.close(fig)
    written.append(path)

    # ------------------------------------------------------------ kymographs
    kp = synth.preset_params("realistic_tirf")
    kp.n_frames, kp.n_microtubules = 140, 8
    kp.curvature_rad_per_um = 0.0  # the kymograph line is a chord; keep it exact
    kp.drift_px_per_frame = (0.0, 0.0)
    kp.catastrophe_freq_per_min, kp.rescue_freq_per_min = 1.5, 1.5
    kp.max_length_um, kp.snr, kp.seed = 9.0, 10.0, 21
    kmv, kgt = synth.simulate(kp)

    ids = [
        i for i in sorted(kgt.points["mt_id"].unique())
        if kgt.points[kgt.points["mt_id"] == i]["track_id"].nunique() >= 2
    ][:4] or sorted(kgt.points["mt_id"].unique())[:4]

    fig, axes = plt.subplots(2, len(ids), figsize=(3.4 * len(ids), 8.2),
                             squeeze=False)
    fig.suptitle(
        "mtrack.synth — kymographs: the comet exists during growth and only "
        "during growth", fontsize=13, fontweight="bold",
    )
    dt = kgt.calib.frame_interval_s
    for col, mt_id in enumerate(ids):
        kym, span = synth.kymograph(kmv, kgt, int(mt_id), n_samples=180)
        ax = axes[0][col]
        lo, hi = np.percentile(kym, (2, 99.7))
        ax.imshow(kym, cmap="magma", vmin=lo, vmax=hi, aspect="auto",
                  origin="lower", extent=(0.0, span, 0.0, kmv.n_frames))
        ax.set_xlabel("distance from seed (µm)")
        if col == 0:
            ax.set_ylabel("frame")
        ax.set_title(f"microtubule {mt_id}", fontsize=10)

        # Same microtubule's true length trajectory, on the same time axis and
        # the same distance axis, so the panels line up with the kymograph above.
        ax = axes[1][col]
        one = kgt.segments[kgt.segments["track_id"] == mt_id].sort_values("t0_s")
        seen: set[str] = set()
        for s in one.itertuples():
            kind = str(s.kind)
            lab = kind if (col == 0 and kind not in seen) else None
            seen.add(kind)
            ax.plot([float(s.start_length_um), float(s.end_length_um)],
                    [s.t0_s / dt, s.t1_s / dt], "-", color=STATE_COLOURS[kind],
                    lw=2.6 if kind == "growth" else 1.1,
                    alpha=1.0 if kind == "growth" else 0.6, label=lab)
        ax.set_xlim(0.0, span)
        ax.set_ylim(0.0, kmv.n_frames)
        ax.set_xlabel("polymer length (µm)")
        if col == 0:
            ax.set_ylabel("frame")
            ax.legend(fontsize=7, loc="lower right", title="true state",
                      title_fontsize=7)
        ax.set_title("ground-truth length (thick = visible)", fontsize=10)
        ax.grid(alpha=0.25)

    fig.tight_layout(rect=(0, 0, 1, 0.95))
    path = out / "synthetic_kymograph.png"
    fig.savefig(path, dpi=130)
    plt.close(fig)
    written.append(path)
    return written


DEFAULT_SWEEP = {
    "threshold_sigma": [2.5, 3.0, 4.0, 5.0, 6.0],
    "max_link_px": [4.0, 6.0, 8.0, 12.0],
}


def run_sweep(pipeline, out: Path, preset: str, seeds, quick: bool,
              tag: str = "") -> Path | None:
    """Sweep the baseline's two parameters and record the best cell by F1."""
    grid = DEFAULT_SWEEP if pipeline is validate.baseline_pipeline else {}
    if not grid:
        print("  (sweep grid is defined for the baseline pipeline only; skipping)")
        return None
    df = validate.sweep(
        grid, preset=preset, pipeline=pipeline, seeds=seeds,
        sim_overrides={"n_frames": 30} if quick else None,
    )
    df.to_csv(out / f"benchmark_sweep{tag}.csv", index=False)

    agg = (
        df.groupby(["threshold_sigma", "max_link_px"], as_index=False)
        .agg(f1=("detection_f1", "mean"), mota=("tracking_mota", "mean"),
             idf1=("tracking_idf1", "mean"),
             growth_err=("biology_growth_rate_mean_rel_err", "mean"))
    )
    best = agg.loc[agg["f1"].idxmax()]
    print(
        f"\n  best by mean F1: threshold_sigma={best['threshold_sigma']}, "
        f"max_link_px={best['max_link_px']} -> F1 {best['f1']:.3f}, "
        f"MOTA {best['mota']:+.3f}, IDF1 {best['idf1']:.3f}"
    )

    fig, axes = plt.subplots(1, 3, figsize=(15, 4.2))
    for ax, key, title in zip(
        axes, ("f1", "mota", "idf1"),
        ("detection F1", "MOTA", "IDF1"),
    ):
        piv = agg.pivot(index="threshold_sigma", columns="max_link_px", values=key)
        im = ax.imshow(piv.to_numpy(), aspect="auto", origin="lower", cmap="viridis")
        ax.set_xticks(range(len(piv.columns)))
        ax.set_xticklabels([f"{c:g}" for c in piv.columns])
        ax.set_yticks(range(len(piv.index)))
        ax.set_yticklabels([f"{i:g}" for i in piv.index])
        ax.set_xlabel("max_link_px")
        ax.set_ylabel("threshold_sigma")
        ax.set_title(f"{title} — preset '{preset}'")
        for iy in range(piv.shape[0]):
            for ix in range(piv.shape[1]):
                v = piv.to_numpy()[iy, ix]
                if np.isfinite(v):
                    ax.text(ix, iy, f"{v:.2f}", ha="center", va="center",
                            fontsize=7, color="w")
        fig.colorbar(im, ax=ax, fraction=0.046)
    fig.tight_layout()
    path = out / f"benchmark_sweep{tag}.png"
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pipeline", default="auto",
                    choices=("auto", "mtrack", "product", "baseline"))
    ap.add_argument(
        "--out",
        type=Path,
        help=(
            "output directory (default: out/benchmark_<pipeline>; tracked "
            "references require --update-snapshot)"
        ),
    )
    ap.add_argument("--presets", nargs="*", default=list(PRESET_ORDER))
    ap.add_argument("--quick", action="store_true",
                    help="30 frames per preset, for a fast smoke run")
    ap.add_argument("--match-radius-px", type=float, default=3.0)
    ap.add_argument("--sweep", action="store_true",
                    help="also sweep detection threshold x linking distance")
    ap.add_argument("--sweep-preset", default="realistic_tirf")
    ap.add_argument("--sweep-seeds", type=int, nargs="*", default=[0, 1])
    ap.add_argument("--param", action="append", default=[], metavar="K=V",
                    help="pipeline keyword argument, e.g. --param threshold_sigma=4")
    ap.add_argument("--no-dynamics", action="store_true",
                    help="skip mtrack.dynamics segmentation; score the biology "
                         "from raw coordinates instead")
    ap.add_argument("--tag", default="",
                    help="suffix for output filenames, e.g. --tag baseline")
    ap.add_argument("--examples", action="store_true",
                    help="also write the simulator illustration figures")
    ap.add_argument("--examples-only", action="store_true",
                    help="write only the illustration figures and stop")
    ap.add_argument(
        "--gate",
        action="store_true",
        help=(
            "enforce absolute scientific floors and compare every preset with "
            "the checked-in reference; exits non-zero on regression"
        ),
    )
    ap.add_argument(
        "--gate-reference",
        type=Path,
        help="override the checked-in CSV used by --gate",
    )
    ap.add_argument(
        "--update-snapshot",
        action="store_true",
        help=(
            "replace the tracked CSV/PNG reference for an explicit pipeline; "
            "rejects noncanonical analysis options"
        ),
    )
    args = ap.parse_args(argv)
    if args.examples_only and args.gate:
        ap.error("--gate cannot be combined with --examples-only")
    if args.update_snapshot:
        if args.gate:
            ap.error("--update-snapshot cannot be combined with --gate")
        if args.quick:
            ap.error("--update-snapshot cannot be combined with --quick")
        if args.presets != list(PRESET_ORDER):
            ap.error("--update-snapshot requires the canonical preset list")
        if args.param:
            ap.error("--update-snapshot cannot be combined with --param")
        if args.no_dynamics:
            ap.error("--update-snapshot cannot be combined with --no-dynamics")
        if args.match_radius_px != 3.0:
            ap.error("--update-snapshot requires --match-radius-px 3.0")
        if args.examples or args.examples_only:
            ap.error("--update-snapshot cannot be combined with example rendering")
        if args.sweep and args.pipeline != "baseline":
            ap.error("only the baseline canonical snapshot includes --sweep")
        if args.sweep_preset != "realistic_tirf":
            ap.error("--update-snapshot requires --sweep-preset realistic_tirf")
        if args.sweep_seeds != [0, 1]:
            ap.error("--update-snapshot requires --sweep-seeds 0 1")
        if args.gate_reference is not None:
            ap.error("--update-snapshot cannot be combined with --gate-reference")

    try:
        out, resolved_tag = resolve_benchmark_destination(
            pipeline=args.pipeline,
            out=args.out,
            tag=args.tag,
            update_snapshot=args.update_snapshot,
        )
    except ValueError as exc:
        ap.error(str(exc))
    args.tag = resolved_tag
    if args.update_snapshot and args.pipeline == "baseline":
        args.sweep = True
    out.mkdir(parents=True, exist_ok=True)

    if args.examples or args.examples_only:
        print("writing simulator illustration figures")
        for pth in make_example_figures(out):
            print(f"wrote {pth}")
        if args.examples_only:
            return 0

    if args.pipeline == "product":
        pipeline, label = _load_product_pipeline()
    else:
        pipeline, label = validate.load_pipeline(args.pipeline)
    print(f"pipeline: {label}")
    if label == "baseline":
        if args.pipeline == "auto":
            print("  NOTE: mtrack.detect / mtrack.link were not usable, so these")
            print("        are BASELINE numbers, not the real tracker's.")
        print("        validate.baseline_pipeline is a difference-of-Gaussians")
        print("        detector plus nearest-neighbour linking: the floor the")
        print("        real tracker has to beat, not the product.")

    # Load the reference before writing any output.  This makes it impossible
    # for ``--out`` to point at the canonical snapshot and self-bless the new
    # results by overwriting the reference before comparison.
    gate_failures: list[str] = []
    gate_profile = ""
    gate_reference_path: Path | None = None
    gate_reference: pd.DataFrame | None = None
    if args.gate:
        if args.quick:
            gate_failures.append(
                "--quick changes the truth population and cannot be used for "
                "the release benchmark gate"
            )
        try:
            gate_profile = _gate_profile(label)
        except ValueError as exc:
            gate_failures.append(str(exc))
        gate_reference_path = (
            Path(args.gate_reference)
            if args.gate_reference is not None
            else BENCHMARK_REFERENCE_PATHS.get(gate_profile)
        )
        if gate_reference_path is None:
            gate_failures.append(
                f"no reference path for profile {gate_profile!r}"
            )
        elif not gate_reference_path.is_file():
            gate_failures.append(
                f"benchmark reference does not exist: {gate_reference_path}"
            )
        elif not gate_failures:
            gate_reference = pd.read_csv(gate_reference_path)

    params: dict[str, object] = {}
    for kv in args.param:
        k, _, v = kv.partition("=")
        try:
            params[k] = json.loads(v)
        except json.JSONDecodeError:
            params[k] = v

    print(f"\nrunning {len(args.presets)} presets"
          f"{' (quick: 30 frames each)' if args.quick else ''}")
    df, frames = run_presets(
        pipeline, label, args.presets, quick=args.quick,
        match_radius_px=args.match_radius_px, pipeline_params=params,
        with_dynamics=not args.no_dynamics,
    )

    tag = f"_{args.tag}" if args.tag else ""
    csv = out / f"benchmark_results{tag}.csv"
    df.to_csv(csv, index=False)
    print_table(df)
    fig = make_summary_figure(df, frames, out, label, tag)
    print(f"wrote {csv}")
    print(f"wrote {fig}")

    if args.sweep:
        print("\nsweeping parameters")
        sw = run_sweep(pipeline, out, args.sweep_preset, args.sweep_seeds,
                       args.quick, tag)
        if sw:
            print(f"wrote {out / f'benchmark_sweep{tag}.csv'}")
            print(f"wrote {sw}")

    n_failed = int(df["error"].notna().sum())
    if n_failed:
        print(f"\n{n_failed} preset(s) failed; see the 'error' column of {csv}")

    if args.gate:
        if not gate_failures and gate_reference is not None:
            gate_failures.extend(
                evaluate_benchmark_gate(
                    df, gate_reference, profile=gate_profile
                )
            )

        if gate_failures:
            print("\nbenchmark gate: FAIL", file=sys.stderr)
            for failure in gate_failures:
                print(f"  - {failure}", file=sys.stderr)
        else:
            print(
                f"\nbenchmark gate: PASS ({len(df)} presets; "
                f"reference {gate_reference_path})"
            )

    return 1 if n_failed or gate_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

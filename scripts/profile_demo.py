#!/usr/bin/env python3
"""Profile the local-data, result-cache-miss ``mt_demo`` path.

Run from the repository root with the repository interpreter:

    PYTHONPATH=python/src .venv/bin/python scripts/profile_demo.py

The no-argument command runs fresh Python subprocesses for 3, 10, 30, and
60 frames, three times each, followed by one cProfile run at 60 frames.  Output
files live in a temporary directory and are removed when the command exits.
Nothing is installed and the connector's real cache is not read or changed.
"""

from __future__ import annotations

import argparse
import cProfile
import functools
import hashlib
import io as string_io
import json
import math
import os
import pstats
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator


DATASET_ID = "zenodo-4501412-eb3-timelapse"
FRAME_COUNTS = (3, 10, 30, 60)
REPEATS = 3
MAX_LOAD_1M = 12.0
MIN_CPU_TO_WALL = 0.85
LOAD_RECHECK_SECONDS = 15.0
PROFILE_FRAMES = 60
SOURCE_FILES = (
    "python/src/mtrack/cli.py",
    "python/src/mtrack/datasets.py",
    "python/src/mtrack/detect.py",
    "python/src/mtrack/dynamics.py",
    "python/src/mtrack/io.py",
    "python/src/mtrack/link.py",
    "python/src/mtrack/preprocess.py",
    "python/src/mtrack/qc.py",
    "python/src/mtrack/viewer.py",
    "connector/src/server.ts",
)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def expected_interpreter(root: Path) -> Path:
    return (root / ".venv" / "bin" / "python").resolve()


def validate_interpreter(actual: str, expected: Path) -> None:
    if Path(actual).resolve() != expected:
        raise RuntimeError(
            "profile_demo must use the repository interpreter: "
            "PYTHONPATH=python/src .venv/bin/python scripts/profile_demo.py"
        )


def load_average() -> tuple[float, float, float]:
    values = os.getloadavg()
    return float(values[0]), float(values[1]), float(values[2])


def validate_load(value: float) -> None:
    if not math.isfinite(value) or value > MAX_LOAD_1M:
        raise RuntimeError(
            f"1-minute load average {value:.2f} exceeds the {MAX_LOAD_1M:.2f} "
            "measurement ceiling"
        )


def wait_for_acceptable_load() -> tuple[float, float, float]:
    while True:
        values = load_average()
        if values[0] <= MAX_LOAD_1M:
            return values
        print(
            f"WAIT load={values[0]:.2f}/{values[1]:.2f}/{values[2]:.2f}; "
            f"1-minute value is above {MAX_LOAD_1M:.2f}. "
            f"Rechecking in {LOAD_RECHECK_SECONDS:.0f} s.",
            flush=True,
        )
        time.sleep(LOAD_RECHECK_SECONDS)


def source_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for relative in SOURCE_FILES:
        path = root / relative
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def validate_source_fingerprint(before: str, after: str) -> None:
    if before != after:
        raise RuntimeError(
            "profiled source changed during measurement; timings from different "
            "implementations must not be averaged"
        )


def atomic_write_record(path: Path, record: dict[str, Any]) -> None:
    """Serialize then atomically replace the profiling record leaf.

    The fixed ``*-latest.json`` name is convenient for local tooling, but a
    direct ``write_text`` would follow a pre-existing symlink or hardlink in the
    shared temporary directory. Build the complete strict JSON first, then keep
    ownership of a private sibling descriptor through the write.
    """
    rendered = json.dumps(record, indent=1, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw_temporary = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(raw_temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def validate_worker_result(
    result: dict[str, Any],
    *,
    expected_stage: str,
    expected_frames: int,
) -> None:
    if result.get("stage") != expected_stage:
        raise RuntimeError(
            f"worker returned stage={result.get('stage')!r}; "
            f"expected {expected_stage!r}"
        )
    if int(result.get("frames", -1)) != expected_frames:
        raise RuntimeError(
            f"worker returned {result.get('frames')!r} frames; "
            f"expected {expected_frames}"
        )
    wall = float(result.get("worker_wall_s", -1.0))
    cpu = float(result.get("worker_cpu_s", -1.0))
    if not math.isfinite(wall) or wall <= 0.0:
        raise RuntimeError(f"worker returned invalid wall time {wall!r}")
    if not math.isfinite(cpu) or cpu < 0.0:
        raise RuntimeError(f"worker returned invalid CPU time {cpu!r}")
    ratio = cpu / wall
    if ratio < MIN_CPU_TO_WALL:
        raise RuntimeError(
            f"worker CPU/wall ratio {ratio:.3f} is below {MIN_CPU_TO_WALL:.2f}; "
            "the run was descheduled/contended and must be discarded"
        )
    start_load = float(result["load_start"][0])
    end_load = float(result["load_end"][0])
    validate_load(start_load)
    validate_load(end_load)
    if expected_stage == "track":
        output_bytes = result.get("output_bytes") or {}
        if int(output_bytes.get("result", 0)) <= 0:
            raise RuntimeError("track worker did not write a non-empty result document")
        if int(output_bytes.get("bundle", 0)) <= 0:
            raise RuntimeError("track worker did not write a non-empty viewer bundle")


def validate_repeat_consistency(rows: list[dict[str, Any]]) -> None:
    for frames in FRAME_COUNTS:
        selected = [row for row in rows if int(row["frames"]) == frames]
        if len(selected) != REPEATS:
            raise RuntimeError(
                f"{frames}-frame measurement has {len(selected)} accepted repeats; "
                f"expected {REPEATS}"
            )
        signatures = {
            (
                int(row["track"]["n_detections"]),
                int(row["track"]["n_tracks"]),
                int(row["track"]["output_bytes"]["result"]),
                int(row["track"]["output_bytes"]["bundle"]),
            )
            for row in selected
        }
        if len(signatures) != 1:
            raise RuntimeError(
                f"{frames}-frame repeats produced different counts or byte sizes: "
                f"{sorted(signatures)}"
            )


class PhaseRecorder:
    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self.calls: dict[str, int] = {}

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.seconds[name] = self.seconds.get(name, 0.0) + (
                time.perf_counter() - started
            )
            self.calls[name] = self.calls.get(name, 0) + 1

    def wrap(self, target: Any, attribute: str, phase: str) -> None:
        original = getattr(target, attribute)

        @functools.wraps(original)
        def timed(*args: Any, **kwargs: Any) -> Any:
            with self.phase(phase):
                return original(*args, **kwargs)

        setattr(target, attribute, timed)


def install_timers(recorder: PhaseRecorder) -> tuple[Any, Any, Any, Any]:
    from mtrack import cli, datasets, dynamics, io, qc, viewer

    recorder.wrap(datasets, "sha256_file", "dataset_sha256")
    recorder.wrap(io, "sha256_file", "movie_sha256")
    recorder.wrap(io, "_load_tiff", "tiff_decode")

    recorder.wrap(cli, "_preprocess_movie", "preprocess")
    recorder.wrap(cli, "_suggest_params", "suggest_params")
    recorder.wrap(cli, "_detect_spots", "detection")
    recorder.wrap(cli, "_link_detections", "link_core")
    recorder.wrap(cli, "_filter_tracks", "link_filter")
    recorder.wrap(cli, "_track_statistics", "track_statistics")

    recorder.wrap(dynamics, "segment_tracks", "dynamics_segment")
    recorder.wrap(dynamics, "compute_summary", "dynamics_summary")
    recorder.wrap(dynamics, "dynamics_flags", "dynamics_flags")
    recorder.wrap(qc, "assess", "qc")

    recorder.wrap(viewer, "_as_result_doc", "bundle_result_document")
    recorder.wrap(viewer, "encode_movie_with_report", "movie_encode_total")
    recorder.wrap(viewer, "_encode_sheet", "jpeg_encode")
    recorder.wrap(viewer, "_dump_json", "bundle_json_dump")
    return cli, datasets, io, viewer


def cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return float(usage.ru_utime + usage.ru_stime)


def load_registered_movie(
    datasets: Any,
    io_module: Any,
    entry: dict[str, Any],
    data_root: Path,
    frames: int,
) -> Any:
    movie = datasets.load(
        DATASET_ID,
        data_root,
        fetch_if_missing=False,
        frame_range=range(frames),
        quiet=True,
    )
    calibration = entry.get("calibration") or {}
    if (
        isinstance(calibration, dict)
        and calibration.get("source") == "metadata"
        and calibration.get("pixel_size_um") is not None
        and calibration.get("frame_interval_s") is not None
    ):
        spec = entry.get("movie") or {}
        movie = io_module.load_movie(
            movie.meta.path,
            frame_range=range(frames),
            channel=int(spec.get("channel") or 0),
            **({"axes": spec["axes"]} if spec.get("axes") else {}),
        )
        if (
            movie.calib.source != "metadata"
            or float(movie.calib.pixel_size_um)
            != float(calibration["pixel_size_um"])
            or float(movie.calib.frame_interval_s)
            != float(calibration["frame_interval_s"])
        ):
            raise RuntimeError(
                "embedded calibration did not reproduce the dataset registry"
            )
    return movie


def inspect_worker(frames: int, data_root: Path) -> dict[str, Any]:
    recorder = PhaseRecorder()
    _cli, datasets, io_module, _viewer = install_timers(recorder)
    entry = datasets.get_dataset(DATASET_ID)
    artefact = datasets.local_path(DATASET_ID, data_root)

    load_start = load_average()
    wall_started = time.perf_counter()
    cpu_started = cpu_seconds()
    with recorder.phase("inspection_verify"):
        datasets.verify_file(artefact, entry)
    with recorder.phase("inspection_registered_load"):
        movie = load_registered_movie(
            datasets, io_module, entry, data_root, frames
        )
    worker_wall = time.perf_counter() - wall_started
    worker_cpu = cpu_seconds() - cpu_started
    load_end = load_average()

    return {
        "stage": "inspect",
        "frames": int(movie.n_frames),
        "worker_wall_s": worker_wall,
        "worker_cpu_s": worker_cpu,
        "load_start": load_start,
        "load_end": load_end,
        "phases": recorder.seconds,
        "phase_calls": recorder.calls,
    }


def track_worker(
    frames: int,
    data_root: Path,
    output_dir: Path,
    *,
    with_profile: bool,
) -> dict[str, Any]:
    recorder = PhaseRecorder()
    cli, datasets, io_module, viewer = install_timers(recorder)
    entry = datasets.get_dataset(DATASET_ID)
    result_path = output_dir / "demo.mtrack.json"
    bundle_path = output_dir / "demo.viewer.json"

    profile = cProfile.Profile() if with_profile else None
    load_start = load_average()
    wall_started = time.perf_counter()
    cpu_started = cpu_seconds()
    if profile is not None:
        profile.enable()
    try:
        with recorder.phase("tracking_fetch"):
            datasets.fetch(DATASET_ID, data_root, quiet=True)
        with recorder.phase("tracking_registered_load"):
            movie = load_registered_movie(
                datasets, io_module, entry, data_root, frames
            )
        result = cli.track(movie, method="steerable", keep_movie=True)
        result.params["demo"] = {
            "dataset_id": entry["id"],
            "name": entry["name"],
            "doi": entry.get("doi"),
            "licence": entry.get("licence"),
            "licence_tier": entry["licence_tier"],
            "attribution": entry.get("attribution") or entry.get("provenance"),
            "max_frames": frames,
            "analysis_revision": "v1-steerable",
        }
        with recorder.phase("result_serialization"):
            io_module.write_result(result, result_path)
        with recorder.phase("bundle_write_total"):
            viewer.write_bundle(result, bundle_path)
    finally:
        if profile is not None:
            profile.disable()

    worker_wall = time.perf_counter() - wall_started
    worker_cpu = cpu_seconds() - cpu_started
    load_end = load_average()
    profile_text = None
    if profile is not None:
        cumulative_stream = string_io.StringIO()
        pstats.Stats(profile, stream=cumulative_stream).strip_dirs().sort_stats(
            "cumulative"
        ).print_stats(35)
        self_stream = string_io.StringIO()
        pstats.Stats(profile, stream=self_stream).strip_dirs().sort_stats(
            "tottime"
        ).print_stats(35)
        profile_text = (
            "cProfile top 35 by cumulative time\n"
            + cumulative_stream.getvalue()
            + "\ncProfile top 35 by internal time\n"
            + self_stream.getvalue()
        )

    return {
        "stage": "track",
        "frames": int(movie.n_frames),
        "worker_wall_s": worker_wall,
        "worker_cpu_s": worker_cpu,
        "load_start": load_start,
        "load_end": load_end,
        "phases": recorder.seconds,
        "phase_calls": recorder.calls,
        "n_detections": int(len(result.detections)),
        "n_tracks": int(result.n_tracks),
        "output_bytes": {
            "result": result_path.stat().st_size,
            "bundle": bundle_path.stat().st_size,
        },
        "cprofile": profile_text,
    }


def worker_main(args: argparse.Namespace) -> int:
    root = repo_root()
    validate_interpreter(sys.executable, expected_interpreter(root))
    data_root = root / "data"
    if args.stage == "inspect":
        result = inspect_worker(args.frames, data_root)
    else:
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        result = track_worker(
            args.frames,
            data_root,
            output_dir,
            with_profile=bool(args.profile),
        )
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return 0


def run_subprocess(
    *,
    stage: str,
    frames: int,
    output_dir: Path,
    with_profile: bool = False,
) -> tuple[dict[str, Any], float]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--stage",
        stage,
        "--frames",
        str(frames),
        "--output-dir",
        str(output_dir),
    ]
    if with_profile:
        command.append("--profile")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(repo_root() / "python" / "src")
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=repo_root(),
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    process_wall = time.perf_counter() - started
    if completed.returncode != 0:
        raise RuntimeError(
            f"{stage} worker exited {completed.returncode}\n"
            f"stdout:\n{completed.stdout[-4000:]}\n"
            f"stderr:\n{completed.stderr[-4000:]}"
        )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(f"{stage} worker produced no JSON output")
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{stage} worker's final stdout line was not JSON: {lines[-1][-1000:]}"
        ) from exc
    result["stderr_tail"] = completed.stderr[-2000:]
    return result, process_wall


def combine_run(
    frames: int,
    repeat: int,
    inspection: dict[str, Any],
    inspection_process_s: float,
    tracking: dict[str, Any],
    tracking_process_s: float,
) -> dict[str, Any]:
    phases: dict[str, float] = {}
    for prefix, source in (("inspect", inspection), ("track", tracking)):
        for name, seconds in source["phases"].items():
            phases[f"{prefix}.{name}"] = float(seconds)

    io_and_decode = sum(
        float(phases.get(name, 0.0))
        for name in (
            "inspect.inspection_verify",
            "inspect.inspection_registered_load",
            "track.tracking_fetch",
            "track.tracking_registered_load",
        )
    )
    linking = sum(
        float(phases.get(f"track.{name}", 0.0))
        for name in ("link_core", "link_filter", "track_statistics")
    )
    dynamics = sum(
        float(phases.get(f"track.{name}", 0.0))
        for name in ("dynamics_segment", "dynamics_summary", "dynamics_flags")
    )
    bundle_total = float(phases.get("track.bundle_write_total", 0.0))
    jpeg = float(phases.get("track.jpeg_encode", 0.0))
    exclusive = {
        "io_and_decode": io_and_decode,
        "preprocess": float(phases.get("track.preprocess", 0.0)),
        "suggest_params": float(phases.get("track.suggest_params", 0.0)),
        "detection": float(phases.get("track.detection", 0.0)),
        "linking": linking,
        "dynamics": dynamics,
        "qc": float(phases.get("track.qc", 0.0)),
        "result_serialization": float(
            phases.get("track.result_serialization", 0.0)
        ),
        "jpeg_encoding": jpeg,
        "bundle_non_jpeg": max(0.0, bundle_total - jpeg),
    }
    worker_total = float(inspection["worker_wall_s"]) + float(
        tracking["worker_wall_s"]
    )
    exclusive_sum = sum(exclusive.values())
    exclusive["other_worker_work"] = max(0.0, worker_total - exclusive_sum)
    process_total = inspection_process_s + tracking_process_s
    exclusive["process_startup_and_ipc"] = max(0.0, process_total - worker_total)

    return {
        "frames": frames,
        "repeat": repeat,
        "process_total_s": process_total,
        "worker_total_s": worker_total,
        "inspection_process_s": inspection_process_s,
        "tracking_process_s": tracking_process_s,
        "exclusive": exclusive,
        "phases": phases,
        "inspect": inspection,
        "track": tracking,
    }


def median_and_range(values: list[float]) -> tuple[float, float, float]:
    return statistics.median(values), min(values), max(values)


def fit_line(points: list[tuple[float, float]]) -> tuple[float, float, float]:
    x_mean = statistics.fmean(x for x, _ in points)
    y_mean = statistics.fmean(y for _, y in points)
    denominator = sum((x - x_mean) ** 2 for x, _ in points)
    slope = sum((x - x_mean) * (y - y_mean) for x, y in points) / denominator
    intercept = y_mean - slope * x_mean
    residual = sum((y - (intercept + slope * x)) ** 2 for x, y in points)
    total = sum((y - y_mean) ** 2 for _, y in points)
    r_squared = 1.0 - residual / total if total > 0.0 else 1.0
    return intercept, slope, r_squared


def per_frame_medians(
    rows: list[dict[str, Any]], value: Callable[[dict[str, Any]], float]
) -> list[tuple[float, float]]:
    return [
        (
            float(frames),
            statistics.median(
                value(row) for row in rows if int(row["frames"]) == frames
            ),
        )
        for frames in FRAME_COUNTS
    ]


def print_methodology(initial_load: tuple[float, float, float]) -> None:
    root = repo_root()
    print("mtrack mt_demo cold-path profiler")
    print(f"repository: {root}")
    print(f"interpreter: {sys.executable}")
    print(
        "methodology: local verified Zenodo EB3 TIFF; result-cache miss; exact "
        "connector inspection and tracking Python operations; fresh subprocess "
        "for each stage; 3/10/30/60 frames; three repeats; phase timers are "
        "unprofiled; one separate 60-frame cProfile run."
    )
    print(
        "scope: includes both Python process startups, dataset verification, "
        "four full TIFF decodes across inspection+tracking, tracking, result "
        "JSON, and viewer bundle. Excludes connector Node/Zod parsing and an "
        "actual network download."
    )
    print(
        "contention policy: wait while 1-minute load > "
        f"{MAX_LOAD_1M:.0f}; discard a run if start/end load exceeds it or if "
        f"CPU/wall < {MIN_CPU_TO_WALL:.2f}."
    )
    print(
        "initial load average (1m/5m/15m): "
        f"{initial_load[0]:.2f}/{initial_load[1]:.2f}/{initial_load[2]:.2f}"
    )


def print_results(rows: list[dict[str, Any]]) -> None:
    print("\naccepted individual runs")
    for row in rows:
        loads = (
            row["inspect"]["load_start"][0],
            row["inspect"]["load_end"][0],
            row["track"]["load_start"][0],
            row["track"]["load_end"][0],
        )
        print(
            f"frames={row['frames']:2d} repeat={row['repeat']} "
            f"total={row['process_total_s']:.3f}s "
            f"inspect={row['inspection_process_s']:.3f}s "
            f"track={row['tracking_process_s']:.3f}s "
            f"load1m={min(loads):.2f}-{max(loads):.2f} "
            f"cpu/wall(inspect,track)="
            f"{row['inspect']['worker_cpu_s']/row['inspect']['worker_wall_s']:.3f},"
            f"{row['track']['worker_cpu_s']/row['track']['worker_wall_s']:.3f}"
        )

    phase_names = list(rows[0]["exclusive"])
    print("\nmedians with min-max spread (seconds)")
    header = "frames total"
    for name in phase_names:
        header += f" {name}"
    print(header)
    for frames in FRAME_COUNTS:
        chosen = [row for row in rows if row["frames"] == frames]
        total = median_and_range([row["process_total_s"] for row in chosen])
        line = (
            f"{frames:2d} "
            f"{total[0]:.3f}[{total[1]:.3f},{total[2]:.3f}]"
        )
        for name in phase_names:
            value = median_and_range(
                [row["exclusive"][name] for row in chosen]
            )
            line += f" {value[0]:.3f}[{value[1]:.3f},{value[2]:.3f}]"
        print(line)

    print("\nlinear fits to the four per-frame medians: seconds = intercept + slope*frames")
    fit_names: list[tuple[str, Callable[[dict[str, Any]], float]]] = [
        ("process_total", lambda row: float(row["process_total_s"])),
    ]
    fit_names.extend(
        (
            name,
            lambda row, selected=name: float(row["exclusive"][selected]),
        )
        for name in phase_names
    )
    for name, getter in fit_names:
        intercept, slope, r_squared = fit_line(per_frame_medians(rows, getter))
        print(
            f"{name}: intercept={intercept:.4f}s "
            f"slope={slope:.4f}s/frame R2={r_squared:.4f}"
        )

    sixty = [row for row in rows if row["frames"] == 60]
    sixty_total = statistics.median(row["process_total_s"] for row in sixty)
    costs = [
        (
            name,
            statistics.median(row["exclusive"][name] for row in sixty),
        )
        for name in phase_names
        if name not in ("other_worker_work", "process_startup_and_ipc")
    ]
    costs.sort(key=lambda item: item[1], reverse=True)
    print("\ntop three non-overlapping 60-frame costs")
    for rank, (name, seconds) in enumerate(costs[:3], start=1):
        print(
            f"{rank}. {name}: {seconds:.3f}s "
            f"({100.0 * seconds / sixty_total:.1f}% of median cold total)"
        )


def falsification_self_test() -> int:
    failures: list[str] = []

    def expect_red(label: str, operation: Callable[[], None]) -> None:
        try:
            operation()
        except Exception as exc:
            line = f"RED {label}: {type(exc).__name__}: {exc}"
            failures.append(line)
            print(line)
        else:
            raise AssertionError(f"{label} unexpectedly passed")

    def valid_worker(stage: str = "track") -> dict[str, Any]:
        return {
            "stage": stage,
            "frames": 10,
            "worker_wall_s": 1.0,
            "worker_cpu_s": 1.0,
            "load_start": [1.0, 1.0, 1.0],
            "load_end": [1.0, 1.0, 1.0],
            "output_bytes": {"result": 1, "bundle": 1},
        }

    expect_red(
        "wrong interpreter",
        lambda: validate_interpreter(
            "/definitely/not/the/repo/python",
            Path("/expected/repo/python"),
        ),
    )
    expect_red("load ceiling", lambda: validate_load(MAX_LOAD_1M + 0.01))
    expect_red(
        "source drift",
        lambda: validate_source_fingerprint("before", "after"),
    )
    expect_red(
        "wrong worker stage",
        lambda: validate_worker_result(
            valid_worker("inspect"),
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "wrong frame count",
        lambda: validate_worker_result(
            {
                **valid_worker(),
                "frames": 9,
            },
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "invalid wall time",
        lambda: validate_worker_result(
            {**valid_worker(), "worker_wall_s": 0.0},
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "invalid CPU time",
        lambda: validate_worker_result(
            {**valid_worker(), "worker_cpu_s": -1.0},
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "contention",
        lambda: validate_worker_result(
            {
                **valid_worker("inspect"),
                "worker_wall_s": 2.0,
                "worker_cpu_s": 1.0,
            },
            expected_stage="inspect",
            expected_frames=10,
        ),
    )
    expect_red(
        "missing result",
        lambda: validate_worker_result(
            {
                **valid_worker(),
                "output_bytes": {"result": 0, "bundle": 1},
            },
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "missing bundle",
        lambda: validate_worker_result(
            {
                **valid_worker(),
                "output_bytes": {"result": 1, "bundle": 0},
            },
            expected_stage="track",
            expected_frames=10,
        ),
    )
    expect_red(
        "missing repeats",
        lambda: validate_repeat_consistency([]),
    )
    expect_red(
        "repeat mismatch",
        lambda: validate_repeat_consistency(
            [
                {
                    "frames": frames,
                    "track": {
                        "n_detections": repeat,
                        "n_tracks": 1,
                        "output_bytes": {"result": 1, "bundle": 1},
                    },
                }
                for frames in FRAME_COUNTS
                for repeat in range(REPEATS)
            ]
        ),
    )
    print(f"self-test: {len(failures)} deliberately broken checks failed red")
    return 0


def parent_main() -> int:
    root = repo_root()
    validate_interpreter(sys.executable, expected_interpreter(root))
    initial_load = wait_for_acceptable_load()
    print_methodology(initial_load)
    baseline_fingerprint = source_fingerprint(root)
    print(f"source fingerprint: {baseline_fingerprint}")

    rows: list[dict[str, Any]] = []
    orders = (
        (3, 10, 30, 60),
        (60, 30, 10, 3),
        (10, 3, 60, 30),
    )
    with tempfile.TemporaryDirectory(prefix="mtrack-profile-demo-") as temp:
        temp_root = Path(temp)
        for repeat, order in enumerate(orders, start=1):
            for frames in order:
                wait_for_acceptable_load()
                before = source_fingerprint(root)
                validate_source_fingerprint(baseline_fingerprint, before)
                run_dir = temp_root / f"frames-{frames}-repeat-{repeat}"
                inspection, inspection_process = run_subprocess(
                    stage="inspect",
                    frames=frames,
                    output_dir=run_dir / "inspect",
                )
                tracking, tracking_process = run_subprocess(
                    stage="track",
                    frames=frames,
                    output_dir=run_dir / "track",
                )
                after = source_fingerprint(root)
                validate_source_fingerprint(before, after)
                validate_worker_result(
                    inspection,
                    expected_stage="inspect",
                    expected_frames=frames,
                )
                validate_worker_result(
                    tracking,
                    expected_stage="track",
                    expected_frames=frames,
                )
                row = combine_run(
                    frames,
                    repeat,
                    inspection,
                    inspection_process,
                    tracking,
                    tracking_process,
                )
                rows.append(row)
                print(
                    f"accepted frames={frames} repeat={repeat}: "
                    f"{row['process_total_s']:.3f}s",
                    flush=True,
                )

        validate_repeat_consistency(rows)
        print_results(rows)

        wait_for_acceptable_load()
        profile_before = source_fingerprint(root)
        validate_source_fingerprint(baseline_fingerprint, profile_before)
        profile_result, profile_process = run_subprocess(
            stage="track",
            frames=PROFILE_FRAMES,
            output_dir=temp_root / "cprofile-60" / "track",
            with_profile=True,
        )
        profile_after = source_fingerprint(root)
        validate_source_fingerprint(profile_before, profile_after)
        validate_worker_result(
            profile_result,
            expected_stage="track",
            expected_frames=PROFILE_FRAMES,
        )
        print(
            f"\nseparate cProfile run: process={profile_process:.3f}s "
            f"worker={profile_result['worker_wall_s']:.3f}s "
            "(excluded from repeated wall fits because profiling adds overhead)"
        )
        print(profile_result["cprofile"])

        record = {
            "schema": "mtrack.profile-demo.v1",
            "methodology": {
                "dataset_id": DATASET_ID,
                "frame_counts": FRAME_COUNTS,
                "repeats": REPEATS,
                "load_ceiling_1m": MAX_LOAD_1M,
                "min_cpu_to_wall": MIN_CPU_TO_WALL,
                "initial_load": initial_load,
                "source_fingerprint": baseline_fingerprint,
                "interpreter": sys.executable,
            },
            "runs": rows,
            "cprofile": {
                "process_total_s": profile_process,
                "worker": profile_result,
            },
        }
        latest = Path(tempfile.gettempdir()) / "mtrack-profile-demo-latest.json"
        atomic_write_record(latest, record)
        print(f"machine-readable record: {latest}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Profile the cold local-data mt_demo path."
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--stage",
        choices=("inspect", "track"),
        default="track",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--frames", type=int, default=60, help=argparse.SUPPRESS)
    parser.add_argument("--output-dir", default="", help=argparse.SUPPRESS)
    parser.add_argument("--profile", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        return falsification_self_test()
    if args.worker:
        if args.frames < 1:
            raise ValueError("--frames must be >= 1")
        if args.stage == "track" and not args.output_dir:
            raise ValueError("track worker requires --output-dir")
        return worker_main(args)
    return parent_main()


if __name__ == "__main__":
    raise SystemExit(main())

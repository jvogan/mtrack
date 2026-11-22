"""Automatic kymograph streak measurement: algorithm, record schema, review."""

from __future__ import annotations

import copy

import numpy as np
import pandas as pd
import pytest

from mtrack.kymo_auto import StreakParams, measure_streaks
from mtrack.kymograph import (
    _tracker_cross_check,
    apply_review,
    auto_measure,
    build_document,
    document_identity,
    validate_document,
)
from mtrack.synth import simulate


def _synthetic_kymograph(slopes, *, noise=0.1, rows=80, cols=300, seed=0):
    """Streaks of known slope (columns per row) on a lattice-like background.

    Each streak lasts 30 rows and is centred on its own column, so every one
    stays inside the image.
    """
    rng = np.random.default_rng(seed)
    x = np.arange(cols, dtype=float)
    img = np.full((rows, cols), 1.0) + 0.4 * np.exp(-0.5 * ((x - cols / 2) / 25) ** 2)
    centres = np.linspace(50, cols - 40, len(slopes))
    t_mid = rows // 4 + 15
    for slope, xc in zip(slopes, centres):
        for t in range(rows // 4, rows // 4 + 30):
            img[t] += np.exp(-0.5 * ((x - (xc + slope * (t - t_mid))) / 1.3) ** 2)
    return img + rng.normal(0, noise, img.shape)


def test_known_slopes_are_recovered():
    truth = [-2.0, -0.9, 1.1, 2.4]
    segs, info = measure_streaks(_synthetic_kymograph(truth))
    found = sorted(s.slope for s in segs if s.passes)
    assert info["reason"] is None
    assert len(found) == len(truth)
    assert np.allclose(found, sorted(truth), atol=0.05)
    for seg in segs:
        assert seg.slope_se > 0


def test_noise_and_static_spots_give_no_streak_with_a_reason():
    rng = np.random.default_rng(3)
    noise = 1.0 + rng.normal(0, 0.1, (60, 100))
    segs, info = measure_streaks(noise)
    assert not any(s.passes for s in segs)
    assert info["reason"]
    static = noise.copy()
    static[:, 50] += 3.0  # a fixed bright spot is background, not a streak
    segs, info = measure_streaks(static)
    assert not any(s.passes for s in segs)
    assert info["reason"]


def test_too_few_frames_says_why():
    segs, info = measure_streaks(np.ones((3, 50)))
    assert segs == []
    assert "frames" in info["reason"]


def test_uneven_frames_scale_the_slope():
    img = _synthetic_kymograph([1.5])
    frames = np.arange(img.shape[0], dtype=float) * 2.0  # every other frame
    segs, _ = measure_streaks(img, frames)
    passing = [s for s in segs if s.passes]
    assert len(passing) == 1
    assert passing[0].slope == pytest.approx(0.75, abs=0.03)


@pytest.fixture(scope="module")
def sim():
    movie, gt = simulate(
        n_frames=60,
        n_microtubules=8,
        snr=10.0,
        growth_rate_um_min=15.0,
        growth_rate_sd_um_min=1.0,
        curvature_rad_per_um=0.0,
        seed=11,
    )
    pts = gt.points
    lengths = pts.groupby("track_id").size()
    tid = int(lengths.idxmax())
    track = pts[pts.track_id == tid].sort_values("frame")
    yx = track[["y_px", "x_px"]].to_numpy(float)
    centre = yx.mean(axis=0)
    axis = np.linalg.svd(yx - centre)[2][0]
    t = (yx - centre) @ axis
    ext = 0.25 * (t.max() - t.min())
    h, w = movie.shape_yx
    a = np.clip(centre + axis * (t.min() - ext), 0, [h - 1, w - 1])
    b = np.clip(centre + axis * (t.max() + ext), 0, [h - 1, w - 1])
    doc = build_document(
        movie, mode="line", lines_yx=[[a.tolist(), b.tolist()]], marker_mode="comet"
    )
    return movie, track, doc


def test_record_carries_auto_measurements_matching_truth(sim):
    _movie, track, doc = sim
    auto = doc["auto_measurements"]
    assert {"method", "params", "segments", "rois", "pooled"} <= set(auto)
    assert set(auto) <= {"method", "params", "segments", "rois", "pooled",
                         "lines", "cell_body", "track_choice"}
    assert auto["pooled"]["unit"] == "µm/min"
    assert auto["pooled"]["n_segments"] >= 1
    seg = auto["segments"][0]
    assert seg["status"] == "auto"
    assert seg["classification"] == "growth"
    assert seg["id"].startswith("auto-1-")
    true_speed = float(track["speed_um_min"].iloc[0])
    roi = dict(doc["rois"][0], source_track_id=int(track["track_id"].iloc[0]))
    check = _tracker_cross_check(
        roi, auto["segments"], track, 0.107 * 60.0 / 2.0, "µm/min"
    )
    assert check["kymograph_rate"] == pytest.approx(true_speed, rel=0.05)
    assert check["tracker_rate"] == pytest.approx(true_speed, rel=0.05)
    # Line ROIs have no track, so no cross-check, and say so by null.
    assert auto["rois"][0]["cross_check"] is None
    # The stored measurement is reproducible from the record's own pixels.
    again = auto_measure({k: v for k, v in doc.items() if k != "auto_measurements"})
    # build_document adds where each line runs and the cell body after
    # measuring; the measurement itself is reproducible.
    assert again == {k: v for k, v in auto.items()
                     if k not in ("lines", "cell_body", "track_choice")}


def test_identity_covers_auto_and_old_records_keep_theirs(sim):
    movie, _track, doc = sim
    plain = build_document(
        movie,
        mode="line",
        lines_yx=[r["vertices_yx"] for r in doc["rois"]],
        marker_mode="comet",
        auto_measure_streaks=False,
    )
    assert "auto_measurements" not in plain
    without = {k: v for k, v in doc.items() if k != "auto_measurements"}
    assert document_identity(without) == plain["kymograph_id"]
    assert doc["kymograph_id"] != plain["kymograph_id"]


@pytest.mark.parametrize(
    "path, value",
    [
        (("segments", 0, "rate", "value"), 99.0),
        (("segments", 0, "speed_um_min"), 99.0),
        (("pooled", "median"), 99.0),
        (("segments", 0, "status"), "maybe"),
        (("segments", 0, "quality", "rows"), 2),
        (("rois",), ["junk"]),
    ],
)
def test_tampered_auto_measurements_are_refused(sim, path, value):
    _movie, _track, doc = sim
    bad = copy.deepcopy(doc)
    node = bad["auto_measurements"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    bad["kymograph_id"] = document_identity(bad)
    with pytest.raises(ValueError):
        validate_document(bad)


def _review(doc, *, measurements=(), roi_reviews=(), auto_reviews=None):
    review = {
        "schema": "mtrack.kymograph.review.v1",
        "generated_at": "2026-11-16T00:00:00Z",
        "kymograph_id": doc["kymograph_id"],
        "source_sha256": doc["source"]["sha256"],
        "projection_sha256": doc["projection"]["sha256"],
        "roi_intensity_digests": [
            {"roi_id": r["id"], "intensity_sha256": r["sampling"]["intensity_sha256"]}
            for r in doc["rois"]
        ],
        "roi_reviews": list(roi_reviews),
        "measurements": list(measurements),
        "authority": {"measurements": "python_recomputes_from_endpoints"},
    }
    if auto_reviews is not None:
        review["auto_segment_reviews"] = auto_reviews
    return review


def test_review_changes_status_not_whether_a_number_exists(sim):
    _movie, _track, doc = sim
    passing = [s for s in doc["auto_measurements"]["segments"] if s["quality"]["passes"]]
    first = passing[0]["id"]
    reviewed = apply_review(
        doc,
        _review(
            doc,
            auto_reviews=[{"segment_id": first, "status": "rejected"}]
            + [{"segment_id": s["id"], "status": "accepted"} for s in passing[1:]],
        ),
    )
    auto = reviewed["auto_measurements"]
    statuses = {s["id"]: s["status"] for s in auto["segments"]}
    assert statuses[first] == "rejected"
    assert auto["pooled"]["n_segments"] == len(passing) - 1
    if len(passing) > 1:
        assert auto["pooled"]["median"] is not None
    # Unreviewed record: every passing segment counts, status "auto".
    assert doc["auto_measurements"]["pooled"]["n_segments"] == len(passing)
    with pytest.raises(ValueError, match="unknown auto segment"):
        apply_review(doc, _review(doc, auto_reviews=[{"segment_id": "auto-9-9", "status": "accepted"}]))


def test_hand_marked_segments_unchanged(sim):
    movie, _track, doc = sim
    plain = build_document(
        movie,
        mode="line",
        lines_yx=[r["vertices_yx"] for r in doc["rois"]],
        marker_mode="comet",
        auto_measure_streaks=False,
    )
    hand = {
        "id": "m1",
        "roi_id": 1,
        "source": "reviewer",
        "classification": "unclassified",
        "start": {"row": 5.0, "column": 10.0, "frame": 5.0, "distance_px": 10.0},
        "end": {"row": 20.0, "column": 40.0, "frame": 20.0, "distance_px": 40.0},
    }
    roi_review = [
        {
            "roi_id": 1,
            "review_status": "accepted",
            "growth_direction": "unknown",
            "direction_source": "unknown",
        }
    ]
    with_auto = apply_review(doc, _review(doc, measurements=[hand], roi_reviews=roi_review))
    without = apply_review(plain, _review(plain, measurements=[hand], roi_reviews=roi_review))
    assert with_auto["measurements"] == without["measurements"]
    assert with_auto["summary"] == without["summary"]
    assert with_auto["qc"] == without["qc"]
    assert "auto_measurements" not in without


def test_cross_check_reports_disagreement_plainly():
    roi = {
        "source_track_id": 7,
        "step_px": 1.0,
        "coords_yx": [[10.0, float(x)] for x in range(60)],
    }
    track = pd.DataFrame(
        {"frame": np.arange(10), "y_px": 10.0, "x_px": 10.0 + 2.0 * np.arange(10)}
    )
    seg = {
        "id": "auto-1-1",
        "status": "auto",
        "quality": {"passes": True},
        "start": {"frame": 0.0, "distance_px": 10.0},
        "end": {"frame": 9.0, "distance_px": 10.0 + 9 * 2.2},
        "slope_px_per_frame": 2.2,
    }
    check = _tracker_cross_check(roi, [seg], track, 1.0, "px/frame")
    assert check["tracker_rate"] == pytest.approx(2.0)
    assert check["kymograph_rate"] == pytest.approx(2.2)
    assert check["difference"] == pytest.approx(0.2)
    far = dict(seg, start={"frame": 0.0, "distance_px": 40.0})
    check = _tracker_cross_check(roi, [far], track, 1.0, "px/frame")
    assert check["kymograph_rate"] is None
    assert check["reason"] == "no automatic streak follows this track"


def test_params_are_recorded():
    p = StreakParams()
    rec = p.as_record()
    assert rec["min_rows"] == p.min_rows
    assert rec["background"] == "column_median_then_row_median"


def test_cli_status_leads_with_the_automatic_measurement(sim):
    from mtrack import cli

    _movie, _track, doc = sim
    text = cli._kymograph_status(doc, "kymo.html", "kymo.json")
    first = text.splitlines()[0]
    assert first.startswith("1 kymograph, ")
    assert "streaks measured" in first and "µm/min" in first
    assert "Measured automatically by mtrack; not yet reviewed." in first
    assert "draw a segment along each streak" not in text
    assert "accept, reject or redraw" in text


def test_cut_offs_are_in_source_pixels_whatever_the_step():
    # A streak that moves under 2 source px must fail at step 1 and step 0.5.
    from mtrack.types import Calibration, Movie

    t, _y, x = np.mgrid[:60, :3, :80]
    image = ((t >= 20) & (t < 40)) * np.exp(-0.5 * ((x - 20 - 0.1 * (t - 20)) / 1.3) ** 2)
    image = image + np.random.default_rng(0).normal(0, 0.005, image.shape)
    movie = Movie(image, Calibration(0.1, 2.0, "user"))
    for step in (1.0, 0.5):
        doc = build_document(
            movie, mode="line", lines_yx=[[[1, 0], [1, 79]]], width_px=1,
            step_px=step, marker_mode="comet",
        )
        assert doc["auto_measurements"]["pooled"]["n_segments"] == 0, step


def test_a_slope_that_disagrees_with_its_endpoints_is_refused(sim):
    _movie, _track, doc = sim
    from mtrack.kymograph import _auto_summaries

    bad = copy.deepcopy(doc)
    auto = bad["auto_measurements"]
    seg = auto["segments"][0]
    factor = seg["rate"]["value"] / abs(seg["slope_px_per_frame"])
    seg["slope_px_per_frame"] = 100.0
    seg["rate"]["value"] = 100.0 * factor
    seg["speed_um_min"] = 100.0 * factor
    auto["rois"], auto["pooled"] = _auto_summaries(bad, auto["segments"], {}, {})
    bad["kymograph_id"] = document_identity(bad)
    with pytest.raises(ValueError):
        validate_document(bad)


def test_cross_check_uses_the_same_frames_on_both_sides():
    # A comet that speeds up: both sides must agree when both follow it exactly.
    f = np.arange(24)
    p = 20 + f + 6 * np.maximum(f - 17, 0)
    track = pd.DataFrame({"frame": f, "y_px": 10.0, "x_px": p.astype(float)})
    roi = {"source_track_id": 7, "step_px": 1.0,
           "coords_yx": [[10.0, float(x)] for x in range(200)]}
    segments = [
        {"id": str(a), "status": "auto", "quality": {"passes": True},
         "start": {"frame": float(a), "distance_px": float(p[a])},
         "end": {"frame": float(b), "distance_px": float(p[b])},
         "slope_px_per_frame": v}
        for a, b, v in [(0, 17, 1.0), (18, 23, 7.0)]
    ]
    check = _tracker_cross_check(roi, segments, track, 3.0, "µm/min")
    assert check["difference"] == pytest.approx(0.0, abs=1e-9)


# ---------------------------------------------------------------------------
# v2: the tracked comet's own streak, aliasing, honest intervals.


def _dense_parallel(step, spacing, width, rows=40, cols=160, seed=0, alternate=True, noise=0.015):
    t, x = np.mgrid[:rows, :cols]
    image = np.zeros(t.shape)
    for k, b in enumerate(range(-400, 600, spacing)):
        amp = (1 + k % 2) if alternate else 1.0
        image += amp * np.exp(-0.5 * ((x - b - step * t) / width) ** 2)
    return image + np.random.default_rng(seed).normal(0, noise, image.shape)


def test_aliased_dense_comets_never_pass():
    # Comets step +6 columns per row, spaced 8 apart: the tracer joins A to B
    # and draws a straight -2 slope. 81b42b3 passed 24 such segments, all
    # wrong (slope -2, t = 334). Now every one fails, and says why.
    segs, info = measure_streaks(_dense_parallel(6, 8, 0.7))
    assert segs
    assert not any(s.passes for s in segs)
    assert info["spacing_columns"] == pytest.approx(8.0, abs=0.3)
    assert all(s.reason.startswith("streaks repeat every 8.0 px") for s in segs if s.slope_t > 5)


def test_alias_guard_keeps_continuous_dense_streaks_under_a_physical_cap():
    # Comets stepping 1 column per row, 8 apart. In a repeating field the
    # sampled image cannot tell a step of 1 from 1 - 8 = -7, so with the
    # uncalibrated cap (12 px/frame) the guard fails them; with a physical
    # cap (40 um/min at 0.147 um/px and 1 s = 4.5 px/frame) -7 is not a
    # plausible comet and they are kept.
    from mtrack.kymo_auto import ALIAS_REASON_PREFIXES, FAINT_REASON

    # v5: the prefixes also name the faint-streak downgrade; this test is
    # about the aliasing guard alone.
    alias_only = tuple(p for p in ALIAS_REASON_PREFIXES if not FAINT_REASON.startswith(p))
    img = _dense_parallel(1, 8, 1.3, alternate=False, noise=0.15)
    segs, _ = measure_streaks(img, cap_px_per_frame=4.5)
    assert len(segs) >= 10
    assert not any((s.reason or "").startswith(alias_only) for s in segs)
    assert np.allclose([s.slope for s in segs], 1.0, atol=0.05)
    segs, _ = measure_streaks(img)
    assert not any(s.passes for s in segs)


def test_fast_streak_in_a_dense_field_fails_over_half_the_spacing():
    from mtrack.kymo_auto import alias_reason, remove_background

    img = remove_background(_dense_parallel(1, 8, 1.3, alternate=False, noise=0.15))
    why = alias_reason(img, np.arange(40.0), 0, 30, 20.0, 170.0, 5.0)
    assert why.startswith("steps 5.0 px per row, over half the 8.0 px streak spacing")


@pytest.mark.parametrize(
    "speed, amplitudes",
    [(7, (1.0, 1.0)), (10, (1.0, 20.0))],
    ids=["equal-comets-step-7", "dim-between-bright-step-10"],
)
def test_reader_aliases_never_pass_with_a_wrong_slope(speed, amplitudes):
    # +7 at spacing 8 passed 24 segments at -1; +10 with
    # alternating 1/20 amplitudes hid its 16-column repeat and passed -6.
    t, x = np.mgrid[:40, :160]
    image = np.zeros(t.shape)
    for k, b in enumerate(range(-640, 800, 8)):
        image += amplitudes[k % 2] * np.exp(-0.5 * ((x - b - speed * t) / 0.7) ** 2)
    image += np.random.default_rng(0).normal(0, 0.015, image.shape)
    segs, _ = measure_streaks(image)
    wrong = [s for s in segs if s.passes and abs(s.slope - speed) > 0.5]
    assert wrong == []


def test_isolated_streak_beside_a_dense_field_is_kept():
    # One global spacing failed a clean isolated streak
    # 50 px from the repeating field. The spacing is now measured around
    # each streak.
    t, x = np.mgrid[:40, :400]
    image = np.zeros(t.shape)
    for b in range(-400, 160, 8):
        image += np.exp(-0.5 * ((np.minimum(x, 159) - b - t) / 1.3) ** 2) * (x < 160)
    image += np.exp(-0.5 * ((x - 210 - 4 * t) / 1.3) ** 2)
    image += np.random.default_rng(0).normal(0, 0.03, image.shape)
    segs, _ = measure_streaks(image)
    isolated = [s for s in segs if abs(s.slope - 4.0) < 0.05 and s.n_rows >= 30]
    assert isolated and isolated[0].passes


def _corridor_image(slope_img, rows=40, cols=120, noise=0.05, seed=1, kink_at=None, slope2=None):
    rng = np.random.default_rng(seed)
    x = np.arange(cols, dtype=float)
    img = np.ones((rows, cols))
    centre = 30.0
    for t in range(rows):
        if kink_at is not None and t >= kink_at:
            c = 30.0 + slope_img * kink_at + slope2 * (t - kink_at)
        else:
            c = centre + slope_img * t
        img[t] += np.exp(-0.5 * ((x - c) / 1.3) ** 2)
    return img + rng.normal(0, noise, img.shape)


def test_seeded_streak_is_measured_from_the_image_not_the_track():
    from mtrack.kymo_auto import measure_seeded

    img = _corridor_image(1.0)
    frames = np.arange(40.0)
    # A track whose own slope is 1.05 (2 columns off by the end) and jittery:
    # fitting the tracker would give 1.05; the image says 1.0.
    rng = np.random.default_rng(4)
    track_cols = 30.0 + 1.05 * frames + rng.normal(0, 0.4, 40)
    seg, reason = measure_seeded(img, frames, frames, track_cols, track_id=7)
    assert reason is None
    assert seg.passes and seg.extras["seeded"]
    assert seg.slope == pytest.approx(1.0, abs=0.01)
    assert abs(seg.slope - 1.05) > 3 * seg.slope_se


def test_seeded_says_when_the_corridor_holds_no_ridge():
    from mtrack.kymo_auto import measure_seeded

    img = _corridor_image(1.0)
    frames = np.arange(40.0)
    seg, reason = measure_seeded(img, frames, frames, 90.0 - 0.5 * frames, track_id=7)
    assert seg is None
    assert reason == "no clear streak along this track"


def test_seeded_says_when_the_ridge_kinks():
    from mtrack.kymo_auto import measure_seeded

    # Comet A for 20 rows, then a different speed: what a linking error that
    # hands the track to comet B looks like in the corridor.
    img = _corridor_image(0.5, kink_at=20, slope2=1.5)
    frames = np.arange(40.0)
    track_cols = np.where(frames < 20, 30 + 0.5 * frames, 40 + 1.5 * (frames - 20))
    seg, reason = measure_seeded(img, frames, frames, track_cols, track_id=3)
    assert seg is not None
    assert reason == "the streak changes speed; the track may join two comets"
    assert "the track runs" in seg.extras["detail"]
    assert min(abs(seg.slope - 0.5), abs(seg.slope - 1.5)) < 0.05


def test_record_seeds_the_tracked_comet_and_cross_checks_it(sim):
    _movie, track, doc = sim
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = int(track["track_id"].iloc[0])
    auto = auto_measure(doc, track_points=track)
    roi_id = doc["rois"][0]["id"]
    seeded = [s for s in auto["segments"] if s["id"] == f"auto-{roi_id}-0"]
    assert len(seeded) == 1 and seeded[0]["quality"]["passes"]
    assert auto["params"]["seeded_segment_index"] == 0
    assert "+track_seeded" in auto["method"]
    check = auto["rois"][0]["cross_check"]
    assert check["segment_ids"] == [seeded[0]["id"]]
    assert check["kymograph_rate"] == seeded[0]["rate"]["value"]
    true_speed = float(track["speed_um_min"].iloc[0])
    assert check["kymograph_rate"] == pytest.approx(true_speed, abs=1.0)
    # The same comet is not counted twice by the unseeded search.
    others = [s for s in auto["segments"] if s["id"] != seeded[0]["id"] and s["quality"]["passes"]]
    for s in others:
        assert abs(s["start"]["row"] - seeded[0]["start"]["row"]) > 3 or abs(
            s["start"]["column"] - seeded[0]["start"]["column"]
        ) > 3


def test_interval_covers_on_short_correlated_traces():
    from mtrack.kymo_auto import fit_segment

    covered = []
    for n, rho in ((10, 0.8), (30, 0.8)):
        rng = np.random.default_rng(2026)
        f = np.arange(n, dtype=float)
        hits = 0
        for _ in range(400):
            e = np.empty(n)
            e[0] = rng.normal(0, 0.2)
            for j in range(1, n):
                e[j] = rho * e[j - 1] + rng.normal(0, 0.2 * np.sqrt(1 - rho * rho))
            s = fit_segment(np.arange(n), 30 + f + e, f, np.full((n, 100), 20.0), 1.0)
            hits += abs(s.slope - 1) <= 1.96 * s.slope_se
        covered.append(hits / 400)
    # 81b42b3: 76% at 30 rows. Exact AR(1) design variance plus a t quantile.
    assert min(covered) >= 0.80


def test_seeded_slope_does_not_follow_a_wrong_track():
    # Image slope 1.0, a 10-row track at slope 2.0.
    # One pass inside the track's corridor returned 1.34 and passed; now the
    # corridor re-centres on the image's own line, or the miss says why.
    from mtrack.kymo_auto import measure_seeded

    img = _corridor_image(1.0)
    frames = np.arange(40.0)
    span = (frames >= 16) & (frames <= 25)
    for track_slope in (1.3, 2.0):
        cols = 46.0 + track_slope * (frames[span] - 16)
        seg, reason = measure_seeded(img, frames, frames[span], cols, track_id=1)
        if seg is not None and seg.passes:
            assert seg.slope == pytest.approx(1.0, abs=0.03)
        else:
            assert reason


def test_a_fabricated_alias_downgrade_is_refused(sim):
    # Any reason starting "steps " let a passing segment
    # be marked failed. The validator now recomputes the guard from the pixels.
    from mtrack.kymograph import _auto_summaries

    _movie, _track, doc = sim
    doc = copy.deepcopy(doc)
    auto = doc["auto_measurements"]
    seg = next(s for s in auto["segments"] if s["quality"]["passes"])
    seg["quality"]["passes"] = False
    seg["quality"]["reason"] = "steps fabricated"
    reasons = {r["roi_id"]: r["reason"] for r in auto["rois"]}
    checks = {r["roi_id"]: r["cross_check"] for r in auto["rois"]}
    auto["rois"], auto["pooled"] = _auto_summaries(doc, auto["segments"], reasons, checks)
    doc["kymograph_id"] = document_identity(doc)
    with pytest.raises(ValueError, match="disagrees with its cut-offs"):
        validate_document(doc)


def test_streaks_on_a_rejected_path_leave_every_count(sim):
    """A path decision alone moves the pool: its streaks and its tracker pair go."""
    _movie, _track, doc = sim
    roi = doc["rois"][0]
    passing = [
        s for s in doc["auto_measurements"]["segments"]
        if s["quality"]["passes"] and s["roi_id"] == roi["id"]
    ]
    assert passing, "the fixture must give a passing streak on the first path"
    before = doc["auto_measurements"]["pooled"]["n_segments"]
    reject = {
        "roi_id": roi["id"],
        "review_status": "rejected",
        "growth_direction": roi["growth_direction"],
        "direction_source": roi["direction_source"],
    }
    # No auto_segment_reviews at all: the path decision must still recompute.
    reviewed = apply_review(doc, _review(doc, roi_reviews=[reject]))
    auto = reviewed["auto_measurements"]
    row = next(r for r in auto["rois"] if r["roi_id"] == roi["id"])
    assert row["n_segments"] == 0 and row["median_rate"] is None
    assert row["status"] == "no_streak" and row["reason"] == "path rejected in review"
    assert auto["pooled"]["n_segments"] == before - len(passing)
    assert auto["pooled"]["n_rois"] == sum(1 for r in auto["rois"] if r["n_segments"])
    assert auto["pooled"]["cross_check"]["n_pairs"] == sum(
        1 for r in auto["rois"]
        if r["roi_id"] != roi["id"]
        and r["cross_check"] is not None
        and r["cross_check"]["difference"] is not None
    )
    # The stored summaries validate, and accepting the path again restores them.
    validate_document(reviewed)
    accept = dict(reject, review_status="accepted")
    again = apply_review(reviewed, _review(reviewed, roi_reviews=[accept]))
    assert again["auto_measurements"]["pooled"]["n_segments"] == before


def _crossing_image(slope=1.0, cross_slope=-2.0, cross_row=20, rows=40, cols=140, noise=0.08, seed=5):
    """The tracked comet (column 40 + slope t) and a brighter comet crossing
    it at ``cross_row``, which holds the brightest point for a few rows."""
    rng = np.random.default_rng(seed)
    x = np.arange(cols, dtype=float)
    img = np.ones((rows, cols))
    xc = 40.0 + slope * cross_row
    for t in range(rows):
        img[t] += np.exp(-0.5 * ((x - (40.0 + slope * t)) / 1.3) ** 2)
        if abs(t - cross_row) <= 12:
            img[t] += 1.6 * np.exp(-0.5 * ((x - (xc + cross_slope * (t - cross_row))) / 1.3) ** 2)
    return img + rng.normal(0, noise, img.shape)


@pytest.mark.parametrize("cross_slope", (-2.0, 0.3, 1.6))
def test_seeded_fit_survives_a_crossing_comet(cross_slope):
    # v2 failed such streaks ("scatter above 1.5 px RMS"): the crossing
    # comet took the corridor's brightest point for a few rows. v3 measures
    # the image slope and never passes the crossing comet's.
    from mtrack.kymo_auto import measure_seeded

    img = _crossing_image(cross_slope=cross_slope)
    frames = np.arange(40.0)
    rng = np.random.default_rng(1)
    track = 40.0 + frames + rng.normal(0, 0.5, 40)
    seg, reason = measure_seeded(img, frames, frames, track, track_id=4)
    assert seg is not None and seg.passes, reason
    assert seg.slope == pytest.approx(1.0, abs=0.03)
    assert seg.extras["inlier_share"] >= 0.6


@pytest.mark.parametrize("track_error", (-0.3, 0.3))
def test_seeded_slope_is_unbiased_when_the_track_slope_is_30_percent_off(track_error):
    from mtrack.kymo_auto import measure_seeded

    img = _corridor_image(1.0)
    frames = np.arange(40.0)
    track = 50.0 + (1.0 + track_error) * (frames - 20.0)
    seg, _reason = measure_seeded(img, frames, frames, track, track_id=2)
    assert seg is not None and seg.passes
    assert seg.slope == pytest.approx(1.0, abs=0.02)


def test_seeded_reasons_are_short_and_plain():
    from mtrack.kymo_auto import SEED_REASONS

    for text in SEED_REASONS.values():
        assert len(text.split()) <= 14
        assert "px" not in text and "RMS" not in text and "t <" not in text


def test_seeded_inlier_share_is_checked_from_the_record(sim):
    from mtrack.kymograph import _validate_auto_measurements

    # The share (n_points over the rows the segment spans) is a cut-off the
    # validator recomputes: a pass claimed on too few ridge points fails.
    _movie, track, doc = sim
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = int(track["track_id"].iloc[0])
    doc["auto_measurements"] = auto_measure(doc, track_points=track)
    _validate_auto_measurements(doc)
    auto = doc["auto_measurements"]
    roi_id = doc["rois"][0]["id"]
    seg = next(s for s in auto["segments"] if s["id"] == f"auto-{roi_id}-0")
    assert seg["quality"]["passes"]
    assert auto["params"]["seed_min_inlier_share"] == 0.6
    seg["n_points"] = int(0.4 * (seg["end"]["row"] - seg["start"]["row"] + 1))
    seg["quality"]["rows"] = seg["n_points"]
    with pytest.raises(ValueError, match="disagrees with its cut-offs"):
        _validate_auto_measurements(doc)


@pytest.mark.parametrize(
    "slope, crossing, track_error",
    ((1.0, 1.6, 0.0), (2.27, 0.9, -0.3)),
)
def test_a_full_length_crossing_comet_is_withheld_not_passed(slope, crossing, track_error):
    # A brighter comet crossing the tracked one at the
    # track's middle won the longest run and passed with its own slope
    # (1.5965 for truth 1.0; 0.9022 for truth 2.27 with a track 30% slow).
    from mtrack.kymo_auto import measure_seeded

    f = np.arange(40.0)
    x = np.arange(160.0)[None, :]

    def g(s):
        return np.exp(-0.5 * ((x - (60 + s * (f[:, None] - 19.5))) / 1.3) ** 2)

    image = 1 + g(slope) + 1.6 * g(crossing)
    image += np.random.default_rng(5).normal(0, 0.08, image.shape)
    seg, reason = measure_seeded(image, f, f, 60 + slope * (1 + track_error) * (f - 19.5))
    if seg is not None and seg.passes:
        assert seg.slope == pytest.approx(slope, abs=0.05)
    else:
        assert reason == "crossing comets hide this streak"


def test_an_impossible_point_count_is_refused(sim):
    from mtrack.kymograph import _validate_auto_measurements

    _movie, track, doc = sim
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = int(track["track_id"].iloc[0])
    doc["auto_measurements"] = auto_measure(doc, track_points=track)
    roi_id = doc["rois"][0]["id"]
    seg = next(s for s in doc["auto_measurements"]["segments"] if s["id"] == f"auto-{roi_id}-0")
    seg["n_points"] = -1
    seg["quality"].update(passes=False, reason="fabricated failure")
    with pytest.raises(ValueError, match="point count is invalid"):
        _validate_auto_measurements(doc)


def test_a_tracked_path_gets_one_reason():
    # A flat path read "tracked comet: ...; other
    # streaks: ...". One cause now; the rest is in params.seed_details.
    rows, cols = 40, 160
    frames = np.arange(rows, dtype=float)
    track = pd.DataFrame(
        {"track_id": 3, "frame": frames, "y_px": 20.0, "x_px": 40.5 + frames}
    )
    movie, _gt = simulate(n_frames=40, n_microtubules=1, snr=10.0, seed=2)
    doc = build_document(movie, mode="line", lines_yx=[[[20.0, 0.0], [20.0, 159.0]]], auto_measure_streaks=False)
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = 3
    auto = auto_measure(doc, track_points=track)
    reason = auto["rois"][0]["reason"]
    assert reason is None or ";" not in reason


# --- v4: the whole tracked streak, piece by piece ----------------------------


def test_a_comet_that_changes_speed_is_covered_by_two_pieces():
    from mtrack.kymo_auto import measure_seeded_pieces

    img = _corridor_image(0.5, rows=60, cols=160, kink_at=25, slope2=1.6)
    frames = np.arange(60.0)
    track = np.where(frames < 25, 30 + 0.5 * frames, 42.5 + 1.6 * (frames - 25))
    pieces, reason = measure_seeded_pieces(img, frames, frames, track, track_id=3)
    assert reason is None
    assert len(pieces) == 2 and all(p.passes and p.extras["seeded"] for p in pieces)
    assert pieces[0].slope == pytest.approx(0.5, abs=0.05)
    assert pieces[1].slope == pytest.approx(1.6, abs=0.05)
    # No row in two pieces, and together they cover most of the track.
    assert pieces[0].rows.max() < pieces[1].rows.min()
    covered = sum(int(p.rows.max() - p.rows.min() + 1) for p in pieces)
    assert covered >= 0.8 * 60
    assert all(p.n_rows >= 6 for p in pieces)


@pytest.mark.parametrize("seed", (1, 2, 3))
def test_a_straight_jittery_streak_stays_one_piece(seed):
    # A breakpoint must not cut one straight streak into pieces that would
    # each count in the pooled median.
    from mtrack.kymo_auto import measure_seeded_pieces

    rng = np.random.default_rng(seed)
    rows, cols = 50, 160
    x = np.arange(cols, dtype=float)
    jitter = np.zeros(rows)
    for k in range(1, rows):
        jitter[k] = 0.8 * jitter[k - 1] + rng.normal(0, 0.3 * 0.6)
    img = np.ones((rows, cols))
    for t in range(rows):
        img[t] += np.exp(-0.5 * ((x - (30 + 1.7 * t + jitter[t])) / 1.3) ** 2)
    img += rng.normal(0, 0.08, img.shape)
    frames = np.arange(float(rows))
    pieces, _reason = measure_seeded_pieces(img, frames, frames, 30 + 1.7 * frames, track_id=1)
    passing = [p for p in pieces if p.passes]
    assert len(passing) == 1
    assert passing[0].slope == pytest.approx(1.7, abs=0.1)


def _tracked_record(sim):
    _movie, track, doc = sim
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = int(track["track_id"].iloc[0])
    doc["auto_measurements"] = auto_measure(doc, track_points=track)
    doc["kymograph_id"] = document_identity(doc)
    return doc


def test_record_lists_every_seeded_piece(sim):
    from mtrack.kymograph import _validate_auto_measurements

    doc = _tracked_record(sim)
    auto = doc["auto_measurements"]
    roi_id = doc["rois"][0]["id"]
    listed = auto["params"]["seeded_segment_ids"]
    assert listed and listed[0] == f"auto-{roi_id}-0"
    assert "+track_seeded_pieces" in auto["method"]
    check = auto["rois"][0]["cross_check"]
    assert set(check["segment_ids"]) <= set(listed)
    _validate_auto_measurements(doc)


def test_seeded_pieces_that_share_a_row_are_refused(sim):
    from mtrack.kymograph import _validate_auto_measurements

    doc = _tracked_record(sim)
    auto = doc["auto_measurements"]
    first = next(s for s in auto["segments"] if s["id"] == auto["params"]["seeded_segment_ids"][0])
    twin = copy.deepcopy(first)
    twin["id"] = f"auto-{first['roi_id']}-99"
    auto["segments"].append(twin)
    auto["params"]["seeded_segment_ids"].append(twin["id"])
    with pytest.raises(ValueError, match="share a row"):
        _validate_auto_measurements(doc)
    auto["params"]["seeded_segment_ids"][-1] = "auto-404-0"
    with pytest.raises(ValueError, match="not in the record"):
        _validate_auto_measurements(doc)


def test_each_piece_is_paired_with_the_tracker_over_its_own_frames():
    from mtrack.kymograph import _seeded_pieces_cross_check

    # coords_yx holds one vertex per distance sample, as a sampled ROI does.
    roi = {"source_track_id": 5, "coords_yx": [[10.0, float(i)] for i in range(201)], "step_px": 1.0}
    frames = np.arange(40.0)
    x = np.where(frames < 20, 10 + 1.0 * frames, 30 + 2.0 * (frames - 20))
    track = pd.DataFrame({"frame": frames, "y_px": 10.0, "x_px": x})

    def piece(i, f0, f1, slope):
        return {"id": f"auto-1-{i}", "status": "auto", "quality": {"passes": True},
                "start": {"frame": f0}, "end": {"frame": f1}, "rate": {"value": slope}}

    check = _seeded_pieces_cross_check(
        roi, [piece(0, 0.0, 19.0, 1.1), piece(1, 20.0, 39.0, 2.1)], None, track, 1.0, "px/frame"
    )
    assert check["segment_ids"] == ["auto-1-0", "auto-1-1"]
    # Elapsed-frame weights 19 and 19: kymograph (1.1 + 2.1) / 2, tracker (1 + 2) / 2.
    assert check["kymograph_rate"] == pytest.approx(1.6)
    assert check["tracker_rate"] == pytest.approx(1.5)


def _reader_straight(seed, n, width, innovation):
    rng = np.random.default_rng(seed)
    f = np.arange(float(n))
    jitter = np.zeros(n)
    for k in range(1, n):
        jitter[k] = 0.9 * jitter[k - 1] + rng.normal(0, innovation)
    x = np.arange(float(width))
    image = 1 + np.exp(-0.5 * ((x[None, :] - (30 + 1.7 * f + jitter)[:, None]) / 1.3) ** 2)
    return image + rng.normal(0, 0.08, image.shape), f


def test_reader_jitter_does_not_buy_a_constant_speed_comet_two_votes():
    # The slope-t rescue split this straight comet into
    # passing pieces 0-5 (1.751) and 13-47 (1.765).
    from mtrack.kymo_auto import measure_seeded_pieces

    image, f = _reader_straight(0, 50, 180, 0.4)
    pieces, _ = measure_seeded_pieces(image, f, f, 30 + 1.7 * f)
    assert sum(p.passes for p in pieces) <= 1


def test_reader_a_streak_retracing_two_pieces_is_dropped():
    # An unseeded segment over rows 35-59 shared 12 rows
    # with each of the last two pieces and survived the per-piece check.
    from types import SimpleNamespace

    from mtrack.kymograph import _overlaps_seeded, _union_of_pieces

    a = SimpleNamespace(rows=np.arange(20, 47), columns=30 + 1.75 * np.arange(20, 47))
    b = SimpleNamespace(rows=np.arange(47, 60), columns=30 + 1.84 * np.arange(47, 60))
    rows = np.append(np.arange(35, 59), 70)  # 12 rows on each piece, one on neither
    st = SimpleNamespace(rows=rows, columns=30 + 1.8 * rows)
    assert not _overlaps_seeded(st, a, 3.0) and not _overlaps_seeded(st, b, 3.0)
    assert _overlaps_seeded(st, _union_of_pieces([a, b]), 3.0)


def test_reader_clearing_the_seeded_list_is_refused(sim):
    from mtrack.kymograph import _validate_auto_measurements

    doc = _tracked_record(sim)
    doc["auto_measurements"]["params"]["seeded_segment_ids"] = []
    with pytest.raises(ValueError, match="missing from seeded_segment_ids"):
        _validate_auto_measurements(doc)


# --- v5: faint unseeded streaks are not measured ----------------------------
def _one_streak(amp, *, rows_on=(15, 45), noise=0.1, seed=0, rows=60, cols=120, slope=1.2):
    rng = np.random.default_rng(seed)
    x = np.arange(cols, dtype=float)
    img = np.ones((rows, cols))
    for t in range(*rows_on):
        img[t] += amp * np.exp(-0.5 * ((x - (40 + slope * (t - rows_on[0]))) / 1.3) ** 2)
    return img + rng.normal(0, noise, img.shape)


def _cut_off():
    import dataclasses

    from mtrack.kymo_auto import DEFAULT_PARAMS

    return dataclasses.replace(DEFAULT_PARAMS, faint_min_flank_z=0.0, faint_min_ridge_snr=0.0)


def test_a_short_faint_unseeded_streak_is_not_measured():
    from mtrack.kymo_auto import FAINT_REASON

    img = _one_streak(0.3, rows_on=(15, 25))  # 6-10 rows at ridge SNR about 4.3
    before, _ = measure_streaks(img, params=_cut_off())
    after, info = measure_streaks(img)
    assert any(s.passes for s in before)
    assert not any(s.passes for s in after)
    assert any(s.reason == FAINT_REASON for s in after)
    assert info["reason"]  # the path still says why nothing was measured


def test_a_clear_streak_and_a_long_faint_one_are_kept():
    clear, _ = measure_streaks(_one_streak(1.0))
    assert sum(s.passes for s in clear) == 1
    # 30 rows at ridge SNR about 4.5: the ridge floor is for short lines only.
    long_faint, _ = measure_streaks(_one_streak(0.3, seed=1))
    assert sum(s.passes for s in long_faint) == 1


def test_faint_params_are_recorded(sim):
    params = sim[2]["auto_measurements"]["params"]
    assert params["faint_min_flank_z"] == 9.25
    assert params["faint_min_ridge_snr"] == 6.75
    assert params["faint_long_rows"] == 16


def test_a_faint_downgrade_is_rechecked_from_the_pixels(sim):
    from mtrack.kymo_auto import FAINT_REASON, StreakParams
    from mtrack.kymograph import _auto_summaries

    _movie, _track, doc = sim
    # A genuine downgrade (thresholds no line can meet) validates: the
    # validator rebuilds the cut from the record's params and the pixels.
    strict = copy.deepcopy(doc)
    strict["auto_measurements"] = auto_measure(strict, params=StreakParams(faint_min_flank_z=1e9))
    strict["kymograph_id"] = document_identity(strict)
    segs = strict["auto_measurements"]["segments"]
    assert any(s["quality"]["reason"] == FAINT_REASON for s in segs)
    assert not any(s["quality"]["passes"] for s in segs)
    validate_document(strict)
    # A clear streak marked faint is refused.
    forged = copy.deepcopy(doc)
    auto = forged["auto_measurements"]
    seg = next(s for s in auto["segments"] if s["quality"]["passes"])
    seg["quality"]["passes"] = False
    seg["quality"]["reason"] = FAINT_REASON
    reasons = {r["roi_id"]: r["reason"] for r in auto["rois"]}
    checks = {r["roi_id"]: r["cross_check"] for r in auto["rois"]}
    auto["rois"], auto["pooled"] = _auto_summaries(forged, auto["segments"], reasons, checks)
    forged["kymograph_id"] = document_identity(forged)
    with pytest.raises(ValueError, match="disagrees with its cut-offs"):
        validate_document(forged)


def test_the_faint_cut_leaves_the_tracked_comet_alone(sim):
    _movie, track, doc = sim
    doc = copy.deepcopy(doc)
    doc["rois"][0]["source_track_id"] = int(track["track_id"].iloc[0])
    with_cut = auto_measure(doc, track_points=track)
    without = auto_measure(doc, track_points=track, params=_cut_off())
    ids = with_cut["params"]["seeded_segment_ids"]
    assert ids == without["params"]["seeded_segment_ids"]
    pick = lambda a: [s for s in a["segments"] if s["id"] in ids]
    assert pick(with_cut) == pick(without)
    assert with_cut["rois"][0]["cross_check"] == without["rois"][0]["cross_check"]


def test_counts_say_found_measured_and_left_out_with_reasons(sim):
    _movie, _track, doc = sim
    auto = doc["auto_measurements"]
    for row in auto["rois"] + [auto["pooled"]]:
        assert row["n_found"] == row["n_measured"] + row["n_left_out"]
        assert sum(group["n"] for group in row["left_out"]) == row["n_left_out"]
    for row in auto["rois"]:
        assert row["n_measured"] == row["n_segments"]
        assert row["n_start_to_end"] + row["n_end_to_start"] == row["n_measured"]
    assert auto["pooled"]["n_found"] == len(auto["segments"])
    assert auto["pooled"]["n_measured"] == auto["pooled"]["n_segments"]


def test_left_out_reasons_read_as_a_biologist_would_say_them():
    from mtrack.kymograph import left_out_group

    assert left_out_group("faint streak: not measured") == ("faint", "too faint")
    assert left_out_group("slope not distinct from zero (t < 5)") == ("uncertain", "speed uncertain")
    assert left_out_group("shorter than 6 rows") == ("short", "too short")
    assert left_out_group("moves less than 3 px") == ("still", "barely moves")
    assert left_out_group("anything", rejected=True) == ("rejected", "rejected in review")

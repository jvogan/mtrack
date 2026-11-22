"""The cell outline is checked against the comets; density counts detections; the
comparison figure draws only what it compares."""

from __future__ import annotations

import csv

import numpy as np
import pandas as pd
import pytest
from scipy import ndimage as ndi

from mtrack import biology
from mtrack.types import Calibration, Result, SourceMeta

from test_biology import H, N, PX, W, _neuron_mask, _process_tracks, _result
from test_publication_tables_and_csv import tracked  # noqa: F401 - the module-scoped fixture

PER_AREA = ("comet_density", "appearance_rate", "growth_away_from_body", "speed_by_region")
#: Outline tests use a neuron-sized field: 0.3 µm/px makes the 128 x 256 px fixture
#: 38 x 77 µm, the soma 6 µm in radius and the process 2 µm wide.
PXO = 0.3


def _comets_on(mask: np.ndarray, per_frame: int, n_frames: int = N, seed: int = 0) -> pd.DataFrame:
    """Detections scattered over ``mask``: ``per_frame`` in each frame."""
    rng = np.random.default_rng(seed)
    ys, xs = np.nonzero(mask)
    rows = []
    for f in range(n_frames):
        pick = rng.integers(0, ys.size, per_frame)
        rows += [{"frame": f, "id": len(rows) + k, "y_px": float(ys[i]), "x_px": float(xs[i])}
                 for k, i in enumerate(pick)]
    return pd.DataFrame(rows)


def _movie(mask: np.ndarray, vignette: float = 0.0, n: int = 8, seed: int = 1) -> np.ndarray:
    """A movie whose time average shows ``mask`` as cell, optionally with dark corners.

    Camera offset 170, background 45 and cell 100 above it at the centre: the demo
    control neurons' levels (dark level ~170, background ~215, corners ~180, dim
    processes). The cell 195 above the offset passes the old outline too."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W]
    r = np.hypot((yy - H / 2) / (H / 2), (xx - W / 2) / (W / 2)) / np.sqrt(2)
    light = 1.0 - vignette * r ** 2
    frames = 170 + (45 + 55 * mask[None].astype(float)) * light[None] + rng.normal(0, 3, (n, H, W))
    return np.stack([ndi.gaussian_filter(f, 0.7) for f in frames])


# --------------------------------------------------------------- item 2: the outline
def test_check_outline_trusts_an_outline_the_comets_fill_and_rejects_the_two_failures():
    mask = _neuron_mask()
    det = _comets_on(mask, 60)
    good = biology.check_outline(mask, det, PXO)
    assert good["trusted"], good
    # Too big: the outline takes in background no comet reaches.
    big = biology.check_outline(np.ones((H, W), bool), det, PXO)
    assert not big["trusted"] and "reach only" in big["reason"] and big["coverage"] < 0.8
    # Too small: it misses the far half of the process, and the comets on it.
    yy, xx = np.mgrid[0:H, 0:W]
    miss = biology.check_outline(mask & (xx < 150), det, PXO)
    assert not miss["trusted"] and "lie outside it" in miss["reason"] and miss["outside_share"] > 0.05


def test_an_outline_with_no_comet_inside_writes_valid_json():
    """No comet inside the outline leaves the density ratio undefined: null,
    not infinity, which strict JSON (allow_nan=False) refuses, and which made
    every connector run with a biology file fail on a movie with no cell."""
    import json

    mask = _neuron_mask()
    det = _comets_on(~mask, 20)
    check = biology.check_outline(mask, det, PXO)
    assert not check["trusted"] and check["reason"] == "no comet lies inside it"
    assert check["outside_density_ratio"] is None
    json.dumps(check, allow_nan=False)


def test_dark_corners_do_not_make_the_lit_field_the_outline():
    # Two of three sister control neurons read 2.6 and 3.8 comets per 100 µm² because
    # Otsu split dark corners from the lit field and took the field as cell.
    mask = _neuron_mask()
    frames = _movie(mask, vignette=0.78)
    found, info = biology.cell_mask_from_movie(frames, PXO, detections=_comets_on(mask, 60))
    assert 0.8 < found.sum() / mask.sum() < 1.3, (found.sum() / mask.sum(), info)
    assert info["trusted"], info


def test_an_untrusted_outline_gives_not_measured_never_a_number():
    mask = _neuron_mask()
    frames = _movie(mask)
    # The comets lie in a band far from the bright planted cell, so the outline and
    # the comets disagree, and the comets do not reach the whole field either.
    yy, _xx = np.mgrid[0:H, 0:W]
    result = _result(_process_tracks())
    result.detections = _comets_on(yy >= 100, 40)
    doc = biology.measure(result, frames, n_boot=20)
    assert doc["cell_outline"]["trusted"] is False, doc["cell_outline"]
    for key in PER_AREA:
        e = doc["measurements"][key]
        assert e["value"] is None, (key, e["value"])
        assert e["not_measurable"].startswith("the cell outline failed its check: "), e["not_measurable"]
    assert doc["cell_body"] is None
    text = biology.format_table(doc)
    assert "the cell outline failed its check" in text and "per 100 µm²" not in text.split("Not measurable")[0]


def test_a_loop_of_processes_does_not_fill_with_background():
    # A ring-shaped cell: the enclosed background holds no comets and stays outside.
    yy, xx = np.mgrid[0:H, 0:W]
    r = np.hypot(yy - 64, xx - 128)
    ring = (r <= 50) & (r >= 42)
    frames = _movie(ring)
    found, info = biology.cell_mask_from_movie(frames, PXO, detections=_comets_on(ring, 40))
    assert not found[64, 128] and found.sum() < 0.6 * (r <= 50).sum(), info


def test_the_cell_body_is_central_not_a_bright_clump_on_a_process():
    # A blob at the end of a long process is thicker than the soma the processes leave.
    yy, xx = np.mgrid[0:H, 0:W]
    soma = np.hypot(yy - 64, xx - 60) <= 16
    arms = (((np.abs(yy - 64) <= 3) & (xx >= 10) & (xx <= 215))
            | ((np.abs(xx - 60) <= 3) & (yy >= 5) & (yy <= 123)))
    blob = np.hypot(yy - 64, xx - 222) <= 19
    body = biology.find_cell_body(soma | arms | blob, PXO)
    assert abs(body["centre_yx"][1] - 60) <= 3, body["centre_yx"]


# --------------------------------------------------------------- item 3: density
def test_density_counts_detections_not_kept_tracks():
    mask = _neuron_mask()
    result = _result(_process_tracks())  # nine tracks
    result.detections = _comets_on(mask, 20)  # twenty comets a frame, most never tracked
    e = biology.measure(result, cell_mask=mask, n_boot=20)["measurements"]["comet_density"]
    area = mask.sum() * PX * PX
    assert e["value"] == pytest.approx(20 / area * 100, rel=1e-6)
    assert e["counted"] == "detections" and e["n"]["frames"] == N
    assert e["tracked_points_per_100um2"] < 0.3 * e["value"]


def test_density_subtracts_the_false_detections_expected_at_the_noise_floor(monkeypatch):
    mask = _neuron_mask()
    result = _result(_process_tracks())
    result.detections = _comets_on(mask, 20)
    monkeypatch.setattr(biology, "_false_detections_per_px", lambda r, shape: 4.0 / mask.sum())
    e = biology.measure(result, cell_mask=mask, n_boot=20)["measurements"]["comet_density"]
    area = mask.sum() * PX * PX
    assert e["false_detections_per_frame"] == pytest.approx(4.0)
    assert e["value"] == pytest.approx(16 / area * 100, rel=1e-6)


def test_density_is_not_measured_when_comets_crowd_the_whole_field():
    # Simulated: comets over the whole field at 18 per 100 µm² read 37% low.
    result = _result(_process_tracks())
    result.detections = _comets_on(np.ones((H, W), bool), 80)  # 24 per 100 µm² of field
    e = biology.measure(result, cell_mask=np.ones((H, W), bool), n_boot=20)["measurements"]["comet_density"]
    assert e["value"] is None and "crowd the whole field" in e["not_measurable"]


def test_false_detections_at_the_floor_come_from_the_run_detector():
    res = Result(source=SourceMeta(n_frames=3, height_px=96, width_px=96),
                 calib=Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user"),
                 params={"detect": {"method": "dog", "sigma_px": 1.3, "threshold_snr": 2.0,
                                    "min_separation_px": 2.7, "edge_margin_px": 2.7}})
    low = biology._false_detections_per_px(res, (96, 96))
    res.params["detect"]["threshold_snr"] = 5.4
    high = biology._false_detections_per_px(res, (96, 96))
    assert low > 1e-3 and high < low / 20
    res.params["detect"]["threshold_abs"] = 50.0
    assert biology._false_detections_per_px(res, (96, 96)) is None


def test_a_result_stored_without_detections_has_no_density():
    result = _result(_process_tracks())
    result.detections = result.detections.iloc[0:0]
    result.detections_present = False
    e = biology.measure(result, cell_mask=_neuron_mask(), n_boot=20)["measurements"]["comet_density"]
    assert e["value"] is None and "without its detections" in e["not_measurable"]


def test_the_floor_correction_leaves_out_the_edge_margin_and_refuses_quantized_noise():
    # Reader finding: null detections exclude the edge margin, so their rate is per
    # interior pixel; and a floor built from white noise says nothing about quantized data.
    res = Result(source=SourceMeta(n_frames=3, height_px=96, width_px=96),
                 calib=Calibration(pixel_size_um=0.3, frame_interval_s=1.0, source="user"),
                 params={"detect": {"method": "dog", "sigma_px": 1.3, "threshold_snr": 2.0,
                                    "min_separation_px": 2.7, "edge_margin_px": 20.0}})
    from mtrack.detect import detect_spots
    from mtrack.types import Movie

    frames = np.random.default_rng(0).normal(100.0, 10.0, (4, 96, 96)).astype(np.float32)
    n = len(detect_spots(Movie(frames=frames, calib=res.calib), **res.params["detect"]))
    assert biology._false_detections_per_px(res, (96, 96)) == pytest.approx(n / (4 * 56 * 56))
    quantized = np.round(np.random.default_rng(4).normal(100, 0.2, (5, 96, 96)))
    assert "white noise" in biology._floor_unknown(res, quantized)
    assert biology._floor_unknown(res, frames) is None


def test_comets_around_a_small_cell_do_not_make_the_field_the_outline():
    # Reader finding: comets everywhere around a small bright cell are not a cell that
    # fills the field.
    result = _result(_process_tracks())
    result.detections = _comets_on(np.ones((H, W), bool), 80)
    doc = biology.measure(result, _movie(_neuron_mask()), n_boot=20)
    assert doc["cell_outline"]["trusted"] is False and doc["cell_outline"]["fraction_of_field"] < 0.5
    assert doc["measurements"]["comet_density"]["value"] is None


def test_an_outline_edge_that_cuts_through_the_comets_is_not_trusted():
    # Reader finding: detections just outside a thin outline pass the 1 µm outside tests
    # but are not counted; the inside share catches it.
    yy, xx = np.mgrid[0:H, 0:W]
    stripe = (yy >= 62) & (yy <= 66) & (xx >= 80) & (xx <= 220)
    det = _comets_on(stripe, 20)
    det.loc[det.index % 20 != 0, "y_px"] = 68.0
    c = biology.check_outline(stripe, det, PXO)
    assert c["outside_share"] == 0.0 and c["inside_share"] < 0.1 and not c["trusted"]
    # With coverage satisfied, the inside share alone decides.
    det2 = pd.concat([det, _comets_on(stripe, 3, seed=5)], ignore_index=True)
    c2 = biology.check_outline(stripe, det2, PXO)
    assert c2["coverage"] >= 0.8 and c2["outside_share"] == 0.0, c2
    assert not c2["trusted"] and "edge cuts" in c2["reason"], c2


# --------------------------------------------------------------- item 5: the figure
def test_comparison_figure_draws_only_compared_rows_and_lists_the_rest(tracked, monkeypatch, tmp_path):
    pytest.importorskip("matplotlib")
    from mtrack import batch_biology, table
    from test_figures_and_batch_biology import _document, _fake_measure

    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    document["biology"] = batch_biology.biology_block(document, results, None, n_boot=20)
    table.write_plot(document, tmp_path / "c.png")
    header = next(csv.reader((tmp_path / "c.csv").open()))
    # Density is compared; lifetime and length are "not compared"; away share has no DMSO value.
    assert header[2:] == ["Movie median growth speed (µm/min)", "Comet density (per 100 µm²)"]
    svg = (tmp_path / "c.svg").read_text()
    flat = " ".join(svg.replace("<", " <").split())
    # The rows not compared are named in the summary, not under the picture.
    assert "Not compared" not in flat
    summary = batch_biology.format_biology(document["biology"])
    assert "tracked growth lifetime" in summary and "tracked growth length" in summary
    assert "heading away from the cell body" in summary.lower() and "heading away" not in flat.lower()
    assert "not compared: falls with comet density" not in flat

"""The comparison figure, biology by group, the single-movie figure's two fixes, and export."""

from __future__ import annotations

import csv
import math
import re

import numpy as np
import pytest
from scipy.stats import t as student

from mtrack import batch_biology, biology, cli, io, table

pytest.importorskip("matplotlib")

from test_biology import _neuron_mask, _process_tracks, _result  # noqa: E402
from test_publication_tables_and_csv import _movie, tracked  # noqa: E402,F401

SPEEDS = {"c1": 21.0, "c2": 23.0, "c3": 20.0, "t1": 17.0, "t2": 18.5, "t3": 18.0}
DENSITY = {"c1": 10.0, "c2": 14.0, "c3": 12.0, "t1": 20.0, "t2": 26.0, "t3": 29.0}
LIFE = {"c1": 6.0, "c2": 7.0, "c3": 6.0, "t1": 8.0, "t2": 9.0, "t3": 9.0}
AWAY = {"c1": None, "c2": None, "c3": None, "t1": 80.0, "t2": 85.0, "t3": 90.0}


def _document(tracked):
    labels = list(SPEEDS)
    results = [_movie(tracked, i % 4) for i in range(6)]
    # Distinct acquisitions: the table refuses one movie given twice.
    for i, result in enumerate(results):
        result.source.filename = f"{labels[i]}_220412.tif"
        result.source.sha256 = f"{i:064x}"
    document = table.stats_table(results, labels=labels, groups=["DMSO"] * 3 + ["taxol"] * 3)
    for movie in document["movies"]:
        movie["growth_median_um_min"] = SPEEDS[movie["label"]]
    for group in document["groups"]:
        group["medians_um_min"] = [SPEEDS[label] for label in group["movie_labels"]]
    document.update(table._comparisons(document["movies"], document["groups"], None))
    return document, results


def _fake_measure(monkeypatch):
    labels = iter(SPEEDS)
    real = biology.measure

    def measure(result, movie=None, **kwargs):
        label = next(labels)
        doc = real(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=20)
        m = doc["measurements"]
        m["growth_lifetime"]["value"] = LIFE[label]
        m["comet_density"]["value"] = DENSITY[label]
        m["growth_away_from_body"]["value"] = AWAY[label]
        if AWAY[label] is None:
            m["growth_away_from_body"]["not_measurable"] = "the cell has no elongated processes"
        return doc

    monkeypatch.setattr(biology, "measure", measure)
    monkeypatch.setattr(biology, "_as_result", lambda value: value)


def _welch_ci(a, b):
    va, vb = np.var(a, ddof=1) / len(a), np.var(b, ddof=1) / len(b)
    df = (va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1))
    half = student.ppf(0.975, df) * math.sqrt(va + vb)
    d = np.mean(b) - np.mean(a)
    return d, d - half, d + half


# ----------------------------------------------------------------- item 1
def test_title_is_the_result_in_plain_words_with_its_interval(tracked):
    document, _ = _document(tracked)
    c = document["comparisons"][0]
    d, lo, hi = _welch_ci([21, 23, 20], [17, 18.5, 18])
    assert c["difference_um_min"] == pytest.approx(d, abs=1e-6)
    title = batch_biology._result_words(c)
    pct = abs(100 * d / np.mean([21, 23, 20]))
    assert title == (f"Growth {pct:.0f}% slower, taxol against DMSO: {d:+.1f} µm/min, "
                     f"95% CI {lo:+.1f} to {hi:+.1f}")
    assert c["p_value"] is None and "p =" not in title


def test_an_interval_through_zero_is_titled_no_difference():
    c = {"group": "taxol", "reference": "DMSO", "difference_um_min": -1.18, "difference_pct": -7.7,
         "ci95_um_min": [-3.12, 0.76], "p_value": None, "verdict": "includes_zero"}
    assert batch_biology._result_words(c).startswith("No difference shown, taxol against DMSO: -1.2")
    c.update(verdict="excludes_zero", p_value=0.012, ci95_um_min=[-2.0, -0.4])
    assert batch_biology._result_words(c).endswith("95% CI -2.0 to -0.4, p = 0.012")


def test_a_missing_estimate_is_titled_no_estimate_not_no_difference():
    # A group without a usable growth rate gives no estimate; "No difference" read as equal groups.
    c = {"group": "taxol", "reference": "DMSO", "difference_um_min": None, "verdict": "no_interval"}
    title = batch_biology._result_words(c)
    assert title == "No estimate, taxol against DMSO: a group has no usable growth rate"
    assert "difference" not in title.lower()


@pytest.mark.parametrize("label", ["taxol", "2022-04-12"])
def test_the_title_never_starts_with_the_group_label(label):
    """Growth is the subject: a label may be a drug or a date, which neither grows nor reads."""
    base = {"group": label, "reference": "DMSO", "difference_um_min": -3.5, "difference_pct": -17.2,
            "ci95_um_min": [-6.3, -0.7], "p_value": None}
    titles = {}
    for verdict in ["excludes_zero", "includes_zero", "within_artefact", "settings_differ", "no_interval"]:
        titles[verdict] = batch_biology._result_words({**base, "verdict": verdict})
    titles["none"] = batch_biology._result_words({**base, "difference_um_min": None})
    for verdict, title in titles.items():
        assert not title.lower().startswith(label.lower()), (verdict, title)
        assert f"{label} against DMSO" in title, (verdict, title)
        assert " grows " not in title and f"{label} reads" not in title, (verdict, title)
    assert titles["excludes_zero"] == f"Growth 17% slower, {label} against DMSO: -3.5 µm/min, 95% CI -6.3 to -0.7"
    assert titles["within_artefact"].startswith(f"Growth reads 17% slower within the acquisition artefact, {label}")
    assert titles["settings_differ"].startswith(f"Growth reads 17% slower, {label} against DMSO: -3.5")


def test_figure_has_no_sem_and_the_plotted_means_equal_the_text(tracked, tmp_path):
    document, _ = _document(tracked)
    path = table.write_plot(document, tmp_path / "conditions.svg")
    svg = path.read_text()
    assert "SEM" not in svg and "±" not in svg
    flat = " ".join(re.sub(r"<[^>]+>", " ", svg).split())
    # The title is the answer, broken after its colon; the support sentence stays in the summary.
    assert batch_biology._result_words(document["comparisons"][0]) in flat
    assert document["comparisons"][0]["support"][:40] not in svg
    assert document["comparisons"][0]["support"] in table.format_table(document)
    rows = list(csv.reader((tmp_path / "conditions.csv").open()))
    assert rows[0] == ["group", "movie", "Movie median growth speed (µm/min)"]
    means = {row[0]: float(row[2]) for row in rows if row[1] == "mean of movies"}
    c = document["comparisons"][0]
    assert means["DMSO"] == pytest.approx(c["means_um_min"][0], abs=1e-5)
    assert means["taxol"] == pytest.approx(c["means_um_min"][1], abs=1e-5)
    assert (tmp_path / "conditions.png").read_bytes().startswith(b"\x89PNG")


# ----------------------------------------------------------------- item 2
def test_biology_by_group_compares_where_valid_and_says_why_not(tracked, monkeypatch):
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    rows = {row["name"]: row for row in block["rows"]}
    # Growth speed is the comparison text's number, not a second estimate.
    speed = rows["growth_speed"]["comparisons"][0]
    assert speed["difference"] == document["comparisons"][0]["difference_um_min"]
    density = rows["comet_density"]
    assert [g["mean"] for g in density["groups"]] == pytest.approx([12.0, 25.0])
    d, lo, hi = _welch_ci([10, 14, 12], [20, 26, 29])
    assert density["comparisons"][0]["difference"] == pytest.approx(d, abs=1e-5)
    assert density["comparisons"][0]["ci95"] == pytest.approx([lo, hi], abs=1e-5)
    for key in ("growth_lifetime", "growth_length"):
        assert "cross or blur" in rows[key]["comparisons"][0]["not_compared"]
    away = rows["growth_away_from_body"]
    assert away["groups"][0]["n"] == 0 and away["groups"][1]["mean"] == pytest.approx(85.0)
    assert "no movie in DMSO has a value: the cell has no elongated processes" == away["comparisons"][0]["not_compared"]
    text = block["table_text"]
    line = next(x for x in text.splitlines() if x.startswith("Comet density"))
    assert "12.0 per 100 µm² (3)" in line and "25.0 per 100 µm² (3)" in line and f"{d:+.3g}" in line
    assert "Not compared: tracked growth lifetime and tracked growth length, because a track ends" in text
    assert "SEM" not in text


def test_comparison_figure_gets_biology_panels_with_the_same_design(tracked, monkeypatch, tmp_path):
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    document["biology"] = batch_biology.biology_block(document, results, None, n_boot=20)
    table.write_plot(document, tmp_path / "c.png")
    rows = list(csv.reader((tmp_path / "c.csv").open()))
    # Only compared rows get a panel: lifetime and length are not compared,
    # and the away share has no DMSO value.
    assert rows[0][2:] == ["Movie median growth speed (µm/min)", "Comet density (per 100 µm²)"]
    taxol = next(row for row in rows if row[:2] == ["taxol", "mean of movies"])
    assert float(taxol[3]) == pytest.approx(25.0)
    svg = (tmp_path / "c.svg").read_text()
    # The rows not compared are listed in the summary, not under the picture.
    assert "Not compared" not in svg and "SEM" not in svg
    # The panel rounds its difference as the reply does: one decimal, not "+3.52".
    d, lo, hi = _welch_ci([10, 14, 12], [20, 26, 29])
    flat = " ".join(re.sub(r"<[^>]+>", " ", svg).split())
    assert f"{d:+.1f} per 100 µm² (+108%), CI {lo:+.1f} to {hi:+.1f}" in flat
    assert not re.search(r"CI [-+]\d+\.\d\d", flat)


def test_cli_table_writes_biology_and_says_where_in_one_line(tracked, tmp_path, monkeypatch, capsys):
    paths = []
    for i, label in enumerate(SPEEDS):
        result = _movie(tracked, i % 4)
        result.source.filename = f"{label}_220412.tif"
        result.source.sha256 = f"{i:064x}"
        paths.append(str(io.write_result(result, tmp_path / f"{label}.json")))
    groups = sum((["--group", g] for g in ["DMSO"] * 3 + ["taxol"] * 3), [])
    assert cli.main(["table", *paths, *groups, "--biology", "-o", str(tmp_path / "out"),
                     "--plot", str(tmp_path / "fig.png")]) == 0
    out = capsys.readouterr().out
    assert "Biology by group" in out and "Tracked growth lifetime" in out
    wrote = [line for line in out.splitlines() if line.startswith("wrote ")]
    assert len(wrote) == 1
    for name in ("out_biology.csv", "fig.png", "fig.svg", "fig.csv"):
        assert name in wrote[0] and (tmp_path / name).exists()
    header = next(csv.reader((tmp_path / "out_biology.csv").open()))
    assert header[:4] == ["measurement", "unit", "DMSO mean of movies", "DMSO movies"]


# ----------------------------------------------------------------- item 3
def test_density_line_and_csv_cover_every_frame(tmp_path):
    # Density counts detections, which no track filter cuts at the movie's ends.
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=20)
    e = doc["measurements"]["comet_density"]
    lo_f, hi_f = e["series_frames"]
    assert (lo_f, hi_f) == (0, doc["source"]["n_frames"] - 1)
    biology.summary_figure(doc, tmp_path / "fig.png")
    rows = list(csv.reader((tmp_path / "fig.csv").open()))
    col = rows[0].index("Time (s)")
    times = [float(row[col]) for row in rows[1:] if len(row) > col and row[col] != ""]
    dt = doc["source"]["frame_interval_s"]
    assert times[0] == pytest.approx(lo_f * dt) and times[-1] == pytest.approx(hi_f * dt)
    assert len(times) == hi_f - lo_f + 1


def test_lifetime_and_length_are_called_tracked_and_say_what_ends_a_track():
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=20)
    for key in ("growth_lifetime", "growth_length"):
        e = doc["measurements"][key]
        assert e["label"].startswith("Tracked growth")
        assert "crosses or blurs into another comet" in e["definition"]
        assert "30% short" in e["definition"] and "Not the microtubule's growth" in e["definition"]
    text = biology.format_table(doc)
    assert re.search(r"^Tracked growth lifetime ", text, re.M) and not re.search(r"^Growth lifetime ", text, re.M)


# ----------------------------------------------------------------- item 4
def test_single_movie_figure_writes_png_svg_csv_readable_at_832_px(tmp_path):
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=20)
    png = biology.summary_figure(doc, tmp_path / "fig.png")
    assert png.read_bytes().startswith(b"\x89PNG")
    svg = (tmp_path / "fig.svg").read_text()
    assert "Tracked growth lasts" in svg
    header = next(csv.reader((tmp_path / "fig.csv").open()))
    assert all(re.search(r"\(.+\)", name) or name.startswith("Direction along") for name in header)
    width_pt = float(re.search(r'width="([\d.]+)pt"', svg).group(1))
    sizes = [float(x) for x in re.findall(r"font(?:-size)?:\s*(?:[a-z0-9]+\s+)?([\d.]+)px", svg)]
    assert sizes and min(sizes) * 832 / width_pt >= 13.0


def test_comparison_figure_type_is_readable_at_832_px(tracked, tmp_path):
    document, _ = _document(tracked)
    svg = table.write_plot(document, tmp_path / "c.svg").read_text()
    width_pt = float(re.search(r'width="([\d.]+)pt"', svg).group(1))
    sizes = [float(x) for x in re.findall(r"font(?:-size)?:\s*(?:[a-z0-9]+\s+)?([\d.]+)px", svg)]
    assert sizes and min(sizes) * 832 / width_pt >= 13.0


def test_comparison_figure_is_landscape_and_readable_at_800_px(tracked, monkeypatch, tmp_path):
    # Portrait, the chat showed it 285 px wide with 4-7 px text and three caption sentences.
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    document["biology"] = batch_biology.biology_block(document, results, None, n_boot=20)
    svg = table.write_plot(document, tmp_path / "c.svg").read_text()
    width_pt = float(re.search(r'width="([\d.]+)pt"', svg).group(1))
    height_pt = float(re.search(r'height="([\d.]+)pt"', svg).group(1))
    assert width_pt > 1.5 * height_pt and width_pt <= 10 * 72
    sizes = [float(x) for x in re.findall(r"font(?:-size)?:\s*(?:[a-z0-9]+\s+)?([\d.]+)px", svg)]
    assert min(sizes) * 800 / width_pt >= 13.0 and max(sizes) >= 16
    flat = " ".join(re.sub(r"<[^>]+>", " ", svg).split())
    assert "Each point is one movie" not in flat and "Not compared" not in flat


# ------------------------------------------------- biological measurements
def _grouped(values, names, reps):
    movies = [dict(label=str(i), group=g, growth_rate_status="usable", growth_median_um_min=v)
              for i, (v, g) in enumerate(zip(values, names))]
    groups = []
    for g in dict.fromkeys(names):
        members = [m for m in movies if m["group"] == g]
        groups.append(dict(group=g, movie_labels=[m["label"] for m in members],
                           medians_um_min=[m["growth_median_um_min"] for m in members]))
    return dict(movies=movies, groups=groups, **table._comparisons(movies, groups, reps))


def test_lines_and_csv_use_the_experiment_means_the_comparison_used():
    d = _grouped([10, 10, 30, 20, 40, 42], ["A"] * 3 + ["B"] * 3, ["d1", "d1", "d2", "d1", "d2", "d2"])
    c = d["comparisons"][0]
    assert c["unit"] == "experiments" and c["means_um_min"] == pytest.approx([20, 30.5])
    _, raw = batch_biology.comparison_figure(d, "svg")
    rows = [r for r in csv.reader(raw.decode().splitlines()) if r[1] == "mean as compared"]
    assert [(r[0], float(r[2])) for r in rows] == [("A", pytest.approx(20)), ("B", pytest.approx(30.5))]


def test_each_comparison_keeps_its_own_replication_sentence():
    d = _grouped([10, 12, 20, 20, 22, 30, 40, 42], ["A"] * 3 + ["B"] * 3 + ["C"] * 2,
                 ["d1", "d1", "d2", "d1", "d1", "d2", "d3", "d3"])
    svg = batch_biology.comparison_figure(d, "svg")[0].decode()
    flat = " ".join(re.sub(r"<[^>]+>", " ", svg).split())
    for c in d["comparisons"]:
        assert f"{c['group']} against {c['reference']}:" in flat
        # Each comparison keeps its replication sentence in the summary, not in the picture.
        assert c["support"] in c["text"] and c["support"][:30] not in flat


def test_a_short_movie_still_has_a_density_from_its_detections():
    # Counted from tracks, an 8-frame movie has no frame whose tracks reach the filter at
    # both ends; detections need no track, so it has a density.
    r = _result([dict(id=0, y0=64.0, x0=90.0, vy=0.0, vx=2.0, start=0, end=7)])
    r.source.n_frames = 8
    e = biology.measure(r, cell_mask=np.ones((128, 256), bool), n_boot=2)["measurements"]["comet_density"]
    assert e["value"] == pytest.approx(1 / (128 * 256 * 0.01) * 100)


def test_new_comet_panel_values_reach_the_csv(tmp_path):
    yy, xx = np.mgrid[:128, :256]
    doc = biology.measure(_result(_process_tracks()), cell_mask=np.hypot(yy - 64, xx - 128) <= 40, n_boot=20)
    a = doc["measurements"]["appearance_rate"]
    assert doc["measurements"]["growth_away_from_body"]["value"] is None and a["value"] is not None
    biology.summary_figure(doc, tmp_path / "f.png")
    rows = list(csv.reader((tmp_path / "f.csv").open()))
    col = rows[0].index("New comets (per 100 µm² per min)")
    assert float(rows[1][col]) == pytest.approx(a["value"], abs=1e-3)


def test_the_track_ending_note_travels_with_the_table_and_figure(tmp_path):
    doc = biology.measure(_result(_process_tracks()), cell_mask=_neuron_mask(), n_boot=20)
    assert biology.TRACKED_NOTE in biology.format_table(doc)
    biology.summary_figure(doc, tmp_path / "f.png")
    assert "crosses, blurs, fades or leaves focus" in (tmp_path / "f.svg").read_text()


def test_a_density_comparison_carries_the_largest_noise_note_once(tracked, monkeypatch):
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    fake = biology.measure
    shares = iter([20, None, 12, 41, None, 33])

    def measure(result, movie=None, **kwargs):
        doc = fake(result, movie, **kwargs)
        pct = next(shares)
        if pct is not None:
            doc["measurements"]["comet_density"].update(
                status="usable_with_caveats", caveats=[biology.noise_caveat(pct)], noise_share_pct=pct)
        return doc

    monkeypatch.setattr(biology, "measure", measure)
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    rows = {row["name"]: row for row in block["rows"]}
    assert rows["comet_density"]["caveats"] == ["up to 41% of marks in bright regions are noise"]
    assert all("caveats" not in row for name, row in rows.items() if name != "comet_density")
    text = block["table_text"]
    assert text.count("bright regions") == 1
    assert "Comet density usable with caveats: up to 41% of marks in bright regions are noise." in text.splitlines()


def test_a_density_comparison_without_noise_notes_has_none(tracked, monkeypatch):
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    assert all("caveats" not in row for row in block["rows"])
    assert "usable with caveats" not in block["table_text"]


# ------------------------------------------------------------ noise and density
# Bright-region noise bounds (%) of the demo neurons (measured 2026-11-16).
DMSO_NOISE = [36, 41, 40, 45, 41, 38]
TAXOL_NOISE = [70, 76, 55, 69, 59, 70]


def test_noise_gate_on_the_demo_neurons_and_its_limits():
    assert batch_biology.noise_gate([DMSO_NOISE, TAXOL_NOISE]) == "up to 40% vs 66% of marks are noise"
    # Two halves of one condition: under the ceiling and within the margin, compared.
    assert batch_biology.noise_gate([DMSO_NOISE[:3], DMSO_NOISE[3:]]) is None
    assert batch_biology.noise_gate([[45, 45], [50, 50]]) is None
    assert batch_biology.noise_gate([[44], [50]]) == "up to 44% vs 50% of marks are noise"
    # Equal but high noise: the ceiling.
    assert batch_biology.noise_gate([[60, 62], [61, 63]]) == "up to 63% of a movie's marks are noise"
    assert batch_biology.noise_gate([[50, 50], [50, 50]]) is None
    # One group without a recorded bound: the gap cannot be checked. None recorded: as before.
    assert batch_biology.noise_gate([[], [40]]) == "noise share not recorded for one group"
    assert batch_biology.noise_gate([[], [60]]) == "noise share not recorded for one group"
    assert batch_biology.noise_gate([[], []]) is None
    # Unrounded: 50.1% passes the ceiling.
    assert batch_biology.noise_gate([[50.1], [50.1]]) == "up to 50% of a movie's marks are noise"


def _noise_measure(monkeypatch, shares):
    fake = biology.measure
    shares = iter(shares)

    def measure(result, movie=None, **kwargs):
        doc = fake(result, movie, **kwargs)
        pct = next(shares)
        doc["measurements"]["comet_density"].update(
            status="usable_with_caveats", caveats=[biology.noise_caveat(pct)], noise_share_pct=pct)
        return doc

    monkeypatch.setattr(biology, "measure", measure)


def test_density_is_not_compared_across_unequal_noise(tracked, monkeypatch):
    # Acceptance finding 4: "includes no difference" printed with 36-45% against 55-76%.
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    _noise_measure(monkeypatch, DMSO_NOISE[:3] + TAXOL_NOISE[:3])
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    density = {row["name"]: row for row in block["rows"]}["comet_density"]
    c = density["comparisons"][0]
    assert c["not_compared"] == "up to 39% vs 67% of marks are noise"
    assert c["noise_share_pct"] == [39.0, 67.0]
    assert "difference" not in c and "ci95" not in c
    # Per-group values and the row's noise note stay.
    assert [g["mean"] for g in density["groups"]] == pytest.approx([12.0, 25.0])
    lines = block["table_text"].splitlines()
    line = next(x for x in lines if x.startswith("Comet density"))
    cell = line.split("(3)")[-1].strip()
    assert cell == "not compared: up to 39% vs 67% of marks are noise" and len(cell.split()) <= 12
    assert "CI" not in line and "includes zero" not in line
    assert not any(x.startswith("Not compared: comet density") for x in lines)
    assert block["table_text"].count("39% vs 67%") == 1
    assert "Comet density usable with caveats: up to 76% of marks in bright regions are noise." in lines


def test_an_interval_that_includes_zero_is_not_read_as_the_same():
    # In the app (taxol against DMSO) "difference +0.0 points, 95% CI -10.0 to +10.1;
    # includes no difference" became "how they were oriented was the same in both groups".
    row = {"name": "orientation", "unit": "%"}
    spans = batch_biology.difference_words(row, {"difference": 0.033, "ci95": [-9.99, 10.06]})
    assert spans.endswith("; includes zero: not shown to differ, and not shown to be the same")
    assert "no difference" not in spans
    # The comparison figure cuts the cell at "; includes" for its panel title.
    assert "zero" not in spans.split("; includes")[0]
    excludes = batch_biology.difference_words(row, {"difference": 12.0, "ci95": [2.0, 22.0]})
    assert "zero" not in excludes and "the same" not in excludes


def test_density_is_still_compared_at_equal_moderate_noise(tracked, monkeypatch):
    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    _noise_measure(monkeypatch, [36, 41, 40, 45, 41, 38])
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    c = {row["name"]: row for row in block["rows"]}["comet_density"]["comparisons"][0]
    assert "not_compared" not in c and c["ci95"] is not None


def test_noise_bound_reads_shares_under_the_note_minimum():
    record = {"detect": {"noise_by_brightness": {"strata": {"bright": {"n_marks": 900, "noise_share_at_most": 0.05}}}}}
    assert biology.noise_bound_pct(record) == pytest.approx(5.0)
    record["detect"]["noise_by_brightness"]["strata"]["bright"]["n_marks"] = 49
    assert biology.noise_bound_pct(record) is None
    assert biology.noise_bound_pct({}) is None and biology.noise_bound_pct(None) is None


def test_density_gate_reads_the_unrounded_bound(tracked, monkeypatch):
    # A stated 50% from a 50.1% bound must not slip under the ceiling.
    from test_biology import _noise_record

    document, results = _document(tracked)
    _fake_measure(monkeypatch)
    _noise_measure(monkeypatch, [50] * 6)
    for result in results:
        result.params = _noise_record(0.501, 900)
    block = batch_biology.biology_block(document, results, None, n_boot=20)
    c = {row["name"]: row for row in block["rows"]}["comet_density"]["comparisons"][0]
    assert c["not_compared"] == "up to 50% of a movie's marks are noise" and "ci95" not in c

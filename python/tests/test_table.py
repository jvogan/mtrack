"""Movie tables preserve segment values, trust, and movie-level replication."""

from __future__ import annotations

import copy
import csv
import json
import math
import re
import statistics

import numpy as np
import pytest

import mtrack
from mtrack import batch_biology, cli, synth, table
from mtrack.io import read_result, result_to_dict, write_result
from mtrack.trust import trust_for_result


def _trust(result, growth="usable", events="usable_with_caveats"):
    """Explicit trust edits exercise presentation, without changing tracking."""
    result.qc["trust"] = {
        quantity: {
            "status": status,
            "blocking": [{"code": "linking_too_permissive", "source": "flag",
                          "reason": "Check the linking distance."}] if status == "withheld" else [],
            "caveats": [{"code": "few_tracks", "source": "flag", "reason": "Pool movies."}]
            if status == "usable_with_caveats" else [],
            "line": status,
            # Current rules store one; a block without it is reassessed.
            "next_step": "check the tracks by eye.",
        }
        for quantity, status in (("growth_rate", growth), ("event_rates", events))
    } | {"routine_notes": []}
    return result


@pytest.fixture(scope="module")
def tracked():
    movie, _ = synth.simulate_preset("easy", n_frames=24, height_px=72, width_px=88, seed=1)
    result = mtrack.track(movie, auto_params=False, sigma_px=1.3, threshold_snr=5,
                          min_separation_px=2.4, edge_margin_px=2.4, max_distance_px=8,
                          min_track_length_frames=5)
    assert len(result.segments[result.segments.kind == "growth"]) >= 2
    result.source.filename = "cell.tif"
    return result


def _distinct(tracked, count):
    """Trusted copies that are different movies, with the same source filename."""
    results = []
    for index in range(count):
        result = _trust(copy.deepcopy(tracked))
        result.source.sha256 = f"{index + 1:064x}"
        results.append(result)
    return results


def _read_csv(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.reader(stream))


def test_segment_statistics_equal_a_real_tracking_summary(tracked):
    result = _trust(copy.deepcopy(tracked))
    document = table.stats_table([result])
    row, = document["movies"]
    stored = result.summary["growth_rate_um_min"]
    for column, key in (("growth_median_um_min", "median"), ("growth_mean_um_min", "mean"),
                        ("growth_sd_um_min", "sd"), ("n_segments", "n")):
        assert row[column] == stored[key]
    assert [row["growth_q1_um_min"], row["growth_q3_um_min"]] == stored["iqr"]
    rates = result.segments.loc[result.segments.kind == "growth", "speed_um_min"].tolist()
    assert document["growth_rate_columns"] == {"cell": rates}
    assert row["growth_min_um_min"] == round(min(rates), 6)
    assert row["growth_max_um_min"] == round(max(rates), 6)
    assert "sem_um_min" not in row and "ci95_um_min" not in row
    json.dumps(document, allow_nan=False)


@pytest.mark.parametrize("status", ["withheld", "not_measured"])
def test_blocked_values_appear_nowhere(tracked, tmp_path, status):
    good = _trust(copy.deepcopy(tracked))
    blocked = _trust(copy.deepcopy(tracked), status, status)
    hidden = 97.654321123456
    blocked.segments.loc[blocked.segments.kind == "growth", "speed_um_min"] = hidden
    blocked.summary["growth_rate_um_min"].update(median=hidden, mean=hidden, iqr=[hidden, hidden])
    blocked.summary["dynamicity_um_min"] = hidden
    blocked.summary["catastrophe_freq_per_min"]["upper"] = hidden
    blocked.summary["catastrophe_freq_per_min"]["unexplained_termination_rate"] = hidden
    blocked.summary["percent_time"] = {"growth": hidden}
    blocked.summary["transition_counts"] = {"growth": {"shrink": 7654321}}
    document = table.stats_table([good, blocked], labels=["good", "blocked"], groups=["g", "g"])
    row = document["movies"][1]
    assert row["growth_rate_status"] == status
    assert row["event_rates_status"] == status
    assert row["growth_rate_reason"] == ("linking_too_permissive" if status == "withheld" else None)
    assert row["n_segments"] is None
    assert all(value is None for key, value in row.items()
               if key.startswith("growth_") and key not in {"growth_rate_status", "growth_rate_reason"})
    assert row["dynamicity_um_min"] is None
    assert row["percent_time_growth_pct"] is None
    assert row["transitions_growth_to_shrink"] is None
    assert "blocked" not in document["growth_rate_columns"]
    assert document["groups"][0]["movie_labels"] == ["good"]
    paths = table.write_table(document, tmp_path / "stats")
    texts = [path.read_text() for path in paths] + [table.format_table(document), json.dumps(document)]
    for text in texts:
        assert format(hidden, ".3g") not in text
        assert format(hidden, ".6g") not in text
        assert "7654321" not in text
    with paths[0].open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[1]["growth_median_um_min"] == rows[1]["n_segments"] == ""
    assert rows[1]["growth_rate_status"] == status
    assert status.replace("_", " ") in table.format_table(document)


def test_both_quantities_are_masked_independently(tracked):
    result = _trust(copy.deepcopy(tracked), "usable", "withheld")
    result.summary["dynamicity_um_min"] = 3.25
    row, = table.stats_table([result])["movies"]
    assert row["growth_median_um_min"] is not None
    assert row["dynamicity_um_min"] == 3.25
    assert row["comet_disappearance_per_min"] is None
    result = _trust(result, "withheld", "usable")
    row, = table.stats_table([result])["movies"]
    assert row["growth_median_um_min"] is None
    assert row["dynamicity_um_min"] is None
    assert row["comet_disappearance_per_min"] == result.summary["catastrophe_freq_per_min"]["upper"]


@pytest.mark.parametrize("status", ["withheld", "not_measured"])
def test_cli_never_writes_a_blocked_median(tracked, tmp_path, capsys, status):
    result = _trust(copy.deepcopy(tracked), status, status)
    median = result.summary["growth_rate_um_min"]["median"]
    source = write_result(result, tmp_path / "input.json")
    assert cli.main(["table", str(source), "-o", str(tmp_path / "out"),
                     "--group", "blocked", "--json", str(tmp_path / "table.json")]) == 0
    output = capsys.readouterr().out
    for path in [*tmp_path.glob("out_*.csv"), tmp_path / "table.json"]:
        output += path.read_text()
    for precision in (3, 6):
        assert format(median, f".{precision}g") not in output


def test_rejected_tracks_are_excluded_from_segment_values(tracked):
    result = _trust(copy.deepcopy(tracked))
    rejected = int(result.segments.iloc[0].track_id)
    result.track_stats["status"] = "unreviewed"
    result.track_stats.loc[result.track_stats.track_id == rejected, "status"] = "rejected"
    expected = result.segments.loc[
        (result.segments.kind == "growth") & (result.segments.track_id != rejected), "speed_um_min"].tolist()
    assert table.stats_table([result])["growth_rate_columns"]["cell"] == expected
    document = result_to_dict(result, include_detections=False)
    rates = table.stats_table([document])["growth_rate_columns"]["cell"]
    assert sorted(rates) == pytest.approx(sorted(expected), abs=5e-7)


def _fixed_document(tracked, rates, mode="comet", stored=None, movie_index=0):
    """A result document whose growth segments are exactly ``rates``.

    ``stored`` replaces the stored growth summary (none by default), so the
    statistics come from the segments unless a test supplies a matching block.
    """
    result = _trust(copy.deepcopy(tracked))
    document = result_to_dict(result, include_detections=False)
    document["source"]["sha256"] = f"{movie_index + 1:064x}"
    document["summary"].pop("growth_rate_um_min", None)
    if stored is not None:
        document["summary"]["growth_rate_um_min"] = stored
    for track in document["tracks"]:
        track["segments"] = []
    document["tracks"][0]["segments"] = [{"kind": "growth", "speed_um_min": rate} for rate in rates]
    document["params"]["measurement_contract"]["marker_mode"] = mode
    return document


def test_column_tables_are_ragged_and_lossless(tracked, tmp_path):
    values = [[1.2345678901234567, 2.345678901234567, 3.456789012345678], [8.76543210987654]]
    document = table.stats_table([_fixed_document(tracked, rates, movie_index=i) for i, rates in enumerate(values)],
                                 labels=["a,comma", "b"], groups=["A", "B"])
    paths = table.write_table(document, tmp_path / "col")
    rows = _read_csv(paths[1])
    assert rows[0] == ["a,comma (µm/min)", "b (µm/min)"]
    assert len(rows) == 4 and all(len(row) == 2 for row in rows)
    assert rows[-1][-1] == rows[-2][-1] == ""
    assert [[float(row[i]) for row in rows[1:] if row[i]] for i in range(2)] == values
    group_rows = _read_csv(paths[2])
    assert group_rows == [["A (µm/min)", "B (µm/min)"], [str(round(float(np.median(values[0])), 6)),
                                       str(round(values[1][0], 6))]]
    assert "groups" not in table.stats_table([_fixed_document(tracked, [1])])
    assert len(table.write_table(table.stats_table([_fixed_document(tracked, [1])]), tmp_path / "single")) == 2


def test_group_statistics_are_over_movie_medians(tracked, tmp_path):
    docs = [_fixed_document(tracked, rates, movie_index=i)
            for i, rates in enumerate(([10, 12, 14], [14], [20], [99]))]
    docs[-1]["qc"]["trust"]["growth_rate"]["status"] = "not_measured"
    document = table.stats_table(docs, groups=["pair", "pair", "single", "empty"])
    pair, single, empty = document["groups"]
    assert pair["medians_um_min"] == [12, 14]
    assert pair["n"] == 2 and pair["mean_um_min"] == 13
    assert pair["sd_um_min"] == round(math.sqrt(2), 6)
    assert pair["sem_um_min"] == 1
    # Student's t, df=1: tan(pi * (.975 - .5)) = 12.7062047361747...
    critical = math.tan(math.pi * (0.975 - 0.5))
    assert pair["ci95_um_min"] == pytest.approx([13 - critical, 13 + critical], abs=5e-7)
    assert pair["ci95_um_min"] == [round(bound, 6) for bound in pair["ci95_um_min"]]
    assert single["n"] == 1 and single["mean_um_min"] == 20
    assert single["sd_um_min"] is single["sem_um_min"] is single["ci95_um_min"] is None
    assert empty["n"] == 0 and empty["mean_um_min"] is None
    assert [group["n_movies"] for group in document["groups"]] == [2, 1, 1]
    paths = table.write_table(document, tmp_path / "groups")
    assert _read_csv(paths[2]) == [["pair (µm/min)", "single (µm/min)", "empty (µm/min)"],
                                 ["12.0", "20.0", ""], ["14.0", "", ""]]
    with paths[3].open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert float(rows[0]["ci95_low_um_min"]) == pair["ci95_um_min"][0]
    assert [row["n_movies"] for row in rows] == ["2", "1", "1"]
    assert [row["n"] for row in rows] == ["2", "1", "0"]
    assert rows[1]["ci95_low_um_min"] == rows[1]["ci95_high_um_min"] == ""
    assert "sem_um_min" not in rows[0]  # no SEM column (a comparison states its own interval)


def test_labels_are_unique_and_cli_announces_renames(tracked, tmp_path, capsys):
    results = _distinct(tracked, 4)
    document = table.stats_table(results, labels=["a", "a", "a_2", "a"])
    assert [row["label"] for row in document["movies"]] == ["a", "a_2", "a_2_2", "a_3"]
    assert len(document["label_changes"]) == 3
    paths = [write_result(result, tmp_path / f"result{index}.json") for index, result in enumerate(results[:2])]
    assert cli.main(["table", *map(str, paths)]) == 0
    captured = capsys.readouterr()
    assert "renamed to 'cell_2'" in captured.err
    result = results[0]
    result.source.filename = result.source.path = None
    path = write_result(result, tmp_path / "fallback.json")
    assert table.stats_table([path])["movies"][0]["label"] == "fallback"


@pytest.mark.parametrize("flag", ["--label", "--group"])
def test_cli_refuses_mismatched_counts_before_reading(flag, capsys):
    assert cli.main(["table", "missing1.json", "missing2.json", flag, "one"]) == 2
    assert f"{flag} must be given once per result (2)" in capsys.readouterr().err


@pytest.mark.parametrize("alias", ["input", "hardlink", "symlink", "destinations"])
def test_cli_refuses_destination_aliases(tracked, tmp_path, capsys, alias):
    path = write_result(_trust(copy.deepcopy(tracked)), tmp_path / "out_stats.csv")
    before = path.read_bytes()
    prefix = tmp_path / "out"
    args = ["table", str(path)]
    if alias == "input":
        args += ["-o", str(prefix)]
    elif alias in {"hardlink", "symlink"}:
        output = tmp_path / "alias.json"
        if alias == "hardlink":
            output.hardlink_to(path)
        else:
            output.symlink_to(path)
        args += ["--json", str(output)]
    else:
        path.rename(tmp_path / "result.json")
        args[1] = str(tmp_path / "result.json")
        first = tmp_path / "out_stats.csv"
        first.write_text("old")
        (tmp_path / "out_growth_rates.csv").hardlink_to(first)
        args += ["-o", str(prefix)]
    assert cli.main(args) == 2
    assert "aliases" in capsys.readouterr().err
    assert (path if alias != "destinations" else tmp_path / "result.json").read_bytes() == before
    assert not (tmp_path / "out_group_stats.csv").exists()


def test_cli_prints_dense_table_and_writes_or_replaces(tracked, tmp_path, capsys):
    path = write_result(_trust(copy.deepcopy(tracked)), tmp_path / "result.json")
    assert cli.main(["table", str(path)]) == 0
    output = capsys.readouterr().out
    assert len(output.splitlines()) == 2
    assert all(word in output for word in ("movie", "µm/min", "IQR", "tracks", "status", "cell"))
    assert "wrote" not in output
    prefix, json_path = tmp_path / "out", tmp_path / "table.json"
    args = ["table", str(path), "-o", str(prefix), "--group", "control", "--json", str(json_path)]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "wrote " in output and "mean of movie medians" in output
    assert output.count("wrote ") == 1
    document = json.loads(json_path.read_text())
    assert document == table.stats_table([read_result(path)], groups=["control"])
    assert cli.main(args) == 0
    assert "replaced " in capsys.readouterr().out
    assert cli.main(["table", str(path), "--json", str(tmp_path / "wrong.txt")]) == 2
    assert "must end in .json" in capsys.readouterr().err
    assert cli.main(["tabel"]) == 2
    assert "did you mean 'table'" in capsys.readouterr().err


def test_format_lines_are_short_and_rates_print_as_mtrack_track_prints_them(tracked):
    results = [_trust(result, status) for result, status in zip(_distinct(tracked, 4),
               ("usable", "usable_with_caveats", "withheld", "not_measured"))]
    document = table.stats_table(results, labels=[char * 24 for char in "abcd"], groups=["g" * 24] * 4)
    text = table.format_table(document)
    assert max(map(len, text.splitlines())) <= 104
    assert f"{document['movies'][0]['growth_median_um_min']:.2f}" in text
    assert "withheld: linking_too_permissive" in text
    results[2].qc["trust"]["growth_rate"]["blocking"][0]["code"] = "linking_gate_truncates_growth"
    text = table.format_table(table.stats_table(results, labels=[char * 24 for char in "abcd"]))
    assert max(map(len, text.splitlines())) <= 104  # two decimals cost three columns over 3 s.f.


def test_legacy_result_uses_trust_helper_for_objects_dicts_and_paths(tracked, tmp_path):
    result = copy.deepcopy(tracked)
    result.qc.pop("trust", None)
    expected = trust_for_result(result)
    dictionary = result_to_dict(result, include_detections=False)
    dictionary["qc"].pop("trust", None)
    path = write_result(result, tmp_path / "legacy.json")
    for value in (result, dictionary, path):
        row, = table.stats_table([value])["movies"]
        assert row["growth_rate_status"] == expected["growth_rate"]["status"]
        assert row["event_rates_status"] == expected["event_rates"]["status"]


def test_labelled_tip_estimates_and_masking(tracked):
    document = _fixed_document(tracked, [12, 14], mode="labelled_tip")
    document["summary"].update(
        catastrophe_freq_per_min={"point": 0.5}, catastrophe_freq_per_um={"upper": 0.025},
        rescue_freq_per_min=0.75, dynamicity_um_min=3.5,
        percent_time={"growth": 50, "pause": 20, "shrink": 30},
        transition_counts={"growth": {"shrink": 2}, "shrink": {"growth": 3}},
    )
    row, = table.stats_table([document])["movies"]
    assert row["catastrophe_per_min"] == 0.5
    assert row["catastrophe_per_um"] == 0.025 and row["rescue_per_min"] == 0.75
    assert row["dynamicity_um_min"] == 3.5 and row["percent_time_shrink_pct"] == 30
    assert row["transitions_growth_to_shrink"] == 2
    assert not any(key.startswith("comet_") for key in row)


def test_csv_and_json_writes_roll_back_together(tracked, tmp_path, monkeypatch, capsys):
    path = write_result(_trust(copy.deepcopy(tracked)), tmp_path / "input.json")
    prefix = tmp_path / "out"
    existing = tmp_path / "out_stats.csv"
    existing.write_text("old stats\n")
    import mtrack.io as m_io

    def fail_json(*args, **kwargs):
        raise OSError("simulated JSON write failure")

    monkeypatch.setattr(m_io, "_atomic_write_bytes", fail_json)
    assert cli.main(["table", str(path), "-o", str(prefix), "--json", str(tmp_path / "table.json")]) == 2
    captured = capsys.readouterr()
    assert "simulated JSON write failure" in captured.err and "wrote" not in captured.out
    assert existing.read_text() == "old stats\n"
    assert not (tmp_path / "out_growth_rates.csv").exists()


def test_write_table_rolls_back_all_csvs(tracked, tmp_path, monkeypatch):
    document = table.stats_table([_trust(copy.deepcopy(tracked))], groups=["g"])
    paths = table.write_table(document, tmp_path / "out")
    before = [path.read_bytes() for path in paths]
    real = table._atomic_write_bytes
    calls = 0

    def fail_second(path, data):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated CSV failure")
        return real(path, data)

    monkeypatch.setattr(table, "_atomic_write_bytes", fail_second)
    with pytest.raises(OSError, match="simulated CSV failure"):
        table.write_table(document, tmp_path / "out")
    assert [path.read_bytes() for path in paths] == before


def _numbers(path):
    """Every cell of a CSV that reads as a number."""
    cells = []
    for row in _read_csv(path):
        for cell in row:
            try:
                float(cell)
            except ValueError:
                continue
            cells.append(cell)
    return cells


# Review findings S1 to S4 ---------------------------------------------------


def test_formula_looking_text_is_neutralised_in_every_csv(tracked, tmp_path):
    labels = ['=HYPERLINK("http://x","y")', "+1", "-2", "@SUM(1+1)"]
    groups = ["=g1", "+g2", "-g3", "@g4"]
    documents = [_fixed_document(tracked, [-1.5, 2.5], movie_index=i) for i in range(len(labels))]
    documents[0]["source"]["filename"] = "=cmd.tif"
    documents[1]["source"]["filename"] = "\t+cmd.tif"
    document = table.stats_table(documents, labels=labels, groups=groups)
    paths = table.write_table(document, tmp_path / "f")
    stats = _read_csv(paths[0])
    assert [row[0] for row in stats[1:]] == ["'" + label for label in labels]
    assert [row[1] for row in stats[1:3]] == ["'=cmd.tif", "'\t+cmd.tif"]
    growth = _read_csv(paths[1])
    assert growth[0] == ["'" + label + " (µm/min)" for label in labels]
    assert growth[1] == ["-1.5"] * 4 and growth[2] == ["2.5"] * 4
    assert _read_csv(paths[2])[0] == ["'" + group + " (µm/min)" for group in groups]
    assert [row[0] for row in _read_csv(paths[3])[1:]] == ["'" + group for group in groups]
    for path in paths:
        for row in _read_csv(path):
            assert not any(cell.startswith(("=", "+", "@", "\t", "\r")) for cell in row)
    # JSON keeps the name as given; only the spreadsheet file is changed.
    assert document["movies"][0]["label"] == labels[0]
    assert table._cell(-2.5) == -2.5 and table._cell(3) == 3 and table._cell(None) is None
    assert table._cell("a=b") == "a=b" and table._cell("") == "" and table._cell("\rx") == "'\rx"


def test_a_tab_in_a_default_label_and_the_command_line_are_neutralised(tracked, tmp_path):
    document = _fixed_document(tracked, [1.0, 2.0])
    document["source"]["filename"] = "\tcell.tif"
    document = table.stats_table([document])
    assert document["movies"][0]["label"] == "\tcell"
    assert _read_csv(table.write_table(document, tmp_path / "t")[1])[0] == ["'\tcell (µm/min)"]
    path = write_result(_trust(copy.deepcopy(tracked)), tmp_path / "input.json")
    assert cli.main(["table", str(path), "-o", str(tmp_path / "c"), "--group", "@g",
                     "--label", '=HYPERLINK("http://x","y")']) == 0
    assert _read_csv(tmp_path / "c_growth_rates.csv")[0] == ["'=HYPERLINK(\"http://x\",\"y\") (µm/min)"]
    assert _read_csv(tmp_path / "c_group_stats.csv")[1][0] == "'@g"


def test_counts_print_as_integers_and_rates_with_two_decimals(tracked):
    document = table.stats_table([_fixed_document(tracked, [1.0, 2.0, 3.0])], groups=["g"])
    row, = document["movies"]
    row.update(n_growth_tracks=2048, n_segments=1500, growth_median_um_min=1234.5,
               growth_q1_um_min=0.000123, growth_q3_um_min=99.96)
    document["groups"][0].update(n=1500, n_movies=2048, mean_um_min=1234.5, sd_um_min=0.5)
    text = table.format_table(document)
    assert text.splitlines()[1].split()[:5] == ["cell", "1234.50", "0.00–99.96", "1500", "2048"]
    assert "1500 of 2048" in text
    assert "e+" not in text and "e-" not in text


def test_table_shows_the_figures_mtrack_track_shows(tracked):
    result = _trust(copy.deepcopy(tracked))
    line = cli._growth_rate_line(result, result.qc["trust"]["growth_rate"], result.summary)
    match = re.search(r"median (\S+) µm/min, IQR (\S+)-(\S+),", line)
    assert match, line
    row = table.format_table(table.stats_table([result])).splitlines()[1].split()
    assert row[1] == match[1] and row[2] == f"{match[2]}–{match[3]}"


def test_stored_summary_supplies_the_statistics_when_it_counts_the_same_segments(tracked):
    # Saved segments are rounded after the summary is computed, so a median
    # recomputed from them can sit one digit from the stored one.
    stored = {"n": 4, "median": 2.500001, "iqr": [1.750001, 3.250001], "mean": 2.500002,
              "sd": 1.290995, "mad": 1.0, "n_tracks_contributing": 2}
    keys = ("growth_median_um_min", "growth_q1_um_min", "growth_q3_um_min",
            "growth_mean_um_min", "growth_sd_um_min")
    row, = table.stats_table([_fixed_document(tracked, [1, 2, 3, 4], stored=stored)])["movies"]
    assert [row[key] for key in keys] == [2.500001, 1.750001, 3.250001, 2.500002, 1.290995]
    assert row["n_segments"] == 4 and row["growth_min_um_min"] == 1 and row["growth_max_um_min"] == 4
    computed = [2.5, 1.75, 3.25, 2.5, round(statistics.stdev([1, 2, 3, 4]), 6)]
    for other in ({**stored, "n": 5}, {**stored, "n": True}, {**stored, "iqr": "no"},
                  {**stored, "median": None}, {**stored, "sd": None}, "text", None):
        row, = table.stats_table([_fixed_document(tracked, [1, 2, 3, 4], stored=other)])["movies"]
        assert [row[key] for key in keys] == computed
    one = {**stored, "n": 1, "sd": None}
    row, = table.stats_table([_fixed_document(tracked, [5], stored=one)])["movies"]
    assert row["growth_median_um_min"] == 2.500001 and row["growth_sd_um_min"] is None


def test_exported_statistics_equal_the_stored_summary_exactly(tracked, tmp_path):
    result = _trust(copy.deepcopy(tracked))
    for source in (result, write_result(result, tmp_path / "result.json")):
        row, = table.stats_table([source])["movies"]
        stored = (read_result(source) if not hasattr(source, "summary") else source
                  ).summary["growth_rate_um_min"]
        assert [row["growth_median_um_min"], row["growth_q1_um_min"], row["growth_q3_um_min"],
                row["growth_mean_um_min"], row["growth_sd_um_min"]] == [
            stored["median"], *stored["iqr"], stored["mean"], stored["sd"]]
        assert row["n_segments"] == stored["n"]


def test_no_csv_statistic_carries_float_noise(tracked, tmp_path):
    rates = ([14.5, 14.866641, 14.866643, 15.0], [0.1, 0.2, 0.7], [1.1, 2.2, 3.3, 4.4])
    document = table.stats_table([_fixed_document(tracked, values, movie_index=i) for i, values in enumerate(rates)],
                                 groups=["g", "g", "g"])
    paths = table.write_table(document, tmp_path / "n")
    cells = [cell for path in (paths[0], paths[2], paths[3]) for cell in _numbers(path)]
    assert cells
    for cell in cells:
        assert "e" not in cell.lower()
        assert len(cell.partition(".")[2]) <= 6, cell
    header, first = _read_csv(paths[0])[:2]
    assert first[header.index("growth_median_um_min")] == "14.866642"  # not 14.866641999999999


def test_groups_say_how_many_movies_they_were_given_and_used(tracked, tmp_path, capsys):
    results = _distinct(tracked, 5)
    for result in results[2:4]:
        _trust(result, "withheld", "withheld")
    document = table.stats_table(results, groups=["g", "g", "g", "g", "h"])
    g, h = document["groups"]
    assert (g["n"], g["n_movies"], h["n"], h["n_movies"]) == (2, 4, 1, 1)
    assert len(g["movie_labels"]) == 2
    text = table.format_table(document)
    assert re.search(r"^g\s+2 of 4\s", text, re.MULTILINE) and re.search(r"^h\s+1 of 1\s", text, re.MULTILINE)
    rows = list(csv.DictReader(table.write_table(document, tmp_path / "g")[3].open(newline="")))
    assert [(row["group"], row["n"], row["n_movies"]) for row in rows] == [("g", "2", "4"), ("h", "1", "1")]
    json.dumps(document, allow_nan=False)


def test_the_same_movie_twice_is_refused_naming_both_inputs(tracked, tmp_path, capsys):
    result = _trust(copy.deepcopy(tracked))
    other = _distinct(tracked, 2)[1]
    with pytest.raises(ValueError, match=r"Inputs 1 and 3 are the same movie\. Remove one of them\."):
        table.stats_table([result, other, copy.deepcopy(result)])
    first = write_result(result, tmp_path / "a.json")
    second = write_result(result, tmp_path / "b.json")
    prefix = tmp_path / "out"
    for inputs in ([first, second], [first, first]):
        assert cli.main(["table", *map(str, inputs), "-o", str(prefix), "--group", "x", "--group", "x"]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        message = captured.err.strip()
        assert "same movie" in message and "Remove one of them" in message
        assert message.count(".") <= 3 + message.count(".json")
        assert f"1 ({inputs[0]})" in message and f"2 ({inputs[1]})" in message
        assert not list(tmp_path.glob("out_*"))
    assert cli.main(["table", str(first), str(write_result(other, tmp_path / "c.json"))]) == 0


def test_legacy_optional_source_defaults_do_not_depend_on_input_form(tracked, tmp_path):
    result = _trust(copy.deepcopy(tracked))
    result.source.sha256 = None
    legacy = result_to_dict(result)
    legacy.pop("result_id")
    for key in ("z_reduction", "axes_override", "raw_axes", "effective_axes",
                "axis_interpretation_source", "pixel_size_calibration_source",
                "frame_interval_calibration_source"):
        legacy["source"].pop(key, None)
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy))
    original = copy.deepcopy(legacy)
    loaded = read_result(path)
    for values in ([path, legacy], [legacy, path], [loaded, legacy], [legacy, loaded]):
        with pytest.raises(ValueError, match="same movie"):
            table.stats_table(values, groups=["A", "A"])
    assert legacy == original
    other = copy.deepcopy(legacy)
    other["source"]["filename"] = "another-cell.tif"
    assert len(table.stats_table([path, other])["movies"]) == 2


def test_redundant_collinear_region_vertices_do_not_create_a_movie(tracked):
    first, second = _distinct(tracked, 2)
    second.source.sha256 = first.source.sha256
    rectangle = [[2, 3], [2, 27], [19, 27], [19, 3]]
    first.params["roi"] = {"polygons_yx": [rectangle]}
    redundant = [[2, 3], [2, 11], [2, 27], [8, 27], [19, 27], [19, 3], [6, 3]]
    for vertices in (redundant, redundant[::-1], redundant[2:] + redundant[:2],
                     redundant + [redundant[0]]):
        second.params["roi"] = {"polygons_yx": [vertices]}
        with pytest.raises(ValueError, match="same movie"):
            table.stats_table([first, second])
    # A real bend changes the selection, even when it is close to an edge.
    second.params["roi"] = {"polygons_yx": [[[2, 3], [2.25, 11], *rectangle[1:]]]}
    assert len(table.stats_table([first, second])["movies"]) == 2


def test_a_distance_chosen_by_mtracks_own_search_is_not_called_a_user_choice(tracked):
    """The linking search reruns at its advised distance; no user set that value."""
    results = _distinct(tracked, 3)
    for result, distance in zip(results, (6.8, 5.5, 5.9)):
        result.params["detect"].update(threshold_snr=5.3, threshold_snr_source="suggested")
        result.params["link"].update(linking_distance_px=distance,
                                    gate_source="nearest_neighbour_percentile")
    # What check.settle_track leaves after its search passed at 5.5 px.
    results[1].params["link"].update(gate_source="user", settled_by_search=True)
    results[1].qc["linking_search"] = {"tried_px": [7.1, 5.5], "chosen_px": 5.5, "outcome": "passed"}
    labels = ["cell A", "cell B", "cell C"]
    document = table.stats_table(results, labels=labels)
    assert [movie["linking_distance_source"] for movie in document["movies"]] == ["measured"] * 3
    text = table.format_table(document)
    assert "(user)" not in text and "linking_distance_px differs" not in text
    assert "linking_distance_px measured per movie: 5.50–6.80 px." in text
    # A distance the user did give keeps its label.
    results[1].params["link"].pop("settled_by_search")
    results[1].qc.pop("linking_search")
    text = table.format_table(table.stats_table(results, labels=labels))
    assert "cell B=5.50 px (user)" in text and "linking_distance_px differs:" in text


def test_settings_notices_separate_measured_ranges_from_user_choices(tracked):
    results = _distinct(tracked, 3)
    for result, threshold, distance in zip(results, (4.9, 5.0, 5.4), (8.123456789, 11.987654321, 9.3)):
        result.params["detect"].update(threshold_snr=threshold, threshold_snr_source="suggested")
        result.params["link"].update(linking_distance_px=distance,
                                    gate_source="nearest_neighbour_percentile")
    labels = ["cell A", "cell B", "cell C"]
    document = table.stats_table(results, labels=labels)
    lines = table.format_table(document).splitlines()[4:]
    assert lines == [
        # Every movie measured, so the range names none of them.
        "threshold_snr measured per movie: 4.90–5.40. Inspect detection overlays.",
        "linking_distance_px measured per movie: 8.12–11.99 px.",
    ]
    assert [movie["linking_distance_source"] for movie in document["movies"]] == ["measured"] * 3
    # Missing provenance stays unknown; an automatic floor is not a measurement.
    results[1].params["detect"].pop("threshold_snr_source")
    results[1].params["link"].pop("gate_source")
    results[2].params["detect"]["threshold_snr_source"] = "detector_default"
    results[2].params["link"]["gate_diagnostics"] = {"reason": "no consecutive frame pairs with detections"}
    document = table.stats_table(results, labels=labels)
    assert [movie["linking_distance_source"] for movie in document["movies"]] == ["measured", None, "default"]
    text = table.format_table(document)
    assert "cell B=5.00 (unknown)" in text and "cell C=5.40 (default)" in text
    assert "cell B=11.99 px (unknown)" in text and "cell C=9.30 px (default)" in text
    assert "differs:" not in text
    results[2].params["detect"]["threshold_snr_source"] = "suggested"
    results[2].params["link"].pop("gate_diagnostics")
    results[2].params["link"]["gate_source"] = "clamped_to_biology"
    # User choices are labelled, even in a table that also has measured values.
    results[1].params["detect"].update(threshold_snr=7.25, threshold_snr_source="user", method="log")
    results[1].params["link"].update(gate_source="user", min_track_length_frames=9)
    results[2].params["load"]["source_frame_indices"] = list(range(2, 26))
    results[2].source.channel = 2
    text = table.format_table(table.stats_table(results, labels=labels))
    notices = text.splitlines()[4:]
    for key in ("detector_method", "min_track_length_frames"):
        line, = [line for line in notices if line.startswith(key + " differs:")]
        assert all(label in line for label in labels)
    # A measured range names no movie; only the one that differs is named.
    for key in ("threshold_snr", "linking_distance_px"):
        line, = [line for line in notices if line.startswith(key + " differs:")]
        assert "in the other 2" in line and "cell B" in line
        assert "cell A" not in line and "cell C" not in line
    assert "cell B=7.25 (user)" in text and "cell B=11.99 px (user)" in text
    assert "measured per movie: 4.90–5.40 in the other 2" in text
    assert len(notices) == 4 and "frames_analysed differs" not in text
    # One physical speed limit remains one user choice across calibrations.
    for result, distance in zip(results, (3.0, 6.0, 9.0)):
        result.params["link"].update(gate_source="max_speed_um_min", max_speed_um_min=18.0,
                                    linking_distance_px=distance)
    text = table.format_table(table.stats_table(results, labels=labels))
    assert "linking_distance_px differs:" not in text
    results[2].params["link"]["max_speed_um_min"] = 27.0
    text = table.format_table(table.stats_table(results, labels=labels))
    line, = [line for line in text.splitlines() if line.startswith("linking_distance_px differs:")]
    assert "cell A=18.00 µm/min (user speed limit)" in line
    assert "cell B=18.00 µm/min (user speed limit)" in line
    assert "cell C=27.00 µm/min (user speed limit)" in line


# Minor review findings ---------------------------------------------------------


def test_malformed_reason_lists_keep_only_mapping_entries(tracked):
    result = _trust(copy.deepcopy(tracked), "withheld", "usable_with_caveats")
    trust = result.qc["trust"]
    trust["growth_rate"]["blocking"] = ["oops", 3, None, {"code": "linking_too_permissive"}]
    trust["event_rates"]["caveats"] = ["text", {"code": "few_tracks"}, {"reason": "no code"}, {"code": 7}]
    row, = table.stats_table([result])["movies"]
    assert row["growth_rate_reason"] == "linking_too_permissive" and row["caveats"] == "few_tracks"
    for blocking in (["only text"], "a string", {"code": "x"}, None):
        trust["growth_rate"]["blocking"] = blocking
        trust["event_rates"]["caveats"] = blocking
        if not isinstance(blocking, list):
            # Without a stored trust block, the table reassesses the result.
            from mtrack import trust as trust_rules

            assert not trust_rules.is_trust_block(trust)
            continue
        row, = table.stats_table([result])["movies"]
        assert row["growth_rate_reason"] is None and row["caveats"] == ""
    document = _fixed_document(tracked, [1.0, 2.0])
    document["qc"]["flags"] = ["text", {"code": "a_flag"}, {"code": 3}]
    assert table.stats_table([document])["movies"][0]["flags"] == "a_flag"


def test_results_may_sit_between_options(tracked, tmp_path, capsys):
    first, second = (write_result(result, tmp_path / f"r{index}.json")
                     for index, result in enumerate(_distinct(tracked, 2)))
    assert cli.main(["table", str(first), "--label", "A", str(second), "--label", "B"]) == 0
    rows = [line.split()[0] for line in capsys.readouterr().out.splitlines()]
    assert rows == ["movie", "A", "B"]
    assert cli.main(["table", "--group", "X", str(first), "--group", "Y", str(second)]) == 0
    assert "X" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["table", str(first), "--lable", "A", str(second)])
    assert "unrecognized arguments: --lable A" in capsys.readouterr().err
    assert cli.main(["table", str(first), "--label", "A", str(second)]) == 2
    assert "--label must be given once per result (2)" in capsys.readouterr().err


def test_default_label_for_result_json_is_its_folder(tracked, tmp_path, monkeypatch):
    paths = []
    for index, name in enumerate(("easy_run", "hard_run")):
        result = _trust(copy.deepcopy(tracked))
        result.source.filename = result.source.path = None
        result.source.sha256 = f"{index:064x}"
        (tmp_path / name).mkdir()
        paths.append(write_result(result, tmp_path / name / "result.json"))
    document = table.stats_table(paths)
    assert [movie["label"] for movie in document["movies"]] == ["easy_run", "hard_run"]
    assert not document["label_changes"]
    monkeypatch.chdir(tmp_path / "hard_run")
    assert table.stats_table(["result.json"])["movies"][0]["label"] == "hard_run"
    assert table.stats_table([paths[0]], labels=["mine"])["movies"][0]["label"] == "mine"


def test_event_rates_reason_sits_beside_its_status(tracked, tmp_path):
    document = table.stats_table([_trust(copy.deepcopy(tracked), "usable", "withheld"),
                                  _distinct(tracked, 2)[1]], labels=["a", "b"])
    assert [movie["event_rates_reason"] for movie in document["movies"]] == [
        "linking_too_permissive", None]
    rows = _read_csv(table.write_table(document, tmp_path / "e")[0])
    column = rows[0].index("event_rates_status")
    assert rows[0][column + 1] == "event_rates_reason"
    assert [row[column:column + 2] for row in rows[1:]] == [
        ["withheld", "linking_too_permissive"], ["usable_with_caveats", ""]]


def test_no_usable_growth_rate_writes_no_empty_growth_file(tracked, tmp_path, capsys):
    path = write_result(_trust(copy.deepcopy(tracked), "withheld", "withheld"), tmp_path / "input.json")
    document = table.stats_table([path], groups=["g"])
    assert [p.name for p in table.write_table(document, tmp_path / "w")] == [
        "w_stats.csv", "w_group_medians.csv", "w_group_stats.csv"]
    assert cli.main(["table", str(path), "-o", str(tmp_path / "out")]) == 0
    output = capsys.readouterr().out
    assert f"no movie has a usable growth rate; {tmp_path / 'out_growth_rates.csv'} was not written" in output
    assert output.count("out_growth_rates.csv") == 1 and "wrote " in output
    assert (tmp_path / "out_stats.csv").exists() and not (tmp_path / "out_growth_rates.csv").exists()
    (tmp_path / "out_growth_rates.csv").write_text("older\n")
    assert cli.main(["table", str(path), "-o", str(tmp_path / "out")]) == 0
    assert "the older file of that name is unchanged" in capsys.readouterr().out
    assert (tmp_path / "out_growth_rates.csv").read_text() == "older\n"
    assert cli.main(["table", str(path)]) == 0
    assert capsys.readouterr().out.rstrip().endswith("no movie has a usable growth rate")


def test_long_labels_are_shortened_in_the_terminal_table_only(tracked, tmp_path):
    label, group, whole = "movie-" + "x" * 60, "group-" + "y" * 40, "z" * 24
    document = table.stats_table(_distinct(tracked, 2), labels=[label, whole], groups=[group, group])
    text = table.format_table(document)
    assert label not in text and group not in text
    assert label[:23] + "…" in text and group[:23] + "…" in text and whole in text
    assert max(map(len, text.splitlines())) <= 100
    paths = table.write_table(document, tmp_path / "long")
    assert _read_csv(paths[1])[0] == [label + " (µm/min)", whole + " (µm/min)"]
    assert [row[0] for row in _read_csv(paths[0])[1:]] == [label, whole]
    assert _read_csv(paths[3])[1][0] == group
    assert document["movies"][0]["label"] == label


def test_a_prefix_ending_in_a_slash_names_a_folder(tracked, tmp_path, capsys):
    assert [str(p) for p in table._table_paths("out/", True)] == [
        "out/stats.csv", "out/growth_rates.csv", "out/group_medians.csv", "out/group_stats.csv"]
    assert [str(p) for p in table._table_paths("out", False)] == ["out_stats.csv", "out_growth_rates.csv"]
    assert [str(p) for p in table._table_paths(".", False, growth_rates=False)] == ["stats.csv"]
    assert [str(p) for p in table._table_paths("../", False)][0] == "../stats.csv"
    path = write_result(_trust(copy.deepcopy(tracked)), tmp_path / "input.json")
    folder = tmp_path / "out"
    assert cli.main(["table", str(path), "-o", f"{folder}/", "--group", "g"]) == 0
    assert sorted(p.name for p in folder.iterdir()) == [
        "group_medians.csv", "group_stats.csv", "growth_rates.csv", "stats.csv"]
    assert not list(tmp_path.glob("out_*")) and f"wrote {folder}/stats.csv" in capsys.readouterr().out
    assert cli.main(["table", str(path), "-o", str(folder)]) == 0
    assert (tmp_path / "out_stats.csv").exists()


# ------------------------------------------- comparison of conditions (a4-F1, a4-F3)

def _movies(tracked, specs):
    """One fixed document per (file name, median, frame interval) with a distinct sha."""
    docs = []
    for index, (name, median, interval) in enumerate(specs):
        doc = _fixed_document(tracked, [median], movie_index=index)
        doc["source"].update(filename=name, frame_interval_s=interval, pixel_size_um=0.107)
        docs.append(doc)
    return docs


def test_one_imaging_date_gives_a_movie_level_interval_and_no_p_value(tracked):
    specs = [(f"DMSO_220412_cell{i}.tif", rate, 1.0) for i, rate in enumerate((20, 22, 24))]
    specs += [(f"Tax_220412_cell{i}.tif", rate, 1.0) for i, rate in enumerate((7, 8, 9))]
    document = table.stats_table(_movies(tracked, specs), groups=["DMSO"] * 3 + ["taxol"] * 3)
    assert document["replicates"]["source"] == "file_name_date"
    assert set(document["replicates"]["by_movie"].values()) == {"2022-04-12"}
    (row,) = document["comparisons"]
    # Welch by hand: variances 4 and 1 over n = 3, so SE = sqrt(5/3) and
    # df = (5/3)^2 / ((4/3)^2/2 + (1/3)^2/2) = 50/17.
    from scipy.stats import t as student
    half = student.ppf(0.975, 50 / 17) * math.sqrt(5 / 3)
    assert row["design"] == "one_replicate" and row["unit"] == "movies"
    assert row["n_movies"] == [3, 3] and row["n_replicates"] == [1, 1]
    assert row["means_um_min"] == [22, 8] and row["difference_um_min"] == -14
    assert row["difference_pct"] == round(-1400 / 22, 6)
    assert row["df"] == round(50 / 17, 6)
    assert row["ci95_um_min"] == pytest.approx([-14 - half, -14 + half], abs=1e-6)
    assert row["p_value"] is None and row["verdict"] == "excludes_zero"
    assert row["support"] == ("3 movies per group from one imaging date (2022-04-12): "
                              "an estimate for these movies, not yet a replicated result.")
    assert row["headline"].startswith("taxol 8.00 against DMSO 22.00 µm/min: -14.00 µm/min (-63.6%), 95% CI ")
    text = table.format_table(document)
    assert row["text"] in text and "SEM" not in text and "p =" not in text
    assert "95% CI over movies" in text


def test_the_headline_counts_follow_the_order_the_groups_are_named(tracked):
    specs = [(f"DMSO_220412_cell{i}.tif", rate, 1.0) for i, rate in enumerate((20, 22, 24, 22))]
    specs += [(f"Tax_220412_cell{i}.tif", rate, 1.0) for i, rate in enumerate((7, 8, 9))]
    document = table.stats_table(_movies(tracked, specs), groups=["DMSO"] * 4 + ["taxol"] * 3)
    (row,) = document["comparisons"]
    assert row["n_movies"] == [4, 3]
    assert row["headline"].startswith("taxol 8.00 against DMSO 22.00 µm/min")
    assert "over 3 and 4 movies" in row["headline"]
    # Every count in the line and the figure follows that order.
    assert row["support"].startswith("3 and 4 movies from one imaging date")
    svg = batch_biology.comparison_figure(document, "svg")[0].decode()
    flat = " ".join(re.sub(r"<[^>]+>", " ", svg).split())
    assert "4 and 3" not in flat
    # The replication sentence is in the summary; the picture keeps only the answer.
    assert "3 and 4 movies from one imaging date" in table.format_table(document)
    assert "3 and 4 movies from one imaging date" not in flat
    # Separate experiments, 3 in DMSO and 4 in taxol; then 1 and 2 with one shared.
    specs = [(f"m{i}.tif", rate, 1.0) for i, rate in enumerate((10, 11, 12, 14, 15, 16, 17))]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["DMSO"] * 3 + ["taxol"] * 4,
                               replicates=["d1", "d2", "d3", "d4", "d5", "d6", "d7"])["comparisons"]
    assert row["support"].startswith("4 and 3 experiments (4 and 3 movies): the interval is over experiments")
    (row,) = table.stats_table(_movies(tracked, specs[:5]), groups=["DMSO"] * 3 + ["taxol"] * 2,
                               replicates=["d1", "d1", "d1", "d1", "d2"])["comparisons"]
    assert row["design"] == "too_few_replicates"
    assert row["support"].startswith("2 and 3 movies from 2 and 1 experiments, too few")


def test_paired_experiments_put_the_interval_on_experiment_means(tracked):
    # DMSO has two movies on d1 (10 and 12, mean 11), one on d2 (13) and d3 (15);
    # taxol one per date (9, 10, 13). Per-date differences -2, -3, -2.
    specs = [("a.tif", 10, 1.0), ("b.tif", 12, 1.0), ("c.tif", 13, 1.0), ("d.tif", 15, 1.0),
             ("e.tif", 9, 1.0), ("f.tif", 10, 1.0), ("g.tif", 13, 1.0)]
    document = table.stats_table(_movies(tracked, specs), groups=["DMSO"] * 4 + ["taxol"] * 3,
                                 replicates=["d1", "d1", "d2", "d3", "d1", "d2", "d3"])
    (row,) = document["comparisons"]
    assert row["design"] == "paired" and row["unit"] == "experiments" and row["n_replicates"] == [3, 3]
    assert row["experiment_means_um_min"] == [{"d1": 11, "d2": 13, "d3": 15}, {"d1": 9, "d2": 10, "d3": 13}]
    # Mean difference -7/3; SD of (-2, -3, -2) is sqrt(1/3), so SE = 1/3, df = 2.
    # For df = 2 the 97.5% quantile is 0.95 / sqrt(2 * .975 * .025) and the
    # two-sided p at t = 7 is 1 - 7 / sqrt(7^2 + 2).
    critical = 0.95 / math.sqrt(2 * 0.975 * 0.025)
    assert row["difference_um_min"] == round(-7 / 3, 6)
    assert row["ci95_um_min"] == pytest.approx([-7 / 3 - critical / 3, -7 / 3 + critical / 3], abs=1e-6)
    assert row["p_value"] == pytest.approx(1 - 7 / math.sqrt(51), abs=1e-6)
    assert row["difference_pct"] == round(-700 / 3 / 13, 6)  # of the mean of DMSO's date means
    assert "over 3 experiments per group, paired by experiment" in row["headline"]
    assert row["support"].startswith("3 experiments per group (3 and 4 movies): the interval is over experiments")


def _one_culture_on_two_dates(tracked):
    """The reviewer's case: one culture imaged on two dates, the date in each file name."""
    specs = [(f"{group}_{day}_same_culture.tif", rate, 1.0)
             for day, group, rate in [("241101", "control", 12.0), ("241101", "drug", 15.0),
                                      ("241102", "control", 12.6), ("241102", "drug", 15.66)]]
    return _movies(tracked, specs), ["control", "drug", "control", "drug"]


def test_experiments_read_from_file_names_are_said_to_be(tracked):
    docs, groups = _one_culture_on_two_dates(tracked)
    note = "Experiments taken from the dates in the file names."
    (row,) = table.stats_table(docs, groups=groups)["comparisons"]
    assert row["replicate_source"] == "file_name_date" and note in row["cautions"] and note in row["text"]
    assert len(note.split()) <= 14
    (row,) = table.stats_table(docs, groups=groups, replicates=["culture 1"] * 4)["comparisons"]
    assert row["replicate_source"] == "given" and "file names" not in row["text"]


def test_dates_from_file_names_are_labelled_as_such_in_the_headline_and_the_figure(tracked):
    # Label text only: an interval over file-name dates must not read as one over experiments.
    docs, groups = _one_culture_on_two_dates(tracked)
    (row,) = table.stats_table(docs, groups=groups)["comparisons"]
    assert row["replicate_source"] == "file_name_date" and row["unit"] == "experiments"
    assert "over 2 imaging dates per group from file names, paired by imaging date." in row["headline"]
    assert "experiment" not in row["headline"]
    title = batch_biology._result_words({**row, "p_value": 0.03})
    assert title.endswith(", p = 0.03 over imaging dates from file names")
    # Experiments the person gave keep their words.
    (given,) = table.stats_table(docs, groups=groups, replicates=["d1", "d1", "d2", "d2"])["comparisons"]
    assert "over 2 experiments per group, paired by experiment." in given["headline"]
    assert batch_biology._result_words({**given, "p_value": 0.03}).endswith(", p = 0.03")


def test_two_experiments_per_group_keep_the_interval_but_give_no_p_value(tracked):
    # Two dates of one culture once came back paired, df = 1, p = 0.006.
    docs, groups = _one_culture_on_two_dates(tracked)
    (row,) = table.stats_table(docs, groups=groups)["comparisons"]
    assert row["design"] == "paired" and row["n_replicates"] == [2, 2] and row["p_value"] is None
    assert row["difference_um_min"] == pytest.approx(3.03) and row["df"] == 1
    assert row["ci95_um_min"][0] < 3.03 < row["ci95_um_min"][1]
    assert row["support"] == "2 imaging dates per group (2 movies per group): too few for a test, so no p-value."
    assert "p =" not in batch_biology._result_words(row)
    (row,) = table.stats_table(docs, groups=groups, replicates=["d1", "d1", "d2", "d2"])["comparisons"]
    assert row["p_value"] is None and row["support"].startswith("2 experiments per group (2 movies per group): too few")
    # Separate experiments: 3 against 2 is still too few; 3 against 3 is tested.
    specs = [(f"m{i}.tif", rate, 1.0) for i, rate in enumerate((10, 11, 12, 14, 15, 16))]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["A"] * 3 + ["B"] * 3,
                               replicates=["d1", "d2", "d3", "d4", "d5", "d5"])["comparisons"]
    assert row["design"] == "independent" and row["n_replicates"] == [3, 2] and row["p_value"] is None
    assert row["support"].startswith("2 and 3 experiments (3 movies per group): too few for a test")
    (row,) = table.stats_table(_movies(tracked, specs), groups=["A"] * 3 + ["B"] * 3,
                               replicates=["d1", "d2", "d3", "d4", "d5", "d6"])["comparisons"]
    assert row["design"] == "independent" and row["p_value"] is not None
    assert "speaks for the condition" in row["support"]


def test_unknown_and_confounded_experiments_are_said_plainly(tracked):
    specs = [(f"ctrl{i}.tif", rate, 1.0) for i, rate in enumerate((10, 12))]
    specs += [(f"drug{i}.tif", rate, 1.0) for i, rate in enumerate((7, 9))]
    unknown = table.stats_table(_movies(tracked, specs), groups=["ctrl"] * 2 + ["drug"] * 2)
    (row,) = unknown["comparisons"]
    assert unknown["replicates"] == {"source": None, "by_movie": {}}
    assert row["design"] == "unknown" and row["p_value"] is None
    assert "experiments not recorded: an estimate for these movies" in row["support"]
    names = ["ctrl_220412_a.tif", "ctrl_220412_b.tif", "drug_220419_a.tif", "drug_220419_b.tif"]
    specs = [(name, rate, 1.0) for name, (_, rate, _) in zip(names, specs)]
    confounded = table.stats_table(_movies(tracked, specs), groups=["ctrl"] * 2 + ["drug"] * 2)
    (row,) = confounded["comparisons"]
    assert row["design"] == "confounded" and row["p_value"] is None
    assert "(2022-04-19, 2022-04-12): day and condition cannot be separated" in row["support"]
    # A frame counter that is not a plausible date is not read as one.
    assert table._name_date("movie_000123.tif") is None and table._name_date("x_20220412_y.tif") == "2022-04-12"


def test_mixed_frame_intervals_size_the_artefact_and_refuse_a_difference_inside_it(tracked):
    specs = [(f"a{i}.tif", rate, 2.0) for i, rate in enumerate((15.0, 15.2, 15.4))]
    specs += [(f"b{i}.tif", rate, 4.0) for i, rate in enumerate((13.9, 14.1, 14.3))]
    document = table.stats_table(_movies(tracked, specs), groups=["fast"] * 3 + ["slow"] * 3)
    (row,) = document["comparisons"]
    speed = (15.2 + 14.1) / 2
    delta = speed * 4 / 60 / 0.107 - speed * 2 / 60 / 0.107
    bias = row["acquisition"]["step_bias"]
    assert bias["expected_pct"] == pytest.approx(-0.89 * delta, abs=1e-6)
    assert bias["bound_pct"] == pytest.approx(-1.07 * delta, abs=1e-6)
    assert bias["bound_um_min"] == pytest.approx(speed * -1.07 * delta / 100, abs=1e-6)
    assert row["ci95_um_min"][1] < 0 and row["ci95_um_min"][1] > bias["bound_um_min"]
    assert row["verdict"] == "within_artefact"
    # Group first, as in "slow ... against fast": slow is 4 s, fast 2 s.
    assert ("Frame interval differs between groups (4 s against 2 s); that alone moves the slow rate about "
            f"{-0.89 * delta:+.1f}% on average") in row["text"]
    assert "not shown to be biology" in row["text"]
    text = table.format_table(document)
    assert "frame_interval_s differs: a0=2.0" in text and "0.9% lower per extra px" in text
    # A gap well beyond the artefact is reported as a difference.
    specs[3:] = [(f"b{i}.tif", rate, 4.0) for i, rate in enumerate((11.9, 12.1, 12.3))]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["fast"] * 3 + ["slow"] * 3)["comparisons"]
    assert row["verdict"] == "excludes_zero" and "not shown to be biology" not in row["text"]
    # Mixing within one group is named, with the spread of its movies' bias.
    specs[2] = ("a2.tif", 15.4, 4.0)
    (row,) = table.stats_table(_movies(tracked, specs), groups=["fast"] * 3 + ["slow"] * 3)["comparisons"]
    assert "Frame interval differs within fast (2 s and 4 s); its movies' bias differs by up to" in row["text"]


def test_an_unmeasured_setting_difference_withholds_the_claim(tracked):
    specs = [(f"a{i}.tif", rate, 1.0) for i, rate in enumerate((15.0, 15.2, 15.4))]
    specs += [(f"b{i}.tif", rate, 1.0) for i, rate in enumerate((11.9, 12.1, 12.3))]
    docs = _movies(tracked, specs)
    for doc in docs[3:]:
        doc["params"]["measurement_contract"]["marker_mode"] = "labelled_tip"
    (row,) = table.stats_table(docs, groups=["a"] * 3 + ["b"] * 3)["comparisons"]
    assert row["verdict"] == "settings_differ"
    assert "Marker mode differs between groups (labelled_tip against comet); its effect on the rate was not measured." in row["text"]


def test_cli_replicates_reach_the_comparison(tracked, tmp_path, capsys):
    paths = [str(write_result(result, tmp_path / f"r{index}.json"))
             for index, result in enumerate(_distinct(tracked, 4))]
    argv = ["table", *paths, "--json", str(tmp_path / "t.json")]
    for group, replicate in (("A", "d1"), ("A", "d2"), ("B", "d1"), ("B", "d2")):
        argv += ["--group", group, "--replicate", replicate]
    assert cli.main(argv) == 0, capsys.readouterr().err
    (row,) = json.loads((tmp_path / "t.json").read_text())["comparisons"]
    assert row["design"] == "paired" and row["replicate_source"] == "given"
    assert "2 experiments per group" in capsys.readouterr().out



def _one_culture_on_three_dates(tracked):
    """A reviewer's case: one culture on three dates gave p = 0.000128 from file-name dates."""
    specs = [(f"{group}_{day}_same_culture.tif", rate, 1.0)
             for day, control, drug in [("241101", 12.0, 15.0), ("241102", 12.6, 15.66),
                                        ("241103", 13.2, 16.32)]
             for group, rate in (("control", control), ("drug", drug))]
    return _movies(tracked, specs), ["control", "drug"] * 3


def test_an_experiments_mapping_overrides_file_name_dates(tracked, tmp_path):
    docs, groups = _one_culture_on_three_dates(tracked)
    (row,) = table.stats_table(docs, groups=groups)["comparisons"]
    assert row["replicate_source"] == "file_name_date" and row["p_value"] is not None
    sheet = tmp_path / "experiments.csv"
    sheet.write_text("Movie,Experiment\n" + "".join(
        f"{doc['source']['filename'].split('.')[0]},culture 1\n" for doc in docs), encoding="utf-8")
    mapping = table.read_experiments_csv(sheet)
    document = table.stats_table(docs, groups=groups, replicates=mapping)
    (row,) = document["comparisons"]
    assert document["replicates"]["source"] == "given"
    assert set(document["replicates"]["by_movie"].values()) == {"culture 1"}
    assert row["design"] == "one_replicate" and row["p_value"] is None and row["unit"] == "movies"
    assert "Experiments as given, one per movie." in row["text"] and "file names" not in row["text"]
    # Three cultures, each imaged for both conditions: paired over 3, so a p-value.
    by_day = {doc["source"]["filename"]: f"culture {doc['source']['filename'].split('_')[1]}" for doc in docs}
    (row,) = table.stats_table(docs, groups=groups, replicates=by_day)["comparisons"]
    assert row["design"] == "paired" and row["n_replicates"] == [3, 3] and row["p_value"] is not None


def test_an_experiments_mapping_must_name_every_movie_once(tracked, tmp_path):
    docs, groups = _one_culture_on_three_dates(tracked)
    names = [doc["source"]["filename"] for doc in docs]
    with pytest.raises(ValueError, match="No experiment given for"):
        table.stats_table(docs, groups=groups, replicates={name: "c1" for name in names[:-1]})
    two = {name: "c1" for name in names} | {names[0].split(".")[0]: "c2"}
    with pytest.raises(ValueError, match="more than one experiment"):
        table.stats_table(docs, groups=groups, replicates=two)
    for text, message in [("movie,culture\na,b\n", "columns movie and experiment"),
                          ("movie,experiment\n", "names no movie"),
                          ("movie,experiment\na,\n", "line 2"),
                          ("movie,experiment\na,c1\na,c2\n", "two experiments")]:
        sheet = tmp_path / "bad.csv"
        sheet.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            table.read_experiments_csv(sheet)


def test_experiment_names_differing_in_spaces_or_case_are_one_culture(tracked, tmp_path):
    # A reviewer's case: the connector's matcher passed "culture A", "culture A " and
    # " culture A" for one culture, and the table counted three and gave p = 0.000128.
    docs, groups = _one_culture_on_three_dates(tracked)
    for names in (["culture A", "culture A", "culture A ", "culture A ", " culture A", " culture A"],
                  ["culture A", "Culture A", "culture  a", "CULTURE A", "culture A  ", "culture A"]):
        document = table.stats_table(docs, groups=groups, replicates=names)
        (row,) = document["comparisons"]
        assert set(document["replicates"]["by_movie"].values()) == {"culture A"}
        assert row["design"] == "one_replicate" and row["p_value"] is None
    by_file = {doc["source"]["filename"]: name for doc, name in zip(docs, ["culture A", " Culture a "] * 3)}
    document = table.stats_table(docs, groups=groups, replicates=by_file)
    assert set(document["replicates"]["by_movie"].values()) == {"culture A"}
    sheet = tmp_path / "experiments.csv"
    sheet.write_text("movie,experiment\na.tif,culture  A\na.tif,Culture A\n", encoding="utf-8")
    assert table.read_experiments_csv(sheet) == {"a.tif": "culture A"}


def test_an_experiments_name_shared_by_two_movies_is_refused(tracked):
    # A reviewer's case: four cultures, drug 4.0 µm/min faster in each. Two vehicle movies are
    # called control.tif; a sheet naming control.tif once, and missing culture 4's vehicle,
    # gave that movie culture 1 and reported -2.67 from 3 pairs.
    specs, groups = [], []
    for i, (base, difference) in enumerate(zip((10, 12, 14, 50), (4, 4.1, 3.9, 4)), start=1):
        for group, rate in (("vehicle", base), ("drug", base + difference)):
            specs.append(("control.tif" if group == "vehicle" and i in (1, 4) else f"{group}_{i}.tif", rate, 1.0))
            groups.append(group)
    docs = _movies(tracked, specs)
    culture = [f"C{index // 2 + 1}" for index in range(len(docs))]
    short = {name: culture[index] for index, (name, _, _) in enumerate(specs) if index != 6}
    with pytest.raises(ValueError, match=r"^control.tif names more than one movie \(control, control_2\): "):
        table.stats_table(docs, groups=groups, replicates=short)
    with pytest.raises(ValueError, match=r"^control.tif names more than one movie"):
        table.stats_table(docs, replicates=short)  # refused without groups too
    # Named by a name of its own, every movie is found: the true +4.0 comes back from 4 pairs.
    labels = [f"{group}_{index // 2 + 1}" for index, group in enumerate(groups)]
    with pytest.raises(ValueError, match=r"^No experiment given for vehicle_4: add a row for each movie\.$"):
        table.stats_table(docs, labels=labels,
                          replicates=dict(zip(labels[:6] + labels[7:], culture[:6] + culture[7:])))
    (row,) = table.stats_table(docs, labels=labels, groups=groups,
                               replicates=dict(zip(labels, culture)))["comparisons"]
    assert row["design"] == "paired" and row["n_replicates"] == [4, 4]
    assert row["difference_um_min"] == pytest.approx(4.0)


def test_cli_experiments_csv_reaches_the_comparison(tracked, tmp_path, capsys):
    paths = [str(write_result(result, tmp_path / f"r{index}.json"))
             for index, result in enumerate(_distinct(tracked, 6))]
    sheet = tmp_path / "experiments.csv"
    sheet.write_text("movie,experiment\n" + "".join(
        f"r{index}.json,{culture}\n" for index, culture in enumerate(["c1", "c1", "c2", "c2", "c3", "c3"])))
    argv = ["table", *paths, "--json", str(tmp_path / "t.json"), "--experiments", str(sheet)]
    for group in ("A", "B") * 3:
        argv += ["--group", group]
    assert cli.main(argv) == 0, capsys.readouterr().err
    (row,) = json.loads((tmp_path / "t.json").read_text())["comparisons"]
    assert row["design"] == "paired" and row["replicate_source"] == "given" and row["n_replicates"] == [3, 3]
    assert "Experiments as given, one per movie." in capsys.readouterr().out
    assert cli.main(argv + ["--replicate", "x"] * 6) != 0
    assert "not both" in capsys.readouterr().err


def test_cli_table_output_may_not_overwrite_the_experiments_csv(tracked, tmp_path, capsys):
    # A reviewer's case: -o out wrote out_stats.csv over the experiments CSV of that name.
    paths = [str(write_result(result, tmp_path / f"r{index}.json"))
             for index, result in enumerate(_distinct(tracked, 6))]
    sheet = tmp_path / "out_stats.csv"
    text = "movie,experiment\n" + "".join(f"r{index}.json,c{index // 2}\n" for index in range(6))
    sheet.write_text(text, encoding="utf-8")
    argv = ["table", *paths, "--experiments", str(sheet), "-o", str(tmp_path / "out")]
    for group in ("A", "B") * 3:
        argv += ["--group", group]
    assert cli.main(argv) == 2
    assert f"aliases experiments CSV ({sheet})" in capsys.readouterr().err
    assert sheet.read_text(encoding="utf-8") == text and not (tmp_path / "out_growth_rates.csv").exists()

def test_a_group_without_a_usable_rate_states_no_difference_and_no_settings(tracked):
    docs = _movies(tracked, [("a.tif", 10, 1.0), ("b.tif", 12, 1.0), ("c.tif", 99, 4.0)])
    docs[2]["qc"]["trust"]["growth_rate"]["status"] = "not_measured"
    (row,) = table.stats_table(docs, groups=["ctrl", "ctrl", "drug"])["comparisons"]
    assert row["design"] == "no_data" and row["difference_um_min"] is None and row["verdict"] == "no_interval"
    assert row["acquisition"] == {"between": [], "within": [], "unmeasured": [], "step_bias": None}
    assert row["text"] == ("drug against ctrl: no estimate, since a group has no usable growth rate. "
                           "Both groups need a movie with a usable growth rate.")
    assert "99" not in row["text"]


def test_reader_findings_dates_partial_pairing_weights_chosen_settings(tracked):
    # Two spellings of one date are one imaging date, not two experiments.
    specs = [("a_220412_1.tif", 10, 1.0), ("a_20220412_2.tif", 11, 1.0),
             ("b_220412_1.tif", 8, 1.0), ("b_20220412_2.tif", 8.9, 1.0)]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["A", "A", "B", "B"])["comparisons"]
    assert row["design"] == "one_replicate" and row["p_value"] is None
    # Partly shared experiments are paired on the shared ones (d2, d3: differences 0 and 0).
    specs = [(f"a{i}.tif", rate, 1.0) for i, rate in enumerate((10, 20, 30))]
    specs += [(f"b{i}.tif", rate, 1.0) for i, rate in enumerate((20, 30, 40))]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["A"] * 3 + ["B"] * 3,
                               replicates=["d1", "d2", "d3", "d2", "d3", "d4"])["comparisons"]
    assert row["design"] == "paired" and row["n_replicates"] == [2, 2]
    assert row["difference_um_min"] == 0 and row["experiments_left_out"] == ["d1", "d4"]
    assert "Experiments holding only one group (d1, d4) are left out of the paired interval." in row["text"]
    assert "ci95_pct" not in row and "% to " not in row["text"]
    # The artefact weighs experiments as the estimate does: A has three 3.6 s movies in d3.
    specs = [("a1.tif", 15, 2.0), ("a2.tif", 15, 2.8), *[(f"a3{i}.tif", 15, 3.6) for i in range(3)],
             *[(f"b1{i}.tif", 15, 2.2) for i in range(3)], ("b2.tif", 15, 3.0), ("b3.tif", 15, 3.8)]
    reps = ["d1", "d2", "d3", "d3", "d3", "d1", "d1", "d1", "d2", "d3"]
    (row,) = table.stats_table(_movies(tracked, specs), groups=["A"] * 5 + ["B"] * 5, replicates=reps)["comparisons"]
    step = 15 / 60 / 0.107
    assert row["acquisition"]["step_bias"]["step_px"] == pytest.approx([2.8 * step, 3.0 * step], abs=1e-6)
    # A user-chosen threshold that differs between groups is named, size unmeasured.
    docs = _movies(tracked, [(f"a{i}.tif", r, 1.0) for i, r in enumerate((15, 15.1, 15.2))]
                   + [(f"b{i}.tif", r, 1.0) for i, r in enumerate((12, 12.1, 12.2))])
    for doc, threshold in zip(docs, (3, 3, 3, 9, 9, 9)):
        doc["params"]["detect"].update(threshold_snr=threshold, threshold_snr_source="user")
    (row,) = table.stats_table(docs, groups=["A"] * 3 + ["B"] * 3)["comparisons"]
    assert row["verdict"] == "settings_differ"
    assert "Detection threshold differs between groups (9 against 3); its effect on the rate was not measured." in row["text"]


def test_table_with_biology_reads_each_result_file_once(tracked, tmp_path, monkeypatch, capsys):
    import mtrack.io as io

    paths = [write_result(result, tmp_path / f"result{index}.json")
             for index, result in enumerate(_distinct(tracked, 2))]
    reads = []

    def counted(path, *args, **kwargs):
        reads.append(str(path))
        return read_result(path, *args, **kwargs)

    monkeypatch.setattr(io, "read_result", counted)
    monkeypatch.setattr(table, "read_result", counted)
    assert cli.main(["table", *map(str, paths), "--group", "a", "--group", "b", "--biology",
                     "--json", str(tmp_path / "table.json")]) == 0
    capsys.readouterr()
    assert sorted(reads) == sorted(map(str, paths))
    assert json.loads((tmp_path / "table.json").read_text())["biology"]

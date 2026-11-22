"""Publication exports retain movie identity, analysis choices and exclusions."""

import builtins
import copy
import csv

import pytest

import mtrack
from mtrack import cli, io, synth, table


@pytest.fixture(scope="module")
def tracked():
    movie, _ = synth.simulate_preset("easy", n_frames=24, height_px=72, width_px=88, seed=1)
    result = mtrack.track(movie, auto_params=False, sigma_px=1.3, threshold_snr=5,
                          min_separation_px=2.4, edge_margin_px=2.4, max_distance_px=8,
                          min_track_length_frames=5)
    assert len(result.segments) >= 3
    result.source.sha256 = "a" * 64
    result.source.filename = "cell.tif"
    return result


def _movie(tracked, index=0, status="usable"):
    result = copy.deepcopy(tracked)
    result.source.sha256 = f"{index + 1:064x}"
    result.qc["trust"] = {
        key: {"status": status, "blocking": [{"code": "implausible_speed", "source": "flag",
                                               "reason": "Check the speed."}] if status == "withheld" else [],
              "caveats": [], "line": status, "next_step": "check the tracks by eye."}
        for key in ("growth_rate", "event_rates")
    } | {"routine_notes": []}
    return result


def _rows(path):
    with path.open(newline="") as handle:
        lines = list(handle)
        if lines and lines[0].startswith("# mtrack calibration:"):
            lines = lines[3:]  # track CSVs open with three calibration lines
        return list(csv.DictReader(lines))


@pytest.mark.parametrize("form", ["objects", "dictionaries", "paths", "mixed"])
@pytest.mark.parametrize("change", ["threshold", "curation", "identical"])
def test_one_acquisition_cannot_be_two_movies(tracked, tmp_path, form, change):
    first = _movie(tracked)
    second = copy.deepcopy(first)
    if change == "threshold":
        second.params["detect"]["threshold_snr"] = 7.25
    elif change == "curation":
        second.track_stats["status"] = "verified"
        second.params["curation"] = {"n_operations": 3}
    values = [first, second]
    if form == "dictionaries":
        values = [io.result_to_dict(value) for value in values]
    elif form == "paths":
        values = [io.write_result(value, tmp_path / f"input{i}.json") for i, value in enumerate(values)]
    elif form == "mixed":
        values = [io.result_to_dict(first), io.write_result(second, tmp_path / "edited.json")]
    with pytest.raises(ValueError, match="same movie") as exc:
        table.stats_table(values, labels=["original", "rerun"], groups=["A", "B"])
    message = str(exc.value)
    assert "Inputs 1" in message and "2" in message and "Remove one" in message
    for value in values:
        if hasattr(value, "__fspath__"):
            assert str(value) in message


@pytest.mark.parametrize("selection", ["region", "channel", "z", "frames"])
def test_distinct_selections_of_one_acquisition_are_allowed(tracked, selection):
    first, second = _movie(tracked), _movie(tracked)
    if selection == "region":
        for result, x in ((first, 0), (second, 40)):
            result.params["roi"] = {"polygons_yx": [[[0, x], [0, x + 20], [20, x + 20], [20, x]]]}
    elif selection == "channel":
        second.source.channel = 1
    elif selection == "z":
        first.source.z_reduction, second.source.z_reduction = 0, 1
    else:
        second.params["load"]["source_frame_indices"] = list(range(24, 48))
    assert len(table.stats_table([first, second])["movies"]) == 2


def test_equivalent_frame_and_region_records_are_duplicates(tracked):
    first, second = _movie(tracked), _movie(tracked)
    first.params["load"]["frame_range"] = None
    second.params["load"]["source_frame_indices"] = list(range(24))
    second.params["load"]["frame_range"] = [0, 24, 1]
    polygon = [[0, 0], [0, 20], [20, 20], [20, 0]]
    first.params["roi"] = {"polygons_yx": [polygon], "n_detections_before_roi": 45}
    second.params["roi"] = {"polygons_yx": [polygon[2:] + polygon[:2]], "n_detections_before_roi": 99}
    with pytest.raises(ValueError, match="same movie"):
        table.stats_table([io.result_to_dict(first), io.result_to_dict(second)])


def test_group_membership_survives_csv_export(tracked, tmp_path):
    document = table.stats_table([_movie(tracked, i) for i in range(3)],
                                 labels=["left", "right", "middle"], groups=["A", "B", "A"])
    rows = _rows(table.write_table(document, tmp_path / "conditions")[0])
    assert [(row["label"], row["group"]) for row in rows] == [("left", "A"), ("right", "B"), ("middle", "A")]
    assert list(rows[0]).index("group") > list(rows[0]).index("flags")


def test_analysis_choices_survive_export_and_differences_are_printed(tracked, tmp_path):
    first, second = _movie(tracked, 0), _movie(tracked, 1)
    first.params["detect"].update(method="dog", threshold_snr=5, threshold_snr_source="suggested")
    second.params["detect"].update(method="steerable", threshold_snr=7.25, threshold_snr_source="user")
    second.params["link"].update(max_distance_px=11, linking_distance_px=11, min_track_length_frames=7)
    second.params["load"]["source_frame_indices"] = list(range(3, 51, 2))
    second.source.z_reduction = "mean"
    second.source.channel = 2
    second.summary["analysis_region"] = {"fraction_of_field": 0.375}
    second.track_stats["status"] = "unreviewed"
    second.track_stats.loc[second.track_stats.index[:2], "status"] = ["verified", "rejected"]
    second.params["curation"] = {"n_operations": 9}
    document = table.stats_table([first, second])
    a, b = document["movies"]
    expected = {"detector_method": "steerable", "threshold_snr": 7.25,
                "threshold_snr_source": "user", "linking_distance_px": 11,
                "min_track_length_frames": 7, "n_frames": 24, "frames_analysed": "3:51:2",
                "z_reduction": "mean", "channel": 2, "fraction_of_field": 0.375,
                "curation_n_operations": 9, "n_tracks_verified": 1, "n_tracks_rejected": 1,
                "n_tracks_unreviewed": len(second.track_stats) - 2}
    assert {key: b[key] for key in expected} == expected
    assert a["threshold_snr_source"] == "measured"
    assert a["fraction_of_field"] == 1.0
    rows = _rows(table.write_table(document, tmp_path / "analysis")[0])
    assert all(rows[1][key] == str(value) for key, value in expected.items())
    assert list(rows[0]).index("detector_method") > list(rows[0]).index("flags")
    text = table.format_table(document)
    for key, values in {"detector_method": ["dog", "steerable"],
                        "threshold_snr": ["5.00", "7.25", "measured", "user"],
                        "linking_distance_px": ["8.00", "11.00", "user"],
                        "min_track_length_frames": ["5", "7"]}.items():
        line, = [line for line in text.splitlines() if line.startswith(f"{key} differs:")]
        assert all(value in line for value in values)
        assert "cell" in line and "cell_2" in line
    assert "threshold_snr_source differs:" not in text and "frames_analysed differs:" not in text
    assert "curation_n_operations differs:" not in text


@pytest.mark.parametrize("recorded,expected", [("detector_default", "default"), (None, None)])
def test_threshold_origin_is_recorded_without_guessing(tracked, recorded, expected):
    result = _movie(tracked)
    result.params["detect"].pop("threshold_snr_source", None)
    if recorded is not None:
        result.params["detect"]["threshold_snr_source"] = recorded
    row, = table.stats_table([result])["movies"]
    assert row["threshold_snr_source"] == expected


@pytest.mark.parametrize("status", ["usable", "usable_with_caveats", "withheld", "not_measured"])
def test_rate_csv_rows_identify_review_and_growth_trust(tracked, tmp_path, status):
    result = _movie(tracked, status=status)
    ids = result.track_stats.track_id.tolist()
    result.track_stats["status"] = "unreviewed"
    result.track_stats.loc[result.track_stats.track_id == ids[0], "status"] = "rejected"
    result.track_stats.loc[result.track_stats.track_id == ids[1], "status"] = "verified"
    paths = io.write_csv(result, tmp_path / "audit")
    expected_status = {ids[0]: "rejected", ids[1]: "verified"}
    # The segments file's position columns come after its status columns.
    for path, last, after in ((paths[0], ["track_review_status", "growth_rate_status"], 0),
                              (paths[2], ["track_review_status", "growth_rate_status",
                                          "counts_for_growth_rate"], 3)):
        rows = _rows(path)
        columns = list(rows[0])
        assert columns[len(columns) - after - len(last):len(columns) - after] == last
        assert columns[len(columns) - after:] == ["mid_y_um", "mid_x_um", "distance_from_body_um"][:after]
        for row in rows:
            assert row["track_review_status"] == expected_status.get(int(row["track_id"]), "unreviewed")
            assert row["growth_rate_status"] == status
        assert any(row["track_review_status"] == "rejected" for row in rows)
    segment_rows = _rows(paths[2])
    assert len(segment_rows) == len(result.segments)
    assert [float(row["speed_um_min"]) for row in segment_rows] == pytest.approx(
        result.segments.sort_values(["track_id", "segment_index"]).speed_um_min, rel=5e-6)


def test_prism_columns_display_units_without_a_sidecar(tracked, tmp_path):
    document = table.stats_table([_movie(tracked)], labels=["movie A"], groups=["control"])
    paths = table.write_table(document, tmp_path / "units")
    for path, name in ((paths[1], "movie A"), (paths[2], "control")):
        with path.open(newline="") as handle:
            assert next(csv.reader(handle)) == [f"{name} (µm/min)"]


@pytest.mark.parametrize("extension", ["png", "svg"])
def test_condition_plot_uses_movie_medians_and_lists_withheld(tracked, tmp_path, monkeypatch, extension):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    results = [_movie(tracked, i, "withheld" if i == 3 else "usable") for i in range(4)]
    document = table.stats_table(results, labels=["a", "b", "c", "excluded movie"], groups=["A", "A", "B", "B"])
    # Asymmetric known medians; rates are per movie, never the pooled segments.
    for movie, median in zip(document["movies"], [3, 9, 20, None]):
        movie["growth_median_um_min"] = median
    document["groups"][0].update(medians_um_min=[3, 9], mean_um_min=6, sem_um_min=3)
    document["groups"][1].update(medians_um_min=[20], mean_um_min=20, sem_um_min=None)
    document.update(table._comparisons(document["movies"], document["groups"], None))
    captured = []
    savefig = Figure.savefig

    def capture(figure, *args, **kwargs):
        captured.append(figure)
        return savefig(figure, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", capture)
    path = tmp_path / f"conditions.{extension}"
    assert table.write_plot(document, path) == path
    assert path.read_bytes().startswith(b"\x89PNG" if extension == "png" else b"<?xml")
    figure = captured[0]  # the named format; its twin is drawn the same way
    axis, = figure.axes
    dots = [collection.get_offsets()[:, 1].tolist() for collection in axis.collections
            if collection.__class__.__name__ == "PathCollection"]
    assert sorted(value for group in dots for value in group) == [3, 9, 20]
    assert "µm/min" in axis.get_ylabel()
    assert [label.get_text() for label in axis.get_xticklabels()] == ["A\n2 movies", "B\n1 movie"]
    # The picture carries no caption: the summary names each movie left out and why.
    assert not any("excluded movie" in text.get_text() for text in figure.texts)
    summary = table.format_table(document)
    assert "excluded movie" in summary and "withheld" in summary
    # Group means as lines, never mean ± SEM bars.
    means = [segment[:, 1].tolist() for collection in axis.collections
             if collection.__class__.__name__ == "LineCollection" for segment in collection.get_segments()]
    assert sorted(m[0] for m in means) == pytest.approx([6, 20]) and all(m[0] == m[1] for m in means)
    assert not any("SEM" in text.get_text() for text in figure.texts)


def test_cli_plot_and_missing_matplotlib_are_atomic(tracked, tmp_path, monkeypatch, capsys):
    path = io.write_result(_movie(tracked), tmp_path / "input.json")
    plot = tmp_path / "conditions.svg"
    assert cli.main(["table", str(path), "--group", "control", "--plot", str(plot)]) == 0
    assert plot.exists() and "wrote" in capsys.readouterr().out
    original = plot.read_bytes()
    real_import = builtins.__import__

    def without_matplotlib(name, *args, **kwargs):
        if name == "matplotlib" or name.startswith("matplotlib."):
            raise ImportError("test: optional matplotlib absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_matplotlib)
    prefix = tmp_path / "missing"
    assert cli.main(["table", str(path), "-o", str(prefix), "--plot", str(plot)]) == 2
    assert "mtrack[dev]" in capsys.readouterr().err
    assert plot.read_bytes() == original and not list(tmp_path.glob("missing_*.csv"))
    # Ordinary tables still work with the optional plotting dependency absent.
    table.write_table(table.stats_table([path]), prefix)


def test_plot_joins_the_csv_and_json_transaction(tracked, tmp_path, monkeypatch, capsys):
    path = io.write_result(_movie(tracked), tmp_path / "input.json")
    prefix, plot, document = tmp_path / "out", tmp_path / "plot.png", tmp_path / "table.json"
    args = ["table", str(path), "-o", str(prefix), "--plot", str(plot), "--json", str(document)]
    assert cli.main(args) == 0
    capsys.readouterr()
    outputs = [*tmp_path.glob("out_*.csv"), plot, document]
    before = {output: output.read_bytes() for output in outputs}

    def fail_json(*args, **kwargs):
        raise OSError("test JSON failure after plot")

    monkeypatch.setattr(io, "_atomic_write_bytes", fail_json)
    assert cli.main(args) == 2
    assert "test JSON failure after plot" in capsys.readouterr().err
    assert {output: output.read_bytes() for output in outputs} == before


@pytest.mark.parametrize("destination", ["invalid.txt", "input.json", "alias.png"])
def test_cli_rejects_invalid_plot_destinations(tracked, tmp_path, capsys, destination):
    path = io.write_result(_movie(tracked), tmp_path / "input.json")
    target = tmp_path / destination
    if destination == "alias.png":
        target.hardlink_to(path)
    before = path.read_bytes()
    assert cli.main(["table", str(path), "-o", str(tmp_path / "out"), "--plot", str(target)]) == 2
    message = capsys.readouterr().err
    assert "aliases" in message or ".png or .svg" in message
    assert path.read_bytes() == before and not list(tmp_path.glob("out_*.csv"))


def test_plot_keeps_an_empty_group_and_names_every_exclusion(tracked, tmp_path, monkeypatch):
    from matplotlib.figure import Figure

    document = table.stats_table([_movie(tracked, 0, "withheld"), _movie(tracked, 1, "not_measured")],
                                 labels=["blocked", "empty"], groups=["control", "treated"])
    captured = []
    monkeypatch.setattr(Figure, "savefig", lambda figure, *args, **kwargs: captured.append(figure))
    table.write_plot(document, tmp_path / "empty.svg")
    figure = captured[0]
    assert [label.get_text() for label in figure.axes[0].get_xticklabels()] == ["control\n0 movies", "treated\n0 movies"]
    summary = table.format_table(document)
    assert "blocked" in summary and "empty" in summary and "not measured" in summary

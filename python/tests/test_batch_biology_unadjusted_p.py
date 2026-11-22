"""Three or more groups, each tested against the first, print "unadjusted p"; two groups print "p"."""

from __future__ import annotations

from mtrack import batch_biology


def _comparison(group: str, p_value: float) -> dict:
    return {"reference": "DMSO", "group": group, "difference": -1.5, "difference_pct": -10.0,
            "ci95": [-2.5, -0.5], "p_value": p_value}


def _block(groups: list[str]) -> dict:
    row = {"name": "growth_speed", "label": "Growth speed", "unit": "µm/min",
           "groups": [{"group": name, "mean": 15.0, "n": 3, "n_movies": 3, "mean_kind": "movies"}
                      for name in groups],
           "comparisons": [_comparison(name, 0.0123) for name in groups[1:]]}
    return {"rows": [row], "not_measurable": {}, "movie_paths_given": True}


def test_three_groups_print_unadjusted_p_and_two_groups_print_p():
    three = batch_biology.format_biology(_block(["DMSO", "taxol", "nocodazole"]))
    assert three.count(", unadjusted p = 0.012") == 2, three
    two = batch_biology.format_biology(_block(["DMSO", "taxol"]))
    assert ", p = 0.012" in two and "unadjusted" not in two, two


def test_the_figure_title_says_unadjusted_for_three_groups():
    c = {"group": "taxol", "reference": "DMSO", "difference_um_min": -1.5, "difference_pct": -10.0,
         "ci95_um_min": [-2.5, -0.5], "p_value": 0.0123, "verdict": "excludes_zero"}
    assert batch_biology._result_words(c).endswith("95% CI -2.5 to -0.5, p = 0.012")
    assert batch_biology._result_words(c, 2).endswith("95% CI -2.5 to -0.5, unadjusted p = 0.012")


def test_a_three_group_figure_panel_title_drops_the_unadjusted_p():
    """A panel title shows the difference and its interval; the p-value stays in the table."""
    import pytest

    pytest.importorskip("matplotlib")
    from mtrack.table import _PRINTABLE

    groups = ["DMSO", "taxol", "nocodazole"]
    movies = [{"label": f"{g}{i}", "group": g, "growth_rate_status": sorted(_PRINTABLE)[0],
               "growth_median_um_min": 15.0 + i + k} for k, g in enumerate(groups) for i in range(3)]
    row = {"name": "comet_density", "label": "Comet density", "unit": "per 100 µm²",
           "groups": [{"group": g, "movie_labels": [f"{g}{i}" for i in range(3)],
                       "values": [10.0 + i + 3 * k for i in range(3)], "n": 3, "n_movies": 3,
                       "mean": 11.0 + 3 * k, "mean_kind": "movies"} for k, g in enumerate(groups)],
           "comparisons": [{**_comparison(g, 0.0123), "difference": 3.0} for g in groups[1:]]}
    document = {"movies": movies, "comparisons": [],
                "biology": {"rows": [row], "not_measurable": {}, "movie_paths_given": True}}
    assert "unadjusted p = 0.012" in batch_biology.format_biology(document["biology"])
    svg = batch_biology.comparison_figure(document, "svg")[0].decode()
    assert "CI" in svg and "p =" not in svg and "unadjusted" not in svg

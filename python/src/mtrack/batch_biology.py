"""The biology of many movies: one row per measurement, one column per group.

:func:`biology_block` measures each movie with :func:`mtrack.biology.measure`
and sets each group against the first with the comparison of conditions in
:mod:`mtrack.table` (difference of mean movie values, 95% CI over movies or
experiments; docs/SCIENCE.md §5.4), where that statistic is valid for the
measurement, and "not compared" with the reason where it is not.

:func:`comparison_figure` draws that comparison: one point per movie, the
group mean as a line, and a title that is the result in plain words with its
interval. No SEM bars. :func:`figure_payloads` adds the SVG (or PNG) twin and
a CSV of the plotted values, so every figure command writes all three.
"""

from __future__ import annotations

import csv
import io
import math
import re
import textwrap
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np

from .biology import AWAY_LABEL

__all__ = ["BIOLOGY_ROWS", "biology_block", "format_biology", "comparison_figure",
           "figure_payloads", "figure_paths"]

_SHORT = ("a track ends when comets cross or blur, so the tracked value falls as comet "
          "density rises (30% short in one simulation of neuron-like density, 10% when sparse)")
#: key, row label, unit, why it is not compared (None: compared), panel axis label.
BIOLOGY_ROWS: tuple[tuple[str, str, str, Optional[str]], ...] = (
    ("growth_speed", "Growth speed", "µm/min", None),
    ("growth_lifetime", "Tracked growth lifetime", "s", _SHORT),
    ("growth_length", "Tracked growth length", "µm", _SHORT),
    ("comet_density", "Comet density", "per 100 µm²", None),
    ("appearance_rate", "New comets", "per 100 µm²/min",
     "track breaks also start tracks, and they rise with comet density"),
    # The unit printed is the movies' own (biology_block): growth after a
    # comet's n-th detection, the track minimum each result used.
    ("comet_disappearance", "Comet disappearance", "per min of growth after the track minimum",
     "crossings, fading and defocus also end comets, and crossings rise with density"),
    ("growth_away_from_body", AWAY_LABEL, "%", None),
    ("orientation", "Growth direction R", "",
     "R describes the shape of the cell in the field, not an amount to compare"),
)
#: Comet density counts marks, and up to the bright-region noise bound of them are
#: noise. Counted density is comets / (1 - noise share), so a gap of g points between
#: the groups' mean bounds can move the density ratio by up to g / (1 - bound): at
#: most 2g below the ceiling, so a gap over the margin can make or hide a difference
#: larger than the detector's own density error (7 to 9%). Above the ceiling most of
#: a movie's bright marks may be noise. Either way density is not compared.
NOISE_CEILING_PCT = 50.0
NOISE_MARGIN_PCT = 5.0


def noise_gate(bounds: Sequence[Sequence[float]]) -> Optional[str]:
    """Why densities with these noise bounds (percent, per movie, per group) are
    not compared, at most 10 words; None when they may be. When some groups have
    a recorded bound and others none, the gap cannot be checked: not compared."""
    every = [b for group in bounds for b in group]
    if every and not all(bounds):
        return "noise share not recorded for one group"
    means = [float(np.mean(group)) for group in bounds if group]
    if len(means) == len(bounds) and max(means) - min(means) > NOISE_MARGIN_PCT:
        return "up to " + " vs ".join(f"{m:.0f}%" for m in means) + " of marks are noise"
    if every and max(every) > NOISE_CEILING_PCT:
        return f"up to {max(every):.0f}% of a movie's marks are noise"
    return None


#: Rows that may get a panel under the growth-speed panel, when they are compared.
_PANELS = tuple(key for key, _label, _unit, skip in BIOLOGY_ROWS if key != "growth_speed" and skip is None)


def _drawn_and_listed(biology: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Rows the figure draws (every comparison has a difference) and the labels of the
    rest, not compared or not measured, which the summary names."""
    drawn, listed = [], []
    for row in biology["rows"]:
        if row["name"] == "growth_speed":
            continue
        compared = bool(row["comparisons"]) and all("not_compared" not in c and c.get("difference") is not None
                                                    for c in row["comparisons"])
        if compared and row["name"] in _PANELS:
            drawn.append(row["name"])
        else:
            listed.append(_lower(row["label"]))
    return drawn, listed


def _fmt(value: Optional[float], digits: int = 3) -> str:
    from .biology import _fmt as fmt

    return fmt(value, digits)


def _signed(value: float, digits: int = 3) -> str:
    text = _fmt(abs(value), digits)
    return ("-" if value < 0 and text.strip("0.") else "+") + text


# --------------------------------------------------------------- measuring
def biology_block(document: Mapping[str, Any], results: Sequence[Any],
                  movies: Optional[Sequence[Optional[str]]] = None, *, n_boot: int = 200) -> dict[str, Any]:
    """Per-movie biology and, with groups, each group against the first.

    ``document`` is the :func:`mtrack.table.stats_table` document for the same
    ``results`` in the same order; ``movies`` gives each result's movie (for the
    cell outline), or None. Growth speed is the table's movie median, so it is
    the same number the comparison text quotes.
    """
    from . import biology
    from .table import _compare, _PRINTABLE

    rows = document["movies"]
    if movies is not None and len(movies) != len(rows):
        raise ValueError(f"--movie was given {len(movies)} times for {len(rows)} results. "
                         "Give one per result, in the same order.")
    per_movie: dict[str, dict[str, Any]] = {}
    reasons: dict[str, dict[str, str]] = {}
    noise: dict[str, dict[str, int]] = {}  # row key -> movie label -> N of its noise note
    bounds: dict[str, float] = {}  # movie label -> bright-region noise bound, % (noise_gate)
    units: dict[str, set[str]] = {}  # row key -> the units its movies' values are in
    for index, (row, value) in enumerate(zip(rows, results)):
        result = biology._as_result(value)
        movie = movies[index] if movies is not None else None
        loaded = biology._load_movie_for(result, movie) if movie else None
        doc = biology.measure(result, loaded, n_boot=n_boot)
        values, why = {}, {}
        for key, _label, _unit, _skip in BIOLOGY_ROWS:
            entry = doc["measurements"][key]
            number = None if entry.get("withheld") else entry.get("value")
            if key == "growth_speed":
                number = (row["growth_median_um_min"] if row["growth_rate_status"] in _PRINTABLE
                          else None)
            values[key] = number
            if number is not None and key == "comet_disappearance" and entry.get("unit"):
                units.setdefault(key, set()).add(str(entry["unit"]))
            if number is None:
                why[key] = entry.get("withheld") or entry.get("not_measurable") or "withheld by QC"
            elif key in biology.DETECTION_COUNT_ROWS and entry.get("noise_share_pct") is not None:
                noise.setdefault(key, {})[row["label"]] = int(entry["noise_share_pct"])
        per_movie[row["label"]] = values
        reasons[row["label"]] = why
        # The recorded bound, unrounded; the row's stated whole percent when none is.
        bound = biology.noise_bound_pct(getattr(result, "params", None))
        bound = doc["measurements"]["comet_density"].get("noise_share_pct") if bound is None else bound
        if bound is not None:
            bounds[row["label"]] = float(bound)
    group_names = list(dict.fromkeys(row.get("group", "All movies") for row in rows))
    replicates = document.get("replicates") or {}
    given = replicates.get("by_movie") or {}
    replicate_of = {row["label"]: given.get(row["label"]) for row in rows}
    by_label = {row["label"]: row for row in rows}
    speed_rows = {c["group"]: c for c in document.get("comparisons") or []}
    out_rows = []
    for key, label, unit, skip in BIOLOGY_ROWS:
        if len(units.get(key, ())) == 1:
            # Every movie's value is in the same unit: print that one.
            unit = next(iter(units[key]))
        groups = []
        for name in group_names:
            members = [row["label"] for row in rows if row.get("group", "All movies") == name]
            used = [m for m in members if per_movie[m][key] is not None]
            vals = [float(per_movie[m][key]) for m in used]
            groups.append({"group": name, "movie_labels": used, "medians_um_min": vals,
                           "values": vals, "n": len(vals), "n_movies": len(members),
                           "mean": float(np.mean(vals)) if vals else None})
        comparisons = []
        for other in groups[1:]:
            reference = groups[0]
            entry: dict[str, Any] = {"reference": reference["group"], "group": other["group"]}
            if skip is not None:
                entry["not_compared"] = skip
            elif not reference["n"] or not other["n"]:
                empty = reference if not reference["n"] else other
                first = next((reasons[m][key] for m in by_label if by_label[m].get("group", "All movies")
                              == empty["group"] and key in reasons[m]), "no movie has a value")
                entry["not_compared"] = f"no movie in {empty['group']} has a value: {first}"
            elif key == "comet_density" and (gated := noise_gate(pair := [
                    [bounds[m] for m in g["movie_labels"] if m in bounds] for g in (reference, other)])):
                # Unequal or high noise can make or hide a density difference: no interval.
                entry["not_compared"] = gated
                entry["noise_share_pct"] = [round(float(np.mean(b)), 1) if b else None for b in pair]
            else:
                if key == "growth_speed" and other["group"] in speed_rows:
                    c = speed_rows[other["group"]]
                else:
                    c = _compare(reference, other, by_label, replicate_of, replicates.get("source"))
                entry["means"] = c.get("means_um_min")
                entry.update({k: c.get(k) for k in ("design", "unit", "n_movies", "n_replicates",
                                                    "difference_um_min", "difference_pct", "ci95_um_min",
                                                    "df", "p_value")})
                entry["difference"] = entry.pop("difference_um_min")
                entry["ci95"] = entry.pop("ci95_um_min")
                entry["settings_differ"] = [b["clause"] for b in (c.get("acquisition") or {}).get("between", [])]
                if key == "growth_speed" and "verdict" in c:
                    entry["verdict"] = c["verdict"]
            comparisons.append(entry)
        _compared_means(groups, comparisons)
        out_rows.append({"name": key, "label": label, "unit": unit,
                         "groups": [{k: g[k] for k in ("group", "movie_labels", "values", "n", "n_movies", "mean",
                                                       "mean_kind")}
                                    for g in groups],
                         "comparisons": comparisons})
        # One note for the row and its comparisons: the largest share among its movies.
        shares = [noise.get(key, {}).get(m) for g in groups for m in g["movie_labels"]]
        shares = [n for n in shares if n is not None]
        if shares:
            out_rows[-1].update(status="usable_with_caveats", caveats=[biology.noise_caveat(max(shares))],
                                noise_share_pct=max(shares))
    block = {"rows": out_rows, "movies": per_movie, "not_measurable": reasons,
             "movie_paths_given": movies is not None}
    block["table_text"] = format_biology(block)
    return block


def _compared_means(groups: list[dict[str, Any]], comparisons: list[Mapping[str, Any]]) -> None:
    """Show each group at the mean its comparison used: movie means, or experiment means
    (paired experiments only) when the interval is over experiments. The reference takes
    the first comparison's value."""
    for group in groups:
        group["mean_kind"] = "movies"
    by_name = {group["group"]: group for group in groups}
    for c in reversed(comparisons):
        means = c.get("means") or c.get("means_um_min")
        if not means or means[0] is None:
            continue
        kind = "experiments" if c.get("unit") == "experiments" else "movies"
        for name, value in ((c["reference"], means[0]), (c["group"], means[1])):
            by_name[name]["mean"], by_name[name]["mean_kind"] = float(value), kind


def _cell(row: Mapping[str, Any], group: Mapping[str, Any]) -> str:
    if group["mean"] is None:
        return f"- (0 of {group['n_movies']})"
    unit = f" {row['unit']}" if row["unit"] and row["unit"] != "%" else row["unit"]
    if row["name"] == "growth_speed":  # two decimals, as the comparison text prints it
        return f"{group['mean']:.2f}{unit} ({group['n']})"
    return f"{_fmt(group['mean'], 2 if row['name'] == 'orientation' else 3)}{unit} ({group['n']})"


def difference_words(row: Mapping[str, Any], c: Mapping[str, Any]) -> str:
    """The difference cell: value, percent and 95% CI, or "not compared"."""
    if "not_compared" in c and "noise_share_pct" in c:
        return f"not compared: {c['not_compared']}"  # its reason here, not in a line below
    if "not_compared" in c:
        return "not compared"
    unit = "points" if row["unit"] == "%" else row["unit"]
    d = c["difference"]
    if d is None:
        return "not compared"
    pct = f" ({c['difference_pct']:+.0f}%)" if c.get("difference_pct") is not None and row["unit"] != "%" else ""
    text = f"{_signed(d)} {unit}{pct}"
    if c.get("ci95") is None:
        return text + ", no interval (one movie in a group)"
    lo, hi = c["ci95"]
    text += f", 95% CI {_signed(lo)} to {_signed(hi)}"
    if c.get("p_value") is not None:
        text += _p_words(c["p_value"], len(row.get("comparisons") or ()))
    if lo <= 0 <= hi:
        # "includes no difference" was read in the app as "the same in both groups".
        text += "; includes zero: not shown to differ, and not shown to be the same"
    return text


def _p_words(p_value: float, n_comparisons: int) -> str:
    """", p = 0.034"; with three or more groups, each tested against the first, "unadjusted p".

    The p-values of several comparisons with one reference are not adjusted
    for their number, and the label says so.
    """
    label = "unadjusted p" if n_comparisons > 1 else "p"
    return f", {label} = {p_value:.2g}"


def format_biology(block: Mapping[str, Any]) -> str:
    """Rows of measurements, columns of groups, then each difference and the reasons."""
    rows = block["rows"]
    names = [g["group"] for g in rows[0]["groups"]]
    header = ["Measurement", *names]
    diff_names = [f"{c['group']} - {c['reference']}" for c in rows[0]["comparisons"]]
    header += diff_names
    table = [header]
    skipped: dict[str, list[str]] = {}
    for row in rows:
        if all(g["mean"] is None for g in row["groups"]):
            reason = next(iter(block["not_measurable"].values()), {}).get(row["name"], "no movie has a value")
            skipped.setdefault(reason, []).append(_lower(row["label"]))
            continue
        table.append([row["label"], *(_cell(row, g) for g in row["groups"]),
                      *(difference_words(row, c) for c in row["comparisons"])])
    widths = [max(len(r[i]) for r in table) for i in range(len(header))]
    kinds = {g.get("mean_kind") for row in rows for g in row["groups"] if g["mean"] is not None}
    lines = ["Biology by group: mean of movie values (movies)" if kinds <= {"movies"} else
             "Biology by group: mean as compared, over experiments where the interval is (movies)"]
    lines += ["  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in table]
    not_compared: dict[str, list[str]] = {}
    for row in rows:
        for c in row["comparisons"]:
            if "not_compared" in c and "noise_share_pct" not in c and any(g["mean"] is not None for g in row["groups"]):
                not_compared.setdefault(c["not_compared"], []).append(row["label"])
    for row in rows:
        if row.get("caveats") and any(g["mean"] is not None for g in row["groups"]):
            lines.append(f"{row['label']} usable with caveats: {'; '.join(row['caveats'])}.")
    for reason, labels in not_compared.items():
        lines.append(f"Not compared: {_series([_lower(x) for x in dict.fromkeys(labels)])}, because {reason}.")
    for reason, labels in skipped.items():
        lines.append(f"Not measurable: {_series(labels)}, because {reason}.")
    if rows[0]["comparisons"] and not block.get("movie_paths_given"):
        lines.append("Per-area rows need each movie: pass --movie once per result.")
    return "\n".join(lines)


def _lower(label: str) -> str:
    return label[:1].lower() + label[1:]


def _series(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


# ----------------------------------------------------------------- figure
_TWO_DECIMALS = re.compile(r"\b\d+\.\d{2,}\b")


def _one_decimal(text: str) -> str:
    """Every number with two or more decimals at one, as the reply prints a difference."""
    return _TWO_DECIMALS.sub(lambda match: f"{float(match.group()):.1f}", text)


def figure_paths(path: Any) -> list[Path]:
    """The three files a figure command writes: the named image, its PNG/SVG twin, and the CSV."""
    path = Path(path).expanduser()
    twin = ".svg" if path.suffix.lower() == ".png" else ".png"
    return [path, path.with_suffix(twin), path.with_suffix(".csv")]


def _result_words(c: Mapping[str, Any], n_comparisons: int = 1) -> str:
    """The speed comparison as a title: the result in plain words with its interval.

    Growth is the subject; the group names stay labels as typed ("taxol against
    DMSO"), since a label may be a drug, a genotype or a date. ``n_comparisons``
    counts the groups tested against the first.
    """
    name, ref, d = c["group"], c["reference"], c.get("difference_um_min")
    pair = f"{name} against {ref}"
    if d is None:
        return f"No estimate, {pair}: a group has no usable growth rate"
    pct = c.get("difference_pct")
    way = "slower" if d < 0 else "faster"
    amount = f"{abs(pct):.0f}% {way}" if pct is not None else way
    ci = c.get("ci95_um_min")
    tail = (f"{d:+.1f} µm/min, no interval from one movie in a group" if ci is None
            else f"{d:+.1f} µm/min, 95% CI {ci[0]:+.1f} to {ci[1]:+.1f}")
    if c.get("p_value") is not None:
        tail += _p_words(c["p_value"], n_comparisons)
        if c.get("replicate_source") == "file_name_date":  # label only; the p-value is unchanged
            tail += " over imaging dates from file names"
    verdict = c.get("verdict")
    if verdict == "includes_zero":
        return f"No difference shown, {pair}: {tail}"
    if verdict == "within_artefact":
        return f"Growth reads {amount} within the acquisition artefact, {pair}: {tail}"
    if verdict in {"settings_differ", "no_interval"}:
        return f"Growth reads {amount}, {pair}: {tail}"
    return f"Growth {amount}, {pair}: {tail}"


def _panel(axis: Any, names: list[str], groups: list[dict[str, Any]], ylabel: str) -> list[int]:
    """One point per movie, the group mean (as its comparison used it) as a line."""
    ns = []
    for x, group in enumerate(groups):
        values = group["values"]
        ns.append(len(values))
        if not values:
            continue
        offsets = np.linspace(-0.14, 0.14, len(values)) if len(values) > 1 else [0.0]
        axis.scatter(x + np.asarray(offsets), values, s=26, color="#356b8c", zorder=3)
        line = group.get("mean")
        axis.hlines(float(np.mean(values)) if line is None else float(line), x - 0.3, x + 0.3,
                    color="black", linewidth=1.6, zorder=4)
    axis.set_xticks(range(len(names)), [f"{textwrap.fill(name, 14)}\n{n} movie{'' if n == 1 else 's'}"
                                        for name, n in zip(names, ns)])
    axis.set_xlim(-0.6, len(names) - 0.4)
    axis.set_ylabel(ylabel)
    axis.spines[["top", "right"]].set_visible(False)
    return ns


def _speed_groups(document: Mapping[str, Any], names: list[str]) -> list[dict[str, Any]]:
    from .table import _PRINTABLE

    out = []
    for name in names:
        members = [m for m in document["movies"] if m.get("group", "All movies") == name
                   and m["growth_rate_status"] in _PRINTABLE and m["growth_median_um_min"] is not None]
        values = [float(m["growth_median_um_min"]) for m in members]
        out.append({"group": name, "movie_labels": [m["label"] for m in members], "values": values,
                    "mean": float(np.mean(values)) if values else None})
    _compared_means(out, list(document.get("comparisons") or []))
    return out


def _title_lines(line: str, width: int = 56) -> str:
    """A long title breaks after its colon: the claim, then the numbers."""
    if len(line) <= width or ": " not in line:
        return line
    head, tail = line.split(": ", 1)
    return f"{head}:\n{tail}"


def comparison_figure(document: Mapping[str, Any], extension: str) -> tuple[bytes, bytes]:
    """The comparison figure as ``extension`` bytes, and the CSV of its plotted values."""
    try:
        from matplotlib import rc_context
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise ValueError("Plotting requires matplotlib; install mtrack[dev].") from exc

    movies = document["movies"]
    names = list(dict.fromkeys(movie.get("group", "All movies") for movie in movies))
    speed = _speed_groups(document, names)
    comparisons = document.get("comparisons") or []
    biology = document.get("biology")
    # The title is the answer. The support and caution sentences, the movies left out
    # and the rows not compared stay in the reply and the summary file, not the picture.
    if comparisons:
        title = "\n".join(_title_lines(_result_words(c, len(comparisons))) for c in comparisons)
    else:
        values = [v for g in speed for v in g["values"]]
        title = (f"Growth speed {np.mean(values):.1f} µm/min, mean of {len(values)} movie medians"
                 if values else "No movie has a usable growth rate")
    drawn, _listed = _drawn_and_listed(biology) if biology is not None else ([], [])
    rows = {row["name"]: row for row in biology["rows"]} if drawn else {}
    # Landscape, panels side by side (three to a row): 12 pt ticks stay readable
    # when the picture is shown 800 px wide.
    n_panels = 1 + len(drawn)
    per_row = min(n_panels, 3)
    panel_rows = -(-n_panels // per_row)
    width = 8.0 if per_row <= 2 else 10.0
    chars = int(width / per_row * 9.5)
    panel_titles: list[str] = []
    for key in drawn:
        row = rows[key]
        words = []
        for c in row["comparisons"]:
            cell = re.split(r", (?:unadjusted )?p =", difference_words(row, c))[0].split("; includes")[0]
            cell = cell.replace("95% CI", "CI").replace(", no interval (one movie in a group)",
                                                        ", no interval: 1 movie")
            cell = _one_decimal(cell)
            ci = c.get("ci95")
            if ci is not None and ci[0] <= 0 <= ci[1]:
                cell += "\nno difference shown"
            words.append(f"{c['group']} {cell}" if len(row["comparisons"]) > 1 else cell)
        panel_titles.append("\n".join(textwrap.fill(part, chars) for part in
                                      "\n".join([row["label"], *words]).split("\n")))
    title_lines = title.count("\n") + 1
    ptitle_lines = max([t.count("\n") + 1 for t in panel_titles], default=1 if drawn else 0)
    height = 0.3 * title_lines + 0.25 + panel_rows * (2.9 + 0.22 * ptitle_lines)
    csv_rows: list[list[Any]] = []
    with rc_context({"font.size": 12, "axes.labelsize": 12, "xtick.labelsize": 12,
                     "ytick.labelsize": 12, "axes.titlesize": 12, "svg.fonttype": "none",
                     "text.parse_math": False}):
        figure = Figure(figsize=(width, height), layout="constrained")
        FigureCanvasAgg(figure)
        figure.suptitle(title, x=0.02, ha="left", fontsize=16, fontweight="bold")
        axes = figure.subplots(panel_rows, per_row, squeeze=False).ravel()
        for spare in axes[n_panels:]:
            spare.set_visible(False)
        axis = axes[0]
        _panel(axis, names, speed, "Growth speed,\nmovie median (µm/min)" if drawn
               else "Movie median growth speed (µm/min)")
        panels = [("growth_speed", "Movie median growth speed (µm/min)", speed)]
        if drawn:
            axis.set_title("Growth speed", loc="left")
        for ax, key, panel_title in zip(axes[1:], drawn, panel_titles):
            row = rows[key]
            unit = f" ({row['unit']})" if row["unit"] else ""
            _panel(ax, names, row["groups"], f"{row['label']}{unit}" if len(row["label"] + unit) < 30
                   else f"{row['label']}\n{unit.strip()}")
            panels.append((key, f"{row['label']}{unit}", row["groups"]))
            ax.set_title(panel_title, loc="left")
        stream = io.BytesIO()
        figure.savefig(stream, format=extension, dpi=200)
    # CSV of the plotted values: one row per movie and one per group mean.
    header = ["group", "movie", *[label for _key, label, _groups in panels]]
    labels = [m["label"] for m in movies]
    lookup = [{label: value for g in groups for label, value in zip(g["movie_labels"], g["values"])}
              for _key, _label, groups in panels]
    for movie in movies:
        cells = [values.get(movie["label"], "") for values in lookup]
        if any(cell != "" for cell in cells):
            csv_rows.append([movie.get("group", "All movies"), movie["label"], *cells])
    for index, name in enumerate(names):
        means, kinds = [], set()
        for _key, _label, groups in panels:
            group = groups[index]
            means.append(round(float(group["mean"]), 6) if group["values"] and group.get("mean") is not None else "")
            kinds.add(group.get("mean_kind", "movies"))
        csv_rows.append([name, "mean of movies" if kinds <= {"movies"} else "mean as compared", *means])
    del labels
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows([[("'" + c) if isinstance(c, str) and c and c[0] in "=+-@" else c for c in row]
                      for row in csv_rows])
    return stream.getvalue(), out.getvalue().encode("utf-8")


def figure_payloads(document: Mapping[str, Any], path: Any) -> list[tuple[Path, bytes]]:
    """Image as named, its PNG/SVG twin, and the CSV of plotted values."""
    named, twin, table = figure_paths(path)
    first, values = comparison_figure(document, named.suffix.lower()[1:])
    second, _ = comparison_figure(document, twin.suffix.lower()[1:])
    return [(named, first), (twin, second), (table, values)]

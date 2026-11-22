"""A median growth rate needs at least 12 growth segments. From 12 to 29 it is usable
with a caveat that names the count. This counts phases, so one labelled tip can
contribute several growth segments.

Resampling 18 real EB movies (``docs/VALIDATION.md`` §5.8) gives the median movie a
95% range of ±26% at 11 segments, ±24% at 12 and ±15% at 30.
"""

from __future__ import annotations

import copy

import pytest

from mtrack import qc, trust
from mtrack.types import Calibration, Flag

from test_curation import _straight_result  # noqa: E402 - shared fixture, same directory

CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")


def _summary(n_segments: int, n_tracks: int, median: float = 36.15) -> dict:
    return {
        "n_tracks_analysed": n_tracks,
        "growth_rate_um_min": {
            "median": median,
            "iqr": [median * 0.7, median * 1.1],
            "n": n_segments,
            "n_tracks_contributing": n_tracks,
        },
        "catastrophe_freq_per_min": {
            "unexplained_termination_rate": 5.56,
            "backgap_linked_reappearance_rate": 2.22,
            "convention": "per minute of growth",
        },
    }


def _flags(n_segments: int, n_analysed: int) -> list[Flag]:
    block = {"n_detections": 400, "n_tracks": n_analysed + 5, "n_tracks_analysed": n_analysed}
    return qc._build_flags(
        copy.deepcopy(block),
        calib=CAL,
        short_track_fraction=0.25,
        linking_permissive_factor=2.0,
        min_mean_snr=3.0,
        max_drift_px_per_frame=0.5,
        min_analysed_tracks=20,
        n_growth_segments=n_segments,
    )


def _few(flags: list[Flag]) -> Flag | None:
    return next((f for f in flags if f.code == "few_tracks"), None)


def _trust(n_segments: int, n_analysed: int) -> dict:
    flags = _flags(n_segments, n_analysed)
    # A recorded step per frame (3.0 px at 20 µm/min, 5.4 px at this median)
    # gives the rate its expected error; without one every block reads
    # "usable with caveats" and the segment rule is not what is tested.
    qc_block = {"n_tracks_analysed": n_analysed, "comet_mode": True,
                "expected_step_px_at_20um_min": 3.0}
    return trust.assess_trust(qc_block, _summary(n_segments, n_analysed), flags)


@pytest.mark.parametrize(
    ("n_segments", "n_analysed", "status"),
    [
        (8, 10, "withheld"),  # z plane 32
        (11, 40, "withheld"),  # enough tracks, too few segments
        (12, 40, "usable_with_caveats"),
        (29, 40, "usable_with_caveats"),
        (30, 40, "usable"),
        (45, 4, "usable_with_caveats"),  # labelled tip: 4 tracks, 45 growth phases
    ],
)
def test_the_growth_status_follows_the_segment_count(n_segments, n_analysed, status) -> None:
    block = _trust(n_segments, n_analysed)
    assert block["growth_rate"]["status"] == status, block["growth_rate"]["line"]
    # The event rates are counts over growth time, not a median: never withheld here.
    assert block["event_rates"]["status"] != "withheld"


def test_a_withheld_rate_names_the_count_and_what_to_do() -> None:
    block = _trust(8, 10)["growth_rate"]
    assert [r["code"] for r in block["blocking"]] == ["few_tracks"]
    assert block["line"] == (
        "Growth rate withheld: only 8 growth segments, under 12; pool more cells "
        "or fields of view first."
    )
    assert block["next_step"] == "pool more cells or fields of view first."
    assert "36.15" not in block["line"]


def test_a_caveat_opening_names_the_count() -> None:
    flag = _few(_flags(17, 40))
    assert flag is not None
    assert flag.message.startswith(
        "Only 17 growth segments, under 30; pool more fields of view before comparing conditions. "
    )
    block = _trust(17, 40)["growth_rate"]
    assert "17 segments in 40 tracks" in block["line"]
    assert "only 17 growth segments, under 30" in block["line"]


def test_enough_segments_and_tracks_raise_no_flag() -> None:
    assert _few(_flags(30, 40)) is None
    assert _few(_flags(None, 40)) is None


def test_few_tracks_with_many_segments_keeps_the_track_opening() -> None:
    """A labelled tip: 4 filaments give 45 growth segments. The rule counts the
    segments, so the rate stands with the track caveat, not a segment count."""
    flag = _few(_flags(45, 4))
    assert flag is not None
    assert flag.message.startswith("Too few tracks for reliable statistics;")
    assert "growth segments" not in trust.flag_opening(flag.message)


def test_an_old_few_tracks_message_still_withholds_on_the_count() -> None:
    """A result written before this rule carries the old opening; the count in
    its summary decides, so reassessment withholds it too."""
    old = Flag("warn", "few_tracks", "Too few tracks for reliable statistics; pool more "
               "cells or fields of view first. Only 10 tracks passed.")
    block = trust.assess_trust({"n_tracks_analysed": 10}, _summary(8, 10), [old])
    assert block["growth_rate"]["status"] == "withheld"
    block = trust.assess_trust({"n_tracks_analysed": 10}, _summary(14, 10), [old])
    assert block["growth_rate"]["status"] == "usable_with_caveats"


@pytest.mark.parametrize(
    ("count", "status"),
    [(0, "withheld"), (11.5, "withheld"), ("14", "withheld"), (True, "withheld"),
     (14.0, "usable_with_caveats"), ("absent", "usable_with_caveats")],
)
def test_a_recorded_count_that_is_no_whole_number_cannot_clear_the_floor(count, status) -> None:
    """A zero or fractional count must not pass the count check. A recorded
    count must be a positive whole number; a count that is not recorded at
    all leaves the flag a caveat, as before."""
    summary = _summary(14, 10)
    if count == "absent":
        del summary["growth_rate_um_min"]["n"]
    else:
        summary["growth_rate_um_min"]["n"] = count
    flag = Flag("warn", "few_tracks", "Too few tracks for reliable statistics; pool more "
                "cells or fields of view first. Only 10 tracks passed.")
    block = trust.assess_trust({"n_tracks_analysed": 10}, summary, [flag])
    assert block["growth_rate"]["status"] == status


@pytest.mark.parametrize(("n_segments", "status"), [(9, "withheld"), (13, "usable_with_caveats")])
def test_assess_reads_the_count_from_the_summary(n_segments, status) -> None:
    """The seam: qc.assess hands the summary's segment count to the flag."""
    result = _straight_result(n_tracks=24, n_frames=12)
    result.summary["growth_rate_um_min"] = {
        "median": 9.8,
        "iqr": [8.1, 11.2],
        "n": n_segments,
        "n_tracks_contributing": n_segments,
    }
    block = qc.assess(result)
    few = next(f for f in block["flags"] if f["code"] == "few_tracks")
    assert few["message"].startswith(f"Only {n_segments} growth segments, under ")
    assert block["trust"]["growth_rate"]["status"] == status


@pytest.mark.parametrize("count", [0, 11.5, "14", -1])
def test_assess_withholds_a_rate_whose_recorded_count_is_no_whole_number(count) -> None:
    """Integration reader (Astra), finding 2: with 20 or more tracks, qc.assess
    turned such a count into None, raised no few_tracks flag and called the
    rate usable, "0 segments from 24 tracks" included."""
    result = _straight_result(n_tracks=24, n_frames=12)
    result.summary["growth_rate_um_min"] = {
        "median": 9.8, "iqr": [8.1, 11.2], "n": count, "n_tracks_contributing": 24,
    }
    block = qc.assess(result)
    few = next(f for f in block["flags"] if f["code"] == "few_tracks")
    assert few["message"].startswith("No usable growth-segment count is recorded; ")
    assert block["trust"]["growth_rate"]["status"] == "withheld"
    assert "9.80" not in block["trust"]["growth_rate"]["line"]

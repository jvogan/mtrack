"""Labelled-tip rates are not validated against simulation, and every status says so.

On a rendered labelled-tip movie tip tracking read growth 18% high with status
"usable" (and ±4% from the comet presets), and shrinkage 33% low with no status.
"""

from __future__ import annotations

from mtrack import trust

from test_trust_expected_error import _qc

TIP_SUMMARY = {
    "growth_rate_um_min": {"median": 23.4, "iqr": [18.0, 28.0], "n": 200, "n_tracks_contributing": 40},
    "shrink_rate_um_min": {"median": 13.2, "iqr": [9.0, 17.0], "n": 60, "n_tracks_contributing": 30},
    "catastrophe_freq_per_min": {"point": 1.2},
    "rescue_freq_per_min": {"point": 2.9},
    "dynamics": {"comet_mode": False, "time_growth_min": 20.0, "time_shrink_min": 5.0},
}
CAVEAT = "tip tracking is not validated against simulation"


def _tips(**extra) -> dict:
    return trust.assess_trust({**_qc(2.0), "comet_mode": False, **extra}, TIP_SUMMARY, [])


def test_labelled_tip_growth_is_at_most_usable_with_caveats_and_prints_no_error() -> None:
    growth = _tips()["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert CAVEAT in growth["line"], growth["line"]
    assert "±" not in growth["line"], growth["line"]
    assert "expected error is unknown" in growth["next_step"]


def test_catastrophe_rescue_and_shrinkage_each_carry_a_status_and_the_caveat() -> None:
    block = _tips()
    events = block["event_rates"]
    assert events["status"] == "usable_with_caveats"
    assert "catastrophe" in events["line"] and "rescue" in events["line"]
    assert CAVEAT in events["line"], events["line"]
    shrink = block["shrinkage_rate"]
    assert shrink["status"] == "usable_with_caveats"
    assert "13.2 µm/min" in shrink["line"] and CAVEAT in shrink["line"], shrink["line"]
    assert trust.is_trust_block(block)


def test_shrinkage_is_withheld_with_the_growth_rate() -> None:
    block = trust.assess_trust({**_qc(2.0), "comet_mode": False, "pixel_size_calibration": "assumed",
                                "physical_rate_calibrated": False}, TIP_SUMMARY, [])
    if block["growth_rate"]["status"] == "withheld":
        assert block["shrinkage_rate"]["status"] == "withheld"
        assert block["shrinkage_rate"]["blocking"] == block["growth_rate"]["blocking"]


def test_comets_keep_their_stated_error_and_have_no_shrinkage_entry() -> None:
    summary = {**TIP_SUMMARY, "dynamics": {"comet_mode": True}}
    block = trust.assess_trust({**_qc(2.0), "comet_mode": True}, summary, [])
    assert "±4%" in block["growth_rate"]["line"]
    assert "shrinkage_rate" not in block


def test_the_short_reply_gives_each_frequency_its_caveat() -> None:
    """Both rate lines from ``mtrack track`` include the caveat."""
    from mtrack import cli
    from mtrack.types import Calibration, Result

    result = Result(
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="metadata"),
        summary={"n_detections": 1674, "n_tracks": 251, "n_tracks_analysed": 109,
                 "min_track_length_frames": 5, **TIP_SUMMARY},
        params={"measurement_contract": {"marker_mode": "tip", "dynamics_status": "measured"}},
        qc={"pixel_size_calibration": "metadata", "frame_interval_calibration": "metadata",
            "comet_mode": False, "linking_distance_px": 11.63, "expected_step_px_at_20um_min": 6.23},
        flags=[],
    )
    lines = cli._short_reply(result).splitlines()
    rates = [line for line in lines if line.startswith(("Catastrophe frequency", "Rescue frequency"))]
    assert len(rates) == 2, lines
    for line in rates:
        assert CAVEAT in line, line

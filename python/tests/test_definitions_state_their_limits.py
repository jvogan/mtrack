"""Sentences that define a reported number state its population and limits.

Each check pins one definition a scientist reads: the censoring note on the
labelled-tip catastrophe estimate, the two catastrophe ceilings in the formula
appendix, the sign relation between a track kymograph and dynamics, the
polarity a track kymograph proposes, the document sentences about counted
populations and caps, and the bias statement for the projected speed.
"""

from __future__ import annotations

import pathlib

import numpy as np
import pandas as pd
import pytest

from mtrack import dynamics as D
from mtrack import filaments, kymograph, validate
from mtrack.types import Calibration, Movie, Result

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCIENCE = (ROOT / "docs" / "SCIENCE.md").read_text(encoding="utf-8")
CONTRACT = (ROOT / "docs" / "CONTRACT.md").read_text(encoding="utf-8")
VALIDATION = (ROOT / "docs" / "VALIDATION.md").read_text(encoding="utf-8")
CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def test_censoring_note_claims_no_universal_bias_direction():
    rows = [
        dict(track_id=0, segment_index=0, kind="growth", start_frame=0,
             end_frame=30, duration_s=60.0, length_um=5.0, speed_um_min=5.0,
             r2=1.0, backward=False),
    ]
    seg = pd.DataFrame(rows)
    seg.attrs["mtrack_dynamics"] = {"comet_mode": False, "min_segment_frames": 3}
    points = pd.DataFrame(
        {"track_id": [0], "frame": [0], "y_px": [1.0], "x_px": [1.0],
         "det_id": [0], "gap": [False]}
    )
    summary = D.compute_summary(points, pd.DataFrame(), seg, CALIB, comet_mode=False)
    note = summary["dynamics"]["catastrophe"]["note"]
    assert "biases the estimate slightly downward" not in note
    assert "observed growth time" in note
    assert "Deflating" not in SCIENCE
    assert "evidence of a cell cortex" in SCIENCE


def test_the_field_edge_sentence_says_what_each_estimate_keeps():
    """§2.4 said both estimates keep an edge ending's growth time; the one without edge endings drops it."""
    from mtrack import link

    cal = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
    rows = []
    for track_id, x in ((0, 24.0), (1, 3.0)):  # an interior ending, and one inside the 5 px edge band
        for i, frame in enumerate(range(2, 12)):
            rows.append(dict(track_id=track_id, frame=frame, y_px=20.0 + 2 * i, x_px=x,
                             det_id=len(rows), gap=False))
    points = pd.DataFrame(rows)
    seg = D.segment_tracks(points, cal, comet_mode=True, orient="net")
    summary = D.compute_summary(points, link.track_statistics(points, cal), seg, cal, comet_mode=True,
                                n_frames=45, shape_yx=(100, 100), min_track_length_frames=5, max_gap_frames=2)
    risk = summary["dynamics"]["catastrophe"]["risk_set"]
    # After the fifth detection each track has five survived intervals and one ending.
    assert (risk["n_events_upper"], risk["intervals_at_risk_upper"]) == (2, 12)
    assert (risk["n_events_excluding_border"], risk["intervals_at_risk_excluding_border"]) == (1, 6)
    science = " ".join(SCIENCE.split())
    assert "both keep its growth time" not in science
    assert "`upper` (`unexplained_termination_rate`), which keeps all its growth time." in science
    assert ("`excluding_border_terminations`, which also leaves out its growth time inside the "
            "field-edge band.") in science


def test_censoring_wording_claims_consistency_not_unbiasedness():
    # Events over exposure is the maximum-likelihood estimator under a
    # constant hazard and independent censoring, and it is consistent. It is
    # not unbiased: two fully observed Exp(1/min) episodes give
    # E[2 / (T1 + T2)] = 2/min, because T1 + T2 is Gamma(2, 1).
    seg = pd.DataFrame([
        dict(track_id=0, segment_index=0, kind="growth", start_frame=0,
             end_frame=30, duration_s=60.0, length_um=5.0, speed_um_min=5.0,
             r2=1.0, backward=False),
    ])
    seg.attrs["mtrack_dynamics"] = {"comet_mode": False, "min_segment_frames": 3}
    points = pd.DataFrame(
        {"track_id": [0], "frame": [0], "y_px": [1.0], "x_px": [1.0],
         "det_id": [0], "gap": [False]}
    )
    for strict in (True, False):
        summary = D.compute_summary(points, pd.DataFrame(), seg, CALIB,
                                    comet_mode=False, strict_transitions=strict)
        note = summary["dynamics"]["catastrophe"]["note"]
        assert "no systematic bias" not in note
        assert "censored exposure is required" in note
        assert "maximum-likelihood" in note and "consistent" in note
        assert "does not imply a downward bias" in note
        assert "not unbiased" in note and "n/(n-1)" in note
    flat = " ".join(SCIENCE.split())
    assert "has no systematic bias" not in flat
    assert "Keeping observed censored exposure is required." in flat
    assert "usual maximum-likelihood estimator and is consistent" in flat
    assert "does not imply a universal downward bias" in flat
    assert "two exponential episodes at 1/min give 2/min on average" in flat
    # A border ending is an event in `upper` and none in
    # excluding_border_terminations, which also drops its growth time in the band.
    assert "the field edge contributes" not in flat
    assert "is an event in `upper`" in flat
    assert "no event in `excluding_border_terminations`" in flat
    assert "with and without border-terminating tracks" not in flat
    assert "with and without counting border terminations" in flat
    assert "removing one of two border events" not in flat
    assert "leaves out those tracks' growth time as well as their endings" in flat


def test_appendix_maps_each_ceiling_to_its_field_and_unit():
    assert "f_cat,max     = 1 / Δt" not in SCIENCE
    assert "f_cat,acq     = 60 / Δt[s]" in SCIENCE
    assert "f_cat,max     = 60 / (Δt[s] × min_phase_intervals)" in SCIENCE
    assert "`summary.dynamics.f_cat_acquisition_ceiling_per_min`" in SCIENCE


def test_track_kymograph_shares_the_axis_not_necessarily_the_sign():
    doc = " ".join((filaments.track_kymograph.__doc__ or "").split())
    assert "refer to the same direction" not in doc
    assert "same geometric axis but can have opposite signs" in doc
    assert "a reviewer has to confirm it" in doc


def _track_proposal(marker_mode: str) -> dict:
    # x = 20, 21, 22, 21, 20, 19, 18, 17 px: an initial +x phase, then net
    # motion toward -x. The track ROI points along the net motion.
    points = pd.DataFrame({
        "track_id": 0, "frame": range(8),
        "x_px": [20.0, 21.0, 22.0, 21.0, 20.0, 19.0, 18.0, 17.0],
        "y_px": 20.0, "gap": False, "det_id": range(8),
    })
    movie = Movie(frames=np.zeros((8, 64, 64), np.float32), calib=CALIB)
    result = Result(points=points, calib=CALIB, source=movie.meta)
    document = kymograph.build_document(
        movie, mode="track", result=result, track_ids=[0],
        marker_mode=marker_mode, extend_px=0, extend_fraction=0,
    )
    return document["rois"][0]


@pytest.mark.parametrize("marker_mode", ["lattice", "labelled_tip", "unknown"])
def test_a_track_of_a_non_comet_marker_proposes_no_polarity(marker_mode):
    # Net motion does not establish polarity on a lattice speckle or labelled tip, because
    # either can move during growth and shrinkage.
    roi = _track_proposal(marker_mode)
    assert roi["review_status"] == "proposed"
    assert roi["growth_direction"] == "unknown"
    assert roi["direction_source"] == "unknown"


def test_a_comet_track_proposes_its_motion_as_the_growth_direction():
    # An EB comet exists only while its plus end grows.
    roi = _track_proposal("comet")
    assert roi["review_status"] == "proposed"
    assert roi["growth_direction"] == "start_to_end"
    assert roi["direction_source"] == "track_motion"


def test_document_sentences_say_what_the_code_computes():
    # Document sentences 1, 2 and 6 to 10 below, and the
    # forward-gap wording. CONTRACT keeps some of these in // comments, so
    # those fragments are matched within one line.
    validation = " ".join(VALIDATION.split())
    science = " ".join(SCIENCE.split())
    # 1. The empty growth sample names its implemented cases.
    assert "every return of that function records `n_tracks_segmented`" in validation
    # 2. Permissive counts come from the raw phase sequence.
    assert "on the raw phase sequence, without pause bridging" in science
    assert "counted on the raw phase sequence, without pause bridging" in CONTRACT
    # 6. Gap cap: the smaller of the enabled caps; a 0 gap cap is disabled.
    assert "It is the smaller of the enabled" in CONTRACT
    assert "max_speed_um_min = 6 the applied cap is 6" in CONTRACT
    # 7. SNR falls back to frame noise when the annulus noise is zero.
    assert "frame noise when the annulus" in CONTRACT
    # 8. Noise adds length to the fitted speed in expectation only.
    assert "always adds length" not in validation
    assert "adds length in expectation" in validation
    fit_doc = " ".join((validate.growth_rates_from_points.__doc__ or "").split())
    assert "always adds length" not in fit_doc
    assert "adds length in expectation" in fit_doc
    # 9. IDR and target effectiveness have truth-side denominators, not
    # prediction-independent values.
    assert "depend only on the truth side" not in CONTRACT
    assert "depend only on the truth side" not in validation
    assert "IDR is IDTP / N_GT" in CONTRACT
    assert "IDR is IDTP / N_GT" in validation
    # 10. An imaging edge is not informative only at a biological boundary.
    assert "informative only where it coincides" not in CONTRACT
    assert "can be informative if, for example" in CONTRACT
    # Finding 11: a sub-floor negative gap is forward, not "level or ahead".
    gap_doc = " ".join((D._count_backward_gaps.__doc__ or "").split())
    assert "not classified as backward" in gap_doc


def test_projected_speed_is_not_called_unbiased():
    module_doc = D.__doc__ or ""
    assert "has *zero* mean bias" not in module_doc
    assert "not exactly unbiased" in module_doc
    assert "Unbiased," not in (D.project_track.__doc__ or "")

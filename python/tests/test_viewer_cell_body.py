"""The viewer's away/toward colours come from the biology table's own rows."""

from mtrack import biology

BODY = {"found": True, "source": "thickest part of the cell outline",
        "centre_yx": [10.0, 12.0], "radius_um": 3.0}
ROWS = {"away": [[1, 0, 5], [2, 3, 9]], "toward": [[3, 1, 4]]}


def _doc(body=BODY, **entry):
    return {"cell_body": body, "measurements": {"growth_away_from_body": entry}}


def test_block_carries_the_table_rows_and_share():
    block = biology.viewer_cell_body(_doc(value=66.6667), ROWS)
    assert block["centre_yx"] == [10.0, 12.0]
    assert block["away_share_pct"] == 66.7
    assert block["segments"] == {"away": [[1, 0, 5], [2, 3, 9]], "toward": [[3, 1, 4]]}


def test_no_block_without_a_measured_share():
    # A failed outline check or a region run leaves no body; the hue wheel stays.
    assert biology.viewer_cell_body(_doc(body=None, value=None), ROWS) is None
    assert biology.viewer_cell_body(_doc(body={**BODY, "found": False}, value=None), ROWS) is None
    assert biology.viewer_cell_body(_doc(value=None, not_measurable="no segment"), ROWS) is None
    assert biology.viewer_cell_body(_doc(value=80.0, withheld="QC withheld"), ROWS) is None


def test_no_block_from_an_outline_that_failed_its_check():
    doc = _doc(value=75.0)
    doc["cell_outline"] = {"source": "given", "check": {"trusted": False}}
    assert biology.viewer_cell_body(doc, ROWS) is None
    doc["cell_outline"] = {"source": "movie", "trusted": False}
    assert biology.viewer_cell_body(doc, ROWS) is None


def test_measuring_a_whole_field_movie_prints_no_numpy_warning():
    """`mtrack track --html` measures the cell body on every run. Pixels the
    geodesic distance cannot reach are infinite, and a segment between two of
    them gave numpy's "invalid value encountered in subtract" on the user's
    terminal; such a segment is already left out by its non-finite delta."""
    import warnings

    import mtrack
    from mtrack import synth

    movie, _truth = synth.simulate_preset("easy", n_frames=60)
    result = mtrack.track(movie, compute_hash=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        biology.measure(result, movie)

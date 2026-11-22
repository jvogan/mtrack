"""What the regions page says under its title and in its tables.

A look at the page on the control neuron found a mask line that called
mtrack's own regions "manual".
"""
from __future__ import annotations

from mtrack import region_viewer


def _template() -> str:
    return region_viewer.template_text()


def test_regions_mtrack_drew_are_said_to_be_drawn_by_mtrack():
    # regions.py records its own masks as "mtrack named regions (<division>): ..." with review "unreviewed".
    page = _template()
    assert "/^mtrack named regions \\(([^)]+)\\)/.exec(maskModel||'')" in page
    assert "'Regions: drawn by mtrack'" in page
    for division in ("distance from the cell body", "quarters", "named parts and polygons"):
        assert f"'{division}'" in page


def test_one_disappearance_status_is_said_once_in_the_heading():
    # When every row shares a status the heading says it and the column goes.
    page = _template()
    assert '<th scope="col" id="dis-status-col">Status</th>' in page
    assert "const one=statuses.size===1&&RATE_STATUS[first]!==undefined;" in page
    assert "setText('dis-title','Comet disappearance'+(one?' · '+rateStatus(first)[0]:''));" in page
    assert "$('dis-status-col').hidden=one;" in page
    assert "if(!one)tr.append(make('td',st[0],'st '+st[1]));" in page


def test_the_disappearance_rate_unit_names_minutes_of_growth():
    # A reader asked how 284 endings make 6.7 per min: the rate is per minute of growth, not of movie.
    page = _template()
    assert ">Rate<span class=\"unit\">per min of growth</span></th>" in page
    assert ">Rate<span class=\"unit\">per min</span></th>" not in page
    assert "setText('dis-unit',has?'per min of growth':'');" in page


def test_the_heading_names_the_movie_without_its_extension():
    # One movie name on every page: DMSO_220412_cell0004_after, not DMSO_220412_cell0004_after.ome.tif.
    page = _template()
    assert "const movieName=R.source.filename?R.source.filename.replace(/(\\.ome)?\\.[^.]+$/i,'')||R.source.filename:'';" in page
    assert "setText('movie-name',movieName||D.title);" in page
    # The full file name stays one hover away.
    assert "$('movie-name').title=R.source.filename||D.title;" in page


def test_the_selected_region_name_has_a_tooltip_when_truncated():
    page = _template()
    assert "white-space:nowrap;overflow:hidden;text-overflow:ellipsis" in page
    assert "$('region-name').title=r?r.name:'All regions';" in page

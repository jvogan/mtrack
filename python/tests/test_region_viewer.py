"""Offline viewer source binding and embedded image/payload correctness."""
from copy import deepcopy
import base64
import hashlib
import io
import json
import re

import numpy as np
import pandas as pd
from PIL import Image
import pytest

from mtrack.region_viewer import write_html
from mtrack.regions import labels_from_masks
from mtrack.types import Calibration, Movie, Result, SourceMeta


def fixture(*, calibrated=True, shape=(4, 32, 48)):
    rng = np.random.default_rng(7)
    movie = Movie(rng.normal(10, 2, shape).astype(np.float32),
                  calib=Calibration(pixel_size_um=.2, frame_interval_s=2,
                                    source="user" if calibrated else "assumed"),
                  meta=SourceMeta(filename="movie.tif", sha256="a"*64, effective_axes="TYX",
                                  axis_interpretation_source="user"))
    points = pd.DataFrame({"track_id": [0]*4+[1]*4, "frame": list(range(4))*2,
                           "y_px": [12., 12., 12., 12., 22., 22., 22., 22.],
                           "x_px": [10., 11., 12., 13., 33., 34., 35., 36.],
                           "det_id": list(range(8)), "gap": [False]*8})
    result = Result(source=deepcopy(movie.meta), calib=deepcopy(movie.calib), points=points,
                    params={"measurement_contract": {"marker_mode": "comet"}})
    labels = np.zeros(shape[1:], dtype=np.uint16)
    labels[4:20, 4:22] = 1
    labels[18:30, 27:44] = 2
    return result, movie, labels


def extract(path):
    text = path.read_text()
    raw = re.search(r'<script id="mtrack-region-data" type="application/json">(.*?)</script>', text, re.S).group(1)
    return text, json.loads(raw), raw


def image(uri):
    return Image.open(io.BytesIO(base64.b64decode(uri.split(',', 1)[1])))


def test_payload_native_labels_preview_axes_and_result_not_mutated(tmp_path):
    result, movie, labels = fixture()
    result.result_id = "leave_runtime_identity_alone"
    before = deepcopy(result)
    target = write_html(result, labels, tmp_path / "context.html", movie=movie,
                        names={1: "Cell A", 2: "Cell B"}, provenance={"layer": "cells"},
                        context_image=np.median(movie.frames, axis=0))
    text, payload, raw = extract(target)
    assert payload['shape'] == [4, 32, 48]
    assert len(payload['frames']) == 4
    assert len(payload['label_images']) == 1
    assert image(payload['label_images'][0]).size == (48, 32)
    pixels = np.asarray(image(payload['label_images'][0]))
    assert pixels[12, 10].tolist() == [1, 0, 0, 255]
    assert pixels[22, 33].tolist() == [2, 0, 0, 255]
    assert pixels[0, 0].tolist() == [0, 0, 0, 0]
    assert payload['report']['regions'][0]['name'] == 'Cell A'
    assert payload['context_image'].startswith('data:image/jpeg;')
    assert payload['calibration'] == {'pixel_size_um': .2, 'frame_interval_s': 2.}
    assert len(payload['kymographs']) == 2
    preview = payload['kymographs'][0]
    assert preview['review_status'] == 'proposed'
    assert preview['marker_mode'] == 'comet'
    assert preview['roi_source'] == 'track_axis'
    assert preview['image_stage'] == 'loaded'
    assert preview['frame_indices'] == [0, 1, 2, 3]
    assert len(preview['distance_px']) == preview['shape'][1]
    assert len(preview['vertices_yx']) == 2
    assert image(preview['image']).size == tuple(reversed(preview['shape']))
    assert hashlib.sha256(raw.encode()).hexdigest() in text
    assert result.result_id == before.result_id
    pd.testing.assert_frame_equal(result.points, before.points)
    assert result.params == before.params


def test_unsafe_title_and_metadata_stay_data(tmp_path):
    result, movie, labels = fixture()
    hostile = '</ScRiPt><script>globalThis.evil=1</script><img src=x onerror=alert(1)>'
    result.source.filename = hostile
    text, payload, raw = extract(write_html(result, labels, tmp_path/'unsafe.html', movie=movie,
        title=hostile, names={1: hostile}, provenance={'notes': hostile}))
    assert hostile not in text
    assert '<' not in raw
    assert payload['title'] == hostile
    assert payload['report']['source']['filename'] == hostile
    assert payload['report']['provenance']['notes'] == hostile
    assert '&lt;/ScRiPt&gt;' in text
    assert 'innerHTML' not in text and 'eval(' not in text


@pytest.mark.parametrize('change,match', [
    ('sha256', 'SHA-256'), ('channel', 'channel'), ('axes_override', 'axes'),
    ('z_reduction', 'reduction'), ('effective_axes', 'axes provenance'), ('frame_subset', 'source frame'),
    ('drift', 'drift-corrected'), ('pixel_size', 'calibration'),
    ('time_provenance', 'calibration'),
])
def test_source_drift_and_calibration_mismatch_rejected(tmp_path, change, match):
    result, movie, labels = fixture()
    if change == 'sha256': result.source.sha256 = 'b'*64
    elif change == 'channel': result.source.channel = 1
    elif change == 'axes_override': result.source.axes_override = 'TYX'
    elif change == 'effective_axes': result.source.effective_axes = 'ZYX'
    elif change == 'z_reduction': result.source.z_reduction = 'mean'
    elif change == 'frame_subset': result.params['load'] = {'source_n_frames': 8, 'source_frame_indices': [0,2,4,6]}
    elif change == 'drift': result.params['preprocess'] = {'drift': {'applied': True}}
    elif change == 'pixel_size': result.calib.pixel_size_um = .5
    elif change == 'time_provenance': result.calib.frame_interval_source = 'assumed'
    with pytest.raises(ValueError, match=match):
        write_html(result, labels, tmp_path/'bad.html', movie=movie)
    assert not (tmp_path/'bad.html').exists()


def test_unknown_source_requires_shared_meta_or_source_identity(tmp_path):
    result, movie, labels = fixture()
    result.source.sha256 = movie.meta.sha256 = None
    with pytest.raises(ValueError, match='cannot establish'):
        write_html(result, labels, tmp_path/'bad.html', movie=movie)
    result.source = movie.meta
    assert write_html(result, labels, tmp_path/'good.html', movie=movie).exists()


def test_time_masks_overlap_and_unknown_calibration(tmp_path):
    result, movie, labels = fixture(calibrated=False)
    first = np.stack([labels == 1]*4)
    second = np.stack([labels == 2]*4)
    second[:, 12, 10] = True
    masks = labels_from_masks([first, second])
    with pytest.raises(ValueError, match='temporal_identity_confirmed'):
        write_html(result, masks, tmp_path/'bad.html', movie=movie)
    _, data, _ = extract(write_html(result, masks, tmp_path/'time.html', movie=movie,
                                    temporal_identity_confirmed=True))
    assert len(data['label_images']) == 4
    assert data['calibration'] == {'pixel_size_um': None, 'frame_interval_s': None}
    pixels = np.asarray(image(data['label_images'][0]))
    assert pixels[12, 10].tolist() == [255,255,255,255]
    assert data['report']['summary']['n_ambiguous_points'] == 1
    assert data['report']['regions'][0]['growth_rate_um_min']['median'] is None


def test_display_frames_capped_and_context_dimensions_checked(tmp_path):
    result, movie, labels = fixture(shape=(4, 900, 1000))
    _, data, _ = extract(write_html(result, labels, tmp_path/'large.html', movie=movie,
                                    kymograph_track_ids=[]))
    assert max(image(data['frames'][0]).size) == 768
    assert image(data['label_images'][0]).size == (1000,900)
    with pytest.raises(ValueError, match='context_image'):
        write_html(result, labels, tmp_path/'bad.html', movie=movie,context_image=np.zeros((3,4)))
    with pytest.raises(ValueError, match='context_image'):
        write_html(result, labels, tmp_path/'nan.html', movie=movie,context_image=np.full((900,1000),np.nan))


def test_kymograph_selection_limit_membership_and_gap_exclusion(tmp_path, monkeypatch):
    result, movie, labels = fixture()
    result.points.loc[1,'gap'] = True
    result.points.loc[1,'det_id'] = -1
    import mtrack.filaments
    real_sampler = mtrack.filaments.track_kymograph
    seen = []
    def sampler(movie, points, track_id, **kwargs):
        seen.append(points.copy())
        return real_sampler(movie, points, track_id, **kwargs)
    monkeypatch.setattr(mtrack.filaments, 'track_kymograph', sampler)
    _, data, _ = extract(write_html(result, labels, tmp_path/'one.html', movie=movie,
                                    kymograph_track_ids=[0]))
    assert [k['track_id'] for k in data['kymographs']] == [0]
    assert not seen[0]['gap'].any()
    assert len(seen[0]) == 7
    for ids in ([0]*7, [0,0], [99], [True]):
        with pytest.raises(ValueError, match='kymograph'):
            write_html(result, labels, tmp_path/'bad.html', movie=movie,kymograph_track_ids=ids)


def test_no_external_assets_or_network_code(tmp_path):
    result, movie, labels = fixture()
    text, _, _ = extract(write_html(result, labels, tmp_path/'offline.html', movie=movie))
    assert "connect-src 'none'" in text
    assert "default-src 'none'" in text
    assert not re.search(r'(?:src|href)=["\']https?://', text)
    assert not re.search(r'\b(?:fetch|XMLHttpRequest|WebSocket|eval)\s*\(', text)
    assert '@import' not in text
    assert '<link' not in text
    assert 'innerHTML' not in text
    assert 'http://' not in text and 'https://' not in text
    assert '__MTRACK_' not in text


def test_placeholder_like_title_and_empty_result(tmp_path):
    result, movie, labels = fixture()
    title = '__MTRACK_DATA__ / __MTRACK_TITLE__ / __MTRACK_PAYLOAD_SHA__'
    text, payload, _ = extract(write_html(result, labels, tmp_path/'literal.html', movie=movie,
                                         title=title, kymograph_track_ids=[]))
    assert payload['title'] == title
    assert '<title>'+title+' · mtrack</title>' in text
    empty = Result(source=movie.meta, calib=movie.calib)
    _, payload, _ = extract(write_html(empty, labels, tmp_path/'empty.html', movie=movie))
    assert payload['report']['summary']['n_observed_points'] == 0
    assert payload['kymographs'] == []


@pytest.mark.parametrize('theme', ['light', 'dark', 'auto'])
def test_theme_is_pinned_on_the_document_and_template_is_identified(tmp_path, theme):
    from mtrack.region_viewer import template_sha256
    result, movie, labels = fixture()
    text, _, _ = extract(write_html(result, labels, tmp_path/f'{theme}.html', movie=movie,
                                    theme=theme, kymograph_track_ids=[]))
    assert f'<html lang="en" data-theme="{theme}">' in text
    assert (f'<meta name="mtrack-region-viewer-template-sha256" content="{template_sha256()}">'
            in text)


def test_default_theme_is_light_and_unknown_theme_rejected(tmp_path):
    result, movie, labels = fixture()
    text, _, _ = extract(write_html(result, labels, tmp_path/'default.html', movie=movie,
                                    kymograph_track_ids=[]))
    assert '<html lang="en" data-theme="light">' in text
    for bad in ('sepia', None, ['dark']):
        with pytest.raises(ValueError, match='theme'):
            write_html(result, labels, tmp_path/'bad.html', movie=movie, theme=bad)
    assert not (tmp_path/'bad.html').exists()


def test_page_names_itself_regions_and_shows_the_file_name(tmp_path):
    """The title row identifies the page and the movie."""
    result, movie, labels = fixture()
    text, payload, _ = extract(write_html(result, labels, tmp_path/'r.html', movie=movie,
                                         kymograph_track_ids=[]))
    assert payload['title'] == 'Regions'
    assert '<title>Regions · mtrack</title>' in text
    assert "setText('title',D.marker_mode==='comet'?'Comets by region':'Microtubules by region');" in text
    assert '<span class="movie-name" id="movie-name" data-v>' in text


def test_map_and_selected_measurements_precede_the_closed_drawer():
    from mtrack import region_viewer

    page = region_viewer.template_text()
    drawer = page.index('<section class="drawer" id="drawer" aria-label="Details" hidden>')
    assert page.index('aria-controls="drawer" aria-expanded="false"') < page.index('id="microscopy"')
    assert page.index('id="microscopy"') < page.index('id="growth-selection"') < drawer
    assert page.index('id="dis-selection"') < drawer
    for control in ('growth-regions', 'dis-regions', 'kymo-content', 'mask-provenance', 'hint'):
        assert page.index(f'id="{control}"') > drawer

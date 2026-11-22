from __future__ import annotations

import base64
import copy
import csv
import json

import numpy as np
import pandas as pd
import pytest
from scipy import ndimage as ndi
import tifffile

from mtrack import cli
from mtrack import kymograph as kymograph_module
from mtrack.filaments import line_kymograph
from mtrack.kymograph import (
    apply_review,
    build_document,
    document_identity,
    read_document,
    validate_document,
    write_document,
    write_measurements_csv,
)
from mtrack.io import load_movie, result_identity, write_result
from mtrack.preprocess import subtract_background
from mtrack.types import Calibration, Kymograph, Movie, Result, SourceMeta


def _movie(
    *,
    n_frames: int = 5,
    height: int = 32,
    width: int = 40,
    calib: Calibration | None = None,
    sha: str | None = None,
    path: str | None = None,
) -> Movie:
    yy, xx = np.mgrid[:height, :width]
    frames = np.empty((n_frames, height, width), dtype=np.float32)
    for frame in range(n_frames):
        frames[frame] = np.exp(
            -((yy - height / 2) ** 2 + (xx - (8 + frame)) ** 2) / 4.0
        )
    meta = SourceMeta(
        filename="movie.npy" if path else None,
        path=path,
        sha256=sha,
        dtype="float32",
    )
    return Movie(frames, calib=calib or Calibration(), meta=meta)


def _points(track_id: int = 3) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "track_id": [track_id] * 4,
            "frame": [0, 1, 2, 3],
            "y_px": [16.0, 16.0, 16.0, 16.0],
            "x_px": [8.0, 10.0, 12.0, 14.0],
            "det_id": [0, 1, 2, 3],
            "gap": [False, False, False, False],
        }
    )


def _review(
    document: dict,
    *,
    classification: str = "growth",
    classification_note: str = "",
    end_column: float = 2.0,
) -> dict:
    roi = document["rois"][0]
    return {
        "schema": "mtrack.kymograph.review.v1",
        "generated_at": "2026-07-28T00:00:00Z",
        "kymograph_id": document["kymograph_id"],
        "source_sha256": document["source"]["sha256"],
        "projection_sha256": document["projection"]["sha256"],
        "roi_intensity_digests": [
            {
                "roi_id": roi["id"],
                "intensity_sha256": roi["sampling"]["intensity_sha256"],
            }
        ],
        "roi_reviews": [
            {
                "roi_id": roi["id"],
                "review_status": "accepted",
                "growth_direction": "start_to_end",
                "direction_source": "reviewer",
            }
        ],
        "measurements": [
            {
                "id": "measurement-1",
                "roi_id": roi["id"],
                "source": "reviewer",
                "classification": classification,
                "classification_note": classification_note,
                "start": {
                    "row": 0.0,
                    "column": 0.0,
                    "frame": float(roi["sampling"]["frame_indices"][0]),
                    "distance_px": 0.0,
                },
                "end": {
                    "row": 2.0,
                    "column": end_column,
                    "frame": float(roi["sampling"]["frame_indices"][2]),
                    "distance_px": end_column * float(roi["step_px"]),
                },
                "preview": {"rate_value": 999999.0, "rate_unit": "wrong"},
            }
        ],
        "authority": {"measurements": "python_recomputes_from_endpoints"},
    }


def _swap_in_a_different_valid_projection(document: dict) -> dict:
    other_movie = _movie()
    other_movie.frames = np.flip(other_movie.frames, axis=2).copy()
    other = build_document(
        other_movie,
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    assert other["projection"]["sha256"] != document["projection"]["sha256"]
    swapped = copy.deepcopy(document)
    swapped["projection"] = copy.deepcopy(other["projection"])
    return swapped


def test_kymograph_html_css_cannot_close_its_style_element(tmp_path, monkeypatch):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    from mtrack import _kymograph_assets

    hostile = '.trap::after { content: "</StYlE><script>window.TRAP=1</script>"; }'
    monkeypatch.setattr(_kymograph_assets, "KYMOGRAPH_CSS", hostile)
    path = kymograph_module.write_html(document, tmp_path / "style-trap.html")
    html = path.read_text(encoding="utf-8")

    assert html.count("</style>") == 1
    assert "<\\/StYlE>" in html


def test_kymograph_html_opens_light_unless_a_theme_is_requested(tmp_path):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    light = kymograph_module.write_html(document, tmp_path / "light.html")
    dark = kymograph_module.write_html(document, tmp_path / "dark.html", theme="dark")
    auto = kymograph_module.write_html(document, tmp_path / "auto.html", theme="auto")

    light_html = light.read_text(encoding="utf-8")
    assert '<html lang="en" data-theme="light">' in light_html
    assert '<html lang="en" data-theme="dark">' in dark.read_text(encoding="utf-8")
    assert '<html lang="en" data-theme="auto">' in auto.read_text(encoding="utf-8")
    # The theme is presentation only: the embedded record is the same bytes.
    def record(html: str) -> str:
        return html.split('type="application/json">', 1)[1].split("</script>", 1)[0]

    assert record(light_html) == record(dark.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="theme must be one of"):
        kymograph_module.write_html(document, tmp_path / "bad.html", theme="sepia")


def test_kymograph_type_records_noncontiguous_frames_and_partial_axes():
    calib = Calibration(
        pixel_size_um=0.2,
        frame_interval_s=1.0,
        source="assumed",
        pixel_size_source="user",
        frame_interval_source="assumed",
    )
    kymo = line_kymograph(
        _movie(calib=calib),
        [(16, 2), (16, 20)],
        width_px=1,
        frames=[0, 2, 4],
    )
    assert np.array_equal(kymo.frame_indices, [0, 2, 4])
    assert kymo.duration_frames == 4
    assert kymo.display_distance_unit == "µm"
    assert kymo.display_time_unit == "frame"
    assert kymo.display_distance_values[-1] == pytest.approx(
        kymo.length_px * 0.2
    )
    assert np.array_equal(kymo.display_time_values, [0, 2, 4])
    with pytest.raises(ValueError, match="frame interval"):
        _ = kymo.duration_s


def _bare_kymograph(**overrides):
    values = {
        "image": np.ones((2, 3), dtype=np.float32),
        "coords_yx": np.asarray([[1, 1], [1, 2], [1, 3]], dtype=float),
        "vertices_yx": np.asarray([[1, 1], [1, 3]], dtype=float),
        "width_px": 1,
        "step_px": 1,
    }
    values.update(overrides)
    return Kymograph(**values)


@pytest.mark.parametrize("bad", [True, 1.5, "1", 2**53 + 1, -1])
@pytest.mark.parametrize("field", ["track_id", "source_track_id"])
def test_kymograph_rejects_coerced_or_unsafe_track_ids(field, bad):
    with pytest.raises(ValueError, match="Kymograph"):
        _bare_kymograph(**{field: bad})


@pytest.mark.parametrize(
    "bad", [[0, True], [0, 1.5], [0, "1"], [0, 2**53 + 1]]
)
def test_kymograph_rejects_coerced_or_unsafe_frame_indices(bad):
    with pytest.raises(ValueError, match="frame_indices"):
        _bare_kymograph(frame_indices=bad)


def test_kymograph_accepts_integral_float_ids_and_frames():
    kymo = _bare_kymograph(track_id=3.0, frame_indices=[0.0, 2.0])
    assert kymo.track_id == 3
    assert np.array_equal(kymo.frame_indices, [0, 2])


def test_viewer_mark_name_survives_record_validation_and_picture(tmp_path):
    from mtrack.kymo_lines import write_kymograph_picture

    doc = build_document(_movie(), mode="line", line_yx=[[16, 3], [16, 22]], mark_name="m2")
    assert doc["rois"][0]["mark_name"] == "m2"
    assert doc["rois"][0]["label"] == "Line m2"
    assert doc["auto_measurements"]["lines"][0]["letter"] == "m2"
    assert write_kymograph_picture(doc, tmp_path / "marked.png")["letters"] == ["m2"]
    changed = copy.deepcopy(doc)
    changed["rois"][0]["mark_name"] = "m3"
    changed["kymograph_id"] = document_identity(changed)
    with pytest.raises(ValueError, match="preserve each mark_name"):
        validate_document(changed)


def test_inset_movie_retains_endpoints_and_respects_the_record_byte_cap():
    source = _movie(n_frames=70, height=200, width=208)
    doc = build_document(
        source, mode="line", line_yx=[[3, 3], [195, 200]], auto_measure_streaks=False,
    )
    roi = doc["rois"][0]
    clip = roi["inset_movie"]
    assert clip["bounds_yx"] == [0, 0, 200, 208]
    assert clip["width_px"] == kymograph_module.INSET_MOVIE_LONG_SIDE_PX
    assert clip["row_stride"] == 2
    frames = base64.b64decode(clip["data_base64"])
    frame_size = clip["height_px"] * clip["width_px"]
    assert len(frames) == 36 * frame_size <= kymograph_module.MAX_INSET_MOVIE_BYTES
    assert frames[:frame_size] != frames[-frame_size:]

    for change, message in [
        ({"row_stride": 0}, "row_stride"),
        ({"width_px": clip["width_px"] - 1}, "dimensions"),
        ({"bounds_yx": [5, 0, 200, 208]}, "must contain the line"),
        ({"data_base64": "AAAA"}, "data_base64"),
        ({"sha256": "sha256:" + "0" * 64}, "sha256"),
        ({"unexpected": 1}, "fields"),
    ]:
        bad = copy.deepcopy(doc)
        bad["rois"][0]["inset_movie"].update(change)
        with pytest.raises(ValueError, match=message):
            validate_document(bad)
    roi.pop("inset_movie")
    doc["kymograph_id"] = document_identity(doc)
    assert "inset_movie" not in validate_document(doc)["rois"][0]


@pytest.mark.parametrize(
    "x_um,y_um,expected_yx,axis",
    [(0.1, 0.2, (31, 20), "Y"), (0.2, 0.1, (16, 39), "X")],
)
def test_kymograph_records_source_size_for_resampled_pixels(tmp_path, x_um, y_um, expected_yx, axis):
    path = tmp_path / "rectangular.ome.tif"
    tifffile.imwrite(
        path, np.zeros((3, 16, 20), dtype=np.uint8), ome=True, photometric="minisblack",
        metadata={"axes": "TYX", "PhysicalSizeX": x_um, "PhysicalSizeY": y_um, "TimeIncrement": 1.0},
    )
    with pytest.warns(UserWarning, match="declares non-square pixels"):
        doc = build_document(path, mode="line", line_yx=[[5, 5], [10, 14]], auto_measure_streaks=False)
    source = doc["source"]
    assert (source["height_px"], source["width_px"]) == expected_yx
    assert source["pixel_resample"] == {
        "source_shape_yx": [16, 20], "axis": axis, "factor": 2,
        "method": f"linear interpolation along {axis}",
    }
    source["pixel_resample"]["source_shape_yx"][0] += 1
    with pytest.raises(ValueError, match="pixel_resample disagrees"):
        validate_document(doc)


def test_document_payload_is_lossless_and_identity_excludes_display():
    document = build_document(
        _movie(), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1
    )
    roi = document["rois"][0]
    raw = base64.b64decode(roi["sampling"]["data_base64"])
    decoded = np.frombuffer(raw, dtype="<f4").reshape(
        roi["sampling"]["shape"]
    )
    expected = line_kymograph(
        _movie(), [(16, 2), (16, 20)], width_px=1
    ).image
    assert np.array_equal(decoded, expected)

    identity = document["kymograph_id"]
    changed = copy.deepcopy(document)
    changed["generated_at"] = "2099-01-01T00:00:00Z"
    changed["projection"]["contrast"]["invert"] = True
    changed["rois"][0]["sampling"]["display"]["invert"] = True
    changed["rois"][0]["label"] = "A display label"
    changed["params"]["execution"]["source_tree_sha256"] = "f" * 64
    changed["params"]["execution"]["source_revision"] = "e" * 40
    changed["params"]["execution"]["source_dirty"] = False
    assert document_identity(changed) == identity
    assert validate_document(changed)["kymograph_id"] == identity


def test_document_rejects_nonfinite_digest_corruption_and_out_of_bounds():
    document = build_document(
        _movie(), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1
    )
    bad = copy.deepcopy(document)
    bad["projection"]["contrast"]["lo"] = float("nan")
    with pytest.raises(ValueError, match="strict JSON"):
        validate_document(bad)

    bad = copy.deepcopy(document)
    payload = bytearray(base64.b64decode(bad["rois"][0]["sampling"]["data_base64"]))
    payload[0] ^= 1
    bad["rois"][0]["sampling"]["data_base64"] = base64.b64encode(
        payload
    ).decode("ascii")
    with pytest.raises(ValueError, match="intensity_sha256"):
        validate_document(bad)

    with pytest.raises(ValueError, match="source image bounds"):
        build_document(
            _movie(), mode="line", line_yx=[(16, -1), (16, 20)]
        )


def test_document_rejects_extra_fields_bad_metadata_and_stale_review_state():
    document = build_document(
        _movie(), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1,
        line_review_status="accepted",
    )
    assert document["qc"]["review_complete"] is True

    proposed = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    assert proposed["rois"][0]["review_status"] == "proposed"
    assert proposed["qc"]["review_complete"] is False
    assert "roi_requires_review" in {
        flag["code"] for flag in proposed["qc"]["flags"]
    }
    with pytest.raises(ValueError, match="cannot start as rejected"):
        build_document(
            _movie(),
            mode="line",
            line_yx=[(16, 2), (16, 20)],
            line_review_status="rejected",
        )

    bad = copy.deepcopy(document)
    bad["unexpected"] = True
    with pytest.raises(ValueError, match="document fields"):
        validate_document(bad)

    bad = copy.deepcopy(document)
    bad["source"]["unexpected"] = True
    with pytest.raises(ValueError, match="source fields"):
        validate_document(bad)

    for key, value, message in (
        ("mtrack_version", "", "mtrack_version"),
        ("generated_at", "not-a-timestamp", "UTC ISO timestamp"),
        ("generated_at", "2026-07-28", "UTC ISO timestamp"),
        ("generated_at", "2026-07-28T00:00:00", "UTC ISO timestamp"),
        ("generated_at", "2026-07-28T01:00:00+01:00", "UTC ISO timestamp"),
    ):
        bad = copy.deepcopy(document)
        bad[key] = value
        with pytest.raises(ValueError, match=message):
            validate_document(bad)

    bad = copy.deepcopy(document)
    bad["source"]["filename"] = 3
    with pytest.raises(ValueError, match="filename"):
        validate_document(bad)

    for field, value, message in (
        ("z_reduction", True, "z_reduction"),
        ("z_reduction", ["max"], "z_reduction"),
        ("axes_override", "tzyx", "uppercase"),
        ("axes_override", "TZ YX", "axis letters"),
        ("axes_override", "TZY", "exactly one Y"),
        ("axes_override", "TZYYX", "exactly one Y"),
        ("axes_override", "Y" + "T" * 63 + "X", "1 to 64"),
        ("axes_override", "ZZYX", "only Q may repeat"),
    ):
        bad = copy.deepcopy(document)
        bad["source"][field] = value
        with pytest.raises(ValueError, match=message):
            validate_document(bad)

    bad = copy.deepcopy(document)
    bad["qc"]["review_complete"] = False
    with pytest.raises(ValueError, match="review_complete"):
        validate_document(bad)


def test_build_rejects_overlong_axes_before_projection(monkeypatch):
    movie = _movie()
    movie.meta.axes_override = "Y" + "T" * 63 + "X"

    def unexpected_projection(*_args, **_kwargs):
        raise AssertionError("projection must not run for invalid source axes")

    monkeypatch.setattr(
        kymograph_module, "project_movie", unexpected_projection
    )
    with pytest.raises(ValueError, match="1 to 64"):
        build_document(
            movie,
            mode="line",
            line_yx=[(10.0, 4.0), (10.0, 20.0)],
        )


def test_required_qc_flags_cannot_be_suppressed_or_bypass_review_binding():
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
        marker_mode="comet",
    )
    assert [flag["code"] for flag in document["qc"]["flags"]] == [
        "no_calibration",
        "roi_requires_review",
        "unknown_growth_direction",
        "comet_marks_growth_only",
    ]

    tampered = copy.deepcopy(document)
    tampered["qc"]["flags"] = []
    assert document_identity(tampered) == document["kymograph_id"]

    with pytest.raises(ValueError, match="qc must exactly match"):
        validate_document(tampered)
    with pytest.raises(ValueError, match="qc must exactly match"):
        apply_review(tampered, _review(document))


def test_one_sampled_frame_is_flagged_as_having_no_time_axis():
    """A kymograph of one frame has no time axis, so it is not a kymograph."""
    line = dict(mode="line", line_yx=[(16, 2), (16, 20)], width_px=1)
    still = build_document(_movie(n_frames=1), **line)
    assert still["rois"][0]["sampling"]["shape"][0] == 1
    # The flag leads the list: without a time axis the remaining warnings
    # describe measurements that cannot be made at all.
    assert [flag["code"] for flag in still["qc"]["flags"]] == [
        "single_frame_no_time_axis",
        "no_calibration",
        "roi_requires_review",
        "unknown_growth_direction",
        "unknown_marker_mode",
    ]

    # Two rows is the smallest record that has a time axis, and it must not
    # inherit the warning.
    pair = build_document(_movie(n_frames=2), **line)
    assert pair["rois"][0]["sampling"]["shape"][0] == 2
    assert "single_frame_no_time_axis" not in [
        flag["code"] for flag in pair["qc"]["flags"]
    ]

    # The row count, not the movie length, is what decides: capping a longer
    # movie at one frame produces the same degenerate record.
    capped = build_document(_movie(n_frames=5), frame_cap=1, **line)
    assert "single_frame_no_time_axis" in [
        flag["code"] for flag in capped["qc"]["flags"]
    ]


def test_the_missing_time_axis_flag_cannot_be_stripped_from_a_record():
    document = build_document(
        _movie(n_frames=1), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1
    )
    tampered = copy.deepcopy(document)
    tampered["qc"]["flags"] = [
        flag
        for flag in tampered["qc"]["flags"]
        if flag["code"] != "single_frame_no_time_axis"
    ]
    # Identity covers the scientific content, not the derived flag list, so a
    # stripped record keeps its id and only the recomputation catches it.
    assert document_identity(tampered) == document["kymograph_id"]
    with pytest.raises(ValueError, match="qc must exactly match"):
        validate_document(tampered)


def test_a_one_frame_record_cannot_produce_a_rate():
    """The flag warns; the endpoint arithmetic is what makes a rate impossible.

    Both endpoints have to land on row 0 — the only row that exists — so the
    elapsed interval is zero and no slope can be divided out. The guard holds
    whether or not the QC flag is present.
    """
    document = build_document(
        _movie(n_frames=1), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1
    )
    # ``_review`` spans rows 0 to 2, which a one-row record cannot offer, so the
    # review is written here against the only row that exists.
    roi = document["rois"][0]
    frame = float(roi["sampling"]["frame_indices"][0])

    def endpoint(row: float, column: float) -> dict:
        return {
            "row": row,
            "column": column,
            "frame": frame,
            "distance_px": column * float(roi["step_px"]),
        }

    review = {
        "schema": "mtrack.kymograph.review.v1",
        "generated_at": "2026-07-28T00:00:00Z",
        "kymograph_id": document["kymograph_id"],
        "source_sha256": document["source"]["sha256"],
        "projection_sha256": document["projection"]["sha256"],
        "roi_intensity_digests": [
            {
                "roi_id": roi["id"],
                "intensity_sha256": roi["sampling"]["intensity_sha256"],
            }
        ],
        "roi_reviews": [
            {
                "roi_id": roi["id"],
                "review_status": "accepted",
                "growth_direction": "start_to_end",
                "direction_source": "reviewer",
            }
        ],
        "measurements": [
            {
                "id": "measurement-1",
                "roi_id": roi["id"],
                "source": "reviewer",
                "classification": "unclassified",
                "classification_note": "",
                "start": endpoint(0.0, 0.0),
                "end": endpoint(0.0, 2.0),
                "preview": {"rate_value": 999999.0, "rate_unit": "wrong"},
            }
        ],
        "authority": {"measurements": "python_recomputes_from_endpoints"},
    }
    with pytest.raises(ValueError, match="end must be later in time"):
        apply_review(document, review)

    # A row beyond the single sampled row is off the array, not a later time.
    review["measurements"][0]["end"]["row"] = 1.0
    with pytest.raises(ValueError, match="outside the kymograph"):
        apply_review(document, review)


def test_cli_warns_that_a_still_image_has_no_time_axis(tmp_path, capsys):
    still_path = tmp_path / "still.npy"
    np.save(still_path, _movie(n_frames=1).frames)
    output = tmp_path / "still-kymograph.json"
    code = cli.main(
        [
            "kymograph",
            str(still_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            "16,2;16,20",
            "--width-px",
            "1",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    # The record is still written; the user is told before opening it.
    printed = captured.out.strip().splitlines()
    # The automatic measurement leads, here saying why it found nothing.
    assert printed[0] == (
        "1 kymograph, no streak found: only 1 frame sampled; a streak needs 6."
    ), printed
    # An automatic measurement line reports automatic streaks and omits the raw status
    # code.
    assert printed[1] == "kymograph: 1 line sampled over 1 frame", printed
    assert printed[-1] == f"wrote {output}"
    assert "loaded as 1 frame" in captured.err
    assert "no time axis" in captured.err
    assert "single_frame_no_time_axis" in captured.err
    assert "--axes" in captured.err

    # Capping a longer movie names the cap instead of the file.
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, _movie(n_frames=5).frames)
    capped = tmp_path / "capped-kymograph.json"
    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            "16,2;16,20",
            "--width-px",
            "1",
            "--max-frames",
            "1",
            "--output",
            str(capped),
        ]
    )
    assert code == 0
    error = capsys.readouterr().err
    assert "--max-frames 1 sampled 1 of the 5 loaded frames" in error
    assert "Raise --max-frames to at least 2" in error


def test_cli_does_not_warn_about_time_when_frames_are_sampled(tmp_path, capsys):
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, _movie(n_frames=5).frames)
    output = tmp_path / "kymograph.json"
    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            "16,2;16,20",
            "--width-px",
            "1",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "single_frame_no_time_axis" not in json.dumps(
        read_document(output)["qc"]
    )


def test_document_enforces_per_roi_float_cell_limit(monkeypatch):
    document = build_document(
        _movie(), mode="line", line_yx=[(16, 2), (16, 20)], width_px=1
    )
    cells = int(np.prod(document["rois"][0]["sampling"]["shape"]))
    assert kymograph_module.MAX_FLOAT_CELLS_PER_ROI == 8_000_000
    monkeypatch.setattr(
        kymograph_module, "MAX_FLOAT_CELLS_PER_ROI", cells - 1
    )
    with pytest.raises(ValueError, match="exceeds"):
        validate_document(document)


def test_line_mode_supports_multiple_bounded_rois_and_frame_map():
    document = build_document(
        _movie(n_frames=7),
        mode="line",
        lines_yx=[
            [(10, 2), (10, 20)],
            [(16, 2), (16, 20)],
            [(22, 2), (22, 20)],
        ],
        frame_cap=4,
    )
    assert len(document["rois"]) == 3
    assert [roi["id"] for roi in document["rois"]] == [1, 2, 3]
    assert all(
        roi["sampling"]["frame_indices"] == [0, 1, 2, 3]
        for roi in document["rois"]
    )
    with pytest.raises(ValueError, match="at most 8"):
        build_document(
            _movie(),
            mode="line",
            lines_yx=[[(i + 1, 1), (i + 1, 3)] for i in range(9)],
        )


def test_track_mode_requires_ids_matches_source_and_records_selection():
    sha = "12" * 32
    movie = _movie(sha=sha)
    result = Result(
        source=movie.meta,
        calib=movie.calib,
        points=_points(),
    )
    # Without an id mtrack picks a track worth a kymograph; these tracks are
    # too short to qualify, and the refusal says so.
    with pytest.raises(ValueError, match="no track is long, straight and moving"):
        build_document(movie, mode="track", result=result)
    document = build_document(
        movie,
        mode="track",
        result=result,
        track_ids=[3],
        frame_cap=3,
        width_px=1,
        # A comet's motion is its growth direction, so only a comet track
        # proposes one from track motion.
        marker_mode="comet",
    )
    selection = document["params"]["roi_selection"]
    assert selection["track_ids"] == [3]
    assert selection["sample_all_frames"] is False
    assert document["rois"][0]["source_track_id"] == 3
    assert document["rois"][0]["growth_direction"] == "start_to_end"
    assert document["rois"][0]["direction_source"] == "track_motion"
    assert document["rois"][0]["vertices_yx"][-1][1] > document["rois"][0][
        "vertices_yx"
    ][0][1]
    tampered = copy.deepcopy(document)
    tampered["params"]["roi_selection"]["track_ids"] = [3, 4]
    with pytest.raises(ValueError, match="exactly match"):
        validate_document(tampered)

    mismatched = Result(
        source=SourceMeta(
            sha256="34" * 32,
            n_frames=movie.n_frames,
            height_px=movie.shape_yx[0],
            width_px=movie.shape_yx[1],
        ),
        calib=movie.calib,
        points=_points(),
    )
    with pytest.raises(ValueError, match="does not match"):
        build_document(
            movie, mode="track", result=mismatched, track_ids=[3]
        )


def test_auto_mode_records_actual_ridge_params_and_rejects_no_hit():
    image = np.zeros((64, 64), dtype=np.float32)
    image[32, 8:56] = 100.0
    image = ndi.gaussian_filter(image, 1.0)
    movie = Movie(np.repeat(image[None], 5, axis=0))
    document = build_document(
        movie,
        mode="auto",
        n_lines=1,
        auto_min_length_px=10,
        auto_min_size_px=3,
        auto_noise_floor_sd=0,
    )
    assert document["rois"][0]["source"] == "auto_ridge"
    assert document["rois"][0]["review_status"] == "proposed"
    ridge = document["params"]["roi_selection"]["ridge"]
    assert ridge["method"] == "sato"
    assert ridge["threshold_value"] >= 0
    assert ridge["min_length_px"] == 10
    with pytest.raises(ValueError, match="unknown growth direction"):
        build_document(
            movie,
            mode="auto",
            n_lines=1,
            growth_direction="start_to_end",
        )
    with pytest.raises(ValueError, match="found no ROI"):
        build_document(
            Movie(np.zeros((3, 32, 32), dtype=np.float32)),
            mode="auto",
            n_lines=1,
        )


def test_review_recomputes_partial_rate_and_ignores_preview():
    calib = Calibration(
        pixel_size_um=0.2,
        frame_interval_s=1.0,
        source="assumed",
        pixel_size_source="user",
        frame_interval_source="assumed",
    )
    document = build_document(
        _movie(calib=calib),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
        marker_mode="lattice",
    )
    reviewed = apply_review(
        document,
        _review(document),
        generated_at="2026-07-28T00:00:01Z",
    )
    measurement = reviewed["measurements"][0]
    assert measurement["source"] == "python"
    assert measurement["rate"] == {
        "value": pytest.approx(0.2),
        "unit": "µm/frame",
    }
    assert measurement["speed_um_min"] is None
    assert measurement["rate"]["value"] != 999999
    assert reviewed["summary"] == {
        "status": "measured",
        "n_rois": 1,
        "n_measurements": 1,
    }
    assert reviewed["qc"]["review_complete"] is True


@pytest.mark.parametrize(
    ("calibration", "expected_unit"),
    [
        (
            Calibration(
                pixel_size_um=0.2,
                frame_interval_s=2.0,
                source="user",
                pixel_size_source="user",
                frame_interval_source="user",
            ),
            "µm/min",
        ),
        (
            Calibration(
                pixel_size_um=0.2,
                frame_interval_s=1.0,
                source="assumed",
                pixel_size_source="user",
                frame_interval_source="assumed",
            ),
            "µm/frame",
        ),
        (
            Calibration(
                pixel_size_um=0.1,
                frame_interval_s=2.0,
                source="assumed",
                pixel_size_source="assumed",
                frame_interval_source="user",
            ),
            "px/min",
        ),
        (Calibration(), "px/frame"),
    ],
)
def test_authoritative_rate_uses_best_honest_axis_units(
    calibration, expected_unit
):
    document = build_document(
        _movie(calib=calibration),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    reviewed = apply_review(document, _review(document))
    assert reviewed["measurements"][0]["rate"]["unit"] == expected_unit


def test_review_checks_source_pixels_endpoints_and_classification():
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    review = _review(document)
    review["roi_intensity_digests"][0]["intensity_sha256"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="intensity digests"):
        apply_review(document, review)

    review = _review(document)
    review["measurements"][0]["end"]["frame"] = 999
    with pytest.raises(ValueError, match="does not match its kymograph row"):
        apply_review(document, review)

    pause = _review(document, classification="pause")
    with pytest.raises(ValueError, match="classification_note"):
        apply_review(document, pause)
    pause["measurements"][0]["classification_note"] = "abs(slope) <= 0.1 px/frame"
    assert apply_review(document, pause)["measurements"][0][
        "classification_note"
    ].startswith("abs")

    contradictory = _review(document, classification="growth")
    contradictory["roi_reviews"][0]["growth_direction"] = "end_to_start"
    with pytest.raises(ValueError, match="contradicts the endpoint direction"):
        apply_review(document, contradictory)
    contradictory = _review(document, classification="shrink")
    with pytest.raises(ValueError, match="contradicts the endpoint direction"):
        apply_review(document, contradictory)

    comet = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="comet",
    )
    with pytest.raises(
        ValueError, match="supports growth or unclassified segments"
    ):
        apply_review(
            comet,
            _review(
                comet,
                classification="pause",
                classification_note="slope threshold",
            ),
        )


def test_unknown_marker_and_direction_force_unclassified():
    document = build_document(
        _movie(), mode="line", line_yx=[(16, 2), (16, 20)]
    )
    with pytest.raises(ValueError, match="unknown marker mode"):
        apply_review(document, _review(document, classification="growth"))
    review = _review(document, classification="unclassified")
    review["roi_reviews"][0]["growth_direction"] = "unknown"
    review["roi_reviews"][0]["direction_source"] = "unknown"
    reviewed = apply_review(document, review)
    assert reviewed["measurements"][0]["classification"] == "unclassified"
    assert reviewed["measurements"][0]["growth_axis_rate"] is None


def test_write_read_and_authoritative_csv(tmp_path):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    reviewed = apply_review(document, _review(document))
    record_path = tmp_path / "record.json"
    write_document(reviewed, record_path)
    assert read_document(record_path) == reviewed
    with pytest.raises(FileExistsError):
        write_document(reviewed, record_path)
    write_document(reviewed, record_path, overwrite=True)

    csv_path = write_measurements_csv(reviewed, tmp_path / "rates.csv")
    text = csv_path.read_text()
    assert "rate_value,rate_unit" in text
    assert "measurement-1" in text
    assert "px/frame" in text


def test_measurement_csv_rejects_a_row_field_not_declared_by_its_header():
    """A future row field must update the published CSV schema, not vanish."""
    with pytest.raises(ValueError, match="unexpected=.*new_measurement"):
        kymograph_module._csv_record(
            ["measurement_id"],
            {"measurement_id": "one", "new_measurement": "must not disappear"},
        )


def test_measurement_csv_neutralizes_reviewer_spreadsheet_formulas(tmp_path):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    reviewer_text = (
        "=1+1",
        "+1",
        "-1",
        "@SUM(A1:A2)",
        "\t=1",
        "\r=1",
        "comma,value",
        'double"quote',
        "line\nbreak",
        "carriage\rreturn",
        "both\r\nlines",
    )
    for index, text in enumerate(reviewer_text):
        review = _review(document, classification_note=text)
        review["measurements"][0]["id"] = text
        reviewed = apply_review(document, review)
        assert reviewed["measurements"][0]["id"] == text
        assert reviewed["measurements"][0]["classification_note"] == text

        csv_path = write_measurements_csv(
            reviewed, tmp_path / f"formula-safe-{index}.csv"
        )
        expected = "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text
        encoded = expected.replace('"', '""')
        if any(marker in expected for marker in (",", '"', "\r", "\n")):
            encoded = '"' + encoded + '"'
        raw = csv_path.read_bytes()
        # Both reviewer-controlled fields carry the same RFC 4180 encoding.
        assert raw.count(encoded.encode("utf-8")) == 2, (text, raw)
        # Physical records stay LF-terminated even when a quoted field contains
        # CR, LF, or CRLF; this is byte-stable on Python 3.10 and 3.12.
        assert raw.endswith(b"\n") and not raw.endswith(b"\r\n")
        with csv_path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(list(handle)[3:]))  # past the calibration lines
        assert len(rows) == 1
        assert rows[0]["measurement_id"] == expected
        assert rows[0]["classification_note"] == expected


def test_authoritative_csv_maps_fractional_loaded_to_source_frames(tmp_path):
    movie_path = tmp_path / "ranged.npy"
    np.save(movie_path, _movie(n_frames=8).frames)
    movie = load_movie(
        movie_path,
        axes="TYX",
        frame_range=(2, 7, 2),
        pixel_size_um=0.1,
        frame_interval_s=2.0,
    )
    document = build_document(
        movie,
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    review = _review(document)
    review["measurements"][0]["start"].update(
        row=0.5, frame=0.5
    )
    review["measurements"][0]["end"].update(
        row=1.5, frame=1.5
    )
    reviewed = apply_review(document, review)
    csv_path = write_measurements_csv(
        reviewed, tmp_path / "source-frames.csv"
    )
    with csv_path.open(newline="", encoding="utf-8") as handle:
        row = next(csv.DictReader(list(handle)[3:]))  # past the calibration lines
    assert float(row["start_frame"]) == pytest.approx(0.5)
    assert float(row["start_source_frame"]) == pytest.approx(3.0)
    assert float(row["end_frame"]) == pytest.approx(1.5)
    assert float(row["end_source_frame"]) == pytest.approx(5.0)


def test_cli_multiple_lines_collision_and_exact_output(tmp_path, capsys):
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, _movie().frames)
    output = tmp_path / "kymograph.json"
    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            "10,2;10,20",
            "--line-yx",
            "16,2;16,20",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out.strip().splitlines()
    # The automatic measurement comes first, then what was sampled and the
    # next step, then what was written.
    assert printed[0].startswith(("1 kymograph, ", "2 kymographs, ")), printed
    assert printed[1].startswith("kymograph: "), printed
    assert printed[-1] == f"wrote {output}"
    written = read_document(output)
    assert len(written["rois"]) == 2
    assert all(roi["review_status"] == "proposed" for roi in written["rois"])
    assert written["qc"]["review_complete"] is False

    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            "10,2;10,20",
            "--output",
            str(output),
        ]
    )
    assert code == 2
    assert "Pass --overwrite" in capsys.readouterr().err


def test_cli_kymograph_applies_and_records_stack_interpretation(tmp_path, capsys):
    movie_path = tmp_path / "volume.npy"
    volume = np.empty((3, 2, 8, 10), dtype=np.float32)
    volume[:, 0] = 1.0
    volume[:, 1] = 7.0
    np.save(movie_path, volume)
    output = tmp_path / "slice-kymograph.json"

    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--line-yx",
            "4,2;4,7",
            "--z",
            "1",
            "--axes",
            "tzyx",
            "--width-px",
            "1",
            "--interpolation",
            "nearest",
            "--output",
            str(output),
        ]
    )

    assert code == 0
    printed = capsys.readouterr().out.strip().splitlines()
    # The automatic measurement comes first, then what was sampled and the
    # next step, then what was written.
    assert printed[0].startswith(("1 kymograph, ", "2 kymographs, ")), printed
    assert printed[1].startswith("kymograph: "), printed
    assert printed[-1] == f"wrote {output}"
    document = read_document(output)
    assert document["source"]["z_reduction"] == 1
    assert document["source"]["axes_override"] == "TZYX"
    sampling = document["rois"][0]["sampling"]
    values = np.frombuffer(
        base64.b64decode(sampling["data_base64"]), dtype="<f4"
    ).reshape(sampling["shape"])
    np.testing.assert_array_equal(values, np.full(values.shape, 7.0))


def test_cli_line_keeps_provenance_from_a_calibration_only_result(tmp_path):
    movie_path = tmp_path / "movie.ome.tif"
    tifffile.imwrite(movie_path, _movie().frames, ome=True, metadata={
        "axes": "TYX", "PhysicalSizeX": 0.2, "PhysicalSizeY": 0.2,
    })
    selection = (0, 5, 2)
    loaded = load_movie(movie_path, frame_range=selection, frame_interval_s=1.5)
    result_path = tmp_path / "result.json"
    write_result(Result(source=loaded.meta, calib=loaded.calib, params={"load": {
        "frame_range": selection, "source_n_frames": 5, "source_frame_indices": [0, 2, 4],
    }}), result_path)
    output = tmp_path / "line.json"

    assert cli.main([
        "kymograph", str(movie_path), "--mode", "line", "--line-yx", "10,2;10,20",
        "--calibration-result", str(result_path), "--pixel-size-um", "0.2",
        "--frame-interval-s", "1.5", "--output", str(output),
    ]) == 0

    source = read_document(output)["source"]
    assert source["pixel_size_um"] == 0.2
    assert source["frame_interval_s"] == 1.5
    assert source["pixel_size_calibration_source"] == "metadata"
    assert source["frame_interval_calibration_source"] == "user"
    assert source["calibration_source"] == "user"


def test_cli_line_parser_is_argument_safe(tmp_path, capsys):
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, _movie().frames)
    marker = tmp_path / "must-not-exist"
    code = cli.main(
        [
            "kymograph",
            str(movie_path),
            "--mode",
            "line",
            "--axes",
            "TYX",
            "--line-yx",
            f"1,1;$({marker}),2",
            "--output",
            str(tmp_path / "out.json"),
        ]
    )
    assert code == 2
    assert not marker.exists()
    assert "--line-yx vertex" in capsys.readouterr().err


def test_kymograph_cli_reports_json_resource_limits_without_traceback(
    tmp_path, monkeypatch, capsys
):
    from mtrack import io as io_module

    record = tmp_path / "record.json"
    record.write_text('{"padding":"' + "x" * 64 + '"}', encoding="utf-8")
    review = tmp_path / "review.json"
    review.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(io_module, "_MAX_JSON_BYTES", 32)

    code = cli.main(
        [
            "kymograph-apply-review",
            str(record),
            str(review),
            "--output",
            str(tmp_path / "out.json"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "32-byte input limit" in captured.err
    assert "Traceback" not in captured.err


def test_cli_apply_review_writes_authoritative_record_and_csv(tmp_path, capsys):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        marker_mode="lattice",
    )
    record = write_document(document, tmp_path / "source.json")
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(_review(document)), encoding="utf-8")
    output = tmp_path / "reviewed.json"
    csv_path = tmp_path / "rates.csv"
    code = cli.main(
        [
            "kymograph-apply-review",
            str(record),
            str(review_path),
            "--output",
            str(output),
            "--csv",
            str(csv_path),
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out.splitlines()
    auto_csv = tmp_path / "rates.auto_segments.csv"
    assert printed == [f"wrote {output}", f"wrote {csv_path}", f"wrote {auto_csv}"]
    reviewed = read_document(output)
    assert reviewed["measurements"][0]["source"] == "python"
    assert "measurement-1" in csv_path.read_text()
    assert auto_csv.read_text(encoding="utf-8").startswith(
        "kymograph_id,source_sha256,segment_id,"
    )


def test_projection_bytes_are_bound_to_the_document_identity():
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    swapped = _swap_in_a_different_valid_projection(document)

    assert document_identity(swapped) != document["kymograph_id"]


def test_review_from_the_original_projection_cannot_apply_after_a_projection_swap():
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
        marker_mode="lattice",
    )
    review = _review(document)
    swapped = _swap_in_a_different_valid_projection(document)
    swapped["kymograph_id"] = document_identity(swapped)

    with pytest.raises(ValueError, match="different kymograph"):
        apply_review(swapped, review)


@pytest.mark.parametrize(
    ("path", "value"),
    (
        (("source", "n_frames"), "5"),
        (("params", "width_px"), True),
        (("rois", 0, "step_px"), "1.0"),
    ),
)
def test_document_rejects_non_number_json_values_in_numeric_fields(path, value):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    document["kymograph_id"] = document_identity(document)

    with pytest.raises(ValueError, match="number|integer"):
        validate_document(document)


@pytest.mark.parametrize(
    ("endpoint_field", "value"),
    (("row", "0.0"), ("column", False)),
)
def test_review_rejects_non_number_json_values_in_numeric_fields(
    endpoint_field, value
):
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
        marker_mode="lattice",
    )
    review = _review(document)
    review["measurements"][0]["start"][endpoint_field] = value

    with pytest.raises(ValueError, match="number"):
        apply_review(document, review)


def test_manual_roi_rejects_track_motion_direction_provenance():
    document = build_document(
        _movie(),
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
        growth_direction="start_to_end",
    )
    document["rois"][0]["direction_source"] = "track_motion"
    document["kymograph_id"] = document_identity(document)

    with pytest.raises(ValueError, match="track_motion|track-derived"):
        validate_document(document)


def test_ranged_movie_records_original_source_frame_mapping(tmp_path):
    movie_path = tmp_path / "ranged.npy"
    np.save(movie_path, _movie(n_frames=8).frames)
    movie = load_movie(
        movie_path,
        axes="TYX",
        frame_range=(2, 7, 2),
        pixel_size_um=0.1,
        frame_interval_s=2.0,
    )

    document = build_document(
        movie,
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    source = document["source"]
    sampling = document["rois"][0]["sampling"]

    assert source["n_frames"] == 3
    assert source["source_n_frames"] == 8
    assert source["source_frame_indices"] == [2, 4, 6]
    assert source["raw_axes"] is None
    assert source["effective_axes"] == "TYX"
    assert source["axis_interpretation_source"] == "user"
    assert sampling["frame_indices"] == [0, 1, 2]
    assert [
        source["source_frame_indices"][row]
        for row in sampling["frame_indices"]
    ] == [2, 4, 6]
    assert document["rois"][0]["axes"]["time"]["values"] == [0.0, 4.0, 8.0]


def test_kymograph_requires_explicit_imagej_time_axis_and_preserves_it(tmp_path):
    import tifffile

    path = tmp_path / "imagej-slices.tif"
    frames = _movie(n_frames=4).frames.astype(np.float32)
    tifffile.imwrite(
        path,
        frames,
        imagej=True,
        metadata={"axes": "ZYX", "slices": 4, "unit": "um"},
    )
    with pytest.raises(ValueError, match="ambiguous ImageJ axis interpretation"):
        load_movie(path)
    movie = load_movie(path, axes="TYX")
    assert movie.meta.raw_axes == "ZYX"
    assert movie.meta.effective_axes == "TYX"
    assert movie.meta.axis_interpretation_source == "user"

    document = build_document(
        movie,
        mode="line",
        line_yx=[(16, 2), (16, 20)],
        width_px=1,
    )
    source = document["source"]
    assert source["raw_axes"] == "ZYX"
    assert source["effective_axes"] == "TYX"
    assert source["axis_interpretation_source"] == "user"
    validate_document(document)

    missing = copy.deepcopy(document)
    missing["source"].pop("raw_axes")
    missing["kymograph_id"] = document_identity(missing)
    with pytest.raises(ValueError, match="source fields"):
        validate_document(missing)


def test_track_mode_rejects_same_file_result_from_a_different_channel():
    sha = "12" * 32
    movie = _movie(sha=sha)
    movie.meta.channel = 1
    result_source = copy.copy(movie.meta)
    result_source.channel = 0
    result = Result(
        source=result_source,
        calib=movie.calib,
        points=_points(),
    )

    with pytest.raises(ValueError, match="channel"):
        build_document(movie, mode="track", result=result, track_ids=[3])


def test_track_mode_binds_z_reduction_and_axes_override(tmp_path):
    movie_path = tmp_path / "volume.npy"
    volume = np.zeros((4, 4, 32, 40), dtype=np.float32)
    for frame in range(4):
        volume[frame, :, 16, 8 + 2 * frame] = np.arange(1, 5)
    np.save(movie_path, volume)

    maximum = load_movie(movie_path, axes="TZYX", z="max")
    result = Result(
        source=copy.copy(maximum.meta),
        calib=maximum.calib,
        params={
            "load": {
                "z_reduction": "max",
                "axes_override": "TZYX",
            }
        },
        points=_points(),
    )
    document = build_document(
        maximum, mode="track", result=result, track_ids=[3], width_px=1
    )
    assert document["source"]["z_reduction"] == "max"
    assert document["source"]["axes_override"] == "TZYX"
    validate_document(document)

    middle = load_movie(movie_path, axes="TZYX", z="middle")
    with pytest.raises(ValueError, match="Z reduction"):
        build_document(
            middle, mode="track", result=result, track_ids=[3], width_px=1
        )

    axes_swapped = load_movie(movie_path, axes="ZTYX", z="max")
    with pytest.raises(ValueError, match="axes override"):
        build_document(
            axes_swapped,
            mode="track",
            result=result,
            track_ids=[3],
            width_px=1,
        )


def test_track_mode_rejects_lowercase_axes_in_mapping_result(tmp_path):
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, _movie().frames)
    movie = load_movie(movie_path, axes="TYX", z="max")
    result_path = write_result(
        Result(
            source=copy.copy(movie.meta),
            calib=movie.calib,
            points=_points(),
            detections_present=False,
        ),
        tmp_path / "result.json",
    )
    result_mapping = json.loads(result_path.read_text())
    result_mapping.pop("result_id")
    result_mapping["source"]["axes_override"] = "tyx"

    with pytest.raises(ValueError, match="uppercase ASCII axis letters"):
        build_document(
            movie,
            mode="track",
            result=result_mapping,
            track_ids=[3],
            width_px=1,
        )


def test_track_mode_accepts_credible_subset_result_and_records_its_own_frame_map(
    tmp_path,
):
    movie_path = tmp_path / "strided.npy"
    np.save(movie_path, _movie(n_frames=8).frames)
    movie = load_movie(movie_path, axes="TYX", frame_range=(0, 7, 2))
    other_range = load_movie(movie_path, axes="TYX", frame_range=(1, 8, 2))
    result = Result(
        source=other_range.meta,
        calib=other_range.calib,
        params={"load": {"frame_range": [1, 8, 2]}},
        points=_points(),
    )

    document = build_document(
        movie, mode="track", result=result, track_ids=[3]
    )

    assert result.params["load"]["frame_range"] == [1, 8, 2]
    assert (
        document["params"]["roi_selection"]["source_result_id"]
        == result_identity(result)
    )
    assert document["source"]["source_n_frames"] == 8
    assert document["source"]["source_frame_indices"] == [0, 2, 4, 6]
    assert document["rois"][0]["sampling"]["frame_indices"] == [0, 1, 2, 3]


def test_serialized_nested_slice_result_retains_exact_source_map(tmp_path):
    movie_path = tmp_path / "nested.npy"
    np.save(movie_path, _movie(n_frames=8).frames)
    first_view = load_movie(movie_path, axes="TYX", frame_range=(1, 8, 2))
    result = cli.track(
        first_view,
        frame_range=(1, 4, 2),
        background="none",
        auto_params=False,
        sigma_px=1.0,
        threshold_snr=1e9,
        min_separation_px=1.0,
        edge_margin_px=0.0,
        min_track_length_frames=1,
        run_dynamics=False,
        run_qc=False,
    )
    result.points = pd.DataFrame(
        {
            "track_id": [3, 3],
            "frame": [0, 1],
            "y_px": [16.0, 16.0],
            "x_px": [8.0, 14.0],
            "det_id": [0, 1],
            "gap": [False, False],
        }
    )
    # This test replaces the tracker output with one hand-authored trajectory;
    # discard nested tables that still describe the replaced track IDs.
    result.track_stats = Result().track_stats
    result.segments = Result().segments
    assert result.params["load"]["source_n_frames"] == 8
    assert result.params["load"]["source_frame_indices"] == [3, 7]
    result_path = tmp_path / "nested.result.json"
    write_result(result, result_path)

    matching_view = load_movie(movie_path, axes="TYX", frame_range=(3, 8, 4))
    document = build_document(
        matching_view,
        mode="track",
        result=result_path,
        track_ids=[3],
        width_px=1,
    )
    assert document["source"]["source_n_frames"] == 8
    assert document["source"]["source_frame_indices"] == [3, 7]


def test_track_mode_rejects_tracks_from_drift_corrected_frames():
    movie = _movie()
    result = Result(
        source=movie.meta,
        calib=movie.calib,
        params={"preprocess": {"drift": {"applied": True}}},
        points=_points(),
    )

    with pytest.raises(ValueError, match="drift"):
        build_document(movie, mode="track", result=result, track_ids=[3])

    result.params["preprocess"]["drift"]["applied"] = False
    document = build_document(
        movie, mode="track", result=result, track_ids=[3]
    )
    assert document["params"]["roi_selection"]["source_result_id"]


def test_kymograph_rejects_a_preprocessed_movie_as_loaded_source_pixels():
    processed, _ = subtract_background(
        _movie(), method="gaussian", radius_px=3
    )

    assert processed.meta.__dict__["_image_stage"] == "analysis_preprocessed"
    with pytest.raises(ValueError, match="preprocessed|loaded"):
        build_document(
            processed,
            mode="line",
            line_yx=[(16, 2), (16, 20)],
            width_px=1,
        )


# The kymograph lead. connector/scripts/regression-tests.mjs pins the same
# strings for kymographAutoLines and compares it with this function, so the
# CLI and the connector print one sentence pair for one record.
_MEASURED_SUFFIX = " Measured automatically by mtrack; not yet reviewed."


def _auto_lead_record(
    *,
    n_kymos=8,
    n_segments=33,
    median=17.2,
    q1=15.8,
    q3=22.7,
    unit="µm/min",
    classification="growth",
    n_pairs=3,
    kymograph=21.3,
    tracker=21.7,
    difference=-0.4,
    tracked=3,
    reasons=(),
):
    rois = [
        {
            "roi_id": index + 1,
            "status": "measured",
            "reason": reasons[index] if index < len(reasons) else None,
            "cross_check": {"track_id": index} if index < tracked else None,
        }
        for index in range(n_kymos)
    ]
    paired = n_pairs > 0
    return {
        "rois": [{} for _ in range(n_kymos)],
        "auto_measurements": {
            "rois": rois,
            "pooled": {
                "n_segments": n_segments,
                "median": median,
                "q1": q1,
                "q3": q3,
                "unit": unit,
                "classification": classification,
                "cross_check": {
                    "n_pairs": n_pairs,
                    "median_kymograph": kymograph if paired else None,
                    "median_tracker": tracker if paired else None,
                    "median_difference": difference if paired else None,
                },
            },
        },
    }


def test_kymograph_lead_compares_the_two_methods_on_the_same_comets():
    lead = cli._kymograph_auto_lead(_auto_lead_record())
    pair = (
        "8 kymographs, 33 streaks measured, median 17.2 µm/min (IQR 15.8–22.7). "
        "On the 3 comets measured both ways, kymograph and tracking differ by a "
        "median of -0.4 µm/min (medians 21.3 against 21.7)."
    )
    assert lead == pair + _MEASURED_SUFFIX
    # Dense: the two sentences stay within 45 words with two-digit counts.
    assert len(pair.split()) <= 45
    assert "tracking gives" not in lead


def test_kymograph_lead_for_one_pair_and_for_no_pair():
    one = cli._kymograph_auto_lead(
        _auto_lead_record(
            n_kymos=1, n_segments=5, median=14.56, q1=14.36, q3=14.76,
            n_pairs=1, kymograph=14.15, tracker=13.75, difference=0.4, tracked=1,
        )
    )
    # Under three pairs: no difference is printed.
    assert one == (
        "1 kymograph, 5 streaks measured, median 14.6 µm/min (IQR 14.4–14.8). "
        "Too few comets measured both ways to compare." + _MEASURED_SUFFIX
    )
    two = cli._kymograph_auto_lead(
        _auto_lead_record(n_pairs=2, kymograph=21.7, tracker=21.7, difference=-0.04)
    )
    assert "Too few comets measured both ways to compare." in two
    assert "differ" not in two and "21.7" not in two
    none = cli._kymograph_auto_lead(_auto_lead_record(n_pairs=0, tracked=2))
    assert none == (
        "8 kymographs, 33 streaks measured, median 17.2 µm/min (IQR 15.8–22.7). "
        "Too few comets measured both ways to compare."
        + _MEASURED_SUFFIX
    )
    single = cli._kymograph_auto_lead(_auto_lead_record(n_pairs=0, tracked=1))
    assert "Too few comets measured both ways to compare." in single
    untracked = cli._kymograph_auto_lead(_auto_lead_record(n_pairs=0, tracked=0))
    assert untracked == (
        "8 kymographs, 33 streaks measured, median 17.2 µm/min (IQR 15.8–22.7)."
        + _MEASURED_SUFFIX
    )


def test_kymograph_lead_rounds_and_signs_as_the_connector_does():
    # toFixed(1) rounds an exact binary tie up; Python's format rounds it to even.
    ties = cli._kymograph_auto_lead(
        _auto_lead_record(
            n_kymos=1, n_segments=5, median=0.25, q1=0.25, q3=0.75,
            unit="µm/min", classification="unclassified", n_pairs=0, tracked=0,
        )
    )
    assert ties == "1 kymograph, 5 streaks measured, median 0.3 µm/min (IQR 0.3–0.8)." + _MEASURED_SUFFIX
    zero = cli._kymograph_auto_lead(
        _auto_lead_record(n_pairs=3, kymograph=21.7, tracker=21.7, difference=-0.04)
    )
    assert "differ by a median of 0.0 µm/min (medians 21.7 against 21.7)." in zero
    empty = cli._kymograph_auto_lead(
        _auto_lead_record(n_kymos=2, n_segments=0, reasons=(None, "only 1 frame sampled"))
    )
    assert empty == "2 kymographs, no streak found: only 1 frame sampled."


def test_kymograph_lead_gives_per_frame_speeds_three_figures():
    # Uncalibrated speeds are small: 0.06778 px/frame printed as "0.1" hid
    # a 2-fold spread. Three significant figures, as the page prints them.
    median = cli._kymograph_auto_lead(
        _auto_lead_record(
            n_kymos=1, n_segments=5, median=0.25, q1=0.0612, q3=0.75, unit="px/frame",
            n_pairs=3, kymograph=0.0612, tracker=0.0598, difference=0.00142, tracked=1,
        )
    )
    assert median.startswith("1 kymograph, 5 streaks measured, median 0.250 px/frame (IQR 0.0612–0.750). ")
    assert "differ by a median of +0.00142 px/frame (medians 0.0612 against 0.0598)." in median
    few = cli._kymograph_auto_lead(
        _few_streaks(_auto_lead_record(n_kymos=1, unit="px/frame", n_pairs=0, tracked=0), [0.06778])
    )
    assert few.startswith("1 kymograph, 1 streak measured, 0.0678 px/frame. Too few for a rate.")


def _few_streaks(record, speeds):
    """The record with one measured line holding these streak speeds."""
    auto = record["auto_measurements"]
    auto["rois"][0]["n_segments"] = len(speeds)
    auto["segments"] = [
        {"roi_id": 1, "status": "auto", "quality": {"passes": True}, "rate": {"value": v}}
        for v in speeds
    ] + [{"roi_id": 1, "status": "auto", "quality": {"passes": False}, "rate": {"value": 99.0}}]
    auto["pooled"]["n_segments"] = len(speeds)
    return record


def test_kymograph_lead_gives_no_median_below_five_streaks():
    # A median of 1 to 4 streaks moved 60% when a line moved 3 µm; comets in one
    # cell differ too much (docs/VALIDATION.md). Four streaks: their range, no median.
    base = dict(n_kymos=1, median=14.6, q1=12.2, q3=17.0, n_pairs=0, tracked=0)
    four = cli._kymograph_auto_lead(
        _few_streaks(_auto_lead_record(n_segments=4, **base), [19.7, 11.04, 14.5, 12.2])
    )
    assert four == "1 kymograph, 4 streaks measured, 11.0–19.7 µm/min. Too few for a rate." + _MEASURED_SUFFIX
    assert "median" not in four
    three = cli._kymograph_auto_lead(
        _few_streaks(_auto_lead_record(n_segments=3, **base), [14.5, 11.0, 12.2])
    )
    assert three.startswith("1 kymograph, 3 streaks measured, 11.0, 12.2 and 14.5 µm/min. Too few for a rate.")
    one = cli._kymograph_auto_lead(_few_streaks(_auto_lead_record(n_segments=1, **base), [19.7]))
    assert one.startswith("1 kymograph, 1 streak measured, 19.7 µm/min. Too few for a rate.")
    # Five streaks: the median and IQR, exactly as before.
    five = cli._kymograph_auto_lead(
        _few_streaks(_auto_lead_record(n_segments=5, **base), [19.7, 11.0, 14.5, 12.2, 17.0])
    )
    assert five == "1 kymograph, 5 streaks measured, median 14.6 µm/min (IQR 12.2–17.0)." + _MEASURED_SUFFIX
    assert cli.KYMOGRAPH_MIN_STREAKS_FOR_RATE == 5


def test_auto_segments_csv_sits_beside_the_measurements_csv():
    assert cli._auto_segments_csv_path("/data/rates.csv") == "/data/rates.auto_segments.csv"
    assert cli._auto_segments_csv_path("a.b.CSV") == "a.b.auto_segments.csv"
    assert cli._auto_segments_csv_path("rates") == "rates.auto_segments.csv"


def test_track_mode_without_an_id_picks_a_long_straight_moving_track():
    rng = np.random.default_rng(3)
    rows = []
    # Track 1 moves 40 px in a straight line; track 2 is a still dot with more points.
    for f in range(20):
        rows.append({"track_id": 1, "frame": f, "y_px": 32.0, "x_px": 10.0 + 2 * f,
                     "det_id": -1, "gap": False})
    for f in range(30):
        rows.append({"track_id": 2, "frame": f, "y_px": 10.0 + rng.normal(0, 0.2),
                     "x_px": 10.0 + rng.normal(0, 0.2), "det_id": -1, "gap": False})
    movie = _movie(n_frames=30, height=64, width=64, sha="34" * 32)
    result = Result(source=movie.meta, calib=movie.calib, points=pd.DataFrame(rows))
    document = build_document(movie, mode="track", result=result, marker_mode="comet")
    assert document["params"]["roi_selection"]["track_ids"] == [1]
    choice = document["auto_measurements"]["track_choice"]
    assert choice["track_id"] == 1
    assert all(alt["track_id"] != 2 for alt in choice["alternatives"])
    line = document["auto_measurements"]["lines"][0]
    assert line["letter"] == "A" and line["method"] == "track"


def test_a_kymograph_of_merged_planes_says_its_speeds_are_in_plane(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from _zstack import comet_stack, write_ome

    from mtrack.io import load_movie
    from mtrack.kymograph import PLANES_MERGED_SENTENCE, build_document, validate_document

    stack, _ = comet_stack(n_t=8, n_z=3, size=40, n_comets=3, seed=5,
                           z_centre_plane=1, z_spread_planes=0.4)
    path = tmp_path / "stack.ome.tif"
    write_ome(path, stack)
    line = [[20.0, 4.0], [20.0, 35.0]]
    merged = build_document(load_movie(path), mode="line", line_yx=line, marker_mode="comet",
                            auto_measure_streaks=False)
    codes = [flag["code"] for flag in merged["qc"]["flags"]]
    assert "planes_merged" in codes
    assert PLANES_MERGED_SENTENCE == "Planes were merged: streaks are in-plane speeds."
    assert len(PLANES_MERGED_SENTENCE.split()) <= 12
    validate_document(merged)
    one = build_document(load_movie(path, z=1), mode="line", line_yx=line, marker_mode="comet",
                         auto_measure_streaks=False)
    assert "planes_merged" not in [flag["code"] for flag in one["qc"]["flags"]]
    validate_document(one)


def test_more_streaks_than_a_record_keeps_are_counted_as_over_400():
    from mtrack import kymo_auto as ka

    rng = np.random.default_rng(82)
    n = 405
    x = np.arange(40 + 20 * n, dtype=float)
    image = 100 + rng.normal(0, 0.15, (24, x.size))
    for f in range(24):
        for k in range(n):
            image[f] += 100 * np.exp(-0.5 * ((x - (10.0 + 20 * k + f)) / 1.0) ** 2)
    segments, info = ka.measure_streaks(image, params=ka.DEFAULT_PARAMS)
    assert len(segments) == ka.MAX_SEGMENTS
    assert info["n_traced"] == n
    assert info["reason"] == "over 400 streaks traced; the 400 strongest were kept"


def test_the_over_400_note_stays_when_every_candidate_fails():
    from dataclasses import replace

    from mtrack import kymo_auto as ka

    rng = np.random.default_rng(82)
    n = 405
    x = np.arange(40 + 20 * n, dtype=float)
    image = 100 + rng.normal(0, 0.15, (24, x.size))
    for f in range(24):
        for k in range(n):
            image[f] += 100 * np.exp(-0.5 * ((x - (10.0 + 20 * k + f)) / 1.0) ** 2)
    strict = replace(ka.DEFAULT_PARAMS, min_displacement_px=100)
    segments, info = ka.measure_streaks(image, params=strict)
    assert not any(s.passes for s in segments)
    assert info["reason"].startswith("none of 400 candidate streaks passed")
    assert info["reason"].endswith("over 400 streaks traced; the 400 strongest were kept")


def test_a_kymograph_from_a_run_takes_its_marker_and_says_planes_were_merged(tmp_path):
    from mtrack.kymograph import PLANES_MERGED_SENTENCE, build_document

    rng = np.random.default_rng(633)
    y, x = np.mgrid[:36, :72]
    t = np.arange(20)[:, None, None]
    stack = 100 + rng.normal(0, 0.2, (20, 2, 36, 72))
    stack[:, 1] += 110 * np.exp(-((y - 18) ** 2 + (x - 18 - t) ** 2) / 2.4)
    path = tmp_path / "projection.npy"
    np.save(path, stack.astype(np.float32))
    merged = load_movie(path, axes="TZYX", pixel_size_um=0.1, frame_interval_s=1)
    result = cli.track(merged, comet_mode=True, auto_params=False, sigma_px=1.2,
                       threshold_snr=7, background="none", _settings_search=False)
    result_path = str(write_result(result, tmp_path / "run.json"))
    doc = build_document(merged, mode="line", line_yx=[[18, 5], [18, 65]], width_px=1,
                         result=result_path)
    assert doc["observation"]["marker_mode"] == "comet"
    assert PLANES_MERGED_SENTENCE in cli._kymograph_status(doc, None).splitlines()


def test_a_streak_from_a_comet_crossing_the_line_is_left_out():
    from types import SimpleNamespace

    from mtrack.kymograph import _crossing_reason, _crossing_tracks, left_out_group

    roi = {"coords_yx": [[20.0, float(x)] for x in range(100)], "step_px": 1.0}
    rows = []
    for f in range(40):
        # Track 1 runs along the line; track 2 crosses it at a shallow angle.
        rows.append({"track_id": 1, "frame": f, "y_px": 20.0, "x_px": 10.0 + f, "gap": False})
        rows.append({"track_id": 2, "frame": f, "y_px": 12.0 + 0.4 * f, "x_px": 40.0 + f,
                     "gap": False})
    projected = _crossing_tracks(roi, pd.DataFrame(rows))
    frames = np.arange(40, dtype=float)
    along = SimpleNamespace(rows=np.arange(5, 20), columns=10.0 + np.arange(5, 20))
    crossing = SimpleNamespace(rows=np.arange(16, 24), columns=40.0 + np.arange(16, 24))
    assert _crossing_reason(along, frames, 1.0, projected) is None
    why = _crossing_reason(crossing, frames, 1.0, projected)
    assert why == ("crosses the line: tracked comet 2 moved 2.8 px across it "
                   "and 7.0 px along it during the streak")
    assert left_out_group(why) == ("crosses", "crosses the line")
    # No tracking result: nothing is left out.
    assert _crossing_reason(crossing, frames, 1.0, None) is None


def test_the_crossing_rule_judges_a_comet_by_its_motion_during_the_streak_only():
    from types import SimpleNamespace

    from mtrack.kymograph import _crossing_reason, _crossing_tracks

    roi = {"coords_yx": [[20.0, float(x)] for x in range(12, 25)], "step_px": 1.0}
    frames = np.arange(40, dtype=float)
    # Runs along the line, then turns away after it: the streak stays.
    turn = pd.DataFrame(dict(track_id=1, frame=frames, x_px=10 + frames,
                             y_px=20 + np.maximum(0, frames - 16) * 1.2))
    streak = SimpleNamespace(rows=np.arange(3, 14), columns=1.0 + np.arange(11))
    assert _crossing_reason(streak, frames, 1.0, _crossing_tracks(roi, turn)) is None

    def crossing(vy):
        points = pd.DataFrame(dict(track_id=2, frame=frames, x_px=10 + 1.15 * frames,
                                   y_px=20 + vy * (frames - 6)))
        streak = SimpleNamespace(rows=np.arange(2, 11), columns=1.15 * np.arange(2, 11) - 2)
        return _crossing_reason(streak, frames, 1.0, _crossing_tracks(roi, points))

    # 25.6 degrees reads 10% slow and is left out; 10 degrees reads 1.5% slow and stays.
    assert crossing(0.55) is not None and crossing(0.55).startswith("crosses the line")
    assert crossing(0.2) is None


@pytest.mark.parametrize("steps,vx,vy", [(17, 1.15, 0.55), (15, 1.15, 0.65), (14, 1.0, 0.7)])
def test_a_comet_crossing_a_line_at_an_angle_leaves_no_slow_streak(steps, vx, vy):
    # A known-truth movie: the comet's true rate is 6 * hypot(vx, vy) µm/min,
    # 7.3 to 7.9; its streak along the line would read 6.0 to 6.9.
    from mtrack import kymograph as ky
    from mtrack.types import Calibration, Movie

    rng = np.random.default_rng(312)
    y, x = np.mgrid[:64, :82]
    start = (30 - steps) // 2
    pixels, points = [], []
    for f in range(30):
        local = f - start
        image = 100 + rng.normal(0, 0.24, y.shape)
        if 0 <= local < steps:
            cy, cx = 28 + (local - (steps - 1) / 2) * vy, 16 + vx * local
            points.append(dict(track_id=7, frame=f, y_px=cy, x_px=cx, gap=False))
            image += 200 * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * 1.1 ** 2))
        pixels.append(image)
    movie = Movie(np.array(pixels, dtype=np.float32), Calibration(0.1, 1, "user"))
    doc = ky.build_document(movie, mode="line", line_yx=[[28, 17], [28, 16 + vx * (steps - 2)]],
                            width_px=5, marker_mode="comet", auto_measure_streaks=False)
    table = pd.DataFrame(points)
    measured = ky.auto_measure(doc, track_points=table, crossing_rule=True)
    assert [s for s in measured["segments"] if s["quality"]["passes"]] == []
    assert ky.auto_measure(doc, track_points=table, crossing_rule=False)["pooled"]["n_measured"] >= 1


def test_the_crossing_rule_is_off_unless_asked_for():
    # Off by default; turned on, it leaves out none of track 276's 10 streaks.
    from mtrack import kymograph

    assert kymograph.CROSSING_RULE is False


def _crossing_movie():
    """A comet crossing y 20 at 0.7 px per px (true 7.32 µm/min, 6.0 along the
    line) and one running along y 20 the other way at 1 px per frame (6.0)."""
    from mtrack.types import Calibration, Movie

    rng = np.random.default_rng(328)
    y, x = np.mgrid[:42, :104]
    points, pixels = [], []
    for f in range(40):
        site = [(101, 20 + 0.7 * (f - 19.5), 10 + f), (103, 20.0, 60.0 - f)]
        frame = 100 + rng.normal(0, 0.23, y.shape)
        for tid, cy, cx in site:
            points.append(dict(track_id=tid, frame=f, y_px=cy, x_px=cx, gap=False))
            frame += 130 * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * 1.12 ** 2))
        pixels.append(frame)
    movie = Movie(np.asarray(pixels, dtype=np.float32), Calibration(0.1, 1, "user"))
    return movie, pd.DataFrame(points)


@pytest.mark.parametrize("ends", [(3, 99), (24, 35)])
def test_the_crossing_rule_keeps_a_whole_streak_or_drops_it_never_a_cropped_one(ends):
    from mtrack import kymograph as ky

    movie, points = _crossing_movie()
    doc = ky.build_document(movie, mode="line", line_yx=[[20, ends[0]], [20, ends[1]]],
                            width_px=1, marker_mode="comet", auto_measure_streaks=False)
    projected = ky._crossing_tracks(doc["rois"][0], points)
    # Every point of a track counts, not only those beside a short line.
    assert projected["counts"][101] == (8, 40)
    assert projected["counts"][103] == (40, 40)
    measured = ky.auto_measure(doc, track_points=points, crossing_rule=True)
    kept = [round(s["rate"]["value"], 1) for s in measured["segments"] if s["quality"]["passes"]]
    # The crossing comet's 6.0 along-line streak is gone; the comet along the
    # line keeps its true 6.0 µm/min.
    assert kept and all(abs(v - 6.0) <= 0.6 for v in kept)
    crosses = [r["n"] for r in measured["pooled"]["left_out"] if r["reason"] == "crosses the line"]
    assert crosses == [1]


def test_the_crossing_rule_with_no_finite_points_leaves_nothing_out():
    from mtrack.kymograph import _crossing_tracks

    roi = {"coords_yx": [[20.0, float(x)] for x in range(10)], "step_px": 1.0}
    nan = pd.DataFrame({"track_id": [1, 1], "frame": [0, 1], "y_px": [np.nan, np.nan],
                        "x_px": [1.0, 2.0]})
    assert _crossing_tracks(roi, nan) is None
    one = pd.DataFrame({"track_id": [1], "frame": [0], "y_px": [20.0], "x_px": [5.0]})
    assert _crossing_tracks(roi, one)["counts"] == {1: (1, 1)}


def test_the_record_marks_a_median_of_under_five_streaks_as_not_a_rate():
    # The stored median of 1 to 4 streaks stays (the page reads it), with a
    # note in the reply's words; from 5 streaks no note.
    assert kymograph_module._few_streaks_note(5) == {} and kymograph_module._few_streaks_note(0) == {}
    assert kymograph_module._few_streaks_note(4) == {
        "note": "Too few for a rate: 4 streaks measured. The median is not a rate under 5 streaks."
    }
    rng = np.random.default_rng(5)
    y, x = np.mgrid[:48, :90]
    pixels = []
    for f in range(30):
        image = 100 + rng.normal(0, 1.0, y.shape)
        if 4 <= f < 26:
            cx = 10 + 3.0 * (f - 4)
            image += 300 * np.exp(-((y - 24) ** 2 + (x - cx) ** 2) / (2 * 1.2 ** 2))
        pixels.append(image)
    movie = Movie(np.array(pixels, dtype=np.float32), Calibration(0.1, 1, "user"))
    doc = kymograph_module.build_document(movie, mode="line", line_yx=[[24, 4], [24, 85]],
                                          width_px=3, marker_mode="comet")
    auto = doc["auto_measurements"]
    n = auto["pooled"]["n_segments"]
    assert 1 <= n < 5, n
    assert auto["pooled"]["median"] is not None
    assert auto["pooled"]["note"].startswith(f"Too few for a rate: {n} streak")
    assert auto["rois"][0]["note"] == auto["pooled"]["note"]
    validate_document(doc)
    # A record written before the note still validates; a changed note does not.
    old = copy.deepcopy(doc)
    del old["auto_measurements"]["pooled"]["note"], old["auto_measurements"]["rois"][0]["note"]
    old["kymograph_id"] = kymograph_module.document_identity(old)
    validate_document(old)
    bad = copy.deepcopy(doc)
    bad["auto_measurements"]["pooled"]["note"] = "A rate."
    bad["kymograph_id"] = kymograph_module.document_identity(bad)
    with pytest.raises(ValueError, match="pooled disagrees"):
        validate_document(bad)

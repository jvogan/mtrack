"""Tests for mtrack.datasets: the registry, the licence gate, verification, and
the ground-truth parsers.

Three of these are the load-bearing ones:

* the **shipped** ``data/registry.json`` validates, so a hand edit that breaks
  it fails here rather than three hours into a benchmark;
* a ``noncommercial`` dataset is refused **without touching the network**,
  because a licence check that fires after the download has already lost;
* the TrackMate parser is checked against the **real** deposited file, not a
  fixture, for exactly the 399 tracks / 1477 detections it contains.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import tifffile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from mtrack import datasets as ds  # noqa: E402
from mtrack.types import Calibration, GroundTruth  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA = REPO_ROOT / "data"

#: The real EB1 reference, if it has been fetched. Its exact contents are
#: quoted in research/DATA.md and asserted below.
EB1_TEST_XML = DATA / "real_unz" / "REAL" / "EB1" / "test" / "_Tracks.xml"
EB1_TRAIN_XML = DATA / "real_unz" / "REAL" / "EB1" / "train" / "_Tracks.xml"
EB3_TIMELAPSE = DATA / "eb3_timelapse.tif"
CIL_40366 = DATA / "cil_40366_eb1.tif"

needs_eb1 = pytest.mark.skipif(
    not EB1_TEST_XML.exists(),
    reason="EB1 reference not fetched; run scripts/fetch_test_data.sh",
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def minimal_entry(**over):
    """A registry entry that validates, for mutating in individual tests."""
    entry = {
        "id": "unit-test-entry",
        "name": "unit test",
        "url": "https://example.invalid/x.tif",
        "filename": "x.tif",
        "bytes": 10,
        "sha256": None,
        "licence": "CC0",
        "licence_tier": "permissive",
        "licence_source": "test",
        "status": "verified",
        "verified_on": "2026-07-24",
        "movie": {"kind": "file", "path": "x.tif"},
        "ground_truth": None,
        "ground_truth_path": None,
        "calibration": {"pixel_size_um": None, "frame_interval_s": None,
                        "source": "none-in-file", "note": None},
        "tags": [],
        "benchmark": False,
    }
    entry.update(over)
    return entry


def registry_doc(*entries):
    return {"schema": ds.SCHEMA_REGISTRY, "datasets": list(entries)}


def write_registry(tmp_path, *entries) -> Path:
    p = tmp_path / "registry.json"
    p.write_text(json.dumps(registry_doc(*entries)))
    return p


TRACKMATE_SIMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<Tracks nTracks="2" spaceUnits=" " frameInterval="1.0" timeUnits="frame" from="TrackMate v7.12.2">
  <particle nSpots="2">
    <detection t="0" x="10.0" y="20.0" z="0.0" />
    <detection t="1" x="11.0" y="21.0" z="0.0" />
  </particle>
  <particle nSpots="3">
    <detection t="0" x="30.0" y="40.0" z="0.0" />
    <detection t="2" x="32.0" y="42.0" z="0.0" />
    <detection t="3" x="33.0" y="43.0" z="0.0" />
  </particle>
</Tracks>
"""

TRACKMATE_SESSION = """<?xml version="1.0" encoding="UTF-8"?>
<TrackMate version="7.12.2">
  <Model spatialunits="micron" timeunits="sec">
    <AllSpots nspots="4">
      <SpotsInFrame frame="0">
        <Spot ID="1" POSITION_X="1.07" POSITION_Y="2.14" FRAME="0" />
        <Spot ID="2" POSITION_X="5.35" POSITION_Y="6.42" FRAME="0" />
      </SpotsInFrame>
      <SpotsInFrame frame="1">
        <Spot ID="3" POSITION_X="1.177" POSITION_Y="2.247" FRAME="1" />
        <Spot ID="4" POSITION_X="9.63" POSITION_Y="1.07" FRAME="1" />
      </SpotsInFrame>
    </AllSpots>
    <AllTracks>
      <Track name="Track_0" TRACK_ID="0">
        <Edge SPOT_SOURCE_ID="1" SPOT_TARGET_ID="3" />
      </Track>
      <Track name="Track_1" TRACK_ID="1">
        <Edge SPOT_SOURCE_ID="2" SPOT_TARGET_ID="4" />
      </Track>
    </AllTracks>
    <FilteredTracks>
      <TrackID TRACK_ID="0" />
    </FilteredTracks>
  </Model>
  <Settings>
    <ImageData pixelwidth="0.107" pixelheight="0.107" timeinterval="2.0" />
  </Settings>
</TrackMate>
"""

ISBI_XML = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<root>
<TrackContestISBI2012 SNR="7" density="low" scenario="MICROTUBULE"
                      generationDateTime="Mon Feb 13 18:51:51 CET 2012">
<particle>
<detection t="0" x="364.556" y="262.971" z="0"/>
<detection t="1" x="365.079" y="256.79" z="0"/>
</particle>
<particle>
<detection t="5" x="10.5" y="20.25" z="0"/>
</particle>
</TrackContestISBI2012>
</root>
"""


def curated_doc(n_tracks=2, n_points=3):
    """A minimal mtrack.groundtruth.v1 of the shape a viewer export produces —
    no simulator extras, because a human clicking on a real comet has no
    ``tip_y_px`` to record."""
    tracks = []
    for tid in range(n_tracks):
        tracks.append(
            {
                "id": tid,
                "points": [
                    {"frame": f, "y_px": 10.0 + tid + f, "x_px": 20.0 + tid}
                    for f in range(n_points)
                ],
                "segments": [],
            }
        )
    return {
        "schema": "mtrack.groundtruth.v1",
        "source": {
            "filename": "curated.tif", "path": None, "sha256": None,
            "n_frames": n_points, "height_px": 64, "width_px": 64,
            "dtype": "uint16", "channel": 0,
            "z_reduction": "max", "axes_override": "TZYX",
            "pixel_size_um": 0.107, "frame_interval_s": 2.0,
            "calibration_source": "user",
        },
        "seed": 0,
        "tracks": tracks,
    }


# --------------------------------------------------------------------------- #
# 1. the shipped registry
# --------------------------------------------------------------------------- #


def test_shipped_registry_validates():
    """data/registry.json is committed; a bad hand edit must fail here."""
    entries = ds.load_registry()
    assert entries, "the registry is empty"
    assert all(e["licence_tier"] in ds.LICENCE_TIERS for e in entries)


def test_packaged_registry_is_byte_identical_to_source_registry():
    """The wheel's registry is a release resource, never a stale fork."""
    packaged = REPO_ROOT / "python" / "src" / "mtrack" / "_data" / "registry.json"
    assert packaged.read_bytes() == (DATA / "registry.json").read_bytes()


def test_cil_and_ssbd_real_eb_entries_validate_independently():
    """The two new fetch targets must remain valid even when isolated from the
    rest of the shipped registry."""
    entries = {
        entry["id"]: entry
        for entry in ds.load_registry()
        if entry["id"] in ("cil-40366-eb1", "ssbd-11740-venus-eb1")
    }
    assert set(entries) == {"cil-40366-eb1", "ssbd-11740-venus-eb1"}
    for entry in entries.values():
        assert ds.validate_registry(registry_doc(entry)) == [entry]


def test_cil_40366_preserves_licence_and_asymmetric_calibration():
    """CIL supplies time but not space, so dropping the temporal override
    silently makes every reported rate exactly two times too fast."""
    entry = ds.get_dataset("cil-40366-eb1")
    calibration = ds._calibration_block(entry)

    assert entry["licence"] == "Public Domain"
    assert entry["licence_tier"] == "permissive"
    assert calibration["frame_interval_s"] == 2.0
    assert calibration["pixel_size_um"] is None
    assert calibration["source"] == "deposit-prose"


def test_ssbd_11740_preserves_its_digest_channel_and_loader_trap():
    """The SSBD file was first only range-probed; its digest was pinned from a
    complete copy. The wanted comet signal is source channel 2 in a
    two-channel slices-as-time hyperstack."""
    entry = ds.get_dataset("ssbd-11740-venus-eb1")

    assert entry["status"] == "verified"
    assert entry["bytes"] == 155_203_007
    assert entry["sha256"] == (
        "5318adec997973beafc6159c7fa50d1c8f4d33b458bdf50a5add2663f483aa47"
    )
    assert entry["movie"]["channel"] == 1
    assert entry["movie"]["axes"] == "TCYX"
    assert "heavy" in entry["tags"]
    assert any("first two-channel" in exercise for exercise in entry["exercises"])


def test_ssbd_11740_stays_gated_while_its_licence_conflicts(tmp_path, monkeypatch):
    """SSBD publishes two different licences for this one deposit.

    The database project page says ``CC BY``; the repository page for the same
    title and data says ``CC BY-NC 4.0``. Tiering it ``permissive`` on the
    friendlier of two contradictory primary sources would let the fetcher
    download it with no non-commercial gate at all, so the tier is the floor
    both readings agree on. This test is the thing standing between a future
    tidy-up and a silent licence upgrade.
    """
    entry = ds.get_dataset("ssbd-11740-venus-eb1")

    assert entry["licence_tier"] == "noncommercial", (
        "one primary source says CC BY-NC 4.0, so permissive is not supportable"
    )
    assert "conflict" in entry["licence_source"].lower()
    with pytest.raises(ds.DatasetError, match="allow_noncommercial"):
        ds.fetch("ssbd-11740-venus-eb1", dest=tmp_path, registry=None)


@pytest.mark.skipif(
    not EB3_TIMELAPSE.exists(),
    reason="headline EB3 demo is gitignored and not present",
)
def test_headline_eb3_demo_matches_its_registered_sha256():
    """A replaced gitignored demo must not retain a stale registry digest."""
    entry = ds.get_dataset("zenodo-4501412-eb3-timelapse")
    assert ds.sha256_file(EB3_TIMELAPSE) == entry["sha256"]


@pytest.mark.skipif(
    not CIL_40366.exists(),
    reason="CIL:40366 is gitignored and not present",
)
def test_cil_40366_matches_its_registered_bytes_and_sha256():
    """A fetched CIL movie must match the fully downloaded file that supplied
    the registry's byte count and digest."""
    ds.verify_file(CIL_40366, ds.get_dataset("cil-40366-eb1"))


def test_shipped_registry_ids_are_unique_and_sorted_stably():
    ids = [e["id"] for e in ds.load_registry()]
    assert len(ids) == len(set(ids))


def test_shipped_registry_every_ground_truth_kind_is_parseable():
    for e in ds.load_registry():
        assert e["ground_truth"] in ds.GROUND_TRUTH_KINDS


def test_shipped_registry_non_redistributable_entries_say_never_commit():
    """A tier is only as good as the human reading it, so the notes have to
    carry the rule too.

    Scoped to entries with a url, because the rule is about bytes someone could
    actually obtain and then commit. A dead host has none, and padding its note
    with a warning it cannot trigger would train the eye to skip the warning.
    """
    for e in ds.load_registry():
        if not ds.may_redistribute(e) and e.get("url"):
            assert "NEVER COMMIT" in (e.get("notes") or "").upper(), e["id"]


def test_shipped_registry_calibration_numbers_state_their_origin():
    """The whole point of the registry: a pixel size with no provenance is
    indistinguishable from an invented one."""
    for e in ds.load_registry():
        calib = ds._calibration_block(e)
        if calib["pixel_size_um"] or calib["frame_interval_s"]:
            assert calib["source"] in ("deposit-prose", "metadata", "user", "curated")
            assert calib["note"], f"{e['id']} has a number but no note"


@pytest.mark.parametrize(
    "dataset_id",
    [e["id"] for e in ds.load_registry() if e.get("ground_truth")],
)
def test_shipped_registry_ground_truth_fits_inside_its_movie(dataset_id):
    """Every reference frame index must exist in the movie, and the registry's
    declared ``n_frames`` must match what actually loads.

    This is the cheapest possible cross-check and it earns its place: it caught
    two wrong entries the first time it ran. The CCR5 split has 50 frames, not
    the 34 the EB1 splits have, and the lysosome split names its files
    ``image_NNN.tif`` rather than ``frame*.tif``, so its glob matched nothing at
    all. Both were assumptions carried over from the EB1 layout.
    """
    if not ds.is_available(dataset_id):
        pytest.skip(f"{dataset_id} not fetched")
    entry = ds.get_dataset(dataset_id)
    movie = ds.load(dataset_id, fetch_if_missing=False)
    gt = ds.load_ground_truth(dataset_id)

    assert movie.n_frames == entry["n_frames"], (
        f"{dataset_id}: registry says {entry['n_frames']} frames, "
        f"{movie.n_frames} loaded"
    )
    assert list(movie.shape_yx) == list(entry["shape_yx"])
    assert int(gt.points["frame"].max()) < movie.n_frames, (
        f"{dataset_id}: ground truth references frame "
        f"{int(gt.points['frame'].max())} of a {movie.n_frames}-frame movie"
    )
    # Positions must land inside the image, or x and y are swapped somewhere.
    h, w = movie.shape_yx
    assert gt.points["y_px"].max() < h and gt.points["x_px"].max() < w
    assert gt.points["y_px"].min() >= 0 and gt.points["x_px"].min() >= 0


def test_shipped_registry_urls_are_https():
    for e in ds.load_registry():
        if e.get("url"):
            assert e["url"].startswith("https://"), e["id"]


# --------------------------------------------------------------------------- #
# 2. schema validation
# --------------------------------------------------------------------------- #


def test_validate_rejects_wrong_schema():
    with pytest.raises(ds.DatasetError, match="expected schema"):
        ds.validate_registry({"schema": "mtrack.datasets.v99", "datasets": []})


def test_validate_rejects_unknown_licence_tier():
    doc = registry_doc(minimal_entry(licence_tier="probably-fine"))
    with pytest.raises(ds.DatasetError, match="licence_tier"):
        ds.validate_registry(doc)


def test_validate_rejects_duplicate_ids():
    doc = registry_doc(minimal_entry(), minimal_entry())
    with pytest.raises(ds.DatasetError, match="duplicate dataset id"):
        ds.validate_registry(doc)


def test_validate_rejects_unknown_ground_truth_kind():
    doc = registry_doc(minimal_entry(ground_truth="csv", ground_truth_path="x.csv"))
    with pytest.raises(ds.DatasetError, match="ground_truth"):
        ds.validate_registry(doc)


def test_validate_requires_a_path_when_ground_truth_is_declared():
    doc = registry_doc(minimal_entry(ground_truth="trackmate-xml"))
    with pytest.raises(ds.DatasetError, match="ground_truth_path"):
        ds.validate_registry(doc)


def test_validate_rejects_a_calibration_number_with_no_stated_origin():
    """This is the failure the registry exists to prevent: a pixel size that
    someone typed in and nobody can trace."""
    doc = registry_doc(
        minimal_entry(
            calibration={"pixel_size_um": 0.043, "frame_interval_s": None,
                         "source": "none-in-file", "note": None}
        )
    )
    with pytest.raises(ds.DatasetError, match="declares source"):
        ds.validate_registry(doc)


@pytest.mark.parametrize("source", ["metadata", "deposit-prose", "user", "curated"])
def test_validate_rejects_a_confident_calibration_source_with_no_axis(source):
    doc = registry_doc(
        minimal_entry(
            calibration={
                "pixel_size_um": None,
                "frame_interval_s": None,
                "source": source,
                "note": "contradictory on purpose",
            }
        )
    )
    with pytest.raises(ds.DatasetError, match="supplies neither calibration axis"):
        ds.validate_registry(doc)


def test_validate_rejects_negative_bytes_and_short_hashes():
    with pytest.raises(ds.DatasetError, match="'bytes'"):
        ds.validate_registry(registry_doc(minimal_entry(bytes=-1)))
    with pytest.raises(ds.DatasetError, match="sha256"):
        ds.validate_registry(registry_doc(minimal_entry(sha256="abc")))


@pytest.mark.parametrize("field", ["bytes", "n_frames"])
def test_validate_rejects_boolean_integer_metadata(field):
    with pytest.raises(ds.DatasetError, match=field):
        ds.validate_registry(registry_doc(minimal_entry(**{field: True})))


def test_validate_rejects_a_non_hex_digest_and_unknown_archive_format():
    for bad_digest in ("g" * 64, "A" * 64):
        with pytest.raises(ds.DatasetError, match="sha256"):
            ds.validate_registry(registry_doc(minimal_entry(sha256=bad_digest)))
    with pytest.raises(ds.DatasetError, match="archive.format"):
        ds.validate_registry(
            registry_doc(
                minimal_entry(archive={"format": "rar", "extract_dir": "unz"})
            )
        )


@pytest.mark.parametrize("bad", [True, float("inf"), float("nan")])
def test_validate_rejects_non_numeric_or_non_finite_calibration(bad):
    calibration = {
        "pixel_size_um": bad,
        "frame_interval_s": 2.0,
        "source": "deposit-prose",
        "note": "unit test",
    }
    with pytest.raises(ds.DatasetError, match="calibration.pixel_size_um"):
        ds.validate_registry(registry_doc(minimal_entry(calibration=calibration)))


def test_validate_rejects_a_url_with_no_filename():
    doc = registry_doc(minimal_entry(filename=None))
    with pytest.raises(ds.DatasetError, match="filename"):
        ds.validate_registry(doc)


@pytest.mark.parametrize("bad", ["../escape.tif", "/tmp/escape.tif", "C:\\escape.tif"])
@pytest.mark.parametrize("field", ["filename", "movie", "archive", "ground_truth"])
def test_validate_rejects_registry_paths_that_escape_the_data_directory(field, bad):
    kwargs = {}
    if field == "filename":
        kwargs["filename"] = bad
    elif field == "movie":
        kwargs["movie"] = {"kind": "file", "path": bad}
    elif field == "archive":
        kwargs["archive"] = {"format": "zip", "extract_dir": bad}
    else:
        kwargs.update(ground_truth="trackmate-xml", ground_truth_path=bad)
    with pytest.raises(ds.DatasetError, match="data directory|basename"):
        ds.validate_registry(registry_doc(minimal_entry(**kwargs)))


def test_validate_rejects_unknown_movie_kind():
    doc = registry_doc(minimal_entry(movie={"kind": "directory-of-hopes"}))
    with pytest.raises(ds.DatasetError, match="movie.kind"):
        ds.validate_registry(doc)


def test_calibration_may_be_a_bare_source_string():
    """The shorthand form in docs and hand-written entries must still work."""
    block = ds._calibration_block(minimal_entry(calibration="none-in-file"))
    assert block == {"pixel_size_um": None, "frame_interval_s": None,
                     "source": "none-in-file", "note": None}
    ds.validate_registry(registry_doc(minimal_entry(calibration="none-in-file")))


# --------------------------------------------------------------------------- #
# 3. licence tier enforcement
# --------------------------------------------------------------------------- #


def test_noncommercial_is_refused_without_the_flag(tmp_path, monkeypatch):
    reg = write_registry(
        tmp_path,
        minimal_entry(id="nc", licence="CC-BY-NC-SA", licence_tier="noncommercial"),
    )

    def explode(*a, **k):  # pragma: no cover - must never run
        raise AssertionError("the network was touched before the licence check")

    monkeypatch.setattr(ds, "_download", explode)
    with pytest.raises(ds.LicenceError, match="noncommercial"):
        ds.fetch("nc", dest=tmp_path, registry=reg)


def test_unknown_licence_is_refused_and_treated_as_all_rights_reserved(tmp_path, monkeypatch):
    reg = write_registry(
        tmp_path, minimal_entry(id="u", licence=None, licence_tier="unknown")
    )
    monkeypatch.setattr(ds, "_download", lambda *a, **k: pytest.fail("network touched"))
    with pytest.raises(ds.LicenceError, match="all-rights-reserved"):
        ds.fetch("u", dest=tmp_path, registry=reg)


def test_allow_noncommercial_gets_past_the_gate(tmp_path, monkeypatch):
    reg = write_registry(
        tmp_path,
        minimal_entry(id="nc", licence_tier="noncommercial", bytes=4, filename="a.zip"),
    )
    called = {}

    def fake_download(url, out, quiet=False, max_bytes=None):
        called["url"] = url
        out.write_bytes(b"PK\x03\x04")

    monkeypatch.setattr(ds, "_download", fake_download)
    p = ds.fetch("nc", dest=tmp_path, allow_noncommercial=True, registry=reg)
    assert p.exists() and called["url"].startswith("https://")


POLICY = {
    "licence": None,
    "licence_tier": "policy",
    "rights_basis": "EMBL-EBI Terms of Use",
}


def test_policy_is_fetched_without_the_flag(tmp_path, monkeypatch):
    """The point of the tier: a repository-wide rights statement is a real
    basis to fetch, so it must not need the non-commercial opt-in."""
    reg = write_registry(
        tmp_path, minimal_entry(id="pol", bytes=4, filename="a.zip", **POLICY)
    )
    monkeypatch.setattr(
        ds, "_download", lambda url, out, quiet=False, max_bytes=None: out.write_bytes(b"PK\x03\x04")
    )
    assert ds.fetch("pol", dest=tmp_path, registry=reg).exists()


def test_policy_is_fetchable_but_never_redistributable():
    """The two questions came apart when this tier was added. `permissive` is
    the only tier that answers yes to both, and a reader who tests for
    fetchability and then vendors is the exact mistake this guards."""
    assert ds.may_fetch_by_default("policy")
    assert not ds.may_redistribute("policy")
    assert ds.may_fetch_by_default("permissive")
    assert ds.may_redistribute("permissive")
    for tier in ("noncommercial", "unknown"):
        assert not ds.may_fetch_by_default(tier)
        assert not ds.may_redistribute(tier)


def test_the_predicates_refuse_a_tier_they_do_not_know():
    """Better to raise than to answer 'no' for a tier added on one side only —
    a silent no on may_fetch_by_default reads as an ordinary licence refusal."""
    for fn in (ds.may_fetch_by_default, ds.may_redistribute):
        with pytest.raises(ds.DatasetError, match="licence_tier"):
            fn("probably-fine")


def test_policy_entry_must_name_the_policy_it_relies_on():
    doc = registry_doc(minimal_entry(licence=None, licence_tier="policy"))
    with pytest.raises(ds.DatasetError, match="rights_basis"):
        ds.validate_registry(doc)


def test_policy_entry_may_not_also_claim_a_licence():
    """A record with its own grant is not relying on the repository's policy,
    and tiering it here would hide a real licence behind a weaker basis."""
    doc = registry_doc(minimal_entry(licence="CC0", licence_tier="policy",
                                     rights_basis="EMBL-EBI Terms of Use"))
    with pytest.raises(ds.DatasetError, match="not relying on a repository policy"):
        ds.validate_registry(doc)


def test_permissive_is_not_gated(tmp_path, monkeypatch):
    reg = write_registry(tmp_path, minimal_entry(bytes=4, filename="a.zip"))
    monkeypatch.setattr(
        ds, "_download", lambda url, out, quiet=False, max_bytes=None: out.write_bytes(b"PK\x03\x04")
    )
    assert ds.fetch("unit-test-entry", dest=tmp_path, registry=reg).exists()


def test_the_shipped_registry_actually_has_a_noncommercial_entry_to_refuse():
    """Guards against the tier gate silently becoming untested if someone
    removes the only non-permissive dataset."""
    nc = ds.list_datasets(tier="noncommercial")
    assert nc, "no noncommercial dataset registered; the tier gate is untested"
    with pytest.raises(ds.LicenceError):
        ds.fetch(nc[0]["id"], dest="/nonexistent-should-never-be-written")


# --------------------------------------------------------------------------- #
# 4. verification: bytes, magic numbers, hashes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_download_never_writes_through_a_predictable_part_link(tmp_path, link_kind):
    """A hostile/stale cache leaf must not redirect a public fetch's bytes."""
    out = tmp_path / "movie.bin"
    predictable_part = out.with_suffix(out.suffix + ".part")
    victim = tmp_path / "unrelated.txt"
    victim.write_bytes(b"KEEP-ME")
    if link_kind == "symlink":
        predictable_part.symlink_to(victim)
    else:
        os.link(victim, predictable_part)

    ds._download("data:application/octet-stream,NEW-DATA", out, quiet=True)

    assert victim.read_bytes() == b"KEEP-ME"
    assert out.read_bytes() == b"NEW-DATA"
    assert os.path.samefile(predictable_part, victim)
    assert not list(tmp_path.glob(".movie.bin.*.part"))


def test_invalid_download_url_does_not_leak_a_staging_file(tmp_path):
    out = tmp_path / "movie.bin"
    with pytest.raises(ValueError, match="unknown url type"):
        ds._download("", out, quiet=True)
    assert not out.exists()
    assert not list(tmp_path.iterdir())


def test_verify_catches_a_truncated_file(tmp_path):
    p = tmp_path / "a.zip"
    p.write_bytes(b"PK\x03\x04" + b"\x00" * 6)
    ds.verify_file(p, {"bytes": 10})
    p.write_bytes(b"PK\x03\x04")  # interrupted at 4 bytes
    with pytest.raises(ds.VerificationError, match="Short by 6"):
        ds.verify_file(p, {"bytes": 10})


def test_verify_catches_an_oversized_file(tmp_path):
    p = tmp_path / "a.zip"
    p.write_bytes(b"PK\x03\x04" + b"\x00" * 20)
    with pytest.raises(ds.VerificationError, match="Larger than expected"):
        ds.verify_file(p, {"bytes": 10})


def test_verify_catches_the_biostudies_html_error_page(tmp_path):
    """BioStudies answers a wrong path with HTTP 200 and an HTML body. A status
    check passes; only content sniffing catches it."""
    p = tmp_path / "movie.tif"
    body = b"<!DOCTYPE html><html><body>Not found</body></html>"
    p.write_bytes(body)
    with pytest.raises(ds.VerificationError, match="HTML"):
        ds.verify_file(p, {"bytes": len(body)})  # the byte count even matches


def test_verify_catches_a_wrong_magic_number(tmp_path):
    p = tmp_path / "movie.tif"
    p.write_bytes(b"\x00\x01\x02\x03" + b"x" * 6)
    with pytest.raises(ds.VerificationError, match="magic number"):
        ds.verify_file(p, {"bytes": 10})


def test_verify_catches_a_hash_mismatch_at_the_right_size(tmp_path):
    """Same size, different content — the source changed under us."""
    p = tmp_path / "a.zip"
    p.write_bytes(b"PK\x03\x04" + b"\x00" * 6)
    good = ds.sha256_file(p)
    ds.verify_file(p, {"bytes": 10, "sha256": good})
    p.write_bytes(b"PK\x03\x04" + b"\x01" * 6)
    with pytest.raises(ds.VerificationError, match="sha256"):
        ds.verify_file(p, {"bytes": 10, "sha256": good})


def test_verify_accepts_both_tiff_byte_orders(tmp_path):
    for magic in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        p = tmp_path / "m.tif"
        p.write_bytes(magic + b"\x00" * 6)
        ds.verify_file(p, {"bytes": 10})


def test_fetch_leaves_a_file_that_fails_verification_unless_forced(tmp_path, monkeypatch):
    """Nothing proves mtrack wrote a file that fails verification, so only
    force=True replaces it, and then only with a verified download."""
    reg = write_registry(tmp_path, minimal_entry(bytes=10, filename="a.zip"))
    leftover = tmp_path / "a.zip"
    leftover.write_bytes(b"PK\x03\x04")  # truncated leftover, or someone's file
    calls = []

    def fake(url, out, quiet=False, max_bytes=None):
        calls.append(url)
        out.write_bytes(b"PK\x03\x04" + b"\x00" * 6)

    monkeypatch.setattr(ds, "_download", fake)
    with pytest.raises(ds.VerificationError) as caught:
        ds.fetch("unit-test-entry", dest=tmp_path, registry=reg)
    assert caught.value.reason == "existing"
    assert "(it is 4 bytes and the entry records 10), so mtrack left it as it is" in str(caught.value)
    assert "pass --force to `python -m mtrack.datasets fetch`" in str(caught.value)
    assert calls == [] and leftover.read_bytes() == b"PK\x03\x04"

    ds.fetch("unit-test-entry", dest=tmp_path, registry=reg, force=True)
    assert len(calls) == 1 and leftover.read_bytes() == b"PK\x03\x04" + b"\x00" * 6


def test_fetch_is_idempotent(tmp_path, monkeypatch):
    reg = write_registry(tmp_path, minimal_entry(bytes=10, filename="a.zip"))
    (tmp_path / "a.zip").write_bytes(b"PK\x03\x04" + b"\x00" * 6)
    monkeypatch.setattr(
        ds, "_download", lambda *a, **k: pytest.fail("refetched a verified file")
    )
    ds.fetch("unit-test-entry", dest=tmp_path, registry=reg)


def test_failed_force_refresh_preserves_a_verified_cached_file(
    tmp_path, monkeypatch, capsys
):
    good = b"PK\x03\x04" + b"GOOD!!"
    bad = b"PK\x03\x04" + b"WRONG!"
    assert len(good) == len(bad) == 10
    archive = tmp_path / "a.zip"
    archive.write_bytes(good)
    reg = write_registry(
        tmp_path,
        minimal_entry(
            bytes=len(good),
            filename=archive.name,
            sha256=ds.sha256_file(archive),
        ),
    )

    def wrong_object(_url, out, quiet=False, max_bytes=None):
        out.write_bytes(bad)

    monkeypatch.setattr(ds, "_download", wrong_object)
    with pytest.raises(ds.VerificationError, match="sha256"):
        ds.fetch(
            "unit-test-entry",
            dest=tmp_path,
            registry=reg,
            force=True,
        )

    assert archive.read_bytes() == good
    assert not list(tmp_path.glob(".a.zip.*.verify"))
    assert capsys.readouterr().out == ""

    monkeypatch.setattr(
        ds, "_download", lambda _url, out, quiet=False, max_bytes=None: out.write_bytes(good)
    )
    assert ds.fetch(
        "unit-test-entry", dest=tmp_path, registry=reg, force=True
    ) == archive
    assert capsys.readouterr().out == "  fetched a.zip  10 bytes\n"


def test_extract_refuses_a_zip_slip_member(tmp_path, monkeypatch):
    import zipfile

    reg = write_registry(
        tmp_path,
        minimal_entry(
            bytes=None, filename="a.zip",
            archive={"format": "zip", "extract_dir": "unz"},
        ),
    )
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../escape.txt", "no")
    monkeypatch.setattr(ds, "_download", lambda *a, **k: pytest.fail("no network"))
    with pytest.raises(ds.DatasetError, match="unsafe member"):
        ds.fetch("unit-test-entry", dest=tmp_path, registry=reg)


def test_extract_refuses_a_symlink_target_without_touching_its_victim(tmp_path):
    import zipfile

    victim = tmp_path / "victim"
    victim.mkdir()
    important = victim / "important.txt"
    important.write_text("keep me")
    (tmp_path / "unz").symlink_to(victim, target_is_directory=True)
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("inner.txt", "new data")

    entry = minimal_entry(
        archive={"format": "zip", "extract_dir": "unz"},
    )
    with pytest.raises(ds.DatasetError, match="symlink extraction target"):
        ds._extract(archive, entry, tmp_path, quiet=True)
    assert important.read_text() == "keep me"
    assert not (victim / "inner.txt").exists()


def test_extract_preflights_compression_ratio_and_cleans_private_stage(
    tmp_path, monkeypatch
):
    import zipfile

    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("expanded.bin", b"0" * 64_000)
    monkeypatch.setattr(ds, "_MAX_ZIP_MEMBER_COMPRESSION_RATIO", 2.0)
    entry = minimal_entry(
        archive={"format": "zip", "extract_dir": "unz"},
    )

    with pytest.raises(ds.DatasetError, match="compression ratio"):
        ds._extract(archive, entry, tmp_path, quiet=True)
    assert not (tmp_path / "unz").exists()
    assert not list(tmp_path.glob(".unz.part-*"))


def test_archive_receipt_refuses_wrong_members_and_detects_later_replacement(
    tmp_path, monkeypatch
):
    import zipfile

    right = np.zeros((2, 4, 4), dtype=np.float32)
    wrong = np.full_like(right, 999.0)
    source = tmp_path / "source.npy"
    np.save(source, right)
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(source, "movie.npy")

    target = tmp_path / "unz"
    target.mkdir()
    np.save(target / "movie.npy", wrong)
    entry = minimal_entry(
        filename="a.zip",
        bytes=archive.stat().st_size,
        sha256=ds.sha256_file(archive),
        archive={"format": "zip", "extract_dir": "unz"},
        movie={"kind": "file", "path": "unz/movie.npy", "axes": "TYX"},
    )
    registry = write_registry(tmp_path, entry)

    with pytest.raises(ds.DatasetError, match="left untouched.*Move it aside"):
        ds.load(
            "unit-test-entry",
            dest=tmp_path,
            fetch_if_missing=False,
            registry=registry,
        )
    assert float(np.load(target / "movie.npy").mean()) == 999.0
    target.replace(tmp_path / "wrong-tree")

    repaired = ds.load(
        "unit-test-entry", dest=tmp_path, fetch_if_missing=False, registry=registry
    )
    assert float(repaired.frames.mean()) == 0.0
    receipt = target / ds._EXTRACTION_RECEIPT
    assert receipt.is_file()
    # Written like every other mtrack output (io._atomic_write_bytes): normal
    # creation permissions under the process umask, not mkstemp's 0600.
    umask = os.umask(0)
    os.umask(umask)
    assert receipt.stat().st_mode & 0o777 == 0o666 & ~umask

    # Same path, dtype, shape and byte count: size-only checks cannot see this.
    np.save(target / "movie.npy", wrong)
    assert (target / "movie.npy").stat().st_size == source.stat().st_size
    with pytest.raises(ds.DatasetError, match="left untouched.*Move it aside"):
        ds.load(
            "unit-test-entry",
            dest=tmp_path,
            fetch_if_missing=False,
            registry=registry,
        )
    assert float(np.load(target / "movie.npy").mean()) == 999.0
    target.replace(tmp_path / "changed-tree")
    repaired_again = ds.load(
        "unit-test-entry", dest=tmp_path, fetch_if_missing=False, registry=registry
    )
    assert float(repaired_again.frames.mean()) == 0.0

    hardlink_victim = tmp_path / "unrelated.npy"
    np.save(hardlink_victim, wrong)
    (target / "movie.npy").unlink()
    os.link(hardlink_victim, target / "movie.npy")
    with pytest.raises(ds.DatasetError, match="left untouched.*Move it aside"):
        ds.load(
            "unit-test-entry",
            dest=tmp_path,
            fetch_if_missing=False,
            registry=registry,
        )
    target.replace(tmp_path / "hardlinked-tree")
    repaired_link = ds.load(
        "unit-test-entry", dest=tmp_path, fetch_if_missing=False, registry=registry
    )
    assert float(repaired_link.frames.mean()) == 0.0
    assert float(np.load(hardlink_victim).mean()) == 999.0
    assert (target / "movie.npy").stat().st_ino != hardlink_victim.stat().st_ino

    # Once the exact tree has a current receipt, another load must not hash the
    # archive or extracted movie again.
    monkeypatch.setattr(
        ds,
        "sha256_file",
        lambda *_args, **_kwargs: pytest.fail("stable receipt rehashed bytes"),
    )
    stable = ds.load(
        "unit-test-entry",
        dest=tmp_path,
        fetch_if_missing=False,
        registry=registry,
    )
    assert float(stable.frames.mean()) == 0.0


def test_concurrent_extracts_accept_the_receipt_valid_winner(
    tmp_path, monkeypatch
):
    """Both callers can pass the last absence check before either publishes."""
    import threading
    import zipfile
    from concurrent.futures import ThreadPoolExecutor

    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("movie.bin", b"same verified bytes")
    entry = minimal_entry(
        filename="a.zip",
        bytes=archive.stat().st_size,
        sha256=ds.sha256_file(archive),
        archive={"format": "zip", "extract_dir": "unz"},
    )

    barrier = threading.Barrier(2)
    real_replace = Path.replace

    def publish_together(path, target):
        if path.name.startswith(".unz.part-") and Path(target).name == "unz":
            barrier.wait(timeout=5)
        return real_replace(path, target)

    monkeypatch.setattr(Path, "replace", publish_together)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(ds._extract, archive, entry, tmp_path, quiet=True)
            for _ in range(2)
        ]
        outputs = [future.result(timeout=10) for future in futures]

    assert outputs == [tmp_path / "unz", tmp_path / "unz"]
    assert ds._receipt_matches(tmp_path / "unz", entry)
    assert not list(tmp_path.glob(".unz.part-*"))


# --------------------------------------------------------------------------- #
# 5. TrackMate XML — against the real deposited file
# --------------------------------------------------------------------------- #


@needs_eb1
def test_trackmate_xml_parses_the_real_eb1_test_split():
    """399 tracks / 1477 detections, exactly as research/DATA.md records."""
    gt = ds.read_trackmate_xml(EB1_TEST_XML)
    assert gt.n_tracks == 399
    assert len(gt.points) == 1477


@needs_eb1
def test_trackmate_xml_parses_the_real_eb1_train_split():
    gt = ds.read_trackmate_xml(EB1_TRAIN_XML)
    assert gt.n_tracks == 419
    assert len(gt.points) == 1675


@needs_eb1
def test_real_eb1_coordinates_land_inside_the_image():
    """x is the column and y the row. Getting this backwards would put every
    point in the wrong place while still parsing cleanly, so it is checked
    against the 288-wide, 352-high frames rather than assumed."""
    gt = ds.read_trackmate_xml(EB1_TEST_XML)
    assert gt.points["x_px"].max() < 288
    assert gt.points["y_px"].max() < 352
    assert gt.points["x_px"].min() >= 0 and gt.points["y_px"].min() >= 0


@needs_eb1
def test_real_eb1_track_lengths_match_the_recorded_distribution():
    """Median 3 frames, min 2, max 24 — a hard short-track dataset, and the
    reason the benchmark lowers min_track_length_frames."""
    gt = ds.read_trackmate_xml(EB1_TEST_XML)
    sizes = gt.points.groupby("track_id").size()
    assert sizes.min() == 2
    assert float(sizes.median()) == 3.0
    assert sizes.max() == 24


@needs_eb1
def test_real_eb1_frames_span_the_whole_movie():
    gt = ds.read_trackmate_xml(EB1_TEST_XML)
    assert gt.points["frame"].min() == 0
    assert gt.points["frame"].max() == 33


@needs_eb1
def test_load_ground_truth_checks_the_counts_the_registry_records():
    gt = ds.load_ground_truth("zenodo-14043236-eb1-test")
    assert gt is not None
    assert (gt.n_tracks, len(gt.points)) == (399, 1477)
    assert gt.source.n_frames == 34  # from the registry, not from the XML
    assert gt.params["reference_kind"] == "tool-output"
    assert "not an error rate" in gt.params["reference_note"]


def test_trackmate_simple_export(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE)
    gt = ds.read_trackmate_xml(p)
    assert gt.n_tracks == 2
    assert len(gt.points) == 5
    first = gt.points[gt.points["track_id"] == 0].iloc[0]
    assert (first["x_px"], first["y_px"]) == (10.0, 20.0)  # x -> column, y -> row
    # A track with a hole keeps the hole: frames 0, 2, 3 with nothing filled in.
    frames = sorted(gt.points[gt.points["track_id"] == 1]["frame"])
    assert frames == [0, 2, 3]
    assert not gt.points["gap"].any()


def test_trackmate_declared_track_count_is_checked(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE.replace('nTracks="2"', 'nTracks="7"'))
    with pytest.raises(ds.DatasetError, match="nTracks"):
        ds.read_trackmate_xml(p)


def test_trackmate_session_file_walks_edges_into_tracks(tmp_path):
    p = tmp_path / "session.xml"
    p.write_text(TRACKMATE_SESSION)
    gt = ds.read_trackmate_xml(p, filtered_only=True)
    assert gt.n_tracks == 1  # FilteredTracks keeps only TRACK_ID 0
    assert len(gt.points) == 2
    # POSITION_X is in microns; pixelwidth 0.107 converts it back to pixels.
    assert np.isclose(gt.points.iloc[0]["x_px"], 10.0, atol=1e-6)
    assert np.isclose(gt.points.iloc[0]["y_px"], 20.0, atol=1e-6)
    assert gt.calib.pixel_size_um == 0.107
    assert gt.calib.frame_interval_s == 2.0
    assert gt.calib.pixel_size_source == "metadata"
    assert gt.calib.frame_interval_source == "metadata"
    assert gt.calib.source == "metadata"


def test_trackmate_session_converts_declared_spatial_and_time_units(tmp_path):
    p = tmp_path / "session-nm-min.xml"
    p.write_text(
        """<TrackMate version="7">
<Model spatialunits="nm" timeunits="min">
  <AllSpots><SpotsInFrame frame="0">
    <Spot ID="1" POSITION_X="1070" POSITION_Y="2140" FRAME="0" />
  </SpotsInFrame><SpotsInFrame frame="1">
    <Spot ID="2" POSITION_X="1177" POSITION_Y="2247" FRAME="1" />
  </SpotsInFrame></AllSpots>
  <AllTracks><Track TRACK_ID="0">
    <Edge SPOT_SOURCE_ID="1" SPOT_TARGET_ID="2" />
  </Track></AllTracks>
</Model>
<Settings><ImageData pixelwidth="107" pixelheight="107" timeinterval="0.5" /></Settings>
</TrackMate>"""
    )
    gt = ds.read_trackmate_xml(p)
    assert np.isclose(gt.points.iloc[0]["x_px"], 10.0)
    assert np.isclose(gt.points.iloc[0]["y_px"], 20.0)
    assert np.isclose(gt.calib.pixel_size_um, 0.107)
    assert np.isclose(gt.calib.frame_interval_s, 30.0)
    assert gt.calib.source == "metadata"


def test_trackmate_session_rejects_anisotropic_metadata_scale(tmp_path):
    p = tmp_path / "session-anisotropic.xml"
    p.write_text(
        TRACKMATE_SESSION.replace(
            'pixelwidth="0.107" pixelheight="0.107"',
            'pixelwidth="0.107" pixelheight="0.214"',
        )
    )
    with pytest.raises(ds.DatasetError, match="anisotropic"):
        ds.read_trackmate_xml(p)


def test_trackmate_session_unfiltered_keeps_every_track(tmp_path):
    p = tmp_path / "session.xml"
    p.write_text(TRACKMATE_SESSION)
    gt = ds.read_trackmate_xml(p, filtered_only=False)
    assert gt.n_tracks == 2


def test_trackmate_session_honours_an_explicit_empty_filtered_set(tmp_path):
    p = tmp_path / "session-empty-filter.xml"
    p.write_text(
        TRACKMATE_SESSION.replace(
            '<TrackID TRACK_ID="0" />',
            "",
        )
    )
    gt = ds.read_trackmate_xml(p, filtered_only=True)
    assert gt.n_tracks == 0
    assert gt.points.empty


def test_trackmate_session_rejects_an_edge_to_an_unknown_spot(tmp_path):
    p = tmp_path / "session-broken-edge.xml"
    p.write_text(
        TRACKMATE_SESSION.replace(
            'SPOT_TARGET_ID="3"',
            'SPOT_TARGET_ID="999"',
        )
    )
    with pytest.raises(ds.DatasetError, match="unknown spot IDs 999"):
        ds.read_trackmate_xml(p)


def test_trackmate_rejects_a_foreign_root_element(tmp_path):
    p = tmp_path / "x.xml"
    p.write_text("<?xml version='1.0'?><Nope><a/></Nope>")
    with pytest.raises(ds.DatasetError, match="not <Tracks> or <TrackMate>"):
        ds.read_trackmate_xml(p)


def test_a_lying_space_unit_can_be_forced_to_pixels(tmp_path):
    """The ISBI-derived export declares spaceUnits="cm" for coordinates that run
    to 511 on a 512-pixel image. 'auto' refuses to guess; coords='pixel' is the
    explicit override, which is better than a silent conversion."""
    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE.replace('spaceUnits=" "', 'spaceUnits="cm"'))
    with pytest.raises(ds.DatasetError, match="not pixels"):
        ds.read_trackmate_xml(p)
    gt = ds.read_trackmate_xml(p, coords="pixel")
    assert gt.points.iloc[0]["x_px"] == 10.0


def test_physical_units_convert_with_a_supplied_pixel_size(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE.replace('spaceUnits=" "', 'spaceUnits="micron"'))
    gt = ds.read_trackmate_xml(p, pixel_size_um=0.5)
    assert gt.points.iloc[0]["x_px"] == 20.0  # 10 µm / 0.5 µm per px


def test_physical_units_without_a_pixel_size_is_an_error_not_a_guess(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE.replace('spaceUnits=" "', 'spaceUnits="micron"'))
    with pytest.raises(ds.DatasetError):
        ds.read_trackmate_xml(p, coords="physical")


# --------------------------------------------------------------------------- #
# 6. ISBI, CTC and curated ground truth
# --------------------------------------------------------------------------- #


def test_isbi_xml_parses_and_is_labelled_as_true_ground_truth(tmp_path):
    p = tmp_path / "gt.xml"
    p.write_text(ISBI_XML)
    gt = ds.read_isbi_xml(p)
    assert gt.n_tracks == 2
    assert len(gt.points) == 3
    assert gt.params["scenario"] == "MICROTUBULE"
    assert gt.params["reference_kind"] == "true-ground-truth"
    assert gt.points.iloc[0]["x_px"] == 364.556  # sub-pixel, unrounded


def test_isbi_xml_rejects_a_file_without_the_contest_element(tmp_path):
    p = tmp_path / "gt.xml"
    p.write_text("<?xml version='1.0'?><root><other/></root>")
    with pytest.raises(ds.DatasetError, match="TrackContestISBI2012"):
        ds.read_isbi_xml(p)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pixel_size_um": 0.0},
        {"frame_interval_s": 0.0},
        {"pixel_size_um": float("nan")},
        {"frame_interval_s": float("inf")},
        {"pixel_size_um": True},
        {"frame_interval_s": "2.0"},
        {"pixel_size_um": 10**400},
    ],
)
def test_dataset_adapters_reject_invalid_explicit_calibration(tmp_path, kwargs):
    p = tmp_path / "gt.xml"
    p.write_text(ISBI_XML)
    with pytest.raises(ValueError, match="positive finite"):
        ds.read_isbi_xml(p, **kwargs)


@pytest.mark.parametrize(
    ("reader", "contents"),
    [
        (ds.read_trackmate_xml, TRACKMATE_SIMPLE),
        (ds.read_ctc, "1 0 2 0\n"),
    ],
)
@pytest.mark.parametrize(
    "kwargs",
    [
        {"pixel_size_um": False},
        {"frame_interval_s": "2.0"},
    ],
)
def test_all_dataset_adapters_reject_coerced_calibration(
    tmp_path, reader, contents, kwargs
):
    p = tmp_path / "ground_truth.txt"
    p.write_text(contents)
    with pytest.raises(ValueError, match="positive finite"):
        reader(p, **kwargs)


@pytest.mark.skipif(
    not (DATA / "simulated_test" / "test" / "MICROTUBULE").exists(),
    reason="ISBI simulated set not fetched",
)
def test_isbi_real_low_density_matches_the_registry():
    gt = ds.load_ground_truth("zenodo-14043236-isbi-mt-snr7-low")
    assert (gt.n_tracks, len(gt.points)) == (625, 6428)
    assert gt.source.n_frames == 100
    assert gt.params["reference_kind"] == "true-ground-truth"


def test_ctc_res_track_parses_lifetimes_and_says_it_has_no_positions(tmp_path):
    p = tmp_path / "res_track.txt"
    p.write_text("1 0 2 0\n2 1 3 1\n")
    gt = ds.read_ctc(p)
    assert gt.n_tracks == 2
    assert len(gt.points) == 3 + 3
    assert gt.points["y_px"].isna().all()
    assert gt.params["reference_kind"] == "topology-only"
    assert gt.params["parent_by_track_id"] == {"1": 0, "2": 1}


def test_ctc_rejects_a_malformed_line(tmp_path):
    p = tmp_path / "res_track.txt"
    p.write_text("1 0 2\n")
    with pytest.raises(ds.DatasetError, match="expected 4 fields"):
        ds.read_ctc(p)


def test_ctc_rejects_an_end_before_its_begin(tmp_path):
    p = tmp_path / "res_track.txt"
    p.write_text("1 5 2 0\n")
    with pytest.raises(ds.DatasetError, match="precedes begin"):
        ds.read_ctc(p)


def test_ctc_rejects_a_parent_label_absent_from_the_topology(tmp_path):
    p = tmp_path / "res_track.txt"
    p.write_text("1 0 2 99\n")
    with pytest.raises(ds.DatasetError, match="parent labels are absent"):
        ds.read_ctc(p)


def test_ctc_rejects_negative_frames_before_building_points(tmp_path):
    p = tmp_path / "res_track.txt"
    p.write_text("1 -2 2 0\n")
    with pytest.raises(ds.DatasetError, match="nonnegative"):
        ds.read_ctc(p)


def test_ctc_caps_input_records_and_expanded_point_rows(tmp_path, monkeypatch):
    p = tmp_path / "res_track.txt"
    p.write_text("1 0 2 0\n2 3 4 0\n")

    monkeypatch.setattr(ds, "_MAX_CTC_RECORDS", 1)
    with pytest.raises(ds.DatasetError, match="more than 1 CTC records"):
        ds.read_ctc(p)

    monkeypatch.setattr(ds, "_MAX_CTC_RECORDS", 10)
    monkeypatch.setattr(ds, "_MAX_GROUND_TRUTH_POINTS", 4)
    with pytest.raises(ds.DatasetError, match="4-point limit"):
        ds.read_ctc(p)


def test_ctc_caps_input_bytes_before_decoding(tmp_path, monkeypatch):
    p = tmp_path / "res_track.txt"
    p.write_text("1 0 2 0\n")
    monkeypatch.setattr(ds, "_MAX_CTC_BYTES", 4)
    with pytest.raises(ds.DatasetError, match="4-byte CTC input limit"):
        ds.read_ctc(p)


def test_curated_groundtruth_reads_the_minimal_contract_shape(tmp_path):
    p = tmp_path / "curated.groundtruth.json"
    p.write_text(json.dumps(curated_doc()))
    gt = ds.read_mtrack_groundtruth(p)
    assert gt.n_tracks == 2
    assert len(gt.points) == 6
    assert gt.calib.pixel_size_um == 0.107
    assert gt.params["reference_kind"] == "human-curated"
    assert "inspected" in gt.params["reference_note"]


def _tolerant_groundtruth_doc():
    doc = curated_doc(n_tracks=1, n_points=3)
    # The documented reader requires filename; omitting it deliberately routes
    # this hand-authored shape through datasets' tolerant interoperability path.
    doc["source"].pop("filename")
    return doc


def test_tolerant_groundtruth_reader_keeps_shape_tolerance(tmp_path):
    doc = _tolerant_groundtruth_doc()
    path = tmp_path / "hand-authored.groundtruth.json"
    path.write_text(json.dumps(doc))
    gt = ds.read_mtrack_groundtruth(path)
    assert len(gt.points) == 3
    assert gt.source.filename == path.name


@pytest.mark.parametrize(
    ("target", "bad", "message"),
    [
        ("frame", 1.5, "frame"),
        ("frame", True, "frame"),
        ("gap", "false", "gap.*boolean"),
        ("y_px", "10.0", "y_px.*finite number"),
        ("det_id", 2.5, "det_id"),
        ("n_frames", 2.5, "n_frames"),
        ("n_frames", False, "n_frames"),
        ("height_px", False, "height_px"),
        ("channel", True, "channel"),
        ("seed", "0", "seed"),
    ],
)
def test_tolerant_groundtruth_reader_rejects_semantic_coercions(
    tmp_path, target, bad, message
):
    doc = _tolerant_groundtruth_doc()
    if target in {"n_frames", "height_px", "channel"}:
        doc["source"][target] = bad
    elif target == "seed":
        doc[target] = bad
    else:
        doc["tracks"][0]["points"][0][target] = bad
    path = tmp_path / f"bad-{target}.groundtruth.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match=message):
        ds.read_mtrack_groundtruth(path)


def test_tolerant_groundtruth_reader_rejects_duplicate_track_frames(tmp_path):
    doc = _tolerant_groundtruth_doc()
    doc["tracks"][0]["points"].append(
        dict(doc["tracks"][0]["points"][0])
    )
    path = tmp_path / "duplicate-frame.groundtruth.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="duplicate frame"):
        ds.read_mtrack_groundtruth(path)


def test_tolerant_groundtruth_reader_does_not_downgrade_malformed_simulator_truth(
    tmp_path,
):
    """A bad simulator measurement must not become curated truth by fallback."""
    from mtrack import synth

    _movie, gt = synth.simulate(
        n_frames=8,
        height_px=64,
        width_px=64,
        n_microtubules=2,
        seed=904,
    )
    path = synth.write_groundtruth(gt, tmp_path / "simulated.json")
    document = json.loads(path.read_text())
    points = document["tracks"][0]["points"]
    assert len(points) >= 2
    # Leave the first row intact: dispatch must inspect the whole point table,
    # not just one preview row, before choosing a strict reader.
    points[1]["tip_y_px"] = "1.25"
    path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="tip_y_px.*finite number"):
        ds.read_mtrack_groundtruth(path)


def test_simulator_groundtruth_keeps_synthetic_reference_metadata(tmp_path):
    """Exact simulated truth must never inherit the human-curation caveat."""
    from mtrack import synth

    _movie, gt = synth.simulate(
        n_frames=8,
        height_px=64,
        width_px=64,
        n_microtubules=2,
        seed=905,
    )
    path = synth.write_groundtruth(gt, tmp_path / "simulated.json")
    loaded = ds.read_mtrack_groundtruth(path)

    assert loaded.params["ground_truth_format"] == "mtrack-simulated"
    assert loaded.params["reference_kind"] == "synthetic"
    assert "Exact simulator ground truth" in loaded.params["reference_note"]
    assert "human" not in loaded.params["reference_note"].lower()


@pytest.mark.parametrize(
    ("field", "bad", "message"),
    [
        ("frame", 3, "frame.*declared source frame range"),
        ("y_px", 64.0, "y_px.*declared source image"),
        ("x_px", 64.0, "x_px.*declared source image"),
    ],
)
def test_tolerant_groundtruth_reader_rejects_points_outside_declared_source(
    tmp_path, field, bad, message
):
    """Shape-tolerant input still cannot place truth outside its source."""
    doc = _tolerant_groundtruth_doc()
    doc["tracks"][0]["points"][0][field] = bad
    path = tmp_path / f"bad-{field}-bounds.groundtruth.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(ValueError, match=message):
        ds.read_mtrack_groundtruth(path)


@pytest.mark.parametrize("field", ["y_px", "x_px"])
def test_tolerant_groundtruth_reader_rejects_negative_points_without_dimensions(
    tmp_path, field
):
    """Unknown image dimensions do not make negative pixels valid."""
    doc = _tolerant_groundtruth_doc()
    doc["source"].pop("height_px", None)
    doc["source"].pop("width_px", None)
    doc["tracks"][0]["points"][0][field] = -0.25
    path = tmp_path / f"negative-{field}.groundtruth.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(ValueError, match=rf"{field}.*declared source image"):
        ds.read_mtrack_groundtruth(path)


def test_tolerant_groundtruth_reader_rejects_segments_outside_declared_source(
    tmp_path,
):
    doc = _tolerant_groundtruth_doc()
    doc["tracks"][0]["segments"] = [
        {"kind": "growth", "start_frame": 0, "end_frame": 3}
    ]
    path = tmp_path / "bad-segment-bounds.groundtruth.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(
        ValueError, match=r"segments\[0\].*declared source frame range"
    ):
        ds.read_mtrack_groundtruth(path)


@pytest.mark.parametrize(
    ("field", "bad", "message"),
    [
        ("source", [], "source must be an object"),
        ("tracks", {}, "tracks must be a list"),
    ],
)
def test_tolerant_groundtruth_reader_rejects_falsey_wrong_container_types(
    tmp_path, field, bad, message
):
    doc = _tolerant_groundtruth_doc()
    doc[field] = bad
    path = tmp_path / f"bad-{field}-container.groundtruth.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match=message):
        ds.read_mtrack_groundtruth(path)


def test_curated_groundtruth_rejects_a_foreign_schema(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"schema": "something.else.v1", "tracks": []}))
    with pytest.raises(ds.DatasetError, match="mtrack.groundtruth.v1"):
        ds.read_mtrack_groundtruth(p)


@pytest.mark.parametrize(
    "axes_override",
    [
        "tzyx",
        "Y" + "T" * 63 + "X",
    ],
)
def test_curated_groundtruth_rejects_noncanonical_axes_override(
    tmp_path, axes_override
):
    doc = curated_doc()
    doc["source"]["axes_override"] = axes_override
    path = tmp_path / "bad-axes.groundtruth.json"
    path.write_text(json.dumps(doc))

    with pytest.raises(ValueError, match="uppercase ASCII axis letters"):
        ds.read_mtrack_groundtruth(path)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("pixel_size_um", 0.0),
        ("pixel_size_um", -0.1),
        ("frame_interval_s", 0.0),
    ],
)
def test_curated_groundtruth_rejects_invalid_serialized_calibration(
    tmp_path, field, bad
):
    doc = curated_doc()
    doc["source"][field] = bad
    p = tmp_path / "bad-calibration.json"
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="positive finite"):
        ds.read_mtrack_groundtruth(p)


def test_ground_truth_tables_have_the_contract_columns(tmp_path):
    from mtrack.types import POINT_COLUMNS

    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE)
    gt = ds.read_trackmate_xml(p)
    assert list(gt.points.columns) == list(POINT_COLUMNS)
    assert gt.points["track_id"].dtype.kind == "i"
    assert gt.points["gap"].dtype == bool


# --------------------------------------------------------------------------- #
# 7. untrusted XML
# --------------------------------------------------------------------------- #


def test_a_dtd_declaring_xml_file_is_refused_not_expanded(tmp_path):
    """Ground truth is downloaded from public repositories, so it is untrusted
    input. A billion-laughs document must fail loudly rather than either
    expanding or quietly parsing to an empty ground truth."""
    p = tmp_path / "_Tracks.xml"
    p.write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE Tracks [<!ENTITY a "aaaaaaaaaa">]>\n'
        '<Tracks nTracks="0"></Tracks>'
    )
    with pytest.raises(ds.DatasetError):
        ds.read_trackmate_xml(p)


def test_a_utf16_dtd_is_refused_before_optional_parser_fallback(tmp_path):
    p = tmp_path / "utf16-entity.xml"
    p.write_bytes(
        (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<!DOCTYPE Tracks [<!ENTITY a "aaaaaaaaaa">]>\n'
            '<Tracks nTracks="0">&a;</Tracks>'
        ).encode("utf-16")
    )
    with pytest.raises(ds.DatasetError, match="DTD"):
        ds.read_trackmate_xml(p)


def test_malformed_xml_raises_rather_than_returning_empty_truth(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text("<Tracks><particle>")
    with pytest.raises(ds.DatasetError, match="well-formed"):
        ds.read_trackmate_xml(p)


@pytest.mark.parametrize(
    ("attribute", "value", "message"),
    [
        ("t", "1.7", "safe integer"),
        ("t", "-1", "safe integer"),
        ("x", "NaN", "finite number"),
        ("y", "Infinity", "finite number"),
    ],
)
def test_trackmate_rejects_nonphysical_detection_values(
    tmp_path, attribute, value, message
):
    values = {"t": "1", "x": "2.5", "y": "3.5"}
    values[attribute] = value
    p = tmp_path / "_Tracks.xml"
    p.write_text(
        '<Tracks nTracks="1" spaceUnits="pixel"><particle>'
        f'<detection t="{values["t"]}" x="{values["x"]}" '
        f'y="{values["y"]}"/>'
        "</particle></Tracks>"
    )
    with pytest.raises(ds.DatasetError, match=message):
        ds.read_trackmate_xml(p)


def test_ground_truth_xml_caps_bytes_and_element_nodes(tmp_path, monkeypatch):
    p = tmp_path / "_Tracks.xml"
    p.write_text(
        '<Tracks nTracks="1" spaceUnits="pixel"><particle>'
        '<detection t="0" x="1" y="2"/>'
        "</particle></Tracks>"
    )
    monkeypatch.setattr(ds, "_MAX_XML_BYTES", 16)
    with pytest.raises(ds.DatasetError, match="16-byte"):
        ds.read_trackmate_xml(p)

    monkeypatch.setattr(ds, "_MAX_XML_BYTES", 1_000)
    monkeypatch.setattr(ds, "_MAX_XML_NODES", 2)
    with pytest.raises(ds.DatasetError, match="more than 2 XML elements"):
        ds.read_trackmate_xml(p)


def test_trackmate_rejects_duplicate_frames_within_one_particle(tmp_path):
    p = tmp_path / "_Tracks.xml"
    p.write_text(
        '<Tracks nTracks="1" spaceUnits="pixel"><particle>'
        '<detection t="0" x="1" y="2"/>'
        '<detection t="0" x="3" y="4"/>'
        "</particle></Tracks>"
    )
    with pytest.raises(ds.DatasetError, match="duplicate frame"):
        ds.read_trackmate_xml(p)


# --------------------------------------------------------------------------- #
# 8. listing, lookup and availability
# --------------------------------------------------------------------------- #


def test_list_datasets_filters_by_tier():
    permissive = ds.list_datasets(tier="permissive")
    assert permissive
    assert all(e["licence_tier"] == "permissive" for e in permissive)


def test_list_datasets_filters_by_ground_truth():
    with_gt = ds.list_datasets(has_ground_truth=True)
    without = ds.list_datasets(has_ground_truth=False)
    assert with_gt and without
    assert all(e["ground_truth"] for e in with_gt)
    assert all(e["ground_truth"] is None for e in without)
    assert len(with_gt) + len(without) == len(ds.load_registry())


def test_list_datasets_filters_by_tag_and_benchmark_flag():
    mt = ds.list_datasets(tag="microtubule")
    assert mt and all("microtubule" in e["tags"] for e in mt)
    bench = ds.list_datasets(benchmark=True, has_ground_truth=True)
    assert bench, "the standing benchmark set is empty"
    assert all("not-microtubule" not in e["tags"] for e in bench)

    # Exercise the benchmark in a fresh interpreter.  Importing it through this
    # test process would hide package-bootstrap defects because ``mtrack`` is
    # already initialised above.
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "python" / "src")
    probe = subprocess.run(
        [sys.executable, "scripts/benchmark_real.py", "--help"],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    assert "registered datasets carrying a reference" in probe.stdout


def test_list_datasets_rejects_an_unknown_tier():
    with pytest.raises(ValueError, match="tier must be"):
        ds.list_datasets(tier="free-ish")


def test_get_dataset_names_the_known_ids_when_it_misses():
    with pytest.raises(ds.DatasetNotFound) as exc:
        ds.get_dataset("no-such-dataset")
    assert "Known ids" in str(exc.value)


def test_is_available_never_raises_even_on_a_bad_id():
    assert ds.is_available("no-such-dataset") is False


def test_is_available_is_false_when_the_ground_truth_is_missing(tmp_path):
    """A movie without its reference cannot be benchmarked, so 'available' has
    to mean both are here — otherwise the benchmark tries and errors instead of
    printing 'run fetch first'."""
    (tmp_path / "frames").mkdir()
    tifffile.imwrite(tmp_path / "frames" / "frame0000.tif",
                     np.zeros((4, 4), dtype=np.uint8))
    reg = write_registry(
        tmp_path,
        minimal_entry(
            id="half",
            movie={"kind": "frame-directory", "path": "frames", "glob": "*.tif"},
            ground_truth="trackmate-xml",
            ground_truth_path="frames/_Tracks.xml",
        ),
    )
    assert ds.is_available("half", dest=tmp_path, registry=reg) is False
    (tmp_path / "frames" / "_Tracks.xml").write_text(TRACKMATE_SIMPLE)
    assert ds.is_available("half", dest=tmp_path, registry=reg) is True


def test_extraction_survives_a_leftover_staging_directory(tmp_path, monkeypatch):
    """An interrupted unpack leaves a .part directory; the next run must clear
    it rather than trip over it or treat it as complete."""
    import zipfile

    reg = write_registry(
        tmp_path,
        minimal_entry(
            bytes=None, filename="a.zip",
            archive={"format": "zip", "extract_dir": "unz"},
            movie={"kind": "file", "path": "unz/inner.txt"},
        ),
    )
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as zf:
        zf.writestr("inner.txt", "hello")
    stale = tmp_path / "unz.part"
    stale.mkdir()
    (stale / "junk.txt").write_text("half an extraction")

    monkeypatch.setattr(ds, "_download", lambda *a, **k: pytest.fail("no network"))
    ds.fetch("unit-test-entry", dest=tmp_path, registry=reg, quiet=True)
    assert (tmp_path / "unz" / "inner.txt").read_text() == "hello"
    assert (stale / "junk.txt").read_text() == "half an extraction"
    assert not (tmp_path / "unz" / "junk.txt").exists()


def test_load_explains_an_unresolved_archive_member(tmp_path):
    reg = write_registry(
        tmp_path, minimal_entry(id="mystery", movie={"kind": "unresolved", "path": None})
    )
    with pytest.raises(ds.DatasetError, match="has not been opened"):
        ds.load("mystery", dest=tmp_path, fetch_if_missing=False, registry=reg)


def test_load_refuses_something_that_is_not_a_movie(tmp_path):
    reg = write_registry(
        tmp_path, minimal_entry(id="yolo", movie={"kind": "not-a-movie", "path": None})
    )
    with pytest.raises(ds.DatasetError, match="not a movie"):
        ds.load("yolo", dest=tmp_path, fetch_if_missing=False, registry=reg)


def test_load_says_to_fetch_when_the_file_is_absent(tmp_path):
    reg = write_registry(tmp_path, minimal_entry())
    with pytest.raises(ds.DatasetError, match="fetch"):
        ds.load("unit-test-entry", dest=tmp_path, fetch_if_missing=False, registry=reg)


# --------------------------------------------------------------------------- #
# 9. loading pixels
# --------------------------------------------------------------------------- #


def _write_frame_dir(tmp_path, n=4, shape=(8, 9)):
    d = tmp_path / "frames"
    d.mkdir()
    for i in range(n):
        tifffile.imwrite(d / f"frame{i:04d}.tif",
                         np.full(shape, i, dtype=np.uint8))
    return d


def test_frame_directory_stacks_in_filename_order(tmp_path):
    d = _write_frame_dir(tmp_path)
    array, files = ds._stack_frame_directory(d, "frame*.tif")
    assert array.shape == (4, 8, 9)
    assert [int(a[0, 0]) for a in array] == [0, 1, 2, 3]


def test_frame_directory_refuses_mismatched_shapes(tmp_path):
    d = _write_frame_dir(tmp_path, n=2)
    tifffile.imwrite(d / "frame0002.tif", np.zeros((4, 4), dtype=np.uint8))
    with pytest.raises(ds.DatasetError, match="must agree"):
        ds._stack_frame_directory(d, "frame*.tif")


def test_a_damaged_frame_is_an_answer_and_the_datasets_command_exits_3(tmp_path, monkeypatch, capsys):
    from mtrack.io import ANSWER_EXIT_STATUS, MovieAnswer

    d = _write_frame_dir(tmp_path, n=3)
    (d / "frame0001.tif").write_bytes(b"not a tiff")
    with pytest.raises(MovieAnswer, match="frame0001.tif is not a TIFF image") as caught:
        ds._stack_frame_directory(d, "frame*.tif")
    assert caught.value.kind == "unreadable"

    def stack_it(_args):
        ds._stack_frame_directory(d, "frame*.tif")
        return 0

    monkeypatch.setattr(ds, "_cmd_info", stack_it)
    assert ds.main(["info", "any"]) == ANSWER_EXIT_STATUS
    captured = capsys.readouterr()
    assert captured.err.splitlines()[-1].startswith("error: frame0001.tif is not a TIFF image")
    assert "Traceback" not in captured.err


def test_frame_directory_reports_an_empty_match(tmp_path):
    d = _write_frame_dir(tmp_path)
    with pytest.raises(ds.DatasetError, match="No files matching"):
        ds._stack_frame_directory(d, "nothing*.tif")


def test_registry_calibration_is_applied_when_the_file_has_none(tmp_path):
    """The core promise: a number that exists only in deposit prose survives."""
    _write_frame_dir(tmp_path)
    reg = write_registry(
        tmp_path,
        minimal_entry(
            id="cal",
            movie={"kind": "frame-directory", "path": "frames", "glob": "frame*.tif"},
            calibration={"pixel_size_um": 0.043, "frame_interval_s": 2.0,
                         "source": "deposit-prose", "note": "from the landing page"},
        ),
    )
    m = ds.load("cal", dest=tmp_path, fetch_if_missing=False, registry=reg)
    assert m.frames.shape == (4, 8, 9)
    assert m.calib.pixel_size_um == 0.043
    assert m.calib.frame_interval_s == 2.0
    assert m.calib.source == "user"
    assert m.meta.filename == "frames"


@pytest.mark.skipif(
    not CIL_40366.exists(),
    reason="CIL:40366 is gitignored and not present",
)
def test_cil_40366_loads_at_its_registered_shape_with_half_known_calibration():
    """The asymmetric-calibration case, checked against real pixels.

    CIL:40366 supplies a verified 2 s interval and *no* pixel size. The movie
    must carry the real interval while still reporting ``assumed`` — a
    half-known calibration is not a user-supplied one, and labelling it ``user``
    would present an invented spatial scale as if the depositor had stated it.
    """
    m = ds.load("cil-40366-eb1", fetch_if_missing=False)

    assert m.n_frames == 93
    assert m.frames.shape[1:] == (515, 650)
    assert m.calib.frame_interval_s == 2.0, "the deposit's verified interval must survive"
    assert m.calib.source == "assumed", (
        "pixel size is unknown, so the calibration must stay flagged even though "
        "the interval is real"
    )
    assert m.calib.pixel_size_source == "assumed"
    assert m.calib.frame_interval_source == "user"


def test_registry_channel_selection_reaches_the_loader(tmp_path):
    """``movie.channel`` must actually select a channel, not merely be recorded.

    SSBD:11740 stores 37 timepoints x 2 channels, and the comet signal is the
    *second* channel — the first is an mCherry tight-junction marker. The
    registry declaring ``channel: 1`` is worthless if ``load()`` drops it on the
    way to ``load_movie``, whose default is channel 0: the movie arrives
    successfully, at the right shape, with the right frame count, showing the
    wrong protein. Nothing downstream can detect that. This fixture gives each
    channel a constant, distinguishable value so the returned pixels name which
    channel was read.
    """
    path = tmp_path / "two_colour.tif"
    arr = np.zeros((5, 2, 8, 9), dtype=np.uint16)
    arr[:, 0, :, :] = 100  # decoy: the junction marker
    arr[:, 1, :, :] = 900  # wanted: the EB comets
    tifffile.imwrite(path, arr, imagej=True, metadata={"axes": "TCYX"})

    reg = write_registry(
        tmp_path,
        minimal_entry(
            id="twoch",
            filename="two_colour.tif",
            movie={"kind": "file", "path": "two_colour.tif",
                   "axes": "TCYX", "channel": 1},
        ),
    )
    m = ds.load("twoch", dest=tmp_path, fetch_if_missing=False, registry=reg)

    assert m.frames.shape == (5, 8, 9), "channels must be selected, never merged"
    assert m.meta.channel == 1, f"registry asked for channel 1, loader read {m.meta.channel}"
    assert int(m.frames.mean()) == 900, (
        f"got channel value {int(m.frames.mean())}: 100 means the registry's "
        "channel selection was silently ignored and the wrong protein was loaded"
    )


def test_no_registry_calibration_leaves_the_result_flagged_assumed(tmp_path):
    _write_frame_dir(tmp_path)
    reg = write_registry(
        tmp_path,
        minimal_entry(
            id="nocal",
            movie={"kind": "frame-directory", "path": "frames", "glob": "frame*.tif"},
        ),
    )
    m = ds.load("nocal", dest=tmp_path, fetch_if_missing=False, registry=reg)
    assert m.calib.source == "assumed"


@needs_eb1
def test_real_eb1_movie_loads_at_the_recorded_shape():
    m = ds.load("zenodo-14043236-eb1-test", fetch_if_missing=False)
    assert m.frames.shape == (34, 352, 288)
    assert m.calib.source == "assumed"  # nothing in the file, nothing in the deposit


@pytest.mark.skipif(
    not (DATA / "llcpk1_apoptotic.tif").exists(),
    reason="calibration-trap stack not fetched",
)
def test_the_registry_supplies_what_the_file_cannot_on_the_calibration_trap():
    """Zenodo 6850280 is the case the registry exists for.

    The 167 "slices" at 0.0033 inch spacing are not a believable optical
    section, but that does not prove they are time: an uncalibrated volume has
    the same header. Direct loading therefore refuses the ambiguity. The
    registry states ``axes: "TYX"`` from the deposit evidence; asking for
    ``ZYX`` still collapses the movie to one frame, so the axis question is real
    and the registry answers it rather than relying on a guess.

    What no heuristic can recover is the **calibration**: 43 nm/px and 2 s exist
    only in the deposit's prose, and a direct load is still stuck at the 0.1
    µm/px default with ``source == "assumed"``."""
    from mtrack.io import load_movie

    with pytest.raises(ValueError, match="ambiguous ImageJ axis interpretation"):
        load_movie(DATA / "llcpk1_apoptotic.tif", compute_hash=False)
    direct = load_movie(
        DATA / "llcpk1_apoptotic.tif", compute_hash=False, axes="TYX"
    )
    assert direct.calib.source == "assumed"
    assert direct.calib.pixel_size_um == 0.1
    assert direct.calib.frame_interval_s == 1.0
    # The axis question is genuinely ambiguous in the file, not settled by it.
    assert load_movie(DATA / "llcpk1_apoptotic.tif", compute_hash=False,
                      axes="ZYX").n_frames == 1

    viaregistry = ds.load("zenodo-6850280-llcpk1-apoptotic", fetch_if_missing=False)
    assert viaregistry.n_frames == 167
    assert viaregistry.meta.dtype == "uint8"
    assert viaregistry.calib.pixel_size_um == 0.043
    assert viaregistry.calib.frame_interval_s == 2.0
    assert viaregistry.calib.source == "user"


def test_live_llcpk1_registry_matches_the_verified_tiff_receipt():
    entry = ds.get_dataset("zenodo-6850280-llcpk1-live")
    assert entry["bytes"] == 220_472_787
    assert entry["sha256"] == (
        "4687ed4d8e2e16272a2a81f058835d9fc9c3bed69f161fbc96b86cabdff3a79a"
    )
    assert entry["n_frames"] == 167
    assert entry["shape_yx"] == [1100, 1200]
    assert entry["dtype"] == "uint8"
    assert entry["movie"]["axes"] == "TYX"
    assert entry["calibration"]["pixel_size_um"] == 0.043
    assert entry["calibration"]["frame_interval_s"] == 2.0
    assert entry["attribution"] == (
        '"Live-cell imaging of LLC-PK1 cells microtubule dynamics" by '
        "Alejandro Linares, DOI 10.5281/zenodo.6850280, licensed CC BY 4.0."
    )


# --------------------------------------------------------------------------- #
# 10. the curation loop
# --------------------------------------------------------------------------- #


def test_register_curated_makes_a_curated_file_a_benchmark_dataset(tmp_path):
    """fetch -> track -> curate -> export -> REGISTER -> standing benchmark."""
    data = tmp_path / "data"
    (data / "curated").mkdir(parents=True)
    gt_file = data / "curated" / "eb1_test.groundtruth.json"
    gt_file.write_text(json.dumps(curated_doc(n_tracks=3, n_points=4)))

    reg = write_registry(
        tmp_path,
        minimal_entry(
            id="movie",
            licence="CC-BY-4.0",
            movie={"kind": "frame-directory", "path": "frames", "glob": "*.tif"},
            tags=["microtubule", "real-optics"],
        ),
    )
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        entry = ds.register_curated(
            "movie-curated", gt_file, source_dataset="movie",
            curated_by="tester", curated_on="2026-07-24", registry=reg,
        )
    finally:
        del os.environ["MTRACK_DATA_DIR"]

    assert entry["ground_truth"] == "mtrack-curated"
    assert entry["ground_truth_path"] == "curated/eb1_test.groundtruth.json"
    assert entry["ground_truth_counts"] == {"tracks": 3, "detections": 12}
    assert entry["curated_from"] == "movie"
    # The licence is inherited: curating tracks creates no rights over someone
    # else's pixels.
    assert entry["licence"] == "CC-BY-4.0"
    assert entry["licence_tier"] == "permissive"
    assert "curated" in entry["tags"] and "microtubule" in entry["tags"]

    # ...and it is now a first-class benchmark dataset.
    ids = [e["id"] for e in ds.list_datasets(has_ground_truth=True, registry=reg)]
    assert "movie-curated" in ids
    assert [e["id"] for e in ds.list_datasets(benchmark=True, registry=reg)] == [
        "movie-curated"
    ]


def test_register_curated_writes_a_registry_that_still_validates(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    gt_file = data / "c.groundtruth.json"
    gt_file.write_text(json.dumps(curated_doc()))
    reg = write_registry(tmp_path, minimal_entry())
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        ds.register_curated("curated-1", gt_file, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]
    ds.validate_registry(json.loads(reg.read_text()), where=str(reg))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock regression")
def test_concurrent_curated_registrations_preserve_every_entry(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    gt_file = data / "truth.json"
    gt_file.write_text(json.dumps(curated_doc()), encoding="utf-8")
    registry = write_registry(tmp_path, minimal_entry(id="base"))
    script = """
import sys
import time
from pathlib import Path
from mtrack.datasets import register_curated

root = Path(sys.argv[1])
dataset_id = sys.argv[2]
while not (root / "start").exists():
    time.sleep(0.005)
register_curated(
    dataset_id,
    root / "data" / "truth.json",
    registry=root / "registry.json",
)
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.fspath(Path(ds.__file__).resolve().parents[1])
    env["MTRACK_DATA_DIR"] = os.fspath(data)
    expected = {f"concurrent-{index}" for index in range(8)}
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, os.fspath(tmp_path), dataset_id],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for dataset_id in sorted(expected)
    ]
    (tmp_path / "start").write_text("go", encoding="utf-8")
    outcomes = [
        (process.communicate(timeout=30), process.returncode)
        for process in processes
    ]

    assert all(returncode == 0 for (_streams, returncode) in outcomes), outcomes
    document = json.loads(registry.read_text(encoding="utf-8"))
    registered = {entry["id"] for entry in document["datasets"]}
    assert registered == {"base", *expected}
    ds.validate_registry(document, where=os.fspath(registry))


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_register_curated_replaces_link_leaf_without_touching_victim(
    tmp_path, monkeypatch, link_kind
):
    data = tmp_path / "data"
    data.mkdir()
    gt_file = data / "truth.json"
    gt_file.write_text(json.dumps(curated_doc()))

    registry_leaf = write_registry(tmp_path, minimal_entry(id="movie"))
    victim = tmp_path / "registry-victim.json"
    registry_leaf.replace(victim)
    before = victim.read_bytes()
    if link_kind == "symlink":
        registry_leaf.symlink_to(victim)
    else:
        os.link(victim, registry_leaf)
    monkeypatch.setenv("MTRACK_DATA_DIR", str(data))

    ds.register_curated("curated-safe", gt_file, registry=registry_leaf)

    assert victim.read_bytes() == before
    assert not registry_leaf.is_symlink()
    assert registry_leaf.stat().st_ino != victim.stat().st_ino
    assert any(e["id"] == "curated-safe" for e in ds.load_registry(registry_leaf))


def test_register_curated_preserves_registry_on_serialization_or_write_failure(
    tmp_path, monkeypatch
):
    data = tmp_path / "data"
    data.mkdir()
    gt_file = data / "truth.json"
    gt_file.write_text(json.dumps(curated_doc()))
    registry_leaf = write_registry(tmp_path, minimal_entry(id="movie"))
    before = registry_leaf.read_bytes()
    monkeypatch.setenv("MTRACK_DATA_DIR", str(data))

    with pytest.raises(TypeError):
        ds.register_curated(
            "serialization-fails",
            gt_file,
            curated_by=object(),
            registry=registry_leaf,
        )
    assert registry_leaf.read_bytes() == before

    from mtrack import io

    def fail_write(*_args, **_kwargs):
        raise OSError("injected atomic write failure")

    monkeypatch.setattr(io, "_atomic_write_bytes", fail_write)
    with pytest.raises(OSError, match="injected atomic write failure"):
        ds.register_curated("write-fails", gt_file, registry=registry_leaf)
    assert registry_leaf.read_bytes() == before


def test_register_curated_preserves_one_known_calibration_axis(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    document = curated_doc()
    document["source"].update(
        calibration_source="assumed",
        pixel_size_calibration_source="user",
        frame_interval_calibration_source="assumed",
    )
    gt_file = data / "partial.groundtruth.json"
    gt_file.write_text(json.dumps(document))
    reg = write_registry(tmp_path)
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        entry = ds.register_curated("partial", gt_file, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]

    assert entry["calibration"]["pixel_size_um"] == pytest.approx(0.107)
    assert entry["calibration"]["frame_interval_s"] is None
    assert entry["calibration"]["source"] == "curated"


def test_register_curated_refuses_to_overwrite_an_existing_id(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    gt_file = data / "c.groundtruth.json"
    gt_file.write_text(json.dumps(curated_doc()))
    reg = write_registry(tmp_path, minimal_entry(id="taken"))
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        with pytest.raises(ds.DatasetError, match="already in"):
            ds.register_curated("taken", gt_file, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]


def test_register_curated_refuses_a_file_outside_the_data_directory(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "elsewhere.groundtruth.json"
    outside.write_text(json.dumps(curated_doc()))
    reg = write_registry(tmp_path, minimal_entry())
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        with pytest.raises(ds.DatasetError, match="outside the data directory"):
            ds.register_curated("c", outside, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]


def test_register_curated_rejects_a_malformed_export_before_writing(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bad = data / "bad.json"
    bad.write_text(json.dumps({"schema": "nope", "tracks": []}))
    reg = write_registry(tmp_path, minimal_entry())
    before = reg.read_text()
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        with pytest.raises(ds.DatasetError):
            ds.register_curated("c", bad, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]
    assert reg.read_text() == before, "a failed registration must not write"


def test_the_whole_curation_loop_works_against_the_real_curation_module(tmp_path):
    """fetch -> track -> curate -> export -> register -> benchmark, using
    ``mtrack.curation``'s actual writer rather than a hand-built fixture. This
    is the interop point where the two modules could silently drift apart."""
    curation = pytest.importorskip("mtrack.curation")
    from mtrack import validate
    from mtrack.types import POINT_COLUMNS, SourceMeta, empty_frame
    from mtrack.types import SEGMENT_COLUMNS

    import pandas as pd

    points = pd.DataFrame(
        [
            {"track_id": t, "frame": f, "y_px": 10.0 + t + f,
             "x_px": 20.0 + 2 * t, "det_id": -1, "gap": f == 2}
            for t in range(3)
            for f in range(5)
        ]
    )[list(POINT_COLUMNS)]
    gt_in = GroundTruth(
        source=SourceMeta(filename="eb1.tif", n_frames=5, height_px=64, width_px=64),
        calib=Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user"),
        points=points,
        segments=empty_frame(SEGMENT_COLUMNS),
    )

    data = tmp_path / "data"
    (data / "curated").mkdir(parents=True)
    export = data / "curated" / "eb1.groundtruth.json"
    curation.write_groundtruth(gt_in, export)

    reg = write_registry(tmp_path)
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        entry = ds.register_curated("eb1-curated", export, curated_on="2026-07-24",
                                    registry=reg)
        gt_out = ds.load_ground_truth("eb1-curated", dest=data, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]

    assert entry["ground_truth_counts"] == {"tracks": 3, "detections": 15}
    assert gt_out.n_tracks == 3 and len(gt_out.points) == 15
    assert gt_out.calib.pixel_size_um == 0.107
    assert gt_out.params["reference_kind"] == "human-curated"
    # Interpolated points survive the round trip: a human affirmed the
    # trajectory, not the measurement, and a localisation score should know.
    assert int(gt_out.points["gap"].sum()) == 3
    # ...and it is immediately scorable, which is what "first-class benchmark
    # dataset" has to mean.
    sc = validate.score(gt_out.points, gt_out)
    assert sc["recall"] == 1.0 and sc["localisation_rmse_px"] == 0.0


def test_a_curated_dataset_round_trips_through_load_ground_truth(tmp_path):
    data = tmp_path / "data"
    (data / "curated").mkdir(parents=True)
    gt_file = data / "curated" / "c.groundtruth.json"
    gt_file.write_text(json.dumps(curated_doc(n_tracks=2, n_points=3)))
    reg = write_registry(tmp_path)
    os.environ["MTRACK_DATA_DIR"] = str(data)
    try:
        ds.register_curated("curated-1", gt_file, registry=reg)
        gt = ds.load_ground_truth("curated-1", dest=data, registry=reg)
    finally:
        del os.environ["MTRACK_DATA_DIR"]
    assert isinstance(gt, GroundTruth)
    assert (gt.n_tracks, len(gt.points)) == (2, 6)
    assert gt.params["dataset_id"] == "curated-1"
    assert gt.source.z_reduction == "max"
    assert gt.source.axes_override == "TZYX"


# --------------------------------------------------------------------------- #
# 11. scoring integration — a parsed reference is usable by mtrack.validate
# --------------------------------------------------------------------------- #


def test_a_parsed_reference_scores_against_itself_perfectly(tmp_path):
    """A ground truth this module produces must be a valid input to
    mtrack.validate.score — otherwise the benchmark cannot use it."""
    from mtrack import validate

    p = tmp_path / "_Tracks.xml"
    p.write_text(TRACKMATE_SIMPLE)
    gt = ds.read_trackmate_xml(p)
    sc = validate.score(gt.points, gt)
    assert sc["recall"] == 1.0
    assert sc["precision"] == 1.0
    assert sc["localisation_rmse_px"] == 0.0


def test_scoring_a_reference_with_empty_segments_does_not_crash(tmp_path):
    """Real references carry no dynamic-instability segments; the biology block
    must degrade to NaN rather than raise."""
    from mtrack import validate

    p = tmp_path / "gt.xml"
    p.write_text(ISBI_XML)
    gt = ds.read_isbi_xml(p)
    assert gt.segments.empty
    sc = validate.score(gt.points, gt)
    assert sc["counts"]["n_gt_points"] == 3

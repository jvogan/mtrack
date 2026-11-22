"""Filesystem-safety regressions for the local profiling harness."""

from __future__ import annotations

import json
import os

import pytest

from scripts import profile_demo


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_profile_record_replaces_link_leaf_without_touching_victim(
    tmp_path, link_kind
):
    victim = tmp_path / "unrelated.json"
    victim.write_text("keep me\n", encoding="utf-8")
    output = tmp_path / "mtrack-profile-demo-latest.json"
    if link_kind == "symlink":
        output.symlink_to(victim)
    else:
        os.link(victim, output)

    record = {"schema": "mtrack.profile-demo.v1", "runs": [1, 2, 3]}
    profile_demo.atomic_write_record(output, record)

    assert victim.read_text(encoding="utf-8") == "keep me\n"
    assert not output.is_symlink()
    assert not output.samefile(victim)
    assert json.loads(output.read_text(encoding="utf-8")) == record


def test_profile_record_serializes_before_replacing_existing_output(tmp_path):
    output = tmp_path / "mtrack-profile-demo-latest.json"
    output.write_text("existing\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Out of range float"):
        profile_demo.atomic_write_record(output, {"invalid": float("nan")})

    assert output.read_text(encoding="utf-8") == "existing\n"
    assert list(tmp_path.iterdir()) == [output]

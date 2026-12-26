"""The seal format has one physical record per relative path."""
from hashlib import sha256
import os

import pytest

from anaconda_harness import rsi
from tests.test_rsi_focus import planning


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
@pytest.mark.parametrize("order", ["old,new", "new,old", "new,new"])
def test_a_second_entry_for_the_same_file_invalidates_the_seal(tmp_path, order, eol):
    source = tmp_path / "cálculo  total.py"
    source.write_bytes(b"x = 1\n")
    manifest = rsi.seal_dataset(tmp_path)
    old, = manifest.read_bytes().splitlines()
    source.write_bytes(b"x = 2\n")
    new, = rsi.seal_dataset(tmp_path).read_bytes().splitlines()
    assert old != new
    lines = {"old": old, "new": new}
    manifest.write_bytes(eol.join(lines[key] for key in order.split(",")) + eol)
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(tmp_path)
    manifest.write_bytes(new + eol)
    assert rsi.verify_seal(tmp_path) == sha256(new + eol).hexdigest()


@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n"])
def test_an_unrepresentable_path_leaves_the_previous_manifest_intact(tmp_path, monkeypatch, separator):
    source = tmp_path / "sample.py"
    source.write_bytes(b"x = 1\n")
    manifest = rsi.seal_dataset(tmp_path)
    saved = manifest.read_bytes()
    name = f"example{separator}part.py"
    if os.name == "nt":  # Windows cannot create this name on disk.
        files = rsi._dataset_files(tmp_path)
        monkeypatch.setattr(rsi, "_dataset_files", lambda _: {**files, name: files[source.name]})
    else:
        (tmp_path / name).write_bytes(source.read_bytes())
    with pytest.raises(rsi.IntegrityViolation):
        rsi.seal_dataset(tmp_path)
    assert manifest.read_bytes() == saved


def test_preview_stops_before_planning_if_only_the_last_entry_matches(planning):
    repo, profile, prepare, _ = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    source = dev / "sample.py"
    source.write_bytes(b"x = 1\n")
    manifest = rsi.seal_dataset(dev)
    old = manifest.read_bytes()
    source.write_bytes(b"x = 2\n")
    current = rsi.seal_dataset(dev).read_bytes()
    manifest.write_bytes(old + current)
    assert rsi.main_cli(["cycle", "--preview", "--repo", str(repo), "--scope", "pkg",
                         "--dev-set", str(dev), "--ledger-dir", str(profile)]) == 1
    prepare.assert_not_called()
    rsi.execute_cycle.assert_not_called()
    rsi.implementation.send.assert_not_called()
    assert not profile.exists()

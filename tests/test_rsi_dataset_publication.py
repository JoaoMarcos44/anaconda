"""Resealing must not replace the last usable dataset manifest on incomplete reads or writes."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import rsi


def test_empty_directory_cannot_replace_a_known_dataset(tmp_path):
    source = tmp_path / "sample.txt"
    source.write_bytes(b"example")
    manifest = rsi.seal_dataset(tmp_path)
    previous = manifest.read_bytes()
    source.unlink()
    with pytest.raises(rsi.IntegrityViolation):
        rsi.seal_dataset(tmp_path)
    assert manifest.read_bytes() == previous
    manifest.write_bytes(b"")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(tmp_path)


@pytest.mark.parametrize("operation", ["verify", "seal"])
def test_unreadable_subtree_is_not_treated_as_empty(tmp_path, monkeypatch, operation):
    (tmp_path / "example.txt").write_bytes(b"plain")
    manifest = rsi.seal_dataset(tmp_path)
    previous = manifest.read_bytes()
    unseen = tmp_path / "sub"
    unseen.mkdir()
    (unseen / "case.py").write_bytes(b"changed")
    refused = []

    def deny_subtree(listing):
        def fail(directory):
            if not isinstance(directory, int) and Path(directory) == unseen:
                refused.append(directory)
                raise PermissionError("SYNTHETIC_SCAN_FAILURE")
            return listing(directory)
        return fail

    with monkeypatch.context() as patch:
        # Path.iterdir uses listdir in Python 3.12 and scandir in 3.13+.
        for name in ("listdir", "scandir"):
            patch.setattr(os, name, deny_subtree(getattr(os, name)))
        with pytest.raises(rsi.IntegrityViolation) as error:
            (rsi.verify_seal if operation == "verify" else rsi.seal_dataset)(tmp_path)
    assert refused and "SYNTHETIC_SCAN_FAILURE" not in str(error.value)
    assert manifest.read_bytes() == previous


@pytest.mark.parametrize("step", ["fsync", "replace"])
@pytest.mark.parametrize("original", [True, False])
def test_write_failure_cannot_publish_partial_records_or_leave_a_temporary_file(tmp_path, monkeypatch, step, original):
    source = tmp_path / "dados.txt"
    source.write_bytes(b"first")
    manifest = tmp_path / rsi.MANIFEST
    old = rsi.seal_dataset(tmp_path).read_bytes() if original else None
    source.write_bytes(b"second")
    before = set(tmp_path.iterdir())
    actions = []

    def fail(*args, **kwargs):
        actions.append(step)
        raise OSError("SYNTHETIC_WRITE_FAILURE")

    with monkeypatch.context() as patch:
        patch.setattr(os, step, fail)
        with pytest.raises(rsi.IntegrityViolation) as error:
            rsi.seal_dataset(tmp_path)
    assert actions and "SYNTHETIC_WRITE_FAILURE" not in str(error.value)
    assert set(tmp_path.iterdir()) == before
    assert (manifest.read_bytes() if manifest.exists() else None) == old
    assert source.read_bytes() == b"second"
    new = rsi.seal_dataset(tmp_path).read_bytes()
    assert new != old and rsi.verify_seal(tmp_path) == sha256(new).hexdigest()


@pytest.mark.parametrize("change", ["edit", "add", "remove", "interrupt"])
def test_dataset_changes_while_publishing_leave_the_prior_manifest_alone(tmp_path, monkeypatch, change):
    case = tmp_path / "dados.txt"
    case.write_bytes(b"first")
    manifest = rsi.seal_dataset(tmp_path)
    old = manifest.read_bytes()
    case.write_bytes(b"second")
    extra = tmp_path / "new.txt"
    sync = os.fsync
    calls = []

    def save(fd):
        calls.append(change)
        sync(fd)
        if change == "edit":
            case.write_bytes(b"last")
        elif change == "add":
            extra.write_bytes(b"new")
        elif change == "remove":
            case.unlink()
        else:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", save)
        with pytest.raises(KeyboardInterrupt if change == "interrupt" else rsi.IntegrityViolation):
            rsi.seal_dataset(tmp_path)
    assert calls == [change] and manifest.read_bytes() == old
    remaining = {manifest}
    if change == "add":
        assert extra.read_bytes() == b"new"
        remaining.add(extra)
    if change != "remove":
        remaining.add(case)
        assert case.read_bytes() == (b"last" if change == "edit" else b"second")
    assert set(tmp_path.iterdir()) == remaining


def test_repeated_seals_preserve_the_bytes_and_every_nested_name(tmp_path):
    (tmp_path / "first").mkdir()
    (tmp_path / "first" / rsi.MANIFEST).write_bytes(b"nested")
    (tmp_path / "first.txt").write_bytes(b"x")
    (tmp_path / "first" / "ação  calma.txt").write_bytes(b"y")
    files = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    expected = "".join(f"{sha256(p.read_bytes()).hexdigest()}  {p.relative_to(tmp_path).as_posix()}{os.linesep}"
                       for p in files).encode()
    for _ in range(2):
        assert rsi.seal_dataset(tmp_path).read_bytes() == expected
        assert rsi.verify_seal(tmp_path) == sha256(expected).hexdigest()


def test_a_new_empty_directory_can_be_initialized_but_cannot_start_an_evaluation(tmp_path):
    for _ in range(2):
        manifest = rsi.seal_dataset(tmp_path)
        assert manifest.read_bytes() == os.linesep.encode()
        with pytest.raises(rsi.IntegrityViolation):
            rsi.verify_seal(tmp_path)
    (tmp_path / "case.txt").write_bytes(b"trial")
    actual = rsi.seal_dataset(tmp_path)
    assert rsi.verify_seal(tmp_path) == sha256(actual.read_bytes()).hexdigest()


def test_a_linked_directory_is_never_mistaken_for_an_empty_case(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "case.txt").write_bytes(b"sample")
    manifest = rsi.seal_dataset(dev)
    before = manifest.read_bytes()
    target = tmp_path / "other"
    target.mkdir()
    outside = target / "more.txt"
    outside.write_bytes(b"separate")
    link = dev / "another"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True, timeout=10)
        assert link.is_junction()
    else:
        link.symlink_to(target, target_is_directory=True)
        assert link.is_symlink()
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(dev)
    with pytest.raises(rsi.IntegrityViolation):
        rsi.seal_dataset(dev)
    assert manifest.read_bytes() == before
    assert outside.read_bytes() == b"separate"


def test_a_manifest_must_be_an_independent_regular_file(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "case.txt").write_bytes(b"first")
    manifest = rsi.seal_dataset(dev)
    original = manifest.read_bytes()
    other = tmp_path / "saved"
    other.hardlink_to(manifest)
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(dev)
    (dev / "case.txt").write_bytes(b"second")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.seal_dataset(dev)
    assert other.read_bytes() == manifest.read_bytes() == original


def test_a_concurrent_publish_is_not_lost_during_resealing(tmp_path, monkeypatch):
    case = tmp_path / "dados.txt"
    case.write_bytes(b"first")
    manifest = rsi.seal_dataset(tmp_path)
    case.write_bytes(b"last")
    concurrent = f"{sha256(b'last').hexdigest()}  dados.txt".encode()
    sync = os.fsync

    def publish_another_copy(fd):
        sync(fd)
        manifest.write_bytes(concurrent)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", publish_another_copy)
        with pytest.raises(rsi.IntegrityViolation):
            rsi.seal_dataset(tmp_path)
    assert set(tmp_path.iterdir()) == {case, manifest}
    assert manifest.read_bytes() == concurrent
    assert rsi.verify_seal(tmp_path) == sha256(concurrent).hexdigest()

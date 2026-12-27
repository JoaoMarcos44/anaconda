"""Read-only and path-free diagnostics for a previously sealed dataset."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import rsi_dataset


def seal(folder):
    return rsi_dataset.publish_manifest(folder, rsi_dataset.dataset_files(folder))


def test_inspect_counts_mixed_changes_without_exposing_data(tmp_path):
    unchanged = tmp_path / "private-unchanged.txt"
    changed = tmp_path / "private-changed.txt"
    removed = tmp_path / "private-removed.txt"
    for path in (unchanged, changed, removed):
        path.write_bytes(b"private-original-content")
    manifest = seal(tmp_path)
    original = manifest.read_bytes().rstrip(b"\r\n") + b"\r\n"
    manifest.write_bytes(original)
    changed.write_bytes(b"private-new-content")
    removed.unlink()
    (tmp_path / "private-added.txt").write_bytes(b"private-added-content")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "private-extra.txt").write_bytes(b"private-extra-content")
    before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    manifest_time = manifest.stat().st_mtime_ns

    report = rsi_dataset.inspect_dataset(tmp_path)

    assert report == {
        "manifest_sha256": sha256(original).hexdigest(), "files": 4,
        "unchanged": 1, "added": 2, "removed": 1, "modified": 1,
    }
    assert "private" not in str(report)
    assert manifest.read_bytes() == original and manifest.stat().st_mtime_ns == manifest_time
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == before
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.verify_seal(tmp_path)


def test_inspect_allows_all_recorded_files_to_be_removed(tmp_path):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    manifest = seal(tmp_path)
    original = manifest.read_bytes()
    first.unlink()
    second.unlink()
    assert rsi_dataset.inspect_dataset(tmp_path) == {
        "manifest_sha256": sha256(original).hexdigest(), "files": 0,
        "unchanged": 0, "added": 0, "removed": 2, "modified": 0,
    }
    assert manifest.read_bytes() == original
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.verify_seal(tmp_path)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b""])
def test_inspect_accepts_valid_manifest_bytes_and_unicode_paths(tmp_path, ending):
    case = tmp_path / "ação\u2028total.txt"
    case.write_bytes(b"case")
    manifest = seal(tmp_path)
    data = manifest.read_bytes().rstrip(b"\r\n") + ending
    manifest.write_bytes(data)
    assert rsi_dataset.inspect_dataset(tmp_path) == {
        "manifest_sha256": sha256(data).hexdigest(), "files": 1,
        "unchanged": 1, "added": 0, "removed": 0, "modified": 0,
    }


VALID = b"a" * 64


@pytest.mark.parametrize("data", [
    b"", b"\r\n", b"\xff", b"A" * 64 + b"  case.txt\n",
    b"g" * 64 + b"  case.txt\n", b"a" * 63 + b"  case.txt\n",
    b"a" * 65 + b"  case.txt\n", VALID + b" case.txt\n",
    VALID + b"\tcase.txt\n", VALID + b"  \n", VALID + b"  case\rpart\n",
    VALID + b"  case\npart\n", VALID + b"  case\n\n", VALID + b"  .\n",
    VALID + b"  ../outside\n", VALID + b"  /outside\n", VALID + b"  a//b\n",
    VALID + b"  MANIFESTO.sha256\n", VALID + b"  a\x00b\n",
    VALID + b"  case\n" + VALID + b"  case\n",
])
def test_inspect_rejects_malformed_manifest_without_disclosing_paths(tmp_path, data):
    (tmp_path / "private-case.txt").write_bytes(b"private-content")
    manifest = tmp_path / rsi_dataset.MANIFEST
    manifest.write_bytes(data)
    with pytest.raises(rsi_dataset.IntegrityViolation) as error:
        rsi_dataset.inspect_dataset(tmp_path)
    assert "private" not in str(error.value)
    assert manifest.read_bytes() == data


def test_inspect_rejects_missing_or_unreadable_manifest(tmp_path, monkeypatch):
    (tmp_path / "private-case.txt").write_bytes(b"case")
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.inspect_dataset(tmp_path)
    manifest = seal(tmp_path)
    read = Path.read_bytes

    def deny(path):
        if path == manifest:
            raise PermissionError("SYNTHETIC_PRIVATE_PATH")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", deny)
    with pytest.raises(rsi_dataset.IntegrityViolation) as error:
        rsi_dataset.inspect_dataset(tmp_path)
    assert "SYNTHETIC_PRIVATE_PATH" not in str(error.value)


def test_inspect_rejects_manifest_changed_while_hashing_data(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"original")
    manifest = seal(tmp_path)
    case.write_bytes(b"changed")
    original = manifest.read_bytes()
    digest = rsi_dataset._file_digest

    def change_manifest(path):
        result = digest(path)
        manifest.write_bytes(b"concurrent manifest")
        return result

    monkeypatch.setattr(rsi_dataset, "_file_digest", change_manifest)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.inspect_dataset(tmp_path)
    assert manifest.read_bytes() != original


@pytest.mark.parametrize("check", [rsi_dataset.inspect_dataset, rsi_dataset.verify_seal])
def test_rejects_identical_manifest_replaced_during_scan(tmp_path, monkeypatch, check):
    case = tmp_path / "case.txt"
    case.write_bytes(b"case")
    manifest = seal(tmp_path)
    original = manifest.read_bytes()
    replacement = tmp_path.parent / (tmp_path.name + "-replacement")
    replacement.write_bytes(original)
    digest = rsi_dataset._file_digest
    replaced = []

    def replace_manifest(path):
        result = digest(path)
        os.replace(replacement, manifest)
        replaced.append(True)
        return result

    monkeypatch.setattr(rsi_dataset, "_file_digest", replace_manifest)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        check(tmp_path)
    assert replaced == [True] and manifest.read_bytes() == original


@pytest.mark.parametrize("root", ["missing", "file"])
def test_inspect_rejects_invalid_dataset_root(tmp_path, root):
    target = tmp_path / "private-root"
    if root == "file":
        target.write_bytes(b"not a directory")
    with pytest.raises(rsi_dataset.IntegrityViolation) as error:
        rsi_dataset.inspect_dataset(target)
    assert "private-root" not in str(error.value)


def test_inspect_rejects_a_root_symlink(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "case.txt").write_bytes(b"case")
    seal(target)
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink creation is unavailable")
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.inspect_dataset(link)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_inspect_rejects_a_root_junction(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "case.txt").write_bytes(b"case")
    seal(target)
    link = tmp_path / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   capture_output=True, check=True, timeout=10)
    assert link.is_junction()
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.inspect_dataset(link)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
@pytest.mark.parametrize("stage", ["data", "manifest"])
def test_inspect_rejects_root_replaced_by_junction_during_scan(tmp_path, monkeypatch, stage):
    root = tmp_path / "root"
    root.mkdir()
    (root / "case.txt").write_bytes(b"case")
    seal(root)
    moved = tmp_path / "moved"
    def replace_root():
        os.rename(root, moved)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root), str(moved)],
                       capture_output=True, check=True, timeout=10)

    digest = rsi_dataset._file_digest
    read = Path.read_bytes
    reads = []

    def hash_file(path):
        result = digest(path)
        if stage == "data":
            replace_root()
        return result

    def read_manifest(path):
        result = read(path)
        reads.append(path)
        if stage == "manifest" and len(reads) == 2:
            replace_root()
        return result

    monkeypatch.setattr(rsi_dataset, "_file_digest", hash_file)
    monkeypatch.setattr(Path, "read_bytes", read_manifest)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.inspect_dataset(root)
    assert root.is_junction()


def test_both_views_recognize_a_legacy_cr_only_record_separator(tmp_path):
    (tmp_path / "case.txt").write_bytes(b"case")
    manifest = seal(tmp_path)
    data = manifest.read_bytes().rstrip(b"\r\n") + b"\r"
    manifest.write_bytes(data)
    assert rsi_dataset.verify_seal(tmp_path) == sha256(data).hexdigest()
    assert rsi_dataset.inspect_dataset(tmp_path)["unchanged"] == 1

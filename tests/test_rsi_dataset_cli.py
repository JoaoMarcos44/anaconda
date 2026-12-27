"""Local dataset preparation for the RSI command-line entry point."""
import errno
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from anaconda_harness import rsi_dataset


def test_prepare_creates_and_verifies_a_manifest(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "case.txt").write_bytes(b"case data")
    digest = rsi_dataset.prepare_dataset(tmp_path)
    manifest = tmp_path / rsi_dataset.MANIFEST
    assert digest == sha256(manifest.read_bytes()).hexdigest() == rsi_dataset.verify_seal(tmp_path)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_prepare_uses_identical_bytes_across_platforms(tmp_path, monkeypatch, ending):
    # Path order and the host's native line ending must not affect a new CLI seal.
    files = {"z.txt": b"one\r\n", "Zebra/ação.py": b"two\n", "Zebra.txt": b"three"}
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    expected = "".join(f"{sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)).encode()
    monkeypatch.setattr(os, "linesep", ending)
    manifest = tmp_path / rsi_dataset.MANIFEST
    for replace in (False, True):
        digest = rsi_dataset.prepare_dataset(tmp_path, replace=replace)
        assert manifest.read_bytes() == expected
        assert digest == sha256(expected).hexdigest() == rsi_dataset.verify_seal(tmp_path)
        assert all((tmp_path / name).read_bytes() == data for name, data in files.items())


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_existing_valid_seal_is_idempotent_and_keeps_exact_bytes(tmp_path, ending):
    (tmp_path / "case.txt").write_bytes(b"case data")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    original = manifest.read_bytes().rstrip(b"\r\n") + ending
    manifest.write_bytes(original)
    before = manifest.stat()
    assert rsi_dataset.prepare_dataset(tmp_path) == sha256(original).hexdigest()
    assert manifest.read_bytes() == original
    assert manifest.stat().st_mtime_ns == before.st_mtime_ns


def test_existing_valid_seal_hashes_each_data_file_once(tmp_path, monkeypatch):
    cases = [tmp_path / "first.txt", tmp_path / "second.txt"]
    for index, case in enumerate(cases):
        case.write_bytes(bytes([index]))
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    expected = sha256(manifest.read_bytes()).hexdigest()
    digest = rsi_dataset._file_digest
    reads = []

    def count(path):
        reads.append(path)
        return digest(path)

    monkeypatch.setattr(rsi_dataset, "_file_digest", count)
    assert rsi_dataset.prepare_dataset(tmp_path) == expected
    assert sorted(reads) == sorted(cases)


def test_replace_checks_only_the_new_seal(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    original = manifest.read_bytes()
    case.write_bytes(b"new")
    verify = rsi_dataset.verify_seal
    checked = []

    def check_new_only(folder):
        assert manifest.read_bytes() != original
        checked.append(True)
        return verify(folder)

    monkeypatch.setattr(rsi_dataset, "verify_seal", check_new_only)
    assert rsi_dataset.prepare_dataset(tmp_path, replace=True) == sha256(manifest.read_bytes()).hexdigest()
    assert checked == [True]


@pytest.mark.parametrize("broken", ["changed", "malformed", "duplicate"])
def test_broken_seal_requires_explicit_replace(tmp_path, broken):
    case = tmp_path / "case.txt"
    case.write_bytes(b"before")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    if broken == "changed":
        case.write_bytes(b"after")
    elif broken == "malformed":
        manifest.write_bytes(b"\xff")
    else:
        data = manifest.read_bytes()
        manifest.write_bytes(data + data)
    original = manifest.read_bytes()
    with pytest.raises(rsi_dataset.IntegrityViolation, match="--replace"):
        rsi_dataset.prepare_dataset(tmp_path)
    assert manifest.read_bytes() == original
    digest = rsi_dataset.prepare_dataset(tmp_path, replace=True)
    assert digest == rsi_dataset.verify_seal(tmp_path)
    assert digest == sha256(manifest.read_bytes()).hexdigest()
    assert manifest.read_bytes() != original


@pytest.mark.parametrize("with_manifest", [False, True])
@pytest.mark.parametrize("replace", [False, True])
def test_empty_dataset_is_rejected_without_changing_a_manifest(tmp_path, with_manifest, replace):
    manifest = tmp_path / rsi_dataset.MANIFEST
    if with_manifest:
        manifest.write_bytes(b"old seal\r\n")
    (tmp_path / "empty-subdirectory").mkdir()
    with pytest.raises(rsi_dataset.IntegrityViolation, match="vazio"):
        rsi_dataset.prepare_dataset(tmp_path, replace=replace)
    assert manifest.exists() == with_manifest
    if with_manifest:
        assert manifest.read_bytes() == b"old seal\r\n"


@pytest.mark.parametrize("kind", ["file", "missing"])
def test_invalid_root_is_rejected_with_a_fixed_message(tmp_path, kind):
    root = tmp_path / "private-name"
    if kind == "file":
        root.write_bytes(b"not a directory")
    with pytest.raises(rsi_dataset.IntegrityViolation) as error:
        rsi_dataset.validate_dataset_root(root)
    assert "private-name" not in str(error.value)


def test_root_symlink_is_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "case.txt").write_bytes(b"case")
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink creation is unavailable")
    for operation in (rsi_dataset.validate_dataset_root, rsi_dataset.prepare_dataset):
        with pytest.raises(rsi_dataset.IntegrityViolation):
            operation(link)
    assert not (target / rsi_dataset.MANIFEST).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_root_junction_is_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "case.txt").write_bytes(b"case")
    link = tmp_path / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   capture_output=True, check=True, timeout=10)
    assert link.is_junction()
    for operation in (rsi_dataset.validate_dataset_root, rsi_dataset.prepare_dataset):
        with pytest.raises(rsi_dataset.IntegrityViolation):
            operation(link)
    assert not (target / rsi_dataset.MANIFEST).exists()


def test_linked_manifest_is_never_replaced(tmp_path):
    (tmp_path / "case.txt").write_bytes(b"case")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    original = manifest.read_bytes()
    other = tmp_path.parent / (tmp_path.name + "-saved")
    other.hardlink_to(manifest)
    for replace in (False, True):
        with pytest.raises(rsi_dataset.IntegrityViolation):
            rsi_dataset.prepare_dataset(tmp_path, replace=replace)
    assert manifest.read_bytes() == other.read_bytes() == original


@pytest.mark.parametrize("replace", [False, True])
def test_concurrent_seal_during_initial_scan_is_preserved(tmp_path, monkeypatch, replace):
    (tmp_path / "case.txt").write_bytes(b"case")
    manifest = tmp_path / rsi_dataset.MANIFEST
    concurrent = b"concurrent seal\r\n"
    scan = rsi_dataset.dataset_files

    def other_publisher(folder, **kwargs):
        result = scan(folder, **kwargs)
        manifest.write_bytes(concurrent)
        return result

    monkeypatch.setattr(rsi_dataset, "dataset_files", other_publisher)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.prepare_dataset(tmp_path, replace=replace)
    assert manifest.read_bytes() == concurrent
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


def test_concurrent_publication_at_final_create_is_preserved(tmp_path, monkeypatch):
    (tmp_path / "case.txt").write_bytes(b"case")
    manifest = tmp_path / rsi_dataset.MANIFEST
    concurrent = b"concurrent seal\r\n"
    operation = "rename" if os.name == "nt" else "link"
    publish = getattr(os, operation)

    def other_publisher(source, destination, *args, **kwargs):
        manifest.write_bytes(concurrent)
        return publish(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, operation, other_publisher)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.prepare_dataset(tmp_path)
    assert manifest.read_bytes() == concurrent
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


@pytest.mark.skipif(os.name != "nt", reason="Windows supports exclusive rename")
def test_prepare_on_windows_does_not_require_hard_links(tmp_path, monkeypatch):
    (tmp_path / "case.txt").write_bytes(b"case")

    def unsupported(*args, **kwargs):
        raise OSError("SYNTHETIC_UNSUPPORTED_HARD_LINK")

    monkeypatch.setattr(os, "link", unsupported)
    assert rsi_dataset.prepare_dataset(tmp_path) == rsi_dataset.verify_seal(tmp_path)


@pytest.mark.parametrize("supported", [True, False])
def test_first_posix_publication_is_exclusive_or_leaves_the_dataset_untouched(tmp_path, monkeypatch, supported):
    sample = tmp_path / "case.txt"
    sample.write_bytes(b"example")

    def link(source, destination):
        if not supported:
            raise OSError(errno.EOPNOTSUPP, "SYNTHETIC_UNSUPPORTED_LINK")
        os.link(source, destination)

    monkeypatch.setattr(rsi_dataset, "os", SimpleNamespace(name="posix", link=link, fsync=os.fsync, linesep="\n"))
    if supported:
        digest = rsi_dataset.prepare_dataset(tmp_path)
        assert digest == rsi_dataset.verify_seal(tmp_path)
        assert (tmp_path / rsi_dataset.MANIFEST).stat().st_nlink == 1
    else:
        with pytest.raises(rsi_dataset.IntegrityViolation, match="exclusividade"):
            rsi_dataset.prepare_dataset(tmp_path)
        assert list(tmp_path.iterdir()) == [sample]


def test_concurrent_change_of_broken_seal_is_preserved_even_with_replace(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"before")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    case.write_bytes(b"after")
    concurrent = b"new concurrent seal\r\n"
    scan = rsi_dataset.dataset_files
    first = True

    def other_publisher(folder, **kwargs):
        nonlocal first
        result = scan(folder, **kwargs)
        if first:
            first = False
            manifest.write_bytes(concurrent)
        return result

    monkeypatch.setattr(rsi_dataset, "dataset_files", other_publisher)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.prepare_dataset(tmp_path, replace=True)
    assert manifest.read_bytes() == concurrent
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


@pytest.mark.parametrize("kind", ["file", "directory", "occupied"])
def test_existing_publication_reservation_is_never_reused_or_removed(tmp_path, kind):
    (tmp_path / "case.txt").write_bytes(b"case")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    original = manifest.read_bytes()
    reservation = tmp_path / ".manifest-publication-lock"
    if kind == "file":
        reservation.write_bytes(b"other data")
    else:
        reservation.mkdir()
        if kind == "occupied":
            (reservation / "other.txt").write_bytes(b"other data")
    files = rsi_dataset.dataset_files(tmp_path)
    with pytest.raises(rsi_dataset.IntegrityViolation, match="reserva"):
        rsi_dataset.publish_manifest(tmp_path, files)
    assert manifest.read_bytes() == original
    if kind == "file":
        assert reservation.read_bytes() == b"other data"
    else:
        assert reservation.is_dir()
        if kind == "occupied":
            assert (reservation / "other.txt").read_bytes() == b"other data"


@pytest.mark.parametrize("competitor", ["publish", "prepare"])
def test_another_publisher_cannot_publish_while_reserved(tmp_path, monkeypatch, competitor):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    case.write_bytes(b"new")
    files = rsi_dataset.dataset_files(tmp_path)
    sync = os.fsync
    attempts = []

    def try_competing(fd):
        sync(fd)
        with pytest.raises(rsi_dataset.IntegrityViolation, match="reserva"):
            if competitor == "publish":
                rsi_dataset.publish_manifest(tmp_path, files)
            else:
                rsi_dataset.prepare_dataset(tmp_path, replace=True)
        attempts.append(competitor)

    monkeypatch.setattr(os, "fsync", try_competing)
    assert rsi_dataset.publish_manifest(tmp_path, files) == manifest
    assert attempts == [competitor]
    assert rsi_dataset.verify_seal(tmp_path) == sha256(manifest.read_bytes()).hexdigest()
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


@pytest.mark.parametrize("interference", ["replaced", "occupied"])
def test_cleanup_preserves_an_interfered_reservation(tmp_path, monkeypatch, interference):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    original = manifest.read_bytes()
    case.write_bytes(b"new")
    files = rsi_dataset.dataset_files(tmp_path)
    reservation = tmp_path / ".manifest-publication-lock"
    sync = os.fsync

    def interfere(fd):
        sync(fd)
        if interference == "replaced":
            reservation.rmdir()
            reservation.write_bytes(b"other data")
        else:
            (reservation / "other.txt").write_bytes(b"other data")

    monkeypatch.setattr(os, "fsync", interfere)
    with pytest.raises(rsi_dataset.IntegrityViolation, match="reserva"):
        rsi_dataset.publish_manifest(tmp_path, files)
    assert manifest.read_bytes() == original
    if interference == "replaced":
        assert reservation.read_bytes() == b"other data"
    else:
        assert (reservation / "other.txt").read_bytes() == b"other data"
    assert not list(tmp_path.glob(".manifest-????????"))


def test_publication_detects_a_change_before_it_acquires_the_reservation(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    case.write_bytes(b"new")
    files = rsi_dataset.dataset_files(tmp_path)
    reservation = tmp_path / ".manifest-publication-lock"
    mkdir = Path.mkdir
    concurrent = []

    def other_publisher(path, *args, **kwargs):
        if path == reservation:
            with monkeypatch.context() as normal:
                normal.setattr(Path, "mkdir", mkdir)
                rsi_dataset.publish_manifest(tmp_path, files)
                data = manifest.read_bytes().rstrip(b"\r\n") + b"\n"
                manifest.write_bytes(data)
                concurrent.append(data)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", other_publisher)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.publish_manifest(tmp_path, files)
    assert len(concurrent) == 1
    assert manifest.read_bytes() == concurrent[0]
    assert not reservation.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows retry behavior")
def test_windows_retry_rechecks_manifest_before_each_replace(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    case.write_bytes(b"new")
    files = rsi_dataset.dataset_files(tmp_path)
    concurrent = b"another publisher\r\n"
    attempts = []

    def blocked(source, destination):
        attempts.append(True)
        manifest.write_bytes(concurrent)
        raise PermissionError("SYNTHETIC_RETRY")

    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(rsi_dataset.IntegrityViolation):
        rsi_dataset.publish_manifest(tmp_path, files)
    assert attempts == [True]
    assert manifest.read_bytes() == concurrent
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


@pytest.mark.skipif(os.name != "nt", reason="Windows retry behavior")
def test_windows_retry_succeeds_when_manifest_stays_unchanged(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    case.write_bytes(b"old")
    manifest = rsi_dataset.publish_manifest(tmp_path, rsi_dataset.dataset_files(tmp_path))
    case.write_bytes(b"new")
    files = rsi_dataset.dataset_files(tmp_path)
    replace = os.replace
    attempts = []

    def briefly_blocked(source, destination):
        attempts.append(True)
        if len(attempts) == 1:
            raise PermissionError("SYNTHETIC_RETRY")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", briefly_blocked)
    assert rsi_dataset.publish_manifest(tmp_path, files) == manifest
    assert attempts == [True, True]
    assert rsi_dataset.verify_seal(tmp_path) == sha256(manifest.read_bytes()).hexdigest()
    assert {path.name for path in tmp_path.iterdir()} == {"case.txt", rsi_dataset.MANIFEST}


def test_data_hashing_reads_in_bounded_chunks(tmp_path, monkeypatch):
    case = tmp_path / "case.txt"
    data = b"example" * 400_000
    case.write_bytes(data)
    original_open = Path.open
    reads = []

    class GuardedStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            reads.append(size)
            return self.stream.read(size)

    def bounded_open(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        return GuardedStream(stream) if path == case else stream

    monkeypatch.setattr(Path, "open", bounded_open)
    assert rsi_dataset.dataset_files(tmp_path) == {"case.txt": sha256(data).hexdigest()}
    assert len(reads) > 1

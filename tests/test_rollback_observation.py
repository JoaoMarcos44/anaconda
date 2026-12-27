"""Local edits that arrive after the rollback inspection must survive."""
from contextlib import contextmanager

import pytest

from anaconda_harness import kept_files

_BEFORE = b"before\n"
_PATCHED = b"patch!\n"
_EDITED = b"local!\n"


def _fixture(root, new):
    target = root / "changed.py"
    other = root / "restored.py"
    other.write_bytes(_BEFORE)
    existing = [other.name]
    if not new:
        target.write_bytes(_BEFORE)
        existing.append(target.name)
    kept = kept_files.Kept(root, existing, [target.name] if new else [])
    target.write_bytes(_PATCHED)
    other.write_bytes(_PATCHED)
    return kept, target, other, {target: _PATCHED, other: _PATCHED}


@pytest.mark.parametrize("new", [False, True])
@pytest.mark.parametrize("action", ["replace", "replace-identical", "edit"])
def test_a_save_after_reading_the_patch_bytes_is_never_lost(tmp_path, monkeypatch, new, action):
    kept, target, other, expected = _fixture(tmp_path, new)
    read, visits = kept_files.regular_file, []
    local = _PATCHED if action == "replace-identical" else _EDITED

    @contextmanager
    def save_when_inspected(path, **kwargs):
        with read(path, **kwargs) as stream:
            yield stream
        if path == target and not visits:
            assert target.read_bytes() == _PATCHED
            if action == "edit":
                target.write_bytes(local)
            else:
                replacement = target.with_suffix(".draft")
                replacement.write_bytes(local)
                replacement.replace(target)
            visits.append(target.stat())

    monkeypatch.setattr(kept_files, "regular_file", save_when_inspected)
    failed = kept.put_back(expected)
    assert len(visits) == 1
    assert target.is_file() and target.read_bytes() == local
    assert failed == [target.name]
    assert target.stat().st_mtime_ns == visits[0].st_mtime_ns
    assert other.read_bytes() == _BEFORE


@pytest.mark.parametrize("initial", [_PATCHED, None])
def test_an_editor_save_at_the_final_write_is_preserved(tmp_path, monkeypatch, initial):
    kept, target, other, expected = _fixture(tmp_path, False)
    if initial is None:
        expected[target] = None
        target.unlink()
    write, calls = kept_files._write, []

    def editor_save(path, before):
        if path == target and not calls:
            path.write_bytes(_EDITED)
            calls.append(path)
        write(path, before)

    monkeypatch.setattr(kept_files, "_write", editor_save)
    failed = kept.put_back(expected)
    assert calls == [target]
    assert target.read_bytes() == _EDITED
    assert failed == [target.name]
    assert other.read_bytes() == _BEFORE


@pytest.mark.parametrize("new", [False, True])
def test_a_known_patch_is_reversible_and_idempotent(tmp_path, new):
    kept, target, other, expected = _fixture(tmp_path, new)
    for _ in range(2):
        assert kept.put_back(expected) == []
        assert not target.exists() if new else target.read_bytes() == _BEFORE
        assert other.read_bytes() == _BEFORE


def test_an_uncontested_deleted_file_is_restored(tmp_path):
    kept, target, other, expected = _fixture(tmp_path, False)
    expected[target] = None
    target.unlink()
    assert kept.put_back(expected) == []
    assert target.read_bytes() == _BEFORE
    assert other.read_bytes() == _BEFORE


@pytest.mark.parametrize("starting", [b"", _EDITED])
def test_exclusive_restoration_refuses_even_an_empty_concurrent_save(tmp_path, starting):
    from anaconda_harness.contained_files import regular_file

    file = tmp_path / "replacement.txt"
    file.write_bytes(starting)
    stamp = file.stat()
    with pytest.raises(FileExistsError):
        with regular_file(file, create=True, exclusive=True) as stream:
            stream.write(_BEFORE)
    assert file.read_bytes() == starting
    assert file.stat().st_mtime_ns == stamp.st_mtime_ns
    with pytest.raises(TypeError):
        with regular_file(file, exclusive=True):
            pytest.fail("exclusive must be explicit about creating a file")


@pytest.mark.parametrize("original", [b"", b"X", _BEFORE, _BEFORE * 512])
def test_open_patch_is_restored_without_a_stale_suffix_or_changed_permissions(tmp_path, original):
    import stat

    target = tmp_path / "known.py"
    target.write_bytes(original)
    mode = stat.S_IMODE(target.stat().st_mode)
    kept = kept_files.Kept(tmp_path, [target.name], [])
    target.write_bytes(_PATCHED * 8)
    assert kept.put_back({target: _PATCHED * 8}) == []
    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == mode

@pytest.mark.parametrize("removed", [False, True])
@pytest.mark.parametrize("failure", ["interrupt", "busy", "denied", "completed", "ignored", "edited"])
def test_guarded_rollback_requires_the_original_permissions(tmp_path, monkeypatch, removed, failure):
    import os
    import stat

    target = tmp_path / "mode.py"
    target.write_bytes(_BEFORE)
    writable = target.stat().st_mode
    os.chmod(target, stat.S_IREAD)
    original = target.stat().st_mode
    assert original != writable
    kept = kept_files.Kept(tmp_path, [target.name], [])
    os.chmod(target, writable)
    if removed:
        target.unlink()
    else:
        target.write_bytes(_PATCHED)
    attempts = []

    def change(file, mode):
        attempts.append(mode)
        if failure == "denied":
            raise PermissionError
        if failure == "ignored":
            return
        if failure == "edited" and len(attempts) == 1:
            target.write_bytes(_EDITED + b"changed")
            raise OSError
        if len(attempts) == 1:
            if failure == "busy":
                raise OSError
            if failure == "completed":
                os.chmod(file, mode)
            raise KeyboardInterrupt
        os.chmod(file, mode)

    monkeypatch.setattr(kept_files, "chmod", change)
    try:
        failed = kept.put_back({target: None if removed else _PATCHED})
        assert attempts and all(value == original for value in attempts)
        assert target.read_bytes() == (_EDITED + b"changed" if failure == "edited" else _BEFORE)
        if failure in ("denied", "ignored", "edited"):
            assert failed == [target.name]
            assert target.stat().st_mode != original
        else:
            assert failed == []
            assert target.stat().st_mode == original
    finally:
        os.chmod(target, writable)


def test_a_concurrent_permission_change_without_a_patch_does_not_belong_to_rollback(tmp_path):
    import os
    import stat

    target = tmp_path / "untouched.py"
    target.write_bytes(_BEFORE)
    writable = target.stat().st_mode
    kept = kept_files.Kept(tmp_path, [target.name], [])
    try:
        os.chmod(target, stat.S_IREAD)
        changed = target.stat().st_mode
        assert changed != writable
        assert kept.put_back({target: _PATCHED}) == []
        assert target.stat().st_mode == changed and target.read_bytes() == _BEFORE
    finally:
        os.chmod(target, writable)

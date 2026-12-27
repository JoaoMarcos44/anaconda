"""Exercise interrupted writes and disposable profiles using only synthetic local files."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace

import pytest

from anaconda_harness import experiment, experiment_calls, experiment_models, experiment_purple
from anaconda_harness import inspection, lens_verifier, lenses, locking, processes


@pytest.mark.parametrize("phase, error", [
    ("write", OSError), ("close", OSError), ("replace", OSError), ("short", None),
    ("write", KeyboardInterrupt), ("close", KeyboardInterrupt), ("replace", KeyboardInterrupt),
])
def test_cache_failure_leaves_no_temporary_response(tmp_path, monkeypatch, phase, error):
    folder = tmp_path / "cópia de teste"
    selection = lenses.Selection((lenses.lens("caminho"),), {"caminho": (lenses.Signal("a.py", 2, "sink"),)}, ())
    provider = lens_verifier.FakeProvider()

    def check():
        result = lens_verifier.verify_lenses(
            {"a.py": "def conta(itens):\n    return len(itens)\n"}, selection, provider,
            cache=folder, key_path=tmp_path / "key",
        )
        return result.decisions[0]

    assert check().called
    previous, = folder.iterdir()
    previous.write_bytes(b"older unreadable entry")
    sibling = folder / "another.tmp"
    sibling.write_bytes(b"keep")
    failed = []

    def fail(*args):
        failed.append(phase)
        raise error("synthetic")

    @contextmanager
    def interrupted(*args, **kwargs):
        with tempfile.NamedTemporaryFile(*args, **kwargs) as stream:
            if phase in {"write", "short"}:
                original = stream.write

                def partial(data):
                    count = original(data[:20])
                    if phase == "short":
                        failed.append(phase)
                        return count
                    fail()

                stream.write = partial
            yield stream
        if phase == "close":
            fail()

    with monkeypatch.context() as patch:
        patch.setattr(lens_verifier, "tempfile", SimpleNamespace(NamedTemporaryFile=interrupted))
        if phase == "replace":
            patch.setattr(lens_verifier, "os", SimpleNamespace(replace=fail))
        if error is KeyboardInterrupt:
            with pytest.raises(KeyboardInterrupt, match="synthetic"):
                check()
        else:
            decision = check()
            assert decision.called and decision.kept and not decision.cache
    assert failed == [phase]
    assert set(folder.iterdir()) == {previous, sibling}
    assert previous.read_bytes() == b"older unreadable entry" and sibling.read_bytes() == b"keep"
    assert check().called and check().cache and len(provider.requests) == 3
    assert set(folder.iterdir()) == {previous, sibling}


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_windows_lock_cleanup_if_initial_close_fails(tmp_path, monkeypatch, error):
    created = []

    @contextmanager
    def interrupted(**kwargs):
        with tempfile.NamedTemporaryFile(**kwargs) as stream:
            created.append(Path(stream.name))
            yield stream
        raise error("synthetic close")

    with monkeypatch.context() as patch:
        patch.setattr(locking, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
        patch.setattr(locking, "tempfile", SimpleNamespace(NamedTemporaryFile=interrupted))
        with pytest.raises(error, match="synthetic close"), locking.audit_lock(tmp_path):
            pytest.fail("the lock was never published")
    assert len(created) == 1 and created[0].parent == tmp_path
    assert not list(tmp_path.iterdir())
    with locking.audit_lock(tmp_path):
        assert (tmp_path / ".anaconda.lock").is_file()


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("operation, error", [
    ("offline", None), ("offline", RuntimeError), ("offline", KeyboardInterrupt),
    ("context-check", KeyboardInterrupt), ("purple-team", KeyboardInterrupt),
    ("catalog", KeyboardInterrupt), ("run", KeyboardInterrupt),
])
def test_experiment_discards_its_profile_on_exit(tmp_path, monkeypatch, capsys, busy, operation, error):
    profile = tmp_path / "existing profile"
    profile.mkdir()
    keep = profile / "existing.md"
    keep.write_bytes(b"kept")
    folders, blocked = [], []
    remove = shutil.rmtree

    def measure(folder, *args, **kwargs):
        folders.append(folder)
        with locking.audit_lock(folder / "profile"):
            inspection.write_markdown("# Teste", folder / "profile" / "relatório.md")
            if error:
                raise error("synthetic experiment")
        return {"provider_calls": 0}

    def release_later(path, *args, **kwargs):
        if busy and not blocked and folders and path == str(folders[0]):
            blocked.append(path)
            exc = PermissionError("synthetic sharing delay")
            exc.winerror = 32
            raise exc
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt", getpid=os.getpid))
    monkeypatch.setattr(processes, "_swept", True)
    monkeypatch.setattr(shutil, "rmtree", release_later)
    monkeypatch.setattr(experiment, "offline", measure)
    monkeypatch.setattr(experiment_calls, "check_callers", measure)
    monkeypatch.setattr(experiment_purple, "_measure", measure)
    monkeypatch.setattr(experiment_models.codex, "executable", lambda: ["synthetic"])
    monkeypatch.setattr(experiment_models, "capture", lambda argv, cwd, *args, **kwargs: measure(Path(cwd)))
    monkeypatch.setattr(experiment, "run", lambda design, folder, *args: measure(folder))
    args = [operation]
    if operation == "run":
        catalog = profile / "catalog.json"
        catalog.write_bytes(b'{"models":[]}')
        args.extend(["--codex-catalog", str(catalog), "--claude-model", "test-model", "--authorized",
                     "--max-calls", "1", "--output", str(tmp_path / "journal")])
    if error is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt, match="synthetic experiment"):
            experiment.main(args)
    elif error is RuntimeError:
        assert experiment.main(args) == 1 and "synthetic experiment" in capsys.readouterr().err
    else:
        assert experiment.main(args) == 0 and '"provider_calls": 0' in capsys.readouterr().out
    assert len(folders) == 1 and folders[0].parent == tmp_path and len(blocked) == int(busy)
    assert list(tmp_path.iterdir()) == [profile] and keep.read_bytes() == b"kept"


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_interrupted_report_preserves_the_write_directory(tmp_path, monkeypatch, error):
    destination = tmp_path / "relatório.md"
    neighbour = tmp_path / ".anaconda-export-existing"
    neighbour.write_bytes(b"old")
    failures = []

    def fail(_):
        failures.append(True)
        raise error("synthetic export")

    with monkeypatch.context() as patch:
        patch.setattr(inspection.os, "fsync", fail)
        with pytest.raises(error, match="synthetic export"):
            inspection.write_markdown("# Relatório", destination)
    assert failures == [True] and list(tmp_path.iterdir()) == [neighbour]
    assert neighbour.read_bytes() == b"old"
    inspection.write_markdown("# Retry", destination)
    assert destination.read_bytes() == b"# Retry" and set(tmp_path.iterdir()) == {neighbour, destination}


def test_interrupt_during_workdir_removal_still_discards_the_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes, "_swept", True)
    original = shutil.rmtree
    interrupted = []

    def remove(path, *args, **kwargs):
        if path == directory and not interrupted:
            interrupted.append(path)
            raise KeyboardInterrupt("synthetic cleanup")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", remove)
        with pytest.raises(KeyboardInterrupt, match="synthetic cleanup"):
            with processes.temporary_workdir(prefix="anaconda-offline-") as directory:
                profile = Path(directory) / "profile"
                profile.mkdir()
                (profile / "output.txt").write_bytes(b"partial")
    assert interrupted == [directory]
    assert not list(tmp_path.iterdir())

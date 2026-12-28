"""Cleanup is best effort. An unrelated entry must not stop the next run."""
from contextlib import nullcontext
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from anaconda_harness import processes


def temporary(monkeypatch, root):
    monkeypatch.setattr(processes.tempfile, "tempdir", str(root))
    monkeypatch.setattr(processes, "_swept", False)


@pytest.mark.parametrize("stage", ["kind", "time", "probe"])
@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, OSError])
def test_an_entry_can_change_during_a_sweep(tmp_path, monkeypatch, stage, error):
    temporary(monkeypatch, tmp_path)
    removed = []

    def entry(pid):
        def check(step, result):
            if stage == step and pid == 14:
                raise error("gone")
            return result

        name = f"anaconda-java-p{pid}-ab_12345"
        return SimpleNamespace(name=name, path=str(tmp_path / name),
                               is_dir=lambda *, follow_symlinks: check("kind", not follow_symlinks),
                               stat=lambda *, follow_symlinks: check("time", SimpleNamespace(st_mtime=0)))

    entries = [entry(pid) for pid in (13, 14, 15)]

    def probe(pid):
        if stage == "probe" and pid == 14:
            raise error("unknown")
        return False

    monkeypatch.setattr(processes, "process_alive", probe)
    monkeypatch.setattr(processes.os, "scandir", lambda path: nullcontext(entries))
    monkeypatch.setattr(processes.shutil, "rmtree", lambda path, *, ignore_errors: removed.append(str(path)))
    processes._sweep()
    assert removed == [entries[0].path, entries[2].path]


@pytest.mark.parametrize("pid", ["0", "000123", "9999999999", "１２３"])
def test_uncertain_owner_names_are_not_candidates(tmp_path, monkeypatch, pid):
    temporary(monkeypatch, tmp_path)
    folder = tmp_path / f"anaconda-status-p{pid}-abc12345"
    folder.mkdir()
    os.utime(folder, (1111111111, 1111111111))
    calls = []
    monkeypatch.setattr(processes, "process_alive", lambda owner: calls.append(owner) or False)
    processes._sweep()
    assert not calls
    assert folder.is_dir()


def test_unrepresentable_pid_cannot_prevent_creation_of_another_folder(tmp_path, monkeypatch):
    temporary(monkeypatch, tmp_path)
    foreign = tmp_path / "anaconda-context-p9999999999-abc12345"
    foreign.mkdir()
    os.utime(foreign, (1111111111, 1111111111))
    with processes.temporary_workdir(prefix="anaconda-context-") as folder:
        assert Path(folder).is_dir()
    assert foreign.is_dir() and not Path(folder).exists()


def test_worktree_still_registered_in_git_is_left_to_the_repository_sweep(tmp_path, monkeypatch):
    temporary(monkeypatch, tmp_path)
    parent = tmp_path / "anaconda-worktree-p345-ab_12345"
    checkout = parent / "wt"
    checkout.mkdir(parents=True)
    metadata = checkout / ".git"
    metadata.write_text("gitdir: registry\n", encoding="utf-8")
    os.utime(parent, (1111111111, 1111111111))
    monkeypatch.setattr(processes, "process_alive", lambda pid: False)
    processes._sweep()
    assert metadata.is_file()

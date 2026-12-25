"""Temporary folders of a program that was killed."""
import os
from pathlib import Path
import subprocess
import sys
import time

from anaconda_harness import processes


def _folder(base, name, hours):
    path = base / name
    path.mkdir()
    (path / "fonte.py").write_text("segredo = 1\n", encoding="utf-8")
    then = time.time() - hours * 3600
    os.utime(path, (then, then))
    return path


def test_the_folders_of_a_killed_program_leave_later(tmp_path, monkeypatch):
    """A closed window does not run any cleanup, and these folders can hold source code."""
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    dead = ended.pid
    left = [_folder(tmp_path, f"anaconda-codex-p{dead}-abc_1234", 7), _folder(tmp_path, f"anaconda-worktree-p{dead}-abc12345", 700)]
    kept = [_folder(tmp_path, name, hours) for name, hours in (
        (f"anaconda-codex-p{dead}-recente1", 1), (f"anaconda-codex-p{os.getpid()}-emuso123", 90), ("anaconda-notas-da-pessoa", 90),
        (f"outro-codex-p{dead}-abc12345", 90), (f"anaconda-codex-p{dead}-abc/..".replace("/..", ".d"), 90))]
    link = tmp_path / f"anaconda-java-p{dead}-abc12345"
    if os.name != "nt":
        link.symlink_to(kept[2], target_is_directory=True)
    monkeypatch.setattr(processes.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(processes, "_swept", False)
    with processes.temporary_workdir(prefix="anaconda-codex-") as folder:
        assert Path(folder).name.startswith(f"anaconda-codex-p{os.getpid()}-") and processes._FOLDER.fullmatch(Path(folder).name)
    assert not any(path.exists() for path in left) and all((path / "fonte.py").is_file() for path in kept)
    late = _folder(tmp_path, f"anaconda-codex-p{dead}-depois12", 7)
    with processes.temporary_workdir(prefix="anaconda-codex-"):
        assert late.exists()  # once in each run


def test_a_temporary_folder_that_cannot_be_listed_does_not_stop_the_work(tmp_path, monkeypatch):
    monkeypatch.setattr(processes, "_swept", False)
    real = os.scandir

    def refused(path):
        if path == processes.tempfile.gettempdir():
            raise PermissionError("negado")
        return real(path)
    monkeypatch.setattr(processes.os, "scandir", refused)
    with processes.temporary_workdir(prefix="anaconda-codex-") as folder:
        assert Path(folder).is_dir()

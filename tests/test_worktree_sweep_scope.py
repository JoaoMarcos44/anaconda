"""Only remove recognizable, detached checkouts of exited processes."""
import os
import subprocess
import tempfile
import time

import pytest

from anaconda_harness import processes, sandbox_git
from anaconda_harness.snapshot import _environment, _git_executable
from tests.test_sandbox_git import _worktrees, repository


@pytest.fixture
def registry(repository, tmp_path, monkeypatch):
    repo, commit = repository
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.setattr(processes, "_swept", False)
    monkeypatch.setattr(sandbox_git, "process_alive", lambda pid: pid == os.getpid())
    return repo, commit, temporary


def listing(path, state="detached"):
    return f"worktree {path}\nHEAD {'a' * 40}\n{state}\n\n"


def stub_git(monkeypatch, text, *, code=0, timeout=False):
    calls = []

    def run(repo, args):
        assert args[0] == "worktree"
        if args[1] == "list":
            data = text.replace("\n", "\0") if "-z" in args else text
            return sandbox_git.Outcome(0, data, 0, False)
        calls.append(args[1])
        return sandbox_git.Outcome(code, "", 0, timeout)

    monkeypatch.setattr(sandbox_git, "_git", run)
    return calls


@pytest.mark.parametrize("folder,leaf,state", [
    ("anaconda-worktree-110-backup", "sources", "detached"),
    ("anaconda-worktree-p110-abc12345", "wt", "detached\nlocked another session"),
    ("anaconda-worktree-p110-abc12345", "wt", "detached\nlocked"),
    ("anaconda-worktree-p110-abc12345", "wt", "branch refs/heads/topic"),
    ("anaconda-worktree-p110-abc12345", "wt", "bare"),
    ("anaconda-worktree-p110-abc12345", "wt", ""),
    ("anaconda-worktree-110-", "wt", "detached"),
    ("anaconda-worktree-p0-abc12345", "wt", "detached"),
    ("anaconda-worktree-p000110-abc12345", "wt", "detached"),
    ("anaconda-worktree-p9999999999-abc12345", "wt", "detached"),
    ("anaconda-worktree-p110-abc12345-backup", "wt", "detached"),
])
def test_unrelated_or_reserved_checkout_is_untouched(registry, monkeypatch, folder, leaf, state):
    repo, _, temporary = registry
    path = temporary / folder / leaf
    path.mkdir(parents=True)
    note = path / "note"
    note.write_text("keep", encoding="utf-8")
    calls = stub_git(monkeypatch, listing(path, state))
    sandbox_git._remove_orphans(repo)
    assert calls == []
    assert note.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("status,timeout", [(128, False), (-1, True)])
def test_git_refusal_never_falls_back_to_deleting_the_folder(registry, monkeypatch, status, timeout):
    repo, _, temporary = registry
    path = temporary / "anaconda-worktree-p110-abc12345" / "wt"
    path.mkdir(parents=True)
    note = path / "note"
    note.write_text("keep", encoding="utf-8")
    calls = stub_git(monkeypatch, listing(path), code=status, timeout=timeout)
    with pytest.warns(RuntimeWarning, match="Worktree"):
        sandbox_git._remove_orphans(repo)
    assert note.is_file()
    assert calls == ["remove"]


def test_an_unexpected_neighbour_is_never_deleted(registry, monkeypatch):
    repo, _, temporary = registry
    path = temporary / "anaconda-worktree-p110-abc12345" / "wt"
    path.mkdir(parents=True)
    note = path.parent / "other"
    note.write_text("keep", encoding="utf-8")
    stub_git(monkeypatch, listing(path))
    sandbox_git._remove_orphans(repo)
    assert note.is_file()


def test_locked_checkout_survives_both_sweeps_while_an_orphan_is_removed(registry, monkeypatch):
    repo, commit, temporary = registry
    locked, orphan = [temporary / f"anaconda-worktree-p110-{suffix}" / "wt" for suffix in ("abcd1234", "efgh5678")]

    def git(*args):
        return subprocess.run([_git_executable(), "-C", str(repo), "worktree", *args], env=_environment(),
                              check=True, capture_output=True)

    monkeypatch.setattr(processes, "process_alive", lambda pid: False)
    for checkout in (locked, orphan):
        git("add", "--detach", str(checkout), commit)
    git("lock", "--reason", "still needed", str(locked))
    old = time.time() - 48 * 3600
    os.utime(locked.parent, (old, old))
    before = (locked / "valor.py").read_bytes()
    try:
        with sandbox_git.with_worktree(repo, commit) as current:
            assert (current / "valor.py").read_bytes() == before
            assert locked.is_dir() and not orphan.parent.exists()
        assert (locked / "valor.py").read_bytes() == before
        assert set(_worktrees(repo)) == {repo.resolve(), locked.resolve()}
        assert b"locked still needed" in git("list", "--porcelain").stdout
    finally:
        git("unlock", str(locked))
        if locked.is_dir():
            git("remove", "--force", str(locked))


def test_the_last_incomplete_record_might_have_a_lock(registry, monkeypatch):
    repo, _, temporary = registry
    path = temporary / "anaconda-worktree-p110-abc12345" / "wt"
    path.mkdir(parents=True)
    calls = stub_git(monkeypatch, listing(path)[:-1])
    sandbox_git._remove_orphans(repo)
    assert not calls and path.is_dir()


@pytest.mark.parametrize("name", ["anaconda-worktree-p110-abcd1234", "anaconda-worktree-110-x"])
def test_current_and_legacy_orphans_release_the_private_materializer(registry, name):
    repo, commit, temporary = registry
    checkout = temporary / name / "wt"
    subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(checkout), commit],
                   check=True, capture_output=True, env=_environment())
    private = checkout.parent / "materializador" / ".git"
    private.mkdir(parents=True)
    (private / "HEAD").write_text("temporary", encoding="utf-8")
    sandbox_git._remove_orphans(repo)
    assert not checkout.parent.exists()
    assert _worktrees(repo) == [repo.resolve()]


def test_inaccessible_record_does_not_hide_the_next_orphan(registry, monkeypatch):
    repo, _, temporary = registry
    held = temporary / "anaconda-worktree-p110-abc12345" / "wt"
    gone = temporary / "anaconda-worktree-p111-abc12345" / "wt"
    seen = []

    def probe(pid):
        seen.append(pid)
        if pid == 110:
            raise PermissionError("inaccessible")
        return False

    monkeypatch.setattr(sandbox_git, "process_alive", probe)
    calls = stub_git(monkeypatch, listing(held) + listing(gone))
    sandbox_git._remove_orphans(repo)
    assert seen == [110, 111]
    assert calls == ["prune"]

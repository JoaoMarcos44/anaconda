"""Git worktree administration is shared by linked checkouts, while execution stays parallel."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

from anaconda_harness import sandbox_git as git
from tests.test_sandbox_git import repository, _worktrees


def lock(directory, *, timeout=2.0, remaining=None):
    # Exercise the same lock the real checkout uses, including on Windows.
    factory = getattr(git, "worktree_lock", None)
    assert callable(factory), "no cross-process registry lock"
    return factory(directory, timeout=timeout, remaining=remaining)


def test_registration_removal_and_prune_are_protected_but_the_copy_and_user_code_are_not(repository, monkeypatch):
    repo, commit = repository
    actual, held, calls = git._git, [], []

    @contextmanager
    def record(directory, *, timeout, remaining=None):
        assert not held
        assert timeout == git.GIT_TIMEOUT_S
        held.append((directory, remaining))
        try:
            yield
        finally:
            held.clear()

    def command(location, args, stdin=None):
        if args[0] == "worktree":
            calls.append((args[1], list(held)))
        elif args[0] in {"rev-parse", "--work-tree", "init", "read-tree"}:
            assert not held
        return actual(location, args, stdin)

    def budget():
        return 40.0

    monkeypatch.setattr(git, "worktree_lock", record, raising=False)
    monkeypatch.setattr(git, "_git", command)
    common = (repo / ".git").resolve()
    with git.git_time_budget(budget), git.with_worktree(repo, commit) as wt:
        assert not held and (wt / "valor.py").is_file()
    assert calls == [("list", [(common, budget)]), ("add", [(common, budget)]),
                     ("remove", [(common, None)]), ("prune", [(common, None)])]
    assert not held


def test_linked_and_original_checkouts_share_the_registry_lock(repository, monkeypatch):
    repo, commit = repository
    paths = []

    @contextmanager
    def record(directory, **kwargs):
        paths.append(directory)
        yield

    monkeypatch.setattr(git, "worktree_lock", record, raising=False)
    with git.with_worktree(repo, commit) as sibling:
        with git.with_worktree(sibling, commit) as child:
            assert child != sibling
        assert _worktrees(repo) == [repo.resolve(), sibling.resolve()]
    assert paths and set(paths) == {(repo / ".git").resolve()}
    assert _worktrees(repo) == [repo.resolve()]


def test_wait_expiring_before_registration_does_not_touch_the_registry(repository, monkeypatch):
    repo, commit = repository
    actual, actions = git._git, []

    def command(location, args, stdin=None):
        if args[0] == "worktree":
            actions.append(args[1])
        return actual(location, args, stdin)

    @contextmanager
    def expired(directory, **kwargs):
        raise git.DeadlineReached
        yield

    monkeypatch.setattr(git, "worktree_lock", expired, raising=False)
    monkeypatch.setattr(git, "_git", command)
    with pytest.raises(git.DeadlineReached):
        with git.with_worktree(repo, commit):
            pytest.fail("unprotected checkout")
    assert actions == []
    assert _worktrees(repo) == [repo.resolve()]


@pytest.mark.parametrize("outcome", ["deadline", "timeout", "other"])
def test_contention_obeys_the_callers_deadline_and_leaves_no_marker(tmp_path, outcome):
    other = tmp_path / "other"
    other.mkdir()

    def expired():
        raise git.DeadlineReached

    def worker():
        with lock(other if outcome == "other" else tmp_path, timeout=0.1,
                  remaining=expired if outcome == "deadline" else None):
            return "entered"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock(tmp_path):
            result = pool.submit(worker)
            if outcome == "other":
                assert result.result(timeout=5) == "entered"
            else:
                with pytest.raises(git.DeadlineReached if outcome == "deadline" else TimeoutError):
                    result.result(timeout=5)
        assert pool.submit(worker).result(timeout=5) == "entered"
    assert list(tmp_path.iterdir()) == [other]


def test_concurrent_bodies_can_meet_before_either_checkout_is_released(repository):
    repo, commit = repository
    meeting = Barrier(2, timeout=20)

    def run(index):
        with git.with_worktree(repo, commit) as checkout:
            (checkout / "worker").write_text(str(index), encoding="utf-8")
            meeting.wait()
            assert (checkout / "worker").read_text() == str(index)
            assert (checkout / "valor.py").read_bytes() == b"VALOR = 1\n"
            return checkout

    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(run, [1, 2]))
    assert len(set(paths)) == 2 and all(not p.exists() for p in paths)
    assert _worktrees(repo) == [repo.resolve()]


@pytest.mark.parametrize("crash", [False, True], ids=["normal", "owner-exit"])
def test_independent_process_cannot_enter_until_release_and_exit_releases_ownership(tmp_path, crash):
    child = """
import os, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from anaconda_harness.sandbox_git import worktree_lock
try:
    with worktree_lock(Path(sys.argv[2]),timeout=0.15):
        print("entered",flush=True)
        if int(sys.argv[3]):
            os._exit(0)
except TimeoutError:
    print("busy")
"""
    cmd = [sys.executable, "-I", "-B", "-c", child, str(Path(git.__file__).resolve().parents[1]),
           str(tmp_path), str(int(crash))]
    with lock(tmp_path):
        assert subprocess.check_output(cmd, text=True, timeout=30).strip() == "busy"
    assert subprocess.check_output(cmd, text=True, timeout=30).strip() == "entered"
    with lock(tmp_path, timeout=0.5):
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("block_call", [3, 4], ids=["remove", "prune"])
def test_lock_error_during_cleanup_preserves_the_body_error(repository, monkeypatch, block_call):
    repo, commit = repository
    visits = []

    @contextmanager
    def busy(directory, **kwargs):
        visits.append(directory)
        if len(visits) == block_call:
            raise TimeoutError("registry timeout")
        yield

    monkeypatch.setattr(git, "worktree_lock", busy, raising=False)
    with pytest.raises(RuntimeError, match="earlier error") as caught:
        with git.with_worktree(repo, commit):
            raise RuntimeError("earlier error")
    assert any("registry timeout" in note for note in getattr(caught.value, "__notes__", ()))
    assert len(visits) == 4 and _worktrees(repo) == [repo.resolve()]
